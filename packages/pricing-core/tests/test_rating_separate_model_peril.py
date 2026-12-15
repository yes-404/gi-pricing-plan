"""A `separate_model` peril on the rating path: compile and the quote's exposure (FR-189, FR-240).

The excess term is the excess model's rate per unit of exposure times the quote's exposure.
The exposure is read from the quote, from the column the frequency model's `log_column` offset
names (#1507, comment 7643902135). So compile refuses a frequency model with any other offset,
naming `offset`, and an excess model weighted by another column than that one, naming `weight`.
At score the exposure is read before any component model is called. A quote whose exposure is
absent or null is refused with `MODEL_OFFSET_MISSING`, and one that is not finite, not above 0 or a
boolean with the frequency model's own offset code. The message names the peril and the column,
never the value (NFR-499).
"""

from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any

import pytest
from test_rate_table_operations import _factor
from test_rating_compile_bundle import valid_algorithm_payload
from test_rating_glm_model_call import GlmWorld, age_glm
from test_rating_peril_scoring import (
    AD_EXCESS,
    AD_FREQ,
    AD_SEV,
    BOOSTERS,
    COMPONENTS,
    EXPOSURE,
    STRUCTURE,
    WS_BC,
    _bundle,
    _gbm_model_payload,
    _gbm_predict,
    _peril_algorithm,
    _ScoringResolver,
    _separate_algorithm,
    _separate_payloads,
    _separate_resolver,
    _structure_payload,
)

from model_schema import PerilStructure
from model_schema.modelling import Factor, FactorIntent, OffsetSpec
from model_schema.rating import RatingAlgorithm
from model_schema.refs import ArtifactRef
from pricing_core.rating import runtime
from pricing_core.rating.compile import Bundle, ResolvedArtifact, _refuse_loss_treatment_routes
from pricing_core.rating.runtime import (
    MODEL_CALL_ERROR_KEY,
    CompiledBundle,
    load_bundle,
    load_glm_scorers,
)

#: The graph name a quote carries its exposure under, renamed by the `feature_map` to the
#: frequency model's offset column.
POLICY_YEARS = "policy_years"


class _GlmFrequencyResolver(_ScoringResolver):
    """`_separate_resolver`'s artifacts with the `AD` frequency model a real GLM."""

    def __init__(self, glm: GlmWorld, resolver: _ScoringResolver) -> None:
        self._glm = None
        self._payloads = {**resolver._payloads, AD_FREQ: glm.model_payload()}
        self._frequency = glm

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        if str(ref) == AD_FREQ:
            return ResolvedArtifact(
                status="approved", payload=self._payloads[AD_FREQ],
                factors=self._frequency.factors, bandings=self._frequency.bandings,
                groupings=self._frequency.groupings,
            )
        return await super().resolve(ref)


def _frequency_glm() -> GlmWorld:
    return age_glm(offset=OffsetSpec(kind="log_column", column=EXPOSURE))


async def _glm_bundle(exposure_input: str | None = EXPOSURE) -> Bundle:
    resolver = _separate_resolver(algorithm=_separate_algorithm(exposure_input))
    return await _bundle(_GlmFrequencyResolver(_frequency_glm(), resolver))


def _text(exc: BaseException) -> str:
    """A refusal as the handler reports it: its code, where it carries one, then its text."""
    code = getattr(exc, "code", None)
    return f"{code}: {exc}" if code else str(exc)


def _carries(message: str, value: object) -> bool:
    """Whether `message` carries `value`'s text as a token of its own (so `-1` is not found in
    `FR-189`, nor `inf` in `infinite`)."""
    token = re.escape(repr(value) if isinstance(value, float) else str(value))
    return re.search(rf"(?<![\w.-]){token}(?![\w.])", message, re.IGNORECASE) is not None


