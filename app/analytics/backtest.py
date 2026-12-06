from __future__ import annotations

"""Walk-forward self-evaluation of the local scoring engine.

This is the honest way to make the terminal learn from day one: replay the same
factor logic bar by bar, using only information that existed at that bar, then
score the call against the next ``horizon`` bars. No lookahead, no synthetic
labels, no LLM.

The output is a per-factor accuracy table, a probability calibration curve and
regime-specific base rates. The engine uses it as a prior for factor weights
until the live journal has enough resolved samples to take over.
"""

from typing import Any, Callable

import numpy as np
import pandas as pd

BASE_WEIGHTS = {
    "structure": 0.22,
    "multi-timeframe": 0.18,
    "momentum": 0.12,
    "volume flow": 0.14,
    "location": 0.10,
}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _regime_at(df: pd.DataFrame, index: int) -> str:
    row = df.iloc[index]
    close = float(row["close"])
    ema50 = float(row.get("ema50", close) or close)
    ema200 = float(row.get("ema200", close) or close)
    rv_rank = float(row.get("rv_rank", 50) or 50)
    vol = "high-vol" if rv_rank >= 72 else "compressed" if rv_rank <= 28 else "normal-vol"
    if close > ema50 > ema200:
        return f"bullish {vol}"
    if close < ema50 < ema200:
        return f"bearish {vol}"
    if vol == "compressed":
        return "compression / coil"
    return "range rotation"


def _factor_scores(df: pd.DataFrame, index: int) -> dict[str, float]:
    row = df.iloc[index]
    close = float(row["close"])
    atr = float(row.get("atr", 0) or close * 0.004) or close * 0.004
    ema21 = float(row.get("ema21", close) or close)
    ema50 = float(row.get("ema50", close) or close)
    ema200 = float(row.get("ema200", close) or close)
    rsi = float(row.get("rsi14", 50) or 50)
    macd_hist = float(row.get("macd_hist", 0) or 0)
    slope = float(row.get("trend_slope", 0) or 0)

    structure = 0.62 if close > ema50 > ema200 else -0.62 if close < ema50 < ema200 else 0.0
    structure += _clamp(slope * 0.5, -0.3, 0.3)
    if index >= 22:
        window = df.iloc[index - 20 : index]
        prior_high = float(window["high"].max())
        prior_low = float(window["low"].min())
        if float(row["high"]) >= prior_high:
            structure += 0.2
        elif float(row["low"]) <= prior_low:
            structure -= 0.2
    structure = _clamp(structure, -1, 1)

    momentum = _clamp((rsi - 50) / 45, -0.6, 0.6)
    momentum += 0.2 if macd_hist > 0 else -0.2
    if close > ema21 > ema50:
        momentum += 0.25
    elif close < ema21 < ema50:
        momentum -= 0.25
    momentum = _clamp(momentum, -1, 1)

    delta_proxy = float(row.get("delta_proxy", 0) or 0)
    volume = max(float(row.get("volume", 0) or 0), 1e-9)
    flow = _clamp(delta_proxy / volume * 2.0, -1, 1)
    if index >= 20:
        cvd_slope = float(df["cvd"].iloc[index] - df["cvd"].iloc[index - 20])
        flow = _clamp(flow + (0.18 if cvd_slope > 0 else -0.18 if cvd_slope < 0 else 0), -1, 1)

    if index >= 50:
        window = df.iloc[index - 50 : index + 1]
        low, high = float(window["low"].min()), float(window["high"].max())
        position = (close - low) / max(high - low, 1e-9)
    else:
        position = 0.5
    trending_up = close > ema50 > ema200
    trending_down = close < ema50 < ema200
    if position >= 0.75:
        location = -0.15 if trending_up else -0.55
    elif position <= 0.25:
        location = 0.15 if trending_down else 0.55
    elif position > 0.55:
        location = 0.0 if trending_up else -0.15
    elif position < 0.45:
        location = 0.0 if trending_down else 0.15
    else:
        location = 0.0

    mtf = _clamp(slope * 1.4 + (0.2 if close > ema200 else -0.2), -1, 1)

    return {
        "structure": structure,
        "momentum": momentum,
        "volume flow": flow,
        "location": location,
        "multi-timeframe": mtf,
    }


def _simulate_trade(
    frame: pd.DataFrame, index: int, horizon: int, direction: str, atr: float
) -> float:
    """ATR stop/target simulation used for the walk-forward equity curve."""
    entry = float(frame["close"].iloc[index])
    if entry <= 0 or atr <= 0:
        return 0.0
    if direction == "long":
        stop = entry - atr
        target = entry + atr * 1.5
    else:
        stop = entry + atr
        target = entry - atr * 1.5
    end = min(index + horizon, len(frame) - 1)
    for j in range(index + 1, end + 1):
        high = float(frame["high"].iloc[j])
        low = float(frame["low"].iloc[j])
        if direction == "long":
            hit_stop = low <= stop
            hit_target = high >= target
            if hit_stop and hit_target:
                return 0.0
            if hit_stop:
                return -1.0 * atr / entry * 100
            if hit_target:
                return 1.5 * atr / entry * 100
        else:
            hit_stop = high >= stop
            hit_target = low <= target
            if hit_stop and hit_target:
                return 0.0
            if hit_stop:
                return -1.0 * atr / entry * 100
            if hit_target:
                return 1.5 * atr / entry * 100
    exit_price = float(frame["close"].iloc[end])
    raw = (exit_price / entry - 1) * 100
    return raw if direction == "long" else -raw


