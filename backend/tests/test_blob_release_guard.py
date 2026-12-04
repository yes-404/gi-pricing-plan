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
from app.platform.blobs import BLOB_OWNERS, OWNER_WRITERS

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
