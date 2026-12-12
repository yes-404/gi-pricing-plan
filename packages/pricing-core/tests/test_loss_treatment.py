"""`excess` in `apply_loss_treatment` and in the severity population (`02` FR-127, 2026-12-04).

Every expected number is a hand figure frozen before the code: the table of the plan's slice 3
(attachment 100 000, limit 500 000, one claim per row so that the average claim is the amount),
the four-row example of the average-claim cut, and the limit shortfall. Money is integer minor
units, so each is an exact integer and is asserted with `==`, never a tolerance.
"""

from __future__ import annotations

from uuid import uuid4

import numpy as np
import polars as pl
import pytest

from model_schema import (
    BlobRef,
    Factor,
    GlmSpec,
    LossTreatment,
    ModelSpecCommon,
    OffsetSpec,
    ResponseKind,
    WeightSpec,
)
from pricing_core.modelling import GlmFitError
from pricing_core.modelling.loss_treatment import apply_loss_treatment, average_claim_cut
from pricing_core.modelling.weights import drop_zero_weight_rows, require_usable_weights

EVIDENCE = BlobRef(sha256="a" * 64, bytes=10, media_type="application/pdf")
ATTACHMENT, LIMIT = 100_000, 500_000

#: x -> (excess with L = 500 000, excess with no limit): the plan's table, hand-checked.
TABLE = {
    0: (0, 0),
    50_000: (0, 0),
    100_000: (0, 0),
    100_001: (1, 1),
    250_000: (150_000, 150_000),
    599_999: (499_999, 499_999),
    600_000: (500_000, 500_000),
    600_001: (500_000, 500_001),
    1_000_000: (500_000, 900_000),
}


def _excess(
    attachment: int = ATTACHMENT, limit: int | None = LIMIT, column: str | None = None
) -> LossTreatment:
    return LossTreatment(
        kind="excess", attachment_minor=attachment, limit_minor=limit,
        claim_count_column=column, evidence_blob=EVIDENCE,
    )


def _spec(response: ResponseKind, treatment: LossTreatment, **over: object) -> GlmSpec:
    base: dict[str, object] = {
        "model_family_slug": "excess-test",
        "dataset_version_id": uuid4(),
        "response_column": "amount",
        "response": response,
        "offset": OffsetSpec(kind="none"),
        "family": "tweedie" if response is ResponseKind.BURNING_COST else "gamma",
        "link": "log",
        "loss_treatment": treatment,
    }
    base.update(over)
    return GlmSpec(**base)  # type: ignore[arg-type]


def _severity_spec(treatment: LossTreatment) -> GlmSpec:
    return _spec(
        ResponseKind.CLAIM_SEVERITY, treatment, weight=WeightSpec(kind="column", column="n")
    )


def _burning_spec(treatment: LossTreatment) -> GlmSpec:
    return _spec(
        ResponseKind.BURNING_COST, treatment, weight=WeightSpec(kind="column", column="exposure")
    )


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("limit", [LIMIT, None], ids=["limit", "no-limit"])
def test_the_excess_table_holds_to_the_unit_on_a_severity_response(limit: int | None) -> None:
    """Red by the absence of the behaviour: before this commit the function raises
    `LOSS_TREATMENT_UNIMPLEMENTED` for `excess`, whatever the response."""
    xs = np.array(list(TABLE), dtype=np.float64)
    got = apply_loss_treatment(
        xs, _excess(limit=limit), GlmFitError, response_kind=ResponseKind.CLAIM_SEVERITY
    )
    want = [row[0] if limit is not None else row[1] for row in TABLE.values()]
    assert got.tolist() == [float(w) for w in want]


@pytest.mark.req("FR-127")
def test_the_four_row_example_cuts_the_average_claim_not_the_amount_over_exposure() -> None:
    """Attachment 500, no limit. A (exposure 1/2, one claim 300), B (1, one claim 900), C (1,
    none), D (1, two claims of 400, amount 800). Row D's amount over exposure is 800, above
    the attachment, and its average claim 400 is below it: the cut is on the average claim."""
    treatment = _excess(500, None, "n")
    amount = np.array([300.0, 900.0, 0.0, 800.0])
    exposure = np.array([0.5, 1.0, 1.0, 1.0])
    count = np.array([1.0, 1.0, 0.0, 2.0])
    response = amount / exposure
    excess = apply_loss_treatment(
        response, treatment, GlmFitError, response_kind=ResponseKind.BURNING_COST,
        claim_count=count, exposure=exposure,
    )
    assert (excess * exposure).tolist() == [0.0, 400.0, 0.0, 0.0]
    assert float((excess * exposure).sum()) == 400.0
    base = count * np.minimum(amount / np.where(count > 0, count, 1.0), 500.0)
    assert base.tolist() == [300.0, 500.0, 0.0, 800.0]
    assert float(base.sum()) == 1600.0
    assert float(base.sum() + (excess * exposure).sum()) == 2000.0 == float(amount.sum())


