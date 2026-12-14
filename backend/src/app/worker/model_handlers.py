"""The `model.*` Job handlers (`02` §3.4, `07` FR-399).

Two handlers: `model.fit` reads the version's parquet, resolves the spec's factors against
it, fits with `pricing-core`, and records the numbers on the model row that `reserve_model`
already allocated. `model.compare` scores two or more fitted models over the holdout they
share and records the comparison artifact (FR-186).

**The reservation happens in the request, not here**, so `02` R1 — fitting requires a
`validated` Dataset Version — is answered before a Job exists. A caller who is refused
learns it from a `409`, not from a failed job twenty seconds later.
"""

from __future__ import annotations

import io
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import polars as pl
from sqlalchemy import select

from app.db.models import BlobRow, DatasetSplitRow, DatasetVersionRow, ModelRow
from app.errors import PlatformError
from app.observability.logging import get_logger
from app.platform import backtests as backtest_service
from app.platform import comparison as comparison_service
from app.platform import datasets as dataset_service
from app.platform import diagnostics as diagnostics_service
from app.platform import metrics as metric_service
from app.platform import modelling as model_service
from app.platform import objectives as objective_service
from app.platform import perils as peril_service
from app.platform import transformations as transform_service
from app.platform import transparency as transparency_service
from app.platform.blobs import to_ref
from app.platform.model_rows import fit_result_of, model_spec_of
from app.platform.modelling import OffsetModelSource, resolve_offset_model, resolve_splice_models
from app.worker.data_handlers import _actor, _bridge, _workspace
from app.worker.handlers import register_handler
from model_schema import (
    Banding,
    CertificateResult,
    CrossValidationDiagnostics,
    CustomMetric,
    CustomObjective,
    Diagnostics,
    EbmFitResult,
    EbmSpec,
    Factor,
    FitResult,
    GbmEvalPoint,
    GbmFitResult,
    GbmSpec,
    GlmApproximation,
    GlmFitResult,
    GlmSpec,
    Grouping,
    JobKind,
    JobResult,
    LargeLossKind,
    ModelSpec,
    PerilStructure,
    QuantileCrossing,
    ReconciledPeril,
    Reconciliation,
    SamplingSpec,
    TransparencyArtifact,
    new_uuid7,
)
from pricing_core import ProgressCallback, ScaledProgress
from pricing_core.safe_error import safe_error_detail

__all__ = ["register_model_handlers"]

_log = get_logger("app.worker.model")

#: A coded Job's error is STORED, and a `PredictionError`'s own text can carry a quote's value
#: (`rating/runtime.py` passes the code only, for that reason; NFR-499). So these refusals carry a
#: FIXED, value-free sentence and the code, never `str(exc)` and never a level (FR-2143). The
#: sentence's next step is chosen BY CODE: each code a scoring path raises has its own advice, and
#: a code not listed here gets the generic one.
_NEXT_STEP_BY_CODE = {
    "MODEL_TERM_UNRESOLVED": (
        "Check that the data carries every column the model's factors read."
    ),
    "MODEL_OFFSET_MISSING": (
        "Check that the data carries the model's exposure column, with positive values."
    ),
    "MODEL_LINK_UNSUPPORTED": "Refit the model with a link the scorer implements.",
    "MODEL_NOT_FITTED": "Fit the model first: it carries no fit to score.",
}
_GENERIC_NEXT_STEP = "The error code names the refusal."


def _assert_stored_the_named_digest(stored_sha256: str, named_sha256: str) -> None:
    """The blob `put` stored is the one the fit result names (#1855 (iv)).

    `put` takes the reference for the digest of the bytes it was given; the model row names the
    digest `pricing-core` computed. A difference would leave a model naming a digest no reference
    protects, which the collector could take: an internal invariant breach, never a caller's
    mistake, so the transaction is stopped before the model row is written.
    """
    if stored_sha256 != named_sha256:
        raise PlatformError(
            "BLOB_REFERENCE_INVARIANT_BREACHED",
            "Internal error",
            500,
            "A fit result names a blob digest other than the one stored for it.",
        )


def _next_step(code: str, unseen_level_step: str) -> str:
    """The fixed next step for a refusal `code`; `unseen_level_step` is the advice for an unseen
    level, which differs by what was being scored."""
    if code == "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED":
        return unseen_level_step
    return _NEXT_STEP_BY_CODE.get(code, _GENERIC_NEXT_STEP)


def _offset_refusal(exc: Any, *, where: str = "the holdout") -> PlatformError:
    """The coded failure for an offset model's refusal: its code, a fixed sentence, no value.
    `where` names the partition the offset model was scored on."""
    step = _next_step(
        exc.code,
        f"Declare “map to base” on that factor, or re-split the data so that {where} holds no "
        "level the offset model never saw.",
    )
    detail = (
        f"The offset model could not be scored for this data. Next step: {step[0].lower()}"
        f"{step[1:]}"
    )
    return PlatformError(exc.code, "The offset model could not be scored", 409, detail)


def _grouping_refusal(exc: Any, model_type: str) -> PlatformError:
    """The coded failure for a fit whose grouping Factor maps none of its column, or meets a value
    at an ancestor's level of its Grouping's chain (FR-109).

    409, like every refusal of a job against the data in this module (422 is the request's own
    shape). The text goes through the allow-list: it names the Factor and Grouping and a row
    count, never a value (NFR-499).
    """
    return PlatformError(
        exc.code, f"The {model_type} model could not be fitted", 409, safe_error_detail(exc)
    )


def _all_rows_refusal(exc: Any) -> PlatformError:
    """The coded failure when every row of a partition is excluded (`AllRowsUnseenError`): its code
    and a detail BUILT from its `partition` and `count` attributes (never `str(exc)`: no exception
    text is stored on a Job), with the next step."""
    from pricing_core.modelling.predict import ALL_ROWS_UNSEEN_TEXT

    detail = ALL_ROWS_UNSEEN_TEXT.format(count=int(exc.count), partition=str(exc.partition))
    return PlatformError(exc.code, "No row is left to measure", 409, detail)


def _diagnostics_refusal(exc: Any) -> PlatformError:
    """The coded failure for a refusal escaping the diagnostics: its code, a fixed sentence."""
    step = _next_step(
        exc.code, "Declare “map to base” on the factor concerned, or re-split the data."
    )
    detail = (
        "The fit's diagnostics could not be computed: the model refused rows of this data (the "
        f"error code names the refusal). {step}"
    )
    return PlatformError(exc.code, "The fit's diagnostics could not be computed", 409, detail)


def _backtest_refusal(exc: Any) -> PlatformError:
    """The coded failure for a refusal escaping a backtest: its code, a fixed sentence that names
    the backtest data, not a holdout."""
    step = _next_step(
        exc.code,
        "Declare “map to base” on the factor concerned, or re-split the data so that the "
        "backtest data holds no level the model never saw.",
    )
    detail = (
        "The backtest could not be computed: the model refused rows of this data (the error "
        f"code names the refusal). {step}"
    )
    return PlatformError(exc.code, "The backtest could not be computed", 409, detail)


@dataclass(frozen=True, slots=True)
class _Transformations:
    """The banding and grouping artifacts a spec's factors pin, keyed by id.

    `groupings` is what `load_groupings` returns: the groupings the factors pin and the chain
    above each of them (`parent_grouping_id`, followed to the grouping with no parent), which the
    fit and scoring resolve against. `chain_parents` are the groupings of those chains that
    `groupings` does not hold, loaded where the fit's diagnostics read FR-109's finer levels;
    `with_chains()` is `groupings` and `chain_parents` together.
    """

    bandings: dict[UUID, Banding]
    groupings: dict[UUID, Grouping]
    chain_parents: dict[UUID, Grouping] = field(default_factory=dict)

    def with_chains(self) -> dict[UUID, Grouping]:
        """`groupings` and every grouping of each chain under them: the map the fit-time
        finer-level A/E needs (`pricing_core.modelling.groupings.grouping_chain`)."""
        return {**self.chain_parents, **self.groupings}


async def _chain_parents(
    session: Any, *, workspace_id: UUID, groupings: Mapping[UUID, Grouping]
) -> dict[UUID, Grouping]:
    """Every grouping the chains under `groupings` run through, not already in `groupings`
    (FR-109, #1506 slice 5).

    Followed one generation at a time until a grouping has no parent, so a chain of any length
    is loaded. A parent that no longer exists is skipped, not refused: the chain ends there,
    and `finer_levels` reports the levels it would have given as "not available" (FR-109's
    amendment of 2026-11-17), so a diagnostic never fails a fit that scoring completes. Each id
    is loaded on its own for that reason, since `load_groupings` refuses a batch with any
    missing id. A chain that comes back on itself stops here, because every id is loaded once,
    and `grouping_chain` refuses it by name.
    """
    loaded: dict[UUID, Grouping] = {}
    gone: set[UUID] = set()
    wanted = {
        g.parent_grouping_id for g in groupings.values() if g.parent_grouping_id is not None
    }
    while wanted := wanted - groupings.keys() - loaded.keys() - gone:
        found: dict[UUID, Grouping] = {}
        for parent_id in sorted(wanted):
            try:
                found.update(
                    await transform_service.load_groupings(
                        session, workspace_id=workspace_id, ids=[parent_id]
                    )
                )
            except PlatformError as error:
                if error.code != "NOT_FOUND":
                    raise
                gone.add(parent_id)
        loaded.update(found)
        wanted = {
            g.parent_grouping_id for g in found.values() if g.parent_grouping_id is not None
        }
    return loaded


async def _frame_of(session: Any, blob_store: Any, version: Any) -> pl.DataFrame:
    """A version's single table, as a frame."""
    entry = version.tables[0]
    blob = await session.get(BlobRow, entry["blob"]["sha256"])
    if blob is None:
        raise PlatformError(
            "NOT_FOUND", "A table's blob is missing", 404,
            f"Version {version.id} names a blob that is not in the store.",
        )
    return pl.read_parquet(io.BytesIO(await blob_store.read(to_ref(blob))))


