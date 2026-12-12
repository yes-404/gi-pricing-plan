"""FR-420, #1901: every kind of blob the platform writes is named by a place, an edge or a pin.

`BLOB_KINDS` (in `app.platform.blobs`) lists each kind of blob, the functions that write it, the
places that name it and the functions that write the naming row. This test holds the list against
the code by reading the syntax tree of `backend/src`, `backend/migrations`, `scripts` and
`examples`, with no database:

1. every function that calls `put` or `promote_upload` on the blob store is listed under a kind,
   and every listed function exists;
2. every place a kind names is a place in `BLOB_OWNERS`, and every place in `BLOB_OWNERS` is named
   by a kind or is listed in `CITED_ONLY_PLACES` (a digest its caller already holds);
3. the function that writes the naming row exists and writes it: for an owner place it is a
   registered writer of that place (`OWNER_WRITERS`); for an edge it calls `record_edges`; and a
   kind that is not named by any place has a writer that releases the reference `put` took;
4. a kind named in the same transaction has a naming function in the file of each of its writers;
5. the two kinds that no query can see into, a rate-table cell-diff chunk and a score batch
   output, are listed and are named by an edge.

What this does not see: a transaction boundary. `named` says where the naming row commits; the
function that writes it is checked, the unit of work around it is read by hand at review. The
database tests hold the other half: an edge is written in its parent's transaction, a blob any
place names survives a count of zero, and the function holds an aged blob with a
count above zero that nothing names, and the run ends with `BLOB_GC_UNNAMED_BLOB`.
"""

from __future__ import annotations

import functools

import pytest
from backend.tests.test_blob_owner_writers import (
    _calls_including_nested,
    _takes_a_reference,
    _walk,
)

from app.platform.blobs import BLOB_KINDS, BLOB_OWNERS, CITED_ONLY_PLACES, OWNER_WRITERS, BlobKind

_WRITES = frozenset({"put", "promote_upload"})
_EDGE = "blob_edges.child_digest"
_PIN = "blob_pins.sha256"
_SAME = "same transaction"


@functools.cache
def _tree():  # type: ignore[no-untyped-def]
    """The parsed tree, once: `_walk` parses every source file."""
    return _walk()


def _found_writers() -> set[str]:
    """`file::function` of every function in the tree that puts or promotes a blob."""
    return {
        f"{rel}::{qualified}"
        for rel, functions in _tree().items()
        for qualified, fn in functions.items()
        if _takes_a_reference(fn) & _WRITES
    }


def _listed_writers(kinds: tuple[BlobKind, ...]) -> set[str]:
    return {writer for kind in kinds for writer in kind.writers}


def _function(location: str):  # type: ignore[no-untyped-def]
    rel, _, qualified = location.partition("::")
    return _tree().get(rel, {}).get(qualified)


def _problems(kinds: tuple[BlobKind, ...]) -> list[str]:
    problems: list[str] = []
    found, listed = _found_writers(), _listed_writers(kinds)
    problems += [f"{w} puts a blob and is under no kind" for w in sorted(found - listed)]
    problems += [
        f"{w} is listed and puts no blob (or does not exist)" for w in sorted(listed - found)
    ]

    owner_names = {owner.name for owner in BLOB_OWNERS}
    named = {place for kind in kinds for place in kind.named_by}
    problems += [
        f"a kind names {p}, which is not in BLOB_OWNERS" for p in sorted(named - owner_names)
    ]
    problems += [
        f"{p} is in BLOB_OWNERS, named by no kind and not listed as cited-only"
        for p in sorted(owner_names - named - set(CITED_ONLY_PLACES))
    ]
    problems += [
        f"{p} is both named by a kind and listed as cited-only"
        for p in sorted(named & set(CITED_ONLY_PLACES))
    ]

    registered = {
        f"{w.file}::{w.function}": place for place, ws in OWNER_WRITERS.items() for w in ws
    }
    for kind in kinds:
        where = f"kind {kind.kind!r}"
        for location in kind.named_in:
            fn = _function(location)
            if fn is None:
                problems.append(f"{where}: naming function {location} does not exist")
                continue
            for place in kind.named_by:
                if place == _EDGE:
                    if "record_edges" not in _calls_including_nested(fn):
                        problems.append(f"{where}: {location} never calls record_edges")
                elif place != _PIN and registered.get(location) is None:
                    problems.append(f"{where}: {location} is no registered writer of {place}")
        if not kind.named_by and kind.writers:
            for location in kind.writers:
                fn = _function(location)
                if fn is not None and "release" not in _calls_including_nested(fn):
                    problems.append(f"{where}: {location} holds a reference and never releases it")
        if kind.named == _SAME:
            named_files = {loc.partition("::")[0] for loc in kind.named_in}
            problems += [
                f"{where}: {w} has no naming function in its file"
                for w in kind.writers
                if w.partition("::")[0] not in named_files
            ]
    return problems


@pytest.mark.req("FR-420")
def test_every_kind_of_blob_the_platform_writes_is_named_by_a_place() -> None:
    assert _problems(BLOB_KINDS) == []


@pytest.mark.req("FR-420")
def test_a_writer_under_no_kind_is_reported() -> None:
    """The negative control: without the dislocation kind its writer is found and named."""
    without = tuple(k for k in BLOB_KINDS if k.kind != "dislocation movers (parquet)")
    assert any(
        "_dislocation_run.persist puts a blob and is under no kind" in p for p in _problems(without)
    )


@pytest.mark.req("FR-420")
def test_a_kind_whose_edge_is_never_recorded_is_reported() -> None:
    """The negative control for an edge: a chunk kind whose naming function is one that records no
    edge fails."""
    planted = tuple(
        BlobKind(
            kind.kind,
            kind.writers,
            kind.named_by,
            ("backend/src/app/platform/rate_tables.py::export_csv",),
            kind.named,
        )
        if kind.kind == "rate-table cell-diff chunk"
        else kind
        for kind in BLOB_KINDS
    )
    assert any("export_csv never calls record_edges" in p for p in _problems(planted))


@pytest.mark.req("FR-420")
@pytest.mark.parametrize("kind", ["rate-table cell-diff chunk", "score batch output (parquet)"])
def test_the_two_kinds_no_query_can_see_into_are_named_by_an_edge(kind: str) -> None:
    by_name = {k.kind: k for k in BLOB_KINDS}
    assert by_name[kind].named_by == (_EDGE,)
    assert by_name[kind].named_in


@pytest.mark.req("FR-420")
def test_the_census_reads_the_functions_it_names() -> None:
    """Positive control: the walker reaches the tree, so an empty problem list is not a walker
    that reaches nothing."""
    assert len(_found_writers()) >= 20
    assert _function("backend/src/app/platform/rate_tables.py::build_cells_artifact") is not None
