"""FR-240, FR-267, NFR-499 (#1716, #2017): a stored payload of a pinned artifact that no longer
validates is refused under one owned code, `STORED_ARTIFACT_PAYLOAD_INVALID`, at every site that
reads one, in the compile path and in the load path alike. One test per site, each driven with a
payload that does not validate and a planted value the refusal must not carry."""

from __future__ import annotations

import copy
import inspect
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_rating_compile_bundle import FakeResolver, _resolver, _version, valid_algorithm_payload
from test_rating_peril_scoring import STRUCTURE, _peril_algorithm
from test_rating_score import _compiled, _ctx

from model_schema.rating import RatingAlgorithm, RatingModelCallStep
from model_schema.refs import REF_PATTERN
from pricing_core.rating import compile as compile_module
from pricing_core.rating import runtime
from pricing_core.rating.compile import (
    Bundle,
    ResolvedArtifact,
    _refuse_control_factor_keys,
    _refuse_control_factor_model_calls,
    _refuse_loss_treatment_routes,
    _refuse_unapproved_objectives,
    _resolve_peril_components,
    check_bundle_loss_treatments,
    check_model_call_columns,
    check_model_call_coverage,
    check_model_call_gbm_factors,
    check_rateable_intent,
    compile_bundle,
)
from pricing_core.rating.inline import mounted_fragments
from pricing_core.rating.runtime import (
    _grouping_ancestry,
    _load_boosters,
    _predict_model,
    _rate_table_rows,
    inlined_algorithms,
    load_bundle,
    step_model_refs,
)
from pricing_core.rating.score import score_one
from pricing_core.rating.stored_payload import (
    artifact_name,
    stored_field,
    stored_fit_result,
    stored_payload,
    validated,
)
from pricing_core.safe_error import CodedError

CODE = "STORED_ARTIFACT_PAYLOAD_INVALID"
SENTINEL = "SENTINEL-3f9a"
ALGORITHM = "rating_algorithm:motor-gb@14"
TABLE = "rate_table:motor-expense@3"
MODEL = "model:motor-ad-frequency@7"
FACTOR = "factor:driver-age@1"
BAD_STRUCTURE = {"slug": SENTINEL, "version": 1, "perils": [], "excluded_perils": []}
BAD_ALGORITHM = {"slug": SENTINEL, "steps": SENTINEL}


async def _refusal(call: Callable[[], Any]) -> BaseException:
    """What the call raises, or a marker that it raised nothing; the tests assert on it."""
    try:
        outcome = call()
        if inspect.isawaitable(outcome):
            await outcome
    except BaseException as exc:
        return exc
    return AssertionError("the call raised nothing")


def _holds(refusal: BaseException, artifact: str) -> None:
    text = str(refusal)
    assert text.startswith(f"{CODE}: "), f"{type(refusal).__name__}: {text[:160]}"
    assert artifact in text
    assert SENTINEL not in text


def _peril_algorithm_model() -> RatingAlgorithm:
    return RatingAlgorithm.model_validate(_peril_algorithm())


def _bad_structure_pins() -> dict[str, ResolvedArtifact]:
    return {STRUCTURE: ResolvedArtifact(status="approved", payload=BAD_STRUCTURE)}


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_objective_reference_in_a_pinned_models_spec_is_refused() -> None:
    payloads: dict[str, Any] = {MODEL: {"spec": {"objective": {"kind": "custom", "ref": SENTINEL}}}}
    refusal = await _refusal(
        lambda: _refuse_unapproved_objectives(_version(), payloads, FakeResolver({}))
    )
    _holds(refusal, MODEL)


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_factor_key_reference_in_a_pinned_rate_table_is_refused() -> None:
    payloads: dict[str, Any] = {TABLE: {"keys": [{"name": "age", "factor_ref": SENTINEL}]}}
    refusal = await _refusal(
        lambda: _refuse_control_factor_keys(_version(), payloads, FakeResolver({}))
    )
    _holds(refusal, TABLE)


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_factor_payload_behind_a_rate_table_key_is_refused() -> None:
    payloads: dict[str, Any] = {TABLE: {"keys": [{"name": "age", "factor_ref": FACTOR}]}}
    resolver = FakeResolver({FACTOR: {"slug": SENTINEL}})
    refusal = await _refusal(lambda: _refuse_control_factor_keys(_version(), payloads, resolver))
    _holds(refusal, FACTOR)


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_algorithm_payload_is_refused_at_compile() -> None:
    resolver = FakeResolver({ALGORITHM: BAD_ALGORITHM})
    _holds(await _refusal(lambda: compile_bundle(_version(), resolver)), ALGORITHM)


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_algorithm_payload_is_refused_at_the_rateable_intent_check() -> None:
    resolver = FakeResolver({ALGORITHM: BAD_ALGORITHM})
    _holds(await _refusal(lambda: check_rateable_intent(_version(), resolver)), ALGORITHM)


