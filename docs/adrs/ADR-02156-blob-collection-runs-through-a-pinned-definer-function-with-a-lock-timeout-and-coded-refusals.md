---
id: ADR-2156
family: decision
title: Blob collection runs through a pinned definer function with a lock timeout, and its refusals and a deadlock are coded
status: active              # draft → active → superseded | retired (§1.2a)
created: 2026-11-16
owner: executor
tree: ad4fc5cab9a133e8504c35326ededac15364d1a7
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-419, FR-420, ADR-2150]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2156 — Blob collection runs through a pinned definer function with a lock timeout, and its refusals and a deadlock are coded

- **Status:** Accepted (front matter `active`), accepted by the maintainer as written on 2026-11-16 ([comment on #1504](https://github.com/yes-404/gi-pricing-plan/issues/1504#issuecomment-6909140793)). Supersedes nothing.
- **Deciders:** the maintainer, on the decision issues named below.
- **Decision issues:** #1550 (c) (the definer function), #1855 (v) (the collector's contract), #1888 option (d) (the deadlock), #1895 option (a) (the dry-run action).
- **Enacted by:** the pull request that adds this record (#1504 slice 3b-1). Part of #1504.

## Context

Slice 3a made the collector delete a blob in two statements under a per-digest advisory lock. The login role has no `DELETE` on `blobs`, so the delete needs a privilege the login role does not hold, and a collector that runs as that role needs a way to use it that the role cannot widen. Four questions were open: how the collector gets the privilege, what it does when a lock is held by its caller or when an owner row appears during its run, what a caller sees when PostgreSQL aborts a transaction as a deadlock victim, and how a dry run appears in the audit trail.

## Decision

1. **A `SECURITY DEFINER` function, `blob_gc_delete_unreferenced`, owned by the table owner, is the only way the login role deletes a `blobs` row.** It sets `search_path = pg_catalog, public, pg_temp`, refuses a cutoff less than one day old (`BLOB_GC_CUTOFF_TOO_RECENT`), and has three statements: a row lock on the candidates; the delete of those with no owner row (one `NOT EXISTS` per owner place); and a re-check that no owner row for a deleted digest appeared, which rolls the run back (`BLOB_GC_OWNER_APPEARED`). `EXECUTE` is revoked from `PUBLIC` and granted to the login role. The function body's md5 is pinned in `db/immutability.py`, and the start-up check refuses a function whose text differs, so the definer function cannot be changed without a migration and a pin that name it.
2. **The collector's contract is stated and held by a lock timeout.** The caller holds no open transaction. The collector sets `lock_timeout` to a module constant (10 s, `GC_LOCK_TIMEOUT_S`, not a setting) before its statements; a held lock ends the run with `BLOB_GC_LOCK_TIMEOUT` (503) and not with a hang. **The collector takes the workspace's audit lock first** (`audit.lock_workspace`, after `lock_timeout` is set), then calls the function, then records its audit event with that lock already held, then commits (#1901): a held audit lock ends the run with `BLOB_GC_LOCK_TIMEOUT` before anything is selected or deleted, and what remains after the function's re-check is the audit insert and the commit round trip, not a wait of up to the lock timeout. `FR-420` states the same. **The order has a cost, measured and accepted:** a writer that takes a reference to a collectable blob and then records an audit event for the same workspace, against a collector run that starts after its `put`, deadlocks with the collector. PostgreSQL aborted the collector (`40P01`) every time (a1 under audit-first, 11 runs: the collector aborted 11, the writer 0; the probe ran on 21 November at commit 6976f598 (the audit-lock-first commit as rebuilt) against a database copy; its command and outputs are quoted in the pull request's description, and only run (1) is a committed test, `test_a_writer_that_put_the_blob_and_then_audits_aborts_the_collector_and_loses_nothing`), the writer commits and keeps its reference, the collector deletes nothing, and the next run collects. No run, in either lock order, lost a write; `FR-420` lists the runs, and a database test holds this shape. The follow-up that would remove the abort, the collector taking its row locks without waiting, is #1969. The honest remainder is written in `FR-420`: the re-check covers an owner row committed while the delete runs, not a writer that takes no reference.
3. **A deadlock is a named conflict, and nothing is retried.** SQLSTATE `40P01` answers a route with `409 CONCURRENT_WRITE_RETRY` and fails a Job with that code, with `retryable` false: the published `JobError` contract says `retryable` decides whether the platform will try again, and nothing in the backend reads it or retries; the code carries the advice (corrected on #1888 by the maintainer, [comment](https://github.com/yes-404/gi-pricing-plan/issues/1888#issuecomment-6909502333)). The platform never re-runs a handler, so no side effect repeats; the caller sends the request or submits the Job again.
4. **A dry run is audited as `blob.garbage_collection_previewed`.** `blob.garbage_collected` stays for any run that is not a dry run, with an empty `deleted` list when it found nothing, so a count of it counts real runs and the `deleted` lists count deletions (clarified by the maintainer on #1895, [comment](https://github.com/yes-404/gi-pricing-plan/issues/1895#issuecomment-6909502642)); no behaviour changed.
5. **A census holds the writers of every owner place that a syntax tree shows.** `OWNER_WRITERS` in `platform/blobs.py` names each writer and how it takes its reference, and a test fails on a writer that is not listed, that takes none, or whose callers include a function nobody listed; a `**kwargs` row, a positional `.values(...)` argument that is not a dict literal or a computed `setattr` fails unless read by hand and listed with a reason (a positional dict literal is read like the keyword form). It reads `backend/src`, `backend/migrations`, `scripts` and `examples`. **What no syntax tree sees is read by hand at review:** raw SQL, a JSON subscript and a digest reached through a name the tree cannot resolve. One place is stated and not changed: a Job result's blob has no reference of its own while the Job row names it (carried to slice 3c).

## Consequences

- A change to the definer function needs a new migration and a new pin; a deployment whose function differs from the pin does not start.
- The collector cannot be run inside a caller's open transaction; the next slice's handler runs it outside one.
- A route or Job that loses a deadlock now says so with a code a client can branch on. The 500 and `JOB_HANDLER_FAILED` for it are gone.
- The audit trail has a second blob action; a reader of the old name sees only deletions.
