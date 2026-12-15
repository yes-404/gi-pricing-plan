"""Bandings: continuous columns cut into levels an actuary can rate on (`02` §3.2).

Four requirements shape everything here:

* **FR-97** — bands are ordered, exhaustive and non-overlapping, with *explicit*
  handling of nulls and out-of-range values. The explicitness is the requirement: a
  silently clamped driver age of 3 is a data defect that has become a price.
* **FR-98** — the platform *proposes*; the actuary edits; what is stored is what was
  accepted. So `propose_banding` returns a complete `Banding` rather than a set of numbers,
  and nothing here writes anything.
* **FR-99** — the proposal carries its evidence: per-band exposure, claim count,
  frequency, severity and burning cost with intervals, as of derivation. Computed with
  `01`'s own `one_way`, because a band is a level and `01` FR-61 already defines what
  a level's statistics are. Two implementations of "the frequency of this cell" would
  disagree in the fourth digit and nobody would know which screen was right.
* **FR-100** — a band that meets neither the minimum exposure nor the minimum claim
  count is reported; an **empty** band always fails.

**Where the last band ends.** Under `closed="left"` band *i* is `[bᵢ, bᵢ₊₁)`, except the
last, which is `[bₙ₋₁, bₙ]` — closed at both ends. Without that the observed maximum falls
*outside* every band of a banding derived from the observed range, and a proposal would
declare its own source data out of range. `closed="right"` is the mirror image.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from typing import Literal
from uuid import UUID

import numpy as np
import polars as pl

from model_schema import (
    AboveRangePolicy,
    ArtifactRef,
    Banding,
    BandingMeasure,
    BandingMethod,
    BandingProposal,
    BandingWarning,
    BelowRangePolicy,
    ClaimCountBandingWarning,
    ExposureBandingWarning,
    Factor,
    FactorType,
    OneWayRow,
    new_uuid7,
)
from pricing_core.data.expressions import (
    ExpressionError,
    GrammarProfile,
    compile_expression,
    referenced_columns,
)
from pricing_core.data.profile import one_way
from pricing_core.modelling.errors import BandingError, FactorResolutionError
from pricing_core.safe_error import safe_error_text

__all__ = [
    "apply_banding",
    "band_statistics",
    "check_banding",
    "check_fit_bandings",
    "propose_banding",
    "source_columns_of",
]

#: `credibility` merging stops here rather than at one band. A single band is not a
#: banding; it is the column removed from the model, which is a decision an actuary makes
#: rather than one a merge loop reaches.
_MIN_BANDS = 2


def _subject(over: Banding | BandingProposal) -> str:
    """What a banding is cut over, for a message: its column or its expression's text."""
    return over.column if over.column is not None else str(over.source_expression)


def source_columns_of(
    over: Banding | BandingProposal, available: Iterable[str]
) -> tuple[str, ...]:
    """The dataset columns a banding (or proposal) reads, among `available` (`RL-1615`).

    A column banding reads its column. An expression banding reads the columns its
    expression names, parsed by the one parser in the `factor` profile with the dataset
    version's columns as the bound symbols: a name that is not among them is refused with
    its position (FR-95).
    """
    if over.column is not None:
        return (over.column,)
    names = frozenset(available)
    try:
        read = referenced_columns(
            str(over.source_expression), profile=GrammarProfile.FACTOR, symbols=names
        )
    except (ExpressionError, SyntaxError) as exc:
        raise FactorResolutionError(
            f"the source_expression {over.source_expression!r} is refused: "
            f"{safe_error_text(exc)} (FR-95)."
        ) from exc
    return tuple(sorted(read))


def refuse_boolean_source(series: pl.Series, *, reader: str, column: str) -> None:
    """A source a reader takes as a number holds a number: a Boolean is a changed dtype (FR-87).

    A Boolean would otherwise land in a band or scale a slope like any number, so it
    is refused before the cast. The text names the reader and the column, never a value
    (NFR-499).
    """
    if series.dtype == pl.Boolean:
        raise FactorResolutionError(
            f"{reader} reads {column!r}, a Boolean column, as a number. A Boolean source is a "
            "changed dtype for a reader that takes a number (FR-87)."
        )


