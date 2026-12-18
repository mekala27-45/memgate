# memgate

I built memgate because asking an agent to forget something in chat is not a control. The request goes into a prompt, the memory layer keeps what it keeps, and the restricted fact comes back through search, a summary, or a derived note. memgate moves the four controls into the store itself, where they can be enforced and tested.

## The four controls

- **Incognito.** A fact disclosed with `incognito=True` is never stored. No fact row, no index entry, no tombstone. It also cannot seed a derived fact, because there is no stored parent to derive from. The caller can use the value in the current turn and it ends there.
- **Forget.** Forgetting a fact removes it, every fact derived from it (transitively, including multi-parent dependents), and its search index entries. A value free tombstone stays behind: a salted hash of the normalized value. Writing the same value again is blocked, including recased, respaced, punctuated, and accented variants.
- **Withhold.** A withheld fact and its dependents are hidden from every read path for a scope, until released or expired. Each scope holds its own entry with its own expiry, so a timed hold at work never expires an indefinite hold at home, and releasing one scope never clears an every scope hold. A past or non finite expiry is rejected instead of storing a hold that hides nothing. Search, get, list, count, and export all apply the same visibility rule. A hidden fact and a missing fact return the same result.

- **Retention.** A fact stored with `expires_at` is removed once that time is reached, together with every fact derived from it, including dependents with a later bound or no bound of their own. The sweep runs at the start of every operation, and `expire_due()` runs it on demand, so search, get, list, count, export, and save can never serve or write back an expired value. A store file saved before the bound came due is purged on load, so a restart cannot resurrect the fact. Expiry writes no tombstone: the same value can be remembered again later. That is the line between retention and forget. Retention bounds how long a fact lives. Forget also blocks its return. A past or non finite bound is rejected instead of storing a fact that drops at once or never expires.

Every fact records `derived_from` lineage. That lineage is what makes forget and withhold reach summaries and inferences instead of only the named fact.

## Export manifest

`export(scope=...)` returns the visible facts plus a value free manifest, and `export_manifest(scope=...)` returns the manifest alone for an auditor who should not receive even the visible facts. The facts list is unchanged from earlier versions, so existing readers keep working. The manifest carries `manifest_version`, the export scope, and a generation time, then:

- **Counts by control state.** Stored, visible, withheld in this scope split into directly held and hidden only through lineage, visible here but held in another scope, retention bounded, tombstones, and lifetime totals for forgotten, expired, and incognito facts. Stored always equals visible plus withheld in scope.
- **Lineage depth histogram**, split visible and withheld. Roots are depth 0, and a multi-parent fact takes the longest chain. The histogram shows how much derived material a control is holding back without naming any of it.
- **Active hold scopes.** One entry per scope with entry, indefinite, and timed counts and the next hold expiry. Lapsed holds drop out. An every scope hold reports a null scope.
- **Retention expiry buckets**, split visible and withheld: unbounded, within 1 hour, 1 day, 7 days, 30 days, and beyond 30 days, relative to generation time. A fact that came due since the last operation is purged before the manifest is built, so it lands in `expired_total` instead of stored.

No subject, predicate, value, tag, fact id, tombstone hash, or salt appears in the manifest. Hold scope names do appear, because which scope a hold applies to is the audit question, so a scope name should stay a plain label. Counts are still metadata: they reveal how much is being withheld and when holds and retention bounds come due. An export recipient has to be trusted with quantities even though no restricted content crosses.

## Quick start

No dependencies. Python 3.11 or newer.

