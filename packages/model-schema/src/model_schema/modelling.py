"""Modelling shapes: Factors, Model Specs, and what a fit returns (`02` §4).

`02` §4.4's tagged union has four declared arms and this carries three: `glm`, the
gradient-boosting pair `xgboost`/`lightgbm`, and `ebm`. An arm arrives with the slice
that fits one, because a declared arm nothing can produce is a shape that will be wrong
by the time anything does.

**Two rules from `02` §1.3 are structural rather than checked at the edges:**

* **R2 — a Model is immutable once fitted.** `frozen=True` everywhere, and refitting
  produces a new version with `parent_model_id` set. There is no operation that edits a
  coefficient, and none should be addable without noticing.
* **R5 — every estimate carries uncertainty.** `Coefficient` cannot be constructed without
  a standard error and an interval. A point estimate on its own is not a result here; it is
  half of one, and the half that reads as more certain than it is.

ADR-705 is why `fit_result` is data rather than a pickled estimator: a Model must be
re-scorable without `glum`, by a process that never ran it.
"""

from __future__ import annotations

import enum
import math
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from model_schema.input_free import InputFreeError, identifier
from model_schema.money import MONEY_MINOR_FLOAT_EXACT_MAX, DecimalStr, MoneyMinor
from model_schema.prediction import UncertaintyBasis
from model_schema.profiles import OneWayRow
from model_schema.refs import ArtifactRef, BlobRef, ModelRef, Slug

__all__ = [
    "FIT_RESULT_ADAPTER",
    "MODEL_SPEC_ADAPTER",
    "SURROGATE_RESPONSE_COLUMN",
    "TERMINAL_MODEL_STATUSES",
    "VALID_MODEL_TRANSITIONS",
    "AboveRangePolicy",
    "ApproximatedModel",
    "Banding",
    "BandingEvaluation",
    "BandingMethod",
    "BandingMinimums",
    "BandingProposal",
    "BelowRangePolicy",
    "Coefficient",
    "CredibilityModel",
    "EarlyStopping",
    "Factor",
    "FactorIntent",
    "FactorType",
    "FactorUnseenLevelBehaviour",
    "FitResult",
    "GbmFitResult",
    "GbmFunctionRef",
    "GbmSpec",
    "GlmCvSpec",
    "GlmFitResult",
    "GlmSpec",
    "Grouping",
    "GroupingEvaluation",
    "GroupingEvidence",
    "GroupingMethod",
    "GroupingProposal",
    "GroupingUnmapped",
    "IntervalFor",
    "LossTreatment",
    "Model",
    "ModelFlag",
    "ModelSpec",
    "ModelSpecCommon",
    "ModelStatus",
    "MonotonicDirection",
    "OffsetSpec",
    "RelativityLevel",
    "ResponseKind",
    "SpecProblem",
    "SpecProblemKind",
    "SpecValidation",
    "SplitRef",
    "UnseenCellReport",
    "UnseenCellState",
    "UnseenLevelBehaviour",
    "UnseenLevelGap",
    "UnseenLevelReach",
    "WeightSpec",
]


class FactorType(enum.StrEnum):
    """`02` FR-83's closed set. No other types exist without a spec change."""

    IDENTITY = "identity"
    BANDING = "banding"
    GROUPING = "grouping"
    INTERACTION = "interaction"
    SPLINE = "spline"
    POLYNOMIAL = "polynomial"
    OFFSET = "offset"
    EXPRESSION = "expression"


class FactorIntent(enum.StrEnum):
    """What a factor is *for* (FR-88).

    `control` is the load-bearing one: a variable present to absorb variance but never to
    be rated on — year of account is the standard example. `03` refuses a `control` factor
    reaching a rate table, which only works because the intent is declared here rather than
    inferred later from a name.
    """

    RISK = "risk"
    CONTROL = "control"
    OFFSET = "offset"
    DIAGNOSTIC = "diagnostic"


class MonotonicDirection(enum.StrEnum):
    INCREASING = "increasing"
    DECREASING = "decreasing"
    NONE = "none"


class Factor(BaseModel):
    """A named, versioned transformation over dataset columns (FR-83, FR-96).

    Defined against a **Dataset**, resolved against a specific **version** at fit time
    (FR-87) — so a factor outlives the version it was first used on, and a column that
    changed dtype fails loudly at resolution rather than quietly changing the model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    slug: str
    dataset_id: UUID
    version: int = Field(ge=1)
    type: FactorType
    #: The dataset columns this factor reads. **Not** unconditionally non-empty since
    #: 2026-08-18: an `interaction` sources no columns of its own — its columns are its
    #: operands' — and listing them again would be a second statement of one fact. The
    #: requirement is re-imposed per type in the validator below, so every other arm is as
    #: strict as it was and the interaction arm is stricter.
    source_columns: tuple[str, ...] = ()
    intent: FactorIntent = FactorIntent.RISK
    monotonic_direction: MonotonicDirection = MonotonicDirection.NONE
    monotonic_rationale: str | None = None
    #: FR-90. A prohibited factor cannot enter any Model Spec; the attempt is refused
    #: and audited. The reason is required with the flag — "prohibited because someone once
    #: said so" is the state this field exists to prevent.
    prohibited: bool = False
    prohibited_reason: str | None = None
    #: `02` §4.1. The transformation a `banding` or `grouping` factor *is* — pinned by id,
    #: because both are versioned artifacts (FR-101) and a factor that named a slug
    #: would change meaning the next time someone re-cut a boundary.
    banding_id: UUID | None = None
    grouping_id: UUID | None = None
    #: `02` §4.1, added 2026-10-16 (`RL-1615`). The formula an `expression` Factor *is*,
    #: stored as written, parsed in the `factor` profile over `source_columns` (FR-95). It
    #: is stored on the Factor so it is declared, versioned (FR-96) and audited.
    expression: str | None = Field(default=None, max_length=2000)
    #: `02` §4.1, added 2026-08-18. The Factors an `interaction` crosses, in the order they
    #: are crossed. **Factors, not columns**: every place the specification names an
    #: interaction it names factors — §4.4's `interaction_constraints`, §4.9's
    #: `top_interactions` — and an operand is usually itself a banding or a grouping, which
    #: a column reference cannot express. Pinned by id for the reason `banding_id` is.
    operand_factor_ids: tuple[UUID, ...] = ()
    #: The level relativities are expressed against. Null until the fit picks one, because
    #: `largest_exposure` cannot be known without the data (FR-113).
    base_level: str | None = None
    base_level_method: str = "largest_exposure"
    #: What a fitted GLM does with a level of this Factor that the fit never saw. `None`
    #: means refuse, the same refusal an EBM or a GBM gives (FR-131). `map_to_base` scores
    #: the level as the base level. `map_to_default` is refused here: a Factor names no fit,
    #: so it cannot name a default fitted level. Unused by a numeric Factor.
    unseen_level_behaviour: UnseenLevelBehaviour | None = None

    @model_validator(mode="after")
    def _the_type_and_its_transformation_agree(self) -> Factor:
        """A `banding` factor carries a Banding, and only a `banding` factor does.

        Both halves matter. Without the first, a banding factor resolves to its raw
        column and the fit is one nobody can tell from a correct one — the failure
        `resolve_factors` was written to refuse. Without the second, a `banding_id` sits on
        an `identity` factor reading as a transformation that is never applied.
        """
        required = {
            FactorType.BANDING: ("banding_id", self.banding_id),
            FactorType.GROUPING: ("grouping_id", self.grouping_id),
            FactorType.EXPRESSION: ("expression", self.expression),
        }.get(self.type)
        if required is not None and required[1] is None:
            raise ValueError(
                f"factor {self.slug!r} is of type {self.type.value!r} and names no "
                f"{required[0]} (`02` §4.1). The transformation is what the factor *is*; "
                "without it the factor is its raw column under another name."
            )
        for field, value, owners in (
            # `RL-1615` DP-S4-1: an `expression` Factor may pin a Banding, which is how
            # its numeric result becomes categorical.
            ("banding_id", self.banding_id, (FactorType.BANDING, FactorType.EXPRESSION)),
            ("grouping_id", self.grouping_id, (FactorType.GROUPING,)),
            ("expression", self.expression, (FactorType.EXPRESSION,)),
        ):
            if value is not None and self.type not in owners:
                raise ValueError(
                    f"factor {self.slug!r} is of type {self.type.value!r} and names "
                    f"{'an' if field == 'expression' else 'a'} {field}. Nothing would apply "
                    "it, and a transformation recorded on an artifact that ignores it reads "
                    "as one the model used."
                )
        if self.unseen_level_behaviour is UnseenLevelBehaviour.MAP_TO_DEFAULT:
            raise InputFreeError(
                "a factor cannot declare unseen_level_behaviour 'map_to_default' (`02` FR-2143). "
                "A Factor names no fit and so cannot name a default fitted level; declare "
                "'error' or 'map_to_base', or leave it unset to refuse."
            )
        self._the_interaction_arm()
        self._columns_match_the_type()
        return self

    def _the_interaction_arm(self) -> None:
        """`operand_factor_ids` is the interaction's transformation (`02` §4.1).

        Four refusals, and each is a design column that would otherwise be wrong rather
        than absent:

        * **no operands** — the same state as a `banding` factor with no Banding: a name
          with no transformation behind it;
        * **one operand** — a cross of one *is* that factor, so the model document would
          carry two names for one design column and the relativity table could not say
          which produced it;
        * **a repeated operand** — `age x age` is `age`, with every off-diagonal cell empty
          by construction;
        * **crossing itself** — a cycle, and the resolver would not terminate.
        """
        if self.type is not FactorType.INTERACTION:
            if self.operand_factor_ids:
                raise ValueError(
                    f"factor {self.slug!r} is of type {self.type.value!r} and names "
                    "operand_factor_ids. Nothing would cross them, and operands recorded "
                    "on an artifact that ignores them read as ones the model used."
                )
            return

        if len(self.operand_factor_ids) < 2:
            raise ValueError(
                f"factor {self.slug!r} is an interaction over "
                f"{len(self.operand_factor_ids)} operand(s). An interaction crosses **two "
                "or more** Factors (`02` §4.1); a cross of one is that factor under a "
                "second name, and a cross of none has no transformation behind it. The "
                "field is `operand_factor_ids`."
            )
        if len(set(self.operand_factor_ids)) != len(self.operand_factor_ids):
            raise ValueError(
                f"factor {self.slug!r} names an operand more than once. Crossing a factor "
                "with itself reproduces it, with every off-diagonal cell empty."
            )
        if self.id in self.operand_factor_ids:
            raise ValueError(
                f"factor {self.slug!r} names itself among its operands. Resolving it would "
                "not terminate."
            )

    def _columns_match_the_type(self) -> None:
        """Every arm but `interaction` reads at least one column of its own.

        This was `Field(min_length=1)` until the interaction arm arrived. Moved here rather
        than dropped: the interaction is the *only* type that sources nothing, and relaxing
        the field without re-imposing the rule would have let an `identity` factor over no
        column through — a factor that resolves to nothing and reports no error.
        """
        if self.type is FactorType.INTERACTION:
            if self.source_columns:
                raise ValueError(
                    f"factor {self.slug!r} is an interaction and names source_columns "
                    f"{list(self.source_columns)}. Its columns are its operands'; naming "
                    "them again is a second statement of one fact, and the two disagree "
                    "the first time an operand is re-versioned onto another column."
                )
        elif not self.source_columns:
            raise ValueError(
                f"factor {self.slug!r} is of type {self.type.value!r} and names no "
                "source_columns. Only an interaction sources none."
            )

    @model_validator(mode="after")
    def _reasons_accompany_their_flags(self) -> Factor:
        if self.prohibited and not (self.prohibited_reason or "").strip():
            raise ValueError(
                f"factor {self.slug!r} is prohibited with no reason. FR-90 requires "
                "one: a prohibition nobody can explain is one nobody can lift."
            )
        if self.monotonic_direction is not MonotonicDirection.NONE and not (
            self.monotonic_rationale or ""
        ).strip():
            raise ValueError(
                f"factor {self.slug!r} declares a monotonic direction with no rationale "
                "(FR-89). The direction is an actuarial judgement, and the next "
                "person needs to know whose and why."
            )
        return self


class BandingMethod(enum.StrEnum):
    """How a Banding's boundaries were arrived at (`02` §2, FR-98).

    Recorded on the artifact because the method *is* the judgement. Two bandings with
    identical boundaries, one hand-drawn and one from exposure quantiles, are different
    claims about the same numbers, and a reviewer needs to know which one they are reading.
    """

    MANUAL = "manual"
    EQUAL_WIDTH = "equal_width"
    QUANTILE = "quantile"
    EXPOSURE_QUANTILE = "exposure_quantile"
    TREE = "tree"
    CREDIBILITY = "credibility"


class BelowRangePolicy(enum.StrEnum):
    """What a value below the first boundary does (FR-97).

    Explicit rather than defaulted: silently clamping a driver age of 3 into the 17-20 band
    is how a data defect becomes a price.
    """

    ERROR = "error"
    CLAMP_TO_FIRST = "clamp_to_first"
    NULL_LEVEL = "null_level"


class AboveRangePolicy(enum.StrEnum):
    """What a value at or above the last boundary does (FR-97)."""

    ERROR = "error"
    CLAMP_TO_LAST = "clamp_to_last"
    NULL_LEVEL = "null_level"


class BandingMinimums(BaseModel):
    """FR-100's thresholds, stored **on the artifact** (`banding.schema.json`).

    On the banding rather than passed to the check, because "configurable" means a reviewer
    can see what was configured. Held at the call site instead, the choice persists nowhere
    and two fits of the same banding could apply different floors.

    An empty band always fails regardless of these, which is why there is no setting for it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: An exposure, so an exact decimal on the wire and never a binary float (FR-10) —
    #: `banding.schema.json` types it as `Decimal` and the first implementation made it a
    #: float, which the money scan caught.
    min_exposure_per_band: DecimalStr = Decimal(0)
    min_claims_per_band: int = Field(default=0, ge=0)
    on_violation: Literal["warn", "fail"] = "warn"


