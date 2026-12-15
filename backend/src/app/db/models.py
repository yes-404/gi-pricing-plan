"""ORM models for the platform tables (FR-416).

Three tables, and the relationship between them is the point of this module:

* `jobs` — the tracked unit of work (FR-399).
* `audit_events` — append-only, hash-chained, written in the caller's transaction (`06` R2).
* `outbox` — the transactional outbox that makes Celery enqueue safe (FR-406).

All three are written by the *same* transaction. That is what makes the guarantee real:
either a job exists, its audit event exists, and its publish intent exists — or none do.
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PgUUID  # noqa: N811
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from model_schema import (
    ApprovalStatus,
    DeploymentRequestStatus,
    JobKind,
    JobQueue,
    JobSource,
    JobStatus,
    MetricStatus,
    ModelStatus,
    ObjectiveStatus,
    PerilStructureStatus,
    RatingVersionStatus,
    new_uuid7,
)

__all__ = [
    "AcknowledgementRow",
    "ApiKeyRow",
    "ApprovalDecisionRow",
    "ApprovalPolicyRow",
    "ApprovalRequestRow",
    "AuditEventRow",
    "BlobRow",
    "DatasetRow",
    "DatasetSplitRow",
    "DatasetVersionRow",
    "DeploymentRequestRow",
    "DeploymentRow",
    "DiagnosticsRow",
    "EnvironmentRow",
    "IngestionRunRow",
    "JobLogRow",
    "JobRow",
    "OutboxRow",
    "OutboxStatus",
    "ReferenceRowRow",
    "ReferenceTableRow",
    "ReferenceTableVersionRow",
    "RoleAssignmentRow",
    "RoleRow",
    "ServiceAccountRow",
    "SourceRow",
    "SubjectPurgeRow",
    "TenantMarkerRow",
    "UserRow",
    "ValidationRuleStatus",
    "WorkspaceMemberRow",
    "WorkspaceSettingRow",
    "approval_guarded_tables",
]


def _pg_enum(python_enum: type[enum.Enum], name: str, *, create: bool = True) -> Enum:
    """A PostgreSQL enum keyed by the member *value*, not the member name.

    Without `values_callable`, SQLAlchemy stores `MODEL_FIT` while the API, the contract
    and every log line say `model.fit`. The mismatch only surfaces when someone queries the
    database directly and finds a vocabulary nothing else uses.
    """
    return Enum(
        python_enum,
        name=name,
        values_callable=lambda e: [m.value for m in e],
        create_type=create,
    )


class ValidationRuleStatus(enum.StrEnum):
    """The vocabulary of `validation_rules` and `validation_rule_sets` (`01` §4.5).

    They carried string constants, not an enum, so the approval guard (RL-1301 A.4.1) had
    no vocabulary to read. It lives here, beside the columns that declare it, because
    `platform/validation_rules.py` imports this module and cannot be imported back;
    that module's `DRAFT`/`REVIEW`/`APPROVED` are these members' values.
    """

    DRAFT = "draft"
    REVIEW = "review"
    APPROVED = "approved"


class JobRow(Base):
    """A Job (`07` §4.1). The lifecycle itself is enforced in the service layer."""

    __tablename__ = "jobs"

    # UUIDv7 (ID-1): time-ordered, so inserts append to the index instead of scattering
    # across it. On the audit table — append-only and the largest in the system — that is
    # the difference between a hot index and a cold one.
    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    kind: Mapped[JobKind] = mapped_column(_pg_enum(JobKind, "job_kind"), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        _pg_enum(JobStatus, "job_status"), nullable=False,
        info={"approval_capable": False},
    )
    queue: Mapped[JobQueue] = mapped_column(_pg_enum(JobQueue, "job_queue"), nullable=False)
    source: Mapped[JobSource] = mapped_column(_pg_enum(JobSource, "job_source"), nullable=False)

    submitted_by: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resource_budget: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    retries: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    trace_id: Mapped[str | None] = mapped_column(String(32))

    # FR-18: `{version}+{build}` of the worker that ran the Job, written when it moves to
    # `running`; null while `queued`.
    platform_build: Mapped[str | None] = mapped_column(String(128))

    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Cooperative cancellation (FR-401): the API sets this, and the worker's progress
    # callback observes it at the next checkpoint. A separate column from `status` because
    # a running job stays `running` until it actually stops — reporting `cancelled` while
    # the work is still burning CPU is how a cancelled job appears to have freed a slot it
    # has not.
    cancellation_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # NFR-528: a running job with no progress for longer than the configured window is
    # treated as stalled. That needs the time of the last *progress report*, which is not
    # `started_at` and not `queued_at` — a job can run for an hour legitimately, and the
    # question is whether it is still saying anything.
    progress_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # FR-404: a repeat submission within the window returns the original job.
        # Partial, because most jobs carry no key — and NULLs never conflict in a unique
        # index anyway, so the predicate keeps the index small rather than changing meaning.
        Index(
            "uq_jobs_workspace_id_idempotency_key",
            "workspace_id",
            "idempotency_key",
            unique=True,
            postgresql_where=idempotency_key.isnot(None),
        ),
        Index("ix_jobs_workspace_id_status", "workspace_id", "status"),
        Index("ix_jobs_queue_status", "queue", "status"),
        CheckConstraint(
            "(status IN ('succeeded','failed','cancelled')) = (finished_at IS NOT NULL)",
            name="terminal_iff_finished",
        ),
        CheckConstraint(
            "finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at",
            name="finished_after_started",
        ),
        CheckConstraint(
            "trace_id IS NULL OR trace_id ~ '^[0-9a-f]{32}$'",
            name="trace_id_is_w3c_hex",
        ),
        {
            "info": {
                "immutability": "mutable",
                "reason": "the Job's lifecycle (jobs.py:214-287; worker/progress.py:200)",
            }
        },
    )


class AuditEventRow(Base):
    """An Audit Event (`06` §4.5).

    **Never updated, never deleted.** FR-370 enforces that at the database privilege
    level; the migration revokes `UPDATE`/`DELETE` from the application role and installs a
    trigger that rejects both. The ORM offers no update path, but the ORM is not the
    protection — a privilege is.
    """

    __tablename__ = "audit_events"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    actor: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source: Mapped[JobSource] = mapped_column(
        _pg_enum(JobSource, "job_source", create=False), nullable=False
    )
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    entity_ref: Mapped[str] = mapped_column(String(512), nullable=False)

    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    justification: Mapped[str | None] = mapped_column(Text)

    trace_id: Mapped[str | None] = mapped_column(String(32))
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    # The chain (FR-372). `prev_event_hash` is null only for a workspace's first event.
    prev_event_hash: Mapped[str | None] = mapped_column(String(71))
    event_hash: Mapped[str] = mapped_column(String(71), nullable=False)

    # Monotonic per workspace, assigned under the chain lock. Ordering by `at` is not
    # enough: two events in the same millisecond have no defined order, and a chain whose
    # order cannot be reconstructed cannot be verified.
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "sequence", name="uq_audit_events_workspace_sequence"),
        UniqueConstraint("event_hash", name="uq_audit_events_event_hash"),
        Index("ix_audit_events_workspace_id_at", "workspace_id", "at"),
        Index("ix_audit_events_entity_ref", "entity_ref"),
        Index("ix_audit_events_action", "action"),
        CheckConstraint("event_hash ~ '^sha256:[a-f0-9]{64}$'", name="event_hash_format"),
        CheckConstraint(
            "prev_event_hash IS NULL OR prev_event_hash ~ '^sha256:[a-f0-9]{64}$'",
            name="prev_event_hash_format",
        ),
        CheckConstraint("sequence >= 1", name="sequence_positive"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class OutboxStatus(enum.StrEnum):
    PENDING = "pending"
    PUBLISHED = "published"
    FAILED = "failed"


class OutboxRow(Base):
    """A publish intent, written in the caller's transaction (FR-406).

    Celery does not enlist in the database transaction: a task published to Redis survives
    a rollback, leaving a worker acting on state that was never committed — and, because
    audit writes share that transaction, doing so with no audit record.

    So nothing is published from inside a transaction. The intent is *written* with the
    change, and a relay publishes it after commit. The cost is at-least-once delivery,
    which is why the consumer is keyed by `job_id` and must be idempotent.
    """

    __tablename__ = "outbox"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    job_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    queue: Mapped[JobQueue] = mapped_column(
        _pg_enum(JobQueue, "job_queue", create=False), nullable=False
    )
    task: Mapped[str] = mapped_column(String(255), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)

    status: Mapped[OutboxStatus] = mapped_column(
        _pg_enum(OutboxStatus, "outbox_status"), nullable=False, default=OutboxStatus.PENDING,
        info={"approval_capable": False},
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # The relay's only query: oldest pending first. Partial, because published rows
        # dominate the table within minutes and must not be scanned.
        Index(
            "ix_outbox_pending_created_at",
            "created_at",
            postgresql_where=status == OutboxStatus.PENDING,
        ),
        UniqueConstraint("job_id", name="uq_outbox_job_id"),
        CheckConstraint(
            "(status = 'published') = (published_at IS NOT NULL)",
            name="published_iff_timestamped",
        ),
        {
            "info": {
                "immutability": "mutable",
                "reason": "the relay marks each row (outbox.py:112-134)",
            }
        },
    )


class BlobRow(Base):
    """The PostgreSQL side of a content-addressed blob (FR-418).

    The object body lives in S3 at `blob/{sha256[:2]}/{sha256}`; size, media type and
    **reference count** live here, because a reference count is a transactional quantity
    and S3 has no transactions.

    The primary key is the digest itself. That is what makes FR-419 free rather than
    something to remember: writing identical content twice is a primary-key conflict, not
    a second object.
    """

    __tablename__ = "blobs"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    bytes_: Mapped[int] = mapped_column("bytes", BigInteger, nullable=False)
    media_type: Mapped[str] = mapped_column(String(255), nullable=False)
    part_count: Mapped[int | None] = mapped_column(Integer)

    # FR-420. Incremented when an artifact takes a reference, decremented when one is
    # released. GC only ever considers rows at zero — and even then, only old ones.
    ref_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("sha256 ~ '^[a-f0-9]{64}$'", name="sha256_is_lowercase_hex"),
        CheckConstraint("bytes >= 0", name="bytes_non_negative"),
        # A negative reference count means a release without a matching retain — a bug
        # that would otherwise surface as a deleted blob some weeks later, with nothing
        # left to explain it.
        CheckConstraint("ref_count >= 0", name="ref_count_non_negative"),
        Index("ix_blobs_ref_count_created_at", "ref_count", "created_at"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["blobs_content_immutable"],
                "reason": "only ref_count may move (a1b2c3d4e5f6:55-69)",
            }
        },
    )


class BlobEdgeRow(Base):
    """A blob that another blob's body names: `child_digest` is held by `parent_digest` (FR-420).

    The places no query can read, because the reference lives inside an object in S3 (a rate-table
    diff manifest naming its chunks, a score batch's summary naming its output): the writer that
    puts the parent records one edge per child in the same transaction as the parent's `put`. The
    collector's function reads this table as an owner place, so a child an edge names is never
    deleted, whatever its `ref_count` holds.

    **One-way by privilege.** The application role may `SELECT` and `INSERT` and nothing else
    (a test reads `has_table_privilege`): it can add an edge, which only protects more, and cannot
    remove one. A parent's row going away removes its edges (`ON DELETE CASCADE`, done by the
    collector's function as the owner); a child an edge names cannot be deleted (no cascade on
    `child_digest`).
    """

    __tablename__ = "blob_edges"

    parent_digest: Mapped[str] = mapped_column(
        String(64), ForeignKey("blobs.sha256", ondelete="CASCADE"), primary_key=True
    )
    child_digest: Mapped[str] = mapped_column(
        String(64), ForeignKey("blobs.sha256"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_blob_edges_child_digest", "child_digest"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "protected by privilege, not by trigger: the application role holds SELECT and "
                    "INSERT only, and the owner's collector function removes an edge with its "
                    "parent through the foreign key's cascade, which a no-modify trigger would "
                    "refuse"
                ),
            }
        },
    )


class BlobPinRow(Base):
    """A blob kept for good: no owner place names it and it was held when the migration ran.

    Written once, by the migration that creates this table, from the blobs that had no owner place
    the platform could read and a reference count above zero at that moment (the legacy blobs
    `c3a8e51f7d20` pinned at one, and the places inside another blob). **A pin is permanent**:
    a kept blob is never collected, and nothing in the application releases one; only a later
    migration, run by the owner, can. The application role may `SELECT` and nothing else.
    """

    __tablename__ = "blob_pins"

    sha256: Mapped[str] = mapped_column(String(64), ForeignKey("blobs.sha256"), primary_key=True)

    __table_args__ = (
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "written once by its migration and read-only to the application role "
                    "(SELECT is the only grant); released only by a later migration the owner "
                    "runs"
                ),
            }
        },
    )


class JobLogRow(Base):
    """One captured log line for a Job (FR-402).

    Retained with the Job and carrying its `trace_id`, so "what happened in this run?" is
    answerable from the Job page rather than by correlating timestamps against a cluster's
    log aggregator — which the actuary reading the failure does not have access to.

    **Secrets must never reach this table** (R3, FR-375). Only the formatted message is
    stored, never a record's arbitrary attributes, so a structured field holding a
    credential cannot be swept in by accident.
    """

    __tablename__ = "job_logs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)

    # Insertion order, assigned by the database. **Not** the UUIDv7 id: two ids generated
    # in the same millisecond have no defined order relative to each other (see
    # `model_schema.ids`), and `at` ties too because every row written in one transaction
    # shares its transaction timestamp. Ordering log lines by either returns them
    # scrambled, which was the first thing the API test caught.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(), nullable=False, unique=True)

    job_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    logger: Mapped[str] = mapped_column(String(128), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        # The only query: one job's lines in insertion order.
        Index("ix_job_logs_job_id_seq", "job_id", "seq"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class UserRow(Base):
    """A platform user, created on first login from identity-provider claims (FR-390).

    **No password column, and there never will be one** — FR-387 puts authentication
    entirely with the identity provider. `subject` is the provider's `sub` claim, which is
    stable across email changes; keying on email instead would silently reassign a user's
    history when they change name.
    """

    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    display_name: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Stamped on every bearer request, not at login — see `auth.service._upsert_user`.
    # It records last-seen, and nothing reads it yet.
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # Scoped to the issuer: two providers may legitimately use the same `sub`.
        UniqueConstraint("issuer", "subject", name="uq_users_issuer_subject"),
        {
            "info": {
                "immutability": "mutable",
                "reason": "the OIDC login upserts the user (auth/service.py:166-170)",
            }
        },
    )


class ServiceAccountRow(Base):
    """A non-human principal (`07` §4.3, FR-389)."""

    __tablename__ = "service_accounts"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    # FR-389: scoped to named environments and the scoring permission set only. A `uat`
    # key can never score against `prod` (FR-430), and that is enforced by comparing
    # this list, not by trusting the environment embedded in the key string.
    environments: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    permissions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    rate_limit_rps: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_service_accounts_workspace_slug"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class ApiKeyRow(Base):
    """One key belonging to a Service Account.

    The **secret is never stored** — only its hash (FR-389). The prefix is stored in
    clear so a leaked key can be identified and revoked from the prefix alone, without
    anyone holding the secret.

    Several rows may be active for one account at once: that is the rotation overlap
    window, which lets a deployment pick up the new key before the old one stops working.
    """

    __tablename__ = "api_keys"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    service_account_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    secret_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    environment: Mapped[str] = mapped_column(String(32), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("prefix", name="uq_api_keys_prefix"),
        Index("ix_api_keys_service_account_id", "service_account_id"),
        CheckConstraint("secret_hash ~ '^sha256:[a-f0-9]{64}$'", name="secret_hash_format"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "rotation, revocation and last-use stamping update the key row "
                    "(api/service_accounts.py:301, :363; auth/service.py:238)"
                ),
            }
        },
    )


class WorkspaceRow(Base):
    """A Workspace: a named, addressable entity (FR-395).

    It existed as a `workspace_id` column and nothing else, so a workspace had no name and
    every surface that would show one showed a UUID — which is why `W6b-11`'s switcher had
    nothing to render and was specified against an entity that did not exist.

    The slug is unique **globally**, not per workspace, unlike every other slug in this
    schema: a workspace is the scope others are unique within, so there is no outer scope for
    it to be unique inside.
    """

    __tablename__ = "workspaces"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("slug", name="uq_workspaces_slug"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class WorkspaceMemberRow(Base):
    """Which workspaces a user may act in.

    FR-390: *a user with no mapped role gets no access, not default access.* Roles
    themselves belong to `06` and arrive with WK-659; this is the coarsest form of the same
    rule, and the one WK-658 can enforce honestly — an authenticated user with no membership
    row can reach no workspace at all.

    There is deliberately **no API to create these in WK-658**. Self-service membership would
    make authentication sufficient for access, which is precisely what FR-390 forbids.
    Provisioning arrives with the governance write path (WK-659, FR-345).
    """

    __tablename__ = "workspace_members"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    user_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "workspace_id", name="uq_workspace_members_user_workspace"),
        Index("ix_workspace_members_user_id", "user_id"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class WorkspaceSettingRow(Base):
    """A workspace-level override for one setting (FR-446, FR-448).

    The middle layer of the precedence chain: an environment variable still wins, and the
    platform default still applies when no row exists. Only overrides are stored — writing
    a row for every setting in every workspace would make the platform default
    unchangeable in practice, because nothing would ever fall through to it.
    """

    __tablename__ = "workspace_settings"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("workspaces.id"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(128), nullable=False)

    # JSONB rather than text: a setting is typed (FR-447), and storing 0.10 as "0.10"
    # would put the parsing — and the chance of parsing it differently in two places — on
    # every reader.
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "key", name="uq_workspace_settings_workspace_key"),
        {
            "info": {
                "immutability": "mutable",
                "reason": "a setting's value is replaced (settings.py:549-551)",
            }
        },
    )


class RoleRow(Base):
    """A role: a named set of permissions (FR-344).

    Built-in roles are seeded per workspace from `model_schema.BUILTIN_ROLES` rather than
    referenced by name, so a workspace can *see* what its Approver role grants and a custom
    role sits beside them in the same table. Seeding a copy also means changing the shipped
    defaults never silently changes what an existing workspace's approvers can do — which
    would be a permission change with no audit event.
    """

    __tablename__ = "roles"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    permissions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    #: The database fills it (`false`); the application holds no INSERT on it and never names
    #: it, so it cannot write a built-in role (#1494 comment 7634429136, point 2). The seed,
    #: as the owner, names `true`.
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_roles_workspace_slug"),
        # A role's slug, matched whole (point 2 of the same decisions); `rbac.SLUG_PATTERN`
        # is the application's copy of the rule.
        CheckConstraint("slug ~ '^[a-z][a-z0-9_]{1,62}$'", name="slug_pattern"),
        # The target of `role_assignments`' composite foreign key (FR-345, added 2026-12-07).
        UniqueConstraint("workspace_id", "id", name="uq_roles_workspace_id_id"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class RoleAssignmentRow(Base):
    """A role granted to a principal, within a scope (FR-345, FR-349).

    Scope is what stops a motor actuary approving home pricing: an assignment is
    workspace-wide only when someone chose that, and otherwise names one Dataset, Model
    Family or Rating Algorithm.

    **Break-glass is the same row with an expiry and a reason** (FR-349) rather than a
    separate mechanism. One table means one place where expiry is checked; a parallel
    emergency-grant table is a second path into the same decision, and the second path is
    the one that gets forgotten when the check is tightened.
    """

    __tablename__ = "role_assignments"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    principal_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    role_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    scope_type: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    granted_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Break-glass (FR-349): time-boxed, reason-required, prominently flagged.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(Text)
    break_glass: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # ADR-2196: a row written by the seed, as the owner. The application's role cannot set it,
    # and a row the application writes has a granter instead.
    seeded: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())

    __table_args__ = (
        Index("ix_role_assignments_principal", "workspace_id", "principal_id"),
        # A scoped assignment names its resource; a workspace-wide one must not, or the
        # scope means two different things depending on which column you read.
        CheckConstraint(
            "(scope_type = 'workspace') = (scope_id IS NULL)",
            name="scope_id_iff_scoped",
        ),
        # FR-349: an emergency grant with no expiry is a permanent grant with a story.
        CheckConstraint(
            "NOT break_glass OR (expires_at IS NOT NULL AND reason IS NOT NULL)",
            name="break_glass_is_time_boxed_and_justified",
        ),
        # FR-345 (added 2026-12-07): an assignment names a role of its own workspace.
        ForeignKeyConstraint(
            ["workspace_id", "role_id"],
            ["roles.workspace_id", "roles.id"],
            name="fk_role_assignments_role_in_workspace",
        ),
        # FR-348 (added and amended 2026-12-07): a principal cannot grant a role to itself,
        # except an emergency grant (FR-349).
        CheckConstraint(
            "break_glass OR granted_by IS NULL OR granted_by <> principal_id",
            name="not_granted_by_principal",
        ),
        # FR-348 (added 2026-12-11 and 2026-12-12, ADR-2196): a row is a seeded row, with no granter
        # and not an emergency grant, or it is not seeded and has a granter; never both.
        CheckConstraint(
            "(seeded AND granted_by IS NULL AND NOT break_glass) "
            "OR (NOT seeded AND granted_by IS NOT NULL)",
            name="seeded_or_granted",
        ),
        # FR-349 (added 2026-12-11, ADR-2196): an emergency grant expires after it is created
        # and at most `rbac.MAX_BREAK_GLASS_HOURS` after.
        CheckConstraint(
            "NOT break_glass OR (expires_at > created_at "
            "AND expires_at <= created_at + interval '8 hours')",
            name="break_glass_within_eight_hours",
        ),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class ApprovalRequestRow(Base):
    """An artifact submitted for approval (`06` §4.3, FR-351).

    `artifact_ref` is the canonical `{type}:{slug}@{version}` string, which is what makes
    approvals pinned without a staleness check (FR-356): artifacts are immutable
    (FR-4), so a changed artifact is a *different* reference and this row does not
    describe it.
    """

    __tablename__ = "approval_requests"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    artifact_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    environment: Mapped[str | None] = mapped_column(String(32))

    submitted_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    change_summary: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False,
        info={"status_vocabulary": ApprovalStatus},
    )
    approvers_required: Mapped[int] = mapped_column(Integer, nullable=False)

    withdrawn_reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # FR-356: the evidence ids the request was submitted with, as `{kind}:{id}` strings. A
    # request written before the column existed holds an empty list.
    evidence_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # FR-385: submitted under the policy's expedited count, and why. The reason is present
    # exactly when the marker is set (`expedited_reason_iff_expedited`); a request written
    # before the columns existed reads as not expedited.
    expedited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    expedited_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        # One open request per artifact version. A second would let two reviews of the same
        # thing reach different answers, with nothing to say which one deployment obeys.
        Index(
            "uq_approval_requests_open_artifact",
            "workspace_id",
            "artifact_ref",
            unique=True,
            postgresql_where=status.in_(("draft", "review")),
        ),
        Index("ix_approval_requests_workspace_status", "workspace_id", "status"),
        CheckConstraint("approvers_required >= 1", name="approvers_required_positive"),
        CheckConstraint(
            "expedited = (expedited_reason IS NOT NULL)", name="expedited_reason_iff_expedited"
        ),
        # The exception log (FR-385) reads a workspace's expedited requests, newest first.
        Index(
            "ix_approval_requests_expedited",
            "workspace_id",
            "id",
            postgresql_where=expedited,
        ),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard", "approval_requests_decision_guard"],
                "reason": (
                    "the request's lifecycle moves under approval_guard's flag_only mode "
                    "(a9f3c6d21b87:100); a decided request's decision is held by "
                    "approval_requests_decision_guard (e5b2a7d94c13)"
                ),
            }
        },
    )


class ApprovalDecisionRow(Base):
    """One approver's decision on one request (FR-353).

    The unique constraint on `(request, approver)` is separation of duties made structural:
    "where two approvals are required they must be distinct Principals" is not a rule the
    service can forget, because a second decision from the same person cannot be stored.
    """

    __tablename__ = "approval_decisions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    request_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    approver_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("request_id", "approver_id", name="uq_approval_decisions_one_each"),
        Index("ix_approval_decisions_request", "request_id"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class ApprovalPolicyRow(Base):
    """The workspace's approval policy (FR-354). One row per workspace."""

    __tablename__ = "approval_policies"

    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "set_policy replaces a workspace's policy in place (approvals.py:221-226)"
                ),
            }
        },
    )


