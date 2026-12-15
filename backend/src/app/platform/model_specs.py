"""Validating a Model Spec without fitting it (`02` FR-153, FR-185, §5.1).

The point is **cost**. Every check here is answerable from artifacts the platform already
stores — the version's status and totals, its profile's distinct counts, the factor rows,
the split row — so a spec that cannot be fitted is refused in milliseconds instead of after
a compute job has read a parquet file and run a solver. `WF-698` step D2 is exactly this
moment, and FR-185's "before any compute is spent" is only true if the check itself
spends none.

**Problems are collected, not raised at the first failure.** `02` §5.3 asks the spec
builder for live validation as the form is edited; a validator that stopped at the first
error would turn a ten-factor spec into a ten-round conversation.

The complexity gate is the same function `reserve_model` calls, so `POST /models` and
`POST /model-specs/validate` cannot disagree about whether a spec is acceptable — which
they would within a fortnight if each carried its own copy.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import DatasetSplitRow, DatasetVersionRow, FactorRow, ProfileRow
from app.errors import PlatformError
from app.platform import audit, objectives
from app.platform import settings as settings_service
from app.platform.modelling import resolve_offset_model, resolve_splice_models, to_factor
from model_schema import (
    FITTABLE_OBJECTIVE_STATUSES,
    ColumnProfile,
    DatasetStatus,
    Factor,
    FactorType,
    GbmSpec,
    GlmSpec,
    JobSource,
    ModelSpec,
    ObjectiveBackend,
    Principal,
    Profile,
    ResponseKind,
    SpecProblem,
    SpecProblemKind,
    SpecValidation,
)
from pricing_core.modelling.gbm import SUPPORTED_GBM_OBJECTIVES

__all__ = ["complexity_or_refuse", "enforce_complexity", "validate_spec"]


async def _limits(
    session: AsyncSession, settings: Settings, workspace_id: UUID
) -> tuple[int | None, float | None]:
    """FR-185's two thresholds, or `None` where the workspace sets none.

    `None` is the default and the decision — OQ-580 refused a platform-wide constant,
    so an unset limit means "no gate", not "gate at zero".
    """
    max_factors = await settings_service.resolve(
        session, settings, workspace_id, "modelling.max_factor_count"
    )
    min_exposure = await settings_service.resolve(
        session, settings, workspace_id, "modelling.min_exposure_per_parameter"
    )
    return max_factors.effective_value, min_exposure.effective_value


def _expression_levels(factor: Factor, columns: dict[str, ColumnProfile]) -> int | None:
    """An upper bound on the distinct values of an `expression` Factor, or `None`.

    **The rule: the product, over the factor's source columns, of each column's level
    count** — `distinct_count`, plus one for the null when the column has nulls, because
    `distinct_count` excludes them and an expression may map a null to a value of its own.

    **Why it never undercounts.** An expression is a function of one row's values in its
    source columns (FR-95: "evaluated over dataset columns only"), so it
    cannot take more distinct values than those columns take distinct *combinations*, and
    the product bounds the number of combinations. A pinned Banding (FR-97) maps the
    expression's values onto bands: a function of the values again, so no more bands are
    populated than values exist. A numeric result with no Banding is refused (FR-95
    at creation for a certainly-numeric root, FR-208 at resolution for the rest, both naming
    FR-210), so the bound never has to cover a continuous result.

    **Over-counts, by design.** Correlated columns have fewer combinations than the
    product, and a banding collapses many values to a few. Both over-estimate, which is
    fail-safe: the estimate gates a *refusal*, and an over-count refuses a spec that might
    have fitted, where an under-count lets through one that cannot.

    `None` where a source column is absent from the profile: no count means no bound, and
    the caller refuses rather than guess a number.
    """
    levels = 1
    for name in factor.source_columns:
        column = columns.get(name)
        if column is None:
            return None
        levels *= column.distinct_count + (1 if column.null_count else 0)
    return levels


def _estimated_parameters(factors: list[Factor], profile: Profile | None) -> int:
    """Fitted parameters a spec would spend, from the profile rather than the data.

    A categorical factor spends `levels - 1`; anything else spends 1; the intercept spends
    one more. The level count comes from the stored profile's `distinct_count`, which is
    why this costs nothing — reading the parquet to count them exactly would be the compute
    the gate exists to avoid.

    An **estimate**, and named one. A factor whose banding collapses forty levels into five
    is over-counted here, so the gate is conservative in the direction that refuses a spec
    which would in fact have fitted. The diagnostics record the true count after the fit
    (FR-185), and that is the number a reviewer reads.

    **An expression Factor is counted by `_expression_levels`, never from
    `source_columns[0]`.** The first column alone under-counts a formula over several, and
    an under-count weakens the refusal this estimate feeds (the maintainer, 2026-10-16
    10:42:37, Q1; `LG-1817`). Where that bound is unknown the factor adds the one parameter
    any factor adds and `_unbounded_expressions` reports it so the gate can refuse.
    """
    columns = {c.name: c for c in profile.columns} if profile else {}
    total = 1  # the intercept
    for factor in factors:
        distinct: int | None
        if factor.type is FactorType.EXPRESSION:
            distinct = _expression_levels(factor, columns)
        else:
            source = factor.source_columns[0] if factor.source_columns else factor.slug
            column = columns.get(source)
            distinct = column.distinct_count if column else None
        total += max(distinct - 1, 1) if distinct and distinct > 1 else 1
    return total


def _unbounded_expressions(factors: list[Factor], profile: Profile | None) -> list[str]:
    """Slugs of expression Factors whose level count the profile cannot bound."""
    columns = {c.name: c for c in profile.columns} if profile else {}
    return [
        f.slug
        for f in factors
        if f.type is FactorType.EXPRESSION and _expression_levels(f, columns) is None
    ]


def complexity_or_refuse(
    *,
    factors: list[Factor],
    profile: Profile | None,
    exposure_years: Decimal | None,
    max_factor_count: int | None,
    min_exposure_per_parameter: float | None,
) -> tuple[list[SpecProblem], int, float | None]:
    """The FR-185 gate, shared by spec validation and model reservation.

    Returns the problems it found rather than raising, because `validate_spec` reports a
    list and `reserve_model` turns the same list into a refusal. One implementation, two
    presentations — the alternative is two thresholds that drift.
    """
    problems: list[SpecProblem] = []
    parameters = _estimated_parameters(factors, profile)

    if max_factor_count is not None and len(factors) > max_factor_count:
        problems.append(
            SpecProblem(
                kind=SpecProblemKind.COMPLEXITY_LIMIT,
                subject="modelling.max_factor_count",
                message=(
                    f"the spec declares {len(factors)} factors and this workspace allows "
                    f"{max_factor_count} (FR-185). The limit is a workspace setting, "
                    "not a platform constant — a larger book may warrant raising it."
                ),
            )
        )

    per_parameter: float | None = None
    if exposure_years is not None and parameters > 0:
        per_parameter = float(exposure_years) / parameters
        if min_exposure_per_parameter is not None and per_parameter < min_exposure_per_parameter:
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.COMPLEXITY_LIMIT,
                    subject="modelling.min_exposure_per_parameter",
                    message=(
                        f"about {parameters} parameters over {exposure_years} exposure "
                        f"years is {per_parameter:.1f} per parameter, below this "
                        f"workspace's {min_exposure_per_parameter} (FR-185). The "
                        "parameter count is estimated from the version's profile, so a "
                        "banded factor is counted at its unbanded levels."
                    ),
                )
            )

    if min_exposure_per_parameter is not None:
        # An expression whose levels cannot be bounded makes `parameters` a floor, not an
        # estimate, so the exposure test above proves nothing for it. Refuse — but only
        # where a limit is set: with none there is no gate to weaken (OQ-580).
        for slug in _unbounded_expressions(factors, profile):
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.COMPLEXITY_LIMIT,
                    subject=slug,
                    message=(
                        f"the expression factor {slug!r} reads a column the version's "
                        "profile does not cover, so its level count cannot be bounded and "
                        "the parameter estimate would under-count (FR-185). Profile the "
                        "column, or the spec cannot be checked against "
                        "modelling.min_exposure_per_parameter."
                    ),
                )
            )

    return problems, parameters, per_parameter


async def validate_spec(
    session: AsyncSession,
    settings: Settings,
    *,
    workspace_id: UUID,
    actor: Principal,
    spec: ModelSpec,
) -> SpecValidation:
    """Everything that can refuse this spec, answered before any compute (FR-153).

    Structural rules the *type* already enforces — a Poisson model declaring no offset, a
    Tweedie power outside (1, 2) — are absent here on purpose: `GlmSpec` refuses to be
    constructed at all, so the request never reaches this function. Re-checking them would
    be a second statement of the same rule, and the two would disagree eventually.
    """
    problems: list[SpecProblem] = []

    version = (
        await session.execute(
            select(DatasetVersionRow).where(
                DatasetVersionRow.id == spec.dataset_version_id,
                DatasetVersionRow.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()

    if version is None:
        raise PlatformError(
            "NOT_FOUND",
            "Dataset version not found",
            404,
            f"No version {spec.dataset_version_id} in this workspace. A spec naming a "
            "version that does not exist is not an invalid spec, it is a bad reference.",
        )

    if DatasetStatus(version.status) is not DatasetStatus.VALIDATED:
        problems.append(
            SpecProblem(
                kind=SpecProblemKind.DATASET_NOT_VALIDATED,
                subject=str(version.id),
                message=(
                    f"the version is {version.status!r} and fitting requires 'validated' "
                    "(`01` §1.3, `02` R1). There is no override."
                ),
            )
        )

    factors = await _factors(session, workspace_id, spec)
    found = {f.id for f in factors}
    for factor_id in spec.factors:
        if factor_id not in found:
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.FACTOR_MISSING,
                    subject=str(factor_id),
                    message="the spec pins a factor that does not exist in this workspace.",
                )
            )

    columns = _columns(version)
    for factor in factors:
        if factor.prohibited:
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.FACTOR_PROHIBITED,
                    subject=factor.slug,
                    message=(
                        f"{factor.slug!r} is prohibited: {factor.prohibited_reason}. "
                        "FR-90 refuses it in any Model Spec, and the attempt is "
                        "audited."
                    ),
                )
            )
        missing = [c for c in factor.source_columns if columns and c not in columns]
        if missing:
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.FACTOR_UNRESOLVABLE,
                    subject=factor.slug,
                    message=(
                        f"{factor.slug!r} reads {missing}, which this version does not "
                        "have. FR-87: a Factor is defined against a Dataset and "
                        "resolved against a version, and this is that resolution failing "
                        "— before a job rather than inside one."
                    ),
                )
            )
        if (
            columns
            and factor.type is FactorType.BANDING
            and not missing
            and any(_column_types(version).get(c) == "Boolean" for c in factor.source_columns)
        ):
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.FACTOR_UNRESOLVABLE,
                    subject=factor.slug,
                    message=(
                        f"{factor.slug!r} bands {list(factor.source_columns)}, a Boolean column "
                        "in this version. A Banding cuts a number, and a Boolean source is a "
                        "changed dtype (FR-87), so the fit would refuse it."
                    ),
                )
            )

    # A surrogate's response is another model's prediction, not a column the version has
    # (FR-137, FR-141). Reporting it missing would tell an analyst their
    # approximation was broken because it is an approximation.
    surrogate = isinstance(spec, GlmSpec) and spec.approximates_model_id is not None
    if columns and not surrogate and spec.response_column not in columns:
        problems.append(
            SpecProblem(
                kind=SpecProblemKind.RESPONSE_MISSING,
                subject=spec.response_column,
                message="the response column is not in this version.",
            )
        )
    if (
        columns
        and spec.offset.kind in {"log_column", "column"}
        and str(spec.offset.column) not in columns
    ):
        problems.append(
            SpecProblem(
                kind=SpecProblemKind.OFFSET_MISSING,
                subject=str(spec.offset.column),
                message=(
                    "the offset column is not in this version. A frequency model fitted "
                    "without its exposure offset is wrong in a way that looks reasonable."
                ),
            )
        )
    # A present offset column whose recorded type is Boolean is reported under OFFSET_MISSING too.
    # The kind's name says "missing" and this column is present: the closed problem-kind set has no
    # kind for an offset that is not a number, so the message says which it is.
    if (
        columns
        and spec.offset.kind in {"log_column", "column"}
        and _column_types(version).get(str(spec.offset.column)) == "Boolean"
    ):
        problems.append(
            SpecProblem(
                kind=SpecProblemKind.OFFSET_MISSING,
                subject=str(spec.offset.column),
                message=(
                    "the offset column is a Boolean column in this version; a model with an offset "
                    "requires its offset column as a number."
                ),
            )
        )

    # A `kind="model"` offset is another model's linear predictor (FR-116): the ref
    # must resolve to a fitted GLM in this workspace whose link is the new spec's. Every
    # refusal the resolver names is reported as the ref's problem here, before a Job
    # exists — `WF-698` D2's rule applied to offsets-from-model. The message carries the
    # resolver's code (`MODEL_OFFSET_REF_INVALID` for a source that has a model offset of its
    # own: version 1 supports one level, #1943), because a problem has no field for one.
    if isinstance(spec, GlmSpec) and spec.offset.kind == "model":
        try:
            await resolve_offset_model(
                session,
                workspace_id=workspace_id,
                ref=str(spec.offset.offset_model_ref),
                caller_link=spec.link,
            )
        except PlatformError as exc:
            problems.append(
                SpecProblem(
                    kind=SpecProblemKind.MODEL_OFFSET_UNRESOLVABLE,
                    subject=str(spec.offset.offset_model_ref),
                    message=f"the offset model cannot be used ({exc.code}): {exc.detail}",
                )
            )

    problems.extend(_loss_treatment_problems(spec, columns))
    if spec.loss_treatment.kind == "spliced":
        # FR-127 item 2: the same resolver the fit calls, so a splice that would be refused at
        # fit is reported here, before a Job exists, under the same code.
        try:
            await resolve_splice_models(session, workspace_id=workspace_id, spec=spec)
        except PlatformError as exc:
            problems.extend(_unsupported("loss_treatment", f"{exc.code}: {exc.detail}"))
    problems.extend(await _objective_problems(session, workspace_id, spec))
    problems.extend(await _split_problems(session, workspace_id, spec))

    profile = await _profile(session, workspace_id, spec.dataset_version_id)
    max_factors, min_exposure = await _limits(session, settings, workspace_id)
    complexity, parameters, per_parameter = complexity_or_refuse(
        factors=factors,
        profile=profile,
        exposure_years=_exposure(version),
        max_factor_count=max_factors,
        min_exposure_per_parameter=min_exposure,
    )
    problems.extend(complexity)

    if complexity:
        # FR-185 requires the refusal to be audited. Only the complexity refusal: a
        # spec that names a missing column is a typo, and auditing every keystroke of a
        # form with live validation would bury the governance events in noise.
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=actor,
            source=JobSource.API,
            action="model_spec.refused_for_complexity",
            entity_ref=f"model_family:{spec.model_family_slug}",
            after={
                "factor_count": len(factors),
                "estimated_parameter_count": parameters,
                "exposure_per_parameter": per_parameter,
                "max_factor_count": max_factors,
                "min_exposure_per_parameter": min_exposure,
            },
        )

    return SpecValidation(
        ok=not problems,
        problems=tuple(problems),
        factor_count=len(factors),
        estimated_parameter_count=parameters,
        exposure_per_parameter=per_parameter,
        max_factor_count=max_factors,
        min_exposure_per_parameter=min_exposure,
    )


def _loss_treatment_problems(spec: ModelSpec, columns: set[str]) -> list[SpecProblem]:
    """FR-127 item 10's refusals of an `excess` treatment that `fit_*` would raise, asked before a
    Job exists. A problem has no field for a code, so each message carries it, as the offset
    resolver's does (`MODEL_OFFSET_REF_INVALID`). Mirrors `pricing_core.modelling.loss_treatment`
    and stays in step with it: a check the fit makes and this does not is a spec that validates
    and then fails."""
    treatment = spec.loss_treatment
    if treatment.kind == "spliced" and spec.response is not ResponseKind.CLAIM_SEVERITY:
        return _unsupported(
            "loss_treatment",
            "LOSS_TREATMENT_RESPONSE_UNSUPPORTED: a `spliced` loss treatment applies to a "
            "severity response only (FR-127 item 2).",
        )
    if treatment.kind != "excess":
        return []
    if spec.response not in {ResponseKind.CLAIM_SEVERITY, ResponseKind.BURNING_COST}:
        return _unsupported(
            "loss_treatment",
            "LOSS_TREATMENT_RESPONSE_UNSUPPORTED: an `excess` loss treatment applies to a "
            "severity or a burning-cost response only (FR-127 item 3).",
        )
    if spec.response is ResponseKind.BURNING_COST:
        column = treatment.claim_count_column
        if column is None:
            return _unsupported(
                "loss_treatment.claim_count_column",
                "LOSS_TREATMENT_CLAIM_COUNT_MISSING: an `excess` loss treatment on a burning-cost "
                "response needs its `claim_count_column` (FR-127 item 3).",
            )
        if columns and column not in columns:
            return _unsupported(
                "loss_treatment.claim_count_column",
                "LOSS_TREATMENT_CLAIM_COUNT_MISSING: this version does not have the declared "
                "`claim_count_column` (FR-127 item 3).",
            )
    return []


def _unsupported(subject: str, message: str) -> list[SpecProblem]:
    return [
        SpecProblem(
            kind=SpecProblemKind.OBJECTIVE_UNSUPPORTED, subject=subject, message=message
        )
    ]


async def _custom_objective_problems(
    session: AsyncSession, workspace_id: UUID, spec: GbmSpec
) -> list[SpecProblem]:
    """Every reason `fit_gbm` would refuse a Custom Objective, asked before a Job exists.

    **These mirror `pricing_core.modelling.gbm`'s checks deliberately and must stay in step
    with them.** That is the division this module's own docstring already states: the
    validator answers "may this be fitted?" and the fit is the backstop for a spec that was
    valid when it was validated. A check the fit makes and this does not is a spec that
    validates and then fails — the thing `WF-698` D2 exists to prevent.

    Not mirrored: `fit_gbm`'s ref-mismatch guard. It compares the artifact handed to the fit
    against the ref the spec names, and exists because `pricing-core` cannot read the store
    (ADR-703). Here the artifact is fetched *by* that ref, so the two cannot disagree.

    A ref that resolves to nothing is a **problem, not a 404** — the same treatment
    `_offset_problems` gives an unresolvable offset model twenty lines above, and the same
    reason: `02` §5.1 reserves 404 for a spec naming a *dataset version* that does not
    exist, and a spec that merely cannot be fitted "is not a bad request".
    """
    ref = str(spec.objective.ref)
    try:
        objective = await objectives.resolve_ref(
            session, workspace_id=workspace_id, ref=ref
        )
    except PlatformError as exc:
        return _unsupported(ref, f"the Custom Objective cannot be used: {exc.detail}")

    if objective.status not in FITTABLE_OBJECTIVE_STATUSES:
        fittable = ", ".join(sorted(s.value for s in FITTABLE_OBJECTIVE_STATUSES))
        return _unsupported(
            ref,
            f"Custom Objective {ref} is {objective.status.value} (`02` R4, FR-163). "
            f"A fit may use one that is {fittable}.",
        )

    if spec.response is None:
        return _unsupported(
            ref,
            "the spec names a Custom Objective and declares no `response` "
            "(FR-153). A builtin objective names its own family; a custom one does "
            "not, so the response is what the applicability check and the diagnostics "
            "deviance are both read from, and neither may be guessed.",
        )

    if spec.response not in objective.applicability.responses:
        allowed = ", ".join(sorted(r.value for r in objective.applicability.responses))
        return _unsupported(
            ref,
            f"Custom Objective {ref} declares applicability to {allowed} and the spec "
            f"models {spec.response.value} (FR-153).",
        )

    backend = ObjectiveBackend(spec.model_type)
    if backend not in objective.applicability.backends:
        allowed = ", ".join(sorted(b.value for b in objective.applicability.backends))
        return _unsupported(
            ref,
            f"Custom Objective {ref} declares applicability to {allowed} and the spec "
            f"fits with {backend.value} (FR-153).",
        )

    return []


async def _objective_problems(
    session: AsyncSession, workspace_id: UUID, spec: ModelSpec
) -> list[SpecProblem]:
    """FR-153's *objective applicability* half, for the GBM arm.

    `fit_gbm` refuses these too, and that is not a duplicate rule: this answers
    "may this be fitted?" before a Job exists, which is what `WF-698` D2 asks for and what
    `02` §5.3's live validation renders. The fit-time refusal is the backstop for a spec
    that was valid when it was validated and reached the worker anyway.

    A GLM's equivalent lives on the type — `GlmSpec` refuses a Tweedie power outside
    (1, 2) — so there is nothing to restate here for that arm.
    """
    if not isinstance(spec, GbmSpec):
        return []
    if spec.objective.kind == "custom":
        return await _custom_objective_problems(session, workspace_id, spec)
    if str(spec.objective.name) not in SUPPORTED_GBM_OBJECTIVES:
        return [
            SpecProblem(
                kind=SpecProblemKind.OBJECTIVE_UNSUPPORTED,
                subject=str(spec.objective.name),
                message=(
                    f"{spec.objective.name!r} is outside FR-120's set "
                    f"({', '.join(sorted(SUPPORTED_GBM_OBJECTIVES))})."
                ),
            )
        ]
    return []


async def _factors(
    session: AsyncSession, workspace_id: UUID, spec: ModelSpec
) -> list[Factor]:
    if not spec.factors:
        return []
    rows = (
        await session.execute(
            select(FactorRow).where(
                FactorRow.workspace_id == workspace_id, FactorRow.id.in_(list(spec.factors))
            )
        )
    ).scalars()
    return [to_factor(row) for row in rows]


def _columns(version: DatasetVersionRow) -> set[str]:
    """Column names the version carries, from its recorded schema rather than its data."""
    names: set[str] = set()
    for entry in version.tables or []:
        names.update((entry.get("arrow_schema") or {}).keys())
    return names


def _column_types(version: DatasetVersionRow) -> dict[str, str]:
    """Each column's recorded type name, from the version's recorded schema (`str(dtype)`)."""
    types: dict[str, str] = {}
    for entry in version.tables or []:
        types.update(entry.get("arrow_schema") or {})
    return types


def _exposure(version: DatasetVersionRow) -> Decimal | None:
    """The version's recorded exposure, as `Decimal` (FR-10)."""
    totals = version.totals or {}
    raw = totals.get("exposure_years")
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):  # pragma: no cover - defensive
        return None


