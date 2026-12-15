"""Model quality evidence, computed once at fit time (`02` §3.8, FR-MODEL-49..55, 81).

What this module owes its caller, in the spec's own terms:

* **FR-183 — train and holdout, always both.** Every metric here is computed twice
  over two frames and returned in a shape that cannot hold one without the other. The
  requirement calls a one-sided diagnostic a defect; `UniversalDiagnostics` makes it
  unrepresentable rather than merely discouraged.
* **FR-184 — the weighting is part of the metric.** Derived once from the spec, in
  `_weighting`, and recorded on both partitions. An exposure-weighted A/E and an
  unweighted one differ by more than rounding on any real book.
* **FR-171/172 — universal metrics for every model type, GLM metrics for GLMs.** The
  split is the roadmap's: FR-171 is the gate, and 51 rides along because the GLM is
  the only thing this platform can currently fit. FR-174's GBM block is owned by the
  slice that produces a GBM.
* **FR-185 — complexity is recorded on every fit**, beside the thresholds it was
  judged against.

**Deviance is computed here, not in `glm`.** The spine declared `GlmFitResult.deviance`
and never populated it; a field that is always `None` teaches a reader that the model has
no deviance rather than that nobody computed it. It is a diagnostic, so it lives with the
diagnostics and the fit result carries it for convenience.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import numpy as np
import numpy.typing as npt
import polars as pl
from scipy import stats

from model_schema import (
    AeCell,
    BacktestSummary,
    Banding,
    CalibrationBin,
    ComplexityDiagnostic,
    EbmFitResult,
    EbmSpec,
    Factor,
    FactorFinerLevels,
    FactorType,
    FeatureImportance,
    FinerLevelAe,
    FinerLevelDiagnostics,
    FitResult,
    GbmDiagnostics,
    GbmEvalPoint,
    GbmFitResult,
    GbmSpec,
    GlmDiagnostics,
    GlmFitResult,
    GlmSpec,
    Grouping,
    LiftBin,
    ModelSpec,
    ModelSpecCommon,
    MonotonicDirection,
    MonotonicityCheck,
    MonotonicityOmission,
    MonotonicityOmissionReason,
    PartialDependence,
    PartialDependenceOmission,
    PartialDependenceOmissionReason,
    PartialDependencePoint,
    PartitionDiagnostics,
    PermutationImportance,
    PermutationOmission,
    PermutationOmissionReason,
    ResidualSummary,
    TypeIIIOmission,
    TypeIIIOmissionReason,
    TypeIIITest,
    UniversalDiagnostics,
    Weighting,
)
from pricing_core.modelling.factors import resolve_factors

# Aliased: `finer_levels` is also the keyword by which a fit asks for the finer-level A/E.
from pricing_core.modelling.groupings import finer_levels as _chain_levels
from pricing_core.modelling.loss_treatment import treated_response
from pricing_core.modelling.predict import (
    AllRowsUnseenError,
    PredictionError,
    UnseenLevelExclusion,
    drop_unseen_level_rows,
    predict_ebm,
    predict_glm,
    score_fitted,
)
from pricing_core.modelling.weights import WeightExclusion, drop_zero_weight_rows
from pricing_core.progress import NullProgress, ProgressCallback

__all__ = [
    "DiagnosticsResult",
    "backtest_model",
    "chained_factors",
    "compute_diagnostics",
    "compute_ebm_diagnostics",
    "compute_gbm_diagnostics",
    "deviance",
    "finer_level_ae",
    "unit_deviance",
]

#: Bins for the lift, gains and calibration curves. Ten is what `02` §3.8 says ("predicted
#: decile") and what every actuarial reviewer expects to see.
_BINS = 10

#: The exact two-sided 97.5 % normal quantile, as `glm` spells it. A rounded 1.96 gives a
#: different interval, and the two modules must not disagree about the same number.
_NORMAL_975 = 1.959963984540054


@dataclass(frozen=True)
class DiagnosticsResult:
    """What a fit's diagnostics amount to, before the platform gives them an identity.

    `pricing-core` computes; it does not allocate ids or know about rows. The backend wraps
    this in the persisted `Diagnostics` artifact.
    """

    universal: UniversalDiagnostics
    complexity: ComplexityDiagnostic
    glm: GlmDiagnostics | None = None
    gbm: GbmDiagnostics | None = None
    #: FR-109's finer level, when the caller asked (`finer_levels=True`); `None` otherwise.
    finer_level_ae: FinerLevelDiagnostics | None = None


def _weighting(spec: ModelSpecCommon) -> Weighting:
    """What the metrics are weighted by, decided once (FR-184).

    Exposure when the model carries an exposure offset — every frequency and burning-cost
    model. Claim count when a weight column is declared, which is severity's convention
    (`CLAUDE.md` §7). Otherwise the rows themselves, said plainly rather than implied.
    """
    if spec.offset.kind in {"log_column", "column"}:
        return Weighting.EXPOSURE
    if spec.weight.kind == "column":
        return Weighting.CLAIM_COUNT
    return Weighting.COUNT


def _weights(spec: ModelSpecCommon, data: pl.DataFrame) -> npt.NDArray[np.float64]:
    """The per-row weight the chosen scheme implies."""
    if spec.offset.kind in {"log_column", "column"} and str(spec.offset.column) in data.columns:
        return data[str(spec.offset.column)].cast(pl.Float64).to_numpy()
    if spec.weight.kind == "column" and str(spec.weight.column) in data.columns:
        return data[str(spec.weight.column)].cast(pl.Float64).to_numpy()
    return np.ones(data.height, dtype=np.float64)


def _unseen_exposure(
    spec: ModelSpecCommon, data: pl.DataFrame, excluded: UnseenLevelExclusion
) -> Decimal:
    """The exposure of the rows an unseen-level exclusion removed from `data` (FR-2143), as the
    other exposures here are written (six places, an exact decimal)."""
    return Decimal(str(round(excluded.exposure_of_excluded(_weights(spec, data)), 6)))


def ae_weights(spec: ModelSpecCommon, data: pl.DataFrame) -> npt.NDArray[np.float64]:
    """A/E's weight (OQ-1692, as corrected 2026-11-05 11:55:25): the declared weight column, else 1.

    Whatever makes `w·y` the aggregate: an offset has already put the aggregate in `mu`, so a
    frequency model gets 1 and exposure is never counted twice. This is **not** `_weights`,
    which is the offset first, for calibration.
    """
    if spec.weight.kind == "column" and str(spec.weight.column) in data.columns:
        return data[str(spec.weight.column)].cast(pl.Float64).to_numpy()
    return np.ones(data.height, dtype=np.float64)


def unit_deviance(
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    *,
    family: str,
    power: float = 1.5,
    theta: float | None = None,
) -> npt.NDArray[np.float64]:
    """Each row's contribution to the deviance, `2·(L(yᵢ;yᵢ) - L(yᵢ;μᵢ))`.

    Per row rather than summed because the residual plots need exactly this, and computing
    it twice — once vectorised for the total and once in a loop for the residuals — is how
    the two quantities drift apart.

    Spelled out per family rather than taken from the fitting library, for the reason
    `predict` gives: a reviewer must be able to check the arithmetic against a textbook,
    and `02` §4.3's grouping evidence already depends on this being a real
    likelihood-ratio quantity rather than an approximation.

    `y·log(y/μ)` is taken as 0 at `y = 0`, which is its limit — the standard convention,
    and the difference between a deviance and a `nan` on any book with claim-free rows.
    """
    eps = np.finfo(np.float64).tiny
    safe_mu = np.maximum(mu, eps)

    if family == "negative_binomial":
        # R/MASS `glm.nb` form, variance μ + μ²/θ: d = 2[y·ln(y/μ) - (y+θ)·ln((y+θ)/(μ+θ))].
        # Never defaulted (PL-1856 DP-T): a θ of 1 or ∞ is a different model.
        if theta is None or not theta > 0.0:
            raise ValueError(
                "the negative_binomial deviance needs the model's declared theta > 0 "
                f"(R/MASS form); got theta={theta!r}."
            )
        ratio = np.where(y > 0, y * np.log(np.maximum(y, eps) / safe_mu), 0.0)
        return 2.0 * (ratio - (y + theta) * np.log((y + theta) / (safe_mu + theta)))
    if family == "poisson":
        ratio = np.where(y > 0, y * np.log(np.maximum(y, eps) / safe_mu), 0.0)
        return 2.0 * (ratio - (y - mu))
    if family == "gamma":
        return 2.0 * (-np.log(np.maximum(y, eps) / safe_mu) + (y - mu) / safe_mu)
    if family == "gaussian":
        return (y - mu) ** 2
    if family == "inverse_gaussian":
        return np.asarray((y - mu) ** 2 / (np.maximum(y, eps) * safe_mu**2), dtype=np.float64)
    if family == "binomial":
        first = np.where(y > 0, y * np.log(np.maximum(y, eps) / safe_mu), 0.0)
        second = np.where(
            y < 1, (1 - y) * np.log(np.maximum(1 - y, eps) / np.maximum(1 - mu, eps)), 0.0
        )
        return 2.0 * (first + second)
    if family == "tweedie":
        p = power
        return 2.0 * (
            np.power(np.maximum(y, 0.0), 2 - p) / ((1 - p) * (2 - p))
            - y * np.power(safe_mu, 1 - p) / (1 - p)
            + np.power(safe_mu, 2 - p) / (2 - p)
        )

    raise ValueError(f"no deviance implemented for family {family!r}")


def deviance(
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    *,
    family: str,
    power: float = 1.5,
    theta: float | None = None,
    weights: npt.NDArray[np.float64] | None = None,
) -> float:
    """The family's total deviance — `unit_deviance` summed, weighted where declared.

    Deviance is non-negative by construction: it is twice the log-likelihood gap between
    the saturated model and this one, and the saturated model cannot be beaten. A fit that
    reproduces its data exactly therefore lands at 0 — and floating-point accumulation puts
    it a few ulps *below* zero, which is how `-4.7e-17` reaches a screen as a deviance.

    Clamped, but only within tolerance. A genuinely negative total means the unit deviance
    for that family is wrong, and silently zeroing it would turn a wrong formula into a
    plausible number — so anything past the tolerance raises instead.
    """
    unit = unit_deviance(y, mu, family=family, power=power, theta=theta)
    total = float(np.sum(unit if weights is None else weights * unit))
    if total >= 0.0:
        return total

    # Scaled to the data: an absolute tolerance means nothing across books whose responses
    # differ by six orders of magnitude.
    tolerance = 1e-9 * max(1.0, float(np.sum(np.abs(unit))))
    if total < -tolerance:
        raise ValueError(
            f"deviance for family {family!r} came out at {total}, negative by more than "
            f"accumulation error ({tolerance:g}). Deviance cannot be negative; this is a "
            "defect in the unit deviance, not a property of the fit."
        )
    return 0.0


def _log_likelihood(
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    *,
    family: str,
    dispersion: float,
    weights: npt.NDArray[np.float64] | None = None,
) -> float | None:
    """The exact log-likelihood, or `None` where this module does not have one.

    `None` rather than a deviance-based stand-in. AIC differing from another tool's AIC by
    an additive constant is the classic way to make two correct numbers look like a
    disagreement — and Tweedie's density has no closed form at all (it needs a series
    evaluation), so a number produced here would be an approximation reported as a
    likelihood.
    """
    w = np.ones_like(y) if weights is None else weights
    eps = np.finfo(np.float64).tiny

    if family == "poisson":
        from scipy.special import gammaln

        return float(
            np.sum(w * (y * np.log(np.maximum(mu, eps)) - mu - gammaln(y + 1.0)))
        )
    if family == "gaussian":
        n = float(np.sum(w))
        rss = float(np.sum(w * (y - mu) ** 2))
        return -0.5 * (n * math.log(2.0 * math.pi * dispersion) + rss / dispersion)
    if family == "gamma":
        from scipy.special import gammaln

        nu = 1.0 / dispersion
        z = nu * y / mu
        return float(
            np.sum(
                w
                * (
                    nu * np.log(np.maximum(z, eps))
                    - z
                    - np.log(np.maximum(y, eps))
                    - gammaln(nu)
                )
            )
        )
    if family == "binomial":
        return float(
            np.sum(
                w
                * (
                    y * np.log(np.maximum(mu, eps))
                    + (1 - y) * np.log(np.maximum(1 - mu, eps))
                )
            )
        )
    return None


def _gini(
    actual: npt.NDArray[np.float64],
    predicted: npt.NDArray[np.float64],
    exposure: npt.NDArray[np.float64],
) -> tuple[float, float]:
    """Exposure-weighted Gini, and its share of the achievable maximum.

    Ordered by predicted **rate** rather than predicted amount: on a book with varying
    exposure the two orderings differ, and the amount ordering rewards a model for
    knowing which policies are long rather than which are risky.

    The normalised figure divides by the Gini of a perfect ordering on the same data —
    which is what makes it comparable between two books, and is the number `02` §3.8 means
    by "normalised Gini".
    """
    total_actual = float(np.sum(actual))
    total_exposure = float(np.sum(exposure))
    if total_actual <= 0 or total_exposure <= 0:
        return 0.0, 0.0

    def _coefficient(order_key: npt.NDArray[np.float64]) -> float:
        order = np.argsort(order_key, kind="stable")
        x = np.cumsum(exposure[order]) / total_exposure
        y = np.cumsum(actual[order]) / total_actual
        # Trapezoidal area under the Lorenz curve, with the origin included.
        area = float(np.trapezoid(np.concatenate([[0.0], y]), np.concatenate([[0.0], x])))
        return 1.0 - 2.0 * area

    with np.errstate(divide="ignore", invalid="ignore"):
        rate = np.where(exposure > 0, predicted / exposure, 0.0)
        oracle = np.where(exposure > 0, actual / exposure, 0.0)

    model = _coefficient(rate)
    perfect = _coefficient(oracle)
    return model, (model / perfect if perfect > 0 else 0.0)


def _bin_index(values: npt.NDArray[np.float64], bins: int) -> npt.NDArray[np.int64]:
    """Equal-count bins of `values`, 1-based.

    By rank rather than by value: a predicted-rate distribution with a long tail puts
    almost every row in one value-width bin, and a decile chart with nine empty bins is
    not a decile chart.
    """
    n = values.size
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    order = np.argsort(values, kind="stable")
    ranks = np.empty(n, dtype=np.int64)
    ranks[order] = np.arange(n)
    return np.minimum(ranks * bins // n, bins - 1) + 1


def _ae_cells(
    factor: str,
    values: pl.Series,
    *,
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    ae_w: npt.NDArray[np.float64],
    exposure: npt.NDArray[np.float64],
    weighted: bool,
) -> list[AeCell]:
    """FR-171's actual versus expected for every level of `values`, one `AeCell` each.

    The one statement of the A/E arithmetic: a factor's own levels and the finer levels of a
    grouping chain (FR-109) are read through it, so the two can never be computed apart.
    """
    levels = values.cast(pl.String)
    cells: list[AeCell] = []
    for level in sorted({v for v in levels.unique().to_list() if v is not None}):
        # A null row (a finer level that could not be rebuilt) is in no level's mask. Without
        # `fill_null`, comparing a series that holds a null gives a Boolean series with a null,
        # which converts to an object array (True/None/False) that numpy refuses as an index
        # (IndexError). With no null, the mask is unchanged, so a factor's own A/E reads exactly
        # as before. In practice only the finer levels hold nulls here: a fit fails on a null in
        # a Factor's own column before diagnostics run.
        mask = (levels == level).fill_null(False).to_numpy()
        actual = float(np.sum(ae_w[mask] * y[mask]))
        expected = float(np.sum(ae_w[mask] * mu[mask]))
        if expected <= 0:
            continue
        ratio = actual / expected
        # Without a weight column the interval is on the ratio, treating the claim count
        # as the only random quantity — the standard actuarial A/E interval — and
        # `actual` is that count. Under a declared weight column `actual` is a weighted
        # total, so its root is no standard error (DP-M1): the half-width is
        # `ratio·z/√Σw`, Σw being the claim count for severity. Where the weight is
        # exposure that is an approximation. With no claims (or no weight) in the cell
        # there is nothing to build one from, and a zero-width interval would read as
        # certainty rather than absence.
        sum_w = float(np.sum(ae_w[mask]))
        half: float | None
        if weighted:
            half = ratio * _NORMAL_975 / math.sqrt(sum_w) if actual > 0 and sum_w > 0 else None
        else:
            half = _NORMAL_975 * math.sqrt(actual) / expected if actual > 0 else None
        cells.append(
            AeCell(
                factor=factor,
                level=level,
                actual=actual,
                expected=expected,
                ae=ratio,
                ci_95=(ratio - half, ratio + half) if half is not None else None,
                exposure_years=Decimal(str(round(float(np.sum(exposure[mask])), 6))),
            )
        )
    return cells


def finer_level_ae(
    factor: str,
    grouping: Grouping,
    groupings: Mapping[UUID, Grouping],
    data: pl.DataFrame,
    *,
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    ae_weights: npt.NDArray[np.float64],
    exposure: npt.NDArray[np.float64],
    weighted: bool,
) -> tuple[FinerLevelAe, ...]:
    """Actual versus expected at each level finer than `factor`'s grouping (FR-109).

    The rows are the ones the partition's A/E reads, and `mu` is the model's own fitted mean
    for each: only the grouping of the rows changes, never what they are compared against, so
    no figure here moves a price. The finer levels come from `finer_levels` (decision #1908,
    option (B)); an unchained grouping gives `()`. The rows a level could not rebuild are
    reported as its "not available" row, never dropped and never an empty table.
    """
    result: list[FinerLevelAe] = []
    for name, values in _chain_levels(data, grouping, groupings):
        missing = values.is_null().to_numpy()
        result.append(
            FinerLevelAe(
                name=name,
                cells=tuple(
                    _ae_cells(
                        factor,
                        values,
                        y=y,
                        mu=mu,
                        ae_w=ae_weights,
                        exposure=exposure,
                        weighted=weighted,
                    )
                ),
                unavailable_rows=int(np.count_nonzero(missing)),
                unavailable_exposure=Decimal(str(round(float(np.sum(exposure[missing])), 6))),
                unavailable_actual=float(np.sum(ae_weights[missing] * y[missing])),
                unavailable_expected=float(np.sum(ae_weights[missing] * mu[missing])),
            )
        )
    return tuple(result)


def chained_factors(
    factors: Sequence[Factor], groupings: Mapping[UUID, Grouping] | None
) -> tuple[tuple[Factor, Grouping], ...]:
    """The Factors with a finer level (FR-109): each `grouping` Factor whose grouping has a
    parent, with that grouping, in `factors`' order.

    One rule, read by the fit (which levels it computes) and by the diagnostics read (which
    Factors the view names when no finer level was stored, #1506 slice 5), so the two cannot
    disagree. Definitions only: nothing here reads data (FR-170).
    """
    found: list[tuple[Factor, Grouping]] = []
    for factor in factors:
        if factor.type is not FactorType.GROUPING or factor.grouping_id is None:
            continue
        grouping = (groupings or {}).get(factor.grouping_id)
        if grouping is None or grouping.parent_grouping_id is None:
            continue
        found.append((factor, grouping))
    return tuple(found)


def _chained_factors_ae(
    data: pl.DataFrame,
    spec: ModelSpecCommon,
    factors: Sequence[Factor],
    groupings: Mapping[UUID, Grouping] | None,
    *,
    mu: npt.NDArray[np.float64],
) -> tuple[FactorFinerLevels, ...]:
    """`finer_level_ae` for every `grouping` Factor whose grouping has a parent (FR-109).

    `data` and `mu` are what `_partition` was given for the same partition, and `y` and the
    weights are read from them as `_partition` reads them, so each level's A/E is over the rows,
    means and weighting of that partition's `ae_by_factor` (FR-171, FR-184).

    The caller supplies every grouping of each chain in `groupings` (`grouping_chain` raises by
    name on a parent it was not given). A Factor on a grouping with no parent, and every other
    Factor type, has no finer level and no entry.
    """
    y = _response(data, spec)
    exposure = _weights(spec, data)
    ae_w = ae_weights(spec, data)
    weighted = spec.weight.kind == "column"
    entries: list[FactorFinerLevels] = []
    for factor, grouping in chained_factors(factors, groupings):
        assert groupings is not None
        entries.append(
            FactorFinerLevels(
                factor=factor.slug,
                grouping=grouping.slug,
                levels=finer_level_ae(
                    factor.slug, grouping, groupings, data,
                    y=y, mu=mu, ae_weights=ae_w, exposure=exposure, weighted=weighted,
                ),
            )
        )
    return tuple(entries)


def _finer_level_diagnostics(
    spec: ModelSpecCommon,
    factors: Sequence[Factor],
    groupings: Mapping[UUID, Grouping] | None,
    *,
    train: pl.DataFrame,
    mu_train: npt.NDArray[np.float64],
    holdout: pl.DataFrame,
    mu_holdout: npt.NDArray[np.float64],
) -> FinerLevelDiagnostics:
    """FR-109's finer level for both partitions (FR-183), each over the frame and fitted means
    its `_partition` call read. A fit asks for it with every grouping of each chain loaded
    (#1506 slice 5); without it `Diagnostics.finer_level_ae` is `None`, "not available"."""
    return FinerLevelDiagnostics(
        train=_chained_factors_ae(train, spec, factors, groupings, mu=mu_train),
        holdout=_chained_factors_ae(holdout, spec, factors, groupings, mu=mu_holdout),
    )


def _response(data: pl.DataFrame, spec: ModelSpecCommon) -> npt.NDArray[np.float64]:
    """The response a diagnostic reads (FR-127 item 7): the one the fit estimated.

    Under `excess` that is the layer response, so that an actual and an expected are on one
    quantity. Under every other treatment it is the column as recorded, as it has always been:
    a capped fit is judged against the experience it is reconciled to (FR-128).
    """
    if spec.loss_treatment.kind == "excess":
        return treated_response(data, spec, PredictionError)
    return data[spec.response_column].cast(pl.Float64).to_numpy()


def _partition(
    data: pl.DataFrame,
    spec: ModelSpecCommon,
    factors: Sequence[Factor],
    *,
    mu: npt.NDArray[np.float64],
    family: str,
    power: float = 1.5,
    theta: float | None = None,
    excluded_zero_weight: int,
    excluded_unknown_response: int | None,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
    layer: WeightExclusion | None = None,
    excluded_unseen_level: int | None = None,
    excluded_unseen_exposure: Decimal | None = None,
) -> PartitionDiagnostics:
    """Every universal metric for one partition (FR-171).

    `data` and `mu` arrive **already without** FR-111's weight-0 rows, and
    `excluded_zero_weight` and `excluded_unknown_response` are how many the caller removed,
    for FR-111's two exclusions — recorded, never silent.

    `mu` is passed in rather than predicted here, and `spec` is the **common** block: this
    is FR-171's "all model types" taken literally. Every metric below — A/E by level,
    lift, Gini, calibration, residuals — is a function of `(y, mu, weights)` and knows
    nothing about how `mu` was produced. Predicting inside would have made the one
    genuinely shared computation in `02` §3.8 the one thing each arm had to reimplement.
    """
    y = _response(data, spec)
    exposure = _weights(spec, data)
    ae_w = ae_weights(spec, data)
    weighted = spec.weight.kind == "column"
    scheme = _weighting(spec)

    expected_total = float(np.sum(ae_w * mu))
    actual_total = float(np.sum(ae_w * y))
    ae_overall = actual_total / expected_total if expected_total > 0 else 0.0

    matrix = resolve_factors(data, factors, bandings=bandings, groupings=groupings)
    cells: list[AeCell] = []
    for slug, column in matrix.terms.items():
        if column not in matrix.categorical:
            continue
        cells.extend(
            _ae_cells(
                slug,
                matrix.frame[column],
                y=y,
                mu=mu,
                ae_w=ae_w,
                exposure=exposure,
                weighted=weighted,
            )
        )

    with np.errstate(divide="ignore", invalid="ignore"):
        rate = np.where(exposure > 0, mu / exposure, 0.0)
    bins = _bin_index(rate, _BINS)

    lift: list[LiftBin] = []
    calibration: list[CalibrationBin] = []
    for b in range(1, _BINS + 1):
        mask = bins == b
        rows = int(np.count_nonzero(mask))
        if rows == 0:
            continue
        bin_exposure = float(np.sum(exposure[mask]))
        predicted_mean = float(np.sum(mu[mask])) / bin_exposure if bin_exposure > 0 else 0.0
        actual_mean = float(np.sum(y[mask])) / bin_exposure if bin_exposure > 0 else 0.0
        lift.append(
            LiftBin(
                bin=b,
                rows=rows,
                predicted=predicted_mean,
                actual=actual_mean,
                exposure_years=Decimal(str(round(bin_exposure, 6))),
            )
        )
        calibration.append(
            CalibrationBin(bin=b, rows=rows, predicted=predicted_mean, actual=actual_mean)
        )

    # The signed deviance residual: `sign(y - μ)·√dᵢ`. Clamped at zero before the root
    # because a unit deviance can land at -1e-17 on an exactly-fitted row, and `sqrt` of
    # that is `nan` — one row of which poisons every summary statistic below.
    unit = np.sign(y - mu) * np.sqrt(
        np.maximum(unit_deviance(y, mu, family=family, power=power, theta=theta), 0.0)
    )

    residuals = (
        ResidualSummary(
            mean=float(np.mean(unit)),
            std=float(np.std(unit)),
            minimum=float(np.min(unit)),
            maximum=float(np.max(unit)),
            p01=float(np.percentile(unit, 1)),
            p99=float(np.percentile(unit, 99)),
        )
        if unit.size
        else None
    )

    gini, gini_normalised = _gini(y, mu, exposure)
    return PartitionDiagnostics(
        weighting=scheme,
        rows=data.height,
        rows_excluded_zero_weight=excluded_zero_weight,
        rows_excluded_unknown_response=excluded_unknown_response,
        rows_excluded_at_or_below_attachment=(
            layer.excluded_at_or_below_attachment if layer is not None else None
        ),
        rows_with_multiple_claims=layer.multi_claim_rows if layer is not None else None,
        rows_excluded_above_splice_point=(
            layer.excluded_above_splice_point if layer is not None else None
        ),
        non_integer_amount_rows=layer.non_integer_amount_rows if layer is not None else None,
        loss_treatment=(
            spec.loss_treatment if spec.loss_treatment.kind in {"excess", "spliced"} else None
        ),
        rows_excluded_unseen_level=excluded_unseen_level,
        exposure_excluded_unseen_level=excluded_unseen_exposure,
        ae_overall=ae_overall,
        ae_by_factor=tuple(cells),
        lift=tuple(lift),
        calibration=tuple(calibration),
        gini=gini,
        gini_normalised=gini_normalised,
        residual_summary=residuals,
    )


def _type_iii(
    data: pl.DataFrame,
    spec: GlmSpec,
    factors: Sequence[Factor],
    full_deviance: float,
    *,
    power: float,
    theta: float | None = None,
    model_offset: np.ndarray | None = None,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> tuple[tuple[TypeIIITest, ...], tuple[TypeIIIOmission, ...]]:
    """Drop each factor, refit, and report the deviance it was worth (FR-172).

    A likelihood-ratio test, so the p-value means what a reader assumes: `Δdeviance` on
    `Δdf` degrees of freedom is χ². The alternative — a Wald test read off the coefficient
    table — answers a different question for a multi-level factor, and answers it one level
    at a time.

    Refitting is the cost. It is paid once, at fit time, because FR-170 says
    diagnostics are computed once and read thereafter.
    """
    from pricing_core.modelling.glm import GlmFitError, fit_glm

    if len(factors) < 2:
        # Dropping the only factor leaves an intercept-only model, which is the null
        # deviance already reported. A "test" of it would restate that number as though it
        # were a comparison.
        return (), ()

    y = _response(data, spec)

    # A factor that exists only to be crossed contributes no design column (FR-92),
    # so there is no term to test: dropping it would leave the interaction unresolvable,
    # and "keeping" it changes nothing. The interaction itself is tested instead.
    operand_ids = _operand_ids(factors)

    tests: list[TypeIIITest] = []
    omitted: list[TypeIIIOmission] = []
    for factor in factors:
        if factor.id in operand_ids:
            omitted.append(
                TypeIIIOmission(
                    factor=factor.slug, reason=TypeIIIOmissionReason.OPERAND_OF_INTERACTION
                )
            )
            continue
        remaining = [f for f in factors if f.id != factor.id]
        reduced_spec = spec.model_copy(update={"factors": tuple(f.id for f in remaining)})
        if reduced_spec.family == "tweedie":
            reduced_spec = reduced_spec.model_copy(
                update={"family_params": {"power": power}, "tweedie": None}
            )
        try:
            reduced = fit_glm(
                data, reduced_spec, remaining,
                model_offset=model_offset, bandings=bandings, groupings=groupings,
            ).result
        except GlmFitError as exc:
            if exc.code == "GLM_THREAD_POOL_UNSETTABLE":
                # A fault of the host, not of the reduced design: the full fit was made at the
                # fixed pool, and the diagnostics are refused with its code rather than a test
                # quietly left out (FR-115 as amended 2026-12-14).
                raise
            if exc.code == "GLM_DID_NOT_CONVERGE":
                # FR-115 judges every fit it makes, a reduced one too; the factor has no test,
                # and the omission says why (FR-172 as amended 2026-12-14).
                omitted.append(
                    TypeIIIOmission(
                        factor=factor.slug,
                        reason=TypeIIIOmissionReason.REDUCED_FIT_DID_NOT_CONVERGE,
                    )
                )
                continue
            # A reduced model that will not fit says nothing about the factor's
            # contribution; it says the reduced design is degenerate. Reporting a p-value
            # derived from a failed fit would be inventing evidence.
            continue

        # Recomputed from the reduced fit's own predictions rather than read off
        # `GlmFitResult.deviance` — which the spine declared and never populates, so a
        # test that trusted it would silently produce no tests at all.
        reduced_mu = predict_glm(
            reduced, data, remaining, reduced_spec,
            model_offset=model_offset, bandings=bandings, groupings=groupings,
        )
        delta = (
            deviance(y, reduced_mu, family=spec.family, power=power, theta=theta) - full_deviance
        )
        df = _term_count(factor, factors, data, bandings, groupings)
        p = float(stats.chi2.sf(max(delta, 0.0), df))
        tests.append(TypeIIITest(factor=factor.slug, deviance_delta=delta, df=df, p_value=p))
    return tuple(tests), tuple(omitted)


def _operand_ids(factors: Sequence[Factor]) -> set[UUID]:
    """The ids of every factor some `interaction` in `factors` crosses (FR-92).

    An operand has no term of its own -- the cross spans every cell it could have -- so the
    type-III block does not test it (FR-172) and neither GBM per-factor block sweeps or
    permutes it (FR-178): holding one operand alone recombines the pair into cells the fit
    never saw.
    """
    return {
        operand
        for factor in factors
        if factor.type is FactorType.INTERACTION
        for operand in factor.operand_factor_ids
    }


def _skipped_ids(factors: Sequence[Factor]) -> set[UUID]:
    """The factors neither per-factor GBM block measures on their own (FR-178).

    An interaction's operands, **and any other factor that sources an operand's column**:
    permuting or holding that column alone recombines the cross's operands into cells the
    fit never saw, whichever factor asked for it, and `predict_gbm` refuses the frame
    (FR-131). Reporting the result under the other factor's name would attribute the
    group's effect to one member of it.
    """
    operands = _operand_ids(factors)
    operand_columns = {c for f in factors if f.id in operands for c in f.source_columns}
    return operands | {
        f.id
        for f in factors
        if f.type is not FactorType.INTERACTION and operand_columns.intersection(f.source_columns)
    }


def _term_count(
    factor: Factor,
    factors: Sequence[Factor],
    data: pl.DataFrame,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> int:
    """Degrees of freedom a factor spends: levels - 1 for a categorical, 1 otherwise.

    Resolved with its **operands** rather than alone: an `interaction` has no columns of
    its own (FR-92), so resolving it by itself raises rather than counting. The
    operands come from the model's own factor list, which is why the whole list is a
    parameter — the alternative, resolving every factor here, would recompute the design
    once per term.
    """
    needed = [factor]
    if factor.type is FactorType.INTERACTION:
        by_id = {f.id: f for f in factors}
        needed += [by_id[o] for o in factor.operand_factor_ids if o in by_id]
    matrix = resolve_factors(data, needed, bandings=bandings, groupings=groupings)
    column = matrix.terms.get(factor.slug)
    if column is None or column not in matrix.categorical:
        return 1
    return max(1, matrix.frame[column].cast(pl.String).n_unique() - 1)


def _power_of(fit: GlmFitResult, spec: ModelSpec) -> float:
    """The Tweedie power a fit is described by: the profile-likelihood estimate when the
    spec asked for one (FR-114 — an estimate with its own uncertainty, not a
    constant), else the spec's declared power. Every downstream deviance consumer must
    read p here; the spec's 1.5 default is a fallback for legacy specs, not an answer."""
    if fit.tweedie is not None:
        return fit.tweedie.estimated_power
    assert isinstance(spec, GlmSpec)
    return float(spec.family_params.get("power", 1.5))


def _theta_of(spec: ModelSpec) -> float | None:
    """The negative-binomial θ (R/MASS form) a GLM spec declares; `None` for every other
    model. The NB deviance needs it and refuses to default it (PL-1856 DP-T)."""
    if isinstance(spec, GlmSpec) and spec.family == "negative_binomial":
        return float(spec.family_params["theta"])
    return None


def _glm_monotonicity(
    fit: GlmFitResult,
    spec: GlmSpec,
    factors: Sequence[Factor],
    data: pl.DataFrame,
    *,
    model_offset: np.ndarray | None,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> tuple[tuple[MonotonicityCheck, ...], tuple[MonotonicityOmission, ...]]:
    """FR-89: a GLM's declared direction is *checked (not enforced)* and a violation is
    reported — the GBM rule (`compute_gbm_diagnostics`) with the GLM scorer.

    The mean prediction over the book with the factor held at each value of its axis, in
    the axis's order; `holds` when no step moves against the direction by more than 1e-9.
    The axis is ordered where the factor has an order — a numeric column, or a banding's
    bands in the banding's own label order — and a declared direction that cannot be swept
    is recorded with its reason rather than skipped (the FR-178 pattern, PL-1856 DP-M).
    """
    checks: list[MonotonicityCheck] = []
    omitted: list[MonotonicityOmission] = []
    skipped = _skipped_ids(factors)

    def omit(factor: Factor, reason: MonotonicityOmissionReason) -> None:
        omitted.append(MonotonicityOmission(factor=factor.slug, reason=reason))

    for factor in factors:
        direction = factor.monotonic_direction
        if direction is MonotonicDirection.NONE:
            continue
        if factor.id in skipped:
            omit(factor, MonotonicityOmissionReason.OPERAND_OF_INTERACTION)
            continue
        if factor.type is FactorType.EXPRESSION:
            omit(factor, MonotonicityOmissionReason.EXPRESSION_FACTOR)
            continue

        column = factor.source_columns[0] if factor.source_columns else None
        held_values: list[object]
        if factor.type is FactorType.BANDING and column is not None:
            assert factor.banding_id is not None
            assert bandings is not None
            axis = _resolved_axis(data, factor, bandings=bandings, groupings=groupings)
            assert axis is not None
            representatives = _representatives(axis, data[column])
            held_values = [
                representatives[label]
                for label in bandings[factor.banding_id].labels
                if label in representatives
            ]
        elif (
            factor.type is FactorType.IDENTITY and column is not None
            and data[column].dtype.is_numeric()
        ):
            quantiles = [data[column].quantile(float(q)) for q in np.linspace(0.05, 0.95, 10)]
            held_values = list(
                sorted(dict.fromkeys(float(v) for v in quantiles if isinstance(v, int | float)))
            )
        else:
            omit(factor, MonotonicityOmissionReason.UNORDERED_LEVELS)
            continue

        means: list[float] = []
        for value in held_values:
            held = data.with_columns(pl.lit(value).cast(data[column].dtype).alias(column))
            mu = predict_glm(
                fit, held, factors, spec,
                model_offset=model_offset, bandings=bandings, groupings=groupings,
            )
            means.append(float(np.mean(mu)))
        steps = np.diff(np.asarray(means, dtype=np.float64))
        against = -steps if direction is MonotonicDirection.INCREASING else steps
        worst = float(max(0.0, float(against.max()) if against.size else 0.0))
        checks.append(
            MonotonicityCheck(
                factor=factor.slug, declared=direction.value,
                holds=worst <= 1e-9, worst_violation=worst,
            )
        )
    return tuple(checks), tuple(omitted)


def compute_diagnostics(
    fit: GlmFitResult,
    spec: GlmSpec,
    factors: Sequence[Factor],
    *,
    train: pl.DataFrame,
    holdout: pl.DataFrame,
    model_offset_train: np.ndarray | None = None,
    model_offset_holdout: np.ndarray | None = None,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    max_factor_count: int | None = None,
    min_exposure_per_parameter: float | None = None,
    type_iii: bool = True,
    finer_levels: bool = False,
    progress: ProgressCallback | None = None,
) -> DiagnosticsResult:
    """Everything `02` §3.8 asks of a GLM fit, for both partitions (FR-MODEL-49..55, 81).

    `train` and `holdout` are both required and neither defaults. A caller with only one
    frame is a caller about to report a one-sided diagnostic, and FR-183 calls that a
    defect — so the signature refuses it rather than the reviewer having to notice.

    `model_offset_train`/`model_offset_holdout` are the offset-from-another-model arrays
    (FR-116), required when `spec.offset.kind == "model"` — each frame is scored with
    its own, because the referenced model's linear predictor is a per-frame quantity.

    `finer_levels` also records FR-109's finer-level A/E for both partitions
    (`_finer_level_diagnostics`). The fit asks for it, on all three arms, with every grouping of
    each chain in `groupings`.
    """
    report = progress or NullProgress()
    report.check_cancelled()
    report.update(0.05, "diagnostics: train")
    # FR-111: weight-0 rows are in no statistic's population, each partition's count of them
    # is reported, and a FR-116 model offset is filtered with the frame it is aligned to.
    train_rows = drop_zero_weight_rows(train, spec)
    holdout_rows = drop_zero_weight_rows(holdout, spec)
    train, holdout = train_rows.data, holdout_rows.data
    model_offset_train = train_rows.take(model_offset_train)
    model_offset_holdout = holdout_rows.take(model_offset_holdout)
    # FR-2143: a row carrying a level the fit has no relativity for, on a Factor that does not
    # declare `map_to_base`, is excluded from every statistic and counted (a quote with it is
    # refused; evidence must not score it as another level, and a diagnostics read must not fail).
    train_unseen = drop_unseen_level_rows(
        fit, train, factors, bandings=bandings, groupings=groupings
    )
    holdout_unseen = drop_unseen_level_rows(
        fit, holdout, factors, bandings=bandings, groupings=groupings
    )
    train_unseen_exposure = _unseen_exposure(spec, train, train_unseen)
    holdout_unseen_exposure = _unseen_exposure(spec, holdout, holdout_unseen)
    if holdout_unseen.excluded > 0 and holdout_unseen.data.height == 0:
        # Excluding every row would leave a zero-row partition: refuse, coded, with the count.
        raise AllRowsUnseenError(partition="holdout", rows=holdout_unseen.excluded)
    train, holdout = train_unseen.data, holdout_unseen.data
    model_offset_train = train_unseen.take(model_offset_train)
    model_offset_holdout = holdout_unseen.take(model_offset_holdout)
    power = _power_of(fit, spec)
    theta = _theta_of(spec)
    mu_train = predict_glm(
        fit, train, factors, spec,
        model_offset=model_offset_train, bandings=bandings, groupings=groupings,
    )
    train_part = _partition(
        train, spec, factors,
        mu=mu_train,
        family=spec.family, power=power, theta=theta,
        excluded_zero_weight=train_rows.excluded,
        excluded_unknown_response=train_rows.excluded_unknown,
        layer=train_rows,
        excluded_unseen_level=train_unseen.excluded,
        excluded_unseen_exposure=train_unseen_exposure,
        bandings=bandings, groupings=groupings,
    )
    report.check_cancelled()
    report.update(0.35, "diagnostics: holdout")
    mu_holdout = predict_glm(
        fit, holdout, factors, spec,
        model_offset=model_offset_holdout, bandings=bandings, groupings=groupings,
    )
    holdout_part = _partition(
        holdout, spec, factors,
        mu=mu_holdout,
        family=spec.family, power=power, theta=theta,
        excluded_zero_weight=holdout_rows.excluded,
        excluded_unknown_response=holdout_rows.excluded_unknown,
        layer=holdout_rows,
        excluded_unseen_level=holdout_unseen.excluded,
        excluded_unseen_exposure=holdout_unseen_exposure,
        bandings=bandings, groupings=groupings,
    )
    finer = (
        _finer_level_diagnostics(
            spec, factors, groupings,
            train=train, mu_train=mu_train, holdout=holdout, mu_holdout=mu_holdout,
        )
        if finer_levels
        else None
    )

    report.update(0.55, "diagnostics: deviance and information criteria")
    y = _response(train, spec)
    mu = predict_glm(
        fit, train, factors, spec,
        model_offset=model_offset_train, bandings=bandings, groupings=groupings,
    )
    full_deviance = deviance(y, mu, family=spec.family, power=power, theta=theta)
    null_deviance = deviance(
        y, np.full_like(y, float(np.mean(y))), family=spec.family, power=power, theta=theta
    )

    parameters = len(fit.coefficients)
    dispersion = fit.dispersion if fit.dispersion is not None else 1.0
    log_likelihood = _log_likelihood(
        y, mu, family=spec.family, dispersion=dispersion
    )
    aic = -2.0 * log_likelihood + 2.0 * parameters if log_likelihood is not None else None
    bic = (
        -2.0 * log_likelihood + parameters * math.log(max(train.height, 1))
        if log_likelihood is not None
        else None
    )

    tests: tuple[TypeIIITest, ...] = ()
    tests_omitted: tuple[TypeIIIOmission, ...] = ()
    if type_iii:
        report.check_cancelled()
        report.update(0.70, "diagnostics: type-III tests")
        tests, tests_omitted = _type_iii(
            train, spec, factors, full_deviance,
            power=power, theta=theta, model_offset=model_offset_train,
            bandings=bandings, groupings=groupings,
        )

    report.check_cancelled()
    report.update(0.90, "diagnostics: declared directions")
    monotonicity, monotonicity_omitted = _glm_monotonicity(
        fit, spec, factors, train,
        model_offset=model_offset_train, bandings=bandings, groupings=groupings,
    )

    report.update(0.95, "diagnostics: complexity")
    exposure_total = float(np.sum(_weights(spec, train)))
    claims_total = float(np.sum(y))
    complexity = ComplexityDiagnostic(
        factor_count=len(factors),
        parameter_count=parameters,
        exposure_per_parameter=exposure_total / parameters if parameters else None,
        claims_per_parameter=claims_total / parameters if parameters else None,
        max_factor_count=max_factor_count,
        min_exposure_per_parameter=min_exposure_per_parameter,
    )

    report.update(1.0, "diagnostics complete")
    return DiagnosticsResult(
        universal=UniversalDiagnostics(train=train_part, holdout=holdout_part),
        complexity=complexity,
        glm=GlmDiagnostics(
            deviance=full_deviance,
            null_deviance=null_deviance,
            aic=aic,
            bic=bic,
            dispersion=dispersion,
            degrees_of_freedom=max(train.height - parameters, 0),
            type_iii_tests=tests,
            type_iii_omitted=tests_omitted,
            monotonicity=monotonicity,
            monotonicity_omitted=monotonicity_omitted,
        ),
        finer_level_ae=finer,
    )


def _family_of(fit: FitResult, spec: ModelSpec) -> tuple[str, float]:
    """The family and Tweedie power the deviance-based metrics need, for every arm.

    A GLM declares its family; a GBM's is implied by its objective, and `objective_family`
    is the one place that mapping lives; an EBM's link is identity, which is gaussian —
    the power is unused there and kept for the shared signature. Read here rather than
    passed in, because a caller who had to supply it could supply a different one for the
    backtest than the fit used — and A/E computed under two families is two numbers a
    reader will place side by side.
    """
    if isinstance(spec, GbmSpec):
        from pricing_core.modelling.gbm import objective_family

        return objective_family(spec)
    if isinstance(spec, EbmSpec):
        return "gaussian", 1.5
    assert isinstance(spec, GlmSpec)
    assert isinstance(fit, GlmFitResult)
    return spec.family, _power_of(fit, spec)


def backtest_model(
    fit: FitResult,
    spec: ModelSpec,
    factors: Sequence[Factor],
    data: pl.DataFrame,
    *,
    model_ref: str,
    dataset_version_ref: str,
    fitted_on_ref: str,
    period_from: date | None = None,
    period_to: date | None = None,
    model_offset: np.ndarray | None = None,
    booster: bytes | None = None,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    progress: ProgressCallback | None = None,
) -> BacktestSummary:
    """FR-187 — one fitted model, measured on data it was not fitted on.

    **The same `_partition` the fit ran**, which is the whole of "produces the same
    diagnostic shapes": A/E by level, lift, Gini, calibration and residuals are functions of
    `(y, mu, weights)`, so a fit-time holdout figure and a backtest figure are comparable
    because they are the same arithmetic and not because two implementations agree.

    One partition is returned, not two. The backtested population was never split, and
    labelling it a holdout would claim a split nobody made (`BacktestSummary`).

    Both arms, through `score_fitted` — FR-187 says nothing about model type, and a
    backtest that worked for GLMs alone would mean the GBM an actuary is least sure of is
    the one nothing re-measures. A GBM needs its `booster` bytes for the reason
    `score_fitted` gives.

    The refs are parameters rather than derived: `pricing-core` is handed artifacts and
    never resolves an id (ADR-703), and `BacktestSummary` is where the "other than the
    version it was fitted on" invariant is enforced — on the two refs this caller supplies.

    `model_offset` is the offset-from-another-model array (FR-116), required when
    `spec.offset.kind == "model"` — a backtest of a model-offset fit must score with the
    referenced model's linear predictor or it re-measures a different model.
    """
    report = progress or NullProgress()
    report.check_cancelled()
    report.update(0.1, "backtest: scoring")
    rows = drop_zero_weight_rows(data, spec)  # FR-111, as at fit time
    data, model_offset = rows.data, rows.take(model_offset)
    # FR-2143: a GLM's rows on a level the fit has no relativity for (Factor not declaring
    # `map_to_base`) are excluded and counted, as at fit time. A booster is not a relativity table.
    unseen_rows: int | None = None
    unseen_exposure: Decimal | None = None
    if isinstance(fit, GlmFitResult):
        unseen = drop_unseen_level_rows(
            fit, data, factors, bandings=bandings, groupings=groupings
        )
        unseen_rows, unseen_exposure = unseen.excluded, _unseen_exposure(spec, data, unseen)
        if unseen.excluded > 0 and unseen.data.height == 0:
            raise AllRowsUnseenError(partition="backtest", rows=unseen.excluded)
        data, model_offset = unseen.data, unseen.take(model_offset)
    mu = score_fitted(
        fit, spec, data, factors,
        model_offset=model_offset, bandings=bandings, groupings=groupings, booster=booster,
    )

    report.check_cancelled()
    report.update(0.5, "backtest: diagnostics")
    family, power = _family_of(fit, spec)
    partition = _partition(
        data, spec, factors,
        mu=mu, family=family, power=power, theta=_theta_of(spec),
        excluded_zero_weight=rows.excluded,
        excluded_unknown_response=rows.excluded_unknown,
        layer=rows,
        excluded_unseen_level=unseen_rows,
        excluded_unseen_exposure=unseen_exposure,
        bandings=bandings, groupings=groupings,
    )

    report.update(1.0, "backtest complete")
    return BacktestSummary(
        model_ref=model_ref,
        dataset_version_ref=dataset_version_ref,
        fitted_on_ref=fitted_on_ref,
        period_from=period_from,
        period_to=period_to,
        partition=partition,
    )


def _importances(result: GbmFitResult, booster: bytes) -> tuple[FeatureImportance, ...]:
    """Gain, cover and frequency, per feature, from the persisted booster (FR-174).

    Three measures because they disagree, and the disagreement is the finding: a feature
    the trees reach for constantly and learn little from is frequent and low-gain, and one
    number cannot show that.

    LightGBM reports `split` and `gain` and **no cover**, so `cover` comes back `None`
    there rather than zero — see `FeatureImportance.cover`.
    """
    if result.model_type == "xgboost":
        import xgboost as xgb

        loaded = xgb.Booster()
        loaded.load_model(bytearray(booster))
        gains: dict[str, Any] = dict(loaded.get_score(importance_type="total_gain"))
        covers: dict[str, Any] = dict(loaded.get_score(importance_type="total_cover"))
        weights: dict[str, Any] = dict(loaded.get_score(importance_type="weight"))
        return tuple(
            FeatureImportance(
                feature=name,
                gain=float(gains.get(name, 0.0)),
                cover=float(covers.get(name, 0.0)),
                frequency=float(weights.get(name, 0.0)),
            )
            for name in result.feature_order
        )

    import lightgbm as lgb

    loaded_lgb = lgb.Booster(model_str=booster.decode())
    gain = loaded_lgb.feature_importance(importance_type="gain")
    split = loaded_lgb.feature_importance(importance_type="split")
    names = loaded_lgb.feature_name()
    by_name = {name: index for index, name in enumerate(names)}
    return tuple(
        FeatureImportance(
            feature=slug,
            gain=float(gain[by_name[slug]]) if slug in by_name else 0.0,
            cover=None,
            frequency=float(split[by_name[slug]]) if slug in by_name else 0.0,
        )
        for slug in result.feature_order
    )


#: FR-175's cap on a categorical partial-dependence grid.
#:
#: **20 is a measurement, not a chart convention.** NFR-488 measured 0.0480 fits
#: per full-population scoring pass, so 20 passes is 0.96 of one fit — which puts a
#: GBM's per-factor block at the same order as NFR-487's budget for the GLM's, one
#: fit wall-clock per tested factor, and leaves a numeric factor's ten quantile points
#: already inside it.
DEFAULT_PARTIAL_DEPENDENCE_LEVELS = 20


def _shuffled_together(
    frame: pl.DataFrame, columns: Sequence[str], order: np.ndarray
) -> pl.DataFrame:
    """`frame` with every one of `columns` reordered by the **same** `order` (FR-177).

    One shared order permutes the operand *pairs*, which is exactly a permutation of the
    resolved cross column: the observed cell set is unchanged and nothing the fit never saw
    is built. Reordering the columns independently would pair each operand with the other's
    untouched values and manufacture unseen cells (FR-178).
    """
    return frame.with_columns([frame[c].gather(order).alias(c) for c in columns])


def _permutation_importances(
    result: GbmFitResult,
    booster: bytes,
    spec: GbmSpec,
    factors: Sequence[Factor],
    holdout: pl.DataFrame,
    *,
    repeats: int,
    seed: int,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> tuple[tuple[PermutationImportance, ...], tuple[PermutationOmission, ...]]:
    """FR-174's permutation importance, on the **holdout**, and the factors it skipped.

    Every skip is returned as a `PermutationOmission` (FR-178): the block used to `continue`
    silently, so a reader could not tell an omitted factor from one never declared.

    Split importance says how the trees were built; this says what the model would lose if
    the variable were noise, which is the question an actuary is actually asking. They
    disagree most for a feature that is split on constantly and carries little signal.

    The shuffle is over the *source column*, not the encoded feature, so a banded factor is
    permuted as the actuary understands it rather than as the design matrix stores it.
    """
    from pricing_core.modelling.gbm import objective_family, predict_gbm

    family, power = objective_family(spec)
    y = _response(holdout, spec)
    weights = _weights(spec, holdout)
    baseline_mu = predict_gbm(result, booster, holdout, factors,
                              bandings=bandings, groupings=groupings)
    baseline = deviance(y, baseline_mu.to_numpy(), family=family, power=power, weights=weights)

    skipped_ids = _skipped_ids(factors)
    out: list[PermutationImportance] = []
    omitted: list[PermutationOmission] = []
    for index, factor in enumerate(factors):
        # FR-176. An `interaction` names no source columns of its own — its
        # columns are its operands' — so indexing here raised `IndexError` for any GBM
        # declaring one, which no test covered because none fitted a GBM whose factor
        # *list* held a cross.
        #
        # FR-177 (WK-1178, not yet built) settles what to permute for the cross: every
        # operand source column under **one shared order**, which permutes the operand
        # *pairs* and so is exactly a permutation of the resolved cross column.
        #
        # FR-178: the operands are skipped, and the omission is recorded by the
        # partial-dependence block below (this block omits, as it does for a factor whose
        # column the holdout lacks). Permuting one operand alone recombines the pair into
        # cells the fit never saw, and `predict_gbm` refuses the frame with
        # `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED` -- on a sparse cross, the only kind FR-92
        # expects, that made diagnostics impossible.
        if factor.id in skipped_ids:
            omitted.append(
                PermutationOmission(
                    feature=factor.slug,
                    reason=PermutationOmissionReason.OPERAND_OF_INTERACTION,
                )
            )
            continue
        # DP-1274-DIAG (FR-178): an `expression` factor reads several source columns through
        # its formula, and `source_columns[:1]` below would shuffle only the first. That is
        # a number for the wrong quantity, so the factor is omitted with a named reason.
        if factor.type is FactorType.EXPRESSION:
            omitted.append(
                PermutationOmission(
                    feature=factor.slug,
                    reason=PermutationOmissionReason.EXPRESSION_FACTOR,
                )
            )
            continue
        # FR-177: a cross is permuted through every operand source column under ONE shared
        # order, which permutes the operand *pairs* -- exactly a permutation of the
        # resolved cross column, so no unseen pair is ever built.
        if factor.type is FactorType.INTERACTION:
            columns = _operand_columns(factor, factors)
        else:
            columns = tuple(factor.source_columns[:1])
        if not columns or any(c not in holdout.columns for c in columns):
            omitted.append(
                PermutationOmission(
                    feature=factor.slug,
                    reason=PermutationOmissionReason.NO_HOLDOUT_COLUMN,
                )
            )
            continue
        scores: list[float] = []
        for repeat in range(repeats):
            rng = np.random.default_rng(seed + index * 1_000 + repeat)
            order = rng.permutation(holdout.height)
            shuffled = _shuffled_together(holdout, columns, order)
            mu = predict_gbm(result, booster, shuffled, factors,
                             bandings=bandings, groupings=groupings)
            scores.append(
                deviance(y, mu.to_numpy(), family=family, power=power, weights=weights)
            )
        permuted = float(np.mean(scores))
        out.append(
            PermutationImportance(
                feature=factor.slug, baseline=baseline, permuted=permuted,
                degradation=permuted - baseline, repeats=repeats, seed=seed,
                shared_source_columns=_shared_source_columns(factor, columns, factors),
            )
        )
    return tuple(out), tuple(omitted)


def _share(weight: float, total_weight: float) -> float:
    """One exposure share, guarded the way `_partition` guards its own denominators.

    A frame whose weights sum to zero has no exposure to apportion, so every share is zero.
    Both operands are Python floats by this point, so dividing anyway raises
    `ZeroDivisionError` out of the middle of a diagnostics run — measured 2026-08-23 by
    removing this guard. A numpy `nan` would have survived one line further and died at
    `PartialDependencePoint`'s `ge=0.0, le=1.0` bound instead; neither failure names the
    empty book, which is why the guard is here rather than at either wall.
    """
    return weight / total_weight if total_weight > 0 else 0.0


def _weighted_levels(
    series: pl.Series, weights: npt.NDArray[np.float64]
) -> list[tuple[str, float]]:
    """Each level of a categorical column and its summed exposure, most exposed first.

    Ties break on the label so the cap keeps a reproducible set: two levels carrying equal
    exposure either side of the cut would otherwise be chosen by whatever order the group-by
    happened to produce, and a diagnostic that differs between two runs of the same fit is
    not evidence.
    """
    frame = pl.DataFrame({"__level": series.cast(pl.String), "__weight": weights})
    grouped = (
        frame.group_by("__level")
        .agg(pl.col("__weight").sum())
        .sort(["__weight", "__level"], descending=[True, False])
    )
    return [
        (str(level), float(weight))
        for level, weight in zip(
            grouped["__level"].to_list(), grouped["__weight"].to_list(), strict=True
        )
        if level is not None
    ]


def _grid_shares(
    series: pl.Series,
    grid: Sequence[float],
    weights: npt.NDArray[np.float64],
    total_weight: float,
) -> list[float]:
    """The exposure sitting at each point of a numeric grid (FR-181).

    The grid is quantile *points*, not bin edges, so the cells are the midpoints between
    consecutive points — every row falls in exactly one, and the row nearest a point counts
    toward it. Until 2026-08-23 this was `1.0 / len(grid)`: not a wrong weighting but no
    measurement at all, so a book concentrated at one end of the range plotted as a flat
    exposure profile.
    """
    if not grid:
        return []
    raw = series.cast(pl.Float64).to_numpy()
    present = ~np.isnan(raw)
    edges = np.asarray(
        [(a + b) / 2.0 for a, b in itertools.pairwise(grid)], dtype=np.float64
    )
    index = np.searchsorted(edges, raw[present], side="left")
    summed = np.bincount(index, weights=weights[present], minlength=len(grid))
    return [_share(float(summed[i]), total_weight) for i in range(len(grid))]


#: The factor types whose curve is drawn on a transformed axis rather than the raw column
#: underneath it. An `identity` factor's resolved column **is** its source column, so it is
#: absent here and takes the unchanged path. A cross is absent too, and deliberately: its
#: level is a tuple of raw values across several columns, so there is no single column to
#: hold at a representative value (FR-177, owned by WK-664).
_TRANSFORMED_FACTOR_TYPES = (FactorType.BANDING, FactorType.GROUPING)


def _resolved_axis(
    data: pl.DataFrame,
    factor: Factor,
    *,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> pl.Series | None:
    """The factor's own levels, or `None` where the factor *is* its source column.

    A banded or grouped factor was swept over its raw column until 2026-08-23: a 40-band
    age factor produced a point per integer age, labelled with the age, so the chart's axis
    was not the axis the model was fitted on (FR-175).
    """
    if factor.type not in _TRANSFORMED_FACTOR_TYPES:
        return None
    matrix = resolve_factors(data, [factor], bandings=bandings, groupings=groupings)
    return matrix.frame[matrix.terms[factor.slug]]


def _representatives(axis: pl.Series, source: pl.Series) -> dict[str, object]:
    """One raw source value per resolved level, taken from the data.

    `predict_gbm` re-runs `resolve_factors` on whatever frame it is handed and
    **overwrites** any `{slug}__resolved` column the caller wrote, so pre-resolving inside
    the sweep would be a silent no-op. The level is therefore held by holding the *source*
    column at a value that resolves to it, which puts the production resolution path under
    test rather than around it.

    The value must come from `data`: a synthesised one may fall in no band or in no group,
    and the unseen-level policy would then price the held frame as something else — or
    refuse it outright under `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED`.
    """
    frame = pl.DataFrame({"__level": axis.cast(pl.String), "__source": source})
    picked = (
        frame.filter(pl.col("__source").is_not_null())
        .group_by("__level", maintain_order=True)
        .agg(pl.col("__source").first())
    )
    return {
        str(level): value
        for level, value in zip(
            picked["__level"].to_list(), picked["__source"].to_list(), strict=True
        )
        if level is not None
    }


def _shared_source_columns(
    factor: Factor, columns: Sequence[str], factors: Sequence[Factor]
) -> tuple[str, ...]:
    """The shuffled `columns` that also source another factor (FR-177).

    A shuffle moves a column for every factor drawing on it, so the degradation it produces
    is the joint effect of all of them. Named, not refused: the common case is a factor on a
    column of its own and nothing here fires. A cross's own operands are not "another
    factor" -- moving them is the measurement.
    """
    own = {factor.id, *factor.operand_factor_ids}
    other = {c for f in factors if f.id not in own for c in f.source_columns}
    return tuple(c for c in columns if c in other)


def _operand_columns(cross: Factor, factors: Sequence[Factor]) -> tuple[str, ...]:
    """Every operand source column of `cross`, in operand order (FR-177): the columns
    `predict_gbm` re-resolves the cross from, and so the only ones a joint operation can
    move. A column two operands share is listed once.
    """
    by_id = {f.id: f for f in factors}
    columns: dict[str, None] = {}
    for operand_id in cross.operand_factor_ids:
        for column in by_id[operand_id].source_columns:
            columns[column] = None
    return tuple(columns)


def _cross_axis(
    data: pl.DataFrame,
    cross: Factor,
    factors: Sequence[Factor],
    *,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> pl.Series:
    """The cross's own levels on `data` -- its observed cells (FR-92), never the operands'
    Cartesian product (FR-177)."""
    by_id = {f.id: f for f in factors}
    needed = [cross, *(by_id[o] for o in cross.operand_factor_ids)]
    matrix = resolve_factors(data, needed, bandings=bandings, groupings=groupings)
    return matrix.frame[matrix.terms[cross.slug]]


def _cell_representatives(
    axis: pl.Series, data: pl.DataFrame, columns: Sequence[str]
) -> dict[str, tuple[object, ...]]:
    """One real row's values of `columns` per level of `axis`.

    Holding **all** operand columns at one row's values holds the operands together at one
    observed cell, which `predict_gbm` can encode; holding them independently is what
    FR-178 measured to be refused.
    """
    frame = data.select(columns).with_columns(axis.cast(pl.String).alias("__level"))
    picked = frame.filter(pl.col("__level").is_not_null()).group_by(
        "__level", maintain_order=True
    ).agg([pl.col(c).first() for c in columns])
    return {
        str(row["__level"]): tuple(row[c] for c in columns)
        for row in picked.iter_rows(named=True)
    }


def _sweep(
    result: GbmFitResult,
    booster: bytes,
    spec: GbmSpec,
    factors: Sequence[Factor],
    data: pl.DataFrame,
    factor: Factor,
    *,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
    max_levels: int,
) -> tuple[list[str], list[float], list[float], PartialDependenceOmission | None]:
    """Mean prediction with one factor held at each of its values, over the whole book.

    The book is swept rather than sampled: partial dependence averaged over a sample and
    partial dependence averaged over the portfolio differ exactly where exposure is thin,
    which is where the curve is most dramatic and least trustworthy.

    **A categorical grid is capped at `max_levels` (FR-175).** Each bar costs one
    full-population scoring pass, so an uncapped column costs one pass per distinct
    level — 10 000 of them for a column at the scale NFR-477 names. The levels the
    cap drops are **named, not pooled**: a pooled `other` bar would have to be *scored*,
    and a synthetic level the fitted model never saw is refused at encoding by
    FR-131, so there is no value the column could be held at to produce one.

    The level ranking that the cap applies and the share each surviving point emits are the
    same quantity, deliberately: a chart whose bars are ordered by one measure and labelled
    with another is a chart that cannot be read. Both are exposure (the spec's weight
    column, or ones where it declares none), not row counts — a row-count share on a motor
    book ranks a level held for a fortnight beside one held for a year (FR-181).
    """
    from pricing_core.modelling.gbm import predict_gbm

    is_cross = factor.type is FactorType.INTERACTION
    if is_cross:
        # FR-177: the cross has no column, so it is held through its operands' columns
        # together, and its grid is its own observed cells.
        columns = _operand_columns(factor, factors)
        cross_axis = _cross_axis(
            data, factor, factors, bandings=bandings, groupings=groupings
        )
        axis: pl.Series | None = cross_axis
        source: pl.Series = cross_axis
    else:
        columns = (factor.source_columns[0],)
        source = data[columns[0]]
        # The axis is the factor's, not the raw column's: a banded or grouped factor is
        # swept over its own levels and labelled with them (FR-175). `None` means the two
        # are the same column, which is every identity factor.
        axis = _resolved_axis(data, factor, bandings=bandings, groupings=groupings)
    series = source if axis is None else axis
    weights = _weights(spec, data)
    total_weight = float(weights.sum())

    if series.dtype.is_numeric():
        quantiles = np.linspace(0.05, 0.95, 10)
        raw = [series.quantile(float(q)) for q in quantiles]
        grid = [float(value) for value in raw if isinstance(value, int | float)]
        grid = sorted(dict.fromkeys(grid))
        labels = [f"{value:g}" for value in grid]
        values: list[object] = list(grid)
        shares = _grid_shares(series, grid, weights, total_weight)
        omission: PartialDependenceOmission | None = None
    else:
        ranked = _weighted_levels(series, weights)
        kept, dropped = ranked[:max_levels], ranked[max_levels:]
        # Ranked by exposure to *choose*, sorted to *present*. The emitted order stays the
        # sorted one it has always been, so introducing the cap changes which bars a curve
        # carries and never the order of the ones it already carried.
        labels = sorted(level for level, _ in kept)
        values = list(labels)
        by_level = dict(ranked)
        shares = [_share(by_level[label], total_weight) for label in labels]
        omission = None
        if dropped:
            dropped_weight = sum(weight for _, weight in dropped)
            omission = PartialDependenceOmission(
                reason=PartialDependenceOmissionReason.LEVEL_CAP,
                levels=len(dropped),
                exposure_share=min(1.0, _share(dropped_weight, total_weight)),
            )

    held_values: list[tuple[object, ...]]
    if is_cross:
        cells = _cell_representatives(series, data, columns)
        held_values = [cells[label] for label in labels]
    elif axis is not None:
        representatives = _representatives(axis, source)
        missing = [label for label in labels if label not in representatives]
        if missing:
            raise ValueError(
                f"factor {factor.slug!r} resolves to levels {missing} that no row of this "
                "frame carries a source value for, so there is nothing to hold the column "
                "at. A partial-dependence bar must be scored, not imputed (FR-175)."
            )
        held_values = [(representatives[label],) for label in labels]
    else:
        held_values = [(value,) for value in values]

    means: list[float] = []
    for cell in held_values:
        held = data.with_columns(
            [
                pl.lit(value).cast(data[column].dtype).alias(column)
                for column, value in zip(columns, cell, strict=True)
            ]
        )
        mu = predict_gbm(result, booster, held, factors, bandings=bandings, groupings=groupings)
        mean = mu.mean()
        means.append(float(mean) if isinstance(mean, int | float) else 0.0)
    return labels, means, shares, omission


def compute_gbm_diagnostics(
    result: GbmFitResult,
    booster: bytes,
    spec: GbmSpec,
    factors: Sequence[Factor],
    *,
    train: pl.DataFrame,
    holdout: pl.DataFrame,
    eval_curve: Sequence[GbmEvalPoint] = (),
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    max_factor_count: int | None = None,
    min_exposure_per_parameter: float | None = None,
    permutation_repeats: int = 1,
    max_partial_dependence_levels: int = DEFAULT_PARTIAL_DEPENDENCE_LEVELS,
    finer_levels: bool = False,
    progress: ProgressCallback | None = None,
) -> DiagnosticsResult:
    """Everything `02` §3.8 asks of a GBM fit (FR-MODEL-50, 52, 54, 55, 81).

    The universal block is the *same code* as the GLM's — `_partition` takes `mu` and knows
    nothing about how it was produced — so a GBM and a GLM fitted on one holdout report A/E,
    lift and calibration computed identically. That is what makes FR-186's comparison
    a comparison rather than two conventions side by side.

    `train` and `holdout` are both required for FR-183's reason: a one-sided
    diagnostic is a defect, and the signature refuses one rather than the reviewer noticing.
    """
    from pricing_core.modelling.gbm import objective_family, predict_gbm, tree_summary

    family, power = objective_family(spec)
    report = progress or NullProgress()
    report.check_cancelled()
    report.update(0.05, "diagnostics: train")
    # FR-111: weight-0 rows are in no statistic's population (importances, sweeps and
    # complexity below read the filtered frames), and each partition reports its count.
    train_rows = drop_zero_weight_rows(train, spec)
    holdout_rows = drop_zero_weight_rows(holdout, spec)
    train, holdout = train_rows.data, holdout_rows.data
    mu_train = predict_gbm(result, booster, train, factors,
                           bandings=bandings, groupings=groupings).to_numpy()
    train_part = _partition(
        train, spec, factors,
        mu=mu_train,
        family=family, power=power, excluded_zero_weight=train_rows.excluded,
        excluded_unknown_response=train_rows.excluded_unknown,
        layer=train_rows,
        bandings=bandings, groupings=groupings,
    )
    report.check_cancelled()
    report.update(0.30, "diagnostics: holdout")
    mu_holdout = predict_gbm(result, booster, holdout, factors,
                             bandings=bandings, groupings=groupings).to_numpy()
    holdout_part = _partition(
        holdout, spec, factors,
        mu=mu_holdout,
        family=family, power=power, excluded_zero_weight=holdout_rows.excluded,
        excluded_unknown_response=holdout_rows.excluded_unknown,
        layer=holdout_rows,
        bandings=bandings, groupings=groupings,
    )
    finer = (
        _finer_level_diagnostics(
            spec, factors, groupings,
            train=train, mu_train=mu_train, holdout=holdout, mu_holdout=mu_holdout,
        )
        if finer_levels
        else None
    )

    report.update(0.45, "diagnostics: importances")
    tree_count, max_depth, mean_depth, leaves = tree_summary(result, booster)
    importances = _importances(result, booster)

    report.check_cancelled()
    report.update(0.60, "diagnostics: permutation importance")
    permutation, permutation_omitted = _permutation_importances(
        result, booster, spec, factors, holdout,
        repeats=permutation_repeats, seed=spec.seed,
        bandings=bandings, groupings=groupings,
    )

    report.check_cancelled()
    report.update(0.75, "diagnostics: partial dependence")
    dependence: list[PartialDependence] = []
    monotonicity: list[MonotonicityCheck] = []
    skipped_ids = _skipped_ids(factors)
    for factor in factors:
        # FR-178 (clarified for FR-177): an operand of a cross, or a factor sourcing an
        # operand's column, is emitted with no points and its reason, so a reviewer sees every
        # declared factor. Swept alone it recombines the pair into cells the fit never saw,
        # which `predict_gbm` refuses. Its monotonicity check is skipped too: an operand is
        # not a booster feature (the feature order is the cross), so no constraint binds on it.
        if factor.id in skipped_ids:
            dependence.append(
                PartialDependence(
                    factor=factor.slug,
                    omitted=PartialDependenceOmission(
                        reason=PartialDependenceOmissionReason.OPERAND_OF_INTERACTION,
                    ),
                )
            )
            continue
        # DP-1274-DIAG (FR-178): `_sweep` holds `source_columns[0]`, which is not an
        # `expression` factor's input. Omitted with its reason and no points.
        if factor.type is FactorType.EXPRESSION:
            dependence.append(
                PartialDependence(
                    factor=factor.slug,
                    omitted=PartialDependenceOmission(
                        reason=PartialDependenceOmissionReason.EXPRESSION_FACTOR,
                    ),
                )
            )
            continue
        # Every factor reaching `_sweep` sources a column of its own or is a cross, which is
        # swept through its operands' columns (FR-177): `Factor._columns_match_the_type`
        # refuses any other factor with no `source_columns`.
        labels, means, shares, omitted = _sweep(
            result, booster, spec, factors, holdout, factor,
            bandings=bandings, groupings=groupings,
            max_levels=max_partial_dependence_levels,
        )
        dependence.append(
            PartialDependence(
                factor=factor.slug,
                points=tuple(
                    PartialDependencePoint(value=label, mean_prediction=mean,
                                           exposure_share=share)
                    for label, mean, share in zip(labels, means, shares, strict=True)
                ),
                omitted=omitted,
            )
        )
        direction = factor.monotonic_direction
        if direction is MonotonicDirection.NONE:
            continue
        steps = np.diff(np.asarray(means, dtype=np.float64))
        against = -steps if direction is MonotonicDirection.INCREASING else steps
        worst = float(max(0.0, float(against.max()) if against.size else 0.0))
        monotonicity.append(
            MonotonicityCheck(
                factor=factor.slug, declared=direction.value,
                holds=worst <= 1e-9, worst_violation=worst,
            )
        )

    report.update(0.95, "diagnostics: complexity")
    y = _response(train, spec)
    exposure_total = float(np.sum(_weights(spec, train)))
    claims_total = float(np.sum(y))
    complexity = ComplexityDiagnostic(
        factor_count=len(factors),
        # Leaves, not factors. A GBM has no coefficient vector, and counting factors would
        # report a stump and a thousand deep trees as equally complex — which is exactly
        # the comparison FR-185's exposure-per-parameter exists to make.
        parameter_count=leaves,
        exposure_per_parameter=exposure_total / leaves if leaves else None,
        claims_per_parameter=claims_total / leaves if leaves else None,
        max_factor_count=max_factor_count,
        min_exposure_per_parameter=min_exposure_per_parameter,
    )

    report.update(1.0, "diagnostics complete")
    return DiagnosticsResult(
        universal=UniversalDiagnostics(train=train_part, holdout=holdout_part),
        complexity=complexity,
        gbm=GbmDiagnostics(
            eval_curve=tuple(eval_curve),
            importances=importances,
            permutation_importances=permutation,
            permutation_omitted=permutation_omitted,
            partial_dependence=tuple(dependence),
            monotonicity=tuple(monotonicity),
            tree_count=tree_count,
            max_depth=max_depth,
            mean_depth=mean_depth,
        ),
        finer_level_ae=finer,
    )


def compute_ebm_diagnostics(
    result: EbmFitResult,
    spec: EbmSpec,
    factors: Sequence[Factor],
    *,
    train: pl.DataFrame,
    holdout: pl.DataFrame,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    max_factor_count: int | None = None,
    min_exposure_per_parameter: float | None = None,
    finer_levels: bool = False,
    progress: ProgressCallback | None = None,
) -> DiagnosticsResult:
    """Everything `02` §3.8 asks of an EBM fit (FR-MODEL-49, 50, 54, 55, 81).

    The universal block is the *same code* as the GLM's and GBM's — `_partition`
    takes `mu` and knows nothing about how it was produced. The EBM's family is
    gaussian (identity link); its complexity is the number of real bins across the
    exported tables, counted off `bin_weights` — the estimator is gone by the time
    this runs, and the tables are the model (ADR-705). `glm` and `gbm` blocks are
    `None`: this model has no coefficient vector, no trees, no eval curve, and its
    dependence structure *is* the transparency artifact.
    """
    family, power = "gaussian", 1.5
    report = progress or NullProgress()
    report.check_cancelled()
    report.update(0.05, "diagnostics: train")
    train_rows = drop_zero_weight_rows(train, spec)  # FR-111, as for the other arms
    holdout_rows = drop_zero_weight_rows(holdout, spec)
    train, holdout = train_rows.data, holdout_rows.data
    mu_train = predict_ebm(result, train, factors, bandings=bandings, groupings=groupings)
    train_part = _partition(
        train, spec, factors,
        mu=mu_train,
        family=family, power=power, excluded_zero_weight=train_rows.excluded,
        excluded_unknown_response=train_rows.excluded_unknown,
        layer=train_rows,
        bandings=bandings, groupings=groupings,
    )
    report.check_cancelled()
    report.update(0.30, "diagnostics: holdout")
    mu_holdout = predict_ebm(result, holdout, factors, bandings=bandings, groupings=groupings)
    holdout_part = _partition(
        holdout, spec, factors,
        mu=mu_holdout,
        family=family, power=power, excluded_zero_weight=holdout_rows.excluded,
        excluded_unknown_response=holdout_rows.excluded_unknown,
        layer=holdout_rows,
        bandings=bandings, groupings=groupings,
    )
    finer = (
        _finer_level_diagnostics(
            spec, factors, groupings,
            train=train, mu_train=mu_train, holdout=holdout, mu_holdout=mu_holdout,
        )
        if finer_levels
        else None
    )

    report.update(0.95, "diagnostics: complexity")
    # Real bins, not terms and not slots. `bin_weights` zeroes the unused base slot,
    # the trailing missing-value slot and any empty bins, so the nonzero count is what
    # the model actually uses — and a grid counts its cells, which is what makes a pair
    # interaction's cost visible rather than one more term (FR-185).
    parameter_count = sum(
        int((np.asarray(term.bin_weights) != 0).sum()) for term in result.terms
    )
    y = _response(train, spec)
    exposure_total = float(np.sum(_weights(spec, train)))
    claims_total = float(np.sum(y))
    complexity = ComplexityDiagnostic(
        factor_count=len(factors),
        parameter_count=parameter_count,
        exposure_per_parameter=exposure_total / parameter_count if parameter_count else None,
        claims_per_parameter=claims_total / parameter_count if parameter_count else None,
        max_factor_count=max_factor_count,
        min_exposure_per_parameter=min_exposure_per_parameter,
    )

    report.update(1.0, "diagnostics complete")
    return DiagnosticsResult(
        universal=UniversalDiagnostics(train=train_part, holdout=holdout_part),
        complexity=complexity,
        glm=None,
        gbm=None,
        finer_level_ae=finer,
    )
