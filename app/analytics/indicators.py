from __future__ import annotations

import math

import numpy as np
import pandas as pd

RESOLUTION_SECONDS = {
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
    "1w": 604800,
}


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=max(2, period // 3)).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    result = 100 - (100 / (1 + rs))
    return result.fillna(50.0)


def true_range(frame: pd.DataFrame) -> pd.Series:
    previous_close = frame["close"].shift(1)
    return pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - previous_close).abs(),
            (frame["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)


def atr(frame: pd.DataFrame, period: int = 14) -> pd.Series:
    return true_range(frame).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def macd(series: pd.Series) -> tuple[pd.Series, pd.Series, pd.Series]:
    fast = ema(series, 12)
    slow = ema(series, 26)
    line = fast - slow
    signal = line.ewm(span=9, adjust=False).mean()
    return line, signal, line - signal


def session_vwap(frame: pd.DataFrame) -> pd.Series:
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3
    day = pd.to_datetime(frame["time"], unit="s", utc=True).dt.floor("D")
    pv = typical * frame["volume"]
    cumulative_pv = pv.groupby(day).cumsum()
    cumulative_volume = frame["volume"].groupby(day).cumsum().replace(0, np.nan)
    return (cumulative_pv / cumulative_volume).ffill()


def anchored_vwap(frame: pd.DataFrame, anchor_index: int) -> pd.Series:
    typical = (frame["high"] + frame["low"] + frame["close"]) / 3
    anchor_index = max(0, min(int(anchor_index), len(frame) - 1))
    pv = (typical.iloc[anchor_index:] * frame["volume"].iloc[anchor_index:]).cumsum()
    volume = frame["volume"].iloc[anchor_index:].cumsum().replace(0, np.nan)
    result = pd.Series(index=frame.index, dtype=float)
    result.iloc[anchor_index:] = (pv / volume).to_numpy()
    return result.ffill()


def percentile_rank(series: pd.Series, window: int = 200) -> pd.Series:
    def rank(values: np.ndarray) -> float:
        if len(values) < 5:
            return 50.0
        return float(np.mean(values <= values[-1]) * 100)

    return series.rolling(window, min_periods=10).apply(rank, raw=True).fillna(50.0)


def rolling_zscore(series: pd.Series, window: int = 50) -> pd.Series:
    mean = series.rolling(window, min_periods=max(5, window // 3)).mean()
    std = series.rolling(window, min_periods=max(5, window // 3)).std(ddof=0)
    return ((series - mean) / std.replace(0, np.nan)).fillna(0.0)


def enrich(frame: pd.DataFrame, resolution: str = "5m") -> pd.DataFrame:
    df = frame.copy().reset_index(drop=True)
    df["atr"] = atr(df, 14).ffill()
    df["atr_pct"] = (df["atr"] / df["close"] * 100).replace([np.inf, -np.inf], np.nan).fillna(0)
    df["ema21"] = ema(df["close"], 21)
    df["ema50"] = ema(df["close"], 50)
    df["ema200"] = ema(df["close"], 200)
    df["rsi14"] = rsi(df["close"], 14)
    df["macd"], df["macd_signal"], df["macd_hist"] = macd(df["close"])
    df["vwap"] = session_vwap(df)
    df["vol_sma20"] = df["volume"].rolling(20, min_periods=5).mean()
    df["vol_z"] = rolling_zscore(df["volume"], 50)
    df["vol_rank"] = percentile_rank(df["volume"], 200)
    df["body"] = (df["close"] - df["open"]).abs()
    df["range"] = (df["high"] - df["low"]).replace(0, np.nan)
    df["body_ratio"] = (df["body"] / df["range"]).fillna(0).clip(0, 1)
    df["upper_wick"] = df["high"] - df[["open", "close"]].max(axis=1)
    df["lower_wick"] = df[["open", "close"]].min(axis=1) - df["low"]
    df["clv"] = (
        ((df["close"] - df["low"]) - (df["high"] - df["close"]))
        / df["range"].replace(0, np.nan)
    ).fillna(0.0)
    df["delta_proxy"] = df["volume"] * df["clv"]
    df["cvd"] = df["delta_proxy"].cumsum()
    df["ret"] = df["close"].pct_change().fillna(0.0)
    periods_per_year = 365 * 24 * 3600 / RESOLUTION_SECONDS.get(resolution, 300)
    df["realized_vol"] = (
        df["ret"].rolling(30, min_periods=10).std(ddof=0) * math.sqrt(periods_per_year) * 100
    ).fillna(0)
    df["rv_rank"] = percentile_rank(df["realized_vol"], 200)
    df["trend_slope"] = (
        df["ema21"].diff(10) / df["atr"].replace(0, np.nan)
    ).fillna(0.0)
    return df
