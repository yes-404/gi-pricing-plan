"""A Grouping ref that two pins resolve to two different ancestor chains is a named refusal.

`_carry_glm_inputs` (`pricing_core/rating/compile.py`) writes each chained Grouping's ancestry
into the Bundle (FR-239). One ref resolving to two chains is a malformed resolution, and the
compile Job stores `RATING_VERSION_UNPINNED` with its fixed sentence, never the type name of a
plain `ValueError` under `BUNDLE_COMPILE_FAILED`. No database: the row, the version and the
resolution are stood in for, and the refusal is the real one.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from app.errors import PlatformError
from app.platform import rating_versions
from model_schema import Grouping, GroupingMethod, UnseenLevelBehaviour
from pricing_core.rating import compile as rating_compile
from pricing_core.rating.compile import ResolvedArtifact

_DATASET = uuid4()
_SENTENCE = (
    "grouping:district@1 resolves to two different ancestor chains: a malformed resolution (FR-239)"
)


def _grouping(slug: str, *, parent: Grouping | None = None) -> Grouping:
    return Grouping(
        id=uuid4(),
        slug=slug,
        dataset_id=_DATASET,
        version=1,
        column="area",
        method=GroupingMethod.MANUAL,
        mapping={"A": "A"},
        unseen_level_behaviour=UnseenLevelBehaviour.ERROR,
        parent_grouping_id=None if parent is None else parent.id,
    )


def _glm_pin(*groupings: Grouping) -> ResolvedArtifact:
    return ResolvedArtifact(
        status="approved",
        payload={"fit_result": {"model_type": "glm"}},
        groupings=groupings,
    )


async def _two_pins_two_chains(_version: Any, _resolver: Any) -> Any:
    """What `compile_bundle` does with two GLM pins that disagree on one Grouping's ancestors."""
    payloads: dict[str, Any] = {}
    ancestry: dict[str, tuple[str, ...]] = {}
    region, area = _grouping("region"), _grouping("area")
    rating_compile._carry_glm_inputs(
        payloads, _glm_pin(_grouping("district", parent=region), region), ancestry
    )
    rating_compile._carry_glm_inputs(
        payloads, _glm_pin(_grouping("district", parent=area), area), ancestry
    )
    raise AssertionError("the second pin's chain was accepted")


@pytest.mark.req("FR-239")
@pytest.mark.req("FR-237")
@pytest.mark.asyncio
async def test_the_compile_stores_rating_version_unpinned_with_its_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def load(*_args: Any, **_kwargs: Any) -> object:
        return object()

    monkeypatch.setattr(rating_versions, "load_rating_version", load)
    monkeypatch.setattr(rating_versions, "require_compilable", lambda _row: None)
    monkeypatch.setattr(rating_versions, "to_schema", lambda _row: object())
    monkeypatch.setattr(rating_versions, "compile_bundle", _two_pins_two_chains)
    with pytest.raises(PlatformError) as refused:
        await rating_versions.compile_rating_version(
            None,  # type: ignore[arg-type]
            workspace_id=uuid4(),
            rating_version_id=uuid4(),
            blob_store=None,  # type: ignore[arg-type]
        )
    assert refused.value.code == "RATING_VERSION_UNPINNED"
    assert str(refused.value) == _SENTENCE
