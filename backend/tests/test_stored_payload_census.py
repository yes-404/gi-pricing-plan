"""FR-240 (#1716, #2017): every validating call in the modules that read a pinned artifact's
stored payload goes through `pricing_core.rating.stored_payload.validated`, or is listed here
with the reason it is not such a read. The census names its roots; a new bare call in any of
them fails it."""

# ruff: noqa: E501

from __future__ import annotations

import ast
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
#: The roots: the compile and load code in `pricing-core`, and all of the backend. Each is
#: scanned recursively, every `.py` in it. A module that reads a pinned artifact's stored payload
#: belongs under one of them.
ROOTS = ("packages/pricing-core/src/pricing_core/rating", "backend/src")
HELPER = "packages/pricing-core/src/pricing_core/rating/stored_payload.py"
VALIDATING = {"model_validate", "model_validate_json", "validate_python", "validate_json"}

_REASONS = (
    "a request, a job or a row of the module's own artifact, read by its own routes: not a pinned payload of a bundle",
    "a request's or a row's reference string",
    "a request's payload, a reference string or a certificate row: not the objective's payload",
    "a request's reference",
    'a run row read for provenance',
    "a request's parameters, a reference, or a field of a version row: the definition is read through the helper",
    'a submitted algorithm or draft (request input), or a reference string',
    "a rating-version, regression-suite, regression-run or dislocation-run row or a reference string: not a pinned artifact's payload",
    'a submitted sub-graph body (request input)',
    'the analysis path, outside compile and load',
    'a row of the stored analysis table',
    'quote-time read of a structure `load_bundle` already validated through `step_model_refs`',
    "a scoring-log row's reference",
)
_TABLE: tuple[tuple[int, str, str, tuple[str, ...]], ...] = (
    (0, 'backend/src/app/api/approvals.py', 'submit_for_approval', ('ArtifactRef',)),
    (0, 'backend/src/app/api/artifacts.py', 'artifact_history', ('ArtifactRef',)),
    (0, 'backend/src/app/api/audit.py', '_record', ('Principal',)),
    (0, 'backend/src/app/api/datasets.py', '_version_schema', ('DatasetVersion',)),
    (0, 'backend/src/app/api/models.py', 'get_regression_run_cases', ('CasesLog',)),
    (0, 'backend/src/app/api/models.py', 'propose_banding', ('BandingProposal',)),
    (0, 'backend/src/app/api/models.py', 'propose_grouping', ('GroupingProposal',)),
    (0, 'backend/src/app/api/regression_suites.py', 'create_regression_suite_version', ('RegressionSuiteContent',)),
    (0, 'backend/src/app/data/ingestion.py', 'correct_schema', ('BlobRef',)),
    (0, 'backend/src/app/errors.py', 'build_location', ('JobErrorLocation',)),
    (0, 'backend/src/app/platform/approvals.py', 'decide', ('ArtifactRef',)),
    (0, 'backend/src/app/platform/approvals.py', 'policy_for', ('ApprovalPolicy',)),
    (0, 'backend/src/app/platform/audit.py', '_history_entry', ('Principal', 'StatusTransition')),
    (0, 'backend/src/app/platform/audit.py', 'verify_range', ('Principal',)),
    (0, 'backend/src/app/platform/backtests.py', 'to_backtest', ('BacktestSummary',)),
    (0, 'backend/src/app/platform/comparison.py', 'to_comparison', ('ComparisonSummary',)),
    (0, 'backend/src/app/platform/datasets.py', 'to_schema', ('DataDictionaryEntry',)),
    (0, 'backend/src/app/platform/deployments.py', '_to_request', ('DeploymentRequestEvidence',)),
    (0, 'backend/src/app/platform/deployments.py', 'deploy', ('DeploymentRequestEvidence',)),
    (0, 'backend/src/app/platform/diagnostics.py', 'to_diagnostics', ('Diagnostics',)),
    (0, 'backend/src/app/platform/diff_cache.py', 'get', ('RateTableDiff',)),
    (0, 'backend/src/app/platform/jobs.py', 'to_schema', ('JobResult', 'Principal', 'Progress', 'RetryState')),
    (0, 'backend/src/app/platform/metrics.py', '_validated', ('CustomMetric',)),
    (0, 'backend/src/app/platform/metrics.py', 'apply_approval_decision', ('ArtifactRef',)),
    (0, 'backend/src/app/platform/metrics.py', 'resolve_ref', ('ArtifactRef',)),
    (0, 'backend/src/app/platform/metrics.py', 'to_certificate', ('MetricCertificate',)),
    (0, 'backend/src/app/platform/metrics.py', 'to_metric', ('CustomMetric',)),
    (0, 'backend/src/app/platform/model_specs.py', '_profile', ('Profile',)),
    (1, 'backend/src/app/platform/modelling.py', 'apply_approval_decision', ('ArtifactRef',)),
    (1, 'backend/src/app/platform/modelling.py', 'resolve_offset_model', ('ArtifactRef',)),
    (2, 'backend/src/app/platform/objectives.py', '_validated', ('CustomObjective',)),
    (2, 'backend/src/app/platform/objectives.py', 'apply_approval_decision', ('ArtifactRef',)),
    (2, 'backend/src/app/platform/objectives.py', 'resolve_ref', ('ArtifactRef',)),
    (2, 'backend/src/app/platform/objectives.py', 'to_certificate', ('ObjectiveCertificate',)),
    (3, 'backend/src/app/platform/perils.py', 'apply_approval_decision', ('ArtifactRef',)),
    (0, 'backend/src/app/platform/profiles.py', 'latest_profile', ('Profile',)),
    (0, 'backend/src/app/platform/profiles.py', 'load_profile', ('Profile',)),
    (4, 'backend/src/app/platform/provenance.py', '_read', ('read_cls',)),
    (4, 'backend/src/app/platform/provenance.py', 'dislocation_run_read', ('DislocationRun',)),
    (4, 'backend/src/app/platform/provenance.py', 'regression_run_read', ('RegressionRun',)),
    (5, 'backend/src/app/platform/rate_tables.py', '_dispatch_operation', ('FloorAndCapParameters', 'RebaseToLevelParameters', 'UpliftByFilterParameters', 'UpliftTableParameters')),
    (5, 'backend/src/app/platform/rate_tables.py', '_key_takes_the_seed', ('ArtifactRef',)),
    (5, 'backend/src/app/platform/rate_tables.py', '_load_cells_of', ('BlobRef',)),
    (5, 'backend/src/app/platform/rate_tables.py', '_read_cells', ('RateTableDiffCell',)),
    (5, 'backend/src/app/platform/rate_tables.py', '_stored_version', ('RateTableVersion',)),
    (5, 'backend/src/app/platform/rate_tables.py', '_to_version', ('SeededFrom',)),
    (5, 'backend/src/app/platform/rate_tables.py', 'diff_from_artifact', ('RateTableDiff',)),
    (6, 'backend/src/app/platform/rating_algorithms.py', '_accepted_feature_map_values', ('ArtifactRef',)),
    (6, 'backend/src/app/platform/rating_algorithms.py', '_parse_algorithm', ('RatingAlgorithm',)),
    (6, 'backend/src/app/platform/rating_algorithms.py', 'validate_draft', ('RatingAlgorithm',)),
    (7, 'backend/src/app/platform/rating_versions.py', '_algorithm_of', ('ArtifactRef',)),
    (7, 'backend/src/app/platform/rating_versions.py', '_approximation_gate', ('DislocationRun',)),
    (7, 'backend/src/app/platform/rating_versions.py', '_baseline', ('ArtifactRef', 'GoldenQuoteCheck')),
    (7, 'backend/src/app/platform/rating_versions.py', '_dislocation_baseline', ('ArtifactRef',)),
    (7, 'backend/src/app/platform/rating_versions.py', '_golden_quote_delta', ('GoldenQuoteChange', 'GoldenQuoteChangeStep')),
    (7, 'backend/src/app/platform/rating_versions.py', '_golden_quote_gate', ('ArtifactRef', 'RegressionSuiteContent')),
    (7, 'backend/src/app/platform/rating_versions.py', '_quotes', ('RegressionSuiteContent',)),
    (7, 'backend/src/app/platform/rating_versions.py', '_rate_table_pins', ('Pins',)),
    (7, 'backend/src/app/platform/rating_versions.py', 'apply_approval_decision', ('ArtifactRef',)),
    (7, 'backend/src/app/platform/rating_versions.py', 'draft_change_summary_for', ('ArtifactRef',)),
    (7, 'backend/src/app/platform/rating_versions.py', 'golden_quote_delta_authors', ('GoldenQuoteCheck',)),
    (7, 'backend/src/app/platform/rating_versions.py', 'to_schema', ('ArtifactRef', 'BundleMetadata', 'Pins', 'RatingVersionEvidence')),
    (0, 'backend/src/app/platform/regression_runs.py', 'list_runs', ('RegressionRunSummary',)),
    (0, 'backend/src/app/platform/regression_suites.py', '_validate_properties', ('InputContractField',)),
    (0, 'backend/src/app/platform/regression_suites.py', 'to_schema', ('RegressionSuite',)),
    (0, 'backend/src/app/platform/routing.py', '_to_rule', ('RoutedRange',)),
    (0, 'backend/src/app/platform/routing.py', 'select_range', ('RoutedRange',)),
    (8, 'backend/src/app/platform/sub_graphs.py', 'create_sub_graph', ('SubGraphCreate',)),
    (8, 'backend/src/app/platform/sub_graphs.py', 'create_version', ('SubGraphBody',)),
    (0, 'backend/src/app/platform/traces.py', 'read_trace', ('Trace',)),
    (0, 'backend/src/app/platform/transparency.py', 'to_artifact', ('TransparencyArtifact',)),
    (0, 'backend/src/app/platform/validation.py', 'acknowledge', ('ValidationReport',)),
    (0, 'backend/src/app/platform/validation.py', 'load_report', ('ValidationReport',)),
    (0, 'backend/src/app/platform/validation_rules.py', 'apply_approval_decision', ('ArtifactRef',)),
    (0, 'backend/src/app/platform/validation_rules.py', 'to_schema', ('ValidationRule',)),
    (0, 'backend/src/app/worker/dislocation_handlers.py', '_dislocation_run', ('DislocationSpec',)),
    (0, 'backend/src/app/worker/dislocation_handlers.py', 'persist', ('DislocationRun',)),
    (0, 'backend/src/app/worker/model_handlers.py', '_certify', ('SamplingSpec',)),
    (0, 'backend/src/app/worker/rating_handlers.py', 'prepare', ('ArtifactRef',)),
    (0, 'backend/src/app/worker/scoring_handlers.py', '_score_batch_handler', ('ArtifactRef',)),
    (0, 'backend/src/app/worker/trace_handlers.py', 'work', ('ArtifactRef', 'QuoteContext')),
    (9, 'packages/pricing-core/src/pricing_core/rating/analysis.py', '_resolve_algorithm', ('RatingAlgorithm',)),
    (10, 'packages/pricing-core/src/pricing_core/rating/analysis.py', '_score_pass', ('LadderRung',)),
    (12, 'packages/pricing-core/src/pricing_core/rating/score.py', '_row_to_ctx', ('ArtifactRef',)),
)

