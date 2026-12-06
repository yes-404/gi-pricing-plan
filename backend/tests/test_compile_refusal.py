"""FR-240 (#1716): the answer to a compile that raised. One code has one status on every route."""

from __future__ import annotations

import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.errors import install_error_handlers
from app.observability.middleware import TraceMiddleware
from app.platform.rating_versions import compile_refusal
from pricing_core.safe_error import CodedError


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


@pytest.mark.req("FR-240")
def test_any_other_coded_error_that_reaches_a_route_is_still_an_unexpected_failure() -> None:
    response = _app_raising(CodedError("RATING_VERSION_UNPINNED: nothing")).get("/boom")
    assert response.status_code == 500


@pytest.mark.req("FR-240", "FR-445")
def test_any_other_coded_error_is_logged_by_the_trace_middleware_with_its_trace_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The handler leaves a non-owned `CodedError` to the middleware: its ERROR log and trace id."""
    app = FastAPI()
    app.add_middleware(TraceMiddleware)
    install_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise CodedError("RATING_VERSION_UNPINNED: nothing")

    with caplog.at_level(logging.ERROR):
        response = TestClient(app, raise_server_exceptions=False).get("/boom")
    body = response.json()
    assert response.status_code == 500
    assert body["code"] == "INTERNAL_ERROR"
    assert body["trace_id"]
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == [
        "request failed"
    ]
