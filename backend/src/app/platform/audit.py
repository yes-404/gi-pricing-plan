"""The audit sink — cross-cutting, and it lands before the governance module (DEP-537).

> **`06` R2** — Every governed transition writes its event in the same database
> transaction as the change. If the audit write fails, the change fails.

The whole design follows from taking that literally. `record()` takes the caller's
`AsyncSession` rather than opening its own; there is no `commit()` here, and no
`try/except` around the insert. A swallowed audit failure would leave a change with no
record, which is the one outcome the requirement forbids.

Chain integrity (FR-372) needs the previous event's hash, so appends are serialised per
workspace by a transaction-scoped advisory lock. Per *workspace*, not globally: two
workspaces have independent chains and must not queue behind each other.
"""

from __future__ import annotations

import base64
import hashlib
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final, Literal
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEventRow, WorkspaceRow
from app.errors import PlatformError
from app.observability.logging import get_logger
from app.observability.trace import current_trace_id
from model_schema import (
    AnchorStatement,
    ArtifactHistory,
    ArtifactHistoryEntry,
    ArtifactRef,
    AuditAnchor,
    AuditEvent,
    AuditEventCore,
    FieldChange,
    JobSource,
    Principal,
    StatusTransition,
    anchor_statement_bytes,
    compute_event_hash,
    new_uuid7,
)
from model_schema.audit import HASH_PREFIX

__all__ = [
    "ANCHORED_ACTION",
    "BREAKS_LISTED",
    "READINGS_PER_ROW",
    "RETURNED_LEGACY_ACTIONS",
    "ChainBreak",
    "ChainBrokenError",
    "ChainScan",
    "VerifiedSpan",
    "anchor",
    "artifact_history",
    "current_action_of",
    "field_diff",
    "lock_workspace",
    "record",
    "verify_chain",
    "verify_range",
    "verify_scan",
    "workspace_entity_ref",
]

#: C1 (#1783): a return from review is `<type>.returned`. Before it, these four types wrote
#: the forward state's name for the return too, so one name meant two transitions. Stored
#: rows keep that spelling (FR-370); this maps each new name to the legacy one, which a
#: query tells apart by `before.status == "review"`.
RETURNED_LEGACY_ACTIONS: Final = {
    "model.returned": "model.fitted",
    "custom_objective.returned": "custom_objective.certified",
    "custom_metric.returned": "custom_metric.certified",
    "peril_structure.returned": "peril_structure.reconciled",
}

_log = get_logger("app.platform.audit")

#: The checkpoint event FR-373 (3) appends: the chain's own record of an anchor.
ANCHORED_ACTION: Final = "audit.anchored"

# Namespace for pg_advisory_xact_lock, so the audit chain lock cannot collide with any
# other advisory lock the platform takes later.
_LOCK_NAMESPACE = 0x4749_5041  # "GIPA"


class ChainBrokenError(Exception):
    """The stored chain does not verify. Carries the first event that failed."""

    def __init__(
        self,
        event_id: UUID,
        sequence: int,
        reason: str,
        *,
        first_sequence: int = 1,
        checked: int = 0,
    ) -> None:
        super().__init__(f"audit chain broken at sequence {sequence} ({event_id}): {reason}")
        self.event_id = event_id
        self.sequence = sequence
        self.reason = reason
        #: Where the failed check began, and how many events it verified before the break.
        self.first_sequence = first_sequence
        self.checked = checked


#: `06` §4.5, dated 2026-12-14: a float of this magnitude or more that is integral is written
#: as the int, because JSONB stores it with no fractional part and hands it back as an int. Below
#: it, a float's JSON form keeps its point and reads back as the same float.
STORED_AS_INT_FROM: Final = 1e16


def _not_representable(path: str) -> PlatformError:
    """The refusal of a value the audit record cannot store, naming where it is, never what."""
    return PlatformError(
        "AUDIT_VALUE_NOT_REPRESENTABLE",
        "Audit value not representable",
        422,
        f"The audit record cannot store the value at `{path}` as JSON; nothing was written.",
        location={"field": path},
    )


