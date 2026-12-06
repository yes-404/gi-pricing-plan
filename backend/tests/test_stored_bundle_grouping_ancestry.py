"""A Rating Version stored before the Bundle recorded a Grouping's ancestors prices as it did
(`03` FR-239, `02` FR-109 (3), ADR-2161). DB-backed; runs in the window the lead grants.

The fixture `chained-parent-carried.bundle.json` is the Bundle that `compile_bundle` gives on
`origin/main` (`21436fe2`) for two GLMs: A on the chained Grouping `region` (`map_to_default`,
parent `fine`), B on `fine` itself. Its `resolved_payloads` carry `fine` for B, so a Bundle that
read its ancestors from the Groupings it carries would take `fine` for A's ancestor too. The
quote below was scored on `21436fe2` from this fixture's own bytes (the generator's command
and output are in the commit that added the fixture), and the price is that figure.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from backend.tests.test_stored_bundle_revalidation import stored_version

from app.api.score import _fetch_bundle
from app.db.session import Database
from app.platform.bundle_slot import BundleSlot
from model_schema import ArtifactRef
from pricing_core.rating.runtime import MODEL_CALL_ERROR_KEY

FIXTURE = "chained-parent-carried.bundle.json"
#: `region` is a source level of the parent `fine` that `region` does not map: the declared
#: default level's price.
QUOTE = {"driver_age": 45, "region": "N1x", "region_fine": "N1x", "exposure_years": 1.0}
#: `risk` and `risk_b` as printed when the fixture was scored on `21436fe2`.
PRICED_ON_MAIN = {"risk": 0.0881185700214395, "risk_b": 0.0800000013929557}


@pytest.mark.req("FR-109")
@pytest.mark.req("FR-239")
@pytest.mark.asyncio
async def test_a_bundle_stored_before_the_record_prices_the_figure_it_was_scored_at(
    database: Database, blob_store: Any, workspace_id: UUID
) -> None:
    ref, _ = await stored_version(database, blob_store, workspace_id, FIXTURE)
    compiled = await _fetch_bundle(
        database,
        blob_store,
        BundleSlot(),
        database=database,
        workspace_id=workspace_id,
        ref=ArtifactRef.parse(ref),
    )
    result = (await compiled.decision.async_evaluate(QUOTE))["result"]
    assert MODEL_CALL_ERROR_KEY not in result
    assert {name: result[name] for name in PRICED_ON_MAIN} == PRICED_ON_MAIN
