from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

import numpy as np
import pandas as pd

from .store import Store

log = logging.getLogger(__name__)

TIMEFRAME_SECONDS = {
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


class LearningEngine:
    """Outcome-driven adaptive weighting with regime-specific memory."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def weights_for(self, regime: str) -> dict[str, float]:
        rows = self.store.get_factor_rows(regime)
        global_rows = {
            r["factor"]: r
            for r in self.store.factor_stats()
            if r["regime"] == "global"
        }
        weights: dict[str, float] = {}
        for factor, row in rows.items():
            weight = float(row.get("weight", 1.0))
            trials = int(row.get("trials", 0))
            if trials < 8:
                global_row = global_rows.get(factor)
                if global_row:
                    weight = float(global_row["weight"])
            weights[factor] = round(max(0.35, min(1.65, weight)), 3)
        return weights

    def resolve_open(self, frames: dict[str, pd.DataFrame]) -> int:
        resolved = 0
        for timeframe, frame in frames.items():
            if frame is None or frame.empty or timeframe not in TIMEFRAME_SECONDS:
                continue
            open_rows = self.store.open_analyses(timeframe, limit=60)
            if not open_rows:
                continue
            times = frame["time"].to_numpy(dtype=np.int64)
            for row in open_rows:
                start = int(np.searchsorted(times, int(row["created_at"]), side="right"))
                horizon = max(3, int(row.get("horizon_bars") or 12))
                if start >= len(frame) or start + horizon > len(frame):
                    continue
                scenarios = _loads(row.get("scenario_json"), [])
                if not scenarios:
                    continue
                scenario = scenarios[0]
                direction = scenario.get("direction", "neutral")
                if direction not in {"long", "short"}:
                    continue
                entry = float(scenario.get("entry") or row["price"])
                target = _first_target(scenario, entry, direction)
                invalidation = float(scenario.get("invalidation") or 0)
                if target is None or invalidation <= 0:
                    continue

                bars = frame.iloc[start : start + horizon]
                result = _evaluate_trade(bars, entry, target, invalidation, direction)
                outcome_direction = result["direction"]
                self.store.resolve_analysis(
                    int(row["id"]),
                    result["outcome"],
                    outcome_direction,
                    result["return_pct"],
                    result["target_hit"],
                    result["invalidation_hit"],
                )
                resolved += 1

                if result["outcome"] in {"win", "loss"}:
                    factors = _loads(row.get("factors_json"), [])
                    for factor in factors:
                        contribution = float(factor.get("contribution", 0) or 0)
                        if abs(contribution) < 0.08:
                            continue
                        correct = np.sign(contribution) == np.sign(outcome_direction)
                        self.store.update_factor(
                            factor.get("name", "unknown"),
                            row.get("regime") or "unknown",
                            bool(correct),
                            contribution,
                        )
                    if resolved % 6 == 0 or int(row["id"]) % 25 == 0:
                        self._write_reflection(row.get("regime") or "unknown")

        if resolved:
            self.store.set_meta("last_resolved_at", int(time.time()))
            self.store.set_meta("last_resolved_count", resolved)
        return resolved

    def _write_reflection(self, regime: str) -> None:
        rows = [
            r
            for r in self.store.factor_stats()
            if r["regime"] == regime and int(r["trials"] or 0) >= 5
        ]
        if not rows:
            return
        rows.sort(key=lambda r: (r.get("accuracy") or 0), reverse=True)
        best = rows[0]
        worst = rows[-1]
        self.store.add_lesson(
            title=f"Regime memory updated: {regime}",
            detail=(
                f"Strongest learned factor in this regime is {best['factor']} "
                f"({best['accuracy']}% over {best['trials']} trials, weight {best['weight']:.2f}). "
                f"Weakest is {worst['factor']} ({worst['accuracy']}% over {worst['trials']} trials, "
                f"weight {worst['weight']:.2f}). Future confluence scores are re-weighted accordingly."
            ),
            regime=regime,
            factor=best["factor"],
            accuracy=best.get("accuracy"),
            sample_size=best.get("trials"),
        )

    def summary(self) -> dict[str, Any]:
        stats = self.store.stats()
        factors = self.store.factor_stats()
        global_factors = [f for f in factors if f["regime"] == "global"]
        global_factors.sort(key=lambda r: (r.get("accuracy") or 0), reverse=True)
        lessons = self.store.lessons(10)
        calibration_rows = self.store.recent_resolved(120)
        recent = calibration_rows[:12]
        calibration = _calibration(calibration_rows)
        return {
            **stats,
            "factors": global_factors,
            "factors_by_regime": factors,
            "lessons": lessons,
            "calibration": calibration,
            "recent": [
                {
                    "id": row["id"],
                    "time": row["created_at"],
                    "timeframe": row["timeframe"],
                    "bias": row["bias"],
                    "regime": row["regime"],
                    "outcome": row["outcome"],
                    "return_pct": row["outcome_return_pct"],
                    "p_up": row["p_up"],
                    "target_hit": bool(row["target_hit"]),
                    "invalidation_hit": bool(row["invalidation_hit"]),
                }
                for row in recent
            ],
            "status": "learning" if stats["resolved"] else "warming-up",
            "last_cycle_at": self.store.get_meta("last_learning_cycle_at"),
            "last_resolved_at": self.store.get_meta("last_resolved_at"),
            "description": (
                "Factor weights are updated only from measured forward outcomes. "
                "The engine never trains on its own narrative."
            ),
        }


def parse_factors(analysis: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": factor["name"],
            "score": factor["score"],
            "contribution": factor["contribution"],
            "weight": factor.get("weight", 1),
            "note": factor.get("note", ""),
        }
        for factor in analysis.get("factors", [])
    ]


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _first_target(scenario: dict[str, Any], entry: float, direction: str) -> float | None:
    targets = scenario.get("targets") or []
    if not targets:
        return None
    values = [float(t.get("price")) for t in targets if t.get("price") is not None]
    if not values:
        return None
    if direction == "long":
        values = [v for v in values if v > entry]
        return min(values) if values else None
    values = [v for v in values if v < entry]
    return max(values) if values else None


def _evaluate_trade(
    bars: pd.DataFrame, entry: float, target: float, invalidation: float, direction: str
) -> dict[str, Any]:
    target_hit = False
    invalidation_hit = False
    ambiguous = False
    for row in bars.itertuples(index=False):
        high = float(row.high)
        low = float(row.low)
        if direction == "long":
            hit_target = high >= target
            hit_stop = low <= invalidation
        else:
            hit_target = low <= target
            hit_stop = high >= invalidation
        if hit_target and hit_stop:
            ambiguous = True
            break
        if hit_target:
            target_hit = True
            break
        if hit_stop:
            invalidation_hit = True
            break

    last_close = float(bars["close"].iloc[-1])
    raw_return = (last_close / entry - 1) * 100
    trade_return = raw_return if direction == "long" else -raw_return
    if ambiguous:
        outcome = "ambiguous"
        direction_value = 1 if trade_return > 0 else -1 if trade_return < 0 else 0
    elif target_hit:
        outcome = "win"
        direction_value = 1 if direction == "long" else -1
    elif invalidation_hit:
        outcome = "loss"
        direction_value = -1 if direction == "long" else 1
    else:
        direction_value = 1 if trade_return > 0.12 else -1 if trade_return < -0.12 else 0
        outcome = "win" if direction_value != 0 else "neutral"
    return {
        "outcome": outcome,
        "direction": direction_value,
        "return_pct": round(trade_return, 3),
        "target_hit": target_hit,
        "invalidation_hit": invalidation_hit,
    }


def _calibration(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    bins = [
        (0, 40),
        (40, 50),
        (50, 60),
        (60, 70),
        (70, 80),
        (80, 101),
    ]
    output = []
    for low, high in bins:
        bucket = [
            row
            for row in rows
            if row.get("p_up") is not None
            and low <= _aligned_up_probability(row) < high
            and row.get("outcome") in {"win", "loss"}
        ]
        if not bucket:
            continue
        actual_up = sum(1 for row in bucket if _aligned_actual_outcome(row))
        predicted = float(np.mean([_aligned_up_probability(row) for row in bucket]))
        output.append(
            {
                "bucket": f"{low}-{high - 1 if high <= 100 else 100}%",
                "samples": len(bucket),
                "predicted_up_pct": round(predicted, 1),
                "actual_up_pct": round(actual_up / len(bucket) * 100, 1),
            }
        )
    return output


def _aligned_up_probability(row: dict[str, Any]) -> float:
    """Align the conditional directional probability to the prediction side."""
    p_up = float(row.get("p_up") or 50)
    p_down = None
    fwd = _loads(row.get("forward_json"), {})
    if isinstance(fwd, dict) and fwd.get("p_up") is not None and fwd.get("p_down") is not None:
        p_up = float(fwd["p_up"])
        p_down = float(fwd["p_down"])
    bias = str(row.get("bias", "")).lower()
    if p_down is not None and (p_up + p_down) > 0:
        cond_up = p_up / (p_up + p_down) * 100.0
        return cond_up if bias != "bearish" else 100.0 - cond_up
    return p_up if bias == "bullish" else 100.0 - p_up if bias == "bearish" else p_up


def _aligned_actual_outcome(row: dict[str, Any]) -> bool:
    direction = int(row.get("outcome_direction") or 0)
    bias = str(row.get("bias", "")).lower()
    if bias == "bearish":
        return direction < 0
    return direction > 0


def make_weight_provider(engine: LearningEngine) -> Callable[[str], dict[str, float]]:
    return engine.weights_for
