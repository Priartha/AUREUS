from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd


def volume_profile(df: pd.DataFrame, bins: int = 52, lookback: int = 500) -> dict[str, Any]:
    data = df.tail(lookback)
    if data.empty:
        return {"bins": [], "poc": None, "vah": None, "val": None, "total": 0}
    price_low = float(data["low"].min())
    price_high = float(data["high"].max())
    if price_high <= price_low:
        return {"bins": [], "poc": None, "vah": None, "val": None, "total": 0}

    edges = np.linspace(price_low, price_high, bins + 1)
    centers = (edges[:-1] + edges[1:]) / 2
    profile = np.zeros(bins, dtype=float)

    for row in data.itertuples(index=False):
        low = max(float(row.low), price_low)
        high = min(float(row.high), price_high)
        if high <= low:
            idx = min(bins - 1, max(0, int((low - price_low) / (price_high - price_low) * bins)))
            profile[idx] += float(row.volume)
            continue
        start = max(0, int((low - price_low) / (price_high - price_low) * bins))
        end = min(bins - 1, int((high - price_low) / (price_high - price_low) * bins))
        span = max(high - low, 1e-9)
        for idx in range(start, end + 1):
            bin_low, bin_high = edges[idx], edges[idx + 1]
            overlap = max(0.0, min(high, bin_high) - max(low, bin_low))
            if overlap > 0:
                profile[idx] += float(row.volume) * overlap / span

    total = float(profile.sum())
    poc_idx = int(np.argmax(profile))
    target = total * 0.70
    included = {poc_idx}
    accumulated = profile[poc_idx]
    lower, upper = poc_idx - 1, poc_idx + 1
    while accumulated < target and (lower >= 0 or upper < bins):
        lower_value = profile[lower] if lower >= 0 else -1
        upper_value = profile[upper] if upper < bins else -1
        if upper_value >= lower_value and upper < bins:
            included.add(upper)
            accumulated += profile[upper]
            upper += 1
        elif lower >= 0:
            included.add(lower)
            accumulated += profile[lower]
            lower -= 1
        else:
            break

    vah = float(edges[max(included) + 1])
    val = float(edges[min(included)])
    smooth = pd.Series(profile).rolling(3, center=True, min_periods=1).mean().to_numpy()
    hvn: list[float] = []
    lvn: list[float] = []
    for idx in range(2, bins - 2):
        local = smooth[idx - 2 : idx + 3]
        if smooth[idx] == local.max() and profile[idx] > total / bins * 1.15:
            hvn.append(float(centers[idx]))
        if smooth[idx] == local.min() and profile[idx] < total / bins * 0.55:
            lvn.append(float(centers[idx]))

    current = float(data["close"].iloc[-1])
    bin_list = [
        {
            "price": round(float(centers[idx]), 2),
            "volume": round(float(profile[idx]), 2),
            "pct": round(float(profile[idx] / total * 100), 2) if total else 0,
            "in_value_area": idx in included,
            "is_poc": idx == poc_idx,
        }
        for idx in range(bins - 1, -1, -1)
    ]
    return {
        "bins": bin_list,
        "poc": round(float(centers[poc_idx]), 2),
        "vah": round(vah, 2),
        "val": round(val, 2),
        "hvn": [round(v, 2) for v in hvn[-5:]],
        "lvn": [round(v, 2) for v in lvn[-5:]],
        "total": round(total, 2),
        "current_price": round(current, 2),
        "in_value_area": val <= current <= vah,
        "position": "above value" if current > vah else "below value" if current < val else "inside value",
        "lookback_bars": len(data),
    }


def orderbook_metrics(book: dict[str, Any] | None, contract_value: float = 0.001) -> dict[str, Any]:
    if not book:
        return {}
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    if not bids or not asks:
        return {}
    best_bid = float(bids[0]["price"])
    best_ask = float(asks[0]["price"])
    mid = (best_bid + best_ask) / 2
    spread = best_ask - best_bid
    bands = {"10bp": 0.001, "25bp": 0.0025, "50bp": 0.005, "100bp": 0.01}

    def side_notional(levels: list[dict[str, Any]], direction: str, band: float) -> float:
        total = 0.0
        for level in levels:
            price = float(level["price"])
            distance = (mid - price) / mid if direction == "bid" else (price - mid) / mid
            if 0 <= distance <= band:
                total += price * float(level["size"]) * contract_value
        return total

    depth = {}
    for label, band in bands.items():
        bid_value = side_notional(bids, "bid", band)
        ask_value = side_notional(asks, "ask", band)
        total = bid_value + ask_value
        depth[label] = {
            "bid": round(bid_value),
            "ask": round(ask_value),
            "imbalance": round((bid_value - ask_value) / total * 100, 1) if total else 0,
        }

    def walls(levels: list[dict[str, Any]], side: str) -> list[dict[str, Any]]:
        values = [
            {
                "price": float(level["price"]),
                "notional": float(level["price"]) * float(level["size"]) * contract_value,
            }
            for level in levels
        ]
        if not values:
            return []
        median = float(np.median([v["notional"] for v in values])) or 1.0
        candidates = sorted(values, key=lambda v: v["notional"], reverse=True)[:3]
        return [
            {
                "side": side,
                "price": round(item["price"], 2),
                "notional": round(item["notional"]),
                "distance_pct": round((item["price"] - mid) / mid * 100, 3),
                "multiple": round(item["notional"] / median, 1),
            }
            for item in candidates
            if item["notional"] > median * 2
        ]

    return {
        "best_bid": round(best_bid, 2),
        "best_ask": round(best_ask, 2),
        "mid": round(mid, 2),
        "spread": round(spread, 2),
        "spread_bp": round(spread / mid * 10000, 2),
        "depth": depth,
        "imbalance": depth["50bp"]["imbalance"],
        "walls": walls(bids, "bid") + walls(asks, "ask"),
        "levels_sampled": {"bids": len(bids), "asks": len(asks)},
    }


