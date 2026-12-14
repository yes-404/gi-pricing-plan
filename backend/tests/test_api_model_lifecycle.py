"""The lifecycle over HTTP: the routes, the ETag, and `WF-698` E6 → E10 (`02` §5.1).

The service tests own the transitions. This file owns the three things only the edge can be
wrong about:

* **the published contract** — `02` §5.1 declared `POST /models/{id}/submit` in Phase 0 and
  nothing served it. The endpoint audit compares the spec's table against the *published*
  contract, so an endpoint missing from both is invisible to it, which is how `01`'s
  reference lifecycle survived a workstream closure;
* **`If-Match`** — `00` §5.4's optimistic concurrency, deferred by WK-658 and then by WK-660 and
  reassigned here. `CONFLICT_STALE_WRITE` was absent from the error registry until now;
* **the seam** — the `decide` route carrying its decision into the model. The service
  function exists either way; whether the *route* calls it is a different claim, and the
  one `WF-698` E10 actually makes.

The model is fitted through the real path — ingestion, validation, a split, a GLM — because
a lifecycle test on a model that never had numbers is a test of the transition table, which
is already covered elsewhere.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

import pytest
from backend.tests.test_api_datasets import _headers
from backend.tests.test_contracts import OPENAPI, _load
from backend.tests.test_diagnostics import _fit
from backend.tests.test_model_lifecycle import _grant_role
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.session import Database
from app.platform.blobs import BlobStore
from model_schema import ActorKind, Principal, new_uuid7


def _fitted(workspace_id: UUID) -> tuple[Principal, UUID, str, Principal]:
    """A fitted model, its family slug, its author and an approver — on this test's own loop.

    Every other HTTP test in the suite is synchronous, and `TestClient` is a blocking
    client, so the async fixtures cannot be requested here. Driving the real fit path from a
    loop created for the purpose is the honest alternative: the alternative that needs no
    loop is a model row inserted by hand, and then the test proves the routes work on a
    shape the fit path never produces.
    """
    from backend.tests.conftest_db import test_blob_bucket, test_database_url

    loop = asyncio.new_event_loop()
    try:
        database = Database(Settings(database_url=test_database_url()))
        store = BlobStore(Settings(blob_bucket=test_blob_bucket()))
        try:
            loop.run_until_complete(store.ensure_bucket())
        except Exception as exc:  # pragma: no cover - infrastructure, not behaviour
            pytest.skip(f"MinIO not reachable: {type(exc).__name__}")
        try:
            actor, model_id = loop.run_until_complete(_fit(database, store, workspace_id))
            approver = Principal(
                kind=ActorKind.USER, id=new_uuid7(), display="approver@insurer.example"
            )
            loop.run_until_complete(
                _grant_role(database, workspace_id, approver.id, "approver")
            )
            slug = loop.run_until_complete(_slug_of(database, model_id))
        finally:
            loop.run_until_complete(database.dispose())
    finally:
        loop.close()
    return actor, model_id, slug, approver


async def _slug_of(database: Database, model_id: UUID) -> str:
    """The family slug behind an id.

    Read from the database rather than over the API because there was **no** `GET /models`
    list route — `02` §5.1 declared none, and inventing one for a test's convenience would
    have added an endpoint to the surface with no requirement behind it.

    **`GET /models` exists from 2026-08-22** (WK-661, the audit-remediation slice): the gap was
    a defect in §5.1 rather than a decision, and this docstring is the record of where it
    was noticed. The direct read stays, because the setup for a lifecycle test should not
    depend on a second route being correct — `test_api_models` owns the list route.
    """
    from sqlalchemy import select

    from app.db.models import ModelRow

    async with database.session() as session:
        return (
            await session.execute(
                select(ModelRow.model_family_slug).where(ModelRow.id == model_id)
            )
        ).scalar_one()


# -- The published contract ---------------------------------------------------------------


@pytest.mark.req("FR-202")
def test_the_lifecycle_routes_are_published() -> None:
    """Declared in `02` §5.1 since Phase 0, served by nothing until this slice."""
    paths = _load(OPENAPI)["paths"]
    assert "/api/v1/models/{model_id}/submit" in paths
    assert "post" in paths["/api/v1/models/{model_id}/submit"]
    assert "/api/v1/models/{model_id}/archive" in paths
    assert "post" in paths["/api/v1/models/{model_id}/archive"]


@pytest.mark.req("FR-450")
def test_the_lifecycle_routes_declare_if_match_and_the_stale_write_conflict() -> None:
    """`00` §5.4 is part of the contract a client generates from, not a runtime detail. A
    required header absent from the published spec is a 409 nobody's client expects."""
    submit = _load(OPENAPI)["paths"]["/api/v1/models/{model_id}/submit"]["post"]
    headers = [p["name"] for p in submit.get("parameters", []) if p.get("in") == "header"]
    assert "If-Match" in headers
    assert "409" in submit["responses"]


