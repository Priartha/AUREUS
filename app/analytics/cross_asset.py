from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
import numpy as np
import pandas as pd

from ..delta import DeltaClient

log = logging.getLogger(__name__)

DELTA_ASSETS = [
    {"symbol": "ETHUSD", "name": "Ethereum", "group": "crypto", "yahoo": None},
    {"symbol": "SOLUSD", "name": "Solana", "group": "crypto", "yahoo": None},
    {"symbol": "XRPUSD", "name": "XRP", "group": "crypto", "yahoo": None},
    {"symbol": "BNBUSD", "name": "BNB", "group": "crypto", "yahoo": None},
    {"symbol": "DOGEUSD", "name": "Dogecoin", "group": "crypto", "yahoo": None},
    {"symbol": "LINKUSD", "name": "Chainlink", "group": "crypto", "yahoo": None},
    {"symbol": "QQQBUSD", "name": "Nasdaq 100 token", "group": "equity", "yahoo": None},
    {"symbol": "NVDABUSD", "name": "NVIDIA token", "group": "equity", "yahoo": None},
    {"symbol": "MSTRBUSD", "name": "Strategy token", "group": "equity", "yahoo": None},
    {"symbol": "COINBUSD", "name": "Coinbase token", "group": "equity", "yahoo": None},
    {"symbol": "XAUTUSD", "name": "Gold token", "group": "commodity", "yahoo": None},
    {"symbol": "OILUSD", "name": "Crude oil token", "group": "commodity", "yahoo": None},
]

YAHOO_ASSETS = [
    {"symbol": "^GSPC", "name": "S&P 500", "group": "equity", "source": "Yahoo"},
    {"symbol": "^NDX", "name": "Nasdaq 100", "group": "equity", "source": "Yahoo"},
    {"symbol": "DX-Y.NYB", "name": "US Dollar Index", "group": "fx", "source": "Yahoo"},
    {"symbol": "^TNX", "name": "US 10Y yield", "group": "rates", "source": "Yahoo"},
    {"symbol": "EURUSD=X", "name": "EUR / USD", "group": "fx", "source": "Yahoo"},
    {"symbol": "JPY=X", "name": "USD / JPY", "group": "fx", "source": "Yahoo"},
    {"symbol": "GC=F", "name": "Gold futures", "group": "commodity", "source": "Yahoo"},
]

YAHOO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
}


