"""Validation reports, acknowledgements, rules and rule sets (`01` §5.1).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/validation-reports/{id}` | Full report |
| `POST` | `/validation-reports/{id}/results/{rule_id}/acknowledge` | Acknowledge a warn |
| `GET` | `/validation-rules` | The workspace's rules, built-in first (FR-68) |
| `POST` | `/validation-rules` | Create a custom rule → `draft` (FR-50) |
| `POST` | `/validation-rules/{id}/dry-run` | **202** Execute against a chosen version |
| `POST` | `/validation-rules/{id}/submit` | Submit for approval |
| `GET`/`PUT` | `/datasets/{slug}/rule-set` | Read / replace the Rule Set |

The acknowledgement route carries the module's sharpest rule: a `warn` may be accepted by
an actuary with a justification, and a `fail` may not be accepted by anyone (`01` §1.3).
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.approvals import decide_and_carry
from app.api.authz import (
    CallerDep,
    CountAfterCheck,
    management_counter,
    requires,
)
from app.api.deps import Caller, job_identity
from app.api.pagination import (
    COUNT_CAP,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Page,
    decode_cursor,
    encode_cursor,
)
from app.api.responses import problems
from app.db.models import ValidationRuleRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import datasets as dataset_service
from app.platform import jobs as job_service
from app.platform import provenance
from app.platform import validation as service
from app.platform import validation_rules as rule_service
from model_schema import (
    DecisionKind,
    Job,
    JobKind,
    Severity,
    ValidationLayer,
    ValidationReportRead,
    ValidationRule,
    ValidationRuleSet,
)
from model_schema import Permission as Perm
from model_schema.validation import ValidationRuleSubmission

__all__ = ["router"]

router = APIRouter(tags=["validation"])

ReadDatasets = Annotated[Caller, Depends(requires(Perm.DATASET_READ))]
WriteDatasets = Annotated[Caller, Depends(requires(Perm.DATASET_WRITE))]
#: Held under any scope; the service checks it on the report's Dataset and counts (FR-345).
AcknowledgeWarnings = Annotated[
    Caller, Depends(requires(Perm.DATASET_ACKNOWLEDGE_WARNING, held_anywhere=True))
]
#: `dataset:write` held under any scope; the service checks it on the Dataset and counts (FR-345).
WriteNamedDataset = Annotated[Caller, Depends(requires(Perm.DATASET_WRITE, held_anywhere=True))]
#: The one route whose permission is check-dependent; see `create_rule`.
DecideApprovals = Annotated[Caller, Depends(requires(Perm.APPROVAL_DECIDE))]


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


class AcknowledgeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    justification: Annotated[str, Field(min_length=1)]


class RuleCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
    layer: ValidationLayer
    check: str
    severity: Severity
    target: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    #: The `01` §4.4 entry this rule derives from (FR-68). A workspace authoring
    #: its own version of a built-in records the lineage here; a rule that derives from
    #: nothing leaves it unset.
    catalogue_id: str | None = None
    message: str = ""
    rationale: str = ""


class DryRunRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID


class RuleSetMemberWrite(BaseModel):
    """One rule's membership, with the two things `01` §4.3 lets a set say about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: UUID
    enabled: bool = True
    severity_override: Severity | None = None


class RuleSetReplace(BaseModel):
    """FR-51's replace body.

    `rules` rather than a bare id list: `01` §4.3 gives an entry an `enabled` flag and a
    `severity_override`, and a body carrying only ids could express neither — so a rule
    could be turned off nowhere but in the database, and the "may only raise" invariant
    guarded something no caller could reach.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rules: list[RuleSetMemberWrite]
    reference_dataset_version_id: UUID | None = None


@router.get(
    "/validation-reports/{report_id}",
    summary="Full validation report",
    responses=problems(401, 403, 404, 422),
)
async def get_report(
    report_id: UUID, caller: ReadDatasets, database: DatabaseDep
) -> ValidationReportRead:
    async with database.session() as session:
        # The report *as presented*: its acknowledgements merged in, so a client can tell
        # which warnings still need one, and its `provenance` composed (FR-2159). The
        # stored artifact is untouched.
        view = await service.load_report_view(
            session, workspace_id=caller.workspace_id, report_id=report_id
        )
        return await provenance.validation_report_read(
            session, workspace_id=caller.workspace_id, view=view
        )


@router.post(
    "/validation-reports/{report_id}/results/{rule_id}/acknowledge",
    status_code=status.HTTP_201_CREATED,
    summary="Acknowledge a validation warning",
    responses=problems(401, 403, 404, 409, 422),
)
async def acknowledge(
    report_id: UUID,
    rule_id: UUID,
    body: AcknowledgeRequest,
    caller: AcknowledgeWarnings,
    count: Annotated[CountAfterCheck, Depends(management_counter)],
    database: DatabaseDep,
) -> dict[str, Any]:
    """FR-46. Actuary only, justified, audited, once per `(report, rule)`."""
    async with database.unit_of_work() as session:
        row = await service.acknowledge(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            report_id=report_id,
            rule_id=rule_id,
            justification=body.justification,
            count_management=count,
        )
        return {
            "id": str(row.id),
            "report_id": str(row.report_id),
            "rule_id": str(row.rule_id),
            "user_id": str(row.user_id),
            "justification": row.justification,
            "acknowledged_at": row.acknowledged_at.isoformat(),
        }


class RuleFilter(BaseModel):
    """`GET /validation-rules`' query parameters.

    `extra="forbid"` like every other filter here: a mistyped parameter silently widening
    a governed listing is worse than a 422.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    builtin: bool | None = Field(
        default=None,
        description=(
            "`true` for `01` §4.4's shipped catalogue only, `false` for the workspace's "
            "own rules only. Omitted returns both."
        ),
    )
    cursor: str | None = Field(
        default=None, description="Opaque; pass back the previous page's `next_cursor`."
    )
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)


