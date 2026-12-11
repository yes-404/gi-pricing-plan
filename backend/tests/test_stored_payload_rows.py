"""FR-240 (#1716): a stored Peril Structure or Factor row that no longer validates is refused under
the owned stored-payload code where the resolver reads it, naming the artifact and no stored
value (NFR-499)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.platform import rate_tables, rating_versions, sub_graphs
from app.platform.model_rows import fit_result_of, model_spec_of
from app.platform.modelling import to_factor
from app.platform.perils import to_structure
from app.platform.transformations import to_banding, to_grouping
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


# The rest of the stored rows the compile resolver and the routes read: each built from a dict
# that does not validate, none carrying the planted value in the refusal.
def _row(**fields: Any) -> Any:
    return SimpleNamespace(**fields)


_ROWS: dict[str, tuple[str, Any]] = {
    "sub-graph": (
        "sub_graph:cancel@2",
        lambda: sub_graphs._to_model(_row(slug="cancel", version=2, content={"x": SENTINEL})),
    ),
    "banding": (
        "banding:age-band@1",
        lambda: to_banding(
            _row(slug="age-band", version=1, id=uuid4(), dataset_id=uuid4(), body={"x": SENTINEL})
        ),
    ),
    "grouping": (
        "grouping:region@1",
        lambda: to_grouping(
            _row(slug="region", version=1, id=uuid4(), dataset_id=uuid4(), body={"x": SENTINEL})
        ),
    ),
    "model-spec": (
        "model:motor-freq@3",
        lambda: model_spec_of(
            _row(model_family_slug="motor-freq", version=3, spec={"model_type": SENTINEL})
        ),
    ),
    "model-fit-result": (
        "model:motor-freq@3",
        lambda: fit_result_of(
            _row(model_family_slug="motor-freq", version=3, fit_result={"model_type": SENTINEL})
        ),
    ),
}


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize("kind", sorted(_ROWS))
def test_a_stored_row_of_each_kind_the_resolver_reads_is_refused_when_it_no_longer_validates(
    kind: str,
) -> None:
    artifact, read = _ROWS[kind]
    text = _refusal(read)
    assert text.startswith(f"{CODE}: ")
    assert artifact in text
    assert SENTINEL not in text


class _Session:
    def __init__(self, found: Any) -> None:
        self.found = found

    async def scalar(self, *_args: Any) -> Any:
        return self.found

    async def get(self, *_args: Any) -> Any:
        return self.found


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_stored_rating_algorithm_row_that_no_longer_validates_is_refused() -> None:
    saved = _row(slug="motor-gb", version=14, content={"slug": SENTINEL, "steps": SENTINEL})
    rating_version = _row(algorithm_ref="rating_algorithm:motor-gb@14")
    try:
        await rating_versions._algorithm_of(
            _Session(saved),  # type: ignore[arg-type]
            workspace_id=uuid4(),
            rating_version=rating_version,
        )
    except Exception as exc:
        assert isinstance(exc, CodedError), f"{type(exc).__name__}: {str(exc)[:120]}"  # noqa: PT017
        text = str(exc)
    else:
        raise AssertionError("the read raised nothing")
    assert text.startswith(f"{CODE}: ")
    assert "rating_algorithm:motor-gb@14" in text
    assert SENTINEL not in text


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_stored_rate_table_definition_that_no_longer_validates_is_refused() -> None:
    row = _row(version_number=3, rate_table_id=uuid4(), definition={"slug": SENTINEL})
    try:
        await rate_tables._to_version(_Session(_row(slug="motor-expense")), row, None)  # type: ignore[arg-type]
    except Exception as exc:
        assert isinstance(exc, CodedError), f"{type(exc).__name__}: {str(exc)[:120]}"  # noqa: PT017
        text = str(exc)
    else:
        raise AssertionError("the read raised nothing")
    assert text.startswith(f"{CODE}: ")
    assert "rate_table:motor-expense@3" in text
    assert SENTINEL not in text


@pytest.mark.req("FR-217", "FR-240", "NFR-499")
@pytest.mark.parametrize(
    "content", [{"sub_graphs": [{"ref": SENTINEL}]}, None, 7], ids=["mounts-another", "none", "int"]
)
def test_a_stored_sub_graph_row_that_mounts_another_or_is_not_an_object_is_refused(
    content: Any,
) -> None:
    """The API refuses to save a nested mount, so a stored row that holds one is corrupt (FR-240);
    a row whose content is not an object is refused the same way, never a `TypeError`."""
    text = _refusal(lambda: sub_graphs._to_model(_row(slug="cancel", version=2, content=content)))
    assert text.startswith(f"{CODE}: ")
    assert "sub_graph:cancel@2" in text
    assert SENTINEL not in text


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_stored_rate_table_definition_read_for_its_dangling_refs_names_the_table() -> None:
    row = _row(version_number=3, definition={"slug": SENTINEL})
    try:
        await rate_tables._refuse_dangling_refs(None, uuid4(), row, uuid4(), "motor-expense")
    except Exception as exc:
        assert isinstance(exc, CodedError), f"{type(exc).__name__}: {str(exc)[:120]}"  # noqa: PT017
        text = str(exc)
    else:
        raise AssertionError("the read raised nothing")
    assert text.startswith(f"{CODE}: ")
    assert "rate_table:motor-expense@3" in text
    assert SENTINEL not in text
