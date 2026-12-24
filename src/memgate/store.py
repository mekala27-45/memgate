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

Every policy decision also appends a consent receipt to a hash chain:
remember, forget, withhold, expire, and export. A receipt carries the
decision, a closed set of outcomes, a fact count, an optional scope label,
a timestamp, numeric or boolean detail, and the hash of the receipt before
it. It carries no subject, predicate, value, tag, or fact id, and the
closed schema leaves no free text field where a value could hide. Editing,
reordering, inserting, or deleting a receipt inside the presented chain
breaks verification at that index. A hash chain alone cannot detect tail
truncation or a wholesale rewrite with recomputed hashes, so verification
accepts an anchored head hash and length recorded outside the store.

Facts can also carry a scope attribution, set at remember time. A scope can
have a fact count quota, a byte quota, or both. A write that would push its
scope over either quota is rejected before anything is stored and the
rejection is receipted. Attribution is accounting only: it does not change
visibility, which stays governed by withhold scopes.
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
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ._retention import removal_deadlines


class MemgateError(Exception):
    """Base error. Messages never carry fact values."""


class BlockedByTombstone(MemgateError):
    """Raised when a write matches a forgotten value."""


class UnknownFact(MemgateError):
    """Raised when a referenced fact id does not exist."""


class DuplicateFact(MemgateError):
    """Raised when an identical fact already exists."""


class QuotaExceeded(MemgateError):
    """Raised when a write would push its scope over quota.

    Carries the scope label and which limits the write would cross. The
    message and attributes never carry fact content.
    """

    def __init__(self, scope: str | None, fact_quota_exceeded: bool,
                 byte_quota_exceeded: bool):
        super().__init__("scope quota exceeded")
        self.scope = scope
        self.fact_quota_exceeded = fact_quota_exceeded
        self.byte_quota_exceeded = byte_quota_exceeded


@dataclass(frozen=True)
class ScopeQuota:
    """Per scope limits. Either limit can be None for no limit of that kind.

    A limit of zero is allowed and blocks every stored fact in the scope.
    Byte usage is the UTF-8 length of subject, predicate, value, and tags
    summed over the stored facts attributed to the scope.
    """

    max_facts: int | None = None
    max_bytes: int | None = None

    def __post_init__(self) -> None:
        if self.max_facts is None and self.max_bytes is None:
            raise MemgateError("a scope quota needs a fact or byte limit")
        for limit in (self.max_facts, self.max_bytes):
            if limit is not None and (
                not isinstance(limit, int) or isinstance(limit, bool)
                or limit < 0
            ):
                raise MemgateError("quota limits must be integers of zero or more")


def _validate_scope(scope: str | None) -> None:
    if scope is not None and (not isinstance(scope, str) or not scope.strip()):
        raise MemgateError("scope must be a non empty string or None")


def _fact_bytes(subject: str, predicate: str, value: str,
                tags: tuple[str, ...]) -> int:
    return sum(len(part.encode("utf-8"))
               for part in (subject, predicate, value, *tags))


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
    scope: str | None = None

    @property
    def size_bytes(self) -> int:
        return _fact_bytes(self.subject, self.predicate, self.value, self.tags)

    def public(self) -> dict:
        return {
            "id": self.id,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value,
            "tags": list(self.tags),
            "derived_from": list(self.derived_from),
            "expires_at": self.expires_at,
            "scope": self.scope,
        }


@dataclass
class Receipt:
    stored: bool
    fact_id: str | None
    reason: str


CONSENT_DECISIONS = ("remember", "forget", "withhold", "expire", "export")
CONSENT_GENESIS_HASH = "0" * 64

