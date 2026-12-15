"""`02` FR-188, dated 2026-12-15 (#2112, comment 7730104111): the severity model of a
`frequency_severity` peril declares no offset.

Its `offset` is `none`; any other kind (`log_column`, `column`, `model`) is refused with
`SEVERITY_MODEL_OFFSET`, naming the peril's place, the model and `offset`, never the column or the
model the offset names (NFR-499). The guard is `refuse_severity_offset`, read over the same
`RouteModel`s that `route_model_of` builds for the loss-treatment guard, so the platform and
compile pass it the same thing. It is read through its module, so that at a tree without it each
test that calls it fails on its own and the compile tests run. A frequency model's offset, a
burning-cost peril's model and an excess model are not this rule's (an excess model's offset is
FR-189's, dated 2026-12-12).
"""

from __future__ import annotations

from typing import Any

import pytest
from test_rating_peril_scoring import (
    AD_FREQ,
    AD_SEV,
    STRUCTURE,
    _bundle,
    _peril_version,
    _resolver,
    _separate_payloads,
    _separate_resolver,
)

from model_schema.modelling import LossTreatment
from model_schema.perils import PerilMethod
from pricing_core.modelling import loss_treatment
from pricing_core.modelling.loss_treatment import ROUTE_CODES, RouteModel, route_model_of
from pricing_core.rating.compile import compile_bundle
from pricing_core.safe_error import CodedError

_WHERE = "peril_structure:p@1 peril 'AD'"
_FREQ = "model:freq@1"
_SEV = "model:sev@1"
_BC = "model:bc@1"

_OFFSETS = [
    {"kind": "log_column", "column": "exposure_years"},
    {"kind": "column", "column": "claims_index"},
    {"kind": "model", "offset_model_ref": "model:freq@1"},
]
_IDS = ["log_column", "column", "model"]
#: At compile the `model` kind names a model the resolver holds (`AD_FREQ`), so that at a tree
#: without the rule the case reaches compile's end rather than failing on an unknown ref.
_COMPILE_OFFSETS = [*_OFFSETS[:2], {"kind": "model", "offset_model_ref": AD_FREQ}]


def _stored(offset: dict[str, str] | None) -> dict[str, Any]:
    spec: dict[str, Any] = {"response": "claim_severity"}
    if offset is not None:
        spec["offset"] = offset
    return {"spec": spec}


def _frequency() -> RouteModel:
    return route_model_of(
        _FREQ,
        {"spec": {"response": "claim_count",
                  "offset": {"kind": "log_column", "column": "exposure_years"}}},
        role="frequency",
    )


def _peril(severity_offset: dict[str, str] | None) -> list[RouteModel]:
    return [_frequency(), route_model_of(_SEV, _stored(severity_offset), role="severity")]


@pytest.mark.req("FR-188")
@pytest.mark.parametrize("offset", _OFFSETS, ids=_IDS)
def test_a_severity_model_with_an_offset_is_refused_naming_the_model_and_offset(
    offset: dict[str, str],
) -> None:
    with pytest.raises(CodedError, match=r"^SEVERITY_MODEL_OFFSET: ") as caught:
        loss_treatment.refuse_severity_offset(
            _WHERE, _peril(offset), method=PerilMethod.FREQUENCY_SEVERITY
        )
    message = str(caught.value)
    assert _SEV in message
    assert "`offset`" in message
    assert _WHERE in message
    # NFR-499: the column and the reference the offset names are never in the message.
    for value in offset.values():
        if value != offset["kind"]:
            assert value not in message


@pytest.mark.req("FR-188")
@pytest.mark.parametrize("offset", [{"kind": "none"}, None], ids=["none", "absent"])
def test_a_severity_model_with_no_offset_is_accepted(offset: dict[str, str] | None) -> None:
    loss_treatment.refuse_severity_offset(
        _WHERE, _peril(offset), method=PerilMethod.FREQUENCY_SEVERITY
    )


