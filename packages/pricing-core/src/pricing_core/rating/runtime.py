"""`CompiledBundle`, `load_bundle`, and the JDM wire translation (03 §5.2, FR-243,
WK-671 Task 1.3).

**Two types, deliberately not one** (RL-867,
`docs/rulings/RL-00867-compiledbundle-is-spec-only-bundle-is-the-only-thing-that-exists-and-they-are-not-the-same-type.md`).
`Bundle` (`pricing_core.rating.compile`) is the record: a frozen, JSON-shaped, hashable,
Redis-cacheable `BaseModel`. `CompiledBundle` is what a warm worker holds after loading
one — a live `zen.ZenDecision` handle plus any GBM boosters deserialised into objects — and
it is never itself serialised. `load_bundle` is the hydration step between them, and per
RL-876 it is pure with respect to any cache: it consults none, registers itself in no
global, and starts no background task. Where a `CompiledBundle` is held across calls (a
per-worker slot, bounded, keyed by `Bundle.content_hash`) is Slice 2's Task 2.1 (RL-882)
— outside this module.

**The translation gap this module closes.** `to_jdm` (`compile.py`) produces a `JdmGraph`
keyed by `step_id`, with `produces`/`consumes` lists standing in for edges — pricing-core's
own intermediate form. The ZEN engine's Python binding consumes a different shape entirely:
a node **list** plus an explicit **edge list**, verified live against `zen.ZenEngine` rather
than assumed from any binding's docstring
(`docs/plans/PL-00846-wk-671-slice-1-evaluator-core-its-prerequisites-and-the-latency-harness.md`,
*Verified facts*). `to_wire` is that translation.

**What this module does not yet translate.** A `constraint` step's wire translation was
Task 1.3's own scope cut, resolved by Task 1.4 (`_constraint_node`, below) — the DAG-wide
disposition (decline vs. clamp vs. error, collecting reason codes) is `score_one`'s, read
from the `{step_id}__violated` flags this module computes, never decided inside the graph
itself. A `lookup` step's `as_at` window is translated per rule as a ZEN unary test,
`date($) >= date(from) and date($) < date(to)` (`_as_at_window`; the half-open interval of
`01` FR-69, open-ended when `to` is absent). ZEN's comparison operators refuse two strings
(verified live — `'b' > 'a'` raises `vmError: Opcode Compare: Unsupported type`), so both
sides go through `date()`. That function reads an offset as UTC, so the value it receives
must be a bare `YYYY-MM-DD`: `score.py`'s `_check_as_at_values` refuses anything else before
the engine runs (FR-221; PL 9688 DP-1). FD-1420 recorded the exact-key translation this
replaces.
"""

from __future__ import annotations

import heapq
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Any
from uuid import UUID

import polars as pl
import zen

from model_schema.graph_errors import GraphCycleError
from model_schema.modelling import (
    FIT_RESULT_ADAPTER,
    MODEL_SPEC_ADAPTER,
    Banding,
    Factor,
    GbmFitResult,
    GlmFitResult,
    GlmSpec,
    Grouping,
)
from model_schema.perils import LargeLossKind, PerilComponent, PerilMethod, PerilStructure
from model_schema.rating import (
    GroupingAncestry,
    RatingAlgorithm,
    RatingLookupStep,
    RatingModelCallStep,
    RatingTableStep,
)
from pricing_core.modelling.errors import ModellingError
from pricing_core.modelling.factors import consumed_features, required_model_inputs
from pricing_core.modelling.gbm import GbmFitError, load_gbm_booster, predict_gbm
from pricing_core.modelling.predict import (
    GlmRowPlan,
    PredictionError,
    check_term_domains,
    fitted_levels,
    linear_predictor_row,
    predict_glm_row,
)
from pricing_core.rating.compile import (
    Bundle,
    JdmGraph,
    cell_parses,
    check_step_refs_pinned,
    peril_component_refs,
    refuse_control_in_features,
)
from pricing_core.rating.inline import inline_mounts, mounted_fragments
from pricing_core.rating.stored_payload import (
    STORED_PAYLOAD_INVALID,
    artifact_name,
    stored_field,
    stored_fit_result,
    stored_payload,
    validated,
)
from pricing_core.safe_error import CodedError

__all__ = [
    "CELL_GUARD_PREFIX",
    "MISS_GUARD_PREFIX",
    "MODEL_CALL_ERROR_KEY",
    "UNPARSEABLE_CELL",
    "CompiledBundle",
    "clamp_keys",
    "exact_key",
    "exact_read_names",
    "load_bundle",
    "to_wire",
]

_INPUT_ID = "input"
_OUTPUT_ID = "output"
#: The generated node that reads every reported name through `string()` (`RL-1329` §2), and
#: the result-key prefix of what it writes.
_EXACT_ID = "__exact_reads"
EXACT_PREFIX = "__exact__"

#: Reserved key a `model_call` handler uses to report a failure through normal engine data
#: flow rather than an exception (WK-671 Task 1.4, resolving the finding below). `$`-prefixed
#: to match the engine's own reserved `$nodes` key and stay clear of any user-declared
#: `produces` name.
MODEL_CALL_ERROR_KEY = "$model_call_error"

#: What a rate-table cell the engine cannot parse is written as on the wire (FD-1648 (b), FD-1478;
#: `03` FR-255). The engine omits the output of a decision-table row it cannot read, which no
#: field of its error tells from a miss; a string literal exists, so it is in the result, and
#: `score.py`'s `_check_unparseable_cells` refuses it. A clean table never carries it: its wire
#: is byte-identical (FR-239, the clause for a defective cell).
UNPARSEABLE_CELL = "__UNPARSEABLE_CELL__"

#: The node ids of the diagnostic guards `to_wire(guards=...)` adds after a table or lookup step.
#: They exist only in the lazily built diagnostic decision (`PurposeEvaluation.diagnose`), never
#: in the live one, so a quote that scores pays for neither (NFR-489).
CELL_GUARD_PREFIX = "__cell_guard__"
MISS_GUARD_PREFIX = "__miss_guard__"

#: The engine node `type` each `RatingAlgorithm` step type translates to (Task 1.3 Step 3,
#: rules 3/5/6, widened by Task 1.4 for `constraint`). `input` and `output` are handled
#: separately — see `to_wire` — because the engine wants exactly one of each, not one per
#: declared step (Step 3, rule 2).
_ENGINE_NODE_TYPE: Mapping[str, str] = {
    "expression": "expressionNode",
    "lookup": "decisionTableNode",
    "table": "decisionTableNode",
    "model_call": "customNode",
    "constraint": "expressionNode",
}

#: A rate/reference table key's declared type, rendered as a ZEN literal (exact-match
#: only — see the module docstring's `interpolation` gap). `string`/`date` are quoted;
#: `int`/`bool` are already bare ZEN literals once read from the cell's own string form.
_QUOTED_KEY_TYPES = frozenset({"string", "date"})


