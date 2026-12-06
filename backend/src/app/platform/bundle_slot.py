"""The per-worker bundle slot (FR-243, NFR-497; WK-671 Slice 2, RL-882 option (b)).

**The first in-process cache in this backend**, which is why it is a dedicated module
rather than a dict on a router. Nothing else here holds cross-request state except
FastAPI's `app.state`, set once at startup, so there is no established pattern to follow
and a dict grown quietly inside `api/score.py` would have been one.

What it holds is a hydrated `CompiledBundle`. `Bundle` is the record — serialisable,
content-hashed, cacheable in Redis; `CompiledBundle` is the executable form and is never
serialised (FR-243, RL-867), so it can be held per worker and nowhere else. Holding
one is worth doing because `predict_gbm` deserialises a fresh booster handle on every
call, and NFR-489 allows 50 ms p99 for a ~200-step structure with one `exact` GBM call.

**Two indices, and the second one is not an optimisation.**

- (workspace, `content_hash`, `payload_sha256`) → `CompiledBundle`, bounded by a **count** and
  evicted least-recently-used. Capacity is a count rather than a byte budget because nothing in
  this repository measures a hydrated bundle's footprint and NFR-492 permits 500 MB
  including boosters, so a byte bound would be an estimate wearing a number's clothes.
- (workspace, `ArtifactRef`) → (`content_hash`, `payload_sha256`), the resolution **this worker
  itself performed** for that workspace. Without it NFR-497's *"degrading to the
  last-known-good cached bundle if metadata storage is unavailable"* is unreachable: the
  request carries a `rating_version_ref` (RL-880) and
  ref → `Bundle` → hash *is* a metadata read, so with metadata down there would be no hash
  to look up. This is a memo of a resolution already performed, **not** the
  `environment → current hash` pointer RL-876 reserves for WK-674 — nothing about an
  environment appears here, and environments select nothing in WK-671.

**The held entries, the reference memo and the refusal record carry the workspace whose row was
read (ADR-2186).** The slot builds the keys itself (`_held_key`, `_memo_key`); a caller passes
the workspace and never assembles a key. Capacity is per process and shared by all keys.

**Corrected 2026-08-30 (F50, RL-921 §3,
`docs/plans/2026-08-30-w11-reopen-hooks-and-bundle-resolution-rulings.md`) — the memo's
safety does not rest on the mapping being immutable, because it is not.** This paragraph
used to argue *"artifacts are immutable (FR-4), so a given `rating_version` ref names
one immutable version and compiles to one `Bundle` content hash. The mapping cannot change
under the memo."* **That is false**: `row.bundle` is mutable, and
`compile_rating_version` (`backend/src/app/platform/rating_versions.py:440-444`) rewrites
`content_hash` on every recompile of an already-compiled version — nothing refuses a
recompile, and `_rating_compile` (`backend/src/app/worker/rating_handlers.py:41-48`)
captures `prior_hash` **before** compiling precisely because the call is about to
overwrite it, then audits `before`/`after`. The system already treats *"a changed content
hash under an unchanged pinned ref"* as a normal, audited event — the sentence above denied
that this ever happens.

**The memo is safe today for a narrower, real reason: `held_for(workspace_id, ref)` is read from
exactly one call site, inside the NFR-497 degradation branch** (`backend/src/app/api/score.py`,
`_compiled_held_for`, around the row read only) — never on the happy path. Serving a
last-known-good bundle there is the specified behaviour even if the ref has since been
recompiled to a different hash elsewhere, because the alternative is refusing the request
outright while metadata storage is down. **This safety does not generalise**: a caller
that reads `held_for(workspace_id, ref)` on the happy path, without a fresh metadata read
confirming the hash still matches, would serve a stale bundle under a window bounded by
nothing — exactly the shortcut RL-921 refuses. The hot-path shortcut RL-921 §2 does authorise
(`_compiled_for`) re-reads the version row on every call and checks the *freshly read*
hash against `get(workspace_id, content_hash, payload_sha256)`, never `held_for(workspace_id,
ref)` — see that function's own docstring.

**Corrected 2026-10-04 (RL-1379):** a compile is now refused unless the version is
`draft`, so a non-draft ref's hash no longer moves; a draft ref's still does, and draft
versions are scoreable (`03` §5.1, `/score/compare`), so the degradation-only rule above
stands.

**What this deliberately does not have: refresh, poll, pub/sub, or an environment
pointer.** All four are WK-674's (RL-882 clause 4, and RL-876 before it). A slot that
acquires any of them has overridden the ruling.

**Two of the four are held structurally; two are not, and that is the limit rather than a
gap to close here.** `backend/tests/test_bundle_slot.py` asserts this module's import roots
against an allowlist. That catches **poll** (a clock plus a task or thread) and **pub/sub**
(a broker client), because neither can be built without a dependency the check can see. It
does not catch the other two, and both escape for the same reason — they are pure data and
method surface, needing no import at all:

- **An environment pointer** is `dict[str, str]`, structurally identical to `_resolved`.
  The difference is entirely in what the key means, so no dependency-keyed check can
  separate a memo of a resolution already performed from a pointer to what should be live.
- **A refresh**, in the form the ruling itself expects, is a method a caller invokes.
  Clause 4's own note says *"WK-674 starts from a deploy-time push and argues its way to poll,
  not the reverse"* — which makes the push form the live one rather than a hypothetical,
  and a push is a call, not an import.

For those two the ruling is held by review, not by a check. Whoever adds a public method
here owes an answer to which of the four it is not.

**Failure posture: there is none to degrade to.** Unlike `DiffCache`, whose Redis outage
falls back to a recompute, this slot cannot fail independently of the process that owns
it — a miss is a miss and the caller hydrates. It is also **per worker and per process**:
nothing is shared, nothing is warmed at startup (that is FR-268's pre-warming, WK-674's),
and a fresh worker starts empty.
"""