def _normalise(value: Any, path: str) -> Any:
    """`value` as the store will hand it back, or the refusal of what it cannot hold (`06` §4.5).

    `-0.0` becomes `0.0`; an integral float of `STORED_AS_INT_FROM` or more becomes the int; a
    non-finite float, and any value that is not JSON (a `Decimal`, a date), is refused. Dicts and
    lists are walked at any depth and copied, so the caller's object is never changed.
    """
    if value is None or isinstance(value, bool | str | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise _not_representable(path)
        if value == 0.0:
            return 0.0
        if abs(value) >= STORED_AS_INT_FROM and value.is_integer():
            return int(value)
        return value
    if isinstance(value, dict):
        return {key: _normalise(item, f"{path}.{key}") for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_normalise(item, f"{path}[{index}]") for index, item in enumerate(value)]
    raise _not_representable(path)


async def record(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    actor: Principal,
    source: JobSource,
    action: str,
    entity_ref: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    justification: str | None = None,
    job_id: UUID | None = None,
) -> AuditEvent:
    """Append one event to the workspace's chain, inside the caller's transaction.

    Deliberately not `async with session.begin()`: this must join the transaction that is
    already open, not start a nested one. If the caller has no transaction, that is a bug
    in the caller — the event would commit independently of the change it describes.
    """
    if not session.in_transaction():
        raise RuntimeError(
            "audit.record() requires an open transaction. `06` R2 makes the audit write "
            "share the caller's transaction — writing it in its own would leave the "
            "record and the change able to disagree. Use Database.unit_of_work()."
        )
    # Before the lock and before the hash (`06` §4.5): the values hashed are the values stored,
    # in the form the store hands back, so the event verifies after it is read.
    before = None if before is None else _normalise(before, "before")
    after = None if after is None else _normalise(after, "after")

    await _lock_workspace(session, workspace_id)

    head = (
        await session.execute(
            select(AuditEventRow.event_hash, AuditEventRow.sequence)
            .where(AuditEventRow.workspace_id == workspace_id)
            .order_by(AuditEventRow.sequence.desc())
            .limit(1)
        )
    ).first()
    prev_hash = head[0] if head else None
    sequence = (head[1] + 1) if head else 1

    event_id = new_uuid7()
    at = (await session.execute(select(func.now()))).scalar_one()

    # Hash the model, never a hand-built dict of "the same" fields. Two serialisations
    # drift — they differed on datetime format the first time this was written, producing
    # a chain that verified against itself and failed against the exported record.
    core = AuditEventCore(
        id=event_id,
        workspace_id=workspace_id,
        at=at,
        actor=actor,
        source=source,
        action=action,
        entity_ref=entity_ref,
        before=before,
        after=after,
        justification=justification,
        trace_id=current_trace_id(),
        job_id=job_id,
    )
    event_hash = compute_event_hash(core, prev_event_hash=prev_hash)

    session.add(
        AuditEventRow(
            id=event_id,
            workspace_id=workspace_id,
            at=at,
            actor=actor.model_dump(mode="json"),
            source=source,
            action=action,
            entity_ref=entity_ref,
            before=before,
            after=after,
            justification=justification,
            trace_id=current_trace_id(),
            job_id=job_id,
            prev_event_hash=prev_hash,
            event_hash=event_hash,
            sequence=sequence,
        )
    )
    # Flush, not commit: a constraint violation must surface here — inside the caller's
    # transaction, where it still fails the change — rather than at commit time where the
    # caller has already returned success.
    await session.flush()

    return AuditEvent(
        **core.model_dump(), prev_event_hash=prev_hash, event_hash=event_hash
    )


async def _lock_workspace(session: AsyncSession, workspace_id: UUID) -> None:
    """Serialise appends for this workspace only.

    Transaction-scoped, so it releases on commit or rollback without an explicit unlock — an
    unlock that a failure path could skip would deadlock every later write to the workspace.
    Re-entrant within one transaction, so `anchor()` takes it before `record()` does.
    """
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :key)").bindparams(
            ns=_LOCK_NAMESPACE, key=_workspace_lock_key(workspace_id)
        )
    )


