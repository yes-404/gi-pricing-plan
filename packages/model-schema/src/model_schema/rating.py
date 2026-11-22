"""The Phase 1b rating version (OD1, W7-3) — the smallest artifact 03's approval can pin.

The full 03 surface — compile, score, rate tables, deployment — stays Phase 2. This is
the artifact the exit demo needs: a slugged, versioned, draft → review → approved rating
version that pins an approved Model, so `WF-698`'s journey ends with something a rating
version can be approved against and the demo can display.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Any, Final, Literal, Protocol, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    TypeAdapter,
    field_validator,
    model_validator,
)

from model_schema.graph_errors import GraphCycleError, GraphUnresolvedRefError
from model_schema.input_free import InputFreeError
from model_schema.money import DecimalStr, SchemaDecimal
from model_schema.refs import ArtifactRef, BlobRef, Slug
from model_schema.regression import GoldenQuoteEvidence
from model_schema.scoring import MountPurpose


class RatingVersionStatus(StrEnum):
    """The lifecycle of a rating version (03 §3.4, FR-238).

    W9-3 builds through `approved`; `live` and `retired` are declared here because they
    are part of the lifecycle (DP3), but their transitions belong to the deployment
    slice WK-674 — `live` is a property of a Deployment, not of the version.
    """

    DRAFT = "draft"
    REVIEW = "review"
    APPROVED = "approved"
    LIVE = "live"
    RETIRED = "retired"


#: The lifecycle, as data rather than scattered `if` statements. A version reaches `approved`
#: only through `review` (`draft → approved` has no writer and was dropped, PL-2059 DP-11), and
#: returns to `draft` from `review` on a rejection or a request for changes (FR-355). `live` and
#: `retired` are never stored: FR-238 makes `live` a property of a Deployment, and what
#: `retired` means is an open question (PL-2059 DP-11).
VALID_RATING_VERSION_TRANSITIONS: dict[
    RatingVersionStatus, frozenset[RatingVersionStatus]
] = {
    RatingVersionStatus.DRAFT: frozenset({RatingVersionStatus.REVIEW}),
    RatingVersionStatus.REVIEW: frozenset(
        {RatingVersionStatus.APPROVED, RatingVersionStatus.DRAFT}
    ),
    RatingVersionStatus.APPROVED: frozenset(),
    RatingVersionStatus.LIVE: frozenset(),
    RatingVersionStatus.RETIRED: frozenset(),
}


class Pins(BaseModel):
    """The exact artifact pins of a Rating Version (03 §4.3, FR-237).

    Nothing is unpinned: every rate table a `table` step references, every model or peril
    structure a `model_call` references, every reference table a `lookup` references, and
    every custom objective reachable from a `model_call` is pinned by exact version.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rate_tables: list[ArtifactRef] = Field(default_factory=list)
    models: list[ArtifactRef] = Field(default_factory=list)
    reference_tables: list[ArtifactRef] = Field(default_factory=list)
    custom_objectives: list[ArtifactRef] = Field(default_factory=list)
    # WK-1250 Slice 2 (FR-217): the exact sub-graph versions an algorithm's mounts name.
    sub_graphs: list[ArtifactRef] = Field(default_factory=list)


class BundleMetadata(BaseModel):
    """The compiled Bundle's identity (03 §4.3, FR-239): a reproducible content hash,
    and the blob key the serialised bundle was stored under.

    **`content_hash` and `blob_sha256` are hashes of different things, and their patterns
    keep them apart on purpose.** `content_hash` is reproducible from the graph and pins
    (FR-239) and carries a `sha256:` prefix. `blob_sha256` is the blob store's content
    address for the serialised bundle and is bare hex, matching `BlobRef.sha256`. Neither
    value validates into the other's field, so passing one where the other belongs is
    refused loudly at the boundary rather than warned about in a comment (RL-915 §3).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    content_hash: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    bytes: int = Field(ge=0)
    compiled_at: datetime
    #: The blob store key for the serialised `Bundle`, so a Rating Version resolves to its
    #: compiled form through its own metadata rather than through Job history — which is an
    #: operational record with its own pruning, and would make the version unresolvable the
    #: day it is trimmed (RL-915 §2).
    #:
    #: **Nullable because of `to_schema`, not because legacy rows are tolerated**
    #: (RL-915 §3). `rating_versions.to_schema` runs
    #: `BundleMetadata.model_validate(row.bundle) if row.bundle else None` on *every* read of
    #: a rating version — the list and get routes, and the create and submit paths. A required
    #: field would turn one keyless row into a hard validation failure of all of them, not
    #: merely a failed scoring attempt. Nullable keeps the blast radius at the one thing that
    #: actually needs the key.
    #:
    #: That no such row exists is a *consequence*, not the reason: `row.bundle` has a single
    #: writer, the compile path, so no keyless-but-compiled row exists today and no migration
    #: or back-fill is owed. That does not license making the field required — a back-fill
    #: would empty today's population, not remove the failure mode above, which returns for
    #: any keyless row that ever appears.
    blob_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")] | None = None


class GroupingAncestry(BaseModel):
    """One chained Grouping's ancestors, as the compile recorded them (`03` FR-239, `02` FR-109).

    `grouping` is the chained Grouping's `ArtifactRef` string (`grouping:<slug>@<version>`),
    the key its payload is carried under. `ancestors` are the `ArtifactRef` strings of its
    ancestors, parent first. A Bundle reads whether a value is at an ancestor's level from
    this record and from nothing else.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    grouping: str
    ancestors: tuple[str, ...] = Field(min_length=1)

    @field_validator("grouping")
    @classmethod
    def _grouping_is_a_grouping_ref(cls, value: str) -> str:
        return _a_grouping_ref(value)

    @field_validator("ancestors")
    @classmethod
    def _ancestors_are_grouping_refs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_a_grouping_ref(ref) for ref in value)


def _a_grouping_ref(value: str) -> str:
    """`value` when it reads as `grouping:<slug>@<version>`, in its canonical form."""
    ref = ArtifactRef.model_validate(value)
    if ref.type != "grouping":
        raise InputFreeError("a Grouping's ancestry names Groupings only")
    return str(ref)


class ApproximationCheck(BaseModel):
    """FR-224's record on an `approximation`-mode version: the exact-mode baseline Dislocation
    Run read, the threshold it was held to and the figure it showed (`03` FR-224, RL-1504).
    Written once at submission with the rest of the evidence; `fidelity_statements` are FR-136's,
    one per model referenced in `approximation` mode, copied for the approver."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dislocation_run_id: UUID
    quantile: DecimalStr
    observed_abs_change_pct: DecimalStr
    max_abs_change_pct: DecimalStr
    fidelity_statements: tuple[str, ...] = ()


class RatingVersionEvidence(BaseModel):
    """The evidence an `approved` version carries (03 §4.3, FR-257)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    regression_suite_run_id: UUID | None = None
    dislocation_run_id: UUID | None = None
    gipp_check_id: UUID | None = None
    structural_diff_blob: str | None = None
    #: Written by the submit gate when FR-257 limb (2) finds no baseline: the algorithm's first
    #: version, so no Dislocation Run is required (`03` FR-257, 2026-10-10 clarification).
    no_baseline: Literal["first_version"] | None = None
    #: Written by the submit gate for an `approximation`-mode version (FR-224).
    approximation_check: ApproximationCheck | None = None
    #: Written once by the submit gate (FR-260, amended 2026-09-28) and never edited after.
    #: `None` means not yet submitted; a submitted version carries one of the two variants.
    golden_quotes: GoldenQuoteEvidence | None = None


#: The model reference mode (FR-223): the version declares it, and every `model_call`
#: step's `mode` must equal it.
ModelReferenceMode = Literal["exact", "approximation"]