from __future__ import annotations

from collections import OrderedDict
from uuid import UUID

from model_schema.refs import ArtifactRef
from pricing_core.rating.runtime import CompiledBundle

__all__ = ["BundleSlot", "HeldKey"]

_REFUSED_CAPACITY = 256

#: What identifies a held bundle: the workspace whose row was read, its content hash and the
#: payload digest that row records (`blob_sha256`, bare hex), together (`03` FR-243, ADR-2178,
#: ADR-2186).
HeldKey = tuple[UUID, str, str]

#: What identifies a memoed resolution: the workspace whose row was read and the canonical ref.
_MemoKey = tuple[UUID, str]


def _held_key(workspace_id: UUID, content_hash: str, payload_sha256: str) -> HeldKey:
    return (workspace_id, content_hash, payload_sha256)


def _memo_key(workspace_id: UUID, ref: ArtifactRef) -> _MemoKey:
    return (workspace_id, str(ref))


class BundleSlot:
    """A bounded, per-worker holding tier for hydrated bundles.

    Synchronous on purpose: `load_bundle` is synchronous and pure (RL-876), and the
    slot itself does no I/O, so an `async` surface here would only add await points to a
    path NFR-489 budgets in milliseconds.

    **Confined to one worker's event loop, and not safe under concurrent mutation from
    threads.** Every mutation is a plain dict write with no lock, so two threads calling
    `put` can leave `_forget` walking `_resolved` while the other mutates it — reproduced
    at 8 threads x 20k puts as `RuntimeError: OrderedDict mutated during iteration`.

    The blast radius is a failed request, never a wrong premium: the worst a torn `_forget`
    can leave behind is a memo entry whose bundle is already evicted, and that resolves to
    a `get` miss, which the caller must refuse. A lock is not taken because it would cost
    every request on a path NFR-489 budgets at 50 ms p99, to remove a race that cannot
    arise on a single event loop.

    **The precondition that makes that true is that callers are `async`.** FastAPI runs a
    plain `def` route handler in a threadpool, so a synchronous caller would put two
    threads on this object and reach the race above. Task 2B's route is `async def`; a
    later sync caller needs a lock added here first, and this paragraph is the notice.
    """

    def __init__(self, capacity: int = 1) -> None:
        """Hold at most `capacity` bundles, evicting least-recently-used.

        The default is 1 — the only value that cannot regress a worker's memory against
        holding none at all. Raising it is a measurement, not a preference (RL-882
        clause 3): it belongs with a figure from the latency harness in a
        `docs/research/` note.
        """
        if capacity < 1:
            raise ValueError(
                f"bundle slot capacity must be at least 1, not {capacity}. A slot that "
                "can hold nothing passes every hit test by never hitting, and reads as "
                "'the cache is not helping' rather than as a misconfiguration."
            )
        self._capacity = capacity
        #: (workspace, content hash, payload digest) -> bundle, most-recently-used last.
        self._held: OrderedDict[HeldKey, CompiledBundle] = OrderedDict()
        #: (workspace, canonical ref) -> the held key this worker resolved it to. Every entry
        #: points at a *held* bundle: `_forget` drops a key's refs when it is evicted,
        #: so the index cannot accumulate entries that could only ever produce a refusal.
        #:
        #: **Bounded by the refs pointing at held hashes, not by `capacity`.** Several
        #: refs to one stored row can share one held entry — a reader who sees `capacity` and
        #: assumes it caps this index too would be wrong. Each entry is two short strings and dies
        #: with its bundle, so this is a bound worth stating rather than a leak worth
        #: fixing. Capping it separately at `capacity` was rejected: at capacity 1 that
        #: would drop the first caller's degraded read while the bundle was still held
        #: (`test_two_refs_may_memo_the_same_bundle`).
        self._resolved: OrderedDict[_MemoKey, HeldKey] = OrderedDict()
        #: (workspace, content hash, payload digest) this worker has already audited a refusal of
        #: (DP-1, `03` NFR-498). It exists to write ONE Audit Event per process per workspace and
        #: pair, and for nothing else: a hash is not a validation (it covers the pins, not the
        #: carried Factor payloads), so no state here is ever read as "this hash is clean" — every
        #: hydrate runs the guard. Bounded; an evicted pair is audited once more, which is the
        #: safe direction. The digest is empty for a caller that holds none.
        self._refused: OrderedDict[HeldKey, None] = OrderedDict()
        #: Lookup tallies for FR-443 and `07` §4.6, since this process started. Two plain
        #: integers, read by the status route and by `/metrics` when they are read.
        #: **Read-only tallies, and none of the four mechanisms RL-882 clause 4 reserves**:
        #: they are not a refresh, a poll, a push or an environment pointer, nothing reads them
        #: back into a lookup, and they hold no ref, hash or bundle.
        # The counters assume `get` runs on the event loop's thread, not from `to_thread`.
        self._hits = 0
        self._misses = 0

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def hits(self) -> int:
        """`get` calls that found a held bundle (a lookup, not a request)."""
        return self._hits

    @property
    def misses(self) -> int:
        """`get` calls that found none. A miss on the score path is two lookups, because the
        path looks the slot up twice on a miss, so one such request adds two here. A lookup
        of a hash held under another payload digest is a miss."""
        return self._misses

    def get(
        self, workspace_id: UUID, content_hash: str, payload_sha256: str
    ) -> CompiledBundle | None:
        """The bundle `workspace_id` holds for the pair (`content_hash`, `payload_sha256`), or
        `None`. A hit is a use, so it counts for the recency order. Each call is one lookup and
        is tallied as a hit or a miss."""
        key = _held_key(workspace_id, content_hash, payload_sha256)
        held = self._held.get(key)
        if held is None:
            self._misses += 1
            return None
        self._hits += 1
        self._held.move_to_end(key)
        return held

    def put(
        self,
        workspace_id: UUID,
        ref: ArtifactRef,
        compiled: CompiledBundle,
        payload_sha256: str,
    ) -> None:
        """Hold `compiled` for `workspace_id` under its own hash and `payload_sha256`, and memo
        (`workspace_id`, `ref`) as resolving to that entry.

        Both indices are written by this one call, and that is the point: the memo exists
        only so the degraded read is reachable, and a caller that could hold a bundle
        without recording the ref it came from would leave NFR-497's path unreachable
        exactly when it is needed.
        """
        key = _held_key(workspace_id, compiled.content_hash, payload_sha256)
        self._held[key] = compiled
        self._held.move_to_end(key)
        self._resolved[_memo_key(workspace_id, ref)] = key
        while len(self._held) > self._capacity:
            evicted, _ = self._held.popitem(last=False)
            self._forget(evicted)

    def held_for(self, workspace_id: UUID, ref: ArtifactRef) -> tuple[str, str] | None:
        """The (content hash, payload digest) this worker resolved `ref` to for `workspace_id`,
        or `None` if it never did for that workspace.

        `None` is the honest answer for a ref this worker has not served, and the caller
        must refuse rather than reach for whatever it happens to be holding: serving a ref
        that was never resolved is not degradation, it is invention (RL-882's
        acceptance item 2).
        """
        key = self._resolved.get(_memo_key(workspace_id, ref))
        return None if key is None else (key[1], key[2])

    def discard(self, workspace_id: UUID, content_hash: str) -> None:
        """Drop every bundle `workspace_id` holds with `content_hash` and every ref memoed to
        one. A refused bundle must not stay held under a hash a degraded read could serve it by;
        the refusal knows the hash, and dropping each payload held under it is the safe
        direction."""
        for key in [k for k in self._held if k[0] == workspace_id and k[1] == content_hash]:
            del self._held[key]
            self._forget(key)

    def first_refusal(
        self, workspace_id: UUID, content_hash: str, payload_sha256: str | None
    ) -> bool:
        """Record a refusal of `content_hash` with `payload_sha256` (none: the hash alone) for
        `workspace_id`; `True` only the first time in this process for that workspace and pair."""
        key = _held_key(workspace_id, content_hash, payload_sha256 or "")
        if key in self._refused:
            return False
        self._refused[key] = None
        while len(self._refused) > _REFUSED_CAPACITY:
            self._refused.popitem(last=False)
        return True

    def unrecord_refusal(
        self, workspace_id: UUID, content_hash: str, payload_sha256: str | None
    ) -> None:
        """Undo `first_refusal` when its audit write failed, so the next refusal retries it."""
        self._refused.pop(_held_key(workspace_id, content_hash, payload_sha256 or ""), None)

    def _forget(self, key: HeldKey) -> None:
        """Drop every ref memoed to an evicted key, so `held_for` and `get` agree."""
        for ref in [r for r, k in self._resolved.items() if k == key]:
            del self._resolved[ref]
