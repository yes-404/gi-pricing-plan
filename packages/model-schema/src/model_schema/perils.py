"""The Peril Structure and its reconciliation (`02` §3.9, §4.10, FR-MODEL-58..61, 74).

A Model answers one question about one peril. A **Peril Structure** is the declarative
composition that turns a set of them into a risk premium — and it is what
`03-rating-engine.md` references, precisely so that a Rating Version cites one auditable
object rather than a scatter of individual models (FR-191).

Four things §4.10's example does not say, decided here and recorded in the spec with the
same date:

* **`status` and `ratio` on the reconciliation are derived, not stored.** §4.10 prints both
  beside the numbers they follow from. Two statements of one fact disagree eventually, and
  this one is the evidence an approval cites — the same correction §4.9's `kinds` already
  carries.
* **The total is the sum of the per-peril figures, and that is checked.** FR-188 sums
  over perils; a total that is not the sum is a third number nobody can source. The
  per-peril breakdown is also where FR-128's treatment is stated, which is why it is
  required rather than decorative.
* **Every treatment but `none` carries its calibration evidence.** FR-189 says
  "whatever is chosen is recorded with its calibration evidence"; a restoration loading of
  1.043 with nothing behind it asks an approver to accept a number because it is written
  down.
* **A structure has a lifecycle of its own**, and `draft → review` is not an edge in it.
  FR-191 makes the structure approvable and FR-190 makes the reconciliation its
  evidence, so a structure reaching an approver without one is not a state to refuse later —
  it is a state with no edge into it. `VALID_MODEL_TRANSITIONS` reached the same shape from
  the same argument about diagnostics.

**`separate_model` and `flat_loading` are contract-level from the start and computed by
nothing yet** (`pricing_core.modelling.perils` refuses them by name). FR-189 names all
four kinds, and an enum admitting two of them would be a second contract change the day an
excess-layer model exists.
"""

from __future__ import annotations

import datetime as _datetime
import enum
from decimal import Decimal
from typing import Annotated, Any, Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from model_schema.input_free import InputFreeError, identifier
from model_schema.money import (
    MONEY_MINOR_FLOAT_EXACT_MAX,
    DecimalStr,
    MoneyMinor,
    SchemaDecimal,
)
from model_schema.refs import ArtifactRef, BlobRef, Slug

__all__ = [
    "TOLERANCE_QUANTUM",
    "VALID_PERIL_STRUCTURE_TRANSITIONS",
    "ExcludedPeril",
    "LargeLossKind",
    "LargeLossTreatment",
    "PerilComponent",
    "PerilMethod",
    "PerilStructure",
    "PerilStructureStatus",
    "ReconciledPeril",
    "Reconciliation",
    "ReconciliationStatus",
]

#: `ratio` is quantised so that two runs of the same reconciliation render identically and a
#: stored artifact compares equal to a recomputed one. Six places is well inside the
#: precision any declared tolerance is written to.
TOLERANCE_QUANTUM: Final[Decimal] = Decimal("0.000001")

#: A peril code as it appears in the dataset. Upper snake case rather than a slug: these are
#: the dataset's own column values (`AD`, `TP_BI`, `WINDSCREEN`), not platform artifacts.
PERIL_CODE_PATTERN = r"^[A-Z][A-Z0-9_]{0,31}$"
PerilCode = Annotated[str, Field(pattern=PERIL_CODE_PATTERN)]


class PerilMethod(enum.StrEnum):
    """FR-188's two routes to a peril's cost."""

    FREQUENCY_SEVERITY = "frequency_severity"
    BURNING_COST = "burning_cost"


class LargeLossKind(enum.StrEnum):
    """FR-189's four treatments."""

    NONE = "none"
    CAPPED = "capped"
    SEPARATE_MODEL = "separate_model"
    FLAT_LOADING = "flat_loading"


class ReconciliationStatus(enum.StrEnum):
    PASS = "pass"
    FAIL = "fail"


