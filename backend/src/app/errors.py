"""Turning failures into the one error shape the API promises (`00` §5.3, FR-450).

Two rules hold this together:

* Every non-2xx response is a `ProblemDetail`, including the ones FastAPI and Starlette
  raise on their own. A framework default that leaks `{"detail": "..."}` is a second error
  shape, and a client cannot branch on a shape it was not told about.
* Every problem carries the request's `trace_id` (R4, FR-445), so a support
  conversation starts with an identifier rather than a screenshot.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from pydantic_core import PydanticSerializationError
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.observability.logging import get_logger
from app.observability.trace import current_trace_id
from model_schema import FieldError, JobErrorLocation, ProblemDetail
from model_schema.money import DecimalMagnitudeError
from pricing_core.rating.stored_payload import STORED_PAYLOAD_INVALID
from pricing_core.safe_error import (
    CodedError,
    safe_error_detail,
    safe_field_path,
    safe_validation_message,
)

__all__ = [
    "DATA_ERROR_CODES",
    "GOVERNANCE_ERROR_CODES",
    "MODELLING_ERROR_CODES",
    "PLATFORM_ERROR_CODES",
    "RATING_ERROR_CODES",
    "PlatformError",
    "install_error_handlers",
    "is_registered_code",
    "problem_response",
    "unexpected_problem",
]

#: The SQLSTATE `approval_guard()` raises. The migration `a9f3c6d21b87_approval_guard.py`
#: holds the same literal, and a test pins the two.
APPROVAL_GUARD_SQLSTATE: Final = "GP001"

#: PostgreSQL's `deadlock_detected`. It aborts exactly one of the transactions that wait on each
#: other, and the abort is nothing the client did: it is told to try again (#1888 option (d)).
DEADLOCK_SQLSTATE: Final = "40P01"

_log = get_logger("app.errors")

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
_DOC_BASE: Final = "https://docs.gi-pricing.dev/errors/"

#: Error codes owned by `07 — Platform` (§5.1). Kept as a frozenset so a typo raises here
#: rather than reaching a client as an unbranchable code.
PLATFORM_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "UNAUTHENTICATED",
        "TOKEN_EXPIRED",
        "API_KEY_INVALID",
        "API_KEY_EXPIRED",
        "ENVIRONMENT_SCOPE_DENIED",
        # FR-396's workspace selection, and FR-397 (OQ-648, 2026-08-23) the
        # verified `Workspace-Id` header that carries it. Raised by
        # `api.deps._select_workspace`.
        "WORKSPACE_SCOPE_DENIED",
        "WORKSPACE_SELECTION_REQUIRED",
        "JOB_NOT_CANCELLABLE",
        "JOB_RESOURCE_BUDGET_EXCEEDED",
        "JOB_HANDLER_NOT_REGISTERED",
        "JOB_HANDLER_FAILED",
        "IDEMPOTENCY_KEY_CONFLICT",
        "RATE_LIMITED",
        # FR-450 (2026-11-05, FD-1802): a request body past the stated limit, raised by
        # `api.body_limit.BodyLimitMiddleware` and, as an `HTTPException`, through
        # `_STATUS_CODES` below.
        "PAYLOAD_TOO_LARGE",
        "BLOB_NOT_FOUND",
        "SECRET_NOT_FOUND",
        "SETTING_INVALID",
        "PROMOTION_ORDER_VIOLATION",
        "MIGRATION_REQUIRED",
        # `00` §5.4's optimistic concurrency, owned by `07` because FR-450 owns "the API
        # implements `00` §5 exactly". Registered with the first routes that require the
        # header (the model lifecycle, WK-661) rather than when the convention was written —
        # WK-658 and WK-660 both recorded it as still absent, which is what made it findable.
        "CONFLICT_STALE_WRITE",
    }
)

#: Error codes owned by `01 — Data Management` (§5.1).
DATA_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "DATASET_NOT_VALIDATED",
        "DATASET_VERSION_IMMUTABLE",
        "SCHEMA_INFERENCE_CONFLICT",
        "COLUMN_NAME_COLLISION",
        "DIRECT_IDENTIFIER_PRESENT",
        "VALIDATION_HAS_FAILURES",
        "WARN_NOT_ACKNOWLEDGED",
        "ACKNOWLEDGE_FORBIDDEN_ROLE",
        "RULE_NOT_APPROVED",
        "RULE_SEVERITY_DOWNGRADE_FORBIDDEN",
        "RULE_TIMEOUT",
        "ACKNOWLEDGEMENT_ALREADY_RECORDED",
        "REFERENCE_INTERVAL_OVERLAP",
        "REFERENCE_VERSION_NOT_PINNED",
        "SOURCE_UNREACHABLE",
        "REJECT_RATE_EXCEEDED",
        # FR-2188 (#2035): 503 with `Retry-After`. The bounded reader of an upload has its pool
        # and queue full; named for the condition so any bounded upload reader may use it.
        "UPLOAD_READ_BUSY",
        # OQ-563, decided 2026-08-17. Every declared derivation except `split` is
        # refused until it is materialised (FR-78), and the refusal needs its own
        # code rather than `VALIDATION_FAILED`: the request is well formed and will be
        # valid unchanged once the operation is built, which is the opposite of what a
        # validation failure tells a caller.
        "DERIVATION_NOT_MATERIALISED",
        # FD-1415 / RL-1407 (#1070 @24ea2130): an approved rule's dry-run report is its
        # approval evidence, so a new one cannot replace it. Per-artifact, as
        # `DATASET_VERSION_IMMUTABLE` is.
        "RULE_VERSION_IMMUTABLE",
    }
)

#: Error codes owned by `02 — Modelling` (§5.1).
#:
#: **Only the ones something can raise.** `02` §5.1 declares twenty-two; registering all of
#: them would repeat the mistake `01` made with `RULE_TIMEOUT` and `SOURCE_UNREACHABLE` —
#: codes in the catalogue, raised nowhere, indistinguishable from codes that work. The rest
#: arrive with the slices that raise them.
MODELLING_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "FACTOR_PROHIBITED",
        "FACTOR_RESOLUTION_FAILED",
        "BAND_EMPTY",
        "BAND_BELOW_MIN_EXPOSURE",
        "GROUPING_NOT_EXHAUSTIVE",
        # FR-127 / FR-189 `evidence_blob`, 2026-11-17 (#1902): absent and not-readable are one
        # code so a caller cannot probe for a digest in another workspace.
        "EVIDENCE_BLOB_UNREADABLE",
        # FR-109, 2026-11: a chain is checked when it is made, not when it is used.
        "GROUPING_PARENT_NOT_FOUND",
        "GROUPING_CHAIN_LEVELS_MISMATCH",
        # FR-109: a fit whose grouping Factor maps none of its column's values.
        "GROUPING_MAPS_NO_VALUE",
        # FR-109: a value at an ancestor's level of the chain.
        "GROUPING_VALUE_AT_ANCESTOR_LEVEL",
        # FR-106's Bühlmann-Straub arm, 2026-08-22. `GROUPING_NOT_EXHAUSTIVE` is about
        # a mapping that misses an observed level and says nothing a caller of
        # `/groupings/propose` could act on here: the mapping is fine, the *book* cannot
        # support a between-level variance estimate. The two answers are different actions —
        # re-derive the grouping, versus re-run under `limited_fluctuation` — so they are
        # different codes.
        "CREDIBILITY_VARIANCE_NOT_ESTIMABLE",
        "GLM_DID_NOT_CONVERGE",
        "GLM_RANK_DEFICIENT",
        # Raised by `pricing-core` since the spine and **registered only now**: the fit
        # handler maps a `GlmFitError`'s code straight into a `PlatformError`, so a
        # perfectly separated fit raised `ValueError: unknown error code` from inside the
        # error path instead of the named refusal FR-115 promises.
        "GLM_SEPARATION_DETECTED",
        # FR-115 as amended 2026-12-14 (ADR-2190): a GLM fit runs only at its fixed OpenMP
        # pool, and one whose pool cannot be set is refused rather than fitted at an unknown one.
        "GLM_THREAD_POOL_UNSETTABLE",
        "OFFSET_REQUIRED_FOR_FREQUENCY",
        "MODEL_IMMUTABLE",
        # The diagnostics slice. A spec with no `split_ref` has no holdout, so it can
        # produce no diagnostics (FR-183) and therefore cannot reach `fitted`
        # (`02` §4.8) — refused before the fit rather than after it.
        "MODEL_SPLIT_REQUIRED",
        # FR-185's gate half, 2026-08-16. The diagnostic half shipped with the
        # diagnostics slice and this did not — a requirement counted as evidenced because
        # a test marked it, which is the "a marker is a claim, not a proof" trap
        # `CLAUDE.md` §13 names.
        "MODEL_SPEC_EXCEEDS_COMPLEXITY_LIMIT",
        # The comparison slice, 2026-08-17. `02` §5.1 declared no code for it, and
        # `VALIDATION_FAILED` would have done — but "these models cannot be compared" is a
        # state the compare screen branches on, and it has four distinct causes it must be
        # able to tell apart from a malformed request. Added to `02` §5.1's catalogue in the
        # same commit, and raised by `pricing-core` as well as by the platform.
        "MODELS_NOT_COMPARABLE",
        # The GBM slice, 2026-08-17. Every one of these is raised by `pricing-core` and
        # mapped straight into a `PlatformError` by the fit handler — which is exactly the
        # path that raised `ValueError: unknown error code` for `GLM_SEPARATION_DETECTED`
        # until the diagnostics slice noticed. Registering them with the code that raises
        # them, rather than when a caller trips one in production.
        "MONOTONE_CONSTRAINT_CONFLICT",
        "EARLY_STOPPING_REQUIRES_HOLDOUT",
        "OBJECTIVE_NOT_APPLICABLE",
        "OBJECTIVE_NOT_APPROVED",
        "UNSEEN_LEVEL_BEHAVIOUR_REQUIRED",
        # FR-126's own code, and it earns one: "the offset cannot be reconstructed" is
        # a distinct failure from "this frame is missing a feature", and it is the one that
        # would otherwise score silently wrong on both backends.
        "OFFSET_NOT_RECONSTRUCTABLE",
        "GBM_NO_FEATURES",
        "SCORING_FEATURES_MISMATCH",
        "INTERACTION_FEATURE_UNKNOWN",
        "LOSS_TREATMENT_UNIMPLEMENTED",
        # FR-127 items 3 and 10 (Work #1507, slice 3, 2026-12-04): an `excess` treatment on a
        # response it has no meaning on, and a burning-cost `excess` whose frame lacks the
        # claim-count column its average claim is read from.
        "LOSS_TREATMENT_RESPONSE_UNSUPPORTED",
        "LOSS_TREATMENT_CLAIM_COUNT_MISSING",
        # A burning-cost `excess` whose claim-count column holds a null, non-finite, negative or
        # fractional value (FR-127 item 4, VR-ACT-8): a count the fit cannot read.
        "LOSS_TREATMENT_CLAIM_COUNT_INVALID",
        # FR-127 items 2 and 10 (slice 4): a spliced model whose `excess_model` or `exceed_model`
        # is not fitted, is a splice itself, or is not the excess conditional on exceeding.
        "SPLICE_EXCESS_MODEL_INVALID",
        "LOSS_TREATMENT_DIRECT_PIN",
        "LOSS_TREATMENT_MISMATCH",
        # FR-188, dated 2026-12-15 (#2112): the severity model of a `frequency_severity` peril
        # declares an offset; 409 at Peril Structure create, at reconcile and at compile.
        "SEVERITY_MODEL_OFFSET",
        # The transparency slice. `MODEL_ALREADY_TRANSPARENT` is a refusal rather than a
        # no-op on purpose: a GLM approximating itself reports perfect fidelity, and an
        # artifact that satisfies R3 while carrying no information is worse than none.
        "MODEL_NOT_FITTED",
        "MODEL_ALREADY_TRANSPARENT",
        "MODEL_TYPE_UNSUPPORTED",
        "APPROXIMATION_TARGET_NOT_POSITIVE",
        "SHAP_SAMPLE_EMPTY",
        # The custom-objectives slice, 2026-08-18. Six refusals from the fit path, and
        # four that have been reachable since the prediction slice: `predict.py`'s codes go
        # into `PlatformError(exc.code, ...)` through `_unscoreable`, so every one of them
        # was an `unknown error code` waiting in the error path. The invariant test could
        # not see them because it scanned a hand-listed set of exception names that had
        # never gained `PredictionError`; it now derives the set from the module.
        "OBJECTIVE_NOT_SUPPLIED",
        "OBJECTIVE_REF_MISMATCH",
        "OBJECTIVE_RESPONSE_UNDECLARED",
        "OBJECTIVE_REQUIRES_OFFSET",
        "OBJECTIVE_EARLY_STOPPING_UNSUPPORTED",
        "OBJECTIVE_HESSIAN_STRATEGY_UNSUPPORTED",
        "OBJECTIVE_KIND_NOT_ENABLED",
        # FR-145, WK-690 S3 Task 4 (RL-1362 DP-S3-3): the loss is outside §4.6's grammar.
        "OBJECTIVE_GRAMMAR_VIOLATION",
        # FR-146, WK-690 S3 Task 7 (RL-1362 DP-S3-3): a `draft` objective has no passing
        # certificate, so its submission is refused by that name.
        "OBJECTIVE_NOT_CERTIFIED",
        # FR-165, WK-690 S3 Task 6: the fit job surfaces Slice 2's two coded errors.
        "OBJECTIVE_NONFINITE_DERIVATIVE",
        "OBJECTIVE_ROUND_BUDGET_EXCEEDED",
        # #1501 (WK-691), 2026-11-15, on the maintainer's ruling: the two codes of
        # `pricing-core`'s `ProxyAssessmentError` (FR-2138). No route maps them yet.
        "PROXY_REFERENCE_INVALID",
        "PROXY_INPUT_INVALID",
        "MODEL_TERM_UNRESOLVED",
        "MODEL_LINK_UNSUPPORTED",
        "MODEL_OFFSET_MISSING",
        # FR-116, 2026-08-21, the offset-from-another-model slice. The fit job's
        # resolver raises it when `offset_model_ref` names a model that cannot serve as
        # the offset — not fitted, not a GLM, or fitted with a link that is not the new
        # spec's. A ref that names no model at all is `NOT_FOUND`: this code is for the
        # refs that resolve to something, just something unusable.
        "MODEL_OFFSET_REF_INVALID",
        "MODEL_INTERVAL_UNAVAILABLE",
        "MODEL_INTERVAL_PAIR_INVALID",
        # FR-137, 2026-08-19. The surrogate the transparency Job reserves is an
        # ordinary Model, so `POST /api/v1/models` can be handed a spec claiming to
        # approximate anything at all.
        "MODEL_APPROXIMATION_INVALID",
        # The peril-structure slice, 2026-08-18. `02` §5.1 has declared this code since
        # Phase 0 and nothing raised it; `LOSS_TREATMENT_UNIMPLEMENTED` above was
        # registered by the GBM slice for the same reason and is raised for the first time
        # here, by `separate_model`.
        "PERIL_STRUCTURE_RECONCILIATION_FAILED",
        # The custom-metrics slice, 2026-08-19 (FR-162). `METRIC_REF_UNRESOLVED` is
        # raised by this slice's `resolve_ref`; `METRIC_NOT_APPLICABLE` and
        # `METRIC_NOT_FITTABLE` are FR-159's refusals from the GBM fit path (the
        # slice that wires `GbmSpec.eval_metrics`) and are registered here, with the
        # artifact they belong to, rather than left for that slice to discover unregistered
        # the way `GLM_SEPARATION_DETECTED` was.
        "METRIC_REF_UNRESOLVED",
        "METRIC_NOT_APPLICABLE",
        "METRIC_NOT_FITTABLE",
        # The regularisation-and-CV slice, 2026-08-21 (FR-112, FR-182). Raised
        # by `_fit_cv_path` when a fold has no held-out rows (or no training rows) at some
        # alpha on the scanned path — `key_column`/`time_column` skew that a fold count
        # chosen against the whole book does not guarantee against, per fold.
        "GLM_CV_FOLD_EMPTY",
        # GLM_TWEEDIE_POWER_GRID_EDGE (2026-08-21, FR-114): the profile over
        # tweedie.p_grid is maximised at a scan edge, so the estimate would report the
        # scan's boundary as the answer.
        "GLM_TWEEDIE_POWER_GRID_EDGE",
        # The EBM fit slice, 2026-08-21 (FR-140). Raised by `fit_ebm` in two
        # places: its monotone pre-check — a constraint naming an unknown slug, or
        # declaring a direction on a categorical (non-ordinal) feature, is refused
        # as a named code because `interpret` 0.7.8 would silently zero the term
        # instead (dated note in `02` §5.1) — and the fit-backstop, which translates
        # any residual library `ValueError` from the fit into the same named code
        # rather than a stack trace (the FR-115 lesson).
        "EBM_MONOTONE_CONSTRAINT_INCOMPLETE",
        # The EBM transparency slice, 2026-08-22 (FR-174). Raised by
        # `ebm_monotonicity_verified` when a constraint names a feature absent from the
        # fitted tables' `feature_order`: reporting `True`/`False` for a constraint
        # nothing in the tables can evidence would be a made-up monotonicity verdict.
        "EBM_MONOTONE_CONSTRAINT_UNKNOWN",
        # FR-115's remainder, 2026-08-22 (WK-661). `fit_glm` caught only
        # `np.linalg.LinAlgError` around `estimator.fit`, so every other refusal `glum`
        # raises — a Gamma response containing a zero, a negative weight column, an
        # all-zero response — left the worker as a bare `ValueError` and the job stored a
        # stack trace where FR-115 promises a named error. Not folded into
        # `GLM_RANK_DEFICIENT`: that code's message names collinear terms, which is a lie
        # for a response outside the family's domain. The general code alongside the three
        # specific `GLM_*` conditions, the way `VALIDATION_FAILED` sits alongside `01`'s
        # named refusals — glum's own message is carried verbatim in the detail.
        "GLM_FIT_FAILED",
        # FR-111, SL-1675, 2026-10-12. Raised by `pricing-core`'s one weight rule for all
        # three fit arms (GLM, GBM, EBM) when the declared weight column holds a negative,
        # null or non-finite value, or nothing but 0s. Before it, LightGBM fitted on a bad
        # weight silently, XGBoost raised a library error with no code, and the EBM named it
        # `EBM_MONOTONE_CONSTRAINT_INCOMPLETE`; the fit handler maps `exc.code` straight into
        # a `PlatformError`, so an unregistered code would raise from inside the error path.
        "DECLARED_WEIGHT_INVALID",
    }
)

#: Error codes owned by `06 — Governance` (§5.1).
GOVERNANCE_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "PERMISSION_DENIED",
        "SCOPE_DENIED",
        "SUBMITTER_CANNOT_APPROVE",
        # `06` FR-353 as amended 2026-09-28: the approver may not be the version's author,
        # the actor of its creation Audit Event; and a version with no such event is
        # refused rather than approved unchecked.
        "AUTHOR_CANNOT_APPROVE",
        "APPROVAL_AUTHOR_UNRESOLVED",
        # `06` FR-353, added 2026-09-28 (PL-1189, the deputy's decision on audit finding F4):
        # an approver who authored a golden-quote change in the Rating Version's delta.
        "APPROVAL_BY_EVIDENCE_AUTHOR",
        # `06` FR-351: only a version in its review state can be put to a decision. The
        # generic route refuses any other, naming the state; a decision hook refuses too.
        "APPROVAL_SUBJECT_NOT_IN_REVIEW",
        "DUPLICATE_APPROVER",
        "EVIDENCE_INCOMPLETE",
        "POLICY_BELOW_EVIDENCE_FLOOR",
        "CHECKLIST_INCOMPLETE",
        "ARTIFACT_FLAGGED",
        "APPROVAL_PINNED_ARTIFACT_CHANGED",
        "APPROVAL_ALREADY_DECIDED",
        "WITHDRAW_AFTER_DEPLOY_FORBIDDEN",
        "BREAK_GLASS_REASON_REQUIRED",
        "AUDIT_CHAIN_BROKEN",
        # `06` FR-372 and §4.5, dated 2026-12-14: 422. A value in an audit event's `before` or
        # `after` that the record cannot store (a non-finite float, a value that is not JSON); the
        # problem names its path, never the value (NFR-499).
        "AUDIT_VALUE_NOT_REPRESENTABLE",
        # `06` FR-373, #1839: 503. The deployment has no anchor signing key configured: a
        # capability that is absent, not a client error.
        "AUDIT_ANCHOR_KEY_UNCONFIGURED",
        "ATTESTATION_OVERDUE",
        # FR-386. A well-formed reference to an artifact type no module in this
        # build can resolve — `rating_version` has a policy entry and no module
        # because `03` is unbuilt. `07`'s JOB_HANDLER_NOT_REGISTERED settles what is
        # owed: a platform deployable before every kind has an implementation says
        # the capability is absent rather than accepting work it cannot move.
        "ARTIFACT_TYPE_NOT_RESOLVABLE",
        # FR-351, added 2026-09-30 (WK-674 Slice 2a, PL-1303): the database refused a write
        # of `approved` that did not come through the decision path (`approval_guard`).
        "APPROVAL_OUTSIDE_DECISION_PATH",
        # `06` FR-344, added 2026-12-11 (#1494): 409, a custom role's slug is already used in its
        # workspace, a built-in role's slug included.
        "ROLE_ALREADY_EXISTS",
        # `06` FR-345, added 2026-12-14 (#1494, #1980): 409, an identical live role assignment
        # (same workspace, principal, role and scope) already exists.
        "ROLE_ALREADY_ASSIGNED",
        # `06` FR-345 and FR-349, added 2026-12-14 (#1494, #1980): 409, the principal holds the
        # same role at the same scope by a live emergency grant; the detail gives its expiry only.
        "BREAK_GLASS_ALREADY_ACTIVE",
    }
)

#: Error codes owned by `03 — Rating Engine` (§5.1). Raised by the save-time
#: validation of a `RatingAlgorithm` (W9-2) and the bundle compilation (W9-3).
RATING_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "RATING_GRAPH_CYCLIC",
        "RATING_GRAPH_UNRESOLVED_REF",
        "RATING_TYPE_MISMATCH",
        # The four WK-668-confirmed boundary guards, surfaced at save time (W9-2).
        "EXPRESSION_UNGUARDED_DIVISION",
        "EXPRESSION_SCALE_OVERFLOW",
        "EXPRESSION_INVALID_VOCABULARY",
        "EXPRESSION_NON_DETERMINISTIC",
        # Bundle compilation (W9-3).
        "RATING_VERSION_UNPINNED",
        "BUNDLE_COMPILE_FAILED",
        # FR-240 and FR-267 (#1716, #2017): a stored payload of a pinned artifact that no longer
        # validates, at compile and at load, 409 on every route.
        "STORED_ARTIFACT_PAYLOAD_INVALID",
        # A deploy into an approval-gated Environment without an approved, unexecuted
        # Deployment Request (FR-267, `RL-1301` A.5; WK-674 Slice 2).
        "DEPLOY_REQUIRES_APPROVAL",
        # FR-268 (WK-674 Slice 5, PL-1766 D5.9): PREPARE was short, so no Deployment was written.
        "DEPLOY_SWITCH_INCOMPLETE",
        # FR-270 (WK-674 Slice 6, RL-1834 D1): two ranges of a routing rule overlap.
        "DEPLOY_DATE_RANGE_OVERLAP",
        # FR-239 (RL-1379): a compile of a Rating Version that has left `draft`.
        "RATING_VERSION_IMMUTABLE",
        # Rate tables (W10-2), enumerated in 03 §5.1.
        "RATE_TABLE_MISS",
        # FR-234, FR-240 (FD-1648, SL-2020): a rate-table cell the engine's parser cannot read.
        "RATE_TABLE_CELL_UNPARSEABLE",
        # Scoring: an engine failure that is not a table or lookup miss (RL-1313 DP-G4, FR-255).
        "RATING_EVALUATION_FAILED",
        # FR-240 (RL-1329): a clamp the premium ladder cannot place, refused at save and at compile.
        "LADDER_CLAMP_UNPLACEABLE",
        # FR-246 (RL-1519): a step reads a name it does not declare, refused at save and at compile.
        "RATING_STEP_UNDECLARED_READ",
        "RATE_TABLE_INCOMPLETE",
        "RATE_TABLE_KEY_DUPLICATE",
        "PIN_NOT_APPROVED",
        # FR-88 / FR-240 (RL-1470): a `control`-intent Factor in a rateable path,
        # refused at seed and at compile.
        "CONTROL_FACTOR_IN_RATEABLE_PATH",
        # FR-223 at the pin write (RL 9758 item 2) and at compile (limb 2).
        "MODEL_REFERENCE_MODE_INCONSISTENT",
        # FR-222 as amended (WK-1178 A-2, PL-1464): a `model_call`'s `feature_map` names
        # something other than its Model's Factor slugs or offset column, refused at save.
        "MODEL_CALL_FEATURE_MAP_INVALID",
        # FR-222 as amended 2026-10-16 (SL 8071): a `model_call` pinning a GBM fitted on a
        # transformed (non-IDENTITY) Factor, refused at save and at compile.
        "MODEL_CALL_GBM_TRANSFORMED_FACTOR",
        # W10-3C: the save-time seed-lineage equality proof (03 §4.2, FR-234) and
        # the named refusals of the bulk-operation and import operations (03 §5.1).
        "RATE_TABLE_SEED_MISMATCH",
        "NO_RELATIVITIES",
        "FILTER_UNKNOWN_KEY",
        "FLOOR_ABOVE_CAP",
        "REBASE_NO_MATCH",
        "REBASE_AMBIGUOUS",
        "REBASE_ZERO_REFERENCE",
        # FR-233 as amended (SL-2041, FD-2032): the column's value type gives the operation no
        # meaning.
        "BULK_OPERATION_NOT_APPLICABLE",
        "IMPORT_KEY_MISMATCH",
        "IMPORT_TYPE_MISMATCH",
        "IMPORT_PARSE_ERROR",
        # Scoring (WK-671 Task 1.4). All four already owned by `03` §5.1 before this
        # commit — `MODEL_CALL_FAILED` added by RL-877 (PR #368); the other three were
        # already in the spec's owned-code block but never registered here (RL-877's
        # own finding). `score_one` (`pricing_core`) never raises these directly — it
        # cannot import `PlatformError` (`.importlinter`'s `core-has-no-infrastructure`) —
        # it raises a code-named `ValueError`; the mapping to `PlatformError` is Slice 2's.
        "INPUT_CONTRACT_VIOLATION",
        "REFERENCE_LOOKUP_MISS",
        "MODEL_CALL_FAILED",
        "LADDER_RECONCILIATION_FAILED",
        # Scoring (WK-671 Slice 2, RL-880). 409: `POST /api/v1/score` with no
        # `options.rating_version_ref` refuses rather than guessing which version is
        # live, because `live` is a property of a Deployment (FR-238) and that is
        # WK-674's. The branch is permanent, not a stub — after WK-674 it is what an
        # environment holding no Deployment answers. Owned by `03` §5.1.
        "NO_LIVE_RATING_VERSION",
        # Scoring (WK-671 Slice 3 Task 3B, FR-255, RL-889). A `score.batch` Job
        # argument may only lower `rating.batch_abort_failure_rate`'s resolved effective
        # threshold, never raise it; a run whose observed failure rate crosses the
        # effective threshold aborts. Owned by `03` §5.1.
        "BATCH_ABORT_THRESHOLD_ABOVE_SETTING",
        "BATCH_ABORTED",
        # Trace persistence (WK-671 Task 4A, `00` NFR-459, RL-888). Deleting a sampled
        # trace row while it is still inside the ≥ 13-month retention floor is refused;
        # outside the floor it is permitted. `app.platform.traces.delete_trace` is the
        # only raiser.
        "TRACE_RETENTION_FLOOR",
        # Trace persistence (WK-671 Task 4B, RL-862 — trace production moved off the
        # serving request). `app.platform.traces.complete_pending_trace` refuses to fill
        # in a row that is not `pending` — already completed, or never a pending row at
        # all — rather than silently re-running the re-score and orphaning a blob. The
        # only raiser is that function; a re-delivered off-path Job finds the row already
        # `complete`/`mismatch` and this is how it stops rather than doubling the work.
        "TRACE_NOT_PENDING",
        # Golden quotes (WK-672 Slice 1, FR-260). Registered ahead of its raiser: Slice 2
        # builds the promotion-refusal path that raises it.
        "GOLDEN_QUOTE_MISMATCH",
        # Property assertions (WK-672 Slice 3, FR-261). Raised by the `rating.regression`
        # Job handler, which finishes the Job `failed` with it when a property fails; the
        # run row still persists.
        "PROPERTY_ASSERTION_FAILED",
        # Regression Suite declaration (WK-672 Slice 3, FR-261): a `monotone` property whose
        # input or range cannot be swept (absent from the algorithm's input contract, not
        # orderable, no range, empty after the contract's own bounds, or no two-place
        # decimal value) is refused 422 at declaration, and again by the Job handler, so it
        # never reaches a running Job as a raw exception.
        "REGRESSION_PROPERTY_INVALID",
        # Dislocation attribution (WK-673 Slice 4, FR-1397): the Shapley parts of a
        # Dislocation Run do not reconcile to a compared policy's change. Raised by the
        # `dislocation.run` handler from `pricing_core`'s `AttributionError`, which cannot
        # import `PlatformError`. Owned by `03` §5.1.
        "ATTRIBUTION_RECONCILIATION_FAILED",
    }
)

#: Codes raised by the shared request machinery rather than owned by one module.
_GENERIC_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "VALIDATION_FAILED",
        "NOT_FOUND",
        "METHOD_NOT_ALLOWED",
        "INTERNAL_ERROR",
        # FR-21; owned by `00` §5.3's block (audit-docs check 10 reads it there).
        "DECIMAL_OUT_OF_RANGE",
        # FR-420's second line of defence (#1504 D1): `blobs.release` would take a blob's count
        # to 0 while a row `BLOB_OWNERS` can see still names it. An internal invariant breach
        # (500), never a caller's mistake: it is raised only by a writer that failed to take a
        # reference. Deliberately not in a spec's error block (the maintainer's ruling,
        # 2026-11-14): no client can act on it.
        "BLOB_REFERENCE_INVARIANT_BREACHED",
        # The blob collector's refusals (#1504 slice 3b-1, #1855 (iv), (v); FR-420). Each is a
        # rolled-back run in which nothing was deleted. `BLOB_GC_LOCK_TIMEOUT`: a lock was not
        # available within `GC_LOCK_TIMEOUT_S`, which is how a caller that holds an open
        # transaction shows itself. `BLOB_GC_OWNER_APPEARED`: an owner row naming a digest the run
        # deleted committed during the run. `BLOB_GC_CUTOFF_TOO_RECENT`: the database refused a
        # cutoff inside its one-day floor. Raised only by `BlobStore.collect_garbage`, which has
        # no client: a Job that runs it reports the code in its result.
        "BLOB_GC_LOCK_TIMEOUT",
        "BLOB_GC_OWNER_APPEARED",
        "BLOB_GC_CUTOFF_TOO_RECENT",
        # `BLOB_GC_UNNAMED_BLOB`: the function held a blob created before the cutoff whose count is
        # above zero and that no owner place, edge or pin names. An internal invariant check
        # (500): the function never collects such a blob and the rest of the run is committed;
        # the collector then ends the run with this code, carrying the digests (ids only).
        "BLOB_GC_UNNAMED_BLOB",
        # #1888 option (d): PostgreSQL aborted this request's transaction as a deadlock victim.
        # A route answers 409 with it and a Job fails with it; a Job's message says what to check
        # (an earlier step may have committed) before the Job is submitted again. Nothing is
        # retried automatically, and a Job's `retryable` stays False (it says whether the
        # platform will try again).
        "CONCURRENT_WRITE_RETRY",
        # `03` FR-240's bundle comparison at load (#1907): the bundle a Rating Version names does
        # not match the hash recorded for it. An internal integrity error (500), recorded in
        # prose in `03` FR-267, never in a spec's client-facing error block.
        "BUNDLE_HASH_MISMATCH",
    }
)

_KNOWN_CODES: Final[frozenset[str]] = (
    PLATFORM_ERROR_CODES
    | GOVERNANCE_ERROR_CODES
    | DATA_ERROR_CODES
    | MODELLING_ERROR_CODES
    | RATING_ERROR_CODES
    | _GENERIC_ERROR_CODES
)


def is_registered_code(code: str) -> bool:
    """Whether `code` is enumerated in a module's catalogue, the check `PlatformError` applies."""
    return code in _KNOWN_CODES