class SourceRow(Base):
    """Where a Dataset's data comes from (FR-26).

    `credentials_secret_ref` holds a `secret:<slug>` **reference**, never a value
    (`07` FR-425/426). The column is deliberately named for what it stores, so a future
    reader cannot mistake it for somewhere a password may go.
    """

    __tablename__ = "sources"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    credentials_secret_ref: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_sources_workspace_slug"),
        # R3: a secret reference, not a secret. `secret:` is the only accepted form.
        CheckConstraint(
            "credentials_secret_ref IS NULL OR credentials_secret_ref LIKE 'secret:%'",
            name="credentials_are_referenced_not_stored",
        ),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class DatasetRow(Base):
    """A named body of data with versions (`01` §4.1)."""

    __tablename__ = "datasets"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    description: Mapped[str | None] = mapped_column(Text)

    line_of_business: Mapped[str | None] = mapped_column(String(64))
    territory: Mapped[str | None] = mapped_column(String(64))
    #: `07` FR-449 sets the workspace default; a dataset may differ, because a group
    #: writing GB and IE business holds both in one workspace.
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="GBP")
    default_record_grain: Mapped[str | None] = mapped_column(String(32))

    #: Authored, not inferred (`01` §4.1). A Profile can say a column is 98 % distinct
    #: integers; only a person can say it is a special category.
    data_dictionary: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    validation_rule_set_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    #: FR-82. Non-null and set at ingestion: a Dataset with no owner has nobody to ask
    #: about it, and every review path that reaches for one would have to invent a
    #: fallback. Not a `ForeignKey` — `:1282-1285` states the rule and the reason.
    owner_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_datasets_workspace_slug"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_is_iso_4217"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "a named container that holds no data (the Dataset Version holds the data); "
                    "its dictionary, owner and rule set change (datasets.py:291, :352; "
                    "validation_rules.py:892)"
                ),
            }
        },
    )


