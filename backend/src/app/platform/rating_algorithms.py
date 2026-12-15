"""Rating Algorithm persistence and save-time validation (03 §4.1, slice W9-2).

A saved algorithm is stored as its validated JSON content. Save-time validation runs
before a row is written: the shape's own invariants (FR-212) and the deeper checks
in `pricing_core.rating.compile.validate_algorithm` (FR-216/227/273/274/275/276).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ModelRow, RatingAlgorithmRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import audit
from app.platform.model_rows import model_spec_of
from app.platform.modelling import load_factors
from app.platform.perils import load_structure_by_ref
from app.platform.transformations import load_bandings
from model_schema import (
    ArtifactRef,
    FieldError,
    GbmSpec,
    GraphCycleError,
    GraphUnresolvedRefError,
    JobSource,
    Principal,
    RatingAlgorithmDraft,
    ValidationIssue,
)
from model_schema.perils import PerilComponent
from model_schema.rating import (
    AlgorithmDiff,
    AlgorithmValidationReport,
    RatingAlgorithm,
    RatingModelCallStep,
    RatingStepBase,
    diff_algorithms,
    graph_invariant_issues,
)
from pricing_core.modelling.factors import (
    consumed_features,
    gbm_transformed_factors,
    required_model_inputs,
)
from pricing_core.rating.compile import (
    bool_fed_numeric_inputs,
    bool_input_type_mismatch,
    numeric_model_inputs,
    peril_model_refs,
    producer_types,
    refuse_control_in_features,
    validate_algorithm,
)
from pricing_core.rating.stored_payload import validated
from pricing_core.safe_error import CodedError, safe_error_detail

__all__ = [
    "create_algorithm",
    "diff_between",
    "get_algorithm",
    "graph_validation_error",
    "raise_first_issue",
    "validate_draft",
]


def graph_validation_error(exc: ValidationError, *, artifact: str) -> PlatformError:
    """Map a shape refusal to its named code, rather than Pydantic's generic 422.

    The shapes enforce the graph invariants (FR-212) in their own validators and raise a
    typed signal (`GraphCycleError`, `GraphUnresolvedRefError`); the code is chosen by that
    class, in `exc.errors()`, and never by the message text, which echoes the input.
    `artifact` names the thing in the two strings that say what it is ("rating algorithm",
    "sub-graph"); every other string is fixed. One mapping for both artifacts, never a copy.
    """
    raised = [
        error["ctx"]["error"]
        for error in exc.errors()
        if error["type"] == "value_error" and "error" in error.get("ctx", {})
    ]
    if any(isinstance(error, GraphCycleError) for error in raised):
        return PlatformError(
            "RATING_GRAPH_CYCLIC",
            "Rating graph is cyclic",
            422,
            f"A {artifact} is a directed acyclic graph (FR-212).",
        )
    if any(isinstance(error, GraphUnresolvedRefError) for error in raised):
        return PlatformError(
            "RATING_GRAPH_UNRESOLVED_REF",
            "Rating graph references an undefined value",
            422,
            "Every consumed value is produced by a step (FR-212).",
        )
    # FD-1589 row 4: an `InputFreeError` is kept and any other value error is dropped, so the
    # 422 states the rule, never the step id, value name or port the caller submitted. Where it
    # is, is the validate route's report (RL-1474).
    return PlatformError(
        "VALIDATION_FAILED",
        f"{artifact.capitalize()} is invalid",
        422,
        safe_error_detail(exc) or type(exc).__name__,
    )


def _parse_algorithm(content: dict[str, Any]) -> RatingAlgorithm:
    """Parse the submitted JSON, mapping a shape-invariant refusal to its named code."""
    try:
        return RatingAlgorithm.model_validate(content)
    except ValidationError as exc:
        raise graph_validation_error(exc, artifact="rating algorithm") from exc


def raise_first_issue(issues: list[ValidationIssue]) -> None:
    """Refuse on the first validation issue, with its own code; return on an empty list."""
    if not issues:
        return
    issue = issues[0]
    # The step is the caller's own artifact: it is returned in `errors[]` and is in no text a Job,
    # a log or an audit row keeps (NFR-499, #1712 S7c); `issue.message` is a literal.
    where = ".".join(
        part
        for part in (f"steps.{issue.step_id}" if issue.step_id else None, issue.field)
        if part
    )
    raise PlatformError(
        issue.code,
        issue.code.replace("_", " ").title(),
        422,
        issue.message,
        errors=(FieldError(field=where or "algorithm", code=issue.code, message=issue.message),),
    )


def _issues_to_error(algorithm: RatingAlgorithm) -> None:
    """Refuse an algorithm whose deeper checks fail, naming the first issue."""
    raise_first_issue(validate_algorithm(algorithm))


async def _accepted_feature_map_values(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef, seen: set[str]
) -> set[str] | None:
    """What a `model_call`'s `feature_map` may name for `ref`: its Model's required inputs
    (`required_model_inputs`, FR-222 as amended) plus the column its spec declares as the
    offset (R2), plus a model-offset source's own (DP-3 (a)). `None` when the Model does not
    exist yet (R1): an algorithm saves before its models do, and compile refuses a missing pin.
    """
    if str(ref) in seen:
        return set()
    seen.add(str(ref))
    row = await session.scalar(
        select(ModelRow).where(
            ModelRow.workspace_id == workspace_id,
            ModelRow.model_family_slug == ref.slug,
            ModelRow.version == ref.version,
        )
    )
    if row is None:
        return None
    spec = model_spec_of(row)
    factors = await load_factors(session, workspace_id=workspace_id, factor_ids=list(spec.factors))
    # FR-88 / FR-240 at save (WK-2113 S3, B2 (i)): the same closure test compile runs, so a model
    # fitted on a `control` Factor (or an interaction crossing one) is refused here, with the
    # Factor named, instead of being mapped (save used to REQUIRE the control operand as an
    # input). Compile stays the gate of record: a model absent at save returns `None` above.
    try:
        refuse_control_in_features(str(ref), row.fit_result, factors, factors)
    except CodedError as error:
        raise PlatformError(
            "CONTROL_FACTOR_IN_RATEABLE_PATH",
            "A model_call's model prices on a control-intent Factor",
            422,
            str(error).partition(": ")[2],
        ) from None
    feature_order = consumed_features(row.fit_result)
    accepted = set(required_model_inputs(factors, feature_order))
    offset = spec.offset
    if offset.kind in ("log_column", "column") and offset.column is not None:
        accepted.add(offset.column)
    if offset.kind == "model" and offset.offset_model_ref is not None:
        source = await _accepted_feature_map_values(
            session, workspace_id, ArtifactRef.model_validate(offset.offset_model_ref), seen
        )
        accepted |= source or set()
    return accepted


async def _component_model_refs(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef
) -> list[ArtifactRef] | None:
    """A Peril Structure's distinct component model refs, in peril order, the excess model of a
    `separate_model` peril among them (`peril_model_refs`, FR-189); `None` when the structure
    does not exist yet (R1)."""
    row = await load_structure_by_ref(
        session, workspace_id=workspace_id, slug=ref.slug, version=ref.version
    )
    if row is None:
        return None
    components: list[ArtifactRef] = []
    for raw in row.perils:
        peril = validated(
            PerilComponent, raw, artifact=f"peril_structure:{row.slug}@{row.version}"
        )
        for model_ref in peril_model_refs(peril):
            if model_ref not in components:
                components.append(model_ref)
    return components


async def _accepted_by_a_component(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef
) -> set[str] | None:
    """What a `peril_structure_ref` step's `feature_map` may name: the UNION of what each
    component model accepts (`RL-1459` DP-A3-7 (a)). One map feeds every component, and the
    frequency GLM's offset column is not a severity input, so a value passes when at least one
    component accepts it. `None` when the structure, or any of its components, does not exist
    yet (R1): then no value can be judged, and compile refuses a missing pin.
    """
    components = await _component_model_refs(session, workspace_id, ref)
    if components is None:
        return None
    seen: set[str] = set()
    accepted: set[str] = set()
    for model_ref in components:
        values = await _accepted_feature_map_values(session, workspace_id, model_ref, seen)
        if values is None:
            return None
        accepted |= values
    return accepted


async def _gbm_transformed_factor_slugs(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef
) -> list[str]:
    """The `slug (type)` of each transformed (non-IDENTITY) Factor of `ref`, when `ref` is a GBM.

    Empty for a GLM or an EBM, for a GBM with only plain Factors, and for a Model that does
    not exist yet (R1: an algorithm saves before its models do; compile refuses it).
    """
    row = await session.scalar(
        select(ModelRow).where(
            ModelRow.workspace_id == workspace_id,
            ModelRow.model_family_slug == ref.slug,
            ModelRow.version == ref.version,
        )
    )
    if row is None:
        return []
    spec = model_spec_of(row)
    if not isinstance(spec, GbmSpec):
        return []
    factors = await load_factors(session, workspace_id=workspace_id, factor_ids=list(spec.factors))
    return [f"{factor.slug} ({factor.type.value})" for factor in gbm_transformed_factors(factors)]


async def _refuse_gbm_transformed_factors(
    session: AsyncSession, workspace_id: UUID, step: RatingModelCallStep
) -> None:
    """FR-222 as amended 2026-10-16: a `model_call` may not pin a GBM with a transformed
    (non-IDENTITY) Factor (`MODEL_CALL_GBM_TRANSFORMED_FACTOR`, 422). A Peril Structure is
    checked on each component model; one that does not exist yet saves, and compile refuses
    it."""
    if step.model_ref is not None:
        models: list[ArtifactRef] = [step.model_ref]
    else:
        assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
        models = await _component_model_refs(session, workspace_id, step.peril_structure_ref) or []
    for model_ref in models:
        named = await _gbm_transformed_factor_slugs(session, workspace_id, model_ref)
        if named:
            raise PlatformError(
                "MODEL_CALL_GBM_TRANSFORMED_FACTOR",
                "A model_call cannot score a GBM fitted on transformed Factors",
                422,
                f"Step {step.step_id!r} pins {model_ref}, a GBM fitted on transformed Factors "
                f"[{', '.join(named)}], which a model_call cannot score: a GBM is fitted on the "
                "Factors' transformed values and the Bundle carries only the raw inputs "
                "(FR-222, FR-240).",
            )


async def check_model_call_feature_maps(
    session: AsyncSession, workspace_id: UUID, steps: Sequence[RatingStepBase]
) -> None:
    """FR-222 as amended (PL-1464 item 13, R1 to R5): a `feature_map` value that is neither a
    pinned Model's required input nor its offset column is refused with
    `MODEL_CALL_FEATURE_MAP_INVALID` (422) before anything is written.

    A `peril_structure_ref` step is checked against the union of its component models
    (`PL-1465` item 16, `RL-1459` DP-A3-7 (a)).

    **Membership only, not completeness**: an unmapped Factor is compile's to refuse (PL 9494).

    The same pass refuses a pinned GBM with a transformed (non-IDENTITY) Factor, with
    `MODEL_CALL_GBM_TRANSFORMED_FACTOR` (FR-222 as amended 2026-10-16), whatever the map says.
    """
    for step in steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        await _refuse_gbm_transformed_factors(session, workspace_id, step)
        if step.model_ref is not None:
            subject, whose = step.model_ref, "Factor slugs or its offset column"
            accepted = await _accepted_feature_map_values(session, workspace_id, subject, set())
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            subject = step.peril_structure_ref
            whose = "component models' Factor slugs or offset columns"
            accepted = await _accepted_by_a_component(session, workspace_id, subject)
        if accepted is None:
            continue
        for graph_name, value in step.feature_map.items():
            if value not in accepted:
                raise PlatformError(
                    "MODEL_CALL_FEATURE_MAP_INVALID",
                    "A model_call feature_map names something its model does not take",
                    422,
                    f"Step {step.step_id!r} maps {graph_name!r} to {value!r}, which is not one "
                    f"of {subject}'s {whose} "
                    f"({sorted(accepted)}). A feature_map names the model's own vocabulary, "
                    "not a raw dataset column (FR-222).",
                )


async def _numeric_inputs_at_save(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef, seen: set[str]
) -> set[str]:
    """The inputs `ref` takes as a number (compile's `numeric_model_inputs`), its offset
    model's included; empty for a Model that does not exist yet (R1: an algorithm saves before
    its models do, and compile, the gate of record, checks it then)."""
    if str(ref) in seen:
        return set()
    seen.add(str(ref))
    row = await session.scalar(
        select(ModelRow).where(
            ModelRow.workspace_id == workspace_id,
            ModelRow.model_family_slug == ref.slug,
            ModelRow.version == ref.version,
        )
    )
    if row is None or row.fit_result is None:
        return set()
    spec = model_spec_of(row)
    factors = await load_factors(session, workspace_id=workspace_id, factor_ids=list(spec.factors))
    bandings = await load_bandings(
        session, workspace_id=workspace_id, ids=[f.banding_id for f in factors if f.banding_id]
    )
    offset = spec.offset
    column = offset.column if offset.kind in ("log_column", "column") else None
    numeric = numeric_model_inputs(
        row.fit_result, factors, bandings.values(), offset_column=column
    )
    if offset.kind == "model" and offset.offset_model_ref is not None:
        source = ArtifactRef.model_validate(offset.offset_model_ref)
        numeric |= await _numeric_inputs_at_save(session, workspace_id, source, seen)
    return numeric


async def check_model_call_input_types_at_save(
    session: AsyncSession, workspace_id: UUID, algorithm: RatingAlgorithm
) -> None:
    """FR-227 at save for a `model_call`'s inputs: a `bool` producer mapped onto an input the
    pinned model takes as a number is refused with `RATING_TYPE_MISMATCH` (422), the pair
    compile refuses (FR-240). A peril structure's components are checked each; a model or
    structure that does not exist yet saves, and compile refuses it then."""
    declared = {field.name: field.type.value for field in algorithm.input_contract}
    types = producer_types(algorithm.steps, declared)
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            models: list[ArtifactRef] = [step.model_ref]
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = step.peril_structure_ref
            models = await _component_model_refs(session, workspace_id, structure) or []
        for model_ref in models:
            numeric = await _numeric_inputs_at_save(session, workspace_id, model_ref, set())
            for name, slug in bool_fed_numeric_inputs(types, step.feature_map, numeric):
                message = bool_input_type_mismatch(step.step_id, name, slug, str(model_ref))
                raise PlatformError(
                    "RATING_TYPE_MISMATCH",
                    "Rating Type Mismatch",
                    422,
                    message,
                    errors=(
                        FieldError(
                            field=f"steps.{step.step_id}.feature_map.{name}",
                            code="RATING_TYPE_MISMATCH",
                            message=message,
                        ),
                    ),
                )


async def create_algorithm(
    database: Database,
    workspace_id: UUID,
    actor: Principal,
    content: dict[str, Any],
) -> RatingAlgorithmRow:
    """Parse, validate, and persist a rating algorithm (03 §5.1).

    A conflicting (slug, version) is refused as a conflict; save-time validation runs
    before the row is written.
    """
    assert actor.id is not None
    algorithm = _parse_algorithm(content)
    _issues_to_error(algorithm)

    async with database.unit_of_work() as session:
        await check_model_call_feature_maps(session, workspace_id, algorithm.steps)
        await check_model_call_input_types_at_save(session, workspace_id, algorithm)
        existing = await session.scalar(
            select(RatingAlgorithmRow).where(
                RatingAlgorithmRow.workspace_id == workspace_id,
                RatingAlgorithmRow.slug == algorithm.slug,
                RatingAlgorithmRow.version == algorithm.version,
            )
        )
        if existing is not None:
            raise PlatformError(
                "VALIDATION_FAILED",
                "Rating algorithm version already exists",
                409,
                f"{algorithm.slug}@{algorithm.version} already exists in this workspace.",
            )
        previous = await session.scalar(
            select(RatingAlgorithmRow)
            .where(
                RatingAlgorithmRow.workspace_id == workspace_id,
                RatingAlgorithmRow.slug == algorithm.slug,
            )
            .order_by(RatingAlgorithmRow.version.desc())
            .limit(1)
        )
        row = RatingAlgorithmRow(
            workspace_id=workspace_id,
            slug=algorithm.slug,
            version=algorithm.version,
            content=content,
            created_by=actor.id,
        )
        session.add(row)
        await session.flush()
        # NFR-498: algorithm versions are numbered by the client, so the state replaced is the
        # slug's highest-numbered existing version, `None` for its first (RL-1515 DP-3).
        await audit.record(
            session,
            workspace_id=workspace_id,
            actor=actor,
            source=JobSource.API,
            action="rating_algorithm.created",
            entity_ref=f"rating_algorithm:{algorithm.slug}@{algorithm.version}",
            before=None if previous is None else previous.content,
            after=content,
        )
        return row


async def get_algorithm(
    database: Database, workspace_id: UUID, slug: str, version: int
) -> RatingAlgorithm:
    """Load one algorithm version by its canonical `slug@version`."""
    async with database.session() as session:
        row = await session.scalar(
            select(RatingAlgorithmRow).where(
                RatingAlgorithmRow.workspace_id == workspace_id,
                RatingAlgorithmRow.slug == slug,
                RatingAlgorithmRow.version == version,
            )
        )
    if row is None:
        raise PlatformError(
            "NOT_FOUND",
            "Rating algorithm not found",
            404,
            f"No rating algorithm {slug}@{version} in this workspace.",
        )
    return validated(RatingAlgorithm, row.content, artifact=f"rating_algorithm:{slug}@{version}")


async def diff_between(
    database: Database, workspace_id: UUID, slug: str, version: int, against: int
) -> AlgorithmDiff:
    """The structural diff between two versions of one algorithm (FR-219)."""
    current = await get_algorithm(database, workspace_id, slug, version)
    base = await get_algorithm(database, workspace_id, slug, against)
    return diff_algorithms(base, current)


def validate_draft(draft: RatingAlgorithmDraft) -> AlgorithmValidationReport:
    """FR-1607: every issue saving `draft` would refuse on, located; nothing is persisted.

    The graph invariants first, all of them; only once they hold are the deeper checks
    (`validate_algorithm`, FR-227 and the expression checks) run, as save runs them.
    """
    issues = graph_invariant_issues(draft)
    if issues:
        return AlgorithmValidationReport(issues=issues)
    algorithm = RatingAlgorithm.model_validate(draft.model_dump(mode="json", exclude_unset=True))
    return AlgorithmValidationReport(issues=validate_algorithm(algorithm))
