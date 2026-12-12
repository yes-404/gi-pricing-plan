"""`03` §4.5 `Trace` persistence — the row-plus-blob write and the retention guard.

FR-258/259, `00` NFR-459, WK-671 Task 4A. Against real PostgreSQL and real MinIO, like
`test_blobs.py`: the retention guard and the GC-survival claim are both database
behaviours a double cannot exercise.

**Task 4B's pure `decide_sampling` tests are plain, synchronous and need no database** —
they are at the top of this file, separate from everything below that does.
"""

from __future__ import annotations

import asyncio
import random
import re
import warnings
from datetime import UTC, datetime, timedelta

import pytest
from backend.tests.conftest_db import seed_as_owner
from sqlalchemy import ColumnElement, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEventRow, BlobRow, ScoringTraceRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import traces
from app.platform.blobs import BlobStore, owner_count
from model_schema import (
    JobSource,
    LadderRung,
    Principal,
    ScoringResult,
    Trace,
    TraceStep,
    new_uuid7,
)

# ----------------------------------------------------------------------------------------
# WK-671 Task 4B — `decide_sampling`, a pure function. No fixtures, no database.
# ----------------------------------------------------------------------------------------


@pytest.mark.req("FR-259")
@pytest.mark.parametrize("rate", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("roll", [0.0, 0.5, 0.999999])
def test_a_decline_is_always_sampled_regardless_of_rate_or_roll(rate: float, roll: float) -> None:
    """FR-259's 100 % floor: a decline is sampled at every rate, including `0.0`, and
    whatever the roll happens to be — the roll is not even inspected."""
    sampled, reason = traces.decide_sampling("declined", rate, roll=roll)
    assert (sampled, reason) == (True, "decline")


@pytest.mark.req("FR-259")
@pytest.mark.parametrize("rate", [0.0, 0.5, 1.0])
@pytest.mark.parametrize("roll", [0.0, 0.5, 0.999999])
def test_an_error_is_always_sampled_regardless_of_rate_or_roll(rate: float, roll: float) -> None:
    sampled, reason = traces.decide_sampling("error", rate, roll=roll)
    assert (sampled, reason) == (True, "error")


@pytest.mark.req("FR-259")
def test_a_quoted_outcome_at_rate_zero_is_never_sampled() -> None:
    """Negative: the boundary at the bottom. `roll` is drawn from `[0.0, 1.0)`, so `roll <
    0.0` never holds — no roll can force a sample at a `0.0` rate."""
    for roll in (0.0, 0.001, 0.5, 0.999999):
        assert traces.decide_sampling("quoted", 0.0, roll=roll) == (False, None)


@pytest.mark.req("FR-259")
def test_a_quoted_outcome_at_rate_one_is_always_sampled() -> None:
    """The boundary at the top: every roll in `[0.0, 1.0)` is `< 1.0`."""
    for roll in (0.0, 0.001, 0.5, 0.999999):
        assert traces.decide_sampling("quoted", 1.0, roll=roll) == (True, "rate")


@pytest.mark.req("FR-259")
def test_a_quoted_outcome_is_sampled_iff_the_roll_is_below_the_rate() -> None:
    assert traces.decide_sampling("quoted", 0.5, roll=0.4) == (True, "rate")
    assert traces.decide_sampling("quoted", 0.5, roll=0.5) == (False, None)
    assert traces.decide_sampling("quoted", 0.5, roll=0.6) == (False, None)


@pytest.mark.req("FR-259")
def test_the_one_percent_default_is_correct_over_a_large_n_with_a_fixed_seed() -> None:
    """The statistical test, not eyeballed: 20 000 draws at `rate=0.01` is a Binomial(n=
    20000, p=0.01), mean 200, standard deviation `sqrt(20000 * 0.01 * 0.99)` ~= 14.07. The
    tolerance below is 6 standard deviations (~85), which a fair implementation fails by
    chance roughly once in a billion runs — fixed seed `1234` makes this exact run
    reproducible regardless, so a real regression is the only thing that can fail it."""
    rng = random.Random(1234)
    n = 20_000
    rate = 0.01
    sampled_count = sum(
        1 for _ in range(n) if traces.decide_sampling("quoted", rate, roll=rng.random())[0]
    )
    mean = n * rate
    std_dev = (n * rate * (1 - rate)) ** 0.5
    tolerance = 6 * std_dev
    assert abs(sampled_count - mean) < tolerance, (
        f"{sampled_count} sampled of {n} at rate {rate}; expected {mean} +/- {tolerance:.1f}"
    )


def _served_scoring_result(**overrides: object) -> ScoringResult:
    body: dict[str, object] = {
        "outcome": "quoted",
        "rating_version_ref": "rating_version:motor-gb@12",
        "bundle_hash": f"sha256:{new_uuid7().hex.ljust(64, '0')[:64]}",
        "premium_ladder": [
            LadderRung(rung="risk_premium", value_minor=10_000),
            LadderRung(rung="payable_premium", value_minor=12_000),
        ],
        "outputs": {"payable_premium_minor": 12_000},
        "decline_reasons": [],
        "trace": None,
        "timing_ms": {"total": 1.5},
    }
    body.update(overrides)
    return ScoringResult(**body)


@pytest.mark.req("FR-259")
def test_summarise_result_carries_only_the_served_answer() -> None:
    """`summarise_result` is the served/reproduced comparison RL-862 condition (b)
    checks — it must carry the four served-answer fields and nothing quote-input-shaped."""
    summary = traces.summarise_result(_served_scoring_result())
    assert set(summary) == {"outcome", "decline_reasons", "premium_ladder", "outputs"}
    assert summary["outcome"] == "quoted"
    assert summary["outputs"] == {"payable_premium_minor": 12_000}


@pytest.mark.req("FR-259")
def test_summarise_result_is_exact_for_two_results_built_the_same_way() -> None:
    """Money stays exact: two results built with identical ladder/outputs values produce
    byte-identical summaries, so `==` is an exact comparison rather than an approximate
    one (RL-862 condition (b))."""
    a = traces.summarise_result(_served_scoring_result())
    b = traces.summarise_result(_served_scoring_result())
    assert a == b


def _trace(*, quote_id: str, rating_version: str, bundle_hash: str) -> Trace:
    """A trace shaped like `03` §4.5's worked example, with distinguishing non-default
    values on every field the row projects — the divergence test needs that."""
    return Trace(
        rating_version_ref=rating_version,
        bundle_hash=bundle_hash,
        quote_id=quote_id,
        ladder_reconciled=True,
        steps=[
            TraceStep(
                step_id="s_area",
                type="lookup",
                label="Rating area from outcode",
                consumed={"postcode_outcode": "SW1A", "as_at": "2026-10-20"},
                produced={"rating_area": "A3"},
                matched={
                    "reference_table": "reference_table:ons-postcode-directory@7",
                    "key": {"postcode_outcode": "SW1A"},
                },
                elapsed_us=41,
            ),
            TraceStep(
                step_id="s_minprem",
                type="constraint",
                label="Minimum premium",
                consumed={"office_premium_minor": 26_400, "min_premium_minor": 28_000},
                produced={"office_premium_minor": 28_000},
                violation={"applied": "clamp", "reason_code": "MIN_PREMIUM_APPLIED"},
                elapsed_us=3,
            ),
        ],
    )


def _bundle_hash() -> str:
    return f"sha256:{new_uuid7().hex.ljust(64, '0')[:64]}"


def _deleter(principal: Principal, workspace_id) -> dict[str, object]:
    """The audit identity of a deletion: who, in which workspace, through which entry (FR-368)."""
    return {"actor": principal, "workspace_id": workspace_id, "source": JobSource.API}


async def _backdate(model: type, where: ColumnElement[bool], *, days: int) -> None:
    """Backdate a row the application may not UPDATE (`scoring_traces` is append-only, and
    `blobs` grants only `ref_count`), as the owner."""

    async def _update(session: AsyncSession) -> None:
        await session.execute(
            update(model).where(where).values(created_at=datetime.now(UTC) - timedelta(days=days))
        )

    await seed_as_owner(_update)


async def _write(
    database: Database,
    blob_store: BlobStore,
    workspace_id,
    *,
    trace: Trace,
    sample_reason="rate",
    environment: str | None = None,
) -> ScoringTraceRow:
    async with database.unit_of_work() as session:
        row = await traces.write_trace(
            session,
            blob_store,
            trace,
            workspace_id=workspace_id,
            sample_reason=sample_reason,
            environment=environment,
        )
        row_id = row.id
    async with database.session() as session:
        refetched = await session.get(ScoringTraceRow, row_id)
        assert refetched is not None
        return refetched


@pytest.mark.req("FR-258")
async def test_a_sampled_trace_round_trips(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """Persist a `Trace`, read the row back, fetch its body: reconstructs the original."""
    original = _trace(
        quote_id="quote-abc123",
        rating_version="rating_version:motor-gb@27",
        bundle_hash=_bundle_hash(),
    )
    row = await _write(database, blob_store, workspace_id, trace=original)

    async with database.session() as session:
        reconstructed = await traces.read_trace(session, blob_store, row)

    assert reconstructed == original


@pytest.mark.req("FR-259")
async def test_row_and_body_are_written_from_one_serialisation(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """The discriminating test: the row's three projected fields equal the values *inside
    the stored body* — a projection assembled separately from the body would pass the
    round-trip test above and fail this one (RL-888)."""
    original = _trace(
        quote_id="quote-divergence-check",
        rating_version="rating_version:motor-gb@41",
        bundle_hash=_bundle_hash(),
    )
    row = await _write(database, blob_store, workspace_id, trace=original)

    async with database.session() as session:
        body = await traces.read_trace(session, blob_store, row)

    assert row.quote_id == body.quote_id == original.quote_id
    assert (
        row.rating_version_ref == str(body.rating_version_ref) == str(original.rating_version_ref)
    )
    assert row.bundle_hash == body.bundle_hash == original.bundle_hash


@pytest.mark.req("FR-259")
async def test_batch_produced_trace_carries_no_environment(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """A trace written on request for a batch Job (FR-258, RL-890) carries no
    `environment` — the signal `GET /api/v1/traces` (Task 4C) excludes it by."""
    original = _trace(
        quote_id="quote-batch",
        rating_version="rating_version:motor-gb@3",
        bundle_hash=_bundle_hash(),
    )
    async with database.unit_of_work() as session:
        row = await traces.write_trace(
            session,
            blob_store,
            original,
            workspace_id=workspace_id,
            sample_reason="rate",
        )
        row_id = row.id

    async with database.session() as session:
        refetched = await session.get(ScoringTraceRow, row_id)
        assert refetched is not None
        assert refetched.environment is None


@pytest.mark.req("NFR-459")
async def test_deleting_a_trace_inside_the_retention_floor_is_refused(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """Negative: NFR-459's >= 13-month floor refuses a delete of a fresh row."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-young",
            rating_version="rating_version:motor-gb@5",
            bundle_hash=_bundle_hash(),
        ),
    )

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))
    assert exc.value.code == "TRACE_RETENTION_FLOOR"
    assert exc.value.status_code == 409

    async with database.session() as session:
        assert await session.get(ScoringTraceRow, row.id) is not None


@pytest.mark.req("NFR-459")
async def test_deleting_a_trace_outside_the_retention_floor_is_permitted(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """The guard has an edge: a row older than the floor may be deleted."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-old",
            rating_version="rating_version:motor-gb@6",
            bundle_hash=_bundle_hash(),
        ),
    )
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == row.id, days=400)

    async with database.unit_of_work() as session:
        await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))

    async with database.session() as session:
        assert await session.get(ScoringTraceRow, row.id) is None
        # The blob reference was released on delete, not left dangling at ref_count > 0.
        blob_row = await session.get(BlobRow, row.blob_sha256)
        assert blob_row is not None
        assert blob_row.ref_count == 0