def _type_uri(code: str) -> str:
    return _DOC_BASE + code.lower().replace("_", "-")


def build_location(
    code: str, location: JobErrorLocation | Mapping[str, str] | None
) -> JobErrorLocation | None:
    """A refusal's location as a `JobErrorLocation`, or None with one warning when it cannot be
    built (the bound, the character rule, a bad reference). Applied where a `PlatformError` is
    built and again where the worker stores it on the Job (`worker.tasks.execute_job`), so a
    location set on an error by plain assignment is held to the same rules. An existing
    `JobErrorLocation` is checked like a mapping, by its dump: an instance made with
    `model_construct`, or copied with `model_copy(update=...)`, was never validated."""
    if location is None:
        return None
    # `warnings=False`: this is a sink and must never raise; pydantic warns when it dumps a field of
    # the wrong type, and under warnings-as-errors that warning would be the very escape it closes.
    candidate = (
        location.model_dump(warnings=False) if isinstance(location, JobErrorLocation) else location
    )
    try:
        return JobErrorLocation.model_validate(candidate)
    except ValidationError as exc:
        # A dropped location is not silent. The line names the code and the DECLARED keys that
        # did not fit; an undeclared key is counted, never named (a key is the raise site's
        # own text, and no value or message is read: only each error's `loc`).
        _log.warning(
            "a refusal's location was dropped: code=%s keys=%s",
            code,
            ",".join(JobErrorLocation.refused_keys(exc)) or "(none)",
        )
        return None