def _score(
    bundle: Bundle, compiled: CompiledBundle, feature_row: dict[str, Any]
) -> Decimal:
    """`_score_peril_structure` on one feature row, as the handler calls it."""
    step = next(s for s in compiled.algorithm.steps if s.step_id == "s_rp")
    structure = PerilStructure.model_validate(
        bundle.resolved_payloads[str(step.peril_structure_ref)]  # type: ignore[union-attr]
    )
    scorers = load_glm_scorers([compiled.algorithm], bundle.resolved_payloads)
    return runtime._score_peril_structure(
        step,  # type: ignore[arg-type]
        structure, bundle.resolved_payloads, compiled.boosters, scorers, feature_row, {},
    )


_ABSENT = object()

_GLM_CASES = [
    pytest.param(_ABSENT, "MODEL_OFFSET_MISSING", id="absent"),
    pytest.param(None, "MODEL_OFFSET_MISSING", id="null"),
    pytest.param(0, "MODEL_OFFSET_MISSING", id="zero"),
    pytest.param(-1, "MODEL_OFFSET_MISSING", id="negative"),
    pytest.param(math.nan, "MODEL_OFFSET_MISSING", id="nan"),
    pytest.param(math.inf, "MODEL_OFFSET_MISSING", id="inf"),
    pytest.param(-math.inf, "MODEL_OFFSET_MISSING", id="minus-inf"),
    pytest.param(True, "MODEL_OFFSET_MISSING", id="true"),
    pytest.param(False, "MODEL_OFFSET_MISSING", id="false"),
]

_GBM_CASES = [
    # Absent or null is the peril's own read, before the frequency model's: one code on both arms.
    pytest.param(_ABSENT, "MODEL_OFFSET_MISSING", id="absent"),
    pytest.param(None, "MODEL_OFFSET_MISSING", id="null"),
    pytest.param(0, "OFFSET_REQUIRED_FOR_FREQUENCY", id="zero"),
    pytest.param(-1, "OFFSET_REQUIRED_FOR_FREQUENCY", id="negative"),
    pytest.param(math.nan, "OFFSET_REQUIRED_FOR_FREQUENCY", id="nan"),
    pytest.param(True, "OFFSET_REQUIRED_FOR_FREQUENCY", id="true"),
]


def _refused_before_any_prediction(
    monkeypatch: pytest.MonkeyPatch,
    bundle: Bundle,
    value: object,
    code: str,
) -> None:
    calls: list[str] = []
    predict = runtime._predict_model

    def spy(step: Any, ref: str, *rest: Any) -> float:
        calls.append(ref)
        return predict(step, ref, *rest)

    compiled = load_bundle(bundle)
    monkeypatch.setattr(runtime, "_predict_model", spy)
    row: dict[str, Any] = {"age_years": 34}
    if value is not _ABSENT:
        row[EXPOSURE] = value
    with pytest.raises((RuntimeError, ValueError, runtime._ModelCallRefusal)) as caught:
        _score(bundle, compiled, row)
    message = _text(caught.value)
    assert code in message
    assert "AD" in message
    assert EXPOSURE in message
    if value is not _ABSENT and value is not None:
        assert not _carries(message, value)
    assert calls == []  # read before any component model is called


@pytest.mark.req("FR-189", "FR-255", "NFR-499")
@pytest.mark.parametrize(("value", "code"), _GLM_CASES)
async def test_a_glm_frequency_peril_refuses_an_unusable_exposure_before_any_prediction(
    monkeypatch: pytest.MonkeyPatch, value: object, code: str
) -> None:
    """The frequency model is a GLM: its own offset code, `MODEL_OFFSET_MISSING`, for each."""
    _refused_before_any_prediction(monkeypatch, await _glm_bundle(), value, code)