async def _deletion_events(database: Database, workspace_id) -> list[AuditEventRow]:
    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(AuditEventRow).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == "scoring_trace.deleted",
                    )
                )
            ).scalars()
        )


@pytest.mark.req("FR-368")
async def test_a_permitted_trace_deletion_writes_its_audit_event(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """A deletion is a governed change (FR-368): its event shares the delete's transaction, names
    the trace in the scoped form, and carries the blob's hash and never its body (FR-375)."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-audited",
            rating_version="rating_version:motor-gb@7",
            bundle_hash=_bundle_hash(),
        ),
        environment="uat",
    )
    digest = row.blob_sha256
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == row.id, days=400)
    async with database.session() as session:
        written = await session.get(ScoringTraceRow, row.id)
        assert written is not None
        created_at = written.created_at
    # A second workspace with a trace of its own: an event written to the wrong chain would land
    # there, and the check after the delete reads that chain.
    other = new_uuid7()
    await _write(
        database,
        blob_store,
        other,
        trace=_trace(
            quote_id="quote-bystander",
            rating_version="rating_version:motor-gb@8",
            bundle_hash=_bundle_hash(),
        ),
    )

    async with database.unit_of_work() as session:
        await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))

    (event,) = await _deletion_events(database, workspace_id)
    assert await _deletion_events(database, other) == [], "no event in the other workspace's chain"
    assert event.entity_ref == f"scoring_trace:{row.id}@1"
    assert event.source is JobSource.API
    assert event.actor["id"] == str(principal.id)
    assert event.after is None
    assert event.before is not None
    assert set(event.before) == {"created_at", "environment", "blob_sha256"}
    assert event.before["blob_sha256"] == digest
    assert event.before["created_at"] == created_at.isoformat()
    assert event.before["environment"] == "uat"
    assert "quote-audited" not in str(event.before)


@pytest.mark.req("FR-368")
async def test_a_deletion_by_the_system_is_recorded_with_its_source(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """The source is the caller's to name: a deletion through the API reads `api` (the test
    above), one made by the platform itself reads `system`."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-system",
            rating_version="rating_version:motor-gb@12",
            bundle_hash=_bundle_hash(),
        ),
    )
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == row.id, days=400)

    async with database.unit_of_work() as session:
        await traces.delete_trace(
            session,
            row.id,
            actor=principal,
            workspace_id=workspace_id,
            source=JobSource.SYSTEM,
        )

    (event,) = await _deletion_events(database, workspace_id)
    assert event.source is JobSource.SYSTEM


