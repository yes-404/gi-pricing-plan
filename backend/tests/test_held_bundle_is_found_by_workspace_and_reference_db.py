"""The memo's key against PostgreSQL (`03` FR-243, NFR-497).

One workspace's entry is filled through the scoring seam with its row read patched and a
stand-in source, as in `test_held_bundle_is_found_by_workspace_and_reference.py`. The other
workspace's row read is the real one, on a real session, and raises for a real reason: a
terminated backend, or a `statement_timeout` while a table lock is held. Each test prints the
class of what the read raised.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from backend.tests.test_bundle_slot import _compiled
from backend.tests.test_held_bundle_is_found_by_workspace_and_reference import (
    DIGEST_A,
    HASH_A,
    REF,
    _Blobs,
    _Database,
    _outcome,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import score
from app.db.session import Database
from app.platform.bundle_slot import BundleSlot


def _seed_a(
    monkeypatch: pytest.MonkeyPatch, a: UUID
) -> tuple[Any, list[BaseException], list[BaseException]]:
    """Patch the row read so workspace `a`'s row reads as stored and every other workspace's read
    is the real one. Return its bundle, a list its later failures are taken from, and a list of
    what the real row read raised (recorded, then raised on unchanged)."""
    real = score.rating_versions_service.resolve_rating_version_ref
    held = _compiled(HASH_A)
    a_fails: list[BaseException] = []
    raised: list[BaseException] = []

    async def resolved(session: AsyncSession, *, workspace_id: UUID, ref: Any) -> Any:
        if workspace_id != a:
            try:
                return await real(session, workspace_id=workspace_id, ref=ref)
            except Exception as exc:
                raised.append(exc)
                raise
        if a_fails:
            raise a_fails[0]

        return SimpleNamespace(bundle={"content_hash": HASH_A, "blob_sha256": DIGEST_A})

    async def loaded(_payload: object, **_k: Any) -> Any:
        return held

    async def hydrated(_bundle: object, **_k: Any) -> Any:
        return held

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", resolved)
    monkeypatch.setattr(score, "to_ref", lambda row: row)
    monkeypatch.setattr(score, "load_stored_bundle", loaded)
    monkeypatch.setattr(score, "hydrate", hydrated)
    return held, a_fails, raised


async def _read(source: Any, database: Any, slot: BundleSlot, ws: UUID) -> Any:
    return await score._compiled_held_for(
        source, _Blobs(), slot, database=database, workspace_id=ws, ref=REF
    )


async def _read_a(slot: BundleSlot, a: UUID) -> Any:
    """The patched workspace's read, through the stand-in source: its row is patched."""
    return await _read(_Database(), _Database(), slot, a)


def _report(case: str, raised: list[BaseException]) -> None:
    """Print the class of what the real row read raised, and of each cause under it."""
    if not raised:
        print(f"READ-RAISED {case}: nothing (the row read did not raise)")
        return
    chain: list[str] = []
    link: BaseException | None = raised[0]
    while link is not None and len(chain) < 10:
        chain.append(type(link).__module__ + "." + type(link).__qualname__)
        link = getattr(link, "orig", None) or link.__cause__
    print(f"READ-RAISED {case}: {' <- '.join(chain)}")


@pytest.mark.req("NFR-497")
async def test_a_terminated_read_uses_the_reading_workspaces_key(
    database: Database, workspace_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = uuid4(), workspace_id
    held, a_fails, raised = _seed_a(monkeypatch, a)
    slot = BundleSlot()
    assert await _read_a(slot, a) == (held, DIGEST_A)

    async with database.session() as session_b, database.session() as other:
        pid = (await session_b.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        other_pid = (await other.execute(text("SELECT pg_backend_pid()"))).scalar_one()
        assert other_pid != pid, (
            "setup: the terminating session holds the connection that is read on"
        )
        terminated = (
            await other.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        ).scalar_one()
        assert terminated is True
        answered = await _outcome(_read(session_b, database, slot, b))

    _report("terminated", raised)
    assert raised, "the row read did not reach the database's failure"
    assert answered is raised[0], (
        f"the lookup did not use the reading workspace's key: {answered!r}"
    )
    a_fails.append(answered)
    assert await _read_a(slot, a) == (held, DIGEST_A)


@pytest.mark.req("NFR-497")
async def test_a_cancelled_read_uses_the_reading_workspaces_key(
    database: Database, workspace_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = uuid4(), workspace_id
    held, a_fails, raised = _seed_a(monkeypatch, a)
    slot = BundleSlot()
    assert await _read_a(slot, a) == (held, DIGEST_A)

    async with database.session() as locker, database.session() as session_b:
        try:
            await locker.execute(text("LOCK TABLE rating_versions IN ACCESS EXCLUSIVE MODE"))
            await session_b.execute(text("SET LOCAL statement_timeout = '300ms'"))
            answered = await _outcome(_read(session_b, database, slot, b))
        finally:
            await session_b.rollback()
            await locker.rollback()

    _report("statement_timeout", raised)
    assert raised, "the row read did not reach the database's failure"
    assert answered is raised[0], (
        f"the lookup did not use the reading workspace's key: {answered!r}"
    )
    a_fails.append(answered)
    assert await _read_a(slot, a) == (held, DIGEST_A)
