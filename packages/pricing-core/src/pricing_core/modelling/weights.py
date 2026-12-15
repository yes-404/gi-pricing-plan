"""FR-111's weight rule, in one place (SL-1675, 2026-10-12).

A row whose declared weight is exactly 0 carries no information — a non-claimant under
severity's `weight = claim_count`, a zero-exposure row under burning cost's
`weight = exposure` — so it is absent from the fit and from every diagnostic. A negative, null
or non-finite weight is not 0 and is refused, loudly, before any backend sees it: LightGBM
fitted on one silently, XGBoost raised a library error with no platform code and the EBM
named it with an unrelated one.

Every fit and every diagnostic entry point calls this **at its entry, before factor
resolution**, so an excluded row can influence nothing downstream: not the base level `_levels`
picks, the cross-validation folds, the Tweedie profile, the dispersion, GBM or EBM binning,
nor a partition's row count. That is also why the response of an excluded row is never read —
a non-claimant's 0 never reaches the Gamma family.

The rule reads `spec.weight` and nothing else. FR-111's frequency offset is not a weight.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt
import polars as pl

from model_schema import ModelSpecCommon, ResponseKind
from pricing_core.modelling.loss_treatment import recovered_amounts

#: The platform error code for a weight column that cannot be fitted on (`02` §5.1).
WEIGHT_INVALID_CODE = "DECLARED_WEIGHT_INVALID"


@dataclass(frozen=True)
class WeightExclusion:
    """`data` without its weight-0 rows, and what was removed.

    `keep` is the boolean row mask over the *original* frame, so a caller holding another
    per-row array aligned to it (FR-116's model offset) filters it with `take`.
    """

    data: pl.DataFrame
    keep: npt.NDArray[np.bool_]
    #: Rows removed for weight 0.
    excluded: int
    #: Rows removed because the response is unknown (FR-111, SL-1543): `None` when the spec
    #: is not a `claim_severity` fit, where the rule does not apply.
    excluded_unknown: int | None = None
    #: Rows removed because their average claim is at or below an `excess` attachment (FR-127
    #: item 3): `None` unless the spec is an `excess` severity fit.
    excluded_at_or_below_attachment: int | None = None
    #: Rows, of those kept, whose claim count exceeds 1 under an `excess` treatment: the layer
    #: of such a row is the layer of its average claim, an approximation an approver is told of
    #: (FR-127 item 4). `None` where the rule does not apply or its column is not in the frame.
    multi_claim_rows: int | None = None
    #: Rows, of those kept, whose burning-cost response times exposure is further than 1e-6 from an
    #: integer of minor units under an `excess` treatment: rounded and counted, never silently
    #: (FR-127 item 3). `None` where the rule does not apply.
    non_integer_amount_rows: int | None = None
    #: Rows, of those otherwise kept, whose average claim is above a `spliced` splice point: left
    #: out of the lower part's fit and counted (FR-127 item 2). `None` unless the spec is a
    #: `spliced` severity fit.
    excluded_above_splice_point: int | None = None

    def take(self, array: np.ndarray | None) -> np.ndarray | None:
        """`array` restricted to the kept rows; `None` stays `None`.

        An array that is not aligned to the original frame is returned as it came, so the
        caller's own length check still refuses it by name (`_model_offset`, FR-116) rather
        than numpy raising an index error from here.
        """
        if array is None or array.shape != self.keep.shape:
            return array
        return array[self.keep]


def _weights(data: pl.DataFrame, spec: ModelSpecCommon) -> npt.NDArray[np.float64] | None:
    """The declared weight as floats (a null becomes NaN), or `None` when none is declared.

    A declared column the frame lacks raises Polars' own `ColumnNotFoundError`, exactly as
    each fit's own read of it always did.
    """
    if spec.weight.kind != "column":
        return None
    return data[str(spec.weight.column)].cast(pl.Float64).to_numpy()


def _exclude(
    data: pl.DataFrame, keep: npt.NDArray[np.bool_], spec: ModelSpecCommon
) -> WeightExclusion:
    """`keep` is the weight mask; a `claim_severity` fit also drops its unknown-amount rows.

    FR-111's severity population is `claim_count > 0` and a known amount. A weight-0 row is
    counted as weight-0 and its response is never read; of the rest, a null response is
    unknown and excluded. A known amount that is not positive is left in, for the family's
    response-domain check to refuse — it is not unknown, and is never dropped here.
    """
    zero_weight = int(keep.size - np.count_nonzero(keep))
    unknown: int | None = None
    if spec.response is ResponseKind.CLAIM_SEVERITY and spec.response_column in data.columns:
        null = data[spec.response_column].is_null().to_numpy()
        unknown_rows = keep & null
        unknown = int(np.count_nonzero(unknown_rows))
        keep = keep & ~null
    below: int | None = None
    above: int | None = None
    treatment = spec.loss_treatment
    if (
        treatment.kind == "spliced"
        and spec.response is ResponseKind.CLAIM_SEVERITY
        and spec.response_column in data.columns
    ):
        # FR-127 item 2: the lower part of a splice is fitted on the rows whose average claim is at
        # or below the splice point; the rows above it are the other two parts' (the probability
        # model's observations, the upper model's population).
        average_claim = data[spec.response_column].cast(pl.Float64).to_numpy()
        with np.errstate(invalid="ignore"):
            over = keep & (average_claim > float(treatment.attachment_minor or 0))
        above = int(np.count_nonzero(over))
        keep = keep & ~over
    if (
        treatment.kind == "excess"
        and spec.response is ResponseKind.CLAIM_SEVERITY
        and spec.response_column in data.columns
    ):
        # FR-127 item 3: the rows whose average claim (a severity row's response) is at or below
        # the attachment carry no excess. Only a known amount that is positive is cut here; a
        # recorded zero or negative is FR-111's to refuse, never dropped by this rule.
        average_claim = data[spec.response_column].cast(pl.Float64).to_numpy()
        with np.errstate(invalid="ignore"):
            attachment = float(treatment.attachment_minor or 0)
            cut = keep & (average_claim > 0.0) & (average_claim <= attachment)
        below = int(np.count_nonzero(cut))
        keep = keep & ~cut
    return WeightExclusion(
        data=data.filter(pl.Series(keep)) if not keep.all() else data,
        keep=keep,
        excluded=zero_weight,
        excluded_unknown=unknown,
        excluded_at_or_below_attachment=below,
        multi_claim_rows=_multi_claim_rows(data, keep, spec),
        non_integer_amount_rows=_non_integer_amount_rows(data, keep, spec),
        excluded_above_splice_point=above,
    )


def _non_integer_amount_rows(
    data: pl.DataFrame, keep: npt.NDArray[np.bool_], spec: ModelSpecCommon
) -> int | None:
    """FR-127 item 3: kept rows whose amount is not an integer (`excess`, burning cost)."""
    if spec.loss_treatment.kind != "excess" or spec.response is not ResponseKind.BURNING_COST:
        return None
    if spec.response_column not in data.columns or spec.weight.kind != "column":
        # No declared weight: the spec's validator and the fit refuse it (`weight`), never read 1.
        return None
    exposure = _weights(data, spec)
    assert exposure is not None
    response = data[spec.response_column].cast(pl.Float64).to_numpy()
    _, off = recovered_amounts(response, exposure)
    return int(np.count_nonzero(keep & off))


def _multi_claim_rows(
    data: pl.DataFrame, keep: npt.NDArray[np.bool_], spec: ModelSpecCommon
) -> int | None:
    """FR-127 item 4's count: kept rows with a claim count above 1, under `excess` or `spliced`.

    A severity row's claim count is its declared weight; a burning-cost row's is the
    `claim_count_column`. `None` where the treatment is neither `excess` nor `spliced`, where a
    severity spec declares no weight, or where a burning-cost row's `claim_count_column` is absent
    from the frame.
    """
    treatment = spec.loss_treatment
    if treatment.kind not in {"excess", "spliced"}:
        return None
    if spec.response is ResponseKind.CLAIM_SEVERITY:
        counts = _weights(data, spec)
    elif treatment.claim_count_column in data.columns:
        counts = data[str(treatment.claim_count_column)].cast(pl.Float64).to_numpy()
    else:
        return None
    if counts is None:
        return None
    with np.errstate(invalid="ignore"):
        return int(np.count_nonzero(keep & (counts > 1.0)))


def refuse_a_boolean_weight(
    data: pl.DataFrame,
    spec: ModelSpecCommon,
    error: Callable[[str, str], Exception],
    *,
    what: str,
) -> None:
    """Refuse a declared weight column that is Boolean (FR-111): a cast would read True as
    weight 1 and False as weight 0, so the False rows would be dropped as weight-0 rows.

    `error` is the caller's own coded class, so each entry point keeps its handler's mapping. The
    message names the column, never a value (NFR-499).
    """
    if spec.weight.kind == "column" and data.schema.get(str(spec.weight.column)) == pl.Boolean:
        raise error(
            WEIGHT_INVALID_CODE,
            f"the declared weight column {str(spec.weight.column)!r} is a Boolean column in "
            f"{what}, and a model with a weight column requires it as a number.",
        )


def drop_zero_weight_rows(data: pl.DataFrame, spec: ModelSpecCommon) -> WeightExclusion:
    """Remove the rows whose declared weight is exactly 0.0, after refusing a Boolean weight
    column; refuse nothing else.

    For the diagnostic entry points (a backtest and each arm's diagnostics), which describe a fit
    that has already been accepted. A frame without the weight column is passed through, as
    `diagnostics._weights` always treated one. The mask is `== 0.0` — never `<= 0`, never a
    tolerance, never a null test. A Boolean column is a `PredictionError`, the class each of
    their callers maps by code.
    """
    from pricing_core.modelling.predict import PredictionError

    refuse_a_boolean_weight(data, spec, PredictionError, what="this data")
    if spec.weight.kind == "column" and str(spec.weight.column) in data.columns:
        weights = _weights(data, spec)
        assert weights is not None
        return _exclude(data, weights != 0.0, spec)
    return _exclude(data, np.ones(data.height, dtype=np.bool_), spec)


def require_usable_weights(
    data: pl.DataFrame,
    spec: ModelSpecCommon,
    error: Callable[[str, str], Exception],
    *,
    what: str = "this fit",
) -> WeightExclusion:
    """Refuse an unusable weight column, then remove the weight-0 rows (FR-111).

    `error` is the calling arm's own fit-error class (`GlmFitError`, `GbmFitError`,
    `EbmFitError`), so the platform's handler maps the one code whichever arm raised it.
    """
    refuse_a_boolean_weight(
        data, spec, lambda code, message: error(code, f"{message} Nothing was estimated."),
        what=what,
    )
    weights = _weights(data, spec)
    if weights is None:
        return _exclude(data, np.ones(data.height, dtype=np.bool_), spec)
    column = str(spec.weight.column)

    unusable = ~np.isfinite(weights) | (weights < 0.0)
    if unusable.any():
        first = int(np.argmax(unusable))
        raise error(
            WEIGHT_INVALID_CODE,
            f"the declared weight column {column!r} holds {int(unusable.sum())} negative, "
            f"null or non-finite value(s) in {what} (first at row {first}). Only a weight of "
            "exactly 0 is excluded (FR-111); anything else cannot be fitted on and is not "
            "guessed at. Nothing was estimated.",
        )

    kept = _exclude(data, weights != 0.0, spec)
    # Known limit: when every row is above a `spliced` fit's splice point (or at or below an
    # `excess` attachment) nothing is left, and the refusal below is this code. Its text names
    # weight 0, an unknown severity amount and an `excess` attachment together, so for a spliced
    # fit it names none of the exclusions that emptied the frame.
    if kept.data.height == 0:
        raise error(
            WEIGHT_INVALID_CODE,
            f"every row of {what} was excluded (FR-111, FR-127): for weight 0, for an unknown "
            f"severity amount, or for an average claim at or below an `excess` attachment. "
            f"The declared weight column {column!r} leaves nothing else to fit. "
            "Nothing was estimated.",
        )
    return kept
