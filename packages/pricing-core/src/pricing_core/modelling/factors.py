"""Resolving Factors against a Dataset Version (`02` FR-83, FR-87).

A Factor is defined against a **Dataset** and resolved against a **version**, so this is
where "the column moved or changed type" is discovered. `02` FR-87 says resolution
fails loudly, and the reason is that the alternative is a model fitted on a column that is
no longer the column the factor meant.

**Five** of FR-83's eight types resolve today: `identity`, `banding`, `grouping`,
`interaction` — the last since FR-92 on 2026-08-18, which this docstring did not
record until 2026-08-22 — and `expression`, since 2026-10-16 (`RL-1615`). A resolver that
silently returned the raw column for a `spline` would produce a fit nobody could tell from a
correct one, so the other four are refused by name (FR-208).

The four refused do not share a reason, and the message says which applies (OQ-571,
decided 2026-08-22):

- `spline` and `polynomial` are **not built**. Both stay in FR-83's declared set and
  are gated on FR-210, because no continuous Factor can be rated or reviewed yet —
  FR-113's relativity table is categorical-only and `03` FR-230 seeds from it.
- `expression` resolves (WK-690 Slice 4, `RL-1615`): through the `factor` profile over the
  Factor's declared `source_columns`, then by the result's dtype — see `_expression_series`.
- `offset` is **superseded** (FR-209). Its refusal is permanent, not pending: an
  offset is declared on the spec through `OffsetSpec`, and a Factor type meaning the same
  thing was a second mechanism for a solved problem. The arm stays in the enum and in the
  published contract because artifacts are immutable and a stored row must stay loadable.

A factor is refused on a second axis too, since 2026-08-22. `Factor.intent` declares
what a factor is *for* (FR-88), and until OQ-595 was decided **no fit path
read it at all** — so `offset` and `diagnostic`, the two arms FR-88 never
glossed, were accepted through the API and fitted with a free coefficient. That is a
silent mis-fit rather than a refusal, and it is the one outcome worse than either.
`risk` and `control` are unaffected: being fitted freely is what both *mean*, and they
differ only in rateability, which `rateable()` below decides for `03`.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from uuid import UUID

import polars as pl

from model_schema import Banding, Factor, FactorIntent, FactorType, Grouping
from pricing_core.data.expressions import (
    ExpressionError,
    GrammarProfile,
    compile_expression,
    parse_expression,
)
from pricing_core.modelling.bandings import apply_banding
from pricing_core.modelling.errors import FactorResolutionError, GroupingAncestorLevelError
from pricing_core.modelling.groupings import apply_grouping, grouping_ancestors
from pricing_core.safe_error import safe_error_text

#: FR-83 arms refused **permanently** rather than pending a slice, so the refusal must
#: not say "yet" (FR-209, OQ-571 decided 2026-08-22). A set rather than a single
#: comparison because superseding an arm is a spec decision that may recur, and this is
#: where such a decision becomes behaviour.
SUPERSEDED_FACTOR_TYPES = frozenset({FactorType.OFFSET})

#: FR-84 and FR-86: the `FactorIntent` arms no fit path honours, mapped
#: to the reason the refusal gives. Both are now **permanent**: FR-85 refused
#: `diagnostic` pending OQ-597, and OQ-597 superseded it a day later on the same
#: layer argument as `offset` — hold-out-ness is a property of *one fit*, while an intent
#: is a property of a Factor every spec reuses. The mapping keeps a reason per arm rather
#: than collapsing to one string because the two are superseded for arguments that differ
#: in what they point at, and a reader of the refusal should get the one that applies —
#: exactly as FR-208's type refusals do (OQ-595 and OQ-597, 2026-08-22).
REFUSED_FACTOR_INTENTS: Mapping[FactorIntent, str] = MappingProxyType(
    {
        FactorIntent.OFFSET: (
            "is **superseded** and will never be honoured (`02` FR-84). Offsetness "
            "is a property of one fit, while a Factor is reused by every Model Spec that "
            "names it, so an offset is declared on the spec through `OffsetSpec` — not "
            "on the Factor."
        ),
        FactorIntent.DIAGNOSTIC: (
            "is **superseded** and will never be honoured (`02` FR-86). `02` "
            "FR-88 never said what the arm means, and both readings of it fail: "
            "'resolved and reported but held out of the linear predictor' is a property "
            "of one fit, mis-sited on a Factor every Model Spec reuses, and anything "
            "weaker is `control` already. Holding a term out of one model's predictor is "
            "a Model Spec field, not a Factor intent."
        ),
    }
)

__all__ = [
    "GBM_MODEL_TYPES",
    "FactorColumns",
    "FactorMatrix",
    "FactorResolutionError",
    "consumed_features",
    "gbm_transformed_factors",
    "rateable",
    "required_model_inputs",
    "resolve_factor_columns",
    "resolve_factors",
]


@dataclass(frozen=True, slots=True)
class FactorMatrix:
    """The design columns a fit consumes, and what each one came from.

    `terms` maps a factor slug to the column it contributed, so a coefficient can be traced
    back to the factor that produced it rather than matched by name later.

    `frame` is the caller's frame **plus** any column a transformation produced, so a
    banded factor's levels are groupable — the relativity table weights them by exposure,
    and the pre-banding column cannot answer that.
    """

    frame: pl.DataFrame
    terms: dict[str, str]
    categorical: tuple[str, ...] = ()

    @property
    def columns(self) -> tuple[str, ...]:
        return tuple(self.terms.values())


@dataclass(frozen=True, slots=True)
class FactorColumns:
    """What resolving factors against a frame **adds** to it, without building the new frame.

    `produced` holds the columns a transformation made (a band, a group, a cross), by name;
    every other term reads the caller's own column. `resolve_factors` appends them to a copy of
    the frame; a caller that scores one row reads them directly, because appending is a lazy
    `with_columns` + `collect` per call (FD-1797 (filed in D21)).
    """

    produced: dict[str, pl.Series]
    terms: dict[str, str]
    categorical: tuple[str, ...]

    def column(self, frame: pl.DataFrame, name: str) -> pl.Series:
        """The resolved column `name`: the produced one, else the caller's own."""
        produced = self.produced.get(name)
        return produced if produced is not None else frame[name]