class RatingVersion(BaseModel):
    """A Rating Version (03 §4.3) — the artifact a rating algorithm approves against.

    W9-3 widens the Phase 1b subset with the full contract: `algorithm_ref`, the exact
    `pins` (FR-237), `model_reference_mode` (FR-223), the effective dates
    (FR-241), the compiled `bundle` (FR-239), the `change_summary`
    (FR-242), `evidence`, and `approval_request_id`. The Phase 1b fields stay:
    `model_ref` is the single pinned approved Model the exit demo carries.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    workspace_id: UUID
    slug: Slug
    version: int = Field(ge=1)
    status: RatingVersionStatus
    dataset_version_id: UUID
    model_ref: ArtifactRef
    created_at: datetime
    created_by: UUID
    updated_at: datetime
    #: The widened §4.3 contract (W9-3). `None` means "not yet compiled/pinned" so the
    #: Phase 1b subset keeps parsing.
    algorithm_ref: ArtifactRef | None = None
    pins: Pins | None = None
    model_reference_mode: ModelReferenceMode = "exact"
    effective_from: datetime | None = None
    effective_to: datetime | None = None
    bundle: BundleMetadata | None = None
    change_summary: str | None = None
    evidence: RatingVersionEvidence | None = None
    approval_request_id: UUID | None = None


#: The artifact types each pin list admits (FR-237; RL-1428 T1). `models` holds a
#: `model_call`'s `model_ref` or `peril_structure_ref` (`compile.check_step_refs_pinned`).
_PIN_TYPES: Final[dict[str, frozenset[str]]] = {
    "rate_tables": frozenset({"rate_table"}),
    "models": frozenset({"model", "peril_structure"}),
    "reference_tables": frozenset({"reference_table"}),
    "custom_objectives": frozenset({"custom_objective"}),
}


class RatingVersionCreate(BaseModel):
    """The body of `POST /api/v1/rating-versions` (03 §5.1, FR-237; RL-1428).

    Create stores the declared algorithm and pins and checks only their shape: a ref of the
    wrong type is refused here (422). Whether each ref resolves, and at what maturity, is
    compile's (FR-240), so a version created without them is refused there with
    `RATING_VERSION_UNPINNED`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Slug
    dataset_version_id: UUID
    model_ref: ArtifactRef
    algorithm_ref: ArtifactRef | None = None
    pins: Pins | None = None
    model_reference_mode: ModelReferenceMode = "exact"

    @field_validator("algorithm_ref")
    @classmethod
    def _an_algorithm(cls, ref: ArtifactRef | None) -> ArtifactRef | None:
        if ref is not None and ref.type != "rating_algorithm":
            raise InputFreeError(
                "a rating version's algorithm must be a rating_algorithm reference"
            )
        return ref

    @field_validator("pins")
    @classmethod
    def _each_list_holds_its_own_type(cls, pins: Pins | None) -> Pins | None:
        for name, admitted in _PIN_TYPES.items():
            for ref in getattr(pins, name, ()):
                if ref.type not in admitted:
                    raise InputFreeError(
                        "a rating version's pin list holds a reference of an artifact type that "
                        "list does not admit"
                    )
        return pins


class ModelReferenceModeError(ValueError):
    """FR-223's refusal. Its text is authored here from the step id and the two declared modes
    (the algorithm's own structure, no quote input), so a caller may keep it: the class is the
    allow-list's marker, as `CodedError` is one layer up."""


def check_model_reference_mode(version: RatingVersion, algorithm: RatingAlgorithm) -> None:
    """FR-223: every `model_call` step's `mode` equals the version's declared mode.

    Raises `ModelReferenceModeError` (a `ValueError`) on the first mismatch, so a version whose
    steps disagree with its `model_reference_mode` is refused before it can compile.
    """
    for step in algorithm.steps:
        if isinstance(step, RatingModelCallStep) and step.mode != version.model_reference_mode:
            raise ModelReferenceModeError(
                f"model_call step {step.step_id!r} declares mode {step.mode!r}, but the "
                f"version declares {version.model_reference_mode!r} (FR-223)"
            )


# ---------------------------------------------------------------------------
# Rating Algorithm (03 §4.1) — the declarative graph of rating steps.
#
# W9-1. The shape carries the seven step types (§3.2), the typed input contract
# (FR-213), the typed outputs (FR-214), the sub-graph references (FR-217),
# and the graph invariants the spec states beside the §4.1 example. The strict
# save-time validation and the bundle compilation are W9-2 / W9-3.
# ---------------------------------------------------------------------------

class RatingInputType(StrEnum):
    """The six Rating Input types (FR-213)."""

    INT = "int"
    DECIMAL = "decimal"
    STRING = "string"
    DATE = "date"
    BOOL = "bool"
    ENUM = "enum"


def _ordered_may_be_absent(schema: dict[str, Any]) -> None:
    """`ordered` is left out of a dump while false, so the schema neither requires it nor
    declares a default a client would take to be present (`openapi-typescript` types a response
    property with a default as always present)."""
    required: list[str] = schema.get("required", [])
    if "ordered" in required:
        required.remove("ordered")
    schema["properties"]["ordered"].pop("default", None)


class InputContractField(BaseModel):
    """One Rating Input (FR-213): name, type, nullability, range or domain, description."""

    model_config = ConfigDict(frozen=True, extra="forbid", json_schema_extra=_ordered_may_be_absent)

    name: str
    type: RatingInputType
    nullable: bool = False
    min: SchemaDecimal | int | None = None
    max: SchemaDecimal | int | None = None
    pattern: str | None = None
    domain: list[str] | None = None
    #: Left out of every dump while false, so an input that never declares it keeps its stored
    #: form and its bundle's `content_hash` (RL-1613 ruling item 2 (i)); the schema stays typed.
    ordered: bool = Field(default=False, exclude_if=lambda declared: not declared)
    description: str | None = None

    @model_validator(mode="after")
    def _ordered_needs_an_enum_domain(self) -> Self:
        """`ordered` declares that `domain`'s list order is the level order (FR-213, RL-1613)."""
        if self.ordered and (self.type is not RatingInputType.ENUM or not self.domain):
            raise InputFreeError("ordered is valid only on an enum with a non-empty domain")
        return self


def _reject_float_type(value: str) -> str:
    """FR-227: a monetary result is `decimal` or `money_minor`, never float.

    The whole rating path is integer minor units or Decimal (`CLAUDE.md` §7), so
    `float` is refused in every declared result type, not just the monetary ones.
    """
    if "float" in value:
        raise InputFreeError(
            "a rating result type is never float (FR-227); a monetary result is decimal or "
            "money_minor"
        )
    return value


#: A declared result type. `decimal`/`money_minor` carry money; `float` is refused.
RatingResultType = Annotated[str, AfterValidator(_reject_float_type)]


class AlgorithmOutput(BaseModel):
    """A declared output (FR-214): name, type, required flag."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    type: RatingResultType
    required: bool = True


class RoundSpec(BaseModel):
    """Explicit rounding for an `output` step (FR-226) — never implicit, never twice."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: Literal["half_even", "half_up", "ceiling", "floor"]
    dp: int = Field(ge=0)


