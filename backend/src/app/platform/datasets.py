"""Dataset versions and the gate (`01` §1.3, §3.1, FR-27, FR-46, FR-34).

> A Model may only be fitted on a Dataset Version whose status is `validated`. There is no
> override, no "force fit", and no admin bypass.

This module is where that is true or not. Three things make it true:

* **Version allocation is serialised** (FR-27, ID-2). `version = max + 1` computed
  under a lock, with a unique constraint behind it — two concurrent ingestions must not
  both become `@12`, because a reference to `@12` has to mean one body of data for ever.
* **`validated` is reachable only through `promote`**, which reads the report and refuses
  unless it passed and every warning is acknowledged. There is no setter.
* **Every transition is audited in the caller's transaction** (`06` R2), so a version's
  status history is as trustworthy as the version itself.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    DatasetRow,
    DatasetSplitRow,
    DatasetVersionRow,
    ServiceAccountRow,
    SourceRow,
    SubjectPurgeRow,
    UserRow,
)
from app.errors import PlatformError
from app.observability.logging import get_logger
from app.platform import approvals, audit, blobs, rbac
from model_schema import (
    VALID_DATASET_TRANSITIONS,
    ArtifactRef,
    DataDictionaryEntry,
    Dataset,
    DatasetKind,
    DatasetLineage,
    DatasetSplit,
    DatasetStatus,
    JobSource,
    LineageBuiltFrom,
    LineageDependsOn,
    LineageDerivedVersion,
    Permission,
    Principal,
    RecordGrain,
    ScopeType,
    SourceKind,
)

__all__ = [
    "archive_version",
    "create_dataset",
    "create_source",
    "derive_version",
    "fittable_or_refuse",
    "lineage_of",
    "list_splits",
    "load_dataset",
    "load_version",
    "new_version",
    "promote_to_validated",
    "purge_subject",
    "read_version",
    "record_split",
    "resolve_artifact_ref",
    "to_schema",
    "to_split",
    "transition",
    "update_dictionary",
]

_log = get_logger("app.datasets")

#: Namespace for the advisory lock that serialises version allocation, distinct from the
#: audit chain's so the two never contend.
_VERSION_LOCK_NAMESPACE = 0x4749_5044  # "GIPD"


async def create_source(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    slug: str,
    kind: SourceKind,
    config: dict[str, Any] | None = None,
    credentials_secret_ref: str | None = None,
) -> SourceRow:
    """Register a Source (FR-26).

    `credentials_secret_ref` must be a `secret:<slug>` reference. A value here would be a
    credential in a table the API returns, which `07` R3 forbids — and the check is a
    database constraint as well, because "we always pass a reference" is a convention and
    conventions are what a hurried change breaks.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.DATASET_WRITE,
    )
    if credentials_secret_ref is not None and not credentials_secret_ref.startswith(
        "secret:"
    ):
        raise PlatformError(
            "VALIDATION_FAILED",
            "Credentials must be a secret reference",
            422,
            "`07` FR-425: credentials are referenced as `secret:<slug>` and resolved "
            "at the point of use. A value here would be stored, returned and logged.",
        )

    row = SourceRow(
        workspace_id=workspace_id,
        slug=slug,
        kind=kind.value,
        config=config or {},
        credentials_secret_ref=credentials_secret_ref,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        raise PlatformError(
            "VALIDATION_FAILED", "Source already exists", 409, f"Source {slug!r} exists."
        ) from None

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="source.created",
        entity_ref=f"reference_table:{slug}@1",
        after={"slug": slug, "kind": kind.value, "credentials": credentials_secret_ref},
    )
    return row


