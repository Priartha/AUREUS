from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def _atr_at(df: pd.DataFrame, index: int) -> float:
    value = float(df["atr"].iloc[index]) if "atr" in df else 0.0
    if not np.isfinite(value) or value <= 0:
        value = float(df["close"].iloc[index]) * 0.004
    return value


def find_swings(df: pd.DataFrame, k: int = 3, atr_mult: float = 0.65) -> list[dict[str, Any]]:
    """Adaptive zig-zag pivots. A pivot is only usable after k bars of confirmation."""
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    n = len(df)
    if n < k * 2 + 2:
        return []

    candidates: list[dict[str, Any]] = []
    for i in range(k, n - k):
        if highs[i] >= np.max(highs[i - k : i]) and highs[i] > np.max(highs[i + 1 : i + k + 1]):
            candidates.append({"idx": i, "type": "high", "price": float(highs[i])})
        if lows[i] <= np.min(lows[i - k : i]) and lows[i] < np.min(lows[i + 1 : i + k + 1]):
            candidates.append({"idx": i, "type": "low", "price": float(lows[i])})

    candidates.sort(key=lambda item: (item["idx"], 0 if item["type"] == "high" else 1))
    selected: list[dict[str, Any]] = []
    for candidate in candidates:
        if not selected:
            selected.append(candidate)
            continue
        last = selected[-1]
        if candidate["type"] == last["type"]:
            more_extreme = (
                candidate["price"] > last["price"]
                if candidate["type"] == "high"
                else candidate["price"] < last["price"]
            )
            if more_extreme:
                selected[-1] = candidate
            continue
        threshold = max(
            _atr_at(df, candidate["idx"]) * atr_mult,
            float(df["close"].iloc[candidate["idx"]]) * 0.0009,
        )
        if abs(candidate["price"] - last["price"]) >= threshold:
            selected.append(candidate)

    last_high: float | None = None
    last_low: float | None = None
    swings: list[dict[str, Any]] = []
    for pivot in selected:
        if pivot["type"] == "high":
            if last_high is None:
                label = "H"
            elif pivot["price"] > last_high:
                label = "HH"
            else:
                label = "LH"
            last_high = pivot["price"]
        else:
            if last_low is None:
                label = "L"
            elif pivot["price"] > last_low:
                label = "HL"
            else:
                label = "LL"
            last_low = pivot["price"]
        idx = int(pivot["idx"])
        swings.append(
            {
                "index": idx,
                "time": int(df["time"].iloc[idx]),
                "price": round(float(pivot["price"]), 2),
                "type": pivot["type"],
                "label": label,
                "confirm_index": idx + k,
                "confirm_time": int(df["time"].iloc[min(idx + k, n - 1)]),
            }
        )
    return swings


def pivot_trend(swings: list[dict[str, Any]]) -> str:
    highs = [s for s in swings if s["type"] == "high"]
    lows = [s for s in swings if s["type"] == "low"]
    if len(highs) < 2 or len(lows) < 2:
        return "neutral"
    higher_highs = highs[-1]["price"] > highs[-2]["price"]
    higher_lows = lows[-1]["price"] > lows[-2]["price"]
    lower_highs = highs[-1]["price"] < highs[-2]["price"]
    lower_lows = lows[-1]["price"] < lows[-2]["price"]
    if higher_highs and higher_lows:
        return "bullish"
    if lower_highs and lower_lows:
        return "bearish"
    return "mixed"