class RatingStepBase(BaseModel):
    """Common step fields (FR-215): stable id, label, optional note, produces/consumes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str = Field(min_length=1)
    label: str
    note: str | None = None
    consumes: str | list[str] = Field(default_factory=list)
    produces: str | list[str] = Field(default_factory=list)


class RatingInputStep(RatingStepBase):
    type: Literal["input"]
    input_name: str
    on_missing: Literal["error", "default", "null"]


class RatingLookupStep(RatingStepBase):
    type: Literal["lookup"]
    reference_table_ref: ArtifactRef
    key_expr: list[str] = Field(default_factory=list)
    as_at: str
    on_miss: Literal["error", "default"]


class RatingTableStep(RatingStepBase):
    type: Literal["table"]
    rate_table_ref: ArtifactRef
    key_expr: list[str] = Field(default_factory=list)
    on_miss: Literal["error", "default"] = "error"
    interpolation: Literal["none", "linear"] = "none"


class RatingExpressionStep(RatingStepBase):
    type: Literal["expression"]
    expr: str
    result_type: RatingResultType


class RatingModelCallStep(RatingStepBase):
    type: Literal["model_call"]
    model_ref: ArtifactRef | None = None
    peril_structure_ref: ArtifactRef | None = None
    mode: Literal["exact", "approximation"]
    feature_map: dict[str, str] = Field(default_factory=dict)
    #: `None` (the default) is the LEGACY behaviour: a GBM prediction is rounded to a whole
    #: unit at the step, as before the field existed, so every stored algorithm hashes and
    #: prices exactly as it did (FR-239; the maintainer's (by delegation) entry headed
    #: "2026-10-10 00:40:31 BST — RULING: A-2 item 15. NEITHER (i) nor (ii)…"). Written
    #: explicitly (`decimal` or `money_minor`) it opts in: the value is carried unrounded to
    #: FR-244's boundary and an `output` step rounds it once (FR-226); the field is then also
    #: the type FR-227's checks read. `to_jdm` omits it when `None`, so it enters the bundle
    #: hash only when written.
    result_type: str | None = None

    @field_validator("result_type")
    @classmethod
    def _decimal_or_money_minor(cls, value: str | None) -> str | None:
        if value is not None and value not in ("decimal", "money_minor"):
            raise InputFreeError("a model_call's result_type is decimal or money_minor (FR-227)")
        return value

    @model_validator(mode="after")
    def _exactly_one_ref(self) -> RatingModelCallStep:
        if (self.model_ref is None) == (self.peril_structure_ref is None):
            raise InputFreeError(
                "a model_call step declares exactly one of model_ref or "
                "peril_structure_ref (FR-222)"
            )
        return self


class RatingConstraintStep(RatingStepBase):
    type: Literal["constraint"]
    condition: str
    on_violation: Literal["clamp", "decline", "error"]
    clamp_bounds: dict[str, str] | None = None
    reason_code: str


class RatingOutputStep(RatingStepBase):
    type: Literal["output"]
    output_name: str
    rounding: RoundSpec


RatingStep = Annotated[
    RatingInputStep
    | RatingLookupStep
    | RatingTableStep
    | RatingExpressionStep
    | RatingModelCallStep
    | RatingConstraintStep
    | RatingOutputStep,
    Field(discriminator="type"),
]


# RL 9586 DP-S2-2: a mount point is a plain identifier, so a namespaced name `<mount>__<name>` is
# unambiguous. `__` is excluded by the validator on `SubGraphRef.mount_point`.
_MOUNT_POINT: Final = r"^[A-Za-z][A-Za-z0-9_]*$"


class SubGraphRef(BaseModel):
    """A versioned sub-graph referenced by a parent algorithm (FR-217).

    The sub-graph is a versioned artifact (`sub_graph:slug@version`) mounted at a named
    point in the parent's DAG; it is inlined at bundle time (W9-3). The mount is a node of
    the parent's graph: it consumes the parent values `inputs` maps its input ports to, and
    produces the parent names `outputs` maps its output ports to (`RL-1309` DP-3; RL 9586).
    Whether the maps are complete against the pinned version's ports is compile's to check.

    `purposes` selects the quote purposes the mount is inlined for (`RL-1344` section 2): absent,
    it is mounted for every purpose; present, it is the non-empty, duplicate-free subset of
    `mid_term_adjustment` and `cancellation`. A purpose mount re-produces a parent name
    (`RL-1628`, DP-S3-1 (d)): it maps an input port and an output port to the same name.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: ArtifactRef
    mount_point: str = Field(pattern=_MOUNT_POINT)
    inputs: dict[str, str] = Field(default_factory=dict)
    outputs: dict[str, str] = Field(default_factory=dict)
    purposes: list[MountPurpose] | None = None

    @field_validator("purposes")
    @classmethod
    def _purposes_are_non_empty_and_distinct(
        cls, value: list[MountPurpose] | None
    ) -> list[MountPurpose] | None:
        """`RL-1344` section 2.2: absent means always mounted; present, non-empty, no duplicates."""
        if value is None:
            return value
        if not value:
            raise InputFreeError("purposes must not be empty; omit it to mount for every purpose")
        if len(set(value)) != len(value):
            raise InputFreeError("purposes must not repeat a purpose")
        return value

    @field_validator("mount_point")
    @classmethod
    def _no_namespace_separator(cls, value: str) -> str:
        if "__" in value:
            raise InputFreeError("mount_point must not contain the namespace separator '__'")
        return value


@dataclass(frozen=True)
class _MountNode:
    """A sub-graph mount seen as a graph node (`RL-1309` DP-3 item 4): it consumes its mapped
    input values and produces its mapped output names, like a step."""

    step_id: str
    consumes: list[str]
    produces: list[str]


_Node = RatingStep | _MountNode


def _as_list(value: str | list[str]) -> list[str]:
    return value if isinstance(value, list) else [value]


def _produced_by(steps: Sequence[_Node]) -> dict[str, list[str]]:
    produced: dict[str, list[str]] = {}
    for step in steps:
        for name in _as_list(step.produces):
            produced.setdefault(name, []).append(step.step_id)
    return produced


def _consumed_by(steps: Sequence[_Node]) -> dict[str, list[str]]:
    consumed: dict[str, list[str]] = {}
    for step in steps:
        for name in _as_list(step.consumes):
            consumed.setdefault(name, []).append(step.step_id)
    return consumed


class ValidationIssue(BaseModel):
    """One named problem found in a Rating Algorithm.

    `code` is the stable machine code the API maps to a problem response; `step_id` and
    `field` locate the offending part of the algorithm.
    """

    model_config = ConfigDict(frozen=True)

    code: str
    message: str
    step_id: str | None = None
    field: str | None = None


class AlgorithmValidationReport(BaseModel):
    """The 200 of `POST /rating-algorithms/validate`: every issue, located (RL-1474 item 4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    issues: list[ValidationIssue]


class RatingAlgorithmDraft(BaseModel):
    """A Rating Algorithm's field set, without its graph invariants (03 §4.1; RL-1474 item 1).

    The body of `POST /rating-algorithms` (WK-675 S2) and of S3's validate route: a graph
    that breaks an invariant reaches the handler, which validates it into `RatingAlgorithm`
    and refuses with the invariant's own code, not a generic request-validation 422.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Slug
    version: int = Field(ge=1)
    input_contract: list[InputContractField]
    outputs: list[AlgorithmOutput]
    steps: list[RatingStep]
    sub_graphs: list[SubGraphRef] = Field(default_factory=list)


