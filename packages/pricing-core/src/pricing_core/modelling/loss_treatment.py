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

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

import numpy as np
import polars as pl
from pydantic import ValidationError

from model_schema import LossTreatment, ModelSpecCommon, ResponseKind
from model_schema.perils import LargeLossKind, LargeLossTreatment, PerilMethod
from pricing_core.safe_error import CodedError, safe_error_detail

__all__ = [
    "ROUTE_CODES",
    "RouteModel",
    "apply_loss_treatment",
    "check_loss_treatment_route",
    "loss_treatment_of",
    "recovered_amounts",
    "refuse_severity_offset",
    "route_model_of",
    "treated_response",
]

#: The refusals of the route walkers: `check_loss_treatment_route`'s two and
#: `refuse_severity_offset`'s one (`02` FR-188, dated 2026-12-15, #2112). The stored-bundle sweep
#: lists a version by these codes (`scripts/sweep-stored-bundles.py`).
ROUTE_CODES = ("LOSS_TREATMENT_DIRECT_PIN", "LOSS_TREATMENT_MISMATCH", "SEVERITY_MODEL_OFFSET")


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


def average_claim_cut(
    amount: np.ndarray,
    claim_count: np.ndarray,
    *,
    attachment_minor: int,
    limit_minor: int | None,
    read: np.ndarray,
    column: str | None,
    error: Callable[..., Exception],
) -> tuple[np.ndarray, np.ndarray]:
    """FR-127 item 4: each row's amount cut at the attachment on its average claim.

    The one cut the fit of a burning-cost `excess` model and the reconciliation's observed split
    (FR-128) share, so a row falls on the same side in both. It returns, per row, the part at or
    below the attachment, `min(amount, count * a)`, and the layer above it,
    `min(max(amount - count * a, 0), count * L)` (no `L` where no limit is declared). That is
    `count * min(s, a)` and `count * min(max(s - a, 0), L)` for the average claim
    `s = amount / count`, with no division before the comparison, so no float is compared with
    the attachment (#1507, O11).

    A count is a non-negative whole number (VR-ACT-8). On a row in `read`, one that is not (null,
    not finite, negative or fractional) is not "a row with no claims": it is refused by name with
    `LOSS_TREATMENT_CLAIM_COUNT_INVALID`, naming `column` and the number of rows and never a
    value. A row with a count of 0 contributes nothing to either part, whatever its amount, and is
    not refused; a row outside `read` (one the fit leaves out at weight 0, FR-111) is not checked
    and contributes nothing.
    """
    with np.errstate(invalid="ignore"):
        whole = np.isfinite(claim_count) & (claim_count >= 0.0)
        whole &= claim_count == np.rint(claim_count)
        unusable = read & ~whole
    if unusable.any():
        raise error(
            "LOSS_TREATMENT_CLAIM_COUNT_INVALID",
            f"the claim-count column {column!r} holds {int(unusable.sum())} row(s) that are "
            "null, not finite, negative or not a whole number (FR-127 item 4, VR-ACT-8). A row "
            "with no claims holds 0; any other value is not guessed at. Nothing was estimated.",
            terms=["excess"],
        )
    counted = read & (claim_count > 0)
    count = np.where(counted, claim_count, 0.0)
    stop = count * float(attachment_minor)
    with np.errstate(invalid="ignore"):
        below = np.where(counted, np.minimum(amount, stop), 0.0)
        above = np.maximum(np.where(counted, amount, 0.0) - stop, 0.0)
        if limit_minor is not None:
            above = np.minimum(above, count * float(limit_minor))
    return np.asarray(below, dtype=np.float64), np.asarray(above, dtype=np.float64)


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
        # before the layer is cut, by the one cut the reconciliation's observed split shares
        # (`average_claim_cut`). A row the fit leaves out at weight 0 is not read (FR-111): its
        # count is not checked and its layer is not divided.
        read = exposure != 0.0
        amount, _ = recovered_amounts(response, exposure)
        _, layer = average_claim_cut(
            amount, claim_count,
            attachment_minor=treatment.attachment_minor or 0,
            limit_minor=treatment.limit_minor,
            read=read,
            column=treatment.claim_count_column,
            error=error,
        )
        divided = np.zeros_like(layer, dtype=np.float64)
        np.divide(layer, exposure, out=divided, where=read)
        return divided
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
    on a severity response, which reads none; a burning-cost spec with no declared weight and
    a frame without its claim-count column are refused by name.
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
    if spec.response is ResponseKind.BURNING_COST and spec.weight.kind != "column":
        # The spec's own validator refuses this shape; the fit never takes the exposure as 1.
        # Imported here: `weights` imports this module.
        from pricing_core.modelling.weights import WEIGHT_INVALID_CODE

        raise error(
            WEIGHT_INVALID_CODE,
            "a burning-cost `excess` loss treatment reads the declared weight as the exposure, "
            "and this spec declares none (FR-127): the field at fault is `weight`.",
            terms=["excess"],
        )
    exposure = (
        data[str(spec.weight.column)].cast(pl.Float64).to_numpy()
        if spec.weight.kind == "column"
        else np.ones(data.height, dtype=np.float64)
    )
    return apply_loss_treatment(
        response, treatment, error,
        response_kind=spec.response, claim_count=count, exposure=exposure,
    )


