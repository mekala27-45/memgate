"""Value free tag report over memory records.

Tags are how people slice memory by project, person, or topic. A tag
set that drifts into near duplicates and one off labels stops slicing
anything. This report counts tag usage, untagged share, tag pairs
that travel together, and singleton tags used exactly once, which are
usually typos or abandoned labels.

Tag names are labels the user chose, so they appear in the output.
Fact values, subjects, and predicates never do.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any


@dataclass(frozen=True)
class TagReport:
    """Tag usage shape over one record snapshot."""

    total: int
    untagged: int
    tag_counts: dict[str, int] = field(default_factory=dict)
    cooccurrence: dict[str, int] = field(default_factory=dict)

    @property
    def untagged_share(self) -> float | None:
        return self.untagged / self.total if self.total else None

    @property
    def singleton_tags(self) -> tuple[str, ...]:
        return tuple(sorted(tag for tag, count in self.tag_counts.items() if count == 1))

    def top_tags(self, limit: int = 10) -> tuple[tuple[str, int], ...]:
        ranked = sorted(self.tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return tuple(ranked[:limit])

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "untagged": self.untagged,
            "untagged_share": self.untagged_share,
            "tag_counts": self.tag_counts,
            "singleton_tags": list(self.singleton_tags),
            "cooccurrence": self.cooccurrence,
        }

    def to_markdown(self) -> str:
        share = self.untagged_share
        share_text = "n/a" if share is None else f"{share:.1%}"
        lines = [
            "## Tag report",
            "",
            f"Records: {self.total}. Untagged: {self.untagged} ({share_text}). "
            f"Distinct tags: {len(self.tag_counts)}. "
            f"Singleton tags: {len(self.singleton_tags)}.",
            "",
        ]
        for tag, count in self.top_tags(5):
            lines.append(f"- {tag}: {count}")
        return "\n".join(lines) + "\n"


def _pair_key(left: str, right: str) -> str:
    """Keep readable keys when the two tags can be recovered by splitting."""
    label = f"{left} + {right}"
    # Check the joined label because the separators in "! + + z" overlap.
    if label.startswith("pair:") or label.find(" + ") != label.rfind(" + "):
        return "pair:" + json.dumps([left, right], ensure_ascii=False)
    return label


def tag_report(records: Iterable[Mapping[str, Any]]) -> TagReport:
    """Count tag usage, untagged records, and tag cooccurrence."""
    tag_counts: dict[str, int] = {}
    cooccurrence: dict[str, int] = {}
    total = 0
    untagged = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("tag records must be mappings")
        total += 1
        raw_tags = record.get("tags") or []
        if not isinstance(raw_tags, list | tuple):
            raise ValueError("tags must be a list")
        tags = sorted({
            tag.strip() for tag in raw_tags
            if isinstance(tag, str) and tag.strip()
        })
        if not tags:
            untagged += 1
            continue
        for tag in tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
        for left, right in combinations(tags, 2):
            key = _pair_key(left, right)
            cooccurrence[key] = cooccurrence.get(key, 0) + 1
    return TagReport(
        total=total,
        untagged=untagged,
        tag_counts=dict(sorted(tag_counts.items())),
        cooccurrence=dict(sorted(cooccurrence.items())),
    )