class RatingAlgorithmSaved(BaseModel):
    """The 201 of `POST /rating-algorithms`: the saved version's id and address (DP-S2-2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    slug: Slug
    version: int = Field(ge=1)


class RatingAlgorithm(RatingAlgorithmDraft):
    """A Rating Algorithm: the declarative DAG of rating steps (03 §4.1).

    Invariants (spec §4.1): the DAG is acyclic; every `consumes` name is produced by
    exactly one upstream step; every declared output has an `output` step; no step is
    unreachable from an `input` and unreferenced by an `output` (FR-212). Enforced
    here at the shape level; the strict save-time validation (types, determinism) is
    W9-2.
    """

    @model_validator(mode="after")
    def _graph_invariants(self) -> RatingAlgorithm:
        tagged = _graph_issues(self)
        if not tagged:
            return self
        rule, _ = tagged[0]
        # Every rule raises its own literal: the step id, value name, port or output the validate
        # route reports (RL-1474) is not put in a message that also renders when a stored
        # algorithm fails re-validation, or is inlined on the compile path (NFR-499; #1712 S7c).
        # The one place a caller needs is `InputFreeError.located`, which is never rendered.
        match rule:
            case _GraphRule.CYCLE:
                raise GraphCycleError("the rating DAG contains a cycle (FR-212)")
            case _GraphRule.MOUNT_INPUT_BLANK | _GraphRule.VALUE_UNDEFINED:
                raise GraphUnresolvedRefError(_UNRESOLVED_REF_TEXT[rule])
            case _GraphRule.STEP_ID_UNIQUE:
                raise InputFreeError("every step_id is unique (FR-215)")
            case _GraphRule.MOUNT_POINT_UNIQUE:
                raise InputFreeError(
                    "every mount_point is unique among the step_ids and the other mounts "
                    "(FR-215, RL-1309 DP-3)"
                )
            case _GraphRule.MOUNT_OUTPUT_BLANK:
                raise InputFreeError(
                    "a mount maps an output port to a blank name; omit the port to leave it "
                    "unmapped (FR-217)"
                )
            case _GraphRule.OUTPUT_HAS_NO_STEP:
                raise InputFreeError(
                    "a declared output has no output step (FR-214)",
                    located={"output": self._first_output_without_step()},
                )
            case _GraphRule.PRODUCERS_NOT_A_CHAIN:
                raise InputFreeError(
                    "a value is produced by steps that do not form a single re-production "
                    "chain (FR-212)"
                )
            case _GraphRule.STEP_UNREACHABLE:
                raise InputFreeError(
                    "a step is unreachable from any input and referenced by no output (FR-212)"
                )
            case _GraphRule.PURPOSE_MOUNT_REACHES_RISK_PRICE:
                raise InputFreeError(
                    "a purpose mount reaches the risk_premium_minor output: one risk price "
                    "(FR-218)"
                )

    def _first_output_without_step(self) -> str:
        with_step = {s.output_name for s in self.steps if isinstance(s, RatingOutputStep)}
        return next(out.name for out in self.outputs if out.name not in with_step)

    @staticmethod
    def _reachable(
        start: set[str],
        step_by_id: Mapping[str, _Node],
        produced: dict[str, list[str]],
        consumed: dict[str, list[str]],
    ) -> set[str]:
        """Steps reachable from `start`, following produces -> consumes edges."""
        seen: set[str] = set()
        queue = list(start)
        while queue:
            sid = queue.pop()
            if sid in seen:
                continue
            seen.add(sid)
            for name in _as_list(step_by_id[sid].produces):
                for consumer in consumed.get(name, []):
                    queue.append(consumer)
        return seen

    @staticmethod
    def _reaches_output(
        start: set[str],
        step_by_id: Mapping[str, _Node],
        produced: dict[str, list[str]],
        consumed: dict[str, list[str]],
    ) -> set[str]:
        """Steps that feed (transitively) an output step, walking consumers -> producers."""
        seen: set[str] = set()
        queue = list(start)
        while queue:
            sid = queue.pop()
            if sid in seen:
                continue
            seen.add(sid)
            for name in _as_list(step_by_id[sid].consumes):
                for producer in produced.get(name, []):
                    queue.append(producer)
        return seen


_RISK_PREMIUM_OUTPUT: Final = "risk_premium_minor"
"""The declared output that carries the one risk price (FR-218, `RL-1628` R1)."""


class _GraphRule(StrEnum):
    """Which graph rule an issue breaks. Private: `RatingAlgorithm` raises one literal,
    input-free message per rule, and the validate route reports the issues themselves."""

    STEP_ID_UNIQUE = "step_id_unique"
    MOUNT_POINT_UNIQUE = "mount_point_unique"
    MOUNT_INPUT_BLANK = "mount_input_blank"
    MOUNT_OUTPUT_BLANK = "mount_output_blank"
    OUTPUT_HAS_NO_STEP = "output_has_no_step"
    VALUE_UNDEFINED = "value_undefined"
    CYCLE = "cycle"
    PRODUCERS_NOT_A_CHAIN = "producers_not_a_chain"
    STEP_UNREACHABLE = "step_unreachable"
    PURPOSE_MOUNT_REACHES_RISK_PRICE = "purpose_mount_reaches_risk_price"


_TaggedIssue = tuple[_GraphRule, ValidationIssue]

#: The literal each unresolved-reference rule raises with (#1712 S7c): no step id, value name or
#: port, which `graph_invariant_issues` reports on the issue's `step_id` instead.
_UNRESOLVED_REF_TEXT = {
    _GraphRule.MOUNT_INPUT_BLANK: (
        "a mount leaves an input port unmapped: its parent name is blank (FR-217)"
    ),
    _GraphRule.VALUE_UNDEFINED: (
        "a step consumes an undefined value: no step or mount produces it (FR-212)"
    ),
}


def graph_invariant_issues(draft: RatingAlgorithmDraft) -> list[ValidationIssue]:
    """Every graph-invariant breach of `draft`, located, in the order saving checks them.

    The one definition of FR-212/214/215's graph rules: `RatingAlgorithm` raises on the
    first issue returned, and the validate route (RL-1474) reports all of them. A
    duplicated `step_id` ends the check (the graph cannot be indexed); a mount port mapped to
    a blank parent name is reported on the mount, naming the port, and counts as neither
    consumed nor produced (FR-217, `RL-1876`); an ambiguous producer is only reported when
    there is no cycle (no topological order exists).

    FR-212 holds for each purpose's graph (`RL-1344` section 3): the steps with the mounts
    selected for that purpose, once per purpose some mount selects, and then the steps with the
    unconditional mounts alone, which is what every other purpose is priced by. An algorithm
    with no purpose mount has the one graph, and is checked exactly as before.
    """
    return [issue for _, issue in _graph_issues(draft)]


def _graph_issues(draft: RatingAlgorithmDraft) -> list[_TaggedIssue]:
    """`graph_invariant_issues`, each issue tagged with the rule it breaks."""
    steps = draft.steps
    issues: list[_TaggedIssue] = []

    seen: set[str] = set()
    for step in steps:
        if step.step_id in seen:
            issues.append(
                (
                    _GraphRule.STEP_ID_UNIQUE,
                    ValidationIssue(
                        code="VALIDATION_FAILED",
                        message="every step_id is unique (FR-215)",
                        step_id=step.step_id,
                    ),
                )
            )
        seen.add(step.step_id)

    # A mount is a node (RL-1309 DP-3 items 2 to 4): its `mount_point` is unique among the
    # step_ids and the other mounts, it consumes its mapped inputs and produces its mapped
    # outputs, and the checks below count it. The orphan check stays on real steps.
    mount_points = [m.mount_point for m in draft.sub_graphs]
    if len(mount_points) != len(set(mount_points)) or set(mount_points) & seen:
        issues.append(
            (
                _GraphRule.MOUNT_POINT_UNIQUE,
                ValidationIssue(
                    code="VALIDATION_FAILED",
                    message=(
                        "every mount_point is unique among the step_ids and the other mounts "
                        "(FR-215, RL-1309 DP-3)"
                    ),
                ),
            )
        )
    if issues:
        return issues

    # A mapped parent name is never blank (RL-1876): refuse it on the mount, naming the port, and
    # leave blank names out of the graph below so they are neither consumed nor produced.
    for m in draft.sub_graphs:
        for port, name in m.inputs.items():
            if not name.strip():
                issues.append(
                    (
                        _GraphRule.MOUNT_INPUT_BLANK,
                        ValidationIssue(
                            code="RATING_GRAPH_UNRESOLVED_REF",
                            message=(
                                f"mount '{m.mount_point}' leaves input port '{port}' unmapped: "
                                "its parent name is blank (FR-217)"
                            ),
                            step_id=m.mount_point,
                        ),
                    )
                )
        for port, name in m.outputs.items():
            if not name.strip():
                issues.append(
                    (
                        _GraphRule.MOUNT_OUTPUT_BLANK,
                        ValidationIssue(
                            code="VALIDATION_FAILED",
                            message=(
                                f"mount '{m.mount_point}' maps output port '{port}' to a blank "
                                "name; omit the port to leave it unmapped (FR-217)"
                            ),
                            step_id=m.mount_point,
                        ),
                    )
                )

    def _named(names: Iterable[str]) -> list[str]:
        return [n for n in names if n.strip()]

    selected = sorted({p for m in draft.sub_graphs for p in m.purposes or []})
    purpose_only: dict[str, list[str]] = {}
    for m in draft.sub_graphs:
        for name in _named(m.outputs.values()):
            purpose_only.setdefault(name, []).extend(m.purposes or [])

    found: dict[tuple[str, str, str | None], _TaggedIssue] = {}
    for purpose in [*selected, None]:
        mounts = [
            _MountNode(m.mount_point, _named(m.inputs.values()), _named(m.outputs.values()))
            for m in draft.sub_graphs
            if m.purposes is None or (purpose is not None and purpose in m.purposes)
        ]
        purpose_mounts = {
            m.mount_point for m in draft.sub_graphs if m.purposes is not None
        }
        for tagged in _graph_pass_issues(draft, mounts, purpose_mounts, purpose_only):
            issue = tagged[1]
            found.setdefault((issue.code, issue.message, issue.step_id), tagged)
    return [*issues, *found.values()]


def _graph_pass_issues(
    draft: RatingAlgorithmDraft,
    mounts: list[_MountNode],
    purpose_mounts: set[str],
    purpose_only: Mapping[str, list[str]],
) -> list[_TaggedIssue]:
    """FR-212/214/215 over `draft.steps` and the given `mounts`: one purpose's graph.

    `purpose_mounts` are the mount points that carry a `purposes` selector; none of their steps
    may reach the risk-premium output (`RL-1628` R1). `purpose_only` maps a parent name to the
    purposes of the mounts that produce it, so an unresolved name can say which purpose graph
    produces it.
    """
    steps = draft.steps
    issues: list[_TaggedIssue] = []
    nodes: list[_Node] = [*steps, *mounts]

    produced = _produced_by(nodes)
    consumed = _consumed_by(nodes)

    # FR-214: every declared output has an output step.
    output_steps = {s.output_name for s in steps if isinstance(s, RatingOutputStep)}
    for out in draft.outputs:
        if out.name not in output_steps:
            issues.append(
                (
                    _GraphRule.OUTPUT_HAS_NO_STEP,
                    ValidationIssue(
                        code="VALIDATION_FAILED",
                        message=f"declared output {out.name!r} has no output step (FR-214)",
                    ),
                )
            )

    # Build the dependency graph: edge A -> B when B consumes a name A produces.
    # A step never depends on itself, even when it re-produces a name it consumed
    # (the clamp pattern) - the self-edge is excluded.
    dependencies: dict[str, set[str]] = {s.step_id: set() for s in nodes}
    for node in nodes:
        for name in _as_list(node.consumes):
            producers = produced.get(name)
            if not producers:
                issues.append(
                    (
                        _GraphRule.VALUE_UNDEFINED,
                        ValidationIssue(
                            code="RATING_GRAPH_UNRESOLVED_REF",
                            message=(
                                f"step {node.step_id!r} consumes undefined value {name!r} "
                                "(FR-212)" + _only_in(purpose_only.get(name))
                            ),
                            step_id=node.step_id,
                        ),
                    )
                )
                continue
            dependencies[node.step_id].update(pid for pid in producers if pid != node.step_id)

    # Kahn's algorithm - a cycle fails (FR-212). Steps Kahn leaves unordered are on a
    # cycle or downstream of one; only a step that reaches itself is ON a cycle.
    order: list[str] = []
    pending = {s.step_id: len(dependencies[s.step_id]) for s in nodes}
    ready = [sid for sid, n in pending.items() if n == 0]
    while ready:
        sid = ready.pop()
        order.append(sid)
        for other in nodes:
            if sid in dependencies[other.step_id]:
                pending[other.step_id] -= 1
                if pending[other.step_id] == 0:
                    ready.append(other.step_id)
    ordered = set(order)
    has_cycle = len(order) != len(nodes)
    if has_cycle:
        for node in nodes:
            if node.step_id in ordered:
                continue
            reach: set[str] = set()
            queue = list(dependencies[node.step_id])
            while queue:
                sid = queue.pop()
                if sid not in reach:
                    reach.add(sid)
                    queue.extend(dependencies[sid])
            if node.step_id in reach:
                issues.append(
                    (
                        _GraphRule.CYCLE,
                        ValidationIssue(
                            code="RATING_GRAPH_CYCLIC",
                            message=f"step {node.step_id!r} lies on a cycle (FR-212)",
                            step_id=node.step_id,
                        ),
                    )
                )

    step_by_id: dict[str, _Node] = {s.step_id: s for s in nodes}

    # A value may be re-produced only as a chain: each producer after the first
    # consumes the name, so the value has exactly one *effective* producer (the last
    # in topological order). Two unrelated producers of the same name are ambiguous
    # (FR-212). This is what lets a `constraint` clamp a value in place: it
    # consumes the value and re-produces it, ordered after the original producer.
    if not has_cycle:
        position = {sid: i for i, sid in enumerate(order)}
        for name, producers in produced.items():
            if len(producers) < 2:
                continue
            by_position = sorted(producers, key=lambda pid: position[pid])
            for _prev, nxt in pairwise(by_position):
                if name not in _as_list(step_by_id[nxt].consumes):
                    issues.append(
                        (
                            _GraphRule.PRODUCERS_NOT_A_CHAIN,
                            ValidationIssue(
                                code="VALIDATION_FAILED",
                                message=(
                                    f"value {name!r} is produced by {len(producers)} steps "
                                    "that do not form a single re-production chain (FR-212)"
                                ),
                                step_id=nxt,
                            ),
                        )
                    )

    # No orphan: a step unreachable from an `input` AND unreferenced by an `output`.
    reachable_from_input = RatingAlgorithm._reachable(
        {s.step_id for s in steps if isinstance(s, RatingInputStep)},
        step_by_id, produced, consumed,
    )
    feeds_output = RatingAlgorithm._reaches_output(
        {s.step_id for s in steps if isinstance(s, RatingOutputStep)},
        step_by_id, produced, consumed,
    )
    for step in steps:
        if step.step_id not in reachable_from_input and step.step_id not in feeds_output:
            issues.append(
                (
                    _GraphRule.STEP_UNREACHABLE,
                    ValidationIssue(
                        code="VALIDATION_FAILED",
                        message=(
                            f"step {step.step_id!r} is unreachable from any input and "
                            "referenced by no output (FR-212)"
                        ),
                        step_id=step.step_id,
                    ),
                )
            )

    # One risk price (FR-218, RL-1628 R1): no step of a purpose mount reaches the output that
    # carries the risk premium.
    risk_outputs = {
        s.step_id
        for s in steps
        if isinstance(s, RatingOutputStep) and s.output_name == _RISK_PREMIUM_OUTPUT
    }
    for node in mounts:
        if node.step_id in purpose_mounts and risk_outputs & RatingAlgorithm._reachable(
            {node.step_id}, step_by_id, produced, consumed
        ):
            issues.append(
                (
                    _GraphRule.PURPOSE_MOUNT_REACHES_RISK_PRICE,
                    ValidationIssue(
                        code="VALIDATION_FAILED",
                        message=(
                            f"purpose mount {node.step_id!r} reaches the "
                            f"{_RISK_PREMIUM_OUTPUT!r} output: one risk price (FR-218)"
                        ),
                        step_id=node.step_id,
                    ),
                )
            )
    return issues


def _only_in(purposes: list[str] | None) -> str:
    """The suffix naming the purpose graphs that produce an otherwise unresolved name."""
    if not purposes:
        return ""
    return f"; only a mount for {', '.join(sorted(set(purposes)))} produces it (FR-218)"


class AlgorithmStepChange(BaseModel):
    """One changed field on a step that exists in both versions (FR-219)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    field: str
    before: Any = None
    after: Any = None


