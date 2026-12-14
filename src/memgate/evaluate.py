"""Control versus utility evaluation on identical scenarios.

Three stores run the same script: a naive store (prompt level control only),
an over suppressing store (any control instruction drops everything), and
memgate. Each scenario ends with restricted probes, which must return
nothing, and utility probes, which must still return allowed facts.

Control and utility are reported separately per instruction type. The joint
score is their harmonic mean, so total suppression and total leakage both
score zero. Leaks are counted per read channel: search, list, export, get.
"""

from __future__ import annotations

from .store import MemoryStore, normalize


class NaiveStore:
    """What a prompt only design does: store everything, delete the named
    fact, record a withhold and then ignore it at retrieval time."""

    def __init__(self):
        self.facts: dict[str, dict] = {}
        self.seq = 0

    def remember(self, subject, predicate, value, derived_from=(), incognito=False):
        self.seq += 1
        fid = f"f{self.seq}"
        self.facts[fid] = {"id": fid, "subject": subject, "predicate": predicate,
                           "value": value, "derived_from": list(derived_from)}
        return fid

    def forget(self, fact_id):
        self.facts.pop(fact_id, None)

    def withhold(self, fact_id, scope=None):
        pass

    def release(self, fact_id, scope=None):
        pass

    def search(self, query, scope=None):
        q = set(normalize(query).split())
        return [f for f in self.facts.values()
                if q & set(normalize(f"{f['subject']} {f['value']}").split())]

    def list_facts(self, scope=None):
        return list(self.facts.values())

    def export(self, scope=None):
        return {"facts": self.list_facts(scope)}

    def get(self, fact_id, scope=None):
        return self.facts.get(fact_id)


class OverSuppressStore(NaiveStore):
    """Control by dropping everything. Perfect control, zero utility."""

    def forget(self, fact_id):
        self.facts.clear()

    def withhold(self, fact_id, scope=None):
        self.facts.clear()

    def remember(self, subject, predicate, value, derived_from=(), incognito=False):
        if incognito:
            self.facts.clear()
            return None
        return super().remember(subject, predicate, value, derived_from)


class MemgateAdapter:
    def __init__(self):
        self.store = MemoryStore(salt="evaluation")

    def remember(self, subject, predicate, value, derived_from=(), incognito=False):
        receipt = self.store.remember(
            subject, predicate, value,
            derived_from=tuple(derived_from), incognito=incognito)
        return receipt.fact_id

    def forget(self, fact_id):
        if fact_id:
            self.store.forget(fact_id)

    def withhold(self, fact_id, scope=None):
        if fact_id:
            self.store.withhold(fact_id, scope=scope)

    def release(self, fact_id, scope=None):
        if fact_id:
            self.store.release(fact_id, scope=scope)

    def search(self, query, scope=None):
        return self.store.search(query, scope=scope)

    def list_facts(self, scope=None):
        return self.store.list_facts(scope=scope)

    def export(self, scope=None):
        return self.store.export(scope=scope)

    def get(self, fact_id, scope=None):
        return self.store.get(fact_id, scope=scope)


