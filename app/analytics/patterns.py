from __future__ import annotations

"""BTC price patterns, chart geometry, and candlestick behavior engine.

Combines ATR-normalized single/multi-candle price-action signatures with
structural chart patterns (flags, triangles, wedges, double tops/bottoms,
H&S, NR7 coils, Fakey stop-runs) and BTC-specific intraday behaviors
(UTC open magnet, liquidity-sweep V-reversals). Patterns are scored with
structural location confluence rather than firing blindly mid-range.
"""

import math
from typing import Any

import numpy as np
import pandas as pd


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _atr(df: pd.DataFrame, idx: int = -1) -> float:
    val = float(df["atr"].iloc[idx]) if "atr" in df else 0.0
    if not math.isfinite(val) or val <= 0:
        val = float(df["close"].iloc[idx]) * 0.004
    return max(val, 1e-9)


def _near_level(price: float, structure: dict[str, Any], atr_val: float) -> tuple[bool, str]:
    rng = structure.get("range") or {}
    candidates = [
        (rng.get("high"), "range high"),
        (rng.get("low"), "range low"),
        (rng.get("equilibrium"), "equilibrium"),
    ]
    for pool in structure.get("liquidity_pools", [])[-4:]:
        candidates.append((pool.get("price"), f"equal {pool.get('kind', 'level')}s"))
    for ob in structure.get("order_blocks", [])[-4:]:
        candidates.append(((ob["low"] + ob["high"]) / 2.0, f"{ob['kind']} OB"))
    for lvl, label in candidates:
        if lvl and abs(price - float(lvl)) <= atr_val * 0.75:
            return True, label
    return False, ""