async def lock_workspace(session: AsyncSession, workspace_id: UUID) -> None:
    """Take the workspace's audit lock now, in the caller's transaction (#1504 slice 3b-1).

    The lock `record()` takes before it assigns a sequence number, taken early by a caller that
    must hold it before it reads or writes anything else in the same transaction. **Re-entrant
    within the transaction**: a later `record()` (or `anchor()`) in the same transaction takes it
    again without waiting. Transaction-scoped: released on commit or rollback. It waits as long as
    the session's `lock_timeout` allows (the caller sets it first, if it wants a bound), and the
    wait ends with the driver's lock-not-available error, never a hang when a bound is set.
    """
    await _lock_workspace(session, workspace_id)


def _workspace_lock_key(workspace_id: UUID) -> int:
    """Map a workspace to a signed 32-bit advisory-lock key.

    A collision costs contention between two workspaces, never correctness — the lock only
    serialises appends, and the sequence uniqueness constraint is the real guard.
    """
    return (workspace_id.int & 0x7FFF_FFFF) - 0x4000_0000


@dataclass(frozen=True)
class VerifiedSpan:
    """What `verify_range` checked: the contiguous sequence span, and how many events.

    `first_sequence` and `last_sequence` are `None` when the span holds no event.
    """

    first_sequence: int | None
    last_sequence: int | None
    events_checked: int
    whole_chain: bool


async def verify_chain(session: AsyncSession, workspace_id: UUID) -> int:
    """Recompute every hash in a workspace's whole chain (FR-372). Returns the count checked.

    Raises `ChainBrokenError` at the first event whose stored hash disagrees with its content,
    or whose `prev_event_hash` does not match its predecessor. Both matter: the first
    detects an edited row, the second a removed one.
    """
    return (await verify_range(session, workspace_id)).events_checked


async def _resolve_span(
    session: AsyncSession, workspace_id: UUID, from_: datetime | None, to: datetime | None
) -> tuple[int, int] | None:
    """The contiguous sequence span a time range selects (#1497 Q6 (a)), or `None` if empty.

    From the first sequence with `at >= from_` to the last with `at <= to`. `at` is the
    transaction's start time while `sequence` is assigned under the lock, so `at` is not
    monotonic in `sequence`: the span is closed over sequence, not over the events whose `at`
    happens to fall in range, because a chain can only be checked over contiguous links.
    """
    first_where = [AuditEventRow.workspace_id == workspace_id]
    last_where = [AuditEventRow.workspace_id == workspace_id]
    if from_ is not None:
        first_where.append(AuditEventRow.at >= from_)
    if to is not None:
        last_where.append(AuditEventRow.at <= to)
    first = (
        await session.execute(select(func.min(AuditEventRow.sequence)).where(*first_where))
    ).scalar()
    last = (
        await session.execute(select(func.max(AuditEventRow.sequence)).where(*last_where))
    ).scalar()
    if first is None or last is None or first > last:
        return None
    return first, last


