"""GLM fitting with `glum` (`02` FR-110, FR-111, FR-112, FR-113, FR-114, FR-115, §5.2).

What this module owes its caller, in the spec's own terms:

* **FR-111** — the actuarial defaults are applied by the *spec*, not here: frequency
  is Poisson, log link, `offset = log(exposure)`, and `GlmSpec` refuses a Poisson model
  with no offset at the type. A fit function that silently supplied a default would make
  the override invisible, and FR-111 requires an override to be recorded.
* **FR-113** — every coefficient carries estimate, standard error, z, p-value and a
  95 % interval, and every categorical factor gets a relativity table with the base level
  marked. Not optional extras: `02` R5 makes uncertainty part of what an estimate *is*.
* **FR-115** — non-convergence, rank deficiency and separation are **named errors**
  with the offending terms identified. The failure mode this exists to prevent is a
  degenerate fit returned as though it were a result. Those three are the conditions the
  requirement names; every *other* refusal `glum` raises is named too, as
  `GLM_FIT_FAILED`, because a library traceback reaching the caller is the same failure
  wearing a different coat.
* **ADR-705** — what comes back is data. No estimator is returned, pickled or stored; a
  Model must be re-scorable by a process that never imported `glum`.
"""

from __future__ import annotations

import ctypes
import hashlib
import itertools
import json
import math
import time
import warnings
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Final, Literal
from uuid import UUID

import numpy as np
import numpy.typing as npt
import polars as pl
from scipy import stats

from model_schema import (
    AboveRangePolicy,
    Banding,
    BelowRangePolicy,
    BlobRef,
    Coefficient,
    CrossValidationDiagnostics,
    CvFoldMetric,
    CvPathPoint,
    Factor,
    FactorType,
    GlmFitResult,
    GlmSpec,
    Grouping,
    RelativityLevel,
    TweediePowerFit,
    TweedieProfilePoint,
    UnseenCellReport,
    UnseenCellState,
    UnseenLevelGap,
    UnseenLevelReach,
)
from pricing_core.data.splits import assign_folds
from pricing_core.modelling.bandings import check_fit_bandings
from pricing_core.modelling.diagnostics import deviance
from pricing_core.modelling.factors import CROSS_SEPARATOR, FactorMatrix, resolve_factors
from pricing_core.modelling.groupings import check_fit_groupings, fit_exposure
from pricing_core.modelling.loss_treatment import treated_response
from pricing_core.modelling.tweedie_density import tweedie_log_density
from pricing_core.modelling.weights import require_usable_weights
from pricing_core.progress import NullProgress, ProgressCallback

__all__ = [
    "COVARIANCE_MEDIA_TYPE",
    "GlmFit",
    "GlmFitError",
    "decode_covariance",
    "encode_covariance",
    "fit_glm",
]

#: The exact two-sided 97.5 % normal quantile. Spelled out because 1.96 is a rounding of
#: it, and a rounded interval is a different interval.
_NORMAL_975 = 1.959963984540054

#: |β| past which a fit is separation rather than an effect. `exp(20)` is 4.9e8 — a
#: relativity no book contains.
_SEPARATION_ETA = 20.0

#: The covariance blob is JSON, for the reason the booster is `xgboost_json` and never a
#: pickle (ADR-705): a stored artifact must be readable by something that did not fit it.
COVARIANCE_MEDIA_TYPE = "application/json"

PROFILE_CI_CUTOFF: float = float(stats.chi2.ppf(0.95, 1))
# FR-114: the 95% profile-likelihood interval keeps the powers whose log-likelihood
# is within chi2_0.95(1)/2 of the maximum — the likelihood-ratio cutoff with one degree
# of freedom, the power itself.


class GlmFitError(RuntimeError):
    """A fit that cannot be returned as a result (FR-115).

    `code` is the platform error code the API surfaces: `GLM_DID_NOT_CONVERGE`,
    `GLM_RANK_DEFICIENT`, `GLM_SEPARATION_DETECTED` — the three conditions FR-115
    names — `GLM_THREAD_POOL_UNSETTABLE` (FR-115 as amended 2026-12-14), or
    `GLM_FIT_FAILED`, the residual code for a library refusal that is none of them. Every
    one of these is a fit that *cannot be returned*; a code carried as data because
    `pricing-core` cannot import the backend's registry (ADR-703).
    """

    def __init__(self, code: str, message: str, *, terms: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.terms = tuple(terms)


@dataclass(frozen=True)
class GlmFit:
    """What a GLM fit returns: the artifact, the covariance bytes it addresses, and — when
    `spec.select_by == "cv"` — the cross-validation diagnostics (FR-112, FR-182).

    Two values rather than one for the reason `GbmFit` is two — `pricing-core` cannot store
    a blob (ADR-703) and the artifact cannot hold a `p x p` matrix (`02` §4.8, and the
    field comment on `covariance_blob`). The `BlobRef` inside `result` is already complete,
    because a content-addressed reference is a pure function of the payload, so the caller's
    job is to store `covariance_bytes` under that digest — and a caller that forgets has a
    reference resolving to nothing rather than a model that half exists.

    The GBM arm reached this shape first and this is the GLM arm arriving at it, not a
    second convention: one dataclass per fit, carrying the artifact and the bytes it names.
    """

    result: GlmFitResult
    covariance_bytes: bytes
    cv: CrossValidationDiagnostics | None = None


def encode_covariance(terms: Sequence[str], matrix: npt.NDArray[np.float64]) -> bytes:
    """Serialise `V` with the term order that makes it readable.

    **The term order is stored inside the blob, not merely alongside it.** A covariance
    matrix is positional, and `x'Vx` computed against a design built in a different order
    is a variance for a model nobody fitted — which comes out a plausible positive number,
    so nothing downstream would catch it. Storing the names lets the scorer *assert* the
    order it is about to use, which is what FR-126 does for the GBM's `base_margin`
    and for the same reason: the silent failure is the one worth a byte.

    Canonical JSON — sorted keys, no incidental whitespace — because the digest is taken
    over these bytes and two encodings of one matrix must not be two blobs.
    """
    if matrix.shape != (len(terms), len(terms)):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            f"the covariance matrix is {matrix.shape} for {len(terms)} terms. A "
            "non-square matrix, or one that does not match the coefficient vector, cannot "
            "be paired with the terms it is supposed to describe.",
            terms=terms,
        )
    payload = {
        "terms": list(terms),
        "matrix": [[float(value) for value in row] for row in matrix],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def decode_covariance(
    payload: bytes, terms: Sequence[str]
) -> npt.NDArray[np.float64]:
    """Read `V` back, **refusing** a blob whose term order is not the one asked for.

    The check is the reason this is a named function rather than a `json.loads`. A stored
    covariance matrix is positional: pair it with a design built in a different order and
    `x'Vx` is the variance of a linear combination nobody estimated. That comes out a
    plausible positive number, so no downstream assertion catches it and the interval is
    simply wrong — the failure mode FR-126 guards for the GBM's `base_margin`, in the
    other direction.

    `terms` is the caller's expected order, intercept first, as `encode_covariance` wrote it.
    """
    try:
        document = json.loads(payload)
        stored = list(document["terms"])
        matrix = np.asarray(document["matrix"], dtype=np.float64)
    except (ValueError, KeyError, TypeError) as exc:
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "the covariance blob is not a covariance matrix this module wrote: "
            f"{exc}. An interval cannot be derived from it.",
            terms=terms,
        ) from exc
    if stored != list(terms):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "the covariance blob was written for a different set of terms than the "
            "coefficients it is being paired with. Using it positionally would report the "
            "variance of a linear combination that was never estimated, which reads as a "
            "valid interval.",
            terms=terms,
        )
    if matrix.shape != (len(stored), len(stored)):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            f"the covariance blob holds a {matrix.shape} matrix for {len(stored)} terms.",
            terms=terms,
        )
    return matrix