class PerilStructureStatus(enum.StrEnum):
    """The structure's own lifecycle (FR-191).

    `reconciled` is this artifact's `fitted`: the state in which its evidence exists.
    """

    DRAFT = "draft"
    RECONCILED = "reconciled"
    REVIEW = "review"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"


#: FR-191's lifecycle, as data. Mirrors `VALID_MODEL_TRANSITIONS` deliberately — the
#: two artifacts are approved by the same machine (`06` FR-351), and a lifecycle that
#: differed without a reason would be a second set of rules to learn.
#:
#: * **`draft → review` does not exist** — see the module docstring.
#: * **`review → reconciled`, never `review → draft`.** `06` FR-355 returns a
#:   `changes_requested` artifact to `draft`; here that would claim the reconciliation had
#:   been withdrawn, when what was questioned is the composition it measured.
#: * **`approved → archived` does not exist.** An approved structure is a Rating Version's
#:   referent (FR-191); archiving it removes the referent while naming no replacement.
VALID_PERIL_STRUCTURE_TRANSITIONS: Final[
    dict[PerilStructureStatus, frozenset[PerilStructureStatus]]
] = {
    PerilStructureStatus.DRAFT: frozenset(
        {PerilStructureStatus.RECONCILED, PerilStructureStatus.ARCHIVED}
    ),
    PerilStructureStatus.RECONCILED: frozenset(
        {PerilStructureStatus.REVIEW, PerilStructureStatus.ARCHIVED}
    ),
    PerilStructureStatus.REVIEW: frozenset(
        {PerilStructureStatus.APPROVED, PerilStructureStatus.RECONCILED}
    ),
    PerilStructureStatus.APPROVED: frozenset({PerilStructureStatus.SUPERSEDED}),
    PerilStructureStatus.SUPERSEDED: frozenset({PerilStructureStatus.ARCHIVED}),
    PerilStructureStatus.ARCHIVED: frozenset(),
}

#: `archived` is the only end state, for the reason it is the Model's.
TERMINAL_PERIL_STRUCTURE_STATUSES: Final[frozenset[PerilStructureStatus]] = frozenset(
    {PerilStructureStatus.ARCHIVED}
)


