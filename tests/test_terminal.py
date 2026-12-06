from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app.analytics.backtest import walk_forward, _factor_scores
from app.analytics.engine import analyze_terminal, _final_bias
from app.analytics.indicators import enrich
from app.analytics.orderflow import analyze_orderflow, _footprint
from app.analytics.patterns import analyze_patterns
from app.analytics.quant import analyze_quant
from app.analytics.structure import analyze_structure
from app.analytics.traps import BookMemory, detect_traps, move_ledger
from app.analytics.volume import auction_state
from app.learning import LearningEngine, _evaluate_trade
from app.learning import _calibration
from app.news import parse_feed
from app.store import Store
from app.live import DeltaLiveFeed


def synthetic_frame(bars: int = 360, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    timestamps = np.arange(bars) * 300 + 1_700_000_000
    drift = np.cumsum(rng.normal(0, 35, bars)) + np.sin(np.arange(bars) / 11) * 420
    close = 30_000 + drift
    open_ = close + rng.normal(0, 12, bars)
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 28, bars))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 28, bars))
    volume = np.abs(rng.normal(1_200, 380, bars)) + 50
    return pd.DataFrame(
        {
            "time": timestamps,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    )


class AnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.df = enrich(synthetic_frame(), "5m")

    def test_enrichment_columns(self) -> None:
        for column in ("atr", "ema21", "ema50", "ema200", "rsi14", "vwap", "vol_z", "rv_rank"):
            self.assertIn(column, self.df.columns)
        self.assertGreater(len(self.df), 300)
        self.assertFalse(self.df["atr"].tail(20).isna().any())

    def test_structure_shape(self) -> None:
        structure = analyze_structure(self.df)
        self.assertIn(structure["trend"], {"bullish", "bearish", "mixed", "neutral"})
        self.assertIsInstance(structure["swings"], list)
        self.assertIsInstance(structure["events"], list)
        self.assertGreaterEqual(structure["range"]["high"], structure["range"]["low"])
        self.assertTrue(0 <= structure["range"]["position_pct"] <= 100)

    def test_auction_and_traps(self) -> None:
        structure = analyze_structure(self.df)
        auction = auction_state(self.df, None, None)
        self.assertIn("profile", auction)
        trap = detect_traps(self.df, structure, auction, {}, {})
        self.assertTrue(0 <= trap["risk_score"] <= 100)
        self.assertIn(trap["risk_label"], {"contained", "elevated", "high", "critical", "extreme", "low"})

    def test_move_ledger(self) -> None:
        structure = analyze_structure(self.df)
        auction = auction_state(self.df, None, None)
        ledger = move_ledger(self.df, structure, auction, limit=12)
        self.assertTrue(1 <= len(ledger) <= 12)
        self.assertIn("tags", ledger[0])

    def _tape_and_book(self) -> tuple[pd.DataFrame, dict]:
        close = float(self.df["close"].iloc[-1])
        rng = np.random.default_rng(11)
        count = 320
        prices = close + np.cumsum(rng.normal(0, 6, count))
        sides = np.where(rng.random(count) > 0.48, "buy", "sell")
        sizes = np.abs(rng.normal(0.8, 0.5, count)) + 0.05
        trades = pd.DataFrame(
            {
                "time": np.arange(count) * 5 + 1_700_000_000,
                "price": prices,
                "size": sizes,
                "side": sides,
                "notional": prices * sizes * 0.001,
            }
        )
        bids = [{"price": close - 1 - i * 2, "size": 4 + (i % 7)} for i in range(60)]
        asks = [{"price": close + 1 + i * 2, "size": 3 + (i % 5)} for i in range(60)]
        return trades, {"bids": bids, "asks": asks}

    def test_orderflow_metrics(self) -> None:
        trades, book = self._tape_and_book()
        flow = analyze_orderflow(self.df, trades, book, [])
        self.assertTrue(flow["available"])
        self.assertTrue(flow["tape"]["available"])
        self.assertGreater(flow["tape"]["trades"], 100)
        self.assertIn("imbalance_25bp", flow["book"])
        self.assertIsInstance(flow["signals"], list)
        self.assertGreaterEqual(flow["bullish_score"], 0)
        self.assertGreaterEqual(flow["bearish_score"], 0)

    def test_walk_forward(self) -> None:
        result = walk_forward(self.df, 12, None)
        self.assertTrue(result["available"])
        self.assertGreater(result["samples"], 20)
        self.assertTrue(0 <= result["hit_rate"] <= 100)
        self.assertIn("structure", result["factor_weights"])
        self.assertIsInstance(result["calibration"], list)
        self.assertIsInstance(result["regime_transitions"], list)

    def test_engine_payload_invariants(self) -> None:
        trades, book = self._tape_and_book()
        bundle = {
            "resolution": "5m",
            "symbol": "BTCUSD",
            "candles": synthetic_frame(600),
            "ticker": {"ltp_change_24h": 1.1, "mark_price": 30_000, "spot_price": 29_990},
            "trades": trades,
            "orderbook": book,
            "derivatives": {},
        }
        payload = analyze_terminal(bundle, {}, lambda regime: {}, BookMemory(), {})
        self.assertIn("orderflow", payload)
        self.assertIn("quant", payload)
        self.assertIn("patterns", payload)
        self.assertIn("backtest", payload)
        self.assertIn("session_stats", payload)
        self.assertIn("regime_transitions", payload["backtest"])
        self.assertIn("order flow", {factor["name"] for factor in payload["factors"]})
        self.assertIn("patterns", {factor["name"] for factor in payload["factors"]})
        self.assertIn("quant edge", {factor["name"] for factor in payload["factors"]})
        forward = payload["forward"]
        self.assertIn("ev_pct", forward)
        self.assertIn("kelly_fraction_pct", forward)
        total = forward["p_up"] + forward["p_range"] + forward["p_down"]
        self.assertAlmostEqual(total, 100.0, delta=0.3)
        for scenario in payload["scenarios"]:
            for target in scenario["targets"]:
                if scenario["direction"] == "long":
                    self.assertGreater(target["price"], scenario["entry"])
                else:
                    self.assertLess(target["price"], scenario["entry"])

    def test_quant_and_pattern_engines(self) -> None:
        structure = analyze_structure(self.df)
        trades, _ = self._tape_and_book()
        quant = analyze_quant(self.df, structure, "5m", trades)
        self.assertTrue(0.15 <= quant["hurst"] <= 0.88)
        self.assertGreaterEqual(quant["volatility"]["garman_klass"], 0.0)
        self.assertIn("wyckoff", quant)
        self.assertIn("vwap_bands", quant)
        self.assertIn("kalman", quant)
        self.assertTrue(quant["microstructure"]["available"])
        self.assertEqual(quant["microstructure"]["source"], "Delta aggressor-signed trade tape")
        self.assertTrue(0.0 <= quant["microstructure"]["vpin"] <= 1.0)
        unavailable = analyze_quant(self.df, structure, "5m")["microstructure"]
        self.assertFalse(unavailable["available"])
        self.assertIsNone(unavailable["vpin"])

        # Construct a clean bullish hammer on the final bar
        hammer_df = self.df.copy()
        last_idx = hammer_df.index[-1]
        base = float(hammer_df.loc[last_idx, "close"])
        atr_v = float(hammer_df.loc[last_idx, "atr"])
        hammer_df.loc[last_idx, "open"] = base - atr_v * 0.1
        hammer_df.loc[last_idx, "close"] = base
        hammer_df.loc[last_idx, "high"] = base + atr_v * 0.05
        hammer_df.loc[last_idx, "low"] = base - atr_v * 2.2
        pats = analyze_patterns(hammer_df, structure)
        names = [p["name"] for p in pats["active"]]
        self.assertTrue(any("Pin Bar" in n or "Hammer" in n for n in names))

    def test_math_bugfixes_invariants(self) -> None:
        # 1. Final bias symmetry: bullish score + p_up > p_down with p_range=26% must read bullish
        self.assertEqual(_final_bias(28.0, 42.0, 32.0), "bullish")
        self.assertEqual(_final_bias(-28.0, 32.0, 42.0), "bearish")

        # 2. Factor weight normalization: uniform 1.65x weights must not inflate score > 100
        bundle = {
            "resolution": "5m",
            "symbol": "BTCUSD",
            "candles": synthetic_frame(240),
            "ticker": {"ltp_change_24h": 1.0},
            "trades": None,
            "orderbook": None,
            "derivatives": {},
        }
        p1 = analyze_terminal(bundle, {}, lambda r: {}, BookMemory(), {})
        p2 = analyze_terminal(
            bundle,
            {},
            lambda r: {f["name"]: 1.65 for f in p1["factors"]},
            BookMemory(),
            {},
        )
        self.assertAlmostEqual(p1["score"], p2["score"], delta=0.5)

        # 3. Footprint bin edge trades must never be double-counted
        trades = pd.DataFrame(
            {
                "time": [1700000000 + i for i in range(5)],
                "price": [100.0, 102.5, 105.0, 107.5, 110.0],
                "size": [10.0] * 5,
                "side": ["buy", "sell", "buy", "sell", "buy"],
                "notional": [1000.0] * 5,
            }
        )
        fp = _footprint(trades, 105.0, 2.0)
        self.assertEqual(sum(b["total"] for b in fp["bins"]), 5000)

        # 4. Backtest location factor must reward discount (+) and penalize premium (-)
        discount_df = self.df.copy()
        discount_df.loc[discount_df.index[-1], "close"] = float(discount_df["low"].tail(51).min())
        scores = _factor_scores(discount_df, len(discount_df) - 1)
        self.assertGreater(scores["location"], 0.0)
        # In non-downtrending regime (ema50 >= ema200), extreme discount yields +0.55
        discount_df.loc[discount_df.index[-1], "ema50"] = float(discount_df.loc[discount_df.index[-1], "ema200"]) + 10.0
        scores_flat = _factor_scores(discount_df, len(discount_df) - 1)
        self.assertEqual(scores_flat["location"], 0.55)

    def test_trade_evaluation_win_and_loss(self) -> None:
        times = np.arange(30) * 300 + 1_700_000_000
        bars = pd.DataFrame(
            {
                "time": times,
                "open": np.full(30, 100.0),
                "high": np.linspace(101, 112, 30),
                "low": np.linspace(99, 110, 30),
                "close": np.linspace(100, 111, 30),
                "volume": np.full(30, 500.0),
            }
        )
        win = _evaluate_trade(bars, 100.0, 108.0, 97.0, "long")
        self.assertEqual(win["outcome"], "win")
        self.assertTrue(win["target_hit"])
        loss = _evaluate_trade(bars, 100.0, 92.0, 105.0, "short")
        self.assertEqual(loss["outcome"], "loss")
        self.assertTrue(loss["invalidation_hit"])


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="aureus-test-"))
        self.store = Store(self.tmp / "test.db")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_journal_roundtrip(self) -> None:
        analysis = {
            "symbol": "BTCUSD",
            "timeframe": "5m",
            "generated_at": 1_700_000_000,
            "price": 30_000.0,
            "bias": "bullish",
            "score": 42.0,
            "confidence": 63.0,
            "regime": "bullish normal-vol",
            "structure": {"trend": "bullish"},
            "trap": {"risk_score": 20, "bias": "none"},
            "forward": {"p_up": 58.0, "horizon_bars": 12},
            "scenarios": [{"direction": "long", "entry": 30_000, "invalidation": 29_700, "targets": [{"price": 30_600}]}],
            "factors": [{"name": "structure", "contribution": 0.2}],
            "features": {},
        }
        analysis_id = self.store.record_analysis(analysis)
        self.assertIsNotNone(analysis_id)
        open_rows = self.store.open_analyses("5m")
        self.assertEqual(len(open_rows), 1)
        self.store.resolve_analysis(analysis_id, "win", 1, 1.8, True, False)
        stats = self.store.stats()
        self.assertEqual(stats["resolved"], 1)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["hit_rate"], 100.0)

    def test_factor_weights_move(self) -> None:
        for _ in range(6):
            self.store.update_factor("structure", "range rotation", True, 0.5)
        rows = self.store.get_factor_rows("range rotation")
        self.assertIn("structure", rows)
        self.assertGreater(rows["structure"]["weight"], 1.0)
        self.assertEqual(rows["structure"]["trials"], 6)

    def test_news_dedupe(self) -> None:
        item = {
            "ts": 1_700_000_000,
            "source": "test",
            "title": "ETF inflow record",
            "url": "https://example.com/a",
            "summary": "summary",
            "sentiment": "bullish",
            "importance": 10,
            "symbols": ["BTC"],
        }
        self.assertEqual(self.store.upsert_news([item]), 1)
        self.assertEqual(self.store.upsert_news([item]), 0)
        self.assertEqual(len(self.store.news()), 1)

    def test_rss_bytes_preserve_xml_encoding(self) -> None:
        content = (
            '<?xml version="1.0" encoding="UTF-8"?><rss><channel>'
            "<item><title>Friday’s Fed update</title>"
            "<link>https://example.com/feed</link><pubDate>Sat, 06 Dec 2025 12:00:00 GMT</pubDate>"
            "</item></channel></rss>"
        ).encode("utf-8")
        items = parse_feed(content, "Test", 2)
        self.assertEqual(len(items), 1)
        self.assertIn("Friday’s", items[0]["title"])

    def test_bearish_calibration_alignment(self) -> None:
        rows = [
            {
                "bias": "bearish",
                "p_up": 70.0,
                "outcome_direction": -1,
                "outcome": "win",
            }
        ]
        calibration = _calibration(rows)
        bucket = next(row for row in calibration if row["bucket"] == "0-39%")
        self.assertEqual(bucket["samples"], 1)
        self.assertEqual(bucket["predicted_up_pct"], 30.0)
        self.assertEqual(bucket["actual_up_pct"], 100.0)


class LearningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="aureus-learn-"))
        self.store = Store(self.tmp / "learn.db")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_resolve_open_win(self) -> None:
        start = 1_700_000_000
        analysis = {
            "symbol": "BTCUSD",
            "timeframe": "5m",
            "generated_at": start,
            "price": 100.0,
            "bias": "bullish",
            "score": 40.0,
            "confidence": 60.0,
            "regime": "bullish normal-vol",
            "structure": {"trend": "bullish"},
            "trap": {"risk_score": 10, "bias": "none"},
            "forward": {"p_up": 62.0, "horizon_bars": 5},
            "scenarios": [
                {
                    "direction": "long",
                    "entry": 100.0,
                    "invalidation": 95.0,
                    "targets": [{"price": 110.0}],
                }
            ],
            "factors": [{"name": "structure", "contribution": 0.5}],
            "features": {},
        }
        self.assertIsNotNone(self.store.record_analysis(analysis))
        times = start + np.arange(12) * 300
        close = np.linspace(100, 112, 12)
        frame = pd.DataFrame(
            {
                "time": times,
                "open": close - 0.5,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
                "volume": np.full(12, 500.0),
            }
        )
        engine = LearningEngine(self.store)
        resolved = engine.resolve_open({"5m": frame})
        self.assertEqual(resolved, 1)
        stats = self.store.stats()
        self.assertEqual(stats["resolved"], 1)
        self.assertEqual(stats["wins"], 1)
        self.assertEqual(stats["hit_rate"], 100.0)


class LiveFeedTests(unittest.TestCase):
    def test_book_sequence_gap_clears_state_without_event_loop(self) -> None:
        feed = DeltaLiveFeed("BTCUSD")
        feed._handle_book_updates(
            {"action": "snapshot", "seq": 10, "b": [["50000", "5"]], "a": [["50010", "4"]]}
        )
        self.assertEqual(len(feed.book["bids"]), 1)
        # Sequence jump should safely clear internal state without crashing outside an async loop.
        feed._handle_book_updates(
            {"action": "update", "seq": 15, "b": [["50001", "2"]], "a": [["50011", "3"]]}
        )
        self.assertEqual(feed._book_seq, None)
        self.assertEqual(feed._book_state, {"bids": {}, "asks": {}})


if __name__ == "__main__":
    unittest.main()