# -- `If-Match` ---------------------------------------------------------------------------


@pytest.mark.req("FR-450")
def test_a_submission_without_if_match_is_refused(
    api_client: TestClient, workspace_id
) -> None:
    """Required, not optional. `00` §5.4 says mutating requests on versioned entities
    *require* `If-Match`; a header the server accepts the absence of is a convention rather
    than a precondition, and a client that never learned to send it never finds out."""
    actor, model_id, _slug, _ = _fitted(workspace_id)
    refused = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers=_headers(actor.id, workspace_id),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "CONFLICT_STALE_WRITE"


@pytest.mark.req("FR-450")
def test_a_stale_if_match_is_refused_and_the_current_one_is_accepted(
    api_client: TestClient, workspace_id
) -> None:
    """The ETag is over the status, so the value a caller read before someone else acted is
    the value that must fail. What it guards is the caller's *view* — models are immutable
    (`02` R2), so this is not a lost update to a field; it is the difference between "your
    transition is invalid" and "what you read is stale", and only the second is actionable."""
    actor, model_id, slug, _ = _fitted(workspace_id)
    headers = _headers(actor.id, workspace_id)

    stale = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers={**headers, "If-Match": 'W/"model:nothing-like-it"'},
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "CONFLICT_STALE_WRITE"

    etag = api_client.get(f"/api/v1/models/{slug}", headers=headers).headers["etag"]
    accepted = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers={**headers, "If-Match": etag},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "review"



@pytest.mark.req("FR-450")
def test_the_model_etag_changes_when_the_status_does(
    api_client: TestClient, workspace_id
) -> None:
    """An ETag that did not move on a transition would validate a stale view for ever."""
    actor, model_id, slug, _ = _fitted(workspace_id)
    headers = _headers(actor.id, workspace_id)

    before = api_client.get(f"/api/v1/models/{slug}", headers=headers).headers["etag"]
    api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers={**headers, "If-Match": before},
    )
    after = api_client.get(f"/api/v1/models/{slug}", headers=headers).headers["etag"]
    assert before != after


# -- The seam: E6 → E10 over HTTP ---------------------------------------------------------


@pytest.mark.req("FR-202")
def test_the_journeys_approval_arm_runs_end_to_end(
    api_client: TestClient, workspace_id
) -> None:
    """`WF-698` E6 → E10, over the routes an actuary and an approver actually use.

    Before this slice the arm stopped at E6: the route did not exist, and even with the
    service function in place an approved *request* left the model in `review` unless the
    route carried the decision across. That is the claim this test makes and the service
    tests cannot.
    """
    actor, model_id, slug, approver = _fitted(workspace_id)
    author = _headers(actor.id, workspace_id)
    reviewer = _headers(approver.id, workspace_id)

    etag = api_client.get(f"/api/v1/models/{slug}", headers=author).headers["etag"]
    submitted = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "first AD frequency model, urban relativity 1.98"},
        headers={**author, "If-Match": etag},
    )
    assert submitted.status_code == 200, submitted.text
    request_id = submitted.json()["approval_request_id"]
    assert request_id is not None

    # E8: the approver finds it in the queue.
    queue = api_client.get(
        "/api/v1/approval-requests", headers=reviewer, params={"status": "review"}
    )
    assert queue.status_code == 200, queue.text
    assert any(item["id"] == request_id for item in queue.json()["items"])

    # E9, and its negative: the submitter cannot approve their own work.
    mine = api_client.post(
        f"/api/v1/approval-requests/{request_id}/decide",
        json={"decision": "approve", "comment": "mine, and fine"},
        headers=author,
    )
    assert mine.status_code in (403, 404), mine.text

    decided = api_client.post(
        f"/api/v1/approval-requests/{request_id}/decide",
        json={"decision": "approve", "comment": "lift and A/E both hold on the holdout"},
        headers=reviewer,
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "approved"

    # E10: and the artifact moved, which is the whole point of the arm.
    after = api_client.get(f"/api/v1/models/{slug}", headers=author)
    assert after.status_code == 200, after.text
    assert after.json()["status"] == "approved"


@pytest.mark.req("FR-355")
def test_requesting_changes_returns_the_model_to_fitted_over_the_api(
    api_client: TestClient, workspace_id
) -> None:
    """The amendment to `06` FR-355, at the edge: a model returned from review is
    `fitted` and resubmittable, not `draft` and apparently unfitted."""
    actor, model_id, slug, approver = _fitted(workspace_id)
    author = _headers(actor.id, workspace_id)
    reviewer = _headers(approver.id, workspace_id)

    etag = api_client.get(f"/api/v1/models/{slug}", headers=author).headers["etag"]
    submitted = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers={**author, "If-Match": etag},
    )
    request_id = submitted.json()["approval_request_id"]

    api_client.post(
        f"/api/v1/approval-requests/{request_id}/decide",
        json={"decision": "request_changes", "comment": "reband driver age first"},
        headers=reviewer,
    )
    after = api_client.get(f"/api/v1/models/{slug}", headers=author).json()
    assert after["status"] == "fitted"
    assert after["fit_result"] is not None