async def verify_range(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    from_: datetime | None = None,
    to: datetime | None = None,
) -> VerifiedSpan:
    """`verify_chain` over the whole chain, or over the span `from_`/`to` select (FR-372).

    With neither bound this is the whole chain, and that is NFR-521's proof. With a range it
    checks every hash and link inside the span, and the first event's `prev_event_hash`
    against its predecessor's stored hash. **The predecessor itself is not verified**: the
    result's `first_sequence` says where the check began.

    Rows are streamed (`yield_per`), so a chain of seven years is never held in memory.
    """
    whole = from_ is None and to is None
    first_sequence = 1
    last_sequence: int | None = None
    expected_prev: str | None = None
    if not whole:
        span = await _resolve_span(session, workspace_id, from_, to)
        if span is None:
            return VerifiedSpan(None, None, 0, whole_chain=False)
        first_sequence, last_sequence = span
        if first_sequence > 1:
            expected_prev = (
                await session.execute(
                    select(AuditEventRow.event_hash).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.sequence == first_sequence - 1,
                    )
                )
            ).scalar()

    query = select(AuditEventRow).where(
        AuditEventRow.workspace_id == workspace_id,
        AuditEventRow.sequence >= first_sequence,
    )
    if last_sequence is not None:
        query = query.where(AuditEventRow.sequence <= last_sequence)
    rows = await session.stream_scalars(
        query.order_by(AuditEventRow.sequence), execution_options={"yield_per": 1000}
    )

    expected_sequence = first_sequence
    checked = 0
    last_checked: int | None = None
    async for row in rows:
        if row.sequence != expected_sequence:
            raise ChainBrokenError(
                row.id,
                row.sequence,
                f"expected sequence {expected_sequence}",
                first_sequence=first_sequence,
                checked=checked,
            )
        if row.prev_event_hash != expected_prev:
            raise ChainBrokenError(
                row.id,
                row.sequence,
                "prev_event_hash does not match predecessor",
                first_sequence=first_sequence,
                checked=checked,
            )

        core = AuditEventCore(
            id=row.id,
            workspace_id=row.workspace_id,
            at=row.at,
            actor=Principal.model_validate(row.actor),
            source=row.source,
            action=row.action,
            entity_ref=row.entity_ref,
            before=row.before,
            after=row.after,
            justification=row.justification,
            trace_id=row.trace_id,
            job_id=row.job_id,
        )
        if compute_event_hash(core, prev_event_hash=row.prev_event_hash) != row.event_hash:
            raise ChainBrokenError(
                row.id,
                row.sequence,
                "content does not match stored hash",
                first_sequence=first_sequence,
                checked=checked,
            )

        expected_prev = row.event_hash
        last_checked = row.sequence
        expected_sequence += 1
        checked += 1
    return VerifiedSpan(
        first_sequence=first_sequence if checked else None,
        last_sequence=last_checked,
        events_checked=checked,
        whole_chain=whole,
    )


#: `06` FR-372, dated 2026-12-14: a verification report lists at most this many breaks, with
#: their count and a flag saying the list was cut.
BREAKS_LISTED: Final = 1000
#: The readings of a row's stored numbers tried when classing a break. A row with more
#: readings than this is tried in one reading only (every number read the float way), then
#: classed `content`: no verification runs a search that grows with what a row holds.
READINGS_PER_ROW: Final = 1024

BreakKind = Literal["number_form", "content"]


@dataclass(frozen=True)
class ChainBreak:
    """One row that did not verify, and its class (FR-372)."""

    sequence: int
    event_id: UUID
    reason: str
    kind: BreakKind


@dataclass(frozen=True)
class ChainScan:
    """A whole scan of a span: `span` and `first` as `verify_range` would have answered them
    (the span verified before the first break, and that break), and every break in order."""

    span: VerifiedSpan
    breaks: list[ChainBreak]
    break_count: int

    @property
    def first(self) -> ChainBreak | None:
        return self.breaks[0] if self.breaks else None


_Path = tuple[str | int, ...]


def _candidates(value: Any, path: _Path) -> list[_Path]:
    """Where a stored number may have been written in another form: an int of
    `STORED_AS_INT_FROM` or more that is a float's shortest decimal form (`repr`, which is what
    `json.dumps` wrote and the store kept as that int) and a `0.0` (written as `-0.0`). Any other
    int was never written as a float, so it is no candidate."""
    if isinstance(value, bool):
        return []
    if isinstance(value, int):
        in_range = STORED_AS_INT_FROM <= abs(value) <= 1.7976931348623157e308
        return [path] if in_range and int(Decimal(repr(float(value)))) == value else []
    if isinstance(value, float):
        return [path] if value == 0.0 else []
    if isinstance(value, dict):
        return [p for key, item in value.items() for p in _candidates(item, (*path, key))]
    if isinstance(value, list):
        return [p for index, item in enumerate(value) for p in _candidates(item, (*path, index))]
    return []


def _read_back(value: Any, path: _Path, converted: frozenset[_Path]) -> Any:
    """`value` with each number at a `converted` path read in its pre-2026-12-14 form."""
    if path in converted:
        return -0.0 if isinstance(value, float) else float(value)
    if isinstance(value, dict):
        return {key: _read_back(item, (*path, key), converted) for key, item in value.items()}
    if isinstance(value, list):
        return [_read_back(item, (*path, index), converted) for index, item in enumerate(value)]
    return value