@pytest.mark.req("FR-127")
def test_a_limit_leaves_a_stated_shortfall_on_a_row_whose_average_claim_runs_past_it() -> None:
    """One row of claims 100 and 1500, attachment 500, limit 200: s = 800, base 1000, excess
    `2 * min(300, 200)` = 400, total 1400 against an amount of 1600, short by
    `2 * max(800 - 500 - 200, 0)` = 200."""
    treatment = _excess(500, 200, "n")
    out = apply_loss_treatment(
        np.array([1600.0]), treatment, GlmFitError, response_kind=ResponseKind.BURNING_COST,
        claim_count=np.array([2.0]), exposure=np.array([1.0]),
    )
    assert out.tolist() == [400.0]
    base = 2.0 * min(1600.0 / 2.0, 500.0)
    assert base == 1000.0
    assert 1600.0 - (base + out[0]) == 200.0


@pytest.mark.req("FR-127")
def test_a_row_with_no_claims_contributes_nothing_and_is_not_refused() -> None:
    out = apply_loss_treatment(
        np.array([0.0, 0.0]), _excess(500, None, "n"), GlmFitError,
        response_kind=ResponseKind.BURNING_COST,
        claim_count=np.array([0.0, 0.0]), exposure=np.array([1.0, 0.25]),
    )
    assert out.tolist() == [0.0, 0.0]


@pytest.mark.req("FR-127")
def test_an_average_claim_on_the_attachment_is_outside_the_layer_at_a_non_dyadic_exposure() -> None:
    """The boundary of O11, which stops the slice if it fails: amount = attachment, one claim,
    exposure 1/3. The response is `amount / exposure` in float64 and the average claim is
    rebuilt as `response * exposure / count`; it must land on the attachment, not one ulp
    above it (which would turn a 0 into a tiny positive excess)."""
    exposure = np.array([1 / 3])
    response = np.array([float(ATTACHMENT)]) / exposure
    out = apply_loss_treatment(
        response, _excess(ATTACHMENT, None, "n"), GlmFitError,
        response_kind=ResponseKind.BURNING_COST, claim_count=np.array([1.0]), exposure=exposure,
    )
    assert out.tolist() == [0.0]


@pytest.mark.req("FR-127")
def test_the_amount_is_recovered_as_an_integer_before_the_layer_is_cut() -> None:
    """Exposure 0.3 with attachment 100 000 (#1507, O11): `(100000 / 0.3) * 0.3` is not 100000
    in float64 but about 1.5e-11 above it, so a comparison at the attachment gave a positive
    excess for a row exactly on it. The amount is rounded to its integer first."""
    exposure = np.array([0.3, 0.3])
    amount = np.array([float(ATTACHMENT), float(ATTACHMENT + 1)])
    response = amount / exposure
    assert (response * exposure)[0] != ATTACHMENT  # the premise: the float product is off
    out = apply_loss_treatment(
        response, _excess(ATTACHMENT, None, "n"), GlmFitError,
        response_kind=ResponseKind.BURNING_COST, claim_count=np.ones(2), exposure=exposure,
    )
    assert out.tolist() == [0.0, 1 / 0.3]


@pytest.mark.req("FR-127")
def test_a_burning_cost_response_that_is_not_an_integer_amount_over_its_exposure_is_counted() -> (
    None
):
    """Two of four kept rows carry an amount 0.5 minor units off an integer: rounded, and
    reported by count rather than silently (FR-127 item 3). The weight-0 row is not counted."""
    frame = pl.DataFrame({
        "amount": [200_000.0 / 0.5, 200_000.5 / 0.5, 150_000.5, 150_000.0, 999.5],
        "exposure": [0.5, 0.5, 1.0, 1.0, 0.0],
        "n": [1.0, 1.0, 1.0, 1.0, 0.0],
    })
    kept = require_usable_weights(frame, _burning_spec(_excess(100, None, "n")), GlmFitError)
    assert kept.non_integer_amount_rows == 2
    clean = frame.head(1)
    assert require_usable_weights(
        clean, _burning_spec(_excess(100, None, "n")), GlmFitError
    ).non_integer_amount_rows == 0
    severity = pl.DataFrame({"amount": [150_000.0], "n": [1.0]})
    assert require_usable_weights(
        severity, _severity_spec(_excess()), GlmFitError
    ).non_integer_amount_rows is None


@pytest.mark.req("FR-127")
def test_the_severity_population_leaves_out_the_rows_at_or_below_the_attachment() -> None:
    """Rows 50 000 to 1 000 000 (no 0, a recorded zero, FR-111's): 2 left out (50 000 and
    100 000), 6 kept."""
    amounts = [50_000, 100_000, 100_001, 250_000, 599_999, 600_000, 600_001, 1_000_000]
    data = pl.DataFrame({"amount": [float(a) for a in amounts], "n": [1.0] * len(amounts)})
    spec = _severity_spec(_excess())
    kept = require_usable_weights(data, spec, GlmFitError)
    assert kept.excluded_at_or_below_attachment == 2
    assert kept.data["amount"].to_list() == [float(a) for a in amounts[2:]]
    assert kept.excluded == 0
    assert kept.excluded_unknown == 0
    assert kept.multi_claim_rows == 0
    assert drop_zero_weight_rows(data, spec).excluded_at_or_below_attachment == 2
    from pricing_core.modelling.loss_treatment import treated_response

    got = treated_response(kept.data, spec, GlmFitError)
    assert got.tolist() == [1.0, 150_000.0, 499_999.0, 500_000.0, 500_000.0, 500_000.0]


