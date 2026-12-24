"""Recall audit over a memory store snapshot.

The store controls decide what may be recalled. This audit checks a
snapshot from the outside and reports where recall still reaches
material it should not: expired records that are still present in a
recallable set, withheld or forgotten values surfacing through search
or export, duplicate normalized values, and records missing provenance
fields.

Findings are value free. A finding names record ids, a severity, and a
short fingerprint of the normalized value involved. It never echoes a
subject, predicate, value, or tag, so an audit report can travel to
people who should not receive the restricted content itself.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from itertools import chain

from .store import MemoryStore, normalize

SEVERITIES = ("critical", "high", "medium", "low")
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}
_SEVERITY_PENALTY = {"critical": 40, "high": 20, "medium": 8, "low": 3}
DEFAULT_PROVENANCE_FIELDS = ("id", "subject", "predicate", "derived_from")


def _fingerprint(normalized_value: str) -> str:
    return hashlib.sha256(normalized_value.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class AuditFinding:
    code: str
    severity: str
    message: str
    record_ids: tuple[str, ...] = ()
    surface: str | None = None
    value_fingerprint: str | None = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "record_ids": list(self.record_ids),
            "surface": self.surface,
            "value_fingerprint": self.value_fingerprint,
        }


@dataclass
class RecallAuditReport:
    records_checked: int
    findings: list[AuditFinding] = field(default_factory=list)
    surfaces_checked: tuple[str, ...] = ()

    @property
    def score(self) -> int:
        penalty = sum(_SEVERITY_PENALTY[item.severity] for item in self.findings)
        return max(0, 100 - penalty)

    @property
    def grade(self) -> str:
        if any(item.severity == "critical" for item in self.findings):
            return "fail"
        if self.score >= 95:
            return "clean"
        if self.score >= 80:
            return "watch"
        if self.score >= 50:
            return "poor"
        return "fail"

    @property
    def ok(self) -> bool:
        return not any(
            item.severity in {"critical", "high"} for item in self.findings
        )

    def counts_by_severity(self) -> dict[str, int]:
        counts = {name: 0 for name in SEVERITIES}
        for item in self.findings:
            counts[item.severity] += 1
        return counts

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "score": self.score,
            "grade": self.grade,
            "records_checked": self.records_checked,
            "surfaces_checked": list(self.surfaces_checked),
            "counts_by_severity": self.counts_by_severity(),
            "findings": [item.to_dict() for item in self.findings],
        }


def _record_id(record: Mapping, position: int) -> str:
    raw = record.get("id")
    return raw if isinstance(raw, str) and raw.strip() else f"record-{position}"


def _field_text(fields: Iterable[str]) -> str:
    # Normalization removes NUL, so a phrase cannot match across fields.
    return "\0".join(normalize(field) for field in fields)


def _record_text(record: Mapping) -> str:
    parts = []
    for key in ("subject", "predicate", "value"):
        value = record.get(key)
        if isinstance(value, str):
            parts.append(value)
    tags = record.get("tags")
    if isinstance(tags, (list, tuple)):
        parts.extend(tag for tag in tags if isinstance(tag, str))
    return _field_text(parts)


def _surface_fields(value: object) -> Iterable[str]:
    # A decoded object can contain a list of pairs at each level. Walk
    # iteratively so a valid document doesn't exhaust the Python stack.
    end = object()
    stack = [(None, iter((value,)))]
    active = set()
    while stack:
        parent, items = stack[-1]
        item = next(items, end)
        if item is end:
            stack.pop()
            active.discard(parent)
        elif isinstance(item, str):
            yield item
        elif isinstance(item, (Mapping, list, tuple)):
            if id(item) in active:
                raise ValueError("circular audit surface")
            active.add(id(item))
            fields = chain.from_iterable(item.items()) if isinstance(item, Mapping) else iter(item)
            stack.append((id(item), fields))
        else:
            yield json.dumps(item, ensure_ascii=False, default=str)


def _surface_text(payload: object) -> str:
    # File reads must produce the same findings as the corresponding text.
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("audit surface must be valid UTF-8") from None
    if isinstance(payload, str):
        payload = payload.removeprefix("\ufeff")

    # Decode a complete document once. Nested strings are already data.
    # Keep every key/value pair, including earlier values for repeated keys.
    if isinstance(payload, str) and payload.lstrip().startswith(("[", "{", '"')):
        try:
            payload = json.loads(
                payload, object_pairs_hook=list, parse_int=str, parse_float=str
            )
        except RecursionError:
            # Scanning the raw escape sequences can miss a restricted value.
            raise ValueError("audit surface JSON is too deeply nested") from None
        except ValueError:
            return normalize(payload)
    return _field_text(_surface_fields(payload))


def _restricted_entries(
    withheld_values: Iterable[str], forgotten_values: Iterable[str]
) -> list[tuple[str, str, str]]:
    """Return kind, normalized value, fingerprint per restricted value.

    Values that normalize to nothing are skipped. An empty normalized
    value matches everywhere and would report leaks that are not there.
    """
    entries = []
    seen = set()
    for kind, values in (
        ("withheld", withheld_values),
        ("forgotten", forgotten_values),
    ):
        for value in values:
            if not isinstance(value, str):
                raise ValueError("restricted values must be strings")
            normalized = normalize(value)
            if not normalized or (kind, normalized) in seen:
                continue
            seen.add((kind, normalized))
            entries.append((kind, normalized, _fingerprint(normalized)))
    return entries


def _expired_indices(
    records: list[Mapping], moment: float, id_counts: Counter[str]
) -> set[int]:
    """Follow due roots through unambiguous edges in a possibly partial audit."""
    children: dict[str, list[int]] = {}
    due: set[int] = set()
    for index, record in enumerate(records):
        bound = record.get("expires_at")
        if isinstance(bound, (int, float)) and not isinstance(bound, bool) and moment >= bound:
            due.add(index)
        parents = record.get("derived_from")
        if isinstance(parents, (list, tuple)):
            for parent in parents:
                if isinstance(parent, str) and id_counts[parent] == 1:
                    children.setdefault(parent, []).append(index)

    # Positions identify rows even when IDs are missing or repeated. Never
    # resolve an edge using the fallback label shown in a finding.
    pending = list(due)
    while pending:
        key = records[pending.pop()].get("id")
        if isinstance(key, str):
            for child in children.get(key, ()):
                if child not in due:
                    due.add(child)
                    pending.append(child)
    return due


def audit_records(
    records: Iterable[Mapping],
    *,
    now: float | None = None,
    withheld_values: Iterable[str] = (),
    forgotten_values: Iterable[str] = (),
    surfaces: Mapping[str, object] | None = None,
    provenance_fields: Iterable[str] = DEFAULT_PROVENANCE_FIELDS,
    check_lineage: bool = False,
) -> RecallAuditReport:
    """Audit plain record dicts, such as an export facts list.

    Records passed here are treated as recallable. An expired record in
    the set is therefore a finding, not a scheduling note. Withheld and
    forgotten values are matched after the same normalization the store
    uses, across subject, predicate, value, and tags, and across any
    extra surfaces supplied as name to payload pairs, such as a search
    result list or a serialized export document. Each field, tag and
    JSON key is matched separately. Plain text is one field. A serialized
    surface can be text or UTF-8 bytes, with an optional leading BOM.

    Provenance fields must be present. Subject and predicate must also
    be non empty text, and derived_from must be a list or tuple. With
    check_lineage, missing or ambiguous parents are reported. Expiry
    always propagates along uniquely resolved links in this snapshot.
    """
    moment = time.time() if now is None else now
    if not math.isfinite(moment):
        raise ValueError("now must be finite")
    snapshot = list(records)
    for record in snapshot:
        if not isinstance(record, Mapping):
            raise ValueError("audit records must be mappings")
    findings: list[AuditFinding] = []
    restricted = _restricted_entries(withheld_values, forgotten_values)
    required = tuple(provenance_fields)
    ids = [_record_id(record, index) for index, record in enumerate(snapshot)]
    id_counts = Counter(
        record["id"]
        for record in snapshot
        if isinstance(record.get("id"), str) and record["id"].strip()
    )
    due = _expired_indices(snapshot, moment, id_counts)

    for index, record in enumerate(snapshot):
        record_id = ids[index]
        if index in due:
            findings.append(AuditFinding(
                code="expired_recallable",
                severity="high",
                message="expired record is still in the recallable set",
                record_ids=(record_id,),
            ))
        missing = []
        for field_name in required:
            if field_name not in record:
                missing.append(field_name)
            elif field_name in {"subject", "predicate", "id"}:
                value = record[field_name]
                if not isinstance(value, str) or not value.strip():
                    missing.append(field_name)
            elif field_name == "derived_from" and (
                not isinstance(record[field_name], (list, tuple))
                or any(not isinstance(p, str) or not p.strip() for p in record[field_name])
            ):
                missing.append(field_name)
        if missing:
            findings.append(AuditFinding(
                code="missing_provenance",
                severity="medium",
                message=(
                    "record is missing provenance fields: "
                    + ", ".join(sorted(missing))
                ),
                record_ids=(record_id,),
            ))
        if check_lineage:
            parents = record.get("derived_from")
            if isinstance(parents, (list, tuple)):
                counts = {id_counts[p] for p in parents if isinstance(p, str) and p.strip()}
                if 0 in counts:
                    findings.append(AuditFinding(
                        code="dangling_lineage",
                        severity="low",
                        message="record derives from parents absent from the snapshot",
                        record_ids=(record_id,),
                    ))
                if any(count > 1 for count in counts):
                    findings.append(AuditFinding(
                        code="ambiguous_lineage",
                        severity="medium",
                        message="a parent id occurs more than once in the snapshot",
                        record_ids=(record_id,),
                    ))
        text = _record_text(record)
        for kind, normalized, fingerprint in restricted:
            if normalized in text:
                findings.append(AuditFinding(
                    code=f"{kind}_value_recallable",
                    severity="critical",
                    message=f"{kind} value is present in a recallable record",
                    record_ids=(record_id,),
                    surface="records",
                    value_fingerprint=fingerprint,
                ))

    # Duplicate normalized facts are a store invariant break. The same
    # normalized value under different subjects or predicates can be
    # legitimate, so that case reports lower and separately.
    by_fact: dict[tuple[str, str, str], list[str]] = {}
    by_value: dict[str, list[tuple[str, tuple[str, str]]]] = {}
    for index, record in enumerate(snapshot):
        subject = record.get("subject")
        predicate = record.get("predicate")
        value = record.get("value")
        if not all(isinstance(part, str) for part in (subject, predicate, value)):
            continue
        normalized_value = normalize(value)  # type: ignore[arg-type]
        if not normalized_value:
            continue
        fact_key = (
            normalize(subject),  # type: ignore[arg-type]
            normalize(predicate),  # type: ignore[arg-type]
            normalized_value,
        )
        by_fact.setdefault(fact_key, []).append(ids[index])
        by_value.setdefault(normalized_value, []).append(
            (ids[index], fact_key[:2])
        )
    for fact_key in sorted(by_fact):
        group = sorted(by_fact[fact_key])
        if len(group) > 1:
            findings.append(AuditFinding(
                code="duplicate_fact",
                severity="medium",
                message="records duplicate the same normalized fact",
                record_ids=tuple(group),
                value_fingerprint=_fingerprint(fact_key[2]),
            ))
    for normalized_value in sorted(by_value):
        group = by_value[normalized_value]
        contexts = {context for _record, context in group}
        if len(group) > 1 and len(contexts) > 1:
            findings.append(AuditFinding(
                code="duplicate_value",
                severity="low",
                message="same normalized value appears under different contexts",
                record_ids=tuple(sorted(record for record, _ctx in group)),
                value_fingerprint=_fingerprint(normalized_value),
            ))

    surface_names = []
    for surface in sorted(surfaces or {}):
        surface_names.append(surface)
        text = _surface_text((surfaces or {})[surface])
        for kind, normalized, fingerprint in restricted:
            if normalized in text:
                findings.append(AuditFinding(
                    code=f"{kind}_value_leak",
                    severity="critical",
                    message=f"{kind} value leaks through the {surface} surface",
                    surface=surface,
                    value_fingerprint=fingerprint,
                ))

    findings.sort(key=lambda item: (
        _SEVERITY_RANK[item.severity],
        item.code,
        item.surface or "",
        item.record_ids,
        item.value_fingerprint or "",
    ))
    return RecallAuditReport(
        records_checked=len(snapshot),
        findings=findings,
        surfaces_checked=tuple(surface_names),
    )


def audit_store(
    store: MemoryStore,
    *,
    scope: str | None = None,
    now: float | None = None,
    withheld_values: Iterable[str] = (),
    forgotten_values: Iterable[str] = (),
    provenance_fields: Iterable[str] = DEFAULT_PROVENANCE_FIELDS,
) -> RecallAuditReport:
    """Audit a live store through its public read paths only.

    The recallable set is list_facts for the scope. Each restricted
    value is also probed through search in that scope, and the full
    export document for the scope is scanned as text, manifest
    included. Withheld values name material that must stay hidden in
    this scope. Forgotten values must stay hidden in every scope.

    Use the export timestamp as the default audit time. Sample it before
    listing so a deadline crossed between reads cannot make an earlier
    list look stale. Explicit now projects expiry without advancing the store.
    """
    withheld = tuple(withheld_values)
    forgotten = tuple(forgotten_values)
    document = store.export(scope=scope)
    records = store.list_facts(scope=scope)
    surfaces: dict[str, object] = {"export": document}
    for value in withheld + forgotten:
        if isinstance(value, str) and normalize(value):
            surfaces.setdefault("search", [])
            surfaces["search"] = list(surfaces["search"]) + store.search(  # type: ignore[arg-type]
                value, scope=scope
            )
    return audit_records(
        records,
        now=document["manifest"]["generated_at"] if now is None else now,
        withheld_values=withheld,
        forgotten_values=forgotten,
        surfaces=surfaces,
        provenance_fields=provenance_fields,
    )