def _covariance_ref(payload: bytes) -> BlobRef:
    """The complete reference, computed here so the caller only has to store the bytes."""
    return BlobRef(
        sha256=hashlib.sha256(payload).hexdigest(),
        bytes=len(payload),
        media_type=COVARIANCE_MEDIA_TYPE,
    )


def _levels(series: pl.Series, exposure: pl.Series | None) -> list[str]:
    """A factor's levels, **base first**, chosen by `largest_exposure` (`02` §4.1).

    The base was "first alphabetically", which the schema's own `base_level_method` says it
    is not. It matters beyond tidiness: every other level's relativity is expressed against
    the base, so a base holding 5 % of the exposure gives every relativity the standard
    error of a thin cell. With no exposure column the largest **count** is the same idea
    with the only weight available.

    `cast(pl.String)` throughout rather than Python's `str()`: polars renders a boolean as
    `"true"`, `str(True)` gives `"True"`, and the two never matched — a boolean factor
    produced an all-zero dummy and was then reported as collinear.
    """
    text = series.cast(pl.String)
    observed = [v for v in text.unique().sort().to_list() if v is not None]
    if not observed:
        return []

    weights: dict[str, float] = {}
    for level in observed:
        mask = text == level
        weights[level] = (
            float(exposure.cast(pl.Float64).filter(mask).sum())
            if exposure is not None
            else float(mask.sum())
        )
    base = max(observed, key=lambda level: (weights[level], level))
    return [base, *[level for level in observed if level != base]]


def _design(
    matrix: FactorMatrix, exposure: pl.Series | None
) -> tuple[pl.DataFrame, dict[str, list[str]]]:
    """One-hot the categoricals, base level excluded, and keep the mapping.

    Built here rather than handed to `glum`'s formula interface so the base level is a
    decision this module makes and records — FR-113 requires the base to be *marked*,
    and a base chosen inside a library is one nobody can point at.
    """
    frame = matrix.frame
    columns: dict[str, pl.Series] = {}
    levels: dict[str, list[str]] = {}

    for slug, column in matrix.terms.items():
        series = frame[column]
        if column in matrix.categorical:
            observed = _levels(series, exposure)
            levels[slug] = observed
            text = series.cast(pl.String)
            for level in observed[1:]:  # index 0 is the base
                columns[f"{slug}[{level}]"] = (text == level).cast(pl.Float64)
        else:
            columns[slug] = series.cast(pl.Float64)

    return pl.DataFrame(columns), levels



def _theta(spec: GlmSpec) -> float | None:
    """The spec's declared NB θ (R/MASS form); `None` for every other family."""
    return spec.family_params.get("theta") if spec.family == "negative_binomial" else None


def r_theta_from_glum_theta(glum_theta: float) -> float:
    """θ in R/MASS `glm.nb` form (variance μ + μ²/θ) from glum's (variance μ + θ·μ²).

    The two are reciprocals. This and `glum_family` are the only places the conversion is
    written, so a θ copied from R is never silently inverted (ruling of 2026-10-22 16:02:49).
    """
    return 1.0 / float(glum_theta)


def glum_family(
    name: str, *, power: float | None = None, theta: float | None = None
) -> Any:
    """The platform's family name (`GlmSpec.family`, FR-110) as `glum` spells it.

    `glum` writes `inverse.gaussian` and `negative.binomial`; the spec writes underscores,
    and an untranslated name raised `GLM_FIT_FAILED` with a message about the response's
    domain. Tweedie takes its power positionally (`tweedie(1.5)`; `tweedie(p=1.5)` parses
    as `float("p=1.5")`). A negative binomial takes `theta` in the **R/MASS** form and is
    handed to `glum` as `NegativeBinomialDistribution(1/θ)`; it is never defaulted, because
    `glum`'s own 1.0 is a modelling judgement.
    """
    from glum import NegativeBinomialDistribution  # type: ignore[import-untyped]

    if name == "negative_binomial":
        if theta is None or not theta > 0.0:
            raise ValueError("a negative_binomial fit needs a declared theta > 0 (R/MASS form)")
        return NegativeBinomialDistribution(1.0 / theta)
    if name == "tweedie":
        if power is None:
            raise ValueError("a tweedie fit needs its power")
        return f"tweedie({power})"
    if name == "inverse_gaussian":
        return "inverse.gaussian"
    return name


def _fit_cv_path(
    data: pl.DataFrame,
    x: np.ndarray,
    response: np.ndarray,
    *,
    spec: GlmSpec,
    family: Any,
    link: Any,
    offset: np.ndarray | None,
    weights: np.ndarray | None,
    report: ProgressCallback,
    terms: Sequence[str] = (),
) -> tuple[float, CrossValidationDiagnostics]:
    """Score every alpha in `spec.cv.alphas` over `spec.cv.folds` held-out folds, and
    return the alpha with the lowest mean held-out deviance alongside the full scanned
    path (FR-112, FR-182).

    Refits `len(cv.alphas) * cv.folds` times against the same design `fit_glm` already
    built for the final fit — CV selects the penalty a single fit at that alpha would use,
    so the folds are drawn from `x`/`response`/`offset`/`weights` directly. `data` is
    passed only so `assign_folds` can read `key_column`/`time_column` by name; the fold
    index it returns is what actually slices the arrays. `terms` are the design's column names,
    which a fold fit's refusal names as the final fit's does (FR-115).
    """
    from glum import GeneralizedLinearRegressor

    cv = spec.cv
    assert cv is not None  # GlmSpec's validator guarantees this whenever select_by == "cv"

    fold_of_row = assign_folds(
        data,
        method=cv.method,
        seed=spec.seed,
        folds=cv.folds,
        key_column=cv.key_column,
        time_column=cv.time_column,
    )

    power = float(spec.family_params.get("power", 1.5)) if spec.family == "tweedie" else 1.5
    theta = _theta(spec)

    path: list[CvPathPoint] = []
    fold_metrics_at_selected: tuple[CvFoldMetric, ...] = ()
    best_alpha = cv.alphas[0]
    best_mean = math.inf

    for step, alpha in enumerate(cv.alphas):
        report.check_cancelled()
        report.update(
            0.16 + 0.13 * (step / len(cv.alphas)),
            f"cross-validating alpha={alpha:g} ({step + 1}/{len(cv.alphas)})",
        )
        scores: list[float] = []
        metrics_this_alpha: list[CvFoldMetric] = []
        for fold in range(cv.folds):
            test_mask = fold_of_row == fold
            train_mask = ~test_mask
            if not test_mask.any() or not train_mask.any():
                raise GlmFitError(
                    "GLM_CV_FOLD_EMPTY",
                    f"fold {fold} of {cv.folds} has no held-out rows (or no training rows) "
                    f"at alpha={alpha:g}. A fold cannot be scored, or trained, on nothing "
                    "— widen the fold count or check `key_column`/`time_column` for skew.",
                )
            fold_estimator = GeneralizedLinearRegressor(
                family=family, link=link, alpha=alpha, l1_ratio=spec.l1_ratio,
                max_iter=spec.max_iter, gradient_tol=spec.tolerance, fit_intercept=True,
            )
            fold_offset = offset[train_mask] if offset is not None else None
            fold_weights = weights[train_mask] if weights is not None else None
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                fold_estimator.fit(
                    x[train_mask], response[train_mask],
                    sample_weight=fold_weights, offset=fold_offset,
                )
            _require_converged(
                fold_estimator, spec,
                fit=f"the cross-validation fit of fold {fold} at alpha={alpha:g}",
                terms=terms,
            )
            held_offset = offset[test_mask] if offset is not None else None
            mu = fold_estimator.predict(x[test_mask], offset=held_offset)
            held_weights = weights[test_mask] if weights is not None else None
            denom = (
                float(held_weights.sum())
                if held_weights is not None
                else float(test_mask.sum())
            )
            score = deviance(
                response[test_mask], mu, family=spec.family, power=power, theta=theta,
                weights=held_weights,
            ) / denom
            scores.append(score)
            metrics_this_alpha.append(
                CvFoldMetric(fold=fold, rows=int(test_mask.sum()), score=score)
            )
        mean_score = float(np.mean(scores))
        std_score = float(np.std(scores, ddof=0))
        path.append(CvPathPoint(alpha=alpha, mean_score=mean_score, std_score=std_score))
        if mean_score < best_mean:
            best_mean = mean_score
            best_alpha = alpha
            fold_metrics_at_selected = tuple(metrics_this_alpha)

    return best_alpha, CrossValidationDiagnostics(
        method=cv.method, seed=spec.seed, folds=cv.folds, metric="deviance",
        selected_alpha=best_alpha, path=tuple(path), fold_metrics=fold_metrics_at_selected,
    )