@pytest.mark.req("FR-240", "FR-243", "NFR-499")
@pytest.mark.parametrize("load", [inlined_algorithms, load_bundle, check_bundle_loss_treatments])
@pytest.mark.parametrize("stored", [BAD_ALGORITHM, None], ids=["malformed", "absent"])
async def test_a_stored_bundle_whose_algorithm_payload_is_malformed_or_absent_is_refused(
    load: Callable[[Any], Any], stored: dict[str, Any] | None
) -> None:
    bundle = await compile_bundle(_version(), _resolver())
    payloads = {k: v for k, v in bundle.resolved_payloads.items() if k != ALGORITHM}
    if stored is not None:
        payloads[ALGORITHM] = stored
    broken = bundle.model_copy(update={"resolved_payloads": payloads})
    _holds(await _refusal(lambda: load(broken)), ALGORITHM)


@pytest.mark.req("FR-240", "NFR-499")
async def test_a_malformed_peril_structure_is_refused_where_its_components_resolve() -> None:
    refusal = await _refusal(
        lambda: _resolve_peril_components(
            compile_module.ArtifactRef.model_validate(STRUCTURE), BAD_STRUCTURE,
            FakeResolver({}), {},
        )
    )
    _holds(refusal, STRUCTURE)


_STRUCTURE_SITES: dict[str, Callable[[RatingAlgorithm], Any]] = {
    "control-factor-model-calls": lambda a: _refuse_control_factor_model_calls(
        a, _bad_structure_pins()
    ),
    "model-call-coverage": lambda a: check_model_call_coverage(a, _bad_structure_pins()),
    "model-call-gbm-factors": lambda a: check_model_call_gbm_factors(a, _bad_structure_pins()),
    "model-call-columns": lambda a: check_model_call_columns(a, _bad_structure_pins()),
    "loss-treatment-routes": lambda a: _refuse_loss_treatment_routes(a, {STRUCTURE: BAD_STRUCTURE}),
    "step-model-refs": lambda a: step_model_refs(
        next(s for s in a.steps if s.step_id == "s_rp"), {STRUCTURE: BAD_STRUCTURE}
    ),
}


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize("site", sorted(_STRUCTURE_SITES))
async def test_a_malformed_pinned_peril_structure_is_refused_at_each_check_that_reads_it(
    site: str,
) -> None:
    algorithm = _peril_algorithm_model()
    _holds(await _refusal(lambda: _STRUCTURE_SITES[site](algorithm)), STRUCTURE)


SUB_GRAPH = "sub_graph:cancel@1"


def _mounted(payloads: dict[str, Any]) -> Any:
    from types import SimpleNamespace

    from model_schema import ArtifactRef

    ref = ArtifactRef.model_validate(SUB_GRAPH)
    algorithm = SimpleNamespace(
        sub_graphs=[SimpleNamespace(ref=ref, mount_point="m", inputs={}, outputs={})]
    )
    return mounted_fragments(algorithm, SimpleNamespace(sub_graphs=[ref]), payloads)  # type: ignore[arg-type]


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize("stored", [{"slug": SENTINEL}, None], ids=["malformed", "absent"])
async def test_a_malformed_or_absent_sub_graph_payload_is_refused(stored: Any) -> None:
    payloads = {} if stored is None else {SUB_GRAPH: stored}
    _holds(await _refusal(lambda: _mounted(payloads)), SUB_GRAPH)