def _cut_values(frame: pl.DataFrame, over: Banding | BandingProposal) -> pl.Series:
    """The values a banding is cut over: a column, or an expression's result (`RL-1615`)."""
    if over.column is not None:
        if over.column not in frame.columns:
            raise FactorResolutionError(
                f"cannot band {over.column!r}: this dataset version does not have it (FR-87)."
            )
        refuse_boolean_source(frame[over.column], reader="a banding", column=over.column)
        return frame[over.column]
    try:
        return frame.with_columns(
            compile_expression(
                str(over.source_expression),
                profile=GrammarProfile.FACTOR,
                symbols=frozenset(frame.columns),
            ).alias("_cut_over")
        )["_cut_over"]
    except (ExpressionError, SyntaxError) as exc:
        raise FactorResolutionError(
            f"the source_expression {over.source_expression!r} is refused: "
            f"{safe_error_text(exc)} (FR-95)."
        ) from exc
    except pl.exceptions.PolarsError as exc:
        raise FactorResolutionError(
            f"the source_expression {over.source_expression!r} cannot be evaluated over this "
            f"dataset version: {safe_error_text(exc)} (FR-95). The columns it reads have dtypes "
            "the formula does not accept."
        ) from exc


def propose_banding(
    frame: pl.DataFrame,
    proposal: BandingProposal,
    *,
    dataset_id: UUID,
    slug: str,
) -> Banding:
    """Propose boundaries for `proposal.column` by its method (FR-98).

    `dataset_id` and `slug` are passed in rather than read from the proposal: a `Banding`
    is an artifact with an identity, and identity is the platform's to allocate.
    `02` §5.2's two-argument signature is unimplementable for the same reason `fit_glm`'s
    was — it needs facts that live in a database, which ADR-703 keeps out of this package.

    The result is a complete, **editable** `Banding`. Nothing is persisted; FR-98 is
    explicit that the final boundaries are whatever the actuary accepted.
    """
    if proposal.method is BandingMethod.MANUAL:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            "a `manual` banding has nothing to propose — its boundaries are the actuary's "
            "judgement, and inventing some to be edited would put the platform's name on "
            "them. Persist the boundaries directly instead.",
        )
    column = _subject(proposal)
    raw = _cut_values(frame, proposal).cast(pl.Float64)
    n_null = raw.null_count()
    n_nan = int(raw.is_nan().sum())
    n_infinite = int(raw.is_infinite().sum())
    # Only finite values can be a boundary or a range: an infinite value (`1 / x` where x is
    # 0) would put `inf` into the cut points, and the Banding's own validator would refuse
    # the result far from its cause. Dropped to null *in place*, so the values stay aligned
    # with the exposure and claim columns.
    values = raw.to_frame("v").select(
        pl.when(pl.col("v").is_finite()).then(pl.col("v")).otherwise(None).alias("v")
    )["v"]
    if values.null_count() == values.len():
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"{column!r} has no finite numeric values in this dataset version, so there "
            f"is no range to cut ({n_null} null, {n_nan} NaN, {n_infinite} infinite of "
            f"{raw.len()} rows). A NaN is a computed non-number (`0 / 0`, say), not a "
            "missing value; check the expression or the column.",
        )

    exposure = (
        frame[proposal.exposure_column].cast(pl.Float64)
        if proposal.exposure_column in frame.columns
        else None
    )
    claims = (
        frame[proposal.claim_count_column].cast(pl.Float64)
        if proposal.claim_count_column in frame.columns
        else None
    )

    boundaries = _boundaries(
        values, exposure=exposure, claims=claims, proposal=proposal
    )
    banding = Banding(
        id=new_uuid7(),
        slug=slug,
        dataset_id=dataset_id,
        version=1,
        column=proposal.column,
        source_expression=proposal.source_expression,
        method=proposal.method,
        method_params=_method_params(proposal, boundaries),
        derived_on_dataset_version_id=proposal.dataset_version_id,
        boundaries=tuple(boundaries),
        closed=proposal.closed,
        labels=_labels(boundaries, closed=proposal.closed),
        null_level=proposal.null_level,
        below_range=proposal.below_range,
        above_range=proposal.above_range,
    )
    return banding.model_copy(
        update={
            "band_stats": band_statistics(
                frame,
                banding,
                exposure_column=proposal.exposure_column,
                claim_count_column=proposal.claim_count_column,
                claim_amount_column=proposal.claim_amount_column,
            )
        }
    )


