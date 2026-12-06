"""A stored row whose record does not validate is refused, never answered by a held bundle (`03`
FR-243, NFR-497).

Database-free: the row, the session and the blob store are fakes, and the slot already holds a
bundle for the ref under another hash, which is what a held answer would be.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from backend.tests.test_bundle_slot import _compiled
from backend.tests.test_bundle_slot import _ref as _slot_ref

from app.api import score
from app.errors import PlatformError
from app.platform import bundle_hydration
from app.platform.bundle_hydration import REFUSAL_ACTION
from app.platform.bundle_slot import BundleSlot

FIXTURE = "chained-parent-carried.bundle.json"
HELD_HASH = "sha256:" + "0" * 64
HELD_DIGEST = "e" * 64


def _extra_field_under_ancestry(raw: dict[str, Any]) -> None:
    raw["grouping_ancestry"] = [
        {"grouping": "grouping:fine@1", "ancestors": ["grouping:coarse@1"], "level": 2}
    ]


def _wrong_type(raw: dict[str, Any]) -> None:
    raw["pins"] = "not an object"


def _missing_required_key(raw: dict[str, Any]) -> None:
    del raw["graph"]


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


@pytest.mark.req("FR-243")
@pytest.mark.req("NFR-497")
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malform",
    [_extra_field_under_ancestry, _wrong_type, _missing_required_key],
    ids=["extra_field", "wrong_type", "missing_key"],
)
async def test_a_row_whose_record_does_not_validate_is_refused_never_answered_by_a_held_bundle(
    malform: Callable[[dict[str, Any]], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[dict[str, Any]] = []

    async def record(_session: object, **fields: Any) -> None:
        events.append(fields)

    monkeypatch.setattr(bundle_hydration.audit, "record", record)
    from backend.tests.test_stored_bundle_revalidation import FIXTURES

    raw = json.loads((FIXTURES / FIXTURE).read_text())
    malform(raw)
    payload = json.dumps(raw).encode()
    digest = hashlib.sha256(payload).hexdigest()

    async def resolved(*_a: object, **_k: object) -> SimpleNamespace:
        return SimpleNamespace(bundle={"content_hash": HELD_HASH[:-1] + "1", "blob_sha256": digest})

    class _Blobs:
        async def read(self, _ref: object) -> bytes:
            return payload

    monkeypatch.setattr(score.rating_versions_service, "resolve_rating_version_ref", resolved)
    monkeypatch.setattr(score, "to_ref", lambda row: row)
    ref = _slot_ref(1)
    slot, workspace = BundleSlot(), uuid4()
    slot.put(workspace, ref, _compiled(HELD_HASH), HELD_DIGEST)
    assert slot.held_for(workspace, ref) == (HELD_HASH, HELD_DIGEST)

    with pytest.raises(PlatformError) as refused:
        await score._compiled_held_for(
            _Database(),  # type: ignore[arg-type]
            _Blobs(),  # type: ignore[arg-type]
            slot,
            database=_Database(),  # type: ignore[arg-type]
            workspace_id=workspace,
            ref=ref,
        )
    assert (refused.value.code, refused.value.status_code) == (
        "STORED_ARTIFACT_PAYLOAD_INVALID",
        409,
    )
    assert [(e["action"], e["after"].get("payload_sha256")) for e in events] == [
        (REFUSAL_ACTION, digest)
    ]
