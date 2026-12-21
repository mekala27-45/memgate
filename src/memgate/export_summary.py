"""Export summary over memory export manifests.

Export is the moment memory leaves the store. A summary over export
manifests shows how often that happens, which scopes leave, and how
many records each export carried, so data movement is reviewed from
records instead of memory.

Manifests are counts and labels only. Fact values never belong in an
export summary.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ExportSummary:
    """Export movement shape across manifests."""

    exports: int
    records_exported: int
    by_scope: dict[str, int] = field(default_factory=dict)
    largest_export: int = 0
    undated: int = 0

    @property
    def mean_export_size(self) -> float | None:
        if not self.exports:
            return None
        return self.records_exported / self.exports

    def to_dict(self) -> dict:
        return {
            "exports": self.exports,
            "records_exported": self.records_exported,
            "by_scope": self.by_scope,
            "largest_export": self.largest_export,
            "mean_export_size": self.mean_export_size,
            "undated": self.undated,
        }

    def to_markdown(self) -> str:
        return (
            "## Export summary\n\n"
            f"Exports: {self.exports}. Records exported: "
            f"{self.records_exported}. Largest export: "
            f"{self.largest_export}.\n"
        )


def export_summary(
    manifests: Iterable[Mapping[str, Any]],
) -> ExportSummary:
    """Fold export manifests into movement measures."""
    by_scope: dict[str, int] = {}
    exports = 0
    records = 0
    largest = 0
    undated = 0
    for manifest in manifests:
        if not isinstance(manifest, Mapping):
            raise ValueError("manifests must be mappings")
        exports += 1
        count = manifest.get("records", manifest.get("count", 0))
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError("manifest records must be a non negative integer")
        records += count
        largest = max(largest, count)
        scope = manifest.get("scope")
        label = scope.strip() if isinstance(scope, str) and scope.strip() else "default"
        by_scope[label] = by_scope.get(label, 0) + count
        if manifest.get("exported_at", manifest.get("at")) is None:
            undated += 1
    return ExportSummary(
        exports=exports,
        records_exported=records,
        by_scope=dict(sorted(by_scope.items())),
        largest_export=largest,
        undated=undated,
    )
