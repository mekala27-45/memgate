"""Value free scope balance and quota headroom report.

Scope quotas stop one context from crowding out the rest, but a quota
only speaks when a write is refused. This report reads record dicts
and optional per scope quotas and shows the balance before refusal:
fact counts, stored bytes, share of the store, and headroom against
fact and byte quotas, with scopes near their ceiling named.

Bytes are measured on the serialized record without its value field
counted separately from value bytes, and no value text appears in the
output. A scope already over quota is reported as over, not clamped,
because lowering a quota below current usage is a state a person
should see plainly.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScopeBalance:
    """Fact count, bytes, and quota headroom for one scope."""

    scope: str
    facts: int
    value_bytes: int
    record_bytes: int
    share: float
    max_facts: int | None = None
    max_bytes: int | None = None

    @property
    def fact_headroom(self) -> int | None:
        return self.max_facts - self.facts if self.max_facts is not None else None

    @property
    def byte_headroom(self) -> int | None:
        return self.max_bytes - self.record_bytes if self.max_bytes is not None else None

    @property
    def over_quota(self) -> bool:
        return (self.fact_headroom is not None and self.fact_headroom < 0) or (
            self.byte_headroom is not None and self.byte_headroom < 0
        )

    def to_dict(self) -> dict:
        return {
            "scope": self.scope,
            "facts": self.facts,
            "value_bytes": self.value_bytes,
            "record_bytes": self.record_bytes,
            "share": self.share,
            "max_facts": self.max_facts,
            "max_bytes": self.max_bytes,
            "fact_headroom": self.fact_headroom,
            "byte_headroom": self.byte_headroom,
            "over_quota": self.over_quota,
        }


@dataclass(frozen=True)
class ScopeBalanceReport:
    """Balance across every scope in one record snapshot."""

    total_facts: int
    scopes: tuple[ScopeBalance, ...]
    near_ceiling: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "total_facts": self.total_facts,
            "scopes": [scope.to_dict() for scope in self.scopes],
            "near_ceiling": list(self.near_ceiling),
        }

    def to_markdown(self) -> str:
        lines = ["## Scope balance", "", f"Facts: {self.total_facts}."]
        for scope in self.scopes:
            lines.append(
                f"- {scope.scope}: {scope.facts} facts, "
                f"{scope.share:.1%} of store, {scope.record_bytes} bytes"
            )
        return "\n".join(lines) + "\n"


def scope_balance_report(
    records: Iterable[Mapping[str, Any]],
    *,
    quotas: Mapping[str, Mapping[str, Any]] | None = None,
    near_ceiling_share: float = 0.9,
) -> ScopeBalanceReport:
    """Fold records into per scope counts, bytes, and headroom."""
    if not 0.0 < near_ceiling_share <= 1.0:
        raise ValueError("near_ceiling_share must be within (0, 1]")
    quota_map = dict(quotas or {})
    facts: dict[str, int] = {}
    value_bytes: dict[str, int] = {}
    record_bytes: dict[str, int] = {}
    total = 0
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("balance records must be mappings")
        total += 1
        raw_scope = record.get("scope")
        scope = (
            raw_scope.strip()
            if isinstance(raw_scope, str) and raw_scope.strip()
            else "unattributed"
        )
        facts[scope] = facts.get(scope, 0) + 1
        value = record.get("value")
        value_bytes[scope] = value_bytes.get(scope, 0) + (
            len(value.encode("utf-8")) if isinstance(value, str) else 0
        )
        serialized = json.dumps(record, sort_keys=True, default=str)
        record_bytes[scope] = record_bytes.get(scope, 0) + len(serialized.encode("utf-8"))

    scopes: list[ScopeBalance] = []
    near: list[str] = []
    for scope in sorted(facts):
        quota = quota_map.get(scope, {})
        max_facts = quota.get("max_facts") if isinstance(quota, Mapping) else None
        max_bytes = quota.get("max_bytes") if isinstance(quota, Mapping) else None
        balance = ScopeBalance(
            scope=scope,
            facts=facts[scope],
            value_bytes=value_bytes.get(scope, 0),
            record_bytes=record_bytes.get(scope, 0),
            share=facts[scope] / total if total else 0.0,
            max_facts=max_facts if isinstance(max_facts, int) else None,
            max_bytes=max_bytes if isinstance(max_bytes, int) else None,
        )
        scopes.append(balance)
        fact_ratio = (
            balance.facts / balance.max_facts if balance.max_facts else None
        )
        byte_ratio = (
            balance.record_bytes / balance.max_bytes if balance.max_bytes else None
        )
        if balance.over_quota or any(
            ratio is not None and ratio >= near_ceiling_share
            for ratio in (fact_ratio, byte_ratio)
        ):
            near.append(scope)
    scopes.sort(key=lambda item: (-item.facts, item.scope))
    return ScopeBalanceReport(total, tuple(scopes), tuple(sorted(near)))