class LargeLossTreatment(BaseModel):
    """FR-189 — how large losses are handled for one peril.

    Modelled as one type with a `kind` discriminator and per-kind requirements rather than
    four types in a union: the four share `evidence_blob`, every caller reads `kind` first,
    and a union would put the shared requirement in four places.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: LargeLossKind

    #: `capped`
    cap_minor: MoneyMinor | None = None
    restoration_loading: DecimalStr | None = Field(
        default=None,
        description="Multiplier restoring the capped mean. Never below 1 (FR-189).",
    )

    #: `separate_model`
    excess_model: ArtifactRef | None = None
    #: Greater than 0 and at most `MONEY_MINOR_FLOAT_EXACT_MAX`, as on `LossTreatment`
    #: (FR-127 as amended 2026-12-04, item 1).
    attachment_minor: MoneyMinor | None = Field(default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX)
    #: `separate_model` only: the width of the layer, equal to the excess model's own limit
    #: (FR-189 as amended 2026-12-04, item 2); absent, the layer has no top.
    limit_minor: MoneyMinor | None = Field(default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX)

    #: `flat_loading`
    loading_factor: DecimalStr | None = None

    #: FR-189's "recorded with its calibration evidence". Required for every kind that
    #: has something to calibrate.
    evidence_blob: BlobRef | None = None

    @model_validator(mode="after")
    def _fields_match_the_kind(self) -> Self:
        required: dict[LargeLossKind, tuple[str, ...]] = {
            LargeLossKind.NONE: (),
            LargeLossKind.CAPPED: ("cap_minor", "restoration_loading", "evidence_blob"),
            LargeLossKind.SEPARATE_MODEL: (
                "excess_model",
                "attachment_minor",
                "evidence_blob",
            ),
            LargeLossKind.FLAT_LOADING: ("loading_factor", "evidence_blob"),
        }
        parameters = (
            "cap_minor",
            "restoration_loading",
            "excess_model",
            "attachment_minor",
            "limit_minor",
            "loading_factor",
            "evidence_blob",
        )
        needed = required[self.kind]
        for name in needed:
            if getattr(self, name) is None:
                raise InputFreeError(
                    "a large-loss treatment requires the parameters its kind names (FR-189); one "
                    "of cap_minor, restoration_loading, excess_model, attachment_minor, "
                    "loading_factor or evidence_blob is unset"
                )
        for name in parameters:
            optional = name == "limit_minor" and self.kind is LargeLossKind.SEPARATE_MODEL
            if name not in needed and not optional and getattr(self, name) is not None:
                raise InputFreeError(
                    "a large-loss treatment sets a parameter its kind does not read (cap_minor, "
                    "restoration_loading, excess_model, attachment_minor, limit_minor, "
                    "loading_factor or evidence_blob); a parameter that is read by nothing "
                    "reads as one that is"
                )
        if (self.attachment_minor is not None and self.limit_minor is not None
                and self.attachment_minor + self.limit_minor > MONEY_MINOR_FLOAT_EXACT_MAX):
            raise InputFreeError(
                "attachment_minor plus limit_minor is above the largest integer a float64 "
                "holds exactly (FR-127): the top of the layer would compare unequal to itself"
            )
        if self.restoration_loading is not None and self.restoration_loading < 1:
            raise InputFreeError(
                "restoration_loading is below 1. Restoration puts the capped mean back (FR-189); "
                "below 1 it caps a second time"
            )
        if self.loading_factor is not None and self.loading_factor <= 0:
            raise InputFreeError("loading_factor must be positive (FR-189)")
        return self


class PerilComponent(BaseModel):
    """One peril's route to a cost (FR-188).

    Model references are pinned by version because `ArtifactRef` carries `@version` (ID-3)
    and artifacts are immutable (FR-4) — which is what makes FR-188's "pinned by
    version" structural rather than a rule someone has to remember.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    peril: PerilCode
    method: PerilMethod
    frequency_model: ArtifactRef | None = None
    severity_model: ArtifactRef | None = None
    burning_cost_model: ArtifactRef | None = None
    large_loss: LargeLossTreatment

    @model_validator(mode="after")
    def _models_match_the_method(self) -> Self:
        required: dict[PerilMethod, tuple[str, ...]] = {
            PerilMethod.FREQUENCY_SEVERITY: ("frequency_model", "severity_model"),
            PerilMethod.BURNING_COST: ("burning_cost_model",),
        }
        needed = required[self.method]
        for name in needed:
            if getattr(self, name) is None:
                raise InputFreeError(
                    "peril {peril}: a peril's method requires its models (frequency_model and "
                    "severity_model, or burning_cost_model; FR-188)",
                    peril=identifier(self.peril, PERIL_CODE_PATTERN),
                )
        for name in ("frequency_model", "severity_model", "burning_cost_model"):
            if name not in needed and getattr(self, name) is not None:
                raise InputFreeError(
                    "peril {peril}: a model is set that this peril's method does not use "
                    "(frequency_model, severity_model or burning_cost_model). Two routes to one "
                    "peril's cost is two answers to what it costs",
                    peril=identifier(self.peril, PERIL_CODE_PATTERN),
                )
        for name in needed:
            ref: ArtifactRef = getattr(self, name)
            if ref.type != "model":
                raise InputFreeError(
                    "peril {peril}: a peril's model reference must be a model, not another "
                    "artifact type",
                    peril=identifier(self.peril, PERIL_CODE_PATTERN),
                )
        return self