def _profile_log_likelihood(
    y: npt.NDArray[np.float64],
    mu: npt.NDArray[np.float64],
    weights: npt.NDArray[np.float64] | None,
    phi: float,
    power: float,
) -> float:
    """FR-114: the profile log-likelihood at one scanned power.

    L = sum_i w_i log f(y_i; mu_i, phi, power), weights 1.0 when none are declared — the
    log-likelihood of the data under the Tweedie series density at the fitted mean and
    the profiled dispersion. The density carries the p-dependent normaliser, which is
    why this profile is informative where the deviance profile was not (02 §3.4
    amendment 2026-08-21).
    """
    log_f = tweedie_log_density(y, mu, phi, power)
    if weights is not None:
        log_f = weights * log_f
    return float(np.sum(log_f))


def _estimate_tweedie_power(
    data: pl.DataFrame,
    x: np.ndarray,
    response: np.ndarray,
    *,
    spec: GlmSpec,
    link: Any,
    offset: np.ndarray | None,
    weights: np.ndarray | None,
    report: ProgressCallback,
) -> TweediePowerFit:
    """FR-114: the Tweedie power by profile likelihood over `spec.tweedie.p_grid`.

    Refits the GLM once per scanned power with the power fixed, and scores each refit by
    the profile log-likelihood L(p) = sum_i w_i log f(y_i; mu_i(p), phi_hat(p), p) of
    the Tweedie series density (Dunn & Smyth 2005, `tweedie_density`) at the
    mean-deviance dispersion estimate phi_hat = D(p)/n — the dispersion is profiled,
    not jointly maximised (the saddlepoint route). The argmax is the estimate; the 95%
    profile-likelihood interval is read from the curve at the `chi2_0.95(1)`
    likelihood-ratio cutoff (log-likelihood within `PROFILE_CI_CUTOFF/2` of the
    maximum), interpolating linearly between scanned points. A maximum at either edge of
    the scan is refused — the scan found no interior maximum, and the edge is not an
    estimate.
    """
    assert spec.tweedie is not None
    grid = spec.tweedie.p_grid
    y = response

    from glum import GeneralizedLinearRegressor

    profile: list[TweedieProfilePoint] = []
    for step, p in enumerate(grid):
        family = f"tweedie({float(p)})"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fit_ = GeneralizedLinearRegressor(
                family=family, link=link, alpha=spec.alpha, l1_ratio=spec.l1_ratio,
                max_iter=spec.max_iter, gradient_tol=spec.tolerance, fit_intercept=True,
            ).fit(x, y, offset=offset, sample_weight=weights)
        mu = np.asarray(fit_.predict(x, offset=offset))
        d = deviance(y, mu, family="tweedie", power=p, weights=weights)
        n_eff = float(weights.sum()) if weights is not None else float(len(y))
        phi_hat = d / n_eff  # the mean-deviance (saddlepoint) dispersion estimate
        profile.append(
            TweedieProfilePoint(
                power=p,
                log_likelihood=_profile_log_likelihood(y, mu, weights, phi_hat, p),
            )
        )
        report.check_cancelled()
        report.update(
            0.16 + 0.13 * (step + 1) / len(grid),
            f"profiling tweedie power {step + 1}/{len(grid)}",
        )
    curve = tuple(profile)
    best = max(curve, key=lambda point: point.log_likelihood)
    if best is curve[0] or best is curve[-1]:
        raise GlmFitError(
            "GLM_TWEEDIE_POWER_GRID_EDGE",
            f"the profile over tweedie.p_grid={tuple(grid)} is maximised at its "
            f"{'first' if best is curve[0] else 'last'} point ({best.power}), so the "
            "maximum lies at or beyond the scan's edge — not an estimate. Widen the grid "
            "towards the maximum or reconsider the model (FR-114).",
        )
    lo, hi = _profile_ci(curve, best.log_likelihood - PROFILE_CI_CUTOFF / 2.0, best.power)
    return TweediePowerFit(
        estimated_power=best.power, ci_lower=lo, ci_upper=hi, level=0.95, curve=curve,
    )


def _profile_ci(
    curve: tuple[TweedieProfilePoint, ...],
    threshold: float,
    estimate: float,
) -> tuple[float, float]:
    """FR-114: the powers where the profile log-likelihood crosses the threshold,
    linearly interpolated between scanned points. The profile is a hill around its
    maximum on a fine enough grid, so exactly two crossings exist: ascending on the left
    arm (the lower bound), descending on the right arm (the upper bound)."""
    powers = [point.power for point in curve]
    logliks = [point.log_likelihood for point in curve]

    def crossing(lo: int, hi: int) -> float:
        a, b = logliks[lo], logliks[hi]
        frac = (threshold - a) / (b - a) if b != a else 0.5
        return float(powers[lo] + frac * (powers[hi] - powers[lo]))

    lower, upper = powers[0], powers[-1]
    for i in range(len(curve) - 1):
        a, b = logliks[i], logliks[i + 1]
        if a <= threshold <= b:
            # ascending through the threshold, left arm: the lower bound
            lower = crossing(i, i + 1)
        if b <= threshold <= a:
            # descending through the threshold, right arm: the upper bound
            upper = crossing(i, i + 1)
    if lower > estimate or upper < estimate:
        # The curve never re-crossed below/above the threshold within the scan: the
        # interval is one-sided and the scan must widen — refuse rather than persist a
        # CI the validator would reject anyway.
        raise GlmFitError(
            "GLM_TWEEDIE_POWER_GRID_EDGE",
            f"the profile interval is not bracketed within tweedie.p_grid={tuple(powers)} "
            "at the chi2_0.95(1) cutoff — the scan is too narrow around the maximum.",
        )
    return lower, upper


