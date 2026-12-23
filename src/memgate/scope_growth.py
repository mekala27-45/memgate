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
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ._report_scope import scope_key

SECONDS_PER_DAY = 86_400.0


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


def scope_growth_report(
    records: Iterable[Mapping[str, Any]],
    *,
    now: float | None = None,
    window_days: float = 7.0,
    quotas: Mapping[str | None, int] | None = None,
) -> ScopeGrowthReport:
    """Fold record write times by scope into growth measures."""
    if not math.isfinite(window_days) or window_days <= 0:
        raise ValueError("window_days must be positive and finite")
    moment = time.time() if now is None else float(now)
    if not math.isfinite(moment):
        raise ValueError("now must be finite")
    cutoff = moment - window_days * SECONDS_PER_DAY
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
        stamp = _epoch(record.get("created_at", record.get("stored_at")))
        if stamp is None:
            undated += 1
            continue
        if cutoff <= stamp <= moment:
            recent[label] = recent.get(label, 0) + 1
    quota_map = {scope_key(s): q for s, q in (quotas or {}).items()}
    scopes = []
    for label, count in totals.items():
        writes = recent.get(label, 0)
        growth = writes / window_days
        quota = quota_map.get(label)
        days = None
        if quota is not None:
            if count >= quota:
                days = 0.0
            elif growth > 0:
                days = (quota - count) / growth
        scopes.append(ScopeGrowth(label, count, writes, growth, days))
    scopes.sort(key=lambda item: (-item.daily_growth, item.scope))
    return ScopeGrowthReport(total, undated, tuple(scopes), float(window_days))
