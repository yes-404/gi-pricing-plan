"""An artifact subject's audit `entity_ref` is its `ArtifactRef`, `{type}:{slug}@{version}`.

FR-369.

A census over the source: every `entity_ref=` that names an artifact type (`ARTIFACT_TYPES`) is an
f-string whose literal ends in `@{...}`, that interpolates no identifier (a name ending `_id` or
`.id` is a uuid, which matches the slug grammar and so *parses* as an `ArtifactRef` without being
the subject's own ref), and that carries no fallback such as `slug or '?'`. The subjects that are
not artifacts (`validation_report:`, `profile:`, `backtest:`, ...) keep the scoped form.

`ALLOWED` is empty; an entry is a decision, not a convenience. Stored events keep the refs they
were written with (FR-370): nothing here rewrites a row.
"""

from __future__ import annotations

import ast
import datetime
import pathlib
from uuid import UUID

import pytest
from backend.tests.conftest_db import grant_roles_as_owner
from backend.tests.test_ingestion import CSV, _analyst, _dataset
from backend.tests.test_lineage import _version, _with_role
from sqlalchemy import select

from app.data.ingestion import correct_schema, ingest_upload
from app.db.models import AuditEventRow, DatasetVersionRow, ModelRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import datasets, reference, transparency
from app.platform.audit import artifact_history
from app.platform.blobs import BlobStore
from model_schema import (
    ActorKind,
    DataDictionaryEntry,
    EbmShapeFunctions,
    PiiClass,
    Principal,
    TransparencyArtifact,
    new_uuid7,
)
from model_schema.refs import ARTIFACT_TYPES, ArtifactRef

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"

#: Writers that may keep a form that is not the artifact's own `ArtifactRef`, as "path:line".
#: Empty by decision.
ALLOWED: dict[str, str] = {}


def _literal_type(value: ast.expr) -> str | None:
    """The artifact type an `entity_ref` value starts with, or None for any other subject."""
    if isinstance(value, ast.JoinedStr) and value.values:
        head = value.values[0]
        text = head.value if isinstance(head, ast.Constant) and isinstance(head.value, str) else ""
    elif isinstance(value, ast.Constant) and isinstance(value.value, str):
        text = value.value
    else:
        return None
    prefix, separator, _ = text.partition(":")
    return prefix if separator and prefix in ARTIFACT_TYPES else None


def _is_identifier(node: ast.expr) -> bool:
    """A name or attribute that ends `_id` or `.id`: a uuid, never a slug."""
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and (part.id == "id" or part.id.endswith("_id")):
            return True
        if isinstance(part, ast.Attribute) and (part.attr == "id" or part.attr.endswith("_id")):
            return True
    return False


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _has_fallback(node: ast.expr) -> bool:
    """A fallback to a text constant: `slug or '?'` or `slug if row else '?'`."""
    return any(
        (isinstance(part, ast.BoolOp) and any(_is_text(v) for v in part.values))
        or (isinstance(part, ast.IfExp) and (_is_text(part.body) or _is_text(part.orelse)))
        for part in ast.walk(node)
    )