@pytest.mark.req("FR-189", "FR-255", "NFR-499")
@pytest.mark.parametrize(("value", "code"), _GBM_CASES)
async def test_a_gbm_frequency_peril_refuses_an_unusable_exposure_before_any_prediction(
    monkeypatch: pytest.MonkeyPatch, value: object, code: str
) -> None:
    """The frequency model is a GBM: its own offset code, `OFFSET_REQUIRED_FOR_FREQUENCY`, for a
    value it reads; absent or null is `MODEL_OFFSET_MISSING`, as for a GLM (CHANGELOG)."""
    bundle = await _bundle(_separate_resolver())
    _refused_before_any_prediction(monkeypatch, bundle, value, code)


@pytest.mark.req("FR-189", "FR-255")
async def test_a_quote_whose_exposure_is_not_mapped_is_refused_naming_the_peril_and_column(
) -> None:
    """Through the engine: a `feature_map` that does not map the offset column leaves the
    exposure absent, and the `model_call` fails naming the code, the peril and the column."""
    compiled = load_bundle(await _glm_bundle(exposure_input=None))
    out = await compiled.decision.async_evaluate({"driver_age": 34})
    failure = out["result"][MODEL_CALL_ERROR_KEY]
    assert "MODEL_OFFSET_MISSING" in failure
    assert "AD" in failure
    assert EXPOSURE in failure


@pytest.mark.req("FR-189", "FR-188", "FR-222")
async def test_the_exposure_is_read_under_the_name_the_feature_map_gives_it() -> None:
    """The quote carries its exposure as `policy_years`; the `feature_map` renames it to the
    frequency GLM's offset column. The excess term reads the same value the frequency model
    reads: the risk premium is the hand composition of independent predictions."""
    compiled = load_bundle(await _glm_bundle(exposure_input=POLICY_YEARS))
    glm, age, exposure = _frequency_glm(), 34.0, 0.5
    out = await compiled.decision.async_evaluate({"driver_age": 34, POLICY_YEARS: exposure})
    result = out["result"]
    assert MODEL_CALL_ERROR_KEY not in result, result
    frequency = Decimal(repr(glm.predict(driver_age=age, **{EXPOSURE: exposure})))
    severity = Decimal(repr(_gbm_predict(AD_SEV, age)))
    excess_rate = Decimal(repr(_gbm_predict(WS_BC, age)))  # AD_EXCESS carries WS_BC's booster
    ws = Decimal(repr(_gbm_predict(WS_BC, age)))
    expected = frequency * severity + excess_rate * Decimal(repr(exposure)) + ws
    assert result["risk"] == pytest.approx(float(expected), rel=1e-14)


@pytest.mark.req("FR-189", "FR-240")
async def test_compile_compares_the_excess_weight_with_the_offset_column_not_the_graph_name(
) -> None:
    """The excess model weighted by `policy_years`, the graph name the `feature_map` renames to
    the offset column: refused naming `weight`, whatever the `feature_map` says."""
    resolver = _separate_resolver(
        _separate_payloads(excess_weight=POLICY_YEARS),
        algorithm=_separate_algorithm(POLICY_YEARS),
    )
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        await _bundle(_GlmFrequencyResolver(_frequency_glm(), resolver))
    message = str(caught.value)
    assert AD_EXCESS in message
    assert "(weight differs)" in message


@pytest.mark.req("FR-189", "FR-240")
@pytest.mark.parametrize(
    "offset",
    [{"kind": "column", "column": EXPOSURE}, {"kind": "none"}],
    ids=["column", "none"],
)
async def test_compile_refuses_a_gbm_frequency_without_a_log_column_offset(
    offset: dict[str, str],
) -> None:
    resolver = _separate_resolver(_separate_payloads(frequency_offset=offset))
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        await _bundle(resolver)
    message = str(caught.value)
    assert AD_FREQ in message
    assert "(offset differs)" in message


