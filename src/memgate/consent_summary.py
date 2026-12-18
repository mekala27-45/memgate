"""Consent decision summary over receipt chains.

Receipts prove each policy decision happened. A summary shows the
shape of those decisions over time: how often memory was asked to
remember, forget, withhold, expire, or export, which outcomes
dominate, and whether withhold decisions are rising, which usually
means a caller is pushing against policy. Counts and labels only.
Fact values never enter a receipt and never enter this report.

Unknown decisions are counted apart instead of folded into a known
bucket, because a receipt this build cannot name is a version skew
finding.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .store import CONSENT_DECISIONS


@dataclass(frozen=True)
class ConsentSummary:
    """Decision and outcome shape over a receipt chain."""

    receipts: int
    by_decision: dict[str, int] = field(default_factory=dict)
    by_outcome: dict[str, int] = field(default_factory=dict)
    facts_touched: int = 0
    unknown_decisions: tuple[str, ...] = ()

    @property
    def withhold_share(self) -> float | None:
        if not self.receipts:
            return None
        return self.by_decision.get("withhold", 0) / self.receipts

    def to_dict(self) -> dict:
        return {
            "receipts": self.receipts,
            "by_decision": self.by_decision,
            "by_outcome": self.by_outcome,
            "facts_touched": self.facts_touched,
            "withhold_share": self.withhold_share,
            "unknown_decisions": list(self.unknown_decisions),
        }

    def to_markdown(self) -> str:
        share = self.withhold_share
        share_text = "n/a" if share is None else f"{share:.1%}"
        return (
            "## Consent decision summary\n\n"
            f"Receipts: {self.receipts}. Facts touched: {self.facts_touched}. "
            f"Withhold share: {share_text}. "
            f"Unknown decisions: {len(self.unknown_decisions)}.\n"
        )


def consent_summary(receipts: Iterable[Mapping[str, Any]]) -> ConsentSummary:
    """Fold consent receipts into decision and outcome counts."""
    by_decision: dict[str, int] = {}
    by_outcome: dict[str, int] = {}
    unknown: set[str] = set()
    total = 0
    facts = 0
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            raise ValueError("receipts must be mappings")
        total += 1
        decision = receipt.get("decision")
        if isinstance(decision, str) and decision in CONSENT_DECISIONS:
            by_decision[decision] = by_decision.get(decision, 0) + 1
        elif isinstance(decision, str):
            unknown.add(decision)
        outcome = receipt.get("outcome")
        if isinstance(outcome, str) and outcome:
            key = f"{decision}:{outcome}" if isinstance(decision, str) else outcome
            by_outcome[key] = by_outcome.get(key, 0) + 1
        count = receipt.get("count")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            facts += count
    return ConsentSummary(
        receipts=total,
        by_decision=dict(sorted(by_decision.items())),
        by_outcome=dict(sorted(by_outcome.items())),
        facts_touched=facts,
        unknown_decisions=tuple(sorted(unknown)),
    )
