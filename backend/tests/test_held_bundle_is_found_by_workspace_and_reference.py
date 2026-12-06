"""The held bundle is found by workspace, reference and payload pair (`03` FR-243, NFR-497).

Database-free. Each test fills the slot through the scoring seam (`score._compiled_held_for`
with the row read, the stored-bundle load and the hydration patched), never through the slot's
own methods, so a test states what a reader is answered rather than how the slot is keyed.

Each lookup uses the reading workspace's key: (workspace, reference) for the memo, and
(workspace, content hash, payload digest) for the entry and for the refusal record.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from backend.tests.test_bundle_slot import _compiled
from backend.tests.test_bundle_slot import _ref as _slot_ref
from sqlalchemy import exc as sa_exc

from app.api import score
from app.platform import bundle_hydration
from app.platform.bundle_slot import BundleSlot

HASH_A = "sha256:" + "a" * 64
HASH_B = "sha256:" + "b" * 64
DIGEST_A = "c" * 64
DIGEST_B = "d" * 64
REF = _slot_ref(1)


class _Database:
    @asynccontextmanager
    async def unit_of_work(self) -> AsyncIterator[object]:
        yield object()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Any]:
        class _Session:
            async def get(self, *_a: object) -> object:
                return object()

        yield _Session()


class _Blobs:
    async def read(self, _ref: object) -> bytes:
        return b""


#: The row-read exceptions the degraded branch catches, raw and as SQLAlchemy wraps them.
_FAILED_READS: dict[str, BaseException] = {
    "raise": ConnectionError("the row read failed"),
    "terminated": asyncpg.exceptions.AdminShutdownError(
        "terminating connection due to administrator command"
    ),
    "terminated_wrapped": sa_exc.DBAPIError(
        "SELECT", None, asyncpg.exceptions.AdminShutdownError("terminated")
    ),
    "connection_gone_wrapped": sa_exc.InterfaceError(
        "SELECT", None, asyncpg.exceptions.ConnectionDoesNotExistError("closed")
    ),
    "statement_timeout": asyncpg.exceptions.QueryCanceledError(
        "canceling statement due to statement timeout"
    ),
    "statement_timeout_wrapped": sa_exc.OperationalError(
        "SELECT", None, asyncpg.exceptions.QueryCanceledError("statement timeout")
    ),
}


class _Workspaces:
    """Two workspaces' rows, loads and hydrations, each answered by the `workspace_id` asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, same_pair: bool = False) -> None:
        self.a, self.b = uuid4(), uuid4()
        self.held = {self.a: _compiled(HASH_A), self.b: _compiled(HASH_A if same_pair else HASH_B)}
        digest_b = DIGEST_A if same_pair else DIGEST_B
        self.rows: dict[UUID, dict[str, str] | BaseException] = {
            self.a: {"content_hash": HASH_A, "blob_sha256": DIGEST_A},
            self.b: {"content_hash": self.held[self.b].content_hash, "blob_sha256": digest_b},
        }

        async def resolved(_session: object, *, workspace_id: UUID, ref: object) -> Any:
            row = self.rows[workspace_id]
            if isinstance(row, BaseException):
                raise row
            return SimpleNamespace(bundle=row)

        async def loaded(_payload: object, **k: Any) -> Any:
            return SimpleNamespace(content_hash=self.held[k["workspace_id"]].content_hash)

        async def hydrated(_bundle: object, **k: Any) -> Any:
            return self.held[k["workspace_id"]]

        monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", resolved)
        monkeypatch.setattr(score, "to_ref", lambda row: row)
        monkeypatch.setattr(score, "load_stored_bundle", loaded)
        monkeypatch.setattr(score, "hydrate", hydrated)

    async def read(self, slot: BundleSlot, workspace_id: UUID) -> Any:
        return await score._compiled_held_for(
            _Database(),  # type: ignore[arg-type]
            _Blobs(),  # type: ignore[arg-type]
            slot,
            database=_Database(),  # type: ignore[arg-type]
            workspace_id=workspace_id,
            ref=REF,
        )


async def _outcome(call: Awaitable[Any]) -> Any:
    """What `call` returned, or what it raised."""
    try:
        return await call
    except Exception as exc:
        return exc


