from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .analytics.cross_asset import CrossAssetService
from .analytics.engine import HORIZON, TF_SECONDS, analyze_terminal
from .analytics.traps import BookMemory
from .config import settings
from .delta import DeltaClient, DeltaError
from .learning import LearningEngine
from .live import DeltaLiveFeed
from .news import NewsService
from .store import Store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("aureus")

BASE_DIR = Path(__file__).resolve().parent.parent
ALLOWED_TF = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}


class TerminalService:
    def __init__(
        self,
        delta: DeltaClient,
        cross: CrossAssetService,
        store: Store,
        learning: LearningEngine,
        news: NewsService,
        live: DeltaLiveFeed | None = None,
    ) -> None:
        self.delta = delta
        self.cross = cross
        self.store = store
        self.learning = learning
        self.news = news
        self.live = live
        self.book_memory = BookMemory()
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._bundle_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def get(self, timeframe: str, force: bool = False) -> dict[str, Any]:
        if timeframe not in ALLOWED_TF:
            raise HTTPException(status_code=400, detail=f"Unsupported timeframe: {timeframe}")
        cached = self._cache.get(timeframe)
        if cached and not force and time.time() - cached[0] < settings.analysis_cache_seconds:
            return cached[1]
        lock = self._locks.setdefault(timeframe, asyncio.Lock())
        async with lock:
            cached = self._cache.get(timeframe)
            if cached and not force and time.time() - cached[0] < settings.analysis_cache_seconds:
                return cached[1]
            bundle_cached = self._bundle_cache.get(timeframe)
            if bundle_cached and not force and time.time() - bundle_cached[0] < 60:
                bundle = bundle_cached[1]
            else:
                bundle = await self.delta.market_bundle(timeframe, limit=2000)
                self._bundle_cache[timeframe] = (time.time(), bundle)
            if self.live is not None:
                bundle = self.live.merge_bundle(bundle)
            cross_asset = await self.cross.get(bundle.get("tf_1d"), bundle.get("tf_15m"))
            news_digest = self.news.digest(self.store)
            analysis = analyze_terminal(
                bundle,
                cross_asset,
                self.learning.weights_for,
                self.book_memory,
                news_digest,
            )
            analysis["learning"] = self.learning.summary()
            analysis["system"] = {
                "data_source": "Delta Exchange India",
                "endpoint": settings.delta_base_url,
                "refresh_seconds": settings.analysis_cache_seconds,
                "server_time": int(time.time()),
                "version": "1.1.0",
                "api_schema_version": 2,
                "disclaimer": (
                    "Research and market-structure analytics only. Not investment advice. "
                    "Derivatives are leveraged and can lose more than the initial margin."
                ),
            }
            analysis["journal_id"] = self.store.record_analysis(analysis)
            self._cache[timeframe] = (time.time(), analysis)
            return analysis

    async def resolve(self) -> int:
        open_rows = self.store.open_analyses(limit=200)
        if not open_rows:
            self.store.set_meta("last_learning_cycle_at", int(time.time()))
            return 0
        timeframes = sorted({row["timeframe"] for row in open_rows})
        frames: dict[str, pd.DataFrame] = {}
        for tf in timeframes:
            if tf not in ALLOWED_TF:
                continue
            try:
                # Enough history to cover a journal entry plus its resolution horizon.
                frames[tf] = await self.delta.candles(tf, 600)
            except Exception as exc:
                log.warning("Resolution feed %s failed: %s", tf, exc)
        resolved = self.learning.resolve_open(frames)
        self.store.set_meta("last_learning_cycle_at", int(time.time()))
        if resolved:
            log.info("Self-learning resolved %s journal entries", resolved)
        return resolved


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = Store(BASE_DIR / "data" / "aureus.db")
    delta = DeltaClient()
    cross = CrossAssetService(delta)
    news = NewsService()
    learning = LearningEngine(store)
    live = DeltaLiveFeed(settings.delta_symbol)
    await live.start()
    service = TerminalService(delta, cross, store, learning, news, live)
    app.state.service = service
    app.state.store = store
    app.state.learning = learning
    app.state.news = news
    app.state.live = live

    async def maintenance_loop() -> None:
        await asyncio.sleep(8)
        while True:
            try:
                await service.resolve()
                last_news = int(store.get_meta("last_news_update") or 0)
                if time.time() - last_news > 1800:
                    result = await news.ingest(store)
                    log.info("News self-update: %s", result)
                last_context = int(store.get_meta("last_context_snapshot") or 0)
                if time.time() - last_context > 21600:
                    try:
                        bundle = await delta.market_bundle("1h", 200)
                        cross_asset = await cross.get(bundle.get("tf_1d"), bundle.get("tf_15m"))
                        store.save_context(cross_asset)
                        store.set_meta("last_context_snapshot", int(time.time()))
                    except Exception as exc:
                        log.warning("Context snapshot failed: %s", exc)
            except Exception as exc:
                log.exception("Maintenance cycle failed: %s", exc)
            await asyncio.sleep(150)

    async def analysis_loop() -> None:
        await asyncio.sleep(6)
        last_generated = 0
        while True:
            try:
                analysis = await service.get("5m", force=False)
                if int(analysis.get("generated_at", 0)) != last_generated:
                    last_generated = int(analysis.get("generated_at", 0))
                    live.broadcast({"type": "analysis", "data": analysis})
            except Exception as exc:
                log.warning("Live analysis cycle failed: %s", exc)
            await asyncio.sleep(8)

    task = asyncio.create_task(maintenance_loop())
    analysis_task = asyncio.create_task(analysis_loop())
    try:
        yield
    finally:
        for pending in (task, analysis_task):
            pending.cancel()
            try:
                await pending
            except asyncio.CancelledError:
                pass
        await live.stop()
        await asyncio.gather(
            delta.close(),
            cross.close(),
            news.close(),
            return_exceptions=True,
        )


