"""`LossTreatment`: the `spliced` and `excess` forms (`02` FR-127, 2026-12-04, items 1 and 6).

Each kind carries exactly its own parameters. Every money field is a strict integer in minor
units, greater than 0 and at most `2**53 - 1`, and so is an attachment plus a limit. A
refusal names the field and the rule and never carries the value that was submitted
(`InputFreeError`, NFR-499), checked here on the message of each error rather than on the
rendered text, which pydantic pads with the input.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from model_schema import (
    BlobRef,
    GbmSpec,
    GlmSpec,
    LossTreatment,
    OffsetSpec,
    ResponseKind,
    WeightSpec,
)

#: The bound, spelled out; one test pins `model_schema.money`'s constant to it.
BOUND = 2**53 - 1
BLOB = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
UPPER = "model:motor-severity-excess@3"
EXCEED = "model:motor-severity-exceed@2"
#: A value no fixed message contains: if it appears in a refusal, the value was echoed.
SENTINEL = 987654321


def _excess(**over: Any) -> dict[str, Any]:
    return {"kind": "excess", "attachment_minor": 100_000, "limit_minor": 500_000,
            "evidence_blob": BLOB, **over}


def _spliced(**over: Any) -> dict[str, Any]:
    return {"kind": "spliced", "attachment_minor": 100_000, "excess_model": UPPER,
            "exceed_model": EXCEED, "evidence_blob": BLOB, **over}


def _messages(error: ValidationError) -> str:
    return " ".join(str(e["msg"]) for e in error.errors())


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "params",
    [
        _excess(),
        _excess(limit_minor=None),
        _excess(claim_count_column="claim_count"),
        _excess(attachment_minor=BOUND - 500_000),
        _spliced(),
    ],
    ids=["excess", "excess-no-limit", "excess-claim-count", "excess-at-the-sum-bound", "spliced"],
)
def test_the_declared_parameters_of_each_kind_validate(params: dict[str, Any]) -> None:
    treatment = LossTreatment(**params)
    assert treatment.kind == params["kind"]
    assert treatment.attachment_minor == params["attachment_minor"]


@pytest.mark.req("FR-127", "FR-206")
def test_the_bound_is_the_largest_integer_a_float64_holds_exactly() -> None:
    from model_schema import money

    assert money.MONEY_MINOR_FLOAT_EXACT_MAX == BOUND == 2**53 - 1
    assert float(BOUND) == BOUND
    assert float(BOUND + 1) == BOUND + 1  # 2**53
    assert float(BOUND + 2) == BOUND + 1  # no longer exact


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("field", ["attachment_minor", "limit_minor"])
@pytest.mark.parametrize(
    "value",
    [100_000.0, True, -SENTINEL, 0, BOUND + 1, SENTINEL * SENTINEL * SENTINEL],
    ids=["float", "bool", "negative", "zero", "over-the-bound", "far-over-the-bound"],
)
def test_a_money_parameter_that_is_not_a_positive_bounded_integer_is_refused(
    field: str, value: object
) -> None:
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**_excess(**{field: value}))
    assert any(field in str(e["loc"]) or field in str(e["msg"]) for e in caught.value.errors())
    assert str(SENTINEL) not in _messages(caught.value)


@pytest.mark.req("FR-127")
def test_an_attachment_plus_a_limit_over_the_bound_is_refused_by_name() -> None:
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**_excess(attachment_minor=BOUND - 100, limit_minor=1_000))
    message = _messages(caught.value)
    assert "attachment_minor" in message
    assert "limit_minor" in message
    assert str(BOUND - 100) not in message


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "params",
    [
        {"kind": "capped", "cap_minor": 300, "restoration_loading": 1.02, "attachment_minor": 100},
        {"kind": "capped", "cap_minor": 300, "restoration_loading": 1.02, "limit_minor": 100},
        {"kind": "capped", "cap_minor": 300, "restoration_loading": 1.02,
         "claim_count_column": "claim_count"},
        {"kind": "capped", "cap_minor": 300, "restoration_loading": 1.02, "excess_model": UPPER},
        _excess(cap_minor=300),
        _excess(restoration_loading=1.02),
        _excess(excess_model=UPPER),
        _excess(exceed_model=EXCEED),
        _spliced(cap_minor=300),
        _spliced(limit_minor=500_000),
        _spliced(claim_count_column="claim_count"),
        {"kind": "none", "attachment_minor": 100},
    ],
    ids=["capped+attachment", "capped+limit", "capped+count-column", "capped+excess-model",
         "excess+cap", "excess+restoration", "excess+excess-model", "excess+exceed-model",
         "spliced+cap", "spliced+limit", "spliced+count-column", "none+attachment"],
)
def test_a_parameter_of_another_kind_is_refused(params: dict[str, Any]) -> None:
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**params)
    assert caught.value.error_count() >= 1


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "params",
    [
        {"kind": "excess", "limit_minor": 500_000, "evidence_blob": BLOB},
        _excess(evidence_blob=None),
        _spliced(evidence_blob=None),
        {k: v for k, v in _spliced().items() if k != "attachment_minor"},
        {k: v for k, v in _spliced().items() if k != "excess_model"},
        {k: v for k, v in _spliced().items() if k != "exceed_model"},
    ],
    ids=["excess-no-attachment", "excess-no-evidence", "spliced-no-evidence",
         "spliced-no-attachment", "spliced-no-excess-model", "spliced-no-exceed-model"],
)
def test_a_kind_missing_a_parameter_it_needs_is_refused(params: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LossTreatment(**params)


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("params", "kind", "field", "others"),
    [
        ({k: v for k, v in _excess().items() if k != "attachment_minor"}, "excess",
         "attachment_minor", ["evidence_blob"]),
        (_excess(evidence_blob=None), "excess", "evidence_blob", ["attachment_minor"]),
        ({k: v for k, v in _spliced().items() if k != "excess_model"}, "spliced",
         "excess_model", ["exceed_model", "attachment_minor"]),
        ({k: v for k, v in _spliced().items() if k != "exceed_model"}, "spliced",
         "exceed_model", ["excess_model", "attachment_minor"]),
    ],
    ids=["excess-no-attachment", "excess-no-evidence", "spliced-no-excess-model",
         "spliced-no-exceed-model"],
)
def test_a_missing_parameter_is_refused_naming_the_kind_and_the_field(
    params: dict[str, Any], kind: str, field: str, others: list[str]
) -> None:
    """Item 1: every refusal message names the field, the kind and the cause. The field at
    fault, not every field the kind could need."""
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**params)
    message = _messages(caught.value)
    assert field in message
    assert kind in message
    for other in others:
        assert other not in message


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    ("params", "kind", "field", "others"),
    [
        (_excess(cap_minor=300), "excess", "cap_minor", ["restoration_loading", "exceed_model"]),
        (_spliced(limit_minor=300), "spliced", "limit_minor", ["cap_minor", "claim_count_column"]),
        (_excess(exceed_model=EXCEED), "excess", "exceed_model",
         ["cap_minor", "claim_count_column"]),
    ],
    ids=["excess-with-cap", "spliced-with-limit", "excess-with-exceed-model"],
)
def test_another_kinds_parameter_is_refused_naming_the_kind_and_the_field(
    params: dict[str, Any], kind: str, field: str, others: list[str]
) -> None:
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**params)
    message = _messages(caught.value)
    assert field in message
    assert kind in message
    assert "300" not in message
    for other in others:
        assert other not in message


@pytest.mark.req("FR-127")
def test_the_old_shape_of_a_spliced_or_excess_spec_is_refused() -> None:
    """Until this change every kind but `none` required `cap_minor`; that is how a stored
    `spliced` or `excess` spec was shaped. It is now another kind's parameter."""
    for kind in ("spliced", "excess"):
        with pytest.raises(ValidationError):
            LossTreatment(kind=kind, cap_minor=300)


