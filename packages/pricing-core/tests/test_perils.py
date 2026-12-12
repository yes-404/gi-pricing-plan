"""Assembling a risk premium and reconciling it (`02` FR-MODEL-58, 60, 74, §5.2).

The maths is a sum of products. Everything that can go wrong is in the *composition* — which
is why almost every test here is a refusal.

Two are the reason the module exists rather than being a `.sum()` at the call site:

* **restoration happens before the comparison** (FR-128). A capped model reconciled
  against uncapped observed data reads as a modelling error unless its mean is put back
  first, and `test_restoration_is_what_makes_a_capped_peril_reconcile` is that sentence
  as an executable one: the same peril fails without it and passes with it.
* **the per-peril figures sum to the total exactly.** Rounding each peril to minor units and
  the total independently loses a penny about half the time, and the artifact's own
  invariant (`modelled = sum(perils)`) would then reject a correct reconciliation.
"""

from __future__ import annotations

from decimal import Decimal

import numpy as np
import polars as pl
import pytest

from model_schema import BlobRef, LargeLossKind, LargeLossTreatment, PerilMethod
from pricing_core.modelling.errors import ModellingError
from pricing_core.modelling.perils import (
    PerilPrediction,
    assemble_risk_premium,
    reconcile,
)

EVIDENCE = BlobRef(sha256="b" * 64, bytes=2_048, media_type="application/json")


def _capped(loading: str = "1.10") -> LargeLossTreatment:
    return LargeLossTreatment(
        kind=LargeLossKind.CAPPED,
        cap_minor=1_000_000,
        restoration_loading=Decimal(loading),
        evidence_blob=EVIDENCE,
    )


def _ad(frequency: list[float], severity: list[float], **kw: object) -> PerilPrediction:
    return PerilPrediction(
        peril="AD",
        method=PerilMethod.FREQUENCY_SEVERITY,
        frequency=np.array(frequency),
        severity=np.array(severity),
        **kw,  # type: ignore[arg-type]
    )


def _windscreen(burning_cost: list[float], **kw: object) -> PerilPrediction:
    return PerilPrediction(
        peril="WINDSCREEN",
        method=PerilMethod.BURNING_COST,
        burning_cost=np.array(burning_cost),
        **kw,  # type: ignore[arg-type]
    )


# -- assembly ------------------------------------------------------------------------------


@pytest.mark.req("FR-188")
def test_frequency_times_severity_summed_over_perils() -> None:
    assembled = assemble_risk_premium(
        [_ad([0.1, 0.2], [20_000.0, 10_000.0]), _windscreen([500.0, 400.0])]
    )
    assert assembled["peril_AD"].to_list() == [2_000.0, 2_000.0]
    assert assembled["peril_WINDSCREEN"].to_list() == [500.0, 400.0]
    assert assembled["risk_premium"].to_list() == [2_500.0, 2_400.0]


@pytest.mark.req("FR-128")
def test_a_capped_peril_is_restored_before_it_is_summed() -> None:
    assembled = assemble_risk_premium(
        [_ad([0.1], [20_000.0], large_loss=_capped("1.10"))]
    )
    assert assembled["peril_AD"].to_list() == [2_200.0]


@pytest.mark.req("FR-189")
def test_a_flat_loading_multiplies_the_peril() -> None:
    flat = LargeLossTreatment(
        kind=LargeLossKind.FLAT_LOADING,
        loading_factor=Decimal("1.05"),
        evidence_blob=EVIDENCE,
    )
    assembled = assemble_risk_premium([_windscreen([1_000.0], large_loss=flat)])
    assert assembled["peril_WINDSCREEN"].to_list() == [1_050.0]


def _separate(limit: int | None = None) -> LargeLossTreatment:
    return LargeLossTreatment(
        kind=LargeLossKind.SEPARATE_MODEL,
        excess_model="model:motor-ad-excess@1",
        attachment_minor=500,
        limit_minor=limit,
        evidence_blob=EVIDENCE,
    )


