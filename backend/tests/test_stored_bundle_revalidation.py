"""WK-2113 S3, conditions (1) and (2): a STORED bundle that prices on a `control` operand is
re-validated at every entry that reads it, and refused (FR-88, FR-240; aud-intent2 cell B1).

DB-backed: needs the database and the blob store, so it runs only in a window the lead grants.
**WRITTEN, NOT RUN** (the preparing seat had no DB). Each entry point is one test, named for the
function in aud-intent2's path table:

* approval chain   : `platform/deployments.py::submit_request` (`POST .../deployment-requests`)
* deploy           : `platform/deployments.py::deploy`        (`POST .../deployments`)
* rollback         : `platform/deployments.py::rollback`      (`POST .../deployments/rollback`)
* switch PREPARE   : `api/score.py::hydrate_for_switch`

Each asserts the RFC 9457 problem with the named code and the version, hash and operand in its
detail, never a 500, no Deployment row written, and **exactly one** audit event for the refused
load naming version, hash and operand (ruling "2026-11-13 19:58:03 GMT", condition (2)).

The refusal status, the audit action and its `after` keys are named constants below (rulings
2026-11-13 21:17:39 and 21:23:21: 409, `rating_version.load_refused`, re-validation at submit,
deploy, rollback and switch PREPARE, the decision itself not reading the bundle).

The offending bundle is `fixtures/stored_bundles/offender.bundle.json`: a real compiled bundle
whose GLM carries the risk interaction `region_x_yoa` over the `control` Factor `yoa`, built by
turning S1's compile guard off for the construction only (see the README, `gen/make_fixtures.py`).
Its `content_hash` equals the clean fixture's: the hash covers the pins, not the carried Factor
payloads, so **a hash cannot tell a re-validated bundle from an unchecked one**.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from typing import Any
from uuid import UUID, uuid4

import pytest
from backend.tests import test_deployments as _deployments
from backend.tests.approved_rows import add_approved
from backend.tests.conftest_db import edit_held_row_as_owner
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AuditEventRow, DeploymentRow, RatingVersionRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform.bundle_slot import BundleSlot
from app.platform.deployment_switch import SwitchMessage
from model_schema import ArtifactRef, new_uuid7

api_settings = _deployments.api_settings
client = _deployments.client
seat = _deployments.seat
deploy = _deployments.deploy
request_into = _deployments.request_into

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "stored_bundles"

CODE = "CONTROL_FACTOR_IN_RATEABLE_PATH"
#: DP-2 (ruling 2026-11-13 21:17:39): the stored artifact conflicts with the current rules, 409.
REFUSAL_STATUS = 409
#: The audit action for a refused load (`03` §4.3); its `after` keys are `bundle_hash`, `refusal`.
REFUSAL_ACTION = "rating_version.load_refused"
OPERAND = "yoa"
INTERACTION = "region_x_yoa"


async def stored_version(
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    fixture: str,
    *,
    author: UUID | None = None,
) -> tuple[str, str]:
    """An `approved` Rating Version whose bundle is the fixture's bytes in the blob store.

    Returns (`rating_version:<slug>@1`, `content_hash`). `row.bundle` carries exactly the two
    keys `_fetch_bundle` reads: `content_hash` and `blob_sha256`.
    """
    return await stored_version_bytes(
        database, blob_store, workspace_id, (FIXTURES / fixture).read_bytes(), author=author
    )


async def stored_version_bytes(
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    payload: bytes,
    *,
    author: UUID | None = None,
    algorithm_ref: str | None = None,
    pins: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """`stored_version` for a bundle's bytes built in the test (#1943). `algorithm_ref` and
    `pins` are the row's, for a test that needs `revalidate` to read them."""
    import json

    content_hash = json.loads(payload)["content_hash"]
    async with database.unit_of_work() as session:
        ref = await blob_store.put(session, payload, "application/json")
        slug = f"rv-{uuid4().hex[:8]}"
        await add_approved(
            session,
            RatingVersionRow(
                workspace_id=workspace_id,
                slug=slug,
                version=1,
                status="approved",
                dataset_version_id=uuid4(),
                model_ref="model:motor-ad-frequency@7",
                algorithm_ref=algorithm_ref,
                pins=pins,
                created_by=author or new_uuid7(),
                bundle={
                    "content_hash": content_hash,
                    "bytes": len(payload),
                    "compiled_at": "2026-11-13T00:00:00+00:00",
                    "blob_sha256": ref.sha256,
                },
            ),
        )
    return f"rating_version:{slug}@1", content_hash


async def refusal_events(database: Database, workspace_id: UUID) -> list[AuditEventRow]:
    async with database.session() as session:
        return list(
            (
                await session.execute(
                    select(AuditEventRow).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.action == REFUSAL_ACTION,
                    )
                )
            )
            .scalars()
            .all()
        )


