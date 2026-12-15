"""WK-2113 S3, condition (4): the stored-bundle sweep, red first, on a planted offender.

`scripts/sweep-stored-bundles.py` is READ-ONLY. It walks every stored Rating Version with a
Bundle and reports each whose carried GLM Factors put a `control`-intent Factor under a rateable
path (the closure test `control_factor_in`, the one definition every guard shares), so an operator
learns BEFORE the upgrade which versions `load_bundle` will refuse (RL: S3 design (C)+(B)).

Interface this test fixes, which the S3 plan may rename but must keep the behaviour of:

* `sweep(versions, out)` is the pure core: `versions` is a list of dicts
  `{"slug", "version", "status", "bundle_hash", "bundle"}` (`bundle` is the parsed Bundle JSON, or
  `None` for a version never compiled); it prints to `out` and returns the exit code.
* The CLI (`_main`) reads the same dicts from `rating_versions` and calls `sweep`.
* Output order is the contract: the DENOMINATORS print first (`versions: N`, `with a bundle: M`,
  `checked: K`), then one `OFFENDER ...` line per offender, then `offenders: J`. A zero over an
  empty corpus is vacuous (CLAUDE.md §13), so the denominators come before any verdict.

RED today: the script does not exist, so the module-level load fails (`FileNotFoundError`).
The fixtures are bundles compiled by `gen/make_fixtures.py` (see the README), committed as JSON.
"""

from __future__ import annotations

import importlib.util
import io
import json
import pathlib
from typing import Any

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "stored_bundles"

_spec = importlib.util.spec_from_file_location(
    "sweep_stored_bundles", ROOT / "scripts" / "sweep-stored-bundles.py"
)
assert _spec is not None
assert _spec.loader is not None
sweep_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_module)


#: `content_hash` covers the pins, not the carried Factor payloads (`_carry_glm_inputs`: "the
#: Bundle's shape and `bundle_hash` are unchanged"), so the offender and the clean
#: fixture share one hash.
#: The clean row is given its own hash here only so the tests can tell the two rows apart.
_CLEAN_ROW_HASH = "sha256:" + "c" * 64


def _version(slug: str, version: int, fixture: str | None) -> dict[str, Any]:
    bundle = json.loads((FIXTURES / fixture).read_text()) if fixture else None
    row_hash = (
        None
        if bundle is None
        else (_CLEAN_ROW_HASH if fixture == "clean.bundle.json" else bundle["content_hash"])
    )
    return {
        "slug": slug,
        "version": version,
        "status": "approved",
        "bundle_hash": row_hash,
        "bundle": bundle,
    }


def _run(versions: list[dict[str, Any]]) -> tuple[int, list[str]]:
    out = io.StringIO()
    rc = sweep_module.sweep(versions, out)
    return rc, out.getvalue().splitlines()


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
def test_an_offender_is_reported_by_version_hash_and_operand_with_a_non_zero_rc() -> None:
    offender = _version("motor-freq", 3, "offender.bundle.json")
    rc, lines = _run([offender, _version("motor-clean", 1, "clean.bundle.json")])
    assert rc != 0
    hit = [line for line in lines if line.startswith("OFFENDER")]
    assert len(hit) == 1
    assert "motor-freq@3" in hit[0]
    assert offender["bundle_hash"] in hit[0]
    assert "yoa" in hit[0]  # the control operand
    assert "region_x_yoa" in hit[0]  # reached through this interaction
    assert "motor-clean" not in hit[0]
    assert _CLEAN_ROW_HASH not in hit[0]


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
def test_a_clean_risk_by_risk_version_alone_is_rc_zero() -> None:
    """Instrument-red cell: the sweep must not report everything."""
    rc, lines = _run([_version("motor-clean", 1, "clean.bundle.json")])
    assert rc == 0
    assert not [line for line in lines if line.startswith("OFFENDER")]
    assert "offenders: 0" in lines


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
def test_the_denominators_print_before_any_verdict() -> None:
    versions = [
        _version("motor-freq", 3, "offender.bundle.json"),
        _version("motor-clean", 1, "clean.bundle.json"),
        _version("motor-draft", 1, None),  # a version with no bundle yet
    ]
    _, lines = _run(versions)
    assert lines[:3] == ["versions: 3", "with a bundle: 2", "checked: 2"]
    assert lines.index("versions: 3") < min(
        i for i, line in enumerate(lines) if line.startswith("OFFENDER")
    )
    assert lines[-1] == "offenders: 1"


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
def test_an_empty_corpus_prints_its_zero_denominators_not_a_bare_pass() -> None:
    rc, lines = _run([])
    assert rc == 0
    assert lines[:3] == ["versions: 0", "with a bundle: 0", "checked: 0"]


