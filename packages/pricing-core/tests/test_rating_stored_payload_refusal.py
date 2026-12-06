"""FR-240, FR-267, NFR-499 (#1716, #2017): a stored payload of a pinned artifact that no longer
validates is refused under one owned code, `STORED_ARTIFACT_PAYLOAD_INVALID`, at every site that
reads one, in the compile path and in the load path alike. One test per site, each driven with a
payload that does not validate and a planted value the refusal must not carry."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_rating_compile_bundle import FakeResolver, _resolver, _version, valid_algorithm_payload
from test_rating_peril_scoring import STRUCTURE, _peril_algorithm

from model_schema.rating import RatingAlgorithm
from pricing_core.rating import compile as compile_module
from pricing_core.rating.compile import (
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
from pricing_core.rating.runtime import inlined_algorithms, load_bundle, step_model_refs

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


_STORED = {"ArtifactRef", "Factor", "RatingAlgorithm", "PerilStructure"}


@pytest.mark.req("FR-240")
def test_no_bare_validation_of_a_stored_payload_is_left_in_the_compile_or_load_path(
) -> None:
    """The census: every `model_validate` of an `ArtifactRef`, `Factor`, `RatingAlgorithm` or
    `PerilStructure` read from a stored payload goes through the one helper. A new bare call is
    a site the helper does not cover, and is listed here until it is."""
    rating = Path(compile_module.__file__).parent
    found: list[str] = []
    for name in ("compile.py", "runtime.py"):
        tree = ast.parse((rating / name).read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "model_validate"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in _STORED
            ):
                found.append(f"{name}:{node.func.value.id}:{node.lineno}")
    # The one call left is the quote-time read of a structure `load_bundle` already validated
    # through `step_model_refs`; it cannot meet a payload that does not validate.
    at_quote_time = [f for f in found if f.startswith("runtime.py:PerilStructure:")]
    bare = [f for f in found if f not in at_quote_time]
    assert len(at_quote_time) == 1
    assert bare == []


def test_the_algorithm_fixture_still_validates() -> None:
    """Guards the sites' fixtures: the refusals above must come from the planted payload."""
    RatingAlgorithm.model_validate(valid_algorithm_payload())
