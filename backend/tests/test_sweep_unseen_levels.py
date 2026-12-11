"""The unseen-level sweep (`scripts/sweep-unseen-levels.py`, FR-2143), on a planted reachable
version and a clean one.

The sweep is READ-ONLY and prints version references and counts only. Its core, `sweep(versions,
out)`, takes the version dicts the stored-bundle sweep reads (`{slug, version, status, bundle_hash,
bundle}`), so no database is needed here. The fixtures are the committed stored bundles
(`fixtures/stored_bundles`): the clean one is a GLM over a FULL grid of two IDENTITY operands
(region x yoa), so no pairing of seen levels is missing. The planted ones are that bundle with one
cell's relativity removed (a pairing the fit saw separately and never together), and with an
undeclared IDENTITY factor given fitted relativities.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import pathlib
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "stored_bundles"

_spec = importlib.util.spec_from_file_location(
    "sweep_unseen_levels", ROOT / "scripts" / "sweep-unseen-levels.py"
)
assert _spec is not None
assert _spec.loader is not None
sweep_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_module)

_MODEL = "model:motor-freq-glm@1"
_CROSS = "factor:region_x_yoa@1"
_HASH = "sha256:" + "d" * 64
#: What every NOTREACHABLE line says it does not cover (#1943: the scorer refuses a chain of
#: three models; #1949 is to fix it).
_CAVEAT = "; not checked: an offset chain of three models, #1943"


def _clean() -> dict[str, Any]:
    bundle: dict[str, Any] = json.loads((FIXTURES / "clean.bundle.json").read_text())
    return bundle


def _row(bundle: dict[str, Any] | None, slug: str = "glm", version: int = 1) -> dict[str, Any]:
    return {
        "slug": slug, "version": version, "status": "approved",
        "bundle_hash": None if bundle is None else _HASH, "bundle": bundle,
    }


def _run(versions: list[dict[str, Any]]) -> tuple[int, list[str]]:
    out = io.StringIO()
    rc = sweep_module.sweep(versions, out)
    return rc, out.getvalue().splitlines()


def _without_a_cell() -> dict[str, Any]:
    """The clean bundle with one cell of the cross removed from the fit's relativities."""
    bundle = copy.deepcopy(_clean())
    cells = bundle["resolved_payloads"][_MODEL]["fit_result"]["relativities"]["region_x_yoa"]
    assert len(cells) == 4  # a full 2 x 2 grid, so removing one leaves a pairing never fitted
    bundle["resolved_payloads"][_MODEL]["fit_result"]["relativities"]["region_x_yoa"] = [
        c for c in cells if c["level"] != "A | 2011"
    ]
    return bundle


def _input(bundle: dict[str, Any], name: str) -> dict[str, Any]:
    contract: dict[str, Any] = next(
        c for c in bundle["graph"]["input_contract"] if c["name"] == name
    )
    return contract


@pytest.mark.req("FR-2143")
def test_a_clean_version_exits_zero_and_the_denominators_print_first() -> None:
    rc, lines = _run([_row(_clean())])

    assert rc == 0
    assert lines[:5] == [
        "versions: 1", "with a bundle: 1", "checked: 1", "unreadable: 0", "glm refs read: 1",
    ]
    findings = ("PLAIN ", "INTERACTION", "NULLLEVEL ", "GROUPING ")
    assert not any(line.startswith(findings) for line in lines)


@pytest.mark.req("FR-2143")
def test_a_reachable_version_is_listed_by_reference_and_exits_one() -> None:
    rc, lines = _run([_row(_without_a_cell(), "planted", 3), _row(_clean(), "clean", 2)])

    assert rc == 1
    assert "INTERACTION-LOWERBOUND planted@3 status=approved" in lines
    assert not any("clean@2" in line for line in lines)
    assert any(line.startswith("interaction-unfitted-lower-bound: 1 (a floor") for line in lines)
    # references and counts only: no level value, no hash
    text = "\n".join(lines)
    assert "2011" not in text
    assert "2010" not in text
    assert _HASH not in text


@pytest.mark.req("FR-2143")
def test_an_undeclared_identity_factor_with_relativities_is_listed_as_plain() -> None:
    bundle = copy.deepcopy(_clean())
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["relativities"]["region"] = [
        {"level": "A", "is_base": True}, {"level": "B", "is_base": False},
    ]
    # the input is open: it admits a level the fit has no relativity for
    _set_input(bundle, "region", domain=["A", "B", "C"])
    rc, lines = _run([_row(bundle, "plain", 1)])

    assert rc == 1
    assert "PLAIN plain@1 status=approved" in lines
    assert any(line.startswith("NOTEXAMINED-CONTRACT 1 (") for line in lines)


@pytest.mark.req("FR-2143")
def test_a_declared_map_to_base_is_not_a_finding() -> None:
    bundle = _without_a_cell()
    bundle["resolved_payloads"][_CROSS]["unseen_level_behaviour"] = "map_to_base"
    rc, lines = _run([_row(bundle)])

    assert rc == 0
    assert not any(line.startswith("INTERACTION") for line in lines)


@pytest.mark.req("FR-2143")
def test_an_unreadable_bundle_exits_two_and_wins_over_a_reachable_one() -> None:
    rc, lines = _run(
        [_row({"not": "a bundle"}, "broken", 1), _row(_without_a_cell(), "planted", 3)]
    )

    assert rc == 2
    assert "UNREADABLE broken@1 status=approved (bundle-unparseable)" in lines
    assert "checked: 1" in lines  # M minus unreadable


@pytest.mark.req("FR-2143")
def test_a_numeric_looking_label_on_an_identity_factor_is_counted_as_not_examined() -> None:
    bundle = copy.deepcopy(_clean())
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["coefficients"].append(
        {"term": "yoa[9z]", "estimate": 0.3, "std_error": 0.1, "z": 3.0, "p_value": 0.01,
         "ci_95": [0.1, 0.5]}
    )
    _, lines = _run([_row(bundle, "numeric", 1), _row(_clean(), "clean", 2)])

    # (the planted term has no relativities entry, so this version is also NORELATIVITIES: the
    # not-examined class is listed beside it, never instead of it and never omitted)
    assert "NOTEXAMINED-NUMERIC-TERMS numeric@1 status=approved" in lines
    assert not any("clean@2" in line for line in lines)
    assert any(line.startswith("NOTEXAMINED-NUMERIC-TERMS 1 (versions with") for line in lines)
    assert "9z" not in "\n".join(lines)  # references and counts only: never the label


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize(
    "label", ["3", "3.0", "007", "1.50", "-.5", "+.5", "nan", "inf", "-inf", " 1 ", "3+", "25-39"]
)
def test_every_identity_label_that_parses_as_a_number_is_counted_as_not_examined(
    label: str,
) -> None:
    """A label that parses as a number is listed as well: whether a numeric input can produce it
    depends on the input's type (`3` from an int, `3.0` from a float), which the sweep does not
    classify. The count is a floor on what was examined, never the label itself, never an exit."""
    bundle = copy.deepcopy(_clean())
    bundle["resolved_payloads"][_MODEL]["fit_result"]["coefficients"].append(
        {"term": f"yoa[{label}]", "estimate": 0.3, "std_error": 0.1, "z": 3.0, "p_value": 0.01,
         "ci_95": [0.1, 0.5]}
    )
    rc, lines = _run([_row(bundle, "numeric", 1), _row(_clean(), "clean", 2)])

    assert "NOTEXAMINED-NUMERIC-TERMS numeric@1 status=approved" in lines
    assert not any("clean@2" in line for line in lines)
    assert any(line.startswith("NOTEXAMINED-NUMERIC-TERMS 1 (versions with") for line in lines)
    assert any("a FLOOR on what the sweep examined, not a count of faults" in ln for ln in lines)
    assert f"[{label}]" not in "\n".join(lines)  # references and counts only: never the label
    # the NOTEXAMINED line never decides the exit code: this version is reachable only through
    # the classes the planted term also triggers (no relativities entry), never through it
    assert rc == 1
    only_not_examined = [ln for ln in lines if ln.startswith("NOTEXAMINED-NUMERIC-TERMS numeric")]
    assert only_not_examined == ["NOTEXAMINED-NUMERIC-TERMS numeric@1 status=approved"]


@pytest.mark.req("FR-2143")
def test_an_internal_failure_exits_seventy_with_the_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An uncaught exception would exit 1, the code for "a version is reachable". It exits 70, and
    prints the exception's TYPE only: its text may carry a value."""

    def planted(*args: object, **kwargs: object) -> list[dict[str, Any]]:
        raise RuntimeError("SENTINEL-sweep-9d1e")

    monkeypatch.setattr(sweep_module, "_read_versions", planted)

    assert sweep_module._main(["--dsn", "unused"]) == 70
    captured = capsys.readouterr()
    assert captured.err.strip() == "internal error: RuntimeError"
    assert "SENTINEL-sweep-9d1e" not in captured.out + captured.err