@pytest.mark.req("FR-202")
def test_submitting_requires_the_submit_permission(
    api_client: TestClient, workspace_id
) -> None:
    """`model:submit` is held by `pricing_actuary` and not by `analyst`. An analyst may fit
    and explore; putting a model in front of an approver starts a governed process."""
    _actor, model_id, _slug, _ = _fitted(workspace_id)
    outsider = Principal(
        kind=ActorKind.USER, id=new_uuid7(), display="analyst@insurer.example"
    )
    loop = asyncio.new_event_loop()
    try:
        from backend.tests.conftest_db import test_database_url

        database = Database(Settings(database_url=test_database_url()))
        try:
            loop.run_until_complete(
                _grant_role(database, workspace_id, outsider.id, "analyst")
            )
        finally:
            loop.run_until_complete(database.dispose())
    finally:
        loop.close()

    refused = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "ready"},
        headers={**_headers(outsider.id, workspace_id), "If-Match": 'W/"anything"'},
    )
    assert refused.status_code == 403, refused.text


# -- Archive is a model write, not a submission (FD-2079, SL-2080) -------------------------


def _caller_with(workspace_id: UUID, permissions: set[str]) -> dict[str, str]:
    """Headers for a caller whose only role is a custom one carrying exactly `permissions`.

    A built-in role cannot separate `model:fit` from `model:submit` the second way round
    (`pricing_actuary` holds both, `analyst` only fit), so the refused-without-fit case needs
    a custom role. The `auditor` grant supplies the workspace and the membership.
    """
    from backend.tests.conftest_db import seed_as_owner, test_database_url

    from app.db.models import RoleAssignmentRow, RoleRow
    from model_schema import ScopeType

    who = Principal(kind=ActorKind.USER, id=new_uuid7(), display="custom@insurer.example")

    async def seed(session) -> None:
        role = RoleRow(
            workspace_id=workspace_id,
            slug=f"custom_{who.id.hex}",
            permissions=sorted(permissions),
            builtin=False,
        )
        session.add(role)
        await session.flush()
        session.add(
            RoleAssignmentRow(
                workspace_id=workspace_id,
                principal_kind="user",
                principal_id=who.id,
                role_id=role.id,
                scope_type=ScopeType.WORKSPACE.value,
                seeded=True,
            )
        )

    loop = asyncio.new_event_loop()
    try:
        database = Database(Settings(database_url=test_database_url()))
        try:
            loop.run_until_complete(_grant_role(database, workspace_id, who.id, "auditor"))
            loop.run_until_complete(seed_as_owner(seed))
        finally:
            loop.run_until_complete(database.dispose())
    finally:
        loop.close()
    return _headers(who.id, workspace_id)


def _archive(
    api_client: TestClient,
    model_id: UUID,
    slug: str,
    headers: dict[str, str],
    reader: dict[str, str],
    version: int = 1,
):
    """Archive the model's `version`; the `If-Match` is that version's, not the latest's."""
    etag = api_client.get(
        f"/api/v1/models/{slug}", params={"version": version}, headers=reader
    ).headers["etag"]
    return api_client.post(
        f"/api/v1/models/{model_id}/archive", headers={**headers, "If-Match": etag}
    )


def _approve_over_the_api(
    api_client: TestClient, model_id: UUID, slug: str, actor_headers, approver_headers
) -> None:
    etag = api_client.get(f"/api/v1/models/{slug}", headers=actor_headers).headers["etag"]
    submitted = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "archive-permission test"},
        headers={**actor_headers, "If-Match": etag},
    )
    assert submitted.status_code == 200, submitted.text
    decided = api_client.post(
        f"/api/v1/approval-requests/{submitted.json()['approval_request_id']}/decide",
        json={"decision": "approve", "comment": "ok"},
        headers=approver_headers,
    )
    assert decided.status_code == 200, decided.text