@pytest.mark.req("FR-127")
def test_a_refusal_message_never_carries_the_submitted_value() -> None:
    with pytest.raises(ValidationError) as caught:
        LossTreatment(**_excess(cap_minor=SENTINEL))
    assert str(SENTINEL) not in _messages(caught.value)
    assert all(str(SENTINEL) not in str(e.get("ctx", "")) for e in caught.value.errors())


def _glm(**over: Any) -> GlmSpec:
    base: dict[str, Any] = {
        "model_family_slug": "motor-severity", "dataset_version_id": uuid4(),
        "response_column": "severity", "offset": OffsetSpec(kind="none"),
        "family": "gamma", "response": ResponseKind.CLAIM_SEVERITY,
    }
    return GlmSpec(**{**base, **over})


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("kind_params", [_excess(), _spliced()], ids=["excess", "spliced"])
def test_a_spliced_or_excess_spec_whose_response_is_not_declared_is_refused(
    kind_params: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError) as caught:
        _glm(response=None, loss_treatment=LossTreatment(**kind_params))
    assert "response" in _messages(caught.value)


@pytest.mark.req("FR-127")
def test_the_claim_count_column_is_refused_on_a_severity_response() -> None:
    """A severity response is already the average claim, and its count is FR-111's weight."""
    with pytest.raises(ValidationError) as caught:
        _glm(loss_treatment=LossTreatment(**_excess(claim_count_column="claim_count")))
    assert "claim_count_column" in _messages(caught.value)