class PlatformError(Exception):
    """An expected failure with a stable code, renderable as a problem response.

    Deliberately not a subclass of `HTTPException`: the code — not the status — is the
    contract, and several codes share a status.
    """

    def __init__(
        self,
        code: str,
        title: str,
        status_code: int,
        detail: str | None = None,
        *,
        errors: tuple[FieldError, ...] = (),
        headers: Mapping[str, str] | None = None,
        location: JobErrorLocation | Mapping[str, str] | None = None,
    ) -> None:
        if code not in _KNOWN_CODES:
            raise ValueError(
                f"unknown error code {code!r}. Codes are enumerated in the owning spec's "
                "Interfaces section; add it there before raising it."
            )
        super().__init__(detail or title)
        self.code = code
        self.title = title
        self.status_code = status_code
        self.detail = detail
        self.errors = errors
        #: Response headers the handler writes with the problem (FR-452's `Retry-After`).
        self.headers = dict(headers) if headers else {}
        #: Where in the caller's own artifact the refusal points (#1917). Read only by the Job
        #: worker, which stores it in `JobError.location`; `to_problem` does not render it, so a
        #: request's problem response is unchanged. A raise site passes a mapping and the build
        #: happens here: a location is an aid, so one that cannot be built is dropped (with a
        #: warning naming the code and the declared keys) and the refusal keeps its code (a
        #: `ValidationError` from the raise site would turn it into `JOB_HANDLER_FAILED`).
        self.location = build_location(code, location)

    def to_problem(self, instance: str | None = None) -> ProblemDetail:
        return ProblemDetail(
            type=_type_uri(self.code),
            title=self.title,
            status=self.status_code,
            code=self.code,
            detail=self.detail,
            instance=instance,
            errors=self.errors,
            trace_id=current_trace_id(),
        )


