"""Count recall decisions without retaining the results returned to callers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ._report_scope import scope_key

HITS = frozenset({"hit", "found", "recalled"})
MISSES = frozenset({"miss", "not_found", "empty"})
WITHHELD = frozenset({"withheld", "blocked", "withhold"})


def _classify(state: Any) -> tuple[str, str | None]:
    # The result field may contain the recalled fact itself. An unknown
    # value must never become a diagnostic label or a dictionary key.
    if state is None:
        return "unknown", "missing"
    if not isinstance(state, str):
        return "unknown", "invalid_type"
    label = state.strip().lower()
    if not label:
        return "unknown", "missing"
    if label in HITS:
        return "hits", None
    if label in MISSES:
        return "misses", None
    if label in WITHHELD:
        return "withheld", None
    return "unknown", "unrecognized"


def _counts() -> dict[str, int]:
    return {"hits": 0, "misses": 0, "withheld": 0, "unknown": 0}


@dataclass(frozen=True)
class RecallMixReport:
    """Recall outcome shape by scope."""

    recalls: int
    hits: int
    misses: int
    withheld: int
    by_scope: dict[str, dict[str, int]] = field(default_factory=dict)
    unknown_outcomes: tuple[str, ...] = ()

    @property
    def unknown(self) -> int:
        return self.recalls - self.hits - self.misses - self.withheld

    @property
    def hit_rate(self) -> float | None:
        decided = self.hits + self.misses
        if not decided:
            return None
        return self.hits / decided

    def to_dict(self) -> dict:
        return {
            "recalls": self.recalls,
            "hits": self.hits,
            "misses": self.misses,
            "withheld": self.withheld,
            "unknown": self.unknown,
            "hit_rate": self.hit_rate,
            "by_scope": self.by_scope,
            "unknown_outcomes": list(self.unknown_outcomes),
        }

    def to_markdown(self) -> str:
        rate = self.hit_rate
        rate_text = "n/a" if rate is None else f"{rate:.1%}"
        return (
            "## Recall mix\n\n"
            f"Recalls: {self.recalls}. Hit rate: {rate_text}. "
            f"Hits: {self.hits}. Misses: {self.misses}. "
            f"Withheld: {self.withheld}. Unknown: {self.unknown}.\n"
        )


def recall_mix_report(
    outcomes: Iterable[Mapping[str, Any]],
    *,
    include_scopes: bool = True,
) -> RecallMixReport:
    """Count each event once. Disable scopes for a report without caller labels."""
    totals = _counts()
    by_scope: dict[str, dict[str, int]] = {}
    reasons: set[str] = set()
    for outcome in outcomes:
        if not isinstance(outcome, Mapping):
            raise ValueError("outcomes must be mappings")
        state = outcome["outcome"] if "outcome" in outcome else outcome.get("result")
        key, reason = _classify(state)
        totals[key] += 1
        if reason:
            reasons.add(reason)
        scope = scope_key(outcome.get("scope"))
        if include_scopes:
            if scope not in by_scope:
                by_scope[scope] = _counts()
            by_scope[scope][key] += 1
    return RecallMixReport(
        recalls=sum(totals.values()),
        hits=totals["hits"],
        misses=totals["misses"],
        withheld=totals["withheld"],
        by_scope=dict(sorted(by_scope.items())),
        unknown_outcomes=tuple(sorted(reasons)),
    )