def _model_offset(
    data: pl.DataFrame, spec: GlmSpec, model_offset: np.ndarray | None
) -> np.ndarray:
    """The `kind="model"` offset: the referenced model's linear predictor, which
    pricing-core cannot resolve itself — the caller supplies it (FR-116). Missing
    it would fit as though no offset were declared: named, never silent."""
    if model_offset is None:
        raise GlmFitError(
            "MODEL_OFFSET_MISSING",
            "offset kind 'model' requires the resolved offset array (model_offset), and "
            "none was supplied. The fit job resolves offset_model_ref before fitting "
            "(FR-116).",
            terms=[str(spec.offset.offset_model_ref)],
        )
    if model_offset.shape != (data.height,):
        raise GlmFitError(
            "MODEL_OFFSET_MISSING",
            f"model_offset has {model_offset.shape[0]} rows for {data.height} data rows "
            "(FR-116).",
            terms=[str(spec.offset.offset_model_ref)],
        )
    if not np.all(np.isfinite(model_offset)):
        raise GlmFitError(
            "MODEL_OFFSET_MISSING",
            "model_offset carries non-finite values; the referenced model's linear "
            "predictor must be finite (FR-116).",
            terms=[str(spec.offset.offset_model_ref)],
        )
    return np.asarray(model_offset, dtype=np.float64)


#: The OpenMP thread pool every GLM fit runs at (FR-115 as amended 2026-12-14, ADR-2190). At
#: one thread a negative binomial fit stalled at a gradient of 1.91e-08 against 1e-08 and was
#: refused; at two or more it converged, and the coefficients of every family agreed to
#: 5.6e-16. A fixed pool makes the result a function of the spec and the library versions,
#: not of the host's CPU count or of an operator's `OMP_NUM_THREADS`.
GLM_OPENMP_THREADS: Final = 4


@contextmanager
def fixed_openmp_pool() -> Iterator[int]:
    """Run the body at `GLM_OPENMP_THREADS` OpenMP threads, and restore the previous pool.

    The limit is read back after it is set: a pool that is not exactly the fixed size, or no
    OpenMP pool at all, is refused as `GLM_THREAD_POOL_UNSETTABLE`, so no fit is made at a pool
    that is not known. glum's compiled modules bring the OpenMP runtime with them, so the
    caller imports glum before entering. The previous limits are restored however the body
    ends, a refused fit included, and also when the set itself fails part-way. A restore that
    fails is noted on the body's own exception rather than replacing it.
    """
    from threadpoolctl import ThreadpoolController, threadpool_info, threadpool_limits

    before: list[tuple[Any, int]] = []
    try:
        before = [
            (lib, lib.num_threads)
            for lib in ThreadpoolController().select(user_api="openmp").lib_controllers
        ]
        limiter = threadpool_limits(limits=GLM_OPENMP_THREADS, user_api="openmp")
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        refusal = GlmFitError(
            "GLM_THREAD_POOL_UNSETTABLE",
            f"the OpenMP thread pool could not be set to {GLM_OPENMP_THREADS}: {exc!r}. "
            "A GLM fit runs only at its fixed pool (ADR-2190); nothing was fitted.",
        )
        # No limiter exists to restore from, but the set may have changed some pools first.
        # Each pool is put back on its own, and a pool that cannot be is noted on the refusal:
        # the library whose set just failed may fail again, and must not replace the refusal.
        for lib, threads in before:
            try:
                lib.set_num_threads(threads)
            except Exception as restore_error:
                refusal.add_note(
                    f"restoring the outer OpenMP pool of {getattr(lib, 'filepath', lib)!s} "
                    f"also failed: {restore_error!r}"
                )
        raise refusal from exc
    try:
        openmp = [p for p in threadpool_info() if p["user_api"] == "openmp"]
        pools = [int(p["num_threads"]) for p in openmp]
        if not pools or any(n != GLM_OPENMP_THREADS for n in pools):
            raise GlmFitError(
                "GLM_THREAD_POOL_UNSETTABLE",
                f"the OpenMP thread pool reads {pools or 'absent'} after it was set to "
                f"{GLM_OPENMP_THREADS}. A GLM fit runs only at its fixed pool (ADR-2190); "
                "nothing was fitted.",
            )
        # `OMP_THREAD_LIMIT` caps the threads a parallel region gets without changing the pool
        # size read above, so the limit is read from each runtime too; one that cannot be read
        # is an unknown pool.
        limits = [_omp_thread_limit(p.get("filepath")) for p in openmp]
        if any(limit is None or limit < GLM_OPENMP_THREADS for limit in limits):
            shown = ["unreadable" if limit is None else limit for limit in limits]
            raise GlmFitError(
                "GLM_THREAD_POOL_UNSETTABLE",
                f"the OpenMP thread limit reads {shown}, so a pool of {GLM_OPENMP_THREADS} "
                "cannot be known to run (set `OMP_THREAD_LIMIT` to 4 or more, or leave it "
                "unset). A GLM fit runs only at its fixed pool (ADR-2190); nothing was fitted.",
            )
        # `OMP_DYNAMIC` true lets the runtime give a parallel region fewer threads than the
        # pool, by load, while the pool still reads 4; read from each runtime as the limit is,
        # and one that cannot be read is an unknown pool too.
        dynamic = [_omp_dynamic(p.get("filepath")) for p in openmp]
        if any(flag is None or flag != 0 for flag in dynamic):
            shown_dynamic = ["unreadable" if flag is None else bool(flag) for flag in dynamic]
            raise GlmFitError(
                "GLM_THREAD_POOL_UNSETTABLE",
                f"dynamic thread adjustment reads {shown_dynamic}, so a pool of "
                f"{GLM_OPENMP_THREADS} cannot be known to run (set `OMP_DYNAMIC` to false, or "
                "leave it unset). A GLM fit runs only at its fixed pool (ADR-2190); nothing was "
                "fitted.",
            )
        yield GLM_OPENMP_THREADS
    except BaseException as body_error:
        try:
            limiter.restore_original_limits()
        except Exception as restore_error:
            body_error.add_note(f"restoring the outer OpenMP pool also failed: {restore_error!r}")
        raise
    else:
        limiter.restore_original_limits()


def _omp_thread_limit(path: str | None) -> int | None:
    """`omp_get_thread_limit()` of the OpenMP runtime loaded from `path`, or `None` if it
    cannot be read."""
    return _omp_query(path, "omp_get_thread_limit")


def _omp_dynamic(path: str | None) -> int | None:
    """`omp_get_dynamic()` of the OpenMP runtime loaded from `path` (non-zero when the runtime may
    run a region on fewer threads than the pool), or `None` if unreadable."""
    return _omp_query(path, "omp_get_dynamic")


def _omp_query(path: str | None, name: str) -> int | None:
    """An argument-free `int` query of the OpenMP API, or `None` if it cannot be read.

    Read through `ctypes` from the library threadpoolctl reports; the runtime is already
    loaded, so this opens no new copy of it. Both queries read the calling thread's setting,
    which is the thread the fit runs on.
    """
    if not path:
        return None
    try:
        query = getattr(ctypes.CDLL(path), name)
    except (OSError, AttributeError):
        return None
    query.restype = ctypes.c_int
    query.argtypes = []
    return int(query())