def walk_forward(
    df: pd.DataFrame,
    horizon: int,
    weight_provider: Callable[[str], dict[str, float]] | None = None,
    lookback: int = 500,
    warmup: int = 220,
) -> dict[str, Any]:
    if "atr" not in df or len(df) < warmup + horizon + 20:
        return {"available": False, "samples": 0, "note": "Not enough history for a walk-forward sample."}

    frame = df.tail(lookback).reset_index(drop=True)
    n = len(frame)
    start = min(warmup, max(20, n - horizon - 40))
    weight_cache: dict[str, dict[str, float]] = {}

    factor_hits: dict[str, int] = {name: 0 for name in BASE_WEIGHTS}
    factor_calls: dict[str, int] = {name: 0 for name in BASE_WEIGHTS}
    regime_factor_hits: dict[str, dict[str, int]] = {}
    regime_factor_calls: dict[str, dict[str, int]] = {}
    regime_stats: dict[str, dict[str, float]] = {}
    regime_correct: dict[str, list[int]] = {}
    transition_counts: dict[str, dict[str, int]] = {}
    buckets: dict[str, dict[str, float]] = {}
    brier_values: list[float] = []
    hits = 0
    directional = 0
    returns: list[float] = []
    strategy_returns: list[float] = []
    up_calls = 0

    for index in range(start, n - horizon):
        close = float(frame["close"].iloc[index])
        atr = float(frame["atr"].iloc[index] or close * 0.004) or close * 0.004
        regime = _regime_at(frame, index)
        if weight_provider is not None:
            if regime not in weight_cache:
                weight_cache[regime] = weight_provider(regime) or {}
            learned = weight_cache[regime]
        else:
            learned = {}

        scores = _factor_scores(frame, index)
        total_weight = sum(BASE_WEIGHTS[name] * float(learned.get(name, 1.0)) for name in BASE_WEIGHTS)
        if total_weight <= 0:
            continue
        score = sum(
            scores[name] * BASE_WEIGHTS[name] * float(learned.get(name, 1.0)) for name in BASE_WEIGHTS
        )
        score = _clamp(score / total_weight * 100, -100, 100)
        ema200 = float(frame["ema200"].iloc[index] or close) if "ema200" in frame else close
        if ema200 and score * (1 if close > ema200 else -1) < 0:
            score *= 0.55
        p_up = _clamp(50 + score * 0.20, 25, 75)

        future = float(frame["close"].iloc[index + horizon]) - close
        outcome = "up" if future > atr * 0.2 else "down" if future < -atr * 0.2 else "range"
        forward_return = (future / close) * 100
        returns.append(forward_return)
        next_regime = _regime_at(frame, index + horizon)
        transition_counts.setdefault(regime, {})
        transition_counts[regime][next_regime] = transition_counts[regime].get(next_regime, 0) + 1

        if outcome in {"up", "down"} and abs(score) >= 8:
            directional += 1
            called_up = score > 0
            correct = (called_up and outcome == "up") or (not called_up and outcome == "down")
            hits += 1 if correct else 0
            up_calls += 1 if called_up else 0
            history = regime_correct.setdefault(regime, [])
            trade_allowed = True
            if "range" in regime or "compression" in regime:
                trade_allowed = False
            if len(history) >= 15:
                prior_rate = sum(history) / len(history)
                trade_allowed = trade_allowed and prior_rate >= 0.48
            if trade_allowed:
                strategy_returns.append(
                    _simulate_trade(frame, index, horizon, "long" if called_up else "short", atr)
                )
            history.append(1 if correct else 0)
            brier_values.append(((p_up if called_up else 100 - p_up) / 100 - (1 if correct else 0)) ** 2)

            for name, factor_score in scores.items():
                if abs(factor_score) < 0.05:
                    continue
                factor_calls[name] += 1
                factor_correct = (factor_score > 0 and outcome == "up") or (
                    factor_score < 0 and outcome == "down"
                )
                factor_hits[name] += 1 if factor_correct else 0
                regime_hits = regime_factor_hits.setdefault(regime, {key: 0 for key in BASE_WEIGHTS})
                regime_calls = regime_factor_calls.setdefault(regime, {key: 0 for key in BASE_WEIGHTS})
                regime_calls[name] += 1
                regime_hits[name] += 1 if factor_correct else 0

            stat = regime_stats.setdefault(regime, {"samples": 0, "hits": 0, "return_sum": 0.0})
            stat["samples"] += 1
            stat["hits"] += 1 if correct else 0
            stat["return_sum"] += forward_return

            bucket_low = int(min(80, max(20, (p_up // 5) * 5)))
            bucket = buckets.setdefault(
                str(bucket_low), {"low": bucket_low, "samples": 0, "hits": 0, "expected": 0.0}
            )
            bucket["samples"] += 1
            bucket["hits"] += 1 if outcome == "up" else 0
            bucket["expected"] += p_up

    if directional < 25:
        return {
            "available": False,
            "samples": directional,
            "note": "Walk-forward sample is still too small; keep collecting bars.",
        }

    hit_rate = hits / directional * 100
    factor_accuracy = {
        name: round(factor_hits[name] / calls * 100, 1) if calls >= 15 else None
        for name, calls in factor_calls.items()
    }
    factor_weights = {}
    for name, accuracy in factor_accuracy.items():
        if accuracy is None:
            factor_weights[name] = 1.0
            continue
        factor_weights[name] = round(_clamp(1.0 + (accuracy - 50) / 50, 0.6, 1.5), 2)

    factor_weights_by_regime: dict[str, dict[str, float]] = {}
    for regime, calls in regime_factor_calls.items():
        if sum(calls.values()) < 20:
            continue
        weights = {}
        for name, count in calls.items():
            if count < 10:
                weights[name] = 1.0
                continue
            accuracy = regime_factor_hits[regime][name] / count * 100
            weights[name] = round(_clamp(1.0 + (accuracy - 50) / 50, 0.6, 1.5), 2)
        factor_weights_by_regime[regime] = weights

    calibration = []
    for key in sorted(buckets, key=int):
        bucket = buckets[key]
        if bucket["samples"] < 5:
            continue
        expected = bucket["expected"] / bucket["samples"]
        actual = bucket["hits"] / bucket["samples"] * 100
        calibration.append(
            {
                "bucket": key,
                "predicted": round(expected, 1),
                "actual": round(actual, 1),
                "samples": bucket["samples"],
                "edge": round(actual - expected, 1),
            }
        )

    regimes = []
    for name, stat in sorted(regime_stats.items(), key=lambda item: item[1]["samples"], reverse=True):
        regimes.append(
            {
                "regime": name,
                "samples": stat["samples"],
                "hit_rate": round(stat["hits"] / stat["samples"] * 100, 1),
                "avg_return_pct": round(stat["return_sum"] / stat["samples"], 3),
            }
        )

    regime_transitions = []
    for source, counts in sorted(
        transition_counts.items(), key=lambda item: sum(item[1].values()), reverse=True
    ):
        total = sum(counts.values())
        if total < 10:
            continue
        rows = sorted(counts.items(), key=lambda item: item[1], reverse=True)[:3]
        regime_transitions.append(
            {
                "from": source,
                "samples": total,
                "to": [
                    {
                        "regime": target,
                        "probability": round(count / total * 100, 1),
                        "samples": count,
                    }
                    for target, count in rows
                ],
            }
        )

    strategy = np.array(strategy_returns, dtype=float)
    if len(strategy):
        equity = np.cumsum(strategy)
        peak = np.maximum.accumulate(equity)
        max_drawdown = float((equity - peak).min())
        gross_win = float(strategy[strategy > 0].sum())
        gross_loss = float(-strategy[strategy < 0].sum())
        profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else None
        strategy_return = float(equity[-1])
        avg_trade = float(strategy.mean())
    else:
        max_drawdown = 0.0
        profit_factor = None
        strategy_return = 0.0
        avg_trade = 0.0

    return {
        "available": True,
        "source": "walk-forward replay, no lookahead",
        "samples": directional,
        "bars_replayed": len(returns),
        "hit_rate": round(hit_rate, 1),
        "edge": round(hit_rate - 50, 1),
        "brier_score": round(float(np.mean(brier_values)), 4) if brier_values else None,
        "avg_return_pct": round(float(np.mean(returns)), 3) if returns else 0.0,
        "strategy_return_pct": round(strategy_return, 2),
        "strategy_trades": len(strategy_returns),
        "avg_trade_pct": round(avg_trade, 3),
        "max_drawdown_pct": round(max_drawdown, 2),
        "profit_factor": profit_factor,
        "long_share_pct": round(up_calls / directional * 100, 1),
        "factor_accuracy": factor_accuracy,
        "factor_weights": factor_weights,
        "factor_weights_by_regime": factor_weights_by_regime,
        "calibration": calibration,
        "regimes": regimes,
        "regime_transitions": regime_transitions,
        "horizon_bars": horizon,
        "note": (
            f"Replayed {len(returns)} bars. Directional hit rate {hit_rate:.1f}% "
            f"(edge {hit_rate - 50:+.1f}). Strategy simulates a 1.5R target / 1R ATR stop per call. "
            "Replay uses the price-derived factor subset; the live engine also uses orderflow, "
            "derivatives, trap and cross-asset factors."
        ),
    }
