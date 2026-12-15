"""Model quality evidence (`02` §3.8, §4 — `diagnostics.schema.json`).

What this module owes its caller, in the spec's own terms:

* **FR-170** — diagnostics are computed **once, at fit time**, and read thereafter.
  Nothing here recomputes; the UI reads what the fit recorded. A number the screen derives
  is a number nobody can cite in an approval.
* **FR-183** — every metric is reported for train **and** holdout, side by side. That
  is enforced at the type: `UniversalDiagnostics` requires both partitions, so a
  diagnostic without its holdout counterpart cannot be constructed, let alone persisted.
  The spec calls a one-sided diagnostic a defect, and a defect that can be represented
  eventually is.
* **FR-184** — a metric carries its weighting scheme. `weighting` has **no default**:
  an exposure-weighted A/E and an unweighted one are different numbers, and guessing which
  was meant is precisely the mistake the requirement names.
* **FR-185** — complexity is a diagnostic, always recorded, and a gate only where a
  workspace sets one. The thresholds in force are stored *beside* the measurements, so a
  reader can see what the numbers were judged against rather than inferring today's
  settings onto a fit from six months ago.
"""

from __future__ import annotations

import enum
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from model_schema.input_free import InputFreeError
from model_schema.modelling import LossTreatment
from model_schema.money import DecimalStr

__all__ = [
    "AeCell",
    "CalibrationBin",
    "ComplexityDiagnostic",
    "CrossValidationDiagnostics",
    "CvFoldMetric",
    "CvPathPoint",
    "Diagnostics",
    "FactorFinerLevels",
    "FeatureImportance",
    "FinerLevelAe",
    "FinerLevelDiagnostics",
    "GbmDiagnostics",
    "GbmEvalPoint",
    "GlmDiagnostics",
    "LiftBin",
    "MonotonicityCheck",
    "MonotonicityOmission",
    "MonotonicityOmissionReason",
    "PartialDependence",
    "PartialDependenceOmission",
    "PartialDependenceOmissionReason",
    "PartialDependencePoint",
    "PartitionDiagnostics",
    "PermutationImportance",
    "PermutationOmission",
    "PermutationOmissionReason",
    "QuantileCrossing",
    "ResidualSummary",
    "TypeIIIOmission",
    "TypeIIIOmissionReason",
    "TypeIIITest",
    "UniversalDiagnostics",
    "Weighting",
]


class Weighting(enum.StrEnum):
    """How a metric was weighted (FR-184).

    `EXPOSURE` for frequency and burning cost, `CLAIM_COUNT` for severity, `COUNT` where
    the metric genuinely counts rows. The UI labels an unweighted metric on an
    exposure-weighted problem *as such* — which it can only do if the fit said which.
    """

    EXPOSURE = "exposure"
    COUNT = "count"
    CLAIM_COUNT = "claim_count"


