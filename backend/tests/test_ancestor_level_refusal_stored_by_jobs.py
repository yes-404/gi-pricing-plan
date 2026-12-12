"""A value at an ancestor's level, met by a model comparison and by a peril reconciliation, is
stored as the refusal naming the Factor and the Grouping chain, and no value (`02` FR-109 (3)).

DB-backed. It tests the storing step: the models are fitted through the real fit Job on a
chained Grouping, and the scoring call the Job then makes is replaced by one that runs the real
resolution (`resolve_factors`) on a frame holding a value at the parent's source level. The
refusal the Job stores is the one the library raises. The scoring path that meets such a value
unplanted is not run.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import polars as pl
import pytest
from backend.tests.test_model_jobs import (
    _actuary,
    _chained_grouping_factor,
    _dataset,
    _split,
    _validated_version,
)
from backend.tests.test_peril_structures import _fitted_model, _structure

from app.db.models import JobRow
from app.db.session import Database
from app.platform import comparison as comparison_service
from app.platform import jobs as job_service
from app.platform import perils as peril_service
from app.worker.tasks import execute_job
from model_schema import (
    ArtifactRef,
    Factor,
    FactorType,
    Grouping,
    GroupingMethod,
    JobKind,
    JobStatus,
    LargeLossKind,
    LargeLossTreatment,
    PerilComponent,
    PerilMethod,
    UnseenLevelBehaviour,
    new_uuid7,
)
from pricing_core.modelling.factors import resolve_factors

VALUE = "u1"


def _real_refusal() -> Exception:
    """The error the library raises for `VALUE` at the parent's source level of a chain."""
    parent = Grouping(
        id=new_uuid7(), slug="fine-pin", dataset_id=new_uuid7(), version=1, column="area",
        method=GroupingMethod.MANUAL, mapping={VALUE: "urban", "r1": "rural"},
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
    )
    child = Grouping(
        id=new_uuid7(), slug="coarse-pin", dataset_id=parent.dataset_id, version=1, column="area",
        method=GroupingMethod.MANUAL, mapping={"urban": "U", "rural": "R"},
        unseen_level_behaviour=UnseenLevelBehaviour.MAP_TO_DEFAULT, default_target_level="U",
        parent_grouping_id=parent.id,
    )
    factor = Factor(
        id=new_uuid7(), slug="coarse-factor-pin", dataset_id=parent.dataset_id, version=1,
        type=FactorType.GROUPING, source_columns=("area",), grouping_id=child.id,
    )
    try:
        resolve_factors(
            pl.DataFrame({"area": [VALUE]}), [factor],
            groupings={child.id: child, parent.id: parent},
        )
    except Exception as refused:
        return refused
    raise AssertionError("the library did not refuse a value at an ancestor's level")


def _assert_stored_refusal(error: object) -> None:
    text = str(error)
    assert getattr(error, "code", None) == "GROUPING_VALUE_AT_ANCESTOR_LEVEL", text
    for name in ("coarse-factor-pin", "coarse-pin", "fine-pin"):
        assert name in text, text
    assert VALUE not in text, "the stored refusal names a value"


async def _chained_book(database: Database, blob_store, workspace_id: UUID):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _dataset(database, blob_store, workspace_id, actor)
    version_id = await _validated_version(database, blob_store, workspace_id, actor, dataset_id)
    chained = await _chained_grouping_factor(database, workspace_id, actor, dataset_id)
    split = await _split(database, blob_store, workspace_id, actor, version_id)
    return actor, version_id, chained, split


@pytest.mark.req("FR-109")
async def test_a_model_comparison_stores_the_ancestor_level_refusal_naming_the_chain(
    database: Database, blob_store, workspace_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor, version_id, chained, split = await _chained_book(database, blob_store, workspace_id)
    ids: list[UUID] = []
    for alpha in (0.0, 25.0):
        model_id, _, _ = await _fitted_model(
            database, blob_store, workspace_id, actor, version_id, chained, split, alpha=alpha
        )
        ids.append(model_id)

    def refusing(*_a: object, **_k: object) -> None:
        raise _real_refusal()

    monkeypatch.setattr("pricing_core.modelling.compare_models", refusing)
    async with database.unit_of_work() as session:
        rows = await comparison_service.request_comparison(
            session, workspace_id=workspace_id, actor=actor, model_ids=ids
        )
        job = await job_service.submit(
            session,
            JobKind.MODEL_COMPARE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **comparison_service.compare_payload(rows, baseline_id=ids[0]),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.FAILED
    async with database.session() as session:
        stored = await session.get(JobRow, job.id)
    assert stored is not None
    assert stored.error is not None
    _assert_stored_refusal(job_service.to_schema(stored).error)


@pytest.mark.req("FR-109")
async def test_a_peril_reconciliation_stores_the_ancestor_level_refusal_naming_the_chain(
    database: Database, blob_store, workspace_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    actor, version_id, chained, split = await _chained_book(database, blob_store, workspace_id)
    _, slug, version = await _fitted_model(
        database, blob_store, workspace_id, actor, version_id, chained, split,
        response_column="claim_amount_minor", family="tweedie", family_params={"power": 1.5},
    )
    row = await _structure(
        database, workspace_id, actor,
        [
            PerilComponent(
                peril="WINDSCREEN",
                method=PerilMethod.BURNING_COST,
                burning_cost_model=ArtifactRef.parse(f"model:{slug}@{version}"),
                large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
            )
        ],
    )

    def refusing(*_a: object, **_k: object) -> None:
        raise _real_refusal()

    monkeypatch.setattr("pricing_core.modelling.predict.score_fitted", refusing)
    async with database.unit_of_work() as session:
        reserved = await peril_service.request_reconciliation(
            session, workspace_id=workspace_id, actor=actor, structure_id=row.id,
            tolerance=Decimal("0.9"),
            exposure_column="exposure_years",
        )
        job = await job_service.submit(
            session,
            JobKind.PERIL_STRUCTURE_RECONCILE,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                **peril_service.reconcile_payload(
                    reserved, tolerance=Decimal("0.9"),
                    observed_column="claim_amount_minor", exposure_column="exposure_years",
                ),
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.FAILED
    async with database.session() as session:
        stored = await session.get(JobRow, job.id)
    assert stored is not None
    assert stored.error is not None
    _assert_stored_refusal(job_service.to_schema(stored).error)
