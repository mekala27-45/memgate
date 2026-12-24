"""Scope growth report over memory record timestamps.

Every row in the snapshot counts toward its scope's fact limit.
Only writes in the closed interval ending at the report time
contribute to the daily rate.

Projection is linear on the recent window. A burst import reads as
growth until the window passes it, which the window length in the
report makes visible.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ._report_scope import scope_key
from ._report_time import epoch, report_window, shift_days


@dataclass(frozen=True)
class ScopeGrowth:
    """Write growth shape for one scope."""

    scope: str
    records: int
    recent_writes: int
    daily_growth: float
    days_to_quota: float | None

    def to_dict(self) -> dict:
        return {
            "scope": self.scope,
            "records": self.records,
            "recent_writes": self.recent_writes,
            "daily_growth": self.daily_growth,
            "days_to_quota": self.days_to_quota,
        }


@dataclass(frozen=True)
class ScopeGrowthReport:
    """Growth shape across scopes."""

    records: int
    undated: int
    scopes: tuple[ScopeGrowth, ...] = field(default_factory=tuple)
    window_days: float = 7.0

    @property
    def fastest_scope(self) -> str | None:
        if not self.scopes or not self.scopes[0].recent_writes:
            return None
        return self.scopes[0].scope

    def to_dict(self) -> dict:
        return {
            "records": self.records,
            "undated": self.undated,
            "window_days": self.window_days,
            "fastest_scope": self.fastest_scope,
            "scopes": [scope.to_dict() for scope in self.scopes],
        }

    def to_markdown(self) -> str:
        return (
            "## Scope growth\n\n"
            f"Records: {self.records}. Undated: {self.undated}. "
            f"Fastest growing scope: {self.fastest_scope}.\n"
        )


def scope_growth_report(
    records: Iterable[Mapping[str, Any]],
    *,
    now: float | None = None,
    window_days: float = 7.0,
    quotas: Mapping[str | None, int] | None = None,
) -> ScopeGrowthReport:
    """Fold record write times by scope into growth measures."""
    moment, window_days = report_window(now, window_days)
    start = shift_days(moment, -window_days)
    totals: dict[str, int] = {}
    recent: dict[str, int] = {}
    total = 0
    undated = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        total += 1
        label = scope_key(record.get("scope"))
        totals[label] = totals.get(label, 0) + 1
        stamp = epoch(record.get("created_at", record.get("stored_at")))
        if stamp is None:
            undated += 1
            continue
        if start <= stamp <= moment:
            recent[label] = recent.get(label, 0) + 1
    quota_map = {scope_key(s): q for s, q in (quotas or {}).items()}
    scopes = []
    for label, count in totals.items():
        writes = recent.get(label, 0)
        growth = writes / window_days
        if not math.isfinite(growth):
            raise ValueError("window_days is too small for a finite daily growth rate")
        quota = quota_map.get(label)
        days = None
        if quota is not None:
            if count >= quota:
                days = 0.0
            elif growth > 0:
                try:
                    days = (quota - count) / growth
                except OverflowError:
                    raise ValueError("days to quota exceeds the reporting range") from None
                if not math.isfinite(days):
                    raise ValueError("days to quota exceeds the reporting range")
        scopes.append(ScopeGrowth(label, count, writes, growth, days))
    scopes.sort(key=lambda item: (-item.daily_growth, item.scope))
    return ScopeGrowthReport(total, undated, tuple(scopes), float(window_days))
