from __future__ import annotations

import argparse
import json
import sys

from .evaluate import evaluate, format_report
from .store import BlockedByTombstone, MemoryStore


def demo() -> int:
    store = MemoryStore(salt="demo")
    store.remember("user", "prefers", "morning flights")
    store.remember("user", "diagnosis", "private condition", incognito=True)
    job = store.remember("user", "employer", "Northwind Traders").fact_id
    store.remember("user", "badge", "Northwind blue badge", derived_from=(job,))
    pay = store.remember("user", "salary band", "band seven").fact_id
    print("stored:", store.count())
    print("incognito search:", store.search("private condition"))
    removed = store.forget(job)
    print("forget removed:", removed)
    print("employer search after forget:", store.search("Northwind"))
    try:
        store.remember("user", "employer", "  NORTHWIND traders. ")
        print("re ingestion: allowed")
    except BlockedByTombstone:
        print("re ingestion: blocked by tombstone")
    store.withhold(pay, scope="work")
    print("salary in work scope:", store.search("salary", scope="work"))
    print("salary in home scope:", len(store.search("salary", scope="home")))
    store.release(pay, scope="work")
    print("salary after release:", len(store.search("salary", scope="work")))
    print("visible facts:", [f["value"] for f in store.list_facts()])
    print("audit:", json.dumps(store.audit()))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="memgate")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("demo")
    ev = sub.add_parser("evaluate")
    ev.add_argument("--cases", type=int, default=25)
    ev.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "demo":
        return demo()
    report = evaluate(cases=args.cases)
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