@pytest.mark.req("FR-368")
async def test_a_refused_deletion_writes_no_event(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """Negative: a delete the retention floor refuses, and a delete of an unknown trace, change
    nothing and so record nothing."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-fresh",
            rating_version="rating_version:motor-gb@8",
            bundle_hash=_bundle_hash(),
        ),
    )
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as floor:
            await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as unknown:
            await traces.delete_trace(session, new_uuid7(), **_deleter(principal, workspace_id))

    assert floor.value.code == "TRACE_RETENTION_FLOOR"
    assert unknown.value.code == "NOT_FOUND"
    assert await _deletion_events(database, workspace_id) == []


@pytest.mark.req("FR-368")
async def test_deleting_another_workspaces_trace_is_not_found_and_records_nothing(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """A trace of workspace B asked for by workspace A answers 404: the row stays, the blob keeps
    its reference, and neither workspace's chain gains an event."""
    other = new_uuid7()
    row = await _write(
        database,
        blob_store,
        other,
        trace=_trace(
            quote_id="quote-elsewhere",
            rating_version="rating_version:motor-gb@10",
            bundle_hash=_bundle_hash(),
        ),
    )
    digest = row.blob_sha256
    assert digest is not None
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == row.id, days=400)
    async with database.session() as session:
        before = (await session.get(BlobRow, digest)).ref_count  # type: ignore[union-attr]

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))

    assert exc.value.code == "NOT_FOUND"
    assert exc.value.status_code == 404
    async with database.session() as session:
        assert await session.get(ScoringTraceRow, row.id) is not None
        assert (await session.get(BlobRow, digest)).ref_count == before  # type: ignore[union-attr]
    assert await _deletion_events(database, workspace_id) == []
    assert await _deletion_events(database, other) == []