# The four-row example frozen in the plan of Work #1507 (slice 5, D10 (c)(ii)): 4 claims over
# exposure 7/2, base severity 400, excess burning cost 400 over the book, attachment 500. The
# predictions are stubs, so the arithmetic is the hand table's: base 1600, excess 400, peril
# 2000 in total, which is 457, 114 and 571 per unit of exposure, each rounded from its own
# unrounded quantity. The observed rows (one claim of 300, one of 900, two averaging 400, a
# half-year with none) cut at 500 into 1600 below and 400 above.
_EXPOSURE = np.array([1.0, 1.0, 1.0, 0.5])
_CLAIMS = np.array([1.0, 1.0, 2.0, 0.0])
_OBSERVED = np.array([300.0, 900.0, 800.0, 0.0])


def _four_row_separate(limit: int | None = None) -> PerilPrediction:
    return _ad(
        [8 / 7, 8 / 7, 8 / 7, 4 / 7],
        [400.0, 400.0, 400.0, 400.0],
        large_loss=_separate(limit),
        excess_burning_cost=np.array([800 / 7, 800 / 7, 800 / 7, 400 / 7]),
    )


@pytest.mark.req("FR-189")
def test_a_separate_model_peril_is_its_base_plus_its_excess_model() -> None:
    assembled = assemble_risk_premium([_four_row_separate()])
    assert float(assembled["peril_AD"].sum()) == pytest.approx(2000.0, abs=1e-9)
    assert float(assembled["base_AD"].sum()) == pytest.approx(1600.0, abs=1e-9)
    assert float(assembled["excess_AD"].sum()) == pytest.approx(400.0, abs=1e-9)
    assert float(assembled["risk_premium"].sum()) == pytest.approx(2000.0, abs=1e-9)


@pytest.mark.req("FR-189")
def test_a_separate_model_peril_without_its_excess_predictions_is_refused_by_name() -> None:
    """Without the excess model's own predictions the peril would price at its base alone,
    under-stating it by the whole layer: refused, never assembled as though it were `none`."""
    with pytest.raises(ModellingError) as refused:
        assemble_risk_premium([_ad([0.1], [20_000.0], large_loss=_separate())])
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "excess" in str(refused.value)


