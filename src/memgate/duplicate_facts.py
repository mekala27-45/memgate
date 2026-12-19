"""Duplicate fact report over memory records.

Memory written by several callers accumulates the same fact in
several scopes. Recall then returns the fact three times and ranking
treats repetition as importance. This report groups records by
normalized fact text and names duplicate groups, their scopes, and
the duplicate share of the store.

Grouping uses a hash of normalized text. Fact values never appear in
the report, only record identifiers and scopes.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DuplicateGroup:
    """Records sharing one normalized fact."""

    records: tuple[str, ...]
    scopes: tuple[str, ...]

    def to_dict(self) -> dict:
        return {"records": list(self.records), "scopes": list(self.scopes)}


@dataclass(frozen=True)
class DuplicateFactReport:
    """Duplicate fact shape across a memory store."""

    records: int
    groups: tuple[DuplicateGroup, ...] = field(default_factory=tuple)

    @property
    def duplicated_records(self) -> int:
        return sum(len(group.records) for group in self.groups)

    @property
    def duplicate_share(self) -> float | None:
        if not self.records:
            return None
        return self.duplicated_records / self.records

    def to_dict(self) -> dict:
        return {
            "records": self.records,
            "duplicate_groups": [group.to_dict() for group in self.groups],
            "duplicated_records": self.duplicated_records,
            "duplicate_share": self.duplicate_share,
        }

    def to_markdown(self) -> str:
        share = self.duplicate_share
        share_text = "n/a" if share is None else f"{share:.1%}"
        return (
            "## Duplicate facts\n\n"
            f"Records: {self.records}. Duplicate groups: {len(self.groups)}. "
            f"Duplicated records: {self.duplicated_records} ({share_text}).\n"
        )


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower()).strip(" .")


def duplicate_fact_report(
    records: Iterable[Mapping[str, Any]],
) -> DuplicateFactReport:
    """Group records by normalized fact text into duplicate groups."""
    groups: dict[str, list[tuple[str, str]]] = {}
    total = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("records must be mappings")
        total += 1
        text = record.get("text", record.get("fact", record.get("value")))
        if not isinstance(text, str) or not text.strip():
            continue
        digest = hashlib.sha256(_normalized(text).encode()).hexdigest()
        identifier = record.get("id", record.get("record_id"))
        scope = record.get("scope")
        groups.setdefault(digest, []).append((
            str(identifier) if identifier is not None else "unknown",
            scope.strip() if isinstance(scope, str) and scope.strip() else "default",
        ))
    duplicates = tuple(sorted(
        (
            DuplicateGroup(
                records=tuple(sorted(item[0] for item in members)),
                scopes=tuple(sorted({item[1] for item in members})),
            )
            for members in groups.values()
            if len(members) > 1
        ),
        key=lambda group: (-len(group.records), group.records),
    ))
    return DuplicateFactReport(total, duplicates)
