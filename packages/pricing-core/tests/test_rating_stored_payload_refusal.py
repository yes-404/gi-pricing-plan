"""FR-240, FR-267, NFR-499 (#1716, #2017): a stored payload of a pinned artifact that no longer
validates is refused under one owned code, `STORED_ARTIFACT_PAYLOAD_INVALID`, at every site that
reads one, in the compile path and in the load path alike. One test per site, each driven with a
payload that does not validate and a planted value the refusal must not carry."""

from __future__ import annotations

import ast
import copy
import inspect
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_rating_compile_bundle import FakeResolver, _resolver, _version, valid_algorithm_payload
from test_rating_peril_scoring import STRUCTURE, _peril_algorithm

from model_schema.rating import RatingAlgorithm
from pricing_core.rating import compile as compile_module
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
}


@pytest.mark.req("FR-240", "FR-243", "NFR-499")
@pytest.mark.parametrize("site", sorted(_LOAD_SITES))
async def test_a_stored_bundle_with_a_malformed_carried_payload_is_refused_at_load(
    site: str,
) -> None:
    key, replace = _LOAD_SITES[site]
    _holds(await _refusal(lambda: load_bundle(_tampered(key, replace))), key)


#: Every validating call left in `pricing_core/rating` that does not go through `validated`, by file
#: and receiver, with the reason it is not a stored payload of a pinned artifact at the compile or
#: load paths. A new one fails the census until it is covered or listed here with its reason.
_NOT_COVERED: dict[tuple[str, str], str] = {
    ("runtime.py", "PerilStructure"): "quote-time read of a structure `load_bundle` already "
    "validated through `step_model_refs`",
    ("inline.py", "SubGraph"): "its refusal is the sub-graph depth rule (FR-217), owned as "
    "VALIDATION_FAILED, not a malformed stored payload",
    ("analysis.py", "LadderRung"): "a row of the stored analysis table, not a pinned payload",
    ("analysis.py", "RatingAlgorithm"): "the analysis path, outside compile and load: open "
    "decision recorded on the pull request",
    ("score.py", "ArtifactRef"): "a scoring-log row's reference, not a pinned payload",
}
_VALIDATING = {"model_validate", "model_validate_json", "validate_python", "validate_json"}


def _validating_calls(source: str) -> list[tuple[str, int]]:
    """The receiver name and line of every `<X>.model_validate*` / `<X>.validate_*` call."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _VALIDATING
        ):
            value = node.func.value
            found.append((ast.unparse(value), node.lineno))
    return found


def _uncovered(rating: Path) -> list[str]:
    out = []
    for path in sorted(rating.glob("*.py")):
        if path.name == "stored_payload.py":
            continue
        for receiver, line in _validating_calls(path.read_text()):
            if (path.name, receiver) not in _NOT_COVERED:
                out.append(f"{path.name}:{receiver}:{line}")
    return out


@pytest.mark.req("FR-240")
def test_no_bare_validation_of_a_stored_payload_is_left_in_the_rating_package() -> None:
    """The census: every validating call in `pricing_core/rating`, whatever the receiver, goes
    through the one helper or is listed in `_NOT_COVERED` with its reason."""
    rating = Path(compile_module.__file__).parent
    assert _uncovered(rating) == []
    listed = {
        (p.name, r) for p in rating.glob("*.py") for r, _ in _validating_calls(p.read_text())
    }
    assert set(_NOT_COVERED) <= listed, "an allowlisted site no longer exists: remove its entry"


@pytest.mark.req("FR-240")
def test_a_new_bare_validation_in_the_rating_package_is_found_by_the_census(
    tmp_path: Path,
) -> None:
    """The census fails on a planted call: an alias, a new class and a TypeAdapter, in a file the
    old census never read."""
    rating = Path(compile_module.__file__).parent
    for path in rating.glob("*.py"):
        (tmp_path / path.name).write_text(path.read_text())
    with (tmp_path / "score.py").open("a") as handle:
        handle.write(
            "\n_X = SomeAlias.model_validate(payloads['a'])\n_Y = ADAPTER.validate_python(1)\n"
        )
    assert [f.rsplit(":", 1)[0] for f in _uncovered(tmp_path)] == [
        "score.py:SomeAlias",
        "score.py:ADAPTER",
    ]


def test_the_algorithm_fixture_still_validates() -> None:
    """Guards the sites' fixtures: the refusals above must come from the planted payload."""
    RatingAlgorithm.model_validate(valid_algorithm_payload())