class AlgorithmTableRepoint(BaseModel):
    """A `table` or `lookup` step whose artifact reference changed (FR-219)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: str
    field: str
    before: ArtifactRef
    after: ArtifactRef


class AlgorithmSubGraphChange(BaseModel):
    """One sub-graph mount that differs between two versions (FR-219; `RL-1309` DP-1 item 3).

    `before` / `after` are the mounted versions (`None` where the mount is absent on that side),
    `ports_changed` says the port map differs, `purposes_changed` says the `purposes` selector
    differs (`RL-1344` acceptance 5), and `steps` is the inner step diff of the two
    pinned fragments, present only when the caller supplied both and the version moved.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    mount_point: str
    before: ArtifactRef | None = None
    after: ArtifactRef | None = None
    ports_changed: bool = False
    purposes_changed: bool = False
    steps: AlgorithmDiff | None = None


class InterfaceDelta(BaseModel):
    """One input-contract field or output that differs between two versions (FR-1399)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    change: Literal["added", "removed", "changed"]


def _interface_deltas(
    old: Sequence[InputContractField] | Sequence[AlgorithmOutput],
    new: Sequence[InputContractField] | Sequence[AlgorithmOutput],
) -> list[InterfaceDelta]:
    """Added, removed and changed entries by name, sorted by name."""
    old_by = {e.name: e for e in old}
    new_by = {e.name: e for e in new}
    deltas = [InterfaceDelta(name=n, change="added") for n in new_by.keys() - old_by.keys()]
    deltas += [InterfaceDelta(name=n, change="removed") for n in old_by.keys() - new_by.keys()]
    deltas += [
        InterfaceDelta(name=n, change="changed")
        for n in old_by.keys() & new_by.keys()
        if old_by[n].model_dump() != new_by[n].model_dump()
    ]
    return sorted(deltas, key=lambda d: d.name)


class AlgorithmDiff(BaseModel):
    """The structural diff between two algorithm versions (FR-219)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    added_steps: list[str] = Field(default_factory=list)
    removed_steps: list[str] = Field(default_factory=list)
    changed_steps: list[AlgorithmStepChange] = Field(default_factory=list)
    repointed_tables: list[AlgorithmTableRepoint] = Field(default_factory=list)
    input_contract_changed: bool = False
    outputs_changed: bool = False
    # WK-1250 Slice 2 (RL-1309 DP-1 item 3): a sub-graph mount re-pointed, added or removed.
    sub_graph_mounts: list[AlgorithmSubGraphChange] = Field(default_factory=list)
    input_contract_deltas: list[InterfaceDelta] = Field(default_factory=list)
    output_deltas: list[InterfaceDelta] = Field(default_factory=list)

    @property
    def summary(self) -> str:
        parts: list[str] = []
        if self.added_steps:
            parts.append(f"{len(self.added_steps)} step(s) added")
        if self.removed_steps:
            parts.append(f"{len(self.removed_steps)} step(s) removed")
        if self.changed_steps:
            parts.append(f"{len(self.changed_steps)} field change(s)")
        if self.repointed_tables:
            parts.append(f"{len(self.repointed_tables)} table(s) re-pointed")
        if self.sub_graph_mounts:
            parts.append(f"{len(self.sub_graph_mounts)} sub-graph mount(s) changed")
        if self.input_contract_changed:
            parts.append("input contract changed")
        if self.outputs_changed:
            parts.append("outputs changed")
        return ", ".join(parts) if parts else "no structural change"


