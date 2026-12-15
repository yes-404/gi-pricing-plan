"""The audit log API (`06` §5.1, FR-371, FR-372).

| Method | Path |
|---|---|
| `GET` | `/api/v1/audit` — query by actor, entity, action, time range, free text |
| `GET` | `/api/v1/audit/verify` — recompute the hash chain |
| `GET` | `/api/v1/audit/export` — CSV or JSON |
| `POST` | `/api/v1/audit/anchor` — a signed chain head (FR-373) |

Read-only but for one route, and there is deliberately no way to post an event: events are
emitted by the transactions that cause them (`06` R2). An endpoint that could append an
arbitrary event would be a way to write history without doing anything. The anchor is not
that: it appends one fixed event, `audit.anchored`, whose content is the signed head it
returns, and it refuses a chain that does not verify.

`audit:read` is the permission, held by the Auditor role and by every read-everything role.
FR-346 is the reason it is not admin-gated: an Auditor must be able to read the log
without being able to change anything, and an Admin must not be able to hide it from them.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, and_, func, or_, select

from app.api.authz import requires
from app.api.deps import Caller
from app.api.pagination import (
    COUNT_CAP,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    Page,
    decode_int_cursor,
    encode_cursor,
)
from app.api.responses import problems
from app.config import load_anchor_signing_key
from app.db.models import AuditEventRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import audit as audit_service
from model_schema import (
    AuditAnchor,
    AuditEventListing,
    AuditEventRecord,
    JobSource,
    Permission,
    Principal,
)

__all__ = ["router"]

router = APIRouter(prefix="/audit", tags=["governance"])

ReadAudit = Annotated[Caller, Depends(requires(Permission.AUDIT_READ))]


def _database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


DatabaseDep = Annotated[Database, Depends(_database)]


class ChainBreak(BaseModel):
    """One row that did not verify, and its class (FR-372, dated 2026-12-14)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int
    event_id: UUID
    reason: str
    kind: Literal["number_form", "content"] = Field(
        description=(
            "`number_form`: the row's hash matches when its stored numbers are read in the form "
            "they were written before 2026-12-14 (an int of 1e16 or more as a float, `0.0` as "
            "`-0.0`). `content`: every other break. Both are failures."
        ),
    )