async def _split_frames(
    session: Any,
    blob_store: Any,
    *,
    workspace_id: UUID,
    spec: ModelSpec,
    parent: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """The train and holdout frames the spec's `split_ref` names (`01` FR-76).

    Read from the **part versions** the split artifact records, not re-derived here. The
    whole point of recording the split on the parent is that the partition is one artifact
    two models cite; a fit that recomputed it would be trusting that its arithmetic still
    matched the arithmetic that produced the versions, which is the belief FR-76
    exists to remove.
    """
    ref = spec.split_ref
    assert ref is not None  # guarded by the caller
    split = await session.get(DatasetSplitRow, ref.split_artifact_id)
    if split is None or split.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND", "Split not found", 404,
            f"No split {ref.split_artifact_id} in this workspace.",
        )

    frames: list[pl.DataFrame] = []
    for part in (ref.train_part, ref.holdout_part):
        version_id = split.parts.get(part)
        if version_id is None:
            raise PlatformError(
                "VALIDATION_FAILED",
                "The split has no such part",
                422,
                f"Split {split.name!r} defines {sorted(split.parts)}, not {part!r}.",
            )
        version = await session.get(DatasetVersionRow, UUID(str(version_id)))
        if version is None or version.workspace_id != workspace_id:
            raise PlatformError(
                "NOT_FOUND", "A split part's dataset version is missing", 404,
                f"Split {split.name!r} names version {version_id} for part {part!r}.",
            )
        frames.append(await _frame_of(session, blob_store, version))

    train, holdout = frames
    if train.height == 0 or holdout.height == 0:
        raise PlatformError(
            "VALIDATION_FAILED",
            "A split part is empty",
            422,
            f"Part {ref.train_part!r} has {train.height} rows and "
            f"{ref.holdout_part!r} has {holdout.height}. An empty holdout produces "
            "diagnostics that cannot be wrong, which is not the same as a model that is "
            "right.",
        )
    if train.height + holdout.height > parent.height:
        # The failure this catches is the one that made the slice necessary: parts that
        # inherited the parent's data rather than a subset of it, so "train" and "holdout"
        # each held every row and overlapped completely.
        raise PlatformError(
            "VALIDATION_FAILED",
            "The split parts overlap",
            422,
            f"{ref.train_part!r} ({train.height}) and {ref.holdout_part!r} "
            f"({holdout.height}) together exceed the parent's {parent.height} rows, so "
            "they share rows. A holdout containing training rows reports the model's "
            "memory as though it were its performance.",
        )
    return train, holdout