def _readings(paths: list[_Path]) -> list[frozenset[_Path]]:
    """Every reading to try, all-converted first; only that one beyond `READINGS_PER_ROW`."""
    if not paths:
        return []
    every = frozenset(paths)
    if 2 ** len(paths) > READINGS_PER_ROW:
        return [every]
    readings = [every]
    for mask in range(1, 2 ** len(paths) - 1):
        readings.append(frozenset(p for bit, p in enumerate(paths) if mask >> bit & 1))
    return readings


def _core_of(row: AuditEventRow, before: Any, after: Any) -> AuditEventCore:
    return AuditEventCore(
        id=row.id,
        workspace_id=row.workspace_id,
        at=row.at,
        actor=Principal.model_validate(row.actor),
        source=row.source,
        action=row.action,
        entity_ref=row.entity_ref,
        before=before,
        after=after,
        justification=row.justification,
        trace_id=row.trace_id,
        job_id=row.job_id,
    )


def _break_kind(row: AuditEventRow) -> BreakKind:
    """`number_form` when the row's hash matches some reading of its stored numbers in the form
    they were written before 2026-12-14; otherwise `content`. Either is a failure."""
    paths = _candidates(row.before, ("before",)) + _candidates(row.after, ("after",))
    for converted in _readings(paths):
        try:
            core = _core_of(
                row,
                _read_back(row.before, ("before",), converted),
                _read_back(row.after, ("after",), converted),
            )
        except (ValueError, TypeError):
            continue
        if compute_event_hash(core, prev_event_hash=row.prev_event_hash) == row.event_hash:
            return "number_form"
    return "content"


async def verify_scan(
    session: AsyncSession,
    workspace_id: UUID,
    *,
    from_: datetime | None = None,
    to: datetime | None = None,
) -> ChainScan:
    """`verify_range` that does not stop: every row of the span is judged on its own (FR-372).

    After a broken row the scan carries on from that row's STORED hash and sequence, so a row
    after a break verifies or breaks by its own content and link. Each break is classed
    (`_break_kind`); every break is a failure, and nothing is re-hashed or rewritten. `span` is
    what `verify_range` would have reported, so a caller that stops at the first break reads the
    same numbers. Rows are streamed, and at most `BREAKS_LISTED` breaks are kept.
    """
    whole = from_ is None and to is None
    first_sequence = 1
    last_sequence: int | None = None
    expected_prev: str | None = None
    if not whole:
        bounds = await _resolve_span(session, workspace_id, from_, to)
        if bounds is None:
            return ChainScan(VerifiedSpan(None, None, 0, whole_chain=False), [], 0)
        first_sequence, last_sequence = bounds
        if first_sequence > 1:
            expected_prev = (
                await session.execute(
                    select(AuditEventRow.event_hash).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.sequence == first_sequence - 1,
                    )
                )
            ).scalar()

    query = select(AuditEventRow).where(
        AuditEventRow.workspace_id == workspace_id,
        AuditEventRow.sequence >= first_sequence,
    )
    if last_sequence is not None:
        query = query.where(AuditEventRow.sequence <= last_sequence)
    rows = await session.stream_scalars(
        query.order_by(AuditEventRow.sequence), execution_options={"yield_per": 1000}
    )

    expected_sequence = first_sequence
    breaks: list[ChainBreak] = []
    break_count = 0
    checked = 0  # events verified before the first break, as `verify_range` counts them
    last_checked: int | None = None
    async for row in rows:
        problem: ChainBreak | None = None
        if row.sequence != expected_sequence:
            problem = ChainBreak(
                row.sequence, row.id, f"expected sequence {expected_sequence}", "content"
            )
        elif row.prev_event_hash != expected_prev:
            problem = ChainBreak(
                row.sequence, row.id, "prev_event_hash does not match predecessor", "content"
            )
        else:
            try:
                core = _core_of(row, row.before, row.after)
            except (ValueError, TypeError):  # a stored row the models refuse is a break, not a 500
                problem = ChainBreak(
                    row.sequence, row.id, "stored row does not validate", "content"
                )
            else:
                if compute_event_hash(core, prev_event_hash=row.prev_event_hash) != row.event_hash:
                    # Only a listed break is classed: the search is bounded per row, and the
                    # rows it runs on are bounded by `BREAKS_LISTED`.
                    listed = len(breaks) < BREAKS_LISTED
                    problem = ChainBreak(
                        row.sequence,
                        row.id,
                        "content does not match stored hash",
                        _break_kind(row) if listed else "content",
                    )
        if problem is not None:
            break_count += 1
            if len(breaks) < BREAKS_LISTED:
                breaks.append(problem)
        elif break_count == 0:
            checked += 1
            last_checked = row.sequence
        expected_prev = row.event_hash
        expected_sequence = row.sequence + 1

    span = VerifiedSpan(
        first_sequence=first_sequence if (checked or break_count) else None,
        last_sequence=last_checked,
        events_checked=checked,
        whole_chain=whole,
    )
    return ChainScan(span, breaks, break_count)