@pytest.mark.req("FR-368")
async def test_a_fresh_trace_of_another_workspace_is_not_found_and_its_dates_are_not_shown(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """Another workspace's trace that is still inside its retention floor answers 404 as well,
    not the floor's 409: the workspace check runs before the floor check, so the answer neither
    tells the caller the trace exists nor prints when it was written or becomes deletable."""
    other = new_uuid7()
    row = await _write(
        database,
        blob_store,
        other,
        trace=_trace(
            quote_id="quote-fresh-elsewhere",
            rating_version="rating_version:motor-gb@12",
            bundle_hash=_bundle_hash(),
        ),
    )

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))

    assert exc.value.code == "NOT_FOUND"
    assert exc.value.status_code == 404
    shown = " ".join(str(part) for part in (exc.value.title, exc.value.detail, exc.value))
    assert not re.search(r"\d{4}-\d{2}-\d{2}", shown), shown
    async with database.session() as session:
        assert await session.get(ScoringTraceRow, row.id) is not None
    assert await _deletion_events(database, workspace_id) == []
    assert await _deletion_events(database, other) == []


@pytest.mark.req("FR-368")
async def test_a_failing_audit_write_rolls_the_deletion_back(
    database: Database,
    blob_store: BlobStore,
    workspace_id,
    principal: Principal,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The event and the delete commit together or not at all (R2): if the audit write fails the
    row is still there and the blob's reference is untouched."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-rolled-back",
            rating_version="rating_version:motor-gb@9",
            bundle_hash=_bundle_hash(),
        ),
    )
    digest = row.blob_sha256
    assert digest is not None
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == row.id, days=400)
    async with database.session() as session:
        before = (await session.get(BlobRow, digest)).ref_count  # type: ignore[union-attr]

    async def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the audit write failed")

    monkeypatch.setattr(traces.audit, "record", _refuse)
    with pytest.raises(RuntimeError, match="the audit write failed"):
        async with database.unit_of_work() as session:
            await traces.delete_trace(session, row.id, **_deleter(principal, workspace_id))

    async with database.session() as session:
        assert await session.get(ScoringTraceRow, row.id) is not None
        assert (await session.get(BlobRow, digest)).ref_count == before  # type: ignore[union-attr]
    assert await _deletion_events(database, workspace_id) == []


