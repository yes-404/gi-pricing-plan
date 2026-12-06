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
    'quote-time read of a structure `load_bundle` already validated through `step_model_refs`',
    'a row of the stored analysis table',
    'the analysis path, outside compile and load',
    "a scoring-log row's reference",
    "a request, a job or a row of the module's own artifact, read by its own routes: not a pinned payload of a bundle",
    "a request's or a row's reference, or a model row read by the modelling routes",
    "a request's reference, or the approval check on a stored structure row's perils",
    'a run row read for provenance',
    'the saved algorithm row, read by its own routes at save time: not a compile or load read',
    'a rating-version, regression or dislocation row, or a reference string: not a pinned payload',
    'the sub-graph row, read by its own routes',
    'the Banding or Grouping row, read by its own routes',
)
_TABLE: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (0, 'packages/pricing-core/src/pricing_core/rating/runtime.py', ('PerilStructure',)),
    (1, 'packages/pricing-core/src/pricing_core/rating/analysis.py', ('LadderRung',)),
    (2, 'packages/pricing-core/src/pricing_core/rating/analysis.py', ('RatingAlgorithm',)),
    (3, 'packages/pricing-core/src/pricing_core/rating/score.py', ('ArtifactRef',)),
    (4, 'backend/src/app/api/approvals.py', ('ArtifactRef',)),
    (4, 'backend/src/app/api/artifacts.py', ('ArtifactRef',)),
    (4, 'backend/src/app/api/audit.py', ('Principal',)),
    (4, 'backend/src/app/api/datasets.py', ('DatasetVersion',)),
    (4, 'backend/src/app/api/models.py', ('BandingProposal', 'CasesLog', 'GroupingProposal', 'MODEL_SPEC_ADAPTER')),
    (4, 'backend/src/app/api/regression_suites.py', ('RegressionSuiteContent',)),
    (4, 'backend/src/app/data/ingestion.py', ('BlobRef',)),
    (4, 'backend/src/app/errors.py', ('JobErrorLocation',)),
    (4, 'backend/src/app/platform/approvals.py', ('ApprovalPolicy', 'ArtifactRef')),
    (4, 'backend/src/app/platform/audit.py', ('Principal', 'StatusTransition')),
    (4, 'backend/src/app/platform/backtests.py', ('BacktestSummary', 'MODEL_SPEC_ADAPTER')),
    (4, 'backend/src/app/platform/comparison.py', ('ComparisonSummary',)),
    (4, 'backend/src/app/platform/datasets.py', ('DataDictionaryEntry',)),
    (4, 'backend/src/app/platform/deployments.py', ('DeploymentRequestEvidence',)),
    (4, 'backend/src/app/platform/diagnostics.py', ('Diagnostics', 'MODEL_SPEC_ADAPTER')),
    (4, 'backend/src/app/platform/diff_cache.py', ('RateTableDiff',)),
    (4, 'backend/src/app/platform/jobs.py', ('JobResult', 'Principal', 'Progress', 'RetryState')),
    (4, 'backend/src/app/platform/metrics.py', ('ArtifactRef', 'CustomMetric', 'MetricCertificate')),
    (4, 'backend/src/app/platform/model_specs.py', ('Profile',)),
    (5, 'backend/src/app/platform/modelling.py', ('ArtifactRef', 'FIT_RESULT_ADAPTER', 'MODEL_SPEC_ADAPTER')),
    (4, 'backend/src/app/platform/objectives.py', ('ArtifactRef', 'CustomObjective', 'ObjectiveCertificate')),
    (6, 'backend/src/app/platform/perils.py', ('ArtifactRef', 'PerilComponent')),
    (4, 'backend/src/app/platform/prediction.py', ('FIT_RESULT_ADAPTER', 'MODEL_SPEC_ADAPTER')),
    (4, 'backend/src/app/platform/profiles.py', ('Profile',)),
    (7, 'backend/src/app/platform/provenance.py', ('DislocationRun', 'RegressionRun', 'read_cls')),
    (4, 'backend/src/app/platform/rate_tables.py', ('ArtifactRef', 'BlobRef', 'FloorAndCapParameters', 'RateTable', 'RateTableDiff', 'RateTableDiffCell', 'RateTableVersion', 'RebaseToLevelParameters', 'SeededFrom', 'UpliftByFilterParameters', 'UpliftTableParameters')),
    (8, 'backend/src/app/platform/rating_algorithms.py', ('ArtifactRef', 'MODEL_SPEC_ADAPTER', 'PerilComponent', 'RatingAlgorithm')),
    (9, 'backend/src/app/platform/rating_versions.py', ('ArtifactRef', 'BundleMetadata', 'DislocationRun', 'GoldenQuoteChange', 'GoldenQuoteChangeStep', 'GoldenQuoteCheck', 'Pins', 'RatingAlgorithm', 'RatingVersionEvidence', 'RegressionSuiteContent')),
    (4, 'backend/src/app/platform/regression_runs.py', ('RegressionRunSummary',)),
    (4, 'backend/src/app/platform/regression_suites.py', ('InputContractField', 'RegressionSuite')),
    (4, 'backend/src/app/platform/routing.py', ('RoutedRange',)),
    (10, 'backend/src/app/platform/sub_graphs.py', ('SubGraph', 'SubGraphBody', 'SubGraphCreate')),
    (4, 'backend/src/app/platform/traces.py', ('Trace',)),
    (11, 'backend/src/app/platform/transformations.py', ('Banding', 'Grouping')),
    (4, 'backend/src/app/platform/transparency.py', ('TransparencyArtifact',)),
    (4, 'backend/src/app/platform/validation.py', ('ValidationReport',)),
    (4, 'backend/src/app/platform/validation_rules.py', ('ArtifactRef', 'ValidationRule')),
    (4, 'backend/src/app/worker/dislocation_handlers.py', ('DislocationRun', 'DislocationSpec')),
    (4, 'backend/src/app/worker/model_handlers.py', ('FIT_RESULT_ADAPTER', 'MODEL_SPEC_ADAPTER', 'SamplingSpec')),
    (4, 'backend/src/app/worker/rating_handlers.py', ('ArtifactRef',)),
    (4, 'backend/src/app/worker/scoring_handlers.py', ('ArtifactRef',)),
    (4, 'backend/src/app/worker/trace_handlers.py', ('ArtifactRef', 'QuoteContext')),
)