RuleFilterDep = Annotated[RuleFilter, Query()]


@router.get(
    "/validation-rules",
    summary="List validation rules",
    responses=problems(400, 401, 403, 422),
)
async def list_rules(
    caller: ReadDatasets, database: DatabaseDep, filters: RuleFilterDep
) -> Page[ValidationRule]:
    """FR-68. The workspace's rules, cursor-paginated (`00` §5.2).

    Until the catalogue was seeded there was nothing to list: `validation_rules` held only
    what a workspace had authored, and `01` §4.4's 38 rules existed as prose. A catalogue
    a caller cannot enumerate is one they re-type, which is how a shipped rule and a
    workspace's copy of it come to disagree.

    **Ascending by id, not descending.** Ids are UUIDv7, so id order is insertion order,
    and the catalogue is inserted in §4.4's own order — ascending therefore reads as the
    specification reads. `list_models` sorts descending because a model list wants the
    newest fit first; a catalogue wants its first entry first. Lexical `catalogue_id` order
    would put `VR-STR-10` between `VR-STR-1` and `VR-STR-2`, which is neither.
    """
    after = decode_cursor(filters.cursor)

    conditions = [ValidationRuleRow.workspace_id == caller.workspace_id]
    if filters.builtin is not None:
        conditions.append(ValidationRuleRow.builtin.is_(filters.builtin))

    query = (
        select(ValidationRuleRow)
        .where(*conditions)
        .order_by(ValidationRuleRow.id.asc())
        .limit(filters.limit + 1)
    )
    if after is not None:
        query = query.where(ValidationRuleRow.id > after)

    async with database.session() as session:
        rows = list((await session.execute(query)).scalars())
        total = (
            await session.execute(
                select(func.count()).select_from(
                    select(ValidationRuleRow.id).where(*conditions).limit(COUNT_CAP).subquery()
                )
            )
        ).scalar_one()

    # The extra row answers "is there another page?" and is not returned.
    has_more = len(rows) > filters.limit
    page_rows = rows[: filters.limit]

    return Page[ValidationRule](
        items=[rule_service.to_schema(row) for row in page_rows],
        next_cursor=encode_cursor(page_rows[-1].id) if has_more and page_rows else None,
        total_estimate=total,
    )


@router.post(
    "/validation-rules",
    status_code=status.HTTP_201_CREATED,
    summary="Create a custom validation rule",
    responses=problems(401, 403, 409, 422),
)
async def create_rule(
    body: RuleCreate,
    caller: CallerDep,
    count: Annotated[CountAfterCheck, Depends(management_counter)],
    database: DatabaseDep,
    request: Request,
) -> ValidationRule:
    """FR-50 step 1: authored → `draft`.

    The permission depends on the *check*, which is why it is not on the route: a
    declarative rule needs `dataset:write`, and a `sql` rule needs `admin:manage_settings`
    **instead** (`01` §4.5 step 5). Requiring both would leave no built-in role able to
    author one. The service makes the choice, and it fails closed either way. It also
    awaits `count` right after that check, so a `403` is never counted (`RL-1687` (1a)).
    """
    async with database.unit_of_work() as session:
        row = await rule_service.create_rule(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            slug=body.slug,
            layer=body.layer,
            check=body.check,
            severity=body.severity,
            target=body.target,
            params=body.params,
            catalogue_id=body.catalogue_id,
            message=body.message,
            rationale=body.rationale,
            settings=request.app.state.settings,
            count_management=count,
        )
        return rule_service.to_schema(row)