class DatasetVersionRow(Base):
    """An immutable snapshot (`01` §4.2, FR-27, FR-34).

    Two constraints carry `01` §1.3 — *a Model may only be fitted on a `validated`
    version* — down to where it cannot be argued with:

    * `version` is unique per dataset and never reused (ID-2), so a reference to `@12`
      means one body of data for ever.
    * `validated` requires `validation_report_id`. The report's *contents* are checked by
      the service; that it exists at all is checked here, because a validated version with
      no report is the state that would let the gate be skipped by an UPDATE.
    """

    __tablename__ = "dataset_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    #: The dataset's slug — a version is addressed as `dataset-slug@version`, so this is
    #: never unique across versions of one dataset (OQ-568, decided 2026-08-26 (c)).
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False,
        info={"approval_capable": False},
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="ingested")

    tables: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    source_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    source_fingerprint: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ingestion_run_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    preparation_recipe_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    period_from: Mapped[date | None] = mapped_column(Date)
    period_to: Mapped[date | None] = mapped_column(Date)
    totals: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    validation_report_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    profile_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    derived_from: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    library_versions: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    #: The envelope, persisted (OQ-568 (c)). `created_by` names who made this
    #: version; `updated_at` is non-null (OQ-553, resolved 2026-08-26 (a)) — a version
    #: is created and updated in the same moment, and a nullable timestamp made the two
    #: moments indistinguishable from "never updated".
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When the data froze: the first move out of `draft` into validation (DP-21, ruled
    #: "2026-10-14 13:27:39 BST"). **Set by `dataset_versions_snapshot_guard()`, never by the
    #: application** (nothing assigns it), and never changed after. Read-only here.
    data_frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The status the version held when it moved to `archived` (`01` FR-53 as amended
    #: 2026-12-14): `validated`, `draft` or `failed`. **Set by `dataset_versions_snapshot_guard()`
    #: at the move to `archived`, never by the application** (it refuses any other value), and
    #: never changed after. NULL on a version that is not archived, and on an archived version
    #: whose prior status is not known, which does not hold a model's fit (it fails closed).
    archived_from: Mapped[str | None] = mapped_column(String(16))
    #: The previous version id in the same dataset, null on version 1.
    parent_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    labels: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    description: Mapped[str | None] = mapped_column(Text)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)

    __table_args__ = (
        UniqueConstraint("dataset_id", "version", name="uq_dataset_versions_dataset_version"),
        Index("ix_dataset_versions_workspace_status", "workspace_id", "status"),
        CheckConstraint("version >= 1", name="version_starts_at_one"),
        CheckConstraint(
            "status <> 'validated' OR validation_report_id IS NOT NULL",
            name="validated_names_its_report",
        ),
        CheckConstraint(
            "kind <> 'derived' OR derived_from IS NOT NULL",
            name="derived_names_its_parent",
        ),
        CheckConstraint(
            "period_to IS NULL OR period_from IS NULL OR period_to >= period_from",
            name="period_is_ordered",
        ),
        CheckConstraint(
            "archived_from IS NULL OR "
            "(status = 'archived' AND archived_from IN ('draft', 'validated', 'failed'))",
            name="archived_from_only_when_archived",
        ),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["dataset_versions_snapshot_guard"],
                "reason": (
                    "'the immutable snapshot' (00 §2): "
                    "the data frozen from the first draft → validating, forever; "
                    "status per VALID_DATASET_TRANSITIONS; "
                    "the report id moves only out of validating (13:27:39)"
                ),
            }
        },
    )


class IngestionRunRow(Base):
    """What one ingestion did (FR-31, FR-33).

    Kept whether the run succeeded or failed. A failed run that leaves no record is a
    question nobody can answer later — "why is there no version 12?" — and FR-31's list
    is precisely the evidence needed to answer it: what was read, what was written, what
    was rejected and why, and which build of which libraries did it.
    """

    __tablename__ = "ingestion_runs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_version_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    source_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    status: Mapped[str] = mapped_column(
        String(32), nullable=False,
        info={"approval_capable": False},
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255))

    # FR-33: the same key with a *changed* source is a different ingestion, so the
    # fingerprint is part of the identity rather than a detail recorded beside it.
    source_fingerprint: Mapped[str | None] = mapped_column(String(128))

    rows_read: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reject_sample: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    # FR-31 (DP-S1 (i)): one entry per recipe step, in order — name, rows_in, rows_out and
    # rows_rejected — so rows read - rejected - removed + added == rows written is checkable
    # from the run alone. `[]` for a run with no recipe.
    step_counts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    bytes_read: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    library_versions: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    error: Mapped[str | None] = mapped_column(Text)

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index(
            "uq_ingestion_runs_idempotency",
            "workspace_id",
            "dataset_id",
            "idempotency_key",
            "source_fingerprint",
            unique=True,
            postgresql_where=idempotency_key.isnot(None),
        ),
        Index("ix_ingestion_runs_dataset", "dataset_id"),
        CheckConstraint("rows_read >= 0 AND rows_written >= 0 AND rows_rejected >= 0",
                        name="row_counts_non_negative"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class ReferenceTableRow(Base):
    """An effective-dated lookup table (FR-69)."""

    __tablename__ = "reference_tables"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    key_columns: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    payload_columns: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_reference_tables_workspace_slug"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class ReferenceTableVersionRow(Base):
    """An immutable, independently approvable version (FR-70).

    Pinned explicitly by both validation and the rating engine — never "latest". A lookup
    that silently followed the newest version would change a quote's answer without any
    artifact changing, which is the one thing a rating version's immutability exists to
    prevent.
    """

    __tablename__ = "reference_table_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    reference_table_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="draft",
        info={"approval_capable": False},
    )
    source_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("reference_table_id", "version", name="uq_reference_versions"),
        CheckConstraint("version >= 1", name="reference_version_starts_at_one"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["reference_table_versions_publish_only"],
                "reason": "DP-11",
            }
        },
    )