class BandingMeasure(enum.StrEnum):
    """Which floor of `BandingMinimums` a band fell below (FR-100)."""

    EXPOSURE = "exposure"
    CLAIM_COUNT = "claim_count"


class _BandingWarningBase(BaseModel):
    """What FR-100's `warn` records about one thin band, before the measure fixes the types.

    A reviewer or a UI acts on these fields, so they are typed rather than rendered text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The Banding version checked: on the wire the ID-3 string `banding:{slug}@{version}`.
    banding: ArtifactRef
    #: One of `Banding.labels`, or the Banding's `null_level` (a level outside `labels`, FR-100),
    #: and its position in `labels` (the labels are unique). `band_index` is `None` for the null
    #: level, which has no position: a stored warning from before always carries an integer.
    band_label: str
    band_index: int | None = Field(ge=0)

    @field_validator("banding")
    @classmethod
    def _is_a_banding_reference(cls, value: ArtifactRef) -> ArtifactRef:
        if value.type != "banding":
            raise InputFreeError("a banding warning names a banding, not another artifact type")
        return value


class ExposureBandingWarning(_BandingWarningBase):
    """A band whose exposure is below `min_exposure_per_band`: exact decimals (FR-10)."""

    measure: Literal[BandingMeasure.EXPOSURE] = BandingMeasure.EXPOSURE
    observed: DecimalStr
    minimum: DecimalStr


class ClaimCountBandingWarning(_BandingWarningBase):
    """A band whose claim count is below `min_claims_per_band`: whole claims."""

    measure: Literal[BandingMeasure.CLAIM_COUNT] = BandingMeasure.CLAIM_COUNT
    #: Strict: pydantic's lax int takes `Decimal("3")` and `3.0`, and a count is neither.
    observed: int = Field(ge=0, strict=True)
    minimum: int = Field(ge=0, strict=True)


BandingWarning = Annotated[
    ExposureBandingWarning | ClaimCountBandingWarning, Field(discriminator="measure")
]


class Banding(BaseModel):
    """A continuous column mapped to ordered, exhaustive, non-overlapping bands (§4.2).

    The invariants below are `02` §4.2's, at the type. They are not tidiness: a banding
    with overlapping intervals assigns one row to two levels, and a label list one short
    does not drop the last band — it renames every band after the gap. Both produce a model
    that fits, reads correctly, and is wrong.

    **Versioned, never edited** (FR-101). A Model pins the Banding version it was
    fitted with, so re-cutting a boundary allocates a new version and leaves every existing
    model describing what it actually did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    slug: Slug
    dataset_id: UUID
    version: int = Field(ge=1)
    #: Exactly one of `column` and `source_expression` is set (`RL-1615` DP-S4-1; `02`
    #: §4.2). `column` is null on a Banding cut over an `expression` Factor's result.
    column: str | None = None
    #: The text of the `expression` Factor's formula the boundaries were cut over, stored as
    #: written. Resolution compares it with the Factor's `expression` as a normalised parse.
    source_expression: str | None = Field(default=None, max_length=2000)
    method: BandingMethod
    method_params: dict[str, float] = Field(default_factory=dict)
    #: The version the boundaries and `band_stats` were derived on (FR-99). `None`
    #: for a `manual` banding authored from an actuary's judgement rather than from data.
    derived_on_dataset_version_id: UUID | None = None
    #: `n + 1` cut points for `n` bands. The outer two are the range's ends, so a value
    #: outside them is governed by `below_range` / `above_range` rather than lost.
    boundaries: tuple[float, ...] = Field(min_length=2)
    #: `left` means `[lower, upper)` — the actuarial convention for ages and years.
    closed: Literal["left", "right"] = "left"
    labels: tuple[str, ...] = Field(min_length=1)
    #: The label nulls map to. `None` means a null is a resolution error, which is the
    #: honest default: a missing driver age is not a band, it is a missing value.
    null_level: str | None = None
    below_range: BelowRangePolicy = BelowRangePolicy.ERROR
    above_range: AboveRangePolicy = AboveRangePolicy.ERROR
    #: FR-100's thresholds, as `banding.schema.json` declares them.
    minimums: BandingMinimums = BandingMinimums()
    #: FR-99's evidence, as of derivation. `OneWayRow` rather than a second shape
    #: holding the same numbers: `01` FR-61 already computes exposure, claims,
    #: frequency, severity and burning cost by level with intervals, and a band is a level.
    band_stats: tuple[OneWayRow, ...] = ()

    @model_validator(mode="after")
    def _boundaries_and_labels_describe_the_same_bands(self) -> Banding:
        if (self.column is None) == (self.source_expression is None):
            raise InputFreeError(
                "a banding is cut over exactly one of a dataset column and an expression "
                "Factor's formula (`02` §4.2): set `column` or `source_expression`, never both "
                "and never neither."
            )
        if any(
            later <= earlier
            for earlier, later in zip(self.boundaries, self.boundaries[1:], strict=False)
        ):
            raise InputFreeError(
                "a banding's boundaries must strictly increase (`02` §4.2). Equal cut points make "
                "an empty band and a decreasing pair makes an overlapping one; both send rows to a"
                " band the reader cannot predict."
            )
        expected = len(self.boundaries) - 1
        if len(self.labels) != expected:
            raise InputFreeError(
                "a banding needs one label per band, and the bands are the boundaries plus one "
                "(`02` §4.2). A label list one short does not drop the last band — it renames "
                "every band after the gap."
            )
        if len(set(self.labels)) != len(self.labels):
            raise InputFreeError(
                "a banding repeats a label. Two bands sharing a name are one level to every fit, "
                "table and chart downstream, which is a grouping nobody declared."
            )
        if self.null_level is not None and self.null_level in self.labels:
            raise InputFreeError(
                "a banding's null_level is also a band. 'Missing' and 'in this range' would then "
                "be indistinguishable in every relativity table."
            )
        return self

    @property
    def levels(self) -> tuple[str, ...]:
        """Every level a resolved column can take, the null level included."""
        return self.labels if self.null_level is None else (*self.labels, self.null_level)


class GroupingMethod(enum.StrEnum):
    """How Levels were merged (`02` §2, FR-105)."""

    MANUAL = "manual"
    CREDIBILITY_WEIGHTED = "credibility_weighted"
    HIERARCHICAL_CLUSTERING = "hierarchical_clustering"
    TREE = "tree"
    REFERENCE_HIERARCHY = "reference_hierarchy"


class CredibilityModel(enum.StrEnum):
    """Which credibility theory `credibility_weighted` merging applies (FR-106).

    Recorded per grouping rather than fixed in the code because it is a modelling
    judgement, not a platform constant — and because the two disagree on thin cells, which
    is the only place the choice changes anything.

    It lives in `method_params` under `credibility_model`, which is where
    `grouping.schema.json` has carried it since Phase 0. It was briefly a top-level
    `credibility_standard` field on `Grouping`; that contradicted the committed contract,
    and the contract was right.
    """

    LIMITED_FLUCTUATION = "limited_fluctuation"
    BUHLMANN_STRAUB = "buhlmann_straub"


class UnseenLevelBehaviour(enum.StrEnum):
    """What scoring does with a Level the Grouping has never seen (FR-104).

    Mandatory — the field carries no default anywhere in this module. A grouping that
    silently drops an unseen level prices it as the base, which is the cheapest cell by
    construction, and nobody finds out before the loss ratio does.
    """

    ERROR = "error"
    MAP_TO_DEFAULT = "map_to_default"
    MAP_TO_BASE = "map_to_base"


#: What a Factor may declare for a level its fit never saw (`02` FR-2143). A Factor-specific
#: type, not the Grouping's enum: `map_to_default` is a Grouping behaviour and a Factor refuses
#: it, so the Factor's create contract offers exactly these two values and no more.
FactorUnseenLevelBehaviour = Annotated[
    Literal["error", "map_to_base"],
    Field(
        description=(
            "What a GLM scores for a level of this Factor that its fit never saw. `error` "
            "refuses it; `map_to_base` scores it as the base. Unset refuses. A GBM or an "
            "EBM refuses whatever is declared. `map_to_default` is not offered: a Factor "
            "names no fit, so it cannot name a default fitted level."
        )
    ),
]


class GroupingEvidence(BaseModel):
    """The change in fit a Grouping implies (FR-107).

    Grouping is a modelling decision and must be defensible as one, so the artifact carries
    what it cost: deviance before and after, the degrees of freedom saved, and the
    likelihood-ratio p-value that says whether the collapse was affordable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Tightened to `ge=1` on 2026-08-22. Both were `ge=0` against the authored contract's
    #: `minimum: 1`, and the *contract* stated the real invariant (`CLAUDE.md` §0): a
    #: grouping with zero source levels collapses nothing and one with zero target levels
    #: maps every source level nowhere, so neither is an evidence block the platform can
    #: produce. The model was loose, and a bound the model does not enforce is a bound a
    #: client validates against and the platform does not.
    source_level_count: int = Field(ge=1)
    target_level_count: int = Field(ge=1)
    deviance_before: float | None = None
    deviance_after: float | None = None
    df_saved: int = 0
    chi2_p_value: float | None = Field(default=None, ge=0.0, le=1.0)
    #: FR-106: EVPV, VHM and `k`, so a reviewer can re-derive `Z` rather than take it.
    #: `None` under limited fluctuation, which has no variance components to report.
    credibility_components: dict[str, float] | None = None
    #: The source levels the grouping collapsed, carrying the statistics a target level
    #: carries — so "which thin cells went into G1, and what were they worth?" is answered
    #: from the artifact rather than by re-running the one-way against the dataset version
    #: (FR-107). Declared in the contract since Phase 0; added to the model 2026-08-22.
    source_level_stats: tuple[OneWayRow, ...] = ()
    #: The resulting target levels, carrying the statistics a source level carries — so
    #: "what did merging these four into G1 do to the frequency?" is a comparison rather
    #: than a re-run.
    target_level_stats: tuple[OneWayRow, ...] = ()


class Grouping(BaseModel):
    """Source Levels mapped to target Levels (`02` §4.3, FR-104, FR-105, FR-107, FR-108, FR-109).

    Exhaustive over the Levels observed when it was derived, and explicit about the ones it
    was not: `unseen_level_behaviour` has no default, because the three answers price an
    unknown vehicle group very differently and none of them is obviously right.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    slug: Slug
    dataset_id: UUID
    version: int = Field(ge=1)
    column: str
    method: GroupingMethod
    #: `Any` rather than `float` because the contract's own params are not all numbers:
    #: `credibility_model` is a string and `credibility_pk` an object (FR-106).
    method_params: dict[str, Any] = Field(default_factory=dict)
    derived_on_dataset_version_id: UUID | None = None
    #: Source level → target level. Keys are source levels as strings, because that is what
    #: a column cast to text yields and what a relativity table shows.
    mapping: dict[str, str] = Field(min_length=1)
    unseen_level_behaviour: UnseenLevelBehaviour
    default_target_level: str | None = None
    #: FR-109: a chain applied in order (outcode → area → region), so the finer level
    #: stays available for diagnostics while rating happens on the coarser one.
    parent_grouping_id: UUID | None = None
    #: FR-108: the generated model document lists every grouping with its method **and
    #: rationale**, and `grouping.schema.json` says it appears verbatim in the dossier
    #: (`06` §4.4 §4). Declared by the contract since Phase 0 and missed by the first
    #: implementation of this shape; a merge nobody can explain is one nobody can defend.
    rationale: str | None = None
    evidence: GroupingEvidence | None = None

    @model_validator(mode="after")
    def _the_declared_behaviour_is_reachable(self) -> Grouping:
        targets = set(self.mapping.values())
        if self.unseen_level_behaviour is UnseenLevelBehaviour.MAP_TO_DEFAULT:
            if not self.default_target_level:
                raise InputFreeError(
                    "a grouping that maps unseen levels to a default must name that default "
                    "(FR-104). The behaviour is mandatory precisely so it cannot be half-declared."
                )
            if self.default_target_level not in targets:
                raise InputFreeError(
                    "a grouping's default target level must be one of its target levels. An unseen"
                    " level would land on a level no fitted model has a coefficient for."
                )
        elif self.default_target_level is not None:
            raise InputFreeError(
                "a grouping names a default target level although its unseen-level behaviour does "
                "not use one. A default nothing consults reads as protection that is not there."
            )
        declared = self.method_params.get("credibility_model")
        if declared is not None:
            if self.method is not GroupingMethod.CREDIBILITY_WEIGHTED:
                raise InputFreeError(
                    "a grouping names a credibility model although its method does not use one."
                )
            if declared not in tuple(CredibilityModel):
                raise InputFreeError(
                    "a grouping's credibility model must be one of the supported credibility "
                    "models (FR-106)."
                )
        return self

    @property
    def credibility_model(self) -> CredibilityModel | None:
        """The credibility theory this grouping applied, or `None` (FR-106).

        Read through a property so callers get the enum without every one of them knowing
        the key it is stored under — and so the storage stays exactly what the contract
        describes.
        """
        declared = self.method_params.get("credibility_model")
        return CredibilityModel(declared) if declared is not None else None

    @property
    def target_levels(self) -> tuple[str, ...]:
        """The levels a resolved column can take, in first-seen order."""
        seen: dict[str, None] = {}
        for target in self.mapping.values():
            seen.setdefault(target, None)
        return tuple(seen)


