"""A coded refusal on a quote-input path names no quote input (NFR-499, RL-917).

`pricing_core`'s raise sites are held by
`packages/pricing-core/tests/test_quote_input_raise_sites.py`.
This file holds the backend half: every `PlatformError(` / `_raise_named(` / `CodedError(` under
`backend/src/app/**` whose code is a quote-input code, or is
not a literal (so could be one), is enumerated by AST and pinned to **the expressions it
interpolates**. A site whose message gains an expression (`f"{stats}"`) fails here until the new
expression is reviewed as input-free and listed. The file set is derived by glob, so a new file is
covered by default (maintainer, 2026-09-29, Q889-a, widened by Q889-c to all of `app`). The code
may be positional or the `code=` keyword, and keyword arguments (`detail=`) are read too.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_GLOBS = ("backend/src/app/**/*.py",)
#: Files the globs match and the census leaves out, each with why. Empty: none needs leaving out.
_EXCLUDED: dict[str, str] = {}
_MUST_BE_IN_SCOPE = (
    "backend/src/app/worker/rating_handlers.py",
    "backend/src/app/worker/model_handlers.py",
    "backend/src/app/worker/data_handlers.py",
    "backend/src/app/worker/rate_table_handlers.py",
    "backend/src/app/worker/scoring_handlers.py",
    "backend/src/app/worker/trace_handlers.py",
)
_CALLEES = ("PlatformError", "_raise_named", "CodedError")
#: The codes a quote input can reach: `pricing-core`'s four per-quote codes, the ladder check,
#: and the batch run's two (their message states a failure rate from a batch of quotes).
_QUOTE_INPUT_CODES = frozenset({
    "INPUT_CONTRACT_VIOLATION", "RATE_TABLE_MISS", "REFERENCE_LOOKUP_MISS", "MODEL_CALL_FAILED",
    "LADDER_RECONCILIATION_FAILED", "BATCH_ABORTED", "BATCH_ABORT_THRESHOLD_ABOVE_SETTING",
})
_DYNAMIC = "<dynamic>"

_Key = tuple[str, str, str]


def _files() -> list[Path]:
    found = {p for pattern in _GLOBS for p in _ROOT.glob(pattern) if "__pycache__" not in p.parts}
    return sorted(p for p in found if p.relative_to(_ROOT).as_posix() not in _EXCLUDED)


def _interpolated(node: ast.expr) -> set[str]:
    """The non-literal expressions an argument is built from."""
    if isinstance(node, ast.Constant):
        return set()
    if isinstance(node, ast.JoinedStr):
        found: set[str] = set()
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                found.add(ast.unparse(part.value))
        return found
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _interpolated(node.left) | _interpolated(node.right)
    if isinstance(node, ast.IfExp):
        return _interpolated(node.body) | _interpolated(node.orelse)
    return {ast.unparse(node)}


def _sites(source: str, name: str) -> dict[_Key, set[str]]:
    found: dict[_Key, set[str]] = {}

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _CALLEES
        ):
            keyword_code = next((k.value for k in node.keywords if k.arg == "code"), None)
            first = node.args[0] if node.args else keyword_code
            if first is None:
                code = ""  # not a coded raise: nothing to pin (an exception's own `code` attribute)
            elif isinstance(first, ast.Constant) and isinstance(first.value, str):
                code = first.value if first.value in _QUOTE_INPUT_CODES else ""
            else:
                code = _DYNAMIC
            if code:
                exprs: set[str] = set()
                rest = node.args[1:] if node.args else []
                for argument in [*rest, *(k.value for k in node.keywords if k.arg != "code")]:
                    exprs |= _interpolated(argument)
                found.setdefault((name, function, code), set()).update(exprs)
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), "<module>")
    return found


def _census() -> dict[_Key, frozenset[str]]:
    total: dict[_Key, set[str]] = {}
    for path in _files():
        name = path.relative_to(_ROOT).as_posix()
        for key, exprs in _sites(path.read_text(encoding="utf-8"), name).items():
            total.setdefault(key, set()).update(exprs)
    return {key: frozenset(exprs) for key, exprs in total.items()}


#: (file, function, code) -> (the expressions its message and arguments interpolate, why each is
#: input-free). A quote-input code's message states a count, a threshold or a ref, never a value.
_SITES: dict[_Key, tuple[frozenset[str], str]] = {
    ("backend/src/app/api/body_limit.py", "_refuse", _DYNAMIC): (
        frozenset({
            "_TITLE", "status.HTTP_413_CONTENT_TOO_LARGE", "too_large_detail(limit, upload=upload)",
        }),
        "the 413 title constant, the status, and the route's configured byte limit; no quote input",
    ),
    ("backend/src/app/errors.py", "_handle_coded_error", _DYNAMIC): (
        frozenset({"detail"}),
        "reached only for a `CodedError` whose code is `STORED_ARTIFACT_PAYLOAD_INVALID`: its "
        "detail names the stored artifact and the shape it failed, never a stored or quoted value "
        "(NFR-499)",
    ),
    ("backend/src/app/api/score.py", "_as_platform_error", _DYNAMIC): (
        frozenset({
            "_PER_QUOTE_STATUS", "code.replace('_', ' ').title()", "detail or None",
            "_LADDER_REFUSAL_STATUS", "detail", "_LADDER_REFUSAL_NOTE",
        }),
        "reached only for a `CodedError` (by class): its detail is the input-free coded message, "
        "and the title is the code. The `LADDER_RECONCILIATION_FAILED` branch (RL-1346) adds a "
        "fixed status and a fixed sentence to `build_scoring_result`'s clause, rung names and "
        "minor-unit differences",
    ),
    ("backend/src/app/api/score.py", "_naming_side", _DYNAMIC): (
        frozenset({"detail", "problem.status_code", "problem.title"}),
        "re-wraps a `PlatformError` `_as_platform_error` built, prefixing `base` or `comparison`",
    ),
    # SL-1740: the `_unauthenticated` helper's site is gone, not its refusals. Every 401 is
    # still raised, now as `raise AuthenticationFailed(...)` (auth/service.py:178, 244, 253,
    # 257, 265, 269, 277), whose fixed detail is built once in `AuthenticationFailed.__init__`
    # via `super().__init__` (an attribute call, outside `_CALLEES`); no interpolation.
    ("backend/src/app/platform/bundle_hydration.py", "_refuse", _DYNAMIC): (
        frozenset({"LOAD_GUARD_CODES[code]", "content_hash", "ref", "refusal"}),
        "WK-2113 S3: the 409 for a stored bundle that prices on a `control` Factor, and (#1741) "
        "for one that prices a GLM level its Factor cannot produce. `LOAD_GUARD_CODES[code]`: the "
        "409's fixed title, a constant mapping keyed by the two load-guard codes, no input; "
        "`refusal` for `MODEL_TERM_UNRESOLVED` is the text after the code from `_glm_scorer`'s "
        "load-time check: the Bundle ref, the term and the Factor slug, authored identifiers "
        "(test_bundle_hydration.py::test_every_load_guard_code_is_a_409_and_one_audit_event). "
        "NFR-499's own "
        "words: \"quote inputs are never logged in full outside sampled traces, which are "
        "access-controlled\", and, in its 2026-08-30 clarification, \"A full quote input may be "
        "held only in an access-controlled artifact this specification names for that purpose, "
        "and those are sampled traces (FR-259) and Golden Quotes (FR-260)\" (the third store, "
        "FR-1221's regression case store, is its 2026-09-28 clarification). A quote input is "
        "therefore the risk values a request carries in `inputs`; none of the three reaches the "
        "message. `content_hash`: the stored Bundle's own sha256, read from the stored version, "
        "a digest of authored pins and never request data. `refusal`: the text after the code of "
        "`pricing_core`'s `CONTROL_FACTOR_IN_RATEABLE_PATH`, built at `refuse_control_in_features` "
        "(and `check_rateable_intent`) from a model ref, a fitted feature name and a Factor or "
        "operand slug@version, authored identifiers that "
        "packages/pricing-core/tests/test_quote_input_raise_sites.py already pins input-free. "
        "`ref`: the caller's rating-version reference. It IS echoed in the message, and that is "
        "allowed: it is supplied by the caller (`options.rating_version_ref`) but is parsed by "
        "`ArtifactRef.parse` to the form {type}:{slug}@{version}, anything else is refused "
        "before this site, so it is an identifier, not an input value",
    ),
    ("backend/src/app/platform/jobs.py", "transition", _DYNAMIC): (
        frozenset({"row.status.value", "to_status.value"}),
        "two Job status names",
    ),
    ("backend/src/app/platform/prediction.py", "_refuse_booleans", _DYNAMIC): (
        frozenset({"column", "index", "reader"}),
        "the offset column or a Factor's source column the model spec names (configuration, not"
        " a quote input), the row's position in the request, and a fixed reason naming the"
        " Factor's slug; never the row's value",
    ),
    ("backend/src/app/platform/prediction.py", "_unscoreable", _DYNAMIC): (
        frozenset({"str(exc)"}),
        "`ModellingError`/`PredictionError` on the synchronous model-prediction path"
        " (test_error_sinks.py `_SINKS`)",
    ),
    ("backend/src/app/platform/rate_tables.py", "_edit_failure", _DYNAMIC): (
        frozenset({"errors", "len(errors)"}),
        "a manual edit's refusal: `errors` are the field errors, whose value issues name the table "
        "key and the submitted value (pricing configuration, the caller's own edit, not a quote "
        "input under NFR-499; ruled in the maintainer's 2026-10-10 22:16:18 BST entry in "
        "`to-lead.md`); `len(errors)` is a count",
    ),
    ("backend/src/app/platform/rate_tables.py", "_load_table", "RATE_TABLE_MISS"): (
        frozenset({"slug"}),
        "an artifact slug the caller named in the path; a rate-table lookup, not a per-quote miss",
    ),
    ("backend/src/app/platform/rate_tables.py", "_load_version", "RATE_TABLE_MISS"): (
        frozenset({"slug", "version_number"}),
        "an artifact slug and version number; not a per-quote miss",
    ),
    ("backend/src/app/platform/rate_tables.py", "_map_operation_error", _DYNAMIC): (
        frozenset({"code.replace('_', ' ').title()", "detail"}),
        "a rate-table bulk operation's own named refusal (test_error_sinks.py `_SINKS`)",
    ),
    ("backend/src/app/platform/rate_tables.py", "_resolve_baseline", "RATE_TABLE_MISS"): (
        frozenset({"version"}),
        "a baseline version number; not a per-quote miss",
    ),
    ("backend/src/app/platform/rate_tables.py", "bulk_operation", "RATE_TABLE_MISS"): (
        frozenset({"slug"}),
        "an artifact slug; not a per-quote miss",
    ),
    ("backend/src/app/platform/rating_algorithms.py", "raise_first_issue", _DYNAMIC): (
        frozenset(
            {
                "issue.code.replace('_', ' ').title()",
                "issue.message",
                "(FieldError(field=where or 'algorithm', code=issue.code, message=issue.message),)",
            }
        ),
        "save-time graph-validation issues about an algorithm's own nodes; errors[] carries the"
        " step and field (the caller's own artifact; a keyed map's key may appear);"
        " no quote is involved",
    ),
    ("backend/src/app/platform/rating_versions.py", "compile_refusal", _DYNAMIC): (
        frozenset({
            "code.replace('_', ' ').title()", "detail",
            "_COMPILE_REFUSAL_STATUS.get(code, 422)",
        }),
        "compile time: an artifact-level error from `compile_bundle`"
        " (test_error_sinks.py `_SINKS`)",
    ),
    ("backend/src/app/platform/transformations.py", "_refuse", _DYNAMIC): (
        frozenset({"str(exc)", "title"}),
        "a dataset transformation's named refusal (test_error_sinks.py `_SINKS`);"
        " Dataset Version path",
    ),
    ("backend/src/app/platform/transformations.py", "_require_chain", _DYNAMIC): (
        frozenset({"str(refused)"}),
        "a Grouping's chain refusal at creation (FR-109): `str(refused)` is one of the three texts"
        " of `check_grouping_chain`, which name the Grouping's slug, its parent's slug and version"
        " and a count, never a level (test_error_sinks.py `_SINKS`; sentinel test"
        " packages/pricing-core/tests/test_groupings.py::"
        "test_every_text_of_the_chain_refusal_names_the_groupings_and_a_count_never_a_level);"
        " the 422 of POST /groupings, an author path, no Quote Context",
    ),
    ("backend/src/app/worker/model_handlers.py", "_compare", _DYNAMIC): (
        frozenset({"str(exc)"}),
        "`ModellingError` on the model path (test_error_sinks.py `_SINKS`); no Quote Context",
    ),
    ("backend/src/app/worker/model_handlers.py", "_fit", _DYNAMIC): (
        # safe_error_detail: ValidationError bounds/fixed text, a CodedError's str, else "" --
        # pricing_core/safe_error.py:180-186; the maintainer's 2026-10-17 ~18:57 ruling (SL-1734).
        frozenset({"safe_error_detail(exc)", "spec.model_type", "str(exc)"}),
        "a named fit refusal on the model path (test_error_sinks.py `_SINKS`); no Quote Context",
    ),
    ("backend/src/app/worker/model_handlers.py", "_transparency", _DYNAMIC): (
        frozenset({"str(exc)"}),
        "a `GlmFitError` of the GLM approximation's fit or of its type-III refits, on the model"
        " path (test_error_sinks.py `_SINKS`); no Quote Context",
    ),
    ("backend/src/app/worker/model_handlers.py", "_grouping_refusal", _DYNAMIC): (
        frozenset({"model_type", "safe_error_detail(exc)"}),
        "a fit whose Grouping Factor maps none of its column, or meets a value at an ancestor's"
        " level (FR-109), as a 409: `model_type` is in the title, not the detail, and is one of"
        " four fixed strings, `Literal[\"glm\", \"xgboost\", \"lightgbm\", \"ebm\"]` on the"
        " discriminated `ModelSpec` arms (model_schema/modelling.py:1150, 1493, 1595), never an"
        " author's text; `safe_error_detail` keeps only a `CodedError`'s own input-free text,"
        " which names the Factor, the Grouping refs and a count or the column, never a level"
        " (sentinel test"
        " packages/pricing-core/tests/test_grouping_chain_resolution.py::"
        "test_the_refusal_resolve_factor_columns_raises_names_no_level); the worker's fit path"
        ", no Quote Context",
    ),
    ("backend/src/app/worker/model_handlers.py", "_offset_refusal", _DYNAMIC): (
        frozenset({"detail"}),
        "a fixed sentence whose next step is chosen by the code (`_next_step`); the code is"
        " exc.code; never the exception's text (stored on the Job); FR-2143",
    ),
    ("backend/src/app/worker/model_handlers.py", "_all_rows_refusal", _DYNAMIC): (
        frozenset({"detail"}),
        "a fixed sentence formatted from the exception's `partition` and `count` attributes (a"
        " name and a count, never a level or a value); never the exception's text (stored on"
        " the Job); FR-2143",
    ),
    ("backend/src/app/worker/model_handlers.py", "_diagnostics_refusal", _DYNAMIC): (
        frozenset({"detail"}),
        "a fixed sentence whose next step is chosen by the code (`_next_step`); the code is"
        " exc.code; never the exception's text (stored on the Job); FR-2143",
    ),
    ("backend/src/app/worker/model_handlers.py", "_backtest_refusal", _DYNAMIC): (
        frozenset({"detail"}),
        "a fixed sentence whose next step is chosen by the code (`_next_step`); the code is"
        " exc.code; names the backtest data; never the exception's text (stored on the Job);"
        " FR-2143",
    ),
    ("backend/src/app/worker/model_handlers.py", "_reconcile", _DYNAMIC): (
        frozenset({"str(exc)"}),
        "`ModellingError` on the peril-reconciliation path (test_error_sinks.py `_SINKS`)",
    ),
    ("backend/src/app/worker/rating_handlers.py", "_rating_regression", _DYNAMIC): (
        frozenset({"failed_golden", "failed_props", "ref", "run.suite_ref", "saved.id"}),
        "golden-quote and property NAMES the suite's author wrote, a version ref and two ids",
    ),
    ("backend/src/app/worker/scoring_handlers.py", "_effective_threshold",
     "BATCH_ABORT_THRESHOLD_ABOVE_SETTING"): (
        frozenset({"requested", "workspace_threshold"}),
        "two failure-rate thresholds, both numbers the caller and the workspace set",
    ),
    ("backend/src/app/worker/scoring_handlers.py", "_score_one_ref", "BATCH_ABORTED"): (
        frozenset({"effective_threshold", "ref", "stats.failure_rate"}),
        "an observed failure rate, the threshold and the version ref; never a row's value",
    ),
    ("backend/src/app/platform/dislocation_runs.py", "estimate_for_spec", _DYNAMIC): (
        frozenset({"exc.code.replace('_', ' ').title()", "safe_error_text(exc)"}),
        "an `AttributionError` from `derive_changes` (WK-673 Slice 4, 03 §5.1): the title is its "
        "code, one of three fixed names, and the detail is `safe_error_text(exc)`. "
        "`AttributionError` is a `CodedError` (FD-1578), so the detail keeps its message, which "
        "names the derived change ids and no quote id or policy figure (NFR-499)",
    ),
    ("backend/src/app/platform/perils.py", "_refuse_loss_treatment_mismatch", _DYNAMIC): (
        frozenset({"detail"}),
        "a `CodedError` from `check_loss_treatment_route` (by class), read through "
        "`coded_job_error`: its code (a registered one) and its own message, which names a peril, "
        "model refs and a field (`kind`, `cap_minor`, `restoration_loading`), never a cap, a "
        "loading or a quote value (NFR-499; ADR-2179). It can also be `loss_treatment_of`'s "
        "`BUNDLE_COMPILE_FAILED: a model's loss_treatment is not valid: ...` for a stored "
        "treatment that does not validate; its tail is `safe_error_detail` of the "
        "`ValidationError` (field paths and the validator's fixed text, never the input; "
        "the sentinel test in test_peril_loss_treatment_mismatch.py). Any other exception, and "
        "a code the catalogue does not register, is not turned into this 409",
    ),
    ("backend/src/app/platform/perils.py", "_refuse_severity_offset", _DYNAMIC): (
        frozenset({"detail", "title"}),
        "a `CodedError` read through `coded_job_error` (by class): `refuse_severity_offset`'s "
        "`SEVERITY_MODEL_OFFSET` (`02` FR-188, dated 2026-12-15, #2112), whose message names a "
        "peril, a model ref and `offset`, never the column or the model the offset names, nor a "
        "quote value (NFR-499); or `loss_treatment_of`'s `BUNDLE_COMPILE_FAILED` for a stored "
        "treatment that does not validate, as at `_refuse_loss_treatment_mismatch`. The detail is "
        "that message; the title is one of two fixed strings, chosen by the code",
    ),
    ("backend/src/app/worker/dislocation_handlers.py", "_dislocation_run", _DYNAMIC): (
        frozenset({"exc.code.replace('_', ' ').title()", "safe_error_text(exc)"}),
        "an `AttributionError` from `attribute` (WK-673 Slice 4, 03 §5.1): the title is its code, "
        "one of three fixed names, and the detail is `safe_error_text(exc)`. `AttributionError` "
        "is a `CodedError` (FD-1578), so the detail keeps its message; `attribute`'s per-policy "
        "messages name the derived change ids and no quote id or policy figure (NFR-499)",
    ),
}


@pytest.mark.req("NFR-499")
def test_the_derived_scope_holds_every_worker_handler() -> None:
    in_scope = {p.relative_to(_ROOT).as_posix() for p in _files()}
    assert set(_MUST_BE_IN_SCOPE) <= in_scope
    worker = _ROOT / "backend/src/app/worker"
    on_disk = {p.relative_to(_ROOT).as_posix() for p in worker.glob("*.py")}
    assert on_disk <= in_scope


@pytest.mark.req("NFR-499")
def test_every_quote_input_coded_raise_site_in_the_backend_is_accounted_for() -> None:
    assert _census() == {key: exprs for key, (exprs, _) in _SITES.items()}, (
        "a quote-input `PlatformError`/`_raise_named` site was added, moved, or now interpolates "
        "a new expression: review that it names no quote input, then list it in _SITES"
    )


@pytest.mark.req("NFR-499")
def test_the_backend_guard_sees_an_injected_leak_and_an_injected_site() -> None:
    """Positive control on a source that is not in the repository."""
    clean = (
        "def f(stats):\n"
        "    raise PlatformError('BATCH_ABORTED', 't', 422, f'rate {stats.failure_rate}')\n"
    )
    leaky = clean.replace("{stats.failure_rate}", "{stats.failure_rate} {stats}")
    assert _sites(clean, "x.py") == {("x.py", "f", "BATCH_ABORTED"): {"stats.failure_rate"}}
    assert _sites(leaky, "x.py") == {
        ("x.py", "f", "BATCH_ABORTED"): {"stats.failure_rate", "stats"}
    }
    dynamic = "def g(exc):\n    raise PlatformError(exc.code, 't', 409, str(exc))\n"
    assert _sites(dynamic, "x.py") == {("x.py", "g", _DYNAMIC): {"str(exc)"}}
    keyword = (
        "def k(s):\n"
        "    raise PlatformError(code='BATCH_ABORTED', title='t', status_code=422, detail=f'{s}')\n"
    )
    assert _sites(keyword, "x.py") == {("x.py", "k", "BATCH_ABORTED"): {"s"}}
    other = "def h():\n    raise PlatformError('NOT_FOUND', 't', 404, 'x')\n"
    assert _sites(other, "x.py") == {}