app = FastAPI(
    title="Aureus BTC Research Terminal",
    version="1.1.0",
    description="Delta Exchange India BTC perpetual market-structure research terminal.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(
        BASE_DIR / "static" / "index.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/terminal")
async def terminal(
    response: Response,
    tf: str = Query("5m"),
    force: bool = Query(False),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    service: TerminalService = app.state.service
    try:
        return await service.get(tf, force=force)
    except DeltaError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:
        log.exception("Terminal analysis failed")
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/learning")
async def learning() -> dict[str, Any]:
    return app.state.learning.summary()


@app.get("/api/news")
async def news(limit: int = 24, refresh: bool = False) -> dict[str, Any]:
    if refresh:
        await app.state.news.ingest(app.state.store)
    return app.state.news.digest(app.state.store, limit=limit)


@app.post("/api/refresh")
async def refresh(tf: str = Query("5m")) -> dict[str, Any]:
    service: TerminalService = app.state.service
    news_result = await app.state.news.ingest(app.state.store)
    app.state.service.cross._cache = None
    service._bundle_cache.pop(tf, None)
    analysis = await service.get(tf, force=True)
    resolved = await service.resolve()
    return {
        "ok": True,
        "news": news_result,
        "resolved": resolved,
        "generated_at": analysis["generated_at"],
        "price": analysis["price"],
    }


@app.get("/api/journal")
async def journal(limit: int = 24) -> dict[str, Any]:
    store: Store = app.state.store
    stats = store.stats()
    return {
        "pending": store.open_analyses(limit=limit),
        "resolved": store.recent_resolved(limit=limit),
        "pending_total": stats.get("pending", 0),
        "resolved_total": stats.get("resolved", 0),
    }


@app.get("/api/health")
async def health() -> dict[str, Any]:
    store: Store = app.state.store
    live: DeltaLiveFeed = app.state.live
    return {
        "ok": True,
        "source": "Delta Exchange India",
        "live": {
            "connected": live.connected,
            "stale": live.last_message_at is None or int(time.time()) - int(live.last_message_at) > 30,
            "price": live.price,
            "last_message_at": live.last_message_at,
            "trades_buffered": len(live.trades),
            "book_levels": {"bids": len(live.book["bids"]), "asks": len(live.book["asks"])},
        },
        "learning": store.stats(),
        "news_last_update": store.get_meta("last_news_update"),
        "server_time": int(time.time()),
    }


@app.get("/api/ready")
async def readiness() -> dict[str, Any]:
    store: Store = app.state.store
    live: DeltaLiveFeed = app.state.live
    stale = live.last_message_at is None or int(time.time()) - int(live.last_message_at) > 30
    if stale:
        raise HTTPException(status_code=503, detail="Live market feed is stale")
    stats = store.stats()
    return {
        "ok": True,
        "live_connected": live.connected,
        "learning": {
            "resolved": stats["resolved"],
            "pending": stats["pending"],
        },
    }


@app.websocket("/ws")
async def live_socket(websocket: WebSocket) -> None:
    live: DeltaLiveFeed = app.state.live
    await websocket.accept()
    queue = live.subscribe()
    try:
        await websocket.send_json(live.snapshot())
        while True:
            message = await queue.get()
            await websocket.send_json(message)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("Live socket closed: %s", exc)
    finally:
        live.unsubscribe(queue)