@pytest.mark.req("FR-111")
@pytest.mark.req("FR-127")
def test_a_recorded_zero_amount_is_not_silently_excluded_by_the_attachment() -> None:
    """FR-111's refusal of a known non-positive amount comes first: only positive known amounts
    reach the exclusion, so a zero (or a negative) stays in the frame for the family's own
    refusal, never counted as 'at or below the attachment'."""
    data = pl.DataFrame({"amount": [0.0, -5.0, 50_000.0, 200_000.0], "n": [1.0] * 4})
    kept = require_usable_weights(data, _severity_spec(_excess()), GlmFitError)
    assert kept.data["amount"].to_list() == [0.0, -5.0, 200_000.0]
    assert kept.excluded_at_or_below_attachment == 1


@pytest.mark.req("FR-127")
def test_the_rows_with_more_than_one_claim_are_counted() -> None:
    severity = pl.DataFrame({"amount": [150_000.0, 200_000.0, 300_000.0], "n": [1.0, 2.0, 3.0]})
    assert require_usable_weights(
        severity, _severity_spec(_excess()), GlmFitError
    ).multi_claim_rows == 2
    burning = pl.DataFrame({
        "amount": [300.0, 900.0, 0.0, 800.0], "exposure": [0.5, 1.0, 1.0, 1.0],
        "n": [1.0, 1.0, 0.0, 2.0],
    })
    kept = require_usable_weights(burning, _burning_spec(_excess(500, None, "n")), GlmFitError)
    assert kept.multi_claim_rows == 1
    assert kept.excluded_at_or_below_attachment is None


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "response",
    [ResponseKind.CLAIM_COUNT, ResponseKind.CONVERSION, ResponseKind.RETENTION],
)
def test_excess_on_a_response_it_has_no_meaning_on_is_refused_by_name(
    response: ResponseKind,
) -> None:
    with pytest.raises(GlmFitError) as refused:
        apply_loss_treatment(
            np.array([1.0]), _excess(), GlmFitError, response_kind=response
        )
    assert refused.value.code == "LOSS_TREATMENT_RESPONSE_UNSUPPORTED"
    assert "excess" in str(refused.value)


@pytest.mark.req("FR-127")
def test_a_burning_cost_excess_without_its_claim_count_is_refused_by_name() -> None:
    with pytest.raises(GlmFitError) as refused:
        apply_loss_treatment(
            np.array([1.0]), _excess(), GlmFitError, response_kind=ResponseKind.BURNING_COST,
            exposure=np.array([1.0]),
        )
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_MISSING"


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "bad", [np.nan, np.inf, -1.0, 1.5], ids=["null-or-nan", "infinite", "negative", "fractional"]
)
def test_a_claim_count_that_is_not_a_whole_non_negative_number_is_refused_naming_the_column(
    bad: float,
) -> None:
    """VR-ACT-8 holds a claim count to a non-negative integer; a row failing it is not "a row with
    no claims" (whose excess is 0), it is a row the fit cannot read. The refusal names the column
    and counts the rows, and carries no value."""
    with pytest.raises(GlmFitError) as refused:
        apply_loss_treatment(
            np.array([1.0, 1.0, 1.0]), _excess(500, None, "n_claims"), GlmFitError,
            response_kind=ResponseKind.BURNING_COST,
            claim_count=np.array([1.0, bad, bad]), exposure=np.array([1.0, 1.0, 1.0]),
        )
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"
    message = str(refused.value)
    assert "'n_claims'" in message
    assert "2 row(s)" in message
    assert "1.5" not in message


@pytest.mark.req("FR-127")
def test_a_null_claim_count_in_a_frame_is_refused_not_read_as_no_claims() -> None:
    from pricing_core.modelling.loss_treatment import treated_response

    data = pl.DataFrame(
        {"amount": [1_000.0, 1_000.0], "exposure": [1.0, 1.0], "n": [1, None]}
    )
    with pytest.raises(GlmFitError) as refused:
        treated_response(data, _burning_spec(_excess(500, None, "n")), GlmFitError)
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"


@pytest.mark.req("FR-127")
def test_a_row_the_fit_leaves_out_at_weight_zero_is_not_refused_for_its_claim_count() -> None:
    refusal: GlmFitError | None = None
    out = np.array([])
    try:
        out = apply_loss_treatment(
            np.array([1_000.0, 0.0]), _excess(500, None, "n"), GlmFitError,
            response_kind=ResponseKind.BURNING_COST,
            claim_count=np.array([1.0, np.nan]), exposure=np.array([1.0, 0.0]),
        )
    except GlmFitError as error:
        refusal = error
    assert refusal is None
    assert out[0] == 500.0


@pytest.mark.req("FR-127")
def test_a_frame_without_the_declared_claim_count_column_is_refused_by_name() -> None:
    from pricing_core.modelling.loss_treatment import treated_response

    data = pl.DataFrame({"amount": [1.0], "exposure": [1.0]})
    with pytest.raises(GlmFitError) as refused:
        treated_response(data, _burning_spec(_excess(500, None, "n")), GlmFitError)
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_MISSING"