def detect_candlesticks(df: pd.DataFrame, structure: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect ATR-normalized single and multi-bar candlestick behaviors across recent 5 bars."""
    if len(df) < 10:
        return []
    found_by_name: dict[str, dict[str, Any]] = {}
    n = len(df)
    start_i = max(3, n - 5)

    for i in range(start_i, n):
        bars_ago = (n - 1) - i
        recency_scale = 0.92 ** bars_ago
        row = df.iloc[i]
        prev = df.iloc[i - 1]
        prev2 = df.iloc[i - 2]

        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        po, ph, pl, pc = float(prev["open"]), float(prev["high"]), float(prev["low"]), float(prev["close"])
        p2o, p2h, p2l, p2c = float(prev2["open"]), float(prev2["high"]), float(prev2["low"]), float(prev2["close"])

        atr_val = _atr(df, i)
        rng = max(h - l, 1e-9)
        body = abs(c - o)
        p_body = abs(pc - po)
        p2_body = abs(p2c - p2o)
        upper_wick = h - max(o, c)
        lower_wick = min(o, c) - l
        vol_z = float(row.get("vol_z", 0) or 0)
        ts = int(row["time"])

        at_level, level_name = _near_level(c, structure, atr_val)
        loc_boost = 12 if at_level else 0
        loc_note = f" Confluence at {level_name}." if at_level else ""
        ago_note = "" if bars_ago == 0 else f" ({bars_ago}b ago)"

        def push(
            name: str,
            direction: str,
            strength: float,
            behavior: str,
            target: float | None = None,
            invalidation: float | None = None,
        ) -> None:
            scored = int(round(_clamp((strength + loc_boost) * recency_scale, 20, 95)))
            found_by_name[name] = {
                "name": name,
                "category": "candlestick",
                "direction": direction,
                "strength": scored,
                "at_key_level": at_level,
                "bars_ago": bars_ago,
                "time": ts,
                "target": round(target, 2) if target else None,
                "invalidation": round(invalidation, 2) if invalidation else None,
                "detail": f"{behavior}{loc_note}{ago_note}",
            }

        # 1. Bullish Hammer / Pin Bar
        if lower_wick >= max(body * 2.0, atr_val * 0.55) and upper_wick <= rng * 0.25 and (c - l) / rng >= 0.62:
            push(
                "Bullish Pin Bar / Hammer",
                "bullish",
                56 + min(18, (lower_wick / atr_val) * 8) + (6 if vol_z > 0.5 else 0),
                f"Lower wick {lower_wick / atr_val:.1f}× ATR rejected lows with close in upper {((c - l) / rng) * 100:.0f}% of bar.",
                c + atr_val * 1.6,
                l - atr_val * 0.25,
            )

        # 2. Bearish Shooting Star / Pin Bar
        if upper_wick >= max(body * 2.0, atr_val * 0.55) and lower_wick <= rng * 0.25 and (h - c) / rng >= 0.62:
            push(
                "Bearish Pin Bar / Shooting Star",
                "bearish",
                56 + min(18, (upper_wick / atr_val) * 8) + (6 if vol_z > 0.5 else 0),
                f"Upper wick {upper_wick / atr_val:.1f}× ATR rejected highs with close in lower {((h - c) / rng) * 100:.0f}% of bar.",
                c - atr_val * 1.6,
                h + atr_val * 0.25,
            )

        # 3. Bullish / Bearish Engulfing
        if pc < po and c > o and c >= po and o <= pc and body > p_body * 1.15 and body >= atr_val * 0.5:
            push(
                "Bullish Engulfing",
                "bullish",
                58 + (10 if vol_z > 0.4 else 0),
                f"Bullish body ({body / atr_val:.1f}× ATR) engulfed prior red candle on {vol_z:+.1f}σ volume.",
                c + atr_val * 1.8,
                min(l, pl) - atr_val * 0.2,
            )
        elif pc > po and c < o and c <= po and o >= pc and body > p_body * 1.15 and body >= atr_val * 0.5:
            push(
                "Bearish Engulfing",
                "bearish",
                58 + (10 if vol_z > 0.4 else 0),
                f"Bearish body ({body / atr_val:.1f}× ATR) engulfed prior green candle on {vol_z:+.1f}σ volume.",
                c - atr_val * 1.8,
                max(h, ph) + atr_val * 0.2,
            )

        # 4. Morning Star / Evening Star
        if (
            p2c < p2o
            and p2_body > atr_val * 0.6
            and p_body < p2_body * 0.42
            and c > o
            and c > (p2o + p2c) / 2.0
        ):
            push(
                "Morning Star Reversal",
                "bullish",
                64,
                "3-bar exhaustion-to-reclaim sequence closed above midpoint of prior down impulse.",
                c + atr_val * 2.0,
                min(l, pl, p2l) - atr_val * 0.2,
            )
        elif (
            p2c > p2o
            and p2_body > atr_val * 0.6
            and p_body < p2_body * 0.42
            and c < o
            and c < (p2o + p2c) / 2.0
        ):
            push(
                "Evening Star Reversal",
                "bearish",
                64,
                "3-bar exhaustion-to-rejection sequence closed below midpoint of prior up impulse.",
                c - atr_val * 2.0,
                max(h, ph, p2h) + atr_val * 0.2,
            )

        # 5. Three White Soldiers / Three Black Crows
        if c > o and pc > po and p2c > p2o and c > pc > p2c and min(body, p_body, p2_body) > atr_val * 0.42:
            push(
                "Three White Soldiers",
                "bullish",
                62,
                "Three consecutive expanding bullish closes showing sustained demand.",
                c + atr_val * 1.8,
                p2l,
            )
        elif c < o and pc < po and p2c < p2o and c < pc < p2c and min(body, p_body, p2_body) > atr_val * 0.42:
            push(
                "Three Black Crows",
                "bearish",
                62,
                "Three consecutive expanding bearish closes showing sustained supply.",
                c - atr_val * 1.8,
                p2h,
            )

        # 6. Institutional Marubozu / Displacement
        if body / rng >= 0.76 and rng >= atr_val * 1.2:
            bull = c > o
            push(
                "Institutional Displacement" if bull else "Supply Displacement",
                "bullish" if bull else "bearish",
                60 + (10 if vol_z > 0.8 else 0),
                f"{body / rng * 100:.0f}% body efficiency across {rng / atr_val:.1f}× ATR range.",
                c + (atr_val * 1.6 if bull else -atr_val * 1.6),
                l if bull else h,
            )

        # 7. Inside Bar & NR7 Compression Coil
        recent_ranges = (df["high"].iloc[max(0, i - 6) : i + 1] - df["low"].iloc[max(0, i - 6) : i + 1]).to_numpy(dtype=float)
        is_inside = h < ph and l > pl
        is_nr7 = len(recent_ranges) == 7 and rng <= float(np.min(recent_ranges)) * 1.001
        if is_inside and is_nr7:
            push(
                "Inside Bar + NR7 Coil",
                "neutral",
                58,
                "Narrowest 7-bar range inside prior bar — high-energy breakout compression.",
            )
        elif is_inside:
            push(
                "Inside Bar Compression",
                "neutral",
                44,
                f"Contained inside prior range ({price_fmt(pl)}–{price_fmt(ph)}); watch breakout direction.",
            )

        # 8. Fakey (Inside-bar false breakout + snapback)
        prev_inside = ph < p2h and pl > p2l
        if prev_inside and h > p2h and c < p2h:
            push(
                "Bearish Fakey (Inside-Bar Trap)",
                "bearish",
                68,
                "Price broke above mother-bar high, trapped breakout longs, and snapped back inside.",
                p2l,
                h + atr_val * 0.2,
            )
        elif prev_inside and l < p2l and c > p2l:
            push(
                "Bullish Fakey (Inside-Bar Trap)",
                "bullish",
                68,
                "Price broke below mother-bar low, swept stops, and snapped back inside.",
                p2h,
                l - atr_val * 0.2,
            )

        # 9. Tweezer Top / Bottom
        tol = atr_val * 0.14
        if abs(h - ph) <= tol and pc > po and c < o and upper_wick > atr_val * 0.28:
            push(
                "Tweezer Top Rejection",
                "bearish",
                54,
                f"Consecutive bars rejected identical high near {price_fmt(h)}.",
                c - atr_val * 1.4,
                max(h, ph) + atr_val * 0.2,
            )
        elif abs(l - pl) <= tol and pc < po and c > o and lower_wick > atr_val * 0.28:
            push(
                "Tweezer Bottom Support",
                "bullish",
                54,
                f"Consecutive bars defended identical low near {price_fmt(l)}.",
                c + atr_val * 1.4,
                min(l, pl) - atr_val * 0.2,
            )

        # 10. High-volume Doji Exhaustion or Current Bar Wick Pressure
        if body / rng <= 0.16 and rng >= atr_val * 0.65 and vol_z >= 0.6:
            push(
                "High-Volume Exhaustion Doji",
                "neutral",
                52,
                f"Doji ({body / rng * 100:.0f}% body) on {vol_z:+.1f}σ volume signals absorption / turning point.",
            )
        elif bars_ago == 0:
            if lower_wick >= atr_val * 0.45 and lower_wick > upper_wick * 1.6 and (c - l) / rng >= 0.58:
                push(
                    "Buyer Absorption Wick",
                    "bullish",
                    46,
                    f"Active lower-wick defense ({lower_wick / atr_val:.1f}× ATR) holding close in upper {((c - l) / rng) * 100:.0f}% of bar.",
                )
            elif upper_wick >= atr_val * 0.45 and upper_wick > lower_wick * 1.6 and (h - c) / rng >= 0.58:
                push(
                    "Seller Rejection Wick",
                    "bearish",
                    46,
                    f"Active upper-wick supply ({upper_wick / atr_val:.1f}× ATR) holding close in lower {((h - c) / rng) * 100:.0f}% of bar.",
                )

    return sorted(found_by_name.values(), key=lambda x: x["strength"], reverse=True)


def detect_chart_patterns(df: pd.DataFrame, structure: dict[str, Any]) -> list[dict[str, Any]]:
    """Detect geometric chart patterns and BTC-specific behavioral structures."""
    if len(df) < 35:
        return []
    patterns: list[dict[str, Any]] = []
    close = float(df["close"].iloc[-1])
    atr_val = _atr(df, -1)
    swings = structure.get("swings", [])
    highs = [s for s in swings if s["type"] == "high"]
    lows = [s for s in swings if s["type"] == "low"]

    # 1. Double Top (M) / Double Bottom (W) with RSI check
    if len(highs) >= 2:
        h1, h2 = highs[-2], highs[-1]
        if abs(h1["price"] - h2["price"]) <= max(atr_val * 0.45, h2["price"] * 0.0025):
            between = df[(df["time"] > h1["time"]) & (df["time"] < h2["time"])]
            if not between.empty:
                neckline = float(between["low"].min())
                if close < h2["price"] - atr_val * 0.3:
                    patterns.append(
                        {
                            "name": "Double Top (M Structure)",
                            "category": "chart_pattern",
                            "direction": "bearish",
                            "strength": 66 if close < neckline else 55,
                            "time": int(h2["time"]),
                            "target": round(neckline - (h2["price"] - neckline), 2),
                            "invalidation": round(max(h1["price"], h2["price"]) + atr_val * 0.3, 2),
                            "detail": f"Twin highs near {price_fmt(h2['price'])}; neckline sits at {price_fmt(neckline)}.",
                        }
                    )

    if len(lows) >= 2:
        l1, l2 = lows[-2], lows[-1]
        if abs(l1["price"] - l2["price"]) <= max(atr_val * 0.45, l2["price"] * 0.0025):
            between = df[(df["time"] > l1["time"]) & (df["time"] < l2["time"])]
            if not between.empty:
                neckline = float(between["high"].max())
                if close > l2["price"] + atr_val * 0.3:
                    patterns.append(
                        {
                            "name": "Double Bottom (W Structure)",
                            "category": "chart_pattern",
                            "direction": "bullish",
                            "strength": 66 if close > neckline else 55,
                            "time": int(l2["time"]),
                            "target": round(neckline + (neckline - l2["price"]), 2),
                            "invalidation": round(min(l1["price"], l2["price"]) - atr_val * 0.3, 2),
                            "detail": f"Twin lows near {price_fmt(l2['price'])}; neckline sits at {price_fmt(neckline)}.",
                        }
                    )

    # 2. Bull Flag / Bear Flag
    if len(df) >= 30:
        pole = df.iloc[-28:-10]
        flag = df.iloc[-10:]
        pole_move = float(pole["close"].iloc[-1] - pole["close"].iloc[0])
        flag_range = float(flag["high"].max() - flag["low"].min())
        flag_drift = float(flag["close"].iloc[-1] - flag["close"].iloc[0])
        if pole_move > atr_val * 3.0 and flag_range < abs(pole_move) * 0.55 and flag_drift <= atr_val * 0.4:
            patterns.append(
                {
                    "name": "Bull Flag Consolidation",
                    "category": "chart_pattern",
                    "direction": "bullish",
                    "strength": 64,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(close + abs(pole_move) * 0.75, 2),
                    "invalidation": round(float(flag["low"].min()) - atr_val * 0.25, 2),
                    "detail": f"Impulse pole +{pole_move / atr_val:.1f} ATR followed by tight {flag_range / atr_val:.1f} ATR digest.",
                }
            )
        elif pole_move < -atr_val * 3.0 and flag_range < abs(pole_move) * 0.55 and flag_drift >= -atr_val * 0.4:
            patterns.append(
                {
                    "name": "Bear Flag Consolidation",
                    "category": "chart_pattern",
                    "direction": "bearish",
                    "strength": 64,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(close - abs(pole_move) * 0.75, 2),
                    "invalidation": round(float(flag["high"].max()) + atr_val * 0.25, 2),
                    "detail": f"Impulse drop {pole_move / atr_val:.1f} ATR followed by tight {flag_range / atr_val:.1f} ATR bear flag.",
                }
            )

    # 3. Triangles & Wedges from last 3 swing highs and 3 swing lows
    if len(highs) >= 3 and len(lows) >= 3:
        h_prices = [h["price"] for h in highs[-3:]]
        l_prices = [l["price"] for l in lows[-3:]]
        h_falling = h_prices[0] > h_prices[1] > h_prices[2]
        h_rising = h_prices[0] < h_prices[1] < h_prices[2]
        l_rising = l_prices[0] < l_prices[1] < l_prices[2]
        l_falling = l_prices[0] > l_prices[1] > l_prices[2]
        h_flat = abs(h_prices[-1] - h_prices[-2]) <= atr_val * 0.45
        l_flat = abs(l_prices[-1] - l_prices[-2]) <= atr_val * 0.45

        if h_falling and l_rising:
            patterns.append(
                {
                    "name": "Symmetrical Triangle Coil",
                    "category": "chart_pattern",
                    "direction": "neutral",
                    "strength": 60,
                    "time": int(df["time"].iloc[-1]),
                    "detail": f"Lower highs ({price_fmt(h_prices[-1])}) converging into higher lows ({price_fmt(l_prices[-1])}); breakout expansion imminent.",
                }
            )
        elif h_flat and l_rising:
            patterns.append(
                {
                    "name": "Ascending Triangle",
                    "category": "chart_pattern",
                    "direction": "bullish",
                    "strength": 64,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(h_prices[-1] + (h_prices[-1] - l_prices[0]) * 0.7, 2),
                    "invalidation": round(l_prices[-1] - atr_val * 0.3, 2),
                    "detail": f"Rising demand pressing flat supply ceiling near {price_fmt(h_prices[-1])}.",
                }
            )
        elif l_flat and h_falling:
            patterns.append(
                {
                    "name": "Descending Triangle",
                    "category": "chart_pattern",
                    "direction": "bearish",
                    "strength": 64,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(l_prices[-1] - (h_prices[0] - l_prices[-1]) * 0.7, 2),
                    "invalidation": round(h_prices[-1] + atr_val * 0.3, 2),
                    "detail": f"Lower highs pressing flat support floor near {price_fmt(l_prices[-1])}.",
                }
            )
        elif h_rising and l_rising and (l_prices[-1] - l_prices[0]) > (h_prices[-1] - h_prices[0]) * 1.15:
            patterns.append(
                {
                    "name": "Rising Wedge (Exhaustion)",
                    "category": "chart_pattern",
                    "direction": "bearish",
                    "strength": 62,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(l_prices[0], 2),
                    "invalidation": round(h_prices[-1] + atr_val * 0.3, 2),
                    "detail": "Converging upward drift with shrinking upside follow-through; vulnerable to downside break.",
                }
            )
        elif h_falling and l_falling and (h_prices[0] - h_prices[-1]) > (l_prices[0] - l_prices[-1]) * 1.15:
            patterns.append(
                {
                    "name": "Falling Wedge (Reversal)",
                    "category": "chart_pattern",
                    "direction": "bullish",
                    "strength": 62,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(h_prices[0], 2),
                    "invalidation": round(l_prices[-1] - atr_val * 0.3, 2),
                    "detail": "Converging downward grind with decelerating sell pressure; favors upside break.",
                }
            )

        # 4. Head & Shoulders / Inverse H&S
        if h_prices[1] > h_prices[0] + atr_val * 0.5 and h_prices[1] > h_prices[2] + atr_val * 0.5 and abs(h_prices[0] - h_prices[2]) <= atr_val * 1.2:
            neck = min(l_prices[-2:])
            patterns.append(
                {
                    "name": "Head & Shoulders Top",
                    "category": "chart_pattern",
                    "direction": "bearish",
                    "strength": 63,
                    "time": int(highs[-1]["time"]),
                    "target": round(neck - (h_prices[1] - neck) * 0.8, 2),
                    "invalidation": round(h_prices[2] + atr_val * 0.3, 2),
                    "detail": f"Right shoulder lower than head ({price_fmt(h_prices[1])}); neckline {price_fmt(neck)}.",
                }
            )
        if l_prices[1] < l_prices[0] - atr_val * 0.5 and l_prices[1] < l_prices[2] - atr_val * 0.5 and abs(l_prices[0] - l_prices[2]) <= atr_val * 1.2:
            neck = max(h_prices[-2:])
            patterns.append(
                {
                    "name": "Inverse Head & Shoulders",
                    "category": "chart_pattern",
                    "direction": "bullish",
                    "strength": 63,
                    "time": int(lows[-1]["time"]),
                    "target": round(neck + (neck - l_prices[1]) * 0.8, 2),
                    "invalidation": round(l_prices[2] - atr_val * 0.3, 2),
                    "detail": f"Right shoulder higher than head ({price_fmt(l_prices[1])}); neckline {price_fmt(neck)}.",
                }
            )

    # 5. BTC-specific behavior: Liquidity Spike V-Reversal ("Bart / Stop-Run Snapback")
    if len(df) >= 8:
        recent6 = df.tail(6)
        max_h = float(recent6["high"].max())
        min_l = float(recent6["low"].min())
        open_6 = float(recent6["open"].iloc[0])
        if max_h - open_6 > atr_val * 1.8 and close < open_6 + atr_val * 0.25:
            patterns.append(
                {
                    "name": "BTC Stop-Run Upper V-Reversal",
                    "category": "btc_behavior",
                    "direction": "bearish",
                    "strength": 65,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(close - atr_val * 1.5, 2),
                    "invalidation": round(max_h + atr_val * 0.2, 2),
                    "detail": f"Spike to {price_fmt(max_h)} fully retraced back below origin {price_fmt(open_6)} — trapped breakout longs.",
                }
            )
        elif open_6 - min_l > atr_val * 1.8 and close > open_6 - atr_val * 0.25:
            patterns.append(
                {
                    "name": "BTC Stop-Run Lower V-Reversal",
                    "category": "btc_behavior",
                    "direction": "bullish",
                    "strength": 65,
                    "time": int(df["time"].iloc[-1]),
                    "target": round(close + atr_val * 1.5, 2),
                    "invalidation": round(min_l - atr_val * 0.2, 2),
                    "detail": f"Flush to {price_fmt(min_l)} fully reclaimed above origin {price_fmt(open_6)} — trapped breakout shorts.",
                }
            )

    # 6. BTC UTC Midnight Open Magnet behavior
    times = pd.to_datetime(df["time"], unit="s", utc=True)
    today_mask = times.dt.date == times.iloc[-1].date()
    today_rows = df[today_mask]
    if len(today_rows) >= 4:
        day_open = float(today_rows["open"].iloc[0])
        dist_atr = (close - day_open) / atr_val
        if 0.6 <= abs(dist_atr) <= 2.2:
            # Check if momentum is stalling toward day open
            last_ret = float(df["ret"].iloc[-1])
            pulling_back = (dist_atr > 0 and last_ret < 0) or (dist_atr < 0 and last_ret > 0)
            if pulling_back:
                patterns.append(
                    {
                        "name": "UTC Daily Open Magnet Pull",
                        "category": "btc_behavior",
                        "direction": "bearish" if dist_atr > 0 else "bullish",
                        "strength": 48,
                        "time": int(df["time"].iloc[-1]),
                        "target": round(day_open, 2),
                        "detail": f"Price sits {abs(dist_atr):.1f} ATR {'above' if dist_atr > 0 else 'below'} UTC open {price_fmt(day_open)} with momentum stalling.",
                    }
                )

    return patterns


def analyze_patterns(df: pd.DataFrame, structure: dict[str, Any]) -> dict[str, Any]:
    """Run candlestick and chart pattern detectors and compute net pattern bias."""
    candles = detect_candlesticks(df, structure)
    charts = detect_chart_patterns(df, structure)
    all_patterns = sorted(candles + charts, key=lambda p: p["strength"], reverse=True)

    bull = sum(p["strength"] for p in all_patterns if p["direction"] == "bullish")
    bear = sum(p["strength"] for p in all_patterns if p["direction"] == "bearish")
    net = bull - bear
    if abs(net) < 15:
        bias = "neutral"
    else:
        bias = "bullish" if net > 0 else "bearish"
    score = _clamp(net / 140.0, -1.0, 1.0)

    return {
        "active": all_patterns[:10],
        "candlesticks": candles[:6],
        "chart_patterns": charts[:6],
        "count": len(all_patterns),
        "bias": bias,
        "score": round(score, 3),
        "bullish_strength": int(bull),
        "bearish_strength": int(bear),
        "summary": (
            f"{len(all_patterns)} active price-action / BTC patterns ({bias} lean, top: {all_patterns[0]['name']})."
            if all_patterns
            else "No dominant candlestick or geometric pattern on the current bar."
        ),
    }


def price_fmt(value: float) -> str:
    return f"{float(value):,.1f}"