@pytest.mark.req("FR-189", "FR-240")
async def test_a_column_offset_on_another_column_than_the_excess_weight_is_refused_for_offset(
) -> None:
    """A frequency offset of kind `column` on `policy_years`, the excess weighted by the exposure:
    the offset is the cause, so compile names the frequency model and `offset`, as a
    reconciliation does. Only a `log_column` offset names the quote's exposure column, so only
    that one is compared with the excess weight."""
    resolver = _separate_resolver(
        _separate_payloads(frequency_offset={"kind": "column", "column": POLICY_YEARS})
    )
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        await _bundle(resolver)
    message = str(caught.value)
    assert AD_FREQ in message
    assert "(offset differs)" in message
    assert "(weight differs)" not in message


@pytest.mark.req("FR-189", "FR-240")
async def test_compile_reads_the_excess_weight_before_the_severity_cap() -> None:
    """Two causes at once: the excess model weighted by `policy_years`, not the frequency offset's
    column, and a severity cap one minor unit above the attachment. Compile passes the column the
    quote's exposure is read from (`exposure_column_of`), so the weight is compared first and is
    the cause named; with no column the guard would reach the cap first and name `cap_minor`."""
    payloads = _separate_payloads(excess_weight=POLICY_YEARS)
    treatment = payloads[AD_SEV]["spec"]["loss_treatment"]
    treatment["cap_minor"] = treatment["cap_minor"] + 1
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        await _bundle(_separate_resolver(payloads))
    message = str(caught.value)
    assert AD_EXCESS in message
    assert "(weight differs)" in message
    assert "cap_minor" not in message


@pytest.mark.req("FR-189", "FR-240")
async def test_compile_refuses_a_glm_frequency_with_no_offset() -> None:
    resolver = _separate_resolver()
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        await _bundle(_GlmFrequencyResolver(age_glm(), resolver))
    message = str(caught.value)
    assert AD_FREQ in message
    assert "(offset differs)" in message


def _spliced_payload() -> dict[str, Any]:
    """A stored model whose own loss treatment is `spliced` (FR-127 item 2)."""
    payload = _gbm_model_payload(BOOSTERS[AD_SEV])
    payload["spec"] = {
        "response": "claim_severity",
        "loss_treatment": {
            "kind": "spliced", "attachment_minor": 100000,
            "excess_model": "model:ad-upper@1", "exceed_model": "model:ad-exceed@1",
            "evidence_blob": {"sha256": "b" * 64, "bytes": 10, "media_type": "application/json"},
        },
    }
    return payload


@pytest.mark.req("FR-127", "FR-240")
def test_a_spliced_model_pinned_directly_is_still_refused_as_a_direct_pin() -> None:
    """#1507, comments 7643585689 and 7644982978: the rating path prices no `spliced` model
    yet; a direct pin of one keeps its answer, `LOSS_TREATMENT_DIRECT_PIN`."""
    algorithm = RatingAlgorithm.model_validate(valid_algorithm_payload())
    pinned = "model:motor-ad-frequency@7"
    with pytest.raises(ValueError, match="LOSS_TREATMENT_DIRECT_PIN") as caught:
        _refuse_loss_treatment_routes(algorithm, {pinned: _spliced_payload()})
    assert pinned in str(caught.value)


@pytest.mark.req("FR-127", "FR-189", "FR-240")
def test_a_spliced_model_under_a_peril_structure_is_still_refused_naming_its_kind() -> None:
    """The same ruling: a `spliced` severity under a structure keeps its answer,
    `LOSS_TREATMENT_MISMATCH` naming `kind` (no structure treatment states `spliced`)."""
    algorithm = RatingAlgorithm.model_validate(_peril_algorithm())
    payloads: dict[str, Any] = {STRUCTURE: _structure_payload()}
    for ref in (AD_FREQ, WS_BC):
        payloads[ref] = _gbm_model_payload(BOOSTERS[ref])
    payloads[AD_SEV] = _spliced_payload()
    with pytest.raises(ValueError, match="LOSS_TREATMENT_MISMATCH") as caught:
        _refuse_loss_treatment_routes(algorithm, payloads)
    message = str(caught.value)
    assert AD_SEV in message
    assert "(kind differs)" in message