def loss_treatment_of(model_payload: Mapping[str, Any]) -> LossTreatment:
    """A stored model payload's own loss treatment (`spec.loss_treatment`); absent is `none`.

    The one reader every caller of `check_loss_treatment_route` shares, so a stored payload
    is parsed one way only.
    """
    raw = model_payload.get("spec", {}).get("loss_treatment")
    if raw is None:
        return LossTreatment()
    try:
        return LossTreatment.model_validate(raw)
    except ValidationError as exc:
        raise CodedError(
            "BUNDLE_COMPILE_FAILED: a model's loss_treatment is not valid: "
            f"{safe_error_detail(exc)} (FR-127)"
        ) from None


#: What a model is to the one peril whose route reaches it (`PerilComponent`'s model fields).
RouteRole = Literal["frequency", "severity", "burning_cost", "excess"]


@dataclass(frozen=True)
class RouteModel:
    """One model a route reaches, as `check_loss_treatment_route` reads it.

    `ref` and `treatment` are what every route carries. Where the route is one peril's, the
    caller also states the model's `role` in that peril, its declared `response` and the column
    it declares as its weight (`None` where it declares none): FR-189's `separate_model` arm
    reads them (decided 2026-12-11 on #1507). A route with no peril (a direct pin, an offset)
    has no role; a `(ref, treatment)` pair is read as a `RouteModel` with no role.
    `offset_kind` is the kind of the offset the model's spec declares (`None` where it states
    none): the arm refuses an excess model with any offset but `none` (FR-189, dated 2026-12-12).
    `offset_column` is the column the offset names (`None` where it names none). It is keyword-only
    with no default, so every construction states it: the arm reads it from the frequency model,
    whose `log_column` offset names the column the exposure is read from (FR-189 dated line (f)).
    A dataclass and not a `NamedTuple`: a required field after defaulted ones cannot be placed in a
    `NamedTuple` without shifting every positional construction.
    """

    ref: str
    treatment: LossTreatment
    role: RouteRole | None = None
    response: str | None = None
    weight_column: str | None = None
    offset_kind: str | None = None
    offset_column: str | None = field(kw_only=True)


def route_model_of(
    ref: str, model_payload: Mapping[str, Any], *, role: RouteRole | None
) -> RouteModel:
    """A stored model payload as a route reads it: its treatment (`loss_treatment_of`), and its
    declared `response`, weight column, offset kind and offset column from the same `spec`. The
    one reader every caller of `check_loss_treatment_route` shares. `role` has no default: a
    caller states `None` itself for a route with no peril, so no peril's route reaches the guard
    without its roles."""
    spec = model_payload.get("spec", {})
    weight = spec.get("weight") or {}
    response = spec.get("response")
    offset = spec.get("offset") or {}
    kind, column = offset.get("kind"), offset.get("column")
    return RouteModel(
        ref,
        loss_treatment_of(model_payload),
        role,
        None if response is None else str(response),
        str(weight["column"]) if weight.get("kind") == "column" and weight.get("column") else None,
        None if kind is None else str(kind),
        offset_column=None if column is None else str(column),
    )


def _same_loading(model: float | None, structure: Decimal | None) -> bool:
    """FR-127: the model's loading, in its shortest decimal form, equals the structure's.

    `repr` of a float is its shortest round-trip text, which is the decimal the stored JSON
    carried. The comparison is exact on decimals: never a float comparison, never a tolerance,
    never a rounding. A value that is not finite on either side is not equal.
    """
    if model is None or structure is None:
        return False
    stated = Decimal(repr(model))
    return stated.is_finite() and structure.is_finite() and stated == structure


def _refuse(code: str, message: str) -> CodedError:
    return CodedError(f"{code}: {message}")