# Closed outcome and detail schema per decision. Detail values are only
# booleans and counts, so no fact content can be carried in a receipt.
_CONSENT_OUTCOMES: dict[str, dict[str, dict[str, type]]] = {
    "remember": {
        "stored": {"retention_bounded": bool, "derived": bool},
        "incognito_not_stored": {},
        "blocked_by_tombstone": {},
        "blocked_by_quota": {"fact_quota_exceeded": bool,
                             "byte_quota_exceeded": bool},
    },
    "forget": {"forgotten": {"tombstones_written": int}},
    "withhold": {
        "withheld": {"timed": bool, "dependents_affected": int},
        "released": {"dependents_affected": int},
    },
    "expire": {"expired": {"roots": int}},
    "export": {
        "exported": {"visible": int, "withheld_in_scope": int,
                     "manifest_only": bool},
        "manifest_exported": {"visible": int, "withheld_in_scope": int,
                              "manifest_only": bool},
    },
}
_CONSENT_KEYS = {"index", "decision", "outcome", "count", "scope", "at",
                 "detail", "prev_hash", "hash"}
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")


def _consent_hash(receipt: dict) -> str:
    payload = {key: receipt[key] for key in sorted(_CONSENT_KEYS - {"hash"})}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(
        f"memgate-consent-receipt-v1\n{canonical}".encode()).hexdigest()


def _consent_count_consistent(decision: str, outcome: str, count: int,
                              detail: dict) -> bool:
    if outcome == "stored":
        return count == 1
    if outcome in ("incognito_not_stored", "blocked_by_tombstone"):
        return count == 0
    if outcome == "blocked_by_quota":
        return count == 0 and (detail["fact_quota_exceeded"]
                               or detail["byte_quota_exceeded"])
    if outcome == "manifest_exported":
        return count == 0 and detail["manifest_only"] is True
    if outcome == "forgotten":
        return count >= 1 and detail["tombstones_written"] == count
    if outcome in ("withheld", "released"):
        return count >= 1 and detail["dependents_affected"] == count - 1
    if outcome == "expired":
        return count >= 1 and 1 <= detail["roots"] <= count
    if outcome == "exported":
        return count == detail["visible"] and detail["manifest_only"] is False
    return False


def verify_consent_receipts(receipts, expected_head: str | None = None,
                            expected_length: int | None = None) -> dict:
    """Verify a presented consent receipt chain.

    Checks the closed schema, index sequence, previous hash linkage, and
    every receipt hash. Returns valid, checked (receipts that passed),
    first_bad_index, a value free reason code, and the presented head hash.
    Pass expected_head and expected_length from an anchor recorded outside
    the store to also detect tail truncation or a wholesale rewrite.
    """
    result = {"valid": False, "checked": 0, "first_bad_index": None,
              "reason": None, "head_hash": CONSENT_GENESIS_HASH}
    if not isinstance(receipts, list):
        result["reason"] = "not_a_list"
        return result
    prev_hash = CONSENT_GENESIS_HASH
    for position, receipt in enumerate(receipts):
        def fail(reason: str) -> dict:
            result.update(checked=position, first_bad_index=position,
                          reason=reason)
            return result

        if not isinstance(receipt, dict) or set(receipt) != _CONSENT_KEYS:
            return fail("malformed_receipt")
        if receipt["decision"] not in _CONSENT_OUTCOMES:
            return fail("unknown_decision")
        outcomes = _CONSENT_OUTCOMES[receipt["decision"]]
        if receipt["outcome"] not in outcomes:
            return fail("unknown_outcome")
        detail_schema = outcomes[receipt["outcome"]]
        detail = receipt["detail"]
        if not isinstance(detail, dict) or set(detail) != set(detail_schema):
            return fail("malformed_detail")
        for key, kind in detail_schema.items():
            value = detail[key]
            if kind is bool and not isinstance(value, bool):
                return fail("malformed_detail")
            if kind is int and (not isinstance(value, int)
                                or isinstance(value, bool) or value < 0):
                return fail("malformed_detail")
        if (not isinstance(receipt["index"], int)
                or isinstance(receipt["index"], bool)
                or not isinstance(receipt["count"], int)
                or isinstance(receipt["count"], bool)
                or receipt["count"] < 0
                or (receipt["scope"] is not None
                    and not isinstance(receipt["scope"], str))
                or not isinstance(receipt["at"], (int, float))
                or isinstance(receipt["at"], bool)
                or not math.isfinite(receipt["at"])
                or not isinstance(receipt["prev_hash"], str)
                or not _HEX64.match(receipt["prev_hash"])
                or not isinstance(receipt["hash"], str)
                or not _HEX64.match(receipt["hash"])):
            return fail("malformed_receipt")
        if not _consent_count_consistent(receipt["decision"],
                                         receipt["outcome"],
                                         receipt["count"], detail):
            return fail("count_mismatch")
        if receipt["index"] != position:
            return fail("index_mismatch")
        if receipt["prev_hash"] != prev_hash:
            return fail("prev_hash_mismatch")
        if not hmac.compare_digest(receipt["hash"], _consent_hash(receipt)):
            return fail("hash_mismatch")
        prev_hash = receipt["hash"]
    result.update(checked=len(receipts), head_hash=prev_hash)
    if expected_length is not None and expected_length != len(receipts):
        result["reason"] = "length_mismatch"
        return result
    if expected_head is not None and not hmac.compare_digest(
            expected_head, prev_hash):
        result["reason"] = "head_mismatch"
        return result
    result["valid"] = True
    return result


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