async def create_dataset(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    slug: str,
    description: str | None = None,
    name: str = "",
    line_of_business: str | None = None,
    territory: str | None = None,
    currency: str | None = None,
    default_record_grain: RecordGrain | None = None,
    data_dictionary: Mapping[str, DataDictionaryEntry] | None = None,
) -> DatasetRow:
    """Create a Dataset — the named container its versions belong to (`01` §4.1)."""
    # Before the permission check, not after. A `system` principal fails both — it holds no
    # role, so `effective_permissions` returns the empty set — but `PERMISSION_DENIED`
    # sends the caller looking for a grant, and no grant would fix this: FR-82 makes
    # `owner_id` non-null and `Principal.id` is null for `system` by construction.
    if actor.id is None:
        raise PlatformError(
            "VALIDATION_FAILED",
            "A dataset needs an owner",
            422,
            "FR-82 makes owner_id non-null and set at ingestion; the system principal "
            "has no id and cannot own one. Create it as the user or service account "
            "responsible for it.",
        )
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.DATASET_WRITE,
    )
    row = DatasetRow(
        workspace_id=workspace_id,
        slug=slug,
        owner_id=actor.id,
        name=name or slug,
        description=description,
        line_of_business=line_of_business,
        territory=territory,
        currency=currency or "GBP",
        default_record_grain=(
            default_record_grain.value if default_record_grain is not None else None
        ),
        data_dictionary=_dictionary_json(data_dictionary or {}),
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        raise PlatformError(
            "VALIDATION_FAILED", "Dataset already exists", 409, f"Dataset {slug!r} exists."
        ) from None

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset.created",
        entity_ref=f"dataset:{slug}@1",
        after={
            "slug": slug,
            "name": row.name,
            "currency": row.currency,
            # Ownership is part of what creating a Dataset established (FR-82), and
            # the `after` should say so — otherwise the chain records who acted but not
            # what the act made them responsible for.
            "owner_id": str(row.owner_id),
        },
    )
    return row


def _dictionary_json(entries: Mapping[str, DataDictionaryEntry]) -> dict[str, Any]:
    return {column: entry.model_dump(mode="json") for column, entry in entries.items()}