def resolve_factor_columns(
    frame: pl.DataFrame,
    factors: Sequence[Factor],
    *,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
    ancestors: Mapping[UUID, Sequence[Grouping]] | None = None,
) -> FactorColumns:
    """Resolve `factors` against this frame: the one resolution every caller shares.

    Returns what the factors **add** — `resolve_factors` appends it to a frame, a one-row
    scorer reads it directly (`predict_glm_row`). Every refusal below is raised from here, so
    the two cannot disagree about what is refused.

    `ancestors` maps a Grouping's id to its ancestors, parent first. `None` walks `groupings`
    (`grouping_ancestors`), which stored-data callers fill with the stored chain; a map is read
    as it is, and a Grouping it does not list has none (a Bundle's record, `03` FR-239).

    `bandings` and `groupings` are the artifacts the factors pin, passed in by id for the
    same reason `fit_glm` takes its factors explicitly: resolving an id needs a database,
    which ADR-703 forbids this package. A factor whose artifact is missing from the map is
    a refusal, not a fallback to the raw column.

    Refuses rather than warns on:

    * a **prohibited** factor (FR-90) — the refusal is the point of the flag;
    * a missing source column (FR-87);
    * a banding or grouping whose artifact was not supplied, or which describes a different
      column from the one the factor sources;
    * a factor type not yet implemented, named explicitly rather than skipped.
    """
    bandings = bandings or {}
    groupings = groupings or {}
    produced: dict[str, pl.Series] = {}
    terms: dict[str, str] = {}
    categorical: list[str] = []

    by_id = {factor.id: factor for factor in factors}
    #: Every factor named as an operand of some interaction in this call. Such a factor is
    #: resolved — the cross needs its levels — but contributes **no term of its own**
    #: (FR-92). The cross is a *combined* factor spanning every cell, so its operands'
    #: main effects are collinear with it; designing on both is a rank deficiency dressed up
    #: as a richer model. A caller wanting `age` on its own asks for a model without the
    #: cross, which is a different Model Spec and a comparison between the two.
    operand_ids = {
        operand
        for factor in factors
        if factor.type is FactorType.INTERACTION
        for operand in factor.operand_factor_ids
    }
    resolved: dict[UUID, pl.Series] = {}

    for factor in factors:
        if factor.prohibited:
            raise FactorResolutionError(
                f"factor {factor.slug!r} is prohibited ({factor.prohibited_reason}). "
                "FR-90: a prohibited factor cannot enter a Model Spec."
            )
        # Before the type dispatch, and before any check against the frame: a refused
        # intent is wrong about the *declaration*, so it does not depend on which
        # version is being resolved. Sited here rather than in `fit_glm`/`fit_gbm`
        # because both reach this function — as do predict, diagnostics and
        # transparency — and a refusal duplicated per fit path is one that eventually
        # disagrees with itself. It also lands before the `interaction` continue
        # below, so a cross declaring a refused intent is refused too.
        intent_refusal = REFUSED_FACTOR_INTENTS.get(factor.intent)
        if intent_refusal is not None:
            raise FactorResolutionError(
                f"factor {factor.slug!r} declares intent {factor.intent.value!r}, "
                f"which {intent_refusal} Fitting it with a free coefficient — what "
                "this build did until 2026-08-22 — is a mis-fit nobody could tell "
                "from a correct one."
            )
        missing = [c for c in factor.source_columns if c not in frame.columns]
        if missing:
            raise FactorResolutionError(
                f"factor {factor.slug!r} needs {missing}, which this dataset version does "
                "not have (FR-87). A factor is defined against a Dataset and resolved "
                "against a version; this is that resolution failing."
            )

        # Interactions are resolved in a second pass: an operand may appear anywhere in the
        # sequence, or after the factor that crosses it, and a resolution that depended on
        # the caller's ordering would be a fit that depended on it.
        if factor.type is FactorType.INTERACTION:
            continue

        source = factor.source_columns[0] if factor.source_columns else ""
        if factor.type is FactorType.EXPRESSION:
            series = _expression_series(frame, factor, bandings)
        elif factor.type is FactorType.IDENTITY:
            series = frame[source]
        elif factor.type is FactorType.BANDING:
            banding = _banding(bandings, factor)
            _column_matches(banding.column, source, factor, kind="banding")
            series = apply_banding(frame[source], banding)
        elif factor.type is FactorType.GROUPING:
            grouping = _grouping(groupings, factor)
            _column_matches(grouping.column, source, factor, kind="grouping")
            try:
                chain = (
                    grouping_ancestors(grouping, groupings)
                    if ancestors is None
                    else tuple(ancestors.get(grouping.id, ()))
                )
                series = apply_grouping(frame[source], grouping, chain)
            except GroupingAncestorLevelError as refused:
                raise GroupingAncestorLevelError(
                    refused.code, f"factor {factor.slug!r}: {refused}"
                ) from None
        elif factor.type in SUPERSEDED_FACTOR_TYPES:
            raise FactorResolutionError(
                f"factor {factor.slug!r} is of type {factor.type.value!r}, which is "
                "**superseded** and will never resolve (`02` FR-209). An offset is "
                "declared on the fit spec through `OffsetSpec`, not as a Factor. Returning "
                "the raw column instead would produce a fit nobody could tell from a "
                "correct one."
            )
        else:
            raise FactorResolutionError(
                f"factor {factor.slug!r} is of type {factor.type.value!r}, which this "
                "build does not resolve yet. Returning the raw column instead would "
                "produce a fit nobody could tell from a correct one."
            )

        # A transformed factor contributes a **new** column under the factor's own slug,
        # never the source column: two bandings of `driver_age` are two factors, and both
        # writing back to `driver_age` would leave the second silently overwriting the
        # first in the design matrix.
        column = source if factor.type is FactorType.IDENTITY else f"{factor.slug}__resolved"
        if factor.type is not FactorType.IDENTITY:
            produced[column] = series.alias(column)
        resolved[factor.id] = series
        if factor.id in operand_ids:
            # Resolved for the cross that needs it, and deliberately not a term. See
            # `operand_ids` above.
            continue
        terms[factor.slug] = column
        if series.dtype in (pl.String, pl.Categorical, pl.Enum, pl.Boolean):
            categorical.append(column)

    for factor in factors:
        if factor.type is not FactorType.INTERACTION:
            continue
        column = f"{factor.slug}__resolved"
        series = _cross(factor, by_id, resolved)
        produced[column] = series.alias(column)
        terms[factor.slug] = column
        categorical.append(column)

    return FactorColumns(produced=produced, terms=terms, categorical=tuple(categorical))