class ChainVerification(BaseModel):
    """The result of recomputing the chain (FR-372)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    workspace_id: UUID
    from_: datetime | None = Field(
        default=None, alias="from", description="The requested lower bound on `at`, if any."
    )
    to: datetime | None = Field(
        default=None, description="The requested upper bound on `at`, if any."
    )
    whole_chain: bool = Field(
        description="True when no range was given: the whole chain, NFR-521's proof."
    )
    first_sequence: int | None = Field(
        default=None,
        description="Where the check began. The event before it is not itself verified.",
    )
    last_sequence: int | None = Field(
        default=None,
        description=(
            "The last event verified before the first break (the whole span when intact), or "
            "`None` if none was."
        ),
    )
    events_checked: int = Field(
        description="How many events verified before the first break (the whole span when intact)."
    )
    intact: bool
    broken_at_sequence: int | None = Field(
        default=None, description="First event whose hash or link did not verify."
    )
    reason: str | None = None
    breaks: list[ChainBreak] = Field(
        default_factory=list,
        description=(
            "Every row that did not verify, in sequence order, each judged on its own: after a "
            "break the check carries on from that row's stored hash. At most 1000 are listed."
        ),
    )
    break_count: int = Field(default=0, description="How many rows did not verify.")
    breaks_truncated: bool = Field(
        default=False, description="True when `breaks` lists fewer rows than `break_count`."
    )


def _record(row: AuditEventRow) -> AuditEventRecord:
    """The stored row as `model_schema.AuditEventRecord`, hashes included, and nothing else.

    The export's shape: an auditor exporting the log recomputes the chain outside the platform
    from exactly these fields (FR-372), which is what makes it evidence rather than a report.
    It is the stored event and nothing derived, and it is the contract's shape, not a copy.
    """
    return AuditEventRecord(
        id=row.id,
        workspace_id=row.workspace_id,
        sequence=row.sequence,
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
        prev_event_hash=row.prev_event_hash,
        event_hash=row.event_hash,
    )


def _listing(row: AuditEventRow) -> AuditEventListing:
    """What the explorer's query returns: the stored record plus the derived `current_action`.

    The derived field is for the views only and is never exported (see `_record`).
    """
    return AuditEventListing(
        **_record(row).model_dump(),
        current_action=audit_service.current_action_of(row.action, row.before),
    )


def _require_aware(from_: datetime | None, to: datetime | None) -> None:
    """Refuse a `from` or `to` that carries no UTC offset, on every route that takes them.

    A bound without an offset is ambiguous: the driver reads it in the API process's local
    timezone (asyncpg encodes a naive `datetime` through `astimezone`), so a query's range, or
    an export's, could shift without notice, and comparing it with an aware bound raises.
    The detail names the parameter and never echoes the value (NFR-499).
    """
    for name, bound in (("from", from_), ("to", to)):
        if bound is not None and bound.tzinfo is None:
            raise PlatformError(
                "VALIDATION_FAILED",
                "Invalid range",
                422,
                f"`{name}` must carry a UTC offset, for example a trailing Z.",
            )


def _filtered(
    workspace_id: UUID,
    *,
    actor: UUID | None,
    entity: str | None,
    action: str | None,
    from_: datetime | None,
    to: datetime | None,
    q: str | None,
) -> list[Any]:
    conditions: list[Any] = [AuditEventRow.workspace_id == workspace_id]
    if actor is not None:
        conditions.append(AuditEventRow.actor["id"].astext == str(actor))
    if entity is not None:
        conditions.append(AuditEventRow.entity_ref == entity)
    if action is not None:
        legacy = audit_service.RETURNED_LEGACY_ACTIONS.get(action)
        if legacy is None:
            conditions.append(AuditEventRow.action == action)
        else:
            # C1 (Q3 (a2)): rows written before the rename spell the return as the forward
            # state's name; the stored rows are never rewritten (FR-370), so the filter
            # finds both. A forward transition has `before.status` other than `review`.
            conditions.append(
                or_(
                    AuditEventRow.action == action,
                    and_(
                        AuditEventRow.action == legacy,
                        AuditEventRow.before["status"].astext == "review",
                    ),
                )
            )
    if from_ is not None:
        conditions.append(AuditEventRow.at >= from_)
    if to is not None:
        conditions.append(AuditEventRow.at <= to)
    if q:
        # Free text over justifications (FR-371). Deliberately not over `before`/`after`:
        # those are structured state, and a substring match across them would return events
        # whose relevance nobody could explain.
        conditions.append(
            or_(
                AuditEventRow.justification.ilike(f"%{q}%"),
                AuditEventRow.action.ilike(f"%{q}%"),
            )
        )
    return conditions


@router.get("", summary="Query the audit log", responses=problems(400, 401, 403, 422))
async def query_audit(
    caller: ReadAudit,
    database: DatabaseDep,
    actor: UUID | None = None,
    entity: str | None = None,
    action: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    q: str | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
) -> Page[AuditEventListing]:
    """Filtered and cursor-paginated (FR-371, `00` §5.2).

    Ordered by `sequence`, the per-workspace monotonic counter, rather than by `at`: events
    written in one transaction share a timestamp, and a log whose order cannot be
    reconstructed cannot be verified.
    """
    _require_aware(from_, to)
    conditions = _filtered(
        caller.workspace_id, actor=actor, entity=entity, action=action,
        from_=from_, to=to, q=q,
    )
    after = decode_int_cursor(cursor)

    query: Select[Any] = (
        select(AuditEventRow)
        .where(*conditions)
        .order_by(AuditEventRow.sequence.desc())
        .limit(limit + 1)
    )
    if after is not None:
        query = query.where(AuditEventRow.sequence < after)

    async with database.session() as session:
        rows = list((await session.execute(query)).scalars())
        total = (
            await session.execute(
                select(func.count()).select_from(
                    select(AuditEventRow.id).where(*conditions).limit(COUNT_CAP).subquery()
                )
            )
        ).scalar_one()

    has_more = len(rows) > limit
    page_rows = rows[:limit]
    return Page[AuditEventListing](
        items=[_listing(row) for row in page_rows],
        next_cursor=encode_cursor(page_rows[-1].sequence) if has_more and page_rows else None,
        total_estimate=total,
    )


@router.get(
    "/verify",
    summary="Recompute the hash chain (FR-372)",
    responses=problems(401, 403, 422),
)
async def verify_chain(
    caller: ReadAudit,
    database: DatabaseDep,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
) -> ChainVerification:
    """Recompute the hashes of this workspace's chain and report every break (FR-372).

    With neither `from` nor `to` the whole chain is verified, and that is NFR-521's proof.
    With either, the contiguous sequence span they select is verified (`first_sequence` and
    `last_sequence` say which); the event just before the span is not itself verified.

    Returns `200` with `intact: false` rather than an error status. A broken chain is a
    *finding*, and an auditor asking the question needs the answer and the sequence number
    — not a 500 that looks like the endpoint is broken.
    """
    _require_aware(from_, to)
    if from_ is not None and to is not None and from_ > to:
        raise PlatformError(
            "VALIDATION_FAILED", "Invalid range", 422, "`from` is after `to`."
        )
    # The request, echoed: `from` is an alias, which the mypy plugin will not take as a keyword.
    requested: dict[str, Any] = {"workspace_id": caller.workspace_id, "from": from_, "to": to}
    async with database.session() as session:
        scan = await audit_service.verify_scan(session, caller.workspace_id, from_=from_, to=to)
    span, first = scan.span, scan.first
    return ChainVerification(
        **requested,
        whole_chain=span.whole_chain,
        first_sequence=span.first_sequence,
        # The last sequence ACTUALLY verified before the first break, not the one before the
        # break: on a gap the sequence before it names an event that is absent and was never
        # checked.
        last_sequence=span.last_sequence,
        events_checked=span.events_checked,
        intact=first is None,
        broken_at_sequence=None if first is None else first.sequence,
        reason=None if first is None else first.reason,
        breaks=[
            ChainBreak(sequence=b.sequence, event_id=b.event_id, reason=b.reason, kind=b.kind)
            for b in scan.breaks
        ],
        break_count=scan.break_count,
        breaks_truncated=scan.break_count > len(scan.breaks),
    )


@router.post(
    "/anchor",
    summary="Sign the chain head for external anchoring (FR-373)",
    responses=problems(401, 403, 409, 503),
)
async def anchor_chain(caller: ReadAudit, database: DatabaseDep, request: Request) -> AuditAnchor:
    """Verify the chain, sign its head, and append the `audit.anchored` checkpoint.

    The customer stores the response somewhere the operator does not control (FR-373 (6)).
    Unlike `/verify`, a broken chain is **refused** (`409 AUDIT_CHAIN_BROKEN`): signing a
    tampered head would certify the tampering. No key configured is `503`, with no event.
    """
    key_setting = request.app.state.settings.audit_anchor_signing_key
    if key_setting is None:
        raise PlatformError(
            "AUDIT_ANCHOR_KEY_UNCONFIGURED",
            "Audit anchor signing key not configured",
            503,
            "This deployment has no audit anchor signing key (GIP_AUDIT_ANCHOR_SIGNING_KEY).",
        )
    key = load_anchor_signing_key(key_setting)
    try:
        async with database.unit_of_work() as session:
            return await audit_service.anchor(
                session,
                workspace_id=caller.workspace_id,
                key=key,
                actor=caller.principal,
                source=JobSource.API,
            )
    except audit_service.ChainBrokenError as exc:
        raise PlatformError(
            "AUDIT_CHAIN_BROKEN",
            "Audit chain broken",
            409,
            f"The chain does not verify at sequence {exc.sequence}: {exc.reason}. "
            "Nothing was signed.",
        ) from None


@router.get(
    "/export",
    summary="Export the audit log as CSV or JSON",
    response_class=StreamingResponse,
    responses={
        **problems(400, 401, 403, 422),
        200: {
            "description": "The log as CSV, or as JSON Lines (one event per line)",
            "content": {
                "text/csv": {"schema": {"type": "string"}},
                "application/x-ndjson": {"schema": {"type": "string"}},
            },
        },
    },
)
async def export_audit(
    caller: ReadAudit,
    database: DatabaseDep,
    format: Annotated[str, Query(pattern="^(csv|json)$")] = "csv",
    actor: UUID | None = None,
    entity: str | None = None,
    action: str | None = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    q: str | None = None,
) -> StreamingResponse:
    """Stream the events the query would show: the same filters, in `sequence` order.

    **JSON Lines is the evidence form**: one `AuditEventRecord` per line, every hashed field
    and both hashes, so an auditor recomputes each hash with `model_schema` and finds an
    edited event without the platform's help. **The CSV is a report**: readable columns and
    the two hashes, but not the whole event (no `workspace_id`, `before` or `after`, and
    only the actor's display name), so it cannot be recomputed.

    A filtered export is the matching events with gaps, so it cannot show the chain is
    unbroken. Whether it is, is `/verify`'s to say (FR-372), not the file's.
    """
    if format not in {"csv", "json"}:  # pragma: no cover - Query pattern enforces it
        raise PlatformError("VALIDATION_FAILED", "Unsupported format", 422, format)

    _require_aware(from_, to)
    conditions = _filtered(
        caller.workspace_id, actor=actor, entity=entity, action=action, from_=from_, to=to, q=q
    )

    async def rows() -> Any:
        async with database.session() as session:
            result = await session.stream_scalars(
                select(AuditEventRow).where(*conditions).order_by(AuditEventRow.sequence)
            )
            async for row in result:
                yield row

    if format == "json":

        async def json_lines() -> Any:
            # JSON Lines, not one array: an audit log is unbounded, and a consumer should
            # be able to start verifying the chain before the export finishes.
            async for row in rows():
                yield _record(row).model_dump_json() + "\n"

        return StreamingResponse(
            json_lines(),
            media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="audit.jsonl"'},
        )

    async def csv_rows() -> Any:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        columns = [
            "sequence", "id", "at", "actor", "source", "action", "entity_ref",
            "justification", "trace_id", "job_id", "prev_event_hash", "event_hash",
        ]
        writer.writerow(columns)
        yield buffer.getvalue()
        async for row in rows():
            buffer.seek(0)
            buffer.truncate()
            writer.writerow(
                [
                    row.sequence, row.id, row.at.isoformat(), row.actor.get("display") or "",
                    row.source.value, row.action, row.entity_ref, row.justification or "",
                    row.trace_id or "", row.job_id or "", row.prev_event_hash or "",
                    row.event_hash,
                ]
            )
            yield buffer.getvalue()

    return StreamingResponse(
        csv_rows(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit.csv"'},
    )