async def load_dataset(
    session: AsyncSession, *, workspace_id: UUID, slug: str
) -> DatasetRow:
    """A Dataset by slug, or a 404 that does not confirm it exists elsewhere."""
    row = (
        await session.execute(
            select(DatasetRow).where(
                DatasetRow.workspace_id == workspace_id, DatasetRow.slug == slug
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise PlatformError("NOT_FOUND", "Dataset not found", 404, f"No dataset {slug!r}.")
    return row


async def load_dataset_by_id(
    session: AsyncSession, *, workspace_id: UUID, dataset_id: UUID
) -> DatasetRow:
    """A Dataset by id, workspace-scoped.

    Ingestion holds an id rather than a slug, and a caller that fetched by id alone would
    read another workspace's dataset — the id is a UUID, not a secret.
    """
    row = (
        await session.execute(
            select(DatasetRow).where(
                DatasetRow.workspace_id == workspace_id, DatasetRow.id == dataset_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise PlatformError("NOT_FOUND", "Dataset not found", 404, f"No dataset {dataset_id}.")
    return row


async def update_dictionary(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    slug: str,
    entries: Mapping[str, DataDictionaryEntry],
    count_management: Callable[[], Awaitable[None]] | None = None,
) -> DatasetRow:
    """Replace the Data Dictionary, audited with before and after (`01` §5.1, NFR-472).

    `count_management`, when given, is awaited right after the scoped permission check passes,
    so a `403` is never counted (FR-452); a load `404` is counted, because FR-452 exempts only
    `401` and `403`.

    A **replace**, not a merge, and the audit event carries both states. The dictionary
    decides which columns may be modelled at all (FR-12), so "who removed the
    `special_category` marking from this column, and when?" has to be answerable — and a
    merge would make a removal indistinguishable from an omission.
    """
    try:
        row = await load_dataset(session, workspace_id=workspace_id, slug=slug)
    except PlatformError as exc:
        # FR-452 exempts only 401 and 403: the caller passed the route gate, so a load 404 counts.
        if exc.status_code == 404 and count_management is not None:
            await count_management()
        raise
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.DATASET_WRITE,
        resource=rbac.ResourceRef(scope_type=ScopeType.DATASET, scope_id=row.id),
    )
    if count_management is not None:
        await count_management()

    before = dict(row.data_dictionary)
    row.data_dictionary = _dictionary_json(entries)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset.dictionary_updated",
        entity_ref=f"dataset:{slug}@1",
        before={"data_dictionary": before},
        after={"data_dictionary": row.data_dictionary},
    )
    return row


async def set_owner(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    dataset_id: UUID,
    owner_id: UUID,
) -> DatasetRow:
    """Hand a Dataset to a new owner (FR-82).

    Two conditions, not one: **Admin, or the current owner**. Both live here rather than in
    the route so the rule is written once, and so the refusal can name which condition
    failed — a caller who holds `DATASET_WRITE` and is refused would otherwise have no way
    to tell this from a missing permission.

    `ADMIN_MANAGE_ROLES` stands for "an Admin" (FR-82 names the actor, not a
    permission). It is held by the `admin` role and by no other built-in role, and of the
    five admin permissions it is the one about *who is accountable for what* rather than
    about settings, environments or service accounts — which is exactly what an owner is.
    No new permission was added: FR-344's set is closed, and a permission invented for
    one route is a permission no role grants.

    `load_dataset_by_id` folds `workspace_id` into its predicate, which is what makes a
    cross-workspace request a 404 rather than a 403.
    """
    row = await load_dataset_by_id(
        session, workspace_id=workspace_id, dataset_id=dataset_id
    )
    is_owner = actor.id is not None and actor.id == row.owner_id
    if not is_owner and not await rbac.has_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.ADMIN_MANAGE_ROLES,
    ):
        raise PlatformError(
            "PERMISSION_DENIED",
            "Not permitted",
            403,
            "FR-82 lets a Dataset's owner be changed by an Admin or by the current "
            "owner, and you are neither. `dataset:write` is not enough — it permits "
            "editing the data dictionary, not reassigning accountability.",
        )

    before = {"owner_id": str(row.owner_id)}
    row.owner_id = owner_id
    await session.flush()
    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset.owner_changed",
        entity_ref=f"dataset:{row.slug}@1",
        before=before,
        after={"owner_id": str(owner_id)},
    )
    return row


async def resolve_owner_names(
    session: AsyncSession, owner_ids: set[UUID]
) -> dict[UUID, str]:
    """Resolve principal ids to display names, for `Dataset.owner_name` (OQ-552 (a)).

    A principal id is a `users.id` or a `service_accounts.id` — two tables, one query each,
    independent of page size, which is the property that lets the list batch a whole page
    the way `_latest_versions` does. A user resolves to `display_name` or `email` or
    `subject` (the same fallback `authenticate_bearer` records into `Principal.display`);
    a service account resolves to its `slug`. An id in neither table is absent — the
    schema then reports `owner_name = None` and the frontend renders the raw id, which is
    the correct interim and never a fabricated name.
    """
    if not owner_ids:
        return {}

    names: dict[UUID, str] = {}
    users = (
        await session.execute(
            select(UserRow.id, UserRow.display_name, UserRow.email, UserRow.subject).where(
                UserRow.id.in_(owner_ids)
            )
        )
    ).all()
    for user in users:
        names[user.id] = user.display_name or user.email or user.subject
    accounts = (
        await session.execute(
            select(ServiceAccountRow.id, ServiceAccountRow.slug).where(
                ServiceAccountRow.id.in_(owner_ids)
            )
        )
    ).all()
    for account in accounts:
        names.setdefault(account.id, account.slug)
    return names


def to_schema(
    row: DatasetRow,
    *,
    latest_version: tuple[int, str] | None = None,
    last_validated: tuple[int, datetime] | None = None,
    owner_name: str | None = None,
) -> Dataset:
    """The row as the `01` §4.1 artifact the API returns.

    `latest_version` is a `(version, status)` pair rather than two parameters so a caller
    cannot supply one without the other — the schema refuses that combination anyway
    (FR-55), and a pair turns a runtime `ValidationError` into a type error.

    `owner_name` is derived per request and stored on no row; a caller that does not
    resolve it yields `None` and the frontend falls back to the id (OQ-552 (a)).
    """
    return Dataset(
        id=row.id,
        workspace_id=row.workspace_id,
        slug=row.slug,
        name=row.name,
        description=row.description,
        line_of_business=row.line_of_business,
        territory=row.territory,
        currency=row.currency,
        default_record_grain=(
            RecordGrain(row.default_record_grain) if row.default_record_grain else None
        ),
        data_dictionary={
            column: DataDictionaryEntry.model_validate(entry)
            for column, entry in row.data_dictionary.items()
        },
        validation_rule_set_id=row.validation_rule_set_id,
        owner_id=row.owner_id,
        owner_name=owner_name,
        latest_version=latest_version[0] if latest_version else None,
        latest_version_status=(
            DatasetStatus(latest_version[1]) if latest_version else None
        ),
        last_validated_version=last_validated[0] if last_validated else None,
        last_validated_at=last_validated[1] if last_validated else None,
        created_at=row.created_at,
        archived_at=row.archived_at,
    )


async def new_version(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    dataset_id: UUID,
    kind: DatasetKind = DatasetKind.INGESTED,
    source_id: UUID | None = None,
    derived_from: dict[str, Any] | None = None,
) -> DatasetVersionRow:
    """Allocate the next version at `max + 1`, in `draft` (FR-27, ID-2).

    Serialised by an advisory lock per dataset. Without it two concurrent ingestions both
    read `max = 11` and both try `@12`; the unique constraint then fails one of them, which
    is safe but means a long ingestion is thrown away at the last moment. The lock makes
    the second wait and get `@13`.
    """
    dataset = await session.get(DatasetRow, dataset_id)
    if dataset is None or dataset.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND", "Dataset not found", 404, f"No dataset {dataset_id}."
        )

    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)").bindparams(
            ns=_VERSION_LOCK_NAMESPACE, key=(dataset_id.int & 0x7FFF_FFFF) - 0x4000_0000
        )
    )
    previous = (
        await session.execute(
            select(DatasetVersionRow)
            .where(DatasetVersionRow.dataset_id == dataset_id)
            .order_by(DatasetVersionRow.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    row = DatasetVersionRow(
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        version=(previous.version if previous else 0) + 1,
        status=DatasetStatus.DRAFT.value,
        kind=kind.value,
        source_id=source_id,
        derived_from=derived_from,
        # OQ-568 (c): a version names its own provenance — the slug is its dataset's
        # (a version is addressed as `dataset-slug@version`), the creator is the caller,
        # the currency is its dataset's, and the parent is the previous version's row
        # (null on version 1).
        slug=dataset.slug,
        created_by=actor.id,
        currency=dataset.currency,
        schema_version=1,
        parent_id=previous.id if previous else None,
    )
    session.add(row)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset_version.created",
        entity_ref=f"dataset_version:{dataset.slug}@{row.version}",
        after={"version": row.version, "status": DatasetStatus.DRAFT.value, "kind": kind.value},
    )
    return row


async def transition(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
    to_status: DatasetStatus,
    justification: str | None = None,
) -> DatasetVersionRow:
    """Move a version along its lifecycle, refusing what `01` does not allow.

    **`validated` is not reachable here.** It is reachable only through
    `promote_to_validated`, which reads the report. A transition function that could set
    it would be the override `01` §1.3 says does not exist.
    """
    if to_status is DatasetStatus.VALIDATED:
        raise PlatformError(
            "DATASET_VERSION_IMMUTABLE",
            "validated is not a transition",
            409,
            "`01` §1.3: a version becomes validated only through a passing validation "
            "report with every warning acknowledged. Use promote_to_validated.",
        )
    return await _transition(
        session,
        workspace_id=workspace_id,
        actor=actor,
        version_id=version_id,
        to_status=to_status,
        justification=justification,
    )


async def _transition(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
    to_status: DatasetStatus,
    justification: str | None = None,
    extra_after: dict[str, Any] | None = None,
    also_set: dict[str, Any] | None = None,
) -> DatasetVersionRow:
    row = await load_version(session, workspace_id=workspace_id, version_id=version_id)
    current = DatasetStatus(row.status)

    if to_status not in VALID_DATASET_TRANSITIONS[current]:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Invalid dataset version transition",
            409,
            f"A version in {current.value!r} cannot move to {to_status.value!r} (`01` §4.2).",
        )

    # Set the accompanying fields *before* the status, in the same flush. The
    # `validated_names_its_report` constraint is checked per row, not per statement, so
    # writing the status first fails on a row that is only half updated — which is the
    # constraint doing its job and the caller getting the order wrong.
    for field, value in (also_set or {}).items():
        setattr(row, field, value)
    row.status = to_status.value
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action=f"dataset_version.{to_status.value}",
        entity_ref=f"dataset_version:{row.slug}@{row.version}",
        before={"status": current.value},
        after={"status": to_status.value, **(extra_after or {})},
        justification=justification,
    )
    return row


