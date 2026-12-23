"""Read recall events a line at a time. Never echo an input line or path."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from typing import BinaryIO

from ._report_scope import scope_key
from .recall_mix import recall_mix_report

MAX_LINE_BYTES = 1024 * 1024


class RecallInputError(ValueError):
    """An input error containing only a row number and a fixed message."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _finite_number(raw: str) -> float:
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("nonfinite number")
    return number


def _events(stream: BinaryIO) -> Iterator[dict]:
    # Allow a full record plus CRLF. Read at most one excess byte.
    lines = iter(lambda: stream.readline(MAX_LINE_BYTES + 3), b"")
    for number, raw in enumerate(lines, 1):
        raw = raw.removesuffix(b"\n").removesuffix(b"\r")
        if len(raw) > MAX_LINE_BYTES:
            raise RecallInputError(f"line {number} exceeds 1 MiB")
        try:
            text = raw.decode("utf-8-sig" if number == 1 else "utf-8")
            if not text.strip():
                continue
            row = json.loads(
                text,
                object_pairs_hook=_unique_object,
                parse_constant=_finite_number,
                parse_float=_finite_number,
            )
            if not isinstance(row, dict):
                raise ValueError("expected an event object")
            # JSON escapes can spell lone surrogates even in valid UTF-8.
            scope_key(row.get("scope")).encode("utf-8")
        except (ValueError, RecursionError, OverflowError):
            raise RecallInputError(f"invalid recall event on line {number}") from None
        yield row


def render_recall_mix(stream: BinaryIO, *, as_json: bool, by_scope: bool) -> str:
    report = recall_mix_report(_events(stream), include_scopes=by_scope)
    if not as_json:
        return report.to_markdown().rstrip()
    data = report.to_dict()
    if not by_scope:
        del data["by_scope"]
    return json.dumps(data, indent=2, allow_nan=False)
