from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np
import pandas as pd

from .backtest import walk_forward
from .cross_asset import CrossAssetService
from .indicators import enrich
from .orderflow import analyze_orderflow
from .patterns import analyze_patterns
from .quant import analyze_quant
from .structure import analyze_structure
from .traps import BookMemory, detect_traps, move_ledger
from .volume import auction_state, naked_pocs


TF_LABEL = {
    "1m": "1m",
    "3m": "3m",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "2h": "2H",
    "4h": "4H",
    "6h": "6H",
    "12h": "12H",
    "1d": "1D",
}
TF_SECONDS = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
}
HORIZON = {"1m": 20, "3m": 16, "5m": 12, "15m": 12, "30m": 10, "1h": 10, "2h": 8, "4h": 8, "6h": 6, "12h": 6, "1d": 5}


def analyze_terminal(
    bundle: dict[str, Any],
    cross_asset: dict[str, Any],
    weight_provider: Callable[[str], dict[str, float]],
    book_memory: BookMemory,
    news_digest: dict[str, Any],
) -> dict[str, Any]:
    resolution = bundle["resolution"]
    df = enrich(bundle["candles"], resolution)
    if len(df) < 40:
        raise ValueError("Insufficient candles for analysis")

    ticker = bundle.get("ticker") or {}
    structure = analyze_structure(df)
    quant = analyze_quant(df, structure, resolution, bundle.get("trades"))
    patterns = analyze_patterns(df, structure)
    auction = auction_state(df, bundle.get("trades"), bundle.get("orderbook"))
    book_findings = book_memory.update(
        bundle.get("symbol", "BTCUSD"),
        auction.get("orderbook", {}),
        float(df["close"].iloc[-1]),
    )
    orderflow = analyze_orderflow(
        df,
        bundle.get("trades"),
        bundle.get("orderbook"),
        book_findings,
    )
    book_summary = book_memory.summary(bundle.get("symbol", "BTCUSD"))
    if book_summary and orderflow.get("book"):
        orderflow["book"]["persistence"] = book_summary
    positioning = _positioning(df, ticker, bundle.get("derivatives") or {})
    trap = detect_traps(
        df,
        structure,
        auction,
        positioning,
        cross_asset,
        book_findings,
        orderflow,
    )
    mtf = _multi_timeframe(bundle, structure.get("trend", "neutral"))
    levels = _levels(bundle, df, auction, structure, ticker)
    analog = _analog_stats(df, HORIZON.get(resolution, 12))
    session_stats = _session_stats(df)
    provisional_regime = _regime(df, structure, auction, positioning, trap)
    backtest = walk_forward(df, HORIZON.get(resolution, 12), weight_provider, lookback=950)
    learned_weights = weight_provider(provisional_regime) if weight_provider else {}
    priors: dict[str, float] = {}
    if backtest.get("available"):
        by_regime = backtest.get("factor_weights_by_regime") or {}
        match = next(
            (
                key
                for key in by_regime
                if provisional_regime.startswith(key) or key.startswith(provisional_regime)
            ),
            None,
        )
        priors = by_regime.get(match, {}) if match else {}
        if not priors:
            priors = backtest.get("factor_weights") or {}
    for name, multiplier in priors.items():
        learned_weights.setdefault(name, multiplier)
    factors = _factors(
        df,
        structure,
        auction,
        positioning,
        trap,
        cross_asset,
        mtf,
        learned_weights,
        orderflow,
        quant,
        patterns,
    )
    raw_score = sum(f["contribution"] for f in factors) * 100
    score = float(max(-100, min(100, raw_score)))
    provisional_bias = "bullish" if score >= 16 else "bearish" if score <= -16 else "neutral"
    regime = _regime(df, structure, auction, positioning, trap, score)
    forward = _forward_map(
        df,
        score,
        provisional_bias,
        structure,
        auction,
        positioning,
        trap,
        levels,
        mtf,
        analog,
        cross_asset,
        resolution,
        orderflow,
        backtest,
        quant,
        patterns,
    )
    bias = _final_bias(score, forward.get("p_up", 50.0), forward.get("p_down", 50.0))
    if bias != provisional_bias:
        forward = _forward_map(
            df,
            score,
            bias,
            structure,
            auction,
            positioning,
            trap,
            levels,
            mtf,
            analog,
            cross_asset,
            resolution,
            orderflow,
            backtest,
            quant,
            patterns,
        )
    confidence = _confidence(score, analog, mtf, trap, forward, bundle, backtest, quant)
    scenarios = _scenarios(
        df,
        score,
        bias,
        structure,
        levels,
        forward,
        trap,
        confidence,
    )
    hidden = _hidden_signals(
        structure,
        auction,
        positioning,
        trap,
        cross_asset,
        analog,
        levels,
        news_digest,
        orderflow,
        session_stats,
        quant,
        patterns,
    )
    ledger = move_ledger(df, structure, auction, limit=48)
    features = {
        "rsi14": round(float(df["rsi14"].iloc[-1]), 2),
        "atr_pct": round(float(df["atr_pct"].iloc[-1]), 3),
        "rv_rank": round(float(df["rv_rank"].iloc[-1]), 1),
        "vol_z": round(float(df["vol_z"].iloc[-1]), 2),
        "range_position": structure["range"]["position_pct"],
        "ema_spread_atr": round(
            float((df["ema21"].iloc[-1] - df["ema50"].iloc[-1]) / max(df["atr"].iloc[-1], 1e-9)), 2
        ),
        "funding_pct": positioning.get("funding_rate_pct"),
        "oi_change_6h_pct": positioning.get("oi_change_6h_pct"),
        "trap_risk": trap["risk_score"],
        "mtf_score": mtf["score"],
        "cross_asset_regime": cross_asset.get("risk_regime"),
        "analog_up_rate": analog.get("up_rate"),
        "hurst": quant.get("hurst"),
        "vwap_z": (quant.get("vwap_bands") or {}).get("z"),
        "vpin": (quant.get("microstructure") or {}).get("vpin"),
        "pattern_score": patterns.get("score"),
    }
    data_quality = _data_quality(bundle, cross_asset, df, patterns)
    final = {
        "symbol": bundle.get("symbol", "BTCUSD"),
        "timeframe": resolution,
        "timeframe_label": TF_LABEL.get(resolution, resolution),
        "generated_at": int(time.time()),
        "price": round(float(df["close"].iloc[-1]), 2),
        "change_24h_pct": _num(ticker.get("ltp_change_24h")),
        "change_bar_pct": round(float(df["ret"].iloc[-1] * 100), 3),
        "ticker": ticker,
        "regime": regime,
        "bias": bias,
        "score": round(score, 1),
        "confidence": confidence,
        "confidence_label": _confidence_label(confidence),
        "structure": structure,
        "quant": quant,
        "patterns": patterns,
        "auction": auction,
        "orderflow": orderflow,
        "positioning": positioning,
        "trap": trap,
        "cross_asset": cross_asset,
        "mtf": mtf,
        "levels": levels,
        "analog": analog,
        "session_stats": session_stats,
        "forward": forward,
        "factors": factors,
        "scenarios": scenarios,
        "hidden": hidden,
        "backtest": backtest,
        "move_ledger": ledger,
        "news": news_digest,
        "features": features,
        "data_quality": data_quality,
        "candles": _chart_candles(df),
        "overlays": _overlays(df),
        "notes": _research_notes(score, bias, regime, trap, forward),
    }
    final["brief"] = _deterministic_brief(final)
    return final


def _chart_candles(df: pd.DataFrame) -> list[dict[str, Any]]:
    tail = df.tail(420)
    return [
        {
            "time": int(row.time),
            "open": round(float(row.open), 2),
            "high": round(float(row.high), 2),
            "low": round(float(row.low), 2),
            "close": round(float(row.close), 2),
            "volume": round(float(row.volume), 2),
        }
        for row in tail.itertuples(index=False)
    ]


def _overlays(df: pd.DataFrame) -> dict[str, list[dict[str, float]]]:
    tail = df.tail(420)
    return {
        "ema21": [{"time": int(t), "value": round(float(v), 2)} for t, v in zip(tail["time"], tail["ema21"]) if np.isfinite(v)],
        "ema50": [{"time": int(t), "value": round(float(v), 2)} for t, v in zip(tail["time"], tail["ema50"]) if np.isfinite(v)],
        "ema200": [{"time": int(t), "value": round(float(v), 2)} for t, v in zip(tail["time"], tail["ema200"]) if np.isfinite(v)],
        "vwap": [{"time": int(t), "value": round(float(v), 2)} for t, v in zip(tail["time"], tail["vwap"]) if np.isfinite(v)],
    }


