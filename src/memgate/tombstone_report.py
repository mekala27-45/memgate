"""Tombstone report over forgotten memory records.

Forgetting leaves tombstones so deleted facts stay deleted when old
exports return. Tombstones also accumulate. This report folds
tombstone records by scope and age into counts, oldest tombstones,
and the share past a retention window where compaction review is
due.

Compaction itself stays a policy decision. This report sizes the
pile and dates it.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

SECONDS_PER_DAY = 86_400.0


@dataclass(frozen=True)
class TombstoneReport:
    """Tombstone accumulation shape by scope and age."""

    tombstones: int
    undated: int
    by_scope: dict[str, int] = field(default_factory=dict)
    past_window: int = 0
    oldest_age_days: float | None = None
    window_days: float = 180.0

    @property
    def past_window_share(self) -> float | None:
        dated = self.tombstones - self.undated
        if not dated:
            return None
        return self.past_window / dated

    def to_dict(self) -> dict:
        return {
            "tombstones": self.tombstones,
            "undated": self.undated,
            "by_scope": self.by_scope,
            "past_window": self.past_window,
            "past_window_share": self.past_window_share,
            "oldest_age_days": self.oldest_age_days,
            "window_days": self.window_days,
        }

    def to_markdown(self) -> str:
        return (
            "## Tombstones\n\n"
            f"Tombstones: {self.tombstones}. Undated: {self.undated}. "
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


def tombstone_report(
    tombstones: Iterable[Mapping[str, Any]],
    *,
    now: float | None = None,
    window_days: float = 180.0,
) -> TombstoneReport:
    """Fold tombstone records into accumulation measures."""
    if window_days <= 0:
        raise ValueError("window_days must be positive")
    moment = time.time() if now is None else float(now)
    by_scope: dict[str, int] = {}
    total = 0
    undated = 0
    past = 0
    oldest: float | None = None
    for record in tombstones:
        if not isinstance(record, Mapping):
            raise ValueError("tombstones must be mappings")
        total += 1
        scope = record.get("scope")
        label = scope.strip() if isinstance(scope, str) and scope.strip() else "default"
        by_scope[label] = by_scope.get(label, 0) + 1
        stamp = _epoch(record.get("deleted_at", record.get("created_at")))
        if stamp is None:
            undated += 1
            continue
        age_days = max((moment - stamp) / SECONDS_PER_DAY, 0.0)
        oldest = age_days if oldest is None else max(oldest, age_days)
        if age_days > window_days:
            past += 1
    return TombstoneReport(
        tombstones=total,
        undated=undated,
        by_scope=dict(sorted(by_scope.items())),
        past_window=past,
        oldest_age_days=oldest,
        window_days=float(window_days),
    )