async def _yahoo_history(client: httpx.AsyncClient, symbol: str) -> pd.DataFrame:
    encoded = quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}"
    response = await client.get(url, params={"range": "6mo", "interval": "1d"})
    response.raise_for_status()
    payload = response.json()
    result = (payload.get("chart") or {}).get("result") or []
    if not result:
        raise ValueError(f"No Yahoo data for {symbol}")
    item = result[0]
    timestamps = item.get("timestamp") or []
    closes = ((item.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    rows = []
    for ts, close in zip(timestamps, closes):
        if close is None:
            continue
        rows.append(
            {
                "date": datetime.fromtimestamp(int(ts), tz=timezone.utc).date(),
                "close": float(close),
            }
        )
    if not rows:
        raise ValueError(f"Empty Yahoo series for {symbol}")
    frame = pd.DataFrame(rows).drop_duplicates("date", keep="last").sort_values("date")
    return frame


async def _coingecko_global(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("https://api.coingecko.com/api/v3/global")
    response.raise_for_status()
    data = response.json().get("data") or {}
    return {
        "btc_dominance": _safe_float((data.get("market_cap_percentage") or {}).get("btc")),
        "eth_dominance": _safe_float((data.get("market_cap_percentage") or {}).get("eth")),
        "total_market_cap_usd": _safe_float((data.get("total_market_cap") or {}).get("usd")),
        "total_volume_usd": _safe_float((data.get("total_volume") or {}).get("usd")),
        "market_cap_change_24h_pct": _safe_float(data.get("market_cap_change_percentage_24h_usd")),
        "active_cryptocurrencies": data.get("active_cryptocurrencies"),
    }


async def _fear_greed(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("https://api.alternative.me/fng/", params={"limit": 1})
    response.raise_for_status()
    rows = response.json().get("data") or []
    if not rows:
        return {}
    row = rows[0]
    return {
        "value": int(row.get("value", 50)),
        "classification": row.get("value_classification", "Neutral"),
        "timestamp": int(row.get("timestamp", 0)),
    }


class CrossAssetService:
    """Caches a cross-asset radar and derives correlation / risk-regime features."""

    def __init__(self, delta: DeltaClient) -> None:
        self.delta = delta
        self._cache: dict[str, Any] | None = None
        self._cache_time = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(15.0),
            headers=YAHOO_HEADERS,
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def get(self, btc_daily: pd.DataFrame | None = None, btc_intraday: pd.DataFrame | None = None) -> dict[str, Any]:
        async with self._lock:
            if self._cache and time.time() - self._cache_time < 300:
                return self._cache
            result = await self._build(btc_daily, btc_intraday)
            self._cache = result
            self._cache_time = time.time()
            return result

    async def _build(
        self, btc_daily: pd.DataFrame | None, btc_intraday: pd.DataFrame | None
    ) -> dict[str, Any]:
        errors: list[str] = []
        tickers, *rest = await asyncio.gather(
            self.delta.tickers([item["symbol"] for item in DELTA_ASSETS]),
            *[self.delta.candles("1d", 100, symbol=item["symbol"]) for item in DELTA_ASSETS],
            return_exceptions=True,
        )
        if isinstance(tickers, Exception):
            errors.append(f"Delta tickers: {tickers}")
            tickers = {}

        delta_frames: dict[str, pd.DataFrame] = {}
        for item, frame in zip(DELTA_ASSETS, rest):
            if isinstance(frame, Exception):
                errors.append(f"{item['symbol']}: {frame}")
            else:
                delta_frames[item["symbol"]] = frame

        yahoo_results = await asyncio.gather(
            *[_yahoo_history(self._client, item["symbol"]) for item in YAHOO_ASSETS],
            return_exceptions=True,
        )
        yahoo_frames: dict[str, pd.DataFrame] = {}
        for item, frame in zip(YAHOO_ASSETS, yahoo_results):
            if isinstance(frame, Exception):
                errors.append(f"{item['symbol']}: {frame}")
            else:
                yahoo_frames[item["symbol"]] = frame

        global_data, fng = await asyncio.gather(
            _coingecko_global(self._client),
            _fear_greed(self._client),
            return_exceptions=True,
        )
        if isinstance(global_data, Exception):
            errors.append(f"CoinGecko: {global_data}")
            global_data = {}
        if isinstance(fng, Exception):
            errors.append(f"Fear&Greed: {fng}")
            fng = {}

        if btc_daily is None or btc_daily.empty:
            try:
                btc_daily = await self.delta.candles("1d", 100)
            except Exception as exc:
                errors.append(f"BTCUSD 1d fallback: {exc}")
                btc_daily = pd.DataFrame()
        btc_series = _daily_close_series(btc_daily)
        btc_returns = btc_series.pct_change().dropna() if not btc_series.empty else pd.Series(dtype=float)

        assets: list[dict[str, Any]] = []
        for item in DELTA_ASSETS:
            frame = delta_frames.get(item["symbol"])
            ticker = tickers.get(item["symbol"], {}) if isinstance(tickers, dict) else {}
            if frame is None or frame.empty:
                continue
            assets.append(
                _asset_row(
                    symbol=item["symbol"],
                    name=item["name"],
                    group=item["group"],
                    frame=frame,
                    ticker=ticker,
                    btc_returns=btc_returns,
                    source="Delta India",
                )
            )

        for item in YAHOO_ASSETS:
            frame = yahoo_frames.get(item["symbol"])
            if frame is None or frame.empty:
                continue
            assets.append(
                _asset_row(
                    symbol=item["symbol"],
                    name=item["name"],
                    group=item["group"],
                    frame=frame,
                    ticker={},
                    btc_returns=btc_returns,
                    source=item["source"],
                )
            )

        spx = _find_asset(assets, "^GSPC")
        ndx = _find_asset(assets, "^NDX")
        dxy = _find_asset(assets, "DX-Y.NYB")
        us10y = _find_asset(assets, "^TNX")
        eth = _find_asset(assets, "ETHUSD")
        btc_24h = _btc_change_24h(btc_intraday)

        score = 0
        active_signals = 0
        reasons: list[str] = []
        if ndx:
            score += 1 if ndx["change_5d_pct"] > 0 else -1
            active_signals += 1
            reasons.append(f"Nasdaq 5d {ndx['change_5d_pct']:+.1f}%")
        if spx:
            score += 1 if spx["change_5d_pct"] > 0 else -1
            active_signals += 1
            reasons.append(f"S&P 5d {spx['change_5d_pct']:+.1f}%")
        if dxy:
            score += 1 if dxy["change_5d_pct"] < 0 else -1
            active_signals += 1
            reasons.append(f"DXY 5d {dxy['change_5d_pct']:+.1f}%")
        if us10y:
            score += 1 if us10y["change_5d_pct"] < 0 else -1
            active_signals += 1
            reasons.append(f"US10Y 5d {us10y['change_5d_pct']:+.1f}%")
        if global_data:
            dom_change = global_data.get("market_cap_change_24h_pct")
            if dom_change is not None:
                score += 1 if dom_change > 0 else -1
                active_signals += 1
                reasons.append(f"Total crypto mcap 24h {dom_change:+.1f}%")
        if fng:
            val = fng.get("value", 50)
            score += 1 if val >= 55 else -1 if val <= 45 else 0
            active_signals += 1
            reasons.append(f"Fear & Greed {val} ({fng.get('classification')})")
        risk_score = int(max(-100, min(100, score / max(active_signals, 1) * 100)))
        if risk_score >= 34:
            regime = "risk-on"
        elif risk_score <= -34:
            regime = "risk-off"
        else:
            regime = "mixed"

        crypto = [a for a in assets if a["group"] == "crypto"]
        breadth = (
            sum(1 for a in crypto if a["change_24h_pct"] > 0) / max(len(crypto), 1) * 100
        )
        divergence_flag = False
        divergence_text = ""
        if eth and btc_24h is not None:
            if abs(eth["change_24h_pct"] - btc_24h) > 4 and np.sign(eth["change_24h_pct"]) != np.sign(btc_24h):
                divergence_flag = True
                divergence_text = (
                    f"BTC is {btc_24h:+.1f}% over 24h while ETH is {eth['change_24h_pct']:+.1f}% — "
                    "the crypto beta complex is not confirming the move."
                )
        if ndx and btc_24h is not None and ndx["change_5d_pct"] < -2 and btc_24h > 1.5:
            divergence_flag = True
            divergence_text = (
                f"BTC is {btc_24h:+.1f}% over 24h while Nasdaq is {ndx['change_5d_pct']:+.1f}% over 5d — "
                "idiosyncratic crypto strength against a risk-off equity tape."
            )

        session = _session_state(btc_intraday)
        leaders = sorted(crypto, key=lambda a: a["change_24h_pct"], reverse=True)
        laggards = sorted(crypto, key=lambda a: a["change_24h_pct"])
        macro_assets = [a for a in assets if a["group"] in {"fx", "rates", "equity", "commodity"}]
        return {
            "assets": assets,
            "crypto": crypto,
            "macro": macro_assets,
            "risk_regime": regime,
            "risk_score": risk_score,
            "risk_reasons": reasons,
            "breadth_pct": round(breadth, 1),
            "leaders": leaders[:3],
            "laggards": laggards[-3:],
            "btc_dominance": global_data.get("btc_dominance") if isinstance(global_data, dict) else None,
            "total_market_cap_usd": global_data.get("total_market_cap_usd") if isinstance(global_data, dict) else None,
            "market_cap_change_24h_pct": global_data.get("market_cap_change_24h_pct") if isinstance(global_data, dict) else None,
            "fear_greed": fng,
            "btc_24h_pct": btc_24h,
            "divergence_flag": divergence_flag,
            "divergence_text": divergence_text,
            "session": session,
            "updated_at": int(time.time()),
            "errors": errors[:6],
            "data_quality": "complete" if len(errors) < 3 else "partial",
            "note": (
                "Correlations are descriptive, not causal. Tokenized equity/commodity perps can have "
                "different liquidity and trading hours from the underlying cash market."
            ),
        }


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _daily_close_series(frame: pd.DataFrame | None) -> pd.Series:
    if frame is None or frame.empty:
        return pd.Series(dtype=float)
    if "time" in frame.columns:
        dates = pd.to_datetime(frame["time"], unit="s", utc=True).dt.date
    elif "date" in frame.columns:
        dates = pd.Series(pd.to_datetime(frame["date"]).dt.date)
    else:
        return pd.Series(dtype=float)
    series = pd.Series(frame["close"].to_numpy(dtype=float), index=dates.to_numpy())
    return series[~series.index.duplicated(keep="last")].sort_index()


def _asset_row(
    symbol: str,
    name: str,
    group: str,
    frame: pd.DataFrame,
    ticker: dict[str, Any],
    btc_returns: pd.Series,
    source: str,
) -> dict[str, Any]:
    closes = _daily_close_series(frame)
    returns = closes.pct_change().dropna()
    aligned = pd.concat([returns.rename("asset"), btc_returns.rename("btc")], axis=1).dropna()
    corr_30 = _corr(aligned, 30)
    corr_90 = _corr(aligned, 90)
    beta_30 = _beta(aligned, 30)
    change_5d = (closes.iloc[-1] / closes.iloc[-6] - 1) * 100 if len(closes) >= 6 else 0.0
    change_30d = (closes.iloc[-1] / closes.iloc[-31] - 1) * 100 if len(closes) >= 31 else 0.0
    if len(aligned) >= 30:
        btc_30 = (aligned["btc"].tail(30).add(1).prod() - 1) * 100
    elif len(btc_returns) >= 5:
        btc_30 = (btc_returns.tail(30).add(1).prod() - 1) * 100
    else:
        btc_30 = 0.0
    change_24h = _safe_float(ticker.get("ltp_change_24h"))
    if change_24h is None:
        change_24h = float((closes.iloc[-1] / closes.iloc[-2] - 1) * 100) if len(closes) >= 2 else 0.0
    price = _safe_float(ticker.get("close")) or float(closes.iloc[-1])
    ema20 = closes.ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = closes.ewm(span=min(50, max(2, len(closes) // 2)), adjust=False).mean().iloc[-1]
    trend = "up" if price > ema20 > ema50 else "down" if price < ema20 < ema50 else "mixed"
    return {
        "symbol": symbol,
        "name": name,
        "group": group,
        "source": source,
        "price": round(price, 4 if price < 10 else 2),
        "change_24h_pct": round(change_24h, 2),
        "change_5d_pct": round(change_5d, 2),
        "change_30d_pct": round(change_30d, 2),
        "corr_30d": round(corr_30, 2) if corr_30 is not None else None,
        "corr_90d": round(corr_90, 2) if corr_90 is not None else None,
        "beta_30d": round(beta_30, 2) if beta_30 is not None else None,
        "relative_strength_30d": round(change_30d - btc_30, 2),
        "trend": trend,
        "turnover_usd": round(_safe_float(ticker.get("turnover_usd")) or 0),
    }


def _corr(aligned: pd.DataFrame, window: int) -> float | None:
    data = aligned.tail(window)
    if len(data) < 8:
        return None
    value = data["asset"].corr(data["btc"])
    return float(value) if np.isfinite(value) else None


def _beta(aligned: pd.DataFrame, window: int) -> float | None:
    data = aligned.tail(window)
    if len(data) < 8:
        return None
    variance = data["btc"].var()
    if not np.isfinite(variance) or variance <= 0:
        return None
    return float(data["asset"].cov(data["btc"]) / variance)


def _find_asset(assets: list[dict[str, Any]], symbol: str) -> dict[str, Any] | None:
    return next((a for a in assets if a["symbol"] == symbol), None)


def _btc_change_24h(frame: pd.DataFrame | None) -> float | None:
    if frame is None or len(frame) < 2:
        return None
    tail = frame[frame["time"] >= int(frame["time"].iloc[-1]) - 86400]
    if len(tail) < 2:
        return None
    return float((tail["close"].iloc[-1] / tail["close"].iloc[0] - 1) * 100)


def _session_state(frame: pd.DataFrame | None) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    hour = now.hour
    if 0 <= hour < 7:
        session_name = "Asia"
        low_liquidity = True
    elif 7 <= hour < 12:
        session_name = "London"
        low_liquidity = False
    elif 12 <= hour < 21:
        session_name = "New York"
        low_liquidity = False
    else:
        session_name = "Late New York"
        low_liquidity = True
    result = {
        "name": session_name,
        "hour_utc": hour,
        "low_liquidity": low_liquidity,
        "swept_level": None,
        "sweep_direction": "neutral",
        "sweep_text": "",
    }
    if frame is None or len(frame) < 10:
        return result
    dates = pd.to_datetime(frame["time"], unit="s", utc=True).dt.date
    unique_dates = sorted(dates.unique())
    if len(unique_dates) < 2:
        return result
    today = unique_dates[-1]
    previous = unique_dates[-2]
    previous_bars = frame[dates == previous]
    current_bars = frame[dates == today]
    if previous_bars.empty or current_bars.empty:
        return result
    pdh = float(previous_bars["high"].max())
    pdl = float(previous_bars["low"].min())
    high = float(current_bars["high"].max())
    low = float(current_bars["low"].min())
    close = float(current_bars["close"].iloc[-1])
    if high > pdh and close < pdh:
        result.update(
            {
                "swept_level": round(pdh, 2),
                "sweep_direction": "bearish",
                "sweep_text": f"Prior-day high {pdh:,.1f} was swept and rejected during the {session_name} window.",
            }
        )
    elif low < pdl and close > pdl:
        result.update(
            {
                "swept_level": round(pdl, 2),
                "sweep_direction": "bullish",
                "sweep_text": f"Prior-day low {pdl:,.2f} was swept and reclaimed during the {session_name} window.",
            }
        )
    return result
