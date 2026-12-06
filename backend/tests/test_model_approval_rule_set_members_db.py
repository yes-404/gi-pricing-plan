"""`01` FR-50's dated clause (2026-12-06), against PostgreSQL: the real approval path.

A Model is fitted on a Dataset Version validated by a real run. A member of the Rule Set
version that run reported is then put back to `review`, as `test_check_rule_sets_runnable.py`
does for the run-time clause, and the final approval is decided. The part with no database
is `test_model_approval_rule_set_members.py`.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from backend.tests.test_diagnostics import _fit
from backend.tests.test_model_lifecycle import _principal_with
from sqlalchemy import select

from app.db.models import (
    ApprovalRequestRow,
    DatasetVersionRow,
    ModelRow,
    ValidationReportRow,
    ValidationRuleRow,
    ValidationRuleSetRow,
)
from app.db.session import Database
from app.errors import PlatformError
from app.platform import approvals as approval_service
from app.platform import modelling as service
from app.platform import validation_rules as rules
from model_schema import DecisionKind, ModelStatus


async def _submitted(database: Database, workspace_id: UUID, actor, model_id: UUID) -> UUID:
    async with database.unit_of_work() as session:
        _, request = await service.submit_for_review(
            session,
            workspace_id=workspace_id,
            actor=actor,
            model_id=model_id,
            change_summary="ready for review",
        )
        return request.id


async def _member_rule_ids(database: Database, model_id: UUID) -> list[UUID]:
    """The enabled members' rules of the Rule Set version the accepted report names."""
    async with database.session() as session:
        model = await session.get(ModelRow, model_id)
        assert model is not None
        version = await session.get(DatasetVersionRow, model.dataset_version_id)
        assert version is not None
        assert version.validation_report_id is not None
        report = await session.get(ValidationReportRow, version.validation_report_id)
        assert report is not None
        rule_set = await session.get(ValidationRuleSetRow, report.rule_set_id)
        assert rule_set is not None
        return [member.rule_id for member in rules._members(rule_set) if member.enabled]


async def _approve(database: Database, workspace_id: UUID, approver, request_id: UUID):
    async with database.unit_of_work() as session:
        decided = await approval_service.decide(
            session,
            workspace_id=workspace_id,
            request_id=request_id,
            approver=approver,
            decision=DecisionKind.APPROVE,
            comment="rules look right",
        )
        return await service.apply_approval_decision(
            session, workspace_id=workspace_id, actor=approver, request=decided
        )


@pytest.mark.req("FR-50")
async def test_a_model_whose_accepted_run_had_every_member_approved_is_approved(
    database, blob_store, workspace_id
) -> None:
    """The control: the same flow as the refusal below with nothing changed."""
    actor, model_id = await _fit(database, blob_store, workspace_id)
    approver = await _principal_with(database, workspace_id, "approver")
    request_id = await _submitted(database, workspace_id, actor, model_id)

    row = await _approve(database, workspace_id, approver, request_id)

    assert row is not None
    assert row.status == ModelStatus.APPROVED.value


@pytest.mark.req("FR-50")
async def test_a_model_whose_accepted_run_had_an_unapproved_member_is_not_approved(
    database, blob_store, workspace_id
) -> None:
    actor, model_id = await _fit(database, blob_store, workspace_id)
    approver = await _principal_with(database, workspace_id, "approver")
    request_id = await _submitted(database, workspace_id, actor, model_id)
    member_ids = await _member_rule_ids(database, model_id)
    assert member_ids, "setup: the accepted run's Rule Set version has an enabled member"
    async with database.unit_of_work() as session:
        rule = await session.get(ValidationRuleRow, member_ids[0])
        assert rule is not None
        rule.status = "review"
        rule.approved_by = None
        offender = f"{rule.id} ({rule.slug}@{rule.version}, review)"
    async with database.session() as session:
        report_before = (
            await session.execute(select(ValidationReportRow.id, ValidationReportRow.body))
        ).all()

    with pytest.raises(PlatformError) as refused:
        await _approve(database, workspace_id, approver, request_id)

    assert (refused.value.code, refused.value.status_code) == ("RULE_NOT_APPROVED", 409)
    assert offender in (refused.value.detail or "")
    async with database.session() as session:
        model = await session.get(ModelRow, model_id)
        request = await session.get(ApprovalRequestRow, request_id)
        report_after = (
            await session.execute(select(ValidationReportRow.id, ValidationReportRow.body))
        ).all()
    assert model is not None
    assert model.status == ModelStatus.REVIEW.value
    assert request is not None
    assert request.status == "review"
    assert report_after == report_before