def _method_params(proposal: BandingProposal, boundaries: list[float]) -> dict[str, float]:
    """What the Banding records about how it was derived.

    The **effective** values, not only the ones the caller named: a `tree` banding that
    records `n_bands` and not `random_state` cannot be reproduced from its own artifact,
    and reproducing a stored artifact is the point of storing how it was made.
    """
    params = {"n_bands": float(len(boundaries) - 1)}
    if proposal.method is BandingMethod.TREE:
        params["min_samples_leaf"] = float(proposal.method_params.get("min_samples_leaf", 1))
        params["random_state"] = float(proposal.method_params.get("random_state", 0))
    params.update({k: float(v) for k, v in proposal.method_params.items()})
    return params


def _boundaries(
    values: pl.Series,
    *,
    exposure: pl.Series | None,
    claims: pl.Series | None,
    proposal: BandingProposal,
) -> list[float]:
    """Cut points for the requested method, strictly increasing and covering the range."""
    method = proposal.method
    n = proposal.n_bands

    if method is BandingMethod.EQUAL_WIDTH:
        cuts = _equal_width(values, n)
    elif method is BandingMethod.QUANTILE:
        cuts = _weighted_quantiles(values, weights=None, n=n)
    elif method is BandingMethod.EXPOSURE_QUANTILE:
        if exposure is None:
            raise BandingError(
                "FACTOR_RESOLUTION_FAILED",
                f"`exposure_quantile` needs {proposal.exposure_column!r}, which this "
                "dataset version does not have. Row-count quantiles are a different "
                "method and would be recorded under the wrong name.",
            )
        cuts = _weighted_quantiles(values, weights=exposure, n=n)
    elif method is BandingMethod.CREDIBILITY:
        cuts = _credibility(values, exposure=exposure, claims=claims, proposal=proposal)
    elif method is BandingMethod.TREE:
        cuts = _tree(values, exposure=exposure, claims=claims, proposal=proposal)
    else:  # pragma: no cover — MANUAL is refused above
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED", f"unhandled banding method {method.value!r}"
        )

    cuts = _deduplicate(cuts)
    if len(cuts) < 2:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"{_subject(proposal)!r} takes too few distinct values to cut into bands: every "
            "proposed boundary collapsed onto the same point. Treat it as a categorical "
            "factor, or band it manually.",
        )
    return cuts


def _equal_width(values: pl.Series, n: int) -> list[float]:
    low, high = float(values.min()), float(values.max())  # type: ignore[arg-type]
    if not math.isfinite(low) or not math.isfinite(high) or high <= low:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"the column spans [{low}, {high}], which is not a range that can be cut into "
            "bands of equal width.",
        )
    return [float(x) for x in np.linspace(low, high, n + 1)]


def _weighted_quantiles(
    values: pl.Series, *, weights: pl.Series | None, n: int
) -> list[float]:
    """Cut points at equal shares of weight — of rows, or of exposure.

    Exposure-weighted quantiles are the actuarial default and are **not** row quantiles: a
    book whose young drivers hold a third of the policies and a tenth of the exposure gets
    materially different cut points, and it is the exposure share that decides how much a
    band's estimate can be trusted.
    """
    frame = pl.DataFrame({"v": values})
    if weights is not None:
        frame = frame.with_columns(w=weights)
    else:
        frame = frame.with_columns(w=pl.lit(1.0))
    frame = frame.drop_nulls().filter(pl.col("v").is_not_nan() & (pl.col("w") > 0)).sort("v")
    if frame.height == 0:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            "no row carries both a value and a positive weight, so there is no "
            "distribution to take quantiles of.",
        )

    v = frame["v"].to_numpy()
    cumulative = np.cumsum(frame["w"].to_numpy())
    total = float(cumulative[-1])
    targets = [total * k / n for k in range(1, n)]
    interior = [float(v[int(np.searchsorted(cumulative, t, side="left"))]) for t in targets]
    return [float(v[0]), *interior, float(v[-1])]