@pytest.mark.req("FR-240", "NFR-499")
async def test_predict_model_called_directly_fails_closed_on_an_absent_payload() -> None:
    """`_predict_model` direct: at quote time a payload that does not validate fails closed (the
    owned code answers at the load, where a stored bundle is checked)."""
    refusal = await _refusal(lambda: _predict_model(None, MODEL, {}, {}, {}, {}, {}))  # type: ignore[arg-type]
    _holds(refusal, MODEL)


_FIXTURE = Path(__file__).parents[3] / "backend/tests/fixtures/stored_bundles/clean.bundle.json"
_CLEAN_BUNDLE = json.loads(_FIXTURE.read_text())


def _carried_key(kind: str) -> str:
    return next(k for k in _CLEAN_BUNDLE["resolved_payloads"] if k.startswith(f"{kind}:"))


def _tampered(key: str, replace: Callable[[dict[str, Any]], Any]) -> Bundle:
    raw = copy.deepcopy(_CLEAN_BUNDLE)
    raw["resolved_payloads"][key] = replace(raw["resolved_payloads"][key])
    return Bundle.model_validate(raw)


_LOAD_SITES: dict[str, tuple[str, Callable[[dict[str, Any]], Any]]] = {
    "carried-factor": (_carried_key("factor"), lambda p: {"slug": SENTINEL}),
    "model-fit-result": (
        _carried_key("model"), lambda p: {**p, "fit_result": {"model_type": "glm", "x": SENTINEL}}
    ),
    "model-spec": (_carried_key("model"), lambda p: {**p, "spec": {"model_type": SENTINEL}}),
    "model-payload-not-an-object": (_carried_key("model"), lambda p: SENTINEL),
    "model-fit-result-a-string": (_carried_key("model"), lambda p: {**p, "fit_result": SENTINEL}),
    "model-fit-result-a-list": (_carried_key("model"), lambda p: {**p, "fit_result": [SENTINEL]}),
    "model-fit-result-null": (_carried_key("model"), lambda p: {**p, "fit_result": None}),
    "model-fit-result-unknown-type": (
        _carried_key("model"),
        lambda p: {**p, "fit_result": {**p["fit_result"], "model_type": SENTINEL}},
    ),
    "model-spec-absent": (
        _carried_key("model"), lambda p: {k: v for k, v in p.items() if k != "spec"}
    ),
    "model-fit-result-absent": (
        _carried_key("model"), lambda p: {k: v for k, v in p.items() if k != "fit_result"}
    ),
}


@pytest.mark.req("FR-240", "FR-243", "NFR-499")
@pytest.mark.parametrize("site", sorted(_LOAD_SITES))
async def test_a_stored_bundle_with_a_malformed_carried_payload_is_refused_at_load(
    site: str,
) -> None:
    key, replace = _LOAD_SITES[site]
    _holds(await _refusal(lambda: load_bundle(_tampered(key, replace))), key)


def test_the_algorithm_fixture_still_validates() -> None:
    """Guards the sites' fixtures: the refusals above must come from the planted payload."""
    RatingAlgorithm.model_validate(valid_algorithm_payload())


@pytest.mark.req("FR-217", "FR-240", "NFR-499")
async def test_a_stored_sub_graph_payload_that_mounts_another_is_the_owned_refusal() -> None:
    """The API refuses to save a nested mount, so a stored payload holding one is corrupt."""
    nested = {SUB_GRAPH: {"sub_graphs": [{"ref": SENTINEL}]}}
    _holds(await _refusal(lambda: _mounted(nested)), SUB_GRAPH)