def _positioning(
    df: pd.DataFrame, ticker: dict[str, Any], derivatives: dict[str, pd.DataFrame]
) -> dict[str, Any]:
    oi_frame = derivatives.get("oi")
    funding_frame = derivatives.get("funding")
    mark_frame = derivatives.get("mark")
    oi = _num(ticker.get("oi"))
    funding = _num(ticker.get("funding_rate"))
    mark = _num(ticker.get("mark_price")) or float(df["close"].iloc[-1])
    spot = _num(ticker.get("spot_price")) or mark
    basis_bp = _num(ticker.get("mark_basis"))
    if basis_bp is not None:
        basis_bp = basis_bp * 10000
    elif spot:
        basis_bp = (mark / spot - 1) * 10000

    oi_changes: dict[str, float | None] = {}
    funding_z = 0.0
    funding_pct = 50.0
    oi_history = []
    if oi_frame is not None and not oi_frame.empty:
        oi_series = oi_frame["close"].astype(float)
        oi = oi or float(oi_series.iloc[-1])
        for label, bars in (("1h", 1), ("6h", 6), ("24h", 24)):
            if len(oi_series) > bars:
                oi_changes[f"oi_change_{label}_pct"] = round(
                    (float(oi_series.iloc[-1]) / float(oi_series.iloc[-1 - bars]) - 1) * 100, 2
                )
        oi_history = [
            {"time": int(t), "value": round(float(v), 2)}
            for t, v in zip(oi_frame["time"].tail(48), oi_series.tail(48))
        ]
    if funding_frame is not None and not funding_frame.empty:
        funding_series = funding_frame["close"].astype(float)
        funding = funding if funding is not None else float(funding_series.iloc[-1])
        std = float(funding_series.tail(72).std(ddof=0))
        if std > 1e-12:
            funding_z = round((float(funding_series.iloc[-1]) - float(funding_series.tail(72).mean())) / std, 2)
        funding_pct = round(float((funding_series.tail(72) <= float(funding_series.iloc[-1])).mean() * 100), 1)

    price_6h = _pct_change(df, "6h")
    price_24h = _pct_change(df, "24h")
    oi_6h = oi_changes.get("oi_change_6h_pct")
    matrix = "balanced"
    matrix_note = "Price and open interest are not giving a clear positioning signal."
    if price_6h is not None and oi_6h is not None:
        if price_6h > 0.15 and oi_6h > 0.4:
            matrix = "new longs"
            matrix_note = "Price and OI rising together: new long exposure, continuation fuel but also crowded-long risk."
        elif price_6h > 0.15 and oi_6h < -0.4:
            matrix = "short covering"
            matrix_note = "Price rising while OI falls: the move is being driven by shorts closing, not fresh demand."
        elif price_6h < -0.15 and oi_6h > 0.4:
            matrix = "new shorts"
            matrix_note = "Price falling while OI rises: new short exposure, continuation pressure but squeeze fuel."
        elif price_6h < -0.15 and oi_6h < -0.4:
            matrix = "long liquidation"
            matrix_note = "Price and OI falling together: leveraged longs are being flushed / deleveraged."
    crowding = "balanced"
    if funding_z > 1.0:
        crowding = "longs crowded"
    elif funding_z < -1.0:
        crowding = "shorts crowded"
    return {
        "mark_price": round(mark, 2),
        "spot_price": round(spot, 2),
        "basis_bp": round(basis_bp, 2) if basis_bp is not None else None,
        "funding_rate_pct": round(funding, 6) if funding is not None else None,
        "funding_annualized_pct": round(funding * 1095, 2) if funding is not None else None,
        "funding_z": funding_z,
        "funding_percentile": funding_pct,
        "funding_interpretation": _funding_note(funding, funding_pct),
        "oi": round(oi, 2) if oi is not None else None,
        "oi_value_usd": _num(ticker.get("oi_value_usd")),
        "oi_changes": oi_changes,
        "oi_change_6h_pct": oi_changes.get("oi_change_6h_pct"),
        "oi_change_24h_pct": oi_changes.get("oi_change_24h_pct"),
        "price_change_6h_pct": price_6h,
        "price_change_24h_pct": price_24h,
        "matrix": matrix,
        "matrix_note": matrix_note,
        "crowding": crowding,
        "oi_history": oi_history,
        "mark_premium_bp": round((mark / spot - 1) * 10000, 2) if spot else None,
    }


def _funding_note(funding: float | None, percentile: float) -> str:
    if funding is None:
        return "Funding unavailable."
    if percentile >= 85:
        return "Funding is in the top decile of its recent range; longs are paying for leverage."
    if percentile <= 15:
        return "Funding is in the bottom decile; shorts are paying for leverage."
    return "Funding is mid-range; positioning is not extreme."


def _pct_change(df: pd.DataFrame, period: str) -> float | None:
    seconds = {"1h": 3600, "6h": 21600, "24h": 86400}.get(period)
    if not seconds:
        return None
    cutoff = int(df["time"].iloc[-1]) - seconds
    subset = df[df["time"] >= cutoff]
    if len(subset) < 2:
        return None
    return round((float(subset["close"].iloc[-1]) / float(subset["close"].iloc[0]) - 1) * 100, 3)


def _session_stats(df: pd.DataFrame) -> dict[str, Any]:
    """Descriptive session edge from the instrument's own history.

    Asia 00-08, London 08-16, New York 16-24 UTC. This is a base-rate table,
    not a promise: it tells you which session has historically carried the
    directional drift and which one is mean-reverting.
    """
    if len(df) < 120:
        return {"available": False, "note": "Not enough history for session base rates."}
    times = pd.to_datetime(df["time"], unit="s", utc=True)
    hours = times.dt.hour
    returns = df["close"].pct_change()
    windows = {"Asia": (0, 8), "London": (8, 16), "New York": (16, 24)}
    rows: dict[str, dict[str, Any]] = {}
    for name, (start, end) in windows.items():
        mask = (hours >= start) & (hours < end)
        sample = returns[mask].dropna()
        if len(sample) < 20:
            continue
        rows[name] = {
            "bars": int(len(sample)),
            "avg_bp": round(float(sample.mean()) * 10000, 2),
            "hit_rate": round(float((sample > 0).mean()) * 100, 1),
            "vol_bp": round(float(sample.std(ddof=0)) * 10000, 2),
        }
    if not rows:
        return {"available": False, "note": "Session sample is too small."}
    current_hour = int(times.iloc[-1].hour)
    current = next(
        (name for name, (start, end) in windows.items() if start <= current_hour < end),
        "Asia",
    )
    best = max(rows, key=lambda name: rows[name]["avg_bp"])
    worst = min(rows, key=lambda name: rows[name]["avg_bp"])
    return {
        "available": True,
        "sessions": rows,
        "current": current,
        "current_stats": rows.get(current),
        "best": best,
        "worst": worst,
        "note": (
            f"{current} session: {rows[current]['avg_bp']:+.2f}bp average, "
            f"{rows[current]['hit_rate']:.0f}% positive bars. "
            f"Strongest drift: {best}; weakest: {worst}."
        ),
    }


def _multi_timeframe(bundle: dict[str, Any], main_trend: str) -> dict[str, Any]:
    rows = []
    for tf in ("15m", "1h", "4h", "1d"):
        frame = bundle.get(f"tf_{tf}")
        if frame is None or len(frame) < 60:
            continue
        df = enrich(frame, tf)
        structure = analyze_structure(df)
        trend = structure["trend"]
        latest = structure.get("latest_event") or {}
        close = float(df["close"].iloc[-1])
        score = 0.0
        score += 0.45 if trend == "bullish" else -0.45 if trend == "bearish" else 0
        score += 0.22 if close > float(df["ema21"].iloc[-1]) > float(df["ema50"].iloc[-1]) else -0.22 if close < float(df["ema21"].iloc[-1]) < float(df["ema50"].iloc[-1]) else 0
        score += max(-0.18, min(0.18, (float(df["rsi14"].iloc[-1]) - 50) / 100))
        if latest.get("direction") == "bullish":
            score += 0.15
        elif latest.get("direction") == "bearish":
            score -= 0.15
        rows.append(
            {
                "timeframe": tf,
                "label": TF_LABEL[tf],
                "trend": trend,
                "break_state": structure["break_state"],
                "score": round(max(-1, min(1, score)), 2),
                "rsi": round(float(df["rsi14"].iloc[-1]), 1),
                "atr_pct": round(float(df["atr_pct"].iloc[-1]), 3),
                "vwap_distance_pct": round((close / float(df["vwap"].iloc[-1]) - 1) * 100, 2) if float(df["vwap"].iloc[-1]) else 0,
                "last_event": latest.get("text"),
                "last_event_time": latest.get("time"),
                "sequence": structure["sequence"][-5:],
                "support": structure.get("swing_low"),
                "resistance": structure.get("swing_high"),
                "regime": _regime(df, structure, {"absorption": False}, {}, {"risk_score": 0}, score * 50),
            }
        )
    if not rows:
        return {"score": 0, "alignment": "unavailable", "rows": [], "note": "Higher-timeframe feeds unavailable."}
    weights = {"15m": 0.2, "1h": 0.3, "4h": 0.3, "1d": 0.2}
    total_weight = sum(weights.get(row["timeframe"], 0.2) for row in rows)
    score = sum(row["score"] * weights.get(row["timeframe"], 0.2) for row in rows) / max(total_weight, 1e-9)
    same = sum(
        1
        for row in rows
        if (row["trend"] == main_trend and main_trend in {"bullish", "bearish"})
        or (main_trend in {"mixed", "transition", "neutral"} and row["trend"] in {"mixed", "neutral"})
    )
    alignment = "aligned" if same == len(rows) else "partial" if same >= 2 else "conflicted"
    return {
        "score": round(score, 2),
        "alignment": alignment,
        "rows": rows,
        "note": (
            "All watched timeframes agree with the active structure."
            if alignment == "aligned"
            else "Timeframes disagree; treat breakouts as lower conviction until alignment improves."
        ),
    }