#: (repo-relative file, function, receiver) -> why the call is not a read of a pinned artifact's
#: stored payload. Keyed by function, so a new bare call in an allowlisted file still fails.
NOT_COVERED: dict[tuple[str, str, str], str] = {
    (path, function, receiver): _REASONS[reason]
    for reason, path, function, receivers in _TABLE
    for receiver in receivers
}


def _calls(source: str) -> list[tuple[str, str, int]]:
    """(enclosing function, receiver, line) of every validating call."""
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in VALIDATING
        ):
            scope: ast.AST = node
            function = "<module>"
            while scope in parents:
                scope = parents[scope]
                if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
                    function = scope.name
                    break
            found.append((function, ast.unparse(node.func.value), node.lineno))
    return found


def _files(base: Path) -> list[Path]:
    return [p for root in ROOTS for p in sorted((base / root).rglob("*.py"))]


def _uncovered(base: Path) -> list[str]:
    out = []
    for path in _files(base):
        rel = path.relative_to(base).as_posix()
        if rel == HELPER:
            continue
        out += [
            f"{rel}:{function}:{receiver}:{line}"
            for function, receiver, line in _calls(path.read_text())
            if (rel, function, receiver) not in NOT_COVERED
        ]
    return out


@pytest.mark.req("FR-240")
def test_no_bare_validation_of_a_stored_payload_is_left_in_the_census_roots() -> None:
    assert _uncovered(ROOT) == []
    present = {
        (p.relative_to(ROOT).as_posix(), function, receiver)
        for p in _files(ROOT)
        for function, receiver, _ in _calls(p.read_text())
    }
    assert set(NOT_COVERED) <= present, "an allowlisted call no longer exists: remove its entry"