@pytest.mark.req("FR-88")
@pytest.mark.req("FR-240")
def test_a_bundle_that_cannot_be_read_is_counted_and_fails_the_sweep() -> None:
    """Fail closed: a bundle the sweep cannot parse is not shown clean (rc non-zero, named)."""
    broken = _version("motor-clean", 1, "clean.bundle.json")
    broken["bundle"] = {"content_hash": "x" * 64}
    rc, lines = _run([broken])
    assert rc != 0
    assert any(line.startswith("UNREADABLE") and "motor-clean@1" in line for line in lines)


@pytest.mark.req("FR-193")
@pytest.mark.req("FR-243")
def test_a_glm_level_its_factor_cannot_produce_is_an_offender_not_unreadable() -> None:
    from backend.tests.test_bundle_hydration import _unproducible_bundle

    bundle = _unproducible_bundle()
    row = {
        "slug": "motor-freq", "version": 4, "status": "approved",
        "bundle_hash": bundle.content_hash, "bundle": json.loads(bundle.model_dump_json()),
    }
    rc, lines = _run([row])
    assert rc == 1
    offender = next(line for line in lines if line.startswith("OFFENDER"))
    assert offender.count("region_x_yoa[C | 2011]") == 1
    assert "unreadable: 0" in lines



# -- ADR-2179: the loss half ----------------------------------------------------------------------

LOSS_FIXTURES = ROOT / "packages" / "pricing-core" / "tests" / "fixtures" / "loss_route"


def _loss_version(slug: str, fixture: str) -> dict[str, Any]:
    bundle = json.loads((LOSS_FIXTURES / f"{fixture}.bundle.json").read_text())
    return {
        "slug": slug,
        "version": 1,
        "status": "approved",
        "bundle_hash": bundle["content_hash"],
        "bundle": bundle,
    }


@pytest.mark.req("FR-240")
def test_a_stored_direct_pin_of_a_treated_model_is_listed_and_exits_one() -> None:
    rc, lines = _run([_loss_version("pinned-capped", "a_direct_capped")])
    assert rc == 1
    hit = [line for line in lines if line.startswith("OFFENDER")]
    assert len(hit) == 1
    assert "half=loss" in hit[0]
    assert "LOSS_TREATMENT_DIRECT_PIN" in hit[0]
    assert "model:sev-capped@1" in hit[0]
    assert "'s_rp'" in hit[0]
    assert "offenders: 1" in lines


@pytest.mark.req("FR-240")
def test_a_stored_structure_that_does_not_state_its_models_treatment_is_listed() -> None:
    rc, lines = _run([_loss_version("none-structure", "b_none_structure")])
    assert rc == 1
    hit = [line for line in lines if line.startswith("OFFENDER")]
    assert len(hit) == 1
    assert "half=loss" in hit[0]
    assert "LOSS_TREATMENT_MISMATCH" in hit[0]
    assert "(kind differs)" in hit[0]


@pytest.mark.req("FR-240")
def test_stored_bundles_that_state_the_same_treatment_exit_zero_after_a_denominator() -> None:
    rc, lines = _run(
        [
            _loss_version("agreeing", "iii_capped_structure"),
            _loss_version("untreated", "d_direct_uncapped"),
        ]
    )
    assert rc == 0
    assert lines[:3] == ["versions: 2", "with a bundle: 2", "checked: 2"]
    assert lines[-1] == "offenders: 0"


@pytest.mark.req("FR-240", "NFR-499")
def test_a_loss_line_carries_no_cap_loading_or_price() -> None:
    _, lines = _run(
        [
            _loss_version("pinned-capped", "a_direct_capped"),
            _loss_version("none-structure", "b_none_structure"),
        ]
    )
    offender_lines = [ln for ln in lines if ln.startswith("OFFENDER")]
    # A sweep that printed nothing would pass the loop below vacuously: the expected lines first.
    assert len(offender_lines) == 2
    assert "LOSS_TREATMENT_DIRECT_PIN" in offender_lines[0]
    assert "pinned-capped@1" in offender_lines[0]
    assert "LOSS_TREATMENT_MISMATCH" in offender_lines[1]
    assert "none-structure@1" in offender_lines[1]
    for line in offender_lines:
        for shown in ("10000", "1.15", "2519", "1102"):
            assert shown not in line


