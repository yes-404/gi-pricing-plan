"""The per-worker bundle slot (WK-671 Slice 2 Task 2A, RL-882).

The slot is the first in-process cache in this backend, so these tests pin the four
properties the ruling names and nothing else: it holds a hydrated `CompiledBundle` so a
second request for the same bundle does not re-hydrate; the **held index** is bounded by a
**count**, evicting least-recently-used — the memo is bounded differently, and
`test_evicting_a_bundle_forgets_the_refs_that_pointed_at_it` says how; it memoises the
ref → hash resolution this worker itself performed, which is what makes NFR-497's
degraded read reachable at all; and it
acquires none of the four mechanisms RL-882 clause 4 reserves for WK-674.

The end-to-end degraded read — a second request for an already-served ref answered 200
with the rating-version load patched to raise — is Task 2B's, over HTTP. What is provable
here is the slot half: the memo exists, it never answers for a ref this worker has not
resolved, and it never outlives the bundle it points at.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.platform import bundle_slot as bundle_slot_module
from app.platform.bundle_slot import BundleSlot
from model_schema.rating import RatingAlgorithm
from model_schema.refs import ArtifactRef
from pricing_core.rating.runtime import CompiledBundle

# --------------------------------------------------------------------------------------
# Fixtures. The slot stores `CompiledBundle`s and never looks inside one, so these are
# real instances of the shipped frozen dataclass with a minimal but *valid*
# `RatingAlgorithm` — not a stand-in, so a future field addition breaks here loudly.
# --------------------------------------------------------------------------------------

_ALGORITHM_PAYLOAD: dict[str, Any] = {
    "slug": "bundle-slot-fixture",
    "version": 1,
    "input_contract": [
        {
            "name": "risk_premium_minor",
            "type": "int",
            "nullable": False,
            "min": 0,
            "max": 1_000_000,
        }
    ],
    "outputs": [{"name": "payable_premium_minor", "type": "money_minor", "required": True}],
    "steps": [
        {
            "step_id": "s_in",
            "type": "input",
            "label": "Risk premium",
            "input_name": "risk_premium_minor",
            "on_missing": "error",
            "produces": "risk_premium_minor",
        },
        {
            "step_id": "s_out",
            "type": "output",
            "label": "Payable premium",
            "output_name": "payable_premium_minor",
            "rounding": {"mode": "half_even", "dp": 0},
            "consumes": ["risk_premium_minor"],
        },
    ],
    "sub_graphs": [],
}


def _compiled(content_hash: str) -> CompiledBundle:
    """A `CompiledBundle` carrying `content_hash`.

    `decision` is a sentinel: it is the ZEN handle in production and the slot never
    touches it, so hydrating a real engine here would test the engine rather than the
    slot.
    """
    return CompiledBundle(
        content_hash=content_hash,
        decision=object(),
        algorithm=RatingAlgorithm.model_validate(_ALGORITHM_PAYLOAD),
        boosters={},
    )


#: The payload digest every fixture below is stored under, unless a test gives its own.
DIGEST = "d" * 64
#: The workspace every direct slot call in this file reads and writes for.
WS = UUID(int=1)


def _ref(version: int) -> ArtifactRef:
    return ArtifactRef.model_validate(f"rating_version:motor-slot-fixture@{version}")


class _Hydrations:
    """Counts how often the caller had to hydrate — the miss path of Task 2B step 5.

    The slot itself never hydrates (`load_bundle` stays the caller's, and RL-876 keeps
    it pure), so "returned without re-hydrating" is only observable from the outside, in
    the shape the route will actually use it.
    """

    def __init__(self, slot: BundleSlot) -> None:
        self.slot = slot
        self.count = 0

    def serve(self, ref: ArtifactRef, content_hash: str) -> CompiledBundle:
        held = self.slot.get(WS, content_hash, DIGEST)
        if held is None:
            self.count += 1
            held = _compiled(content_hash)
        self.slot.put(WS, ref, held, DIGEST)
        return held


# --------------------------------------------------------------------------------------
# Holding and reuse (FR-243: a `CompiledBundle` is held per worker process).
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-243")
def test_a_held_bundle_is_returned_without_rehydrating() -> None:
    """The point of the slot: hydration happens once per bundle per worker.

    `predict_gbm` deserialises a fresh booster handle on every call, so without this the
    50 ms of NFR-489 pays for a deserialise it did not need.
    """
    hydrations = _Hydrations(BundleSlot(capacity=1))

    first = hydrations.serve(_ref(1), "hash-a")
    second = hydrations.serve(_ref(1), "hash-a")

    assert second is first
    assert hydrations.count == 1


@pytest.mark.req("FR-243")
def test_at_capacity_one_a_second_hash_evicts_the_first() -> None:
    """Bounded by a count, and at the default capacity of 1 that bound is replacement."""
    slot = BundleSlot(capacity=1)

    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)
    slot.put(WS, _ref(2), _compiled("hash-b"), DIGEST)

    assert slot.get(WS, "hash-b", DIGEST) is not None
    assert slot.get(WS, "hash-a", DIGEST) is None


@pytest.mark.req("FR-243")
def test_eviction_is_least_recently_used_not_insertion_order() -> None:
    """LRU, not FIFO — a first-in-first-out slot passes the capacity-1 test above.

    At capacity 2, holding A then B and then *reading* A must evict B on the next
    insert. A FIFO implementation evicts A and fails here, which is the whole point of
    the case.
    """
    slot = BundleSlot(capacity=2)

    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)
    slot.put(WS, _ref(2), _compiled("hash-b"), DIGEST)
    assert slot.get(WS, "hash-a", DIGEST) is not None  # A is now the most recently used
    slot.put(WS, _ref(3), _compiled("hash-c"), DIGEST)

    assert slot.get(WS, "hash-a", DIGEST) is not None
    assert slot.get(WS, "hash-c", DIGEST) is not None
    assert slot.get(WS, "hash-b", DIGEST) is None


# --------------------------------------------------------------------------------------
# The ref -> hash memo (RL-882 clause 5; NFR-497's degraded read).
# --------------------------------------------------------------------------------------


@pytest.mark.req("NFR-497")
def test_a_served_ref_resolves_to_its_hash_without_a_metadata_read() -> None:
    """RL-882 clause 5's second index, and why the slot needs one.

    A slot keyed only by `content_hash` cannot be reached when metadata storage is down,
    because the request carries a `rating_version_ref` and ref -> `Bundle` -> hash *is*
    a metadata read. The memo records the resolution this worker itself performed, so the
    degraded path needs no database at all.
    """
    slot = BundleSlot(capacity=1)
    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)

    assert slot.held_for(WS, _ref(1)) == ("hash-a", DIGEST)
    assert slot.get(WS, "hash-a", DIGEST) is not None


@pytest.mark.req("NFR-497")
def test_an_unserved_ref_resolves_to_nothing() -> None:
    """Negative: the slot never invents a resolution.

    RL-882's acceptance item 2 is overridden by any build that serves a ref it has
    never resolved while metadata storage is down — "that is not degradation, it is
    invention". A worker that has served version 1 knows nothing about version 2, even
    though it holds a bundle.
    """
    slot = BundleSlot(capacity=1)
    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)

    assert slot.held_for(WS, _ref(2)) is None


@pytest.mark.req("NFR-497")
def test_evicting_a_bundle_forgets_the_refs_that_pointed_at_it() -> None:
    """A resolvable ref always has its bundle: `held_for` and `get` never disagree.

    A memo outliving its bundle would be an entry that can only ever produce a refusal.
    That is what this forbids, and it is *all* it forbids.

    **The two indices are not bounded the same way, and an earlier version of this
    docstring claimed they were.** `_held` is capped at `capacity`; `_resolved` is not.
    Several refs can point at one held bundle — several refs to one stored row, which is
    held once under its pair — so at capacity 1 the memo can hold many entries at once: 50,000
    distinct refs resolving to one held bundle keeps 50,000 memo entries, every one of
    them valid and none of them capped. What this test pins is the property that does
    hold — every entry dies with its bundle — not a symmetry that does not.
    """
    slot = BundleSlot(capacity=1)
    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)
    slot.put(WS, _ref(2), _compiled("hash-b"), DIGEST)

    assert slot.held_for(WS, _ref(1)) is None
    assert slot.held_for(WS, _ref(2)) == ("hash-b", DIGEST)


@pytest.mark.req("NFR-497")
def test_two_refs_may_memo_the_same_bundle() -> None:
    """Two refs to one stored row resolve to one held bundle (the pair is held once).

    Both refs must resolve, and evicting the bundle must forget both — a per-hash memo
    that held only the last ref would silently drop the first caller's degraded read.
    """
    slot = BundleSlot(capacity=2)
    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)
    slot.put(WS, _ref(2), _compiled("hash-a"), DIGEST)

    assert slot.held_for(WS, _ref(1)) == ("hash-a", DIGEST)
    assert slot.held_for(WS, _ref(2)) == ("hash-a", DIGEST)

    slot.put(WS, _ref(3), _compiled("hash-b"), DIGEST)
    slot.put(WS, _ref(4), _compiled("hash-c"), DIGEST)

    assert slot.held_for(WS, _ref(1)) is None
    assert slot.held_for(WS, _ref(2)) is None


# --------------------------------------------------------------------------------------
# RL-882 clause 3 (capacity is a count, default 1) and clause 4 (four exclusions).
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-243")
def test_capacity_is_a_count_defaulting_to_one() -> None:
    """Clause 3: a count, not a byte budget, and 1 until a measurement raises it.

    Nothing in this repository measures a hydrated `CompiledBundle`'s footprint — NFR-492
    permits 500 MB including boosters — so a byte bound would be an estimate wearing a
    number's clothes, and 1 is the only default that cannot regress a worker's memory
    against holding none at all.
    """
    assert Settings().bundle_slot_capacity == 1


@pytest.mark.req("FR-243")
@pytest.mark.parametrize("capacity", [0, -1])
def test_a_slot_that_can_hold_nothing_is_refused(capacity: int) -> None:
    """Negative: capacity 0 would be a slot that silently holds nothing.

    It would pass every hit test by never hitting, and read as "the cache is not helping"
    rather than as a misconfiguration. Refused in both places it can be set.
    """
    with pytest.raises(ValueError, match="capacity must be at least 1"):
        BundleSlot(capacity=capacity)
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        Settings(bundle_slot_capacity=capacity)


@pytest.mark.req("FR-443")
def test_the_slot_tallies_lookups_not_requests() -> None:
    """`07` §4.6: the unit is a lookup. A miss on the score path is two lookups, so one
    request that misses adds two to `misses`; `put`, `held_for` and `discard` are no lookup."""
    slot = BundleSlot(capacity=1)
    assert (slot.hits, slot.misses) == (0, 0)

    assert slot.get(WS, "hash-a", DIGEST) is None
    assert slot.get(WS, "hash-a", DIGEST) is None
    assert (slot.hits, slot.misses) == (0, 2)

    slot.put(WS, _ref(1), _compiled("hash-a"), DIGEST)
    assert slot.held_for(WS, _ref(1)) == ("hash-a", DIGEST)
    assert (slot.hits, slot.misses) == (0, 2)

    assert slot.get(WS, "hash-a", DIGEST) is not None
    assert (slot.hits, slot.misses) == (1, 2)
    slot.discard(WS, "hash-a")
    assert (slot.hits, slot.misses) == (1, 2)


@pytest.mark.req("FR-443")
def test_the_tally_changes_nothing_a_lookup_returns() -> None:
    """The counters are read-only tallies: given the same sequence, a slot whose counters are
    read after every step returns what a slot whose counters are never read returns, and the
    counters are not assignable from outside."""
    read, unread = BundleSlot(capacity=2), BundleSlot(capacity=2)
    lookups: tuple[list[str | None], list[str | None]] = ([], [])

    def step(slot: BundleSlot, seen: list[str | None], *, observe: bool) -> None:
        for number in (1, 2, 3):  # the third put evicts the least recently used
            slot.put(WS, _ref(number), _compiled(f"hash-{number}"), DIGEST)
            if number == 2:
                slot.get(WS, "hash-1", DIGEST)  # a use: hash-2 is now the older
        for name in ("hash-1", "hash-2", "hash-3", "hash-absent"):
            held = slot.get(WS, name, DIGEST)
            seen.append(held.content_hash if held else None)
            if observe:
                _ = (slot.hits, slot.misses)

    step(read, lookups[0], observe=True)
    step(unread, lookups[1], observe=False)

    assert lookups[0] == lookups[1]
    assert lookups[0] == ["hash-1", None, "hash-3", None]  # the sequence does evict
    with pytest.raises(AttributeError):
        read.hits = 5  # type: ignore[misc]


def _imported_roots(source: str) -> set[str]:
    """The top-level package of every import in `source`.

    A relative import is reported as `.` rather than resolved: it cannot appear in this
    module legitimately, and silently skipping it would leave the check with a hole
    exactly the shape of the thing it exists to catch.
    """
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                roots.add(".")
            elif node.module:
                roots.add(node.module.split(".")[0])
    return roots


#: Everything the slot may reach. Each of RL-882 clause 4's four reserved mechanisms
#: needs something outside it: a poll needs a clock and a task or thread (`asyncio`,
#: `threading`, `time`), a pub/sub subscription needs a broker client (`redis`), an
#: environment pointer needs the metadata store (`sqlalchemy`, `app.db`), and a refresh
#: trigger needs at least one of those. None can be added invisibly. `uuid` is the type of
#: the workspace in the keys (ADR-2186): a value type, with no clock, task, client or store.
_PERMITTED_IMPORT_ROOTS = frozenset(
    {"__future__", "collections", "typing", "uuid", "model_schema", "pricing_core"}
)


def _module_source() -> str:
    """The slot module's own source, located through the imported module.

    Read from `__file__` rather than from a path spelled out here, so moving the module
    cannot leave this check silently reading a file that no longer exists.
    """
    assert bundle_slot_module.__file__ is not None
    return Path(bundle_slot_module.__file__).read_text()


@pytest.mark.req("FR-243")
def test_the_slot_reaches_no_broker_scheduler_or_metadata_store() -> None:
    """RL-882 clause 4: no refresh, no poll, no pub/sub, no environment pointer.

    All four are WK-674's, and a slot that acquires any of them has overridden the ruling.
    None can be built out of nothing, so this checks for the dependency each would need
    rather than for a method named `refresh` — a name the violating code is free not to
    use.
    """
    assert _imported_roots(_module_source()) <= _PERMITTED_IMPORT_ROOTS


def _violations() -> Iterable[str]:
    """Deliberately broken inputs for the check above, one per reserved mechanism."""
    yield "import asyncio"
    yield "import threading"
    yield "import redis.asyncio"
    yield "from sqlalchemy.ext.asyncio import AsyncSession"
    yield "from app.db.session import get_session"
    yield "from .diff_cache import DiffCache"


@pytest.mark.req("FR-243")
@pytest.mark.parametrize("statement", list(_violations()))
def test_the_clause_four_check_fails_on_a_broken_module(statement: str) -> None:
    """Positive control, run through the check's own extraction rather than a lookalike.

    A structural check that has never printed a failure has not been tested, and this one
    guards a rule whose violations are all additions — so the control adds each of them
    to the real module's source and requires the assertion to go red.
    """
    assert not _imported_roots(f"{_module_source()}\n{statement}\n") <= _PERMITTED_IMPORT_ROOTS


# --------------------------------------------------------------------------------------
# What identifies a held bundle: the content hash and the payload digest, together (ADR-2178).
# --------------------------------------------------------------------------------------

_DIGEST_X = "1" * 64
_DIGEST_Y = "2" * 64


@pytest.mark.req("FR-243")
@pytest.mark.parametrize("first", ["x", "y"])
def test_two_payloads_under_one_content_hash_are_two_held_bundles_in_either_order(
    first: str,
) -> None:
    """Capacity 1, one content hash, two payload digests: the bundle held answers only the pair
    it was put under, and the ref memo names that pair. Both orders."""
    digests = {"x": _DIGEST_X, "y": _DIGEST_Y}
    refs = {"x": _ref(1), "y": _ref(2)}
    bundles = {"x": _compiled("hash-same"), "y": _compiled("hash-same")}
    order = [first, "y" if first == "x" else "x"]
    slot = BundleSlot(capacity=1)
    for index, name in enumerate(order):
        other = order[1 - index]
        slot.put(WS, refs[name], bundles[name], digests[name])
        assert slot.get(WS, "hash-same", digests[other]) is None
        assert slot.get(WS, "hash-same", digests[name]) is bundles[name]
        assert slot.held_for(WS, refs[name]) == ("hash-same", digests[name])
        assert slot.held_for(WS, refs[other]) is None  # the first one was evicted with its memo


@pytest.mark.req("FR-243")
def test_a_refused_content_hash_drops_every_payload_held_under_it() -> None:
    slot = BundleSlot(capacity=3)
    slot.put(WS, _ref(1), _compiled("hash-same"), _DIGEST_X)
    slot.put(WS, _ref(2), _compiled("hash-same"), _DIGEST_Y)
    slot.put(WS, _ref(3), _compiled("hash-other"), _DIGEST_X)
    assert slot.get(WS, "hash-same", _DIGEST_Y) is not None
    slot.discard(WS, "hash-same")
    assert slot.get(WS, "hash-same", _DIGEST_X) is None
    assert slot.get(WS, "hash-same", _DIGEST_Y) is None
    assert slot.held_for(WS, _ref(2)) is None
    assert slot.get(WS, "hash-other", _DIGEST_X) is not None


@pytest.mark.req("FR-443")
def test_a_lookup_of_a_held_hash_under_another_digest_is_a_miss() -> None:
    """`07` §5.1 (amended 2026-11-24, #1947): the slot is keyed by the pair, so the bundle asked
    for is not held when its hash is held under another digest. It is a miss in the tally too."""
    slot = BundleSlot(capacity=1)
    slot.put(WS, _ref(1), _compiled("hash-same"), _DIGEST_X)
    assert (slot.hits, slot.misses) == (0, 0)
    assert slot.get(WS, "hash-same", _DIGEST_Y) is None
    assert (slot.hits, slot.misses) == (0, 1)
    assert slot.get(WS, "hash-same", _DIGEST_X) is not None
    assert (slot.hits, slot.misses) == (1, 1)


@pytest.mark.req("NFR-497")
async def test_evicting_one_of_two_pairs_under_one_hash_keeps_the_others_memo_and_degraded_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two stored rows with one content hash and two payload digests are two held entries
    (ADR-2178). Evicting one forgets its memo only: the other's `held_for`, `get` and degraded
    read (the store down) are untouched."""
    from app.api import score

    slot = BundleSlot(capacity=2)
    held_x, held_y = _compiled("hash-same"), _compiled("hash-same")
    slot.put(WS, _ref(1), held_x, _DIGEST_X)
    slot.put(WS, _ref(2), held_y, _DIGEST_Y)
    slot.put(WS, _ref(3), _compiled("hash-other"), DIGEST)  # evicts the oldest: ("hash-same", X)

    assert slot.held_for(WS, _ref(1)) is None
    assert slot.held_for(WS, _ref(2)) == ("hash-same", _DIGEST_Y)
    assert slot.get(WS, "hash-same", _DIGEST_X) is None
    assert slot.get(WS, "hash-same", _DIGEST_Y) is held_y

    async def store_down(*_a: Any, **_k: Any) -> Any:
        raise ConnectionError("metadata store down")

    monkeypatch.setattr(score, "_read_row", store_down)
    served = await score._compiled_held_for(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        slot,
        database=None,  # type: ignore[arg-type]
        workspace_id=WS,
        ref=_ref(2),
    )
    assert served == (held_y, _DIGEST_Y)