@pytest.mark.req("FR-189")
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_a_non_finite_excess_prediction_is_refused_by_name(bad: float) -> None:
    """A NaN or infinite excess prediction is not a cost. It passes a `< 0` check, so it is
    refused by name before it can reach the rounding, where it would fail unnamed."""
    with pytest.raises(ModellingError) as refused:
        assemble_risk_premium(
            [_ad([0.1], [20_000.0], large_loss=_separate(), excess_burning_cost=np.array([bad]))]
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "finite" in str(refused.value)


@pytest.mark.req("FR-128")
@pytest.mark.req("FR-190")
def test_a_separate_model_peril_reconciles_with_its_parts_stated_separately() -> None:
    result = reconcile(
        assemble_risk_premium([_four_row_separate()]),
        observed=_OBSERVED,
        exposure=_EXPOSURE,
        tolerance=Decimal("0.05"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=_CLAIMS,
        claim_count_column="claim_count",
        layers={"AD": _separate()},
    )
    (peril,) = result.perils
    assert peril.large_loss_kind is LargeLossKind.SEPARATE_MODEL
    assert peril.modelled_burning_cost == 571
    assert peril.base_modelled_burning_cost == 457
    assert peril.excess_modelled_burning_cost == 114
    assert peril.attachment_minor == 500
    assert peril.limit_minor is None
    assert peril.observed_below_attachment == 457
    assert peril.observed_above_attachment == 114
    assert result.modelled_burning_cost == 571
    assert result.observed_burning_cost == 571


@pytest.mark.req("FR-128")
@pytest.mark.parametrize(
    ("base", "excess", "expected"),
    [
        # 0.6 + 0.6: each part rounds up to 1, the peril's 1.2 rounds down to 1. A part derived
        # as the peril less the other part would read 0.
        (0.6, 0.6, (1, 1, 1)),
        # A tie on each part: 2.5 to even is 2, 0.5 to even is 0; the peril's 3.0 is 3.
        (2.5, 0.5, (2, 0, 3)),
    ],
)
def test_each_part_is_rounded_from_its_own_unrounded_quantity(
    base: float, excess: float, expected: tuple[int, int, int]
) -> None:
    """FR-128 as amended 2026-12-11: each part and the peril figure are rounded, half to even,
    from their own unrounded quantity, so the parts may differ from the peril by one unit."""
    result = reconcile(
        assemble_risk_premium(
            [_ad([1.0], [base], large_loss=_separate(), excess_burning_cost=np.array([excess]))]
        ),
        observed=np.array([1.0]),
        exposure=np.array([1.0]),
        tolerance=Decimal("10"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=np.array([1.0]),
        claim_count_column="claim_count",
        layers={"AD": _separate()},
    )
    (peril,) = result.perils
    got = (
        peril.base_modelled_burning_cost,
        peril.excess_modelled_burning_cost,
        peril.modelled_burning_cost,
    )
    assert got == expected


@pytest.mark.req("FR-128")
def test_the_observed_layer_stops_at_the_limit() -> None:
    """With a limit of 300 the 900 claim gives 300 above, and its last 100 is in neither part:
    the structure prices the layer it declares and no more."""
    result = reconcile(
        assemble_risk_premium([_four_row_separate(limit=300)]),
        observed=_OBSERVED,
        exposure=_EXPOSURE,
        tolerance=Decimal("0.5"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=_CLAIMS,
        claim_count_column="claim_count",
        layers={"AD": _separate(limit=300)},
    )
    (peril,) = result.perils
    assert peril.limit_minor == 300
    assert peril.observed_below_attachment == 457  # 1600 / 3.5
    assert peril.observed_above_attachment == 86  # 300 / 3.5 = 85.71...


def _split_of(observed: list[float], claims: list[float]) -> tuple[int | None, int | None]:
    result = reconcile(
        assemble_risk_premium([_four_row_separate()]),
        observed=np.array(observed),
        exposure=_EXPOSURE,
        tolerance=Decimal("0.5"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=np.array(claims),
        claim_count_column="claim_count",
        layers={"AD": _separate()},
    )
    (peril,) = result.perils
    return peril.observed_below_attachment, peril.observed_above_attachment


@pytest.mark.req("FR-127")
@pytest.mark.req("FR-128")
@pytest.mark.parametrize(
    "bad", [np.nan, np.inf, -1.0, 1.5], ids=["null-or-nan", "infinite", "negative", "fractional"]
)
def test_the_observed_split_refuses_a_claim_count_the_fit_would_refuse(bad: float) -> None:
    """FR-128 cuts the observed amount on FR-127 item 4's average claim, read by the one function
    the fit reads it with (decided on #1507, comment 7640540090). A null, non-finite, negative or
    fractional count is not "no claims": refused by name, naming the column and the number of
    rows, never a value."""
    with pytest.raises(ModellingError) as refused:
        _split_of([300.0, 900.0, 800.0, 0.0], [1.0, bad, bad, 0.0])
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"
    message = str(refused.value)
    assert "'claim_count'" in message
    assert "2 row(s)" in message
    assert "1.5" not in message


@pytest.mark.req("FR-127")
@pytest.mark.req("FR-128")
def test_a_row_with_an_amount_and_no_claims_is_in_neither_part_of_the_observed_split() -> None:
    """FR-127 item 4: a row with a count of 0 contributes nothing to either part. Rows 300, 900
    and 800 (two claims) cut at 500 give 1600 below and 400 above; the fourth row's 50 with no
    claim is in neither, so over exposure 3.5 the split is 457 and 114, not 471 and 114."""
    assert _split_of([300.0, 900.0, 800.0, 50.0], [1.0, 1.0, 2.0, 0.0]) == (457, 114)


@pytest.mark.req("FR-127")
@pytest.mark.req("FR-128")
def test_a_row_with_no_claim_and_no_amount_is_valid_and_contributes_nothing() -> None:
    """A count of 0 with an amount of 0 is a row with no claims: read, never refused, and adding
    nothing to either part (the frozen example's fourth row)."""
    assert _split_of([300.0, 900.0, 800.0, 0.0], [1.0, 1.0, 2.0, 0.0]) == (457, 114)


@pytest.mark.req("FR-190")
def test_a_separate_model_peril_in_a_structure_of_two_perils_states_no_observed_split() -> None:
    """FR-190 dated 2026-12-11: the observed column is the structure's, not this peril's alone,
    so the split is absent, while the modelled parts are still stated."""
    result = reconcile(
        assemble_risk_premium([_four_row_separate(), _windscreen([0.0, 0.0, 0.0, 0.0])]),
        observed=_OBSERVED,
        exposure=_EXPOSURE,
        tolerance=Decimal("0.05"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL, "WINDSCREEN": LargeLossKind.NONE},
        claim_count=_CLAIMS,
        claim_count_column="claim_count",
        layers={"AD": _separate()},
    )
    ad = next(p for p in result.perils if p.peril == "AD")
    assert (ad.base_modelled_burning_cost, ad.excess_modelled_burning_cost) == (457, 114)
    assert (ad.observed_below_attachment, ad.observed_above_attachment) == (None, None)


@pytest.mark.req("FR-190")
def test_a_separate_model_peril_without_claim_counts_states_no_observed_split() -> None:
    """FR-190 dated 2026-12-11: without a claim count a row's average claim cannot be cut at the
    attachment, so the split is absent, never computed on a guessed count."""
    result = reconcile(
        assemble_risk_premium([_four_row_separate()]),
        observed=_OBSERVED,
        exposure=_EXPOSURE,
        tolerance=Decimal("0.05"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=None,
        claim_count_column=None,
        layers={"AD": _separate()},
    )
    (peril,) = result.perils
    assert (peril.base_modelled_burning_cost, peril.excess_modelled_burning_cost) == (457, 114)
    assert (peril.observed_below_attachment, peril.observed_above_attachment) == (None, None)


@pytest.mark.req("FR-128")
def test_the_observed_split_is_cut_from_the_observed_rows_not_the_modelled_base() -> None:
    """Rows 100 (one claim), 900 (one claim), 800 (two claims) and 0 cut at 500: below
    100 + 500 + 800 = 1400, above 400. Over exposure 3.5 that is 400 and 114, where the modelled
    base is 457, so a split copied from the modelled parts cannot pass."""
    assert _split_of([100.0, 900.0, 800.0, 0.0], [1.0, 1.0, 2.0, 0.0]) == (400, 114)


@pytest.mark.req("FR-128")
def test_a_holdout_row_with_no_exposure_is_read_by_the_observed_split() -> None:
    """FR-128 dated 2026-12-12: the reconciliation reads every holdout row, a row with exposure
    0 included; only the fit leaves such a row out (FR-111). Rows 300, 900 and 800 (two claims,
    exposure 0) cut at 500: 1600 below and 400 above over exposure 3.5, so 457 and 114."""
    result = reconcile(
        assemble_risk_premium([_four_row_separate()]),
        observed=np.array([300.0, 900.0, 0.0, 800.0]),
        exposure=np.array([1.0, 1.0, 1.5, 0.0]),
        tolerance=Decimal("0.5"),
        treatments={"AD": LargeLossKind.SEPARATE_MODEL},
        claim_count=np.array([1.0, 1.0, 0.0, 2.0]),
        claim_count_column="claim_count",
        layers={"AD": _separate()},
    )
    (peril,) = result.perils
    assert (peril.observed_below_attachment, peril.observed_above_attachment) == (457, 114)


@pytest.mark.req("FR-128")
@pytest.mark.parametrize(
    "claims", [[1.0, 1.0, 2.0, 0.0], [1.0, 1.5, 2.0, 0.0]], ids=["valid", "invalid"]
)
def test_claim_counts_without_their_column_name_are_refused_and_never_named_none(
    claims: list[float],
) -> None:
    """FR-128 dated 2026-12-12: a claim-count refusal names the column, so claim counts given
    without the name of their column are refused by name before they are read, and no refusal
    ever names the column `None`."""
    with pytest.raises(ModellingError) as refused:
        reconcile(
            assemble_risk_premium([_four_row_separate()]),
            observed=_OBSERVED,
            exposure=_EXPOSURE,
            tolerance=Decimal("0.5"),
            treatments={"AD": LargeLossKind.SEPARATE_MODEL},
            claim_count=np.array(claims),
            claim_count_column=None,
            layers={"AD": _separate()},
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "claim_count_column" in str(refused.value)
    assert "None" not in str(refused.value)


@pytest.mark.req("FR-128")
def test_a_separate_model_peril_whose_layer_is_another_kind_is_refused_by_name() -> None:
    """The layer supplied for a separate_model peril must itself be `separate_model`: a capped
    treatment states no attachment and no excess model, so no part can be sourced from it."""
    with pytest.raises(ModellingError) as refused:
        reconcile(
            assemble_risk_premium([_four_row_separate()]),
            observed=_OBSERVED,
            exposure=_EXPOSURE,
            tolerance=Decimal("0.05"),
            treatments={"AD": LargeLossKind.SEPARATE_MODEL},
            claim_count=_CLAIMS,
            claim_count_column="claim_count",
            layers={"AD": _capped()},
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "no separate_model layer supplied" in str(refused.value)


@pytest.mark.req("FR-128")
def test_a_separate_model_peril_without_its_layer_is_refused_by_name() -> None:
    with pytest.raises(ModellingError) as refused:
        reconcile(
            assemble_risk_premium([_four_row_separate()]),
            observed=_OBSERVED,
            exposure=_EXPOSURE,
            tolerance=Decimal("0.05"),
            treatments={"AD": LargeLossKind.SEPARATE_MODEL},
            claim_count=_CLAIMS,
            claim_count_column="claim_count",
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"


@pytest.mark.req("FR-128")
def test_untreated_and_capped_perils_carry_no_parts() -> None:
    result = reconcile(
        assemble_risk_premium([_windscreen([100.0, 300.0])]),
        observed=np.array([120.0, 280.0]),
        exposure=np.array([1.0, 1.0]),
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
    )
    (peril,) = result.perils
    assert (peril.base_modelled_burning_cost, peril.excess_modelled_burning_cost) == (None, None)
    assert (peril.attachment_minor, peril.limit_minor) == (None, None)
    assert (peril.observed_below_attachment, peril.observed_above_attachment) == (None, None)


@pytest.mark.req("FR-128")
def test_capped_and_flat_loading_perils_carry_no_parts() -> None:
    flat = LargeLossTreatment(
        kind=LargeLossKind.FLAT_LOADING,
        loading_factor=Decimal("1.05"),
        evidence_blob=EVIDENCE,
    )
    result = reconcile(
        assemble_risk_premium(
            [
                _ad([0.1, 0.1], [1_000.0, 1_000.0], large_loss=_capped("1.00")),
                _windscreen([100.0, 100.0], large_loss=flat),
            ]
        ),
        observed=np.array([200.0, 210.0]),
        exposure=np.array([1.0, 1.0]),
        tolerance=Decimal("0.5"),
        treatments={"AD": LargeLossKind.CAPPED, "WINDSCREEN": LargeLossKind.FLAT_LOADING},
    )
    assert len(result.perils) == 2
    for peril in result.perils:
        assert (peril.base_modelled_burning_cost, peril.excess_modelled_burning_cost) == (
            None,
            None,
        )
        assert (peril.attachment_minor, peril.limit_minor) == (None, None)
        assert (peril.observed_below_attachment, peril.observed_above_attachment) == (None, None)


@pytest.mark.req("FR-189")
def test_a_negative_excess_prediction_is_refused_even_under_a_positive_base() -> None:
    """FR-189 dated (c): refused as a negative one is. A base of 1000 and an excess of -1 sum to
    a positive 999, so the peril's own negative-cost check cannot see it."""
    with pytest.raises(ModellingError) as refused:
        assemble_risk_premium(
            [_ad([1.0], [1_000.0], large_loss=_separate(), excess_burning_cost=np.array([-1.0]))]
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "negative" in str(refused.value)


@pytest.mark.req("FR-189")
def test_an_excess_prediction_of_another_row_count_is_refused() -> None:
    with pytest.raises(ModellingError) as refused:
        assemble_risk_premium(
            [
                _ad(
                    [1.0], [1_000.0], large_loss=_separate(),
                    excess_burning_cost=np.array([1.0, 1.0]),
                )
            ]
        )
    assert refused.value.code == "PERIL_STRUCTURE_RECONCILIATION_FAILED"
    assert "numbers of rows" in str(refused.value)


@pytest.mark.req("FR-188")
def test_perils_of_different_lengths_are_refused() -> None:
    with pytest.raises(ModellingError, match="rows"):
        assemble_risk_premium([_ad([0.1, 0.2], [1.0, 2.0]), _windscreen([500.0])])


@pytest.mark.req("FR-188")
def test_a_structure_with_no_perils_assembles_nothing() -> None:
    with pytest.raises(ModellingError, match="no perils"):
        assemble_risk_premium([])


@pytest.mark.req("FR-188")
def test_a_frequency_severity_peril_without_severity_is_refused() -> None:
    """The prediction, not the contract: `PerilComponent` refuses a missing *model*, and
    this refuses a missing *array*. A frequency alone would sum as a cost."""
    with pytest.raises(ModellingError, match="severity"):
        assemble_risk_premium(
            [
                PerilPrediction(
                    peril="AD",
                    method=PerilMethod.FREQUENCY_SEVERITY,
                    frequency=np.array([0.1]),
                )
            ]
        )


@pytest.mark.req("FR-188")
def test_a_duplicate_peril_is_refused() -> None:
    with pytest.raises(ModellingError, match="AD"):
        assemble_risk_premium([_ad([0.1], [1.0]), _ad([0.2], [2.0])])


@pytest.mark.req("FR-188")
def test_a_negative_prediction_is_refused() -> None:
    """A negative expected cost is not a risk premium, and summed with positives it hides."""
    with pytest.raises(ModellingError, match="negative"):
        assemble_risk_premium([_windscreen([-1.0, 500.0])])


# -- reconciliation ------------------------------------------------------------------------


@pytest.mark.req("FR-190")
def test_reconciliation_compares_exposure_weighted_means() -> None:
    assembled = assemble_risk_premium([_windscreen([100.0, 300.0])])
    result = reconcile(
        assembled,
        observed=np.array([120.0, 280.0]),
        exposure=np.array([1.0, 1.0]),
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
    )
    assert result.modelled_burning_cost == 200
    assert result.observed_burning_cost == 200
    assert result.ratio == Decimal("1.000000")
    assert result.status == "pass"


@pytest.mark.req("FR-190")
def test_outside_tolerance_fails_and_says_by_how_much() -> None:
    assembled = assemble_risk_premium([_windscreen([100.0, 100.0])])
    result = reconcile(
        assembled,
        observed=np.array([150.0, 150.0]),
        exposure=np.array([1.0, 1.0]),
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
    )
    assert result.status == "fail"
    assert result.ratio < 1


@pytest.mark.req("FR-128")
def test_restoration_is_what_makes_a_capped_peril_reconcile() -> None:
    """FR-128 in one test: the same capped model against the same uncapped observed
    data, failing without its restoration loading and passing with it."""
    observed = np.array([220.0, 220.0])
    exposure = np.array([1.0, 1.0])

    uncorrected = reconcile(
        assemble_risk_premium([_windscreen([200.0, 200.0])]),
        observed=observed,
        exposure=exposure,
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
    )
    assert uncorrected.status == "fail"

    restored = reconcile(
        assemble_risk_premium([_windscreen([200.0, 200.0], large_loss=_capped("1.10"))]),
        observed=observed,
        exposure=exposure,
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.CAPPED},
    )
    assert restored.status == "pass"


@pytest.mark.req("FR-190")
def test_the_per_peril_figures_sum_to_the_total_exactly() -> None:
    """Rounding three perils and the total independently loses a penny about half the time,
    and the artifact's own invariant would then reject a correct reconciliation."""
    assembled = assemble_risk_premium(
        [
            _windscreen([33.333]),
            _ad([1.0], [33.333]),
            PerilPrediction(
                peril="TP_BI",
                method=PerilMethod.BURNING_COST,
                burning_cost=np.array([33.334]),
            ),
        ]
    )
    result = reconcile(
        assembled,
        observed=np.array([100.0]),
        exposure=np.array([1.0]),
        tolerance=Decimal("0.02"),
        treatments=dict.fromkeys(("WINDSCREEN", "AD", "TP_BI"), LargeLossKind.NONE),
    )
    assert (
        sum(p.modelled_burning_cost for p in result.perils)
        == result.modelled_burning_cost
    )


@pytest.mark.req("FR-190")
def test_zero_exposure_is_refused() -> None:
    assembled = assemble_risk_premium([_windscreen([100.0])])
    with pytest.raises(ModellingError, match="exposure"):
        reconcile(
            assembled,
            observed=np.array([100.0]),
            exposure=np.array([0.0]),
            tolerance=Decimal("0.02"),
            treatments={"WINDSCREEN": LargeLossKind.NONE},
        )


@pytest.mark.req("FR-190")
def test_a_treatment_missing_from_the_map_is_refused() -> None:
    """FR-128 requires the treatment to be stated beside the number. A peril whose
    treatment nobody supplied would be reported as `none`, which is a claim."""
    assembled = assemble_risk_premium([_windscreen([100.0])])
    with pytest.raises(ModellingError, match="WINDSCREEN"):
        reconcile(
            assembled,
            observed=np.array([100.0]),
            exposure=np.array([1.0]),
            tolerance=Decimal("0.02"),
            treatments={},
        )


@pytest.mark.req("FR-190")
def test_a_non_positive_tolerance_is_refused() -> None:
    assembled = assemble_risk_premium([_windscreen([100.0])])
    with pytest.raises(ModellingError, match="tolerance"):
        reconcile(
            assembled,
            observed=np.array([100.0]),
            exposure=np.array([1.0]),
            tolerance=Decimal("0"),
            treatments={"WINDSCREEN": LargeLossKind.NONE},
        )


@pytest.mark.req("FR-190")
def test_nothing_observed_is_refused_rather_than_divided_by() -> None:
    assembled = assemble_risk_premium([_windscreen([100.0])])
    with pytest.raises(ModellingError, match="observed"):
        reconcile(
            assembled,
            observed=np.array([0.0]),
            exposure=np.array([1.0]),
            tolerance=Decimal("0.02"),
            treatments={"WINDSCREEN": LargeLossKind.NONE},
        )


# -- unknown-amount claimants (FR-190 imputation, SL-1543 DP-3 E) ----------------------------


def _four_rows() -> pl.DataFrame:
    return assemble_risk_premium([_windscreen([200.0, 200.0, 200.0, 200.0])])


@pytest.mark.req("FR-190")
def test_an_unknown_observed_amount_without_claim_counts_is_a_named_refusal() -> None:
    """An unknown (NaN) observed amount used to escape as a bare arithmetic error from
    `_to_minor`; with nothing to impute from it is a named reconciliation refusal."""
    with pytest.raises(ModellingError, match="unknown"):
        reconcile(
            _four_rows(),
            observed=np.array([100.0, np.nan, 300.0, 0.0]),
            exposure=np.ones(4),
            tolerance=Decimal("0.02"),
            treatments={"WINDSCREEN": LargeLossKind.NONE},
        )


@pytest.mark.req("FR-190")
def test_an_unknown_claimant_is_imputed_at_the_known_mean_severity_and_counted() -> None:
    """Known claimants: 100 over 1 claim and 300 over 1 claim, so mean severity 200. The
    unknown claimant has 2 claims: imputed 2 x 200 = 400. Observed 100+400+300+0 = 800 over
    4 exposure = 200, equal to the modelled 200: ratio 1. The imputed share is 400/800."""
    result = reconcile(
        _four_rows(),
        observed=np.array([100.0, np.nan, 300.0, 0.0]),
        exposure=np.ones(4),
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
        claim_count=np.array([1.0, 2.0, 1.0, 0.0]),
        claim_count_column="claim_count",
    )
    assert result.observed_burning_cost == 200
    assert result.ratio == Decimal("1.000000")
    assert result.imputed_rows == 1
    assert result.imputed_share == Decimal("0.5")


@pytest.mark.req("FR-190")
def test_no_unknown_amounts_means_nothing_imputed() -> None:
    result = reconcile(
        _four_rows(),
        observed=np.array([100.0, 200.0, 300.0, 200.0]),
        exposure=np.ones(4),
        tolerance=Decimal("0.02"),
        treatments={"WINDSCREEN": LargeLossKind.NONE},
        claim_count=np.array([1.0, 1.0, 1.0, 1.0]),
        claim_count_column="claim_count",
    )
    assert (result.imputed_rows, result.imputed_share) == (0, Decimal(0))


@pytest.mark.req("FR-190")
def test_a_population_with_no_known_amount_cannot_be_imputed() -> None:
    with pytest.raises(ModellingError, match="no known"):
        reconcile(
            _four_rows(),
            observed=np.array([np.nan, np.nan, np.nan, np.nan]),
            exposure=np.ones(4),
            tolerance=Decimal("0.02"),
            treatments={"WINDSCREEN": LargeLossKind.NONE},
            claim_count=np.array([1.0, 1.0, 1.0, 1.0]),
            claim_count_column="claim_count",
        )
