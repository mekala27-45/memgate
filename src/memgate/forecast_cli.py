"""Read a native export and print only aggregate retention counts."""

from __future__ import annotations

import json
import math
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from .expiry_forecast import ExpiryForecast, _horizon_label, forecast_expiry

MAX_BYTES = 8 * 1024 * 1024


class ForecastInputError(ValueError):
    """A fixed diagnostic safe to show without disclosing the input."""


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ForecastInputError("duplicate JSON key in export")
    return obj


def _timestamp(value: object) -> float:
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ForecastInputError("expected a finite timestamp in Unix seconds")
    return float(value)


def _validate_facts(facts: list) -> None:
    # Withholding hides all descendants. Every visible parent must therefore
    # be present in a full export, independent of serialization order.
    graph = TopologicalSorter()
    ids: set[str] = set()
    for fact in facts:
        if not isinstance(fact, dict):
            raise ForecastInputError("expected an object for each fact")
        key = fact.get("id")
        if not isinstance(key, str) or not key.strip() or key in ids:
            raise ForecastInputError("fact IDs must be unique, nonblank strings")
        ids.add(key)
        parents = fact.get("derived_from")
        if not isinstance(parents, list) or not all(
            isinstance(p, str) and p.strip() for p in parents
        ):
            raise ForecastInputError("expected derived_from to list parent IDs")
        graph.add(key, *parents)
        if "expires_at" not in fact:
            raise ForecastInputError("missing expires_at field")
        if fact["expires_at"] is not None:
            _timestamp(fact["expires_at"])
    try:
        graph.prepare()
    except CycleError:
        raise ForecastInputError("cyclic fact lineage") from None
    if any(p not in ids for fact in facts for p in fact["derived_from"]):
        raise ForecastInputError("export is missing a parent fact")


def read_forecast(path: str, now: str | None) -> ExpiryForecast:
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ForecastInputError("export exceeds 8 MiB")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    if not isinstance(data, dict) or not isinstance(data.get("manifest"), dict):
        raise ForecastInputError("expected a full export with facts and manifest")
    facts = data.get("facts")
    manifest = data["manifest"]
    version = manifest.get("manifest_version")
    if type(version) is not int or version != 1 or not isinstance(facts, list):
        raise ForecastInputError("expected a version 1 export with a facts list")
    counts = manifest.get("counts")
    visible = counts.get("visible") if isinstance(counts, dict) else None
    if type(visible) is not int or visible != len(facts):
        raise ForecastInputError("the visible count must match the number of exported facts")
    generated = _timestamp(manifest.get("generated_at"))
    try:
        moment = generated if now is None else _timestamp(float(now))
    except ValueError:
        raise ForecastInputError("--now must be a finite time in Unix seconds") from None
    if moment < generated:
        raise ForecastInputError("--now cannot be earlier than the export time")
    _validate_facts(facts)
    return forecast_expiry(facts, now=moment, soonest_limit=0)


def render_forecast(report: ExpiryForecast, as_json: bool) -> str:
    # Explicitly select aggregate fields. The library also reports IDs and scopes.
    within = {_horizon_label(days): count for days, count in report.within_horizon.items()}
    if as_json:
        return json.dumps({
            "now": report.now,
            "total": report.total,
            "expired": report.expired,
            "no_expiry": report.no_expiry,
            "within_days": within,
        }, indent=2)
    return "\n".join([
        f"Expiry forecast at Unix time {report.now}",
        f"Visible facts in export: {report.total}",
        f"Already expired: {report.expired}",
        f"No expiry: {report.no_expiry}",
        "Upcoming expiries, including dependent facts (cumulative)",
        *(f"  Within {days} {'day' if days == '1' else 'days'}: {n}" for days, n in within.items()),
    ])
