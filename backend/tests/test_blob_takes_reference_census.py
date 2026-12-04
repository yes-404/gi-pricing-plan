"""FR-420, #1901 — each place's `takes_reference` flag is held to what its writers' code does.

The release guard counts the places flagged `takes_reference=True` and the collector's function
counts every place. A place relabelled `takes_reference=False` with its writers relabelled "read by
the function" would drop out of the guard and no test would notice, unless the flag is tied to the
writers' bodies. This census reads each place's writers (`OWNER_WRITERS`) by syntax tree:

- a writer REACHES the count when its own body calls `put`, `retain` or `promote_upload` on the
  blob store, or the helper it names (`via`) does (`_takes_a_reference`, the census of
  `test_blob_owner_writers.py`);
- a place is True when any writer reaches; False when every writer is read and none reaches;
- a disagreement with the declared flag fails.

A writer that cannot be decided by reading is LISTED below by name with its reason, and the test
holds that list to be exactly the writers whose declared way is one the body cannot show: the count
is taken by its callers, in an earlier unit of work (the Job's row, written at the transition), or
by SQL in a migration. A place with only such writers is not derived; its declared flag stands, and
the set of those places is also asserted exactly. An exception is written down, never skipped.

No database; it reads source.
"""

from __future__ import annotations

import pytest
from backend.tests.test_blob_owner_writers import _takes_a_reference, _walk

from app.platform.blobs import BLOB_OWNERS, OWNER_WRITERS, OwnerWriter

#: Declared ways a body cannot show.
_UNREADABLE_WAYS = frozenset({"callers", "earlier unit of work", "written once by its migration"})

_CALLERS = "the count is taken by its callers"
#: Writers the body cannot decide, by `file::function`, each with its reason.
UNDECIDABLE: dict[str, str] = {
    "backend/src/app/platform/modelling.py::record_fit": _CALLERS,
    "backend/src/app/platform/rating_versions.py::record_bundle_blob": _CALLERS,
    "backend/src/app/platform/regression_runs.py::persist_run": _CALLERS,
    "backend/src/app/platform/dislocation_runs.py::persist_run": _CALLERS,
    "backend/src/app/platform/blobs.py::record_edges": _CALLERS,
    "backend/src/app/platform/jobs.py::transition": (
        "the result's blob was put in an earlier unit of work; the Job row names it here"
    ),
    "backend/migrations/versions/d5b9f20c8a14_blob_gc_definer_function.py::populate_pins": (
        "the pins are written by SQL in the migration, which takes no count"
    ),
}


def _status(writer: OwnerWriter, tree: dict[str, dict[str, object]]) -> tuple[bool, bool]:
    """`(reaches the count, cannot be decided by reading)` for one writer."""
    functions = tree[writer.file]
    fn = functions[writer.function]
    reaches = bool(_takes_a_reference(fn))  # type: ignore[arg-type]
    if not reaches and writer.via:
        via_file, _, via_name = writer.via.rpartition("::")
        helper = (tree.get(via_file) if via_file else functions) or {}
        helper_fn = helper.get(via_name)
        reaches = helper_fn is not None and bool(_takes_a_reference(helper_fn))  # type: ignore[arg-type]
    return reaches, writer.takes in _UNREADABLE_WAYS


def _derive(rows: dict[str, list[tuple[bool, bool]]]) -> dict[str, bool | None]:
    """A place's flag from its writers' statuses; `None` when no writer reaches and one is
    undecidable (the place is not derivable)."""
    derived: dict[str, bool | None] = {}
    for place, statuses in rows.items():
        if any(reaches for reaches, _ in statuses):
            derived[place] = True
        elif any(undecidable for _, undecidable in statuses):
            derived[place] = None
        else:
            derived[place] = False
    return derived


def _disagreements(declared: dict[str, bool], derived: dict[str, bool | None]) -> list[str]:
    return sorted(
        place for place, flag in derived.items() if flag is not None and flag != declared[place]
    )


def _real() -> tuple[dict[str, bool], dict[str, list[tuple[bool, bool]]]]:
    tree = _walk()
    declared = {owner.name: owner.takes_reference for owner in BLOB_OWNERS}
    rows = {
        place: [_status(writer, tree) for writer in writers]
        for place, writers in OWNER_WRITERS.items()
    }
    return declared, rows


@pytest.mark.req("FR-420")
def test_every_place_flag_agrees_with_what_its_writers_do() -> None:
    declared, rows = _real()
    assert _disagreements(declared, _derive(rows)) == []


@pytest.mark.req("FR-420")
def test_the_undecidable_writers_and_places_are_exactly_the_listed_ones() -> None:
    _, rows = _real()
    unreadable = {
        f"{writer.file}::{writer.function}"
        for writers in OWNER_WRITERS.values()
        for writer in writers
        if writer.takes in _UNREADABLE_WAYS
    }
    assert unreadable == set(UNDECIDABLE), "an undecidable writer is listed, with its reason"
    assert all(UNDECIDABLE.values())
    not_derived = sorted(place for place, flag in _derive(rows).items() if flag is None)
    assert not_derived == ["blob_pins.sha256", "jobs.result (kind = blob)"]


@pytest.mark.req("FR-420")
def test_a_true_place_whose_writers_take_none_is_a_disagreement() -> None:
    """Planted: a place declared True whose only writer reaches no count."""
    assert _disagreements({"p": True}, _derive({"p": [(False, False)]})) == ["p"]
    assert _disagreements({"p": True}, _derive({"p": [(True, False)]})) == []


@pytest.mark.req("FR-420")
def test_a_false_place_whose_writer_takes_one_is_a_disagreement() -> None:
    """Planted: a place declared False one of whose writers reaches the count."""
    assert _disagreements({"p": False}, _derive({"p": [(True, False), (False, False)]})) == ["p"]
    assert _disagreements({"p": False}, _derive({"p": [(False, False)]})) == []


@pytest.mark.req("FR-420")
def test_flipping_a_real_flag_either_way_is_caught() -> None:
    declared, rows = _real()
    derived = _derive(rows)
    true_place = "blob_uploads.sha256"
    false_place = "models.spec.loss_treatment.evidence_blob"
    assert declared[true_place] is True
    assert declared[false_place] is False
    assert _disagreements({**declared, true_place: False}, derived) == [true_place]
    assert _disagreements({**declared, false_place: True}, derived) == [false_place]
