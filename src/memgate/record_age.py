"""Record age report over memory records.

Memory that never expires becomes a museum. Record age shows the
shape: median age, the share past a retention window, and age by
scope, so retention policy is argued from the store as it is.
Records without a timestamp count as undated, never as new.

Age alone never deletes here. Expiry forecasting owns the deletion
decision. This report owns the evidence for it.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ._report_scope import scope_key
from ._report_time import elapsed_days, epoch, report_window, shift_days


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


def record_age_report(
    records: Iterable[Mapping[str, Any]],
    *,
    now: float | None = None,
    window_days: float = 365.0,
) -> RecordAgeReport:
    """Fold record timestamps into age and retention measures."""
    moment, window_days = report_window(now, window_days)
    start = shift_days(moment, -window_days)
    ages: list[float] = []
    scope_ages: dict[str, list[float]] = {}
    scope_counts: dict[str, int] = {}
    scope_past: dict[str, int] = {}
    total = 0
    undated = 0
    past = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        total += 1
        label = scope_key(record.get("scope"))
        scope_counts[label] = scope_counts.get(label, 0) + 1
        stamp = epoch(record.get("created_at", record.get("stored_at")))
        if stamp is None:
            undated += 1
            continue
        age_days = elapsed_days(moment, stamp)
        ages.append(age_days)
        scope_ages.setdefault(label, []).append(age_days)
        if stamp < start:
            past += 1
            scope_past[label] = scope_past.get(label, 0) + 1
    by_scope = {
        label: {
            "records": scope_counts[label],
            "median_age_days": (
                statistics.median(scope_ages[label]) if scope_ages.get(label) else None
            ),
            "past_window": scope_past.get(label, 0),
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
