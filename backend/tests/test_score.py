"""`POST /api/v1/score` — the real-time scoring endpoint (WK-671 Slice 2 Task 2B).

**Two groups, and the split is deliberate.** The refusal and RBAC cases exercise the real
stack end to end, because everything they test happens *before* a bundle is resolved. The
boundary cases below replace `_compiled_for` instead: what they test is what the route does
with what `score_one` hands back, and compiling a real bundle to reach that point would put
the engine, the blob store and the compile job inside the blast radius of a test about
error mapping. A failure there should name the boundary, not the fixture.

Version resolution itself — ref to row to blob key to bytes — is RL-915's, and is
covered by the happy-path and degraded-read tests, which do use a real compiled version.

The caller is a **Service Account**, not a user. `Permission.SCORE_EXECUTE` is granted by
no builtin role, deliberately (FR-347, asserted in `test_rbac.py`), so a `grant("analyst")`
principal reaches 403 at the permission dependency and never gets far enough to be refused
for the reason these tests are about.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from backend.tests.conftest_db import seed_as_owner
from backend.tests.outbound_validation_spy import install_outbound_validation_spy
from backend.tests.test_bundle_slot import _compiled
from backend.tests.test_rating_version_compile import (
    _empty_pins,
    _insert_version,
    _minimal_algorithm,
    _run_compile_job,
)
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.api import score as score_module
from app.api.deps import DEV_PRINCIPAL_HEADER, Caller
from app.config import Settings
from app.db.models import JobRow, ScoringTraceRow
from app.main import create_app
from app.platform import bundle_hydration, traces
from app.platform import jobs as job_service
from app.platform import settings as settings_service
from app.platform.deployment_switch import LiveRefs
from app.worker.rating_handlers import register_rating_handlers
from app.worker.tasks import execute_job
from app.worker.trace_handlers import register_trace_handlers
from model_schema import (
    ArtifactRef,
    JobKind,
    JobStatus,
    LadderRung,
    QuoteContext,
    ScoringResult,
)
from pricing_core.safe_error import CodedError

SCORE_URL = "/api/v1/score"
#: The slug/version `_insert_version` creates. Read from that helper rather than chosen:
#: a ref naming a version the fixture does not create would 404, and a 404 in the happy
#: path reads like a broken resolver rather than a wrong constant.
SCORED_REF = "rating_version:minimal-rv@1"
# The float path's fee is `premium_in + 0.5`, so every form of it (the float, its int, its
# floor or ceiling, a half-even or half-up rounding, a formatted string) holds the input or
# the input plus one. The input ends in 5, so both hold its first 13 digits, and the guard
# looks for those. No hyphenated uuid holds a run of 13 digits. The 500 body's `trace_id` is
# `token_hex(16)`, 32 hex characters with no hyphen: it holds a given 13-digit run with a
# chance of about 20 x 16^-13 = 4.4e-15 a run.
INPUT_SENTINEL = 98_765_432_101_235
INPUT_GUARD = str(INPUT_SENTINEL)[:13]


@pytest.fixture
def client(api_settings: Settings) -> Any:
    """`raise_server_exceptions=False` so a 500 is observable as a response.

    Task 2B step 5c asserts that a deliberately undesigned `NotImplementedError` reaches
    the caller as a 500 rather than being dressed as a typed per-quote error, and that is
    only assertable if the client does not re-raise.
    """
    with TestClient(create_app(api_settings), raise_server_exceptions=False) as c:
        # PL-1766 D5.8: `/score` reads the process's own `live` reference, not the table, so a
        # Deployment planted straight into the table (`plant_deployment`) is pushed into the
        # running app's reference the way a COMMIT would.
        _LIVE_APPS.append(c.app)
        try:
            yield c
        finally:
            _LIVE_APPS.remove(c.app)


@pytest_asyncio.fixture
async def admin_headers(workspace_id: Any, principal: Any, grant: Any) -> dict[str, str]:
    """A user who may set the scoring fixtures up — and still may not score.

    Two roles, because the setup spans two modules: `admin` creates the Service Account,
    and `analyst` holds `rating:write` to create and compile the Rating Version. **Neither
    grants `score:execute`**, which no builtin role grants at all (FR-347) — that is
    precisely why the caller under test has to be a Service Account, and why this principal
    can build the fixture but never use it.
    """
    await grant("admin")
    await grant("analyst")
    return {
        DEV_PRINCIPAL_HEADER: str(principal.id),
        "Workspace-Id": str(workspace_id),
    }


@pytest.fixture
def scoring_headers(
    client: TestClient, admin_headers: dict[str, str], workspace_id: Any
) -> dict[str, str]:
    """A `uat` Service Account holding `score:execute`, presented as an API key.

    `uat` rather than `prod` on purpose: FR-251's two restrictions — approved-only and
    a rewritten `what_if` purpose — sit inside its own `prod` clause, and RL-880 clause 3
    rules that WK-671 imposes neither. Scoring a `draft` version by explicit reference is the
    "what-if and testing" the requirement permits.
    """
    created = client.post(
        "/api/v1/service-accounts",
        json={
            "slug": "quote-engine-uat",
            "environments": ["uat"],
            "permissions": ["score:execute"],
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    return {
        "X-API-Key": created.json()["key"],
        "Workspace-Id": str(workspace_id),
    }


def _quote(options: dict[str, Any] | None = None, *, omit_options: bool = False) -> dict[str, Any]:
    """A `QuoteContext` body. `options` is optional and nullable, and stays that way.

    RL-880 clause 1: a required `rating_version_ref` would put the code above its own
    specification — `03` §4.4's own example carries `"rating_version_ref": null`.
    """
    body: dict[str, Any] = {
        "purpose": "new_business",
        "quoted_at": "2026-08-30T09:00:00Z",
        "effective_date": "2026-09-01",
        "inputs": {"premium_in": 1000},
    }
    if not omit_options:
        body["options"] = options
    return body


@pytest.mark.req("FR-250")
def test_a_quote_naming_no_rating_version_is_refused(
    client: TestClient, scoring_headers: dict[str, str]
) -> None:
    """FR-250's **refusal limb only** — not the requirement.

    FR-250 has three limbs and this marker evidences one of them. The default path
    resolves *"the Rating Version currently live in the target environment"*, and `live` is
    a property of a Deployment (FR-238), which is WK-674's. Rather than guess a version,
    the platform refuses, and RL-880 makes that branch permanent rather than a stub:
    after WK-674 it is what an environment holding no Deployment answers.

    The delivered limb is evidenced by the happy-path test; the *"p99 < 50 ms server-side"*
    limb the requirement also carries is established by neither, and is Task 2D's.
    """
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "NO_LIVE_RATING_VERSION"


@pytest.mark.req("FR-250")
def test_a_quote_with_no_options_at_all_is_refused(
    client: TestClient, scoring_headers: dict[str, str]
) -> None:
    """Same refusal through the other door: `options` absent, not merely null.

    `options` is itself optional, so a caller can omit it entirely. A route that reached
    for `ctx.options.rating_version_ref` without checking would raise `AttributeError` here
    and answer 500 — the same refusal must come out of both shapes.
    """
    response = client.post(SCORE_URL, json=_quote(omit_options=True), headers=scoring_headers)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "NO_LIVE_RATING_VERSION"


@pytest.mark.req("FR-250")
def test_the_refusal_is_the_routes_own_not_score_ones(
    client: TestClient, scoring_headers: dict[str, str]
) -> None:
    """The discriminator: **which** code comes back, not merely that it is a refusal.

    `score_one` also refuses a `None` ref — with `INPUT_CONTRACT_VIOLATION`, its own
    input-contract error. A route that simply forwarded to `score_one` and mapped whatever
    it raised would satisfy a status-only assertion while answering with the wrong code,
    and the caller's operator would be told their input was malformed when in fact the
    platform has no live version to score against. RL-880 puts the refusal in the route,
    before `score_one` is reached.
    """
    body = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    ).json()

    assert body["code"] == "NO_LIVE_RATING_VERSION"
    assert body["code"] != "INPUT_CONTRACT_VIOLATION"


# --------------------------------------------------------------------------------------
# NFR-499 — scoped credentials. RL-884's two refusal cases land before the route and
# need no bundle; its first case (a permitted account scoring successfully) needs a real
# compiled version and so sits with the real-path tests at the end of this file.
# --------------------------------------------------------------------------------------


@pytest.fixture
def unpermissioned_headers(
    client: TestClient, admin_headers: dict[str, str], workspace_id: Any
) -> dict[str, str]:
    """A Service Account holding `score:batch` and **not** `score:execute`.

    An empty permission list is refused at creation (a Service Account must hold at least
    one), and the sibling permission is the sharper case regardless: it proves the route
    checks for *this* permission rather than merely for a permissioned caller. `score:batch`
    is Slice 3's and must not open Slice 2's endpoint.
    """
    created = client.post(
        "/api/v1/service-accounts",
        json={
            "slug": "batch-only-uat",
            "environments": ["uat"],
            "permissions": ["score:batch"],
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    return {"X-API-Key": created.json()["key"], "Workspace-Id": str(workspace_id)}


@pytest.mark.req("NFR-499")
def test_an_account_without_score_execute_is_refused(
    client: TestClient, unpermissioned_headers: dict[str, str]
) -> None:
    """RL-884: Task 2B *checks* the permission and grants nothing.

    `SCORE_EXECUTE` is held by no builtin role (FR-347), so the only way to hold it is an
    explicit Service Account grant. An account without it must be refused at the permission
    dependency, before any scoring work.
    """
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=unpermissioned_headers
    )

    assert response.status_code == 403, response.text


@pytest.mark.req("NFR-499")
def test_a_key_relabelled_to_another_environment_is_refused_at_authentication(
    client: TestClient, admin_headers: dict[str, str], workspace_id: Any
) -> None:
    """FR-430: the environment in a key is a label, not an authorisation.

    A key is `gip_{environment}_{prefix}_{secret}` and only the *secret* is hashed, so the
    environment segment is caller-supplied text that can be rewritten while the credential
    still verifies. This relabels a `uat` key to `prod`, keeping prefix and secret intact —
    the account is found and the secret matches, and the request must still be refused
    because `prod` is not among the environments the account was granted.

    **"Refused at authentication, before the route" means before the route *handler*, not
    before *routing*.** Authentication runs as a dependency of a matched route, so until
    `/api/v1/score` is registered this request 404s and `authenticate_api_key` is never
    reached — the check cannot fire on a path that does not exist. Worth stating because the
    distinction is invisible until you run it: the refusal genuinely does precede the
    permission check and the handler, but it does not precede routing.

    The inversion below is what stops this passing for the wrong reason — the same key,
    unmodified, must *not* be refused at authentication.
    """
    created = client.post(
        "/api/v1/service-accounts",
        json={
            "slug": "quote-engine-uat-scoped",
            "environments": ["uat"],
            "permissions": ["score:execute"],
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    key = created.json()["key"]
    namespace, environment, prefix, secret = key.split("_", 3)
    assert environment == "uat", key

    relabelled = "_".join([namespace, "prod", prefix, secret])
    refused = client.post(
        SCORE_URL,
        json=_quote({"rating_version_ref": None}),
        headers={"X-API-Key": relabelled, "Workspace-Id": str(workspace_id)},
    )

    assert refused.status_code == 401, refused.text
    assert refused.json()["code"] == "ENVIRONMENT_SCOPE_DENIED"

    # Inversion: the untampered key is *not* refused at authentication. It fails later and
    # for another reason — 404 until the route exists, and the 409 refusal after — but it
    # must never be 401, or the assertion above would be passing on the credential rather
    # than on the environment label.
    intact = client.post(
        SCORE_URL,
        json=_quote({"rating_version_ref": None}),
        headers={"X-API-Key": key, "Workspace-Id": str(workspace_id)},
    )
    assert intact.status_code != 401, intact.text


# --------------------------------------------------------------------------------------
# The error boundary and the response shape. These isolate the route from version
# resolution on purpose: what is under test is what the route does with what `score_one`
# hands back, so `_compiled_for` is replaced with a bundle rather than one being compiled.
# --------------------------------------------------------------------------------------


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Resolution replaced by a held bundle, so only the boundary is under test."""

    async def _compiled_for(*_args: Any, **_kwargs: Any) -> Any:
        return _compiled("hash-scored")

    monkeypatch.setattr(score_module, "_compiled_for", _compiled_for)