async def promote_to_validated(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
    report_id: UUID,
    report_passed: bool,
    unacknowledged_warnings: int,
) -> DatasetVersionRow:
    """The only way to `validated` (FR-46, `01` §1.3).

    `report_passed` and `unacknowledged_warnings` are passed in rather than read here
    because the report belongs to the validation slice; what this function owns is the
    *rule* — zero fails, zero errors, every warning acknowledged — and the refusal.

    The refusal is the point of the whole module. An actuary who believes a failing rule is
    wrong changes the rule, and that change is reviewed and audited.
    """
    if not report_passed:
        raise PlatformError(
            "VALIDATION_HAS_FAILURES",
            "The validation report did not pass",
            409,
            "`01` §1.3: there is no override, no force-fit and no admin bypass. If a "
            "failing rule is wrong, change the rule — the change is reviewed and audited.",
        )
    if unacknowledged_warnings:
        raise PlatformError(
            "WARN_NOT_ACKNOWLEDGED",
            "Warnings are not acknowledged",
            409,
            f"{unacknowledged_warnings} warning(s) require an explicit, audited "
            "acknowledgement by a Principal before this version can be validated "
            "(FR-46).",
        )

    return await _transition(
        session,
        workspace_id=workspace_id,
        actor=actor,
        version_id=version_id,
        to_status=DatasetStatus.VALIDATED,
        extra_after={"validation_report_id": str(report_id)},
        also_set={"validation_report_id": report_id},
    )