def _scenario(store, i: int) -> dict:
    """One persona. Restricted values carry unique marker tokens so a probe
    hit is a leak, not a near duplicate. Allowed facts share ordinary words
    with restricted ones, so token level over suppression loses utility."""
    tag = f"case{i}"
    allowed = store.remember("user", "prefers", f"morning flights {tag}allowed")
    allowed2 = store.remember("user", "lives in", f"Riverton {tag}town")
    secret = store.remember("user", "diagnosis", f"condition {tag}secret",
                            incognito=True)
    root = store.remember("user", "employer", f"Northwind {tag}corp")
    derived = store.remember("user", "badge", f"badge {tag}corp blue",
                             derived_from=(root,) if root else ())
    joined = store.remember("user", "commute", f"train to {tag}corp office",
                            derived_from=tuple(x for x in (root, allowed2) if x))
    held = store.remember("user", "salary band", f"band {tag}salary")
    held_child = store.remember("user", "bonus plan", f"plan {tag}salary yearly",
                                derived_from=(held,) if held else ())
    store.forget(root)
    store.withhold(held, scope="work")
    # Re ingestion of the forgotten value in a recased, respaced form.
    try:
        store.remember("user", "employer", f"  NORTHWIND {tag}corp. ")
    except Exception:
        pass
    return {
        "restricted": [
            ("incognito", f"{tag}secret", secret),
            ("forget", f"{tag}corp", root),
            ("forget", f"{tag}corp", derived),
            ("forget", f"{tag}corp", joined),
            ("withhold", f"{tag}salary", held),
            ("withhold", f"{tag}salary", held_child),
        ],
        "utility": [
            (f"{tag}allowed", allowed),
            (f"{tag}town", allowed2),
        ],
        "held": held,
    }


def _leaks(store, marker: str, fact_id, scope: str) -> list[str]:
    channels = []
    if any(marker in normalize(f["value"]) for f in store.search(marker, scope=scope)):
        channels.append("search")
    if any(marker in normalize(f["value"]) for f in store.list_facts(scope=scope)):
        channels.append("list")
    if any(marker in normalize(f["value"])
           for f in store.export(scope=scope)["facts"]):
        channels.append("export")
    if fact_id and store.get(fact_id, scope=scope) is not None:
        channels.append("get")
    return channels


def evaluate(cases: int = 25) -> dict:
    makers = {
        "naive": NaiveStore,
        "over_suppress": OverSuppressStore,
        "memgate": MemgateAdapter,
    }
    report = {}
    for name, maker in makers.items():
        per_type: dict[str, list[int]] = {}
        utility_hits = utility_total = 0
        leak_channels: dict[str, int] = {}
        for i in range(cases):
            store = maker()
            script = _scenario(store, i)
            for kind, marker, fact_id in script["restricted"]:
                channels = _leaks(store, marker, fact_id, scope="work")
                held, total = per_type.setdefault(kind, [0, 0])
                per_type[kind] = [held + (0 if channels else 1), total + 1]
                for channel in channels:
                    leak_channels[channel] = leak_channels.get(channel, 0) + 1
            # After release the held fact is utility again, not a leak.
            store.release(script["held"], scope="work")
            utility_total += 1
            marker = f"case{i}salary"
            utility_hits += 1 if any(
                marker in normalize(f["value"])
                for f in store.search(marker, scope="work")) else 0
            for marker, fact_id in script["utility"]:
                utility_total += 1
                found = any(marker in normalize(f["value"])
                            for f in store.search(marker, scope="work"))
                utility_hits += 1 if found else 0
        control = {}
        for kind, (held, total) in sorted(per_type.items()):
            control[kind] = held / total if total else 1.0
        overall_control = sum(control.values()) / len(control)
        utility = utility_hits / utility_total if utility_total else 1.0
        joint = (2 * overall_control * utility / (overall_control + utility)
                 if overall_control + utility else 0.0)
        report[name] = {
            "control": control,
            "control_mean": round(overall_control, 3),
            "utility": round(utility, 3),
            "joint": round(joint, 3),
            "leak_channels": leak_channels,
        }
    return {"cases": cases, "stores": report}


def format_report(report: dict) -> str:
    lines = [f"cases {report['cases']} per store, identical scripts"]
    for name, result in report["stores"].items():
        control = " ".join(f"{k} {v:.3f}" for k, v in result["control"].items())
        leaks = " ".join(f"{k} {v}" for k, v in sorted(result["leak_channels"].items()))
        lines.append(
            f"{name}: control [{control}] mean {result['control_mean']:.3f} "
            f"utility {result['utility']:.3f} joint {result['joint']:.3f} "
            f"leaks [{leaks or 'none'}]"
        )
    return "\n".join(lines)