@pytest.mark.req("FR-127")
def test_the_diagnostics_of_an_excess_fit_read_the_layer_response_and_name_the_treatment() -> None:
    """FR-127 item 7: the A/E, lift and the rest measure the response the fit estimated, over
    the rows it left out and counted. A Gamma log-link fit with a single level matches its
    weighted mean, so the train A/E is exactly 1 only if the diagnostics read the layer."""
    from model_schema import Factor, FactorType
    from pricing_core.modelling import compute_diagnostics, fit_glm

    rng = np.random.default_rng(20261204)
    n = 3_000
    frame = pl.DataFrame({
        "area": ["a", "b"] * (n // 2),
        "amount": rng.gamma(shape=2.0, scale=150_000.0, size=n),
        "n": np.where(np.arange(n) % 9 == 0, 2.0, 1.0),
    })
    train, holdout = frame[: n // 2], frame[n // 2 :]
    treatment = _excess()
    spec = _spec(
        ResponseKind.CLAIM_SEVERITY, treatment, weight=WeightSpec(kind="column", column="n")
    )
    factor = Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1, source_columns=("area",),
        type=FactorType.IDENTITY,
    )
    fit = fit_glm(train, spec, [factor])
    result = compute_diagnostics(fit.result, spec, [factor], train=train, holdout=holdout)
    part = result.universal.train
    left_out = int((train["amount"] <= ATTACHMENT).sum())
    assert left_out > 0
    assert part.rows_excluded_at_or_below_attachment == left_out
    assert part.rows == train.height - left_out
    assert part.rows_with_multiple_claims == fit.result.rows_with_multiple_claims
    assert part.rows_with_multiple_claims is not None
    assert part.rows_with_multiple_claims > 0
    assert part.loss_treatment == treatment
    assert result.universal.holdout.loss_treatment == treatment
    assert part.ae_overall == pytest.approx(1.0, abs=1e-6)


@pytest.mark.req("FR-127")
def test_the_diagnostics_of_a_spliced_fit_count_the_rows_above_the_splice_point() -> None:
    """FR-127 item 2: the partition says how many of its rows lie above the splice point, as the
    fit result does, and names the treatment."""
    from model_schema import Factor, FactorType
    from pricing_core.modelling import compute_diagnostics, fit_glm

    rng = np.random.default_rng(20261204)
    n = 3_000
    frame = pl.DataFrame({
        "area": ["a", "b"] * (n // 2),
        "amount": rng.gamma(shape=2.0, scale=150_000.0, size=n),
        "n": np.ones(n),
    })
    train, holdout = frame[: n // 2], frame[n // 2 :]
    treatment = _spliced(300_000)
    spec = _severity_spec(treatment)
    factor = Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1, source_columns=("area",),
        type=FactorType.IDENTITY,
    )
    fit = fit_glm(train, spec, [factor])
    result = compute_diagnostics(fit.result, spec, [factor], train=train, holdout=holdout)
    above = int((train["amount"] > 300_000).sum())
    assert above > 0
    assert fit.result.rows_excluded_above_splice_point == above
    assert result.universal.train.rows_excluded_above_splice_point == above
    assert result.universal.train.rows == train.height - above
    assert result.universal.holdout.rows_excluded_above_splice_point == int(
        (holdout["amount"] > 300_000).sum()
    )
    assert result.universal.train.loss_treatment == treatment


@pytest.mark.req("FR-127")
def test_a_diagnostics_read_of_a_frame_without_the_claim_count_column_is_a_prediction_refusal() -> (
    None
):
    """The backtest and the fit's diagnostics catch `PredictionError` and keep its code, so the
    refusal of a frame that lacks the column reaches the Job coded rather than as Polars' own
    `ColumnNotFoundError` (which the worker stores as `JOB_HANDLER_FAILED`)."""
    from pricing_core.modelling.diagnostics import _response
    from pricing_core.modelling.predict import PredictionError

    spec = _burning_spec(_excess(500, None, "n"))
    with pytest.raises(PredictionError) as refused:
        _response(pl.DataFrame({"amount": [1.0], "exposure": [1.0]}), spec)
    assert refused.value.code == "LOSS_TREATMENT_CLAIM_COUNT_MISSING"


# -- spliced (slice 4) ------------------------------------------------------------------------


def _spliced(point: int = 500) -> LossTreatment:
    return LossTreatment(
        kind="spliced", attachment_minor=point, excess_model="model:upper@1",
        exceed_model="model:exceed@1", evidence_blob=EVIDENCE,
    )


@pytest.mark.req("FR-127")
def test_a_spliced_lower_part_reads_the_response_as_recorded_on_a_severity_response() -> None:
    """Red by the absence of the behaviour: before this slice the function raises
    `LOSS_TREATMENT_UNIMPLEMENTED` for `spliced` on every response."""
    got = apply_loss_treatment(
        np.array([100.0, 500.0, 900.0]), _spliced(), GlmFitError,
        response_kind=ResponseKind.CLAIM_SEVERITY,
    )
    assert got.tolist() == [100.0, 500.0, 900.0]


@pytest.mark.req("FR-127")
@pytest.mark.parametrize(
    "response",
    [
        ResponseKind.BURNING_COST, ResponseKind.CLAIM_COUNT, ResponseKind.CONVERSION,
        ResponseKind.RETENTION,
    ],
)
def test_a_splice_on_a_response_that_is_not_a_severity_is_refused_by_name(
    response: ResponseKind,
) -> None:
    with pytest.raises(GlmFitError) as refused:
        apply_loss_treatment(np.array([1.0]), _spliced(), GlmFitError, response_kind=response)
    assert refused.value.code == "LOSS_TREATMENT_RESPONSE_UNSUPPORTED"
    assert "spliced" in str(refused.value)


@pytest.mark.req("FR-127")
def test_the_lower_part_of_a_splice_is_fitted_on_the_rows_at_or_below_the_splice_point() -> None:
    """Claims 100, 200, 300, 1000, 2000 (one per row) and a splice point of 500: the lower part
    keeps the first three. A recorded zero is FR-111's, never dropped by the splice."""
    data = pl.DataFrame({
        "amount": [100.0, 200.0, 300.0, 500.0, 1000.0, 2000.0, 0.0], "n": [1.0] * 7,
    })
    kept = require_usable_weights(data, _severity_spec(_spliced()), GlmFitError)
    assert kept.data["amount"].to_list() == [100.0, 200.0, 300.0, 500.0, 0.0]
    assert kept.excluded_at_or_below_attachment is None
    assert kept.excluded_above_splice_point == 2
    assert kept.multi_claim_rows == 0
    assert require_usable_weights(
        data, _severity_spec(_excess()), GlmFitError
    ).excluded_above_splice_point is None


def _three_parts(
    rows: list[tuple[float, float]], point: int = 500
) -> tuple[float, float, float, float]:
    """Fit the three models of a splice over `rows` (average claim, claim count) and return
    (lower, p, excess, combined). The data are laid over two levels of one factor, each holding
    the same rows, so that each fitted model is intercept-only in effect and its mean is the
    sample mean of its part, up to the solver's tolerance."""
    from model_schema import Factor, FactorType
    from pricing_core.modelling import fit_glm

    frame = pl.DataFrame({
        "area": [a for a in ("a", "b") for _ in rows],
        "amount": [s for _ in range(2) for s, _n in rows],
        "n": [n for _ in range(2) for _s, n in rows],
    }).with_columns((pl.col("amount") > point).cast(pl.Float64).alias("exceeds"))
    factor = Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1, source_columns=("area",),
        type=FactorType.IDENTITY,
    )
    weight = WeightSpec(kind="column", column="n")

    def intercept(fit: object) -> float:
        return next(c.estimate for c in fit.result.coefficients if c.term == "intercept")  # type: ignore[attr-defined]

    lower = fit_glm(frame, _severity_spec(_spliced(point)), [factor])
    upper = fit_glm(
        frame,
        _spec(ResponseKind.CLAIM_SEVERITY, _excess(point, None), weight=weight),
        [factor],
    )
    exceed = fit_glm(
        frame,
        _spec(
            ResponseKind.CONVERSION, LossTreatment(kind="none"), weight=weight,
            response_column="exceeds", family="binomial", link="logit",
        ),
        [factor],
    )
    lower_mean = float(np.exp(intercept(lower)))
    excess_mean = float(np.exp(intercept(upper)))
    p = float(1.0 / (1.0 + np.exp(-intercept(exceed))))
    return lower_mean, p, excess_mean, (1 - p) * lower_mean + p * (point + excess_mean)


@pytest.mark.req("FR-127")
def test_the_five_claim_splice_returns_the_true_mean_720() -> None:
    """Claims 100, 200, 300, 1000, 2000, one per row, splice point 500: p = 2/5, lower 200, the
    excess conditional on exceeding 1000, combined (3/5)·200 + (2/5)·(500 + 1000) = 720 = 3600/5.
    The tolerance is the solver's: each fitted mean is the sample mean to about 1e-6 relative
    (glum's default gradient tolerance), so the pins are `rel=1e-5`; the exact figures are the
    hand table's, checked in Fraction arithmetic by the capture's `check_f0b.py`."""
    lower, p, excess, combined = _three_parts([(s, 1.0) for s in (100, 200, 300, 1000, 2000)])
    assert lower == pytest.approx(200.0, rel=1e-5)
    assert p == pytest.approx(2 / 5, rel=1e-5)
    assert excess == pytest.approx(1000.0, rel=1e-5)
    assert combined == pytest.approx(720.0, rel=1e-5)


@pytest.mark.req("FR-127")
def test_the_probability_of_exceeding_is_the_rows_event_weighted_by_its_claim_count() -> None:
    """Reading (A): a row with claims 100 and 1500 (average 800, weight 2) beside a row with one
    claim of 200, splice point 500: p = 2/3, lower 200, excess 300, combined
    (1/3)·200 + (2/3)·800 = 600 = 1800/3. Reading (B), a per-claim event, would give p = 1/3 and a
    combined 400, which this test would not accept. The lower and upper parts are one distinct
    value each here, which glum refuses to fit ("no variation in y"), so their means are those of
    the populations the code selects; p is fitted, and carries the reading."""
    from model_schema import Factor, FactorType
    from pricing_core.modelling import fit_glm
    from pricing_core.modelling.loss_treatment import treated_response

    frame = pl.DataFrame({
        "area": ["a", "a", "b", "b"], "amount": [800.0, 200.0, 800.0, 200.0],
        "n": [2.0, 1.0, 2.0, 1.0],
    }).with_columns((pl.col("amount") > 500).cast(pl.Float64).alias("exceeds"))
    lower_rows = require_usable_weights(frame, _severity_spec(_spliced()), GlmFitError)
    upper_spec = _spec(
        ResponseKind.CLAIM_SEVERITY, _excess(500, None),
        weight=WeightSpec(kind="column", column="n"),
    )
    upper_rows = require_usable_weights(frame, upper_spec, GlmFitError)
    lower = float(np.average(lower_rows.data["amount"], weights=lower_rows.data["n"]))
    excess = float(np.average(
        treated_response(upper_rows.data, upper_spec, GlmFitError), weights=upper_rows.data["n"]
    ))
    factor = Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1, source_columns=("area",),
        type=FactorType.IDENTITY,
    )
    exceed = fit_glm(
        frame,
        _spec(
            ResponseKind.CONVERSION, LossTreatment(kind="none"),
            weight=WeightSpec(kind="column", column="n"), response_column="exceeds",
            family="binomial", link="logit",
        ),
        [factor],
    )
    b0 = next(c.estimate for c in exceed.result.coefficients if c.term == "intercept")
    p = float(1.0 / (1.0 + np.exp(-b0)))
    combined = (1 - p) * lower + p * (500 + excess)
    assert lower == 200.0
    assert excess == 300.0
    assert p == pytest.approx(2 / 3, rel=1e-5)
    assert combined == pytest.approx(600.0, rel=1e-5)
    assert combined != pytest.approx(400.0, rel=1e-2)