class ReferenceRowRow(Base):
    """One effective-dated row of a reference version (FR-69).

    The half-open `[effective_from, effective_to)` interval and the exclusion constraint
    below are what make "as at" lookups single-valued. Overlapping intervals for one key
    mean a lookup has two answers, and which one a quote gets would depend on row order —
    a rating difference nobody could reproduce.
    """

    __tablename__ = "reference_rows"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    reference_table_version_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), nullable=False
    )
    key: Mapped[str] = mapped_column(String(256), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    #: NULL means open-ended. The exclusion constraint treats it as infinity.
    effective_to: Mapped[date | None] = mapped_column(Date)

    __table_args__ = (
        Index("ix_reference_rows_version_key", "reference_table_version_id", "key"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="effective_interval_is_ordered",
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class ValidationReportRow(Base):
    """One validation run's result (`01` §4.6, FR-42, FR-49).

    The report **is** the artifact: the body is the `ValidationReport` model serialised
    whole, not a shredded set of columns to be reassembled. Two reasons, and both are
    about disputes. A report is evidence that a version was or was not fit to model on,
    and evidence that the platform rewrote on read — because a column was added, or an
    enum gained a member — is not evidence. And NFR-469 requires byte-identical bodies
    across runs, which can only be checked against a body that was stored as bytes.

    The summary columns beside it are indexes, never the source of truth. `overall` is
    stored because "show me every version that failed validation" must not deserialise
    every report in the workspace to answer.
    """

    __tablename__ = "validation_reports"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    rule_set_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    rule_set_version: Mapped[int] = mapped_column(Integer, nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    # 24, not 16: 'pass_with_warnings' is 18 characters. The narrower column accepted every
    # verdict except the one a report with warnings actually gets.
    overall: Mapped[str] = mapped_column(String(24), nullable=False)
    rule_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warn_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_validation_reports_version", "dataset_version_id", "created_at"),
        CheckConstraint("finished_at >= started_at", name="report_is_ordered"),
        CheckConstraint(
            "rule_count >= fail_count + warn_count + error_count",
            name="counts_do_not_exceed_the_rules",
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class AcknowledgementRow(Base):
    """An actuary accepting a `warn` (FR-46, FR-47).

    Scoped to `(dataset_version_id, rule_id, report_id)` by a unique constraint, which is
    FR-47's rule made unarguable: an acknowledgement does not carry forward to the
    next version or the next report. Re-running validation asks the question again, which
    is the entire point — a warn that was acceptable on last month's data is a fresh
    judgement on this month's.
    """

    __tablename__ = "validation_acknowledgements"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    report_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    rule_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    user_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    justification: Mapped[str] = mapped_column(Text, nullable=False)
    acknowledged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "report_id", "rule_id", name="uq_acknowledgement_scope"
        ),
        Index("ix_acknowledgements_version", "dataset_version_id"),
        CheckConstraint("length(justification) > 0", name="justification_is_not_empty"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class ProfileRow(Base):
    """A dataset version's profile (`01` §4.7, FR-60, FR-62).

    Stored whole for the same reason as a validation report, plus one of its own:
    FR-62 forbids the UI recomputing a one-way, and NFR-468 gives it 300 ms. Both
    are only true if the answer is *read*. A profile assembled from normalised rows on
    each request is a recomputation with extra steps.
    """

    __tablename__ = "profiles"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    row_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_profiles_version", "dataset_version_id", "created_at"),
        CheckConstraint("row_count >= 0", name="profile_row_count_is_not_negative"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class ValidationRuleRow(Base):
    """A custom validation rule, versioned and governed (FR-50, §4.5).

    `(slug, version)` is unique per workspace and an approved row is never edited —
    `01` §4.5 step 4 makes an edit a new version needing its own approval. A rule is what
    a report's verdict *means*, so a rule mutated after the fact silently rewrites the
    meaning of every report that cites it.

    `authored_by` is kept beside `status` because §4.5 step 3 requires the approver not be
    the author, and an approval check that cannot see the author cannot enforce it.
    """

    __tablename__ = "validation_rules"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    layer: Mapped[str] = mapped_column(String(32), nullable=False)
    check: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": ValidationRuleStatus},
    )
    authored_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    approved_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    dry_run_report_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    #: Seeded from `01` §4.4's catalogue rather than authored in this workspace
    #: (FR-68), mirroring `RoleRow.builtin` and seeded the same way and for the same
    #: reason: a workspace can *see* the rule it is validated against, and changing the
    #: shipped catalogue never silently changes what an existing workspace already ran.
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The catalogue entry a built-in row came from — `VR-STR-1`, `VR-DST-8`. Kept beside
    #: `slug` rather than replacing it because §4.4 calls the *id* stable and a workspace
    #: may version a seeded rule and rename it; the id is what survives that.
    catalogue_id: Mapped[str | None] = mapped_column(String(16))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_validation_rule_version"),
        Index("ix_validation_rules_catalogue", "workspace_id", "catalogue_id"),
        CheckConstraint("version >= 1", name="rule_version_starts_at_one"),
        # §4.5 step 2: approval requires a dry run, and step 3 requires an approver who is
        # not the author. Both are enforced by the service; the pair that cannot be
        # expressed any other way is enforced here.
        #
        # `builtin IS TRUE` is the third arm, added 2026-08-23 with FR-68. A shipped
        # rule has no in-workspace author to be distinct from and no dry run to point at:
        # it was reviewed once, in `01` §4.4, and every workspace gets the same reviewed
        # text. Without this arm the only way to seed the catalogue approved — and an
        # unapproved rule cannot enter a rule set — is to invent a `dry_run_report_id`
        # naming no report, which `examples/fremtpl2/seed.py` did and this slice removes.
        # Fabricating the evidence is a worse governance outcome than naming the exemption.
        CheckConstraint(
            "builtin IS TRUE OR status <> 'approved' OR (approved_by IS NOT NULL "
            "AND approved_by <> authored_by AND dry_run_report_id IS NOT NULL)",
            name="approved_rule_dry_run_and_separate_approver",
        ),
        # A built-in row must say *which* entry it is: `builtin` with no id is a row
        # claiming an approval exemption nothing can trace back to a reviewed rule.
        #
        # The converse is deliberately **not** constrained. A workspace that configures a
        # shipped rule against its own tables authors the next version of it — `01` §4.5
        # step 4's ordinary "an edit is a new version" — and that version is workspace
        # data, carrying its own approver and its own dry run, while still recording the
        # catalogue entry it derives from. `examples/fremtpl2/seed.py` is exactly that
        # case. Requiring `builtin` for a catalogue id would lose the lineage or forge the
        # exemption, and neither is the honest answer.
        CheckConstraint(
            "builtin IS FALSE OR catalogue_id IS NOT NULL",
            name="builtin_rule_names_its_catalogue_entry",
        ),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard"],
                "reason": "lifecycle under approval_guard",
            }
        },
    )


class ValidationRuleSetRow(Base):
    """The rule set a dataset is validated against (FR-51).

    Versioned, because a Validation Report records the exact `rule_set_version` it ran.
    Without that a report says "it passed" without saying what it passed, and the two
    readings — "passed our rules" and "passed the rules we had in March" — differ exactly
    when someone is asking why a model was allowed.
    """

    __tablename__ = "validation_rule_sets"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    reference_dataset_version_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="approved",
        info={"status_vocabulary": ValidationRuleStatus},
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_rule_set_version"),
        CheckConstraint("version >= 1", name="rule_set_version_starts_at_one"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard"],
                "reason": "under approval_guard",
            }
        },
    )


class SubjectPurgeRow(Base):
    """A GDPR erasure of a pseudonymous subject token (FR-81).

    The purge is recorded even though the data is gone — especially because it is. An
    erasure with no record is indistinguishable from data that was never there, and a
    regulator asking "did you action this request?" needs an answer that is not a shrug.
    """

    __tablename__ = "subject_purges"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    subject_token: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    versions_affected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    purged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_subject_purges_dataset", "workspace_id", "dataset_id"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class DatasetSplitRow(Base):
    """A named train/test split, recorded on the **parent** version (FR-76).

    On the parent, not the parts, so that two models can be compared on provably identical
    data: "trained on the same split" is then a single reference both models cite, rather
    than two derivations that were *believed* to match. A split recorded on the parts would
    make that claim unverifiable the moment either part was rebuilt.
    """

    __tablename__ = "dataset_splits"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    parent_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    parts: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("parent_version_id", "name", name="uq_dataset_splits_parent_name"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class FactorRow(Base):
    """A Factor definition, versioned independently of any Model (`02` FR-83/96).

    Keyed to a **Dataset**, not a version: FR-87 makes resolution against a specific
    version a fit-time act, so a factor outlives the version it was first used on.
    """

    __tablename__ = "factors"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_factors_slug_version"),
        CheckConstraint("version >= 1", name="factor_version_starts_at_one"),
        Index("ix_factors_dataset", "workspace_id", "dataset_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class BandingRow(Base):
    """A Banding, versioned independently of any Factor (`02` FR-101).

    Same shape as `FactorRow` and for the same reason: editing a banding creates a new
    version and does not alter any Model already fitted with the old one. The body is the
    whole artifact as JSON — boundaries, labels, policies and the derivation evidence —
    because `model-schema` owns that shape (ADR-704) and a second column-per-field
    definition here is the divergence `CLAUDE.md` §2 forbids.
    """

    __tablename__ = "bandings"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    column_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_bandings_slug_version"),
        CheckConstraint("version >= 1", name="banding_version_starts_at_one"),
        Index("ix_bandings_dataset", "workspace_id", "dataset_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class GroupingRow(Base):
    """A Grouping, versioned like a Banding (`02` FR-104, FR-105, FR-107, FR-108, FR-109).

    `parent_grouping_id` carries FR-109's chain — outcode rolled to area rolled to
    region — so the finer level stays available for diagnostics while rating happens on the
    coarser one.
    """

    __tablename__ = "groupings"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    column_name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_grouping_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_groupings_slug_version"),
        CheckConstraint("version >= 1", name="grouping_version_starts_at_one"),
        Index("ix_groupings_dataset", "workspace_id", "dataset_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class ModelRow(Base):
    """A fitted Model (`02` §4.8), immutable once fitted (R2).

    `spec_hash` is unique per workspace: FR-204 returns the existing model rather than
    fitting the same specification twice, which is what makes a fit idempotent without an
    idempotency key. `parent_model_id` carries the refit lineage — there is no operation
    that edits a coefficient, so a change is always a new row.
    """

    __tablename__ = "models"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    model_family_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": ModelStatus},
    )

    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: `v<n>:sha256:<64 hex>`. Widened from 71 when the algorithm version was prefixed —
    #: without the extra room the first tagged digest is truncated to a *different* valid
    #: digest, which is the failure mode a length limit is least able to report.
    spec_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    fit_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    #: `02` §4.8: `status >= fitted` implies this is set. Written in the same transaction
    #: as `fit_result` and `status`, because a model that is `fitted` for even one
    #: transaction without its diagnostics is a model something could read in that state.
    diagnostics_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))

    parent_model_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    change_reason: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: `02` §4.8's `approval_request_id`, live from the lifecycle slice. Not a foreign key:
    #: `MODEL` depends on `GOV` and never the reverse (DEP-1), and a FK here would make
    #: governance's tables undroppable by a modelling migration.
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "model_family_slug", "version", name="uq_models_family_version"
        ),
        UniqueConstraint("workspace_id", "spec_hash", name="uq_models_spec_hash"),
        CheckConstraint("version >= 1", name="model_version_starts_at_one"),
        # `02` §4.8: a model at `fitted` or beyond carries its numbers. The type refuses it
        # too; this is the layer that survives a direct `UPDATE`.
        CheckConstraint(
            "status IN ('draft', 'archived') OR fit_result IS NOT NULL",
            name="fitted_model_has_a_fit_result",
        ),
        # `02` §4.8's other invariant, at the same layer and for the same reason. The
        # spine could not state it because diagnostics did not exist; a model that reaches
        # `review` with no evidence is an approval request with nothing in it.
        CheckConstraint(
            "status IN ('draft', 'archived') OR diagnostics_id IS NOT NULL",
            name="fitted_model_has_diagnostics",
        ),
        # FR-202's six states, at the layer a direct `UPDATE` cannot walk past. The
        # column is a `String(16)`: without this, `'live'` was a legal status and a model
        # holding one is skipped by every lifecycle query rather than refused.
        CheckConstraint(
            "status IN ('draft', 'fitted', 'review', 'approved', 'superseded', 'archived')",
            name="model_status_is_in_the_lifecycle",
        ),
        Index("ix_models_dataset_version", "workspace_id", "dataset_version_id"),
        # Supersession asks "which earlier versions of this family are approved?" on every
        # approval, and archiving asks the same question of one family.
        Index("ix_models_family_status", "workspace_id", "model_family_slug", "status"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard", "models_fit_immutable", "models_fitted_undeletable"],
                "reason": "the fit is frozen once recorded, the lifecycle moves",
            }
        },
    )


