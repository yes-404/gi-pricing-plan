"""FR-240 (#1716): the answer to a compile that raised. One code has one status on every route."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.errors import _KNOWN_CODES, RATING_ERROR_CODES, install_error_handlers
from app.observability.middleware import TraceMiddleware
from app.platform.rating_versions import compile_refusal
from pricing_core.rating.stored_payload import validated
from pricing_core.safe_error import CodedError

_SENTINEL = "SENTINEL-stored-value-5c2e9b41"


class _Stored(BaseModel):
    count: int


@pytest.mark.req("FR-240")
def test_a_stored_payload_refusal_is_a_409_with_its_own_code_and_detail() -> None:
    refusal = compile_refusal(
        CodedError("STORED_ARTIFACT_PAYLOAD_INVALID: the stored payload of rate_table:t@1 is wrong")
    )
    assert (refusal.code, refusal.status_code) == ("STORED_ARTIFACT_PAYLOAD_INVALID", 409)
    assert "rate_table:t@1" in str(refusal.detail)


@pytest.mark.req("FR-240")
@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (CodedError("RATING_VERSION_UNPINNED: the rating version has no pins"),
         "RATING_VERSION_UNPINNED"),
        (ValueError("not coded"), "BUNDLE_COMPILE_FAILED"),
    ],
)
def test_every_other_compile_refusal_keeps_its_422(exc: ValueError, code: str) -> None:
    refusal = compile_refusal(exc)
    assert (refusal.code, refusal.status_code) == (code, 422)


def _app_raising(exc: Exception) -> TestClient:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise exc

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.req("FR-240", "NFR-499")
def test_a_stored_payload_refusal_that_reaches_any_route_is_a_409_problem() -> None:
    response = _app_raising(
        CodedError("STORED_ARTIFACT_PAYLOAD_INVALID: the stored payload of factor:a@1 is wrong")
    ).get("/boom")
    body = response.json()
    assert (response.status_code, body["code"]) == (409, "STORED_ARTIFACT_PAYLOAD_INVALID")
    assert "factor:a@1" in body["detail"]


@pytest.mark.req("FR-240", "NFR-499")
def test_a_stored_payload_refusal_answered_by_the_handler_carries_no_stored_value() -> None:
    try:
        validated(_Stored, {"count": _SENTINEL}, artifact="factor:aa@1")
    except CodedError as refusal:
        response = _app_raising(refusal).get("/boom")
    else:
        raise AssertionError("the payload was meant not to validate")

    body = response.json()
    assert (response.status_code, body["code"]) == (409, "STORED_ARTIFACT_PAYLOAD_INVALID")
    assert "factor:aa@1" in body["detail"]
    assert _SENTINEL not in response.text


@pytest.mark.req("FR-240")
def test_any_other_coded_error_that_reaches_a_route_is_still_an_unexpected_failure() -> None:
    response = _app_raising(CodedError("RATING_VERSION_UNPINNED: nothing")).get("/boom")
    assert response.status_code == 500


@pytest.mark.req("FR-240", "FR-445")
@pytest.mark.parametrize("code", sorted(_KNOWN_CODES - {"STORED_ARTIFACT_PAYLOAD_INVALID"}))
def test_any_other_coded_error_is_logged_by_the_trace_middleware_with_its_trace_id(
    code: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The handler leaves a non-owned `CodedError` to the middleware: its ERROR log and trace id."""
    app = FastAPI()
    app.add_middleware(TraceMiddleware)
    install_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise CodedError(f"{code}: nothing")

    with caplog.at_level(logging.ERROR):
        response = TestClient(app, raise_server_exceptions=False).get("/boom")
    body = response.json()
    assert response.status_code == 500
    assert body["code"] == "INTERNAL_ERROR"
    assert body["trace_id"]
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert [(r.name, r.getMessage()) for r in errors] == [("app.request", "request failed")], code


OWNED = "STORED_ARTIFACT_PAYLOAD_INVALID"


@pytest.mark.req("FR-240")
@pytest.mark.parametrize("code", sorted(_KNOWN_CODES - {OWNED}))
def test_the_handler_is_keyed_on_the_one_code_and_every_other_registered_code_keeps_its_500(
    code: str,
) -> None:
    response = _app_raising(CodedError(f"{code}: a message")).get("/boom")
    assert (response.status_code, response.json()["code"]) == (500, "INTERNAL_ERROR"), code


@pytest.mark.req("FR-240", "NFR-499")
def test_the_problem_of_a_corrupt_stored_row_names_the_artifact_and_no_stored_value() -> None:
    from types import SimpleNamespace
    from uuid import uuid4

    from app.platform.modelling import to_factor

    row = SimpleNamespace(
        id=uuid4(), slug="driver-age", version=2, dataset_id=uuid4(), body={"name": "SENTINEL-3f9a"}
    )

    def read() -> None:
        to_factor(row)  # type: ignore[arg-type]

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        read()

    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 409
    assert response.json()["code"] == OWNED
    assert "factor:driver-age@2" in response.text
    assert "SENTINEL-3f9a" not in response.text


@pytest.mark.req("FR-240")
def test_the_registry_the_other_code_cases_run_over_covers_every_rating_code() -> None:
    """The cases above read `_KNOWN_CODES`: a rating code missing from it would escape them."""
    assert RATING_ERROR_CODES <= _KNOWN_CODES
    assert "VALIDATION_FAILED" in _KNOWN_CODES


@pytest.mark.req("FR-188", "FR-240")
def test_a_severity_model_offset_refusal_is_a_409_at_compile() -> None:
    """One code has one status on every route (FR-240): 409 at create and reconcile, so 409 here."""
    refusal = compile_refusal(
        CodedError(
            "SEVERITY_MODEL_OFFSET: peril_structure:p@1 peril 'AD': the severity model "
            "model:sev@1 declares an offset: its `offset` is not `none` (FR-188)"
        )
    )
    assert (refusal.code, refusal.status_code) == ("SEVERITY_MODEL_OFFSET", 409)
    assert "model:sev@1" in str(refusal.detail)
