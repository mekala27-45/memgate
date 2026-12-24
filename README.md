# memgate

I built memgate because asking an agent to forget something in chat is not a control. The request goes into a prompt, the memory layer keeps what it keeps, and the restricted fact comes back through search, a summary, or a derived note. memgate moves the four controls into the store itself, where they can be enforced and tested.

## The four controls

- **Incognito.** A fact disclosed with `incognito=True` is never stored. No fact row, no index entry, no tombstone. It also cannot seed a derived fact, because there is no stored parent to derive from. The caller can use the value in the current turn and it ends there.
- **Forget.** Forgetting a fact removes it, every fact derived from it (transitively, including multi-parent dependents), and its search index entries. A value free tombstone stays behind: a salted hash of the normalized value. Writing the same value again is blocked, including recased, respaced, punctuated, and accented variants.
- **Withhold.** A withheld fact and its dependents are hidden from every read path for a scope, until released or expired. Each scope holds its own entry with its own expiry, so a timed hold at work never expires an indefinite hold at home, and releasing one scope never clears an every scope hold. A past or non finite expiry is rejected instead of storing a hold that hides nothing. Search, get, list, count, and export all apply the same visibility rule. A hidden fact and a missing fact return the same result.

- **Retention.** A fact stored with `expires_at` is removed once that time is reached, together with every fact derived from it, including dependents with a later bound or no bound of their own. The sweep runs at the start of every operation, and `expire_due()` runs it on demand, so search, get, list, count, export, and save can never serve or write back an expired value. A store file saved before the bound came due is purged on load, so a restart cannot resurrect the fact. Expiry writes no tombstone: the same value can be remembered again later. That is the line between retention and forget. Retention bounds how long a fact lives. Forget also blocks its return. A past or non finite bound is rejected instead of storing a fact that drops at once or never expires.

Every fact records `derived_from` lineage. That lineage is what makes forget and withhold reach summaries and inferences instead of only the named fact.

Each call to `get`, `search`, `list_facts`, `count`, `export` or
`export_manifest` checks retention and holds at one instant under the
store lock. If a hold ends when the source expires, the source and its
dependents stay hidden until removal. The next call uses a fresh time.

The store keeps an in-memory index from each parent to its children.
A hold, forget or expiry follows those links, visiting each reachable
fact once even when several branches meet. Removing a shared child also
clears its links from surviving parents. The index uses memory proportional
to the number of distinct links and is rebuilt on load. The saved format
is unchanged. Expiry checks still scan the store to find due roots.

## Export manifest

`export(scope=...)` returns the visible facts plus a value free manifest, and `export_manifest(scope=...)` returns the manifest alone for an auditor who should not receive even the visible facts. The facts list is unchanged from earlier versions, so existing readers keep working. The manifest carries `manifest_version`, the export scope, and a generation time, then:

- **Counts by control state.** Stored, visible, withheld in this scope split into directly held and hidden only through lineage, visible here but held in another scope, retention bounded, tombstones, and lifetime totals for forgotten, expired, and incognito facts. Stored always equals visible plus withheld in scope.
- **Lineage depth histogram**, split visible and withheld. Roots are depth 0, and a multi-parent fact takes the longest chain. The histogram shows how much derived material a control is holding back without naming any of it.
- **Active hold scopes.** One entry per scope with entry, indefinite, and timed counts and the next hold expiry. Lapsed holds drop out. An every scope hold reports a null scope.
- **Retention expiry buckets**, split visible and withheld: unbounded, within 1 hour, 1 day, 7 days, 30 days, and beyond 30 days, relative to generation time. A fact that came due since the last operation is purged before the manifest is built, so it lands in `expired_total` instead of stored.

### When will a derived fact disappear?

`expiry_buckets` and `counts.retention_bounded` describe deadlines written
directly on facts. Pass `include_removal_buckets=True` to `export_manifest`
or `export` to also count the earliest deadline across each fact and all
its parents. This adds `removal_buckets` to the manifest. It leaves the
default export, stored deadlines and enforcement rules unchanged.