def _mismatch(where: str, refs: str, field: str) -> CodedError:
    return _refuse(
        "LOSS_TREATMENT_MISMATCH",
        f"{where}: large_loss does not state the loss treatment of its model {refs} "
        f"({field} differs) (FR-127, FR-189, FR-240)",
    )


def refuse_severity_offset(
    where: str, models: Sequence[RouteModel], *, method: PerilMethod | None
) -> None:
    """`02` FR-188, dated 2026-12-15 (decided on #2112, comment 7730104111): the severity model of
    a `frequency_severity` peril declares no offset.

    `models` is one peril's components as `route_model_of` reads them, the list the loss-treatment
    guard is given at reconcile and at compile, and at create. A role-`severity` model whose
    `offset_kind` is anything but `none` (or absent) is refused with `SEVERITY_MODEL_OFFSET`,
    naming the peril's place, the model and `offset`, never the column or the reference the offset
    names (NFR-499). The ground is the decision's: the double count of exposure cannot be
    detected from the data. It holds whatever the peril's `large_loss` is, and callers read it
    before the loss-treatment guard. A route with no peril has no role and is not read here.
    """
    if method is not PerilMethod.FREQUENCY_SEVERITY:
        return
    for model in models:
        if model.role == "severity" and model.offset_kind not in (None, "none"):
            raise _refuse(
                "SEVERITY_MODEL_OFFSET",
                f"{where}: the severity model {model.ref} declares an offset: its `offset` is "
                "not `none`, and a frequency_severity peril's severity model declares none "
                "(FR-188)",
            )


def check_loss_treatment_route(
    where: str,
    large_loss: LargeLossTreatment | None,
    models: Sequence[tuple[str, LossTreatment] | RouteModel],
    *,
    method: PerilMethod | None = None,
    exposure_column: str | None,
) -> None:
    """FR-127, FR-189: one declaration of a loss treatment prices, and both must agree.

    `models` is each model's `(ref, own treatment)` reached by one route: one peril's
    components, or the one model a direct pin or an offset reaches. `large_loss` is that
    peril's structure treatment, or `None` for a route with no structure (a `model_call` pin,
    a GLM offset): a model with a treatment is refused there, `LOSS_TREATMENT_DIRECT_PIN`.
    Under a structure the kind, `cap_minor` and the loading must be the same, else
    `LOSS_TREATMENT_MISMATCH`, naming the field and never a value (NFR-499). A later kind
    adds an arm to the `match`, not a second guard (ADR-2179). `method` is the peril's, where
    the route is one peril's: a `separate_model` peril on the `burning_cost` method is refused
    naming `method` (FR-189, decided 2026-12-11 on #1507). `exposure_column` is the column a
    reconciliation divides by, or at compile the column a peril's quote exposure is read from
    (`compile.exposure_column_of`, dated line (f)): the frequency model's offset column where that
    offset is `log_column`, else `None`. It has no default: a caller states `None` itself where no
    such column is known (a route with no structure, or a frequency offset that is not
    `log_column`, refused below naming `offset`), and the weight rule is then not applied, so no
    caller skips that rule by leaving the argument out.
    """
    routed = [
        m if isinstance(m, RouteModel) else RouteModel(*m, offset_column=None) for m in models
    ]
    treated = [(m.ref, m.treatment) for m in routed if m.treatment.kind != "none"]
    if large_loss is None:
        if treated:
            ref, t = treated[0]
            raise _refuse(
                "LOSS_TREATMENT_DIRECT_PIN",
                f"{where} reaches {ref} without a Peril Structure, and its loss treatment is "
                f"{t.kind!r}; a model with a loss treatment is scored only through a Peril "
                "Structure that states the same treatment (FR-127, FR-240)",
            )
        return
    all_refs = ", ".join(m.ref for m in routed) or "(none)"
    match large_loss.kind:
        case LargeLossKind.NONE | LargeLossKind.FLAT_LOADING:
            if treated:
                raise _mismatch(where, treated[0][0], "kind")
        case LargeLossKind.CAPPED:
            if len(treated) != 1:
                raise _mismatch(where, all_refs, "kind")
            ref, t = treated[0]
            if t.kind != "capped":
                raise _mismatch(where, ref, "kind")
            if t.cap_minor != large_loss.cap_minor:
                raise _mismatch(where, ref, "cap_minor")
            if not _same_loading(t.restoration_loading, large_loss.restoration_loading):
                raise _mismatch(where, ref, "restoration_loading")
        case LargeLossKind.SEPARATE_MODEL:
            if method is PerilMethod.BURNING_COST:
                # A burning-cost base capped at the attachment caps the row's cost, not each
                # claim, so base plus a per-claim excess layer is not the loss.
                raise _mismatch(where, all_refs, "method")
            _check_separate_model(where, large_loss, routed, exposure_column)
        case _:
            # A kind added to the enum and not to this `match` is refused, never priced as if
            # it were `none`: the guard fails closed.
            raise _mismatch(where, all_refs, "kind")


