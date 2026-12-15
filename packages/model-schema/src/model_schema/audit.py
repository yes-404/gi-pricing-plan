"""The Audit Event and its hash chain (`06` §4.5, FR-368, FR-369, FR-370, FR-371, FR-372, FR-374,
FR-375).

> **R2** — The audit log is append-only and complete. Every governed transition writes its
> event in the same database transaction as the change — if the audit write fails, the
> change fails.

Two things live here rather than in the backend.

The **shape**, because every module emits one and the frontend renders it (ADR-704).

The **hash computation**, because FR-372 makes the chain a tamper-detection mechanism,
and a mechanism that can only be checked by the software under suspicion is not one. An
auditor with an exported CSV and this package must be able to recompute every hash and find
the break. That requires the serialisation to be canonical and stable — so it is pinned
here, with its own tests, and changing it is a breaking change to the audit record.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from model_schema.input_free import InputFreeError
from model_schema.jobs import JobSource, Principal
from model_schema.refs import ArtifactRef

__all__ = [
    "AnchorStatement",
    "ArtifactHistory",
    "ArtifactHistoryEntry",
    "AuditAnchor",
    "AuditEvent",
    "AuditEventListing",
    "AuditEventRecord",
    "FieldChange",
    "StatusTransition",
    "anchor_statement_bytes",
    "canonical_payload",
    "compute_event_hash",
]

HASH_PREFIX = "sha256:"
_HASH_PATTERN = r"^sha256:[a-f0-9]{64}$"

#: `{noun}.{verb_past}` — matches audit-event.schema.json. A closed enum was rejected:
#: every module adds actions, and a registry in this package would make `model-schema`
#: depend on knowing every module's vocabulary.
ACTION_PATTERN = r"^[a-z_]+\.[a-z_]+$"


class AuditEventCore(BaseModel):
    """Exactly the fields the hash covers (FR-372).

    Split out so there is **one** serialisation of the hashed content. The writer computes
    the hash from this model and the verifier recomputes it from this model; a second,
    hand-built dict of "the same" fields is how a chain ends up self-consistent in one code
    path and broken in another — which is worse than no chain, because it verifies.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    workspace_id: UUID
    at: datetime
    actor: Principal
    source: JobSource
    action: str = Field(pattern=ACTION_PATTERN)
    entity_ref: str = Field(description="Canonical `{type}:{slug}@{version}` form (ID-3).")
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    justification: str | None = None
    trace_id: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    job_id: UUID | None = Field(
        default=None, description="The Job that caused this change, where one did (FR-374)."
    )

    @field_validator("at")
    @classmethod
    def _timestamp_is_utc(cls, v: datetime) -> datetime:
        """FR-369 says UTC. A naive datetime is ambiguous the moment it is exported."""
        if v.tzinfo is None:
            raise InputFreeError("audit timestamps must be timezone-aware and UTC")
        return v


class AuditEvent(AuditEventCore):
    """One immutable record of a governed change (FR-369).

    `before`/`after` hold the changed state, not the whole entity: an audit log that
    duplicates every row is unreadable at the moment it is needed, and FR-375 forbids
    verbatim secrets and full quote inputs regardless.
    """

    prev_event_hash: str | None = Field(
        default=None,
        pattern=_HASH_PATTERN,
        description="Hash of the previous event in this workspace. Null for the first "
        "event — deliberately null rather than a sentinel, because a sentinel is "
        "indistinguishable from a real predecessor and would let a truncated chain verify.",
    )
    event_hash: str = Field(pattern=_HASH_PATTERN)

    @property
    def core(self) -> AuditEventCore:
        """The hashed subset of this event."""
        return AuditEventCore.model_validate(
            self.model_dump(include=set(AuditEventCore.model_fields))
        )

    def recompute_hash(self) -> str:
        """Recompute this event's hash from its own fields."""
        return compute_event_hash(self.core, prev_event_hash=self.prev_event_hash)

    def verify(self) -> bool:
        """True when the stored hash matches the content. See `verify_chain` in the backend."""
        return self.recompute_hash() == self.event_hash


class AuditEventRecord(AuditEvent):
    """An event as the audit API returns and exports it: `AuditEvent` plus its `sequence`.

    `sequence` is the per-workspace position the chain is ordered and verified by. It is not
    hashed (the hash covers `AuditEventCore` and `prev_event_hash` only), so an export line
    validates as this class and recomputes with `verify()` outside the platform (FR-372).
    """

    sequence: int = Field(ge=1, description="Position in the workspace's chain, from 1.")


class AuditEventListing(AuditEventRecord):
    """An event as the audit explorer's query returns it: the stored record, plus one derived
    field for the views.

    **The export is the record**, so an exported line is `AuditEventRecord` and carries nothing
    derived; this class is the query response only (`06` §4.5's dated note on C1).
    """

    current_action: str | None = Field(
        default=None,
        pattern=ACTION_PATTERN,
        description="Derived, not stored, not exported. The name this event would be written "
        "under today, set only when it differs from the stored `action` (a return from review "
        "written before the `<type>.returned` rename). `action` is always the stored name.",
    )