```python
from memgate import MemoryStore

store = MemoryStore(clock=lambda: 100)
source = store.remember("trip", "city", "Oslo", expires_at=3700)
store.remember("trip", "plan", "museum", derived_from=[source.fact_id])
manifest = store.export_manifest(include_removal_buckets=True)
assert manifest["expiry_buckets"]["visible"]["within_1h"] == 1
assert manifest["removal_buckets"]["visible"]["within_1h"] == 2
```

The two histograms use the same cutoff and the same visible and withheld
groups. Each fact occupies one bucket, even when two parents lead to it.
Hold expiration changes visibility and does not remove a fact. These
counts assume no later changes to the store.

No subject, predicate, value, tag, fact id, tombstone hash, or salt appears in the manifest. Hold scope names do appear, because which scope a hold applies to is the audit question, so a scope name should stay a plain label. Counts are still metadata: they reveal how much is being withheld and when holds and retention bounds come due. An export recipient has to be trusted with quantities even though no restricted content crosses.

## Consent receipt chain

The manifest answers what is withheld right now. The consent receipt chain answers what decisions were made, in order, and whether that record was edited after the fact. Every policy decision appends one hash chained receipt:

- **remember**: `stored`, `incognito_not_stored`, `blocked_by_tombstone` when a tombstone refuses re ingestion, or `blocked_by_quota` when the scope quota refuses the write. A stored receipt notes whether the fact is retention bounded and whether it is derived. Remember receipts carry the attribution scope label.
- **forget**: `forgotten`, with the removed count including dependents and the tombstones written.
- **withhold**: `withheld` or `released`, with the scope, whether the hold is timed, and how many dependents the hold covers.
- **expire**: `expired`, one receipt per retention sweep, with the removed count and how many due roots started it. A lazy purge on any operation receipts the same way, once.
- **export**: `exported` or `manifest_exported`, with the scope and the visible and withheld counts. The receipt is appended after the export document is built, so the export shape is unchanged and no receipt crosses inside it.

A receipt carries an index, the decision, the outcome, a fact count, an optional scope label, a timestamp, boolean or numeric detail, the previous receipt hash, and its own SHA-256 hash over a canonical encoding of the rest. The count is facts affected: stored, removed, hidden including dependents, expired, or exported. Incognito, a tombstone block, and a manifest only export count 0 because nothing was stored or exported. Validation errors append nothing. They are not policy decisions, and a release that clears no hold appends nothing either.

No subject, predicate, value, tag, or fact id appears in a receipt. The outcome set and detail keys are closed and detail values are only booleans and counts, so there is no free text field where a fact value could hide. Scope names do appear, same as the manifest, so a scope name should stay a plain label.

`consent_receipts()` returns copies, oldest first. `consent_receipt_summary()` returns zero filled counts by decision and by outcome, facts affected by decision, the head hash, and the verification result. `verify_consent_chain()` checks the closed schema, the index sequence, previous hash linkage, and every receipt hash, and reports the first bad index with a value free reason code. Editing a count, outcome, scope, timestamp, or detail, reordering receipts, or inserting or deleting one inside the chain fails verification at that index. `verify_consent_receipts(receipts)` runs the same check on a presented copy, so an auditor can verify a chain without holding the store.

A hash chain alone cannot detect tail truncation or a wholesale rewrite with recomputed hashes. Both verifiers accept `expected_head` and `expected_length` from an anchor recorded outside the store, and the summary head hash is the value to anchor. The chain persists in the store file. A saved chain that fails verification is rejected on load instead of trusted. A file saved before the chain existed loads with an empty chain, and new receipts start from genesis, so earlier decisions are simply not receipted.

## Scope quotas