@pytest.mark.req("FR-2143")
def test_a_usage_error_exits_sixty_four_not_argparses_two() -> None:
    assert sweep_module._main(["--no-such-option"]) == 64


def _with_a_gbm(bundle: dict[str, Any]) -> dict[str, Any]:
    """`bundle` also pinning a GBM, stored as a compile stores it: the `Model` dump's `fit_result`
    plus `booster_content`, the booster's own text carried inside the payload."""
    from model_schema import GbmFitResult

    fit_result: dict[str, Any] = {
        "model_type": "xgboost",
        "booster_blob": {"sha256": "a" * 64, "bytes": 2, "media_type": "application/json"},
        "booster_format": "xgboost_json",
        "feature_order": ["age_years"],
        "feature_dtypes": {},
        "categorical_maps": {},
        "monotone_constraints": [],
        "base_margin": {"kind": "none"},
        "best_iteration": 3,
        "inverse_link": None,
        "rows": 5,
        "fit_seconds": 0.01,
        "library_versions": {},
        "dropped_eval_metrics": [],
    }
    GbmFitResult.model_validate(fit_result)  # the stored shape is model-schema's own
    with_gbm = copy.deepcopy(bundle)
    with_gbm["resolved_payloads"]["model:gbm-challenger@1"] = {
        "fit_result": {**fit_result, "booster_content": "{}"}
    }
    return with_gbm


@pytest.mark.req("FR-2143")
def test_a_bundle_that_also_pins_a_gbm_is_examined_on_its_glm_not_unreadable() -> None:
    """A GBM payload carries a bundle-only field (`booster_content`) that its fit-result schema
    forbids. A version pinning one is examined on its GLM; the GBM is not validated as a GLM."""
    rc, lines = _run([_row(_with_a_gbm(_clean()), "wf699", 1), _row(_clean(), "clean", 2)])

    assert not any(line.startswith("UNREADABLE") for line in lines)
    assert "checked: 2" in lines
    assert "unreadable: 0" in lines
    assert "glm refs read: 2" in lines
    assert rc != 2


@pytest.mark.req("FR-2143")
def test_a_version_pinning_another_family_is_counted_with_the_family_named() -> None:
    rc, lines = _run([_row(_with_a_gbm(_clean()), "wf699", 1), _row(_clean(), "clean", 2)])

    other = [ln for ln in lines if ln.startswith("not-examined-other-family:")]
    assert len(other) == 1
    assert other[0].startswith("not-examined-other-family: 1 (families: xgboost;")
    assert not any("wf699@1" in ln and not ln.startswith("not-examined") for ln in lines)
    assert rc == 0  # a non-GLM model is never a finding


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize(
    ("reason", "plant"),
    [
        ("no-model-type", lambda fit: fit.pop("model_type")),
        ("unknown-model-type", lambda fit: fit.update(model_type="SENTINEL-family-3b7c")),
    ],
)
def test_a_model_payload_with_no_or_an_unknown_model_type_is_unreadable_by_reason(
    reason: str, plant: Any
) -> None:
    bundle = copy.deepcopy(_clean())
    plant(bundle["resolved_payloads"][_MODEL]["fit_result"])

    rc, lines = _run([_row(bundle, "glm", 1)])

    assert f"UNREADABLE glm@1 status=approved ({reason})" in lines
    assert rc == 2
    assert "SENTINEL-family-3b7c" not in "\n".join(lines)  # a reason word, never a value


@pytest.mark.req("FR-2143")
def test_a_model_payload_with_no_fit_result_is_unreadable_by_reason() -> None:
    """A pinned model with no `fit_result` cannot be classified: its version is UNREADABLE, never
    read as having no GLM."""
    bundle = copy.deepcopy(_clean())
    bundle["resolved_payloads"][_MODEL].pop("fit_result")

    rc, lines = _run([_row(bundle, "nofit", 1)])

    assert "UNREADABLE nofit@1 status=approved (no-fit-result)" in lines
    assert "checked: 0" in lines
    assert rc == 2


@pytest.mark.req("FR-2143")
def test_a_glm_payload_that_does_not_validate_is_unreadable_by_its_exception_type_only() -> None:
    bundle = copy.deepcopy(_clean())
    bundle["resolved_payloads"][_MODEL]["fit_result"]["coefficients"][0]["estimate"] = (
        "SENTINEL-sweep-4f2a"
    )

    rc, lines = _run([_row(bundle, "glm", 1)])

    assert "UNREADABLE glm@1 status=approved (ValidationError)" in lines
    assert rc == 2
    assert "SENTINEL-sweep-4f2a" not in "\n".join(lines)  # the type, never the exception's text


@pytest.mark.req("FR-2143")
def test_an_empty_corpus_exits_three_never_zero() -> None:
    rc_none, lines_none = _run([])
    rc_uncompiled, _ = _run([_row(None, "draft", 1)])

    assert rc_none == rc_uncompiled == 3
    assert lines_none[:3] == ["versions: 0", "with a bundle: 0", "checked: 0"]


# --- FR-2143: an undeclared identity Factor no quote can bring an unseen level to -------------

_SECOND = "model:motor-sev-glm@1"


def _region_fitted(bundle: dict[str, Any], model: str, levels: list[str]) -> None:
    fit = bundle["resolved_payloads"][model]["fit_result"]
    fit["relativities"]["region"] = [
        {"level": level, "is_base": i == 0, "relativity": 1.0, "estimate": 0.0, "exposure": 1.0}
        for i, level in enumerate(levels)
    ]


def _algorithm(bundle: dict[str, Any]) -> dict[str, Any]:
    stored: dict[str, Any] = bundle["resolved_payloads"][bundle["algorithm_ref"]]
    return stored


def _set_input(bundle: dict[str, Any], name: str, **changes: Any) -> None:
    """Change one input-contract entry in the graph and in the stored algorithm, which the real
    scorer reads: the two stay one statement."""
    for contract in (bundle["graph"]["input_contract"], _algorithm(bundle)["input_contract"]):
        next(entry for entry in contract if entry["name"] == name).update(changes)


def _main_effects() -> dict[str, Any]:
    """The clean bundle refitted as one main effect, region on A, B, with no cross and no yoa term:
    a bundle the real scorer scores, and one whose region is closed-input."""
    bundle = copy.deepcopy(_clean())
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    template = fit["coefficients"][1]
    fit["coefficients"] = [fit["coefficients"][0], {**template, "term": "region[B]"}]
    del fit["relativities"]["region_x_yoa"]
    _region_fitted(bundle, _MODEL, ["A", "B"])
    spec = bundle["resolved_payloads"][_MODEL]["spec"]
    region = bundle["resolved_payloads"]["factor:region@1"]["id"]
    spec["factors"] = [region]
    return bundle


def _closed() -> dict[str, Any]:
    """Region undeclared and fitted on A, B, the input's own domain, as a main effect."""
    return _main_effects()


def _with_second_model(bundle: dict[str, Any], levels: list[str]) -> None:
    """A second GLM payload, a copy of the first fitted on levels, and a second model_call."""
    payloads = bundle["resolved_payloads"]
    payloads[_SECOND] = copy.deepcopy(payloads[_MODEL])
    _region_fitted(bundle, _SECOND, levels)
    nodes = bundle["graph"]["nodes"]
    nodes["s_risk2"] = {**nodes["s_risk"], "model_ref": _SECOND, "produces": ["risk2"]}


@pytest.mark.req("FR-2143")
def test_a_factor_fed_only_by_a_closed_enum_over_its_levels_is_not_reachable() -> None:
    rc, lines = _run([_row(_closed(), "closed", 1)])

    assert rc == 0
    assert f"NOTREACHABLE closed@1 status=approved (closed-input{_CAVEAT})" in lines
    assert "not-reachable: 1" in lines
    assert "plain: 0" in lines
    assert any(line.startswith("NOTEXAMINED-CONTRACT 0 (") for line in lines)
    assert not any(line.startswith("PLAIN ") for line in lines)


@pytest.mark.req("FR-2143")
def test_an_open_input_keeps_the_factor_plain() -> None:
    bundle = _closed()
    _set_input(bundle, "region", domain=["A", "B", "C"])
    rc, lines = _run([_row(bundle, "open", 1)])

    assert rc == 1
    assert "PLAIN open@1 status=approved" in lines
    assert "not-reachable: 0" in lines


@pytest.mark.req("FR-2143")
def test_the_closed_check_is_made_per_glm_a_second_fit_lacking_a_level_stays_plain() -> None:
    bundle = _closed()
    _with_second_model(bundle, ["A"])  # the second fit never saw B, which the input admits
    rc, lines = _run([_row(bundle, "severity", 1)])

    assert rc == 1
    assert "PLAIN severity@1 status=approved" in lines
    assert "not-reachable: 0" in lines


