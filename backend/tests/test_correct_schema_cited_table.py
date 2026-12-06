"""FR-420, #1901 — correcting a draft's schema when a model spec cites its table blob.

A model spec's `loss_treatment.evidence_blob` may cite the table digest of a draft Dataset Version
(the write check admits any blob the workspace can read, and takes no reference for it). Correcting
that draft's schema recasts the table, replaces its blob and releases the draft's own reference.
The release reaches 0 while the model spec still names the digest; that place's writers take no
reference, so the release guard does not count it and the correction succeeds. The collector keeps
the blob by reading the place.

DB-backed: Postgres only, through the `database` fixture. Listed by node id in the window.
"""

from __future__ import annotations

import pytest
from backend.tests.test_ingestion import CSV, _analyst, _dataset

from app.data.ingestion import ingest_upload
from app.db.models import BlobRow, ModelRow
from app.db.session import Database
from app.platform import blobs
from app.platform.blobs import BlobStore
from model_schema import new_uuid7


@pytest.mark.req("FR-420")
@pytest.mark.usefixtures("no_leftover_unnamed_blobs")
async def test_correcting_a_drafts_schema_succeeds_when_a_model_spec_cites_its_table_blob(
    database: Database, blob_store: BlobStore, workspace_id
) -> None:
    from app.data.ingestion import correct_schema

    actor = await _analyst(database, workspace_id)
    dataset_id = await _dataset(database, workspace_id, actor)
    unique = CSV + f"P{new_uuid7().hex},2026-03-01,0.25\n".encode()
    async with database.unit_of_work() as session:
        outcome = await ingest_upload(
            session,
            blob_store,
            workspace_id=workspace_id,
            actor=actor,
            dataset_id=dataset_id,
            data=unique,
            filename="exposure.csv",
        )
        version_id = outcome.version.id
        old = outcome.version.tables[0]["blob"]
    # A model spec that cites the draft's table blob as its evidence (no reference is taken).
    async with database.unit_of_work() as session:
        session.add(
            ModelRow(
                workspace_id=workspace_id,
                model_family_slug="motor-gb",
                version=1,
                status="draft",
                dataset_version_id=new_uuid7(),
                spec={
                    "model_family_slug": "motor-gb",
                    "loss_treatment": {
                        "kind": "capped",
                        "cap_minor": 2_500_000,
                        "restoration_loading": 1.2,
                        "evidence_blob": old,
                    },
                },
                spec_hash=f"v3:sha256:{new_uuid7().hex}{new_uuid7().hex}",
            )
        )
    async with database.unit_of_work() as session:
        corrected = await correct_schema(
            session,
            blob_store,
            workspace_id=workspace_id,
            actor=actor,
            version_id=version_id,
            table="policy_exposure",
            columns={"exposure_years": "float"},
        )
        new = corrected.tables[0]["blob"]["sha256"]
    assert new != old["sha256"]
    async with database.session() as session:
        # The draft's reference is released; the model spec still names the old digest, and the
        # collector's keep-set reads that place.
        assert (await session.get(BlobRow, old["sha256"])).ref_count == 0
        assert await blobs.owner_count(session, old["sha256"]) == 1
        assert await blobs.reference_owner_count(session, old["sha256"]) == 0
