from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd


@dataclass
class BookMemory:
    """Short rolling memory of order-book state used to detect pulled liquidity."""

    maxlen: int = 48
    history: dict[str, deque] = field(default_factory=dict)

    def update(self, symbol: str, metrics: dict[str, Any], price: float) -> list[dict[str, Any]]:
        if not metrics:
            return []
        bucket = self.history.setdefault(symbol, deque(maxlen=self.maxlen))
        previous = list(bucket)
        snapshot = {
            "time": int(datetime.now(timezone.utc).timestamp()),
            "mid": metrics.get("mid"),
            "best_bid": metrics.get("best_bid"),
            "best_ask": metrics.get("best_ask"),
            "imbalance": metrics.get("imbalance", 0),
            "depth": metrics.get("depth", {}),
            "walls": metrics.get("walls", []),
        }
        findings = _book_anomalies(previous, snapshot, price)
        bucket.append(snapshot)
        return findings

    def summary(self, symbol: str) -> dict[str, Any]:
        bucket = list(self.history.get(symbol) or [])
        if len(bucket) < 3:
            return {}
        imbalances = [float(item.get("imbalance", 0) or 0) for item in bucket]
        average = float(np.mean(imbalances))
        sign = 1 if average >= 0 else -1
        persistence = float(np.mean([1 if (value >= 0) == (sign > 0) else 0 for value in imbalances]) * 100)
        walls = [len(item.get("walls", [])) for item in bucket]
        return {
            "snapshots": len(bucket),
            "avg_imbalance": round(average, 1),
            "persistence_pct": round(persistence, 1),
            "avg_walls": round(float(np.mean(walls)), 1),
            "latest_imbalance": round(imbalances[-1], 1),
        }


