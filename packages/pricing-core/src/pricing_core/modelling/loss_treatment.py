"""FR-127's large-loss treatment, in one place (SL-1734, 2026-10-17).

It lived in `gbm.py` while only the boosters applied it. The GLM and EBM arms fit the
same declared `loss_treatment` and read it nowhere, so a capped spec fitted uncapped under
a recorded treatment (FD-1723). Every fit arm now applies this one function at its response
read, passing its own fit-error class as `weights.require_usable_weights` does.

`excess` (Work #1507, slice 3, 2026-12-04) adds a second step beside it: the severity
population, which is `weights.py`'s, and `treated_response`, which reads the columns the
`excess` response is a function of.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import polars as pl

from model_schema import LossTreatment, ModelSpecCommon, ResponseKind

__all__ = ["apply_loss_treatment", "recovered_amounts", "treated_response"]


def apply_loss_treatment(
    response: np.ndarray,
    treatment: LossTreatment,
    error: Callable[..., Exception],
    *,
    response_kind: ResponseKind | None = None,
    claim_count: np.ndarray | None = None,
    exposure: np.ndarray | None = None,
) -> np.ndarray:
    """FR-127: large-loss treatment is applied to the **response**, at fit time.

    Not to the dataset. `01` VR-ACT-10 flags large losses and never removes them, so one
    validated Dataset Version serves many capping assumptions without re-ingestion — which
    is only true while the assumption is applied here.

    `excess` (FR-127 items 3 and 4) cuts the row's **average claim** `s`, never the amount
    divided by exposure: on a severity response `s` is the response itself and the result is
    `min(max(s - a, 0), L)` (no `L` where none is declared); on a burning-cost response `s` is
    `response · exposure / claim_count` and the result is `claim_count · min(max(s - a, 0), L) /
    exposure`, a row with no claims giving 0 and no division by its count. `claim_count` and
    `exposure` are read only there. Money is integer minor units, so `a` and `L` are exact as
    floats (the contract bounds them at 2**53 - 1); the rows at or below `a` of a severity fit
    are left out of the population by `weights.py` before this is called.

    `spliced` (FR-127 item 2): the response is the lower part's, unchanged, on a severity
    response only; which rows it is fitted on is `weights.py`'s, and the upper model and the
    probability model are other models, not read here. `error` is the calling arm's own
    fit-error class
    (`GlmFitError`, `GbmFitError`, `EbmFitError`), taking `(code, message, terms=…)`, so the
    platform's handler maps the one code whichever arm raised it.
    """
    if treatment.kind == "none":
        return response
    if treatment.kind == "capped":
        capped = np.minimum(response, float(treatment.cap_minor or 0))
        return np.asarray(capped, dtype=np.float64)
    if treatment.kind == "excess":
        return _excess(response, treatment, error, response_kind, claim_count, exposure)
    if response_kind is not ResponseKind.CLAIM_SEVERITY:
        raise error(
            "LOSS_TREATMENT_RESPONSE_UNSUPPORTED",
            "a `spliced` loss treatment applies to a severity response only (FR-127 item 2); "
            "this spec's response is not one.",
            terms=["spliced"],
        )
    # `spliced`: the lower part is fitted on the response as recorded, over the rows at or below
    # the splice point, which `weights.py` selects before this is called.
    return response


def _layer(average_claim: np.ndarray, treatment: LossTreatment) -> np.ndarray:
    """`min(max(s - a, 0), L)` per row, the layer of the average claim."""
    layer = np.maximum(average_claim - float(treatment.attachment_minor or 0), 0.0)
    if treatment.limit_minor is not None:
        layer = np.minimum(layer, float(treatment.limit_minor))
    return np.asarray(layer, dtype=np.float64)


#: How far `response * exposure` may sit from an integer before the row is reported (FR-127 item 3).
NON_INTEGER_AMOUNT_TOLERANCE = 1e-6


def recovered_amounts(
    response: np.ndarray, exposure: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """A burning-cost row's amount in integer minor units, and which rows were not near one.

    The response is `amount / exposure` with the amount an integer, so `response * exposure`
    differs from it by float rounding only; it is rounded to the integer, never compared as it
    stands. A row further than `NON_INTEGER_AMOUNT_TOLERANCE` from an integer is rounded all
    the same and flagged in the second array, for the fit to report by count: that is not float
    error but a response that is not an integer amount over its exposure.
    """
    with np.errstate(invalid="ignore"):
        raw = response * exposure
        amount = np.rint(raw)
        off = np.abs(raw - amount) > NON_INTEGER_AMOUNT_TOLERANCE
    return np.asarray(amount, dtype=np.float64), np.asarray(off, dtype=np.bool_)


def _excess(
    response: np.ndarray,
    treatment: LossTreatment,
    error: Callable[..., Exception],
    response_kind: ResponseKind | None,
    claim_count: np.ndarray | None,
    exposure: np.ndarray | None,
) -> np.ndarray:
    if response_kind is ResponseKind.CLAIM_SEVERITY:
        return _layer(response, treatment)
    if response_kind is ResponseKind.BURNING_COST:
        if claim_count is None or exposure is None:
            raise error(
                "LOSS_TREATMENT_CLAIM_COUNT_MISSING",
                "an `excess` loss treatment on a burning-cost response needs its "
                "`claim_count_column` (FR-127 item 3): the average claim is the amount over "
                "the claim count, and neither can be read without it.",
                terms=["excess"],
            )
        # The amount is an integer of minor units (CLAUDE.md section 5), so it is recovered as one
        # before the layer is cut: `claim_count * min(max(s - a, 0), L)` with `s = amount /
        # claim_count` is `min(max(amount - claim_count * a, 0), claim_count * L)`, which never
        # divides before it compares and so never compares a float to the attachment (#1507, O11).
        has_claims = claim_count > 0
        safe_count = np.where(has_claims, claim_count, 1.0)
        amount, _ = recovered_amounts(response, exposure)
        layer = np.maximum(amount - safe_count * float(treatment.attachment_minor or 0), 0.0)
        if treatment.limit_minor is not None:
            layer = np.minimum(layer, safe_count * float(treatment.limit_minor))
        return np.asarray(np.where(has_claims, layer / exposure, 0.0), dtype=np.float64)
    raise error(
        "LOSS_TREATMENT_RESPONSE_UNSUPPORTED",
        "an `excess` loss treatment applies to a severity or a burning-cost response only "
        "(FR-127 item 3); this spec's response is neither.",
        terms=["excess"],
    )


def treated_response(
    data: pl.DataFrame, spec: ModelSpecCommon, error: Callable[..., Exception]
) -> np.ndarray:
    """The spec's response column as the fit reads it: through its `loss_treatment`.

    The one read every fit arm and the diagnostics share, so that what an `excess` fit
    estimated and what its diagnostics measure are one response. For `excess` it also reads
    the claim-count column (burning cost only) and the declared weight as the exposure, `1`
    where no weight is declared; a frame without its claim-count column is refused by name.
    """
    response = data[spec.response_column].cast(pl.Float64).to_numpy()
    treatment = spec.loss_treatment
    if treatment.kind in {"none", "capped"}:
        return apply_loss_treatment(response, treatment, error)
    if treatment.kind == "spliced":
        return apply_loss_treatment(response, treatment, error, response_kind=spec.response)
    count = None
    column = treatment.claim_count_column
    if column is not None:
        if column not in data.columns:
            raise error(
                "LOSS_TREATMENT_CLAIM_COUNT_MISSING",
                "the frame has no column for the declared `claim_count_column` of the "
                "`excess` loss treatment (FR-127 item 3).",
                terms=["excess"],
            )
        count = data[column].cast(pl.Float64).to_numpy()
    exposure = (
        data[str(spec.weight.column)].cast(pl.Float64).to_numpy()
        if spec.weight.kind == "column"
        else np.ones(data.height, dtype=np.float64)
    )
    return apply_loss_treatment(
        response, treatment, error,
        response_kind=spec.response, claim_count=count, exposure=exposure,
    )