@pytest.mark.req("NFR-500")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_a_referenced_trace_blob_survives_garbage_collection(
    database: Database, blob_store: BlobStore, workspace_id, principal
) -> None:
    """RL-888's claim, verified rather than assumed: `write_trace`'s `retain` keeps a
    trace's blob invisible to GC's `ref_count == 0` selector even once it is old."""
    row = await _write(
        database,
        blob_store,
        workspace_id,
        trace=_trace(
            quote_id="quote-gc-check",
            rating_version="rating_version:motor-gb@7",
            bundle_hash=_bundle_hash(),
        ),
    )
    await _backdate(BlobRow, BlobRow.sha256 == row.blob_sha256, days=60)

    report = await blob_store.collect_garbage(
        database, actor=principal, workspace_id=workspace_id, dry_run=False
    )

    assert row.blob_sha256 not in report.deleted
    async with database.session() as session:
        assert await session.get(BlobRow, row.blob_sha256) is not None


@pytest.mark.req("NFR-459")
async def test_deleting_an_unknown_trace_is_a_typed_error(
    database: Database, workspace_id, principal: Principal
) -> None:
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await traces.delete_trace(session, new_uuid7(), **_deleter(principal, workspace_id))
    assert exc.value.code == "NOT_FOUND"


@pytest.mark.req("FR-420")
async def test_two_concurrent_deletes_release_once(
    database: Database, blob_store: BlobStore, workspace_id, principal: Principal
) -> None:
    """#1855 fix (ii). Three traces share one blob (`ref_count` 3). Two sessions delete the same
    trace at once: A holds the row, B waits on it. B must then find no row and answer 404 —
    not run its DELETE on 0 rows and still release, which leaves `ref_count` 1 with 2 owners."""
    trace = _trace(
        quote_id=f"quote-{new_uuid7()}",
        rating_version="rating_version:motor-gb@11",
        bundle_hash=_bundle_hash(),
    )
    rows = [await _write(database, blob_store, workspace_id, trace=trace) for _ in range(3)]
    digest = rows[0].blob_sha256
    assert digest is not None
    target = rows[0].id

    async def _b() -> PlatformError | None:
        try:
            async with database.unit_of_work() as session:
                await traces.delete_trace(
                    session, target, floor_days=0, **_deleter(principal, workspace_id)
                )
        except PlatformError as exc:
            return exc
        return None

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        async with database.unit_of_work() as session_a:
            await traces.delete_trace(
                session_a, target, floor_days=0, **_deleter(principal, workspace_id)
            )
            b_task = asyncio.create_task(_b())
            for _ in range(200):
                async with database.session() as probe:
                    blocked = (
                        await probe.execute(
                            text(
                                "SELECT count(*) FROM pg_stat_activity WHERE "
                                "datname = current_database() AND pid <> pg_backend_pid() "
                                "AND wait_event_type = 'Lock'"
                            )
                        )
                    ).scalar_one()
                if blocked:
                    break
                await asyncio.sleep(0.05)
            assert blocked, "B never waited on A's row lock"
        b_error = await b_task

    assert b_error is not None
    assert b_error.code == "NOT_FOUND"
    assert not [w for w in caught if "were matched" in str(w.message)]
    async with database.session() as session:
        blob_row = await session.get(BlobRow, digest)
        assert blob_row is not None
        assert blob_row.ref_count == 2
        assert await owner_count(session, digest) == 2
    # One deletion happened, so exactly one event: B's refused DELETE writes none.
    assert len(await _deletion_events(database, workspace_id)) == 1


