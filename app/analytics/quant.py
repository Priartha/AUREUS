from __future__ import annotations

"""Institutional quantitative microstructure, volatility, and regime models.

Implements range-based volatility estimators (Garman-Klass, Parkinson),
fractal market memory (Hurst exponent via R/S, Variance Ratio test),
market impact & liquidity fragility (Kyle's Lambda, Amihud illiquidity),
informed-flow toxicity (VPIN proxy), Kalman fair-value state filter,
VWAP standard-deviation bands, and Wyckoff market-phase classification.
"""

import math
from typing import Any

import numpy as np
import pandas as pd

from .indicators import RESOLUTION_SECONDS


def _safe(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def garman_klass_vol(df: pd.DataFrame, window: int = 30, resolution: str = "5m") -> tuple[float, float]:
    """Annualized Garman-Klass and Parkinson range-based volatility (%)."""
    if len(df) < 10:
        return 0.0, 0.0
    sub = df.tail(window)
    h = np.maximum(sub["high"].to_numpy(dtype=float), 1e-9)
    l = np.maximum(sub["low"].to_numpy(dtype=float), 1e-9)
    o = np.maximum(sub["open"].to_numpy(dtype=float), 1e-9)
    c = np.maximum(sub["close"].to_numpy(dtype=float), 1e-9)

    log_hl = np.log(h / l)
    log_co = np.log(c / o)

    parkinson_var = float(np.mean((log_hl ** 2) / (4.0 * math.log(2.0))))
    gk_var = float(np.mean(0.5 * (log_hl ** 2) - (2.0 * math.log(2.0) - 1.0) * (log_co ** 2)))
    gk_var = max(gk_var, 0.0)

    periods_per_year = 365 * 24 * 3600 / RESOLUTION_SECONDS.get(resolution, 300)
    ann_factor = math.sqrt(periods_per_year) * 100.0
    return round(math.sqrt(gk_var) * ann_factor, 2), round(math.sqrt(parkinson_var) * ann_factor, 2)


def hurst_exponent(series: pd.Series, min_window: int = 8) -> float:
    """Rescaled range (R/S) Hurst exponent on log returns.

    H > 0.55 indicates persistent trend memory;
    H < 0.45 indicates mean-reverting / rotational behavior;
    H ~ 0.50 indicates random walk.
    """
    prices = series.dropna().to_numpy(dtype=float)
    if len(prices) < 64:
        return 0.5
    returns = np.diff(np.log(np.maximum(prices, 1e-9)))
    n = len(returns)
    lags = []
    rs_means = []
    max_lag = min(n // 2, 128)
    lag = min_window
    while lag <= max_lag:
        chunks = n // lag
        if chunks < 2:
            break
        rs_vals = []
        for idx in range(chunks):
            chunk = returns[idx * lag : (idx + 1) * lag]
            mean_c = np.mean(chunk)
            dev = np.cumsum(chunk - mean_c)
            r = float(np.max(dev) - np.min(dev))
            s = float(np.std(chunk, ddof=1))
            if s > 1e-12 and r > 0:
                rs_vals.append(r / s)
        if rs_vals:
            lags.append(math.log(lag))
            rs_means.append(math.log(float(np.mean(rs_vals))))
        lag = int(lag * 1.5) if int(lag * 1.5) > lag else lag + 2

    if len(lags) < 3:
        return 0.5
    slope, _ = np.polyfit(lags, rs_means, 1)
    return round(_clamp(float(slope), 0.15, 0.88), 3)


def variance_ratio(series: pd.Series, q: int = 5) -> float:
    """Lo-MacKinlay Variance Ratio VR(q).

    VR(q) > 1 suggests positive serial correlation (momentum / trending);
    VR(q) < 1 suggests negative serial correlation (mean reversion / chop).
    """
    prices = series.dropna().to_numpy(dtype=float)
    if len(prices) < max(40, q * 6):
        return 1.0
    log_p = np.log(np.maximum(prices, 1e-9))
    r1 = np.diff(log_p)
    rq = log_p[q:] - log_p[:-q]
    var1 = float(np.var(r1, ddof=1))
    varq = float(np.var(rq, ddof=1))
    if var1 <= 1e-15:
        return 1.0
    return round(_clamp(varq / (q * var1), 0.2, 2.5), 3)


def kaufman_efficiency(series: pd.Series, period: int = 20) -> float:
    """Kaufman Efficiency Ratio in [0, 1]. Higher = cleaner directional trend."""
    if len(series) <= period:
        return 0.5
    sub = series.tail(period + 1).to_numpy(dtype=float)
    net = abs(sub[-1] - sub[0])
    path = float(np.sum(np.abs(np.diff(sub))))
    if path <= 1e-12:
        return 0.0
    return round(_clamp(net / path, 0.0, 1.0), 3)


def choppiness_index(df: pd.DataFrame, period: int = 14) -> float:
    """Choppiness Index in [0, 100]. > 61.8 = sideways coil; < 38.2 = strong trend."""
    if len(df) < period + 2:
        return 50.0
    sub = df.tail(period)
    tr_sum = float(sub["atr"].sum()) if "atr" in sub else float((sub["high"] - sub["low"]).sum())
    hh = float(sub["high"].max())
    ll = float(sub["low"].min())
    span = hh - ll
    if span <= 1e-12 or tr_sum <= 0:
        return 50.0
    val = 100.0 * math.log10(tr_sum / span) / math.log10(period)
    return round(_clamp(val, 0.0, 100.0), 1)


def return_entropy(series: pd.Series, window: int = 60, bins: int = 9) -> float:
    """Normalized Shannon entropy of returns in [0, 1]. Higher = more random/noisy."""
    rets = series.pct_change().dropna().tail(window).to_numpy(dtype=float)
    if len(rets) < 20:
        return 0.75
    counts, _ = np.histogram(rets, bins=bins)
    probs = counts / max(counts.sum(), 1)
    probs = probs[probs > 0]
    if len(probs) <= 1:
        return 0.0
    ent = -float(np.sum(probs * np.log2(probs)))
    return round(_clamp(ent / math.log2(bins), 0.0, 1.0), 3)


def vwap_bands(df: pd.DataFrame) -> dict[str, float]:
    """Session VWAP with volume-weighted standard deviation bands and z-score."""
    if df.empty:
        return {"vwap": 0.0, "std": 0.0, "z": 0.0, "upper_1": 0.0, "lower_1": 0.0, "upper_2": 0.0, "lower_2": 0.0}
    day = pd.to_datetime(df["time"], unit="s", utc=True).dt.floor("D")
    today = day.iloc[-1]
    sub = df[day == today]
    if len(sub) < 3:
        sub = df.tail(24)
    typical = ((sub["high"] + sub["low"] + sub["close"]) / 3.0).to_numpy(dtype=float)
    vol = np.maximum(sub["volume"].to_numpy(dtype=float), 1e-9)
    total_v = float(np.sum(vol))
    vwap_val = float(np.sum(typical * vol) / total_v) if total_v > 0 else float(df["vwap"].iloc[-1])
    var = float(np.sum(vol * ((typical - vwap_val) ** 2)) / total_v) if total_v > 0 else 0.0
    std = max(math.sqrt(max(var, 0.0)), float(df["atr"].iloc[-1]) * 0.25 if "atr" in df else 1e-6)
    close = float(df["close"].iloc[-1])
    z = (close - vwap_val) / std if std > 0 else 0.0
    return {
        "vwap": round(vwap_val, 2),
        "std": round(std, 2),
        "z": round(_clamp(z, -5.0, 5.0), 2),
        "upper_1": round(vwap_val + std, 2),
        "lower_1": round(vwap_val - std, 2),
        "upper_2": round(vwap_val + 2.0 * std, 2),
        "lower_2": round(vwap_val - 2.0 * std, 2),
    }


def squeeze_state(df: pd.DataFrame, period: int = 20) -> dict[str, Any]:
    """Bollinger Band vs Keltner Channel compression detector."""
    if len(df) < period + 2:
        return {"squeeze": False, "ratio": 1.0, "bb_z": 0.0}
    closes = df["close"].tail(period)
    mid = float(closes.mean())
    std = float(closes.std(ddof=0))
    atr_val = float(df["atr"].iloc[-1]) if "atr" in df else std
    bb_half = 2.0 * std
    kc_half = 1.5 * atr_val
    ratio = bb_half / max(kc_half, 1e-9)
    bb_z = (float(df["close"].iloc[-1]) - mid) / max(std, 1e-9)
    return {
        "squeeze": ratio < 1.0,
        "ratio": round(ratio, 3),
        "bb_z": round(_clamp(bb_z, -4.0, 4.0), 2),
    }


def kalman_fair_value(series: pd.Series, process_var: float = 1e-5, meas_var: float = 2e-4) -> dict[str, float]:
    """1D Kalman filter tracking fair price and drift velocity."""
    values = series.dropna().to_numpy(dtype=float)
    if len(values) < 10:
        last = float(values[-1]) if len(values) else 0.0
        return {"fair_value": round(last, 2), "z_stretch": 0.0, "velocity_bp": 0.0}
    log_p = np.log(np.maximum(values, 1e-9))
    x = float(log_p[0])
    v = 0.0
    p_x = 1.0
    innovations: list[float] = []
    for obs in log_p[1:]:
        x_pred = x + v
        p_pred = p_x + process_var
        innov = float(obs - x_pred)
        innovations.append(innov)
        k = p_pred / (p_pred + meas_var)
        x = x_pred + k * innov
        v = 0.85 * v + 0.15 * k * innov
        p_x = (1.0 - k) * p_pred
    fair = math.exp(x)
    innov_std = max(float(np.std(innovations[-30:], ddof=0)), 1e-5)
    z_stretch = (log_p[-1] - x) / innov_std
    return {
        "fair_value": round(fair, 2),
        "z_stretch": round(_clamp(z_stretch, -5.0, 5.0), 2),
        "velocity_bp": round(v * 10000.0, 2),
    }


def kyle_lambda_and_vpin(df: pd.DataFrame, trades: pd.DataFrame | None) -> dict[str, Any]:
    """Estimate trade-tape VPIN and price impact; do not substitute candle proxies."""
    amihud = 0.0
    if len(df) >= 2:
        sub = df.tail(24)
        dollar_volume = np.maximum(sub["close"].to_numpy(dtype=float) * sub["volume"].to_numpy(dtype=float) * 0.001, 1.0)
        amihud = float(np.mean(np.abs(sub["ret"].to_numpy(dtype=float)) / dollar_volume) * 1e9)

    unavailable = {
        "available": False,
        "source": "Delta aggressor-signed trade tape",
        "trades": 0,
        "vpin_buckets": 0,
        "kyle_lambda": None,
        "lambda_z": None,
        "vpin": None,
        "amihud": round(amihud, 4),
    }
    if trades is None or trades.empty or not {"price", "size", "side"}.issubset(trades.columns):
        return unavailable

    frame = trades.copy()
    for column in ("price", "size"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["side"] = frame["side"].astype(str).str.lower()
    frame = frame.dropna(subset=["price", "size"])
    frame = frame[(frame["price"] > 0) & (frame["size"] > 0) & frame["side"].isin(["buy", "sell"])]
    if "time" in frame:
        frame["time"] = pd.to_numeric(frame["time"], errors="coerce")
        frame = frame.dropna(subset=["time"]).sort_values("time")
    if len(frame) < 40:
        return {**unavailable, "trades": int(len(frame))}

    if "notional" not in frame:
        frame["notional"] = frame["price"] * frame["size"] * 0.001
    else:
        frame["notional"] = pd.to_numeric(frame["notional"], errors="coerce")
        frame = frame.dropna(subset=["notional"])
    frame = frame[frame["notional"] > 0]
    if len(frame) < 40:
        return {**unavailable, "trades": int(len(frame))}

    sizes = frame["size"].to_numpy(dtype=float)
    signs = np.where(frame["side"].to_numpy() == "buy", 1.0, -1.0)
    bucket_count = min(50, max(10, len(frame) // 10))
    bucket_size = float(sizes.sum()) / bucket_count
    bucket_ratios: list[float] = []
    bucket_total = bucket_buy = bucket_sell = 0.0
    for size, sign in zip(sizes, signs):
        remaining = float(size)
        while remaining > 1e-12:
            portion = min(remaining, bucket_size - bucket_total)
            if sign > 0:
                bucket_buy += portion
            else:
                bucket_sell += portion
            bucket_total += portion
            remaining -= portion
            if bucket_total >= bucket_size - 1e-12:
                bucket_ratios.append(abs(bucket_buy - bucket_sell) / bucket_size)
                bucket_total = bucket_buy = bucket_sell = 0.0

    prices = frame["price"].to_numpy(dtype=float)
    notionals = frame["notional"].to_numpy(dtype=float) * signs
    price_changes = np.diff(prices)
    signed_notional = notionals[1:]
    denominator = float(np.dot(signed_notional, signed_notional))
    if denominator <= 1e-12 or not bucket_ratios:
        return {**unavailable, "trades": int(len(frame))}

    impact_rates = np.abs(price_changes) / np.maximum(np.abs(signed_notional), 1e-9)
    impact_std = float(np.std(impact_rates, ddof=0))
    lambda_z = (
        (float(np.mean(impact_rates[-20:])) - float(np.mean(impact_rates))) / impact_std
        if impact_std > 1e-12
        else 0.0
    )
    return {
        "available": True,
        "source": "Delta aggressor-signed trade tape",
        "trades": int(len(frame)),
        "vpin_buckets": len(bucket_ratios),
        "kyle_lambda": round(float(np.dot(signed_notional, price_changes) / denominator) * 1_000_000, 4),
        "lambda_z": round(_clamp(lambda_z, -4.0, 4.0), 2),
        "vpin": round(_clamp(float(np.mean(bucket_ratios)), 0.0, 1.0), 3),
        "amihud": round(amihud, 4),
    }


def wyckoff_phase(
    df: pd.DataFrame,
    structure: dict[str, Any],
    hurst: float,
    squeeze: dict[str, Any],
    chop: float,
) -> dict[str, str]:
    """Classify the institutional Wyckoff auction phase."""
    trend = structure.get("trend", "neutral")
    zone = (structure.get("range") or {}).get("zone", "equilibrium")
    pos = float((structure.get("range") or {}).get("position_pct", 50.0))
    cvd_slope = float(df["cvd"].iloc[-1] - df["cvd"].iloc[-21]) if "cvd" in df and len(df) > 21 else 0.0
    price_slope = float(df["close"].iloc[-1] - df["close"].iloc[-21]) if len(df) > 21 else 0.0

    if squeeze.get("squeeze") or chop >= 61.8:
        if cvd_slope > 0 and pos < 55:
            return {"phase": "Accumulation Coil", "note": "Compressed volatility with positive candle-flow proxy."}
        if cvd_slope < 0 and pos > 45:
            return {"phase": "Distribution Coil", "note": "Compressed volatility with negative candle-flow proxy."}
        return {"phase": "Re-Accumulation / Compression", "note": "Volatility squeeze building directional energy."}

    if trend == "bullish" and hurst >= 0.52:
        if price_slope > 0 and cvd_slope < 0 and zone == "premium":
            return {"phase": "Distribution / Buying Climax Risk", "note": "Markup reaching premium while candle-flow proxy diverges."}
        return {"phase": "Markup", "note": "Persistent bullish structure with trend memory."}

    if trend == "bearish" and hurst >= 0.52:
        if price_slope < 0 and cvd_slope > 0 and zone == "discount":
            return {"phase": "Accumulation / Selling Climax Risk", "note": "Markdown reaching discount while candle-flow proxy turns positive."}
        return {"phase": "Markdown", "note": "Persistent bearish structure with downside continuation."}

    if pos <= 35 and cvd_slope > 0:
        return {"phase": "Accumulation / Spring", "note": "Rotational discount zone with positive candle-flow proxy."}
    if pos >= 65 and cvd_slope < 0:
        return {"phase": "Distribution / Upthrust", "note": "Rotational premium zone with negative candle-flow proxy."}
    return {"phase": "Equilibrium Rotation", "note": "Two-sided auction rotating around fair value."}


def analyze_quant(
    df: pd.DataFrame,
    structure: dict[str, Any],
    resolution: str = "5m",
    trades: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Compute full institutional quantitative diagnostics."""
    gk_vol, park_vol = garman_klass_vol(df, 30, resolution)
    cc_vol = round(_safe(df["realized_vol"].iloc[-1], 0.0), 2)
    vol_efficiency = round(gk_vol / max(cc_vol, 1.0), 2) if cc_vol > 0 else 1.0

    hurst = hurst_exponent(df["close"])
    vr5 = variance_ratio(df["close"], 5)
    ker = kaufman_efficiency(df["close"], 20)
    chop = choppiness_index(df, 14)
    entropy = return_entropy(df["close"], 60)
    vwap = vwap_bands(df)
    squeeze = squeeze_state(df, 20)
    kalman = kalman_fair_value(df["close"])
    impact = kyle_lambda_and_vpin(df, trades)
    wyckoff = wyckoff_phase(df, structure, hurst, squeeze, chop)

    if hurst >= 0.56 and vr5 >= 0.95:
        memory_regime = "trending / persistent"
    elif hurst <= 0.44 and vr5 <= 1.05:
        memory_regime = "mean-reverting"
    elif hurst >= 0.56 or vr5 >= 1.12:
        memory_regime = "trending / noisy"
    elif hurst <= 0.46 or vr5 <= 0.85:
        memory_regime = "rotational / choppy"
    else:
        memory_regime = "balanced / random-walk"

    # Directional quantitative edge score in [-1, 1]
    # Only fade VWAP deviations when the market is genuinely mean-reverting and stretched;
    # otherwise treat positive/negative VWAP acceptance as trend confirmation.
    vel_score = _clamp(kalman["velocity_bp"] / 10.0, -0.5, 0.5)
    if hurst <= 0.46 and abs(vwap["z"]) >= 1.35:
        vwap_edge = _clamp(-vwap["z"] / 3.0, -0.45, 0.45)
    elif abs(vwap["z"]) >= 2.3:
        vwap_edge = _clamp(-vwap["z"] / 4.5, -0.35, 0.35)
    else:
        vwap_edge = _clamp(vwap["z"] / 3.5, -0.35, 0.35)
    quant_score = _clamp(vel_score + vwap_edge, -1.0, 1.0)

    return {
        "hurst": hurst,
        "variance_ratio_5": vr5,
        "memory_regime": memory_regime,
        "efficiency_ratio": ker,
        "choppiness": chop,
        "entropy": entropy,
        "volatility": {
            "close_to_close": cc_vol,
            "garman_klass": gk_vol,
            "parkinson": park_vol,
            "gk_cc_ratio": vol_efficiency,
        },
        "vwap_bands": vwap,
        "squeeze": squeeze,
        "kalman": kalman,
        "microstructure": impact,
        "wyckoff": wyckoff,
        "quant_score": round(quant_score, 3),
    }