@router.post(
    "/validation-rules/{rule_id}/dry-run",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Dry-run a rule against a version",
    responses=problems(401, 403, 404, 409, 422),
)
async def dry_run(
    rule_id: UUID,
    body: DryRunRequest,
    caller: WriteDatasets,
    database: DatabaseDep,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> Job:
    """**202**. FR-50 step 2: a rule cannot be approved until it has run somewhere.

    The dry run is what makes the approval a decision rather than a signature — an approver
    reading a rule's JSON cannot tell whether it selects three rows or three million.
    **409** `RULE_VERSION_IMMUTABLE` for a rule in `review` or `approved`, before a job is
    queued (`06` FR-356); the job's attach refuses again.
    """
    async with database.unit_of_work() as session:
        rule = await rule_service.load_rule(
            session, workspace_id=caller.workspace_id, rule_id=rule_id
        )
        rule_service.require_dry_run_attachable(rule)
        job = await job_service.submit(
            session,
            JobKind.DATASET_VALIDATE,
            {
                **job_identity(caller),
                "dataset_version_id": str(body.dataset_version_id),
                "dry_run_rule_id": str(rule.id),
            },
            caller.principal,
            workspace_id=caller.workspace_id,
            idempotency_key=idempotency_key,
        )
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    return job


@router.post(
    "/validation-rules/{rule_id}/submit",
    summary="Submit a rule for approval",
    responses=problems(401, 403, 404, 409, 422),
)
async def submit_rule(
    rule_id: UUID, body: ValidationRuleSubmission, caller: WriteDatasets, database: DatabaseDep
) -> ValidationRule:
    """FR-50 step 3: `draft` → `review`, filing the approval request (`06` FR-352).

    Only with a dry run attached that executed, and only with a change summary.
    """
    async with database.unit_of_work() as session:
        row = await rule_service.submit_for_review(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            rule_id=rule_id,
            change_summary=body.change_summary,
        )
        return rule_service.to_schema(row)


@router.post(
    "/validation-rules/{rule_id}/approve",
    summary="Approve a rule in review",
    responses=problems(401, 403, 404, 409, 422),
)
async def approve_rule(
    rule_id: UUID, caller: DecideApprovals, database: DatabaseDep
) -> ValidationRule:
    """FR-50 step 3: `review` → `approved`, as a client of the approval workflow.

    This route writes nothing itself: it finds the rule's open approval request and
    decides it through `decide_and_carry`, the path `POST /approval-requests/{id}/decide`
    takes. So the submitter and author checks, the policy's roles and quorum, and the
    dry-run evidence are the workflow's, not a second copy here (FD-1356).
    """
    async with database.unit_of_work() as session:
        row = await rule_service.load_rule(
            session, workspace_id=caller.workspace_id, rule_id=rule_id
        )
        if row.status != "review":
            raise PlatformError(
                "RULE_NOT_APPROVED",
                f"Only a rule in review can be approved; this one is {row.status!r}",
                409,
                "`01` §4.5 step 3.",
            )
        request_id = await rule_service.open_request_for(
            session, workspace_id=caller.workspace_id, row=row
        )
        await decide_and_carry(
            session,
            caller=caller,
            request_id=request_id,
            decision=DecisionKind.APPROVE,
            comment=None,
        )
        await session.refresh(row)
        return rule_service.to_schema(row)


@router.get(
    "/datasets/{slug}/rule-set",
    summary="Read a dataset's rule set",
    responses=problems(401, 403, 404, 422),
)
async def get_rule_set(
    slug: str, caller: ReadDatasets, database: DatabaseDep
) -> ValidationRuleSet:
    async with database.session() as session:
        dataset = await dataset_service.load_dataset(
            session, workspace_id=caller.workspace_id, slug=slug
        )
        return await rule_service.rule_set_for(
            session, workspace_id=caller.workspace_id, dataset_id=dataset.id, slug=slug
        )


@router.put(
    "/datasets/{slug}/rule-set",
    summary="Replace a dataset's rule set",
    responses=problems(401, 403, 404, 409, 422),
)
async def put_rule_set(
    slug: str,
    body: RuleSetReplace,
    caller: WriteNamedDataset,
    count: Annotated[CountAfterCheck, Depends(management_counter)],
    database: DatabaseDep,
) -> ValidationRuleSet:
    """FR-51: a replace creates a **new rule-set version**.

    Never an edit in place. A Validation Report records the exact `rule_set_version` it
    ran, so mutating a rule set would change what every past report was a report *of*.
    """
    # The gate holds `dataset:write` under any scope; the service checks it on this Dataset
    # (FR-345). A load 404 is counted here, since the caller passed the gate and FR-452 exempts
    # only 401 and 403; the service awaits `count` after its scoped check, so a 403 is not.
    async with database.unit_of_work() as session:
        try:
            dataset = await dataset_service.load_dataset(
                session, workspace_id=caller.workspace_id, slug=slug
            )
        except PlatformError as exc:
            if exc.status_code == 404:
                await count()
            raise
        return await rule_service.replace_rule_set(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            dataset_id=dataset.id,
            slug=slug,
            members=[
                rule_service.RuleSetMember(
                    rule_id=member.rule_id,
                    enabled=member.enabled,
                    severity_override=member.severity_override,
                )
                for member in body.rules
            ],
            reference_dataset_version_id=body.reference_dataset_version_id,
            count_management=count,
        )