@pytest.mark.parametrize(
    "payloads",
    [{MODEL: {"fit_result": {"model_type": "xgboost"}}}, {MODEL: SENTINEL}],
    ids=["booster-content-absent", "payload-not-an-object"],
)
@pytest.mark.req("FR-240", "FR-243", "NFR-499")
async def test_a_pinned_gbm_whose_stored_payload_lacks_its_booster_is_refused(
    payloads: dict[str, Any],
) -> None:
    step = RatingModelCallStep.model_construct(
        step_id="s", model_ref=MODEL, peril_structure_ref=None, feature_map={}
    )
    algorithm = SimpleNamespace(steps=[step])
    refusal = await _refusal(lambda: _load_boosters([algorithm], payloads))  # type: ignore[list-item]
    _holds(refusal, MODEL)


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize("payload", [{"keys": []}, {"keys": [], "value": SENTINEL}])
async def test_a_stored_rate_table_payload_without_its_value_column_is_refused(
    payload: dict[str, Any],
) -> None:
    _holds(await _refusal(lambda: _rate_table_rows(payload, artifact=TABLE)), TABLE)


@pytest.mark.req("FR-239", "FR-240", "NFR-499")
@pytest.mark.parametrize(
    "payload", [{"name": SENTINEL}, SENTINEL, None], ids=["fields", "string", "none"]
)
async def test_a_carried_grouping_payload_that_does_not_validate_is_refused_with_the_owned_code(
    payload: Any,
) -> None:
    """The ancestry record is checked at hydrate over every carried `grouping:` payload."""
    key = "grouping:region@1"
    _holds(await _refusal(lambda: _grouping_ancestry([], {key: payload})), key)


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize(
    "refuse",
    [
        lambda: validated(RatingAlgorithm, {}, artifact=SENTINEL),
        lambda: stored_payload({}, SENTINEL),
        lambda: stored_field({}, "x", artifact=SENTINEL),
        lambda: stored_fit_result({SENTINEL: {"fit_result": None}}, SENTINEL),
        lambda: _rate_table_rows({"keys": []}, artifact=SENTINEL),
    ],
    ids=["validated", "stored_payload", "stored_field", "stored_fit_result", "rate-table"],
)
async def test_an_artifact_name_that_is_not_a_reference_is_never_printed(refuse: Any) -> None:
    """The name can come from a stored dictionary key or a stored node's reference string: only
    a well-formed reference is printed, anything else is named as "a stored artifact"."""
    refusal = await _refusal(refuse)
    text = str(refusal)
    assert text.startswith(f"{CODE}: "), f"{type(refusal).__name__}: {text[:160]}"
    assert SENTINEL not in text
    assert "a stored artifact" in text


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize(
    "name",
    ["model:motor-ad-frequency@7", "factor:ab@1", "rating_version:motor-gb@27", "rate_table:t1@1"],
)
def test_a_name_that_is_a_reference_under_the_schema_pattern_is_printed(name: str) -> None:
    assert re.fullmatch(REF_PATTERN, name), "setup: the name is a reference"
    assert artifact_name(name) == name


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize(
    "name",
    ["customer:john-smith@1", "postcode:sw1a1aa@1", "model:john_smith@3", "x:ab@1", "factor:a@1"],
)
def test_a_name_that_is_not_a_reference_under_the_schema_pattern_is_not_printed(name: str) -> None:
    assert not re.fullmatch(REF_PATTERN, name), "setup: the name is not a reference"
    assert artifact_name(name) == "a stored artifact"


@pytest.mark.req("FR-240", "FR-255", "NFR-499")
async def test_a_quote_whose_model_call_meets_the_refusal_is_the_engine_failure_and_is_not_priced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through `score_one` on the GLM bundle of the score tests: the call that scores is the
    control; with the model's predict raising the owned refusal (carrying a planted value), the
    quote is answered as the engine failure `RATING_EVALUATION_FAILED`, names no stored value
    and prices nothing. The owned code answers at the load, not here (FR-240)."""
    compiled = await _compiled(glm=True)
    assert (await score_one(compiled, _ctx())) is not None, "control: the quote scores"

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedError(f"{CODE}: the stored payload of {MODEL} does not validate ({SENTINEL})")

    monkeypatch.setattr(runtime, "_predict_model", refuse)
    refusal = await _refusal(lambda: score_one(compiled, _ctx()))
    text = str(refusal)
    assert text.startswith("RATING_EVALUATION_FAILED: "), f"{type(refusal).__name__}: {text[:160]}"
    assert SENTINEL not in text
