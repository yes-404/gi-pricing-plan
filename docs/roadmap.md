# Roadmap

**Status:** draft · **Derived from:** the Phase 0 specification suite, not from `CLAUDE.md`
§9 alone. Where this document and `CLAUDE.md` §9 differ, §9 is authoritative and the
difference is flagged as a recommendation for the maintainer to accept or reject.

---

## 1. How to read this

`CLAUDE.md` §9 fixes five phases. This roadmap adds what the specs now make computable:
the **build order forced by module dependencies**, the **things that cannot be retrofitted**
and therefore must land earlier than their owning phase, the **decisions that gate each
phase**, and where the **effort is actually concentrated**.

Three things this document deliberately does not do:

- It does not re-order or rename the phases. That is `CLAUDE.md` §9's call.
- It does not give dates. Sizing is relative and the assumption is stated in §10.
- It does not resolve open questions. It says *which* ones block *what*, so you can answer
  them in the order that unblocks work, rather than all 46 at once.

*SHA-citation convention, dated 2026-08-25 (WK-664 decision maker):* slice records cite commits by 7-hex abbreviation. A citation written before this date may name the **pre-squash worktree tip** — a commit that resolves only in the worktree where the slice was built, never in a fresh clone; **34 such citations stood at the time of this note**. Each cited commit was an ancestor of its slice's branch tip, and a squash merge preserves the tip's tree, so the cited change is present in the landed commit unless a later commit on the same branch reverted it. The landed commits, by slice: offset `e36e5d0` (#126), custom metrics `8cac13f` (#122), profile `667c8fe` (#113), top levels `9c30182` (#115), EBM `c2c54a6` (#129), W32-8 `946725f` (#157), W32-7 `60f6e46` (#164), the WK-692 closure record `c024f3e` (#161). Alembic revision ids (`9e4c7b21fa08`, `c9d0e1f2a3b4`, `a1b2c3d4e5f6`, `d0e1f2a3b4c5`, `c3d4e5f6a7b8`, `e1f2a3b4c5d6`, `82edffbe1dce`) are migration ids under `backend/migrations/versions/`, not git objects — they resolve in the migration history, not in git; a UUID fragment (`01a018f2`) is a test-assertion value. The class is enumerable: sweep this document for 7-40-hex tokens and test each with `git merge-base --is-ancestor` against `origin/main`.

Plan-ledger SHA-citation convention, dated 2026-08-26 (WK-664 decision maker): the 2026-08-25 note rules the roadmap; docs/plans/ ledgers predate it and are frozen, so the same rule extends to them. A ledger may cite a pre-squash worktree SHA — it resolves in the object store with its subject verbatim but fails an ancestry check against main; verify by subject, never by merge-base. The sweep of 2026-08-26 measured 162 non-matching facts across all shipped plans, the dominant class exactly this. A failed ancestry check is expected, never a defect.

---

## 2. Where the project is

| | |
|---|---|
| **Phase 0 (Specification)** | Closed 2026-08-14 — 8 specs, 5 workflows, 5 ADRs, 31 contracts; `scripts/audit-docs.py` prints the current requirement count, which changes whenever an implementation proves the spec wrong |
| **Blocking Phase 1** | **Nothing.** All seven of Track C's decisions are taken — the last six (OQ-MODEL-1, 2, 4, 5, 6, 7) on 2026-08-15. What remains open gates Phase 2 or later (§10) |
| **Code written** | Each phase section's `status:` line is the authority (`## P1a`, `## P1b`, `## P2` below). This row does not restate it, because a restated status goes stale (RFC-756). *Pointer since 2026-09-28, item E11.* |
| **Current phase** | **P3 — Governance**, from 2026-11-11, when Phase 2 closed (`## P2`'s dated line of that date; `CR-2110`). *Row added 2026-11-11 by the planner in the P2-close docs batch, on the maintainer's entry "2026-11-11 10:58:58 GMT" (`to-lead.md`), item (2)(c): "the current phase stated as P3". `CLAUDE.md` §0 says the current phase is "`docs/roadmap.md` §6's to state"; this document's `## 6.` is the Phase 1 split, so the statement is here and at `## P3`, and `CLAUDE.md` is not edited (the same entry, (2)(e)).* |

The remaining Phase 0 work is a **decision backlog, not a writing backlog**. Every open
question already carries options, trade-offs, and a recommendation.

---

## 3. Before Phase 1 — the on-ramp

Three tracks that can run concurrently and mostly do not need each other.

### Track A — Skills research · **CLOSED 2026-08-14**

Track A is closed. **Not because every question was answered** — three were not — but
because **nothing left in it belongs in it**. Each unfinished fragment turned out to be
build work, an acceptance test, or a spike, and has been re-homed to where it will actually
get done. A research track that keeps items it cannot discharge is a parking lot.

Evidence: [`research/track-a-findings.md`](research/track-a-findings.md).

| # | Item (`skills-map.md` §7) | Outcome |
|---|---|---|
| 1 | Custom objectives end to end | **Partly closed.** SymPy derivation ✔ (F2) and XGBoost `base_margin` ✔ (F5) verified empirically; the certification design was found *wrong* and rewritten (F3 → FR-147, FR-148, FR-149). Two fragments re-homed ↓ |
| 2 | ZEN Engine decimal semantics | **Closed** ✔ — `rust_decimal`, ADR-706 confirmed, OQ-614 decided (F1) |
| 3 | glum standard errors | **Closed** ✔ — `std_errors()`/`covariance_matrix()` confirmed to exist (F8) |
| 4 | Polars at 10 M+ rows | **Partly closed.** Streaming-engine status and an open group-by memory regression found (F10), validating ADR-707's split. Benchmark re-homed ↓ |
| 5 | Pydantic v2 → JSON Schema | **Closed** ✔ — discriminated unions confirmed, and a `Decimal` gap found that would let a lossy payload satisfy the contract (F6/F7) |
| 6 | Vue Flow custom nodes | **Documentation only.** `isValidConnection`, node memoisation, Web Workers (F12). Re-homed ↓ |
| 7 | Low-latency Python serving | **Documentation only**, but actionable: Pydantic costs ~1 ms of the 50 ms budget → NFR-502 (F11). Re-homed ↓ |

#### Re-homed, not dropped

| Fragment | New home | Why there |
|---|---|---|
| Restricted AST parser for the expression grammar | ~~**Phase 1, WK-661**~~ **Split, corrected 2026-08-22: the parser landed in Phase 1 WK-660; `02` §4.6's grammar is Phase 2 WK-690** | Both halves of the original sentence turned out to be about different things, which is why this row could sit here contradicting §7 for a week. **The parser**: `pricing_core.data.expressions` was built for `01` FR-36 in **WK-660**, and translates to Polars rather than sandboxing `eval` — the risk this fragment was really about, discharged early and by another workstream. **The grammar this row names**: `02` §4.6 is `expression` custom objectives, sent to **Phase 2, WK-690** by OQ-573 on 2026-08-15 — the same §4.6 that WK-690's own row in §7 lists as carried over, so `roadmap.md` handed one spec section to two different phases. FR-144 and FR-95 are unevidenced today and owned by WK-690 by recorded verdict, so WK-661 never owed this row anything. It was stale from the day OQ-573 was decided, and is struck rather than deleted because an on-ramp fragment that was re-homed twice is the record of how the estimate moved. *Believed on the day:* nothing left to research|
| LightGBM `init_score` symmetry | ~~Spike S3~~ **run 2026-08-14** | Symmetric at fit, **asymmetric at scoring** — `predict()` has no offset parameter. Now FR-129 (F13) |
| Polars 10 M-row benchmark | **Phase 1, WK-660 acceptance** | It is NFR-465/467, measured against real data — an acceptance test, not reading |
| Vue Flow depth | **Phase 2 on-ramp, WK-675** | Does not block Phase 1; belongs with the DAG designer it serves |
| Low-latency measurement | **Spike S2** / Phase 2 WK-671 | Already partly discharged into NFR-502; the rest is measurement |

#### What Track A cost and returned

Four executable spikes. It closed one open question, **found two specification defects**
that would otherwise have surfaced in Phase 1 as confusing failures, and **corrected one
fabricated figure** presented as a measurement. That last one is the strongest argument for
running research against a spec rather than reading about it.

**Practice items** (`skills-map.md` §8–§9) were never in scope for Track A as *research* —
they are working habits, several already exercised: requirement traceability, audit
automation, and the walking-skeleton framing that produced §5 below. They stay live as
practice, not as an open task.

### Track B — Spikes that need code

**Track A research (2026-08-14) has already run four spikes** and closed the substance of
S1 — see [`research/track-a-findings.md`](research/track-a-findings.md). Remaining:

| Spike | Question | Why it cannot wait |
|---|---|---|
| ~~**S1**~~ ✔ **CLOSED 2026-08-14** | FR-273/274/276 | Engine arithmetic is exact — but the **Python binding has no decimal type**, so F1's "workaround not required" was wrong. Money now crosses as integer minor units. Also found: `log`/`sqrt` don't exist in ZEN (the old requirement guarded nothing), while **division by zero returns `null` silently**. |
| ~~**S2 — `exact`-mode GBM latency**~~ ✔ **CLOSED 2026-08-14** | OQ-615 | **Comfortably viable** — p99 1.09 ms, ~2 % of the 50 ms budget. OQ-575 stays a real design choice rather than being forced. `nthread=1` per request (NFR-501). *(WK-668 re-measured 2026-08-27: p99 1.626 ms — see NFR-501/OQ-615.)* |
| ~~**S3 — LightGBM `init_score`**~~ ✔ **CLOSED 2026-08-14** | FR-129 | The assumption was **half wrong**: symmetric at fit time, but `Booster.predict()` has no offset parameter at all, so a scoring path ported from XGBoost silently omits the offset entirely. Fixed as FR-129 (F13). |

**All three spikes are now closed.** Every one changed the specification; none confirmed
its assumption unchanged — which is the argument for having run them rather than reasoned
about them.

### Track C — The decision backlog, sequenced

**All four Phase 1a gates were decided on 2026-08-14** — Apache-2.0, Celery, fit-time
large-loss treatment, and full-snapshot ingestion. **The three 1b gates are now decided too** —
OQ-546 on 2026-08-14, OQ-573 and OQ-579 on 2026-08-15. Nothing in this
table blocks work:

| Question | Gates | Why it blocks |
|---|---|---|
| **OQ-640** Celery vs a transactional Postgres queue | **1a** ✔ *decided* | Job submission is in the first sprint, and transactional enqueue interacts directly with the audit rule (`06` R2) |
| **OQ-557** large-loss capping: dataset or model? | **1a** ✔ *decided* | It *is* the 1a/1b boundary — deferring it makes it a contract change rather than a decision |
| **OQ-558** append ingestion vs full snapshots | **1a** ✔ *decided* | WK-660, and only if the first real dataset is large enough that full snapshots hurt |
| **OQ-541** project licence | **1a** ✔ *decided* | Blocks nothing technically; blocks every external contribution and the public-repo story |
| **OQ-573** expression objectives in 1b? | **1b** ✔ *decided 2026-08-15* | Templates only in Phase 1; expressions in Phase 2 (FR-150/151). The AST parser turned out to be built already — WK-660 needed it for `01` FR-36 — so what left WK-661 is the SymPy derivation and the gradient/hessian compilation target |
| **OQ-579** credibility standard | **1b** ✔ *decided 2026-08-15* | Both, limited fluctuation as the default, recorded per grouping (FR-106) — so WK-661 builds two methods rather than choosing one. **Both are built as of 2026-08-22**: limited fluctuation shipped 2026-08-15, Bühlmann–Straub in the audit-remediation slice, which found it had been refused at runtime for a week with the refusal test marked FR-105 rather than FR-106 — so `scope-audit.py` credited the wrong requirement and the gap read as covered |
| **OQ-546** notebook escape hatch | **1b** ✔ *decided 2026-08-14* | Client library in Phase 1; embedded notebooks revisited in Phase 4 |

The four marked **1a** are the ones that actually gate the start of work. The other 39
can wait for the phase that needs them (§10).

---

### Outstanding work — consolidated

Everything still open before Phase 1a can start, in one place. Tracks A–C above explain
*why*; this is the list. The **Gates** column shows which half of Phase 1 each blocks.

| # | Task | Kind | Owner | Blocks |
|---|---|---|---|---|
| ~~1~~ | ~~**OQ-541**~~ ✔ — project licence | decision | maintainer | **1a** — public contribution, not code |
| ~~2~~ | ~~**OQ-546**~~ ✔ — notebook escape hatch | decision | maintainer | **1b** — decided 2026-08-14: client library |
| ~~3~~ | ~~**OQ-640**~~ ✔ — Celery vs a transactional Postgres queue | decision | maintainer | **1a** — WK-658, first sprint |
| ~~4~~ | ~~**OQ-557**~~ ✔ — where large-loss capping lives | decision | maintainer | **1a** — it *is* the 1a/1b boundary; a contract change if deferred |
| ~~5~~ | ~~**OQ-558**~~ ✔ — append ingestion vs full snapshots | decision | maintainer | **1a** — WK-660, only if the first dataset is large |
| ~~6~~ | ~~**OQ-573**~~ ✔ — do expression objectives ship in Phase 1b? | decision | maintainer | **1b** — decided 2026-08-15: templates only, expressions in Phase 2 |
| ~~7~~ | ~~**OQ-579**~~ ✔ — credibility standard | decision | maintainer | **1b** — decided 2026-08-15: both, limited fluctuation by default |
| ~~8~~ | ~~**S3** — LightGBM `init_score`~~ ✔ **done** | spike | — | Closed. Found a real asymmetry → FR-129 |
| ~~9~~ | ~~**Phase 1 split** — accept or reject 1a/1b~~ ✔ **ACCEPTED 2026-08-14** | decision | maintainer | Now the plan; `CLAUDE.md` §9 updated |

**Not blocking Phase 1, but do not lose them:**

| Task | Kind | Due |
|---|---|---|
| ~~**1 Phase-2 decision (OQ-632)**~~ ✔ **none left** | decisions | Before Phase 2. Was five: OQ-615 decided by spike, OQ-575 on 2026-08-17, and OQ-576, OQ-584, OQ-616, OQ-617, OQ-619 and OQ-642 all on 2026-08-18. **OQ-632 is correctly the last one standing** rather than the one nobody got to: it asks whether an `expression` Custom Objective needs an authoring permission distinct from `model:fit`, and `expression` objectives are themselves Phase 2 — deciding it against the template catalogue would be deciding it against the wrong artifact. **Deferred 2026-08-18 with a trigger rather than left open**: `06` FR-366 makes answering it a precondition of lifting `expression_objectives_enabled`, so WK-690 cannot ship the capability without closing it |
| Sustained-load test at 200 rps (S2 measured per-request only) | test | Phase 2 WK-671 |
| ~~6 Phase-3~~ ✔ *all decided 2026-08-18* · 11 Phase-4 · 5 any-time decisions still open | decisions | Per gate (§10) — OQ-MODEL-2, 4, 6, 7 and OQ-540 and 6 all came off this list on 2026-08-15 |
| Vue Flow depth · Polars benchmark · AST parser | re-homed from Track A | Within their phases |

**Nothing in the document suite is outstanding.** Specs, workflows, ADRs, contracts and the
audit are complete and passing; the remaining Phase 0 work is entirely decisions and
spikes — **nothing before 1a can start** — all four gating decisions were made on 2026-08-14. Three decisions remain before 1b, and the spike backlog is empty.

---

## 4. Build order, and why it is not negotiable

`00-overview.md` DEP-1 fixes the dependency direction:

```
PLAT ──▸ GOV ──▸ DATA ──▸ MODEL ──▸ RATE ──┬─▸ OPT
                                            └─▸ MON
```

A module never imports from a module to its right. Two consequences worth internalising:

- **`MON` cannot be built before `RATE`**, because it consumes production traces. Any
  attempt to start monitoring early produces a system monitoring nothing.
- **`OPT` needs both `MODEL` (demand models) and `RATE` (batch scoring, baseline pricing)**,
  which is why it sits in Phase 4 despite being conceptually independent.

---

## 6. Phase 1 — split into 1a and 1b · **accepted 2026-08-14**

> The split recommended here was **accepted by the maintainer on 2026-08-14** and is now
> the plan, not a proposal. `CLAUDE.md` §9 updated to match.
>
> **Why it was accepted:** Phase 1 as originally scoped was ~47 % of the platform's
> requirement surface with no intermediate demo — the single most likely place for the
> project to stall. The split falls on the existing `DATA` / `MODEL` module boundary, so it
> costs nothing structurally, and it buys a working demo months earlier plus an honest
> checkpoint on whether the validation design survives contact with real data.
>
> **A second benefit emerged on splitting the decision gates:** only **4** of the 7 Phase 1
> decisions block 1a. Work can start once four questions are answered, not seven.

## P1a — Data Workbench
status: closed
opened: 2026-08-14
target: ~
gates: ~
exit criteria: ~
works: WK-657, WK-658, WK-659, WK-660, WK-663, WK-666, WK-667

*Status set to `closed` 2026-09-28 (item E11 in the deputy's OQ-stream entry; Maintainer decision by delegation (deputy, on the maintainer's instruction of 2026-09-28 11:24 BST), 2026-09-28 11:33:12 BST). The authority is the exit demo's acceptance on 2026-08-15, recorded in the Phase 1a status table below and in `CR-717` (`kind: phase`). The header had been left `active`.*

### WK-657 — Repo foundations: `uv` workspace, `model-schema`, `pricing-core` skeleton, CI with import-linter contract (ADR-703), docker compose

```yaml
id: WK-657
family: work
title: Repo foundations: `uv` workspace, `model-schema`, `pricing-core` skeleton, CI with import-linter contract (ADR-703), docker compose
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 207): Repo foundations: `uv` workspace, `model-schema`, `pricing-core` skeleton, CI with import-linter contract (ADR-703), docker compose | — | **Closed 2026-08-14** — see the status table below

From “Phase 1a status” (line 218): Repo foundations | ✔ **closed 2026-08-14**

From “Workstreams” (line 331): Repo foundations: `uv` workspace, `model-schema`, `pricing-core` skeleton, CI with import-linter contract (ADR-703), docker compose | — | **Closed 2026-08-14** — see the status table below


### WK-658 — Platform core: jobs, blobs, settings, OIDC auth, health, tracing

```yaml
id: WK-658
family: work
title: Platform core: jobs, blobs, settings, OIDC auth, health, tracing
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 208): Platform core: jobs, blobs, settings, OIDC auth, health, tracing | WK-657 | **Closed 2026-08-14** — ~35 of 61 `PLAT` requirements

From “Phase 1a status” (line 219): Platform core — jobs, blobs, settings, auth, health, tracing | ✔ **closed 2026-08-14** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Workstreams” (line 332): Platform core: jobs, blobs, settings, OIDC auth, health, tracing | WK-657 | **Closed 2026-08-14** — ~35 of 61 `PLAT` requirements


### WK-659 — Governance write path: audit log + hash chain, RBAC enforcement, approval state machine

```yaml
id: WK-659
family: work
title: Governance write path: audit log + hash chain, RBAC enforcement, approval state machine
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 209): Governance write path: audit log + hash chain, RBAC enforcement, approval state machine | WK-657, WK-658 | **Closed 2026-08-14** — §5 skeleton only, no governance UI

From “Phase 1a status” (line 220): Governance write path — audit log, RBAC, approval state machine | ✔ **closed 2026-08-14** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Workstreams” (line 333): Governance write path: audit log + hash chain, RBAC enforcement, approval state machine | WK-657, WK-658 | **Closed 2026-08-14** — §5 skeleton only, no governance UI


### WK-660 — Data: sources, ingestion, preparation recipes, parquet, profiling, the four validation layers + built-in rule catalogue, reference tables

```yaml
id: WK-660
family: work
title: Data: sources, ingestion, preparation recipes, parquet, profiling, the four validation layers + built-in rule catalogue, reference tables
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 210): Data: sources, ingestion, preparation recipes, parquet, profiling, the four validation layers + built-in rule catalogue, reference tables | WK-658, WK-659 | **Closed 2026-08-15** — 48 of **50** `DATA` requirements (the row's "49" predates FR-34), 28/28 endpoints, 38/38 catalogue rules

From “Phase 1a status” (line 221): Data — ingestion, preparation, validation, profiling, reference data | ✔ **closed 2026-08-15** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Workstreams” (line 334): Data: sources, ingestion, preparation recipes, parquet, profiling, the four validation layers + built-in rule catalogue, reference tables | WK-658, WK-659 | **Closed 2026-08-15** — 48 of **50** `DATA` requirements (the row's "49" predates FR-34), 28/28 endpoints, 38/38 catalogue rules


### WK-663 — Frontend — app shell, dataset views, validation report view

```yaml
id: WK-663
family: work
title: Frontend — app shell, dataset views, validation report view
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 211): Frontend: app shell, dataset views, **validation report view** | WK-660 ✔ | **Closed 2026-08-15** — all **7** of `01` §5.3's views, 75 frontend tests

From “Phase 1a status” (line 223): Frontend — app shell, dataset views, validation report view | ✔ **closed 2026-08-15** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)


### WK-666 — freMTPL2 data seed — the demo dataset through the real Job path

```yaml
id: WK-666
family: work
title: freMTPL2 data seed — the demo dataset through the real Job path
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a status” (line 222): freMTPL2 data seed — the demo dataset through the real Job path | ✔ **closed 2026-08-15** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)


### WK-667 — Demo entrance — one command to a browser, with a derived guide

```yaml
id: WK-667
family: work
title: Demo entrance — one command to a browser, with a derived guide
status: closed
created: 2026-08-14
owner: maintainer
phase: P1a
```

From “Phase 1a — Data Workbench” (line 212): **The demo entrance** and its derived guide | WK-663 ✔, WK-666 ✔ | **Closed 2026-08-15** — FR-408/409. Split from WK-665 for the same reason WK-666 was: the entrance needs no modelling, and Phase 1a's exit demo needs the entrance

From “Phase 1a status” (line 224): Demo entrance — one command to a browser, with a derived guide | ✔ **closed 2026-08-15** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)


**Goal:** ingestion, preparation, the four-layer validation gate, profiling, reference data
— everything up to a dataset that is fit to model on.

**Demo-able outcome:** an actuary loads freMTPL2, watches validation **fail on a real
problem**, fixes the preparation recipe, acknowledges a warning with a justification, and
drives the version to `validated` — with the report and profile visible. This is
`WF-698` phases A–B end to end.

> **The loop itself passes as of WK-660's close (2026-08-15)**, in
> `backend/tests/test_data_jobs.py::test_the_failure_loop_then_validated`: a file with a
> negative exposure is ingested, validation fails on it, promotion is refused, the *data*
> is fixed rather than the verdict, and the new version reaches `validated` — after which
> `fittable_or_refuse` opens for it and still refuses the first. What Phase 1a still owes
> the demo is the screen (WK-663) and freMTPL2 itself (WK-665); the machinery under both is done.


#### Phase 1a status

| WS | Scope | Status |
|---|---|---|
| ~~**Exit demo**~~ ✔ | Phase 1a's exit criterion exercised through `/demo` | ✔ **accepted 2026-08-15** — one command to a served page in 27 s, the failure loop on real data, two defects found. Exercised over HTTP by Claude; the maintainer accepted without driving it, deferring hands-on testing until more functionality exists |
| ~~**Exit gate**~~ ✔ | FR-40 (ingestion refuses a `direct_identifier` column) · FR-43 (append-only triggers on `validation_reports`, `profiles`, `validation_acknowledgements`) | ✔ **delivered 2026-08-15** — five injections, five caught. `blobs` left the list when building it proved it could not be append-only; the requirement was corrected rather than the table dropped |

#### Phase 1b status

| WS | Scope | Status |
|---|---|---|
| ~~**Exit demo**~~ ✔ | Phase 1b's exit criterion — the core `WF-698` journey (dataset → factors → GLM + GBM fits → comparison → approval → rating version) — exercised over HTTP; bandings, Peril Structure and reconciliation are recorded as Phase 2 | ✔ **accepted 2026-08-27** — scripted HTTP run of the journey with the postconditions verified in **90 s** (NFR-529: < 300 s); one approved model, approved rating version `model:fremtpl2-glm-04da49@1`, comparison artifact present. See [`docs/closures/CR-00821-phase-1b-exit-demo-uat-acceptance-record.md`](closures/CR-00821-phase-1b-exit-demo-uat-acceptance-record.md); the UI is available for hands-on driving |
| ~~**Phase 1b**~~ ✔ | Modelling Workbench — `WF-698` end to end on freMTPL2 | ✔ **closed 2026-08-27** — exit criterion (the core `WF-698` journey over HTTP) met and the demo UAT signed off. See [`docs/closures/CR-00822-phase-record-1b-modelling-workbench.md`](closures/CR-00822-phase-record-1b-modelling-workbench.md) and [`docs/findings/register.md`](findings/register.md) |

Closing a workstream follows `CLAUDE.md` §13 and the `close-workstream` skill: every
deliverable re-verified against its row above, the gate run locally, each new check proven
to fail on broken input, NFRs measured against their budget, and what was *not* delivered
stated explicitly. A closure record without those is an assertion, not evidence.

**And a plan review runs at the same moment** (`CLAUDE.md` §14, from `RFC-711` accepted
2026-08-15). §13 asks whether a workstream did what it said; §14 asks whether the plan still
says the right thing — omission, skills drift, document drift, and whether the remaining
phases are cut in the right place. It runs at **each workstream close and again before a
phase's exit demo**, and its output is a proposal on this page, never an edit made on its own
authority.

~~Two~~ **Three** runs so far: [review 1](#plan-review-1--at-w6as-close-2026-08-15) at
WK-663's close, [review 2](#plan-review-2--at-w7bs-close-and-before-phase-1as-exit-demo-2026-08-15)
at WK-667's close and before the exit demo, and
[review 3](#plan-review-3--at-w5s-close-2026-08-22) at WK-661's close. Each proposal carries its
own maintainer acceptance line; two of review 2's are still pending, and **all of review 3's
are**.

After this has run twice the procedure becomes `.claude/skills/phase-review` (`CLAUDE.md`
§14). It has now run twice — ~~writing that skill is the outstanding item.~~ **and the skill
was written the same day, 2026-08-15, in PR #66 — by the very commit that added this
sentence** (`1ab7b1b`, which added `.claude/skills/phase-review/SKILL.md` at 112 lines
alongside review 2 below). *(Corrected 2026-08-22, the audit-remediation slice.* The sentence
was not overtaken by later work; it was **false when committed**, because it described the
state at the top of the PR that closed it and nobody re-read it at the bottom. Kept and
struck rather than deleted: a claim of outstanding work that shipped inside its own fix is
exactly what §13 rule 2 is about — "exists" and "works" are different claims, and so are
"planned" and "done".*)


## Historical record

The closure records, plan reviews and the retrofit-impossible list moved to `docs/audit/` on 2026-08-27 (RFC-813). This page is the forward-looking plan; the archive is at [`docs/findings/README.md`](findings/README.md).

## P1b — Modelling Workbench
status: closed
opened: 2026-08-14
target: ~
gates: ~
exit criteria: ~
works: WK-661, WK-662, WK-664, WK-665, WK-692

*Status set to `closed` 2026-09-28 (item E11 in the deputy's OQ-stream entry; Maintainer decision by delegation (deputy, on the maintainer's instruction of 2026-09-28 11:24 BST), 2026-09-28 11:33:12 BST). The authority is the phase's acceptance as closed on 2026-08-27, recorded in `CR-822`. The header had been left `active`.*

### WK-661 — Modelling: factors, bandings, groupings, glum GLM, XGBoost, diagnostics, transparency artifacts, custom objective templates

```yaml
id: WK-661
family: work
title: Modelling: factors, bandings, groupings, glum GLM, XGBoost, diagnostics, transparency artifacts, custom objective templates
status: closed
created: 2026-08-14
owner: maintainer
phase: P1b
```

From “Phase 1b status” (line 232): Modelling workbench — model detail, comparison, diagnostics, transparency, objective library, perils, factors | ✔ **closed 2026-08-22** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Phase 1b — Modelling Workbench” (line 283): Modelling: factors, bandings, groupings, glum GLM, XGBoost, diagnostics, transparency artifacts, custom objective **templates only** | WK-660 (1a) | **Closed 2026-08-22** — 110 built · 10 declared-and-refused-by-name · 16 unevidenced with a verdict, of 136; 41/41 endpoints. See [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md). Every `MODEL` requirement — the largest single workstream in the project; `scope-audit.py MODEL` counts them, and per plan review 3's question 5 (accepted 2026-08-22) that is now the only place a reader should take a count from. **Started 2026-08-15**: ~~twenty-two~~ **twenty-eight** slices in — the GLM spine, bandings and groupings, the factor workbench, diagnostics, spec validation, the model lifecycle, model comparison, `WF-698`'s citation audit, gradient boosting with its transparency artifact, `WF-698` driven end to end, peril structures with their reconciliation, interaction factors, backtests, prediction, custom objectives, FR-44's artifact triggers, the profile contract, `top_levels`' exposure per level, the exact-decimal refusal of a float, paired quantile models, the GLM approximation as a Model (FR-137, FR-141 — measured at +0.26 s / ~7 % against a **single-factor** fixture; type-III diagnostics refit the surrogate once per factor, so this does not bound a multi-factor model, and `type_iii=False` is the lever if that ever bites, not pulled without the maintainer), and **custom metrics** (FR-154/155/157/159/160/162 — a Custom Metric reaches `approved` on the same lifecycle and grammar as a Custom Objective, `GbmSpec.eval_metrics` is now honoured rather than merely declared, and MODEL's endpoint axis closed at **40 of 40**, the first module in this repository to publish every declared endpoint), **regularisation and cross-validation** (FR-112/182), **Tweedie power by profile likelihood** (FR-114), **offset from another model** (FR-116), **EBM via interpret-core** (FR-140) and **GBM declared weights with the dropped eval metric record** (FR-111/161), and **the audit-remediation slice** (2026-08-22, this one); see the slice records in [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md). *(The count said eighteen and omitted the exact-decimal slice, which had already landed as PR #116; corrected 2026-08-19 by the paired-quantile slice.)* *(It went stale the same way again and is corrected 2026-08-22 by the audit-remediation slice: five slices — regularisation/CV (#124), Tweedie (#125), offset (#126), EBM (#129) and GBM weights (#130) — landed between 08-21 and 08-22 with the count left at twenty-two, while this file's own newest record already called itself "the twenty-seventh slice". Both stale values are kept. **The mechanism is the same both times and is worth naming rather than re-fixing:** a slice's PR strikes its row in the outstanding-work table and stops there, and this count is a second place nothing reconciles against that table — #116 did it, then #124 and #125 did it again. The same mechanism left the buildable-slice counter at one when every row beneath it was struck, and left six verdicts stale in the diagnostics slice's table. **A slice updates the row that describes itself; every other place that counts slices is unowned.** The count is of **numbered** slices, so the three decision-only records of 2026-08-18 (PRs #106, #107, #108) have records and no number and have never been in it.)* **The prediction slice (PR #102, 2026-08-18) landed without a slice record** — the omission is recorded here rather than reconstructed from the diff; what it found is in `02`'s dated notes — FR-195, OQ-585 and OQ-586, plus the `inverse`-link resolution at §3.4 — and in `.claude/skills/python-test`. **Scope set by the 2026-08-15 decisions:** templates only, with the certification machinery built here (FR-150/151); both credibility methods, not one (FR-106); SHAP interaction *suggestions* (FR-135); the complexity diagnostic and its optional gate (FR-185); paired quantile models as the only GBM interval (FR-198/199). **WK-661 also finishes `WF-698`, and has**: the citation audit and the journey test landed 2026-08-17, and on 2026-08-18 the peril-structure and interaction slices drove the last three pinned steps, so FR-19(ii) for `WF-698` is **delivered** — the first of the five journeys. **The closure slice (2026-08-22) is the last, and the count above is deliberately not incremented to twenty-nine**: plan review 3's question 5 was accepted the same day, and adding a fourth hand-written count to the file whose staleness prompted the proposal would be the clearest possible way to ignore it. The slice records in [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md) are the list; `scope-audit.py` is the count

From “Workstreams” (line 335): Modelling: factors, bandings, groupings, glum GLM, XGBoost, diagnostics, transparency artifacts, custom objective templates | WK-660 | **Closed 2026-08-22** — 136 in scope at close, of which 110 built. All ~~**124**~~ `MODEL` requirements — the largest single workstream. *(Re-derived 2026-08-22 with `scope-audit.py MODEL`; the row said 78, the count when it was written. Requirement ids only ever accumulate — §5 — so a number written once goes stale by construction rather than by error.)*


### WK-662 — Frontend: app shell, dataset views, **validation report view**, **factor workbench**, model detail, diagnostics

```yaml
id: WK-662
family: work
title: Frontend: app shell, dataset views, **validation report view**, **factor workbench**, model detail, diagnostics
status: retired
created: 2026-08-14
owner: maintainer
phase: P1b
```

From “Workstreams” (line 336): Frontend: app shell, dataset views, **validation report view**, **factor workbench**, model detail, diagnostics | WK-660, WK-661 | The two bolded views are where `01` §5.3 and `02` §5.3 place their interaction requirements

Retired rather than closed (RL-993): this work's own row carries no closed signal, and its scope was re-cut into WK-successors before it completed under this name — see the successors named below. Successors: WK-663, WK-664.


### WK-664 — Frontend: **factor workbench**, model detail, diagnostics — **and the frontend platform**: browser authentication, accessibility beyond semantics, the workspace selector's **shell control only**, and the audit's two enforcement gaps — **FR-40** and **FR-43**

```yaml
id: WK-664
family: work
title: Frontend: **factor workbench**, model detail, diagnostics — **and the frontend platform**: browser authentication, accessibility beyond semantics, the workspace selector's **shell control only**, and the audit's two enforcement gaps — **FR-40** and **FR-43**
status: closed
created: 2026-08-14
owner: maintainer
phase: P1b
```

From “Phase 1b status” (line 233): Modelling-workbench UI — dataset list, rule set editor, model spec builder, browser auth, workspace selector, lineage, rating-version demo seam | ✔ **closed 2026-08-27** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Phase 1b — Modelling Workbench” (line 284): Frontend: **factor workbench**, model detail, diagnostics — **and the frontend platform**: browser authentication, accessibility beyond semantics, the workspace selector's **shell control only**, and the audit's two enforcement gaps — **FR-40** and **FR-43** | WK-661, WK-663 ✔, OQ-644 ✔ | **Closed 2026-08-27** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md). `02` §5.3's interaction requirement — an edit's consequence visible before saving. The platform half was added by plan review 1 (accepted 2026-08-15): **FR-393** (authorization code + PKCE — until it ships, only the dev proxy reaches the API from a browser), **NFR-463**'s tabular fallback for charts, and a workspace selector, which `07` §3.1 needs the moment a principal belongs to more than one. **Corrected 2026-08-23 (WK-664 slice-map backlog item 2): that clause read as a citation and was a forecast — §3.1 had never contained the requirement.** It does now, as FR-395 (a Workspace becomes a named entity; there was no `workspaces` table, so a selector had nothing to render) and FR-396 (the selection, verified against membership). **Both are WK-692's, not WK-664's** — a table, a migration and an API — and the transport is OQ-648. WK-664 keeps the shell control and stays blocked until the backend half lands.


### WK-665 — freMTPL2 demo seed **and the demo entrance**

```yaml
id: WK-665
family: work
title: freMTPL2 demo seed **and the demo entrance**
status: closed
created: 2026-08-14
owner: maintainer
phase: P1b
```

From “Phase 1b status” (line 234): freMTPL2 demo seed — **the modelling half** | ✔ **closed 2026-08-27** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)

From “Phase 1b — Modelling Workbench” (line 286): freMTPL2 demo seed — **the modelling half** | WK-661, WK-664 | **Closed 2026-08-27** — see [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md): a fitted GLM, a rating version, and `WF-698` end to end. The data half closed as **WK-666**, the entrance and its guide as **WK-667** (FR-408/409, `RFC-712`) — both in Phase 1a, because neither needed modelling and Phase 1a's exit demo needed both

From “Workstreams” (line 337): freMTPL2 demo seed **and the demo entrance** | WK-660, WK-661, WK-662 | `07` FR-439, plus FR-408/409 (`RFC-712`). The data half closed early as **WK-666**


### WK-692 — Everything in Phase 1b that is not a browser — the contract guards, `model-schema` shapes, a migration, backend defects, endpoint tests and one skill

```yaml
id: WK-692
family: work
title: Everything in Phase 1b that is not a browser — the contract guards, `model-schema` shapes, a migration, backend defects, endpoint tests and one skill
status: closed
created: 2026-08-14
owner: maintainer
phase: P1b
```

From “Phase 1b — Modelling Workbench” (line 285): Everything in Phase 1b that is not a browser — the contract guards, `model-schema` shapes, a migration, backend defects, endpoint tests and one skill | WK-661 | **Added 2026-08-24** (`plans/PL-00776-wk-692-what-closure-needs-and-why-it-cannot-happen-yet.md` Part B1, accepted by the maintainer that day). **Split from WK-664 2026-08-22** and accepted the same day (`plans/PL-00753-wk-664-and-wk-692-the-slice-map.md` §1, acceptance table row 1) — but the split created a workstream name without creating a row, so for two days work merged under a name this plan did not contain, and the coverage figure under Phase 1b described a scope that excluded it. **Eleven slices**, W32-1 … W32-11 — ten as scoped on 2026-08-22, plus **W32-11** allocated 2026-08-24 by the closure proposal's Part C decisions, which WK-692's close waits on. **W32-11 is the terminal slice**, picked up 2026-08-24 by the closure-execution session and confirmed by the maintainer the same day; findings it cannot resolve are booked forward with an owner rather than held against the close — see the decision record in [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md); **W6b-1 and W6b-5 depend on W32-1, W6b-13 on W32-2, and W6b-3 on W32-3** — all three merged, so **those four WK-664 slices** wait on nothing but this workstream's close. **`W6b-11` is not among them and does wait on unbuilt WK-692 code**: FR-395 and FR-396 are **W32-7's**, and W32-7 is unstarted — there is no `workspaces` table (only `workspace_members` and `workspace_settings`), `record_switch` appears nowhere in `backend`, `packages` or `frontend`, no migration mentions a workspace, and `deps.py`'s `_single_workspace` still refuses a multi-membership caller outright. *(Corrected 2026-08-24: this clause read "W6b-1, -3, -5 and -13 are blocked on it", and two WK-664 sessions reached opposite readings of "it" — W32-11, the nearest noun, versus WK-692, the row's subject. Arbitrated against `plans/PL-00753-wk-664-and-wk-692-the-slice-map.md` §5's slice table: those four are **exactly** the WK-664 rows whose dep column names a WK-692 slice, the other nine naming a WK-664 row or nothing. A dependency discovered after 2026-08-22 would have no reason to fall on precisely that pre-existing subset, so the clause compressed the column rather than recording something new. The frozen map needs no amendment.)* *(Corrected again 2026-08-24, hours later — the clause above was itself correction text, and the correction introduced this defect. It ended "all three merged, **so no WK-664 slice waits on unbuilt WK-692 code**; what they wait on is this workstream's close." The compression to the frozen dependency column is sound and is left standing; the trailing clause **generalised from the four slices that column names to all thirteen**, and that universal is false. `W6b-11`'s dependency on WK-692 was created **2026-08-23** by FR-395/396 — *after* `plans/PL-00753-wk-664-and-wk-692-the-slice-map.md` §5's table was frozen — so it is invisible in the very column the compression is derived from, and the **WK-664 row immediately above already said the opposite**: "WK-664 keeps the shell control and stays blocked until the backend half lands." Two consecutive rows of one table asserted contradictory things for as long as the clause stood. Found by `w6b-decision-maker`, routed via `w6b-lead`, verified here against five independent sources, one of them the code. **The mechanism is that a frozen dependency column ages into a false "ready"**: every dep it names merges, the row reads unblocked, and a dependency discovered later is nowhere in it to say otherwise. **A claim derived from a frozen column describes the column, never the world** — the compression was legitimate up to the em-dash and became a forecast after it. **The clause is in fact refutable on its own text, with the WK-664 row unread**: the justification licensing it — "a dependency discovered after 2026-08-22 would have no reason to fall on precisely that pre-existing subset" — is exactly the assertion that **the subset is not the population**. The premise that makes the narrow claim sound is the one that refutes the broad one. Diagnosed against the neighbouring row you fix a sentence; diagnosed against the quantifier you fix the class, which is why it is written this way round. Cost had it stood: a WK-664 session builds a workspace selector against a table that does not exist.)* *(Corrected 2026-08-24 at `60f6e46`, the last feature SHA. The closing commit is `e2ae7c6` (#165): **the `W6b-11` clause above is now false in every particular, and is left standing because it was true when written.** W32-7 merged (#164) and ships the `workspaces` table, its migration, `record_switch` in `platform/workspace_switch.py`, and a `deps.py` that resolves a verified `Workspace-Id` header instead of refusing a multi-membership caller outright. **`W6b-11` no longer waits on unbuilt WK-692 code**; what it waits on is this workstream's close, recorded above. **One residual remains and it is not a build dependency**: FR-396's fourth obligation — a switch audited into both chains — is delivered as a mechanism and tested, and **unenforced on the request path**, because `require_caller` runs once per request and cannot observe that a selection *changed*. Deferred with an owner, **owner W6b-11**, tracked as **`OQ-652`**. A WK-664 session building the selector will find the table and the header; it will not find a request-path trigger, and it owns writing one. **And `plans/PL-00753-wk-664-and-wk-692-the-slice-map.md` is frozen at its date and was not corrected by this close** — `CLAUDE.md` §2 freezes a filed plan, and editing one destroys the record of what was believed at its date while reading as though it had always been right. Its **line 192** still tells `W6b-11` it waits only on WK-692 building the header half, which was accurate when written and now misleads the one session it gates. **This clause is the live correction; that map is not current.**)* Slice records are in [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md) — W32-1 … W32-5 back-filled 2026-08-24, which is the same omission in its second form, and the workstream's closure record is in [`docs/closures/INDEX.md#closure-recordsmd`](ledgers/LG-00730-wk-661-wf-698-driven-end-to-end.md)


**Goal:** factors, bandings, groupings, GLM and GBM fitting, diagnostics, transparency
artifacts, model versioning.

**Demo-able outcome:** the actuary bands and groups factors, fits a GLM and an XGBoost
model, compares them, and gets one approved — **`WF-698` end to end**.


**Coverage:** ≈ 78 of 375 module requirements (~21 %).

**Exit:** the core [`WF-698`](workflows/WF-00698-dataset-to-approved-model.md) journey on freMTPL2 —
dataset → factors → GLM + GBM fits → comparison → approval → rating version — exercised
over HTTP. Bandings, Peril Structure and reconciliation are recorded as Phase 2 (plan
review 6, accepted 2026-08-27).

WK-661's *frontend* work (WK-664) can start as soon as the `02` contracts are frozen, which is the
main parallelisation opportunity inside 1b.

> **2026-08-23 — the WK-664 slice map's specification backlog is resolved.** Its §4 listed
> eleven items, each blocking a WK-664 or WK-692 slice from starting, and the plan is frozen at
> its date so the resolutions live in the specs rather than in it. Four were **spec gaps**
> and are now requirements: `07` FR-398 (a local OIDC provider behind an opt-in compose
> profile), FR-395 and FR-396 (a Workspace becomes a named entity; the selection is
> verified against membership), `01` FR-56 (a threshold edit authors a new rule
> version) and `02` FR-167 (the three artifact libraries are listable). Four were
> **the spec being wrong** and are corrected on the spec's side: `02` §5.3's three stale
> routes and its two-state certificate cell, `01` §4.4's "thresholds are Rule Set
> configuration, not code", and FR-135's promise of an exposure share that is `1.0` by
> construction and a holdout lift defined nowhere. Two were **shapes that escaped the
> contract**: `01` §4.9 now types the lineage response, and `02` §5.3 registers the two
> views WK-692 built without rows. Three new questions came out of the work rather than being
> answered inside it — OQ-601, OQ-647 and OQ-648 — and each is on a gate row.
> **What is not resolved here is the code**: every item names an owning workstream, and
> `W6b-11` stays blocked until OQ-648 is decided. *(Amended 2026-08-23: all three were decided that
> same day — FR-168, FR-414 and FR-397. `W6b-11` is no longer blocked on a decision and
> now waits only on WK-692 building the header half.)*

### Original scope, for reference

**Goal (`CLAUDE.md` §9, now superseded by the split above):** dataset upload + validation + profiling, GLM and XGBoost fitting
(incl. custom objectives), factor management, diagnostics, model versioning. Demo on
freMTPL2.

**Demo-able outcome:** an actuary loads freMTPL2, watches validation fail on a real
problem, fixes it, acknowledges a warning, bands and groups factors, fits a GLM and an
XGBoost model, compares them, and gets one approved — i.e. **`WF-698` executed end to end**.



WK-660 and WK-661 are sequential in contract terms but their *frontend* work (WK-662) can start as soon
as the contracts are frozen, which is a Phase 1 parallelisation opportunity worth taking.

### Requirement coverage

≈ **177 of 375** module requirements — **roughly 47 % of the entire platform's requirement
surface sits in Phase 1.**

> **Accepted 2026-08-14.** This callout is retained as the record of the reasoning; the
> split is specified above and in `CLAUDE.md` §9.

### Top risks

| Risk | Mitigation |
|---|---|
| Validation engine is under-estimated — 48 built-in rules across four layers with sandboxing | Build layers 1 and 3 first (they gate fitting); layers 2 and 4 can follow |
| ~~Custom objectives are a research task, not a coding task~~ **retired 2026-08-15** — OQ-573 decided: templates only, and the parser the risk was really about was built in WK-660 for `01` FR-36 | What is left in Phase 1 is the certification machinery (FR-151), which certifies losses `pricing-core` already differentiates. The research risk moves to Phase 2 with the expressions (WK-690) |
| Polars/DuckDB performance at 10 M rows discovered late | Test against a realistic dataset in WK-660, not at the end |
| Diagnostics scope creep — `02` lists a lot of them | FR-171 (universal) is the gate; 51/52 can land incrementally |

---

## P2 — Rating Engine
status: closed
opened: 2026-08-14
target: 2026-11-18
gates: code freeze 2026-11-08 · plan review 2026-11-08 to 2026-11-10 · rehearsal 2026-11-09 · docs freeze 2026-11-10 · exit demo 2026-11-11
exit criteria: G1–G6 of [`CR-1212`](closures/CR-01212-plan-review-15-p2-exit-criteria-budget-sequencing-and-the-open-finding-set.md), as accepted by the maintainer 2026-09-28, listed below
works: WK-668, WK-669, WK-670, WK-671, WK-672, WK-673, WK-674, WK-675, WK-690, WK-693, WK-694, WK-695, WK-696, WK-697, WK-1178, WK-1250

*(Dated 2026-11-08 (written 09:24:57 GMT), docs batch 24, by the lead, on P27 of the §14 review accepted at to-lead "2026-11-08 09:02:21 GMT": `gates:` above carries the P2 dates of record (to-lead "2026-11-05 09:58:58 GMT"). `WK-1169` and `WK-1170`, which read `phase: P3`, leave P2's `works:`. P3's `works:` gains them and `WK-1914` and `WK-1915`, also `phase: P3`.)*

*(Dated 2026-11-09, docs batch 31, by the executor, quoting the user's order relayed in to-lead "2026-11-09 14:58:57 GMT" (the maintainer's entry), verbatim: "move them: move the work forward". **`gates:` above is superseded by this line; its text stays as written.** Dates of record: S3 Mon 9 Nov; rehearsal (`SL-1913`) **Tue 10 Nov 2026**; the §14 session and its third dated part **Tue 10 Nov evening to Wed 11 Nov morning**; **docs freeze Wed 11 Nov 2026**, when the third part is filed (the addendum batch and the third part are the last docs merges; anything after is a dated exception by the maintainer); **exit demo Wed 11 Nov 2026 afternoon**, on this box (D-2), then the user's P2 acceptance line; code freeze achieved Sun 8 Nov at `374a22bf`, so the Thu 12 Nov date is moot. The `target:` field above (2026-11-18) is likewise superseded by Wed 11 Nov 2026. Weekdays read with `date -d`: Tuesday, Wednesday, Sunday, Thursday.)*

***Dated line, 2026-11-11 — PHASE 2 CLOSED*** (the P2-close docs batch, written by the planner on the lead's brief; THE CLOSE IS THE USER'S ACT, in the words quoted below; the maintainer records it), on the maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, item (2)(c). **Phase 2 is closed, 2026-11-11**, on the user's close word as that entry records it. The user, verbatim, as the entry quotes them: "yes I go through all the page and it looks good, I am happy to accept the demo" and "instruct the lead for the remaining work in close P2." The phase record is [`CR-2110`](closures/CR-02110-phase-record-2-rating-engine.md); its §Acceptance carries the user's two sentences and what the line covers. `status:` above read `active` from 2026-08-14 and reads `closed` from this line. Every Work in `works:` above is `closed`; WK-1178 closes by this batch (its row below). Carried into Phase 3 by the same line: NFR-489 read UNMET at exit with FD-1836, FD-1411 and F38 (budgets stand, D-3); NFR-526, NFR-527 and NFR-536 not measured at the P2 exit; FD-1671 LOW on record, probe first, P3-C's first act. **The current phase is P3** (`## P3 — Governance`, below).

***Dated correction, 2026-11-11*** (the same batch, by the planner, on item (2)(c) of the 10:58:58 GMT entry: "the stale gates: dates line corrected by a dated line"). The `gates:` field above read, from docs batch 24 (2026-11-08) to this line: `code freeze 2026-11-12 · docs freeze 2026-11-13 · rehearsal 2026-11-16 · plan review 2026-11-16 to 2026-11-17 · exit demo 2026-11-18`. Those are the dates of to-lead "2026-11-05 09:58:58 GMT". The user's order of to-lead "2026-11-09 14:58:57 GMT" moved them (the batch 31 line above), and `CR-2110` §Limits of this record names the field as stale. The field is set in place to the dates as they happened: **code freeze** Sun 2026-11-08, the freeze tree `374a22bf` (gate END 2026-11-08T08:46:35+00:00, rc 0, as `CR-2103` quotes it); **plan review** the §14 review accepted 2026-11-08 09:02:21 GMT (`CR-2103`), and its third dated part accepted 2026-11-10 00:07:12 GMT (`CR-2110` §Acceptance); **rehearsal** `SL-1913` Mon 2026-11-09, run 20:00 to about 22:30 GMT (`LG-2107`), merged at `fcfd7746` (#1483); **docs freeze** Tue 2026-11-10, batch 33 merged at `78671a70` (#1484, 2026-11-10T00:47:12Z); **exit demo** Wed 2026-11-11, accepted by the user (to-lead "2026-11-11 10:58:14 GMT"). The batch 31 line's forecast dates (rehearsal Tue 10 Nov, docs freeze Wed 11 Nov) are left as written. `target:` (2026-11-18) is not changed by this line; the batch 31 line already supersedes it. Weekdays read with `date -d`: Sunday, Monday, Tuesday, Wednesday.

*(Dated line, 2026-10-11: WK-1169 and WK-1170 left Phase 2 on 2026-10-08 and are struck from this list; their sections below (`WK-1169`, `WK-1170`) record the moves, "WK-1169 moves out of Phase 2 to Phase 3" and "WK-1170 moves out of Phase 2 to Phase 3", under G1's moved-out-of-P2 clause, F-1 (a) of the maintainer's (by delegation) entry "2026-10-08 12:55:22 BST — P2 RE-PLAN RULED on the inventory (handover/p2-inventory-2026-10-09.md, at 60e9254c): F-1 (a), F-2 (b), F-3 (b), F-4 (a)+(b), F-5 (a)/(b), F-6 (a)" in `~/gi-pricing-plan.local/channel/to-lead.md`; their `phase:` field is set to `P3` by the same batch, on the maintainer's 2026-10-11 10:48 BST entry.)*

**P2's exit criteria** — [`CR-1212`](closures/CR-01212-plan-review-15-p2-exit-criteria-budget-sequencing-and-the-open-finding-set.md) Proposal 1, **accepted by the maintainer 2026-09-28** (the deputy's entry of 19:05:44 BST, quoted whole in that record's "Acceptance"), with its two amendments: G1–G6 are **exit criteria only** — `gates:` holds the three dated freeze gates (`process/document-ids.md` §1.3, §1.10(b)) and, with `target:`, stays `~` until the lead proposes dates after WK-672 closes and the deputy puts them to the maintainer, who accepts them before the first freeze passes (the deputy's entry of 2026-09-28 19:05:44 BST; that clause is that entry's, not CR-1212's text); and G5 is stated by symbol, with no pasted number. The criteria's full predicates, greps and per-id lists are in that record, which is the authority; this list is a pointer to them.

- **G1.** Every P2 Work is resolved: closed by a `CR- kind: work` carrying the maintainer's dated acceptance line, or moved out of P2 by a dated maintainer line. WK-1178, the standing maintenance Work, is exempt and is dispositioned under G3. Check: every `### WK-` section in `## P2` reads `status: closed`, or is WK-1178, or is named in a dated move line.
- **G2.** The exit demo is `WF-699` end to end on the freMTPL2 seed, with its deploy step: through approved models, a Rating Version compiled with pins, golden quotes, a regression run, a dislocation run with attribution, submission, and approval by a principal who is neither submitter nor author (#861, FR-353), then deployment to `uat` and then `prod` (`07-platform.md` FR-429), from one command to a served page, in Phase 1b's form. It is recorded in a `CR- kind: phase` with the maintainer's acceptance. By CR-1212's accepted P12 resolution, `prod` here is the platform's environment (FR-429), not production packaging.
  *(Dated line, 2026-10-12, quoting the maintainer's (by delegation) entry "2026-10-12 02:29:16 BST — SL-1527 D7: (A) ACCEPTED; FD owner WK-673 (not WK-1178), MEDIUM; (C) gets its OWN WK-673 slice before G2" (`to-lead.md`) item 3, and the entry "2026-10-12 02:35:40 BST" (the finding re-rated HIGH): G2 also requires WF-699 D7 (the dislocation attribution) to decompose into at least two groups, so **G2 is met only when `SL-1543` AND the `WK-673` slices `SL-1695` (Stage A, the guard) and `SL-1696` (Stage B, the fix; plan `PL-1694`; `FD-1660`) have all merged**. Until then the exit-demo journey runs D7 as one group and prints "SKIPPED D7 decomposition — FD 9804". `PL-1544` is a frozen plan and is not edited: the plan's own Context carries the same condition in `PL-1694`. *(Re-pointed 2026-10-12 by the planner (planner-wk673-recut), by delegation of the lead, from-lead "2026-10-12 08:15:37 BST" (`channel/from-lead-2026-10-09.md`): the slice was SL 9850 (working id) under PL 9807 (working id); RL-1686 DP-S (i) cut it into `SL-1695` (from working id 9851) and `SL-1696` (from working id 9850) under `PL-1694` (from working id 9807), minted early in #1299, and G2 needs both.)*)*
- **G3.** Every open P2 finding is fixed, carried with a named owner, or accepted by a dated line (`CLAUDE.md` §14). FD-1200 is fixed on main (`e6a9ca71`, FR-351) and FD-1199 is triaged with a root cause or a dated acceptance.
- **G4.** Every P2 NFR is measured on the exit tree or carried with an owner, per the per-id list in the record.
  *(Amended 2026-09-29, the lead, quoting the maintainer's entry "2026-09-29 16:08:24 BST · maintainer (acting on the maintainer's behalf) · HOST FALLBACK accepted; DEPENDABOT plan approved (the maintainer)", §1. It applies to the near-bound measured verdicts that need a dedicated host: F1 (PL-1237 acceptance item 5), NFR-489, NFR-502, the NFR-493 linearity limb and NFR-494 (item 6). NFR-490 is unaffected. The entry's wording:)*
  > "*(Amended 2026-09-29 by the maintainer: no dedicated host is committed. These verdicts are **measured, diagnostic** on the shared VM; the verdict is **carried**, owner the maintainer, discharge event **a dedicated host available**. No near-bound pass or fail is claimed from the shared VM.)*"
  *(Dated line, 2026-10-12, on the maintainer's (by delegation) entry "2026-10-12 03:13:00 BST — Acc 5 #2 noted. ONE wording rule for the LG/README: NFR-529 is NOT claimed met from this run" (`to-lead.md`, read in full), which says: *"286 s against \"< 5 min\" is 95% of the budget, measured in a FUNCTIONAL window (not ALONE, with idle seats) on a box with a documented 2.3x contention factor (dev-commands :893-895). It proves neither a pass nor a fail."* and, of the verdict's owner: *"If it has none, say so, and it goes in D13 as a one-line carried verdict."* **NFR-529 (`07-platform.md`: the compose stack starts to a usable seeded state in under 5 minutes) is therefore CARRIED on the current full demo seed.** No slice or Work is found to own a verdict on it. Its last recorded verdict is the Phase 1b exit row (`CR-821`, row 7: 90 s against the 300 s budget, a smaller run). The owner is `WK-1178` (the exit-demo Work; the seed and exit demo are its surface), ruled by the maintainer (by delegation), entry "2026-10-12 04:22:20 BST" (`to-lead.md`). The 286 s observation is not the measurement. G4's discharge event for this NFR is **an ALONE timing run on the shared box (a diagnostic) or the dedicated VM (a verdict), whichever comes first**, and that run's recorded verdict.)*
  *(Dated line, 2026-11-09, on `CR-2103` P16 and the maintainer's "2026-11-09 12:07:49 GMT" entry (S3 addendum skeleton read, ruling NEW and O-3), signed with one amendment at the maintainer's "2026-11-09 12:40:55 GMT" entry (the draft read: `scratch/batch30/G4-line-draft.md`, local, sha256 prefix `3b1f83ce7468`). **What G4's "dedicated host" is, and is not.** `nfr-bench-1` is a dedicated VM, GCE e2-standard-8, 8 vCPU, 32 GB (`CR-1999`, the S1 host record, Main `dae9637ea6f6`), created by the user for the P2 benchmark sessions alone. Each timed invocation is preceded by the quiet bar of the S1 brief §4.10 (`brief-exec-nfrs1-2026-11-05.md` :23: load1 < 1.0, waited up to 10 min with each read quoted, and `pgrep -c pytest` = 0, any other process of ours absent), so "single-tenant" in G4 means **the quiet bar read and quoted before every timed invocation of S1, S2 and S3**, which is a recorded measurement, not an assertion; the maintainer's entry states that the S3 brief carries the same bar. That is the condition under which G4's near-bound verdicts (F1, NFR-489, NFR-502, NFR-493's linearity limb, NFR-494) can be read as verdicts rather than as diagnostics from the shared VM (the 2026-09-29 host fallback above). It is **not** a 16-core host of the `02` NFR-475 class ("5 M rows × 60 factors converges in < 10 min on a 16-core worker"). Consequences, each owned: (1) NFR-475 and every clause stated at 16 cores or at 5 M fitted rows are **not established by any reading taken on `nfr-bench-1`**; the S3 fit reads at 3.75 M fitted of 5 M loaded and says "the 5 M-scale clause not exercised"; they are carried by name to P3-A (spec-host measurement, P16, D-2 (b)), owner the maintainer, discharge event a 16-core host available. (2) NFR-489's reading of record on `nfr-bench-1` is **n = 1 at N = 4** (4 vCPU for workers, 4 for the generator and stores, the 2026-10-21 clause; `RL-1685`: a replica is N worker processes); n = 2 at N = 2 is the scale check and is labelled so; no run at 8 workers on 8 vCPU. The verdict states the per-replica offered rate beside the total. It reads the no-GBM limb (p99 < 15 ms) only; the ~200-step plus one exact GBM clause stays unestablished in P2 and is carried by name to P3-A. (3) That a host of the NFR-475 class removes FD-2033's stall is an assumption until read or measured.)*
- **G5.** On the exit tree, `audit-docs.py` exits 0 with "All checks passed." (its ceiling is the governed record at `_docid.W37_11_RECORD_PATH`), the other three docs checks exit 0, and the two-half gate of `CLAUDE.md` §11 passes.
- **G6.** ~~A plan review 16 is filed after G1–G5 and before the demo (`CLAUDE.md` §14).~~
  The pre-exit-demo plan review (CLAUDE.md §14; option C rule 1 once its RFC lands) is filed after G1–G5 are met and before the demo.
  *(Amended 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 8: "Accepted: G6 is restated without the number: 'The pre-exit-demo plan review (CLAUDE.md §14; option C rule 1 once its RFC lands) is filed after G1–G5 are met and before the demo.'" The restated sentence above is the maintainer's wording, verbatim. The old text is kept, struck: "plan review 16" now names `CR-1247`, a review that is not G6, and a reader checking G6 by that number would read it as met.)*

#### P2 freeze dates and target

*(Added 2026-09-29 by the lead, as a milestone-section edit, quoting verbatim the maintainer's entry "2026-09-29 20:45:24 BST · maintainer (acting on the maintainer's behalf) · P2 FREEZE DATES AND TARGET (§5a), accepted by the user". The user (the maintainer), about 20:26 BST: "accept the P2 dates as proposed".)*

*(Weekdays corrected 2026-09-29 by the lead, quoting the maintainer's entry "2026-09-29 21:03:52 BST · maintainer (acting on the maintainer's behalf) · CORRECTION to the 20:45:24 P2 dates: the WEEKDAYS were wrong; the DATES stand (a)": "the DATES stand. … Only the weekday labels change." The 20:45:24 entry read Fri 2026-10-03, Tue 2026-11-04, Wed 2026-11-05 and Wed 2026-11-12; `date -d` gives Sat, Wed, Thu and Thu. The block below carries the corrected weekdays; everything else in it is verbatim.)*

> **P2 freeze dates and target** (accepted 2026-09-29 by the maintainer; sized by the planner's "Inputs to the maintainer's §5a" at main 5638f691: 20 best / 37 likely / 87 worst working days from WK-674 S1 going active, at the measured 2 code slices per day):
> - **Scope freeze: Sat 2026-10-03.** No new Work enters P2 after this date. WK-1250 is the last addition, and WK-675's map plan is drafted by then.
> - **Code freeze: Wed 2026-11-04.** G1: the seven P2 Works delivered.
> - **Docs freeze: Thu 2026-11-05.**
> - **Target: the P2 exit demo, Thu 2026-11-12** (the likely band plus about 20%).
> - **Re-baseline after WK-674 Slices 1–2:** re-measure the throughput and restate these dates if the band moves. The dates assume work every day, as practised; on a weekdays-only rhythm they slip about two weeks.

*(Added 2026-09-29 by the lead, quoting the user (the maintainer), relayed in the maintainer's
entries "2026-09-29 22:49:26 BST — THE USER'S STANDING PRIORITY: finish without delay, bounded only
by resources" and "2026-09-29 22:49:59 BST — DATES NEVER BLOCK A START": "ok plz go ahead, plz mind
the dates are for reference purpose. we need to complete the works without delay subject to
resources (server and usage)", and "the dates never block a work can start earlier". The dates above
are therefore a forecast for reference, not targets. No Work, slice, plan, ruling or merge waits for
a date. The freeze gates limit only what may **enter** P2, never when a start happens.)*

*(Re-dated 2026-11-03, written by the auditor on the lead's instruction — this milestone section is the lead's — quoting the maintainer's entry "2026-11-03 15:38:58 GMT" (`to-lead.md`), which relays the user's order of 15:38 GMT: "move freeze to 10th of Nov and defer the later dates". The interval is 6 days. **Code freeze: Tue 2026-11-10** (~~Wed 2026-11-04~~); **docs freeze: Wed 2026-11-11** (~~Thu 2026-11-05~~); **P2 exit demo: Wed 2026-11-18** (~~Thu 2026-11-12~~). Weekdays read with `date -d`: Tuesday, Wednesday, Wednesday. The superseded dates are struck here, and the list above, a verbatim quotation of the 2026-09-29 entry, stays unedited (`quote-parity.py` refuses an edit inside a blockquote); the scope freeze (Sat 2026-10-03) is untouched, and the Work-close schedule and nfr-bench-1 dates of the entry stand. The `target:` line of the P2 section's front matter (2026-11-12) is not edited here.)*

*(Dated correction, 2026-11-04, docs batch 9, by the auditor, on to-lead "2026-11-04 16:19:01 GMT" (the maintainer's ruling on the P2 plan-review skeleton, batch 9 item 12): P2's front-matter field `target:` at `:558` read `2026-11-12`, stale against the user's order relayed in to-lead "2026-11-03 15:38:58 GMT" (code freeze Tue 10 Nov, docs freeze Wed 11 Nov, exit demo Wed 18 Nov); it is set to `2026-11-18` in place and its previous value, `2026-11-12`, is recorded here. The re-dated line above stays as written.)*

*(Re-dated 2026-11-05, docs batch 11, by the auditor, quoting the maintainer's entry "2026-11-05 09:58:58 GMT" (`to-lead.md`), which relays the user's decision, verbatim: "move to 12 Thursday, but manage the project to work full speed." **Code freeze: Thu 2026-11-12** (~~Tue 2026-11-10~~); **docs freeze: Fri 2026-11-13** (~~Wed 2026-11-11~~). The P2 exit demo stays **Wed 2026-11-18**, the SL-1913 rehearsal Mon 16 Nov and the section 14 plan review Mon 16 to Tue 17 Nov, all unchanged by that entry. Weekdays read with `date -d`: Thursday, Friday, Wednesday, Monday, Tuesday. The superseded dates are struck here; the 2026-11-03 line above and the 2026-09-29 blockquote stay as written. A search of this file at this tree for a WK-1178 row that names either freeze date (`grep -n -E "Tue 10 Nov|Wed 11 Nov|2026-11-10|2026-11-11" docs/roadmap.md`) returns only the three lines that quote the 2026-11-03 move (`:601`, `:603`, `:3449`), so no WK-1178 row text changes; the freeze for those rows is read from this line.)*

*(Dated line, 2026-11-05, docs batch 11, by the auditor, on to-lead "2026-11-05 13:26:35 GMT" (the user's acceptance given in chat, relayed by delegation): **the G1 count, P2 exit criterion G1 of CR-1212: WK-675, WK-1250 and WK-673 are closed; WK-690 and WK-674 are open on their S1 readings; WK-1178 is the chain.** The acceptances are the user's ("point 2 and 3 accepted"), recorded on CR-1999 and CR-2000; this line is the count, not an acceptance.)*

#### Phase 2 status

*(Added 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 12: "Accepted: (a). An 'Exit demo' row under P2, owned by the lead, discharging FD-1209." The form is Phase 1b's status table.)*

| WS | Scope | Status |
|---|---|---|
| **Exit demo** | Phase 2's exit criterion G2: `WF-699` end to end on the freMTPL2 seed, with its deploy step. Its scope is the real freMTPL2 rating algorithm in the seed, `WF-699` Phases A to E and its deploy step as one scripted journey, and the journey test that cites `WF-699` by id; **the script walks `WF-699` A1–A2 (seed-from-model) on the 7-factor freMTPL2 GLM** — added 2026-10-01 by the maintainer (entry "2026-10-01 08:01:45 BST — FD 9786 severity: HIGH"), on FD-1357 (multi-factor seeding). **Owner: the lead.** It is sequenced after WK-673 and WK-674, because it needs dislocation and deployment. It can be cut in parallel with WK-675 where no view is needed, still one slice at a time (`delivery-process.md` §8). It discharges FD-1209's event. The two `WF-699` findings, FD-1244 (D4 against FR-261) and FD-1245 (E2 against FR-257), were on the §10 gate "Before the P2 exit demo" and are resolved by RL-1524 (2026-10-08; struck there 2026-10-25) | **built, not yet demonstrated**: opened 2026-09-29 (`CR-1247` Proposal 12). *(Dated 2026-10-25 by the lead, on the maintainer's entry "2026-10-25 11:47:10 GMT — Maintainer: CR 8219 — item 6 dated lines (T1, T2, FR-110 power(k)); §13 verdicts accepted with one owner correction", "Records lagging the work": this cell read "not started" while both scope slices had closed.)* `SL-1526` (the real freMTPL2 rating algorithm in the seed; squash commit `4af5997e`, #1284) is **closed**; its row reads: *"(Closed 2026-10-11 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1641`, minted 2026-10-11 from working id 9966.)"* `SL-1527` (the scripted `WF-699` journey over HTTP, ending in a served page; squash commit `073bf5b4`, #1289) is **closed**; its row reads: *"(Closed 2026-10-12 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1647` `closed`. ... **The slice closes without meeting G2:** the exit-demo journey runs `WF-699` A to E and its deploy step over HTTP to a served page, but D7's attribution cannot decompose the change ..., so D7 prints `SKIPPED D7 decomposition — FD-1660` and G2 is NOT met until the WK-673 fix slice ... lands.)"* That fix slice, `SL-1696` (Stage B), closed 2026-10-14 (ledger `LG-1732`). **G2 itself is shown at the exit demo (Thu 2026-11-12), which has not been held;** the rehearsal slice `SL-1913` is cut for Mon 2026-11-09. |

*(Dated 2026-11-08 (written 08:48:45 GMT), docs batch 23, by the lead, on the maintainer's ruling to-lead "2026-11-08 07:46:27 GMT" (the P2 closure skeleton's OPEN 6): the `Exit demo` row above reads "exit demo (Thu 2026-11-12)" and "`SL-1913` is cut for Mon 2026-11-09". Those dates are stale. The dates of record are the user's decision of 2026-11-05, relayed in to-lead "2026-11-05 09:58:58 GMT": code freeze Thu 12 Nov 2026, docs freeze Fri 13 Nov, rehearsal `SL-1913` Mon 16 Nov, the §14 plan review Mon 16 to Tue 17 Nov, exit demo Wed 18 Nov. The row is left as written.)*

*(Dated 2026-11-09, docs batch 31, by the executor, quoting the user's order relayed in to-lead "2026-11-09 14:58:57 GMT" (the maintainer's entry), verbatim: "move them: move the work forward". The `Exit demo` row above, and the dated lines under it that name Wed 18 Nov, are superseded on the date only: **rehearsal Tue 10 Nov 2026; the §14 session and third part Tue 10 evening to Wed 11 morning; docs freeze Wed 11 Nov 2026 when the third part is filed; exit demo Wed 11 Nov 2026 afternoon on this box (D-2)**, then the user's P2 acceptance line. The row's scope is unchanged and the older text stays as written.)*

### WK-668 — **Spike S1/S2 resolution and ADR-706 confirmation**

```yaml
id: WK-668
family: work
title: **Spike S1/S2 resolution and ADR-706 confirmation**
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 373): **Spike S1/S2 resolution and ADR-706 confirmation** | Must complete before WK-669. If S1 fails, this phase is re-planned **Closed 2026-09-28 by the deputy's dated line, by delegation, on [`CR-1171`](closures/CR-01171-wk-668-work-close-the-auditor-s-restatement-of-cr-826-at-main.md).**

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-668 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-826` (D-4 names it; the dated acceptance line of the close itself sits on the auditor's restatement `CR-1171`, whose Sign-off section carries the 2026-09-28 11:46:23 BST line); the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-669 — Rating algorithm contract, validation, bundle compilation

```yaml
id: WK-669
family: work
title: Rating algorithm contract, validation, bundle compilation
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 374): Rating algorithm contract, validation, bundle compilation | `03` FR-RATE-1..13, 22..27, 56/57/58/59, FR-223 (added 2026-08-17 with `02` OQ-575 — the row's original "FR-RATE-1..13, 22..27, 56/57/58/59" omitted it) — **Closed 2026-08-27** — see the WK-669 closure record (`docs/closures/CR-00838-work-item-record-wk-669-the-rating-contract-validation-and-bundle-compilation.md`). The RatingAlgorithm contract (#291), the save-time validation and boundary guards (#292), and the bundle compilation (#293) shipped

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-669 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-838`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-670 — Rate tables incl. seeding from models, diffs, bulk operations, import/export

```yaml
id: WK-670
family: work
title: Rate tables incl. seeding from models, diffs, bulk operations, import/export
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 375): Rate tables incl. seeding from models, diffs, bulk operations, import/export | `03` FR-228, FR-229, FR-230, FR-231, FR-233, FR-234, FR-235, FR-236, FR-232 (added 2026-08-18 with OQ-616 — the row's original "FR-228, FR-229, FR-230, FR-231, FR-233, FR-234, FR-235, FR-236" omitted it) — **Closed 2026-08-28** — see the WK-670 closure record (`docs/closures/CR-00834-work-item-record-wk-670-rate-tables.md`). Seeding, diffs and validation (#297/#302), the four bulk operations, CSV/XLSX import/export and the parquet spill (#304/#307/#310), and the 202-with-Job diff with the DP3 cache (#311) shipped

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-670 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-834`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-671 — Scoring: real-time, batch, trace, one shared evaluator

```yaml
id: WK-671
family: work
title: Scoring: real-time, batch, trace, one shared evaluator
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 376): Scoring: real-time, batch, trace, one shared evaluator | FR-250, FR-251, FR-253, FR-254, FR-255, FR-256, FR-257, FR-258, FR-259, FR-252 (added 2026-08-18 with OQ-619 — the row's original "FR-250, FR-251, FR-253, FR-254, FR-255, FR-256, FR-257, FR-258, FR-259" omitted it); NFR-489 is the hard target, joined by NFR-502/501 (carried forward from WK-669 via register row F-W9-1 — omitted from this row until now) — **Closed 2026-08-30 as a REDUCED-SCOPE close** — see the WK-671 closure record (`docs/closures/CR-00927-work-item-record-wk-671-scoring.md`). **Seven of ten FRs delivered and tested; FR-RATE-36, 37 and 42 never started** — batch scoring and production sampling, reassigned to future slices whose plans and rulings are filed. **NFR-489, this row's own hard target, is measured and FAILING**: `_fetch_bundle` alone costs p99 66.294 ms against a 50 ms whole-request budget, over budget from 10 rps, cause resolved to fetch rather than saturation. Carried forward to an architectural ruling before WK-674. NFR-502 is recorded **owed, not delivered**. Closed by the lead under the maintainer's delegation of 2026-08-30 — **RE-OPENED IN PART 2026-08-30**, on the maintainer's direction (`docs/rulings/RL-00918-wk-671-reopen-the-maintainer-s-direction-recorded-2026-08-30.md` §1), in the shape RL-919 fixed. **The close note above stays verbatim and is not withdrawn**: it was correct at its date, and only the status marker moved — a ✔ over live work is §13's own defect inverted. Back in scope: **FR-253, FR-254, FR-259** and, riding with FR-259, **NFR-500**. Adoption slices E/F/G are a separate Work and are **not** part of this reopen. The §6 carry-forward naming an architectural ruling for NFR-489 is **discharged by RL-921** — a `ref` may not be served from the memo without a metadata read and does not need to be — but **NFR-489 is neither amended nor shown reachable**: the without-GBM limb reads component p99 23.027 ms against 15 ms with the fetch already excluded. The second close is appended to the closure record as §10, is scoped to the reopened requirements only, and is **the lead's to accept under the maintainer's conditional delegation of 2026-08-30** (`docs/rulings/RL-00918-wk-671-reopen-the-maintainer-s-direction-recorded-2026-08-30.md` §4), which supersedes RL-919 §5. **Two preconditions, neither waivable by the lead**: every reopened slice complete (W11-3's four tasks and W11-4's four, plus any further slice a ruling adds to the reopen), and the auditor satisfied with the closure audit — an unresolved auditor objection bars acceptance rather than informing it, and the disagreement route is escalation to the maintainer, never overruling the auditor — **SECOND CLOSE ACCEPTED 2026-08-30** by the lead under the conditional delegation, both preconditions met (all eight reopened tasks merged; the auditor satisfied in its own words). **All three reopened FRs — FR-253, FR-254, FR-259 — delivered and tested**, so the first close's *never started* is discharged. **NFR-500 measured and FAILING** at ~2.58× over a 200 GB/yr budget, on a conservative basis. **NFR-493 given its first verdict**, split: throughput PASS at 5.09×, linearity NOT MEASURED. **NFR-489's verdict is unchanged — still measured and FAILING**; RL-921 discharged the architectural question, not the requirement. The full record is §10 of the closure record

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-671 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-927`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-672 — Testing: golden quotes, property assertions, regression runs

```yaml
id: WK-672
family: work
title: Testing: golden quotes, property assertions, regression runs
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 377): Testing: golden quotes, property assertions, regression runs | FR-260, FR-261, FR-262, FR-1221 (added 2026-09-29 at the close: named by `03`'s WK-672 Slice 3 note (`03:180`), in no plan's Scope; delivered and tested by #910) — **Closed 2026-09-29 by the maintainer's dated line, by delegation, on [`CR-1243`](closures/CR-01243-wk-672-work-close-testing-golden-quotes-property-assertions-and-regression-runs.md).**

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-672 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-1243`; the row stays closed, owner maintainer, and the basis it already records stands.)*

**2026-09-28 — the charter, named against its own ids** (WK-672 Slice 1, `PL-1177`; `RL-1172` items 4 and 5, the latter quoting the deputy's DP1 decision by delegation, option A). **FR-260:** golden quotes, and the promotion re-scoring that refuses on a mismatch beyond the declared tolerance. **FR-261:** property assertions over generated quote contexts, and the regression runs that execute a suite (`POST /api/v1/rating-versions/{id}/regression-runs`, recorded as `03` §4.9 `RegressionRun`). **FR-262: the backend limb only** — `POST /api/v1/score/compare`, one quote scored against two Rating Versions with the step-level diff; the Quote Sandbox view over it is WK-675's, and FR-262 is delivered only when both limbs have landed. **FR-257 limb (1)** — the approval gate's passing-Regression-Suite check — is also this Work's (`RL-1172` item 4). Slices run 1 → 2 → 3 → 4, one at a time.


### WK-673 — Dislocation with attribution

```yaml
id: WK-673
family: work
title: Dislocation with attribution
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

*(Dated line, 2026-11-05, docs batch 11, by the auditor, on to-lead "2026-11-05 13:26:35 GMT" (the user's acceptance given in chat, relayed by delegation): **WK-673 closed, accepted by the user on [`CR-2000`](closures/CR-02000-wk-673-fresh-close-audit.md)**, relayed by delegation: CLOSE-READY condition met at #1427 (e3c150c4). The `status:` field above reads `closed` from this line (it read `active`).)*

From “Workstreams” (line 383): Dislocation with attribution | FR-263, FR-264, FR-265, FR-266, FR-224, FR-257 limb (2), `06` FR-364, FR-231 (F-W10-2), NFR-495, NFR-496 (applied to this Work's artifacts) — **close audit filed (CR-1981), acceptance owed** *(dated 2026-11-03 by the auditor, on the maintainer's entry "2026-11-03 15:36:59 GMT" item (5) in `to-lead.md`; audited at `c807a59d`.)* — **fresh close audit filed (CR-2000, re-testing CR-1981), acceptance owed** *(dated 2026-11-04 by the auditor, on the maintainer's entry "2026-11-04 08:46:25 GMT" in `to-lead.md`; audited at `db92a7bc`.)*

*(Amended 2026-09-30 by the lead, on `PL-1267` §Activation item 2 and the maintainer's entry "2026-09-30 02:33:58 BST — MERGE-ACK #844 and ACCEPTANCE of PL-1267 (WK-673 map plan)", whose carry-forward reads "the lead's next roadmap PR adds the plan's ids to `### WK-673`'s "From Workstreams" line".)* FR-224, FR-257 limb (2), `06` FR-364 and FR-231 (finding F-W10-2, the exposure-weight limb only) are added to WK-673's scope, as `PL-1267` proposes. NFR-495 and NFR-496, applied to this Work's artifacts, are added from the same entry's acceptance line, whose Scope clause reads "takes FR-224, FR-257 limb (2), `06` FR-364, FR-231 (the F-W10-2 weight limb) and NFR-495/NFR-496 (applied to this Work's artifacts) from RL-1264 and CR-1212". The line named FR-263 to FR-266 only.

*(Dated line, 2026-10-12, on the lead's entry "2026-10-12 02:45:03 BST" (the eta, a local file) and the maintainer's (by delegation) entries "2026-10-12 02:34:38 BST" and "2026-10-12 02:35:40 BST" in `to-lead.md`: `PL-1694` (from working id 9807; first filed on branch `pl-9807-wk673-subgraph-attribution-2026-10-12`) is a Work-plan delta relating `PL-1267`, for the fix of `FD-1660` (attribution ignores sub-graph mounts): a loud guard first, in the slice `SL-1695` (from working id 9851), then the fix, in the slice `SL-1696` (from working id 9850), gated right after `SL-1695` merges (`RL-1686` DP-S (i)). The planner's charter limits it to its `SL-` rows, so this one entry on the Work's row is the lead's. *(Re-pointed at the mint 2026-10-12 by the planner (planner-wk673-recut), by delegation of the lead, from-lead "2026-10-12 08:15:37 BST" (`channel/from-lead-2026-10-09.md`); the line read `PL 9807` and `SL 9850` (working ids) before, and named no Stage A slice.)*)*

*(Dated line, 2026-10-12, written by the planner by delegation of the lead, from-lead "2026-10-12 05:58:38 BST" (`channel/from-lead-2026-10-09.md`), on the maintainer's (by delegation) entries "2026-10-12 05:57:57 BST" and "2026-10-12 05:58:56 BST" in `to-lead.md`: `PL-1677` is a Work-plan delta relating `PL-1267`, for the loud guard on FD-1679 (FR-242's drafted change summary pairs rate-table pins by slug alone, so two pinned versions of one slug are silently dropped or mis-paired). It adds the slice `SL-1678`, which merges before `SL-1543`. Its DP-P1, the real pairing fix, stays open for this Work's plan.)*

#### SL-1385 — Slice 1: spec — FR-266's amendment, the hard gate as requirements, the contract and the types

```yaml
id: SL-1385
family: slice
title: Slice 1: spec — FR-266's amendment, the hard gate as requirements, the contract and the types
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 2411060d81b8821193c5e7239a2423c6a9cf1667
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, PL-1395, RL-1264, RL-1184]
```

Spec only, no application code beyond one test-file label. FR-266's dated amendment (exact Shapley over the declared changes for K ≤ 6, largest-remainder allocation to integer minor units, the isolated and cumulative views, the residual line, the above-six rule); the hard gate appended to `03` §3.9 as requirements; `03` §4.6 reconciled with the contract and extended with the attribution fields; `03` §4.8's portfolio frame schema; `RL-1264`'s DP-1 and DP-2 obligations as spec text; `03` §5.2's `DislocationSpec`, `BundleDelta`, `Attribution` and `attribute`'s amended signature; `00` §2 glossary terms first; the `test_contracts.py:84` label and `_round_minor`'s docstring corrected. `PL-1267` Slice 1. First in the chain: nothing in WK-673 precedes it, and it does not depend on WK-674. Its leaf plan states, as a decision point or a premise, what the portfolio frame does with a column the contract does not declare (the `03` §4.8 undeclared-column pass-through), per the maintainer's acceptance of `PL-1267`, "2026-10-03 17:53:43 BST — ACCEPTANCE: PL-1267 (WK-673 map plan, dislocation with attribution) by the maintainer (by delegation); GO planner-673act", condition 2.
(Activated 2026-10-03 as WK-673 Slice 1, on the maintainer's GO check, "2026-10-03 21:17:03 BST — DISPATCH GO: WK-673 Slice 1 (SL-1385 / PL-1395) on lane B; executor-1385 starts after #1087, #1093 and #1092 have merged"; dispatch record DISPATCH-WK-673-SL1385-2026-10-03.)

(Closed 2026-10-03 as a Slice, on a clean audit and the lead's merge: audit `handover/audit-1385-2026-10-03.md`, verdict CLEAN; dispatch record `DISPATCH-WK-673-SL1385-2026-10-03` Deltas 1 and 2; ledger `LG-1400`. The three requirement working ids RW1 to RW3 were minted as FR-1397 to FR-1399 at the mint moment.)

#### SL-1386 — Slice 2: the Dislocation Run on ZEN, in integer minor units

```yaml
id: SL-1386
family: slice
title: Slice 2: the Dislocation Run on ZEN, in integer minor units
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, PL-1403]
```

`dislocate(baseline, candidate, portfolio, spec)` in `pricing_core/rating/analysis.py`: two `score_batch` passes joined per policy on integer minor units; distribution bands, averages overall and by segment, exposure and policy counts per band, movers beyond the spec's thresholds (FR-263); slicing by any portfolio Factor and by the first differing ladder rung (FR-264); `DislocationSpec` and `DislocationRun` in `model-schema`; NFR-495 (byte-identical repeat run) and NFR-496 (totals equal the sum of per-policy minor units) tested. `PL-1267` Slice 2. Starts after Slice 1 closes.
(Activated 2026-10-04 as WK-673 Slice 2, on the maintainer's GO check, "2026-10-04 13:03:47 BST — DISPATCH GO: WK-673 Slice 2 (SL-1386 / PL-1403) on lane B; executor-1386 starts after #1101 merges. N1: the S5 mint-pass note on RL 9733 is ACCEPTED (text below)"; dispatch record DISPATCH-WK-673-SL1386-2026-10-04.)

(Closed 2026-10-04 as a Slice, on a clean audit and the lead's merge: audit `handover/audit-sl1386-2026-10-04.md`; dispatch record `DISPATCH-WK-673-SL1386-2026-10-04` Delta 3; ledger `LG-1406`.)

#### SL-1387 — Slice 3: attribution — exact Shapley, largest remainder, the broken-input proof, the cost

```yaml
id: SL-1387
family: slice
title: Slice 3: attribution — exact Shapley, largest remainder, the broken-input proof, the cost
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, RL-1264]
```

`attribute` per Slice 1's signature: declared changes derived and grouped per DP-2; the 2^K subset bundles built per DP-1 and rated on ZEN; exact Shapley per policy, largest-remainder allocation to minor units, the isolated and cumulative views, the residual line, the labelled above-six fallback; `BundleDelta` and `Attribution` in `model-schema`. Reconciliation asserted on every run and proven on broken input; the feasibility rule (measured `score_batch` rate, ladder replay proven equal to a true re-rate, the estimated rating count shown before launch); the F3 carried items. `PL-1267` Slice 3. Starts after Slice 7 closes, in the plan's one-slice-at-a-time order 1 → 2 → 7 → 3 → 4 → 5 → 6 (its data dependency is Slice 2); serialised against any WK-1250 slice that edits `compile_bundle` or the trace. Leaf plan PL-1452 (`draft`; filed 2026-10-05). **Activation needs:** the plan made `active` by a dated line; RL-1449 (deciding OQ-1450) merged and minted, its T1 to T3 applied by this slice; RL-1451 (dm-s3, draft PR #1141) merged and minted, adopting the plan's texts P1 to P6, its ten decision points having been decided by the maintainer (by delegation) on 2026-10-05 (13:12:56, 13:15:53 and 13:20:26 BST); `SL-1391` closed; no WK-1250 slice editing `compile_bundle` or the trace in flight; lane C (WK-675 S2) may run beside it under the maintainer's (by delegation) option (b), extended to this slice at 13:25:23 BST; the `03` owned-codes tail serialises with the FD 9708 fix; the maintainer's dispatch GO and the lead's go in a separate activation PR. *(Plan cite added 2026-10-05 by the planner; working id 9689 reserved by the lead.)*

(Activated 2026-10-08 as WK-673 Slice 3, in lane B, on the maintainer's (by delegation) GO, "2026-10-08 10:54:33 BST — LANE B: [R]uling 1 = (b'), else (c); [R]uling 2 = (iii'); DISPATCH GO (conditional) for WK-673 Slice 3 (PL-1452 / SL-1387)" (the two bracketed letters are added: the header's unbracketed ruling word followed by a number is a legacy form that `audit-docs.py` check 36 reds, `_docid.LEGACY_FORM_PATTERNS` "ruling reference"); the dispatch record carries both rulings and the GO's conditions. The first: Task 7's fixture as relativity tables with no `model_call` if the decision-maker confirms in writing, in the dispatch record and before Task 7, that set member 0's model swap is expressible as rate-table changes, else the smallest faithful algorithm with the carried items owned elsewhere. The second: this slice builds now, writes its P1 owned-codes hunk only after the FR-240 fix plan merges, and gates after that plan's gate. Activation needs 2 to 5 met at c0aab813: RL-1449 and RL-1451 `active`, `SL-1391` closed, `SL-1340` and `SL-1341` `draft`; need 6 is re-checked at dispatch.)

(Closed 2026-10-10 as a Slice, closing acts in the PR #1243 merge-turn commit, on the lead's merge; ledger `LG-1545`, minted from working id 9478.)

#### SL-1388 — Slice 4: backend — the Job, the routes, the persisted artifact, the generated contract

```yaml
id: SL-1388
family: slice
title: Slice 4: backend — the Job, the routes, the persisted artifact, the generated contract
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, RL-1236]
```

The `dislocation.run` handler owning the Job identity, output location and resumability; `POST /api/v1/dislocation-runs` (202 plus a Job) and `GET /api/v1/dislocation-runs/{id}` with RBAC and RFC 9457 errors; the artifact persisted as a citable row with content-addressed blobs (FR-265); `DislocationRun` registered for generation, `docs/contracts/` regenerated and the slug moved to `COMPARED_SLUGS`. Route permissions picked from `RL-1236`'s catalogue, citing FD-1197. `PL-1267` Slice 4. Starts after Slice 3 closes. Leaf plan PL-1501 (`draft`; filed 2026-10-05). **Activation needs:** the plan made `active` by a dated line; `SL-1387` closed; a ruling on its DP-S4-1, DP-S4-2, DP-S4-3 and DP-S4-5 merged and minted; the lane free under `RL-1263` as amended, with the same-Work conditions in the dispatch record (its `_Resolver` move serialises with PL-1471, PL-1572 and A-1 to A-3); the maintainer's dispatch GO and the lead's go in a separate activation PR. *(Plan cite added 2026-10-05 by the planner; working id 9591 reserved by the lead.)*

(Activated 2026-10-10 as WK-673 Slice 4 on the dispatch GO "2026-10-10 01:45:01 BST — DISPATCH GO: WK-673 S4 (PL-1501 / SL-1388 …" with its conditions; `PL-1501` set `active` in the slice PR's first commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1570, minted 2026-10-10 from working id 9440 in the SL-1388 merge-turn commit.)

#### SL-1389 — Slice 5: the approval gate, part one — structural_diff, FR-257 limb (2), FR-224

```yaml
id: SL-1389
family: slice
title: Slice 5: the approval gate, part one — structural_diff, FR-257 limb (2), FR-224
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, RL-1264]
```

`06` FR-364's `structural_diff` persisted at submission with a verifier registered; FR-257 limb (2) on `submit_for_review` (refused with `EVIDENCE_INCOMPLETE` without a Dislocation Run on the current bundle hash against the current live version); FR-224's exact-mode comparison for an `approximation`-mode version, its threshold a new `ApprovalPolicyEntry` field and never read from Settings. `PL-1267` Slice 5. Starts after Slice 4 closes and after WK-674 Slice 2 (`SL-1256`) has merged; serialised against `SL-1256` on `approvals.py` and `06` §4.2. Leaf plan PL-1500 (`draft`; filed 2026-10-05). **Activation needs:** the plan made `active` by a dated line; `SL-1388` closed; `SL-1256` closed (met); a ruling on its DP-S5-1 to DP-S5-5 merged and minted; RL-1524 minted (FR-257's gate stays at the submit route); the lane free under `RL-1263` as amended, with the same-Work conditions in the dispatch record (its FR-224 edit in `03` §3.2 serialises with PL-1447, PL-1429 and A-3); the maintainer's dispatch GO and the lead's go in a separate activation PR. *(Plan cite added 2026-10-05 by the planner; working id 9590 reserved by the lead.)*

(Activated 2026-10-10 as WK-673 Slice 5 on the dispatch GO "2026-10-10 05:19:53 BST — DISPATCH GOs …" with its conditions a–d; `PL-1500` set `active` in the slice PR's first commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1582`, minted 2026-10-10 from working id 9450.)

#### SL-1390 — Slice 6: the approval gate, part two — the floor wiring

```yaml
id: SL-1390
family: slice
title: Slice 6: the approval gate, part two — the floor wiring
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267]
```

`submit_for_review` checks `policy.effective_evidence("rating_version")` against a verifiable map (`structural_diff`, `regression_run`, `dislocation_run`), replacing the direct limb checks, limb (1)'s `_regression_run_gate` call included; a workspace policy naming a kind nothing can verify is refused by name (`06` FR-364). `PL-1267` Slice 6. Starts after Slice 5 closes, and so transitively after `SL-1256`. Leaf plan PL-1499 (`draft`; filed 2026-10-05). **Activation needs:** the plan made `active` by a dated line; `SL-1389` closed; a ruling on its DP-S6-1 (the `06` §4.2 kinds `rate_table_diffs`, `gipp_check_if_enabled` and `change_summary`, which the shipped `DEFAULT_POLICY` omits) merged and minted; the lane free under `RL-1263` as amended, with the same-Work conditions in the dispatch record; the maintainer's dispatch GO and the lead's go in a separate activation PR. *(Plan cite added 2026-10-05 by the planner; working id 9589 reserved by the lead.)*

#### SL-1391 — Slice 7: FR-231's exposure weights through the portfolio frame (F-W10-2)

```yaml
id: SL-1391
family: slice
title: Slice 7: FR-231's exposure weights through the portfolio frame (F-W10-2)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: d672f991bdc59008e09cf3f464cd7cffe5699553
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, RL-1361, RL-1375]
```

The weight limb of FR-231: the rate-table diff shows the exposure weight behind each cell, from a portfolio Dataset Version. `03` §5.1's diff route gains the portfolio parameter and the refusal `RL-1361` settles (DP-5); the portfolio frame aggregated to Σ exposure per cell key in Polars and passed as `weights`, on the 202 path too; negative tests for an absent key column, an unweighted diff that says so, and a hand-computed weighted mean; register row `FR-231 (F-W10-2)` discharged on merge. `PL-1267` Slice 7. Starts after Slice 2 closes and runs before Slice 3, one slice at a time; unblocks WK-675 Slice 5. Per the maintainer's acceptance of `PL-1267` (the 17:53:43 BST entry above), condition 1: `RL-1375` DP-1 (a2) applies, so the FD-1357 slice `SL-1377` merges first and this slice never runs concurrently with it (shared `RateTableKey`, `operations.py`, the `rate_tables` routes); its leaf plan also carries FD-1358 (the per-cell weight display) as `RL-1361` §F placed it. Leaf plan PL-1419 (minted from working id 9716; `draft`; filed 2026-10-05). **Activation needs:** the plan made `active` by a dated line; RL-1418 (minted from working id 9710; dm-1358) merged and minted, carrying the exact texts of DP-A (FD-1358: a separate paged cells route), DP-B (`03` §5.2's pure `exposure_weights`) and DP-C (`RL-1361` T11 re-anchored), which the maintainer (by delegation) decided on 2026-10-05 (12:58:22 and 13:00:09 BST); lane C (WK-675 S2) may run beside it under the maintainer's (by delegation) option (b) on `03` §5.1; the maintainer's dispatch GO and the lead's go in a separate activation PR. *(Plan cite added 2026-10-05 by the planner; working id 9716 reserved by the lead.)*
**Closed 2026-10-06** on the delta audit and its scoped re-audit (`handover/audit-s7delta-2026-10-06.md`, local), at the mint of ledger `LG-1444` (the executor's closing acts, `executor.md` mint step; `document-ids.md` §1.6).
(Activated 2026-10-05 as WK-673 Slice 7, on the maintainer's GO check, "2026-10-05 17:17:37 BST — DISPATCH GO: WK-673 Slice 7 (SL-1391 / PL-1419) on LANE A"; dispatch record DISPATCH-WK-673-SL1391-2026-10-05.)

#### SL-1436 — WK-673 fix slice — FD-1425: `to_wire` wires each consumed name to its producer over a stable topological order, and a quote input never shadows a produced value

```yaml
id: SL-1436
family: slice
title: WK-673 fix slice — FD-1425: to_wire wires each consumed name to its producer over a stable topological order, and a quote input never shadows a produced value
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05            # original date 2026-10-05, set at the draft; minted 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4d3be1414ad4dacdaa0c14ef49fb21853adbaed6
phase: P2
work: WK-673
corrected_by: []
relates: [FD-1374, RL-1263]
```

The fix for FD-1425 (HIGH, final, owner WK-673, before the P2 exit demo, ruled by the maintainer (by delegation) on 2026-10-05). `to_wire` resolves each consumed name to the producer seen so far in **list** order, so a valid saved algorithm whose list order differs from its dependency order prices wrongly and silently: a clamp listed before its producer skips the minimum premium (1507 against 5250), and a caller-sent key named like a produced value sets the price (1050 against 1507). The ruled fix: (a) `to_wire` iterates the interior steps in a stable topological order (Kahn, list order as the tie-break), so an already-ordered list wires exactly as today; (b) no save-time refusal; (c) a context key naming a step's produced value is refused. Reds first: `[in, B, A, out]` → 350, the clamp case → 5250, the shadowing case. Leaf plan PL-1435 (`draft`; filed 2026-10-05). **Serialises** with the FD-1420 fix (SL-1448, PL-1447: `score_one` and `_score_context_sync`; this slice goes first, the maintainer's (by delegation) tie-break) and with PL-1520 (WK-1178: `to_wire`). May run beside SL-1391 and the FR-240 fix (PL-1471), the dispatch record naming `03`'s distinct rows. **Activation needs:** FD-1425 minted; the plan's open decision points decided and the plan made `active` by a dated line; a free build lane (the maintainer's (by delegation) priority rule). *(Row cut 2026-10-05 by the planner; working ids 9568 and 9567, minted as SL-1436 and PL-1435, reserved by the lead.)* *(Delta 2026-10-05, after 17:30:13 BST, by the planner, on the maintainer's (by delegation) 17:25:07 BST urgent ruling, item 3: (c) moves to the WK-1178 emergency slice SL-1427 / PL-1426, which runs first. This slice keeps (a) and (b). It no longer serialises with PL-1447, and still serialises with PL-1520. **Activation needs, replacing those above:** FD-1425 minted; RL-1423 (T1) minted before PL-1435; PL-1426 merged and this slice rebased onto it; the plan made `active` by a dated line; a free build lane.)* *(Delta 2, 2026-10-05, after 17:35:05 BST, by the planner, on the 17:27:55 BST ruling, item 2: (R-b) is this slice's root. `to_wire`'s sink fan-in carries stale copies, and the planner proposes one ordered path to the sink (DP-R1 (i); bundle hash unchanged; it conflicts with PL-1520's `passThrough`-off). **Added activation need:** DP-R1 decided by the maintainer (by delegation).)* *(Delta 4, 2026-10-05, after 17:39:08 BST, by the planner, on the maintainer's (by delegation) 17:39:08 BST ruling: DP-R1 is ruled **(i), the ordered chain** (RL-1423, Amendment N2), so the Delta 2 activation need is met. Condition A: no `content_hash` changes, so every bundle compiled before the fix runs the chain under its old hash, and a replay of a pre-fix quote can differ where FD-1425's stale copy decided it; stated in the plan. Condition B: a golden replay (Task 2c) over a named case set (fremtpl2-demo@1, the bench-rating, bench-trace-size, bench-score-batch and bench-compiled-for algorithms, and the score fixture that golden.py's committed quotes use) must score identically before and after; any difference is a STOP for the maintainer (by delegation). `_model_call_handler` passes the context through and is in scope. **Serialises** with A-1, A-2 and A-3 (WK-1178, `_model_call_handler`). **Lands before PL-1520** (a plan dependency).)* *(Delta 5, 2026-10-05, after 17:51:03 BST, by the planner, on the maintainer's (by delegation) 17:51:03 BST entry, item 2: the trace re-score (`trace_handlers.py:98`) compares against the stored served summary and marks the row `mismatch` (`traces.py:257`), but `GET /api/v1/traces` lists that row without the mark (`api/traces.py` `TraceView`, `_filtered`). Task 2d is a red: the route carries the existing `status`, so a trace that did not reproduce is marked, never shown as the quote's trace. A spec text (T-M1) is owed first. **Added activation need:** the RL adopting T-M1 minted.)* *(Delta 6, 2026-10-05, after 18:01:45 BST, by the planner, on the maintainer's (by delegation) 18:01:45 BST entry, item 1: the hidden mismatch is a defect live on `main`, FD-1433, discharged by Task 2d; T-M1 is adopted by a new RL, RL-1434, not RL-1423. **Activation need:** RL-1434 minted.)*
(Activated 2026-10-05 as the FD-1425 wiring-limb fix slice, in lane B beside S7 (SL-1391, also WK-673), on the maintainer's (by delegation) GO, "2026-10-05 22:53:47 BST — DISPATCH GO: WK-673 SL-1436 (PL-1435, the FD-1425 wiring limb) on LANE B, under the 22:52:50 exception", under the exception "2026-10-05 22:52:50 BST — LANE B: a DATED EXCEPTION to RL-1263 for ONE pair (S7 SL-1391 and SL-1436, both WK-673); RL 9620 to mint after batch 2; D2 leave as is"; every other activation need met at 5ea31d5b; dispatch record DISPATCH-WK-673-SL1436-2026-10-05.)

(Closed 2026-10-06 on the slice audit (handover/audit-sl1436-2026-10-06.md) and Acceptance 11's 3-file test; the record is LG-1467, `docs/ledgers/LG-01467-wk-673-slice-sl-1436-fd-1425-to-wire-wires-by-dependency-order-and-fd-1433-s-trace-mark-pl-1435-task-ledger.md`.)

#### SL-1448 — WK-673 fix slice — ~~FD 9707~~ FD-1420: a lookup step reads the row in force as at its declared date

```yaml
id: SL-1448
family: slice
title: WK-673 fix slice — FD-1420: a lookup step reads the row in force as at its declared date
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-06            # original date 2026-10-05, set at the draft; minted 2026-10-06
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: caa4e411a9c07a389cf47092a923c7761b2b92dc
phase: P2
work: WK-673
corrected_by: []
relates: [FD-1374, RL-1313, RL-1263, SL-1409]
```

The fix for ~~FD 9707 (working id;~~ FD-1420 (HIGH, confirmed by the maintainer (by delegation) on 2026-10-05). A `lookup` step's `to_wire` translation matches the key only, under `hitPolicy: first`. `rows_as_at` orders rows by key and then `effective_from`, so every key with more than one row is priced on its oldest row. That is a mispricing on `/score`, `/score/compare` and the batch path. The fix adds a half-open `[effective_from, effective_to)` window per rule, inside the graph (DP-2 (a)). `as_at` may name only `effective_date` or a declared `date` input. That is checked at compile, and at run time the value must be a strict `YYYY-MM-DD` date (DP-1 (a)). `QuoteContext.effective_date` is unchanged, and tests pin how it parses (DP-3 (a)). Each path is red first, by its cause: the superseded row's rate is returned. No golden quote, freMTPL2 seed, or local `gipricing*` database (93 measured) holds a lookup step, so no recorded price moves. Leaf plan PL-1447 (`draft`). **Activation needs:** FD-1420 minted; a ruling record carrying DP-1 to DP-3 and the FR-221 text; the plan made `active` by a dated line; lane B after `SL-1409` merges, ahead of PL-1454 if this plan is active first, or else the next free build lane (the maintainer (by delegation), 2026-10-05 13:11:05 BST); never concurrent with PL-1520 (#1051), which edits the same `_decision_table_node` and `ALGORITHM_CHECKS` (RL-1263); the dispatch GO. *(Filed 2026-10-05 under working ids 9685 (this row) and 9688 (the plan), reserved by the lead.)*

(Activated 2026-10-06 as the FD-1420 fix slice, in lane A, on the maintainer's (by delegation) GO, "2026-10-06 01:53:50 BST — DISPATCH GO (CONDITIONAL): the FD 9707 fix (PL-1447 / SL-1448) on LANE A; B2 AGREED; and the idle-lane question", its conditions met per "2026-10-06 04:57:57 BST — #1227 read-back verified; ALL THREE LANES FREE: lane A activation now (conditional GO conditions met), and GO requests for lanes B and C asked (sent seconds before this entry)"; every other activation need met at 5351f116: FD-1420 and RL-1446 minted in #1230 (c6886bda), SL-1436 merged first in #1228 (2b83e089), SL-1430 merged in #1227 (5351f116); the lane is the GO's, lane A, where PL-1447 activation need 4 named lane B.)

(Closed 2026-10-08 on the slice audit (handover/audit-sl1448-2026-10-08.md; F1 and F2 accepted); ledger `LG-1487`, minted at this close (the executor's closing acts, `executor.md` mint step; `document-ids.md` §1.6).)

#### SL-1472 — WK-673 fix slice — the FR-240 family: model approval and compile refuse an unapproved custom objective or a control-intent factor

```yaml
id: SL-1472
family: slice
title: WK-673 fix slice — the FR-240 family: model approval and compile refuse an unapproved custom objective or a control-intent factor
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-06            # original date 2026-10-05, set at the draft; minted 2026-10-06
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 83ea509023d6d705d6f78fe74b7124fdf1375739
phase: P2
work: WK-673
corrected_by: []
relates: [RL-1263, SL-1409, PL-1408, RL-1470, FD-1469, FD-1422]
```

The fix for FD-1422 and FD-1469 (HIGH, a G2 blocker before the P2 exit demo, the maintainer (by delegation) 2026-10-05 13:38:03 and 14:12:13 BST). (a) The root: model approval refuses a model whose custom objective is not `approved` (`02` R4, `06` FR-359), as a computed flag `custom_objective_not_approved` refused by `ARTIFACT_FLAGGED` (DP-1). (b) `compile_bundle` follows each pinned model's own custom objective and refuses one not approved or better with `PIN_NOT_APPROVED` (FR-240's "transitively reachable", DP-2), so an objective deprecated after its model's approval is caught. An Admin override of the flag never reaches compile, proven red first (DP-1's condition). (c) Seed and compile refuse a `control`-intent Factor with `CONTROL_FACTOR_IN_RATEABLE_PATH`, registered by this slice, for every pinned table's key whatever its `rateable` (FR-88, DP-3, DP-4). (d) The direct custom-objective pin refusal gains its negative test, proven on broken input. Each is red first, by its cause. DP-1 to DP-4 decided (a) by the maintainer (by delegation), 2026-10-05 14:21:22 BST, items 35–38; a peril structure's models are a known gap owned by FD-1456. Leaf plan PL-1471 (`draft`). **Activation needs:** FD-1422 and FD-1469 minted; a ruling record in which a decision-maker adopts texts T1 to T4 (FR-240, FR-230, the seed route row and the owned-code line in `03`; `02` R4) and records DP-1 to DP-6 as decided (14:21:22 and 14:28:35 BST); the plan made `active` by a dated line; the build lane as ruled pre-mint (the maintainer (by delegation), 2026-10-05 15:28:26 BST, D1 (c), replacing the 14:28:35 placement): lane C after the FD-1421 fix, beside S7 only once S7's owned-codes append has merged, or after S7; serialised after the FD-1420 fix (PL-1447) on `compile.py`; Task 0's counts in `gipricing` and the slice's own test DB read at dispatch (a bad row in `gipricing` stops with its ids); the dispatch GO. *(Filed 2026-10-05 under working ids 9647 (this row) and 9649 (the plan), reserved by the lead.)*

(Activated 2026-10-08 as the FR-240 family fix slice, in lane A, on the lead's GO "2026-10-08 12:24:44 BST — LANE A DISPATCH GO (conditional on #1236's verified read-back) for WK-673 PL-1471 / SL-1472, the FR-240 family fix: the FIRST slice under L1 (a')", under L1 (a') with no activation PR; PL-1471's front-matter `status` moves `draft → active` in the slice PR, its body unedited; ledger LG-1533.)

#### SL-1503 — WF-699 E1: FR-242's drafted change summary, over HTTP

```yaml
id: SL-1503
family: slice
title: WF-699 E1 — FR-242's drafted change summary, over HTTP
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-08            # original date 2026-10-05, set at the draft; minted 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4d3be1414ad4dacdaa0c14ef49fb21853adbaed6
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1267, SL-1389, SL-1391, CR-838]
```

`03` FR-242's drafting limb (WF-699 E1): `GET /api/v1/rating-versions/{id}/change-summary-draft` drafts a change summary from the structural diff (`diff_algorithms`) and each re-pinned rate table's diff against `_baseline`'s most recently approved version, for the actuary to edit and submit; it writes nothing. Cut on the maintainer's (by delegation) entry "2026-10-05 17:14:54 BST — FD 9572 placement accepted; WK-673 S4/S5/S6, A-1, A-2 and CR-838 DECISIONS (1–8)", item 4: "E1 OWNER: its OWN small WK-673 slice beside S5 (it needs only diff_algorithms, the rate-table diff and _baseline, all on main; off the critical path). ACCEPTED; the planner cuts the row and leaf." The owner RL-1505 cites for `CR-838`'s FR-242 correction (same entry, item 8). Leaf plan PL-1502 (`draft`; ~~five decision points open~~ *(pre-mint note, 2026-10-05, below)* its decision points ruled, RL-1498). It may run beside `SL-1389` under RL-1445 condition 2 if the dispatch record names both; its `03` §5.1 row serialises with `SL-1391`, WK-675 S2 and PL-1429 unless the maintainer dates an option.

*(Pre-mint note, 2026-10-05, written 18:41:17 BST (`TZ=Europe/London date`), by the planner, on the lead's order (capacity fill, Part D item 3); the row's text above is kept, one phrase struck.)* **FR-242 in WK-673.** This slice delivers `03` FR-242's drafting limb (`03-rating-engine.md:139`: "It is generated as a draft from the structural and rate-table diffs and edited by the actuary"), and FR-242's required-field limb is written by `SL-1389`, whose `submit_for_review` writes the version's `change_summary` (DP-E1-6 (a)). Both are ruled in RL-1498 (#1199 @`82d801c6`), on the maintainer's (by delegation) entry headed "## 2026-10-05 17:34:57 BST — E1 DPs (dm-e1 memo handover/dp-memo-e1-2026-10-05.md): all six ADOPTED as recommended; S1 yes; S2 yes; PL 9578 noted", whose lines PL-1502 quotes: "DP-E1-6 (a): S5's submit_for_review WRITES row.change_summary, with a red test" and "S1: YES. DP-E1-6 (a) goes into PL-1500's scope (#1181 …)". The schema's requirement on a `draft` row is F27's (`FD-934`), not WK-673's (RL-1498 item 7). WK-673's "From Workstreams" line (`### WK-673`, above) does not name FR-242. Adding it is a Work-scope amendment, which the lead makes, as at the 2026-09-30 amendment of that line; this row is the planner's and records the scope only. RL-1498 also records, as already ruled at "2026-10-05 17:28:27 BST", that this slice's `03` §5.1 row is applied after `SL-1391`, WK-675 S2 (RL-1473) and PL-1429 (RL-1428) have merged, and that it may run beside `SL-1389` when both dispatch records name each other.

(Activated 2026-10-10 as WK-673 E1, on the dispatch GO "2026-10-10 21:41:05 BST — RL-1445 CAP: AMENDED by dated line (counting unit = gate or measurement, with guard rails); GO SL-1541 (WS-1 (a)); OP-1503-1 (a); SL-1575 noted", item 3: authored now, its `03` §5.1 texts T1 and T2 applied after WK-675 S3 and S4 have merged, on main, re-anchored by content; ledger `LG-1642` (then working id 9978), `PL-1502` set `active` in the same commit.)

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge turn; ledger `LG-1642`, minted 2026-10-11 from working id 9978. `PL-1502` stays `active`.)

#### SL-1678 — WK-673 fix slice — FD-1679: FR-242's drafted change summary refuses a version pinning two versions of one rate-table slug

```yaml
id: SL-1678
family: slice
title: WK-673 fix slice — FD-1679, FR-242's drafted change summary refuses a version pinning two versions of one rate-table slug
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 604ea084c96efe93f521fb9ba17738e05241e61a
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1677, FD-1679, PL-1267, SL-1503, RL-1498, RL-1538, SL-1543]
```

The loud guard for FD-1679 (HIGH, owner WK-673). `_pins_by_slug` (`backend/src/app/platform/rating_versions.py:1404-1408` at `604ea084`) keys a version's rate-table pins by slug, so the last ref wins: with two versions of one slug pinned (valid input under `RL-1538`), FR-242's drafted change summary silently omits one table's change or reports a wrong from/to pair. The slice makes `GET /api/v1/rating-versions/{id}/change-summary-draft` refuse with **409 `VALIDATION_FAILED`**, naming FD-1679 and the slug, when the candidate's or its baseline's rate-table pins carry one slug twice; `POST /api/v1/rating-versions` stays permissive (`RL-1538`). Write set: `_pins_by_slug` and `draft_change_summary_for`'s docstring in `rating_versions.py`, `backend/tests/test_rating_version_change_summary_route.py`, and one dated clause on `03` §5.1's change-summary-draft row. Reds first on `main` through the HTTP create route (both pin orders, and the baseline side); a first version with no baseline is still answered. Requirements: `03` FR-242 (drafting limb), `03` FR-237 (read only). Ordered by the maintainer's (by delegation) entry "2026-10-12 05:43:54 BST — [FD-1679]: HIGH (not MEDIUM), owner WK-673; a LOUD GUARD merges BEFORE SL-1543" and cut as a standalone row by the maintainer's (by delegation) entry "2026-10-12 05:44:45 BST — [FD-1679] is LIVE: (a) a standalone tiny WK-673 row NOW; create stays permissive (RL-1538); PLUS a sweep for the same defect class" (`to-lead.md`). **Merges before `SL-1543`.** The real pairing fix is `PL-1677`'s DP-P1, open for WK-673's plan, not this slice. Work-plan delta `PL-1677` (`active`). **Activation needs:** the delta ACKed and minted (the maintainer's (by delegation) entry "2026-10-12 05:57:57 BST", and this row's mint PR); no in-flight writer on the write set, or the dispatch record names it; a build slot and the single gate (`RL-1445` item 1). *(Row cut 2026-10-12 by the planner; working ids 9897 and 9896 reserved by the lead, eta "2026-10-12 05:45:46 BST".)* *(Minted 2026-10-12 as SL-1678 from working id 9897, with PL-1677 from working id 9896 and FD-1679 from working id 9895, in the early-mint PR, on the maintainer's (by delegation) entries "2026-10-12 05:57:57 BST" and "2026-10-12 05:58:56 BST" (`to-lead.md`); a quoted entry header shows the minted id in brackets.)* *(Activated 2026-10-12 (`active`), on the lead's from-lead entry "2026-10-12 06:05:28 BST — GO SL-1678" (`channel/from-lead-2026-10-09.md`), which cites the maintainer's (by delegation) entries "2026-10-12 05:57:57 BST" and "2026-10-12 05:58:56 BST"; executor `executor-sl1678`; ledger `LG-1681` (minted from working id 9899); branch `sl-1678-wk673-fd1679-guard`. `PL-1677` is `active` in the same commit.)*

(Closed 2026-10-12 as a Slice, closing acts at the mint turn in the slice PR, on the lead's merge; ledger `LG-1681`, minted from working id 9899; plan `PL-1677` stays `active` for DP-P1. Gate at `d01cf107`: check 31 only, accepted by the lead (from-lead "2026-10-12 07:38:09 BST"). Audit: written 2026-10-12 by `auditor-sl1678`, in `LG-1681`'s Audit section; the lead's verdict is not yet given.)

#### SL-1695 — WK-673 fix slice, Stage A — FD-1660: the loud guard, attribution refuses a sub-graph mount difference with a coded error naming FD-1660, and WF-699 D6 asserts it

```yaml
id: SL-1695
family: slice
title: WK-673 fix slice, Stage A — FD-1660, the loud guard; attribution refuses a sub-graph mount difference with a coded error naming FD-1660, and WF-699 D6 asserts it
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 50bbdd96b2154cb4eb79ccf91658191e51ab8906
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1694, FD-1660, PL-1267, SL-1387, SL-1527, SL-1543]
```

Stage A of the FD-1660 fix (HIGH, owner WK-673), cut as its own slice by RL-1686 DP-S (i), on the maintainer's (by delegation) entries "2026-10-12 02:43:49 BST — DP-G: exemption (i) REFUSED; …" (the guard's scope) and "2026-10-12 07:44:13 BST — Three dropped decision-maker hand-offs: (1) RL 9852 = (A), with 3 conditions; …" item (1) (`to-lead.md`). In `attribute` (`packages/pricing-core/src/pricing_core/rating/analysis.py`, after `_check_groups` `:986`, before `_check_dependence` `:987`), attribution **refuses** when the structural diff carries any `sub_graph_mounts` difference at any K, or either side mounts a sub-graph and K ≥ 2, with an error that is both an `AttributionError` (`VALIDATION_FAILED`) and a `CodedError`, declared in `analysis.py`, whose fixed, input-free text says sub-graph mount differences are not yet attributable, names FD-1660 and says attribution of sub-graph mount changes is unavailable until SL-1696 (minted id), then the `mount_point`s; so `safe_error_text` keeps it and the Dislocation Job's stored error names the finding (condition (a); RL-1686 DP-W write 1). The WF-699 journey's D6 asserts that refusal; D7 prints "SKIPPED D7 — FD-1660 guard", and D8, E4, E6, E8, E9, DEP and S1 print `SKIPPED` lines naming FD-1660 and SL-1696; `test_wf699_journey.py` is updated to assert it, **no test deleted** (condition (b); DP-W write 2); condition (b)'s grep is re-run at the slice's base and recorded in the LG (DP-W write 3). Reds first on `main` by cause (G1 to G4, the text test, the raise-site enumeration, the journey's D6). **Write set:** `analysis.py` (the class and the guard), `packages/pricing-core/tests/test_rating_attribution.py`, `packages/pricing-core/tests/test_quote_input_raise_sites.py` (one case), `examples/fremtpl2/journey.py`, `backend/tests/test_wf699_journey.py`, `examples/fremtpl2/README.md` (one dated sentence), `docs/specs/03-rating-engine.md` (**one dated interim line only**, verbatim from the maintainer's (by delegation) entry "2026-10-12 08:09:39 BST" item 4, under FR-264 and at the end of §4.6), its LG; **not** `backend/src/`, `packages/model-schema/`, `docs/contracts/`, `frontend/`. Requirements: `03` FR-1399 (its existing refusal, no text change), FR-264 and §4.6 (the interim line), FR-266 and FR-1398 (read), FR-217 (read only); `WF-699` D6; NFR-499. Plan `PL-1694` (a WK-673 Work-plan delta relating `PL-1267`; `draft`), Acceptance 1–10, Tasks "SL-1695". **Activation needs:** RL-1686 on `main` (D14, #1298) and this row, SL-1696 and PL-1694 minted (this mint PR), so the guard's text and the `SKIPPED` lines carry SL-1696; **the interim `03` line in Stage A's commit with the code** (the 08:09:39 entry, item 4); SL-1527 on `main` (met); **serialised with SL-1543** on `journey.py` and `test_wf699_journey.py` (the second to merge re-merges `main` and re-runs the journey); a build slot and the single gate. **Merges before SL-1696**, which is gated right after it. *(Row cut 2026-10-12 by the planner, planner-wk673-recut, on RL-1686 DP-S (i); working id 9851 reserved by the lead, named in RL 9852's disclosure. Minted 2026-10-12 as SL-1695 from working id 9851, with PL-1694 from working id 9807 and SL-1696 from working id 9850, in the early-mint PR, on the maintainer's (by delegation) entry "2026-10-12 08:09:39 BST" and the lead's from-lead "2026-10-12 08:09:58 BST"; RL-1686 is minted from working id 9852 in D14. Quoted entry headers keep their working ids.)*

(Closed 2026-10-14 as a Slice, closing acts in the slice PR, on the lead's merge; ledger LG-1718 `closed`, minted 2026-10-14 from working id 9637. `PL-1694` is `active`: a plan's lifecycle has no `closed` (draft, active, superseded, retired), and it is not superseded or retired, because SL-1696 (Stage B) is gated on this merge. Audit written in LG-1718 (Audit section, by `auditor-sl1695`, 2026-10-14). **FD-1660 stays open until SL-1696:** the guard refuses a sub-graph mount difference, it does not fix attribution.)

#### SL-1696 — WK-673 fix slice, Stage B — FD-1660: attribution carries sub-graph mounts (a mount is a derived change, a subset carries its mounts and pins; WF-699 D7 decomposes)

```yaml
id: SL-1696
family: slice
title: WK-673 fix slice, Stage B — FD-1660, attribution carries sub-graph mounts (a mount is a derived change, a subset carries its mounts and pins; WF-699 D7 decomposes)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fc4401dcad789692f79f6c3ffc058c1c3921b7b9
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1694, FD-1660, PL-1267, SL-1387, SL-1527, SL-1543]
```

The fix slice of FD-1660 (HIGH, owner WK-673), on to-lead "2026-10-12 02:29:16 BST — SL-1527 D7: (A) ACCEPTED; FD owner WK-673 (not WK-1178), MEDIUM; (C) gets its OWN WK-673 slice before G2, planned now and run beside SL-1543", "2026-10-12 02:34:38 BST — FD 9804 widened to 3 limbs: ACCEPTED, MEDIUM PROVISIONAL with a named re-rate trigger; PL 9807 as a §1.6 map delta: ACCEPTED" and "2026-10-12 02:35:40 BST — FD 9804 RE-RATED HIGH now (code read), confirmed or reverted by R3; PL 9807 orders a LOUD GUARD first". Attribution (`packages/pricing-core/src/pricing_core/rating/analysis.py`, SL-1387's code) ignores sub-graph mounts: a partial subset keeps the baseline's `sub_graphs` (`_subset_algorithm`, `:742-765`), drops every sub-graph pin (`_subset_pins`, `:768-799`; `_PIN_KINDS`, `:484-489`), and a mount difference is no derived change (`_derive`, `:559-674`). **The fix (Stage B):** per RL-1686 DP-W (a), DP-1 (a), DP-2 (i), DP-3 (i), DP-T: a mount is derived like a step by its `mount_point` (`step_added` / `step_removed` / `step_changed`, never `table_repointed`; no new `DeltaKind`), a subset carries the baseline's mounts with its own mount changes applied and their pins (`sub_graphs` joins `_PIN_KINDS`), `_check_dependence` treats a mount as a node in both directions; `03` FR-1398 and FR-1399 gain T2 and T1 as RL-1686 adopted them; SL-1695's guard, its coded class, its tests' guard assertions and its `SKIPPED` lines are removed or flipped; `WF-699` D7 re-lands the two-group split from `salv-sl1527-d7-2group` @`e14a81e5`. **Write set:** extends SL-1695's in `analysis.py`, `test_rating_attribution.py`, `test_quote_input_raise_sites.py`, `journey.py`, `test_wf699_journey.py` and the README, plus `docs/specs/03-rating-engine.md` (strikes SL-1695's interim line under FR-264 and §4.6 in place, and writes T1, T2) and its LG. Requirements: `03` FR-266, FR-1397, FR-1398, FR-1399, FR-264, FR-217 (read only); NFR-495, NFR-496 applied. Plan `PL-1694` (a WK-673 Work-plan delta relating `PL-1267`; `draft`; every DP ruled by RL-1686 and the maintainer's (by delegation) entries of 02:43:49 and 07:44:13), Acceptance 11–21, Tasks "SL-1696". **Activation needs:** **SL-1695 merged** (the maintainer's (by delegation) entry "2026-10-12 07:44:13 BST" condition (c): *"Stage B is planned NOW and gated right after Stage A on WK-673's lane, as the G2 item it is"*); RL-1686 on `main`; **serialised with SL-1543** on `examples/fremtpl2/journey.py` and `backend/tests/test_wf699_journey.py` (the second to merge re-merges `main` and re-runs the journey); a free build lane. **G2 is met only when SL-1543, SL-1695 and this slice have merged** (02:29:16, item 3; the lead's D13 delta line). *(Row cut 2026-10-12 by the planner, planner-wk673-c; working ids 9850 and 9807 reserved by the lead, `handover/eta.md` 2026-10-12 02:29:58 BST. Re-cut 2026-10-12 by the planner, planner-wk673-recut, on RL-1686 DP-S (i): Stage A moved to its own row, SL-1695, and its exemption clause dropped (DP-G, the maintainer's (by delegation) entry "2026-10-12 02:43:49 BST"); needs amended to "SL-1695 merged". Minted 2026-10-12 as SL-1696 from working id 9850, with PL-1694 from working id 9807 and SL-1695 from working id 9851, in the early-mint PR, on the maintainer's (by delegation) entry "2026-10-12 08:09:39 BST" and the lead's from-lead "2026-10-12 08:09:58 BST"; RL-1686 is minted from working id 9852 in D14. Quoted entry headers keep their working ids.)*

*(Dated line, 2026-10-14: SL-1696 is `active`, built under the maintainer's (by delegation) early-build GO, the maintainer's (by delegation) `to-lead` entry "2026-10-14 15:25:12 BST". Conditions: (a) no gate, PR or status change until SL-1695 merged, lifted when it merged as `beee5ebedcfebc03c1658728442827960975392a`; (b) re-merge SL-1695 if its head changed before its merge, it did not; (c) after the merge, re-merge `origin/main`, re-run the reds and targeted tests, then report gate-ready; (d) the interim 03 FR-264 / §4.6 line is struck in place with `~~…~~` and a dated note, checked at ACK; (e) the reds shown red by cause against `f704f20f` before the fix. Ledger working id 8050, minted as LG-1732 in the SL-1696 PR (`docs/ledgers/LG-01732-…`).)*

(Closed 2026-10-14 as a Slice, closing acts in the slice PR, on the lead's merge; ledger LG-1732 `closed`, minted 2026-10-14 from working id 8050. Gate at `279970f5`: Step 0 (condition (e)) passed, ruff, mypy, import_linter, req_coverage, contracts and the frontend half exit 0, the demo's D7 decomposes and the page answers 200; `audit-docs` and 13 audit-on-the-real-tree tests were red only on check 31's working-id gap (the cascade this mint clears). The interim `03` FR-264 / §4.6 line is struck in place, with a dated note. Audit to be written in LG-1732 (Audit section, by `auditor-sl1696`). **FD-1660 is proposed for discharge in LG-1732**: the discharge is the auditor's proposal and the lead's record. **Owed, not in this PR:** the D7 split test's real-derived-list fixture (LG-1732), owed to SL-1543 (20:25:11), through its own gate. `PL-1694` stays `active`: no clause of the plan retires it at Stage B, and it is a delta to the still-active `PL-1267`.)

#### SL-1702 — WK-673 fix slice — RL-1707 / FD-1679: FR-242's drafted change summary pairs a rate table's versions through the `table` step that names them, and refuses no pin set

```yaml
id: SL-1702
family: slice
title: WK-673 fix slice — RL-1707 / FD-1679, FR-242's drafted change summary pairs a rate table's versions through the table step that names them, and refuses no pin set
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-14
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 36e2610ab8135bc3b3563464e7f5f719713b168b
phase: P2
work: WK-673
corrected_by: []
relates: [PL-1701, RL-1707, FD-1679, PL-1267, PL-1677, SL-1678, LG-1681, RL-1498, RL-1538, SL-1543]
```

The fix RL-1707 (minted from working id 9996; `PL-1677`'s DP-P1, ruled (a′)) obliges, confirmed by the maintainer's (by delegation) entry "2026-10-14 09:42:05 BST — RL 9996 (DP-P1) CONFIRMED as drafted; fix slice to be cut now; G2 conditional; SL-[…] fact corrected (re lead 09:41:01)" (the elided id is an unminted slice id in the entry header, elided so check 32 does not read it as a citation) (`to-lead.md`). `GET /api/v1/rating-versions/{id}/change-summary-draft` pairs a rate table's versions in two passes: each `table` step by `step_id`, as FR-219 pairs steps; then a pin difference no step entry names, by slug only where it is the one such ref on each side, else one entry per ref. No pin set is refused: SL-1678's guard (`_pins_by_slug`, `backend/src/app/platform/rating_versions.py:1405-1426` at `36e2610a`) is deleted and its three tests flipped to RL-1707's cases C3b and C3c. `RateTableChange` gains `step_id: str | None = None`; `docs/contracts/openapi/generated.json` is regenerated, and the frontend change is the VCS-ignored regenerated client only. Write set, exactly RL-1707 "What it obliges": `rating_versions.py` (`draft_change_summary_for`, `_pins_by_slug` deleted), `backend/src/app/platform/change_summary.py` (the pure pairing, the sort, `_table_line`), `packages/model-schema/src/model_schema/rating.py`, `generated.json`, `backend/tests/test_rating_version_change_summary_route.py`, `backend/tests/test_change_summary_draft.py`, `03` FR-242 (T1) and the §5.1 change-summary-draft row (T2), and the slice's `LG-`. Reds first on `main`, each by its cause: R1–R5 and R8 by the guard's 409, R6 by slug pairing, R7 and U1–U2 by the missing field; E1 and the first-version test stay green unedited; a broken-input proof. Requirements: `03` FR-242 (drafting limb); FR-219, FR-231, FR-232, FR-237 and FR-1399 read only. Discharges FD-1679's remaining limb, DP-P1. Work-plan delta `PL-1701` (minted from working id 8002, `draft`). **On the G2 path: merges before `SL-1543`.** The rule is the maintainer's (by delegation) 09:42:05 item 3: *"if E1's version pins two versions of one slug against an approved baseline, the fix slice JOINS the G2 path and merges before SL-1543. SL-1543 must not change E1's `expect=200`, re-order the journey to dodge the guard, or skip E1 (no faked step, as in my 12 Oct rulings). If E1 is not affected, the fix slice runs in parallel and is off the G2 path."* Its condition is met by the lead's E1 read, from-lead "2026-10-14 09:44:28 BST" item (1) (under PL-1542 Task 3 B1, RV3 pins two versions of one slug against the approved baseline, so the guard answers E1 with 409), and confirmed by the maintainer's (by delegation) entry "2026-10-14 09:45:05 BST" item (C): *"SL 8003 is ON the G2 path and merges BEFORE SL-1543. Identical-ref dedupe: a red in SL 8003, as you said."* Also red first: E8 establishes whether create dedupes an identical `slug@version` listed twice, and R8 shows the guard refusing one; what the draft does with it is `PL-1701`'s DP-5, ruled (a) set semantics by the maintainer (by delegation), "2026-10-14 10:00:17 BST" (B). **Activation needs:** RL-1707 minted; DP-5 ruled; this delta ACKed and minted; no in-flight writer on the write set, or the dispatch record names it (`generated.json` and `03` are shared with in-flight branches, `PL-1701` activation need 4); a build slot and the single gate (`RL-1445` item 1). *(Row cut 2026-10-14 by the planner; working ids 8002 and 8003 reserved by the lead, eta "2026-10-14 09:42:42 BST".)*

*(Dated line, 2026-10-14, `executor-sl1702`: activated at GO, the maintainer's (by delegation) entry "2026-10-14 13:32:07 BST" (`to-lead.md`), relayed by the lead; plan `PL-1701` set `active` in the same commit.)*

*(Closed 2026-10-14 as a Slice, closing acts in the slice PR, on the lead's merge; ledger `LG-1731`, minted from working id 8048; plan `PL-1701`. Audit: written 2026-10-14 by `auditor-sl1702` at `ce26e05a`, in `LG-1731`'s Audit section, proposed CLEAN and adopted conditionally by the lead. Gate at `3e087672`: audit-docs check 31 only after the docs fixes; one pytest failure outside the docs-audit tests (the FD-1747 rate-limit flake) and one FE failure (RatingDesignView FR-1530, classified main's flake), both in the ledger's Gate section.)*

#### SL-1985 — WK-673 fix slice — FD-1495: a pinned model's consumed Factors are derived from the fields each arm carries, an empty derived set is refused, and a control-intent factor is refused in the rateable path

```yaml
id: SL-1985
family: slice
title: WK-673 fix slice — FD-1495, a pinned model's consumed Factors derived per arm and refused when empty, CONTROL_FACTOR_IN_RATEABLE_PATH on a model, a peril component and an offset model
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-03   # drafted 2026-11-03 under working id 8303; minted as SL-1985
owner: lead
tree: 9a61d908755c5b2ebc1077cd81f8cc1d6ccc1520
phase: P2
work: WK-673
corrected_by: []
relates: [FD-1495, LG-1986, PL-1984]
```

Row 1 (S-a) of `PL-1984`: FD-1495, the GLM arm of the FR-240 control-factor check. A pinned model's consumed Factors come from the fields each arm carries (`feature_order` for a GBM, the coefficient keys for a GLM), an empty derived set is refused, `CONTROL_FACTOR_IN_RATEABLE_PATH` is raised on a model, a peril component and an offset model, and the save check at `backend/src/app/platform/rating_algorithms.py` derives its Factors the same way. Red first; the red tests and the gate are recorded in `LG-1986`.

(Minted 2026-11-03 from working id 8303, on the maintainer's GO "2026-11-03 16:28:44 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); plan `PL-1984` (working id 8302), ledger `LG-1986` (working id 8304); executed on branch `sl-8303-wk673-fd1495-control-factor`. Closed at the slice's merge by the closing acts, not here.)

#### SL-1997 — WK-673 fix slice — FD-1490, FD-1578, FD-1651, FD-1481 and SL-1389's five owed red-first proofs: the rest of the remediation, S-b

```yaml
id: SL-1997
family: slice
title: WK-673 fix slice — FD-1490 (registry entry dropped), FD-1578 (input-free AttributionError, a CodedError), FD-1651's two broken-loop proofs, FD-1481's 15-digit echo, and SL-1389's five owed red-first proofs
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-04   # drafted 2026-11-04 under working id 8305; minted as SL-1997
owner: lead
tree: 012ec9fbfb42313a7df8df601e7d8abda0989a16
phase: P2
work: WK-673
corrected_by: []
relates: [FD-1490, FD-1578, FD-1651, FD-1481, FD-1982, LG-1998, PL-1984]
```

Row 2 (S-b) of `PL-1984`: FD-1490's registry entry is dropped (FR-227, `RL-1958` item 1); `AttributionError` messages become input-free and the class becomes a `CodedError` (FD-1578, NFR-499); the two FD-1651 broken-loop proofs and SL-1389's five owed red-first proofs are recorded (`FD-1982`); FD-1481's 15-digit echo is pinned. Red first; the red tests and the gate are recorded in `LG-1998`.

(Minted 2026-11-04 from working id 8305, on the maintainer's GO "2026-11-03 16:28:44 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger `LG-1998` (working id 8306); plan `PL-1984` (filed as working id 8302; its duplicate `PL 8302` removed at this mint, ruling (a) of to-lead "2026-11-04 07:39:25 GMT"); executed on branch `sl-8305-wk673-remediation`. Closed at the slice's merge by the closing acts, not here.)

### WK-674 — Deployment: environments, atomic switchover, rollback, shadow — **and the tenancy mechanics ADR-710 requires**

```yaml
id: WK-674
family: work
title: Deployment: environments, atomic switchover, rollback, shadow — **and the tenancy mechanics ADR-710 requires**
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 384): Deployment: environments, atomic switchover, rollback, shadow — **and the tenancy mechanics ADR-710 requires** | FR-267, FR-268, FR-269, FR-270, FR-271, FR-272; `07` FR-428, FR-429, FR-430, FR-431, and added 2026-08-15 by OQ-540's decision: **FR-436** (a deployment refuses to start against another tenant's database) and **FR-18** (a Job records the platform build, because version skew between tenants is now permanent). Any earlier `Job` migration should carry FR-18's column rather than wait for this *(Corrected 2026-09-29 by the lead, per `PL-1237`'s Scope note, amended by the maintainer's answer Q843-2: "The roadmap WK-674 row edit is the lead's, after the map is accepted." Added: `07` **FR-437** (the reference identity provider, `07:153`), **FR-412**'s memory half (`07:101`) and **FR-415**'s worker service (`07:104`); and `CR-1212`'s **FR-434**, **FR-435**, **NFR-531**, **NFR-534**, **NFR-489**, **NFR-490**, **NFR-502**, **NFR-493**'s linearity limb and **NFR-496**'s prod-sampling limb. **The F1 obligation:** the Work is done only when the switchover meets the F1 acceptance test on the deployment path this Work builds, not on a loopback mirror (`PL-1237` Goal).)* — **close audit filed (CR-2071), interim, acceptance owed** *(dated 2026-11-06 by the executor, on to-lead "2026-11-06 09:54:01 GMT": PROPOSED not ready at `9852f004`; the Work stays `active` and the close is the user's dated line)*

**2026-10-09 — the Work-plan delta for Slices 4 to 6 is PL-1537** (draft), the Lean P2 L5 delta written after the 2026-10-08 re-plan: it sets Slices 4, 5 and 6 as rows with their write sets, FR-452's management-API limb in Slice 4, NFR-501 placed in Slice 5 and Slice 6 named rung 5. Recorded in the docs batch D1.

*(Dated acceptance line, 2026-11-09, docs batch 32, by the executor, on the maintainer's (by delegation) entries "2026-11-09 10:09:00 GMT" (D-5) and "2026-11-09 16:27:43 GMT" (D-3 and WK-674): WK-674 is **CLOSED** by the maintainer by the user's delegation of 2026-11-09. The user's words, Mon 9 Nov ~10:09 London: "WK-693, WK-674, WK-690 and WK-1178: plz close them on behalf of me if you are happy with the outcome". The 10:09:00 entry held WK-674 until S3's NFR-489 exit reading and D-3; the 16:27:43 entry gives both. D-3 took the budget branch: NFR-489's budgets stand and a dated amendment line on the requirement records the P2 exit reading, UNMET on the 8-vCPU non-spec host (D5.12 at an offered 100 rps, n = 1, N = 4: p99 101.915 ms against 15 ms), accepted for the P2 close as an interim, with the remedy question re-opened on the spec host in P3-A (D-2). **FD-1836 and FD-1411 are carried by name to P3-A, and F38 with them.** Acceptance is recorded in [`CR-2071`](closures/CR-02071-wk-674-close-audit.md) §Acceptance. The P2 close line itself stays the user's.)*

#### SL-1255 — Slice 1: tenancy and provenance (FR-436, FR-18)

```yaml
id: SL-1255
family: slice
title: Slice 1: tenancy and provenance (FR-436, FR-18)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237, PL-1239, RL-1253]
```

*(Dated line, 2026-11-05, docs batch 11, by the auditor, on to-lead "2026-11-05 11:23:52 GMT": F1 reassigned to WK-1178 by register :442, confirmed 2026-11-05; WK-1178 owes F1's harness and reading or its own carry. The 3 drops F1 saw in m-n4-r1 go with it: PL-1237:116's open question moves to WK-1178's row, else it stays on WK-674's row after F1 moves.)*

A deployment is bound to one tenant and refuses to start when its database, blob or broker marker names another; every Job records the platform build it ran on. `PL-1237` Task 1; leaf plan `PL-1239`, its decision points ruled by `RL-1253`. First in the chain: nothing precedes it. *(Closed 2026-09-30 by the auditor: `#933` merged as `aa14e90dd77c7461aa35cc6461557b129959463f` on the maintainer's MERGE-ACK; auditor-933's slice audit: the full audit at `7a63809d` was NOT CLEAN, solely on F1 (the check-31 id gap 1260→1262, a merge-order finding that cleared when #927 merged), closed at `a8d2dfd9`; CLEAN at the deltas `a8d2dfd9` and `7f4468a5`; acceptance verified on `origin/main` at that SHA; `LG-1262` set `closed`. The FR-18 dossier half (`06` FR-376) is carried to WK-680, not delivered here.)*

#### SL-1302 — Slice 2a: the approval guard (only the decision path writes approved; FR-351)

```yaml
id: SL-1302
family: slice
title: Slice 2a: the approval guard (only the decision path writes approved; FR-351)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: daa7f5f8d6f0ff80dee7dfccf8ca18309d626816
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237, PL-1303]
```

A database trigger, primary, on every approval-capable table refuses `approved` outside the approval decision path; the test database is shown to carry it. Cut 2026-09-30 from Slice 2 by the maintainer's acceptance of the split (to-lead.md, `2026-09-30 11:48:28 BST`; "S2a (the approval guard, first) and S2 (deployment), per #973's self-review option (b)"). Leaf plan `PL-1303` (minted 2026-09-30 with this row in the lead's mint train; filed under working ids 9923 and 9922); the guard is `RL-1301`'s (#971) evidence-based trigger: an artifact row reaches `approved` only with a matching approved approval request, the validation tables accept evidence or the decision flag while their allowance lasts, and `approval_requests` takes the flag behind `decide`'s guards. Starts after Slice 1 closes (it has); **Slice 2 follows it**, in the same lane, never concurrently.

**Closed 2026-09-30** at #997's merge, `8d5c67a56c27a9dcbba8d4e4ad28a1895e1dd862`, on a CLEAN slice audit (auditor-close1255 at `4a2423f2`, per the lead handover `lead-handover-2026-09-30.md`) and the lead's merge (CLAUDE.md §13); the maintainer's MERGE-ACK ("2026-09-30 16:58:01 BST — MERGE-ACK #997") and read-back ("2026-09-30 16:58:35 BST — #997 read-back verified") confirm it. Its ledger is `LG-1324`. The row read `active` after the merge and was flipped here, a forward status, by the auditor at `origin/main` 248dbf11.

#### SL-1256 — Slice 2: the Environment and Deployment record (FR-267, FR-428, FR-429, FR-272 audit and NFR-498 for deploy)

```yaml
id: SL-1256
family: slice
title: Slice 2: the Environment and Deployment record (FR-267, FR-428, FR-429, FR-272 audit and NFR-498 for deploy)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237]
```

The Environment and Deployment records, promotion order and their audit limb for deploy (FR-272, NFR-498), with the carried rulings. `PL-1237` Task 2. Starts after Slice 1 closes; its leaf plan also waits on `OQ-1234` (the maintainer's acceptance line on `PL-1237`).

*Dated 2026-10-03 (at PL-1392's mint): the leaf plan is now **`PL-1392`**, which **supersedes `PL-1306`** on the maintainer's entry "2026-10-01 10:10:32 BST — WK-674 S2 currency audit: ORDER AMENDED to (b) S2 → FD-1356 fix; a superseding PL for S2; …" and its 10:10:46 addendum: the 7 new routes typed both ways, Acceptance 8 Branch A, order (b) S2 → the FD-1356 fix, and never concurrent with FD-1335 Part A's slice (both edit `score.py`). This row's status and fields are unchanged.*
(Activated 2026-10-03 as WK-674 Slice 2, on the maintainer's GO check, "2026-10-03 20:02:13 BST — DISPATCH GO: WK-674 Slice 2 (SL-1256 / PL-1392) on lane A; executor-1256 starts after #1087 merges"; dispatch record DISPATCH-WK-674-SL1256-2026-10-03.)

(Closed 2026-10-04 as a Slice, on a clean audit and the lead's merge: audit `handover/audit-sl1256-2026-10-04.md`; dispatch record `DISPATCH-WK-674-SL1256-2026-10-03` Delta 10; ledger `LG-1405`.)

#### SL-1257 — Slice 3: environment isolation (FR-430, FR-431, register F54 and F48, NFR-496 prod-sampling limb)

```yaml
id: SL-1257
family: slice
title: Slice 3: environment isolation (FR-430, FR-431, register F54 and F48, NFR-496 prod-sampling limb)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237]
```

Per-environment keys, rate limits and monitoring configuration, and environment configuration as a Setting. `PL-1237` Task 3. Starts after Slice 2 closes, and is gated by `OQ-1235`.

*Dated 2026-09-30: the **ladder half** of this slice (RL-1329 in full, FD-1336 with NFR-496, FD-1330, R2, the release note, the OQ-1316 note) is carved out to `SL-1345` on the maintainer's entry "2026-09-30 23:57:25 BST — DECISION on the S3 halt: (A) carve the ladder half into its own slice; lane B takes WK-1250 S1 now". This slice keeps the environment half and stays `draft` behind Slice 2; `PL-1342` is not edited. DP-S3-1 and DP-S3-2 are assigned by the new leaf plan to the half that needs them.*

*Dated 2026-10-01, mint batch 13a: **FR-452 (the `/score` limb, `RL-1347`)** is this slice's, with DP-S3-2 resolved by `RL-1347` (assigned here by `PL-1348`). FR-452's **management-API limb** is owned by WK-674 (the maintainer's entry "2026-09-30 23:48:24 BST — OWNER DECISION: FR-452 → WK-674, not WK-1178") and is carried to a later WK-674 slice, which a planner names in a dispatch record before WK-674 closes; that slice's row is annotated when named. DP-S3-1 is resolved by `RL-1346` and belongs to `SL-1345`.*

*Annotated 2026-10-09, in the docs batch D1: FR-452's management-API limb is placed in WK-674 Slice 4 (`SL-1258`), as R4.1 of PL-1537, on the maintainer's (by delegation) entry "2026-10-08 14:32:33 BST — DELTAS AUDIT (handover/audit-deltas-2026-10-08.md) noted; fixes proceed; DP A, B (c), C confirmed, D AMENDED (build in reverse ladder order)", item A. That is the annotation this paragraph promised "when named".*

*Dated 2026-10-10, in the docs batch D6: this slice's leaf plan is `PL-1583` (minted 2026-10-10 from working id 9456; it supersedes `PL-1342`, which is now `superseded`). The title's "NFR-496 prod-sampling limb" was delivered by `SL-1345`, whose `PL-1348` amended NFR-496's row in `03` §9 (the "sampled in prod" clause), so `PL-1583` does not carry it. The title is not edited. This is the dated line `PL-1583`'s Hand-off proposes.*

#### SL-1345 — Slice 3L: the premium ladder — exact unrounded rungs, true operations, one rounding (FR-247, FR-248, NFR-496, FD-1336, FD-1330; RL-1329)

```yaml
id: SL-1345
family: slice
title: Slice 3L: the premium ladder — exact unrounded rungs, true operations, one rounding (FR-247, FR-248, NFR-496, FD-1336, FD-1330; RL-1329)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 248dbf11aa0a044ff4eaadcaa32aa82960aa6740
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1342, RL-1329]
```

Carved from `SL-1257` on the maintainer's entry "2026-09-30 23:57:25 BST — DECISION on the S3 halt: (A) carve the ladder half into its own slice; lane B takes WK-1250 S1 now": the ladder half of `PL-1342`, which depends on nothing in Slice 2. A new leaf plan (a planner, quoting `PL-1342`'s text, never editing it) carries it; its decision points are minted before activation. It takes the first free lane after activation. The work already built for it is on a salvage branch from the halted WK-674 S3 dispatch. Minted as `SL-1345` at this PR's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `248dbf11`.

*Dated 2026-10-01, mint batch 13a: its leaf plan is `PL-1348` (draft until activation). DP-S3-1 is resolved by `RL-1346`. The activation needs are `PL-1348`'s own, each a command with an expected output.*

(Activated 2026-10-10 as WK-674 Slice 3, on the dispatch GO "2026-10-10 21:38:39 BST — DISPATCH GO: SL-1455 (Task 0; FD-1411's NFR-489 HTTP remedy) and WK-674 S3 (PL-1583); OP-1455-M1/M2/M3; the register :293 record", item 6; ledger `LG-1634` (minted 2026-10-11 from working id 9977), `PL-1583` set `active` in the same commit.)

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1634`, minted 2026-10-11 from working id 9977.)

#### SL-1258 — Slice 4: the deployment path (FR-437, FR-412 memory half, FR-415, FR-434, FR-435, NFR-531, NFR-534, FD-1211)

```yaml
id: SL-1258
family: slice
title: Slice 4: the deployment path (FR-437, FR-412 memory half, FR-415, FR-434, FR-435, NFR-531, NFR-534, FD-1211)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237]
```

The compose `api` and `worker` services, the reference identity provider, the memory budget and the explicit migration step: the path Slice 5 measures on. `PL-1237` Task 4. Starts after Slice 3 closes.

*Dated 2026-10-12 by the planner: the Work-plan deltas for this slice are `PL-1537` row 1, `PL-1620` (D0.1 to D0.3, D4.1 to D4.3; minted in D11, #1275) and PL-1666 (minted in D13; D0.4, D0.5, D4.4 to D4.6: FD-1650's round-trip test, FR-452's management limb behind its DP-S4-1, and FD-1661 kept out of this slice). The authored branch is `sl-1258-wk674-s4` @`a04ff676`, not activated. This row's status and fields are unchanged.*

*Dated 2026-10-12 by the planner: a further Work-plan delta for this slice, PL-1690 (minted 2026-10-12 as PL-1690 from working id 9898): E4.1, FR-452's management limb as RL-1687 rules it (minted 2026-10-12 as RL-1687 from working id 9876; ACKed by the maintainer's (by delegation) entry "2026-10-12 07:44:13 BST"); E4.2, the `worker` on `--queues default,compute`, an S4 GO condition (the lead's from-lead entry "2026-10-12 05:37:23 BST"); E4.3, the compose smoke proving delivery, with beat as a one-off test fixture (the maintainer's (by delegation) entries "2026-10-12 05:37:42 BST" and "2026-10-12 05:39:20 BST"). This row's status and fields are unchanged.*

*Dated 2026-10-14 by the planner: a further Work-plan delta for this slice, PL-1714 (working id 8022, reserved by the lead in `eta.md` "2026-10-14 10:32:05 BST"). It replaces `PL-1690` E4.2 with a derived consumer set: every queue `DEFAULT_QUEUE_FOR_KIND` routes to is consumed, asserted `⊇`, never as literals; it adds the `io` and `scoring` delivery proofs (`dataset.ingest`, `score.batch`) to E4.3, `scripts/demo.py` on the same set, the trace handler's registration and a derived guard that every routed kind has a production handler or a verified later-phase entry (DP-Q3, ruled), and the FR-405 pool split as DP-Q1 for the maintainer's ruling. On the maintainer's (by delegation) entries "2026-10-14 10:13:50 BST" item (a) and "2026-10-14 10:36:42 BST" (the red asserts `succeeded`); it discharges FD-1713. This row's status and fields are unchanged.*

*Dated 2026-10-18 by the executor (minter-1258), at the mint: the row was `draft` in this file (the slice ran `active` on its ledger and plans, never flipped here); it is set `closed` on the clean slice audit (`LG-1792`, auditor-1258, at `e2a2f79e`) and the lead's verdict, the maintainer's (by delegation) MINT GO "2026-10-18 03:38:37 BST". `PL-1791` (minted from working id 8061) and `LG-1792` (from working id 9810) are minted with this close. MERGE-ACK: not yet given. E4.8, the conversion of the seeded compose ingest test to the public upload path, is `SL-1813` (planned, `PL-1812`), not this slice's (DP-E1 (b), "2026-10-18 03:11:40 BST").*

#### SL-1259 — Slice 5: atomic switchover, rollback and the measurements (FR-268, FR-269, FR-272 audit and NFR-498 for rollback, NFR-494, NFR-489, NFR-502, NFR-490, NFR-493 linearity limb, NFR-497 mechanism)

```yaml
id: SL-1259
family: slice
title: Slice 5: atomic switchover, rollback and the measurements (FR-268, FR-269, FR-272 audit and NFR-498 for rollback, NFR-494, NFR-489, NFR-502, NFR-490, NFR-493 linearity limb, NFR-497 mechanism)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237]
```

Atomic switchover and rollback on the Slice 4 path, with the rollback's audit limb (FR-272, NFR-498), the F1 acceptance test and the measured verdicts. NFR-497's degraded read is kept reachable against the `live` reference; the availability verdict is the lead's at the close. `PL-1237` Task 5. Starts after Slice 4 closes; its measured verdicts wait on a dedicated host (maintainer-owned).
(Activated 2026-10-18 on the maintainer's GO, to-lead "2026-10-18 22:50:32 BST — Maintainer: the duplicate-mint anomaly ruled; GO SL-1259, SL-1770, SL-1738, SL-1575 (with conditions)"; dispatched by the lead, transcript 34b896f2.)
(Closed 2026-10-19 as a Slice by minter-1259's closing acts (LG-1824 minted from working id 8127), on the pre-PR audit of LG-1824 ("## Audit", auditor, 2026-10-19 04:33 BST, and its "Second pass — D5.8 write-set walk", auditor-1259w, 2026-10-19 04:42:07 BST; range `origin/main...43b1f231`), adopted by the lead (from-lead "2026-10-19 04:40:22 BST", amended "04:41:38 BST"); the measured NFR verdicts are deferred with an owner (LG-1824 "## Closing acts"). MERGE-ACK: not yet given.)

*Dated 2026-10-12 by the planner: the Work-plan deltas for this slice are `PL-1537` row 2 and `PL-1620` (D0.1 to D0.3, D5.1 to D5.5; minted in D11, #1275). `PL-1620` DP-S5-a is ruled (a) by `RL-1614`. This row's status and fields are unchanged.*
*Dated 2026-10-19 by the executor (PL-1766 Hand-off item 2): this slice's Work-plan delta is `PL-1766` (Slice 5 before its GO, SL-1455 as a formal dependency, the S4 premises and five decision points); like the planner's line above, it is recorded on this row and changes no field of it.*

*(Dated 2026-11-06, CR-2071's PR, by the executor, on to-lead "2026-11-05 12:02:53 GMT" and to-lead "2026-11-06 09:58:14 GMT" (3): NFR-497's 99.95 % availability target is re-homed to WK-687; the degradation mechanism stays delivered. `PL-1237` ("Verdicts the plan does not give", NFR-497): "deferred with an owner — WK-687 (operational monitoring, Phase 4)"; its `03` §9 table row puts the NFR in Slice 5, which is this row.)*

#### SL-1260 — Slice 6: date-based routing and shadow scoring (FR-270, FR-271, FR-272 audit and NFR-498 for routing and shadow)

```yaml
id: SL-1260
family: slice
title: Slice 6: date-based routing and shadow scoring (FR-270, FR-271, FR-272 audit and NFR-498 for routing and shadow)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-09-29
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 0d5b0765f76320518bfe76ddb30e5013525797c0
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237]
```

Date-based routing and shadow scoring, both built and default off per environment (`RL-1232` Part A, DP-2 (a)), with the audit limb for routing and shadow configuration changes (FR-272, NFR-498). `PL-1237` Task 6. Starts after Slice 5 closes.
(Activated 2026-10-21 on the maintainer's (by delegation) GO, to-lead "2026-10-21 15:03:33 BST — Maintainer: GOs on the 15:02:44 work queue", item 5: lowest priority, rung 5 of the cut ladder; it takes a gate only when no row-2 slice is waiting. Scope: `PL-1237` Task 6 as changed by `PL-1537` R6.1 to R6.3; dispatched by the lead, transcript 4561857a.)
(Closed 2026-10-22 as a Slice by the executor's closing acts (LG-1859, minted from working id 8139), on the audits RS 1864, RS 1865 and RS 1866 (aud-1260c, 57b7fa04..fbf092a9, proposed CLEAN) and the lead's verdict, the from-lead log entry "2026-10-22 23:03:12 BST Lead 26: SL-1260 fixes ACCEPTED @e6acbce6 … VERDICT SL-1260 CLEAN (RS 8198 + fixes)", noted by the maintainer at "2026-10-22 23:03:22 BST" (`to-lead.md`); range `origin/main...` the slice's branch head, whose ledger records the gate (the re-gate at 72a05338: `13 failed, 6742 passed, 13 skipped, 149 warnings`, the 13 the docs-audit set on the ledger's working id) and the 13 re-run.)

#### SL-1689 — the scheduler (beat) and frontend-image row: FR-432's last two limbs (FR-432, FR-413, FR-406; FD-1661)

```yaml
id: SL-1689
family: slice
title: the scheduler (beat) and frontend-image row: FR-432's last two limbs (FR-432, FR-413, FR-406; FD-1661)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 604ea084c96efe93f521fb9ba17738e05241e61a
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1237, PL-1666, SL-1258, FD-1661, FD-1816]
```

The `scheduler` service (the Celery beat process, which runs the outbox relay today and FR-413's tick when that lands) and the `frontend` image and service, both under the `app` profile on Slice 4's path: FR-432's `scheduler` and `frontend` limbs, which discharge FD-1661 with Slice 4's `worker`. The maintainer (by delegation) placed it in the entries "2026-10-12 02:53:52 BST" item 4 (beat as its own row after S4, serialised on `deploy/docker-compose.yml`) and "2026-10-12 03:09:50 BST" (DP-S4-3 (b): the `frontend` image folds into this row, in P2, with three conditions). Work-plan delta PL-1688 (both of its decision points ruled 05:37:23, so `active` at its mint). **Activation needs:** `SL-1258` merged, with this row's base containing it; `SL-1258`'s worker consuming `default,compute` (DP-B1 ruled (a), an S4 GO condition) and DP-B2 ruled (a), the frontend on `${GIP_WEB_PORT:-5173}`, both in the lead's entry "2026-10-12 05:37:23 BST"; the lane free and serialised on `deploy/docker-compose.yml`; a build window booked for the runtime and fresh-checkout proofs; the maintainer's dispatch GO and the lead's go. Off the exit path. **If the cut ladder takes its lane**, it moves to P3 by the dated line PL-1688 B0.3 pre-names (owner WK-674; discharge event: this row's merge), and is never dropped. *(Cut 2026-10-12 by the planner under working id 9883, reserved by the lead; minted 2026-10-12 as SL-1689 from working id 9883, with PL-1688 from working id 9882.)*

*Dated 2026-11-05 by the auditor (A12 of PL-2016, the closing acts of SL-1689): SL-1968 took the `scheduler` limb (#1409, `aad4fd58`); SL-1689's scope is now FR-432's `frontend` limb plus FD-1816 (the roll's stopped pre-roll container) under PL-2016, with FD-1211's served-process SIGTERM proof (FD-1199 following) and FD-2018 (libgomp in the image) riding it by the lead's amendments of 2026-11-05 10:32:58 and 10:53:50 GMT; ledger LG-2017; `relates:` gains `FD-1816`. FD-1661, FD-1816, FD-1211 and FD-2018 close at the merge (PR #1435); FD-1199 is retired on its own event. FR-432's service clause is met at this merge; its compose-run seed is carried to SL-1913.*

*(Closed by a dated line, 2026-11-05, docs batch 12, by the executor, on to-lead "2026-11-05 22:04:05 GMT" item (5) and common brief item 42: this row read `active` after its merge, **#1435 (`cded9f0e`)**, and the audit is filed in `LG-2017`'s Audit section (aud-sld, 2026-11-05: the slice's own scope MET by records; the gate's runtime stages read at the gate, `fd_stack_runtime` 13 passed, `fd1211_shutdown` 2 passed; the code gate's 13 pytest failures STAND under common brief item 31). The row is `closed` by this line. Carried, not closed: FR-432's compose-run seed clause to SL-1913 (the dated line there); FD-1211's two unproved paths (the three other worker pools; recycling) as the audit states them.)*

#### SL-1711 — WK-674 demo slice — the scripted WF-701 deployment steps (A1–A6, C1–C4, C6, C7) over the Slice 4 path, after Slice 5

```yaml
id: SL-1711
family: slice
title: WK-674 demo slice — the scripted WF-701 deployment steps (A1–A6, C1–C4, C6, C7) over the Slice 4 path, after Slice 5
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-14
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 1e260c1553acf39844939fe12da685ccfb835e54
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1710, PL-1237, PL-1537, PL-1620, PL-1544, RL-1614, SL-1258, SL-1259]
```

(Activated 2026-10-21 on the maintainer's (by delegation) GO, to-lead "2026-10-21 15:03:33 BST — Maintainer: GOs on the 15:02:44 work queue" item 2; dispatched by the lead, transcript 4561857a. The gate waits for D27 (activation need 5: RL-1712 T1 on main).)
A scripted, rehearsable journey walks WF-701's deployment steps A1–A6, C1–C4, C6 and C7, in order, on the state WF-699's journey leaves, to WF-699's journey's standard: no faked step, every step asserting its status and a server-side effect read back through another route. Cut as one WK-674 slice after Slice 5 by the maintainer's (by delegation) entry "2026-10-14 10:00:17 BST — RULED: WF-701 demo DP-W0..W5 (memo-wf701-deploy-demo-2026-10-14.md); PL 8002/SL 8003 DP-1, 2, 4, 5 (re lead 09:59:09)", DP-W0 (b), on the requirement of the entry "2026-10-14 09:50:52 BST" item 2 (`to-lead.md`). Two run modes: the in-process test `backend/tests/test_wf701_journey.py` in the normal gate (the replica limbs printed as one ruled `COMPOSE-ONLY` line), and `uv run python scripts/demo.py --journey wf-701 --target compose` against S4's stack with `api`×2, behind `GIP_DEPLOY_TESTS=1`, quoted from a build window. Task 0 at S5's merged tree: the dev-auth guard proven on broken input (`Settings.require_startable`, `backend/src/app/config.py:204-213` at `1e260c15`; DP-W2), compose auth, the `/score` rate limit against C7's 2,000 quotes, and the `score.trace_produce` queue (`scoring`, which no planned worker consumes: `PL-1710` DP-2). C7's 1 % limb is held to the pre-registered band [3, 45] for N = 2,000 at p = 0.01; its declines limb uses its own declining version through the governed path with its own golden (DP-W4); its errors limb is the walked limb of RL-1712 (working id 8019; the maintainer's (by delegation) entry "2026-10-14 10:26:21 BST", `to-lead.md`, confirming it), which resolves FD-1706 (DP-W5): one prod quote missing a declared input gets 422 `INPUT_CONTRACT_VIOLATION`, no listed trace carries its `quote_id`, and the printed line is `C7-errors: refused, not traced (FR-259, RL-1712)`, with the no-row proof a backend DB-read test. NFR-494 and NFR-489 verdicts are Slice 5's, quoted by tree, never re-measured; no VM. Requirements: `03` FR-250, FR-258, FR-259, FR-262, FR-267, FR-268, FR-272 (audit limb), NFR-494 (functional bound only); `07` FR-429; `06` FR-354. Write set: `examples/fremtpl2/journey_wf701.py`, new demo-data files under `examples/fremtpl2/rating/`, `scripts/demo.py`, `backend/tests/test_wf701_journey.py`, `backend/tests/test_demo_command.py`, a compose runtime test, the slice's `LG-`; no S5 file, spec, contract or `examples/fremtpl2/journey.py`. Work-plan delta `PL-1710` (working id 8014, `draft`), which also adds Slice 5's D5.6 (the COMMIT acknowledgement set in the deployment Audit Event's after-state; DP-W1). **Activation needs:** `SL-1259` merged with D5.6 met; `PL 1690` (minted in D14, #1298) on `main`; `PL-1710` DP-1 to DP-3 ruled; FD-1706 filed; this delta ACKed and minted; a build slot, the single gate and a compose build window. Authoring may start earlier on a branch re-stacked onto S5's head (DP-W3), GO and merge after S5's merge. *(Row cut 2026-10-14 by the planner; working ids 8014 and 8015 reserved by the lead, eta "2026-10-14 10:01:15 BST".)*

*Dated 2026-10-14 by the planner: activation need "`SL-1258`'s worker consuming `default,compute`" is read as "`SL-1258` merged with every routed pool consumed", per PL-1714 E4.2 and §"Effect on SL-1689"; under its DP-Q1 (b), Task 0 quotes every worker service's command. `PL-1688` is unedited. This row's status and fields are unchanged.*

*Dated 2026-10-14 by the planner (minter-d16e, the D16 rulings sweep): the activation need "`PL-1710` DP-1 to DP-3 ruled" reads as the maintainer's (by delegation) entry "2026-10-14 10:14:13 BST" (`to-lead.md`) gives it: DP-1 (a) and DP-2 (a, the derived set of "2026-10-14 10:13:50 BST") ruled; DP-3 (a) CONDITIONAL, ruled at S5's GO. Under the entry "2026-10-14 11:14:40 BST": C2 is walked as 422 `EVIDENCE_INCOMPLETE` at the prod Deployment Request submission (`07` FR-429 as amended), the `dev` deployment is a labelled PRECONDITION step, and the unapproved-to-`uat` negative is an FR-238 extra, so the Requirements add `03` FR-238; the write set adds the two dated lines in `docs/workflows/WF-00701-deploy-and-monitor.md` that entry orders (C2's two codes; the §1 precondition row) and nothing else under `docs/`. The "analyst 200" probe closes in this slice's `LG-` on its run output (entries "2026-10-14 11:45:50 BST" item 2 and "2026-10-14 11:52:51 BST" item (4)). `PL-1710` carries each at its site.*

**Closed 2026-10-25** as a Slice: merged as #1361 (squash `0dfb4a05`, tree `03b000785b2183a764bb03eebd0a4d46bb6ff74d`) on the maintainer's (by delegation) MERGE-ACK, `to-lead.md` entry "2026-10-22 19:52:20 BST — Maintainer: MERGE-ACK #1361 (SL-1711); docker builder prune GO (the USER's word); SL-1260 item 5 = (B)" (CLAUDE.md §13: a Slice closes on a clean audit and the lead's merge). Ledger: `LG-1841`. The CI skip of the two WF-701 DB tests is `FD-1801`'s.

#### SL-1813 — the compose dataset-ingest smoke on the public upload path (E4.8) and a failed api roll that removes its own new replicas (FR-415, FR-406, FR-1776, NFR-531)

```yaml
id: SL-1813
family: slice
title: the compose dataset-ingest smoke on the public upload path (E4.8) and a failed api roll that removes its own new replicas (FR-415, FR-406, FR-1776, NFR-531)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-18
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 8cfa1c96d13f67d52eeb3bbdfe54ffdc2d848725
phase: P2
work: WK-674
corrected_by: []
relates: [PL-1812, PL-1237, PL-1714, SL-1258, SL-1722]
```

E4.8 as PL 8061 specifies it: `test_a_dataset_ingest_job_succeeds_through_the_compose_io_worker` walks upload-url → PUT → complete → POST versions through `lb`, with no seeded blob or Dataset Version, both Jobs `succeeded` on the compose `io` worker, red first by cause. And FD-1804 (filed in D21): `deploy/roll-api.sh` gets an EXIT trap that, once the scale-out has happened and before the old replicas are stopped, removes the new ids on failure, with a red-first never-healthy-image test. Cut as its own WK-674 slice by the maintainer's (by delegation) entry "2026-10-18 03:11:40 BST — Maintainer: SL-1258 audit @2134a9b6 (audited e2a2f79e) — lead verdict CONFIRMED with two amendments" (`to-lead.md`), items 1 and 3, on DP-E1 (b) of the entry "2026-10-16 09:55:22 BST", condition (3). Work-plan delta PL-1812. Starts after SL-1258 merges; **due before the code freeze, Wed 4 Nov 2026, firm** (§12 row 2's deployment path, item 1). Activation: the maintainer's one-line GO.

*Dated 2026-10-18 by the executor (minter-8111), at the mint: the row was `active` (2026-10-18 on the maintainer, to-lead "2026-10-18 03:19:27 BST", GO); it is set `closed` on the clean slice audit (`LG-1814`, auditor-8111, at `229ac59b`, adopted in the maintainer's (by delegation) entry "2026-10-18 14:33:47 BST") and the SOLO gate GREEN (the maintainer's entry "2026-10-18 14:29:09 BST"). Working ids minted: PL 8113 → `PL-1812`, SL 8111 → `SL-1813`, LG 8114 → `LG-1814`; FD 8112 is `FD-1804`.*

*Dated 2026-10-19 by the planner (planner-d26, D26; a draft for the lead to adopt or amend): **the WK-674 NFR measurement session on `nfr-bench-1` is the owner row** for the deferred measured verdicts of `SL-1259` (NFR-489, NFR-490, NFR-493, NFR-494, NFR-501, NFR-502, F1, O4 and D5.12's run), on the maintainer's (by delegation) entry "2026-10-19 04:41:23 BST — Maintainer: SL-1259 §13 verdicts (from-lead 04:40:22): accepted with two corrections + the carry-form extension ruled", Correction 1 (a deferral's owner is a work row; the maintainer is named only as "VM coordination (user action)"). No other roadmap row carried it when this line was written (grep of `docs/roadmap.md` for `nfr-bench-1` and "measurement session", 0 hits). Due, per Correction 2: NFR-489 before the 12 Nov exit demo (a §12 row 2 exit criterion, per that entry); the others before P2 close. The carry form applies to O4 and NFR-501 as well, per `RL-1828`. Host facts, from the maintainer's entries "2026-10-19 09:26:21 BST" and "2026-10-19 09:26:51 BST": `nfr-bench-1`, e2-standard-8, europe-west2-b, currently powered OFF; set-up (about 1 h) runs at the start of the first session; the start is a user action (`gcloud compute instances start nfr-bench-1 --zone=europe-west2-b`); delete happens when the S5 measurement sessions are finished. This line changes no field of any row.*

*Dated 2026-10-22, WK-1178's SL-1736 (PL-1735 DP-4 (b)), on the maintainer's (by delegation) entry "2026-10-14 12:07:40 BST" in `to-lead.md`, DP-4, placed here and not on the closed `SL-1259` row by the maintainer's (by delegation) ruling D2, `to-lead.md` "2026-10-22 11:53:15 BST — Maintainer: SL-1569 and SL-1736 slice GO; D1–D4 and the two orders ruled": the WK-674 NFR measurement session on `nfr-bench-1` (`RL-1614` item 6; `PL-1620` D5.3) also carries NFR-485's 5 M × 60 runs, one per arm (`bench-model.py --only glm` and `--only gbm`, `--peak hwm`), each under `systemd-run --scope -p MemoryMax=30G`, about +30 min per arm inside the approved session 2, not a third session. A run killed at the cap is reported as "peak > 30 GB" and becomes an `FD-`. The commands are SL-1736's `LG-`'s. This line changes no field of any row.*

*Dated 2026-10-22, WK-1178's SL-1736 (PL-1735 NFR-467 section, the 12:42:55 BST entry's fallback), on the maintainer's (by delegation) entry "2026-10-22 22:52:52 BST" in `to-lead.md`: **NFR-467's 10 M x 80 profile is CARRIED to the nfr-bench-1 measurement session**, owner `WK-1178` / `SL-1736`; it starts on the user's notice of at least 2 h. The shared VM takes the 2 M x 80 reading only (generated at `df` <= 75 % used, deleted after the run); the disk guard of `NFR_467_RULE` (free disk >= 12 GB) is not reworded, which is the NFR-467 section's own route to nfr-bench-1 ("If a guard keeps the run off the shared VM ... it goes to nfr-bench-1 session 2 as a named run"). NFR-467's time bound (<= 300 s at 10 M, DP-1 bands) and memory rule (r = delta-peak(10 M) / delta-peak(2 M) < 5.0, derived from "sub-linear") are read only from that session's 10 M run together with the 2 M figure. It adds `PL-1735`'s 0.25 h allowance to the session, which that plan's session-2 "upper total" (5.15 h) already includes. This line changes no field of any row.*

#### SL-1968 — WK-674 slice — the scheduler service and the demo's `--no-compose` switch, red first (PL-1688 row 2; FD-1661's scheduler limb)

```yaml
id: SL-1968
family: slice
title: WK-674 slice — the scheduler service and the demo's `--no-compose` switch, red first (PL-1688 row 2; FD-1661's scheduler limb)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-10-29
owner: lead
tree: 67284ea12daab613b67353e3eb8b728a35ca5023
phase: P2
work: WK-674
corrected_by: []
relates: [FD-1661, FD-1970, LG-1969, PL-1688]
```

PL-1688 row 2: the compose `beat` scheduler service that moves a Job out of the outbox, and the demo's `--no-compose` switch, with the red tests and their red table in the slice ledger; FD-1970 (the compose runtime tests could not provision the application login role) is found and fixed in the same slice.

(Minted 2026-10-29 from working id 8275, on the lead's brief (lead 29) under the grant "2026-10-29 21:05:13 GMT" (the gate stands under 1(f)) and the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1969, finding FD-1970; executed on branch `draft/sl-8275`.)

(Closed 2026-11-03 as a Slice, by the auditor's closing acts on the lead's instruction (the maintainer's ruling, to-lead "2026-11-03 15:36:59 GMT" item 3), on the audit recorded in LG-1969 and the lead's merge: #1409, squash commit aad4fd58bde87f59fffe646466f4f86bb2373bf8, committer date 2026-10-29T22:04:48Z; ledger LG-1969.)


#### SL-1992 — WK-674 slice — FD-1823's reconcile: the deployment switch loads the latest committed Deployment periodically and on reconnect, and discovers Environments created after start (PL-1688 row 3), red first

```yaml
id: SL-1992
family: slice
title: WK-674 slice — FD-1823's reconcile: the deployment switch loads the latest committed Deployment periodically and on reconnect, and discovers Environments created after start (PL-1688 row 3), red first
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-03
owner: lead
tree: 92327cd03c4b370c0cc1126bc26f358f3b940538
phase: P2
work: WK-674
corrected_by: []
relates: [FD-1823, LG-1993, PL-1688]
```

PL-1688 row 3: the deployment switch reconciles against the database, so a missed COMMIT message is repaired and an Environment created after start is subscribed, within `Settings.deployment_reconcile_seconds` (DP-R1, default 10 s, 1 to 30) and on every reconnect (DP-R2, restart-equivalent hydration); FD-1823 is the remedy's finding. Red tests first, with the red table in LG-1993.

(Minted 2026-11-04 from working id 8286, on the maintainer's GO "2026-11-03 15:50:00 GMT" (2) and the lead's mint order (the gate stands under 1(f), "2026-11-04 03:14:50 GMT"), with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1993 (working id 8287), finding FD-1823; executed on branch `sl-8286-wk674-fd1823-reconcile`.)

### WK-675 — Frontend: **DAG designer (Vue Flow)**, rate table editor, quote sandbox + ladder waterfall, dislocation views

```yaml
id: WK-675
family: work
title: Frontend: **DAG designer (Vue Flow)**, rate table editor, quote sandbox + ladder waterfall, dislocation views
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 385): Frontend: **DAG designer (Vue Flow)**, rate table editor, quote sandbox + ladder waterfall, dislocation views | The DAG designer is the single largest frontend effort in the project — **close audit filed (CR-1952), ~~acceptance owed~~** *(dated 2026-10-26 by the auditor, on the maintainer's entry "2026-10-26 10:33:40 GMT" in `to-lead.md`; audited at `1e0a8abb`; the record proposes, the lead gives the §13 verdicts, and the close is the user's dated line)* *(Dated line, 2026-11-03, written by the auditor on the lead's instruction, from the maintainer's entry "2026-11-03 15:51:08 GMT" in `to-lead.md`, verbatim:)* **WK-675 accepted closed on 2026-11-03, by the user, on CR-1952** (Work close audit, audited at 1e0a8abb, filed #1404 447bcfd6), its acceptance blockers all on main: lane-C docs PR #1404 (447bcfd6, FD-1652 closed there); FD-1585 #1403 (18728e68, SL-1956); FD-1959 #1411 (d549b8d2, SL-1971 / RL-1973). Carried: FD-1974 (LOW, ten a11y lows, due Wed 18 Nov 2026 — re-dated with the exit demo, entry 2026-11-03 15:38:58 GMT), owner WK-1178. Acceptance given by the user at 15:51 GMT, to-lead entry "2026-11-03 15:51:08 GMT".

*(Dated 2026-11-09, docs batch 31, by the executor, quoting the user's order relayed in to-lead "2026-11-09 14:58:57 GMT" (the maintainer's entry), verbatim: "move them: move the work forward". The paragraph above says FD-1974 is "due Wed 18 Nov 2026". That date is superseded: the exit demo is now **Wed 11 Nov 2026** (the docs freeze the same day, when the §14 third part is filed), and FD-1974 is due with it unless the maintainer rules otherwise. The older text stays as written.)*

*(Dated line, 2026-10-12, the lead's hand-off from planner-wk1250-s3 (branch `pl-9866-9867-lanec-s5-unblock-2026-10-12`), under the maintainer's (by delegation) entry "2026-10-12 02:58:33 BST" (`to-lead.md`; RL-1670): `PL-1668` is a Work-plan delta to `PL-1546` row 1 (`SL-1547`, Slice 5) for `RL-1613`'s contract-changing scope and the bulk-operation typing dependency. `SL-1547`'s activation need "the FD-1366 bulk-operation typing slice merged" names `SL-1669` (dated 2026-10-12, at the D13 mint).)*

**2026-09-28 — the Quote Sandbox's backend is WK-672's** (`RL-1172` item 5, the deputy's DP1 decision by delegation, option A). The quote sandbox view in this Work consumes `POST /api/v1/score/compare`, which WK-672 builds and tests; this Work builds the view only. FR-262 is delivered only when both limbs have landed.

**2026-10-03 — Slice 12 (the Deployments view) moves to Phase 3** (`PL-1371` §9 DP-2 (a), the maintainer's acceptance by delegation in the entry "2026-10-03 14:56:08 BST — PL 9746 (#1076 @ee0ea8d2): ACCEPTED with your four amendments; DP-1 (a), DP-2 (a), DP-3 (a); amendment 4 answered; DP-4 to the user; no separate audit"). Deferred with an owner: the maintainer; event: the P2 phase closure record, for Phase 3's first plan. DP-7 (OQ-1285) moves with it. The rest of this Work stays in P2; the conditional cuts (S13 and S14, then S9) are `PL-1371` DP-3's trigger, each brought to the maintainer when it fires, never applied automatically.

**2026-10-08 — Slices 13 and 14 move to Phase 3** (G1's moved-out-of-P2 clause; `PL-1371` §9 DP-3's trigger, fired; F-2 (b) of the maintainer's (by delegation) entry "2026-10-08 12:55:22 BST — P2 RE-PLAN RULED on the inventory (handover/p2-inventory-2026-10-09.md, at 60e9254c): F-1 (a), F-2 (b), F-3 (b), F-4 (a)+(b), F-5 (a)/(b), F-6 (a)" in `~/gi-pricing-plan.local/channel/to-lead.md`). Deferred with an owner: the maintainer; event: the P2 phase closure record, for Phase 3's first plan, as for Slice 12 above. S9 is the next cut if the 16 Oct 2026 re-baseline is short; it is decided then, not now. The rest of this Work stays in P2. Recorded in the docs batch D1, 2026-10-09.

#### SL-1369 — Slice 1: chart foundation — ChartFigure's column descriptors per RL-1307, its 13 call sites migrated, and register F39's socket diagnosis (NFR-463)

```yaml
id: SL-1369
family: slice
title: Slice 1: chart foundation — ChartFigure's column descriptors per RL-1307, its 13 call sites migrated, and register F39's socket diagnosis (NFR-463)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-01
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 1dd5e264195677b4a13268b80ac8673c2c027135
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1368, RL-1307, PL-1286, SL-1275]                      # ids only
```

`PL-1286` S1 (`:303`), cut as a draft row for its leaf plan, `PL-1368`
(`docs/plans/PL-01368-wk-675-slice-1-chartfigure-accessible-table-per-rl-1307-leaf-plan.md`). `ChartFigure`
becomes generic over the caller's row objects, with one `{ key, label, value }` descriptor per
column. That is `RL-1307`'s option (c), which supersedes `PL-1286`'s stale DP-1 text
(`:240`, `:249-250`, `:415-416`). The 13 call sites (`git grep -n '<ChartFigure' origin/main --
'frontend/src/*.vue'` at `1dd5e264`) move to the new API. The dev-only arity guard retires;
the slice adds a duplicate-key refusal that runs in every build (a visible error in place of the
table, never a silent key collision), `<th scope="row">` row headers, and empty-state
text that names no module. `cellUnder`'s stale text is corrected. The slice also diagnoses
register row F39 (port 3000 opened by the frontend test run). The auditor writes F39's dated
register resolution at close. First in the Work: nothing precedes it (`PL-1286` Sequencing).
It is ordered against WK-690 Slice 5 (SL-1275), which adds a `ChartFigure` caller: whichever
lands second migrates or uses the new API. **Gate:** the leaf plan's Activation needs, in a
separate activation PR: the maintainer's agreement and the lead's go.
Drafted as working id 9768; minted 2026-10-01 as SL-1369 (its leaf plan, drafted as working id 9769, minted as PL-1368).
(Activated 2026-10-03 as WK-675 Slice 1, on the maintainer's GO check of 2026-10-01, "2026-10-01 11:04:02 BST — GO: WK-675 Slice 1 (SL-1369, PL-1368) on lane A, with ONE correction to the dispatch record (DP-4's label is (b), not (a)); this entry is PL-1368 activation need 1's dated maintainer agreement"; dispatch record DISPATCH-WK-675-SL1369-2026-10-01.)
*(Closed 2026-10-03 on a clean slice audit (`audit-1369-2026-10-03.md`, range `origin/main...44bfbafe`, verdict CLEAN) and the dispatch record's Deltas 1 to 4; ledger `LG-1378`, minted from working id 9745. Precedent: `SL-1360` / `LG-1370`.)*

#### SL-1477 — Slice 2: Designer I — canvas, inspector, load and save; RatingAlgorithm in the generated contract; the typed save route (FD-1366 rule (ii))

```yaml
id: SL-1477
family: slice
title: Slice 2: Designer I — canvas, inspector, load and save; RatingAlgorithm in the generated contract; the typed save route (FD-1366 rule (ii))
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-06            # original date 2026-10-05, set at the draft; minted 2026-10-06
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 88d114fc44b9a77a57f29ca30bc3ee5d693085f8
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371, RS-1269, FD-1366, RL-1263, SL-1369, SL-1391, SL-1409]
```

`PL-1286` S2 (`:304`), cut as a draft row for its leaf plan, PL-1476 (working id,
`docs/plans/PL-01476-wk-675-slice-2-designer-i-canvas-inspector-load-and-save-leaf-plan.md`). The DAG designer's
first slice. **Backend first:**
- `RatingAlgorithmDraft` (RL-1474 item 1's type only), with `RatingAlgorithm` as its
  subclass;
- `POST /api/v1/rating-algorithms` typed with that body and a `RatingAlgorithmSaved` 201,
  keeping every FR-212 save code. This is FD-1366 rule (ii), and the maintainer (by delegation) decided
  DP-S2-1 (a) and DP-S2-2 on 2026-10-05 at 12:59:02 BST;
- `GET /api/v1/rating-algorithms/{slug}@{version}` (RL-1475 T1, T2) and
  `GET /api/v1/rating-versions/{slug}@{version}` (RL-1473 T1, T2), each spec-first with the
  decision-maker's texts byte for byte;
- `RatingAlgorithm` in the generated contract (spike F2 condition 1).

**Then the designer:**
- `@vue-flow/core` 1.48.2 (MIT) in its own lazy chunk, with `03` §8 and `skills-map.md`
  updated in the same commit;
- typed nodes, and an inspector per step type: FR-213, FR-215, FR-220, FR-221, FR-222,
  FR-225, FR-226, and `expression` as text under FR-244 with no function picker;
- the Rating Version's `model_reference_mode` shown read-only (FR-223);
- a keyboard node navigator, checked against WCAG 2.2 AA;
- save from the view, and the FR-25 link from `RatingVersionView`;
- for a version that pins no algorithm, a "no algorithm pinned" state and an empty canvas
  that saves `<slug>@1`, with no re-pinning (DP-S2-3 (a), the maintainer (by delegation), 2026-10-05 13:03:23 BST);
- the bundle delta and the dev-build pan and zoom re-measure (F2 conditions 3 and 5).

S2 shows no graph validation of its own: FR-24's designer exception stays with S3. **Lane:**
the third build lane's candidate.
- It shares `03` §5.1 with lane A's `SL-1391`. The maintainer (by delegation) decided to run both (2026-10-05
  13:00:09 BST, item 8), with the hunks and anchors named in both dispatch records,
  non-adjacent rows, merge-tree rc 0 and a re-gate on the second merge, and gates that never
  overlap.
- Against `SL-1409` it shares only exempt or `__all__` name-disjoint paths.

**Gate:** the leaf plan's Activation needs, in a separate activation PR:
- RL-1474, RL-1473 and RL-1475 minted (#1055, #1067);
- the lane A/C conditions in both dispatch records;
- Task 0 re-run;
- the maintainer's agreement and the lead's go.

*(Filed 2026-10-05 under working ids 9711 (this row) and 9713 (the plan), reserved by the lead.)*

(Activated 2026-10-08 as WK-675 Slice 2, in lane C, on the maintainer's (by delegation) GO, "2026-10-08 10:55:30 BST — MERGE-ACK #1237 (security, source-map-js 1.2.1 → 1.2.2) @bf511269898baecf938b3fe37e6cb46f382b289b; LANE C DISPATCH GO (conditional) for WK-675 S2 (PL-1476 / SL-1477)"; its conditions: #1233 merged with a verified read-back (c896d6c3; RL-1473, RL-1474, RL-1475, PL-1476 and SL-1477 on main); this activation PR quotes the GO header; the lane A dispatch record (SL-1448) carries a dated Delta naming this slice's `03` hunks; Task 0 at dispatch confirms the preview and lists the line moves.)

#### SL-1559 — Slice 4: Editor I — the rate table grid and manual edit; RL 9753's definition and cell-page reads; the manual-edit route (F-W10-3)

```yaml
id: SL-1559
family: slice
title: Slice 4: Editor I — the rate table grid and manual edit; RL 9753's definition and cell-page reads; the manual-edit route (F-W10-3)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 9489405370a1ce06c2b985ad88c7d471438febb1
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371, RL-1184, RL-1263, FD-1366, SL-1369, SL-1391, SL-1367]
```

`PL-1286` S4 (`:306`), cut as a draft row for its leaf plan, PL-1558
(`docs/plans/PL-01558-wk-675-slice-4-editor-i-grid-and-manual-edit-leaf-plan.md`). The rate
table editor's first slice. **Backend first, spec first:**
- RL 9753 (working id, #1067)'s two reads, `GET /api/v1/rate-tables/{slug}@{version}` and
  `.../cells`, with `RateTableCell` and the cells sorted by key in one place for both
  storages, never a Job (FR-232);
- the manual-edit route `POST /api/v1/rate-tables/{slug}/versions` (register F-W10-3),
  typed in both directions, preview then confirm, as the import route does (`RL-1184` E5).

**Then the view:** `@tanstack/vue-table` 9.2.6 (MIT), with `skills-map.md` and `03` §8 in the
same commit; the typed grid (FR-228), paged by the server cursor; inline exact-decimal
editing (FR-10, FR-21); the change note (FR-229), the confirmation diff (FR-231) and FR-234's
errors on the cell; no approval state (FR-1186); the FR-25 link from the Rating Version's
pinned tables (RL 9753 item 3). **Holds:** the leaf plan's DP-S4-1 (the manual-edit types)
and DP-S4-2 (FR-234's located errors) go to the decision-maker. S4 consumes S2's Rating
Version read (RL 9766), so it runs after S2 (DP-S4-3). It serialises with `SL-1391` on the
rate-table route and service files.

**Gate:** the leaf plan's Activation needs, in a separate activation PR: RL 9753 minted;
DP-S4-1 and DP-S4-2 ruled; S2 merged; `SL-1391` not running; Task 0 re-run; the maintainer's
agreement and the lead's go.

*(Filed 2026-10-05 under working ids 9583 (this row) and 9582 (the plan), reserved by the lead.)*

*(Minted 2026-10-10 as SL-1559 from working id 9583, with its plan PL-1558 from working id 9582, in the D3 batch mint.)*

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1635`, minted 2026-10-11 from working id 9459.)

#### SL-1557 — Slice 3: Designer II — live validation through the validate route (DP-6), and the structural diff overlay

```yaml
id: SL-1557
family: slice
title: Slice 3: Designer II — live validation through the validate route (DP-6), and the structural diff overlay
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 9489405370a1ce06c2b985ad88c7d471438febb1
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371, RL-1263, SL-1387]
```

`PL-1286` S3 (`:305`), cut as a draft row for its leaf plan, PL-1556 (the plan's
own PR). DP-6's discharge as RL 9767 (working id, #1055) rules it: the numbered FR and the
validate-only route, with errors on the node before save (FR-212, FR-223, FR-227), including
`expression` steps' grammar (FR-244) and closed inputs (FR-246); and the structural diff
overlay (FR-219). It carries FD 9759 (`PL-1371` §8 (iii)). **Holds:** after S2 (SL 9711); RL
9767 minted. **Serialised outright** with WK-673 S3 (`SL-1387`), WK-1250 S2 and WK-1250 S3
on `compile.py` / `compile_bundle` (`PL-1371` §5 rule 4).

**Gate:** the leaf plan's Activation needs, in a separate activation PR, including the
maintainer's agreement and the lead's go.

*(Filed 2026-10-05 under working ids 9581 (this row) and 9578 (the plan), reserved by the lead.)*

*(Minted 2026-10-10 as SL-1557 from working id 9581, with its plan PL-1556 from working id 9578, in the D3 batch mint.)*

*(Dispatched 2026-10-10 on `to-lead.md` "2026-10-10 21:12:25 BST — DISPATCH GO: WK-675 S3"; closed 2026-10-10 in the slice PR, ledger LG-1606.)*

*(P3 note, 2026-10-09: WK-675 Slice 13 (SL 9577, Jobs: the filterable list, live over the SSE stream) and Slice 14 (SL 9575, Job detail) moved from P2 to P3. Both stay working ids, unminted and off the D3 id list, and their row blocks stay on the draft branch `pl-9582-wk675-s4-leaf` (#1187 @3b15a829), per to-lead "2026-10-09 11:48:22 BST — Rulings …" item 2, option (B).)*



**2026-10-09 — the Work-plan delta for Slices 5 to 11 is `PL-1546`** (Lean P2 L5), cut as eight `SL-` rows below (`SL-1547` S5, `SL-1548` S6, `SL-1549` S7b, `SL-1550` S7, `SL-1551` S8, `SL-1552` S10, `SL-1553` S11, `SL-1554` S9: the reverse ladder order, DP D of the maintainer's (by delegation) entry "2026-10-08 14:32:33 BST — DELTAS AUDIT (handover/audit-deltas-2026-10-08.md) noted; fixes proceed; DP A, B (c), C confirmed, D AMENDED (build in reverse ladder order)"). `PL-1286` (WK-675's map plan) is `active` from this batch, its status line only, on the maintainer's (by delegation) entry "2026-10-08 12:55:22 BST — P2 RE-PLAN RULED on the inventory (handover/p2-inventory-2026-10-09.md, at 60e9254c): F-1 (a), F-2 (b), F-3 (b), F-4 (a)+(b), F-5 (a)/(b), F-6 (a)" (F-2 (b)).

#### SL-1547 — Slice 5: Editor II — diff shading, bulk operations, CSV import and export (FR-230, FR-231, FR-232, FR-233, FR-235)

```yaml
id: SL-1547
family: slice
title: Slice 5: Editor II — diff shading, bulk operations, CSV import and export (FR-230, FR-231, FR-232, FR-233, FR-235)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S5, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. Diff-vs-previous and diff-vs-seed shading through the paged cells route, the exposure-weight column, the bulk-operation dialog, CSV import confirmation and export, and DP-3's order. **Activation needs:** S4 closed; OQ-1223 decided (DP-3); the FD-1366 bulk-operation typing slice merged (`SL-1669`, named at the D13 mint). Lane or team fixed at GO. *(Cut 2026-10-08 by the planner under working id 9468, reserved by the lead; minted 2026-10-10 as SL-1547 in the D2 batch mint.)*

(Activated 2026-10-12 on the lead's from-lead entry "2026-10-12 06:54:14 BST" (GO S5 SL-1547; lane C; readiness at `3b2081b7`: `PL-1668`'s needs 1–6 met — `SL-1559` closed, `OQ-1223` decided by `RL-1613`, `SL-1391` closed, `SL-1669` merged #1293, `SL-1548` merged #1291, `PL-1668` on main). `PL-1668` set `active` in this activation commit, its status line only; it amends `PL-1546` row 1: the bulk-operation typing need is `SL-1669` (merged), and the slice carries `RL-1613`'s contract-changing scope (R5.4–R5.9). `PL-1546` stays `active`. Ledger working id 9904, reserved by the lead.)

(Closed 2026-10-17 on the slice audit and the lead's verdict (`from-lead-2026-10-09.md`, "Lead VERDICT on SL-1547's audit" and "2026-10-17 22:51:15 BST"); ledger LG-1786, minted 2026-10-17 from working id 9904. The MERGE-ACK is not yet given.)

#### SL-1548 — Slice 6: Sandbox — quote form, ladder waterfall and trace (FR-213, FR-247, FR-248, FR-249, FR-251, FR-252, FR-255, FR-256, FR-258)

```yaml
id: SL-1548
family: slice
title: Slice 6: Sandbox — quote form, ladder waterfall and trace (FR-213, FR-247, FR-248, FR-249, FR-251, FR-252, FR-255, FR-256, FR-258)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S6, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. The quote form from the input contract, the ladder waterfall with its table, declined quotes and typed errors, the trace timeline; FR-249's per-peril components shown absent under RL-1459 (OQ-1460). **Activation needs:** `SL-1367` merged (FD-1335 hold). Lane or team fixed at GO. *(Cut 2026-10-08 by the planner under working id 9467, reserved by the lead; minted 2026-10-10 as SL-1548 in the D2 batch mint.)* *(Activated 2026-10-12 on the lead's GO, the maintainer's (by delegation) entry "2026-10-12 02:53:52 BST — Readiness rulings: GO S6 SL-1548 (swap planner-wk673-c out)" and the lead's readiness record (`SL-1367` closed, `13a02bba`, #1282 — the only activation need). `PL-1546` set `active` in this activation commit, its status line only. The slice's one ledger is `LG-1673` (opened under working id 9869, minted at the merge turn). R6.1: the per-peril components render absent, with a test, while `OQ-1460` is open.)* *(Closed 2026-10-12 on a clean slice audit and the lead's merge, per `CLAUDE.md` §13 (a Slice, not a Work: no maintainer acceptance). Ledger `LG-1673`; the quote sandbox at `/rating/:slug/v/:version/sandbox`. Carried: FR-249's per-peril view limb under `OQ-1460`; amounts shown with no currency under `OQ-551`; decimal inputs crossing as binary floats under `FD-1671`. `PL-1546` stays `active`: it closes when all eight of its slices have.)*

#### SL-1549 — Slice 7b: compare backend — StepChange.own_change from step-definition equality (RL-1261; FR-262 backend limb)

```yaml
id: SL-1549
family: slice
title: Slice 7b: compare backend — StepChange.own_change from step-definition equality (RL-1261; FR-262 backend limb)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S7b, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. `diff_traces` derives `own_change` from step-definition equality by `step_id`, with `RL-1261`'s five negative tests. **Activation needs:** `SL-1367` merged first (both edit `score_compare`). Lane or team fixed at GO. **Not on the automatic cut ladder** (rung 9 is OFF; to the maintainer if rungs 1–7 are spent). *(Cut 2026-10-08 by the planner under working id 9466, reserved by the lead; minted 2026-10-10 as SL-1549 in the D2 batch mint.)*

(Activated 2026-10-12 on the lead's from-lead entry "2026-10-12 05:34:34 BST" (GO S7b SL-1549; lane C; readiness at `604ea084`: `SL-1367` merged, `RL-1261` active). `PL-1546` stays `active`; ledger `LG-1699`, minted 2026-10-12 from working id 9884. **R7b.1's namespaced-`step_id` limb is in scope**: `SL-1340` merged (#1263), so the slice also covers `step_id`s namespaced by a sub-graph mount. Backend-only: `frontend/` is `SL-1550`'s.)

(Closed 2026-10-12 as a Slice, closing acts in the slice PR's mint commit; ledger `LG-1699`, minted 2026-10-12 from working id 9884. Audit written in `LG-1699` (commit `2793387d`; verdicts in the lead's from-lead entry "2026-10-12 09:22:22 BST": all items delivered). `PL-1546` stays `active`.)

#### SL-1550 — Slice 7: Sandbox compare — FR-262's view limb and the own_change rendering rule

```yaml
id: SL-1550
family: slice
title: Slice 7: Sandbox compare — FR-262's view limb and the own_change rendering rule
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S7, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. The compare view over `POST /score/compare`; `own_change: false` never rendered as "unchanged". **Activation needs:** S6 and S7b closed; `SL-1367` merged. Lane or team fixed at GO. **Not on the automatic cut ladder** (rung 9 is OFF; to the maintainer if rungs 1–7 are spent). *(Cut 2026-10-08 by the planner under working id 9465, reserved by the lead; minted 2026-10-10 as SL-1550 in the D2 batch mint.)*

(Activated 2026-10-17 on the maintainer's `to-lead.md` entry "2026-10-17 16:35:35 BST — Maintainer: #1325 read-back VERIFIED; GO SL-1550 (PL-1764)" and the 2026-10-16 09:49:25 BST confirmation of RL-1765 (lane C). `PL-1764` activated with it; its item 7 needs are met: `SL-1548`, `SL-1549` and `SL-1367` closed, `RL-1261` active, and need (3), `RL-1765`, on `origin/main` at `1959b861`. Ledger: `LG-1778` (minted 2026-10-17 from working id 8091). The prep at `b9ef0bd6` is the red-first record.)

(Closed 2026-10-17 at the mint, in the slice PR, on the lead's direction (the #1324 precedent): the written audit in `LG-1778` is adopted by the lead and the maintainer; the merge ACK is not yet given.)

#### SL-1551 — Slice 8: Dislocation views (FR-263, FR-264, FR-265, FR-266)

```yaml
id: SL-1551
family: slice
title: Slice 8: Dislocation views (FR-263, FR-264, FR-265, FR-266)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S8, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. The change histogram, segment grid, attribution waterfall and largest movers, each chart with its table, the run cited by id. **Activation needs:** `SL-1388` (WK-673 S4) closed. Lane or team fixed at GO. **Cut-ladder rung 7** (conditional on #1164's served page: void if exit demo (b)'s served page is this view); not pre-cut. *(Cut 2026-10-08 by the planner under working id 9464, reserved by the lead; minted 2026-10-10 as SL-1551 in the D2 batch mint.)*

**Activation need added 2026-10-10 (draft, for the lead's batch): the typed movers row in `model-schema` is merged.** The lead's ruling, the entry "2026-10-10 01:54:02 BST — RULINGS on S4 @04eaed4a: (1) red-first on parent commits ACCEPTED; (2) untyped movers ACCEPTED FOR S4 ONLY as an owned gap with a hard gate. Not an OQ: it is decided", item (2), read at `docs/contracts/openapi/generated.json` at `04eaed4a`: `GET /api/v1/dislocation-runs/{run_id}/movers` returns `{"type":"array","items":{"type":"object","additionalProperties":true}}`, "Fully untyped: no typed identifier and no typed money". The typed shape, verbatim: "a row model in model-schema with the known fields typed (the policy/quote identifier; before/after/change in integer minor units; change_pct as the repo's decimal form), plus ONE named open field for the portfolio's own columns (e.g. `columns: dict[str, JsonScalar]`), never a bare open object." The hard gate, verbatim: "the typed row is an ACTIVATION NEED of the first slice that consumes /movers (WK-675's movers view). Its plan gets a dated need line (via D3's or its own delta), and no frontend code may read /movers before the typed row is merged. Owner WK-675. If no consumer exists by WK-673's Work close, it is carried by name at P2's close." This slice's "largest movers" is that consumer. The ACK of the slice that adds the typed row checks the response shape and the regenerated client, per the same item.

(Activated 2026-10-21 on the maintainer's (by delegation) GO, to-lead "2026-10-21 15:10:53 BST" items 1 and 2 and "2026-10-21 15:50:30 BST" ("GO SL-1551 (S8) per 15:10:53 — census its remaining needs first"); scope and order: `PL-1833` (active, #1355), whose DP-S8-1 (a) builds the typed movers row inside this slice as Task 1, gated by its Acceptance 5, so the draft "activation need" paragraph above is superseded by `PL-1833` on that point (the typed row is not a pre-activation need). Same-Work pair with `SL-1554` under `RL-1445` item 2: file sets disjoint per the lead's dispatch record of 2026-10-21 15:56:11 BST. Dispatched by the lead (lane C, seat exec-1551). Ledger: `LG-1867` (minted 2026-10-23 from working id 8146).)

*(Closed 2026-10-23 as a Slice, closing acts in the slice PR; ledger `LG-1867`. Audit: `RS-1868`, written by `aud-1551` over the slice, verdict NOT-CLEAN B1–B3, adopted by the lead (from-lead "2026-10-22 18:16:34"); the record fix verified by the lead 2026-10-22 18:25:52 BST. Gate of record `47faad82` (tree `b682a9186e607887a2dca037bcd9e2cbd6655c52`), END 2026-10-22T23:17:34+00:00; its pytest failures are the docs-audit set plus one test re-run alone and green, which STANDS under the maintainer's standing 1(f) (to-lead "2026-10-23 00:18:10 BST"), with the decimal-guard exemption of the maintainer's (by delegation) ruling "2026-10-22 21:08:55 BST". Merge ACK pending; the merge and its read-back are the lead's.)*

#### SL-1552 — Slice 10: Rating version list (FD-1283 option A; a new `03` §3.4 FR, spec first)

```yaml
id: SL-1552
family: slice
title: Slice 10: Rating version list (FD-1283 option A; a new `03` §3.4 FR, spec first)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S10, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. The `/rating` list: versions by status, live badges, effective dates, rows linking to `:slug/v/:version`; spec first, amending the existing `GET /api/v1/rating-versions` §5.1 row per `RL-1483`. **Activation needs:** S8 (order: reverse ladder order, ruled 2026-10-08 14:32:33 BST, item D); `SL-1256` (met); `03` §3.4 serialised with WK-674 S6 (`SL-1260`, `PL-1286:398`). Lane or team fixed at GO. **Cut-ladder rung 2**, with S11 (`handover/cut-ladder-2026-10-08.md`, ruled 2026-10-08 13:21:00 BST); not pre-cut. *(Cut 2026-10-08 by the planner under working id 9462, reserved by the lead; minted 2026-10-10 as SL-1552 in the D2 batch mint.)* *(Activated 2026-10-23, `draft` → `active`, on the maintainer's (by delegation) entry "2026-10-23 11:14:56 BST — Maintainer: SL-1552 (WK-675 S10) GO under L1; RL 8163 ADOPTED; DP-S10-4 and DP-S11-3 decided" in `to-lead.md`, item (D); ledger LG-1902. `router/index.ts` and `App.vue` stay held until SL-1551's squash is on `origin/main`.)*

**Closed 2026-10-27** as a Slice: merged as #1388 (squash `85eac5b29bef93d90d3107abc72adf5126d013c8`, tree `8da3c76ee0740752b75e07e30b09016fa8f2e689`) on the maintainer's (by delegation) merge entry, `to-lead.md` entry "2026-10-25 22:27:45 GMT — Maintainer: #1388 (SL-1552, WK-675 S10) ACK VERIFIED LIVE; MERGE 15 VERIFIED on origin = 85eac5b2; removals owed" (CLAUDE.md §13: a Slice closes on a clean audit and the lead's merge). Ledger: `LG-1902`. Audit: `RS-1904` (CLEAN with B2 resolved before merge and the gate owed, as filed; the lead adopts at the PR's FINAL).

#### SL-1553 — Slice 11: Regression suite view (FR-260, FR-261, FR-1221; FD-1283 option A)

```yaml
id: SL-1553
family: slice
title: Slice 11: Regression suite view (FR-260, FR-261, FR-1221; FD-1283 option A)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S11, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. Golden quotes and property results over WK-672's routes; a run-list read route only if the version's evidence gives no run id (DP-4 (a), spec first). **Activation needs:** S10 (order). Lane or team fixed at GO. **Cut-ladder rung 2**, with S10 (`handover/cut-ladder-2026-10-08.md`, ruled 2026-10-08 13:21:00 BST); not pre-cut. *(Cut 2026-10-08 by the planner under working id 9461, reserved by the lead; minted 2026-10-10 as SL-1553 in the D2 batch mint.)* *(Activated 2026-10-25 on the maintainer's "2026-10-25 22:33:28 GMT — Maintainer: GO — SL-1553 (WK-675 S11, LG 8212, PL-1546 row 7) on `sl-1553-wk675-s11` @e64c4568", `to-lead "2026-10-25 22:33:28 GMT"`: WK-675 Slice 11; DP-S11-3 met at `85eac5b2` (SL-1552's squash is an ancestor of origin/main); the WK-675 follow-on `rating.py` row is none at 01a28e6d (to-lead "2026-10-25 15:38:26 GMT", S11 open point closed). Plan PL-1546 row 7; ruled by RL-1900 (DP-S11-1/2 (a)) and RL-1934 (points 1 to 3, adopted to-lead "2026-10-25 11:22:13 GMT"). Ledger LG-1933.)*

**Closed 2026-10-27** as a Slice: merged as #1396 (squash `866cec47e446eec7f9ccba7cc9e318d6c831ef11`, tree `959dd405c573addf93b03ab6eec93f2a4e812267`) on the maintainer's (by delegation) merge entry, `to-lead.md` entry "2026-10-26 04:43:13 GMT — Maintainer: MERGE 24 (#1396, SL-1553 — WK-675 S11, FR-1932) VERIFIED on origin = 866cec47e446; lane C's last slice is on main; PL 8205's turn is open" (CLAUDE.md §13: a Slice closes on a clean audit and the lead's merge). Ledger: `LG-1933`. Audit: `RS-1935` (NOT-CLEAN on F1 only, then CLEAN for the delta `57bf2fbb..08ae3a72`, as filed; the lead adopts at the PR's FINAL).

#### SL-1554 — Slice 9: Designer III — sub-graph mounting (FR-217, FR-218 authoring view)

```yaml
id: SL-1554
family: slice
title: Slice 9: Designer III — sub-graph mounting (FR-217, FR-218 authoring view)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-08, set at the draft; minted 2026-10-10
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1286, PL-1371]
```

`PL-1286` S9, cut as a draft row for the WK-675 Work-plan delta PL-1546, whose row is this slice's scope. Mounting a pinned sub-graph in the designer. **Activation needs:** S3 closed; `SL-1341` (WK-1250 S3) closed. Lane or team fixed at GO. **Cut-ladder rung 1** (`handover/cut-ladder-2026-10-08.md`, ruled 2026-10-08 13:21:00 BST); not pre-cut. *(Cut 2026-10-08 by the planner under working id 9463, reserved by the lead; minted 2026-10-10 as SL-1554 in the D2 batch mint.)*
(Activated 2026-10-21 on the maintainer's (by delegation) GO, "2026-10-21 15:10:53 BST — Maintainer: GO D28 and SL-1554; build-order item D relaxed" item 2, with RL-1835 adopted by "2026-10-21 15:39:13 BST" (and its 15:39:19 correction: the later-merging of S8, S9, S10, S11 re-merges `origin/main` and re-runs its checks); slice ledger LG-1881.)

**Closed 2026-10-27** as a Slice: merged as #1384 (squash `ef3ac6c8a7fde1559ee3f907e5340f6697d5a552`, tree `b9e058b6e89e44bdeb65ab6412b9a7d24ee5449c`) on the maintainer's (by delegation) merge entry, `to-lead.md` entry "2026-10-25 18:59:00 GMT — Maintainer: #1384 MERGED and VERIFIED (main ef3ac6c8, 11 merges); SL-1552 gate's one real failure RULED — pairing-exposed test-isolation defect; FD LOW; named exception on conditions; GRANT" (CLAUDE.md §13: a Slice closes on a clean audit and the lead's merge). Ledger: `LG-1881`. Audit: `RS-1882 to RS-1886` (RS-1886 CLEAN for the gate-head delta `beae0dff..11c3db18`, as filed; the lead adopts at the PR's FINAL).

#### SL-1639 — WK-675 fix slice — FD-1611: DagDesigner.test.ts stubs the validate route, and the debounce's unmount cancel is proven

```yaml
id: SL-1639
family: slice
title: WK-675 fix slice — FD-1611, DagDesigner.test.ts stubs the validate route, and the debounce's unmount cancel is proven
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-11
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 99f22479a20e7fa64f8b6654e0d371c595b1e35a
phase: P2
work: WK-675
corrected_by: []
relates: [PL-1638, PL-1546, FD-1611, SL-1557, SL-1559]
```

The fix slice of the maintainer's (by delegation) entry "2026-10-11 10:38:57 BST — DagDesigner F39 reds: an FD against WK-675 at D10 ADOPTED, with a small fix slice queued; …", item 3; lane C position (0b) of "2026-10-11 10:39:56 BST", item 2. S3's (#1271) live-validation debounce (`useGraphValidation`, 400 ms, `useGraphValidation.ts:14`) calls `/api/v1/rating-algorithms/validate` at every mount, and `DagDesigner.test.ts` is the one test file that renders the designer without mocking `@/api/ratingAlgorithms` (a sweep of the five files at `99f22479`, quoted in the plan). A test body that runs longer than 400 ms under load fires the real fetch, and the F39 guard (`frontend/src/test-setup.ts`) fails it. **Scope, in `frontend/src/components/dag/__tests__/DagDesigner.test.ts` only:** a regression test that lets the debounce elapse after its assertions, red on base with the F39 line; the module mocked for the whole file in the sibling files' pattern (`DagDesignerValidation.test.ts:9–10`); a test that unmounts before the debounce elapses and proves no validate call follows (the cancel already exists at `useGraphValidation.ts:52–54`; DP-1 (a): prove it, no source change). No shared stub helper exists. **Write set:** that file, the `LG-` (LG-1640) and this row's status lines; any non-test change stops the slice. **Gate:** the full two-half gate ("2026-10-11 10:41:41 BST"). Discharges FD-1611. Work-plan delta PL-1638 (`draft`), whose row is this slice's scope. **Activation needs:** FD-1611 filed (D10); the lead's GO naming lane C, and naming S4 (`SL-1559`) if both run at once (`RL-1445` item 2). *(Cut 2026-10-11 by the planner (planner-wk675) under working id 9916, with its plan under 9918, both reserved by the lead; minted 2026-10-11 as SL-1639 and PL-1638 in the slice PR's mint commit, its ledger as LG-1640, and its finding, drafted as working id 9914, is FD-1611, minted in the D10 batch.)* *(Activated 2026-10-11 by the lead's GO to `executor-dagfix`, lane C, entry "2026-10-11 10:52:36 BST" in the eta; DP-1 (a) adopted at the GO: the unmount cancel is proven, no extra flush, no source change.)* *(Closed 2026-10-11 by the executor at the slice head: LG-1640 `closed`; the gate and the auditor's re-check follow, and the lead's merge completes the close.)*

#### SL-1938 — WK-675 slice SL-1938 — a mount never maps a port to a blank parent name (PL-1937; RL-1876)

```yaml
id: SL-1938
family: slice
title: WK-675 slice SL-1938 — a mount never maps a port to a blank parent name (PL-1937; RL-1876)
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-26
owner: lead
tree: 40ca2645cdaf4c97a57a9fcf52ce1ffde1027521
phase: P2
work: WK-675
corrected_by: []
relates: [FD-1936, LG-1939, RS-1940, PL-1937]
```

A mount never maps a port to a blank parent name: `graph_invariant_issues` refuses it on the mount and names the port (RL-1876; FR-217; OQ-1843 closed). The blank-mapped-port fix slice of PL-1937.

(Minted 2026-10-26 from working id 8250, on the maintainer's (by delegation) entry "2026-10-26 02:29:45 GMT" (the PL-1937 real-mint conditions); finding FD-1936, ledger LG-1939, audit RS-1940; executed on branch `draft/pl-8205`.)

**Closed 2026-10-27** as a Slice: merged as #1397 (squash `8f5aead6a826f9dbb82589cee0e5b355ab9f49ed`, tree `5a8cff218d35e5bf189120b4d7d935769f4afb75`) on the maintainer's (by delegation) merge entry, `to-lead.md` entry "2026-10-26 05:49:38 GMT — Maintainer: MERGE 25 (#1397, PL 8205 slice — FD-1936 fixed, SL-1938) VERIFIED on origin = 8f5aead6a826; WK-675's last fix slice is on main; S1a's turn is open" (CLAUDE.md §13: a Slice closes on a clean audit and the lead's merge). Ledger: `LG-1939`. Audit: `RS-1940` (CLEAN for the build at `dc4f061a`, as filed; the lead adopts at the PR's FINAL).

#### SL-1956 — WK-675 slice FD-1585 — the diff routes answer NOT_FOUND

```yaml
id: SL-1956
family: slice
title: WK-675 slice FD-1585 — the diff routes answer NOT_FOUND
status: closed                    # draft → active → closed (§1.2a)
created: 2026-10-29
owner: lead
tree: d666a4051c036ae588a5c96dec4be88b8c5bdfb9
phase: P2
work: WK-675
corrected_by: []
relates: [FD-1585, LG-1957, PL-1546]
```

The diff routes answer NOT_FOUND: the fix slice of FD-1585 under PL-1546, executed on branch `fix/fd1585-diff-not-found`.

(Minted 2026-10-29 from working id 8270, on the lead's brief (lead 29) under the grant "2026-10-29 12:16:21 GMT"; finding FD-1585, ledger LG-1957.)

(Closed 2026-11-03 as a Slice, by the auditor's closing acts on the lead's instruction (the maintainer's ruling, to-lead "2026-11-03 15:36:59 GMT" item 3), on the audit recorded in LG-1957 and the lead's merge: #1403, squash commit 18728e68fe687f74ea886e8c25fa54b04db43c04, committer date 2026-10-29T13:38:33Z; ledger LG-1957.)

#### SL-1971 — WK-675 slice — FD-1959's NFR-463 static limbs on the WK-675 surfaces, red first (PL-1546 row 10)

```yaml
id: SL-1971
family: slice
title: WK-675 slice — FD-1959's NFR-463 static limbs on the WK-675 surfaces, red first (PL-1546 row 10)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-10-29
owner: lead
tree: 265a552ef3584eef22f506b9ffb001e8f3d27948
phase: P2
work: WK-675
corrected_by: []
relates: [FD-1959, FD-1974, RL-1973, LG-1972, PL-1546]
```

PL-1546 row 10: the fix slice of FD-1959 (NFR-463 static limbs: F1, F2, F3, M3, M4 and the fixed lows), with the red tests and their red table in the slice ledger; FD-1959 closes at the merge on its static limbs (RL-1973), its browser-verification limb lives in OQ-1960, and the ten carried lows are FD-1974 (owner WK-675, due Thu 12 Nov 2026).

(Minted 2026-10-29 from working id 8281, on the lead's brief (lead 29) under the grant "2026-10-29 22:34:57 GMT" and the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1972, ruling RL-1973, finding FD-1974; executed on branch `draft/sl-8281`.)

(Closed 2026-11-03 as a Slice, by the auditor's closing acts on the lead's instruction (the maintainer's ruling, to-lead "2026-11-03 15:36:59 GMT" item 3), on the audit recorded in LG-1972 and the lead's merge: #1411, squash commit d549b8d2d823801d705fdfd1cf58f1e7b28df95c, committer date 2026-10-29T23:57:56Z; ledger LG-1972.)

### WK-690 — **`expression` custom objectives** — SymPy derivation, the gradient/hessian compilation target, the authoring UI, and lifting `expression_objectives_enabled` **plus `custom_objective:author` and its check, which `06` FR-367 requires the `expression` kind to arrive with**

```yaml
id: WK-690
family: work
title: **`expression` custom objectives** — SymPy derivation, the gradient/hessian compilation target, the authoring UI, and lifting `expression_objectives_enabled` **plus `custom_objective:author` and its check, which `06` FR-367 requires the `expression` kind to arrive with**
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 386): **`expression` custom objectives** — SymPy derivation, the gradient/hessian compilation target, the authoring UI, and ~~lifting `expression_objectives_enabled`~~ making `expression_objectives_enabled` liftable **plus `custom_objective:author` and its check, which `06` FR-367 requires the `expression` kind to arrive with** | Added 2026-08-15 by OQ-573's decision, which moved this work out of WK-661 rather than deleting it: `02` FR-144/145, FR-150, §4.6, and `WF-702` Route B. It depends on nothing in WK-669–WK-675 and could equally be pulled into 1b if WK-661 finishes early — but it must not start before the certification machinery it fronts (FR-151) has run for a phase, which is the whole point of the decision — **close audit filed (CR-1980), acceptance owed** *(dated 2026-11-03 by the auditor, on the maintainer's entry "2026-11-03 15:36:59 GMT" item 5 in `to-lead.md`; audited at `c807a59d`; the record proposes, the lead gives the §13 verdicts, and the close is the user's dated line)* — **fresh close audit filed (CR-2078, re-testing CR-1980), acceptance owed** *(dated 2026-11-05 by the auditor, on the maintainer's entry "2026-11-05 11:07:14 GMT" in `to-lead.md`; audited at `2f108b1e`; the record proposes, the lead gives the §13 verdicts, and the close is the user's dated line)* *(Dated 2026-11-07 by the auditor: CR-2078 refreshed at `cdf3871c` on nfr-bench-1 S2's readings; still NOT CLOSE-READY, proposed, on FD 8408 (NFR-476's expression limb, 1.502 against 1.25), FD-2009 and the docs closing acts)*

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:09:00 GMT" (delegated decision D-5, filed when made): the user said: "WK-693, WK-674, WK-690 and WK-1178: plz close them on behalf of me if you are happy with the outcome". WK-690 is CLOSED by the maintainer by the user's delegation WITH NAMED CARRIES FD-2077 (NFR-476 expression limb, read on the S2 EPYC host) and FD-2009 (FR-1840 preview isolation p99, read on S1's Broadwell host, per the correction of "2026-11-09 09:50:51 GMT"), both already-ruled named carries, to be re-owned to the P3 rows at the P2 close; "accept the numbers" is not taken. Acceptance line also appended to `CR-2078`.)*

*(Amended 2026-09-30 by the lead, on `PL-1268` §Activation item 2 and `RL-1265` DP-1 to DP-3.)* Two corrections. First, "lifting `expression_objectives_enabled`" reads "making `expression_objectives_enabled` liftable", because DP-3 (a) keeps the default off: WK-690 switches it on nowhere, and enabling it for a workspace is a separate, dated maintainer decision after WK-690 closes (`RL-1265` DP-3). The `### WK-690` heading and its `title:` still read "lifting" and are deliberately left unchanged, because they are the row's identity string; this From line carries the correction. Second, FR-85, FR-86's field, FR-210 with FR-208's `spline` and `polynomial` arms, and FR-154's expression half left WK-690 for Phase 3 (`RL-1265`), spec change first, deferred with an owner: the maintainer, with the event being the P2 phase closure record, which lists them for P3's first plan.

**2026-09-28 — the start gate is MET** (item E3 in the deputy's OQ-stream entry; Maintainer decision by delegation (deputy, on the maintainer's instruction of 2026-09-28 11:24 BST), 2026-09-28 11:33:12 BST). The gate above says this work must not start before the certification machinery it fronts (FR-151) has run for a phase. That machinery shipped in WK-661 (`CR-754`, closed 2026-08-22). It has since run for a phase: P1b was accepted closed on 2026-08-27 (`CR-822`). **WK-690 must add `sympy`**: `grep -c -i sympy uv.lock` prints 0 at `12431a88`. It lands together with the `docs/skills-map.md` update that the dependency requires (`CLAUDE.md` §10). The first slice is the parser, brought to `02` §4.6's profiles (item E2, filed in the Track E spec PR).

*(Dated line, 2026-11-07, docs batch 16, by the executor, on CR 8314's refresh (F2) and the maintainer's carry ruling (`to-lead.md` "2026-11-07 20:28:26 GMT"): **FR-207's WK-690 limb is moved out of this Work**: its two `custom_objective_ref` residuals are Phase 3's, owner the maintainer, on `RL-1362` DP-S3-5 and `02` FR-207's staging rule. CR 8314 states the move in its "Moved out of WK-690" paragraph and its deliverable table ("reassigned"). The slice and Work rows above that cite FR-207 (SL-1273's title among them) are history and are not edited.)*


#### SL-1271 — Slice 1: the parser brought to §4.6's four profiles, with its limits and the sympy pin (FR-144, FR-145, FR-36, NFR-483, `01` §4.5 `expression` check, `02` §4.6)

```yaml
id: SL-1271
family: slice
title: Slice 1: the parser brought to §4.6's four profiles, with its limits and the sympy pin (FR-144, FR-145, FR-36, NFR-483, `01` §4.5 `expression` check, `02` §4.6)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: dee49f781fd23f9df2e72161885c77fa17a6f1ab
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1268]
```

`pricing_core.data.expressions` gains the `objective`, `factor`, `recipe` and `check` profiles, `where()`, and the node and depth limits, measured on the corpus before they are enforced. `sympy` is added at one exact pin with its `docs/skills-map.md` row. `03` FR-244 and the matching `02` §4.6 note land in one commit (`RL-1265` DP-5). `PL-1268` Slice 1. First in the chain: nothing precedes it. **Gate:** its leaf plan waits on **OQ-1266** (the exact `sympy` pin) being ruled. *(Title completed 2026-09-30 on auditor-plans' F1 for #943: it now lists every id that `PL-1268`'s Core scope table assigns to this slice.)*
Minted as `SL-1271` at #943's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `08bd1c5a` (working id 9950 before the mint).
**Closed 2026-09-30** at #981's merge, `bd67fb5127e0ed57e6c5f4d360bdc4c1ce5ff3bc`, on a CLEAN slice audit (auditor-924d at `df66226c`) and the lead's merge (CLAUDE.md §13); its ledger is `LG-1304`. It was dispatched on 2026-09-30 by the lead from `PL-1295` on lane B. The `draft → active` flip was **not recorded at dispatch**. It is noted here rather than back-dated, and the row goes straight from `draft` to `closed`.

#### SL-1272 — Slice 2: symbolic derivation, the compilation target and the expression certificate (FR-144, FR-146, FR-147, FR-148, FR-149, FR-165, NFR-476, NFR-483, `02` §4.7 expression half)

```yaml
id: SL-1272
family: slice
title: Slice 2: symbolic derivation, the compilation target and the expression certificate (FR-144, FR-146, FR-147, FR-148, FR-149, FR-165, NFR-476, NFR-483, `02` §4.7 expression half)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: dee49f781fd23f9df2e72161885c77fa17a6f1ab
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1268]
```

SymPy derivation of the gradient and hessian, a vectorised compiler through the platform's own expression tree (never `lambdify`), FR-165's per-round budget for both kinds (`RL-1265`), and the `symbolic_vs_numeric` certificate checks. `PL-1268` Slice 2. Starts after Slice 1 closes. *(Title completed 2026-09-30 on auditor-plans' F1 for #943: it now lists every id that `PL-1268`'s Core scope table assigns to this slice.)*
Minted as `SL-1272` at #943's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `08bd1c5a` (working id 9951 before the mint).

**Closed 2026-10-01** at its mint PR #1025 (mint commit `ab2a1a7a`): slice audit CLEAN at `36a2f672` after F1–F6; ledger `LG-1350`; spike `RS-1351`. The row read `active` until the auditor's forward status flip (§1.6).

#### SL-1273 — Slice 3: the `expression` kind through the platform, behind the flag, with `custom_objective:author` (FR-144, FR-146, FR-150, FR-152, FR-163, FR-207, FR-366, FR-367, FR-448, FR-449, NFR-480, NFR-484)

```yaml
id: SL-1273
family: slice
title: Slice 3: the `expression` kind through the platform, behind the flag, with `custom_objective:author` (FR-144, FR-146, FR-150, FR-152, FR-163, FR-207, FR-366, FR-367, FR-448, FR-449, NFR-480, NFR-484)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: dee49f781fd23f9df2e72161885c77fa17a6f1ab
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1268, PL-1382]
```

`kind: expression` in `model-schema`, `/derive`, the flag made liftable with its default off (`RL-1265` DP-3), certification as a job, and the objective error codes registered. `custom_objective:author`: the `06` §4.1 row, the enum member and the route check land in one commit. `PL-1268` Slice 3. Starts after Slice 2 closes. **Gate:** `CR-1247` Proposal 1 (c) is delivered first. That means the decision-maker's `RL-` (or ADR) with the `06` amendment, and WK-1178's permission-parity check, both merged before the commit that adds `custom_objective:author`. *(Title completed 2026-09-30 on auditor-plans' F1 for #943: it now lists every id that `PL-1268`'s Core scope table assigns to this slice.)*
**Closed 2026-10-05** on the slice audit (`handover/audit-sl1273-2026-10-04.md`, local) and its re-check of 2026-10-05, at the mint of ledger `LG-1412` (the executor's closing acts, `executor.md` mint step; `document-ids.md` §1.6).
(Activated 2026-10-04 as WK-690 Slice 3, on the maintainer's GO check, "2026-10-04 16:54:04 BST — DISPATCH GO: WK-690 Slice 3 (SL-1273 / PL-1382) on lane A; executor-1273 starts after #1106 merges"; dispatch record DISPATCH-WK-690-SL1273-2026-10-03.)
Minted as `SL-1273` at #943's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `08bd1c5a` (working id 9952 before the mint).

#### SL-1274 — Slice 4: `expression` Factors (FR-95, FR-208's expression arm)

```yaml
id: SL-1274
family: slice
title: Slice 4: `expression` Factors (FR-95, FR-208's expression arm)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: dee49f781fd23f9df2e72161885c77fa17a6f1ab
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1268, PL-1621, PL-1665, RL-1615, RL-1700]
```

`Factor` gains the expression field and its validator arm. `resolve_factors` resolves it through the `factor` profile, and a numeric result is refused by name, with the message naming FR-210 (`RL-1265` DP-4). `PL-1268` Slice 4. It waits only on Slice 1, and on a free lane under `RL-1263`.
Minted as `SL-1274` at #943's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `08bd1c5a` (working id 9953 before the mint).

(Activated 2026-10-16 on the maintainer's entry "2026-10-16 09:51:01 BST — GO SL-1274 BUILD (WK-690 S4, factor expressions)" (`to-lead.md`) and the lead's request "2026-10-16 09:50:29 BST" (`from-lead`). The write set is widened at the GO to `RL-1700`'s list, `backend/src/app/db/models.py` included. `PL-1621`, `PL-1665` and `PL-1268` are `active`. FD-1704's fix is not this slice's.)

(Closed 2026-10-18 as a Slice by fix4-1274's closing acts (LG-1817 minted from working id 8062), on the pre-PR audit of LG-1817 (auditor-1274, "## Audit", 2026-10-18 18:18:08 BST; head `ebcb6eaa`): F-C1, F-C2 and F-C3 are answered in LG-1817, F-C2's migration hazard (a bare NotNullViolation on `f2b6d90a4c17`'s downgrade) is fixed red-first at `68eb62a7` and proved in the round-trip window written in LG-1817, on the maintainer's "2026-10-18 18:20:40 BST" (`to-lead.md`). MERGE-ACK: not yet given.)

(Dated line, 2026-11-07, docs batch 16, by the executor, on CR 8314's refresh (F3) and the maintainer's carry ruling (`to-lead.md` "2026-11-07 20:28:26 GMT"): "MERGE-ACK: not yet given." above is superseded by the record. The PR is #1344, squash merge `d87dd25971f5c7abddbf63da6cfee247a5daa51a` (committed 2026-10-18 19:08:06 +01:00), and the MERGE-ACK is the maintainer's "2026-10-18 19:07:51 BST — Maintainer: MERGE-ACK #1344 (SL-1274 / LG-1817: WK-690 S4, expression Factors through the platform)" (`to-lead.md`). The status `closed` stands; no sentence above is edited.)

#### SL-1275 — Slice 5: the authoring view, and `WF-702` Route B end to end (`02` §5.3)

```yaml
id: SL-1275
family: slice
title: Slice 5: the authoring view, and `WF-702` Route B end to end (`02` §5.3)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: dee49f781fd23f9df2e72161885c77fa17a6f1ab
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1268]
```

The Custom objective library's editor with live parse errors, the derived gradient and hessian display, and the loss-curve preview. It consumes OQ-550's ruling (WK-675's) if one exists by then, and otherwise records its `ChartFigure` caller in OQ-550's call-site count. One HTTP test file runs `WF-702` Route B. The flag's default is unchanged. `PL-1268` Slice 5. Starts after Slice 3 closes.
Minted as `SL-1275` at #943's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `08bd1c5a` (working id 9954 before the mint).

(Activated 2026-10-21 on the maintainer's entry "2026-10-21 15:03:33 BST — Maintainer: GOs on the 15:02:44 work queue" (`to-lead.md`), item 4. `PL-1268` and `PL-1665` are `active`; `PL-1621` stands as `PL-1665` amends it. The slice's one ledger is `LG-1839` (working id reserved by the lead in eta.md; minted at the merge turn). Executor seat `exec-1275`, branch `sl-1275-wk690-s5-authoring-view`.)

(Built and gated 2026-10-22; **stays `active`** on the maintainer's B4 ruling ("2026-10-22 00:57:13 BST": merge-then-measure, precedent SL-1367 Acc 10). Slice audit `RS-1844` NOT-CLEAN, resolved by R1–R3; re-audit `RS-1845` CLEAN for the delta; the code gate re-ran at `96354f9c` (ledger `LG-1839` item 13). **Carried, owner WK-690:** the `PL-1665` 5.7 measurement (3c, 3d) in a TRUE ALONE window, which closes the slice; `features.expression_objectives_enabled` stays default OFF; FR-1840's 3d budget stays provisional until measured. Also carried to WK-690: FD-1842 (`grammar_refusal` `RecursionError` on the create path, MEDIUM).)

(Closed 2026-11-07, docs batch 16, by the executor, on CR 8314's refresh (F1) and the maintainer's carry ruling (`to-lead.md` "2026-11-07 20:28:26 GMT"): the one condition the paragraph above left open, the `PL-1665` 5.7 measurement, was taken at `dae9637e` on 2026-11-05 (10:15:20 to 10:18:52 UTC; `LG-1839`'s addendum and its dated line of docs batch 11 carry the load and the command): 3d PASS, 3c UNMET, carried by name as FD-2009 (working id 8352, owner WK-690). The row's `status:` is flipped to `closed` here; the paragraphs above are not edited. `LG-1839` stays `active` until S3's readings land; its close follows S3.)

#### SL-1622 — WK-690 fix row: FD-1349, FD-1492 and FD-1512 fixed before close, and FD-1294's discharge line

```yaml
id: SL-1622
family: slice
title: WK-690 fix row — FD-1349, FD-1492 and FD-1512 fixed before close, and FD-1294's discharge line
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-11
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: d699a561d6a93f33b74beb9c07023f8e655bb8c7
phase: P2
work: WK-690
corrected_by: []
relates: [PL-1621, PL-1665, PL-1268, FD-1294, FD-1349, FD-1492, FD-1512]
```

The fix row of DP-W-1 (a), adopted by the lead (from-lead "2026-10-11 11:20:43 BST") and confirmed by the maintainer (to-lead "2026-10-11 11:21:02 BST — DP-F (WK-1250 S3 plan form): (a); DP-W-1 (a): confirmed; dm-wk690 seated: OK", item 2). Three changes land in one PR. The contract guard compares the objective-certificate check-name enum with the code's vocabulary (FD-1349). A custom metric whose `certificate_id` names no `metric_certificate` row is refused at submit (FD-1492). The `pseudo_huber` template certifies on the default grid (FD-1512). Each is red first. FD-1294 is already discharged by `SL-1271` (#981, `bd67fb51`), so only its dated register line is owed, at the close. The row is `PL-1621`'s order 0, and its acceptance is that plan's F.1 to F.6. **Off the cut ladder**: no rung cuts it. **Depends on:** nothing open. **Lane:** at GO.

(Activated 2026-10-12 on the lead's GO, the `from-lead` entry "2026-10-12 05:31:21 BST", on the maintainer's (by delegation) entries "2026-10-11 11:21:02 BST" item 2 (DP-W-1 (a)) and "2026-10-12 02:53:52 BST" item 3 (`PL-1665` approved). `PL-1665` set `active` in this activation commit, its status line only; it replaces F.1 with F.1′. The slice's one ledger is `LG-1680` (opened under working id 9880, minted at the merge turn).)
(Closed 2026-10-12 on a clean slice audit (audited in LG-1680's Audit section (auditor-sl1622); verdicts in the lead's from-lead entry 2026-10-12 06:56:37 BST) and the lead's merge, per `CLAUDE.md` §13 (a Slice, not a Work: no maintainer acceptance). Ledger `LG-1680`. FD-1349 is proved red on BOGUS input against the guard already on main; FD-1492 and FD-1512 are fixed red-first. The register rows and FD-1294's dated line are the auditor's writes at the close. The F.3 fix sits in `pricing-core`, not `model_schema` (the write-set deviation, in the ledger). `PL-1621` and `PL-1665` stay `active`: they close with their other slices.)

#### SL-1994 — WK-690 fix row: FD-1751 and FD-1842 fixed before close

```yaml
id: SL-1994
family: slice
title: WK-690 fix row — FD-1751 and FD-1842 fixed before close
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-03               # drafted 2026-11-03 under working id 8299
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 0493e5e1ffe7593088a150d9ba63fcebcc8d6a98
phase: P2
work: WK-690
corrected_by: []
relates: [LG-1995, PL-1996, PL-1268, PL-1621, PL-1665, FD-1751, FD-1842]
```

The fix row of the maintainer's (by delegation) entry "2026-11-03 16:02:43 GMT" (`to-lead.md`), item (1), on WK-690's close audit CR-1980 §5b. One PR, two limbs, each red first. ~~**Limb 1 (FD-1751):** an `expression` Factor's permutation importance and partial dependence are measured on its resolved levels through a joint operation over all its source columns (FR-174, FR-175, FR-177's mechanism), S4's `expression_factor` omission is lifted from both blocks and kept as a reserved reason, and S4's two omission tests are inverted.~~ **Limb 2 (FD-1842):** FR-145's iterative bound check runs before the recursive structure walk, so a 2000-character unary-chain loss on `POST /custom-objectives` answers 422 `OBJECTIVE_GRAMMAR_VIOLATION`, never 500. Spec: dated amendments to FR-178 and FR-145 in the same PR. Scope and acceptance are `PL-1996`'s (A1–A10). **Depends on:** nothing open. **Executor:** one, `sonnet`. **Gate:** full SOLO, both halves. **Merge by:** Fri 6 Nov 2026, before the Tue 10 Nov freeze. **Lane:** at GO.

(Amended 2026-11-03 on the maintainer's (by delegation) entry "2026-11-03 16:13:51 GMT" (`to-lead.md`), option (ii): limb 1 (FD-1751) struck: FD-1751 is guarded at main (`diagnostics.py:1081-1088` / `:1510-1520`); the expression-Factor diagnostic (FR-174 / FR-175 / FR-177) is carried to P3, owner WK-1178; SL-1994 is FD-1842 alone.)

### WK-693 — Machine-readable process core — RFC-895, adopted remainder (Slices E/F/G)

```yaml
id: WK-693
family: work
title: Machine-readable process core — RFC-895, adopted remainder (Slices E/F/G)
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 378): Machine-readable process core — RFC-895, adopted remainder (Slices E/F/G) | Adopted 2026-09-01 from RFC-895 by the reconciliation's dated acceptance line — the note's Slices A–D had landed 2026-08-30/31 under a dated delegation (the clause-2 exception's first instance, below). E/F/G landed with them: the process core held by `audit-docs` checks 26/27, the plan validator check 28, artifact B and the C2 retry-cap hook; C3 dissolved by RL-920, not built. **Closed** at [`docs/closures/CR-00933-audit-record-nt-0012-0013-0014-adoption-docs-audit-checklists-work-item-close-md.md`](closures/CR-00933-audit-record-nt-0012-0013-0014-adoption-docs-audit-checklists-work-item-close-md.md), accepted by the lead under the adoption record's §1.1 delegation. **Three findings carried open, not absorbed**: **F61** — C2's hook layer is bypassable and has no CI-equivalent backstop; **F58** — artifact B has no live writer; **F57** — zero retry-cap cycles have run, so §7's caps still have no data toward their own revisit condition

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:09:00 GMT" (delegated decision D-5, filed when made): the user said: "WK-693, WK-674, WK-690 and WK-1178: plz close them on behalf of me if you are happy with the outcome". WK-693 is CLOSED by the maintainer by the user's delegation, on CR-933's verdicts (every slice delivered-and-tested or carried, C3 discharged by ruling, no fix-before-close); the row's `status: closed` stands. Acceptance line also appended to `CR-933`.)*


### WK-694 — The register is a ledger, evidence is a file — RFC-896, P1–P5

```yaml
id: WK-694
family: work
title: The register is a ledger, evidence is a file — RFC-896, P1–P5
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 379): The register is a ledger, evidence is a file — RFC-896, P1–P5 | Adopted 2026-09-01 from RFC-896 by the reconciliation's dated acceptance line. **P1–P5 all merged 2026-08-31** (`fa87086`, `890b06e`, `f99b55d`, `cfed4f0`, `6b3459a`, `365ad18`, the `lead.md` enter step): the decision grammar held by check 29 via `scripts/register-lint.py`; `scripts/register-owed.py` generates the owed list a close compiled by hand; the ledger/evidence split is real at `docs/audit/findings/` with **F27** the worked exemplar; migration opportunistic-on-amendment with a falsifiable residue line (38 of 61 rows over the 1000-character threshold at landing). **Three findings filed from the work itself**: **F62**, **F63** (ten WK-671-attributed register rows in no closure record — disposition reserved to the maintainer, reopening a Work close is theirs alone), **F64**. **One deviation deliberately not back-dated**: no adoption plan was filed for work that landed ahead of this row — named here rather than closed over; the next §14 review disposes of it. **Closed 2026-09-28 by the deputy's dated line, by delegation, on [`CR-1173`](closures/CR-01173-wk-694-work-close-the-register-is-a-ledger-evidence-is-a-file.md)**, with RFC-896 §8 (b) deferred to WK-1170 as FD-1174.

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-694 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-1173`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-695 — **File taxonomy, reference coding and custody — RFC-897 Stages 2–5**

```yaml
id: WK-695
family: work
title: **File taxonomy, reference coding and custody — RFC-897 Stages 2–5**
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 380): **File taxonomy, reference coding and custody — RFC-897 Stages 2–5** | [`RFC-897`](rfcs/RFC-00897-file-taxonomy-reference-coding-and-custody-investigation-rev-2.md) §4–§7, built against the ruled inputs (Rulings 55–65). **Stage 2 — the reference-coding standard:** filename grammar and header block per category, over the twelve-category set as amended by RL-941 (the closure/audit record's three homes documented; the map/leaf and rulings-record grammar splits resolved here as the named items RL-941 hands over); one home per category per RL-942 (rulings and ledgers stay in `docs/plans/` under filename grammar; closure/audit records keep their three homes; register + findings keep their two); citation forms per RL-944's mixed grammar — spec, ADR, note, register/findings and workflow journey cite by their existing id, while plan, rulings record, ledger, closure/audit record, contract and process/charter/skill cite by dated filename — prospective only, no frozen retrofit (RL-944 §2a, matching RL-948 for the notes family); `docs/INDEX.md` as the legacy mapping so the standard covers every file without moving one (C1); `scripts/file-lint.py` wired into the gate warn-then-red with a dated flag-day; the five creating skills (`writing-plans`, `close-workstream`, `phase-review`, `adr-write`, `spec-change`) updated to emit the standard. **Stage 3 — the ownership map:** the category × role matrix (creates/amends/retires) as a living file in `docs/process/` (RL-945), every cell citing the charter line that grants it, empty rows and columns filed as findings per RFC-896's grammar. **Stage 4 — the workflow-loop audit:** the lifecycle triple per category (which step creates, reads, retires), the four verdicts, and the unreferenced population — 39 files at `4f95fb3`, 40 at `052afe3` — decomposed into verdict-2 findings or declared verdict-4; verdict-4 status is **derived** from an existing closure record wherever one covers the file, and an explicit declaration is required only for the residual — the 3 verdict-2 files plus any future file with no covering closure record — in whichever of the two forms the implementing slice chooses (RL-943). **Stage 5 — migration and enforcement:** the prospective standard live from the flag-day; legacy migrates opportunistically-on-amendment only, never a bulk rename (C1); the census re-runs at every phase close, with growth in uncategorised or verdict-2 files a red flag in the phase review. **Dependencies:** Stage 4 needs the committed census (`docs/research/file-census-5ef559d.csv`) and Stage 3's matrix; Stage 5 needs Stage 2; Stages 2 and 3 are independent now that Stage 1 and the gate ruling have landed (the note's §8 dependency chain). **Acceptance:** the note's §11 items (a)–(g). The notes move (the note's former S0) already landed as the investigation plan's Slice 4 (`1ec453b`, PR #544) **SUPERSEDED IN PART 2026-09-02 by WK-697.** [`RFC-937`](rfcs/RFC-00937-one-id-per-governed-thing-one-sequence-integer-identity-a-self-describing-layout-and-roles-per-family.md) §9 replaces **Stages 2 and 5** outright — its §1 standard and §4 one-time scripted migration do that work across the whole corpus rather than over the twelve categories alone — **lifts constraints C1 and C2**, and lapses **Rulings 63 and 65** by their own override clauses. RL-943 survives as check 38; Rulings 55–58 are absorbed; RL-941's category set and the Stage 0 census are kept as inputs. **Stages 3 and 4 survive and are not lost with this clause**: they become the two downstream Works RFC-937 §8's closing sentence names — the charter investigation (§1.6 made binding in each charter, with a directory-level `owner:`) and the create-read-retire audit (the process step per transition in §1.2's state machines). The row is kept, not reclaimed (`CLAUDE.md` §5). **Do not plan against Stages 2 or 5 from here.** The direct contradiction, named rather than left for a reader to hit: this row's C1 says legacy migrates opportunistically-on-amendment and *never a bulk rename*, and a bulk rename is precisely what RFC-937 authorises — two live rows planning one corpus in opposite directions is what this clause exists to prevent. Disposition by the lead under the maintainer's 2026-09-01 delegation, recorded at `docs/rulings/RL-00940-the-maintainer-s-delegation-and-rfc-937-s-precedence-recorded-2026-09-01.md`. **Closed 2026-09-28 by the deputy's dated line, by delegation, on [`CR-1183`](closures/CR-01183-wk-695-work-close-file-taxonomy-reference-coding-and-custody.md)**, with Stages 2 and 5 delivered by WK-697 (`CR-1164`) and Stages 3 and 4 taken over by WK-1169 and WK-1170.

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-695 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-1183`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-696 — A public face for a public repository — RFC-898, the residue

```yaml
id: WK-696
family: work
title: A public face for a public repository — RFC-898, the residue
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 381): A public face for a public repository — RFC-898, the residue | Adopted 2026-09-01 from RFC-898 by the reconciliation's dated acceptance line. The content landed 2026-08-30 under the note's §7 light path (`README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `.github/` templates — the clause-2 exception's second instance); the exposure is discharged. **The residue: two impact rows.** Row 9 — this roadmap row existing — is discharged by this row itself. Row 6 — the two repository settings (private vulnerability reporting; issues with templates) — is **not verifiable from the tree**: it is evidenced by a dated maintainer line, which is the maintainer's to write and nobody else can supply it. **Acceptance:** the note's §8 (a) and (c)–(e) — the link check, a test issue filed through each form, and the auditor's outsider read of the `README` **Closed 2026-09-28 by the deputy's dated line, by delegation, on [`CR-1179`](closures/CR-01179-wk-696-work-close-the-closure-record.md).**

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made): the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-696 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work-item closure record `CR-1179`; the row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-697 — **One id per governed thing — RFC-937, the whole standard**

```yaml
id: WK-697
family: work
title: **One id per governed thing — RFC-937, the whole standard**
status: closed
created: 2026-08-14
owner: maintainer
phase: P2
```

From “Workstreams” (line 382): **One id per governed thing — RFC-937, the whole standard** | Adopted 2026-09-01 from [`RFC-937`](rfcs/RFC-00937-one-id-per-governed-thing-one-sequence-integer-identity-a-self-describing-layout-and-roles-per-family.md) by the note's **own dated `accepted` status**, which the maintainer ruled that day is this row's acceptance line: RFC-937 arrived accepted rather than being moved to accepted by a reconciliation, so the *"reconciliation's dated acceptance line"* that WK-693, WK-694 and WK-696 cite has no referent here, and WK-695 already cites neither — the register admits more than one authority form. The ruling is recorded at `docs/rulings/RL-00940-the-maintainer-s-delegation-and-rfc-937-s-precedence-recorded-2026-09-01.md` §4, and the derivation rather than the conclusion is in the map plan's Authority section. **Scope:** the note's §1 standard in full — one global integer sequence across every row and document family, the five-word status vocabulary of §1.2a, the family-per-directory layout, the YAML header with its closed field set, roles per family, phase-as-milestone, and the generated index, ownership matrix and phase report; its §4 one-time scripted migration; its §5 impact map — root governance, all of `docs/`, seven role charters, two agents, every skill (twenty-six substantively, a header on all forty-six), fourteen scripts, twelve tests, two CI workflows, and every code and test file citing a document or requirement; and its §7 acceptance items (a)–(k). **Population, carried with its tree and its predicate because both matter:** the note's "767 files" at `8f5d57d` re-measures to **770** at `89dd2b1` and **771** at `bc7bc36`, but that figure uses a pattern including `VR-` product identifiers, which D5 places permanently out of scope — so the in-scope population at `bc7bc36` is **768**, with 3 files matching only via a `VR-` id. The corpus also grows with every new file citing a requirement, so a slice re-derives both numbers rather than quoting these. The auditor's pinned sweep at `89dd2b1` further corrects the note's own §5.6 evidence in two material places — `backend/src/app` and `backend/tests` each claim roughly the *combined* backend total (measured 88 + 93 + 28 = 209 against ~410 claimed), and `backend/migrations` is claimed at 3 against 28 measured — so W37-6's leaf plan is written from that sweep, never from §5's table. **Eleven slices** cut from §8's stages S1–S4 by `docs/plans/PL-00939-wk-697-one-id-per-governed-thing-map-plan.md`: four building the instruments in parallel, one building the migration script against a fixture corpus, **one supervised run that moves the whole corpus and must land at a gap with no open branches** and is never fanned out, four applying the conventions, and one proving acceptance (j) and (k). **Supersedes WK-695 in part** — see that row. **Decision points — updated 2026-09-02.** The plan recorded eight, two disposed of in it. **DP-1, DP-2 and DP-3 are ruled** as Rulings 66, 67 and 68 (`docs/rulings/INDEX.md#2026-09-02-w37-migration-preconditions-rulingsmd`), together with **RL-990** on a fourth point raised during execution — §1.5's vendored-skill criterion names `graphify`, `systematic-debugging` and the `vue-*` skills as vendored while defining vendored as *"anything shipping its own `LICENSE`"*, which exactly two of twenty-eight do; the parenthesis is ruled a gloss, not a detector. **Two consequences this row must carry.** First, **DP-2 blocks W37-4, not only W37-6** — item (d) and check 36 read one shared constant, so the earlier slice carries the earlier date. Second, **RL-987 enlarges W37-6's commit** by folding the creating instruments into it, ruled as a criterion — every instrument whose output checks 30–39 test — with the note's seven as a floor and `git-hygiene` and the skills README named for explicit disposition; **the maintainer's go-ahead for W37-6 must disclose that enlargement**, which the existing precondition does not cover. Still open: **DP-6**, blocking W37-9, discharged by a dated maintainer line on that slice's PR (`CLAUDE.md` §12 reserves an amendment to what that file requires), and **DP-4**, non-blocking, applied at W37-11. **`CLAUDE.md` §5's never-renumber rule yields to this work**, at two sites, by the maintainer's dated precedence ruling of 2026-09-01; a rule that yields still yields visibly. **Acceptance:** the note's §7 (a)–(k) **Progress, 2026-09-02.** **S1 complete** — W37-1 the standard and thirteen templates, W37-2 `doc-id.py`, W37-3 `doc-index.py`, W37-4 `audit-docs.py` checks 30-39 with ten broken-input proofs. **W37-5 merged**: `migrate` built and proven on a fixture corpus, then hardened after four defects were found in already-merged code by running it against the real tree. **W37-5b and W37-5c closed 2026-09-02** (PRs #617 and #647), each on a clean audit and the lead's merge per `CLAUDE.md` §13 — not the maintainer's, a Slice's close is the lead's. Full narrative, every precondition found only by building the slice, and every finding's adopted verdict (F76-F82, F86-F92 raised, discovery defects, the `RS` family `KeyError` fix, the vendored-manifest fifth abort point cleared): [`docs/closures/CR-01004-work-item-record-w37-5b-the-group-a-preconditions-slice.md`](closures/CR-01004-work-item-record-w37-5b-the-group-a-preconditions-slice.md) and [`docs/closures/CR-01005-work-item-record-w37-5c-the-second-precondition-slice.md`](closures/CR-01005-work-item-record-w37-5c-the-second-precondition-slice.md) — not restated here at length, per this file's own restated-status-goes-stale lesson ([`RFC-756`](rfcs/RFC-00756-duplicated-status-in-claude-md-goes-stale.md)). On a throwaway snapshot of the real corpus, `migrate()` ran to completion at that close. **W37-6 run 2 — the real migration — merged to `main` 2026-09-17**, across four PRs, in order: `#784` (`0651c1e265648cbd3918adfc729ad965b83b1e0b`, the sentinel h1-check36 row) → `#782` (`71f5a2208c7a92bad486ae128775a4a42c7ebc63`, the migration itself — squash of the tool's own run at `M=0651c1e`, commit 1's tree `6d058ba642481404815ab573e848a8cf34e671ee`, plus commit 2's restores, reflows, test dispositions, `docs.yml` verify-ref fix and sweep-enumeration fix) → `#785` (`1cd489c870f9f117c19f009f0a096dc8ac748929`, the closure/(g) record `CR-1063` and this ledger's UNFREEZE, `#757` recorded as the first W37-11 item) → `#783` (`4d9fe1d62328285ac0483b047c3959e39e0f5bd6`, skills — `doc-id-migration-run` added, five skill/role updates capturing what the run learned). **`4d9fe1d` is HEAD at this writing.** **Standing state at `4d9fe1d`, RFC-937 §7:** (a)-(f) and (h) evidenced (checkpoint 3's close record re-measures every delivered-but-untested item); (g) a standing, disclosed FAIL — `CR-1063` §6 breaks down `classified-by-none = 251` of 971 by cause — deferred to W37-11 with `#757` its first item; (i) — "every H row in §5 closed by a named commit" — walked in checkpoint 3's close record. `_docverify.EXPECTED_VERDICTS`: 8 PASS, 15 DISCLOSE, 1 FAIL (g), 24 rows. Register: F87 discharged (proven on `docs/contracts/openapi/gi-pricing.yaml`, a real non-markdown F83-exempt file, not a fixture); F90 no-change, already ruled at the right authority (`CR-1050`); F92 owner of record W37-11, count corrected 53→50; F107-F110 filed at checkpoint 3, each with an FD- essay: F107 the idempotence gap, F108 check-35's two-clause shape (its `W37-10` owner-tag literal corrected to `W37-7`), F109 the pinned-base CI-verify read (a design choice for W37-11's own leaf plan Decision points table, not a silent pick), F111 the vendored-sweep mechanism gap (fixed before close for the two corrupted scripts, PR #788; the sweep-reaches-vendored gap itself is W37-11's), F110 the `(d → W37-11)` docstring/`tracked_files` mismatch — all four owned W37-11 or lead→W37-11. **Checkpoint 3** (`.claude/skills/close-workstream`'s checklist, `docs/plans/PL-01058-w37-6-migration-run-ledger.md:37-38`, corrected 2026-09-18 per `CLAUDE.md:283`): this row's own rewrite, the register updates above and the checkpoint's close record, [`CR-01065`](closures/CR-01065-w37-6-checkpoint-3-close.md), are one PR — see that record for the full re-measure of every delivered-but-untested item and RFC-937 §7(i)'s row-by-row commit walk. **Next: Stage 3** — W37-7, W37-8, W37-9 and W37-10 (the four "applying the conventions" slices and the one proving acceptance (j) and (k), per the map plan's eleven-slice cut). **W37-11's first item was `#757`**, and it had already merged when this paragraph was written: `29e7a9c` (`29e7a9ce41459ff1f4b4b2658d177c6109d35a58`, 2026-09-18 01:45:22 BST), rebased onto `71f5a22` with its own gate and CI, per the deputy's ruling of 2026-09-17. It took row (g)'s g2 `classified-by-none` from 251 to 207, and (g) stayed the standing FAIL. *Corrected 2026-09-27 by W37-11 (`PL-1144` Task 11; the deputy's condition 4 of 11:16:34 BST). The clause said "(rebase onto `71f5a22`, …)", as work still to do.* The idempotence gap (F107), the census-row shrink, the check-35 shape (F108), the pinned-base read (F109), and the docstring mismatch (F110) are also W37-11's. **Progress, 2026-09-27.** W37-7 (#795, `4ed1f88e`; `LG-1137`), W37-8 (#806 to #814; `LG-1141`), W37-9 (#817, `49c06ad7`; `LG-1143`) and W37-10 (#804, `536d3cc3`; `LG-1139`) are closed, each on the auditor's closing record and the lead's merge (#815, #818, #819). **W37-11** runs under `PL-1144` and `RL-1145`. Its instrument PR merged as #821 (`47065da5`). Its evidence for rows (g), (k) and (j) is in `LG-1148`. At `47065da5`, (g) reads `classified-by-none=207`, the same as at `29e7a9c`, with every file assigned to a cause, and stays the standing FAIL, deferred with an owner under RL-1145 DP-4 (b). ~~**The Work close is pending.** It is recorded in the closure record [`CR-1164`](closures/CR-01164-wk-697-work-close-the-closure-record.md), and the row's `status:` stays `active` until the maintainer's dated line (D7, by delegation) accepts the close (`CLAUDE.md` §13).~~ **Closed 2026-09-27 15:25:01 BST by the maintainer's dated line (5), by delegation (D7), on [`CR-1164`](closures/CR-01164-wk-697-work-close-the-closure-record.md).** *Struck and closed 2026-09-27 on the D7 line; `status:` moved from `active` to `closed`.*

*(Dated line, 2026-11-09, docs batch 28, by the executor, on to-lead "2026-11-09 10:07:23 GMT" (delegated decision D-4, filed when made) as corrected by "2026-11-09 10:28:26 GMT": the user, on the maintainer's report of the nine delegated-era Work closes, said: "Nine earlier Work closes rest on your delegations: yes plz make decision on behalf of me". The close of WK-697 is RE-AFFIRMED by the maintainer by the user's delegation, on its Work close record `CR-1164` (`kind: work`; `CR-1065` is the checkpoint-3 close). The 10:07:23 line named `CR-1167` wrongly: that is a plan review (`kind: review`), not the close record. The row stays closed, owner maintainer, and the basis it already records stands.)*


### WK-1169 — The charter investigation — RFC-937's binding charters

```yaml
id: WK-1169
family: work
title: The charter investigation — RFC-937's binding charters
status: active
created: 2026-09-28
owner: maintainer
phase: P3
```

Minted 2026-09-28 by `CR-1167` Proposal 5.1 (plan review 14, accepted by delegation 2026-09-27 16:18:24 BST), the first of the two downstream Works RFC-937's closing section names. **Subject:** the ownership table of `document-ids.md` section 1.6 made binding in each role charter, with a directory-level `owner:`. **Scope, by reference and not restated** (a restated list is the copy that goes stale, RFC-756): every item `CR-1164` (the WK-697 closure record) section 10 lists as taken over with the event "the charter investigation's first slice", and every register row `CR-1167` dispositions to that event. **Status `active`: listed, not started.** Its first slice is the event those rows wait on; no map plan exists yet.

**2026-09-28:** also carries RFC-897 §5 (Stage 3, the ownership map), transferred at WK-695's close (`CR-1183`), 2026-09-28.

**2026-10-08 — WK-1169 moves out of Phase 2 to Phase 3** (G1's moved-out-of-P2 clause; F-1 (a) of the maintainer's (by delegation) entry "2026-10-08 12:55:22 BST — P2 RE-PLAN RULED on the inventory (handover/p2-inventory-2026-10-09.md, at 60e9254c): F-1 (a), F-2 (b), F-3 (b), F-4 (a)+(b), F-5 (a)/(b), F-6 (a)" in `~/gi-pricing-plan.local/channel/to-lead.md`). Obligations carried with WK-1170's (above): owner: the maintainer, event: Phase 3's first plan. Recorded in the docs batch D1, 2026-10-09; the section's `phase:` field is left as filed.

### WK-1170 — The create-read-retire audit — RFC-937's transition steps

```yaml
id: WK-1170
family: work
title: The create-read-retire audit — RFC-937's transition steps
status: active
created: 2026-09-28
owner: maintainer
phase: P3
```

Minted 2026-09-28 by `CR-1167` Proposal 5.1 (plan review 14, accepted by delegation 2026-09-27 16:18:24 BST), the second of the two downstream Works RFC-937's closing section names. **Subject:** the process step for each transition in the state machines of `document-ids.md` section 1.2, and the register, instrument and verify tooling those transitions depend on. **Scope, by reference and not restated** (a restated list is the copy that goes stale, RFC-756): every item `CR-1164` (the WK-697 closure record) section 10 lists as taken over with the event "the create-read-retire audit's first slice", and every register row `CR-1167` dispositions to that event. **Status `active`: listed, not started.** Its first slice is the event those rows wait on; no map plan exists yet.

**2026-09-28:** also carries RFC-897 §6 (Stage 4, the create-read-retire verdicts, including the unreferenced-plans decomposition), transferred at WK-695's close (`CR-1183`), 2026-09-28.

**2026-09-30:** also owns FD-1280's draft-RL guard and FD-1282's frozen-file enforcement, 2026-09-30, the maintainer's entry 06:00:41. *(Amended 2026-09-30 by the lead, on the maintainer's entries "2026-09-30 06:00:41 BST — MERGE-ACK #947 (FD-1280..1282, the F-W10-2 owner); DECISIONS on FD-1280 and FD-1282" and "2026-09-30 06:19:28 BST — MERGE-ACK #921 (FD-1283); WK-1170 confirmed as owner of the FD-1280/1282 checks", which gives this line's wording. PL-1276 takes them into its scope at activation.)*

**2026-10-08 — WK-1170 moves out of Phase 2 to Phase 3** (G1's moved-out-of-P2 clause; F-1 (a) of the maintainer's (by delegation) entry "2026-10-08 12:55:22 BST — P2 RE-PLAN RULED on the inventory (handover/p2-inventory-2026-10-09.md, at 60e9254c): F-1 (a), F-2 (b), F-3 (b), F-4 (a)+(b), F-5 (a)/(b), F-6 (a)" in `~/gi-pricing-plan.local/channel/to-lead.md`, taken on the inventory's flags, with F-6 (a)'s load plan). Its FD-1280 (the draft-RL guard) and FD-1282 (frozen-file enforcement) obligations are carried, owner: the maintainer, event: Phase 3's first plan. Frozen-file enforcement (check 34) stays inactive until Phase 3; the lead keeps enforcing it at ACK by `-U0`. Recorded in the docs batch D1, 2026-10-09; the section's `phase:` field is left as filed.

### WK-1178 — P2 standing maintenance: hotfixes, dependency bumps and security findings

```yaml
id: WK-1178
family: work
title: 'P2 standing maintenance: hotfixes, dependency bumps and security findings'
status: closed
created: 2026-09-28
owner: maintainer
phase: P2
```

Minted 2026-09-28 on the maintainer's instruction of that day ("yes record and implement", answering the deputy's GitHub security review; the deputy's entry 13:10:06 BST in the channel, item 1). `process/document-ids.md` (section 1.9, the PR-title rule) routes a PR that arrives without an `SL-` — *"a hotfix, an external contributor, a dependency bump"* — to *"the phase's standing `WK- maintenance`"*, and Phase 2 had none. **Scope:** work that belongs to no other Work; each item names its `FD-` or its trigger. **First items:** the dependency and workflow hardening finding filed with the GitHub security review, discharged by that review's hardening PR. **Status `active`:** a standing item; it closes with its phase.

*(Dated line, 2026-10-12, the lead's hand-off from planner-wk1250-s3 (branch `pl-9866-9867-lanec-s5-unblock-2026-10-12`), under the maintainer's (by delegation) entry "2026-10-12 02:58:33 BST" (`to-lead.md`; RL-1670): `PL-1667` is a Work-plan delta cutting `SL-1669`, the bulk-operation typing slice (the request and the 201 only), for `FD-1366` Part B on that one route.)*

**FR-177 is WK-1178 scope** (`specs/02-modelling.md`: the joint measurement of an `interaction` Factor, permutation importance and partial dependence through its operands' source columns). FR-176, FR-177 and FR-178 moved here from WK-690, which is `expression` custom objectives, by FD-1195. **Dated 2026-09-28:** the deputy's ruling DP-FD1195-2 (entry of 21:41:20 BST) delivers FR-178 only in the FD-1195 PR and makes FR-177 **its own WK-1178 PR**; FR-177 carries a dated amendment naming the owner as WK-1178, and it is not built at that date. **FR-178 is delivered in two parts:** partial dependence in #880 (`9fa2b833`); the permutation-block omission record in #887 (open) — the deputy's correction of 2026-09-28 22:52:41 BST, which withdraws its earlier reading that #880 delivered FR-178.

**NFR-526, NFR-527 and NFR-536 are measured under WK-1178**, on the exit tree *(added 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 7: "NFR-526, 527 and 536 are measured under WK-1178.")*. They measure paths built today (API metadata p95, Job submission latency and trace propagation), so G4 reads them as measured, not carried. *(Dated line, 2026-11-09, docs batch 33, by the auditor, on `to-lead` "2026-11-09 23:29:42 GMT" (1), amending the 2026-09-29 words of this line: NFR-526, NFR-527 and NFR-536 are each **carried to P3-A, "not measured at the P2 exit"**; no reading exists at the exit tree, and G4 reads them "carried, unread" (G4 MET AS CARRIED). The P2 close line lists the three.)*

***Dated line, 2026-11-11 10:58:58 GMT — WK-1178 CLOSED*** (the maintainer's act, by delegation, on D-5 (to-lead "2026-11-09 10:09:00 GMT" (4)) and the accepted §14 review; written by the planner in the P2-close docs batch). The maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD", MY ACTS: "WK-1178 CLOSED at the P2 close". The Work closes with its phase, as this row's first paragraph says ("it closes with its phase"); the phase record is [`CR-2110`](closures/CR-02110-phase-record-2-rating-engine.md). `status:` above read `active` from 2026-09-28 and reads `closed` from this line. **Its still-open items are re-owned by name, as the P3 drafts (`P3-WK-drafts.md`, sha256 prefix `196357ab59ac`) and `CR-2110` §Re-owning map say:** NFR-526, NFR-527 and NFR-536 → **WK-2112** (P3-A), "not measured at the P2 exit" (the line above); FR-177, the expression-Factor limb FR-174/175/177 of FD-1751 → **WK-2113** (P3-C); `SL-1601` (FD-1589 row 8) → **WK-2113** (P3-C), re-parented by its own dated line; NFR-490's result-identity limb (register `:445`) → **WK-2113** (P3-C), the overhead limb → **WK-2112** (P3-A). Its register rows are re-owned by subject (to-lead "2026-11-09 15:03:02 GMT" (3)): lifecycle rows → WK-2104, product rows → P3-C, tooling and process rows → P3-D; the owner cells are the register's, edited in the same batch. Every slice below is `closed` or `retired`.

#### SL-1300 — WK-1178 fix slice — compile_bundle refuses a step ref not pinned at its exact version (FR-237)

```yaml
id: SL-1300
family: slice
title: WK-1178 fix slice — compile_bundle refuses a step ref not pinned at its exact version (FR-237)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: eeda8f4ba20d247ac18d6a35d7f81589c8527ed2
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1299, FD-1297, RL-1298]
```

`compile_bundle` refuses a `table`, `lookup` or `model_call` step whose ref is not pinned at its exact version, with `RATING_VERSION_UNPINNED`. `03` §5.1 gives that code a meaning, spec first, in the same commit. The model path's bare `KeyError`s at score become coded. The owner, severity, scope, acceptance and order are the maintainer's, as FD-1297 records under *Disposition*. Leaf plan `PL-1299`. *(Minted 2026-09-30 as SL-1300. The id was assigned in the lead's mint train, stacked on #964's RL-1298: `doc-id.py next --ref origin/main` printed 1298 at `4009de14`. It was filed under working id 9872.)* **Order:** it merges before WK-1250 Slice 1 is dispatched, since `compile.py` has a single writer. It takes the next free `RL-1263` slot and does not pre-empt WK-674 Slice 2 or WK-690 Slice 1. **Gate:** its leaf plan's DP-F1 to DP-F3 are ruled by RL-1298.
**Closed 2026-09-30** at #988's merge, `2118679b3e1cb0bce5ffae01dc02a54ad651890a`, on a CLEAN slice audit (auditor-plans at `5578bdf8`) and the lead's merge (CLAUDE.md §13); its ledger is `LG-1308`. `FD-1297` is resolved by it.

#### SL-1315 — WK-1178 slice — FR-244's enforced allow-list and FR-274's guard over every authored rating string

```yaml
id: SL-1315
family: slice
title: WK-1178 slice — FR-244's enforced allow-list and FR-274's guard over every authored rating string
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 9f63d0feee524815e7e0c68c99a53ac3f80e6c37
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1314, RL-1312, RL-1313]
```

The code that the FR-244 ruling, RL-1312, assigns to WK-1178. FR-244's operator and function allow-list is enforced at save over every authored string: `expr`, `condition`, clamp bounds and `key_expr`. FR-276's compile, FR-274's division guard, and the determinism and scale checks are widened to the same strings, and `??` is never a guard. A residual evaluation failure at scoring gets its own code, not `RATE_TABLE_MISS`. It discharges the finding filed as #968 (FD working id 9885). Leaf plan `PL-1314`. *(Minted 2026-09-30 as SL-1315, by hand in the lead's batch-4 mint turn. It was filed under working id 9832.)* **Order:** after the fix slice (PL-1299) and before WK-1250 Slice 1, serialised on `compile.py` under `RL-1263`. **Gate:** its DP-G1, DP-G3, DP-G4 and DP-G5, ruled by RL-1313. DP-G1 is where FR-244's amended text lands: WK-690 Slice 1, Task 6.

**Closed 2026-09-30** at #1012's merge, `3a5f7cd5ba869eddf913761dba29d636e66afe94`, on a CLEAN slice audit (auditor at `3fa635eb60c18e05103205696cfd504ad69ba5ca`, recorded in the maintainer's channel entry "2026-09-30 18:07:45 BST") and the lead's merge (CLAUDE.md §13); the maintainer's MERGE-ACK and read-back ("2026-09-30 19:28:53 BST — #1012 read-back verified; SL-1315 closed") confirm it. Its ledger is `LG-1332`. The row read `active` after the merge and was flipped here, a forward status, by the auditor at `origin/main` 248dbf11.

#### SL-1352 — WK-1178 hotfix — runner-independent template-certificate test

```yaml
id: SL-1352
family: slice
title: WK-1178 hotfix — runner-independent template-certificate test
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-01
owner: executor
tree: 7190787f494a921f89339ae62f8e3ae666bc4e2b
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1354, LG-1353, LG-1350]
```

Test-only hotfix for main's red CI after #1025: `test_template_certificate_unchanged` pinned a runner-dependent `max relative error` figure. The comparison normalises every measured figure a template certificate prints and bounds the two finite-difference errors by the engine's tolerance; a guard test fails if any other figure survives. No leaf plan; the dispatch record `DISPATCH-WK-1178-HOTFIX-9790-2026-10-01.md` (local) and the maintainer's ruling of 2026-10-01 are the scope. *(Minted 2026-10-01 as SL-1352; filed under working id 9790. Ledger `LG-1353`, finding `FD-1354`.)*

*(Reopened 2026-10-01 05:11 BST to `active`: CI run 36812617020 at `5a4beb63` failed on a second runner-dependent figure the first fix did not normalise; the lead's Delta 5 and Delta 6 are the rework scope. A fresh auditor re-closes.)*

#### SL-1360 — WK-1178 slice — the permission-parity check (PL-1359, RL-1305)

```yaml
id: SL-1360
family: slice
title: WK-1178 slice — the permission-parity check (PL-1359, RL-1305)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-01
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: f95e10007329575aac81283d7c3832d8b2db1164
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1359, RL-1305, CR-1247, RL-1236, PL-1268]
```

A pytest invariant fails the gate in three cases: `06` §4.1's permission tables and `model_schema.Permission` disagree; a Built name has no check site (a flattened, reach-proved `requires()` route dependency, or an AST-found `require_permission(` call) and no owner; or a Built name has a check site and still carries an owner (`CR-1247` Proposal 1 (c), decided by `RL-1305`). It must merge before WK-690 Slice 3's commit that adds `custom_objective:author` (`PL-1268` Slice 3). It retires `RL-1236`'s interim re-derive-at-each-close rule when it merges. Leaf plan `PL-1359`, which supersedes `PL-1279`, activated with this row. *(Minted and activated 2026-10-01 as SL-1360, on the maintainer's entry "2026-10-01 08:04:53 BST — correction ACCEPTED (RL 9856 = RL-1305, already minted); lane B proposal AGREED, with the delta in the dispatch record".)* *(Closed 2026-10-01 on a clean slice audit: the executor ledger is `LG-1370`, and the slice delivers in PR #1049 with the merge to come.)*

#### SL-1367 — WK-1178 slice — FD-1335 Part A: the /score and /score/compare 200 responses documented, and one untyped-body guard over 2xx responses and JSON request bodies

```yaml
id: SL-1367
family: slice
title: WK-1178 slice — FD-1335 Part A: the /score and /score/compare 200 responses documented, and one untyped-body guard over 2xx responses and JSON request bodies
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-01
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 9b0fb97c9ed1cea743639897351191bc1a862041
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1335, FD-1366, PL-1364, PL-1348, SL-1345, RL-1343, RL-1365]
```

`FD-1335` Part A: `responses={200: {"model": ScoringResult}}` on `POST /api/v1/score` and the `ScoreComparison` equivalent on `POST /api/v1/score/compare`, with the raw `Response` kept and no outbound validation (`NFR-502`); `docs/contracts/` regenerated (`FR-451`); `NFR-502` measured again in a solo window; and a guard in `backend/tests/test_contracts.py` over both forms of an untyped JSON 2xx response, each form proven red first, with four permanent exclusions and twelve marked `pending FD-1335 part B`. Leaf plan `PL-1364`. **Serialised after `SL-1345` merges**, by the lead's decision on the evidence: both edit the `responses=` argument on the same two `score.py` decorators, which is not registry-exempt (`RL-1263`), and the contract must document the post-ladder rung shape. It lands before WK-675 dispatches a slice that consumes `/score` or `/score/compare` (`FD-1335` *Disposition* item 1). Filed under working ids 9787 (this row) and 9788 (the plan), allocated by the lead; both are minted at the plan PR's merge turn.

*(Amended before mint, 2026-10-01, by the maintainer's decision, relayed by the lead.)* The guard is now one guard over both 2xx responses and JSON request bodies, folding in `FD-1366` (filed as working id 9779). Each side is shown red first on broken input. Multipart bodies are excluded with a citation. The five untyped request routes are temporary exceptions: four are marked `pending FD-1366 Part B`, and `seed-from-model` is marked `pending FD-1357's fix DP`. No handler outside `score.py` is edited. `FD-1366` Part B types the four existing shapes in a later slice. DP-A1 and DP-A2 are ruled by `RL-1365` (filed as working id 9783). *(Minted 2026-10-01 as SL-1367, filed under working id 9787; its plan is PL-1364, mint batch A.)*

*(Activated 2026-10-11 by the lead's GO, the activation record `from-lead-2026-10-09.md` "2026-10-11 10:58:50 BST — Lead: GO SL-1367 (WK-1178, FD-1335 Part A, PL-1364)", accepted in `to-lead.md` entry "2026-10-11 10:59:23 BST — SL-1367 GO accepted; Task 5's NFR-502 re-measure: run LOCAL now as measured, diagnostic, verdict CARRIED to the dedicated-VM run list". DP-A3 = (a) and DP-A4 = (a), lead-kind, recorded dated in that entry; history in `to-lead.md` "2026-10-05 18:25:42 BST". The slice's ledger is LG-1637, minted 2026-10-11 from working id 9925.)*

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1637, plan PL-1364. Acceptance 10's timing and Task 4's dated NFR-502 line are CARRIED to the dedicated-VM discharge, owner WK-1178 (`to-lead.md` "2026-10-11 16:29:03 BST" and "2026-10-11 16:30:29 BST").)

#### SL-1377 — WK-1178 fix slice — FD-1357: multi-factor seeding per RL-1361, typed seed request and 201

```yaml
id: SL-1377
family: slice
title: WK-1178 fix slice — FD-1357, multi-factor seeding per RL-1361, typed seed request and 201
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-03
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 1dd5e264195677b4a13268b80ac8673c2c027135
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1357, RL-1361, PL-1267]
```

`seed_from_model` seeds a GLM with two or more factors: one seed request names one Factor and gives one table with one key, bound by `factor_ref` to the Factor version the model pins (`RL-1361` sections A and D; FD-1357, HIGH, on G2's path). The seed route's request body becomes a typed `model-schema` request and its 201 a typed response, both published under `docs/contracts/schemas/generated/` (the maintainer's rules (i) and (ii); the seed-from-model entry of `FD-1366`). The `[seeding]` texts of `RL-1361` are applied byte for byte. Leaf plan `PL-1376`, `active`. **Order:** lane B, after `SL-1360` and before the FD-1356 fix, the RL-1343 decimal-output fix and `PL-1364` (the maintainer, 2026-10-01, about 10:10 BST). *(Filed 2026-10-01 under working id 9763, reserved by the lead. Minted 2026-10-03 as SL-1377; its plan is PL-1376, the FD-1357 batch.)*
(Activated 2026-10-03 as the FD-1357 fix (WK-1178), on the maintainer's GO check, "2026-10-03 16:59:11 BST — DISPATCH GO: the FD-1357 fix (SL-1377, PL-1376; WK-1178) on lane B; this entry is PL-1376 activation need 7's maintainer agreement"; dispatch record DISPATCH-WK-1178-SL1377-2026-10-03.)

#### SL-1563 — WK-1178 fix slice — money_minor closed both ways at save, the numeric type check

```yaml
id: SL-1563
family: slice
title: WK-1178 fix slice — money_minor closed both ways at save, the numeric type check
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4d3be1414ad4dacdaa0c14ef49fb21853adbaed6
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-1263, PL-1371]
```

The FD-1424 fix (MEDIUM, LATENT; owner WK-1178), on the maintainer's (by delegation) entry "2026-10-05 17:36:28 BST — FD 9549 (#1197 @9c8a52c6): MEDIUM LATENT confirmed; disposition (a) narrowed, with money_minor CLOSED both ways; batch 2 agreed". FR-227's save-time check treats every pair of `_NUMERIC` types as interchangeable (`compile.py:124-129`), so a `money_minor` value can be declared into `decimal`, `relativity`, `percentage`, `count` or `int`, and the reverse. This slice closes `money_minor` in both directions: out only into `money_minor`, for every producer; in only from `money_minor`, or from `decimal` at an output step (FR-226). Red first, one red per refused direction on `output_type_issues`, `_check_result_types` and `fragment_output_type_issues`, plus a sweep showing that no committed algorithm or fixture newly fails (a STOP if one does). `int`→`money_minor` and the non-money pairs were OQ-1560's. *(Dated note, 2026-10-05: OQ-1560 was decided at 17:42:06 BST as A1 + B3: `int`→`money_minor` is refused, and only the widenings `int`/`count`/`relativity`/`percentage`→`decimal` and `count`→`int` are allowed. The sweep runs before the reds, and a hit is a STOP to the maintainer.)* A-2's `model_call` refusal (#1178 item 15) is the overlap: whichever lands second leaves one refusal. Open: DP-1, `decimal` into a `money_minor` sub-graph output port, the maintainer's (by delegation). *(Dated note, 2026-10-11, planner-9813: "Open: DP-1" is stale. DP-1 was ruled (ii) on 2026-10-05 (17:50:43 BST) and DP-2 (r) (17:54:12 BST), both recorded in RL-1564, Ruled items 3 and 5 (`docs/rulings/RL-01564-money-minor-closed-both-ways-at-save-sub-graph-ports-carry-decimal-and-fr-227-takes-t1-to-t4.md:152`, `:173`); no DP is open. The write set gains `packages/pricing-core/tests/test_rating_glm_model_call.py` `:456`, `:463` and `:469` only (DP-7 (i), the maintainer's (by delegation) entry "2026-10-11 11:48:00 BST") and the mount-port caller `compile.py:702` (SL-1340 merged first); the dated delta PL-1627 carries both.)* Leaf plan PL-1562 (`draft`). **Activation needs:** FD-1424 minted; OQ-1560 decided on main (#1200); DP-1 ruled; the emergency slice (SL-1427) merged, then lane B's order (the FD-1420 fix, then this, unless PL-1454 is ready first); the lead's go in an activation PR. *(Filed 2026-10-05 under working ids 9522 (this row) and 9521 (the plan), reserved by the lead.)*
(Activated 2026-10-17 as WK-1178's money_minor fix slice (FD-1424, PL-1562), on the maintainer's GO, `to-lead.md` "2026-10-17 13:23:18 BST — Maintainer: GO SL-1563 (PL-1562: needs 1–5 met as cited; …)" [elided at the ellipsis]; activation need 6 is that GO plus `RL-1445`'s same-Work lines: (a) file sets resolved by the contention rules — the one shared path with the merged A-2 is `compile.py`, serialised (this slice lands second and removes A-2's `model_call`-only branch), and PL 9610's mount-port caller of `_compatible` passes `at_output_step=False`; (b) no plan dependency either way: neither slice consumes the other's output. `PL-1562` set `active` in this slice branch's activation commit.)

(Closed 2026-10-17 as a Slice on a clean audit: audit written in LG-1785 (Audit section, by `auditor-1563`, at 3e8cc2f4), adopted by the lead 2026-10-17 17:24:19 BST; the gate at 3e8cc2f4 accepted by the maintainer. Ledger LG-1785, minted 2026-10-17 from working id 8083. MERGE-ACK: not yet given.)

#### SL-1409 — WK-1178 fix slice — FD-1356: a validation rule is approved only through the approval workflow

```yaml
id: SL-1409
family: slice
title: WK-1178 fix slice — FD-1356: a validation rule is approved only through the approval workflow
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-04
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 1dd5e264195677b4a13268b80ac8673c2c027135
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1356, RL-1301, PL-1306, SL-1256, RL-1407, PL-1408]
```

`FD-1356`'s fix (HIGH): rule approval goes through `approvals.submit` and `approvals.decide`, `_carry_to_the_artifact` gains the validation-rule branch, and the direct approve route becomes a thin client of the decide path or is removed (DP-1). A quorum of 2 leaves the rule in `review` after one approval. A dry-run whose outcome is `error` is refused at submit and at approve, one red-first case per cause (missing column, unknown check, missing table), and a `fail` outcome stays accepted. `RL-1301` A.4.5's temporary `approve_rule` allowance is removed red first. Rule approvals that no approval request backs are reset to `review`, with the count recorded (follow-on 2). Task 0 is the maintainer's containment query over every `gipricing*` database, with a STOP on a non-zero result; it printed 5 at planning time. The maintainer decided DP-0 as (c): export the rows, drop the scratch database, re-run. The re-run printed 0 on 2026-10-01, to be re-confirmed at dispatch. The remedies of FD-1415 (an approved rule's dry run cannot be replaced) and FD-1414 (a Rule Set runs only approved, existing members) also ride in this slice, as the maintainer decided. RL-1407 rules the plan's decision points and these remedies. Leaf plan PL-1408 (`active`). **Activation needs:** WK-674 S2 (`SL-1256`) merged (the maintainer, 2026-10-01 ~10:10 BST, order (b) S2 → this fix); lane B order `SL-1360` → the FD-1357 fix → this slice → the `RL-1343` decimal fix → FD-1335 Part A *(order superseded 2026-10-05 for its last two steps, on the maintainer's (by delegation) entry "2026-10-05 18:25:42 BST — PL 9499 (#1213 @b342ae09): DP-3 = SL-1367 FIRST, CONFIRMED; DP-1 correction noted; the test inversions accepted with one condition": FD-1335 Part A (`SL-1367`) comes before the `RL-1343` decimal fix (SL-1569); `PL-1364` DP-A3 is answered by that entry)*; the plan's decision points ruled; the maintainer's agreement and the lead's go in a separate activation PR. *(Filed 2026-10-01 under working ids 9761 (this row) and 9762 (the plan), reserved by the lead. Minted 2026-10-04 as SL-1409; its plan is PL-1408 and its ruling RL-1407.)*
**Closed 2026-10-05** on the slice audit (LG-1417 §"Closing note"; local working copy: `handover/audit-sl1409-2026-10-05.md`) and its re-check, at the mint of ledger `LG-1417` (the executor's closing acts, `executor.md` mint step; `document-ids.md` §1.6).
(Activated 2026-10-05 as the WK-1178 FD-1356 fix slice, on the maintainer's GO check, "2026-10-05 09:44:39 BST — DISPATCH GO: FD-1356 fix (SL-1409 / PL-1408) on lane B, option (b); executor-1409 starts once the `__all__` registry amendment merges (or once WK-690 S3 merges, if that comes first)"; dispatch record DISPATCH-WK-1178-SL1409-2026-10-04.)

#### SL-1427 — WK-1178 emergency fix slice — FD-1425: guard (c), a quote input never overrides a produced value

```yaml
id: SL-1427
family: slice
title: WK-1178 emergency fix slice — FD-1425: guard (c), a quote input never overrides a produced value
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05            # original date 2026-10-05, set at the draft; minted 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4d3be1414ad4dacdaa0c14ef49fb21853adbaed6
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1374, RL-1263, SL-1391]
```

The emergency fix for FD-1425 (HIGH), on the maintainer's (by delegation) rulings of 2026-10-05 ("17:25:07 BST — URGENT RULING …", narrowed by "17:27:55 BST — FD 9572 CAUSE …" item 1 and "17:30:02 BST — Rulings: T2 routing …" items 1–2). Through `score_one`, on a **correctly ordered** algorithm, a caller's undeclared input named like a produced value overrides it: `instalment_loading_minor=777` quotes payable 777 against 5250. Scope: **guard (c) alone** at the entry (`score.py:911` and `:1067`): an undeclared input key naming any produced value is refused with `INPUT_CONTRACT_VIOLATION`, the declared inputs subtracted, with RL-1423's T2 (FR-213) in the same commit. Red first: the (3f) case; every produced name; one case per path (`/score`, `/score/compare`, trace reproduction, batch); the ordered no-key 5250 and the bundle hash unchanged; the in-place clamp of a declared input still allowed. The root, `to_wire`'s sink fan-in (R-b), is PL-1435's; a no-caller-key misprice, if auditor-fanin finds one, is a second emergency slice after this one. Leaf plan PL-1426 (`draft`; filed 2026-10-05). **First in lane B**, beside SL-1391 (WK-673) under RL-1263's different-Works rule; the FD 9707 fix (PL-1447) and the wiring fix (PL-1435) follow it, rebased. **Activation needs:** RL-1423 minted first; auditor-fanin reported; FD-1425 and this plan minted (at once, ahead of everything but batch 1's merge); the plan made `active` by a dated line; the maintainer's (by delegation) GO, then the activation PR. ~~Its merge lifts the 17:25:07 hold.~~ *(Corrected 2026-10-05 at activation: the hold lifts ONLY by the maintainer's (by delegation) dated entry after the merge read-back, GO condition (4), "2026-10-05 18:51:16 BST — DISPATCH GO: WK-1178 EMERGENCY SL-1427 (PL-1426) on LANE B, FIRST".)* *(Row cut 2026-10-05 by the planner; working ids 9561 and 9560 reserved by the lead; narrowed to (c) alone after 17:32:18 BST, pre-mint.)*
(Activated 2026-10-05 as the WK-1178 emergency slice, on the maintainer's (by delegation) GO, "2026-10-05 18:51:16 BST — DISPATCH GO: WK-1178 EMERGENCY SL-1427 (PL-1426) on LANE B, FIRST"; dispatch record DISPATCH-WK-1178-SL1427-2026-10-05.)
(Closed 2026-10-05 on a clean slice audit adopted by the lead, by the executor in the mint commit under the charter's mint-step clause and the document-ids §1.6 close-cell amendment of 2026-10-04; ledger LG-1432, PR #1219. **The 17:25:07 BST deploy/approve HOLD does NOT lift at this merge:** it lifts only by the maintainer's (by delegation) dated entry after the merge read-back (GO condition (4)); the roadmap and the register cite that entry.)

#### SL-1430 — WK-1178 fix slice — FD-1421: POST /rating-versions declares the algorithm and the pins

```yaml
id: SL-1430
family: slice
title: WK-1178 fix slice — FD-1421, POST /rating-versions declares the algorithm and the pins
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05            # original date 2026-10-05, set at the draft; minted 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: caa4e411a9c07a389cf47092a923c7761b2b92dc
phase: P2
work: WK-1178
corrected_by: []
relates: [SL-1300, FD-1297, CR-838, PL-1371, SL-1409, SL-1391, RL-1263, FR-237]
```

The fix for FD-1421 (HIGH, the maintainer (by delegation), 2026-10-05 13:12:56 BST; on G2's path): `POST /api/v1/rating-versions` takes `algorithm_ref`, `pins` and `model_reference_mode`, typed by a new `model-schema` `RatingVersionCreate` that replaces the route-local class, and published under `docs/contracts/schemas/generated/`. A ref of the wrong type is 422 at create, and so is a model-reference-mode mismatch with an algorithm that resolves (FR-223, RL-1438 item 2); resolvability and maturity stay with compile (FR-240), so an unknown, unapproved or peril-structure pin is refused there (the last is FD 9995's tripwire). A version created over HTTP compiles, red first. The demo seed declares its algorithm and pins at create and stops writing them on the row. RL-1428) decides option (a), and its T1 to T3 are applied byte for byte. Leaf plan PL-1429 (`draft`). **Activation needs:** FD-1421 and RL-1428 minted; PL-1429's DP-1 (RL-1438 item 2's mode check at create, where `algorithm_ref` resolves), DP-2 (RL-1428's seed predicate) and DP-3 (the type check on the request only), decided (a) by the maintainer (by delegation), 2026-10-05 13:20:26 BST, items 25–27 (met); the plan active; the lane: first in lane C, with WK-675 S2 after it (the maintainer (by delegation), 2026-10-05 13:29:05 BST, applying the 13:12:56 BST priority rule); DP-4 and DP-5 accepted (a) with conditions (13:29:05 BST, item 33; met); the trial merge with SL-1391 recorded (item 32); the dispatch GO. *(Filed 2026-10-05 under SL-1430 (this row) and PL-1429 (the plan), reserved by the lead.)*
**Closed 2026-10-06** on the slice audit (`handover/audit-sl1430-2026-10-06.md`, local; L1 and L2 accepted), at the mint of ledger `LG-1468` (the executor's closing acts, `executor.md` mint step; `document-ids.md` §1.6). FD-1421 is closed by the auditor after the merge, as its register row says.

(Activated 2026-10-05 as the FD-1421 fix slice, first in lane C, on the maintainer's (by delegation) GO, "2026-10-05 19:58:58 BST — DISPATCH GO: WK-1178 SL-1430 (PL-1429, the FD-1421 fix) on LANE C", as corrected by "2026-10-05 19:59:43 BST — CORRECTION to my 19:58:58 GO: the errors.py append is NOT struck; the STOP condition is amended as you propose"; dispatch record DISPATCH-WK-1178-SL1430-2026-10-05.)

#### SL-1455 — WK-1178 fix slice — NFR-489: the /score request path meets its p99 budget at 25 to 200 rps

```yaml
id: SL-1455
family: slice
title: WK-1178 fix slice — NFR-489: the /score request path meets its p99 budget at 25 to 200 rps
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-06            # original date 2026-10-04, set at the draft; minted 2026-10-06
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4eb1364428a2861fbc8014957e89924f631dd1ff
phase: P2
work: WK-1178
corrected_by: []
relates: [SL-1259, SL-1409, PL-1371, RL-921, RL-882, RL-1379, RL-1263, LG-1405]
```

The remedy for FD-1411 (HIGH): `POST /api/v1/score` misses NFR-489 at every rate measured on `main` and runs away from 100 rps. Task 0 attributes every per-request millisecond and the ~200–300 ms in-handler stalls on `main` (per-phase timers, pool events, a slot hit/miss counter, `gc.callbacks`, asyncio slow-callback logging), and the decision-maker rules the fix from that record (DP-1 to DP-4): fewer pool checkouts and statements per request, the per-request `last_used_at` write, pool configuration, the stall's cause, and what "per replica" means. Reading at planning time shows the bundle slot already hits on the served path; the 78 ms `_fetch_bundle` figure is the harness's forced-miss path. A timing-free CI guard bounds statements and checkouts per warm request, red first. Acceptance is NFR-489's own predicate at 25, 50, 100 and 200 rps, three runs per rate, alone on the box, per-run times and load recorded; the component half stays PASS. The reading is measured, diagnostic on the shared VM (G4); the NFR-489 verdict is carried per G4 and on the exit tree stays `SL-1259`'s. The exit demo's `/score` call on the G2 path is DP-6 (recommended: this slice measures a default-live arm; the scripted `WF-699` step belongs to `PL-1371` §3.8 item 7). An unreachable budget goes to the maintainer as DP-5, never a silent re-baseline. Leaf plan PL-1454 (`draft`). **Activation needs:** lane B, dispatched after the FD-1356 fix (`SL-1409`) merges, ahead of the other WK-1178 items under `PL-1371`'s G2 priority (the maintainer (by delegation), 2026-10-04 19:18:54 BST); FD-1411 minted (met, `47d770e8`); an exclusive measurement window (`RL-1263`); Tasks 1 to 6 only after the DP-1 to DP-4 and DP-6 ruling merges and the lead's go. *(Filed 2026-10-04 under working ids 9727 (this row) and 9728 (the plan), reserved by the lead.)*

(Activated 2026-10-11, Task 0 only, on the dispatch GO "2026-10-10 21:38:39 BST — DISPATCH GO: SL-1455 (Task 0; FD-1411's NFR-489 HTTP remedy) and WK-674 S3 (PL-1583); OP-1455-M1/M2/M3; the register :293 record" item 1 in `to-lead.md`; `PL-1454` set `active` in the slice branch's first commit; ledger LG-1760 (minted 2026-10-17 from working id 9932). Tasks 1–6 wait on the DP-1 to DP-4 ruling from Task 0's record.)
*(Dated line, 2026-10-11, status only; the row above is not edited.)* FD-1411's remedy is Phase 2 exit scope, not carried to Phase 3: the maintainer's (by delegation) entry "2026-10-10 21:29:10 BST — USER DECISION: R2 = (A). Roadmap §12 row 2 (P2's exit criterion) STANDS as written; re-test at the Fri 16 Oct checkpoint", item 2, and "2026-10-10 21:38:39 BST — DISPATCH GO: SL-1455 (Task 0; FD-1411's NFR-489 HTTP remedy) and WK-674 S3 (PL-1583); OP-1455-M1/M2/M3; the register :293 record", item 7, which strikes "carried to Phase 3 with SL-1455" on the register row. Dispatched for Task 0 only (attribution, no fix); Tasks 1 to 6 wait on DP-1 to DP-4, ruled from Task 0's record. DP-3 ("per replica") is ruled in P2 from Task 0's record, superseding the 8 Oct DP B (c) parking for DP-3 only. SL-1455's bar is Acceptance 2, as the FD-1411 remedy proof; the P2 exit's NFR-489 verdict is SL-1259's (`to-lead.md` "2026-10-11 11:02:35 BST — DP-S5-a RULED (a) …", item 1; this corrects the 21:38:39 OP-1455-M1 wording above).*

#### SL-1462 — WK-1178 fix slice — Option A A-1: FD-1456 in full, the Peril Structure approval path and the compile resolver's peril branch

```yaml
id: SL-1462
family: slice
title: WK-1178 fix slice — Option A A-1, FD-1456 in full, the Peril Structure approval path and the compile resolver's peril branch
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 137bc817ef1fb40ea57e9053e0ad40b73bdff3a8
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-1263, PL-1371, CR-1212]
```

FD-1456's fix (HIGH, a G2 blocker before the P2 exit demo, by the maintainer's entry "2026-10-05 16:43:31 BST — THE MAINTAINER'S DECISION (asked live): G2 takes OPTION A, WF-699's literal Peril Structure path is BUILT IN P2; and the FD 9605 approval, now on the record", item 2). `_carry_to_the_artifact` gains the Peril Structure call and `perils.py` gains `apply_approval_decision`, the only writer of `approved`, inside the approval guard's decision block: approval moves `review → approved`, a non-approval returns the structure to `reconciled`. The compile resolver gains a `peril_structure` branch, so `compile_bundle`'s existing maturity loop refuses a pin that is not approved (the positive test FD-1456's Disposition asks for), and the stale "has no backend table yet (Phase 2)" message goes. PL-1429's Acceptance 7, FD-1456's tripwire, is flipped in the commit that adds the branch. Open for the decision-maker: per-peril model approvals enforced at approval (DP-1, `06` FR-363), supersession of an earlier approved version (DP-2), and a named interim refusal for a Peril Structure `model_call` until A-3 (DP-3). Leaf plan PL-1461 (`draft`). **Activation needs:** FD-1456 minted at HIGH; PL-1429's slice (the FD-1421 fix) and PL-1471's slice (the FR-240 family fix) merged, as the maintainer orders the chain; DP-1 to DP-3 ruled; the lead's go in an activation PR, with `RL 9620`'s same-Work conditions written for every WK-1178 slice beside it. First of the serial chain A-1 → A-2 → A-3 → A-4. *(Filed 2026-10-05 under working ids 9600 (this row) and 9599 (the plan), reserved by the lead; minted 2026-10-06 as SL-1462 and PL-1461.)* *(Dated note, 2026-10-05, pre-mint: DP-1 (a), DP-2 (a) and DP-3 (b) were accepted by the maintainer (by delegation) at the plan's recommendations in the channel entry headed `2026-10-05 17:02:50 BST`, with no decision-maker; the component check is corrected to `ModelStatus.APPROVED` (17:08:35 BST). The `06` §4.2 note's dated amendment is drafted by a decision-maker and adopted in A-1's ruling (17:14:54 BST item 6).)*

(Activated 2026-10-10 as WK-1178 Option A, A-1, on the dispatch GO "2026-10-10 05:19:53 BST — DISPATCH GOs at main 84ff9f0b: A-1 (PL-1461/SL-1462) GO NOW on gate-1 …" with its conditions a–d; `PL-1461` set `active` in the slice PR's first commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1581, minted 2026-10-10 from working id 9442 in the SL-1462 merge-turn commit.)

#### SL-1463 — WK-1178 fix slice — Option A A-2: FD-1458, a GLM scores through `model_call`

```yaml
id: SL-1463
family: slice
title: WK-1178 fix slice — Option A A-2, FD-1458, a GLM scores through model_call
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 137bc817ef1fb40ea57e9053e0ad40b73bdff3a8
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-1263, PL-1371, CR-1212]
```

FD-1458's fix (HIGH, a G2 blocker before the P2 exit demo, the same entry, item 2). `03` FR-222's `exact` mode and `02` FR-193 say any persisted Model scores, but `_model_call_handler` refuses a GLM (`runtime.py:568-579`) because the Bundle does not carry the Factor, Banding and Grouping versions `predict_glm` needs. Compile carries them into `Bundle.resolved_payloads` (DP-1), and the runtime rebuilds them and calls `predict_glm` on the quote's row, with the offset the spec declares (DP-3). A golden test holds the `model_call` value equal to `predict_glm` on the same row. The two tests that pin the refusal (`test_rating_runtime.py:377`, `test_rating_score.py:429`) are flipped deliberately, on the maintainer's approval, and FR-255's `MODEL_CALL_FAILED` keeps a test through another real failure. NFR-489's p99 is measured for a GLM `model_call`. Open for the decision-maker: how the GLM's inputs travel in the Bundle (DP-1), what `feature_map` names for a GLM (DP-2), a model-offset GLM (DP-3), and the provisional money rounding of a `model_call` output (DP-4). Leaf plan PL-1464 (`draft`, its own PR). **Activation needs:** FD-1458 minted at HIGH; PL-1471's slice merged (its `ResolvedArtifact.factors` and `model`-branch Factors are reused); A-1 (SL-1462) merged, as the maintainer orders the chain; DP-1 to DP-4 ruled; the lead's go in an activation PR. *(Filed 2026-10-05 under working ids 9598 (this row) and 9597 (the plan), reserved by the lead; minted 2026-10-06 as SL-1463 and PL-1464.)* *(Dated note, 2026-10-05, pre-mint: DP-1 (a), DP-2 (b) and DP-3 (a) ruled at 17:03:45 BST; DP-4 ruled at 17:02:50 and corrected to option (B) at 17:12:40 BST: a `model_call`'s value is always an exact Decimal, `RatingModelCallStep` gains a type-only `result_type` (`decimal` by default), and only the `output` step rounds. The slice now carries that `model-schema` field and the regenerated contracts. DP-5 (ii) is ruled (a) at 17:14:54 BST: the backend algorithm save refuses a non-Factor `feature_map` with a new `03` code.)*

(Activated 2026-10-10 as WK-1178 Option A, A-2, on the dispatch GO "2026-10-10 08:06:08 BST — DISPATCH GO: A-2 (PL-1464 / SL-1463 @98bdb7c1) …" with its conditions 1–5; `PL-1464` set `active` in the slice branch's activation commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1587, minted 2026-10-10 from working id 9449 in the SL-1463 merge-turn commit.)

#### SL-1466 — WK-1178 slice — Option A, A-3: Peril Structure scoring

```yaml
id: SL-1466
family: slice
title: WK-1178 slice — Option A, A-3, Peril Structure scoring (compile resolves and maturity-checks the component models; the runtime assembles the risk premium)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-05
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 137bc817ef1fb40ea57e9053e0ad40b73bdff3a8
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, CR-1212, RL-1263]
```

The third of Option A's four serial slices (the maintainer, "2026-10-05 16:43:31 BST — THE MAINTAINER'S DECISION (asked live): G2 takes OPTION A, WF-699's literal Peril Structure path is BUILT IN P2; and the FD 9605 approval, now on the record", item 1). A `model_call` step naming a Peril Structure compiles and scores: `compile_bundle` resolves each component model of the pinned structure, refuses one below `approved` with `PIN_NOT_APPROVED` (FR-20, FR-240) and embeds its payload, so the Bundle stays self-contained (NFR-491); the handler predicts each component and calls `assemble_risk_premium` (FR-188, FR-189), replacing today's custom-node failure on `payload["fit_result"]`. Six decision points for a ruling (the outputs rule and FR-249, `separate_model`, PL-1471's peril gap, WF-699 C4's reachability, the component unit, a recorded latency). Leaf plan PL-1465. It follows PL-1429, PL-1471, A-1 (SL-1462) and A-2 (SL-1463); it serialises with PL-1572 and PL-1629 on `compile_bundle`; A-4 (the exit-demo scope) follows it.

(Activated 2026-10-10 as WK-1178 Option A, A-3, on the dispatch GO "2026-10-10 10:15:41 BST — DISPATCH GO: A-3 (PL-1465 / SL-1466), EFFECTIVE when SL-1340 merges; OP-A3-M1 = (a), inlined; a hard condition on runtime.py's \"take A-3's side whole\"" with its conditions; `PL-1465` set `active` in the slice branch's activation commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1592, minted 2026-10-10 from working id 9455 in the SL-1466 merge-turn commit.)

#### WK-1178 fix slice — NFR-498 Audit Events on rate table version and rating algorithm writes

```yaml
id: SL-1517
family: slice
title: WK-1178 fix slice — NFR-498 Audit Events on rate table version and rating algorithm writes
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-08            # original date 2026-10-05, set at the draft; minted 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 5fe56b87e55b0a29399f96f0af2e7c2e2ef9b72a
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-1263, CR-1212, SL-1391, PL-1516, FD-1513, RL-1514, RL-1515]
```

The FD-1513 fix (MEDIUM; owner WK-1178), on the maintainer's (by delegation) entry "2026-10-05 17:45:06 BST — FD 9529 (NFR-498, #1201 @be1fba43): MEDIUM and carry-forward to WK-1178 accepted, with a P2 landing bound; CR-1212 correcting RL yes; A-2 does not absorb". `seed_from_model`, `import_confirmed` and `bulk_operation` (`backend/src/app/platform/rate_tables.py:96`, `:419`, `:796`, all persisting through `_persist_new_version`, `:670`) and `create_algorithm` (`platform/rating_algorithms.py:94`) each emit one Audit Event with before and after state, in the write's transaction (`03` NFR-498, `06` FR-368 and R2). Each class is red first, with `before` and `after` asserted by value. The sub-graph create and version paths (`api/sub_graphs.py`) are read first and ruled in or out with a reason (DP-5). **BOUND: merged before the P2 code freeze, Wed 4 Nov 2026** (item 1 of that entry; the P2 phase closure record lists it). Leaf plan PL-1516 (`draft`). **Activation needs:** FD-1513 minted; RL-1514 (corrects `CR-1212`) minted; ~~DP-1 to DP-5 ruled by an `RL-`, with T-1's `03` text if DP-4 is (a);~~ RL-1515 minted: it rules DP-1 to DP-5 and carries T-1's `03` text (PL-1516's delta of 2026-10-05, on the maintainer's (by delegation) entry "2026-10-05 18:04:32 BST — PL 9514 (#1207 @a2d2e050) DPs 1–5 RULED; Task 1's Principal threading accepted"); the emergency slice (SL-1427) merged; serialised against A-2 (PL-1464) on `create_algorithm`, ~~A-2 first unless the lead orders otherwise,~~ A-2 merged first (ruled in that entry), named both ways; the one test shared with S7 (`SL-1391`), `backend/tests/test_diff_cache.py::test_diff_is_computed_on_miss_and_served_from_the_cache_on_hit`, is rebased by whichever of the two merges second; the lead's GO; active by a dated line in a separate activation PR. Filed under working ids 9515 (this row) and 9514 (the plan), reserved by the lead; minted as SL-1517 and PL-1516 in batch B4 (2026-10-08). *(Dated note, 2026-10-11, planner-9813: DP-6 is ruled (a), a fifth action `rate_table_version.edited` for WK-675 S4's `manual_edit_confirmed`, carried by the additive RL-1625 (the maintainer's (by delegation) entry "2026-10-11 11:49:51 BST"). **Activation needs gain:** RL-1625 minted; WK-675 S4 (`SL-1559`) merged first. The write set gains `backend/tests/test_rate_table_diff_portfolio.py`, `test_rating_version_dislocation_gate.py` and `test_rating_algorithms.py` (call-site arguments only). GO right after S4 merges; latest GO Thu 29 Oct; BOUND unchanged. The dated delta PL-1627 carries it.)* *(Activated 2026-10-11 on the lead's GO, the maintainer's (by delegation) entries "2026-10-11 19:23:39 BST — MERGE-ACK #1281 …" and "2026-10-11 19:24:24 BST — #1281 (SL-1559, WK-675 S4) read-back VERIFIED …" ("SL-1517 (DP-6 edit path) may now GO, latest Thu 29 Oct"); every activation need holds at `origin/main` `372fa92a`: FD-1513, RL-1514, RL-1515 and RL-1625 minted, SL-1427 and A-2 (SL-1463) merged, WK-675 S4 (SL-1559) merged (#1281). `PL-1516` set `active` in the slice branch's activation commit; its one ledger is opened under working id 9793.)*

(Closed 2026-10-12 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1646, minted 2026-10-11 from working id 9793 in the SL-1517 mint commit; plans PL-1516 and PL-1627 stay `active`.)


#### SL-1526 — WK-1178 exit-demo slice (a) — the real freMTPL2 rating algorithm in the seed

```yaml
id: SL-1526
family: slice
title: WK-1178 exit-demo slice (a) — the real freMTPL2 rating algorithm in the seed
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-08            # original date 2026-10-05, set at the draft; minted 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 809a3794af6d3a6ba688663b0d9b59f951190680
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, FD-1209, FD-1357, SL-1377, FD-1374, RL-1343, RL-1361]
```

The Exit demo row's first scope item, "the real freMTPL2 rating algorithm in the seed": the seed's Rating Version is priced from the approved freMTPL2 GLM through its seeded rate tables, replacing the `demo-fixture-motor` algorithm (`payable = premium_in * 2`, `examples/fremtpl2/model.py:_demo_algorithm`). One algorithm definition serves the seed and exit-demo slice (b). Every declared output is `money_minor` (no decimal output until the `RL-1343` fix merges). Acceptance includes "every step's reads ⊆ its declared consumes" (FD-1374's interim guard) and the re-run of PL-1520's Spike S1 harness on the algorithm. It discharges FD-1209's algorithm half. PL-1371 §3.8 row 6 and §7; WK-1178 by `PL-1371` DP-1 (a). Leaf plan PL-1525 (working id), `draft`: three decision points are open (how the three continuous factors are rated, the base rate, and how the reads check is instrumented). **Activation needs:** the FD-1357 fix (`SL-1377`) closed, which it is; PL-1525's decision points ruled; PL-1520's Spike S1 filed; the lead's go. *(Cut 2026-10-05 by the planner under `PL-1371` Task 3, on the lead's order, under working id 9626, reserved by the lead.)* *(Dated 2026-10-10, at the D5 mint, on the maintainer's (by delegation) ruling in the `to-lead.md` entry of 2026-10-10 00:20:03 BST: ~~`SL-1575` is an activation need of this slice; it must merge before this slice is activated.~~ — struck 2026-10-10, see the next line.)* *(Dated 2026-10-10 21:36:36 BST, on the lead's entry "2026-10-10 21:36:36 BST — DISPATCH GO: SL-1526 (exit demo (a)) and SL-1529 (FD-1416) …", item 2 and item 3: the 00:20:03 line above is SUPERSEDED. SL-1575 is not on the G2 serial path, because the R6 ruling of 2026-10-10 00:27:18 BST moved D6 to a 20,000-policy sample; it stays an owned, measured WK-1178 target, scheduled after G2. This slice is activated in this PR's first commit. Its merge-ack carries PL-1577's proving run, alone in a slot: the wall time and peak RSS of the 20,000-policy dislocation and attribution, read against DP-2's plan target of at most 60 minutes and 15.5 GiB per run. A miss is a stop to the lead, and fallback (D) is then invoked.)*

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1641`, minted 2026-10-11 from working id 9966.)

#### SL-1527 — WK-1178 exit-demo slice (b) — the scripted `WF-699` journey over HTTP, ending in a served page

```yaml
id: SL-1527
family: slice
title: WK-1178 exit-demo slice (b) — the scripted WF-699 journey over HTTP, ending in a served page
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-08            # original date 2026-10-05, set at the draft; minted 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 809a3794af6d3a6ba688663b0d9b59f951190680
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, FD-1209, FD-1244, FD-1245, FD-1356, FD-1411, FD-1416, SL-1256, SL-1390, SL-1409]
```

The Exit demo row's journey: ONE command runs `WF-699` Phases A to E and its deploy step over HTTP on the freMTPL2 seed, with A1–A2 (seed-from-model) on every rateable factor of the 7-factor GLM, and ends with the frontend serving a 200 page, plus the journey test that cites `WF-699` by id. The form of G2 is the maintainer's ruling, by delegation, recorded as RL-1521 (working id), which mints before this slice's plan. PL-1371 §3.8 row 7 and §7; WK-1178 by `PL-1371` DP-1 (a). Leaf plan PL-1544, `draft`. **Activation needs:** exit-demo slice (a) (SL-1526, working id) merged; WK-673 S3–S6 (`SL-1387`–`SL-1390`) and S7 (`SL-1391`) merged; WK-674 S2 (`SL-1256`) closed, which it is; the FD-1356 fix (`SL-1409`) merged; the FD-1421 fix (PL-1429), the FD-1420 fix (PL-1447) and the FR-240 family fix (PL-1471) merged; FD-1416 fixed; FD-1494 (working id, #1125) minted with an owner for the seed record's pre-flight; FD-1244 and FD-1245 ruled; PL-1544's DP-6 ruled; the lead's go. The journey's `/score` step is the one PL-1454's acceptance covers (FD-1411). *(Cut 2026-10-05 by the planner under `PL-1371` Task 3, on the lead's order, under working id 9625, reserved by the lead.)*

(Activated 2026-10-12 as WK-1178 exit-demo slice (b), on the dispatch GO "2026-10-11 23:18:17 BST" (PL-1544 re-check ACCEPTED; DP-D4 = (a); SL-1527 authors now, its activation and gate wait for the WF-699 D4 T-text and the PL-1544 delta to mint), whose condition is met: `PL-1644` and `RL-1645` merged as #1287 (main `80c77c8e`). `PL-1544` set `active` in this slice branch's activation commit; ledger `LG-1647`, minted 2026-10-12 from working id 9796.)

(Closed 2026-10-12 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge; ledger `LG-1647` `closed`. `PL-1544`, `PL-1577` and `PL-1644` stay `active`: a plan's lifecycle has no `closed` (draft, active, superseded, retired), and none is superseded or retired. **The slice closes without meeting G2:** the exit-demo journey runs `WF-699` A to E and its deploy step over HTTP to a served page, but D7's attribution cannot decompose the change (attribution omits sub-graph mounts, `analysis.py:742`, `:1001-1006`), so D7 prints `SKIPPED D7 decomposition — FD-1660` and G2 is NOT met until the WK-673 fix slice (working SL 9850, PL 9807) lands. The two-group code is kept at `salv-sl1527-d7-2group` (`e14a81e5`).)

#### SL-1529 — WK-1178 fix slice — FD-1416: one ApprovalRequest shape, generated and typed on every approval route

```yaml
id: SL-1529
family: slice
title: WK-1178 fix slice — FD-1416, one ApprovalRequest shape, generated and typed on every approval route
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-08            # original date 2026-10-05, set at the draft; minted 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: cdaaa57345cb765f96034ce1ec2733c338f1c3cd
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1416, FD-1335, SL-1409, PL-1408, SL-1367, PL-1371]
```

`FD-1416`'s fix (MEDIUM, deadline before the P2 exit demo): the `model-schema` `ApprovalRequest` becomes the one definition. A decision-maker rules each disagreeing field first, the decision enum first, which lifts `FD-1416`'s HOLD. The four `to_dict` routes (`GET …/{request_id}`, `POST /approval-requests`, `…/decide`, `…/withdraw`) return it as a typed 2xx, published by `$ref`, and leave `FD-1335` Part B's open-object list. The hand-authored `approval-request.schema.json` is retired ("generated wins"), and `06` §4.3's example is amended verbatim from the ruling. A guard fails when an authored-only `ONE_SIDED_SLUGS` slug has an uncompared `model-schema` class, proven on broken input. Leaf plan PL-1528 (working id). It follows `SL-1409` (`approvals.py`; merged at `cdaaa573`); it serialises with PL-1429 (`GENERATED_SHAPES`), and PL-1544's journey (its activation need 13) waits for it.

#### SL-1541 — WK-1178 slice — compile refuses a `model_call` whose `feature_map` misses the pinned model's required inputs

```yaml
id: SL-1541
family: slice
title: WK-1178 slice — compile refuses a model_call whose feature_map misses the pinned model's required inputs, per component for a Peril Structure (FR-240)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-09            # original date 2026-10-05, set at the draft; minted 2026-10-09
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: ecbd1954d90b1faf0bd197174d720d90ad8f6c6d
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, RL-1263]
```

The maintainer's (by delegation) decision "2026-10-05 18:51:33 BST — Save-time completeness: DECIDED NOW as (b), completeness at COMPILE" (`channel/to-lead.md`), ruled as RL-1523. `compile_bundle` refuses a `model_call` step whose `feature_map` does not cover the pinned model's required Factors, or its `feature_order` when it has none, and for a `peril_structure_ref` step each component model's, with `MODEL_CALL_FEATURE_MAP_INVALID` (A-2's code, reused) naming the step and the missing features; the offset column is not a required input. Today such a version compiles and fails on every quote as `MODEL_CALL_FAILED`. Leaf plan PL-1540. It follows A-2 (SL-1463) and A-3 (SL-1466), and precedes A-4 (SL-1543); it serialises with PL 9578, PL-1572, PL-1629 and PL-1452 on `compile_bundle`.

(Activated 2026-10-10 as WK-1178's compile-completeness slice (A-4's need 4a), on the dispatch GO "2026-10-10 21:41:05 BST — RL-1445 CAP: AMENDED by dated line (counting unit = gate or measurement, with guard rails); GO SL-1541 (WS-1 (a)); OP-1503-1 (a); SL-1575 noted" item 2 in `to-lead.md`; `PL-1540` set `active` in the slice branch's first commit; ledger LG-1608 (working id 9975).)

(Closed 2026-10-11 on the slice's own full gate and the closing acts in the slice PR; ledger LG-1608 `closed`; the merge and the auditor's re-check are the lead's.)


#### SL-1543 — WK-1178 A-4 — the exit demo walks `WF-699`'s Peril Structure path

```yaml
id: SL-1543
family: slice
title: WK-1178 A-4 — the exit demo walks WF-699's Peril Structure path (a severity GLM, the AD Peril Structure reconciled and approved, B4's model_call, the C1 pin)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-09            # original date 2026-10-05, set at the draft; minted 2026-10-09
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 137bc817ef1fb40ea57e9053e0ad40b73bdff3a8
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, PL-1542, FD-1209, FD-1374, RL-1263, RL-1343]
```

Option A's fourth build slice (the maintainer's entry "2026-10-05 16:43:31 BST — THE MAINTAINER'S DECISION (asked live): G2 takes OPTION A, WF-699's literal Peril Structure path is BUILT IN P2; and the FD 9605 approval, now on the record", item 1). The freMTPL2 seed fits a severity GLM (`02` FR-111), and builds, reconciles (FR-190) and approves through the workflow the AD Peril Structure (FR-188, FR-191). Exit-demo slice (a)'s algorithm gains `WF-699` B4's `model_call` on the structure (`03` FR-222), combined with the seeded tables as the double-count ruling decides. Slice (b)'s journey pins the structure at C1 (FR-237) and no longer prints B4 or C1′ as `SKIPPED`. When it merges, G2's `WF-699` literal path is complete. It is its own slice, not an edit to PL-1525 or PL-1544, so those two keep no plan dependency on the A chain. Leaf plan PL-1542, `draft`: the double count (DP-A4-1), where the structure is made (DP-A4-2) and its large-loss treatment and severity factors (DP-A4-3) are open. **Activation needs:** DP-A4-1 ruled by the maintainer (by delegation) (item 4: "ruled BEFORE A-4's plan activates"); A-1 (SL-1462), A-2 (SL-1463) and A-3 (SL-1466) merged, all working ids; exit-demo slices (a) (SL-1526) and (b) (SL-1527) merged, also working ids; DP-A4-2 and DP-A4-3 ruled; the lead's go. *(Cut 2026-10-05 by the planner on the lead's order (prep wave, section AM), under working id 9594, reserved by the lead.)*

*Dated 2026-10-12 by the planner, on the maintainer's (by delegation) entry "2026-10-12 05:39:20 BST", (i): a new activation need for this slice's severity steps — **SL-1675 (PL-1674) merged first**, which excludes weight-0 rows from the fit and every diagnostic so the severity GLM fits the full book. Until then this slice runs only its non-severity Task 0 steps, and G2 slips by SL-1675. This row's status and other fields are unchanged.*

(Activated 2026-10-12 as WK-1178 Option A, A-4, on the lead's from-lead entry "2026-10-12 05:31:21 BST" (GO SL-1543; readiness found activation needs 1-7 MET at `604ea084`). `PL-1542` set `active` in this slice branch's activation commit; ledger working id 9879, reserved by the lead. **G2 is not met when this slice merges:** the maintainer's (by delegation) entry in `to-lead.md` "2026-10-12 03:54:25 BST" holds G2 open until WK-673's SL 9850 (the D7 decomposition) merges, so PL-1542 Goal's sentence "When this slice merges, G2 is met" is stale.)

*(Dated line, 2026-10-14, the lead: the PL-1542 dated delta PL-1705 records the maintainer's (by delegation) rulings of "2026-10-14 09:45:05 BST" (B) and (C) — the `claim_severity` response and SL-1702 merging before this slice on G2 — and the P3/P5 premise changes; PL-1542's frozen body is unchanged.)*

*(Closed 2026-10-18 as a Slice, closing acts in the slice PR, on the lead's merge; ledger LG-1788 `closed`, minted 2026-10-18 from working id 9879, with PL-1787 (working id 8055) and OQ-1789 (working id 8110). SOLO gate-1 at `5a5cb2e7` (END 2026-10-18T00:12:18Z, accepted at to-lead "2026-10-18 01:13:14 BST"); the audit is CONFIRMED (to-lead "2026-10-18 01:21:11 BST"), findings A1 to A7 answered in LG-1788. The demo budget is OQ-1789, interim (a), owned by the WK-674 NFR sweep. MERGE-ACK: not yet given.)*

#### SL-1536 — WK-1178 fix slice — FD-1374: a rating step reads only the names it declares (FR-246 enforced)

```yaml
id: SL-1536
family: slice
title: WK-1178 fix slice — FD-1374, a rating step reads only the names it declares (FR-246 enforced)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-08
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 60e9254c22972c03fb11f10fcce8dae4f1c00dd9
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1374, PL-1371]
```

`FD-1374`'s fix (MEDIUM, a silent mispricing path), split out of the F35 plan and kept in P2 by the maintainer's entry "2026-10-08 13:00:11 BST — FD-1374 (silent mispricing) STAYS IN P2: DP-F35-1 split out as a P2 WK-1178 slice; F35's performance remainder carries; and fewer, consolidated status messages". FR-246 enforced at save and compile on every evaluating field (`as_at` included), `consumes` mandatory, an undeclared read refused with `RATING_STEP_UNDECLARED_READ` (422), compiled bundles grandfathered at reload; `03`'s FR-246 row and corrected §4.1 example applied verbatim from the ruling; the four under-declaring fixtures fixed. Its row and tasks are PL-1535 (the single-row WK-1178 Work plan), which quotes PL-1520 Task 1A as ruled by RL-1519. Money and contract group, never on the cut ladder. **Activation needs:** RL-1519 and PL-1520 minted (done, batch B4); the `compile.py` serial set free, a ready G2 compile-set slice taking it first; the maintainer's GO under L1 (a'). *(Cut 2026-10-08 by the planner under working id 9469, reserved by the lead; minted 2026-10-09 as SL-1536, in the docs batch D1.)*

(Activated 2026-10-10 as WK-1178's FD-1374 slice, on the dispatch GO "2026-10-10 14:37:13 BST — DISPATCH GO: the FD-1374 slice (PL-1535 / SL-1536) …" with DP-FD1374-M1 (a) and its hash condition; `PL-1535` was `active` from the slice branch's activation commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1594, minted 2026-10-10 from working id 9441 in the SL-1536 mint commit (first minted as LG 1593, re-minted because RL-1593 took the id).)

#### SL-1566 — WK-1178 fix slice — batch scoring serialises every declared output type and never aborts on one row

```yaml
id: SL-1566
family: slice
title: WK-1178 fix slice — batch scoring serialises every declared output type and never aborts on one row
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 5fe56b87e55b0a29399f96f0af2e7c2e2ef9b72a
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1333, RL-1343, RL-923, RL-1263]
```

The FD-1561 fix (MEDIUM, LATENT; owner WK-1178), on the maintainer's (by delegation) entry "2026-10-05 17:58:45 BST — FD 9513 (#1204 @0303d0bf): your decision ACCEPTED (MEDIUM, LATENT, WK-1178, its own fix slice after SL 9561); the row escape is the first red". Two reds, in order. **(1) The row escape first:** `_score_batch_row` (`score.py:1081`) runs `_ladder_json` (`:1122`) and `_outputs_json` (`:1123`) after its `try` (`:1096-1103`), so anything they raise ends the whole batch run and the Job (FR-255). Any exception there becomes that row's `"error"` row and the run continues; this does not wait for the type DP. **(2) The four declared types:** `_coerce_output_value` refuses `int`, `count`, `relativity` and `percentage` (`:947`, `:964-965`), which `/score` serves (FR-254). Their JSON form is DP-1, **ruled (b)** by the maintainer (by delegation), 2026-10-05 18:10:57 BST: `int`/`count` a JSON integer on both paths, with a non-integral value made that row's error, and `relativity`/`percentage` the `decimal` string form. DP-2 is **ruled (ii)**: the `/score` half belongs to the `RL-1343` slice, SL-1569 / PL-1568, which must cover a whole-valued `decimal` (a JSON integer on `/score` today) as well as a fractional one, and which serialises with this slice on `_coerce_output_value`. DP-3 is **ruled**: the error code is the exception class name. An `RL-` owes T1 (the `03:692` row) and T2 (FR-214's dated clause). Leaf plan PL-1565 (`draft`). **Activation needs:** FD-1561 minted; SL-1427 (the emergency slice) merged; the `RL-` carrying T1/T2 minted; Task 1 is dispatchable before the rest, but still after SL-1427; the maintainer's GO; active by a dated line in a separate activation PR. *(Filed 2026-10-05 under working ids 9511 (this row) and 9509 (the plan), reserved by the lead.)*

(Activated 2026-10-11 as WK-1178's batch-serialisation slice, on the maintainer's (by delegation) GO, `to-lead.md` "2026-10-11 11:45:03 BST — WK-1178 tail: GO SL-1566; SL-1563 write-set (a) YES; SL-1517 fold YES, DP-6 → the decision-maker; ONE delta PL 9813; SL-1569 last", and the lead's activation record, `from-lead-2026-10-09.md` "2026-10-11 11:45:36 BST — Lead: DISPATCH SL-1566 (PL-1565, WK-1178, FD-1561) — activation record; GO per the maintainer's "2026-10-11 11:4x BST — WK-1178 tail …" item 1"; `PL-1565` set `active` in this slice branch's activation commit (after its authoring commits, which were pushed before the GO arrived); ledger LG-1643.)

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1643, minted 2026-10-11 from working id 9816 in the SL-1566 mint commit.)

#### SL-1569 — WK-1178 fix slice — a declared decimal output is served as an exact JSON string on every scoring path

```yaml
id: SL-1569
family: slice
title: WK-1178 fix slice — a declared decimal output is served as an exact JSON string on every scoring path
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10  # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fb178c360f6fd5b2fdb7ae60eea924811a65492f
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-1343, FD-1333, RL-1329, RL-1365, SL-1367]
```

`RL-1343`'s discharge (`OQ-1334` decided (a); `FD-1333`), on the maintainer's (by delegation) entry "2026-10-05 18:10:57 BST — PL 9509 (#1210 @dc4f9c50) DPs RULED: DP-1 (b), DP-2 (ii), DP-3 the class name; the RL-1343 leaf plan is reserved NOW", and on `RL-1567`'s two rulings (the entries of 18:20:06 and 18:20:40 BST): a declared `int`/`count` output is a JSON integer on `/score` and `/score/compare` when integral by exact equality (`3.0` → `3`), and a non-integral value (`2.9999999999`) refuses the quote with 422 `RATING_TYPE_MISMATCH`, added to `_PER_QUOTE_CODES`, with `RL-1567`'s T3 note on `03:929`; batch codes that fault `RATING_TYPE_MISMATCH` too once this slice merges (DP-4 ruled (a), entry of 18:27:10 BST), re-expecting SL-1566's class-name reds. `_build_outputs` (`score.py:729-758`) serves every declared `decimal`, `relativity` and `percentage` output as the engine's exact `string()` read, rounded once with its output step's `RoundSpec` and written positionally with exactly `dp` digits, on `/score`, both results of `/score/compare`, batch `outputs_json` and the sampled trace summary. **Both forms are red first:** a whole-valued `decimal`, a JSON integer on `/score` today (27 → `"27.00"` at dp 2), which `RL-1343` rule 4's float refusal cannot catch, and a fractional one, a float today (19.8 → `"19.80"`). `ScoringResult` refuses a float anywhere in `outputs`; batch checks the producer's string and converts nothing; the hand-authored and generated contracts admit no non-integer number there, held by a new guard; `NFR-502` is re-measured by `RL-1365`'s method in a solo window; a breaking wire change, so the frontend half of the gate runs. Leaf plan PL-1568 (`draft`): DP-1 and DP-4 are ruled by `RL-1567` and the maintainer's entries of 18:20 and 18:27 BST; DP-3 is ruled `SL-1367` first (entry of 18:25:42 BST); no decision point is open. **Activation needs:** SL-1427 merged; serialised with SL-1566 on `_coerce_output_value` (either order; planned for SL-1566 first); `RL-1567` (T2, T3) minted; `SL-1367` merged; the maintainer's GO and a solo window; active by a dated line in a separate activation PR. *(Filed 2026-10-05 under working ids 9500 (this row) and 9499 (the plan), reserved by the lead.)*

(Activated 2026-10-23 as WK-1178's decimal-output slice, on the maintainer's (by delegation) GO, `to-lead.md` "2026-10-23 10:15:22 BST — Maintainer: SL-1569 GO (D1 = (b)); the 1(e) docs-only gate covers the lead.md amendment riding the RS docs PR; seats 7/9 noted" (Lean P2 L1: `PL-1568` and this row are set `active` in the slice's PR, no activation PR); ledger LG-1896. D1 = (b): Acceptance 19's limb 3 is a local structural merge check, limbs 1–2 local DIAGNOSTIC readings only, and the NFR-502 timing verdict is carried to nfr-bench-1, base `4e399fd0`, owner WK-1178.)

#### SL-1575 — WK-1178 fix slice — FD-1573: dislocation_frame's memory and time at book scale

```yaml
id: SL-1575
family: slice
title: WK-1178 fix slice — FD-1573, dislocation_frame's memory and time at book scale (a profiling spike first, then the measured fix)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-10-10            # original date 2026-10-10, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 61e2a8d9d06087cadd3760e9668b3caff881b85c
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1371, SL-1387, SL-1388, SL-1526]
```

*Disclosure: cut under working id 9448; minted as SL-1575 on 2026-10-10, in the D5 batch mint PR.*

The FD-1573 remedy, proposed on the maintainer's entry "2026-10-10 00:08:17 BST — USER: go ahead. FD 9446 on the measured curve, a remedy-slice proposal, and the Friday re-baseline (after S3's merge, in W3)" [FD 9446 is minted as FD-1573], item 2: owner the lead, placed before `SL-1526` in the exit-demo chain. `WF-699` D6's dislocation run goes through `dislocation_frame` (WK-673 S4's handler), which scores the book twice and retains every policy's validated ladder from both passes; peak RSS was logged linear at about 31 KiB per policy (`50-sb-200k`, `60-sb-400k`, tree `f59b546e`), so about 20.3 GiB is derived for the 678,013-policy book. Task 0 is a 1-hour profiling spike at 20,000 and 200,000 policies, using the standard library only, with a decision rule stated in advance. Only if it confirms retention (H1) does Task 1 make `_score_pass` keep rung values instead of `LadderRung` objects, with the frame unchanged value for value. Task 2 is the after-measurement. Single-row Work plan PL-1574, `draft`. It is not in the `compile.py` serial set; its serial set is `analysis.py`, after S3 (`SL-1387`). **Activation needs:** FD-1573 minted HIGH; PL-1574's DP-1 to DP-3 ruled; `SL-1387` merged; the lead's go. *(Cut 2026-10-10 by the planner (planner-remedy) under working id 9448, reserved by the lead.)*

(Activated 2026-10-18 on the maintainer's GO, to-lead "2026-10-18 22:50:32 BST — Maintainer: the duplicate-mint anomaly ruled; GO SL-1259, SL-1770, SL-1738, SL-1575 (with conditions)"; dispatched by the lead, transcript 34b896f2.)

(Closed 2026-10-19 as a Slice by the mint step's closing acts (LG-1826 minted from working id 8125), on the pre-PR slice audit of LG-1826 ("## Audit", auditor seat, 2026-10-19; range `origin/main...sl-1575-wk1178-dislocation-memory`), proposed CLEAN and carried to the mint on the maintainer's entry (to-lead "2026-10-19 11:27:29 BST", gate GREEN at `2bd1c685`). Acceptance 5 limb (B), the full 678,013-policy book, is deferred with owner SL-1575's Work, before the P2 close, on the dedicated host (LG-1826 "## Audit", row 5). MERGE-ACK: not yet given.)

#### SL-1600 — WK-1178 fix slice — FD-1589 row 8, remedy (c), slice A: an input-free marker for authored model-schema validator messages

```yaml
id: SL-1600
family: slice
title: WK-1178 fix slice — FD-1589 row 8, remedy (c), slice A — an input-free marker for model-schema validator messages, the request-reachable ones adopted or rewritten input-free, allow-listed by pricing_core.safe_error (B1 and B2 in P3)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10            # original date 2026-10-10, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fe0b0627590307259ec6d56be7f73115cf245092
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1589, PL-1535, SL-1536, SL-1557, SL-1559]
```

FD-1589 row 8's remedy (c), on the lead's entries "2026-10-10 15:37:31 BST — RULING: DP-M2 WITHDRAWN (my 14:37:13). FD-1589 row 8 (errors.py:490) is NOT changed in the FD-1374 slice; remedy (c) in its own slice, owner WK-1178, before the exit demo. Neither (a) nor (b)", item 2, and "2026-10-10 15:52:31 BST — RULINGS on PL 9955 / SL 9956 …" (DP-1 (a), DP-2 (c), DP-3 (a), DP-4 (a), DP-5 (b), DP-6 (a), DP-7 (a)), and "2026-10-10 16:07:46 BST — RULINGS on PL 9955 re-sized (@688d639e, ≈4.8 lane-days): DP-9 = A in P2, B1/B2 to P3; DP-8 (b) with an identifier-pattern constraint; DP-5 extension YES". `InputFreeError`, a `ValueError` subclass in `model_schema/input_free.py`, whose every raise site is a literal or a constant-only f-string, held so by an AST guard that also fails when any request-reachable model-schema raise path would render the fixed text in a 422. **Scope: slice A only** (dated 2026-10-10, on the 16:07:46 ruling): the 96 input-free `raise ValueError` sites adopt it unchanged, and the 15 closed-vocabulary and 54 request-reachable interpolating ones are rewritten to input-free text that names the field and the rule, never the submitted value. A message may name an identifier of the submitted artifact's own structure only when it matches the schema's pattern, which the marker's constructor checks (DP-8 (b)). B1 (41 handler-built messages and the 5 graph signals) and B2 (47 system-produced messages) moved to P3 by the 16:07:46 ruling; the guard's exact-count `_RESIDUAL` lists them until P3 shrinks it, and PL-1599's Appendix A keeps their sites. One `pricing_core.safe_error` allow-list, read by `_validation_detail` and the request-validation 422 (`backend/src/app/errors.py` `_handle_validation_error`); the request-common pydantic error types get fixed authored texts (DP-5's extension, 10 types); anything else it does not keep renders "The value is not valid (<TYPE>)."; one dated paragraph in `00` §5.3. Re-sized for the 16:07:46 additions at ≈3.0 lane-days (≈2.5 as ruled, plus ≈0.5 for DP-8 (b) and DP-5's extension). Starting tests: `origin/draft/fd1589-row8-tests` @`cfe8e15f`. Single-row Work plan PL-1599, `draft`. Not in the `compile.py` serial set; touches no `pricing_core/rating/**` file; contends with `SL-1557` and `SL-1559` only where a validator in `model_schema/rating.py` is changed by both. **Scheduling:** after the FD-1374 slice (`SL-1536`) merges; off the G2 critical path; before the 4 Nov freeze. **Activation needs:** `SL-1536` merged; PL-1599's DP-1 to DP-9 ruled (done); PL-1599 and this row minted; the dispatch record's function-level check against every open model-schema slice; the lead's GO. *(Cut 2026-10-10 by the planner (planner-remedy-c) under working id 9956, reserved by the lead; amended the same day, before any merge, by the planner (planner-remedy-c2) to the 15:52:31 rulings, and again by the planner (planner-remedy-c3) to the 16:07:46 rulings: scope amended to slice A.)*

(Activated 2026-10-10 as WK-1178's FD-1589 row 8 remedy (c) slice A, on the dispatch GO "2026-10-10 21:05:35 BST — DISPATCH GO: SL-1600 (PL-1599 slice A, InputFreeError, ≈3.0 lane-days). OP-SL1600-M1 = READY-FIRST merge order, not (c): WK-675 S3/S4 are not held for A"; `PL-1599` set `active` in the slice branch's first activation commit.)

(Closed 2026-10-11 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1609, minted 2026-10-11 from working id 9962 in the SL-1600 mint commit; plan PL-1599 stays `active` for P3's B1 and B2.)

#### SL-1603 — WK-1178 slice — the PreToolUse hook runs by absolute path, so a changed working directory cannot block every Bash call

```yaml
id: SL-1603
family: slice
title: WK-1178 slice — the PreToolUse hook runs by absolute path, so a changed working directory cannot block every Bash call
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10            # original date 2026-10-05, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fe0b0627590307259ec6d56be7f73115cf245092
phase: P2
work: WK-1178
corrected_by: []
relates: [RL-920, RL-1263, RL-1445]
```

`.claude/settings.json:9` registers the retry-cap hook as `python3 scripts/hooks/retry_cap_hook.py hook`, a path relative to the session's working directory. After a `cd` into a subdirectory, `python3` exits 2, the blocking exit for a `PreToolUse` hook, and every later Bash call is refused, `cd` back included. This has locked a session twice (the `to-lead.md` entries headed "2026-09-30 14:54:23 BST — shell restored; one WK-1178 backlog item (the hook path)" and "2026-10-05 15:24:59 BST — … the cd-lock hook fix moves up", item 4). The fix anchors the path on `$CLAUDE_PROJECT_DIR`, with a `git rev-parse --show-toplevel` fallback (DP-1), and accepts that a worktree session runs the root checkout's copy of the script (DP-2). A new test reads the registered command from `settings.json` and runs it from `docs/`, red first on `main`. The hook's decision logic, its `if` filter and its fail-closed behaviour are unchanged. Task 0 measures what the docs leave open: the variable in teammate and subagent hooks, and in worktree sessions. The slice also makes a bare `uv run pytest -q` and the dev-commands gate wrapper take the gate-1 lock only: the skill's gate loop, the repository-root `conftest.py`'s `_SLOT_COUNT` (2 → 1) and `tests/test_root_conftest.py` change in one commit, red first, so a second gate waits rather than taking gate-2 (`RL 9620`, working id); the verify wrapper keeps 2 slots. Until it lands, the skill's 2-slot gate wrapper is a known gap recorded in the plan, and the one-gate rule holds by the lead's dispatch. Leaf plan PL-1602 (`draft`). **Activation needs:** the decision-maker's ruling on DP-1 and DP-2; the lead's go and a dispatch record; no in-flight branch touches its write set at planning time (`809a3794`). *(Filed 2026-10-05 under working ids 9618 (this row) and 9617 (the plan), reserved by the lead.)* *(Pre-mint edit 2026-10-05 15:37:00 BST, on the `to-lead.md` entry headed "2026-10-05 15:33:57 BST — #1162 amended (noted); ROUTING (a) and (b) ACCEPTED; …": the conftest task added (routing (b)); DP-1 and DP-2 accepted as recommended there, so that activation need is met; the slice runs after #1162, which touches the dev-commands skill.)* *(Pre-mint edit 2026-10-05 15:42:01 BST, on the entry headed "2026-10-05 15:37:35 BST — CORRECTION to my 15:33:57 routing (a): REVERSED; …": the skill's gate loop moves into the slice with conftest and the test; #1162 reverted its fold, so the ordering note above no longer applies.)* *(Pre-mint edit 2026-10-05 16:49:10 BST, on the entry headed "2026-10-05 16:47:09 BST — CORRECTION to my 16:46:42 hypothesis: the `if` filter is BEST-EFFORT by design; the absolute path is the fix": the hook's `if` filter is best-effort by documented design (the [hooks reference](https://code.claude.com/docs/en/hooks#bash-if-matching)), so after a `cd` any Bash call Claude Code cannot parse statically runs the hook; the absolute path is the fix; DP-1's `git rev-parse` fallback is required; Task 0's red probe and the live check use a non-parseable command.)* *(Pre-mint edit 2026-10-10 by planner-pl9617, on the entry headed "2026-10-10 16:28:30 BST — RULING: FD 9959 (cd slips, MEDIUM, 14 today / 19 since 3 Oct). Fix the ROOT CAUSE: build PL 9617 (absolute hook path) NOW; the cd guard is NOT built (deferred, conditional)": the build is ordered right after the FD-1374 slice (`SL-1536`) frees gate-1 and before PL-1599's slice A, with three proofs: (i) a seat `cd`s into a worktree subdirectory and a guarded command still runs, (ii) the same on `main` is refused with exit 2, red first, (iii) the hook still refuses what it refused before. The `cd` guard is out of scope; FD-1598 closes when this slice merges with (i) green. Facts re-read at `fe0b0627` (`RL 9620` is `RL-1445`; `settings.json` unchanged; the dev-commands skill's gate-slot lines moved and gained the gate-2 standing rule; `.claude/skills/mint-and-finish/SKILL.md`'s reason clause joins the write set). Two new decision points: DP-3 (shell or exec form) and DP-4 (fail-closed or fail-open). **Activation needs, now:** DP-3 and DP-4 ruled; PL-1602 and SL-1603 minted in D8; `SL-1536` merged and gate-1 free; the re-read at dispatch; the root checkout carries `scripts/hooks/retry_cap_hook.py`; the maintainer's GO under L1 (a'), which also authorises the probe `cd`s in throwaway seats. Size about 0.5 lane-day; no serial set.)*

(Activated 2026-10-10 as WK-1178's hook-path slice, on the dispatch GO "2026-10-10 16:40:33 BST — DISPATCH GO: PL 9617 / SL 9618 (absolute hook path, @10160a3d, ≈0.5 lane-day), effective at the FD-1374 slice's merge read-back, minted in D8b" (PL-1602 and SL-1603 in the minted ids); `PL-1602` is `active` from the slice branch's first commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1604, plan PL-1602.)

#### SL-1631 — WK-1178 fix slice — a default-live POST /score passes the resolved Rating Version to score_one

```yaml
id: SL-1631
family: slice
title: WK-1178 fix slice — a default-live POST /score passes the resolved Rating Version to score_one
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-11
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: d699a561d6a93f33b74beb9c07023f8e655bb8c7
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1630, PL-1544, PL-1454]
```

The fix slice of to-lead "2026-10-11 11:25:16 BST — DEFAULT-LIVE /score: CONFIRMED by reading (no wait for a run); FD + fix slice NOW; SL-1526's demo script checked before its window", item 3. `score()` resolves the live ref (`backend/src/app/api/score.py:369`) and then passes `ctx` unchanged to `score_one` (`:375`), which refuses a missing ref (`packages/pricing-core/src/pricing_core/rating/score.py:945-952`). Every default-live `/score` is refused on main. The fix passes an immutable copy of `ctx` carrying the resolved ref to `score_one` and to `_maybe_sample_trace`. The sampled-trace re-score (`backend/src/app/worker/trace_handlers.py:79`, `:98`) is the second instance and is in scope (to-lead "2026-10-11 11:29:37 BST — DISPATCH GO: SL 9937 …", item 1). An explicit ref is never overridden, and no bundle or price changes. The acceptance is that GO's (a)–(e), each red on base in the slot, added to `backend/tests/test_score.py`. **On the G2 path:** `PL-1544:377` step S1 (from-lead "2026-10-11 11:26:33 BST"). Leaf plan `PL-1630`; ledger `LG-1632`. **Depends on:** nothing open. **Lane:** at GO.

(Activated 2026-10-11 as WK-1178's default-live `/score` fix, on the maintainer's dispatch GO "2026-10-11 11:29:37 BST — DISPATCH GO: SL 9937 (default-live /score fix, PL 9908, LG 9909), effective when PL 9908 is pushed with the acceptance below; the trace limb IN scope" in `to-lead.md`; `PL-1630` set `active` in the slice branch's activation commit; ledger LG-1632 (working id).)

#### SL-1669 — WK-1178 fix slice — FD-1366 Part B for the bulk-operation route: a discriminated request body and a typed 201

```yaml
id: SL-1669
family: slice
title: WK-1178 fix slice — FD-1366 Part B for the bulk-operation route: a discriminated request body and a typed 201
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fc4401dcad789692f79f6c3ffc058c1c3921b7b9
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1366, FD-1335, PL-1364, SL-1367, SL-1547]
```

`FD-1366` Part B for `POST /api/v1/rate-tables/{slug}@{version}/bulk-operation` only, on to-lead "2026-10-12 02:58:33 BST — DP-0: (b), stated as SUPERSEDING my 2026-10-11 10:55:02 item 2 (DP-A (a)); with a fallback trigger" (condition 1: "the bulk-operation request + 201 only, (c) refused"). The body becomes a `BulkOperationRequest` discriminated on `kind`, whose four arms carry the existing `*Parameters` models, and the four `*Operation` records are rebuilt on them with their field order and stored bytes pinned. The 201 becomes `RateTableVersion`. The route leaves `UNTYPED_REQUEST_PENDING` and `UNTYPED_2XX_PENDING_PART_B` (`backend/tests/test_contracts.py`), and `docs/contracts/` is regenerated. The two sub-graph routes stay with WK-1178, and `FD-1366` stays active. WK-675 S5 (`SL-1547`) waits for this slice to merge (`PL-1668`). Plan: `PL-1667`. **Activation needs:** DP-2 MET as spec compliance (`04-optimisation.md:278`: `percentage`, `floor` and `cap` become `DecimalStr`; `base_level` is a key filter, corrected at `:278`; the lead, from-lead "2026-10-12 03:05:42 BST"); the plan minted or GO'd on its working ids; the file-set re-check and `RL-1445` item 2's record if it builds beside another WK-1178 slice; the lead's GO on the first free seat. *(Cut 2026-10-12 by the planner under working id 9868, reserved by the lead, eta "2026-10-12 02:54:24 BST".)*

*(Cut 2026-10-12 by the planner under working id 9868, reserved by the lead; minted 2026-10-12 as SL-1669 in the D13 batch mint.)*

(Activated 2026-10-12 as WK-1178's FD-1366 Part B slice for the bulk-operation route, on the lead's from-lead entry "2026-10-12 04:53:47 BST" (GO SL-1669; the readiness report accepted; the build seat executor-sl1669). `PL-1667` set `active` in this slice branch's activation commit; ledger LG-1676 (minted from working id 9877).)

(Closed 2026-10-12 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1676, plan PL-1667. Gate at `15439b9d`: check 31 only, the unminted ledger id; audited in LG-1676's Audit section (auditor-sl1669); Acceptance 1–8 adopted by the lead, Acceptance 9 discharged by CI on the merge head, in the lead's from-lead entry "2026-10-12 06:05:14 BST".)

#### SL-1675 — WK-1178 slice — rows whose declared weight is 0 are excluded from the fit and from every diagnostic (FR-111)

```yaml
id: SL-1675
family: slice
title: WK-1178 slice — rows whose declared weight is 0 are excluded from the fit and from every diagnostic (FR-111)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 604ea084c96efe93f521fb9ba17738e05241e61a
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1542, SL-1543, RL-1263]
```

On the maintainer's (by delegation) entry "2026-10-12 05:39:20 BST — SL-1543 severity block: (i) a small PRECEDING WK-1178 slice ACCEPTED; …", (i): a row whose declared weight column holds exactly 0 is excluded from the fit and from every diagnostic (FR-171, FR-183), before the family's response-domain check, so FR-111's severity `weight = claim_count` fits the full book on the frequency model's `dataset_version`, split and `holdout_part` (FR-190 untouched, no placeholder response). Each partition's diagnostics report the count excluded (`PartitionDiagnostics.rows_excluded_zero_weight`). A negative or null weight is still refused. Spec first: one dated FR-111 clause. The GLM, GBM and EBM arms and the backtest are all covered, because they share the weight and `_partition`. The A/E definition is not changed (FD 9889 and OQ 9891, filed in D14). Work-plan delta PL-1674 (DP-Z1 ruled (a) by the maintainer (by delegation), "2026-10-12 05:47:19 BST": the view in a later WK-675 frontend row). **Activation needs:** PL-1674 set `active` in this slice's activation commit; the shared-path census on `docs/contracts/` against `SL-1669` and `SL-1549` (the later PR regenerates); the lead's executor GO. It **precedes `SL-1543`'s severity steps**, and G2 slips by it (05:39:20). *(Cut 2026-10-12 by the planner under working id 9887, reserved by the lead; minted 2026-10-12 as SL-1675, early, on the maintainer's (by delegation) GO "2026-10-12 05:47:19 BST".)*

(Closed 2026-10-12 as a Slice, closing acts in the slice PR's mint commit, on the lead's merge turn; ledger `LG-1697`, minted 2026-10-12 from working id 9900. `PL-1674` stays `active`. Audit: written by `auditor-sl1675` in `LG-1697` (Audit section, over `origin/main...origin/sl-1675-wk1178-zero-weight`, PR #1300 head `5a5c9e8f`), verdicts adopted by the lead in the from-lead entry "2026-10-12 08:39:13 BST" (F1, F2, F3 and F4 dispositions there). The finding it discharges is `FD-1698` (minted from working id 9902).)
#### SL-1683 — WK-1178 fix slice — FD-1335 Part B for the rate-table import route: a typed 200 and a declared 201

```yaml
id: SL-1683
family: slice
title: WK-1178 fix slice — FD-1335 Part B for the rate-table import route: a typed 200 and a declared 201
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-12
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 50bbdd96b2154cb4eb79ccf91658191e51ab8906
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1682, FD-1335, FD-1684, PL-1364, SL-1367, PL-1667, SL-1669, SL-1547]
```

On the maintainer's (by delegation) entry "2026-10-12 07:28:38 BST — S5 flags: (1) NEITHER (a) nor (c): type POST …/import's 200 FIRST in a tiny WK-1178 slice (d), with (a)+tripwire only as a named fallback; …", flag (1): `POST /api/v1/rate-tables/{slug}@{version}/import` publishes its 200 as the existing `model-schema` `ImportPreview` (`diff: RateTableDiff`, `created_by_import: ImportVerdict`; `rating.py:1363`) and its 201 (`confirm: true`) as `RateTableVersion`, in the manual-edit route's form (`response_model=None` with a `responses` map, `api/rate_tables.py:138-147`). No model is added or composed. The route leaves `UNTYPED_2XX_PENDING_PART_B` (`backend/tests/test_contracts.py:3193`, FD-1335 Part B's list, not FD-1366's), and `docs/contracts/openapi/generated.json` and the frontend client are regenerated. Spec first: a dated clause on `03` §5.1's import row (`:1046`, FR-235). Red first by cause: the published 200 has no `$ref` today; the stale-list test after regeneration; a real preview and confirm response round-trip through the published models (a guard, shown red on a planted extra field). `FD-1335` stays active with three routes in its Part B list. The export routes are out of scope (`FD-1684`). WK-675 S5 (`SL-1547`) uses the generated types after this slice merges, and S5's gate waits for it (07:28:38). Plan: Work-plan delta `PL-1682`. **Activation needs:** DP-1 (the 201 published too) and DP-2 (no standalone schema file) MET, both accepted by the maintainer (by delegation), "2026-10-12 07:46:06 BST", items 1 and 2; PL-1682 set `active` in this slice's activation commit; the shared-path census re-checked at the GO (`generated.json` against `SL-1547`; the later PR regenerates); the lead's executor GO. *(Cut 2026-10-12 by the planner under working id 9911, reserved by the lead, from-lead "2026-10-12 07:29:15 BST"; minted 2026-10-12 as SL-1683 from working id 9911, early, on the maintainer's (by delegation) entry "2026-10-12 07:46:06 BST".)*

(Activated 2026-10-12 as WK-1178's FD-1335 Part B slice for the rate-table import route, on the lead's from-lead entry "2026-10-12 07:50:10 BST" (GO SL-1683; the build seat executor-sl1683). `PL-1682` set `active` in this slice branch's activation commit; ledger `LG-1717` (minted 2026-10-14 from working id 9636).)

(Closed 2026-10-14 as a Slice, closing acts in the slice PR's last commit; ledger `LG-1717`. `PL-1682` stays `active`. Audit: written by `auditor-sl1683` in `LG-1717` (Audit section, over `origin/main...origin/sl-1683-wk1178-import-200-typing`), proposed verdicts CLEAN apart from the pending gate record and closing acts; gated head `ee15ba99` (gate record in `LG-1717`). The merge and its read-back are the lead's.)

#### SL-1709 — WK-1178 fix slice — FD-1684: the four non-JSON routes declare their real media types

```yaml
id: SL-1709
family: slice
title: WK-1178 fix slice — FD-1684: the four non-JSON routes declare their real media types
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-14
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 36e2610ab8135bc3b3563464e7f5f719713b168b
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1708, FD-1684, FD-1335, PL-1682, SL-1683, PL-1364, SL-1367, SL-1547]
```

On the maintainer's (by delegation) entry "2026-10-12 07:46:06 BST — PL 9906/SL 9911/FD 9912: ACK + early mint as PL-1682/SL-1683/FD-1684 after #1295/#1296; …", items 3 and 4 (WK-1178 owns all four limbs) and its remedy row: `GET /api/v1/rate-tables/{slug}@{version}/export/csv`, `…/export/xlsx`, `GET /api/v1/audit/export` and `GET /api/v1/jobs/{job_id}/events` each declare their real 200 media type, so `docs/contracts/openapi/generated.json` reads `text/csv`, the spreadsheetml type, `text/csv` and `application/x-ndjson`, and `text/event-stream`, with no `application/json` entry and a non-empty schema on each. The handler bodies and the wire do not change. Red first, one contract test per route, each red on `main` by its cause (the published 200 has a single `application/json` key); the stale-list test red after regeneration; the two wire tests without a `content-type` assert gain one. The four routes leave `UNTYPED_2XX_PERMANENT` (`backend/tests/test_contracts.py:3169-3183`), and `generated.json` and the frontend client are regenerated. The event: `FD-1684`'s sweep predicate prints no line. Plan: Work-plan delta `PL-1708`. **Activation needs:** DP-1 (the declaration form), DP-2 (the schemas), DP-3 (the emptied list removed), DP-4 (route 4 declared, not rewritten) and DP-5 (a dated clause on `06:606` only) accepted or overruled (**all five ruled as recommended**, the maintainer (by delegation), "2026-10-14 09:45:05 BST" (A)); `FD-1684` on `main` (#1297); `SL-1683` merged first, or `RL-1445` item 2's conditions in the dispatch record (shared `api/rate_tables.py`, `test_contracts.py`, `generated.json`); PL-1708 set `active` in this slice's activation commit; the shared-path census re-checked at the GO; the lead's executor GO. *(Cut 2026-10-14 by the planner under working id 9998, reserved by the lead, eta "2026-10-14 09:29:43 BST".)* *(Activated 2026-10-17 13:11 BST: the maintainer's GO of record "2026-10-17 13:09:07 BST" and the lead's dispatch to executor-1709; need 6's census accepted by the maintainer, by message to the lead, 2026-10-17.)*

#### SL-1722 — WK-1178 fix slice — the upload-completion step: an upload becomes an owned, content-addressed blob, proven by one public-path HTTP test with no seeding

```yaml
id: SL-1722
family: slice
title: WK-1178 fix slice — the upload-completion step: an upload becomes an owned, content-addressed blob, proven by one public-path HTTP test with no seeding
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-14
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 4420f91fa4112a1fcabcae23d3d50a1ad4fcbb59
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1721, SL-1258]
```

*(Minted 2026-10-14 as SL-1722 from working id 8026, in the D17 batch mint PR.)*

On the maintainer's (by delegation) entry "2026-10-14 10:56:38 BST — Upload-completion gap: owner WK-1178, FIXED IN P2 (spec first, off the G2 path); 2nd-pass counts noted (re lead 10:56:05)", items 2 to 4. `07` FR-421 is half-built: `POST /api/v1/blobs/upload-url` returns a staging key, and nothing completes the upload, hashes it, moves it to its content address, writes its `blobs` row or records an owner, so `POST /api/v1/datasets/{slug}/versions` refuses every publicly uploaded file with the missing-blob `404` (`backend/src/app/api/datasets.py:543-546`). Spec first: a new `07` FR for the completion step, the `07` §5.1 upload-url row's dated line and a new `complete` row, and `01`'s ingest row amended to cite the FR, in the slice's commit. The completion design is PL-1721's DP-U1 (recommended: `complete` returns `202` with a `blob.promote` Job on `io`, whose blob result is the owner the allow-list already admits; the blob is retained, per FD-1715's rule). ONE HTTP test walks upload-url → PUT to MinIO → complete → POST versions → ingest `succeeded` on a real worker with no DB seeding, and the route-level reds are listed in PL-1721. Off the G2 path; never displaces a G2 gate; merged before the 4 Nov code freeze. Work-plan delta PL-1721 (minted from working id 8025). **Activation needs:** DP-U1 ruled by a high-effort decision-maker in a separate CLI; DP-U2 ruled (where the test's `io` worker comes from: recommended, the test starts its own; otherwise `SL-1258` merged first); the upload-completion FD minted (D16 or D17), naming #883's unowned deferral and its relation to FD-1713 (minted from working id 8021); the shared-path census against `SL-1258` and any open slice regenerating `docs/contracts/` or adding a migration; PL-1721 set `active` in this slice's activation commit; the lead's GO. *(Cut 2026-10-14 by the planner under working id 8026, reserved by the lead, eta "2026-10-14 10:57:11 BST".)*

*Dated 2026-10-14 by the planner, on the lead's order in this batch, an ACCEPTANCE line, checked at this slice's ACK:* **Acceptance — E4.3's compose ingest test converted.** `PL-1714` E4.3's compose ingest test (`test_a_dataset_ingest_job_succeeds_through_the_compose_io_worker`, seeded by `psql` until this slice lands; its seeding comment names SL-1722) is converted to the public upload path: `POST /api/v1/blobs/upload-url` → `PUT` → complete → `POST /api/v1/datasets/{slug}/versions`, with no `psql` seeding. If this slice has not merged by the 4 Nov freeze, the P2 closure record lists the seeded test as an open item. Authority, the maintainer's (by delegation) entry "2026-10-14 11:10:26 BST — Upload plan, the two points: "real io worker" defined (W2 OK, conditional); E4.3 may seed now, with the conversion an OBLIGATION (re lead 11:09:44)", item (b), verbatim: *"the conversion is an ACCEPTANCE line in SL 8026 ("E4.3's compose ingest test is converted to upload-url → PUT → complete → POST versions, with no psql seeding"), not only a dated line, so it is checked at SL 8026's ACK. If SL 8026 has not merged by the 4 Nov freeze, the P2 closure record lists the seeded test as an open item."*

*Dated 2026-10-14 by the planner, on the maintainer's (by delegation) entry "2026-10-14 11:24:38 BST — RL 8028 (upload completion) CONFIRMED as drafted; the no-seeding carve-out ACCEPTED; FD 8023's check widened (re lead 11:24:06)":* RL-1724 (minted from working id 8028) "CONFIRMED, no amendment". This slice's one public-path test binds the carve-out as written: "no `blob_fixtures` import, no `Database` session, and only the listed fixtures. The LG names the fixture set."

*Dated 2026-10-14 by the planner, on the maintainer's (by delegation) entry "2026-10-14 11:55:21 BST — MERGE-ACK #1301 (SL-1549, WK-675 S7b); upload-404 → its OWN FD; DISK: worktree sweep now (re lead 11:53:48 / 11:53:20)":* "A SEPARATE FD, as you recommend, in D17, proposed HIGH, discharged by SL 8026." That FD is FD-1730 (minted from working id 8039).

#### SL-1719 — WK-1178 fix slice — FD-1747: the score rate-limit test's key expiry is one the pinned clock cannot outrun, and the limiter's key expiry is tested

```yaml
id: SL-1719
family: slice
title: WK-1178 fix slice — FD-1747: the score rate-limit test's key expiry is one the pinned clock cannot outrun, and the limiter's key expiry is tested
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-14
owner: executor                  # a test-only slice; the lead dispatches (active)
tree: beee5ebedcfebc03c1658728442827960975392a
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1747, FR-452, FR-430, RL-1347]
```

The fix of FD-1747 (MEDIUM, owner WK-1178; not on `main` yet, it rides D18). `backend/tests/test_score_rate_limit.py` pins the limiter's clock, so every request of a test counts into one key, while Redis evaluates the key's 2 s expiry in real time; a stall of more than 2 s between two requests resets the counter and the refused request is admitted (`assert 409 == 429`). The limiter is correct and the test is wrong. **Scope, exactly:** (1) the `_app_client` fixture sets `rate_limit._KEY_TTL_SECONDS` to 3600 with `monkeypatch`; (2) two expiry tests per the condition in the maintainer's (by delegation) entry "2026-10-14 16:43:11 BST": after one admit `PTTL` is in (0, ttl x 1000], and with an injected TTL of 1 s a bounded `EXISTS` poll (3 s deadline) sees the key gone and the next admit counts 1, each red first on a planted removal of `pipe.expire` (working tree only, never committed); (3) **no change to `backend/src`**. Written test-only, so CI's full python run on the PR head is its gate.

(Activated 2026-10-14 as WK-1178's FD-1747 fix slice, on the maintainer's (by delegation) entry "2026-10-14 17:11:47 BST — FD 8049 third strike: NO further re-run and NO merge-past-red; LAND the test-only fix NOW with CI as its gate (no gate-1 cycle); D17 waits for it (re lead's STOP)" (`to-lead.md`). Ledger `LG-1720`.)

(Minted 2026-10-14 as SL-1719 from working id 8051, in the FD-1747 fix PR; ledger LG-1720 from working id 8052.)

(Closed 2026-10-14 as a Slice, closing acts in the slice PR, on the lead's merge; ledger LG-1720 `closed`. Audit written in LG-1720 (Audit section, by `auditor-fd8049`, at f78ab4ce), adopted by the lead; CI python green at run 38607168256. FD-1747's fix: test-only, no `backend/src` change.)

#### SL-1758 — WK-1178 fix slice — FD-1754: a model_call refuses a GBM fitted on a banded or grouped Factor, and a GbmFitError while scoring is a named failure

```yaml
id: SL-1758
family: slice
title: WK-1178 fix slice — FD-1754: a model_call refuses a GBM fitted on a banded or grouped Factor, and a GbmFitError while scoring is a named failure
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-17 # original date 2026-10-16, set at the activation; minted 2026-10-17
owner: executor                  # the lead dispatches (active)
phase: P2
work: WK-1178
corrected_by: []
relates: []
```

The interim fix of FD-1754 (FD-1754, merged in D18 (#1319); HIGH, the silent case C reproduced; owner WK-1178). A GBM fitted on a banded or grouped Factor fits, approves and pins, but a GBM pin carries no Bandings or Groupings into the Bundle and the runtime scores it with `factors=()`: a raw value is looked up as the band label, which raises `GbmFitError` (loud, and an unnamed engine node error) or, when a label spells another band's number, prices the wrong band with no error (silent). **Scope, exactly:** (1) a `model_call` step whose pinned GBM has a banded or grouped Factor is refused with `MODEL_CALL_GBM_TRANSFORMED_FACTOR`, at the save check (`check_model_call_feature_maps`, so at all three save routes) and at compile (`check_model_call_gbm_factors`); for a `peril_structure_ref` step each component model; (2) the refusal is keyed on the step, **never on the pin**: a Rating Version that pins a banded GBM no `model_call` reaches (WF-699 C1, C5) saves and compiles as before; (3) `GbmFitError` is caught in the `model_call` handler beside `ModellingError` and `PredictionError`, so it is the step's `MODEL_CALL_FAILED` failure naming its code; (4) `03` FR-222 and FR-240 carry the dated amendment and the code is in the owned-codes list. **Out of scope:** carrying the GBM's Factors, Bandings and Groupings in the Bundle with a renamer (a design choice, a decision point in FD-1754, owner WK-673); SL-1543 is not blocked, because its B4 calls the Peril Structure's GLMs. Red-first: the tests commit precedes the fix commit.

(Activated 2026-10-16 as WK-1178's FD-1754 fix slice, on the maintainer's (by delegation) entry "2026-10-16 10:59:28 BST — Maintainer: the GBM model_call defect — the reading is accepted; disposition fixed now, severity on the run", item 1 (`to-lead.md`). Ledger `LG-1759`.)

(Minted 2026-10-17 as SL-1758 from working id 8071, in the SL-1758 PR; ledger LG-1759 from working id 8072; FD-1754 was minted from working id 8073 in the D18 batch mint PR.)

(Closed 2026-10-17 as a Slice on a clean audit: audit written in LG-1759 (Audit section, by `auditor-8071`, at d3d03fbb), adopted by the lead 2026-10-17 13:21:31 BST; the re-gate accepted in `to-lead.md` "2026-10-17 12:38:39 BST". MERGE-ACK: not yet given.)

#### SL-1734 — WK-1178 fix slice — FD-1723's HIGH limbs: a capped GLM spec fits capped (FR-127), and the banding check runs at fit (FR-100)

```yaml
id: SL-1734
family: slice
title: WK-1178 fix slice — FD-1723's HIGH limbs, a capped GLM spec fits capped (FR-127) and the banding check runs at fit (FR-100)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-16 # original date 2026-10-14, set at the draft; minted 2026-10-16
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 8eaf6d5f9cd4204e1e077b44069d4afd395f1461
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1542, SL-1543, PL-1674, SL-1675, FD-1723]
```

*(Minted 2026-10-16 as PL-1733 and SL-1734 from working ids 8030 and 8031, in the P1 batch mint PR.)*

*(Activated 2026-10-17 as the FD-1723 HIGH-limbs fix slice, on the maintainer (by delegation)'s GO, "2026-10-17 13:23:18 BST — Maintainer: GO SL-1563 … GO SL-1734 (PL-1733: needs 1–2 met; Task 0 Step 3 G2 probe FIRST as the in-slice STOP; census mechanical; contracts regenerate on the later PR)"; Task 0 Step 3's G2 probe ran clean the same day (recorded in the slice ledger).)*

On the maintainer's (by delegation) entries "2026-10-14 11:06:52 BST" (item 2: *"Any HIGH limb is fixed in P2"*), "2026-10-14 11:28:56 BST" (FD-1723, HIGH; both limbs fixed in P2 under WK-1178, red first) and "2026-10-14 11:29:53 BST" (the FR-127 GLM fix is off the G2 path, conditionally). **FR-127, GLM limb:** `fit_glm` never reads `loss_treatment` (`glm.py:577`), so a capped `GlmSpec` fits uncapped while its spec and `spec_hash` say capped. The fix applies `apply_loss_treatment` (`gbm.py:178`, moved to its own module, `loss_treatment.py`, DP-L1) at the response read, and refuses `spliced` and `excess` by name, as `fit_gbm` does. **The EBM arm too** (DP-L2 (a)): `fit_ebm` ignores `loss_treatment` at `ebm.py:209`, the same class; an auditor adds the limb to FD-1723 before the mint. **FR-100:** `check_banding` (`bandings.py:524`) has no fit-path caller. The fix runs it at each fit entry over the rows fitted, after FR-111's weight-0 exclusion (DP-B1 (a)) and before factor resolution: `BAND_EMPTY` always, `BAND_BELOW_MIN_EXPOSURE` under `fail`, and under `warn` a typed `banding_warnings` field on the three fit results, through `model-schema` with `docs/contracts/` regenerated and the frontend's generated types following (DP-B2 (a)). The fit Job maps `BandingError` to a `409` that carries its code. Reds R1 to R8 are first seen red on main. **DP-G1:** Task 0 Step 3's probe runs before any code; any `BAND_EMPTY` for the A-4 severity GLM is a STOP to the maintainer. **SL-1543's guard test is not touched**; if DP-A4-3 switches to (y), it changes only with this slice's merge. If the 11:29:53 binding condition fires, the FR-127 limb joins G2 and merges before SL-1543 resumes (DP-S1). Plan `PL-1733` (a WK-1178 Work-plan delta; `draft`). **Activation needs:** FD-1723 minted, with its EBM limb; the decision points ruled — MET, every one, by the maintainer's (by delegation) entry "2026-10-14 11:52:51 BST", item (2); the plan made `active` by a dated line; Task 0 Step 3's G2 probe clean for the A-4 severity GLM, or the maintainer's ruling on it; a free build lane. *(Row cut 2026-10-14 by the planner, planner-fd8027; working ids 8031 and 8030 reserved by the lead in `handover/eta.md`.)*

#### SL-1924 — WK-1178 fix slice (S4) — FD-1754: a pinned GBM in a model_call refuses every non-IDENTITY Factor type

```yaml
id: SL-1924
family: slice
title: WK-1178 fix slice (S4) — FD-1754: a pinned GBM in a model_call refuses every non-IDENTITY Factor type
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-25
owner: lead
tree: 8ac770f545eb66ef3677576e210f147ed85cb401
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1754, LG-1925, RS-1926, PL-1927]
```

FD-1754's second limb: a `model_call` that pins a GBM fitted on any non-identity Factor type (banded, grouped, expression, interaction, spline, polynomial) is refused at save and at compile, not only the banded or grouped case SL-1758 closed (FR-222 and FR-240, as amended). Slice S4 of PL-1927.

(Minted 2026-10-25 from working id 8245, on the maintainer's (by delegation) entry "2026-10-25 22:43:58 GMT" (one `SL-` row per slice, minted in the slice's PR) and the mint set of "2026-10-25 23:41:06 GMT"; ledger LG-1925, audit RS-1926; executed on branch `draft/s4-fd1754`.)

#### SL-1761 — WK-1178 fix slice — FD-1753: a model_call never prices a Model on one of two different values for one column

```yaml
id: SL-1761
family: slice
title: WK-1178 fix slice — FD-1753: a model_call never prices a Model on one of two different values for one column
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-17 # original date 2026-10-17, set at the activation; minted 2026-10-17
owner: executor                  # the lead dispatches (active)
phase: P2
work: WK-1178
corrected_by: []
relates: []
```

The fix of FD-1753 (HIGH by run, owner WK-1178). A GLM `model_call` renames each feature slug to its Factor's source column in a dict, so two slugs on one column, fed different graph values, keep only the last and price the quote on it, with no error; compile checks membership and completeness only. **Scope:** (1) score time, `_GlmScorer.predict` refuses unequal values for one column with `MODEL_CALL_FEATURE_COLLISION` (SL-1274's guard, taken verbatim; SL-1274 drops its copy when it re-merges); (2) compile, `check_model_call_columns` refuses, with `MODEL_CALL_FEATURE_MAP_INVALID`, a `model_ref` step whose `feature_map` feeds different graph names to one column or slug of its Model or its offset Model; (3) `03` FR-222 and FR-240 amended. **Ruled 2026-10-17** (the entry headed "2026-10-17 11:15:37 BST — Maintainer: SL 8074 (FD-1753 HIGH) Q1 → (b) with a precision; Q2 → (b)"): two graph names are one value only when both are `input` steps with the same `input_name` and `on_missing`, and a `peril_structure_ref` step is grouped per component Model with its offset Model. FD-1753's separate limb (one slug on two columns across the main and offset models) is not in this slice.

(Activated 2026-10-17 as WK-1178's FD-1753 fix slice, on the maintainer's (by delegation) entries "2026-10-16 10:52:08 BST — Maintainer: FD-1753 — severity ruled after the run; IF it confirms, the predict-time guard is its OWN fast fix slice, not deferred to SL-1274" and "2026-10-17 11:08:04 BST — Maintainer: TODAY'S MODE — full parallel until the user's pause (supersedes the 11:06:41 provisional mode); the LANE PLAN" (lane A) (`to-lead.md`). Ledger `LG 8075`.)

(Minted 2026-10-17 as SL-1761 from working id 8074, in the SL-1761 PR; ledger LG-1762 from working id 8075; FD-1753 was minted from working id 8070 in the D18 batch mint PR.)

#### SL-1736 — WK-1178 slice — the P2 NFR measurement sweep: NFR-467, NFR-468, NFR-470, NFR-485 and NFR-1443 measured DIAGNOSTIC with pre-registered reading rules; NFR-472's red-first test

```yaml
id: SL-1736
family: slice
title: WK-1178 slice — the P2 NFR measurement sweep: NFR-467, NFR-468, NFR-470, NFR-485 and NFR-1443 measured DIAGNOSTIC with pre-registered reading rules; NFR-472's red-first test
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-16 # original date 2026-10-14, set at the draft; minted 2026-10-16
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: 8eaf6d5f9cd4204e1e077b44069d4afd395f1461
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1735, RL-1441, LG-1444, SL-1259, RL-1614, FD-1745, FD-1746]
```

*(Minted 2026-10-16 as PL-1735 and SL-1736 from working ids 8034 and 8035, in the P1 batch mint PR.)*

On the maintainer's (by delegation) entry "2026-10-14 11:06:52 BST — D-list line-read RULED (35 ids; lineread-dlist-2026-10-14.md at ba68a6da) (re lead 11:06)" (`to-lead.md`), item 3: one slice before the code freeze. NFR-468 (`01`: the one-way read, p95 < 300 ms, never computed), NFR-470 (`01`: storage ≤ 1.2× the parquet payload; dedup by content hash), NFR-485 (`02`: 5 M × 60 fit within 32 GB) and NFR-1443 (`03`: the cells-diff page p95 ≤ 300 ms, and the 2× property) are each measured on the shared VM with a committed instrument (`scripts/measure-p2-nfr-sweep.py`; `scripts/bench-model.py --peak hwm`), labelled DIAGNOSTIC, latency figures also "server-side, in-process, excludes network". Thresholds and reading rules are committed before the first run. The contention factor is first re-measured on this box (≥ 3 interleaved ALONE/contended pairs, the max ratio), and the near-bound line is 1 / that factor rounded down, 0.43 until then ("2026-10-14 12:25:22 BST"). A latency reading above that fraction of its budget and within it is NEAR-BOUND and becomes a named extra reading for nfr-bench-1's second session (WK-674 S5's); NFR-485's 5 M × 60 run per arm joins that approved session under `MemoryMax=30G`, by one dated line under `SL-1259`'s row amending its run list (`RL-1614` item 6); this slice does not run them, and a cap-kill becomes an `FD-`. NFR-470 is read on the Dataset Version's own storage, the source upload excluded, with its dedup limb measured, and that reading is written as one dated clarification on NFR-470's row, the slice's only spec edit. NFR-472 is a test gap: one red-first test, red because `replace_rule_set` audits no `before` (`validation_rules.py:894-912`), and its fix; the purge limb and the green-by-construction docstring are `FD-1746`, and NFR-485's construction clause against the code is `FD-1745`. **A reading that comes out OVER goes to the lead for an `FD-`. Its requirement's text is not changed.** Plan: Work-plan delta `PL-1735`. **Activation needs:** DP-1 to DP-7 of `PL-1735` MET, ruled by the maintainer (by delegation), "2026-10-14 12:07:40 BST", DP-1 amended "2026-10-14 12:25:22 BST" (`to-lead.md`); the plan minted or GO'd on its working ids, and `FD-1745`/`FD-1746` minted; a free build lane; the lead's executor GO. *(Cut 2026-10-14 by the planner, seat planner-nfrsweep, under working id 8035, reserved by the lead with `PL-1735`.)*

*(Amended 2026-10-14 by the planner, planner-p1fix, before the mint, on the maintainer's (by delegation) entry "2026-10-14 12:42:55 BST", item (2): NFR-467 is added, measured at 10 M rows (not extrapolated) on the shared VM with its own instrument and the threshold from its row and 2026-08-14 amendment, `PL-1735` Task 5a; nfr-bench-1 session 2 is the fallback. Session 2's planned total is restated in the plan: 3.9 h committed, at most 5.15 h.)*

(Activated 2026-10-22 as WK-1178's P2 NFR measurement sweep, on the maintainer's GO, `to-lead.md` "2026-10-22 11:53:15 BST — Maintainer: SL-1569 and SL-1736 slice GO; D1–D4 and the two orders ruled"; ledger LG-2003 (minted 2026-11-04 from working id 8155), which carries the draft→active flip of `PL-1735` as the slice PR's L1 path. Dispatched by lead 26 to seat exec-1736. The 4 ALONE measurement grants run after SL-1275 and SL-1711 merge.)

*(Dated line, 2026-11-09, docs batch 32, by the planner (plan-s3fill), on the maintainer's (by delegation) entry "2026-11-09 16:27:43 GMT" and common brief item 42: **SL-1736 is closed.** K-B, I and J are read in LG-2003's 2026-11-09 addendum (factor 1.049; NFR-1443, NFR-468 and NFR-470 met; Intel(R) Xeon(R) CPU @ 2.20GHz; 8 vCPU; lower bound on a non-spec host). A3's P1 constant: not reachable at the frozen constant on this tree, carried as a limb to P3-C (product constant), not a red (to-lead "2026-11-09 12:07:49 GMT", O-7). LG-2003 reads `closed` in the same commit.)*

#### SL-1738 — WK-1178 fix slice — FD-1744: a recipe cell that does not parse is never silently nulled, and validation gives it a verdict (FR-32, VR-STR-2)

```yaml
id: SL-1738
family: slice
title: WK-1178 fix slice — FD-1744, a recipe cell that does not parse is never silently nulled and validation gives it a verdict (FR-32, VR-STR-2)
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-16 # original date 2026-10-14, set at the draft; minted 2026-10-16
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: a3fc2e8dd384de6abf909f662f43011b8078fb4e
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1542, SL-1543]
```

*(Minted 2026-10-16 as PL-1737 and SL-1738 from working ids 8042 and 8043, in the P1 batch mint PR.)*

On the maintainer's (by delegation) entries "2026-10-14 11:52:51 BST" (item (1): the recipe cast silently nulls unparseable values; the fix's design is a planner DP against FR-32 and VR-STR-2), "2026-10-14 12:02:46 BST" (item (1): FD-1744 HIGH, confirmed; owner WK-1178, fixed in P2; two limbs, both in scope) and "2026-10-14 12:23:36 BST" (every DP ruled).

**Limb (a), the coercion:** the recipe's `cast` and `parse_date` run with `strict=False` (`prepare.py:136`, `:142`), so a non-null source cell that does not parse becomes null with no error. The Job path never quarantines anything.

**Limb (b), the blind validation:** `dtype_match` passes by construction, `date_parsed` checks the type only, `range` ignores nulls, and `reject_rate` reads a `_rejected` table that is never written. The auditor's run at `a3fc2e8d` gave ingest `4/4/0`, four nulls written, then validation `pass` 5/5.

**Ruled:**
- **DP-C1 → (Q), quarantine.** The row's source text goes into `PreparationResult.rejected` (declared, never filled), then into the version's `_rejected` table, named by column and step, and is counted in `rows_rejected`. The quarantine is **complete for each row**, and `rows_read == rows_written + rows_rejected` is asserted.
- **The identity, widened** (the maintainer's (by delegation) entry "2026-10-14 12:31:22 BST"): for every recipe, `rows_read − rows_rejected − Σ rows_removed_by_step + Σ rows_added_by_step == rows_written`, with each step's in/out Polars height recorded in the ingestion run. It is asserted on the fixture (R1, and R7 through `filter_rows`) and on the G2 seed's version-2 and portfolio recipe (R8, `seed.py:96-118`). The engine already measures the heights (`prepare.py:119-124`); recording them **in the run** needs `models.py` and a migration: **DP-S1, ruled (i)** by the maintainer's (by delegation) entry "2026-10-14 12:42:55 BST": a `step_counts` JSONB column on `IngestionRunRow` (per step: name, rows_in, rows_out), a new migration (one head, a downgrade; re-pointed in merge order against PL 8016's S-a/S-b, with a single-head check at the second one's gate) and a dated FR-31 clause. The widened write set (`models.py`, the migration, `test_data_jobs.py`, `test_ingestion.py`, `examples/fremtpl2/test_seed.py`) is accepted.
- **DP-C3 → (ii).** `reject_rate`, `dtype_match` and `date_parsed` each give a verdict at the declared severity: the last two through `measured.coerced_cells`, even without `reject_rate`. `range` is unchanged, with its guard stated. No tolerance.
- **DP-C2 → (a).** No handler change.

**Reds:** R1 to R8 are run through `execute_job` over the auditor's 4 rows plus `p5` (R8 over the seed's own recipe), each red on main by cause. R6 asserts that after ingest a column's `null_count` equals the source's genuine empty cells only.

**G2 (binding):** before any code, Task 0 Step 3 counts through Polars, with the seed recipe's own cast, over all 678 013 freMTPL2 rows and the seeded 20 000-row sample. A non-zero count is a STOP to the maintainer. The planner's proxy count of 0 is noted, not relied on.

**SL-1543:** its `np.float64(…)` cells were fixed at `4ec537c3`. Whichever of the two merges second re-runs SL-1543's tests and the WF-699 journey test. The roadmap adjacency with SL-1734 is resolved in the P1 PR (12:23:36).

Plan `PL-1737` (a WK-1178 Work-plan delta; `draft`). **Activation needs:**
- FD-1744 minted;
- every DP ruled — MET, by the maintainer's (by delegation) entry "2026-10-14 12:23:36 BST";
- the plan made `active` by a dated line;
- Task 0 Step 3's G2 probe clean on both populations, or the maintainer's ruling on it;
- a free build lane.

*(Row cut 2026-10-14 by the planner, planner-fd8040; working ids 8043 and 8042 reserved by the lead.)*
*(Amended 2026-10-14 by the planner, planner-p1fix, before merge, on the maintainer's (by delegation) entry "2026-10-14 12:31:22 BST": the identity widened, R7 and R8, DP-S1.)*
*(Amended again 2026-10-14 by the planner, planner-p1fix, before merge, on the maintainer's (by delegation) entry "2026-10-14 12:42:55 BST": DP-S1 ruled (i), the write set widened.)*
(Activated 2026-10-18 on the maintainer's GO, to-lead "2026-10-18 22:50:32 BST — Maintainer: the duplicate-mint anomaly ruled; GO SL-1259, SL-1770, SL-1738, SL-1575 (with conditions)"; dispatched by the lead, transcript 34b896f2.)
(Closed 2026-10-19 as a Slice by exec-1738r's closing acts (LG-1822 minted from working id 8128), on the pre-PR audit of LG-1822 (auditor-1738, "## Audit", 2026-10-19 01:12:51 BST; head `0fbea8ad`), CLEAN, adopted by the lead (from-lead "2026-10-19 01:13:36 BST"); F4 answered in LG-1822. MERGE-ACK: not yet given.)

#### SL-1740 — WK-1178 fix slice — the failed-authentication audit: a keyed-workspace refusal's audit row survives the 401, and every failure is counted by reason

```yaml
id: SL-1740
family: slice
title: WK-1178 fix slice — the failed-authentication audit: a keyed-workspace refusal's audit row survives the 401, and every failure is counted by reason
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-16 # original date 2026-10-14, set at the draft; minted 2026-10-16
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: a3fc2e8dd384de6abf909f662f43011b8078fb4e
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1739, FD-1727]
```

*(Minted 2026-10-16 as PL-1739 and SL-1740 from working ids 8044 and 8045, in the P1 batch mint PR.)*

On the maintainer's (by delegation) entries "2026-10-14 11:08:32 BST — Failed-auth audit rollback: auditor run GO; …", item 2, and "2026-10-14 11:11:50 BST — NFR-519 hold RELEASED (letter reading correct); the failed-auth FD scope set (re lead 11:11)". `07` FR-392 audits failed authentication, but `require_caller` runs `authenticate_api_key` inside a unit of work (`backend/src/app/api/deps.py:240-241`) that rolls back the flushed `principal.auth_failed` row with the 401 (`backend/src/app/db/session.py:68-78`), so a revoked, expired, archived-account or environment-not-granted key leaves no audit row (auditor-failauth's run at `8eaf6d5f`: 576 rows before and after each). The workspace-less failures leave only a log line, and no counter tells a 401 from any 4xx (`backend/src/app/observability/metrics.py:121`). Spec first: a dated amendment on `07` FR-392 and a dated pointer on `06` FR-368 (PL-1739's T1 and T2, as ruled). The fix and its reds are PL-1739's, as ruled by the maintainer (by delegation) directly in `to-lead.md` "2026-10-14 12:18:57 BST" item (1): the failure row written in its own unit of work after the auth unit rolls back, surviving a real HTTP 401 (DP-1 (i)); a 5xx, never a silent 401, if that write fails (DP-2 F1); `gip_auth_failures_total{reason}` for every failure over a closed set of eight labels, with no key material, prefix or principal in a label, and the bearer path's INFO line raised to WARNING (DP-3 B); the T-text on `07` FR-392 and `06` FR-368 as written (DP-4 (a)); and the vacuous secret test replaced by one that first produces failure events (R9). `backend/tests/test_auth_keys.py:198-212` and `:216-238`, green only because they catch inside the unit, are replaced by HTTP reds red on `main` by cause. Work-plan delta PL-1739 (working id); discharges FD-1727 (working id). **Activation needs:** DPs ruled — MET, 12:18:57 (PL-1739's DP-1 to DP-4, the 12:18:57 entry named above, item (1)); FD-1727 minted (D17); the shared-path census (`deps.py`, `metrics.py`, the two spec files) against whatever is open at GO; PL-1739 set `active` in this slice's activation commit; the lead's GO. Merged before the 4 Nov code freeze. *(Cut 2026-10-14 by the planner, planner-fd8036, under working id 8045, reserved by the lead, eta "2026-10-14 12:07:20 BST".)*

(Activated 2026-10-17 14:43 BST on the maintainer's entries "2026-10-17 14:39:20 BST — GO SL-1740 (PL-1739) with a widened pre-build check" and "2026-10-17 14:41:18 BST — SL-1740 DP-1 RE-RULED for the API-key path" (`to-lead.md`): the API-key path is ruled (b), on the request session, the bearer path unchanged. Ledger `LG-1790`.)

(Closed 2026-10-18 as a Slice on a clean audit adopted with amendment (findings B1 to B4): audit and window results written in LG-1790 (minted 2026-10-18 from working id 8089); the post-gate re-run accepted by the lead and the maintainer (by delegation), 2026-10-17 21:24:40 BST. MERGE-ACK: not yet given.)

#### SL-1742 — WK-1178 fix slice — FD-1741: the python CI job's cheap checks run before the 30-minute pytest, and the job budget is 50 minutes

```yaml
id: SL-1742
family: slice
title: WK-1178 fix slice — FD-1741: the python CI job's cheap checks run before the 30-minute pytest, and the job budget is 50 minutes
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-17 # original date 2026-10-16, set at the draft; minted 2026-10-17
owner: executor                  # a workflow-only slice; the lead dispatches (active)
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1741]
```

*(Minted 2026-10-17 as SL-1742 from working id 8064, in the SL-1742 PR; FD-1741 from working id 8063 and LG-1743 from working id 8065.)*

The fix of FD-1741 (MEDIUM, owner WK-1178; filed on its own branch). In `.github/workflows/python.yml` the `Tests` step (`pytest -q`) ran before `Generated contracts are current` and `Requirement coverage`, so a job timeout at 30 minutes cancelled the two cheap checks and the run ended `cancelled`. **Scope, exactly:** (1) the contracts `--check` and req-coverage steps move to before `Tests` (they need no DB); (2) the job's `timeout-minutes` goes 30 → 50; (3) the `Gate summary` step is unchanged (it reads each stage by step id, so order does not matter) and still reports every stage with `if: always()`. Nothing else in the workflow changes; no path filter is touched; pytest is not split or parallelised (a P3 option in FD-1741). Written workflow-only, so CI's own python run on the PR head is its gate: success, with contracts and req_coverage logged before pytest.

(Activated 2026-10-16 as WK-1178's FD-1741 fix slice, on the maintainer's ruling "2026-10-16 09:57:34 BST — RULING — the python CI job budget (#1309's cancelled run): finding MEDIUM, owner WK-1178, fix now" (`to-lead.md`). Ledger `LG-1743`.)

#### SL-1770 — WK-1178 fix slice (S-a) — FD-1728 and FD-1704: the eleven artifact tables append-only at the database, red first

```yaml
id: SL-1770
family: slice
title: WK-1178 fix slice (S-a) — FD-1728 and FD-1704: the eleven artifact tables append-only at the database, red first
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-17 # original date 2026-10-14, set at the draft; minted 2026-10-17
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: a3fc2e8dd384de6abf909f662f43011b8078fb4e
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1769, FD-1704, SL-1771, RL-1700, SL-1274, FD-1728, FD-1729]
```

On the maintainer's (by delegation) entry "2026-10-14 12:00:14 BST" (`to-lead.md`), remedy S-a: FD-1728 (HIGH) and FD-1704, owner WK-1178, P2. One Alembic migration attaches `artifact_append_only()`'s row and `TRUNCATE` triggers to `factors` and eight of the ten tables FD-1728 names; `rate_tables` and `reference_table_versions` get a named column guard (forward-only `current_version`; `draft` to `published` only) plus the `TRUNCATE` trigger, each with its reason. Layer 1 for all eleven is in the same migration and is inert until SL-1771. The append-only set is derived from a declaration on every mapped table, never from grants. The reds are owner `UPDATE`, `DELETE` and `TRUNCATE` refused on each table, red on the base. Every legitimate in-place write is removed or declared (the plan's E4 table: `rate_tables.py:1465` and `:1480`, `reference.py:229`, and four test writers). FD-1704's `gip_app` test (DP-1, ruled). `FR-44`, `FR-70` and `FR-229` get dated lines. Lands right after the G2 merges, before the 4 Nov P2 code freeze. Plan: `PL-1769`, a dated Work-plan delta; DP-8 to DP-13 ruled by the maintainer (by delegation), `to-lead.md` "2026-10-14 12:18:57 BST" item (2) (DP-8's test-file fallback only if G2 slips past S-a's window). *(Cut 2026-10-14 under working id 8017 for FD-1704 alone; re-cut the same day as S-a, on the 12:00:14 entry.)* *(Amended 2026-10-14 by the planner, on the plan review of PL-1769 ordered by the maintainer's (by delegation) entry "2026-10-14 12:27:51 BST", findings accepted by the lead: the same migration adds the `TRUNCATE` trigger to the six tables that carry only a row guard (`approval_requests`, `blobs`, `deployment_requests`, `rating_versions`, `validation_rule_sets`, `validation_rules`), which closes `rating_versions`' `TRUNCATE` gap and classes the six `guarded` (plan review R2, 2026-10-14); every mapped table's class and reason is PL-1769's 59-row *Table classification* (plan review R3, 2026-10-14); the owner reds are one case per table and statement (plan review R10, 2026-10-14). `dataset_versions` is `guarded` (DP-21, the maintainer (by delegation), `to-lead.md` "2026-10-14 12:42:33 BST") (DP-21b, "2026-10-14 13:21:41 BST", refined "2026-10-14 13:27:39 BST"): its data frozen from the first `draft → validating`, forever, FR-53's return to `draft` included; `status` per `VALID_DATASET_TRANSITIONS`; the report id moves only out of `validating`; re-profiling after the freeze refused and reported as a `CLAUDE.md` §0 item; a red per illegal transition and the FR-53 data red.)* *(Amended 2026-10-14 by the planner, on the maintainer's (by delegation) entry "2026-10-14 15:14:52 BST": (3) the report rows confirmed separate, no STOP; (4) re-profiling a frozen version REMOVED: the guard allows `profile_id` only `NULL → value` after the freeze, `store_profile` (`profiles.py:58`) refuses a re-point with `PROFILE_ALREADY_SET` (`409`) in this slice, red first, and `01` FR-60 gets a dated clarification, "the profile is computed once per Dataset Version; a frozen version is never re-profiled"; (A) the provenance columns frozen with the data, ACKed; (B) `data_frozen_at` ACKed, with a back-fill red on a seeded FR-53 returned-to-draft row.)* *(Amended 2026-10-14 by the planner, on the maintainer's (by delegation) entry "2026-10-14 15:32:52 BST": the refusal reuses the existing `DATASET_VERSION_IMMUTABLE` (`409`) with a detail naming FR-60, not `PROFILE_ALREADY_SET`; `errors.py` and `01` §5.1 are not edited.)*

(Activated 2026-10-18 on the maintainer's GO, to-lead "2026-10-18 22:50:32 BST — Maintainer: the duplicate-mint anomaly ruled; GO SL-1259, SL-1770, SL-1738, SL-1575 (with conditions)"; dispatched by the lead, transcript 34b896f2.)

(Minted 2026-10-17 as SL-1770 from working id 8017, with PL-1769 from working id 8016, in plans batch P2 mint PR.)

(Closed 2026-10-19 as a Slice by the mint step's closing acts (LG-1825 minted from working id 8126), on the pre-PR slice audit of LG-1825 ("### Audit", auditor-1770, 2026-10-19 07:04 BST; range `origin/main...sl-1770-wk1178-append-only-db`), adopted CLEAN by the lead and accepted by the maintainer (by delegation) (to-lead "2026-10-19 07:06:05 BST"); F4 (the FOR UPDATE refusal under the app role) is deferred with owner SL-1771 (LG-1825 "### Audit"). MERGE-ACK: not yet given.)

#### SL-1869 — WK-1178 fix slice — FD-1850: `ensure_bucket` treats losing the first-start create race as success

```yaml
id: SL-1869
family: slice
title: WK-1178 fix slice — FD-1850: ensure_bucket treats losing the first-start create race as success
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-23   # drafted 2026-10-22 under working id 8172; minted 2026-10-23 as SL-1869
owner: lead
tree: f3462d8fc1336dc4583fe8a7af92fed399993a55
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1850, LG-1870, SL-1711]
```

On the maintainer's entry "2026-10-22 16:22:33 BST" (`to-lead.md`): FD-1850 (MEDIUM) is fixed before the exit demo as a quick slice. `BlobStore.ensure_bucket` (`backend/src/app/platform/blobs.py`) did `head_bucket` and, on any `ClientError`, `create_bucket`; two services starting together on a fresh bucket both missed, and the loser raised `BucketAlreadyOwnedByYou` and exited (worker-io exit 2, W2 attempt 1). The fix: `BucketAlreadyOwnedByYou` from `create_bucket` is success with no re-check; `BucketAlreadyExists` (another owner in S3) is success only if a `head_bucket` then succeeds, else the original create error is re-raised, chained to the head error; any other code re-raises; the docstring states what is guaranteed. Red first, with a stub client. Delta row to the Work's one plan (Lean P2 L5), like FD-1838's.

(Activated 2026-10-22 on the maintainer's entry above; executed as `exec-8169` on branch `fix/fd-8169-ensure-bucket-race`; ledger LG-1870.)

**Closed 2026-10-23** by the mint step's closing acts (SL-1869 minted from working id 8172, LG-1870 from 8173, RS-1871 from 8197), on the pre-PR slice audit RS-1871 (aud-8169, 2026-10-22), adopted CLEAN by the lead (LG-1870 "### Audit"). Gate of record `04b0a367` STANDS under the standing ruling 1(f) (LG-1870 "### Gate"). MERGE-ACK: pending (the lead's merge). Ledger: LG-1870.

#### SL-1892 — WK-1178 delta — FD-1851 close vehicle: a guard test that `RESOURCE_BACKED` holds only Environment-scoped paths

```yaml
id: SL-1892
family: slice
title: WK-1178 delta — FD-1851 close vehicle: a guard test that RESOURCE_BACKED holds only Environment-scoped paths
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-22
owner: lead
tree: 71e481fa5d240ed366cd80c1a8c6cf6cd1d918d5
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1851, LG-1893, RL-1848]
```

On the maintainer's entry "2026-10-22 17:21:38 BST" (`to-lead.md`), item 2: the guard "`RESOURCE_BACKED` may hold only `/environments/{env}/` paths" is adopted as a test, red first through an injected non-Environment path, in the FD-1851 close vehicle as a WK-1178 delta row (test-only, small), not in SL-1260; if it failed on `main` the seat was to stop. `backend/tests/test_api_authorisation_sweep_scope.py` reads `RESOURCE_BACKED` from the sweep and asserts every key's path starts `/api/v1/environments/{env}/`; a second test injects non-Environment paths into a copy and asserts the guard returns them. No application code changes. FD-1851 closes as accepted citing `RL-1848` in the docs batch.

(Activated 2026-10-22 on the maintainer's entry above; executed as `exec-8178` on branch `fix/fd-8175-resource-backed-guard`; ledger LG-1893.)

#### SL-1921 — WK-1178 fix slice — FD-1920: the tenant-binding tests' Redis db follows GIP_REDIS_URL and avoids the gate dbs

```yaml
id: SL-1921
family: slice
title: WK-1178 fix slice — FD-1920: the tenant-binding tests' Redis db follows GIP_REDIS_URL and avoids the gate dbs
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-25
owner: lead
tree: 102341aade6720dc7b71a1e696cc5b6d8017a2f1
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1920, LG-1922]
```

FD-1920: `redis_url` in `backend/tests/test_tenant_binding.py` drew a Redis db from 1–15, which collided with the gates' dbs (1–4) and the seats' (11–13). The fix returns `GIP_REDIS_URL` when set, else a db in 5–10. Red first in a new DB-free file, `backend/tests/test_tenant_binding_redis_db.py`. Test-only; FR-436 unchanged.

(Activated 2026-10-25 on the maintainer's GO, to-lead 21:06:06 GMT (4); executed as `exec-fd8233` on branch `fix/fd-8233-tenant-binding-redis-db`; ledger LG-1922.)

#### SL-1771 — WK-1178 fix slice (S-b) — FD-1729: the application connects as a login role with gip_app's grants, never as the owner

```yaml
id: SL-1771
family: slice
title: WK-1178 fix slice (S-b) — FD-1729: the application connects as a login role with gip_app's grants, never as the owner
status: retired                  # draft → active → closed | retired (§1.2a)
created: 2026-10-17 # original date 2026-10-14, set at the draft; minted 2026-10-17
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: a3fc2e8dd384de6abf909f662f43011b8078fb4e
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1769, PL-1927, SL-1942, FD-1704, SL-1770, SL-1455, FD-1729, FD-1728]
```

On the same entry, remedy S-b: FD-1729 (HIGH), owner WK-1178, P2. The application and the worker connect as `gip_app_login`, a member of `gip_app` provisioned for compose, CI and the shared container; migrations alone use the owner, through a new `GIP_MIGRATION_DATABASE_URL`. The test `database` fixture runs as the login role. The grants are found red first from that run, written as one migration with a test named on each line, and pinned by an exact map over every table. Startup refuses an owner, a superuser or a disabled artifact trigger. The login role cannot `DISABLE TRIGGER`: that is the proof that S-b makes SL-1770's triggers tamper-resistant. After SL-1770, the G2 merges and the `SL-1455` NFR session, before the 4 Nov P2 code freeze, with a full gate and a compose run on a fresh volume. The login role is asserted not superuser, not owner, `NOBYPASSRLS`, and unable to `SET session_replication_role`, red on `main` (the same entry's superuser item). Plan: `PL-1769`; DP-14 to DP-20 ruled by the maintainer (by delegation), `to-lead.md` "2026-10-14 12:18:57 BST" item (2). *(Cut 2026-10-14 under working id 8041, reserved by the lead, `eta.md` "2026-10-14 12:02:15 BST".)* *(Amended 2026-10-14 by the planner, on the same plan review: every test connection built from `test_database_url()` (37 files) moves to the login role, and an owner connection is named with a reason (plan review R1, 2026-10-14); one membership predicate, P-own (`pg_has_role(…, 'MEMBER')` against owners, superusers and `BYPASSRLS` roles), everywhere (plan review R4, 2026-10-14); the startup trigger check asserts each declared trigger exists with `tgenabled IN ('O','A')` and a pinned function-body hash (plan review R5, 2026-10-14); the red-run grants are diffed against the write-site census in the `LG-` (plan review R6, 2026-10-14); provisioning converges with an unconditional `ALTER ROLE … NOREPLICATION …` and is proved by two runs, rc 0, on a separate compose project (plan review R7, 2026-10-14); a stated, rehearsed rollback, a non-default password on the shared container, set as a pre-hashed SCRAM verifier (plan review R8, 2026-10-14); unused `jobs` and `outbox` `DELETE` revoked (plan review R9, 2026-10-14); the implicit `SELECT`s, `tenant_marker`, the worker check inside `asyncio.run` and `examples/fremtpl2/seed.py` as a DSN consumer in the tasks (plan review R11, 2026-10-14). the five write paths with no production caller are not granted (DP-22, the same entry); every test connection goes through the login role but for one listed owner-only fixture, each user by node id (12:42:33; 13:21:41); `examples/fremtpl2/seed.py` runs as the login role with only its bootstrap (`grant_demo_principals`) on the owner connection (13:21:41); compose binds every published port to `127.0.0.1`, applied to the running shared stack only as a GO-time act the maintainer names (the same entry).)*

(Minted 2026-10-17 as SL-1771 from working id 8041, with PL-1769 from working id 8016, in plans batch P2 mint PR.)

Retired 2026-10-26: re-cut by PL-1927 into S1a (SL-1942) and S1b (PL-1927's S1b row, minted at S1b's PR); nothing was delivered under this id; PL-1769 stays frozen.

#### SL-1942 — WK-1178 fix slice (S1a) — FD-1729 part 1: the application connects as a login role, not the owner (PL-1927's S1a, the re-cut of SL-1771)

```yaml
id: SL-1942
family: slice
title: WK-1178 fix slice (S1a) — FD-1729 part 1: the application connects as a login role, not the owner (PL-1927's S1a, the re-cut of SL-1771)
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-26
owner: lead
tree: 58fdb69f64eecbcd03e65881a88a07f351995272
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1729, FD-1945, LG-1941, RS-1946, OQ-1943, OQ-1944, PL-1927, SL-1771]
```

FD-1729's first part: the application connects as the `gip_app_login` role, a member of `gip_app`, not as the owner, with the red tests and their red table in the slice ledger. Slice S1a of PL-1927, the re-cut of SL-1771.

(Minted 2026-10-26 from working id 8246, on the maintainer's (by delegation) entry "2026-10-26 02:07:55 GMT" (`to-lead.md`) (S1a mints as a new `SL-` row; SL-1771 is retired) and the mint map of "2026-10-26 02:26:20 GMT"; ledger LG-1941, audit RS-1946; executed on branch `draft/s1a-fd1729`.)

#### SL-1966 — WK-1178 fix slice (S1d) — FD-1965: the seed fixture migrates its own scratch database, red first (PL-1927's S1d)

```yaml
id: SL-1966
family: slice
title: WK-1178 fix slice (S1d) — FD-1965: the seed fixture migrates its own scratch database, red first (PL-1927's S1d)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-10-29
owner: lead
tree: 2cf61612e0aeb79640f4dbef5263784d1fb7da46
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1965, LG-1967, PL-1927]
```

FD-1965's fix: the seed fixture migrates its own scratch database instead of the shared template, with the red tests and their red table in the slice ledger. Slice S1d of PL-1927.

(Minted 2026-10-29 from working id 8278, on the lead's brief (lead 29) under the grant "2026-10-29 19:18:41 GMT" (S1d's FINAL accepted pre-mint at 2cf61612) and the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1967; executed on branch `draft/sl-8278`.)

(Closed 2026-11-03 as a Slice, by the auditor's closing acts on the lead's instruction (the maintainer's ruling, to-lead "2026-11-03 15:36:59 GMT" item 3), on the audit recorded in LG-1967 and the lead's merge: #1408, squash commit 5707373e9cd9304a9ce78c737ed92bc0e8aec5c2, committer date 2026-10-29T20:33:42Z; ledger LG-1967.)

#### SL-1962 — WK-1178 fix slice (S1c) — FD-1951: the CREATEROLE route and the five same-class mediums, red first (PL-1927's S1c)

```yaml
id: SL-1962
family: slice
title: WK-1178 fix slice (S1c) — FD-1951: the CREATEROLE route and the five same-class mediums, red first (PL-1927's S1c)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-10-29
owner: lead
tree: eb64354f72876db075b3edbc3dfee2d02308d864
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1951, LG-1964, FD-1963, FD-1965, PL-1927]
```

FD-1951's fix: the application refuses to start on a login role that reaches the owner by CREATEROLE or ADMIN OPTION, with the five same-class mediums closed, each red first, and the red table in the slice ledger. Slice S1c of PL-1927; the carried membership strip is FD-1963 and the seed-fixture defect the gate met is FD-1965.

(Minted 2026-10-29 from working id 8266, on the lead's brief (lead 29) under the grant "2026-10-29 14:30:58 GMT" (S1c's gate stands) and the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1964, findings FD-1963 and FD-1965; executed on branch `draft/s1c-fd1951`.)

(Closed 2026-11-03 as a Slice, by the auditor's closing acts on the lead's instruction (the maintainer's ruling, to-lead "2026-11-03 15:36:59 GMT" item 3), on the audit recorded in LG-1964 and the lead's merge: #1405, squash commit 7ceff4a16829c63f20f0cdbb56fafae22657c1ab, committer date 2026-10-29T17:14:58Z; ledger LG-1964.)

#### SL-1948 — WK-1178 fix slice (S1b) — FD-1729 part 2: the startup refusal, the tamper proof and the exact grant map (PL-1927's S1b)

```yaml
id: SL-1948
family: slice
title: WK-1178 fix slice (S1b) — FD-1729 part 2: the startup refusal, the tamper proof and the exact grant map (PL-1927's S1b)
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-26
owner: lead
tree: 54e0fca083628964aa1227c0ada467d3d7b3a379
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1729, FD-1951, LG-1947, RS-1949, OQ-1950, PL-1927, PL-1769, SL-1942, SL-1771]
```

FD-1729's second part: the application refuses to start on a role holding more than the exact grant map, with the trigger-tamper proof and the exact grant map, with the red tests and their red table in the slice ledger. Slice S1b of PL-1927; the CREATEROLE and ADMIN OPTION routes it leaves open are FD-1951.

(Minted 2026-10-26 from working id 8258, on the maintainer's (by delegation) entry "2026-10-26 11:29:13 GMT" (`to-lead.md`) (the S1b gate stands and the mint path is opened); ledger LG-1947, audit RS-1949, open question OQ-1950, residual finding FD-1951; executed on branch `draft/s1b-fd1729`.)

#### SL-1773 — WK-1178 fix slice — FD 8097: a scalar one-row GLM predict for model_call, bit-identical to the polars path

```yaml
id: SL-1773
family: slice
title: WK-1178 fix slice — FD 8097: a scalar one-row GLM predict for model_call, bit-identical to the polars path
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-17
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 9469721db3d26480824cc1d715da2ec4ca9044d0
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1772, SL-1543, SL-1274, SL-1341]
```

On the maintainer's ruling of 2026-10-17 20:48:15 BST (the SL-1543 diagnosis accepted), item 2: fix (A) as its own small slice. FD 8097 (HIGH, WK-1178): a `model_call` to a GLM costs ~16.9 ms/quote through a one-row polars `collect` in `resolve_factors` (8.6× main), on the production `/score` and batch paths, NFR-489-relevant, blocking G2. `_GlmScorer.predict` (`packages/pricing-core/src/pricing_core/rating/runtime.py:822` on `9469721d`) gets a scalar one-row path with no polars frame; `predict_glm` stays for batches. Proof: a parity test, red first, asserting exact `==` of every predicted value against the polars path over the demo goldens and the seed's dislocation portfolio quotes, with the same `PredictionError` codes on the refusals; a diagnostic per-quote timing, printed, never asserted. `float` return and Decimal composition unchanged. (B), (D) and (E) are refused; (C) runs as data only. Gate on a free slot after the proof pair. SL-1543 keeps B4, waits for this merge, then re-merges and re-gates SOLO. Plan: `PL-1772`. Ledger: LG 8100, filed by the executor at build. *(Cut 2026-10-17 under working id 8099, reserved by the lead.)*

(Activated 2026-10-17 as WK-1178's FD 8097 fix slice, on the maintainer's "plan + GO now" (2026-10-17 20:48:15 BST, ruling item 2), with `PL-1772` activated in the same commit.)

Minted 2026-10-17 from working id 8099 on the maintainer's re-allocation (to-lead 2026-10-17 21:30:18 BST).

#### SL-1806 — WK-1178 fix slice — FD-1799: Banding and Grouping slugs typed `Slug`, a bad slug refused 422 at POST (FR-101, FR-108, FR-98, FR-105, FR-451)

```yaml
id: SL-1806
family: slice
title: WK-1178 fix slice — FD-1799, Banding and Grouping slugs typed `Slug`, a bad slug refused 422 at POST (FR-101, FR-108, FR-98, FR-105, FR-451)
status: closed  # draft → active → closed | retired (§1.2a)
created: 2026-10-18
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 8ac6290b63a27a3161f447259bf58d215e6e5837
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1805, SL-1734, SL-1758, FD-1384]
```

On the maintainer's entry "2026-10-18 03:02:03 BST — Maintainer: #1331 — attribution correction ACCEPTED; fix (A) now; FD 8102 carries (C) with a deadline; the process line ADOPTED" (`to-lead.md`), item 3: FD-1799's (filed in D21) close. `Banding.slug`, `Grouping.slug` (`packages/model-schema/src/model_schema/modelling.py:407`, `:557` on `8ac6290b`) and the two proposal request slugs (`backend/src/app/api/models.py:250`, `:254`) are typed `Slug` (`refs.py:62`, the `00` §4.2 ID-3 / §4.3 grammar). `POST /bandings`, `/groupings`, `/bandings/propose` and `/groupings/propose` refuse a bad slug with 422 `VALIDATION_FAILED`, `errors[].field` `slug`, `errors[].code` `STRING_PATTERN_MISMATCH`. That code is named in a dated `02` §5.1 amendment first. The contracts are regenerated. There is one red-first API test per route. `check_banding` (`bandings.py:590`) is unchanged. MEDIUM; **due before the P2 code freeze, Wed 4 Nov 2026**. Work-plan delta PL-1805 (DP-1: an already-stored bad slug, census first; DP-2: FD-1799's compile-error limb). Ledger LG-1807. Activation: the maintainer's one-line GO. *Activated 2026-10-18 on the maintainer, to-lead 2026-10-18 04:42:19 BST (GO; DP-1 (a) with Task 0 in two limbs, (c)/(d) refused; DP-2 (i), the named compile error stays FD-1799's residue, WK-1178, due before the P2 close; the WF-699 demo must pass in this slice's gate).*

#### SL-1810 — WK-1178 fix slice — FD-1803: a rate table refuses a non-finite decimal (NaN, sNaN, ±Infinity) as a named FR-234 issue, never a 500

```yaml
id: SL-1810
family: slice
title: WK-1178 fix slice — FD-1803: a rate table refuses a non-finite decimal (NaN, sNaN, ±Infinity) as a named FR-234 issue, never a 500
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-18   # filed 2026-10-17 under working id 8108; minted 2026-10-18 as SL-1810
owner: planner                   # cut by the planner; lead dispatches (active)
tree: 9469721db3d26480824cc1d715da2ec4ca9044d0
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1809, SL-1543, FR-234]
```

The fix of FD-1803 (filed in D21; HIGH, owner WK-1178), planned in PL-1809. `Decimal(raw)` in `packages/pricing-core/src/pricing_core/rate_tables/operations.py` `_value_issue` (:307) catches only `InvalidOperation`, so `"NaN"`, `"sNaN"`, `"Infinity"` and `"-Infinity"` parse: an unbounded or one-sided column stores them, and a NaN against a bound raises an uncaught `InvalidOperation` (a 500). **Scope, exactly:** one finite check (`Decimal.is_finite()`), before the bounds compare, at `_value_issue` (:307, which every save path runs: import, seed, bulk operations, manual edits) and at `_index_rows` (:393, the diff path), returning FR-234's existing `OUT_OF_BOUNDS` with the message `value '<raw>' for key <key> is not a finite decimal number`; :311's "is not a decimal number" stays for a string that does not parse. **Spec first:** FR-234 says nothing about finiteness, so its dated amendment ("every value is a finite decimal", wording verbatim in PL-1809) is the slice's first hunk, and the code follows; spec, tests and code land as one commit on main (the maintainer, "2026-10-17 22:56:37 BST", Correction 3). Red first in `packages/pricing-core/tests/test_rate_table_operations.py`: the four strings refused on unbounded, one-sided and bounded columns, and NaN with bounds a named issue, not an exception. No contract, route or migration change. The committed seed/demo tables hold no non-finite value (PL-1809's census: 18 files, 3552 cells, 0). Gate: one full gate on a free slot after SL-1543 merges. Ledger LG-1811, filed by the executor.

(Activated 2026-10-17 as WK-1178's FD-1803 fix slice, on the maintainer's ruling "2026-10-17 22:51:59 BST — Maintainer: FD 8106 → HIGH (verified by me); its own fix slice in P2, scheduled after the G2 path" (`to-lead.md`): "FIX: its OWN small slice in P2 (before the 4 Nov code freeze), planned + GO'd now, gated AFTER the G2 path (SL 8099 → SL-1543)". Plan PL-1809, activated in the same commit; re-cut spec-first before merge on the maintainer's "2026-10-17 22:56:37 BST" confirmation.)

(Closed 2026-10-18 as a Slice on a clean audit at 7e3b5098 (findings A1 to A4; the lead's verdict "2026-10-18 12:16:55 BST" in `from-lead-2026-10-09.md`): A1 fixed in LG-1811, A2 ruled into the slice by the maintainer ("2026-10-18 12:18:08 BST" in `to-lead.md`) and delivered as test-only commit d2e0fcaa; audit and window results written in LG-1811 (minted 2026-10-18 from working id 8109). MERGE-ACK: not yet given.)

#### SL-1888 — WK-1178 fix slice — FD-1887: a static guard, every test that reaches the freMTPL2 data carries the data-present guard

```yaml
id: SL-1888
family: slice
title: WK-1178 fix slice — FD-1887: a static guard, every test that reaches the freMTPL2 data carries the data-present guard
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-25   # drafted 2026-10-22 under working id 8195; minted 2026-10-25 as SL-1888
owner: executor                  # dispatched by the lead (active)
tree: 71e481fa5d240ed366cd80c1a8c6cf6cd1d918d5
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1887, LG-1889]
```

The remedy of FD-1887 (LOW-MEDIUM, owner WK-1178), ordered by the maintainer's entry "2026-10-22 18:19:23 BST — Maintainer: #1361 CI red (2 freMTPL2 tests without the data guard): the fix plan ACCEPTED; a STATIC guard as an FD" (`to-lead.md`): `examples/fremtpl2/data` is fetched and gitignored, CI never has it, and #1361's two WF-701 journey tests read it through a helper chain with no path literal in the test. **Scope, exactly:** one DB-free test file, `tests/test_fremtpl2_data_guard.py`, which reads each test file's AST, takes per test function the closure of what it reaches inside its file, and fails naming `file::test` when that closure reaches the data (a `fremtpl2/data` literal, a `"data"` path joined to a freMTPL2 file, a module-level alias of the data directory, or a reader derived from `examples/fremtpl2/*.py`) and carries no guard (an `if … .exists…: pytest.skip(…)`, a `skipif` naming `.exists`, or a `DATA_DIR` redirect to synthetic files). No requirement id is claimed. **Order:** merges after #1361 (SL-1711), then re-merges `main` and re-runs the guard so it covers `backend/tests/test_wf701_journey.py`. Ledger `LG-1889`.

(Activated 2026-10-22 as WK-1178's FD-1887 fix slice, on the lead's brief `brief-exec-8194-2026-10-22.md` under the 18:19:23 entry above. Working ids 8194 (FD), 8195 (this row) and 8196 (LG) were minted 2026-10-25 as FD-1887, SL-1888 and LG-1889.)

#### SL-1854 — WK-1178 fix slice — FD-1838: the deployment switch's channels carry the gate slot's name, so a concurrent subscriber is not counted in the PREPARE quorum

```yaml
id: SL-1854
family: slice
title: WK-1178 fix slice — FD-1838: the deployment switch's channels carry the gate slot's name, so a concurrent subscriber is not counted in the PREPARE quorum
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-22   # filed under working id 8170 (lead-reserved in eta.md); minted 2026-10-22 as SL-1854
owner: executor                  # cut by the lead as a Work-plan delta row (Lean P2 L5); lead dispatches (active)
tree: f3462d8fc1336dc4583fe8a7af92fed399993a55
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1838, WK-674, SL-1711, LG-1855]
```

The fix of FD-1838 (MEDIUM, owner WK-1178), a Work-plan delta row under WK-1178 (Lean P2 L5): PUBLISH's receiver count is the PREPARE quorum (`prepare_round` in `backend/src/app/platform/deployment_switch.py`) and counts subscribers on the whole Redis server, so a second process on the same channel is a receiver that never acknowledges. **Scope, exactly:** one helper `switch_stack(environment, tenant_id)` that builds the stack prefix for both of its callers (`backend/src/app/main.py`, `backend/tests/test_deployment_switch_http.py`) and appends `basename($GIP_GATE_SLOT)` when the variable is set, through `RedisSwitch`'s existing `stack` argument; a process with no slot (production) is unchanged. Red first: a test with a foreign subscriber on the unsuffixed channel. Gate scripts and `scripts/run-small.sh` already export `GIP_GATE_SLOT` and are not changed. The ledger is `LG-1855`.

(Activated 2026-10-22 on the maintainer's (by delegation) entry "2026-10-22 15:43:10 BST — Maintainer: SPEED MEASURES …" item 2 (`to-lead.md`): FD-1838 prioritised, built red-first, the remedy as reserved at "2026-10-21 21:13:34 BST". MERGE-ACK: not yet given.)

*Correction: merged as #1363, squash 6753c495, 2026-10-22T20:41:15Z (gh); correction 2026-11-05 by aud-sl1854 on to-lead "2026-11-05 09:37:04 GMT".*

Closed 2026-11-05 on its slice audit (LG-1855 Audit section, the lead's adoption) and FD-1838's close; to-lead "2026-11-05 09:43:14 GMT" (the maintainer's status line).

#### SL-1928 — WK-1178 fix slice (S2) — FD-1610 limb 2: the feature_map keys a model_call drops are traced, then refused when they feed a required input

```yaml
id: SL-1928
family: slice
title: WK-1178 fix slice (S2) — FD-1610 limb 2: the feature_map keys a model_call drops are traced, then refused when they feed a required input
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-10-26               # drafted 2026-10-25 under working id 8244
owner: lead
tree: 3ffdbe3f787c195e43ebd3f8ae6a17143777d2e8
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1610, LG-1929, RS-1930, PL-1927, OQ-1931]
```

FD-1610's second limb: `TraceStep.dropped_inputs` records the `feature_map` names a `model_call` drops (d), then `MODEL_CALL_REQUIRED_INPUT_ABSENT` refuses a dropped key that feeds a required input (c) (FR-222 and FR-240, as amended). Slice S2 of PL-1927.

(Minted 2026-10-26 from working id 8244, on the maintainer's (by delegation) entry "2026-10-25 22:43:58 GMT" (one `SL-` row per slice, minted in the slice's PR); ledger LG-1929, audit RS-1930, the N2 open question OQ-1931; executed on branch `draft/s2-fd1610`.)

#### SL-1857 — WK-1178 slice C — PL-1856: FR-6, FR-109 and FR-110 dated clauses (docs only)

```yaml
id: SL-1857
family: slice
title: WK-1178 slice C — PL-1856, the FR-6, FR-109 and FR-110 dated clauses (docs only)
status: closed                   # draft → active → closed | retired (§1.2a) — closed 2026-10-22 at the mint
created: 2026-10-22   # filed under working id 8164; minted 2026-10-22 as SL-1857
owner: executor
tree: f3462d8fc1336dc4583fe8a7af92fed399993a55
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1856, FD-1723, FR-6, FR-109, FR-110]
```

Slice C of `PL-1856` (WK-1178's dated delta on FD-1723's residual limbs). Docs only: a dated amendment under FR-6 (`00-overview.md`: the per-artifact producing-Job id built, the shared `provenance` object and its UI not, carried to §14), under FR-109 (`02-modelling.md`: accepted with reason, the finer-level view carried to §14) and under FR-110 (`power(k)` struck, a required θ in the R/MASS `glm.nb` form), per the maintainer's entry "2026-10-22 16:02:49 BST" rulings 1, 3 and 6.

(Activated 2026-10-22 on the maintainer's "2026-10-22 16:02:49 BST — Maintainer: PL 8162 (FD-1723's residual limbs) ACCEPTED; …" ("GO: slice C now"), with `PL-1856` made `active` by L1 in this slice's PR. Minted 2026-10-22 as SL-1857 from working id 8164, with its ledger LG-1858 from working id 8165 and its plan PL-1856 from working id 8162. Closed 2026-10-22 at the mint as a docs-only slice, the audit and merge-ack being recorded in LG-1858.)

#### SL-1878 — WK-1178 fix slice — FD-1852: a dataset-scoped grant reaches the dictionary, rule-set and acknowledge writes (held-anywhere route gate), and a permanent route-scope guard

```yaml
id: SL-1878
family: slice
title: WK-1178 fix slice — FD-1852: a dataset-scoped grant reaches the dictionary, rule-set and acknowledge writes (held-anywhere route gate), and a permanent route-scope guard
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-25                  # drafted 2026-10-22 under working id 8185; minted 2026-10-25 as SL-1878
owner: planner                   # cut by the planner; lead dispatches (active)
tree: 71e481fa5d240ed366cd80c1a8c6cf6cd1d918d5
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1877, FD-1852, FD-1853, RL-1849, SL-1736, FR-343, FR-345]
```

The fix of FD-1852 (MEDIUM, LATENT: no P2 API creates a scoped grant), planned in PL-1877 and ruled by the maintainer's entries "2026-10-22 17:38:11 BST" (DP-0 to DP-3, GO) and "2026-10-22 17:46:43 BST" (re-rated; the slice continues). `requires(permission, held_anywhere=True)` admits a holder under any scope and never counts; the dictionary, rule-set and acknowledge services load the Dataset, check the permission on it (`SCOPE_DENIED`), then count (FR-452). `06` FR-345 gains the dated order clause and FR-343 a pointer. New: `backend/tests/test_dataset_scoped_writes.py` (13 red at base) and `backend/tests/test_route_scope_guard.py` (two predicates, `ROUTE_SCOPES`, an owned `KNOWN_SCOPE_GAPS`). **Task 4 (the rule-set route) is carried to the follow-on SL 8192 (ledger LG 8193), which activates when SL-1736 merges** (the maintainer, "2026-10-22 18:16:19 BST"); until then the rule-set route is a `KNOWN_SCOPE_GAPS` row owned by SL 8192 and its four tests are strict xfails. Ledger LG-1879.

#### SL-1860 — WK-1178 slice A — PL-1856: glum family translation, NB deviance and θ boundary, GLM direction check

```yaml
id: SL-1860
family: slice
title: WK-1178 slice A — PL-1856, the glum family translation, the NB deviance, the θ boundary and the GLM direction check
status: closed                   # draft → active → closed | retired (§1.2a) — closed 2026-10-22 at the mint
created: 2026-10-22   # filed under working id 8166; minted 2026-10-22 as SL-1860
owner: executor
tree: 31e03c8ebd3c37b0e42b658b82775339fa95fb19
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1856, FD-1723, FR-89, FR-110]
```

Slice A of `PL-1856` (WK-1178's dated delta on FD-1723's residual limbs): FR-110 (glum family-name translation for all seven `GlmSpec.family` members, the negative-binomial θ declared and required, the NB deviance) and FR-89 (the GLM direction check, `GlmDiagnostics.monotonicity` and `monotonicity_omitted`), with the model-spec builder's θ input. Code, tests, and the FR-89 and FR-110 spec amendments.

(Activated 2026-10-22 on the maintainer's "2026-10-22 16:02:49 BST — Maintainer: PL 8162 (FD-1723's residual limbs) ACCEPTED; …" (slices C, then A, then B). Minted 2026-10-22 as SL-1860 from working id 8166, with its ledger LG-1861 from working id 8167. Closed 2026-10-22 at the mint: the audit is closed on RS-1862, RS-1863 and the lead's 17:58:43 BST verification, recorded in LG-1861; the merge-ack is the lead's, at the merge.)

#### SL-1873 — WK-1178: FD-1872, the switch slot-namespace test names a synthetic slot

```yaml
id: SL-1873
family: slice
title: WK-1178 — FD-1872, the switch slot-namespace test names a synthetic slot (test only)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-10-23   # drafted 2026-10-22 under working id 8200; minted 2026-10-23 as SL-1873
owner: executor
tree: 1fe82ee673cc8aef2bd3e70b81b8304059fccbc1
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1872, FD-1838, LG-1874]
```

Test-only fix of FD-1872 (owner WK-1178): `backend/tests/test_deployment_switch_slot_namespace.py` names a per-run synthetic slot instead of the real `/tmp/slots/gate-1` and `gate-1b`, whose server-wide Redis channels a paired gate shares. Product code is not touched. Ledger `LG-1874`; authority the maintainer's entry "2026-10-22 23:42:23 BST" item 1 (`to-lead.md`).
(Closed 2026-10-23 as a Slice by the executor's closing acts (LG-1874, minted from working id 8201), on the audit RS-1875 (aud-8199, `origin/main...4c9be06d`, proposed CLEAN) and the lead's verdict, the from-lead log entry "2026-10-23 00:27:17 BST Lead 26: aud-8199 PROPOSED CLEAN … VERDICT (lead): CLEAN"; the gate of record is the full gate-1 run at `ca4bf5c1` (START "GATE START ca4bf5c1bab9b547afaefcde81be4765f7aca8a6 gate-1 Fri Oct 23 10:14:17 BST 2026", "END 2026-10-23T10:33:11+00:00 3.77 3.08 3.43"): pytest `13 failed, 6738 passed, 21 skipped, 147 warnings in 3126.69s (0:52:06)`, the 13 the eight-file docs-audit set on the slice's own working ids (audit-docs `FAILED (1)` = check 31, the gap between 1859 and 8199); frontend `Test Files  129 passed (129)`, `Tests  817 passed (817)`, build rc 0; demo `wf-699` rc 0. The gate STANDS for the code under 1(f), the maintainer's entry "2026-10-23 11:33:52 BST" (`to-lead.md`). Merge ACK pending: the slice's PR opens at its id turn, and the ledger's MERGE-ACK line is added at the merge.)

#### SL-1913 — WK-1178 rehearsal slice — the full PL-1544 rehearsal checklist (rows 0–9 and PL-1912's row 6b) on the exit tree, Mon 9 Nov 2026

```yaml
id: SL-1913
family: slice
title: WK-1178 rehearsal slice — the full PL-1544 rehearsal checklist (rows 0–9 and PL-1912's row 6b) on the exit tree, Mon 9 Nov 2026
status: closed                     # draft → active → closed | retired (§1.2a)
created: 2026-10-25
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: ff976406f1bf133cfe040d2c44d383011503988a
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-1912, PL-1544, LG-1841, SL-1711]
```

One full run of `PL-1544` §"Rehearsal checklist", rows 0 to 9 as written there (row 6, the browser path `SL-1711` waived, included), plus row 6b, the WF-701 browser check that PL-1912 adds, on `main` at the exit tree on Monday 9 November 2026; order 0–6, 6b, 7–9. Cut as one WK-1178 slice by the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)", line 6 (E2), in the CLAUDE.md §14 plan review before the 12 Nov exit demo. Its ledger LG-2107 records each row's command, output and tree; WF-701's timing lines are an observation with no budget (PL-1912 E1 item 3). No code, spec or plan file changes. **Activation needs:** PL-1912 minted; the exit tree named by the lead; no gate slot held and no other run on the box (row 1); the lead's GO. *(Row cut 2026-10-25 by the planner in PL-1912; working ids SL-1913 and LG 8226 reserved by the lead in `eta.md`.)*

*(Dated correction, 2026-11-04, docs batch 9, by the auditor, on to-lead "2026-11-03 15:40:02 GMT" ruling (2), "SL-1913 rehearsal Mon 16 Nov accepted", found by plan-sl1913 and verified by the lead: SL-1913's rehearsal is **Mon 16 Nov 2026**, not Mon 9 Nov, by PL-1912's dated delta of 2026-11-03 (`docs/plans/PL-01912-…`, the delta line at `:224-247`) following the user's calendar move of "2026-11-03 15:38:58 GMT" (code freeze Tue 10 Nov, P2 exit demo Wed 18 Nov). The heading at `:3419`, the `title:` and this paragraph stay as written; this line governs.)*

*(Dated 2026-11-05, docs batch 12, by the executor, on to-lead "2026-11-05 22:04:05 GMT" item (4) (the review draft's P8, P10, P11). **Date:** the rehearsal is **Mon 16 Nov 2026**; the heading, the `title:` and the body above still read Mon 9 Nov as written, and this line and the correction above govern (the roadmap's re-date line of 2026-11-05, which leaves the rehearsal on Mon 16 Nov). **FR-432's compose-run seed row:** the clause "a working stack with seeded demo data" was not re-evidenced when SL-1689 merged (#1435, `LG-2017`'s "Seed clause carried (FR-432)": "0.7 the seed over the compose ports" is carried to this slice), and **no row of `PL-1544` takes it**: rows 0 to 9 run `scripts/demo.py --journey wf-699`, which starts its own API; `grep -n -i compose` filtered by `seed|port` over `PL-1544` prints one line (DP-b1, `:478`), not a row, and over `PL-1912` two lines (row 6b and its SSH port-forward note), neither of which seeds the compose stack. A row that runs the seed over the compose ports is owed to this slice's plan before its GO. **The demo's public fetch:** the freMTPL2 fetch is one host (OpenML's 503 stopped a gate on 2026-11-05); its demo-day owner is **the rehearsal's seat** (this slice's executor). The sha-pinned cache that would remove the single point is a process-backlog row, not this line.)*

*(Dated 2026-11-06, docs batch 12, by the executor, on to-lead "2026-11-06 01:24:04 GMT" item (4): **this slice's seat seeds the demo host by digest** from `~/gi-pricing-plan.local/data/fremtpl2/` before Mon 16 Nov 2026, and **the rehearsal runs with OpenML treated as absent**; `fetch` stays the fallback and its sha256 pin the check (`fetch.py` accepts a present file only if `_digest` equals the pin, so a seeded copy cannot be different data). **The demo's public fetch (P10) stops being a process row and is closed by this line**; it supersedes the 2026-11-05 line above on that point only (the owner it names, the rehearsal's seat, is the one that seeds). Evidence: the demo of 2026-11-06 01:20 failed at the fetch, `fetch.py` `IncompleteRead` after 122441 of about 36 MB, and `api.openml.org` did not answer in 25 s at 01:22; ruled NOT RUN (a third party), not RED.)*

*(Dated 2026-11-09, docs batch 31, by the executor, quoting the user's order relayed in to-lead "2026-11-09 14:58:57 GMT" (the maintainer's entry), verbatim: "move them: move the work forward". **Date:** the rehearsal is **Tue 10 Nov 2026**, on this box, on the frozen tree, after the GO. The heading, the `title:` and the body above (Mon 9 Nov), and the lines above that name Mon 16 Nov, stay as written; this line governs.)*

*(Dated 2026-11-06, docs batch 13, by the executor, on to-lead "2026-11-06 01:24:04 GMT" item (3) and the lead's log of 2026-11-06 04:15:32: **the gate template now carries the digest seed**, and its first full gate proof is H's (`~/gi-pricing-plan.local/scratch/slh-gate/gate/gate.log`, END 04:14:47, seeded demo PASS in 1523 s). The seed block was proved red on a corrupted copy and on a changed pin before it was used (lead's log, 2026-11-06 01:28:00; `scratch/gate-template/gate-template.sh`). This adds to the 2026-11-06 line above and changes none of it: the rehearsal's own seeding of the demo host stays this slice's seat's.)*

*(Dated 2026-11-09 (written 09:46:29 GMT, reworded the same day after the ruling named below), by the executor: `status` `draft → active` (`document-ids.md` §1.6, SL row: the lead dispatches). Authority: the maintainer's entry to-lead "2026-11-09 09:30:15 GMT", word (1), "SL-1913 Phase A may start now", **withdrawn** by the ruling to-lead "2026-11-09 09:52:39 GMT" (Phase A = (b)): CLAUDE.md §13 (Lean P2 L1) allows no activation PR for this slice, so this change is **not** a PR of its own. It stays on branch `docs/sl1913-activation-2026-11-09`, unmerged, as the first commit of the rehearsal's own branch, and reaches `main` in the one PR after Mon 16 Nov 2026 that carries this row change, `LG-2107` with the maintainer's GO quoted, and the rehearsal results. Ledger `LG-2107` is born with this commit (to-lead "2026-10-25 21:07:44 GMT" (i), `PL-1912`). The heading's date and the 2026-11-04 correction above are unchanged: the rehearsal is Mon 16 Nov 2026.)*

*(Closed by a dated line, 2026-11-09, by the executor, on the lead's adoption of the audit at from-lead "2026-11-09 22:05:11 GMT" and common brief item 42: `status` `active → closed`. The audit is in `LG-2107`'s Audit section (aud-sl1913, 2026-11-09 22:05 GMT), whose verdict reads: "CLEAN on every result and every guard; NOT-CLEAN on two record-form items only (N1, N2), neither touching a result the executor recorded". The lead's adoption reads: "audit ADOPTED; every result and guard CLEAN; N2 (FD 8422 essay) fixed before the mint; N1 (rc= not last line on some logs) waived for this slice with a process row; O1 (row 5 states NFR-529 against 1444 s) added. Close follows." The close commit is this PR's; `LG-2107` is `closed` by the same commit. The working ids LG 8226, FD 8421 and FD 8422 were minted as LG-2107, FD-2108 and FD-2109 in this PR's mint commit.)*

#### SL-1976 — WK-1178 hotfix slice — the CI MinIO image guard pins the tarball sha256 and accepts the config or the manifest Id (FD-1975)

```yaml
id: SL-1976
family: slice
title: WK-1178 hotfix slice — the CI MinIO image guard pins the tarball sha256 and accepts the config or the manifest Id (FD-1975)
status: closed                    # draft → active → closed | retired (§1.2a)
created: 2026-11-03
owner: lead
tree: fae34e127753ad5c43b4381c49a1136bd422479a
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1975, LG-1977]
```

The `.github/workflows/python.yml` Start MinIO step checks the release asset's sha256 before `docker load` and accepts the loaded image Id if it equals the config digest or the manifest digest, because the containerd image store reports the manifest digest; FD-1975 (every `python.yml` run failed at the minio stage) is found and fixed in this slice. One workflow file, no code.

(Minted 2026-11-03 from working id 8294, on the maintainer's GO "2026-11-03 15:56:18 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1977 (working id 8295), finding FD-1975 (working id 8293); executed on branch `sl-8294-ci-minio-guard`.)

*(Closed 2026-11-09, docs batch 28, by the executor, on the maintainer's "2026-11-09 10:12:52 GMT" entry (`to-lead.md`, a local channel file): this row read `active` after its merge. PR #1417 merged as squash `5a9e47c5d72bb9e7e03438b93fbf269c8015322c` (2026-11-03T16:59:03Z), and FD-1975 was closed in place the same day by the auditor on "2026-11-03 17:29:18 GMT", with main's push `python` run 41679694232 at `5a9e47c5` completed `success`. The slice's evidence is that close; its ledger LG-1977 is not touched by this line.)*

#### SL-1987 — WK-1178 slice — FD-1974's ten carried a11y lows (NFR-463) on the WK-675 surfaces, red first

```yaml
id: SL-1987
family: slice
title: WK-1178 slice — FD-1974's ten carried a11y lows (NFR-463) on the WK-675 surfaces, red first
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-03
owner: lead
tree: a966ed45933831ec1706678b63d8fa19141c8e2b
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1974, LG-1988, PL-1927]
```

The frontend fixes for the ten carried NFR-463 lows of FD-1974 on the WK-675 surfaces (PL-1927 row 7, S5): each testable low is fixed red-first; L-2, L-7 (bool) and L-10 (sandbox) are static-only and evidenced in LG-1988; rendered focus and announcements go with OQ-1960. Frontend only; no spec change.

(Minted 2026-11-03 from working id 8288, on the maintainer's GO "2026-11-03 15:52:04 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1988 (working id 8289), finding FD-1974; executed on branch `sl-8288-fd1974-a11y-lows`.)

#### SL-2005 — WK-1178 slice — FD-2001's fix: `scripts/bench-rating.py --http` serves the application a least-privilege DSN and seeds with the owner DSN (`--serve-dsn`)

```yaml
id: SL-2005
family: slice
title: WK-1178 slice — FD-2001's fix, scripts/bench-rating.py --http serves the application a least-privilege DSN (--serve-dsn)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-04
owner: lead
tree: da219505e1a5bde19256d66dad5c0a04dbd4d4c2
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-2001, FD-1729, PL-2004, LG-2006, NFR-489, FR-44]
```

`scripts/bench-rating.py --http` serves the application a least-privilege DSN (`--serve-dsn`, default `GIP_TEST_APP_DATABASE_URL`) and keeps the owner DSN for `_seed` and `_measure_fetch`, so the harness drives the platform as shipped (FD-2001, planned in PL-2004 row SL-2005); NFR-489 is the requirement the harness measures, FR-44 the refusal it now honours. FD-2001 closes at the merge (the auditor's closing act, A8).

(Minted 2026-11-04 from working id 8317, on the maintainer's GO "2026-11-04 16:42:29 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); plan PL-2004 (working id 8316), ledger LG-2006 (working id 8318); executed on branch `sl-8317-fd2001-serve-dsn`.)

#### SL-2011 — WK-1178 slice — FD-1482 limb (a), RL-1483 item 1: the `Permission` column on every §5.1 REST row of the seven module specs

```yaml
id: SL-2011
family: slice
title: WK-1178 slice — FD-1482 limb (a), RL-1483 item 1, the Permission column on every §5.1 row
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-05
owner: lead
tree: f331678f4152c964d06446195d435091e72e027c
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1482, RL-1483, LG-2012, OQ-2013, OQ-2014, OQ-2015]
```

Docs only. Every §5.1 REST table in `docs/specs/01`–`07` gains a fourth column `Permission`, filled on every row; a multi-method row splits to one row per method; `06`'s blockquoted `| Route | Requires |` table is folded into `06` §5.1's column (RL-1483 item 1). The `04` and `05` tables are a named widening of RL-1483's five (ledger LG-2012, Scope). The permissions of routes not yet built are proposals, raised as OQ-2013 (`04`), OQ-2014 (`05`) and OQ-2015 (`06`'s unbuilt routes). Limb (b), the pin, waits on LAST-2's `table_rows` and is not this slice's. FD-1482's closing acts are the auditor's.

(Minted 2026-11-05 from working id 8361, on the rulings to-lead "2026-11-05 12:14:32 GMT" and "2026-11-05 15:59:27 GMT" (4), with the mint tool of record `mint-repoint.py`; ledger LG-2012 (working id 8362), open questions OQ-2013, OQ-2014 and OQ-2015 (working ids 8363, 8364, 8365); the finding raised for it is still working id 8366 and has no id yet; executed on branch `sl-8361-permission-column`, unpushed.)

*(Dated note, 2026-11-08, docs batch 19, by the executor, on to-lead "2026-11-07 23:41:47 GMT": the finding this line calls working id 8366 is minted as FD-2079 (SL-2080, #1460). The line is not edited.)*

#### SL-2020 — WK-1178 slice — FD-1648 limbs (i) and (ii): a write never lands a rate-table cell the engine cannot read

```yaml
id: SL-2020
family: slice
title: WK-1178 slice — FD-1648 limbs (i) and (ii), a write never lands a rate-table cell the engine cannot read (FR-234)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-05
owner: lead
tree: 81dc64af871320c3780f767305fd01c8ede0b501
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1648, FD-1767, FD-1780, FD-1781, PL-2019, LG-2021]
```

Every path that writes a rate-table cell value checks it against the rating engine's expression parser before commit and refuses the whole write, naming the first refused cell, with `RATE_TABLE_CELL_UNPARSEABLE` (FR-234, `03` §5.2); compile and score carry the same code as a backstop (FR-240), and a value the platform computes is written in fixed point. `FD-1767`, `FD-1780` and `FD-1781` are closed by it and `FD-1648` gains its line, per `PL-2019` section "R1, SL-2020" (plan of record; the other cut, SL-2038, is R2's). Its ledger is `LG-2021`.

*(Closed by a dated line, 2026-11-06, docs batch 12, by the executor, on to-lead "2026-11-05 22:04:05 GMT" item (5) and common brief item 42: this row read `active` after its merge, **#1436 (`5e5c83f7d4a4`, 2026-11-05)**. The audit is filed in `LG-2021`'s Audit section (aud-slr1, 2026-11-05) and was adopted by the lead and accepted by the maintainer (to-lead "2026-11-05 16:14:12 GMT": A9 met with a departure, **A11 open on run 3**). Run 3 then PASSED (`LG-2021` `### Gate`: `demo.py --journey wf-699 --no-compose` rc 0, 1526 s of the 2400 s cap, dislocation #1 568 s), which discharges A11's demo half. Nothing holds the row open. **FD-1648 stays open for limb (iii) (score-time behaviour); that is its own record, not this slice's.**)*

#### SL-2023 — WK-1178 slice — FD-1748 and FD-1800: the FR-1530 test awaits the lazy chunk

```yaml
id: SL-2023
family: slice
title: WK-1178 slice — FD-1748 and FD-1800, the FR-1530 test awaits the lazy chunk
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-05
owner: lead
tree: e6cdcd15c72ad85d293d58072a31740bb1cc49bf
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1748, FD-1800, FR-1530, PL-2022, LG-2024]
```

Test only, no spec change. In `frontend/src/views/__tests__/RatingDesignView.test.ts`, the `beforeAll` awaits the dynamic import of `DagDesigner.vue` that the view's `defineAsyncComponent` loads, so a `findBy` waits for the draw and never for the chunk import (FR-1530's test). No timer is changed. `FD-1748` and `FD-1800` close at the merge (the auditor's act), per `PL-2022` section "SL-2023". Its ledger is `LG-2024`.

*(Closed 2026-11-05 by the audit commit of the slice's PR, on the lead's adoption of aud-slf, from-lead "2026-11-05 16:23:45 GMT"; the row read `active` at the mint head a93b1cdf.)*

#### SL-2026 — WK-1178 slice — FD-1384: `FactorCreate.slug` takes the Factor grammar at the write boundary

```yaml
id: SL-2026
family: slice
title: WK-1178 slice — FD-1384, FactorCreate.slug takes the Factor grammar at the write boundary (FR-83)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-05
owner: lead
tree: 07fba0f4065b12c8475fa8727bd195b497b32dc2
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1384, FD-1799, RL-1383, FR-83, FR-209, PL-2025, LG-2027]
```

`POST /api/v1/factors` refuses a slug outside the Factor pattern (`00` §4.3): 422 `VALIDATION_FAILED` naming `slug` (FR-83); a stored slug is never re-validated on read (FR-209). `FactorSlug` is added to `packages/model-schema/src/model_schema/refs.py` and `FactorCreate.slug` in `backend/src/app/api/models.py` takes it; the generated contracts change with it. `FD-1384` closes at the merge (the auditor's act), per `PL-2025` section "SL-2026". Its ledger is `LG-2027`.

(Minted 2026-11-05 from working id 8328, with the mint tool of record `mint-repoint.py`; plan PL-2025 (working id 8327), ledger LG-2027 (working id 8329). `tree` is the gated tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-slc, `from-lead-2026-10-09.md` "2026-11-05 16:34:01 GMT"; the row was added `active` at the mint head `4452f7a1`, and no row existed at `origin/main` `7761a9d3da4b`.)*

#### SL-2038 — WK-1178 slice — FD-1648 limb (iii), FD-1659, FD-1478: a bad cell is a hard error, and a refusal says why

```yaml
id: SL-2038
family: slice
title: WK-1178 slice — FD-1648 limb (iii), FD-1659 and FD-1478, a bad cell is a hard error and a refusal says why (FR-255, FR-239)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8345, minted 2026-11-06
owner: lead
tree: 23408d64ee6592967bc69bed5b7f404b61eb684d
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1648, FD-1659, FD-1478, FD-2043, FR-255, FR-239, PL-2019, LG-2039]
```

A stored rate-table cell the engine cannot parse is a hard error at score time, `RATE_TABLE_CELL_UNPARSEABLE`, never an omitted output, a miss or a price (FR-239's dated clause; limb (iii) of FD-1648, the last of its three). A failure in a step that consumes a table output is `RATING_EVALUATION_FAILED`, and the miss code is reported only for the step that missed (FR-255, FD-1659, FD-1478). Per `PL-2019` section "R2, SL-2038" (plan of record). Its ledger is `LG-2039`; FD-2043 is born closed by it.

(Minted 2026-11-06 from working id 8345, with the mint tool of record `mint-repoint.py`; ledger `LG-2039` (working id 8346); the plan is R1's `PL-2019`. `tree` is the gated tree of the slice branch before the merge of `origin/main`: the paired gate's object, which also carries SL-2041.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-slr2 (`from-lead-2026-10-09.md`, "2026-11-05 16:47:21 GMT"); no row existed at `origin/main` `695ad9059e66`, and the row is added at the mint with the status the audit commit gives it.)*

#### SL-2041 — WK-1178 slice — FD-2032: a bulk operation is refused where the column's value type gives its result no meaning

```yaml
id: SL-2041
family: slice
title: WK-1178 slice — FD-2032, a bulk operation is refused by value type (FR-233)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8389, minted 2026-11-06
owner: lead
tree: 23408d64ee6592967bc69bed5b7f404b61eb684d
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-2032, FR-233, FR-228, FR-234, PL-2040, LG-2042]
```

`rebase_to_level` runs only on a `relativity` column; `uplift_table` and `uplift_by_filter` are refused on a `count` column; `floor_and_cap` runs on all four value types (16 cells: 5 refused, 11 allowed). The refusal is 422 `BULK_OPERATION_NOT_APPLICABLE`, naming the operation, the value type and the table; no version is created (FR-233's dated clause; `04` §4.4). Per `PL-2040` (plan of record). Its ledger is `LG-2042`; FD-2032 closes in this slice's PR.

(Minted 2026-11-06 from working id 8389, with the mint tool of record `mint-repoint.py`; plan `PL-2040` (working id 8388), ledger `LG-2042` (working id 8390). `tree` is the gated tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8389 (`from-lead-2026-10-09.md`, "2026-11-05 23:50:37 GMT"); no row existed at `origin/main` `695ad9059e66`.)*

#### SL-2045 — WK-1178 slice — FD-1691: a diagnostic partition's A/E is weighted by the declared weight column

```yaml
id: SL-2045
family: slice
title: WK-1178 slice — FD-1691, A/E weighted by the declared weight column (FR-171, FR-184)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8359, minted 2026-11-06
owner: lead
tree: 1c6be07fe6171fc3beaf91f7096d37244524b363
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1691, OQ-1692, FR-171, FR-183, FR-184, FR-186, PL-2044, LG-2046]
```

A/E for a diagnostic partition is Σw·y / Σw·μ, where w is the model's declared weight column, else 1: the claim count for a severity model; 1 for a frequency model, whose μ already carries exposure; exposure only when a pure-premium model declares it as its weight column (FR-171, FR-183, FR-184; OQ-1692, decided 2026-11-05). The comparison's A/E takes the same weight (FR-186). Per `PL-2044` (plan of record). Its ledger is `LG-2046`; FD-1691 closes in this slice's PR.

(Minted 2026-11-06 from working id 8359, with the mint tool of record `mint-repoint.py`; plan `PL-2044` (working id 8358), ledger `LG-2046` (working id 8360). `tree` is the gated tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-slm (`from-lead-2026-10-09.md`, "2026-11-05 18:17:38 GMT"); no row existed at `origin/main` `b911432a82a2` before this PR's mint, which added it as `active`.)*

#### SL-2048 — WK-1178 slice — FD-1488, FD-1507, FD-1509, FD-1749, FD-1228, FD-1662, FD-1493: guards, fixtures and small fixes

```yaml
id: SL-2048
family: slice
title: WK-1178 slice — guards, fixtures and small fixes (FD-1488, FD-1507, FD-1509, FD-1749, FD-1228, FD-1662, FD-1493)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8334, minted 2026-11-06
owner: lead
tree: f4d8fb252f99e327e7dd17e2d9ace78ffd5bb474
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1488, FD-1507, FD-1509, FD-1749, FD-1228, FD-1662, FD-1493, PL-2047, LG-2049]
```

Seven independent guard, fixture and small-fix findings of WK-1178, each a red-first commit pair: the migration-state refusal in `backend/tests/conftest_db.py` (FD-1488), the error-sink census's bound-name rule (FD-1507, NFR-499), the route-class check over the live app (FD-1509), the worktree teardown (FD-1749), the seed-reproducibility marker (FD-1228), `check_environment` over a `Mapping` with `scripts/demo.py` under mypy (FD-1662), and the OIDC decode refusal for malformed and deeply nested tokens (FD-1493). The plan is `PL-2047`; the ledger is `LG-2049`.

(Minted 2026-11-06 from working id 8334, with the mint tool of record `mint-repoint.py`; plan `PL-2047` (working id 8333), ledger `LG-2049` (working id 8335). `tree` is the tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-slh (`from-lead-2026-10-09.md`, "2026-11-05 16:51:59 GMT"); the row did not exist at `origin/main` `96481c413092`, and the mint added it as `active`.)*

#### SL-2051 — WK-1178 slice — FD-1723 slice B, FD-1747, FD-1887, FD-1354: the test-only limbs

```yaml
id: SL-2051
family: slice
title: WK-1178 slice — the test-only limbs (FD-1723 slice B, FD-1747, FD-1887, FD-1354)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8356, minted 2026-11-06
owner: lead
tree: d521000ae3e6187b3168e4c76dd33a14d6a4c828
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1723, FD-1747, FD-1887, FD-1354, PL-2050, LG-2052]
```

Test-only: no source file changes. Six test files gain the missing limbs: the ingestion and lineage tests (FD-1723 slice B), the score rate-limit test (FD-1747), the GBM and metrics tests (FD-1887 H1 and H2, FD-1354's metrics guard) and the freMTPL2 data guard.

(Minted 2026-11-06 from working id 8356, with the mint tool of record `mint-repoint.py`; plan `PL-2050` (working id 8355), ledger `LG-2052` (working id 8357). `tree` is the gated tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-slg and his four calls (to-lead "2026-11-06 00:01:53 GMT"); no row existed at `origin/main` `c99a6cd818b1` before this PR's mint, which added it as `active`.)*

#### SL-2056 — WK-1178 slice — FD-1337: `DecimalStr` serialises positionally

```yaml
id: SL-2056
family: slice
title: WK-1178 slice — DecimalStr serialises positionally (FD-1337)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8340, minted 2026-11-06
owner: lead
tree: 6aff3e770b8797cc4fa4a4e92780557636748680
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1337, PL-2055, LG-2057, FR-10, FR-21]
```

An exact decimal serialises in positional notation, never with an exponent, so every value `DecimalStr` and `Relativity` publish matches the pattern of its own JSON Schema; the two bounds `suite_content_hash` reads serialise one spelling per value; writing is bounded at an adjusted exponent of 308 and the refusal is a coded 422 `DECIMAL_OUT_OF_RANGE`. The plan is `PL-2055`; the ledger is `LG-2057`; the finding it closes is `FD-1337`.

(Minted 2026-11-06 from working id 8340, with the mint tool of record `mint-repoint.py`; plan `PL-2055` (working id 8339), ledger `LG-2057` (working id 8341). `tree` is the tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8340 (`from-lead-2026-10-09.md`, "2026-11-05 20:46:10 GMT" and after); no row existed at `origin/main` `9852f004b3c4` before this PR's mint, which added it as `active`.)*

#### SL-2060 — WK-1178 slice — FD-1723: every declared transition emits its audit event (FR-7)

```yaml
id: SL-2060
family: slice
title: WK-1178 slice — FD-1723's FR-7 limb, every declared transition emits its audit event
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-06   # original date 2026-11-05, working id 8377, minted 2026-11-06
owner: lead
tree: 8f3553e224b6bd393a40cd27088a0c28677c99f9
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1723, PL-2059, LG-2061, FR-7, OQ-2062, OQ-2063, FD-2064]
```

Every declared state transition of a governed Artifact emits its Audit Event: the misnamed events first, then a table of 144 transition cases and the guards that hold it (`backend/tests/test_audit_transitions.py`); `model.fitted` corrected out of the five creates. The plan is `PL-2059`; the ledger is `LG-2061`; the open questions are `OQ-2062` (decided) and `OQ-2063` (open); the finding is `FD-2064`.

(Minted 2026-11-06 from working id 8377, with the mint tool of record `mint-repoint.py`; plan `PL-2059` (working id 8376), ledger `LG-2061` (working id 8378). `tree` is the tree of the slice branch before the merge of `origin/main`.)

*(Closed 2026-11-06 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8377; no row existed at `origin/main` `9b18810ae6af` before this PR's mint, which added it as `active`. Item 42: the row at `origin/main` was found absent, not `active`.)*

#### SL-2066 — WK-1178 slice — FD-1916: `register-owed.py` reads the live decision text

```yaml
id: SL-2066
family: slice
title: WK-1178 slice — FD-1916: `register-owed.py` reads the live decision text
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-07   # original date 2026-11-05, working id 8331, minted 2026-11-07
owner: lead
tree: 8570b813c8d6162f7b1107df311c38a999343603
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1916, PL-2065, LG-2067]
```

`scripts/register-owed.py` reads the live decision text of a register row, not the superseded opening kept below it, so a row superseded in place no longer matches a review or work query on its dead opening (`tests/test_register_owed.py`). The plan is `PL-2065`; the ledger is `LG-2067`.

(Minted 2026-11-07 from working id 8331, with the mint tool of record `mint-repoint.py`; plan `PL-2065`, ledger `LG-2067`. `tree` is the tree of the slice branch (`sl-8343-table-row-parser` @`723e5fca`) before the merge of `origin/main`. The slice's PR carries T, the first of two slices on one branch and one gate.)

*(Closed 2026-11-07 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8343 (`from-lead-2026-10-09.md`, "2026-11-05 17:08:05 GMT"); no row existed at `origin/main` `3c3ee5cbc182` before this PR's mint, which added it as `active`. Item 42: the row at `origin/main` was found absent, not `active`.)*

#### SL-2069 — WK-1178 slice — FD-1484: one table-row parser, `table_rows.py`

```yaml
id: SL-2069
family: slice
title: WK-1178 slice — FD-1484: one table-row parser, `table_rows.py`
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-07   # original date 2026-11-05, working id 8343, minted 2026-11-07
owner: lead
tree: 8570b813c8d6162f7b1107df311c38a999343603
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1484, PL-2068, LG-2070, SL-2066]
```

One stdlib table-row parser (`packages/model-schema/src/model_schema/table_rows.py`) replaces the pipe-splitting readers in the checkers and `guide.py`, so a cell holding an escaped pipe is no longer cut short and a declared endpoint is no longer invisible. The plan is `PL-2068`; the ledger is `LG-2070`.

(Minted 2026-11-07 from working id 8343, with the mint tool of record `mint-repoint.py`; plan `PL-2068`, ledger `LG-2070`. `tree` is the tree of the slice branch (`sl-8343-table-row-parser` @`723e5fca`) before the merge of `origin/main`. The slice's PR carries T folded, the second of two slices on one branch and one gate.)

*(Closed 2026-11-07 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8343 (`from-lead-2026-10-09.md`, "2026-11-05 17:08:05 GMT"); no row existed at `origin/main` `3c3ee5cbc182` before this PR's mint, which added it as `active`. Item 42: the row at `origin/main` was found absent, not `active`.)*

#### SL-2075 — WK-1178 slice — FD-1802 / FD-1746: the upload body limit and the purge audit's before state

```yaml
id: SL-2075
family: slice
title: WK-1178 slice — FD-1802 / FD-1746: the upload body limit and the purge audit's before state
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-07   # original date 2026-11-05, working id 8325, minted 2026-11-07
owner: lead
tree: b655490eb27d546d68e94c96b7735a6d575f686b
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1802, FD-1746, PL-2074, LG-2076]
```

A stated request-body limit on both upload routes (`backend/src/app/api/body_limit.py`, a typed setting, nginx at the limit plus a small margin) and a purge audit event that carries its before state (version ids and statuses). The plan is `PL-2074`; the ledger is `LG-2076`.

(Minted 2026-11-07 from working id 8325, with the mint tool of record `mint-repoint.py`; plan `PL-2074` (working id 8324), ledger `LG-2076` (working id 8326). `tree` is the tree of the slice branch (`sl-8325-a-upload-limit` @`14571939`) before the merge of `origin/main`.)

*(Closed 2026-11-07 by the audit commit of the slice's PR, on the lead's adoption of the gate (`gate.log` END `2026-11-07T20:16:50+00:00`, standing modulo the census fix); no row existed at `origin/main` `cdf3871c` before this PR's mint, which added it as `active`. Item 42: the PR sets the row `closed` here. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

#### SL-2085 — WK-1178 slice — FD-1381: every JSON example in `docs/specs` declares a class and is validated (check 40)

```yaml
id: SL-2085
family: slice
title: WK-1178 slice — FD-1381: every JSON example in `docs/specs` declares a class and is validated (check 40)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-08   # original date 2026-11-05, working id 8373, minted 2026-11-08
owner: lead
tree: 6515b9542bc2c6f7e24d490a6a2bc70cb05558c1
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1381, PL-2053, RL-2054, LG-2086]
```

Check 40 of `scripts/audit-docs.py` and `tests/test_spec_examples.py`: every `json` fence in `docs/specs` carries `schema=<Model>` or `illustrative`, a class-marked block validates in full against `model-schema`, and the `illustrative` set can only shrink (`ILLUSTRATIVE_CEILING`). The plan is `PL-2053`; the ledger is `LG-2086`.

(Minted 2026-11-08 from working id 8373, in the SL-2085 / SL-2088 mint PR; plan `PL-2053`, ledger `LG-2086`. `tree` is the tree of the gated head `7ef66d7baf08` of `sl-8381-report-response`, the one branch and one gate of both slices, before this PR's merge of `origin/main`.)

*(Closed 2026-11-08 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8381 (`from-lead-2026-10-09.md`, "2026-11-07 23:17:41 GMT") and of the gate (`gate.log` END `2026-11-08T01:07:00+00:00`, `rc=1`, standing under item 31 with one fix, `ba471a5e`). Item 42: no `SL-2085` row existed at `origin/main` `7dc10140` before this PR's mint, which added it as `closed`. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

#### SL-2088 — WK-1178 slice — FD-2090: the report response carries `overall` and `counts`, the stored body unchanged

```yaml
id: SL-2088
family: slice
title: WK-1178 slice — FD-2090: the report response carries `overall` and `counts`, the stored body unchanged
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-08   # original date 2026-11-05, working id 8381, minted 2026-11-08
owner: lead
tree: 6515b9542bc2c6f7e24d490a6a2bc70cb05558c1
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-2090, PL-2087, LG-2089]
```

`GET /api/v1/validation-reports/{report_id}` returns `ValidationReportView` (`overall` and `counts`, derived from `results` and checked against them), defined once in `packages/model-schema/src/model_schema/validation.py`; the stored `ValidationReport` body keeps its bytes. The plan is `PL-2087`; the ledger is `LG-2089`.

(Minted 2026-11-08 from working id 8381, in the SL-2085 / SL-2088 mint PR; plan `PL-2087`, ledger `LG-2089`. `tree` is the tree of the gated head `7ef66d7baf08` of `sl-8381-report-response`, the one branch and one gate of both slices, before this PR's merge of `origin/main`.)

*(Closed 2026-11-08 by the audit commit of the slice's PR, on the lead's adoption of aud-sl8381 (`from-lead-2026-10-09.md`, "2026-11-07 23:17:41 GMT") and of the gate (`gate.log` END `2026-11-08T01:07:00+00:00`, `rc=1`, standing under item 31 with one fix, `ba471a5e`). Item 42: no `SL-2088` row existed at `origin/main` `7dc10140` before this PR's mint, which added it as `closed`. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

#### SL-2096 — WK-1178 slice — FD-2093 and FD-2094: the P2 NFR sweep seeds through an owner DSN and binds its audit query as a UUID

```yaml
id: SL-2096
family: slice
title: WK-1178 slice — FD-2093 and FD-2094, the P2 sweep seeds as the owner and binds its audit_events query as a UUID
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-08   # original date 2026-11-07, working id 8406, minted 2026-11-08
owner: executor
tree: 3a0bb563a378e4f8812093c4f2e698c4eb7d755b
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-2095, FD-2093, FD-2094, LG-2097]
```

`scripts/measure-p2-nfr-sweep.py` seeds through a separate owner DSN (`GIP_MIGRATION_DATABASE_URL`) via one `_grant`, serves through the app DSN, refuses the template database, and binds `audit_events_rows` as a UUID cast. Plan `PL-2095`, ledger `LG-2097`.

(Minted 2026-11-08 from working id 8406, in the SL-2096 mint PR; plan `PL-2095` (working id 8405), ledger `LG-2097` (working id 8407). `tree` is the tree of the gated head `7a640cf998ee` of `sl-8406-sweep-owner-dsn`, before this PR's merges of `origin/main`.)

*(Closed 2026-11-08 by the audit commit of the slice's PR, on the lead's adoption of the audit (`from-lead-2026-10-09.md`, "2026-11-08 00:13:01 GMT") and of the gate (`gate.log` END `2026-11-08T03:29:03+00:00`, `rc=1`, standing under item 31). Item 42: no `SL-2096` row existed at `origin/main` `7a030ae1` before this PR's mint, which added it as `closed`. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

#### SL-2091 — WK-1178 slice — FD-1482 limb 2 (b), RL-1483 item 3: the permission pin

```yaml
id: SL-2091
family: slice
title: WK-1178 slice — FD-1482 limb 2 (b), RL-1483 item 3, the permission pin
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-08   # original date 2026-11-05, working id 8370, minted 2026-11-08
owner: lead
tree: 4873a0d8698804e00cf8631a4f309f90214bcb8b
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-1482, RL-1483, FR-343, FD-2079, LG-2092]
```

`backend/tests/test_route_permission_pin.py` holds every live route to its `07`/module-spec §5.1 `Permission` cell: 207 rows parsed, 168 live operations walked, each compared with its row, rows sharing a key must agree. The ledger is `LG-2092`.

(Minted 2026-11-08 from working id 8370, in the SL-2091 mint PR; ledger `LG-2092` (working id 8371). `tree` is the tree of the gated head `805d036b` of `sl-8370-permission-pin`, before this PR's merges of `origin/main`.)

*(Closed 2026-11-08 by the audit commit of the slice's PR, on the lead's adoption of the gate (`gate.log` END `2026-11-08T03:05:41+00:00`, `rc=1`, standing under item 31). Item 42: no `SL-2091` row existed at `origin/main` `81c898c7` before this PR's mint, which added it as `closed`. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

#### SL-2084 — WK-1178 slice — OQ-2035 option D: a bulk operation rounds its exact result once, in a stated context, and records that context

```yaml
id: SL-2084
family: slice
title: WK-1178 slice — OQ-2035 option D, a bulk operation rounds once in a stated context and records it (FR-2082)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-08   # original date 2026-11-07, working id 8410, reserved by the lead; cut by the planner in PL-2083 (working id 8409); minted 2026-11-08
owner: lead
tree: f80dc9cb96657d223020815fa82006825b6e29bf   # the gated head 8b6c42466df5 (sl-8410-oq2035-option-d); the gate ran on it (LG-2098 Gate), the test-only fix f6fa7d18 follows it
phase: P2
work: WK-1178
corrected_by: []
relates: [PL-2083, LG-2098, FR-2082, FR-233, FD-2028, OQ-2035]
```

`uplift_table`, `uplift_by_filter` and `rebase_to_level` compute the exact result and round it once, half-even, to the smaller of 28 significant digits and 28 decimal places, in a context the operation states, never the caller's; the operation's recorded parameters carry that context's identity (FR-2082; to-lead "2026-11-07 23:22:37 GMT" and "2026-11-07 23:29:34 GMT"). Per PL-2083 (plan of record), ledger LG-2098. **If its gate cannot start by Tue 10 Nov 2026 20:00 GMT it is not started, and the code is carried to Phase 3 by name.**

*(Closed 2026-11-08 by the mint commit of the slice's PR, on the lead's adoption of the gate (`gate.log` END `2026-11-08T05:27:14+00:00`, `rc=1`, standing under item 31 with one test-only fix, `f6fa7d18`, ruled "STANDS WITH ONE FIX" by the maintainer, `to-lead.md` "2026-11-08 05:28:36 GMT") and of the audit (from-lead "2026-11-08 00:13:01 GMT"; the audit section is in LG-2098). Item 42: the row read `draft` at `origin/main` `9775f352` before this PR; it reads `closed` here. Ledger: LG-2098.)*

#### SL-2080 — WK-1178 slice — FD-2079: `POST /api/v1/models/{id}/archive` requires `model:fit`, not `model:submit`

```yaml
id: SL-2080
family: slice
title: WK-1178 slice — FD-2079: `POST /api/v1/models/{id}/archive` requires `model:fit`, not `model:submit`
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-07   # original date 2026-11-05, working id 8368, minted 2026-11-07
owner: lead
tree: 0f095cd9faa559e6c5f8baac81152c36f6a918a5
phase: P2
work: WK-1178
corrected_by: []
relates: [FD-2079, LG-2081]
```

The archive route and its service check carried `model:submit`; `06` §4.1 makes `model:fit` the Model write right. The slice swaps the constant to `FitModels` / `Permission.MODEL_FIT`, proves both directions and the `approved` and `review` state refusals on the real route, and carries a dated line on `02` §5.1's archive row. The ledger is `LG-2081`; the finding it discharges is `FD-2079`.

(Minted 2026-11-07 from working id 8368, with the mint tool of record `mint-repoint.py`; finding `FD-2079` (working id 8366), ledger `LG-2081` (working id 8369). `tree` is the tree of the slice branch (`sl-8368-archive-permission` @`42009e0d`) before this PR's re-merge of `origin/main`.)

*(Closed 2026-11-07 by the audit commit of the slice's PR, on the lead's adoption of the gate (`gate.log` END `2026-11-07T22:29:14Z`, `rc=1`, standing under item 31; the 13 failures are item 31's set by name). Before this PR the row did not exist at `origin/main` `e12dc849`; the mint adds it, closed. Item 42: the PR sets the row `closed` here. This PR; its number, squash commit and merge date are written at the merge's date-of-record.)*

### WK-1250 — Sub-graph composition and MTA/cancellation pricing — FR-217's inlining and FR-218's authoring half

```yaml
id: WK-1250
family: work
title: Sub-graph composition and MTA/cancellation pricing — FR-217's inlining and FR-218's authoring half
status: closed
created: 2026-09-29
owner: maintainer
phase: P2
```

*(Dated line, 2026-11-05, docs batch 11, by the auditor, on to-lead "2026-11-05 13:26:35 GMT" (the user's acceptance given in chat, relayed by delegation): **WK-1250 closed, accepted by the user on [`CR-1999`](closures/CR-01999-wk-1250-fresh-close-audit.md)**, relayed by delegation: condition (1) met at #1427 (e3c150c4); condition (2) discharged by the S1 item D reading of 2026-11-05; NFR-489 on the composed path is carried by FD-1836 under WK-674. The `status:` field above reads `closed` from this line (it read `active`).)*

Opened `draft` 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 10: "Accepted as amended. #907 is the interim fail-closed fix (HIGH). A **new P2 Work** for FR-217's inlining and FR-218's authoring half is opened `draft` by the lead, its map plan by the planner. WK-669 is not reopened; CR-838 is corrected (16:25:49 item 4)." **Scope** (`CR-1247` Proposal 10, option (a)): FR-217's inlining limb, where `compile_bundle` resolves `SubGraphRef.mount_point` and inlines the pinned sub-graph; and FR-218, where the `purpose` mount is declared on the Rating Version and version-pinned, and the interim guard is replaced by the real check. **Sequenced after WK-674 and before WK-675**, so that WK-675's DAG designer authors a sub-graph against a backend that inlines one. *(Amended 2026-09-30 by the lead, on `RL-1263` item 5.)* The "after WK-674" is not a blanket dependency: it names no WK-674 slice or artifact, so under item 5 it is bare sequencing and is lifted (`PL-1278` re-derives it so). What orders WK-1250 against WK-674 is lane and file contention under `RL-1263`: at most two build slices at once, and slices that change the same file serialise. The designer's sub-graph view stays WK-675's. **Predecessors:** FD-1241 (`CR-838` marks FR-217 delivered, but its versioned-artifact, pin and bundle-time inlining limbs are not built); the interim fail-closed fix, #907 (`a78fe98f`, under WK-1178); and FR-218's interim rule, `RL-1242` (#911). **Its map plan is the planner's**, and its activation is the maintainer's, on that map plan. **Minted 2026-09-29** at #916's merge turn, from `doc-id.py next --ref origin/main` at `a380aa7a` (working id 9670).

**Goal:** DAG designer, rate tables, reference data, real-time + batch scoring, dislocation.

**Demo-able outcome:** **`WF-699` end to end** plus the deployment half of `WF-701` — an
approved model becomes rate tables, becomes a rating version, passes regression and
dislocation, and serves a live quote inside the latency budget.

Set `active` 2026-09-30 on the maintainer's entry "2026-09-30 22:33:30 BST — DECISIONS on your 23:05 (WK-1250 S1 blocked; lane re-order; ci-1018)", Decision 1, quoted verbatim: *"2026-09-30 — the maintainer (by delegation) accepts PL-1254 (the WK-1250 map, three slices) as the plan for WK-1250. Resolvers: DP-1, DP-3 and DP-4 by RL-1309. **DP-2 is open** (blocking Slices 2 and 3). Per PL-1254's Activation step 1 the plan stays `draft` until DP-2 has a resolver. WK-1250 is set `active`, and its three `SL-` rows are cut `draft`."* The form follows WK-675 (an active Work with a draft map, `PL-1286`). DP-2's ruling is in preparation; when it mints, `PL-1254` goes `active` (a status flip) and then `PL-1325`.

*Dated 2026-09-30, on the maintainer's entry "2026-09-30 22:33:30 BST", Decision 2: `PL-1254` goes `active` (a status flip), because every blocking decision point now has a resolver. DP-1, DP-3 and DP-4 are resolved by `RL-1309`. DP-2 is resolved by `RL-1344`, minted in mint batch 12 (#1022, 36b2a121). The frozen plan's resolver column is not edited; this line records the resolvers (`PL-1254` Activation step 1). `PL-1325` goes `active` in the same PR, because its prerequisite 2 ("PL-1254 `active`, and WK-1250's `SL-` rows cut") holds at merge.*

**Close audit filed (CR-1979), acceptance owed.** *(Dated line, 2026-11-03, the auditor aud-wk1250, on the lead's brief for the G1 close schedule, to-lead "2026-11-03 15:36:59 GMT" item (5).)* The Work stays `active`; the close is the user's dated acceptance line.

**Fresh close audit filed (CR-1999), acceptance owed.** *(Dated line, 2026-11-04, the auditor aud-wk1250b, on the maintainer's ruling in to-lead "2026-11-04 08:46:25 GMT"; it re-tests CR-1979.)* The Work stays `active`; the close is the user's dated acceptance line.

#### SL-1339 — Slice 1: the sub-graph as a stored, versioned artifact (FR-217's artifact limb)

```yaml
id: SL-1339
family: slice
title: Slice 1: the sub-graph as a stored, versioned artifact (FR-217's artifact limb)
status: closed                   # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 8cef871d4ec30869dc3ef20559f3cac64e239a5c
phase: P2
work: WK-1250
corrected_by: []
relates: [PL-1254]
```

`PL-1254` Task 1; leaf plan `PL-1325` (draft until `PL-1254` is active, its prerequisite 2). Minted as `SL-1339` at this PR's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `8cef871d` (1339 onward).

**Closed 2026-10-01** at its mint PR #1034 (mint commit `0e04c4ea`): slice audit CLEAN at `04e8e53e`, adopted items closed CLEAN at `78674b7e`; gate 7/7 at `44bd29e0`; ledger `LG-1355` (re-minted from 1352 when #1035 took 1352 to 1354). The row read `active` until the auditor's forward status flip (§1.6).

#### SL-1340 — Slice 2: the pin and the inlining (FR-217's pin and inlining limbs; FR-258's inlined steps)

```yaml
id: SL-1340
family: slice
title: Slice 2: the pin and the inlining (FR-217's pin and inlining limbs; FR-258's inlined steps)
status: closed                  # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 8cef871d4ec30869dc3ef20559f3cac64e239a5c
phase: P2
work: WK-1250
corrected_by: []
relates: [PL-1254]
```

`PL-1254` Task 2. ~~Blocked on DP-2 (open).~~ *DP-2 ruled 2026-09-30 by `RL-1344` (mint batch 12); still waits on the slices before it.* Minted as `SL-1340` at this PR's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `8cef871d` (1339 onward). Leaf plan: `PL-1572` (minted 2026-10-10, D5).

(Activated 2026-10-10 as WK-1250 Slice 2, on the dispatch GO "2026-10-10 08:57:14 BST — DISPATCH GO: SL-1340 (PL-1572), sequenced after A-2; its four decisions ruled", with FD 9952 row 1 added by "2026-10-10 09:42:06 BST — FD 9952 (11 ValidationError sinks) ACCEPTED …"; `PL-1572` set `active` in the slice branch's activation commit.)

(Closed 2026-10-10 as a Slice, closing acts in the slice PR's last commit, on the lead's merge; ledger LG-1588, minted 2026-10-10 from working id 9443 in the SL-1340 mint commit.)

#### SL-1341 — Slice 3: FR-218's purpose mount and the real check (retires `RL-1242`)

```yaml
id: SL-1341
family: slice
title: Slice 3: FR-218's purpose mount and the real check (retires `RL-1242`)
status: closed                 # draft → active → closed | retired (§1.2a)
created: 2026-09-30
owner: planner                   # cut in the map plan (draft); lead dispatches (active)
tree: 8cef871d4ec30869dc3ef20559f3cac64e239a5c
phase: P2
work: WK-1250
corrected_by: []
relates: [PL-1254]
```

`PL-1254` Task 3. ~~Blocked on DP-2 (open).~~ *DP-2 ruled 2026-09-30 by `RL-1344` (mint batch 12); still waits on the slices before it.* Minted as `SL-1341` at this PR's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `8cef871d` (1339 onward). *(Dated line, 2026-10-12, the note `PL-1629` says it owes this row at the mint (its lines 22 to 23), which D12 missed: **leaf plan: `PL-1629`**.)*

**Closed 2026-10-17** on a conformant slice audit (`auditor-1341`, `LG-1808` "## Audit") and the lead's verdict (`LG-1808`, 2026-10-17 13:59:02 BST); the F5 red-first case is added. MERGE-ACK: pending (the lead's merge, then the maintainer's line). Ledger: `LG-1808`.



#### SL-1989 — WK-1250 slice — FD-1768's fix: a purposes-only mount change is worded "mount purposes changed" (FR-1399)

```yaml
id: SL-1989
family: slice
title: WK-1250 slice — FD-1768's fix: a purposes-only mount change is worded "mount purposes changed" (FR-1399)
status: closed                    # draft → active → closed (§1.2a)
created: 2026-11-04
owner: lead
tree: 503c620f19660c20e34307d268178822cdce379a
phase: P2
work: WK-1250
corrected_by: []
relates: [FD-1768, LG-1990, PL-1991]
```

`analysis.py`'s mount loop words a sub-graph mount whose purposes alone changed as "mount purposes changed", not "mount ports re-mapped" (FR-1399); red first, no database. One source file, one test file, FR-1399's dated amendment.

(Minted 2026-11-04 from working id 8296, on the maintainer's GO "2026-11-03 17:30:53 GMT" and the lead's mint order, with the mint tool of record `mint-repoint.py` (sha256 `4d83681a`); ledger LG-1990 (working id 8297), plan PL-1991 (working id 8298), finding FD-1768; executed on branch `sl-8296-wk1250-fd1768-purposes-wording`.)

### RFC-895 … RFC-898 — the four notes, reconciled 2026-09-01

**A note decides nothing** (`docs/rfcs/README.md`). Four working notes are filed and
`open` — proposed, not adopted — and each proposes work large enough that adopting it would
change this page. They are recorded here so a reader cannot mistake "filed" for "planned",
and so the reconciliation has a fixed moment rather than happening whenever someone
remembers. **Reconciled 2026-09-01 — accepted as proposed, all four dispositions dated in the
reconciliation's own acceptance line.** Each note's row below records its conversion; the note
statuses remain the record of what landed, not of adoption.

**The rule, three clauses:**

1. **All four are reconciled at the WK-671 close — at the same moment as its `CLAUDE.md` §14
   plan review, but as its own dated record, not inside it.** The trigger is shared because
   §14's is already fixed at every workstream close, and because §14 asks whether the plan
   still says the right thing now that some of the work is real — an unadopted proposal is
   precisely a claim about what the plan is missing. **The documents stay separate because
   they are different instruments**: a §14 review answers five fixed questions and outputs a
   proposal carrying one maintainer acceptance line, while a reconciliation walks each note
   section by section and outputs adopt / reject / defer per note. **Bundling them would make
   that single acceptance line ambiguous** — accepting "the review" would silently accept four
   adoptions — and the RFC-840/841 reconciliation set the precedent by running as its own
   pass rather than writing a proposal straight into the governed file.
2. **An adopted note converts to a Work row** — here, under the phase that will carry it,
   with a workstream id and dependencies like any other row. Adoption is not a status change
   on the note; it is a row on this page. Until that row exists, nothing is scheduled.
   **The reconciliation's acceptance line is the maintainer's** (instruction, 2026-08-30),
   which is the same rule `CLAUDE.md` §12 applies to a Work close and for the same reason:
   adopting a note **schedules work**, and scheduling is not a lead's to decide. So the
   reconciliation is written as a **proposal** — each note carried to a recommended
   disposition with its reasoning, and the acceptance line left **undated** until the
   maintainer signs it. **No adoption is implemented before that signature**, and no Work row
   is added on the strength of a recommendation alone. **Added 2026-09-01, accepted the same
   date — the exception the reconciliation's §7 proposed:** a note may land work ahead of its
   reconciliation under a dated maintainer delegation or a light-path ruling, and the
   reconciliation then records what landed rather than authorising it. Three recorded
   instances: RFC-895's Slices A–D and RFC-898's S1/S2 (both 2026-08-30), and RFC-897's four
   investigation slices and eleven rulings (2026-09-01).
3. **A note that is neither adopted nor rejected keeps a named owner and a next trigger.**
   Silence is not an outcome, the same rule `CLAUDE.md` §13 applies to an unevidenced
   requirement. A rejected note is recorded as rejected, with its date and reason, and its
   number is retired with it.

**Nothing here is committed work.** The table is the reconciliation's agenda, not a plan.

| Note | Proposes | State entering the reconciliation |
|---|---|---|
| [`RFC-895`](rfcs/RFC-00895-a-machine-readable-core-for-the-delivery-process-so-the-rules-a-script-can-check-stop-being-prose.md) | A machine-readable core for the delivery process — a checkable extract of the rules that are prose today | **Landed 2026-08-31 — all eight slices merged** (`33b5ef1`, `0be9c3c`, `97965be`, `b551060`, `26de823`, `53257b4`, `9e8783d`): the process core is filed and held by `audit-docs` checks **26** (citations) and **27** (content digest), the plan validator is check **28**, artifact B and the C2 retry-cap hook are built. **C3 dissolved by RL-920, not built.** Closed at [`docs/closures/CR-00933-audit-record-nt-0012-0013-0014-adoption-docs-audit-checklists-work-item-close-md.md`](closures/CR-00933-audit-record-nt-0012-0013-0014-adoption-docs-audit-checklists-work-item-close-md.md), accepted by the lead under the adoption record's §1.1 delegation. **Three findings carried open, not absorbed**: **F61** — C2's hook layer is bypassable and, unlike the C3 that RL-920 dissolved, has no CI-equivalent backstop; **F58** — artifact B has no live writer; **F57** — zero retry-cap cycles have run, so §7's caps still have no data toward their own revisit condition. **Reconciled 2026-09-01 — adopted; converted to WK-693 above** |
| [`RFC-896`](rfcs/RFC-00896-the-register-is-a-ledger-evidence-is-a-file.md) | Naming the register's decision grammar, a decay rule for unowned rows, a linter for what is named, splitting ledger from evidence, and generating the owed list a close compiles by hand | **Landed 2026-08-31 — P1–P5 all merged** (`fa87086`, `890b06e`, `f99b55d`, `cfed4f0`, `6b3459a`, `365ad18`, and the `lead.md` enter step): the decision grammar is held by `audit-docs` check **29** via `scripts/register-lint.py`; `scripts/register-owed.py` generates the owed list a close previously compiled by hand, cited in both close checklists and in `lead.md`; the ledger/evidence split is real at `docs/audit/findings/` with **F27** migrated as the worked exemplar (4268 → 818 chars), and migration is opportunistic-on-amendment with an aggregate residue line making that claim falsifiable (**38 of 61** rows over the 1000-character threshold at landing). **Three findings filed from the work itself**: **F62** — `03` §4.4's `timing_ms` example disagrees with what `score_one` emits; **F63** — ten WK-671-attributed register rows appear in no WK-671 closure-record findings section, all predating the close, disposition reserved to the maintainer because reopening a Work close is theirs alone (`CLAUDE.md` §13); **F64** — check 29's own parser read 48 of 59 rows while reporting `OK`, one of three silent row-losses in that script fixed the same day. **One impact-matrix row deliberately not built**: no `docs/plans/<date>-nt-0015-adoption.md` was filed, and none has been back-dated — the slices were dispatched and merged without one, and writing a plan today for work already landed would record a sequencing that did not happen. Named here rather than closed over; the deviation is the next §14 review's to dispose of. **Reconciled 2026-09-01 — adopted; converted to WK-694 above** |
| [`RFC-897`](rfcs/RFC-00897-file-taxonomy-reference-coding-and-custody-investigation-rev-2.md) | A closed file taxonomy across `docs/` and `.claude/`, a reference-coding standard, an ownership map per category, and an audit of whether each category is genuinely created-read-retired | Filed 2026-08-30, `open`. Includes a proposed relocation of the notes themselves, so its adoption would move the other three. **Reconciled 2026-09-01 — adopted; converted to WK-695 above** |
| [`RFC-898`](rfcs/RFC-00898-a-public-repository-needs-a-public-face.md) | A root `README`, a `SECURITY.md` with a private reporting channel, a `CONTRIBUTING.md` and intake templates | Filed 2026-08-30, `open`. **The repository went public on 2026-08-30 with none of these**, so this one has a live exposure behind it rather than a tidiness argument — see [`docs/process/security-posture.md`](process/security-posture.md). §5's three policy questions are **ruled** — [`docs/rulings/RL-00914-rfc-898-the-maintainer-s-three-policy-decisions-recorded-2026-08-30.md`](rulings/RL-00914-rfc-898-the-maintainer-s-three-policy-decisions-recorded-2026-08-30.md) — and that record is explicit that the ruling authorises the *content*, not the *adoption*: the note **stays `open`** here, its disposition still the joint reconciliation's. Landing under the note's own §7 light path ahead of that reconciliation, the same way RFC-895's Slices A–D landed ahead of it (row above): **S1** (`SECURITY.md` + the two repository settings) then **S2** (`README.md`, `CONTRIBUTING.md`, `.github/` templates), as separate commits, both filed 2026-08-30. **Reconciled 2026-09-01 — adopted; converted to WK-696 above** |

### Requirement coverage

≈ **67 `RATE` + ~25 remaining `PLAT`** requirements, plus the `MODEL` requirements WK-690 carries over (FR-95, FR-144/145/150 and the `expression` half of §4.6/§4.7). **FR-95 added 2026-08-19, accepted by the maintainer 2026-08-22**: `expression` factors are an expression feature, and the verdict on file sends them to “the slice OQ-573 gates”, which is this row — but the list named only the objective half, leaving the requirement owned by a slice that did not list it.

### Top risks

| Risk | Mitigation |
|---|---|
| ~~OQ-614 — ZEN decimal semantics invalidates ADR-706~~ **retired 2026-08-14**: the engine uses `rust_decimal`, so this risk did not materialise. Replaced by two silent-failure risks at the boundary (FR-273/274) | Re-scoped S1 before WK-669; integer-minor-units is no longer needed as a mitigation |
| NFR-489 (p99 < 50 ms) missed and expensive to recover | Build the latency harness in WK-671 alongside the evaluator, not after |
| DAG designer is under-estimated | It is a graph editor with live validation — treat as its own project with its own spike |
| Rate table scale (vehicle × area = millions of cells) | OQ-616; the recommendation already sets a spill threshold |

---

## P3 — Governance
status: active
opened: 2026-08-14
target: ~
gates: ~
exit criteria: ~
works: WK-676, WK-677, WK-678, WK-679, WK-680, WK-681, WK-682, WK-691, WK-1169, WK-1170, WK-1251, WK-1288, WK-1914, WK-1915, WK-2104, WK-2112, WK-2113, WK-2114

***Dated line, 2026-11-11 — P3 IS THE CURRENT PHASE*** (the P2-close docs batch, by the planner, on the maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, item (2)(c)). Phase 2 closed 2026-11-11 (`## P2`'s dated line of that date; [`CR-2110`](closures/CR-02110-phase-record-2-rating-engine.md)), and **this phase is the current phase from that date**. `status: active` above is unchanged: it has read `active` since 2026-08-14, when the phases were opened. `works:` gains the three Works the same entry opens or signs: **WK-2112** (P3-A, spec-host measurement; opened `active`), **WK-2113** (P3-C) and **WK-2114** (P3-D), both signed `draft` as drafted. The phase-review rule holds at the start: nothing starts in P3 while an open P2 finding lacks a resolution (`CLAUDE.md` §14; the count is `CR-2110`'s).

**2026-09-29: requirements carried into Phase 3 without a Work.** CR-1212 P12 records that FR-432, FR-433, FR-434, FR-435 and FR-438 were on no roadmap row. FR-434 and FR-435 went to WK-674 in P2 (CR-1212 P12; placed in PL-1237). The other three are carried to P3, and no P3 Work names them yet:

- **FR-433** (the Helm chart and Kubernetes manifests) moves to Phase 3 by `RL-1232` DP-1 (b), and `07` FR-437 and FR-433 carry the dated amendment. It is deferred with an owner, the maintainer. **Event:** the P2 closure record, which names the Work that takes it.
- **FR-432** and **FR-438** are carried to P3 by CR-1212 P12, which names no owner. They are listed here so the gap is visible. Their owner is a question for plan review 16.

No Work is created by this note. Creating one is a scope decision, and the maintainer's.

*(Amended 2026-09-29: the scope decision is made. `CR-1247` Proposal 7, accepted in the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 7, creates WK-1251 (production packaging and supply chain, below), which owns FR-432, FR-433 and FR-438. FR-433's event, "the P2 closure record, which names the Work that takes it", will be met when the P2 closure record names WK-1251.)*

### WK-676 — Full scoped RBAC, custom roles, break-glass

```yaml
id: WK-676
family: work
title: Full scoped RBAC, custom roles, break-glass
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 467): Full scoped RBAC, custom roles, break-glass | `06` FR-342, FR-343, FR-344, FR-345, FR-346, FR-347, FR-348, FR-349

**2026-09-30:** also owns `07` §5.3's Service accounts view (`/admin/service-accounts`), placed here in P3 by FD-1284 option D and the maintainer's entry "2026-09-30 05:35:06 BST — SCOPE DECISION: #949 [FD-1284, cited by its working id in the entry], the `07` §5.3 platform views, option D (split by view)" ("Service accounts to **WK-676**"). **A spec change comes first:** `07` §5.1 declares create, rotate and revoke for service accounts but no list `GET` route, and the view needs one. This is placement, not a cut, and nothing is built ahead of P3 (`CLAUDE.md` §0). (Amended 2026-09-30 by the lead, on FD-1284 and the maintainer's entry 05:35:06.)

**2026-10-22:** also owns, as a Phase 3 item, enforcement of the scope kinds `MODEL_FAMILY` and `RATING_ALGORITHM`. `06` FR-345 lists them and `ScopeType` (`packages/model-schema/src/model_schema/permissions.py`) declares them, but nothing enforces them: no Phase 2 API creates a scoped grant, so no check reads one. The enforcement ships with `POST /api/v1/role-assignments` (`06` §5.1), which is itself spec-ahead-of-phase and owned here. Until then the two kinds are declared, not enforced. Placement, not a cut: nothing is built ahead of P3 (`CLAUDE.md` §0). (Added 2026-10-22 by the executor, on the maintainer's entry "2026-10-22 17:46:43 BST" item 3 as relayed by lead 26 in `to-lead.md` 17:47:13 BST: "3b (MODEL_FAMILY/RATING_ALGORITHM) = P3 item for WK-676 in the docs batch"; the `FR-345` text that states the same fact is SL-1878's Task 1, not written here.)


*(Dated 2026-11-08, docs batch 25, on to-lead "2026-11-08 09:02:21 GMT", P24, and to-lead "2026-11-08 09:40:05 GMT": also owns FD-2034's **C5** (role revocation, verdict "not started": `revoked_at` is honoured on read and has no writer) with **`06` FR-350**, which was on no Work.)*

### WK-677 — Approval policies, escalation, evidence enforcement, attestations

```yaml
id: WK-677
family: work
title: Approval policies, escalation, evidence enforcement, attestations
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 468): Approval policies, escalation, evidence enforcement, attestations | FR-351, FR-352, FR-353, FR-354, FR-355, FR-356, FR-357, FR-358, FR-359, FR-361, FR-363

*(Dated 2026-09-30 by the lead, on the maintainer's entry "2026-09-30 11:56:33 BST — DECISIONS: slice order after the split; FR-384 confirmed; FR-383 and FR-385 owners": `06` FR-385 (expedited changes, an `ApprovalPolicy` feature, `06` §4.2) was held by no roadmap row; it is already raised as `FD-1281`, whose register owner cell names this Work. It is **owned by this Work** and joins its requirement list by a dated amendment when its map plan is cut.)*


### WK-678 — **Approvals inbox with inline evidence**

```yaml
id: WK-678
family: work
title: **Approvals inbox with inline evidence**
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 469): **Approvals inbox with inline evidence** | FR-358 — "the screen where the platform earns its keep"

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `06` NFR-524 (the approvals inbox loads in < 1 s; full evidence renders progressively) join this Work's requirement list — it is the approvals inbox. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-679 — Audit explorer, chain verification, export

```yaml
id: WK-679
family: work
title: Audit explorer, chain verification, export
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 470): Audit explorer, chain verification, export | FR-368, FR-369, FR-370, FR-371, FR-372, FR-374, FR-375

*(Dated 2026-09-30 by the lead, on the maintainer's entry "2026-09-30 11:56:33 BST — DECISIONS: slice order after the split; FR-384 confirmed; FR-383 and FR-385 owners": `06` FR-383 (the uniform per-artifact history view, `06` line 179, route `06` §5.1 line 542) was held by no roadmap row. It is **owned by this Work** — its content (versions, transitions, actors, timestamps, justifications, diffs) is audit-derived. It joins this Work's requirement list by a dated amendment when its map plan is cut.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `06` NFR-521 (audit retention ≥ 7 years; the hash chain verifiable over the whole retained range) join this Work's requirement list — it is chain verification over the audit log. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


*(Dated 2026-11-08, docs batch 25, on to-lead "2026-11-08 09:02:21 GMT", P24, and to-lead "2026-11-08 09:40:05 GMT": also owns FD-2034's **C1** (the rename of the four shared names to `<type>.returned`), **C4** (FR-369's `entity_ref` form) and **C6** (`traces.py:297`: the first route to call it owes an event).)*

### WK-680 — Dossier generation, commentary blocks, PDF, point-in-time regeneration

```yaml
id: WK-680
family: work
title: Dossier generation, commentary blocks, PDF, point-in-time regeneration
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 471): Dossier generation, commentary blocks, PDF, point-in-time regeneration | FR-376, FR-377, FR-379, FR-380, FR-381

*(Dated 2026-09-30 by the lead, on the maintainer's entries "2026-09-30 11:52:53 BST — #983's closure sweep: accepted (no §13 verdict owed); DECISIONS on the recurrence and FR-384" and "2026-09-30 11:56:33 BST — DECISIONS: slice order after the split; FR-384 confirmed; FR-383 and FR-385 owners": `06` FR-384 (artifact dependencies / blast radius, route `GET /api/v1/artifacts/{ref}/dependencies`, `06` §5.1; view "Dependencies", `06` §5.3 line 588) was held by no roadmap row (`PL-1237` line 525). It is **owned by this Work**, confirmed by the maintainer, with two conditions: (i) this Work's map plan builds FR-384 — the dependency graph, its route and the view — in its **first slice**, before FR-379's bundle and FR-380's as-at regeneration, which reuse its down traversal; (ii) WK-681 reuses that slice for FR-382 and builds no second traversal. FR-384 joins this Work's requirement list by a dated amendment when its map plan is cut.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `06` NFR-522 (a full Rating Version's dossier in < 2 min, byte-reproducible) join this Work's requirement list — it is dossier generation. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-681 — Regulatory evidence export

```yaml
id: WK-681
family: work
title: Regulatory evidence export
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 472): Regulatory evidence export | FR-382

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `06` NFR-523 (a one-year regulatory export in < 30 min, self-contained) join this Work's requirement list — it is the regulatory export. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-682 — Model risk tiering, if OQ-636 is accepted

```yaml
id: WK-682
family: work
title: Model risk tiering, if OQ-636 is accepted
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 473): Model risk tiering, if OQ-636 is accepted | Small addition to Approval Policy


### WK-691 — **Proxy assessment** — an insurer-supplied reference table, association measures (mutual information, exposure-weighted AUC), evidence attached to the approval request

```yaml
id: WK-691
family: work
title: **Proxy assessment** — an insurer-supplied reference table, association measures (mutual information, exposure-weighted AUC), evidence attached to the approval request
status: active
created: 2026-08-14
owner: maintainer
phase: P3
```

From “Workstreams” (line 474): **Proxy assessment** — an insurer-supplied reference table, association measures (mutual information, exposure-weighted AUC), evidence attached to the approval request | Added 2026-08-15 by OQ-581's decision: `02` FR-91. **Evidence, never a block** — it belongs beside `04` FR-302's outcome disparity report, and both exist to inform a legal judgement the platform must not make


### WK-1251 — Production packaging and supply chain

```yaml
id: WK-1251
family: work
title: Production packaging and supply chain
status: draft
created: 2026-09-29
owner: maintainer
phase: P3
```

Opened `draft` 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 7: "Accepted: (a). A new **P3** packaging Work (FR-432, FR-433, FR-438 and the three NFRs), opened `draft` on the roadmap by the lead. NFR-526, 527 and 536 are measured under WK-1178. Nothing is built ahead of P3 (CLAUDE.md §0)." **It owns:** FR-432 (container images), FR-433 (the Helm chart and Kubernetes manifests, in P3 by `RL-1232` DP-1 (b)), FR-438 (signed images and an SBOM), and the three NFRs `CR-1247` Proposal 7 names: NFR-530 (RPO and RTO, with a restore exercised in CI), NFR-533 (which follows FR-438) and NFR-461. NFR-526, NFR-527 and NFR-536 are **not** this Work's; they are measured under WK-1178 in P2. **Nothing is built ahead of P3** (`CLAUDE.md` §0). Its activation is the maintainer's. **Minted 2026-09-29** at #916's merge turn, next after WK-1250 (working id 9671). *(Dated line, 2026-11-09, docs batch 33, by the auditor, on `to-lead` "2026-11-09 23:29:42 GMT" (1), amending the 2026-09-29 words of this line: NFR-526, NFR-527 and NFR-536 are each **carried to P3-A, "not measured at the P2 exit"**; no reading exists at the exit tree, and G4 reads them "carried, unread" (G4 MET AS CARRIED). The P2 close line lists the three.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:43:43 BST — PL 8022 RULED: DP-Q1 (b), DP-Q5 (a) + coverage sweep, DP-Q4 (b), DP-Q2 (a); red base @e1555803 OK (re lead 10:43:01)", DP-Q5 (a), which reads: "A planner proposes the later-phase Work row for it (07 platform operations), as a dated roadmap line in D16, citing this entry. Then LATER_PHASE_KINDS lists BLOB_GC with that phase and row." `07` FR-420 (blob garbage collection: reference-counted and conservative, audited and dry-runnable; `07` §3.3) was held by no roadmap row (`git show origin/main:docs/roadmap.md | grep -c FR-420` printed `0` at `ba68a6da`). It is **owned by this Work**, in P3, and joins its requirement list by a dated amendment when its map plan is cut. Its job kind `blob.gc` (`JobKind.BLOB_GC`, routed to `io` at `backend/src/app/platform/jobs.py:86`) has no handler and no submitter at `ba68a6da`; `BlobStore.collect_garbage` (`backend/src/app/platform/blobs.py:379`) exists, with tests as its only callers. **A precondition the map plan carries as its first limb:** at `ba68a6da` a reference is taken only by rating versions and traces (`git grep -n -E "blobs\.retain\(" ba68a6da -- backend/src` prints 3 lines, in `rating_versions.py` and `traces.py`), so a blob that a Dataset Version's tables or a Job result reference sits at `ref_count == 0`, which is the collector's selector. No non-dry GC run ships until every owner holds a reference or the selector reads the owners. The grace period is set against the restore window this Work's NFR-530 exercises (`07` FR-423). It is placement, not a P2 scope addition: nothing is built ahead of P3 (`CLAUDE.md` §0). If the coverage sweep the same entry orders places FR-420 with `01` FR-27 and FR-81 in a lifecycle Work, a later dated line moves it.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:51:08 BST — FR-420 → WK-1251 ACCEPTED; latent blob-GC DATA-LOSS finding: file in D16 (not D17) + a precondition line (re lead after 10:48:32)", item 3, which accepted the line above and ruled this precondition. **Precondition on this Work:** no non-dry `collect_garbage` is wired until every blob-owning artifact retains its blobs, proven by a DERIVED check (every `BlobStore.put` call site in `backend/src` is paired with a `retain` by its owning record, or is listed with a reason), and a dry-run report over a seeded database shows 0 live blobs selected.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 11:24:38 BST" (RL-1724 confirmed; FD-1715's check widened), which ruled that the derived check above and this precondition count **every `BlobRow` writer**, not `BlobStore.put` call sites only. The precondition's derived check therefore reads: every writer of a `BlobRow` in `backend/src` is paired with a `retain` by its owning record, or is listed with a reason. At `8eaf6d5f`, `git grep -nE 'BlobRow\(' 8eaf6d5f -- backend/src packages` prints two lines: the class definition (`backend/src/app/db/models.py:316`) and the only constructor, `backend/src/app/platform/blobs.py:186`, inside `BlobStore.put`; after SL-1722 (minted from working id 8026, `RL-1724`'s `blob.promote`), `promote_upload` is a second writer and is counted. FD-1715 carries the same widening.)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 11:00:31 BST — Line-read rulings: NFR-519 → marker only; FR-423 → WK-1251 (P3) with NFR-530, plus a no-real-data precondition (re lead 11:00)", and the maintainer's (by delegation) entry "2026-10-14 11:06:52 BST — D-list line-read RULED (35 ids; lineread-dlist-2026-10-14.md at ba68a6da) (re lead 11:06)", item 4: `07` FR-423 (PITR archiving, blob versioning/replication, a documented and tested restore) and FR-424, FR-425, FR-426 (a pluggable secret backend, secrets resolved at use, never logged or audited) are **NOT DELIVERED and owned by this Work, in P3**. NFR-530 (the CI restore exercise) is already this Work's (`CR-1247` Proposal 7, above). This supersedes `RS-708` line 241's "not started … deployment, Phase 2" for FR-423 by this dated assignment. The P2 closure record lists FR-423 and FR-424–426 as "deferred with owner WK-1251" (`CLAUDE.md` §13).)*

*(Dated 2026-10-14 by the lead, same two entries: **BINDING PRECONDITION**, as widened by 11:06:52 item 4: "No non-public data AND no production credentials or secrets are loaded into any deployed environment until FR-423, FR-424–426 and NFR-530 are delivered." It is also carried in the P2 closure record's open-items list. P2's demo uses freMTPL2, which is public, so it is unaffected.)*

### WK-1288 — Platform administration views: Settings and System status

```yaml
id: WK-1288
family: work
title: Platform administration views: Settings and System status
status: draft
created: 2026-09-30
owner: maintainer
phase: P3
```

Opened `draft` 2026-09-30 on the maintainer's entry "2026-09-30 07:07:58 BST — SCOPE DECISION: the P3 home for Settings and System status = a NEW P3 Work (option (a))", which completes the entry "2026-09-30 05:35:06 BST — SCOPE DECISION: #949 [FD-1284, cited by its working id in the entry], the `07` §5.3 platform views, option D (split by view)" (FD-1284 option D). **It owns, with each spec change listed first:**

- **`07` §5.3 System status (`/admin/status`).** **Spec changes first:** `07` declares no route that serves the view, and the cache hit rate it shows is not emitted. Then the backend route, then the view.
- **`07` §5.3 Settings (`/admin/settings`).** No spec change is named: the backend is built (`backend/src/app/api/settings.py`, `GET` at :58 and `PUT` at :72). The view only.
- **`07` FR-446** (settings precedence, the effective value and its source inspectable by an Admin), and **FR-443** and **FR-444** (metrics and health, which the System status view surfaces).

It is a P3 roadmap row only: **nothing is built ahead of P3** (`CLAUDE.md` §0), and it is **not a P2 scope addition**. Its map plan comes in P3; its activation is the maintainer's. (Amended 2026-09-30 by the lead, on the maintainer's entries 07:07:58 and 05:35:06. Minted as WK-1288 at #952's merge turn, 2026-09-30, with `python3 scripts/doc-id.py next --ref origin/main` at `df0d4635` printing 1288 (working id 9985 before the mint).)

### WK-1914 — Provenance and diagnostics views: the per-artifact `produced_by_job_id` display (narrowed FR-6) and the finer-level diagnostics view on the stored grouping chain (FR-109)

```yaml
id: WK-1914
family: work
title: Provenance and diagnostics views: the per-artifact `produced_by_job_id` display (narrowed FR-6) and the finer-level diagnostics view on the stored grouping chain (FR-109)
status: draft
created: 2026-10-25
owner: maintainer
phase: P3
```

Opened `draft` 2026-10-25 by to-lead 2026-10-25 11:32:17 GMT line 3, the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)". The line, verbatim in its part: *"E5 — ACCEPTED: a new P3 Work row, `draft`"* ... *"This dated line opens it; the lead adds the row in the review's PR citing this heading, the planner writes its map plan in P3, I set `active` then. Spec change first (§0): the shared `provenance` object is a P3 **OQ** (decision-maker), not an FR yet. E7.1 rides this row as 11:38:45 (B) accepted. The register's FD-1723 owner cell is updated by the auditor in the same PR."* **It owns:** the per-artifact `produced_by_job_id` display (`00` FR-6, narrowed 2026-10-22) and the finer-level diagnostics view on the stored grouping chain (`02` FR-109), with E7.1. **Spec change first:** OQ-1910 (the shared `provenance` object; owner this row, re-pointed 2026-10-25 on the maintainer's entry "2026-10-25 11:47:56 GMT"), decided before this Work's map plan; it is not an FR yet. Its map plan comes in P3; its activation is the maintainer's. Working id 8228, reserved by the lead; it mints with the review's PR (item 34 of the common seat brief). It is a P3 roadmap row only: **nothing is built ahead of P3** (`CLAUDE.md` §0).

### WK-1915 — FR-127 `spliced` and `excess` loss treatments: parameters, fit path and `spec_hash`

```yaml
id: WK-1915
family: work
title: FR-127 `spliced` and `excess` loss treatments: parameters, fit path and `spec_hash`
status: draft
created: 2026-10-25
owner: maintainer
phase: P3
```

Opened `draft` 2026-10-25 by to-lead 2026-10-25 11:32:17 GMT line 5, the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)". The line, verbatim in its part: *"E7.2 — ACCEPTED, the primary: a new P3 modelling Work row, `draft`"* ... *"opened by this line the same way as E5's row; spec change first — an **OQ** (decision-maker) for the splice-point / excess-layer parameter forms, then the FR-127 amendment with the Work's first slice. The fallback is not needed."* **It owns:** `02` FR-127's `spliced` and `excess` loss treatments (parameters, fit path, `spec_hash`), and, by the maintainer's entry "2026-10-25 11:47:10 GMT — Maintainer: CR 8219 — item 6 dated lines (T1, T2, FR-110 power(k)); §13 verdicts accepted with one owner correction", the deferred `power(k)` link of `02` FR-110 (a dated clause there). **Spec change first:** OQ-1911 (owner this row, re-pointed 2026-10-25 on the maintainer's entry "2026-10-25 11:47:56 GMT"), then the FR-127 amendment with the Work's first slice. Its map plan comes in P3; its activation is the maintainer's. Working id 8229, reserved by the lead; it mints with the review's PR. It is a P3 roadmap row only: **nothing is built ahead of P3** (`CLAUDE.md` §0).

**Goal:** RBAC, approvals, audit UI, model documentation generation.

**Demo-able outcome:** **`WF-702` end to end** — a custom objective authored, certified,
two-approver reviewed, used, and audited — plus a generated dossier that would survive
external review.



Much of the *write path* already exists from Phase 1 (§5). Phase 3 is largely the
**surfacing** of it — which is why it is comparatively low-risk despite being 43
requirements.

---

### WK-2104 — P3-B — unreached lifecycle states: Custom Objective and Custom Metric → deprecated, Peril Structure → archived

```yaml
id: WK-2104
family: work
title: P3-B — unreached lifecycle states: Custom Objective and Custom Metric → deprecated, Peril Structure → archived
status: draft
created: 2026-11-08
owner: maintainer
phase: P3
relates: [FD-2034, FD-1723, FD-2064, OQ-2063, OQ-2037, CR-2103, FR-163, FR-154]
```

Opened `draft` (working id 8418; minted 2026-11-08 as WK-2104) by to-lead "2026-11-08 09:40:05 GMT", the maintainer's opening of this Work (P24 of the §14 review, CR-2103, accepted to-lead "2026-11-08 09:02:21 GMT"); the landing was delegated to the planner of docs batch 25, quoting that stamp.

***Dated line, 2026-11-09*** (docs batch 30, by the executor), on the maintainer's "2026-11-09 12:08:21 GMT" entry, Q7: "the WK template's owner field reads maintainer (document-ids §1.6); WK-2104's 'lead' is corrected to maintainer by a dated line in batch 30." The `owner:` field above read `lead` from the minting on 2026-11-08 and now reads `maintainer`; nothing else in this row changes.

**Scope.**

1. FD-2034 C2: the 6 `→ deprecated` edges and two routes for Custom Objective and Custom Metric, with OQ-609's selection refusal.
2. FD-2034 C3: Peril Structure `→ archived`, 3 edges, one route.
3. FD-2064.
4. OQ-2063 and OQ-2037, decided before the first slice.

**Exit criteria.** Every declared transition in scope is reached by a journey test and emits its audit event (FD-1723 FR-7's rule); the spec's §5.1 tables name each route; `req-coverage.py` marks each FR the Work claims.

**Slices:** cut by the planner at P3 start.

### WK-2112 — P3-A — spec-host measurement

```yaml
id: WK-2112
family: work
title: P3-A — spec-host measurement
status: active
created: 2026-11-11
owner: maintainer
tree: fcfd7746c6e95d322e5a7f307d4e83d4563fd0ca
phase: P3
corrected_by: []
relates: [CR-2103, CR-2110, WK-1178, FD-1836, FD-1411, FD-2007, FD-2009, FD-2033, FD-2077, FD-2105]
```

***Dated line, 2026-11-11 10:58:58 GMT — OPENED*** (the maintainer's act, by delegation, on D-5 and the accepted §14 review; written by the planner in the P2-close docs batch under working id 8425). The maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, MY ACTS: "P3-A OPENED (draft → active) with the opening items of P3-WK-drafts 196357ab59ac". The row is opened and made `active` in that one act; it never stood `draft` on main. Its basis is `CR-2103` P16 (D-2 (b)), verbatim: "One P3 Work on a 16-core host of the `02` NFR-475 class, for measurement and P3's demos. Measure first, fix second." `CR-2103` P16 also says: "A dated G4 line says nfr-bench-1 is single-tenant but **not** that host. **That a non-e2 host removes FD-2033's stall is an assumption until read or measured**".

**Opening items**, from `scratch/plan-p3wk/P3-WK-drafts.md` (local, sha256 prefix `196357ab59ac`) §5, as to-lead "2026-11-09 16:43:34 GMT" (2) lists them, verbatim:

1. FD-1836, FD-1411, F38.
2. NFR-490 +537% with the scorer-vs-HTTP diagnosis. **Corrected by `to-lead` 2026-11-09 18:38:40 GMT (1):** NFR-490's carry reads "+537.2% in process, 76% engine-side trace cost, 24% our _build_trace; P3-A measures on the spec host; any product change to trace building is P3-C's"; the scorer-vs-HTTP diagnosis belongs to NFR-489 and goes on FD-1836's carry.
3. FD-2077, FD-2009 (spec-host re-read).
4. NFR-456's 16-core clause.
5. The GBM clause of NFR-489.
6. The multi-process generator (FD-2105's client-ceiling limb).

**Opening item added at the opening, 2026-11-11** (by the planner, on lead 33's instruction of that day, which adopts aud-p2close's reading): **F43 L3, NFR-454's p99 < 50 ms server-side limb.** The basis is the maintainer's ruling of to-lead "2026-11-10 00:54:21 GMT" (2), verbatim in its part: "L3 (NFR-454 p99 < 50 ms server-side) is a measurement limb: it stays on F43's register row unchanged, and the P3-A opening carries it only if CR-2110 G4 reads NFR-454 unread at T — checked at the opening, not tonight." It was checked at the opening. `CR-2110`'s G4 table (`:286` to `:327`) has no NFR-454 row, and NFR-454 appears in that record only at `:1340`, F22's named gap. So NFR-454 is unread at T, and this Work carries the limb. F43's register row is not changed.

**Carried here by ruling since** (the same drafts, §5): NFR-494, "unread at S1–S3" (to-lead 2026-11-09 23:28:22 GMT (1)); NFR-526, NFR-527 and NFR-536, each "not measured at the P2 exit" (23:29:42 GMT (1); WK-1178's re-owning line); NFR-500 and NFR-477, measurement (23:29:42 GMT (2)); NFR-488's GBM diagnostics limb, the spec-host measurement (18:38:40 GMT (2)). **Signed placements** (to-lead 2026-11-09 14:53:21 GMT): F22's NFR-454, NFR-455, NFR-456, NFR-457, NFR-518 and NFR-520 (performance budgets, measured on the spec host); NFR-1443, the G4 carry, measurement class. D-3 (to-lead 2026-11-09 16:27:43 GMT): NFR-489's budgets stand, and FD-1836, FD-1411 and F38 are carried here by name.

**Also in scope, by reference and not restated** (RFC-756): the P3-A row of [`CR-2110`](closures/CR-02110-phase-record-2-rating-engine.md) §Re-owning map and the additions by ruling under it, with one exception. **NFR-490's result-identity limb (register `:445`) is not this Work's:** it is WK-2113's (P3-C), by to-lead "2026-11-09 16:37:51 GMT", and `CR-2110`'s line at `:1291` is corrected to say so by a dated line in the same batch. NFR-490's overhead limb (+537.2%) stays here (item 2).

**Exit criteria:** not drafted. `CR-2103` P16 gives its plan to the planner ("maintainer opens; planner writes its plan"); the Work's one `PL-` proposes them, and the maintainer accepts them.

**Slices:** cut by the planner in that plan.

### WK-2113 — P3-C — product: correctness carries and unreached views

```yaml
id: WK-2113
family: work
title: P3-C — product: correctness carries and unreached views
status: active
created: 2026-11-11
owner: maintainer
tree: fcfd7746c6e95d322e5a7f307d4e83d4563fd0ca
phase: P3
corrected_by: []
relates: [CR-2103, WK-1178, FD-1219, FD-1220, FD-1240, FD-1246, FD-1283, FD-1284, FD-1331, FD-1335, FD-1366, FD-1414, FD-1491, FD-1495, FD-1573, FD-1576, FD-1589, FD-1597, FD-1619, FD-1624, FD-1654, FD-1664, FD-1671, FD-1703, FD-1706, FD-1723, FD-1745, FD-1751, FD-1754, FD-1756, FD-1783, FD-1796, FD-1798, FD-1954, FD-1963, FD-1978, FD-1983, FD-2031, FD-2058, FD-2099, FD-2100, FD-2101, FD-2108, FD-2109, OQ-1285, OQ-1617, OQ-1672, OQ-1784]
```

***Dated line, 2026-11-11 10:58:58 GMT — SIGNED*** (the maintainer's act, by delegation, on D-5 and the accepted §14 review; written by the planner in the P2-close docs batch under working id 8426). The maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, MY ACTS: "the P3-C and P3-D rows SIGNED as drafted (P3-C first act the FD-1671 probe; P3-D first act the FD-1489 braces check)". The row below is the draft of `scratch/plan-p3wk/P3-WK-drafts.md` (local, sha256 prefix `196357ab59ac`), verbatim but for the id, `created:` and `tree:` (the P2 exit tree T of `CR-2110`), with the draft's scope markers dropped. Its first act is the FD-1671 probe. "Q1" to "Q7" are the drafts' questions, each ruled at to-lead "2026-11-09 12:08:21 GMT". Status `draft`, as drafted: its activation is the maintainer's.

***Dated line, 2026-11-13 19:53:34 GMT — ACTIVATED*** (the maintainer's act, by delegation, riding the PR of its first slice, SL 2124). The maintainer's entry "2026-11-13 19:53:34 GMT — Maintainer: RULINGS R1–R3" in `to-lead.md`, (R1), verbatim: "WK-2113 (P3-C) goes draft → ACTIVE by my dated line of this stamp, riding S1's PR: its first slice is a HIGH correctness fix on my GO, which is activation in fact; the line says so." `status:` above read `draft` from 2026-11-11 and reads `active` from this line; the SIGNED line's "Status `draft`, as drafted: its activation is the maintainer's" is superseded by it.

Opened `draft` at the P2 close by the maintainer's line, on `CR-2103` P25 and P19 (a). It takes the **product-code** carries of WK-1178 and of closed Works. The register's F-series rows (F6, F43, F53, F55, F62) have no id form `relates:` accepts, so they are named here only.

**First act.**

1. **FD-1671: severity LOW on record; probe first; money-rule exposure unproven** (`to-lead` 2026-11-09 23:29:42 GMT (2), 23:38:05 GMT). A decimal Rating Input crosses `POST /score` as binary float. LOW stands on the record's reason: past the parse the engine evaluates in binary float by ruled design (FR-244), so the parse adds no loss the rating path does not already admit. "A §7 money-rule risk" is the reason for its order and for naming it in the P2 close line, not a severity. **The first step is the probe:** a Rating Input over 15 significant digits through `POST /score` against the same input as Decimal in pricing-core, the priced result compared to the minor unit. The rating is then confirmed LOW or raised by a dated line on the probe's result, never on words.

**Scope.** Groups are for reading, not a slice cut.

1. **Published contract and shapes.** FD-1335 Part B (three routes). FD-1366: `POST /sub-graphs` and `POST /sub-graphs/{slug}/versions` take `dict[str, Any]`; on WF-699 step B7, a contract-only gap, validated at run time. FD-1703: the job-events `data` dict has no `model-schema` owner. F62: the two-key `timing_ms` shape has no test (Q3).
2. **Errors and text reaching a sink.** FD-1219. FD-1220. FD-1589 rows 2, 3, 4, 5, 6, 7, 9, 10, 11 (Q2) and row 8 through `SL-1601` (Q4). FD-1597 (the 422 `FieldError` echoes a dict key unmasked, `safe_error` masks it; owner P3-C, `to-lead` 2026-11-09 23:29:42 GMT (2)): the lead's ruling on the UI trade is still open, options (a) to (c). FD-1654.
3. **Rating evaluation.** FD-1240: a governed spike, then an `ADR-706` addendum, then the pin moves with `skills-map.md` and `03` §8. FD-1246. F55. FD-1331 (FR-275). FD-1619 with OQ-1617. FD-1624: fix or accept is unmade among the row's (i) to (iii). FD-1671 with OQ-1672: the first act above. FD-1783 with OQ-1784. FD-1796. FD-1798. FD-1495's limb, RL-1470 Ruled 9. FD-1754's real GBM Factor support: **no OQ exists; one is owed before a slice** (`CLAUDE.md` §0).
4. **Rating operations.** FD-1414's model-approval limb (11 models, 15 versions). FD-1491. FD-1576 and FD-1983: **the P26 Dislocation Run budget NFR comes first**, spec only, the decision-maker's. FD-1573. FD-2058.
5. **Deployment, scoring and roles.** F43 L1 (FR-250): **DISCHARGED** by a dated line citing S3's D5.12 log `D512-n1-N4.log` (`to-lead` 2026-11-09 23:28:22 GMT (3)): "a reading of `live` on 374a22bf, which main contains — unmet, but exactly the reading L1 lacked"; F43's other limbs unchanged. F53: an `UPDATE`-refused test as `gip_app`. FD-1963: red-first on a planted membership; **the row's deadline was the exit demo, and no code lands after the freeze, so it needs a dated line at the close.** FD-1706: the unit test RL-1712 names.
6. **Modelling and data.** F6 (FR-59, `unrun_layers`, on no roadmap row, not started). FD-1723's FR-14 and FR-15. FD-1745: which side is wrong is unruled; the 5 M measurement stays with P3-A. Dated clause (`to-lead` 2026-11-09 23:28:22 GMT (4)): "the labelled true-5 M fit ran once at S3 (249.38 s, 10,674 MB, within the essay's MemoryMax 30 G); the fit clause is exercised once at 5 M; the diagnostics at that scale are not measured (NFR-488's limb)"; the carry stands. FD-1751 (FR-174, FR-175, FR-177). FD-1756: Polars 2 and PyArrow, a governed major upgrade. FD-2031.
7. **Views** (Q6: no owning Work, so each here says "view"). FD-1283's Deployments view, with OQ-1285 (WK-675 Slice 12). FD-1284's Jobs and Job detail views (WK-675 Slices 13, 14, whose row blocks are on draft branch `pl-9582-wk675-s4-leaf`). FD-1978.
8. **Spec against code, side unjudged.** FD-1664. FD-2099, FD-2100 and FD-2101: which side is wrong is the first act, per limb. FD-2100 moved here on Q5, all limbs but 3 (WK-1251); limb 10 is placed by this Work: Jobs here, `/admin/*` with WK-1288.
9. *(Moved: FD-2106 is P3-D's, `to-lead` 2026-11-09 15:03:02 GMT (1).)*
10. **From the signature pass (`to-lead` 14:53:21).** F22's ids FR-365, FR-378, FR-411, FR-427, NFR-458 (risk_tier, mandatory commentary blocks, scheduled jobs, secret audit, audit completeness). FR-207's two `custom_objective_ref` residuals, by the maintainer's dated line at this row's opening.
11. **The near-bound constant (O-7, `to-lead` 2026-11-09 12:07:49 GMT).** `NEAR_BOUND_FRACTION` (`scripts/measure-p2-nfr-sweep.py`, at `c019d4671112`) is a frozen constant Friday's factor cannot reach: SL-1736's A3 reads "not reachable at the frozen constant on this tree", carried as a limb to P3-C ("product constant"), not a red.
12. **The B9 route test (FD-1954; `to-lead` 2026-11-09 15:58:49 GMT).** The owed code limb, CARRIED by name: the FR-227 route test that B9's float refusal is owed (`to-lead` 2026-10-26 14:10:47 GMT). At the frozen tree `examples/fremtpl2/journey.py:497` still calls `self.skip("B9")` and `backend/tests/test_wf699_journey.py:47` pins "KNOWN GAP B9: FD-1490"; the demo prints B9 as a known gap (FD-1490). No code before Wed 11. **Split by `to-lead` 2026-11-09 16:43:34 GMT (1):** the FR-227 route test, red-first, stays here; the asserted 422 probe replacing B9's Skip and the journey-test pin go to P3-D (its item 11).
13. **From the SL-1913 rehearsal, by minted id.** FD-2108 (MEDIUM): WF-701's lifecycle has two Job waits of about 500 s each (K2 compile to the dev precondition; C7(ii) to C7(iii)); the cause is unread, a polling or scheduler interval the first suspect (`to-lead` 2026-11-09 21:10:32 GMT (c)). FD-2109 (LOW): `RatingVersionView.vue` does not re-render on a pushState to another version's URL; not diagnosed (21:10:32 GMT (d)).
14. **NFR-490's "never changes the result" limb (register `:445`; `to-lead` 2026-11-09 16:37:51 GMT).** Re-owned by subject from WK-1178: a determinism check of the traced path. S3 did not measure it. The overhead limb (+537.2%) is P3-A's.

**Exit criteria.**

1. Every item above is discharged by the event its register row names, or takes a `CLAUDE.md` §13 verdict by dated line.
2. Each OQ named above, the OQ owed for FD-1754, and the P26 NFR are decided before the first slice that depends on them.
3. Each requirement the Work claims is marked by `req-coverage.py`: FR-14, FR-15, FR-59, FR-174, FR-175, FR-177, FR-275. (FR-250 left this list with F43 L1's discharge, `to-lead` 2026-11-09 23:28:22 GMT (3).)
4. **Kind test (P25):** `git diff --name-only origin/main...<slice>` for every slice shows a product path (`packages/*/src`, `backend/src`, `frontend/src`, `deploy/`, `docs/specs`, `docs/workflows`), or only tests of product code. A slice touching `scripts/`, `.claude/` or `.github/` belongs to P3-D.

**Slices:** cut by the planner at P3 start.

#### SL-2124 — WK-2113 S1 — FD-1495 limb: the control-intent guards test every interaction's operands

```yaml
id: SL-2124
family: slice
title: WK-2113 S1 — FD-1495 limb — the control-intent guards test every interaction's operands (feature guard, rate-table key guard, seed; fail closed on a missing operand)
status: active                 # draft → active → closed | retired (§1.2a)
created: 2026-11-13
owner: lead
tree: 2ba0d0d53142dacd6550cb314a4d65685b612bd1
phase: P3
work: WK-2113
corrected_by: []
relates: [FD-1495, LG-2125, OQ-2126, OQ-2127, OQ-2128, FD-2129, FD-2130, FD-2131]
```

*Dated 2026-11-13 by the executor (exec-sl8429), on the maintainer's GO "2026-11-13 19:51:15 GMT — Maintainer: FD-1495 PROBE READ" in `to-lead.md` (severity HIGH, seven conditions): the slice is `active`. `FR-88` and `FR-240` are clarified, the ledger is `LG 2125`, the open question is `OQ 2126`. WK-2113's own status line is not changed by this row.*


#### SL-2132 — WK-2113 S3 — FD-1495 limb B1/B2: stored bundles are re-validated and refused

```yaml
id: SL-2132
family: slice
title: WK-2113 S3 — FD-1495 limb B1/B2 — a stored bundle that prices on a control operand is refused at load, at submit, deploy and rollback, and by the algorithm save (design (C)+(B), fail closed); the read-only sweep
status: active                 # draft → active → closed | retired (§1.2a)
created: 2026-11-13
owner: lead
tree: 5d2189a363b7ec781b772f7fe3d3aae6f2c55385
phase: P3
work: WK-2113
corrected_by: []
relates: [FD-1495, LG-2133, SL-2124, FD-2135, OQ-2134]
```

*Dated 2026-11-13 by the executor (exec-sl8436), on the maintainer's entries "2026-11-13 19:58:03 GMT — Maintainer: S3 RULED" (design (C)+(B), eight conditions), "21:17:39 GMT — S3 PLAN READ" (the GO; B2 (i), DP-1 to DP-3) and "21:23:21 GMT — S3 PREP READ" (hash-only versions fail closed; re-validation at submit and deploy, not at the decision): the slice is `active`, stacked on SL 2124 (S1). The ledger is `LG 2133`. WK-2113's own status line is not changed by this row.*


#### SL-1601 — WK-1178 P3 carry — FD-1589 row 8, remedy (c), B1 and B2: the model-schema validator messages no request reaches, rewritten input-free

```yaml
id: SL-1601
family: slice
title: WK-1178 P3 carry — FD-1589 row 8, remedy (c), B1 and B2 — the 41 handler-built and 47 system-produced model-schema validator messages rewritten input-free, with the 5 graph signals pending the FR-215 step_id pattern (DP-10, ruled P3)
status: draft                  # draft → active → closed | retired (§1.2a)
created: 2026-10-10            # original date 2026-10-10, set at the draft; minted 2026-10-10
owner: planner                   # cut by the planner (draft); lead dispatches (active)
tree: fe0b0627590307259ec6d56be7f73115cf245092
phase: P3
work: WK-2113
corrected_by: []
relates: [FD-1589, SL-1600]
```

Moved to P3 by the lead's entry "2026-10-10 16:07:46 BST — RULINGS on PL 9955 re-sized (@688d639e, ≈4.8 lane-days): DP-9 = A in P2, B1/B2 to P3; DP-8 (b) with an identifier-pattern constraint; DP-5 extension YES", DP-9: *"B1/B2 (≈2.7 lane-days, messages no request reaches) MOVE TO P3 … A dated P3 row (owner WK-1178) records them by count with the planner's list"*. **It records, by count at `fe0b0627`:** **B1**, 41 free messages in 19 validators of classes built in a handler from a user's create body; **B2**, 47 free messages in 27 validators of system-produced models; and the **5 graph signals** (`GraphUnresolvedRefError` ×3, `GraphCycleError` ×2), pending the FR-215 `step_id` pattern, which PL-1599's DP-10 asked for and the lead ruled at "2026-10-10 16:23:12 BST" a P3 spec change (`step_id` carries no schema pattern, so DP-8 (b) cannot name a step until it lands; graph messages name no step meanwhile, which is correct behaviour). The site lists, by `file:Class.validator`, are PL-1599's Appendix A; P3 plans from them and re-derives them at its own base. Until this row's work lands, slice A's guard holds these sites by exact count in `_RESIDUAL`, and DP-5's allow-list already gives any stored refusal from them input-free fixed text. Each is rewritten to field and rule only, raised as `InputFreeError`; the last P3 slice deletes `_RESIDUAL`. ≈2.7 lane-days as ruled (B1 ≈1.3, B2 ≈1.4). **Not a cut-ladder rung:** it was never in the P2 baseline. **Activation needs:** `SL-1600` (slice A) merged, because both change `_RESIDUAL` (RL-1263); the FR-215 `step_id` pattern (DP-10, a P3 spec change) landed before the graph signals; a P3 plan; the maintainer's activation of P3 work. *(Cut 2026-10-10 by the planner (planner-remedy-c3) under working id 9958, reserved by the lead in its message to planner-remedy-c3 on 2026-10-10, free-checked on all origin refs and eta.)*

***Dated line, 2026-11-11 10:58:58 GMT — RE-PARENTED*** (the maintainer's act, by delegation; written by the planner in the P2-close docs batch). The maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, MY ACTS: "SL-1601 re-parented as the drafts say". The drafts name P3-C (`P3-WK-drafts.md`, sha256 prefix `196357ab59ac`, Q4, ruled at to-lead "2026-11-09 12:08:21 GMT": "RE-PARENTED at the P2 close by a dated line to the P3 row that owns its subject"). The `work:` field above read `WK-1178` from the cut on 2026-10-10 and reads `WK-2113` from this line, because WK-1178 closed at the P2 close. The row moved here from under `WK-1288`, where it sat by position only. Its heading and `title:` keep their words as cut ("WK-1178 P3 carry"). Nothing else in the row changes: status `draft`, and its activation needs, stand.

#### SL-2118 — WK-2113 S2 — FD-1671: the score routes refuse what core refuses

```yaml
id: SL-2118
family: slice
title: WK-2113 S2 — FD-1671: the score routes refuse what core refuses
status: active                 # draft → active → closed | retired (§1.2a)
created: 2026-11-13
owner: lead
tree: 2ba0d0d53142dacd6550cb314a4d65685b612bd1
phase: P3
work: WK-2113
corrected_by: []
relates: [FD-1671, LG-2119]
```

The maintainer's GO (R2) of `to-lead` "2026-11-13 19:53:34 GMT — Maintainer: RULINGS R1–R3", severity MEDIUM, design (b): `POST /score` and `POST /score/compare` read the JSON numbers of a Quote Context as `Decimal`, scoped to those two routes, so `pricing-core`'s FR-273 guard is the one definition and the HTTP paths refuse an over-precision `decimal` Rating Input with `INPUT_CONTRACT_VIOLATION` as core does; red first, FR-239 held by the golden suite plus a property test. Ledger `LG-2119`. Dispatched in parallel with the first S1 slice (disjoint files).

### WK-2114 — P3-D — process and instruments

```yaml
id: WK-2114
family: work
title: P3-D — process and instruments
status: draft
created: 2026-11-11
owner: maintainer
tree: fcfd7746c6e95d322e5a7f307d4e83d4563fd0ca
phase: P3
corrected_by: []
relates: [CR-2103, WK-1178, FD-1193, FD-1214, FD-1215, FD-1216, FD-1218, FD-1227, FD-1238, FD-1338, FD-1354, FD-1381, FD-1413, FD-1479, FD-1480, FD-1489, FD-1684, FD-1725, FD-1801, FD-1820, FD-1954, FD-2010, FD-2029, FD-2030, FD-2073, FD-2102, FD-2105, FD-2106, OQ-1229, OQ-1960]
```

***Dated line, 2026-11-11 10:58:58 GMT — SIGNED*** (the maintainer's act, by delegation, on D-5 and the accepted §14 review; written by the planner in the P2-close docs batch under working id 8427). The maintainer's entry "2026-11-11 10:58:58 GMT — Maintainer: THE USER'S P2 CLOSE WORD" in `to-lead.md`, MY ACTS: "the P3-C and P3-D rows SIGNED as drafted (P3-C first act the FD-1671 probe; P3-D first act the FD-1489 braces check)". The row below is the draft of `scratch/plan-p3wk/P3-WK-drafts.md` (local, sha256 prefix `196357ab59ac`), verbatim but for the id, `created:` and `tree:` (the P2 exit tree T of `CR-2110`), with the draft's scope markers dropped. Its first act is the FD-1489 braces check. "Q1" to "Q7" are the drafts' questions, each ruled at to-lead "2026-11-09 12:08:21 GMT". Status `draft`, as drafted: its activation is the maintainer's.

Opened `draft` at the P2 close by the maintainer's line, on `CR-2103` P25 and P19 (a). It takes the **tools and process** carries. F-series rows are named here only, as for P3-C.

**First acts, in this order.**

1. **FD-1489, the `braces` check, at P3 start** (to-lead "2026-11-09 11:59:32 GMT" (B)): `npm view braces versions`. If a patched release exists, the acceptance lapses and the bump is this Work's first change. At `2ecdd7a3` the lockfile still pins 3.0.3 and #1441's diff has 0 `braces` lines.
2. **Dependabot #1440, #1441, #1443, #1444.** #1443's `ruff · mypy · import-linter · pytest` concluded `failure` at head `0ca3dd6156f4` (run 42158755540). **Its failure was not read**: `gh run view --log-failed` returned 0 bytes on this token. It is read before any merge, as ruled. Each PR's head will be stale by P3, so re-read it then.

**Scope.** Groups are for reading, not a slice cut.

1. **Docs-audit and register instruments.** F36. F66. F68 (candidate to close: its own discharge clause, S2 `71f5a220`, has fired). F79. F86. F89. F90. F113. FD-1215. FD-1216. FD-1381's two limbs of the 2026-11-08 line. FD-1480. FD-1725. FD-1684 at register `:395`. FD-2010. FD-2029. FD-2030. FD-2073. FD-1354's widened item: a sweep; any defect it finds in product text goes to P3-C.
2. **Ids and migration tools.** FD-1338. FD-1413 (both halves). FD-1479 (remedy A or B unpicked). FD-1820.
3. **Test infrastructure.** F40. F45 and F47 (**each row says it needs its own authorisation**). F46. FD-1218. FD-1227 with OQ-1229. FD-1801.
4. **Team runtime and watchers.** F30. F57 (the "withdrawn" claim has no record). F65 (`get_eta_updated` returns `None` on a seconds stamp). F69. F72. FD-1214. FD-1238 (the charter amendment stays the maintainer's).
5. **CI, dependencies and skills.** F26. F33. **The `docker buildx` pin:** `docker compose build` fails on buildx 0.13.1 (0.17.0 required); a host-tool version, no FD (`to-lead` 13:02:32 (2)). FD-2102: `numpy` declared in each importing package, or a dated ruling. **superpowers 6.3.0 to 7.0.0:** review the diff, decide, record in `.claude/skills/README.md`; a refresh needs the maintainer's approval and a security review (`CLAUDE.md` §12). OQ-1960, or decided at the close. Skills A2 (`gate-script`), A5 (`slice-close`) and A8 (seat lifecycle, options not a pick) from `scratch/p28/skills-gap.md`, routed "to P3" by the 09:15:29 entry with no Work named: **proposed here, strike if not wanted.**
6. **Measurement drivers.** FD-2105, its limbs: put `scripts/bench-deploy-path.py:142` in the D5.11 order and make `api()` print an `HTTPError`'s status and body; pass `-p` in `running_api_replicas`; the committed `record()` has no latency field, so a completed run prints no p99 (`:88-130`, `to-lead` 12:03:43). A further limb ruled at `to-lead` 10:52:33 (b), case (b) read at 11:00:59: the client-bound generator at 200 rps, written also as an input to P3-A (the spec-host measurement needs a multi-process generator). Two limbs ruled at `to-lead` 2026-11-09 18:35:07 GMT (2), (3): the v4 driver's hard-coded "rate=200 exit" label; its compose-up after the quiet bar (load_start 3.1–4.4).
7. *(Moved: FD-2100 is P3-C's, Q5.)*
8. **Trigger watch, no code.** F7 (FR-67): carried until a named exposure-ordered reader exists.
9. **From the signature pass (`to-lead` 14:53:21).** F93, this Work's first docs act: a dated amendment line on RFC-937 naming the exemption ruling and one on the ruling naming §1.5 (the maintainer's line). FD-1193, with the repository-settings parts the user's (owner-only settings). F22's ids NFR-459, NFR-460, NFR-464 (retention, recoverability, licensing).
10. **The demo journey's checks.** FD-2106: `examples/fremtpl2/journey.py:1295` B3 compares a twice-rounded product against a once-rounded premium, and fails only on an exact half-minor tie; fix direction: compare against the later quote's own `unrounded_minor` (`to-lead` 14:02:10). "moved from P3-C 15:0x, tooling by location" (15:0x = `to-lead` 2026-11-09 15:03:02 GMT (1)).
11. **The demo journey's B9 (FD-1954; `to-lead` 2026-11-09 16:43:34 GMT (1)).** The asserted 422 probe replacing B9's Skip (`examples/fremtpl2/journey.py:497`) and the journey-test pin (`backend/tests/test_wf699_journey.py:47`), red-first; tooling by location, like FD-2106. The FR-227 route test is P3-C's (its item 12).

**Exit criteria.**

1. Every item above is discharged by the event its register row names, or takes a `CLAUDE.md` §13 verdict by dated line.
2. Each changed check is proven red on deliberately broken input (`CLAUDE.md` §13).
3. The superpowers decision is recorded with its date, and each Dependabot PR is merged or closed with a one-line reason.
4. **Kind test (P25):** no slice changes non-test code under `packages/*/src`, `backend/src` or `frontend/src`. Exceptions, each named: FD-2102's `pyproject.toml` lines, and the Dependabot lockfiles.

**Slices:** cut by the planner at P3 start.

## P4 — Optimisation & Monitoring
status: active
opened: 2026-08-14
target: ~
gates: ~
exit criteria: ~
works: WK-683, WK-684, WK-685, WK-686, WK-687, WK-688, WK-689

### WK-683 — Demand models, price-variation reporting, elasticity with CIs

```yaml
id: WK-683
family: work
title: Demand models, price-variation reporting, elasticity with CIs
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 494): Demand models, price-variation reporting, elasticity with CIs | `04` FR-277, FR-278, FR-279, FR-280, FR-281, FR-282, FR-283


### WK-684 — Optimisation runs, constraints, binding analysis, frontier

```yaml
id: WK-684
family: work
title: Optimisation runs, constraints, binding analysis, frontier
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 495): Optimisation runs, constraints, binding analysis, frontier | FR-284, FR-285, FR-286, FR-287, FR-288, FR-289, FR-290, FR-291, FR-292, FR-293

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `04` NFR-503 (a 1.3 M-policy, 400-segment run in < 15 min incl. Monte Carlo), NFR-505 (run determinism to 1e-9), NFR-506 (infeasibility detected and explained within 60 s) and NFR-507 (the run, materialisation-acceptance and GIPP-result Audit Events; its materialisation limb is evidenced with `WK-686` and its GIPP limb with `WK-685`, this Work owning the row) join this Work's requirement list — each is a property of an optimisation run. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-685 — GIPP checks, price-walking, disparity reporting

```yaml
id: WK-685
family: work
title: GIPP checks, price-walking, disparity reporting
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 496): GIPP checks, price-walking, disparity reporting | FR-294, FR-297, FR-298, FR-299, FR-300, FR-301, FR-302

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `04` FR-295 (ENBP through the most-used new-business channel when the original is unavailable), FR-296 (the GIPP check records its product scope) and NFR-508 (GIPP evidence retained ≥ 7 years, exportable) join this Work's requirement list — each is a GIPP-check or GIPP-evidence property, this Work's title. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


*(Dated 2026-11-13, docs batch 35, by the executor, on the maintainer's ruling `to-lead` "2026-11-13 19:56:23 GMT" (BATCH 35 CELLS RULED), condition (5), cell L87 of `docs/findings/register.md`: **FR-257, limb (4), the GIPP limb, is carried to this Work** (GIPP, FR-294). Limbs (1) to (3) of FR-257 are delivered (#886, #1260 `db0642c4`, #1426 `db92a7bc`, per the register row). The register row F44 is re-owned here; this Work's status is not changed by this line. `CR-2110`'s register-read row: "Limb 4 carry → WK-685 (P4, GIPP, FR-294) … WK-685's row needs a dated FR-257 clause".)*

### WK-686 — Materialisation into rate tables

```yaml
id: WK-686
family: work
title: Materialisation into rate tables
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 497): Materialisation into rate tables | FR-303, FR-304, FR-305, FR-306

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `04` NFR-509 (no optimisation output reaches a live price except through `03`'s approval path; no write path from this module to a Deployment) join this Work's requirement list — it is the materialisation boundary. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-687 — Monitoring: monitors, drift, A/E, demand, rate achieved, operational

```yaml
id: WK-687
family: work
title: Monitoring: monitors, drift, A/E, demand, rate achieved, operational
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 498): Monitoring: monitors, drift, A/E, demand, rate achieved, operational | `05` FR-307, FR-308, FR-309, FR-310, FR-311, FR-312, FR-313, FR-314, FR-315, FR-316, FR-317, FR-318, FR-319, FR-320, FR-321, FR-322, FR-323, FR-324, FR-325, FR-326, FR-327, FR-328, FR-329, FR-330, FR-331, FR-332, FR-333

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `05` NFR-510 (a weekly run over 400 k quotes and 1 200 claims in < 10 min), NFR-511 (monitoring off the scoring latency path), NFR-513 (metric identity with validation/diagnostics by a shared suite), NFR-515 (metric history indefinite; evidence blobs ≥ 13 months), NFR-516 (monitor, rebaseline, threshold, alert-state and refit Audit Events; its alert limb is evidenced with `WK-688`, this Work owning the row) and NFR-517 (an outage loses no data; a missed run is backfillable) join this Work's requirement list — each is a property of a monitoring run or its record. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 11:06:52 BST — D-list line-read RULED (35 ids; lineread-dlist-2026-10-14.md at ba68a6da) (re lead 11:06)", item 4: "FR-441, 442 (log correlation beyond trace_id; OpenTelemetry spans) → the observability Work the roadmap names for 07 §… The planner cites the row; if none exists, P4 with WK-687." No roadmap row names an observability Work (`grep -niE 'observab|opentelemetry' docs/roadmap.md` finds none on a `WK-` heading at this batch's base), so `07` FR-441 (structured JSON logging with `trace_id`, `workspace_id`, `principal_id`, `job_id` and the entity reference) and FR-442 (OpenTelemetry spans across request, queue hop, worker and `pricing-core`) are **owned by this Work, in P4**. Placement only.)*

*(Dated 2026-10-14 by the planner, a transcription for the lead, on the maintainer's (by delegation) entry "2026-10-14 11:52:51 BST — PL 8030/SL 8031 DPs ruled; SL-1543 fixture fix accepted; NEW candidate: the recipe cast silently nulls unparseable values (re lead 11:51:03 / 11:52:02)", item (3): "FR-441/442 → WK-687 (P4) accepted, since no observability Work exists.")*


*(Dated 2026-11-06, CR-2071's PR, by the executor, on to-lead "2026-11-05 12:02:53 GMT" and to-lead "2026-11-06 09:58:14 GMT" (3): NFR-497's 99.95 % monthly availability target is re-homed to this Work from WK-674 (register F41; `PL-1237`: "deferred with an owner — WK-687"). A monthly availability figure can only be measured by the monitoring this Work builds. The degradation mechanism stays delivered, in WK-674.)*

### WK-688 — Alerting lifecycle and routing

```yaml
id: WK-688
family: work
title: Alerting lifecycle and routing
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 499): Alerting lifecycle and routing | FR-334, FR-335, FR-336, FR-337, FR-338, FR-453 (added 2026-09-29, `CR-1247` Proposal 5: both limbs, alert routing and deployment notifications)

**FR-453, both limbs** (`07`: signed webhooks for alert routing and for deployment notifications, with retries, backoff and observable delivery status) *(added 2026-09-29 on `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 row 5: "Accepted. OQ-1233 → (b): FR-453 (both limbs) is named on WK-688's row, and the OQ moves to Before Phase 4. FR-272's notification limb is deferred to P4. OQ-1234 (before WK-674 Slice 2) and OQ-1235 (before Slice 3) are ruled by the decision-maker.")*. So `03` FR-272's notification limb is delivered here, in P4, through FR-453's deployment-notification limb. WK-674 delivers FR-272's Audit Event limb in P2 (`RL-1232` DP-4).

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `05` NFR-514 (alert delivery within 5 minutes of the run; routing failures retried with backoff and surfaced) join this Work's requirement list — it is alert routing. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*


### WK-689 — Dashboards and monitoring packs

```yaml
id: WK-689
family: work
title: Dashboards and monitoring packs
status: active
created: 2026-08-14
owner: maintainer
phase: P4
```

From “Workstreams” (line 500): Dashboards and monitoring packs | FR-339, FR-340, FR-341


**Goal:** demand models, constrained optimisation, drift monitoring, GIPP consistency.

**Demo-able outcome:** **`WF-700` end to end** plus the monitoring half of `WF-701` — a rate
change proposed by the optimiser with GIPP evidence, deployed, then measured against what
it promised.



**Sequencing note:** WK-687 (monitoring) delivers value the moment Phase 2 is live and does
**not** depend on WK-683–WK-686. If Phase 4 is long, **pull monitoring forward** — a deployed
rating structure with no monitoring is the least comfortable state the platform can be in.

---

*(Dated 2026-10-14 by the lead, on the maintainer's (by delegation) entry "2026-10-14 10:57:10 BST — FD 8023 MEDIUM + trigger CONFIRMED; the D-list line-read GO (closed-phase + P2-scope only); later-phase D lines GO (re lead 10:56:41)", item 4 ("dated roadmap lines placing each on its module's Work … No line-read is needed: they are spec-only until their phase"): `05` NFR-512 (dashboard reads < 500 ms from persisted Monitoring Results; no on-request metric computation) join this Work's requirement list — it is a dashboard property. Placement only: nothing is built ahead of this Work's phase (`CLAUDE.md` §0).)*

## 10. Decision gates

Which open questions must be answered before which phase. Answer them in this order and
you never block on a decision you have not reached.

| Gate | Questions | Count |
|---|---|---|
| ~~**Before Phase 1a**~~ ✔ **all decided** | ~~OQ-541~~, ~~OQ-640~~, ~~OQ-557~~, ~~OQ-558~~ *all 2026-08-14*, ~~OQ-562~~ *2026-08-15, raised and decided inside the phase by driving the exit demo*, ~~OQ-547~~ ✔, ~~OQ-588~~ ✔, ~~OQ-590~~ ✔, ~~OQ-591~~ ✔, ~~OQ-592~~ ✔, ~~OQ-556~~ ✔ *all 2026-08-19, raised and decided inside the phase*, ~~OQ-548~~ ✔, ~~OQ-593~~ ✔ *2026-08-21, raised and decided inside the phase — FR-22's delivery precedes the exit demo, FR-161 is a WK-661 obligation*, ~~OQ-572~~ ✔ *2026-08-22, raised and decided inside the phase from the first measurement of NFR-479 — it gated WK-661's closure, because the answer changes whether a delivered requirement is in breach* | 14 (0 open) |
| **Before Phase 1b** — *re-opened 2026-08-22* | ~~OQ-546~~ ✔ *2026-08-14*, ~~OQ-573~~ ✔, ~~OQ-579~~ ✔, ~~OQ-644~~ ✔, ~~OQ-543~~ ✔ *all 2026-08-15*, ~~OQ-544~~ ✔, ~~OQ-563~~ ✔, ~~OQ-582~~ ✔, ~~OQ-583~~ ✔ *all 2026-08-17*, ~~OQ-577~~ ✔, ~~OQ-639~~ ✔, ~~OQ-586~~ ✔ *all 2026-08-18*, ~~OQ-648~~ ✔ *raised and decided 2026-08-23 — how a chosen workspace reaches the API: a verified `Workspace-Id` request header, checked against the principal's own memberships, absent one refused rather than defaulted (`07` FR-397). `W6b-11` is unblocked as a decision and waits on WK-692's backend half*, ~~OQ-565~~ ✔ *2026-08-19 — raised in WK-661 and never placed on this table until it was decided, so the gate it belonged to had already closed; it gates WK-664's dataset list, which is Phase 1b work*, ~~OQ-587~~ ✔, ~~OQ-589~~ ✔, ~~OQ-594~~ ✔ *all 2026-08-21, raised in WK-661 and never placed on this table until decided — FR-173 delivered with the decision, FR-138's trigger is Phase 1b's job-latency measurement, FR-117's first slice is Phase 1b's*, ~~OQ-595~~ ✔, ~~OQ-596~~ ✔ *both raised **and decided** 2026-08-22, out of the two modelling decisions taken that day — the first a live silent mis-fit, the second an unbounded diagnostics sweep. This gate had been closed since 2026-08-21; it re-opened rather than pretending they arrived earlier, and closes again the same day. Neither landed where its question pointed: FR-84 supersedes the offset **intent** on a layer argument, the duplication argument having failed checking, and half of the second was withdrawn as a no-op. Each raised a successor owned by WK-690, which is Phase 2 — placed at that gate rather than held here*, ~~OQ-599~~ ✔, ~~OQ-600~~ ✔ *both raised 2026-08-22 by W32-1's constraint guard and never placed on this table at all — the fifth time a question has been decided without appearing here, and the reason the count below is a recount rather than an increment. The first was decided 2026-08-22 (an inert `seed` keyword removed), the second 2026-08-23 into FR-158. Both gate Phase 1b slices, so they belong at this gate and not a later one*, ~~OQ-605, OQ-606, OQ-607, OQ-608, OQ-612, OQ-611, OQ-610~~ ✔ *placed 2026-08-26* | 28 (0 open) |
| **Before Phase 2** — *re-opened 2026-08-22* | ~~OQ-614~~ ✔, ~~OQ-615~~ ✔ *both decided by spike*, ~~OQ-575~~ ✔ *2026-08-17*, ~~OQ-576~~ ✔, ~~OQ-584~~ ✔, ~~OQ-616~~ ✔, ~~OQ-617~~ ✔, ~~OQ-619~~ ✔, ~~OQ-642~~ ✔, ~~OQ-632~~ ✔ *all 2026-08-18*, ~~OQ-571~~ ✔ *2026-08-22 — decided into FR-209 and FR-210; the continuous-effect gate it turns on is WK-690's, which is Phase 2 work*, ~~OQ-597~~ ✔, ~~OQ-598~~ ✔ *both raised 2026-08-22 out of the two modelling decisions taken that day and **both decided the same day**, before the gate they were filed against — the first into FR-86, the second into FR-177 and FR-178. Filing them here rested on a claim that held for one of them: "both have interim behaviour in place, so neither blocks" is true of `diagnostic`, which really is refused, and **false of the interaction**, whose skip-and-record leaves a sparse cross raising `UNSEEN_LEVEL_BEHAVIOUR_REQUIRED` out of `compute_gbm_diagnostics` (FR-178). Deciding both early cost one day and turned an interim nobody had exercised into a measured defect with a remedy. WK-690 still owns the slices; what it no longer owns is the choice*, ~~OQ-1185~~ ✔ *raised and decided 2026-09-28 by delegation: the spec's objective grammar is right, and WK-690's first slice fixes the parser (FR-144)*, ~~OQ-1187~~ ✔ *raised 2026-09-28: WK-673's attribution method, decided the same day on the F3 spike's record, exact Shapley with largest-remainder allocation*, ~~OQ-1223~~ ✔, ~~OQ-1818~~ ✔ *raised and decided 2026-10-18 inside the phase: whether a downgrade below a migration that introduced append-only artifacts is supported; decided (b), a documented forward-only policy, in `07` FR-416 as amended (`docs/specs/07-platform.md:555`); back-filled here 2026-10-22*, ~~OQ-1373~~ ✔ *raised 2026-10-01, decided 2026-10-08 inside the phase: what NFR-500's "sampled-trace schema" names; decided (a), the `Trace` contract after the F35/F55 trim measured uncompressed, by RL-1519 (DP-F35-3); the closing text of that ruling is applied to both mirrors in this batch*, ~~OQ-1453~~ ✔ *raised 2026-10-01, decided 2026-10-05 inside the phase: whether NFR-489's real-time p99 ceiling covers traced requests; decided (a), it governs untraced requests and NFR-490 bounds a traced one*, ~~OQ-1789~~ ✔ *raised and decided 2026-10-18 inside the phase: the run-time budget of the exit demo's two Dislocation Runs; decided (A), keep the 1,500 s demo cap. Its revisit trigger (a quiet journey over about 1,400 s at SL-1711's gate reopens the cap before SL-1711 merges) has not fired: SL-1711's gate-of-record WF-699 journey printed "journey done in 1074s"; that run was not in a quiet window, and contention only lengthens a run, so a quiet run would also stay under about 1,400 s* | **20 (0 open)** — *recounted 2026-10-25 from the row's ids (dated by the lead, on RL-1908 and the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)", line 1): two ids, OQ-1222 and OQ-1224, moved to the Before Phase 3 row, each with a dated move line there. Before that:* 22 (2 open) — *recounted 2026-10-22 from the row's ids: three ids placed and decided (one earlier the same day). Before that:* 19 (2 open) — *recounted 2026-10-22 from the row's ids: one id placed and decided. Before that:* 18 (2 open) — *recounted 2026-10-11 (RL-1613): OQ-1223 decided. Before that:* 18 (3 open) — *recounted 2026-09-29 (`CR-1247` Proposal 5): one id moved to Before Phase 4 and one to Before WK-674 Slice 2. Before that:* 20 (5 open) — *recounted 2026-09-29 (`RL-1232`): two ids raised open. Before that:* 18 (3 open) — *recounted 2026-09-28 (WK-672 Slice 3): three ids raised open. Before that:* 15 (0 open) — *recounted 2026-09-28, for the two ids placed and decided that day.* Earlier, *recounted 2026-08-23: this read `13 (2 open)` while every one of its thirteen ids was struck. The two it meant were decided on the day they were filed here, and the count was written from the intent to file rather than from the row* |
| **Before WK-674 Slice 2** — *added 2026-09-29 (`CR-1247` Proposal 5)* | ~~OQ-1234~~ ✔ *decided 2026-09-30 by `RL-1296` (#935, minted from working id 9901): option (b), a field on the Approval Policy's environment-qualified `deployment` entry, empty by default, used only through an approval request whose predecessor-deployment evidence is its reason (owner WK-674, delivery in Slice 2); raised open 2026-09-29 on the maintainer's answer to `RL-1232` (Q848-2), moved here from Before Phase 2* | 1 (0 open) — *recounted 2026-09-30 (`RL-1296`): decided. Before that:* 1 (1 open) |
| **Before WK-674 Slice 3** — *added 2026-09-29* | ~~OQ-1235~~ ✔ *decided 2026-09-30 by `RL-1311` (#939, minted from working id 9903): option (a), an Environment-setting layer below the process override and above the workspace setting, with a per-key scope and Environment-only keys the process layer never supplies (owner WK-674, delivery in Slice 3); raised open 2026-09-29 on the maintainer's answer QDP-2 to `RL-1232`* | 1 (0 open) — *recounted 2026-09-30 (the ruling of #939): decided. Before that:* 1 (1 open) |
| ~~**Before WK-674 Slice 3 merges**~~ ✔ **all decided** — *added 2026-09-30 (the maintainer's P1 ruling on batch 10)* | ~~**OQ-1334**~~ ✔ *(raised 2026-09-30 in `FD-1333`: should `/score` serve a declared `decimal` output as a JSON string (typed), and may a `decimal` output carry money?) — decided 2026-09-30 by `RL-1343`: (a), a declared `decimal` output is served on every scoring path as an exact decimal string rounded once, and it may carry money; owner WK-1178, delivery immediately after WK-674 Slice 3 merges, no interim (the maintainer's entry "2026-09-30 22:43:26 BST"). Recounted at mint batch 12.* | 1 (0 open) |
| ~~**Before WK-673 Slice 3**~~ ✔ **all decided** — *added 2026-10-05 (the maintainer's item 6 of the 12:58:22 BST entry)* | ~~OQ-1450~~ ✔ *decided 2026-10-05 by RL-1449: option (c), a subset bundle's input contract and outputs are the baseline's with each delta whose change is in the subset applied, a removed input and a changed type included; with DP-2 (i), dependent changes share a group, refused up front. Raised 2026-10-03 by `RL-1394`; it gated SL-1387, which builds subset construction* | 1 (0 open) |
| **Before WK-690 Slice 1** — *added 2026-09-29* | ~~OQ-1266~~ ✔ *decided 2026-09-30 by `RL-1289`: `sympy==1.14.0`, cited by `02` §4.6/§4.7 via `uv.lock` (owner WK-690, delivery in Slice 1); raised open 2026-09-29 in `RL-1265`* | 1 (0 open) — *recounted 2026-09-30 (`RL-1289`): decided. Before that:* 1 (1 open) |
| **Before WK-675's map plan** — *added 2026-09-29 (the decision-maker's gate on `OQ-1231`, at the maintainer's instruction of 2026-09-29 19:49:56 BST)* | ~~OQ-1231~~ ✔ *decided 2026-09-29 by `RL-1261`, option (b); raised open 2026-09-29: whether `StepChange.own_change` is derived from step-definition equality instead of `consumed` equality (owner WK-675). Gated before the map plan, not the compare-view slice, because answer (b) adds backend scope to `POST /api/v1/score/compare` and `diff_traces` and so changes WK-675's slice cuts* | 1 (0 open) — *recounted 2026-09-29 (`RL-1261`): decided. Before that:* 1 (1 open) |
| **~~Before WK-675 S12~~ → Before Phase 3, relabelled 2026-10-25 (RL-1908)** — *added 2026-09-30; dated 2026-10-25 by the lead, on RL-1908 and the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)", line 1 (E3-C), and "2026-10-25 11:47:56 GMT — Maintainer: RL 8221's \"list budget\" = NFR-526 (API metadata reads p95 < 300 ms) — confirmed; WK-1914/8229 and the S12 tombstone accepted": Slice 12 moved to Phase 3 on 2026-10-03 (this file's dated line of that day), so this gate's one id moved to the Before Phase 3 row and this row stays as a tombstone, not a deletion* | *(none: its one id moved to the Before Phase 3 row on 2026-10-25, RL-1908)* | **0 (0 open)** — *recounted 2026-10-25 (RL-1908): one id moved to Before Phase 3. Before that:* 1 (1 open) |
| **Before WK-675 closes** — *added 2026-10-22* | ~~**OQ-1843**~~ **decided 2026-10-25 by `RL-1876`** *raised open 2026-10-22 on the maintainer's entry "2026-10-22 13:26:06 BST" (working id 8160; owner WK-675): whether a mount's input port may be mapped to an empty parent name, and which layer refuses it. Placed at WK-675's close, not a phase gate: FR-212 already refuses the artifact at save, so nothing blocks on it; the answer changes only where an author learns it, and it is not built in SL-1554* | 1 (0 open) |
| **Before WK-1250's Work close** — *added 2026-10-22* | **OQ-1591** *(raised 2026-10-10, owner WK-1250, stated "ruled before WK-1250's Work close": whether a batch run returns an engine trace on request (FR-258, FR-259's RL-890 clarification) or `trace` is always absent from the batch output; WK-1250 is active in P2, so the gate is live; back-filled 2026-10-22)* | 1 (1 open) |
| **Before the first slice that wires FR-420 garbage collection** — *added 2026-10-25* | **OQ-1943** *raised open 2026-10-25 (working id 8252; owner WK-1178): which role runs FR-420 blob garbage collection, the login role with a new `DELETE` on `blobs` or an owner/maintenance DSN job (recommendation (b)). Placed at the slice that wires a GC caller, not a phase gate: the sweep has no caller in `backend/src` and nothing blocks on it* | 1 (1 open) |
| **Before the first slice that wires an admin API for role grants and break-glass** — *added 2026-10-26* | **OQ-1944** *raised open 2026-10-26 (working id 8255; owner WK-1178): which role performs role grants and break-glass once an admin API wires `grant_role` and `grant_break_glass`, the login role with INSERT/UPDATE on `role_assignments`, a separate admin/owner DSN, or a SECURITY DEFINER function (recommendation (c)). Placed at the slice that wires an admin API, not a phase gate: neither function has a runtime caller today and nothing blocks on it* | 1 (1 open) |
| **At the P2 close** — *added 2026-10-26* | **OQ-1960** *raised open 2026-10-26 (working id; owner WK-675): whether to add `axe-core` and Playwright to `frontend/package.json` for a browser accessibility pass of NFR-463 (recommendation (i)); decided at the P2 close* | 1 (1 open) |
| **By Thu 5 Nov 2026** — *added 2026-10-26* | **OQ-1961** *raised open 2026-10-26 (working id; owner WK-1178): whether the float→`rust_decimal` carriage of a `model_call` result is asserted exactly or given a stated bound (`test_rating_glm_model_call.py` asserts `rel=1e-14` only); decide by Thu 5 Nov 2026* | 1 (1 open) |
| **Before S1b's PR is decided** — *added 2026-10-26* | **OQ-1950** *raised open 2026-10-26 (working id 8260; owner WK-1178): whether a database behind the tenant-marker revision is refused with FR-436's upgrade hint or with O5's missing-trigger message (recommendation (i), a revision check first). Placed after S1b's PR, not a phase gate: an interim test patch holds the test and nothing blocks on it* | 1 (1 open) |
| ~~**Before the FD-1439 fix plan mints**~~ ✔ **all decided** (FD-1439; discharged by S7, SL-1391, WK-673, the maintainer's (by delegation) 22:28:33 BST entry) — *added 2026-10-05* | ~~**OQ-1440**~~ ✔ *(raised open 2026-10-05: what latency budget a rate-table cells-diff page carries below `07` §1.3 R1's 2 s, on the rows and the parquet path; owner WK-673) — decided 2026-10-05 by RL-1441: (b) plus (e), one `03` §9 route NFR, p95 ≤ 300 ms after the first request for a key, measured at stated sizes, and a page cost bounded by its `limit`, applied by SL-1391 (S7, WK-673) (the maintainer's (by delegation) entry "2026-10-05 20:58:27 BST — FD 9487 and OQ 9486 drafts: the severity path accepted; OQ 9486 DECIDED as (b)+(e)")* | 1 (0 open) — *recounted 2026-10-05 (RL-1441): decided. Before that:* 1 (1 open) |
| **Before WK-673's declared-reference slice** — *added 2026-10-05* | ~~OQ-1496~~ ✔ *decided 2026-10-05 by `RL-1470` Ruled 9 (#1155): option (c), a model with a `control`-intent factor is scored only with each such factor held at a reference value a versioned artifact declares, and compile refuses it otherwise; a spec change to `02` FR-88 and `03` FR-240 comes first, then its own WK-673 slice, not a G2 blocker (owner WK-673); raised and decided 2026-10-05 from FD-1495* | 1 (0 open) |
| ~~**Before the FD-1424 fix plan mints**~~ ✔ **all decided** (PL-1562; WK-1178) — *added 2026-10-05* | ~~**OQ-1560**~~ ✔ *(raised open 2026-10-05: which numeric pairs beyond `money_minor` a declared output admits) — decided 2026-10-05 by the maintainer (by delegation), the 17:42:06 BST entry: (A1) `int` → `money_minor` refused, through an explicit `money_minor` expression step; (B3) widening only; delivered by the FD-1424 fix* | 1 (0 open) — *recounted 2026-10-05 (OQ-1560 decided). Before that:* 1 (1 open) |
| **Before the P2 exit demo** — *added 2026-09-29* | ~~FD-1244~~ ✔ *(`WF-699` D4 against FR-261)*, ~~FD-1245~~ ✔ *(`WF-699` E2 against FR-257)*: two findings placed by `CR-1247` Proposal 12; **both resolved 2026-10-08 by RL-1524** (dated 2026-10-25 by the lead, on CR-1907 and the maintainer's entry "2026-10-25 11:47:10 GMT — Maintainer: CR 8219 — item 6 dated lines (T1, T2, FR-110 power(k)); §13 verdicts accepted with one owner correction", "Records lagging the work"). RL-1524's resolving lines, quoting its **Ruled** section: *"DP-1 (FD-1244): OPTION (a): change the STEP (WF-699 D4 describes a break between two adjacent grid ages from an inverted band wider than the grid spacing; a narrower inversion may be missed until [the stronger form, an open question, id elided here so this row's recount is unchanged] lands), not FR-261."* and *"DP-2 (FD-1245): OPTION (a): E2 names `POST /rating-versions/{id}/submit` ... citing 03 FR-257 and FR-260."*; **OQ-1617** *(raised 2026-10-11, owner "WK-1178 or Phase 3 (named by the decision)": how a formula restated in a ZEN `expression` step is checked against the expression it came from, FD-1619's design question; placed here because the decision is what picks WK-1178 or Phase 3, so it must come before P2 stops being an option, and FD-1619 is resolved at the P2 close, fixed or carried with a named owner; back-filled 2026-10-22)*, **OQ-1672** *(raised 2026-10-12, owner WK-1178: whether a `decimal` Rating Input crosses `POST /score` as a JSON string or stays a number, FD-1671; placed here because FD-1671 is a WK-1178 finding dispositioned at the P2 exit and its remedy waits on this answer, which changes the public input contract; back-filled 2026-10-22)*, **OQ-1831** *(raised 2026-10-19, stated "P2", owner planner: whether `FR-239` says what a successful draft re-compile does to a Rating Version's bundle reference and that a bundle's identity is its `content_hash`; back-filled 2026-10-22)*, **OQ-1832** *(raised 2026-10-19, stated "P2", owner planner: whether k ≤ 6 is the product bound for attribution sets or `FR-263` needs a k ceiling; back-filled 2026-10-22)*, **OQ-1486** *(raised 2026-09-30, owner WK-1178: whether a Validation Rule Set is a Governed Artifact; no timing stated, and the gate its raising record suggested, before the validation-rule fix slice's leaf plan, passed when that slice closed 2026-10-05 with the question unplaced; a governance gap on a data gate, so the plan review decides it or carries it to Phase 3 with a named owner; back-filled 2026-10-22)*, **OQ-1579** *(raised 2026-10-10, owner WK-673: what a Dislocation Run does when the candidate's compiled bundle equals the baseline's; stated "decide before the pre-demo plan review", so its deadline is before that review opens; back-filled 2026-10-22)*, **OQ-1590** *(raised 2026-10-10, owner WK-673: whether the persisted structural diff carries a mounted fragment's inner steps; stated "decide before any slice renders the structural diff on the approval page, and before the pre-demo plan review", the later deadline placed here; the earlier trigger has not fired, no `structuralDiff` or `structural_diff` hit under `frontend/src` outside `generated` at f3462d8f; back-filled 2026-10-22)*, **OQ-1692** *(raised 2026-10-12, owner WK-1178: which A/E the platform defines for a diagnostic partition; no timing stated, and its finding FD-1691 (WK-1178) needs a G3 disposition at the P2 exit that waits on the answer; back-filled 2026-10-22)*, **OQ-1726** *(raised 2026-10-14, owner the decision-maker: which roles hold `audit:read`; stated "decided before the P2 phase close", and the exit demo precedes the close; back-filled 2026-10-22)*, ~~**OQ-1901**~~ ✔ *(decided 2026-10-25 by `RL-1909`: (ii), unpaginated with a cap of 500 Rating Versions per workspace, measured at each §14 review; it keeps this row for its revisit)* *raised open 2026-10-23 on RL-1900 DP-S10-3 (adopted 2026-10-23; working id 8206, owner WK-675): when `GET /api/v1/rating-versions` needs server-side pagination and filtering, and at what workspace size. Placed at the plan review before the P2 exit demo: `SL-1552` builds on the unpaginated route, so nothing blocks on it; the answer sets the cap or the cursor* *(OQ-1901 joined 2026-10-25, to-lead 2026-10-25 11:32:17 GMT line 4)*, ~~**OQ-1906**~~ ✔ *(raised open 2026-10-21, owner WK-674; FD-1836: whether NFR-489's no-GBM p99 < 15 ms includes the requests FR-259's background sampling writes on the response path) — decided 2026-10-25 by the maintainer (by delegation), the "2026-10-25 11:37:51 GMT" entry, and RL-1905: option (a), include; a dated clarification of NFR-489's scope, not a budget change; placed here as the appointment for the nfr-bench-1 measurement session (Thu 30 to Fri 31 Oct) *[Correction 2026-10-29: the weekdays are Friday 30 and Saturday 31 Oct 2026; the dates govern. nfr-bench-1 was re-planned to Mon 2–Tue 3 Nov 2026 by the pause (the Thu 29–Fri 30 sessions lapsed), to-lead "2026-10-29 10:12:41 GMT".]*, which reads NFR-489 at the default rate)* *(OQ-1906 joined 2026-10-25, decided (a), to-lead 2026-10-25 11:42:32 GMT)* ~~**OQ-2035**~~ ✔ *(decided 2026-11-07, option D and the sub-question's (a), by the maintainer (by delegation), to-lead "2026-11-07 23:22:37 GMT", one reason corrected "2026-11-07 23:29:34 GMT"; the requirement is FR-2082, the code SL-2084)* *(OQ-2035 joined 2026-11-05, working id 8396, owner WK-1178: the rate-cell dp and rounding policy; the user decides at the §14 review on Mon 16 Nov 2026, ahead of Wed 18, to-lead "2026-11-05 21:07:22 GMT")* | **14 (9 open)** — *OQ-2035 struck 2026-11-07 (FR-2082 decides it, to-lead "2026-11-07 23:22:37 GMT"; a struck id still counts in the total). Before that:* 14 (10 open) — *OQ-2035 added 2026-11-05 (+1 total, +1 open). Before that:* 13 (9 open) — *OQ-1901 struck 2026-10-26 (`RL-1909` decides it; a struck id still counts in the total). Before that:* 13 (10 open) — *FD-1244 and FD-1245 struck 2026-10-25 (RL-1524 resolves the two findings; a struck id still counts in the total). Before that:* 13 (12 open) — *OQ-1906 added 2026-10-25, decided: one question joined from the removed row "Before the SL-1455 NFR-489 exit reading" (+1 total, +0 open). Before that:* 12 (12 open) — *OQ-1901 added 2026-10-25: one question joined from the removed row "Before the P2 exit demo's §14 plan review". Before that:* 11 (11 open) — *recounted 2026-10-22 from the row's ids: five questions added to the six already counted (the row counts findings and questions together; the recount snippet reads question ids only and so shows 9). Before that:* 6 (6 open) — *recounted 2026-10-22 from the row's ids: four questions added to the two findings the row already counted (the row counts findings and questions together; the recount snippet reads question ids only and so shows 4). Before that:* 2 (2 open) |
| **Before Phase 3** — *re-opened 2026-08-29* | ~~OQ-633, OQ-634, OQ-635, OQ-636, OQ-637, OQ-638~~ ✔ *2026-08-18*, ~~OQ-540~~ ✔ *decided 2026-08-15 — ADR-710, and it changes what WK-674 builds in Phase 2 rather than waiting for Phase 3*, ~~OQ-581~~ ✔ *evidence in Phase 3 (WK-691), never a block*, ~~OQ-620~~ ✔ *(raised 2026-08-29 from WK-671 Task 1.2; decided 2026-09-28 by delegation, option (b), into `03` FR-1186. It keeps this row for its revisit: whether a Rate Table Version is pinned by more than one Rating Version)*, ~~**OQ-1229**~~ ✔ *(raised 2026-09-29 from FD-1227, owner WK-1178: whether NFR-481's fitting determinism must hold across processes or only within one; decided 2026-12-14 by the maintainer on #2009: across processes and machines, at pinned library versions and the recorded OpenMP pool, applied as NFR-481's and FR-115's amendments of that date, ADR-2190)*, **OQ-1321** *(raised 2026-09-30 in `RL-1322`, owner WK-1178: whether a `lookup` step's output is typed from its reference table's declared column type; `number()` meanwhile)*, **OQ-1460** *(raised 2026-10-05 in `RL-1459`, owner WK-1178: whether a Peril Structure `model_call` carries per-peril risk-premium components as outputs (FR-249), and in what shape; re-decided at the 2026-10-09 checkpoint, else carried into Phase 3; WK-675 S6's FR-249 limb carried with it)*, **OQ-1539** *(raised 2026-10-05 in `RL-1538`, owner WK-1178: whether compile refuses a seeded rate table applied as an absolute relativity beside a `model_call` reaching its source model; decided after G2)*, **OQ-1750** *(raised 2026-10-16 on the maintainer's DP-1274-NUMERIC, owner WK-690: whether FR-95's "certainly numeric" rule reads a root `BinOp`'s operands, so a string concatenation is not refused at creation; WK-690 Slice 4 ships the literal rule meanwhile)*, **OQ-1784** *(raised 2026-10-17, status "deferred to Phase 3" in its own row: to what declared precision a fitted relativity is quantised in a rate-table cell, FD-1783 remedy (a); back-filled 2026-10-22)*, **OQ-1763** *(raised 2026-10-17, status "deferred to Phase 3", owner the decision-maker, Phase 3 plan: whether FR-190's reconciliation is restructured so an unknown-amount claimant is accounted for by design; back-filled 2026-10-22)*, **OQ-1782** *(raised 2026-10-17, status "deferred to Phase 3": whether a severity GLM's in-sample imbalance is corrected and how a pricing reconciliation is tested soundly; back-filled 2026-10-22)*, **OQ-1910** *(raised 2026-10-25 on the maintainer's entry "2026-10-25 11:32:17 GMT" line 3, working id 8222; owner WK-1914, the P3 Work row that line opens (re-pointed 2026-10-25 by the lead, on the maintainer's entry "2026-10-25 11:47:56 GMT", from "the P3 Work row" to its id): what the shared `provenance` object is that a provenance display reads (FR-6, narrowed 2026-10-22), and which artifacts carry it; spec change first, before that Work's map plan)*, **OQ-1911** *(raised 2026-10-25 on the same entry, line 5, working id 8223; owner WK-1915, the P3 modelling Work row that line opens (re-pointed 2026-10-25 by the lead, on the maintainer's entry "2026-10-25 11:47:56 GMT", from "the P3 modelling Work row" to its id): the parameters of FR-127's `spliced` and `excess` loss treatments and how each enters the fit, FR-128's reconciliation and `spec_hash`; decided in that Work's first slice, before the FR-127 amendment)*, **OQ-1931** *(raised 2026-10-25 by RS-1930 N2, owner WK-1178: whether FR-240 (c) still refuses when two graph names map onto one required slug and one is fed; recommendation (b), at the first slice touching `feature_map` aliasing)*, **OQ-1222** *(moved 2026-10-25 from Before Phase 2 by RL-1908, owner WK-1178: the `monotone` grid's GBM split thresholds; raised open 2026-09-28, WK-672 Slice 3)*, **OQ-1224** *(moved 2026-10-25 from Before Phase 2 by RL-1908, owner WK-1178: pinned Bandings, a `model-schema` change that moves every bundle hash; raised open 2026-09-28, WK-672 Slice 3, with a `monotone`-grid limb and an ordinal-inputs limb (WK-675) decided 2026-10-11 (a), opt-in, by RL-1613)*, **OQ-1285** *(moved 2026-10-25 from the Before WK-675 S12 row by RL-1908, owner WK-675: `/rating/environments` vs `/admin/environments`; Slice 12 moved to Phase 3 on 2026-10-03; raised open 2026-09-30 in PL-1286 (#920))* | **23 (13 open)** — *recounted 2026-12-14 from the row's ids (every `OQ-` id in the cell, an id inside `~~…~~` counted decided): OQ-1229 decided, no id added. Before that:* **23 (14 open)** — *recounted 2026-10-26 02:51:45 GMT by the lead (K rules, S2 re-merge): one id added (OQ-1931). Before that:* **22 (13 open)** — *recounted 2026-10-25 from the row's ids (`grep -o -E 'OQ-[0-9]+'` over this row, sorted unique, 22; the bold ones, 13): three ids moved in, OQ-1222, OQ-1224 and OQ-1285 (RL-1908; dated by the lead, on the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)", line 1). Before that:* 19 (10 open) — *recounted 2026-10-25 from the row's ids: two ids added (§14 review, decision-maker). Before that:* 17 (8 open) — *recounted 2026-10-22 from the row's ids: two ids added. Before that:* 15 (6 open) — *recounted 2026-10-22 from the row's ids (`grep -o -E 'OQ-[0-9]+'` over this row). Before that:* 14 (5 open) — *recounted 2026-10-16 from the row's ids. Before that:* 13 (4 open) |
| **Before Phase 3** — *a second row, added 2026-11-06 (SL-2060, PL-2059 DP-11; the row above carries its own recount and is not edited here)* | **OQ-2063** *raised open 2026-11-06 (working id 8392; owner the P2 closure record's carry-forward list): what a Rating Version's `retired` means, given that neither `live` nor `retired` is stored and no trigger for `retired` is specified (`03` §10, mirrored in `docs/open-questions.md`)* | 1 (1 open) |
| **Before Phase 4** | ~~OQ-621, OQ-622, OQ-623, OQ-624, OQ-625~~ ✔, ~~OQ-626~~ ✔ *resolved 2026-08-14*, ~~OQ-627, OQ-628, OQ-629, OQ-630, OQ-631~~ ✔, ~~OQ-560~~ ✔ *decided 2026-08-14 — out of scope*, ~~OQ-647~~ ✔ *raised and decided 2026-08-23 out of the scheduling decision: an idempotency key naming a Job that already failed. FR-404's 24-hour window is withdrawn, keys are permanent, and a terminally failed Job releases its key so the period can be attempted again (`07` FR-414). Decided at this gate rather than deferred to it because WK-687 would otherwise build FR-413 against an unanswered question; the code delta stays WK-687's*, ~~OQ-1233~~ ✔ *moved here 2026-09-29 (`CR-1247` Proposal 5): the owner of `07` FR-453's deployment-notification limb, accepted by the maintainer as WK-688 (P4); decided 2026-09-29 by `RL-1252`, which closes it. It keeps this row, because WK-688 delivers it here* | 14 (0 open) — *recounted 2026-09-29 (`RL-1252`): OQ-1233 decided. Before that:* 14 (1 open) — *recounted 2026-09-29 (`CR-1247` Proposal 5): one id moved here. Before that:* 13 (0 open) |
| **Deferred / any time** | ~~OQ-542~~ ✔, ~~OQ-545~~ ✔ *both decided 2026-08-14*, ~~OQ-559~~ ✔, ~~OQ-561~~ ✔, ~~OQ-564~~ ✔ *all decided 2026-08-14*, ~~OQ-574~~ ✔, ~~OQ-578~~ ✔ *amended 2026-08-23 — the decision stands, its two-number evidence clause is withdrawn*, ~~OQ-580~~ ✔ *all decided 2026-08-15*, ~~OQ-601~~ ✔ *raised and decided 2026-08-23 out of that amendment: what evidence stands beside an interaction candidate, once a per-pair exposure share is shown to be `1.0` by construction — its **holdout strength ratio**, the ranker's own statistic recomputed on the holdout partition and published against the in-sample value (`02` FR-168). Deferred no longer as a question; the panel that displays it is still unscheduled*, ~~OQ-585~~ ✔ *2026-08-18 — reopened by its own trigger, the first consumer of an aggregate interval*, ~~OQ-566~~ ✔ *2026-08-19 — a deferral with a trigger (FR-67), raised in WK-661 and never placed here until decided*, ~~OQ-618~~ ✔ *raised 2026-08-19 in the FR-137 slice and placed 2026-08-21*, ~~OQ-641~~ ✔, ~~OQ-643~~ ✔, ~~OQ-645~~ ✔ *all decided 2026-08-23 on the maintainer's instruction to resolve them: no Dagster (FR-413), no workspace quota (FR-415), and a local-only identity provider behind an opt-in profile (FR-398, FR-437). The middle one is a **rejection**, not the deferral its recommendation asked for — that deferral's trigger had been dead since ADR-710*, ~~OQ-646~~ ✔ *decided 2026-08-22 and left unstruck here for a day*, ~~OQ-569~~ ✔ *raised 2026-08-24 in WK-664 — whether a Column Profile's `pii_class` of `NONE` records "classified as not personal" or "never classified", and the same silence on `semantic_type`. Placed here because no phase blocks on it: the default is already live on every ingestion path and the frontend already renders it, so the answer changes what a displayed value **means**, not whether a slice can start. It is on this table on the day it was raised — six questions before it, each reached a decision before reaching a gate row, and the rows above record that as the defect it was*, ~~OQ-654~~ ✔ *raised 2026-08-24 in WK-664 — what `req-coverage.py` should do about three inflation modes that turned out not to be the three that were reported. Here rather than at a phase gate because it bears on every workstream close rather than on any one boundary: its live mode is clause-conflation, which no cheap instrument change reaches, so its legitimate discharge is a standing reporting rule plus a named §13 verdict on each conflated clause* ~~OQ-613~~ ✔ *raised 2026-08-26 out of the FR-141 ruling of that day — a surrogate's source is pinned by UUID while its slug-derived address resolves to the family's latest version; placed here because nothing blocks on it (the pin is exact; rendering and derived addresses are what is at stake)*, **OQ-550** *(re-opened 2026-09-28: its trigger fired, and it is now a WK-675 entry decision, due at WK-675's map plan)*, ~~OQ-551, OQ-552, OQ-553~~ ✔, ~~OQ-567, OQ-568~~ ✔, ~~OQ-570~~ ✔, ~~OQ-609~~ ✔, ~~OQ-649, OQ-650~~ ✔, ~~OQ-651, OQ-653~~ ✔, ~~OQ-655~~ ✔ *all placed 2026-08-26*, ~~OQ-555~~ ✔ *(raised 2026-09-03, RL-1044 §1.7; decided 2026-09-03, RL-1046 D6)*, ~~OQ-1146~~ ✔ *(raised 2026-09-27, RL-1145; decided 2026-09-27, RL-1145 DP-2)*, ~~OQ-554~~ ✔ *(raised 2026-08-27; placed and decided 2026-09-28 by delegation: a review step at each close, FR-1188)*, **OQ-1316** *(raised 2026-09-30, owner WK-1178: whether rounding is offered inside a rating algorithm other than an `output` step's declared rounding; its raising ruling RL-1312 places it at Deferred / any time, and its recommendation is event-triggered, to keep rounding functions off the allow-list now and revisit when a concrete requirement for intermediate rounding appears; back-filled 2026-10-22)* | 36 (2 open) — *recounted 2026-10-22 from the row's ids: one id added. Before that:* 35 (1 open) |

*(Dated 2026-11-09, docs batch 31, by the executor, quoting the user's order relayed in to-lead "2026-11-09 14:58:57 GMT" (the maintainer's entry), verbatim: "move them: move the work forward". The `Before the P2 exit demo` row above says the user decides OQ-2035 "at the §14 review on Mon 16 Nov 2026, ahead of Wed 18". Those dates are superseded: the §14 session and third part are **Tue 10 Nov evening to Wed 11 Nov 2026 morning**, ahead of the exit demo on **Wed 11 Nov 2026**. The older text stays as written.)*

**2026-10-22 — six open questions with no §10 gate row back-filled, each at the timing it states or by the decision-maker's reading.** *Found 2026-10-22 by the decision-maker seat while placing OQ-1843: OQ-1617, OQ-1672, OQ-1784, OQ-1818, OQ-1831 and OQ-1832 were raised and mirrored in `docs/open-questions.md` and the module spec's §10 but never listed here, so this plan did not show when each must be answered (the gap of the 2026-10-08 12:02:41 BST row of `docs/process/process-backlog.md`; `audit-docs.py` does not check it). Placement follows the timing the question itself states (the maintainer's "2026-10-22 15:52:54 BST" entry, item 3); where it states none, a decision-maker placed it (the decision-maker seat, 2026-10-22 15:57:44 BST). **OQ-1784 at Before Phase 3:** its status cell reads "deferred to Phase 3" and its finding FD-1783 calls the precision a P3 open question. **OQ-1831 and OQ-1832 at Before the P2 exit demo:** each reads "owner planner; P2". **OQ-1617 at Before the P2 exit demo:** its owner cell reads "WK-1178 or Phase 3 (named by the decision)", so the decision itself picks the phase and has to come before P2 stops being an option; its finding FD-1619 is resolved at the P2 close, fixed or carried to P3 with a named owner, and the P2 exit criterion G3 needs every open P2 finding so resolved. **OQ-1672 at Before the P2 exit demo:** owner WK-1178 only and no later phase named; WK-1178 is dispositioned under G3, its finding FD-1671 prescribes the Decimal-preserving parse that is this question's option (b), and the question changes the public input contract, so FD-1671's disposition at the P2 exit waits on the answer. Not Before Phase 2: that row is a gate already passed and blocks nothing now, and this placement does not follow its two open WK-1178 entries or move them. **OQ-1818 at Before Phase 2, struck:** it is decided (2026-10-18, option (b), into `07` FR-416 as amended); a decided question still takes a struck entry (the coverage check counts every question once), and Before Phase 2 is where this table keeps questions raised and decided during P2. The two P2-exit entries and OQ-1831/OQ-1832 are items of the §14 plan review. Counts of the three touched rows are recounted from their ids, not incremented. No status changed.*

**2026-10-22 — twelve further open questions with no §10 gate row back-filled.** *Found by the same check (the coverage snippet in `.claude/skills/docs-audit/SKILL.md`, "The check the script does not do"): OQ-1316, OQ-1373, OQ-1453, OQ-1486, OQ-1579, OQ-1590, OQ-1591, OQ-1692, OQ-1726, OQ-1763, OQ-1782 and OQ-1789 were also missing from this table on `origin/main` at f3462d8f. Placed by the decision-maker seat (2026-10-22 16:03:32 BST) at the timing each states, or by the precedent of the six above. **OQ-1316 at Deferred / any time:** its raising ruling RL-1312 names that row and its recommendation is event-triggered. **OQ-1373 at Before Phase 2, struck:** decided 2026-10-08 by RL-1519 (DP-F35-3 (a)), whose closing act (the closing text T9 for both mirrors) was never applied, so both mirrors still read open; it is applied verbatim in this batch, in the same commit as this entry. **OQ-1453 and OQ-1789 at Before Phase 2, struck:** each was raised and decided inside the phase (2026-10-05 and 2026-10-18); OQ-1789's revisit trigger has not fired (above). **OQ-1486, OQ-1692 at Before the P2 exit demo:** open, owner WK-1178, no timing stated, same shape as OQ-1672. **OQ-1579, OQ-1590, OQ-1726 at Before the P2 exit demo:** each states a deadline at or before the plan review or the P2 close; the exit demo precedes the close, and Before Phase 3 could let the stated deadline slip. **OQ-1591 at a new row, Before WK-1250's Work close:** the timing it states. **OQ-1763 and OQ-1782 at Before Phase 3:** each reads "deferred to Phase 3". The Before the P2 exit demo entries are items of the §14 plan review. Counts of the touched rows are recounted from their ids, not incremented. No status changed except OQ-1373's, which RL-1519 had already ruled.*

**2026-10-16 — OQ-1750 placed at Before Phase 3.** *Recorded by the decision-maker on the maintainer's (by delegation) entry "2026-10-16 10:27:41 BST" (`to-lead.md`), DP-1274-NUMERIC: option (a) for WK-690 Slice 4, "plus an OQ for (b)", mirrored in `docs/open-questions.md` and `02` §10. Placed here because Slice 4 ships the literal rule and nothing in Phase 2 blocks on the answer; it changes only where an author sees a refusal. The count is recounted from the row's ids, not incremented: Before Phase 3 reads 14 (5 open).* *(Minted 2026-10-17 as OQ-1750 from working id 8067, in the D18 batch mint PR.)*

**2026-10-05 — a gate row Before the FD-1439 fix plan mints added, and OQ-1440 placed on it.** *Raised by the decision-maker on the maintainer's (by delegation) entry "2026-10-05 18:25:08 BST — S7 cells-page cost: my SPEC READING now, and the decision rule for the numbers": "(b) the ABSENCE of a latency NFR for these routes, as an OQ for me (owner WK-673). The fix is a small follow-on slice, not S7 scope." The entry of 20:53:32 BST supersedes that reading, R1 and NFR-457 bounding the route, so the question is the budget below R1. Mirrored in `docs/open-questions.md` and `03` §10. The fix slice is what the budget is measured against, so the question gates that plan's mint, not Phase 2's exit; a per-plan row, as Before WK-675 S12 is. The question is the maintainer's (by delegation) to decide; this row only places it. The count is this row's one id: 1 (1 open).*

**2026-10-05 — OQ-1460 placed at Before Phase 3.** *Raised by the decision-maker in `RL-1459`, on the maintainer's (by delegation) ruling in the entry "2026-10-05 17:08:35 BST — A-3 / A-4 DP memo (handover/dp-memo-a3-a4-2026-10-05.md) RULED; the reconciliation TOLERANCE set", item 2, and mirrored in `docs/open-questions.md` and `03` §10. The ruling says "decided after G2", and the carry text accepted at 17:12:40 re-decides it at the Fri 2026-10-09 checkpoint and, if no slice fits before the 2026-11-04 code freeze, carries it into Phase 3; Phase 3 is therefore its last gate, and it is placed here as OQ-1321 was. WK-675 S6's FR-249 limb is carried with it, recorded in S6's dispatch record when S6 is planned. The question is the decision-maker's to rule; this row only places it. The count is recounted from the row's ids at `4d3be141` plus this one: 12 (3 open). `RL 9588` (#1179, branch `dm-9588-doublecount`, unmerged) places its own question (working id 9587) on the same row; whichever merges second re-counts the row (13 (4 open)).*

**2026-10-05 — OQ-1539 placed at Before Phase 3.** *Raised by the decision-maker in `RL-1538`, on the maintainer's (by delegation) ruling in the entry "2026-10-05 16:54:17 BST — CLEANUP NOW (the maintainer chose "now, before lane A starts", window to ~17:20 BST); the missing 16:47 slot order; WK-1250 S2 DPs and the DOUBLE-COUNT DP RULED", and mirrored in `docs/open-questions.md` and `03` §10. The ruling says "decided AFTER G2", and G2 is the P2 exit demo's criterion, so the answer is needed before Phase 3, not before Phase 2's exit; placed here as OQ-1321 was. If A-4's Task 0 fails, `RL-1538` Ruled 3 makes B2 required before G2 instead, and this placement moves with a dated line. The question is the decision-maker's to rule; this row only places it. The count is recounted from the row's ids: 13 (4 open).*

**2026-10-05 — a gate row Before WK-673's declared-reference slice added, and OQ-1496 placed on it, decided.** *Raised from FD-1495 and decided the same day by the maintainer (by delegation), entry "2026-10-05 14:54:40 BST — READ-BACK VERIFIED #1144; OQ (control factor in scoring) DECIDED: option (c) with the DM's two conditions; file it as a decided row", recorded by `RL-1470` Ruled 9 and mirrored in `docs/open-questions.md` and `02` §10. Until the declared-reference capability lands, `RL-1470` Ruled 8's refusal holds. The spec change to `02` FR-88 and `03` FR-240 comes first, then its own WK-673 slice, queued after WK-673's HIGH fixes. The row keeps the appointment: that slice does not start before the spec change. The count is recounted from the row's ids: 1 (0 open).*

**2026-10-05 — OQ-1560 decided, and the row Before the FD-1424 fix plan mints closed.** *Decided (A1) and (B3) by the maintainer's (by delegation) entry headed "OQ 9556 (#1200 @f46ca86f) DECIDED: A1 + B3; E1 folds noted" in `channel/to-lead.md`, timed 2026-10-05 17:42:06 BST by its body (its header's leading word is a stamp error the entry itself corrects); the register row and `03` §10 are decided in the same commit. The row is kept, struck, as decided rows are. Its count is recounted: 1 (0 open).*

**2026-10-05 — a gate row Before the FD-1424 fix plan mints added, and OQ-1560 placed on it.** *Raised by the decision-maker on the maintainer's (by delegation) ruling in the entry "2026-10-05 17:36:28 BST — FD 9549 (#1197 @9c8a52c6): MEDIUM LATENT confirmed; disposition (a) narrowed, with money_minor CLOSED both ways; batch 2 agreed", item 2: "int→money_minor and the non-money pairs among themselves (relativity/percentage/count/int/decimal) go to ONE OQ, owner WK-1178, decided before the fix slice's plan mints." Mirrored in `docs/open-questions.md` and `03` §10. The fix slice (WK-1178, plan PL-1562) applies the decided pairs in `_compatible`, so the question gates that plan's mint, not Phase 2's exit; a per-plan row, as Before WK-675 S12 is. The question is the maintainer's (by delegation) to decide; this row only places it. The count is this row's one id: 1 (1 open).*

**2026-09-30 — a gate row Before WK-674 Slice 3 merges added, and OQ-1334 placed on it.** *Raised in `FD-1333` (a declared `decimal` output is served on `/score` as a float) and mirrored in `docs/open-questions.md` and `03` §10. This row gates Slice 3's MERGE, not its start: `decimal` outputs are out of Slice 3's scope (`RL-1329`), and the question's own trigger is "(d) is the interim if (a) is not ready when Slice 3 merges." (OQ-1334's row, verbatim). Slice 3's dispatch record carries that Slice 3 does not merge until OQ-1334 is ruled (a), or (d) is ruled as the interim. The question is the maintainer's (it changes a served JSON type); this row only places it. The count is recounted from the row's ids: 1 (1 open). The row Before WK-674 Slice 3 keeps its own count, 1 (0 open). (Amended 2026-09-30 by the lead, on the maintainer's P1 ruling on batch 10, option (i); this replaces an earlier placement of OQ-1334 on the row Before WK-674 Slice 3 in the same batch, which would have held Slice 3's start on an out-of-scope question.)*

**2026-09-30 — OQ-1321 placed at Before Phase 3.** *Raised by the decision-maker in `RL-1322` (correcting `RL-1312`), on the maintainer's scope decision "2026-09-30 16:01:23 BST — DECISION (scope): numeric use of reference-table values must remain possible in P2", and mirrored in `docs/open-questions.md` and `03` §10. Its recommendation is option (a), typed lookup outputs, **post-P2**, with `number()` (`RL-1322`) enough for P2 meanwhile, so the answer is needed before Phase 3 builds (a), not before Phase 2's exit; placed here as OQ-1229 was. The question is the decision-maker's to rule; this row only places it. The count is recounted from the row's ids: 11 (2 open). (Amended 2026-09-30 by the lead, on the maintainer's MERGE-ACK #999, which puts OQ-1321's roadmap row in batch 7.)*

**2026-09-30 — OQ-1234 decided, and the row Before WK-674 Slice 2 closed.** *Decided by `RL-1296` (#935, minted from working id 9901), ruled by the decision-maker at high effort on the maintainer's raise: FR-429's promotion-skip permission is a field on the environment-qualified `deployment` entry of `ApprovalPolicyEntry`, empty by default, so the unqualified fallback entry can never grant a blanket skip. It is used only through an approval request, its reason is that request's predecessor-deployment evidence item pinned at submission (`06` FR-356), and it is granted through `set_policy` under `admin:manage_roles`. The ruling adds a dated clause to `07` FR-429 and closes the question in `open-questions.md` and `07` §10, and it leaves `06` §4.2 to WK-674 Slice 2. That the fallback cannot grant a blanket skip rests on a validator Slice 2 writes, and the maintainer's entry of 2026-09-30 carries it into Slice 2's acceptance, shown red on a planted blanket-skip entry and on the fallback path. The count is recounted from the row's ids: 1 (0 open). WK-674 Slice 2's dispatch record cites this change. (Amended 2026-09-30 by the lead, on `RL-1296`.)*
**2026-09-30 — OQ-1235 decided, and the row Before WK-674 Slice 3 closed.** *Decided by `RL-1311` (#939, minted from working id 9903), ruled by the decision-maker at high effort on the maintainer's raise. `07` FR-446's precedence gains an Environment setting between the process environment variable and the workspace setting. Each setting declares a scope (workspace-only by default, workspace-or-Environment, or Environment-only), and a write at a disallowed level is refused. The process environment variable never supplies an Environment-only setting: one present at startup prevents startup naming the key, and one seen at resolve is skipped and logged. `RL-1232` DP-2's FR-270 and FR-271 flags are Environment-only. The ruling adds a dated clause to `07` FR-446 and closes the question in `open-questions.md` and `07` §10. The code, the `SettingSource` member and the contract regeneration are WK-674 Slice 3's, as is the new startup check the separate FR-447 finding (#965, working id 9881) requires. The count is recounted from the row's ids: 1 (0 open). WK-674 Slice 3's dispatch record cites this change. (Amended 2026-09-30 by the lead, on the ruling of #939.)*

**2026-09-30 — OQ-1266 decided, and the row Before WK-690 Slice 1 closed.** *Decided by `RL-1289` (merged by #937), ruled by the decision-maker at medium effort under the maintainer's entry "08:00 CHECKPOINT DECISION": Slice 1 pins `sympy==1.14.0` in `packages/pricing-core/pyproject.toml`, and in that same commit `02` §4.6, §4.7 and §8 cite the `uv.lock` pin. The certification was re-run at the ruling tree and reproduced by the auditor. The count is recounted from the row's ids: 1 (0 open). This meets `PL-1268` Slice 1's second gate. (Amended 2026-09-30 by the lead, on `RL-1289`.)*

**2026-09-30 — a gate row Before WK-675 S12 added, and OQ-1285 placed on it.** *Raised open in `PL-1286` (#920), WK-675's map plan, and mirrored in `docs/open-questions.md` and `03` §10. The maintainer's acceptance of `PL-1286` (entry "2026-09-30 07:03:45 BST — MERGE-ACK #920 and ACCEPTANCE of PL-1286 (WK-675 map plan), with OQ-1285") reads "DP-7 = OQ-1285 (`/rating/environments` against `/admin/environments`), owned by WK-675 for the DM, which gates S12's leaf". The question is the decision-maker's to rule; this row only places it. The count is recounted from the row's ids: 1 (1 open). (Amended 2026-09-30 by the lead, on the maintainer's entry 07:03:45 and PL-1286.)*

**2026-09-29 — a gate row Before WK-690 Slice 1 added, and OQ-1266 placed on it.** *Raised by the decision-maker in `RL-1265`, on the maintainer's recommendation of 2026-09-29 14:19:05 BST. Slice 1 adds `sympy` at one exact pin, so the version must be settled before that slice starts. The count is recounted from the row's ids: 1 (1 open).*

**2026-09-29 — one question moved from Before Phase 2 to Before Phase 4, a second moved to a new gate row Before WK-674 Slice 2, and a gate row Before the P2 exit demo added.** *On `CR-1247`, and the maintainer's entry "2026-09-29 17:27:28 BST · maintainer (acting on the maintainer's behalf) · ACCEPTANCES: the WK-672 Work close (#906) and plan review 16 (#905), per proposal", §2 rows 5 and 12. The deployment-notification owner question, accepted as (b) with FR-453 named on WK-688's row, now sits at Before Phase 4, where its Work is. The promotion-skip question moves to Before WK-674 Slice 2, where it gates that slice's leaf plan: the maintainer's accepted line reads "(before WK-674 Slice 2)" for it. Every count is recounted, not decremented. Closing that question's row, citing its resolver, is the decision-maker's. The promotion-skip and per-environment-configuration questions are the decision-maker's to rule; their rows are not changed. The new row holds two findings, not open questions, so the coverage and recount snippets (which scan only rows naming an `OQ-` id) do not read it. Its count is findings.*

**2026-09-29 — a gate row Before WK-674 Slice 3 added, and OQ-1235 placed on it.** *Raised by the decision-maker in `RL-1232`, on the maintainer's answer QDP-2 (entry `2026-09-29 14:20:41 BST · maintainer (acting on the maintainer's behalf) · QDP-1/2/3 (WK-674 DP mechanisms)`), which names this gate. It sits inside Phase 2 because WK-674 Slice 3 (environment isolation) is the first slice that isolates per-environment configuration (`07` FR-430). The count is recounted from the row's ids: 1 (1 open).*

**2026-09-29 — OQ-1233 and OQ-1234 placed at Before Phase 2.** *Raised by the decision-maker in `RL-1232`, on the maintainer's answers Q848-1 and Q848-2 (entry `2026-09-29 14:15:43 BST · maintainer (acting on the maintainer's behalf) · WK-674 chain: answers to Q856-1/2 and Q848-1/2/3`). Placed here because both change what WK-674, a Phase 2 Work, builds: the first decides whether FR-272's notification is delivered in Phase 2, and the second is where Slice 2's shared promotion-order predicate reads its skip. The count is recounted from the row's ids, not incremented: Before Phase 2 reads 20 (5 open).*

**2026-12-14 — OQ-1229 decided at Before Phase 3.** *The maintainer decided it on #2009 with the fixed GLM thread pool (ADR-2190): NFR-481 holds across processes and machines at pinned library versions and the recorded pool. It keeps its row. The count is recounted from the row's ids: Before Phase 3 reads 23 (13 open).*

**2026-09-29 — OQ-1229 placed at Before Phase 3.** *Raised from FD-1227 (WK-1178): NFR-481's determinism evidence is within-process only. Placed here because WK-1178 is Phase 2 work and the answer changes what its tests must prove before the Phase 2 exit. The count is recounted from the row's ids, not incremented: Before Phase 3 reads 10 (1 open).*

**2026-09-28 — five gate-table edits from the deputy's decisions by delegation, filed in `RL-1184`.** *OQ-1185 is placed at Before Phase 2 and decided. OQ-1187 is placed there, because WK-673's attribution method is a Phase 2 entry decision. OQ-620 is decided at Before Phase 3 and keeps its row for its revisit. OQ-554 sat on no gate row from its raising on 2026-08-27 (the omission recorded on 2026-09-03 below); it is placed at Deferred and decided. OQ-550 is re-opened at Deferred: the cell showed it struck while its trigger had fired. OQ-1187 was then decided the same day on the F3 spike's record. Every count is recounted, not incremented: Before Phase 2 reads 15 (0 open), Before Phase 3 reads 9 (0 open), and Deferred reads 35 (1 open).*

**2026-09-27 — OQ-1146 placed at Deferred and decided in the same commit.** *Raised by the decision-maker in W37-11's activation, as `CR-1064`:545 requires, and decided there by `RL-1145` DP-2 (option (c): a separately archived `--record-ref`). Placed at Deferred because no phase boundary blocks on it: it governs where the standing docs verify reads the residue-ceiling record, which is W37-11's own mechanism. Written by the lead as a pointer to a decided question, on the deputy's ruling of 2026-09-27 11:28:23 BST (item 3), at 2026-09-27 11:40:09 BST by `date` in the writing command. The count is recounted, 34 (0 open), not incremented.*

**2026-09-03 — OQ-555 placed at Deferred.** *OQ-555 raised 2026-09-03 by the decision-maker out of RL-1044 §1.7. Placed here because nothing blocks on it today — `audit-docs.py` check 32 is gated on `docs/INDEX.md` existing and is quiet until it does — but note its real trigger is that index landing with the RFC-937 migration, not a phase boundary. The count is recounted rather than incremented: the id cell names 32 distinct ids once its ranges are expanded, all struck, so the cell was right at 32 (0 open) and is now 33 (1 open). **Raised separately with the lead: `OQ-554` sits on no gate row at all** — the omission `spec-change` warns about and that `audit-docs.py` does not check. It is not placed here, because placing another raiser's question is not this raiser's to do.*

**2026-09-03 — OQ-555 decided, the same day it was placed.** *RL-1046 D6 closes it on RL-1044 §1.7's option (a): the id standard's specimens become placeholders in RFC-937 §1.1 rule 3 and its verbatim lift at `docs/process/document-ids.md`, so no specimen can resolve through the generated `docs/INDEX.md`. The row is struck and kept, not deleted — what it now holds is the revisit appointment, which is the RFC-937 migration landing and check 32 activating with it. The count returns to 33 (0 open) by the same recount that produced 33 (1 open) above, not by decrement. `OQ-554` still sits on no gate row; that remains open with the lead.*

**2026-08-26 — OQ-613 placed at Deferred.** *OQ-613 raised 2026-08-26 out of OQ-604's ruling — a surrogate's source is pinned by UUID while its slug-derived address resolves to the family's latest version; placed here because nothing blocks on it (the pin is exact; rendering and derived addresses are what is at stake).* The row entry keeps its note free of OQ ids, because the decision-gate check counts every id a row cell contains and naming OQ-604 there would book a decided question as open — the table's other rows predate that rule, and their prose citations are the pre-existing drift this PR records rather than repairs.

2026-08-26 — the open half placed, the decided half recorded. Twenty open questions sat on no gate row; all are placed now — seven at Before Phase 1b (OQ-605, OQ-606, OQ-607, OQ-608, OQ-612, OQ-611, OQ-610) and thirteen at Deferred (OQ-550, OQ-551, OQ-552, OQ-553, OQ-567/568/570, OQ-609, OQ-649/650/651/653/655). Before Phase 4 reads 13 (10 open): OQ-626 resolved 2026-08-14. Eight decided ids are recorded rather than placed, the pattern the rows above record as the defect it was — OQ-549, OQ-539, OQ-538, OQ-602, OQ-603, OQ-604, OQ-652, OQ-656: each reached a decision without appearing on this table; the register is the record of each. Counts count the entry list, never prose citations; the id-free row-cell rule stands.

**2026-08-18 — the six `GOV` questions decided, and Phase 3's gate closes.** OQ-633 (the
audit chain stays per workspace and self-held, claimed as tamper-*evident* against modification
below the application, with an optional chain-head anchor — FR-373), OQ-634 (the IdP owns
identity and role membership, the platform owns scope — FR-350), OQ-635 (an Admin may
override a flag, and it leaves a permanent scar — FR-360), OQ-636 (`risk_tier` on Model
Family and Rating Algorithm, which the policy may key on — FR-365), OQ-637 (exactly two
mandatory Commentary Blocks, no default text — FR-378) and OQ-638 (TAS 200 v2.0 **does**
cover pricing — FR-362). All are Phase 3 obligations: a later phase is a spec change and not
code (`CLAUDE.md` §0).

**OQ-638 was not a design choice and was not decided like one.** The row said so — *"a lookup
with a spec consequence"* — and the lookup was done: TAS 200 v2.0 §1.2 lists **Pricing
frameworks** among the work in scope, and its glossary defines a pricing framework as the
pricing principles *and the methodologies, assumptions and models implementing them* behind an
insurer's premium rates. `insurer` carries no life/general split. So the conservative interim
position the row recommended — assume TAS 100 only — was the wrong way round, and the platform's
models, assumptions and rationale are framework components by the standard's own definition.
Two things the question did not anticipate: the unit of scope is the **framework, not the
quote**, and there is **no pricing-specific provisions section**, so §1's P1.1–P1.4 bind
together with TAS 100. Verified against the FRC's published PDF rather than a summary — the
row's warning that public summaries do not state the scope was accurate.

**Every decision gate on this table is now closed except Phase 1b's, Phase 4's and the any-time rows.** Phase 1b's re-opened on 2026-08-22: deciding OQ-571 and OQ-572 surfaced two defects neither question had asked about, and a gate that closes over a question raised after it is a gate recording the wrong thing.
Phases 1a, 1b, 2 and 3 all read 0 open, while Phase 1a is still being built — which is the
order §10 exists to produce, and the first time the table has been in it.

**2026-08-18 (same day, at the maintainer's direction) — OQ-632 decided, and every gate
on this table is now closed.** An `expression` Custom Objective needs `custom_objective:author`,
distinct from `model:fit` and held by no built-in role by default (`06` FR-367). **Before
Phase 2 reads 10 (0 open)**, so Phases 1a, 1b and 2 are all decided while Phase 1a is still
being built. *(Corrected 2026-08-22: Before Phase 2 now reads 11 (0 open) with
OQ-571 placed, and Before Phase 1b has re-opened at 18 (2 open). The sentence stands as
what was true on 2026-08-18. **Superseded later the same day**: OQ-595 and OQ-596
were both decided, closing Before Phase 1b again at 18 (0 open), and their two successors
re-opened Before Phase 2 at 13 (2 open). Three readings of one table in one day is what a
hand-maintained count costs — each is right because it was recounted rather than
decremented.)*

**Worth recording why the deferral did not survive a second look**, because the failure is
instructive rather than embarrassing: it rested on "the answer depends on how much of the
review a certificate can carry", and that is the wrong dependency. Certification analyses the
*artifact* and the non-author Approver gates *approval*; both act after authoring, and neither
is an authorisation of the author. A `draft` objective can already fit models whose numbers
reach a pack. Once the dependency was named precisely it stopped being load-bearing — which is
the argument for stating a deferral's dependency explicitly rather than deferring on a feeling.

**2026-08-18 — OQ-632 deferred to Phase 2, with a trigger and an owner.** Whether an
`expression` Custom Objective needs an authoring permission distinct from `model:fit` is not
answerable yet, and the register says so rather than manufacturing an answer: it turns on how
much of the review an Objective Certificate can carry, which nobody knows until a
user-authored loss has been through one. **The deferral is the decision, and `06` FR-366 is
what makes it one** — the question must be answered *before* `expression_objectives_enabled`
may be lifted, and **WK-690 owns it** because WK-690 is the workstream that lifts the flag. A
deferral with a trigger, an owner and a written form binds something; a deferral with only a
phase attached is a note nobody is holding.

So **Before Phase 2 now reads 10 (1 deferred) rather than 10 (1 open)**, and no gate row on
this table is unowned. *(Superseded within the hour — the row reads 10 (0 open); the note
above records the decision. Left as written, because how briefly the deferral stood is
part of what the second look found.)* What is deferred is an *additional* control, not the only one:
FR-353 keeps the submitter out of the approval and `02` FR-163 requires a non-author
Approver, both of which apply to an expression objective the day it exists. That is why
waiting is affordable — and stating it is what stops the deferral being read as a gap.

**2026-08-18 — the four Phase-2 design questions decided, leaving one.** OQ-616 (rate
tables as rows, spilling to parquet above a configurable cell count — `03` FR-232),
OQ-617 (one algorithm for the risk price, refund maths in a sub-graph mounted on `purpose`
— FR-218), OQ-619 (annual premium plus an optional `instalment_loading` rung; APR and
schedules stay downstream — FR-252) and OQ-642 (one image now, a scoring image from
Phase 3 — `07` NFR-535, **built**). **Only OQ-632 still gates Phase 2**, and it is
correctly waiting: it asks whether an `expression` Custom Objective needs its own authoring
permission, and `expression` objectives are themselves Phase 2.

Three of the four are **spec changes only**, which is the rule rather than a shortage of
appetite: a later phase's capability is not built early (`CLAUDE.md` §0). The fourth is not an
exception to that rule but an instance of a different one — OQ-642's *decision* is a Phase
3 image, and what shipped is the **boundary that keeps that image cheap to build**, which is
worth nothing if it arrives with the image.

**Two defects the decisions found in the specification they were being written into.**
OQ-617's recommendation mounts its sub-graph on `purpose ∈ {mid_term_adjustment,
cancellation}` and **`cancellation` was not a value `purpose` had** — `03` §2 and §4.4 both
enumerated four — so the recommendation as filed keyed on something that did not exist. And
NFR-535's first draft forbade `xgboost` and `lightgbm` on the scoring path, which `02`
FR-193 contradicts outright: a GBM is scored by *loading its JSON booster*, so a boosting
library is a scoring dependency by design. Both were caught by checking the decision against
the spec it cited rather than against what sounded right.

**2026-08-18 (later the same day) — OQ-586 closes the 1b gate.** A penalised GLM reports its standard errors and its interval as before, and every response carrying them now says which matrix they came from (`02` FR-197, **built**). **Every question gating Phase 1b is decided**, three days after the gate was placed and while 1a is still open — which is the order this table exists to produce. What remains is Phase 2's five, Phase 3's six, Phase 4's eleven and four any-time.

The decision is worth one line of why, because the recommendation on file was a *sequencing*
rule rather than an answer — decide FR-113 and FR-194 together — and following it
is what produced the answer: both are read off one matrix, so refusing the interval would
have had to take the coefficient standard errors with it. A rule about *how* to decide,
honoured, decided it.

**2026-08-18 — five decisions, and the table was repaired to take them.** OQ-577 (the
approximation is a Model, `02` FR-137), OQ-576 (a dislocation gate on
`approximation` mode, `03` FR-224), OQ-584 (no continuous interaction operand, `02`
FR-93), OQ-585 (one interval kind until a named consumer, `02` FR-196) and
OQ-639 (§3.3 is a floor, `06` FR-364, **built**). **Before Phase 1b now has one question
left**, OQ-586 — *decided later the same day, which is what the note above records; this
sentence is left as it was written rather than corrected, because when the gate stood at one
is part of how fast it closed.*

**OQ-639 is gated at 1b and appears once.** It used to appear twice — the Phase 3 row
carried a parenthetical naming it, which reads as a placement to a counter that cannot tell
prose from a cell. Four other ids appeared nowhere at all: **OQ-584**, **OQ-585**,
**OQ-586** and **OQ-632**, each raised in a spec, correctly mirrored into
`open-questions.md`, and invisible to the plan. Two of them were decided on the day they were
placed, which is the failure mode this table exists to prevent: a question the plan never saw
cannot be scheduled, and one nobody scheduled gets answered by whoever trips over it.
**OQ-584 and OQ-576 sit at Phase 2 while already decided**, because each names a
revisit that belongs against a rate table that exists; **OQ-585** sits in *Deferred* for
the same reason, holding the trigger FR-196 names. A decided row still needs a gate — it
is where the revisit is scheduled, not only where the answer was due.

**OQ-614 was the one question able to invalidate an accepted ADR. It has been answered**
— by a spike, not an opinion — and ADR-706 survived
([`research/track-a-findings.md`](research/track-a-findings.md) F1).

**OQ-615 has also now been answered** by spike S2 — `exact` mode costs ~2 % of the
budget, so OQ-575 remained a design choice rather than being decided by force. **It was taken on 2026-08-17**: both modes are supported, and the mode belongs to the
Rating Version rather than to the step (`03` FR-223). What an `approximation`-mode
version must *prove* before it may deploy was the part the question did not settle, and
is now OQ-576 rather than an assumption.

**Every question that could only be answered with code has been.** What remains is
judgement, not measurement.

Six of the 1a/1b gate entries were raised *during* the phase rather than before it — by
driving the exit demo (OQ-562), by plan review 2 (OQ-543, OQ-644), by auditing the
GLM spine (OQ-582), and by building bandings and groupings (OQ-544, OQ-583) — and
none of them reached this table on the day it was raised. All six were added on 2026-08-15,
the last two while resolving a rebase, which is not a reliable mechanism. **A question raised
in a spec belongs in this table in the same commit** — the `spec-change` skill now says so,
because `audit-docs.py` checks the spec ↔ register mirror and cannot see this table at all.
A gate row is only as good as its habit of being written down.

**2026-08-17 — the three `MODEL` questions were decided, and recounting this table found it
had been over-claiming since it was written.** OQ-582 (a GBM's evidence obligation) and
OQ-583 (supervised banding) closed against appended requirements and tests; OQ-575
closed as above. Three ids reached no row at all: **OQ-577** and **OQ-639** are gated
at 1b, and **OQ-576** at Phase 2. OQ-577's placement is the substantive one — it
was blocked on OQ-575 and is now unblocked, and it must be answered before anything
references a transparency artifact by identifier, because `TransparencyArtifact` carries no
`status` and so cannot satisfy FR-20's approved-or-better pin check. OQ-639 moves
forward from Phase 3 for a plainer reason: its own recommendation says it is cheap to build
*once a second evidence kind exists*, and the transparency kind became checkable on the same
day. Both placements are proposals in §14's sense — a maintainer may move either row.

The recount is the finding the count column exists to produce. The **Before Phase 1b** cell
claimed 10 entries while naming 9, and had done so since it was written; the six other rows
were consistent. It now reads 11 because two ids were placed, not because one was found.
**Recount the row from its names — never decrement the number you found.**

**2026-08-15 — the six `MODEL` judgement calls were taken**, and none of them enlarged Phase 1:
expressions moved to Phase 2 while their certification machinery stayed here (OQ-573);
the cheap prediction interval was refused outright rather than made optional (OQ-574);
SHAP interaction detection ships as suggestion, not action (OQ-578); credibility gained a
second method because the choice belongs per grouping (OQ-579); the complexity gate is
unset by default because the judgement belongs to an Approver (OQ-580); and proxy
detection became a Phase 3 deliverable that produces evidence and never a refusal (OQ-581).
The register carries the reasoning; `02` §3 carries the obligations, as FR-150, FR-151, FR-198, FR-199, FR-135, FR-106, FR-185, FR-91.

**2026-08-15 — two `OVR` questions followed.** OQ-540 chose **deployment-per-tenant**, which
is the largest architectural commitment since ADR-706 and is recorded as **ADR-710**:
isolation becomes an infrastructure property rather than a promise that every query is
correct forever, at a cost that is linear in tenants and permanent. OQ-543 chose the
journey citation audit now and one end-to-end test per journey as its last module lands
(FR-19). Note what the first one moved: a question the table gated at Phase 3 turned out
to change what WK-674 builds in Phase 2, which is the argument for answering gates early rather
than at the boundary they are filed under.

**2026-08-21 — six questions decided, and the table gained the rows it was missing.**
OQ-548 (the audit cross-checks every §5.1 error-code table against `errors.py` — FR-22,
owner the maintainer, before Phase 1a's exit demo), OQ-566 (decided 2026-08-19 —
FR-67; the register row was stale and is brought into line), OQ-587 (aliasing
entries are bare names — FR-173, **delivered**: the authored contract corrected and the
pin deleted), OQ-589 (a rebuild reuses the surrogate's stored numbers — FR-138,
Phase 1b before its job-latency measurement), OQ-593 (the LightGBM drop is recorded on
the fit — FR-161, WK-661), OQ-594 (GBM-referenced offsets next, then the scoring path
— FR-117). **All thirteen rows the gate-table invariant reported missing are now
placed** — the six above, the six decided 2026-08-19 that had never reached the table
(OQ-547, OQ-556, OQ-588, OQ-590, OQ-591, OQ-592), and OQ-646,
still open, on the any-time row. A question invisible to the plan gets answered by whoever
trips over it; this is the fourth time the `missing` half of the check has caught a batch,
and the first where the batch included questions still open.

**2026-08-23 — FR-55 and FR-82 delivered (W32-3), and what stays open beside them.**
Both were "Not delivered. Phase 1b, owner WK-664". `GET /api/v1/datasets` now derives the status
badge and the last-validated date per request, storing neither, and `Dataset` carries a
non-null `owner_id` with an audited Admin-or-owner change route. FR-55 landed as **three**
fields rather than the two it named — its own "states which" clause needs the version beside the
date — which is recorded on the requirement rather than smoothed over. `01` §5.1's endpoint
table gained the `PATCH` row and `scope-audit.py DATA --endpoints` counts 38 of 38.

**Still open, and deliberately so:** `FR-67` is a decided deferral with **no owner, by its
own terms** — its trigger is a named reader asking for an exposure-ordered view, and assigning
it to a workstream would schedule work nobody has asked for. It appears in
`scope-audit.py DATA`'s unevidenced list beside the two delivered above and **should not be read
as a gap**; that adjacency is the whole reason this paragraph exists.

**Still open, and owned elsewhere:** `NFR-465` and `NFR-466` are budgets, not behaviour.
§13 rule 5 makes them a recorded `bench-data.py` measurement rather than a `@pytest.mark.req`
marker, and taking one is not this slice's work — nor is it honest on a machine running five
concurrent agent sessions, where the same measurement has varied 2.3x with load.

**Not delivered here:** `01` §5.3's Dataset list columns. The fields exist and the endpoint
returns them; rendering them is **W6b-3's**.

---

## 11. Sizing

Effort is expressed relative to the requirement surface and the number of independently
parallelisable workstreams. **No dates, because team size is unknown.**

| Phase | Requirement share | Parallelisable streams | Relative size | Shape |
|---|---|---|---|---|
| 0 — Specification | — | — | done | — |
| On-ramp (§3) | — | 3 | XS | ~~Research~~ ✔ · ~~3 spikes~~ ✔ · **7 decisions outstanding** |
| **1a — Data Workbench** | ~26 % | 3 after WK-657 | **L** | ~~WK-657–WK-660~~ ✔ **all closed** + dataset views (WK-663); the `validated` loop passes headless |
| **1b — Modelling Workbench** | ~21 % | 2 | **L** | WK-661–WK-665; ends at `WF-698` end to end. WK-664 also carries the frontend platform — browser auth, accessibility, and the workspace selector's shell control (its table, API and transport are WK-692's and OQ-648's, split out 2026-08-23) — after plan review 1 |
| 2 — Rating Engine | ~24 % | 2–3 | **L** | Deep; one large frontend, one hard NFR |
| 3 — Governance | ~11 % | 3 | **M** | Mostly surfacing Phase 1 foundations |
| 4 — Optimisation & Monitoring | ~18 % | 2 independent halves | **L** | Two loosely-coupled halves; monitoring can come early |

The distribution is why the split was accepted: **Phase 1 was not "the first phase", it was
nearly half the platform.** Split on the module boundary, each half is a normal-sized phase
with its own demo.

---

## 12. What "done" looks like, per phase

Each phase is complete when its workflow document executes end to end against real data —
not when its requirements are individually ticked off.

| Phase | Exit criterion |
|---|---|
| 0 | An engineer could start Phase 1 from the docs alone (`CLAUDE.md` §9) |
| 1a | A freMTPL2 dataset version reaches `validated`, including at least one deliberate round through the validation-failure loop |
| 1b | [`WF-698`](workflows/WF-00698-dataset-to-approved-model.md) end to end on freMTPL2 |
| 2 | [`WF-699`](workflows/WF-00699-approved-models-to-approved-rating-version.md) end to end, plus `WF-701` phases A–D, meeting NFR-489 |
| 3 | [`WF-702`](workflows/WF-00702-custom-objective-lifecycle.md) end to end, plus a dossier that survives external review |
| 4 | [`WF-700`](workflows/WF-00700-rate-change-impact-optimisation-dislocation-gipp-decision.md) end to end, plus `WF-701` phases E–H |

*(Amended 2026-10-14 by the maintainer (dated line by delegation), on the user's decision of 2026-10-14 in the maintainer's channel entry "2026-10-14 09:50:37 BST": "WF-701 phases A–D" means its deployment steps, A1–A6 and C1–C4, C6, C7, with Phase B optional; C5 (`05` FR-310), D1–D4 (`05` FR-331, FR-333, FR-329, FR-332) and A3's notification (FR-453) are WF-701's monitoring half, checked at row 4 with `WK-687`/`WK-688` (P4), as the P2 outcome line already says.)* — attached to the row 2 line above.

*(Row 4, cross-pointer, 2026-10-14: `WF-701`'s monitoring steps C5, D1–D4 and A3's notification are checked here, per the dated line on row 2 above, the maintainer's channel entry "2026-10-14 09:50:37 BST".)*

*(Dated line, 2026-11-09, docs batch 32, by the planner (plan-s3fill), P22, on the maintainer's (by delegation) entry "2026-11-09 16:27:43 GMT": §12 row 2 "meeting NFR-489": NOT MET by D5.12 (n = 1, N = 4, at offered rate 100 of target 200 rps, p99 101.915 ms against 15 ms, no-GBM limb; Intel(R) Xeon(R) CPU @ 2.20GHz; 8 vCPU; lower bound on a non-spec host). FD-1836 and FD-1411 carried by name to P3-A (draft; opened at the P2 close, CR-2103 P16), F38 with them. Whether P2 exits with row 2 unmet is the user's word, asked at the user's P2 acceptance line after the exit demo.)*

The workflow documents were written with timing tables for exactly this purpose.
