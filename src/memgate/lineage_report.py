"""Value free lineage report over memory records.

Forget cascades through derived lineage, so the shape of that lineage
decides how much one forget call removes. This report reads plain
record dicts and maps the derivation graph: roots with no parents,
depth of every record, the widest fan out, records whose parents are
absent from the snapshot, and cycles, which should never exist and
would break a cascade that assumed a tree.

The report carries ids and counts only, never fact values. A cycle is
named by its member ids so the broken records can be found and fixed
instead of silently truncating the walk.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class LineageReport:
    """Derivation graph shape over one record snapshot."""

    total: int
    roots: tuple[str, ...]
    max_depth: int
    depth_by_id: dict[str, int] = field(default_factory=dict)
    children_by_id: dict[str, int] = field(default_factory=dict)
    dangling_parents: dict[str, tuple[str, ...]] = field(default_factory=dict)
    cycle_members: tuple[str, ...] = ()

    @property
    def widest_fanout(self) -> tuple[str, int] | None:
        if not self.children_by_id:
            return None
        record_id = max(self.children_by_id, key=lambda key: self.children_by_id[key])
        return record_id, self.children_by_id[record_id]

    def cascade_size(self, record_id: str) -> int:
        """Records a forget of ``record_id`` would reach, itself included."""
        return self.children_by_id.get(record_id, 0) + 1 if record_id in self.depth_by_id else 0

    def to_dict(self) -> dict:
        widest = self.widest_fanout
        return {
            "total": self.total,
            "roots": list(self.roots),
            "max_depth": self.max_depth,
            "depth_by_id": self.depth_by_id,
            "children_by_id": self.children_by_id,
            "dangling_parents": {k: list(v) for k, v in self.dangling_parents.items()},
            "cycle_members": list(self.cycle_members),
            "widest_fanout": list(widest) if widest else None,
        }

    def to_markdown(self) -> str:
        lines = [
            "## Lineage report",
            "",
            f"Records: {self.total}. Roots: {len(self.roots)}. "
            f"Max depth: {self.max_depth}. "
            f"Dangling parent records: {len(self.dangling_parents)}. "
            f"Cycle members: {len(self.cycle_members)}.",
        ]
        return "\n".join(lines) + "\n"


def _components(
    parents: dict[str, tuple[str, ...]], children: dict[str, list[str]]
) -> list[list[str]]:
    """Strongly connected groups in parent-first order (iterative Kosaraju)."""
    # On the way out of each subtree, remember its finish order. Neither
    # traversal uses the Python call stack, including on a long reversed chain.
    finished: list[str] = []
    seen: set[str] = set()
    for start in children:
        if start in seen:
            continue
        stack = [(start, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                finished.append(node)
            elif node not in seen:
                seen.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in children[node] if child not in seen)

    # Walk the reversed edges. Only records in this snapshot can be visited.
    groups: list[list[str]] = []
    remaining = set(children)
    for start in reversed(finished):
        if start not in remaining:
            continue
        group = [start]
        remaining.remove(start)
        for node in group:
            for parent in parents[node]:
                if parent in remaining:
                    remaining.remove(parent)
                    group.append(parent)
        groups.append(group)
    return groups


def lineage_report(records: Iterable[Mapping]) -> LineageReport:
    """Map derivation depth, fan out, dangling parents, and cycles."""
    parents_by_id: dict[str, tuple[str, ...]] = {}
    for index, record in enumerate(records):
        if not isinstance(record, Mapping):
            raise ValueError("lineage records must be mappings")
        record_id = record.get("id")
        label = record_id if isinstance(record_id, str) and record_id.strip() else f"record-{index}"
        if label in parents_by_id:
            raise ValueError(f"duplicate record id: {label}")
        derived = record.get("derived_from") or []
        if not isinstance(derived, list | tuple):
            raise ValueError("derived_from must be a list")
        parents_by_id[label] = tuple(
            parent for parent in derived if isinstance(parent, str) and parent.strip()
        )

    known = set(parents_by_id)
    dangling = {
        record_id: tuple(parent for parent in parents if parent not in known)
        for record_id, parents in parents_by_id.items()
    }
    dangling = {key: value for key, value in dangling.items() if value}

    children: dict[str, list[str]] = {record_id: [] for record_id in parents_by_id}
    for record_id, parents in parents_by_id.items():
        for parent in parents:
            if parent in children:
                children[parent].append(record_id)

    groups = _components(parents_by_id, children)
    depth: dict[str, int] = {}
    cycle_members: set[str] = set()
    for group in groups:
        node = group[0]
        if len(group) > 1 or node in parents_by_id[node]:
            # A cycle has no finite longest path. Keep its existing zero
            # sentinel and use that same depth for downstream calculations.
            cycle_members.update(group)
            depth.update(dict.fromkeys(group, 0))
        else:
            depth[node] = 1 + max(
                (depth[p] for p in parents_by_id[node] if p in known), default=-1
            )

    # Multiple branches can converge. Count each reachable record only once.
    def descendants(start: str) -> int:
        seen: set[str] = set()
        stack = list(children[start])
        while stack:
            current = stack.pop()
            if current in seen or current == start:
                continue
            seen.add(current)
            stack.extend(children[current])
        return len(seen)

    children_by_id: dict[str, int] = {}
    for group in reversed(groups):
        node = group[0]
        if node not in cycle_members and len(children[node]) == 1:
            # Reuse the child's count instead of walking every suffix of a chain.
            count = 1 + children_by_id[children[node][0]]
        else:
            count = descendants(node)
        # Members of a cycle reach the same set, each excluding itself.
        children_by_id.update(dict.fromkeys(group, count))

    roots = tuple(sorted(
        record_id for record_id, parents in parents_by_id.items()
        if not [p for p in parents if p in known]
    ))
    return LineageReport(
        total=len(parents_by_id),
        roots=roots,
        max_depth=max(depth.values(), default=0),
        depth_by_id=dict(sorted(depth.items())),
        children_by_id=dict(sorted(children_by_id.items())),
        dangling_parents=dict(sorted(dangling.items())),
        cycle_members=tuple(sorted(cycle_members)),
    )
