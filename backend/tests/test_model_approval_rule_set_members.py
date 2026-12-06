"""`01` FR-50's dated clause (2026-12-06): a Model's approval and the Rule Set members of the run.

The approval of a Model is refused (`RULE_NOT_APPROVED`, 409) when the Dataset Version it was
fitted on holds, as its accepted validation, a report of a Rule Set version with an enabled
member that names no rule or is not `approved`. This file holds the part that needs no
database: which members offend, and the lookup from the version to its report, its Rule Set
version and the members' rules, over a stand-in session.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.db.models import (
    DatasetVersionRow,
    ValidationReportRow,
    ValidationRuleSetRow,
)
from app.errors import PlatformError
from app.platform import validation_rules as rules

WORKSPACE = uuid4()


def _rule(status: str, slug: str = "rule", version: int = 1) -> Any:
    return SimpleNamespace(id=uuid4(), slug=slug, version=version, status=status)


def _member(rule_id: UUID, *, enabled: bool = True) -> rules.RuleSetMember:
    return rules.RuleSetMember(rule_id=rule_id, enabled=enabled)


class _Result:
    def __init__(self, found: list[Any]) -> None:
        self._found = found

    def scalars(self) -> _Result:
        return self

    def all(self) -> list[Any]:
        return self._found


class _Session:
    """Rows by class and id, and the rule rows a `select` over the rules returns."""

    def __init__(self, rows: dict[tuple[type, UUID], Any], rule_rows: list[Any]) -> None:
        self._rows = rows
        self._rule_rows = rule_rows

    async def get(self, model: type, key: UUID) -> Any:
        return self._rows.get((model, key))

    async def execute(self, _statement: object) -> _Result:
        return _Result(self._rule_rows)


def _stored(
    rule_rows: list[Any], members: list[dict[str, Any]], *, workspace_id: UUID = WORKSPACE
) -> tuple[_Session, UUID]:
    """A validated version holding a report of a Rule Set version with `members`."""
    version_id, report_id, set_id = uuid4(), uuid4(), uuid4()
    rows: dict[tuple[type, UUID], Any] = {
        (DatasetVersionRow, version_id): SimpleNamespace(validation_report_id=report_id),
        (ValidationReportRow, report_id): SimpleNamespace(rule_set_id=set_id),
        (ValidationRuleSetRow, set_id): SimpleNamespace(
            workspace_id=workspace_id, slug="checks", version=1, body={"rules": members}
        ),
    }
    return _Session(rows, rule_rows), version_id


def _entry(rule: Any, *, enabled: bool = True) -> dict[str, Any]:
    return {"rule_id": str(rule.id), "enabled": enabled}


async def _check(session: _Session, version_id: UUID) -> None:
    await rules.require_approved_members_of_the_accepted_run(
        session,  # type: ignore[arg-type]
        workspace_id=WORKSPACE,
        dataset_version_id=version_id,
    )


@pytest.mark.req("FR-50")
def test_approved_members_do_not_offend() -> None:
    approved = _rule("approved")
    assert rules.offending_members([_member(approved.id)], {approved.id: approved}) == []


@pytest.mark.req("FR-50")
@pytest.mark.parametrize("status", ["draft", "review"])
def test_an_enabled_member_that_is_not_approved_is_named_with_its_status(status: str) -> None:
    offender = _rule(status, slug="claims-cap", version=3)
    named = rules.offending_members([_member(offender.id)], {offender.id: offender})
    assert named == [f"{offender.id} (claims-cap@3, {status})"], named


@pytest.mark.req("FR-50")
def test_an_enabled_member_that_names_no_rule_is_named() -> None:
    absent = uuid4()
    assert rules.offending_members([_member(absent)], {}) == [f"{absent} (names no rule)"]


@pytest.mark.req("FR-50")
def test_a_disabled_member_does_not_offend_whatever_it_is() -> None:
    draft, absent = _rule("draft"), uuid4()
    members = [_member(draft.id, enabled=False), _member(absent, enabled=False)]
    assert rules.offending_members(members, {draft.id: draft}) == []


@pytest.mark.req("FR-50")
def test_every_offender_is_named_once_in_a_fixed_order() -> None:
    first, second = _rule("draft", slug="b"), _rule("review", slug="a")
    members = [_member(first.id), _member(second.id), _member(first.id)]
    named = rules.offending_members(members, {first.id: first, second.id: second})
    assert len(named) == 2, named
    assert named == sorted(named), named


@pytest.mark.req("FR-50")
async def test_a_report_of_a_set_with_an_unapproved_member_refuses_the_approval() -> None:
    good, bad = _rule("approved"), _rule("review", slug="band-check", version=2)
    session, version_id = _stored([good, bad], [_entry(good), _entry(bad)])
    with pytest.raises(PlatformError) as refused:
        await _check(session, version_id)
    assert (refused.value.code, refused.value.status_code) == ("RULE_NOT_APPROVED", 409)
    assert f"{bad.id} (band-check@2, review)" in (refused.value.detail or "")
    assert str(good.id) not in (refused.value.detail or "")


@pytest.mark.req("FR-50")
async def test_a_report_of_a_set_whose_members_are_all_approved_refuses_nothing() -> None:
    first, second = _rule("approved"), _rule("approved")
    session, version_id = _stored([first, second], [_entry(first), _entry(second)])
    assert await _check(session, version_id) is None


@pytest.mark.req("FR-50")
async def test_a_disabled_unapproved_member_refuses_nothing() -> None:
    good, idle = _rule("approved"), _rule("draft")
    session, version_id = _stored([good, idle], [_entry(good), _entry(idle, enabled=False)])
    assert await _check(session, version_id) is None


@pytest.mark.req("FR-50")
async def test_a_member_that_names_no_rule_refuses_the_approval() -> None:
    good, gone = _rule("approved"), _rule("approved")
    session, version_id = _stored([good], [_entry(good), _entry(gone)])
    with pytest.raises(PlatformError) as refused:
        await _check(session, version_id)
    assert refused.value.code == "RULE_NOT_APPROVED"
    assert f"{gone.id} (names no rule)" in (refused.value.detail or "")


@pytest.mark.req("FR-50")
async def test_a_version_with_no_accepted_report_refuses_nothing() -> None:
    version_id = uuid4()
    session = _Session(
        {(DatasetVersionRow, version_id): SimpleNamespace(validation_report_id=None)}, []
    )
    assert await _check(session, version_id) is None