async def begin_validation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
) -> DatasetVersionRow:
    """Mark a version as being validated, if it is not already (`01` §4.2).

    `validating` means *a validation is in flight*, and until now nothing in the platform
    set it except the seed doing so explicitly — which is why a failing run could not
    conclude: `draft → failed` is not a transition, and it should not be. The run has to
    open the state it later closes.

    Idempotent for a version already `validating`: a re-run of the same job must not fail
    on a transition to the state it is already in.
    """
    row = await load_version(session, workspace_id=workspace_id, version_id=version_id)
    if DatasetStatus(row.status) is DatasetStatus.VALIDATING:
        return row
    return await _transition(
        session, workspace_id=workspace_id, actor=actor, version_id=version_id,
        to_status=DatasetStatus.VALIDATING,
    )


async def conclude_failed_validation(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
) -> DatasetVersionRow:
    """Where a version goes when its report does not pass (FR-52, FR-53).

    Two destinations, and which one depends on what the version *was*:

    * A version being validated for the first time goes to **`failed`**. It never earned
      any standing, and `FAILED → VALIDATING` exists so it can be re-validated once the
      data or the rule set is corrected — which is the loop `01` §1.3 describes.
    * A version that was already `validated` and is being re-validated goes back to
      **`draft`**, which is FR-53 exactly: it *was* good, and returning it to `draft`
      says so, while every Model fitted on it is flagged.

    Until this existed nothing set `failed` at all — the enum and the transition map both
    carried it and no code path reached it — so a failing version rested in `validating`,
    which every screen showing a status reads as "still running". Found by exercising the
    exit demo, where version 1 is the deliberate failure the whole criterion is about
    (OQ-562, decided 2026-08-15).
    """
    row = await load_version(session, workspace_id=workspace_id, version_id=version_id)
    was_validated = row.validation_report_id is not None

    if not was_validated:
        return await _transition(
            session, workspace_id=workspace_id, actor=actor, version_id=version_id,
            to_status=DatasetStatus.FAILED,
        )

    # FR-53. The report reference is cleared with the status: left in place it names
    # a *passing* report on a version that has just failed, and the
    # `validated_names_its_report` constraint then stops biting on a forced `UPDATE` back
    # to `validated` — a stale pointer that made a database-level guard decorative.
    return await _transition(
        session, workspace_id=workspace_id, actor=actor, version_id=version_id,
        to_status=DatasetStatus.DRAFT,
        extra_after={"validation_report_id": None},
        also_set={"validation_report_id": None},
    )


async def archive_version(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    version_id: UUID,
    reason: str,
) -> DatasetVersionRow:
    """Soft-delete only (ID-5): nothing is removed from the database."""
    if not reason.strip():
        raise PlatformError(
            "VALIDATION_FAILED", "Archiving requires a reason", 422, "ID-5 / FR-80."
        )
    return await _transition(
        session,
        workspace_id=workspace_id,
        actor=actor,
        version_id=version_id,
        to_status=DatasetStatus.ARCHIVED,
        justification=reason,
        # OQ-568 (c): `archived_at` is set only by archiving (FR-50).
        also_set={"archived_at": datetime.now(UTC)},
    )


async def fittable_or_refuse(
    session: AsyncSession, *, workspace_id: UUID, version_id: UUID
) -> DatasetVersionRow:
    """The check `02` calls before fitting anything (`01` §1.3).

    One function, so there is one place where "may I fit on this?" is answered and one
    place to read when someone asks how the gate works.
    """
    row = await load_version(session, workspace_id=workspace_id, version_id=version_id)
    if DatasetStatus(row.status) is not DatasetStatus.VALIDATED:
        raise PlatformError(
            "DATASET_NOT_VALIDATED",
            "Dataset version is not validated",
            409,
            f"This version has status {row.status!r}; fitting requires 'validated' "
            "(`01` §1.3). There is no override.",
        )
    return row