@pytest.mark.req("FR-2143")
def test_two_fits_each_over_the_whole_domain_are_not_reachable() -> None:
    bundle = _closed()
    _with_second_model(bundle, ["A", "B"])
    rc, lines = _run([_row(bundle, "both", 1)])

    assert rc == 0
    assert f"NOTREACHABLE both@1 status=approved (closed-input{_CAVEAT})" in lines


def _structured(second_levels: list[str]) -> dict[str, Any]:
    """The closed bundle whose one model_call scores through a Peril Structure of two GLMs."""
    from model_schema import (
        ArtifactRef,
        LargeLossKind,
        LargeLossTreatment,
        PerilComponent,
        PerilMethod,
        PerilStructure,
    )

    bundle = _closed()
    _with_second_model(bundle, second_levels)
    nodes = bundle["graph"]["nodes"]
    del nodes["s_risk2"]
    structure = PerilStructure(
        id=UUID("11111111-1111-4111-8111-111111111111"),
        slug="motor-perils",
        version=1,
        perils=(
            PerilComponent(
                peril="AD",
                method=PerilMethod.FREQUENCY_SEVERITY,
                frequency_model=ArtifactRef.model_validate(_MODEL),
                severity_model=ArtifactRef.model_validate(_SECOND),
                large_loss=LargeLossTreatment(kind=LargeLossKind.NONE),
            ),
        ),
        created_at=datetime(2026, 10, 1, tzinfo=UTC),
    )
    bundle["resolved_payloads"]["peril_structure:motor-perils@1"] = structure.model_dump(
        mode="json"
    )
    nodes["s_risk"]["model_ref"] = None
    nodes["s_risk"]["peril_structure_ref"] = "peril_structure:motor-perils@1"
    return bundle


@pytest.mark.req("FR-2143")
def test_a_factor_scored_through_a_peril_structure_is_judged_on_every_component() -> None:
    rc, lines = _run([_row(_structured(["A", "B"]), "perils", 1)])
    assert rc == 0
    assert f"NOTREACHABLE perils@1 status=approved (closed-input{_CAVEAT})" in lines

    rc, lines = _run([_row(_structured(["A"]), "perils", 2)])
    assert rc == 1
    assert "PLAIN perils@2 status=approved" in lines


@pytest.mark.req("FR-2143")
def test_a_value_from_a_step_a_nullable_input_or_an_approximation_stays_plain() -> None:
    from_a_step = _closed()
    nodes = from_a_step["graph"]["nodes"]
    nodes["s_derived"] = {**nodes["s_region"], "type": "expression", "produces": ["derived"]}
    nodes["s_risk"]["feature_map"]["derived"] = "region"
    del nodes["s_risk"]["feature_map"]["region"]

    nullable = _closed()
    _set_input(nullable, "region", nullable=True)

    approximate = _closed()
    approximate["graph"]["nodes"]["s_risk"]["mode"] = "approximation"

    for index, bundle in enumerate((from_a_step, nullable, approximate)):
        rc, lines = _run([_row(bundle, "case", index)])
        assert rc == 1, index
        assert f"PLAIN case@{index} status=approved" in lines


@pytest.mark.req("FR-2143")
def test_a_version_with_one_closed_and_one_open_factor_stays_plain() -> None:
    bundle = _closed()
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["relativities"]["yoa"] = [{"level": "2010", "is_base": True}]  # the input admits 2011 too
    yoa = bundle["resolved_payloads"]["factor:yoa@1"]["id"]
    bundle["resolved_payloads"][_MODEL]["spec"]["factors"].append(yoa)
    rc, lines = _run([_row(bundle, "mixed", 1)])

    assert rc == 1
    assert "PLAIN mixed@1 status=approved" in lines
    assert "not-reachable: 0" in lines


@pytest.mark.req("FR-2143")
def test_a_glm_no_model_call_scores_is_not_reachable_whatever_the_input_admits() -> None:
    bundle = _closed()
    _input(bundle, "region")["domain"] = ["A", "B", "C"]  # open, yet nothing scores the first fit
    _with_second_model(bundle, ["A", "B", "C"])
    nodes = bundle["graph"]["nodes"]
    nodes["s_risk"]["model_ref"] = _SECOND  # the only model_call now scores the second GLM
    del nodes["s_risk2"]
    rc, lines = _run([_row(bundle, "unscored", 1)])

    assert rc == 0
    assert f"NOTREACHABLE unscored@1 status=approved (closed-input,not-scored{_CAVEAT})" in lines


@pytest.mark.req("FR-2143")
def test_an_input_read_with_a_default_or_a_second_producer_stays_plain() -> None:
    with_a_default = _closed()
    with_a_default["graph"]["nodes"]["s_region"]["on_missing"] = "default"

    with_a_second_producer = _closed()
    nodes = with_a_second_producer["graph"]["nodes"]
    nodes["s_region_again"] = {**nodes["s_region"], "type": "expression", "produces": ["region"]}

    for index, bundle in enumerate((with_a_default, with_a_second_producer)):
        rc, lines = _run([_row(bundle, "case", index)])
        assert rc == 1, index
        assert f"PLAIN case@{index} status=approved" in lines


@pytest.mark.req("FR-2143")
def test_a_second_model_call_scoring_the_glm_from_an_open_input_keeps_it_plain() -> None:
    """Every model_call that scores the GLM must feed the Factor from a closed input (FR-2143): a
    second call to the same GLM, fed from an open input, makes the Factor reachable."""
    bundle = _closed()
    graph = bundle["graph"]
    for contract in (graph["input_contract"], _algorithm(bundle)["input_contract"]):
        contract.append({**_input(bundle, "region"), "name": "region2", "domain": ["A", "B", "C"]})
    nodes = graph["nodes"]
    nodes["s_region2"] = {
        **nodes["s_region"], "input_name": "region2", "label": "region2", "produces": ["region2"],
    }
    nodes["s_risk_again"] = {
        **nodes["s_risk"],
        "consumes": ["region2"],
        "feature_map": {**nodes["s_risk"]["feature_map"], "region": "region2"},
        "produces": ["risk_again"],
    }
    rc, lines = _run([_row(bundle, "two-calls", 1)])

    assert rc == 1
    assert "PLAIN two-calls@1 status=approved" in lines, lines
    assert "not-reachable: 0" in lines


@pytest.mark.req("FR-2143")
def test_a_model_call_in_a_purpose_graph_is_judged_with_the_base_graphs() -> None:
    """The base graph's call reads a closed input; a purpose graph's call to the same GLM reads an
    open one (it reads the input with a default): the version stays PLAIN."""
    bundle = _closed()
    purpose = copy.deepcopy(bundle["graph"])
    purpose["nodes"]["s_region"]["on_missing"] = "default"  # the purpose graph reads it openly
    bundle["purpose_graphs"] = {"cancellation": purpose}
    rc, lines = _run([_row(bundle, "purposed", 1)])

    assert rc == 1
    assert "PLAIN purposed@1 status=approved" in lines, lines

    closed_everywhere = _closed()
    closed_everywhere["purpose_graphs"] = {
        "cancellation": copy.deepcopy(closed_everywhere["graph"])
    }
    rc, lines = _run([_row(closed_everywhere, "purposed", 2)])

    assert rc == 0
    assert f"NOTREACHABLE purposed@2 status=approved (closed-input{_CAVEAT})" in lines, lines


# --- #1906: the two bundles a review found listed NOTREACHABLE while a quote was refused --------


def _her_offset(offset_levels: list[str]) -> dict[str, Any]:
    """Region fitted A, B, C with the input's domain A, B, C, as a main effect, and a second GLM
    fitted on offset_levels as the first's offset model (spec.offset)."""
    bundle = _main_effects()
    _region_fitted(bundle, _MODEL, ["A", "B", "C"])
    _set_input(bundle, "region", domain=["A", "B", "C"])
    payloads = bundle["resolved_payloads"]
    payloads[_SECOND] = copy.deepcopy(payloads[_MODEL])
    _region_fitted(bundle, _SECOND, offset_levels)
    payloads[_MODEL]["spec"]["offset"] = {
        "kind": "model", "column": None, "offset_model_ref": _SECOND,
    }
    return bundle


def _her_interaction() -> dict[str, Any]:
    """The clean bundle, cross included: region fitted A, B, C with the input's domain A, B, C,
    and the cross left with its four cells, none for C."""
    bundle = copy.deepcopy(_clean())
    _region_fitted(bundle, _MODEL, ["A", "B", "C"])
    _set_input(bundle, "region", domain=["A", "B", "C"])
    return bundle