def _coerce_quota(raw) -> ScopeQuota:
    if isinstance(raw, ScopeQuota):
        return raw
    if isinstance(raw, dict) and set(raw) <= {"max_facts", "max_bytes"}:
        return ScopeQuota(max_facts=raw.get("max_facts"),
                          max_bytes=raw.get("max_bytes"))
    raise MemgateError("scope quota is malformed")


def _load_scope_quotas(raw) -> dict[str | None, ScopeQuota]:
    """Read quotas from a saved file. A list of scope and limit entries,
    because the unattributed scope is None and cannot be a JSON object key.
    Anything malformed or duplicated is rejected instead of guessed at,
    because a guessed quota can admit writes the file meant to block."""
    if not isinstance(raw, list):
        raise MemgateError("saved scope quotas are malformed")
    quotas: dict[str | None, ScopeQuota] = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {
                "scope", "max_facts", "max_bytes"}:
            raise MemgateError("saved scope quota entry is malformed")
        _validate_scope(item["scope"])
        if item["scope"] in quotas:
            raise MemgateError("saved scope quota entry is duplicated")
        quotas[item["scope"]] = ScopeQuota(max_facts=item["max_facts"],
                                           max_bytes=item["max_bytes"])
    return quotas


def _load_quota_blocked(raw) -> dict[str | None, int]:
    if not isinstance(raw, list):
        raise MemgateError("saved quota blocked counts are malformed")
    blocked: dict[str | None, int] = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"scope", "count"}:
            raise MemgateError("saved quota blocked entry is malformed")
        _validate_scope(item["scope"])
        count = item["count"]
        if (not isinstance(count, int) or isinstance(count, bool)
                or count < 0 or item["scope"] in blocked):
            raise MemgateError("saved quota blocked entry is malformed")
        blocked[item["scope"]] = count
    return blocked