def _levels(
    bundle: dict[str, Any],
    df: pd.DataFrame,
    auction: dict[str, Any],
    structure: dict[str, Any],
    ticker: dict[str, Any],
) -> dict[str, Any]:
    close = float(df["close"].iloc[-1])
    hourly = bundle.get("tf_1h")
    quarter = bundle.get("tf_15m")
    day_week = _day_week_levels(hourly if hourly is not None and len(hourly) > 30 else df)
    sessions = _session_levels(quarter)
    profile = auction.get("profile", {})
    levels: list[dict[str, Any]] = []

    def add(label: str, price: float | None, kind: str, note: str, priority: int = 3) -> None:
        if price is None or not np.isfinite(price) or price <= 0:
            return
        if any(abs(price - item["price"]) < close * 0.00035 for item in levels):
            return
        levels.append(
            {
                "label": label,
                "price": round(float(price), 2),
                "kind": kind,
                "note": note,
                "priority": priority,
                "distance_pct": round((float(price) / close - 1) * 100, 2),
                "side": "above" if price > close else "below",
            }
        )

    add("Prior day high", day_week.get("pdh"), "pdh", "Previous UTC session high; buy-side stops often rest above.", 5)
    add("Prior day low", day_week.get("pdl"), "pdl", "Previous UTC session low; sell-side stops often rest below.", 5)
    add("Prior week high", day_week.get("pwh"), "pwh", "Weekly range high; acceptance above changes the weekly auction.", 5)
    add("Prior week low", day_week.get("pwl"), "pwl", "Weekly range low; acceptance below changes the weekly auction.", 5)
    add("Day open", day_week.get("day_open"), "open", "Current UTC session open; intraday control line.", 2)
    add("VWAP", float(df["vwap"].iloc[-1]), "vwap", "Session volume-weighted average price; institutional fill benchmark.", 4)
    add("EMA 21", float(df["ema21"].iloc[-1]), "ema", "Fast trend / dynamic support-resistance.", 3)
    add("EMA 50", float(df["ema50"].iloc[-1]), "ema", "Intermediate trend filter.", 2)
    add("EMA 200", float(df["ema200"].iloc[-1]), "ema", "Higher-timeframe trend spine.", 2)
    add("POC", profile.get("poc"), "poc", "Highest-volume price; auction magnet / acceptance test.", 4)
    add("Value area high", profile.get("vah"), "vah", "Top of the 70% volume value area.", 4)
    add("Value area low", profile.get("val"), "val", "Bottom of the 70% volume value area.", 4)
    untested = naked_pocs(df)
    for item in untested:
        add(item["label"], item["price"], "poc", item["note"], 4)
    add("Swing high", structure.get("swing_high"), "swing", "Most recent structural high; a close above is BOS.", 5)
    add("Swing low", structure.get("swing_low"), "swing", "Most recent structural low; a close below is BOS.", 5)
    for pool in structure.get("liquidity_pools", [])[-4:]:
        add(
            "Equal highs" if pool["kind"] == "high" else "Equal lows",
            pool["price"],
            "liquidity",
            f"{pool['touches']} touches; a liquidity pool / stop cluster.",
            5,
        )
    for sid, session in sessions.items():
        add(f"{sid} high", session.get("high"), "session", f"{sid} session high ({session.get('date')}).", 2)
        add(f"{sid} low", session.get("low"), "session", f"{sid} session low ({session.get('date')}).", 2)
    for value in _round_levels(close):
        add(value["label"], value["price"], "round", "Psychological round-number magnet.", 2)

    levels.sort(key=lambda item: item["price"], reverse=True)
    above = sorted(
        [item for item in levels if close < item["price"] <= close * 1.08],
        key=lambda item: item["price"],
    )
    below = sorted(
        [item for item in levels if close * 0.92 <= item["price"] < close],
        key=lambda item: item["price"],
        reverse=True,
    )
    return {
        "all": levels,
        "above": above[:8],
        "below": below[:8],
        "nearest_resistance": above[0] if above else None,
        "nearest_support": below[0] if below else None,
        "day_week": day_week,
        "sessions": sessions,
        "naked_pocs": untested,
        "round_numbers": _round_levels(close),
    }


def _day_week_levels(df: pd.DataFrame) -> dict[str, Any]:
    times = pd.to_datetime(df["time"], unit="s", utc=True)
    dates = times.dt.date
    unique = sorted(dates.unique())
    result: dict[str, Any] = {}
    if len(unique) >= 2:
        prior = unique[-2] if unique[-1] == datetime.now(timezone.utc).date() else unique[-1]
        prior_rows = df[dates == prior]
        if not prior_rows.empty:
            result.update(
                {
                    "pdh": round(float(prior_rows["high"].max()), 2),
                    "pdl": round(float(prior_rows["low"].min()), 2),
                    "pdc": round(float(prior_rows["close"].iloc[-1]), 2),
                    "prior_day": str(prior),
                }
            )
    current = unique[-1]
    current_rows = df[dates == current]
    if not current_rows.empty:
        result["day_open"] = round(float(current_rows["open"].iloc[0]), 2)
        result["day_high"] = round(float(current_rows["high"].max()), 2)
        result["day_low"] = round(float(current_rows["low"].min()), 2)

    weeks = times.dt.isocalendar()
    week_key = list(zip(weeks.year, weeks.week))
    previous_weeks = sorted(set(week_key), key=lambda item: (item[0], item[1]))
    current_week = week_key[-1]
    prior_weeks = [week for week in previous_weeks if week < current_week]
    if prior_weeks:
        target = prior_weeks[-1]
        mask = [(year, week) == target for year, week in week_key]
        week_rows = df[mask]
        if not week_rows.empty:
            result.update(
                {
                    "pwh": round(float(week_rows["high"].max()), 2),
                    "pwl": round(float(week_rows["low"].min()), 2),
                    "prior_week": f"{target[0]}-W{target[1]:02d}",
                }
            )
    return result


def _session_levels(df: pd.DataFrame | None) -> dict[str, dict[str, Any]]:
    if df is None or df.empty:
        return {}
    times = pd.to_datetime(df["time"], unit="s", utc=True)
    dates = times.dt.date
    unique = sorted(dates.unique())[-2:]
    sessions = []
    for day in unique:
        day_rows = df[dates == day]
        day_times = times[dates == day]
        for name, start, end in (("Asia", 0, 7), ("London", 7, 12), ("New York", 12, 21)):
            mask = (day_times.dt.hour >= start) & (day_times.dt.hour < end)
            rows = day_rows[mask]
            if rows.empty:
                continue
            sessions.append(
                {
                    "name": name,
                    "date": str(day),
                    "high": round(float(rows["high"].max()), 2),
                    "low": round(float(rows["low"].min()), 2),
                    "time": int(rows["time"].iloc[-1]),
                }
            )
    latest_date = str(unique[-1]) if unique else None
    result: dict[str, dict[str, Any]] = {}
    for session in sessions:
        if session["date"] == latest_date:
            result[session["name"]] = session
    return result


def _round_levels(price: float) -> list[dict[str, Any]]:
    candidates = []
    for step in (100, 500, 1000):
        lower = math.floor(price / step) * step
        upper = math.ceil(price / step) * step
        for value in {lower, upper}:
            if value <= 0:
                continue
            candidates.append(
                {
                    "price": float(value),
                    "label": f"{value:,.0f} round",
                    "distance_pct": round((value / price - 1) * 100, 2),
                }
            )
    seen: set[float] = set()
    result = []
    for item in sorted(candidates, key=lambda x: abs(x["price"] - price)):
        if item["price"] in seen:
            continue
        seen.add(item["price"])
        result.append(item)
    return result[:5]


