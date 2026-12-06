from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from .store import Store

log = logging.getLogger(__name__)

FEEDS = [
    {"name": "Cointelegraph", "url": "https://cointelegraph.com/rss", "tier": 2},
    {"name": "The Block", "url": "https://www.theblock.co/rss.xml", "tier": 3},
    {"name": "NewsBTC", "url": "https://www.newsbtc.com/feed/", "tier": 1},
    {"name": "CryptoSlate", "url": "https://cryptoslate.com/feed/", "tier": 2},
    {"name": "Federal Reserve", "url": "https://www.federalreserve.gov/feeds/press_all.xml", "tier": 4},
]

BULLISH = {
    "rate cut": 8,
    "dovish": 6,
    "etf inflow": 8,
    "etf approval": 8,
    "approval": 4,
    "adoption": 4,
    "institutional": 3,
    "buyback": 4,
    "accumulation": 4,
    "record high": 5,
    "partnership": 2,
    "upgrade": 2,
    "halving": 4,
    "reserve": 3,
    "soft landing": 5,
    "liquidity injection": 7,
    "treasury buy": 4,
}
BEARISH = {
    "rate hike": 8,
    "hawkish": 6,
    "etf outflow": 8,
    "hack": 8,
    "exploit": 7,
    "breach": 6,
    "lawsuit": 4,
    "sec sues": 7,
    "ban": 7,
    "liquidation": 4,
    "selloff": 5,
    "outflow": 4,
    "bankruptcy": 7,
    "insolvency": 7,
    "tariff": 4,
    "war": 5,
    "default": 5,
    "hot cpi": 6,
    "inflation": 3,
    "delay": 3,
    "rejection": 4,
}
IMPORTANT = {
    "fomc": 10,
    "federal reserve": 8,
    "cpi": 8,
    "interest rate": 8,
    "etf": 6,
    "sec": 6,
    "blackrock": 6,
    "microstrategy": 4,
    "strategy": 3,
    "binance": 5,
    "coinbase": 4,
    "tether": 4,
    "liquidation": 5,
    "hack": 8,
    "tariff": 5,
    "treasury": 5,
    "bitcoin reserve": 6,
    "stablecoin": 3,
}
SYMBOLS = ["BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "LINK", "AVAX", "ADA", "SUI"]


def _clean(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"<script.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _parse_date(value: str | None) -> int:
    if not value:
        return int(time.time())
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except Exception:
        pass
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except Exception:
        return int(time.time())


def _classify(text: str) -> tuple[str, int]:
    lower = text.lower()
    score = 0
    for keyword, weight in BULLISH.items():
        if keyword in lower:
            score += weight
    for keyword, weight in BEARISH.items():
        if keyword in lower:
            score -= weight
    sentiment = "bullish" if score >= 2 else "bearish" if score <= -2 else "neutral"
    return sentiment, score


def _importance(text: str, tier: int, published: int) -> int:
    lower = text.lower()
    score = tier
    for keyword, weight in IMPORTANT.items():
        if keyword in lower:
            score += weight
    age_hours = max(0, (time.time() - published) / 3600)
    if age_hours < 2:
        score += 4
    elif age_hours < 8:
        score += 2
    elif age_hours > 72:
        score -= 4
    return int(max(0, min(40, score)))


def _elements(root: ElementTree.Element, names: list[str]) -> list[ElementTree.Element]:
    found = []
    for name in names:
        found.extend(root.findall(f".//{name}"))
        found.extend(root.findall(f".//{{*}}{name}"))
    unique: list[ElementTree.Element] = []
    seen: set[int] = set()
    for element in found:
        identity = id(element)
        if identity not in seen:
            seen.add(identity)
            unique.append(element)
    return unique


def parse_feed(content: str | bytes, source: str, tier: int) -> list[dict[str, Any]]:
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return []
    items = _elements(root, ["item"]) or _elements(root, ["entry"])
    output: list[dict[str, Any]] = []
    for item in items[:20]:
        title = _clean(_text(item, ["title"]))
        url = _text(item, ["link"]) or _text(item, ["guid"])
        if not title or not url:
            continue
        summary = _clean(_text(item, ["description", "summary", "content"]))
        published = _parse_date(_text(item, ["pubDate", "published", "updated"]))
        combined = f"{title} {summary}"
        sentiment, score = _classify(combined)
        symbols = [symbol for symbol in SYMBOLS if symbol.lower() in combined.lower()]
        output.append(
            {
                "ts": published,
                "source": source,
                "title": title[:320],
                "url": url[:900],
                "summary": summary[:900],
                "sentiment": sentiment,
                "sentiment_score": score,
                "importance": _importance(combined, tier, published),
                "symbols": symbols,
            }
        )
    return output


def _text(element: ElementTree.Element, names: list[str]) -> str:
    for name in names:
        child = element.find(name)
        if child is None:
            child = element.find(f"{{*}}{name}")
        if child is not None and child.text:
            return child.text.strip()
        link = element.find(f"{{*}}{name}")
        if link is not None:
            href = link.attrib.get("href")
            if href:
                return href
    return ""


class NewsService:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(18.0),
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/125 Safari/537.36",
                "Accept": "application/rss+xml,application/xml,text/xml,text/html,*/*",
            },
            follow_redirects=True,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def ingest(self, store: Store) -> dict[str, Any]:
        async def fetch(feed: dict[str, Any]) -> tuple[dict[str, Any], str | Exception]:
            try:
                response = await self._client.get(feed["url"])
                response.raise_for_status()
                return feed, response.content
            except Exception as exc:
                return feed, exc

        results = await asyncio.gather(*[fetch(feed) for feed in FEEDS])
        items: list[dict[str, Any]] = []
        errors: list[str] = []
        for feed, content in results:
            if isinstance(content, Exception):
                errors.append(f"{feed['name']}: {content}")
                continue
            items.extend(parse_feed(content, feed["name"], feed["tier"]))
        items.sort(key=lambda item: item["ts"], reverse=True)
        count = store.upsert_news(items)
        store.set_meta("last_news_update", int(time.time()))
        store.set_meta("last_news_errors", errors[:5])
        return {
            "stored": count,
            "fetched": len(items),
            "errors": errors[:5],
            "at": int(time.time()),
        }

    def digest(self, store: Store, limit: int = 24) -> dict[str, Any]:
        items = store.news(limit=limit)
        bullish = sum(1 for item in items if item["sentiment"] == "bullish")
        bearish = sum(1 for item in items if item["sentiment"] == "bearish")
        top = sorted(items, key=lambda item: (item["importance"], item["ts"]), reverse=True)[:6]
        return {
            "items": items,
            "bullish_count": bullish,
            "bearish_count": bearish,
            "net_sentiment": bullish - bearish,
            "tone": "constructive" if bullish > bearish + 2 else "defensive" if bearish > bullish + 2 else "mixed",
            "top_catalysts": top,
            "last_update": store.get_meta("last_news_update"),
            "errors": store.get_meta("last_news_errors", []),
            "sources": [feed["name"] for feed in FEEDS],
        }