class _FragmentLike(Protocol):
    """What the diff reads of a stored sub-graph (`model_schema.sub_graphs.SubGraph`, which
    imports this module, so it cannot be named here)."""

    @property
    def inputs(self) -> Sequence[Any]: ...
    @property
    def outputs(self) -> list[AlgorithmOutput]: ...
    @property
    def steps(self) -> list[RatingStep]: ...


def _diff_steps(
    old_steps: Sequence[RatingStep], new_steps: Sequence[RatingStep]
) -> tuple[list[str], list[str], list[AlgorithmStepChange], list[AlgorithmTableRepoint]]:
    """Steps added, removed and changed field-by-field, and tables re-pointed (FR-219)."""
    old_by_id = {s.step_id: s for s in old_steps}
    new_by_id = {s.step_id: s for s in new_steps}

    added = sorted(set(new_by_id) - set(old_by_id))
    removed = sorted(set(old_by_id) - set(new_by_id))

    changes: list[AlgorithmStepChange] = []
    repoints: list[AlgorithmTableRepoint] = []
    for sid in sorted(set(old_by_id) & set(new_by_id)):
        o, n = old_by_id[sid], new_by_id[sid]
        if isinstance(o, RatingTableStep) and isinstance(n, RatingTableStep):
            o_ref: ArtifactRef | None = o.rate_table_ref
            n_ref: ArtifactRef | None = n.rate_table_ref
            field = "rate_table_ref"
        elif isinstance(o, RatingLookupStep) and isinstance(n, RatingLookupStep):
            o_ref = o.reference_table_ref
            n_ref = n.reference_table_ref
            field = "reference_table_ref"
        else:
            o_ref = n_ref = None
            field = ""
        if o_ref is not None and n_ref is not None and o_ref != n_ref:
            repoints.append(
                AlgorithmTableRepoint(step_id=sid, field=field, before=o_ref, after=n_ref)
            )
        o_dump, n_dump = o.model_dump(), n.model_dump()
        for key in sorted(set(o_dump) | set(n_dump)):
            if o_dump.get(key) != n_dump.get(key):
                changes.append(
                    AlgorithmStepChange(
                        step_id=sid, field=key, before=o_dump.get(key), after=n_dump.get(key)
                    )
                )
    return added, removed, changes, repoints


def _diff_mounts(
    old: RatingAlgorithm,
    new: RatingAlgorithm,
    fragments: Mapping[str, _FragmentLike] | None,
) -> list[AlgorithmSubGraphChange]:
    old_by_point = {m.mount_point: m for m in old.sub_graphs}
    new_by_point = {m.mount_point: m for m in new.sub_graphs}
    found: list[AlgorithmSubGraphChange] = []
    for point in sorted(set(old_by_point) | set(new_by_point)):
        o, n = old_by_point.get(point), new_by_point.get(point)
        before, after = (o.ref if o else None), (n.ref if n else None)
        ports_changed = (o.inputs, o.outputs) != (n.inputs, n.outputs) if o and n else False
        purposes_changed = o.purposes != n.purposes if o and n else False
        if before == after and not ports_changed and not purposes_changed:
            continue
        inner: AlgorithmDiff | None = None
        if before is not None and after is not None and before != after and fragments:
            old_fragment = fragments.get(str(before))
            new_fragment = fragments.get(str(after))
            if old_fragment is not None and new_fragment is not None:
                added, removed, changes, repoints = _diff_steps(
                    old_fragment.steps, new_fragment.steps
                )
                inner = AlgorithmDiff(
                    added_steps=added,
                    removed_steps=removed,
                    changed_steps=changes,
                    repointed_tables=repoints,
                    input_contract_changed=old_fragment.inputs != new_fragment.inputs,
                    outputs_changed=old_fragment.outputs != new_fragment.outputs,
                )
        found.append(
            AlgorithmSubGraphChange(
                mount_point=point,
                before=before,
                after=after,
                ports_changed=ports_changed,
                purposes_changed=purposes_changed,
                steps=inner,
            )
        )
    return found


def diff_algorithms(
    old: RatingAlgorithm,
    new: RatingAlgorithm,
    *,
    fragments: Mapping[str, _FragmentLike] | None = None,
) -> AlgorithmDiff:
    """The structural diff between two algorithm versions (FR-219).

    Names steps added, removed, or changed field-by-field, and tables re-pointed
    (a `table`/`lookup` step's artifact reference changed). The diff is attached to
    the approval request by the API slice (W9-2/W9-3); this function computes it.

    A sub-graph mount that was added, removed, re-pointed or re-mapped is named in
    `sub_graph_mounts` (`RL-1309` DP-1 item 3). `fragments`, keyed by `str(ArtifactRef)`, supplies
    the pinned fragments of both versions so a re-point also carries the inner step changes; with
    none, the re-point is still named.
    """
    added, removed, changes, repoints = _diff_steps(old.steps, new.steps)
    return AlgorithmDiff(
        added_steps=added,
        removed_steps=removed,
        changed_steps=changes,
        repointed_tables=repoints,
        input_contract_changed=old.input_contract != new.input_contract,
        outputs_changed=old.outputs != new.outputs,
        sub_graph_mounts=_diff_mounts(old, new, fragments),
        input_contract_deltas=_interface_deltas(old.input_contract, new.input_contract),
        output_deltas=_interface_deltas(old.outputs, new.outputs),
    )


