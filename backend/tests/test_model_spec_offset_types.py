"""An offset column carries a number: spec validation reports an offset column that the
Dataset Version records as Boolean, before any fit is queued.

A CSV upload cannot make a Boolean column (every column arrives as text, and a text-to-Boolean
cast is refused), so the book is uploaded as parquet, which keeps the column's type. The
recorded schema is checked first, so a pass cannot come from a column that is not Boolean.
"""

from __future__ import annotations

import io
from uuid import UUID

import polars as pl
import pytest
from backend.tests.test_data_jobs import CAST_RECIPE, _seed_dataset_and_rules
from backend.tests.test_data_jobs import _validate as _validate_version
from backend.tests.test_model_jobs import _actuary, _factor, _spec
from backend.tests.test_model_specs import _validate
from sqlalchemy import select

from app.db.models import DatasetVersionRow
from app.platform import jobs as job_service
from app.platform import validation as validation_service
from app.worker.tasks import execute_job
from model_schema import JobKind, JobStatus, OffsetSpec, SpecProblemKind


def _book() -> bytes:
    rows = range(1, 201)
    frame = pl.DataFrame({
        "policy_id": [f"P{i}" for i in rows],
        "exposure_years": [1.0 for _ in rows],
        "on_cover": [i % 2 == 0 for i in rows],
        "area": ["urban" if i % 4 == 0 else "rural" for i in rows],
        "claim_count": [2 if i % 4 == 0 else 1 for i in rows],
        "claim_amount_minor": [200000 if i % 4 == 0 else 100000 for i in rows],
    })
    out = io.BytesIO()
    frame.write_parquet(out)
    return out.getvalue()


async def _parquet_version(database, blob_store, workspace_id, actor, dataset_id) -> UUID:
    """Ingest the parquet book, validate and promote it: the only route to `validated`."""
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, _book(), "application/vnd.apache.parquet")
        job = await job_service.submit(
            session,
            JobKind.DATASET_INGEST,
            {
                "workspace_id": str(workspace_id),
                "actor": actor.model_dump(mode="json"),
                "dataset_id": str(dataset_id),
                "blob": ref.sha256,
                "filename": "exposure.parquet",
                "recipe": CAST_RECIPE,
            },
            actor,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    async with database.session() as session:
        row = (
            await session.execute(
                select(DatasetVersionRow)
                .where(DatasetVersionRow.dataset_id == dataset_id)
                .order_by(DatasetVersionRow.version.desc())
                .limit(1)
            )
        ).scalar_one()
        version_id = row.id
        recorded = {
            name: dtype
            for entry in row.tables or []
            for name, dtype in (entry.get("arrow_schema") or {}).items()
        }
    assert recorded.get("on_cover") == "Boolean", recorded
    report_id = await _validate_version(database, blob_store, workspace_id, actor, version_id)
    async with database.unit_of_work() as session:
        await validation_service.promote_using_report(
            session, workspace_id=workspace_id, actor=actor,
            version_id=version_id, report_id=report_id,
        )
    return version_id


async def _offset_problems(database, blob_store, workspace_id, offset: OffsetSpec | None):
    actor = await _actuary(database, workspace_id)
    dataset_id = await _seed_dataset_and_rules(database, blob_store, workspace_id, actor)
    version_id = await _parquet_version(database, blob_store, workspace_id, actor, dataset_id)
    area = await _factor(database, workspace_id, actor, dataset_id, "area", "area")
    over = {} if offset is None else {"offset": offset}
    result = await _validate(database, workspace_id, actor, _spec(version_id, (area,), **over))
    return [p for p in result.problems if p.kind is SpecProblemKind.OFFSET_MISSING]


@pytest.mark.req("FR-153", "FR-121")
@pytest.mark.parametrize("kind", ["log_column", "column"])
async def test_a_boolean_offset_column_is_reported_before_the_job(
    database, blob_store, workspace_id, kind: str
) -> None:
    reported = await _offset_problems(
        database, blob_store, workspace_id, OffsetSpec(kind=kind, column="on_cover")
    )
    assert [p.subject for p in reported] == ["on_cover"]
    assert "Boolean" in reported[0].message


@pytest.mark.req("FR-153")
async def test_a_numeric_offset_column_in_the_same_version_is_not_reported(
    database, blob_store, workspace_id
) -> None:
    """The control: the same book's numeric `exposure_years` is a sound offset."""
    assert await _offset_problems(database, blob_store, workspace_id, None) == []