def _supersede(workspace_id: UUID, actor: Principal, approver: Principal, model_id: UUID) -> None:
    """Approve `model_id`, then approve its next version, so `_supersede_earlier_versions`
    moves it to `superseded` — the state the way the service makes it, not an `UPDATE`."""
    from backend.tests.conftest_db import test_database_url
    from backend.tests.test_model_lifecycle import _approve, _next_version_of

    async def run() -> None:
        database = Database(Settings(database_url=test_database_url()))
        try:
            await _approve(database, workspace_id, actor, approver, model_id)
            second = await _next_version_of(database, workspace_id, model_id)
            await _approve(database, workspace_id, actor, approver, second)
        finally:
            await database.dispose()

    asyncio.run(run())


@pytest.mark.req("FR-202")
def test_archiving_requires_model_fit_and_not_model_submit(
    api_client: TestClient, workspace_id
) -> None:
    """`06` §4.1 DP-A: `model:fit` is the Model write right; `model:submit` is for putting a
    model in front of an approver, which archiving is not (FD-2079). A caller with fit and
    without submit archives; one with submit and without fit is refused."""
    actor, model_id, slug, _ = _fitted(workspace_id)
    reader = _headers(actor.id, workspace_id)
    submit_only = _caller_with(workspace_id, {"model:read", "model:submit"})
    refused = _archive(api_client, model_id, slug, submit_only, reader)
    assert refused.status_code == 403, refused.text
    assert refused.json()["code"] == "PERMISSION_DENIED"

    fit_only = _caller_with(workspace_id, {"model:read", "model:fit"})
    archived = _archive(api_client, model_id, slug, fit_only, reader)
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"


@pytest.mark.req("FR-202")
@pytest.mark.parametrize(
    "permissions",
    [{"model:read", "model:fit"}, {"model:read", "model:fit", "model:submit"}],
)
def test_an_approved_model_is_refused_archive_by_state_not_permission(
    api_client: TestClient, workspace_id, permissions: set[str]
) -> None:
    """Moving archive to `model:fit` widens who may call it to `analyst`; the state guard is
    what keeps an `approved` model (a Rating Version's referent) out of reach, for the fit
    holder and the holder of both alike: 409 `VALIDATION_FAILED`, not 403."""
    actor, model_id, slug, approver = _fitted(workspace_id)
    reader = _headers(actor.id, workspace_id)
    _approve_over_the_api(
        api_client, model_id, slug, reader, _headers(approver.id, workspace_id)
    )
    caller = _caller_with(workspace_id, permissions)
    refused = _archive(api_client, model_id, slug, caller, reader)
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "VALIDATION_FAILED"
    after = api_client.get(f"/api/v1/models/{slug}", headers=reader)
    assert after.json()["status"] == "approved"


@pytest.mark.req("FR-202")
def test_a_model_in_review_is_refused_archive_by_state(
    api_client: TestClient, workspace_id
) -> None:
    """`review → archived` is not an edge: the request is withdrawn first, so the approver's
    queue does not lose an item undecided. A fit holder is refused by state (409
    `VALIDATION_FAILED`), not by permission, and the model stays in `review`."""
    actor, model_id, slug, _ = _fitted(workspace_id)
    reader = _headers(actor.id, workspace_id)
    etag = api_client.get(f"/api/v1/models/{slug}", headers=reader).headers["etag"]
    submitted = api_client.post(
        f"/api/v1/models/{model_id}/submit",
        json={"change_summary": "archive-permission test"},
        headers={**reader, "If-Match": etag},
    )
    assert submitted.status_code == 200, submitted.text
    assert api_client.get(f"/api/v1/models/{slug}", headers=reader).json()["status"] == "review"
    caller = _caller_with(workspace_id, {"model:read", "model:fit"})
    refused = _archive(api_client, model_id, slug, caller, reader)
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "VALIDATION_FAILED"
    after = api_client.get(f"/api/v1/models/{slug}", headers=reader)
    assert after.json()["status"] == "review"


@pytest.mark.req("FR-202")
def test_a_superseded_model_is_archived_by_a_fit_holder(
    api_client: TestClient, workspace_id
) -> None:
    """`superseded → archived` is an edge, and a model-write holder takes it."""
    actor, model_id, slug, approver = _fitted(workspace_id)
    reader = _headers(actor.id, workspace_id)
    _supersede(workspace_id, actor, approver, model_id)
    first = api_client.get(f"/api/v1/models/{slug}", params={"version": 1}, headers=reader)
    assert first.json()["status"] == "superseded"
    caller = _caller_with(workspace_id, {"model:read", "model:fit"})
    archived = _archive(api_client, model_id, slug, caller, reader)
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