class ExcludedPeril(BaseModel):
    """A peril present in the data and deliberately not modelled (FR-190).

    The reason is required and non-blank. "Every peril is either modelled or explicitly
    excluded with a reason" is the requirement; an exclusion with an empty reason satisfies
    its letter and none of its purpose.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    peril: PerilCode
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def _reason_is_not_blank(self) -> Self:
        if not self.reason.strip():
            raise InputFreeError(
                "peril {peril}: an exclusion reason of whitespace is an exclusion with no reason "
                "(FR-190)",
                peril=identifier(self.peril, PERIL_CODE_PATTERN),
            )
        return self


class ReconciledPeril(BaseModel):
    """One peril's contribution to the modelled total, with its treatment (FR-128)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    peril: PerilCode
    large_loss_kind: LargeLossKind
    modelled_burning_cost: MoneyMinor = Field(ge=0)
    #: `separate_model` only (FR-128, FR-189; Work #1507 slice 5): the base part and the excess
    #: model's part, each rounded from its own unrounded mean, so they need not sum to
    #: `modelled_burning_cost`; the layer they were cut at beside them; and the holdout's
    #: observed experience cut at the same layer by the average claim, absent where the
    #: observed column is not this peril's alone.
    base_modelled_burning_cost: MoneyMinor | None = Field(default=None, ge=0)
    excess_modelled_burning_cost: MoneyMinor | None = Field(default=None, ge=0)
    attachment_minor: MoneyMinor | None = Field(default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX)
    limit_minor: MoneyMinor | None = Field(default=None, gt=0, le=MONEY_MINOR_FLOAT_EXACT_MAX)
    observed_below_attachment: MoneyMinor | None = Field(default=None, ge=0)
    observed_above_attachment: MoneyMinor | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _the_parts_belong_to_a_separate_model_peril(self) -> Self:
        parts = (
            self.base_modelled_burning_cost,
            self.excess_modelled_burning_cost,
            self.attachment_minor,
        )
        layer_only = (
            self.limit_minor,
            self.observed_below_attachment,
            self.observed_above_attachment,
        )
        if self.large_loss_kind is LargeLossKind.SEPARATE_MODEL:
            if any(value is None for value in parts):
                raise InputFreeError(
                    "a separate_model peril states its base part, its excess part and its "
                    "attachment (FR-128); one of base_modelled_burning_cost, "
                    "excess_modelled_burning_cost or attachment_minor is unset"
                )
            if (self.observed_below_attachment is None) != (
                self.observed_above_attachment is None
            ):
                raise InputFreeError(
                    "observed_below_attachment and observed_above_attachment are stated "
                    "together or not at all (FR-128)"
                )
        elif any(value is not None for value in (*parts, *layer_only)):
            raise InputFreeError(
                "only a separate_model peril states base and excess parts, a layer or an "
                "observed split (FR-128); a figure read by nothing reads as one that is"
            )
        return self


