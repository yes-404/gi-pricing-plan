"""Composing per-peril models into a risk premium, and reconciling it (`02` §3.9, §5.2).

`WF-698` E4 and E5. FR-188's sum of `frequency x severity` (or burning cost) over
perils, FR-189's large-loss restoration, FR-190's coherence check against the
observed data, and FR-128's requirement that the two be compared *on the same basis*.

**The declared signatures could not be written.** `02` §5.2 said:

    def assemble_risk_premium(structure: PerilStructure, data: pl.DataFrame) -> pl.DataFrame
    def reconcile(structure: PerilStructure, data: pl.DataFrame) -> Reconciliation

A `PerilStructure` carries model *references* — `model:motor-ad-frequency@7` — and turning
one into predictions needs the database ADR-703 forbids this package. That is the fifth
instance of one defect: `fit_glm`, `predict_glm`, `compute_diagnostics` and `compare_models`
were each corrected the same way. The caller resolves; this module computes. `02` §5.2 is
amended with the same date.

`reconcile` returns a `ReconciliationResult` rather than the persisted `Reconciliation`,
which carries a `dataset_version_id`, a `part` and a `computed_at` only the platform can
supply — `compute_diagnostics`/`DiagnosticsResult` set that precedent.

**All four of FR-189's treatments are computed here.** `separate_model` (Work #1507 slice 5)
takes the excess model's own predictions as `PerilPrediction.excess_burning_cost`; the peril's
figure is the base part plus the excess part, and a peril without them is refused by name,
because treating it as `none` would under-state the premium by exactly the excess layer, in
silence. `flat_loading` and `capped` are both a multiplication — different provenance, same
arithmetic — so refusing one and computing the other would be an arbitrary line.

**Burning cost is an exposure-weighted mean, not a portfolio total.** The reconciliation
compares like with like, so the choice only has to be consistent; it is stated because
"total modelled burning cost" in FR-190 could be read either way, and a per-policy mean
is what the term means and what §4.10's example shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal

import numpy as np
import numpy.typing as npt
import polars as pl

from model_schema import LargeLossKind, LargeLossTreatment, PerilMethod
from pricing_core.modelling.errors import ModellingError
from pricing_core.modelling.loss_treatment import average_claim_cut

__all__ = [
    "PerilPrediction",
    "ReconciledPerilResult",
    "ReconciliationResult",
    "assemble_risk_premium",
    "reconcile",
]

#: The column holding the summed premium. Named once, because the platform reads it back.
RISK_PREMIUM_COLUMN = "risk_premium"
#: Column prefixes of the assembled frame. A peril's cost is `peril_<code>`; a `separate_model`
#: peril also carries its two parts as `base_<code>` and `excess_<code>`, which are not summed
#: into the risk premium a second time (FR-188: the peril column already holds their sum).
PERIL_PREFIX = "peril_"
BASE_PREFIX = "base_"
EXCESS_PREFIX = "excess_"

_NO_TREATMENT = LargeLossTreatment(kind=LargeLossKind.NONE)


@dataclass(frozen=True)
class PerilPrediction:
    """One peril, resolved to the arrays that price it (ADR-703).

    `peril` labels the output column and is never resolved to anything. The arrays are
    per-row expectations for that row's own exposure — a frequency model fitted with a
    log-exposure offset already returns an expected *count*, not a rate, so multiplying by
    severity gives that row's expected cost and no exposure term appears here.
    """

    peril: str
    method: PerilMethod
    frequency: npt.NDArray[np.float64] | None = None
    severity: npt.NDArray[np.float64] | None = None
    burning_cost: npt.NDArray[np.float64] | None = None
    large_loss: LargeLossTreatment = field(default=_NO_TREATMENT)
    #: `separate_model` only: the excess model's own expected cost of the layer for each row's
    #: exposure, added to the base part (FR-189, D10). The base part is `frequency * severity`
    #: or `burning_cost`, fitted on a response stopped at the attachment. It is a row's cost,
    #: not a rate: the excess model predicts per unit of exposure (FR-127 item 3), so a caller
    #: holding its prediction multiplies it by each row's exposure first (FR-189 (3)).
    excess_burning_cost: npt.NDArray[np.float64] | None = None


@dataclass(frozen=True)
class ReconciledPerilResult:
    """One peril's contribution, with the treatment that produced it (FR-128)."""

    peril: str
    large_loss_kind: LargeLossKind
    modelled_burning_cost: int
    #: `separate_model` only (FR-128, D8 (a)): the two parts, each rounded from its own
    #: unrounded mean, with the layer they were cut at. The observed figures are the holdout's
    #: cut at the same layer, by the average claim; absent where the observed column is not
    #: this peril's alone (a structure of more than one peril).
    base_modelled_burning_cost: int | None = None
    excess_modelled_burning_cost: int | None = None
    attachment_minor: int | None = None
    limit_minor: int | None = None
    observed_below_attachment: int | None = None
    observed_above_attachment: int | None = None


