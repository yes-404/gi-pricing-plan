"""Factors and Models over HTTP (`02` §5.1).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/factors` | Create or version a Factor (FR-83, FR-96) |
| `GET` | `/factors` | List factors, with intent and prohibition visible |
| `POST` | `/bandings/propose` | Propose boundaries by method (FR-98) — persists nothing |
| `POST` | `/bandings/evaluate` | Recompute band stats for **edited** boundaries (FR-102) |
| `POST` | `/bandings` | Persist a Banding, editable boundaries and all (FR-101) |
| `GET` | `/bandings` | List bandings |
| `POST` | `/groupings/propose` | Propose a mapping by method (FR-105) |
| `POST` | `/groupings/evaluate` | Change in fit for an **edited** mapping (FR-102) |
| `POST` | `/groupings` | Persist a Grouping (FR-108) |
| `GET` | `/groupings` | List groupings |
| `POST` | `/model-specs/validate` | Check a spec without fitting (FR-202) |
| `POST` | `/models` | **202** Fit → Job; returns the existing model on `spec_hash` match |
| `GET` | `/models` | List models, filtered and cursor-paginated (`00` §5.2) |
| `GET` | `/models/{slug}` | The model artifact, latest or a named version |
| `GET` | `/models/{slug}/diagnostics` | The stored diagnostics for a fitted model |
| `POST` | `/models/{id}/submit` | Move a model to `pending_approval` |
| `POST` | `/models/{id}/archive` | Retire a model |
| `POST` | `/models/compare` | **202** Compare models on their shared holdout → Job |
| `GET` | `/models/comparisons/{id}` | A stored comparison |
| `POST` | `/models/{id}/backtest` | **202** Backtest against another dataset version → Job |
| `GET` | `/models/backtests/{id}` | A stored backtest |
| `POST` | `/models/{id}/transparency` | **202** Build a GBM transparency artifact → Job |
| `GET` | `/models/{id}/transparency` | A model's transparency artifact (FR-144) |
| `POST` | `/models/{id}/predict` | Score rows, with the interval where there is one |

`POST /models` answers **202 with a Job** for a new fit and **200 with the model** when the
specification has already been fitted (FR-204). Two status codes for one route because
they are two different facts: work has started, or the answer already exists.

`POST /models/{id}/predict` is the one write-shaped route that answers **200**, because it
writes nothing: it is dev/debug scoring at a capped row count (`03-rating-engine.md` owns
the production path), and a Job for work measured in milliseconds would cost more to
poll for than to do.
"""

from __future__ import annotations

from typing import Annotated, Any, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import score as score_api
from app.api.authz import requires
from app.api.concurrency import IF_MATCH_DESCRIPTION, etag_for, require_if_match
from app.api.deps import Caller, SettingsDep, job_identity
from app.api.pagination import (
    COUNT_CAP,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Page,
    decode_cursor,
    encode_cursor,
)
from app.api.responses import problems
from app.db.models import BlobRow, ModelRow, RatingVersionRow, RegressionRunRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import backtests as backtest_service
from app.platform import blobs, provenance
from app.platform import comparison as comparison_service
from app.platform import diagnostics as diagnostics_service
from app.platform import jobs as job_service
from app.platform import model_specs as spec_service
from app.platform import modelling as service
from app.platform import prediction as prediction_service
from app.platform import rating_versions as rating_versions_service
from app.platform import regression_runs as regression_runs_service
from app.platform import transformations as transform_service
from app.platform import transparency as transparency_service
from app.platform.blobs import BlobStore, to_ref
from app.platform.model_rows import model_spec_of
from model_schema import (
    ArtifactRef,
    BacktestRead,
    Banding,
    BandingEvaluation,
    BandingProposal,
    CasesLog,
    DiagnosticsRead,
    ExpeditedMarker,
    Factor,
    FactorIntent,
    FactorType,
    FactorUnseenLevelBehaviour,
    Grouping,
    GroupingEvaluation,
    GroupingProposal,
    Job,
    JobKind,
    JobQueue,
    Model,
    ModelComparisonRead,
    ModelSpec,
    ModelStatus,
    MonotonicDirection,
    Prediction,
    RatingVersion,
    RatingVersionCreate,
    RegressionRunRead,
    RegressionRunSummary,
    Slug,
    SpecValidation,
    TransparencyArtifactRead,
)
from model_schema import Permission as Perm
from model_schema.rating import ChangeSummaryDraft
from model_schema.refs import FactorSlug
from pricing_core.rating.runtime import CompiledBundle

__all__ = ["router"]

router = APIRouter(tags=["modelling"])

ReadModels = Annotated[Caller, Depends(requires(Perm.MODEL_READ))]
FitModels = Annotated[Caller, Depends(requires(Perm.MODEL_FIT))]
SubmitModels = Annotated[Caller, Depends(requires(Perm.MODEL_SUBMIT))]


def _model_etag(row: ModelRow) -> str:
    """The ETag a lifecycle transition is preconditioned on (`00` §5.4).

    Over the identity **and the status**, because status is the only thing a transition
    changes — a model's numbers are immutable (`02` R2), so an ETag over the whole
    representation would be an ETag over one mutable field with noise around it.

    `GET /models/{slug}` and the transition routes both call this, which is what makes the
    value a caller reads the value the server will compare against. Two expressions of the
    same tag is a precondition that fails for callers doing everything right.
    """
    return etag_for("model", f"{row.model_family_slug}@{row.version}", row.status)


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


def _blob_store(request: Request) -> BlobStore:
    store: BlobStore = request.app.state.blob_store
    return store


BlobStoreDep = Annotated[BlobStore, Depends(_blob_store)]