def _fit(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`model.fit` — fit the reserved model and store its coefficients (FR-110, FR-111, FR-112,
    FR-113).

    The fit result is **data** (ADR-705): coefficients, standard errors, intervals and
    relativity tables, stored as JSON on the model row. No estimator is pickled, and
    nothing that scores this model later needs `glum` installed.
    """
    progress = _bridge(callback)
    blob_store = progress.blob_store
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    model_id = UUID(parameters["model_id"])
    progress.update(0.05, "loading the model spec")

    async def load() -> tuple[
        ModelSpec,
        list[Factor],
        _Transformations,
        pl.DataFrame,
        pl.DataFrame,
        CustomObjective | None,
        dict[str, CustomMetric],
        OffsetModelSource | None,
    ]:
        async with progress.database.session() as session:
            row = await session.get(ModelRow, model_id)
            if row is None or row.workspace_id != workspace_id:
                raise PlatformError(
                    "NOT_FOUND", "Model not found", 404, f"No model {model_id}."
                )
            spec = model_spec_of(row)
            factors = await model_service.load_factors(
                session, workspace_id=workspace_id, factor_ids=list(spec.factors)
            )
            # The bandings and groupings the factors pin. Loaded here rather than inside
            # `pricing-core`, which cannot reach a database (ADR-703) — and eagerly rather
            # than lazily, because a dangling reference should be a `404` naming the id,
            # not a resolution failure naming the factor.
            transformations = _Transformations(
                bandings=await transform_service.load_bandings(
                    session,
                    workspace_id=workspace_id,
                    ids=[f.banding_id for f in factors if f.banding_id],
                ),
                groupings=await transform_service.load_groupings(
                    session,
                    workspace_id=workspace_id,
                    ids=[f.grouping_id for f in factors if f.grouping_id],
                ),
            )
            # FR-109, decision #1870 (b): the diagnostics below compute the finer-level A/E
            # at fit time, so every grouping of each pinned grouping's chain is loaded now.
            # Never on read (FR-170): the stored `Diagnostics` is all the read route returns.
            transformations = _Transformations(
                bandings=transformations.bandings,
                groupings=transformations.groupings,
                chain_parents=await _chain_parents(
                    session, workspace_id=workspace_id, groupings=transformations.groupings
                ),
            )

            # **R1 again, here.** Checking it at reservation answers "may this be
            # queued?"; this answers "may this be fitted?", and they are different
            # questions with a queue between them. `validated → validating → failed` are
            # both legal transitions and the analyst who can fit can also validate, so a
            # version can lose its standing after the Job is submitted and before it runs.
            # Without this a model reached `fitted` on a `failed` version.
            version = await dataset_service.fittable_or_refuse(
                session, workspace_id=workspace_id, version_id=spec.dataset_version_id
            )
            # One table for the spine: `02` §4.4 fits over a single record grain, and a
            # join across tables is a Preparation Recipe's job (`01` FR-38), done
            # before the version exists.
            frame = await _frame_of(session, blob_store, version)

            # The holdout, from the split the spec cites (`01` FR-76). Required, not
            # optional: FR-170 makes diagnostics a product of every fit, FR-183
            # makes a diagnostic without its holdout counterpart a defect, and `02` §4.8
            # makes diagnostics the condition of `fitted`. A fit with no split therefore
            # has nowhere to go, and refusing it here is cheaper than a Job that runs for
            # three minutes and then cannot record its result.
            if spec.split_ref is None:
                raise PlatformError(
                    "MODEL_SPLIT_REQUIRED",
                    "This model spec declares no split",
                    422,
                    "`split_ref` names the train/test split this model is fitted and "
                    "judged on (`01` FR-76). Without it there is no holdout, and "
                    "FR-183 makes a diagnostic reported without its holdout "
                    "counterpart a defect.",
                )
            train, holdout = await _split_frames(
                session, blob_store, workspace_id=workspace_id, spec=spec, parent=frame
            )
            # The Custom Objective the spec names, resolved here for the reason the
            # bandings are: `pricing-core` computes and does not resolve a reference
            # (ADR-703). `fit_gbm` refuses a `custom` objective that arrives without its
            # artifact, one whose ref does not match, and one whose status is not
            # fittable — so this loads it and lets the maths keep the invariants.
            objective = (
                await objective_service.resolve_ref(
                    session, workspace_id=workspace_id, ref=spec.objective.ref or ""
                )
                if isinstance(spec, GbmSpec) and spec.objective.kind == "custom"
                else None
            )
            # Every `kind: custom` eval metric the spec names, resolved for the same
            # reason the objective above is: `fit_gbm` takes `metrics` as already-resolved
            # artifacts (ADR-703) and refuses a ref that arrives unsupplied
            # (`METRIC_REF_UNRESOLVED`), one outside its applicability
            # (`METRIC_NOT_APPLICABLE`) or one not fittable (`METRIC_NOT_FITTABLE`) —
            # `_resolve_metrics` needs the artifact in hand to say which. Same session,
            # same transaction as the objective resolution above it: a second
            # `unit_of_work` here would take a second connection from the pool and
            # deadlock rather than fail.
            metrics: dict[str, CustomMetric] = {}
            if isinstance(spec, GbmSpec):
                for eval_metric_ref in spec.eval_metrics:
                    if eval_metric_ref.kind != "custom":
                        continue
                    ref = eval_metric_ref.ref or ""
                    metrics[ref] = await metric_service.resolve_ref(
                        session, workspace_id=workspace_id, ref=ref
                    )
            # FR-116: the offset-from-another-model ref, resolved here for the
            # reason the objective and metrics are — `pricing-core` computes and does not
            # resolve a reference (ADR-703). This is the artifacts whose η becomes the
            # offset; the η array itself is computed on the worker thread below.
            offset_source = None
            if isinstance(spec, GlmSpec) and spec.offset.kind == "model":
                offset_source = await resolve_offset_model(
                    session,
                    workspace_id=workspace_id,
                    ref=str(spec.offset.offset_model_ref),
                    caller_link=spec.link,
                )
            # FR-127 item 2: the two models a splice composes with, refused by name when either is
            # not what the formula needs. Resolved for the refusal only: the fit of the lower part
            # reads neither (their predictions meet at scoring, behind a Peril Structure).
            await resolve_splice_models(
                session, workspace_id=workspace_id, spec=spec,
                own_ref=f"model:{row.model_family_slug}@{row.version}",
            )
            return (
                spec, factors, transformations, train, holdout, objective, metrics,
                offset_source,
            )

    (spec, factors, transformations, frame, holdout, objective, metrics,
     offset_source) = progress.run_on_loop(load())

    from pricing_core.modelling import (
        EbmFitError,
        GbmFitError,
        GlmFitError,
        fit_ebm,
        fit_gbm,
        fit_glm,
        linear_predictor,
    )
    from pricing_core.modelling.errors import (
        BandingError,
        GroupingAncestorLevelError,
        GroupingCoverageError,
        NonFiniteDerivativeError,
        RoundBudgetExceededError,
    )
    from pricing_core.modelling.factors import FactorResolutionError
    from pricing_core.modelling.predict import AllRowsUnseenError, PredictionError

    # The offset-from-another-model arrays (FR-116): the referenced fit's linear
    # predictor on this frame and its holdout. Resolved on the loop, computed here on the
    # worker thread, because the maths is pricing-core's (ADR-703).
    model_offset = None
    model_offset_holdout = None
    if offset_source is not None:
        try:
            model_offset = linear_predictor(
                offset_source.fit, frame, offset_source.factors, offset_source.spec,
                bandings=offset_source.bandings, groupings=offset_source.groupings,
            )
            model_offset_holdout = linear_predictor(
                offset_source.fit, holdout, offset_source.factors, offset_source.spec,
                bandings=offset_source.bandings, groupings=offset_source.groupings,
            )
        except (PredictionError, GroupingAncestorLevelError) as exc:
            # FR-2143: the offset model refuses a level it never saw. Its rows cannot be dropped
            # here (the offset is the fit's own input), so the refusal keeps its code and says what
            # to do next, in a fixed sentence (never the exception's text: it is stored). FR-109: a
            # value at an ancestor's level of the offset model's Grouping chain is refused the same
            # way (a `ModellingError`, not a `PredictionError`).
            raise _offset_refusal(exc) from exc

    # The fit owns the middle of the bar and reports its own `0..1` inside it. Before this
    # it reported nothing, and a long fit sat at 0.35 for its whole duration — which
    # FR-400 exists to prevent and `00` §5.5 already required.
    fitting = ScaledProgress(progress, start=0.10, end=0.85)
    booster: bytes | None = None
    covariance: bytes | None = None
    glm_cv: CrossValidationDiagnostics | None = None
    eval_curve: tuple[GbmEvalPoint, ...] = ()
    result: FitResult
    # NFR-479's denominator, settled by OQ-572 on 2026-08-22 as **fit wall-clock**:
    # the elapsed fit call including factor resolution and design-matrix construction, which
    # `FitResult.fit_seconds` excludes because it starts after the design matrix is built.
    # The two disagree by enough to change a verdict - 32.1 % against wall-clock is 55.2 %
    # against the solve on the same arm - so the budgeted one is timed here rather than
    # inferred from the artifact.
    fit_wall_started = time.perf_counter()
    try:
        if isinstance(spec, GbmSpec):
            fit = fit_gbm(
                frame, spec, factors,
                # FR-124: the holdout rows, not merely the declared split. `fit_gbm`
                # refuses early stopping without them rather than letting either backend
                # fall back to the training set.
                holdout=holdout,
                bandings=transformations.bandings,
                groupings=transformations.groupings,
                objective=objective,
                metrics=metrics,
                progress=fitting,
            )
            result, booster, eval_curve = fit.result, fit.booster_bytes, fit.eval_curve
        elif isinstance(spec, EbmSpec):
            # No wrapper, no bytes: an EBM's fit result IS the model (Task 0.6), so
            # `booster`/`covariance` keep their pre-initialised None values and
            # `store()` writes no blob.
            result = fit_ebm(
                frame, spec, factors,
                bandings=transformations.bandings,
                groupings=transformations.groupings,
                progress=fitting,
            )
        else:
            glm_fit = fit_glm(
                frame, spec, factors,
                bandings=transformations.bandings,
                groupings=transformations.groupings,
                progress=fitting,
                model_offset=model_offset,
            )
            # The same split the GBM arm makes above, and for the same reason: the artifact
            # carries a `BlobRef` and the bytes travel beside it, because `pricing-core`
            # cannot store a blob (ADR-703). FR-194's interval is computed from these
            # bytes at predict time.
            result, covariance = glm_fit.result, glm_fit.covariance_bytes
            glm_cv = glm_fit.cv
            if offset_source is not None:
                # FR-116: the fit records what it was actually constructed against —
                # the resolved, pinned ref (FR-126's rule, applied to GLM). It is the
                # spec's own string here: the resolver refused any ref that was not this
                # one.
                result = result.model_copy(
                    update={"offset_model_ref": str(spec.offset.offset_model_ref)}
                )
    except (EbmFitError, GbmFitError, GlmFitError) as exc:
        # `pricing-core` names the failure; the platform gives it the HTTP shape. Mapped
        # rather than re-raised so a job's stored error carries `02` §5.1's code and a
        # reader can look it up.
        raise PlatformError(
            exc.code, f"The {spec.model_type} model could not be fitted", 409, str(exc)
        ) from exc
    except (NonFiniteDerivativeError, RoundBudgetExceededError) as exc:
        # FR-165: an objective that overflowed or ran past its round budget. Both are
        # `CodedError`s whose text names the round and the fields and holds no input value
        # (FD-1219, DP-S2-4), so `str(exc)` is safe to persist as the detail.
        raise PlatformError(
            exc.code, f"The {spec.model_type} model could not be fitted", 409, str(exc)
        ) from exc
    except BandingError as exc:
        # FR-100: an empty band, or a band below a floor configured to fail. Named rather than
        # caught as a `ModellingError`, which would also take `FactorResolutionError` below
        # and change its detail text. Its text goes through the allow-list (NFR-499).
        raise PlatformError(
            exc.code,
            f"The {spec.model_type} model could not be fitted",
            409,
            safe_error_detail(exc),
        ) from exc
    except (GroupingAncestorLevelError, GroupingCoverageError) as exc:
        # FR-109: a grouping Factor that maps none of its column, or a value at an ancestor's
        # level. Named before the `FactorResolutionError` arm.
        raise _grouping_refusal(exc, spec.model_type) from exc
    except FactorResolutionError as exc:
        raise PlatformError(
            "FACTOR_RESOLUTION_FAILED",
            "A factor could not be resolved against this dataset version",
            409,
            f"{exc} FR-87: a Factor is defined against a Dataset and resolved against "
            "a version; this is that resolution failing.",
        ) from exc
    fit_wall_seconds = time.perf_counter() - fit_wall_started
    progress.update(0.85, "diagnostics")
    # NFR-479's other half. Every fit result already carries `fit_seconds`; nothing
    # timed the diagnostics, so the 30 % budget could only be asserted. This is a
    # *measurement*, emitted as a log field rather than persisted on the artifact: a
    # wall-clock reading is a fact about one worker on one day, and the Diagnostics
    # artifact is the model's evidence, not the machine's.
    diagnostics_started = time.perf_counter()
    from pricing_core.modelling import compute_diagnostics, compute_gbm_diagnostics
    from pricing_core.modelling.diagnostics import compute_ebm_diagnostics

    diagnostic_progress = ScaledProgress(progress, start=0.85, end=0.97)
    # FR-109's finer-level A/E, on all three arms: FR-171's A/E is model-agnostic (it reads only
    # the rows and the fitted means), so it is the same request for each, stored once as the
    # top-level `Diagnostics.finer_level_ae`. The map carries each chain's parents, which only
    # the finer level reads.
    with_chains = transformations.with_chains()
    try:
        if isinstance(spec, GbmSpec) and isinstance(result, GbmFitResult) and booster:
            computed = compute_gbm_diagnostics(
                result, booster, spec, factors,
                train=frame, holdout=holdout, eval_curve=eval_curve,
                bandings=transformations.bandings,
                groupings=with_chains,
                finer_levels=True,
                progress=diagnostic_progress,
            )
        elif isinstance(spec, EbmSpec) and isinstance(result, EbmFitResult):
            computed = compute_ebm_diagnostics(
                result, spec, factors,
                train=frame, holdout=holdout,
                bandings=transformations.bandings,
                groupings=with_chains,
                finer_levels=True,
                progress=diagnostic_progress,
            )
        elif isinstance(spec, GlmSpec) and isinstance(result, GlmFitResult):
            computed = compute_diagnostics(
                result, spec, factors,
                train=frame, holdout=holdout,
                model_offset_train=model_offset,
                model_offset_holdout=model_offset_holdout,
                bandings=transformations.bandings,
                groupings=with_chains,
                finer_levels=True,
                progress=diagnostic_progress,
            )
        else:  # pragma: no cover - the unions are checked together at the type
            raise PlatformError(
                "MODEL_TYPE_UNSUPPORTED",
                "This model type cannot be fitted",
                409,
                f"{spec.model_type!r} has a spec arm and no fit path.",
            )
    except AllRowsUnseenError as exc:
        # FR-2143: every holdout row is excluded: the Job fails coded with the count and the next
        # step (the text is built from counts only), never with a zero-row partition.
        raise _all_rows_refusal(exc) from exc
    except (PredictionError, GroupingAncestorLevelError) as exc:
        # FR-109, FR-2143: a refusal that still escapes the diagnostics keeps its name (a value
        # at an ancestor's level of a Grouping's chain is a `ModellingError`, not a
        # `PredictionError`). Without this the Job stores `JOB_HANDLER_FAILED` and the code is
        # gone (OQ-646); nothing here continues past it: the Job fails, coded, with a fixed
        # sentence (never the exception's text).
        raise _diagnostics_refusal(exc) from exc
    except GlmFitError as exc:
        # FR-172 as amended 2026-12-14: the type-III block refits the GLM without each factor,
        # and a refit refused for its thread pool refuses the diagnostics with that code. Mapped
        # as the fit's own refusal is, so the Job stores the code, not `JOB_HANDLER_FAILED`.
        raise PlatformError(
            exc.code, "The diagnostics could not be computed", 409, str(exc)
        ) from exc
    diagnostics_seconds = time.perf_counter() - diagnostics_started
    _log.info(
        "diagnostics complete",
        extra={
            "model_id": str(model_id),
            "model_type": spec.model_type,
            "fit_seconds": result.fit_seconds,
            "fit_wall_seconds": round(fit_wall_seconds, 4),
            "diagnostics_seconds": round(diagnostics_seconds, 4),
            # NFR-479's ratio, computed here rather than by whoever reads the two
            # numbers. `None` when the fit was too fast to time: a ratio over a zero
            # denominator is not "infinitely over budget", it is unmeasured.
            #
            # **Two fields, deliberately.** `diagnostics_over_fit` has been emitted against
            # `fit_seconds` since the block was built, and OQ-572 settled the budget's
            # denominator on the *other* reading. Re-pointing the existing field would make
            # every historical line silently uncomparable and unlabelled, so the budgeted
            # ratio arrives under its own name and the old one keeps its meaning.
            "diagnostics_over_fit": (
                round(diagnostics_seconds / result.fit_seconds, 4)
                if result.fit_seconds > 0
                else None
            ),
            "diagnostics_over_fit_wall": (
                round(diagnostics_seconds / fit_wall_seconds, 4)
                if fit_wall_seconds > 0
                else None
            ),
        },
    )
    # FR-199. Only the **second** bound of a pair has a counterpart to cross: the
    # first is fitted against nothing, and FR-170 computes diagnostics once at fit
    # time, so there is no later pass in which to fill this in. Scoring the counterpart
    # costs one extra pass over the fit frame, which is cheap beside the fit that just
    # produced it — and this is the only moment both boosters and the population are
    # in hand together.
    gbm_diagnostics = computed.gbm
    if isinstance(spec, GbmSpec) and spec.interval_for is not None and booster is not None:
        assert isinstance(result, GbmFitResult)
        assert gbm_diagnostics is not None
        try:
            crossing = progress.run_on_loop(
                _quantile_crossing(
                    progress,
                    blob_store,
                    workspace_id=workspace_id,
                    model_id=model_id,
                    spec=spec,
                    result=result,
                    booster=booster,
                    factors=factors,
                    transformations=transformations,
                    frame=frame,
                )
            )
        except (PredictionError, GroupingAncestorLevelError) as exc:
            # FR-109, FR-2143: the counterpart bound is scored on this frame with its own Factors
            # and Groupings, so a refusal can arrive here that the fit's own resolution did not
            # raise. It keeps its code, with the fixed sentence (never the exception's text).
            raise _diagnostics_refusal(exc) from exc
        if crossing is not None:
            gbm_diagnostics = gbm_diagnostics.model_copy(
                update={"quantile_crossing": crossing}
            )

    diagnostics = Diagnostics(
        id=new_uuid7(),
        model_id=model_id,
        computed_at=datetime.now(UTC),
        job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
        universal=computed.universal,
        complexity=computed.complexity,
        glm=computed.glm,
        gbm=gbm_diagnostics,
        cross_validation=glm_cv,
        finer_level_ae=computed.finer_level_ae,
    )
    progress.update(0.97, "storing the fit and its diagnostics")

    async def store() -> None:
        async with progress.database.unit_of_work() as session:
            # **The booster is stored in the same transaction as the model row.** The
            # `BlobRef` inside `fit_result` was computed by `pricing-core` from the bytes,
            # so it is already correct — what this guarantees is that a committed model
            # never references an object that was never written. `put` is idempotent on the
            # digest (FR-419), so a retried job stores nothing twice.
            #
            # **The reference `put` takes is for the digest of the bytes it stored, and the model
            # names the digest `pricing-core` computed** (#1855 (iv)): they must be equal, or the
            # model would name a digest nothing holds a reference to. The two `BlobRef`s are
            # compared and a difference stops the Job before the model row is written.
            if booster is not None:
                assert isinstance(result, GbmFitResult)
                stored = await progress.blob_store.put(
                    session, booster, result.booster_blob.media_type
                )
                _assert_stored_the_named_digest(stored.sha256, result.booster_blob.sha256)
            if covariance is not None:
                assert isinstance(result, GlmFitResult)
                assert result.covariance_blob is not None
                stored = await progress.blob_store.put(
                    session, covariance, result.covariance_blob.media_type
                )
                _assert_stored_the_named_digest(stored.sha256, result.covariance_blob.sha256)
            await model_service.record_fit(
                session,
                workspace_id=workspace_id,
                actor=actor,
                model_id=model_id,
                fit_result=result,
                diagnostics=diagnostics,
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )

    progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"model:{model_id}")


async def _quantile_crossing(
    progress: Any,
    blob_store: Any,
    *,
    workspace_id: UUID,
    model_id: UUID,
    spec: GbmSpec,
    result: GbmFitResult,
    booster: bytes,
    factors: list[Factor],
    transformations: _Transformations,
    frame: pl.DataFrame,
) -> QuantileCrossing | None:
    """Score this bound and its counterpart over the fit frame and compare them.

    Returns `None` when there is no counterpart yet — this is the first bound of the pair,
    and there is nothing to cross. That is the ordinary case for the lower bound, and it is
    why `QuantileCrossing` lives on the second bound rather than on the central model.

    The counterpart's spec, factors, bandings, groupings and booster are resolved here for
    the reason `_resolve_candidate` resolves them here: `pricing-core` is handed dataframes
    and artifacts, never ids, because resolving an id needs a database it may not import
    (ADR-703).
    """
    from pricing_core.modelling.predict import detect_quantile_crossing, score_fitted

    assert spec.interval_for is not None

    async with progress.database.session() as session:
        siblings = [
            row
            for row in await model_service.load_interval_models(
                session,
                workspace_id=workspace_id,
                central_model_id=spec.interval_for.model_id,
            )
            if row.id != model_id and row.fit_result is not None
        ]
        if not siblings:
            return None
        # At most one: FR-200(iv) allows one bound per side, and this model holds the
        # other side. A second would have been refused at `reserve_model`.
        counterpart = siblings[0]
        other_spec = model_spec_of(counterpart)
        other_fit = fit_result_of(counterpart)
        if not isinstance(other_spec, GbmSpec) or not isinstance(other_fit, GbmFitResult):
            return None
        other_factors = await model_service.load_factors(
            session, workspace_id=workspace_id, factor_ids=list(other_spec.factors)
        )
        other_bandings = await transform_service.load_bandings(
            session,
            workspace_id=workspace_id,
            ids=[f.banding_id for f in other_factors if f.banding_id],
        )
        other_groupings = await transform_service.load_groupings(
            session,
            workspace_id=workspace_id,
            ids=[f.grouping_id for f in other_factors if f.grouping_id],
        )
        other_booster = await blob_store.read(other_fit.booster_blob)

    mine = score_fitted(
        result,
        spec,
        frame,
        factors,
        bandings=transformations.bandings,
        groupings=transformations.groupings,
        booster=booster,
    )
    theirs = score_fitted(
        other_fit,
        other_spec,
        frame,
        other_factors,
        bandings=other_bandings,
        groupings=other_groupings,
        booster=other_booster,
    )
    # Which array is the lower bound is decided by the declared alpha, never by which
    # number happens to be smaller — sorting them here would be the silent reordering
    # FR-199 forbids, dressed as a convenience.
    lower, upper = (mine, theirs) if spec.interval_for.alpha < 0.5 else (theirs, mine)
    rows_crossing, worst_gap = detect_quantile_crossing(lower, upper)
    return QuantileCrossing(
        counterpart_model_id=counterpart.id,
        rows_checked=frame.height,
        rows_crossing=rows_crossing,
        worst_gap=worst_gap,
    )


async def _resolve_candidate(
    session: Any, blob_store: Any, *, workspace_id: UUID, row: ModelRow
) -> Any:
    """One model, resolved to everything `compare_models` needs (ADR-703).

    The same resolution `_fit` does, for the same reason: `pricing-core` is handed
    dataframes and artifacts, never ids, because resolving an id needs a database it may not
    import.
    """
    from pricing_core.modelling.comparison import ComparisonCandidate

    spec = model_spec_of(row)
    factors = await model_service.load_factors(
        session, workspace_id=workspace_id, factor_ids=list(spec.factors)
    )
    if row.fit_result is None:
        raise PlatformError(
            "MODELS_NOT_COMPARABLE",
            "A model with no fit result cannot be compared",
            409,
            f"{row.model_family_slug}@{row.version} has no fit result.",
        )
    fit = fit_result_of(row)
    if isinstance(spec, EbmSpec) or isinstance(fit, EbmFitResult):
        raise PlatformError(
            "MODELS_NOT_COMPARABLE",
            "An EBM has no surrogate to compare",
            409,
            f"{row.model_family_slug}@{row.version} is an EBM: comparison (WF-698 E1) is "
            "GLM-vs-GBM surrogate validation, and an EBM is transparent by construction "
            "(FR-140) with no approximation to compare (2026-08-21, the WK-661 EBM slice).",
        )
    # `WF-698` E1 compares the GLM against the GBM. A GLM's fit result *is* its model; a
    # GBM's is a reference to the booster, so the bytes are fetched here — the resolution
    # ADR-703 keeps out of `pricing-core`, exactly like the factors and the frames.
    booster = (
        await blob_store.read(fit.booster_blob) if isinstance(fit, GbmFitResult) else None
    )
    return ComparisonCandidate(
        ref=f"model:{row.model_family_slug}@{row.version}",
        fit=fit,
        spec=spec,
        booster=booster,
        factors=tuple(factors),
        bandings=await transform_service.load_bandings(
            session,
            workspace_id=workspace_id,
            ids=[f.banding_id for f in factors if f.banding_id],
        ),
        groupings=await transform_service.load_groupings(
            session,
            workspace_id=workspace_id,
            ids=[f.grouping_id for f in factors if f.grouping_id],
        ),
    )


def _compare(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`model.compare` — align two or more models on the holdout they share (FR-186).

    The comparability rules are checked in `request_comparison` before this Job exists, and
    **again** here through `compare_models`. Both are needed: the first so a caller gets a
    409 rather than a failed job, the second because a Job sits in a queue while the world
    moves, and because `compare_models` is reachable from a notebook where the platform is
    not.
    """
    progress = _bridge(callback)
    blob_store = progress.blob_store
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    model_ids = [UUID(i) for i in parameters["model_ids"]]
    baseline_id = UUID(parameters["baseline_id"])
    progress.update(0.05, "loading the candidates")

    async def load() -> tuple[list[Any], pl.DataFrame, str]:
        async with progress.database.session() as session:
            rows: list[ModelRow] = []
            for model_id in model_ids:
                row = await session.get(ModelRow, model_id)
                if row is None or row.workspace_id != workspace_id:
                    raise PlatformError(
                        "NOT_FOUND", "Model not found", 404, f"No model {model_id}."
                    )
                rows.append(row)

            candidates = [
                await _resolve_candidate(
                    session, blob_store, workspace_id=workspace_id, row=row
                )
                for row in rows
            ]
            baseline = next(
                c for c, row in zip(candidates, rows, strict=True) if row.id == baseline_id
            )

            # The holdout, from the split every candidate cites. Read through the same
            # `_split_frames` the fit uses, so the frame compared on is the frame trained
            # against — a second reader of the same split could drift from the first.
            spec = candidates[0].spec
            version = await dataset_service.fittable_or_refuse(
                session, workspace_id=workspace_id, version_id=spec.dataset_version_id
            )
            parent = await _frame_of(session, blob_store, version)
            _, holdout = await _split_frames(
                session, blob_store, workspace_id=workspace_id, spec=spec, parent=parent
            )
            return candidates, holdout, baseline.ref

    candidates, holdout, baseline_ref = progress.run_on_loop(load())
    progress.update(0.35, "scoring the holdout")

    from pricing_core.modelling import ModellingError, compare_models

    try:
        summary = compare_models(candidates, holdout, baseline=baseline_ref)
    except ModellingError as exc:
        # `pricing-core` names the failure; the platform gives it the HTTP shape, so a Job's
        # stored error carries `02` §5.1's code rather than a library traceback.
        raise PlatformError(
            exc.code, "The models could not be compared", 409, str(exc)
        ) from exc

    progress.update(0.9, "storing the comparison")

    async def store() -> UUID:
        async with progress.database.unit_of_work() as session:
            row = await comparison_service.record_comparison(
                session,
                workspace_id=workspace_id,
                actor=actor,
                summary=summary,
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )
            return row.id

    comparison_id = progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"model_comparison:{comparison_id}")