def _check_separate_model(
    where: str,
    large_loss: LargeLossTreatment,
    models: Sequence[RouteModel],
    exposure_column: str | None,
) -> None:
    """FR-189's `separate_model` arm: one guard for the base stop and the layer (D10).

    The excess model is the one `large_loss.excess_model` names, and its own treatment must be
    `excess` with the structure's `attachment_minor` and `limit_minor` (both absent, or equal).
    Of the other models, exactly one carries a treatment, and it is `capped` at the attachment:
    the base part is fitted on a response stopped where the layer starts, so base plus excess
    counts no loss twice and leaves none out. Its restoration loading is not read: the excess
    model replaces the restoration. A route whose models do not include the excess model is
    refused, because nothing on it was checked against the layer.

    Where the models state their roles (decided 2026-12-11 on #1507, comments 7635043019 and
    7634663344 point 1), three more causes are refused. The stopped model is the severity
    model, so a stopped frequency beside an unstopped severity is refused naming the frequency
    model's `kind`. The excess model is fitted on `burning_cost` (`response`). And where the
    route is a reconciliation's, the excess model's declared weight is the column it divides
    by (`weight`): the excess part is the model's rate times each row's exposure there.
    The excess model declares no offset (`offset`, dated 2026-12-12): an offset already carries
    the exposure, or another model's predictor, so the Job's per-row exposure would count twice.

    Dated line (f) of FR-189 (#1507, comment 7643902135), read after the kind and cap checks: the
    role-`frequency` model's offset is `log_column` (`offset`, naming the frequency model), and
    the excess model's weight is the column that offset names (`weight`). At a reconciliation the
    excess weight is also the request's column, so the three are one column. At compile
    `exposure_column` is the frequency's `log_column` column, so the excess weight is compared
    with it at the `weight` check above, before the kind and cap checks.
    """
    excess_ref = str(large_loss.excess_model)
    excess = [m for m in models if m.ref == excess_ref]
    if not excess:
        raise _mismatch(where, excess_ref, "excess_model")
    layer = excess[0].treatment
    if layer.kind != "excess":
        raise _mismatch(where, excess_ref, "kind")
    if layer.attachment_minor != large_loss.attachment_minor:
        raise _mismatch(where, excess_ref, "attachment_minor")
    if layer.limit_minor != large_loss.limit_minor:
        raise _mismatch(where, excess_ref, "limit_minor")
    if excess[0].role is not None:
        if excess[0].response != ResponseKind.BURNING_COST.value:
            raise _mismatch(where, excess_ref, "response")
        if excess[0].offset_kind not in (None, "none"):
            raise _mismatch(where, excess_ref, "offset")
        if exposure_column is not None and excess[0].weight_column != exposure_column:
            raise _mismatch(where, excess_ref, "weight")
    base = [m for m in models if m.ref != excess_ref]
    stopped = [m for m in base if m.treatment.kind != "none"]
    if len(stopped) != 1:
        raise _mismatch(where, ", ".join(m.ref for m in base) or "(none)", "kind")
    if stopped[0].role is not None and stopped[0].role != "severity":
        raise _mismatch(where, stopped[0].ref, "kind")
    ref, stop = stopped[0].ref, stopped[0].treatment
    if stop.kind != "capped":
        raise _mismatch(where, ref, "kind")
    if stop.cap_minor != large_loss.attachment_minor:
        raise _mismatch(where, ref, "cap_minor")
    # Dated line (f), after the kind and cap checks. The excess term is a rate per unit of the
    # quote's exposure, read from the column the frequency model's `log_column` offset names; the
    # excess model is weighted by that same column. At compile `exposure_column` is already that
    # column, so the excess weight was compared with it above (`weight`), before these checks.
    frequency = [m for m in base if m.role == "frequency"]
    if frequency:
        if frequency[0].offset_kind != "log_column":
            raise _mismatch(where, frequency[0].ref, "offset")
        if excess[0].role is not None and excess[0].weight_column != frequency[0].offset_column:
            raise _mismatch(where, excess_ref, "weight")
