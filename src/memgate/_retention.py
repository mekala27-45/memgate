"""Shared retention calculation for indexed facts and external snapshots."""

from collections.abc import Callable, Iterable
from typing import TypeVar


_Node = TypeVar("_Node", int, str)


def removal_deadlines(
    sources: Iterable[tuple[float, _Node]],
    children: Callable[[_Node], Iterable[_Node]],
) -> dict[_Node, float]:
    """Visit descendants earliest first so each node gets its minimum deadline."""
    deadlines: dict[_Node, float] = {}
    for deadline, root in sorted(sources):
        stack = [root]
        while stack:
            node = stack.pop()
            if node in deadlines:
                continue
            deadlines[node] = deadline
            stack.extend(children(node))
    return deadlines
