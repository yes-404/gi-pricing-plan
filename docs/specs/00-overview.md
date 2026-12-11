# 00 — System Overview

**Status:** draft · **Phase:** 0 (specification) · **Module code:** `OVR`

---

## 1. Purpose & scope

### 1.1 What the platform is

An open-source general insurance pricing platform for the UK/EU market, covering the full
pricing lifecycle:

```text
data preparation → risk modelling → rating algorithm design → deployment/scoring
      → monitoring → governance
```

It is positioned as an alternative to the established commercial pricing suites.
Primary users are **pricing actuaries and analysts** who are technically capable
(Python/notebooks) but expect a polished, interactive UI for day-to-day work.

Three design values dominate every trade-off in this suite, in this order:

1. **Reproducibility** — any number the platform ever displayed can be recomputed from
   persisted, versioned inputs.
2. **Auditability** — every state change that affects a price is attributable to a user,
   a time, and a justification.
3. **Transparency of the maths** — the model and rating structure are inspectable
   artifacts, never opaque binaries. A black-box model may be *fitted*, but it may not be
   *deployed* without an accompanying transparency artifact (§2, "Transparency artifact").

### 1.2 What this document does

`00-overview.md` is the anchor of the specification suite. It defines:

- the system context and actors (§1.3–1.4),
- the authoritative shared vocabulary (§2) — every other document must use these names,
- system-level requirements that no single module owns (§3),
- the entity map that module data contracts hang off (§4),
- the cross-cutting API, error, and versioning conventions (§5),
- the module map and dependency rules (§7).

### 1.3 Out of scope (platform-wide)

The following are explicitly **not** built by this platform, in any phase:

| Not in scope | Rationale / expected source |
|---|---|
| Policy administration (PAS), quote & buy journeys | Consumes our scoring API; is not part of it |
| Claims handling, reserving, capital modelling | Adjacent actuarial domains with their own tooling |
| Reinsurance pricing and treaty structures | Different maths, different data model |
| General-purpose BI / ad-hoc reporting | DuckDB + notebook escape hatch is provided instead |
| An **embedded** notebook server | A client library is provided instead (OQ-546, decided 2026-08-14). Embedding JupyterLab would put arbitrary code execution inside the platform's security and audit boundary — the same problem custom objectives pose, and not one to solve twice. Revisited in Phase 4 once that sandboxing exists |
| Customer PII storage as a system of record | Datasets are pseudonymised snapshots (see FR-12) |
| Regulatory filing document *submission* | We generate documentation; humans file it |
| Broker/aggregator connectivity, panel management | Downstream of the scoring API |

### 1.4 Actors

Actors are used with these exact names in every workflow document.

| Actor | Description |
|---|---|
| **Analyst** | Prepares datasets, fits models, builds rating structures. Cannot approve. |
| **Pricing Actuary** | Everything an Analyst can do, plus acknowledges validation warnings and submits for approval. |
| **Approver** | Senior actuary / pricing manager. Approves models, custom objectives, and rating versions. Cannot approve own submissions. |
| **Deployer** | Promotes an approved rating version to an environment. Often the same person as Approver but a distinct permission. |
| **Auditor** | Read-only across everything, including the audit log and superseded artifacts. |
| **Admin** | Manages users, roles, environments, reference data, and system settings. |
| **Frontend** | The Vue 3 SPA. Never computes pricing numbers; renders what the backend returns. |
| **Backend** | The FastAPI application. Owns authorisation, persistence, orchestration. |
| **Worker** | Celery worker executing long-running jobs (validation, fitting, batch scoring). |
| **pricing-core** | Pure Python actuarial engine. No I/O, no web, no DB. Deterministic. |
| **Consumer System** | An external system (PAS, quote engine, aggregator feed) calling the scoring API. |

### 1.5 System context

```text
                       ┌──────────────────────────────────────────┐
   Analyst /            │  Frontend — Vue 3 SPA                    │
   Actuary  ──────────► │  workbench · DAG designer · dashboards   │
                       └───────────────┬──────────────────────────┘
                                       │ HTTPS / JSON (OpenAPI-generated client)
                                       ▼
   Consumer   ────────► ┌──────────────────────────────────────────┐
   System               │  Backend — FastAPI                       │
   (scoring)            │  auth · RBAC · orchestration · audit     │
                       └───┬───────────┬───────────────┬──────────┘
                           │           │               │
            ┌──────────────▼──┐   ┌────▼─────┐   ┌─────▼───────────────┐
            │ PostgreSQL 16   │   │ Redis    │   │ Object store (S3)   │
            │ metadata, audit │   │ queue &  │   │ dataset parquet,    │
            │ artifacts (JSONB)│  │ cache    │   │ boosters, reports   │
            └─────────────────┘   └────┬─────┘   └─────────────────────┘
                                       │
                              ┌────────▼─────────┐
                              │ Celery Workers   │
                              │ validate · fit · │
                              │ score · monitor  │
                              └────────┬─────────┘
                                       │ imports
                              ┌────────▼─────────────────────────────┐
                              │ pricing-core (pure Python)           │
                              │ Polars · glum · XGBoost · LightGBM · │
                              │ pandera · ZEN Engine                 │
                              └──────────────────────────────────────┘
```

Batch/scheduled data movement (ingestion, nightly re-rates, monitoring aggregation) is
orchestrated by the **scheduler tick** (`07` FR-413), with the pipeline code it
submits living in `pipelines/`, which calls the same backend APIs and
`pricing-core` functions rather than reimplementing logic.

---

## 2. Concepts & glossary

This is the authoritative vocabulary. It restates and extends `CLAUDE.md` §7. **A new
term must be added here before it is used in any other document.**

### 2.1 Data layer

| Term | Definition |
|---|---|
| **Dataset** | A named, logical container for one body of policy/claims/exposure data (e.g. "Motor GB — quote & bind"). Holds no data itself; holds Dataset Versions. |
| **Dataset Version** | An **immutable** snapshot of data for a Dataset, identified by `dataset_id + version` (monotonic integer). Carries its schema, validation report, profile, and status. All modelling references a Dataset Version, never a Dataset. |
| **Dataset status** | `draft → validated → archived`. Fitting is permitted only on `validated`. `archived` is terminal and read-only but never deleted. *(Pointer added 2026-11-05, PL-2059 DP-13: the stored status values are `draft \| validating \| validated \| failed \| archived`, in `01-data-management.md` at line 262 of the tree SL-2060 was cut from.)* |
| **Record grain** | The row meaning of a dataset table: `policy_exposure` (one row per policy × exposure period), `claim` (one row per claim), or `reference` (lookup table). |
| **Exposure** | Time-on-risk for a record, in years (`Decimal`, > 0). The offset/weight in frequency and burning-cost models. |
| **Reference Table** | Effective-dated lookup data used for validation and rating (postcode → rating area, vehicle → group, occupation codes). Versioned like datasets. |
| **Validation Rule** | A single named check with a severity (`fail`/`warn`/`info`), belonging to one of four layers: structural, referential, actuarial sanity, distributional. |
| **Validation Report** | The persisted, versioned result of running a Validation Rule Set against a Dataset Version: per-rule outcome, counts, sample offending keys. |
| **Acknowledgement** | An audited record of a Pricing Actuary accepting a `warn` outcome, with a mandatory justification. Required before a `warn`-carrying Dataset Version reaches `validated`. |
| **Profile** | Computed descriptive statistics for a Dataset Version: per-column distributions, missingness, cardinality, one-way exposure/claim summaries. |
| **PSI** | Population Stability Index — distributional distance of a column between two Dataset Versions (or a live population vs a reference). |
| **Blob Upload** | A pending client upload to the blob store's staging area, recorded when an upload URL is issued: its workspace, principal, staging key, declared parts and completion deadline. Completing it promotes the bytes to a content-addressed Blob owned in that workspace (`07` §4.5, FR-1776). *(appended 2026-10-16, WK-1178, `SL-1722`, `RL-1724`)* |

### 2.2 Modelling layer