class BandingProposal(BaseModel):
    """What `POST /bandings/propose` asks for (FR-98, `02` §5.2).

    A proposal, never a persisted artifact: the boundaries come back editable, and what is
    stored is what the actuary accepted. Hence a separate shape — a `Banding` carries an id
    and a version, and neither exists yet.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID
    #: Exactly one of `column` and `source_expression` (`02` §4.2; `RL-1615` accepted cost
    #: (i)): the proposal is cut over a dataset column or over an `expression` Factor's
    #: formula, which is parsed by the one parser in the `factor` profile.
    column: str | None = None
    source_expression: str | None = Field(default=None, max_length=2000)
    method: BandingMethod
    n_bands: int = Field(default=10, ge=1, le=200)
    #: Method-specific knobs: `min_claims_per_band` for `credibility`, and the exposure /
    #: claim-count column names where the dataset does not use the `01` conventions.
    method_params: dict[str, float] = Field(default_factory=dict)
    exposure_column: str = "exposure_years"
    claim_count_column: str = "claim_count"
    claim_amount_column: str = "claim_amount_minor"
    closed: Literal["left", "right"] = "left"
    null_level: str | None = None
    below_range: BelowRangePolicy = BelowRangePolicy.ERROR
    above_range: AboveRangePolicy = AboveRangePolicy.ERROR

    @model_validator(mode="after")
    def _cut_over_exactly_one(self) -> BandingProposal:
        if (self.column is None) == (self.source_expression is None):
            raise InputFreeError(
                "a banding proposal is cut over exactly one of a dataset column and an "
                "expression Factor's formula (`02` §4.2): set `column` or "
                "`source_expression`, never both and never neither."
            )
        return self


class GroupingProposal(BaseModel):
    """What `POST /groupings/propose` asks for (FR-105, `02` §5.2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID
    column: str
    method: GroupingMethod
    #: The number of target levels to collapse to. Ignored by `credibility_weighted`, which
    #: merges until the standard is met rather than to a count.
    n_groups: int = Field(default=8, ge=1, le=200)
    method_params: dict[str, Any] = Field(default_factory=dict)
    #: FR-106's default, and what a UK reviewer expects to see. Written into the
    #: resulting grouping's `method_params`, never kept beside them.
    credibility_model: CredibilityModel = CredibilityModel.LIMITED_FLUCTUATION
    #: The `(p, k)` pair the full-credibility standard is derived from. 1 082 claims is
    #: ±5 % at 90 % confidence; a reviewer who cannot see `(p, k)` cannot tell 1 082 from a
    #: house number (FR-106).
    credibility_p: float = Field(default=0.90, gt=0.0, lt=1.0)
    credibility_k: float = Field(default=0.05, gt=0.0)
    exposure_column: str = "exposure_years"
    claim_count_column: str = "claim_count"
    claim_amount_column: str = "claim_amount_minor"
    unseen_level_behaviour: UnseenLevelBehaviour
    default_target_level: str | None = None


class BandingEvaluation(BaseModel):
    """What `POST /bandings/evaluate` asks for (FR-150).

    A whole `Banding` rather than a list of boundaries, because the answer depends on all
    of it — `closed`, `null_level` and the two range policies each decide where rows land,
    and evaluating boundaries alone would report statistics for a banding nobody could save.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID
    banding: Banding
    exposure_column: str = "exposure_years"
    claim_count_column: str = "claim_count"
    claim_amount_column: str = "claim_amount_minor"


class GroupingEvaluation(BaseModel):
    """What `POST /groupings/evaluate` asks for (FR-150)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID
    grouping: Grouping
    exposure_column: str = "exposure_years"
    claim_count_column: str = "claim_count"
    claim_amount_column: str = "claim_amount_minor"


class OffsetSpec(BaseModel):
    """`02` §4.4. `log_column` is the frequency default: `offset = log(exposure)`.

    `model` is the offset from another model (FR-116): the referenced fitted GLM's
    linear predictor, resolved by the backend and supplied as the fit's `model_offset`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["none", "log_column", "column", "model"] = "none"
    column: str | None = None
    #: The pinned reference whose linear predictor is the offset: `model:slug@version`.
    #: Renamed from the Phase-0 scaffold's `model_ref` (read by nothing) to the name the
    #: spec and the hand-authored contract have always carried (FR-116, 2026-08-21).
    offset_model_ref: ModelRef | None = None

    @model_validator(mode="after")
    def _a_column_offset_names_its_column(self) -> OffsetSpec:
        if self.kind in {"log_column", "column"} and not self.column:
            raise InputFreeError("this offset kind requires a column")
        return self

    @model_validator(mode="after")
    def _a_model_offset_names_its_model(self) -> OffsetSpec:
        if self.kind == "model" and self.offset_model_ref is None:
            raise InputFreeError("offset kind 'model' requires offset_model_ref (FR-116)")
        if self.kind != "model" and self.offset_model_ref is not None:
            raise InputFreeError("offset_model_ref is set but offset kind is not 'model'")
        return self


class SplitRef(BaseModel):
    """The named split a model was fitted and judged on (`02` §4.4, `01` FR-76).

    A *reference*, not a description. FR-76 records the split on the **parent**
    version precisely so that "trained on the same split" is one artifact two models cite,
    rather than two derivations that were believed to match. Naming the part versions
    directly here would reintroduce the belief.

    `train_part` and `holdout_part` are keys into the split's `parts` map; that they name
    two *different* parts is checked here, because a model whose holdout is its training
    set reports a flawless fit and no diagnostic downstream can tell.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    split_artifact_id: UUID
    train_part: str = "train"
    holdout_part: str = "test"

    @model_validator(mode="after")
    def _the_holdout_is_not_the_training_set(self) -> SplitRef:
        if self.train_part == self.holdout_part:
            raise InputFreeError(
                "train and holdout must be different parts. A model measured on the rows it was "
                "fitted on reports its own memory, and FR-183's side-by-side comparison would then"
                " show two copies of one number."
            )
        return self


class WeightSpec(BaseModel):
    """Severity weights by claim count, burning cost by exposure (FR-111)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["none", "column"] = "none"
    column: str | None = None

    @model_validator(mode="after")
    def _a_column_weight_names_its_column(self) -> WeightSpec:
        if self.kind == "column" and not self.column:
            raise InputFreeError("weight kind 'column' requires a column")
        return self


#: The kinds and the parameter names of `LossTreatment`: the identifiers its refusals may name.
LOSS_TREATMENT_NAME_PATTERN = r"[a-z][a-z_]*"


class LossTreatment(BaseModel):
    """How large losses are treated **as the model is fitted** (FR-127).

    A modelling decision, not a property of the data: `01` VR-ACT-10 flags large losses and
    never removes them, so one validated Dataset Version serves many capping assumptions
    without re-ingestion. That is only true while the assumption lives here, inside the
    spec — and therefore inside `spec_hash`, so two models differing only in their cap are
    two models rather than a collision (FR-204).

    `cap_minor` is **integer minor units** (`CLAUDE.md` §7). A cap is a money threshold
    compared against a money column, and a float one compares unequal to itself at the
    boundary — which decides whether the largest claim in the book was capped.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: `spliced` and `excess` are declared by FR-127 and refused by the fit path until
    #: a slice implements them (`02` §3.5, noted 2026-08-17). Declared-and-refused rather
    #: than omitted: narrowing the enum now would cost a `spec_hash` version to widen later.
    kind: Literal["none", "capped", "spliced", "excess"] = "none"
    cap_minor: int | None = Field(default=None, ge=0)
    #: The loading that restores the mean after capping. Required with a cap because
    #: FR-128 reconciles a capped model against **uncapped** experience: without it
    #: the reconciliation reports a modelling error where there was an intended adjustment.
    restoration_loading: float | None = Field(default=None, gt=0.0)
    evidence_blob: BlobRef | None = None
    #: `excess` and `spliced` (FR-127 as amended 2026-12-04, item 1): the attachment, or the
    #: splice point, in strict integer minor units; greater than 0 and at most
    #: `MONEY_MINOR_FLOAT_EXACT_MAX`, because the fit compares it with the response as a float.
    attachment_minor: MoneyMinor | None = Field(
        default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX
    )
    #: `excess` only: the width of the layer; absent, the layer has no top.
    limit_minor: MoneyMinor | None = Field(default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX)
    #: `excess` on a burning-cost response only: the column holding each row's claim count.
    claim_count_column: str | None = Field(default=None, min_length=1)
    #: `spliced` only: the upper model (an `excess` model, same attachment) and the model of
    #: the probability of exceeding the splice point.
    excess_model: ArtifactRef | None = None
    exceed_model: ArtifactRef | None = None

    @model_validator(mode="after")
    def _a_treatment_carries_exactly_the_parameters_it_needs(self) -> LossTreatment:
        if self.kind == "none" and (self.cap_minor is not None
                                    or self.restoration_loading is not None):
            raise InputFreeError(
                "loss treatment 'none' carries a cap or a restoration loading. A reader "
                "cannot then tell whether the response was capped, and the answer is "
                "inside `spec_hash` for ever."
            )
        if self.kind == "capped" and self.cap_minor is None:
            raise InputFreeError("loss treatment 'capped' requires cap_minor")
        if self.kind == "capped" and self.restoration_loading is None:
            raise InputFreeError(
                "a capped response requires restoration_loading (FR-128: the "
                "reconciliation compares restored burning cost against uncapped observed)."
            )
        own: dict[str, tuple[str, ...]] = {
            "none": (),
            "capped": ("cap_minor", "restoration_loading"),
            "excess": ("attachment_minor", "limit_minor", "claim_count_column"),
            "spliced": ("attachment_minor", "excess_model", "exceed_model"),
        }
        required: dict[str, tuple[str, ...]] = {
            "none": (),
            "capped": (),
            "excess": ("attachment_minor", "evidence_blob"),
            "spliced": ("attachment_minor", "excess_model", "exceed_model", "evidence_blob"),
        }
        for name in required[self.kind]:
            if getattr(self, name) is None:
                raise InputFreeError(
                    "loss treatment {kind} requires {field}, which was not given (FR-127)",
                    kind=identifier(self.kind, LOSS_TREATMENT_NAME_PATTERN),
                    field=identifier(name, LOSS_TREATMENT_NAME_PATTERN),
                )
        for name in ("cap_minor", "restoration_loading", "attachment_minor", "limit_minor",
                     "claim_count_column", "excess_model", "exceed_model"):
            if name not in own[self.kind] and getattr(self, name) is not None:
                raise InputFreeError(
                    "loss treatment {kind} sets {field}, which belongs to another kind "
                    "(FR-127): a parameter read by nothing reads as one that is",
                    kind=identifier(self.kind, LOSS_TREATMENT_NAME_PATTERN),
                    field=identifier(name, LOSS_TREATMENT_NAME_PATTERN),
                )
        if (self.attachment_minor is not None and self.limit_minor is not None
                and self.attachment_minor + self.limit_minor > MONEY_MINOR_FLOAT_EXACT_MAX):
            raise InputFreeError(
                "attachment_minor plus limit_minor is above the largest integer a float64 "
                "holds exactly (FR-127): the top of the layer would compare unequal to itself"
            )
        return self


class ResponseKind(enum.StrEnum):
    """What a Model Spec is modelling, as distinct from which column holds it.

    `02` §4.4 declared `response` beside `response_column` from Phase 0 and nothing was
    built to it, because nothing needed it: the fitting path reads the column, and the
    family says what the numbers mean. FR-153 needs it — an objective declares the
    responses it applies to, and a column name cannot be checked against that list. So the
    field goes live here, under FR-207's staging rule, with the slice that populates
    it.

    The first three are FR-153's own examples. `conversion` and `retention` are
    `04-optimisation.md`'s demand-model responses, and are here because `focal_binomial`
    (§4.5) exists for exactly them — a catalogue entry whose applicability could not be
    written would be a catalogue entry nothing could use.
    """

    CLAIM_COUNT = "claim_count"
    CLAIM_SEVERITY = "claim_severity"
    BURNING_COST = "burning_cost"
    CONVERSION = "conversion"
    RETENTION = "retention"


class ModelSpecCommon(BaseModel):
    """`02` §4.4's common block — every arm of the tagged union carries these.

    A base class rather than a copied field list, for the reason `CLAUDE.md` §2 gives:
    a shape defined twice diverges, and a diverged spec field is a mispricing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_family_slug: str
    dataset_version_id: UUID
    #: `02` §4.4's `split_ref`, live from the diagnostics slice. Optional because a model
    #: may be explored without a holdout; **required to reach `fitted`**, since FR-183
    #: makes a diagnostic without its holdout counterpart a defect and FR-202 makes
    #: diagnostics the condition of `fitted`. The obligation therefore sits on `Model`,
    #: where the status is, rather than here.
    split_ref: SplitRef | None = None
    peril: str | None = None
    #: `02` §4.4's `response`. Optional because every spec written before this slice
    #: declared only the column, and a required field would invalidate them; **required
    #: whenever the objective is a Custom Objective**, where FR-153's applicability
    #: check has nothing to read without it and the spec validator refuses the pairing.
    response: ResponseKind | None = None
    response_column: str
    offset: OffsetSpec = OffsetSpec()
    weight: WeightSpec = WeightSpec()
    factors: tuple[UUID, ...] = ()
    loss_treatment: LossTreatment = LossTreatment()
    seed: int = 0

    @model_validator(mode="after")
    def _a_spliced_or_excess_spec_declares_its_response(self) -> ModelSpecCommon:
        """FR-127 as amended 2026-12-04: nothing is inferred from the family or the weight."""
        treatment = self.loss_treatment
        if treatment.kind in ("spliced", "excess") and self.response is None:
            raise InputFreeError(
                "a spliced or excess loss treatment requires the spec's response to be "
                "declared (FR-127): it is not inferred from the family or the weight"
            )
        if (treatment.claim_count_column is not None
                and self.response is not ResponseKind.BURNING_COST):
            raise InputFreeError(
                "loss treatment claim_count_column applies to a burning-cost response only "
                "(FR-127): a severity response is already the average claim and its count "
                "is the weight"
            )
        if (treatment.kind == "excess"
                and self.response is ResponseKind.BURNING_COST
                and self.weight.kind != "column"):
            raise InputFreeError(
                "an excess loss treatment on a burning-cost response requires the spec's "
                "weight to be declared as the exposure column (FR-127): the attachment cuts "
                "the row's average claim, the amount over its claim count, and the amount is "
                "the response times the exposure, which is never taken as 1"
            )
        return self


class GlmCvSpec(BaseModel):
    """FR-112/FR-182: the cross-validated penalty path `GlmSpec.cv` carries when
    `select_by == "cv"`.

    `seed` is **not** duplicated here: the seed that makes fold assignment reproducible is
    `ModelSpecCommon.seed` — the one seed the spec already carries and already versions
    into `spec_hash`. A second seed field on this nested block would let the two disagree,
    which is the shape-defined-twice trap `CLAUDE.md` §2 names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: `01` FR-73's three fold-construction methods, generalised to K folds by
    #: `pricing_core.data.splits.assign_folds` (FR-182).
    method: Literal["random", "temporal", "grouped_by_key"] = "random"
    folds: int = Field(default=5, ge=2)
    #: The elastic-net penalty strengths scanned (FR-112). `l1_ratio` is fixed by
    #: `GlmSpec.l1_ratio` for every point on the path — only the overall strength is
    #: scanned, mirroring `glum`'s own `GeneralizedLinearRegressorCV` convention.
    alphas: tuple[float, ...] = (0.0, 0.001, 0.01, 0.1, 1.0)
    key_column: str | None = None
    time_column: str | None = None

    @model_validator(mode="after")
    def _the_path_has_at_least_two_distinct_points(self) -> GlmCvSpec:
        if len(self.alphas) < 2:
            raise InputFreeError(
                "cv.alphas needs at least 2 points for a path to select from — one alpha is a "
                "fixed fit, not a cross-validation."
            )
        if any(a < 0.0 for a in self.alphas):
            raise InputFreeError("cv.alphas contains a negative penalty strength")
        if not all(math.isfinite(a) for a in self.alphas):
            raise InputFreeError("cv.alphas contains a non-finite value")
        if len(set(self.alphas)) != len(self.alphas):
            raise InputFreeError("cv.alphas must not repeat a value")
        return self

    @model_validator(mode="after")
    def _the_method_names_what_it_needs(self) -> GlmCvSpec:
        if self.method == "grouped_by_key" and not self.key_column:
            raise InputFreeError(
                "cv.method is 'grouped_by_key' but cv.key_column is not set — without it "
                "there is no key to keep whole across folds."
            )
        if self.method == "temporal" and not self.time_column:
            raise InputFreeError(
                "cv.method is 'temporal' but cv.time_column is not set — without it there "
                "is no time to order folds by."
            )
        return self


class TweediePowerSpec(BaseModel):
    """FR-114: the grid over which the Tweedie power `p` is estimated by profile
    likelihood, and the boundary of that estimate. `GlmSpec.tweedie` being set is the
    spec's request for estimation; the estimated value and its uncertainty are fit-time
    facts and ride on `GlmFitResult.tweedie` — never a constant baked into the spec.

    A scan, not a choice: one point would be a fixed fit, and a maximum at the edge of
    the scan is refused at fit time (`GLM_TWEEDIE_POWER_GRID_EDGE`) because it reports
    the scan's boundary as the answer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    p_grid: tuple[float, ...] = (
        1.05, 1.15, 1.25, 1.35, 1.45, 1.55, 1.65, 1.75, 1.85, 1.95,
    )

    @model_validator(mode="after")
    def _the_grid_has_at_least_two_points_strictly_inside_the_family(self) -> TweediePowerSpec:
        if len(self.p_grid) < 2:
            raise InputFreeError(
                "p_grid needs at least 2 points for a profile to have a maximum — one point is a "
                "fixed fit, not an estimate."
            )
        if not all(math.isfinite(p) for p in self.p_grid):
            raise InputFreeError("p_grid contains a non-finite value")
        if not all(1.0 < p < 2.0 for p in self.p_grid):
            raise InputFreeError(
                "p_grid must lie inside (1, 2) — at 1 the family is Poisson and at 2 it is Gamma; "
                "the scan stays inside the family FR-114 estimates."
            )
        if any(b <= a for a, b in zip(self.p_grid, self.p_grid[1:], strict=False)):
            raise InputFreeError(
                "p_grid must be strictly increasing — a scanned path is an ordered set, "
                "and the profile interval is read between consecutive points."
            )
        return self


class TweedieProfilePoint(BaseModel):
    """FR-114: one scanned power and the profile log-likelihood of the model
    refitted at it — one point of the profile curve persisted with the estimate."""

    model_config = ConfigDict(frozen=True)

    power: float
    log_likelihood: float

    @field_validator("log_likelihood")
    @classmethod
    def _the_profile_log_likelihood_is_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise InputFreeError("log_likelihood must be finite")
        return v


class TweediePowerFit(BaseModel):
    """FR-114: the estimated Tweedie power, persisted as an estimate with its own
    uncertainty — the 95% profile-likelihood interval {p : 2(L_max - L(p)) ≤ χ²₀.95(1)
    = 3.841} read from the profile log-likelihood curve, linearly interpolated between
    scanned points — and the curve itself, so the estimate can be re-examined after the
    fit.

    Carried on `GlmFitResult`, not on Diagnostics: unlike alpha, the estimated power
    enters every deviance recomputation (diagnostics, type-III refits, backtests), all
    of which receive the fit result as their first argument.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    estimated_power: float
    ci_lower: float
    ci_upper: float
    level: float = 0.95
    curve: tuple[TweedieProfilePoint, ...]

    @model_validator(mode="after")
    def _the_estimate_is_the_curves_argmax_and_the_interval_brackets_it(self) -> TweediePowerFit:
        powers = [p.power for p in self.curve]
        if len(powers) < 2:
            raise InputFreeError(
                "the profile curve needs at least two scanned powers — one point has no "
                "interval to read."
            )
        if not all(1.0 < p < 2.0 for p in powers):
            raise InputFreeError("the scanned powers must lie inside (1, 2)")
        if self.estimated_power not in powers:
            raise ValueError(
                f"the estimated power {self.estimated_power} is not one of the scanned "
                f"grid points {tuple(powers)} — the estimate is the curve's argmax, so "
                "it must appear on the curve."
            )
        if not self.ci_lower < self.ci_upper:
            raise ValueError(
                f"ci_lower must be below ci_upper (ci_lower={self.ci_lower}, "
                f"ci_upper={self.ci_upper})"
            )
        if self.ci_lower < powers[0] or self.ci_upper > powers[-1]:
            raise InputFreeError(
                "the interval cannot extend beyond the scanned grid: an interval wider "
                "than the scan describes a maximum the scan did not locate."
            )
        if not self.ci_lower <= self.estimated_power <= self.ci_upper:
            raise ValueError(
                f"the interval must bracket the estimated power: "
                f"[{self.ci_lower}, {self.ci_upper}] does not contain "
                f"{self.estimated_power}."
            )
        return self


class ApproximatedModel(BaseModel):
    """The Model this GLM approximates, addressed the way a human reads it (FR-169).

    The id stays the lookup key — `approximates_model_id` is how the platform resolves the
    pin. This block carries the **slug and version** instead, following `IntervalFor`'s
    id-and-version shape with the id left out: naming the same id twice is a fact stated
    twice, and `CLAUDE.md` §2's rule against a shape defined twice holds for a fact as
    much as for a field. `motor-ad-frequency@7` is what a reviewer reads; the slug alone
    would resolve to the family's latest version, which may not be the version the id
    pins.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_slug: Slug
    model_version: int = Field(ge=1)


class GlmSpec(ModelSpecCommon):
    """`02` §4.4's common block plus the `glm` arm.

    The spec is what `spec_hash` is taken over, so every field here changes the identity of
    the model. That is why `loss_treatment` belongs in the spec rather than beside it, and
    why two models differing only in a cap must not collide (FR-204).
    """

    model_type: Literal["glm"] = "glm"
    #: FR-110's supported families. `tweedie` carries its power in `family_params`.
    family: Literal[
        "poisson", "negative_binomial", "gamma", "inverse_gaussian",
        "tweedie", "binomial", "gaussian",
    ] = "poisson"
    family_params: dict[str, float] = Field(default_factory=dict)
    link: Literal["log", "logit", "identity", "inverse"] = "log"
    alpha: float = Field(default=0.0, ge=0.0)
    l1_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    #: FR-112/FR-182. `"fixed"` fits once at `alpha`; `"cv"` scans `cv.alphas`
    #: and selects the alpha with the lowest mean cross-validated deviance instead.
    select_by: Literal["fixed", "cv"] = "fixed"
    #: Set iff `select_by == "cv"` (checked below); `None` under `"fixed"` selection.
    cv: GlmCvSpec | None = None
    # FR-114: set to estimate the Tweedie power by profile likelihood over this grid.
    tweedie: TweediePowerSpec | None = None
    max_iter: int = Field(default=200, ge=1)
    tolerance: float = Field(default=1e-8, gt=0.0)
    #: FR-137 — the Model whose predictions this GLM approximates. `None` for every
    #: model fitted on an observed response, which is every model but a surrogate.
    approximates_model_id: UUID | None = None
    #: FR-169 — the same pin's `slug@version` address, set iff the id is set
    #: (checked below). The id is what the lookup uses; this block is what a human reads.
    approximates_model: ApproximatedModel | None = None

    @property
    def uncertainty_basis(self) -> UncertaintyBasis:
        """What a fit of this spec can say about its own uncertainty (FR-197).

        **The single derivation, and it is derived rather than stored on purpose.** `alpha`
        is already in the spec, the spec is pinned to the fit by `spec_hash`, and both are
        immutable — so a copy on the fit result could only ever agree or be wrong, and
        `CLAUDE.md` §2's rule about a shape defined twice applies to a fact as much as to a
        field.

        Read from `alpha` rather than from `glum`'s warning text: the fit swallows that
        warning inside `catch_warnings`, and a library's prose is not a mechanism — it can
        be reworded in a patch release without anything failing.
        """
        # FR-112/FR-182 interaction, noted rather than silently resolved (this
        # plan's header carries the reasoning): under `select_by == "cv"`, `alpha` is
        # pinned to 0.0 by `_cv_selection_declares_its_cv_spec_and_nothing_else_does`
        # because the effective penalty comes from `cv.alphas` instead — so `alpha` alone
        # cannot answer this question for a CV fit. Treated as penalised unconditionally:
        # the elastic-net grid FR-112 scans is a path that starts at zero and moves
        # away from it, so a fit that lands back on exactly zero is the rare point on the
        # path rather than the typical one, and the cost of the cautious label there is a
        # display caveat, not a wrong number.
        return (
            UncertaintyBasis.UNPENALISED_INFORMATION_MATRIX
            if self.alpha > 0.0 or self.select_by == "cv"
            else UncertaintyBasis.INFORMATION_MATRIX
        )

    @model_validator(mode="after")
    def _a_tweedie_power_lies_between_the_two_families_it_spans(self) -> GlmSpec:
        """`CLAUDE.md` §7: burning cost is Tweedie with 1 < p < 2.

        Outside that it is a different family — Poisson at 1, Gamma at 2 — not a
        differently-tuned one. Checked here rather than at fit time because it is a fact
        about the specification, and a spec that cannot be fitted should not be storable.
        """
        if self.family == "tweedie":
            power = float(self.family_params.get("power", 1.5))
            if not 1.0 < power < 2.0:
                raise InputFreeError(
                    "a tweedie power must lie inside (1, 2). At 1 it is Poisson and at 2 it is "
                    "Gamma; between them it is the compound-Poisson-Gamma that burning cost needs."
                )
        return self

    @model_validator(mode="after")
    def _a_negative_binomial_declares_its_theta_and_no_other_family_does(self) -> GlmSpec:
        """FR-110 (PL-1856 DP-T): θ is declared, never defaulted.

        θ is R/MASS `glm.nb`'s (variance μ + μ²/θ); the engine converts it to glum's
        reciprocal at one boundary. glum's own default of 1.0 is a modelling judgement with
        no neutral value, so it is never adopted by omission. A θ on any other family is
        refused because a declared parameter that is silently ignored is the FR-127 class.
        """
        theta = self.family_params.get("theta")
        if self.family == "negative_binomial":
            if theta is None or not (0.0 < theta < float("inf")):
                raise InputFreeError(
                    "a negative_binomial model must declare family_params['theta'] > 0 "
                    "(R/MASS glm.nb form, variance mu + mu**2/theta); no default is supplied "
                    "because over-dispersion has no neutral value."
                )
        elif theta is not None:
            raise InputFreeError(
                "family_params['theta'] belongs to negative_binomial; any other family "
                "has no theta, and a declared parameter that is ignored is refused."
            )
        return self

    @model_validator(mode="after")
    def _frequency_declares_its_exposure(self) -> GlmSpec:
        """FR-111: a Poisson frequency model without an offset is a rate model that
        thinks it is a count model.

        Refused at the type rather than warned about downstream: the coefficients of a
        frequency GLM fitted without `log(exposure)` are wrong in a way that looks
        perfectly reasonable on the screen.
        """
        if self.family == "poisson" and self.offset.kind == "none":
            raise InputFreeError(
                "a Poisson model must declare an offset (FR-111: frequency → Poisson, "
                "log link, offset = log(exposure)). Fitting counts without exposure "
                "silently models 'claims per policy-record' instead of 'claims per year'."
            )
        return self

    @model_validator(mode="after")
    def _a_surrogate_says_so_in_both_places(self) -> GlmSpec:
        """FR-141: `approximates_model_id` is set iff the response is the surrogate
        column.

        Both directions, because each half alone is a different defect. A spec naming a
        source model over an observed response column is a model fitted on claims that
        every reader takes for a surrogate; one fitted on the surrogate column with no
        source named is a model of a prediction nobody can identify — and its diagnostics
        are then an A/E against an unnamed target, which is what FR-137(iii) exists to
        prevent.
        """
        surrogate_column = self.response_column == SURROGATE_RESPONSE_COLUMN
        if surrogate_column and self.approximates_model_id is None:
            raise InputFreeError(
                f"response_column is {SURROGATE_RESPONSE_COLUMN!r} and no "
                "approximates_model_id names the model it approximates (FR-141). "
                "A model of a prediction must say whose prediction it is."
            )
        if self.approximates_model_id is not None and not surrogate_column:
            raise InputFreeError(
                f"approximates_model_id is set, so response_column must be "
                f"{SURROGATE_RESPONSE_COLUMN!r} (FR-141). A surrogate is fitted to another model's"
                f" predictions; a spec fitted to an observed column is a model in its own right."
            )
        return self

    @model_validator(mode="after")
    def _the_companion_is_set_iff_the_id_is(self) -> GlmSpec:
        """FR-169: `approximates_model` is set iff `approximates_model_id` is set.

        The two name the same model in different registers, so a spec carrying one without
        the other is a fact stated once and assertable twice. Each half alone is a
        different defect: a companion without an id addresses a model nothing pins, and an
        id without a companion sends a reviewer back to resolving one id to get the
        version.
        """
        if (self.approximates_model is None) != (self.approximates_model_id is None):
            raise InputFreeError(
                "approximates_model and approximates_model_id must be set together "
                "(FR-169): the id is the lookup key and the block is its "
                "slug@version address, and a surrogate's spec carries both or neither."
            )
        return self

    @model_validator(mode="after")
    def _cv_selection_declares_its_cv_spec_and_nothing_else_does(self) -> GlmSpec:
        """FR-112/FR-182: `select_by`, `cv` and `alpha` must agree.

        `alpha` is refused non-zero under `select_by="cv"` on purpose: the effective
        penalty comes from `cv.alphas` instead, and a spec carrying both a fixed `alpha`
        and a scanned path has two answers to "how penalised is this fit" — one from a
        field nobody reads under CV selection, which is worse than an empty one.
        """
        if self.select_by == "cv":
            if self.cv is None:
                raise InputFreeError(
                    "select_by='cv' but cv is not set (FR-112/FR-182). "
                    "Cross-validation needs a path to scan and a fold strategy to scan "
                    "it with."
                )
            if self.alpha != 0.0:
                raise InputFreeError(
                    "select_by='cv' but alpha is non-zero. The effective penalty comes "
                    "from cv.alphas under CV selection; a fixed alpha here would be a "
                    "second, unread answer to how penalised this fit is."
                )
        elif self.cv is not None:
            raise InputFreeError(
                "cv is set but select_by='fixed'. A scanned path with nothing selecting "
                "from it describes a fit that was never asked to run it."
            )
        return self

    @model_validator(mode="after")
    def _tweedie_estimation_declares_a_tweedie_family_and_no_fixed_power(self) -> GlmSpec:
        """FR-114: the estimation block, the family and the fixed power must agree.

        Each direction is a different defect. Estimation on a non-Tweedie family is a
        grid nobody will scan; a fixed power in `family_params` beside the grid is a
        second, unread answer to what p is; and estimation under `select_by == "cv"`
        would need the profile recomputed at every scanned alpha, since the profile is
        penalty-dependent — the pair is refused by name rather than silently estimated
        against one of them (FR-207 staging).
        """
        if self.tweedie is None:
            return self
        if self.family != "tweedie":
            raise InputFreeError(
                "tweedie estimation is set, so family must be 'tweedie' (FR-114): the grid "
                "estimates the Tweedie power, and a non-Tweedie family has no power to estimate."
            )
        if "power" in self.family_params:
            raise InputFreeError(
                "family_params carries a fixed power beside a profile-likelihood grid "
                "(FR-114): a fixed p beside an estimated p is two answers to what "
                "p is — remove the fixed power or drop the estimation block."
            )
        if self.select_by == "cv":
            raise InputFreeError(
                "select_by='cv' and tweedie estimation are refused together (FR-114): "
                "the profile likelihood is penalty-dependent, so a p estimated at one "
                "alpha describes a fit at that alpha only — supporting both would mean "
                "rescanning the grid at every scanned alpha."
            )
        return self


class GbmFunctionRef(BaseModel):
    """A builtin objective or eval metric by name, or an approved artifact by reference.

    One shape for both because FR-120 and FR-154 declare the same choice twice —
    a builtin the backend already implements, or a Custom Objective / Custom Metric that
    carries its own approval status (R4). Two classes with identical fields would be a
    shape defined twice.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["builtin", "custom"]
    #: FR-120's insurance objectives: `count:poisson`, `reg:gamma`, `reg:tweedie`,
    #: `binary:logistic`. Not an enum — the eval-metric vocabulary is the backend's and
    #: differs between them, and a closed set here would refuse a metric XGBoost supports.
    name: str | None = None
    #: `custom_objective:<slug>@<version>` / `custom_metric:<slug>@<version>`.
    ref: str | None = None

    @model_validator(mode="after")
    def _the_kind_decides_which_field_is_meaningful(self) -> GbmFunctionRef:
        if self.kind == "builtin":
            if not self.name:
                raise InputFreeError("a builtin objective or metric needs a name")
            if self.ref:
                raise InputFreeError(
                    "a builtin objective or metric carries a ref as well as a name. The "
                    "fit path would have to choose, and two runs could choose differently."
                )
        else:
            if not self.ref:
                raise InputFreeError("a custom objective or metric needs a ref")
            if self.name:
                raise InputFreeError("a custom objective or metric carries a name as well as a ref")
        return self


class EarlyStopping(BaseModel):
    """When to stop boosting, and against what (FR-124).

    **There is no `train` value**, and that is the requirement rather than an oversight:
    a stopping rule read off the data being fitted stops when the model has finished
    memorising. Refusing it by construction means no validator can be relaxed into
    allowing it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    on: Literal["holdout", "cv"]
    metric: str
    rounds: int = Field(ge=1)
    #: Required for `on='cv'`; meaningless otherwise.
    cv_folds: int | None = Field(default=None, ge=2)

    @model_validator(mode="after")
    def _cross_validation_declares_its_folds(self) -> EarlyStopping:
        if self.on == "cv" and self.cv_folds is None:
            raise InputFreeError("early stopping on cv requires cv_folds")
        if self.on == "holdout" and self.cv_folds is not None:
            raise InputFreeError("early stopping on a holdout does not take cv_folds")
        return self


class IntervalFor(BaseModel):
    """This model is one side of another model's prediction interval (FR-199).

    **On the spec, so it joins `spec_hash`** (FR-200). FR-137 set the precedent
    for a Model that exists relative to another Model — `approximates_model_id` on the
    approximating Model's spec — and the reason is the same one: the pairing is part of
    what this model *is*. Two bounds identical but for the central model they bound would
    otherwise share a digest, and FR-204 would hand the second caller the first
    caller's model: an interval around a model nobody fitted, rendering identically to a
    correct one.

    The central model is named by **id and version**. The id is what the lookup uses; the
    version is what a human reads in a review, where `motor-ad-frequency@7` is recognisable
    and a UUID is not — the same argument `Prediction` carries for holding both.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id: UUID
    model_version: int = Field(ge=1)
    #: The quantile this bound estimates. Exclusive at both ends: at `alpha = 0` the pinball
    #: loss has zero gradient wherever the residual is positive, so the fit converges on
    #: nothing and returns a bound that cannot be told from a broken one.
    alpha: float = Field(gt=0.0, lt=1.0)

    @model_validator(mode="after")
    def _the_median_is_not_a_side(self) -> IntervalFor:
        """`alpha = 0.5` is a central estimate, and an interval has no central side.

        FR-200(iv) allocates one bound per side and finds them by comparing `alpha`
        with 0.5. A median bound belongs to neither set, so admitting it would make "the
        lower bound of this model" a question with no answer at exactly the point the
        prediction path asks it.
        """
        if self.alpha == 0.5:
            raise InputFreeError(
                "alpha=0.5 is the median, not a bound. A paired interval has a lower side "
                "(alpha < 0.5) and an upper side (alpha > 0.5), and the median is neither."
            )
        return self


class GbmSpec(ModelSpecCommon):
    """`02` §4.4's common block plus the gradient-boosting arm (FR-119).

    **One contract, two backends.** `model_type` is the backend — §4.4 also gave this arm a
    `backend` field carrying the same two strings, and two fields holding one fact can
    disagree with nothing downstream able to say which to believe. Backend-specific tuning
    lives in `backend_params`, which is what keeps the contract from forking.

    **The offset is declared once.** §4.4 also gave this arm a `base_margin` block of the
    same shape as the common `offset`. FR-121 says the platform *constructs*
    `base_margin` from the declared offset, so a second declaration is a second source of
    truth for the one number the fit silently depends on. What was actually constructed is
    recorded on the fit result, where FR-126 can assert it at load time.

    Both corrections are recorded in `02` §4.4, dated 2026-08-17.
    """

    model_type: Literal["xgboost", "lightgbm"]
    objective: GbmFunctionRef
    #: FR-121's escape hatch. A frequency objective with no offset is refused unless
    #: this says why — a sentence a reviewer reads, rather than an omission nobody sees.
    offset_acknowledgement: str | None = None
    #: FR-122. `derived_from_factors` reads each Factor's monotonic direction; the
    #: vector that results is persisted on the fit result, beside the feature order.
    monotone_constraints: Literal["derived_from_factors", "none"] = "derived_from_factors"
    #: FR-123: interaction is permitted *within* each declared group and nowhere else.
    interaction_constraints: tuple[tuple[str, ...], ...] = ()
    #: §4.4's common tuning knobs — `max_depth`, `eta`, `subsample`, `num_boost_round` and
    #: the rest. A dict rather than fields because the two backends spell several of them
    #: differently and a fixed set would refuse a legitimate one.
    #:
    #: `int | float`, **not `float`**: declared as `float` this coerced `max_depth: 5` to
    #: `5.0`, and both libraries reject a float where they want an integer — XGBoost with
    #: "Invalid Parameter format for max_depth expect int but value='3.0'", LightGBM with
    #: its own wording. A contract that silently retypes a caller's integer is a contract
    #: that fails at the backend, one layer past where the mistake was made.
    hyperparameters: dict[str, int | float] = Field(default_factory=dict)
    early_stopping: EarlyStopping | None = None
    #: FR-131, and **no default**: a default would be the silence the requirement
    #: exists to refuse. `native` uses the backend's categorical support; `factor_encoding`
    #: takes the mapping from the Factor's grouping.
    categorical_handling: Literal["native", "factor_encoding"]
    eval_metrics: tuple[GbmFunctionRef, ...] = ()
    #: The backend-specific escape hatch (`tree_method`, `boosting_type`, …), namespaced so
    #: FR-119's single contract does not fork into two.
    backend_params: dict[str, Any] = Field(default_factory=dict)
    #: FR-199/200. Set only on a model that *is* a bound; `None` on every other GBM,
    #: which is almost all of them. In the spec rather than beside it because it changes
    #: the model's identity — see `IntervalFor`.
    interval_for: IntervalFor | None = None

    @model_validator(mode="after")
    def _a_frequency_gbm_declares_its_exposure(self) -> GbmSpec:
        """FR-121, and the GBM half of what `GlmSpec` refuses for the same reason.

        Exposure rides in `base_margin`/`init_score` as `log(exposure)`. Passed as a
        feature it is a variable the trees may split on; passed as a weight under a count
        objective it changes the loss rather than the mean. Both fit, neither errors, and
        the model has learned claims-per-record.
        """
        counting = self.objective.kind == "builtin" and (
            self.objective.name or ""
        ).startswith(("count:", "reg:tweedie"))
        if counting and self.offset.kind == "none" and not self.offset_acknowledgement:
            raise InputFreeError(
                "a counting objective needs an offset (FR-121). Set offset to log(exposure), or "
                "say in offset_acknowledgement why this data needs none."
            )
        return self

    @model_validator(mode="after")
    def _a_gbm_offset_from_another_model_is_refused(self) -> GbmSpec:
        #: Declared-and-refused rather than omitted (FR-207): the enum arm stays so
        #: the refusal is by name, and the 2026-08-21 FR-116 amendment records that
        #: the first slice builds offsets-from-model for GLM specs only.
        if self.offset.kind == "model":
            raise InputFreeError(
                "offset kind 'model' is built for GLM specs only (FR-116, "
                "2026-08-21); a GBM spec must name a column offset instead"
            )
        return self

    @model_validator(mode="after")
    def _an_interaction_group_names_at_least_two_features(self) -> GbmSpec:
        """A group of one permits nothing and forbids nothing (FR-123).

        Written by hand it is almost always a truncated list; read back it looks
        deliberate.
        """
        for group in self.interaction_constraints:
            if len(group) < 2:
                raise InputFreeError(
                    "an interaction group must name at least two features. A group of one "
                    "constrains nothing, and reads as though it did."
                )
        return self

    @model_validator(mode="after")
    def _early_stopping_on_a_holdout_needs_one(self) -> GbmSpec:
        """FR-124: early stopping requires a *declared* holdout or CV scheme.

        `split_ref` is where the holdout is declared (`01` FR-76). Stopping "on the
        holdout" with no split named would fall back to the training set, which is the one
        thing the requirement forbids.
        """
        if self.early_stopping and self.early_stopping.on == "holdout" and self.split_ref is None:
            raise InputFreeError(
                "early stopping on a holdout requires split_ref (FR-124). Without a "
                "declared split there is no holdout, and the stopping metric would be read "
                "off the training rows."
            )
        return self


class EbmSpec(ModelSpecCommon):
    """`02` §4.4's EBM arm (FR-140): additive lookups, transparent by construction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_type: Literal["ebm"] = "ebm"
    #: The only objectives `interpret`'s regressor exposes, both with an identity link.
    #: §7's families (poisson, gamma, tweedie, ...) and binomial `log_loss` are refused
    #: by name here, under FR-207's staging rule (dated note in `02` §4.4).
    objective: Literal["rmse", "mae"] = "rmse"
    #: 0 = univariate terms only; 1 = all pairs. 2 (triples) is declared-and-unbuilt:
    #: a triple grid grows cubically and the JSONB envelope below cannot bound it
    #: (dated note in `02` §4.4, FR-207).
    interactions: int = Field(default=0, ge=0, le=1)
    #: `interpret` requires a power of two; the bounds are the library's own. Kept
    #: small by default: the fit result is JSONB, and 1024² cells per pair would be
    #: ~8 MB — see `_the_interaction_grid_stays_in_the_jsonb_envelope`.
    max_bins: int = Field(default=64, ge=16, le=32768)
    #: `interpret`'s own default; early stopping runs inside the library.
    max_rounds: int = Field(default=50000, ge=1)
    #: Direction per factor slug: -1 decreasing, 0 none, 1 increasing. Partial dicts are
    #: allowed here — factors resolve at fit time — and coverage is checked there
    #: (`EBM_MONOTONE_CONSTRAINT_INCOMPLETE`).
    monotone_constraints: dict[str, int] | None = None

    @field_validator("max_bins")
    @classmethod
    def _max_bins_is_a_power_of_two(cls, value: int) -> int:
        if value.bit_count() != 1:
            raise InputFreeError(
                "max_bins must be a power of two: `interpret` binning works on a dyadic grid, and "
                "anything else is the library's own refusal translated to a spec problem (FR-140)."
            )
        return value

    @model_validator(mode="after")
    def _the_interaction_grid_stays_in_the_jsonb_envelope(self) -> EbmSpec:
        if self.interactions > 0 and self.max_bins > 256:
            raise InputFreeError(
                "interactions with this max_bins: a grid of that size is ~8 MB per pair inside the"
                " fit result's JSONB envelope. Cap max_bins at 256 with interactions, or use 0 "
                "(FR-140)."
            )
        return self

    @field_validator("monotone_constraints")
    @classmethod
    def _monotone_constraints_are_directions(
        cls, value: dict[str, int] | None
    ) -> dict[str, int] | None:
        if value is None:
            return None
        for direction in value.values():
            if direction not in (-1, 0, 1):
                raise InputFreeError(
                    "a monotone constraint's direction must be -1 (decreasing), 0 (none) or 1 "
                    "(increasing) (FR-122)."
                )
        return value

    @model_validator(mode="after")
    def _an_ebm_has_no_offset(self) -> EbmSpec:
        if self.offset.kind != "none":
            raise InputFreeError(
                "an EBM declares an offset kind, which is GLM-only (FR-140): an EBM's lookups are "
                "additive on the identity link and `interpret` has no offset path — declaring one "
                "and ignoring it would be a silent model change."
            )
        return self


class RelativityLevel(BaseModel):
    """One level of a categorical factor, as an actuary reads it (FR-113)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    level: str
    #: `None` where the link is not multiplicative. A relativity is `exp(β)` — meaningful
    #: under a log link and nothing under `logit` or `identity`, where the level's effect
    #: is additive on the link scale. Reporting 1.0 there said "no effect" for a factor
    #: spanning eighteen log-odds, which is worse than reporting nothing.
    relativity: float | None = None
    #: The coefficient itself, which every link has.
    estimate: float | None = None
    is_base: bool = False
    exposure: float | None = None


class Coefficient(BaseModel):
    """One fitted term, with the uncertainty `02` R5 requires of every estimate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    term: str
    estimate: float
    std_error: Annotated[float, Field(ge=0.0)]
    z: float
    p_value: Annotated[float, Field(ge=0.0, le=1.0)]
    ci_95: tuple[float, float]
    #: `exp(estimate)` for a log link — the number an actuary actually reads. Stored rather
    #: than derived in the UI so the model artifact and the screen cannot disagree.
    relativity: float | None = None

    @model_validator(mode="after")
    def _the_interval_contains_the_estimate(self) -> Coefficient:
        low, high = self.ci_95
        if not low <= self.estimate <= high:
            raise ValueError(
                f"{self.term}: estimate {self.estimate} lies outside its interval "
                f"[{low}, {high}] — an interval that excludes its own point estimate is a "
                "transcription error, not a result."
            )
        return self


class UnseenLevelReach(enum.StrEnum):
    """How a quote can reach a level the fit has no relativity for (FR-2143)."""

    NULL_VALUE = "null_value"
    BELOW_RANGE = "below_range"
    ABOVE_RANGE = "above_range"
    GROUPING_TARGET = "grouping_target"


class UnseenLevelGap(BaseModel):
    """One level a Factor can produce that the fit has no relativity for (FR-2143).

    A quote that reaches it is refused unless the Factor declares `map_to_base`. The cells of an
    `interaction` Factor are not listed here: `UnseenCellReport` carries them, with a count and at
    most `example_cap` named.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    level: str
    reached_by: tuple[UnseenLevelReach, ...] = Field(min_length=1)


class GroupingUnmapped(BaseModel):
    """The rows a fit's Grouping Factor did not map, and their exposure (FR-109).

    A row whose column value is not a source level of the Factor's Grouping is unmapped; a fit
    with every row unmapped is refused and one with some records them here. `exposure` is `None`
    when the fit has no exposure column to sum.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    grouping: str
    rows: int = Field(ge=1)
    exposure: DecimalStr | None = None


class UnseenCellState(enum.StrEnum):
    """What the fit-time report could say about one interaction term (FR-2143).

    Four states, because a report that says nothing where it did not look reads as "nothing found":
    `examined` (the count is exact and up to `example_cap` unfitted cells are named),
    `count_only` (exact count; too many producible cells to name any: *not enumerated*),
    `lower_bound` (an operand's levels are the data's and cannot be listed, so its levels are
    taken from the cross's own fitted cells: the count is a floor, "at least N pairings of levels
    the fit saw separately and never together", and levels the fit never saw at all are NOT
    counted; up to `example_cap` are named, none when there are too many), and `not_examined`
    (cannot be computed at all: a nested interaction, an artifact not supplied, a level holding
    the cell separator; there is no count).
    """

    EXAMINED = "examined"
    COUNT_ONLY = "count_only"
    LOWER_BOUND = "lower_bound"
    NOT_EXAMINED = "not_examined"


class UnseenCellReport(BaseModel):
    """One `interaction` term: the cells its operands can produce that the fit has no relativity
    for (FR-2143). `producible` and `unfitted` are `None` exactly when `state` is `not_examined`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    state: UnseenCellState
    producible: int | None = Field(default=None, ge=0)
    unfitted: int | None = Field(default=None, ge=0)
    #: At most `example_cap` unfitted cells, in sorted order, written as the fit writes a cell.
    examples: tuple[str, ...] = ()
    example_cap: int = Field(ge=0)


class GlmFitResult(BaseModel):
    """What a fit returns and the Model stores (ADR-705).

    Data, never a pickled estimator: `PICKLE_PERSISTENCE_REFUSED` is an error code this
    module owns, and a Model must be re-scorable by a process that never ran `glum`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_type: Literal["glm"] = "glm"
    converged: bool
    iterations: int = Field(ge=0)
    fit_seconds: float = Field(ge=0.0)
    coefficients: tuple[Coefficient, ...] = ()
    banding_warnings: tuple[BandingWarning, ...] = ()
    #: FR-127 items 3 and 4 (Work #1507, slice 3): under an `excess` treatment, the rows left
    #: out of the fit because their average claim is at or below the attachment (a severity
    #: fit), and the fitted rows whose claim count exceeds 1, whose layer is the layer of their
    #: average claim. `None` on every other fit and on every artifact written before 2026-12-04.
    rows_excluded_at_or_below_attachment: int | None = Field(default=None, ge=0)
    rows_with_multiple_claims: int | None = Field(default=None, ge=0)
    #: FR-127 items 2 and 3 (Work #1507, follow-up, 2026-12-04): under a `spliced` treatment, the
    #: rows left out of the lower part's fit because their average claim is above the splice
    #: point (the probability model's and the upper model's rows); under an `excess` treatment on
    #: a burning-cost response, the fitted rows whose response times exposure is further than 1e-6
    #: from an integer of minor units, rounded to one and counted here. `None` otherwise.
    rows_excluded_above_splice_point: int | None = Field(default=None, ge=0)
    non_integer_amount_rows: int | None = Field(default=None, ge=0)
    relativities: dict[str, tuple[RelativityLevel, ...]] = Field(default_factory=dict)
    #: The scale parameter φ. Estimated for Gamma, Gaussian, inverse-Gaussian and
    #: Tweedie; fixed at 1 for Poisson and binomial, where it is not a free parameter.
    #: `None` only if the estimator could not supply one.
    dispersion: float | None = None
    deviance: float | None = None
    rows: int = Field(default=0, ge=0)
    #: FR-194's covariance matrix `V`, content-addressed beside the booster it mirrors
    #: (FR-125). A blob rather than a field: it is `p x p` for `p` terms, so a model
    #: with 150 of them carries ~250 KB that every read of the Model row would otherwise
    #: pay for, and only the prediction path needs it. `pricing-core` computes the digest
    #: and hands back the bytes for the caller to store (ADR-703) — the same split
    #: `GbmFit` makes for the booster.
    #:
    #: **Optional, and the absence is meaningful.** Every Model fitted before this field
    #: existed has none, and FR-195 makes that a typed `covariance_not_stored` on the
    #: prediction rather than an interval quietly omitted.
    covariance_blob: BlobRef | None = None
    library_versions: dict[str, str] = Field(default_factory=dict)
    # FR-114: set when the spec requested profile-likelihood estimation — the
    # estimated power, its 95% profile-likelihood interval, and the persisted profile
    # log-likelihood curve. None under a fixed-power spec: estimation is opt-in.
    tweedie: TweediePowerFit | None = None
    #: What an offset-from-another-model fit was constructed against — the resolved,
    #: pinned ref (FR-116). `None` for every other offset kind.
    offset_model_ref: ModelRef | None = None
    #: FR-2143. Each banded Factor's `null_level` and each Grouping's target level that this fit has
    #: no relativity for. **Not** a plain categorical Factor's levels (the data's, which cannot be
    #: listed). **Optional, and the absence is meaningful:** `None` is "not recorded" (a Model
    #: fitted before the field existed), and `()` is "none among those", never "the fit saw every
    #: level". The two must never be read as one another.
    unseen_level_gaps: tuple[UnseenLevelGap, ...] | None = None
    #: FR-2143, the interaction terms: one report per `interaction` Factor. `None` is "not
    #: recorded", `()` is "this fit has no interaction term"; the same rule as above.
    unseen_cell_reports: tuple[UnseenCellReport, ...] | None = None
    #: FR-109. Each Grouping Factor whose column held values the Grouping does not map, with the
    #: rows and exposure. **Optional, and the absence is meaningful:** `None` is "not recorded" (a
    #: Model fitted before the field existed), `()` is "every row mapped".
    grouping_unmapped: tuple[GroupingUnmapped, ...] | None = None
    #: FR-115 as amended 2026-12-14 (ADR-2190): the OpenMP thread pool the fit ran at, 4 for
    #: every fit since that date. A fact about the fit, not the spec, so not in `spec_hash`.
    #: `None` is "not recorded" (a Model fitted before the field existed), and it is left out of
    #: every dump rather than written as `null`, so a result stored before the field keeps its
    #: bytes and every digest over them (ADR-2190 item 4; the form of `rating.py`'s `context`).
    openmp_threads: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None)

    @property
    def intercept(self) -> Coefficient | None:
        return next((c for c in self.coefficients if c.term == "intercept"), None)


class DroppedEvalMetric(BaseModel):
    """A declared eval metric the backend could not evaluate (FR-161, OQ-593).

    FR-159's objection is to a spec "reported to the caller as configured" when it
    was not. The cheapest honest answer here is neither to refuse an otherwise-valid fit
    nor to punish a portable spec for one backend's evaluation ordering, but to say so on
    the artifact — so a reader comparing two fits can see why one curve has a series the
    other lacks, instead of inferring a bug.

    `reason` is a closed set with one member because exactly one reason exists today. A
    free-text field would let the second be invented at a call site rather than declared
    in the contract the frontend generates from.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The declared metric's name, exactly as `eval_metrics` spelled it.
    name: str = Field(min_length=1)
    #: FR-160: LightGBM evaluates builtin metrics before `feval`'s, so a builtin
    #: declared alongside a custom stopping target would take position 0 and drive the
    #: stop. `params["metric"] = "None"` prevents that and drops the builtin with it.
    reason: Literal["builtin_evaluated_before_custom_stopping_metric"]


class GbmFitResult(BaseModel):
    """What a GBM fit returns and the Model stores (ADR-705, FR-125).

    The booster is a **content-addressed blob in the backend's own JSON or text format**,
    never a pickle — `booster_format` has no spelling for one, so the persistence layer's
    refusal is not the only thing between a Model and an artifact that executes on load.

    Everything needed to score is here beside it: feature order, dtype expectations,
    categorical encoding maps, the monotone constraint vector, the pinned library version,
    and — required, not optional — the `base_margin` construction. FR-126 is emphatic
    about the last one because omitting the offset at scoring time fails *silently* on both
    backends, and differently.

    The evaluation curve is **not** here. FR-174 names it a GBM-specific *diagnostic*
    and asks for train and holdout side by side, which is FR-183's shape; it lives on
    `GbmDiagnostics`, and `fit_gbm` returns it beside this artifact for the caller to place
    there. `best_iteration` stays, because scoring needs it and diagnostics are not loaded
    to score. (`diagnostics.schema.json` had it this way from Phase 0; this is the code
    agreeing with it rather than the schema being edited to match.)
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_type: Literal["xgboost", "lightgbm"]
    booster_blob: BlobRef
    #: ADR-705. `pickle` is not a refused value here — it is not a value.
    booster_format: Literal["xgboost_json", "lightgbm_text"]
    feature_order: tuple[str, ...]
    #: FR-125's dtype expectations, one per feature — checked against `feature_order`
    #: below, because a scoring frame built from a partial map is a frame with a column
    #: whose type nobody declared.
    feature_dtypes: dict[str, str] = Field(default_factory=dict)
    #: FR-131's encoding maps, per categorical feature.
    categorical_maps: dict[str, dict[str, int]] = Field(default_factory=dict)
    #: FR-122, positionally aligned with `feature_order`. Empty when the spec asked
    #: for none.
    monotone_constraints: tuple[int, ...] = ()
    #: FR-126. **Required**: the load-time assertion needs something to assert.
    base_margin: OffsetSpec
    #: Kept here and **not** in the diagnostics: `predict_gbm` needs it to score
    #: (`iteration_range` / `num_iteration`), and diagnostics are not loaded at scoring
    #: time. The evaluation *curve* went the other way — see `GbmDiagnostics`.
    best_iteration: int = Field(ge=0)
    #: The inverse link `predict_gbm` must apply to the raw score **itself**, or `None`
    #: when the booster's own `predict` already returns the mean.
    #:
    #: Not "the model's link" — the two are not the same claim, and recording the link
    #: would leave every reader to work out for themselves whether the library had already
    #: applied it. That question has three different answers here. XGBoost under a builtin
    #: objective transforms in `predict` (`None`); XGBoost under a custom objective knows
    #: no link at all and returns the margin; LightGBM is always asked for the raw score,
    #: because FR-129's offset can only be added on this side of it.
    #:
    #: Defaulted for the artifacts written before this field existed, whose LightGBM
    #: branch exponentiated unconditionally — see the dated note at `02` §4.3. The default
    #: reproduces exactly what those artifacts already score, and `fit_gbm` sets it
    #: explicitly on every path, so nothing fitted from here on relies on it.
    inverse_link: Literal["exp", "logistic"] | None = None
    rows: int = Field(default=0, ge=0)
    fit_seconds: float = Field(ge=0.0)
    library_versions: dict[str, str] = Field(default_factory=dict)
    #: FR-161. Empty on every fit that evaluated everything it was asked for, which
    #: is all of them but the LightGBM-stopping-on-a-custom-metric case, and on every
    #: artifact written before 2026-08-22.
    dropped_eval_metrics: tuple[DroppedEvalMetric, ...] = ()
    #: FR-100. One record per breached floor per band under `warn`; empty on every fit with
    #: no violation and on every artifact written before 2026-10-17.
    banding_warnings: tuple[BandingWarning, ...] = ()
    #: FR-127 items 3 and 4 (Work #1507, slice 3): under an `excess` treatment, the rows left
    #: out of the fit because their average claim is at or below the attachment (a severity
    #: fit), and the fitted rows whose claim count exceeds 1, whose layer is the layer of their
    #: average claim. `None` on every other fit and on every artifact written before 2026-12-04.
    rows_excluded_at_or_below_attachment: int | None = Field(default=None, ge=0)
    rows_with_multiple_claims: int | None = Field(default=None, ge=0)
    #: FR-127 items 2 and 3 (Work #1507, follow-up, 2026-12-04): under a `spliced` treatment, the
    #: rows left out of the lower part's fit because their average claim is above the splice
    #: point (the probability model's and the upper model's rows); under an `excess` treatment on
    #: a burning-cost response, the fitted rows whose response times exposure is further than 1e-6
    #: from an integer of minor units, rounded to one and counted here. `None` otherwise.
    rows_excluded_above_splice_point: int | None = Field(default=None, ge=0)
    non_integer_amount_rows: int | None = Field(default=None, ge=0)
    #: FR-109. Each Grouping Factor whose column held values the Grouping does not map, with the
    #: rows and exposure. **Optional, and the absence is meaningful:** `None` is "not recorded" (a
    #: Model fitted before the field existed), `()` is "every row mapped".
    grouping_unmapped: tuple[GroupingUnmapped, ...] | None = None
    #: FR-109, OQ-P4: the same count over the holdout frame, which is counted and never refused.
    holdout_grouping_unmapped: tuple[GroupingUnmapped, ...] | None = None

    @model_validator(mode="after")
    def _the_constraint_vector_is_aligned_with_the_feature_order(self) -> GbmFitResult:
        """FR-122: the vector is persisted *alongside* the feature order.

        Positional data whose length is unchecked is positional data that will one day be
        off by one — and a monotone constraint applied to the wrong column is a model that
        is monotone in the wrong thing, which reads as correct on every screen.
        """
        if self.monotone_constraints and len(self.monotone_constraints) != len(self.feature_order):
            raise InputFreeError(
                "monotone_constraints and feature_order must have the same length. The vector is "
                "positional; a mismatch silently constrains the wrong column."
            )
        return self

    @model_validator(mode="after")
    def _every_feature_declares_its_dtype(self) -> GbmFitResult:
        """FR-125's dtype expectations, checked rather than hoped for.

        A scoring frame assembled from a partial map has a column whose type nobody
        declared, and the backends differ in what they infer for it.
        """
        if self.feature_dtypes and set(self.feature_dtypes) != set(self.feature_order):
            missing = sorted(set(self.feature_order) - set(self.feature_dtypes))
            extra = sorted(set(self.feature_dtypes) - set(self.feature_order))
            raise ValueError(
                f"feature_dtypes does not cover feature_order (missing {missing}, "
                f"unexpected {extra})."
            )
        return self

    @model_validator(mode="after")
    def _a_dropped_metric_is_named_once(self) -> GbmFitResult:
        """FR-161: a repeated name is a producer bug, not two facts about the fit."""
        names = [dropped.name for dropped in self.dropped_eval_metrics]
        if len(names) != len(set(names)):
            raise ValueError(
                f"{sorted(names)} contains a duplicate; each dropped metric is named once"
            )
        return self


class EbmNumericBins(BaseModel):
    """A numeric feature's lookup bins: the cut array `interpret` fitted.

    `EbmFitResult` stores it verbatim from `bins_[f][0]` — length is not re-derived.
    The index of value `v` is `np.searchsorted(cuts, v, side="right") + 1`; slot 0 is
    the unused base slot. Slot layout (0.7.8, pinned): with `c` cuts the matching term
    carries `c + 3` slots — base (0), the `c + 1` populated bins, and one trailing
    missing-value slot — so `len(scores) == len(cuts) + 3`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["numeric"] = "numeric"
    cuts: tuple[float, ...] = Field(min_length=1)


class EbmCategoricalBins(BaseModel):
    """A categorical feature's lookup bins: the levels in their fitted order.

    The level at position `i` has index `i + 1` — the same relationship the fitted
    estimator's `bins_[f]` dict (level -> 1-based index) records, written through
    verbatim. Slot 0 is the unused base slot; the term carries `len(levels) + 2`
    slots — base, the levels, and one trailing missing-value slot.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["categorical"] = "categorical"
    levels: tuple[str, ...] = Field(min_length=1)


EbmFeatureBins = Annotated[EbmNumericBins | EbmCategoricalBins, Field(discriminator="kind")]


class EbmTerm(BaseModel):
    """One additive term: a univariate lookup or an interaction grid (FR-140)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Indices into `EbmFitResult.feature_order`; length 1 (univariate) or 2 (pair).
    term_features: tuple[int, ...]
    term_name: str = Field(min_length=1)
    #: One score per slot, written verbatim from `term_scores_`. For a univariate
    #: numeric term there are `len(cuts) + 3` slots (slot 0 unused, one trailing
    #: missing-value slot); for an interaction, a rectangular grid with one row per
    #: bin of the first feature.
    scores: tuple[float, ...] | tuple[tuple[float, ...], ...]
    standard_deviations: tuple[float, ...] | tuple[tuple[float, ...], ...]
    #: Zeros mark the unused base slot, the trailing missing-value slot and any empty
    #: bins — the real-bin filter both the blob export and the complexity count rely on.
    bin_weights: tuple[float, ...] | tuple[tuple[float, ...], ...]


class EbmFitResult(BaseModel):
    """What an EBM fit returns and the Model stores (ADR-705, FR-140).

    `02` §4.8: the fit result *is* the model. An EBM is its additive shape functions —
    scoring reproduces `intercept + Σ term scores` exactly, each term a lookup against
    its feature's bins — so this declarative artifact alone rescores the model by a
    process that never ran `interpret` (there is no booster blob and no serialised
    estimator to version).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_type: Literal["ebm"] = "ebm"
    #: The same closed set `EbmSpec.objective` carries; both objectives fit under an
    #: identity link.
    objective: Literal["rmse", "mae"]
    link: Literal["identity"] = "identity"
    intercept: float
    #: The order the features were handed to `interpret`. `bins` is positional against
    #: it and `EbmTerm.term_features` are indices into it — checked below, because a
    #: lookup indexed by a position nobody declared is a model that mis-scores
    #: silently.
    feature_order: tuple[str, ...]
    bins: tuple[EbmFeatureBins, ...]
    terms: tuple[EbmTerm, ...]
    best_iteration: int = Field(ge=0)
    rows: int = Field(default=0, ge=0)
    fit_seconds: float = Field(ge=0.0)
    library_versions: dict[str, str] = Field(default_factory=dict)
    #: FR-100; see `GbmFitResult.banding_warnings`.
    banding_warnings: tuple[BandingWarning, ...] = ()
    #: FR-127 items 3 and 4 (Work #1507, slice 3): under an `excess` treatment, the rows left
    #: out of the fit because their average claim is at or below the attachment (a severity
    #: fit), and the fitted rows whose claim count exceeds 1, whose layer is the layer of their
    #: average claim. `None` on every other fit and on every artifact written before 2026-12-04.
    rows_excluded_at_or_below_attachment: int | None = Field(default=None, ge=0)
    rows_with_multiple_claims: int | None = Field(default=None, ge=0)
    #: FR-127 items 2 and 3 (Work #1507, follow-up, 2026-12-04): under a `spliced` treatment, the
    #: rows left out of the lower part's fit because their average claim is above the splice
    #: point (the probability model's and the upper model's rows); under an `excess` treatment on
    #: a burning-cost response, the fitted rows whose response times exposure is further than 1e-6
    #: from an integer of minor units, rounded to one and counted here. `None` otherwise.
    rows_excluded_above_splice_point: int | None = Field(default=None, ge=0)
    non_integer_amount_rows: int | None = Field(default=None, ge=0)
    #: FR-109. Each Grouping Factor whose column held values the Grouping does not map, with the
    #: rows and exposure. **Optional, and the absence is meaningful:** `None` is "not recorded" (a
    #: Model fitted before the field existed), `()` is "every row mapped".
    grouping_unmapped: tuple[GroupingUnmapped, ...] | None = None

    @model_validator(mode="after")
    def _bins_align_with_the_feature_order(self) -> EbmFitResult:
        """`bins` and `feature_order` are positional: a scoring frame reads bin `i` of
        feature `i`, so a list one short of the order is a model scored on the wrong
        feature's cuts.

        Positional data whose length is unchecked is a silent mis-scoring — the same
        reasoning as `GbmFitResult`'s constraint-vector check.
        """
        if len(self.bins) != len(self.feature_order):
            raise InputFreeError(
                "bins and feature_order must have the same length. The bins are positional; a "
                "mismatch silently reads the wrong feature's cuts at scoring time."
            )
        return self

    @model_validator(mode="after")
    def _every_term_names_existing_features(self) -> EbmFitResult:
        """A term's `term_features` are indices into `feature_order` — 1 for a
        univariate lookup, 2 for a pair. An index beyond the order, or a term with
        any other count of features, is a lookup that can never be scored (triples are
        declared-and-unbuilt, FR-140).
        """
        for term in self.terms:
            if not 1 <= len(term.term_features) <= 2:
                raise ValueError(
                    f"term {term.term_name!r} names {len(term.term_features)} "
                    "features; only univariate terms (1) and pairs (2) exist "
                    "(FR-140)."
                )
            for index in term.term_features:
                if not 0 <= index < len(self.feature_order):
                    raise ValueError(
                        f"term {term.term_name!r} names feature index {index}, but "
                        f"feature_order has {len(self.feature_order)} features — a "
                        "term naming a feature nobody declared is a lookup that can "
                        "never be scored."
                    )
        return self

    @model_validator(mode="after")
    def _the_lookup_shapes_match_the_bins(self) -> EbmFitResult:
        """`interpret`'s pinned 0.7.8 slot layout, checked rather than re-derived.

        The 2026-08-21 spike's structure note is the formula source: 61 cuts → 64
        slots, 62 nonzero weights — base (0), the `c + 1` populated bins, and one
        trailing missing-value slot. The fit writes the arrays **verbatim** from
        `term_scores_`, so a mismatch here is drift between what `interpret` produced
        and what was stored — and drift surfaces as a failing fit-side round-trip test
        rather than a silent re-shape that mis-scores every lookup downstream.
        """
        slots = tuple(
            len(bins.cuts) + 3 if isinstance(bins, EbmNumericBins) else len(bins.levels) + 2
            for bins in self.bins
        )
        for term in self.terms:
            n_scores = len(term.scores)
            n_stds = len(term.standard_deviations)
            n_weights = len(term.bin_weights)
            if n_scores != n_stds or n_scores != n_weights:
                raise ValueError(
                    f"term {term.term_name!r}: scores, standard_deviations and "
                    f"bin_weights have lengths {n_scores}, {n_stds} and {n_weights} "
                    "— the three arrays cover the same slots and must agree in "
                    "length."
                )
            expected = (slots[term.term_features[0]], slots[term.term_features[-1]])
            if len(term.term_features) == 1:
                if n_scores != expected[0]:
                    raise ValueError(
                        f"term {term.term_name!r} carries {n_scores} scores but its "
                        f"feature's bins demand {expected[0]} slots — the pinned "
                        "0.7.8 layout is base + populated bins + one trailing "
                        "missing-value slot, and the fit writes the arrays verbatim."
                    )
            else:
                # A pair: a rectangular grid, one row per bin of the first feature.
                if term.scores and not isinstance(term.scores[0], tuple):
                    raise ValueError(
                        f"term {term.term_name!r} names a pair, so its scores must "
                        "be a rectangular grid — one row per bin of the first "
                        "feature — not a flat array."
                    )
                grid = cast(tuple[tuple[float, ...], ...], term.scores)
                if len(grid) != expected[0]:
                    raise ValueError(
                        f"term {term.term_name!r}: the grid has {len(grid)} rows but "
                        f"the first feature's bins demand {expected[0]}."
                    )
                ragged = next((row for row in grid if len(row) != expected[1]), None)
                if ragged is not None:
                    raise ValueError(
                        f"term {term.term_name!r}: the grid is not rectangular — a "
                        f"row has {len(ragged)} columns where the second feature's "
                        f"bins demand {expected[1]}."
                    )
        return self

    @model_validator(mode="after")
    def _the_base_slot_is_never_a_real_bin(self) -> EbmFitResult:
        """Slot 0 is the unused base slot, never a real bin.

        A nonzero weight on it would make the complexity count lie about the real
        bins: the count reads `bin_weights`, and the base slot is not a bin.
        """
        for term in self.terms:
            base_weight = term.bin_weights[0]
            if isinstance(base_weight, tuple):
                base_weight = base_weight[0] if base_weight else 0.0
            if base_weight != 0.0:
                raise ValueError(
                    f"term {term.term_name!r} has bin_weight {base_weight} on slot 0, "
                    "the unused base slot. A nonzero weight on the unused slot would "
                    "make the complexity count lie about the real bins."
                )
        return self


#: The response column of a GLM fitted to another model's predictions (FR-133).
#:
#: A reserved name rather than a caller's choice: FR-141 keys the surrogate invariant
#: on it, and a dataset column that happened to be called this would make a model fitted on
#: observed data indistinguishable from a surrogate. The dunder spelling is what keeps that
#: collision implausible rather than merely unlikely.
SURROGATE_RESPONSE_COLUMN: Final = "__gbm_prediction__"

#: `02` §4.4's tagged union, as a union rather than as a promise. Until this existed the
#: tag was present and `GlmSpec.model_validate` was the only reader, so a GBM payload
#: failed on a literal mismatch rather than on anything a caller could act on.
ModelSpec = Annotated[GlmSpec | GbmSpec | EbmSpec, Field(discriminator="model_type")]
MODEL_SPEC_ADAPTER: Final[TypeAdapter[ModelSpec]] = TypeAdapter(ModelSpec)

#: The same union over what a fit returns. Both are discriminated on `model_type`, and
#: `Model` checks that the two agree — see `_the_fit_matches_the_specification`.
FitResult = Annotated[
    GlmFitResult | GbmFitResult | EbmFitResult, Field(discriminator="model_type")
]
FIT_RESULT_ADAPTER: Final[TypeAdapter[FitResult]] = TypeAdapter(FitResult)


class ModelStatus(enum.StrEnum):
    DRAFT = "draft"
    FITTED = "fitted"
    REVIEW = "review"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"


class ModelFlag(enum.StrEnum):
    """Conditions raised elsewhere that gate this model's approval (`06` FR-359).

    Named rather than free strings because two surfaces branch on them — `02` FR-205's
    block on `approved`, and the approvals inbox — and a flag spelled two ways is a gate
    that holds on one screen and not the other.
    """

    DATASET_INVALIDATED = "dataset_invalidated"
    #: `02` R4, `06` FR-359: the model's custom objective is not `approved`.
    CUSTOM_OBJECTIVE_NOT_APPROVED = "custom_objective_not_approved"


#: FR-202's lifecycle, as data rather than as conditionals spread over a service.
#: `01`'s `VALID_DATASET_TRANSITIONS` set the pattern; the reasons here are the model's own.
#:
#: Three edges are worth reading twice:
#:
#: * **`draft → review` does not exist.** FR-202 makes diagnostics the condition of
#:   `fitted` and `fitted` the condition of `review`, so a model reaching an approver
#:   without coefficients is not a state to refuse later — it is a state with no edge into
#:   it.
#: * **`review → fitted`, never `review → draft`.** `06` FR-355 returns a
#:   `changes_requested` artifact to `draft`; for a Model that would claim the numbers had
#:   been withdrawn, which R2 makes impossible. The pre-submission state of a Model is
#:   `fitted`. Amended in `06` FR-355, 2026-08-17, rather than diverged from silently.
#: * **`approved → archived` does not exist.** An approved model is a Rating Version's
#:   referent; archiving it would remove the referent while naming no replacement.
#:   Supersession names one, which is why it is the only edge out.
VALID_MODEL_TRANSITIONS: Final[dict[ModelStatus, frozenset[ModelStatus]]] = {
    ModelStatus.DRAFT: frozenset({ModelStatus.FITTED, ModelStatus.ARCHIVED}),
    ModelStatus.FITTED: frozenset({ModelStatus.REVIEW, ModelStatus.ARCHIVED}),
    ModelStatus.REVIEW: frozenset({ModelStatus.APPROVED, ModelStatus.FITTED}),
    ModelStatus.APPROVED: frozenset({ModelStatus.SUPERSEDED}),
    ModelStatus.SUPERSEDED: frozenset({ModelStatus.ARCHIVED}),
    ModelStatus.ARCHIVED: frozenset(),
}

#: `archived` is the only end state. A model returned from review is `fitted` again and can
#: be resubmitted, which is what makes FR-355's loop a loop.
TERMINAL_MODEL_STATUSES: Final[frozenset[ModelStatus]] = frozenset({ModelStatus.ARCHIVED})

#: The statuses that carry a fit result, and therefore the statuses a model can be **scored**
#: in — compared (FR-186), priced into a peril structure (FR-188) or backtested
#: (FR-187). A `draft` has not been fitted, and an `archived` one may never have been
#: (`02` §4.8's CHECK exempts both), so neither can score anything.
#:
#: Here rather than in the three services that ask the question. Two private copies of this
#: set already existed — in the comparison and peril-structure services — and the backtest
#: was about to be the third; `CLAUDE.md` §2 makes `model-schema` the one place a shape
#: shared across boundaries is written, for the reason a third copy makes obvious.
SCOREABLE_MODEL_STATUSES: Final[frozenset[ModelStatus]] = frozenset(
    {
        ModelStatus.FITTED,
        ModelStatus.REVIEW,
        ModelStatus.APPROVED,
        ModelStatus.SUPERSEDED,
    }
)


class Model(BaseModel):
    """A fitted model for one peril and response (`02` §4.8).

    Immutable once fitted (R2). Refitting produces a **new version** with
    `parent_model_id` set; there is no operation that edits a coefficient, which is what
    makes a Rating Version's reference to a model version mean something.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    model_family_slug: str
    version: int = Field(ge=1)
    status: ModelStatus = ModelStatus.DRAFT
    spec: ModelSpec
    spec_hash: str
    fit_result: FitResult | None = None
    #: `02` §4.8. Unmeetable during the spine — diagnostics did not exist — and enforced
    #: below now that they do. OQ-582 cited this field as its own example of a
    #: declared-but-dead contract field.
    diagnostics_id: UUID | None = None
    dataset_version_id: UUID
    parent_model_id: UUID | None = None
    change_reason: str | None = None
    #: FR-205's flags, **computed from the referents rather than stored**. A stored
    #: flag goes stale the moment `01` re-validates the dataset version, and the whole
    #: point of the flag is that it tracks the dataset rather than a snapshot of it.
    flags: tuple[ModelFlag, ...] = ()
    #: `02` §4.8. The open approval request, set when the model enters `review` and left in
    #: place afterwards: it is how a reader gets from an approved model to the decision and
    #: the comment behind it, which is the trail FR-356's pinning exists to leave.
    approval_request_id: UUID | None = None

    @property
    def uncertainty_basis(self) -> UncertaintyBasis | None:
        """What this model's standard errors and intervals are read off (FR-197).

        `None` for a GBM, where the question does not arise: FR-198 refuses an
        interval outright rather than qualifying one, so there is no matrix to describe.

        This is the reader for FR-113's half of OQ-586 — the coefficient table's
        `std_error` and `ci_95` come from the same `V` as FR-194's interval, so any
        surface that renders them states this beside them rather than deriving `alpha > 0`
        for itself. There is no such surface yet: regularisation has no UI, which
        FR-197 records with an owner rather than leaving to be discovered.
        """
        return self.spec.uncertainty_basis if isinstance(self.spec, GlmSpec) else None

    @model_validator(mode="after")
    def _a_fitted_model_has_a_fit(self) -> Model:
        """`02` §4.8's invariant, at the type.

        A model at `fitted` or beyond without a `fit_result` would be a version something
        could be referenced by, carrying no numbers — which is worse than absent, because
        it is discoverable.
        """
        beyond_draft = self.status not in {ModelStatus.DRAFT, ModelStatus.ARCHIVED}
        if beyond_draft and self.fit_result is None:
            raise ValueError(
                f"model {self.model_family_slug}@{self.version} is {self.status.value} "
                "with no fit result (`02` §4.8)."
            )
        return self

    @model_validator(mode="after")
    def _the_fit_matches_the_specification(self) -> Model:
        """Both unions are on one artifact, so the pairing has to be stated somewhere.

        A `GbmSpec` beside a `GlmFitResult` is a model whose coefficient table describes a
        booster nobody fitted — and the coefficient table is what a rating basis is read
        from. Neither discriminator can see the other, so nothing but this refuses it.
        """
        if self.fit_result is not None and self.fit_result.model_type != self.spec.model_type:
            raise ValueError(
                f"model_type disagrees: the spec says {self.spec.model_type!r} and the fit "
                f"result says {self.fit_result.model_type!r}."
            )
        return self

    @model_validator(mode="after")
    def _a_fitted_model_has_its_diagnostics(self) -> Model:
        """`02` §4.8's other invariant: `status ≥ fitted` ⟹ `diagnostics_id` set.

        The spine enforced `fitted ⟹ fit_result` and left this one unstated, because
        diagnostics did not exist to point at. It is the stronger of the two: coefficients
        say what the model *is*, diagnostics say whether it is any good, and FR-202
        makes the second the condition of leaving `draft`. A model that reached `review`
        with no diagnostics would be an approval request with no evidence.

        `archived` is excluded with `draft` for the same reason as above — it is a
        terminal state a model can be put into from anywhere, including from `draft`.
        """
        beyond_draft = self.status not in {ModelStatus.DRAFT, ModelStatus.ARCHIVED}
        if beyond_draft and self.diagnostics_id is None:
            raise ValueError(
                f"model {self.model_family_slug}@{self.version} is {self.status.value} "
                "with no diagnostics (`02` §4.8, FR-170). Diagnostics are computed at "
                "fit time and are what `fitted` means."
            )
        return self


class SpecProblemKind(enum.StrEnum):
    """Why a Model Spec cannot be fitted (`02` FR-153, FR-185).

    A closed set, because the frontend renders each differently and an open string would
    make that a guess about wording.
    """

    DATASET_NOT_VALIDATED = "dataset_not_validated"
    FACTOR_MISSING = "factor_missing"
    FACTOR_PROHIBITED = "factor_prohibited"
    FACTOR_UNRESOLVABLE = "factor_unresolvable"
    SPLIT_MISSING = "split_missing"
    SPLIT_INVALID = "split_invalid"
    RESPONSE_MISSING = "response_missing"
    OFFSET_MISSING = "offset_missing"
    #: FR-116's ref-resolution half: the offset's model ref names no model, an
    #: unfitted one, a non-GLM, or one whose link is not the new spec's.
    MODEL_OFFSET_UNRESOLVABLE = "model_offset_unresolvable"
    COMPLEXITY_LIMIT = "complexity_limit"
    #: FR-153's *objective applicability* half, live from the GBM slice. A GBM spec
    #: naming an objective outside FR-120's set, or a Custom Objective while none can
    #: exist, is unfittable — and `WF-698` D2 says the caller learns that before a Job is
    #: queued rather than from a job that fails three minutes in.
    OBJECTIVE_UNSUPPORTED = "objective_unsupported"


class SpecProblem(BaseModel):
    """One reason a spec was refused, in terms the caller can act on."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SpecProblemKind
    message: str
    #: What the problem is about — a factor slug, a column name, a setting key. Named
    #: rather than described: "a factor is prohibited" sends the reader hunting, and the
    #: form that pins the error to a field needs something to pin it to.
    subject: str | None = None


class SpecValidation(BaseModel):
    """The answer to "may this be fitted?", without fitting it (FR-153).

    Reported as a list rather than raised as the first failure. A spec builder that
    surfaced one error at a time would make a ten-factor spec a ten-round conversation,
    and `02` §5.3 asks for live validation as the form is edited.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    problems: tuple[SpecProblem, ...] = ()
    #: What the complexity gate measured, whether or not it fired — so a caller near a
    #: limit can see it coming rather than discovering it by crossing it.
    factor_count: int = Field(default=0, ge=0)
    estimated_parameter_count: int = Field(default=0, ge=0)
    exposure_per_parameter: float | None = None
    max_factor_count: int | None = None
    min_exposure_per_parameter: float | None = None

    @model_validator(mode="after")
    def _ok_means_no_problems(self) -> SpecValidation:
        """`ok` is derived, and must not be able to disagree with the list beside it.

        A payload saying `ok: true` with three problems is the kind of thing a screen
        renders as a green tick above a list of errors.
        """
        if self.ok and self.problems:
            raise ValueError(
                f"validation says ok with {len(self.problems)} problem(s): "
                f"{[p.kind.value for p in self.problems]}"
            )
        if not self.ok and not self.problems:
            raise InputFreeError("validation says not ok and names no problem")
        return self