class Reconciliation(BaseModel):
    """FR-190's persisted coherence check, FR-128's treatment statement.

    The modelled figure is **after** restoration: a capped model reconciled against uncapped
    observed data without restoring its mean looks like a modelling error rather than an
    intended adjustment, which is the whole of FR-128.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_version_id: UUID
    part: str = Field(min_length=1)
    perils: tuple[ReconciledPeril, ...] = Field(min_length=1)
    observed_burning_cost: MoneyMinor
    modelled_burning_cost: MoneyMinor = Field(ge=0)
    tolerance: DecimalStr = Field(
        description="Declared fractional tolerance on |ratio - 1| (FR-190)."
    )
    computed_at: _datetime.datetime
    imputed_rows: int = Field(
        default=0,
        ge=0,
        description=(
            "Holdout rows whose observed amount was unknown and was imputed at the "
            "known-amount mean severity (FR-190, SL-1543 DP-4). 0 when none."
        ),
    )
    imputed_share: DecimalStr = Field(
        default=Decimal(0),
        ge=0,
        le=1,
        description=(
            "The imputed rows' share of the observed loss, an exact ratio in [0, 1] "
            "(not money). Defaulted with `imputed_rows`: reconciliations stored before "
            "these fields existed carry neither and load as 'nothing imputed'."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_derived(cls, data: Any) -> Any:
        """Discard any incoming `ratio` or `status` rather than refusing them.

        They are `computed_field`s, so they **are** serialised — a caller reading a
        reconciliation gets the verdict without reimplementing the rounding rule, and
        `02` §4.10 shows both. That makes them appear in any payload round-tripped back
        through this type, which `extra="forbid"` would otherwise reject.

        Dropping rather than comparing is deliberate: a stored or hand-edited `ratio` then
        has no way to be believed, which is the same guarantee as never storing it, without
        making every consumer derive it. `TransparencyArtifact.kinds` reached the other
        answer — a plain property — because nothing needs it on the wire.
        """
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k not in {"ratio", "status"}}
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ratio(self) -> SchemaDecimal:
        """Modelled over observed. Derived, so it cannot disagree with its own inputs."""
        return (
            Decimal(self.modelled_burning_cost)
            / Decimal(self.observed_burning_cost)
        ).quantize(TOLERANCE_QUANTUM)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def status(self) -> ReconciliationStatus:
        """FR-190's verdict, derived from the ratio and the *declared* tolerance."""
        return (
            ReconciliationStatus.PASS
            if abs(self.ratio - 1) <= self.tolerance
            else ReconciliationStatus.FAIL
        )

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if self.observed_burning_cost <= 0:
            raise InputFreeError(
                "observed_burning_cost must be positive: a ratio needs a "
                "denominator, and a holdout with no observed cost reconciles nothing "
                "(FR-190)"
            )
        if self.tolerance <= 0:
            raise InputFreeError(
                "tolerance must be positive; a tolerance of zero passes only an exact "
                "match, which no fitted model produces (FR-190)"
            )
        total = sum(p.modelled_burning_cost for p in self.perils)
        if total != self.modelled_burning_cost:
            raise ValueError(
                f"modelled_burning_cost {self.modelled_burning_cost} is not "
                f"the sum of the per-peril figures ({total}). FR-188 sums over "
                "perils; a total that is not the sum is a third number"
            )
        seen = {p.peril for p in self.perils}
        if len(seen) != len(self.perils):
            raise InputFreeError("a peril appears twice in the reconciliation")
        return self


class PerilStructure(BaseModel):
    """FR-188, FR-189, FR-190, FR-191 — the composition, its coherence and its lifecycle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    slug: Slug
    version: int = Field(ge=1)
    perils: tuple[PerilComponent, ...] = Field(min_length=1)
    excluded_perils: tuple[ExcludedPeril, ...] = ()
    reconciliation: Reconciliation | None = None
    status: PerilStructureStatus = PerilStructureStatus.DRAFT
    created_at: _datetime.datetime

    @property
    def ref(self) -> ArtifactRef:
        """The canonical `peril_structure:{slug}@{version}` (ID-3)."""
        return ArtifactRef(type="peril_structure", slug=self.slug, version=self.version)

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        modelled = [p.peril for p in self.perils]
        duplicates = {p for p in modelled if modelled.count(p) > 1}
        if duplicates:
            raise ValueError(
                f"peril(s) {sorted(duplicates)} appear more than once. Each peril has one "
                "route to its cost (FR-188)"
            )
        excluded = [p.peril for p in self.excluded_perils]
        duplicate_exclusions = {p for p in excluded if excluded.count(p) > 1}
        if duplicate_exclusions:
            raise ValueError(f"peril(s) {sorted(duplicate_exclusions)} are excluded twice")
        both = sorted(set(modelled) & set(excluded))
        if both:
            raise ValueError(
                f"peril(s) {both} are both modelled and excluded. FR-190 asks for "
                "each peril to be one or the other; being both leaves the reader unable "
                "to say whether its cost is in the total"
            )
        if (
            self.status
            in {
                PerilStructureStatus.RECONCILED,
                PerilStructureStatus.REVIEW,
                PerilStructureStatus.APPROVED,
            }
            and self.reconciliation is None
        ):
            raise InputFreeError(
                "a structure in this status carries its reconciliation (FR-190). It is the "
                "evidence the approval policy names, so a structure in review without one is an "
                "approval with nothing to read"
            )
        return self
