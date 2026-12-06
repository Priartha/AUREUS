from __future__ import annotations

"""Deep order-flow / liquidity forensics.

Everything here is derived from observable public data: the trade tape, the
aggregated L2 book and the OHLCV series. The module does not claim to see
hidden orders; it measures the footprints those orders leave behind
(absorption, exhaustion, pulled liquidity, thin-side vacuums, block flow).
"""

from typing import Any

import numpy as np
import pandas as pd

CONTRACT_VALUE = 0.001


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _safe(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if np.isfinite(number) else default


def _slope(series: pd.Series, window: int) -> float:
    if len(series) <= window:
        return 0.0
    return float(series.iloc[-1] - series.iloc[-1 - window])


def _slippage(levels: list[dict[str, Any]], mid: float, notional: float, side: str) -> float:
    """Average fill price in bp for a market order of ``notional`` USD."""
    remaining = notional
    cost = 0.0
    filled = 0.0
    for level in levels:
        price = float(level["price"])
        size = float(level["size"]) * CONTRACT_VALUE
        available = price * size
        take = min(remaining, available)
        if take <= 0:
            continue
        cost += take
        filled += take / price
        remaining -= take
        if remaining <= 1e-9:
            break
    if filled <= 0:
        return 999.0
    average = cost / filled
    if side == "buy":
        return (average - mid) / mid * 10000
    return (mid - average) / mid * 10000


def _book_depth(book: dict[str, Any] | None, price: float, atr: float) -> dict[str, Any]:
    if not book:
        return {}
    bids = sorted(book.get("bids") or [], key=lambda l: float(l["price"]), reverse=True)
    asks = sorted(book.get("asks") or [], key=lambda l: float(l["price"]))
    if not bids or not asks:
        return {}
    best_bid = float(bids[0]["price"])
    best_ask = float(asks[0]["price"])
    mid = (best_bid + best_ask) / 2

    def notional(levels: list[dict[str, Any]], band: float, side: str) -> float:
        total = 0.0
        for level in levels:
            level_price = float(level["price"])
            distance = (mid - level_price) / mid if side == "bid" else (level_price - mid) / mid
            if 0 <= distance <= band:
                total += level_price * float(level["size"]) * CONTRACT_VALUE
        return total

    bands = {"5bp": 0.0005, "10bp": 0.001, "25bp": 0.0025, "50bp": 0.005}
    depth = {
        label: {
            "bid": round(notional(bids, band, "bid")),
            "ask": round(notional(asks, band, "ask")),
        }
        for label, band in bands.items()
    }
    bid25 = depth["25bp"]["bid"]
    ask25 = depth["25bp"]["ask"]
    total25 = bid25 + ask25
    imbalance25 = (bid25 - ask25) / total25 * 100 if total25 else 0.0

    def vacuum(levels: list[dict[str, Any]], side: str) -> dict[str, Any] | None:
        prices = sorted({float(level["price"]) for level in levels})
        if len(prices) < 3:
            return None
        gaps = np.diff(prices)
        idx = int(np.argmax(gaps))
        gap = float(gaps[idx])
        if gap <= 0:
            return None
        anchor = prices[idx] if side == "ask" else prices[idx + 1]
        return {
            "side": side,
            "gap": round(gap, 2),
            "gap_bp": round(gap / mid * 10000, 1),
            "from": round(prices[idx], 2),
            "to": round(prices[idx + 1], 2),
            "anchor": round(anchor, 2),
            "distance_pct": round((anchor - mid) / mid * 100, 3),
        }

    upper = [level for level in asks if float(level["price"]) > mid]
    lower = [level for level in bids if float(level["price"]) < mid]
    vacuums = [vacuum(upper, "ask"), vacuum(lower, "bid")]
    vacuums = [item for item in vacuums if item]

    return {
        "mid": round(mid, 2),
        "spread_bp": round((best_ask - best_bid) / mid * 10000, 2),
        "depth": depth,
        "imbalance_25bp": round(imbalance25, 1),
        "thin_side": "ask" if ask25 < bid25 * 0.72 else "bid" if bid25 < ask25 * 0.72 else "balanced",
        "slippage_bp": {
            "buy_1m": round(_slippage(asks, mid, 1_000_000, "buy"), 2),
            "sell_1m": round(_slippage(bids, mid, 1_000_000, "sell"), 2),
            "buy_5m": round(_slippage(asks, mid, 5_000_000, "buy"), 2),
            "sell_5m": round(_slippage(bids, mid, 5_000_000, "sell"), 2),
        },
        "vacuums": vacuums,
        "levels": {"bids": len(bids), "asks": len(asks)},
    }


def _footprint(trades: pd.DataFrame, close: float, atr: float) -> dict[str, Any]:
    if trades is None or trades.empty or "notional" not in trades:
        return {}
    frame = trades.copy()
    frame["side"] = frame["side"].astype(str)
    low, high = float(frame["price"].min()), float(frame["price"].max())
    if high <= low:
        return {"bins": [], "absorption": "none"}
    bins = min(26, max(10, int(len(frame) / 14)))
    edges = np.linspace(low, high, bins + 1)
    rows: list[dict[str, Any]] = []
    for idx in range(bins):
        lower, upper = edges[idx], edges[idx + 1]
        if idx == bins - 1:
            chunk = frame[(frame["price"] >= lower) & (frame["price"] <= upper)]
        else:
            chunk = frame[(frame["price"] >= lower) & (frame["price"] < upper)]
        if chunk.empty:
            continue
        buy = float(chunk.loc[chunk["side"] == "buy", "notional"].sum())
        sell = float(chunk.loc[chunk["side"] == "sell", "notional"].sum())
        total = buy + sell
        rows.append(
            {
                "low": round(lower, 2),
                "high": round(upper, 2),
                "mid": round((lower + upper) / 2, 2),
                "buy": round(buy),
                "sell": round(sell),
                "total": round(total),
                "delta": round(buy - sell),
                "delta_pct": round((buy - sell) / total * 100, 1) if total else 0.0,
            }
        )
    if not rows:
        return {"bins": [], "absorption": "none"}
    poc = max(rows, key=lambda row: row["total"])
    total_notional = sum(row["total"] for row in rows) or 1.0
    near = [row for row in rows if abs(row["mid"] - close) <= atr * 0.9]
    bid_absorption = [row for row in near if row["mid"] <= close and row["sell"] > row["buy"] * 1.18]
    ask_absorption = [row for row in near if row["mid"] >= close and row["buy"] > row["sell"] * 1.18]
    absorption = "none"
    if bid_absorption and close >= float(frame["price"].min()) + atr * 0.6:
        absorption = "bid absorption"
    elif ask_absorption and close <= float(frame["price"].max()) - atr * 0.6:
        absorption = "ask absorption"
    top = sorted(rows, key=lambda row: row["total"], reverse=True)[:5]
    return {
        "bins": rows,
        "poc": poc["mid"],
        "poc_delta_pct": poc["delta_pct"],
        "poc_share_pct": round(poc["total"] / total_notional * 100, 1),
        "absorption": absorption,
        "absorption_zones": [
            {"price": row["mid"], "side": "bid" if row in bid_absorption else "ask", "notional": row["total"]}
            for row in (bid_absorption + ask_absorption)[:4]
        ],
        "top_nodes": top,
    }


def _tape(trades: pd.DataFrame | None) -> dict[str, Any]:
    if trades is None or trades.empty or "notional" not in trades:
        return {"available": False}
    frame = trades.copy()
    frame["side"] = frame["side"].astype(str)
    frame["notional"] = pd.to_numeric(frame["notional"], errors="coerce").fillna(0)
    frame = frame[frame["notional"] > 0]
    if frame.empty:
        return {"available": False}
    buy = frame[frame["side"] == "buy"]
    sell = frame[frame["side"] == "sell"]
    buy_notional = float(buy["notional"].sum())
    sell_notional = float(sell["notional"].sum())
    total = buy_notional + sell_notional
    values = frame["notional"].to_numpy()
    p95 = float(np.percentile(values, 95))
    block_floor = max(100_000.0, p95)
    blocks = frame[frame["notional"] >= block_floor]
    block_buy = float(blocks.loc[blocks["side"] == "buy", "notional"].sum())
    block_sell = float(blocks.loc[blocks["side"] == "sell", "notional"].sum())
    block_total = block_buy + block_sell
    window = int(frame["time"].max() - frame["time"].min()) if len(frame) > 1 else 0
    largest = frame.nlargest(6, "notional")
    same_price = frame.groupby("price")["notional"].agg(["count", "sum"]).sort_values("sum", ascending=False)
    concentrated = same_price.head(1)
    return {
        "available": True,
        "window_seconds": window,
        "trades": int(len(frame)),
        "prints_per_min": round(len(frame) / max(window, 1) * 60, 1),
        "buy_notional": round(buy_notional),
        "sell_notional": round(sell_notional),
        "notional": round(total),
        "delta_notional": round(buy_notional - sell_notional),
        "delta_pct": round((buy_notional - sell_notional) / total * 100, 1) if total else 0.0,
        "buy_ratio": round(len(buy) / len(frame) * 100, 1),
        "avg_notional": round(total / len(frame)),
        "median_notional": round(float(np.median(values))),
        "p95_notional": round(p95),
        "max_notional": round(float(values.max())),
        "block_floor": round(block_floor),
        "block_share_pct": round(block_total / total * 100, 1) if total else 0.0,
        "block_delta_notional": round(block_buy - block_sell),
        "block_delta_pct": round((block_buy - block_sell) / block_total * 100, 1) if block_total else 0.0,
        "block_side": "buyers" if block_buy > block_sell else "sellers",
        "concentration_pct": round(float(concentrated["sum"].iloc[0]) / total * 100, 1) if total else 0.0,
        "concentration_price": round(float(concentrated.index[0]), 2),
        "unique_prices": int(frame["price"].nunique()),
        "dominant": "buyers" if buy_notional > sell_notional else "sellers",
        "large_prints": [
            {
                "time": int(row.time),
                "price": round(float(row.price), 2),
                "size": round(float(row.size), 2),
                "side": row.side,
                "notional": round(float(row.notional)),
            }
            for row in largest.itertuples(index=False)
        ],
    }


def _cvd(df: pd.DataFrame) -> dict[str, Any]:
    if "cvd" not in df or len(df) < 30:
        return {"available": False}
    close_slope_5 = _slope(df["close"], 5)
    close_slope_20 = _slope(df["close"], 20)
    close_slope_60 = _slope(df["close"], 60)
    cvd_5 = _slope(df["cvd"], 5)
    cvd_20 = _slope(df["cvd"], 20)
    cvd_60 = _slope(df["cvd"], 60)
    atr = _safe(df["atr"].iloc[-1], 1.0)

    def divergence(price_slope: float, flow_slope: float) -> str:
        if price_slope > atr * 0.25 and flow_slope < 0:
            return "bearish"
        if price_slope < -atr * 0.25 and flow_slope > 0:
            return "bullish"
        return "none"

    divergent = {
        "5": divergence(close_slope_5, cvd_5),
        "20": divergence(close_slope_20, cvd_20),
        "60": divergence(close_slope_60, cvd_60),
    }
    active = [window for window, value in divergent.items() if value != "none"]
    direction = divergent[active[0]] if active else "none"
    delta_proxy = df["delta_proxy"]
    dz = _safe(delta_proxy.iloc[-1]) / max(float(delta_proxy.tail(50).std(ddof=0) or 0), 1e-9)
    streak = 0
    for value in reversed(delta_proxy.tail(10).to_list()):
        if value > 0 and streak >= 0:
            streak += 1
        elif value < 0 and streak <= 0:
            streak -= 1
        else:
            break
    return {
        "available": True,
        "cvd": round(float(df["cvd"].iloc[-1]), 1),
        "slopes": {
            "5": round(cvd_5, 1),
            "20": round(cvd_20, 1),
            "60": round(cvd_60, 1),
        },
        "price_slopes": {
            "5": round(close_slope_5, 2),
            "20": round(close_slope_20, 2),
            "60": round(close_slope_60, 2),
        },
        "divergence": divergent,
        "active_divergence": direction,
        "active_windows": active,
        "delta_z": round(dz, 2),
        "delta_streak": streak,
        "exhaustion": abs(streak) >= 4 and abs(dz) < 0.8,
    }


def analyze_orderflow(
    df: pd.DataFrame,
    trades: pd.DataFrame | None,
    book: dict[str, Any] | None,
    book_findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    close = float(df["close"].iloc[-1])
    atr = _safe(df["atr"].iloc[-1], close * 0.004) or close * 0.004
    tape = _tape(trades)
    cvd = _cvd(df)
    depth = _book_depth(book, close, atr)
    footprint = _footprint(trades, close, atr) if trades is not None else {}

    signals: list[dict[str, Any]] = []

    def add(
        name: str,
        direction: str,
        strength: float,
        category: str,
        evidence: str,
        price_hint: float | None = None,
    ) -> None:
        signals.append(
            {
                "name": name,
                "direction": direction,
                "strength": int(round(_clamp(strength, 0, 100))),
                "category": category,
                "evidence": evidence,
                "price": round(price_hint, 2) if price_hint else None,
            }
        )

    if tape.get("available"):
        delta_pct = float(tape["delta_pct"])
        if abs(delta_pct) >= 8:
            add(
                "Aggressive buyers control the tape" if delta_pct > 0 else "Aggressive sellers control the tape",
                "bullish" if delta_pct > 0 else "bearish",
                38 + min(46, abs(delta_pct) * 1.7),
                "tape",
                f"Taker delta {delta_pct:+.1f}% on {tape['trades']} prints; "
                f"{tape['dominant']} paid the spread.",
                close,
            )
        if tape["block_share_pct"] >= 22 and abs(tape["block_delta_pct"]) >= 10:
            add(
                "Block flow is net buying" if tape["block_delta_pct"] > 0 else "Block flow is net selling",
                "bullish" if tape["block_delta_pct"] > 0 else "bearish",
                34 + min(40, abs(tape["block_delta_pct"]) * 0.9),
                "blocks",
                f"Prints ≥ {tape['block_floor']:,.0f} USD are {tape['block_share_pct']:.1f}% of notional "
                f"and net {tape['block_delta_pct']:+.1f}% to the {tape['block_side']}.",
                tape["concentration_price"],
            )
        if float(tape["concentration_pct"]) >= 26:
            add(
                "Tape volume concentrated at one price",
                "neutral",
                30 + min(30, float(tape["concentration_pct"]) * 0.4),
                "absorption",
                f"{tape['concentration_pct']:.1f}% of traded notional printed at "
                f"{tape['concentration_price']:,.1f} — a single passive participant may be absorbing.",
                tape["concentration_price"],
            )

    if footprint:
        if footprint.get("absorption") == "bid absorption":
            add(
                "Passive bid absorbing sell aggression",
                "bullish",
                46,
                "absorption",
                f"Sell prints dominate the value node near {footprint.get('poc', close):,.1f} "
                "while price holds above the session low.",
                footprint.get("poc"),
            )
        elif footprint.get("absorption") == "ask absorption":
            add(
                "Passive offer absorbing buy aggression",
                "bearish",
                46,
                "absorption",
                f"Buy prints dominate the value node near {footprint.get('poc', close):,.1f} "
                "while price stalls below the session high.",
                footprint.get("poc"),
            )

    if cvd.get("available"):
        active = cvd.get("active_divergence", "none")
        if active != "none":
            windows = ", ".join(f"{w}-bar" for w in cvd.get("active_windows", []))
            add(
                "Bullish price/flow divergence" if active == "bullish" else "Bearish price/flow divergence",
                active,
                44 + min(24, len(cvd.get("active_windows", [])) * 7),
                "cvd",
                f"The candle-flow proxy diverges from price on {windows}; verify with signed trade-tape delta.",
                close,
            )
        if cvd.get("exhaustion"):
            direction = "bearish" if cvd["delta_streak"] > 0 else "bullish"
            add(
                "Aggressor exhaustion",
                direction,
                40,
                "cvd",
                f"{abs(cvd['delta_streak'])} consecutive bars of one-sided delta with z "
                f"{cvd['delta_z']:+.2f} — the dominant side is losing conviction.",
                close,
            )

    if depth:
        imbalance = float(depth["imbalance_25bp"])
        if abs(imbalance) >= 20:
            add(
                "Bid-heavy book" if imbalance > 0 else "Ask-heavy book",
                "bullish" if imbalance > 0 else "bearish",
                28 + min(30, abs(imbalance) * 0.55),
                "book",
                f"25bp depth imbalance {imbalance:+.1f}% with "
                f"{depth['thin_side']} side thinner.",
                close,
            )
        if depth["thin_side"] != "balanced" and min(
            depth["slippage_bp"]["buy_1m"], depth["slippage_bp"]["sell_1m"]
        ) < 12:
            thin = depth["thin_side"]
            add(
                "Ask-side liquidity vacuum" if thin == "ask" else "Bid-side liquidity vacuum",
                "bullish" if thin == "ask" else "bearish",
                32,
                "liquidity",
                f"The {thin} side is thin: 1M USD slippage is "
                f"{depth['slippage_bp']['buy_1m'] if thin == 'ask' else depth['slippage_bp']['sell_1m']:.1f}bp "
                "in that direction, leaving a vacuum for a fast move.",
                close,
            )
        for vacuum in depth.get("vacuums", [])[:1]:
            if vacuum["gap_bp"] >= 6 and abs(vacuum["distance_pct"]) <= 1.2:
                add(
                    "Liquidity gap above" if vacuum["side"] == "ask" else "Liquidity gap below",
                    "bullish" if vacuum["side"] == "ask" else "bearish",
                    30,
                    "liquidity",
                    f"A {vacuum['gap_bp']:.1f}bp price gap sits between "
                    f"{vacuum['from']:,.1f} and {vacuum['to']:,.1f}.",
                    vacuum["anchor"],
                )

    for finding in book_findings or []:
        add(
            finding.get("title", "Pulled liquidity"),
            finding.get("direction", "neutral"),
            42 + float(finding.get("confidence", 0.5)) * 30,
            "book",
            finding.get("evidence", "Liquidity was pulled from the book."),
            finding.get("level"),
        )

    bullish = sum(item["strength"] for item in signals if item["direction"] == "bullish")
    bearish = sum(item["strength"] for item in signals if item["direction"] == "bearish")
    net = bullish - bearish
    if abs(net) < max(bullish, bearish) * 0.18:
        bias = "balanced"
    else:
        bias = "bullish" if net > 0 else "bearish"

    return {
        "available": bool(tape.get("available") or depth),
        "tape": tape,
        "cvd": cvd,
        "book": depth,
        "footprint": footprint,
        "signals": signals,
        "bias": bias,
        "net_score": int(round(net)),
        "bullish_score": int(round(bullish)),
        "bearish_score": int(round(bearish)),
        "read": (
            f"Order flow reads {bias} (net {net:+.0f}); "
            f"{len(signals)} footprints active."
            if signals
            else "No decisive order-flow footprint in the current window."
        ),
    }