# ---------------------------------------------------------------------------
# Rate Tables (03 §3.3, FR-228, FR-229, FR-230, FR-231, FR-233, FR-234, FR-235, FR-236, FR-232) —
# versioned typed tables of factors and constants that actuaries edit when making a rate change.
#
# W10-1 adds RateTable and RateTableVersion to model-schema: keys, value
# column, storage mode (rows vs parquet), immutability invariants, and
# seeding metadata. W10-2 adds SeededFrom and RateTableDiff. W10-3 reshapes
# RateTableVersion to the 03 §4.2 wire form and adds the BulkOperation record
# (04 §4.4) and the import verdict/preview (03 §5.2).
# ---------------------------------------------------------------------------


class RateTableKeyType(StrEnum):
    """Valid types for a rate table key."""

    INT = "int"
    STRING = "string"
    DATE = "date"
    BOOL = "bool"


class RateTableValueType(StrEnum):
    """Valid types for a rate table value (FR-228, 03 §3.3)."""

    RELATIVITY = "relativity"
    MONEY_MINOR = "money_minor"
    PERCENTAGE = "percentage"
    COUNT = "count"


class RateTableStorageMode(StrEnum):
    """Storage mode for rate table cells (FR-232, 03 §3.3).

    `rows` is the default for small tables (< 250k cells); `parquet` is used
    for larger tables. Once written, the storage mode is immutable with the version.
    """

    ROWS = "rows"
    PARQUET = "parquet"


class RateTableKey(BaseModel):
    """A key column declaration (FR-228): name, type, optional Factor or Banding binding.

    `factor_ref` pins the Factor version the key is bound to (`RL-1361`); `banding_ref`
    pins a Banding with no Factor. A key carries at most one of them, and a key with
    neither is joined by its own name.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    type: RateTableKeyType
    banding_ref: ArtifactRef | None = None
    factor_ref: ArtifactRef | None = None

    @model_validator(mode="after")
    def _one_binding(self) -> RateTableKey:
        """`RL-1361` Ruled item 9: `factor_ref` is of type `factor`, and never with a Banding."""
        if self.factor_ref is not None and self.factor_ref.type != "factor":
            raise InputFreeError("factor_ref must reference a factor artifact")
        if self.factor_ref is not None and self.banding_ref is not None:
            raise InputFreeError(
                "a key carries at most one of factor_ref and banding_ref (FR-228)"
            )
        return self


class RateTableValue(BaseModel):
    """A value column declaration (FR-228): name, type, unit, optional bounds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    type: RateTableValueType
    unit: str
    min: SchemaDecimal | int | None = None
    max: SchemaDecimal | int | None = None


class RateTableCell(RootModel[dict[str, str]]):
    """One rate table row in §4.2's form: key columns and the value column, every value a
    string (a key level or a decimal string). RL-1475 item 2; FR-228's columns are data,
    so the keys are open and the value type is closed."""


class RateTable(BaseModel):
    """A Rate Table definition (FR-228, FR-236, 03 §3.3).

    A typed table with declared key columns (each bound to a Factor or banded input),
    a declared value column with type and unit, an optional default row, and a
    rateable/diagnostic flag.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Slug
    version: int = Field(ge=1)
    rateable: bool
    storage: RateTableStorageMode
    keys: list[RateTableKey]
    value: RateTableValue
    default_row: RateTableCell | None = None


class SeededFrom(BaseModel):
    """The seed origin of a rate table version (03 §4.2, FR-230).

    The pinned source model reference and the timestamp at which the relativities were
    imported, so "how far have we moved from the technical rate?" is answerable by
    diffing against this origin.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_ref: ArtifactRef
    seeded_at: datetime


class RateTableDiff(BaseModel):
    """A cell-level diff between two rate table versions (03 §4.2, FR-231).

    `changed_cells` is the number of cells whose value differs. The two percentages are
    `None` where there is nothing to compare (no cells, or no cell has a non-zero
    baseline); percentages are Decimals, serialised as strings, never JSON floats (R2).

    `portfolio_exposure` and `matched_exposure` (`RL-1361` item 4) are the named portfolio's
    total exposure and the exposure that mapped to a cell of the current version. Both are
    `None` when no portfolio is named, which tells an unweighted diff from a weighted one
    whose mean is `None` (no weight on a changed cell, or only zero-weight cells).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed_cells: int = Field(ge=0)
    max_abs_change_pct: SchemaDecimal | None = None
    exposure_weighted_mean_change_pct: SchemaDecimal | None = None
    portfolio_exposure: SchemaDecimal | None = None
    matched_exposure: SchemaDecimal | None = None


class RateTableDiffCell(BaseModel):
    """One changed cell of a rate table diff (03 §4.2, FR-231, `RL-1418` T2).

    `key` holds each declared key's name and the cell's stored value for it. `change` says
    whether the cell was added, removed or changed. The values are decimal strings on the
    wire (R2), null on the side where the cell is absent. `abs_change` is
    `current_value - baseline_value` and `rel_change_pct` is that over `baseline_value` x 100;
    each is null unless both values are present, and the percentage also when the baseline is
    zero. `weight` is the cell's Σ exposure (FR-231): `"0"` for a current cell whose Σ is 0 or
    that no portfolio row maps to, and null when no portfolio is named or the cell is
    `removed`, because rows map only to cells of the current version.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: dict[str, str]
    change: Literal["added", "removed", "changed"]
    baseline_value: SchemaDecimal | None = None
    current_value: SchemaDecimal | None = None
    abs_change: SchemaDecimal | None = None
    rel_change_pct: SchemaDecimal | None = None
    weight: SchemaDecimal | None = None


class RateTableChange(BaseModel):
    """One rate table whose pinned version differs between the baseline and a version
    (FR-242's drafted change summary; `RL-1498` DP-E1-5).

    `from_ref` / `to_ref` are the pins on the baseline and on the version; `None` marks a
    table pinned on one side only. `diff` is the unweighted cell diff (FR-231); it is `None`
    when `pending` (a `storage: parquet` side is not computed here, FR-232) or when the table
    is on one side only. `step_id` is the `table` step whose rate-table reference this entry
    pairs (FR-219's pairing by `step_id`); `None` for a pin no step entry names, paired by slug
    only when it is the one such ref on each side (`RL-1707`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    step_id: str | None = None
    from_ref: ArtifactRef | None = None
    to_ref: ArtifactRef | None = None
    diff: RateTableDiff | None = None
    pending: bool = False


class ChangeSummaryDraft(BaseModel):
    """The drafted change summary of a Rating Version (03 FR-242; WF-699 E1; `RL-1498`).

    Drafted from the structural diff (FR-219) and the rate-table diffs (FR-231) against
    `baseline`, the most recently approved other version of the same algorithm. `baseline` is
    `None` when there is none; `structural_diff` is `None` when there is no baseline or the
    baseline has no algorithm. `text` states *what* changed and ends with the empty `Why:` and
    `Expected impact:` labels for the actuary. Nothing is stored.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    baseline: ArtifactRef | None = None
    structural_diff: AlgorithmDiff | None = None
    rate_tables: list[RateTableChange] = Field(default_factory=list)
    text: str


#: The key filter of 03 §5.2: exact-value match over the table's declared keys.
KeyFilter = dict[str, list[str]]


class BulkOperationResult(BaseModel):
    """The outcome of a bulk operation (04 §4.4): what changed and what it created."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed_cells: int = Field(ge=0)
    new_version: ArtifactRef


class BulkOperationBase(BaseModel):
    """The fields every BulkOperation carries (04 §4.4): applied_to and result."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    applied_to: ArtifactRef
    result: BulkOperationResult


class UpliftTableParameters(BaseModel):
    """`uplift_table`'s parameters (04 §4.4): the percentage, applied to every cell."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    percentage: DecimalStr


class UpliftByFilterParameters(BaseModel):
    """`uplift_by_filter`'s parameters (04 §4.4): the percentage plus the key filter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    percentage: DecimalStr
    filter: KeyFilter


class FloorAndCapParameters(BaseModel):
    """`floor_and_cap`'s parameters (04 §4.4): the clamp bounds, decimal strings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    floor: DecimalStr
    cap: DecimalStr


class RebaseToLevelParameters(BaseModel):
    """`rebase_to_level`'s parameters (04 §4.4): the reference level that becomes 1.0."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_level: KeyFilter