class DatasetFilter(BaseModel):
    """The one filter the factor/banding/grouping list routes take (`02` §5.1).

    A **query model** rather than three loose `Annotated[UUID | None, Query()]` parameters,
    and `extra="forbid"` is the whole reason. FastAPI drops a query parameter no handler
    declares, so an unrecognised filter is not an error — it is *nothing*, and the caller
    gets `200` with the collection unfiltered. `02` §5.1 published this route as
    `?dataset={slug}` while the code took `?dataset_id={uuid}`, so a caller copying the
    page received every factor in the workspace and no indication that the filter had not
    been applied. A wrong list is the one answer a caller cannot tell from a right one.

    `extra="forbid"` turns that into a `422` naming the parameter — the same `ConfigDict`
    every request body in this module already carries, now applied to the query string.
    The cost is that a caller may not append arbitrary parameters to these routes, which is
    the intended trade: this API has no undeclared filters to append.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: UUID | None = Field(
        default=None,
        description="Restrict to factors/bandings/groupings defined against this Dataset.",
    )


DatasetFilterDep = Annotated[DatasetFilter, Query()]


class ModelFilter(BaseModel):
    """`GET /models`' filters and cursor page (`00` §5.2).

    `extra="forbid"` for `DatasetFilter`'s reason. `family` is the model family slug —
    the lookup that motivated the route, because until it existed the only way to find a
    model by family was to read the `models` table directly.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    family: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description="Model family slug, exactly as `GET /models/{slug}` takes it.",
    )
    status: ModelStatus | None = Field(
        default=None, description="Restrict to models in this lifecycle state."
    )
    cursor: str | None = Field(
        default=None, description="Opaque; pass back the previous page's `next_cursor`."
    )
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)


ModelFilterDep = Annotated[ModelFilter, Query()]


class FactorCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: FactorSlug
    dataset_id: UUID
    type: FactorType = FactorType.IDENTITY
    source_columns: tuple[str, ...]
    intent: FactorIntent = FactorIntent.RISK
    monotonic_direction: MonotonicDirection = MonotonicDirection.NONE
    monotonic_rationale: str | None = None
    prohibited: bool = False
    prohibited_reason: str | None = None
    #: `02` §4.1. The `Factor` type refuses a `banding` with no `banding_id`, so the
    #: mismatch is a `422` with the field named rather than a resolution failure at fit
    #: time, twenty seconds and one Job later.
    banding_id: UUID | None = None
    grouping_id: UUID | None = None
    #: The field is `Factor`'s own, bound rather than restated (`CLAUDE.md` §2): its type,
    #: bound and description cannot drift from the artifact's. The `expression` arm of
    #: `Factor`'s validator answers a missing or misplaced formula as a 422 here.
    expression: str | None = cast(Any, Factor.model_fields["expression"])
    #: model-schema's Factor-specific type, so the create contract offers `error` and
    #: `map_to_base` and no other value; `map_to_default` is a 422 at validation.
    unseen_level_behaviour: FactorUnseenLevelBehaviour | None = None

    def as_factor(self) -> Factor:
        return Factor(id=uuid4(), version=1, **self.model_dump())

    @model_validator(mode="after")
    def _it_describes_a_factor_that_can_exist(self) -> FactorCreate:
        """Build the artifact here so its own invariants answer **422**, not 500.

        The handler used to construct the `Factor` itself, and every rule the type enforces
        — a prohibition with no reason, a monotonic direction with no rationale, and now a
        `banding` with no `banding_id` — reached the caller as an internal error with a
        pydantic traceback in the log. Restating the rules on this shape instead would be
        the same shape defined twice, which `CLAUDE.md` §2 forbids for exactly the reason
        that matters here: the two would diverge.
        """
        self.as_factor()
        return self


class BandingProposalRequest(BandingProposal):
    """A `BandingProposal` plus the slug the resulting artifact would carry.

    Separate from the core shape because a proposal is not yet an artifact: `pricing-core`
    is handed the statistical question, and the name belongs to the platform that will one
    day store it.
    """

    slug: Slug


class GroupingProposalRequest(GroupingProposal):
    slug: Slug


class ModelSpecValidate(BaseModel):
    """A spec to check. Same shape as `ModelCreate` minus the lineage fields, which say
    what a *new* model would be rather than whether this one could be fitted."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: ModelSpec


class ModelCreate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: ModelSpec
    change_reason: str | None = None


class RatingVersionSubmit(ExpeditedMarker):
    """The body of a Rating Version's submit, with the expedited marker every submission shape
    shares (`06` FR-385)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    change_summary: str


@router.post(
    "/factors",
    status_code=status.HTTP_201_CREATED,
    summary="Create or version a Factor",
    responses=problems(401, 403, 422),
)
async def create_factor(
    body: FactorCreate, caller: FitModels, database: DatabaseDep
) -> Factor:
    """FR-96: an existing slug allocates the next version rather than editing.

    A Model Spec pins a factor *version*, so editing one in place would silently change
    what every model fitted on it was fitted on.
    """
    async with database.unit_of_work() as session:
        row = await service.create_factor(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            factor=body.as_factor(),
        )
        return service.to_factor(row)


@router.get(
    "/factors",
    summary="List factors",
    responses=problems(401, 403, 422),
)
async def list_factors(
    caller: ReadModels,
    database: DatabaseDep,
    filters: DatasetFilterDep,
) -> list[Factor]:
    """Filtered by Dataset (FR-87), or the workspace's factors when unfiltered.

    `?dataset_id=` and nothing else: an unrecognised parameter is a `422`, not a silently
    unfiltered list — see `DatasetFilter`.
    """
    async with database.session() as session:
        rows = await service.list_factors(
            session, workspace_id=caller.workspace_id, dataset_id=filters.dataset_id
        )
        return [service.to_factor(row) for row in rows]


@router.post(
    "/bandings/propose",
    summary="Propose banding boundaries",
    responses=problems(401, 403, 404, 409, 422),
)
async def propose_banding(
    body: BandingProposalRequest,
    caller: FitModels,
    database: DatabaseDep,
    blob_store: BlobStoreDep,
) -> Banding:
    """FR-98: the platform proposes, the actuary edits, and **nothing is stored**.

    The returned `Banding` carries a fresh id it does not own yet — `POST /bandings` is
    what allocates a version. Returning the whole artifact rather than a list of numbers is
    what makes "always editable" true: the caller can change a boundary and post back the
    same shape.
    """
    async with database.session() as session:
        return await transform_service.propose_banding_for_version(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            blob_store=blob_store,
            proposal=BandingProposal.model_validate(
                body.model_dump(exclude={"slug"})
            ),
            slug=body.slug,
        )


