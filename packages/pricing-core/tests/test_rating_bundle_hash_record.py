"""`03` FR-239 as amended 2026-11-24 (#1947): the content hash covers the ancestry record when
it is not empty, and a Bundle with no record hashes exactly as it always did.

The second half is proven on real stored bundles, not on a fresh compile: every fixture under
`backend/tests/fixtures/stored_bundles/` was compiled before the record was hashed, and each
must still recompute to the `content_hash` it recorded."""

from __future__ import annotations

import pathlib

import pytest

from model_schema.rating import GroupingAncestry
from pricing_core.rating.compile import Bundle, bundle_hash

FIXTURES = (
    pathlib.Path(__file__).resolve().parents[3]
    / "backend"
    / "tests"
    / "fixtures"
    / "stored_bundles"
)
FIXTURE_FILES = sorted(FIXTURES.glob("*.bundle.json"))


def _recomputed(bundle: Bundle, *records: GroupingAncestry) -> str:
    return bundle_hash(bundle.graph, bundle.pins, bundle.purpose_graphs, records)


def test_the_fixture_set_is_not_empty() -> None:
    """A parametrised test over an empty glob passes by running nothing."""
    assert len(FIXTURE_FILES) >= 4


@pytest.mark.req("FR-239")
@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: p.name)
def test_a_bundle_stored_before_the_record_was_hashed_recomputes_to_its_recorded_hash(
    path: pathlib.Path,
) -> None:
    bundle = Bundle.model_validate_json(path.read_text())
    assert bundle.grouping_ancestry == ()
    assert _recomputed(bundle) == bundle.content_hash


@pytest.mark.req("FR-239")
def test_a_record_changes_the_hash_and_a_different_record_changes_it_again() -> None:
    bundle = Bundle.model_validate_json((FIXTURES / "clean.bundle.json").read_text())
    one = GroupingAncestry(grouping="grouping:fine@1", ancestors=("grouping:coarse@1",))
    other = GroupingAncestry(grouping="grouping:fine@1", ancestors=("grouping:coarser@1",))
    without = _recomputed(bundle)
    assert _recomputed(bundle, one) != without
    assert _recomputed(bundle, one) != _recomputed(bundle, other)
    assert _recomputed(bundle, one) == _recomputed(bundle, one)