#: (repo-relative file, receiver) -> why the call is not a read of a pinned artifact's stored
#: payload in the compile or load path.
NOT_COVERED: dict[tuple[str, str], str] = {
    (path, receiver): _REASONS[reason] for reason, path, receivers in _TABLE for receiver in receivers
}


def _calls(source: str) -> list[tuple[str, int]]:
    return [
        (ast.unparse(node.func.value), node.lineno)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in VALIDATING
    ]


def _files(base: Path) -> list[Path]:
    return [p for root in ROOTS for p in sorted((base / root).rglob("*.py"))]


def _uncovered(base: Path) -> list[str]:
    out = []
    for path in _files(base):
        rel = path.relative_to(base).as_posix()
        if rel == HELPER:
            continue
        out += [
            f"{rel}:{receiver}:{line}"
            for receiver, line in _calls(path.read_text())
            if (rel, receiver) not in NOT_COVERED
        ]
    return out


@pytest.mark.req("FR-240")
def test_no_bare_validation_of_a_stored_payload_is_left_in_the_census_roots() -> None:
    assert _uncovered(ROOT) == []
    present = {
        (p.relative_to(ROOT).as_posix(), r) for p in _files(ROOT) for r, _ in _calls(p.read_text())
    }
    assert set(NOT_COVERED) <= present, "an allowlisted call no longer exists: remove its entry"


@pytest.mark.req("FR-240")
def test_a_planted_bare_validation_in_a_third_module_turns_the_census_red(tmp_path: Path) -> None:
    """A module that is neither compile, runtime nor hydration: `app/platform/traces.py`."""
    for root in ROOTS:
        shutil.copytree(
            ROOT / root, tmp_path / root, ignore=shutil.ignore_patterns("__pycache__")
        )
    with (tmp_path / "backend/src/app/platform/traces.py").open("a") as handle:
        handle.write("\n_X = SomeAlias.model_validate({})\n_Y = ADAPTER.validate_python(1)\n")
    assert [f.rsplit(":", 1)[0] for f in _uncovered(tmp_path)] == [
        "backend/src/app/platform/traces.py:SomeAlias",
        "backend/src/app/platform/traces.py:ADAPTER",
    ]
