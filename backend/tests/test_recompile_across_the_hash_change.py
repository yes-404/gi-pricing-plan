"""A draft recompiled across the hash change gets a new hash, stale evidence and a refused trace
replay (`03` FR-239 as amended 2026-11-24, #1947; the maintainer's decision on #1909).

DB-backed; runs in the window the lead grants. Before this change the content hash did not cover
the ancestry record, so a draft with a chained Grouping that was recompiled kept its hash and
every piece of evidence recorded against it stayed current. Now the hash covers the record: the
recompile gives a new hash, and the evidence named by the earlier hash is stale by the rules
that already existed. Each gate is called on its own, because `submit_for_review` stops at the
first refusal.

**The recompile here is SIMULATED.** It runs the real `compile_rating_version`, but wraps
`compile_bundle` to add a chained Grouping's record and the hash over it. A real chained compile
needs a fitted GLM and a Grouping chain in the workspace. That the real compile hashes its record
is proved where the Bundle is built (`pricing-core`, `test_rating_bundle_hash_record.py`,
`test_rating_glm_model_call.py`); what this file shows is what the platform does with a hash that
changed. The real-path reproduction runs as a window script, not as a test.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from backend.tests.test_rating_version_dislocation_gate import (
    _candidate,
    _figure,
    _ref,
    _twin_run,
)
from backend.tests.test_rating_versions import (
    _approved_baseline,
    _Gate,
    _gate,
    _quote,
    _suite,
    record_dislocation_run,
)
from backend.tests.test_score import _quote as _context
from backend.tests.test_stored_bundle_revalidation import FIXTURES, stored_version_bytes

from app.db.models import ScoringTraceRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import jobs as job_service
from app.platform import rating_versions as rating_versions_service
from app.platform import traces
from app.worker.tasks import execute_job
from app.worker.trace_handlers import register_trace_handlers
from model_schema import (
    DEFAULT_POLICY,
    ArtifactRef,
    JobKind,
    JobStatus,
    Principal,
    suite_content_hash,
)
from model_schema.rating import GroupingAncestry
from pricing_core.rating.compile import Bundle, bundle_hash

RECORD = (GroupingAncestry(grouping="grouping:region-ns@1", ancestors=("grouping:fine@1",)),)


async def _recompile_with_a_record(
    gate: _Gate, rating_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Compile the draft again as a version with a chained Grouping now compiles: its Bundle
    carries the record and the hash covers it. Returns the new content hash."""
    real = rating_versions_service.compile_bundle

    async def chained(version: Any, resolver: Any) -> Bundle:
        compiled = await real(version, resolver)
        return compiled.model_copy(
            update={
                "grouping_ancestry": RECORD,
                "content_hash": bundle_hash(
                    compiled.graph, compiled.pins, compiled.purpose_graphs, RECORD
                ),
            }
        )

    monkeypatch.setattr(rating_versions_service, "compile_bundle", chained)
    async with gate.database.unit_of_work() as session:
        bundle = await rating_versions_service.compile_rating_version(
            session,
            workspace_id=gate.workspace_id,
            rating_version_id=rating_id,
            blob_store=None,  # type: ignore[arg-type]
        )
    return bundle.content_hash


async def _gates(gate: _Gate, rating_id: UUID, baseline: ArtifactRef) -> dict[str, Any]:
    """Each evidence gate on its own, as `submit_for_review` calls it: the outcome of each is its
    return value or the `PlatformError` it raised."""
    row = await gate.row(rating_id)
    ref = ArtifactRef.parse(_ref(row.slug, row.version))
    golden = {
        "status": "checked",
        "results": [{"name": "golden"}],
        "suite_content_hash": suite_content_hash(_suite(_quote())),
    }
    outcomes: dict[str, Any] = {}
    calls = {
        "regression": lambda s: rating_versions_service._regression_run_gate(
            s, workspace_id=gate.workspace_id, row=row, ref=ref, golden_quotes=golden
        ),
        "dislocation": lambda s: rating_versions_service._dislocation_gate(
            s, workspace_id=gate.workspace_id, row=row, ref=ref, baseline=baseline
        ),
        "approximation": lambda s: rating_versions_service._approximation_gate(
            s, workspace_id=gate.workspace_id, row=row, ref=ref, policy=DEFAULT_POLICY
        ),
    }
    for name, call in calls.items():
        async with gate.database.session() as session:
            try:
                outcomes[name] = await call(session)
            except PlatformError as refused:
                outcomes[name] = refused
    return outcomes