def _credibility(
    values: pl.Series,
    *,
    exposure: pl.Series | None,
    claims: pl.Series | None,
    proposal: BandingProposal,
) -> list[float]:
    """Merge adjacent bands until each meets a minimum claim count (FR-98).

    Starts from a fine cut — exposure quantiles where exposure exists, row quantiles
    otherwise — and repeatedly dissolves the thinnest band into the *smaller* of its
    neighbours, which is what keeps the merge from sweeping the whole tail into one band.
    """
    if claims is None:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"`credibility` banding needs {proposal.claim_count_column!r} to count claims "
            "per band, and this dataset version does not have it.",
        )
    minimum = float(proposal.method_params.get("min_claims_per_band", 200.0))
    cuts = _deduplicate(_weighted_quantiles(values, weights=exposure, n=proposal.n_bands))

    frame = (
        pl.DataFrame({"v": values, "c": claims})
        .drop_nulls()
        .filter(pl.col("v").is_not_nan())
    )
    v = frame["v"].to_numpy()
    c = frame["c"].to_numpy()

    while len(cuts) - 1 > _MIN_BANDS:
        counts = _claims_per_band(v, c, cuts)
        thinnest = int(np.argmin(counts))
        if counts[thinnest] >= minimum:
            break
        # Dissolve the thinnest band by removing the boundary it shares with its smaller
        # neighbour. At either end there is only one boundary that can go.
        if thinnest == 0:
            cuts.pop(1)
        elif thinnest == len(counts) - 1:
            cuts.pop(len(cuts) - 2)
        else:
            left, right = counts[thinnest - 1], counts[thinnest + 1]
            cuts.pop(thinnest if left <= right else thinnest + 1)
    return cuts


def _tree(
    values: pl.Series,
    *,
    exposure: pl.Series | None,
    claims: pl.Series | None,
    proposal: BandingProposal,
) -> list[float]:
    """Cut points from a single depth-limited regression tree on the response.

    FR-103 (OQ-583, decided 2026-08-17). The response is **claim frequency**,
    exposure-weighted — the tree minimises weighted squared error, so a band's estimate is
    trusted in proportion to the exposure behind it, which is the same weighting
    `exposure_quantile` and `hierarchical_clustering` already use.

    **Why scikit-learn rather than a one-tree booster.** `pricing-core` already depends on
    XGBoost and LightGBM, so `max_depth=k, n_estimators=1` would have cost no dependency
    at all. It was rejected because a booster selects splits under `lambda`,
    `min_child_weight` and `gamma`, so its cut points are not the CART cut points the
    method is named for. Recording them as `tree` is the mislabelling this method's
    quantile substitution was refused for, in a subtler form.

    **The boundaries are exact.** scikit-learn splits at the midpoint between two adjacent
    observed values, so no threshold coincides with a value in the data and `closed="left"`
    versus `closed="right"` moves no row between bands.
    """
    from sklearn.tree import DecisionTreeRegressor

    if claims is None:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"`tree` banding needs {proposal.claim_count_column!r} as the response to "
            "split on, and this dataset version does not have it. A tree fitted on the "
            "banded column alone would be splitting on nothing.",
        )
    if exposure is None:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"`tree` banding is exposure-weighted (FR-98) and needs "
            f"{proposal.exposure_column!r}, which this dataset version does not have. An "
            "unweighted tree is a different method and would be recorded as this one.",
        )

    frame = (
        pl.DataFrame({"v": values, "c": claims, "e": exposure})
        .drop_nulls()
        .filter(
            pl.col("v").is_not_nan() & pl.col("c").is_not_nan() & (pl.col("e") > 0)
        )
    )
    if frame.height == 0:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            "no row carries a value, a claim count and positive exposure together, so "
            "there is no response for a tree to split on.",
        )

    v = frame["v"].to_numpy()
    weight = frame["e"].to_numpy()
    response = frame["c"].to_numpy() / weight

    params = proposal.method_params
    tree = DecisionTreeRegressor(
        max_leaf_nodes=max(2, proposal.n_bands),
        min_samples_leaf=int(params.get("min_samples_leaf", 1)),
        # Reproducibility is the platform's first commitment: two runs over one dataset
        # version must return the same boundaries, and `random_state` is what settles
        # scikit-learn's tie-breaking when two splits score identically.
        random_state=int(params.get("random_state", 0)),
    )
    tree.fit(v.reshape(-1, 1), response, sample_weight=weight)

    # An internal node carries its split threshold; leaves are flagged with a negative
    # feature index. `tree_.threshold` holds one entry per node either way.
    internal = tree.tree_.feature >= 0
    thresholds = sorted(float(t) for t in tree.tree_.threshold[internal])
    if not thresholds:
        raise BandingError(
            "FACTOR_RESOLUTION_FAILED",
            f"a tree on {_subject(proposal)!r} found no split that reduces weighted error — "
            "the response does not vary with this column in this dataset version. "
            "Quantile boundaries would have returned something, which is why this refuses "
            "instead.",
        )
    return [float(v.min()), *thresholds, float(v.max())]