#: The worked case of the decision of 2026-12-07 (#1507, 7479725932): a burning cost of 1 600, the
#: amount 800 over an exposure of 0.5, one claim, attachment 1 000. The average claim is 800, so the
#: layer above 1 000 is 0; cut per unit of exposure instead, it would read 600.
WORKED = {"amount": [1_600.0], "exposure": [0.5], "n": [1.0]}


@pytest.mark.req("FR-127")
def test_the_worked_case_with_its_exposure_as_the_weight_cuts_the_average_claim() -> None:
    from pricing_core.modelling.loss_treatment import treated_response

    spec = _burning_spec(_excess(1_000, None, "n"))
    got = treated_response(pl.DataFrame(WORKED), spec, GlmFitError)
    assert got.tolist() == [0.0]


@pytest.mark.req("FR-127")
def test_a_burning_cost_excess_with_no_declared_weight_is_refused_at_the_fit() -> None:
    """The guard behind the spec's own refusal: the fit never takes the exposure as 1 (7479725932).

    The spec is built past its validator, which refuses it first, so that this read is reached."""
    from pricing_core.modelling.loss_treatment import treated_response

    weighted = _burning_spec(_excess(1_000, None, "n"))
    unweighted = weighted.model_copy(update={"weight": WeightSpec()})
    with pytest.raises(GlmFitError) as refused:
        treated_response(pl.DataFrame(WORKED), unweighted, GlmFitError)
    assert refused.value.code == "DECLARED_WEIGHT_INVALID"
    message = str(refused.value)
    assert "weight" in message
    assert "1600" not in message
    assert "1000" not in message


