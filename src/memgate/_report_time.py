"""Shared time handling for aggregate reports."""

from __future__ import annotations

import math
import re
import time
from datetime import UTC, datetime

SECONDS_PER_DAY = 86_400.0
# fromisoformat normalizes offset components such as +00:60 into +01:00.
_OFFSET = re.compile(r"[+-]\d{2}:?(\d{2})(?::?(\d{2}))?(?:[.,]\d+)?\Z")


def _finite(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def report_window(now: float | None, window_days: float) -> tuple[float, float]:
    """Reject invalid report settings before consuming any records."""
    days = _finite(window_days)
    if days is None or days <= 0:
        raise ValueError("window_days must be positive and finite")
    moment = _finite(time.time() if now is None else now)
    if moment is None:
        raise ValueError("now must be finite")
    return moment, days


def epoch(value: object) -> float | None:
    """Read Unix seconds or an ISO date or timestamp. Bad rows are undated."""
    if not isinstance(value, str):
        return _finite(value)
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        else:
            offset = _OFFSET.search(text)
            if offset and any(int(part) >= 60 for part in offset.groups("0")):
                return None
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def shift_days(moment: float, days: float) -> float:
    """Build a cutoff in Unix seconds so a timestamp at the endpoint compares equal."""
    seconds = days * SECONDS_PER_DAY
    if math.isfinite(seconds):
        return moment + seconds
    # Scaling both terms by a power of two allows a large offset to cancel
    # a timestamp of the opposite sign before the final result overflows.
    return 2 * (moment / 2 + days * (SECONDS_PER_DAY / 2))


def elapsed_days(moment: float, stamp: float) -> float:
    """Keep ages finite even if the difference in seconds overflows."""
    if stamp >= moment:
        return 0.0
    seconds = moment - stamp
    if math.isfinite(seconds):
        return seconds / SECONDS_PER_DAY
    return moment / SECONDS_PER_DAY - stamp / SECONDS_PER_DAY