def _claims_per_band(v: np.ndarray, c: np.ndarray, cuts: list[float]) -> np.ndarray:
    """Claim count per band, with the last band closed on both ends."""
    index = np.searchsorted(np.asarray(cuts[1:-1], dtype=np.float64), v, side="right")
    return np.asarray(
        [float(c[index == band].sum()) for band in range(len(cuts) - 1)], dtype=np.float64
    )


def _deduplicate(cuts: list[float]) -> list[float]:
    """Drop repeated cut points, keeping order.

    A tied quantile is the norm on a column like `vehicle_age`, where a third of the book
    is at zero: two boundaries land on the same value and the band between them is empty.
    Dropping the duplicate is the honest outcome — the proposal returns fewer bands than
    asked for, which `method_params.n_bands` records, rather than an empty one that
    FR-100 would fail anyway.
    """
    out: list[float] = []
    for cut in cuts:
        if not out or cut > out[-1]:
            out.append(float(cut))
    return out


def _labels(boundaries: list[float], *, closed: str) -> tuple[str, ...]:
    """Names a reader recognises, from the cut points.

    Whole-number boundaries on a left-closed banding get the actuarial form — `17-20`,
    `21-24`, `76+` — because that is how an age band is written and `02` §4.2's own example
    writes it that way. Anything else gets `lo-hi` with the boundary values as they are,
    where the upper end is exclusive.
    """
    integral = closed == "left" and all(float(b).is_integer() for b in boundaries)
    labels: list[str] = []
    for i in range(len(boundaries) - 1):
        low, high = boundaries[i], boundaries[i + 1]
        last = i == len(boundaries) - 2
        if integral:
            labels.append(f"{int(low)}+" if last else f"{int(low)}-{int(high) - 1}")
        else:
            labels.append(f"{low:g}+" if last else f"{low:g}-{high:g}")
    return tuple(labels)


def apply_banding(series: pl.Series, banding: Banding) -> pl.Series:
    """Map a numeric column onto its band labels (FR-97).

    Every value gets a level or an error; nothing is dropped. Out-of-range values and nulls
    follow the policies the artifact declares, and where the policy is `error` the refusal
    names the offending values — the point of declaring the policy is that the silent case
    does not exist.
    """
    refuse_boolean_source(
        series,
        reader=f"banding {banding.slug!r}",
        column=str(banding.column or banding.source_expression or series.name),
    )
    values = series.cast(pl.Float64)
    interior = np.asarray(banding.boundaries[1:-1], dtype=np.float64)
    first, last = banding.boundaries[0], banding.boundaries[-1]
    raw = values.to_numpy()
    present = ~np.isnan(raw)

    # The outermost bands are closed at both ends (see the module docstring), so a value is
    # out of range only when it falls strictly outside the boundaries — under either
    # convention. Without that, a banding derived from the observed range would declare its
    # own maximum out of range.
    below = present & (raw < first)
    above = present & (raw > last)

    side: Literal["left", "right"] = "right" if banding.closed == "left" else "left"
    index = np.searchsorted(interior, raw, side=side)
    index = np.clip(index, 0, len(banding.labels) - 1)
    labels = np.asarray(banding.labels, dtype=object)[index]

    out = np.asarray(labels, dtype=object)
    out = _resolve_edge(
        out, below, banding.below_range, banding, series, first, edge="below"
    )
    out = _resolve_edge(
        out, above, banding.above_range, banding, series, last, edge="above"
    )

    missing = ~present
    if missing.any():
        if banding.null_level is None:
            raise FactorResolutionError(
                f"banding {banding.slug!r} met {int(missing.sum())} null value(s) in "
                f"{_subject(banding)!r} and declares no `null_level` (FR-97). A missing "
                "value is not a band; give the banding a null level or filter the rows."
            )
        out[missing] = banding.null_level

    return pl.Series(name=series.name, values=out.tolist(), dtype=pl.String)