def fit_glm(
    data: pl.DataFrame,
    spec: GlmSpec,
    factors: Sequence[Factor],
    *,
    model_offset: np.ndarray | None = None,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    progress: ProgressCallback | None = None,
) -> GlmFit:
    """Fit `spec` over `data`, returning data rather than an estimator.

    `factors`, `bandings` and `groupings` are passed explicitly rather than read from the
    spec's ids: `pricing-core` resolves shapes, not references — looking one up would need
    a database, which ADR-703 forbids this package.

    `spec.seed` is the only seed, because it is what `spec_hash` pins — the spec alone must
    reproduce the fit (NFR-481). There is no `seed` argument: one existed, was read by
    nothing, and was removed 2026-08-22 (OQ-599, FR-179).

    When the spec carries `tweedie`, the Tweedie power is estimated by profile likelihood
    over `tweedie.p_grid` and recorded with its 95% profile-likelihood interval on
    `.result.tweedie` (FR-114).

    `progress` is `00` §5.5's injected callback. It was dropped from this signature during
    the spine and a long fit then sat at one fraction for its whole duration, which is the
    failure FR-400 exists to prevent. The stages are the four that actually take time,
    reported before each rather than after, so the label names what is happening now.

    The whole fit, the cross-validation path and the Tweedie power estimate included, runs at
    the fixed OpenMP pool of `fixed_openmp_pool`, and the result records it as
    `openmp_threads` (FR-115 as amended 2026-12-14, ADR-2190).
    """
    import glum  # noqa: F401  # its compiled modules load the OpenMP runtime the pool is set on

    with fixed_openmp_pool() as threads:
        fit = _fit_glm(
            data, spec, factors, model_offset=model_offset, bandings=bandings,
            groupings=groupings, progress=progress,
        )
    return replace(fit, result=fit.result.model_copy(update={"openmp_threads": threads}))


def _fit_glm(
    data: pl.DataFrame,
    spec: GlmSpec,
    factors: Sequence[Factor],
    *,
    model_offset: np.ndarray | None = None,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    progress: ProgressCallback | None = None,
) -> GlmFit:
    """`fit_glm`'s body, run inside the fixed OpenMP pool."""
    from glum import GeneralizedLinearRegressor, TweedieLink

    report = progress or NullProgress()
    report.check_cancelled()
    # FR-111: a row whose declared weight is exactly 0 is absent from everything below, and
    # an unusable (negative, null, non-finite) weight is refused here, before `glum`.
    rows = require_usable_weights(data, spec, GlmFitError)
    data, model_offset = rows.data, rows.take(model_offset)
    # FR-100, over the rows actually fitted (after the weight-0 exclusion above): an empty band
    # is refused before `glum`, a thin one is recorded on the fit result.
    banding_warnings = check_fit_bandings(data, factors, bandings)
    grouping_unmapped = check_fit_groupings(
        data, factors, groupings, fit_exposure(data, spec.offset)
    )
    report.update(0.05, "resolving factors")
    matrix = resolve_factors(data, factors, bandings=bandings, groupings=groupings)
    exposure_series = (
        data[str(spec.offset.column)]
        if spec.offset.kind == "log_column" and spec.offset.column in data.columns
        else None
    )
    report.update(0.15, "building the design matrix")
    design, levels = _design(matrix, exposure_series)
    if design.width == 0:
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "the design matrix has no columns — every factor resolved to nothing, so "
            "there is nothing to estimate.",
        )

    response = treated_response(data, spec, GlmFitError)
    x = design.to_numpy()

    offset = None
    if (
        spec.offset.kind in {"log_column", "column"}
        and data.schema.get(str(spec.offset.column)) == pl.Boolean
    ):
        raise GlmFitError(
            "OFFSET_REQUIRED_FOR_FREQUENCY" if spec.offset.kind == "log_column"
            else "MODEL_OFFSET_MISSING",
            f"{spec.offset.column!r} is a Boolean column and an offset column must hold "
            "numbers, so the column is refused rather than cast. Nothing was estimated.",
        )
    if spec.offset.kind == "log_column":
        exposure = data[str(spec.offset.column)].cast(pl.Float64).to_numpy()
        if np.any(exposure <= 0):
            raise GlmFitError(
                "OFFSET_REQUIRED_FOR_FREQUENCY",
                f"{spec.offset.column!r} has non-positive values, and log(exposure) is the "
                "offset (FR-111). A row with zero exposure contributes no information "
                "and must be filtered before fitting, not silently logged.",
            )
        offset = np.log(exposure)
    elif spec.offset.kind == "column":
        offset = data[str(spec.offset.column)].cast(pl.Float64).to_numpy()
    elif spec.offset.kind == "model":
        offset = _model_offset(data, spec, model_offset)

    weights = None
    if spec.weight.kind == "column":
        weights = data[str(spec.weight.column)].cast(pl.Float64).to_numpy()

    # `glum` has no `"inverse"` spelling. Its link vocabulary is identity/log/logit/cloglog/
    # tweedie, and the string reaches `fit` unrecognised and raises a bare `ValueError` from
    # inside the library. The link is not missing, only unnamed: `TweedieLink(p)` is
    # `mu**(1-p)`, so `TweedieLink(2)` **is** `1/mu`. FR-110 declares `inverse`
    # supported and `GlmSpec.link` accepts it, and `predict._inverse_link` has always
    # implemented it — the gap was here, in the translation, and it killed every Gamma fit
    # on the canonical link at `estimator.fit`.
    link: Any = TweedieLink(2) if spec.link == "inverse" else spec.link

    # `glum` takes the power **positionally**: `tweedie(1.5)`. Written `tweedie(p=1.5)` it
    # parses the power by calling `float("p=1.5")`, so every burning cost fit raised a bare
    # `ValueError` from inside the library — not even a named `GlmFitError`, and the whole
    # family was dead. The range is `GlmSpec`'s to check: it is a fact about the spec.
    family: Any = spec.family
    tweedie_fit: TweediePowerFit | None = None
    if family == "tweedie":
        if spec.tweedie is not None:
            tweedie_fit = _estimate_tweedie_power(
                data, x, response, spec=spec, link=link, offset=offset,
                weights=weights, report=report,
            )
        power = (
            tweedie_fit.estimated_power
            if tweedie_fit is not None
            else float(spec.family_params.get("power", 1.5))
        )
        family = glum_family("tweedie", power=power)
    else:
        family = glum_family(family, theta=_theta(spec))

    cv_diagnostics: CrossValidationDiagnostics | None = None
    fit_alpha = spec.alpha
    if spec.select_by == "cv":
        report.check_cancelled()
        report.update(0.16, f"cross-validating over {len(spec.cv.alphas)} alpha(s)")  # type: ignore[union-attr]
        fit_alpha, cv_diagnostics = _fit_cv_path(
            data, x, response, spec=spec, family=family, link=link,
            offset=offset, weights=weights, report=report, terms=design.columns,
        )

    estimator = GeneralizedLinearRegressor(
        family=family,
        link=link,
        alpha=fit_alpha,
        l1_ratio=spec.l1_ratio,
        max_iter=spec.max_iter,
        gradient_tol=spec.tolerance,
        fit_intercept=True,
    )

    report.check_cancelled()
    report.update(0.30, f"fitting {spec.family} over {data.height:,} rows", terms=design.width)
    started = time.perf_counter()
    try:
        # The solver's warnings are not the convergence rule (below): a line-search warning
        # says "convergence" without the fit having failed to converge.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            estimator.fit(x, response, sample_weight=weights, offset=offset)
    except np.linalg.LinAlgError as exc:
        # `glum` raises this from its own solve when the design is singular. Translated
        # rather than propagated: FR-115 requires a *named* error with the offending
        # terms, and a library traceback names an internal slice index instead.
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "the design matrix is singular: two or more terms are collinear, so their "
            "coefficients are not separately identified. Drop one, or combine them into a "
            "single factor.",
            terms=design.columns,
        ) from exc
    except ValueError as exc:
        # **This clause must stay below the `LinAlgError` one**: `np.linalg.LinAlgError`
        # subclasses `ValueError` (numpy 2.5.2, verified), so reordering these two would
        # route every singular design here and `GLM_RANK_DEFICIENT` would never be raised
        # again. First match wins, and the specific clause is the first one.
        #
        # The residual clause, and deliberately *not* `GLM_RANK_DEFICIENT`. `glum` refuses
        # several classes of input before it solves anything, all of them as a bare
        # `ValueError`, and none of them collinearity — measured against glum 3.4.1:
        #
        #   * `Some value(s) of y are out of the valid range for familyGammaDistribution.`
        #     — a nil-settlement row in a Gamma severity response, a negative count under
        #     Poisson, a negative burning cost under Tweedie.
        #   * `Sample weights must be non-negative.` / `must not all be zero.` /
        #     `must have the same length as y.`
        #   * `No variation in `y`. Coefficients can't be estimated.` — an all-zero
        #     response under Poisson or Tweedie.
        #   * sklearn's `Input y contains NaN` / `contains infinity`.
        #
        # One code rather than one per class, for the reason `MODELS_NOT_COMPARABLE`
        # covers four causes: the *name* must not assert a cause it cannot know, and the
        # only way to tell these apart is to pattern-match `glum`'s prose — which would pin
        # a permanent error code (`CLAUDE.md` §5) to a library's message text, so a reworded
        # sentence upstream would silently reroute the failure and no test would see it.
        # The cause is carried verbatim in the message instead, where being wrong about it
        # is impossible.
        raise GlmFitError(
            "GLM_FIT_FAILED",
            f"glum refused the fit: {exc} The response, the weights or the offset are "
            "outside what this family and link can be fitted on — check the response "
            "column against the family's domain (Gamma and Tweedie need strictly "
            "positive values, Poisson non-negative ones), the weight column for "
            "negative or all-zero values, and both for nulls. Nothing was estimated.",
            terms=design.columns,
        ) from exc
    elapsed = time.perf_counter() - started

    iterations = _require_converged(estimator, spec, fit="the fit", terms=design.columns)

    report.update(0.80, "standard errors and intervals")
    covariance = _covariance(
        estimator, design.columns, x, response, offset=offset, weights=weights
    )
    coefficients = _coefficients(estimator, design.columns, covariance, link=spec.link)
    _refuse_separation(coefficients)
    report.update(0.95, "relativity tables")
    relativities = _relativities(matrix, levels, coefficients, spec, link=spec.link)
    unseen_level_gaps = _unseen_level_gaps(relativities, factors, bandings, groupings)
    unseen_cell_reports = _unseen_cell_reports(relativities, factors, bandings, groupings)

    covariance_bytes = encode_covariance(["intercept", *design.columns], covariance)

    report.update(1.0, "fitted")
    return GlmFit(
        result=GlmFitResult(
            converged=True,
            iterations=iterations,
            fit_seconds=round(elapsed, 3),
            coefficients=coefficients,
            banding_warnings=banding_warnings,
            rows_excluded_at_or_below_attachment=rows.excluded_at_or_below_attachment,
            rows_with_multiple_claims=rows.multi_claim_rows,
            rows_excluded_above_splice_point=rows.excluded_above_splice_point,
            non_integer_amount_rows=rows.non_integer_amount_rows,
            grouping_unmapped=grouping_unmapped,
            relativities=relativities,
            dispersion=_dispersion(estimator, x, response, weights=weights, offset=offset),
            deviance=None,
            rows=data.height,
            library_versions=_versions(),
            covariance_blob=_covariance_ref(covariance_bytes),
            tweedie=tweedie_fit,
            unseen_level_gaps=unseen_level_gaps,
            unseen_cell_reports=unseen_cell_reports,
        ),
        covariance_bytes=covariance_bytes,
        cv=cv_diagnostics,
    )


