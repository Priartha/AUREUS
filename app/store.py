from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable


SCHEMA = """
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    price REAL NOT NULL,
    bias TEXT NOT NULL,
    score REAL NOT NULL,
    confidence REAL NOT NULL,
    regime TEXT NOT NULL,
    structure_trend TEXT,
    trap_risk INTEGER,
    trap_bias TEXT,
    p_up REAL,
    horizon_bars INTEGER,
    scenario_json TEXT,
    factors_json TEXT,
    features_json TEXT,
    forward_json TEXT,
    resolved INTEGER NOT NULL DEFAULT 0,
    resolved_at INTEGER,
    outcome TEXT,
    outcome_direction INTEGER,
    outcome_return_pct REAL,
    target_hit INTEGER,
    invalidation_hit INTEGER
);
CREATE INDEX IF NOT EXISTS idx_analyses_open
    ON analyses (resolved, timeframe, created_at);
CREATE INDEX IF NOT EXISTS idx_analyses_recent
    ON analyses (created_at DESC);

CREATE TABLE IF NOT EXISTS factor_stats (
    factor TEXT NOT NULL,
    regime TEXT NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    trials INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL DEFAULT 1.0,
    updated_at INTEGER,
    PRIMARY KEY (factor, regime)
);

CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at INTEGER NOT NULL,
    regime TEXT,
    factor TEXT,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    accuracy REAL,
    sample_size INTEGER
);
CREATE INDEX IF NOT EXISTS idx_lessons_recent ON lessons (created_at DESC);

CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    summary TEXT,
    sentiment TEXT,
    importance INTEGER DEFAULT 0,
    symbols TEXT,
    ingested_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_news_ts ON news (ts DESC);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS context_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path = "data/aureus.db") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _init(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=20)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    # ------------------------------------------------------------------ journal
    def record_analysis(self, analysis: dict[str, Any], min_interval: int = 420) -> int | None:
        now = int(analysis.get("generated_at") or time.time())
        timeframe = analysis["timeframe"]
        with self._conn() as conn:
            previous = conn.execute(
                "SELECT created_at, bias, regime FROM analyses "
                "WHERE symbol=? AND timeframe=? ORDER BY id DESC LIMIT 1",
                (analysis["symbol"], timeframe),
            ).fetchone()
            if previous:
                age = now - int(previous["created_at"])
                if age < min_interval and previous["bias"] == analysis["bias"] and previous["regime"] == analysis["regime"]:
                    return None
            cursor = conn.execute(
                """
                INSERT INTO analyses (
                    created_at, symbol, timeframe, price, bias, score, confidence, regime,
                    structure_trend, trap_risk, trap_bias, p_up, horizon_bars,
                    scenario_json, factors_json, features_json, forward_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    analysis["symbol"],
                    timeframe,
                    float(analysis["price"]),
                    analysis["bias"],
                    float(analysis["score"]),
                    float(analysis["confidence"]),
                    analysis["regime"],
                    analysis.get("structure", {}).get("trend"),
                    int(analysis.get("trap", {}).get("risk_score", 0)),
                    analysis.get("trap", {}).get("bias"),
                    float(analysis.get("forward", {}).get("p_up", 50)),
                    int(analysis.get("forward", {}).get("horizon_bars", 12)),
                    _json(analysis.get("scenarios")),
                    _json(analysis.get("factors")),
                    _json(analysis.get("features")),
                    _json(analysis.get("forward")),
                ),
            )
            return int(cursor.lastrowid)

    def open_analyses(self, timeframe: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        query = "SELECT * FROM analyses WHERE resolved=0"
        params: list[Any] = []
        if timeframe:
            query += " AND timeframe=?"
            params.append(timeframe)
        query += " ORDER BY created_at ASC LIMIT ?"
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def resolve_analysis(
        self,
        analysis_id: int,
        outcome: str,
        direction: int,
        return_pct: float,
        target_hit: bool,
        invalidation_hit: bool,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE analyses SET resolved=1, resolved_at=?, outcome=?, outcome_direction=?,
                    outcome_return_pct=?, target_hit=?, invalidation_hit=?
                WHERE id=?
                """,
                (
                    int(time.time()),
                    outcome,
                    direction,
                    float(return_pct),
                    int(target_hit),
                    int(invalidation_hit),
                    analysis_id,
                ),
            )

    def recent_resolved(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM analyses WHERE resolved=1 ORDER BY resolved_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------- weights
    def get_factor_rows(self, regime: str) -> dict[str, dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM factor_stats WHERE regime IN ('global', ?)", (regime,)
            ).fetchall()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            key = row["factor"]
            current = result.get(key)
            if current is None or row["regime"] == regime:
                result[key] = dict(row)
        return result

    def update_factor(
        self,
        factor: str,
        regime: str,
        correct: bool,
        contribution: float,
        learning_rate: float = 0.035,
    ) -> None:
        now = int(time.time())
        for scope in ("global", regime):
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT * FROM factor_stats WHERE factor=? AND regime=?",
                    (factor, scope),
                ).fetchone()
                if row:
                    weight = float(row["weight"])
                    hits = int(row["hits"]) + (1 if correct else 0)
                    trials = int(row["trials"]) + 1
                else:
                    weight, hits, trials = 1.0, 1 if correct else 0, 1
                delta = learning_rate * (1 if correct else -1) * max(0.25, min(1.0, abs(contribution)))
                weight = max(0.35, min(1.65, weight + delta))
                conn.execute(
                    """
                    INSERT INTO factor_stats (factor, regime, hits, trials, weight, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(factor, regime) DO UPDATE SET
                        hits=excluded.hits, trials=excluded.trials,
                        weight=excluded.weight, updated_at=excluded.updated_at
                    """,
                    (factor, scope, hits, trials, weight, now),
                )

    def factor_stats(self) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM factor_stats ORDER BY regime, factor"
            ).fetchall()
        return [
            {
                **dict(row),
                "accuracy": round(row["hits"] / row["trials"] * 100, 1) if row["trials"] else None,
            }
            for row in rows
        ]

    # ------------------------------------------------------------------- lessons
    def add_lesson(
        self,
        title: str,
        detail: str,
        regime: str | None = None,
        factor: str | None = None,
        accuracy: float | None = None,
        sample_size: int | None = None,
    ) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO lessons (created_at, regime, factor, title, detail, accuracy, sample_size) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (int(time.time()), regime, factor, title, detail, accuracy, sample_size),
            )

    def lessons(self, limit: int = 8) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM lessons ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------------------------------------------------------------------- news
    def upsert_news(self, items: Iterable[dict[str, Any]]) -> int:
        inserted = 0
        now = int(time.time())
        with self._conn() as conn:
            for item in items:
                try:
                    url = item["url"]
                    is_new = conn.execute("SELECT 1 FROM news WHERE url=?", (url,)).fetchone() is None
                    conn.execute(
                        """
                        INSERT INTO news (ts, source, title, url, summary, sentiment, importance, symbols, ingested_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(url) DO UPDATE SET
                            title=excluded.title, summary=excluded.summary,
                            sentiment=excluded.sentiment, importance=excluded.importance,
                            symbols=excluded.symbols
                        """,
                        (
                            int(item["ts"]),
                            item["source"],
                            item["title"],
                            url,
                            item.get("summary", ""),
                            item.get("sentiment", "neutral"),
                            int(item.get("importance", 0)),
                            ",".join(item.get("symbols", [])),
                            now,
                        ),
                    )
                    if is_new:
                        inserted += 1
                except sqlite3.Error:
                    continue
        return inserted

    def news(self, limit: int = 18, min_importance: int = 0) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM news WHERE importance >= ? ORDER BY ts DESC LIMIT ?",
                (min_importance, limit),
            ).fetchall()
        return [
            {**dict(row), "symbols": [s for s in (row["symbols"] or "").split(",") if s]}
            for row in rows
        ]

    # ---------------------------------------------------------------------- meta
    def set_meta(self, key: str, value: Any) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, default=str)),
            )

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return default

    def save_context(self, payload: dict[str, Any]) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO context_snapshots (ts, payload_json) VALUES (?, ?)",
                (int(time.time()), _json(payload)),
            )
            conn.execute(
                "DELETE FROM context_snapshots WHERE id NOT IN "
                "(SELECT id FROM context_snapshots ORDER BY id DESC LIMIT 500)"
            )

    def stats(self) -> dict[str, Any]:
        with self._conn() as conn:
            overall = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN resolved=1 THEN 1 ELSE 0 END) AS resolved,
                       SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) AS wins,
                       SUM(CASE WHEN outcome='loss' THEN 1 ELSE 0 END) AS losses,
                       SUM(CASE WHEN outcome='neutral' THEN 1 ELSE 0 END) AS neutral,
                       AVG(CASE WHEN resolved=1 THEN outcome_return_pct END) AS avg_return
                FROM analyses
                """
            ).fetchone()
            brier_rows = conn.execute(
                """
                SELECT bias, p_up, outcome_direction, forward_json
                FROM analyses
                WHERE resolved=1 AND outcome IN ('win', 'loss') AND p_up IS NOT NULL
                """
            ).fetchall()
            regime = conn.execute(
                """
                SELECT regime, COUNT(*) AS total,
                       SUM(CASE WHEN outcome='win' THEN 1 ELSE 0 END) AS wins,
                       SUM(CASE WHEN resolved=1 THEN 1 ELSE 0 END) AS resolved,
                       AVG(CASE WHEN resolved=1 THEN outcome_return_pct END) AS avg_return
                FROM analyses WHERE resolved=1 GROUP BY regime ORDER BY total DESC
                """
            ).fetchall()
            pending = conn.execute(
                "SELECT COUNT(*) AS n FROM analyses WHERE resolved=0"
            ).fetchone()
            last = conn.execute(
                "SELECT MAX(created_at) AS created, MAX(resolved_at) AS resolved FROM analyses"
            ).fetchone()
        data = dict(overall) if overall else {}
        resolved = int(data.get("resolved") or 0)
        wins = int(data.get("wins") or 0)
        losses = int(data.get("losses") or 0)
        decisive = wins + losses
        brier_values = []
        for row in brier_rows:
            p_up = float(row["p_up"])
            p_down = None
            raw_fwd = row["forward_json"]
            if raw_fwd:
                try:
                    fwd = json.loads(raw_fwd)
                    if fwd.get("p_up") is not None and fwd.get("p_down") is not None:
                        p_up = float(fwd["p_up"])
                        p_down = float(fwd["p_down"])
                except (TypeError, ValueError):
                    p_down = None
            bias = str(row["bias"]).lower()
            if p_down is not None and (p_up + p_down) > 0:
                cond_up = p_up / (p_up + p_down) * 100.0
                probability = cond_up if bias != "bearish" else 100.0 - cond_up
            else:
                probability = p_up if bias == "bullish" else (100.0 - p_up if bias == "bearish" else p_up)
            direction = int(row["outcome_direction"] or 0)
            actual = 1.0 if (direction > 0 if bias != "bearish" else direction < 0) else 0.0
            brier_values.append((actual - probability / 100.0) ** 2)
        brier = sum(brier_values) / len(brier_values) if brier_values else None
        return {
            "total": int(data.get("total") or 0),
            "resolved": resolved,
            "wins": wins,
            "losses": losses,
            "neutral": int(data.get("neutral") or 0),
            "pending": int(pending["n"] if pending else 0),
            "hit_rate": round(wins / decisive * 100, 1) if decisive else None,
            "avg_return_pct": round(float(data.get("avg_return") or 0), 3) if resolved else None,
            "brier_score": round(brier, 4) if brier is not None else None,
            "regimes": [
                {
                    "regime": row["regime"],
                    "total": row["total"],
                    "resolved": row["resolved"],
                    "wins": row["wins"],
                    "hit_rate": round(row["wins"] / row["resolved"] * 100, 1) if row["resolved"] else None,
                    "avg_return_pct": round(float(row["avg_return"] or 0), 3),
                }
                for row in regime
            ],
            "last_analysis_at": last["created"] if last else None,
            "last_resolved_at": last["resolved"] if last else None,
        }


def _json(value: Any) -> str:
    return json.dumps(value, default=str, separators=(",", ":"))
