"""Recall mix report over memory recall outcomes.

Recall audit checks correctness. Mix checks shape: how often recall
hits, misses, or withholds, by scope, so a scope that mostly misses
stops being queried like a scope that mostly hits. Withheld recalls
stay separate from misses, because policy and absence need different
responses.

Outcomes are read as recorded. Fact values never enter the report.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

HITS = frozenset({"hit", "found", "recalled"})
MISSES = frozenset({"miss", "not_found", "empty"})
WITHHELD = frozenset({"withheld", "blocked", "withhold"})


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
            f"Withheld: {self.withheld}.\n"
        )


def recall_mix_report(
    outcomes: Iterable[Mapping[str, Any]],
) -> RecallMixReport:
    """Fold recall outcomes into hit, miss, and withheld measures."""
    hits = misses = withheld = total = 0
    by_scope: dict[str, dict[str, int]] = {}
    unknown: set[str] = set()
    for outcome in outcomes:
        if not isinstance(outcome, Mapping):
            raise ValueError("outcomes must be mappings")
        total += 1
        state = outcome.get("outcome", outcome.get("result"))
        label = state.strip().lower() if isinstance(state, str) else ""
        scope = outcome.get("scope")
        scope_label = (
            scope.strip() if isinstance(scope, str) and scope.strip() else "default"
        )
        bucket = by_scope.setdefault(
            scope_label, {"hits": 0, "misses": 0, "withheld": 0}
        )
        if label in HITS:
            hits += 1
            bucket["hits"] += 1
        elif label in MISSES:
            misses += 1
            bucket["misses"] += 1
        elif label in WITHHELD:
            withheld += 1
            bucket["withheld"] += 1
        elif label:
            unknown.add(label)
    return RecallMixReport(
        recalls=total,
        hits=hits,
        misses=misses,
        withheld=withheld,
        by_scope=dict(sorted(by_scope.items())),
        unknown_outcomes=tuple(sorted(unknown)),
    )
