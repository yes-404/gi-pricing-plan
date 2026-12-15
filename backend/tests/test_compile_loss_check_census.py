"""ADR-2179: which `compile_bundle` callers may skip the loss-treatment check, by name.

`compile_bundle(..., check_loss_treatment=False)` skips the one check that a model with a loss
treatment is priced only through a Peril Structure that states the same treatment. Only a
recompile for analysis of a version that already has a stored Bundle may pass it. Every other
caller passes nothing, so the check is on. This is a census of the source: a caller that passes
the flag anywhere else, or as anything but the literal `False`, is a failure, and each allowed
site must still hold the stored-Bundle precondition beside its call.

`check_input_types=False` (FR-240, #2121) skips the `model_call` input-type check for the same
recompile, and is held by the same census: an allowed site passes both flags, as literals.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE_GLOBS = ("backend/src/**/*.py", "packages/*/src/**/*.py", "scripts/*.py")

#: (file, enclosing function) of each site that passes `check_loss_treatment=False`, and the
#: text its function must hold: the proof that the version already has a stored Bundle.
ALLOWED_OFF = {
    ("backend/src/app/worker/dislocation_handlers.py", "preload"): "_require_stored_bundle(",
    (
        "backend/src/app/worker/dislocation_handlers.py",
        "_exact_twin",
    ): "_require_stored_bundle(",
    ("packages/pricing-core/src/pricing_core/rating/analysis.py", "attribute"): (
        "baseline.bundle is None"
    ),
}
#: Product sites that compile and store a Bundle, and must keep the check on.
STORING_SITE = "backend/src/app/platform/rating_versions.py"
#: The `compile_bundle` keywords that skip a check, each only for a recompile for analysis.
ANALYSIS_FLAGS = ("check_loss_treatment", "check_input_types")


def _is_compile_bundle(call: ast.Call) -> bool:
    func = call.func
    return (isinstance(func, ast.Name) and func.id == "compile_bundle") or (
        isinstance(func, ast.Attribute) and func.attr == "compile_bundle"
    )


class _Calls(ast.NodeVisitor):
    """Each `compile_bundle` call with the function that most closely encloses it."""

    def __init__(self) -> None:
        self.stack: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        self.found: list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, ast.Call]] = []

    def _enter(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _enter  # noqa: N815
    visit_AsyncFunctionDef = _enter  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:
        if _is_compile_bundle(node) and self.stack:
            self.found.append((self.stack[-1], node))
        self.generic_visit(node)


def census(sources: dict[str, str]) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """Every `compile_bundle` call as (file, enclosing function, passes False), and the
    problems found: a flag that is not the literal `False`, or that is not allow-listed, or an
    allowed site whose stored-Bundle precondition is missing."""
    calls: list[tuple[str, str, bool]] = []
    problems: list[str] = []
    for path, text in sources.items():
        visitor = _Calls()
        visitor.visit(ast.parse(text))
        for func, node in visitor.found:
            flags = [k for k in node.keywords if k.arg in ANALYSIS_FLAGS]
            off = bool(flags)
            where = f"{path}:{node.lineno} {func.name}"
            if flags:
                for flag in flags:
                    value = flag.value
                    if not (isinstance(value, ast.Constant) and value.value is False):
                        problems.append(f"{where}: {flag.arg} not the literal False")
                missing = sorted(set(ANALYSIS_FLAGS) - {flag.arg for flag in flags})
                if missing:
                    problems.append(f"{where}: does not pass {', '.join(missing)}")
                needle = ALLOWED_OFF.get((path, func.name))
                if needle is None:
                    problems.append(f"{where}: not an allowed site")
                elif needle not in (ast.get_source_segment(text, func) or ""):
                    problems.append(f"{where}: precondition {needle!r} missing")
            calls.append((path, func.name, off))
    return calls, problems


def _product_sources() -> dict[str, str]:
    files = sorted({p for pattern in SOURCE_GLOBS for p in ROOT.glob(pattern)})
    return {str(p.relative_to(ROOT)): p.read_text() for p in files}


@pytest.mark.req("FR-240")
def test_only_the_named_analysis_recompiles_skip_the_loss_treatment_check() -> None:
    calls, problems = census(_product_sources())
    assert problems == []
    off = sorted((path, name) for path, name, passes_false in calls if passes_false)
    assert off == sorted(ALLOWED_OFF)


@pytest.mark.req("FR-240")
def test_the_census_finds_the_product_call_sites() -> None:
    calls, _ = census(_product_sources())
    product = [c for c in calls if not c[0].startswith("scripts/")]
    assert len(product) >= 4  # a walk that finds nothing proves nothing
    storing = [off for path, _, off in calls if path == STORING_SITE]
    assert storing == [False]


@pytest.mark.req("FR-240")
def test_a_third_caller_that_passes_false_is_listed() -> None:
    planted = {
        "backend/src/app/worker/elsewhere.py": (
            "async def run(v, r):\n"
            "    return await compile_bundle(v, r, check_loss_treatment=False)\n"
        )
    }
    _, problems = census(planted)
    assert problems
    assert "elsewhere.py" in problems[0]


@pytest.mark.req("FR-240")
def test_a_flag_that_is_not_the_literal_false_is_listed() -> None:
    path = "backend/src/app/worker/dislocation_handlers.py"
    planted = {
        path: (
            "async def preload(v, r, flag):\n"
            "    _require_stored_bundle(v)\n"
            "    return await compile_bundle(v, r, check_loss_treatment=flag)\n"
        )
    }
    _, problems = census(planted)
    assert any("not the literal False" in p for p in problems)


@pytest.mark.req("FR-240")
def test_an_allowed_site_without_its_stored_bundle_precondition_is_listed() -> None:
    path = "backend/src/app/worker/dislocation_handlers.py"
    planted = {
        path: (
            "async def preload(v, r):\n"
            "    return await compile_bundle(v, r, check_loss_treatment=False)\n"
        )
    }
    _, problems = census(planted)
    assert any("precondition" in p for p in problems)


@pytest.mark.req("FR-240")
def test_an_analysis_site_that_skips_only_one_check_is_listed() -> None:
    path = "backend/src/app/worker/dislocation_handlers.py"
    planted = {
        path: (
            "async def preload(v, r):\n"
            "    _require_stored_bundle(v)\n"
            "    return await compile_bundle(v, r, check_input_types=False)\n"
        )
    }
    _, problems = census(planted)
    assert any("does not pass check_loss_treatment" in p for p in problems)