def writers_not_in_artifact_form(tree: ast.AST) -> list[tuple[int, str]]:
    """`(line, reason)` for each artifact-type `entity_ref=` that is not `{type}:{slug}@{v}`."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.keyword) or node.arg != "entity_ref":
            continue
        value = node.value
        if _literal_type(value) is None:
            continue
        line = value.lineno
        if not isinstance(value, ast.JoinedStr):
            found.append((line, "a literal with no version"))
            continue
        has_version = any(
            isinstance(v, ast.Constant) and isinstance(v.value, str) and "@" in v.value
            for v in value.values
        )
        if not has_version:
            found.append((line, "no `@version`"))
            continue
        for part in value.values:
            if not isinstance(part, ast.FormattedValue):
                continue
            if _is_identifier(part.value):
                found.append((line, "interpolates an identifier, not the slug"))
                break
            if _has_fallback(part.value):
                found.append((line, "has a fallback value"))
                break
    return found


def _census() -> list[str]:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for line, reason in writers_not_in_artifact_form(tree):
            key = f"{path.relative_to(SRC.parent.parent)}:{line}"
            if key not in ALLOWED:
                offenders.append(f"{key} ({reason})")
    return offenders


@pytest.mark.req("FR-369")
def test_every_artifact_entity_ref_in_the_source_is_the_subjects_artifact_ref() -> None:
    offenders = _census()
    assert not offenders, f"{len(offenders)} writer(s) break the form: " + "; ".join(offenders)


@pytest.mark.req("FR-369")
def test_the_allowed_list_is_empty() -> None:
    assert ALLOWED == {}, "an entry is a decision: say who decided it and where"


# --- the census bites: each is run on a planted source --------------------------------------


def _plant(source: str) -> list[tuple[int, str]]:
    return writers_not_in_artifact_form(ast.parse(source))


@pytest.mark.req("FR-369")
@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ('f(entity_ref=f"model:{model_id}@1")', "interpolates an identifier, not the slug"),
        (
            'f(entity_ref=f"dataset_version:{version.id}@{n}")',
            "interpolates an identifier, not the slug",
        ),
        ('f(entity_ref=f"dataset:{slug}")', "no `@version`"),
        ("f(entity_ref=f\"dataset_version:{slug or '?'}@{n}\")", "has a fallback value"),
        (
            "f(entity_ref=f\"dataset_version:{d.slug if d else '?'}@{n}\")",
            "has a fallback value",
        ),
    ],
)
def test_a_planted_writer_is_reported(source: str, reason: str) -> None:
    assert [r for _, r in _plant(source)] == [reason]


@pytest.mark.req("FR-369")
@pytest.mark.parametrize(
    "source",
    [
        'f(entity_ref=f"dataset:{slug}@1")',
        'f(entity_ref=f"dataset_version:{slug}@{version}")',
        'f(entity_ref=f"validation_report:{report.id}")',
        'f(entity_ref=f"blob:gc@1")',
        'f(entity_ref=f"environment:{slug}")',
    ],
)
def test_the_artifact_form_and_the_scoped_subjects_pass(source: str) -> None:
    assert _plant(source) == []


# -- the nine writers, run: the exact `entity_ref` each one records ------------------------------
#
# The census above reads the source; these read what the writers wrote. Each test calls one writer,
# selects that writer's own event by its action, and asserts its exact ref; most also assert that no
# uuid of the subject is in any ref of the workspace. At the base each is red, because the writer's
# event carried the dataset id, a bare `dataset:{slug}` or no version, with one exception: the
# archive test is a guard. The base `_transition` fell back to `?` only when the version's Dataset
# row was missing, which no code path reaches because no code deletes a Dataset, so it wrote the
# same ref; that test holds the refactor that reads the slug from the version row.


async def _refs(database: Database, workspace_id: UUID) -> list[str]:
    async with database.session() as session:
        rows = (
            await session.execute(
                select(AuditEventRow.entity_ref)
                .where(AuditEventRow.workspace_id == workspace_id)
                .order_by(AuditEventRow.sequence)
            )
        ).scalars()
        return list(rows)


async def _refs_of(database: Database, workspace_id: UUID, action: str) -> list[str]:
    """The refs of this workspace's events with this action: one writer's own events, so an event
    another writer recorded under the same ref cannot satisfy the assert."""
    async with database.session() as session:
        rows = (
            await session.execute(
                select(AuditEventRow.entity_ref)
                .where(AuditEventRow.workspace_id == workspace_id)
                .where(AuditEventRow.action == action)
                .order_by(AuditEventRow.sequence)
            )
        ).scalars()
        return list(rows)


async def _admin_and_writer(workspace_id: UUID) -> Principal:
    """A principal holding `admin` and `analyst` here: `admin` alone holds no `dataset:write`
    (`BUILTIN_ROLES`), and these tests create a Dataset before they administer or purge it."""
    user = Principal(kind=ActorKind.USER, id=new_uuid7(), display="a@insurer.example")
    await grant_roles_as_owner(workspace_id, user.id, "admin", "analyst")
    return user


def _no_uuid_in(refs: list[str], *ids: UUID) -> None:
    for subject in ids:
        assert not any(str(subject) in ref for ref in refs), (str(subject), refs)


@pytest.mark.req("FR-369")
async def test_updating_a_dictionary_names_the_dataset_by_its_slug(
    database: Database, workspace_id: UUID
) -> None:
    admin = await _admin_and_writer(workspace_id)
    async with database.unit_of_work() as session:
        row = await datasets.create_dataset(
            session, workspace_id=workspace_id, actor=admin, slug="dictionary-subject"
        )
        dataset_id = row.id
        await datasets.update_dictionary(
            session,
            workspace_id=workspace_id,
            actor=admin,
            slug=row.slug,
            entries={"region": DataDictionaryEntry(description="Area", pii_class=PiiClass.NONE)},
        )
    assert await _refs_of(database, workspace_id, "dataset.dictionary_updated") == [
        "dataset:dictionary-subject@1"
    ]
    _no_uuid_in(await _refs(database, workspace_id), dataset_id)


@pytest.mark.req("FR-369")
async def test_setting_an_owner_names_the_dataset_by_its_slug(
    database: Database, workspace_id: UUID
) -> None:
    admin = await _admin_and_writer(workspace_id)
    async with database.unit_of_work() as session:
        row = await datasets.create_dataset(
            session, workspace_id=workspace_id, actor=admin, slug="owner-subject"
        )
        dataset_id = row.id
        await datasets.set_owner(
            session,
            workspace_id=workspace_id,
            actor=admin,
            dataset_id=dataset_id,
            owner_id=admin.id,
        )
    assert await _refs_of(database, workspace_id, "dataset.owner_changed") == [
        "dataset:owner-subject@1"
    ]
    _no_uuid_in(await _refs(database, workspace_id), dataset_id)


@pytest.mark.req("FR-369")
async def test_archiving_a_version_names_it_by_its_dataset_slug_and_number(
    database: Database, workspace_id: UUID
) -> None:
    """A guard: green at the base too. `_transition` read the Dataset by id and fell back to `?`
    only when that row was missing, which no code path reaches because no code deletes a Dataset;
    it now reads the slug from the
    version row, and this test holds that the archive event keeps the same exact ref."""
    admin = await _admin_and_writer(workspace_id)
    async with database.unit_of_work() as session:
        dataset = await datasets.create_dataset(
            session, workspace_id=workspace_id, actor=admin, slug="transition-subject"
        )
        version = await datasets.new_version(
            session, workspace_id=workspace_id, actor=admin, dataset_id=dataset.id
        )
        await datasets.archive_version(
            session,
            workspace_id=workspace_id,
            actor=admin,
            version_id=version.id,
            reason="superseded",
        )
        ids = (dataset.id, version.id)
    assert await _refs_of(database, workspace_id, "dataset_version.archived") == [
        "dataset_version:transition-subject@1"
    ]
    refs = await _refs(database, workspace_id)
    assert not any("?" in ref for ref in refs), refs
    _no_uuid_in(refs, *ids)


@pytest.mark.req("FR-369")
async def test_recording_a_split_names_the_parent_version_by_slug(
    database: Database, workspace_id: UUID
) -> None:
    admin = await _admin_and_writer(workspace_id)
    dataset_id, parent_id = await _version(database, workspace_id, admin)
    async with database.unit_of_work() as session:
        train = await datasets.derive_version(
            session,
            workspace_id=workspace_id,
            actor=admin,
            parent_version_id=parent_id,
            operation="split",
            params={"part": "train", "seed": 7},
        )
        test = await datasets.derive_version(
            session,
            workspace_id=workspace_id,
            actor=admin,
            parent_version_id=parent_id,
            operation="split",
            params={"part": "test", "seed": 7},
        )
        parent = await session.get(DatasetVersionRow, parent_id)
        assert parent is not None
        expected = f"dataset_version:{parent.slug}@{parent.version}"
        await datasets.record_split(
            session,
            workspace_id=workspace_id,
            actor=admin,
            parent_version_id=parent_id,
            name="behaviour-split",
            method="random",
            seed=7,
            parts={"train": train.id, "test": test.id},
        )
    split_refs = await _refs_of(database, workspace_id, "dataset_version.split_recorded")
    assert split_refs == [expected], (expected, split_refs)
    _no_uuid_in(await _refs(database, workspace_id), dataset_id, parent_id)


@pytest.mark.req("FR-369")
async def test_creating_a_reference_table_names_it_with_its_version(
    database: Database, workspace_id: UUID
) -> None:
    """A Reference Table is versioned (FR-70): its creation is recorded under the reference of
    its first version, `@1`, so that version's history begins with the creation (06, dated
    sentence of 2026-12-14)."""
    admin = await _with_role(database, workspace_id, "admin")
    async with database.unit_of_work() as session:
        await reference.create_table(
            session,
            workspace_id=workspace_id,
            actor=admin,
            slug="postcode-bands",
            key_columns=["postcode"],
            payload_columns=["band"],
        )
    assert await _refs_of(database, workspace_id, "reference_table.created") == [
        "reference_table:postcode-bands@1"
    ]


@pytest.mark.req("FR-369")
async def test_an_upload_and_a_schema_correction_name_the_version_by_slug(
    database: Database, blob_store: BlobStore, workspace_id: UUID
) -> None:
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
        version = outcome.version
        expected = f"dataset_version:{version.slug}@{version.version}"
        version_id = version.id
    ingested = await _refs_of(database, workspace_id, "dataset_version.ingested")
    assert ingested == [expected], (expected, ingested)
    async with database.unit_of_work() as session:
        await correct_schema(
            session,
            blob_store,
            workspace_id=workspace_id,
            actor=actor,
            version_id=version_id,
            table="policy_exposure",
            columns={"exposure_years": "float"},
        )
    corrected = await _refs_of(database, workspace_id, "dataset_version.schema_corrected")
    assert corrected == [expected], (expected, corrected)
    _no_uuid_in(await _refs(database, workspace_id), dataset_id, version_id)


@pytest.mark.req("FR-383")
@pytest.mark.req("FR-369")
async def test_a_dataset_versions_history_holds_its_creation_ingestion_and_schema_correction(
    database: Database, blob_store: BlobStore, workspace_id: UUID
) -> None:
    """#2093: the history of a Dataset Version, read by its exact reference (FR-383), holds the
    events the upload and the schema correction write, not only its creation."""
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
        ref = ArtifactRef.parse(f"dataset_version:{outcome.version.slug}@{outcome.version.version}")
        version_id = outcome.version.id
    async with database.unit_of_work() as session:
        await correct_schema(
            session,
            blob_store,
            workspace_id=workspace_id,
            actor=actor,
            version_id=version_id,
            table="policy_exposure",
            columns={"exposure_years": "float"},
        )
    async with database.session() as session:
        history = await artifact_history(session, workspace_id, ref)
    actions = [event.action for event in history.events]
    for expected in (
        "dataset_version.created",
        "dataset_version.ingested",
        "dataset_version.schema_corrected",
    ):
        assert expected in actions, (expected, actions)
    assert actions.index("dataset_version.created") < actions.index("dataset_version.ingested")
    assert actions.index("dataset_version.ingested") < actions.index(
        "dataset_version.schema_corrected"
    )


@pytest.mark.req("FR-369")
async def test_a_subject_purge_names_the_dataset_by_slug_and_refuses_an_unknown_one(
    database: Database, owner_database: Database, workspace_id: UUID
) -> None:
    admin = await _admin_and_writer(workspace_id)
    async with database.unit_of_work() as session:
        dataset = await datasets.create_dataset(
            session, workspace_id=workspace_id, actor=admin, slug="purge-subject"
        )
        dataset_id = dataset.id
        await datasets.new_version(
            session, workspace_id=workspace_id, actor=admin, dataset_id=dataset_id
        )
    # `purge_subject` has no application caller: it runs as the owner (as in `test_lineage.py`).
    async with owner_database.unit_of_work() as session:
        await datasets.purge_subject(
            session,
            workspace_id=workspace_id,
            actor=admin,
            dataset_id=dataset_id,
            subject_token="b" * 32,
            reason="DSAR 2026-115",
        )
    assert await _refs_of(database, workspace_id, "dataset.subject_purged") == [
        "dataset:purge-subject@1"
    ]
    _no_uuid_in(await _refs(database, workspace_id), dataset_id)

    before = await _refs(database, workspace_id)
    async with owner_database.unit_of_work() as session:
        with pytest.raises(PlatformError) as unknown:
            await datasets.purge_subject(
                session,
                workspace_id=workspace_id,
                actor=admin,
                dataset_id=new_uuid7(),
                subject_token="b" * 32,
                reason="DSAR 2026-116",
            )
    assert (unknown.value.code, unknown.value.status_code) == ("NOT_FOUND", 404)
    assert await _refs(database, workspace_id) == before


@pytest.mark.req("FR-369")
async def test_purging_another_workspaces_dataset_is_not_found_and_records_nothing(
    database: Database, owner_database: Database, workspace_id: UUID
) -> None:
    """The read is scoped to the caller's workspace: a dataset of another workspace answers the
    same 404 as an unknown id, and neither workspace's log gains an event."""
    owner_ws = workspace_id
    caller_ws = new_uuid7()
    owner_admin = await _admin_and_writer(owner_ws)
    caller_admin = Principal(kind=ActorKind.USER, id=new_uuid7(), display="c@insurer.example")
    await grant_roles_as_owner(caller_ws, caller_admin.id, "admin", workspace=True)
    dataset_id, _ = await _version(database, owner_ws, owner_admin)
    owner_before = await _refs(database, owner_ws)

    async with owner_database.unit_of_work() as session:
        with pytest.raises(PlatformError) as refused:
            await datasets.purge_subject(
                session,
                workspace_id=caller_ws,
                actor=caller_admin,
                dataset_id=dataset_id,
                subject_token="c" * 32,
                reason="DSAR 2026-117",
            )
    assert (refused.value.code, refused.value.status_code) == ("NOT_FOUND", 404)
    assert await _refs(database, owner_ws) == owner_before
    assert await _refs(database, caller_ws) == []