@pytest.mark.req("FR-240")
def test_an_offender_is_kept_when_a_later_half_of_the_check_cannot_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The load half finds the offender; the loss half then raises. The offender is printed and
    counted, the failure is UNREADABLE beside it, and the exit is 1, never 2."""

    def broken(bundle: Any) -> None:
        raise RuntimeError("the loss half cannot run")

    monkeypatch.setattr(sweep_module, "check_bundle_loss_treatments", broken)
    rc, lines = _run([_version("motor-freq", 3, "offender.bundle.json")])
    assert rc == 1
    assert len([ln for ln in lines if ln.startswith("OFFENDER")]) == 1
    assert any(ln.startswith("UNREADABLE") and "motor-freq@3" in ln for ln in lines)
    assert "offenders: 1" in lines
    assert "unreadable: 1" in lines


@pytest.mark.req("FR-240")
def test_an_offender_is_kept_when_the_key_re_resolution_cannot_run() -> None:
    def broken(each: dict[str, Any]) -> str | None:
        raise RuntimeError("re-resolution cannot run")

    out = io.StringIO()
    rc = sweep_module.sweep([_loss_version("pinned-capped", "a_direct_capped")], out, broken)
    lines = out.getvalue().splitlines()
    assert rc == 1
    assert len([ln for ln in lines if ln.startswith("OFFENDER")]) == 1
    assert any(ln.startswith("UNREADABLE") for ln in lines)


@pytest.mark.req("FR-240")
def test_a_version_that_cannot_be_read_and_offends_nowhere_exits_two() -> None:
    def broken(each: dict[str, Any]) -> str | None:
        raise RuntimeError("re-resolution cannot run")

    out = io.StringIO()
    rc = sweep_module.sweep([_version("motor-clean", 1, "clean.bundle.json")], out, broken)
    assert rc == 2
    assert "offenders: 0" in out.getvalue().splitlines()


@pytest.mark.req("FR-240")
def test_the_offender_count_is_of_versions_one_line_per_half() -> None:
    """A version offending in two halves prints two lines and counts once."""
    out = io.StringIO()
    rc = sweep_module.sweep(
        [_loss_version("pinned-capped", "a_direct_capped")],
        out,
        lambda each: "a rate table key is not in the data",
    )
    lines = out.getvalue().splitlines()
    assert rc == 1
    halves = sorted(ln.split("half=")[1].split(" ")[0] for ln in lines if ln.startswith("OFFENDER"))
    assert halves == ["keys", "loss"]
    assert "offenders: 1" in lines


@pytest.mark.req("FR-240", "NFR-499")
@pytest.mark.parametrize("case", ["a-string", "a-list", "null", "an-unknown-model-type"])
def test_a_carried_fit_result_that_cannot_be_read_is_an_offender_and_carries_no_value(
    case: str,
) -> None:
    """The sweep lists the stored bundle as an offender of the load half, does not crash, and its
    output holds no part of the stored value."""
    raw = json.loads((FIXTURES / "clean.bundle.json").read_text())
    key = next(k for k in raw["resolved_payloads"] if k.startswith("model:"))
    payload = raw["resolved_payloads"][key]
    marker = "SENTINEL-8c41"
    fit = {
        "a-string": marker,
        "a-list": [marker],
        "null": None,
        "an-unknown-model-type": {**payload["fit_result"], "model_type": marker},
    }[case]
    raw["resolved_payloads"][key] = {**payload, "fit_result": fit}
    row = {"slug": "motor-freq", "version": 4, "status": "approved",
           "bundle_hash": raw["content_hash"], "bundle": raw}

    rc, lines = _run([row])

    hits = [line for line in lines if line.startswith("OFFENDER")]
    assert rc != 0
    assert len(hits) == 1
    assert "half=load" in hits[0]
    assert "the stored payload of model:" in hits[0]
    assert all(marker not in line for line in lines)


@pytest.mark.req("FR-188", "FR-240")
def test_a_stored_structure_whose_severity_model_has_an_offset_is_listed() -> None:
    """A version compiled before FR-188's dated line of 2026-12-15 keeps its bundle; the sweep
    lists it by the code, on the loss half, and exits one. The clean capped structure, with only
    its severity model's offset changed."""
    version = _loss_version("severity-offset", "iii_capped_structure")
    severity = version["bundle"]["resolved_payloads"]["model:sev-capped@1"]
    severity["spec"]["offset"] = {
        "kind": "log_column", "column": "exposure_years", "offset_model_ref": None,
    }
    rc, lines = _run([version])
    assert rc == 1
    hit = [line for line in lines if line.startswith("OFFENDER")]
    assert len(hit) == 1
    assert "half=loss" in hit[0]
    assert "SEVERITY_MODEL_OFFSET" in hit[0]
    assert "model:sev-capped@1" in hit[0]
    assert "exposure_years" not in hit[0]
