"""WK-2113 S3: `hydrate` is the one hydration point for a stored Bundle (FD-1495 B1).

No database: the audit write is captured, so these run in the small lane. Pins, in order:

* a refused load is a 409 problem with the named code (DP-2), never a raw `CodedError`;
* ONE Audit Event per process per hash (DP-1), written in its own `unit_of_work`, while every
  request is still refused: the refused-hash memo de-duplicates the event and decides nothing;
* the refused hash is not left in the slot, and `_compiled_for`'s "store down" degradation
  cannot serve it (a HELD refused bundle is planted);
* the census: `hydrate` is the only caller of `load_bundle` and `_fetch_held` the only
  `slot.put` caller under `backend/src` (instrument proven by a planted second caller).
"""

from __future__ import annotations

import ast
import json
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from backend.tests.test_held_bundle_answers_only_when_the_row_is_unreadable import (
    _MALFORMED_METADATA,
    assert_no_exception_text,
)

from app.api import score
from app.errors import PlatformError
from app.platform import bundle_hydration
from app.platform.bundle_hydration import LOAD_GUARD_CODES, REFUSAL_ACTION, hydrate
from app.platform.bundle_slot import BundleSlot
from model_schema import ArtifactRef, Grouping, GroupingMethod, UnseenLevelBehaviour
from pricing_core.rating.compile import Bundle
from pricing_core.rating.runtime import load_bundle
from pricing_core.safe_error import CodedError

FIXTURES = Path(__file__).parent / "fixtures" / "stored_bundles"
SRC = Path(__file__).resolve().parents[1] / "src"
CODE = "CONTROL_FACTOR_IN_RATEABLE_PATH"
REF = ArtifactRef(type="rating_version", slug="rv-offender", version=1)
DIGEST = "d" * 64
#: The workspace the held bundle and its refusal belong to.
WS = UUID(int=1)


def _bundle(name: str) -> Bundle:
    return Bundle.model_validate_json((FIXTURES / name).read_text())


class _FakeDatabase:
    """Only `unit_of_work` is used by `hydrate`; each entry is one transaction."""

    def __init__(self) -> None:
        self.transactions = 0

    @asynccontextmanager
    async def unit_of_work(self) -> AsyncIterator[object]:
        self.transactions += 1
        yield object()


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    recorded: list[dict[str, Any]] = []

    async def record(_session: object, **fields: Any) -> None:
        recorded.append(fields)

    monkeypatch.setattr(bundle_hydration.audit, "record", record)
    return recorded


async def _refused(
    slot: BundleSlot,
    database: _FakeDatabase,
    name: str = "offender.bundle.json",
    payload_sha256: str | None = None,
):
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            _bundle(name),
            slot=slot,
            database=database,  # type: ignore[arg-type]
            workspace_id=WS,
            ref=REF,
            payload_sha256=payload_sha256,
        )
    return refused.value


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_refused_load_is_a_409_problem_with_the_code_and_one_audit_event(
    events: list[dict[str, Any]],
) -> None:
    database = _FakeDatabase()
    error = await _refused(BundleSlot(), database)
    assert (error.code, error.status_code) == (CODE, 409)
    detail = str(error)
    for needle in (str(REF), "yoa", "region_x_yoa"):
        assert needle in detail
    assert _bundle("offender.bundle.json").content_hash in detail
    assert len(events) == 1
    assert database.transactions == 1
    event = events[0]
    assert event["action"] == REFUSAL_ACTION
    assert event["entity_ref"] == str(REF)
    assert event["before"] is None
    assert "yoa" in event["after"]["refusal"]
    assert event["after"]["note"] == "first refusal in this worker"


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_a_repeat_is_refused_again_but_audited_once_per_process(
    events: list[dict[str, Any]],
) -> None:
    slot, database = BundleSlot(), _FakeDatabase()
    first = await _refused(slot, database)
    second = await _refused(slot, database)
    assert (second.code, second.status_code) == (first.code, first.status_code)
    assert len(events) == 1, "DP-1: one event per process per hash"
    # A different process (a fresh slot) audits it again.
    await _refused(BundleSlot(), database)
    assert len(events) == 2


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("NFR-498")
@pytest.mark.asyncio
async def test_two_payloads_under_one_hash_are_each_audited_once_per_process(
    events: list[dict[str, Any]],
) -> None:
    """D-B3: a held bundle is identified by (content hash, payload digest), so each payload's
    refusal is one event, and the event names its own digest beside the hash."""
    slot, database = BundleSlot(), _FakeDatabase()
    first_digest, second_digest = "a" * 64, "b" * 64
    await _refused(slot, database, payload_sha256=first_digest)
    await _refused(slot, database, payload_sha256=second_digest)
    assert [e["after"]["payload_sha256"] for e in events] == [first_digest, second_digest]
    assert {e["after"]["bundle_hash"] for e in events} == {
        _bundle("offender.bundle.json").content_hash
    }
    # A repeat of either payload is refused again and audited no more.
    await _refused(slot, database, payload_sha256=first_digest)
    await _refused(slot, database, payload_sha256=second_digest)
    assert len(events) == 2