@router.post(
    "/bandings/evaluate",
    summary="Recompute band statistics for edited boundaries",
    responses=problems(401, 403, 404, 409, 422),
)
async def evaluate_banding(
    body: BandingEvaluation,
    caller: FitModels,
    database: DatabaseDep,
    blob_store: BlobStoreDep,
) -> Banding:
    """FR-102: what an edited boundary *did*, before the banding is saved.

    `/propose` derives boundaries from a method and cannot accept one, so this is the only
    route by which §5.3's interaction requirement can hold — band stats and CI widths that
    update as the actuary drags a cut point rather than after they commit to it.
    """
    async with database.session() as session:
        return await transform_service.evaluate_banding_for_version(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            blob_store=blob_store,
            evaluation=body,
        )


@router.post(
    "/bandings",
    status_code=status.HTTP_201_CREATED,
    summary="Persist a Banding",
    responses=problems(401, 403, 409, 422),
)
async def create_banding(
    body: Banding, caller: FitModels, database: DatabaseDep
) -> Banding:
    """FR-101: an existing slug allocates the next version rather than editing.

    The whole artifact is the request body — boundaries the caller may have moved, labels
    they may have renamed, and the evidence the proposal came back with. `id` and `version`
    in the body are ignored; the platform allocates both.
    """
    async with database.unit_of_work() as session:
        row = await transform_service.create_banding(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            banding=body,
        )
        return transform_service.to_banding(row)


@router.get("/bandings", summary="List bandings", responses=problems(401, 403, 422))
async def list_bandings(
    caller: ReadModels,
    database: DatabaseDep,
    filters: DatasetFilterDep,
) -> list[Banding]:
    async with database.session() as session:
        rows = await transform_service.list_bandings(
            session, workspace_id=caller.workspace_id, dataset_id=filters.dataset_id
        )
        return [transform_service.to_banding(row) for row in rows]


@router.post(
    "/groupings/propose",
    summary="Propose a grouping",
    responses=problems(401, 403, 404, 409, 422),
)
async def propose_grouping(
    body: GroupingProposalRequest,
    caller: FitModels,
    database: DatabaseDep,
    blob_store: BlobStoreDep,
) -> Grouping:
    """FR-105, with FR-107's evidence attached and nothing persisted."""
    async with database.session() as session:
        return await transform_service.propose_grouping_for_version(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            blob_store=blob_store,
            proposal=GroupingProposal.model_validate(
                body.model_dump(exclude={"slug"})
            ),
            slug=body.slug,
        )


@router.post(
    "/groupings/evaluate",
    summary="Recompute the change in fit for an edited mapping",
    responses=problems(401, 403, 404, 409, 422),
)
async def evaluate_grouping(
    body: GroupingEvaluation,
    caller: FitModels,
    database: DatabaseDep,
    blob_store: BlobStoreDep,
) -> Grouping:
    """FR-102, and the half `02` §5.3 names outright.

    Merging two levels shows the deviance/df trade-off *before* the grouping is saved. An
    actuary should never have to fit a model to find out whether a grouping was sensible,
    and computing the p-value only on save is computing it after the decision.
    """
    async with database.session() as session:
        return await transform_service.evaluate_grouping_for_version(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            blob_store=blob_store,
            evaluation=body,
        )


@router.post(
    "/groupings",
    status_code=status.HTTP_201_CREATED,
    summary="Persist a Grouping",
    responses=problems(401, 403, 409, 422),
)
async def create_grouping(
    body: Grouping, caller: FitModels, database: DatabaseDep
) -> Grouping:
    """FR-108: creation is an audited event, because grouping is a modelling decision."""
    async with database.unit_of_work() as session:
        row = await transform_service.create_grouping(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            grouping=body,
        )
        return transform_service.to_grouping(row)


@router.get("/groupings", summary="List groupings", responses=problems(401, 403, 422))
async def list_groupings(
    caller: ReadModels,
    database: DatabaseDep,
    filters: DatasetFilterDep,
) -> list[Grouping]:
    async with database.session() as session:
        rows = await transform_service.list_groupings(
            session, workspace_id=caller.workspace_id, dataset_id=filters.dataset_id
        )
        return [transform_service.to_grouping(row) for row in rows]


async def _require_evidence(session: AsyncSession, spec: ModelSpec, workspace_id: UUID) -> None:
    """FR-127: a cited `evidence_blob` must be readable by the caller's workspace. In the
    routes, not `reserve_model`: the worker calls that with specs from stored rows."""
    evidence = spec.loss_treatment.evidence_blob
    if evidence is not None:
        await blobs.require_evidence_readable(
            session, sha256=evidence.sha256, workspace_id=workspace_id
        )


