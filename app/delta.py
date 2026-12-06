from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import pandas as pd

from .config import settings

log = logging.getLogger(__name__)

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


class DeltaError(RuntimeError):
    pass


class DeltaClient:
    """Thin, defensive client for Delta Exchange India public market data."""

    def __init__(self) -> None:
        self.base = settings.delta_base_url.rstrip("/")
        self.symbol = settings.delta_symbol
        self._client = httpx.AsyncClient(
            base_url=self.base,
            timeout=httpx.Timeout(settings.request_timeout_seconds),
            headers={
                "Accept": "application/json",
                "User-Agent": "AureusResearchTerminal/1.0",
            },
            follow_redirects=True,
        )
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_lock = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None, ttl: float = 0) -> Any:
        key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        if ttl:
            async with self._cache_lock:
                hit = self._cache.get(key)
                if hit and hit[0] > time.time():
                    return hit[1]

        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await self._client.get(path, params=params)
                if response.status_code == 429:
                    retry_after = float(response.headers.get("X-RATE-LIMIT-RESET", "1000")) / 1000
                    await asyncio.sleep(min(max(retry_after, 0.5), 4.0))
                    continue
                response.raise_for_status()
                payload = response.json()
                if not payload.get("success", True):
                    raise DeltaError(str(payload.get("error", "Delta API returned an error")))
                result = payload.get("result")
                if ttl:
                    async with self._cache_lock:
                        self._cache[key] = (time.time() + ttl, result)
                return result
            except (httpx.HTTPError, ValueError, DeltaError) as exc:
                last_error = exc
                if attempt < 2:
                    await asyncio.sleep(0.35 * (attempt + 1))
        raise DeltaError(f"Delta request failed for {path}: {last_error}") from last_error

    async def candles(self, resolution: str, limit: int = 500, symbol: str | None = None) -> pd.DataFrame:
        seconds = RESOLUTION_SECONDS.get(resolution)
        if not seconds:
            raise ValueError(f"Unsupported resolution: {resolution}")
        limit = max(20, min(int(limit), 2000))
        end = int(time.time())
        start = end - seconds * limit
        rows = await self._get(
            "/v2/history/candles",
            {
                "resolution": resolution,
                "symbol": symbol or self.symbol,
                "start": start,
                "end": end,
            },
            ttl=min(20, max(5, seconds // 12)),
        )
        if not rows:
            raise DeltaError(f"No candles returned for {symbol or self.symbol} {resolution}")

        frame = pd.DataFrame(rows)
        for column in ("open", "high", "low", "close", "volume"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame["volume"] = frame["volume"].fillna(0.0)
        frame["time"] = pd.to_numeric(frame["time"], errors="coerce").astype("int64")
        frame = (
            frame.dropna(subset=["open", "high", "low", "close"])
            .drop_duplicates(subset=["time"], keep="last")
            .sort_values("time")
            .reset_index(drop=True)
        )
        return frame[["time", "open", "high", "low", "close", "volume"]]

    async def ticker(self) -> dict[str, Any]:
        result = await self._get(f"/v2/tickers/{self.symbol}", ttl=2)
        if not result:
            raise DeltaError("Ticker unavailable")
        return _clean_ticker(result)

    async def tickers(self, symbols: list[str] | None = None) -> dict[str, dict[str, Any]]:
        result = await self._get(
            "/v2/tickers", {"contract_types": "perpetual_futures"}, ttl=5
        )
        if not result:
            return {}
        wanted = set(symbols or [])
        return {
            item["symbol"]: _clean_ticker(item)
            for item in result
            if item.get("symbol") and (not wanted or item["symbol"] in wanted)
        }

    async def trades(self, limit: int = 500) -> pd.DataFrame:
        rows = await self._get(f"/v2/trades/{self.symbol}", ttl=2)
        if not rows:
            return pd.DataFrame(columns=["time", "price", "size", "side", "notional"])
        frame = pd.DataFrame(rows)
        frame["price"] = pd.to_numeric(frame["price"], errors="coerce")
        frame["size"] = pd.to_numeric(frame["size"], errors="coerce")
        frame["time"] = pd.to_numeric(frame.get("timestamp"), errors="coerce")
        frame = frame.dropna(subset=["price", "size", "time"]).copy()
        if frame.empty:
            return pd.DataFrame(columns=["time", "price", "size", "side", "notional"])
        frame["time"] = (frame["time"] / 1_000_000).astype("int64")
        frame["side"] = frame.apply(
            lambda r: "buy" if r.get("buyer_role") == "taker" else "sell", axis=1
        )
        contract_value = 0.001
        frame["notional"] = frame["price"] * frame["size"] * contract_value
        frame = frame.sort_values("time", ascending=False)
        return frame.head(limit).reset_index(drop=True)

    async def orderbook(self, depth: int = 180) -> dict[str, Any]:
        result = await self._get(f"/v2/l2orderbook/{self.symbol}", ttl=2)
        if not result:
            raise DeltaError("Order book unavailable")
        buys = []
        sells = []
        for side, target in (("buy", buys), ("sell", sells)):
            for level in (result.get(side) or [])[:depth]:
                price = _float(level.get("price"))
                size = _float(level.get("size"))
                if price and size:
                    target.append({"price": price, "size": size})
        buys.sort(key=lambda item: item["price"], reverse=True)
        sells.sort(key=lambda item: item["price"])
        return {
            "bids": buys,
            "asks": sells,
            "last_updated_at": result.get("last_updated_at"),
        }

    async def derivative_history(self, resolution: str = "1h", limit: int = 72) -> dict[str, pd.DataFrame]:
        async def one(prefix: str) -> tuple[str, pd.DataFrame]:
            try:
                frame = await self.candles(resolution, limit, symbol=f"{prefix}:{self.symbol}")
                return prefix.lower(), frame
            except Exception as exc:  # a partial feed should not take down the terminal
                log.warning("Derivative feed %s failed: %s", prefix, exc)
                return prefix.lower(), pd.DataFrame()

        pairs = await asyncio.gather(one("OI"), one("FUNDING"), one("MARK"))
        return dict(pairs)

    async def market_bundle(self, resolution: str = "5m", limit: int = 500) -> dict[str, Any]:
        timeframes = ["15m", "1h", "4h", "1d"]
        tasks = [
            self.candles(resolution, limit),
            self.ticker(),
            self.trades(),
            self.orderbook(),
            self.derivative_history("1h", 96),
        ]
        tasks.extend(self.candles(tf, 320) for tf in timeframes)
        results = await asyncio.gather(*tasks, return_exceptions=True)
        names = ["candles", "ticker", "trades", "orderbook", "derivatives"] + [f"tf_{tf}" for tf in timeframes]
        bundle: dict[str, Any] = {"resolution": resolution, "symbol": self.symbol}
        errors: list[str] = []
        for name, result in zip(names, results):
            if isinstance(result, Exception):
                errors.append(f"{name}: {result}")
                bundle[name] = None
            else:
                bundle[name] = result
        if bundle["candles"] is None:
            raise DeltaError("; ".join(errors) or "Candle feed unavailable")
        bundle["errors"] = errors
        bundle["fetched_at"] = int(time.time())
        return bundle


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean_ticker(result: dict[str, Any]) -> dict[str, Any]:
    numeric = {
        "close",
        "open",
        "high",
        "low",
        "volume",
        "turnover",
        "turnover_usd",
        "mark_price",
        "spot_price",
        "mark_basis",
        "funding_rate",
        "oi",
        "oi_value",
        "oi_value_usd",
        "oi_contracts",
        "ltp_change_24h",
        "mark_change_24h",
        "oi_change_usd_6h",
        "tick_size",
        "contract_value",
    }
    clean: dict[str, Any] = {}
    for key, value in result.items():
        if key in numeric:
            clean[key] = _float(value)
        elif key == "quotes" and isinstance(value, dict):
            clean[key] = {
                "best_bid": _float(value.get("best_bid")),
                "best_ask": _float(value.get("best_ask")),
                "bid_size": _float(value.get("bid_size")),
                "ask_size": _float(value.get("ask_size")),
            }
        elif key in {
            "symbol",
            "description",
            "contract_type",
            "product_trading_status",
            "timestamp",
            "time",
            "underlying_asset_symbol",
        }:
            clean[key] = value
    return clean