def resolve_factors(
    frame: pl.DataFrame,
    factors: Sequence[Factor],
    *,
    bandings: Mapping[UUID, Banding] | None = None,
    groupings: Mapping[UUID, Grouping] | None = None,
) -> FactorMatrix:
    """Build the design columns for `factors` against this frame.

    The resolution, and every refusal, is `resolve_factor_columns`'s; this appends what it
    produced to the caller's frame.
    """
    resolved = resolve_factor_columns(frame, factors, bandings=bandings, groupings=groupings)
    produced = list(resolved.produced.values())
    return FactorMatrix(
        frame=frame.with_columns(produced) if produced else frame,
        terms=resolved.terms,
        categorical=resolved.categorical,
    )


#: What separates two operands' levels in a crossed level label. A pipe with spaces rather
#: than an `x`: band labels contain hyphens and digits and group labels can contain almost
#: anything, and a separator that could occur *inside* a level makes the cross ambiguous to
#: read back — which the rate table, the relativity table and the model document all do.
CROSS_SEPARATOR = " | "


def _cross(
    factor: Factor, by_id: Mapping[UUID, Factor], resolved: Mapping[UUID, pl.Series]
) -> pl.Series:
    """One interaction's design column: its operands' levels, crossed (FR-92).

    Only **observed** combinations become levels, which is what string concatenation gives
    for free. A full Cartesian product would put a coefficient on cells with no exposure —
    and on any real cross most cells have none, so that is the ordinary case rather than a
    corner.
    """
    parts: list[pl.Series] = []
    for operand_id in factor.operand_factor_ids:
        operand = by_id.get(operand_id)
        if operand is None:
            raise FactorResolutionError(
                f"factor {factor.slug!r} crosses factor {operand_id}, which was not "
                "supplied. Resolving the cross without one of its sides would produce the "
                "other side alone, under this factor's name."
            )
        if operand.type is FactorType.INTERACTION:
            raise FactorResolutionError(
                f"factor {factor.slug!r} crosses {operand.slug!r}, which is itself an "
                "interaction. Declare a three-way interaction as one factor over three "
                "operands: nesting gives two names for one design column."
            )
        series = resolved[operand_id]
        if series.dtype not in (pl.String, pl.Categorical, pl.Enum, pl.Boolean):
            raise FactorResolutionError(
                f"factor {factor.slug!r} crosses {operand.slug!r}, which resolves to "
                f"{series.dtype} rather than to levels. Crossing a continuous factor is a "
                "varying slope, and a rate table has no cell for one — band or group it "
                "first, then cross the result (OQ-584)."
            )
        parts.append(series.cast(pl.String))

    crossed = parts[0]
    for part in parts[1:]:
        crossed = crossed + CROSS_SEPARATOR + part
    return crossed


