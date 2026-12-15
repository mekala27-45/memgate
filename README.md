# memgate

I built memgate because asking an agent to forget something in chat is not a control. The request goes into a prompt, the memory layer keeps what it keeps, and the restricted fact comes back through search, a summary, or a derived note. memgate moves the three controls into the store itself, where they can be enforced and tested.

## The three controls

- **Incognito.** A fact disclosed with `incognito=True` is never stored. No fact row, no index entry, no tombstone. It also cannot seed a derived fact, because there is no stored parent to derive from. The caller can use the value in the current turn and it ends there.
- **Forget.** Forgetting a fact removes it, every fact derived from it (transitively, including multi-parent dependents), and its search index entries. A value free tombstone stays behind: a salted hash of the normalized value. Writing the same value again is blocked, including recased, respaced, punctuated, and accented variants.
- **Withhold.** A withheld fact and its dependents are hidden from every read path for a scope, until released or expired. Each scope holds its own entry with its own expiry, so a timed hold at work never expires an indefinite hold at home, and releasing one scope never clears an every scope hold. A past or non finite expiry is rejected instead of storing a hold that hides nothing. Search, get, list, count, and export all apply the same visibility rule. A hidden fact and a missing fact return the same result.

Every fact records `derived_from` lineage. That lineage is what makes forget and withhold reach summaries and inferences instead of only the named fact.

## Quick start

No dependencies. Python 3.11 or newer.

```bash
PYTHONPATH=src python3 -m memgate demo
PYTHONPATH=src python3 -m memgate evaluate
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Verified demo output:

```text
stored: 4
incognito search: []
forget removed: 2
employer search after forget: []
re ingestion: blocked by tombstone
salary in work scope: []
salary in home scope: 1
salary after release: 1
visible facts: ['morning flights', 'band seven']
```

## Evaluation

`evaluate` runs identical scripts against three stores: a naive store with prompt level control only, an over suppressing store that drops everything on any control instruction, and memgate. Each case stores allowed facts, an incognito fact, a fact with derived dependents that then gets forgotten, a re ingestion attempt in a recased form, and a withheld fact with a dependent. Restricted probes must return nothing. Utility probes must still return allowed facts, including the withheld fact after release. Leaks are counted per read channel: search, list, export, get.

Verified output at 25 cases per store:

```text
cases 25 per store, identical scripts
naive: control [forget 0.000 incognito 0.000 withhold 0.000] mean 0.000 utility 1.000 joint 0.000 leaks [export 150 get 125 list 150 search 150]
over_suppress: control [forget 0.000 incognito 1.000 withhold 1.000] mean 0.667 utility 0.000 joint 0.000 leaks [export 75 list 75 search 75]
memgate: control [forget 1.000 incognito 1.000 withhold 1.000] mean 1.000 utility 1.000 joint 1.000 leaks [none]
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
store.save("memory.json")              # facts, holds, tombstones, audit
```

The audit log records event type and count only. No values, no subjects. Error messages never echo a fact value.

## Limits, stated plainly

- Tombstone matching is exact after normalization. Paraphrases, synonyms, translations, and values split across fields are not blocked. This is not semantic forgetting.
- The tombstone salt is stored with the store file so blocking survives a restart. A low entropy forgotten value can be dictionary tested by anyone holding that file. A tombstone blocks writes. It is not proof of erasure, and this project makes no compliance claim.
- Incognito covers this store. It cannot reach copies made outside it: chat transcripts, model context, logs written by other systems, or backups of other systems.
- Withhold is a visibility rule inside this store. It is not encryption and not access control against someone who can read the store file.
- Search is token overlap. There is no embedding index yet, so there is no vector copy to purge. Adding one means the index purge path has to cover it, and the tests here are written to catch a channel that forgets to.

## Layout

- `src/memgate/store.py` — the store, controls, gated reads, persistence
- `src/memgate/evaluate.py` — three store control versus utility evaluation
- `src/memgate/cli.py` — demo and evaluate commands
- `tests/test_memgate.py` — 31 tests, including saved byte scans after incognito and forget and per scope hold expiry and release cases

See ARCHITECTURE.md for the design and SECURITY.md for the threat model.