@dataclass(frozen=True)
class ReconciliationResult:
    """FR-190's numbers. The platform stamps identity onto these and persists them."""

    perils: tuple[ReconciledPerilResult, ...]
    observed_burning_cost: int
    modelled_burning_cost: int
    tolerance: Decimal
    ratio: Decimal
    #: FR-190's imputation, counted: rows whose observed amount was unknown and was imputed,
    #: and the share of the (imputed) observed loss they carry. `0` and `0` when none.
    imputed_rows: int = 0
    imputed_share: Decimal = Decimal(0)

    @property
    def status(self) -> str:
        """Derived here as it is derived on the artifact, from the same two numbers."""
        return "pass" if abs(self.ratio - 1) <= self.tolerance else "fail"


def assemble_risk_premium(
    predictions: Sequence[PerilPrediction],
) -> pl.DataFrame:
    """FR-188 — per-peril cost and the summed risk premium, one row per risk.

    Large-loss restoration is applied **per peril, before the sum** (FR-189,
    FR-128). Restoring the total instead would apply one peril's loading to every
    peril, which is the arithmetic the per-peril declaration exists to avoid.
    """
    if not predictions:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "a structure with no perils assembles no risk premium (FR-188)",
        )

    seen = [p.peril for p in predictions]
    duplicates = sorted({p for p in seen if seen.count(p) > 1})
    if duplicates:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril(s) {duplicates} appear more than once; each peril has one route to "
            "its cost (FR-188)",
        )

    columns: dict[str, npt.NDArray[np.float64]] = {}
    parts: dict[str, npt.NDArray[np.float64]] = {}
    rows: int | None = None
    for prediction in predictions:
        cost = _restore(_cost(prediction), prediction)
        if prediction.large_loss.kind is LargeLossKind.SEPARATE_MODEL:
            excess = _excess(prediction, cost.size)
            parts[f"{BASE_PREFIX}{prediction.peril}"] = cost
            parts[f"{EXCESS_PREFIX}{prediction.peril}"] = excess
            cost = cost + excess
        if rows is None:
            rows = cost.size
        elif cost.size != rows:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {prediction.peril} predicts {cost.size} rows where an earlier "
                f"peril predicts {rows}. Perils are summed row by row, so a mismatch is "
                "a sum over two different books",
            )
        if np.any(cost < 0):
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {prediction.peril} predicts a negative cost. A negative expected "
                "cost is not a risk premium, and summed with positives it disappears",
            )
        columns[f"{PERIL_PREFIX}{prediction.peril}"] = cost

    total = np.sum(np.stack(list(columns.values())), axis=0)
    return pl.DataFrame({**columns, RISK_PREMIUM_COLUMN: total, **parts})