# -- The excess model is a component: every component guard reaches it (FR-240, FR-20) ------


class _ExcessResolver:
    """`_separate_resolver`'s artifacts, with the excess model's status and Factors set."""

    def __init__(
        self,
        resolver: _ScoringResolver,
        *,
        status: str = "approved",
        factors: tuple[Factor, ...] = (),
    ) -> None:
        self._inner, self._status, self._factors = resolver, status, factors

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact:
        resolved = await self._inner.resolve(ref)
        if str(ref) != AD_EXCESS:
            return resolved
        return ResolvedArtifact(
            status=self._status, payload=resolved.payload, factors=self._factors
        )


async def _refused(resolver: Any, code: str) -> str:
    with pytest.raises(ValueError, match=code) as caught:
        await _bundle(resolver)
    message = str(caught.value)
    assert AD_EXCESS in message
    return message


@pytest.mark.req("FR-20", "FR-240")
async def test_an_excess_model_below_approved_is_refused_at_compile() -> None:
    await _refused(_ExcessResolver(_separate_resolver(), status="review"), "PIN_NOT_APPROVED")


@pytest.mark.req("FR-88", "FR-240")
async def test_an_excess_model_over_a_control_factor_is_refused_at_compile() -> None:
    control = _factor("age_years").model_copy(update={"intent": FactorIntent.CONTROL})
    await _refused(
        _ExcessResolver(_separate_resolver(), factors=(control,)),
        "CONTROL_FACTOR_IN_RATEABLE_PATH",
    )


@pytest.mark.req("FR-222", "FR-240")
async def test_an_excess_gbm_over_a_transformed_factor_is_refused_at_compile() -> None:
    banded = age_glm().factors[0]  # a `banding` Factor, slug `age_years`
    await _refused(
        _ExcessResolver(_separate_resolver(), factors=(banded,)),
        "MODEL_CALL_GBM_TRANSFORMED_FACTOR",
    )


@pytest.mark.req("FR-240")
async def test_an_excess_model_input_the_feature_map_misses_is_refused_at_compile() -> None:
    payloads = _separate_payloads()
    payloads[AD_EXCESS]["fit_result"]["feature_order"] = ["vehicle_age"]
    message = await _refused(_separate_resolver(payloads), "MODEL_CALL_FEATURE_MAP_INVALID")
    assert "excess_model" in message
    assert "vehicle_age" in message


@pytest.mark.req("FR-87", "FR-240")
async def test_a_bool_input_fed_to_a_number_only_the_excess_model_reads_is_refused_at_compile(
) -> None:
    """The type check runs on each component model, the excess model included (FR-240): the
    other components read `age_years` as a category, so only the excess model takes it as a
    number, and a `bool` graph input fed to it is refused naming that model."""
    payloads = _separate_payloads()
    for ref in COMPONENTS:
        payloads[ref]["fit_result"]["categorical_maps"] = {"age_years": {"20": 0}}
    algorithm = _separate_algorithm()
    algorithm["input_contract"][0] = {"name": "driver_age", "type": "bool", "nullable": False}
    message = await _refused(
        _separate_resolver(payloads, algorithm=algorithm), "RATING_TYPE_MISMATCH"
    )
    assert "driver_age" in message
    assert "age_years" in message
    assert all(ref not in message for ref in COMPONENTS)


@pytest.mark.req("FR-240", "NFR-491")
async def test_a_bundle_without_its_excess_model_payload_is_refused_at_load() -> None:
    bundle = await _bundle(_separate_resolver())
    kept = {k: v for k, v in bundle.resolved_payloads.items() if k != AD_EXCESS}
    absent = bundle.model_copy(update={"resolved_payloads": kept})
    with pytest.raises(ValueError, match="STORED_ARTIFACT_PAYLOAD_INVALID") as caught:
        load_bundle(absent)
    assert AD_EXCESS in str(caught.value)
