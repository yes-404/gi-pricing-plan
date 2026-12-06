"""The one place a stored Bundle is hydrated (FR-243, FR-240; WK-2113 S3).

`hydrate` is the only caller of `load_bundle` in `backend/src`, so a Bundle compiled before the
`control`-intent guard existed cannot price: `load_bundle` refuses it with a load-guard code
(`LOAD_GUARD_CODES`: `CONTROL_FACTOR_IN_RATEABLE_PATH`; `MODEL_TERM_UNRESOLVED` for a GLM level
its Factor cannot produce; `RATING_VERSION_UNPINNED` for a payload the Bundle pins and does not
carry), and this wrapper turns that into a decided answer — a 409 problem (the request is
valid; the stored artifact conflicts with the current rules), never a 500 — and records the
refusal as an Audit Event (NFR-498). `test_hydration_census` holds both "only caller" claims.

**The event survives the refusal**: it is written in its own transaction, because the request
that raises would otherwise roll it back. **One event per process per hash** (DP-1): the slot's
refused-hash memo de-duplicates the event and nothing else — every request is still refused,
because the guard runs on every hydrate (a hash covers the pins, not the carried payloads).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Awaitable, Mapping
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BlobRow
from app.db.session import Database
from app.errors import PlatformError
from app.platform import audit
from app.platform import rating_versions as rating_versions_service
from app.platform.blobs import BlobStore, to_ref
from app.platform.bundle_slot import BundleSlot
from model_schema import ActorKind, ArtifactRef, JobSource, Principal
from pricing_core.rating.compile import Bundle, bundle_hash, check_rateable_intent
from pricing_core.rating.runtime import CompiledBundle, load_bundle
from pricing_core.rating.stored_payload import validated
from pricing_core.safe_error import CodedError

__all__ = [
    "LOAD_GUARD_CODES",
    "REFUSAL_ACTION",
    "Revalidate",
    "hydrate",
    "load_stored_bundle",
    "revalidate",
    "revalidator",
    "verify_bundle",
]

#: The load-guard codes `load_bundle` refuses a stored Bundle with, each mapped to the 409's title.
#: A `CodedError` carrying any other code is not a decided answer and is re-raised (FD-1495 for the
#: first; FR-193 and FR-243 for the second). `test_bundle_hydration.py` fails when a code is added
#: here without a row there.
LOAD_GUARD_CODES: Mapping[str, str] = {
    "CONTROL_FACTOR_IN_RATEABLE_PATH": "A stored bundle prices on a control-intent Factor",
    "MODEL_TERM_UNRESOLVED": "A stored bundle prices a level its Factor cannot produce",
    "RATING_VERSION_UNPINNED": "A stored bundle does not carry what it pins",
    "STORED_ARTIFACT_PAYLOAD_INVALID": "A stored bundle carries a payload that does not validate",
}
#: The Audit Event action for a refused load (`03` §4.3, NFR-498).
REFUSAL_ACTION = "rating_version.load_refused"
#: The internal code for a bundle that does not match its recorded hash (`03` FR-240).
MISMATCH_CODE = "BUNDLE_HASH_MISMATCH"
_log = logging.getLogger(__name__)
_ACTOR = Principal(kind=ActorKind.SYSTEM, display="bundle-guard")


def refusal_key(content_hash: str, payload_sha256: str | None) -> str:
    """The once-per-process memo key of a refused bundle: the pair that identifies a held bundle.

    Two stored payloads under one content hash are two bundles, so each one's refusal is audited
    once per process. A caller with no digest in hand keys by the hash alone."""
    return f"{content_hash}:{payload_sha256 or ''}"


def unreadable_bundle(ref: ArtifactRef | str, why: str) -> PlatformError:
    """A version whose bundle cannot be read to be re-validated: refused, never served."""
    return PlatformError(
        "BUNDLE_COMPILE_FAILED",
        "The bundle cannot be re-validated",
        409,
        f"{ref}: the bundle cannot be re-validated ({why}).",
    )


def judged_bundle_metadata(metadata: Any, ref: ArtifactRef) -> dict[str, Any]:
    """A row's bundle metadata once its shape is judged, for a scoring fetch and a re-validation
    alike: `blob_sha256` is a non-empty string, and `content_hash` is absent or a non-empty
    string. A version with no compiled bundle is refused, and so is metadata of a shape the row
    never holds."""
    if not metadata:
        raise _not_compiled(ref)
    if not isinstance(metadata, dict):
        raise unreadable_bundle(ref, "its stored metadata is not an object")
    content_hash, blob_sha256 = metadata.get("content_hash"), metadata.get("blob_sha256")
    if not isinstance(blob_sha256, str) or not blob_sha256:
        raise _not_compiled(ref)
    if content_hash is not None and (not isinstance(content_hash, str) or not content_hash):
        raise unreadable_bundle(ref, "its stored metadata names no valid content hash")
    return metadata


def _not_compiled(ref: ArtifactRef | str) -> PlatformError:
    return PlatformError(
        "BUNDLE_COMPILE_FAILED",
        "Rating version is not compiled",
        409,
        f"{ref} has no compiled bundle to score against. Compile it first.",
    )


def stored_bytes_unreadable(ref: ArtifactRef | str) -> PlatformError:
    """The bytes of a stored bundle could not be read from the object store: refused with the
    code a failed object read already carries (`BlobStore.open`), never answered by another
    bundle."""
    return PlatformError(
        "BLOB_NOT_FOUND", "Blob not found", 404, f"{ref}: the stored bundle's bytes cannot be read."
    )


async def _record_refusal(
    slot: BundleSlot,
    database: Database,
    *,
    workspace_id: UUID,
    ref: ArtifactRef,
    content_hash: str,
    refusal: str,
    acting: Principal | None,
    requester: Principal | None,
    payload_sha256: str | None = None,
) -> None:
    """Evict the hash and write the refusal's Audit Event (`_refuse`'s first two acts).

    **A governance act** (`acting` set: submit, deploy, rollback) writes its OWN event with the
    acting principal as actor, every time, never de-duplicated and never touching the memo.
    **A load refusal** (scoring, regression, dislocation, PREPARE) is the platform's, so its actor
    is the system principal (the audit contract permits one: `Principal.kind` includes `system`,
    `model_schema/jobs.py`; `AuditEvent.actor` is a `Principal`; `06` FR-369's source has
    `system`), with the requesting principal recorded in `after` where the caller has one, and the
    event is written once per process per (content hash, payload digest) pair (DP-1, D-B3), and
    its `after` names both.
    """
    memo = refusal_key(content_hash, payload_sha256)
    slot.discard(content_hash)
    first = acting is not None or slot.first_refusal(memo)
    if first:
        after: dict[str, str] = {"bundle_hash": content_hash, "refusal": refusal}
        if payload_sha256 is not None:
            after["payload_sha256"] = payload_sha256
        if acting is None:
            after["note"] = "first refusal in this worker"
            if requester is not None and requester.id is not None:
                after["requested_by"] = str(requester.id)
        try:
            async with database.unit_of_work() as session:
                await audit.record(
                    session,
                    workspace_id=workspace_id,
                    actor=acting or _ACTOR,
                    source=JobSource.API if acting is not None else JobSource.SYSTEM,
                    action=REFUSAL_ACTION,
                    entity_ref=str(ref),
                    before=None,
                    after=after,
                )
        except BaseException:
            _log.error(
                "a refusal's audit event could not be written",
                extra={"rating_version_ref": str(ref)},
            )
            if acting is None:
                slot.unrecord_refusal(memo)
            raise


async def _refuse(
    slot: BundleSlot,
    database: Database,
    *,
    workspace_id: UUID,
    ref: ArtifactRef,
    content_hash: str,
    code: str,
    refusal: str,
    acting: Principal | None,
    requester: Principal | None,
    payload_sha256: str | None = None,
) -> PlatformError:
    """The refusal as a decided answer: evict the hash, audit it, return the answer.

    A load-guard refusal is a 409. A hash mismatch (`MISMATCH_CODE`) is the platform's own
    integrity decision: it is recorded here like any refusal and answered as an internal 500
    that names no content. It is the only 5xx that is recorded; the 5xx of a pin
    re-resolution (an outage) is not (`revalidate`)."""
    await _record_refusal(
        slot,
        database,
        workspace_id=workspace_id,
        ref=ref,
        content_hash=content_hash,
        refusal=refusal,
        acting=acting,
        requester=requester,
        payload_sha256=payload_sha256,
    )
    if code == MISMATCH_CODE:
        return PlatformError(
            code, "Internal error", 500, f"{ref}: the stored bundle does not match its hash."
        )
    return PlatformError(
        code,
        LOAD_GUARD_CODES[code],
        409,
        f"{ref} (bundle {content_hash}) is refused: {refusal}. Compile a new Rating Version; "
        "a compiled version is never mutated.",
    )


async def verify_bundle(
    bundle: Bundle,
    *,
    recorded: str | None,
    deployment: str | None = None,
    slot: BundleSlot,
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef,
    requester: Principal | None = None,
    acting: Principal | None = None,
    payload_sha256: str | None = None,
) -> None:
    """The one comparison made wherever a stored bundle is loaded (`03` FR-240, FR-267).

    Three hashes must agree: the one recorded for the version (`recorded`), the bundle's own
    stored `content_hash`, and the one recomputed from its graph and pins (`bundle_hash`); and,
    for a version a Deployment serves, the hash that Deployment recorded (`deployment`). A
    mismatch is an internal integrity error (`BUNDLE_HASH_MISMATCH`, 500): audited, logged with
    the reference and no content, and the bundle is never served. `recorded` of `None` is a
    mismatch, not a skip: a stored bundle with no recorded hash cannot be shown to be the one
    that was approved.
    """

    def bare(value: str | None) -> str | None:
        return None if value is None else value.removeprefix("sha256:")

    recomputed = bundle_hash(
        bundle.graph, bundle.pins, bundle.purpose_graphs, bundle.grouping_ancestry
    )
    pairs = {
        "recorded": recorded,
        "bundle": bundle.content_hash,
        "recomputed": recomputed,
        **({"deployment": deployment} if deployment is not None else {}),
    }
    if recorded is not None and len({bare(v) for v in pairs.values()}) == 1:
        return
    disagreeing = ", ".join(n for n, v in pairs.items() if bare(v) != bare(recomputed))
    _log.error(
        "a stored bundle does not match its recorded hash",
        extra={"rating_version_ref": str(ref), "disagreeing": disagreeing or "recorded"},
    )
    raise await _refuse(
        slot,
        database,
        workspace_id=workspace_id,
        ref=ref,
        content_hash=bundle.content_hash,
        code=MISMATCH_CODE,
        refusal=f"hash mismatch ({disagreeing or 'recorded hash absent'})",
        acting=acting,
        requester=requester,
        payload_sha256=payload_sha256,
    )


async def verify_prepare_digest(
    *,
    held: str | None,
    named: str,
    content_hash: str,
    slot: BundleSlot,
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef,
) -> None:
    """A Deployment's PREPARE names the Rating Version row's payload digest (`03` FR-243).

    `held` is the digest the process holds the bundle under (`None` when it holds none) and
    `named` is the one the PREPARE message carries. A disagreement is `BUNDLE_HASH_MISMATCH`, one
    refusal through `_refuse`, so it is audited once per process per pair like any other
    integrity refusal."""
    if held is not None and held.removeprefix("sha256:") == named.removeprefix("sha256:"):
        return
    _log.error(
        "a PREPARE payload digest does not match the stored bundle",
        extra={"rating_version_ref": str(ref)},
    )
    raise await _refuse(
        slot,
        database,
        workspace_id=workspace_id,
        ref=ref,
        content_hash=content_hash,
        code=MISMATCH_CODE,
        refusal="hash mismatch (payload digest at PREPARE)",
        acting=None,
        requester=None,
        payload_sha256=held,
    )


async def load_stored_bundle(
    payload: bytes,
    *,
    payload_sha256: str | None,
    recorded: str | None,
    deployment: str | None = None,
    slot: BundleSlot,
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef,
    requester: Principal | None = None,
    acting: Principal | None = None,
) -> Bundle:
    """The one place a stored bundle's bytes are parsed (`03` FR-240): verify the bytes, parse,
    then compare. A record that does not validate is refused as an unreadable bundle.

    The sha256 of the payload bytes read must equal the digest the version's row records
    (`payload_sha256`) before the bytes are used: the content hash covers the graph and pins
    only, and the payloads (rate table cells, coefficients, boosters) are covered by this digest.
    A digest of `None` is a mismatch, as `recorded` of `None` is.

    Every load site goes through here, so no site can parse a stored bundle and skip the
    comparison; `test_a_stored_bundle_is_parsed_in_one_place_only` fails on any other parse in
    `backend/src`."""
    if payload_sha256 is None or hashlib.sha256(payload).hexdigest() != payload_sha256.removeprefix(
        "sha256:"
    ):
        _log.error(
            "a stored bundle's payload does not match its recorded digest",
            extra={"rating_version_ref": str(ref)},
        )
        raise await _refuse(
            slot,
            database,
            workspace_id=workspace_id,
            ref=ref,
            content_hash=recorded or f"unrecorded:{ref}",
            code=MISMATCH_CODE,
            refusal="hash mismatch (payload digest)",
            acting=acting,
            requester=requester,
            payload_sha256=payload_sha256,
        )
    try:
        bundle = validated(Bundle, payload, artifact=ref, as_json=True)
    except CodedError as exc:
        guard = _load_guard_refusal(exc)
        if guard is None:
            raise
        raise await _refuse(
            slot,
            database,
            workspace_id=workspace_id,
            ref=ref,
            content_hash=recorded or f"unrecorded:{ref}",
            code=guard[0],
            refusal=guard[1],
            acting=acting,
            requester=requester,
            payload_sha256=payload_sha256,
        ) from None
    await verify_bundle(
        bundle,
        recorded=recorded,
        deployment=deployment,
        slot=slot,
        database=database,
        workspace_id=workspace_id,
        ref=ref,
        requester=requester,
        acting=acting,
        payload_sha256=payload_sha256,
    )
    return bundle


def _load_guard_refusal(exc: CodedError) -> tuple[str, str] | None:
    """`(code, text after the code)` when `exc` is a load-guard refusal, else `None`."""
    code, separator, refusal = str(exc).partition(": ")
    return (code, refusal) if separator and code in LOAD_GUARD_CODES else None


async def hydrate(
    bundle: Bundle,
    *,
    slot: BundleSlot,
    database: Database,
    workspace_id: UUID,
    ref: ArtifactRef,
    requester: Principal | None = None,
    acting: Principal | None = None,
    payload_sha256: str | None = None,
) -> CompiledBundle:
    """`load_bundle`, with its `control`-intent refusal mapped to a 409 and audited.

    `acting` is set only by `revalidate` (a governance act, audited every time as that principal);
    `requester` is the principal behind a scoring request, where there is one."""
    try:
        return load_bundle(bundle)
    except CodedError as exc:
        guard = _load_guard_refusal(exc)
        if guard is None:
            raise
        raise await _refuse(
            slot,
            database,
            workspace_id=workspace_id,
            ref=ref,
            content_hash=bundle.content_hash,
            code=guard[0],
            refusal=guard[1],
            acting=acting,
            requester=requester,
            payload_sha256=payload_sha256,
        ) from None


async def revalidate(
    session: AsyncSession,
    *,
    database: Database,
    blob_store: BlobStore,
    slot: BundleSlot,
    workspace_id: UUID,
    ref: ArtifactRef,
    actor: Principal,
) -> None:
    """Re-validate a stored version at submit, deploy and rollback (FR-88, FR-240, FR-267/269).

    Two halves, because a Bundle carries only some of what the guard reads: the stored blob goes
    through `hydrate` (the GLM Factors it carries), and the pins are re-resolved through
    `check_rateable_intent` (a rate table key's Factor and a GBM's features, which the Bundle
    does not carry). A version whose bundle cannot be read is refused, never skipped: a
    hash with no blob cannot be shown clean (ruling 2026-11-13 21:23:21).
    """
    row = await rating_versions_service.resolve_rating_version_ref(
        session, workspace_id=workspace_id, ref=ref
    )
    metadata = judged_bundle_metadata(row.bundle, ref)
    blob_sha256 = metadata["blob_sha256"]
    try:
        blob_row = await session.get(BlobRow, blob_sha256)
        if blob_row is None:
            raise unreadable_bundle(ref, "it has no readable stored bundle")
        payload = await blob_store.read(to_ref(blob_row))
    except PlatformError:
        raise
    except Exception as exc:
        _log.error(
            "the stored bundle's bytes could not be read",
            extra={"rating_version_ref": str(ref), "error_class": type(exc).__name__},
        )
        raise stored_bytes_unreadable(ref) from exc
    bundle = await load_stored_bundle(
        payload,
        payload_sha256=blob_sha256,
        recorded=metadata.get("content_hash"),
        slot=slot,
        database=database,
        workspace_id=workspace_id,
        ref=ref,
        acting=actor,
    )
    await hydrate(
        bundle,
        slot=slot,
        database=database,
        workspace_id=workspace_id,
        ref=ref,
        acting=actor,
        payload_sha256=blob_sha256,
    )
    version = rating_versions_service.to_schema(row)
    if version.algorithm_ref is None or version.pins is None:
        # A version that never declared pins has no rate table key or GBM pin to re-resolve, and
        # compile refuses to produce a bundle without them (FR-237): only a row that is not a real
        # compiled version reaches here, and the stored bundle was checked above.
        return
    resolver = rating_versions_service.WorkspaceResolver(session, workspace_id, blob_store)
    try:
        await check_rateable_intent(version, resolver)
    except CodedError as exc:
        guard = _load_guard_refusal(exc)
        if guard is None:
            raise
        raise await _refuse(
            slot,
            database,
            workspace_id=workspace_id,
            ref=ref,
            content_hash=bundle.content_hash,
            code=guard[0],
            refusal=guard[1],
            acting=actor,
            requester=None,
            payload_sha256=blob_sha256,
        ) from None
    except PlatformError as exc:
        # A pin the resolver refuses (a pinned model whose offset source has an offset of its own,
        # FR-116, a pin that no longer resolves): the resolver refuses it as a `PlatformError`,
        # which is already the answer's status, but a governance refusal also writes its own
        # event every time (FR-243). Every 4xx the resolver raises is a decided refusal and is
        # recorded, then re-raised unchanged. A 5xx is an outage, not a decision, and an outage is
        # never recorded as a refusal. None of these is a load-guard code, so `hydrate` never
        # sees them.
        if not 400 <= exc.status_code < 500:
            raise
        await _record_refusal(
            slot,
            database,
            workspace_id=workspace_id,
            ref=ref,
            content_hash=bundle.content_hash,
            refusal=f"{exc.code}: {exc.detail or exc.title}",
            acting=actor,
            requester=None,
            payload_sha256=blob_sha256,
        )
        raise


class Revalidate(Protocol):
    """`revalidate` with the process's handles and the workspace bound (a route builds one)."""

    def __call__(self, session: AsyncSession, *, ref: ArtifactRef) -> Awaitable[None]: ...


def revalidator(
    *,
    database: Database,
    blob_store: BlobStore,
    slot: BundleSlot,
    workspace_id: UUID,
    actor: Principal,
) -> Revalidate:
    async def bound(session: AsyncSession, *, ref: ArtifactRef) -> None:
        await revalidate(
            session,
            database=database,
            blob_store=blob_store,
            slot=slot,
            workspace_id=workspace_id,
            ref=ref,
            actor=actor,
        )

    return bound