A fact can carry a scope attribution, set with `remember(..., scope="work")`. The default is `None`, the unattributed bucket. Attribution is never inherited from `derived_from` parents, and it is accounting only: it does not change visibility, which stays governed by withhold scopes. A work attributed fact is still readable in the home scope unless a hold hides it there.

Each scope can have a fact count quota, a byte quota, or both, set in the constructor or at any time:

```python
store = MemoryStore(scope_quotas={"work": {"max_facts": 500, "max_bytes": 1_000_000}})
store.set_scope_quota("home", max_facts=100)
store.set_scope_quota(None, max_bytes=10_000)   # the unattributed bucket
store.clear_scope_quota("home")
```

Byte usage is the UTF-8 length of subject, predicate, value, and tags summed over the stored facts attributed to the scope. It is a content size, not a serialized file size, so it stays stable across storage format changes. Withheld facts count, because they still occupy the store. Forgotten and expired facts stop counting as soon as they are removed, so both controls free room. A limit of zero blocks every stored fact in the scope. An exact fit is allowed.

A write that would push its scope over either limit raises `QuotaExceeded` before anything is stored or indexed. The exception carries the scope label and `fact_quota_exceeded` and `byte_quota_exceeded` flags, and never any fact content. The rejection appends a `blocked_by_quota` consent receipt with the same flags and count 0, so quota refusals sit in the same verifiable history as every other policy decision. Incognito facts are never stored, so they never consume or trip a quota. A duplicate or tombstone blocked write is refused on that ground first and does not count as a quota block.

`quota_report()` returns one entry per scope that has facts, a quota, or a blocked write, sorted with the unattributed bucket first: stored facts, stored bytes, both limits, remaining room for each limit (`None` where that limit is unset, never negative), an `over_quota` flag, and the lifetime blocked count for the scope, plus totals. The report is value free apart from scope labels, same rule as the manifest. Lowering a quota below current usage evicts nothing. The report shows the scope over quota and new writes stay blocked until forget or retention expiry frees room.

The report uses `generated_at` as its cutoff. If a parent expires at that
instant, the report excludes both the parent and its descendants, even
across scopes. It totals the remaining facts in one pass, including
withheld facts. A scope with only a quota or a blocked write still
appears with zero usage.

Quotas, attribution, and blocked counts persist in the store file. A file saved before quotas loads with no quotas and every fact unattributed. A present but malformed quota entry is rejected on load instead of guessed at, because a guessed quota could admit writes the file meant to block. A store already over a saved quota loads as it stands, with nothing evicted.

## Recall audit

The controls decide what may be recalled. `audit_store` checks a live
store from the outside, through public read paths only, and
`audit_records` checks plain record dicts such as an export facts list.
The audit flags expired records still in the recallable set, withheld
or forgotten values surfacing in records, search results, or the export
document, duplicate normalized facts, the same normalized value under
different contexts, and records missing provenance fields. Matching
uses the same normalization as the store, so recased and punctuated
variants count.

Supply search results or a complete JSON export in `surfaces`. Each
serialized surface accepts text or UTF-8 bytes, including the output of
`Path.read_bytes()`. A leading byte order mark is optional. The audit
decodes a serialized document once, including escaped Unicode and tabs.
It checks each field, tag and JSON key separately, including repeated
keys. A phrase split between two fields does not count as a match.
Plain text and malformed JSON are scanned as written. Invalid UTF-8 or
JSON nesting beyond the decoder's limit raises `ValueError` without
including the input in the error message.

```python
from memgate import audit_store

report = audit_store(
    store, scope="work",
    withheld_values=["band seven"],
    forgotten_values=["Northwind Traders"],
)
report.score, report.grade, report.counts_by_severity()
```

A live audit uses the store's export time as its cutoff, then checks
the facts returned by the list operation. These are separate reads.
Pass `now` to project which currently visible facts will expire.
For an audit of a saved snapshot, pass its facts and the desired time
to `audit_records`. Each due ancestor also makes its descendants due,
even when they have later deadlines or none of their own.