class ModelComparisonRow(Base):
    """A persisted model comparison (`02` §4.11, FR-186).

    Insert-only at the privilege layer (FR-43): `06` §3.3 makes a comparison required
    evidence for a Model approval where a predecessor exists, and evidence that can change
    after the approval is not evidence.

    No slug and no version, for the reason `DiagnosticsRow` has none — a comparison has no
    independent life and is always reached by id, from the Job that produced it or the
    approval that cites it.
    """

    __tablename__ = "model_comparisons"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        Index("ix_model_comparisons_workspace", "workspace_id"),
        # One artifact per Job: a second row for one Job would mean the comparison was
        # recorded twice, with nothing to say which one an approval cited.
        Index(
            "uq_model_comparisons_job",
            "job_id",
            unique=True,
            postgresql_where=job_id.isnot(None),
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )



class BacktestRow(Base):
    """A model measured on a Dataset Version it was not fitted on (`02` §4.12, FR-187).

    Insert-only, and here with **both** layers: privileges narrowed to `SELECT, INSERT`, and
    the `artifact_append_only` triggers. `a1b2c3d4e5f6` installed the trigger pattern and
    gave its reason — revoking from the *owner* does nothing, because ownership carries
    implicit privileges — so a table with privileges alone is protected against the
    application role and not against a direct connection.

    Unlike `DiagnosticsRow` this is **not** one per model. FR-187's backtest is per
    dataset version, and a model measured against four successive quarters has four rows;
    that is the series `05-monitoring.md` reads. Uniqueness is therefore on
    `(model_id, dataset_version_id)`: re-running the same pair would produce a second answer
    to one question, with nothing to say which one a review cited.
    """

    __tablename__ = "backtests"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    model_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        Index("ix_backtests_workspace", "workspace_id"),
        # The series a model's backtests form, read newest-first.
        Index("ix_backtests_model", "model_id", "computed_at"),
        UniqueConstraint(
            "model_id", "dataset_version_id", name="uq_backtests_model_version"
        ),
        Index(
            "uq_backtests_job",
            "job_id",
            unique=True,
            postgresql_where=job_id.isnot(None),
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class TransparencyArtifactRow(Base):
    """A non-GLM model's explanation (`02` FR-132, FR-133, FR-134, FR-136, FR-140, R3).

    An **artifact**: insert-only at the privilege layer (FR-43), because it is the
    evidence a Rating Version's approval is granted against (FR-136) and evidence that
    can change after the decision is not evidence.

    **Many rows per model, unlike `diagnostics`.** FR-132 says *at least one*, both
    forms may be present, and a SHAP summary recomputed on a larger sample is a second
    artifact rather than a correction of the first. The read path takes the most recent;
    the older ones stay because an approval that cited one must still resolve.
    """

    __tablename__ = "transparency_artifacts"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    model_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: The `TransparencyArtifact`, whole — same reasoning as `diagnostics.payload`.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        Index("ix_transparency_model", "workspace_id", "model_id", "created_at"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class DiagnosticsRow(Base):
    """Model quality evidence, computed once at fit time (`02` FR-170, §4).

    An **artifact**: insert-only at the privilege layer like every other one (FR-43),
    because FR-170 says diagnostics are computed once and read thereafter. A
    diagnostics row that could be updated would let the evidence behind an approval change
    after the approval.

    One row per model, enforced: a second set of diagnostics for one model is either a
    recomputation the requirement forbids or a silent overwrite of the evidence.
    """

    __tablename__ = "diagnostics"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    model_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: The `Diagnostics` artifact, whole. Stored as one document rather than shredded into
    #: columns: nothing queries inside it, and a shredded artifact is one that can be
    #: partially written.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint("model_id", name="uq_diagnostics_model"),
        Index("ix_diagnostics_workspace", "workspace_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class PerilStructureRow(Base):
    """A Peril Structure (`02` §4.10, FR-188, FR-189, FR-190, FR-191).

    Versioned and approvable in its own right, so it is shaped like `ModelRow` rather than
    like `ModelComparisonRow`: a slug and a version, a lifecycle, and an approval request —
    FR-191 makes it the artifact a Rating Version references, and a referent reached
    only by id is one nothing can cite by name.

    **The composition freezes when the reconciliation is written**, enforced by a trigger
    rather than only by the service. The reconciliation measures a specific set of models;
    editing the set afterwards leaves a number attached to a composition that never produced
    it, which is the same failure `models_fit_immutable` exists to prevent one table over.
    """

    __tablename__ = "peril_structures"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": PerilStructureStatus},
    )

    #: The `PerilComponent` list and the `ExcludedPeril` list, whole. Same reasoning as
    #: `models.spec`: the platform reads them back through the contract type, and a
    #: normalised peril table would be a second definition of a shape `model-schema` owns.
    perils: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    excluded_perils: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    #: FR-190's persisted reconciliation. Null only while `draft` — the CHECK below is
    #: the layer a direct `UPDATE` cannot walk past.
    reconciliation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: Not a foreign key, for the reason `models.approval_request_id` is not: `MODEL`
    #: depends on `GOV` and never the reverse (DEP-1).
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_peril_structures_slug_version"
        ),
        CheckConstraint("version >= 1", name="peril_structure_version_starts_at_one"),
        # FR-191's lifecycle, at the layer a direct `UPDATE` cannot walk past. Without
        # it a structure could hold `live`, and a status no query branches on is skipped
        # rather than refused — `model_status_is_in_the_lifecycle`'s lesson.
        CheckConstraint(
            "status IN ('draft', 'reconciled', 'review', 'approved', 'superseded', "
            "'archived')",
            name="peril_structure_status_is_in_the_lifecycle",
        ),
        # FR-190: the reconciliation is the evidence an approval reads, so every state
        # that can be approved or was approved carries one. `fitted_model_has_diagnostics`
        # is the same invariant about the same kind of evidence.
        CheckConstraint(
            "status IN ('draft', 'archived') OR reconciliation IS NOT NULL",
            name="reconciled_peril_structure_has_a_reconciliation",
        ),
        Index("ix_peril_structures_slug_status", "workspace_id", "slug", "status"),
        {
            "info": {
                "immutability": "guarded",
                "guards": [
                    "approval_guard",
                    "peril_structures_composition_immutable",
                    "peril_structures_reconciled_undeletable",
                ],
                "reason": "the composition is frozen, the lifecycle moves",
            }
        },
    )


class CustomObjectiveRow(Base):
    """A Custom Objective (`02` §4.5, FR-142, FR-163).

    Shaped like `PerilStructureRow` rather than like `DiagnosticsRow`: it is versioned,
    approvable, and referenced **by name** — a Model Spec carries
    `custom_objective:<slug>@<version>`, so a row reachable only by id could not be resolved
    from the spec that names it.

    Versioned rather than edited, because FR-163 makes editing an approved objective a
    new version needing fresh certification. That is not a convention the service can be
    trusted to keep alone: a model fitted last month must still resolve its ref to the loss
    it was actually fitted under, so `uq_custom_objectives_slug_version` and the
    `custom_objectives_definition_immutable` trigger together make the definition columns
    unwritable once the row exists. Only the lifecycle columns move.
    """

    __tablename__ = "custom_objectives"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": ObjectiveStatus},
    )

    #: `template` or `expression` (FR-144). Stored rather than assumed, because the two arms
    #: live in this table side by side.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="template")
    #: §4.5's template name. Null on an `expression` row.
    template: Mapped[str | None] = mapped_column(String(32))
    #: The author's chosen parameters — **not** §4.5's defaults resolved into them.
    #: `compile_objective` resolves defaults at fit time on purpose: a stored artifact that
    #: had silently absorbed them would let a later change to a default rewrite the meaning
    #: of an already-approved objective.
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: FR-153's declaration, whole, through the `Applicability` contract.
    applicability: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    hessian_strategy: Mapped[str] = mapped_column(String(16), nullable=False, default="clip_to_min")
    hessian_min: Mapped[float] = mapped_column(Float, nullable=False, default=1e-6)
    description: Mapped[str | None] = mapped_column(Text)
    #: The `expression` arm (`02` §4.6, FR-144); all four are NULL on a `template` row.
    #: `loss`, `parameters` and `bound_symbols` are definition columns, frozen at insert by
    #: the trigger. `derived` is the platform's own output and is written once, from NULL,
    #: while the row is a `draft` (the same trigger).
    bound_symbols: Mapped[list[str] | None] = mapped_column(JSONB(none_as_null=True))
    parameters: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB(none_as_null=True))
    loss: Mapped[str | None] = mapped_column(Text)
    derived: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))

    #: FR-146's evidence. Not a foreign key to `objective_certificates` only because
    #: the certificate points back the other way and one direction is enough; the CHECK
    #: below is what makes a status past `draft` mean something.
    certificate_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: Not a foreign key, for the reason `models.approval_request_id` is not: `MODEL`
    #: depends on `GOV` and never the reverse (DEP-1).
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_custom_objectives_slug_version"
        ),
        CheckConstraint("version >= 1", name="custom_objective_version_starts_at_one"),
        CheckConstraint("hessian_min > 0", name="custom_objective_hessian_min_is_positive"),
        # FR-163's five states. `certified` sits between `draft` and `review` because
        # FR-146 makes certification the condition of submission, not of approval.
        CheckConstraint(
            "status IN ('draft', 'certified', 'review', 'approved', 'deprecated')",
            name="custom_objective_status_is_in_the_lifecycle",
        ),
        # FR-146, at the layer a direct `UPDATE` cannot walk past. `deprecated` joins
        # `draft` because it is reachable from `draft`: an objective abandoned before it was
        # ever certified is withdrawn, not certified. The type says the same thing; this is
        # the half that survives a migration or a fixture.
        CheckConstraint(
            "status IN ('draft', 'deprecated') OR certificate_id IS NOT NULL",
            name="certified_objective_has_a_certificate",
        ),
        # FR-144, FR-207: each field belongs to one arm. A `template` row names its template
        # and carries none of the expression fields; an `expression` row carries its loss,
        # its symbols and its parameters and names no template. `derived` may be NULL on an
        # expression (a draft not yet derived), so it is not required here.
        CheckConstraint(
            "(kind = 'template' AND template IS NOT NULL AND bound_symbols IS NULL "
            "AND parameters IS NULL AND loss IS NULL AND derived IS NULL) "
            "OR (kind = 'expression' AND template IS NULL AND bound_symbols IS NOT NULL "
            "AND parameters IS NOT NULL AND loss IS NOT NULL)",
            name="custom_objective_fields_follow_kind",
        ),
        Index("ix_custom_objectives_slug_status", "workspace_id", "slug", "status"),
        {
            "info": {
                "immutability": "guarded",
                "guards": [
                    "approval_guard",
                    "custom_objectives_definition_immutable",
                    "custom_objectives_undeletable",
                ],
                "reason": "as 9",
            }
        },
    )