def _transparency(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`model.transparency` — explain a fitted non-GLM model (FR-MODEL-33..37, 96, R3).

    Both forms are built when both can be: FR-132 allows either and this produces
    both, because they answer different questions. The GLM approximation says what the
    model would look like as a rate table and where that table would misprice; the SHAP
    summary says which factors the booster is actually using and, on XGBoost, which pairs
    are worth an actuary authoring an `interaction` Factor for (FR-135).

    An EBM takes neither arm: its exported shape functions ARE the rateable model
    (FR-140), so the artifact is built directly from the fit result — no sample, no
    split frames, no booster, no approximation — and `kinds` carries only
    `ebm_shape_functions`.

    The model is scored over the **training** partition of its own split, so the fidelity
    statement describes the population the model was fitted on. Approximating on the
    holdout would report how well a surrogate generalises, which is a different question
    and not the one R3 asks.

    FR-137 makes the approximation a Model rather than a table inside the artifact, so
    this Job now *fits and persists* one: reserved on its own `spec_hash`, given diagnostics
    against the booster's predictions on both partitions, and named by the artifact. The
    holdout is loaded beside the train frame for that reason alone — the approximation is
    still built on train (above), and the holdout only ever reaches `compute_diagnostics`,
    which FR-183 refuses to run one-sided.

    FR-138 then makes the **rebuild** cheap: the reservation is probed before either
    expensive call, and a surrogate that is already fitted has its stored block read back
    instead of refitted. The SHAP summary is not part of that bargain — it is rebuilt every
    time, because no Model holds it and nothing makes a stored one findable.
    """
    progress = _bridge(callback)
    blob_store = progress.blob_store
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    model_id = UUID(parameters["model_id"])
    sample = int(parameters.get("sample", 200_000))
    job_id = UUID(parameters["job_id"]) if parameters.get("job_id") else None
    progress.update(0.05, "loading the model")

    async def load() -> tuple[
        EbmSpec | GbmSpec,
        EbmFitResult | GbmFitResult,
        bytes | None,
        list[Factor] | None,
        _Transformations | None,
        pl.DataFrame | None,
        pl.DataFrame | None,
        str | None,
        int | None,
    ]:
        async with progress.database.session() as session:
            row = await transparency_service.fitted_gbm_or_refuse(
                session, workspace_id=workspace_id, model_id=model_id
            )
            spec = model_spec_of(row)
            result = fit_result_of(row)
            if isinstance(spec, EbmSpec) and isinstance(result, EbmFitResult):
                # The EBM arm returns before the GBM machinery: the export needs nothing
                # but the fit result and the spec (Task 0.7) — no sample, no split
                # frames, no booster read, no approximation.
                return spec, result, None, None, None, None, None, None, None
            elif isinstance(spec, GbmSpec) and isinstance(result, GbmFitResult):
                if spec.split_ref is None:
                    raise PlatformError(
                        "MODEL_SPLIT_REQUIRED",
                        "This model spec declares no split",
                        422,
                        "The approximation is a Model in its own right (FR-137), and "
                        "FR-183 makes a diagnostic reported without its holdout "
                        "counterpart a defect. Without a split there is no holdout to report.",
                    )
                factors = await model_service.load_factors(
                    session, workspace_id=workspace_id, factor_ids=list(spec.factors)
                )
                pinned = await transform_service.load_groupings(
                    session, workspace_id=workspace_id,
                    ids=[f.grouping_id for f in factors if f.grouping_id],
                )
                # FR-109, the maintainer's (c) on #1506: the surrogate's diagnostics compute the
                # finer level through the same call as any other GLM's, so the chains' parents
                # are loaded here as the fit loads them.
                transformations = _Transformations(
                    bandings=await transform_service.load_bandings(
                        session, workspace_id=workspace_id,
                        ids=[f.banding_id for f in factors if f.banding_id],
                    ),
                    groupings=pinned,
                    chain_parents=await _chain_parents(
                        session, workspace_id=workspace_id, groupings=pinned
                    ),
                )
                version = await dataset_service.fittable_or_refuse(
                    session, workspace_id=workspace_id, version_id=spec.dataset_version_id
                )
                parent = await _frame_of(session, blob_store, version)
                train, holdout = await _split_frames(
                    session, blob_store, workspace_id=workspace_id, spec=spec,
                    parent=parent
                )
                booster = await blob_store.read(result.booster_blob)
                # The source's identity travels with the frames rather than being re-read
                # in a second session later: `store()` needs it only for the change
                # reason, and a second read is a second answer to a question already
                # asked.
                return (
                    spec, result, booster, factors, transformations, train, holdout,
                    row.model_family_slug, row.version,
                )
            else:
                raise PlatformError(
                    "MODEL_TYPE_UNSUPPORTED",
                    "This model type has no transparency builder",
                    409,
                    f"{spec.model_type!r} is neither a gradient boosting nor an EBM "
                    "model.",
                )

    (
        spec, result, booster, factors, transformations, frame, holdout,
        source_slug, source_version,
    ) = progress.run_on_loop(load())

    if isinstance(spec, EbmSpec) and isinstance(result, EbmFitResult):
        # The EBM arm, before any of the GBM machinery: the exported tables ARE the model
        # (FR-140), so the artifact needs nothing but the fit result and the spec —
        # no sample, no split frames, no booster, no approximation (Task 0.7).
        from pricing_core.modelling.transparency import (
            build_ebm_shape_functions,
            ebm_fidelity_statement,
            ebm_monotonicity_verified,
        )

        artifact = TransparencyArtifact(
            id=new_uuid7(),
            model_id=model_id,
            created_at=datetime.now(UTC),
            job_id=job_id,
            ebm_shape_functions=build_ebm_shape_functions(result),
            fidelity_statement=ebm_fidelity_statement(),
            monotonicity_verified=ebm_monotonicity_verified(result, spec),
        )

        async def store_ebm() -> UUID:
            # One transaction, and never a second inside it — the same rule as the GBM
            # arm's `store` below: a failed write leaves nothing behind.
            async with progress.database.unit_of_work() as session:
                row = await transparency_service.record_transparency(
                    session,
                    workspace_id=workspace_id,
                    actor=actor,
                    model_id=model_id,
                    artifact=artifact,
                    job_id=job_id,
                )
                return row.id

        artifact_id = progress.run_on_loop(store_ebm())
        progress.update(1.0, "done")
        return JobResult(kind="artifact", ref=f"transparency:{artifact_id}")

    # `load()` refused every spec/result mismatch (MODEL_TYPE_UNSUPPORTED), so the
    # survivors are exactly the two pairs: (EbmSpec, EbmFitResult) — handled above —
    # and (GbmSpec, GbmFitResult), which the machinery below needs narrowed.
    assert isinstance(spec, GbmSpec)
    assert isinstance(result, GbmFitResult)
    # The EBM arm above is the only path that leaves these unset.
    assert booster is not None
    assert factors is not None
    assert transformations is not None
    assert frame is not None
    assert holdout is not None
    assert source_slug is not None
    assert source_version is not None

    from pricing_core.modelling import (
        DiagnosticsResult,
        GlmApproximationFit,
        GlmFitError,
        approximation_spec,
        build_glm_approximation,
        build_shap_summary,
        compute_diagnostics,
        fidelity_statement,
    )
    from pricing_core.modelling.errors import GroupingAncestorLevelError
    from pricing_core.modelling.predict import AllRowsUnseenError, PredictionError

    # `models.model_family_slug` is a `String(64)` and this Job generates a slug seven
    # characters longer than the one the analyst chose. Refused here, naming the cause,
    # rather than as a driver `DataError` naming a column at the end of the compute.
    surrogate_spec = approximation_spec(
        spec,
        source_model_id=model_id,
        source_model_slug=source_slug,
        source_model_version=source_version,
    )
    if len(surrogate_spec.model_family_slug) > 64:
        raise PlatformError(
            "VALIDATION_FAILED",
            "The approximating model's slug is too long",
            422,
            f"{spec.model_family_slug!r} plus the '-approx' suffix is "
            f"{len(surrogate_spec.model_family_slug)} characters, and a model family slug "
            "is 64. Rename the model family, or the approximation FR-137 requires "
            "cannot be stored.",
        )

    reservation_reason = (
        f"glm approximation of {source_slug}@{source_version} (FR-133)"
    )

    async def reusable_numbers() -> GlmApproximation | None:
        """FR-138 — the stored block to reuse, or `None` meaning "fit it".

        The branch belongs **before** `build_glm_approximation` and `compute_diagnostics`,
        not after: `reserve_model` already knows whether the surrogate is fitted, and a
        rebuild that pays a full `glum` fit plus one type-III refit per factor
        (FR-172) for numbers `store()` then discards is buying the same answer twice.
        Nothing new has to be proved to reuse them — the source Model and the surrogate's
        own spec are both immutable once fitted, so `spec_hash` (FR-204) already says
        a recompute would land on the numbers stored at the first build.

        Reserved in a **read** session, which never commits. The reservation that counts is
        still the one inside `store()`'s single transaction, so a failed compute still
        leaves nothing behind. On the reuse path `reserve_model` returns before it writes
        anything at all; on the first-build path its insert and audit event are rolled back
        with the session, and the refusals it raises now arrive before the compute rather
        than after it.
        """
        async with progress.database.session() as session:
            reserved, should_fit = await model_service.reserve_model(
                session,
                workspace_id=workspace_id,
                actor=actor,
                spec=surrogate_spec,
                change_reason=reservation_reason,
            )
            if should_fit:
                return None
            try:
                previous = await transparency_service.load_transparency(
                    session, workspace_id=workspace_id, model_id=model_id
                )
            except PlatformError as exc:
                if exc.code != "NOT_FOUND":
                    raise
                # A fitted surrogate no artifact cites. `store()` writes both in one
                # transaction so this should be unreachable, and the honest response to
                # reaching it is to fit rather than to invent the block.
                return None
            block = previous.glm_approximation
            # The same refusal for a block that names a *different* Model: correct numbers
            # under the wrong model id, or the wrong numbers under the right one, is the
            # only failure this reuse could introduce and it is unreadable afterwards.
            if block is None or block.approximating_model_id != reserved.id:
                return None
            return block

    progress.update(0.15, "looking for an approximation already fitted")
    stored = progress.run_on_loop(reusable_numbers())

    approximation: GlmApproximationFit | None = None
    surrogate_diagnostics: DiagnosticsResult | None = None
    if stored is None:
        progress.update(0.20, "fitting the GLM approximation")
        try:
            approximation = build_glm_approximation(
                result, booster, spec, factors, frame,
                holdout=holdout,
                source_model_id=model_id,
                source_model_slug=source_slug,
                source_model_version=source_version,
                bandings=transformations.bandings,
                groupings=transformations.groupings,
                progress=ScaledProgress(progress, start=0.20, end=0.50),
            )
        except (PredictionError, GroupingAncestorLevelError) as exc:
            # FR-109, FR-2143: the booster is scored on the stored frames to fit its
            # approximation, so a value at an ancestor's level arrives here first. It keeps its
            # code, with the fixed sentence (never the exception's text).
            raise _diagnostics_refusal(exc) from exc
        except GlmFitError as exc:
            # The approximation is a GLM fit (FR-137), so every refusal `fit_glm` names reaches
            # here, `GLM_THREAD_POOL_UNSETTABLE` among them: an `OMP_THREAD_LIMIT` below 4 refuses
            # it as it refuses a GLM fit Job. The same mapping as the fit handler's, so the Job
            # stores the code rather than `JOB_HANDLER_FAILED`.
            raise PlatformError(
                exc.code, "The GLM approximation could not be fitted", 409, str(exc)
            ) from exc
        progress.update(0.50, "diagnostics of the approximation")
        # FR-137(iii): the surrogate reaches `fitted` on diagnostics of itself against
        # the source model's predictions — FR-136's quantity, on both partitions. The
        # frames carry the booster's predictions in `SURROGATE_RESPONSE_COLUMN`, so this is
        # the ordinary GLM diagnostics path measuring an extraordinary target, and
        # FR-141's spec invariant is what says so to every later reader. That includes
        # FR-109's finer level, computed here as for any GLM (the maintainer's (c) on #1506):
        # its "actual" is the source model's prediction and its "expected" the surrogate's
        # fitted mean, and the view shows it under the same FR-141 notice.
        try:
            surrogate_diagnostics = compute_diagnostics(
                approximation.result, approximation.spec, factors,
                train=approximation.train, holdout=approximation.holdout,
                bandings=transformations.bandings,
                groupings=transformations.with_chains(),
                finer_levels=True,
                progress=ScaledProgress(progress, start=0.50, end=0.62),
            )
        except AllRowsUnseenError as exc:
            # FR-2143, as the fit's diagnostics: every holdout row is excluded, so the Job fails
            # coded with the count and the next step.
            raise _all_rows_refusal(exc) from exc
        except (PredictionError, GroupingAncestorLevelError) as exc:
            # FR-109, FR-2143: a refusal escaping the surrogate's diagnostics keeps its name, with
            # the fixed value-free sentence (never the exception's text).
            raise _diagnostics_refusal(exc) from exc
        except GlmFitError as exc:
            # FR-172 as amended 2026-12-14, as the fit's diagnostics: a type-III refit refused for
            # its thread pool keeps its code.
            raise PlatformError(
                exc.code, "The diagnostics of the GLM approximation could not be computed", 409,
                str(exc),
            ) from exc
    progress.update(0.62, "tree shap")
    try:
        summary = build_shap_summary(
            result, booster, spec, factors, frame,
            holdout=holdout,
            sample=sample,
            bandings=transformations.bandings,
            groupings=transformations.groupings,
            progress=ScaledProgress(progress, start=0.62, end=0.90),
        )
    except (PredictionError, GroupingAncestorLevelError) as exc:
        # FR-109, FR-2143: the summary resolves the factors on the sample, so a refusal can escape
        # it. It keeps its code, with the fixed sentence (never the exception's text).
        raise _diagnostics_refusal(exc) from exc

    async def store() -> UUID:
        # **One transaction, and never a second inside it.** A failed compute leaves
        # nothing behind, and the artifact never commits without the Model it names. An
        # inner `unit_of_work` would take a second connection from the pool and deadlock
        # against it with no output and no traceback.
        async with progress.database.unit_of_work() as session:
            # FR-174's monotonicity check, carried up to the artifact R3 reads. Taken
            # from the diagnostics rather than recomputed: the diagnostics swept the factors
            # at fit time, and a second sweep here could disagree with the evidence the
            # model was approved against.
            diagnostics = await diagnostics_service.load_diagnostics(
                session, workspace_id=workspace_id, model_id=model_id
            )
            checks = diagnostics.gbm.monotonicity if diagnostics.gbm else ()

            # FR-137. Reserved rather than created: `spec_hash` makes a rebuilt
            # artifact find the surrogate it already fitted (FR-204), and calling
            # `record_fit` on it a second time would raise `MODEL_IMMUTABLE` and fail a Job
            # that had done nothing wrong.
            surrogate, should_fit = await model_service.reserve_model(
                session,
                workspace_id=workspace_id,
                actor=actor,
                spec=surrogate_spec,
                change_reason=reservation_reason,
            )
            if should_fit:
                # `reusable_numbers()` returned `None` on every path that reaches a
                # `should_fit` of `True` here, so the fit exists. It could only be absent
                # if the surrogate row lost its numbers between the two calls, which model
                # immutability makes unreachable — and failing loudly beats writing an
                # artifact whose block came from nowhere.
                assert approximation is not None, "should_fit without a fit to record"
                assert surrogate_diagnostics is not None
                await model_service.record_fit(
                    session,
                    workspace_id=workspace_id,
                    actor=actor,
                    model_id=surrogate.id,
                    # The covariance reference is dropped, not stored: the bytes were never
                    # kept, and FR-194's interval belongs to the model that priced the
                    # row rather than to a description of it (FR-141).
                    fit_result=approximation.result.model_copy(
                        update={"covariance_blob": None}
                    ),
                    diagnostics=Diagnostics(
                        id=new_uuid7(),
                        model_id=surrogate.id,
                        computed_at=datetime.now(UTC),
                        job_id=job_id,
                        universal=surrogate_diagnostics.universal,
                        complexity=surrogate_diagnostics.complexity,
                        glm=surrogate_diagnostics.glm,
                        finer_level_ae=surrogate_diagnostics.finer_level_ae,
                    ),
                    job_id=job_id,
                )

            # FR-138. The block is the fit's own summary when one was computed, and
            # otherwise the numbers the first build stored against this same Model — read
            # back rather than recomputed, so the artifact cannot disagree with the Model
            # it cites. Rebuilt around `surrogate.id` rather than copied whole: the id is
            # the platform's to assign, and re-running `GlmApproximation`'s validator is
            # what keeps "exactly one table" true of a block assembled here.
            if approximation is not None:
                block = approximation.artifact_block(surrogate.id)
            else:
                assert stored is not None
                block = GlmApproximation(
                    approximating_model_id=surrogate.id,
                    r_squared=stored.r_squared,
                    deviance_explained=stored.deviance_explained,
                    worst_regions=stored.worst_regions,
                )
            artifact = TransparencyArtifact(
                id=new_uuid7(),
                model_id=model_id,
                created_at=datetime.now(UTC),
                job_id=job_id,
                glm_approximation=block,
                shap_summary=summary,
                fidelity_statement=fidelity_statement(block, summary),
                monotonicity_verified=(
                    all(check.holds for check in checks) if checks else None
                ),
            )
            row = await transparency_service.record_transparency(
                session,
                workspace_id=workspace_id,
                actor=actor,
                model_id=model_id,
                artifact=artifact,
                job_id=job_id,
            )
            return row.id

    artifact_id = progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"transparency:{artifact_id}")


def _backtest(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`model.backtest` — FR-187, one model measured on data it never saw.

    Every rule that makes this a backtest rather than a re-score is answered in
    `request_backtest`, before the Job exists: the model carries a fit result, the version is
    validated, it is not the version the model was fitted on nor a part of its split, and it
    declares the columns the score needs. What is left here is resolution and arithmetic.

    Both arms, through `backtest_model`'s `score_fitted` dispatch. A GBM's booster bytes are
    fetched here for the reason `_resolve_candidate` fetches them — resolving a blob needs a
    store `pricing-core` may not import (ADR-703).
    """
    progress = _bridge(callback)
    blob_store = progress.blob_store
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    model_id = UUID(parameters["model_id"])
    version_id = UUID(parameters["dataset_version_id"])
    progress.update(0.05, "loading the model")

    async def load() -> tuple[
        ModelSpec, FitResult, bytes | None, list[Factor], _Transformations,
        pl.DataFrame, str, str, str, Any, Any, OffsetModelSource | None,
    ]:
        async with progress.database.session() as session:
            row = await session.get(ModelRow, model_id)
            if row is None or row.workspace_id != workspace_id:
                raise PlatformError(
                    "NOT_FOUND", "Model not found", 404, f"No model {model_id}."
                )
            if row.fit_result is None:
                raise PlatformError(
                    "MODEL_NOT_FITTED",
                    "A model with no fit result cannot be backtested",
                    409,
                    f"{row.model_family_slug}@{row.version} has no fit result.",
                )
            spec = model_spec_of(row)
            fit = fit_result_of(row)
            factors = await model_service.load_factors(
                session, workspace_id=workspace_id, factor_ids=list(spec.factors)
            )
            transformations = _Transformations(
                bandings=await transform_service.load_bandings(
                    session, workspace_id=workspace_id,
                    ids=[f.banding_id for f in factors if f.banding_id],
                ),
                groupings=await transform_service.load_groupings(
                    session, workspace_id=workspace_id,
                    ids=[f.grouping_id for f in factors if f.grouping_id],
                ),
            )
            version = await dataset_service.fittable_or_refuse(
                session, workspace_id=workspace_id, version_id=version_id
            )
            fitted_on = await session.get(DatasetVersionRow, spec.dataset_version_id)
            if fitted_on is None:
                raise PlatformError(
                    "NOT_FOUND", "The version the model was fitted on is gone", 404,
                    f"Model {model_id} cites version {spec.dataset_version_id}.",
                )
            frame = await _frame_of(session, blob_store, version)
            booster = (
                await blob_store.read(fit.booster_blob)
                if isinstance(fit, GbmFitResult)
                else None
            )
            # FR-116: the offset-from-another-model ref, resolved here for the
            # reason `_fit` resolves it — `pricing-core` computes and does not resolve a
            # reference (ADR-703). The η array itself is computed on the worker thread
            # below, the booster-bytes pattern.
            offset_source = None
            if isinstance(spec, GlmSpec) and spec.offset.kind == "model":
                offset_source = await resolve_offset_model(
                    session,
                    workspace_id=workspace_id,
                    ref=str(spec.offset.offset_model_ref),
                    caller_link=spec.link,
                )
            return (
                spec, fit, booster, factors, transformations, frame,
                f"model:{row.model_family_slug}@{row.version}",
                await backtest_service.version_ref(
                    session, workspace_id=workspace_id, version=version
                ),
                await backtest_service.version_ref(
                    session, workspace_id=workspace_id, version=fitted_on
                ),
                version.period_from, version.period_to, offset_source,
            )

    (
        spec, fit, booster, factors, transformations, frame,
        model_ref, target_ref, fitted_on_ref, period_from, period_to, offset_source,
    ) = progress.run_on_loop(load())

    from pricing_core.modelling import backtest_model, linear_predictor
    from pricing_core.modelling.errors import GroupingAncestorLevelError
    from pricing_core.modelling.predict import AllRowsUnseenError, PredictionError

    # The offset-from-another-model array (FR-116): the referenced fit's linear
    # predictor on the backtest frame. Resolved on the loop, computed here on the worker
    # thread, because the maths is pricing-core's (ADR-703).
    model_offset = None
    if offset_source is not None:
        try:
            model_offset = linear_predictor(
                offset_source.fit, frame, offset_source.factors, offset_source.spec,
                bandings=offset_source.bandings, groupings=offset_source.groupings,
            )
        except (PredictionError, GroupingAncestorLevelError) as exc:
            # FR-2143: the offset model refuses a level it never saw. Its rows cannot be dropped
            # here (the offset is the backtest's own input), so the refusal keeps its code and says
            # what to do next, in a fixed sentence (never the exception's text: it is stored).
            # FR-109: a value at an ancestor's level of its Grouping chain is refused the same way.
            raise _offset_refusal(exc, where="the backtest data") from exc

    progress.update(0.2, "scoring the period")
    try:
        summary = backtest_model(
            fit, spec, factors, frame,
            model_ref=model_ref,
            dataset_version_ref=target_ref,
            fitted_on_ref=fitted_on_ref,
            period_from=period_from,
            period_to=period_to,
            booster=booster,
            model_offset=model_offset,
            bandings=transformations.bandings,
            groupings=transformations.groupings,
            progress=ScaledProgress(progress, start=0.2, end=0.9),
        )
    except AllRowsUnseenError as exc:
        # FR-2143: every backtest row is excluded: coded, with the count and the next step.
        raise _all_rows_refusal(exc) from exc
    except (PredictionError, GroupingAncestorLevelError) as exc:
        # FR-109, FR-2143, as a fit's diagnostics: any other refusal keeps its code, with the
        # fixed value-free sentence chosen by that code (never the exception's text).
        raise _backtest_refusal(exc) from exc

    async def store() -> UUID:
        async with progress.database.unit_of_work() as session:
            row = await backtest_service.record_backtest(
                session,
                workspace_id=workspace_id,
                actor=actor,
                model_id=model_id,
                dataset_version_id=version_id,
                summary=summary,
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )
            return row.id

    backtest_id = progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"backtest:{backtest_id}")


