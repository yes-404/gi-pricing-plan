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

- **Status:** Accepted (front matter `active`). Accepted by the maintainer as first written on 2026-11-16 ([comment on #1504](https://github.com/yes-404/gi-pricing-plan/issues/1504#issuecomment-6909140793)). Decision 2 as amended, and the Addendum of 2026-11-22 and the Addendum of 2026-12-04, accepted by the maintainer on the date of the pre-read of the landing head: <acceptance-link>. Supersedes nothing. **Addendum 2026-11-22** (see Addendum): the count is advisory to the collector.
- **Deciders:** the maintainer, on the decision issues named below.
- **Decision issues:** #1550 (c) (the definer function), #1855 (v) (the collector's contract), #1888 option (d) (the deadlock), #1895 option (a) (the dry-run action).
- **Enacted by:** the pull request that adds this record (#1504 slice 3b-1). Part of #1504.

## Context

Slice 3a made the collector delete a blob in two statements under a per-digest advisory lock. The login role has no `DELETE` on `blobs`, so the delete needs a privilege the login role does not hold, and a collector that runs as that role needs a way to use it that the role cannot widen. Four questions were open: how the collector gets the privilege, what it does when a lock is held by its caller or when an owner row appears during its run, what a caller sees when PostgreSQL aborts a transaction as a deadlock victim, and how a dry run appears in the audit trail.

## Decision

1. **A `SECURITY DEFINER` function, `blob_gc_delete_unreferenced`, owned by the table owner, is the only way the login role deletes a `blobs` row.** It sets `search_path = pg_catalog, public, pg_temp`, refuses a cutoff less than one day old (`BLOB_GC_CUTOFF_TOO_RECENT`), and has three statements as first accepted (four since the Addendum of 2026-11-22): a row lock on the candidates; the delete of those that no owner place names (one `NOT EXISTS` over every owner place); and a re-check that no owner row for a deleted digest appeared, which rolls the run back (`BLOB_GC_OWNER_APPEARED`). `EXECUTE` is revoked from `PUBLIC` and granted to the login role. The function body's md5 is pinned in `db/immutability.py`, and the start-up check refuses a function whose text differs, so the definer function cannot be changed without a migration and a pin that name it.
2. **The collector's contract is stated and held by a lock timeout.** The caller holds no open transaction. The collector sets `lock_timeout` to a module constant (10 s, `GC_LOCK_TIMEOUT_S`, not a setting) before its statements; a held lock ends the run with `BLOB_GC_LOCK_TIMEOUT` (503) and not with a hang. **The collector takes the workspace's audit lock first** (`audit.lock_workspace`, after `lock_timeout` is set), then calls the function, then records its audit event with that lock already held, then commits (#1901): a held audit lock ends the run with `BLOB_GC_LOCK_TIMEOUT` before anything is selected or deleted, and what remains after the function's re-check is the audit insert and the commit round trip, not a wait of up to the lock timeout. `FR-420` states the same. **The order has a cost, measured and accepted:** a writer that takes a reference to a collectable blob and then records an audit event for the same workspace, against a collector run that starts after its `put`, deadlocks with the collector. PostgreSQL aborted the collector (`40P01`) every time (a1 under audit-first, 11 runs: the collector aborted 11, the writer 0; the probe ran on 21 November at commit 5073723d (the tree the probe ran on) against a database copy; its command and outputs are quoted in the pull request's description, and only run (1) is a committed test, `test_a_writer_that_put_the_blob_and_then_audits_aborts_the_collector_and_loses_nothing`), the writer commits and keeps its reference, the collector deletes nothing, and the next run collects. No run, in either lock order, lost a write; `FR-420` lists the runs, and a database test holds this shape. The follow-up that would remove the abort, the collector taking its row locks without waiting, is #1969. The honest remainder is written in `FR-420`: the re-check covers an owner row committed while the delete runs, not a writer that takes no reference.
3. **A deadlock is a named conflict, and nothing is retried.** SQLSTATE `40P01` answers a route with `409 CONCURRENT_WRITE_RETRY` and fails a Job with that code, with `retryable` false: the published `JobError` contract says `retryable` decides whether the platform will try again, and nothing in the backend reads it or retries; the code carries the advice (corrected on #1888 by the maintainer, [comment](https://github.com/yes-404/gi-pricing-plan/issues/1888#issuecomment-6909502333)). The platform never re-runs a handler, so no side effect repeats; the caller sends the request again. For a Job the message says only what holds for every handler (corrected 2026-12-04, #1901): the transaction that lost was rolled back, earlier steps of the Job may have committed, and what to check before it is submitted again, because a handler with more than one unit of work may have committed an earlier one.
4. **A dry run is audited as `blob.garbage_collection_previewed`.** `blob.garbage_collected` stays for any run that is not a dry run, with an empty `deleted` list when it found nothing, so a count of it counts real runs and the `deleted` lists count deletions (clarified by the maintainer on #1895, [comment](https://github.com/yes-404/gi-pricing-plan/issues/1895#issuecomment-6909502642)); no behaviour changed.
5. **A census holds the writers of every owner place that a syntax tree shows.** `OWNER_WRITERS` in `platform/blobs.py` names each writer and how it takes its reference, or why it takes none, and a test fails on a writer that is not listed, that takes none and gives no reason, or whose callers include a function nobody listed; a `**kwargs` row, a positional `.values(...)` argument that is not a dict literal or a computed `setattr` fails unless read by hand and listed with a reason (a positional dict literal is read like the keyword form). It reads `backend/src`, `backend/migrations`, `scripts` and `examples`. **What no syntax tree sees is read by hand at review:** raw SQL, a JSON subscript and a digest reached through a name the tree cannot resolve. One place is stated and not changed: a Job result's blob has no reference of its own while the Job row names it (carried to slice 3c).

## Consequences

- A change to the definer function needs a new migration and a new pin; a deployment whose function differs from the pin does not start.
- The collector cannot be run inside a caller's open transaction; the next slice's handler runs it outside one.
- A route or Job that loses a deadlock now says so with a code a client can branch on. The 500 and `JOB_HANDLER_FAILED` for it are gone.
- The audit trail has a second blob action; a reader of the old name sees only deletions.

---

## Addendum — 2026-11-22: the count is advisory, and what names a blob

**This addendum does not change the decision** and does not supersede the ADR. It states what a blob's reference count is to the collector, and records what was added to the function and its checks before the function is released.

- **The count is advisory to the collector.** The application role can write `blobs.ref_count`. The function therefore does not rely on it: it uses the count to choose the rows it locks and considers, and a place's name decides. The function deletes a blob only if no owner place, no edge (`blob_edges`) and no pin (`blob_pins`) names it, whatever its count holds. What remains of the count is the work a writer does to keep a blob out of the candidate set; it is no longer what keeps a blob that a place names.
- **The function has four statements, not three.** The first looks for a blob created before the cutoff that holds a count above zero and that no place names. If it finds one, the function holds it: it never collects that blob, collects everything else in the run, and returns the held digests instead of raising (a raise would roll back the rest of the run). The collector then ends the run with `BLOB_GC_UNNAMED_BLOB` (500), carrying the digests, so the Job is seen as failed and names what needs a decision. A blob younger than the cutoff is outside this check (corrected 2026-12-04: a `put` of bytes already stored keeps the blob's earlier creation time, so a counted blob older than the cutoff that no place names yet is held. For a new blob the age floor is what protects it, not a same-transaction rule: four kinds of blob are named by a row that commits later (a rate-table diff document and a score batch summary by the Job row at its transition; a cell-diff manifest by the Job row; a score batch output by an edge the handler's last unit of work records), and each is outside the first statement while younger than the cutoff, at least one day). A held blob stays held, and each later run ends with the code, until a place names it or its reference is released.
- **A census of the kinds of blob the platform writes** (`BLOB_KINDS`, `test_blob_kind_census.py`) lists each kind with the place that names it. A rate-table cell-diff chunk and a score batch output are named by an edge, because no query can read a name held inside another blob's body.
- **`EXECUTE` is granted to the application role** (`gip_app`), of which the login role is a member (migration `b7e4c2a91d36`: every grant goes to `gip_app`); Decision 1 says the login role. The start-up check reads every non-system schema and compares the function's body, `search_path`, owner and exact privileges (`EXECUTE` for the owner and the application role only, `PUBLIC` revoked, nothing grantable), and refuses a second function of the name in any schema; a change to any of these needs a migration.

| Residual risk | Now specified as |
|---|---|
| The application role can write a count | `07` FR-420, clause 2026-11-22: the count is advisory; a place's name decides |
| A blob named only from inside another blob | `blob_edges` (`07` FR-420, clause 2026-11-22) and the census `BLOB_KINDS` |
| A counted blob that nothing names | the function's first statement holds it; the run ends with `BLOB_GC_UNNAMED_BLOB` |
| The function's grants, owner or a second copy of it | the start-up check, one test for each: `test_blob_gc_function.py` |

Evidence: `backend/tests/test_blob_kind_census.py`, `backend/tests/test_blob_gc_function.py`, `backend/tests/test_blob_edges.py`.

---

## Addendum — 2026-12-04: the release guard and the collector read different lists, and four corrections

**This addendum does not change the decision.** It states which list each rule reads, and corrects four sentences of this record and of `07` FR-420, as the pull request that enacts it found them.

- **Two lists, one rule each.** The release guard (`blobs.release`, which refuses a release that reaches 0 while a place names the blob) reads the places whose writers take a reference (`BlobOwner.takes_reference`, true unless a place says otherwise). The collector's function reads every place in `BLOB_OWNERS`. The places whose writers take none are a model spec's loss-treatment evidence blob, a peril structure's large-loss evidence blob, a transparency artifact's two blobs, a diagnostics payload's two blobs and `blob_pins`: the function keeps what they name by reading them. A test holds the two lists apart.
- **Corrections, with the sentence replaced.** (1) Decision 3, "the caller sends the request or submits the Job again", said the same of a Job as of a request. (2) Decision 5 said a test fails on a writer "that takes none"; it fails on one that takes none and gives no reason. (3) Decision 1 said the delete takes "one `NOT EXISTS` per owner place"; it is one `NOT EXISTS` over every owner place. (4) The Addendum of 2026-11-22 said a blob between its `put` and its naming row "is not held"; a `put` of bytes already stored keeps the earlier creation time, so such a blob can be held.