class AeCell(BaseModel):
    """Actual versus expected for one level of one factor (FR-171).

    `ci_95` is on the **ratio**, not on the actual: an A/E of 1.19 whose interval excludes
    1.0 is a finding, and one whose interval spans it is noise. Without the interval the
    two render identically, which is how a thin cell becomes a rating decision.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    level: str
    actual: float
    expected: float
    ae: float
    ci_95: tuple[float, float] | None = None
    exposure_years: DecimalStr | None = None

    @model_validator(mode="after")
    def _the_interval_is_ordered(self) -> AeCell:
        if self.ci_95 is not None and self.ci_95[0] > self.ci_95[1]:
            raise ValueError(
                f"A/E interval for {self.factor}[{self.level}] is inverted: "
                f"{self.ci_95[0]} > {self.ci_95[1]}."
            )
        return self


class FinerLevelAe(BaseModel):
    """FR-171's actual versus expected at one level finer than a Factor's own grouping (FR-109).

    `name` is the level: the deepest grouping's `column` for the finest, then the slug of each
    grouping of the chain that produces a coarser one (decision #1908, option (B)). `cells` are
    the values the chain rebuilt, each an `AeCell` computed by the same arithmetic as
    `PartitionDiagnostics.ae_by_factor`.

    The rows the chain could not rebuild (the column absent, a null, or a value a grouping
    refuses under `error`) are one named row of their own, "not available", with their count,
    exposure, actual and expected, so the level's totals equal the partition's (the
    maintainer's ruling of 2026-11-17 on #1506). They are never dropped, and a level whose
    column is absent is that row and no cells, never an empty table.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    cells: tuple[AeCell, ...] = ()
    unavailable_rows: int = Field(ge=0)
    unavailable_exposure: DecimalStr
    unavailable_actual: float = Field(
        description=(
            "The not-available rows' weighted actual, the same quantity as AeCell.actual. A "
            "diagnostic figure, not a rating amount, so it is a float as AeCell's are; the money "
            "rule (integer minor units, or Decimal in the rating path) does not apply."
        )
    )
    unavailable_expected: float = Field(
        description=(
            "The not-available rows' weighted expected (the model's fitted mean), the same "
            "quantity as AeCell.expected. A diagnostic figure, not a rating amount, so a float."
        )
    )


class FactorFinerLevels(BaseModel):
    """The finer levels of one Factor on a chained grouping, finest first (FR-109).

    `factor` is the Factor's slug, as `AeCell.factor` names it; `grouping` is the slug of the
    grouping the Factor is fitted on, the level each of `levels` is finer than. Only a Factor
    whose grouping has a parent has an entry: a grouping with no parent has no finer level.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    grouping: str
    levels: tuple[FinerLevelAe, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _every_cell_is_this_factors(self) -> FactorFinerLevels:
        names = [level.name for level in self.levels]
        if len(set(names)) != len(names):
            raise InputFreeError("the finer levels of a Factor name a level more than once")
        strays = {cell.factor for level in self.levels for cell in level.cells} - {self.factor}
        if strays:
            raise InputFreeError(
                "the finer levels of a Factor carry another Factor's cells; each entry is one "
                "Factor's (FR-109)"
            )
        return self


class FinerLevelDiagnostics(BaseModel):
    """FR-109's finer-level A/E for train and holdout, side by side (FR-183).

    Each partition is over the rows and fitted means its `UniversalDiagnostics` partition's
    `ae_by_factor` reads, so it carries that partition's weighting (FR-184). One entry per
    Factor whose grouping has a parent; `()` on both means computed, and no Factor is chained.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    train: tuple[FactorFinerLevels, ...] = ()
    holdout: tuple[FactorFinerLevels, ...] = ()

    @model_validator(mode="after")
    def _both_partitions_report_the_same_levels(self) -> FinerLevelDiagnostics:
        """FR-183 for FR-109's finer level: the same Factors and the same levels on both
        partitions, so the two read side by side."""

        def shape(entries: tuple[FactorFinerLevels, ...]) -> list[tuple[str, list[str]]]:
            return [(entry.factor, [level.name for level in entry.levels]) for entry in entries]

        if shape(self.train) != shape(self.holdout):
            raise InputFreeError(
                "train and holdout must carry the finer-level actual versus expected for the "
                "same factors and levels (FR-109, FR-183)."
            )
        return self


class LiftBin(BaseModel):
    """One predicted-decile bin of a lift/gains curve (FR-171)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bin: int = Field(ge=1)
    rows: int = Field(ge=0)
    predicted: float
    actual: float
    exposure_years: DecimalStr | None = None


class CalibrationBin(BaseModel):
    """Predicted against observed within a predicted-decile bin (FR-171)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bin: int = Field(ge=1)
    rows: int = Field(ge=0)
    predicted: float
    actual: float


class ResidualSummary(BaseModel):
    """Distribution summary of the working residuals (FR-171)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mean: float
    std: float
    minimum: float
    maximum: float
    p01: float
    p99: float


class PartitionDiagnostics(BaseModel):
    """Every universal metric, for one partition (FR-171).

    At fit time one of these describes train and another describes holdout, and neither is
    meaningful without the other — which is why a *fit* only ever holds them together
    (`UniversalDiagnostics`).

    A backtest holds exactly one (`backtests.BacktestSummary`, FR-187), and that is not
    the same defect: its population was never split, so there is no counterpart to withhold,
    and what it is read against is the model's own fit-time holdout on a different artifact.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: No default — FR-184 makes this the metric's meaning, not its metadata.
    weighting: Weighting
    rows: int = Field(ge=0)
    #: How many rows FR-111's weight-0 exclusion removed from this partition before any
    #: metric below was computed (SL-1675, 2026-10-12), so the exclusion is never silent.
    #: `None` means the artifact predates the rule; `0` means the rule ran and removed
    #: nothing. Optional because a stored `Diagnostics` written before this field must still
    #: validate (`extra="forbid"` refuses unknown keys, not absent ones).
    rows_excluded_zero_weight: int | None = Field(default=None, ge=0)
    #: How many rows FR-111's severity-population rule removed because the response is
    #: unknown (null) under `response = claim_severity` (SL-1543, 2026-10-17). `None` means
    #: the artifact predates the rule or the fit is not a severity fit; `0` means the rule ran
    #: and removed nothing. A known amount that is not positive is refused, never counted here.
    rows_excluded_unknown_response: int | None = Field(default=None, ge=0)
    #: FR-127 items 3, 4 and 7 (Work #1507, slice 3). Under an `excess` treatment: the rows left
    #: out because their average claim is at or below the attachment (a severity fit), the
    #: measured rows whose claim count exceeds 1 (their layer is the layer of their average
    #: claim), and the treatment with its parameters, so that an approver sees which response
    #: these metrics read. `None` on every other fit and on every artifact written before
    #: 2026-12-04.
    rows_excluded_at_or_below_attachment: int | None = Field(default=None, ge=0)
    rows_with_multiple_claims: int | None = Field(default=None, ge=0)
    #: FR-127 items 2 and 3 (Work #1507, follow-up, 2026-12-04): under a `spliced` treatment, the
    #: rows left out of the lower part's fit because their average claim is above the splice
    #: point (the probability model's and the upper model's rows); under an `excess` treatment on
    #: a burning-cost response, the fitted rows whose response times exposure is further than 1e-6
    #: from an integer of minor units, rounded to one and counted here. `None` otherwise.
    rows_excluded_above_splice_point: int | None = Field(default=None, ge=0)
    non_integer_amount_rows: int | None = Field(default=None, ge=0)
    loss_treatment: LossTreatment | None = None
    #: FR-2143. How many rows were left out of this partition because a Factor that does not
    #: declare `map_to_base` carries a level (or cell) the fit has no relativity for, and the
    #: exposure of those rows (`exposure_excluded_unseen_level`). Such a row is refused at quote
    #: time; here it is excluded from every metric and counted, never scored as another level.
    #: `None` means the artifact predates the rule ("not recorded", never "none"); `0` means the
    #: rule ran and excluded nothing. Optional so a stored `Diagnostics` still validates.
    rows_excluded_unseen_level: int | None = Field(default=None, ge=0)
    exposure_excluded_unseen_level: DecimalStr | None = None
    ae_overall: float = Field(ge=0.0)
    ae_by_factor: tuple[AeCell, ...] = ()
    lift: tuple[LiftBin, ...] = ()
    #: **`double_lift` was here and is gone (2026-08-17).** FR-171 listed "double lift
    #: vs a comparison model" among *universal* diagnostics, and nothing ever populated the
    #: field — nothing could. Double lift is pairwise, the comparison model is unknown at fit
    #: time, and FR-170 makes diagnostics computed once and read thereafter, so the
    #: field could not be filled later either. It lives on the comparison artifact
    #: (`comparison.DoubleLift`), and FR-171 carries the amendment.
    gini: float
    gini_normalised: float
    calibration: tuple[CalibrationBin, ...] = ()
    residual_summary: ResidualSummary | None = None


class UniversalDiagnostics(BaseModel):
    """Train and holdout, side by side (FR-183).

    Both fields are required. The requirement says a diagnostic reported without its
    holdout counterpart *is a defect*, and the cheapest way to honour that is to make the
    defective shape unrepresentable rather than to check for it later.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    train: PartitionDiagnostics
    holdout: PartitionDiagnostics

    @model_validator(mode="after")
    def _both_partitions_are_weighted_the_same_way(self) -> UniversalDiagnostics:
        """Comparing an exposure-weighted train A/E to an unweighted holdout A/E is
        comparing two different quantities and reading the difference as deterioration.

        Refused rather than warned about: the numbers render side by side, and side by side
        is exactly where the reader assumes they are commensurable.
        """
        if self.train.weighting is not self.holdout.weighting:
            raise InputFreeError(
                "train and holdout must be weighted the same way; side-by-side metrics must share "
                "a weighting scheme (FR-184)."
            )
        return self


class TypeIIITest(BaseModel):
    """A factor's type-III deviance test (FR-172).

    `deviance_delta` is the increase in deviance when the factor is dropped, on `df`
    degrees of freedom — a likelihood-ratio statistic, so the p-value means what a reader
    expects it to mean.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    deviance_delta: float
    df: int = Field(ge=0)
    p_value: float = Field(ge=0.0, le=1.0)


class TypeIIIOmissionReason(enum.StrEnum):
    """Why a factor has no type-III test (FR-178)."""

    #: The factor is an operand of an `interaction`. It contributes no design column of its
    #: own (FR-92), so dropping it would leave the cross unresolvable and "keeping" it changes
    #: nothing; the interaction itself is tested instead.
    OPERAND_OF_INTERACTION = "operand_of_interaction"
    #: The fit without the factor was refused `GLM_DID_NOT_CONVERGE` (FR-115): there is no
    #: reduced deviance to compare, so no test, and the reason is recorded rather than the
    #: factor left out unseen (FR-172 as amended 2026-12-14).
    REDUCED_FIT_DID_NOT_CONVERGE = "reduced_fit_did_not_converge"


class TypeIIIOmission(BaseModel):
    """A factor the type-III block did not test, and why (FR-178).

    Until FR-178's type-III half this exclusion was stated in a code comment and recorded
    nowhere, so a reviewer reading a GLM's diagnostics could not see that operands had been
    left out.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    reason: TypeIIIOmissionReason


class MonotonicityOmissionReason(enum.StrEnum):
    """Why a declared GLM direction was not checked (FR-89, PL-1856 DP-M)."""

    #: An operand of an `interaction` is not swept alone: holding it recombines the pair into
    #: cells the fit never saw (FR-178).
    OPERAND_OF_INTERACTION = "operand_of_interaction"
    #: An `expression` factor's input is not its source column, so a sweep would hold the
    #: wrong thing (FR-178, 2026-10-16 amendment).
    EXPRESSION_FACTOR = "expression_factor"
    #: The factor's levels have no order to sweep: a grouping, a text identity factor, or a
    #: cross. A direction over them has no axis to be checked along.
    UNORDERED_LEVELS = "unordered_levels"


class MonotonicityOmission(BaseModel):
    """A declared GLM direction that was not checked, and why (FR-89).

    A declared direction therefore always yields a `MonotonicityCheck` or one of these,
    never nothing — the FR-178 pattern.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    reason: MonotonicityOmissionReason


class GlmDiagnostics(BaseModel):
    """GLM-specific evidence (FR-172)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deviance: float
    null_deviance: float
    #: `None` where the family has no closed-form likelihood this platform evaluates —
    #: Tweedie's density needs a series expansion. An absent AIC is a fact about the
    #: family; a deviance-based stand-in would differ from every other tool's AIC by an
    #: additive constant, which reads as a disagreement between two correct numbers.
    aic: float | None = None
    bic: float | None = None
    dispersion: float
    degrees_of_freedom: int = Field(ge=0)
    type_iii_tests: tuple[TypeIIITest, ...] = ()
    #: FR-178. Factors the type-III block did not test, each with its reason. Empty on every
    #: artifact written before this field existed.
    type_iii_omitted: tuple[TypeIIIOmission, ...] = ()
    #: FR-89: a GLM's declared direction is *checked, not enforced*, and a violation is
    #: reported here. Same shape and rule as the GBM's `monotonicity`: the mean prediction
    #: swept along the factor's axis, `holds` when no step moves against the direction by
    #: more than 1e-9.
    monotonicity: tuple[MonotonicityCheck, ...] = ()
    #: FR-89: declared directions that could not be swept, each with its reason.
    monotonicity_omitted: tuple[MonotonicityOmission, ...] = ()
    #: Terms dropped as collinear. Named rather than counted: "2 terms aliased" tells a
    #: reader something is wrong and not which factor to fix.
    aliasing: tuple[str, ...] = ()
    vif: dict[str, float] = Field(default_factory=dict)
    residual_blob: str | None = None
    leverage_blob: str | None = None


class ComplexityDiagnostic(BaseModel):
    """Factor and parameter counts against whatever thresholds are in force (FR-185).

    Recorded on **every** fit. The thresholds are stored with the measurements because they
    are workspace settings that change: a fit judged against no limit and a fit judged
    against a limit of 40 are different events, and a diagnostic that stored only the
    counts would render them identically a year later.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor_count: int = Field(ge=0)
    parameter_count: int = Field(ge=0)
    exposure_per_parameter: float | None = None
    claims_per_parameter: float | None = None
    #: `None` means the workspace sets no limit — FR-185's default. Distinct from 0,
    #: which would be a limit nothing could satisfy.
    max_factor_count: int | None = None
    min_exposure_per_parameter: float | None = None


class GbmEvalPoint(BaseModel):
    """One row of the evaluation curve FR-174 requires (FR-124 persists it).

    Both partitions on one row rather than two series, because the pair is the point: a
    metric still improving on train while flat on holdout is the shape early stopping
    exists to catch, and two separately-stored series can be joined wrongly.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    iteration: int = Field(ge=0)
    metric: str
    train: float | None = None
    holdout: float | None = None

    @model_validator(mode="after")
    def _a_point_reports_at_least_one_part(self) -> GbmEvalPoint:
        if self.train is None and self.holdout is None:
            raise InputFreeError("an evaluation point reports neither train nor holdout")
        return self


class FeatureImportance(BaseModel):
    """One feature's importance under the three measures a booster already knows.

    All three, because they disagree and the disagreement is the information: `gain` says
    how much a split improved the objective, `cover` how much data it improved it over, and
    `frequency` merely how often the feature was chosen. A feature that is frequent and
    low-gain is one the model reaches for and learns little from — invisible if only one
    measure is stored.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: str
    gain: float = Field(ge=0.0)
    #: `None` on LightGBM, which exposes `split` and `gain` and **no cover at all**.
    #: Optional rather than zero-filled: a zero would read as "this feature covered no
    #: rows", which is a measurement, and the truth is that the backend does not report it.
    cover: float | None = Field(default=None, ge=0.0)
    frequency: float = Field(ge=0.0)


class PermutationImportance(BaseModel):
    """How much the holdout metric degrades when one feature is shuffled (FR-174).

    On the **holdout**, and stated as a degradation rather than a score, because that is
    the question an actuary is asking: what would this model lose if this variable were
    noise. Split importance answers a different question — how the trees were built — and
    a feature can be split on constantly while carrying no predictive weight.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: str
    baseline: float
    permuted: float
    #: `permuted - baseline` for a metric where lower is better. Negative means shuffling
    #: the feature *improved* the holdout metric, which is a real finding and not clipped
    #: away: it is what an overfitted or leaked feature looks like.
    degradation: float
    repeats: int = Field(ge=1)
    seed: int
    #: FR-177. The shuffled source columns that **also** source some other factor, so the
    #: shuffle moved that factor's input too and the degradation is not this feature's alone.
    #: Empty is the ordinary case, and the only one before FR-177, so an artifact written
    #: earlier loads unchanged.
    shared_source_columns: tuple[str, ...] = ()


class PermutationOmissionReason(enum.StrEnum):
    """Why a factor has no permutation importance (FR-178)."""

    #: The factor is, or sources a column that is, an operand of an `interaction`: shuffling
    #: it alone recombines the cross's operands into cells the fit never saw, which
    #: `predict_gbm` refuses (FR-131). The cross is shuffled jointly instead (FR-177).
    OPERAND_OF_INTERACTION = "operand_of_interaction"
    #: The holdout frame has no column for the factor, so there is nothing to shuffle.
    NO_HOLDOUT_COLUMN = "no_holdout_column"
    #: The factor is an `expression` (FR-95): a formula over several `source_columns`, of
    #: which the block would shuffle only the first, so any number it printed would be the
    #: importance of that column and not of the factor. Omitted with this reason, never
    #: measured wrongly (DP-1274-DIAG, SL-1274). Real support is owed (WK-690).
    #: **Added 2026-10-16, after which an older build cannot read the value.**
    EXPRESSION_FACTOR = "expression_factor"


class PermutationOmission(BaseModel):
    """A factor the permutation block did not measure, and why (FR-178).

    Until FR-178's permutation limb this was silent: the block skipped a factor and
    nothing in the output said so, which is the silence `PartialDependenceOmission` was
    added to end on the other block.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: str
    reason: PermutationOmissionReason


class PartialDependencePoint(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: str
    mean_prediction: float
    exposure_share: float = Field(ge=0.0, le=1.0)


class PartialDependenceOmissionReason(enum.StrEnum):
    """Why a partial-dependence curve does not cover its factor (FR-175)."""

    #: The categorical grid was truncated to the most-exposed levels. The rest are not
    #: pooled into an "other" bar, because there is no such bar to compute: the held value
    #: has to be *scored*, and a synthetic level the model never saw is refused at encoding
    #: (FR-131). So they are named as missing rather than summarised.
    LEVEL_CAP = "level_cap"
    #: **Reserved: no producer emits this.** It meant "the factor sources no column of its
    #: own, so there is nothing to hold at a value". The only factor with no source column
    #: is an `interaction` (`Factor._columns_match_the_type` refuses every other), and since
    #: FR-177 a cross is swept through its operands' columns, so nothing reaches this reason.
    #: It stays in the contract because diagnostics artifacts written before FR-177 carry it
    #: for every cross, and a persisted value must keep validating (DP-FR177-1).
    NO_SOURCE_COLUMN = "no_source_column"
    #: The factor is an operand of an `interaction`, and is skipped (FR-178). It **does**
    #: have a column, which is why `no_source_column` would be false of it: the reason it
    #: is not swept is that holding it alone recombines the operands into cells the fit
    #: never saw, and on a sparse cross `predict_gbm` refuses the frame (FR-131). The
    #: cross is what the model has a term for; an operand is not one (FR-92).
    #: **Amended 2026-09-28 (FR-177, DP-FR177-S3): the factor is, or sources a column that is,
    #: an operand of an interaction.** A plain factor on an operand's column is varied through
    #: that same column, so it recombines the operands the same way.
    OPERAND_OF_INTERACTION = "operand_of_interaction"
    #: The factor is an `expression` (FR-95). It has columns, so `no_source_column` is false
    #: of it; the sweep would hold only `source_columns[0]` at each value, which is not the
    #: formula's input, so the curve would be a different quantity under the factor's name.
    #: Omitted whole, with no points (DP-1274-DIAG, SL-1274). Real support is owed (WK-690).
    #: **Added 2026-10-16, after which an older build cannot read the value.**
    EXPRESSION_FACTOR = "expression_factor"


class PartialDependenceOmission(BaseModel):
    """What a curve leaves out, and why (FR-175).

    Present **only** when the curve is incomplete. A complete curve carries `None`, so
    "omitted nothing" and "omitted something not worth recording" cannot be confused — the
    second is the state this model exists to make impossible.

    `levels` and `exposure_share` are optional because one arm cannot count them:
    `no_source_column` omits the whole curve for a factor that has no column to sweep, so
    there is no level count to report and `0` would be a false statement rather than a
    missing one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: PartialDependenceOmissionReason
    #: Levels present in the data that the sweep did not visit.
    levels: int | None = Field(default=None, ge=1)
    #: The exposure those levels carry, as a share of the book — the number that says
    #: whether a truncated curve is nearly complete or badly so.
    exposure_share: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _a_level_cap_counts_what_it_dropped(self) -> PartialDependenceOmission:
        if self.reason is PartialDependenceOmissionReason.LEVEL_CAP and (
            self.levels is None or self.exposure_share is None
        ):
            raise InputFreeError(
                "a level_cap omission must report the levels it dropped and the exposure "
                "they hold (FR-175) — an unquantified truncation is the silent one "
                "the requirement forbids"
            )
        return self


class PartialDependence(BaseModel):
    """The fitted response to one factor, averaged over the book (FR-174).

    `exposure_share` rides with every point because a partial dependence curve is most
    dramatic exactly where the book is thinnest, and a plot without it invites reading a
    spike over 0.2 % of exposure as a rating signal.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    points: tuple[PartialDependencePoint, ...] = ()
    #: FR-175. `None` means the curve covers every level of its factor.
    omitted: PartialDependenceOmission | None = None


class MonotonicityCheck(BaseModel):
    """Whether the **fitted** response respects a declared constraint (FR-174).

    Verified rather than assumed. A constraint is a parameter passed to a library, and the
    thing that makes it true of this model is that someone swept the factor and looked —
    which is also what `TransparencyArtifact.monotonicity_verified` reports upward (R3).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    factor: str
    declared: str
    holds: bool
    #: The largest move against the declared direction, on the mean scale. `0.0` when the
    #: constraint holds; present when it does not, because "violated" without a magnitude
    #: cannot be told from floating-point noise.
    worst_violation: float = Field(ge=0.0, default=0.0)


class GbmDiagnostics(BaseModel):
    """GBM-specific evidence (FR-174), all six things the requirement names.

    The evaluation curve is here rather than on `GbmFitResult` because FR-174 calls it
    a diagnostic and asks for **train and holdout** — which is FR-183's shape, and the
    shape `diagnostics.schema.json` has carried since Phase 0. `fit_gbm` produces it and
    hands it back for the caller to place here; only `best_iteration` stays on the fit,
    because scoring needs it and diagnostics are not loaded to score.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    eval_curve: tuple[GbmEvalPoint, ...] = ()
    importances: tuple[FeatureImportance, ...] = ()
    permutation_importances: tuple[PermutationImportance, ...] = ()
    #: FR-178. Factors the permutation block skipped, each with its reason. Empty on every
    #: artifact written before this field existed.
    permutation_omitted: tuple[PermutationOmission, ...] = ()
    partial_dependence: tuple[PartialDependence, ...] = ()
    monotonicity: tuple[MonotonicityCheck, ...] = ()
    tree_count: int = Field(ge=0)
    #: The deepest tree and the mean depth. Two numbers because a forest of stumps with one
    #: deep tree and a forest of uniformly middling trees have the same mean.
    max_depth: int = Field(ge=0)
    mean_depth: float = Field(ge=0.0)
    #: FR-199. Set on the second bound of a paired-quantile interval and `None`
    #: on every other model — including the first bound, which had nothing to cross.
    quantile_crossing: QuantileCrossing | None = None


class QuantileCrossing(BaseModel):
    """Whether this bound contradicts its counterpart, over the fit population (FR-199).

    On the **second** bound's diagnostics. The first has no counterpart to cross when it is
    fitted, and FR-170 computes diagnostics once at fit time and reads them thereafter
    — so the moment both boosters exist is the moment the second one is fitted, and there is
    no later pass in which to fill this in.

    `counterpart_model_id` names the model it was compared against, so a reader is not left
    inferring it from the alpha.

    **Crossing is reported, never repaired.** A pair whose lower bound exceeds its upper at
    some rows does not describe one distribution, and reordering the two would produce an
    interval that looks well formed and means nothing (OQ-574).

    `None` on every model that is not the second bound of a pair.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    counterpart_model_id: UUID
    rows_checked: int = Field(ge=0)
    rows_crossing: int = Field(ge=0)
    #: The largest `lower - upper` over the crossing rows, on the response scale. `0.0` when
    #: nothing crosses. Beside the count because one row crossing by a factor of ten and a
    #: thousand rows crossing in the sixth decimal are different findings, and a count
    #: describes them identically.
    worst_gap: float = Field(ge=0.0)

    @model_validator(mode="after")
    def _the_two_numbers_describe_the_same_comparison(self) -> QuantileCrossing:
        """Three ways the pair of figures can disagree, each meaning a wrong array.

        A count above the rows checked, a gap with no crossing rows, or crossing rows with
        no gap: each is one of the two numbers computed from something other than the
        comparison the other one describes.
        """
        if self.rows_crossing > self.rows_checked:
            raise ValueError(
                f"{self.rows_crossing} crossing rows out of {self.rows_checked} checked."
            )
        if (self.rows_crossing == 0) != (self.worst_gap == 0.0):
            raise ValueError(
                f"rows_crossing={self.rows_crossing} and worst_gap={self.worst_gap} "
                "disagree: a gap with no crossing rows, or crossing rows with no gap, is "
                "one of the two computed from the wrong array."
            )
        return self


class CvPathPoint(BaseModel):
    """One scanned alpha's aggregate cross-validated score (FR-112).

    `std_score` is this alpha's dispersion across every fold — the curve FR-112's
    "full path, not only the alpha selected" is. `CrossValidationDiagnostics.fold_metrics`
    carries the *unaggregated* per-fold scores FR-182 also asks for, but only at the
    selected alpha: recording every fold at every alpha would multiply storage by
    `len(alphas)` for a curve this point's `std_score` already summarises.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    alpha: float = Field(ge=0.0)
    mean_score: float
    std_score: float = Field(ge=0.0)


class CvFoldMetric(BaseModel):
    """One fold's held-out score at the selected alpha (FR-182).

    "Per-fold metrics and their dispersion... not the mean alone" is the requirement's own
    phrase — this is the *and*: `CrossValidationDiagnostics.path`'s `std_score` at the
    selected alpha is the dispersion computed from exactly these numbers, so the two report
    one fact two ways rather than two facts that could drift apart.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fold: int = Field(ge=0)
    rows: int = Field(ge=0)
    score: float


class CrossValidationDiagnostics(BaseModel):
    """The penalty path and the selected alpha's fold dispersion (FR-112, FR-182).

    Populated only when the fit's `GlmSpec.select_by == "cv"`; `Diagnostics.cross_validation`
    is `None` for every fixed-alpha GLM and every GBM — the honest reading of "this fit was
    not cross-validated" rather than an empty path standing in for one (FR-170: a
    diagnostic is computed once, at fit time, from what the fit actually did).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: `01` FR-73's fold-construction method, generalised from two parts to `folds` by
    #: `pricing_core.data.splits.assign_folds`.
    method: str
    #: The seed `assign_folds` was called with — `GlmSpec.seed`, copied here so the fold
    #: assignment is reproducible from this artifact alone, with no join back to the spec.
    seed: int
    folds: int = Field(ge=2)
    #: The scoring metric's name. Always `"deviance"` today — the fitted family's own
    #: deviance — recorded rather than assumed, so a reader is not left inferring which
    #: metric a number on the path was computed from.
    metric: str
    selected_alpha: float = Field(ge=0.0)
    path: tuple[CvPathPoint, ...]
    fold_metrics: tuple[CvFoldMetric, ...]

    @model_validator(mode="after")
    def _the_selected_alpha_is_a_point_on_the_path(self) -> CrossValidationDiagnostics:
        alphas = {p.alpha for p in self.path}
        if self.selected_alpha not in alphas:
            raise ValueError(
                f"selected_alpha={self.selected_alpha} is not one of the path's alphas "
                f"{sorted(alphas)}. The selection must be a point the path actually scored."
            )
        return self

    @model_validator(mode="after")
    def _every_fold_is_represented_at_the_selected_alpha(self) -> CrossValidationDiagnostics:
        seen = {m.fold for m in self.fold_metrics}
        expected = set(range(self.folds))
        if seen != expected:
            raise ValueError(
                f"fold_metrics covers folds {sorted(seen)}, expected {sorted(expected)}. A "
                "fold's dispersion cannot include a fold that was never scored."
            )
        if len(seen) != len(self.fold_metrics):
            raise InputFreeError(
                "fold_metrics lists a fold more than once; a fold's dispersion cannot double-count"
                " a fold."
            )
        return self


class Diagnostics(BaseModel):
    """The persisted artifact (`02` §4, `diagnostics.schema.json`).

    Immutable: computed at fit time and read thereafter (FR-170).

    `gbm` is populated from the GBM slice on (FR-174) and is `None` for a GLM, which
    is the honest reading of "GBM-specific".

    `cross_validation` is populated iff the fit's `GlmSpec.select_by == "cv"`
    (FR-112, FR-182, the regularisation-and-CV slice, 2026-08-21) and `None`
    otherwise — a fixed-alpha GLM or a GBM was never cross-validated, and `None` is the
    honest reading of that.

    **`backtest` was here and is gone (2026-08-18).** It was declared from Phase 0 and typed
    `None`, and nothing could ever have populated it. FR-170 makes these diagnostics
    computed once at fit time and read thereafter, while FR-187's backtest runs against
    a *later* Dataset Version — after this artifact is written, and again for every period
    after that, which one field has no room for. It is its own artifact (`backtests.Backtest`,
    `02` §4.12), and FR-187 carries the amendment. The same removal, for the same
    reason, that `PartitionDiagnostics.double_lift` got.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    model_id: UUID
    computed_at: datetime
    job_id: UUID | None = None
    universal: UniversalDiagnostics
    complexity: ComplexityDiagnostic
    glm: GlmDiagnostics | None = None
    gbm: GbmDiagnostics | None = None
    cross_validation: CrossValidationDiagnostics | None = None
    #: FR-109, decision #1870 option (b) (#1506 slice 5; placed here by the maintainer's (B) on
    #: #1506, so `BacktestSummary`'s published shape is untouched). The A/E at each level finer
    #: than a chained grouping's own, for train and holdout, computed at fit time and never on
    #: read (FR-170). `None` means not available: the artifact predates the field, and the view
    #: says "not available" in those words. Optional so a stored `Diagnostics` still validates;
    #: no stored hash covers this payload.
    finer_level_ae: FinerLevelDiagnostics | None = None