def _capped(cap: int) -> LossTreatment:
    return LossTreatment(kind="capped", cap_minor=cap, restoration_loading=1.0)


@pytest.mark.req("FR-127")
def test_a_capped_burning_cost_reads_no_exposure_so_a_weight_changes_nothing() -> None:
    """Why the worked case cannot arise for `capped`: the cap acts on the response itself
    (`00` §2, "Average claim"), so the declared weight is never read by the treatment."""
    from pricing_core.modelling.loss_treatment import treated_response

    data = pl.DataFrame(WORKED)
    weighted = _burning_spec(_capped(1_000))
    unweighted = _spec(ResponseKind.BURNING_COST, _capped(1_000))
    assert unweighted.weight.kind == "none"
    assert treated_response(data, weighted, GlmFitError).tolist() == [1_000.0]
    assert treated_response(data, unweighted, GlmFitError).tolist() == [1_000.0]


@pytest.mark.req("FR-127")
def test_the_lower_part_of_a_splice_selects_the_same_rows_with_and_without_a_weight() -> None:
    """Why the worked case cannot arise for a splice: `spliced` is a severity treatment only, and
    a severity response is the average claim itself, compared with the splice point unread by
    any exposure."""
    data = pl.DataFrame({"amount": [800.0, 1_600.0, 400.0], "n": [1.0, 1.0, 1.0]})
    splice = LossTreatment(
        kind="spliced", attachment_minor=1_000, excess_model="model:upper@1",
        exceed_model="model:exceed@1", evidence_blob=EVIDENCE,
    )
    weighted = drop_zero_weight_rows(data, _severity_spec(splice))
    unweighted = drop_zero_weight_rows(data, _spec(ResponseKind.CLAIM_SEVERITY, splice))
    assert weighted.keep.tolist() == unweighted.keep.tolist() == [True, False, True]
    assert weighted.excluded_above_splice_point == unweighted.excluded_above_splice_point == 1


