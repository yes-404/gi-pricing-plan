"""FR-420, #1901 — each place's `takes_reference` flag is held to what its writers' code does.

The release guard counts the places flagged `takes_reference=True` and the collector's function
counts every place. A place relabelled `takes_reference=False` with its writers relabelled "read by
the function" would drop out of the guard and no test would notice, unless the flag is tied to the
writers' bodies. This census reads each place's writers (`OWNER_WRITERS`) by syntax tree:

- a writer REACHES the count when `put`, `retain` or `promote_upload` on the blob store is called
  in its own body or in a function of the same file that its body calls, by name, transitively
  (`_reaches`). The reach is DERIVED from the code and never taken from a writer's label: the
  declared `takes` and `via` are not read to decide it, so a relabelled writer reaches the same;
- a place is True when any writer reaches; False when every writer is read and none reaches;
- a disagreement with the declared flag fails.

What it cannot decide is LISTED, and every listed value is pinned exactly. A writer whose count is
taken by its callers, in an earlier unit of work (the Job's row, written at the transition) or by
SQL in a migration cannot be decided by its body: `UNDECIDABLE` names each (place, writer) with the
declared `takes` it must carry and its reason, and the test holds the declared set equal to it. A
place with only such writers is not derived; `UNDERIVABLE_PLACES` pins its declared flag and its
reason, so relabelling such a writer or flipping such a flag fails. An exception is written down,
never skipped.

Limits, stated: the census reads `put`, `retain` and `promote_upload` by NAME on the blob store, not
by the digest stored, so a writer that stores some other blob counts as reaching. It follows calls
by bare name inside one file only. A writer whose count is taken in ANOTHER module therefore
derives False, and it must be listed by hand in `UNDECIDABLE`: the census does not detect an
omission. What an omission does, read from `_derive` and `_disagreements`: if no other writer of
its place reaches and the place is declared True, the place derives False and the test FAILS
against the declared flag; if another writer of the place reaches, the place derives True and the
omitted writer is invisible (nothing fails); if the place is declared False, it passes. So an
unlisted cross-module writer is caught only in the first case.

No database; it reads source.
"""

from __future__ import annotations

import ast

import pytest
from backend.tests.test_blob_owner_writers import _calls_including_nested, _takes_a_reference, _walk

from app.platform.blobs import BLOB_OWNERS, OWNER_WRITERS

#: Declared ways a body cannot show.
_UNREADABLE_WAYS = frozenset({"callers", "earlier unit of work", "written once by its migration"})

_CALLERS = "the count is taken by its callers"
_B = "backend/src/app/platform/"
#: The undecidable writers: (place, `file::function`) -> (the declared `takes` it must carry, why
#: its body cannot decide).
UNDECIDABLE: dict[tuple[str, str], tuple[str, str]] = {
    ("models.fit_result.booster_blob", f"{_B}modelling.py::record_fit"): ("callers", _CALLERS),
    ("models.fit_result.covariance_blob", f"{_B}modelling.py::record_fit"): ("callers", _CALLERS),
    ("rating_versions.bundle.blob_sha256", f"{_B}rating_versions.py::record_bundle_blob"): (
        "callers",
        _CALLERS,
    ),
    ("regression_runs.cases_blob_sha256", f"{_B}regression_runs.py::persist_run"): (
        "callers",
        _CALLERS,
    ),
    ("dislocation_runs.movers_blob_sha256", f"{_B}dislocation_runs.py::persist_run"): (
        "callers",
        _CALLERS,
    ),
    ("blob_edges.child_digest", f"{_B}blobs.py::record_edges"): ("callers", _CALLERS),
    ("jobs.result (kind = blob)", f"{_B}jobs.py::transition"): (
        "earlier unit of work",
        "the result's blob was put in an earlier unit of work; the Job row names it here",
    ),
    (
        "blob_pins.sha256",
        "backend/migrations/versions/d5b9f20c8a14_blob_gc_definer_function.py::populate_pins",
    ): (
        "written once by its migration",
        "the pins are written by SQL in the migration, which takes no count",
    ),
}