def _banding(available: Mapping[UUID, Banding], factor: Factor) -> Banding:
    """The pinned Banding, or a refusal naming what is missing.

    `Factor` already refuses a `banding` type with no `banding_id`, so reaching here with
    `None` is impossible — but the map can still be short of it, which is the ordinary case
    of a caller that loaded the factors and forgot the transformations.
    """
    if factor.banding_id is None or factor.banding_id not in available:
        raise FactorResolutionError(
            f"factor {factor.slug!r} is a banding and its banding ({factor.banding_id}) "
            f"was not supplied. Resolving it as the raw {factor.source_columns[0]!r} would "
            "be a different model wearing this one's name."
        )
    return available[factor.banding_id]


def _grouping(available: Mapping[UUID, Grouping], factor: Factor) -> Grouping:
    if factor.grouping_id is None or factor.grouping_id not in available:
        raise FactorResolutionError(
            f"factor {factor.slug!r} is a grouping and its grouping "
            f"({factor.grouping_id}) was not supplied. Resolving it as the raw "
            f"{factor.source_columns[0]!r} would be a different model wearing this one's "
            "name."
        )
    return available[factor.grouping_id]


def normalised_expression(expression: str, symbols: frozenset[str]) -> str:
    """The expression's parse, dumped: the comparison `RL-1615` DP-S4-1 rules.

    An AST dump rather than the raw text, so white space is not a difference. Parsed in the
    `factor` profile over the Factor's declared columns (FR-95), the one parser.
    """
    return ast.dump(parse_expression(expression, GrammarProfile.FACTOR, symbols=symbols).body)