async def anchor(
    session: AsyncSession,
    *,
    workspace_id: UUID,
    key: Ed25519PrivateKey,
    actor: Principal,
    source: JobSource,
) -> AuditAnchor:
    """Sign the workspace's chain head and append the `audit.anchored` checkpoint (FR-373).

    Verify `1..N` **without** the workspace lock (rows up to N cannot change through the
    application, FR-370, and a whole-chain verify under the lock would block every write),
    then take the lock, re-read that row N's hash is the one that was verified, and sign N
    and append under it. It never signs a later head than the one it verified. A chain that
    does not verify raises `ChainBrokenError`, signs nothing and appends nothing: appending to
    a broken chain is not evidence of anything, so the refusal is logged (the sequence only,
    never the key) and the caller gets the 409.
    """
    head = (
        await session.execute(
            select(AuditEventRow.sequence, AuditEventRow.id, AuditEventRow.event_hash)
            .where(AuditEventRow.workspace_id == workspace_id)
            .order_by(AuditEventRow.sequence.desc())
            .limit(1)
        )
    ).first()
    try:
        await verify_range(session, workspace_id)
        head_sequence, head_hash = (head[0], head[2]) if head else (0, None)
        await _lock_workspace(session, workspace_id)
        if head is not None:
            current = (
                await session.execute(
                    select(AuditEventRow.event_hash).where(
                        AuditEventRow.workspace_id == workspace_id,
                        AuditEventRow.sequence == head_sequence,
                    )
                )
            ).scalar()
            if current != head_hash:
                raise ChainBrokenError(
                    head[1], head_sequence, "head event changed after it was verified"
                )
    except ChainBrokenError as exc:
        _log.error(
            "audit anchor refused: the chain does not verify",
            extra={"workspace_id": str(workspace_id), "sequence": exc.sequence},
        )
        raise

    slug = (
        await session.execute(select(WorkspaceRow.slug).where(WorkspaceRow.id == workspace_id))
    ).scalar_one()
    previous_key_id = (
        await session.execute(
            select(AuditEventRow.after["statement"]["key_id"].astext)
            .where(
                AuditEventRow.workspace_id == workspace_id,
                AuditEventRow.action == ANCHORED_ACTION,
            )
            .order_by(AuditEventRow.sequence.desc())
            .limit(1)
        )
    ).scalar()
    raw_public = key.public_key().public_bytes_raw()
    statement = AnchorStatement(
        workspace_id=workspace_id,
        head_sequence=head_sequence,
        head_event_hash=head_hash,
        anchored_at=(await session.execute(select(func.now()))).scalar_one().astimezone(UTC),
        key_id=f"{HASH_PREFIX}{hashlib.sha256(raw_public).hexdigest()}",
        previous_key_id=previous_key_id,
    )
    anchored = AuditAnchor(
        statement=statement,
        public_key=base64.b64encode(raw_public).decode("ascii"),
        signature=base64.b64encode(key.sign(anchor_statement_bytes(statement))).decode("ascii"),
    )
    await record(
        session,
        workspace_id=workspace_id,
        actor=actor,
        source=source,
        action=ANCHORED_ACTION,
        entity_ref=workspace_entity_ref(slug),
        after=anchored.model_dump(mode="json"),
    )
    return anchored


