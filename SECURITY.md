# Security notes

memgate is a local library. It makes no compliance claim and is not a substitute for access control, encryption, or a deletion process across systems that hold copies.

What it does enforce, inside one store:

- Incognito facts are not persisted by this store and cannot seed derived facts.
- Forget removes a fact, its transitive dependents, and its index entries, and blocks re ingestion of the same normalized value.
- Withhold hides a fact and its dependents from search, get, list, count, and export for the held scope. Hold entries and expiries are per scope, a scoped release never clears an every scope hold, and a past or non finite expiry is rejected.
- A fact past its retention bound, and every fact derived from it, is removed before any read, write, save, or load completes. Expiry writes no tombstone, so it does not block the value being remembered again.
- Audit entries and error messages contain no fact values.

What it does not do:

- It cannot delete copies in transcripts, model context, other logs, backups, or other services.
- Tombstone matching is normalized exact matching, not semantic matching.
- The tombstone salt ships in the store file, so low entropy values can be dictionary tested by a file holder.
- Retention has no background timer. A store file saved before a bound came due still holds the value until the store next loads or saves it.
- Anyone who can read the store file can read every stored fact, withheld or not.

Report issues through GitHub issues on this repository. Do not include real personal data in a report. Synthetic examples only.
