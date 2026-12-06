from __future__ import annotations

"""Live Delta Exchange India public market feed.

The REST terminal is a snapshot. This module keeps a continuously updated
in-memory view of the tape, top-of-book, ticker, mark/funding and the latest
candle for every supported resolution, then fans those updates out to browser
clients over a local WebSocket.

Public endpoint: wss://public-socket.india.delta.exchange
"""

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

import pandas as pd
import websockets

log = logging.getLogger(__name__)

WS_URL = "wss://public-socket.india.delta.exchange"
CONTRACT_VALUE = 0.001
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
}
CANDLE_RESOLUTIONS = ("1m", "5m", "15m", "1h", "4h", "1d")


class DeltaLiveFeed:
    def __init__(self, symbol: str = "BTCUSD") -> None:
        self.symbol = symbol
        self.price: float | None = None
        self.ticker: dict[str, Any] = {}
        self.trades: deque[dict[str, Any]] = deque(maxlen=4000)
        self.book: dict[str, list[dict[str, float]]] = {"bids": [], "asks": []}
        self._book_state: dict[str, dict[float, float]] = {"bids": {}, "asks": {}}
        self._book_seq: int | None = None
        self.candles: dict[str, dict[str, Any]] = {}
        self.mark_price: float | None = None
        self.funding_rate: float | None = None
        self.next_funding: int | None = None
        self.clients: set[asyncio.Queue] = set()
        self.connected = False
        self.last_message_at: float | None = None
        self._task: asyncio.Task | None = None
        self._ws: Any = None
        self._resubscribing = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="delta-live-feed")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        self.connected = False

    async def _run(self) -> None:
        while True:
            try:
                async with websockets.connect(
                    WS_URL,
                    ping_interval=20,
                    ping_timeout=10,
                    open_timeout=6,
                    max_size=4 * 1024 * 1024,
                    close_timeout=5,
                ) as ws:
                    self._ws = ws
                    self.connected = True
                    await self._subscribe(ws)
                    log.info("Delta live feed connected")
                    async for raw in ws:
                        self.last_message_at = time.time()
                        try:
                            self._handle(json.loads(raw))
                        except Exception as exc:  # a bad frame must not kill the feed
                            log.debug("Live frame ignored: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Delta live feed disconnected: %s", exc)
            finally:
                self.connected = False
                self._ws = None
            await asyncio.sleep(2)

    async def _subscribe(self, ws: Any) -> None:
        channels = [
            {"name": "ticker", "symbols": [self.symbol]},
            {"name": "ob_updates", "symbols": [self.symbol]},
            {"name": "trades", "symbols": [self.symbol]},
            {"name": "mark_price", "symbols": [f"MARK:{self.symbol}"]},
            {"name": "funding_rate", "symbols": [self.symbol]},
        ]
        channels.extend(
            {"name": f"candlestick_{resolution}", "symbols": [self.symbol]}
            for resolution in CANDLE_RESOLUTIONS
        )
        await ws.send(
            json.dumps(
                {
                    "type": "subscribe",
                    "payload": {"channels": channels},
                }
            )
        )

    # ------------------------------------------------------------------ parsing
    def _handle(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "ticker":
            self._handle_ticker(message)
        elif kind == "trades":
            self._handle_trade(message)
        elif kind == "ob_l2":
            self._handle_book(message)
        elif kind == "ob_updates":
            self._handle_book_updates(message)
        elif kind == "mark_price":
            self.mark_price = _float(message.get("p"))
            if self.mark_price:
                self.ticker["mark_price"] = self.mark_price
        elif kind == "funding_rate":
            self.funding_rate = _float(message.get("fr"))
            self.next_funding = int(message.get("nfr") or 0) or None
            if self.funding_rate is not None:
                self.ticker["funding_rate"] = self.funding_rate
        elif isinstance(kind, str) and kind.startswith("candlestick_"):
            self._handle_candle(kind, message)

    def _handle_ticker(self, message: dict[str, Any]) -> None:
        rows = message.get("d") or []
        if not rows:
            return
        item = rows[0]
        ohlc = list(item.get("ohlc") or []) + [None, None, None, None]
        quotes = list(item.get("q") or []) + [None, None, None, None, None]
        oi = list(item.get("oi") or []) + [None, None]
        mark = _float(item.get("m"))
        spot = _float(message.get("sp"))
        close = _float(ohlc[3])
        self.ticker = {
            "mark_price": mark,
            "spot_price": spot,
            "oi": _float(oi[0]),
            "oi_change_usd_6h": _float(oi[1]),
            "ltp_change_24h": _float(item.get("m24hc")),
            "mark_change_24h": _float(item.get("m24hc")),
            "open": _float(ohlc[0]),
            "high": _float(ohlc[1]),
            "low": _float(ohlc[2]),
            "close": close,
            "best_bid": _float(quotes[2]),
            "best_ask": _float(quotes[0]),
            "funding_rate": self.funding_rate,
        }
        if close:
            self.price = close
        self.broadcast(
            {
                "type": "tick",
                "price": self.price,
                "ticker": self.ticker,
                "ts": int(time.time()),
            }
        )

    def _handle_trade(self, message: dict[str, Any]) -> None:
        price = _float(message.get("p"))
        size = _float(message.get("s"))
        if not price or not size:
            return
        buyer_role = str(message.get("r") or "")
        side = "buy" if buyer_role == "t" else "sell"
        trade = {
            "time": int(int(message.get("t") or 0) / 1_000_000),
            "price": round(price, 2),
            "size": round(size, 4),
            "side": side,
            "notional": round(price * size * CONTRACT_VALUE, 2),
        }
        self.trades.append(trade)
        self.price = price
        self.broadcast({"type": "trade", "trade": trade})

    def _handle_book(self, message: dict[str, Any]) -> None:
        asks = [
            {"price": float(level[0]), "size": float(level[1])}
            for level in (message.get("a") or [])
            if len(level) >= 2
        ]
        bids = [
            {"price": float(level[0]), "size": float(level[1])}
            for level in (message.get("b") or [])
            if len(level) >= 2
        ]
        if not asks or not bids:
            return
        self.book = {"bids": bids, "asks": asks}
        self.broadcast({"type": "book", "book": self.book})

    def _handle_book_updates(self, message: dict[str, Any]) -> None:
        action = message.get("action")
        if action == "error":
            log.warning("Order-book stream error: %s", message.get("msg"))
            self._schedule_resubscribe()
            return
        sequence = message.get("seq")
        if action == "snapshot":
            self._book_state = {"bids": {}, "asks": {}}
            self._book_seq = int(sequence) if sequence is not None else None
        elif action == "update":
            if self._book_seq is not None and sequence is not None and int(sequence) != self._book_seq + 1:
                # A dropped frame means the local book is no longer trustworthy.
                self._book_state = {"bids": {}, "asks": {}}
                self._book_seq = None
                self._schedule_resubscribe()
                return
            self._book_seq = int(sequence) if sequence is not None else self._book_seq
        else:
            return

        for side, key in (("bids", "b"), ("asks", "a")):
            for level in message.get(key) or []:
                if len(level) < 2:
                    continue
                price = float(level[0])
                size = float(level[1])
                if size <= 0:
                    self._book_state[side].pop(price, None)
                else:
                    self._book_state[side][price] = size
        self._publish_book()

    def _publish_book(self) -> None:
        bids = sorted(self._book_state["bids"].items(), key=lambda item: item[0], reverse=True)[:180]
        asks = sorted(self._book_state["asks"].items(), key=lambda item: item[0])[:180]
        if not bids or not asks:
            return
        self.book = {
            "bids": [{"price": price, "size": size} for price, size in bids],
            "asks": [{"price": price, "size": size} for price, size in asks],
        }
        self.broadcast({"type": "book", "book": self.book})

    def _schedule_resubscribe(self) -> None:
        if self._resubscribing or self._ws is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._resubscribing = True
        loop.create_task(self._resubscribe_book())

    async def _resubscribe_book(self) -> None:
        if self._ws is None:
            self._resubscribing = False
            return
        try:
            await self._ws.send(
                json.dumps(
                    {
                        "type": "subscribe",
                        "payload": {
                            "channels": [{"name": "ob_updates", "symbols": [self.symbol]}]
                        },
                    }
                )
            )
        except Exception as exc:
            log.debug("Order-book resubscribe failed: %s", exc)
        finally:
            self._resubscribing = False

    def _handle_candle(self, kind: str, message: dict[str, Any]) -> None:
        resolution = kind.replace("candlestick_", "")
        seconds = RESOLUTION_SECONDS.get(resolution)
        if not seconds:
            return
        timestamp = int(message.get("ts") or 0) / 1_000_000
        if not timestamp:
            return
        candle = {
            "time": int(timestamp // seconds * seconds),
            "open": round(_float(message.get("o")) or 0, 2),
            "high": round(_float(message.get("h")) or 0, 2),
            "low": round(_float(message.get("l")) or 0, 2),
            "close": round(_float(message.get("c")) or 0, 2),
            "volume": round(_float(message.get("v")) or 0, 2),
        }
        if not candle["close"]:
            return
        self.candles[resolution] = candle
        self.broadcast(
            {
                "type": "candle",
                "resolution": resolution,
                "candle": candle,
            }
        )

    # ------------------------------------------------------------------ fan-out
    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.clients.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self.clients.discard(queue)

    def broadcast(self, message: dict[str, Any]) -> None:
        for queue in list(self.clients):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    def snapshot(self) -> dict[str, Any]:
        return {
            "type": "snapshot",
            "price": self.price,
            "ticker": self.ticker,
            "book": self.book,
            "trades": list(self.trades)[-60:],
            "candles": self.candles,
            "mark_price": self.mark_price,
            "funding_rate": self.funding_rate,
            "connected": self.connected,
            "stale": self.last_message_at is None or time.time() - self.last_message_at > 30,
            "ts": int(time.time()),
        }

    # ------------------------------------------------------------------ engine bridge
    def trades_frame(self) -> pd.DataFrame:
        if not self.trades:
            return pd.DataFrame(columns=["time", "price", "size", "side", "notional"])
        return pd.DataFrame(list(self.trades)[-500:])

    def merge_bundle(self, bundle: dict[str, Any]) -> dict[str, Any]:
        """Overlay the live tape/book/ticker onto a REST bundle."""
        if self.trades:
            bundle["trades"] = self.trades_frame()
        if self.book["bids"] and self.book["asks"]:
            bundle["orderbook"] = {
                "bids": self.book["bids"],
                "asks": self.book["asks"],
            }
        if self.ticker:
            bundle["ticker"] = {**(bundle.get("ticker") or {}), **self.ticker}
        resolution = bundle.get("resolution")
        live = self.candles.get(resolution) if resolution else None
        frame = bundle.get("candles")
        if live and frame is not None and len(frame):
            last_time = int(frame["time"].iloc[-1])
            if live["time"] == last_time:
                for key in ("open", "high", "low", "close", "volume"):
                    frame.loc[frame.index[-1], key] = live[key]
            elif live["time"] > last_time:
                bundle["candles"] = pd.concat(
                    [frame, pd.DataFrame([live])],
                    ignore_index=True,
                )
        return bundle


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number