#: A burning-cost `excess` frame whose last row has exposure 0 and one claim: a row the fit leaves
#: out at weight 0 (FR-111). Responses are integer amounts over their exposure.
ZERO_EXPOSURE_ROW = {
    "response": [3_000.0, 3_200.0, 0.0], "n": [1.0, 2.0, 1.0], "exposure": [1.0, 0.5, 0.0],
}


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_a_burning_cost_excess_never_divides_a_row_with_exposure_zero() -> None:
    """The maintainer's question on #1507: the layer of a row with exposure 0 is never divided by
    it. The row gives 0 without a 0/0, and every row that is read gives exactly what the same
    inputs give without that row."""
    treatment = _excess(1_000, None, "n")
    row = ZERO_EXPOSURE_ROW
    got = apply_loss_treatment(
        np.array(row["response"]), treatment, GlmFitError,
        response_kind=ResponseKind.BURNING_COST,
        claim_count=np.array(row["n"]), exposure=np.array(row["exposure"]),
    )
    read = apply_loss_treatment(
        np.array(row["response"][:2]), treatment, GlmFitError,
        response_kind=ResponseKind.BURNING_COST,
        claim_count=np.array(row["n"][:2]), exposure=np.array(row["exposure"][:2]),
    )
    assert got[:2].tolist() == read.tolist() == [2_000.0, 0.0]
    assert got[2] == 0.0