def _resolve_edge(
    out: np.ndarray,
    mask: np.ndarray,
    policy: BelowRangePolicy | AboveRangePolicy,
    banding: Banding,
    series: pl.Series,
    boundary: float,
    *,
    edge: str,
) -> np.ndarray:
    if not mask.any():
        return out
    if policy in (BelowRangePolicy.ERROR, AboveRangePolicy.ERROR):
        offending = series.cast(pl.Float64).to_numpy()[mask]
        raise FactorResolutionError(
            f"banding {banding.slug!r}: {int(mask.sum())} value(s) of "
            f"{_subject(banding)!r} fall {edge} the banded range (boundary {boundary:g}, "
            f"e.g. {float(offending[0]):g}), and `{edge}_range` is `error` "
            "(FR-97). The policy exists so this cannot pass silently."
        )
    if policy in (BelowRangePolicy.NULL_LEVEL, AboveRangePolicy.NULL_LEVEL):
        if banding.null_level is None:
            raise FactorResolutionError(
                f"banding {banding.slug!r} sends {edge}-range values to its null level and "
                "declares none. A policy pointing at a level that does not exist is not a "
                "policy."
            )
        out[mask] = banding.null_level
        return out
    out[mask] = banding.labels[0] if edge == "below" else banding.labels[-1]
    return out


def band_statistics(
    frame: pl.DataFrame,
    banding: Banding,
    *,
    exposure_column: str = "exposure_years",
    claim_count_column: str = "claim_count",
    claim_amount_column: str = "claim_amount_minor",
) -> tuple[OneWayRow, ...]:
    """Per-band exposure, claims, frequency, severity and burning cost (FR-99).

    In **band order**, not the alphabetical order a group-by returns: `10-14` sorts before
    `5-9` as text, and a relativity chart with its bands shuffled is read as noise.
    """
    cut = _cut_values(frame, banding)
    if cut.dtype.is_float():
        # An infinite or NaN result (`1 / x` where x is 0) is dropped when the cut points are
        # proposed (FR-98), so the statistics leave its rows out too: it is no band's value,
        # and `above_range: error` would otherwise refuse the proposal it came from.
        keep = cut.is_null() | cut.is_finite()
        frame, cut = frame.filter(keep), cut.filter(keep)
    banded = frame.with_columns(apply_banding(cut, banding).alias("_band"))
    summary = one_way(
        banded,
        column="_band",
        exposure_column=exposure_column,
        claim_count_column=claim_count_column,
        claim_amount_column=claim_amount_column,
    )
    by_level = {row.level: row for row in summary.rows}
    return tuple(by_level[level] for level in banding.levels if level in by_level)