class ObjectiveCertificateRow(Base):
    """An Objective Certificate (`02` §4.7, FR-146).

    Insert-only at the privilege layer (FR-43), for `TransparencyArtifactRow`'s reason:
    `06` §4.2 makes it the required evidence for a Custom Objective's approval, and evidence
    that can change after the decision is not evidence.

    Several rows per objective version are expected, not prevented. Re-certifying after a
    library upgrade is the normal way a finding is found, and the earlier certificate is
    what an already-granted approval argued from — so the read takes the latest and the
    older rows stay.
    """

    __tablename__ = "objective_certificates"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    custom_objective_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    #: Denormalised from the objective row on purpose: a certificate names the *version* it
    #: certifies, and FR-163's "editing creates a new version" is only auditable if the
    #: evidence says which one it measured without a join to a row that may since have moved.
    objective_version: Mapped[int] = mapped_column(Integer, nullable=False)
    certified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: The `CertificateResult` — checks, sampling grid and library versions — whole.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        CheckConstraint("objective_version >= 1", name="certificate_version_starts_at_one"),
        Index(
            "ix_objective_certificates_objective",
            "workspace_id",
            "custom_objective_id",
            "certified_at",
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class CustomMetricRow(Base):
    """A Custom Metric (`02` §4.13, FR-154, FR-155).

    Shaped like `CustomObjectiveRow` on purpose — FR-154 makes a metric follow "the
    same lifecycle and grammar as objectives" — but a metric is never differentiated, so it
    carries no `hessian_strategy` and no `hessian_min`.

    Versioned and referenced by name for the same reason an objective is: a `GbmSpec`
    resolves `custom_metric:<slug>@<version>`, and early stopping decided a fit's outcome
    under that reference, so the reference must keep meaning what it meant.
    `uq_custom_metrics_slug_version` and the `custom_metrics_definition_immutable` trigger
    make the definition columns unwritable once the row exists; only the lifecycle columns
    move.
    """

    __tablename__ = "custom_metrics"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": MetricStatus},
    )

    #: `template` for the whole of Phase 1, mirroring `CustomObjectiveRow.kind` (FR-155
    #: reuses FR-150's rule). Stored rather than assumed for the same reason: a Phase 2
    #: `expression` row will live in this table beside these.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="template")
    #: §4.5's template name, reused whole (§4.13: "`Applicability`, `ObjectiveTemplate`... are
    #: imported from §4.5 rather than restated").
    template: Mapped[str | None] = mapped_column(String(32))
    #: The author's chosen parameters — the named template's own, never its resolved
    #: defaults (`CustomObjectiveRow.params`'s reasoning applies unchanged).
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: Must be no wider than §4.5's own applicability for the template (§4.13) — checked by
    #: `CustomMetric._applicability_is_within_the_template`, not by this column.
    applicability: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    #: FR-156: which way is "better", declared with the metric. Only the two directions
    #: an early-stopping loop can compare successive values with — see the CHECK below and
    #: `CustomMetric._direction_is_usable_for_stopping`, which the CHECK's name mirrors.
    direction: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)

    #: FR-157's evidence. Not a foreign key to `metric_certificates`, for
    #: `CustomObjectiveRow.certificate_id`'s reason: the certificate points back the other
    #: way, and the CHECK below is what makes a status past `draft` mean something.
    certificate_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: Not a foreign key: `MODEL` depends on `GOV` and never the reverse (DEP-1).
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_custom_metrics_slug_version"
        ),
        CheckConstraint("version >= 1", name="custom_metric_version_starts_at_one"),
        # FR-154's "same lifecycle as objectives" — the identical five states.
        CheckConstraint(
            "status IN ('draft', 'certified', 'review', 'approved', 'deprecated')",
            name="custom_metric_status_is_in_the_lifecycle",
        ),
        # FR-156, at the layer a direct `UPDATE` cannot walk past. `CustomMetric`
        # refuses `closer_to_one_is_better` and `not_ordered` in
        # `_direction_is_usable_for_stopping` because early stopping compares successive
        # values and needs a monotone "better"; this CHECK mirrors that validator exactly,
        # admitting only the two members it accepts, not `comparison.MetricDirection`'s
        # other two.
        CheckConstraint(
            "direction IN ('lower_is_better', 'higher_is_better')",
            name="custom_metric_direction_is_usable_for_stopping",
        ),
        # FR-155/FR-150 for the whole of Phase 1, mirroring
        # `CustomMetric._only_templates_are_built`: a `kind = 'expression'` row would carry
        # no loss at all, since nothing an expression metric needs is built yet.
        CheckConstraint(
            "kind = 'template' AND template IS NOT NULL",
            name="custom_metric_is_a_template_in_phase_1",
        ),
        # FR-157, at the layer a direct `UPDATE` cannot walk past. Mirrors
        # `CustomMetric._a_status_past_draft_rests_on_a_certificate` (corrected 2026-08-19,
        # `30b6388`): `deprecated` joins `draft` because `VALID_METRIC_TRANSITIONS` reaches
        # it directly from `draft` — a metric abandoned before it was ever certified is
        # withdrawn, not certified, and withdrawing it must not require inventing a
        # certificate for a metric nobody ever ran.
        CheckConstraint(
            "status IN ('draft', 'deprecated') OR certificate_id IS NOT NULL",
            name="certified_metric_has_a_certificate",
        ),
        Index("ix_custom_metrics_slug_status", "workspace_id", "slug", "status"),
        {
            "info": {
                "immutability": "guarded",
                "guards": [
                    "approval_guard",
                    "custom_metrics_definition_immutable",
                    "custom_metrics_undeletable",
                ],
                "reason": "the definition is frozen, the lifecycle moves",
            }
        },
    )


class MetricCertificateRow(Base):
    """A Metric Certificate (`02` §4.13, FR-157).

    Insert-only at the privilege layer (FR-43), for `ObjectiveCertificateRow`'s reason:
    a certificate is the required evidence behind a Custom Metric's approval, and evidence
    that can change after the decision is not evidence.

    Several rows per metric version are expected, not prevented — `ObjectiveCertificateRow`'s
    re-certification reasoning applies unchanged.
    """

    __tablename__ = "metric_certificates"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    custom_metric_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    #: Denormalised from the metric row, for `ObjectiveCertificateRow.objective_version`'s
    #: reason: the evidence must say which version it measured without a join to a row that
    #: may since have moved on.
    metric_version: Mapped[int] = mapped_column(Integer, nullable=False)
    #: A `datetime`, not text — `MetricCertificate.certified_at` is typed `datetime` in
    #: `model_schema.metrics` (corrected during Task 2), and this column carries it as a
    #: timestamptz for the same reason `ObjectiveCertificateRow.certified_at` does.
    certified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: The `CertificateResult` — checks, sampling grid and library versions — whole.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        CheckConstraint("metric_version >= 1", name="metric_certificate_version_starts_at_one"),
        Index(
            "ix_metric_certificates_metric",
            "workspace_id",
            "custom_metric_id",
            "certified_at",
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RatingVersionRow(Base):
    """A Phase 1b rating version (OD1, W7-3) — the artifact a model approval reaches.

    Minimal on purpose: `slug`, `version`, `status` (`draft → review → approved`), the
    dataset version it was fitted against, the pinned approved Model as an `ArtifactRef`
    string (`model:{slug}@{version}`), and the envelope timestamps. The full `03` surface
    stays Phase 2 (FR-440).
    """

    __tablename__ = "rating_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft",
        info={"status_vocabulary": RatingVersionStatus},
    )
    dataset_version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    #: The pinned approved Model, as the canonical `model:{slug}@{version}` string (ID-3).
    model_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    #: The widened 03 §4.3 contract (W9-3). All optional so Phase 1b rows keep parsing.
    algorithm_ref: Mapped[str | None] = mapped_column(String(100))
    pins: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    model_reference_mode: Mapped[str] = mapped_column(String(16), default="exact")
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bundle: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    change_summary: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", "version", name="uq_rating_versions_slug_version"),
        Index("ix_rating_versions_workspace", "workspace_id", "slug"),
        CheckConstraint(
            "status IN (" + ", ".join(f"'{s.value}'" for s in RatingVersionStatus) + ")",
            name="rating_version_status_is_in_the_lifecycle",
        ),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard", "rating_versions_content_guard"],
                "reason": (
                    "lifecycle under approval_guard (live and retired held as approved is); "
                    "content held once past draft by rating_versions_content_guard "
                    "(e5b2a7d94c13); the TRUNCATE gap (E1) closed"
                ),
            }
        },
    )


class RatingAlgorithmRow(Base):
    """A saved Rating Algorithm (03 §4.1, W9-2).

    The validated algorithm is stored as its JSON content — a declarative artifact,
    never a pickle (CLAUDE.md §2). Save-time validation runs before a row is written;
    the `content` column therefore holds only validated algorithms.
    """

    __tablename__ = "rating_algorithms"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_rating_algorithms_slug_version"
        ),
        Index("ix_rating_algorithms_workspace", "workspace_id", "slug"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RateTableRow(Base):
    """A rate table catalog entry (03 §3.3, W10-2).

    The declarative definition (keys, value column, bounds, default row) lives on each
    immutable version; this row only names the table and tracks its current version.
    """

    __tablename__ = "rate_tables"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_rate_tables_workspace_slug"),
        Index("ix_rate_tables_workspace", "workspace_id", "slug"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["rate_tables_pointer_only"],
                "reason": "DP-9",
            }
        },
    )