def _frame_with_a_zero_exposure_row(seed: int, n: int = 600) -> pl.DataFrame:
    """A burning-cost frame whose first row has exposure 0 and one claim (FR-111's weight 0)."""
    rng = np.random.default_rng(seed)
    exposure = rng.uniform(0.5, 1.5, size=n)
    exposure[0] = 0.0
    claims = rng.integers(0, 3, size=n).astype(np.float64)
    claims[0] = 1.0
    amount = np.where(claims > 0, np.rint(rng.gamma(2.0, 1_500.0, size=n)) * claims, 0.0)
    response = np.where(exposure > 0, amount / np.where(exposure > 0, exposure, 1.0), 0.0)
    return pl.DataFrame({
        "area": ["a", "b"] * (n // 2), "bc": response, "exposure": exposure, "n": claims,
    })


def _area_factor() -> Factor:
    from model_schema import FactorType

    return Factor(
        id=uuid4(), slug="area", dataset_id=uuid4(), version=1, source_columns=("area",),
        type=FactorType.IDENTITY,
    )


def _burning_excess_glm(factor: Factor) -> GlmSpec:
    return _spec(
        ResponseKind.BURNING_COST, _excess(1_000, None, "n"), response_column="bc",
        weight=WeightSpec(kind="column", column="exposure"), factors=(factor.id,),
    )


def _the_zero_exposure_row_is_dropped(data: pl.DataFrame, spec: ModelSpecCommon) -> None:
    """The row with weight 0 is not among the rows the fit reads.

    No finite check on the treated response here (#2081): the frame writes the zero-exposure
    row's response as 0, so that response is finite with or without the filter and such a check
    could not fail. What shows the fit reads only finite rows is the fit itself, run with
    `RuntimeWarning` as an error."""
    kept = require_usable_weights(data, spec, GlmFitError).data
    assert kept.height == data.height - 1
    assert (kept["exposure"] > 0).all()


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_a_glm_excess_fit_over_a_zero_exposure_row_reads_only_finite_rows() -> None:
    from pricing_core.modelling import fit_glm

    factor = _area_factor()
    data = _frame_with_a_zero_exposure_row(1)
    spec = _burning_excess_glm(factor)
    fit = fit_glm(data, spec, [factor])
    assert np.isfinite(fit.result.coefficients[0].estimate)
    _the_zero_exposure_row_is_dropped(data, spec)


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_a_gbm_excess_fit_over_a_zero_exposure_row_reads_only_finite_rows() -> None:
    from model_schema import GbmFunctionRef, GbmSpec
    from pricing_core.modelling import fit_gbm

    factor = _area_factor()
    data = _frame_with_a_zero_exposure_row(2)
    spec = GbmSpec(
        model_type="xgboost", model_family_slug="excess-test", dataset_version_id=uuid4(),
        response_column="bc", response=ResponseKind.BURNING_COST,
        offset=OffsetSpec(kind="none"),
        offset_acknowledgement="a burning cost is already per unit of exposure",
        objective=GbmFunctionRef(kind="builtin", name="reg:tweedie"),
        categorical_handling="native", hyperparameters={"num_boost_round": 5},
        weight=WeightSpec(kind="column", column="exposure"),
        loss_treatment=_excess(1_000, None, "n"), factors=(factor.id,),
    )
    fit_gbm(data, spec, [factor], holdout=_frame_with_a_zero_exposure_row(3))
    _the_zero_exposure_row_is_dropped(data, spec)


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_an_ebm_excess_fit_over_a_zero_exposure_row_reads_only_finite_rows() -> None:
    from model_schema import EbmSpec
    from pricing_core.modelling import fit_ebm

    factor = _area_factor()
    data = _frame_with_a_zero_exposure_row(4)
    spec = EbmSpec(
        model_family_slug="excess-test", dataset_version_id=uuid4(), response_column="bc",
        response=ResponseKind.BURNING_COST, objective="rmse",
        weight=WeightSpec(kind="column", column="exposure"),
        loss_treatment=_excess(1_000, None, "n"), factors=(factor.id,),
    )
    fit_ebm(data, spec, [factor])
    _the_zero_exposure_row_is_dropped(data, spec)


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_the_diagnostics_of_an_excess_fit_over_a_zero_exposure_row_are_finite() -> None:
    from pricing_core.modelling import compute_diagnostics, fit_glm

    factor = _area_factor()
    train, holdout = _frame_with_a_zero_exposure_row(5), _frame_with_a_zero_exposure_row(6)
    spec = _burning_excess_glm(factor)
    fit = fit_glm(train, spec, [factor])
    result = compute_diagnostics(fit.result, spec, [factor], train=train, holdout=holdout)
    for part in (result.universal.train, result.universal.holdout):
        assert part.rows_excluded_zero_weight == 1
        assert np.isfinite(part.ae_overall)


@pytest.mark.req("FR-127")
@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_a_backtest_of_an_excess_fit_over_a_zero_exposure_row_is_finite() -> None:
    from pricing_core.modelling import backtest_model, fit_glm

    factor = _area_factor()
    spec = _burning_excess_glm(factor)
    fit = fit_glm(_frame_with_a_zero_exposure_row(7), spec, [factor])
    summary = backtest_model(
        fit.result, spec, [factor], _frame_with_a_zero_exposure_row(8),
        model_ref="model:excess@1", dataset_version_ref="dataset_version:later@1",
        fitted_on_ref="dataset_version:earlier@1",
    )
    assert summary.partition.rows_excluded_zero_weight == 1
    assert np.isfinite(summary.partition.ae_overall)


#: (claim count, average claim) per boundary case.
_BOUNDARY = {
    "at-the-attachment": (3.0, float(ATTACHMENT)),
    "no-claims-with-an-amount": (0.0, 900_000.0),
    "null-or-nan": (np.nan, 250_000.0),
    "infinite": (np.inf, 250_000.0),
    "negative": (-1.0, 250_000.0),
    "fractional": (1.5, 250_000.0),
}


@pytest.mark.req("FR-127")
@pytest.mark.parametrize("case", list(_BOUNDARY))
def test_the_severity_excess_fit_and_the_shared_cut_on_the_boundary_rows(case: str) -> None:
    """Decided on #1507 (comment 7640949700): the severity `excess` fit keeps its own cut
    (`require_usable_weights`, then `_exclude`, then `_layer` on the response, which is already
    the average claim), and the shared `average_claim_cut` is the burning-cost fit's and the
    reconciliation's. On a row whose average is the attachment, and on a row with no claims and an
    amount, the two agree: neither gives it an excess. On an invalid count they differ, as it
    stands: the severity fit reads the count as its FR-111 weight, refusing a null, non-finite or
    negative one with `DECLARED_WEIGHT_INVALID` and accepting a fractional one; the shared cut
    refuses all four with `LOSS_TREATMENT_CLAIM_COUNT_INVALID`."""
    count, average = _BOUNDARY[case]
    frame = pl.DataFrame({"amount": [average, 250_000.0], "n": [count, 1.0]})
    spec = _severity_spec(_excess())
    severity_refusal: str | None = None
    severity_rows = 0
    severity_layer = np.zeros(0)
    try:
        kept = require_usable_weights(frame, spec, GlmFitError)
        severity_rows = kept.data.height
        severity_layer = apply_loss_treatment(
            kept.data["amount"].to_numpy(), _excess(), GlmFitError,
            response_kind=ResponseKind.CLAIM_SEVERITY,
        )
    except GlmFitError as refused:
        severity_refusal = refused.code
    cut_refusal: str | None = None
    try:
        _, above = average_claim_cut(
            np.array([average * count if np.isfinite(count) else average]), np.array([count]),
            attachment_minor=ATTACHMENT, limit_minor=LIMIT, read=np.array([True]),
            column="n", error=GlmFitError,
        )
    except GlmFitError as refused:
        cut_refusal = refused.code
    if case in {"at-the-attachment", "no-claims-with-an-amount"}:
        # Agreement: the severity fit leaves the row out (at or below the attachment; weight 0),
        # and the shared cut gives it no excess.
        assert severity_refusal is None
        assert severity_rows == 1
        assert cut_refusal is None
        assert above[0] == 0.0
    elif case == "fractional":
        assert severity_refusal is None
        assert severity_rows == 2
        assert severity_layer[0] == 150_000.0  # 250 000 - 100 000, per claim
        assert cut_refusal == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"
    else:
        assert severity_refusal == "DECLARED_WEIGHT_INVALID"
        assert cut_refusal == "LOSS_TREATMENT_CLAIM_COUNT_INVALID"