@router.post(
    "/models",
    summary="Fit a model",
    responses=problems(401, 403, 404, 409, 422),
)
async def fit_model(
    body: ModelCreate,
    caller: FitModels,
    database: DatabaseDep,
    settings: SettingsDep,
    response: Response,
) -> Job | Model:
    """**202** with a Job for a new fit; **200** with the model when it already exists.

    `02` R1 is answered here rather than in the worker: a dataset version that is not
    `validated` is refused with a `409` before any Job exists, because learning it from a
    failed job twenty seconds later is a worse answer to the same question.
    """
    async with database.unit_of_work() as session:
        await _require_evidence(session, body.spec, caller.workspace_id)
        # FR-185's gate, before a Job exists. `reserve_model` answers R1 and the
        # prohibited-factor rule with their own codes; this adds the complexity limits and
        # nothing else, so a caller's existing refusals do not change shape.
        await spec_service.enforce_complexity(
            session,
            settings,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            spec=body.spec,
        )
        row, should_fit = await service.reserve_model(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            spec=body.spec,
            change_reason=body.change_reason,
        )
        if not should_fit:
            # FR-204. The caller asked for a model with this specification and it is
            # fitted; fitting it again would produce the same numbers under a new id.
            response.status_code = status.HTTP_200_OK
            return service.to_model(row)

        job = await job_service.submit(
            session,
            JobKind.MODEL_FIT,
            {**job_identity(caller), **service.fit_payload(row)},
            caller.principal,
            workspace_id=caller.workspace_id,
            queue=JobQueue.COMPUTE,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.get(
    "/models",
    summary="List models",
    responses=problems(400, 401, 403, 422),
)
async def list_models(
    caller: ReadModels,
    database: DatabaseDep,
    filters: ModelFilterDep,
) -> Page[Model]:
    """Filtered, cursor-paginated (`00` §5.2), newest first.

    Factors, bandings and groupings each published a list route and models did not, so the
    only way to find a model whose slug you did not already know was to read the `models`
    table. The endpoint audit reported a complete surface throughout, because it compares
    the specification against the contract and a route in neither is invisible to it —
    the same blind spot `01`'s reference lifecycle fell into.

    **`flags` are not computed here.** FR-205's flag is a read of the dataset
    version's *current* status, one query per model (`flags_for`), so a page of 50 would be
    51 round trips to decorate rows a caller is about to narrow down. Every listed model
    therefore reports `[]`, and `GET /models/{slug}` is where the flag is answered — which
    is also the only place it gates anything.

    Sorted by id descending. Ids are UUIDv7 and therefore time-ordered, so one column gives
    both a stable sort and a unique cursor.
    """
    after = decode_cursor(filters.cursor)

    conditions = [ModelRow.workspace_id == caller.workspace_id]
    if filters.family is not None:
        conditions.append(ModelRow.model_family_slug == filters.family)
    if filters.status is not None:
        conditions.append(ModelRow.status == filters.status.value)

    query = (
        select(ModelRow)
        .where(*conditions)
        .order_by(ModelRow.id.desc())
        .limit(filters.limit + 1)
    )
    if after is not None:
        query = query.where(ModelRow.id < after)

    async with database.session() as session:
        rows = list((await session.execute(query)).scalars())
        total = (
            await session.execute(
                select(func.count()).select_from(
                    select(ModelRow.id).where(*conditions).limit(COUNT_CAP).subquery()
                )
            )
        ).scalar_one()

    # The extra row exists only to answer "is there another page?" and is not returned.
    has_more = len(rows) > filters.limit
    page_rows = rows[: filters.limit]

    return Page[Model](
        items=[service.to_model(row) for row in page_rows],
        next_cursor=encode_cursor(page_rows[-1].id) if has_more and page_rows else None,
        total_estimate=total,
    )


@router.get(
    "/models/{slug}",
    summary="Model artifact",
    responses=problems(401, 403, 404, 422),
)
async def get_model(
    slug: str,
    caller: ReadModels,
    database: DatabaseDep,
    response: Response,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> Model:
    """The artifact, with the `ETag` a lifecycle transition requires (`00` §5.4).

    `flags` are computed here rather than read from a column (FR-205): the flag tracks
    the dataset version's *current* standing, and a model fitted this morning on a version
    invalidated this afternoon must not answer `[]`.
    """
    async with database.session() as session:
        row = await service.load_model(
            session, workspace_id=caller.workspace_id, slug=slug, version=version
        )
        flags = await service.flags_for(
            session, workspace_id=caller.workspace_id, row=row
        )
        response.headers["ETag"] = _model_etag(row)
        return service.to_model(row, flags=flags)


@router.get(
    "/models/{slug}/diagnostics",
    summary="Model diagnostics",
    responses=problems(401, 403, 404, 422),
)
async def get_model_diagnostics(
    slug: str,
    caller: ReadModels,
    database: DatabaseDep,
    version: Annotated[int | None, Query(ge=1)] = None,
    level: Annotated[str | None, Query(min_length=1)] = None,
) -> DiagnosticsRead:
    """The evidence behind a fitted model (FR-170, `02` §5.1), with its `provenance` (FR-2159).

    Read, never recomputed. FR-170 makes diagnostics a product of the fit, so this
    endpoint returns what that fit recorded — a screen that recalculated them would be
    showing numbers no approval could cite.

    `?version=` selects a model version, like `GET /models/{slug}`; the latest without it.

    FR-109's finer-level A/E is part of what is returned (`finer_level_ae`, train and holdout):
    every level of every chained Factor without `?level=`, and with it that level only, for
    each chained Factor that has it. A `level` that is not a level of a chain on the model's
    groupings is `422 VALIDATION_FAILED`. The valid levels are the stored ones, so the
    parameter is a string checked against the artifact, not an enum. It filters what the fit
    stored and computes nothing (FR-170). `null` is a model fitted before the field was
    stored, with or without `level`, and only a refit gives it one (#1870 (b)).
    """
    async with database.session() as session:
        model = await service.load_model(
            session, workspace_id=caller.workspace_id, slug=slug, version=version
        )
        diagnostics = await diagnostics_service.load_diagnostics(
            session, workspace_id=caller.workspace_id, model_id=model.id
        )
        chained = await diagnostics_service.chained_factor_slugs(
            session, workspace_id=caller.workspace_id, model=model
        )
    if level is not None:
        diagnostics = diagnostics_service.select_finer_level(diagnostics, level)
    return provenance.diagnostics_read(diagnostics, model=model, chained_factors=chained)


@router.post(
    "/model-specs/validate",
    summary="Validate a model spec without fitting",
    responses=problems(401, 403, 404, 422),
)
async def validate_model_spec(
    body: ModelSpecValidate,
    caller: FitModels,
    database: DatabaseDep,
    settings: SettingsDep,
) -> SpecValidation:
    """`WF-698` D2: catch the errors before any compute is spent (FR-153).

    **200 with `ok: false`**, not a 4xx, when the spec is merely unfittable. The caller
    asked whether this spec is valid and got a complete answer; a 422 would say the
    *request* was malformed, and `02` §5.3's live validation would then be a form that
    errors on every keystroke while the actuary is still typing.

    A spec naming a dataset version that does not exist is a different thing — a bad
    reference rather than an invalid spec — and is a 404.
    """
    async with database.unit_of_work() as session:
        await _require_evidence(session, body.spec, caller.workspace_id)
        return await spec_service.validate_spec(
            session,
            settings,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            spec=body.spec,
        )


class SubmitModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    change_summary: str = Field(
        min_length=1,
        description="What changed and why (`06` FR-352). An approval with no statement "
        "of what changed asks the approver to derive it from a diff.",
    )


@router.post(
    "/models/{model_id}/submit",
    summary="Submit a model for approval",
    responses=problems(401, 403, 404, 409, 422),
)
async def submit_model(
    model_id: UUID,
    body: SubmitModel,
    caller: SubmitModels,
    database: DatabaseDep,
    response: Response,
    if_match: Annotated[
        str | None, Header(alias="If-Match", description=IF_MATCH_DESCRIPTION)
    ] = None,
) -> Model:
    """`fitted → review`, and the approval request that goes with it (`WF-698` E6/E7).

    **Addressed by id, not by `{slug}?version=`.** Every read route in this module defaults
    the version to the latest, which is right for a read and wrong for a mutation: "submit
    the latest" is exactly the race `If-Match` exists to catch, and defaulting the target
    would build it in below the precondition.

    The precondition is checked **inside the transaction that holds the row lock**: a
    precondition compared against an unlocked read is a precondition that passes against a
    state which has already moved by the time the write lands.
    """
    async with database.unit_of_work() as session:
        row = await service.load_model_by_id(
            session, workspace_id=caller.workspace_id, model_id=model_id, for_update=True
        )
        require_if_match(if_match, _model_etag(row))
        row, _request_row = await service.submit_for_review(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            model_id=model_id,
            change_summary=body.change_summary,
        )
        flags = await service.flags_for(
            session, workspace_id=caller.workspace_id, row=row
        )
        response.headers["ETag"] = _model_etag(row)
        return service.to_model(row, flags=flags)


@router.post(
    "/models/{model_id}/archive",
    summary="Archive a model",
    responses=problems(401, 403, 404, 409, 422),
)
async def archive_model(
    model_id: UUID,
    caller: FitModels,
    database: DatabaseDep,
    response: Response,
    if_match: Annotated[
        str | None, Header(alias="If-Match", description=IF_MATCH_DESCRIPTION)
    ] = None,
) -> Model:
    """`draft | fitted | superseded → archived` — the lifecycle's only end state.

    Not declared in `02` §5.1 before this slice, and added to that table with it: leaving one
    state of a six-state machine unreachable is how a partial machine gets recorded as
    complete. An `approved` model is refused — it is a Rating Version's referent, and the
    operation that removes one names its replacement.
    """
    async with database.unit_of_work() as session:
        row = await service.load_model_by_id(
            session, workspace_id=caller.workspace_id, model_id=model_id, for_update=True
        )
        require_if_match(if_match, _model_etag(row))
        row = await service.archive(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            model_id=model_id,
        )
        response.headers["ETag"] = _model_etag(row)
        return service.to_model(row)


class CompareModels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model_ids: tuple[UUID, ...] = Field(
        min_length=2,
        description="Two or more models fitted on the same holdout (FR-186), in the "
        "order the table should present them.",
    )
    baseline_id: UUID | None = Field(
        default=None,
        description="The model double lift is measured against. Defaults to the first.",
    )


@router.post(
    "/models/compare",
    summary="Compare two or more models on their shared holdout",
    responses=problems(401, 403, 404, 409, 422),
)
async def compare_models_route(
    body: CompareModels,
    caller: FitModels,
    database: DatabaseDep,
    response: Response,
) -> Job:
    """**202** with a Job (`WF-698` E1, FR-186).

    202 rather than 200 because the comparison is work: it reads the holdout and scores every
    candidate over it. `POST /models` draws the same line for the same reason — 202 when work
    starts, 200 when the answer already exists.

    Every comparability rule is answered **here**, before a Job exists: two or more models,
    all fitted, one shared split, a baseline among them. A caller who is refused gets a 409
    naming what differs rather than a failed job twenty seconds later.
    """
    async with database.unit_of_work() as session:
        rows = await comparison_service.request_comparison(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            model_ids=list(body.model_ids),
            baseline_id=body.baseline_id,
        )
        job = await job_service.submit(
            session,
            JobKind.MODEL_COMPARE,
            {
                **job_identity(caller),
                **comparison_service.compare_payload(rows, baseline_id=body.baseline_id),
            },
            caller.principal,
            workspace_id=caller.workspace_id,
            queue=JobQueue.COMPUTE,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.get(
    "/models/comparisons/{comparison_id}",
    summary="A stored model comparison",
    responses=problems(401, 403, 404, 422),
)
async def get_comparison(
    comparison_id: UUID, caller: ReadModels, database: DatabaseDep
) -> ModelComparisonRead:
    """**Added to `02` §5.1 with this slice.** The table declared the `POST` and no `GET`,
    which is a 202 whose artifact nothing can read — complete to the endpoint audit and
    unusable to a caller, the omission `01`'s reference publish lifecycle made in the same
    direction.

    `model:read`, not `model:fit`: producing a comparison spends compute, reading one someone
    else produced does not.
    """
    async with database.session() as session:
        comparison = await comparison_service.load_comparison(
            session, workspace_id=caller.workspace_id, comparison_id=comparison_id
        )
    return provenance.model_comparison_read(comparison)


class RunBacktest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID = Field(
        description="The Dataset Version to measure the model on. Must be validated, and "
        "must not be the version the model was fitted on nor a part of its split "
        "(FR-187) — typically a later period.",
    )


@router.post(
    "/models/{model_id}/backtest",
    summary="Backtest a model against another dataset version",
    responses=problems(401, 403, 404, 409, 422),
)
async def run_backtest(
    model_id: UUID,
    body: RunBacktest,
    caller: FitModels,
    database: DatabaseDep,
    response: Response,
) -> Job:
    """**202** with a Job (FR-187).

    Work, not a lookup: it reads the whole target version and scores every row.

    Every refusal happens **here**, before a Job exists — the model carries a fit result, the
    version is validated, it is not the data the model learned on, and it declares the
    columns the score needs. `request_comparison` set the precedent and the reason: a caller
    refused after the queue hop learns it from a failed job twenty seconds later, which is a
    worse answer to the same question.
    """
    async with database.unit_of_work() as session:
        model, version = await backtest_service.request_backtest(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            model_id=model_id,
            dataset_version_id=body.dataset_version_id,
        )
        spec = model_spec_of(model)
        backtest_service.refuse_missing_columns(
            model=model,
            spec=spec,
            version=version,
            factors=await service.load_factors(
                session, workspace_id=caller.workspace_id, factor_ids=list(spec.factors)
            ),
        )
        job = await job_service.submit(
            session,
            JobKind.MODEL_BACKTEST,
            {**job_identity(caller), **backtest_service.backtest_payload(model, version)},
            caller.principal,
            workspace_id=caller.workspace_id,
            queue=JobQueue.COMPUTE,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.get(
    "/models/backtests/{backtest_id}",
    summary="A stored backtest",
    responses=problems(401, 403, 404, 422),
)
async def get_backtest(
    backtest_id: UUID, caller: ReadModels, database: DatabaseDep
) -> BacktestRead:
    """**Added to `02` §5.1 with this slice** (FR-94).

    The table declared the `POST` and no `GET`, which is a 202 whose artifact nothing can
    fetch — complete to the endpoint audit, since that compares the spec against the
    contract and an endpoint missing from both is in neither, and unusable to every caller.
    The fourth time: FR-139 repaired it for the transparency artifact, FR-186 for
    the comparison, FR-192 for the peril structure.

    By backtest id rather than by model, because unlike `Diagnostics` a model has many —
    one per period it has been measured against. The Job's result carries the id
    (`backtest:{id}`), which is how a caller who has just requested one reaches it.

    `model:read`, not `model:fit`: running a backtest spends compute, reading one someone
    else produced does not.
    """
    async with database.session() as session:
        backtest = await backtest_service.load_backtest(
            session, workspace_id=caller.workspace_id, backtest_id=backtest_id
        )
    return provenance.backtest_read(backtest)

class BuildTransparency(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sample: int = Field(
        default=200_000, ge=1,
        description="Rows the SHAP summary is computed on (FR-134). Persisted on the "
        "artifact with the seed, because a summary computed on a different sample is a "
        "different summary.",
    )


@router.post(
    "/models/{model_id}/transparency",
    summary="Build a transparency artifact for a non-GLM model",
    responses=problems(401, 403, 404, 409, 422),
)
async def build_transparency(
    model_id: UUID,
    body: BuildTransparency,
    caller: FitModels,
    database: DatabaseDep,
    response: Response,
) -> Job:
    """**202** with a Job (FR-132, R3).

    Work, not a lookup: it scores the booster over the modelling population, fits a GLM to
    those predictions and walks every tree for TreeSHAP.

    Both refusals happen **here**, before a Job exists — a model with no fit has nothing to
    explain, and a GLM needs no artifact at all. The second matters more than it looks:
    building one would produce a GLM approximating itself, reporting 100 % fidelity, which
    is worse than no artifact because it reads as evidence.
    """
    async with database.unit_of_work() as session:
        await transparency_service.fitted_gbm_or_refuse(
            session, workspace_id=caller.workspace_id, model_id=model_id
        )
        job = await job_service.submit(
            session,
            JobKind.MODEL_TRANSPARENCY,
            {**job_identity(caller), "model_id": str(model_id), "sample": body.sample},
            caller.principal,
            workspace_id=caller.workspace_id,
            queue=JobQueue.COMPUTE,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.get(
    "/models/{model_id}/transparency",
    summary="A model's transparency artifact",
    responses=problems(401, 403, 404, 422),
)
async def get_transparency(
    model_id: UUID, caller: ReadModels, database: DatabaseDep
) -> TransparencyArtifactRead:
    """**Added to `02` §5.1 with this slice** (FR-139).

    The table declared the `POST` and no `GET` — a 202 whose artifact nothing can read,
    which is complete to the endpoint audit and unusable to a caller. The same omission
    `01`'s reference publish lifecycle made, and the same one the comparison artifact had
    until `#81`.

    The **latest** artifact: FR-132 allows several, and a SHAP summary recomputed on a
    larger sample is a second artifact rather than a correction. An approval cites one by
    id, and that path resolves the row directly.

    `model:read`, not `model:fit`: building an explanation spends compute, reading one does
    not.
    """
    async with database.session() as session:
        artifact = await transparency_service.load_transparency(
            session, workspace_id=caller.workspace_id, model_id=model_id
        )
        return await provenance.transparency_artifact_read(
            session, workspace_id=caller.workspace_id, artifact=artifact
        )


class PredictRows(BaseModel):
    """Rows to score, as records — the shape a caller already has (`02` §5.1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[dict[str, Any], ...] = Field(
        description="One record per risk to score, each carrying the model's factor source "
        "columns and its offset column. At most "
        f"{prediction_service.MAX_PREDICT_ROWS} — this endpoint is dev/debug scale and a "
        "portfolio re-rate is `03`'s batch scoring.",
    )


@router.post(
    "/models/{model_id}/predict",
    summary="Score rows with a fitted model",
    responses=problems(401, 403, 404, 409, 422),
)
async def predict(
    model_id: UUID,
    body: PredictRows,
    caller: ReadModels,
    database: DatabaseDep,
    blob_store: BlobStoreDep,
) -> Prediction:
    """**200**, synchronously (FR-193, FR-194).

    The only compute route in this module that is not a 202. `02` §5.1 marks the others with
    a status code and this one with none, and the distinction is real rather than
    editorial: a fit, a comparison, a backtest and a transparency artifact all read a whole
    dataset version, while this reads at most
    `prediction_service.MAX_PREDICT_ROWS` rows the caller sent in the request. A Job for
    that would be a queue hop, a poll and a blob fetch to return a number the caller could
    have had before the Job row committed.

    Nothing is persisted, so there is nothing to `GET` afterwards — the omission every
    other 202 in this module has had to repair (FR-186, FR-139, FR-192,
    FR-94) does not arise for a route whose answer *is* its response.

    `model:read`: see `prediction_service.predict_rows` for why this one is not `model:fit`.
    """
    async with database.session() as session:
        return await prediction_service.predict_rows(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            model_id=model_id,
            rows=[dict(row) for row in body.rows],
            blob_store=blob_store,
        )


@router.get(
    "/rating-versions",
    summary="List rating versions",
    responses=problems(401, 403),
)
async def list_rating_versions(
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
) -> list[RatingVersion]:
    """The Phase 1b rating versions the demo seeds (FR-440, W7-5).

    A list for the exit demo's guide — the frontend cannot know a rating version's id to
    call the by-id read, and a demo that cannot discover its own seeded artifact is not a
    demo. The full `03` surface stays Phase 2.
    """
    async with database.session() as session:
        rows = (
            await session.execute(
                select(RatingVersionRow)
                .where(RatingVersionRow.workspace_id == caller.workspace_id)
                .order_by(RatingVersionRow.version)
            )
        ).scalars().all()
        return [rating_versions_service.to_schema(row) for row in rows]


@router.get(
    "/rating-versions/{slug}@{version}",
    summary="Get a rating version by its slug@version",
    responses=problems(401, 403, 404, 422),
)
async def get_rating_version_by_ref(
    slug: str,
    version: int,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
) -> RatingVersion:
    """**200** with the version its own `slug@version` names (03 §5.1, RL-1473).

    Registered before the by-id read: `{rating_version_id}` matches any one segment,
    `fremtpl2-demo@1` included, and would answer 422.
    """
    async with database.session() as session:
        row = await rating_versions_service.resolve_rating_version_ref(
            session,
            workspace_id=caller.workspace_id,
            ref=ArtifactRef(type="rating_version", slug=slug, version=version),
        )
        return rating_versions_service.to_schema(row)


@router.get(
    "/rating-versions/{rating_version_id}",
    summary="Get a rating version",
    responses=problems(401, 403, 404),
)
async def get_rating_version(
    rating_version_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
) -> RatingVersion:
    """The Phase 1b rating version the demo seeds (FR-440, OD1).

    One read route for the exit demo: the demo guide links the approved rating version, and
    the full `03` surface stays Phase 2.
    """
    async with database.session() as session:
        row = await rating_versions_service.load_rating_version(
            session, workspace_id=caller.workspace_id, rating_version_id=rating_version_id
        )
        return rating_versions_service.to_schema(row)


@router.post(
    "/rating-versions",
    status_code=status.HTTP_201_CREATED,
    summary="Create a draft rating version",
    responses=problems(401, 403, 422),
)
async def create_rating_version(
    body: RatingVersionCreate,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_WRITE))],
    database: DatabaseDep,
) -> RatingVersion:
    """Create a draft rating version, declaring its algorithm and pins (FR-237).

    Their shape is checked here (422); whether they resolve, and at what maturity, is
    checked at compile (FR-240). A declared mode that the algorithm's `model_call` steps
    contradict is 422 `MODEL_REFERENCE_MODE_INCONSISTENT` (FR-223).
    """
    async with database.unit_of_work() as session:
        row = await rating_versions_service.create_rating_version(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            slug=body.slug,
            dataset_version_id=body.dataset_version_id,
            model_ref=body.model_ref,
            algorithm_ref=body.algorithm_ref,
            pins=body.pins,
            model_reference_mode=body.model_reference_mode,
        )
        return rating_versions_service.to_schema(row)


@router.post(
    "/rating-versions/{rating_version_id}/submit",
    summary="Submit a rating version for approval",
    # 422 is the eighth instance of the class `api/responses.py`'s `problems` docstring
    # names. This route returns one for two independent reasons — a `rating_version_id`
    # that is not a UUID, and `approvals.submit`'s blank-change-summary guard (FR-352),
    # which `test_a_blank_change_summary_cannot_submit_a_rating_version` exercises — and
    # published neither, so a client saw FastAPI's `HTTPValidationError` instead of ours.
    responses=problems(401, 403, 404, 409, 422),
)
async def submit_rating_version(
    rating_version_id: UUID,
    body: RatingVersionSubmit,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_SUBMIT))],
    database: DatabaseDep,
    blob_store: score_api.BlobStoreDep,
    slot: score_api.BundleSlotDep,
) -> RatingVersion:
    """Move a rating version from draft to review, creating an approval request.

    The version must be in draft status. The change summary describes the
    modifications in this version.
    """
    async def load_compiled(ref: ArtifactRef) -> CompiledBundle:
        # `_fetch_bundle`, never `_compiled_for`: the latter degrades to the slot's
        # last-known-good bundle when metadata storage is down, and a governance gate
        # refuses rather than degrades (FR-260; audit finding F5).
        return await score_api._fetch_bundle(
            database, blob_store, slot, database=database, workspace_id=caller.workspace_id,
            ref=ref,
        )

    async with database.unit_of_work() as session:
        row, _ = await rating_versions_service.submit_for_review(
            session,
            workspace_id=caller.workspace_id,
            actor=caller.principal,
            rating_version_id=rating_version_id,
            change_summary=body.change_summary,
            blob_store=blob_store,
            load_compiled=load_compiled,
            expedited=body.expedited,
            expedited_reason=body.expedited_reason,
        )
        await session.refresh(row)
        return rating_versions_service.to_schema(row)


@router.get(
    "/rating-versions/{rating_version_id}/change-summary-draft",
    summary="Draft a rating version's change summary",
    responses=problems(401, 403, 404, 409, 422),
)
async def draft_rating_version_change_summary(
    rating_version_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
    blob_store: score_api.BlobStoreDep,
) -> ChangeSummaryDraft:
    """**200** with the drafted change summary (03 §5.1, FR-242; WF-699 E1; `RL-1498`).

    Built from the structural diff and each re-pinned rate table's diff against the most
    recently approved other version of the same algorithm. Read-only: the actuary edits the
    `text` and sends it as `change_summary` on the submit route. **409**
    `RATING_VERSION_UNPINNED` for a version without an algorithm or pins.
    """
    return await rating_versions_service.draft_change_summary_for(
        database,
        blob_store=blob_store,
        workspace_id=caller.workspace_id,
        rating_version_id=rating_version_id,
    )


@router.post(
    "/rating-versions/{rating_version_id}/compile",
    summary="Compile a rating version to a self-contained Bundle",
    responses=problems(401, 403, 404, 409, 422),
)
async def compile_rating_version(
    rating_version_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_COMPILE))],
    database: DatabaseDep,
    response: Response,
) -> Job:
    """**202** with a Job (`03` §5.1:514, FR-239/240, WK-671 Task 1.2).

    Compilation resolves the pinned algorithm, rate tables, reference tables, custom
    objectives and model to their real content and persists the compiled Bundle as a
    blob — no longer a synchronous 200, since resolving real content can do real I/O.
    Polling the returned Job to completion yields a `JobResult(kind="blob")` whose `ref`
    is the persisted Bundle's content-addressed sha256. **409** `RATING_VERSION_IMMUTABLE`,
    with no Job, unless the version is `draft` (FR-239, RL-1379).
    """
    async with database.unit_of_work() as session:
        row = await rating_versions_service.load_rating_version(
            session, workspace_id=caller.workspace_id, rating_version_id=rating_version_id
        )
        rating_versions_service.require_compilable(row)
        job = await job_service.submit(
            session,
            JobKind.RATING_COMPILE,
            {**job_identity(caller), "rating_version_id": str(rating_version_id)},
            caller.principal,
            workspace_id=caller.workspace_id,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.post(
    "/rating-versions/{rating_version_id}/regression-runs",
    summary="Run the Regression Suite against a rating version",
    responses=problems(401, 403, 404, 422),
)
async def start_regression_run(
    rating_version_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_COMPILE))],
    database: DatabaseDep,
    response: Response,
) -> Job:
    """**202** with a Job (`03` §5.1, FR-260/261, `PL-1205` Task 5).

    The `rating.regression` Job runs the algorithm's current Regression Suite against this
    version's compiled bundle and persists a `RegressionRun` with its case log. A failing
    run ends the Job `failed` (`PROPERTY_ASSERTION_FAILED` or `GOLDEN_QUOTE_MISMATCH`) and
    the run is still recorded; FR-257 limb (1) reads it at submission.
    """
    async with database.unit_of_work() as session:
        await rating_versions_service.load_rating_version(
            session, workspace_id=caller.workspace_id, rating_version_id=rating_version_id
        )
        job = await job_service.submit(
            session,
            JobKind.RATING_REGRESSION,
            {**job_identity(caller), "rating_version_id": str(rating_version_id)},
            caller.principal,
            workspace_id=caller.workspace_id,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Location"] = f"/api/v1/jobs/{job.id}"
        return job


@router.get(
    "/rating-versions/{rating_version_id}/regression-runs",
    summary="List a rating version's regression runs",
    responses=problems(400, 401, 403, 404, 422),
)
async def list_regression_runs(
    rating_version_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Page[RegressionRunSummary]:
    """**200** with a page of run summaries, newest first (`finished_at` desc, `id` desc;
    `03` §5.1, FR-1932). A summary carries no results and no case-log reference — those are
    read per run (FR-1221). **404** for a version outside the caller's workspace; **400**
    `VALIDATION_FAILED` for a cursor that is not a run of this version."""
    async with database.session() as session:
        await rating_versions_service.load_rating_version(
            session, workspace_id=caller.workspace_id, rating_version_id=rating_version_id
        )
        return await regression_runs_service.list_runs(
            session,
            workspace_id=caller.workspace_id,
            rating_version_id=rating_version_id,
            cursor=cursor,
            limit=limit,
        )


async def _load_run(
    database: Database, caller: Caller, rating_version_id: UUID, run_id: UUID
) -> RegressionRunRow:
    async with database.session() as session:
        row = await regression_runs_service.fetch_run(
            session, workspace_id=caller.workspace_id, run_id=run_id
        )
    if row is None or row.rating_version_id != rating_version_id:
        raise PlatformError("NOT_FOUND", "Regression run not found", 404)
    return row


@router.get(
    "/rating-versions/{rating_version_id}/regression-runs/{run_id}",
    summary="Read a regression run",
    responses=problems(401, 403, 404, 422),
)
async def get_regression_run(
    rating_version_id: UUID,
    run_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
) -> RegressionRunRead:
    """The run record, with its `provenance` (FR-2159). A failing property's `counterexample`
    is a quote-input fragment, so the read is `rating:read` and workspace-scoped (NFR-499,
    FR-1221)."""
    row = await _load_run(database, caller, rating_version_id, run_id)
    return provenance.regression_run_read(row)


@router.get(
    "/rating-versions/{rating_version_id}/regression-runs/{run_id}/cases",
    summary="Read a regression run's case log",
    responses=problems(401, 403, 404, 422),
)
async def get_regression_run_cases(
    rating_version_id: UUID,
    run_id: UUID,
    caller: Annotated[Caller, Depends(requires(Perm.RATING_READ))],
    database: DatabaseDep,
    blob_store: score_api.BlobStoreDep,
) -> CasesLog:
    """The run's generated cases and counterexamples — the only route that reads this blob
    (the generic blob route refuses it, FR-1221)."""
    row = await _load_run(database, caller, rating_version_id, run_id)
    async with database.session() as session:
        blob_row = await session.get(BlobRow, row.cases_blob_sha256)
    if blob_row is None:
        raise PlatformError("NOT_FOUND", "Case log not found", 404)
    return CasesLog.model_validate_json(await blob_store.read(to_ref(blob_row)))