class RateTableVersionRow(Base):
    """An immutable rate table version (03 §3.3, FR-229/232, W10-2).

    The `definition` JSONB holds the validated `RateTable` shape (with the real
    version number injected); `seeded_from` holds the `SeededFrom` shape for versions
    seeded from a model (FR-230). `storage` is fixed at write time — a `rows`
    version carries cells in `rate_table_cells`, a `parquet` version a blob (W10-3).
    """

    __tablename__ = "rate_table_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    rate_table_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    storage: Mapped[str] = mapped_column(String(16), nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    change_note: Mapped[str] = mapped_column(Text, nullable=False)
    seeded_from: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cells: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by_operation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by_import: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_by_edit: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "rate_table_id", "version_number", name="uq_rate_table_versions_table_version"
        ),
        Index("ix_rate_table_versions_table", "rate_table_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RateTableCellRow(Base):
    """One cell of a `rows`-storage version (03 §3.3, FR-231, W10-2).

    `key` is the key tuple as a JSON array (`["male", 25]`); `value` is the decimal
    relativity as a JSON string — never a float (R2).
    """

    __tablename__ = "rate_table_cells"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    version_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    key: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    value: Mapped[str] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        UniqueConstraint("version_id", "key", name="uq_rate_table_cells_version_key"),
        Index("ix_rate_table_cells_version", "version_id"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RegressionSuiteRow(Base):
    """The registry row of one Regression Suite (03 §4.7, FR-260; PL-1189 Task 4).

    One suite per Rating Algorithm per workspace, **enforced by the database**: unique on
    `(workspace_id, algorithm_slug)` as well as on `(workspace_id, slug)`, so two writers
    racing to create a suite for one algorithm cannot both succeed — there is no
    check-then-insert to race (audit finding F6). The versions live in
    `RegressionSuiteVersionRow`.
    """

    __tablename__ = "regression_suites"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    algorithm_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_regression_suites_slug"),
        UniqueConstraint(
            "workspace_id", "algorithm_slug", name="uq_regression_suites_algorithm"
        ),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RegressionSuiteVersionRow(Base):
    """One immutable version of a Regression Suite (03 §4.7, FR-260).

    `content` is the validated `RegressionSuiteContent` as JSON — golden-quote contexts
    included, which is why every read is permission-checked (NFR-499). `content_hash` is
    `suite_content_hash(content)`, the pin a Rating Version's evidence carries.
    `created_by` is a copy; the author the approval delta reads is the actor of this
    version's `regression_suite.created` Audit Event (`06` FR-368).
    """

    __tablename__ = "regression_suite_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    suite_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("regression_suites.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    change_note: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("suite_id", "version", name="uq_regression_suite_versions_version"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RegressionRunRow(Base):
    """One Regression Run of a Rating Version (03 §4.9, FR-260, FR-261; PL-1205 Task 5).

    `run` is the validated `RegressionRun` as JSON — a failing property's `counterexample`
    is a quote-input fragment, which is why every read is permission-checked
    (`rating:read`, NFR-499 as clarified for FR-1221). `bundle_hash`, `suite_content_hash`,
    `overall` and `finished_at` are copies for querying, written from the same object in
    one operation by `app.platform.regression_runs.persist_run`, the single writer.

    **`cases_blob_sha256` is the scalar digest of the run's case log**, duplicated out of
    `run["cases_blob"]` because the generic blob route's deny matches each registered
    column as a scalar (`select(column).where(column == sha256)`); a digest held only
    inside the JSONB would leave the case log readable there. The same writer sets both.
    """

    __tablename__ = "regression_runs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    rating_version_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("rating_versions.id"), nullable=False
    )
    run: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    suite_content_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    overall: Mapped[str] = mapped_column(String(8), nullable=False)
    cases_blob_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        Index(
            "ix_regression_runs_latest",
            "rating_version_id", "bundle_hash", "suite_content_hash", "finished_at",
        ),
        Index("ix_regression_runs_cases_blob_sha256", "cases_blob_sha256"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class ScoringTraceRow(Base):
    """A sampled scoring trace: a thin queryable row beside its blob body.

    `03` §4.5's `Trace`, `03` FR-258/259, `00` NFR-459, WK-671 Task 4A (RL-888).

    **The row is a projection of the blob and is written from the same serialised `Trace`
    object, in one operation** — never assembled separately, which is what would let the
    two diverge. `quote_id`, `rating_version_ref` and `bundle_hash` are copied out of the
    body purely for querying; `sample_reason` is the one field the body does not carry at
    all. `app.platform.traces.write_trace` is the single writer.

    **`environment` is a plain string, not a Deployment FK** (C2): `Deployment` does not
    exist before WK-674, so there is nothing to reference yet. A row written for the
    real-time production path (Slice 2 / Task 4B) carries the environment it was scored
    in; a row written on request for a batch Job (FR-258's "on request", RL-890)
    carries no environment at all, because a batch run has no live environment the way a
    real-time quote does. `GET /api/v1/traces` (`03` §5.1, "**production** traces") reads
    that absence as its exclusion signal — a batch-produced trace never has one to match.

    **No FK to `blobs`.** The reference-counted `retain`/`release` pair
    (`app/platform/blobs.py`) is how every other row in this platform keeps a blob alive;
    `write_trace` calls `blobs.retain` in the same transaction as this insert, which is
    what keeps `ref_count > 0` and makes the row's blob invisible to GC's
    `ref_count == 0` selector (RL-888's claim, verified rather than assumed — see
    `backend/tests/test_traces.py`'s GC-survival test).

    **`status`, `pending_quote_context` and `served_summary`** (WK-671 Task 4B, RL-862 —
    `docs/rulings/RL-00862-serve-untraced-produce-the-trace-off-the-request-path-by-deterministic-re-score.md`):
    trace *production* is decoupled from the serving request, so a sampled real-time outcome is
    first persisted `pending` — no body yet — with the Quote Context it will be re-scored
    from and the served result's summary to verify reproduction against. An off-path Job
    (`app.worker.trace_handlers`) re-scores the *pinned* bundle, and
    `app.platform.traces.complete_pending_trace` turns the row `complete` (reproduced,
    body written) or `mismatch` — either the re-score ran and did not reproduce the
    served result (condition (b), body kept as evidence) or the pinned bundle no longer
    resolves at all (condition (a), no re-score attempted, no body) — recorded either way,
    never swallowed. A row `write_trace` writes directly (a batch Job's on-request trace,
    FR-258/RL-890) is `complete` from the start — there is no pending phase when
    the caller already holds the full `Trace`.

    **Still no `UPDATE` grant** (`d3b955a63d6a`). Completing a pending row is a `DELETE`
    of the pending row and an `INSERT` of the finished one at the same id, inside one
    transaction — never an `UPDATE` statement, so `835988d1de4c`'s revocation is
    unaffected.
    """

    __tablename__ = "scoring_traces"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    quote_id: Mapped[str | None] = mapped_column(String(128))
    #: The canonical `rating_version:{slug}@{version}` string (ID-3), copied from the body.
    rating_version_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    #: Why this trace was persisted: `rate` (the configured sampling rate rolled sample),
    #: `decline` or `error` (FR-259's 100 % floors). Task 4B decides which.
    sample_reason: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Null for a batch-produced trace (see class docstring); set by the real-time path.
    environment: Mapped[str | None] = mapped_column(String(32))
    #: The Deployment this trace was served under (`03` §4.12, PL-1392 Task 3). Nullable:
    #: a trace written before Deployments existed, or for a batch Job, had none, and the
    #: `environment` string above stays a string (never a foreign key) so it cannot dangle.
    deployment_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("deployments.id")
    )
    #: The blob body's digest — `app.platform.blobs.blob_key`/`BlobStore.read` resolve it.
    #: Null while `status == "pending"`, and on a `mismatch` row whose pinned bundle no longer
    #: resolved (no body was written); every `complete` row, and every `mismatch` row that
    #: re-scored, has it (Task 4B).
    blob_sha256: Mapped[str | None] = mapped_column(String(64))
    #: `pending` (awaiting off-path re-score), `complete` (reproduced and blobbed),
    #: `mismatch` (the re-score ran but did not reproduce the served result, or the
    #: pinned bundle no longer resolves). A row `write_trace` writes directly is always
    #: `complete`. Task 4B.
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="complete",
        info={"approval_capable": False},
    )
    #: The `QuoteContext` the off-path Job re-scores from, as JSON — the access-controlled
    #: carrier RL-862 §8.4 requires in place of `JobRow.parameters`. `None` once a row
    #: is `complete`/`mismatch` and no longer needed (or for a `write_trace`-direct row,
    #: which never has a pending phase at all).
    pending_quote_context: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    #: `outcome`/`decline_reasons`/`premium_ladder`/`outputs` of the result actually
    #: served — never raw quote inputs — what the re-score's own summary is compared
    #: against for RL-862's condition (b) reproduction check.
    served_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    #: What the ≥ 13-month retention floor (NFR-459) is measured from. Preserved across
    #: a pending row's completion (the delete-and-reinsert passes the original value
    #: through explicitly) — completion must not reset this, or it would silently shorten
    #: the floor for a row that, from NFR-459's point of view, has not moved.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "bundle_hash ~ '^sha256:[a-f0-9]{64}$'",
            name="bundle_hash_format",
        ),
        CheckConstraint(
            "blob_sha256 ~ '^[a-f0-9]{64}$'",
            name="blob_sha256_format",
        ),
        CheckConstraint(
            "sample_reason IN ('rate', 'decline', 'error')",
            name="sample_reason_known",
        ),
        CheckConstraint(
            "status IN ('pending', 'complete', 'mismatch')",
            name="status_known",
        ),
        CheckConstraint(
            # `complete` always has a body; `pending` never does. `mismatch` may go
            # either way — condition (b) keeps the body as evidence, condition (a) has
            # none because no re-score was attempted against an unresolvable bundle.
            "(status <> 'pending' OR blob_sha256 IS NULL) "
            "AND (status <> 'complete' OR blob_sha256 IS NOT NULL)",
            name="blob_required_unless_pending",
        ),
        Index(
            "ix_scoring_traces_workspace_rating_version",
            "workspace_id",
            "rating_version_ref",
        ),
        Index("ix_scoring_traces_created_at", "created_at"),
        # `GET /blobs/{sha256}` asks, on every download, whether any trace references the
        # digest (the quote-input refusal, `07` §5.1 2026-09-28); unindexed, that is a
        # sequential scan of every trace (#868, the deputy's ruling of 18:55:39 BST).
        Index("ix_scoring_traces_blob_sha256", "blob_sha256"),
        {
            "info": {
                "immutability": "mutable",
                "reason": "a pending trace is replaced",
            }
        },
    )


class TenantMarkerRow(Base):
    """The single-row marker binding this database to one tenant (`07` FR-436, ADR-710).

    Written once, by the migration that creates it, from `Settings.tenant_id`. The
    application reads it at startup and never writes it. The `smallint` key with
    `CHECK (id = 1)` is what makes a second row impossible: the database refuses it.
    """

    __tablename__ = "tenant_marker"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "read-only in application code at a3fc2e8d (SELECT at startup); append- "
                    "only enforcement deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