@pytest.mark.req("FR-127")
def test_the_claim_count_column_is_accepted_on_a_burning_cost_response() -> None:
    spec = _glm(
        response=ResponseKind.BURNING_COST, family="tweedie",
        weight=WeightSpec(kind="column", column="exposure"),
        loss_treatment=LossTreatment(**_excess(claim_count_column="claim_count")),
    )
    assert spec.loss_treatment.claim_count_column == "claim_count"


@pytest.mark.req("FR-127")
def test_a_burning_cost_excess_spec_with_no_declared_weight_is_refused_naming_the_weight() -> None:
    """The decision of 2026-12-07 (#1507, 7479725932): the exposure a burning-cost `excess` cuts by
    is the declared weight, so a spec without one is refused rather than read with exposure 1."""
    with pytest.raises(ValidationError) as caught:
        _glm(
            response=ResponseKind.BURNING_COST, family="tweedie",
            loss_treatment=LossTreatment(**_excess(claim_count_column="claim_count")),
        )
    message = _messages(caught.value)
    assert "weight" in message
    assert "100000" not in message


@pytest.mark.req("FR-127")
def test_the_weight_rule_holds_on_the_gbm_arm() -> None:
    from model_schema import GbmFunctionRef

    base: dict[str, Any] = {
        "model_type": "xgboost", "model_family_slug": "motor-burning-cost",
        "dataset_version_id": uuid4(), "response_column": "burning_cost",
        "response": ResponseKind.BURNING_COST, "offset": OffsetSpec(kind="none"),
        "objective": GbmFunctionRef(kind="builtin", name="reg:tweedie"),
        "categorical_handling": "native", "hyperparameters": {"num_boost_round": 10},
        "offset_acknowledgement": "a burning cost is already per unit of exposure",
        "loss_treatment": LossTreatment(**_excess(claim_count_column="claim_count")),
    }
    weighted = GbmSpec(**base, weight=WeightSpec(kind="column", column="exposure"))
    assert weighted.weight.kind == "column"
    with pytest.raises(ValidationError) as caught:
        GbmSpec(**base)
    assert "weight" in _messages(caught.value)


@pytest.mark.req("FR-127")
def test_the_same_refusal_holds_on_the_gbm_arm() -> None:
    with pytest.raises(ValidationError):
        GbmSpec(
            model_family_slug="motor-severity", dataset_version_id=uuid4(),
            response_column="severity", loss_treatment=LossTreatment(**_excess()),
        )