@pytest.mark.req("FR-2143")
def test_an_offset_glm_fitted_on_fewer_levels_keeps_the_version_plain() -> None:
    rc, lines = _run([_row(_her_offset(["A", "B"]), "offset", 1)])

    assert "PLAIN offset@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_an_offset_glm_over_the_whole_domain_is_scored_not_unscored() -> None:
    rc, lines = _run([_row(_her_offset(["A", "B", "C"]), "offset", 1)])

    assert f"NOTREACHABLE offset@1 status=approved (closed-input{_CAVEAT})" in lines, lines
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_the_sweep_follows_an_offset_chain_to_classify_it_and_says_nothing_of_pricing_it() -> None:
    """The sweep follows a chain of offset models to its end to decide which GLMs are scored. It
    does not say the scorer prices the chain: `test_a_chain_two_deep_is_refused_by_the_scorer`."""
    bundle = _her_offset(["A", "B", "C"])
    payloads = bundle["resolved_payloads"]
    third = "model:motor-third-glm@1"
    payloads[third] = copy.deepcopy(payloads[_SECOND])
    _region_fitted(bundle, third, ["A", "B"])
    payloads[_SECOND]["spec"]["offset"] = {
        "kind": "model", "column": None, "offset_model_ref": third,
    }
    rc, lines = _run([_row(bundle, "chain", 1)])

    assert "PLAIN chain@1 status=approved" in lines, lines
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_a_factor_an_interaction_takes_as_an_operand_is_never_closed_input() -> None:
    rc, lines = _run([_row(_her_interaction(), "ix", 1)])

    assert "PLAIN ix@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_an_interaction_outside_the_glms_factors_leaves_the_operand_closed() -> None:
    bundle = _an_interaction_outside_the_factors()
    rc, lines = _run([_row(bundle, "ix", 2)])

    assert f"NOTREACHABLE ix@2 status=approved (closed-input{_CAVEAT})" in lines, lines
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_a_version_with_a_reachable_class_is_not_also_listed_notreachable() -> None:
    bundle = _closed()  # region is closed; a ghost level indicator has no relativities entry
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["coefficients"].append({**fit["coefficients"][1], "term": "ghost[x]"})
    rc, lines = _run([_row(bundle, "both", 1)])

    assert "NORELATIVITIES both@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert "not-reachable: 0" in lines
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_a_version_carrying_a_not_examined_line_is_not_listed_notreachable() -> None:
    bundle = _closed()
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["coefficients"].append({**fit["coefficients"][1], "term": "region[3.0]"})
    rc, lines = _run([_row(bundle, "numeric", 1)])

    assert any(line.startswith("NOTEXAMINED-NUMERIC-TERMS numeric@1") for line in lines), lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_a_closed_version_pinning_a_model_of_another_family_is_not_listed_notreachable() -> None:
    """FR-2143: NOTREACHABLE needs no line the sweep did not examine; the other-family line is
    one (it keeps FR-131's refusal), so the version is counted there and not listed."""
    rc, lines = _run([_row(_with_a_gbm(_closed()), "gbm_plus_closed", 1)])

    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert "not-reachable: 0" in lines
    other = "not-examined-other-family: 1 (families: xgboost;"
    assert any(line.startswith(other) for line in lines)
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_the_sweep_reads_the_input_contract_the_runtime_validates_not_the_graphs_copy() -> None:
    """The runtime validates inputs against the inlined algorithm's contract. A graph whose copy
    says [A, B] while the algorithm admits C is refused at C by the scorer: it stays PLAIN."""
    bundle = _closed()
    _algorithm(bundle)["input_contract"][0]["domain"] = ["A", "B", "C"]
    assert _input(bundle, "region")["domain"] == ["A", "B"]
    rc, lines = _run([_row(bundle, "split", 1)])

    assert "PLAIN split@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_a_string_input_carrying_a_domain_is_not_closed() -> None:
    """Only an enum input has its domain enforced; a string with a domain list accepts any
    string, so it can bring a level the fit lacks."""
    bundle = _closed()
    _set_input(bundle, "region", type="string")
    rc, lines = _run([_row(bundle, "stringy", 1)])

    assert "PLAIN stringy@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines)
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_an_unbanded_expression_factor_with_relativities_is_plain() -> None:
    bundle = _closed()
    factor = bundle["resolved_payloads"]["factor:region@1"]
    factor["type"] = "expression"
    factor["expression"] = "region"
    rc, lines = _run([_row(bundle, "expr", 1)])

    assert "PLAIN expr@1 status=approved" in lines, lines
    assert rc == 1


# --- the second, differently built check: the real scorer, never the classifier ---------------


def _quote_combinations(bundle: dict[str, Any]) -> list[dict[str, object]]:
    """Every combination of the declared domains of the bundle's enum inputs (the contract's own,
    all of them, not only the ones the classifier called closed); another input is held at a
    valid value. Never a sample."""
    contract = bundle["graph"]["input_contract"]
    fixed: dict[str, object] = {
        entry["name"]: 1 for entry in contract if entry["type"] not in ("enum",)
    }
    enums = [(entry["name"], entry["domain"]) for entry in contract if entry["type"] == "enum"]
    combos: list[dict[str, object]] = [dict(fixed)]
    for name, domain in enums:
        combos = [{**combo, name: level} for combo in combos for level in domain]
    return combos


def _refusals(bundle: dict[str, Any]) -> list[str]:
    """Score every combination through the runtime's own loader and entry; the refusals' codes."""
    import asyncio

    from model_schema import ArtifactRef
    from model_schema.scoring import QuoteContext, QuoteContextOptions
    from pricing_core.rating.compile import Bundle
    from pricing_core.rating.runtime import load_bundle
    from pricing_core.rating.score import score_one

    compiled = load_bundle(Bundle.model_validate(bundle))
    reference = ArtifactRef(type="rating_version", slug="probe-rv", version=1)

    async def score_all() -> list[str]:
        refused: list[str] = []
        for combo in _quote_combinations(bundle):
            context = QuoteContext(
                purpose="new_business",
                quoted_at=datetime(2026, 11, 1, tzinfo=UTC),
                effective_date=date(2026, 11, 1),
                inputs=combo,
                options=QuoteContextOptions(rating_version_ref=reference),
            )
            try:
                await score_one(compiled, context)
            except Exception as exc:
                refused.append(f"{sorted(combo.items())}: {type(exc).__name__}: {str(exc)[:90]}")
        return refused

    return asyncio.run(score_all())


def _closed_with_a_purpose_graph() -> dict[str, Any]:
    bundle = _closed()
    bundle["purpose_graphs"] = {"cancellation": copy.deepcopy(bundle["graph"])}
    return bundle


def _mirror_the_second_call(bundle: dict[str, Any], model: str) -> None:
    """The real loader re-inlines the stored algorithm and compares it with the graph: the second
    model_call `_with_second_model` put in the graph goes into the algorithm too."""
    steps = _algorithm(bundle)["steps"]
    first = next(step for step in steps if step["type"] == "model_call")
    steps.append({**first, "step_id": "s_risk2", "model_ref": model, "produces": ["risk2"]})
    bundle["pins"]["models"].append(model)


def _two_fits_over_the_whole_domain() -> dict[str, Any]:
    bundle = _closed()
    _with_second_model(bundle, ["A", "B"])
    _mirror_the_second_call(bundle, _SECOND)
    return bundle


def _unscored_glm() -> dict[str, Any]:
    """The test above's bundle: an open input, and the first GLM scored by no model_call."""
    bundle = _closed()
    _set_input(bundle, "region", domain=["A", "B", "C"])
    _with_second_model(bundle, ["A", "B", "C"])
    nodes = bundle["graph"]["nodes"]
    nodes["s_risk"]["model_ref"] = _SECOND
    del nodes["s_risk2"]
    next(s for s in _algorithm(bundle)["steps"] if s["type"] == "model_call")["model_ref"] = _SECOND
    bundle["pins"]["models"].append(_SECOND)
    return bundle


def _an_interaction_outside_the_factors() -> dict[str, Any]:
    """The ix@2 bundle: a cross Factor carried, and not one of this GLM's factors."""
    bundle = _main_effects()
    cross = bundle["resolved_payloads"]["factor:region_x_yoa@1"]["id"]
    assert cross not in bundle["resolved_payloads"][_MODEL]["spec"]["factors"]
    return bundle