def reconcile(
    assembled: pl.DataFrame,
    *,
    observed: npt.NDArray[np.float64],
    exposure: npt.NDArray[np.float64],
    tolerance: Decimal,
    treatments: Mapping[str, LargeLossKind],
    claim_count: npt.NDArray[np.float64] | None = None,
    claim_count_column: str | None = None,
    layers: Mapping[str, LargeLossTreatment] | None = None,
) -> ReconciliationResult:
    """FR-190 — modelled against observed burning cost, within a declared tolerance.

    `assembled` comes from `assemble_risk_premium`, so its per-peril columns are **already
    restored** — which is FR-128: the comparison is between restored modelled cost and
    uncapped observed cost, and a capped model compared before restoration reads as a
    modelling error rather than an intended adjustment.

    `treatments` is required rather than derived from the frame because the frame carries
    numbers and not their provenance. A peril whose treatment nobody supplied would be
    recorded as `none`, and that is a claim about how the number was produced.

    **Unknown observed amounts (NaN) are imputed here, in reconciliation only, never in
    fitting** (FR-190, SL-1543 DP-3): an unknown-amount claimant's observed amount is its
    `claim_count` times the known-amount mean severity of this same population (known amounts
    over the claims that carry them). That is unbiased if amounts are missing at random.
    Dropping those rows instead would remove claimants from both sides and bias observed over
    predicted low. The imputed row count and the imputed share of observed loss are returned.
    Without `claim_count` an unknown amount is refused, not guessed.

    **A `separate_model` peril** (FR-189, D10) is its base part plus its excess model's own
    cost, and its breakdown states the two parts separately with the layer beside them (FR-128,
    D8 (a)). `layers` carries that peril's `LargeLossTreatment`, which states the layer; it is
    required for every such peril, since the attachment beside the figures is a claim about how
    they were produced. Each part is rounded from its own unrounded mean, as the peril figure is
    from its own; the parts are not forced to sum to the peril figure. The observed experience is
    cut at the same layer by the row's average claim (D8 (i)), by the one cut the fit uses
    (`average_claim_cut`, FR-127 item 4; decided on #1507, comment 7640540090): below is
    `count · min(s, a)`, above `count · min(max(s - a, 0), L)`, a row with no claim is in
    neither, and a claim count that is null, not finite, negative or fractional is refused with
    `LOSS_TREATMENT_CLAIM_COUNT_INVALID`, naming `claim_count_column`, which is required whenever
    `claim_count` is given. Every holdout row is read, a row with exposure 0 included: the
    observed total holds its amount, though the fit leaves such a row out (FR-111). It is computed
    only when the structure has this one peril: the observed column is the whole structure's, and
    on a book of several perils it is not this peril's experience.
    """
    if claim_count is not None and not claim_count_column:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "claim counts were given without the name of their column (`claim_count_column`): "
            "a claim-count refusal names the column, so the counts are not read without it "
            "(FR-127 item 4, FR-128)",
        )
    if tolerance <= 0:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "tolerance must be positive; a tolerance of zero passes only an exact match, "
            "which no fitted model produces (FR-190)",
        )

    exposure_total = float(np.sum(exposure))
    if exposure_total <= 0:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "total exposure is zero, so a burning cost has no denominator (FR-190)",
        )
    if observed.size != assembled.height or exposure.size != assembled.height:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"observed ({observed.size}) and exposure ({exposure.size}) must have one "
            f"entry per assembled row ({assembled.height})",
        )

    observed, imputed_rows, imputed_share = _impute_unknown_amounts(observed, claim_count)
    observed_minor = _to_minor(float(np.sum(observed)) / exposure_total)
    if observed_minor <= 0:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "observed burning cost is zero; a ratio needs a denominator, and a holdout "
            "with no observed cost reconciles nothing (FR-190)",
        )

    perils: list[ReconciledPerilResult] = []
    peril_columns = [c for c in assembled.columns if c.startswith(PERIL_PREFIX)]
    for column in peril_columns:
        peril = column.removeprefix(PERIL_PREFIX)
        if peril not in treatments:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"no large-loss treatment supplied for peril {peril}. FR-128 states "
                "the treatment beside the number; defaulting it to 'none' would be a "
                "claim about how the number was produced",
            )
        modelled = float(assembled[column].sum()) / exposure_total
        layer: dict[str, int | None] = {}
        if treatments[peril] is LargeLossKind.SEPARATE_MODEL:
            layer = _layer_breakdown(
                peril, assembled, exposure_total, (layers or {}).get(peril),
                observed=observed if len(peril_columns) == 1 else None,
                claim_count=claim_count,
                claim_count_column=claim_count_column,
            )
        perils.append(
            ReconciledPerilResult(
                peril=peril,
                large_loss_kind=treatments[peril],
                modelled_burning_cost=_to_minor(modelled),
                **layer,
            )
        )

    # The total is the **sum of the rounded parts**, never a separately rounded total.
    # Rounding three perils and their total independently disagrees by a penny about half
    # the time, and `Reconciliation`'s own invariant would then reject a correct result.
    modelled_minor = sum(p.modelled_burning_cost for p in perils)
    ratio = (Decimal(modelled_minor) / Decimal(observed_minor)).quantize(
        Decimal("0.000001")
    )
    return ReconciliationResult(
        perils=tuple(perils),
        observed_burning_cost=observed_minor,
        modelled_burning_cost=modelled_minor,
        tolerance=tolerance,
        ratio=ratio,
        imputed_rows=imputed_rows,
        imputed_share=imputed_share,
    )