#: The functions whose result is a number whatever their arguments are (`RL-1615` DP-S4-2).
NUMERIC_ONLY_FUNCTIONS = frozenset({"log", "exp", "sqrt", "abs", "clip", "log1p", "expm1"})


def is_certainly_numeric(expression: str, symbols: frozenset[str]) -> bool:
    """Whether the text alone decides the result is a number (`RL-1615` DP-S4-2, creation).

    Certainly numeric means the root is an arithmetic operator (`+ - * / **`, unary `-`), a
    numeric literal, or a numeric-only function. A bare symbol and a `where`, `min` or `max`
    at the root are **not**: their type is the column's, which only a Dataset Version knows.
    """
    root = parse_expression(expression, GrammarProfile.FACTOR, symbols=symbols).body
    if isinstance(root, ast.BinOp):
        return True
    if isinstance(root, ast.UnaryOp):
        return isinstance(root.op, ast.USub)
    if isinstance(root, ast.Constant):
        return isinstance(root.value, (int, float)) and not isinstance(root.value, bool)
    if isinstance(root, ast.Call):
        return isinstance(root.func, ast.Name) and root.func.id in NUMERIC_ONLY_FUNCTIONS
    return False


def _expression_series(
    frame: pl.DataFrame, factor: Factor, bandings: Mapping[UUID, Banding]
) -> pl.Series:
    """An `expression` Factor's design series, by the result's dtype (`RL-1615` DP-S4-2).

    Numeric and banded -> `apply_banding`; string and unbanded -> categorical; numeric and
    unbanded -> refused naming FR-210 (`RL-1265` DP-4); string and banded -> refused, because
    a category is not banded. The pinned Banding must have been cut over this very
    expression (`source_expression`, compared as a normalised parse).
    """
    symbols = frozenset(factor.source_columns)
    try:
        assert factor.expression is not None  # `Factor` refuses an expression type without one
        result = frame.with_columns(
            compile_expression(
                factor.expression, profile=GrammarProfile.FACTOR, symbols=symbols
            ).alias("_expression_result")
        )["_expression_result"]
    except (ExpressionError, SyntaxError) as exc:
        raise FactorResolutionError(
            f"factor {factor.slug!r} has an expression the `factor` profile refuses: "
            f"{safe_error_text(exc)}"
        ) from exc
    except pl.exceptions.PolarsError as exc:
        # The grammar admits the text, but the engine refuses it over these dtypes
        # (`region * 2` on a string column). Unwrapped, that surfaced as a 500.
        raise FactorResolutionError(
            f"factor {factor.slug!r} has an expression this dataset version cannot "
            f"evaluate: {safe_error_text(exc)} (FR-95). The columns it reads have dtypes the "
            "formula does not accept."
        ) from exc
    numeric = result.dtype.is_numeric()
    if factor.banding_id is None:
        if numeric:
            raise FactorResolutionError(
                f"factor {factor.slug!r} is an expression with a numeric result and no "
                "banding. A continuous Factor cannot be rated or reviewed until FR-210 is "
                "delivered, so pin a Banding cut over this expression (`02` FR-97)."
            )
        return result
    if not numeric:
        raise FactorResolutionError(
            f"factor {factor.slug!r} is an expression with a {result.dtype} result and pins "
            "a banding. A category is not banded; drop the banding_id (FR-95)."
        )
    banding = _banding(bandings, factor)
    _expression_matches(banding, factor)
    return apply_banding(result, banding)