async def _model(database: Database, workspace_id: UUID) -> tuple[UUID, str, int]:
    """A draft model row (`id`, `slug`, `version`) over a fresh dataset version."""
    analyst = await _with_role(database, workspace_id, "analyst")
    _, version_id = await _version(database, workspace_id, analyst)
    async with database.unit_of_work() as session:
        row = ModelRow(
            workspace_id=workspace_id,
            model_family_slug="transparency-subject",
            version=3,
            status="draft",
            dataset_version_id=version_id,
            spec={"family": "glm", "response": "claim_count"},
            spec_hash=f"v1:sha256:{'2' * 64}",
        )
        session.add(row)
        await session.flush()
        return row.id, row.model_family_slug, row.version


def _artifact(model_id: UUID) -> TransparencyArtifact:
    return TransparencyArtifact(
        id=new_uuid7(),
        model_id=model_id,
        created_at=datetime.datetime.now(datetime.UTC),
        fidelity_statement="the EBM is the model, and its shape functions are its tables",
        ebm_shape_functions=EbmShapeFunctions(terms_blob="{}"),
    )


@pytest.mark.req("FR-369")
async def test_a_transparency_event_names_the_model_by_slug_and_version(
    database: Database, workspace_id: UUID
) -> None:
    admin = await _with_role(database, workspace_id, "admin")
    model_id, slug, version = await _model(database, workspace_id)
    async with database.unit_of_work() as session:
        await transparency.record_transparency(
            session,
            workspace_id=workspace_id,
            actor=admin,
            model_id=model_id,
            artifact=_artifact(model_id),
        )
    assert await _refs_of(database, workspace_id, "model.transparency_built") == [
        f"model:{slug}@{version}"
    ]
    _no_uuid_in(await _refs(database, workspace_id), model_id)


@pytest.mark.req("FR-369")
async def test_a_transparency_artifact_for_an_unknown_or_another_workspaces_model_is_not_found(
    database: Database, workspace_id: UUID
) -> None:
    admin = await _with_role(database, workspace_id, "admin")
    other_ws = new_uuid7()
    other_admin = Principal(kind=ActorKind.USER, id=new_uuid7(), display="o@insurer.example")
    await grant_roles_as_owner(other_ws, other_admin.id, "admin", "analyst", workspace=True)
    foreign_id, _, _ = await _model(database, other_ws)
    own_before = await _refs(database, workspace_id)
    other_before = await _refs(database, other_ws)

    for model_id in (new_uuid7(), foreign_id):
        async with database.unit_of_work() as session:
            with pytest.raises(PlatformError) as refused:
                await transparency.record_transparency(
                    session,
                    workspace_id=workspace_id,
                    actor=admin,
                    model_id=model_id,
                    artifact=_artifact(model_id),
                )
        assert (refused.value.code, refused.value.status_code) == ("NOT_FOUND", 404)
    assert await _refs(database, workspace_id) == own_before
    assert await _refs(database, other_ws) == other_before