def structure_breaks(
    df: pd.DataFrame, swings: list[dict[str, Any]], k: int = 3
) -> tuple[list[dict[str, Any]], str, dict[str, Any]]:
    """Walk bars chronologically and emit BOS / CHoCH / liquidity sweeps."""
    n = len(df)
    confirmations: dict[int, list[dict[str, Any]]] = {}
    for swing in swings:
        confirmations.setdefault(int(swing["confirm_index"]), []).append(swing)

    high_ref: dict[str, Any] | None = None
    low_ref: dict[str, Any] | None = None
    state = "neutral"
    events: list[dict[str, Any]] = []
    last_sweep_idx = {"high": -99, "low": -99}

    for i in range(n):
        for swing in confirmations.get(i, []):
            if swing["type"] == "high":
                high_ref = swing
            else:
                low_ref = swing

        close = float(df["close"].iloc[i])
        high = float(df["high"].iloc[i])
        low = float(df["low"].iloc[i])
        buffer = max(_atr_at(df, i) * 0.03, close * 0.00015)

        broke_high = high_ref is not None and close > high_ref["price"] + buffer
        broke_low = low_ref is not None and close < low_ref["price"] - buffer
        if broke_high and broke_low:
            candle_open = float(df["open"].iloc[i])
            if close >= candle_open:
                broke_low = False
            else:
                broke_high = False

        if broke_high:
            kind = "BOS" if state in {"bullish", "neutral"} else "CHoCH"
            events.append(
                {
                    "index": i,
                    "time": int(df["time"].iloc[i]),
                    "price": round(close, 2),
                    "level": round(float(high_ref["price"]), 2),
                    "type": kind,
                    "direction": "bullish",
                    "text": f"{kind} ↑",
                }
            )
            state = "bullish"
            high_ref = None
        elif broke_low:
            kind = "BOS" if state in {"bearish", "neutral"} else "CHoCH"
            events.append(
                {
                    "index": i,
                    "time": int(df["time"].iloc[i]),
                    "price": round(close, 2),
                    "level": round(float(low_ref["price"]), 2),
                    "type": kind,
                    "direction": "bearish",
                    "text": f"{kind} ↓",
                }
            )
            state = "bearish"
            low_ref = None
        else:
            if (
                high_ref is not None
                and high > high_ref["price"] + buffer
                and close < high_ref["price"]
                and i - last_sweep_idx["high"] > 4
            ):
                events.append(
                    {
                        "index": i,
                        "time": int(df["time"].iloc[i]),
                        "price": round(high, 2),
                        "level": round(float(high_ref["price"]), 2),
                        "type": "SWEEP",
                        "direction": "bearish",
                        "text": "BSL sweep",
                    }
                )
                last_sweep_idx["high"] = i
            if (
                low_ref is not None
                and low < low_ref["price"] - buffer
                and close > low_ref["price"]
                and i - last_sweep_idx["low"] > 4
            ):
                events.append(
                    {
                        "index": i,
                        "time": int(df["time"].iloc[i]),
                        "price": round(low, 2),
                        "level": round(float(low_ref["price"]), 2),
                        "type": "SWEEP",
                        "direction": "bullish",
                        "text": "SSL sweep",
                    }
                )
                last_sweep_idx["low"] = i

    return events, state, {"active_high": high_ref, "active_low": low_ref}


def order_blocks(df: pd.DataFrame, max_zones: int = 8) -> list[dict[str, Any]]:
    zones: list[dict[str, Any]] = []
    n = len(df)
    if n < 20:
        return zones

    for i in range(5, n):
        atr_value = _atr_at(df, i)
        body = abs(float(df["close"].iloc[i]) - float(df["open"].iloc[i]))
        body_ratio = body / max(float(df["high"].iloc[i]) - float(df["low"].iloc[i]), 1e-9)
        if body < atr_value * 1.05 or body_ratio < 0.5:
            continue
        bullish = float(df["close"].iloc[i]) > float(df["open"].iloc[i])

        source = None
        for j in range(i - 1, max(0, i - 6), -1):
            down = float(df["close"].iloc[j]) < float(df["open"].iloc[j])
            if (bullish and down) or (not bullish and not down):
                source = j
                break
        if source is None:
            continue

        low = float(df["low"].iloc[source])
        high = float(df["high"].iloc[source])
        if high <= low:
            continue
        if any(
            abs(low - z["low"]) < atr_value * 0.12 and abs(high - z["high"]) < atr_value * 0.12
            for z in zones
        ):
            continue

        invalidated = False
        tested = False
        for j in range(i + 1, n):
            bar_low = float(df["low"].iloc[j])
            bar_high = float(df["high"].iloc[j])
            if bullish:
                if bar_low <= high:
                    tested = True
                if float(df["close"].iloc[j]) < low:
                    invalidated = True
                    break
            else:
                if bar_high >= low:
                    tested = True
                if float(df["close"].iloc[j]) > high:
                    invalidated = True
                    break

        zones.append(
            {
                "kind": "bullish" if bullish else "bearish",
                "low": round(low, 2),
                "high": round(high, 2),
                "start_time": int(df["time"].iloc[source]),
                "end_time": int(df["time"].iloc[min(source + 8, n - 1)]),
                "origin_time": int(df["time"].iloc[i]),
                "tested": tested,
                "invalidated": invalidated,
                "displacement_atr": round(body / atr_value, 2),
            }
        )

    active = [z for z in zones if not z["invalidated"]]
    return active[-max_zones:]