# -- internals -----------------------------------------------------------------------------


def _impute_unknown_amounts(
    observed: npt.NDArray[np.float64], claim_count: npt.NDArray[np.float64] | None
) -> tuple[npt.NDArray[np.float64], int, Decimal]:
    """`observed` with each unknown (NaN) amount set to `claim_count` x the known mean severity.

    Returns the filled array, the number of rows imputed and their share of the filled total.
    """
    unknown = np.isnan(observed)
    if not unknown.any():
        return observed, 0, Decimal(0)
    if claim_count is None or claim_count.size != observed.size:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"{int(unknown.sum())} observed amount(s) are unknown and no claim counts were "
            "supplied to impute them from; an unknown amount is not guessed (FR-190)",
        )
    known_claims = float(np.sum(claim_count[~unknown]))
    if known_claims <= 0:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            "no known-amount claim in the reconciliation population, so there is no mean "
            "severity to impute an unknown amount from (FR-190)",
        )
    mean_severity = float(np.sum(observed[~unknown])) / known_claims
    filled = np.where(unknown, claim_count * mean_severity, observed)
    total = float(np.sum(filled))
    share = (
        Decimal(repr(float(np.sum(filled[unknown])) / total)).quantize(Decimal("0.000001"))
        if total > 0
        else Decimal(0)
    )
    return filled, int(unknown.sum()), share


def _cost(prediction: PerilPrediction) -> npt.NDArray[np.float64]:
    """The peril's expected cost before its large-loss treatment (FR-188)."""
    if prediction.method is PerilMethod.FREQUENCY_SEVERITY:
        if prediction.frequency is None:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {prediction.peril}: a frequency_severity peril needs frequency "
                "predictions (FR-188)",
            )
        if prediction.severity is None:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {prediction.peril}: a frequency_severity peril needs severity "
                "predictions. A frequency alone would sum into the premium as a cost "
                "three orders of magnitude too small (FR-188)",
            )
        if prediction.frequency.size != prediction.severity.size:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {prediction.peril}: frequency and severity predict different "
                "numbers of rows",
            )
        return np.asarray(prediction.frequency * prediction.severity, dtype=np.float64)

    if prediction.burning_cost is None:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {prediction.peril}: a burning_cost peril needs burning cost "
            "predictions (FR-188)",
        )
    return np.asarray(prediction.burning_cost, dtype=np.float64)


