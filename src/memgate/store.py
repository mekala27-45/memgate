"""Policy enforced memory store for agents.

Four user controls are enforced in the store, not in a prompt:

- incognito: a disclosed fact is never persisted and cannot seed a derived fact
- forget: a fact, every fact derived from it, and its index entries are removed,
  and a value free tombstone blocks re ingestion of the same normalized value
- withhold: a fact and its dependents are hidden from every gated read path
  for a scope until released or expired
- retention: a fact stored with an expiry is removed, with every fact derived
  from it, once that time is reached. Expiry writes no tombstone, so the same
  value can be remembered again later. That is the difference from forget:
  retention bounds how long a fact lives, forget also blocks its return

Read paths are search, get, list, count, and export. All of them apply the
same visibility rule, so a hidden fact cannot leak through a side door.

Export also carries a value free manifest: counts by control state, a
lineage depth histogram split by visibility, active hold scopes, retention
expiry buckets, and lifetime totals for forgotten, expired, and incognito
facts. The manifest lets a caller audit what was withheld or removed
without receiving any restricted subject, predicate, value, tag, or fact
id. Counts are still metadata. They reveal how much is being withheld, so
an export recipient has to be trusted with quantities even though no
restricted content crosses.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path


class MemgateError(Exception):
    """Base error. Messages never carry fact values."""


class BlockedByTombstone(MemgateError):
    """Raised when a write matches a forgotten value."""


class UnknownFact(MemgateError):
    """Raised when a referenced fact id does not exist."""


class DuplicateFact(MemgateError):
    """Raised when an identical fact already exists."""


def normalize(text: str) -> str:
    """Canonical form used for matching and tombstones.

    NFKC folding, case folding, diacritic stripping, punctuation removal, and
    whitespace collapsing. This catches recased, respaced, punctuated, and
    accented variants of the same value. It does not catch paraphrases,
    synonyms, translations, or values split across fields.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    decomposed = unicodedata.normalize("NFKD", folded)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^\w\s]", " ", stripped, flags=re.UNICODE)
    return " ".join(cleaned.split())


def tokens(text: str) -> set[str]:
    return set(normalize(text).split())


@dataclass
class Fact:
    id: str
    subject: str
    predicate: str
    value: str
    tags: tuple[str, ...] = ()
    derived_from: tuple[str, ...] = ()
    seq: int = 0
    expires_at: float | None = None

    def public(self) -> dict:
        return {
            "id": self.id,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value,
            "tags": list(self.tags),
            "derived_from": list(self.derived_from),
            "expires_at": self.expires_at,
        }


@dataclass
class Receipt:
    stored: bool
    fact_id: str | None
    reason: str


@dataclass
class Hold:
    """One entry per scope. The None key holds every scope.

    Each entry carries its own expiry, where None means indefinite. A timed
    hold in one scope must never expire an indefinite hold in another, so
    expiry is never shared across entries.
    """

    entries: dict[str | None, float | None] = field(default_factory=dict)

    def active(self, scope: str | None, now: float) -> bool:
        for held_scope, until in self.entries.items():
            if held_scope is not None and held_scope != scope:
                continue
            if until is not None and now >= until:
                continue
            return True
        return False


def _load_hold_entries(raw) -> dict[str | None, float | None]:
    """Read hold entries from a saved file.

    Current files store a list of scope and until pairs. Older files store
    one scope set with one shared expiry. The old shape migrates by giving
    each listed scope that expiry, and an empty scope set becomes the every
    scope entry. Anything else is rejected instead of guessed at, because a
    guessed hold can expose a fact the file meant to hide.
    """
    if isinstance(raw, list):
        entries: dict[str | None, float | None] = {}
        for item in raw:
            if not isinstance(item, dict) or set(item) != {"scope", "until"}:
                raise MemgateError("saved hold entry is malformed")
            scope, until = item["scope"], item["until"]
            if scope is not None and not isinstance(scope, str):
                raise MemgateError("saved hold scope is malformed")
            if until is not None and (
                not isinstance(until, (int, float)) or not math.isfinite(until)
            ):
                raise MemgateError("saved hold expiry is malformed")
            entries[scope] = until
        return entries
    if isinstance(raw, dict) and set(raw) == {"scopes", "until"}:
        scopes, until = raw["scopes"], raw["until"]
        if until is not None and (
            not isinstance(until, (int, float)) or not math.isfinite(until)
        ):
            raise MemgateError("saved hold expiry is malformed")
        if not scopes:
            return {None: until}
        return {scope: until for scope in scopes}
    raise MemgateError("saved hold is malformed")