def check_banding(
    frame: pl.DataFrame,
    banding: Banding,
    *,
    min_exposure: Decimal | None = None,
    min_claims: int | None = None,
    exposure_column: str = "exposure_years",
    claim_count_column: str = "claim_count",
    fail_on_thin: bool | None = None,
) -> tuple[BandingWarning, ...]:
    """FR-100, against a specific Dataset Version.

    **An empty band always raises**, whatever the configuration says: a level no row reaches
    contributes no information and gets a coefficient anyway, estimated from nothing. Thin
    bands warn by default and fail when configured, which is the requirement's own wording.

    The thresholds default to the **banding's own** `minimums` (`banding.schema.json`), so
    the configured floor is a property of the artifact a reviewer can read rather than an
    argument at one call site. The keyword arguments override it, which is what a
    what-if evaluation needs.

    The warnings are typed records, one per breached floor per band (`BandingWarning`):
    exposure compared and reported as an exact `Decimal`, a claim count as an `int`. A
    non-zero floor whose column the frame lacks is refused by name, because `one_way` would
    read the absent column as 0 and report every band thin (or none, for a floor of 0).
    """
    minimums = banding.minimums
    min_exposure = minimums.min_exposure_per_band if min_exposure is None else min_exposure
    min_claims = minimums.min_claims_per_band if min_claims is None else min_claims
    fail_on_thin = (minimums.on_violation == "fail") if fail_on_thin is None else fail_on_thin
    floors = ((min_exposure, exposure_column), (min_claims, claim_count_column))
    for floor_value, column in floors:
        if floor_value > 0 and column not in frame.columns:
            raise BandingError(
                "FACTOR_RESOLUTION_FAILED",
                f"banding {banding.slug!r} sets a minimum of {floor_value} on {column!r}, "
                "which this dataset version does not have (FR-100). An absent column would be "
                "read as 0 and every band reported thin; the check is refused rather than "
                "guessed.",
            )
    stats = band_statistics(
        frame,
        banding,
        exposure_column=exposure_column,
        claim_count_column=claim_count_column,
    )
    reached = {row.level for row in stats}
    # The empty-band refusal covers the DECLARED bands only: `null_level` is not a band, and a fit
    # whose rows never reach it is fine (a null or out-of-range quote is then an unseen level).
    empty = [level for level in banding.labels if level not in reached]
    if empty:
        raise BandingError(
            "BAND_EMPTY",
            f"banding {banding.slug!r} has band(s) {empty} that no row of this dataset "
            "version reaches (FR-100). An empty band is still a level in the design "
            "matrix, and a coefficient estimated from no data is not an estimate.",
        )

    reference = ArtifactRef(type="banding", slug=banding.slug, version=banding.version)
    warnings: list[BandingWarning] = []
    for row in stats:
        # A row on the null level (a missing value, or an out-of-range one mapped to it) is a level
        # of the design outside `labels`: the thin-band floors apply to it too, and its warning
        # carries no position (`band_index` is `None`).
        index = banding.labels.index(row.level) if row.level in banding.labels else None
        if min_exposure > 0 and row.exposure_years < min_exposure:
            warnings.append(ExposureBandingWarning(
                banding=reference, band_label=row.level, band_index=index,
                observed=row.exposure_years, minimum=min_exposure,
            ))
        if min_claims > 0 and row.claim_count < min_claims:
            warnings.append(ClaimCountBandingWarning(
                banding=reference, band_label=row.level, band_index=index,
                observed=row.claim_count, minimum=min_claims,
            ))
    if warnings and fail_on_thin:
        raise BandingError(
            "BAND_BELOW_MIN_EXPOSURE",
            f"banding {banding.slug!r} has bands below the configured minimums and this "
            f"workspace fails rather than warns (FR-100): "
            f"{'; '.join(_describe(warning) for warning in warnings)}",
        )
    return tuple(warnings)


def _describe(warning: BandingWarning) -> str:
    """One readable line for a warning, for the refusal text only; the record is the data."""
    unit = "exposure years" if warning.measure is BandingMeasure.EXPOSURE else "claim(s)"
    return (
        f"band {warning.band_label!r} holds {warning.observed} {unit}, "
        f"below the minimum of {warning.minimum}."
    )


def check_fit_bandings(
    data: pl.DataFrame,
    factors: Sequence[Factor],
    bandings: Mapping[UUID, Banding] | None,
) -> tuple[BandingWarning, ...]:
    """FR-100 at fit time: `check_banding` once per distinct Banding the fitted factors use.

    `data` is the rows the arm fits, after FR-111's weight-0 exclusion, so a band reached
    only by weight-0 rows is empty (the coefficient would be estimated from no data). A
    banding an operand of an interaction uses is reached through `factors` like any other.
    A banding the mapping lacks, or whose column the frame lacks, is left to
    `resolve_factors`, which refuses both by name right after this call.
    """
    mapping = bandings or {}
    warnings: list[BandingWarning] = []
    seen: set[UUID] = set()
    for factor in factors:
        if factor.type is not FactorType.BANDING or factor.banding_id in seen:
            continue
        banding = mapping.get(factor.banding_id) if factor.banding_id else None
        if banding is None or banding.column not in data.columns:
            continue
        seen.add(banding.id)
        warnings.extend(check_banding(data, banding))
    return tuple(warnings)
