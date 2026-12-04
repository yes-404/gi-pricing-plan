"""The held bundle answers only when the row could not be read (`03` FR-243, NFR-497).

Database-free. The slot holds a bundle for the ref under one pair. The version's row read is
patched: a failure of that read serves the held bundle; once the row is in hand, a held bundle
of another pair never answers, whatever else fails.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from backend.tests.test_bundle_slot import _compiled
from backend.tests.test_bundle_slot import _ref as _slot_ref
from sqlalchemy.exc import OperationalError

from app.api import score
from app.errors import PlatformError
from app.platform import bundle_hydration
from app.platform.bundle_slot import BundleSlot

HELD_HASH = "sha256:" + "0" * 64
HELD_DIGEST = "e" * 64
NEW_HASH = "sha256:" + "1" * 64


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


def _held_slot() -> tuple[BundleSlot, Any]:
    ref, slot = _slot_ref(1), BundleSlot()
    held = _compiled(HELD_HASH)
    slot.put(ref, held, HELD_DIGEST)
    return slot, held


def _row(monkeypatch: pytest.MonkeyPatch, *, content_hash: str, digest: str) -> None:
    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle={"content_hash": content_hash, "blob_sha256": digest})

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", resolved)
    monkeypatch.setattr(score, "to_ref", lambda row: row)


class _Blobs:
    def __init__(self, payload: bytes | Exception) -> None:
        self.payload = payload

    async def read(self, _ref: object) -> bytes:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


async def _held_for(slot: BundleSlot, blobs: _Blobs) -> tuple[Any, str]:
    return await score._compiled_held_for(
        _Database(),  # type: ignore[arg-type]
        blobs,  # type: ignore[arg-type]
        slot,
        database=_Database(),  # type: ignore[arg-type]
        workspace_id=uuid4(),
        ref=_slot_ref(1),
    )


_OUTAGES = {
    "port_closed": ConnectionRefusedError("the metadata store refused the connection"),
    "closed_during_startup": asyncpg.exceptions.ConnectionDoesNotExistError(),
    "starting_up": asyncpg.exceptions.CannotConnectNowError(),
    "too_many_connections": asyncpg.exceptions.TooManyConnectionsError(),
    "shutting_down": asyncpg.exceptions.AdminShutdownError(),
}


@pytest.mark.req("NFR-497")
@pytest.mark.asyncio
@pytest.mark.parametrize("outage", sorted(_OUTAGES))
async def test_a_row_that_cannot_be_read_is_answered_by_the_held_bundle(
    outage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down(*_a: object, **_k: object) -> None:
        raise _OUTAGES[outage]

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", down)
    slot, held = _held_slot()
    assert await _held_for(slot, _Blobs(b"")) == (held, HELD_DIGEST)


@pytest.mark.req("NFR-497")
@pytest.mark.asyncio
async def test_a_version_the_store_says_is_not_compiled_is_refused_not_answered_by_the_held_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def uncompiled(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle={})

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", uncompiled)
    slot, _ = _held_slot()
    with pytest.raises(PlatformError) as refused:
        await _held_for(slot, _Blobs(b""))
    assert refused.value.code == "BUNDLE_COMPILE_FAILED"


@pytest.mark.req("NFR-497")
@pytest.mark.asyncio
async def test_a_decided_answer_at_the_row_read_is_refused_not_answered_by_the_held_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def missing(*_a: object, **_k: object) -> None:
        raise PlatformError("NOT_FOUND", "Not found", 404, "No such Rating Version.")

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", missing)
    slot, _ = _held_slot()
    assert slot.held_for(_slot_ref(1)) is not None
    with pytest.raises(PlatformError) as refused:
        await _held_for(slot, _Blobs(b""))
    assert (refused.value.code, refused.value.status_code) == ("NOT_FOUND", 404)


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [ConnectionError("down"), TimeoutError("slow"), OSError("io")])
async def test_unreadable_bytes_of_a_row_that_names_another_pair_are_refused(
    failure: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    _row(monkeypatch, content_hash=NEW_HASH, digest="f" * 64)
    slot, _ = _held_slot()
    with pytest.raises(PlatformError) as refused:
        await _held_for(slot, _Blobs(failure))
    assert (refused.value.code, refused.value.status_code) == ("BLOB_NOT_FOUND", 404)


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_refusal_whose_event_cannot_be_written_is_raised_not_answered_by_the_held_bundle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = b"bytes that are not the digest the row records"
    _row(monkeypatch, content_hash=NEW_HASH, digest="f" * 64)
    assert hashlib.sha256(payload).hexdigest() != "f" * 64

    async def unwritable(*_a: object, **_k: object) -> None:
        raise OperationalError("insert", {}, Exception("the database is read-only"))

    monkeypatch.setattr(bundle_hydration.audit, "record", unwritable)
    slot, _ = _held_slot()
    with pytest.raises(OperationalError):
        await _held_for(slot, _Blobs(payload))


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_an_unexpected_error_after_the_row_is_read_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _row(monkeypatch, content_hash=NEW_HASH, digest="f" * 64)

    async def broken(*_a: object, **_k: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(score, "load_stored_bundle", broken)
    slot, _ = _held_slot()
    with pytest.raises(RuntimeError):
        await _held_for(slot, _Blobs(b"bytes"))


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_row_that_names_the_held_pair_is_answered_without_reading_the_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _row(monkeypatch, content_hash=HELD_HASH, digest=HELD_DIGEST)
    slot, held = _held_slot()
    assert await _held_for(slot, _Blobs(RuntimeError("must not be read"))) == (held, HELD_DIGEST)


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_an_absent_object_of_a_row_that_names_another_pair_is_refused_not_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _row(monkeypatch, content_hash=NEW_HASH, digest="f" * 64)
    absent = PlatformError("BLOB_NOT_FOUND", "Blob not found", 404, "No object stored.")
    slot, _ = _held_slot()
    with pytest.raises(PlatformError) as refused:
        await _held_for(slot, _Blobs(absent))
    assert (refused.value.code, refused.value.status_code) == ("BLOB_NOT_FOUND", 404)


# Metadata of a shape the row never holds: not an object, or a hash that is not a non-empty string.
_MALFORMED_METADATA: dict[str, object] = {
    "string": "a string",
    "number": 5,
    "true": True,
    "list": [1, 2],
    "content_hash_number": {"content_hash": 5, "blob_sha256": "d" * 64},
    "content_hash_empty": {"content_hash": "", "blob_sha256": "d" * 64},
    "content_hash_list": {"content_hash": ["x"], "blob_sha256": "d" * 64},
    "blob_sha256_number": {"content_hash": "sha256:" + "1" * 64, "blob_sha256": 5},
    "blob_sha256_empty": {"content_hash": "sha256:" + "1" * 64, "blob_sha256": ""},
    "blob_sha256_list": {"content_hash": "sha256:" + "1" * 64, "blob_sha256": ["x"]},
}


@pytest.mark.req("FR-243")
@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", _MALFORMED_METADATA.values(), ids=_MALFORMED_METADATA)
async def test_row_metadata_of_a_shape_the_row_never_holds_is_refused_not_held(
    metadata: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle=metadata)

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", resolved)
    slot, _ = _held_slot()
    with pytest.raises(PlatformError) as refused:
        await _held_for(slot, _Blobs(b""))
    assert (refused.value.code, refused.value.status_code) == ("BUNDLE_COMPILE_FAILED", 409)


@pytest.mark.req("NFR-499")
@pytest.mark.asyncio
async def test_a_refused_byte_read_is_logged_at_error_with_the_ref_and_the_class_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _row(monkeypatch, content_hash=NEW_HASH, digest="f" * 64)
    slot, _ = _held_slot()
    with caplog.at_level("DEBUG", logger="app.api.score"), pytest.raises(PlatformError):
        await _held_for(slot, _Blobs(ConnectionError("secret-value-42")))
    records = [r for r in caplog.records if r.name == "app.api.score"]
    assert [(r.levelname, r.rating_version_ref, r.error_class) for r in records] == [  # type: ignore[attr-defined]
        ("ERROR", str(_slot_ref(1)), "ConnectionError")
    ]
    assert_no_exception_text(records, "secret-value-42")


def assert_no_exception_text(records: list[logging.LogRecord], text: str) -> None:
    """No part of any record carries the exception's text: not the message, not its args, and
    not any attribute, `extra` fields included."""
    assert records
    for record in records:
        assert text not in record.getMessage()
        for name, value in record.__dict__.items():
            assert text not in repr(value), name