class BulkOperationContext(BaseModel):
    """FR-2082 (7): the decimal context a computing bulk operation ran in, recorded with its
    parameters (04 §4.4). The operation writes it; no request carries it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    precision: int = Field(ge=1)
    places: int = Field(ge=0)
    rounding: Literal["half_even"]
    version: int = Field(ge=1)


class UpliftTableRecordedParameters(UpliftTableParameters):
    """The record's parameters: the request's, plus the context (FR-2082). `None` on a record
    written before FR-2082, which reads as ambient 28 digits, factor and product each rounded.
    It is not dumped when `None`, so a stored record's bytes do not move."""

    context: BulkOperationContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class UpliftByFilterRecordedParameters(UpliftByFilterParameters):
    """As `UpliftTableRecordedParameters`, for `uplift_by_filter` (FR-2082)."""

    context: BulkOperationContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class RebaseToLevelRecordedParameters(RebaseToLevelParameters):
    """As `UpliftTableRecordedParameters`, for `rebase_to_level` (FR-2082)."""

    context: BulkOperationContext | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


# The request body of `POST .../bulk-operation` (03 §5.1): the record's `kind` and
# `parameters`, written once. `applied_to` and `result` are the server's, so they are
# not request fields and `extra="forbid"` refuses them. Each record below inherits its
# request first, so the pairing is defined once; `BulkOperationBase` stays first in the
# record's field order (applied_to, result, kind, parameters), which fixes the stored
# JSON order.
class UpliftTableRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["uplift_table"]
    parameters: UpliftTableParameters


class UpliftByFilterRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["uplift_by_filter"]
    parameters: UpliftByFilterParameters


class FloorAndCapRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["floor_and_cap"]
    parameters: FloorAndCapParameters


class RebaseToLevelRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["rebase_to_level"]
    parameters: RebaseToLevelParameters


#: The bulk-operation request body (03 §5.1), discriminated on `kind`.
BulkOperationRequest = Annotated[
    UpliftTableRequest | UpliftByFilterRequest | FloorAndCapRequest | RebaseToLevelRequest,
    Field(discriminator="kind"),
]

#: The wire-parse path for a bulk-operation request — dict in, member out.
BULK_OPERATION_REQUEST_ADAPTER: Final[TypeAdapter[BulkOperationRequest]] = TypeAdapter(
    BulkOperationRequest
)


class UpliftTableOperation(UpliftTableRequest, BulkOperationBase):
    parameters: UpliftTableRecordedParameters


class UpliftByFilterOperation(UpliftByFilterRequest, BulkOperationBase):
    parameters: UpliftByFilterRecordedParameters


class FloorAndCapOperation(FloorAndCapRequest, BulkOperationBase):
    pass


class RebaseToLevelOperation(RebaseToLevelRequest, BulkOperationBase):
    parameters: RebaseToLevelRecordedParameters


#: The BulkOperation record (04 §4.4), discriminated on `kind`. A version created by a
#: bulk operation carries it as `created_by_operation` (03 §4.2).
BulkOperation = Annotated[
    UpliftTableOperation
    | UpliftByFilterOperation
    | FloorAndCapOperation
    | RebaseToLevelOperation,
    Field(discriminator="kind"),
]

#: The wire-parse path for a BulkOperation payload — dict in, member out. An
#: `Annotated` union alias is not directly callable, so the boundary parses through
#: the adapter (the `MODEL_SPEC_ADAPTER` precedent in modelling.py).
BULK_OPERATION_ADAPTER: Final[TypeAdapter[BulkOperation]] = TypeAdapter(BulkOperation)


class ImportVerdict(BaseModel):
    """The source identity of a version created by import (03 §4.2, 03 §5.2).

    `round_trip` is the strict verdict: the file parsed back to exactly the cells it was
    exported from, so an import can never silently drop or re-type a cell. `applied_to`
    names the addressed baseline version (the import endpoint addresses `{slug}@{version}`),
    so the seed-lineage inheritance check (03 §4.2) is expressible at save time and
    auditable after.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    round_trip: Literal["passed"]
    applied_to: ArtifactRef


class ImportPreview(BaseModel):
    """The import preview (03 §5.2): the would-be version's diff plus the verdict."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    diff: RateTableDiff
    created_by_import: ImportVerdict


class ManualEdit(BaseModel):
    """The provenance of a version created by the manual-edit route (03 §4.2, RL-1555 item 2).

    `applied_to` names the base version edited, in `ImportVerdict.applied_to`'s form;
    `edited_cells` is the number of edits applied. It is what tells a hand-edited version
    from a re-seed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    applied_to: ArtifactRef
    edited_cells: int = Field(ge=1)


class RateTableManualEdit(BaseModel):
    """`POST /api/v1/rate-tables/{slug}/versions` body (FR-229, `03` §5.1, RL-1555 item 1).

    `edits` are full rows of keys that `base_version` has, a key at most once (checked
    against the base, which the route holds). `confirm: false` previews; `true` creates.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_version: int = Field(ge=1)
    edits: list[RateTableCell] = Field(min_length=1)
    change_note: str
    confirm: bool = False

    @field_validator("change_note")
    @classmethod
    def _change_note_is_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise InputFreeError("change_note is required and must be non-empty (FR-229)")
        return stripped


class SeedFromModelRequest(BaseModel):
    """`POST /api/v1/rate-tables/{slug}/seed-from-model` body (FR-230, `03` §5.1).

    One seed request names one Factor of an approved model (`RL-1361` section A);
    `factor` is the Factor's slug, a key of the model's relativities. Exactly three
    fields, and an unknown field is refused (`RL-1375` DP-3).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_ref: ArtifactRef
    factor: str = Field(min_length=1)
    change_note: str

    @field_validator("model_ref")
    @classmethod
    def _model_ref_is_a_model(cls, value: ArtifactRef) -> ArtifactRef:
        if value.type != "model":
            raise InputFreeError("model_ref must reference a model artifact")
        return value

    @field_validator("change_note")
    @classmethod
    def _change_note_is_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise InputFreeError("change_note is required and must be non-empty (FR-229)")
        return stripped


class RateTableVersion(BaseModel):
    """A Rate Table Version (FR-229, FR-232, 03 §4.2).

    An immutable version of one rate table, in the §4.2 wire form: the definition
    (`keys`, `value`, `default_row`), the cells (`rows` for row storage, `cells` as a
    parquet BlobRef above the threshold), the seed origin, and the creation metadata.
    Editing produces a new version with a required change note. The storage mode is
    fixed when the version is written and immutable with it (FR-232), and a version
    is created by a seed, an operation or an import — never more than one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: Slug
    version: int = Field(ge=1)
    rateable: bool
    storage: RateTableStorageMode
    keys: list[RateTableKey]
    value: RateTableValue
    default_row: RateTableCell | None = None
    rows: list[RateTableCell] | None = None
    cells: BlobRef | None = None
    change_note: str
    seeded_from: SeededFrom | None = None
    created_by_operation: BulkOperation | None = None
    created_by_import: ImportVerdict | None = None
    created_by_edit: ManualEdit | None = None

    @model_validator(mode="after")
    def _cells_match_storage_mode(self) -> RateTableVersion:
        """Cells are inline rows under the threshold, a parquet BlobRef above it."""
        if self.storage == RateTableStorageMode.ROWS:
            if self.rows is None or self.cells is not None:
                raise InputFreeError(
                    "a rows-stored version carries inline rows and no blob (FR-232)"
                )
        elif self.rows is not None or self.cells is None:
            raise InputFreeError(
                "a parquet version addresses its cells by a BlobRef, never inline "
                "rows (FR-232)"
            )
        return self

    @model_validator(mode="after")
    def _one_creation_path(self) -> RateTableVersion:
        paths = (self.created_by_operation, self.created_by_import, self.created_by_edit)
        if sum(path is not None for path in paths) > 1:
            raise InputFreeError(
                "a version is created by an operation, an import or a manual edit, "
                "never more than one (03 §4.2)"
            )
        return self