def register_model_handlers() -> None:
    """Register the `model.*` handlers, idempotently — see `register_data_handlers`."""
    from app.worker import handlers as handler_registry

    if JobKind.MODEL_FIT not in handler_registry.HANDLERS:
        register_handler(JobKind.MODEL_FIT, _fit)
    if JobKind.MODEL_COMPARE not in handler_registry.HANDLERS:
        register_handler(JobKind.MODEL_COMPARE, _compare)
    if JobKind.MODEL_TRANSPARENCY not in handler_registry.HANDLERS:
        register_handler(JobKind.MODEL_TRANSPARENCY, _transparency)
    if JobKind.MODEL_BACKTEST not in handler_registry.HANDLERS:
        register_handler(JobKind.MODEL_BACKTEST, _backtest)
    if JobKind.PERIL_STRUCTURE_RECONCILE not in handler_registry.HANDLERS:
        register_handler(JobKind.PERIL_STRUCTURE_RECONCILE, _reconcile)
    if JobKind.OBJECTIVE_CERTIFY not in handler_registry.HANDLERS:
        register_handler(JobKind.OBJECTIVE_CERTIFY, _certify)
    if JobKind.METRIC_CERTIFY not in handler_registry.HANDLERS:
        register_handler(JobKind.METRIC_CERTIFY, _certify_metric)