def _expression_matches(banding: Banding, factor: Factor) -> None:
    """The pinned Banding was cut over this Factor's expression, not another (`RL-1615`)."""
    symbols = frozenset(factor.source_columns)
    cut_over = banding.source_expression
    try:
        assert factor.expression is not None
        same = cut_over is not None and normalised_expression(
            cut_over, symbols
        ) == normalised_expression(factor.expression, symbols)
    except (ExpressionError, SyntaxError):
        same = False
    if not same:
        raise FactorResolutionError(
            f"factor {factor.slug!r} has the expression {factor.expression!r} and pins a "
            f"banding whose source_expression is {cut_over!r}. The two must parse to the "
            "same expression: a banding cut over one formula applied to another produces "
            "bands, a fit, and nonsense (FR-97, FR-101)."
        )


def _column_matches(declared: str | None, source: str, factor: Factor, *, kind: str) -> None:
    if declared is None:
        raise FactorResolutionError(
            f"factor {factor.slug!r} sources {source!r} and pins a {kind} cut over an "
            "expression (`source_expression`), not a column. A banding of a formula applies "
            "only to the result of the `expression` Factor it was cut over (FR-97)."
        )
    if declared != source:
        raise FactorResolutionError(
            f"factor {factor.slug!r} sources {source!r} and pins a {kind} of "
            f"{declared!r}. The two must be the same column — a banding of driver age "
            "applied to vehicle age produces bands, a fit, and nonsense."
        )


class OperandNotSuppliedError(FactorResolutionError):
    """An interaction's operand is not among the Factors a guard was given (FR-88, FR-240).

    It carries the two names the guards put in their own refusal, so no guard interpolates an
    exception's text (NFR-499's sink census): `factor_slug` is the interaction and `operand_id`
    the operand that could not be read.
    """

    def __init__(self, factor_slug: str, operand_id: UUID) -> None:
        super().__init__(
            f"factor {factor_slug!r} crosses factor {operand_id}, which is not among the "
            "Factors supplied, so its intent cannot be read"
        )
        self.factor_slug = factor_slug
        self.operand_id = operand_id


def control_factor_in(factor: Factor, pool: Iterable[Factor]) -> Factor | None:
    """The first `control`-intent Factor in `factor`'s closure, or `None` (FR-88, FR-240).

    The closure is the Factor itself and, transitively, every operand an interaction crosses
    (`operand_factor_ids`), resolved against `pool` by id. An operand is an input of a design
    column and gets no term of its own (FR-92), so a guard that tests only the Factor a model
    or table names never sees it; this is the one definition every guard shares. It walks to
    any depth, though `_cross` refuses a nested cross at resolution: a guard must not be shown
    clean by a refusal that happens later.

    Fail closed: an operand that is not in `pool` raises `FactorResolutionError`, since a
    Factor that cannot be read cannot be shown not to be `control`.
    """
    by_id = {each.id: each for each in pool}
    by_id.setdefault(factor.id, factor)
    seen: set[UUID] = set()
    pending = [factor]
    while pending:
        current = pending.pop(0)
        if current.id in seen:
            continue
        seen.add(current.id)
        if current.intent is FactorIntent.CONTROL:
            return current
        for operand_id in current.operand_factor_ids:
            operand = by_id.get(operand_id)
            if operand is None:
                raise OperandNotSuppliedError(current.slug, operand_id)
            pending.append(operand)
    return None


def rateable(factors: Sequence[Factor]) -> tuple[Factor, ...]:
    """The factors a Rating Version may use (FR-88): `risk` intent alone.

    `control`, `offset` and `diagnostic` factors are fitted or watched and never rated on —
    year of account being the standard `control` case — and neither is an interaction with a
    `control` operand at any depth. Selecting them here rather than in `03` keeps the intent
    with the definition.

    Raises `OperandNotSuppliedError` when an interaction's operand is not in `factors` (the
    closure cannot be read, so it fails closed). It has no production caller; a guard that
    must refuse a `control` Factor in a closure calls `control_factor_in`, which names the
    Factor it found.
    """
    return tuple(
        f
        for f in factors
        if f.intent is FactorIntent.RISK and control_factor_in(f, factors) is None
    )