def _require_converged(
    estimator: Any, spec: GlmSpec, *, fit: str, terms: Sequence[str] = ()
) -> int:
    """Refuse `GLM_DID_NOT_CONVERGE` unless the solve converged; return its iteration count.

    FR-115 as amended 2026-12-14: convergence is the solver's own test on its final state — the
    gradient of its last iteration below `gradient_tol` — and never the text of a warning. It
    judges the final fit and each cross-validation fold fit. The Tweedie profile refits are not
    judged yet: whether a refit that stopped short refuses the fit is undecided (FR-114, #2123). A
    closed-form solve is exact and has no iterations to test, so it is converged; any other solve
    that reports no final gradient has not shown convergence. `fit` names the solve in the
    refusal.
    """
    gradient = _final_gradient(estimator)
    iterations = int(getattr(estimator, "n_iter_", 0) or 0)
    converged = gradient is not None and gradient < spec.tolerance
    if not (converged or _solved_in_closed_form(estimator)):
        reached = "no final gradient" if gradient is None else f"a final gradient of {gradient:.3g}"
        raise GlmFitError(
            "GLM_DID_NOT_CONVERGE",
            f"{fit} did not converge: after {iterations} of at most {estimator.max_iter} "
            f"iterations the solver reported {reached} against a tolerance of "
            f"{spec.tolerance:.3g}. Returned coefficients would be wherever the solver "
            "stopped, which is not an estimate — raise `max_iter`, loosen `tolerance`, or "
            "look for separation in the factors.",
            terms=terms,
        )
    return iterations


def _solved_in_closed_form(estimator: Any) -> bool:
    """Whether glum solved the fit in closed form rather than by iteration.

    glum 3.5.0 takes its closed-form path (`_tikhonov_solver`) for a Gaussian fit on the
    identity link with no L1 penalty: one direct least-squares solve, `n_iter_` 1 and
    `diagnostics_` `None`. glum records the path it took in `_solver`; that attribute is read
    here because it is the only record of it, and a Gaussian fit's convergence test fails
    loudly (`GLM_DID_NOT_CONVERGE`) if a later glum renames it.
    """
    return (
        getattr(estimator, "_solver", None) == "closed-form"
        and getattr(estimator, "diagnostics_", None) is None
    )


def _final_gradient(estimator: Any) -> float | None:
    """The gradient norm glum's IRLS solver reports for its last iteration, or `None`.

    It is the figure the solver's own convergence test compares with `gradient_tol`
    (`glum._solvers.check_convergence`, glum 3.5.0); `diagnostics_` holds one row per iteration.
    """
    rows = getattr(estimator, "diagnostics_", None)
    if not rows:
        return None
    value = rows[-1].get("convergence") if isinstance(rows[-1], dict) else None
    return float(value) if value is not None and math.isfinite(float(value)) else None


#: The most unfitted cells named per interaction term, and the most producible cells enumerated
#: to name them (above it the report carries the count only). Both are stated in the view.
_CELL_EXAMPLE_CAP = 5
_CELL_ENUMERATION_LIMIT = 10_000