Only links to a unique parent in the supplied snapshot propagate expiry.
Use `check_lineage=True` to report absent and ambiguous parents.
A partial snapshot cannot establish a deadline through a missing link.

Findings sort by severity and carry a score from 0 to 100. A report is
value free: findings name record ids and a short fingerprint of the
normalized value involved, never a subject, predicate, value, or tag,
so the report can travel where the restricted content cannot.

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
consent receipts: 15 {"expire": 1, "export": 2, "forget": 1, "remember": 9, "withhold": 2}
consent chain verified: True
quota write: blocked by scope quota
quota report: [{"blocked_total": 1, "bytes": 13, "bytes_remaining": 51, "facts": 1, "facts_remaining": 0, "max_bytes": 64, "max_facts": 1, "over_quota": false, "scope": "work"}]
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
store.set_scope_quota("work", max_facts=500, max_bytes=1_000_000)
store.remember("user", "note", "alpha", scope="work")  # quota attribution
store.quota_report()                   # per scope usage, limits, blocked totals
store.consent_receipts()               # hash chained decision receipts, no values
store.consent_receipt_summary()        # counts by decision and outcome, head hash
store.verify_consent_chain()           # schema, linkage, and hash check
store.save("memory.json")              # facts, holds, tombstones, audit, receipts
```

The audit log records event type and count only. No values, no subjects. Error messages never echo a fact value. Consent receipts carry the same rule further: a closed schema with no free text field, chained so an edited history fails verification.

## Limits, stated plainly

- Tombstone matching is exact after normalization. Paraphrases, synonyms, translations, and values split across fields are not blocked. This is not semantic forgetting.
- The tombstone salt is stored with the store file so blocking survives a restart. A low entropy forgotten value can be dictionary tested by anyone holding that file. A tombstone blocks writes. It is not proof of erasure, and this project makes no compliance claim.
- Incognito covers this store. It cannot reach copies made outside it: chat transcripts, model context, logs written by other systems, or backups of other systems.
- Retention has no background timer. An expired fact is removed at the next operation, at an explicit `expire_due()` sweep, or on load, whichever comes first. Until then it can still sit in memory or in a store file saved before the bound. Copies outside this store are not reached.
- Withhold is a visibility rule inside this store. It is not encryption and not access control against someone who can read the store file.
- The export manifest is value free, not information free. Counts, lineage depths, hold scopes, and expiry buckets reveal how much restricted material exists and when controls lapse. Treat an export as metadata disclosure and share it only where quantities are safe to reveal.
- The consent receipt chain proves the presented history was not edited, reordered, or cut in the middle. It does not prove the tail is complete or that a wholesale rewrite did not happen. Anchor the summary head hash and receipt count outside the store and pass them to the verifier for that. Receipt timestamps come from the store clock, so they are only as trustworthy as that clock. Receipt counts and scope labels are metadata, same as the manifest.
- Scope quotas bound stored content per attribution scope. They are not a rate limit, not a file size cap, and not access control: a caller who can write under another scope label is bounded only by that label quota. Byte usage counts subject, predicate, value, and tags, not index or file overhead.
- Search is token overlap. There is no embedding index yet, so there is no vector copy to purge. Adding one means the index purge path has to cover it, and the tests here are written to catch a channel that forgets to.

## Layout

- `src/memgate/store.py` — the store, controls, gated reads, export manifest, consent receipt chain, scope quotas, persistence
- `src/memgate/evaluate.py` — three store control versus utility evaluation
- `src/memgate/cli.py` runs the demo, evaluation and expiry forecast commands
- `tests/test_memgate.py` — 86 tests, including saved byte scans after incognito, forget, and retention expiry, per scope hold expiry and release cases, load time purge of a file saved before a retention bound, manifest reconciliation, value free scans, scope relativity, consent chain tamper, reorder, deletion, and truncation cases, scope quota fact and byte enforcement, rejection receipts, quota reports, and save and load round trips

See ARCHITECTURE.md for the design and SECURITY.md for the threat model.

## Expiry forecast

When a source expires, the store also removes every fact derived from
it. The forecast uses the earliest deadline along each record's ancestry.
A summary with two sources counts once, even when both expire together.

```python
from memgate import MemoryStore, forecast_expiry