def _claim_count_column(structure: PerilStructure, candidates: Mapping[str, Any]) -> str | None:
    """The column that counts claims, for FR-190's imputation of unknown observed amounts.

    A severity model is weighted by claim count (FR-111), so its weight column *is* the
    claim-count column. Exactly one distinct column across the structure's severity models is
    used; none, or several that disagree, give `None` -- reconciliation then refuses an
    unknown amount by name rather than imputing from a column it had to guess (FR-190).
    """
    columns = {
        weight.column
        for peril in structure.perils
        if peril.severity_model is not None
        and (weight := candidates[str(peril.severity_model)].spec.weight).kind == "column"
    }
    return columns.pop() if len(columns) == 1 else None


def _reconcile(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`peril_structure.reconcile` — FR-190's coherence check, FR-128's basis.

    Every peril's models are scored on the **one** holdout they all cite —
    `_refuse_unshared_holdout` guarantees there is exactly one before this Job exists, which
    is what makes the reconciliation's `dataset_version_id` and `part` derivable rather than
    a caller's third answer.

    A **failing** reconciliation is a successful Job. FR-190 asks for the check to be
    persisted, and the finding that a structure does not reconcile is the finding; a job
    that failed would leave an actuary re-running it to see the same number. What a `fail`
    blocks is `review`, and that is `submit_for_review`'s answer.
    """
    from pricing_core.modelling.perils import (
        PerilPrediction,
        assemble_risk_premium,
        reconcile,
    )
    from pricing_core.modelling.predict import score_fitted

    progress = _bridge(callback)
    blob_store = progress.blob_store
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    structure_id = UUID(parameters["structure_id"])
    tolerance = Decimal(parameters["tolerance"])
    observed_column = str(parameters["observed_column"])
    exposure_column = str(parameters["exposure_column"])
    progress.update(0.05, "loading the structure")

    async def load() -> tuple[PerilStructure, dict[str, Any], pl.DataFrame, UUID, str]:
        async with progress.database.session() as session:
            structure = await peril_service.load_structure(
                session, workspace_id=workspace_id, structure_id=structure_id
            )
            candidates: dict[str, Any] = {}
            rows: list[ModelRow] = []
            for peril in structure.perils:
                for ref in (
                    peril.frequency_model,
                    peril.severity_model,
                    peril.burning_cost_model,
                    # A `separate_model` peril's excess model is scored on the same holdout
                    # (FR-189, FR-190); the request already held it to that holdout.
                    peril.large_loss.excess_model,
                ):
                    if ref is None or str(ref) in candidates:
                        continue
                    row = (
                        await session.execute(
                            select(ModelRow).where(
                                ModelRow.workspace_id == workspace_id,
                                ModelRow.model_family_slug == ref.slug,
                                ModelRow.version == ref.version,
                            )
                        )
                    ).scalar_one_or_none()
                    if row is None:
                        raise PlatformError(
                            "NOT_FOUND", "Model not found", 404, f"No model {ref}."
                        )
                    rows.append(row)
                    candidates[str(ref)] = await _resolve_candidate(
                        session, blob_store, workspace_id=workspace_id, row=row
                    )

            # One holdout, read through the same `_split_frames` the fit used — a second
            # reader of the same split could drift from the first.
            spec = candidates[next(iter(candidates))].spec
            version = await dataset_service.fittable_or_refuse(
                session, workspace_id=workspace_id, version_id=spec.dataset_version_id
            )
            parent = await _frame_of(session, blob_store, version)
            _, holdout = await _split_frames(
                session, blob_store, workspace_id=workspace_id, spec=spec, parent=parent
            )
            part = spec.split_ref.holdout_part if spec.split_ref else "test"
            return structure, candidates, holdout, spec.dataset_version_id, part

    structure, candidates, holdout, dataset_version_id, part = progress.run_on_loop(load())
    progress.update(0.4, "scoring the perils")

    for column in (observed_column, exposure_column):
        if column not in holdout.columns:
            raise PlatformError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                "The declared column is not in the holdout",
                422,
                f"Column {column!r} is not among the holdout's columns. FR-190's "
                "observed burning cost is declared by the caller precisely because it "
                "cannot be derived, so a name that does not resolve is refused rather "
                "than substituted.",
            )

    def _score(ref: Any) -> Any:
        candidate = candidates[str(ref)]
        return score_fitted(
            candidate.fit,
            candidate.spec,
            holdout,
            candidate.factors,
            bandings=candidate.bandings,
            groupings=candidate.groupings,
            booster=candidate.booster,
        )

    from pricing_core.modelling import ModellingError, PredictionError

    # FR-189 (3): the excess model is a burning-cost model with an exposure weight and no
    # offset (FR-127 item 3), so it predicts a cost per unit of exposure. `PerilPrediction`
    # reads each row's own expected cost, as the frequency's exposure offset gives the base
    # part, so the excess prediction is multiplied by the row's exposure here, by the column
    # `reconcile` divides by below; never summed first or scaled by one exposure for all rows.
    row_exposure = holdout[exposure_column].cast(pl.Float64).to_numpy()

    try:
        predictions = [
            PerilPrediction(
                peril=peril.peril,
                method=peril.method,
                frequency=_score(peril.frequency_model) if peril.frequency_model else None,
                severity=_score(peril.severity_model) if peril.severity_model else None,
                burning_cost=(
                    _score(peril.burning_cost_model) if peril.burning_cost_model else None
                ),
                large_loss=peril.large_loss,
                excess_burning_cost=(
                    _score(peril.large_loss.excess_model) * row_exposure
                    if peril.large_loss.excess_model
                    else None
                ),
            )
            for peril in structure.perils
        ]
    except (ModellingError, PredictionError) as exc:
        # Without this the refusal loses its name. `PredictionError` is a sibling of
        # `ModellingError` — both bare `RuntimeError`s from `pricing-core` — and neither is
        # a `PlatformError`, so `execute_job`'s OQ-646 clause does not catch it. The Job
        # would store `JOB_HANDLER_FAILED` with the code absent even from the message,
        # leaving a named refusal indistinguishable from a handler crash, which is the exact
        # failure OQ-646 exists to remove. `platform/prediction.py` catches the pair
        # together for the synchronous path; this is the worker path saying the same thing.
        #
        # It bites hardest on FR-116's model-referenced offset: `_score` calls
        # `score_fitted` with no `model_offset=`, so a GLM whose `offset.kind == "model"`
        # reaches `predict._offset` without its resolved array and is refused
        # `MODEL_OFFSET_MISSING` — never scored on a silently-absent offset, which would
        # misprice the whole reconciliation. FR-117(c) wires the resolver in; until it
        # does, the named refusal *is* the deliverable, and a caller must be able to see it.
        raise PlatformError(
            exc.code, "A peril component could not be scored", 409, str(exc)
        ) from exc

    claim_column = _claim_count_column(structure, candidates)
    claim_count = (
        holdout[claim_column].cast(pl.Float64).to_numpy()
        if claim_column is not None and claim_column in holdout.columns
        else None
    )

    try:
        assembled = assemble_risk_premium(predictions)
        result = reconcile(
            assembled,
            observed=holdout[observed_column].cast(pl.Float64).to_numpy(),
            exposure=row_exposure,
            tolerance=tolerance,
            treatments={p.peril: p.large_loss.kind for p in structure.perils},
            claim_count=claim_count,
            claim_count_column=claim_column,
            layers={
                p.peril: p.large_loss
                for p in structure.perils
                if p.large_loss.kind is LargeLossKind.SEPARATE_MODEL
            },
        )
    except ModellingError as exc:
        # `pricing-core` names the failure; the platform gives it the HTTP shape, so the
        # Job's stored error carries `02` §5.1's code rather than a library traceback.
        raise PlatformError(
            exc.code, "The peril structure could not be reconciled", 409, str(exc)
        ) from exc

    progress.update(0.9, "storing the reconciliation")

    async def store() -> UUID:
        async with progress.database.unit_of_work() as session:
            row = await peril_service.record_reconciliation(
                session,
                workspace_id=workspace_id,
                actor=actor,
                structure_id=structure_id,
                reconciliation=Reconciliation(
                    dataset_version_id=dataset_version_id,
                    part=part,
                    perils=tuple(
                        ReconciledPeril(
                            peril=p.peril,
                            large_loss_kind=p.large_loss_kind,
                            modelled_burning_cost=p.modelled_burning_cost,
                            base_modelled_burning_cost=p.base_modelled_burning_cost,
                            excess_modelled_burning_cost=p.excess_modelled_burning_cost,
                            attachment_minor=p.attachment_minor,
                            limit_minor=p.limit_minor,
                            observed_below_attachment=p.observed_below_attachment,
                            observed_above_attachment=p.observed_above_attachment,
                        )
                        for p in result.perils
                    ),
                    observed_burning_cost=result.observed_burning_cost,
                    modelled_burning_cost=result.modelled_burning_cost,
                    tolerance=result.tolerance,
                    computed_at=datetime.now(UTC),
                    imputed_rows=result.imputed_rows,
                    imputed_share=result.imputed_share,
                ),
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )
            return row.id

    progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(
        kind="artifact", ref=f"peril_structure:{structure.slug}@{structure.version}"
    )


def _certify_expression(
    objective: CustomObjective, *, sampling: SamplingSpec, progress: ProgressCallback
) -> CertificateResult:
    """§4.7's symbolic battery over an `expression` objective's **stored** derivation (FR-146).

    The Approver reads the stored `derived` text, so that is what is certified: it is passed
    through, never re-derived. The route refuses an underived objective before a Job exists
    (`RL-1362` DP-S3-3); a `None` here would be a hand-built artifact.
    """
    from pricing_core.modelling.expression_objective import (
        Derived,
        certify_expression_objective,
        inverse_link_for,
    )

    stored = objective.derived
    if objective.loss is None or stored is None:
        raise ValueError(f"{objective.slug}@{objective.version} has no stored derivation")
    return certify_expression_objective(
        ref=f"custom_objective:{objective.slug}@{objective.version}",
        loss=objective.loss,
        parameters={p.name: p.default for p in objective.parameters or ()},
        y_domain=objective.applicability.y_domain,
        hessian_strategy=objective.hessian_strategy,
        hessian_min=objective.hessian_min,
        inverse_link=inverse_link_for(objective.applicability.responses),
        sampling=sampling,
        derived=Derived(
            gradient=stored.gradient,
            hessian=stored.hessian,
            derivation_tool=stored.derivation_tool,
            derivation_version=stored.derivation_version,
        ),
        progress=progress,
    )


def _certify(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`objective.certify` — §4.7's checks over a Custom Objective (FR-146).

    A **failing** certificate is a successful Job, for `_reconcile`'s reason: the finding
    that an objective's analytic hessian disagrees with the numeric one *is* the answer the
    run was asked for, and a job that failed would leave an actuary re-running it to read
    the same number. What a `failed` certificate blocks is `submit`, and that is
    `submit_for_review`'s answer.

    The grid comes from the parameters rather than being re-derived here. The API resolved
    it — from the caller's request or `default_sampling` — and returned a 202 that implies
    it; re-deriving would let a change to the default rule silently change what an
    already-queued Job measures.
    """
    from pricing_core.modelling import certify_objective

    progress = _bridge(callback)
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    objective_id = UUID(parameters["objective_id"])
    sampling = SamplingSpec.model_validate(parameters["sampling"])
    progress.update(0.05, "loading the objective")

    async def load() -> CustomObjective:
        async with progress.database.session() as session:
            return await objective_service.load_objective(
                session, workspace_id=workspace_id, objective_id=objective_id
            )

    objective = progress.run_on_loop(load())
    certify = _certify_expression if objective.kind == "expression" else certify_objective
    result = certify(
        objective,
        sampling=sampling,
        progress=ScaledProgress(progress, start=0.1, end=0.9),
    )

    async def store() -> UUID:
        async with progress.database.unit_of_work() as session:
            _, certificate = await objective_service.record_certificate(
                session,
                workspace_id=workspace_id,
                actor=actor,
                objective_id=objective_id,
                result=result,
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )
            return certificate.id

    certificate_id = progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"objective_certificate:{certificate_id}")