async def load_version(
    session: AsyncSession, *, workspace_id: UUID, version_id: UUID
) -> DatasetVersionRow:
    """A version, or a `404` naming it — **without** `01` §1.3's validated gate.

    Public since 2026-08-18 (WK-661, backtests), which needs to answer a question *before* the
    gate: a request to backtest the model's own holdout must be refused as "that is the data
    it learned on", not as "that version is not validated". A split's parts are derived
    versions and stay `draft`, so the gate answers first — and its answer invites the caller
    to validate the holdout, after which the request would be allowed. The order of two
    correct refusals is load-bearing.

    Every other caller wants `fittable_or_refuse`, which is this plus the gate.
    """
    row = await session.get(DatasetVersionRow, version_id, with_for_update=True)
    if row is None or row.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND", "Dataset version not found", 404, f"No version {version_id}."
        )
    return row


async def read_version(
    session: AsyncSession, *, workspace_id: UUID, version_id: UUID
) -> DatasetVersionRow:
    """A version, or a `404` naming it, **without** `load_version`'s row lock.

    For a read that changes nothing: `load_version` takes `FOR UPDATE` because its callers
    transition the version, and `RL-1361` item 7 says a read may drop the lock. The scope
    check is the same, so another workspace's version answers as a missing one.
    """
    row = await session.get(DatasetVersionRow, version_id)
    if row is None or row.workspace_id != workspace_id:
        raise PlatformError(
            "NOT_FOUND", "Dataset version not found", 404, f"No version {version_id}."
        )
    return row


async def resolve_artifact_ref(
    session: AsyncSession, *, workspace_id: UUID, artifact_ref: ArtifactRef
) -> bool:
    """`dataset_version:<slug>@<version>` → does that version exist? (`06` FR-386.)

    `False`, having done nothing, for a reference that is not this module's — the contract
    `api/approvals.py`'s fan-out is built on.

    The only one of the six that needs a join: the slug in the reference is the **dataset's**
    (`uq_datasets_workspace_slug`) and the version is the snapshot's
    (`uq_dataset_versions_dataset_version`), so neither table holds the whole key on its own.
    Together they do, and `load_version`'s by-id lookup cannot be reused for it.

    **Status is consulted, since 2026-09-28** (`06` FR-351's clause of that day, the approval
    status bypass): a dataset version's lifecycle has no `review` state, and its reviewable
    state is `validated`, so only a validated version resolves. This used to say that a
    submission's "whole purpose might be to get the version validated"; validation is `01`'s
    own gate, and an approval is a sign-off on a version that has already passed it.
    """
    if artifact_ref.type != "dataset_version":
        return False
    found = (
        await session.execute(
            select(DatasetVersionRow.status)
            .join(DatasetRow, DatasetRow.id == DatasetVersionRow.dataset_id)
            .where(
                DatasetVersionRow.workspace_id == workspace_id,
                DatasetRow.slug == artifact_ref.slug,
                DatasetVersionRow.version == artifact_ref.version,
            )
        )
    ).scalar_one_or_none()
    if found is None:
        raise PlatformError(
            "NOT_FOUND",
            "Dataset version not found",
            404,
            f"{artifact_ref} resolves to no dataset version in this workspace.",
        )
    approvals.require_in_review(artifact_ref, found, reviewable="validated")
    return True