def _operand_levels(
    factor: Factor,
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> list[str] | Literal["open"] | None:
    """Every level an operand can produce; `"open"` when its levels are the data's (an IDENTITY
    or unbanded operand: only the levels the cross's own cells show can be known); `None` when it
    cannot be computed at all (a nested interaction, or an artifact the caller did not supply)."""
    if factor.type is FactorType.INTERACTION:
        return None
    if factor.banding_id is not None and factor.type in (FactorType.BANDING, FactorType.EXPRESSION):
        banding = (bandings or {}).get(factor.banding_id)
        if banding is None:
            return None
        extra = [] if banding.null_level is None else [banding.null_level]
        return sorted({*banding.labels, *extra})
    if factor.type is FactorType.GROUPING and factor.grouping_id is not None:
        grouping = (groupings or {}).get(factor.grouping_id)
        return None if grouping is None else sorted(grouping.target_levels)
    return "open"


def _unseen_cell_reports(
    relativities: Mapping[str, Sequence[RelativityLevel]],
    factors: Sequence[Factor],
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> tuple[UnseenCellReport, ...]:
    """One report per `interaction` Factor: the cells its operands can produce that the fit has
    no relativity for (FR-2143). Every term is reported. An operand whose levels are the data's
    (IDENTITY) cannot be listed, so its levels are taken from the cross's own fitted cells and the
    report is
    a `lower_bound`: pairings of levels the fit saw separately and never together. Levels the fit
    never saw at all are not counted. `not_examined` stays for what cannot be computed: a nested
    interaction, an artifact not supplied, a level holding the separator."""
    by_id = {f.id: f for f in factors}
    reports: list[UnseenCellReport] = []
    for factor in factors:
        if factor.type is not FactorType.INTERACTION:
            continue
        operands = [by_id.get(i) for i in factor.operand_factor_ids]
        raw = [
            None if operand is None else _operand_levels(operand, bandings, groupings)
            for operand in operands
        ]
        fitted = {entry.level for entry in relativities.get(factor.slug, ())}
        split = [cell.split(CROSS_SEPARATOR) for cell in fitted]
        if (
            any(domain is None for domain in raw)
            # a level that itself holds the separator makes a cell ambiguous to split
            or any(len(parts) != len(raw) for parts in split)
        ):
            reports.append(
                UnseenCellReport(
                    factor=factor.slug, state=UnseenCellState.NOT_EXAMINED,
                    example_cap=_CELL_EXAMPLE_CAP,
                )
            )
            continue
        lower_bound = any(domain == "open" for domain in raw)
        domains = [
            sorted({parts[i] for parts in split}) if domain == "open" else list(domain or ())
            for i, domain in enumerate(raw)
        ]
        sets = [set(domain) for domain in domains]
        producible = math.prod(len(s) for s in sets)
        inside = sum(
            all(part in s for part, s in zip(parts, sets, strict=True)) for parts in split
        )
        examples: tuple[str, ...] = ()
        state = UnseenCellState.LOWER_BOUND if lower_bound else UnseenCellState.COUNT_ONLY
        if producible <= _CELL_ENUMERATION_LIMIT:
            state = UnseenCellState.LOWER_BOUND if lower_bound else UnseenCellState.EXAMINED
            examples = tuple(
                itertools.islice(
                    (
                        cell
                        for parts in itertools.product(*domains)
                        if (cell := CROSS_SEPARATOR.join(parts)) not in fitted
                    ),
                    _CELL_EXAMPLE_CAP,
                )
            )
        reports.append(
            UnseenCellReport(
                factor=factor.slug, state=state, producible=producible,
                unfitted=producible - inside, examples=examples, example_cap=_CELL_EXAMPLE_CAP,
            )
        )
    return tuple(reports)


def _unseen_level_gaps(
    relativities: Mapping[str, Sequence[RelativityLevel]],
    factors: Sequence[Factor],
    bandings: Mapping[UUID, Banding] | None,
    groupings: Mapping[UUID, Grouping] | None,
) -> tuple[UnseenLevelGap, ...]:
    """Each level a Factor can produce that the fit has no relativity for (FR-2143).

    A Banding's labels are all fitted (FR-100 refuses an empty band), but its `null_level` is
    not checked there: a fit on in-range, non-null rows has no relativity for it, and a null or
    out-of-range quote lands on it. A Grouping's target levels are listed the same way. An
    `interaction`'s cells are reported by `_unseen_cell_reports`."""
    gaps: list[UnseenLevelGap] = []
    for factor in factors:
        fitted = {entry.level for entry in relativities.get(factor.slug, ())}
        if factor.slug not in relativities:
            continue
        banding = (bandings or {}).get(factor.banding_id) if factor.banding_id else None
        if (
            banding is not None
            and banding.null_level is not None
            and banding.null_level not in fitted
        ):
            reached = [UnseenLevelReach.NULL_VALUE]
            if banding.below_range is BelowRangePolicy.NULL_LEVEL:
                reached.append(UnseenLevelReach.BELOW_RANGE)
            if banding.above_range is AboveRangePolicy.NULL_LEVEL:
                reached.append(UnseenLevelReach.ABOVE_RANGE)
            gaps.append(
                UnseenLevelGap(
                    factor=factor.slug, level=banding.null_level, reached_by=tuple(reached)
                )
            )
        grouping = (groupings or {}).get(factor.grouping_id) if factor.grouping_id else None
        if grouping is not None:
            gaps.extend(
                UnseenLevelGap(
                    factor=factor.slug, level=level,
                    reached_by=(UnseenLevelReach.GROUPING_TARGET,),
                )
                for level in sorted(grouping.target_levels)
                if level not in fitted
            )
    return tuple(gaps)


def _covariance(
    estimator: Any,
    terms: Sequence[str],
    x: np.ndarray,
    y: np.ndarray,
    *,
    offset: np.ndarray | None,
    weights: np.ndarray | None,
) -> npt.NDArray[np.float64]:
    """`V`, the coefficient covariance matrix — FR-113's errors and FR-194's.

    **This replaced a call to `estimator.std_errors()`, and costs nothing extra.** glum's
    `std_errors` is defined as `sqrt(covariance_matrix(...).diagonal())` — verified against
    the installed source, not assumed — so the matrix was already being computed on every
    fit and everything off the diagonal thrown away. FR-194's interval needs
    `x'Vx`, which is off-diagonal: `Var(sum b_j x_j)` is not the sum of the coefficient
    variances unless the estimates are independent, which for a design with a shared
    intercept they never are. Keeping what was already computed is the whole change.

    `robust=False` is explicit because **glum's default is `True`** — the HC-1 sandwich.
    That is a defensible estimator and a different one, and FR-113 asks for the
    model-based standard error that pairs with the z and p-value beside it.

    The ordering is glum's: index 0 is the intercept, then the design columns in order.
    Verified rather than assumed — a column with a hundredth of the variance of its
    neighbour carries the correspondingly larger standard error at the expected index.
    """
    names = ["intercept", *terms]
    try:
        matrix = np.asarray(
            estimator.covariance_matrix(
                x, y, sample_weight=weights, offset=offset, robust=False
            ),
            dtype=np.float64,
        )
    except (np.linalg.LinAlgError, ValueError) as exc:
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "the coefficient covariance matrix could not be computed: the information "
            "matrix is singular, so two or more terms are collinear and their coefficients "
            "are not separately identified.",
            terms=names,
        ) from exc
    if matrix.shape != (len(names), len(names)):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            f"the estimator returned a {matrix.shape} covariance matrix for {len(names)} "
            "coefficients. Pairing it with the terms by position would attach a variance "
            "to the wrong term, which is worse than reporting none.",
            terms=names,
        )
    return matrix