#: The places with only undecidable writers, so no flag can be derived: each declared flag, pinned.
UNDERIVABLE_PLACES: dict[str, tuple[bool, str]] = {
    "jobs.result (kind = blob)": (
        True,
        "a Job result names a blob that its handler put and counted in an earlier unit of work",
    ),
    "blob_pins.sha256": (
        False,
        "a pin is written by SQL in the migration, takes no count and the function reads it",
    ),
}


def _called_functions(fn: ast.AST, functions: dict[str, ast.AST], current: str) -> list[str]:
    """Keys of the functions of the same file that `fn` calls by bare name: a module-level function,
    or one nested in `current`."""
    keys = []
    for callee in _calls_including_nested(fn):
        for key in (callee, f"{current}.{callee}"):
            if key in functions and "." not in callee:
                keys.append(key)
    return keys


def _reaches(functions: dict[str, ast.AST], name: str, seen: set[str] | None = None) -> bool:
    """Whether `name` or a function of its file that it calls, transitively, takes a reference."""
    seen = set() if seen is None else seen
    if name in seen or name not in functions:
        return False
    seen.add(name)
    fn = functions[name]
    if _takes_a_reference(fn):  # type: ignore[arg-type]
        return True
    return any(_reaches(functions, key, seen) for key in _called_functions(fn, functions, name))


def _status(
    place: str, writer_file: str, writer_function: str, tree: dict[str, dict[str, ast.AST]]
) -> tuple[bool, bool]:
    """`(reaches the count, cannot be decided by reading)` for one writer; neither reads a label
    except the way the writer declares itself undecidable, which `UNDECIDABLE` pins."""
    reaches = _reaches(tree[writer_file], writer_function)
    return reaches, (place, f"{writer_file}::{writer_function}") in UNDECIDABLE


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
        place: [_status(place, writer.file, writer.function, tree) for writer in writers]
        for place, writers in OWNER_WRITERS.items()
    }
    return declared, rows


@pytest.mark.req("FR-420")
def test_every_place_flag_agrees_with_what_its_writers_do() -> None:
    declared, rows = _real()
    assert _disagreements(declared, _derive(rows)) == []


@pytest.mark.req("FR-420")
def test_the_undecidable_writers_and_places_are_exactly_the_listed_ones() -> None:
    declared, rows = _real()
    actual = {
        (place, f"{writer.file}::{writer.function}"): writer.takes
        for place, writers in OWNER_WRITERS.items()
        for writer in writers
        if writer.takes in _UNREADABLE_WAYS
    }
    assert actual == {key: takes for key, (takes, _) in UNDECIDABLE.items()}, (
        "an undecidable writer is listed with the `takes` it must carry"
    )
    assert all(reason for _, reason in UNDECIDABLE.values())
    not_derived = sorted(place for place, flag in _derive(rows).items() if flag is None)
    assert not_derived == sorted(UNDERIVABLE_PLACES)
    for place, (flag, reason) in UNDERIVABLE_PLACES.items():
        assert reason
        assert declared[place] is flag, f"{place}: declared {declared[place]}, pinned {flag}"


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
def test_the_reach_follows_a_helper_by_name_and_ignores_a_label() -> None:
    """Planted: the writer's put is in a helper it calls; there is no `via` to read."""
    tree = ast.parse(
        "def helper(blob_store, s):\n    blob_store.put(s, b'x', 't')\n\n"
        "def writer(blob_store, s):\n    helper(blob_store, s)\n\n"
        "def other(s):\n    return s\n"
    )
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert _reaches(functions, "writer")
    assert not _reaches(functions, "other")


@pytest.mark.req("FR-420")
def test_flipping_a_real_flag_either_way_is_caught() -> None:
    declared, rows = _real()
    derived = _derive(rows)
    true_place = "blob_uploads.sha256"
    false_place = "models.spec.loss_treatment.evidence_blob"
    structural = "rating_versions.evidence.structural_diff_blob"
    assert declared[true_place] is True
    assert declared[false_place] is False
    assert declared[structural] is True, "its writer reaches put only through a helper"
    assert _disagreements({**declared, true_place: False}, derived) == [true_place]
    assert _disagreements({**declared, false_place: True}, derived) == [false_place]
    assert _disagreements({**declared, structural: False}, derived) == [structural]
