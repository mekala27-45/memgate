from __future__ import annotations

import argparse
import json
import sys

from .evaluate import evaluate, format_report
from .store import BlockedByTombstone, MemoryStore, QuotaExceeded


def demo() -> int:
    now = [1000.0]
    store = MemoryStore(salt="demo", clock=lambda: now[0])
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
    print("export manifest work counts:",
          json.dumps(store.export(scope="work")["manifest"]["counts"],
                     sort_keys=True))
    print("salary in work scope:", store.search("salary", scope="work"))
    print("salary in home scope:", len(store.search("salary", scope="home")))
    store.release(pay, scope="work")
    print("salary after release:", len(store.search("salary", scope="work")))
    print("visible facts:", [f["value"] for f in store.list_facts()])
    temp = store.remember("user", "session note", "gate code seven",
                          expires_at=1010.0).fact_id
    store.remember("user", "reminder", "use the gate code", derived_from=(temp,))
    print("retention search before expiry:", len(store.search("gate")))
    now[0] = 1010.0
    print("expired removed:", store.expire_due())
    print("retention search after expiry:", store.search("gate"))
    again = store.remember("user", "session note", "gate code seven")
    print("re ingestion after expiry:", "stored" if again.stored else "blocked")
    print("export manifest final counts:",
          json.dumps(store.export_manifest()["counts"], sort_keys=True))
    summary = store.consent_receipt_summary()
    print("consent receipts:", summary["receipts"],
          json.dumps(summary["by_decision"], sort_keys=True))
    print("consent chain verified:", store.verify_consent_chain()["valid"])
    quota_store = MemoryStore(salt="demo", clock=lambda: now[0])
    quota_store.set_scope_quota("work", max_facts=1, max_bytes=64)
    quota_store.remember("user", "note", "alpha", scope="work")
    try:
        quota_store.remember("user", "note", "beta", scope="work")
        print("quota write: allowed")
    except QuotaExceeded:
        print("quota write: blocked by scope quota")
    print("quota report:", json.dumps(
        quota_store.quota_report()["scopes"], sort_keys=True))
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