def _closed_fixtures() -> dict[str, dict[str, Any]]:
    """Every fixture above the sweep lists NOTREACHABLE (closed-input), each scored for real."""
    return {
        "main-effects": _main_effects(),
        "offset-over-the-whole-domain": _her_offset(["A", "B", "C"]),
        "two-fits-over-the-whole-domain": _two_fits_over_the_whole_domain(),
        "peril-structure-over-the-whole-domain": _structured(["A", "B"]),
        "a-glm-no-model-call-scores": _unscored_glm(),
        "a-closed-version-with-a-purpose-graph": _closed_with_a_purpose_graph(),
        "an-interaction-outside-the-glms-factors": _an_interaction_outside_the_factors(),
    }


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted(_closed_fixtures()))
def test_every_version_listed_notreachable_scores_every_combination_of_its_inputs(
    name: str,
) -> None:
    bundle = _closed_fixtures()[name]
    _rc, lines = _run([_row(bundle, "fixture", 1)])

    assert any(
        line.startswith("NOTREACHABLE fixture@1 ") and "closed-input" in line for line in lines
    ), lines
    assert _refusals(bundle) == []


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize(
    "name", ["offset-fitted-on-fewer-levels", "interaction-cell-absent"]
)
def test_the_two_bundles_a_review_found_are_refused_by_the_real_scorer_and_read_plain(
    name: str,
) -> None:
    bundle = (
        _her_offset(["A", "B"]) if name == "offset-fitted-on-fewer-levels" else _her_interaction()
    )
    rc, lines = _run([_row(bundle, "refused", 1)])
    refusals = _refusals(bundle)

    assert refusals, "the real scorer scored every combination"
    assert all("UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in line for line in refusals), refusals
    assert "PLAIN refused@1 status=approved" in lines, lines
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_a_version_the_runtime_cannot_load_is_unreadable_by_the_refusal_code() -> None:
    """The sweep takes what is scored from the runtime's own loader, so a Bundle the runtime cannot
    load (here a GLM whose Factor the Bundle does not carry) is UNREADABLE with the refusal's
    registered code (#2001), never a class: such a version cannot quote at all."""
    bundle = _closed()
    del bundle["resolved_payloads"]["factor:region@1"]
    rc, lines = _run([_row(bundle, "unloadable", 1)])

    assert "UNREADABLE unloadable@1 status=approved (RATING_VERSION_UNPINNED)" in lines, lines
    assert rc == 2


# --- the property: a version with a not-examined line is never NOTREACHABLE ---------------------


def _plant_a_gbm(bundle: dict[str, Any]) -> dict[str, Any]:
    return _with_a_gbm(bundle)


def _plant_a_numeric_term(bundle: dict[str, Any]) -> dict[str, Any]:
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["coefficients"].append({**fit["coefficients"][1], "term": "region[3.0]"})
    return bundle


_NOT_EXAMINED_PLANTS = {"another-family": _plant_a_gbm, "numeric-terms": _plant_a_numeric_term}
_REACHABLE_LINES = (
    "PLAIN ",
    "NULLLEVEL ",
    "GROUPING ",
    "INTERACTION ",
    "INTERACTION-LOWERBOUND ",
    "NORELATIVITIES ",
)
_COUNT_LINES = (
    "not-examined-other-family: ",
    "not-examined-interaction: ",
    "NOTEXAMINED-NUMERIC-TERMS ",
    "NOTEXAMINED-GROUPING-SOURCE ",
)


def _carries_a_not_examined_line(lines: list[str]) -> bool:
    """Read from the printed report alone: a non-zero not-examined count line (the count is the
    first number after the label), or a listed NOTEXAMINED-* line naming the version."""
    for line in lines:
        for label in _COUNT_LINES:
            if line.startswith(label) and line[len(label) :].split()[0] != "0":
                return True
        if line.startswith("NOTEXAMINED-") and "@" in line:
            return True
    return False


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("plant", sorted(_NOT_EXAMINED_PLANTS))
@pytest.mark.parametrize("name", sorted(_closed_fixtures()))
def test_a_version_carrying_a_not_examined_line_is_never_listed_notreachable(
    name: str, plant: str
) -> None:
    _clean_rc, clean_lines = _run([_row(_closed_fixtures()[name], "v", 1)])
    assert any(line.startswith("NOTREACHABLE v@1 ") for line in clean_lines), clean_lines

    bundle = _NOT_EXAMINED_PLANTS[plant](_closed_fixtures()[name])
    rc, lines = _run([_row(bundle, "v", 1)])

    assert not _carries_a_not_examined_line(clean_lines), clean_lines
    assert _carries_a_not_examined_line(lines), lines  # the plant is not vacuous
    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert "not-reachable: 0" in lines
    reachable = any(line.startswith(_REACHABLE_LINES) for line in lines)
    assert rc == (1 if reachable else 0), (rc, lines)


# --- the rule: the GLMs of every version are examined, whatever else the version pins -----------


def _open_input() -> dict[str, Any]:
    bundle = _closed()
    _set_input(bundle, "region", domain=["A", "B", "C"])
    return bundle


def _ghost_term() -> dict[str, Any]:
    bundle = _closed()
    fit = bundle["resolved_payloads"][_MODEL]["fit_result"]
    fit["coefficients"].append({**fit["coefficients"][1], "term": "ghost[x]"})
    return bundle


_DATASET = "7292d8d6-7909-4a61-9999-5d663388a0f5"
_BANDING_REGION = "11111111-1111-4111-8111-111111111111"
_BANDING_YOA = "33333333-3333-4333-8333-333333333333"
_GROUPING_REGION = "22222222-2222-4222-8222-222222222222"


def _level_rows(levels: list[str]) -> list[dict[str, Any]]:
    return [
        {"estimate": 0.0, "exposure": 100.0, "is_base": i == 0, "level": level, "relativity": 1.0}
        for i, level in enumerate(levels)
    ]


def _banding(
    slug: str, banding_id: str, labels: list[str], null_level: str | None
) -> dict[str, Any]:
    return {
        "id": banding_id, "slug": slug, "dataset_id": _DATASET, "version": 1, "column": slug,
        "method": "manual", "boundaries": [float(i) for i in range(len(labels) + 1)],
        "labels": labels, "null_level": null_level,
    }


def _null_level() -> dict[str, Any]:
    """A Banding whose null level the fit never saw: NULLLEVEL."""
    bundle = copy.deepcopy(_clean())
    payloads = bundle["resolved_payloads"]
    payloads["banding:rb@1"] = _banding("rb", _BANDING_REGION, ["A", "B"], "__null__")
    payloads["factor:region@1"].update(type="banding", banding_id=_BANDING_REGION)
    payloads[_MODEL]["fit_result"]["relativities"]["region"] = _level_rows(["A", "B"])
    return bundle


def _grouping_target() -> dict[str, Any]:
    """A Grouping whose target level B the fit never saw: GROUPING."""
    bundle = copy.deepcopy(_clean())
    payloads = bundle["resolved_payloads"]
    payloads["grouping:rg@1"] = {
        "id": _GROUPING_REGION, "slug": "rg", "dataset_id": _DATASET, "version": 1,
        "column": "region", "method": "manual", "mapping": {"x": "A", "y": "B"},
        "unseen_level_behaviour": "error",
    }
    payloads["factor:region@1"].update(type="grouping", grouping_id=_GROUPING_REGION)
    payloads[_MODEL]["fit_result"]["relativities"]["region"] = _level_rows(["A"])
    return bundle


def _interaction_cell() -> dict[str, Any]:
    """Both operands banded and one cell of the cross missing: INTERACTION (not the lower bound)."""
    bundle = copy.deepcopy(_clean())
    payloads = bundle["resolved_payloads"]
    payloads["banding:rb@1"] = _banding("rb", _BANDING_REGION, ["A", "B"], None)
    payloads["banding:yb@1"] = _banding("yb", _BANDING_YOA, ["2010", "2011"], None)
    payloads["factor:region@1"].update(type="banding", banding_id=_BANDING_REGION)
    payloads["factor:yoa@1"].update(type="banding", banding_id=_BANDING_YOA)
    relativities = payloads[_MODEL]["fit_result"]["relativities"]
    relativities["region_x_yoa"] = [
        cell for cell in relativities["region_x_yoa"] if cell["level"] != "A | 2011"
    ]
    return bundle


# Each class the sweep reaches, by the line that names it.
_REACHABLE_FIXTURES = {
    "a-cell-the-fit-lacks": (_without_a_cell, "INTERACTION-LOWERBOUND "),
    "an-open-input": (_open_input, "PLAIN "),
    "a-level-indicator-with-no-relativities": (_ghost_term, "NORELATIVITIES "),
    "a-null-level-the-fit-lacks": (_null_level, "NULLLEVEL "),
    "a-grouping-target-the-fit-lacks": (_grouping_target, "GROUPING "),
    "a-cell-of-two-banded-operands": (_interaction_cell, "INTERACTION "),
}


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted({*_REACHABLE_FIXTURES, "clean", *_closed_fixtures()}))
def test_a_versions_glm_classes_are_the_same_with_or_without_another_family_beside_them(
    name: str,
) -> None:
    """The rule (the maintainer, #1510): a reachable class in a GLM is listed and counts in the
    exit code whatever else the version pins. It describes behaviour the sweep already had."""
    make = {
        **{key: fixture for key, (fixture, _line) in _REACHABLE_FIXTURES.items()},
        "clean": _clean,
        **_closed_fixtures_by_name(),
    }[name]
    alone_rc, alone = _run([_row(make(), "v", 1)])
    mixed_rc, mixed = _run([_row(_with_a_gbm(make()), "v", 1)])

    def classes(lines: list[str]) -> list[str]:
        return [ln for ln in lines if ln.startswith(_REACHABLE_LINES)]

    assert classes(mixed) == classes(alone), (alone, mixed)
    assert (mixed_rc == 1) == (alone_rc == 1) == bool(classes(alone)), (alone_rc, mixed_rc)


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted(_REACHABLE_FIXTURES))
def test_each_reachable_class_prints_and_exits_1_beside_the_other_family_line(name: str) -> None:
    make, line_start = _REACHABLE_FIXTURES[name]
    for bundle in (make(), _with_a_gbm(make())):
        rc, lines = _run([_row(bundle, "v", 1)])
        assert any(ln.startswith(line_start) and "v@1" in ln for ln in lines), lines
        assert rc == 1, (rc, lines)
    assert any(ln.startswith("not-examined-other-family v@1") for ln in lines), lines