@pytest.mark.req("FR-259")
async def test_write_requires_a_transaction(database: Database, blob_store: BlobStore) -> None:
    """Negative: mirrors `blobs.put`'s own guard — the row and the blob's accounting must
    commit together."""
    async with database.session() as session:
        with pytest.raises(RuntimeError, match="requires an open transaction"):
            await traces.write_trace(
                session,
                blob_store,
                _trace(
                    quote_id="quote-no-txn",
                    rating_version="rating_version:motor-gb@9",
                    bundle_hash=_bundle_hash(),
                ),
                workspace_id=new_uuid7(),
                sample_reason="rate",
            )


# ------------------------------------------------------------------------------------
# WK-671 Task 4B — the pending row and its off-path completion (RL-862,
# `docs/rulings/RL-00862-serve-untraced-produce-the-trace-off-the-request-path-by-deterministic-re-
# score.md`).
# ------------------------------------------------------------------------------------


async def _write_pending(
    database: Database, workspace_id, *, served_summary: dict | None = None
) -> ScoringTraceRow:
    summary = served_summary or traces.summarise_result(_served_scoring_result())
    async with database.unit_of_work() as session:
        row = await traces.write_pending_trace(
            session,
            workspace_id=workspace_id,
            quote_id="quote-pending",
            rating_version_ref="rating_version:motor-gb@12",
            bundle_hash=_bundle_hash(),
            sample_reason="rate",
            environment="uat",
            quote_context={"purpose": "new_business"},
            served_summary=summary,
        )
        row_id = row.id
    async with database.session() as session:
        refetched = await session.get(ScoringTraceRow, row_id)
        assert refetched is not None
        return refetched