class FieldChange(BaseModel):
    """One field whose value an event changed (`06` §4.6): the `before`/`after` difference.

    `path` is dotted for nested state (`terms.region`); a list is one value, not diffed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    before: Any | None = None
    after: Any | None = None


class StatusTransition(BaseModel):
    """A lifecycle move, read from `before.status` and `after.status` (`06` §4.6)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    from_: str = Field(alias="from")
    to: str


class ArtifactHistoryEntry(BaseModel):
    """One audit event of an artifact version, in the shape every artifact type shares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int = Field(ge=1)
    at: datetime
    actor: Principal
    source: JobSource
    action: str = Field(pattern=ACTION_PATTERN, description="The stored action name, as stored.")
    current_action: str | None = Field(
        default=None,
        pattern=ACTION_PATTERN,
        description="Derived, not stored, not exported. The name this event would be written "
        "under today, set only when it differs from the stored `action` (a pre-rename return "
        "from review).",
    )
    transition: StatusTransition | None = None
    justification: str | None = None
    diff: list[FieldChange] = Field(default_factory=list)
    job_id: UUID | None = None
    trace_id: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")


class ArtifactHistory(BaseModel):
    """The uniform history of one artifact version (`06` §4.6, FR-383).

    Read from the audit log by exact `entity_ref`, so it holds exactly the events written
    under that reference: the history of one `{type}:{slug}@{version}`, oldest first.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: ArtifactRef
    events: list[ArtifactHistoryEntry]


def canonical_payload(core: AuditEventCore, prev_event_hash: str | None) -> bytes:
    """Serialise the hashed fields deterministically.

    Every field of `AuditEventCore` is covered, plus `prev_event_hash` — which is what
    chains the events rather than merely timestamping them. Removing a middle event breaks
    every hash after it.

    Canonical means: JSON, keys sorted, no insignificant whitespace, UTF-8, non-ASCII kept
    as characters rather than escaped. Values come from Pydantic's JSON mode, so a
    round-trip through the API produces the same bytes as a round-trip through the
    database — including the datetime format, which is the detail that silently splits two
    hand-written serialisers.

    Numbers are hashed as they are given. `audit.record()` hands this function `before` and
    `after` already in the form the store returns them (`06` §4.5, dated 2026-12-14): `-0.0` as
    `0.0` and an integral float of 1e16 or more as the int. This function and its bytes are
    unchanged by that rule.
    """
    data: dict[str, Any] = core.model_dump(mode="json")
    data["prev_event_hash"] = prev_event_hash
    return _canonical_json(data)


def _canonical_json(data: dict[str, Any]) -> bytes:
    """The one canonical serialisation: the chain's hashed bytes and the anchor's signed bytes.

    Two serialisers drifted once (see `AuditEventCore`); the anchor's customer rebuilds these
    bytes with `json.dumps` and the arguments below (`06` FR-373 (6)), so they never change.
    """
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


class AnchorStatement(BaseModel):
    """What the audit anchor signs (`06` FR-373 (1)): a chain head, the key and the time.

    `head_sequence` 0 with a null `head_event_hash` is an empty chain, and nothing else is.
    `key_id` and `previous_key_id` sit inside the signed bytes, so a signature cannot be
    shown under another key's name and a rotation is visible in the customer's store.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    anchor_version: Literal[1] = 1
    workspace_id: UUID
    head_sequence: int = Field(ge=0)
    head_event_hash: str | None = Field(pattern=_HASH_PATTERN)
    anchored_at: datetime
    key_id: str = Field(pattern=_HASH_PATTERN)
    previous_key_id: str | None = Field(default=None, pattern=_HASH_PATTERN)

    @field_validator("anchored_at")
    @classmethod
    def _anchored_at_is_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise InputFreeError("anchor timestamps must be timezone-aware")
        return v

    @model_validator(mode="after")
    def _empty_chain_has_no_head_hash(self) -> AnchorStatement:
        if (self.head_sequence == 0) != (self.head_event_hash is None):
            raise InputFreeError("head_sequence is 0 exactly when head_event_hash is null")
        return self


class AuditAnchor(BaseModel):
    """A signed chain head: what `POST /audit/anchor` returns and `audit.anchored` records.

    `public_key` is the base64 of the 32 raw bytes and `signature` the base64 of the 64-byte
    Ed25519 signature over `anchor_statement_bytes(statement)`. Verifying it, and why the key
    must be pinned out of band, is `06` FR-373 (6).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    statement: AnchorStatement
    algorithm: Literal["Ed25519"] = "Ed25519"
    public_key: str = Field(min_length=1)
    signature: str = Field(min_length=1)


def anchor_statement_bytes(statement: AnchorStatement) -> bytes:
    """The bytes the anchor signs: the statement under the chain's canonical rule (FR-373 (1))."""
    return _canonical_json(statement.model_dump(mode="json"))


def compute_event_hash(core: AuditEventCore, *, prev_event_hash: str | None) -> str:
    """`sha256:<hex>` over the canonical payload (FR-372)."""
    digest = hashlib.sha256(canonical_payload(core, prev_event_hash)).hexdigest()
    return f"{HASH_PREFIX}{digest}"