def _restore(
    cost: npt.NDArray[np.float64], prediction: PerilPrediction
) -> npt.NDArray[np.float64]:
    """FR-189's treatment, applied to one peril's cost."""
    treatment = prediction.large_loss
    match treatment.kind:
        case LargeLossKind.NONE:
            return cost
        case LargeLossKind.CAPPED:
            assert treatment.restoration_loading is not None  # contract invariant
            return cost * float(treatment.restoration_loading)
        case LargeLossKind.FLAT_LOADING:
            assert treatment.loading_factor is not None  # contract invariant
            return cost * float(treatment.loading_factor)
        case LargeLossKind.SEPARATE_MODEL:
            # The base part is fitted on a response stopped at the attachment and is not
            # restored: the excess model's own cost replaces the restoration (D10), and
            # `assemble_risk_premium` adds it.
            return cost


def _to_minor(amount: float) -> int:
    """Round an exposure-weighted mean to integer minor units, explicitly.

    `money.to_minor` refuses anything not already exact, which is right for a rated amount
    and wrong for a fitted mean — every one of these is inexact by construction. Banker's
    rounding, stated here rather than inherited from whatever `round()` does.
    """
    return int(Decimal(repr(amount)).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _excess(prediction: PerilPrediction, rows: int) -> npt.NDArray[np.float64]:
    """A `separate_model` peril's excess predictions, refused by name if absent or unusable."""
    if prediction.excess_burning_cost is None:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {prediction.peril}: a separate_model peril needs its excess model's "
            "predictions. Without them it would price at its base part alone and under-state "
            "the premium by the whole layer (FR-189)",
        )
    excess = np.asarray(prediction.excess_burning_cost, dtype=np.float64)
    if excess.size != rows:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {prediction.peril}: the excess model and the base part predict different "
            "numbers of rows",
        )
    if not np.all(np.isfinite(excess)):
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {prediction.peril}: the excess model predicts a value that is not finite, "
            "which is not a cost",
        )
    if np.any(excess < 0):
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {prediction.peril}: the excess model predicts a negative cost",
        )
    return excess


def _layer_breakdown(
    peril: str,
    assembled: pl.DataFrame,
    exposure_total: float,
    layer: LargeLossTreatment | None,
    *,
    observed: npt.NDArray[np.float64] | None,
    claim_count: npt.NDArray[np.float64] | None,
    claim_count_column: str | None,
) -> dict[str, int | None]:
    """FR-128's per-part statement of one `separate_model` peril (D8)."""
    if layer is None or layer.kind is not LargeLossKind.SEPARATE_MODEL:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {peril}: no separate_model layer supplied. FR-128 states the attachment "
            "and the limit beside the two parts; a figure without them is unsourced",
        )
    base_column, excess_column = f"{BASE_PREFIX}{peril}", f"{EXCESS_PREFIX}{peril}"
    if base_column not in assembled.columns or excess_column not in assembled.columns:
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {peril}: the assembled frame carries no base and excess parts",
        )
    assert layer.attachment_minor is not None  # contract invariant of the kind
    below: int | None = None
    above: int | None = None
    if observed is not None and claim_count is not None:
        below_rows, above_rows = average_claim_cut(
            observed, claim_count,
            attachment_minor=layer.attachment_minor,
            limit_minor=layer.limit_minor,
            read=np.ones(observed.size, dtype=np.bool_),
            column=claim_count_column,
            error=ModellingError,
        )
        below = _to_minor(float(np.sum(below_rows)) / exposure_total)
        above = _to_minor(float(np.sum(above_rows)) / exposure_total)
    return {
        "base_modelled_burning_cost": _to_minor(
            float(assembled[base_column].sum()) / exposure_total
        ),
        "excess_modelled_burning_cost": _to_minor(
            float(assembled[excess_column].sum()) / exposure_total
        ),
        "attachment_minor": layer.attachment_minor,
        "limit_minor": layer.limit_minor,
        "observed_below_attachment": below,
        "observed_above_attachment": above,
    }
