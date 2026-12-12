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
- a disagreement with the declared flag fails;
- the declared flag of EVERY place is also pinned as a literal (`PINNED_FLAGS`), asserted equal to
  `BLOB_OWNERS`: a flag can change only with an edit to that map in the same diff.

What it cannot decide is LISTED, and every listed value is pinned exactly. A writer whose count is
taken by its callers, in an earlier unit of work (the Job's row, written at the transition) or by
SQL in a migration cannot be decided by its body: `UNDECIDABLE` names each (place, writer) with the
declared `takes` it must carry and its reason, and the test holds the declared set equal to it. A
place with only such writers is not derived; `UNDERIVABLE_PLACES` pins its declared flag and its
reason, so relabelling such a writer or flipping such a flag fails. An exception is written down,
never skipped.

Limits, stated. The census reads `put`, `retain` and `promote_upload` by NAME on the blob store, not
by the digest stored, so a writer that stores some other blob counts as reaching. It follows calls
by the called name (a bare call, or the attribute of any object: `obj.helper()` matches a same-file
`helper`) inside one file only. A reference call the tree cannot see by name (an alias of the
store, a local alias of a same-file helper, a helper moved to another module) makes the writer
derive False: the derivation is then no check, and the literal `PINNED_FLAGS` is. A writer of a
True place that loses its own reference call while another writer of the place still reaches is
invisible to the derivation (the place derives True from the other writer).

A writer whose count is taken in ANOTHER module derives False and must be listed by hand in
`UNDECIDABLE`: the census does not detect an omission. What an omission does, read from `_derive`
and `_disagreements`: if no other writer of its place reaches and the place is declared True, the
place derives False and the test FAILS against the declared flag; if another writer of the place
reaches, the place derives True and the omitted writer is invisible (nothing fails); if the place
is declared False, it passes. So an unlisted cross-module writer is caught only in the first case.
The same holds when ANOTHER LISTED writer is on the place: if no writer of the place reaches and a
listed one is undecidable, the place is not derived at all (`None`), so the omitted writer is
invisible and only the pinned flag (`UNDERIVABLE_PLACES`, `PINNED_FLAGS`) holds the place.
`UNDECIDABLE` can declare only the three `takes` values it lists (`callers`,
`earlier unit of work`, `written once by its migration`): a cross-module writer labelled with
any other value (`read by the function`, `names nothing`, `put`, ...) cannot be listed there, and
the exact-set test compares only writers carrying one of the three.

No database; it reads source.
"""

from __future__ import annotations

import ast
import asyncio
from typing import Any, cast

import pytest
from backend.tests.test_blob_owner_writers import _calls_including_nested, _takes_a_reference, _walk

from app.platform.blobs import (
    BLOB_OWNERS,
    OWNER_WRITERS,
    reference_owner_rows_sql,
    reference_owners,
    release,
)

#: Declared ways a body cannot show.
_UNREADABLE_WAYS = frozenset({"callers", "earlier unit of work", "written once by its migration"})

#: Every owner place's declared `takes_reference`, as a LITERAL: a flag changes only with an edit to
#: this map in the same diff, so a hidden reference call plus a relabel plus a flipped flag (which
#: the derivation below cannot see) still shows in review and fails here until this map is edited.
PINNED_FLAGS: dict[str, bool] = {
    "dataset_versions.tables[*].blob": True,
    "jobs.result (kind = blob)": True,
    "blob_uploads.sha256": True,
    "models.fit_result.booster_blob": True,
    "models.fit_result.covariance_blob": True,
    "rate_table_versions.cells": True,
    "rating_versions.bundle.blob_sha256": True,
    "rating_versions.evidence.structural_diff_blob": True,
    "regression_runs.cases_blob_sha256": True,
    "dislocation_runs.movers_blob_sha256": True,
    "scoring_traces.blob_sha256": True,
    "models.spec.loss_treatment.evidence_blob": False,
    "peril_structures.perils[*].large_loss.evidence_blob": False,
    "transparency_artifacts.payload.glm_approximation.relativity_table_blob": False,
    "transparency_artifacts.payload.shap_summary.dependence_blob": False,
    "diagnostics.payload.glm.residual_blob": False,
    "diagnostics.payload.glm.leverage_blob": False,
    "blob_edges.child_digest": True,
    "blob_pins.sha256": False,
}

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
    """Keys of the functions of the same file that `fn` calls BY THE CALLED NAME: a module-level
    function, or one nested in `current`. The name is a bare call's name or the attribute of any
    object (`obj.helper()` matches a same-file `helper`), so a method of another object that shares
    a same-file function's name is followed too."""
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
def test_the_registry_has_one_entry_per_place_and_as_many_as_the_literal() -> None:
    names = [owner.name for owner in BLOB_OWNERS]
    assert len(names) == len(set(names)), "a place is listed twice in BLOB_OWNERS"
    assert len(BLOB_OWNERS) == len(PINNED_FLAGS), "BLOB_OWNERS and PINNED_FLAGS differ in length"


@pytest.mark.req("FR-420")
def test_the_release_guards_real_list_is_the_true_entries_of_the_literal() -> None:
    guarded = sorted(owner.name for owner in reference_owners())
    assert guarded == sorted(place for place, flag in PINNED_FLAGS.items() if flag), (
        "the places the release guard reads differ from the True entries of PINNED_FLAGS"
    )


@pytest.mark.req("FR-420")
def test_the_sql_the_release_guard_runs_holds_each_true_place_and_no_false_one() -> None:
    """`reference_owner_rows_sql()` is what `release()` runs: one parenthesised digest query per
    place (`BlobOwner.digests`, the same helper the function reads), True places only."""
    parts = reference_owner_rows_sql().split(" UNION ALL ")
    for owner in BLOB_OWNERS:
        piece = f"({owner.digests})"
        if PINNED_FLAGS[owner.name]:
            assert piece in parts, f"the guard's SQL lacks the True place {owner.name}"
        else:
            assert piece not in parts, f"the guard's SQL holds the False place {owner.name}"
    assert len(parts) == sum(PINNED_FLAGS.values()), "one query per True place, none twice"


class _Result:
    def first(self) -> tuple[int]:
        return (0,)  # the decrement reaches zero, so release() goes on to the owner count

    def scalar_one(self) -> int:
        return 0


class _RecordingSession:
    """Stands in for the session `release()` takes: it keeps the SQL text actually sent."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(self, statement: Any, params: Any = None) -> _Result:
        text = getattr(statement, "text", None)
        if text is not None:
            self.sent.append(text)
        return _Result()

    async def flush(self) -> None:
        return None


@pytest.mark.req("FR-420")
def test_release_sends_each_true_places_digest_query_and_no_false_ones() -> None:
    """`release()` itself runs against a recording session, so a filter anywhere on the way to the
    SQL it sends (the count function, the rows function, `release()`) shows in the text."""
    session = _RecordingSession()
    asyncio.run(release(cast(Any, session), "a" * 64))
    counts = [sql for sql in session.sent if sql.startswith("SELECT count(*) FROM (")]
    assert len(counts) == 1, "release() sent no owner count, or more than one"
    inner = counts[0].removeprefix("SELECT count(*) FROM (")
    inner = inner.removesuffix(") AS owned WHERE sha256 = :sha")
    parts = inner.split(" UNION ALL ")
    for owner in BLOB_OWNERS:
        piece = f"({owner.digests})"
        if PINNED_FLAGS[owner.name]:
            assert piece in parts, f"release() did not send the True place {owner.name}"
        else:
            assert piece not in parts, f"release() sent the False place {owner.name}"
    assert len(parts) == sum(PINNED_FLAGS.values()), "release() sent one query per True place"


@pytest.mark.req("FR-420")
def test_every_declared_flag_equals_the_pinned_literal() -> None:
    declared = {owner.name: owner.takes_reference for owner in BLOB_OWNERS}
    assert declared == PINNED_FLAGS, (
        "a place's takes_reference changed: edit PINNED_FLAGS in the same diff (review sees it)"
    )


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
