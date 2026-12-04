"""FR-420, #1901 — the release guard counts the places whose writers take a reference.

`release` reaches zero while an owner place still names the blob only if some writer made that
owner without taking a reference. A place whose writers take no reference by design (a digest the
payload cites: `OWNER_WRITERS` says "read by the function" or "written once by its migration")
is kept by the collector's function reading it, so the guard must not count it: a release of a
blob such a place cites is not a breach.

No database: a stand-in session answers the decrement and the owner count from the SQL it is given.
"""

from __future__ import annotations

import pytest

from app.platform import blobs
from app.platform.blobs import BLOB_OWNERS, OWNER_WRITERS, BlobOwner, OwnerWriter

#: The `takes` values of a writer that takes no reference for the place it writes.
_NO_REFERENCE_TAKES = frozenset({"read by the function", "written once by its migration"})

_DIGEST = "ab" * 32


def _no_reference_places() -> list[str]:
    """The places every one of whose writers takes no reference, from `OWNER_WRITERS`."""
    return sorted(
        name
        for name, writers in OWNER_WRITERS.items()
        if writers and all(writer.takes in _NO_REFERENCE_TAKES for writer in writers)
    )


class _Result:
    def __init__(self, *, first: tuple[int] | None = None, scalar: int = 0) -> None:
        self._first = first
        self._scalar = scalar

    def first(self) -> tuple[int] | None:
        return self._first

    def scalar_one(self) -> int:
        return self._scalar


class _Session:
    """A decrement that reaches 0, and an owner count that is 1 only if the SQL it is given reads
    a place whose writers take no reference (the digest is named there and nowhere else)."""

    def __init__(self) -> None:
        self.owner_sql: list[str] = []

    async def execute(self, statement: object, params: object = None) -> _Result:
        sql = str(statement)
        if "count(*)" in sql:
            self.owner_sql.append(sql)
            by_name = {owner.name: owner.digests for owner in BLOB_OWNERS}
            reads = [name for name in _no_reference_places() if by_name[name] in sql]
            return _Result(scalar=1 if reads else 0)
        return _Result(first=(0,))

    async def flush(self) -> None:
        return None


@pytest.mark.req("FR-420")
async def test_a_blob_cited_only_by_a_no_reference_place_is_released_to_zero() -> None:
    """A draft's table cited as a model spec's evidence blob names the digest at a place no
    writer takes a reference for. Releasing the draft's own reference must reach 0, not raise."""
    assert _no_reference_places(), "the stand-in reads nothing: the list of such places is empty"
    session = _Session()
    count = await blobs.release(session, _DIGEST)  # type: ignore[arg-type]
    assert count == 0
    assert session.owner_sql, "the guard did not count owners"


def _misclassified(
    owners: tuple[BlobOwner, ...], writers: dict[str, tuple[OwnerWriter, ...]]
) -> list[str]:
    """Places whose `takes_reference` flag disagrees with their writers: a place with a writer that
    takes a reference and is left out of the guard's list, or a place no writer takes a reference
    for that is in it."""
    bad = []
    for owner in owners:
        takes = any(w.takes not in _NO_REFERENCE_TAKES for w in writers.get(owner.name, ()))
        if owner.takes_reference != takes:
            bad.append(owner.name)
    return sorted(bad)


@pytest.mark.req("FR-420")
def test_a_place_added_only_to_the_no_reference_list_does_not_change_the_guard_count() -> None:
    """The two lists are held apart. A place flagged as taking no reference is read by the
    collector's keep-set and not by the release guard."""
    planted = BlobOwner("zz.cited", "SELECT sha256 FROM zz_cited", takes_reference=False)
    owners = (*BLOB_OWNERS, planted)
    assert blobs.reference_owner_rows_sql(owners) == blobs.reference_owner_rows_sql()
    assert "zz_cited" not in blobs.reference_owner_rows_sql(owners)
    unnamed = blobs.render_gc_function_statements(owners)[0]
    assert "zz_cited" in unnamed


@pytest.mark.req("FR-420")
def test_a_place_that_takes_a_reference_changes_the_guard_count() -> None:
    """Positive control for the test above: with its flag on, the place is in the guard's SQL."""
    planted = BlobOwner("zz.held", "SELECT sha256 FROM zz_held")
    assert "zz_held" in blobs.reference_owner_rows_sql((*BLOB_OWNERS, planted))


@pytest.mark.req("FR-420")
def test_every_place_with_a_reference_taking_writer_is_in_the_guard_list() -> None:
    assert _misclassified(BLOB_OWNERS, OWNER_WRITERS) == []
    assert set(_no_reference_places()) == {
        owner.name for owner in BLOB_OWNERS if not owner.takes_reference
    }


@pytest.mark.req("FR-420")
def test_the_census_reports_a_place_left_out_of_the_guard_that_a_writer_takes_a_reference_for() -> (
    None
):
    left_out = BlobOwner("zz.left_out", "SELECT sha256 FROM zz_left_out", takes_reference=False)
    writers = {"zz.left_out": (OwnerWriter("zz.py", "write", "put"),)}
    assert _misclassified((left_out,), writers) == ["zz.left_out"]
    kept = BlobOwner("zz.cited", "SELECT sha256 FROM zz_cited")
    cited = {"zz.cited": (OwnerWriter("zz.py", "write", "read by the function", reason="x"),)}
    assert _misclassified((kept,), cited) == ["zz.cited"]
    ok = BlobOwner("zz.ok", "SELECT sha256 FROM zz_ok")
    assert _misclassified((ok,), {"zz.ok": (OwnerWriter("zz.py", "write", "retain"),)}) == []