def _closed_fixtures_by_name() -> dict[str, Any]:
    return {name: (lambda n=name: _closed_fixtures()[n]) for name in _closed_fixtures()}


@pytest.mark.req("FR-2143")
def test_the_other_family_count_line_says_the_glms_were_examined_and_the_other_models_not() -> None:
    _rc, lines = _run([_row(_with_a_gbm(_closed()), "v", 1)])

    count = next(ln for ln in lines if ln.startswith("not-examined-other-family: "))
    assert "the GLMs of these versions were examined and their other models were not" in count


@pytest.mark.req("FR-2143")
def test_the_report_gives_the_number_of_glm_models_examined() -> None:
    _rc, lines = _run([_row(_with_a_gbm(_clean()), "v", 1), _row(_clean(), "w", 2)])

    assert "glm models examined: 2" in lines


@pytest.mark.req("FR-2143")
def test_each_version_pinning_another_family_gets_its_own_line() -> None:
    _rc, lines = _run(
        [_row(_with_a_gbm(_closed()), "mixed", 1), _row(_closed(), "alone", 2),
         _row(_with_a_gbm(_without_a_cell()), "reachable", 3)]
    )

    per_version = [ln for ln in lines if ln.startswith("not-examined-other-family ")]
    assert per_version == [
        "not-examined-other-family mixed@1 status=approved (families: xgboost; "
        "glm models examined: 1; its other models were not)",
        "not-examined-other-family reachable@3 status=approved (families: xgboost; "
        "glm models examined: 1; its other models were not)",
    ]
    assert "INTERACTION-LOWERBOUND reachable@3 status=approved" in lines


# --- the 2026-11-18 case: a Factor consumed as a main effect AND only as an operand of a cross ---

_CROSS_GLM = "model:motor-cross-glm@1"


def _cross_only_glm() -> dict[str, Any]:
    """A GLM payload fitted on the cross alone (region x yoa, cells for A and B only): the clean
    bundle's own model, whose fit has no `region` relativities."""
    payload: dict[str, Any] = copy.deepcopy(_clean()["resolved_payloads"][_MODEL])
    assert set(payload["fit_result"]["relativities"]) == {"region_x_yoa"}
    return payload


def _region_main_effect_over_abc() -> dict[str, Any]:
    """Region a main effect fitted A, B, C, the input's domain A, B, C (closed): 3 x 2 x 4 = 24
    combinations of the contract's enums."""
    bundle = _main_effects()
    _region_fitted(bundle, _MODEL, ["A", "B", "C"])
    _set_input(bundle, "region", domain=["A", "B", "C"])
    return bundle


def _her_cross_as_the_offset_model() -> dict[str, Any]:
    bundle = _region_main_effect_over_abc()
    payloads = bundle["resolved_payloads"]
    payloads[_CROSS_GLM] = _cross_only_glm()
    payloads[_MODEL]["spec"]["offset"] = {
        "kind": "model", "column": None, "offset_model_ref": _CROSS_GLM,
    }
    return bundle


def _her_cross_on_a_second_model_call() -> dict[str, Any]:
    bundle = _region_main_effect_over_abc()
    bundle["resolved_payloads"][_CROSS_GLM] = _cross_only_glm()
    nodes = bundle["graph"]["nodes"]
    nodes["s_risk2"] = {**nodes["s_risk"], "model_ref": _CROSS_GLM, "produces": ["risk2"]}
    _mirror_the_second_call(bundle, _CROSS_GLM)
    return bundle


def _cross_showing_every_level_as_the_offset_model() -> dict[str, Any]:
    """Shape (a), 2026-11-18, domain A, B: the cross's cells show every level the input admits."""
    bundle = _main_effects()
    payloads = bundle["resolved_payloads"]
    payloads[_CROSS_GLM] = _cross_only_glm()
    payloads[_MODEL]["spec"]["offset"] = {
        "kind": "model", "column": None, "offset_model_ref": _CROSS_GLM,
    }
    return bundle