@pytest.mark.req("FR-239")
@pytest.mark.req("FR-257")
@pytest.mark.req("FR-224")
async def test_a_draft_recompiled_across_the_hash_change_has_stale_evidence(
    database: Database, workspace_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = await _gate(database, workspace_id)
    rv_a = await _approved_baseline(gate, _suite(_quote()))
    rv_id, ref, old_hash = await _candidate(gate)
    baseline = ArtifactRef.parse(_ref("minimal-rv", (await gate.row(rv_a)).version))
    # Evidence recorded at the hash the draft had before: a Regression Run, a Dislocation Run
    # against the baseline, and the approximation evidence (a run against its own exact twin).
    await gate.record_run(rv_id)
    await record_dislocation_run(
        database,
        workspace_id,
        candidate_ref=ref,
        candidate_hash=old_hash,
        baseline_ref=str(baseline),
        actor_id=gate.analyst.id,
    )
    async with database.unit_of_work() as session:
        row = await rating_versions_service.load_rating_version(
            session, workspace_id=workspace_id, rating_version_id=rv_id
        )
        row.model_reference_mode = "approximation"
    await _twin_run(gate, rv_id, _figure("1.000000"))

    before = await _gates(gate, rv_id, baseline)
    assert not any(isinstance(o, PlatformError) for o in before.values()), before  # the control

    new_hash = await _recompile_with_a_record(gate, rv_id, monkeypatch)
    assert new_hash != old_hash
    assert str((await gate.row(rv_id)).bundle["content_hash"]) == new_hash  # type: ignore[index]

    after = await _gates(gate, rv_id, baseline)
    for name in ("regression", "dislocation", "approximation"):
        assert isinstance(after[name], PlatformError), (name, after[name])
        assert after[name].code == "EVIDENCE_INCOMPLETE", (name, after[name].code)
    assert "no Regression Run exists for this version's current bundle" in str(
        after["regression"].detail
    )
    assert "(stale)" in str(after["dislocation"].detail)
    assert "at its current bundle hash, and there is none" in str(after["approximation"].detail)


@pytest.mark.req("FR-239")
@pytest.mark.req("FR-259")
async def test_a_pending_trace_at_the_hash_before_the_change_is_refused_replay(
    database: Database, blob_store: Any, workspace_id: UUID, principal: Principal
) -> None:
    """A pending trace pinned to the hash a chained Bundle had before the record was hashed is
    never scored against the Bundle that now answers to the ref: the Job records `mismatch`."""
    register_trace_handlers()
    raw = json.loads((FIXTURES / "chained-parent-carried.bundle.json").read_text())
    pre_change_hash = raw["content_hash"]  # H1: the fixture's hash is the hash without a record
    raw["grouping_ancestry"] = [
        {"grouping": r.grouping, "ancestors": list(r.ancestors)} for r in RECORD
    ]
    bundle = Bundle.model_validate(raw)
    raw["content_hash"] = bundle_hash(bundle.graph, bundle.pins, bundle.purpose_graphs, RECORD)
    assert raw["content_hash"] != pre_change_hash
    ref, _ = await stored_version_bytes(
        database, blob_store, workspace_id, json.dumps(raw).encode()
    )

    async with database.unit_of_work() as session:
        pending = await traces.write_pending_trace(
            session,
            workspace_id=workspace_id,
            quote_id="quote-before-the-hash-change",
            rating_version_ref=ref,
            bundle_hash=pre_change_hash,
            sample_reason="rate",
            environment="uat",
            quote_context=_context({"rating_version_ref": ref}),
            served_summary={
                "outcome": "quoted",
                "decline_reasons": [],
                "premium_ladder": [],
                "outputs": {},
            },
        )
        job = await job_service.submit(
            session,
            JobKind.SCORE_TRACE_PRODUCE,
            {
                "workspace_id": str(workspace_id),
                "actor": principal.model_dump(mode="json"),
                "scoring_trace_id": str(pending.id),
            },
            principal,
            workspace_id=workspace_id,
        )
    assert await execute_job(database, job.id, blob_store) is JobStatus.SUCCEEDED
    async with database.session() as session:
        completed = await session.get(ScoringTraceRow, pending.id)
    assert completed is not None
    assert completed.status == "mismatch"
    assert completed.blob_sha256 is None
