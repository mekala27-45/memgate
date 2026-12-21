"""Summarize exported records by scope without reading fact values."""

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


def _export_fields(row: Mapping[str, Any]) -> tuple[str, int, bool]:
    if not isinstance(row, Mapping):
        raise ValueError("manifests must be mappings")
    manifest = row.get("manifest", row)
    if not isinstance(manifest, Mapping):
        raise ValueError("expected a manifest mapping inside the export")
    if "counts" in manifest or "manifest_version" in manifest:
        version = manifest.get("manifest_version", 1)
        if type(version) is not int or version != 1:
            raise ValueError("unsupported manifest version")
        counts = manifest.get("counts")
        if not isinstance(counts, Mapping):
            raise ValueError("expected a counts mapping in the manifest")
        # Stored includes withheld facts. Only visible facts enter the export.
        count = counts.get("visible")
        timestamp = manifest.get("generated_at")
    else:
        count = manifest.get("records", manifest.get("count"))
        timestamp = manifest.get("exported_at", manifest.get("at"))
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError("manifest records must be a nonnegative integer")
    scope = manifest.get("scope")
    label = scope.strip() if isinstance(scope, str) and scope.strip() else "default"
    return label, count, timestamp is None


def export_summary(
    manifests: Iterable[Mapping[str, Any]],
) -> ExportSummary:
    """Count each supplied export once. Use only manifests from full exports.

    A standalone audit manifest has the same visible count, even when no
    facts were sent. The manifest alone cannot distinguish the two cases.
    """
    by_scope: dict[str, int] = {}
    exports = 0
    records = 0
    largest = 0
    undated = 0
    for row in manifests:
        label, count, missing_date = _export_fields(row)
        exports += 1
        records += count
        largest = max(largest, count)
        by_scope[label] = by_scope.get(label, 0) + count
        if missing_date:
            undated += 1
    return ExportSummary(
        exports=exports,
        records_exported=records,
        by_scope=dict(sorted(by_scope.items())),
        largest_export=largest,
        undated=undated,
    )