def assert_problem(response: Any, ref: str, content_hash: str) -> None:
    """An RFC 9457 problem with the named code, never a 500, naming version, hash, operand."""
    assert response.status_code != 500, response.text
    assert response.status_code == REFUSAL_STATUS, response.text
    body = response.json()
    assert body["code"] == CODE
    assert ref in body["detail"]
    assert OPERAND in body["detail"]
    assert content_hash.removeprefix("sha256:") in body["detail"]


async def assert_one_event(
    database: Database, workspace_id: UUID, ref: str, content_hash: str
) -> None:
    events = await refusal_events(database, workspace_id)
    assert len(events) == 1, [e.action for e in events]
    event = events[0]
    assert event.entity_ref == ref
    after = event.after or {}
    assert after.get("bundle_hash") == content_hash
    assert OPERAND in str(after.get("refusal"))


async def deployments_written(database: Database, workspace_id: UUID) -> int:
    async with database.session() as session:
        return len(
            (
                await session.execute(
                    select(DeploymentRow.id).where(DeploymentRow.workspace_id == workspace_id)
                )
            ).all()
        )


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_a_deployment_request_for_a_stored_control_operand_bundle_is_refused(
    client: TestClient, database: Database, blob_store: Any, workspace_id: UUID, seat: Any
) -> None:
    """Approval chain: `submit_request` reads the stored bundle through
    `_approved_compiled_version`.

    Ruling 21:23:21 (4): the check sits at submission, not at the decision; `deploy` re-validates
    again, which also covers a rules upgrade between the two.
    """
    deployer = await seat("deployer")
    ref, content_hash = await stored_version(
        database, blob_store, workspace_id, "offender.bundle.json"
    )
    refused = request_into(client, deployer, "prod", ref)
    assert_problem(refused, ref, content_hash)
    await assert_one_event(database, workspace_id, ref, content_hash)


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_a_deploy_of_a_stored_control_operand_bundle_is_refused_and_writes_nothing(
    client: TestClient, database: Database, blob_store: Any, workspace_id: UUID, seat: Any
) -> None:
    deployer = await seat("deployer")
    ref, content_hash = await stored_version(
        database, blob_store, workspace_id, "offender.bundle.json"
    )
    refused = deploy(client, deployer, "dev", ref)
    assert_problem(refused, ref, content_hash)
    assert await deployments_written(database, workspace_id) == 0
    await assert_one_event(database, workspace_id, ref, content_hash)


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_a_rollback_to_a_stored_control_operand_bundle_is_refused(
    client: TestClient, database: Database, blob_store: Any, workspace_id: UUID, seat: Any
) -> None:
    """Rollback reuses an earlier Deployment's `bundle_hash` and never recompiles (aud-intent2 B1).

    The earlier version is deployed while its stored bundle is clean, then its bundle is replaced
    in the row by the offending one: the state of a version approved and deployed before the fix
    (a fixture UPDATE; a real version cannot recompile, `RATING_VERSION_IMMUTABLE`).
    """
    deployer = await seat("deployer")
    first, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
    second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
    assert deploy(client, deployer, "dev", first).status_code == 201
    assert deploy(client, deployer, "dev", second).status_code == 201
    offender_ref, content_hash = await stored_version(
        database, blob_store, workspace_id, "offender.bundle.json"
    )
    async with database.session() as session:
        stored = (
            await session.execute(
                select(RatingVersionRow.bundle).where(
                    RatingVersionRow.workspace_id == workspace_id,
                    RatingVersionRow.slug == offender_ref.split(":")[1].split("@")[0],
                )
            )
        ).scalar_one()
    # This test is ABOUT a database edited outside the application: the database holds an
    # approved version's bundle (ADR-2157), so the edit is an owner's, with the one content
    # guard disabled for it (`edit_held_row_as_owner`), never a login-role UPDATE.
    await edit_held_row_as_owner(
        "rating_versions",
        "rating_versions_content_guard",
        "UPDATE rating_versions SET bundle = CAST(:bundle AS jsonb) "
        "WHERE workspace_id = :workspace_id AND slug = :slug",
        bundle=json.dumps(stored),
        workspace_id=workspace_id,
        slug=first.split(":")[1].split("@")[0],
    )
    before = await deployments_written(database, workspace_id)
    back = client.post(
        "/api/v1/environments/dev/deployments/rollback",
        json={"rating_version_ref": first, "reason": "regression"},
        headers=deployer.headers,
    )
    assert_problem(back, first, content_hash)
    assert await deployments_written(database, workspace_id) == before
    await assert_one_event(database, workspace_id, first, content_hash)


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("FR-268")
@pytest.mark.asyncio
async def test_switch_prepare_refuses_a_stored_control_operand_bundle_and_audits_once(
    database: Database, blob_store: Any, workspace_id: UUID
) -> None:
    """PREPARE hydrates the bundle a Deployment names; a refusal means the process does not
    acknowledge (`DEPLOY_SWITCH_INCOMPLETE` upstream), so no Deployment is written."""
    from app.api.score import hydrate_for_switch

    ref, content_hash = await stored_version(
        database, blob_store, workspace_id, "offender.bundle.json"
    )
    message = SwitchMessage(
        switch_id=str(new_uuid7()),
        phase="prepare",
        workspace_id=workspace_id,
        environment="dev",
        deployment_id=new_uuid7(),
        rating_version_ref=ref,
        bundle_hash=content_hash,
        payload_sha256=hashlib.sha256((FIXTURES / "offender.bundle.json").read_bytes()).hexdigest(),
    )
    with pytest.raises(PlatformError) as refused:
        await hydrate_for_switch(database, blob_store, BundleSlot(), message)
    assert refused.value.code == CODE
    assert ref in str(refused.value.detail)
    assert OPERAND in str(refused.value.detail)
    await assert_one_event(database, workspace_id, ref, content_hash)


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
@pytest.mark.req("NFR-498")
@pytest.mark.asyncio
async def test_a_governance_refusal_is_audited_every_time_as_the_acting_principal(
    client: TestClient, database: Database, blob_store: Any, workspace_id: UUID, seat: Any
) -> None:
    """Amendment 3 (b), in ONE worker (one slot): a refused deploy, then a refused score of the same
    hash, write TWO events; a second refused deploy writes a THIRD; a repeated score writes none.
    The DP-1 memo de-duplicates scoring-path load refusals only; a deploy is a governance act by a
    named principal and is never de-duplicated."""
    from app.api.score import _compiled_for
    from model_schema import ActorKind, Principal

    deployer = await seat("deployer")
    ref_str, content_hash = await stored_version(
        database, blob_store, workspace_id, "offender.bundle.json"
    )
    ref = ArtifactRef.parse(ref_str)
    slot = client.app.state.bundle_slot  # type: ignore[attr-defined]
    requester = Principal(kind=ActorKind.USER, id=new_uuid7(), display="scorer")

    async def score() -> None:
        with pytest.raises(PlatformError):
            await _compiled_for(
                database,
                blob_store,
                slot,
                database=database,
                workspace_id=workspace_id,
                ref=ref,
                requester=requester,
            )

    assert_problem(deploy(client, deployer, "dev", ref_str), ref_str, content_hash)
    assert len(await refusal_events(database, workspace_id)) == 1
    await score()
    assert len(await refusal_events(database, workspace_id)) == 2
    assert_problem(deploy(client, deployer, "dev", ref_str), ref_str, content_hash)
    assert len(await refusal_events(database, workspace_id)) == 3
    await score()
    events = await refusal_events(database, workspace_id)
    assert len(events) == 3, "a repeated score writes no further event"
    by_actor = sorted(str(e.actor.get("id")) for e in events)
    assert by_actor.count(str(deployer.id)) == 2  # both deploys, the acting principal
    scored = [e for e in events if e.actor.get("kind") == "system"]
    assert len(scored) == 1
    assert (scored[0].after or {}).get("requested_by") == str(requester.id)