def approval_guarded_tables() -> set[str]:
    """Every table whose `status` column declares a vocabulary with an `APPROVED` member.

    The approval guard's population (RL-1301 A.4.1): derived from the column metadata,
    never listed, so a table that adds approval without declaring it cannot be missed.
    `test_approval_guard.py` holds the declarations to account.
    """
    return {
        table.name
        for table in Base.metadata.tables.values()
        if "status" in table.c
        and hasattr(table.c["status"].info.get("status_vocabulary"), "APPROVED")
    }


class SubGraphVersionRow(Base):
    """One immutable Sub-graph Version (03 §4.11, FR-217's artifact limb; WK-1250 Slice 1).

    A version is written once and never changed (`00` FR-4): there is no `updated_at` and
    no `parent_id`, and no code path updates a row. The validated `SubGraph` is stored as
    JSON content, never a pickle. `change_note` is required on every version (RL-1309 DP-1).
    """

    __tablename__ = "sub_graph_versions"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    change_note: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_sub_graph_versions_slug_version"
        ),
        Index("ix_sub_graph_versions_workspace", "workspace_id", "slug"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class EnvironmentRow(Base):
    """A named place a Rating Version is deployed to (`07` §4.2, FR-428; WK-674 Slice 2).

    **Deployment-wide, not per workspace** (ADR-710): there is no `workspace_id`. `slug` is
    immutable and unique across **all** rows, retired included (RL-1301 A.6): a retired
    Environment keeps its row and its slug, and a slug is never reissued. `name` is the only
    renamable part. `requires_prior_environment` is the predecessor's slug, read by FR-429's
    promotion-order predicate. There is no `live_deployments` column: it is derived from the
    Deployment rows. The migration seeds `dev`, `uat` and `prod`.
    """

    __tablename__ = "environments"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    promotion_order: Mapped[int] = mapped_column(Integer, nullable=False)
    requires_prior_environment: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("environments.slug")
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("slug", name="uq_environments_slug"),
        CheckConstraint("promotion_order >= 1", name="promotion_order_positive"),
        {
            "info": {
                "immutability": "mutable",
                "reason": "renamed and retired in place (environments.py:262-373)",
            }
        },
    )


class EnvironmentSettingRow(Base):
    """An Environment-level value for one setting (`07` §4.4, FR-431, FR-446; WK-674 Slice 3).

    The layer between the process variable and the workspace setting (`RL-1311`). Keyed by
    the Environment's id, so a rename or retirement leaves the row where it is. Only values
    that were set are stored: no row means the layer is silent and resolution falls through.
    `updated_by` is the writing principal's id, `NULL` only for the platform itself.
    """

    __tablename__ = "environment_settings"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("environment_id", "key", name="uq_environment_settings_environment_key"),
        {
            "info": {
                "immutability": "mutable",
                "reason": "a setting's value is replaced (settings.py:603-611)",
            }
        },
    )


class DeploymentRequestRow(Base):
    """The artifact that precedes a gated deploy (`03` §4.12, RL-1301 A; WK-674 Slice 2).

    Its reference is `deployment:<environment slug>@<n>`, so `slug` holds the **Environment's
    slug** and `version` is numbered per `(workspace_id, slug)`. `status` declares
    `DeploymentRequestStatus`, which has an `APPROVED` member, so `approval_guarded_tables()`
    derives this table into the approval guard's population, and the creating migration
    installs `approval_guard()` on it with no `'flag'` argument: only a decided approval
    request writes `approved` (RL-1301 A.4). `evidence` is the two items pinned once at
    submission.
    """

    __tablename__ = "deployment_requests"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    rating_version_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="draft",
        info={"status_vocabulary": DeploymentRequestStatus},
    )
    approval_request_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    change_summary: Mapped[str] = mapped_column(Text, nullable=False)
    submitted_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "workspace_id", "slug", "version", name="uq_deployment_requests_slug_version"
        ),
        CheckConstraint(
            "status IN ('draft', 'review', 'approved', 'rejected', 'withdrawn', 'executed')",
            name="status_known",
        ),
        Index("ix_deployment_requests_environment", "environment_id"),
        {
            "info": {
                "immutability": "guarded",
                "guards": ["approval_guard"],
                "reason": "lifecycle under approval_guard (c4a81f6d2e95)",
            }
        },
    )


class DeploymentRow(Base):
    """One approved Rating Version bound to one Environment at a point in time (`03` §4.12).

    **A record, not a Governed Artifact**: no status, never updated or deleted (`00` FR-4).
    The migration grants the application role `SELECT` and `INSERT` only. The Deployment
    Request it executed is null only for a target with no `deployment` policy entry
    (RL-1301 A.5).
    """

    __tablename__ = "deployments"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    rating_version_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    deployed_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    deployed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    deployment_request_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("deployment_requests.id")
    )

    __table_args__ = (
        CheckConstraint("bundle_hash ~ '^sha256:[a-f0-9]{64}$'", name="bundle_hash_format"),
        Index("ix_deployments_environment", "workspace_id", "environment_id", "deployed_at"),
        {
            "info": {
                "immutability": "append_only",
            }
        },
    )


class RoutingRuleRow(Base):
    """One write of an Environment's date-routing rule (`03` §4.13, FR-270; WK-674 Slice 6).

    Append-only: the latest row of an Environment is its current rule, and an empty `ranges`
    clears it (`RL-1834` D1). `ranges` is the list of `model_schema.RoutedRange`, JSON-dumped.
    The migration grants the application role `SELECT` and `INSERT` only.
    """

    __tablename__ = "routing_rules"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    ranges: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    written_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    written_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_routing_rules_environment", "workspace_id", "environment_id", "written_at"),
        {"info": {"immutability": "append_only"}},
    )


class ShadowConfigRow(Base):
    """One write of an Environment's shadow configuration (`03` §4.13, FR-271; Slice 6).

    Append-only; the latest row of an Environment is current (`RL-1834` D2).
    `candidate_bundle_hash` is the candidate's compiled bundle at write time.
    """

    __tablename__ = "shadow_configs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    candidate_rating_version_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    candidate_bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    fraction: Mapped[float] = mapped_column(Float, nullable=False)
    written_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    written_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint("fraction > 0 AND fraction <= 1", name="fraction_in_unit_interval"),
        CheckConstraint(
            "candidate_bundle_hash ~ '^sha256:[a-f0-9]{64}$'", name="bundle_hash_format"
        ),
        Index("ix_shadow_configs_environment", "workspace_id", "environment_id", "written_at"),
        {"info": {"immutability": "append_only"}},
    )


class ShadowResultRow(Base):
    """One shadow-scored quote: the live and the candidate `ScoringResult` (`03` §4.13).

    Append-only. Each result is the `ScoringResult` JSON without `trace` and `timing_ms`, so the
    premiums are held exactly as `ScoringResult` holds them. No Quote Context is stored, so the
    table is not a quote-input store (NFR-499). `live_deployment_id` is null when the live
    quote was served by no Deployment of the Environment.
    """

    __tablename__ = "shadow_results"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    environment_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("environments.id"), nullable=False
    )
    live_deployment_id: Mapped[UUID | None] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("deployments.id")
    )
    scored_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    live_result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    candidate_result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)

    __table_args__ = (
        Index("ix_shadow_results_environment", "workspace_id", "environment_id", "scored_at"),
        {"info": {"immutability": "append_only"}},
    )


class DislocationRunRow(Base):
    """One Dislocation Run, the citable artifact (03 §4.6, FR-263, FR-265; PL-1501 Task 2).

    `run` is the validated `DislocationRun` as JSON. `baseline_ref`, `candidate_ref`,
    `baseline_bundle_hash`, `candidate_bundle_hash`, `portfolio_dataset_version_id`,
    `movers_blob_sha256` and `job_id` are copies for querying, written from the same object
    in one operation by `app.platform.dislocation_runs.persist_run`, the single writer.
    `(workspace_id, candidate_ref, candidate_bundle_hash)` is the lookup `06` FR-257 limb (2)
    reads: the runs naming one candidate at one bundle hash.

    **`movers_blob_sha256` is the scalar digest of the run's movers blob**, copied out of
    `run["largest_movers_blob"]`. It is deliberately **not** registered in
    `QUOTE_INPUT_BLOB_COLUMNS` (RL-1504 item 5): the blob holds `dislocation_frame`'s own
    columns and no portfolio column, so it is not a quote-input store. The generic blob
    route refuses it all the same, because no Dataset Version table and no
    `JobResult(kind="blob")` references the digest; `GET .../{id}/movers` is its one reader.
    """

    __tablename__ = "dislocation_runs"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    run: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    baseline_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    candidate_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    baseline_bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    candidate_bundle_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    portfolio_dataset_version_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), nullable=False
    )
    movers_blob_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    job_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)

    __table_args__ = (
        Index(
            "ix_dislocation_runs_candidate",
            "workspace_id", "candidate_ref", "candidate_bundle_hash",
        ),
        Index("ix_dislocation_runs_movers_blob_sha256", "movers_blob_sha256"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "INSERT-only in application code at a3fc2e8d; append-only enforcement "
                    "deferred (PL-1769 plan review R3)"
                ),
            }
        },
    )


class BlobUploadRow(Base):
    """A Blob Upload: a client upload to the staging area, recorded when its URL is issued
    (`07` §4.5, FR-1776, `RL-1724`).

    Written by `POST /api/v1/blobs/upload-url` in the caller's unit of work, so that the staging
    key is known to the platform and not only to the client that received it: without this row
    a `dataset:write` holder in another workspace who learned a key could complete it and own
    the bytes. `workspace_id` is the authorisation boundary for completion; `principal_id` is
    recorded, not checked. `job_id` is set when the upload is completed and makes a repeat
    completion return the first Job; `sha256` (a foreign key to `blobs.sha256`) is set, in the
    transaction that writes the `blobs` row and takes its reference, when the promotion has run.

    `RL-1724` describes `s3_upload_id`, `part_count`, `job_id` and `principal_id` without naming
    them: the maintainer concurred in those names (2026-10-16 09:44:39 BST). `sha256` and
    `staging_key` are the names the maintainer ruled (2026-10-16 09:46:32 BST).
    """

    __tablename__ = "blob_uploads"

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True, default=new_uuid7)
    workspace_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), nullable=False)
    staging_key: Mapped[str] = mapped_column(Text, nullable=False)
    s3_upload_id: Mapped[str | None] = mapped_column(Text)
    part_count: Mapped[int] = mapped_column(Integer, nullable=False)
    media_type: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    complete_by: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    job_id: Mapped[UUID | None] = mapped_column(PgUUID(as_uuid=True))
    sha256: Mapped[str | None] = mapped_column(String(64), ForeignKey("blobs.sha256"))

    __table_args__ = (
        CheckConstraint("part_count BETWEEN 1 AND 10000", name="part_count_in_range"),
        {
            "info": {
                "immutability": "mutable",
                "reason": (
                    "job_id and sha256 are set in place when the upload is completed "
                    "(api/blobs.py, FR-1776); a staging receipt: no artifact keys on its id "
                    "after promotion, the blob is pinned by its own sha256 (PL-1769 row 60)"
                ),
            }
        },
    )
