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
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from heapq import nsmallest
from itertools import accumulate

from ._report_scope import scope_key
from ._report_time import SECONDS_PER_DAY as SECONDS_PER_DAY
from ._report_time import elapsed_days, shift_days
from ._retention import removal_deadlines

DEFAULT_HORIZONS_DAYS = (1.0, 7.0, 30.0)


def _horizon_label(days: float) -> str:
    """Keep short day labels only when they preserve the exact horizon."""
    label = f"{days:g}"
    return label if float(label) == days else str(days)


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
            unit = "day" if horizon == 1 else "days"
            label = _horizon_label(horizon)
            lines.append(f"- Expiring within {label} {unit}: {self.within_horizon[horizon]}")
        if self.soonest:
            lines += ["", "Soonest expiries (ids only):", ""]
            for entry in self.soonest:
                scope = scope_key(entry.scope, missing="unattributed")
                lines.append(
                    f"- {entry.record_id} ({scope}) in {entry.days_remaining:.2f} days"
                )
        return "\n".join(lines) + "\n"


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

    def child_rows(index: int) -> Iterable[int]:
        return children.get(ids[index], ()) if index in ids else ()

    return removal_deadlines(sources, child_rows), malformed


def _soonest(
    snapshot: list[Mapping],
    deadlines: dict[int, float],
    invalid: set[int],
    moment: float,
    limit: int,
) -> tuple[ExpiringRecord, ...]:
    if limit == 0:
        return ()

    def candidates() -> Iterable[tuple[float, str, int]]:
        for index, expiry in deadlines.items():
            if index in invalid or expiry <= moment:
                continue
            record_id = snapshot[index].get("id")
            label = (
                record_id if isinstance(record_id, str) and record_id.strip() else f"record-{index}"
            )
            # Equal deadlines and labels retain snapshot order, even for derived facts.
            yield expiry, label, index

    return tuple(
        ExpiringRecord(label, snapshot[index].get("scope"), expiry, elapsed_days(expiry, moment))
        for expiry, label, index in nsmallest(limit, candidates())
    )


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
    if type(soonest_limit) is not int or soonest_limit < 0:
        raise ValueError("soonest_limit must be a nonnegative integer")

    snapshot = list(records)
    deadlines, invalid = _effective_expiries(snapshot)
    expired = no_expiry = malformed = 0
    cutoffs = [shift_days(moment, days) for days in horizons]
    starts = [0] * len(horizons)
    by_scope: dict[str, dict[str, int]] = {}

    for index, record in enumerate(snapshot):
        scope = scope_key(record.get("scope"), missing="unattributed")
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
        # Count each deadline at its first inclusive horizon. The prefix
        # sum below carries it into every later horizon.
        first = bisect_left(cutoffs, expiry)
        if first < len(horizons):
            starts[first] += 1

    return ExpiryForecast(
        now=moment,
        horizons_days=horizons,
        total=len(snapshot),
        expired=expired,
        no_expiry=no_expiry,
        malformed=malformed,
        within_horizon=dict(zip(horizons, accumulate(starts), strict=True)),
        by_scope=dict(sorted(by_scope.items())),
        soonest=_soonest(snapshot, deadlines, invalid, moment, soonest_limit),
    )