_HER_SHAPES = {
    "cross-as-the-offset-model": _her_cross_as_the_offset_model,
    "cross-on-a-second-model-call": _her_cross_on_a_second_model_call,
}


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted(_HER_SHAPES))
def test_a_factor_a_cross_only_glm_takes_as_an_operand_is_reachable_with_a_level_the_cross_lacks(
    name: str,
) -> None:
    bundle = _HER_SHAPES[name]()
    rc, lines = _run([_row(bundle, "probe", 1)])
    refusals = _refusals(bundle)

    assert len(_quote_combinations(bundle)) == 24
    assert len(refusals) == 8, refusals  # every region=C quote
    assert all("UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in line for line in refusals), refusals
    assert all("'region', 'C'" in line for line in refusals), refusals
    assert "PLAIN probe@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert rc == 1


def _operand_only_open() -> dict[str, Any]:
    """The 2026-11-18 clean bundle, whose region feeds only the cross (no main effect), with
    the input's domain widened to A, B, C: the cross has no cell for region C."""
    bundle = copy.deepcopy(_clean())
    _set_input(bundle, "region", domain=["A", "B", "C"])
    return bundle


@pytest.mark.req("FR-2143")
def test_a_factor_that_only_feeds_a_cross_is_reachable_with_a_level_the_cross_lacks() -> None:
    bundle = _operand_only_open()
    rc, lines = _run([_row(bundle, "operand", 1)])
    refusals = _refusals(bundle)

    assert refusals, "the real scorer scored every combination"
    assert all("UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in line for line in refusals), refusals
    assert "PLAIN operand@1 status=approved" in lines, lines
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_a_cross_showing_every_level_the_input_admits_leaves_the_factor_closed() -> None:
    bundle = _cross_showing_every_level_as_the_offset_model()
    rc, lines = _run([_row(bundle, "covered", 1)])

    assert f"NOTREACHABLE covered@1 status=approved (closed-input{_CAVEAT})" in lines, lines
    assert rc == 0
    assert _refusals(bundle) == []


@pytest.mark.req("FR-2143")
def test_a_version_whose_cross_cells_cannot_be_read_is_plain_and_the_sweep_exits_one() -> None:
    """The cross that shows every level the input admits (the test above, NOTREACHABLE), with one
    cell label that does not split into one part per operand: the levels the cross shows cannot be
    read, so the sweep does not pass what it could not read."""
    bundle = _cross_showing_every_level_as_the_offset_model()
    cells = bundle["resolved_payloads"][_CROSS_GLM]["fit_result"]["relativities"]["region_x_yoa"]
    assert cells[0]["level"] == "A | 2010"  # a cell of the cross's 2 x 2 grid
    cells[0]["level"] = "A"  # one part, where the cross has two operands
    rc, lines = _run([_row(bundle, "unreadable", 1)])

    assert "PLAIN unreadable@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert rc == 1


def _agree(bundle: dict[str, Any], lines: list[str]) -> None:
    """The sweep and the real scorer agree: a version the sweep lists NOTREACHABLE has no quote the
    scorer refuses, over every combination of the input contract's enums."""
    listed = any(line.startswith("NOTREACHABLE fixture@1 ") for line in lines)
    refusals = _refusals(bundle)
    assert not (listed and refusals), (
        f"the sweep lists NOTREACHABLE and the scorer refuses {len(refusals)} of "
        f"{len(_quote_combinations(bundle))} quotes"
    )


def _expression_operand_open() -> dict[str, Any]:
    """The 2026-11-21 review's fixture: the cross-only offset model with `yoa` an `expression`
    Factor with no Banding and the input's domain 2010 to 2012 (8 of 24 refused)."""
    bundle = _cross_showing_every_level_as_the_offset_model()
    bundle["resolved_payloads"]["factor:yoa@1"].update(type="expression", expression="yoa")
    _set_input(bundle, "yoa", domain=["2010", "2011", "2012"])
    return bundle


def _decides_the_outcome() -> dict[str, dict[str, Any]]:
    """Fixtures where a wrong classification changes the outcome: the scorer refuses a quote that
    NOTREACHABLE would call impossible. The older fixtures list C in a Factor's relativities with
    no coefficient, so the scorer scores C as the base level and refuses nothing: they agree with
    any classification that says NOTREACHABLE, and the test could not fail on them."""
    return {
        **{name: build() for name, build in _HER_SHAPES.items()},
        "operand-only-open": _operand_only_open(),
        "expression-operand-open": _expression_operand_open(),
    }


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted(_decides_the_outcome()))
def test_the_sweep_does_not_list_notreachable_a_version_whose_quotes_the_scorer_refuses(
    name: str,
) -> None:
    bundle = _decides_the_outcome()[name]
    _rc, lines = _run([_row(bundle, "fixture", 1)])

    assert _refusals(bundle), "the fixture was meant to be refused by the real scorer"
    _agree(bundle, lines)


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("name", sorted(_decides_the_outcome()))
def test_the_agreement_check_fails_for_a_wrong_classification(name: str) -> None:
    """The check bites: given the line a wrong classification would print, it raises."""
    bundle = _decides_the_outcome()[name]
    wrong = [f"NOTREACHABLE fixture@1 status=approved (closed-input{_CAVEAT})"]

    with pytest.raises(AssertionError, match="the scorer refuses 8 of 24"):
        _agree(bundle, wrong)


@pytest.mark.req("FR-2143")
def test_a_chain_two_deep_is_refused_by_the_scorer() -> None:
    """The gap the sweep's chain-following text does not hide (FR-116 says an offset includes the
    source model's own offset): the scorer refuses every quote of a chain two deep with
    `MODEL_OFFSET_MISSING`. Not fixed here; it is recorded as its own issue under #1510."""
    bundle = _her_offset(["A", "B", "C"])
    payloads = bundle["resolved_payloads"]
    third = "model:motor-third-glm@1"
    payloads[third] = copy.deepcopy(payloads[_SECOND])
    payloads[_SECOND]["spec"]["offset"] = {
        "kind": "model", "column": None, "offset_model_ref": third,
    }
    refusals = _refusals(bundle)

    assert len(refusals) == len(_quote_combinations(bundle)) == 24
    assert all("MODEL_OFFSET_MISSING" in line for line in refusals), refusals


# --- the 2026-11-21 review: a cross operand that is not an IDENTITY Factor ----------------------

_YOA = "factor:yoa@1"


def _cross_only_offset_with_yoa_widened() -> dict[str, Any]:
    """The cross-only offset model (the fixture above) with the input's yoa domain widened to
    2010, 2011, 2012: the cross has no cell for 2012, so 2 x 3 x 4 = 24 combinations are scored and
    the real scorer refuses the 8 with yoa=2012 (`UNSEEN_LEVEL_BEHAVIOUR_REQUIRED`)."""
    bundle = _cross_showing_every_level_as_the_offset_model()
    _set_input(bundle, "yoa", domain=["2010", "2011", "2012"])
    return bundle


def _yoa_is(kind: str) -> dict[str, Any]:
    bundle = _cross_only_offset_with_yoa_widened()
    yoa = bundle["resolved_payloads"][_YOA]
    if kind == "expression":
        yoa.update(type="expression", expression="yoa")
    else:
        yoa.update(type=kind)
    return bundle


#: The operand kinds whose levels the cell report cannot compute (`glm._operand_levels` returns
#: "open" for each), so the sweep has not examined them and reads the version PLAIN.
_OPEN_OPERAND_KINDS = ["expression", "spline", "polynomial", "offset"]


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("kind", _OPEN_OPERAND_KINDS)
def test_a_cross_operand_the_sweep_did_not_examine_leaves_the_version_plain(kind: str) -> None:
    """The reviewer's case (an `expression` operand with no Banding, the input's domain 2010 to
    2012) printed NOTREACHABLE and exited 0 while the scorer refuses 8 of 24 quotes. A spline, a
    polynomial and an offset operand reach the same skip."""
    bundle = _yoa_is(kind)
    rc, lines = _run([_row(bundle, "open-operand", 1)])

    assert "PLAIN open-operand@1 status=approved" in lines, lines
    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert rc == 1


@pytest.mark.req("FR-2143")
def test_the_reviewers_expression_operand_is_refused_8_of_24_by_the_scorer() -> None:
    refusals = _refusals(_yoa_is("expression"))

    assert len(_quote_combinations(_yoa_is("expression"))) == 24
    assert len(refusals) == 8, refusals
    assert all("UNSEEN_LEVEL_BEHAVIOUR_REQUIRED" in line for line in refusals), refusals


def _yoa_banded(labels: list[str]) -> dict[str, Any]:
    """`yoa` a Banding over `labels` (or an `expression` Factor banded over them), the cross's cells
    showing 2010 and 2011 for it."""
    bundle = _cross_showing_every_level_as_the_offset_model()
    payloads = bundle["resolved_payloads"]
    payloads["banding:yb@1"] = _banding("yb", _BANDING_YOA, labels, None)
    return bundle


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize("kind", ["banding", "expression"])
def test_a_banded_operand_is_examined_on_its_labels_so_a_covering_cross_stays_closed(
    kind: str,
) -> None:
    """The cell report computes a Banding's labels exactly (the same for an `expression` Factor
    banded), so these are examined and a cross that shows every label is not PLAIN."""
    bundle = _yoa_banded(["2010", "2011"])
    bundle["resolved_payloads"][_YOA].update(type=kind, banding_id=_BANDING_YOA)
    if kind == "expression":
        bundle["resolved_payloads"][_YOA]["expression"] = "yoa"
    rc, lines = _run([_row(bundle, "banded-operand", 1)])

    assert f"NOTREACHABLE banded-operand@1 status=approved (closed-input{_CAVEAT})" in lines, lines
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_a_grouped_operand_is_never_listed_notreachable() -> None:
    """A Grouping operand: its target levels are exact in the cell report, and how an unseen SOURCE
    level (yoa=2012, no mapping) is treated is the Grouping's own declared behaviour, which the
    sweep counts (`NOTEXAMINED-GROUPING-SOURCE`) and does not classify. The scorer refuses those
    quotes with `FACTOR_RESOLUTION_FAILED`, not an unseen-level code: the sweep is not claiming
    NOTREACHABLE for a version the scorer refuses."""
    bundle = _cross_only_offset_with_yoa_widened()
    payloads = bundle["resolved_payloads"]
    payloads["grouping:yg@1"] = {
        "id": _GROUPING_REGION, "slug": "yg", "dataset_id": _DATASET, "version": 1,
        "column": "yoa", "method": "manual", "mapping": {"2010": "2010", "2011": "2011"},
        "unseen_level_behaviour": "error",
    }
    payloads[_YOA].update(type="grouping", grouping_id=_GROUPING_REGION)
    rc, lines = _run([_row(bundle, "grouped-operand", 1)])
    refusals = _refusals(bundle)

    assert len(refusals) == 8, refusals
    assert all("FACTOR_RESOLUTION_FAILED" in line for line in refusals), refusals
    assert not any(line.startswith("NOTREACHABLE ") for line in lines), lines
    assert any(line.startswith("NOTEXAMINED-GROUPING-SOURCE 1 ") for line in lines), lines
    assert rc == 0


# --- a cross that declares `map_to_base` (the 2026-11-21 review, point 3) ----------------------


def _operand_only_open_under_a_declaring_cross() -> dict[str, Any]:
    """`_operand_only_open()` (region feeds only the cross; the input admits C, the cross has no
    cell for it) with the cross declaring `map_to_base`: the scorer maps the unseen cell to the
    base level and refuses nothing."""
    bundle = _operand_only_open()
    bundle["resolved_payloads"]["factor:region_x_yoa@1"]["unseen_level_behaviour"] = "map_to_base"
    return bundle


@pytest.mark.req("FR-2143")
def test_a_cross_that_declares_map_to_base_does_not_make_its_operand_plain() -> None:
    """The scorer reads the cross's own declaration for an operand with no main effect, so a
    declaring cross refuses no quote and the version is not reachable."""
    bundle = _operand_only_open_under_a_declaring_cross()
    rc, lines = _run([_row(bundle, "declaring-cross", 1)])

    assert _refusals(bundle) == []
    assert not any(line.startswith("PLAIN ") for line in lines), lines
    assert rc == 0


@pytest.mark.req("FR-2143")
def test_the_same_cross_declaring_nothing_is_plain() -> None:
    """The twin that makes the test above bite: undeclared, the cross refuses and reads PLAIN."""
    bundle = _operand_only_open()
    rc, lines = _run([_row(bundle, "undeclared-cross", 1)])

    assert _refusals(bundle)
    assert "PLAIN undeclared-cross@1 status=approved" in lines, lines
    assert rc == 1


@pytest.mark.req("FR-2143")
@pytest.mark.parametrize(
    ("declared", "refused"), [("error", 8), ("map_to_base", 0)], ids=["undeclared", "declaring"]
)
def test_an_operand_with_a_main_effect_stays_plain_whatever_its_cross_declares(
    declared: str, refused: int
) -> None:
    """What the probe showed (2026-11-21): region has a main effect fitted A, B and the input admits
    C, and the cross takes region as an operand. Undeclared, the scorer refuses the 8 quotes with
    region=C; with the cross declaring `map_to_base` it refuses none. The sweep reads PLAIN in both
    (the first loop does not read the cross's declaration): in the second it is the safe direction,
    and the reason, a cell the fit may lack, is not the scorer's there."""
    bundle = _her_interaction()
    _region_fitted(bundle, _MODEL, ["A", "B"])
    bundle["resolved_payloads"][_CROSS]["unseen_level_behaviour"] = declared
    rc, lines = _run([_row(bundle, "main-effect-operand", 1)])
    refusals = _refusals(bundle)

    assert len(refusals) == refused, refusals
    assert "PLAIN main-effect-operand@1 status=approved" in lines, lines
    assert rc == 1


# The word an UNREADABLE line carries, for each class of unreadable stored payload (FR-2143,
# #2001): a refusal that carries a registered code is named by the code, any other exception by
# its type name, and a payload the sweep classifies itself by its fixed reason word.
_SUB_GRAPH = "sub_graph:ncd-ladder@4"
_PERIL_STRUCTURE = "peril_structure:motor-perils@1"
_SENTINEL = "SENTINEL-sweep-4b7c"
#: The runtime's own refusal of a stored payload that is absent or does not validate (FR-240).
_STORED = "STORED_ARTIFACT_PAYLOAD_INVALID"


def _fragment() -> dict[str, Any]:
    return {
        "slug": "ncd-ladder", "version": 4,
        "inputs": [{"name": "ncd_years", "type": "int"}],
        "outputs": [{"name": "ncd_factor", "type": "decimal", "required": True}],
        "steps": [
            {"step_id": "s_ladder", "type": "expression", "label": "Ladder",
             "expr": "ncd_years * 10", "result_type": "decimal",
             "consumes": ["ncd_years"], "produces": "ncd_raw"},
            {"step_id": "s_cap", "type": "expression", "label": "Cap",
             "expr": "min([ncd_raw, 50])", "result_type": "decimal",
             "consumes": ["ncd_raw"], "produces": "ncd_factor"},
        ],
        "change_note": "first cut",
    }


def _mounted(
    bundle: dict[str, Any], payload: object, *, inputs: dict[str, str] | None = None,
    purposes: list[str] | None = None,
) -> dict[str, Any]:
    """`bundle` whose algorithm mounts the pinned sub-graph `_SUB_GRAPH`, stored as `payload`
    (`None`: the bundle does not carry it)."""
    mount: dict[str, Any] = {
        "ref": _SUB_GRAPH, "mount_point": "m_ncd",
        "inputs": {"ncd_years": "exposure_years"} if inputs is None else inputs,
        "outputs": {"ncd_factor": "ncd_factor"},
    }
    if purposes is not None:
        mount["purposes"] = purposes
    _algorithm(bundle)["sub_graphs"] = [mount]
    bundle["pins"]["sub_graphs"] = [_SUB_GRAPH]
    if payload is not None:
        bundle["resolved_payloads"][_SUB_GRAPH] = payload
    return bundle


def _graph_call(bundle: dict[str, Any]) -> dict[str, Any]:
    node: dict[str, Any] = next(
        n for n in bundle["graph"]["nodes"].values() if n.get("type") == "model_call"
    )
    return node


def _through_an_absent_peril_structure(bundle: dict[str, Any]) -> dict[str, Any]:
    for step in _algorithm(bundle)["steps"]:
        if step.get("type") == "model_call":
            step.pop("model_ref")
            step["peril_structure_ref"] = _PERIL_STRUCTURE
    node = _graph_call(bundle)
    node.pop("model_ref", None)
    node["peril_structure_ref"] = _PERIL_STRUCTURE
    bundle["pins"]["models"].append(_PERIL_STRUCTURE)
    return bundle


def _unproducible_term() -> dict[str, Any]:
    text = (FIXTURES / "chained-parent-carried.bundle.json").read_text()
    bundle: dict[str, Any] = json.loads(text)
    for key, payload in bundle["resolved_payloads"].items():
        if key.startswith("model:"):
            for coefficient in payload["fit_result"]["coefficients"]:
                if coefficient["term"].startswith("region_group["):
                    coefficient["term"] = "region_group[ZZunproducible]"
    return bundle


def _without_fit(bundle: dict[str, Any]) -> dict[str, Any]:
    bundle["resolved_payloads"][_MODEL].pop("fit_result")
    return bundle


def _model_as_text(bundle: dict[str, Any]) -> dict[str, Any]:
    bundle["resolved_payloads"][_MODEL] = _SENTINEL
    return bundle


def _invalid_algorithm(bundle: dict[str, Any]) -> dict[str, Any]:
    bundle["resolved_payloads"][bundle["algorithm_ref"]] = {_SENTINEL: True}
    return bundle


def _invalid_purpose_sub_graph(bundle: dict[str, Any]) -> dict[str, Any]:
    bundle = _mounted(bundle, {_SENTINEL: True}, purposes=["cancellation"])
    bundle["purpose_graphs"] = {"cancellation": copy.deepcopy(bundle["graph"])}
    return bundle


def _set(bundle: dict[str, Any], key: str, value: object) -> dict[str, Any]:
    bundle["resolved_payloads"][key] = value
    return bundle


def _pop(bundle: dict[str, Any], *path: str) -> dict[str, Any]:
    target: Any = bundle["resolved_payloads"]
    for step in path[:-1]:
        target = target[step]
    target.pop(path[-1])
    return bundle


_UNREADABLE_CLASSES: dict[str, tuple[Any, str | None]] = {
    # class: (the mutation of a committed fixture, the word printed; None: no UNREADABLE line)
    "a-sub-graph-invalid": (lambda: _mounted(_clean(), {_SENTINEL: True}), _STORED),
    "a-sub-graph-absent": (lambda: _mounted(_clean(), None), _STORED),
    "a-sub-graph-a-string": (lambda: _mounted(_clean(), _SENTINEL), _STORED),
    "b-inline-mounts-refusal": (
        lambda: _mounted(_clean(), _fragment(), inputs={}), "RATING_GRAPH_UNRESOLVED_REF"
    ),
    "c-model-term-unresolved": (_unproducible_term, "MODEL_TERM_UNRESOLVED"),
    "d-glm-without-spec": (lambda: _pop(_clean(), _MODEL, "spec"), _STORED),
    "e-peril-structure-absent": (
        lambda: _through_an_absent_peril_structure(_clean()), _STORED
    ),
    "f-fit-result-a-string": (
        lambda: (lambda b: (b["resolved_payloads"][_MODEL].update(fit_result=_SENTINEL), b)[1])(
            _clean()
        ),
        "no-fit-result",
    ),
    "g-model-not-an-object": (lambda: _model_as_text(_clean()), "no-fit-result"),
    "h-no-fit-and-an-invalid-model-call-node": (
        lambda: (lambda b: (_graph_call(b).update(mode=_SENTINEL), b)[1])(_without_fit(_clean())),
        "ValidationError",
    ),
    "h-no-fit-and-an-invalid-sub-graph": (
        lambda: _mounted(_without_fit(_clean()), {_SENTINEL: True}), _STORED
    ),
    "i-model-not-an-object-and-an-invalid-sub-graph": (
        lambda: _mounted(_model_as_text(_clean()), {_SENTINEL: True}), _STORED
    ),
    "i-no-fit-and-an-invalid-purpose-sub-graph": (
        lambda: _invalid_purpose_sub_graph(_without_fit(_clean())), _STORED
    ),
    "j-algorithm-absent": (
        lambda: (lambda b: _pop(b, b["algorithm_ref"]))(_clean()), _STORED
    ),
    "j-algorithm-a-string": (
        lambda: (lambda b: _set(b, b["algorithm_ref"], _SENTINEL))(_clean()), _STORED
    ),
    "j-algorithm-invalid": (lambda: _invalid_algorithm(_clean()), _STORED),
    "j-algorithm-invalid-and-no-fit": (
        lambda: _invalid_algorithm(_without_fit(_clean())), _STORED
    ),
    "j-model-only-no-fit": (lambda: _without_fit(_clean()), "no-fit-result"),
    "j-neither": (_clean, None),
}


@pytest.mark.req("FR-2143", "FR-240")
@pytest.mark.parametrize("case", sorted(_UNREADABLE_CLASSES))
def test_each_class_of_unreadable_payload_is_named_by_its_code_or_its_type(case: str) -> None:
    """FR-2143 (#2001): an unreadable version's line names a refusal that carries a registered code
    by the code (here mostly the runtime's own refusal of a stored payload, FR-240) and any other
    exception by its type name; the line's shape and the exit code are unchanged, and no stored
    value is printed (NFR-499)."""
    make, word = _UNREADABLE_CLASSES[case]

    rc, lines = _run([_row(make(), "alg", 1)])

    unreadable = [line for line in lines if line.startswith("UNREADABLE ")]
    if word is None:
        assert unreadable == [], lines
        assert rc == 0
        return
    assert unreadable == [f"UNREADABLE alg@1 status=approved ({word})"], lines
    assert rc == 2
    assert _SENTINEL not in "\n".join(lines)