def _book_anomalies(
    previous: list[dict[str, Any]], current: dict[str, Any], price: float
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    if not previous:
        return findings
    prior = previous[-1]
    prior_mid = float(prior.get("mid") or price)
    current_mid = float(current.get("mid") or price)

    for wall in prior.get("walls", []):
        if wall.get("multiple", 0) < 2.5:
            continue
        distance = abs(float(wall["price"]) - prior_mid) / prior_mid
        if distance > 0.0025:
            continue
        still_there = any(
            abs(float(now["price"]) - float(wall["price"])) <= prior_mid * 0.0004
            and float(now.get("notional", 0)) >= float(wall.get("notional", 0)) * 0.35
            for now in current.get("walls", [])
        )
        crossed = (
            wall["side"] == "bid" and current_mid < float(wall["price"])
        ) or (
            wall["side"] == "ask" and current_mid > float(wall["price"])
        )
        approached = (
            wall["side"] == "bid" and price <= float(wall["price"]) * 1.001
        ) or (
            wall["side"] == "ask" and price >= float(wall["price"]) * 0.999
        )
        if not still_there and (crossed or approached):
            findings.append(
                {
                    "kind": "LIQUIDITY PULL",
                    "severity": 62 if crossed else 48,
                    "confidence": 0.62 if crossed else 0.48,
                    "direction": "bullish" if wall["side"] == "ask" else "bearish",
                    "title": f"{wall['side'].title()} wall pulled near {wall['price']:,.1f}",
                    "evidence": (
                        f"A {wall.get('multiple', 0):.1f}x median {wall['side']} wall "
                        f"({wall.get('notional', 0):,.0f} USD) vanished while price "
                        f"{'traded through it' if crossed else 'approached it'}."
                    ),
                    "level": float(wall["price"]),
                }
            )

    prior_imbalance = float(prior.get("imbalance", 0))
    current_imbalance = float(current.get("imbalance", 0))
    if abs(prior_imbalance) >= 35 and abs(current_imbalance - prior_imbalance) >= 45:
        direction = "bearish" if prior_imbalance > 0 else "bullish"
        if np.sign(current_imbalance - prior_imbalance) != np.sign(prior_imbalance):
            findings.append(
                {
                    "kind": "DEPTH FLIP",
                    "severity": 50,
                    "confidence": 0.5,
                    "direction": direction,
                    "title": "Order-book imbalance flipped",
                    "evidence": (
                        f"50bp depth imbalance moved from {prior_imbalance:+.1f}% to "
                        f"{current_imbalance:+.1f}% within one refresh."
                    ),
                    "level": current_mid,
                }
            )
    return findings


def _event_near(events: list[dict[str, Any]], index: int, window: int = 3) -> list[dict[str, Any]]:
    return [e for e in events if abs(int(e.get("index", -999)) - index) <= window]


def _bar_note(row: pd.Series, tags: list[str]) -> str:
    if not tags:
        return "Balanced rotation; no structural anomaly."
    phrases = {
        "BOS": "displacement through structure",
        "CHoCH": "character change",
        "SWEEP": "liquidity sweep / stop run",
        "FAILED BREAK": "failed breakout",
        "ABSORPTION": "high-volume absorption",
        "LIQUIDATION": "forced deleveraging footprint",
        "DISPLACEMENT": "displacement candle",
        "REJECTION": "wick rejection",
        "INSIDE": "inside-bar compression",
        "OUTSIDE": "outside-bar expansion",
        "UPTHRUST": "upthrust above range",
        "SPRING": "spring below range",
        "DISTRIBUTION": "distribution signature",
        "ACCUMULATION": "accumulation signature",
    }
    return "; ".join(phrases.get(tag, tag.lower()) for tag in tags) + "."


def move_ledger(
    df: pd.DataFrame,
    structure: dict[str, Any],
    auction: dict[str, Any],
    limit: int = 48,
) -> list[dict[str, Any]]:
    """Tag every recent bar with the auction / structure events visible at that time."""
    events = structure.get("events", [])
    start = max(25, len(df) - limit)
    prior_high = df["high"].rolling(20, min_periods=5).max().shift(1)
    prior_low = df["low"].rolling(20, min_periods=5).min().shift(1)
    ledger: list[dict[str, Any]] = []

    for i in range(start, len(df)):
        row = df.iloc[i]
        tags: list[str] = []
        bias = "neutral"
        for event in _event_near(events, i, 0):
            tags.append(event["type"])
            bias = event.get("direction", "neutral")

        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        open_ = float(row["open"])
        body = abs(close - open_)
        rng = max(high - low, 1e-9)
        upper_wick = high - max(open_, close)
        lower_wick = min(open_, close) - low
        atr_value = float(row.get("atr", rng) or rng)
        vol_z = float(row.get("vol_z", 0) or 0)

        if body > atr_value * 1.25 and float(row.get("body_ratio", 0)) > 0.6:
            tags.append("DISPLACEMENT")
        if vol_z > 1.4 and float(row.get("body_ratio", 0)) < 0.40:
            tags.append("ABSORPTION")
        prior_high_value = prior_high.iloc[i]
        prior_low_value = prior_low.iloc[i]
        if pd.notna(prior_high_value) and high > float(prior_high_value) and close < float(prior_high_value):
            tags.append("FAILED BREAK")
            bias = "bearish"
        if pd.notna(prior_low_value) and low < float(prior_low_value) and close > float(prior_low_value):
            tags.append("FAILED BREAK")
            bias = "bullish"
        if rng > atr_value * 2.0 and vol_z > 1.8:
            tags.append("LIQUIDATION")
        if upper_wick > body * 1.8 and upper_wick > atr_value * 0.45:
            tags.append("REJECTION")
            bias = "bearish"
        if lower_wick > body * 1.8 and lower_wick > atr_value * 0.45:
            tags.append("REJECTION")
            bias = "bullish"
        if i > 0:
            prev = df.iloc[i - 1]
            if high < float(prev["high"]) and low > float(prev["low"]):
                tags.append("INSIDE")
            if high > float(prev["high"]) and low < float(prev["low"]):
                tags.append("OUTSIDE")

        ledger.append(
            {
                "time": int(row["time"]),
                "open": round(open_, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close, 2),
                "volume": round(float(row["volume"]), 2),
                "volume_z": round(vol_z, 2),
                "tags": list(dict.fromkeys(tags)),
                "bias": bias,
                "note": _bar_note(row, list(dict.fromkeys(tags))),
            }
        )
    return ledger


def detect_traps(
    df: pd.DataFrame,
    structure: dict[str, Any],
    auction: dict[str, Any],
    positioning: dict[str, Any] | None = None,
    cross_asset: dict[str, Any] | None = None,
    book_findings: list[dict[str, Any]] | None = None,
    orderflow: dict[str, Any] | None = None,
) -> dict[str, Any]:
    traps: list[dict[str, Any]] = []
    last = df.iloc[-1]
    atr_value = float(last.get("atr", 0) or float(last["close"]) * 0.004)
    close = float(last["close"])
    high = float(last["high"])
    low = float(last["low"])
    vol_z = float(last.get("vol_z", 0) or 0)
    rsi_value = float(last.get("rsi14", 50) or 50)

    swings = structure.get("swings", [])
    liquidity = structure.get("liquidity_pools", [])
    events = structure.get("events", [])
    recent_high = max((s["price"] for s in swings[-6:] if s["type"] == "high"), default=None)
    recent_low = min((s["price"] for s in swings[-6:] if s["type"] == "low"), default=None)

    # 1. Sweep / SFP / stop run, especially at equal-liquidity pools.
    for pool in liquidity[-4:]:
        pool_price = float(pool["price"])
        touched = (
            high > pool_price + atr_value * 0.02
            if pool["kind"] == "high"
            else low < pool_price - atr_value * 0.02
        )
        reclaimed = close < pool_price if pool["kind"] == "high" else close > pool_price
        if touched and reclaimed:
            is_high = pool["kind"] == "high"
            severity = 58 + min(18, int(vol_z * 6)) + min(8, pool.get("touches", 2) * 2)
            traps.append(
                {
                    "kind": "UPTHRUST" if is_high else "SPRING",
                    "severity": min(92, severity),
                    "confidence": 0.58 + min(0.2, vol_z * 0.05),
                    "direction": "bearish" if is_high else "bullish",
                    "title": ("Buy-side liquidity swept and rejected" if is_high else "Sell-side liquidity swept and reclaimed"),
                    "evidence": (
                        f"Price pierced {'equal highs' if is_high else 'equal lows'} at "
                        f"{pool_price:,.1f} with {pool.get('touches', 2)} prior touches, "
                        f"then closed back {'below' if is_high else 'above'} the pool. "
                        f"Volume z-score {vol_z:.1f}."
                    ),
                    "level": round(pool_price, 2),
                    "time": int(last["time"]),
                }
            )
            break

    # 2. Failed breakout of the working range / recent swing.
    if recent_high and high > recent_high and close < recent_high:
        traps.append(
            {
                "kind": "FAILED BREAK",
                "severity": min(88, 54 + int(vol_z * 8)),
                "confidence": 0.55 + min(0.2, vol_z * 0.05),
                "direction": "bearish",
                "title": "Failed breakout above recent swing high",
                "evidence": (
                    f"High {high:,.1f} cleared {recent_high:,.1f} but close {close:,.1f} "
                    "rejected back inside the prior range."
                ),
                "level": round(recent_high, 2),
                "time": int(last["time"]),
            }
        )
    if recent_low and low < recent_low and close > recent_low:
        traps.append(
            {
                "kind": "FAILED BREAK",
                "severity": min(88, 54 + int(vol_z * 8)),
                "confidence": 0.55 + min(0.2, vol_z * 0.05),
                "direction": "bullish",
                "title": "Failed breakdown below recent swing low",
                "evidence": (
                    f"Low {low:,.1f} cleared {recent_low:,.1f} but close {close:,.1f} "
                    "reclaimed back inside the prior range."
                ),
                "level": round(recent_low, 2),
                "time": int(last["time"]),
            }
        )

    # 2b. Wick rejection / upthrust / spring without an equal-liquidity pool.
    upper_wick = high - max(float(last["open"]), close)
    lower_wick = min(float(last["open"]), close) - low
    midpoint = (high + low) / 2
    if upper_wick > atr_value * 0.9 and close < midpoint and vol_z > 0.6:
        traps.append(
            {
                "kind": "UPTHRUST WICK",
                "severity": min(84, 50 + int(upper_wick / atr_value * 10)),
                "confidence": 0.56,
                "direction": "bearish",
                "title": "Upper wick rejection",
                "evidence": (
                    f"Upper wick {upper_wick / atr_value:.1f} ATR with close in the lower half "
                    f"of the bar and volume z {vol_z:.1f} — supply overwhelmed the push."
                ),
                "level": round(high, 2),
                "time": int(last["time"]),
            }
        )
    if lower_wick > atr_value * 0.9 and close > midpoint and vol_z > 0.6:
        traps.append(
            {
                "kind": "SPRING WICK",
                "severity": min(84, 50 + int(lower_wick / atr_value * 10)),
                "confidence": 0.56,
                "direction": "bullish",
                "title": "Lower wick rejection",
                "evidence": (
                    f"Lower wick {lower_wick / atr_value:.1f} ATR with close in the upper half "
                    f"of the bar and volume z {vol_z:.1f} — demand absorbed the flush."
                ),
                "level": round(low, 2),
                "time": int(last["time"]),
            }
        )

    # 2c. Failed value-area breakout: price leaves value then closes back inside.
    profile = auction.get("profile") or {}
    vah = profile.get("vah")
    val = profile.get("val")
    if vah and high > float(vah) and close < float(vah):
        traps.append(
            {
                "kind": "FAILED VALUE BREAK",
                "severity": 58,
                "confidence": 0.55,
                "direction": "bearish",
                "title": "Failed breakout above value area",
                "evidence": (
                    f"High {high:,.1f} traded above VAH {float(vah):,.1f} but close {close:,.1f} "
                    "re-entered value — breakout buyers are trapped."
                ),
                "level": round(float(vah), 2),
                "time": int(last["time"]),
            }
        )
    if val and low < float(val) and close > float(val):
        traps.append(
            {
                "kind": "FAILED VALUE BREAK",
                "severity": 58,
                "confidence": 0.55,
                "direction": "bullish",
                "title": "Failed breakdown below value area",
                "evidence": (
                    f"Low {low:,.1f} traded below VAL {float(val):,.1f} but close {close:,.1f} "
                    "re-entered value — breakout sellers are trapped."
                ),
                "level": round(float(val), 2),
                "time": int(last["time"]),
            }
        )

    # 2d. Momentum divergence at the current swing.
    if len(df) > 30:
        recent = df.tail(20)
        prior = df.iloc[-40:-20] if len(df) > 40 else df.iloc[:-20]
        if not prior.empty:
            recent_high = float(recent["high"].max())
            prior_high = float(prior["high"].max())
            recent_rsi = float(recent["rsi14"].max())
            prior_rsi = float(prior["rsi14"].max())
            if recent_high > prior_high and recent_rsi < prior_rsi - 3:
                traps.append(
                    {
                        "kind": "MOMENTUM DIVERGENCE",
                        "severity": 54,
                        "confidence": 0.52,
                        "direction": "bearish",
                        "title": "Price high with weaker momentum",
                        "evidence": (
                            f"Price made a higher high ({recent_high:,.1f} vs {prior_high:,.1f}) "
                            f"while RSI peaked lower ({recent_rsi:.1f} vs {prior_rsi:.1f})."
                        ),
                        "level": round(recent_high, 2),
                        "time": int(last["time"]),
                    }
                )
            recent_low = float(recent["low"].min())
            prior_low = float(prior["low"].min())
            recent_rsi_low = float(recent["rsi14"].min())
            prior_rsi_low = float(prior["rsi14"].min())
            if recent_low < prior_low and recent_rsi_low > prior_rsi_low + 3:
                traps.append(
                    {
                        "kind": "MOMENTUM DIVERGENCE",
                        "severity": 54,
                        "confidence": 0.52,
                        "direction": "bullish",
                        "title": "Price low with stronger momentum",
                        "evidence": (
                            f"Price made a lower low ({recent_low:,.1f} vs {prior_low:,.1f}) "
                            f"while RSI bottomed higher ({recent_rsi_low:.1f} vs {prior_rsi_low:.1f})."
                        ),
                        "level": round(recent_low, 2),
                        "time": int(last["time"]),
                    }
                )

    # 3. High-volume absorption / distribution.
    if auction.get("absorption") and len(df) >= 6:
        delta = float(auction.get("trades", {}).get("delta_notional", 0) or 0)
        if delta < 0 and close >= float(df["close"].iloc[-6]):
            traps.append(
                {
                    "kind": "DISTRIBUTION",
                    "severity": 60,
                    "confidence": 0.56,
                    "direction": "bearish",
                    "title": "Absorption with negative taker delta",
                    "evidence": "Heavy volume and a narrow range are masking sell-side taker flow at the highs.",
                    "level": round(close, 2),
                    "time": int(last["time"]),
                }
            )
        elif delta > 0 and close <= float(df["close"].iloc[-6]):
            traps.append(
                {
                    "kind": "ACCUMULATION",
                    "severity": 60,
                    "confidence": 0.56,
                    "direction": "bullish",
                    "title": "Absorption with positive taker delta",
                    "evidence": "Heavy volume and a narrow range are absorbing sell pressure at the lows.",
                    "level": round(close, 2),
                    "time": int(last["time"]),
                }
            )

    # 4. Price / CVD divergence.
    divergence = auction.get("divergence", "none")
    if divergence != "none":
        traps.append(
            {
                "kind": "FLOW DIVERGENCE",
                "severity": 56,
                "confidence": 0.55,
                "direction": "bearish" if "bearish" in divergence else "bullish",
                "title": divergence.title(),
                "evidence": "Price made directional progress while cumulative volume delta failed to confirm it.",
                "level": round(close, 2),
                "time": int(last["time"]),
            }
        )

    # 5. Liquidation / forced deleveraging.
    bar_range = high - low
    oi_change = float((positioning or {}).get("oi_change_6h_pct", 0) or 0)
    if bar_range > atr_value * 2.0 and vol_z > 1.8 and oi_change < -0.8:
        direction = "bearish" if close < float(last["open"]) else "bullish"
        traps.append(
            {
                "kind": "LIQUIDATION",
                "severity": 72,
                "confidence": 0.64,
                "direction": direction,
                "title": "Forced deleveraging footprint",
                "evidence": (
                    f"{bar_range / atr_value:.1f} ATR range on volume z {vol_z:.1f} while OI fell "
                    f"{abs(oi_change):.1f}% in 6h — move was partly liquidation, not fresh positioning."
                ),
                "level": round(close, 2),
                "time": int(last["time"]),
            }
        )

    # 6. Crowded funding / OI trap.
    if positioning:
        funding = float(positioning.get("funding_rate_pct", 0) or 0)
        funding_z = float(positioning.get("funding_z", 0) or 0)
        oi_change_24h = float(positioning.get("oi_change_24h_pct", 0) or 0)
        ema_distance = (close - float(last.get("ema21", close))) / max(atr_value, 1e-9)
        if funding_z > 1.0 and funding > 0 and ema_distance > 1.2:
            traps.append(
                {
                    "kind": "LONG CROWD",
                    "severity": min(82, 48 + int(funding_z * 8)),
                    "confidence": 0.58,
                    "direction": "bearish",
                    "title": "Crowded longs paying elevated funding",
                    "evidence": (
                        f"Funding percentile is elevated (z {funding_z:+.1f}) while price is "
                        f"{ema_distance:.1f} ATR above EMA21 and OI is {oi_change_24h:+.1f}% over 24h. "
                        "Long-squeeze fuel is building."
                    ),
                    "level": round(close, 2),
                    "time": int(last["time"]),
                }
            )
        if funding_z < -1.0 and funding < 0 and ema_distance < -1.2:
            traps.append(
                {
                    "kind": "SHORT CROWD",
                    "severity": min(82, 48 + int(abs(funding_z) * 8)),
                    "confidence": 0.58,
                    "direction": "bullish",
                    "title": "Crowded shorts paying elevated negative funding",
                    "evidence": (
                        f"Funding percentile is depressed (z {funding_z:+.1f}) while price is "
                        f"{abs(ema_distance):.1f} ATR below EMA21. Short-covering fuel is building."
                    ),
                    "level": round(close, 2),
                    "time": int(last["time"]),
                }
            )
        basis_bp = float(positioning.get("basis_bp", 0) or 0)
        if abs(basis_bp) > 25 and abs(funding_z) > 0.8:
            traps.append(
                {
                    "kind": "BASIS STRESS",
                    "severity": 52,
                    "confidence": 0.5,
                    "direction": "bearish" if basis_bp > 0 else "bullish",
                    "title": "Perpetual basis dislocation",
                    "evidence": (
                        f"Mark-index basis is {basis_bp:+.1f}bp with a stretched funding percentile; "
                        "leverage is paying up for one side of the book."
                    ),
                    "level": round(close, 2),
                    "time": int(last["time"]),
                }
            )

    # 7. Order-book spoof / liquidity-pull evidence.
    for finding in book_findings or []:
        traps.append({**finding, "time": int(last["time"])})

    # 8. Tape cluster / iceberg footprint.
    trades = auction.get("trades", {})
    prints = trades.get("large_prints", []) if trades.get("available") else []
    if prints:
        top = prints[0]
        if float(top.get("notional", 0)) > 500_000 and bar_range < atr_value * 0.65:
            traps.append(
                {
                    "kind": "TAPE ABSORPTION",
                    "severity": 48,
                    "confidence": 0.46,
                    "direction": "bullish" if top.get("side") == "buy" else "bearish",
                    "title": "Large passive print without price progress",
                    "evidence": (
                        f"A {top.get('notional', 0):,.0f} USD {top.get('side')} print hit "
                        f"{top.get('price', 0):,.1f} while the bar stayed inside "
                        f"{bar_range / atr_value:.2f} ATR — possible iceberg / absorption."
                    ),
                    "level": float(top.get("price", close)),
                    "time": int(top.get("time", last["time"])),
                }
            )

    # 9. Cross-asset idiosyncratic break.
    if cross_asset and cross_asset.get("divergence_flag"):
        traps.append(
            {
                "kind": "CROSS-ASSET DIVERGENCE",
                "severity": 44,
                "confidence": 0.43,
                "direction": "neutral",
                "title": "BTC decoupling from its risk complex",
                "evidence": cross_asset.get("divergence_text", "BTC is moving against the broader risk complex."),
                "level": round(close, 2),
                "time": int(last["time"]),
            }
        )

    # 10. Session stop hunt around prior-day extremes.
    session = (cross_asset or {}).get("session") or {}
    if session.get("low_liquidity") and session.get("swept_level"):
        traps.append(
            {
                "kind": "SESSION STOP HUNT",
                "severity": 50,
                "confidence": 0.48,
                "direction": session.get("sweep_direction", "neutral"),
                "title": "Stop hunt through session extreme",
                "evidence": session.get("sweep_text", "A session extreme was swept during a thin-liquidity window."),
                "level": session.get("swept_level"),
                "time": int(last["time"]),
            }
        )

    # 11. Order-flow forensics that are not already covered above.
    for signal in (orderflow or {}).get("signals", []):
        if signal.get("strength", 0) < 45:
            continue
        if signal.get("category") not in {"blocks", "book", "liquidity"}:
            continue
        traps.append(
            {
                "kind": f"FLOW / {signal.get('category', 'tape').upper()}",
                "severity": min(80, int(signal.get("strength", 0))),
                "confidence": 0.55,
                "direction": signal.get("direction", "neutral"),
                "title": signal.get("name", "Order-flow footprint"),
                "evidence": signal.get("evidence", ""),
                "level": signal.get("price") or round(close, 2),
                "time": int(last["time"]),
            }
        )

    # Composite scoring: strongest signal plus corroboration, capped.
    traps.sort(key=lambda t: t["severity"] * t["confidence"], reverse=True)
    if traps:
        top_score = traps[0]["severity"] * traps[0]["confidence"]
        corroboration = sum(t["severity"] * t["confidence"] for t in traps[1:]) * 0.30
        risk = min(97, int(top_score + corroboration))
        bullish = sum(t["severity"] * t["confidence"] for t in traps if t["direction"] == "bullish")
        bearish = sum(t["severity"] * t["confidence"] for t in traps if t["direction"] == "bearish")
        net = bullish - bearish
        if abs(net) < max(bullish, bearish) * 0.15:
            bias = "conflicted"
        else:
            bias = "bullish" if net > 0 else "bearish"
        threatened = "shorts" if bias == "bullish" else "longs" if bias == "bearish" else "both sides"
    else:
        risk = 0
        bias = "none"
        threatened = "none"

    risk_label = (
        "critical" if risk >= 78 else "high" if risk >= 58 else "elevated" if risk >= 38 else "contained"
    )
    posture = {
        "critical": "Stand down from chase entries; wait for a close back through the trap level.",
        "high": "Do not chase. Require a reclaim / rejection confirmation before acting.",
        "elevated": "Trade only from the edges; demand volume and delta confirmation.",
        "contained": "No dominant trap signature; structure and flow are the primary read.",
    }[risk_label]
    if bias == "bullish":
        narrative = f"Trap risk is {risk_label}; evidence points to a bear trap / short-side flush. {posture}"
    elif bias == "bearish":
        narrative = f"Trap risk is {risk_label}; evidence points to a bull trap / long-side flush. {posture}"
    elif bias == "conflicted":
        narrative = f"Trap risk is {risk_label} with conflicting evidence from both sides. {posture}"
    else:
        narrative = f"Trap risk is {risk_label}. {posture}"

    return {
        "risk_score": risk,
        "risk_label": risk_label,
        "bias": bias,
        "threatened_side": threatened,
        "active": traps[:8],
        "count": len(traps),
        "narrative": narrative,
        "posture": posture,
        "corroboration": min(100, int(sum(t["confidence"] for t in traps) / max(len(traps), 1) * 100)),
    }