def trades_flow(trades: pd.DataFrame | None, contract_value: float = 0.001) -> dict[str, Any]:
    if trades is None or trades.empty:
        return {"available": False}
    buy = trades[trades["side"] == "buy"]
    sell = trades[trades["side"] == "sell"]
    buy_notional = float(buy["notional"].sum())
    sell_notional = float(sell["notional"].sum())
    total = buy_notional + sell_notional
    large = trades.nlargest(6, "notional")
    return {
        "available": True,
        "window_seconds": int(trades["time"].max() - trades["time"].min()) if len(trades) > 1 else 0,
        "buy_notional": round(buy_notional),
        "sell_notional": round(sell_notional),
        "delta_notional": round(buy_notional - sell_notional),
        "delta_pct": round((buy_notional - sell_notional) / total * 100, 1) if total else 0,
        "buy_ratio": round(len(buy) / len(trades) * 100, 1),
        "trades": int(len(trades)),
        "avg_notional": round(total / max(len(trades), 1)),
        "large_prints": [
            {
                "time": int(row.time),
                "price": round(float(row.price), 2),
                "size": round(float(row.size), 2),
                "side": row.side,
                "notional": round(float(row.notional)),
            }
            for row in large.itertuples(index=False)
        ],
        "dominant": "buyers" if buy_notional > sell_notional else "sellers",
    }


def auction_state(df: pd.DataFrame, trades: pd.DataFrame | None, book: dict[str, Any] | None) -> dict[str, Any]:
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else last
    atr_value = float(last.get("atr", 0) or 1)
    volume_z = float(last.get("vol_z", 0) or 0)
    body_ratio = float(last.get("body_ratio", 0) or 0)
    bar_range = float(last["high"] - last["low"])
    absorption = volume_z > 1.3 and body_ratio < 0.42 and bar_range < atr_value * 0.85
    expansion = body_ratio > 0.62 and bar_range > atr_value * 1.15
    cvd_slope = float(df["cvd"].iloc[-1] - df["cvd"].iloc[-21]) if len(df) > 21 else 0.0
    price_slope = float(df["close"].iloc[-1] - df["close"].iloc[-21]) if len(df) > 21 else 0.0
    divergence = "none"
    if price_slope > 0 and cvd_slope < 0:
        divergence = "bearish price/flow divergence"
    elif price_slope < 0 and cvd_slope > 0:
        divergence = "bullish price/flow divergence"

    profile = volume_profile(df)
    metrics = orderbook_metrics(book)
    flow = trades_flow(trades)
    return {
        "profile": profile,
        "orderbook": metrics,
        "trades": flow,
        "volume_z": round(volume_z, 2),
        "volume_rank": round(float(last.get("vol_rank", 50) or 50), 1),
        "relative_volume": round(float(last["volume"]) / max(float(last.get("vol_sma20", last["volume"]) or 1), 1e-9), 2),
        "delta_proxy": round(float(last.get("delta_proxy", 0) or 0), 2),
        "cvd": round(float(last.get("cvd", 0) or 0), 2),
        "cvd_slope_20": round(cvd_slope, 2),
        "absorption": absorption,
        "expansion": expansion,
        "divergence": divergence,
        "last_bar": {
            "open": float(last["open"]),
            "high": float(last["high"]),
            "low": float(last["low"]),
            "close": float(last["close"]),
            "volume": float(last["volume"]),
            "range_atr": round(bar_range / atr_value, 2) if atr_value else 0,
            "change_pct": round((float(last["close"]) / float(prev["close"]) - 1) * 100, 3) if float(prev["close"]) else 0,
        },
    }

def naked_pocs(df: pd.DataFrame, lookback: int = 500, max_levels: int = 4) -> list[dict[str, Any]]:
    """Prior-session POCs that price has not revisited.

    An untested point of control is a genuine auction magnet: the session that
    built it never resolved value there, so revisits tend to be fast and
    reactive. Only completed sessions are considered.
    """
    data = df.tail(lookback)
    if len(data) < 60:
        return []
    days = pd.to_datetime(data["time"], unit="s", utc=True).dt.floor("D")
    out: list[dict[str, Any]] = []
    for day, group in data.groupby(days):
        if len(group) < 12:
            continue
        profile = volume_profile(group, bins=36, lookback=len(group))
        poc = profile.get("poc")
        if not poc:
            continue
        later = data[data["time"] > group["time"].max()]
        if later.empty:
            continue
        tested = bool(((later["low"] <= poc) & (later["high"] >= poc)).any())
        if tested:
            continue
        out.append(
            {
                "price": float(poc),
                "label": f"Naked POC {day.date()}",
                "kind": "poc",
                "note": "Untested prior-session POC; a magnet on the next revisit.",
                "priority": 4,
            }
        )
    return out[-max_levels:]