def _copy_roots(tmp_path: Path) -> None:
    for root in ROOTS:
        shutil.copytree(ROOT / root, tmp_path / root, ignore=shutil.ignore_patterns("__pycache__"))


@pytest.mark.req("FR-240")
def test_a_planted_bare_validation_in_a_third_module_turns_the_census_red(tmp_path: Path) -> None:
    """A module that is neither compile, runtime nor hydration: `app/platform/traces.py`."""
    _copy_roots(tmp_path)
    with (tmp_path / "backend/src/app/platform/traces.py").open("a") as handle:
        handle.write("\n_X = SomeAlias.model_validate({})\n_Y = ADAPTER.validate_python(1)\n")
    assert [f.rsplit(":", 1)[0] for f in _uncovered(tmp_path)] == [
        "backend/src/app/platform/traces.py:<module>:SomeAlias",
        "backend/src/app/platform/traces.py:<module>:ADAPTER",
    ]


@pytest.mark.req("FR-240")
def test_a_new_bare_validation_with_an_allowlisted_receiver_in_an_allowlisted_file_is_found(
    tmp_path: Path,
) -> None:
    """The key is the function: `ArtifactRef` is allowlisted in `rating_versions.py` for its own
    functions, and a new function that validates a stored payload with it is still found."""
    _copy_roots(tmp_path)
    target = tmp_path / "backend/src/app/platform/rating_versions.py"
    with target.open("a") as handle:
        handle.write("\n\ndef _planted(row):\n    return ArtifactRef.model_validate(row.x)\n")
    assert [f.rsplit(":", 1)[0] for f in _uncovered(tmp_path)] == [
        "backend/src/app/platform/rating_versions.py:_planted:ArtifactRef"
    ]


