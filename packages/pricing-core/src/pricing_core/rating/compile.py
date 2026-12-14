"""Save-time validation of a `RatingAlgorithm` (03 §5.2, slice W9-2).

`validate_algorithm` returns a list of `ValidationIssue`s for everything the shape
itself cannot refuse: result-type compatibility (FR-227), deterministic evaluation
(FR-216) and the four WK-668-confirmed boundary guards — integer minor units
(FR-273), guarded division (FR-274), the decimal scale cap (FR-275) and
the engine vocabulary (FR-276).

The graph invariants (acyclic, fully connected, every `consumes` resolved) are enforced
by the `RatingAlgorithm` shape's own validator (W9-1); the API maps those refusals to
`RATING_GRAPH_CYCLIC` / `RATING_GRAPH_UNRESOLVED_REF`. This module adds the checks that
need the expression text and the engine.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, NoReturn, Protocol

import zen
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    field_serializer,
    model_serializer,
)

from model_schema.modelling import Banding, Factor, FactorType, Grouping
from model_schema.perils import PerilComponent, PerilStructure
from model_schema.rating import (
    AlgorithmOutput,
    GroupingAncestry,
    ModelReferenceModeError,
    Pins,
    RatingAlgorithm,
    RatingConstraintStep,
    RatingExpressionStep,
    RatingInputStep,
    RatingInputType,
    RatingLookupStep,
    RatingModelCallStep,
    RatingOutputStep,
    RatingStep,
    RatingTableStep,
    RatingVersion,
    ValidationIssue,
    check_model_reference_mode,
)
from model_schema.refs import ArtifactRef
from model_schema.sub_graphs import SubGraph, SubGraphInputPort
from pricing_core.modelling.factors import (
    GBM_MODEL_TYPES,
    OperandNotSuppliedError,
    consumed_features,
    control_factor_in,
    gbm_transformed_factors,
    required_model_inputs,
)
from pricing_core.modelling.groupings import grouping_ancestors
from pricing_core.modelling.loss_treatment import (
    RouteModel,
    RouteRole,
    check_loss_treatment_route,
    loss_treatment_of,
    route_model_of,
)
from pricing_core.rating.authored import authored_expression_fields
from pricing_core.rating.inline import inline_mounts, mounted_fragments, selected_purposes
from pricing_core.rating.ladder import RUNG_ORDER, output_steps_by_name, rung_output_name
from pricing_core.rating.references import STAMPED_DATE, string_reads
from pricing_core.rating.stored_payload import stored_field, stored_payload, validated
from pricing_core.rating.vocabulary import check_allow_list
from pricing_core.safe_error import CodedError

_NON_DETERMINISTIC: tuple[str, ...] = ("now(", "random(", "rand(", "today(", "clock(")
#: FR-246: a quote timestamp is an input; `now()` does not exist.
_GUARD_MARKERS: tuple[str, ...] = ("!= 0", "> 0", "== 0", "< 0", "if(", "guard")
#: FR-275 / WK-668 S1: `rust_decimal` caps the scale at 28.
_SCALE_CAP = 28
_DECIMAL_LITERAL = re.compile(r"\b\d+\.\d+\b")
#: The numeric family — values that may legitimately cross where a number is expected.
_NUMERIC = frozenset({"int", "decimal", "money_minor", "relativity", "percentage", "count"})


def _as_list(value: str | list[str]) -> list[str]:
    return value if isinstance(value, list) else [value]


def assert_integer_minor_round_trip() -> None:
    """FR-273: money crosses the engine boundary as integer minor units.

    Integers up to 2^53 are exactly representable in the engine's `float64` binding
    (≈ £90 trillion in pence), so the integer form survives the crossing where the
    fractional form does not. This is the startup self-check the requirement names:
    it asserts the round-trip for a representative range, and a machine on which it
    fails must not start.
    """
    for value in (1, 36120, 999_999_999, 2**53 - 1):
        assert int(float(value)) == value, (
            f"integer minor unit {value} does not round-trip through the engine's "
            "float64 binding (FR-273)"
        )


def producer_types(
    steps: Sequence[RatingStep], typed_names: Mapping[str, str]
) -> dict[str, str]:
    """The statically-known result type of each produced value.

    `input` steps take their type from `typed_names`, keyed by the input's name (an
    algorithm's input contract); `expression` and `model_call` steps from their declared
    `result_type` (a `model_call`'s is `decimal` or `money_minor`, FD-1458 / `PL-1464`
    item 15). Lookup and table outputs depend on the pinned artifacts, which save-time
    validation cannot resolve — those stay unknown here and are checked at bundle time
    (W9-3). A later producer of a name overrides an earlier one.
    """
    types: dict[str, str] = {}
    for step in steps:
        if isinstance(step, RatingInputStep):
            declared = typed_names.get(step.input_name)
            if declared is not None:
                for name in _as_list(step.produces):
                    types[name] = declared
        elif isinstance(step, (RatingExpressionStep, RatingModelCallStep)):
            declared_type = step.result_type
            if declared_type is not None:  # a model_call's None is the legacy default
                for name in _as_list(step.produces):
                    types[name] = declared_type
    return types


def _producer_types(algo: RatingAlgorithm) -> dict[str, str]:
    """`producer_types` over an algorithm: its input contract types its input steps."""
    return producer_types(algo.steps, {f.name: f.type.value for f in algo.input_contract})


#: OQ-1560 B3 (decided 2026-10-05 17:42:06 BST): numeric pairs that widen without a unit change.
_WIDENING = frozenset({
    ("int", "decimal"), ("count", "decimal"), ("relativity", "decimal"),
    ("percentage", "decimal"), ("count", "int"),
})


def _compatible(producer: str, declared: str, *, at_output_step: bool) -> bool:
    """FR-227: may a value of type `producer` be declared as `declared`?

    `money_minor` is closed both ways (the maintainer (by delegation), 2026-10-05 17:36:28 BST,
    FD-1424): a value leaves it only into `money_minor`, and enters it only from `money_minor`
    or, at an output step (FR-226's one rounding point), from `decimal`. `int` into
    `money_minor` is refused (A1): money enters a computation through an explicit
    `money_minor` expression step. Every other numeric pair is widening only (OQ-1560 B3,
    17:42:06 BST); a pair with a non-numeric type matches only by equality.
    """
    if producer == declared:
        return True
    if producer == "money_minor":
        return False
    if declared == "money_minor":
        return producer == "decimal" and at_output_step
    return (producer, declared) in _WIDENING


def output_type_issues(
    types: Mapping[str, str],
    outputs: Sequence[tuple[str, str, str, str]],
    *,
    at_output_step: bool,
) -> list[ValidationIssue]:
    """FR-227: each declared output's type is compatible with its producing step's.

    Each output is `(step_id to report, output name, declared type, name that feeds it)`.
    An output whose feeding name has no statically-known type is not checked here.
    `at_output_step` is True for an algorithm's `output` step and False for a Sub-graph port.
    """
    issues: list[ValidationIssue] = []
    for step_id, _output_name, declared_type, fed_by in outputs:
        producer_type = types.get(fed_by)
        if producer_type is not None and not _compatible(
            producer_type, declared_type, at_output_step=at_output_step
        ):
            issues.append(
                ValidationIssue(
                    code="RATING_TYPE_MISMATCH",
                    message=(
                        f"an output is declared {declared_type!r} but its producing step "
                        f"yields {producer_type!r} (FR-227)"
                    ),
                    step_id=step_id,
                    field="outputs",
                )
            )
    return issues


def _check_result_types(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-227: every declared output's type is compatible with its producing step."""
    output_by_name = {output.name: output for output in algo.outputs}
    outputs: list[tuple[str, str, str, str]] = []
    for step in algo.steps:
        if not isinstance(step, RatingOutputStep):
            continue
        declared = output_by_name.get(step.output_name)
        consumed = _as_list(step.consumes)
        if declared is None or not consumed:
            continue
        outputs.append((step.step_id, step.output_name, declared.type, consumed[0]))
    return output_type_issues(_producer_types(algo), outputs, at_output_step=True)


def fragment_output_type_issues(
    steps: Sequence[RatingStep],
    input_ports: Sequence[SubGraphInputPort],
    output_ports: Sequence[AlgorithmOutput],
) -> list[ValidationIssue]:
    """FR-227 at create for a Sub-graph: each output port against its producing step.

    Known types are the input ports' declared types, overridden by `expression` steps'
    `result_type` (the rule of `producer_types`). The step reported is the one whose type
    was compared: the last `expression` step producing the port, else the last step
    producing it. An output port no step produces is skipped: the shape refuses it.
    """
    types = {port.name: port.type for port in input_ports}
    types.update(producer_types(steps, {}))
    typed_by: dict[str, str] = {}
    produced_by: dict[str, str] = {}
    for step in steps:
        for name in _as_list(step.produces):
            produced_by[name] = step.step_id
            if isinstance(step, RatingExpressionStep):
                typed_by[name] = step.step_id
    outputs = [
        (typed_by.get(port.name) or produced_by[port.name], port.name, port.type, port.name)
        for port in output_ports
        if port.name in produced_by
    ]
    return output_type_issues(types, outputs, at_output_step=False)


def _check_clamp_placement(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-240 (`RL-1329` §2 step 5, W-c): a clamp the Premium Ladder cannot place is refused.

    A clamp overwrites the name it produces in place, and the ladder states it once, on the
    `constraints` rung, after `optimisation_adjustment` (FR-247). That is truthful only when
    the clamp's produced name is the source of the **last rung present before
    `constraints`**, and the clamp produces the name it consumes. A clamp on the source of
    any other rung (an earlier rung whose later rungs consume the clamped value, or a rung
    after `constraints`) cannot be stated at the `constraints` position without breaking the
    chain; nor can a clamp that produces a rung's source under a different name from the one
    it consumes. Both are decidable from the algorithm alone.

    Reads only `on_violation`, `consumes` and `produces` of a constraint step and the output
    steps' `output_name` and `consumes`, never `expr`, `condition`, `clamp_bounds` or
    `key_expr` (#967's closure 3c (i)).
    """
    output_steps = output_steps_by_name(algo)
    sources: dict[str, str] = {}
    for rung in RUNG_ORDER:
        output_step = output_steps.get(rung_output_name(rung))
        consumed = _as_list(output_step.consumes) if output_step is not None else []
        if rung != "constraints" and consumed:
            sources[rung] = str(consumed[0])
    before = [rung for rung in RUNG_ORDER[: RUNG_ORDER.index("constraints")] if rung in sources]
    placeable = before[-1] if before else None
    issues: list[ValidationIssue] = []
    for step in algo.steps:
        if not (isinstance(step, RatingConstraintStep) and step.on_violation == "clamp"):
            continue
        produced = [str(name) for name in _as_list(step.produces) if name]
        if not produced:
            continue
        consumed_names = [str(name) for name in _as_list(step.consumes) if name]
        for rung_name, source in sources.items():
            if source != produced[0]:
                continue
            if rung_name != placeable:
                reason = "its rung is not the last rung before constraints"
                located = "produces[0]"
            elif not consumed_names or consumed_names[0] != produced[0]:
                reason = "it does not consume the value it produces"
                # the entry compared with `produces[0]`; an empty `consumes` has no entry to name
                located = "consumes[0]" if consumed_names else "consumes"
            else:
                continue
            issues.append(
                ValidationIssue(
                    code="LADDER_CLAMP_UNPLACEABLE",
                    message=(
                        f"a clamp step cannot be placed on the premium ladder: {reason} "
                        "(FR-240, FR-247)"
                    ),
                    step_id=step.step_id,
                    field=located,
                )
            )
    return issues


def _check_determinism(text: str) -> tuple[str, str] | None:
    """FR-216/246: evaluation is deterministic — no wall-clock, no randomness."""
    lowered = text.lower()
    for marker in _NON_DETERMINISTIC:
        if marker in lowered:
            return (
                "EXPRESSION_NON_DETERMINISTIC",
                f"expression calls non-deterministic {marker.strip('(')!r} "
                "(FR-216/246); a quote timestamp is an input",
            )
    return None


def _check_division_guards(text: str) -> tuple[str, str] | None:
    """FR-274: every division in a rateable path carries an explicit zero guard.

    WK-668 S1 found the engine returns `null` on division by zero and raises a `vmError`
    only when the null is used — so an unguarded division is a silent hazard. This is
    the save-time heuristic: a string containing `/` must also carry a guard
    construct. `??` and `!= null` are not guards: they mask the null (RL-1312 item 2). The
    authoritative check is re-run at bundle compilation (W9-3).
    """
    if "/" in text and not any(marker in text for marker in _GUARD_MARKERS):
        return (
            "EXPRESSION_UNGUARDED_DIVISION",
            "expression divides without an explicit zero guard (FR-274); "
            "the engine returns null on division by zero and raises only on use",
        )
    return None


def _check_scale_cap(text: str) -> tuple[str, str] | None:
    """FR-275: no literal needs a decimal scale beyond 28."""
    for match in _DECIMAL_LITERAL.finditer(text):
        fraction = match.group(0).split(".", 1)[1]
        if len(fraction) > _SCALE_CAP:
            return (
                "EXPRESSION_SCALE_OVERFLOW",
                f"a literal needs more decimal places than rust_decimal's cap of {_SCALE_CAP} "
                "(FR-275)",
            )
    return None


def _check_allow_list(text: str) -> tuple[str, str] | None:
    """FR-244: only the enforced allow-list of operators and functions (RL-1312)."""
    refused = check_allow_list(text)
    if refused is None:
        return None
    return (
        "EXPRESSION_INVALID_VOCABULARY",
        "expression uses a construct FR-244 does not name (the allow-list)",
    )


def _check_vocabulary(text: str) -> tuple[str, str] | None:
    """FR-276: the string compiles against the engine's real vocabulary.

    WK-668 S1 verified the engine directly; this check does the same thing on every authored
    string — `zen.compile_expression` fails on a function the engine does not have
    (including the two-argument `min`/`max` forms the spec's own list names).
    """
    try:
        zen.compile_expression(text)
    except Exception:
        return (
            "EXPRESSION_INVALID_VOCABULARY",
            "expression does not compile against the engine (FR-276)",
        )
    return None


def _check_input_bound_scale(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-275: no input bound needs a decimal scale beyond 28."""
    issues: list[ValidationIssue] = []
    for index, field in enumerate(algo.input_contract):
        for bound_name, bound in (("min", field.min), ("max", field.max)):
            exponent = bound.as_tuple().exponent if isinstance(bound, Decimal) else None
            if isinstance(exponent, int) and -exponent > _SCALE_CAP:
                issues.append(
                    ValidationIssue(
                        code="EXPRESSION_SCALE_OVERFLOW",
                        message=(
                            f"an input {bound_name} needs more than {_SCALE_CAP} decimal places "
                            "(FR-275)"
                        ),
                        field=f"input_contract[{index}].{bound_name}",
                    )
                )
    return issues




def _check_lookup_as_at(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-221 (PL-1447 DP-1): a lookup's `as_at` names `effective_date` or a declared `date`
    input. A declared `effective_date` must itself be date-typed, because a declared input
    replaces the stamped date in the engine context. Read through the enumerator (FR-274)."""
    declared = {field.name: field.type for field in algo.input_contract}
    issues: list[ValidationIssue] = []
    for authored in authored_expression_fields(algo):
        if authored.field != "as_at":
            continue
        name = authored.text
        if name not in declared:
            if name == STAMPED_DATE:
                continue
            code = "RATING_GRAPH_UNRESOLVED_REF"
            why = "is neither effective_date nor a declared input"
        elif declared[name] == RatingInputType.DATE:
            continue
        else:
            code = "RATING_TYPE_MISMATCH"
            why = "is a declared input of a type other than date"
        issues.append(
            ValidationIssue(
                code=code,
                message=f"as_at of a lookup step names a value that {why} (FR-221)",
                step_id=authored.step_id,
                field="as_at",
            )
        )
    return issues


#: FR-246's scope as RL-1519 DP-F35-1 (ii) ruled it: every step type that evaluates a field.
_DECLARED_READ_STEP_TYPES = frozenset({"expression", "table", "lookup", "model_call", "constraint"})


def _check_input_steps_declared(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-213: an `input` step names an input the input contract declares.

    The contract is what checks a quote's values, so an input step naming an undeclared input
    would pass a value to the graph unchecked, with no type for FR-240's checks to read. The
    message is a literal; the step and the field go back to the caller, never the name
    (NFR-499, #1712 S7c)."""
    declared = {field.name for field in algo.input_contract}
    return [
        ValidationIssue(
            code="RATING_GRAPH_UNRESOLVED_REF",
            message="an input step names an input the input contract does not declare (FR-213)",
            step_id=step.step_id,
            field="input_name",
        )
        for step in algo.steps
        if isinstance(step, RatingInputStep) and step.input_name not in declared
    ]


def _check_declared_reads(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """FR-246 (FD-1374, RL-1519): a step reads only names it declares in `consumes`.

    The message names the step and the names, never a quote input. A bundle compiled before
    this check is not re-checked at load (`load_bundle` runs no validation), only at its next
    compile (RL-1519 (iii-b))."""
    issues: list[ValidationIssue] = []
    authored_by_step: dict[str, list[Any]] = {}
    for authored in authored_expression_fields(algo):
        authored_by_step.setdefault(authored.step_id, []).append(authored)
    for step in algo.steps:
        if step.type not in _DECLARED_READ_STEP_TYPES:
            continue
        declared = set(_as_list(step.consumes))
        # One issue per READING LOCATION (#1712 S7c; the maintainer's ruling, 2026-11-17): the
        # field is where the step reads, never a name the author submitted. Fixed order: step
        # order, then `authored_expression_fields`' field order, then a model_call's
        # `feature_map` keys. A keyed map is visited in SORTED key order (`feature_map` here,
        # `clamp_bounds` in `authored_expression_fields`): stored JSONB keeps no key order, and
        # a save and a compile must list the same issues the same way. A keyed-map entry is
        # located by the map name and key (`feature_map.<key>`, the form `clamp_bounds.min`
        # has): the field goes back to the caller, it is not the message, which names no name
        # (NFR-499).
        locations = [
            authored.field
            for authored in authored_by_step.get(step.step_id, [])
            if string_reads(authored.field.split("[")[0].split(".")[0], authored.text) - declared
        ]
        if isinstance(step, RatingModelCallStep):
            locations.extend(
                f"feature_map.{key}" for key in sorted(step.feature_map) if key not in declared
            )
        issues.extend(
            ValidationIssue(
                code="RATING_STEP_UNDECLARED_READ",
                message="a step reads names it does not declare in consumes (FR-246)",
                step_id=step.step_id,
                field=location,
            )
            for location in locations
        )
    return issues


#: Each check is a function of ONE string, so it cannot choose which fields it reads
#: (FD-1317). `validate_algorithm` applies every one of these to every authored string.
STRING_CHECKS: tuple[Callable[[str], tuple[str, str] | None], ...] = (
    _check_determinism,
    _check_division_guards,
    _check_scale_cap,
    _check_allow_list,
    _check_vocabulary,
)
#: Checks that read something other than an authored string (an output's type, an input bound).
ALGORITHM_CHECKS: tuple[Callable[[RatingAlgorithm], list[ValidationIssue]], ...] = (
    _check_result_types,
    _check_input_bound_scale,
    _check_clamp_placement,
    _check_lookup_as_at,
    _check_declared_reads,
    _check_input_steps_declared,
)


def validate_algorithm(algo: RatingAlgorithm) -> list[ValidationIssue]:
    """Save-time validation of a `RatingAlgorithm` (03 §5.2, FR-227/216/244/273/274/275/276).

    The graph invariants (FR-212) are enforced by the `RatingAlgorithm` shape's own
    validator; the API maps those refusals to `RATING_GRAPH_CYCLIC` and
    `RATING_GRAPH_UNRESOLVED_REF`. This function returns every issue the authored text
    and the engine can name: every check in `STRING_CHECKS` over every string
    `authored_expression_fields` enumerates (an `expr`, a `condition`, a clamp bound, a
    `key_expr`), then every check in `ALGORITHM_CHECKS`.
    """
    issues: list[ValidationIssue] = []
    for authored in authored_expression_fields(algo):
        for check in STRING_CHECKS:
            found = check(authored.text)
            if found is not None:
                code, message = found
                issues.append(
                    ValidationIssue(
                        code=code,
                        message=message,
                        step_id=authored.step_id,
                        field=authored.field,
                    )
                )
    for algorithm_check in ALGORITHM_CHECKS:
        issues.extend(algorithm_check(algo))
    return issues


# ---------------------------------------------------------------------------
# Bundle compilation (03 §4.3, FR-239/240, slice W9-3).
#
# DP1 (ruled 2026-08-27): the Bundle is the JDM graph plus the pinned artifacts'
# resolved payloads, wrapped by the pricing-core facade. The content hash covers the
# graph and the pinned artifact refs, so it is reproducible from the pins (FR-239).
# The Bundle is self-contained: sufficient to score with no database access.
# ---------------------------------------------------------------------------

_APPROVED_OR_BETTER = frozenset({"approved", "live", "retired"})

# RL-856 (2026-08-29,
# `docs/rulings/RL-00856-the-resolver-reports-no-maturity-for-a-rate-table-and-the-exemption-is-
# declared-and-self-invalidating.md`):
# `rate_table` has no status column to read a real maturity from at all —
# `RateTableVersionRow` carries none — while `06` §2's Governed Artifact row still calls a
# Rate Table Version approval-bearing and FR-20 requires every pin to be at least as
# mature as the referencing artifact's own state. Exempting the type from the floor below,
# rather than inventing an "approved" the row cannot back, is declared rather than silent,
# and it is provisional: OQ-620 asks whether `06`'s governance claim or the rate-table
# lifecycle (`03` §3.3, the schema) is the side that needs to change. Membership is
# expected to be temporary — `test_rate_table_version_row_has_no_status_column`
# (`backend/tests/test_rating_version_compile.py`) fails the day a `status` column is
# added to `RateTableVersionRow`, and names this record for revisiting.
# RL-859 (2026-08-29, `docs/rulings/RL-00859-the-remainder-splits-and-the-split-is-the-answer.md`):
# `rating_algorithm` joins the exemption for the same shape of reason as `rate_table` —
# `RatingAlgorithmRow` (`backend/src/app/db/models.py`) carries no `status` column, so
# the resolver has nothing real to report and now returns the `"no_maturity_concept"`
# sentinel rather than an invented `"approved"`. Unlike `rate_table`, this one carries no
# open question: `06-governance.md` never lists a Rating Algorithm in its Governed
# Artifact enumeration (§2) or its evidence table (§3.3) — it names Rating Algorithm only
# as a role-assignment scope and a dossier section, never as approval-bearing — so the
# exemption is simply true rather than provisional, and there is no `OQ-` to point at.
# `test_rating_algorithm_row_has_no_status_column`
# (`backend/tests/test_rating_version_compile.py`) is the tripwire: it fails the day a
# `status` column is added to `rating_algorithms`, and names this record for revisiting.
# RL-1309 DP-1 item 5 (2026-10-09, WK-1250 Slice 2): `sub_graph` joins the exemption. A Sub-graph
# Version has no status and no approval lifecycle of its own; its change reaches approval inside
# the Rating Version that pins it. `test_sub_graph_version_row_has_no_status_column`
# (`backend/tests/test_rating_version_compile.py`) fails the day a `status` column is added to
# `sub_graph_versions`, and names `RL-1309` for revisiting.
_MATURITY_CHECK_EXEMPT = frozenset({"rate_table", "rating_algorithm", "sub_graph"})


class ResolvedArtifact(BaseModel):
    """An artifact resolved by a bundle compiler: its maturity and its payload."""

    model_config = ConfigDict(frozen=True)

    status: str
    payload: dict[str, Any]
    #: A pinned model's Factors, read at compile and not carried into the Bundle (`PL-1471`
    #: DP-7); a resolver that has none leaves the default.
    factors: tuple[Factor, ...] = ()
    #: A GLM pin's Bandings and Groupings (`PL-1464` DP-1 (a)), loaded beside its Factors.
    #: Unlike `factors` these are written into the Bundle, with the Factors, for a GLM pin
    #: only (FR-239, NFR-491): `predict_glm` needs all three and the runtime has no database.
    bandings: tuple[Banding, ...] = ()
    groupings: tuple[Grouping, ...] = ()
    #: The Model a GLM's `offset.kind == "model"` reads (FR-116, `PL-1464` DP-3 (a)), resolved
    #: the same way, so the runtime computes its linear predictor per quote as `/predict` does.
    offset_source: ResolvedArtifact | None = None


class ArtifactResolver(Protocol):
    """Resolves a pinned artifact to its payload and maturity (the DB-backed half).

    `compile_bundle` never touches a database; the caller supplies a resolver that
    does. This keeps `pricing-core` standalone (ADR-703).
    """

    async def resolve(self, ref: ArtifactRef) -> ResolvedArtifact: ...


class JdmGraph(BaseModel):
    """The algorithm translated to pricing-core's own intermediate graph shape (ADR-706,
    DP1) — **not** the engine's wire shape (corrected WK-671 Task 1.3, `runtime.py`'s
    `to_wire`).

    Each step becomes one entry in `nodes`, keyed by `step_id`, carrying its ZEN-usable
    expression and its `produces`/`consumes` lists standing in for edges. This is close to
    what the engine executes, but not it: the real `zen-engine` Python binding wants a node
    *list* plus an explicit *edge* list, with exactly one `inputNode` and one `outputNode`
    — verified live against `zen.ZenEngine().create_decision(...)`, never assumed from this
    docstring's earlier, unqualified claim. `pricing_core.rating.runtime.to_wire` is the
    translation from this shape to that one; trust a live engine call over any prose here,
    this docstring's own history included.
    """

    model_config = ConfigDict(frozen=True)

    slug: str
    version: int
    input_contract: list[dict[str, Any]]
    outputs: list[dict[str, Any]]
    nodes: dict[str, dict[str, Any]]


def to_jdm(algo: RatingAlgorithm) -> JdmGraph:
    """Translate a `RatingAlgorithm` to pricing-core's own `JdmGraph` (ADR-706) — the
    step towards the engine's wire shape, not that shape itself. See `JdmGraph`'s own
    docstring: `pricing_core.rating.runtime.to_wire` is what a live `zen.ZenEngine` call
    actually needs, verified rather than assumed (WK-671 Task 1.3)."""
    nodes: dict[str, dict[str, Any]] = {}
    for step in algo.steps:
        step_dump = step.model_dump()
        if step_dump.get("type") == "model_call" and step_dump.get("result_type") is None:
            # The legacy default is not part of the graph: a bundle compiled before the field
            # existed keeps its bytes, its hash and its prices (FR-239; 2026-10-10 00:40:31).
            del step_dump["result_type"]
        nodes[step.step_id] = {
            "type": step.type,
            "label": step.label,
            "produces": _as_list(step.produces),
            "consumes": _as_list(step.consumes),
            **{
                k: v
                for k, v in step_dump.items()
                if k not in ("step_id", "label", "produces", "consumes")
            },
        }
    return JdmGraph(
        slug=algo.slug,
        version=algo.version,
        input_contract=[field.model_dump() for field in algo.input_contract],
        outputs=[output.model_dump() for output in algo.outputs],
        nodes=nodes,
    )


class Bundle(BaseModel):
    """A self-contained compiled rating bundle (03 §4.3, FR-239).

    `graph` and `resolved_payloads` are sufficient to score with no database access
    (NFR-491); `content_hash` is reproducible from the pins and the graph.
    """

    model_config = ConfigDict(frozen=True)

    algorithm_ref: str
    graph: JdmGraph
    resolved_payloads: dict[str, Any]
    pins: Pins
    purpose_graphs: dict[str, JdmGraph] = Field(default_factory=dict)
    #: Each chained Grouping a GLM pin carries, with its ancestors as the compile resolved them
    #: (`03` FR-239). Scoring reads whether a value is at an ancestor's level from this record
    #: and nothing else. Hashed when not empty (FR-239).
    grouping_ancestry: tuple[GroupingAncestry, ...] = ()
    content_hash: str
    compiled_at: datetime

    @model_serializer(mode="wrap")
    def _without_what_is_empty(self, handler: SerializerFunctionWrapHandler) -> Any:
        """`graph` is the base graph; one more graph per purpose a mount selects (`RL-1628`
        DP-S3-2 (a)). A version with no purpose mount serialises as it did before the field, so
        recompiling it gives byte-identical bundle bytes (FR-239, as for `pins`). The same holds
        for `grouping_ancestry`: a Bundle that carries no chained Grouping serialises without
        it."""
        data = handler(self)
        for key in ("purpose_graphs", "grouping_ancestry"):
            if not data.get(key):
                data.pop(key, None)
        return data

    @field_serializer("pins")
    def _pins_without_an_empty_sub_graphs(
        self, pins: Pins, info: SerializationInfo
    ) -> dict[str, Any]:
        """`Pins` had four lists before WK-1250 Slice 2. A version that pins no sub-graph
        serialises as it always did, so recompiling an existing algorithm gives byte-identical
        bundle bytes, as `bundle_hash` already gives an identical hash (FR-239, ruling X)."""
        dumped = pins.model_dump(mode=info.mode)
        if not dumped["sub_graphs"]:
            del dumped["sub_graphs"]
        return dumped


def _canonical_default(value: object) -> str:
    """`json.dumps`' fallback for the one type a graph holds that JSON has no form for: a
    `Decimal` (a `decimal` input's declared `min` / `max`) is its exact string. Any other type
    raises `TypeError` naming it - never a catch-all `str()`, which would hash a repr silently."""
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def bundle_hash(
    graph: JdmGraph,
    pins: Pins,
    purpose_graphs: Mapping[str, JdmGraph] | None = None,
    grouping_ancestry: Sequence[GroupingAncestry] = (),
) -> str:
    """A reproducible content hash from the graph and the pins (FR-239).

    The hash covers the graph and the pinned artifact references, excluding `compiled_at`
    and any prior `content_hash` — hashing a timestamp would break reproducibility. Per
    DP1 and FR-239, the hash is reproducible from the pins and the graph (03 §5.2,
    corrected 2026-08-27, F-W9-3-2). The purpose graphs (FR-218; `RL-1628` DP-S3-2 (a)) are
    covered only when there are any, so a version with no purpose mount hashes as it always did.
    The ancestry record (`grouping_ancestry`, FR-239 as amended 2026-11-24) is covered the same
    way: a Bundle with no record hashes as it always did, and one that carries a record has a
    hash that covers it.

    A `Decimal` in the graph hashes as its string (`_canonical_default`). No stored hash
    changes: a `Decimal` there made `json.dumps` raise before, so no bundle containing one was
    ever hashed, and the `default` is never called for any value that serialised.
    """
    pins_dump = pins.model_dump()
    if not pins_dump["sub_graphs"]:
        # `Pins` had four lists before WK-1250 Slice 2. A version that pins no sub-graph hashes
        # as it always did, so every stored `content_hash` stays reproducible from its pins.
        del pins_dump["sub_graphs"]
    hashed: dict[str, Any] = {"graph": graph.model_dump(), "pins": pins_dump}
    if purpose_graphs:
        hashed["purpose_graphs"] = {p: g.model_dump() for p, g in purpose_graphs.items()}
    if grouping_ancestry:
        hashed["grouping_ancestry"] = [a.model_dump() for a in grouping_ancestry]
    canonical = json.dumps(
        hashed,
        sort_keys=True,
        separators=(",", ":"),
        default=_canonical_default,
    )
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _raise_named(code: str, message: str) -> NoReturn:
    raise CodedError(f"{code}: {message}") from None


def _refuse_mount_port_type_mismatch(
    algorithm: RatingAlgorithm, fragments: Mapping[str, SubGraph]
) -> None:
    """FR-227 at compile (`RL-1309` DP-3 item 5): each mapped input port against its producer.

    The parent value a port is mapped to has a statically-known result type only where its
    producer is an `input` or an `expression` step (`producer_types`); any other producer is
    not checked here, as for an output. A port the fragment does not declare is `inline_mounts`'.
    """
    types = _producer_types(algorithm)
    for mount in algorithm.sub_graphs:
        ports = {port.name: port.type for port in fragments[str(mount.ref)].inputs}
        for port, value in mount.inputs.items():
            declared, produced = ports.get(port), types.get(value)
            if declared is None or produced is None:
                continue
            if not _compatible(produced, declared, at_output_step=False):
                _raise_named(
                    "RATING_TYPE_MISMATCH",
                    f"mount {mount.mount_point!r} maps {value!r}, which yields {produced!r}, to "
                    f"input port {port!r}, declared {declared!r} (FR-227)",
                )


def check_step_refs_pinned(algorithm: RatingAlgorithm, pins: Pins) -> None:
    """Refuse a step ref the pins do not carry at that exact version (FR-237).

    A `table` step's ref must be in `pins.rate_tables`, a `lookup` step's in
    `pins.reference_tables`, and a `model_call` step's `model_ref` or `peril_structure_ref`
    in `pins.models`. The first mismatch in step order raises `RATING_VERSION_UNPINNED`,
    naming the step and the ref. A pin no step names is allowed (FD-1297, DP-F3 (a)).
    """
    for step in algorithm.steps:
        if isinstance(step, RatingTableStep):
            ref, pinned = step.rate_table_ref, pins.rate_tables
        elif isinstance(step, RatingLookupStep):
            ref, pinned = step.reference_table_ref, pins.reference_tables
        elif isinstance(step, RatingModelCallStep):
            model_ref = step.model_ref or step.peril_structure_ref
            assert model_ref is not None  # exactly one is set (FR-222)
            ref, pinned = model_ref, pins.models
        else:
            continue
        if ref in pinned:
            continue
        other = next((p for p in pinned if (p.type, p.slug) == (ref.type, ref.slug)), None)
        _raise_named(
            "RATING_VERSION_UNPINNED",
            f"step {step.step_id!r} names {ref}, which the rating version's pins do not "
            "carry at that exact version"
            + (f" (pinned at {other} instead)" if other is not None else "")
            + " (FR-237)",
        )


async def _refuse_unapproved_objectives(
    version: RatingVersion,
    payloads: dict[str, Any],
    resolver: ArtifactResolver,
    component_refs: Sequence[ArtifactRef] = (),
) -> None:
    """FR-240's "transitively reachable": a pinned model's own custom objective (`PL-1471`).

    One hop: a GBM's `spec.objective` with `kind: custom` is resolved and held to the same
    floor as a direct pin, `deprecated` included (`02` OQ-609, DP-5). A payload with no
    `spec` names no objective. The objective is checked and not embedded, so `bundle_hash`
    is unchanged (FR-239). A pinned Peril Structure's component models are walked as a pinned
    model is (`component_refs`, `RL-1459` DP-A3-3 (a)); the structure itself has no `spec`.
    """
    assert version.pins is not None
    for model_ref in (*version.pins.models, *component_refs):
        spec = payloads[str(model_ref)].get("spec")
        objective = spec.get("objective") if isinstance(spec, dict) else None
        if not isinstance(objective, dict) or objective.get("kind") != "custom":
            continue
        objective_ref = validated(ArtifactRef, objective.get("ref"), artifact=model_ref)
        status = (await resolver.resolve(objective_ref)).status
        if status not in _APPROVED_OR_BETTER:
            _raise_named(
                "PIN_NOT_APPROVED",
                f"{model_ref} uses {objective_ref}, which is {status!r}, not approved or "
                "better (FR-240, FR-20)",
            )


async def _refuse_control_factor_keys(
    version: RatingVersion, payloads: dict[str, Any], resolver: ArtifactResolver
) -> None:
    """FR-88 / FR-240: no pinned rate table has a key bound to a `control`-intent Factor.

    Every pinned table's `factor_ref` keys, whatever its `rateable` flag (DP-4: the flag is
    declarative, so the check does not trust it). A payload with no `keys` binds no factor.
    """
    assert version.pins is not None
    for table_ref in version.pins.rate_tables:
        for key in payloads[str(table_ref)].get("keys", ()):
            factor_ref = key.get("factor_ref") if isinstance(key, dict) else None
            if factor_ref is None:
                continue
            factor = validated(ArtifactRef, factor_ref, artifact=table_ref)
            resolved = await resolver.resolve(factor)
            bound = validated(Factor, resolved.payload, artifact=factor)
            try:
                control = control_factor_in(bound, resolved.factors)
            except OperandNotSuppliedError as error:
                _raise_named(
                    "CONTROL_FACTOR_IN_RATEABLE_PATH",
                    f"{table_ref} key {key.get('name')!r} is bound to {factor_ref}, whose "
                    f"interaction {error.factor_slug!r} crosses {error.operand_id}, a Factor "
                    "not among those supplied, "
                    "so it cannot be shown not to be rated on a `control`-intent Factor "
                    "(FR-88, FR-240)",
                )
            if control is not None:
                via = "" if control.id == bound.id else f" through the interaction {bound.slug!r}"
                _raise_named(
                    "CONTROL_FACTOR_IN_RATEABLE_PATH",
                    f"{table_ref} key {key.get('name')!r} is bound to {factor_ref}, "
                    f"the `control`-intent Factor {control.slug}@{control.version}{via}, "
                    "which cannot be rated on (FR-88, FR-240)",
                )


def cell_parses(raw: str) -> bool:
    """Whether the engine's own parser reads `raw` as a number (FD-1648): `Decimal` is wider.

    `1E+2`, `1.36E-7` and `.5` are decimals the engine refuses; `1.36e-7` and `1_000` it reads.
    The engine evaluates an *expression*, so `raw` must also be a decimal literal (`1+1` and
    `true` are not) and the result a non-bool number (`bool` is an `int`).
    """
    try:
        Decimal(raw)
        result = zen.evaluate_expression(raw)
    except (InvalidOperation, RuntimeError, ValueError):
        return False
    return isinstance(result, (int, float)) and not isinstance(result, bool)


def _refuse_unparseable_cells(version: RatingVersion, payloads: dict[str, Any]) -> None:
    """FR-234 / FR-240 backstop (FD-1648): no pinned table stores a cell the engine cannot read.

    The write-time refusal (`_value_issue`) keeps such a cell out; this catches a version saved
    before it existed. A table whose cells are a blob (no inline `rows`) has nothing to read here.
    """
    assert version.pins is not None
    for table_ref in version.pins.rate_tables:
        payload = payloads[str(table_ref)]
        value = payload.get("value")
        value_name = value.get("name") if isinstance(value, dict) else None
        if value_name is None:
            continue
        key_names = [key.get("name") for key in payload.get("keys", ()) if isinstance(key, dict)]
        for row in payload.get("rows") or ():
            raw = row.get(value_name)
            if isinstance(raw, str) and not cell_parses(raw):
                key = tuple(row.get(name) for name in key_names)
                _raise_named(
                    "RATE_TABLE_CELL_UNPARSEABLE",
                    f"{table_ref}: value {raw!r} for key {key} is not a number the rating "
                    "engine can read (FR-234, FR-240)",
                )


def _refuse_control_factor_model_calls(
    algorithm: RatingAlgorithm, resolved_pins: dict[str, ResolvedArtifact]
) -> None:
    """FD 9639 (DP-7): a `model_call` over a model fitted on a `control`-intent Factor.

    Scoring applies every fitted feature's effect and `02` FR-88 lets Rating Versions use
    only `risk` factors, so a pinned model that consumes a `control` Factor's slug is refused:
    a GBM's `feature_order`, a GLM's coefficient terms and the model a GLM's offset reads. A
    `fit_result` that yields no consumed feature is refused too (FD-1495, SL-1985). A
    `peril_structure_ref` step is checked on each of its component models (`RL-1459`
    DP-A3-3 (a)), which `resolved_pins` holds beside the pins once compile has resolved them.
    """
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            models = [step.model_ref]
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = validated(
                PerilStructure,
                resolved_pins[str(step.peril_structure_ref)].payload,
                artifact=step.peril_structure_ref,
            )
            models = peril_component_refs(structure)
        for model_ref in models:
            _refuse_control_factor_features(str(model_ref), resolved_pins[str(model_ref)])


def _consumed_features(model_ref: str, fit_result: object) -> tuple[str, ...]:
    """`consumed_features` of a pinned model, its failure named as the refusal (fail closed)."""
    try:
        return consumed_features(fit_result)
    except ValueError as error:
        _raise_named(
            "CONTROL_FACTOR_IN_RATEABLE_PATH",
            f"{model_ref}: the Factors it consumes cannot be derived ({error}), so it cannot "
            "be shown not to price on a `control`-intent Factor (FR-88, FR-240)",
        )


def refuse_control_in_features(
    model_ref: str, fit_result: object, factors: Iterable[Factor], pool: Iterable[Factor]
) -> None:
    """Refuse a model whose consumed features reach a `control`-intent Factor (FR-88, FR-240).

    The one definition compile (over a pin's resolved Factors) and `load_bundle` (over the
    Factors a stored Bundle carries) both call, so the two cannot drift. A consumed feature is
    matched by slug among `factors` and tested through its closure (`control_factor_in`, against
    `pool`): an interaction's operands get no term of their own, so the cross's slug is all
    `consumed_features` reports. A consumed feature with no Factor at all (a GBM column) has no
    intent to test and is not refused here; an operand `pool` does not carry is refused (fail
    closed).
    """
    pool = list(pool)
    by_slug = {factor.slug: factor for factor in factors}
    for feature in _consumed_features(model_ref, fit_result):
        factor = by_slug.get(feature)
        if factor is None:
            continue
        try:
            control = control_factor_in(factor, pool)
        except OperandNotSuppliedError as error:
            _raise_named(
                "CONTROL_FACTOR_IN_RATEABLE_PATH",
                f"{model_ref} was fitted on feature {feature!r}, whose interaction "
                f"{error.factor_slug!r} crosses {error.operand_id}, a Factor not among those "
                "supplied, so it cannot be "
                "shown not to price on a `control`-intent Factor (FR-88, FR-240)",
            )
        if control is not None:
            via = "" if control is factor else f" through the interaction {factor.slug!r}"
            _raise_named(
                "CONTROL_FACTOR_IN_RATEABLE_PATH",
                f"{model_ref} was fitted on feature {feature!r}, the "
                f"`control`-intent Factor {control.slug}@{control.version}{via}, which "
                "cannot be rated on (FR-88, FR-240)",
            )


def _refuse_control_factor_features(model_ref: str, resolved: ResolvedArtifact) -> None:
    """Refuse a pinned model, and the model its GLM offset reads, fitted on a `control` Factor."""
    refuse_control_in_features(
        model_ref, resolved.payload.get("fit_result"), resolved.factors, resolved.factors
    )
    source = resolved.offset_source
    if source is not None:
        offset = (resolved.payload.get("spec") or {}).get("offset") or {}
        _refuse_control_factor_features(str(offset.get("offset_model_ref")), source)


def _carry_glm_inputs(
    payloads: dict[str, Any],
    resolved: ResolvedArtifact,
    ancestry: dict[str, tuple[str, ...]],
) -> None:
    """Write a GLM pin's Factors, Bandings and Groupings into the Bundle (`PL-1464` DP-1 (a)).

    Each travels under its own `ArtifactRef` string as its `model-schema` class's dump, so the
    Bundle's shape and `bundle_hash` are unchanged: the inputs are fixed by the pinned model
    version. A GBM pin adds nothing (`predict_gbm` reads its features off the frame). A model
    offset's source model is carried the same way, under its own ref (DP-3 (a)).

    `ancestry` gains, for each carried Grouping that has a parent, that Grouping's ancestors as
    `grouping_ancestors` walks them over **this pin's own resolved Groupings**: the chain the
    workspace stores, never the Groupings the Bundle pools from other pins (FR-239). A ref two
    pins both record carries the same ancestors, because a Grouping is immutable; a resolution
    that gives it two is refused.
    """
    if (resolved.payload.get("fit_result") or {}).get("model_type") != "glm":
        return
    by_id = {grouping.id: grouping for grouping in resolved.groupings}
    for grouping in resolved.groupings:
        ancestors = grouping_ancestors(grouping, by_id)
        if not ancestors:
            continue
        key = str(ArtifactRef(type="grouping", slug=grouping.slug, version=grouping.version))
        refs = tuple(
            str(ArtifactRef(type="grouping", slug=each.slug, version=each.version))
            for each in ancestors
        )
        if ancestry.setdefault(key, refs) != refs:
            _raise_named(
                "RATING_VERSION_UNPINNED",
                f"{key} resolves to two different ancestor chains: a malformed resolution (FR-239)",
            )
    for kind, items in (
        ("factor", resolved.factors),
        ("banding", resolved.bandings),
        ("grouping", resolved.groupings),
    ):
        for item in items:
            payloads[str(ArtifactRef(type=kind, slug=item.slug, version=item.version))] = (
                item.model_dump(mode="json")
            )
    source = resolved.offset_source
    if source is not None:
        pinned = "the pinned model"
        spec = stored_field(resolved.payload, "spec", artifact=pinned)
        offset = stored_field(spec, "offset", artifact=pinned)
        offset_ref = stored_field(offset, "offset_model_ref", artifact=pinned)
        payloads[str(offset_ref)] = source.payload
        _carry_glm_inputs(payloads, source, ancestry)


#: A peril's model fields, each with the role the model has in the peril.
_PERIL_ROLES: tuple[tuple[str, RouteRole], ...] = (
    ("frequency_model", "frequency"),
    ("severity_model", "severity"),
    ("burning_cost_model", "burning_cost"),
)


def peril_model_roles(peril: PerilComponent) -> list[tuple[ArtifactRef, RouteRole]]:
    """One peril's models with their roles: frequency, severity, burning cost, then the excess
    model a `separate_model` treatment names (FR-188, FR-189). Every reader of a peril's models
    reads them here, so a model the peril prices with is never missed by one of them."""
    models: list[tuple[ArtifactRef, RouteRole]] = [
        (ref, role)
        for name, role in _PERIL_ROLES
        if (ref := getattr(peril, name)) is not None
    ]
    if peril.large_loss.excess_model is not None:
        models.append((peril.large_loss.excess_model, "excess"))
    return models


def peril_model_refs(peril: PerilComponent) -> list[ArtifactRef]:
    """One peril's model refs, in `peril_model_roles` order."""
    return [ref for ref, _role in peril_model_roles(peril)]


def peril_component_refs(structure: PerilStructure) -> list[ArtifactRef]:
    """A structure's distinct component model refs, in peril order (FR-188), the excess model
    of a `separate_model` peril among them (FR-189)."""
    refs: list[ArtifactRef] = []
    for peril in structure.perils:
        for ref in peril_model_refs(peril):
            if ref not in refs:
                refs.append(ref)
    return refs


def _refuse_peril_model_calls(algorithm: RatingAlgorithm) -> None:
    """A Peril Structure `model_call` declares exactly one produced name (`RL-1459` DP-A3-1 (c)).

    The step yields the structure's risk premium, one value (FR-188). A second name would
    receive the same value although `03` §4's example declares it a per-peril map, which no
    runtime serves yet (FR-249 is `OQ-1460`), so the step is refused rather than served wrong.
    """
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep) or step.peril_structure_ref is None:
            continue
        names = [step.produces] if isinstance(step.produces, str) else list(step.produces)
        if len(names) > 1:
            _raise_named(
                "BUNDLE_COMPILE_FAILED",
                f"step {step.step_id!r} on {step.peril_structure_ref} declares {len(names)} "
                f"produced names {names}; a Peril Structure model_call yields one value, "
                "the risk premium (FR-222, FR-249)",
            )


async def _resolve_peril_components(
    structure_ref: ArtifactRef,
    payload: dict[str, Any],
    resolver: ArtifactResolver,
    resolved_pins: Mapping[str, ResolvedArtifact],
) -> dict[str, ResolvedArtifact]:
    """Resolve and maturity-check a pinned Peril Structure's component models (FR-240, FR-20).

    Each distinct component ref of `peril_model_roles` (the excess model of a `separate_model`
    peril among them, FR-189 dated line (f)) is resolved once, in peril order, and returned under
    `str(ref)`; a component that is also pinned directly reuses the pin loop's result.
    """
    structure = validated(PerilStructure, payload, artifact=structure_ref)
    components: dict[str, ResolvedArtifact] = {}
    for peril in structure.perils:
        for ref in peril_model_refs(peril):
            if str(ref) in components:
                continue
            resolved = resolved_pins.get(str(ref)) or await resolver.resolve(ref)
            if resolved.status not in _APPROVED_OR_BETTER:
                _raise_named(
                    "PIN_NOT_APPROVED",
                    f"{ref}, the component of peril {peril.peril!r} in {structure_ref}, is "
                    f"{resolved.status!r}, not approved or better (FR-20, FR-240)",
                )
            components[str(ref)] = resolved
    return components


def check_model_call_coverage(
    algorithm: RatingAlgorithm, resolved_pins: Mapping[str, ResolvedArtifact]
) -> None:
    """Refuse a `model_call` whose `feature_map` misses an input its pinned model needs (FR-240).

    A model's required inputs are `required_model_inputs` of its Factors and `feature_order`
    (`RL-1523`); the map's values are the model features it supplies, so an empty map supplies
    none. A `peril_structure_ref` step is checked on each component model, which
    `resolved_pins` holds beside the pins once compile has resolved them, and the message names
    the peril and role. Membership (a mapped name the model does not take) is the save check's
    (`PL-1464`); this is completeness only. The message names authored identifiers, never a
    quote value (NFR-499).
    """
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        mapped = set(step.feature_map.values())
        targets: list[tuple[ArtifactRef, str]] = []
        if step.model_ref is not None:
            targets.append((step.model_ref, ""))
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = validated(
                PerilStructure,
                resolved_pins[str(step.peril_structure_ref)].payload,
                artifact=step.peril_structure_ref,
            )
            for peril in structure.perils:
                for component, role in peril_model_roles(peril):
                    where = f" (peril {peril.peril!r}, {role}_model of {step.peril_structure_ref})"
                    targets.append((component, where))
        for model_ref, where in targets:
            pin = resolved_pins[str(model_ref)]
            fit_result = pin.payload.get("fit_result")
            required = required_model_inputs(
                pin.factors, _consumed_features(str(model_ref), fit_result)
            )
            missing = [feature for feature in required if feature not in mapped]
            if missing:
                _raise_named(
                    "MODEL_CALL_FEATURE_MAP_INVALID",
                    f"step {step.step_id!r}: the feature_map does not map {missing}, "
                    f"which {model_ref}{where} requires (FR-240)",
                )


def check_model_call_gbm_factors(
    algorithm: RatingAlgorithm, resolved_pins: Mapping[str, ResolvedArtifact]
) -> None:
    """Refuse a `model_call` whose pinned GBM has a non-IDENTITY Factor (FR-222, FR-240).

    A GBM pin carries no Bandings or Groupings into the Bundle (`_carry_glm_inputs`), and the
    runtime scores it with `factors=()`: the raw value a quote supplies is looked up as the
    band label the booster was fitted on. That raises for a value that is no label, and prices
    the wrong band, silently, for a value that spells another band's label. Refusing the pin
    is the interim: nothing that can misprice is compiled (`MODEL_CALL_GBM_TRANSFORMED_FACTOR`,
    the 2026-10-16 10:59:28 BST entry, item 1). A `peril_structure_ref` step is checked on each
    component model. The message names the step, the model and the Factors, never a quote
    value (NFR-499). A GLM pin is unaffected: it carries its Bandings and Groupings.
    Amended 2026-10-25 (S4, FD-1754): every Factor type but IDENTITY is refused, not only the
    banded and the grouped (`gbm_transformed_factors`).
    """
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            models = [step.model_ref]
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = validated(
                PerilStructure,
                resolved_pins[str(step.peril_structure_ref)].payload,
                artifact=step.peril_structure_ref,
            )
            models = peril_component_refs(structure)
        for model_ref in models:
            pin = resolved_pins[str(model_ref)]
            fit_result = pin.payload.get("fit_result")
            model_type = fit_result.get("model_type") if isinstance(fit_result, dict) else None
            if model_type not in GBM_MODEL_TYPES:
                continue
            transformed = gbm_transformed_factors(pin.factors)
            if transformed:
                named = ", ".join(f"{factor.slug} ({factor.type.value})" for factor in transformed)
                _raise_named(
                    "MODEL_CALL_GBM_TRANSFORMED_FACTOR",
                    f"step {step.step_id!r}: {model_ref} is a GBM fitted on transformed "
                    f"Factors [{named}], which a model_call cannot score: a GBM is fitted on "
                    "the Factors' transformed values and the Bundle carries only the raw "
                    "inputs (FR-222, FR-240)",
                )


def _model_factors(resolved: ResolvedArtifact) -> tuple[Factor, ...]:
    """A pinned model's Factors and those of the offset model it reads, which `predict` merges."""
    factors = resolved.factors
    if resolved.offset_source is not None:
        factors = (*factors, *_model_factors(resolved.offset_source))
    return factors


def _model_slugs(model_ref: str, resolved: ResolvedArtifact) -> set[str]:
    """The feature slugs a pinned model reads: required inputs, offset model's, offset column."""
    order = _consumed_features(str(model_ref), resolved.payload.get("fit_result"))
    slugs = set(required_model_inputs(resolved.factors, order))
    if resolved.offset_source is not None:
        offset_ref = (resolved.payload.get("spec") or {}).get("offset", {}).get("offset_model_ref")
        slugs |= _model_slugs(str(offset_ref), resolved.offset_source)
    column = (resolved.payload.get("spec") or {}).get("offset", {}).get("column")
    if column:
        slugs.add(column)
    return slugs


def check_model_call_columns(
    algorithm: RatingAlgorithm, resolved_pins: Mapping[str, ResolvedArtifact]
) -> None:
    """Refuse a `model_call` that feeds one model input from two different graph values (FD-8070).

    `predict` keys the feature row by feature slug and then renames each slug to its Factor's
    source column, so two graph names that reach one slug, or two slugs that share one source
    column, collapse to the last value with no error. Per model the step scores, the graph
    names that reach one column (or one slug, for a Factor over several columns or a GBM
    feature) must be one name; a graph name mapped to two slugs is one value and passes. A
    `peril_structure_ref` step is grouped per component model, with that component's offset
    model, because each component scorer renames only its own slugs (the ruling of
    "2026-10-17 11:15:37 BST", Q2). Two names are one value only when both are `input` steps
    with the same `input_name` and `on_missing` (Q1); the score-time guard
    (`MODEL_CALL_FEATURE_COLLISION`) stays the backstop. The message names authored
    identifiers, never a quote value (NFR-499).
    """
    produced_by: dict[str, Any] = {}
    for step in algorithm.steps:
        for name in _produced_names(step):
            produced_by[name] = step
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            scored = [(step.model_ref, resolved_pins[str(step.model_ref)], False)]
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = validated(
                PerilStructure,
                resolved_pins[str(step.peril_structure_ref)].payload,
                artifact=step.peril_structure_ref,
            )
            scored = [
                (ref, resolved_pins[str(ref)], True) for ref in peril_component_refs(structure)
            ]
        for model_ref, pin, restrict in scored:
            columns = {
                factor.slug: factor.source_columns[0]
                for factor in _model_factors(pin)
                if len(factor.source_columns) == 1
            }
            takes = _model_slugs(str(model_ref), pin)
            reached: dict[str, tuple[set[str], set[str]]] = {}
            for name, slug in step.feature_map.items():
                if restrict and slug not in takes:
                    continue
                names, slugs = reached.setdefault(columns.get(slug, slug), (set(), set()))
                names.add(name)
                slugs.add(slug)
            for column, (names, slugs) in sorted(reached.items()):
                if len(names) > 1 and not _same_input(names, produced_by):
                    _raise_named(
                        "MODEL_CALL_FEATURE_MAP_INVALID",
                        f"step {step.step_id!r}: {sorted(names)} are different graph values fed "
                        f"to {sorted(slugs)} of {model_ref}, which score one column {column!r}; "
                        "the model would price on only one of them (FR-222, FR-240)",
                    )


def check_model_call_input_types(
    algorithm: RatingAlgorithm, resolved_pins: Mapping[str, ResolvedArtifact]
) -> None:
    """Refuse a `bool` graph value fed to a model input the model takes as a number (FR-240).

    FR-240's "all types compatible" covers a `model_call`'s inputs: a Boolean scored where the
    model reads a number would be scored like any number (FR-87). The inputs a pinned model takes
    as a number are its column Bandings' sources, a GLM identity Factor with a slope term (the
    term is the bare slug), a GBM feature with no persisted encoding map, and its offset
    column; the offset model it reads is checked the same way. A producer whose type is not
    statically known (a lookup, a table) is not refused here: the scoring readers refuse a
    Boolean whatever reaches them. A `peril_structure_ref` step is checked on each component
    model. The message names the step, the graph name, the model and its input, never a quote
    value (NFR-499).
    """
    types = _producer_types(algorithm)
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            models = [step.model_ref]
        else:
            assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
            structure = validated(
                PerilStructure,
                resolved_pins[str(step.peril_structure_ref)].payload,
                artifact=step.peril_structure_ref,
            )
            models = peril_component_refs(structure)
        for model_ref in models:
            numeric = _numeric_inputs(resolved_pins[str(model_ref)])
            for name, slug in bool_fed_numeric_inputs(types, step.feature_map, numeric):
                _raise_named(
                    "RATING_TYPE_MISMATCH",
                    bool_input_type_mismatch(step.step_id, name, slug, str(model_ref)),
                )


def bool_fed_numeric_inputs(
    types: Mapping[str, str], feature_map: Mapping[str, str], numeric: Set[str]
) -> list[tuple[str, str]]:
    """The `(graph name, model input)` pairs of `feature_map` where a `bool` producer feeds an
    input the model takes as a number, in graph-name order. Shared by compile and by the
    algorithm save (FR-227), so both refuse the same pairs."""
    return [
        (name, slug)
        for name, slug in sorted(feature_map.items())
        if types.get(name) == "bool" and slug in numeric
    ]


def bool_input_type_mismatch(step_id: str, name: str, slug: str, model_ref: str) -> str:
    """The refusal text for one pair: authored identifiers only, never a quote value
    (NFR-499)."""
    return (
        f"step {step_id!r}: {name!r} is a bool and feeds {slug!r} of {model_ref}, "
        "which takes a number (FR-87, FR-240)"
    )


def _numeric_inputs(resolved: ResolvedArtifact) -> set[str]:
    """The feature slugs (and offset column) a pinned model takes as a number, its offset
    model's included."""
    fit = resolved.payload.get("fit_result")
    offset = (resolved.payload.get("spec") or {}).get("offset") or {}
    column = offset.get("column") if offset.get("kind") in {"log_column", "column"} else None
    numeric = numeric_model_inputs(
        fit if isinstance(fit, Mapping) else {},
        resolved.factors,
        resolved.bandings,
        offset_column=str(column) if column else None,
    )
    if resolved.offset_source is not None:
        numeric |= _numeric_inputs(resolved.offset_source)
    return numeric


def numeric_model_inputs(
    fit_result: Mapping[str, Any],
    factors: Iterable[Factor],
    bandings: Iterable[Banding],
    *,
    offset_column: str | None,
) -> set[str]:
    """The inputs one fitted model takes as a number (FR-87's readers at a `model_call`): a GBM
    feature with no persisted encoding map, a GLM identity Factor with a slope term (the term
    is the bare slug), a banded Factor whose Banding reads a column (or whose Banding was not
    supplied: refused rather than assumed categorical), and the offset column. Shared by
    compile and by the algorithm save."""
    factors = tuple(factors)
    by_id = {banding.id: banding for banding in bandings}
    numeric: set[str] = set()
    if fit_result.get("model_type") in GBM_MODEL_TYPES:
        maps = fit_result.get("categorical_maps") or {}
        numeric |= {slug for slug in fit_result.get("feature_order") or () if slug not in maps}
    else:
        terms = {
            c.get("term") for c in fit_result.get("coefficients") or () if isinstance(c, dict)
        }
        numeric |= {
            f.slug for f in factors if f.type is FactorType.IDENTITY and f.slug in terms
        }
    for factor in factors:
        if factor.type is FactorType.BANDING and factor.banding_id is not None:
            banding = by_id.get(factor.banding_id)
            if banding is None or banding.column is not None:
                numeric.add(factor.slug)
    if offset_column is not None:
        numeric.add(offset_column)
    return numeric


def _produced_names(step: Any) -> list[str]:
    produces = getattr(step, "produces", [])
    return [produces] if isinstance(produces, str) else list(produces)


def _same_input(names: set[str], produced_by: Mapping[str, Any]) -> bool:
    """True when every name is an `input` step's output with one `input_name` and `on_missing`.

    The step carries no default of its own: a default comes from the input contract by
    `input_name`, so the same `input_name` has the same default.
    """
    steps = [produced_by.get(name) for name in names]
    inputs = [s for s in steps if isinstance(s, RatingInputStep)]
    return len(inputs) == len(steps) and len({(s.input_name, s.on_missing) for s in inputs}) == 1


async def _inline_pinned(
    algorithm: RatingAlgorithm, pins: Pins, resolver: ArtifactResolver
) -> tuple[
    dict[str, ResolvedArtifact], dict[str, SubGraph], RatingAlgorithm, dict[str, RatingAlgorithm]
]:
    """Resolve the mounted sub-graphs and inline them: the front half compile and
    `check_rateable_intent` share, so both read the same algorithms.

    Each mounted sub-graph is resolved once and kept for compile's pin loop (the algorithm itself
    is not fetched twice either). A mount whose ref is not pinned is not resolved:
    `mounted_fragments` refuses it (`RL-1309` G1). Returns the resolved mounts, the fragments, the
    base graph (unconditional mounts) and one more per purpose some mount selects (FR-218,
    `RL-1628` DP-S3-2 (a)): every check runs over every one.
    """
    mounted: dict[str, ResolvedArtifact] = {}
    for mount in algorithm.sub_graphs:
        if mount.ref in pins.sub_graphs and str(mount.ref) not in mounted:
            mounted[str(mount.ref)] = await resolver.resolve(mount.ref)
    fragments = mounted_fragments(
        algorithm, pins, {key: artifact.payload for key, artifact in mounted.items()}
    )
    inlined = inline_mounts(algorithm, fragments)
    purpose_inlined = {
        p: inline_mounts(algorithm, fragments, p) for p in selected_purposes(algorithm)
    }
    return mounted, fragments, inlined, purpose_inlined


def _refuse_loss_treatment_routes(
    algorithm: RatingAlgorithm, payloads: Mapping[str, Any]
) -> None:
    """FR-127, FR-189, FR-240: a model with a loss treatment is reached only through a
    Peril Structure that states the same treatment (ADR-2179).

    A `model_ref` step is a route with no structure. A `peril_structure_ref` step is checked
    once per peril, on that peril's own component models, which `payloads` holds beside the
    pins once compile has resolved them. The one guard and its one comparison are
    `check_loss_treatment_route`; this only finds the routes. The message names authored
    identifiers, never a value (NFR-499).
    """
    for step in algorithm.steps:
        if not isinstance(step, RatingModelCallStep):
            continue
        if step.model_ref is not None:
            ref = str(step.model_ref)
            check_loss_treatment_route(
                f"step {step.step_id!r}", None, [(ref, loss_treatment_of(payloads[ref]))],
                # A route with no structure: the weight rule does not arise.
                exposure_column=None,
            )
            continue
        assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
        structure_ref = str(step.peril_structure_ref)
        structure = validated(
            PerilStructure, stored_payload(payloads, structure_ref), artifact=structure_ref
        )
        for peril in structure.perils:
            models = [
                route_model_of(str(ref), payloads[str(ref)], role=role)
                for ref, role in peril_model_roles(peril)
            ]
            check_loss_treatment_route(
                f"{structure_ref} peril {peril.peril!r}",
                peril.large_loss,
                models,
                method=peril.method,
                exposure_column=exposure_column_of(models),
            )


def exposure_column_of(models: Sequence[RouteModel]) -> str | None:
    """The column a quote's exposure is read from at compile (FR-189 dated line (f)): the
    frequency model's offset column, where that offset is `log_column`, else `None`. A frequency
    model with any other offset is refused by the guard naming `offset`. A route with no frequency
    model passes `None` and is not refused for it here: the one such peril, on the `burning_cost`
    method, is refused earlier, naming `method`. The column sets which cause is named first: the
    excess weight is compared with it before the kind and cap checks."""
    frequency = next((m for m in models if m.role == "frequency"), None)
    if frequency is None or frequency.offset_kind != "log_column":
        return None
    return frequency.offset_column


def _refuse_offset_loss_treatment(payloads: Mapping[str, Any]) -> None:
    """A model a GLM names as its offset is a route with no structure (ADR-2179)."""
    for consumer, payload in payloads.items():
        spec = payload.get("spec") if isinstance(payload, Mapping) else None
        offset = spec.get("offset") if isinstance(spec, Mapping) else None
        source = offset.get("offset_model_ref") if isinstance(offset, Mapping) else None
        if source is None:
            continue
        check_loss_treatment_route(
            f"{consumer} (offset)", None, [(str(source), loss_treatment_of(payloads[str(source)]))],
            # A route with no structure: the weight rule does not arise.
            exposure_column=None,
        )


def check_bundle_loss_treatments(bundle: Bundle) -> None:
    """The compile-time loss-treatment check, run on a stored Bundle (the sweep).

    Re-inlines exactly as `load_bundle` does, then calls the same walkers `compile_bundle`
    calls, over the payloads the Bundle carries, so compile and sweep share one comparison.
    Raises the `CodedError` of the first route that is refused, among them the owned
    `STORED_ARTIFACT_PAYLOAD_INVALID` when the carried algorithm payload is absent or does not
    validate. It is not itself a load guard: it is called by the read-only sweep, and a stored
    version keeps loading and pricing (ADR-2179).
    """
    stored = validated(
        RatingAlgorithm,
        stored_payload(bundle.resolved_payloads, bundle.algorithm_ref),
        artifact=bundle.algorithm_ref,
    )
    fragments = mounted_fragments(stored, bundle.pins, bundle.resolved_payloads)
    every = [
        inline_mounts(stored, fragments),
        *(inline_mounts(stored, fragments, purpose) for purpose in bundle.purpose_graphs),
    ]
    for each in every:
        _refuse_loss_treatment_routes(each, bundle.resolved_payloads)
    _refuse_offset_loss_treatment(bundle.resolved_payloads)


async def compile_bundle(
    version: RatingVersion, resolver: ArtifactResolver, *, check_loss_treatment: bool = True
) -> Bundle:
    """Compile a pinned `RatingVersion` to a self-contained Bundle (FR-239/240).

    Validates the whole structure: the algorithm's DAG, references, types, constraints
    and boundary guards (re-checked via `validate_algorithm`), the pins resolve to
    `approved` or better (FR-20), every `model_call` mode equals the version's
    `model_reference_mode` (FR-223), and no custom objective is unapproved, pinned or
    reached through a pinned model (FR-240).
    Every `table`, `lookup` and `model_call` step's ref is pinned at its exact version
    (FR-237, `check_step_refs_pinned`). Every `model_call` `feature_map` maps each input its
    pinned model requires, per component for a Peril Structure (FR-240,
    `check_model_call_coverage`), and no pinned GBM has a non-IDENTITY Factor (FR-222,
    `check_model_call_gbm_factors`), and no model with a loss treatment is reached except
    through a Peril Structure that states the same treatment (FR-127, FR-189, FR-240,
    ADR-2179). `check_loss_treatment=False` skips that one check, for a recompile for analysis
    of a version that already has a stored Bundle; a compile that stores a Bundle keeps it on.
    Each sub-graph mount is resolved from the version's pins (`RL-1309` G1) and inlined at its
    mount point (FR-217, `inline_mounts`), and every check above runs over the **inlined**
    algorithm, so a fragment's steps, references and expressions are checked as the parent's.
    Raises `ValueError` named with the first failure's code.
    """
    if version.algorithm_ref is None:
        _raise_named(
            "RATING_VERSION_UNPINNED",
            "the rating version has no algorithm_ref (FR-237)",
        )
    if version.pins is None:
        _raise_named(
            "RATING_VERSION_UNPINNED",
            "the rating version has no pins (FR-237)",
        )

    resolved_algorithm = await resolver.resolve(version.algorithm_ref)
    algorithm = validated(
        RatingAlgorithm, resolved_algorithm.payload, artifact=version.algorithm_ref
    )

    # RL-859: FR-240 clause (2) ("all references resolvable and at a sufficient
    # maturity") named four of five pin kinds — the loop below — and left the algorithm
    # itself unchecked. Checked here, at the point it is already resolved, rather than
    # added to `all_refs`: that list is resolved a second time below, and
    # `version.algorithm_ref` must not be fetched twice.
    algorithm_exempt = version.algorithm_ref.type in _MATURITY_CHECK_EXEMPT
    if not algorithm_exempt and resolved_algorithm.status not in _APPROVED_OR_BETTER:
        _raise_named(
            "PIN_NOT_APPROVED",
            f"{version.algorithm_ref} is {resolved_algorithm.status!r}, not approved or "
            "better (FR-20)",
        )

    pins = version.pins
    mounted, fragments, inlined, purpose_inlined = await _inline_pinned(algorithm, pins, resolver)
    every_inlined = [inlined, *purpose_inlined.values()]
    _refuse_mount_port_type_mismatch(algorithm, fragments)

    for each in every_inlined:
        issues = validate_algorithm(each)
        if issues:
            _raise_named(issues[0].code, issues[0].message)
        try:
            check_model_reference_mode(version, each)
        except ModelReferenceModeError as exc:
            # NFR-499: kept by class, not by shape; its text is the step id and the two modes.
            _raise_named("MODEL_REFERENCE_MODE_INCONSISTENT", str(exc))
        check_step_refs_pinned(each, pins)
        _refuse_peril_model_calls(each)

    payloads: dict[str, Any] = {str(version.algorithm_ref): resolved_algorithm.payload}
    all_refs: list[ArtifactRef] = [
        *pins.rate_tables,
        *pins.models,
        *pins.reference_tables,
        *pins.custom_objectives,
        *pins.sub_graphs,
    ]
    resolved_pins: dict[str, ResolvedArtifact] = {}
    ancestry: dict[str, tuple[str, ...]] = {}
    for ref in all_refs:
        resolved = mounted.get(str(ref)) or await resolver.resolve(ref)
        exempt = ref.type in _MATURITY_CHECK_EXEMPT
        if not exempt and resolved.status not in _APPROVED_OR_BETTER:
            _raise_named(
                "PIN_NOT_APPROVED",
                f"{ref} is {resolved.status!r}, not approved or better (FR-20)",
            )
        payloads[str(ref)] = resolved.payload
        _carry_glm_inputs(payloads, resolved, ancestry)
        resolved_pins[str(ref)] = resolved
    component_refs: list[ArtifactRef] = []
    for ref in version.pins.models:
        if ref.type != "peril_structure":
            continue
        components = await _resolve_peril_components(
            ref, resolved_pins[str(ref)].payload, resolver, resolved_pins
        )
        for component_ref, component in components.items():
            payloads[component_ref] = component.payload
            _carry_glm_inputs(payloads, component, ancestry)
            resolved_pins.setdefault(component_ref, component)
            component_refs.append(validated(ArtifactRef, component_ref, artifact=ref))
    await _refuse_unapproved_objectives(version, payloads, resolver, component_refs)
    await _refuse_control_factor_keys(version, payloads, resolver)
    _refuse_unparseable_cells(version, payloads)
    for each in every_inlined:
        _refuse_control_factor_model_calls(each, resolved_pins)
        check_model_call_coverage(each, resolved_pins)
        check_model_call_gbm_factors(each, resolved_pins)
        check_model_call_columns(each, resolved_pins)
        check_model_call_input_types(each, resolved_pins)
        if check_loss_treatment:
            _refuse_loss_treatment_routes(each, payloads)
    if check_loss_treatment:
        _refuse_offset_loss_treatment(payloads)

    graph = to_jdm(inlined)
    purpose_graphs = {p: to_jdm(a) for p, a in purpose_inlined.items()}
    records = tuple(
        GroupingAncestry(grouping=grouping, ancestors=ancestors)
        for grouping, ancestors in sorted(ancestry.items())
    )
    return Bundle(
        algorithm_ref=str(version.algorithm_ref),
        graph=graph,
        resolved_payloads=payloads,
        pins=pins,
        purpose_graphs=purpose_graphs,
        grouping_ancestry=records,
        content_hash=bundle_hash(graph, pins, purpose_graphs, records),
        compiled_at=datetime.now(UTC),
    )


__all__ = [
    "ALGORITHM_CHECKS",
    "STRING_CHECKS",
    "ArtifactResolver",
    "Bundle",
    "JdmGraph",
    "ResolvedArtifact",
    "ValidationIssue",
    "assert_integer_minor_round_trip",
    "bool_fed_numeric_inputs",
    "bool_input_type_mismatch",
    "bundle_hash",
    "check_bundle_loss_treatments",
    "check_model_call_columns",
    "check_model_call_coverage",
    "check_model_call_gbm_factors",
    "check_model_call_input_types",
    "check_rateable_intent",
    "check_step_refs_pinned",
    "compile_bundle",
    "fragment_output_type_issues",
    "numeric_model_inputs",
    "output_type_issues",
    "peril_component_refs",
    "peril_model_refs",
    "peril_model_roles",
    "producer_types",
    "refuse_control_in_features",
    "to_jdm",
    "validate_algorithm",
]


async def check_rateable_intent(version: RatingVersion, resolver: ArtifactResolver) -> None:
    """Re-run compile's two `control`-intent guards over a version's pins as they resolve now.

    FR-88 / FR-240, for a version compiled before those guards existed and for the half a stored
    Bundle cannot show `load_bundle`: a rate table key's Factor and a GBM's features (a Bundle
    carries neither). Only `_refuse_control_factor_keys` and `_refuse_control_factor_model_calls`
    run, so a version is not refused at deploy for a rule unrelated to FR-88; the resolution and
    inlining are compile's own (`_inline_pinned`). Raises `CodedError` named
    `CONTROL_FACTOR_IN_RATEABLE_PATH`.
    """
    if version.algorithm_ref is None or version.pins is None:
        _raise_named("RATING_VERSION_UNPINNED", "the rating version has no pins (FR-237)")
    pins = version.pins
    algorithm = validated(
        RatingAlgorithm,
        (await resolver.resolve(version.algorithm_ref)).payload,
        artifact=version.algorithm_ref,
    )
    _, _, inlined, purpose_inlined = await _inline_pinned(algorithm, pins, resolver)
    payloads: dict[str, Any] = {}
    resolved_pins: dict[str, ResolvedArtifact] = {}
    for ref in (*pins.rate_tables, *pins.models):
        resolved = await resolver.resolve(ref)
        payloads[str(ref)] = resolved.payload
        resolved_pins[str(ref)] = resolved
    for ref in pins.models:
        if ref.type == "peril_structure":
            components = await _resolve_peril_components(
                ref, resolved_pins[str(ref)].payload, resolver, resolved_pins
            )
            for component_ref, component in components.items():
                resolved_pins.setdefault(component_ref, component)
    await _refuse_control_factor_keys(version, payloads, resolver)
    for each in [inlined, *purpose_inlined.values()]:
        _refuse_control_factor_model_calls(each, resolved_pins)
