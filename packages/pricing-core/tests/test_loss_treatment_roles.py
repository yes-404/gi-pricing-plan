"""FR-189, decided 2026-12-11 on #1507: the `separate_model` arm reads each model's role.

The guard is `check_loss_treatment_route`, the one guard of ADR-2179; these tests give it the
models as `RouteModel`s, with the role each has in the peril, its declared response and its
declared weight column, as the platform and compile now pass them. Three refusals follow, each
`LOSS_TREATMENT_MISMATCH` naming the model and the field, never a value (NFR-499):

- the model stopped at the attachment is the severity model; a frequency model carrying a
  `capped` treatment is refused, naming `kind` (comment 7635043019, decision 1);
- the excess model's response is `burning_cost` (decision 2), naming `response`;
- where a reconciliation states the column it divides by, the excess model's declared weight
  is that column (comment 7634663344 point 1), naming `weight`.

A `(ref, treatment)` pair carries no role, and the arm reads it as it did before;
`test_loss_treatment_route.py` holds that, unchanged.
"""

from __future__ import annotations

import pytest
from test_loss_treatment_route import _ATTACH, _EXCESS_REF, _excess, _separate, _treatment

from model_schema.modelling import LossTreatment
from pricing_core.modelling.loss_treatment import (
    RouteModel,
    check_loss_treatment_route,
    route_model_of,
)
from pricing_core.safe_error import CodedError

_WHERE = "peril 'AD' of peril_structure:p@1"
_FREQ = "model:freq@1"
_SEV = "model:sev@1"


def _routed(
    *,
    frequency: LossTreatment | None = None,
    severity: LossTreatment | None = None,
    excess_response: str | None = "burning_cost",
    excess_weight: str | None = "exposure_years",
) -> list[RouteModel]:
    return [
        RouteModel(_FREQ, frequency or LossTreatment(), "frequency", "claim_count", None),
        RouteModel(
            _SEV, severity or _treatment(1.0, cap=_ATTACH), "severity", "claim_severity",
            "claim_count",
        ),
        RouteModel(_EXCESS_REF, _excess(), "excess", excess_response, excess_weight),
    ]


def _check(models: list[RouteModel], exposure_column: str | None = "exposure_years") -> None:
    check_loss_treatment_route(_WHERE, _separate(), models, exposure_column=exposure_column)


def _mismatch(models: list[RouteModel], exposure_column: str | None = "exposure_years") -> str:
    with pytest.raises(CodedError, match=r"^LOSS_TREATMENT_MISMATCH: ") as caught:
        _check(models, exposure_column)
    message = str(caught.value)
    assert str(_ATTACH) not in message  # never a value (NFR-499)
    return message


@pytest.mark.req("FR-189")
def test_a_route_whose_models_state_their_roles_and_agree_is_accepted() -> None:
    _check(_routed())
    _check(_routed(), exposure_column=None)


@pytest.mark.req("FR-189")
def test_a_capped_frequency_beside_an_uncapped_severity_is_refused_naming_the_frequency() -> None:
    message = _mismatch(
        _routed(frequency=_treatment(1.0, cap=_ATTACH), severity=LossTreatment())
    )
    assert _FREQ in message
    assert "(kind differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.parametrize("response", ["claim_severity", "claim_count", None])
def test_an_excess_model_not_on_burning_cost_is_refused_naming_the_response(
    response: str | None,
) -> None:
    message = _mismatch(_routed(excess_response=response))
    assert _EXCESS_REF in message
    assert "(response differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.parametrize("weight", ["claim_count", None])
def test_an_excess_model_weighted_by_another_column_than_the_exposure_is_refused(
    weight: str | None,
) -> None:
    message = _mismatch(_routed(excess_weight=weight))
    assert _EXCESS_REF in message
    assert "(weight differs)" in message


@pytest.mark.req("FR-189")
def test_the_weight_is_compared_only_where_a_reconciliation_states_its_column() -> None:
    """Compile has no column to divide by; there the weight is not compared."""
    _check(_routed(excess_weight="claim_count"), exposure_column=None)


@pytest.mark.req("FR-189")
def test_route_model_of_reads_the_response_and_the_weight_from_the_stored_spec() -> None:
    payload = {
        "spec": {
            "response": "burning_cost",
            "weight": {"kind": "column", "column": "exposure_years"},
            "loss_treatment": {"kind": "none"},
        }
    }
    assert route_model_of("model:x@1", payload, role="excess") == RouteModel(
        "model:x@1", LossTreatment(), "excess", "burning_cost", "exposure_years"
    )
    bare = route_model_of("model:x@1", {"spec": {}}, role=None)
    assert (bare.role, bare.response, bare.weight_column) == (None, None, None)


def _stored_excess(offset: dict[str, str]) -> dict[str, object]:
    return {
        "spec": {
            "response": "burning_cost",
            "weight": {"kind": "column", "column": "exposure_years"},
            "offset": offset,
            "loss_treatment": _excess().model_dump(mode="json"),
        }
    }


@pytest.mark.req("FR-189")
@pytest.mark.parametrize(
    "offset",
    [
        {"kind": "log_column", "column": "exposure_years"},
        {"kind": "column", "column": "exposure_years"},
        {"kind": "model", "offset_model_ref": "model:freq@1"},
    ],
    ids=["log_column", "column", "model"],
)
def test_an_excess_model_with_an_offset_is_refused_naming_the_offset(
    offset: dict[str, str],
) -> None:
    """FR-189 dated 2026-12-12 (e): the reconcile Job multiplies the excess model's prediction by
    each row's exposure. An offset already carries the exposure, or another model's predictor,
    so the exposure would count twice. Read through `route_model_of`, the one reader."""
    models = [*_routed()[:2], route_model_of(_EXCESS_REF, _stored_excess(offset), role="excess")]
    message = _mismatch(models)
    assert _EXCESS_REF in message
    assert "(offset differs)" in message


@pytest.mark.req("FR-189")
def test_an_excess_model_whose_offset_is_none_is_accepted() -> None:
    stored = _stored_excess({"kind": "none"})
    _check([*_routed()[:2], route_model_of(_EXCESS_REF, stored, role="excess")])


@pytest.mark.req("FR-189")
def test_route_model_of_reads_the_offset_kind_from_the_stored_spec() -> None:
    stored = _stored_excess({"kind": "log_column", "column": "exposure_years"})
    assert route_model_of(_EXCESS_REF, stored, role="excess").offset_kind == "log_column"
    assert route_model_of("model:x@1", {"spec": {}}, role=None).offset_kind is None