def _model_call_failure(
    step: RatingModelCallStep, message: str, context: Mapping[str, Any]
) -> dict[str, Any]:
    """Resolves the Task 1.3 finding: report a `model_call` failure through data flow, not
    an exception.

    **The finding, verified live in Task 1.3 and not repeated here.** A `customHandler`'s
    raised exception is swallowed by the `zen` binding: whatever a handler raises — a bare
    `ValueError`, a custom exception subclass, any message — surfaces from
    `ZenDecision.evaluate()`/`async_evaluate()` as the *same* generic
    `RuntimeError: {"type":"NodeError","source":"Failed to run custom node handler",
    "nodeId":"<id>"}`, with the original type, message and code all discarded. `score_one`
    cannot recover *why* a `model_call` failed by catching and reading that exception.

    **Design chosen: a sentinel in the handler's own returned `output`** — the finding named
    two candidate channels, this one and a mutable side-channel the handler and `score_one`
    would share. **The side-channel is rejected, not merely left aside.** `CompiledBundle`
    is held once and scored many times, including *concurrently* — `async_evaluate`'s own
    throughput gain (RL-868) comes from releasing the GIL during native execution, and
    Task 1.4's own concurrency smoke test runs many `score_one` calls against one shared
    `CompiledBundle` via `asyncio.gather`. A mutable slot captured in this closure would be
    shared by every one of those calls; nothing in this codebase has verified which OS
    thread a `customHandler` callback actually runs on, so a slot written by one quote's
    failing `model_call` could be read back by a different quote's `score_one` before its
    own call completes — exactly the "corruption or cross-talk" that smoke test exists to
    catch, and building a channel that could fail it would be reckless rather than merely
    unverified. A sentinel key in the handler's returned `output` carries no such risk: it
    travels through the identical mechanism every other produced value already uses
    (`passThrough`, verified live in Task 1.3 and re-verified for this exact shape in Task
    1.4 — a handler returning `{"output": {..., MODEL_CALL_ERROR_KEY: ...}}` puts that key
    straight into `async_evaluate()`'s own `result`, no exception at all), which the engine
    already isolates per call — the same isolation that keeps two concurrent quotes' own
    computed values from crossing.

    Also returns a zero for every name `step` declares in `produces`, so a downstream
    `expression`/`constraint` step referencing this step's output does not hit the engine's
    own *undefined variable* failure on top of this one — `score_one` checks
    `MODEL_CALL_ERROR_KEY` before trusting any computed value, so the zero is never read as
    a real prediction.
    """
    output: dict[str, Any] = {**context, **{str(name): 0 for name in _as_list(step.produces)}}
    output[MODEL_CALL_ERROR_KEY] = f"MODEL_CALL_FAILED: {message}"
    return {"output": output}


def _same_value(a: Any, b: Any) -> bool:
    """Equal, or both NaN: NaN is the one value unequal to itself (FD-1780)."""
    return bool(a == b or (a != a and b != b))


def _as_list(value: Any) -> list[Any]:
    """Match `compile.py`'s own `_as_list`: an already-list value is returned as-is."""
    return value if isinstance(value, list) else [value]


_SENTINEL_LITERAL = json.dumps(UNPARSEABLE_CELL)


def _guard_node(
    step_id: str, prefix: str, names: Sequence[str], test: str
) -> dict[str, Any]:
    """A diagnostic `expressionNode` after `step_id`: for each produced `name`, fail on
    `test.format(name)`. The engine's failure then carries *this* node's id, which says what
    went wrong (a bad cell, a miss) where the consumer's id cannot."""
    guard_id = f"{prefix}{step_id}"
    return {
        "id": guard_id,
        "type": "expressionNode",
        "name": guard_id,
        "position": {"x": 0, "y": 0},
        "content": {
            "expressions": [
                {
                    "id": f"{guard_id}_e{i}",
                    "key": f"{guard_id}__{name}",
                    "value": f"{test.format(name)} ? 1 * null : true",
                }
                for i, name in enumerate(names)
            ],
            "passThrough": True,
        },
    }


def _edge(source: str, target: str) -> dict[str, str]:
    return {"id": f"e_{source}_{target}", "type": "edge", "sourceId": source, "targetId": target}


def _quote(value: str, key_type: str) -> str:
    """One rate/reference table cell's raw string value, as a ZEN equality literal."""
    if key_type in _QUOTED_KEY_TYPES:
        return "'" + value.replace("'", "\\'") + "'"
    return value


def _single_produced_name(node: dict[str, Any], step_id: str) -> str:
    names = _as_list(node["produces"])
    if len(names) != 1:
        raise NotImplementedError(
            f"expression step {step_id!r} produces {names!r}; to_wire only supports "
            "exactly one produced name per expression step."
        )
    return str(names[0])


def _expression_node(step_id: str, node: dict[str, Any]) -> dict[str, Any]:
    """Step 3, rule 3: every `expressionNode` sets `passThrough`, or the premium ladder's
    intermediate rungs never reach the terminal result (Verified facts item 3)."""
    key = _single_produced_name(node, step_id)
    return {
        "id": step_id,
        "type": "expressionNode",
        "name": step_id,
        "position": {"x": 0, "y": 0},
        "content": {
            "expressions": [{"id": f"{step_id}_e", "key": key, "value": node["expr"]}],
            "passThrough": True,
        },
    }


def _rate_table_rows(
    payload: Mapping[str, Any] | None, *, artifact: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]], str]:
    """A `RateTableVersion` payload's rows, as `to_wire` needs them.

    Returns `(rows, keys, value_column_name)`. `rows` are the raw cell dicts
    (`dict[str, str]`, `rate_tables.py::_wire_rows`); `keys` are `RateTableKey` dumps.
    """
    if payload is None:
        return [], [], ""
    keys = list(payload.get("keys") or [])
    value = stored_field(payload, "value", artifact=artifact)
    value_column = str(stored_field(value, "name", artifact=artifact))
    rows = list(payload.get("rows") or [])
    return rows, keys, value_column