@pytest.mark.req("FR-188")
def test_the_frequency_models_log_column_offset_is_not_this_rule() -> None:
    """The control: the frequency model carries the exposure, as FR-111 states."""
    models = _peril({"kind": "none"})
    assert models[0].offset_kind == "log_column"
    loss_treatment.refuse_severity_offset(_WHERE, models, method=PerilMethod.FREQUENCY_SEVERITY)


@pytest.mark.req("FR-188")
def test_a_burning_cost_perils_model_with_an_offset_is_not_this_rule() -> None:
    """Out of scope (#2112, "Not in scope"): a burning-cost model's offset is not refused here."""
    model = route_model_of(
        _BC,
        {"spec": {"response": "burning_cost",
                  "offset": {"kind": "log_column", "column": "exposure_years"}}},
        role="burning_cost",
    )
    loss_treatment.refuse_severity_offset(_WHERE, [model], method=PerilMethod.BURNING_COST)


@pytest.mark.req("FR-188")
def test_a_route_model_with_no_role_is_not_this_rule() -> None:
    """A direct pin or a GLM offset is a route with no peril: there is no severity role. The
    method is `frequency_severity`, so it is the role, not the method, that is read here."""
    model = RouteModel("model:x@1", LossTreatment(), None, None, None, "log_column",
                       offset_column="exposure_years")
    loss_treatment.refuse_severity_offset(
        "step 's_rp'", [model], method=PerilMethod.FREQUENCY_SEVERITY
    )


@pytest.mark.req("FR-188")
def test_the_stored_bundle_sweep_lists_the_new_code() -> None:
    """The sweep lists a stored version by a route code; one it does not know is a failure."""
    assert "SEVERITY_MODEL_OFFSET" in ROUTE_CODES


@pytest.mark.req("FR-188", "FR-240")
@pytest.mark.parametrize("offset", _COMPILE_OFFSETS, ids=_IDS)
async def test_compile_refuses_a_structure_whose_severity_model_has_an_offset(
    offset: dict[str, str],
) -> None:
    """`03` FR-240: compile is the second place the rule is held (the comment's own words:
    "again where the structure is compiled into a rating version")."""
    resolver = _resolver()
    resolver._payloads[AD_SEV]["spec"] = {"response": "claim_severity", "offset": offset}
    with pytest.raises(ValueError, match=r"SEVERITY_MODEL_OFFSET") as caught:
        await compile_bundle(_peril_version(), resolver)
    message = str(caught.value)
    assert AD_SEV in message
    assert STRUCTURE in message
    assert "`offset`" in message
    # NFR-499: the column and the reference the offset names are never in the message.
    for value in offset.values():
        if value != offset["kind"]:
            assert value not in message


@pytest.mark.req("FR-188", "FR-240")
async def test_compile_accepts_a_structure_whose_severity_model_has_offset_none() -> None:
    """The compile control: a severity model with offset `none` compiles, before and after."""
    resolver = _resolver()
    resolver._payloads[AD_SEV]["spec"] = {"response": "claim_severity",
                                          "offset": {"kind": "none"}}
    bundle = await compile_bundle(_peril_version(), resolver)
    assert bundle.content_hash.startswith("sha256:")


@pytest.mark.req("FR-188", "FR-189", "FR-240")
async def test_on_a_separate_model_peril_the_severity_offset_is_answered_before_a_loss_cause(
) -> None:
    """Two faults at once: the stopped severity model carries an offset, and the frequency model
    has no `log_column` offset (a `LOSS_TREATMENT_MISMATCH` cause on its own). The severity rule
    holds whatever the peril's `large_loss` is, and it is read first."""
    payloads = _separate_payloads(frequency_offset={"kind": "none"})
    payloads[AD_SEV]["spec"]["offset"] = {"kind": "log_column", "column": "exposure_years"}
    with pytest.raises(ValueError, match=r"SEVERITY_MODEL_OFFSET") as caught:
        await _bundle(_separate_resolver(payloads))
    assert AD_SEV in str(caught.value)