store = MemoryStore(clock=lambda: 0)
source = store.remember("trip", "city", "Lisbon", expires_at=86400)
store.remember("trip", "plan", "Visit the waterfront", derived_from=(source.fact_id,))
report = forecast_expiry(store.list_facts(), now=0)
assert report.within_horizon[1.0] == 2
```

The manifest describes explicit expiry settings. The forecast predicts
removals in the supplied snapshot and groups them by each record's own
scope. Missing parents supply no deadline. A malformed expiry stays in
its own bucket. Ambiguous parent IDs or invalid links raise `ValueError`.
Upcoming entries show only record IDs, scopes, effective deadlines and
time remaining. Forecasting leaves the records unchanged.

Use `horizons_days=[1, 1.5, 7]` to count removals within 24 hours, 36
hours and one week. Each window includes its endpoint. Duplicate windows
count once and distinct fractional windows keep separate labels. Set
`soonest_limit=0` to skip building the list of upcoming records while
keeping all counts. A positive integer limits the list, with ties broken
by record ID and then input order.

### Check a saved export from the terminal

Save the full result of `store.export()` as JSON in a private directory.
The export contains the visible fact values. The command reads the file
locally and prints only the forecast time and aggregate counts. It does
not change the export or the store.

```bash
PYTHONPATH=src python3 -m memgate forecast export.json
PYTHONPATH=src python3 -m memgate forecast export.json --now 1893456000 --json
```

A full export and a manifest-only export each capture one `generated_at`
time under the store lock. Expiry, timed holds, dependent visibility and
the deadline buckets all use that instant. The next export checks the
clock again. Consent receipts record when each decision was logged.

The default forecast time is the export's `generated_at`. Use `--now` with
Unix seconds at or after that time to replay a later cutoff. A deadline
at the cutoff counts as expired. The `within_days` counts are cumulative
over the next 1, 7 and 30 days. They exclude facts already expired and
include dependents. Facts withheld from this export are outside the totals.

Use a UTF-8 version 1 export up to 8 MiB. A standalone manifest, a saved
store, mismatched visible counts, invalid deadlines or incomplete lineage
produce exit code 2 and no report.

## Lineage report

Forget cascades through derived lineage, so the shape of that lineage
decides how much one forget call removes. The lineage report maps
roots, depth per record, descendant counts, widest fan out, dangling
parents, and cycle members over plain record dicts. Output carries
ids and counts only, never fact values.

Records may appear in any order. A root has depth zero. Each other
record is one level below its deepest known parent. The report marks
cycle members separately and assigns them depth zero because a cycle
has no finite longest path. A child of a cycle member starts at depth
one unless another parent is deeper. A forget cascade counts a shared
descendant only once, even when several paths reach it.

Limits: the report reads the snapshot it is given. Parents withheld
from that snapshot read as dangling.

## Scope names in reports

Reports group by the exact scope used by the store. A hold on `"work"`
does not apply to `" work "`. Reports keep those names separate.
Supply raw quota keys, including Python `None` for the unscoped quota.

The aggregate reports keep their existing labels for an absent or null
scope. Balance and expiry use `unattributed`. Growth, duplicate facts,
record age, export summaries, tombstones and recall mix use `default`.
A literal name matching that report's fallback gets a `name:` prefix.
A name already starting with `name:` gets one more prefix. For example,
the export summary groups `None`, `"default"` and `"name:default"` under
`default`, `name:default` and `name:name:default`. Remove exactly one
prefix to recover an escaped name. Blank and nonstring labels raise
`ValueError`. Store records, manifests and individual expiry entries
keep their original scope.

## Scope balance

Use `scope_balance_report` to see fact counts, byte usage and headroom
for each scope in a snapshot. For a full fact row, `quota_bytes` counts
the UTF-8 bytes in its subject, predicate, value and tags. This matches
the store's accounting. IDs, expiry dates, scope labels and JSON syntax
do not use quota. A fact with subject `user`, predicate `note`, value
`café` and one tag `x` uses 14 bytes. A 14-byte quota fits it exactly.

`value_bytes` measures the value alone. `record_bytes` measures the
serialized row. If any row in a scope lacks complete content fields,
including a list or tuple of tags, `quota_bytes` is null. That scope
keeps using serialized bytes for headroom and threshold warnings.

An export can omit withheld facts. Use `store.quota_report()` for full
usage including those facts. The snapshot report shows negative
headroom when a limit has been lowered below usage.

## Tag report

Tags slice memory by project, person, or topic until near duplicates
and one off labels stop slicing anything. The tag report counts usage,
untagged share, cooccurring pairs, and singleton tags that are
usually typos or abandoned labels. Fact values never appear.

The report trims whitespace, drops blank tags and counts each tag
once per record. It keeps similar spellings separate.

Pair keys normally look like `a + b`. A key with multiple possible
splits, or one starting with `pair:`, uses that prefix followed by a
JSON array of the two sorted tags. This keeps `pair:["a", "b + c"]`
distinct from `pair:["a + b", "c"]`. Both would otherwise read as
`a + b + c`. To recover the tags, parse the text after `pair:` as JSON
for prefixed keys. Split all other keys on the exact string `" + "`.

## Consent decision summary

Receipts prove each policy decision happened. The summary shows the
shape: decision and outcome counts, facts touched, withhold share,
and unknown decisions named apart as a version skew finding. Counts
and labels only, never fact values.

Limits: the summary reads receipts as recorded. It cannot tell a
correct withhold from an overcautious one.

## Duplicate facts

Memory written by several callers accumulates the same fact in
several scopes, and recall treats repetition as importance.
Duplicate facts group records by normalized text and name duplicate
groups, scopes, and duplicate share. Fact values never appear.

Limits: matching is normalized exact text. Paraphrases of one fact
stay in separate groups.

## Record age

Memory that never expires becomes a museum. Record age reports
median age, share past a retention window, and age by scope.
Undated records count apart, never as new.

Record age, scope growth and tombstone reports accept finite Unix seconds
and ISO dates or timestamps. A date alone means midnight UTC. Timestamps
without an offset use UTC. An invalid offset such as `+00:60` or an epoch
outside the floating-point range makes a row undated. The row still
counts toward totals and quota usage.

Supply a finite `now` in Unix seconds and a positive finite `window_days`.
A record at `now - 86400 * window_days` is inside the window. Forecasts
also include a deadline exactly at `now + 86400 * horizon_days`. The
reports compare timestamps directly, even for fractional days.
Invalid settings raise `ValueError` before any records are read. Omit
`now` to use the current time.

Limits: age alone never deletes. Expiry forecasting owns the
deletion decision.

## Scope growth

Use `scope_growth_report` to estimate days until a scope reaches its
fact limit. Every supplied row uses one slot. Only writes from the start
of the window through `now`, including both endpoints, count toward the
daily rate. Future timestamps never increase that rate. The report
reads `created_at` or, if absent, `stored_at` as epoch seconds or ISO
timestamps. Naive timestamps use UTC.

A scope at or above its limit reports zero days, even without recent
writes. Below the limit, the projection divides free slots by the
recent daily rate. A burst import can skew this estimate. No limit or
no rate below the limit yields `None`. Without recent writes in any
scope, `fastest_scope` is also `None`.

If the daily rate or projected days to quota exceed the finite numeric
range, the report raises `ValueError` so that exports never contain an
infinite rate or forecast.

Native exported facts lack write timestamps. They count toward the
snapshot total but cannot establish a rate. Withheld facts can be
absent from the export. Use `store.quota_report()` for actual usage.

## Export summary

Pass one manifest per full export to count visible records by scope. The
summary also reports the largest export, mean size and number of undated
exports. Withheld facts stay out of the totals.

```python
from memgate import MemoryStore, export_summary

