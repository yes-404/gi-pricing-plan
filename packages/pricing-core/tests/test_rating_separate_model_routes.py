"""A `separate_model` peril's excess model is one of its components, and compile hands the
guard the peril's method and the excess model with its role (FR-189, FR-240).

The guard's `method` arm and its `separate_model` arm are the ones reconcile reaches; compile
finds the routes and hands each peril's models to them, the excess model among them.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_rating_peril_scoring import (
    AD_FREQ,
    AD_SEV,
    BOOSTERS,
    STRUCTURE,
    WS_BC,
    _gbm_model_payload,
    _peril_algorithm,
    _structure_payload,
)

from model_schema import PerilStructure
from model_schema.rating import RatingAlgorithm
from pricing_core.rating.compile import _refuse_loss_treatment_routes, peril_component_refs

WS_EXCESS = "model:ws-excess@1"
EVIDENCE = {"sha256": "b" * 64, "bytes": 10, "media_type": "application/json"}


def _separate_model(excess: str = WS_EXCESS) -> dict[str, Any]:
    return {
        "kind": "separate_model",
        "excess_model": excess,
        "attachment_minor": 50000,
        "evidence_blob": EVIDENCE,
    }


def _ws_separate(method: str) -> dict[str, Any]:
    """The structure with its WS peril on `method` and a `separate_model` treatment."""
    structure = _structure_payload()
    ws = structure["perils"][1]
    ws["large_loss"] = _separate_model()
    if method == "frequency_severity":
        ws["method"] = "frequency_severity"
        ws.pop("burning_cost_model", None)
        ws["frequency_model"] = AD_FREQ
        ws["severity_model"] = AD_SEV
    return structure


def _payloads(structure: dict[str, Any]) -> dict[str, Any]:
    payloads: dict[str, Any] = {STRUCTURE: structure}
    for ref in (AD_FREQ, AD_SEV, WS_BC):
        payloads[ref] = _gbm_model_payload(BOOSTERS[ref])
    payloads[WS_EXCESS] = _gbm_model_payload(BOOSTERS[WS_BC])
    return payloads


@pytest.mark.req("FR-189", "FR-240")
def test_a_separate_model_perils_excess_model_is_one_of_its_components() -> None:
    structure = PerilStructure.model_validate(_ws_separate("burning_cost"))
    assert [str(r) for r in peril_component_refs(structure)] == [
        AD_FREQ, AD_SEV, WS_BC, WS_EXCESS
    ]


@pytest.mark.req("FR-189", "FR-240")
def test_a_perils_excess_model_named_twice_is_listed_once() -> None:
    payload = _ws_separate("burning_cost")
    payload["perils"][0]["large_loss"] = _separate_model()
    structure = PerilStructure.model_validate(payload)
    refs = [str(r) for r in peril_component_refs(structure)]
    assert refs.count(WS_EXCESS) == 1
    assert refs == [AD_FREQ, AD_SEV, WS_EXCESS, WS_BC]


@pytest.mark.req("FR-189", "FR-240")
def test_compile_refuses_a_separate_model_peril_on_burning_cost_naming_method() -> None:
    structure = _ws_separate("burning_cost")
    algorithm = RatingAlgorithm.model_validate(_peril_algorithm())
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as refused:
        _refuse_loss_treatment_routes(algorithm, _payloads(structure))
    assert "(method differs)" in str(refused.value)
    assert "'WS'" in str(refused.value)


@pytest.mark.req("FR-189", "FR-240")
def test_a_separate_model_peril_on_frequency_severity_is_not_refused_for_method() -> None:
    """The plant of the test above: the same treatment on `frequency_severity` reaches the
    `separate_model` arm and is judged there (the models here carry no treatment, so the arm
    refuses for another field), never for `method`."""
    structure = _ws_separate("frequency_severity")
    algorithm = RatingAlgorithm.model_validate(_peril_algorithm())
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as refused:
        _refuse_loss_treatment_routes(algorithm, _payloads(structure))
    assert "(method differs)" not in str(refused.value)


@pytest.mark.req("FR-189", "FR-240")
def test_compile_hands_the_guard_the_excess_model_of_a_separate_model_peril() -> None:
    """With the excess model left off the route, the guard refuses naming `excess_model`; with
    it on, the guard reads its treatment and refuses for the treatment's `kind` instead (the
    stub model carries none)."""
    structure = _ws_separate("frequency_severity")
    algorithm = RatingAlgorithm.model_validate(_peril_algorithm())
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as refused:
        _refuse_loss_treatment_routes(algorithm, _payloads(structure))
    message = str(refused.value)
    assert "(excess_model differs)" not in message
    assert WS_EXCESS in message
