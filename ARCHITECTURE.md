# Architecture

## Problem

Agent memory systems optimize retention. User control is usually a prompt instruction, and a prompt instruction has no enforcement point. A restricted fact can return through retrieval, through a summary derived from it, through an export, or through re ingestion in a later session.

## Design

One store owns every copy: fact rows, the token index, holds, tombstones, and the audit log. Reads leave through five gated paths (search, get, list, count, export) that share one visibility function. There is no second read path to forget to gate.

Facts carry `derived_from` lineage. Forget and withhold both operate on the transitive dependent closure of the named fact, so a summary cannot outlive its source. A multi-parent dependent is removed when any parent is forgotten. That is the safe direction: the dependent may encode either parent.

Forget removes rows and index entries, then writes a tombstone per removed value: an HMAC of the normalized value under a per store salt. Normalization folds Unicode form, case, diacritics, punctuation, and whitespace. Re ingestion of a matching value fails with a value free error.

Withhold stores one hold entry per scope on a fact, where the empty scope means every scope, and each entry carries its own optional expiry. Expiry is never shared across scopes: a timed work hold cannot expire an indefinite home hold, re withholding a scope replaces its entry so a past expiry cannot linger, and releasing a named scope leaves an every scope hold in place. A past or non finite expiry is rejected at write time. Visibility is computed at read time from holds plus lineage, so release and expiry need no cache invalidation. The clock is injectable for boundary tests. Saved files written with the older shared expiry shape migrate on load, and a malformed hold is rejected rather than guessed at.

Retention stores an optional `expires_at` bound on a fact. There is no background timer. A purge runs at the start of every public operation and on load: due facts plus their transitive dependent closure are removed from rows, index, and holds before anything is read, written, or saved. `expire_due()` exposes the same sweep for a caller running it on a schedule. A dependent with a later bound or no bound still goes with its parent, and a child expiring first leaves its parent in place. Expiry writes no tombstone, so the value can be remembered again. Files saved before retention have no bound field and load as unbounded, which is what those facts were stored under. A present but malformed bound is rejected rather than guessed at, because guessing no bound would keep a fact past its limit.

Incognito writes nothing. The receipt says so. Because no parent row exists, a derived fact cannot reference it.

All operations hold one reentrant lock. Concurrent writers and a concurrent forget stay consistent, and a test covers that.

Persistence is one JSON file: facts with their retention bounds, holds, tombstones, salt, audit. Export is a separate, narrower document: visible facts plus a value free manifest. The manifest is built under the same lock, after the retention purge, from the same hidden set the facts list uses, so the two halves cannot disagree about visibility. It reports counts by control state (withheld split into directly held and hidden through lineage, plus visible here but held in another scope), a lineage depth histogram and retention expiry buckets split visible and withheld, active hold scopes with their next expiry, the tombstone count, and lifetime forgotten, expired, and incognito totals read from the audit counts. Lineage depth is the longest `derived_from` chain, computed to a fixpoint so a hand edited file with a missing parent or a cycle resolves instead of looping. `export_manifest` returns the manifest alone for an auditor who should not receive even the visible facts. The facts list shape is unchanged, so existing export readers keep working. No subject, predicate, value, tag, fact id, tombstone hash, or salt crosses in the manifest. Hold scope names and quantities do, which makes an export a metadata disclosure even though it is value free.

## Failure modes considered

- Derived copies surviving forget: handled by lineage closure, tested transitively and with multi-parent facts.
- Index copies surviving forget: index entries are removed with the row, and search probes run in the evaluation.
- Re ingestion after forget: tombstones, tested across normalization variants and across a restart.
- Side door reads: count, export, and get by id apply the same visibility rule, and hidden versus missing returns the same result.
- Hold lifecycle leaks: per scope entries keep expiries separate, scoped release cannot clear an every scope hold, and each case has a regression test that failed against the shared expiry model.
- Expired facts resurrected by a restart or a save: purge runs on load and before save, and tests scan saved bytes and load a file after its bound.
- Retention confused with forget: expiry writes no tombstone and re ingestion is tested as allowed, while forget blocks it.
- Over suppression scoring as control: the evaluation reports utility separately and uses a harmonic joint score.
- Value leakage through errors or audit: messages and audit entries carry no values, and tests scan saved bytes.
- Audit manifest leaking restricted content: the manifest carries counts, depths, buckets, and scope names only, the evaluation export probe scans the whole export document including the manifest, and tests scan manifest JSON for withheld, forgotten, incognito, and expired markers plus fact ids and salt. The residual risk is quantity disclosure, stated in the README.

## Known gaps

Paraphrase level leakage, split values, external copies, and dictionary testing of low entropy tombstones are documented in the README. An embedding index, per user keys, and a delete verification report are on the roadmap.
