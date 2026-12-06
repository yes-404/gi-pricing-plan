"""FR-240 (#1716): a stored Peril Structure or Factor row that no longer validates is refused under
the owned stored-payload code where the resolver reads it, naming the artifact and no stored
value (NFR-499)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.platform.modelling import to_factor
from app.platform.perils import to_structure
from pricing_core.safe_error import CodedError

CODE = "STORED_ARTIFACT_PAYLOAD_INVALID"
SENTINEL = "SENTINEL-3f9a"


def _refusal(call: Any) -> str:
    try:
        call()
    except Exception as exc:
        # The refusal's own type is part of what is asserted, so the test reads red at this line.
        assert isinstance(exc, CodedError), f"{type(exc).__name__}: {str(exc)[:120]}"  # noqa: PT017
        return str(exc)
    raise AssertionError("the read raised nothing")


@pytest.mark.req("FR-240", "NFR-499")
def test_a_stored_peril_structure_row_that_no_longer_validates_is_refused() -> None:
    row = SimpleNamespace(
        id=uuid4(), slug="motor-perils", version=3, perils=SENTINEL, excluded_perils=[],
        reconciliation=None, status="approved", created_at=datetime.now(UTC),
    )
    text = _refusal(lambda: to_structure(row))  # type: ignore[arg-type]
    assert text.startswith(f"{CODE}: ")
    assert "peril_structure:motor-perils@3" in text
    assert SENTINEL not in text


@pytest.mark.req("FR-240", "NFR-499")
def test_a_stored_factor_row_that_no_longer_validates_is_refused() -> None:
    row = SimpleNamespace(
        id=uuid4(), slug="driver-age", version=2, dataset_id=uuid4(), body={"name": SENTINEL}
    )
    text = _refusal(lambda: to_factor(row))  # type: ignore[arg-type]
    assert text.startswith(f"{CODE}: ")
    assert "factor:driver-age@2" in text
    assert SENTINEL not in text