def _reference_rows(payload: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """A `ReferenceTableVersion`-shaped payload's rows (`{"rows": [ReferenceRow, ...]}`,
    `rating_versions.py::_Resolver.resolve`'s `reference_table` branch)."""
    if payload is None:
        return []
    return list(payload.get("rows") or [])


def _as_at_window(row: Mapping[str, Any]) -> str:
    """One reference row's validity as a ZEN unary test on the step's `as_at` value.

    `01` FR-69's half-open `[effective_from, effective_to)`; an absent `effective_to` is
    open-ended. ZEN refuses `<` between strings, so both sides go through `date()` (verified
    on zen-engine 0.53.0, PL-1447 Task 0 run 1). The bounds are re-rendered through
    `date.fromisoformat`, so a malformed row raises here, at load, never inside the graph.
    """
    lower = date.fromisoformat(str(row["effective_from"])).isoformat()
    window = f"date($) >= date('{lower}')"
    if row.get("effective_to") is not None:
        upper = date.fromisoformat(str(row["effective_to"])).isoformat()
        window += f" and date($) < date('{upper}')"
    return window


def _decision_table_node(
    step_id: str, node: dict[str, Any], payloads: Mapping[str, Any]
) -> dict[str, Any]:
    """Step 3, rule 5: a `table`/`lookup` step becomes a `decisionTableNode`.

    Real row data comes from `payloads` (`Bundle.resolved_payloads`), keyed by the ref
    string `to_jdm` already carries on the node (`ArtifactRef.__str__`'s canonical wire
    form — `ArtifactRef` serialises to that string in both Python and JSON mode). `to_wire`
    is called with `payloads={}` when nothing is resolvable yet (a structural-only call);
    that produces a `decisionTableNode` with no inputs/outputs/rules rather than raising,
    since a not-yet-hydrated graph is not this function's failure to report.
    """
    kind = node["type"]
    produced = _as_list(node["produces"])
    output_name = str(produced[0]) if produced else ""
    key_exprs = [str(k) for k in _as_list(node.get("key_expr") or [])]

    if kind == "table":
        interpolation = node.get("interpolation", "none")
        if interpolation != "none":
            raise NotImplementedError(
                f"table step {step_id!r} declares interpolation={interpolation!r}; "
                "to_wire only translates interpolation='none' (exact-match rows) — see "
                "this module's docstring."
            )
        ref = str(node["rate_table_ref"])
        rows, keys, value_column = _rate_table_rows(payloads.get(ref), artifact=ref)
        key_names = [str(k["name"]) for k in keys]
        inputs = [
            {"id": f"i{i}", "name": name, "field": key_exprs[i] if i < len(key_exprs) else name}
            for i, name in enumerate(key_names)
        ]
        rules = [
            {
                "_id": f"r{i}",
                **{
                    f"i{j}": _quote(str(row[key_names[j]]), str(keys[j]["type"]))
                    for j in range(len(key_names))
                },
                "o0": cell if cell_parses(cell := str(row[value_column])) else _SENTINEL_LITERAL,
            }
            for i, row in enumerate(rows)
        ]
    else:  # "lookup"
        ref = str(node["reference_table_ref"])
        rows = _reference_rows(payloads.get(ref))
        inputs = [
            {"id": "i0", "name": "key", "field": key_exprs[0] if key_exprs else "key"},
            {"id": "i1", "name": "as_at", "field": str(node["as_at"])},
        ]
        rules = [
            {
                "_id": f"r{i}",
                "i0": _quote(str(row["key"]), "string"),
                "i1": _as_at_window(row),
                "o0": json.dumps(str(row.get("payload", {}).get(output_name, ""))),
            }
            for i, row in enumerate(rows)
            if output_name in (row.get("payload") or {})
        ]

    return {
        "id": step_id,
        "type": "decisionTableNode",
        "name": step_id,
        "position": {"x": 0, "y": 0},
        "content": {
            "hitPolicy": "first",
            "inputs": inputs,
            "outputs": [{"id": "o0", "name": output_name, "field": output_name}],
            "rules": rules,
            "passThrough": True,
            "inputField": None,
            "outputPath": None,
            "executionMode": "single",
        },
    }


def clamp_keys(step_id: str) -> tuple[str, str, str]:
    """`(before, min, max)` result keys a clamp step's node writes (`RL-1329` §2 step 5)."""
    return f"{step_id}__before", f"{step_id}__min", f"{step_id}__max"


def _constraint_node(step_id: str, node: dict[str, Any]) -> dict[str, Any]:
    """A `constraint` step becomes an `expressionNode` (WK-671 Task 1.4, RL-875).

    Resolves the scope cut this module's own docstring named: `on_violation`'s three modes
    and `clamp_bounds`' semantics were left untranslated pending `score_one`'s design
    (RL-875's decline representation). Two things are computed here, and nothing more —
    the *disposition* (decline vs. clamp vs. error, and collecting reason codes) is
    `score_one`'s, read from these values after one full evaluation, never decided inside
    the graph:

    1. `{step_id}__violated`: `!(condition)` — verified live that `!` negates a boolean in
       this engine (`not(...)` also works; `!` is used for brevity).
    2. For `on_violation="clamp"` only: the clamped replacement for the single name the step
       `produces`, keyed to the *same* name so `passThrough` overrides the pre-clamp value
       for every downstream consumer — verified live that a later node's `passThrough`
       output for a key a prior node also produced is what survives to the terminal result.
       Built from `clamp_bounds` (`{"min"|"max": "<expr>"}`, either or both) using the
       ternary operator, **not** an `if(cond, a, b)` function — verified live that ZEN has
       no such function (`zen.compile_expression` / decision creation both fail on it; this
       is exactly `compile.py`'s `_check_vocabulary`'s own warning about functions the
       spec's prose names that the engine does not have) — `cond ? a : b` is the form that
       works.

    A `decline`/`error` step (or a `clamp` step declaring no `produces`) emits only the
    `__violated` flag; the pre-existing value it `consumes` is left untouched, which is
    exactly FR-256's "the ladder stays fully populated" for a declined quote.
    """
    violated_key = f"{step_id}__violated"
    expressions: list[dict[str, Any]] = [
        {"id": f"{step_id}_v", "key": violated_key, "value": f"!({node['condition']})"}
    ]

    produced = _as_list(node.get("produces") or [])
    if node["on_violation"] == "clamp" and produced:
        consumed = _as_list(node.get("consumes") or [])
        if not consumed:
            raise NotImplementedError(
                f"constraint step {step_id!r} declares on_violation='clamp' and produces "
                f"{produced!r} but consumes nothing — to_wire has no source value to clamp."
            )
        bounds = node.get("clamp_bounds") or {}
        if not bounds:
            raise NotImplementedError(
                f"constraint step {step_id!r} declares on_violation='clamp' but no "
                "clamp_bounds — nothing to clamp towards."
            )
        before_key, min_key, max_key = clamp_keys(step_id)
        # Exact reads, ahead of the clamp expression that overwrites the name in place
        # (`RL-1329` §2 step 5): the value before the clamp, and each bound present.
        expressions.append(
            {"id": f"{step_id}_b", "key": before_key, "value": f"string({consumed[0]})"}
        )
        if "min" in bounds:
            expressions.append(
                {"id": f"{step_id}_n", "key": min_key, "value": f"string({bounds['min']})"}
            )
        if "max" in bounds:
            expressions.append(
                {"id": f"{step_id}_x", "key": max_key, "value": f"string({bounds['max']})"}
            )
        value_expr = str(consumed[0])
        if "min" in bounds:
            value_expr = f"({value_expr} < ({bounds['min']}) ? ({bounds['min']}) : {value_expr})"
        if "max" in bounds:
            value_expr = f"({value_expr} > ({bounds['max']}) ? ({bounds['max']}) : {value_expr})"
        expressions.append({"id": f"{step_id}_c", "key": str(produced[0]), "value": value_expr})

    return {
        "id": step_id,
        "type": "expressionNode",
        "name": step_id,
        "position": {"x": 0, "y": 0},
        "content": {"expressions": expressions, "passThrough": True},
    }


def exact_key(name: str) -> str:
    """The result key under which the engine's exact `string()` value of `name` arrives."""
    return f"{EXACT_PREFIX}{name}"


def exact_read_names(graph: JdmGraph) -> list[str]:
    """The names an `output` step reports — the source of every ladder rung and declared
    output — in declaration order, each once (`RL-1329` §2 step 1)."""
    names: dict[str, None] = {}
    for node in graph.nodes.values():
        if node["type"] == "output":
            consumed = _as_list(node.get("consumes") or [])
            if consumed:
                names[str(consumed[0])] = None
    return list(names)


def _exact_read_node(names: Sequence[str]) -> dict[str, Any]:
    """One generated node, after every step, that reads each reported name through the
    engine's `string()`: the exact decimal, never the float that crosses the binding
    (`RL-1329` §1 departure 1, FR-273's string limb). Generated text, so RL-1312's
    authored-string check does not read it."""
    return {
        "id": _EXACT_ID,
        "type": "expressionNode",
        "name": _EXACT_ID,
        "position": {"x": 0, "y": 0},
        "content": {
            "expressions": [
                {"id": f"{_EXACT_ID}_{index}", "key": exact_key(name), "value": f"string({name})"}
                for index, name in enumerate(names)
            ],
            "passThrough": True,
        },
    }


def _model_call_node(step_id: str) -> dict[str, Any]:
    """Step 3, rule 6: a `model_call` step becomes a `customNode`.

    The engine requires `content` to be exactly `{"kind": ..., "config": ...}` (verified
    live — a `customNode` with any other content shape fails decision creation with
    `missing field 'kind'`/`'config'`). No routing data needs to live in `config`: the
    handler `load_bundle` installs closes over the algorithm and the resolved payloads,
    and looks the step up by `request.node["id"]`, which equals `step_id` here.
    """
    return {
        "id": step_id,
        "type": "customNode",
        "name": step_id,
        "position": {"x": 0, "y": 0},
        "content": {"kind": "model_call", "config": {}},
    }


def _dependency_order(graph: JdmGraph, interior_ids: Sequence[str]) -> list[str]:
    """The interior steps in a stable topological order (FR-212, FD-1425).

    A Rating Algorithm is a DAG, so the order its steps are listed in carries no meaning and
    must never decide wiring. The dependency rule is `RatingAlgorithm._graph_invariants`'s: a
    step depends on every other producer of each name it consumes, never on itself (the clamp
    that consumes and re-produces a name). Kahn's algorithm, always taking the ready step
    listed first: an already-ordered list comes back unchanged, so its wire is unchanged.
    """
    position = {step_id: i for i, step_id in enumerate(interior_ids)}
    producers: dict[str, list[str]] = {}
    for step_id in interior_ids:
        for name in _as_list(graph.nodes[step_id]["produces"]):
            producers.setdefault(str(name), []).append(step_id)
    dependents: dict[str, list[str]] = {step_id: [] for step_id in interior_ids}
    pending: dict[str, int] = {}
    for step_id in interior_ids:
        needs = {
            producer
            for name in _as_list(graph.nodes[step_id]["consumes"])
            for producer in producers.get(str(name), ())
            if producer != step_id
        }
        pending[step_id] = len(needs)
        for producer in needs:
            dependents[producer].append(step_id)
    ready = [position[step_id] for step_id in interior_ids if pending[step_id] == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        step_id = interior_ids[heapq.heappop(ready)]
        order.append(step_id)
        for other in dependents[step_id]:
            pending[other] -= 1
            if pending[other] == 0:
                heapq.heappush(ready, position[other])
    if len(order) != len(interior_ids):
        # Unreachable for a saved algorithm: `_graph_invariants` refused the cycle at save.
        raise GraphCycleError("the rating DAG contains a cycle (FR-212)")
    return order


def to_wire(
    graph: JdmGraph,
    payloads: Mapping[str, Any] | None = None,
    *,
    guards: Mapping[str, tuple[Sequence[str], bool]] | None = None,
) -> dict[str, Any]:
    """Translate pricing-core's `JdmGraph` into the JDM shape zen's binding consumes.

    `JdmGraph` is pricing-core's own intermediate form: a dict keyed by `step_id` with
    `produces`/`consumes` lists standing in for edges. The engine wants a node *list* plus
    an explicit edge list — verified against a live `ZenEngine().create_decision(...)`
    call, never a docstring (see this module's own docstring and
    `docs/plans/PL-00846-wk-671-slice-1-evaluator-core-its-prerequisites-and-the-latency-harness.md`'s
    *Verified facts*).

    `input`/`output`-typed steps are **not** translated 1:1 — the engine wants exactly one
    `inputNode` and one `outputNode` (Step 3, rule 2), so every input step collapses into
    the single `inputNode` and every output step's declared name is reached through the
    single `outputNode`. The interior steps form **one path** from `inputNode` to the sink,
    in `_dependency_order`'s stable topological order, never the list order (FD-1425): each
    node has exactly one incoming edge, so no merge happens anywhere and a name's final
    producer writes it after every earlier copy. A name an interior step consumes that no
    other interior step produces is read off `inputNode`, which relays the whole evaluate()
    context verbatim (verified live — an unreferenced context key still appears in the
    terminal result). Every node carries its entire received context forward
    (`passThrough`, rule 3), so each produced value reaches the result along the path; a
    linear algorithm (`[in, A, B, out]`) wires exactly as the per-name edges did.

    `payloads` (`Bundle.resolved_payloads`) hydrates `table`/`lookup` steps with real row
    data; omitted, those steps produce a structurally valid but empty decision table.

    `guards` maps a `table`/`lookup` step to its produced names and whether it is
    `on_miss="error"`. Omitted (the live decision), the wire gains nothing. Given, a `table`
    gets a node after it that fails on an `UNPARSEABLE_CELL` output and, when the flag is set,
    a node that fails on an absent one, in that order: the diagnostic decision
    `PurposeEvaluation.diagnose` re-runs a failed quote through (FR-255).
    """
    payloads = payloads or {}
    unsupported = sorted(
        {
            f"{step_id} ({node['type']})"
            for step_id, node in graph.nodes.items()
            if node["type"] not in _ENGINE_NODE_TYPE and node["type"] not in ("input", "output")
        }
    )
    if unsupported:
        raise NotImplementedError(f"to_wire has no wire translation for step(s) {unsupported}.")

    interior_ids = _dependency_order(
        graph,
        [step_id for step_id, node in graph.nodes.items() if node["type"] in _ENGINE_NODE_TYPE],
    )

    wire_nodes: list[dict[str, Any]] = [
        {"id": _INPUT_ID, "type": "inputNode", "name": "Request", "position": {"x": 0, "y": 0}}
    ]
    edges: list[dict[str, Any]] = []

    previous = _INPUT_ID
    for step_id in interior_ids:
        node = graph.nodes[step_id]
        kind = node["type"]
        edges.append(_edge(previous, step_id))
        previous = step_id

        if kind == "expression":
            wire_nodes.append(_expression_node(step_id, node))
        elif kind in ("table", "lookup"):
            wire_nodes.append(_decision_table_node(step_id, node, payloads))
        elif kind == "constraint":
            wire_nodes.append(_constraint_node(step_id, node))
        else:
            wire_nodes.append(_model_call_node(step_id))

        if guards and step_id in guards:
            names, miss_is_error = guards[step_id]
            specs = [(CELL_GUARD_PREFIX, f"{{}} == {_SENTINEL_LITERAL}")] if kind == "table" else []
            specs += [(MISS_GUARD_PREFIX, "{} == null")] if miss_is_error else []
            for prefix, test in specs:
                guard = _guard_node(step_id, prefix, names, test)
                wire_nodes.append(guard)
                edges.append(_edge(previous, guard["id"]))
                previous = guard["id"]

    exact_names = exact_read_names(graph)
    if exact_names:
        wire_nodes.append(_exact_read_node(exact_names))
        edges.append(_edge(previous, _EXACT_ID))
        edges.append(_edge(_EXACT_ID, _OUTPUT_ID))
    elif interior_ids:
        edges.append(_edge(previous, _OUTPUT_ID))

    wire_nodes.append(
        {"id": _OUTPUT_ID, "type": "outputNode", "name": "Response", "position": {"x": 0, "y": 0}}
    )
    return {"nodes": wire_nodes, "edges": edges}


class _ModelCallRefusal(Exception):  # noqa: N818 — a control-flow carrier, never escapes
    """A `model_call` that cannot be scored; the handler turns it into `_model_call_failure`."""


def step_model_refs(step: RatingModelCallStep, payloads: Mapping[str, Any]) -> list[str]:
    """The model refs a step scores through: its one model, or a Peril Structure's components.

    A structure's components are read from the structure's own payload, which the Bundle
    carries (`RL-1459` DP-A3-3; NFR-491), in peril order and without repeats.
    """
    if step.model_ref is not None:
        return [str(step.model_ref)]
    assert step.peril_structure_ref is not None  # exactly one is set (FR-222)
    structure = validated(
        PerilStructure,
        stored_payload(payloads, step.peril_structure_ref),
        artifact=step.peril_structure_ref,
    )
    return [str(ref) for ref in peril_component_refs(structure)]


def _required_slugs(
    step: RatingModelCallStep,
    payloads: Mapping[str, Any],
    glm_scorers: Mapping[str, _GlmScorer],
) -> frozenset[str]:
    """The feature slugs the models a step scores require (`required_model_inputs`, FR-240).

    The definition `check_model_call_coverage` completes the `feature_map` against at compile;
    the handler tests the same slugs for presence at score. A GLM's Factors come from its
    scorer, a GBM scores with none (`feature_order` alone). A pin the Bundle does not carry
    contributes none: `load_bundle` refuses that elsewhere.
    """
    ref_of_step = step.model_ref or step.peril_structure_ref
    if ref_of_step is None or str(ref_of_step) not in payloads:
        return frozenset()
    required: set[str] = set()
    for ref in step_model_refs(step, payloads):
        if ref not in payloads:
            continue
        scorer = glm_scorers.get(ref)
        factors = scorer.factors if scorer is not None else ()
        fit_result = stored_fit_result(payloads, ref)
        try:
            order = consumed_features(fit_result)
        except ValueError:
            raise CodedError(
                f"{STORED_PAYLOAD_INVALID}: "
                f"the stored payload of {artifact_name(ref)} carries a fit result "
                "from which no feature list can be read (FR-240)"
            ) from None
        required.update(required_model_inputs(factors, order))
    return frozenset(required)


def _predict_model(
    step: RatingModelCallStep,
    ref_str: str,
    payloads: Mapping[str, Any],
    boosters: Mapping[str, object],
    glm_scorers: Mapping[str, _GlmScorer],
    feature_row: Mapping[str, Any],
    context: Mapping[str, Any],
) -> float:
    """One pinned model's unrounded prediction on the quote's one-row frame (FR-222, FR-193).

    The one per-kind dispatch: a direct `model_call` and every component of a Peril Structure
    go through it, so the kinds cannot diverge between the two (`predict.py`'s `score_fitted`
    makes the same point for the modelling side).
    """
    fit_result = dict(stored_payload(payloads, ref_str)["fit_result"])
    model_type = fit_result.get("model_type")
    if model_type in ("xgboost", "lightgbm"):
        fit_result.pop("booster_content", None)
        gbm_result = validated(GbmFitResult, fit_result, artifact=ref_str)
        booster = boosters[ref_str]
        frame = pl.DataFrame([dict(feature_row)]) if feature_row else pl.DataFrame(
            {slug: [context.get(slug)] for slug in gbm_result.feature_order}
        )
        # NFR-501: nthread=1 per request (F-W11-1-2). For LightGBM this is a
        # genuine per-call argument (safe under concurrency). For XGBoost this call is
        # a no-op by design — `booster` is already loaded (RL-874), and
        # `predict_gbm` refuses to `set_param` a shared, already-loaded `Booster` on
        # every call because that races a concurrent `predict()` on the same object
        # and crashes (verified live — see `predict_gbm`'s own docstring).
        # `_load_boosters`, below, is where nthread=1 is actually baked in for
        # XGBoost, once, before any concurrent scoring begins.
        return float(predict_gbm(gbm_result, booster, frame, factors=(), nthread=1)[0])
    if model_type == "glm":
        return glm_scorers[ref_str].predict(feature_row)
    raise _ModelCallRefusal(
        f"model_call step {step.step_id!r} pins a {model_type!r} model, which no "
        "scorer is written for (FR-222)."
    )


def _decimal(value: float, peril: str) -> Decimal:
    """A prediction as an exact `Decimal` (`repr`, as FR-244's boundary reads a float)."""
    exact = Decimal(repr(value))
    if not exact.is_finite():
        raise ModellingError(
            "PERIL_STRUCTURE_RECONCILIATION_FAILED",
            f"peril {peril} predicts a non-finite value (FR-188)",
        )
    return exact


def separate_model_cost(base: Decimal, excess_rate: Decimal, *, exposure: Decimal) -> Decimal:
    """A `separate_model` peril's cost on `Decimal` (FR-189 (3)): the base part, frequency times
    the severity capped at the attachment, plus the excess model's burning cost per unit of
    exposure times the quote's exposure. The capped base's restoration loading is not applied
    (the excess model replaces the restoration), and the excess term is not clamped to the
    layer's top: the limit is applied through the fitted response (FR-189 dated line (f)). The
    exposure has no default: it is read from the quote (`_quote_exposure`)."""
    return base + excess_rate * exposure


def _quote_exposure(
    peril: PerilComponent,
    payloads: Mapping[str, Any],
    glm_scorers: Mapping[str, _GlmScorer],
    feature_row: Mapping[str, Any],
) -> Decimal:
    """A `separate_model` peril's quote exposure, read before any component model is called
    (FR-189 dated line (f)): the value under the column the frequency model's `log_column` offset
    names, which compile has checked. A GLM's row is read after its scorer renames the slugs to
    source columns, a GBM's as it stands (`_predict_model`).

    Absent or null is refused `MODEL_OFFSET_MISSING`; not finite, not above 0 or a boolean with
    the frequency model's own offset code: `MODEL_OFFSET_MISSING` for a GLM (`predict.py`),
    `OFFSET_REQUIRED_FOR_FREQUENCY` for a GBM (`gbm.py`). The message names the peril and the
    column, never the value (NFR-499).
    """
    assert peril.frequency_model is not None  # compile refuses `burning_cost` (`method`)
    ref = str(peril.frequency_model)
    spec = stored_payload(payloads, ref).get("spec") or {}
    column = str((spec.get("offset") or {}).get("column"))
    scorer = glm_scorers.get(ref)
    value: Any = None
    for key, item in feature_row.items():
        if (scorer.columns.get(key, key) if scorer is not None else key) == column:
            value = item
    where = f"peril {peril.peril!r}: the exposure column {column!r}"
    if value is None:
        raise _ModelCallRefusal(
            f"MODEL_OFFSET_MISSING: {where} is absent or null in the quote, and the excess term "
            "is priced per unit of it (FR-189)"
        )
    code = "MODEL_OFFSET_MISSING" if scorer is not None else "OFFSET_REQUIRED_FOR_FREQUENCY"
    refused = _ModelCallRefusal(
        f"{code}: {where} does not hold a finite exposure above zero (FR-121, FR-189)"
    )
    if isinstance(value, bool):
        raise refused
    try:
        exposure = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    except (ArithmeticError, TypeError, ValueError):
        raise refused from None
    if not exposure.is_finite() or exposure <= 0:
        raise refused
    return exposure


def _score_peril_structure(
    step: RatingModelCallStep,
    structure: PerilStructure,
    payloads: Mapping[str, Any],
    boosters: Mapping[str, object],
    glm_scorers: Mapping[str, _GlmScorer],
    feature_row: Mapping[str, Any],
    context: Mapping[str, Any],
) -> Decimal:
    """A Peril Structure's risk premium for one quote, composed on `Decimal` (FR-188, FR-189).

    Each peril's cost is `frequency * severity` or `burning_cost`, its large-loss treatment
    is applied to that peril alone, and the restored costs are summed — never restored after
    the sum (FR-189). Nothing is rounded here: the caller decides (`result_type`, `RL-1459`
    DP-A3-5 and the maintainer's (by delegation) entry "2026-10-10 03:13:06 BST — RULINGS on
    A-3"). This is the rating path's own arithmetic (`CLAUDE.md` §7: Decimal, never float);
    `modelling.perils.assemble_risk_premium` is float64 and stays outside it, and
    `test_rating_peril_scoring.py` holds the two to `TOLERANCE_QUANTUM` on one golden.

    A peril the structure cannot price raises `ModellingError`; the handler reports it as a
    `model_call` failure (FR-255). The unit of a component is the handler's convention:
    severity and burning cost predict minor units, a frequency an expected count for the
    quote's own exposure (`RL-1459` DP-A3-5 (a)).

    A `separate_model` peril's exposure is read from the quote first, before any component
    model is called, so a quote that cannot price the excess term is refused without a
    prediction (`_quote_exposure`, FR-189 dated line (f)).
    """
    exposures = {
        peril.peril: _quote_exposure(peril, payloads, glm_scorers, feature_row)
        for peril in structure.perils
        if peril.large_loss.kind is LargeLossKind.SEPARATE_MODEL
    }
    predicted = {
        ref: _decimal(
            _predict_model(step, ref, payloads, boosters, glm_scorers, feature_row, context),
            ref,
        )
        for ref in {str(r) for r in peril_component_refs(structure)}
    }
    total = Decimal(0)
    for peril in structure.perils:
        if peril.method is PerilMethod.FREQUENCY_SEVERITY:
            assert peril.frequency_model is not None  # contract invariant
            assert peril.severity_model is not None
            cost = predicted[str(peril.frequency_model)] * predicted[str(peril.severity_model)]
        else:
            assert peril.burning_cost_model is not None
            cost = predicted[str(peril.burning_cost_model)]
        treatment = peril.large_loss
        match treatment.kind:
            case LargeLossKind.NONE:
                pass
            case LargeLossKind.CAPPED:
                assert treatment.restoration_loading is not None  # contract invariant
                cost *= treatment.restoration_loading
            case LargeLossKind.FLAT_LOADING:
                assert treatment.loading_factor is not None  # contract invariant
                cost *= treatment.loading_factor
            case LargeLossKind.SEPARATE_MODEL:
                assert treatment.excess_model is not None  # contract invariant
                cost = separate_model_cost(
                    cost,
                    predicted[str(treatment.excess_model)],
                    exposure=exposures[peril.peril],
                )
        if cost < 0:
            raise ModellingError(
                "PERIL_STRUCTURE_RECONCILIATION_FAILED",
                f"peril {peril.peril} predicts a negative cost, which summed with positives "
                "would disappear (FR-188)",
            )
        total += cost
    return total


def _model_call_handler(
    algorithm: RatingAlgorithm,
    payloads: Mapping[str, Any],
    boosters: Mapping[str, object],
    scorers: Mapping[str, _GlmScorer] | None = None,
) -> Callable[[Any], dict[str, Any]]:
    """Build the `customHandler` `load_bundle` wires into the `ZenEngine` it constructs.

    RL-873: the handler routes on `request.node["id"]` (the step id) against the
    algorithm and the resolved payloads already inside the `Bundle` — no I/O, no resolver.
    RL-874: a GBM pin scores through the pre-loaded `boosters[ref]` object, never through
    raw bytes, so N quotes against one `CompiledBundle` deserialise the booster once, not N
    times. A GLM pin scores through `scorers[ref]`, rebuilt once from the Factors, Bandings and
    Groupings the Bundle carries beside the Model (FD-1458; FR-222, FR-239, NFR-491), and
    `predict_glm_row` per quote.

    **Rounding is the step's `result_type`'s to decide (the maintainer's (by delegation) entry
    headed "2026-10-10 00:40:31 BST — RULING: A-2 item 15. NEITHER (i) nor (ii)…").** A GBM
    step without `result_type` keeps the legacy `round(prediction)`, so a bundle compiled
    before the field hashes and prices as it always did (FR-239). A step that writes
    `result_type` (`decimal` or `money_minor`) carries the unrounded value to FR-244's
    boundary, where an `output` step rounds it once (FR-226). One rule for every
    `model_call` (the maintainer's (by delegation) entry "2026-10-10 00:44:31 BST"): a GLM
    step is compiled with an explicit `result_type`, so its unrounded behaviour is in its
    bytes and hash; a GLM step without one rounds like any other.
    """
    glm_scorers = scorers if scorers is not None else load_glm_scorers([algorithm], payloads)
    steps_by_id = {
        step.step_id: step
        for step in algorithm.steps
        if isinstance(step, RatingModelCallStep)
    }

    required_by_step = {
        step_id: _required_slugs(step, payloads, glm_scorers)
        for step_id, step in steps_by_id.items()
    }

    def handler(request: Any) -> dict[str, Any]:
        step = steps_by_id[request.node["id"]]
        context = {k: v for k, v in request.input.items() if k != "$nodes"}
        ref = step.model_ref if step.model_ref is not None else step.peril_structure_ref
        if ref is None:  # pragma: no cover — schema-refused (FR-222)
            return _model_call_failure(
                step, f"model_call step {step.step_id!r} pins nothing.", context
            )
        ref_str = str(ref)
        # FD-1610 limb 2 (c): a `feature_map` name the context lacks that feeds a required model
        # input is refused, not scored on a short row (the maintainer's (by delegation) entries
        # "2026-10-25 11:40:12 GMT" and "2026-10-25 11:53:23 GMT"). The message names the step
        # and the graph names, never a quote value (NFR-499).
        absent = sorted(
            name
            for name, slug in step.feature_map.items()
            if name not in context and slug in required_by_step[step.step_id]
        )
        if absent:
            return _model_call_failure(
                step,
                f"MODEL_CALL_REQUIRED_INPUT_ABSENT: step {step.step_id!r} maps {absent} onto "
                "a required model input, and the scoring context holds no such name (FR-222)",
                context,
            )
        feature_row = {
            feature_slug: context[graph_name]
            for graph_name, feature_slug in step.feature_map.items()
            if graph_name in context
        }
        try:
            if step.peril_structure_ref is not None:
                structure = validated(
                    PerilStructure, stored_payload(payloads, ref_str), artifact=ref_str
                )
                composed: float | Decimal = _score_peril_structure(
                    step, structure, payloads, boosters, glm_scorers, feature_row, context
                )
            else:
                composed = _predict_model(
                    step, ref_str, payloads, boosters, glm_scorers, feature_row, context
                )
        except _ModelCallRefusal as refusal:
            return _model_call_failure(step, str(refusal), context)
        except (ModellingError, PredictionError, GbmFitError) as exc:
            # The code only: a `PredictionError`'s own text can carry a quote's value (an unseen
            # factor level, `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED`), and a coded error keeps its text
            # as it stands (NFR-499, RL-917), so the model's text is never passed on.
            # `GbmFitError` is neither of the other two (all three subclass `RuntimeError`
            # directly), and `predict_gbm` raises it for an unseen level: uncaught here, it
            # surfaced as the zen binding's generic `NodeError`, with no code (SL 8071). It is
            # caught by name, not by making it a `ModellingError`, because the fit handlers
            # and `transparency.py` catch and raise it on their own terms.
            return _model_call_failure(
                step,
                f"{exc.code}: {ref_str} could not be scored for this quote (FR-255)",
                context,
            )
        # One rule for every `model_call` (the 00:44:31 ruling): no `result_type` rounds, as it
        # always did; a written one carries the value unrounded to FR-244's boundary. A
        # Decimal crosses the engine as the float it rounds to, as a GBM's or GLM's does.
        value: float | int = (
            round(composed) if step.result_type is None else float(composed)
        )

        # The one success return: the context passes through (FD-1425), because on the
        # ordered chain a node that drops it drops it for every later step. A branch added
        # for another model type returns through this expression, or `_model_call_failure`.
        return {"output": {**context, **{str(name): value for name in _as_list(step.produces)}}}

    return handler


@dataclass(frozen=True)
class _GlmScorer:
    """One pinned GLM, rebuilt once from the Bundle (FD-1458; NFR-491: no I/O at score).

    `columns` renames what `feature_map` names — a plain Factor's slug (DP-2 (b)) or the offset
    column — to the frame column `predict_glm` reads (the Factor's `source_columns`). An
    `expression` Factor is fed its source columns, which pass through as raw keys
    (`required_model_inputs`, DP-1274-MULTI (a')); `predict` refuses two keys that land on one
    column with unequal values.
    """

    fit: GlmFitResult
    spec: GlmSpec
    factors: tuple[Factor, ...]
    bandings: Mapping[Any, Banding]
    groupings: Mapping[Any, Grouping]
    columns: Mapping[str, str]
    offset_source: _GlmScorer | None
    #: `fitted_levels(fit)`, built once at hydrate, so a quote pays one set lookup per factor.
    seen: Mapping[str, frozenset[str]] | None = None
    #: The one-row path's per-scorer derivation (`GlmRowPlan`): the behaviours map, the parsed dummy
    #: terms and the producible-level verdicts, built once at hydrate (FR-2143).
    plan: GlmRowPlan | None = None
    #: Each chained Grouping's ancestors, from the Bundle's record (`grouping_ancestry`) and from
    #: nothing else: a Grouping the record omits has none (FR-239). Built once at hydrate.
    ancestry: Mapping[UUID, tuple[Grouping, ...]] = field(default_factory=dict)

    def linear_predictor_row(self, row: Mapping[str, Any]) -> Any:
        return linear_predictor_row(
            self.fit, row, self.factors, self.spec, bandings=self.bandings,
            groupings=self.groupings, seen=self.seen, plan=self.plan, ancestors=self.ancestry,
        )

    def predict(self, feature_row: Mapping[str, Any]) -> float:
        row: dict[str, Any] = {}
        for key, value in feature_row.items():
            column = self.columns.get(key, key)
            if column in row and not _same_value(row[column], value):
                # Never a silent pick (FD-8070): two slugs renamed to one source column, or a
                # slug and a raw key of that column. Equal values are the ordinary shared-column
                # case. The column is named, never a value (NFR-499).
                raise PredictionError(
                    "MODEL_CALL_FEATURE_COLLISION",
                    f"two model inputs map to the column {column!r} with different values "
                    "(FR-222)",
                    terms=(column,),
                )
            row[column] = value
        # One quote, one GLM: the scalar path (`predict_glm_row`), bit-identical to the one-row
        # frame it replaces and without its per-call lazy `collect` (FD-1797 (filed in D21)).
        model_offset = (
            self.offset_source.linear_predictor_row(row) if self.offset_source else None
        )
        return predict_glm_row(
            self.fit, row, self.factors, self.spec, model_offset=model_offset,
            bandings=self.bandings, groupings=self.groupings, seen=self.seen, plan=self.plan,
            ancestors=self.ancestry,
        )


def _carried(payloads: Mapping[str, Any], kind: str, model: type[Any]) -> dict[Any, Any]:
    """Every `<kind>:…` payload the Bundle carries, validated as its `model-schema` class."""
    prefix = f"{kind}:"
    return {
        item.id: item
        for key, raw in payloads.items()
        if key.startswith(prefix)
        for item in (validated(model, raw, artifact=key),)
    }


def _grouping_ancestry(
    record: Sequence[GroupingAncestry], payloads: Mapping[str, Any]
) -> dict[UUID, tuple[Grouping, ...]]:
    """The Bundle's record of each chained Grouping's ancestors, checked once at hydrate.

    Every ref the record names is carried, and each ancestor is the previous link's
    `parent_grouping_id`, starting from the Grouping itself (FR-239, NFR-491: nothing per quote).
    """
    by_ref = {
        key: validated(Grouping, raw, artifact=key)
        for key, raw in payloads.items()
        if key.startswith("grouping:")
    }
    ancestry: dict[UUID, tuple[Grouping, ...]] = {}
    for entry in record:
        chain = [entry.grouping, *entry.ancestors]
        absent = [ref for ref in chain if ref not in by_ref]
        if absent:
            raise CodedError(
                f"RATING_VERSION_UNPINNED: the ancestry record names {absent}, which the bundle "
                "does not carry (FR-239)"
            )
        links = [by_ref[ref] for ref in chain]
        for child, parent in pairwise(links):
            if child.parent_grouping_id != parent.id:
                raise CodedError(
                    f"RATING_VERSION_UNPINNED: the ancestry record of {entry.grouping} lists "
                    f"{parent.slug!r} where {child.slug!r} has a different parent (FR-239)"
                )
        ancestry[links[0].id] = tuple(links[1:])
    return ancestry


def _glm_scorer(
    ref: str,
    payloads: Mapping[str, Any],
    ancestry: Mapping[UUID, tuple[Grouping, ...]] | None = None,
) -> _GlmScorer:
    payload = stored_payload(payloads, ref)
    fit = validated(
        FIT_RESULT_ADAPTER,
        stored_field(payload, "fit_result", artifact=ref),
        artifact=ref,
        name="a fit result",
    )
    spec = validated(
        MODEL_SPEC_ADAPTER,
        stored_field(payload, "spec", artifact=ref),
        artifact=ref,
        name="a model spec",
    )
    if not isinstance(fit, GlmFitResult) or not isinstance(spec, GlmSpec):
        raise ValueError(f"{ref} is not a GLM with a GLM spec (FR-193)")
    carried = _carried(payloads, "factor", Factor)
    bandings = _carried(payloads, "banding", Banding)
    groupings = _carried(payloads, "grouping", Grouping)
    missing = [str(i) for i in spec.factors if i not in carried]
    if missing:
        raise CodedError(
            f"RATING_VERSION_UNPINNED: the bundle carries {ref} but not its Factor(s) "
            f"{missing} — a malformed Bundle (FR-239, NFR-491)"
        )
    factors = tuple(carried[i] for i in spec.factors)
    for factor in factors:
        if factor.banding_id is not None and factor.banding_id not in bandings:
            raise CodedError(
                f"RATING_VERSION_UNPINNED: {ref}'s Factor {factor.slug!r} pins a Banding the "
                "bundle does not carry (FR-239)"
            )
        if factor.grouping_id is not None and factor.grouping_id not in groupings:
            raise CodedError(
                f"RATING_VERSION_UNPINNED: {ref}'s Factor {factor.slug!r} pins a Grouping the "
                "bundle does not carry (FR-239)"
            )
    try:
        check_term_domains(fit, factors, bandings=bandings, groupings=groupings)
    except PredictionError as exc:
        # Once per hydrate, so the one-row path pays nothing per quote (FR-193, FR-243).
        raise CodedError(f"{exc.code}: {ref}: {exc}") from None
    source: _GlmScorer | None = None
    if spec.offset.kind == "model":
        offset_ref = str(spec.offset.offset_model_ref)
        if offset_ref not in payloads:
            raise CodedError(
                f"RATING_VERSION_UNPINNED: {ref}'s offset model {offset_ref} is not in the "
                "bundle (FR-116, FR-239)"
            )
        source = _glm_scorer(offset_ref, payloads, ancestry)
    columns = {f.slug: f.source_columns[0] for f in factors if len(f.source_columns) == 1}
    if source is not None:
        columns = {**source.columns, **columns}
    return _GlmScorer(
        fit, spec, factors, bandings, groupings, columns, source, fitted_levels(fit),
        GlmRowPlan(fit, factors), dict(ancestry or {}),
    )


def load_glm_scorers(
    algorithms: Sequence[RatingAlgorithm],
    payloads: Mapping[str, Any],
    ancestry: Mapping[UUID, tuple[Grouping, ...]] | None = None,
) -> dict[str, _GlmScorer]:
    """Rebuild every pinned GLM once per loaded bundle (the `_load_boosters` of the GLM arm),
    over the base algorithm and every purpose's: a ref pinned in two graphs is built once."""
    scorers: dict[str, _GlmScorer] = {}
    for step in (s for algorithm in algorithms for s in algorithm.steps):
        if not isinstance(step, RatingModelCallStep):
            continue
        ref_of_step = step.model_ref or step.peril_structure_ref
        if ref_of_step is None or str(ref_of_step) not in payloads:
            continue
        for ref in step_model_refs(step, payloads):
            if ref in scorers or ref not in payloads:
                continue
            if stored_fit_result(payloads, ref).get("model_type") == "glm":
                scorers[ref] = _glm_scorer(ref, payloads, ancestry)
    return scorers


def scorer_chain(ref: str, scorer: _GlmScorer) -> Iterator[tuple[str, _GlmScorer]]:
    """A GLM scorer and then, in order, each scorer its offset reads: the model's ref and its
    scorer, then its offset model's, recursively (`_glm_scorer` builds the chain)."""
    yield ref, scorer
    if scorer.offset_source is not None:
        yield from scorer_chain(str(scorer.spec.offset.offset_model_ref), scorer.offset_source)


def refuse_control_in_bundle(
    payloads: Mapping[str, Any], scorers: Mapping[str, _GlmScorer]
) -> None:
    """Refuse a stored Bundle whose GLMs price on a `control`-intent Factor (FR-88, FR-240).

    The Bundle carries each GLM pin's Factors (`_carry_glm_inputs`), so the compile-time test
    (`refuse_control_in_features`, one definition) runs again here: a Bundle compiled before
    that guard existed keeps pricing otherwise, since nothing between compile and price re-reads
    an intent. It covers a GLM and the model its offset reads. It cannot see what the Bundle
    does not carry: a GBM's features and a rate table key's Factor (re-validation at approval
    and deploy, and the stored-bundle sweep, cover those).
    """
    pool = list(_carried(payloads, "factor", Factor).values())
    for ref, scorer in scorers.items():
        for chained_ref, chained in scorer_chain(ref, scorer):
            refuse_control_in_features(
                chained_ref,
                stored_field(
                    stored_payload(payloads, chained_ref), "fit_result", artifact=chained_ref
                ),
                chained.factors,
                pool,
            )


def _load_boosters(
    algorithms: Sequence[RatingAlgorithm], payloads: Mapping[str, Any]
) -> dict[str, object]:
    """Deserialise every pinned GBM's booster once (RL-874). Not a cache: this runs once
    per `load_bundle` call, and `load_bundle` itself consults no cache (RL-876).

    **`nthread=1` (NFR-501, F-W11-1-2) is baked in here, once, and nowhere else for
    XGBoost.** This runs synchronously, before `load_bundle` returns and before any
    concurrent scoring against the resulting `CompiledBundle` can begin — the only point in
    this object's life where mutating it (`Booster.set_param`) is safe. `predict_gbm`
    deliberately does *not* repeat this on every call against an already-loaded booster;
    see its own docstring for the crash that discipline avoids.

    Boosters are shared across the base algorithm and every purpose's, keyed by ref
    (`RL-1628` condition 1): a ref pinned in two graphs is deserialised once.
    """
    boosters: dict[str, object] = {}
    for step in (s for algorithm in algorithms for s in algorithm.steps):
        if not isinstance(step, RatingModelCallStep):
            continue
        step_ref = step.model_ref if step.model_ref is not None else step.peril_structure_ref
        if step_ref is None:
            continue
        if str(step_ref) not in payloads:
            raise CodedError(
                f"RATING_VERSION_UNPINNED: model_call step {step.step_id!r} names {step_ref}, "
                "which the bundle does not carry (FR-237)"
            )
        for ref_str in step_model_refs(step, payloads):
            if ref_str in boosters:
                continue
            fit_result = stored_payload(payloads, ref_str).get("fit_result", {})
            model_type = fit_result.get("model_type") if isinstance(fit_result, Mapping) else None
            if model_type in ("xgboost", "lightgbm"):
                booster_text = stored_field(fit_result, "booster_content", artifact=ref_str)
                boosters[ref_str] = load_gbm_booster(
                    model_type, booster_text.encode("utf-8"), nthread=1
                )
    return boosters


@dataclass(frozen=True)
class PurposeEvaluation:
    """What one graph of a bundle is evaluated by: its decision (whose engine carries its own
    `model_call` handler) and the inlined algorithm the handler, the checks and the trace read."""

    decision: Any
    algorithm: RatingAlgorithm
    #: Re-runs a quote the live decision failed through the guarded decision and returns the
    #: engine error that names what failed (a guard's id), or `None` when no guard fires
    #: (FR-255). The default is for a purpose built without a bundle's payloads.
    diagnose: Callable[[Mapping[str, Any]], RuntimeError | None] = field(
        default=lambda _context: None, repr=False, compare=False
    )


@dataclass(frozen=True)
class CompiledBundle:
    """A loaded, executable bundle (FR-243). Never serialised (RL-867).

    `Bundle` is the record: hashable, distributable, cacheable. This is what a warm worker
    holds after loading one, and it owns an engine handle and live booster objects that
    have no serialised form at all — a `dataclass`, deliberately not a `BaseModel`, because
    a Pydantic model would give it a `model_dump_json()` that appears to work and silently
    drops the engine handle (RL-867's option (c), rejected for exactly this confusion).

    `content_hash` is the `Bundle.content_hash` this was loaded from (RL-876, clause i):
    every candidate deployment-switch mechanism compares a held hash against a current one,
    and a `CompiledBundle` that forgot its provenance would make FR-268's "either the
    old or the new bundle, never a mix" unverifiable at runtime.
    """

    content_hash: str
    decision: Any  # zen.ZenDecision — the binding exports no importable type for it
    algorithm: RatingAlgorithm
    boosters: Mapping[str, object]
    purposes: Mapping[str, PurposeEvaluation] = field(default_factory=dict)
    #: The base evaluation's `PurposeEvaluation.diagnose`.
    diagnose: Callable[[Mapping[str, Any]], RuntimeError | None] = field(
        default=lambda _context: None, repr=False, compare=False
    )

    def evaluation_for(self, purpose: str) -> PurposeEvaluation:
        """The decision and algorithm a quote of `purpose` is evaluated by (`RL-1628`
        condition 1): the purpose's own when a mount selects it, the base pair otherwise. Every
        read of the algorithm or decision while scoring goes through this one selector."""
        return self.purposes.get(purpose) or PurposeEvaluation(
            self.decision, self.algorithm, self.diagnose
        )


def _check_graph_matches_inlined_algorithm(graph: JdmGraph, algorithm: RatingAlgorithm) -> None:
    """C1 (RL-1571 DP-S2-1): the stored graph's node ids are the inlined algorithm's step ids."""
    in_graph = set(graph.nodes)
    in_algorithm = {step.step_id for step in algorithm.steps}
    if in_graph != in_algorithm:
        first = sorted(in_graph ^ in_algorithm)[0]
        raise CodedError(
            f"BUNDLE_COMPILE_FAILED: the bundle's graph and its re-inlined algorithm disagree "
            f"on node {first!r}"
        ) from None


def inlined_algorithms(bundle: Bundle) -> tuple[RatingAlgorithm, dict[str, RatingAlgorithm]]:
    """The base algorithm a `Bundle` is scored by and one per purpose its mounts select, each
    re-inlined from the payloads the Bundle already carries (`load_bundle`'s own first step)."""
    stored = validated(
        RatingAlgorithm,
        stored_payload(bundle.resolved_payloads, bundle.algorithm_ref),
        artifact=bundle.algorithm_ref,
    )
    fragments = mounted_fragments(stored, bundle.pins, bundle.resolved_payloads)
    algorithm = inline_mounts(stored, fragments)
    purpose_algorithms = {
        purpose: inline_mounts(stored, fragments, purpose) for purpose in bundle.purpose_graphs
    }
    return algorithm, purpose_algorithms


def load_bundle(bundle: Bundle) -> CompiledBundle:
    """Hydrate a `Bundle` into a `CompiledBundle` (FR-243, RL-873).

    **Pure with respect to any cache** (RL-876, clause ii): consults no cache, registers
    itself in no global, starts no background task. Calling this twice on the same `Bundle`
    returns two independent `CompiledBundle`s holding two independent engine handles — the
    per-worker holding tier above this (Slice 2, RL-882) is what makes repeated calls
    unnecessary; it is not this function's job to notice that on its own.

    Performs no I/O: every pinned artifact's content already travels *inside* `bundle`
    (RL-873) — `resolved_payloads`, never a blob reference — so nothing here reaches a
    database, a blob store, or the network (NFR-491).

    Refuses with `CONTROL_FACTOR_IN_RATEABLE_PATH` a bundle whose carried GLM Factors reach a
    `control`-intent Factor (`refuse_control_in_bundle`; FD-1495, stored bundles).

    Refuses with `MODEL_TERM_UNRESOLVED` a bundle whose carried GLM names a level indicator its
    Factor cannot produce (`check_term_domains`, FR-193), so a bundle stored before that check
    cannot price a term at 0.

    Refuses with `RATING_VERSION_UNPINNED` a bundle whose step ref is not pinned at its exact
    version, so a bundle compiled before that check existed cannot price silently (FR-237).

    **Re-inlines each pinned sub-graph** (FR-217; RL-1571 DP-S2-1 (a)) with the same pure
    `inline_mounts` that `compile_bundle` used, from the payloads already in the bundle. The
    stored algorithm artifact stays what its ref names (RL-873), `Bundle`'s shape is unchanged,
    and the `CompiledBundle.algorithm` that scoring, the model-call handler and the trace read
    is the inlined one. A bundle with no mounts re-inlines to itself. Refuses with
    `BUNDLE_COMPILE_FAILED` a bundle whose graph and re-inlined algorithm disagree on their
    nodes (RL-1571 C1), before the engine is built.

    **One evaluation per graph** (FR-218; `RL-1628` DP-S3-2): the base graph's, and one per key of
    `bundle.purpose_graphs`, re-inlined with that purpose and checked by the same C1. Each has its
    own decision and `model_call` handler; boosters and GLM scorers are built once and shared.
    """
    algorithm, purpose_algorithms = inlined_algorithms(bundle)
    _check_graph_matches_inlined_algorithm(bundle.graph, algorithm)
    for purpose, purpose_graph in bundle.purpose_graphs.items():
        _check_graph_matches_inlined_algorithm(purpose_graph, purpose_algorithms[purpose])
    every = [algorithm, *purpose_algorithms.values()]
    for each in every:
        check_step_refs_pinned(each, bundle.pins)
    boosters = _load_boosters(every, bundle.resolved_payloads)
    ancestry = _grouping_ancestry(bundle.grouping_ancestry, bundle.resolved_payloads)
    scorers = load_glm_scorers(every, bundle.resolved_payloads, ancestry)
    refuse_control_in_bundle(bundle.resolved_payloads, scorers)

    def evaluation(graph: JdmGraph, inlined: RatingAlgorithm) -> PurposeEvaluation:
        handler = _model_call_handler(inlined, bundle.resolved_payloads, boosters, scorers)
        wire = to_wire(graph, bundle.resolved_payloads)
        engine = zen.ZenEngine({"customHandler": handler})
        decision = engine.create_decision(json.dumps(wire))
        decision.validate()
        guarded: list[Any] = []  # the diagnostic decision, built on the first failure

        def diagnose(context: Mapping[str, Any]) -> RuntimeError | None:
            if not guarded:
                guards = {
                    s.step_id: (tuple(str(n) for n in _as_list(s.produces)), s.on_miss == "error")
                    for s in inlined.steps
                    if isinstance(s, RatingTableStep | RatingLookupStep)
                }
                wire_g = to_wire(graph, bundle.resolved_payloads, guards=guards)
                guarded.append(engine.create_decision(json.dumps(wire_g)))
            try:
                guarded[0].evaluate(dict(context))
            except RuntimeError as exc:
                return exc
            return None

        return PurposeEvaluation(decision, inlined, diagnose)

    base = evaluation(bundle.graph, algorithm)
    return CompiledBundle(
        content_hash=bundle.content_hash,
        decision=base.decision,
        algorithm=base.algorithm,
        boosters=boosters,
        diagnose=base.diagnose,
        purposes={
            purpose: evaluation(graph, purpose_algorithms[purpose])
            for purpose, graph in bundle.purpose_graphs.items()
        },
    )
