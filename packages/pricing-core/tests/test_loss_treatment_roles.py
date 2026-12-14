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

Dated 2026-12-12 (#1507, comment 7643902135, the rating path for `separate_model`): the
frequency model's offset is `log_column`, else refused naming `offset`; and its offset column
is the column the excess model is weighted by, else refused naming `weight`. These two causes
are read last, so every cause above keeps its answer. At reconcile the excess weight is also
the reconciliation's column, so the three are one column; at compile the frequency's offset
column is the column the quote's exposure is read from.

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
    frequency_offset_kind: str | None = "log_column",
    frequency_offset_column: str | None = "exposure_years",
) -> list[RouteModel]:
    return [
        RouteModel(
            _FREQ, frequency or LossTreatment(), "frequency", "claim_count", None,
            frequency_offset_kind, offset_column=frequency_offset_column,
        ),
        RouteModel(
            _SEV, severity or _treatment(1.0, cap=_ATTACH), "severity", "claim_severity",
            "claim_count", offset_column=None,
        ),
        RouteModel(
            _EXCESS_REF, _excess(), "excess", excess_response, excess_weight, offset_column=None
        ),
    ]


def _compile_column(models: list[RouteModel]) -> str | None:
    """The column compile passes (`_refuse_loss_treatment_routes`): the frequency model's offset
    column where that offset is `log_column`, else none."""
    frequency = next(m for m in models if m.role == "frequency")
    return frequency.offset_column if frequency.offset_kind == "log_column" else None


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
def test_at_compile_the_excess_weight_is_compared_with_the_frequency_offset_column() -> None:
    """Compile passes the frequency model's `log_column` offset column, the column the quote's
    exposure is read from, and the excess weight is compared with it."""
    message = _mismatch(
        _routed(excess_weight="claim_count"), exposure_column=_compile_column(_routed())
    )
    assert _EXCESS_REF in message
    assert "(weight differs)" in message


@pytest.mark.req("FR-189")
def test_at_compile_a_column_offset_on_another_column_than_the_excess_weight_names_the_offset(
) -> None:
    """A `column` offset names no exposure column, so compile passes none; the offset is the
    cause, and the frequency model is named for `offset`, as at a reconciliation."""
    models = _routed(frequency_offset_kind="column", frequency_offset_column="policy_years")
    assert _compile_column(models) is None
    for exposure_column in (_compile_column(models), "exposure_years"):
        message = _mismatch(models, exposure_column=exposure_column)
        assert _FREQ in message
        assert "(offset differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.parametrize("kind", ["column", "model", "none", None])
def test_a_frequency_model_without_a_log_column_offset_is_refused_naming_the_offset(
    kind: str | None,
) -> None:
    """The excess term is a rate per unit of the quote's exposure, read from the column the
    frequency model's `log_column` offset names; any other offset names no exposure to read.
    At a reconciliation the column is the request's; at compile it is none (`_compile_column`)."""
    column = None if kind in ("model", "none", None) else "exposure_years"
    models = _routed(frequency_offset_kind=kind, frequency_offset_column=column)
    for exposure_column in ("exposure_years", _compile_column(models)):
        message = _mismatch(models, exposure_column=exposure_column)
        assert _FREQ in message
        assert "(offset differs)" in message


@pytest.mark.req("FR-189")
@pytest.mark.parametrize("at", ["reconcile", "compile"])
def test_a_frequency_offset_column_other_than_the_excess_weight_is_refused_naming_the_weight(
    at: str,
) -> None:
    """Frequency offset on `policy_years`, excess weighted by `exposure_years`: refused at
    compile (which passes `policy_years`, the frequency's `log_column` column), and at a
    reconciliation whose column is the excess weight, where the request's own comparison
    passes and only this one can refuse."""
    models = _routed(frequency_offset_column="policy_years")
    exposure_column = "exposure_years" if at == "reconcile" else _compile_column(models)
    message = _mismatch(models, exposure_column=exposure_column)
    assert _EXCESS_REF in message
    assert "(weight differs)" in message
    assert "policy_years" not in message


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
        "model:x@1", LossTreatment(), "excess", "burning_cost", "exposure_years",
        offset_column=None,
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


@pytest.mark.req("FR-189")
def test_route_model_of_reads_the_offset_column_from_the_stored_spec() -> None:
    stored = {"spec": {"offset": {"kind": "log_column", "column": "exposure_years"}}}
    assert route_model_of(_FREQ, stored, role="frequency").offset_column == "exposure_years"
    assert route_model_of("model:x@1", {"spec": {}}, role=None).offset_column is None


@pytest.mark.req("FR-189")
def test_a_route_model_states_its_offset_column_by_keyword_with_no_default() -> None:
    """A construction that leaves the offset column out is refused, so no route reaches the
    guard without it; the routes with none state `None` themselves."""
    with pytest.raises(TypeError):
        RouteModel(_FREQ, LossTreatment())  # type: ignore[call-arg]
    assert RouteModel(_FREQ, LossTreatment(), offset_column=None).offset_column is None
