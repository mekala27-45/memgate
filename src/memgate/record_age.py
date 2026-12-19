"""Record age report over memory records.

Memory that never expires becomes a museum. Record age shows the
shape: median age, the share past a retention window, and age by
scope, so retention policy is argued from the store as it is.
Records without a timestamp count as undated, never as new.

Age alone never deletes here. Expiry forecasting owns the deletion
decision. This report owns the evidence for it.
"""

from __future__ import annotations

import math
import statistics
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SECONDS_PER_DAY = 86_400.0


@dataclass(frozen=True)
class RecordAgeReport:
    """Record age shape against a retention window."""

    records: int
    undated: int
    past_window: int
    median_age_days: float | None
    by_scope: dict[str, dict[str, Any]] = field(default_factory=dict)
    window_days: float = 365.0

    @property
    def past_window_share(self) -> float | None:
        dated = self.records - self.undated
        if not dated:
            return None
        return self.past_window / dated

    def to_dict(self) -> dict:
        return {
            "records": self.records,
            "undated": self.undated,
            "past_window": self.past_window,
            "past_window_share": self.past_window_share,
            "median_age_days": self.median_age_days,
            "by_scope": self.by_scope,
            "window_days": self.window_days,
        }

    def to_markdown(self) -> str:
        return (
            "## Record age\n\n"
            f"Records: {self.records}. Undated: {self.undated}. "
            f"Past {self.window_days:g} days: {self.past_window}.\n"
        )


def _epoch(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()
    return None


def record_age_report(
    records: Iterable[Mapping[str, Any]],
    *,
    now: float | None = None,
    window_days: float = 365.0,
) -> RecordAgeReport:
    """Fold record timestamps into age and retention measures."""
    if window_days <= 0:
        raise ValueError("window_days must be positive")
    moment = time.time() if now is None else float(now)
    ages: list[float] = []
    scope_ages: dict[str, list[float]] = {}
    scope_counts: dict[str, int] = {}
    total = 0
    undated = 0
    past = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        total += 1
        scope = record.get("scope")
        label = scope.strip() if isinstance(scope, str) and scope.strip() else "default"
        scope_counts[label] = scope_counts.get(label, 0) + 1
        stamp = _epoch(record.get("created_at", record.get("stored_at")))
        if stamp is None:
            undated += 1
            continue
        age_days = max((moment - stamp) / SECONDS_PER_DAY, 0.0)
        ages.append(age_days)
        scope_ages.setdefault(label, []).append(age_days)
        if age_days > window_days:
            past += 1
    by_scope = {
        label: {
            "records": scope_counts[label],
            "median_age_days": (
                statistics.median(scope_ages[label]) if scope_ages.get(label) else None
            ),
            "past_window": sum(
                1 for age in scope_ages.get(label, []) if age > window_days
            ),
        }
        for label in sorted(scope_counts)
    }
    return RecordAgeReport(
        records=total,
        undated=undated,
        past_window=past,
        median_age_days=statistics.median(ages) if ages else None,
        by_scope=by_scope,
        window_days=float(window_days),
    )
