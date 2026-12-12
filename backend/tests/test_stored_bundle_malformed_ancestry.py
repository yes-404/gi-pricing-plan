"""A stored Bundle whose ancestry record is malformed is refused at load with its code (`03`
FR-239, FR-243, NFR-499), never an uncoded 500.

DB-backed (the stored version, its blob and the audit chain are real); runs in the window the
lead grants. The record is hand-made malformed AND its content hash is computed over it, so the
bytes pass the load's hash check (the hash covers the record, FR-239 as amended 2026-11-24) and
reach `_grouping_ancestry`, whose refusal is a `CodedError` that `hydrate` turns into the
`RATING_VERSION_UNPINNED` 409 with one `rating_version.load_refused` event.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from backend.tests.test_stored_bundle_revalidation import (
    FIXTURES,
    REFUSAL_STATUS,
    refusal_events,
    stored_version_bytes,
)

from app.api.score import _compiled_for
from app.db.session import Database
from app.errors import PlatformError
from app.platform.bundle_slot import BundleSlot
from model_schema import ArtifactRef
from model_schema.rating import GroupingAncestry
from pricing_core.rating.compile import Bundle, bundle_hash

CODE = "RATING_VERSION_UNPINNED"
FIXTURE = "chained-parent-carried.bundle.json"


def _malformed_bundle_bytes() -> tuple[bytes, str]:
    """The fixture's bytes with a record naming an ancestor the bundle does not carry, and the
    content hash recomputed over that record."""
    raw = json.loads((FIXTURES / FIXTURE).read_text())
    record = (GroupingAncestry(grouping="grouping:fine@1", ancestors=("grouping:absent@1",)),)
    raw["grouping_ancestry"] = [
        {"grouping": r.grouping, "ancestors": list(r.ancestors)} for r in record
    ]
    bundle = Bundle.model_validate(raw)
    raw["content_hash"] = bundle_hash(bundle.graph, bundle.pins, bundle.purpose_graphs, record)
    return json.dumps(raw).encode(), raw["content_hash"]


@pytest.mark.req("FR-239")
@pytest.mark.req("FR-243")
@pytest.mark.asyncio
async def test_a_stored_bundle_with_a_malformed_ancestry_record_is_refused_with_its_code(
    database: Database, blob_store: Any, workspace_id: UUID
) -> None:
    payload, content_hash = _malformed_bundle_bytes()
    ref_str, _ = await stored_version_bytes(database, blob_store, workspace_id, payload)
    with pytest.raises(PlatformError) as refused:
        await _compiled_for(
            database,
            blob_store,
            BundleSlot(),
            database=database,
            workspace_id=workspace_id,
            ref=ArtifactRef.parse(ref_str),
        )
    assert (refused.value.code, refused.value.status_code) == (CODE, REFUSAL_STATUS)
    events = await refusal_events(database, workspace_id)
    assert len(events) == 1, [e.action for e in events]
    assert events[0].entity_ref == ref_str
    assert (events[0].after or {}).get("bundle_hash") == content_hash