def _analog_stats(df: pd.DataFrame, horizon: int) -> dict[str, Any]:
    if len(df) < 120:
        return {"samples": 0, "up_rate": 50.0, "note": "Not enough history for analog base rates yet."}
    features = pd.DataFrame(
        {
            "rsi": (df["rsi14"] - 50) / 25,
            "rv": (df["rv_rank"] - 50) / 25,
            "volz": df["vol_z"].clip(-2.5, 2.5) / 2,
            "ema": ((df["ema21"] - df["ema50"]) / df["atr"].replace(0, np.nan)).clip(-3, 3),
            "vwap": ((df["close"] - df["vwap"]) / df["atr"].replace(0, np.nan)).clip(-3, 3),
            "trend": np.sign(df["ema21"] - df["ema50"]),
        }
    ).replace([np.inf, -np.inf], np.nan)
    valid = features.notna().all(axis=1)
    feature_values = features[valid]
    current = feature_values.iloc[-1].to_numpy(dtype=float)
    scale = feature_values.std(ddof=0).replace(0, 1).to_numpy(dtype=float)
    standardized = (feature_values.to_numpy(dtype=float) - feature_values.mean().to_numpy(dtype=float)) / scale
    current_z = (current - feature_values.mean().to_numpy(dtype=float)) / scale
    indices = feature_values.index.to_numpy()
    usable = [
        (pos, idx)
        for pos, idx in enumerate(indices)
        if idx + horizon < len(df) and idx < len(df) - horizon
    ]
    if len(usable) < 20:
        return {"samples": 0, "up_rate": 50.0, "note": "Not enough forward samples for analog base rates."}
    distances = []
    for pos, idx in usable:
        distance = float(np.linalg.norm(standardized[pos] - current_z))
        distances.append((distance, int(idx)))
    distances.sort(key=lambda item: item[0])
    selected = distances[:40]
    resolved: list[tuple[float, int, float]] = []
    for distance, idx in selected:
        end = min(idx + horizon, len(df) - 1)
        if end <= idx:
            continue
        forward = (float(df["close"].iloc[end]) / float(df["close"].iloc[idx]) - 1) * 100
        resolved.append((distance, idx, forward))
    if not resolved:
        return {"samples": 0, "up_rate": 50.0, "note": "Analog sample could not be resolved."}
    arr = np.array([item[2] for item in resolved])
    up_rate = float((arr > 0).mean() * 100)
    avg_distance = float(np.mean([item[0] for item in resolved]))
    confidence = min(95, max(20, 85 - avg_distance * 12 + min(10, len(resolved) / 4)))
    last_idx = int(resolved[0][1]) if resolved else None
    matches = [
        {
            "time": int(df["time"].iloc[idx]),
            "distance": round(distance, 3),
            "forward_return_pct": round(forward, 3),
        }
        for distance, idx, forward in resolved[:5]
    ]
    return {
        "samples": len(resolved),
        "up_rate": round(up_rate, 1),
        "down_rate": round(100 - up_rate, 1),
        "avg_return_pct": round(float(arr.mean()), 3),
        "median_return_pct": round(float(np.median(arr)), 3),
        "p25_return_pct": round(float(np.percentile(arr, 25)), 3),
        "p75_return_pct": round(float(np.percentile(arr, 75)), 3),
        "horizon_bars": horizon,
        "avg_distance": round(avg_distance, 3),
        "confidence": round(confidence, 1),
        "closest_time": int(df["time"].iloc[last_idx]) if last_idx is not None else None,
        "matches": matches,
        "note": (
            f"{len(resolved)} nearest historical states in this instrument's own data; "
            f"{up_rate:.0f}% resolved higher over the next {horizon} bars."
        ),
    }


def _regime(
    df: pd.DataFrame,
    structure: dict[str, Any],
    auction: dict[str, Any],
    positioning: dict[str, Any],
    trap: dict[str, Any],
    score: float | None = None,
) -> str:
    trend = structure.get("trend", "neutral")
    rv_rank = float(df["rv_rank"].iloc[-1])
    range_zone = structure.get("range", {}).get("zone", "equilibrium")
    if rv_rank >= 72:
        vol_regime = "high-vol"
    elif rv_rank <= 28:
        vol_regime = "compressed"
    else:
        vol_regime = "normal-vol"
    if trap.get("risk_score", 0) >= 65:
        return f"trap risk / {vol_regime}"
    if trend == "bullish":
        return f"bullish {vol_regime}" + (" / premium" if range_zone == "premium" else "")
    if trend == "bearish":
        return f"bearish {vol_regime}" + (" / discount" if range_zone == "discount" else "")
    if vol_regime == "compressed":
        return "compression / coil"
    if score is not None and abs(score) > 25:
        return "transition / expansion"
    return "range rotation"


