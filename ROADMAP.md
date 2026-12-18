# Roadmap

Done: incognito, forget with lineage cascade and tombstones, scoped withhold with expiry, retention expiry with lineage cascade and load time purge, gated reads, JSON persistence, audit log, three store evaluation, value free export manifest with control state counts, lineage depth histogram, hold scopes, and expiry buckets.

Next, in order:

1. Embedding index with a purge path covered by the same leak probes.
2. Delete verification report: after a forget, re-probe every channel and emit a signed summary of counts.
3. Per subject keys so one subject can be crypto shredded without touching others.
4. Import path that runs tombstone checks on bulk restore.
5. Paraphrase probes in the evaluation, reported as a known gap metric instead of hidden.