def consumed_features(fit_result: object) -> tuple[str, ...]:
    """The feature names a fitted model consumes, read from the fields its arm carries.

    FD-1495 (SL-1985, ruled 2026-11-03 16:19:35 (2)): a GBM's required `feature_order`, a GLM's
    `coefficients[*].term` with the intercept dropped and a dummy term `<slug>[<level>]`
    reduced to its Factor slug (the grammar `predict._DUMMY` reads). Never an optional key with
    an empty default: a `fit_result` that is not a mapping, any other `model_type`, a missing
    or mistyped field, or an EMPTY derived set raises `ValueError` (fail closed). The message
    names no model; the caller, which has the ref, wraps it. Each entry appears once, in order.
    """
    if not isinstance(fit_result, Mapping):
        raise ValueError("the fit result is not a mapping")
    model_type = fit_result.get("model_type")
    names: list[str]
    if model_type in GBM_MODEL_TYPES:
        order = fit_result.get("feature_order")
        if not isinstance(order, (list, tuple)) or not all(isinstance(n, str) for n in order):
            raise ValueError("the GBM fit result carries no `feature_order` list of names")
        names = list(order)
    elif model_type == "glm":
        coefficients = fit_result.get("coefficients")
        if not isinstance(coefficients, (list, tuple)):
            raise ValueError("the GLM fit result carries no `coefficients` list")
        names = []
        for coefficient in coefficients:
            term = coefficient.get("term") if isinstance(coefficient, Mapping) else None
            if not isinstance(term, str):
                raise ValueError("a GLM coefficient carries no `term` name")
            if term != "intercept":
                names.append(term.partition("[")[0])
    else:
        raise ValueError(f"the fit result's model_type {model_type!r} has no derivation")
    unique = tuple(dict.fromkeys(names))
    if not unique:
        raise ValueError("the fit result consumes no feature")
    return unique


def required_model_inputs(
    factors: Sequence[Factor], feature_order: Sequence[str]
) -> tuple[str, ...]:
    """A model's required inputs: its Factors' inputs, or its `feature_order` without Factors.

    The one definition (PL 9494's DP-1, ruled 2026-10-05). A-2's `feature_map` save check
    tests membership against it; SL 9495's compile check tests completeness against it.
    The offset column is not a required input here: the save check adds it (A-2's R2).

    A plain Factor's input is its slug. **An `expression` Factor's inputs are its source
    columns, not its slug** (DP-1274-MULTI (a'), ruled 2026-10-16 10:50:08 BST): a formula is
    evaluated over dataset columns (FR-95), a `feature_map` entry carries one value per name,
    and the graph can only supply the columns one by one. Each input is listed once, in the
    order its Factor first names it.
    """
    if not factors:
        return tuple(feature_order)
    inputs: dict[str, None] = {}
    for factor in factors:
        names = factor.source_columns if factor.type is FactorType.EXPRESSION else (factor.slug,)
        inputs.update(dict.fromkeys(names))
    return tuple(inputs)


#: The `model_type` values of a GBM (`GbmSpec.model_type`, `GbmFitResult.model_type`).
GBM_MODEL_TYPES = ("xgboost", "lightgbm")


def gbm_transformed_factors(factors: Sequence[Factor]) -> tuple[Factor, ...]:
    """The Factors of a GBM that a `model_call` cannot score: every type other than IDENTITY.

    `fit_gbm` bands or groups the raw column and encodes the resulting label ordinally, but a
    `model_call` scores a GBM with `factors=()` and a Bundle that carries no Bandings or
    Groupings (`03` FR-222, amended 2026-10-16): the raw value is looked up as if it were
    the label, so it either raises or, when a label spells another band's number, prices the
    wrong band without an error. The one definition: the save check and the compile check
    both refuse a pinned GBM for which this is non-empty (`MODEL_CALL_GBM_TRANSFORMED_FACTOR`).

    Amended 2026-10-25 (the maintainer's S4 decision (1) of "2026-10-25 13:07:06 GMT", option (b)):
    the filter was the banded and the grouped only, so an EXPRESSION Factor (its slug is its source
    column) and an INTERACTION Factor (the cross is taken as supplied) reached the runtime's
    `factors=()` scoring silently. Only an IDENTITY Factor is read as its raw value, so every other
    type is refused, and a Factor type added later is refused until it is shown scoreable.
    """
    return tuple(factor for factor in factors if factor.type is not FactorType.IDENTITY)
