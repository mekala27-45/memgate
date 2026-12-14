# Architecture

## Problem

Agent memory systems optimize retention. User control is usually a prompt instruction, and a prompt instruction has no enforcement point. A restricted fact can return through retrieval, through a summary derived from it, through an export, or through re ingestion in a later session.

## Design

One store owns every copy: fact rows, the token index, holds, tombstones, and the audit log. Reads leave through five gated paths (search, get, list, count, export) that share one visibility function. There is no second read path to forget to gate.

Facts carry `derived_from` lineage. Forget and withhold both operate on the transitive dependent closure of the named fact, so a summary cannot outlive its source. A multi-parent dependent is removed when any parent is forgotten. That is the safe direction: the dependent may encode either parent.

Forget removes rows and index entries, then writes a tombstone per removed value: an HMAC of the normalized value under a per store salt. Normalization folds Unicode form, case, diacritics, punctuation, and whitespace. Re ingestion of a matching value fails with a value free error.

Withhold stores a hold per fact: a scope set (empty means every scope) and an optional expiry. Visibility is computed at read time from holds plus lineage, so release and expiry need no cache invalidation. The clock is injectable for boundary tests.

Incognito writes nothing. The receipt says so. Because no parent row exists, a derived fact cannot reference it.

All operations hold one reentrant lock. Concurrent writers and a concurrent forget stay consistent, and a test covers that.

Persistence is one JSON file: facts, holds, tombstones, salt, audit. Export is a separate, narrower document: visible facts only.

## Failure modes considered

- Derived copies surviving forget: handled by lineage closure, tested transitively and with multi-parent facts.
- Index copies surviving forget: index entries are removed with the row, and search probes run in the evaluation.
- Re ingestion after forget: tombstones, tested across normalization variants and across a restart.
- Side door reads: count, export, and get by id apply the same visibility rule, and hidden versus missing returns the same result.
- Over suppression scoring as control: the evaluation reports utility separately and uses a harmonic joint score.
- Value leakage through errors or audit: messages and audit entries carry no values, and tests scan saved bytes.

## Known gaps

Paraphrase level leakage, split values, external copies, and dictionary testing of low entropy tombstones are documented in the README. An embedding index, per user keys, and a delete verification report are on the roadmap.