# -- no broad handler re-codes the owned refusal (FR-240, #1716) -------------------------------
#
# The refusal is a `CodedError` and so a `ValueError`: a handler for either, around a read of a
# stored payload, would answer it under another code. Each such handler is either listed here
# with what it does with the refusal, or passes it on first (`except CodedError: raise`).
#: The calls that read a stored payload or run a load or compile that does.
_READS = {
    "validated", "stored_payload", "stored_field", "stored_fit_result",
    "compile_bundle", "load_bundle", "check_rateable_intent", "hydrate", "load_stored_bundle",
}
_BROAD = {"ValueError", "Exception", "BaseException", "CodedError"}
#: (file, function) -> what the handler does with the owned refusal.
RECODING_HANDLERS: dict[tuple[str, str], str] = {
    ("backend/src/app/platform/bundle_hydration.py", "load_stored_bundle"): "the load guard: the refusal is answered 409 under its own code and recorded",
    ("backend/src/app/platform/bundle_hydration.py", "hydrate"): "the load guard: the refusal is answered 409 under its own code and recorded",
    ("backend/src/app/platform/bundle_hydration.py", "revalidate"): "the load guard: the refusal is answered 409 under its own code and recorded",
    ("backend/src/app/platform/rating_versions.py", "compile_rating_version"): "`compile_refusal` answers the refusal 409 under its own code",
    ("packages/pricing-core/src/pricing_core/rating/analysis.py", "attribute"): "OPEN: the subset compile answers the refusal as `BUNDLE_COMPILE_FAILED` of an `AttributionError`; the file is outside the paths this Work may change, so the maintainer decides",
}


