"""FR-127's large-loss treatment, in one place (SL-1734, 2026-10-17).

It lived in `gbm.py` while only the boosters applied it. The GLM and EBM arms fit the
same declared `loss_treatment` and read it nowhere, so a capped spec fitted uncapped under
a recorded treatment (FD-1723). Every fit arm now applies this one function at its response
read, passing its own fit-error class as `weights.require_usable_weights` does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any

import numpy as np
from pydantic import ValidationError

from model_schema import LossTreatment
from model_schema.perils import LargeLossKind, LargeLossTreatment
from pricing_core.safe_error import CodedError, safe_error_detail

__all__ = [
    "ROUTE_CODES",
    "apply_loss_treatment",
    "check_loss_treatment_route",
    "loss_treatment_of",
]

#: The two refusals of `check_loss_treatment_route`; the stored-bundle sweep lists a version
#: by these codes (`scripts/sweep-stored-bundles.py`).
ROUTE_CODES = ("LOSS_TREATMENT_DIRECT_PIN", "LOSS_TREATMENT_MISMATCH")


def apply_loss_treatment(
    response: np.ndarray, treatment: LossTreatment, error: Callable[..., Exception]
) -> np.ndarray:
    """FR-127: large-loss treatment is applied to the **response**, at fit time.

    Not to the dataset. `01` VR-ACT-10 flags large losses and never removes them, so one
    validated Dataset Version serves many capping assumptions without re-ingestion — which
    is only true while the assumption is applied here.

    `spliced` and `excess` are declared by FR-127 and implemented by nothing. They are
    refused by name rather than treated as `none`: fitting an uncapped model under a spec
    that says otherwise would be wrong in the one direction nobody checks, since the spec
    is what `spec_hash` and the model document both report. `error` is the calling arm's own
    fit-error class (`GlmFitError`, `GbmFitError`, `EbmFitError`), taking `(code, message,
    terms=…)`, so the platform's handler maps the one code whichever arm raised it.
    """
    if treatment.kind == "none":
        return response
    if treatment.kind == "capped":
        capped = np.minimum(response, float(treatment.cap_minor or 0))
        return np.asarray(capped, dtype=np.float64)
    raise error(
        "LOSS_TREATMENT_UNIMPLEMENTED",
        f"loss treatment {treatment.kind!r} is declared by FR-127 and built by no "
        "slice yet. Refused rather than applied as 'none', which would fit an uncapped "
        "model under a spec that records a treatment.",
        terms=[treatment.kind],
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


def check_loss_treatment_route(
    where: str,
    large_loss: LargeLossTreatment | None,
    models: Sequence[tuple[str, LossTreatment]],
) -> None:
    """FR-127, FR-189: one declaration of a loss treatment prices, and both must agree.

    `models` is each model's `(ref, own treatment)` reached by one route: one peril's
    components, or the one model a direct pin or an offset reaches. `large_loss` is that
    peril's structure treatment, or `None` for a route with no structure (a `model_call` pin,
    a GLM offset): a model with a treatment is refused there, `LOSS_TREATMENT_DIRECT_PIN`.
    Under a structure the kind, `cap_minor` and the loading must be the same, else
    `LOSS_TREATMENT_MISMATCH`, naming the field and never a value (NFR-499). A later kind
    adds an arm to the `match`, not a second guard (ADR-2179).
    """
    treated = [(ref, t) for ref, t in models if t.kind != "none"]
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
    all_refs = ", ".join(ref for ref, _ in models) or "(none)"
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
            raise _refuse(
                "LOSS_TREATMENT_UNIMPLEMENTED",
                f"{where} uses a `separate_model` large-loss treatment, which no scorer "
                "applies yet (FR-189, FR-240)",
            )
        case _:
            # A kind added to the enum and not to this `match` is refused, never priced as if
            # it were `none`: the guard fails closed.
            raise _mismatch(where, all_refs, "kind")