def _coefficients(
    estimator: Any,
    terms: Sequence[str],
    covariance: npt.NDArray[np.float64],
    *,
    link: str,
) -> tuple[Coefficient, ...]:
    """Estimates with the uncertainty `02` R5 makes non-optional.

    **The standard errors come from `glum`**, as the diagonal of the matrix `_covariance`
    obtained from it. They used to be computed here from a working weight derived from the
    *link* — `W = mu` for a log link, `1` otherwise — which is the Fisher information for
    Poisson and for nothing else. It ignores the family's variance function and the
    dispersion φ, so a Gamma severity model over amounts in minor units reported intervals
    roughly **forty-eight times too narrow**: a nominal 95 % interval with measured
    coverage of 7 %. `02` §8 had already recorded that glum's `std_errors()` was "verified
    to exist, not assumed"; this hand-rolled a replacement for a verified path and got it
    wrong for every family the spec supports except one.
    """
    coef = np.asarray(estimator.coef_, dtype=np.float64)
    intercept = float(getattr(estimator, "intercept_", 0.0))
    beta = np.concatenate([[intercept], coef])
    names = ["intercept", *terms]

    variances = covariance.diagonal()
    if np.any(variances < 0):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "a coefficient has a negative variance on the diagonal of the covariance "
            "matrix, which is not a covariance matrix. Reported rather than square-rooted "
            "into a NaN standard error that would read as an unidentified term.",
            terms=[name for name, v in zip(names, variances, strict=True) if v < 0],
        )
    std_errors = np.sqrt(variances)

    if len(std_errors) != len(beta):
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            f"the estimator returned {len(std_errors)} standard errors for {len(beta)} "
            "coefficients. Pairing them by position would attach an interval to the wrong "
            "term, which is worse than reporting none.",
            terms=names,
        )

    unidentified = [
        name
        for name, error in zip(names, std_errors, strict=True)
        if not np.isfinite(error) or error < 0
    ]
    if unidentified:
        raise GlmFitError(
            "GLM_RANK_DEFICIENT",
            "a coefficient has no finite standard error, which means the fit did not "
            "identify it. Reported rather than returned as an estimate with no uncertainty "
            "(`02` R5).",
            terms=unidentified,
        )

    out: list[Coefficient] = []
    for name, estimate, std_error in zip(names, beta, std_errors, strict=True):
        error = float(std_error)
        z = float(estimate / error) if error > 0 else 0.0
        p_value = float(2.0 * stats.norm.sf(abs(z)))
        half = _NORMAL_975 * error
        out.append(
            Coefficient(
                term=name,
                estimate=float(estimate),
                std_error=error,
                z=z,
                p_value=min(max(p_value, 0.0), 1.0),
                ci_95=(float(estimate - half), float(estimate + half)),
                # A relativity is `exp(β)`, which is a reading of a **multiplicative**
                # model. Under `logit` or `identity` the level's effect is additive on the
                # link scale and there is no relativity to report.
                relativity=float(np.exp(estimate)) if link == "log" else None,
            )
        )
    return tuple(out)


def _refuse_separation(coefficients: Sequence[Coefficient]) -> None:
    """FR-115 names separation; nothing detected it.

    A perfectly separated logit returned `converged=True` with a coefficient of **640** and
    p=0 — a degenerate fit presented as a result, which is the failure the requirement
    exists to forbid. The threshold is on the linear predictor: `exp(20)` is 4.9 x 10⁸, a
    relativity no book contains, so a coefficient past it is a boundary the optimiser walked
    to rather than an effect the data supports.
    """
    extreme = [c.term for c in coefficients if abs(c.estimate) > _SEPARATION_ETA]
    if extreme:
        raise GlmFitError(
            "GLM_SEPARATION_DETECTED",
            f"{', '.join(extreme)} reached |β| > {_SEPARATION_ETA}, which means the "
            "response is perfectly (or nearly perfectly) predicted by those terms and the "
            "likelihood has no interior maximum. The estimate is where the optimiser "
            "stopped, not an effect size — drop the term, merge the level, or penalise.",
            terms=extreme,
        )


def _dispersion(
    estimator: Any,
    x: np.ndarray,
    y: np.ndarray,
    *,
    weights: np.ndarray | None,
    offset: np.ndarray | None,
) -> float | None:
    """The scale parameter φ, where the family has one to estimate.

    Poisson and binomial fix it at 1; Gamma, Gaussian, inverse-Gaussian and Tweedie do not,
    and it is the factor the old standard errors were missing. Persisted because `02` §4.8
    carries it in the Model artifact, and because a reader cannot tell a Gamma fit's
    intervals from a Poisson's without it.
    """
    try:
        value = float(
            estimator.family_instance.dispersion(
                y,
                estimator.predict(x, offset=offset),
                sample_weight=weights,
            )
        )
    except Exception:  # an estimate the family cannot supply is reported as absent
        return None
    return value if np.isfinite(value) else None


def _relativities(
    matrix: FactorMatrix,
    levels: dict[str, list[str]],
    coefficients: Sequence[Coefficient],
    spec: GlmSpec,
    *,
    link: str,
) -> dict[str, tuple[RelativityLevel, ...]]:
    """The table an actuary reads: one row per level, base marked (FR-113).

    The base carries relativity 1.0 by construction — it is what everything else is
    expressed against, and showing it blank is how a reader ends up thinking a factor has
    one fewer level than it has.

    **Only under a multiplicative link.** A missing coefficient used to fall back to 1.0,
    and `Coefficient.relativity` is `None` for any non-log link — so a logit model produced
    a table of 1.0s for a factor spanning eighteen log-odds, reported as no effect
    anywhere. Now the estimate is carried instead and the relativity left absent, which is
    the true statement.
    """
    by_term = {c.term: c for c in coefficients}
    exposure_column = spec.offset.column if spec.offset.kind == "log_column" else None
    # The **resolved** frame, not the caller's. A banding contributes a column that exists
    # only after resolution, and grouping the raw frame by it raises — or, worse, groups by
    # the pre-banding column and reports exposure against the wrong levels.
    data = matrix.frame

    tables: dict[str, tuple[RelativityLevel, ...]] = {}
    for slug, observed in levels.items():
        if not observed:
            continue
        column = matrix.terms[slug]
        exposures: dict[str, float] = {}
        if exposure_column and exposure_column in data.columns:
            grouped = (
                data.group_by(column)
                .agg(pl.col(exposure_column).cast(pl.Float64).sum().alias("e"))
                .to_dicts()
            )
            exposures = {str(row[column]): float(row["e"]) for row in grouped}

        rows = [
            RelativityLevel(
                level=observed[0],
                relativity=1.0 if link == "log" else None,
                estimate=0.0,
                is_base=True,
                exposure=exposures.get(observed[0]),
            )
        ]
        for level in observed[1:]:
            coefficient = by_term.get(f"{slug}[{level}]")
            rows.append(
                RelativityLevel(
                    level=level,
                    relativity=coefficient.relativity if coefficient else None,
                    estimate=coefficient.estimate if coefficient else None,
                    is_base=False,
                    exposure=exposures.get(level),
                )
            )
        tables[slug] = tuple(rows)
    return tables


def _versions() -> dict[str, str]:
    import glum

    return {"glum": glum.__version__, "polars": pl.__version__}