async def _profile(
    session: AsyncSession, workspace_id: UUID, version_id: UUID
) -> Profile | None:
    row = (
        await session.execute(
            select(ProfileRow)
            .where(
                ProfileRow.workspace_id == workspace_id,
                ProfileRow.dataset_version_id == version_id,
            )
            .order_by(ProfileRow.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return Profile.model_validate(row.body) if row is not None else None


async def _split_problems(
    session: AsyncSession, workspace_id: UUID, spec: ModelSpec
) -> list[SpecProblem]:
    """The split must exist and name two real parts (FR-76, FR-183).

    Checked here rather than only in the fit handler because the handler's refusal arrives
    after the Job has been queued, accepted and started — a `202` followed by a failure is
    a worse answer to "is this spec valid?" than a `200` saying no.
    """
    if spec.split_ref is None:
        return [
            SpecProblem(
                kind=SpecProblemKind.SPLIT_MISSING,
                message=(
                    "the spec names no split, so the fit would have no holdout. "
                    "FR-183 makes a diagnostic reported without its holdout "
                    "counterpart a defect, and `02` §4.8 makes diagnostics the condition "
                    "of reaching `fitted`."
                ),
            )
        ]

    ref = spec.split_ref
    split = (
        await session.execute(
            select(DatasetSplitRow).where(
                DatasetSplitRow.id == ref.split_artifact_id,
                DatasetSplitRow.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if split is None:
        return [
            SpecProblem(
                kind=SpecProblemKind.SPLIT_INVALID,
                subject=str(ref.split_artifact_id),
                message="the spec names a split that does not exist in this workspace.",
            )
        ]

    missing = [p for p in (ref.train_part, ref.holdout_part) if p not in split.parts]
    if missing:
        return [
            SpecProblem(
                kind=SpecProblemKind.SPLIT_INVALID,
                subject=split.name,
                message=(
                    f"split {split.name!r} defines {sorted(split.parts)} and the spec asks "
                    f"for {missing}."
                ),
            )
        ]
    return []


async def enforce_complexity(
    session: AsyncSession,
    settings: Settings,
    *,
    workspace_id: UUID,
    actor: Principal,
    spec: ModelSpec,
) -> None:
    """Refuse a breaching spec before a Job is queued (FR-185).

    `POST /models`' half of the gate. It runs the **same** `complexity_or_refuse` that
    `validate_spec` reports, so a spec the validator called acceptable cannot be refused
    here — the failure mode of two thresholds maintained separately.

    Only the complexity rules. `reserve_model` already answers R1 and the prohibited-factor
    rule with their own error codes, and re-answering them here would change what a caller
    sees for reasons that have nothing to do with this requirement.
    """
    max_factors, min_exposure = await _limits(session, settings, workspace_id)
    if max_factors is None and min_exposure is None:
        # The default. No limits set means no gate, so nothing is read and nothing is
        # audited — FR-185's unset default costs a settings lookup and stops.
        return

    version = (
        await session.execute(
            select(DatasetVersionRow).where(
                DatasetVersionRow.id == spec.dataset_version_id,
                DatasetVersionRow.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if version is None:  # pragma: no cover - reserve_model refuses first
        return

    factors = await _factors(session, workspace_id, spec)
    problems, parameters, per_parameter = complexity_or_refuse(
        factors=factors,
        profile=await _profile(session, workspace_id, spec.dataset_version_id),
        exposure_years=_exposure(version),
        max_factor_count=max_factors,
        min_exposure_per_parameter=min_exposure,
    )
    if not problems:
        return

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="model_spec.refused_for_complexity",
        entity_ref=f"model_family:{spec.model_family_slug}",
        after={
            "factor_count": len(factors),
            "estimated_parameter_count": parameters,
            "exposure_per_parameter": per_parameter,
            "max_factor_count": max_factors,
            "min_exposure_per_parameter": min_exposure,
        },
    )
    raise PlatformError(
        "MODEL_SPEC_EXCEEDS_COMPLEXITY_LIMIT",
        "This model spec exceeds the workspace's complexity limits",
        422,
        " ".join(p.message for p in problems),
    )