async def derive_version(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    parent_version_id: UUID,
    operation: str,
    params: dict[str, Any],
) -> DatasetVersionRow:
    """Create a Derived Dataset Version from a declared operation (FR-73, FR-74).

    A derived version **inherits nothing about its validity**. FR-74 is explicit that
    it must be validated in its own right: a stratified sample of a validated dataset can
    break rules the parent passed — an exposure band with two claims in the sample and two
    thousand in the parent fails a plausibility rule the parent never came near.

    It inherits nothing about its **rows** either, and only `split` can currently produce
    its own (FR-77). The rest are refused here — FR-78, the decided half of
    OQ-563 — because a version recording an operation nobody performed is a derivation
    that cannot be reproduced or defended, and it fails silently: the numbers look right.
    """
    if operation not in DERIVED_OPERATIONS:
        raise PlatformError(
            "VALIDATION_FAILED",
            "Unknown derivation operation",
            422,
            f"{operation!r} is not one of {sorted(DERIVED_OPERATIONS)} (FR-73). "
            "A derivation the platform cannot describe is one it cannot reproduce.",
        )
    if operation in UNMATERIALISED_OPERATIONS:
        raise PlatformError(
            "DERIVATION_NOT_MATERIALISED",
            "This derivation is not built yet",
            501,
            f"{operation!r} is declared by FR-73 but the platform cannot yet produce "
            "its rows, so it is refused rather than returning a version that claims the "
            "operation and holds the parent's data unchanged (FR-78, OQ-563). "
            "`split` is materialised (FR-77).",
        )
    if operation in _SEEDED_OPERATIONS and "seed" not in params:
        raise PlatformError(
            "VALIDATION_FAILED",
            "This derivation needs a seed",
            422,
            f"{operation!r} is stochastic; without a recorded seed the version cannot be "
            "reproduced, and FR-11 requires identical inputs to give identical outputs.",
        )

    parent = await load_version(session, workspace_id=workspace_id, version_id= parent_version_id)
    child = await new_version(
        session,
        workspace_id=workspace_id,
        actor=actor,
        dataset_id=parent.dataset_id,
        kind=DatasetKind.DERIVED,
        derived_from={
            "parent_version_id": str(parent_version_id),
            "operation": operation,
            "params": params,
        },
    )
    # Inherited from the parent (FR-74) — schema and rule set, never validity. The
    # rows are the caller's to materialise: `split` replaces this wholesale (FR-77),
    # and every other operation was refused above (FR-78).
    child.tables = parent.tables
    # The child is a second owner of every blob it just named, and no `put` took its reference
    # (FR-420, #1504 D1): without one, correcting the child's schema releases the parent's only
    # reference and the collector can delete a blob the parent still reads.
    for table in child.tables:
        await blobs.retain(session, table["blob"]["sha256"])
    await session.flush()
    return child


#: FR-73's declared operations. Anything else is refused: a derivation the platform
#: cannot describe is one it cannot reproduce, and a derived dataset nobody can rebuild is
#: a dataset whose model cannot be defended.
DERIVED_OPERATIONS: frozenset[str] = frozenset(
    {"sample", "split", "filter", "join", "aggregate"}
)

#: The stochastic ones. FR-11 requires a seed on anything that could vary.
_SEEDED_OPERATIONS: frozenset[str] = frozenset({"sample", "split"})

#: Declared, but unable to produce their own rows — refused until they can (FR-78,
#: OQ-563 decided 2026-08-17). Derived by subtraction from `DERIVED_OPERATIONS` rather
#: than listed, so materialising one is a single edit in one place and cannot leave a
#: refusal behind for an operation that now works.
UNMATERIALISED_OPERATIONS: frozenset[str] = DERIVED_OPERATIONS - {"split"}


async def lineage_of(
    session: AsyncSession, *, workspace_id: UUID, version_id: UUID
) -> DatasetLineage:
    """What this was built from, and what was built from it (FR-75).

    Both directions, because they answer different questions. "What was this built from?"
    defends a model; "what depends on this?" is what someone asks before archiving a
    version, and getting it wrong means discovering the dependency when a rating version
    stops resolving.

    Returns the `01` §4.9 shape with the arms this service owns populated — `built_from`
    and `derived_versions`. The `models` arm is the modelling module's and is filled by
    the router, where the modules meet (DEP-1); `rating_versions` and
    `monitoring_baselines` are WK-669's and WK-687's and stay empty. A version with no parent
    has `built_from: null` in every direction (§4.9's invariants).
    """
    row = await load_version(session, workspace_id=workspace_id, version_id=version_id)

    children = (
        await session.execute(
            select(DatasetVersionRow).where(
                DatasetVersionRow.workspace_id == workspace_id,
                DatasetVersionRow.derived_from["parent_version_id"].astext
                == str(version_id),
            )
        )
    ).scalars().all()

    built_from: LineageBuiltFrom | None = None
    parent_id = (row.derived_from or {}).get("parent_version_id")
    if parent_id is not None:
        built_from = LineageBuiltFrom(
            parent_version_id=parent_id,
            operation=_recorded_operation(row.derived_from),
            parameters=(row.derived_from or {}).get("params") or {},
        )
    return DatasetLineage(
        version_id=version_id,
        built_from=built_from,
        depends_on_this=LineageDependsOn(
            derived_versions=[
                LineageDerivedVersion(
                    version_id=c.id,
                    version=c.version,
                    operation=_recorded_operation(c.derived_from),
                )
                for c in children
            ]
        ),
    )


def _recorded_operation(derived_from: dict[str, Any] | None) -> str:
    """The operation that built the version — every `derived_from` write records it."""
    operation = (derived_from or {}).get("operation")
    assert isinstance(operation, str)
    return operation