def fair_value_gaps(df: pd.DataFrame, max_zones: int = 8) -> list[dict[str, Any]]:
    gaps: list[dict[str, Any]] = []
    n = len(df)
    for i in range(2, n):
        atr_value = _atr_at(df, i)
        if atr_value <= 0:
            continue
        bullish = float(df["low"].iloc[i]) > float(df["high"].iloc[i - 2])
        bearish = float(df["high"].iloc[i]) < float(df["low"].iloc[i - 2])
        if not bullish and not bearish:
            continue
        if bullish:
            bottom = float(df["high"].iloc[i - 2])
            top = float(df["low"].iloc[i])
        else:
            bottom = float(df["high"].iloc[i])
            top = float(df["low"].iloc[i - 2])
        if top - bottom < atr_value * 0.08:
            continue

        filled = 0.0
        for j in range(i + 1, n):
            if bullish:
                traded = max(0.0, top - float(df["low"].iloc[j]))
            else:
                traded = max(0.0, float(df["high"].iloc[j]) - bottom)
            filled = max(filled, min(1.0, traded / max(top - bottom, 1e-9)))
            if filled >= 0.999:
                break

        gaps.append(
            {
                "kind": "bullish" if bullish else "bearish",
                "low": round(bottom, 2),
                "high": round(top, 2),
                "start_time": int(df["time"].iloc[i - 1]),
                "end_time": int(df["time"].iloc[min(i + 8, n - 1)]),
                "fill_pct": round(filled * 100, 1),
                "active": filled < 0.85,
            }
        )
    active = [g for g in gaps if g["active"]]
    return active[-max_zones:]


def equal_liquidity(
    df: pd.DataFrame, swings: list[dict[str, Any]], max_pools: int = 5
) -> list[dict[str, Any]]:
    pools: list[dict[str, Any]] = []
    for kind in ("high", "low"):
        points = [s for s in swings if s["type"] == kind][-12:]
        used: set[int] = set()
        for i in range(len(points)):
            if i in used:
                continue
            cluster = [points[i]]
            tolerance = max(_atr_at(df, points[i]["index"]) * 0.12, points[i]["price"] * 0.0006)
            for j in range(i + 1, len(points)):
                if j in used:
                    continue
                if abs(points[j]["price"] - points[i]["price"]) <= tolerance:
                    cluster.append(points[j])
                    used.add(j)
            if len(cluster) >= 2:
                pools.append(
                    {
                        "kind": kind,
                        "price": round(float(np.mean([p["price"] for p in cluster])), 2),
                        "touches": len(cluster),
                        "first_time": cluster[0]["time"],
                        "last_time": cluster[-1]["time"],
                    }
                )
    pools.sort(key=lambda item: item["last_time"])
    return pools[-max_pools:]


def dealing_range(df: pd.DataFrame, swings: list[dict[str, Any]]) -> dict[str, Any]:
    recent = swings[-8:]
    highs = [s["price"] for s in recent if s["type"] == "high"]
    lows = [s["price"] for s in recent if s["type"] == "low"]
    if highs and lows:
        high = max(highs)
        low = min(lows)
    else:
        high = float(df["high"].tail(60).max())
        low = float(df["low"].tail(60).min())
    if high <= low:
        high = float(df["high"].tail(60).max())
        low = float(df["low"].tail(60).min())
    close = float(df["close"].iloc[-1])
    high = max(high, close)
    low = min(low, close)
    position = (close - low) / max(high - low, 1e-9) * 100
    equilibrium = (high + low) / 2
    zone = "premium" if position >= 65 else "discount" if position <= 35 else "equilibrium"
    fib = {
        "0.236": low + (high - low) * 0.236,
        "0.382": low + (high - low) * 0.382,
        "0.500": equilibrium,
        "0.618": low + (high - low) * 0.618,
        "0.705": low + (high - low) * 0.705,
        "0.786": low + (high - low) * 0.786,
    }
    return {
        "high": round(high, 2),
        "low": round(low, 2),
        "equilibrium": round(equilibrium, 2),
        "position_pct": round(position, 1),
        "zone": zone,
        "fib": {key: round(value, 2) for key, value in fib.items()},
    }


def analyze_structure(df: pd.DataFrame) -> dict[str, Any]:
    swings = find_swings(df)
    events, break_state, active_refs = structure_breaks(df, swings)
    trend = pivot_trend(swings)
    if trend == "neutral" and break_state in {"bullish", "bearish"}:
        trend = break_state
    if trend in {"bullish", "bearish"} and break_state in {"bullish", "bearish"} and trend != break_state:
        trend = "transition"

    latest_event = events[-1] if events else None
    recent_events = events[-18:]
    sequence = [s["label"] for s in swings[-8:]]
    return {
        "trend": trend,
        "break_state": break_state,
        "swings": swings[-18:],
        "events": recent_events,
        "latest_event": latest_event,
        "sequence": sequence,
        "range": dealing_range(df, swings),
        "order_blocks": order_blocks(df),
        "fvgs": fair_value_gaps(df),
        "liquidity_pools": equal_liquidity(df, swings),
        "active_refs": {
            "high": active_refs["active_high"]["price"] if active_refs["active_high"] else None,
            "low": active_refs["active_low"]["price"] if active_refs["active_low"] else None,
        },
        "swing_high": max((s["price"] for s in swings[-6:] if s["type"] == "high"), default=None),
        "swing_low": min((s["price"] for s in swings[-6:] if s["type"] == "low"), default=None),
    }