@pytest.mark.req("NFR-497")
@pytest.mark.parametrize("failure", sorted(_FAILED_READS))
async def test_the_memo_is_keyed_by_the_reading_workspace(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _Workspaces(monkeypatch)
    slot = BundleSlot()
    assert await ws.read(slot, ws.a) == (ws.held[ws.a], DIGEST_A)
    ws.rows[ws.b] = _FAILED_READS[failure]

    answered = await _outcome(ws.read(slot, ws.b))

    assert answered is _FAILED_READS[failure], (
        f"the lookup did not use the reading workspace's key: {answered!r}"
    )


@pytest.mark.req("NFR-497")
@pytest.mark.parametrize("failure", sorted(_FAILED_READS))
async def test_the_degraded_read_uses_the_entry_key(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _Workspaces(monkeypatch)
    slot = BundleSlot()
    await ws.read(slot, ws.a)
    ws.rows[ws.b] = _FAILED_READS[failure]
    await _outcome(ws.read(slot, ws.b))
    ws.rows[ws.a] = _FAILED_READS[failure]

    assert await ws.read(slot, ws.a) == (ws.held[ws.a], DIGEST_A)


@pytest.mark.req("FR-243")
async def test_the_entry_key_carries_the_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _Workspaces(monkeypatch, same_pair=True)
    slot = BundleSlot(capacity=2)
    await ws.read(slot, ws.a)

    served, digest = await ws.read(slot, ws.b)

    assert served is ws.held[ws.b], "the entry was not keyed by workspace"
    assert digest == DIGEST_A


@pytest.mark.req("FR-243")
async def test_a_refusal_evicts_by_the_entry_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _Workspaces(monkeypatch, same_pair=True)
    slot = BundleSlot(capacity=2)
    await ws.read(slot, ws.a)
    await ws.read(slot, ws.b)

    async def recorded(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr(bundle_hydration.audit, "record", recorded)
    await bundle_hydration._record_refusal(
        slot,
        _Database(),  # type: ignore[arg-type]
        workspace_id=ws.b,
        ref=REF,
        content_hash=HASH_A,
        refusal="refused",
        acting=None,
        requester=None,
        payload_sha256=DIGEST_A,
    )
    ws.rows[ws.a] = ConnectionError("the row read failed")

    answered = await _outcome(ws.read(slot, ws.a))

    assert answered == (ws.held[ws.a], DIGEST_A), (
        f"the entry was not keyed by workspace: {answered!r}"
    )


class _ScoredError(Exception):
    """Raised by the patched `score_one`, carrying the bundle it was handed."""

    def __init__(self, compiled: object) -> None:
        super().__init__(compiled)
        self.compiled = compiled


@pytest.mark.req("NFR-497")
async def test_compare_uses_the_reading_workspaces_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _Workspaces(monkeypatch)
    slot = BundleSlot()
    await ws.read(slot, ws.a)
    failed = ConnectionError("the row read failed")
    ws.rows[ws.b] = failed

    async def scored(compiled: object, *_a: object, **_k: object) -> None:
        raise _ScoredError(compiled)

    monkeypatch.setattr(score, "score_one", scored)
    context = SimpleNamespace(purpose="new_business", model_copy=lambda **_k: None)
    body = SimpleNamespace(base=REF, comparison=REF, context=context)
    caller = SimpleNamespace(workspace_id=ws.b, principal=None)

    answered = await _outcome(
        score.score_compare(body, caller, _Database(), _Blobs(), slot)  # type: ignore[arg-type]
    )

    assert answered is failed, f"the lookup did not use the reading workspace's key: {answered!r}"


@pytest.mark.req("NFR-497")
async def test_shadow_scoring_uses_the_reading_workspaces_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _Workspaces(monkeypatch)
    slot = BundleSlot()
    await ws.read(slot, ws.a)
    ws.rows[ws.b] = ConnectionError("the row read failed")
    recorded: list[object] = []

    async def scored(compiled: object, *_a: object, **_k: object) -> object:
        return compiled

    async def record(*_a: object, candidate: object, **_k: object) -> None:
        recorded.append(candidate)

    monkeypatch.setattr(score, "score_one", scored)
    monkeypatch.setattr(score.shadow_service, "record_result", record)
    ctx = SimpleNamespace(options=None, model_copy=lambda **_k: None)

    await score._shadow_score(
        _Database(),  # type: ignore[arg-type]
        _Blobs(),  # type: ignore[arg-type]
        slot,
        ws.b,
        "prod",
        ctx,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,
        REF,
    )

    assert recorded == [], f"the lookup did not use the reading workspace's key: {recorded!r}"


@pytest.mark.req("NFR-498")
async def test_the_refusal_record_key_carries_the_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slot = BundleSlot()
    a, b = uuid4(), uuid4()
    written: list[UUID] = []

    async def recorded(_session: object, *, workspace_id: UUID, **_k: object) -> None:
        written.append(workspace_id)

    monkeypatch.setattr(bundle_hydration.audit, "record", recorded)
    for workspace_id in (a, b):
        await bundle_hydration._record_refusal(
            slot,
            _Database(),  # type: ignore[arg-type]
            workspace_id=workspace_id,
            ref=REF,
            content_hash=HASH_A,
            refusal="refused",
            acting=None,
            requester=None,
            payload_sha256=DIGEST_A,
        )

    assert written == [a, b], f"the refusal record was not keyed by workspace: {written!r}"