def _certify_metric(parameters: dict[str, Any], callback: ProgressCallback) -> JobResult:
    """`metric.certify` — §4.13's checks over a Custom Metric (FR-157).

    A **failing** certificate is a successful Job, `_certify`'s reason unchanged: the
    finding that a metric is non-finite or scale-sensitive over the sampled grid *is* the
    answer the run was asked for. What a `failed` certificate blocks is `submit`, and that
    is `metric_service.submit`'s answer.

    Unlike `_certify`, there is no `SamplingSpec` in `parameters`: `certify_metric` samples
    a fixed internal grid (`pricing_core.modelling.metrics._grid`) rather than one a caller
    supplies, so there is nothing here to re-derive or trust from the request — only the
    seed, held fixed by `metric_service.DEFAULT_SEED` for the same reproducibility reason
    `objective_service.DEFAULT_SEED` is.
    """
    from pricing_core.modelling.metrics import certify_metric

    progress = _bridge(callback)
    actor, workspace_id = _actor(parameters), _workspace(parameters)
    metric_id = UUID(parameters["metric_id"])
    progress.update(0.05, "loading the metric")

    async def load() -> CustomMetric:
        async with progress.database.session() as session:
            return await metric_service.load_metric(
                session, workspace_id=workspace_id, metric_id=metric_id
            )

    metric = progress.run_on_loop(load())
    progress.update(0.2, "sampling and evaluating")
    result = certify_metric(metric, seed=metric_service.DEFAULT_SEED)

    async def store() -> UUID:
        async with progress.database.unit_of_work() as session:
            _, certificate = await metric_service.record_certificate(
                session,
                workspace_id=workspace_id,
                actor=actor,
                metric_id=metric_id,
                result=result,
                job_id=UUID(parameters["job_id"]) if parameters.get("job_id") else None,
            )
            return certificate.id

    certificate_id = progress.run_on_loop(store())
    progress.update(1.0, "done")
    return JobResult(kind="artifact", ref=f"metric_certificate:{certificate_id}")