| Term | Definition |
|---|---|
| **Factor** | A rating variable as used by a model or rating algorithm — a named transformation of one or more dataset columns (identity, banding, grouping, interaction, spline, offset). |
| **Level** | A discrete value a categorical Factor can take. |
| **Banding** | A Factor transformation mapping a continuous column to ordered intervals, defined by explicit boundaries. A first-class, versioned, auditable object. |
| **Grouping** | A Factor transformation mapping many Levels onto fewer Levels. First-class, versioned, auditable; carries the method used (manual, credibility-weighted, tree-derived) and the evidence for it. |
| **Base Level** | The reference Level of a categorical Factor against which relativities are expressed. Chosen by exposure (default: largest exposure) or set explicitly. |
| **Response** | The modelled quantity: `claim_count`, `claim_severity`, `burning_cost`, `retention`, `conversion`, `elasticity`. |
| **Peril** | A cause-of-loss partition of claims (e.g. `AD`, `TP_PD`, `TP_BI`, `THEFT`, `FIRE`, `WS`). |
| **Model** | A fitted statistical model for exactly one (peril, response) pair. Types: `glm`, `xgboost`, `lightgbm`, `ebm`. Immutable once fitted. |
| **Model Version** | Models are versioned within a Model Family; `parent_model_id` records lineage (refit, respecified, rebanded). |
| **Custom Objective** | A named, versioned definition of a non-standard loss, either *declarative* (parameterised template) or *expression* (restricted DSL). Reusable across models; has its own approval status. |
| **Transparency artifact** | The mandatory explanation attached to a non-GLM Model: a GLM approximation (fitted to the GBM's predictions) and/or a SHAP-based factor summary. Required before a Model can be referenced by a Rating Version. |
| **Proxy Assessment** | A model-scoped, immutable **evidence** artifact measuring how strongly each of a Model's Factors is associated with a Protected Characteristic, over a Reference Population (`02` FR-91). It is attached to an approval request as evidence and is never a gate: it carries no threshold and no verdict. |
| **Reference Population** | The insurer-supplied table carrying a Protected Characteristic — one class per subject, or class shares per area — that a Proxy Assessment reads. The platform keeps only its source, as-at date, row count and digest, never the rows (`02` FR-2140). |
| **Protected Characteristic** | A characteristic the Equality Act 2010 protects (age, disability, gender reassignment, marriage and civil partnership, pregnancy and maternity, race, religion or belief, sex, sexual orientation). The platform never holds one as modelling data (`00` FR-12); a Reference Population is the one place it enters, and only for a Proxy Assessment. |
| **Peril structure** | The composition rule turning per-peril frequency × severity (or burning cost) predictions into a **Risk Premium**. |
| **Risk Premium** | Expected claims cost for a risk over the exposure period, before expenses, commission, profit loading, or optimisation. |
| **Loss treatment** | The way a Model Spec treats large losses in the response it fits: `none`, `capped`, `spliced` or `excess` (`02` FR-127). It is applied to the response at fit time and is part of `spec_hash`; the Dataset Version stays assumption-free. A Peril Structure declares its own per-peril *large-loss treatment* (`02` FR-189). |
| **Average claim** | A row's amount divided by its claim count. It is the quantity an attachment or a splice point is compared with, on every side of those treatments, never the amount divided by exposure; a cap acts on the response itself (`02` FR-127). |
| **Attachment** | The threshold, in integer minor units, above which a loss is in the layer above it; compared with a row's average claim. |
| **Limit** | The width of the excess layer, in integer minor units and optional; the layer's top is the attachment plus the limit. Absent, the layer has no top. |
| **Excess layer** | The part of a loss between the attachment and, where a limit is declared, the attachment plus the limit: `min(max(s - a, 0), L)` for an average claim `s`, an attachment `a` and a limit `L`. |
| **Splice point** | The attachment of a `spliced` treatment. A spliced model is fitted in two parts, the rows at or below the splice point and the excess above it, and the two are combined by the probability that a row's average claim exceeds it (`02` FR-127). |
| **Diagnostics** | Persisted model quality evidence: deviance/AIC/BIC, dispersion, residual plots, lift/gains, actual-vs-expected by factor, Gini, calibration, cross-validation folds. |

### 2.3 Rating layer

| Term | Definition |
|---|---|
| **Rating Algorithm** | The declarative DAG of calculation steps that turns a quote's raw inputs into a final premium. |
| **Rating Step** | A node in the DAG. **Exactly seven types exist**: `input`, `lookup`, `expression`, `table`, `model_call`, `constraint`, `output`. |
| **Sub-graph** | A reusable, versioned fragment of a Rating Algorithm (`03` FR-217), with declared, typed input and output ports, mounted by a parent algorithm and inlined into the parent's Bundle. It holds no premium on its own. |
| **Rate Table** | A versioned, typed table of rating factors/loadings keyed by one or more Factors. The unit an actuary edits when making a rate change. |
| **Rating Version** | An **immutable deployable bundle**: rating algorithm + all rate tables + referenced model artifacts + reference table pins. Lifecycle `draft → review → approved → live → retired`. |
| **Deployment** | The binding of a Rating Version to an Environment at a point in time. Recorded, reversible, audited. |
| **Deployment Request** | The subject of a `deployment` approval request: its own artifact, owned by the deployment module, whose row pins its evidence (RL-1301 A.1). |
| **Environment** | A named runtime target: `dev`, `uat`, `prod`. Each owns its own live Rating Version deployments and service-account scopes. |
| **Scoring** | Evaluating a Rating Version for one or more risks. **Real-time** (single quote, target p99 < 50 ms) or **batch** (portfolio re-rate). |
| **Replica** | One serving instance of the scoring API: N `uvicorn` worker processes, one per dedicated vCPU, behind one listening address. Real-time scoring's throughput budgets are per replica, and N is stated with every reading of them. *(Added 2026-10-12, RL-1685, PL-1454 DP-3 (b).)* |
| **Trace** | The per-step record of a single scoring call: step id, every intermediate value, table row matched, model output, and per-step timing. The backbone of explainability and dispute resolution. |
| **Dislocation** | The distribution of premium change between two Rating Versions over a fixed portfolio. |
| **Shapley attribution** | The decomposition of a Dislocation Run's premium change into its declared changes by exact Shapley values, allocated to integer minor units by largest remainder (`03` FR-266). |
| **Interaction residual** | Total change minus the sum of the isolated changes: the part no single change explains alone (`03` FR-266). |
| **Change group** | A named set of derived changes that attribution treats as one; the groups partition the derived changes exactly, at most 6 (`03` §3.9). |
| **Subset bundle** | An ephemeral, content-addressed bundle with a subset of the declared changes applied, compiled only to rate attribution; it has no Rating Version identity (`03` §3.9). |
| **Portfolio frame** | The one-row-per-policy input a Dislocation Run rates, with its columns and stamping rules (`03` §4.8). |

### 2.4 Optimisation & monitoring layer

| Term | Definition |
|---|---|
| **Demand Model** | A model of customer behaviour (conversion or retention) as a function of price and risk characteristics. A `Model` with response `conversion`/`retention`. |
| **Price Elasticity** | ∂ log(demand) / ∂ log(price), derived from a Demand Model. |
| **Optimisation Run** | A constrained search over candidate price adjustments maximising an objective (volume, profit, or a blend) subject to business and regulatory constraints. |
| **GIPP** | General Insurance Pricing Practices. The binding rules are **ICOBS 6B** (in force 2022-01-01), announced by FCA PS21/5 and amended by PS21/11. ICOBS 6B.2.1R: a firm must not set a renewal price higher than the equivalent new business price. Scope is home and motor insurance. |
| **GIPP check** | An automated comparison of new-business and renewal price surfaces for equivalent risks, producing per-segment evidence and an overall verdict, attached to a Rating Version. |
| **Drift** | Change over time in the live population's factor distribution (input drift) or in model performance (concept drift). |
| **A/E** | Actual vs Expected — realised claims experience compared with model prediction, sliced by factor, cohort, and time. |

### 2.5 Governance layer

| Term | Definition |
|---|---|
| **Approval Request** | The submission of one Governed Artifact (Model, Custom Objective, Rating Version, Validation Rule, …) for review, carrying its evidence bundle, a required checklist, and a change summary. |
| **Audit Event** | An immutable, append-only record: `actor, at, action, entity_ref, before, after, justification, trace_id, source`. |
| **Author** | Of an Artifact version under approval: the actor of that version's creation Audit Event. One definition for every approvable type; a `created_by` or `authored_by` column, where a row carries one, is a copy of it (`06` FR-353, amended 2026-09-28). |
| **Model Documentation** | A generated, human-readable dossier for a Model, Peril Structure, or Rating Version, assembled from persisted artifacts — never hand-maintained. |
| **Artifact** | Any versioned, immutable, JSON-serialisable object the platform produces: Dataset Version, Validation Report, Model, Custom Objective, Rate Table, Rating Version, Optimisation Run. |

### 2.6 Terms deliberately avoided

To keep search and traceability clean, these words are **not** used as entity names:
"experiment" (use Model), "campaign" (use Optimisation Run), "ruleset" (use Rating
Algorithm, except "Validation Rule Set" which is explicitly qualified), "snapshot" (use
Dataset Version), "release" (use Rating Version or Deployment).

---

## 3. Functional requirements (system level)

System-level requirements that no single module owns. Module codes are defined in §7.1.

| ID | Requirement |
|---|---|
| **FR-4** | Every Artifact is immutable once it leaves `draft`. Corrections create a new version with `parent_id` set; nothing is edited in place or hard-deleted. *(Amended 2026-10-04, RL-1379: an Artifact's compiled output is part of the Artifact for this rule, not derived metadata outside it. A Rating Version's Bundle summary and blob key are written only while the version is `draft` (`03` FR-239); a version that has left `draft` gets a new compiled output only as a new version.)* |
| **FR-5** | Every Artifact is JSON-serialisable and round-trippable: export → import into a clean instance reproduces byte-identical scoring behaviour. Binary blobs (boosters, parquet) are referenced by content hash, never embedded as pickles. |
| **FR-6** | Every number displayed in the UI is traceable to the Artifact and computation that produced it, via a stable `provenance` reference (`{entity_type, entity_id, version, produced_by_job_id}`). |
| **FR-7** | Every state transition of a governed Artifact emits an Audit Event (see `06-governance.md`). Audit writes are in the same transaction as the state change. *Clause added 2026-11-05 (OQ-2062, PL-2059 DP-4):* a state transition includes the event that brings a Governed Artifact into existence: each type's creation, and the entry into the Approval Request, Deployment Request and Job lifecycles, emits its Audit Event in the same transaction. Other creation and recording sites (for example `backtest.recorded`, `profile.created`) are not asserted by FR-7. |
| **FR-8** | All pricing computation lives in `pricing-core` and is callable without the backend. The backend orchestrates and persists; it never contains actuarial maths. |
| **FR-9** | All shared data shapes are defined once in `packages/model-schema` and generated into (a) JSON Schema in `docs/contracts/schemas/`, (b) OpenAPI, (c) frontend TypeScript. No shape is hand-written twice. *(Clause 2026-11-17, wording corrected 2026-11-18 after the review of #1923, Part of #1918, enacting `OQ-649` (b) at path granularity: a property path below the top level, reached through `properties`, `items`, unions and `allOf`, that exists on one side only of a compared contract, generated or authored, fails the drift guard unless it is declared in `ONE_SIDED_PATHS` in `backend/tests/test_contracts.py` with its reason, class and owner issue; a declared path that is no longer one-sided fails; and the count of declared paths equals a ceiling, so it cannot grow, or leave a free slot, without an edit to the ceiling in the same change (a like-for-like swap is refused by no test and shows in review as an added line in the declared list); map values under an object-valued `additionalProperties` or `patternProperties` are not walked yet (a later slice of #1918).)* |
| **FR-10** | Monetary values are integer minor units (pence/cents) or `Decimal` throughout the rating path and all persisted rate tables. Floats are permitted only inside model fitting and diagnostics, never in a quoted premium. **One workspace, one currency** (OQ-542, decided 2026-08-14): the code is a workspace setting and is carried on every artifact's envelope, so multi-currency in Phase 4 adds FX effective-dating rather than migrating every monetary column. *(Scope, recorded 2026-08-24 — W6b-13b.)* The rule above is scoped to the rating path and persisted rate tables, and its carve-out permits floats in model fitting and diagnostics, so a diagnostic **payload** is textually outside it — while the platform does not behave that way: `OneWayRow` (`packages/model-schema/src/model_schema/profiles.py:141`) is a diagnostic artifact that still types `claim_amount_minor` as strict `MoneyMinor`, and `packages/pricing-core/src/pricing_core/data/validate.py:918` casts with `int(...)`. *(Boundary, recorded 2026-08-24 — OQ-539.)* The carve-out reaches **statistics, not amounts**, and the test is **what a quantity denominates, not how it was computed**. A quantity that denominates money stays integer minor units or `Decimal` **wherever it appears**: inside a diagnostic payload, inside one published through an untyped `dict[str, Any]`, and in a threshold or bound on a monetary quantity. Being added to another amount, compared against one, or quoted is **indicative of a money denomination and is not the test** — the same demotion division gets below, and for the same reason: each is something done *to* a quantity, and the test is what the quantity is. Two corollaries, because the first drafting of this sentence got both wrong. **A bound takes its kind from the quantity it bounds, and the direction never reverses** — comparison is **dimensional**: money-per-claim compared against a band in money-per-claim is a statistic against a statistic, and comparing a statistic against a bound does not make the statistic money, it makes the bound a statistic's bound. Of the three, only *compared against one* was load-bearing here: *added to another amount* is dimensional already, and *quoted* inherits the **quoted premium** of this requirement's first sentence. And **a bound's name is not evidence of its kind**, since the `..._minor` marker is exactly what is under test in the names released below — `_severity_range` (`packages/pricing-core/src/pricing_core/data/validate.py:1071-1076`) compares `mean_severity`, the exemplar statistic named in the next sentence, against `min_severity_minor` and `max_severity_minor`, and reading those names as making mean severity monetary would invert the one classification this requirement is surest of. It is not coerced to float at a read site. A quantity that denominates a rate, ratio, share or fraction is a statistic — it may be a float wherever it appears, and by FR-23 it may not be named `..._minor`. **Division is evidence of the second kind, never the test**: money divided by a count is still money, so a boundary resolving on division alone would make a per-instalment or apportioned premium a statistic and license a float one, which the sentence above already forbids. This states the line the platform already held without writing it down — `OneWayRow` (`packages/model-schema/src/model_schema/profiles.py:156`) types `claim_amount_minor` as strict `MoneyMinor` though it is a diagnostic artifact, while `mean_severity` beside it is `float \| None`, which is the same line OQ-544 drew from the other side on 2026-08-17: the mean keeps its float **and** loses the suffix, being a statistic on both counts. One consequence is not mechanical and is recorded so it is not discovered as a regression: a money-denominated value obtained by interpolation needs a **stated rounding direction**, because rounding moves the value. `_large_loss`'s quantile branch (`packages/pricing-core/src/pricing_core/data/validate.py:960-967`) interpolates linearly and the result is the cut in `values.filter(pl.col(column) >= absolute)`, so rounding it down admits more rows and up admits fewer — the check's own verdict changes with the direction. Its other branch takes a threshold already declared in minor units and the `float(...)` there is pure loss. Which side of this line **burning cost** falls on is **OQ-538**, decided 2026-08-25: a statistic — the reconciliation's `..._minor` suffix is the defect FR-23 governs, and the rename is released work. This requirement governs **values**; the reservation of the `_minor` *name* is FR-23, which is not scoped. *Renamed 2026-08-26 (W6b-15): the `validate.py` names cited above are pre-rename names. FR-23's row carries the rename note.* *(Recorded 2026-08-27, W6b-20 — OQ-551 decided 2026-08-26 (b): a view that formats a monetary amount reads the dataset's currency via `getDataset(slug)`. A hardcoded currency default is forbidden: a wrong symbol renders a right-looking wrong number, and a fallback that duplicated the contract's own `@default GBP` is what hid the defect. The slice map's "00 §5.3 records the rule" locator was the Error model; the rule lives here, on the money-correctness requirement.)* |
| **FR-11** | Determinism: given identical inputs and pinned artifact versions, model fitting and scoring reproduce identical outputs. All stochastic operations take an explicit persisted `random_seed`. |
| **FR-12** | Datasets are treated as pseudonymised. The platform stores no direct identifiers (name, address line, email, exact DOB) as modelling columns; ingestion rejects columns tagged `direct_identifier` ~~unless explicitly configured as a passthrough key that is excluded from all Factors~~. *(amended 2026-08-24 (WK-664): the struck exemption names a mechanism that does not exist, and the need behind it is met by classification instead. The refusal itself is unchanged and is delivered.)* *(i)* **There is no passthrough configuration, and there is no evidence there ever was one.** Outside this sentence, no specification, schema field, enum member, ingestion argument or database column names such a thing — the only other occurrences of the word in the repository are ordinary English in unrelated prose. The exemption the platform actually enforces is `01` FR-39's, appended as FR-40: a `direct_identifier` column must be **dropped or pseudonymised**, checked at ingestion before any row is written, with `DIRECT_IDENTIFIER_PRESENT` naming FR-39 as the rule it applies. This row was the sole outlier, so the disagreement is resolved in favour of the three artifacts that agree (`CLAUDE.md` §0). *(ii)* **A key column reaches modelling by being classified, not by being exempted.** `pii_class` has a `pseudonymous_key` member, which `MODELLING_FORBIDDEN_PII` does not contain, and `01` §4.1's canonical dictionary classifies `policy_id` exactly that way — so a stable join key is carried by declaring what it is, while a column classified `direct_identifier` has no route through at all. That is the stronger rule and the reason the struck clause is not worth rebuilding: an exemption applied to a direct identifier keeps the identifier and moves the risk downstream, whereas classification asserts there is no identifier left to keep. *(iii)* **The second half is struck as wording only, and the gap it named is real, wider than this row, and owned elsewhere.** Nothing excludes a column from Factor construction on its `pii_class` today, for any class — `Factor.prohibited` is an author-set boolean that no code derives from the dictionary. That is recorded at [`../roadmap.md`](../roadmap.md)'s "The modelling PII guard is unenforced" finding, whose §14 disposition proposes a new unit with its own id and owner and is awaiting a maintainer acceptance line. Striking the clause here removes a promise this requirement never kept; it neither closes that gap nor claims custody of it. |
| **FR-13** | Every long-running operation (validate, fit, score-batch, optimise, monitor) is a **Job** with a uniform lifecycle, progress, cancellation, log, and result reference (see `07-platform.md`). |
| **FR-14** | The platform exposes a documented OpenAPI 3.1 surface; the SPA is a pure client of it. Any action possible in the UI is possible via the API. |
| **FR-15** | Time is stored as UTC `timestamptz`. All business-effective dating (reference data, rating versions) uses explicit `effective_from` / `effective_to` half-open intervals `[from, to)`. |
| **FR-16** | **One tenant, one deployment — permanently, not for Phases 0–4** (OQ-540, decided 2026-08-15 by [ADR-710](../adrs/ADR-00710-tenant-isolation-is-a-deployment-boundary.md)). All schemas carry a `workspace_id`, and a **Workspace is an organisational container inside one tenant** — a business unit or line of business, and the scope for RBAC (`06` FR-345), settings (`07` §3.8) and the audit chain (`06` FR-372). **It is not an isolation boundary and no document may describe it as one**: the isolation is the deployment (FR-17), and a `workspace_id` believed to be a security boundary is the belief under which someone writes the cross-workspace query that nothing prevents. |
| **FR-17** | **No running component that carries tenant data is reachable from more than one tenant's deployment** — application instances, database, cache and broker, object storage, encryption keys, and the audit chain are per tenant (ADR-710). What may be shared is what carries no tenant data: container images, infrastructure code, CI, and public reference data (`01` FR-72). A shared managed database or bucket satisfies this only if no tenant's credentials can reach another's data; "separate schema, same connection" does not. |
| **FR-18** | **Provenance names the build.** Every Job records the platform version it ran on, and every generated dossier (`06` FR-376) states it alongside the artifacts it assembled. Under ADR-710 each tenant runs its own deployment, so version skew between tenants is normal and permanent: "the platform computed this" stops being a single, knowable thing, and a figure reproduced two years later must be attributable to the build that produced it. Owned by **WK-674**; any earlier `Job` migration should carry the column rather than wait. |
| **FR-19** | **Each workflow journey (`docs/workflows/WF-698…05`) is evidenced twice, and a marker on an existing test is not one of them** (OQ-543, decided 2026-08-15). **(i)** A mechanical citation audit, running in CI on every docs change, asserts that every endpoint path and `pricing-core` function a journey step cites is declared by the owning module's §5.1 or §5.2 — the `scope-audit.py --endpoints` idea one level up, catching the class of drift that a spec and a journey disagreeing produces. **(ii)** One end-to-end test per journey, driving it through the platform, written by the workstream that completes the last module the journey touches — which in every case is the phase whose exit criterion names it (`roadmap.md` §12), so `WF-698` is **WK-661**'s. Marking an existing test with a journey id claims a journey where one slice is covered, which is the failure this requirement exists to refuse. **(i) delivered 2026-08-17 (WK-661)** as `scripts/audit-docs.py` check 21, run by `docs.yml` on every `docs/**` change and marked in `tests/test_repository_invariants.py` so it is visible to `req-coverage.py` rather than enforced invisibly. It found drift on its first run — WF-698 cited a `profile_version()` that `01` §5.2 renamed to `profile_frame` / `profile_parquet` on 2026-08-15 without the journey following. Making it mechanical required a citation **form**, recorded in `docs/workflows/README.md`: an endpoint is `` `METHOD /path` `` and a `pricing-core` function is `` `name()` ``, the parentheses being what distinguishes a citation from a column name or a parameter in the same cell. **(ii) delivered *partially* for `WF-698` on 2026-08-17 (WK-661)** as `backend/tests/test_wf01_journey.py`: one test walking A→E2 and E6→E10 through the same Jobs and services a caller reaches — ingest, the failure loop, validation, split, bandings, groupings, a GLM and an XGBoost fit, diagnostics, the transparency artifact, the comparison, submission, the self-approval refusal, and approval. **Steps of that journey the platform could not execute were named rather than skipped**, each pinned as an **inverted assertion** — one that passes while the capability is absent and fails the day it lands. **All three fired as designed and are now driven, so (ii) is delivered for `WF-698` (2026-08-18).** E4 and E5 went red when `PerilStructure` landed and the peril-structure slice drove them: the journey composes a structure over the selected model, reconciles it through the real worker, and submits and approves it alongside the model. **D7** went red the same day when `interaction` became resolvable (FR-92) and the interaction slice drove it. The pinned test is deleted rather than emptied — assertions that stood in for journey steps, with the journey now containing the steps. Two divergences are recorded in the test rather than pinned, because both are limits of that fixture and not of the platform: E4 composes AD as burning cost where the journey says frequency × severity (severity responds to cost *per claim*, and every claim-free row in the book carries a zero a Gamma refuses), and D7 crosses banded age with vehicle group where the journey names `annual_mileage × driver_age` (the book has no mileage column). `packages/pricing-core/tests/test_perils.py` and `test_interactions.py` drive both shapes directly. The other four journeys' (ii) remains outstanding, each with the phase whose exit criterion names it. |
| **FR-20** | An artifact may only reference artifacts that are in a state at least as mature as its own (a `live` Rating Version cannot reference a `draft` Model). Enforced at transition time, not just at creation. |
| **FR-21** | **The exact-decimal types refuse a `float` at validation** (`OQ-547`, decided 2026-08-19). FR-10 makes exactness a rule about *storage*; this makes it a rule about *input*, which is where the precision is actually lost. `DecimalStr` and `Relativity` reject a `float` outright — `12.0` as firmly as `0.1 + 0.2`, for the reason `MoneyMinor` already rejects `250.0`: a whole-valued float coerces cleanly, and accepting it teaches the next caller that a float is fine here. `int`, `str` and `Decimal` remain valid, the string form being what every contract round-trip carries. **A caller that legitimately computes in float quantises explicitly before the boundary** — `pricing_core.data.profile._stored_exposure` is the precedent — which puts the choice of decimal places in reviewable code rather than in whatever binary expansion the hardware produced. Delivered 2026-08-19 in `model_schema.money`; the JSON Schema was already `type: string`, so a JSON *number* was contract-violating before this and is now refused rather than silently coerced. ***Amended 2026-11-05 (WK-1178, SL-2056, PL-2055; FD-1337):*** **an exact decimal serialises in positional notation, never with an exponent**, so every value `DecimalStr` and `Relativity` publish matches the pattern of their own JSON Schema (`1E-7` is written `0.0000001`; `Decimal("1E+1")` is written `10`); the input side is unchanged and still accepts `"1E-7"`, and a spelling with trailing zeros (`66000.440`) is kept. **A field a governed hash reads serialises one spelling per value:** `MonotoneInInput.lower` and `.upper`, read by `suite_content_hash`, drop trailing zeros as well (`10`, `1E+1` and `10.0` all write `10`), so equal bounds give one hash; every zero (`-0`, `0.00`, `0E+3`) is written `0`, and the normalisation is exact, sized to the value's own digits and trapping `Inexact` and `InvalidOperation`, so it never rounds to the ambient context's precision (2026-11-05, audit N2). ***Amended 2026-11-05 (WK-1178, SL-2056, PL-2055; to-lead "2026-11-05 20:46:28 GMT", N1 ruled (a)):*** **writing is bounded, validation is not.** `DecimalStr`, `Relativity` and `CanonicalDecimalStr` write one way, through one function (`model_schema.money._positional`), and refuse a value whose adjusted exponent is beyond 308 in either direction (`1E+309` and `1E-309` are refused, `1E+308` and `1E-308` are written); the refusal is a serialisation error, an `InputFreeError` whose message carries no value. The bound is not lifted for zero in `DecimalStr` and `Relativity` (`0E-999999999` written positionally is the same gigabyte); `CanonicalDecimalStr` writes every zero as `0` and so never refuses one. **The refusal is coded where a request can reach it:** a response (or any FastAPI response model) that carries such a value answers **422** `DECIMAL_OUT_OF_RANGE` (`backend/src/app/errors.py` `_handle_serialization_error`, a generic code like `VALIDATION_FAILED` and `NOT_FOUND`, but owned by this module's block in §5.3 *(amended 2026-11-05, WK-1178 SL-2056: one owner, so audit-docs check 10 reads it)*), whose problem names no value (NFR-499); it is never the 500 `INTERNAL_ERROR` an unnamed serialisation fault becomes. Because the check runs when the response is written, a route that commits before answering has committed; a route that must refuse before work validates the field itself. The one route that takes a `DecimalStr` from a request body today, `POST /peril-structures/{id}/reconcile` (`tolerance`), carries it into the Job's parameters as `str(tolerance)` and answers with a Job, so it writes no positional text from the request (held by `backend/tests/test_decimal_write_bound.py`). The reason is FR-273: the engine carries float64, whose magnitude ends near `1E+308`, so a value past it is no value the engine can use, and positional text grows with the exponent (`1E+999999999` is a gigabyte). Validation takes any exponent as before. Hash sites read for this clause: `suite_content_hash` (reached), `bundle_hash`, `spec_hash`, `version_content_hash`, `definition_hash` (none reads a `DecimalStr` field) and the audit-event hash (it hashes the JSON a writer passes; a `DecimalStr` there changes only in spelling, and only for an exponent-form value, of which the re-measure in LG-2057 counts the stored ones). |
| **FR-22** | **The audit cross-checks every module's §5.1 error-code table against the registry that makes a code raisable** (OQ-548, decided 2026-08-21). `audit-docs.py` check 10 already parses each spec's §5.1 ownership block for the ownership-exclusivity check; it gains a second comparison, against `backend/src/app/errors.py`'s module frozensets (`DATA`, `MODELLING`, `GOVERNANCE`, `PLATFORM`). The two lists must agree in both directions: a declared code absent from its module's frozenset fails, because the spec is promising a code no caller can branch on; a registered code no spec declares fails, because a code with no owner is a code nobody audited. Re-raised codes stay excluded, exactly as the ownership check excludes them. A module that declares owned codes while no frozenset exists (`03`, `04`, `05`) is reported in the audit's notes with its count rather than failed — its codes are declared for a phase whose backend cannot raise them yet — and the agreement rule applies automatically the day a frozenset appears. The check lands with the six discrepancies that exist today resolved, each with a verdict rather than a silence: `OBJECTIVE_GRAMMAR_VIOLATION`, `OBJECTIVE_NONFINITE_DERIVATIVE` and `OBJECTIVE_NOT_CERTIFIED` are declared-and-unbuilt for Phase 2's `expression` objectives (OQ-573) and are marked as such in place; `PICKLE_PERSISTENCE_REFUSED` and `TRANSPARENCY_ARTIFACT_REQUIRED` are declared and never raised — the type refuses `pickle` by having no spelling for it, and FR-211 checks R3 by query — and are struck with dated notes; `MODEL_SPLIT_REQUIRED` is registered and raised and gains its `02` §5.1 declaration. Per `CLAUDE.md` §13.4 the check is proven to fail on a deliberately introduced divergence before it is trusted. **Owner: the maintainer; the trigger is Phase 1a's exit demo**, because the gate the demo is checked against is the thing this check strengthens. |
| **FR-23** | **The `_minor` suffix is reserved for integer minor units** (`OQ-544`, decided 2026-08-17). FR-10 governs *values* and is scoped to the rating path and persisted rate tables; this governs *names*, and it is **not** scoped — a diagnostic may hold a float, but it may not call one `..._minor`. The two do not conflict, and separating them is what makes a mean severity expressible: keep the float, drop the suffix. *Written down 2026-08-24, not introduced then* — `01` FR-64 was specified to act on it, and `scripts/audit-docs.py` check 12 has enforced it all along while citing FR-10, a requirement whose text does not contain it; a reader narrowing FR-10 to its stated scope would have left that check appealing to an authority that, as written, permitted what the check rejects. Enforcement reaches markdown and schema files only, matching a reserved name against a fractional literal, so it sees neither Python source nor a runtime payload: `validate.py` publishes the suffix on a mean severity, a ratio, at `:1072`–`:1073`, `:1077` and `:1078`, and the read site coerces with `float(...)` so the integers W6b-13b's catalogue writes do not constrain it. Those names pre-date FR-64's rename (`989308b` is an ancestor of `667c8fe`), so the rename never reached them rather than half-applying; correcting them changes a published validation-report payload and is scheduled with **OQ-539**. `claim_amount_minor` is a dataset column name and `total_negative_minor` (`:918`) is `int(...)`-cast: both conform. *Renamed 2026-08-26 (W6b-15): the five names cited above are `min_severity_minor` to `min_severity`, `max_severity_minor` to `max_severity`, `mean_severity_minor` to `mean_severity`, and the burning-cost pair to `observed_burning_cost` and `modelled_burning_cost`. The OQ-539 and OQ-538 register rows keep the pre-rename names as their record.* |
| **FR-24** | **A Contents cell in a module spec's §5.3 Frontend views table is prose and binds nothing** (OQ-549, decided 2026-08-24). What a view must show is stated in a numbered requirement or in the generated contract; a cell that appears to add an obligation adds none. A cell may instead declare its own kind, inside the cell: *declared-exhaustive*, meaning the view shows what the cell names and nothing further, or *declared-prose*, meaning no binding list may be derived from it. Only a declared-exhaustive cell binds. The affordance is not invented here — `02` §5.3's Diagnostics cell already declared itself prose and forbade deriving a chart set from it, which is why the rule names both halves rather than exhaustiveness alone. **The rule is in force now, and its carve-out is per-cell rather than suspensive.** It binds every §5.3 Contents cell except the seven named below, each of which carries an obligation held in no requirement and no contract and so **remains binding until it is discharged** — discharged meaning raised as a numbered requirement or declared exhaustive. It is put this way round because the alternative reading, that the whole rule stays inert until all seven discharge, would leave every *other* cell binding an obligation this requirement has just found to be unwritten, which is the state the requirement exists to end; and because a per-cell carve-out is what makes the seven safe — none is repealed by a rule that has not reached it. The seven: `01` Validation report's blocked/unblocked banner, and `01` §5.3's own unnumbered *Interaction requirement* ordering paragraph, which is not a cell and which a cell-scoped sweep does not reach; `02` Diagnostics (declared-prose, discharged with this requirement) and `02` Objective certificate's `violated`-as-a-finding presentation rule; `03` DAG designer's on-node live validation; `05` Drift's importance-weighted ordering; `07` Jobs' SSE live updates. They are enumerated rather than described because a migration clause that misses one repeals it exactly as silently as ruling every cell non-binding would, which `CLAUDE.md` §0 forbids. Two of the seven cite a requirement that does not carry their obligation — FR-152 governs non-convex objectives and says nothing about presentation, and FR-316 requires importance be reported *alongside* drift, never as an *ordering* — so a discharge is checked by reading the cited requirement's predicate, not by confirming its id exists — and an id-matching sweep across the seven will report all of them green. **Each discharge is owned by the slice that builds the view carrying it, and falls due at that slice's plan**, stated as a rule rather than as slice ids because ids are re-cut and an id written here would age into a wrong owner. The `03`, `05` and `07` cells belong to no Phase 1b slice: under `CLAUDE.md` §0 they are a spec change only, and building against them ahead of their phase is forbidden whether or not this rule has reached them. The contract-is-the-floor half is OQ-587's decided rule of 2026-08-21; OQ-587 says nothing about a cell being prose, and that half rests on the `02` §5.3 Peril structure library precedent alone. **Amended 2026-10-09 (`RL-1474`): the `03` DAG designer's on-node live validation is discharged** by `03` FR-1607, raised as a numbered requirement and served by a validate-only route. The other exceptions' state is unchanged by this line. |
| **FR-25** | **A route the frontend registers is reachable from the application entry by following links alone.** Raised 2026-08-25 (WK-664). The obligation is stated here because it is stated nowhere: `00` §5.6 names the canonical views and their routes, each module's §5.3 gives a View/Route/Contents table, and none of the three columns carries a reachability concept — FR-24 has since ruled a Contents cell prose that binds nothing, so it could not carry one either. The narrow claim is that **no numbered requirement states reachability**; three passages of unnumbered prose do, and each reaches exactly one screen. `03` §5.3's *Interaction requirement* has the premium ladder waterfall *"reachable in one click from any traced quote"* (`03`:546); `04` §5.3 repeats the form for the binding-constraint panel, *"every headline number ... one click from 'which constraint held this back'"* (`04`:313, FR-288); and a dated build note has the factor workbench *"reachable from a `validated` version's detail view"* (`02`:2632). **None of the three is a Contents cell**, so FR-24 does not reach them and could not have ruled on them — they are prose of a different kind, carrying a real obligation and carrying it invisibly. Being unnumbered is the whole problem: **an id sweep cannot see them**, so nothing joins them to each other, to a test, or to the route graph they are all describing. **The third is already silently false, and its mechanism is the argument for this requirement.** `02`:2632 asserts reachability one hop up, and at that hop it is true — `views/DatasetDetailView.vue` links `/data/:slug/v/:version` (`:201`-`:202`), and `VersionDetailView` links `/factors/:id` (`:127`). Every link on the path exists. The cut is three hops upstream at `DatasetListView`, so the claim is **locally true at every hop and globally false**, and no reviewer standing at the factor workbench could have seen it. That is precisely what per-screen prose cannot check and a route-graph test can: reachability is not a property of a link, it is a property of a path, and only the graph has paths in it. **Measured 2026-08-25 against `frontend/src/router/index.ts`: 3 of 18 registered routes are reachable.** The entry is `/`, which redirects to `/data`; `App.vue`'s nav offers `/data`, `/demo` and `/reference`; and the traversal stops there because `frontend/src/views/DatasetListView.vue` contains **no `RouterLink`, no `router.push` and no `<a>`** while rendering each dataset's slug as a plain `<span>` (`:183`-`:184`) — it holds the value a link needs and does not link it. That one view is both the redirect target and the `Data` nav item, so it severs the entire `/data/:slug` subtree beneath it. **The requirement is not satisfied by a route existing, and this is why it is worth a number:** `#223` added three routes on the day this was measured — `/objectives`, `/objectives/:id/certificate` and `/metrics` — and every one is orphaned, taking the orphan count from five to eight while the reachable count did not move. Nothing failed, because nothing was checking. **Reachability is defined over the route graph, not over literal URLs**: a parameterised route is reachable when a reachable view links to it supplying the parameter, so `/data/:slug` is discharged by a dataset row linking its own slug and not by any view knowing a slug in advance. **The demo entrance does not discharge it** — FR-408 puts that whole path behind `dev_auth_enabled`, `False` by default, so it is absent from the deployment this requirement is about; and `backend/src/app/demo/guide.py` links each §5.3 table's *route string*, so a parameterised row opens at the literal `:slug`. **Enforcement is a test over the registered routes, not an assertion**, per `CLAUDE.md` §13: it builds the link graph from the router and the view sources, and fails naming every route with no inbound path from the entry. Scoping it to *registered* routes is deliberate and is what keeps it inside `CLAUDE.md` §0 — it can never demand that a later phase's view be built, only that a view already built be reachable. Two findings are recorded with it rather than left to the implementing slice to rediscover. **First, `/models` is a missing route, not a broken link**: `00` §5.6 declares *Model list / detail / diagnostics* at `/models`, the router registers six `/models/…` paths and no bare `/models`, and `views/ModelComparisonView.vue`'s link to it is therefore the one artifact in the repository that is right — the model subtree has no list entrance at all, so repairing `DatasetListView` alone reconnects the data subtree and leaves the model subtree unreachable. **Second, `WF-698` A9 has no route to it**: the profile view `/data/:slug/v/:version/profile` is orphaned, and `views/VersionDetailView.vue` links that version's validation report and factor workbench while omitting its profile — a step Phase 1b's exit journey requires. Owner: the slice that carries the wiring; the requirement is stated here so the slice has something to be checked against. |
| **FR-1188** | **At every workstream close, a reviewer verifies that each requirement a workflow step cites still says what the step claims.** For every step of a `docs/workflows/` journey that cites a requirement in the closing workstream's scope, the reviewer reads that requirement's clauses, including its dated amendments. The closure record then states, for each such step, either that the requirement still says it or which step and which clause disagree. A disagreement is filed as a finding. No script does this: `audit-docs.py` checks 14 and 21 score mentions and declarations, never content. The procedure is `.claude/skills/close-workstream` §5c. (OQ-554, decided 2026-09-28 by delegation, option (b); `RL-1184` E9.) |

> **FR-6, dated amendment 2026-10-22 (PL-1856 slice C, FD-1723).** FR-6 is **narrowed to what
> is built: the per-artifact producing-Job id** (the `produced_by_job_id` element of the
> reference), carried as `job_id: UUID | None`, not the shared `provenance` object. The census,
> read in each owning module (`packages/model-schema/src/model_schema/` and the `*Row` tables
> in `backend/src/app/db/models.py`, at `f3462d8f`), of the governed shapes that carry it:
> `ValidationReport` (`validation.py:548`), `Profile` (`profiles.py:188`), `Diagnostics`
> (`diagnostics.py:705`), `ModelComparison` (`comparison.py:249`), `Backtest`
> (`backtests.py:117`), `TransparencyArtifact` (`transparency.py:208`), `RegressionRun`
> (`regression.py:326`), `MetricCertificate` (`metrics.py:237`), `ObjectiveCertificate`
> (`objectives.py:832`) and `DislocationRun` (`dislocation.py:200`). **Only the UI half is
> carried to the §14 review** for an owner (the maintainer's entry "2026-10-14 11:28:56
> BST": "Owners at §14: FR-6 UI half"). For transparency, and not as a carry: `DatasetVersion`,
> `Model`, `CustomObjective`, `RateTable`, `RateTableVersion` and `RatingVersion` carry no
> `job_id`, and the shared `provenance` object `{entity_type, entity_id, version,
> produced_by_job_id}` is not built, and all of these are **outside the narrowed FR-6**; a
> later wish to bring them in is a new FR or an OQ, not this clause. `CR-819:128` cites FR-6
> for a trace id; that is a trace id, not provenance, and FD-1723 records the correction. The
> citation is not edited.

| ID | Requirement |
|---|---|
| **FR-2159** | **The read response of each of the ten governed shapes that carry `job_id` carries a read-side `Provenance` object, which re-widens FR-6 from the bare producing-Job id to one shared shape** (#1519 (OQ-1910), decided 2026-11-14, option (b); [ADR-2160](../adrs/ADR-02160-the-1506-works-decided-items-the-provenance-object-and-finer-level-diagnostics.md)). `Provenance` is a read-side class in `packages/model-schema`. The API composes it from the artifact's stored identity and its `job_id` on every read, and it is never persisted: no persisted shape, stored row, migration or stored hash changes. The ten shapes are those of FR-6's amendment of 2026-10-22: `ValidationReport`, `Profile`, `Diagnostics`, `ModelComparison`, `Backtest`, `TransparencyArtifact`, `RegressionRun`, `MetricCertificate`, `ObjectiveCertificate` and `DislocationRun`. **The object names two kinds of identity** (#1868, decided 2026-11-15, option (a)). The first is the shape's own: `entity_type`, and `entity_id` as a UUID, since none of the ten has a slug or a version of its own. The second is the governed artifacts the shape is about: `subject_refs`, a list of references in the `refs` form (`{type}:{slug}@{version}`, §4.2 ID-3), which is never empty for a shape that has a governed parent. It holds one reference for each of the seven shapes with a single governed parent: the Dataset Version for `ValidationReport` and `Profile`; the Model for `Diagnostics`, `TransparencyArtifact` and `Backtest`; the Custom Metric version for `MetricCertificate`; the Custom Objective version for `ObjectiveCertificate`. It holds two or more, in this order, for the other three: for `ModelComparison`, the compared Models in `summary.model_refs` order; for `DislocationRun`, the baseline, then the candidate; for `RegressionRun`, the regression suite, then the rating version. The producing Job is `produced_by_job_id`: the stored `job_id`, or null where none was recorded. **The object omits `computed_at`**: it is composed on every read and never persisted, so nothing in it is an honest source for that value. A later requirement can add one. The object's exact field names and types, including the closed set of names `entity_type` takes, are fixed by the generated contract of the `Provenance` class, which binds what the views show (FR-24). Its JSON Schema is generated from the class into `docs/contracts/` and replaces the hand-authored `docs/contracts/schemas/common/provenance.schema.json` (#1810, decided 2026-11-14, option B). **Display** (#1869, decided 2026-11-15, option (a)): each of the ten shapes' views shows the producing Job's id as text, or "not recorded" for a null id, never a blank. It is not a link: there is no Jobs view yet (`/jobs`, owned by `07`, §5.6), and the Work that builds that view adds the link. The display reads the `Provenance` object alone, so adding the link changes none of its inputs. Until then, an actuary can see which Job produced an artifact but cannot open that Job from the view. `DatasetVersion`, `Model`, `CustomObjective`, `RateTable`, `RateTableVersion` and `RatingVersion` record no producing Job and carry `produced_by_job_id: null`; one of them is brought in later only by its own requirement, one artifact at a time (#1519). |

> **FR-2159, dated amendment 2026-11-21 (decided on #1961, comment 7060609084, point 2;
> ADR-2170).** A read that answered before the object existed does not fail on a
> governed parent whose stored reference cannot be read. An example is a Model whose family
> slug is outside the slug grammar, which nothing holds family slugs to. The object leaves such
> a parent out of `subject_refs` and reports it in its optional `unnamed_subjects` (null when
> every parent is named). The view says in words that a governed parent could not be written
> as a reference, never a blank. #1868's "`subject_refs` is never empty" stands for every parent
> the reference form can name; ADR-2170 supersedes ADR-2160 for this one point.

---

## 4. Data contracts — entity map

Detailed field-level contracts live in each module spec and in `docs/contracts/schemas/`.
This section fixes the relationships and the identity rules.

### 4.1 Entity relationship map

```text
Workspace
 └── Dataset ──────< DatasetVersion ──< ValidationReport
                          │      └────< Profile
                          │
                          ├──────< Factor ──< Banding | Grouping
                          │
                          └──────< Model ──< Diagnostics
                                    │  └───< TransparencyArtifact
                                    ├── uses ▸ CustomObjective (optional)
                                    └── parent ▸ Model (lineage)

ReferenceTable ──< ReferenceTableVersion

RatingAlgorithm ──< RatingVersion ──< RatingStep
                          │      └──< RateTable (pinned versions)
                          ├── references ▸ Model (pinned)
                          ├── references ▸ ReferenceTableVersion (pinned)
                          └──< Deployment ──▸ Environment

RatingVersion ──< OptimisationRun ──< PriceAdjustmentProposal
RatingVersion ──< GippCheck
Deployment    ──< ScoringTrace (sampled) ──< MonitoringAggregate

* ──< ApprovalRequest ──< ApprovalDecision
* ──< AuditEvent
* ──< Job
```

**Above `Workspace` sits the deployment, and it is not drawn here because it is not an
entity** — one tenant, one deployment, nothing shared (FR-16, FR-17, ADR-710). A
Workspace is an organisational container *inside* a tenant, and a diagram that showed two
tenants would show two of these trees in two systems.

### 4.2 Identity and versioning rules

| Rule | Detail |
|---|---|
| **ID-1** | Every entity has a `uuid` primary key (`UUIDv7`, time-ordered) plus a human-readable `slug` unique within its parent scope. |
| **ID-2** | Versioned entities carry `version: int` starting at 1, monotonically increasing per parent, and never reused — including after deletion of a draft. |
| **ID-3** | The canonical external reference to any artifact is `{type}:{slug}@{version}` (e.g. `model:motor-ad-freq@7`, `rating_version:motor-gb@27`). This string form appears in traces, documentation, and the audit log. The version is always the ID-2 integer — the earlier `motor-gb@2026-04` example contradicted ID-2 and the reference pattern, and was corrected 2026-08-14 when generation compared the two. **Amended 2026-10-03 (`RL-1383`): a `factor` reference's slug may contain `_`.** For every other type the slug is `[a-z0-9][a-z0-9-]{1,62}`, the `slug` pattern of §4.3. For `factor` it is `[a-z0-9][a-z0-9_-]{1,62}`, because a Factor's slug is the name of its term in a design matrix, a feature list and a rate-table key (`02` §4.1), and `02`'s own example, `driver_age_banded`, contains one. A reference whose slug its type's pattern does not admit is refused, whether it is parsed from the string or built from its fields. |
| **ID-4** | Content-addressed blobs (parquet, booster JSON, report PDFs) are stored at `blob/{sha256}` and referenced by hash + size + media type. Identical content is stored once. |
| **ID-5** | Soft-delete only: entities gain `archived_at`; nothing is removed from the database. Physical purge is an Admin-only, audited, workspace-scoped operation used for GDPR erasure. |

### 4.3 Common field conventions

Every persisted entity carries the envelope below (defined once in `model-schema` as
`ArtifactEnvelope`, referenced by every module contract):

```json schema=ArtifactEnvelope
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "workspace_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "slug": "motor-gb-quote-bind",
  "version": 1,
  "status": "draft",
  "currency": "GBP",
  "created_at": "2026-08-14T09:00:00Z",
  "created_by": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "updated_at": "2026-08-14T09:00:00Z",
  "archived_at": null,
  "parent_id": null,
  "labels": {"line": "motor"},
  "description": null
}
```

The values above are literal so that the block is a valid `ArtifactEnvelope`. `slug` matches
`^[a-z0-9][a-z0-9-]{1,62}$`; `status` is an entity-specific enum; `currency` is an ISO 4217 code
and the workspace's single currency (OQ-542); `archived_at`, `parent_id` and `description` are the
nullable fields.

> **A Factor's slug, noted 2026-10-03 (`RL-1383`).** The `slug` pattern above holds for
> every entity except a Factor, whose slug is `^[a-z0-9][a-z0-9_-]{1,62}$`: it may contain
> `_`, because it names the Factor's term wherever the term appears (`02` §4.1, ID-3).

---

## 5. Interfaces — cross-cutting conventions

Module specs define their own endpoints; all of them obey the following.

### 5.1 URL and method conventions

- Base path `/api/v1`. Breaking changes bump to `/api/v2`; additive changes do not.
- Collections are plural nouns: `/api/v1/datasets`, `/api/v1/models`.
- Sub-resources nest one level maximum: `/api/v1/datasets/{id}/versions/{version}`.
- Actions that are not CRUD are `POST` to a verb sub-path:
  `POST /api/v1/dataset-versions/{id}/validate`, `POST /api/v1/models/{id}/submit`.
- Long-running actions return `202 Accepted` with a `Job` body and a `Location` header
  pointing at `/api/v1/jobs/{job_id}`.

### 5.2 Pagination, filtering, sorting

Cursor pagination everywhere (stable under concurrent writes):

```text
GET /api/v1/models?limit=50&cursor=<opaque>&status=approved&sort=-created_at
→ 200 {"items": [...], "next_cursor": "<opaque>|null", "total_estimate": 1234}
```

### 5.3 Error model

A single RFC 9457 `application/problem+json` shape, with a stable machine `code`:

```json schema=ProblemDetail
{
  "type": "https://docs.gi-pricing.dev/errors/dataset-not-validated",
  "title": "Dataset version is not validated",
  "status": 409,
  "code": "DATASET_NOT_VALIDATED",
  "detail": "dataset:motor-gb@12 has status 'draft'; fitting requires 'validated'.",
  "instance": "/api/v1/models",
  "errors": [{"field": "dataset_version_id", "code": "INVALID_STATE", "message": "..."}],
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"
}
```

Codes are namespaced per module and enumerated in each spec's Interfaces section.
`trace_id` is the OpenTelemetry trace id — **32 lowercase hexadecimal characters**, the
W3C `trace-id` form — and appears in every log line for the request, every problem
response, and every Audit Event (`07` R4).

The format is part of the contract, not a rendering detail: the value's whole purpose is
to join a problem response to a span in a trace backend, and an id in any other shape
correlates with nothing. Earlier examples in `06` and `07` showed a ULID; that was a
defect, corrected 2026-08-14 when WK-658 implemented the propagation.

*(Clarified 2026-10-10, WK-1178, FD-1589 row 8 remedy (c), on the lead's entries "2026-10-10
15:37:31 BST — RULING: DP-M2 WITHDRAWN …", "2026-10-10 15:52:31 BST — RULINGS on PL 9955 / SL
9956 …" and "2026-10-10 16:07:46 BST — RULINGS on PL 9955 re-sized …".)* A
request-validation `422`'s `errors[].message` carries no submitted value (`03` NFR-499).
Authored validator messages are input-free — they name the field and the rule, never the
value — and are shown. Three kinds are shown: a refusal raised as `model-schema`'s
`InputFreeError`, whose every raise site is a literal, and which may name an identifier of
the submitted artifact's own structure only when that identifier matches the schema's
pattern; a fixed-text error type; and an error type given its own fixed authored text. Any
other message is
`The value is not valid (<TYPE>).` `errors[].code` and `errors[].field` are unchanged.
*(Clarified 2026-12-06, #1713.)* For a body key that no loaded model declares, `errors[].field` is the fixed
marker `<key>` and the key is not echoed anywhere in the response. A key that some model declares is named as
before. `errors[].code` is unchanged. A list index or an integer dictionary key is shown as that number.

**`INTERNAL_ERROR`.** *(Added 2026-10-22, WK-674 Slice 6, the maintainer's ruling in `to-lead.md`
entry "2026-10-22 19:52:20 BST" item 3, which amends the "owning platform spec" reading of its entry
"2026-10-22 17:34:47 BST"; the code has been raised by the request machinery since Phase 0, and `03`
§4.13 is the first spec text to name it.)* An unhandled exception, a server-side failure the caller cannot fix: status `500`, title "Internal
server error", `detail` the fixed text "The request failed unexpectedly. Quote the trace id when
reporting it.", and the request's `trace_id`. The response carries no exception text, because that
text can hold a connection URL or a row of data (`07` R3); the cause is read from the log record for
that `trace_id`, whose exception text is sanitised and whose frames are kept. It is a generic code,
raised by the shared request machinery for every module (`backend/src/app/errors.py`
`unexpected_problem`, rendered by `TraceMiddleware`), like `VALIDATION_FAILED` and `NOT_FOUND`: no
module's "Error codes owned by this module" block lists it. A module that can name a refusal raises
its own code and never relies on this one for a condition it can name.

**Error codes owned by this module:** `DECIMAL_OUT_OF_RANGE` (FR-21; *added 2026-11-05, WK-1178 SL-2056*).

### 5.4 Concurrency and idempotency

- Mutating requests on versioned entities require `If-Match: <etag>`; a mismatch yields
  `409 CONFLICT_STALE_WRITE`.
- All `POST` endpoints that create jobs or artifacts accept an `Idempotency-Key` header;
  a repeat returns the original result. *Amended 2026-08-23 (`07` OQ-647): the
  **24-hour window this line used to state is withdrawn** — it was never implemented, and
  the late duplicate a window forgives is exactly the one a key exists to catch. Keys are
  permanent, with one release: a Job that failed terminally frees its key so the work can
  be attempted again, while success and cancellation do not. `07` FR-414 is the
  authority, and FR-450 binds the API to this section as amended.*

### 5.5 pricing-core function conventions

`pricing-core` is the only place actuarial maths lives (FR-8). Its public API obeys:

- Pure functions or small immutable classes; no global state, no I/O, no logging side
  effects beyond an injected callback.
- Inputs and outputs are `model-schema` Pydantic models or Polars DataFrames — never
  loose dicts across a module boundary.
- Every function that can be stochastic takes `seed: int`.
- Signature style:

```python
def fit_glm(
    data: pl.DataFrame,
    spec: GlmSpec,
    *,
    seed: int = 0,
    progress: ProgressCallback | None = None,
) -> GlmFitResult: ...
```

### 5.6 Frontend view inventory (canonical names)

| View | Route | Owning spec |
|---|---|---|
| Dataset list / detail / version | `/data`, `/data/:slug`, `/data/:slug/v/:version` | 01 |
| Validation report | `/data/:slug/v/:version/validation` | 01 |
| Factor workbench (bandings, groupings) | `/factors/:datasetVersionId` | 02 |
| Model list / detail / diagnostics | `/models`, `/models/:slug?version=` | 02 |
| Custom objective library | `/objectives` | 02 |
| Custom metric library | `/metrics` | 02 |
| Peril structure library / detail | `/peril-structures`, `/peril-structures/:id` | 02 |
| Rating DAG designer | `/rating/:slug/v/:version/design` | 03 |
| Rate table editor | `/rating/:slug/v/:version/tables/:tableSlug` | 03 |
| Quote sandbox & trace viewer | `/rating/:slug/v/:version/sandbox` | 03 |
| Dislocation analysis | `/rating/:slug/v/:version/dislocation` | 03 |
| Optimisation studio | `/optimisation/:runId` | 04 |
| Monitoring dashboards | `/monitoring/:environment` | 05 |
| Approvals inbox | `/approvals` | 06 |
| Audit explorer | `/audit` | 06 |
| Jobs | `/jobs` | 07 |
| Admin (users, roles, environments) | `/admin/*` | 07 |

> *(Recorded 2026-08-27, closure-audit standard.)* The Route column is the canonical
> route. A module's §5.3 Route cell must agree with it: `00` §5.6 names the canonical
> views and their routes (FR-25), so it governs. A module's §5.3 may carry detail
> routes the inventory does not list, but a route §5.6 declares must appear in the owning
> module's §5.3. Two named views on one route are two §5.3 rows carrying the same route,
> not one missing row — a check must diff routes, never view names.

---

## 6. Workflows

The five cross-module journeys, each specified in `docs/workflows/`:

| Workflow | Journey | Primary modules |
|---|---|---|
| `WF-698-dataset-to-model.md` | Raw file → validated Dataset Version → fitted, diagnosed, approved Model | 01, 02, 06 |
| `WF-699-model-to-rating-version.md` | Approved Models → peril structure → rating DAG + rate tables → approved Rating Version | 02, 03, 06 |
| `WF-700-rate-change-impact.md` | Proposed rate change → dislocation + optimisation + GIPP evidence → decision | 03, 04, 06 |
| `WF-701-deploy-and-monitor.md` | Approved Rating Version → deploy to environment → live scoring → drift/AE monitoring → alert | 03, 05, 07 |
| `WF-702-custom-objective-lifecycle.md` | Define custom objective → validate/sandbox → approve → use in model → audit | 02, 06, 07 |

---

## 7. Module map & cross-module dependencies

### 7.1 Module codes (used in requirement IDs)

| Code | Spec | Owns |
|---|---|---|
| `OVR` | 00-overview | Vocabulary, cross-cutting conventions |
| `DATA` | 01-data-management | Datasets, versions, validation, reference data, profiling |
| `MODEL` | 02-modelling | Factors, bandings, groupings, models, custom objectives, diagnostics |
| `RATE` | 03-rating-engine | Rating algorithms, rate tables, rating versions, scoring, dislocation |
| `OPT` | 04-optimisation | Demand models, optimisation runs, GIPP checks |
| `MON` | 05-monitoring | Drift, PSI, A/E, dashboards, alerts |
| `GOV` | 06-governance | RBAC, approvals, audit, generated documentation |
| `PLAT` | 07-platform | Auth, jobs, storage, environments, deployment, observability |

### 7.2 Dependency matrix

Rows *consume from* columns.

| ↓ consumes / provides → | DATA | MODEL | RATE | OPT | MON | GOV | PLAT |
|---|---|---|---|---|---|---|---|
| **DATA** | — | — | — | — | — | approvals, audit | jobs, storage, auth |
| **MODEL** | Dataset Versions, Factors' source columns, profiles | — | — | — | — | approvals, audit | jobs, storage, auth |
| **RATE** | Reference Table Versions | Models, transparency artifacts | — | *(OPT writes in; not a dependency — see `03` §7.1)* | — | approvals, audit | jobs, storage, auth, environments |
| **OPT** | Dataset Versions (portfolio) | Demand Models | Rating Versions, batch scoring | — | — | approvals, audit | jobs, auth |
| **MON** | Reference distributions | Models (expected) | Deployments, scoring traces | Optimisation targets | — | audit | jobs, alerting |
| **GOV** | *(pushed in)* | *(pushed in)* | *(pushed in)* | *(pushed in)* | *(pushed in)* | — | auth, users |
| **PLAT** | — | — | — | — | — | audit sink, permission check (DEP-537) | — |

**Dependency rules:**

- **DEP-1** — No cycles. The order `PLAT → GOV → DATA → MODEL → RATE → OPT/MON` is the
  build order; a module never imports from a module to its right.
- **DEP-537** — **Two `GOV` interfaces are cross-cutting and sit outside that order: the
  audit sink and the permission check.** Every module may call them, `PLAT` included —
  platform-level actions such as key rotation and settings changes must be audited like any
  other, and audit writes share the caller's transaction (`06` R2). This is an interface
  dependency, not a data dependency: nothing reads governance tables. `GOV`'s *approval
  workflow* and its *artifact reads* still respect DEP-1 strictly.

  Without this carve-out DEP-1 is simply false, because a cross-cutting audit obligation
  cannot be expressed as a position in a linear chain. Stating it explicitly is what stops
  the rule being quietly ignored the first time it is inconvenient.
- **DEP-2** — Cross-module reads happen through the owning module's public service
  interface (or its `model-schema` contract), never by reaching into another module's
  tables.
- **DEP-3** — `pricing-core` depends on nothing in the backend. `model-schema` depends on
  nothing at all except Pydantic.

---

## 8. Tech dependencies

Cross-cutting stack usage. Module specs list their own; all of it aggregates into
`docs/skills-map.md`.

| Component | Used for (system level) |
|---|---|
| **Python 3.12+ / `uv` workspaces** | Monorepo package management for `packages/*`, `backend`, `pipelines` |
| **FastAPI + Pydantic v2** | The single API surface (FR-14); Pydantic models are the contract source of truth (FR-9) |
| **SQLAlchemy 2.x async + Alembic** | Metadata persistence, transactional audit writes (FR-7), migrations |
| **PostgreSQL 16** | Entities, JSONB artifact bodies, audit log, row-level constraints for state machines |
| **Celery + Redis** | Job execution and queueing (FR-13); Redis also caches live rating bundles |
| **Polars** | All in-memory dataframe work in `pricing-core` and workers |
| **DuckDB** | Ad-hoc aggregation over parquet dataset versions (profiling, one-ways, dislocation) |
| **Object storage (S3-compatible/MinIO)** | Content-addressed blob store (ID-4) |
| **glum / statsmodels** | GLM fitting and fallback diagnostics |
| **XGBoost / LightGBM / interpret (EBM)** | Gradient boosting with monotone constraints; transparent ML |
| **pandera** | Structural dataset schemas stored with each Dataset Version |
| **GoRules ZEN Engine** | Execution of rating DAGs as JSON decision models |
| **OpenTelemetry** | `trace_id` propagation across API → worker → pricing-core (§5.3) |
| **Vue 3 + Vite + TS + Pinia + Tailwind** | The SPA |
| **ECharts / TanStack Table / Vue Flow** | Diagnostics charts, rate-table grids, DAG designer |
| **openapi-typescript** | Generated API client types (FR-9) |
| **Ruff / mypy --strict / pytest / hypothesis / Vitest / Playwright** | Quality gates |

---

## 9. Non-functional requirements (system level)

| ID | Requirement |
|---|---|
| **NFR-454** | Real-time scoring: p99 < 50 ms server-side for a single quote against a live Rating Version, excluding network, at 200 rps sustained per replica. *(Clarified 2026-10-12, RL-1685, PL-1454 DP-3 (b): a replica is N worker processes (§2.3, **Replica**), not one process. One event loop cannot carry 200 rps of the evaluator alone: SL-1455 Task 0 measured `score_one` at a mean of 14.18 ms with one GBM call and 8.27 ms without, 2.8 and 1.7 s of evaluator time per second at 200 rps. Every reading states N; on the shared VM N = 4, a diagnostic reading only, and the reference N is fixed with G4's dedicated host.)* *(Clarified 2026-10-21, the maintainer's (by delegation) entry "2026-10-21 15:15:40 BST", a reading of RL-1685 DP-3 (b): the reference N is fixed at 4 on nfr-bench-1, G4's dedicated host. Of its 8 vCPU, 4 carry the workers, one per dedicated vCPU, and 4 carry the load generator, postgres, redis and minio; N = 8 would put the workers in competition with the client and the stores. N is printed in every output header.)* |
| **NFR-455** | Batch scoring throughput: ≥ 1 M risks/hour per worker for a typical motor rating structure (≈ 200 DAG steps). |
| **NFR-456** | GLM fitting: 5 M rows × 60 factors converges in < 10 min on a 16-core worker. GBM fitting: same data, 500 trees, < 20 min. |
| **NFR-457** | Interactive UI: p95 < 300 ms for metadata reads; any operation exceeding 2 s becomes a Job with progress. |
| **NFR-458** | Audit completeness: 100 % of governed state transitions produce an Audit Event; the audit log is append-only at the database privilege level. |
| **NFR-459** | Retention: artifacts and audit events retained ≥ 7 years (UK regulatory expectation); scoring traces sampled and retained ≥ 13 months. |
| **NFR-460** | Recoverability: RPO ≤ 15 min, RTO ≤ 4 h for the pricing metadata database; the blob store is versioned and replicated. |
| **NFR-461** | Security: all traffic TLS 1.3; secrets from environment/secret manager only; no credentials in artifacts; dependency and container scanning in CI. |
| **NFR-462** | Portability: the full stack runs locally via `docker compose up` with no cloud dependency, using MinIO for object storage. |
| **NFR-463** | Accessibility: the SPA meets WCAG 2.2 AA; all charts have an accessible tabular equivalent. **Amended 2026-09-30 (`OQ-550`, `RL-1307`): the equivalent reads its cells from the chart's own rows.** `ChartFigure` takes the caller's row objects and one descriptor per column, `{ key, label, value: (row) => cell }`, so each value comes from its own column's accessor and a table cell cannot be placed under a heading it does not belong to. `vue-tsc` checks each accessor against the row type. WK-675 Slice 1 migrates every existing call site. |
| **NFR-464** | Licensing: every runtime dependency must be OSI-approved and compatible with the project licence; copyleft-incompatible or source-available-only dependencies are rejected (see `open-questions.md` OQ-541 for the licence choice). |

---

## 10. Open questions

The rows below are the live record of this spec's open questions; `docs/open-questions.md` is frozen history as of ADR-2136 and is not updated.

| ID | Question |
|---|---|
| **OQ-540** | ~~Is the workspace the tenancy boundary, or do we also need per-workspace physical isolation for hosted use?~~ **DECIDED 2026-08-15: neither — the tenancy boundary is the deployment.** One tenant, one deployment; schema-per-tenant rejected rather than deferred; `workspace_id` stays as an organisational scope. [ADR-710](../adrs/ADR-00710-tenant-isolation-is-a-deployment-boundary.md), FR-16/17. |
| **OQ-541** | ~~Project licence: Apache-2.0 (permissive, adoption) vs AGPL-3.0 (protects against closed SaaS forks).~~ **DECIDED 2026-08-14: Apache-2.0.** AGPL was rejected because it blocks the insurers embedding `pricing-core` that the project exists for, and NFR-464's dependency check now has a concrete target: every runtime dependency must be Apache-2.0 compatible. |
| ~~**OQ-542**~~ ✔ | ~~Do we support multiple currencies in one workspace in Phase 2, or defer multi-currency to Phase 4? |~~ **Decided 2026-08-14: deferred to Phase 4; one currency per workspace, recorded on every artifact envelope now (FR-10, §4.3).**
| **OQ-543** | ~~How are the five workflow journeys (`workflows/WF-698…05`) evidenced?~~ **DECIDED 2026-08-15: a mechanical citation audit now, one end-to-end test per journey as its last module lands, and never a marker on an existing test.** Specified as FR-19. Raised by plan review 2, 2026-08-15, when the "workflow coverage" figure turned out to measure whether a journey *mentions* a requirement id. |
| ~~**OQ-544**~~ ✔ | ~~Should `01` FR-61's one-way row rename `severity_minor` and `burning_cost_minor`? They are means, and therefore floats, while `_minor` is reserved for integer minor units (FR-10).~~ **DECIDED 2026-08-17: rename to `mean_severity` and `mean_burning_cost`, in the slice that next changes the profile contract — not as a change of its own, and not never.** Specified as `01` FR-64, which carries the trigger and the owner. ~~Until then the two names are excluded by name from the money scan, and the exclusion may not grow: a money-discipline allow-list is exactly the kind of exception nobody revisits.~~ **Corrected 2026-08-24: delivered 2026-08-18.** The exclusion was deleted rather than grown, and post-rename `mean_severity` carries no `_minor` for the money scan to exclude, so the condition above was discharged rather than breached. See **OQ-539** for the names in `pricing-core`'s `validate.py` that the rename never reached. Raised 2026-08-15 by generating the `banding` and `grouping` schemas, which embed the row. |
| ~~**OQ-545**~~ ✔ | ~~Is `pricing-core` published to PyPI as a standalone library from Phase 1, which would constrain its API stability earlier than otherwise needed? |~~ **Decided 2026-08-14: editable install in Phase 1, publish as `0.x` from Phase 2 with a no-stability notice.**
| ~~**OQ-546**~~ ✔ | ~~Where does the notebook escape hatch live — an embedded JupyterLab in the platform, or a documented client library only? |~~ **Decided 2026-08-14: client library in Phase 1; embedded notebooks revisited in Phase 4 (§1.2).**
| ~~**OQ-547**~~ ✔ | ~~`DecimalStr` silently accepts a `float`: `OneWayRow(exposure_years=0.1+0.2)` yields `Decimal('0.30000000000000004')`, binary error preserved inside a field FR-10 calls exact. Should it refuse floats outright?~~ **DECIDED 2026-08-19: yes — refuse at validation, and put the rule on the type rather than on the field.** Specified as FR-21 and delivered the same day. The audit the decision turned on found **no caller passing a float**: the one path that computes exposure in float already quantised at the boundary (`_stored_exposure`), so the change cost nothing to adopt and the hole was open only to callers not yet written. `LevelCount.exposure_years`'s hand-written validator is deleted, not duplicated — 11 fields across 6 modules now get the guarantee one field had — the question said 26 across 7, which counted every line mentioning `DecimalStr` rather than every field using it. Raised 2026-08-19 (WK-661). |
| ~~**OQ-548**~~ ✔ | ~~Nothing cross-checks a spec's declared error codes (each module's §5.1 table) against `backend/src/app/errors.py`, the registry that makes a code raisable — verified on the FR-137 branch that `02` §5.1's `MODEL_APPROXIMATION_INVALID` is registered while no test, script or audit compares the two lists at all; `audit-docs.py`'s error-code check only tests exclusivity between spec documents. The gap is structural and applies to every module. Should a check exist, and where — a standalone script, folded into `audit-docs.py`'s existing error-code pass, or a parametrised test in `backend/tests/test_errors.py`?~~ **DECIDED 2026-08-21: fold the comparison into `audit-docs.py`'s existing error-code pass — FR-22**, owner the maintainer, before Phase 1a's exit demo. Raised 2026-08-19 (WK-661, the GLM-approximation-as-a-Model slice). |
| ~~**OQ-549**~~ ✔ | ~~What is a Contents cell in each module spec's §5.3 Frontend views table — an enumeration of what the view must show, or a prose summary of its character — and how does a cell declare which kind it is? Raised 2026-08-24 (WK-664): a filed slice map read `02` §5.3's Diagnostics cell as an enumeration and derived from it a chart count that then bound a slice. The cell was wrong in both directions — it still named double-lift a week after FR-171 struck it, and it named none of the further fields `GbmDiagnostics` and `GlmDiagnostics` carry in the generated contract. Cells in the same table do three different things: the Model detail and Diagnostics rows are category-noun summaries, the Objective certificate row enumerates all four `CheckStatus` values with a presentation rule, and the Peril structure library row enumerates its *negative* space. Nothing distinguishes them. Mirrored in `docs/open-questions.md`.~~ **DECIDED 2026-08-24: a §5.3 Contents cell is prose and binds nothing, with a declared-exhaustive and a declared-prose affordance — FR-24.** In force now, with a **per-cell** carve-out rather than a suspensive one: it binds every cell except the seven carrying an obligation held in no requirement and no contract, each of which stays binding until discharged, because ruling them non-binding retroactively would repeal all seven with no record. *(Clarified 2026-08-24: the original wording read as suspensive — that the whole rule was inert until all seven discharged — which is not what was decided and would have made both slices below unplannable.)* *Consequences:* `W6b-1b` becomes plannable on the rule; `W6b-9` additionally waits on `02` §5.3 Diagnostics being declared prose, which is discharged in this change; `W6b-1a` was never affected. |
| ~~**OQ-539**~~ ✔ | ~~What governs a monetary value carried inside a `dict[str, Any]` that the generated contract publishes as an unconstrained object, and how far does FR-10's guarantee reach? `RuleResult.measured` and `RuleResult.threshold` reach the published validation report with `additionalProperties` true, so the purpose-built type check (`test_generated_and_authored_agree_on_scalar_types`, which *does* compare `validation-report`) cannot see them — it compares only paths present on both sides — the money scan walks property names, so dict keys are unreachable, and `audit-docs.py` check 12 reads only markdown and schemas. FR-10's positive rule is scoped to the rating path and rate tables and permits floats in diagnostics, so nothing is textually breached; yet `OneWayRow`, itself a diagnostic, types its amount strictly. Options: type the payload; extend the scan to dict keys; or write the boundary down only. Recommendation: type the payload, and amend FR-10's scope alongside it.~~ **DECIDED 2026-08-24 — option (c), write the boundary down: FR-10 now states it.** The carve-out reaches statistics, not amounts, and the test is **what a quantity denominates, not how it was computed**; money stays integer minor units or `Decimal` *wherever it appears*, including inside an untyped `dict[str, Any]`, which is what closes this row's actual gap — a boundary scoped to *declared* fields would have left the untyped payload exactly where it was. *Consequences:* option (a), typing the payload, becomes the mechanism that lets the existing checks see the value rather than the thing that creates the obligation, and is now specified rather than guessed at; it is **not** wholly mechanical, because `threshold_minor`'s quantile branch needs a rounding direction that moves the check's own verdict. ~~`audit-docs.py` check 12's appeal to FR-10 for a `_minor` naming rule FR-10 does not state is **not** fixed here and must not be read as fixed~~ — FR-23 records it. *(Second half struck 2026-08-24.)* *Not fixed here* was true of this change; **must not be read as fixed** was already false when written. `d2a4773` (#181) had repaired the citation and is an ancestor of `e527984`, the commit that wrote the warning. Standing rather than scoped, it invites exactly the edit FR-23 exists to prevent — re-opening a closed repair, or correcting the citation a second time in the wrong direction. It is correct at `scripts/audit-docs.py:547-550` and the failure message emits `(FR-23)` at `:556`. Found by `w6b-auditor` while verifying an exoneration it was itself the beneficiary of. **This decision releases work explicitly deferred onto it.** `d2a4773` recorded three `..._minor` names published on floats by `_large_loss` and `_severity_range` (`packages/pricing-core/src/pricing_core/data/validate.py`) and scheduled their correction *with this row* rather than inline, because they are rendered verbatim as user-visible labels by `RuleResultRow.vue`. The boundary above settles all three, and **it settles them in two opposite directions** — so a sweep treating them as one population corrects two of them wrongly. `mean_severity_minor` (`:1077`) denominates a statistic, already settled as one by OQ-544 on 2026-08-17: the float is correct and **the name is the defect**, so it is renamed and its type left alone. `threshold_minor` and `largest_minor` (`:971,978,982`) denominate money — a claim-amount cut and a largest claim amount — so **the name is correct and the type is the defect**, and renaming them would destroy the marker while leaving the float. The fix inverts between the two groups, and the `..._minor` suffix cannot tell them apart because it is the thing under test in one group and the evidence in the other. *(Population corrected 2026-08-24 — it was under-wide by two.)* **The enumeration above is three names; the population is five.** `min_severity_minor` and `max_severity_minor` (`:1072-1073`, echoed at `:1078`) belong in the rename group, and **FR-23 says so twelve rows above this one** — it cites `:1072`–`:1073` alongside `:1077` and `:1078` as `validate.py` publishing the suffix *"on a mean severity, a ratio"*. This row and its own requirement therefore disagreed while sitting in the same document. The corollary landed in `da7ba2c` settles it independently: both **bound `severity`**, the mean severity at `:1073`, and a bound takes its kind from the quantity it bounds — so they are a statistic's bounds, their float is **permitted rather than a defect**, and the suffix is the defect. Sorted by dimension rather than by whether name and type happen to agree — **rename and keep the float** (bounds on, or measures of, a statistic): `min_severity_minor`, `max_severity_minor`, `mean_severity_minor`; **retype to integer and keep the name** (amounts): `threshold_minor`, `largest_minor`. Every field bounding or measuring mean severity now moves together, where the earlier split separated a measure from the two bounds that constrain it. **Why it was missed is the same trap from the opposite side**: at `:1072-1073` the name and the type agreed with *each other* — a `_minor` suffix on a value the rule catalogue writes as an integer — and agreement between name and type reads as conformance, when the question is whether either matches the **quantity**. Retracted by `w6b-decision-maker`, which had filed the original disposition. **One further surface is a name to neither rule and so is governed by neither**: `detail=f"mean severity is {severity:,.0f} minor units"` (`:1079`) asserts minor units on the same statistic in a user-visible string. FR-23 reserves *names* and check 12 matches names in markdown and schema files, so nothing reaches it — renaming the three fields and leaving this string still ships a payload telling a reader that mean severity is in minor units. *Renamed 2026-08-26 (W6b-15): `min_severity_minor`, `max_severity_minor` and `mean_severity_minor` become `min_severity`, `max_severity` and `mean_severity`. `threshold_minor` and `largest_minor` keep their names. Their float-to-int correction stays released and unscheduled. The names cited above are the pre-rename names, kept as the record.* |
| ~~**OQ-538**~~ ✔ | ~~Burning cost — claim amount divided by exposure — is classified **two opposite ways in the same repository**, and FR-10's boundary (OQ-539, decided above) forbids both standings at once. `Reconciliation.observed_burning_cost_minor` and `ReconciledPeril.modelled_burning_cost_minor` (`packages/model-schema/src/model_schema/perils.py:290,306-307`) are strict `MoneyMinor` integers carrying the `..._minor` suffix; `OneWayRow.mean_burning_cost` (`packages/model-schema/src/model_schema/profiles.py:162`) is `float \| None` with no suffix, and that class's own docstring (`:145-148`) states the rule as *"they are statistics, not amounts"*. Same quantity, same arithmetic shape, opposite verdicts. FR-10 now tests **what a quantity denominates**, and what these denominate is identical, so the divergence is no longer expressible.~~ **DECIDED 2026-08-25 (WK-664 decision maker): (b) — burning cost is a statistic, the integer kept; the `..._minor` suffix is the defect FR-23 governs and the rename is released work.** Money per exposure-year is a rate: the computing code states *"an exposure-weighted mean, not a portfolio total"*, and OQ-544's decided basis (a mean per unit is a statistic, FR-64) reaches the reconciliation figures by precedent — the full record is in open-questions.md. *Recommendation: (b), burning cost is a statistic, with the integer kept — the `..._minor` suffix is the defect FR-23 governs, not the type FR-10 only permits. Open; filed by the change that made it visible rather than decided inside it.* **Two objections this row has already drawn, answered here so they are not re-run.** *That they are different quantities — a per-level mean against a part-level total.* The perils figure is not a total: `perils.py:192` computes `_to_minor(float(np.sum(observed)) / exposure_total)`, a weighted mean per exposure-year across the part, and `Reconciliation.ratio` (`:337-338`) divides modelled by observed so the exposure denominators cancel — which is a thing that works because both sides are rates. The two therefore differ in **grouping**, part against level, not in kind. *That `OneWayRow`'s float is deliberate rather than an oversight.* It is, and the row does not claim otherwise: the docstring states the reason and cites FR-64 for it, which is why option (a) is the expensive one. A stated reason on one side of a divergence settles that side, not the divergence. **The naming half is FR-23's territory and the typing half FR-10's**; this row is filed against the pair because the recommendation splits between them. **One side of this has a decision of record, found after filing.** OQ-544 — maintainer-accepted 2026-08-17 and specified as `01` FR-64 — decided that `01` FR-61's one-way row renames `severity_minor` and `burning_cost_minor`, *"which are **means** and therefore floats"*, to `mean_severity` and `mean_burning_cost`. So the `profiles.py` side is not an unresolved standing but a decided one, and its basis — a mean per unit is a statistic — reaches `perils.py`'s figures too, since `:192` and `:217` both divide by `exposure_total`. That makes **`perils.py` the divergent side**, and narrows this row from *which of the two changes* to *whether an aggregate reconciliation figure is exempt from the basis OQ-544 already decided on*. Recommendation (b) is unchanged and now rests on a precedent rather than only an argument. Raised by `w6b-planner` as evidence rather than as a verdict, after it had been wrong twice on this row. *Renamed 2026-08-26 (W6b-15): `observed_burning_cost_minor` and `modelled_burning_cost_minor` become `observed_burning_cost` and `modelled_burning_cost`, types unchanged. The names cited above are the pre-rename names, kept as the record.* |
| ~~**OQ-550**~~ ✔ | ~~Should `ChartFigure` relate a row's values to its column headers by **name** rather than by position?~~ **DECIDED 2026-09-30: (c), column descriptors `{ key, label, value }` over the caller's own rows, by `RL-1307`.** `columns` and `rows` are independent props and their correspondence is a docstring, so a hand-transcribed call site can publish a value under the wrong heading — a table saying something different from the chart beside it, which is what NFR-463 exists to prevent. W6b-9 shipped the two checks that catch the arity error at runtime and the alignment error under test; keyed rows or a column descriptor would make the error unrepresentable instead. **Deferred** with an owner (CLAUDE.md §13) 2026-08-25 to the next slice that adds a chart, because the cost of the positional shape is per-call-site and grows with each one. **DECIDED 2026-08-26: deferral confirmed — (b) or (c) at the next slice that adds a ChartFigure caller; the 2026-08-25 record stands** **RE-OPENED 2026-09-28 as a WK-675 entry decision, due at WK-675's map plan:** its trigger fired. `#257` added a `ChartFigure` caller, and there are 13 call sites at `df8e5811` (`RL-1184` E10). **Decided 2026-09-30** (`RL-1307`; NFR-463's dated clause). Status: **decided**. |
| ~~**OQ-551**~~ | ~~Where does a view get the~~ **workspace currency** it formats minor-unit amounts with? `ProfileView.vue` and `VersionDetailView.vue` both declare `currency?: string` and resolve `props.currency ?? "GBP"`, but both are mounted only by `router/index.ts` with `props: true`, which supplies route *params* — `slug` and `version` — so nothing ever passes `currency` and the fallback is the only path. `formatMinor(row.claim_amount_minor, currency)` therefore prints `£` over a euro-denominated dataset. It is invisible because the hardcoded `"GBP"` matches `Dataset.currency`'s own `@default GBP` in the generated contract: every dataset that has not changed it renders correctly, and the one that has renders wrongly with no warning (FR-10). The value exists on `Dataset` and not on `DatasetVersion`, which is what these views fetch, so the fix is either a threaded prop, a second `getDataset(slug)` call, or a per-dataset store — no option is free. Raised 2026-08-25 (W6b-9), which made `OneWayChart`'s new `currency` prop **required** so the retrofit could not propagate the default further, but did not fix the views. *(Amended 2026-08-25: a third view — the factor workbench — has **no route** to the currency, not merely an unthreaded prop: it holds a dataset *version* id, `DatasetVersion` carries no currency, and `/datasets/{dataset_id}` is PATCH-only. So option (b), fetching by slug, does not reach it, and a route-level fix — a `currency` on `DatasetVersion`, or a GET by id — enters the option set. `W6b-5b` omits the incurred column rather than guess.)* **Open**, owned by the maintainer as a money-correctness decision; options, trade-offs and a recommendation are in `docs/open-questions.md`. **DECIDED 2026-08-26: (b) — views read the dataset's currency via getDataset(slug); the ?? "GBP" fallbacks are deleted** |
| ~~**OQ-552**~~ | ~~How does the SPA render a~~ **principal it did not authenticate as**? W6b-3 added `01` §5.3's owner column and could only render `owner_id` itself — a bare uuid. FR-82 says the column displays `owner_id` and justifies the field on the ground that `06`'s RBAC and approval trails "need a named subject"; a uuid does not name a subject, so the column satisfies the requirement's sentence while defeating the one that motivates it. Nothing can close the gap: there is no `/api/v1/users` and no principal-lookup route in the published contract, and `/api/v1/me` answers for the caller alone. Nor is there a convention — no `me.ts`, `frontend/src/stores/` still empty, and before W6b-3 no view rendered a principal id anywhere, making this the SPA's **first identity rendering**. `CLAUDE.md` §0 therefore makes it a spec change rather than code invented at a call site, which is why W6b-3 filed it instead of picking. The same gap reaches every audit-trail, approval and retention surface `06` specifies. Options are an owner display on `Dataset`, a principal-lookup route, a batch resolve endpoint, or leaving the uuid; the recommendation is the batch endpoint, because every place this appears is a list of rows each naming a principal. **Open**, owned by the maintainer as a decision with `06`'s RBAC scope as an input; options, trade-offs and reasoning are in `docs/open-questions.md`. **DECIDED 2026-08-26: (c), with (a) as the near-term step — a principal-resolution route, and FR-82's display amended to the resolved name** |
| ~~**OQ-553**~~ | ~~`artifact-envelope` types `updated_at` non-null in the hand-authored contract and nullable-with-`default: null` in the generated one, while the `required` lists agree — a type disagreement on a field~~ **no artifact emits**. §4.3 sides with the authored form by its own convention (`archived_at`, `parent_id` and `description` carry `\|null`; `updated_at` does not). Neither side is the tested one: `ArtifactEnvelope` has no producer, the authored schema is `allOf`-composed by twelve artifact schemas, and the only two backend tables carrying an `updated_at` are not artifacts and do not compose the envelope. Held pinned in `UNRESOLVED_TYPE_DISAGREEMENTS` until the first envelope producer settles it. Raised 2026-08-25 (WK-664). **Open** — options, trade-offs and a recommendation (hold the path pinned; delete the pin at the first envelope producer) are in `docs/open-questions.md`. **DECIDED 2026-08-26: (c) pinned — the artifact-envelope updated_at disagreement stays unresolved until the first artifact that persists an envelope** **RESOLVED 2026-08-26 (W6b-19): the condition fired — `DatasetVersion` is the first artifact that persists an envelope — and option (a) was applied: `updated_at` is non-null on both sides; the pin was released, deleted not relaxed.** |
| **OQ-554** | ~~Nothing checks that an `FR-` id cited by a workflow step contains what the step claims (checks 14 and 21 score mentions and declarations, never content).~~ Raised 2026-08-27 (RFC-778 item (f)). **DECIDED 2026-09-28 by delegation — option (b): a review step at each close** (FR-1188; `RL-1184` E9). Mirrored in `docs/open-questions.md`. Status: **decided**. |
| **OQ-555** | ~~`audit-docs.py` check 32's citation-resolution branch will fail the id standard's own specimen ids (the three spellings of one plan id in RFC-937 §1.1 rule 3) as unresolvable citations once `docs/INDEX.md` exists; RL-1044 §1.2's resolve-first rule fixes the sibling padding branch and cannot fix this one. Raised 2026-09-03 out of RL-1044 §1.7.~~ **DECIDED 2026-09-03 — option (a): RFC-937 §1.1 rule 3 and its lift at `docs/process/document-ids.md` write their specimens as placeholders (`PL-<nnnnn>-<slug>.md`, `PL-<n>`, `PL-0<n>`, `PL-<zeros><n>`), so no specimen can resolve through `docs/INDEX.md`** (RL-1046 D6). Mirrored in `docs/open-questions.md`. Status: **decided**. |
| **OQ-1146** | ~~Where does the standing CI `doc-id.py migrate --verify` read the residue-ceiling record (`_docid.W37_11_RECORD_PATH`) from, now that the migration has landed? `--ref` is pinned to `core.json`'s `meta.verified_against_tree` and the record is loaded from that archive, so a record edit on `main` is invisible to CI (F109). Raised 2026-09-27 by the decision-maker, discharging `CR-1064:545`.~~ **DECIDED 2026-09-27 — option (c): a second archived ref for the record only (`--record-ref`), defaulting to `--ref`, with CI passing the commit under test; a record missing at that ref is a refusal, not an empty record** (`RL-1145` DP-2). Mirrored in `docs/open-questions.md`. Status: **decided**. |
| **OQ-1910** | **DECIDED 2026-11-14: option (b)** (#1519's decision comment, https://github.com/yes-404/gi-pricing-plan/issues/1519#issuecomment-6881062595, "Decided by the maintainer, 2026-11-14: option (b)"; marked by #1506 slice 1). The shared provenance object is a read-side `Provenance` class in `model-schema`, composed by the API from the artifact's identity and its producing-Job id, and never persisted. Options (a) and (c) are not taken. The resolution is FR-2159 in §3, which re-widens FR-6 to the object; the decision record is [ADR-2160](../adrs/ADR-02160-the-1506-works-decided-items-the-provenance-object-and-finer-level-diagnostics.md). `docs/open-questions.md` is frozen (ADR-2136) and is not edited, so its OQ-1910 entry still reads open; this row is the record. **Original text follows**, with its two status words struck: ~~**OPEN**~~ — **What is the shared `provenance` object that a provenance display reads, and which artifacts carry it?** Raised 2026-10-25 (working id 8222, reserved by the lead; P3) by the decision-maker, on the maintainer's entry "2026-10-25 11:32:17 GMT — Maintainer: §14 note r5 — the six owed rulings, decided now (dated lines for the review's rows)" (`to-lead.md`), line 3 (§14 review item E5): "Spec change first (§0): the shared `provenance` object is a P3 **OQ** (decision-maker), not an FR yet." FR-6 (`00` §3) states a `provenance` reference `{entity_type, entity_id, version, produced_by_job_id}`. Its dated amendment of 2026-10-22 (PL-1856 slice C, FD-1723) narrows it to the per-artifact producing-Job id, `job_id: UUID \| None`, on ten governed shapes, and says that the shared object is not built, that `DatasetVersion`, `Model`, `CustomObjective`, `RateTable`, `RateTableVersion` and `RatingVersion` carry no `job_id`, and that "a later wish to bring them in is a new FR or an OQ, not this clause". At `ff976406`, no `.vue` file under `frontend/src` reads `job_id` (`git grep -n -E "job_id\|jobId\|produced_by" -- 'frontend/src/**/*.vue'` prints nothing), and `model-schema` defines no provenance class. The display is the P3 Work row that the same line opens, *"Provenance and diagnostics views: the per-artifact `produced_by_job_id` display (narrowed FR-6) and the finer-level diagnostics view on the stored grouping chain (FR-109)"*. FR-109's view rides that row (E7.1) and is not this question: it reads `Grouping.parent_grouping_id`, not provenance, and gets its own `02` §5.3 view row. Options: (a) **No shared object:** each view reads the artifact's own `job_id` beside the identity it already shows. Nothing changes in `model-schema`, but each view writes its own provenance block, and the six shapes without `job_id` show nothing. (b) **A read-side `Provenance` object in `model-schema`**, composed by the API from the artifact's identity and its `job_id`, and never persisted. Every view gets one shape (`CLAUDE.md` §2: a shape is defined once), and no persisted shape or stored hash changes. The six shapes carry `produced_by_job_id: null` until they are brought in. (c) **A persisted `provenance` field on every governed artifact**, the six included. This is FR-6 as first written. It changes persisted shapes and their write paths, needs a migration, and can move the stored hash of any artifact that hashes the field. Recommendation: (b), as the P3 Work's first spec slice: one shape for every display and no persisted change. An artifact among the six whose producing Job must be recorded is brought in by its own FR, one artifact at a time (option (c) per artifact). The decision appends the FR that re-widens FR-6 to the object. Decided before that Work's map plan. Mirrored in `docs/open-questions.md`. Status: ~~**open**~~ (owner WK-1914, the P3 Work row opened by the maintainer's 2026-10-25 11:32:17 GMT line 3 (E5); re-pointed 2026-10-25 by the lead, on the maintainer's entry "2026-10-25 11:47:56 GMT"). |
| ~~**OQ-1960**~~ ✔ | ~~**OPEN**~~ — **Should the frontend gain `axe-core` and Playwright (two new dev dependencies in `frontend/package.json`) so that NFR-463 is checked in a browser and not only by a static read?** Raised 2026-10-26 (working id 8273; owner WK-675) by the accessibility-tester's static report at tree 7ed5c398 (17 FAIL: 0 critical, 1 serious, 4 moderate, 12 low; appended to LG-1673), on to-lead "2026-10-26 15:37:48 GMT". A static read cannot verify rendered contrast, focus order or screen-reader announcements; FD-1959 carries that as a limb. Options: (i) Add `axe-core` and Playwright to `frontend/package.json` for a browser accessibility pass. (ii) Keep the static read and add a manual screen-reader checklist run at each phase exit. (iii) Do neither and accept the static-only limit. Recommendation: **(i)**, decided at the P2 close. If yes, `docs/skills-map.md` changes in the same PR (a tech dependency, `CLAUDE.md` §10). Mirrored in `docs/open-questions.md`. Status: ~~**open**~~ (owner WK-675). Cross-reference (RL-1973, 2026-10-29): FD-1959 closes at the merge of SL-1971 on its static limbs; this question now holds FD-1959's browser-verification limb alone, and the P2-close decision here is where it is decided (R10-DP4 (c)); the ten lows FD-1959 carried are FD-1974 (owner WK-675, due Thu 12 Nov 2026). **DECIDED 2026-11-15, confirmed 2026-12-04 (#1553): option (i). The frontend gains `axe-core` and Playwright as dev dependencies, with the frontend Work that first needs them, so NFR-463 is checked in a browser; `docs/skills-map.md` changes in the same pull request. Not yet enacted.** |
| **OQ-2062** | ~~Does FR-7's "state transition" include the event that brings a governed Artifact into existence?~~ **DECIDED 2026-11-05: yes**, for each Governed Artifact type of `00` §4 and for the entry into the Approval Request, Deployment Request and Job lifecycles; the other creation and recording sites stay in the census and are not asserted. Decided by the maintainer's entry "2026-11-05 16:39:14 GMT" (DP-4 (a)) in PL-2059; the resolution is the dated clause at `00` FR-7. |