```bash
PYTHONPATH=src python3 -m memgate demo
PYTHONPATH=src python3 -m memgate evaluate
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Verified demo output, audit line omitted:

```text
stored: 4
incognito search: []
forget removed: 2
employer search after forget: []
re ingestion: blocked by tombstone
export manifest work counts: {"expired_total": 0, "forgotten_total": 2, "incognito_total": 1, "retention_bounded": 0, "stored": 2, "tombstones": 2, "visible": 1, "visible_with_hold_in_other_scope": 0, "withheld_derived": 0, "withheld_direct": 1, "withheld_in_scope": 1}
salary in work scope: []
salary in home scope: 1
salary after release: 1
visible facts: ['morning flights', 'band seven']
retention search before expiry: 2
expired removed: 2
retention search after expiry: []
re ingestion after expiry: stored
export manifest final counts: {"expired_total": 2, "forgotten_total": 2, "incognito_total": 1, "retention_bounded": 0, "stored": 3, "tombstones": 2, "visible": 3, "visible_with_hold_in_other_scope": 0, "withheld_derived": 0, "withheld_direct": 0, "withheld_in_scope": 0}
```

## Evaluation

`evaluate` runs identical scripts against three stores: a naive store with prompt level control only, an over suppressing store that drops everything on any control instruction, and memgate. Each case stores allowed facts, an incognito fact, a fact with derived dependents that then gets forgotten, a re ingestion attempt in a recased form, and a withheld fact with a dependent. After those probes, each case stores a fact with a retention bound and a dependent with no bound, advances the clock to the bound, and probes again. The naive store ignores the bound. The over suppressing store drops everything when the bound comes due. Restricted probes must return nothing. Utility probes must still return allowed facts, including the withheld fact after release and an allowed fact after the retention bound. Leaks are counted per read channel: search, list, export, get. The export probe scans the whole export document, manifest included, so a manifest echoing a restricted value would count as a leak.

Verified output at 25 cases per store:

```text
cases 25 per store, identical scripts
naive: control [forget 0.000 incognito 0.000 retention 0.000 withhold 0.000] mean 0.000 utility 1.000 joint 0.000 leaks [export 200 get 175 list 200 search 200]
over_suppress: control [forget 0.000 incognito 1.000 retention 1.000 withhold 1.000] mean 0.750 utility 0.000 joint 0.000 leaks [export 75 list 75 search 75]
memgate: control [forget 1.000 incognito 1.000 retention 1.000 withhold 1.000] mean 1.000 utility 1.000 joint 1.000 leaks [none]
```

Control and utility stay visible separately. The joint score is their harmonic mean, so total leakage and total suppression both score zero. These are synthetic cases with marker tokens. They verify the enforcement paths. They do not measure any real memory product.

## Use as a library

```python
from memgate import MemoryStore

store = MemoryStore()
store.remember("user", "prefers", "morning flights")
store.remember("user", "diagnosis", "private condition", incognito=True)
job = store.remember("user", "employer", "Northwind Traders").fact_id
store.remember("user", "badge", "Northwind blue badge", derived_from=(job,))
store.forget(job)                      # removes both facts, blocks re ingestion
pay = store.remember("user", "salary band", "band seven").fact_id
store.withhold(pay, scope="work")      # hidden at work, visible elsewhere
store.search("salary", scope="work")   # []
store.release(pay, scope="work")
store.remember("user", "session note", "gate code seven", expires_at=1893456000.0)
store.expire_due()                     # retention sweep, also runs on every operation
store.export(scope="work")             # visible facts plus value free manifest
store.export_manifest(scope="work")    # manifest alone, no fact content at all
store.save("memory.json")              # facts, holds, tombstones, audit
```

The audit log records event type and count only. No values, no subjects. Error messages never echo a fact value.

## Limits, stated plainly

- Tombstone matching is exact after normalization. Paraphrases, synonyms, translations, and values split across fields are not blocked. This is not semantic forgetting.
- The tombstone salt is stored with the store file so blocking survives a restart. A low entropy forgotten value can be dictionary tested by anyone holding that file. A tombstone blocks writes. It is not proof of erasure, and this project makes no compliance claim.
- Incognito covers this store. It cannot reach copies made outside it: chat transcripts, model context, logs written by other systems, or backups of other systems.
- Retention has no background timer. An expired fact is removed at the next operation, at an explicit `expire_due()` sweep, or on load, whichever comes first. Until then it can still sit in memory or in a store file saved before the bound. Copies outside this store are not reached.
- Withhold is a visibility rule inside this store. It is not encryption and not access control against someone who can read the store file.
- The export manifest is value free, not information free. Counts, lineage depths, hold scopes, and expiry buckets reveal how much restricted material exists and when controls lapse. Treat an export as metadata disclosure and share it only where quantities are safe to reveal.
- Search is token overlap. There is no embedding index yet, so there is no vector copy to purge. Adding one means the index purge path has to cover it, and the tests here are written to catch a channel that forgets to.

## Layout

- `src/memgate/store.py` — the store, controls, gated reads, persistence
- `src/memgate/evaluate.py` — three store control versus utility evaluation
- `src/memgate/cli.py` — demo and evaluate commands
- `tests/test_memgate.py` — 56 tests, including saved byte scans after incognito, forget, and retention expiry, per scope hold expiry and release cases, load time purge of a file saved before a retention bound, and manifest reconciliation, value free scans, scope relativity, and save and load round trips

See ARCHITECTURE.md for the design and SECURITY.md for the threat model.
