"""FR-240 (#1716): the answer to a compile that raised. One code has one status on every route."""

from __future__ import annotations

import pytest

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