@pytest.mark.req("FR-259")
async def test_write_pending_trace_has_no_body_yet(database: Database, workspace_id) -> None:
    row = await _write_pending(database, workspace_id)
    assert row.status == "pending"
    assert row.blob_sha256 is None
    assert row.pending_quote_context == {"purpose": "new_business"}


@pytest.mark.req("FR-259")
async def test_completing_a_pending_trace_that_reproduces_marks_it_complete(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    summary = traces.summarise_result(_served_scoring_result())
    pending = await _write_pending(database, workspace_id, served_summary=summary)
    reproduced_trace = _trace(
        quote_id="quote-pending",
        rating_version=pending.rating_version_ref,
        bundle_hash=pending.bundle_hash,
    )
    async with database.unit_of_work() as session:
        completed = await traces.complete_pending_trace(
            session, blob_store, pending.id, reproduced_trace, reproduced_summary=summary
        )
    assert completed.id == pending.id
    assert completed.status == "complete"
    assert completed.blob_sha256 is not None
    assert completed.pending_quote_context is None
    assert completed.created_at == pending.created_at

    async with database.session() as session:
        body = await traces.read_trace(session, blob_store, completed)
    assert body == reproduced_trace


@pytest.mark.req("FR-259")
async def test_completing_a_pending_trace_that_does_not_reproduce_keeps_the_body(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """RL-862 §8.2 condition (b): a reproduction that does not match is `mismatch`, and
    the body is still written — recorded as evidence, not discarded."""
    served_summary = traces.summarise_result(_served_scoring_result())
    pending = await _write_pending(database, workspace_id, served_summary=served_summary)
    different_summary = traces.summarise_result(
        _served_scoring_result(outputs={"payable_premium_minor": 99_999})
    )
    reproduced_trace = _trace(
        quote_id="quote-pending",
        rating_version=pending.rating_version_ref,
        bundle_hash=pending.bundle_hash,
    )
    async with database.unit_of_work() as session:
        completed = await traces.complete_pending_trace(
            session,
            blob_store,
            pending.id,
            reproduced_trace,
            reproduced_summary=different_summary,
        )
    assert completed.status == "mismatch"
    assert completed.blob_sha256 is not None


@pytest.mark.req("FR-259")
async def test_completing_a_pending_trace_with_no_reproduction_leaves_no_body(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """RL-862 §8.2 condition (a): the pinned bundle was unresolvable, so no re-score was
    attempted — `trace=None` — and the row still lands `mismatch`, with no body to keep."""
    pending = await _write_pending(database, workspace_id)
    async with database.unit_of_work() as session:
        completed = await traces.complete_pending_trace(
            session, blob_store, pending.id, None, reproduced_summary=None
        )
    assert completed.status == "mismatch"
    assert completed.blob_sha256 is None


@pytest.mark.req("FR-259")
async def test_completing_an_already_completed_trace_is_refused(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    """Negative: a re-delivered `score.trace_produce` Job must not silently re-run the
    re-score against an already-settled row."""
    summary = traces.summarise_result(_served_scoring_result())
    pending = await _write_pending(database, workspace_id, served_summary=summary)
    reproduced_trace = _trace(
        quote_id="quote-pending",
        rating_version=pending.rating_version_ref,
        bundle_hash=pending.bundle_hash,
    )
    async with database.unit_of_work() as session:
        await traces.complete_pending_trace(
            session, blob_store, pending.id, reproduced_trace, reproduced_summary=summary
        )

    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as exc:
            await traces.complete_pending_trace(
                session, blob_store, pending.id, reproduced_trace, reproduced_summary=summary
            )
    assert exc.value.code == "TRACE_NOT_PENDING"
    assert exc.value.status_code == 409


@pytest.mark.req("NFR-459")
async def test_deleting_a_pending_trace_does_not_try_to_release_a_missing_blob(
    database: Database, workspace_id, principal: Principal
) -> None:
    """Negative: a pending row has `blob_sha256 IS NULL`; `delete_trace` must not try to
    release it (`blobs.release` on `None` would be the bug this guards)."""
    pending = await _write_pending(database, workspace_id)
    await _backdate(ScoringTraceRow, ScoringTraceRow.id == pending.id, days=400)
    async with database.unit_of_work() as session:
        await traces.delete_trace(session, pending.id, **_deleter(principal, workspace_id))
    async with database.session() as session:
        assert await session.get(ScoringTraceRow, pending.id) is None
    # The deletion is still a governed change: it is recorded, with no digest to name.
    (event,) = await _deletion_events(database, workspace_id)
    assert event.entity_ref == f"scoring_trace:{pending.id}@1"
    assert event.before is not None
    assert event.before["blob_sha256"] is None


# ----------------------------------------------------------------------------------------
# WK-674 Slice 2, Task 6 (PL-1392 Acceptance 7; #974 F1) — the Deployment link survives
# completion. `UPDATE` is revoked on `scoring_traces`, so completion deletes the pending
# row and re-inserts the finished one: the re-insert has to copy the link.
# ----------------------------------------------------------------------------------------


@pytest.mark.req("FR-259")
async def test_a_completed_trace_still_carries_the_deployment_it_was_written_with(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    from backend.tests.test_score import plant_deployment

    deployment_id = await plant_deployment(
        database, workspace_id, "uat", "rating_version:motor-gb@12"
    )
    summary = traces.summarise_result(_served_scoring_result())
    async with database.unit_of_work() as session:
        pending = await traces.write_pending_trace(
            session,
            workspace_id=workspace_id,
            quote_id="quote-pending",
            rating_version_ref="rating_version:motor-gb@12",
            bundle_hash=_bundle_hash(),
            sample_reason="rate",
            environment="uat",
            quote_context={"purpose": "new_business"},
            served_summary=summary,
            deployment_id=deployment_id,
        )
        pending_id = pending.id
        assert pending.deployment_id == deployment_id
    trace = _trace(
        quote_id="quote-pending",
        rating_version="rating_version:motor-gb@12",
        bundle_hash=_bundle_hash(),
    )
    async with database.unit_of_work() as session:
        completed = await traces.complete_pending_trace(
            session, blob_store, pending_id, trace, reproduced_summary=summary
        )
    assert completed.status == "complete"
    assert completed.deployment_id == deployment_id
    async with database.session() as session:
        refetched = await session.get(ScoringTraceRow, pending_id)
        assert refetched is not None
        assert refetched.deployment_id == deployment_id


@pytest.mark.req("FR-44")
async def test_the_application_role_cannot_update_a_scoring_trace(database: Database) -> None:
    """#1593 limb (b): the migration revokes `UPDATE` on `scoring_traces` from the application
    role, and `complete_pending_trace` relies on it (DELETE + INSERT, never UPDATE). This is the
    enforcement: an attempted write is refused. PostgreSQL checks the privilege when the executor
    starts, so `WHERE false` is refused all the same and writes nothing under any role. It creates,
    alters and grants nothing. Red form: `GIP_TEST_APP_DATABASE_URL=<owner DSN>` (the owner is not
    refused)."""
    async with database.session() as session:
        who = (await session.execute(text("SELECT current_user"))).scalar_one()
        assert who == "gip_app_login"
        with pytest.raises(DBAPIError) as refused:
            await session.execute(
                text("UPDATE scoring_traces SET created_at = created_at WHERE false")
            )
        assert "permission denied for table scoring_traces" in str(refused.value)