def _offset_source_absent_bytes() -> bytes:
    """The clean bundle, its GLM's model offset naming a source the bundle does not carry."""
    import json

    raw = json.loads((FIXTURES / "clean.bundle.json").read_text())
    spec = raw["resolved_payloads"]["model:motor-freq-glm@1"]["spec"]
    spec["offset"] = {"kind": "model", "offset_model_ref": "model:motor-source@1"}
    return json.dumps(raw).encode()


def _assert_unpinned_problem(response: Any, ref: str, content_hash: str) -> None:
    assert response.status_code == REFUSAL_STATUS, response.text
    body = response.json()
    assert body["code"] == "RATING_VERSION_UNPINNED"
    assert ref in body["detail"]
    assert "model:motor-source@1" in body["detail"]
    assert content_hash.removeprefix("sha256:") in body["detail"]


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
@pytest.mark.parametrize("act", ["submit", "deploy", "rollback"])
async def test_submit_deploy_and_rollback_refuse_a_bundle_missing_its_offset_source_by_name(
    act: str,
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """#1943 D3: a stored Bundle whose model offset names a source it does not carry is refused
    at submit, deploy and rollback with `RATING_VERSION_UNPINNED` (409, audited once, no
    Deployment written); it was an unnamed 500. Rollback reuses an earlier Deployment, so its
    version is deployed while clean and its stored bundle is then swapped, as in
    `test_a_rollback_to_a_stored_control_operand_bundle_is_refused`."""
    deployer = await seat("deployer")
    ref, content_hash = await stored_version_bytes(
        database, blob_store, workspace_id, _offset_source_absent_bytes()
    )
    written = 0
    if act == "rollback":
        first, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        assert deploy(client, deployer, "dev", first).status_code == 201
        assert deploy(client, deployer, "dev", second).status_code == 201
        written = await deployments_written(database, workspace_id)
        async with database.session() as session:
            stored = (
                await session.execute(
                    select(RatingVersionRow.bundle).where(
                        RatingVersionRow.workspace_id == workspace_id,
                        RatingVersionRow.slug == ref.split(":")[1].split("@")[0],
                    )
                )
            ).scalar_one()
        # The database holds a deployed version's bundle (ADR-2157): the swap is an owner's edit.
        await edit_held_row_as_owner(
            "rating_versions",
            "rating_versions_content_guard",
            "UPDATE rating_versions SET bundle = CAST(:bundle AS jsonb) "
            "WHERE workspace_id = :workspace_id AND slug = :slug",
            bundle=json.dumps(stored),
            workspace_id=workspace_id,
            slug=first.split(":")[1].split("@")[0],
        )
        ref = first
    if act == "submit":
        refused = request_into(client, deployer, "prod", ref)
    elif act == "deploy":
        refused = deploy(client, deployer, "dev", ref)
    else:
        refused = client.post(
            "/api/v1/environments/dev/deployments/rollback",
            json={"rating_version_ref": ref, "reason": "regression"},
            headers=deployer.headers,
        )
    _assert_unpinned_problem(refused, ref, content_hash)
    assert await deployments_written(database, workspace_id) == written
    events = await refusal_events(database, workspace_id)
    assert [e.entity_ref for e in events] == [ref]


@pytest.mark.req("FR-217")
@pytest.mark.req("FR-237")
@pytest.mark.req("FR-240")
@pytest.mark.asyncio
async def test_deploy_refuses_a_version_mounting_a_sub_graph_its_pins_do_not_carry_by_name(
    client: TestClient, database: Database, blob_store: Any, workspace_id: UUID, seat: Any
) -> None:
    """#1943: `revalidate`'s second half (`check_rateable_intent`) refuses a version, with pins,
    whose algorithm mounts a sub-graph those pins do not carry at that version
    (`RATING_VERSION_UNPINNED`). It answered 500 (the code was not a load-guard code); it is now a
    409 with one `rating_version.load_refused` event and no Deployment. The stored Bundle is the
    clean fixture, so the first half passes and the refusal is the second half's."""
    from backend.tests.test_rating_version_compile import (
        _empty_pins,
        _mounting_algorithm,
        _ncd_sub_graph,
    )

    deployer = await seat("deployer", "analyst")
    made = client.post("/api/v1/sub-graphs", json=_ncd_sub_graph(), headers=deployer.headers)
    assert made.status_code == 201, made.text
    algorithm = client.post(
        "/api/v1/rating-algorithms", json=_mounting_algorithm(), headers=deployer.headers
    )
    assert algorithm.status_code == 201, algorithm.text
    ref, content_hash = await stored_version_bytes(
        database,
        blob_store,
        workspace_id,
        (FIXTURES / "clean.bundle.json").read_bytes(),
        algorithm_ref="rating_algorithm:mounting@1",
        pins=_empty_pins(),
    )
    refused = deploy(client, deployer, "dev", ref)
    assert refused.status_code == REFUSAL_STATUS, refused.text
    body = refused.json()
    assert body["code"] == "RATING_VERSION_UNPINNED"
    assert ref in body["detail"]
    assert "sub_graph:ncd-ladder@1" in body["detail"]
    assert content_hash.removeprefix("sha256:") in body["detail"]
    assert await deployments_written(database, workspace_id) == 0
    events = await refusal_events(database, workspace_id)
    assert [e.entity_ref for e in events] == [ref]


async def _pin_a_model_whose_source_has_an_offset(
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    deployer: Any,
    slug: str,
) -> None:
    """Give the stored version `slug` an algorithm and a pin for a model C that is offset from B,
    which is offset from A. The fit refuses C (#1943 D4), so C is the hand-written row of
    `test_rating_version_compile.py`: written past the fit. The Bundle the version stores is
    untouched (the clean fixture), so it loads and prices: the pinned model is never called."""
    from backend.tests.approved_rows import mark_approved
    from backend.tests.test_model_offset_jobs import _residual_spec
    from backend.tests.test_prediction import _fitted_residual_pair
    from backend.tests.test_rating_version_compile import _empty_pins, _minimal_algorithm

    from app.db.models import ModelRow
    from app.platform import modelling as model_service

    made = client.post(
        "/api/v1/rating-algorithms", json=_minimal_algorithm(), headers=deployer.headers
    )
    assert made.status_code == 201, made.text
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    async with database.unit_of_work() as session:
        b_row = await session.get(ModelRow, pair.residual_id)
        assert b_row is not None
        b_ref = f"model:{b_row.model_family_slug}@{b_row.version}"
        c_row, _ = await model_service.reserve_model(
            session,
            workspace_id=workspace_id,
            actor=pair.actor,
            spec=_residual_spec(pair.v2_id, pair.resid_flag_id, pair.split2, ref=b_ref),
        )
        c_row.fit_result = b_row.fit_result
        c_row.diagnostics_id = b_row.diagnostics_id
        c_row.status = "fitted"
        await session.flush()
        await mark_approved(session, c_row)
        c_ref = f"model:{c_row.model_family_slug}@{c_row.version}"
        pins = {**_empty_pins(), "models": [c_ref]}
    # The version is approved, so the database holds its algorithm and pins (ADR-2157): giving it
    # a pin after the fact is an owner's edit.
    await edit_held_row_as_owner(
        "rating_versions",
        "rating_versions_content_guard",
        "UPDATE rating_versions SET algorithm_ref = :algorithm_ref, pins = CAST(:pins AS jsonb) "
        "WHERE workspace_id = :workspace_id AND slug = :slug",
        algorithm_ref="rating_algorithm:minimal@1",
        pins=json.dumps(pins),
        workspace_id=workspace_id,
        slug=slug,
    )


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("act", ["submit", "deploy", "rollback"])
async def test_a_version_pinning_a_two_level_offset_model_is_refused_with_one_event(
    act: str,
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """#1943 point 1: a stored version that pins, and never calls, a model whose offset source has
    an offset of its own still prices (its Bundle is the clean fixture), but submit, deploy and
    rollback refuse it, `MODEL_OFFSET_REF_INVALID` (409) with exactly one
    `rating_version.load_refused` event and no Deployment, like every other revalidation refusal."""
    deployer = await seat("deployer", "analyst")
    ref, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
    if act == "rollback":
        second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        assert deploy(client, deployer, "dev", ref).status_code == 201
        assert deploy(client, deployer, "dev", second).status_code == 201
    await _pin_a_model_whose_source_has_an_offset(
        client, database, blob_store, workspace_id, deployer, ref.split(":")[1].split("@")[0]
    )
    before = await deployments_written(database, workspace_id)
    if act == "submit":
        refused = request_into(client, deployer, "prod", ref)
    elif act == "deploy":
        refused = deploy(client, deployer, "dev", ref)
    else:
        refused = client.post(
            "/api/v1/environments/dev/deployments/rollback",
            json={"rating_version_ref": ref, "reason": "regression"},
            headers=deployer.headers,
        )
    assert refused.status_code == REFUSAL_STATUS, refused.text
    assert refused.json()["code"] == "MODEL_OFFSET_REF_INVALID"
    assert await deployments_written(database, workspace_id) == before
    events = await refusal_events(database, workspace_id)
    assert [e.entity_ref for e in events] == [ref]
    assert "MODEL_OFFSET_REF_INVALID" in str((events[0].after or {}).get("refusal"))


# -- #1943 review: every refusal the pin re-resolution raises is audited ----------------------

#: The refusals the pin re-resolution can answer for a version that pins a model offset from
#: another model (FR-116) or whose pin no longer resolves, as (status, code). Each cause is
#: written in its final state, never edited afterwards: a fitted Model is immutable in the
#: database (02 R2) and an approved Rating Version is held, so no test updates either. "The
#: reference names something that is not a model" is not here: a stored spec cannot hold it
#: (the last test of this file).
PIN_REFUSALS: dict[str, tuple[int, str]] = {
    "unfitted_source": (409, "MODEL_OFFSET_REF_INVALID"),
    "not_a_glm": (409, "MODEL_OFFSET_REF_INVALID"),
    "link_differs": (409, "MODEL_OFFSET_REF_INVALID"),
    "two_level": (409, "MODEL_OFFSET_REF_INVALID"),
    "source_missing": (404, "NOT_FOUND"),
    "source_factors_missing": (404, "NOT_FOUND"),
    "pinned_algorithm_gone": (404, "NOT_FOUND"),
}


async def _a_version_pinning_a_model_offset(
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    deployer: Any,
    cause: str | None,
) -> tuple[str, dict[str, Any]]:
    """A stored version that pins a model C, offset from a one-level source X, in the state
    `cause` names (`None`: nothing wrong, the version is accepted).

    C and X are hand-written rows (the fit refuses a chain, and a test plants past it, as
    `_pin_a_model_whose_source_has_an_offset` does), X a fitted copy of the base model of
    `_fitted_residual_pair`. Every row is written in its final state: X gets its spec, fit and
    status in one write while it is a draft, and the version is written with its algorithm and
    pins. Returns the version's ref and the references a test asserts on.
    """
    from backend.tests.approved_rows import mark_approved
    from backend.tests.test_model_offset_jobs import _residual_spec
    from backend.tests.test_prediction import _fitted_residual_pair
    from backend.tests.test_rating_version_compile import _empty_pins, _minimal_algorithm

    from app.db.models import ModelRow
    from app.platform import modelling as model_service
    from model_schema import GlmSpec

    ebm_fit: Any = None
    if cause == "not_a_glm":
        from backend.tests.test_ebm_model_jobs import _fitted_ebm

        from model_schema import JobStatus

        ebm_id, status = await _fitted_ebm(database, blob_store, workspace_id)
        assert status is JobStatus.SUCCEEDED
        async with database.session() as other:
            ebm = await other.get(ModelRow, ebm_id)
        assert ebm is not None
        assert ebm.fit_result is not None
        ebm_fit = ebm.fit_result
    algorithm_ref = "rating_algorithm:minimal@1"
    if cause == "pinned_algorithm_gone":
        algorithm_ref = "rating_algorithm:gone@1"  # never written
    else:
        made = client.post(
            "/api/v1/rating-algorithms", json=_minimal_algorithm(), headers=deployer.headers
        )
        assert made.status_code == 201, made.text
    pair = await _fitted_residual_pair(database, blob_store, workspace_id)
    async with database.unit_of_work() as session:
        base_row = await session.get(ModelRow, pair.base_id)
        residual_row = await session.get(ModelRow, pair.residual_id)
        assert base_row is not None
        assert residual_row is not None
        if cause == "source_missing":
            source_ref = f"model:gone-{uuid4().hex[:6]}@1"  # never written
        else:
            source_spec = GlmSpec.model_validate(base_row.spec).model_copy(
                update={"model_family_slug": f"src-{uuid4().hex[:6]}"}
            )
            source_row, _ = await model_service.reserve_model(
                session, workspace_id=workspace_id, actor=pair.actor, spec=source_spec
            )
            if cause != "unfitted_source":
                source_row.diagnostics_id = base_row.diagnostics_id
                source_row.fit_result = ebm_fit if cause == "not_a_glm" else base_row.fit_result
                if cause == "source_factors_missing":
                    source_row.spec = {**source_row.spec, "factors": [str(uuid4())]}
                if cause == "two_level":
                    two_level_ref = f"model:{residual_row.model_family_slug}@{residual_row.version}"
                    source_row.spec = {
                        **source_row.spec,
                        "offset": {
                            **source_row.spec["offset"],
                            "kind": "model",
                            "offset_model_ref": two_level_ref,
                        },
                    }
                source_row.status = "fitted"
                await session.flush()
            source_ref = f"model:{source_row.model_family_slug}@{source_row.version}"
        pinned_row, _ = await model_service.reserve_model(
            session,
            workspace_id=workspace_id,
            actor=pair.actor,
            spec=_residual_spec(
                pair.v2_id,
                pair.resid_flag_id,
                pair.split2,
                ref=source_ref,
                link="identity" if cause == "link_differs" else "log",
            ),
        )
        pinned_row.fit_result = residual_row.fit_result
        pinned_row.diagnostics_id = residual_row.diagnostics_id
        pinned_row.status = "fitted"
        await session.flush()
        await mark_approved(session, pinned_row)
        pinned_ref = f"model:{pinned_row.model_family_slug}@{pinned_row.version}"
    ref, _ = await stored_version_bytes(
        database,
        blob_store,
        workspace_id,
        (FIXTURES / "clean.bundle.json").read_bytes(),
        algorithm_ref=algorithm_ref,
        pins={**_empty_pins(), "models": [pinned_ref]},
    )
    return ref, {"source_ref": source_ref, "algorithm_ref": algorithm_ref}


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("cause", sorted(PIN_REFUSALS))
@pytest.mark.parametrize("act", ["submit", "deploy", "rollback"])
async def test_every_refusal_of_a_pin_re_resolution_is_audited_with_one_event(
    act: str,
    cause: str,
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """#1943 review: submit, deploy and rollback refuse a version whose pin no longer resolves, or
    whose pinned model's offset source is refused by the resolver, with the resolver's own status
    and code, no Deployment, and exactly one `rating_version.load_refused` event naming the code
    (FR-243: a refused submit, deploy or rollback writes its own event, every time).

    Each cause is written in its final state; the rollback case plants the version's earlier
    Deployment (a rollback needs one) and deploys a second, valid version after it."""
    from backend.tests.test_score import plant_deployment

    status, code = PIN_REFUSALS[cause]
    deployer = await seat("deployer", "analyst")
    ref, handles = await _a_version_pinning_a_model_offset(
        client, database, blob_store, workspace_id, deployer, cause
    )
    if act == "rollback":
        await plant_deployment(database, workspace_id, "dev", ref)
        second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        assert deploy(client, deployer, "dev", second).status_code == 201
    written = await deployments_written(database, workspace_id)
    if act == "submit":
        refused = request_into(client, deployer, "prod", ref)
    elif act == "deploy":
        refused = deploy(client, deployer, "dev", ref)
    else:
        refused = client.post(
            "/api/v1/environments/dev/deployments/rollback",
            json={"rating_version_ref": ref, "reason": "regression"},
            headers=deployer.headers,
        )
    assert refused.status_code == status, refused.text
    assert refused.json()["code"] == code, refused.text
    if cause == "source_missing":
        assert handles["source_ref"] in refused.json()["detail"]
    if cause == "pinned_algorithm_gone":
        assert handles["algorithm_ref"] in refused.json()["detail"]
    assert await deployments_written(database, workspace_id) == written
    events = await refusal_events(database, workspace_id)
    assert [e.entity_ref for e in events] == [ref]
    assert code in str((events[0].after or {}).get("refusal"))


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("act", ["submit", "deploy", "rollback"])
async def test_a_5xx_raised_while_a_pin_is_re_resolved_is_not_recorded_as_a_refusal(
    act: str,
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """FR-243 (scoped 2026-11-22): a 5xx raised by the pin re-resolution is an outage, not a
    decision. It passes through with its own status and code, and no
    `rating_version.load_refused` event is written. The 5xx is planted in the resolver's seat
    (`check_rateable_intent`, the call `revalidate` makes over the version's pins), at submit,
    deploy and rollback; a 4xx planted the same way is recorded (the control, in the test above).
    """
    from backend.tests.test_rating_version_compile import _empty_pins, _minimal_algorithm
    from backend.tests.test_score import plant_deployment

    from app.platform import bundle_hydration

    deployer = await seat("deployer", "analyst")
    made = client.post(
        "/api/v1/rating-algorithms", json=_minimal_algorithm(), headers=deployer.headers
    )
    assert made.status_code == 201, made.text
    ref, _ = await stored_version_bytes(
        database,
        blob_store,
        workspace_id,
        (FIXTURES / "clean.bundle.json").read_bytes(),
        algorithm_ref="rating_algorithm:minimal@1",
        pins=_empty_pins(),
    )
    if act == "rollback":
        await plant_deployment(database, workspace_id, "dev", ref)
        second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        assert deploy(client, deployer, "dev", second).status_code == 201

    async def outage(*_: Any, **__: Any) -> None:
        # A registered 503 code (an unregistered one is a ValueError, hence a 500); the resolver's
        # real 5xx would be an outage of the store it reads, and what matters is the status.
        raise PlatformError("DEPLOY_SWITCH_INCOMPLETE", "Outage", 503, "the store is down")

    monkeypatch.setattr(bundle_hydration, "check_rateable_intent", outage)
    written = await deployments_written(database, workspace_id)
    if act == "submit":
        refused = request_into(client, deployer, "prod", ref)
    elif act == "deploy":
        refused = deploy(client, deployer, "dev", ref)
    else:
        refused = client.post(
            "/api/v1/environments/dev/deployments/rollback",
            json={"rating_version_ref": ref, "reason": "regression"},
            headers=deployer.headers,
        )
    assert refused.status_code == 503, refused.text
    assert refused.json()["code"] == "DEPLOY_SWITCH_INCOMPLETE", refused.text
    assert await deployments_written(database, workspace_id) == written
    assert await refusal_events(database, workspace_id) == []


@pytest.mark.req("FR-240")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_hash_mismatch_met_inside_revalidate_is_recorded_exactly_once(
    database: Database, blob_store: Any, workspace_id: UUID
) -> None:
    """FR-240 beside FR-243's scoped sentence: the mismatch is a 5xx and IS recorded. The version
    declares its algorithm and pins, so `revalidate` goes on to the `except PlatformError` clause
    that leaves a pin's 5xx unrecorded; the mismatch is raised by the loader before it, is
    answered as the 500 `BUNDLE_HASH_MISMATCH`, and writes one event as the acting principal."""
    from backend.tests.test_rating_version_compile import _empty_pins

    from app.platform.bundle_hydration import revalidate
    from model_schema import ActorKind, Principal

    forged = json.loads((FIXTURES / "clean.bundle.json").read_bytes())
    # The recorded and the carried hash agree; the content does not.
    forged["content_hash"] = "sha256:" + "6" * 64
    ref, _ = await stored_version_bytes(
        database,
        blob_store,
        workspace_id,
        json.dumps(forged).encode(),
        algorithm_ref="rating_algorithm:minimal@1",
        pins=_empty_pins(),
    )
    actor = Principal(kind=ActorKind.USER, id=new_uuid7(), display="actor")
    async with database.session() as session:
        with pytest.raises(PlatformError) as refused:
            await revalidate(
                session,
                database=database,
                blob_store=blob_store,
                slot=BundleSlot(),
                workspace_id=workspace_id,
                ref=ArtifactRef.parse(ref),
                actor=actor,
            )
    assert (refused.value.code, refused.value.status_code) == ("BUNDLE_HASH_MISMATCH", 500)
    (event,) = await refusal_events(database, workspace_id)
    assert event.entity_ref == ref
    assert event.actor.get("id") == str(actor.id)
    assert str((event.after or {}).get("refusal")).startswith("hash mismatch")


@pytest.mark.req("FR-116")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_the_version_of_the_pin_refusal_tests_is_accepted_when_nothing_is_planted(
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """The control of the test above: the same version, with a one-level offset source and no
    planted cause, deploys (201) and writes no refusal event. A refusal there is therefore the
    planted cause's."""
    deployer = await seat("deployer", "analyst")
    ref, _ = await _a_version_pinning_a_model_offset(
        client, database, blob_store, workspace_id, deployer, None
    )
    accepted = deploy(client, deployer, "dev", ref)
    assert accepted.status_code == 201, accepted.text
    assert await refusal_events(database, workspace_id) == []


@pytest.mark.req("FR-116")
@pytest.mark.asyncio
async def test_an_offset_ref_that_is_not_a_model_is_refused_by_the_resolver_not_held_by_a_spec(
    database: Database, workspace_id: UUID
) -> None:
    """The first of `resolve_offset_model`'s five refusals, "the reference names something that
    is not a model", cannot be planted on a stored version: `offset_model_ref` is a `ModelRef`
    (`model:<slug>@<n>`, model_schema/refs.py:78), so a spec naming another type fails
    validation when the model row is read (`to_model`), before the resolver is called, and not as
    a `PlatformError`. The branch is reached by a direct call, as spec validation makes it
    (`model_specs.py`), and that is what this test does."""
    from pydantic import ValidationError

    from app.platform.modelling import resolve_offset_model
    from model_schema import OffsetSpec

    with pytest.raises(ValidationError):
        OffsetSpec(kind="model", offset_model_ref="rate_table:ncd@1")
    async with database.unit_of_work() as session:
        with pytest.raises(PlatformError) as caught:
            await resolve_offset_model(
                session, workspace_id=workspace_id, ref="rate_table:ncd@1", caller_link="log"
            )
    assert caught.value.status_code == 409
    assert caught.value.code == "MODEL_OFFSET_REF_INVALID"


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("act", ["submit", "deploy", "rollback"])
async def test_a_refusal_with_no_detail_is_recorded_with_its_title_never_as_none(
    act: str,
    client: TestClient,
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    seat: Any,
) -> None:
    """The event's `refusal` text is the refusal's detail, and its title when the refusal has none.

    A pinned rate table whose key is bound to a Factor that does not resolve is refused by the
    resolver as `NOT_FOUND` "Factor not found" (404) with no detail. The event recorded for it
    reads `NOT_FOUND: Factor not found`, never `NOT_FOUND: None`. The Factor is a reference that
    names nothing, which is what the resolver sees when the Factor has gone."""
    from types import SimpleNamespace

    from backend.tests.test_fr240_governance import _table_keyed_on
    from backend.tests.test_rating_version_compile import _empty_pins, _minimal_algorithm
    from backend.tests.test_score import plant_deployment

    deployer = await seat("deployer", "analyst")
    made = client.post(
        "/api/v1/rating-algorithms", json=_minimal_algorithm(), headers=deployer.headers
    )
    assert made.status_code == 201, made.text
    async with database.unit_of_work() as session:
        pin = await _table_keyed_on(
            session,
            workspace_id,
            SimpleNamespace(id=new_uuid7()),
            "factor:gone-factor@1",
            "gone_factor",
        )
    ref, _ = await stored_version_bytes(
        database,
        blob_store,
        workspace_id,
        (FIXTURES / "clean.bundle.json").read_bytes(),
        algorithm_ref="rating_algorithm:minimal@1",
        pins={**_empty_pins(), "rate_tables": [pin]},
    )
    if act == "rollback":
        await plant_deployment(database, workspace_id, "dev", ref)
        second, _ = await stored_version(database, blob_store, workspace_id, "clean.bundle.json")
        assert deploy(client, deployer, "dev", second).status_code == 201
    written = await deployments_written(database, workspace_id)
    if act == "submit":
        refused = request_into(client, deployer, "prod", ref)
    elif act == "deploy":
        refused = deploy(client, deployer, "dev", ref)
    else:
        refused = client.post(
            "/api/v1/environments/dev/deployments/rollback",
            json={"rating_version_ref": ref, "reason": "regression"},
            headers=deployer.headers,
        )
    assert refused.status_code == 404, refused.text
    assert refused.json()["code"] == "NOT_FOUND", refused.text
    assert await deployments_written(database, workspace_id) == written
    events = await refusal_events(database, workspace_id)
    assert [e.entity_ref for e in events] == [ref]
    assert (events[0].after or {}).get("refusal") == "NOT_FOUND: Factor not found"