def _factors(
    df: pd.DataFrame,
    structure: dict[str, Any],
    auction: dict[str, Any],
    positioning: dict[str, Any],
    trap: dict[str, Any],
    cross_asset: dict[str, Any],
    mtf: dict[str, Any],
    learned_weights: dict[str, float],
    orderflow: dict[str, Any] | None = None,
    quant: dict[str, Any] | None = None,
    patterns: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    close = float(df["close"].iloc[-1])
    last = df.iloc[-1]
    trend = structure.get("trend", "neutral")
    latest = structure.get("latest_event") or {}
    structure_score = 0.0
    if trend == "bullish":
        structure_score += 0.62
    elif trend == "bearish":
        structure_score -= 0.62
    if latest.get("direction") == "bullish":
        structure_score += 0.2
    elif latest.get("direction") == "bearish":
        structure_score -= 0.2
    if structure.get("break_state") == "bullish":
        structure_score += 0.12
    elif structure.get("break_state") == "bearish":
        structure_score -= 0.12
    structure_score = max(-1, min(1, structure_score))

    mtf_score = float(mtf.get("score", 0))

    rsi_value = float(last["rsi14"])
    momentum = max(-0.6, min(0.6, (rsi_value - 50) / 45))
    if float(last["macd_hist"]) > 0:
        momentum += 0.2
    else:
        momentum -= 0.2
    if close > float(last["ema21"]) > float(last["ema50"]):
        momentum += 0.25
    elif close < float(last["ema21"]) < float(last["ema50"]):
        momentum -= 0.25
    momentum = max(-1, min(1, momentum))

    flow = auction.get("trades", {})
    if flow.get("available"):
        delta_ratio = float(flow.get("delta_pct", 0)) / 100
        volume_score = max(-1, min(1, delta_ratio * 2.4))
    else:
        volume_score = max(-1, min(1, float(last.get("delta_proxy", 0)) / max(float(last["volume"]), 1) * 2))
    cvd_slope = float(auction.get("cvd_slope_20", 0))
    volume_score = max(-1, min(1, volume_score + (0.18 if cvd_slope > 0 else -0.18 if cvd_slope < 0 else 0)))
    if auction.get("absorption"):
        volume_score *= 0.55

    positioning_score = 0.0
    matrix = positioning.get("matrix")
    if matrix == "new longs":
        positioning_score += 0.35
    elif matrix == "short covering":
        positioning_score += 0.15
    elif matrix == "new shorts":
        positioning_score -= 0.35
    elif matrix == "long liquidation":
        positioning_score -= 0.15
    funding_z = float(positioning.get("funding_z", 0))
    if funding_z > 1.2:
        positioning_score -= 0.2
    elif funding_z < -1.2:
        positioning_score += 0.2
    positioning_score = max(-1, min(1, positioning_score))

    imbalance = float(auction.get("orderbook", {}).get("imbalance", 0) or 0)
    if orderflow and (orderflow.get("book") or {}).get("imbalance_25bp") is not None:
        imbalance = float(orderflow["book"]["imbalance_25bp"])
    book_score = max(-1, min(1, imbalance / 55))

    orderflow_score = 0.0
    if orderflow and orderflow.get("signals"):
        orderflow_score = max(-1, min(1, float(orderflow.get("net_score", 0)) / 110))
        strength = sum(item.get("strength", 0) for item in orderflow["signals"]) / 400
        orderflow_score = max(-1, min(1, orderflow_score + (0.15 if orderflow.get("bias") == "bullish" else -0.15) * min(1, strength)))

    position = float(structure.get("range", {}).get("position_pct", 50))
    trending_up = trend == "bullish"
    trending_down = trend == "bearish"
    if position >= 75:
        location_score = -0.15 if trending_up else -0.55
    elif position <= 25:
        location_score = 0.15 if trending_down else 0.55
    elif position > 55:
        location_score = 0.0 if trending_up else -0.15
    elif position < 45:
        location_score = 0.0 if trending_down else 0.15
    else:
        location_score = 0.0

    trap_bias = trap.get("bias", "none")
    trap_score = 0.55 if trap_bias == "bullish" else -0.55 if trap_bias == "bearish" else 0.0
    if trap.get("risk_score", 0) >= 70:
        trap_score *= 0.8

    risk_regime = cross_asset.get("risk_regime", "mixed")
    cross_score = 0.35 if risk_regime == "risk-on" else -0.35 if risk_regime == "risk-off" else 0.0
    if cross_asset.get("divergence_flag"):
        cross_score *= 0.3

    pattern_score = float((patterns or {}).get("score", 0.0) or 0.0)
    quant_score = float((quant or {}).get("quant_score", 0.0) or 0.0)
    hurst = float((quant or {}).get("hurst", 0.5) or 0.5)

    # Regime-adaptive memory scaling: trending markets reward structure/MTF/momentum,
    # mean-reverting markets reward location/quant VWAP-reversion/traps.
    trend_mult = 1.15 if hurst >= 0.56 else 0.85 if hurst <= 0.44 else 1.0
    reversion_mult = 1.18 if hurst <= 0.44 else 0.90 if hurst >= 0.58 else 1.0

    base = [
        ("structure", structure_score, 0.20 * trend_mult, "BOS / CHoCH, swing sequence, trend state"),
        ("multi-timeframe", mtf_score, 0.16 * trend_mult, "15m / 1h / 4h / 1d alignment"),
        ("momentum", momentum, 0.11 * trend_mult, "RSI, MACD, EMA stack"),
        ("volume flow", volume_score, 0.13, "taker delta, candle-flow proxy, absorption"),
        ("order flow", orderflow_score, 0.11, "tape-backed blocks, candle-flow proxy divergence, liquidity gaps"),
        ("patterns", pattern_score, 0.10, "candlestick behavior & BTC chart geometry"),
        ("quant edge", quant_score, 0.09 * reversion_mult, "Kalman velocity, VWAP σ-band, Hurst memory"),
        ("derivatives", positioning_score, 0.09, "OI/price matrix, funding, basis"),
        ("order book", book_score, 0.06, "25bp/50bp depth imbalance"),
        ("location", location_score, 0.10 * reversion_mult, "premium/discount in dealing range"),
        ("trap engine", trap_score, 0.11 * reversion_mult, "sweep / failed-break / absorption evidence"),
        ("cross-asset", cross_score, 0.06, "risk regime and BTC beta complex"),
    ]
    effective_weights = [base_weight * float(learned_weights.get(name, 1.0)) for name, _, base_weight, _ in base]
    total_weight = sum(effective_weights) or 1.0
    factors = []
    for (name, factor_score, base_weight, note), eff_weight in zip(base, effective_weights):
        learned = float(learned_weights.get(name, 1.0))
        contribution = factor_score * eff_weight / total_weight
        factors.append(
            {
                "name": name,
                "score": round(factor_score, 3),
                "base_weight": round(base_weight, 4),
                "weight": round(learned, 3),
                "contribution": round(contribution, 4),
                "note": note,
            }
        )
    return factors


def _confidence(
    score: float,
    analog: dict[str, Any],
    mtf: dict[str, Any],
    trap: dict[str, Any],
    forward: dict[str, Any],
    bundle: dict[str, Any],
    backtest: dict[str, Any] | None = None,
    quant: dict[str, Any] | None = None,
) -> float:
    value = 40 + min(24, abs(score) * 0.25)
    value += min(10, float(analog.get("samples", 0)) / 8)
    alignment = mtf.get("alignment")
    value += 8 if alignment == "aligned" else 3 if alignment == "partial" else -6
    value -= trap.get("risk_score", 0) * 0.12
    value += 3 if bundle.get("trades") is not None else -2
    value += 3 if (bundle.get("orderbook") or {}).get("bids") else -2
    value += 4 if forward.get("probability_edge", 0) > 5 else 0
    if quant:
        entropy = float(quant.get("entropy", 0.75) or 0.75)
        ker = float(quant.get("efficiency_ratio", 0.4) or 0.4)
        value += (0.75 - entropy) * 10.0 + (ker - 0.35) * 8.0
    if backtest and backtest.get("available"):
        value += max(-6.0, min(6.0, float(backtest.get("edge", 0)) * 0.25))
    return round(max(24, min(88, value)), 1)


def _confidence_label(confidence: float) -> str:
    return "high" if confidence >= 70 else "medium" if confidence >= 52 else "low"


def _final_bias(score: float, p_up: float, p_down: float = 50.0) -> str:
    """Blend raw confluence with conditional directional probability symmetrically."""
    directional_total = max(p_up + p_down, 1e-9)
    cond_up = p_up / directional_total * 100.0
    edge = cond_up - 50.0
    blended = score * 0.6 + edge * 2.4
    if blended >= 14 and cond_up >= 52.0:
        return "bullish"
    if blended <= -14 and cond_up <= 48.0:
        return "bearish"
    return "neutral"


def _forward_map(
    df: pd.DataFrame,
    score: float,
    bias: str,
    structure: dict[str, Any],
    auction: dict[str, Any],
    positioning: dict[str, Any],
    trap: dict[str, Any],
    levels: dict[str, Any],
    mtf: dict[str, Any],
    analog: dict[str, Any],
    cross_asset: dict[str, Any],
    resolution: str,
    orderflow: dict[str, Any] | None = None,
    backtest: dict[str, Any] | None = None,
    quant: dict[str, Any] | None = None,
    patterns: dict[str, Any] | None = None,
) -> dict[str, Any]:
    close = float(df["close"].iloc[-1])
    atr_value = float(df["atr"].iloc[-1])
    atr_pct = atr_value / close * 100
    horizon = HORIZON.get(resolution, 12)
    analog_up = float(analog.get("up_rate", 50.0))
    analog_n = int(analog.get("samples", 0))
    analog_edge = (analog_up - 50.0) * min(1.0, analog_n / 40.0)
    trap_dir = 1 if trap.get("bias") == "bullish" else -1 if trap.get("bias") == "bearish" else 0
    mtf_score = float(mtf.get("score", 0))

    # Bayesian Log-Odds Fusion: combine independent evidence in log-odds space
    hurst = float((quant or {}).get("hurst", 0.5) or 0.5)
    entropy = float((quant or {}).get("entropy", 0.7) or 0.7)
    chop = float((quant or {}).get("choppiness", 50.0) or 50.0)
    squeeze_on = bool(((quant or {}).get("squeeze") or {}).get("squeeze", False))

    logit = 0.0
    logit += (score / 100.0) * (1.05 if hurst >= 0.54 else 0.85)
    logit += (analog_edge / 50.0) * 0.45
    logit += trap_dir * min(0.32, trap.get("risk_score", 0) * 0.0045)
    logit += mtf_score * 0.28
    if orderflow and orderflow.get("signals"):
        flow_dir = 1 if orderflow.get("bias") == "bullish" else -1 if orderflow.get("bias") == "bearish" else 0
        logit += flow_dir * min(0.28, abs(float(orderflow.get("net_score", 0))) * 0.003)
    if patterns and patterns.get("count"):
        logit += float(patterns.get("score", 0.0)) * 0.24

    # High return entropy dampens directional log-odds toward 50/50
    logit *= max(0.62, 1.15 - entropy * 0.55)
    if backtest and backtest.get("available"):
        shrink = max(0.55, min(1.0, 0.8 + float(backtest.get("edge", 0)) / 100.0))
        logit *= shrink

    raw_up = 100.0 / (1.0 + math.exp(-max(-2.2, min(2.2, logit))))
    raw_up = max(18.0, min(82.0, raw_up))

    range_prob = 18.0 + max(0.0, 45.0 - float(df["rv_rank"].iloc[-1])) * 0.20
    if chop >= 60.0 or hurst <= 0.44:
        range_prob += 4.5
    if squeeze_on:
        range_prob += 2.5
    range_prob = max(14.0, min(38.0, range_prob))
    trend_prob = 100.0 - range_prob
    p_up = round(trend_prob * raw_up / 100.0, 1)
    p_down = round(trend_prob - p_up, 1)
    p_range = round(range_prob, 1)
    edge = abs(raw_up - 50.0)

    def level_item(item: dict[str, Any] | None, role: str) -> dict[str, Any] | None:
        if not item:
            return None
        return {
            "label": item["label"],
            "price": item["price"],
            "role": role,
            "distance_pct": item["distance_pct"],
            "note": item["note"],
            "kind": item["kind"],
        }

    def meaningful(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        filtered = [item for item in items if abs(float(item.get("distance_pct", 0))) >= 0.12]
        return filtered or items

    above = meaningful(levels.get("above", []))[:5]
    below = meaningful(levels.get("below", []))[:5]
    nearest_up = level_item(above[0] if above else None, "resistance / liquidity")
    nearest_down = level_item(below[0] if below else None, "support / liquidity")
    invalidation_long = below[0]["price"] if below else close - atr_value * 1.5
    invalidation_short = above[0]["price"] if above else close + atr_value * 1.5

    if bias == "bullish":
        best_label = (
            f"Bullish continuation is the primary map while price holds above "
            f"{nearest_down['price'] if nearest_down else close - atr_value:,.1f}. "
            f"First objective {nearest_up['price'] if nearest_up else close + atr_value:,.1f}; "
            f"acceptance above opens the next liquidity pocket. A close below "
            f"{invalidation_long:,.1f} invalidates the map."
        )
    elif bias == "bearish":
        best_label = (
            f"Bearish continuation is the primary map while price stays below "
            f"{nearest_up['price'] if nearest_up else close + atr_value:,.1f}. "
            f"First objective {nearest_down['price'] if nearest_down else close - atr_value:,.1f}; "
            f"acceptance below opens the next downside pocket. A close above "
            f"{invalidation_short:,.1f} invalidates the map."
        )
    else:
        best_label = (
            f"Range / rotation between {nearest_down['price'] if nearest_down else close - atr_value:,.1f} "
            f"and {nearest_up['price'] if nearest_up else close + atr_value:,.1f}. "
            "Acceptance outside the range, confirmed by volume and delta, is required before treating a break as real."
        )

    tree = []
    if bias == "bullish":
        if nearest_up:
            tree.append(
                {
                    "condition": f"15m/5m close accepts above {nearest_up['price']:,.1f}",
                    "then": "Continuation toward the next liquidity level; failed retest is the long trigger.",
                    "target": nearest_up["price"],
                    "probability": p_up,
                }
            )
        tree.append(
            {
                "condition": f"Rejection at {nearest_up['price']:,.1f} with negative delta",
                "then": "Rotation back to the midpoint / VWAP; trap risk rises.",
                "target": nearest_down["price"] if nearest_down else close,
                "probability": p_down,
            }
        )
        tree.append(
            {
                "condition": f"Close below {invalidation_long:,.1f}",
                "then": "Bullish map is invalid; switch to the bearish / range scenario.",
                "target": invalidation_long,
                "probability": p_down,
            }
        )
    elif bias == "bearish":
        if nearest_down:
            tree.append(
                {
                    "condition": f"15m/5m close accepts below {nearest_down['price']:,.1f}",
                    "then": "Continuation toward the next downside liquidity pocket.",
                    "target": nearest_down["price"],
                    "probability": p_down,
                }
            )
        tree.append(
            {
                "condition": f"Reclaim of {nearest_down['price']:,.1f} with positive delta",
                "then": "Short trap / rotation back to the midpoint; reduce bearish conviction.",
                "target": close,
                "probability": p_up,
            }
        )
        tree.append(
            {
                "condition": f"Close above {invalidation_short:,.1f}",
                "then": "Bearish map is invalid; switch to the bullish / range scenario.",
                "target": invalidation_short,
                "probability": p_up,
            }
        )
    else:
        if nearest_up and nearest_down:
            tree.extend(
                [
                    {
                        "condition": f"Acceptance above {nearest_up['price']:,.1f}",
                        "then": "Range expansion higher; target the next liquidity pocket.",
                        "target": nearest_up["price"],
                        "probability": p_up,
                    },
                    {
                        "condition": f"Acceptance below {nearest_down['price']:,.1f}",
                        "then": "Range expansion lower; target the next downside pocket.",
                        "target": nearest_down["price"],
                        "probability": p_down,
                    },
                    {
                        "condition": "Price stays inside value",
                        "then": "Rotate edge-to-edge; avoid mid-range entries.",
                        "target": close,
                        "probability": p_range,
                    },
                ]
            )
    # Volatility-Time Scaling: sigma * sqrt(horizon) blended with historical analog dispersion
    vol_scaled_move = atr_pct * math.sqrt(max(horizon, 1)) * 0.72
    if analog_n >= 15:
        iqr_half = abs(float(analog.get("p75_return_pct", 0) or 0) - float(analog.get("p25_return_pct", 0) or 0)) * 0.65
        expected_move = 0.6 * vol_scaled_move + 0.4 * max(iqr_half, abs(float(analog.get("avg_return_pct", 0) or 0)))
    else:
        expected_move = vol_scaled_move
    expected_move = max(atr_pct * 0.8, min(12.0, expected_move))
    ev_pct = ((p_up - p_down) / 100.0) * expected_move
    kelly_fraction = max(0.0, min(25.0, abs(raw_up - 50.0) / 50.0 * 25.0))
    if bias == "bullish":
        structure_label = (
            f"Bullish continuation above {nearest_up['price']:,.1f}; "
            f"invalidation {invalidation_long:,.1f}"
            if nearest_up
            else f"Bullish while above {invalidation_long:,.1f}"
        )
        trigger = nearest_up["price"] if nearest_up else close + atr_value
        confirm = "Body close above the trigger with positive taker delta and expanding volume."
    elif bias == "bearish":
        structure_label = (
            f"Bearish continuation below {nearest_down['price']:,.1f}; "
            f"invalidation {invalidation_short:,.1f}"
            if nearest_down
            else f"Bearish while below {invalidation_short:,.1f}"
        )
        trigger = nearest_down["price"] if nearest_down else close - atr_value
        confirm = "Body close below the trigger with negative taker delta and expanding volume."
    else:
        structure_label = (
            f"Range {nearest_down['price']:,.1f}–{nearest_up['price']:,.1f}; "
            "expansion only on acceptance outside"
            if nearest_up and nearest_down
            else "Range / rotation; wait for acceptance outside value"
        )
        trigger = nearest_up["price"] if nearest_up else close + atr_value
        confirm = "Acceptance outside the range with volume and delta, not a single wick."
    return {
        "horizon_bars": horizon,
        "horizon_label": f"next {horizon} bars",
        "p_up": p_up,
        "p_down": p_down,
        "p_range": p_range,
        "probability_edge": round(edge, 1),
        "expected_move_pct": round(expected_move, 2),
        "expected_high": round(close * (1 + expected_move / 100), 2),
        "expected_low": round(close * (1 - expected_move / 100), 2),
        "ev_pct": round(ev_pct, 3),
        "kelly_fraction_pct": round(kelly_fraction, 1),
        "best_label": best_label,
        "structure_label": structure_label,
        "trigger": round(float(trigger), 2),
        "confirm": confirm,
        "nearest_resistance": nearest_up,
        "nearest_support": nearest_down,
        "invalidation_long": round(invalidation_long, 2),
        "invalidation_short": round(invalidation_short, 2),
        "tree": tree,
        "probabilities": [
            {"label": "up", "value": p_up, "color": "up"},
            {"label": "range", "value": p_range, "color": "flat"},
            {"label": "down", "value": p_down, "color": "down"},
        ],
        "analog_note": analog.get("note"),
        "disclaimer": "Probabilities are model estimates from structure, flow and historical analogs, not guarantees.",
    }


def _scenarios(
    df: pd.DataFrame,
    score: float,
    bias: str,
    structure: dict[str, Any],
    levels: dict[str, Any],
    forward: dict[str, Any],
    trap: dict[str, Any],
    confidence: float,
) -> list[dict[str, Any]]:
    close = float(df["close"].iloc[-1])
    atr_value = max(float(df["atr"].iloc[-1]), close * 0.0008)
    above = [item for item in levels.get("above", []) if float(item["price"]) > close]
    below = [item for item in levels.get("below", []) if float(item["price"]) < close]
    equilibrium = float((structure.get("range") or {}).get("equilibrium") or close)
    scenarios: list[dict[str, Any]] = []

    def nearest(items: list[dict[str, Any]], min_distance: float, kinds: set[str]) -> dict[str, Any] | None:
        preferred = [item for item in items if item.get("kind") in kinds]
        pool = preferred or items
        for item in pool:
            if abs(float(item["price"]) - close) >= min_distance:
                return item
        return pool[0] if pool else None

    min_distance = atr_value * 0.45
    support = nearest(below, min_distance, {"val", "swing", "pdl", "vwap", "poc", "liquidity", "session", "round", "ema"})
    resistance = nearest(above, min_distance, {"vah", "swing", "pdh", "pwh", "liquidity", "round", "poc", "ema"})
    support_price = float(support["price"]) if support else close - atr_value * 1.2
    resistance_price = float(resistance["price"]) if resistance else close + atr_value * 1.2

    def targets(entry: float, invalidation: float, direction: str) -> list[dict[str, Any]]:
        risk = max(abs(entry - invalidation), atr_value * 0.2)
        source = above if direction == "long" else below
        raw = [(float(item["price"]), item.get("label") or "Level") for item in source]
        raw.append((equilibrium, "Equilibrium"))
        raw.sort(key=lambda item: item[0], reverse=direction == "short")
        if direction == "long":
            raw += [(entry + atr_value * step, "ATR extension") for step in (1.0, 1.8, 2.6)]
        else:
            raw += [(entry - atr_value * step, "ATR extension") for step in (1.0, 1.8, 2.6)]
        out: list[dict[str, Any]] = []
        seen: set[float] = set()
        for value, label in raw:
            if direction == "long" and value <= entry * 1.0005:
                continue
            if direction == "short" and value >= entry * 0.9995:
                continue
            rr = abs(value - entry) / risk
            if rr < 0.55 or rr > 6.0:
                continue
            key = round(value, 1)
            if key in seen:
                continue
            seen.add(key)
            out.append({"price": round(value, 2), "label": label, "rr": round(rr, 2)})
            if len(out) >= 3:
                break
        return out

    def build(
        direction: str,
        entry: float,
        invalidation: float,
        title: str,
        trigger: str,
        reason: str,
        kind: str,
        probability: float,
        confidence_delta: float = 0.0,
    ) -> dict[str, Any]:
        return {
            "type": kind,
            "direction": direction,
            "title": title,
            "entry": round(entry, 2),
            "trigger": trigger,
            "invalidation": round(invalidation, 2),
            "invalidation_reason": reason,
            "targets": targets(entry, invalidation, direction),
            "probability": probability,
            "confidence": round(max(18, min(90, confidence + confidence_delta)), 1),
            "trap_note": trap.get("narrative"),
        }

    long_entry = min(support_price, close - atr_value * 0.35)
    long_invalidation = long_entry - atr_value * 1.15
    short_entry = max(resistance_price, close + atr_value * 0.35)
    short_invalidation = short_entry + atr_value * 1.15

    if bias == "bullish":
        scenarios.append(
            build(
                "long",
                long_entry,
                long_invalidation,
                "Bullish continuation / buy the retest",
                f"Limit bid into {long_entry:,.1f}; require positive taker delta, absorption or a rejection wick before entry.",
                "Body close below the retest shelf / value area low.",
                "primary",
                forward["p_up"],
            )
        )
        scenarios.append(
            build(
                "short",
                short_entry,
                short_invalidation,
                "Failed breakout / trap reversal",
                f"Sweep of {short_entry:,.1f} followed by a close back inside and negative taker delta.",
                "Acceptance above the swept level, not just a wick.",
                "alternate",
                forward["p_down"],
                -12,
            )
        )
    elif bias == "bearish":
        scenarios.append(
            build(
                "short",
                short_entry,
                short_invalidation,
                "Bearish continuation / sell the retest",
                f"Limit offer into {short_entry:,.1f}; require negative taker delta or a rejection wick before entry.",
                "Body close above the retest shelf / value area high.",
                "primary",
                forward["p_down"],
            )
        )
        scenarios.append(
            build(
                "long",
                long_entry,
                long_invalidation,
                "Failed breakdown / short squeeze",
                f"Sweep of {long_entry:,.1f} followed by a close back inside and positive taker delta.",
                "Acceptance below the swept level, not just a wick.",
                "alternate",
                forward["p_up"],
                -12,
            )
        )
    else:
        scenarios.append(
            build(
                "long",
                long_entry,
                long_invalidation,
                "Range discount rotation",
                f"Only from the {long_entry:,.1f} discount shelf with absorption or a sweep-reclaim. No mid-range entries.",
                "Acceptance below the discount shelf / range low.",
                "primary",
                forward["p_up"],
                -5,
            )
        )
        scenarios.append(
            build(
                "short",
                short_entry,
                short_invalidation,
                "Range premium rotation",
                f"Only from the {short_entry:,.1f} premium shelf with absorption or a sweep-reject. No mid-range entries.",
                "Acceptance above the premium shelf / range high.",
                "alternate",
                forward["p_down"],
                -5,
            )
        )
    return scenarios


def _hidden_signals(
    structure: dict[str, Any],
    auction: dict[str, Any],
    positioning: dict[str, Any],
    trap: dict[str, Any],
    cross_asset: dict[str, Any],
    analog: dict[str, Any],
    levels: dict[str, Any],
    news: dict[str, Any],
    orderflow: dict[str, Any] | None = None,
    session_stats: dict[str, Any] | None = None,
    quant: dict[str, Any] | None = None,
    patterns: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    for item in trap.get("active", [])[:4]:
        signals.append(
            {
                "title": item.get("title"),
                "detail": item.get("evidence"),
                "direction": item.get("direction"),
                "severity": item.get("severity"),
                "category": "trap / manipulation",
            }
        )
    if positioning.get("matrix") not in {None, "balanced"}:
        signals.append(
            {
                "title": f"Positioning matrix: {positioning['matrix']}",
                "detail": positioning.get("matrix_note"),
                "direction": "bullish" if positioning["matrix"] in {"new longs", "short covering"} else "bearish",
                "severity": 58,
                "category": "derivatives",
            }
        )
    if positioning.get("crowding") != "balanced":
        signals.append(
            {
                "title": f"Funding: {positioning['crowding']}",
                "detail": positioning.get("funding_interpretation"),
                "direction": "bearish" if positioning["crowding"] == "longs crowded" else "bullish",
                "severity": 55,
                "category": "positioning",
            }
        )
    if auction.get("divergence") != "none":
        signals.append(
            {
                "title": auction["divergence"].title(),
                "detail": "Cumulative delta is not confirming price; this is a hidden distribution/accumulation footprint.",
                "direction": "bearish" if "bearish" in auction["divergence"] else "bullish",
                "severity": 60,
                "category": "order flow",
            }
        )
    if auction.get("absorption"):
        signals.append(
            {
                "title": "Passive absorption detected",
                "detail": "High volume with a narrow range and weak body: aggressive orders are being absorbed by passive liquidity.",
                "direction": "neutral",
                "severity": 54,
                "category": "order flow",
            }
        )
    book = auction.get("orderbook", {})
    if abs(float(book.get("imbalance", 0) or 0)) > 25:
        signals.append(
            {
                "title": f"Depth imbalance {book['imbalance']:+.1f}%",
                "detail": "The 50bp book is skewed. Persistent skew can be genuine positioning or a spoof; watch whether it survives price.",
                "direction": "bullish" if book["imbalance"] > 0 else "bearish",
                "severity": 42,
                "category": "order book",
            }
        )
    if structure.get("liquidity_pools"):
        pools = structure["liquidity_pools"][-2:]
        signals.append(
            {
                "title": "Stop clusters mapped",
                "detail": "; ".join(
                    f"{p['touches']} touches at {p['price']:,.1f}" for p in pools
                )
                + ". These are the likely magnets for stop runs.",
                "direction": "neutral",
                "severity": 47,
                "category": "liquidity",
            }
        )
    if analog.get("samples", 0) >= 20:
        signals.append(
            {
                "title": f"Self-derived analog base rate: {analog['up_rate']:.0f}% up",
                "detail": analog.get("note"),
                "direction": "bullish" if analog["up_rate"] >= 55 else "bearish" if analog["up_rate"] <= 45 else "neutral",
                "severity": 45,
                "category": "adaptive memory",
            }
        )
    if cross_asset.get("divergence_flag"):
        signals.append(
            {
                "title": "BTC is decoupling from its risk complex",
                "detail": cross_asset.get("divergence_text"),
                "direction": "neutral",
                "severity": 48,
                "category": "cross-asset",
            }
        )
    if news.get("top_catalysts"):
        top = news["top_catalysts"][0]
        signals.append(
            {
                "title": "Catalyst tape is live",
                "detail": f"{top['source']}: {top['title']}",
                "direction": top.get("sentiment", "neutral"),
                "severity": min(60, 32 + int(top.get("importance", 0))),
                "category": "news",
            }
        )
    if orderflow:
        for item in (orderflow.get("signals") or [])[:6]:
            signals.append(
                {
                    "title": item.get("name"),
                    "detail": item.get("evidence"),
                    "direction": item.get("direction", "neutral"),
                    "severity": item.get("strength", 0),
                    "category": f"order flow / {item.get('category', 'tape')}",
                }
            )
        persistence = (orderflow.get("book") or {}).get("persistence") or {}
        if persistence.get("persistence_pct", 0) >= 70 and abs(persistence.get("avg_imbalance", 0)) >= 15:
            signals.append(
                {
                    "title": f"Book skew persisted across {persistence.get('snapshots')} refreshes",
                    "detail": (
                        f"Average 25bp imbalance {persistence.get('avg_imbalance'):+.1f}% with "
                        f"{persistence.get('persistence_pct'):.0f}% sign persistence. "
                        "Persistent skew is more likely real positioning than a spoof."
                    ),
                    "direction": "bullish" if persistence.get("avg_imbalance", 0) > 0 else "bearish",
                    "severity": 46,
                    "category": "order book / persistence",
                }
            )
    if session_stats and session_stats.get("available"):
        current = session_stats.get("current_stats") or {}
        avg_bp = float(current.get("avg_bp", 0) or 0)
        if abs(avg_bp) >= 0.4:
            signals.append(
                {
                    "title": f"{session_stats['current']} session drift {avg_bp:+.2f}bp/bar",
                    "detail": session_stats.get("note"),
                    "direction": "bullish" if avg_bp > 0 else "bearish",
                    "severity": min(52, 30 + int(abs(avg_bp) * 8)),
                    "category": "session base rate",
                }
            )
    if quant:
        wyckoff = quant.get("wyckoff") or {}
        if wyckoff.get("phase"):
            signals.append(
                {
                    "title": f"Wyckoff phase: {wyckoff['phase']}",
                    "detail": (
                        f"{wyckoff.get('note', '')} Hurst {quant.get('hurst')} ({quant.get('memory_regime')}), "
                        f"VWAP z {((quant.get('vwap_bands') or {}).get('z', 0)):+.2f}σ."
                    ),
                    "direction": "bullish" if "Accumulation" in wyckoff["phase"] or "Markup" in wyckoff["phase"] else "bearish" if "Distribution" in wyckoff["phase"] or "Markdown" in wyckoff["phase"] else "neutral",
                    "severity": 54,
                    "category": "institutional quant",
                }
            )
        micro = quant.get("microstructure") or {}
        if float(micro.get("lambda_z", 0) or 0) >= 1.5 or float(micro.get("vpin", 0.5) or 0.5) >= 0.65:
            signals.append(
                {
                    "title": "Elevated price impact / flow toxicity",
                    "detail": (
                        f"Kyle's λ z-score {micro.get('lambda_z', 0):+.2f}, VPIN {micro.get('vpin', 0):.2f} — "
                        "thin liquidity or informed directional execution."
                    ),
                    "direction": "neutral",
                    "severity": 56,
                    "category": "microstructure",
                }
            )
        if (quant.get("squeeze") or {}).get("squeeze"):
            signals.append(
                {
                    "title": "Bollinger-Keltner squeeze coil active",
                    "detail": f"BB/KC ratio {quant['squeeze'].get('ratio')} < 1.0; volatility expansion pending.",
                    "direction": "neutral",
                    "severity": 53,
                    "category": "volatility",
                }
            )
    if patterns:
        for pat in (patterns.get("active") or [])[:3]:
            signals.append(
                {
                    "title": f"Pattern: {pat['name']}",
                    "detail": pat.get("detail", ""),
                    "direction": pat.get("direction", "neutral"),
                    "severity": pat.get("strength", 50),
                    "category": pat.get("category", "pattern"),
                }
            )
    signals.sort(key=lambda item: item["severity"], reverse=True)
    return signals[:14]


def _data_quality(
    bundle: dict[str, Any],
    cross_asset: dict[str, Any],
    df: pd.DataFrame,
    patterns: dict[str, Any],
) -> dict[str, Any]:
    errors = list(bundle.get("errors") or []) + list(cross_asset.get("errors") or [])
    now = int(time.time())
    last_time = int(df["time"].iloc[-1])
    age = max(0, now - last_time)
    expected = TF_SECONDS.get(bundle["resolution"], 300) * 2
    stale = age > expected
    score = 100
    if stale:
        score -= 25
        errors.append(f"Candle feed stale by {age}s")

    trades = bundle.get("trades")
    trade_count = len(trades) if trades is not None else 0
    trade_age = None
    if trade_count and "time" in trades:
        latest_trade = pd.to_numeric(trades["time"], errors="coerce").max()
        if pd.notna(latest_trade):
            trade_age = max(0, now - int(latest_trade))
    if not trade_count:
        score -= 8
        errors.append("Trade tape unavailable")
    elif trade_age is not None and trade_age > 60:
        score -= 4
        errors.append(f"Trade tape stale by {trade_age}s")

    book = bundle.get("orderbook") or {}
    bid_levels = len(book.get("bids") or [])
    ask_levels = len(book.get("asks") or [])
    if not bid_levels or not ask_levels:
        score -= 8
        errors.append("Order book unavailable or one-sided")

    derivatives = bundle.get("derivatives") or {}
    derivative_status = {
        name: bool(frame is not None and not getattr(frame, "empty", True))
        for name, frame in derivatives.items()
    }
    if not derivative_status.get("oi"):
        score -= 6
        errors.append("Open-interest history unavailable")
    if not derivative_status.get("funding"):
        score -= 4
        errors.append("Funding history unavailable")
    if not derivative_status.get("mark"):
        score -= 3
        errors.append("Mark-price history unavailable")
    if not bundle.get("ticker"):
        score -= 5
        errors.append("Ticker unavailable")

    timeframe_status = {
        tf: bool(frame is not None and not getattr(frame, "empty", True))
        for tf in ("15m", "1h", "4h", "1d")
        for frame in [bundle.get(f"tf_{tf}")]
    }
    missing_timeframes = [tf for tf, available in timeframe_status.items() if not available]
    score -= min(12, 3 * len(missing_timeframes))
    if missing_timeframes:
        errors.append(f"Higher-timeframe candles unavailable: {', '.join(missing_timeframes)}")

    assets = cross_asset.get("assets") or []
    cross_asset_sources: dict[str, int] = {}
    for asset in assets:
        source = str(asset.get("source") or "unknown")
        cross_asset_sources[source] = cross_asset_sources.get(source, 0) + 1
    if not assets:
        score -= 8
        errors.append("Cross-asset data unavailable")

    score -= min(20, len(errors) * 3)
    return {
        "score": max(0, score),
        "stale": stale,
        "candle_age_seconds": age,
        "candles": len(df),
        "fetched_at": bundle.get("fetched_at"),
        "errors": errors[:8],
        "observations": {
            "trades": trade_count,
            "trade_age_seconds": trade_age,
            "orderbook_levels": {"bids": bid_levels, "asks": ask_levels},
            "derivatives": derivative_status,
            "higher_timeframes": timeframe_status,
            "cross_asset_count": len(assets),
            "cross_asset_sources": cross_asset_sources,
            "pattern_count": int(patterns.get("count", 0)),
        },
        "methodology": {
            "price_and_pattern_data": "Exchange OHLCV candles",
            "institutional_microstructure": "Aggressor-signed exchange trades; unavailable below minimum sample",
            "vwap_bands": "Typical-price session VWAP and weighted deviations estimated from OHLCV bars",
            "bar_delta_and_cvd": "Candle close-location-volume estimate, not tick-level CVD",
            "volume_profile": "OHLCV range-weighted estimate, not exchange tick-level volume-at-price",
        },
        "sources": {
            "candles": "Delta India REST",
            "trades": "Delta India taker tape",
            "orderbook": "Delta India L2",
            "derivatives": "Delta India OI / funding / mark",
            "cross_asset": "Delta India / Yahoo / CoinGecko / Alternative.me",
            "news": "public RSS",
        },
    }


def _research_notes(score: float, bias: str, regime: str, trap: dict[str, Any], forward: dict[str, Any]) -> list[str]:
    notes = [
        f"Confluence score {score:+.1f} → {bias} bias inside a {regime} regime.",
        forward.get("best_label", ""),
        trap.get("narrative", ""),
    ]
    if trap.get("risk_score", 0) >= 58:
        notes.append("Trap engine is elevated: reduce size and require a confirmed reclaim / rejection rather than chasing.")
    notes.append("Research output only — no order routing, no custody, no investment advice.")
    return [note for note in notes if note]


def _deterministic_brief(analysis: dict[str, Any]) -> str:
    f = analysis["forward"]
    structure = analysis["structure"]
    positioning = analysis["positioning"]
    trap = analysis["trap"]
    cross = analysis["cross_asset"]
    analog = analysis["analog"]
    levels = analysis["levels"]
    support = levels.get("nearest_support") or {}
    resistance = levels.get("nearest_resistance") or {}
    risk_score = cross.get("risk_score")
    risk_text = f"{risk_score:+d}" if isinstance(risk_score, (int, float)) else "n/a"
    lines = [
        f"## BTC perp — {analysis['timeframe_label']} research read",
        f"**Regime:** {analysis['regime']}  |  **Bias:** {analysis['bias']}  |  **Confluence:** {analysis['score']:+.1f}  |  **Confidence:** {analysis['confidence']:.0f}/100",
        "",
        "### Structure",
        f"Swing sequence: {' → '.join(structure.get('sequence') or []) or 'n/a'}. "
        f"Break state: {structure.get('break_state')}. "
        f"Dealing range {structure['range']['low']:,.1f}–{structure['range']['high']:,.1f}; "
        f"price is in the {structure['range']['zone']} at {structure['range']['position_pct']:.0f}% of range.",
        "",
        "### Institutional quant & price-action",
        f"Wyckoff phase: **{(analysis.get('quant') or {}).get('wyckoff', {}).get('phase', 'n/a')}**. "
        f"Hurst {(analysis.get('quant') or {}).get('hurst', 'n/a')} ({(analysis.get('quant') or {}).get('memory_regime', 'n/a')}), "
        f"Garman-Klass vol {((analysis.get('quant') or {}).get('volatility') or {}).get('garman_klass', 'n/a')}%, "
        f"VWAP z {((analysis.get('quant') or {}).get('vwap_bands') or {}).get('z', 'n/a')}σ, "
        f"VPIN {((analysis.get('quant') or {}).get('microstructure') or {}).get('vpin', 'n/a')}.",
        f"Patterns: {(analysis.get('patterns') or {}).get('summary', 'n/a')}",
        "",
        "### Auction / order flow",
        f"POC {analysis['auction']['profile'].get('poc')}, VAH {analysis['auction']['profile'].get('vah')}, "
        f"VAL {analysis['auction']['profile'].get('val')}. "
        f"Taker delta {analysis['auction'].get('trades', {}).get('delta_pct', 'n/a')}%, "
        f"volume z {analysis['auction'].get('volume_z')}. "
        f"{'Absorption is active. ' if analysis['auction'].get('absorption') else ''}"
        f"{analysis['auction'].get('divergence', '')}",
        f"Order-flow forensics: {analysis.get('orderflow', {}).get('read', 'n/a')}",
        "",
        "### Positioning",
        f"OI/price matrix: **{positioning.get('matrix')}** — {positioning.get('matrix_note')} "
        f"Funding {positioning.get('funding_rate_pct')}% ({positioning.get('funding_percentile')}th percentile). "
        f"Basis {positioning.get('basis_bp')}bp.",
        "",
        "### Trap radar",
        f"{trap.get('risk_label', 'contained').title()} risk ({trap.get('risk_score')}/100). {trap.get('narrative')}",
        "",
        "### Cross-asset",
        f"Risk regime: {cross.get('risk_regime')} ({risk_text}). "
        f"Breadth {cross.get('breadth_pct')}%. "
        f"BTC dominance {cross.get('btc_dominance')}%. Fear & Greed {cross.get('fear_greed', {}).get('value')} "
        f"({cross.get('fear_greed', {}).get('classification')}).",
        "",
        "### Session edge",
        analysis.get("session_stats", {}).get("note", "Session base rate unavailable."),
        "",
        "### Forward map",
        f"{f.get('best_label')}",
        f"Model probabilities: up {f.get('p_up')}% / range {f.get('p_range')}% / down {f.get('p_down')}% over {f.get('horizon_label')}.",
        f"Analog base rate: {analog.get('note')}",
        "",
        "### Adaptive memory",
        (
            f"Walk-forward replay: {analysis['backtest'].get('note')}"
            if analysis.get("backtest", {}).get("available")
            else "Walk-forward sample still warming up; live weights stay at neutral."
        ),
        "",
        "### Levels that matter",
    ]
    for item in (levels.get("above") or [])[:3]:
        lines.append(f"- Resistance / liquidity: **{item['price']:,.1f}** — {item['label']} ({item['distance_pct']:+.2f}%)")
    for item in (levels.get("below") or [])[:3]:
        lines.append(f"- Support / liquidity: **{item['price']:,.1f}** — {item['label']} ({item['distance_pct']:+.2f}%)")
    lines.extend(
        [
            "",
            "### What would change the read",
            f"- Bullish invalidation: close below {f.get('invalidation_long'):,.1f}.",
            f"- Bearish invalidation: close above {f.get('invalidation_short'):,.1f}.",
            "- A high-volume failed break at either level flips the trap engine and takes priority over the trend score.",
            "",
            "_Research terminal output. Not investment advice. Probabilities are estimates, not certainties._",
        ]
    )
    return "\n".join(lines)


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
