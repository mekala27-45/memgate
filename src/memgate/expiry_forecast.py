"""Value free expiry forecast over memory records.

Retention expiry is quiet by design. A fact that carried a project for
months can vanish on schedule with no warning to the person relying on
it. This forecast reads the same plain record dicts the recall audit
reads and answers what expires when: already expired, expiring inside
each horizon, and carrying no expiry at all. Counts split by scope so
a team can see whose memory is about to thin out.

The report never carries fact values, subjects, or predicates. Soonest
entries carry record id, scope, and expiry time only, the same value
free rule the manifest and the recall audit follow. Malformed expiry
values are counted apart instead of guessed at, because a guessed date
could hide a record that is already gone.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

SECONDS_PER_DAY = 86_400.0
DEFAULT_HORIZONS_DAYS = (1.0, 7.0, 30.0)


@dataclass(frozen=True)
class ExpiringRecord:
    """One soon to expire record, named without its value."""

    record_id: str
    scope: str | None
    expires_at: float
    days_remaining: float

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id,
            "scope": self.scope,
            "expires_at": self.expires_at,
            "days_remaining": round(self.days_remaining, 6),
        }


@dataclass(frozen=True)
class ExpiryForecast:
    """Expiry buckets over one record snapshot."""

    now: float
    horizons_days: tuple[float, ...]
    total: int
    expired: int
    no_expiry: int
    malformed: int
    within_horizon: dict[float, int]
    by_scope: dict[str, dict[str, int]] = field(default_factory=dict)
    soonest: tuple[ExpiringRecord, ...] = ()

    def to_dict(self) -> dict:
        return {
            "now": self.now,
            "horizons_days": list(self.horizons_days),
            "total": self.total,
            "expired": self.expired,
            "no_expiry": self.no_expiry,
            "malformed": self.malformed,
            "within_horizon": {str(k): v for k, v in self.within_horizon.items()},
            "by_scope": self.by_scope,
            "soonest": [entry.to_dict() for entry in self.soonest],
        }

    def to_markdown(self) -> str:
        lines = [
            "## Expiry forecast",
            "",
            f"Records checked: {self.total}. Already expired: {self.expired}. "
            f"No expiry: {self.no_expiry}. Malformed expiry: {self.malformed}.",
            "",
        ]
        for horizon in self.horizons_days:
            lines.append(
                f"- Expiring within {horizon:g} days: {self.within_horizon[horizon]}"
            )
        if self.soonest:
            lines += ["", "Soonest expiries (ids only):", ""]
            for entry in self.soonest:
                scope = entry.scope if entry.scope is not None else "unattributed"
                lines.append(
                    f"- {entry.record_id} ({scope}) in {entry.days_remaining:.2f} days"
                )
        return "\n".join(lines) + "\n"


def _scope_label(record: Mapping) -> str:
    scope = record.get("scope")
    if isinstance(scope, str) and scope.strip():
        return scope.strip()
    return "unattributed"


def _effective_expiries(snapshot: list[Mapping]) -> tuple[dict[int, float], set[int]]:
    """A fact disappears when it or any ancestor reaches its deadline."""
    sources: list[tuple[float, int]] = []
    malformed: set[int] = set()
    children: dict[str, list[int]] = {}
    ids: dict[int, str] = {}
    seen: set[str] = set()
    duplicates: set[str] = set()
    for index, record in enumerate(snapshot):
        if not isinstance(record, Mapping):
            raise ValueError("forecast records must be mappings")
        record_id = record.get("id")
        if isinstance(record_id, str) and record_id.strip():
            if record_id in seen:
                duplicates.add(record_id)
            seen.add(record_id)
            ids[index] = record_id
        parents = record.get("derived_from", ())
        if not isinstance(parents, list | tuple):
            raise ValueError("derived_from must be a list or tuple of record IDs")
        for parent in parents:
            if not isinstance(parent, str) or not parent.strip():
                raise ValueError("derived_from must contain nonempty record IDs")
            children.setdefault(parent, []).append(index)

        value = record.get("expires_at")
        if value is None:
            continue
        if not isinstance(value, int | float) or isinstance(value, bool):
            malformed.add(index)
            continue
        try:
            deadline = float(value)
        except OverflowError:
            malformed.add(index)
            continue
        if math.isfinite(deadline):
            sources.append((deadline, index))
        else:
            malformed.add(index)

    if not duplicates.isdisjoint(children):
        raise ValueError("a referenced parent ID occurs more than once")

    # Earliest first means every reachable record is settled once. This also
    # handles diamonds, cycles and snapshots in reverse chronological order.
    deadlines: dict[int, float] = {}
    for deadline, root in sorted(sources):
        stack = [root]
        while stack:
            current = stack.pop()
            if current in deadlines:
                continue
            deadlines[current] = deadline
            if current in ids:
                stack.extend(children.get(ids[current], ()))
    return deadlines, malformed


def forecast_expiry(
    records: Iterable[Mapping],
    *,
    now: float | None = None,
    horizons_days: Iterable[float] = DEFAULT_HORIZONS_DAYS,
    soonest_limit: int = 10,
) -> ExpiryForecast:
    """Forecast removals, including derived facts, without reading their values."""
    moment = time.time() if now is None else float(now)
    if not math.isfinite(moment):
        raise ValueError("now must be finite")
    horizons = tuple(sorted({float(h) for h in horizons_days}))
    if any(not math.isfinite(h) or h <= 0 for h in horizons):
        raise ValueError("horizons must be positive finite days")
    if soonest_limit < 0:
        raise ValueError("soonest_limit must not be negative")

    snapshot = list(records)
    deadlines, invalid = _effective_expiries(snapshot)
    expired = no_expiry = malformed = 0
    within = {horizon: 0 for horizon in horizons}
    by_scope: dict[str, dict[str, int]] = {}
    upcoming: list[ExpiringRecord] = []

    for index, record in enumerate(snapshot):
        scope = _scope_label(record)
        bucket = by_scope.setdefault(
            scope, {"total": 0, "expired": 0, "no_expiry": 0, "malformed": 0, "upcoming": 0}
        )
        bucket["total"] += 1
        if index in invalid:
            malformed += 1
            bucket["malformed"] += 1
            continue
        expiry = deadlines.get(index)
        if expiry is None:
            no_expiry += 1
            bucket["no_expiry"] += 1
            continue
        if expiry <= moment:
            expired += 1
            bucket["expired"] += 1
            continue
        bucket["upcoming"] += 1
        days = (expiry - moment) / SECONDS_PER_DAY
        for horizon in horizons:
            if days <= horizon:
                within[horizon] += 1
        record_id = record.get("id")
        label = record_id if isinstance(record_id, str) and record_id.strip() else f"record-{index}"
        upcoming.append(
            ExpiringRecord(label, None if scope == "unattributed" else scope, expiry, days)
        )

    upcoming.sort(key=lambda entry: (entry.expires_at, entry.record_id))
    return ExpiryForecast(
        now=moment,
        horizons_days=horizons,
        total=len(snapshot),
        expired=expired,
        no_expiry=no_expiry,
        malformed=malformed,
        within_horizon=within,
        by_scope=dict(sorted(by_scope.items())),
        soonest=tuple(upcoming[:soonest_limit]),
    )