@pytest.mark.req("FR-243")
@pytest.mark.req("FR-268")
@pytest.mark.asyncio
async def test_a_prepare_digest_that_disagrees_is_refused_and_audited_once(
    events: list[dict[str, Any]],
) -> None:
    """D-B4: PREPARE's digest against the digest the bundle is held under. A disagreement is
    `BUNDLE_HASH_MISMATCH` (500) and one audit event naming the held digest; a repeat is refused
    again and audited no more; an agreeing digest is no refusal."""
    slot, database = BundleSlot(), _FakeDatabase()
    content_hash = _bundle("clean.bundle.json").content_hash

    async def verify(held: str | None, named: str) -> None:
        await bundle_hydration.verify_prepare_digest(
            held=held,
            named=named,
            content_hash=content_hash,
            slot=slot,
            database=database,  # type: ignore[arg-type]
            workspace_id=WS,
            ref=REF,
        )

    await verify(DIGEST, DIGEST)
    assert events == []
    for _ in range(2):
        with pytest.raises(PlatformError) as refused:
            await verify(DIGEST, "e" * 64)
        assert (refused.value.code, refused.value.status_code) == ("BUNDLE_HASH_MISMATCH", 500)
    assert len(events) == 1, "one refusal per process per pair, as every other load refusal"
    assert events[0]["action"] == REFUSAL_ACTION
    assert events[0]["after"]["bundle_hash"] == content_hash
    assert events[0]["after"]["payload_sha256"] == DIGEST
    assert "e" * 64 not in str(events[0]["after"])


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_the_memo_never_makes_a_hash_clean(events: list[dict[str, Any]]) -> None:
    """A hash covers the pins, not the carried payloads: the clean twin shares the offender's
    hash, and having refused the one must not excuse (or refuse) the other without the guard."""
    slot, database = BundleSlot(), _FakeDatabase()
    await _refused(slot, database)
    clean = _bundle("clean.bundle.json")
    assert clean.content_hash == _bundle("offender.bundle.json").content_hash
    compiled = await hydrate(
        clean,
        slot=slot,
        database=database,  # type: ignore[arg-type]
        workspace_id=uuid4(),
        ref=REF,
    )
    assert compiled.content_hash == clean.content_hash
    assert len(events) == 1


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_an_audit_write_that_fails_is_retried_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(_session: object, **_fields: Any) -> None:
        raise RuntimeError("audit store down")

    monkeypatch.setattr(bundle_hydration.audit, "record", broken)
    slot, database = BundleSlot(), _FakeDatabase()
    with pytest.raises(RuntimeError, match="audit store down"):
        await _refused(slot, database)
    assert slot.first_refusal(WS, _bundle("offender.bundle.json").content_hash, None) is True


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("NFR-497")
@pytest.mark.asyncio
async def test_a_held_refused_bundle_is_evicted_and_not_served_when_the_store_is_down(
    events: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Condition (3), finding (1): `_compiled_for` serves the slot's held bundle when the
    metadata store fails with a raw exception. A refused hash must not be in the slot to serve."""
    slot, database = BundleSlot(), _FakeDatabase()
    offender = _bundle("offender.bundle.json")
    held = load_bundle(_bundle("clean.bundle.json"))  # same hash: a pre-guard hold, planted
    slot.put(WS, REF, held, DIGEST)
    assert slot.held_for(WS, REF) == (offender.content_hash, DIGEST)

    await _refused(slot, database)  # the refusal evicts the hash and its ref memo
    assert slot.get(WS, offender.content_hash, DIGEST) is None
    assert slot.held_for(WS, REF) is None

    async def store_down(*_a: Any, **_k: Any) -> Any:
        raise ConnectionError("metadata store down")

    monkeypatch.setattr(score, "_read_row", store_down)
    with pytest.raises(ConnectionError):
        await score._compiled_for(
            database,
            None,
            slot,
            database=database,  # type: ignore[arg-type]
            workspace_id=WS,
            ref=REF,
        )


# --------------------------------------------------------------------------------------
# The census (condition 3(i)): by AST, over backend/src.
# --------------------------------------------------------------------------------------


def _callers(root: Path, name: str, receiver: str | None) -> list[tuple[str, str]]:
    """(file, enclosing function) of every call of `name` (bare, or `<receiver>.name`)."""
    found: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())

        def visit(node: ast.AST, function: str, path: Path = path) -> None:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                function = node.name
            if isinstance(node, ast.Call):
                target = node.func
                if receiver is None and isinstance(target, ast.Name) and target.id == name:
                    found.append((str(path.relative_to(root)), function))
                if (
                    receiver is not None
                    and isinstance(target, ast.Attribute)
                    and target.attr == name
                    and isinstance(target.value, ast.Name)
                    and target.value.id == receiver
                ):
                    found.append((str(path.relative_to(root)), function))
            for child in ast.iter_child_nodes(node):
                visit(child, function, path)

        visit(tree, "<module>")
    return found


@pytest.mark.req("FR-243")
def test_hydrate_is_the_only_caller_of_load_bundle_and_fetch_bundle_the_only_slot_put() -> None:
    assert _callers(SRC, "load_bundle", None) == [("app/platform/bundle_hydration.py", "hydrate")]
    # Two sites, both in `_fetch_held` (the pair-returning core `_fetch_bundle` calls): the
    # slot-hit memo refresh and the post-hydrate put.
    assert _callers(SRC, "put", "slot") == [("app/api/score.py", "_fetch_held")] * 2


@pytest.mark.req("FR-243")
def test_the_census_sees_a_planted_second_caller(tmp_path: Path) -> None:
    """Instrument proof: a scratch copy with one planted `load_bundle(` and one `slot.put(`."""
    copy = tmp_path / "src"
    shutil.copytree(SRC, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "app" / "planted.py").write_text(
        "def sneaky(bundle, slot, ref, digest):\n"
        "    compiled = load_bundle(bundle)\n"
        "    slot.put(ref, compiled, digest)\n"
    )
    assert ("app/planted.py", "sneaky") in _callers(copy, "load_bundle", None)
    assert ("app/planted.py", "sneaky") in _callers(copy, "put", "slot")


#: The one caller of `hydrate` that holds no payload digest, with its reason: it compiles the
#: bundle in memory, so there are no stored bytes to digest (`03` `rating_version.load_refused`).
_HYDRATE_WITHOUT_DIGEST = {
    (
        "app/worker/dislocation_handlers.py",
        "_exact_twin",
    ): "an in-memory compile has no stored bytes",
}


def _hydrate_calls(root: Path) -> dict[tuple[str, str], list[bool]]:
    """(file, enclosing function) -> for each call of `hydrate`, whether it passes the digest."""
    found: dict[tuple[str, str], list[bool]] = {}
    for path in sorted(root.rglob("*.py")):

        def visit(node: ast.AST, function: str, path: Path = path) -> None:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                function = node.name
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "hydrate"
            ):
                passes = any(k.arg == "payload_sha256" for k in node.keywords)
                found.setdefault((str(path.relative_to(root)), function), []).append(passes)
            for child in ast.iter_child_nodes(node):
                visit(child, function, path)

        visit(ast.parse(path.read_text()), "<module>")
    return found


def _hydrate_without_a_reason(root: Path) -> list[tuple[str, str]]:
    return [
        site
        for site, calls in _hydrate_calls(root).items()
        if not all(calls) and site not in _HYDRATE_WITHOUT_DIGEST
    ]


@pytest.mark.req("FR-243")
def test_every_hydrate_caller_passes_the_payload_digest_or_is_listed_with_its_reason() -> None:
    calls = _hydrate_calls(SRC)
    assert _hydrate_without_a_reason(SRC) == []
    # A listed caller is real and is the one that does not pass it.
    for site in _HYDRATE_WITHOUT_DIGEST:
        assert calls[site] == [False], site
    assert {site for site, calls_ in calls.items() if all(calls_)} == {
        ("app/api/score.py", "_fetch_held"),
        ("app/platform/bundle_hydration.py", "revalidate"),
        ("app/worker/dislocation_handlers.py", "_compiled"),
        ("app/worker/rating_handlers.py", "prepare"),
    }


@pytest.mark.req("FR-243")
def test_the_hydrate_census_sees_a_planted_caller_without_the_digest(tmp_path: Path) -> None:
    """Instrument proof: one planted `hydrate(` with no keyword is found."""
    copy = tmp_path / "src"
    shutil.copytree(SRC, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "app" / "planted.py").write_text(
        "async def sneaky(bundle, slot):\n    return await hydrate(bundle, slot=slot)\n"
    )
    assert ("app/planted.py", "sneaky") in _hydrate_without_a_reason(copy)


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("NFR-498")
@pytest.mark.asyncio
async def test_a_governance_refusal_is_never_deduplicated_and_names_the_acting_principal(
    events: list[dict[str, Any]],
) -> None:
    """Amendment 3 (b) without a database: a refused deploy, a refused score, a second refused
    deploy, a repeated score = three events, the two deploys as the acting principal."""
    from model_schema import ActorKind, Principal

    slot, database = BundleSlot(), _FakeDatabase()
    actor = Principal(kind=ActorKind.USER, id=uuid4(), display="deployer")
    requester = Principal(kind=ActorKind.USER, id=uuid4(), display="scorer")

    async def refuse(**extra: Any) -> None:
        with pytest.raises(PlatformError):
            await hydrate(
                _bundle("offender.bundle.json"),
                slot=slot,
                database=database,  # type: ignore[arg-type]
                workspace_id=WS,
                ref=REF,
                **extra,
            )

    await refuse(acting=actor)
    await refuse(requester=requester)
    await refuse(acting=actor)
    await refuse(requester=requester)
    assert len(events) == 3
    assert [e["actor"].id for e in events if e["actor"] is actor] == [actor.id, actor.id]
    scored = [e for e in events if e["actor"] is not actor]
    assert scored[0]["after"]["requested_by"] == str(requester.id)
    assert "requested_by" not in events[0]["after"]


def _unproducible_bundle() -> Bundle:
    """The clean bundle, its `region` Factor made a Grouping onto `A`/`B`, and its fit naming a
    cell `region_x_yoa[C | 2011]` that Grouping cannot produce: a Bundle stored before FR-193's
    load check, which priced that term at 0 on every quote."""
    raw = json.loads((FIXTURES / "clean.bundle.json").read_text())
    payloads = raw["resolved_payloads"]
    region = payloads["factor:region@1"]
    grouping = Grouping(
        id=uuid4(),
        slug="region-ab",
        dataset_id=region["dataset_id"],
        version=1,
        column="region",
        method=GroupingMethod.MANUAL,
        mapping={"A": "A", "B": "B"},
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
    )
    region.update(type="grouping", grouping_id=str(grouping.id))
    payloads["grouping:region-ab@1"] = grouping.model_dump(mode="json")
    coefficients = payloads["model:motor-freq-glm@1"]["fit_result"]["coefficients"]
    stray = dict(coefficients[-1], term="region_x_yoa[C | 2011]")
    coefficients.append(stray)
    return Bundle.model_validate(raw)


_MODEL = "model:motor-freq-glm@1"


def _clean_raw() -> dict[str, Any]:
    return json.loads((FIXTURES / "clean.bundle.json").read_text())


def _unpinned_step_bundle() -> Bundle:
    """`check_step_refs_pinned`'s raise: the `model_call` step's model is not in the pins."""
    raw = _clean_raw()
    raw["pins"]["models"] = []
    return Bundle.model_validate(raw)


def _step_model_not_carried_bundle() -> Bundle:
    """`_load_boosters`'s raise: the step names a model the Bundle does not carry."""
    raw = _clean_raw()
    del raw["resolved_payloads"][_MODEL]
    return Bundle.model_validate(raw)


def _drop_payloads(prefix: str) -> Callable[[], Bundle]:
    def build() -> Bundle:
        raw = _clean_raw()
        payloads = raw["resolved_payloads"]
        for key in [k for k in payloads if k.startswith(prefix)]:
            del payloads[key]
        return Bundle.model_validate(raw)

    return build


def _offset_source_absent_bundle() -> Bundle:
    """A GLM whose model offset names a source the Bundle does not carry (FR-116, #1943)."""
    raw = _clean_raw()
    spec = raw["resolved_payloads"][_MODEL]["spec"]
    spec["offset"] = {"kind": "model", "offset_model_ref": "model:motor-source@1"}
    return Bundle.model_validate(raw)


def _pinned_but_not_carried(kind: str) -> Callable[[], Bundle]:
    """The `region` Factor made a banding or a grouping whose payload the Bundle lacks."""

    def build() -> Bundle:
        raw = _clean_raw()
        region = raw["resolved_payloads"]["factor:region@1"]
        region.update(type=kind, **{f"{kind}_id": str(uuid4())})
        return Bundle.model_validate(raw)

    return build


#: A Bundle `load_bundle` refuses with `RATING_VERSION_UNPINNED`, one per raise site: the two
#: that were already coded (`check_step_refs_pinned`, `_load_boosters`) and the four in
#: `_glm_scorer` that were bare `ValueError`s until #1943. Each answered 500 before #1943.
UNPINNED_ROWS: dict[str, Callable[[], Bundle]] = {
    "step_model_not_pinned": _unpinned_step_bundle,
    "step_model_not_carried": _step_model_not_carried_bundle,
    "glm_factor_not_carried": _drop_payloads("factor:"),
    "glm_banding_not_carried": _pinned_but_not_carried("banding"),
    "glm_grouping_not_carried": _pinned_but_not_carried("grouping"),
    "glm_offset_source_not_carried": _offset_source_absent_bundle,
}


def _no_algorithm_payload_bundle() -> Bundle:
    """A Bundle that passes its hash check and carries no payload for its own algorithm (#2017)."""
    raw = _clean_raw()
    del raw["resolved_payloads"][raw["algorithm_ref"]]
    return Bundle.model_validate(raw)


def _malformed_algorithm_payload_bundle() -> Bundle:
    raw = _clean_raw()
    raw["resolved_payloads"][raw["algorithm_ref"]] = {"slug": "x", "steps": "SENTINEL-3f9a"}
    return Bundle.model_validate(raw)


#: One row per load-guard code: a Bundle `load_bundle` refuses with it.
GUARD_ROWS: dict[str, Callable[[], Bundle]] = {
    "CONTROL_FACTOR_IN_RATEABLE_PATH": lambda: _bundle("offender.bundle.json"),
    "MODEL_TERM_UNRESOLVED": _unproducible_bundle,
    "RATING_VERSION_UNPINNED": _offset_source_absent_bundle,
    "STORED_ARTIFACT_PAYLOAD_INVALID": _no_algorithm_payload_bundle,
}


@pytest.mark.req("FR-243")
def test_every_load_guard_code_has_a_row() -> None:
    """Adding a code to `LOAD_GUARD_CODES` without a row here fails this test."""
    assert set(GUARD_ROWS) == set(LOAD_GUARD_CODES)


@pytest.mark.req("FR-193")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("code", sorted(GUARD_ROWS))
async def test_every_load_guard_code_is_a_409_and_one_audit_event(
    code: str, events: list[dict[str, Any]]
) -> None:
    bundle = GUARD_ROWS[code]()
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            bundle,
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    assert (refused.value.code, refused.value.status_code) == (code, 409)
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    assert events[0]["after"]["bundle_hash"] == bundle.content_hash
    if code == "MODEL_TERM_UNRESOLVED":
        assert "region_x_yoa[C | 2011]" in events[0]["after"]["refusal"]


@pytest.mark.req("FR-240", "FR-243", "FR-267", "NFR-499")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "build", [_no_algorithm_payload_bundle, _malformed_algorithm_payload_bundle],
    ids=["no-algorithm-payload", "malformed-algorithm-payload"],
)
async def test_a_stored_bundle_that_cannot_be_built_is_a_409_refusal_with_one_event_and_no_value(
    build: Callable[[], Bundle], events: list[dict[str, Any]]
) -> None:
    """#2017: after its hash check a stored bundle is built; one that cannot be built is the
    condition `rating_version.load_refused` records. It answered 500 and wrote no event."""
    refusal: BaseException | None = None
    try:
        await hydrate(
            build(),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    except BaseException as exc:
        refusal = exc
    assert isinstance(refusal, PlatformError), repr(refusal)[:120]
    assert (refusal.code, refusal.status_code) == ("STORED_ARTIFACT_PAYLOAD_INVALID", 409)
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    assert "SENTINEL-3f9a" not in str(refusal.detail) + str(events[0]["after"]["refusal"])


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_coded_error_outside_the_load_guard_set_is_re_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def other(_bundle: Bundle) -> None:
        raise CodedError("NOT_A_LOAD_GUARD: not a load guard")

    monkeypatch.setattr(bundle_hydration, "load_bundle", other)
    with pytest.raises(CodedError):
        await hydrate(
            _bundle("clean.bundle.json"),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-239")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(UNPINNED_ROWS))
async def test_every_unpinned_load_refusal_is_a_409_and_one_audit_event(
    name: str, events: list[dict[str, Any]]
) -> None:
    """#1943 D3: each raise site of `RATING_VERSION_UNPINNED` at load answered 500 (a bare
    `ValueError`, or a `CodedError` `hydrate` re-raised) and now answers 409, audited once."""
    bundle = UNPINNED_ROWS[name]()
    database = _FakeDatabase()
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            bundle,
            slot=BundleSlot(),
            database=database,  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    assert (refused.value.code, refused.value.status_code) == ("RATING_VERSION_UNPINNED", 409)
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    assert events[0]["after"]["bundle_hash"] == bundle.content_hash


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_a_governance_act_on_a_bundle_missing_its_offset_source_is_refused_by_name(
    events: list[dict[str, Any]],
) -> None:
    """#1943 D3: submit, deploy and rollback reach `hydrate` with `acting` set (`revalidate`)."""
    from model_schema import ActorKind, Principal

    actor = Principal(kind=ActorKind.USER, id=uuid4(), display="deployer")
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            _offset_source_absent_bundle(),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
            acting=actor,
        )
    assert (refused.value.code, refused.value.status_code) == ("RATING_VERSION_UNPINNED", 409)
    assert "model:motor-source@1" in str(refused.value)
    assert events[0]["actor"] is actor


@pytest.mark.req("FR-116")
@pytest.mark.asyncio
async def test_a_bundle_carrying_a_whole_offset_chain_loads_and_each_quote_is_refused() -> None:
    """#1943 note (a): a stored Bundle that carries the whole chain (C offset from B, B offset
    from A) loads, as it did before #1943, and every quote is refused `MODEL_CALL_FAILED`
    (`MODEL_OFFSET_MISSING`): the chain is refused per quote there, not at load, and nothing
    prices. FR-116 says so."""
    import copy

    from model_schema import QuoteContext
    from pricing_core.rating.score import score_one

    raw = _clean_raw()
    payloads = raw["resolved_payloads"]
    for source, offset in (
        ("model:motor-source-a@1", payloads[_MODEL]["spec"]["offset"]),
        ("model:motor-source-b@1", {"kind": "model", "offset_model_ref": "model:motor-source-a@1"}),
    ):
        payloads[source] = copy.deepcopy(payloads[_MODEL])
        payloads[source]["spec"]["offset"] = offset
    payloads[_MODEL]["spec"]["offset"] = {
        "kind": "model",
        "offset_model_ref": "model:motor-source-b@1",
    }
    compiled = load_bundle(Bundle.model_validate(raw))
    context = QuoteContext.model_validate(
        {
            "purpose": "new_business",
            "quoted_at": "2026-09-28T09:00:00",
            "effective_date": "2026-10-01",
            "inputs": {
                "region": "A",
                "yoa": "2010",
                "region_x_yoa": "A:2010",
                "exposure_years": 1.0,
            },
            "options": {"rating_version_ref": str(REF)},
        }
    )
    with pytest.raises(CodedError) as refused:
        await score_one(compiled, context)
    assert str(refused.value).startswith("MODEL_CALL_FAILED")
    assert "MODEL_OFFSET_MISSING" in str(refused.value)


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_refused_pin_re_resolution_records_the_payload_digest_of_the_stored_bundle(
    events: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal event of a pin the resolver refuses names the pair: the hash and the digest."""
    from types import SimpleNamespace

    from model_schema import ActorKind, Principal

    bundle = _bundle("clean.bundle.json")

    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle={"blob_sha256": DIGEST, "content_hash": bundle.content_hash})

    async def stored(*_a: object, **_k: object) -> Bundle:
        return bundle

    async def hydrated(*_a: object, **_k: object) -> None:
        return None

    async def refused(*_a: object, **_k: object) -> None:
        raise PlatformError("NOT_FOUND", "Factor not found", 404)

    class _Session:
        async def get(self, *_a: object) -> object:
            return object()

    class _Blobs:
        async def read(self, _ref: object) -> bytes:
            return b""

    service = bundle_hydration.rating_versions_service
    monkeypatch.setattr(service, "resolve_rating_version_ref", resolved)
    monkeypatch.setattr(
        service, "to_schema", lambda _row: SimpleNamespace(algorithm_ref="a", pins="p")
    )
    monkeypatch.setattr(service, "WorkspaceResolver", lambda *_a: None)
    monkeypatch.setattr(bundle_hydration, "to_ref", lambda row: row)
    monkeypatch.setattr(bundle_hydration, "load_stored_bundle", stored)
    monkeypatch.setattr(bundle_hydration, "hydrate", hydrated)
    monkeypatch.setattr(bundle_hydration, "check_rateable_intent", refused)

    with pytest.raises(PlatformError):
        await bundle_hydration.revalidate(
            _Session(),  # type: ignore[arg-type]
            database=_FakeDatabase(),  # type: ignore[arg-type]
            blob_store=_Blobs(),  # type: ignore[arg-type]
            slot=BundleSlot(),
            workspace_id=uuid4(),
            ref=REF,
            actor=Principal(kind=ActorKind.USER, id=uuid4(), display="deployer"),
        )
    assert [e["after"].get("payload_sha256") for e in events] == [DIGEST]


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_revalidation_whose_stored_bytes_cannot_be_read_is_refused(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from types import SimpleNamespace

    from model_schema import ActorKind, Principal

    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle={"blob_sha256": DIGEST, "content_hash": "sha256:" + "1" * 64})

    class _Session:
        async def get(self, *_a: object) -> object:
            return object()

    class _Blobs:
        async def read(self, _ref: object) -> bytes:
            raise ConnectionError("secret-value-42")

    service = bundle_hydration.rating_versions_service
    monkeypatch.setattr(service, "resolve_rating_version_ref", resolved)
    monkeypatch.setattr(bundle_hydration, "to_ref", lambda row: row)
    with (
        caplog.at_level("DEBUG", logger="app.platform.bundle_hydration"),
        pytest.raises(PlatformError) as refused,
    ):
        await bundle_hydration.revalidate(
            _Session(),  # type: ignore[arg-type]
            database=_FakeDatabase(),  # type: ignore[arg-type]
            blob_store=_Blobs(),  # type: ignore[arg-type]
            slot=BundleSlot(),
            workspace_id=uuid4(),
            ref=REF,
            actor=Principal(kind=ActorKind.USER, id=uuid4(), display="deployer"),
        )
    assert (refused.value.code, refused.value.status_code) == ("BLOB_NOT_FOUND", 404)
    records = [r for r in caplog.records if r.name == "app.platform.bundle_hydration"]
    assert [(r.levelname, r.rating_version_ref, r.error_class) for r in records] == [  # type: ignore[attr-defined]
        ("ERROR", str(REF), "ConnectionError")
    ]
    assert_no_exception_text(records, "secret-value-42")


@pytest.mark.req("FR-243")
@pytest.mark.parametrize("stored", _MALFORMED_METADATA.values(), ids=_MALFORMED_METADATA)
@pytest.mark.asyncio
async def test_a_revalidation_of_a_row_whose_bundle_has_a_shape_the_row_never_holds_is_refused(
    monkeypatch: pytest.MonkeyPatch, stored: object
) -> None:
    from types import SimpleNamespace

    from model_schema import ActorKind, Principal

    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle=stored)

    monkeypatch.setattr(
        bundle_hydration.rating_versions_service, "resolve_rating_version_ref", resolved
    )
    with pytest.raises(PlatformError) as refused:
        await bundle_hydration.revalidate(
            object(),  # type: ignore[arg-type]
            database=_FakeDatabase(),  # type: ignore[arg-type]
            blob_store=object(),  # type: ignore[arg-type]
            slot=BundleSlot(),
            workspace_id=uuid4(),
            ref=REF,
            actor=Principal(kind=ActorKind.USER, id=uuid4(), display="deployer"),
        )
    assert (refused.value.code, refused.value.status_code) == ("BUNDLE_COMPILE_FAILED", 409)


@pytest.mark.req("FR-240", "FR-243", "NFR-499")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blob",
    [b'{"graph": "SENTINEL-3f9a"}', b"SENTINEL-3f9a not json"],
    ids=["not-a-bundle", "not-json"],
)
async def test_a_hash_valid_blob_that_is_not_a_bundle_is_a_409_refusal_with_one_event_and_no_value(
    blob: bytes, events: list[dict[str, Any]]
) -> None:
    """The blob passes its digest and does not parse as a Bundle: the owned stored-payload code,
    409, one `rating_version.load_refused` event, and no stored value in either."""
    import hashlib

    from app.platform.bundle_hydration import load_stored_bundle

    database = _FakeDatabase()
    try:
        await load_stored_bundle(
            blob,
            payload_sha256=hashlib.sha256(blob).hexdigest(),
            recorded="sha256:recorded",
            slot=BundleSlot(),
            database=database,  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    except Exception as exc:
        error = exc
    else:
        raise AssertionError("the load raised nothing")
    assert isinstance(error, PlatformError), f"{type(error).__name__}"
    assert (error.code, error.status_code) == ("STORED_ARTIFACT_PAYLOAD_INVALID", 409)
    assert str(REF) in str(error)
    assert "SENTINEL-3f9a" not in str(error)
    assert len(events) == 1
    assert events[0]["action"] == REFUSAL_ACTION
    assert "SENTINEL-3f9a" not in str(events[0])


@pytest.mark.req("FR-240", "FR-243")
@pytest.mark.asyncio
async def test_two_versions_with_no_recorded_hash_each_write_their_own_refusal_event(
    events: list[dict[str, Any]],
) -> None:
    """In one workspace the same blob under two Rating Versions with no recorded hash writes two
    events: an unrecorded content hash is keyed by its reference, never shared across versions."""
    import hashlib

    from app.platform.bundle_hydration import load_stored_bundle

    blob = b"not a bundle"
    slot = BundleSlot()
    workspace_id = uuid4()
    for version in (1, 2):
        ref = REF.model_copy(update={"version": version})
        with pytest.raises(PlatformError):
            await load_stored_bundle(
                blob,
                payload_sha256=hashlib.sha256(blob).hexdigest(),
                recorded=None,
                slot=slot,
                database=_FakeDatabase(),  # type: ignore[arg-type]
                workspace_id=workspace_id,
                ref=ref,
            )
    assert [e["entity_ref"] for e in events] == [
        str(REF.model_copy(update={"version": v})) for v in (1, 2)
    ]


@pytest.mark.req("FR-217", "FR-240", "FR-243", "NFR-499")
@pytest.mark.asyncio
async def test_a_stored_nested_sub_graph_payload_at_load_is_a_409_with_one_event_and_no_value(
    events: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`load_bundle` inlines the pinned sub-graph payloads: one that mounts another is a corrupt
    stored payload, refused with the owned code and one `rating_version.load_refused` event."""
    from types import SimpleNamespace

    from pricing_core.rating.inline import mounted_fragments

    ref = "sub_graph:cancel@1"
    sub_ref = ArtifactRef(type="sub_graph", slug="cancel", version=1)
    mount = SimpleNamespace(ref=sub_ref, mount_point="m")

    def load(_bundle: object) -> None:
        algorithm = SimpleNamespace(sub_graphs=[mount])
        pins = SimpleNamespace(sub_graphs=[mount.ref])
        mounted_fragments(algorithm, pins, {ref: {"sub_graphs": [{"ref": "SENTINEL-3f9a"}]}})  # type: ignore[arg-type]

    monkeypatch.setattr(bundle_hydration, "load_bundle", load)
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            _bundle("clean.bundle.json"),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    assert (refused.value.code, refused.value.status_code) == (
        "STORED_ARTIFACT_PAYLOAD_INVALID",
        409,
    )
    assert "SENTINEL-3f9a" not in str(refused.value)
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    assert "SENTINEL-3f9a" not in str(events[0])


@pytest.mark.req("FR-239", "FR-240", "FR-243", "NFR-499")
@pytest.mark.asyncio
async def test_an_invalid_carried_grouping_payload_is_a_409_with_one_event_and_no_value(
    events: list[dict[str, Any]],
) -> None:
    """The ancestry record's read of a carried `grouping:` payload that does not validate is the
    owned stored-payload refusal: 409, one `rating_version.load_refused` event, no stored value."""
    raw = json.loads((FIXTURES / "chained-parent-carried.bundle.json").read_text())
    raw["resolved_payloads"]["grouping:fine@1"] = {"name": "SENTINEL-3f9a"}
    with pytest.raises(PlatformError) as refused:
        await hydrate(
            Bundle.model_validate(raw),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    assert (refused.value.code, refused.value.status_code) == (
        "STORED_ARTIFACT_PAYLOAD_INVALID",
        409,
    )
    assert "SENTINEL-3f9a" not in str(refused.value)
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    assert "SENTINEL-3f9a" not in str(events[0])


_FIT_RESULTS = {
    "a-string": lambda fit: "SENTINEL-8c41",
    "a-list": lambda fit: ["SENTINEL-8c41"],
    "null": lambda fit: None,
    "an-unknown-model-type": lambda fit: {**fit, "model_type": "SENTINEL-8c41"},
}


def _bundle_with_fit_result(case: str) -> dict[str, Any]:
    raw = json.loads((FIXTURES / "clean.bundle.json").read_text())
    key = next(k for k in raw["resolved_payloads"] if k.startswith("model:"))
    payload = raw["resolved_payloads"][key]
    fit_result = _FIT_RESULTS[case](payload["fit_result"])
    raw["resolved_payloads"][key] = {**payload, "fit_result": fit_result}
    return raw


@pytest.mark.req("FR-240", "FR-243", "NFR-499")
@pytest.mark.parametrize("case", sorted(_FIT_RESULTS))
@pytest.mark.asyncio
async def test_a_carried_fit_result_that_cannot_be_read_is_a_409_with_one_event_and_no_value(
    case: str, events: list[dict[str, Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """A fit result that is not an object, is null or names a model type no derivation knows is the
    owned stored-payload refusal at load: 409, one event, and the stored value in no output."""
    with caplog.at_level("DEBUG"), pytest.raises(PlatformError) as refused:
        await hydrate(
            Bundle.model_validate(_bundle_with_fit_result(case)),
            slot=BundleSlot(),
            database=_FakeDatabase(),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            ref=REF,
        )
    assert (refused.value.code, refused.value.status_code) == (
        "STORED_ARTIFACT_PAYLOAD_INVALID",
        409,
    )
    assert [e["action"] for e in events] == [REFUSAL_ACTION]
    outputs = [str(refused.value), str(events[0]), caplog.text]
    assert all("SENTINEL-8c41" not in text for text in outputs)