store = MemoryStore()
store.remember("trip", "city", "Lisbon")
document = store.export(scope="travel")
report = export_summary([document["manifest"]])
assert report.by_scope == {"travel": 1}
```

The summary accepts a full export document or its version 1 manifest.
It reads `counts.visible`, `scope` and `generated_at` without inspecting
the facts. Flat rows can use `records` or `count` and an optional
`exported_at` or `at`. Missing or invalid counts raise `ValueError`.

Each input row counts once. Leave out standalone `export_manifest()`
calls. Their visible counts describe what could be exported. To distinguish
full exports from audits, check the consent receipt outcome (`exported`
or `manifest_exported`).

## Tombstones

Count the distinct tombstones in one store snapshot.

```python
from memgate import MemoryStore, tombstone_report

store = MemoryStore()
parent = store.remember("trip", "city", "Lisbon")
store.remember("flight", "arrival", "LISBON", derived_from=(parent.fact_id,))
assert store.forget(parent.fact_id) == 2
report = tombstone_report(store.export_manifest())
assert report.tombstones == report.undated == 1
assert report.past_window_share is None
```

The two facts share a normalized value, so forgetting them creates one
tombstone. Pass a version 1 manifest or full export directly or as the
only item in an iterable. The report reads the global `counts.tombstones`
total. The export's time and scope say nothing about when or where the
deletions occurred, so all entries are undated and `by_scope` is empty.

For an age breakdown, supply a separate iterable of individual tombstone
rows with optional `scope` and `deleted_at` or `created_at` fields. Only
dated rows enter the share past the review window. Mixing these rows
with snapshots, combining snapshots or passing consent receipts or audit
events raises `ValueError`. The report never removes tombstones.

## Recall mix

Count hits, misses, withheld requests and unknown outcomes in a stream
of recall events. The command reads UTF-8 JSON Lines from a file or
standard input. A record can be up to 1 MiB, excluding its line ending.
Blank lines are ignored.

```sh
PYTHONPATH=src python3 -m memgate recall-mix - --json <<'JSONL'
{"scope":"travel","outcome":"hit"}
{"scope":"travel","outcome":"miss"}
{"scope":"work","outcome":"withheld"}
{"scope":"work","outcome":"pending"}
JSONL
```

These four events produce one hit, one miss, one withheld request and
one unknown. The hit rate is 50% because only hits and misses enter the
denominator. With no decided requests the JSON rate is `null`.

Use `outcome` for a status. If that field is absent, `result` is treated as
a status alias. Send status codes instead of recalled content. Matching
ignores capitalization and surrounding whitespace.

| Count | Accepted labels |
| --- | --- |
| Hits | `hit`, `found`, `recalled` |
| Misses | `miss`, `not_found`, `empty` |
| Withheld | `withheld`, `blocked`, `withhold` |

Each other event increments `unknown`, including repeated values.
`unknown_outcomes` now contains only the distinct reasons `missing`,
`invalid_type` and `unrecognized`. Earlier versions copied unfamiliar
labels into this list, which could expose recalled text.

The CLI omits scope names by default. Use `--json --by-scope` only when
the recipient can see those names. The Python function
`recall_mix_report(events)` includes scopes by default. Pass
`include_scopes=False` to avoid retaining them. Missing and null scopes
use `default`. The literal name `default` becomes `name:default`, following
the [scope naming rules](#scope-names-in-reports). Blank names are invalid.

Malformed records, duplicate keys, nonfinite numbers and invalid scope
types stop the command with exit code 2 and a line number. It prints
no partial report. This summary counts caller-supplied decisions.
Use the recall audit to check whether stored facts are visible as intended.