def _passes_on_first(handlers: list[ast.ExceptHandler], index: int) -> bool:
    """An earlier `except CodedError: raise` in the same `try` lets the refusal through."""
    return any(
        isinstance(h.type, ast.Name)
        and h.type.id == "CodedError"
        and len(h.body) == 1
        and isinstance(h.body[0], ast.Raise)
        and h.body[0].exc is None
        for h in handlers[:index]
    )


def _recoding_handlers(root: Path) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for rel in ROOTS:
        for path in sorted((root / rel).rglob("*.py")):
            tree = ast.parse(path.read_text())
            parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Try):
                    continue
                reads = {
                    c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
                    for stmt in node.body
                    for c in ast.walk(stmt)
                    if isinstance(c, ast.Call)
                } & _READS
                if not reads:
                    continue
                for index, handler in enumerate(node.handlers):
                    caught = (
                        {"<bare>"}
                        if handler.type is None
                        else {
                            t.id if isinstance(t, ast.Name) else getattr(t, "attr", "")
                            for t in (
                                handler.type.elts
                                if isinstance(handler.type, ast.Tuple)
                                else [handler.type]
                            )
                        }
                    )
                    if not (caught & (_BROAD | {"<bare>"})) or _passes_on_first(node.handlers, index):
                        continue
                    if len(handler.body) == 1 and isinstance(handler.body[0], ast.Raise) and handler.body[0].exc is None:
                        continue  # a bare re-raise changes nothing
                    cursor: ast.AST = node
                    while cursor in parents and not isinstance(cursor, ast.FunctionDef | ast.AsyncFunctionDef):
                        cursor = parents[cursor]
                    function = getattr(cursor, "name", "<module>")
                    found.add((path.relative_to(root).as_posix(), function))
    return found


@pytest.mark.req("FR-240")
def test_no_broad_handler_around_a_stored_payload_read_re_codes_the_owned_refusal() -> None:
    found = _recoding_handlers(ROOT)
    unlisted = sorted(found - set(RECODING_HANDLERS))
    assert unlisted == [], (
        "a handler for ValueError, CodedError or Exception around a read of a stored payload "
        "would answer the owned refusal under another code: pass it on first "
        "(`except CodedError: raise`) or list the handler in RECODING_HANDLERS with what it does"
    )
    assert set(RECODING_HANDLERS) <= found, "a listed handler no longer exists: remove its entry"


@pytest.mark.req("FR-240")
def test_a_planted_handler_that_re_codes_the_refusal_turns_the_census_red(tmp_path: Path) -> None:
    _copy_roots(tmp_path)
    with (tmp_path / "backend/src/app/platform/traces.py").open("a") as handle:
        handle.write(
            "\n\ndef _planted(row):\n    try:\n        return validated(M, row)\n"
            "    except ValueError:\n        return None\n"
        )
    assert ("backend/src/app/platform/traces.py", "_planted") in _recoding_handlers(tmp_path)