class MemoryStore:
    """In memory store with optional JSON persistence.

    The tombstone salt lives with the store file so tombstones survive a
    restart. That keeps re ingestion blocking working, and it also means a
    low entropy forgotten value can be dictionary tested by anyone holding
    the file. Tombstones block writes. They are not proof of erasure.
    """

    def __init__(self, clock=time.time, salt: str | None = None):
        self._clock = clock
        self._salt = salt or secrets.token_hex(16)
        self._facts: dict[str, Fact] = {}
        self._holds: dict[str, Hold] = {}
        self._tombstones: set[str] = set()
        self._index: dict[str, set[str]] = {}
        self._audit: list[dict] = []
        self._seq = 0
        self._lock = threading.RLock()

    # -- internals ---------------------------------------------------------

    def _tombstone_key(self, value: str) -> str:
        return hmac.new(
            self._salt.encode(), normalize(value).encode(), hashlib.sha256
        ).hexdigest()

    def _log(self, event: str, count: int) -> None:
        self._audit.append({"event": event, "count": count, "at": self._clock()})

    def _index_add(self, fact: Fact) -> None:
        for tok in tokens(f"{fact.subject} {fact.predicate} {fact.value}"):
            self._index.setdefault(tok, set()).add(fact.id)

    def _index_remove(self, fact: Fact) -> None:
        for tok in tokens(f"{fact.subject} {fact.predicate} {fact.value}"):
            ids = self._index.get(tok)
            if ids:
                ids.discard(fact.id)
                if not ids:
                    del self._index[tok]

    def _dependents(self, root_ids: set[str]) -> set[str]:
        """Transitive closure of facts derived from any root, roots included."""
        result = set(root_ids)
        frontier = set(root_ids)
        while frontier:
            nxt = {
                f.id
                for f in self._facts.values()
                if f.id not in result and frontier.intersection(f.derived_from)
            }
            result |= nxt
            frontier = nxt
        return result

    def _hidden_ids(self, scope: str | None) -> set[str]:
        now = self._clock()
        roots = {
            fact_id
            for fact_id, hold in self._holds.items()
            if fact_id in self._facts and hold.active(scope, now)
        }
        return self._dependents(roots) if roots else set()

    def _visible(self, scope: str | None) -> list[Fact]:
        hidden = self._hidden_ids(scope)
        return [f for f in sorted(self._facts.values(), key=lambda f: f.seq)
                if f.id not in hidden]

    def _purge_expired(self) -> int:
        """Remove every due fact and its dependents. Returns removed count.

        Runs at the start of every public operation, so no read channel can
        serve a fact past its retention bound and a save after the bound
        never writes the expired value back to disk. There is no background
        timer: between operations an expired fact may still sit in memory
        or in an older saved file, and the next operation removes it before
        anything is read or written. No tombstone is written.
        """
        now = self._clock()
        roots = {
            f.id for f in self._facts.values()
            if f.expires_at is not None and now >= f.expires_at
        }
        if not roots:
            return 0
        removed = self._dependents(roots)
        for rid in removed:
            fact = self._facts.pop(rid)
            self._index_remove(fact)
            self._holds.pop(rid, None)
        self._log("expire", len(removed))
        return len(removed)

    def expire_due(self) -> int:
        """Run the retention sweep now. Returns the removed count.

        For a caller that wants expiry enforced on a schedule instead of
        waiting for the next read or write.
        """
        with self._lock:
            return self._purge_expired()

    # -- writes ------------------------------------------------------------

    def remember(
        self,
        subject: str,
        predicate: str,
        value: str,
        tags: tuple[str, ...] = (),
        derived_from: tuple[str, ...] = (),
        incognito: bool = False,
        expires_at: float | None = None,
    ) -> Receipt:
        with self._lock:
            self._purge_expired()
            if not subject.strip() or not predicate.strip() or not value.strip():
                raise MemgateError("subject, predicate, and value are required")
            if expires_at is not None and (
                not isinstance(expires_at, (int, float))
                or isinstance(expires_at, bool)
                or not math.isfinite(expires_at)
                or expires_at <= self._clock()
            ):
                # Fail closed: a past or non finite bound would either drop
                # the fact at once or never expire it, and neither is what
                # the caller asked to store.
                raise MemgateError("expires_at must be a finite time in the future")
            if incognito:
                # Nothing is retained: no fact, no index entry, no tombstone,
                # no audit detail beyond the event count. The caller can use
                # the value in the current turn and it ends there.
                self._log("incognito", 1)
                return Receipt(stored=False, fact_id=None, reason="incognito")
            if self._tombstone_key(value) in self._tombstones:
                raise BlockedByTombstone("value matches a forgotten fact")
            for parent in derived_from:
                if parent not in self._facts:
                    raise UnknownFact("derived_from references an unknown fact")
            key = (normalize(subject), normalize(predicate), normalize(value))
            for fact in self._facts.values():
                if (normalize(fact.subject), normalize(fact.predicate),
                        normalize(fact.value)) == key:
                    raise DuplicateFact("identical fact already stored")
            self._seq += 1
            fact = Fact(
                id=f"f{self._seq}",
                subject=subject,
                predicate=predicate,
                value=value,
                tags=tuple(tags),
                derived_from=tuple(derived_from),
                seq=self._seq,
                expires_at=float(expires_at) if expires_at is not None else None,
            )
            self._facts[fact.id] = fact
            self._index_add(fact)
            self._log("remember", 1)
            return Receipt(stored=True, fact_id=fact.id, reason="stored")

    def forget(self, fact_id: str) -> int:
        """Remove a fact and every dependent. Returns the removed count."""
        with self._lock:
            self._purge_expired()
            if fact_id not in self._facts:
                raise UnknownFact("unknown fact")
            removed = self._dependents({fact_id})
            for rid in removed:
                fact = self._facts.pop(rid)
                self._index_remove(fact)
                self._holds.pop(rid, None)
                self._tombstones.add(self._tombstone_key(fact.value))
            self._log("forget", len(removed))
            return len(removed)

    def withhold(
        self,
        fact_id: str,
        scope: str | None = None,
        until: float | None = None,
    ) -> None:
        """Hide a fact and its dependents in one scope, or every scope.

        The entry for that scope is replaced, so re withholding after an
        expiry starts a fresh hold instead of keeping the past expiry.
        Other scopes keep their own entries and expiries. A past or non
        finite expiry fails closed with an error rather than storing a
        hold that hides nothing.
        """
        with self._lock:
            self._purge_expired()
            if fact_id not in self._facts:
                raise UnknownFact("unknown fact")
            if scope is not None and not scope.strip():
                raise MemgateError("scope must be a non empty string or None")
            if until is not None and (
                not math.isfinite(until) or until <= self._clock()
            ):
                raise MemgateError("until must be a finite time in the future")
            hold = self._holds.setdefault(fact_id, Hold())
            hold.entries[scope] = until
            self._log("withhold", 1)

    def release(self, fact_id: str, scope: str | None = None) -> None:
        """Release one scope entry, or every entry when scope is None.

        Releasing a named scope never clears an every scope hold. That hold
        stays until release is called with no scope.
        """
        with self._lock:
            self._purge_expired()
            hold = self._holds.get(fact_id)
            if hold is None:
                return
            if scope is None:
                self._holds.pop(fact_id, None)
            else:
                hold.entries.pop(scope, None)
                if not hold.entries:
                    self._holds.pop(fact_id, None)
            self._log("release", 1)

    # -- gated reads ---------------------------------------------------------

    def get(self, fact_id: str, scope: str | None = None) -> dict | None:
        """Hidden and missing facts look the same: both return None."""
        with self._lock:
            self._purge_expired()
            if fact_id in self._hidden_ids(scope):
                return None
            fact = self._facts.get(fact_id)
            return fact.public() if fact else None

    def search(self, query: str, scope: str | None = None,
               limit: int = 20) -> list[dict]:
        with self._lock:
            self._purge_expired()
            if limit < 0:
                raise MemgateError("limit must be zero or more")
            query_tokens = tokens(query)
            if not query_tokens:
                return []
            hidden = self._hidden_ids(scope)
            scored = []
            for fact in self._facts.values():
                if fact.id in hidden:
                    continue
                overlap = len(query_tokens & tokens(
                    f"{fact.subject} {fact.predicate} {fact.value}"))
                if overlap:
                    scored.append((-overlap, fact.seq, fact))
            scored.sort(key=lambda item: (item[0], item[1]))
            return [fact.public() for _, _, fact in scored[:limit]]

    def list_facts(self, scope: str | None = None) -> list[dict]:
        with self._lock:
            self._purge_expired()
            return [fact.public() for fact in self._visible(scope)]

    def count(self, scope: str | None = None) -> int:
        with self._lock:
            self._purge_expired()
            return len(self._visible(scope))

    # -- export manifest -----------------------------------------------------

    def _lineage_depths(self) -> dict[str, int]:
        """Longest derived_from chain per stored fact. Roots are depth 0.

        A parent missing from the store contributes nothing, so its child
        counts as a root. That only happens with a hand edited file, since
        forget and expiry remove dependents with their parents. A lineage
        cycle in such a file resolves from the parents outside the cycle
        instead of looping.
        """
        depths: dict[str, int] = {}
        pending = dict(self._facts)
        while pending:
            progressed = False
            for fact_id, fact in list(pending.items()):
                parents = [p for p in fact.derived_from if p in self._facts]
                if all(p in depths for p in parents):
                    depths[fact_id] = max(
                        (depths[p] for p in parents), default=-1) + 1
                    del pending[fact_id]
                    progressed = True
            if not progressed:
                for fact_id, fact in pending.items():
                    depths[fact_id] = max(
                        (depths[p] for p in fact.derived_from if p in depths),
                        default=-1) + 1
                break
        return depths

    @staticmethod
    def _expiry_bucket(expires_at: float | None, now: float) -> str:
        if expires_at is None:
            return "unbounded"
        remaining = expires_at - now
        if remaining <= 3600:
            return "within_1h"
        if remaining <= 86400:
            return "within_1d"
        if remaining <= 7 * 86400:
            return "within_7d"
        if remaining <= 30 * 86400:
            return "within_30d"
        return "beyond_30d"

    def _manifest(self, scope: str | None, hidden: set[str]) -> dict:
        """Value free audit summary. Caller holds the lock and has purged.

        No subject, predicate, value, tag, fact id, tombstone hash, or salt
        appears here. Hold scope names do appear, because which scope a
        hold applies to is the audit question. A scope name is a caller
        chosen label, so callers should not put restricted content in one.
        """
        now = self._clock()
        visible = [f for f in self._facts.values() if f.id not in hidden]
        withheld = [f for f in self._facts.values() if f.id in hidden]
        direct = {
            fact_id for fact_id in hidden
            if fact_id in self._holds and self._holds[fact_id].active(scope, now)
        }
        held_elsewhere = 0
        for fact in visible:
            hold = self._holds.get(fact.id)
            if hold and any(
                held_scope is not None and held_scope != scope
                and (until is None or now < until)
                for held_scope, until in hold.entries.items()
            ):
                held_elsewhere += 1
        depths = self._lineage_depths()

        def histogram(facts: list[Fact]) -> dict[str, int]:
            counts: dict[int, int] = {}
            for fact in facts:
                counts[depths[fact.id]] = counts.get(depths[fact.id], 0) + 1
            return {str(d): counts[d] for d in sorted(counts)}

        def buckets(facts: list[Fact]) -> dict[str, int]:
            counts = {name: 0 for name in (
                "unbounded", "within_1h", "within_1d", "within_7d",
                "within_30d", "beyond_30d")}
            for fact in facts:
                counts[self._expiry_bucket(fact.expires_at, now)] += 1
            return counts

        hold_scopes: dict[str | None, dict] = {}
        for fact_id, hold in self._holds.items():
            if fact_id not in self._facts:
                continue
            for held_scope, until in hold.entries.items():
                if until is not None and now >= until:
                    continue
                entry = hold_scopes.setdefault(held_scope, {
                    "scope": held_scope, "entries": 0, "indefinite": 0,
                    "timed": 0, "next_expiry": None})
                entry["entries"] += 1
                if until is None:
                    entry["indefinite"] += 1
                else:
                    entry["timed"] += 1
                    if entry["next_expiry"] is None or until < entry["next_expiry"]:
                        entry["next_expiry"] = until

        def audit_total(event: str) -> int:
            return sum(e["count"] for e in self._audit if e["event"] == event)

        return {
            "manifest_version": 1,
            "scope": scope,
            "generated_at": now,
            "counts": {
                "stored": len(self._facts),
                "visible": len(visible),
                "withheld_in_scope": len(withheld),
                "withheld_direct": len(direct),
                "withheld_derived": len(withheld) - len(direct),
                "visible_with_hold_in_other_scope": held_elsewhere,
                "retention_bounded": sum(
                    1 for f in self._facts.values() if f.expires_at is not None),
                "tombstones": len(self._tombstones),
                "forgotten_total": audit_total("forget"),
                "expired_total": audit_total("expire"),
                "incognito_total": audit_total("incognito"),
            },
            "lineage_depth": {
                "visible": histogram(visible),
                "withheld": histogram(withheld),
            },
            "hold_scopes": [
                hold_scopes[key]
                for key in sorted(hold_scopes, key=lambda s: (s is not None, s or ""))
            ],
            "expiry_buckets": {
                "visible": buckets(visible),
                "withheld": buckets(withheld),
            },
        }

    def export_manifest(self, scope: str | None = None) -> dict:
        """The manifest on its own, for an auditor who should not receive
        even the visible facts. Expired facts are purged first, so a fact
        that came due since the last operation is counted under
        expired_total instead of stored."""
        with self._lock:
            self._purge_expired()
            return self._manifest(scope, self._hidden_ids(scope))

    def export(self, scope: str | None = None) -> dict:
        """Visible facts plus the value free manifest.

        The facts list is unchanged from earlier versions, so existing
        readers keep working. Tombstone hashes, salt, and the audit log
        stay behind. Only their counts cross, inside the manifest.
        Expired facts are purged before either part is built."""
        with self._lock:
            self._purge_expired()
            hidden = self._hidden_ids(scope)
            visible = [f for f in sorted(self._facts.values(),
                                         key=lambda f: f.seq)
                       if f.id not in hidden]
            return {
                "facts": [fact.public() for fact in visible],
                "manifest": self._manifest(scope, hidden),
            }

    def audit(self) -> list[dict]:
        with self._lock:
            self._purge_expired()
            return [dict(entry) for entry in self._audit]

    # -- persistence ---------------------------------------------------------

    def save(self, path: str | Path) -> None:
        with self._lock:
            self._purge_expired()
            data = {
                "salt": self._salt,
                "seq": self._seq,
                "facts": [
                    {**f.public(), "seq": f.seq}
                    for f in sorted(self._facts.values(), key=lambda f: f.seq)
                ],
                "holds": {
                    fid: [
                        {"scope": held_scope, "until": until}
                        for held_scope, until in sorted(
                            h.entries.items(), key=lambda item: item[0] or ""
                        )
                    ]
                    for fid, h in self._holds.items()
                },
                "tombstones": sorted(self._tombstones),
                "audit": self._audit,
            }
            Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path, clock=time.time) -> "MemoryStore":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        store = cls(clock=clock, salt=data["salt"])
        store._seq = data["seq"]
        for raw in data["facts"]:
            # Files saved before retention have no expires_at. That means no
            # bound, which is what those facts were stored under. A present
            # but malformed bound is rejected instead of guessed at, because
            # guessing no bound would keep a fact past its retention limit.
            expires_at = raw.get("expires_at")
            if expires_at is not None and (
                not isinstance(expires_at, (int, float))
                or isinstance(expires_at, bool)
                or not math.isfinite(expires_at)
            ):
                raise MemgateError("saved fact expiry is malformed")
            fact = Fact(
                id=raw["id"], subject=raw["subject"], predicate=raw["predicate"],
                value=raw["value"], tags=tuple(raw["tags"]),
                derived_from=tuple(raw["derived_from"]), seq=raw["seq"],
                expires_at=float(expires_at) if expires_at is not None else None,
            )
            store._facts[fact.id] = fact
            store._index_add(fact)
        store._holds = {
            fid: Hold(entries=_load_hold_entries(raw))
            for fid, raw in data["holds"].items()
        }
        store._tombstones = set(data["tombstones"])
        store._audit = list(data["audit"])
        # A file saved before a bound came due still holds the value on
        # disk. Loading removes due facts and their dependents before the
        # store can serve anything, so a restart cannot resurrect them.
        store._purge_expired()
        return store