def _scored(**overrides: Any) -> ScoringResult:
    body: dict[str, Any] = {
        "outcome": "quoted",
        "rating_version_ref": ArtifactRef.model_validate(SCORED_REF),
        "bundle_hash": "sha256:" + "a" * 64,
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


@pytest.mark.req("NFR-502")
def test_the_result_is_returned_without_outbound_validation(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RL-883's acceptance test: the route emits an unvalidated result verbatim.

    A `ScoringResult` built with `model_construct` holds values that violate its own
    declared types — no validation ran to stop them. The route must emit those bytes
    verbatim with a 200, which is what NFR-502 requires: validate inbound, never outbound.

    **This test is not the discriminator for every validating form** (FD-1372). A route
    whose handler returns a dict or other non-instance value under a
    Pydantic return annotation or `response_model=` answers 500 here, because FastAPI
    validates that value on the way out. A route that returns this `ScoringResult`
    *instance* under either answers 200 and passes this test, because pydantic does not
    revalidate an instance of the declared class (`revalidate_instances='never'`), although
    FastAPI's response validation still runs. The test that catches every form is
    `test_no_outbound_validation_runs_on_score`, which counts calls to the response
    validation entry point directly (PL-1364 Acceptance 8b).
    """
    malformed = ScoringResult.model_construct(
        outcome="quoted",
        rating_version_ref=ArtifactRef.model_validate(SCORED_REF),
        bundle_hash=12345,  # declared `str`
        premium_ladder="not-a-list",  # declared `list[LadderRung]`
        outputs={"payable_premium_minor": 12_000},
        decline_reasons=[],
        trace=None,
        timing_ms={"total": "not-a-float"},  # declared `dict[str, float]`
    )

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return malformed

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bundle_hash"] == 12345
    assert body["premium_ladder"] == "not-a-list"
    assert body["timing_ms"] == {"total": "not-a-float"}


@pytest.mark.req("FR-255")
@pytest.mark.parametrize(
    "code",
    [
        "INPUT_CONTRACT_VIOLATION",
        "RATE_TABLE_MISS",
        "REFERENCE_LOOKUP_MISS",
        "MODEL_CALL_FAILED",
    ],
)
def test_each_per_quote_code_maps_to_its_own_problem(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    """FR-255: each per-quote failure comes back as its own typed problem.

    `pricing-core` cannot import `PlatformError` (ADR-703), so it raises a code-named bare
    `ValueError` and the mapping is the boundary's. The message half is prose that will
    change, so the route parses the code off the front — this test asserts the code that
    comes back, never the message.
    """

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        raise CodedError(f"{code}: something specific and prose-like happened")

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 422, response.text
    assert response.json()["code"] == code


@pytest.mark.req("FR-256")
def test_a_decline_is_a_two_hundred_with_a_populated_ladder(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-256: a decline is an answer, not a failure.

    **This is the test that stops the mapping above being written too widely.** A boundary
    that caught every `ValueError` and problem-ified it would pass all four cases above and
    fail here — a declined quote is a priced, reasoned refusal with a populated ladder, and
    turning it into an HTTP error would tell a broker their request was malformed when the
    platform simply will not quote them.
    """
    declined = _scored(outcome="declined", decline_reasons=["driver_age below minimum"])

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return declined

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "declined"
    assert body["decline_reasons"] == ["driver_age below minimum"]
    assert len(body["premium_ladder"]) == 2


@pytest.mark.req("FR-255")
def test_an_undesigned_failure_stays_a_five_hundred(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one thing the mapping must **not** do.

    A firing `on_violation="error"` constraint raises a plain `NotImplementedError` —
    deliberately undesigned in Task 1.4, and not a platform error code. Dressing it as a
    typed per-quote problem would hide an unfinished design behind a 422 that looks
    considered, so it must surface as a 500 and stay visible to whoever finishes it.

    A bare `ValueError` whose prefix is not a registered code takes the same path, which is
    why the route returns `None` from its mapper rather than guessing the nearest code.
    """

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        raise NotImplementedError("on_violation='error' is undesigned")

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 500, response.text


@pytest.mark.req("FR-255")
def test_an_unregistered_code_is_not_invented_into_a_problem(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Negative for the parser: a code-shaped prefix that is not a registered per-quote
    code must not be mapped. Otherwise the boundary would mint error codes from whatever
    `pricing-core` happened to put before the first colon."""

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        raise CodedError("SOMETHING_ELSE: not one of the four")

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 500, response.text


# --------------------------------------------------------------------------------------
# The real path. These compile a Rating Version for real and resolve it by reference, so
# they exercise RL-915's linkage end to end: ref -> row -> `blob_sha256` -> bytes ->
# `Bundle` -> `CompiledBundle`. Nothing is patched.
# --------------------------------------------------------------------------------------


@pytest.fixture
def compiled_version(
    client: TestClient,
    admin_headers: dict[str, str],
    database: Any,
    blob_store: Any,
    principal: Any,
    workspace_id: Any,
) -> Any:
    """A genuinely compiled Rating Version, reachable as `SCORED_REF`.

    Mirrors `test_rating_version_compile.py`'s route rather than reimplementing it: the
    compile runs as a `rating.compile` Job driven synchronously, because there is no live
    worker in tests.
    """
    register_rating_handlers()
    created = client.post(
        "/api/v1/rating-algorithms", json=_minimal_algorithm(), headers=admin_headers
    )
    assert created.status_code in (200, 201), created.text
    row = asyncio.get_event_loop().run_until_complete(
        _insert_version(
            database,
            workspace_id,
            principal.id,
            algorithm_ref="rating_algorithm:minimal@1",
            pins=_empty_pins(),
        )
    )
    job = _run_compile_job(client, admin_headers, database, blob_store, row.id)
    assert job.status is JobStatus.SUCCEEDED, job.error
    return row


@pytest.mark.req("NFR-499")
def test_a_plain_value_error_wearing_a_per_quote_code_is_not_mapped(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mapping is by class (`CodedError`), never by the shape of the text: a library's
    `ValueError("INPUT_CONTRACT_VIOLATION: <value>")` is a 500 and its text is not echoed."""

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        raise ValueError("INPUT_CONTRACT_VIOLATION: SENTINEL-quote-input-f3")

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 500, response.text
    assert "SENTINEL-quote-input-f3" not in response.text


@pytest.mark.req("FR-239")
@pytest.mark.req("FR-243")
def test_a_stored_bundle_that_does_not_carry_what_it_pins_is_a_409_not_a_500(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1943 D3: `load_bundle` refuses a stored Bundle with `RATING_VERSION_UNPINNED` (a pinned
    payload is absent, FR-239). The route answers that load refusal by name, 409; it was a 500
    `INTERNAL_ERROR` because the code was not a load-guard code. The refusal is the real
    `CodedError` class `load_bundle` raises, so the mapping under test is the route's."""

    def _refuse(_bundle: Any) -> Any:
        raise CodedError(
            "RATING_VERSION_UNPINNED: step 's_risk' names model:motor-freq@1, which the bundle "
            "does not carry (FR-237)"
        )

    monkeypatch.setattr(bundle_hydration, "load_bundle", _refuse)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "RATING_VERSION_UNPINNED"


@pytest.mark.req("FR-250")
@pytest.mark.req("FR-251")
def test_a_quote_scores_over_http_against_an_explicit_ref(
    client: TestClient, scoring_headers: dict[str, str], compiled_version: Any
) -> None:
    """FR-250's **delivered limb** — the explicit-ref path, ladder and outputs.

    This is the half WK-671 delivers. The *"currently live in the target environment"* half is
    WK-674's and is refused with 409 in the meantime; the *"p99 < 50 ms server-side"* half the
    same requirement carries is established by neither of those tests and is Task 2D's. The
    marker on this test evidences the first only.

    FR-251's `prod` restrictions are not imposed: this scores a **draft** version by
    explicit reference, which is the "what-if and testing" the requirement permits (Ruling
    14 clause 3). Its marker evidences that unconditional limb only — the approved-only and
    `what_if`-purpose limbs are scoped to `prod`, which WK-671 has no environments to have, so
    `req-coverage.py` reporting FR-251 covered from here says nothing about them.
    """
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "quoted"
    assert body["rating_version_ref"] == SCORED_REF
    assert body["premium_ladder"], "a quoted result must carry a populated ladder"

    # The ladder reconciles to its terminal rung: the last rung is the payable premium and
    # its value is the output the algorithm declared. A ladder whose rungs did not add up to
    # what the caller is charged would be a presentation of the price rather than a
    # derivation of it (FR-248).
    terminal = body["premium_ladder"][-1]
    assert terminal["rung"] == "payable_premium", body["premium_ladder"]
    assert terminal["value_minor"] == body["outputs"]["payable_premium_minor"]


@pytest.mark.req("NFR-499")
def test_a_scoped_account_holding_the_permission_may_score(
    client: TestClient,
    scoring_headers: dict[str, str],
    unpermissioned_headers: dict[str, str],
    compiled_version: Any,
) -> None:
    """RL-884's first case, paired with its second in one test on purpose.

    Asserting only that the permitted account succeeds would pass against a route with no
    permission check at all. Asserting only that the unpermitted one is refused would pass
    against a route that refuses everyone — which is precisely the state the suite was in
    before RL-924, when all twelve of these tests were red for that reason. **The pair
    is what distinguishes an enforced permission from an absent one.**
    """
    body = _quote({"rating_version_ref": SCORED_REF})

    permitted = client.post(SCORE_URL, json=body, headers=scoring_headers)
    refused = client.post(SCORE_URL, json=body, headers=unpermissioned_headers)

    assert permitted.status_code == 200, permitted.text
    assert refused.status_code == 403, refused.text


@pytest.mark.req("NFR-497")
def test_an_already_served_ref_survives_metadata_storage_failing(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    workspace_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RL-882's acceptance item 2 — the degraded read, end to end over HTTP.

    NFR-497 requires degradation to *"the last-known-good cached bundle if metadata
    storage is unavailable"*. The slot's ref-to-hash memo is what makes that reachable at
    all: the request carries a ref, and ref to hash is itself a metadata read, so a slot
    keyed only by `content_hash` could never be consulted under this failure.

    The two halves must both hold, and the second is the one that matters: **a ref this
    worker has never resolved is refused.** Serving that would not be degradation, it would
    be invention.
    """
    body = _quote({"rating_version_ref": SCORED_REF})
    assert client.post(SCORE_URL, json=body, headers=scoring_headers).status_code == 200

    class _StorageDownError(ConnectionError):
        """Not a `PlatformError`: the store failed to answer, rather than answering 'no'."""

    async def _down(*_args: Any, **_kwargs: Any) -> Any:
        raise _StorageDownError("metadata storage is unavailable")

    monkeypatch.setattr(score_module.rating_versions_service, "resolve_rating_version_ref", _down)

    served = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert served.status_code == 200, (
        "a ref this worker already resolved must still score from the slot with metadata "
        f"storage down: {served.text}"
    )

    unseen_ref = ArtifactRef.model_validate("rating_version:minimal-rv@2")
    unseen = client.post(
        SCORE_URL,
        json=_quote({"rating_version_ref": str(unseen_ref)}),
        headers=scoring_headers,
    )

    # **Not asserted as "== 500".** A 500 is what the storage failure surfacing *looks*
    # like, but so is any other unhandled exception, and the two are indistinguishable in
    # a green table — a right status for a wrong reason would read as success. What the
    # requirement actually forbids is *serving* an unresolved ref, so that is what is
    # asserted: no 200.
    assert unseen.status_code != 200, (
        "a ref this worker has never resolved must not be served from the slot — that "
        f"would be invention, not degradation: {unseen.status_code} {unseen.text}"
    )
    # And the direct form of the same property, read off the slot rather than inferred
    # from a status: the worker never learned a hash for this ref, so there was nothing it
    # could have served even if the refusal above had been reached some other way.
    slot = client.app.state.bundle_slot  # type: ignore[attr-defined]
    assert slot.held_for(workspace_id, unseen_ref) is None
    assert slot.held_for(workspace_id, ArtifactRef.model_validate(SCORED_REF)) is not None, (
        "the served ref must still be memoed — otherwise the 200 above proves nothing "
        "about the memo and the degraded read was reached by some other path"
    )


@pytest.mark.req("NFR-489")
def test_a_repeat_request_does_not_re_read_the_blob_store(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RL-921
    (`docs/plans/2026-08-30-w11-reopen-hooks-and-bundle-resolution-rulings.md`): the content
    hash `row.bundle` already carries is checked against the slot **before** the blob is
    touched at all, so a worker that has already resolved this exact hash never re-reads
    the object store for it — the `_fetch_bundle`/blob primary-key lookup/`Bundle.
    model_validate_json` path RL-921 §1 measured at ~60% of the handler's own cost.

    **The wrapper delegates to the real `read` and counts the call.** The held bundle answers
    only when the row could not be read (NFR-497); once the row is in hand, a hit on its pair
    is what skips the object store, and that is what the count isolates.
    """
    body = _quote({"rating_version_ref": SCORED_REF})
    first = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert first.status_code == 200, first.text

    blob_store = client.app.state.blob_store  # type: ignore[attr-defined]
    original_read = type(blob_store).read
    calls = 0

    async def _counting_read(self: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return await original_read(self, *args, **kwargs)

    monkeypatch.setattr(type(blob_store), "read", _counting_read)

    second = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert second.status_code == 200, second.text
    assert second.json()["outcome"] == "quoted"
    assert calls == 0, (
        "the slot hit did not short-circuit the blob read (RL-921): blob_store.read "
        f"was called {calls} time(s) on a request the content-hash shortcut should have "
        "made unnecessary"
    )


# --------------------------------------------------------------------------------------
# WK-671 Task 4B — FR-259's sampling decision, wired into the route. RL-862
# (`docs/rulings/RL-00862-serve-untraced-produce-the-trace-off-the-request-path-by-deterministic-re-
# score.md`):
# the route scores untraced and, on a sampled outcome, writes a pending `scoring_traces` row and
# submits a `score.trace_produce` Job — never captures a trace inline.
# --------------------------------------------------------------------------------------


def _run(coro: Any) -> Any:
    return asyncio.get_event_loop().run_until_complete(coro)


async def _rows_for(database: Any, workspace_id: Any) -> list[ScoringTraceRow]:
    async with database.session() as session:
        result = await session.execute(
            select(ScoringTraceRow).where(ScoringTraceRow.workspace_id == workspace_id)
        )
        return list(result.scalars().all())


async def _trace_produce_jobs(database: Any, workspace_id: Any) -> list[JobRow]:
    async with database.session() as session:
        result = await session.execute(
            select(JobRow).where(
                JobRow.workspace_id == workspace_id,
                JobRow.kind == JobKind.SCORE_TRACE_PRODUCE,
            )
        )
        return list(result.scalars().all())


async def _set_trace_sample_rate(database: Any, workspace_id: Any, rate: float) -> None:
    async with database.unit_of_work() as session:
        await settings_service.set_workspace_setting(
            session, workspace_id, "rating.trace_sample_rate", rate
        )


@pytest.mark.req("FR-259")
def test_a_decline_is_persisted_as_a_pending_trace_and_a_job_is_submitted(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    """FR-259's 100 % decline floor, wired end to end — no rate override needed, since
    `decide_sampling` never consults the rate for a decline."""
    declined = _scored(outcome="declined", decline_reasons=["driver_age below minimum"])

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return declined

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert response.status_code == 200, response.text

    rows = _run(_rows_for(database, workspace_id))
    assert len(rows) == 1
    assert rows[0].status == "pending"
    assert rows[0].sample_reason == "decline"
    # `scoring_headers`' Service Account is scoped to `["uat"]` (RL-880's own fixture) —
    # a single-environment account, so this does not discriminate the fix from the defect
    # it replaced (both a stamped `caller.environment` and `min(caller.environments)` agree
    # here). `test_a_multi_environment_accounts_trace_is_stamped_with_the_served_environment`
    # below is the one that does.
    assert rows[0].environment == "uat"

    jobs = _run(_trace_produce_jobs(database, workspace_id))
    assert len(jobs) == 1
    assert jobs[0].parameters["scoring_trace_id"] == str(rows[0].id)


@pytest.mark.req("FR-259")
def test_a_multi_environment_accounts_trace_is_stamped_with_the_served_environment(
    client: TestClient,
    admin_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    """RL-916 part 3, test 1 — the discriminating case.

    A Service Account created `["uat", "dev"]` mints one key per Environment (FR-430, WK-674
    Slice 3). The `uat` key is the one used here — the environment the quote is actually
    served in. The old `_environment_for` stamped `min(caller.environments)` instead, which
    is `dev` (`"dev" < "uat"` lexicographically): a caller scoped to more than one
    environment discriminates the fix from the defect, where a single-environment account
    (the test above) cannot — `min()` of a one-element set always agrees with the element.
    """
    created = client.post(
        "/api/v1/service-accounts",
        json={
            "slug": "quote-engine-multi-env",
            "environments": ["uat", "dev"],
            "permissions": ["score:execute"],
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    headers = {
        "X-API-Key": next(k["key"] for k in created.json()["keys"] if k["environment"] == "uat"),
        "Workspace-Id": str(workspace_id),
    }

    declined = _scored(outcome="declined", decline_reasons=["driver_age below minimum"])

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return declined

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=headers
    )
    assert response.status_code == 200, response.text

    rows = _run(_rows_for(database, workspace_id))
    assert len(rows) == 1
    assert rows[0].environment == "uat"


@pytest.mark.req("FR-259")
def test_a_caller_with_no_environment_writes_no_trace_and_still_serves_the_quote(
    database: Any,
    workspace_id: Any,
    principal: Any,
    api_settings: Settings,
) -> None:
    """RL-916 part 3, test 2 — the impossible-state guard.

    `caller.environment is None` on the real-time sampling path is unreachable through the
    API today (`score:execute` is granted to no builtin role and no roles API exists to
    grant it to a custom one — RL-916 part 3), so this calls `_maybe_sample_trace`
    directly rather than through a request: there is no key or bearer token that produces
    this `Caller`. The guard must raise rather than stamp a row that would be
    indistinguishable from Correction 2's batch marker (Task 4A) — and `_maybe_sample_trace`
    already degrades any raise here to "logged, not raised" (its own `except Exception`,
    the same guarantee `test_a_trace_sampling_failure_does_not_turn_the_response_into_a_500`
    proves for a different failure), which is what "the quote is still served 200" reduces
    to for a route this call never reaches.
    """
    caller = Caller(
        principal=principal,
        workspace_id=workspace_id,
        environments=frozenset({"uat"}),
        environment=None,
        permissions=frozenset({"score:execute"}),
    )
    ctx = QuoteContext.model_validate(_quote({"rating_version_ref": SCORED_REF}))
    declined = _scored(outcome="declined", decline_reasons=["driver_age below minimum"])

    # No exception escapes: the internal `try` catches the guard's raise, exactly as it
    # catches any other trace-sampling failure.
    _run(
        score_module._maybe_sample_trace(
            database, api_settings, caller, ctx, declined
        )
    )

    assert _run(_rows_for(database, workspace_id)) == []
    assert _run(_trace_produce_jobs(database, workspace_id)) == []


@pytest.mark.req("FR-259")
def test_a_quoted_outcome_at_rate_zero_persists_no_trace(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    quoted = _scored(outcome="quoted")

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return quoted

    monkeypatch.setattr(score_module, "score_one", _score_one)
    _run(_set_trace_sample_rate(database, workspace_id, 0.0))

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert response.status_code == 200, response.text
    assert _run(_rows_for(database, workspace_id)) == []


@pytest.mark.req("FR-259")
def test_a_quoted_outcome_at_rate_one_is_sampled(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    quoted = _scored(outcome="quoted")

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return quoted

    monkeypatch.setattr(score_module, "score_one", _score_one)
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert response.status_code == 200, response.text

    rows = _run(_rows_for(database, workspace_id))
    assert len(rows) == 1
    assert rows[0].sample_reason == "rate"


@pytest.mark.req("FR-259")
def test_a_refused_quote_is_not_traced_even_at_rate_one(
    client: TestClient, scoring_headers: dict[str, str], compiled_version: Any,
    database: Any, workspace_id: Any,
) -> None:
    """FR-259's 2026-10-21 clarification: the real-time route refuses every quote it cannot price
    before the sampling decision, so a refusal leaves no pending trace and submits no job, even
    at the highest sample rate."""
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))
    body = _quote({"rating_version_ref": SCORED_REF})
    body["inputs"] = {"premium_in": "not-a-number"}

    response = client.post(SCORE_URL, json=body, headers=scoring_headers)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "INPUT_CONTRACT_VIOLATION"
    assert _run(_rows_for(database, workspace_id)) == []
    assert _run(_trace_produce_jobs(database, workspace_id)) == []


async def _set_environment_trace_sample_rate(
    database: Any, environment: str, rate: float
) -> None:
    async with database.unit_of_work() as session:
        await settings_service.set_environment_setting(
            session, environment, "rating.trace_sample_rate", rate, None
        )


@pytest.mark.req("FR-430")
@pytest.mark.parametrize(
    ("set_for", "expect_sampled"),
    [("uat", True), ("prod", False)],
)
def test_the_trace_sampling_rate_is_read_for_the_callers_environment(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
    set_for: str,
    expect_sampled: bool,
) -> None:
    """DP-S3-3 (a): monitoring configuration is per Environment. Workspace rate 0.0; the
    Environment setting 1.0 for `set_for`. A `uat` caller is sampled only when the value was
    set for `uat` — predicted red at the parent: the workspace rate was read, so never."""
    quoted = _scored(outcome="quoted")

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return quoted

    monkeypatch.setattr(score_module, "score_one", _score_one)
    _run(_set_trace_sample_rate(database, workspace_id, 0.0))
    _run(_set_environment_trace_sample_rate(database, set_for, 1.0))
    try:
        response = client.post(
            SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
        )
        assert response.status_code == 200, response.text

        rows = _run(_rows_for(database, workspace_id))
        assert len(rows) == (1 if expect_sampled else 0)
    finally:
        _run(_clear_environment_settings(database))


async def _clear_environment_settings(database: Any) -> None:
    """Environments are deployment-wide, so a row written here would outlive the test."""
    from sqlalchemy import delete

    from app.db.models import EnvironmentSettingRow

    async def _remove(session: Any) -> None:
        await session.execute(delete(EnvironmentSettingRow))

    await seed_as_owner(_remove)


@pytest.mark.req("FR-259")
def test_a_trace_sampling_failure_does_not_turn_the_response_into_a_500(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    """Negative for `_maybe_sample_trace`'s own guarantee: a sampled outcome whose
    `bundle_hash` cannot possibly be persisted (the same malformed value NFR-502's own
    acceptance test above uses) fails the trace write, not the response — the caller still
    gets the 200 for the quote the platform already correctly priced."""
    malformed = ScoringResult.model_construct(
        outcome="quoted",
        rating_version_ref=ArtifactRef.model_validate(SCORED_REF),
        bundle_hash=12345,  # declared `str`; `write_pending_trace` cannot insert this
        premium_ladder=[],
        outputs={},
        decline_reasons=[],
        trace=None,
        timing_ms={},
    )

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return malformed

    monkeypatch.setattr(score_module, "score_one", _score_one)
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))  # force sampling

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["bundle_hash"] == 12345
    # The write failed (wrong type) and was caught — nothing persisted, but the caller was
    # never told so.
    assert _run(_rows_for(database, workspace_id)) == []


@pytest.mark.req("FR-259")
def test_a_sampled_trace_is_completed_by_the_off_path_job(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    blob_store: Any,
    workspace_id: Any,
) -> None:
    """End to end: a real compiled bundle, a real `POST /score`, a real off-path
    `score.trace_produce` Job driven synchronously (no live worker in tests), reproducing
    the served quote exactly (RL-862 §8.2 condition (b))."""
    register_trace_handlers()
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))

    served_response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert served_response.status_code == 200, served_response.text
    served_body = served_response.json()

    rows = _run(_rows_for(database, workspace_id))
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "pending"

    jobs = _run(_trace_produce_jobs(database, workspace_id))
    assert len(jobs) == 1
    job_id = jobs[0].id

    async def _run_job() -> tuple[JobStatus, ScoringTraceRow]:
        job_status = await execute_job(database, job_id, blob_store)
        async with database.session() as session:
            completed = await session.get(ScoringTraceRow, row.id)
        assert completed is not None
        return job_status, completed

    job_status, completed = _run(_run_job())
    assert job_status is JobStatus.SUCCEEDED, "the off-path re-score Job did not succeed"
    assert completed.status == "complete"
    assert completed.blob_sha256 is not None

    async def _read_body() -> Any:
        async with database.session() as session:
            return await traces.read_trace(session, blob_store, completed)

    body = _run(_read_body())
    assert str(body.rating_version_ref) == served_body["rating_version_ref"]
    assert body.bundle_hash == served_body["bundle_hash"]


@pytest.mark.req("NFR-490")
def test_sampling_a_quote_never_changes_the_served_result(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    blob_store: Any,
    workspace_id: Any,
) -> None:
    """NFR-490's "never changes the result" limb on the production path (RL-862): the request is
    served untraced and a sampled outcome is re-scored off the request. The same quote posted at
    sample rate 0.0 and at 1.0 gets the same body (`timing_ms` is wall-clock and excluded); the
    sampled row's served summary is that body's priced fields; and the off-path re-score
    reproduces it (`complete`, not `mismatch`)."""
    register_trace_handlers()
    quote = _quote({"rating_version_ref": SCORED_REF})

    _run(_set_trace_sample_rate(database, workspace_id, 0.0))
    unsampled = client.post(SCORE_URL, json=quote, headers=scoring_headers)
    assert unsampled.status_code == 200, unsampled.text
    assert _run(_rows_for(database, workspace_id)) == []

    _run(_set_trace_sample_rate(database, workspace_id, 1.0))
    sampled = client.post(SCORE_URL, json=quote, headers=scoring_headers)
    assert sampled.status_code == 200, sampled.text

    def _priced(response: Any) -> dict[str, Any]:
        return {k: v for k, v in response.json().items() if k != "timing_ms"}

    assert _priced(sampled) == _priced(unsampled)
    assert sampled.json()["trace"] is None

    (row,) = _run(_rows_for(database, workspace_id))
    assert row.served_summary == {
        name: sampled.json()[name]
        for name in ("outcome", "decline_reasons", "premium_ladder", "outputs")
    }
    (job,) = _run(_trace_produce_jobs(database, workspace_id))

    async def _complete() -> ScoringTraceRow:
        assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
        async with database.session() as session:
            completed = await session.get(ScoringTraceRow, row.id)
        assert completed is not None
        return completed

    assert _run(_complete()).status == "complete"


@pytest.mark.req("FR-259")
def test_a_pinned_bundle_that_no_longer_resolves_is_refused_not_silently_rescored(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    blob_store: Any,
    workspace_id: Any,
    principal: Any,
) -> None:
    """RL-862 §8.2 condition (a): a pending row pinned to a `bundle_hash` that no
    longer matches what `rating_version_ref` resolves to is never scored against the live
    bundle in its place — the Job records a bodyless `mismatch` instead."""
    register_trace_handlers()

    async def _write_stale_and_submit() -> tuple[UUID, UUID]:
        async with database.unit_of_work() as session:
            pending = await traces.write_pending_trace(
                session,
                workspace_id=workspace_id,
                quote_id="quote-stale-pin",
                rating_version_ref=SCORED_REF,
                bundle_hash="sha256:" + "0" * 64,  # deliberately not what SCORED_REF compiles to
                sample_reason="rate",
                environment="uat",
                quote_context=_quote({"rating_version_ref": SCORED_REF}),
                served_summary={
                    "outcome": "quoted",
                    "decline_reasons": [],
                    "premium_ladder": [],
                    "outputs": {},
                },
            )
            job = await job_service.submit(
                session,
                JobKind.SCORE_TRACE_PRODUCE,
                {
                    "workspace_id": str(workspace_id),
                    "actor": principal.model_dump(mode="json"),
                    "scoring_trace_id": str(pending.id),
                },
                principal,
                workspace_id=workspace_id,
            )
        return pending.id, job.id

    trace_id, job_id = _run(_write_stale_and_submit())

    async def _run_job() -> tuple[JobStatus, ScoringTraceRow]:
        job_status = await execute_job(database, job_id, blob_store)
        async with database.session() as session:
            completed = await session.get(ScoringTraceRow, trace_id)
        assert completed is not None
        return job_status, completed

    job_status, completed = _run(_run_job())
    assert job_status is JobStatus.SUCCEEDED
    assert completed.status == "mismatch"
    assert completed.blob_sha256 is None


@pytest.mark.req("NFR-499")
def test_a_422_for_a_bad_input_names_the_field_and_carries_no_value(
    client: TestClient, scoring_headers: dict[str, str], compiled_version: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The single-quote path's problem detail is the coded message with the value dropped
    (NFR-499, RL-917): the field and the constraint are there, the sentinel is not, in the
    response or in any log."""
    sentinel = "SENTINEL-quote-input-6a1f93c4"
    body = _quote({"rating_version_ref": SCORED_REF})
    body["inputs"] = {"premium_in": sentinel}

    with caplog.at_level(logging.DEBUG):
        response = client.post(SCORE_URL, json=body, headers=scoring_headers)

    assert response.status_code == 422, response.text
    assert sentinel not in response.text
    assert response.json()["code"] == "INPUT_CONTRACT_VIOLATION"
    assert "premium_in" in response.json()["detail"]
    assert sentinel not in caplog.text


@pytest.mark.req("NFR-499")
def test_a_trace_sampling_failure_logs_no_quote_input(
    scoring_headers: dict[str, str], database: Any, workspace_id: Any, principal: Any,
    api_settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """The failing write carries the quote context; the log line keeps the frames and the type,
    never the exception's own text."""
    sentinel = "SENTINEL-quote-input-b4d70e25"
    caller = Caller(
        principal=principal, workspace_id=workspace_id, environments=frozenset({"uat"}),
        environment="uat", permissions=frozenset({"score:execute"}),
    )
    ctx = QuoteContext.model_validate(_quote({"rating_version_ref": SCORED_REF}))

    async def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError(f"cannot write {sentinel}")

    monkeypatch.setattr(score_module.traces_service, "write_pending_trace", _boom)
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))

    with caplog.at_level(logging.DEBUG):
        _run(score_module._maybe_sample_trace(
            database, api_settings, caller, ctx, _scored(outcome="quoted")
        ))

    assert "trace sampling failed" in caplog.text
    assert "ValueError" in caplog.text
    assert sentinel not in caplog.text



# --------------------------------------------------------------------------------------
# RL-1346 (DP-S3-1): a ladder that does not reconcile is refused on /score, logged and counted.
# --------------------------------------------------------------------------------------

_LADDER_SENTINEL = "SENTINEL-quote-input-8a1f66"


def _plant_a_ladder_one_unit_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real builder's ladder with its last rung one minor unit off (a test-only mutation)."""
    from pricing_core.rating import score as core_score

    real = core_score._build_ladder

    def off_by_one(inputs: Any, codes: Any) -> Any:
        ladder = real(inputs, codes)
        ladder[-1] = ladder[-1].model_copy(update={"value_minor": ladder[-1].value_minor + 1})
        return ladder

    monkeypatch.setattr(core_score, "_build_ladder", off_by_one)


def _ladder_refusals(environment: str) -> float:
    from app.observability.metrics import REGISTRY

    value = REGISTRY.get_sample_value(
        "gip_ladder_reconciliation_failed_total", {"environment": environment}
    )
    return value or 0.0


@pytest.mark.req("FR-248")
@pytest.mark.parametrize("rate", [None, 0.0])
def test_a_ladder_that_does_not_reconcile_is_a_500_with_its_code_logged_and_counted(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    database: Any,
    workspace_id: Any,
    rate: float | None,
) -> None:
    """Acceptance 3 and 4 of RL-1346: the quote is refused in `uat`, whatever the trace-sampling
    rate, with an RFC 9457 body carrying the code and no quote input."""
    body = {**_quote({"rating_version_ref": SCORED_REF}), "quote_id": _LADDER_SENTINEL}
    assert client.post(SCORE_URL, json=body, headers=scoring_headers).status_code == 200  # control
    if rate is not None:
        _run(_set_trace_sample_rate(database, workspace_id, rate))
    _plant_a_ladder_one_unit_off(monkeypatch)
    before = _ladder_refusals("uat")

    with caplog.at_level(logging.INFO):
        response = client.post(SCORE_URL, json=body, headers=scoring_headers)

    assert response.status_code == 500, response.text
    assert response.json()["code"] == "LADDER_RECONCILIATION_FAILED"
    assert "Retry-After" not in response.headers
    assert _LADDER_SENTINEL not in response.text
    assert _ladder_refusals("uat") == before + 1
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert any("LADDER_RECONCILIATION_FAILED" in r.getMessage() for r in errors)
    assert _LADDER_SENTINEL not in caplog.text


@pytest.mark.req("FR-248")
def test_a_correct_ladder_is_served_and_not_counted(
    client: TestClient, scoring_headers: dict[str, str], compiled_version: Any
) -> None:
    before = _ladder_refusals("uat")
    body = {**_quote({"rating_version_ref": SCORED_REF, "trace": True})}
    response = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert response.status_code == 200, response.text
    assert response.json()["trace"]["ladder_reconciled"] is True
    assert response.json()["trace"]["ladder_check_version"] == 2
    assert _ladder_refusals("uat") == before


# --------------------------------------------------------------------------------------
# PL-1348 Acceptance 7 (RL-1329 §4, R2): a declared non-rung `money_minor` output is a JSON integer.
# --------------------------------------------------------------------------------------


def _fee_algorithm() -> dict[str, Any]:
    """`_minimal_algorithm` plus `fee_minor`, a non-rung `money_minor` output whose source is, in
    the engine, exactly `premium_in + 0.5000000000000000001` (1234.5000000000000001 at 1234)."""
    algorithm = _minimal_algorithm()
    algorithm["outputs"].append({"name": "fee_minor", "type": "money_minor", "required": True})
    algorithm["steps"] += [
        {"step_id": "s_fee", "type": "expression", "label": "Fee",
         "expr": "premium_in + 0.5000000000000000001", "result_type": "money_minor",
         "consumes": ["premium_in"], "produces": "fee_value"},
        {"step_id": "s_out_fee", "type": "output", "label": "Fee out", "output_name": "fee_minor",
         "rounding": {"mode": "half_even", "dp": 0}, "consumes": ["fee_value"]},
    ]
    return algorithm


@pytest.fixture
def compiled_fee_version(
    client: TestClient,
    admin_headers: dict[str, str],
    database: Any,
    blob_store: Any,
    principal: Any,
    workspace_id: Any,
) -> Any:
    register_rating_handlers()
    created = client.post("/api/v1/rating-algorithms", json=_fee_algorithm(), headers=admin_headers)
    assert created.status_code in (200, 201), created.text
    row = asyncio.get_event_loop().run_until_complete(
        _insert_version(
            database, workspace_id, principal.id,
            algorithm_ref="rating_algorithm:minimal@1", pins=_empty_pins(),
        )
    )
    job = _run_compile_job(client, admin_headers, database, blob_store, row.id)
    assert job.status is JobStatus.SUCCEEDED, job.error
    return row


def _assert_the_route_serves_the_fee_as_a_json_integer(response: Any) -> None:
    import json
    import re

    assert response.status_code == 200, response.text
    served = json.loads(response.text)["outputs"]["fee_minor"]
    assert type(served) is int, (type(served), response.text)
    assert served == 1235  # the exact string rounded once; the float 1234.5 would give 1234
    raw = re.search(r'"fee_minor"\s*:\s*(-?[0-9.eE+]+)', response.text)
    assert raw is not None
    assert "." not in raw.group(1)
    assert "e" not in raw.group(1).lower()


@pytest.mark.req("FR-273")
def test_a_non_rung_money_minor_output_is_a_json_integer_on_score(
    client: TestClient, scoring_headers: dict[str, str], compiled_fee_version: Any
) -> None:
    body = {**_quote({"rating_version_ref": SCORED_REF}), "inputs": {"premium_in": 1234}}
    _assert_the_route_serves_the_fee_as_a_json_integer(
        client.post(SCORE_URL, json=body, headers=scoring_headers)
    )


@pytest.mark.req("FR-273")
@pytest.mark.req("NFR-499")
def test_the_float_path_fails_the_route_level_fee_assert(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_fee_version: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RL-1343 rule 4 and the maintainer (by delegation), entry "2026-10-05 18:25:42 BST":
    a planted float path (`_exact` -> None) is an engine-invariant breach, refused at
    `ScoringResult` construction. It is the NFR-499 internal error, with neither the float
    nor the input in the body, and never a per-quote code."""
    from pricing_core.rating import score as core_score

    monkeypatch.setattr(core_score, "_exact", lambda result, name: None)
    body = {**_quote({"rating_version_ref": SCORED_REF}), "inputs": {"premium_in": INPUT_SENTINEL}}
    response = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert response.status_code == 500, response.text
    assert response.json()["code"] == "INTERNAL_ERROR"
    assert response.json()["code"] not in score_module._PER_QUOTE_CODES
    assert INPUT_GUARD not in response.text


# --------------------------------------------------------------------------------------
# SL-1569 (PL-1568, RL-1343, RL-1567): a declared decimal-family output is an exact JSON string
# on the route, an int or count output a JSON integer, a non-integral one a 422 per quote.
# --------------------------------------------------------------------------------------


def _probe_algorithm(declared_type: str, expr: str) -> dict[str, Any]:
    """`_minimal_algorithm` plus `probe_out`, a `declared_type` output over `expr` (input
    `premium_in`), rounded half_even at dp 2."""
    algorithm = _minimal_algorithm()
    algorithm["outputs"].append({"name": "probe_out", "type": declared_type, "required": True})
    algorithm["steps"] += [
        {"step_id": "s_probe", "type": "expression", "label": "Probe", "expr": expr,
         "result_type": declared_type, "consumes": ["premium_in"], "produces": "probe"},
        {"step_id": "s_out_probe", "type": "output", "label": "Probe out",
         "output_name": "probe_out", "rounding": {"mode": "half_even", "dp": 2},
         "consumes": ["probe"]},
    ]
    return algorithm


@pytest.fixture
def compiled_probe_version(
    request: pytest.FixtureRequest,
    client: TestClient,
    admin_headers: dict[str, str],
    database: Any,
    blob_store: Any,
    principal: Any,
    workspace_id: Any,
) -> Any:
    """`rating_version:minimal-rv@1` over `_probe_algorithm(*request.param)`."""
    register_rating_handlers()
    declared_type, expr = request.param
    created = client.post(
        "/api/v1/rating-algorithms", json=_probe_algorithm(declared_type, expr),
        headers=admin_headers,
    )
    assert created.status_code in (200, 201), created.text
    row = asyncio.get_event_loop().run_until_complete(
        _insert_version(
            database, workspace_id, principal.id,
            algorithm_ref="rating_algorithm:minimal@1", pins=_empty_pins(),
        )
    )
    job = _run_compile_job(client, admin_headers, database, blob_store, row.id)
    assert job.status is JobStatus.SUCCEEDED, job.error
    return row


DECIMAL_OUTPUT_CASES = [
    pytest.param(("decimal", "premium_in * 1.5"), "27.00", id="decimal-whole"),
    pytest.param(("decimal", "premium_in * 1.1"), "19.80", id="decimal-fractional"),
    pytest.param(("relativity", "premium_in * 1.5"), "27.00", id="relativity-whole"),
    pytest.param(("percentage", "premium_in * 1.1"), "19.80", id="percentage-fractional"),
]


@pytest.mark.req("FR-214")
@pytest.mark.req("FR-250")
@pytest.mark.parametrize(
    ("compiled_probe_version", "expected"),
    DECIMAL_OUTPUT_CASES,
    indirect=["compiled_probe_version"],
)
def test_a_decimal_output_is_a_json_string_on_score(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_probe_version: Any,
    expected: str,
) -> None:
    body = {**_quote({"rating_version_ref": SCORED_REF}), "inputs": {"premium_in": 18}}
    response = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert response.status_code == 200, response.text
    assert f'"probe_out":"{expected}"' in response.text
    # The trace summary carries the same string (NFR-502: the model itself is not re-validated).
    result = ScoringResult.model_validate_json(response.text)
    assert traces.summarise_result(result)["outputs"]["probe_out"] == expected


@pytest.mark.req("FR-214")
@pytest.mark.parametrize(
    "compiled_probe_version",
    [("int", "premium_in * 0 + 2.9999999999"), ("count", "premium_in * 0 + 2.9999999999")],
    indirect=True,
)
def test_a_near_integer_under_an_integral_type_is_refused_on_score(
    client: TestClient, scoring_headers: dict[str, str], compiled_probe_version: Any
) -> None:
    """RL-1567 entries (1) and (2): exact equality with the integer part, no tolerance; the
    quote is refused 422 with the owned per-quote code and the response names no value."""
    body = {**_quote({"rating_version_ref": SCORED_REF}), "inputs": {"premium_in": 18}}
    response = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "RATING_TYPE_MISMATCH"
    assert "2.9999999999" not in response.text  # NFR-499


# --------------------------------------------------------------------------------------
# WK-674 Slice 2, Task 6 (PL-1392 Acceptance 6, 7) — default-live scoring and the trace's
# link to the Deployment that served the quote (RL-880, RL-888, RL-916, RL-1380).
# --------------------------------------------------------------------------------------

LIVE_REF = "rating_version:live-rv@3"
OTHER_VERSION_REF = "rating_version:live-rv@4"
OTHER_SLUG_REF = "rating_version:another-rv@3"


#: The apps a test has running, so `plant_deployment` can load a planted row into their `live`.
_LIVE_APPS: list[Any] = []


async def recorded_bundle_hash(database: Any, workspace_id: Any, ref: str) -> str:
    """The `content_hash` the compile recorded on `ref`'s own row: what the deploy route
    copies into a Deployment, and what a bundle load compares the bytes against."""
    from app.db.models import RatingVersionRow

    parsed = ArtifactRef.parse(ref)
    async with database.session() as session:
        row = (
            await session.execute(
                select(RatingVersionRow).where(
                    RatingVersionRow.workspace_id == workspace_id,
                    RatingVersionRow.slug == parsed.slug,
                    RatingVersionRow.version == parsed.version,
                )
            )
        ).scalar_one()
    assert row.bundle is not None, f"{ref} has not compiled"
    return str(row.bundle["content_hash"])


async def plant_deployment(
    database: Any,
    workspace_id: Any,
    environment: str,
    ref: str,
    *,
    deployed_by: Any = None,
    bundle_hash: str | None = None,
) -> UUID:
    """One Deployment row of `ref` in `environment`, written the way the deploy route writes
    it (never updated, never deleted). Returns its id. A test whose `ref` is a compiled
    version passes `bundle_hash=await recorded_bundle_hash(...)`; the stub-only tests leave
    it and get a placeholder no bundle load ever compares."""
    from app.db.models import DeploymentRow, EnvironmentRow
    from model_schema import new_uuid7

    async with database.unit_of_work() as session:
        env_id = (
            await session.execute(
                select(EnvironmentRow.id).where(EnvironmentRow.slug == environment)
            )
        ).scalar_one()
        row = DeploymentRow(
            workspace_id=workspace_id,
            environment_id=env_id,
            rating_version_ref=ref,
            bundle_hash=bundle_hash or "sha256:" + "a" * 64,
            deployed_by=deployed_by or new_uuid7(),
            reason="test",
        )
        session.add(row)
        await session.flush()
        planted = row.id
    for app in _LIVE_APPS:
        async with database.session() as session:
            await app.state.live_refs.load_latest(session)
    return planted


@pytest.fixture
def refs_scored(monkeypatch: pytest.MonkeyPatch) -> list[ArtifactRef]:
    """Resolution replaced by a held bundle, recording the ref `_compiled_for` was given."""
    seen: list[ArtifactRef] = []

    async def _compiled_for(*_args: Any, ref: ArtifactRef, **_kwargs: Any) -> Any:
        seen.append(ref)
        return _compiled("hash-scored")

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return _scored(rating_version_ref=seen[-1])

    monkeypatch.setattr(score_module, "_compiled_for", _compiled_for)
    monkeypatch.setattr(score_module, "score_one", _score_one)
    return seen


@pytest.mark.req("FR-250")
def test_a_quote_with_no_ref_is_scored_against_the_environments_live_deployment(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
) -> None:
    """Acceptance 6, case 1: an API-key caller scoped to `uat`, posting no ref, is scored
    against the Rating Version of `uat`'s live Deployment (RL-880; FR-250's default path)."""
    _run(plant_deployment(database, workspace_id, "uat", "rating_version:live-rv@2"))
    _run(plant_deployment(database, workspace_id, "uat", LIVE_REF))
    # Another environment's Deployment does not leak into `uat`.
    _run(plant_deployment(database, workspace_id, "dev", OTHER_SLUG_REF))

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    assert [str(r) for r in refs_scored] == [LIVE_REF]


@pytest.mark.req("FR-250")
def test_an_environment_with_no_deployment_still_refuses_a_quote_with_no_ref(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
) -> None:
    """Acceptance 6, case 2: `uat` has no Deployment (`dev` has one, and is not `uat`)."""
    _run(plant_deployment(database, workspace_id, "dev", LIVE_REF))

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "NO_LIVE_RATING_VERSION"
    assert refs_scored == []


@pytest.mark.req("FR-250")
def test_a_caller_with_no_environment_and_no_ref_is_refused_even_when_deployments_exist(
    database: Any, workspace_id: Any, principal: Any
) -> None:
    """Acceptance 6, case 3: a bearer caller carries no environment, so there is no
    environment whose live Deployment could answer. Called on the helper directly: no
    credential produces this `Caller` over HTTP (the `score:execute` note above)."""
    for environment in ("dev", "uat", "prod"):
        _run(plant_deployment(database, workspace_id, environment, LIVE_REF))
    caller = Caller(
        principal=principal,
        workspace_id=workspace_id,
        environments=frozenset({"uat"}),
        environment=None,
        permissions=frozenset({"score:execute"}),
    )
    ctx = QuoteContext.model_validate(_quote({"rating_version_ref": None}))

    with pytest.raises(score_module.PlatformError) as refused:
        score_module._serving_ref(LiveRefs(), caller, ctx)

    assert refused.value.code == "NO_LIVE_RATING_VERSION"
    assert refused.value.status_code == 409


def _sample_everything(database: Any, workspace_id: Any) -> None:
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))


@pytest.mark.req("FR-259")
def test_a_default_live_trace_carries_the_deployment_that_served_it(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
) -> None:
    """Acceptance 7: RL-888, RL-916, RL-1380 — the sampled trace of a default-live quote names
    the serving Deployment, and the `environment` string is written as before."""
    _run(plant_deployment(database, workspace_id, "uat", "rating_version:live-rv@2"))
    live_id = _run(plant_deployment(database, workspace_id, "uat", LIVE_REF))
    _sample_everything(database, workspace_id)

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    (row,) = _run(_rows_for(database, workspace_id))
    assert row.deployment_id == live_id
    assert row.environment == "uat"


@pytest.mark.req("FR-259")
def test_an_explicit_ref_equal_to_the_live_version_carries_its_deployment(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
) -> None:
    """RL-1380 (a): type, slug and version all equal the live Deployment's."""
    live_id = _run(plant_deployment(database, workspace_id, "uat", LIVE_REF))
    _sample_everything(database, workspace_id)

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": LIVE_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    (row,) = _run(_rows_for(database, workspace_id))
    assert row.deployment_id == live_id


@pytest.mark.req("FR-259")
@pytest.mark.parametrize("explicit", [OTHER_VERSION_REF, OTHER_SLUG_REF], ids=["version", "slug"])
def test_an_explicit_ref_to_a_version_that_is_not_live_carries_no_deployment(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
    explicit: str,
) -> None:
    """A what-if quote against another version, or another slug's same number, is not
    attributed to a Deployment that did not serve it."""
    _run(plant_deployment(database, workspace_id, "uat", LIVE_REF))
    _sample_everything(database, workspace_id)

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": explicit}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    (row,) = _run(_rows_for(database, workspace_id))
    assert row.deployment_id is None
    assert row.environment == "uat"


@pytest.mark.req("FR-259")
def test_an_explicit_ref_in_an_environment_with_no_live_deployment_carries_none(
    client: TestClient,
    scoring_headers: dict[str, str],
    refs_scored: list[ArtifactRef],
    database: Any,
    workspace_id: Any,
) -> None:
    _run(plant_deployment(database, workspace_id, "dev", LIVE_REF))  # not `uat`
    _sample_everything(database, workspace_id)

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": LIVE_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    (row,) = _run(_rows_for(database, workspace_id))
    assert row.deployment_id is None


@pytest.mark.req("FR-268")
def test_a_deployment_recorded_mid_request_does_not_relink_the_trace(
    client: TestClient,
    scoring_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    database: Any,
    workspace_id: Any,
) -> None:
    """The switchover case (RL-1380: resolved once, with the ref, and never re-read): a new
    Deployment lands after the quote's Deployment was resolved and before the trace is written.
    The trace names the Deployment that served the quote, not the newer live one."""
    served_id = _run(plant_deployment(database, workspace_id, "uat", LIVE_REF))
    _sample_everything(database, workspace_id)
    seen: list[ArtifactRef] = []
    app_database = client.app.state.database  # type: ignore[attr-defined]

    async def _compiled_for(*_args: Any, ref: ArtifactRef, **_kwargs: Any) -> Any:
        seen.append(ref)
        await plant_deployment(app_database, workspace_id, "uat", OTHER_VERSION_REF)
        return _compiled("hash-scored")

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return _scored(rating_version_ref=seen[-1])

    monkeypatch.setattr(score_module, "_compiled_for", _compiled_for)
    monkeypatch.setattr(score_module, "score_one", _score_one)

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    assert [str(r) for r in seen] == [LIVE_REF]
    (row,) = _run(_rows_for(database, workspace_id))
    assert row.deployment_id == served_id


@pytest.mark.req("FR-213")
def test_a_quote_input_naming_a_produced_value_is_refused_on_score(
    client: TestClient, scoring_headers: dict[str, str], compiled_version: Any
) -> None:
    """FD-1425, `/score`: `s_expr` produces `payable`; an input so named is refused by name."""
    body = _quote({"rating_version_ref": SCORED_REF})
    body["inputs"]["payable"] = 1
    response = client.post(SCORE_URL, json=body, headers=scoring_headers)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "INPUT_CONTRACT_VIOLATION"
    assert "'payable'" in response.json()["detail"]


@pytest.mark.req("FR-213")
def test_a_pending_trace_whose_context_names_a_produced_value_is_not_reproduced_as_a_price(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    blob_store: Any,
    workspace_id: Any,
) -> None:
    """FD-1425, trace reproduction (`trace_handlers.py:98`). After the fix `/score` refuses
    such a context before a trace is pended, so the case is a row pended before the fix."""
    register_trace_handlers()
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))
    served = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert served.status_code == 200, served.text
    (row,) = _run(_rows_for(database, workspace_id))
    (job,) = _run(_trace_produce_jobs(database, workspace_id))
    planted = dict(row.pending_quote_context)
    planted["inputs"] = {**planted["inputs"], "payable": 1}

    async def _plant_and_run() -> tuple[JobStatus, ScoringTraceRow]:
        async def _plant(session: Any) -> None:
            await session.execute(
                update(ScoringTraceRow)
                .where(ScoringTraceRow.id == row.id)
                .values(pending_quote_context=planted)
            )

        await seed_as_owner(_plant)
        status = await execute_job(database, job.id, blob_store)
        async with database.session() as session:
            after = await session.get(ScoringTraceRow, row.id)
            failed = await session.get(JobRow, job.id)
        assert after is not None
        assert failed is not None
        assert "INPUT_CONTRACT_VIOLATION" in str(failed.error)
        return status, after

    status, after = _run(_plant_and_run())
    assert status is JobStatus.FAILED
    assert after.status == "pending"


@pytest.mark.req("NFR-502")
def test_no_outbound_validation_runs_on_score(
    client: TestClient,
    scoring_headers: dict[str, str],
    served: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The property itself (PL-1364 Acceptance 8b): `/score` makes no call to FastAPI's
    response-validation entry point. The 500 test above observes a side effect of outbound
    validation and cannot see a route that validates and passes; this counts the calls.

    The planted control proves the spy is not blind at this FastAPI version: a route that
    declares `response_model=ScoringResult` and returns a valid dict is counted at least once.
    """
    spy = install_outbound_validation_spy(monkeypatch)

    async def _score_one(*_args: Any, **_kwargs: Any) -> ScoringResult:
        return _scored()

    monkeypatch.setattr(score_module, "score_one", _score_one)
    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )
    assert response.status_code == 200, response.text
    assert spy.calls == 0

    async def _control() -> dict[str, Any]:
        return _scored().model_dump(mode="json")

    client.app.add_api_route(  # type: ignore[attr-defined]
        "/__nfr502_control",
        _control,
        methods=["POST"],
        response_model=ScoringResult,
    )
    spy.reset()
    controlled = client.post("/__nfr502_control")
    assert controlled.status_code == 200, controlled.text
    assert spy.calls >= 1, "the spy saw no response validation on a route that validates"


# --------------------------------------------------------------------------------------
# SL-1631 — default-live /score against a REAL `score_one`. The `refs_scored` cases above
# stub it, so they cannot see `score_one` refusing a context that carries no ref.
# --------------------------------------------------------------------------------------


@pytest.mark.req("FR-250")
def test_a_default_live_quote_is_scored_by_the_real_evaluator_against_the_live_version(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    workspace_id: Any,
) -> None:
    """No ref in the body, a live Deployment, nothing stubbed: 200, and the result reports the
    deployed version. On the base source this is 422 INPUT_CONTRACT_VIOLATION."""
    _run(
        plant_deployment(
            database, workspace_id, "uat", SCORED_REF,
            bundle_hash=_run(recorded_bundle_hash(database, workspace_id, SCORED_REF)),
        )
    )

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rating_version_ref"] == SCORED_REF
    assert body["outcome"] == "quoted"
    assert body["premium_ladder"]


@pytest.mark.req("FR-250")
def test_a_default_live_quote_with_no_options_object_is_scored_by_the_real_evaluator(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    workspace_id: Any,
) -> None:
    _run(
        plant_deployment(
            database, workspace_id, "uat", SCORED_REF,
            bundle_hash=_run(recorded_bundle_hash(database, workspace_id, SCORED_REF)),
        )
    )

    response = client.post(
        SCORE_URL, json=_quote(omit_options=True), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["rating_version_ref"] == SCORED_REF


@pytest.mark.req("FR-259")
def test_a_sampled_default_live_trace_records_and_reproduces_the_resolved_version(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    blob_store: Any,
    workspace_id: Any,
) -> None:
    """The stored Quote Context carries the resolved ref, so the off-path re-score is not
    refused for the same gap."""
    register_trace_handlers()
    _run(
        plant_deployment(
            database, workspace_id, "uat", SCORED_REF,
            bundle_hash=_run(recorded_bundle_hash(database, workspace_id, SCORED_REF)),
        )
    )
    _run(_set_trace_sample_rate(database, workspace_id, 1.0))

    served = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": None}), headers=scoring_headers
    )
    assert served.status_code == 200, served.text
    (row,) = _run(_rows_for(database, workspace_id))
    (job,) = _run(_trace_produce_jobs(database, workspace_id))
    assert row.rating_version_ref == SCORED_REF
    assert row.pending_quote_context["options"]["rating_version_ref"] == SCORED_REF

    status = _run(execute_job(database, job.id, blob_store))

    assert status is JobStatus.SUCCEEDED


@pytest.mark.req("FR-250")
def test_an_explicit_ref_wins_over_a_different_live_version(
    client: TestClient,
    scoring_headers: dict[str, str],
    compiled_version: Any,
    database: Any,
    workspace_id: Any,
) -> None:
    """The live Deployment names a version that was never compiled; the explicit ref is the
    one scored, so the live one is never even resolved to a bundle."""
    _run(plant_deployment(database, workspace_id, "uat", OTHER_VERSION_REF))

    response = client.post(
        SCORE_URL, json=_quote({"rating_version_ref": SCORED_REF}), headers=scoring_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["rating_version_ref"] == SCORED_REF


@pytest.mark.req("FR-250")
def test_the_resolved_ref_is_stamped_on_a_copy_and_an_explicit_one_is_kept() -> None:
    ref = ArtifactRef.parse(LIVE_REF)
    explicit = ArtifactRef.parse(OTHER_VERSION_REF)
    bare = QuoteContext.model_validate(_quote({"rating_version_ref": None}))
    named = QuoteContext.model_validate(_quote({"rating_version_ref": OTHER_VERSION_REF}))
    no_options = QuoteContext.model_validate(_quote(omit_options=True))

    stamped = score_module._with_resolved_ref(bare, ref)
    assert stamped.options is not None
    assert stamped.options.rating_version_ref == ref
    assert bare.options is not None
    assert bare.options.rating_version_ref is None
    created = score_module._with_resolved_ref(no_options, ref)
    assert created.options is not None
    assert created.options.rating_version_ref == ref
    # The created options are the absent defaults plus the ref, nothing else.
    absent = score_module.QuoteContextOptions()
    for field in score_module.QuoteContextOptions.model_fields:
        if field != "rating_version_ref":
            assert getattr(created.options, field) == getattr(absent, field), field
    assert no_options.options is None
    assert score_module._with_resolved_ref(named, ref) is named
    assert named.options is not None
    assert named.options.rating_version_ref == explicit
