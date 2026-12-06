"""Two stored bundles with one content hash and different payloads each answer from their own
payload (`03` FR-243, ADR-2178). DB-backed; runs in the window the lead grants.

`resolved_payloads` is not hashed, so the fixture `clean-payload-changed.bundle.json` (the clean
fixture with one carried coefficient changed) has the clean fixture's content hash and passes
every load check. The two Rating Versions' rows record that one hash and their own payload
digests. One application (the slot holds one bundle) scores them through the scoring route in
both orders; each answer is that version's own payload's answer, the figures printed by
`load_bundle` on each fixture's bytes: 0.277157 and 0.306306.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from backend.tests.approved_rows import add_approved
from backend.tests.test_score import SCORE_URL, admin_headers, client, scoring_headers  # noqa: F401
from backend.tests.test_stored_bundle_revalidation import FIXTURES
from fastapi.testclient import TestClient

from app.db.models import RatingVersionRow
from app.db.session import Database
from model_schema import new_uuid7

#: Version -> (fixture, the answer `load_bundle` gives that fixture's payload for `QUOTE_INPUTS`).
VERSIONS = {
    "slot-digest-a": ("clean.bundle.json", Decimal("0.277157")),
    "slot-digest-b": ("clean-payload-changed.bundle.json", Decimal("0.306306")),
}
QUOTE_INPUTS = {"region": "A", "yoa": "2011", "region_x_yoa": "A:2011", "exposure_years": 1}


def run(coro: Any) -> Any:
    """The setup helpers drive the loop themselves, so this test is a plain function."""
    return asyncio.get_event_loop().run_until_complete(coro)


async def _stored(
    database: Database, blob_store: Any, workspace_id: UUID, slug: str, fixture: str
) -> None:
    """An approved version whose blob is `fixture` and whose row records that blob's digest."""
    payload = (FIXTURES / fixture).read_bytes()
    async with database.unit_of_work() as session:
        stored = await blob_store.put(session, payload, "application/json")
        await add_approved(
            session,
            RatingVersionRow(
                workspace_id=workspace_id,
                slug=slug,
                version=1,
                status="approved",
                dataset_version_id=uuid4(),
                model_ref="model:motor-freq-glm@1",
                created_by=new_uuid7(),
                bundle={
                    "content_hash": json.loads(payload)["content_hash"],
                    "bytes": len(payload),
                    "compiled_at": "2026-11-22T00:00:00+00:00",
                    "blob_sha256": stored.sha256,
                },
            ),
        )


def _quote_version(http: TestClient, headers: dict[str, str], slug: str) -> Decimal:
    body = {
        "purpose": "new_business",
        "quoted_at": "2026-08-30T09:00:00Z",
        "effective_date": "2026-09-01",
        "inputs": QUOTE_INPUTS,
        "options": {"rating_version_ref": f"rating_version:{slug}@1"},
    }
    response = http.post(SCORE_URL, json=body, headers=headers)
    assert response.status_code == 200, response.text
    return Decimal(str(response.json()["outputs"]["risk_out"]))


@pytest.mark.req("FR-243")
@pytest.mark.parametrize(
    "order",
    [
        ("slot-digest-a", "slot-digest-b", "slot-digest-a"),
        ("slot-digest-b", "slot-digest-a", "slot-digest-b"),
    ],
)
def test_two_stored_bundles_with_one_content_hash_each_answer_from_their_own_payload(
    client: TestClient,  # noqa: F811
    scoring_headers: dict[str, str],  # noqa: F811
    database: Database,
    blob_store: Any,
    workspace_id: UUID,
    order: tuple[str, str, str],
) -> None:
    fixtures = {slug: fixture for slug, (fixture, _) in VERSIONS.items()}
    hashes = {json.loads((FIXTURES / f).read_bytes())["content_hash"] for f in fixtures.values()}
    assert len(hashes) == 1, "the two payloads share one content hash"
    for slug, fixture in fixtures.items():
        run(_stored(database, blob_store, workspace_id, slug, fixture))
    for slug in order:
        assert _quote_version(client, scoring_headers, slug) == VERSIONS[slug][1], slug