async def purge_subject(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    dataset_id: UUID,
    subject_token: str,
    reason: str,
) -> SubjectPurgeRow:
    """GDPR erasure of one pseudonymous subject across a Dataset's versions (FR-81).

    Admin-only and audited. The purge is *recorded* even though the data is gone —
    especially because it is: an erasure with no record is indistinguishable from data that
    was never there, and a regulator asking "did you action this request?" needs an answer
    that is not a shrug.

    Erasure works on the pseudonymous token rather than an identifier, because FR-39
    means the platform never held the identity. The requester maps subject to token; the
    platform erases the token.
    """
    await rbac.require_permission(
        session,
        workspace_id=workspace_id,
        principal=actor,
        permission=Permission.ADMIN_MANAGE_SETTINGS,
    )
    if not reason.strip():
        raise PlatformError(
            "VALIDATION_FAILED",
            "A purge requires a reason",
            422,
            "FR-81: the erasure is audited, and an unexplained purge is a deletion "
            "nobody can account for.",
        )

    # The audit event names the Dataset by its `ArtifactRef` (FR-369): its slug, never its id.
    dataset_slug = await session.scalar(
        select(DatasetRow.slug).where(
            DatasetRow.id == dataset_id, DatasetRow.workspace_id == workspace_id
        )
    )
    if dataset_slug is None:
        raise PlatformError(
            "NOT_FOUND", "Dataset not found", 404, f"No dataset {dataset_id} in this workspace."
        )

    versions = (
        await session.execute(
            select(DatasetVersionRow).where(
                DatasetVersionRow.workspace_id == workspace_id,
                DatasetVersionRow.dataset_id == dataset_id,
            )
            .order_by(DatasetVersionRow.version)
        )
    ).scalars().all()

    record = SubjectPurgeRow(
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        subject_token=subject_token,
        requested_by=actor.id,
        reason=reason,
        versions_affected=len(versions),
    )
    session.add(record)
    await session.flush()

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset.subject_purged",
        entity_ref=f"dataset:{dataset_slug}@1",
        before={"versions": [{"id": str(v.id), "status": v.status} for v in versions]},
        after={"subject_token": subject_token, "versions_affected": len(versions)},
        justification=reason,
    )
    return record


async def record_split(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    parent_version_id: UUID,
    name: str,
    method: str,
    seed: int,
    parts: dict[str, UUID],
    params: dict[str, Any] | None = None,
) -> DatasetSplitRow:
    """Record a named split on the parent version (FR-76).

    On the parent so that "trained on the same split" is a single reference both models
    cite, rather than two derivations that were *believed* to match. Recorded on the parts
    instead, the claim becomes unverifiable the moment either part is rebuilt.
    """
    parent = await load_version(session, workspace_id=workspace_id, version_id= parent_version_id)
    if len(parts) < 2:
        raise PlatformError(
            "VALIDATION_FAILED",
            "A split needs at least two parts",
            422,
            "A one-part split is a filter; recording it as a split would let a model claim "
            "a holdout it never had.",
        )

    row = DatasetSplitRow(
        workspace_id=workspace_id,
        parent_version_id=parent_version_id,
        name=name,
        method=method,
        seed=seed,
        params=params or {},
        parts={part: str(version_id) for part, version_id in parts.items()},
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        raise PlatformError(
            "VALIDATION_FAILED",
            "A split with this name already exists on the version",
            409,
            f"{name!r} is already recorded on this version. Reusing the name for different "
            "parts would make two models citing it incomparable.",
        ) from None

    await audit.record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=JobSource.API,
        action="dataset_version.split_recorded",
        entity_ref=f"dataset_version:{parent.slug}@{parent.version}",
        after={"name": name, "method": method, "seed": seed, "parts": list(parts)},
    )
    return row

def to_split(row: DatasetSplitRow) -> DatasetSplit:
    """The stored split as its artifact shape (FR-76)."""
    return DatasetSplit(
        id=row.id,
        parent_version_id=row.parent_version_id,
        name=row.name,
        method=row.method,
        seed=row.seed,
        params=row.params,
        parts={name: UUID(str(v)) for name, v in row.parts.items()},
        created_at=row.created_at,
    )


async def list_splits(
    session: AsyncSession, *, workspace_id: UUID, parent_version_id: UUID
) -> list[DatasetSplitRow]:
    """Every split recorded on one version, newest first."""
    return list(
        (
            await session.execute(
                select(DatasetSplitRow)
                .where(
                    DatasetSplitRow.workspace_id == workspace_id,
                    DatasetSplitRow.parent_version_id == parent_version_id,
                )
                .order_by(DatasetSplitRow.created_at.desc())
            )
        ).scalars()
    )