def problem_response(problem: ProblemDetail) -> JSONResponse:
    """Render a problem as `application/problem+json`, as RFC 9457 requires."""
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(mode="json", exclude_none=True),
        media_type=PROBLEM_MEDIA_TYPE,
    )


async def _handle_platform_error(request: Request, exc: PlatformError) -> JSONResponse:
    response = problem_response(exc.to_problem(instance=request.url.path))
    response.headers.update(exc.headers)
    return response


def _field_error_message(err: Mapping[str, Any]) -> str:
    """`FieldError.message` for one pydantic error, with no submitted value in it (NFR-499).

    `pricing_core.safe_error.safe_validation_message` keeps fixed-text types, an
    `InputFreeError`'s authored text and the authored texts of the request-common types; anything
    else, which a validator may have filled with the value it was given, is replaced by a fixed
    text naming the error type (DP-7 (a); FD-1589 row 8).
    """
    message = safe_validation_message(err)
    if message is not None:
        return message
    return f"The value is not valid ({str(err['type']).upper()})."


async def _handle_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Render FastAPI's request-validation failure as a problem with field-level errors.

    FR-403's principle applies to synchronous rejections too: a deterministic failure
    should name the field, so the UI can mark it rather than showing a banner.
    """
    field_errors = tuple(
        FieldError(
            # The leading location segment ('body', 'query') is dropped, and a key the sender
            # chose inside a body is shown as `<key>` (NFR-499).
            field=safe_field_path(err["loc"]),
            code=str(err["type"]).upper().replace(".", "_"),
            message=_field_error_message(err),
        )
        for err in exc.errors()
    )
    problem = ProblemDetail(
        type=_type_uri("VALIDATION_FAILED"),
        title="Request validation failed",
        status=status.HTTP_422_UNPROCESSABLE_ENTITY,
        code="VALIDATION_FAILED",
        detail=f"{len(field_errors)} field(s) failed validation.",
        instance=request.url.path,
        errors=field_errors,
        trace_id=current_trace_id(),
    )
    return problem_response(problem)


_STATUS_CODES: Final[dict[int, tuple[str, str]]] = {
    status.HTTP_404_NOT_FOUND: ("NOT_FOUND", "Resource not found"),
    status.HTTP_405_METHOD_NOT_ALLOWED: ("METHOD_NOT_ALLOWED", "Method not allowed"),
    status.HTTP_413_CONTENT_TOO_LARGE: ("PAYLOAD_TOO_LARGE", "Request body too large"),
}


async def _handle_http_exception(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    """Convert framework-raised HTTP errors into problems.

    Without this, a 404 from the router returns `{"detail": "Not Found"}` — a second error
    shape, with no code and no `trace_id`.
    """
    code, title = _STATUS_CODES.get(exc.status_code, ("INTERNAL_ERROR", "Request failed"))
    problem = ProblemDetail(
        type=_type_uri(code),
        title=title,
        status=exc.status_code,
        code=code,
        detail=str(exc.detail) if exc.detail else None,
        instance=request.url.path,
        trace_id=current_trace_id(),
    )
    return problem_response(problem)


async def _handle_database_error(request: Request, exc: DBAPIError) -> JSONResponse:
    """Name the one database refusal that has a code; leave every other to the backstop.

    **500, not 403 or 409.** `approval_guard()` is a backstop: every path that legitimately
    writes `approved` enters the decision flag, so no client request can reach this refusal
    and a client is not the party at fault. Reaching it means our own code wrote `approved`
    outside the decision path, which is a defect, and a 403 would disguise it as a
    permission problem. The code is kept so the defect is named, and it is logged at ERROR
    with the table and ref from the trigger's DETAIL. The response text is fixed: the
    driver's message can carry bound values.

    **A deadlock is a conflict to send again, not a defect** (#1888 option (d)): SQLSTATE `40P01`
    answers 409 `CONCURRENT_WRITE_RETRY`, and nothing is retried by the platform, so no handler
    re-runs and no side effect repeats. It is logged at WARNING so the refusals can be counted.
    """
    sqlstate = getattr(exc.orig, "sqlstate", None)
    if sqlstate == DEADLOCK_SQLSTATE:
        _log.warning("a write was refused as a deadlock", extra={"path": request.url.path})
        conflict = PlatformError(
            "CONCURRENT_WRITE_RETRY",
            "The write conflicted with another one",
            status.HTTP_409_CONFLICT,
            "Another request was writing the same data at the same time and this one lost. "
            "Nothing was written. Send the request again.",
        ).to_problem(instance=request.url.path)
        return problem_response(conflict)
    if sqlstate != APPROVAL_GUARD_SQLSTATE:
        raise exc
    detail = getattr(exc.orig, "detail", None) or getattr(
        getattr(exc.orig, "__cause__", None), "detail", None
    )
    _log.error(
        "approval_guard refused a write of approved outside the decision path",
        extra={"guard_detail": detail, "path": request.url.path},
    )
    problem = PlatformError(
        "APPROVAL_OUTSIDE_DECISION_PATH",
        "Approval was written outside the decision path",
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        "The platform wrote an approved state outside the approval decision path (06 FR-351). "
        "This is a defect, not a permission problem. Quote the trace id when reporting it.",
    ).to_problem(instance=request.url.path)
    return problem_response(problem)


def unexpected_problem(instance: str | None = None) -> ProblemDetail:
    """The problem returned for an unhandled exception.

    The message is deliberately fixed. An exception string can carry a connection URL or a
    row of data, and R3 puts secrets out of API responses; the `trace_id` is how the
    detail is retrieved, from logs the operator can see and the caller cannot.

    Built here but rendered by `TraceMiddleware`, because Starlette's own
    `ServerErrorMiddleware` — where an app-level `Exception` handler is installed — sits
    *outside* every user middleware. By the time it runs, the trace context has been reset
    and the id is gone from precisely the response that most needs it.
    """
    return ProblemDetail(
        type=_type_uri("INTERNAL_ERROR"),
        title="Internal server error",
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="INTERNAL_ERROR",
        detail="The request failed unexpectedly. Quote the trace id when reporting it.",
        instance=instance,
        trace_id=current_trace_id(),
    )


async def _handle_coded_error(request: Request, exc: CodedError) -> JSONResponse:
    """A stored payload that no longer validates is a 409 on every route that reads one (`03`
    FR-240); any other `CodedError` is re-raised to `TraceMiddleware`, which logs it."""
    code, separator, detail = safe_error_detail(exc).partition(": ")
    if separator and code == STORED_PAYLOAD_INVALID:
        return await _handle_platform_error(
            request, PlatformError(code, "Stored Artifact Payload Invalid", 409, detail)
        )
    raise exc  # `TraceMiddleware` logs it with its trace id and answers the fixed 500


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Backstop for an exception raised outside `TraceMiddleware`'s reach."""
    return problem_response(unexpected_problem(request.url.path))


async def _handle_serialization_error(
    request: Request, exc: PydanticSerializationError
) -> JSONResponse:
    """FR-21: a value past the write bound is a coded 422; any other serialisation fault is a 500.

    Validation takes any exponent, so a caller can submit a value that cannot be written.
    The problem names no value (NFR-499).
    """
    # The match is on pydantic's message text because pydantic_core does not chain `__cause__`
    # through FastAPI's serialiser (`__cause__` is None; only the type name and message survive).
    # Fragile by that known cause, not by choice; pinned by `test_decimal_write_bound.py`.
    if not (
        isinstance(exc.__cause__, DecimalMagnitudeError)
        or f"{DecimalMagnitudeError.__name__}:" in str(exc)
    ):
        return await _handle_unexpected(request, exc)
    return problem_response(
        ProblemDetail(
            type=_type_uri("DECIMAL_OUT_OF_RANGE"),
            title="Decimal out of range",
            status=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="DECIMAL_OUT_OF_RANGE",
            detail="An exact decimal has an exponent beyond 308 in either "
            "direction and cannot be written.",
            instance=request.url.path,
            trace_id=current_trace_id(),
        )
    )


def install_error_handlers(app: FastAPI) -> None:
    """Register the handlers that make every error path produce a `ProblemDetail`."""
    app.add_exception_handler(PlatformError, _handle_platform_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _handle_validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)  # type: ignore[arg-type]
    app.add_exception_handler(DBAPIError, _handle_database_error)  # type: ignore[arg-type]
    app.add_exception_handler(PydanticSerializationError, _handle_serialization_error)  # type: ignore[arg-type]
    app.add_exception_handler(CodedError, _handle_coded_error)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _handle_unexpected)