def workspace_entity_ref(slug: str) -> str:
    """The `entity_ref` of an event about a workspace: `workspace:<slug>@1` (FR-369).

    FR-369 names `{type}:{slug}@{version}`, and #1497 decided `@1` for an artifact that has no
    version. Every writer of a workspace event uses this, so an export that parses the column
    meets one spelling of one workspace: the switch (`workspace_switch`) and the anchor.
    `workspace` is not in `ARTIFACT_TYPES`, so the string does not parse as an `ArtifactRef`
    (`OQ-653`); that is the column's normal condition, not a reason for a second form.
    """
    return f"workspace:{slug}@1"


def _flatten(value: dict[str, Any] | None, prefix: str = "") -> dict[str, Any]:
    """`{"a": {"b": 1}}` as `{"a.b": 1}`. A list or a scalar is one value."""
    flat: dict[str, Any] = {}
    for key, item in (value or {}).items():
        path = f"{prefix}{key}"
        if isinstance(item, dict) and item:
            flat.update(_flatten(item, f"{path}."))
        else:
            flat[path] = item
    return flat


def field_diff(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> list[FieldChange]:
    """The fields an event changed, from its `before` and `after` (#1497 Q2 (a)).

    A field present on one side only reads as `None` on the other. Governance sees only what
    the event carries; an artifact's own content diff is its owning module's (`06` §7.1).
    """
    old, new = _flatten(before), _flatten(after)
    return [
        FieldChange(path=path, before=old.get(path), after=new.get(path))
        for path in sorted(old.keys() | new.keys())
        if old.get(path) != new.get(path)
    ]


_LEGACY_RETURN_NAMES: Final = {legacy: new for new, legacy in RETURNED_LEGACY_ACTIONS.items()}


def current_action_of(action: str, before: dict[str, Any] | None) -> str | None:
    """The `<type>.returned` name of a pre-rename return from review, else `None`.

    C1 (#1783): the stored `action` is never replaced. A view shows it as stored and carries
    this beside it, so the old and the new spelling of one kind of event stay distinguishable
    and neither view names the same event differently from the other.
    """
    if action in _LEGACY_RETURN_NAMES and (before or {}).get("status") == "review":
        return _LEGACY_RETURN_NAMES[action]
    return None


def _history_entry(row: AuditEventRow) -> ArtifactHistoryEntry:
    before_status = (row.before or {}).get("status")
    after_status = (row.after or {}).get("status")
    both = isinstance(before_status, str) and isinstance(after_status, str)
    return ArtifactHistoryEntry(
        sequence=row.sequence,
        at=row.at,
        actor=Principal.model_validate(row.actor),
        source=row.source,
        action=row.action,
        current_action=current_action_of(row.action, row.before),
        transition=(
            StatusTransition.model_validate({"from": before_status, "to": after_status})
            if both and before_status != after_status
            else None
        ),
        justification=row.justification,
        diff=field_diff(row.before, row.after),
        job_id=row.job_id,
        trace_id=row.trace_id,
    )


async def artifact_history(
    session: AsyncSession, workspace_id: UUID, ref: ArtifactRef
) -> ArtifactHistory:
    """Every event written under exactly `ref`, oldest first (FR-383).

    By exact `entity_ref`, on `ix_audit_events_entity_ref`: no prefix match, so the history
    of `model:motor@2` never includes `model:motor@20`. It is the audit log's own reading, so
    it needs nothing from the modules that own the artifact types (`06` §7.1, DEP-1).
    """
    rows = (
        await session.execute(
            select(AuditEventRow)
            .where(
                AuditEventRow.workspace_id == workspace_id,
                AuditEventRow.entity_ref == str(ref),
            )
            .order_by(AuditEventRow.sequence)
        )
    ).scalars()
    return ArtifactHistory(ref=ref, events=[_history_entry(row) for row in rows])