class MemoryStore:
    """In memory store with optional JSON persistence.

    The tombstone salt lives with the store file so tombstones survive a
    restart. That keeps re ingestion blocking working, and it also means a
    low entropy forgotten value can be dictionary tested by anyone holding
    the file. Tombstones block writes. They are not proof of erasure.
    """

    def __init__(self, clock=time.time, salt: str | None = None,
                 scope_quotas: dict | None = None):
        self._clock = clock
        self._salt = salt or secrets.token_hex(16)
        self._scope_quotas: dict[str | None, ScopeQuota] = {}
        for scope, quota in (scope_quotas or {}).items():
            _validate_scope(scope)
            self._scope_quotas[scope] = _coerce_quota(quota)
        self._quota_blocked: dict[str | None, int] = {}
        self._facts: dict[str, Fact] = {}
        self._holds: dict[str, Hold] = {}
        self._tombstones: set[str] = set()
        self._index: dict[str, set[str]] = {}
        self._children: dict[str, set[str]] = {}
        self._audit: list[dict] = []
        self._consent_receipts: list[dict] = []
        self._seq = 0
        self._lock = threading.RLock()

    # -- internals ---------------------------------------------------------

    def _tombstone_key(self, value: str) -> str:
        return hmac.new(
            self._salt.encode(), normalize(value).encode(), hashlib.sha256
        ).hexdigest()

    def _log(self, event: str, count: int) -> None:
        self._audit.append({"event": event, "count": count, "at": self._clock()})

    def _append_consent_receipt(self, decision: str, outcome: str, count: int,
                                scope: str | None = None,
                                detail: dict | None = None) -> None:
        """Append one chained receipt. Caller holds the lock.

        Count is facts affected: stored, removed, hidden including
        dependents, expired, or exported. A decision that stores or exports
        nothing (incognito, tombstone block, manifest only export) counts 0.
        Validation errors append nothing. They are not policy decisions.
        """
        receipt = {
            "index": len(self._consent_receipts),
            "decision": decision,
            "outcome": outcome,
            "count": count,
            "scope": scope,
            "at": self._clock(),
            "detail": dict(detail or {}),
            "prev_hash": (self._consent_receipts[-1]["hash"]
                          if self._consent_receipts else CONSENT_GENESIS_HASH),
        }
        receipt["hash"] = _consent_hash(receipt)
        self._consent_receipts.append(receipt)

    def _index_add(self, fact: Fact) -> None:
        for tok in tokens(f"{fact.subject} {fact.predicate} {fact.value}"):
            self._index.setdefault(tok, set()).add(fact.id)
        for parent in fact.derived_from:
            self._children.setdefault(parent, set()).add(fact.id)

    def _index_remove(self, fact: Fact) -> None:
        for tok in tokens(f"{fact.subject} {fact.predicate} {fact.value}"):
            ids = self._index.get(tok)
            if ids:
                ids.discard(fact.id)
                if not ids:
                    del self._index[tok]
        # A removed fact can also have a parent outside the cascade.
        # Unlink every incoming edge, regardless of removal order.
        for parent in fact.derived_from:
            children = self._children.get(parent)
            if children:
                children.discard(fact.id)
                if not children:
                    del self._children[parent]

    def _dependents(self, root_ids: set[str]) -> set[str]:
        """Transitive closure of facts derived from any root, roots included."""
        result = set(root_ids)
        frontier = list(result)
        while frontier:
            for child in self._children.get(frontier.pop(), ()):
                if child not in result:
                    result.add(child)
                    frontier.append(child)
        return result

    def _read_snapshot(self, scope: str | None) -> tuple[float, set[str]]:
        """Purge and check holds at one instant while the caller holds the lock.

        A hold can end exactly when its fact expires. Checking the hold
        even one tick later could reveal a fact that was never visible.
        """
        now = self._clock()
        self._purge_expired(now=now)
        roots = {
            fact_id
            for fact_id, hold in self._holds.items()
            if fact_id in self._facts and hold.active(scope, now)
        }
        return now, self._dependents(roots) if roots else set()

    def _visible(self, hidden: set[str]) -> list[Fact]:
        return [f for f in sorted(self._facts.values(), key=lambda f: f.seq)
                if f.id not in hidden]

    def _purge_expired(self, *, now: float | None = None) -> int:
        """Remove every due fact and its dependents. Returns removed count.

        Runs at the start of every public operation, so no read channel can
        serve a fact past its retention bound and a save after the bound
        never writes the expired value back to disk. There is no background
        timer: between operations an expired fact may still sit in memory
        or in an older saved file, and the next operation removes it before
        anything is read or written. No tombstone is written.
        """
        if now is None:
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
        self._append_consent_receipt(
            "expire", "expired", len(removed), detail={"roots": len(roots)})
        return len(removed)

    def expire_due(self) -> int:
        """Run the retention sweep now. Returns the removed count.

        For a caller that wants expiry enforced on a schedule instead of
        waiting for the next read or write.
        """
        with self._lock:
            return self._purge_expired()

    # -- scope quotas --------------------------------------------------------

    def set_scope_quota(self, scope: str | None,
                        max_facts: int | None = None,
                        max_bytes: int | None = None) -> ScopeQuota:
        """Set or replace the quota for one scope. None is the unattributed
        bucket. Lowering a quota below current usage evicts nothing: the
        report shows the scope over quota and new writes stay blocked until
        forget or retention expiry frees room."""
        with self._lock:
            self._purge_expired()
            _validate_scope(scope)
            quota = ScopeQuota(max_facts=max_facts, max_bytes=max_bytes)
            self._scope_quotas[scope] = quota
            return quota

    def clear_scope_quota(self, scope: str | None) -> bool:
        """Remove a scope quota. Returns whether one was set."""
        with self._lock:
            self._purge_expired()
            _validate_scope(scope)
            return self._scope_quotas.pop(scope, None) is not None

    def scope_quota(self, scope: str | None) -> ScopeQuota | None:
        with self._lock:
            self._purge_expired()
            _validate_scope(scope)
            return self._scope_quotas.get(scope)

    def _scope_usage(self, scope: str | None) -> tuple[int, int]:
        """Stored fact count and bytes for a scope. Withheld facts count:
        they still occupy the store. Caller holds the lock."""
        facts = [f for f in self._facts.values() if f.scope == scope]
        return len(facts), sum(f.size_bytes for f in facts)

    def quota_report(self) -> dict:
        """Usage against quota for every scope that has facts, a quota, or
        a blocked write. Value free: scope labels, counts, and byte totals
        only. Remaining room is None where that limit is unset, and never
        negative; over_quota carries the excess case."""
        with self._lock:
            now = self._clock()
            self._purge_expired(now=now)
            usage: dict[str | None, tuple[int, int]] = {}
            for fact in self._facts.values():
                count, size = usage.get(fact.scope, (0, 0))
                usage[fact.scope] = count + 1, size + fact.size_bytes
            scopes = usage.keys() | self._scope_quotas.keys() | self._quota_blocked.keys()
            entries = []
            for scope in sorted(scopes, key=lambda sc: (sc is not None, sc or "")):
                facts, used = usage.get(scope, (0, 0))
                quota = self._scope_quotas.get(scope)
                max_facts = quota.max_facts if quota else None
                max_bytes = quota.max_bytes if quota else None
                entries.append({
                    "scope": scope,
                    "facts": facts,
                    "bytes": used,
                    "max_facts": max_facts,
                    "max_bytes": max_bytes,
                    "facts_remaining": (None if max_facts is None
                                        else max(0, max_facts - facts)),
                    "bytes_remaining": (None if max_bytes is None
                                        else max(0, max_bytes - used)),
                    "over_quota": ((max_facts is not None and facts > max_facts)
                                   or (max_bytes is not None
                                       and used > max_bytes)),
                    "blocked_total": self._quota_blocked.get(scope, 0),
                })
            return {
                "generated_at": now,
                "scopes": entries,
                "totals": {
                    "facts": sum(e["facts"] for e in entries),
                    "bytes": sum(e["bytes"] for e in entries),
                    "scopes": len(entries),
                    "blocked_total": sum(self._quota_blocked.values()),
                },
            }

    # -- writes ------------------------------------------------------------

    def remember(
        self,
        subject: str,
        predicate: str,
        value: str,
        tags: Iterable[str] = (),
        derived_from: Iterable[str] = (),
        incognito: bool = False,
        expires_at: float | None = None,
        scope: str | None = None,
    ) -> Receipt:
        """Store a fact, attributed to scope for quota accounting.

        Scope defaults to None, the unattributed bucket, and is never
        inherited from derived_from parents. Attribution does not change
        visibility. A write that would push the scope over its fact or byte
        quota raises QuotaExceeded and stores nothing. Incognito facts are
        never stored, so they never consume quota.

        Tags and parent IDs may be one-shot iterables. Incognito writes
        leave both untouched.
        """
        # Snapshot caller iterables once, before taking the store lock. Validation,
        # quota accounting, storage and the receipt must all see the same values.
        parent_ids = () if incognito else tuple(derived_from)
        tag_names = () if incognito else tuple(tags)
        with self._lock:
            self._purge_expired()
            if not subject.strip() or not predicate.strip() or not value.strip():
                raise MemgateError("subject, predicate, and value are required")
            _validate_scope(scope)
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
                self._append_consent_receipt(
                    "remember", "incognito_not_stored", 0, scope=scope)
                return Receipt(stored=False, fact_id=None, reason="incognito")
            if self._tombstone_key(value) in self._tombstones:
                self._append_consent_receipt(
                    "remember", "blocked_by_tombstone", 0, scope=scope)
                raise BlockedByTombstone("value matches a forgotten fact")
            for parent in parent_ids:
                if parent not in self._facts:
                    raise UnknownFact("derived_from references an unknown fact")
            key = (normalize(subject), normalize(predicate), normalize(value))
            for fact in self._facts.values():
                if (normalize(fact.subject), normalize(fact.predicate),
                        normalize(fact.value)) == key:
                    raise DuplicateFact("identical fact already stored")
            quota = self._scope_quotas.get(scope)
            if quota is not None:
                facts_now, bytes_now = self._scope_usage(scope)
                new_bytes = _fact_bytes(subject, predicate, value, tag_names)
                fact_over = (quota.max_facts is not None
                             and facts_now + 1 > quota.max_facts)
                byte_over = (quota.max_bytes is not None
                             and bytes_now + new_bytes > quota.max_bytes)
                if fact_over or byte_over:
                    # Rejected before anything is stored or indexed, and
                    # the sequence does not advance. The receipt records
                    # which limits the write would cross, with no content.
                    self._quota_blocked[scope] = (
                        self._quota_blocked.get(scope, 0) + 1)
                    self._log("quota_blocked", 1)
                    self._append_consent_receipt(
                        "remember", "blocked_by_quota", 0, scope=scope,
                        detail={"fact_quota_exceeded": fact_over,
                                "byte_quota_exceeded": byte_over})
                    raise QuotaExceeded(scope, fact_over, byte_over)
            # A damaged snapshot can have a counter behind its saved IDs.
            # Never replace a live fact and inherit its index entries.
            next_id = f"f{self._seq + 1}"
            if next_id in self._facts:
                raise MemgateError("saved sequence would reuse a live fact id")
            self._seq += 1
            fact = Fact(
                id=next_id,
                subject=subject,
                predicate=predicate,
                value=value,
                tags=tag_names,
                derived_from=parent_ids,
                seq=self._seq,
                expires_at=float(expires_at) if expires_at is not None else None,
                scope=scope,
            )
            self._facts[fact.id] = fact
            self._index_add(fact)
            self._log("remember", 1)
            self._append_consent_receipt(
                "remember", "stored", 1, scope=scope,
                detail={"retention_bounded": expires_at is not None,
                        "derived": bool(parent_ids)})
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
            self._append_consent_receipt(
                "forget", "forgotten", len(removed),
                detail={"tombstones_written": len(removed)})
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
            affected = len(self._dependents({fact_id}))
            self._append_consent_receipt(
                "withhold", "withheld", affected, scope=scope,
                detail={"timed": until is not None,
                        "dependents_affected": affected - 1})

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
            released = scope is None or scope in hold.entries
            if scope is None:
                self._holds.pop(fact_id, None)
            else:
                hold.entries.pop(scope, None)
                if not hold.entries:
                    self._holds.pop(fact_id, None)
            self._log("release", 1)
            if released:
                affected = len(self._dependents({fact_id}))
                self._append_consent_receipt(
                    "withhold", "released", affected, scope=scope,
                    detail={"dependents_affected": affected - 1})

    # -- gated reads ---------------------------------------------------------

    def get(self, fact_id: str, scope: str | None = None) -> dict | None:
        """Hidden and missing facts look the same: both return None."""
        with self._lock:
            _, hidden = self._read_snapshot(scope)
            if fact_id in hidden:
                return None
            fact = self._facts.get(fact_id)
            return fact.public() if fact else None

    def search(self, query: str, scope: str | None = None,
               limit: int = 20) -> list[dict]:
        with self._lock:
            _, hidden = self._read_snapshot(scope)
            if limit < 0:
                raise MemgateError("limit must be zero or more")
            query_tokens = tokens(query)
            if not query_tokens:
                return []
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
            _, hidden = self._read_snapshot(scope)
            return [fact.public() for fact in self._visible(hidden)]

    def count(self, scope: str | None = None) -> int:
        with self._lock:
            _, hidden = self._read_snapshot(scope)
            return len(self._facts) - len(hidden)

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

    def _export_snapshot(self, scope: str | None, include_removal_buckets: bool) -> tuple[set[str], dict]:
        """Caller holds the lock. All inclusion decisions refer to generated_at."""
        now, hidden = self._read_snapshot(scope)
        return hidden, self._manifest(scope, hidden, now, include_removal_buckets)

    def _manifest(self, scope: str | None, hidden: set[str], now: float,
                  include_removal_buckets: bool) -> dict:
        """Value free audit summary. Caller holds the lock and has purged.

        No subject, predicate, value, tag, fact id, tombstone hash, or salt
        appears here. Hold scope names do appear, because which scope a
        hold applies to is the audit question. A scope name is a caller
        chosen label, so callers should not put restricted content in one.
        """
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

        def buckets(facts: list[Fact], deadlines: dict[str, float] | None = None) -> dict[str, int]:
            counts = {name: 0 for name in (
                "unbounded", "within_1h", "within_1d", "within_7d",
                "within_30d", "beyond_30d")}
            for fact in facts:
                deadline = fact.expires_at if deadlines is None else deadlines.get(fact.id)
                counts[self._expiry_bucket(deadline, now)] += 1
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

        manifest = {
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

        if include_removal_buckets:
            # A visible parent's expiry can remove a withheld child. Propagate
            # over the whole store before splitting the counts by visibility.
            deadlines = removal_deadlines(
                ((f.expires_at, f.id) for f in self._facts.values() if f.expires_at is not None),
                lambda key: self._children.get(key, ()),
            )
            manifest["removal_buckets"] = {
                "visible": buckets(visible, deadlines),
                "withheld": buckets(withheld, deadlines),
            }
        return manifest

    def export_manifest(self, scope: str | None = None, *, include_removal_buckets: bool = False) -> dict:
        """The manifest on its own, for an auditor who should not receive
        even the visible facts. Expired facts are purged first, so a fact
        that came due since the last operation is counted under
        expired_total instead of stored. The export itself is receipted
        after the manifest is built. Request removal buckets to include
        deadlines inherited from parents in a separate histogram."""
        with self._lock:
            _, manifest = self._export_snapshot(scope, include_removal_buckets)
            counts = manifest["counts"]
            self._append_consent_receipt(
                "export", "manifest_exported", 0, scope=scope,
                detail={"visible": counts["visible"],
                        "withheld_in_scope": counts["withheld_in_scope"],
                        "manifest_only": True})
            return manifest

    def export(self, scope: str | None = None, *, include_removal_buckets: bool = False) -> dict:
        """Visible facts plus the value free manifest.

        The facts list is unchanged from earlier versions, so existing
        readers keep working. Tombstone hashes, salt, and the audit log
        stay behind. Only their counts cross, inside the manifest.
        Expired facts are purged before either part is built. The export
        itself is receipted after the document is built. Optional removal
        buckets only affect the manifest. Fact deadlines stay as written."""
        with self._lock:
            hidden, manifest = self._export_snapshot(scope, include_removal_buckets)
            visible = self._visible(hidden)
            self._append_consent_receipt(
                "export", "exported", len(visible), scope=scope,
                detail={"visible": len(visible),
                        "withheld_in_scope":
                            manifest["counts"]["withheld_in_scope"],
                        "manifest_only": False})
            return {
                "facts": [fact.public() for fact in visible],
                "manifest": manifest,
            }

    def audit(self) -> list[dict]:
        with self._lock:
            self._purge_expired()
            return [dict(entry) for entry in self._audit]

    # -- consent receipt chain ---------------------------------------------

    def consent_receipts(self) -> list[dict]:
        """Copies of every receipt, oldest first.

        Due retention expiry is purged first, like every other operation,
        so an expiry that came due since the last call is receipted before
        the chain is handed out. Mutating a returned copy cannot reach the
        stored chain.
        """
        with self._lock:
            self._purge_expired()
            return [{**receipt, "detail": dict(receipt["detail"])}
                    for receipt in self._consent_receipts]

    def verify_consent_chain(self, expected_head: str | None = None,
                             expected_length: int | None = None) -> dict:
        """Verify the stored chain as it stands.

        Unlike the other accessors this does not purge due expiry first:
        verification is about the chain already written, and an anchored
        head or length must be compared against that chain, not one that
        grew during the check.
        """
        with self._lock:
            return verify_consent_receipts(
                self._consent_receipts, expected_head=expected_head,
                expected_length=expected_length)

    def consent_receipt_summary(self) -> dict:
        """Value free counts over the chain, zero filled for every
        decision and outcome, plus the head hash to anchor outside the
        store and the verification result for the chain as summarized."""
        with self._lock:
            self._purge_expired()
            by_decision = {decision: 0 for decision in CONSENT_DECISIONS}
            facts_affected = {decision: 0 for decision in CONSENT_DECISIONS}
            by_outcome = {outcome: 0
                          for outcomes in _CONSENT_OUTCOMES.values()
                          for outcome in outcomes}
            for receipt in self._consent_receipts:
                by_decision[receipt["decision"]] += 1
                facts_affected[receipt["decision"]] += receipt["count"]
                by_outcome[receipt["outcome"]] += 1
            verification = verify_consent_receipts(self._consent_receipts)
            return {
                "receipts": len(self._consent_receipts),
                "by_decision": by_decision,
                "by_outcome": by_outcome,
                "facts_affected": facts_affected,
                "head_hash": verification["head_hash"],
                "verified": verification["valid"],
                "first_bad_index": verification["first_bad_index"],
            }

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
                "consent_receipts": self._consent_receipts,
                "scope_quotas": [
                    {"scope": scope, "max_facts": quota.max_facts,
                     "max_bytes": quota.max_bytes}
                    for scope, quota in sorted(
                        self._scope_quotas.items(),
                        key=lambda item: (item[0] is not None, item[0] or ""))
                ],
                "quota_blocked": [
                    {"scope": scope, "count": count}
                    for scope, count in sorted(
                        self._quota_blocked.items(),
                        key=lambda item: (item[0] is not None, item[0] or ""))
                ],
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
            # Files saved before scope attribution have no scope. That is
            # the unattributed bucket, which is where those facts counted.
            # A present but malformed scope is rejected instead of guessed.
            fact_scope = raw.get("scope")
            _validate_scope(fact_scope)
            fact = Fact(
                id=raw["id"], subject=raw["subject"], predicate=raw["predicate"],
                value=raw["value"], tags=tuple(raw["tags"]),
                derived_from=tuple(raw["derived_from"]), seq=raw["seq"],
                expires_at=float(expires_at) if expires_at is not None else None,
                scope=fact_scope,
            )
            store._facts[fact.id] = fact
        # Both indexes are derived from the final snapshot, never serialized.
        for fact in store._facts.values():
            store._index_add(fact)
        store._holds = {
            fid: Hold(entries=_load_hold_entries(raw))
            for fid, raw in data["holds"].items()
        }
        store._tombstones = set(data["tombstones"])
        store._audit = list(data["audit"])
        # Files saved before the receipt chain have no chain. That loads as
        # an empty chain and new receipts start from genesis, so decisions
        # made before the upgrade are simply not receipted. A present
        # chain must verify in full: a malformed or tampered chain is
        # rejected instead of trusted, because accepting it would let a
        # hand edited file rewrite the consent history it claims to prove.
        saved_receipts = data.get("consent_receipts", [])
        if not verify_consent_receipts(saved_receipts)["valid"]:
            raise MemgateError("saved consent receipt chain failed verification")
        store._consent_receipts = [
            {**receipt, "detail": dict(receipt["detail"])}
            for receipt in saved_receipts
        ]
        # Files saved before quotas have neither field. That loads as no
        # quotas and no blocked writes. A present field must be well formed:
        # a guessed quota could admit writes the file meant to block. A
        # store already over a saved quota loads as it stands and the
        # report shows it; nothing is evicted on load.
        store._scope_quotas = _load_scope_quotas(data.get("scope_quotas", []))
        store._quota_blocked = _load_quota_blocked(data.get("quota_blocked", []))
        # A file saved before a bound came due still holds the value on
        # disk. Loading removes due facts and their dependents before the
        # store can serve anything, so a restart cannot resurrect them.
        store._purge_expired()
        return store
