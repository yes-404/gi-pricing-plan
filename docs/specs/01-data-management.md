# 01 — Data Management

**Status:** draft · **Phase:** 0 (specification) · **Module code:** `DATA`
**Prerequisites:** [`00-overview.md`](00-overview.md) — read §2 (glossary) and §4 (entity map) first.

---

## 1. Purpose & scope

### 1.1 In scope

This module owns everything between "an actuary has a file or a database connection" and
"a Dataset Version is `validated` and safe to fit a model on":

1. **Ingestion** — registering sources, loading policy/claims/exposure data into an
   immutable Dataset Version stored as parquet.
2. **Schema inference and declaration** — deriving a candidate pandera schema, letting the
   user correct it, freezing it with the version.
3. **Preparation** — the deterministic, declarative transformations applied on the way in:
   type coercion, date parsing, currency normalisation, policy–claim joining, exposure
   derivation, deduplication.
4. **Validation** — the four-layer gate (structural, referential, actuarial sanity,
   distributional) that decides whether a Dataset Version may be modelled on.
5. **Profiling** — descriptive statistics and one-way summaries used everywhere
   downstream.
6. **Reference data** — effective-dated lookup tables (postcode→area, vehicle group,
   occupation) used by validation and by the rating engine.
7. **Dataset lineage** — derived datasets (samples, splits, filtered cohorts) that record
   what they came from and how.

### 1.2 Out of scope

| Not here | Where instead |
|---|---|
| Factors, bandings, groupings | `02-modelling.md` — they are *modelling* transformations of a validated dataset, deliberately not baked into the dataset |
| Feature engineering that encodes modelling judgement | `02-modelling.md` |
| Rate tables and reference data *lookups at scoring time* | `03-rating-engine.md` (it consumes our Reference Table Versions) |
| Data warehousing, ETL from source systems of record | External; we ingest from files, object storage, or a read-only SQL connection |
| PII storage, customer identity resolution | Out of platform (FR-12) |
| **IBNR and claims-development adjustment** | **Out of platform.** The user supplies developed data; the platform consumes it as given and warns where experience is immature (`VR-ACT-14`). Development is an actuarial exercise with its own methods, judgement and review, and a pricing platform that half-performed it would produce developed amounts nobody had signed off (OQ-560, decided 2026-08-14) |

### 1.3 The single most important rule

> **A Model may only be fitted on a Dataset Version whose status is `validated`.**
> There is no override, no "force fit", and no admin bypass. If an actuary believes a
> failing rule is wrong, the rule is changed (and that change is reviewed and audited) —
> the gate is not skipped.

---

## 2. Concepts & glossary

Terms defined in `00-overview.md` §2.1 (Dataset, Dataset Version, Record grain, Exposure,
Reference Table, Validation Rule, Validation Report, Acknowledgement, Profile, PSI) are
used here unchanged. Additional terms owned by this module:

| Term | Definition |
|---|---|
| **Source** | A registered origin of data: `upload` (file), `object_store` (S3 prefix), `sql` (read-only connection + query), `pipeline` (a scheduled ingestion run, `07` FR-413). Holds connection config and credentials by reference, never inline. |
| **Ingestion Run** | One execution of a Source into a new Dataset Version. A Job (FR-13). Records row counts in/out, rejected rows, and the exact preparation recipe applied. |
| **Preparation Recipe** | The declarative, ordered list of preparation steps applied during ingestion. Stored with the Dataset Version; re-running it on the same source bytes reproduces the same version (FR-11). |
| **Dataset Table** | One parquet table within a Dataset Version, with a `record_grain` and a pandera schema. A Dataset Version typically has `policy_exposure` and `claim` tables, sometimes more. |
| **Validation Rule Set** | The named, versioned collection of Validation Rules bound to a Dataset. Changing it creates a new Rule Set version and invalidates nothing retrospectively — old reports keep the rule set version they ran under. |
| **Rule Outcome** | Per-rule result: `pass` · `warn` · `fail` · `error` (the rule itself blew up) · `skipped` (a dependency was unavailable). |
| **Offending Sample** | Up to N (default 100) primary keys of rows that triggered a non-pass outcome, persisted with the report so an actuary can go look. |
| **Reference Dataset Version** | The Dataset Version a distributional rule compares against — usually the prior period's data. Pinned explicitly on the Rule Set, never inferred as "the previous one". |
| **Derived Dataset Version** | A Dataset Version produced from another by a recorded operation (`sample`, `split`, `filter`, `union`), carrying `parent_id` and the operation's parameters. |
| **Data Dictionary** | Per-column metadata for a Dataset: business description, unit, source system, PII classification, allowed values. Lives on the Dataset (not the version) and is inherited, so descriptions are not retyped per version. |

---

## 3. Functional requirements

### 3.1 Sources & ingestion

| ID | Requirement |
|---|---|
| **FR-26** | An Analyst can register a **Source** of type `upload`, `object_store`, `sql`, or `pipeline`. Credentials are stored as a reference to a platform secret (`07-platform.md`), never in the Source record, and are never returned by any API. |
| **FR-27** | An Ingestion Run creates exactly one new Dataset Version at `version = max(existing) + 1`, status `draft`. Ingestion never mutates an existing version. If a run fails, the partially written version is marked `failed` and its blobs garbage-collected; the version number is consumed, not reused (ID-2). |
| **FR-28** | The platform accepts CSV, TSV, parquet, and Excel (`.xlsx`, first sheet or a named sheet) for `upload`/`object_store` sources, and any query result for `sql`. Compressed variants (`.gz`, `.zst`) are transparently handled. *(Amended 2026-12-06, #2035: an Excel upload is bounded by FR-2188.)* |
| **FR-2188** | *(Appended 2026-12-06, #2035.)* **The expanded size and the entry count of a workbook upload are bounded before a reader opens it.** An `.xlsx` is a zip archive, and the sizes its headers state are written by the sender. Every route and job that reads one (the datasets preview `POST /api/v1/sources/{id}/preview`, the ingestion job `dataset.ingest`, and the rate-table import `POST /api/v1/rate-tables/{slug}@{version}/import`, `03` FR-235) first re-writes the archive with the standard library into a temporary file, entry by entry, in pieces of 1 MiB, and the reader reads only that file, never the received bytes. While it writes, it counts the bytes the entries expand to as one total over all entries. It refuses: (a) a total over the limit, with `413` and `REJECT_RATE_EXCEEDED` (a total of exactly the limit is accepted): the limit is one typed setting, at most 2 048 MiB (the decompressed-size cap of `.xlsx.gz` and `.xlsx.zst` uploads), and the rate-table import has its own lower limit of 32 MiB, a named constant; (b) with `422` and `SCHEMA_INFERENCE_CONFLICT`: an archive of more than 2 000 entries (directory entries count), duplicate entry names, entries whose data ranges overlap or run into the central directory, a stated size or checksum the data does not match (a central size that is wrong in either direction), a name or header the standard library refuses, an encrypted entry, a file that is not a zip, and an entry whose compression method is neither stored nor deflate, so that no other decompressor runs on an upload. An `.xlsx.gz` or `.xlsx.zst` is held to the same limit at its outer layer, before the archive is read; every `.zst` outer layer is held to it whether or not its frame states a size, and a `.zst` frame that is damaged is refused with `422` and `SCHEMA_INFERENCE_CONFLICT`. A refusal the bound makes names the limit and, for (b), the kind of defect; it carries no submitted value and no file name (`07` NFR-499). A workbook the bound lets through and the reader then cannot read is refused by the reader's own `422`, as for every other format: that detail is the format reader's and can name the uploaded file, and this requirement does not change it. The temporary file is created by the re-write with the standard library's secure temporary-file call in the process's default temporary directory, never under a name built from request text; the re-write owns it, hands it to the reader, and deletes it on every way out (success, a refusal, an exception, a cancelled request); the file is deflated at level 1 and is neither named nor kept by the platform. The reader runs off the event loop, on a bounded pool of threads that no other work in the process shares, so that a parse in progress does not delay another request; when the pool and its queue are full the request is refused with `503`, `UPLOAD_READ_BUSY` and a `Retry-After` header (`07` FR-452's header); a parse already running is not stopped by the client leaving, and the re-write stops at its next piece (the stall this avoids is bounded by NFR-2189). The rate-table import reads the addressed version in one unit of work and closes it; the re-write and the parse then run together in the pool, with no database connection held, and a confirmed import persists in a second unit of work that looks the addressed row up again and refuses with the existing `409` if it is no longer the row that was parsed against (a stored version is immutable, so the value read before the parse is the one persisted against). The `content_sha256` of the verdict is the SHA-256 of the bytes received, not of the re-written copy (`03` §4.2). The 64 MiB request-body limit is a different limit with its own code (`07` FR-450, `PAYLOAD_TOO_LARGE`). |
| **FR-29** | On first ingestion the platform **infers** a candidate schema (column names, dtypes, nullability, cardinality, candidate keys, date formats) and presents it for confirmation. The user may correct any inference before the version leaves `draft`. Subsequent versions of the same Dataset default to the previous version's schema. |
| **FR-30** | Column names are normalised to `snake_case` on ingest; the original name is retained in the Data Dictionary as `source_name`. The normalisation is deterministic and collision-detecting (a collision is an ingestion error, not a silent rename). |
| **FR-31** | Ingestion records, per run: rows read, rows written, rows rejected with reject reason and a sample, bytes read, duration, source fingerprint (file sha256 / query text hash + extraction timestamp), and library versions. *(Amended 2026-10-18, WK-1178, SL-1738, PL-1737 DP-S1 (i), on the maintainer's (by delegation) entries "2026-10-14 12:31:22 BST" and "2026-10-14 12:42:55 BST" in `to-lead.md`: a run also records `step_counts`, one entry per recipe step in order, each with the step's `name`, its `rows_in` and `rows_out` (the table's row count before and after the step) and its `rows_rejected` (the source rows the step quarantined). Its rows then balance: rows read − rows rejected − Σ rows removed by steps + Σ rows added by steps = rows written, where a step's removed or added rows are its change in row count net of its quarantine.)* |
| **FR-32** | Rows that cannot be parsed at all (malformed CSV, unparseable dates in a required date column) are **rejected to a quarantine table** stored with the version rather than dropped silently. A version with rejects can still be validated; a configurable rule (`ingest.reject_rate`) fails it above a threshold. *(Amended 2026-10-18, WK-1178, SL-1738, PL-1737, FD-1744, on the maintainer's (by delegation) entries "2026-10-14 12:02:46 BST" item (1) and "2026-10-14 12:23:36 BST": a non-null source cell that does not survive a recipe `cast` or `parse_date` is a row "that cannot be parsed". The whole row goes to the quarantine table as its source text, with the column and the step named; the quarantine is complete for each row — no partially cast row, and no row derived from it, is written. For every recipe, rows read − rows rejected − Σ rows removed by step + Σ rows added by step = rows written (the maintainer's (by delegation) entry "2026-10-14 12:31:22 BST"). This holds on the Job path whatever columns are required (DP-C2 (a)).)* |
| **FR-33** | Ingestion is resumable and idempotent: re-running an Ingestion Run with the same `Idempotency-Key` and unchanged source fingerprint returns the original Dataset Version rather than creating another. *Amended 2026-08-23 (`07` OQ-647): the key never expires, and a Run that **failed terminally releases it** — re-running after a failure ingests rather than handing back the failure, which is what "resumable" was always claiming. A Run that succeeded returns its Dataset Version however long ago it ran. This index is a second one over the same header and follows `07` FR-414 rather than restating it.* |
| **FR-34** | **Ingestion produces full snapshots** (OQ-558, decided 2026-08-14). A Dataset Version is always a complete, independently validatable body of data — never a delta against a predecessor. Should an `append` mode be added later (Phase 2), it must still **materialise a complete, content-addressed version** so that FR-4 immutability and the validation model are unaffected and only the *cost* of producing it changes. Content-addressing (ID-4) already deduplicates unchanged parquet parts across versions, so most of the storage saving is available without an append mode at all. |

### 3.2 Preparation

| ID | Requirement |
|---|---|
| **FR-35** | A **Preparation Recipe** is an ordered list of declarative steps applied during ingestion. Supported step types are exactly: `rename`, `cast`, `parse_date`, `trim_whitespace`, `normalise_case`, `map_values`, `fill_null`, `derive_expression`, `filter_rows`, `deduplicate`, `join_table`, `derive_exposure`, `explode_period`, `attach_claims`, `pseudonymise`. No free-form code. |
| **FR-36** | `derive_expression` accepts a restricted expression over existing columns (the same restricted expression grammar defined in `02-modelling.md` §4.6 for custom objectives, minus statistical functions). It cannot call out to the network, filesystem, or Python builtins. **Amended 2026-09-28 by delegation (OQ-1185, `RL-1184` E2):** "minus statistical functions" is now the `recipe` profile in `02-modelling.md` §4.6's profile table, which states this context's bound symbols, operators and functions. Nothing is struck. |
| **FR-37** | `explode_period` splits a policy record spanning a mid-term change or a period boundary into multiple exposure rows with correctly apportioned exposure, preserving `sum(exposure)` exactly (checked as a post-condition, using `Decimal`). |
| **FR-38** | `attach_claims` links the claim table to the policy-exposure table on a declared key and validates the linkage: every claim resolves to exactly one exposure row, and the claim's `date_of_loss` falls inside that row's exposure period. Unlinked claims and multi-linked claims are reported as counts and samples, and are individually rule-gated (see VR-ACT-6, VR-ACT-7). |
| **FR-39** | `pseudonymise` replaces a declared identifier column with a stable HMAC (workspace-scoped key), so the same customer maps to the same token across versions but the token is meaningless outside the workspace. Columns classified `direct_identifier` in the Data Dictionary must be dropped or pseudonymised; otherwise ingestion fails (FR-12). |
| **FR-40** | *(appended 2026-08-15, and numbered rather than suffixed — §5's ids are append-only)* The refusal in FR-39 is enforced **at ingestion**, before any row is written: a source whose columns include one the Data Dictionary classifies `direct_identifier`, and whose recipe neither drops nor pseudonymises it, is rejected with `DIRECT_IDENTIFIER_PRESENT`. `Dataset.modelling_forbidden_columns` names the classes that trigger it, and `special_category` is refused on the same terms. **Delivered 2026-08-15.** |
| **FR-41** | The Preparation Recipe is persisted with the Dataset Version and is replayable: `replay(recipe, source_bytes) == stored version` byte-for-byte on parquet content hash, given pinned library versions. |

### 3.3 Validation — the gate

| ID | Requirement |
|---|---|
| **FR-42** | Validation runs as a Job against a `draft` Dataset Version, executing every rule in the Dataset's Validation Rule Set and producing exactly one **Validation Report** per run. Reports are immutable and retained; re-validation creates a new report, it does not overwrite. |
| **FR-43** | *(appended 2026-08-15)* "Immutable" is enforced **in the database**, not by convention: `validation_reports`, `profiles` and `validation_acknowledgements` carry append-only triggers refusing `UPDATE`, `DELETE` and `TRUNCATE`, as `audit_events` already does (`06` FR-370), together with `SELECT, INSERT`-only privileges for the application role. `blobs` is **not** append-only — see the amendment below — but its content columns (`sha256`, `bytes`, `media_type`) may never change. **Delivered 2026-08-15.** |
| **FR-44** | *(appended 2026-08-18, WK-661, the backtest slice)* **Every artifact table carries both layers, and three do not.** FR-43's trigger exists because revoking `UPDATE` from the *owner* does nothing — ownership carries implicit privileges — so a table with the grants alone is protected against the application role and not against a direct connection. `diagnostics`, `model_comparisons` and `transparency_artifacts` were each created with the grants and **no trigger at all**; measured on a migrated database, 2026-08-18: two triggers each on `validation_reports`, `profiles`, `validation_acknowledgements` and `backtests`, zero on those three. Each is evidence something is approved against — `02` §4.8 makes diagnostics the condition of `fitted`, and `06` §3.3 makes a comparison required evidence for a Model approval where a predecessor exists. **Verdict: not started, and not this slice's** — `backtests` was built with both layers and the first test in the repository to exercise a trigger rather than only the grants (`backend/tests/test_backtests.py`), which is the pattern the fix follows. **Owner: WK-661's next slice or WK-673, whichever reaches it first**; the migration is three tables through the loop `a1b2c3d4e5f6` already writes, plus a negative test each. **Delivered 2026-08-18 (WK-661), and the count was wrong: six, not three.** Measuring the invariant across every table rather than re-reading the three found `bandings`, `groupings` and `objective_certificates` each carrying the `TRUNCATE` trigger and not the row one — and `c3d4e5f6a7b8` asserting in a comment that a direct `UPDATE` was refused while it was not. `e1f2a3b4c5d6` attaches the missing triggers to all six. The requirement is therefore **stated as an invariant and checked as one**: a table whose grants are exactly `SELECT, INSERT` is a table the schema has declared append-only, and it must carry both triggers. `backend/tests/test_artifact_immutability.py` derives its table list from those grants rather than restating it, so the next artifact table built with the grants alone fails a test on the day it is added; a companion test pins the grant set itself, since a table quietly regranted `UPDATE` would otherwise drop out of the derived set unchecked. `blobs` and `custom_objectives` are correctly outside it — both hold `UPDATE` for a reason FR-43 records, and both carry their own narrower trigger. *(Amended 2026-10-18, WK-1178 SL-1770, on FD-1728 and FD-1704.)* **The set is declared, not derived from grants.** Eleven artifact tables were outside it: ten had no grant and no trigger, so a grants-derived set could not see them, and `factors` held `UPDATE` beside `models`. Every mapped table now declares `append_only`, `guarded` (a named narrower trigger and a reason) or `mutable` (a reason); a table that declares nothing fails a test. `a4d1f08c3b97` attaches both triggers to the nine new append-only tables, a forward-only guard to `rate_tables.current_version` and a `draft`-to-`published` guard to `reference_table_versions.status`. Layer 1 binds only once the application stops connecting as the owner (FD-1729, SL-1771). *(Amended 2026-10-26, WK-1178 SL-1942 and SL-1948, on FD-1729; SL-1771 was retired 2026-10-26 by its re-cut, PL-1927.)* **Layer 1 binds.** The application and the worker connect as `gip_app_login`, a member of `gip_app` that owns nothing and is not a superuser; only migrations use the owner (`GIP_MIGRATION_DATABASE_URL`). Startup refuses an owner, a superuser, or a disabled artifact trigger. Every `gip_app` grant is pinned by an exact map over every table. Until this, every grant and revoke here was inert, and the owner could disable the triggers. *(Amended 2026-10-26, WK-1178 SL-1962, on FD-1951.)* **Every route to the owner is refused at startup.** Startup also refuses a connection role that reaches a role with CREATEROLE; that reaches a predefined role (`pg_write_all_data`, `pg_execute_server_program`, `pg_write_server_files`, `pg_read_server_files`); that may set `session_replication_role`; or that reaches the owner of a pinned guard function or of schema `public`. An ADMIN OPTION membership of a refused role is already refused, because on PostgreSQL 16 any membership row counts as reachable. The provisioner converges `gip_app` (`NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`), grants the membership `WITH INHERIT TRUE, SET FALSE`, and resets both roles' settings, role-wide and per database (`RESET ALL`, `VALID UNTIL 'infinity'`, `CONNECTION LIMIT -1`), which discards any role setting an operator made. The exact grant map also asserts that `PUBLIC` holds no privilege on any `public` table. Other memberships are not revoked: carried by FD-1951 to WK-1178 (FD-1963). *(Amended 2026-11-14, #1510 slice S6, closing #1760 (FD-1963), on the maintainer's ruling Q1 (a), Q2 (a).)* **The provisioner now revokes every other membership held by `gip_app_login` or `gip_app`**, whoever granted it (`REVOKE … GRANTED BY`, because membership rows are per grantor), and the carry above is discharged. A membership the provisioning role may not revoke fails the run, naming the role pair. Roles that are members *of* `gip_app` are not touched. **Operator impact: re-running the provisioner removes any role an operator granted by hand to either role**, as `RESET ALL` already discards role settings; nothing changes on a running deployment until its operator re-runs it. *(Amended 2026-11-15, #1510 slice S6b, on #1848's audit D1–D3 and the maintainer's ruling on probe reading P6, option (b).)* **The pair `gip_app` → `gip_app_login` is revoked from every grantor and granted once**, inside the one transaction the file runs in, so another grantor's row of the pair (its `ADMIN OPTION` or `SET`) cannot survive, `ADMIN OPTION` on the provisioner's own row is cleared, and the file ends by asserting exactly one `INHERIT`-only row for the pair, failing the run otherwise. PostgreSQL 16 records the bootstrap superuser, not `current_user`, as the grantor when any superuser grants, so no grantor-based exemption is used. **A revoke blocked by a grant made through the membership being revoked fails the run and names the membership** (never `CASCADE`). **The provisioning role must be a superuser**; any other role is refused at the file's first statement, naming the role. **Operator impact:** a role an operator granted onward through such a membership must be revoked by hand before the provisioner re-runs. The role-mutating tests run only where `GIP_TEST_ROLE_CLUSTER_ISOLATED=1` is set explicitly; `CI=true` alone no longer enables them, and `python.yml`'s `Tests` step sets the flag. *(Clause added 2026-11-16, #1907.)* **A guarded artifact's content is held by the database once the artifact has left `draft`.** For `rating_versions`, once the status has left `draft` the content columns are held by a row trigger that permits exactly the transitions the application's own writers make (`review` to `approved`, and `review` to `draft`, with `updated_at`) and refuses every other change with SQLSTATE `42501`; a status the platform does not define is held like `approved`, and an update that changes nothing is allowed. The status column accepts only the statuses the platform defines (a CHECK; the migration counts any row outside them and stops, and rewrites nothing). The decision columns of a decided `approval_requests` row are held the same way. The trigger bodies are pinned in the census of `backend/tests/test_application_role.py`. |
| **FR-45** | Validation covers four layers, all of which must be present in every Rule Set (a Rule Set with an empty layer is a configuration warning surfaced in the UI): **structural**, **referential**, **actuarial sanity**, **distributional/stability**. §4.4 enumerates the built-in rules. |
| **FR-46** | Transition to `validated` requires: zero `fail` outcomes, zero `error` outcomes, and every `warn` outcome carrying an **Acknowledgement** by a Pricing Actuary with a non-empty justification (audited, FR-7). An Analyst cannot acknowledge. |
| **FR-47** | An Acknowledgement is scoped to `(dataset_version_id, rule_id, report_id)`. It does not carry forward to the next version or the next report — each version's warnings are acknowledged on their own evidence. The UI **may pre-fill** the justification from the last acknowledgement of the same rule, but the act itself is always explicit and separately audited: fatigue is a UI problem, and a standing acknowledgement that goes stale hides the change it was meant to surface (OQ-564, decided 2026-08-14). |
| **FR-48** | Rules execute independently; one rule's `error` does not prevent others from running. A rule that exceeds its time budget is recorded as `error` with reason `timeout`, and blocks validation (an unrun rule is never treated as a pass). |
| **FR-49** | Every non-pass outcome persists: rule id and version, severity, affected row count, affected exposure, the measured value vs the threshold, and an Offending Sample of up to 100 primary keys. |
| **FR-50** | Users can define **custom Validation Rules** declaratively (§4.5). A custom rule is an Artifact with its own `draft → review → approved` lifecycle; only `approved` rules may run in a Rule Set used for a Dataset feeding an `approved` Model. *(Amended 2026-10-05, `RL-1407`: enforced where a Rule Set is written and again where it runs. A validation run of a Dataset Version refuses its Rule Set, and writes no report, if any member is not `approved` (`RULE_NOT_APPROVED`, 409) or names no rule (`NOT_FOUND`, 404). Nothing is skipped silently. Every rule-set run is covered, which includes every Rule Set used for a Dataset feeding an `approved` Model. A dry run (§4.5 step 2) runs only the rule under review and is not a rule-set run.)* *(Amended 2026-12-06, #1689: a Model's approval is refused, `RULE_NOT_APPROVED` (409), when the Dataset Version it was fitted on holds as its accepted validation a report of a Rule Set version with an enabled member that names no rule or is not `approved`. Stored versions and reports are not rewritten.)* |
| **FR-51** | A Rule Set is versioned. A Validation Report records the exact `rule_set_version` and each `rule_version` it executed, so an old report remains interpretable after rules change. |
| **FR-52** | *(appended 2026-08-15, found by driving the exit demo)* A `validating` version whose report contains `fail`s transitions to **`failed`**, not left in `validating`. `validating` is a transient state — a version resting in it reads as "still running" on every screen that shows a status, and `FAILED → VALIDATING` exists precisely so a failed version can be re-validated once the data or the rule set is corrected. A version already `validated` and re-validated to a failing report goes to **`draft`** instead, which is FR-53 — it *was* good, and the report reference is cleared with the status. **Delivered 2026-08-15** (OQ-562, decided). |
| **FR-53** | Validation is re-runnable on a `validated` version (e.g. after a rule set update). If the new report contains `fail`s, the version transitions **back** to `draft` and every Model fitted on it is flagged `dataset_invalidated` — models are not deleted, but the flag is surfaced on the model, on any Rating Version referencing it, and to the Approver. *(Amended 2026-12-14, #1495, on the maintainer's rulings of the same day.)* **Archiving a version does not lower the flag.** A Dataset Version records the status it held when it was archived (`archived_from`), written by the database at the move and never by the application. The Models fitted on a version are flagged unless it is `validated`, or `archived` from `validated`: a version archived from `draft` (after the failed re-run above) or from `failed` keeps flagging them, and so does an archived version whose prior status is not recorded (it fails closed). A version archived before the column existed takes its prior status from its own `dataset_version.archived` Audit Event when exactly one such event states it and a stated `validated` agrees with the row's validation report; every other such version stays unrecorded. |
| **FR-54** | Validation is incremental where sound: structural and actuarial rules stream over parquet row groups; distributional rules use pre-computed profile aggregates rather than re-scanning. |
| **FR-55** | *(appended 2026-08-19, OQ-565 decided)* The dataset list's **status badge and last-validated date are projections of Dataset Versions, not fields on `Dataset`.** The container gains neither: `DatasetVersion.status` together with `is_fittable` is the single answer to "can I fit on this?" (§1.3), and a second status on `Dataset` would be a second answer free to disagree with it. `GET /api/v1/datasets` therefore returns two derived, read-only fields alongside `latest_version`: **`latest_version_status`**, the status of the version `latest_version` names, and **`last_validated_at`**, the transition timestamp of the most recently `validated` version of the Dataset — which **need not be the latest one**. The two are scoped differently on purpose: the badge answers *what state is the newest version in*, the date answers *when was this Dataset last usable*, and a Dataset whose v12 is a fresh `draft` above a `validated` v11 would otherwise render as never validated. Where the two refer to different versions the list states which, so the pair cannot be read as one fact. Both are computed per request from `dataset_versions`; neither is stored on `datasets`, and neither is writable. **Not delivered. Phase 1b, owner WK-664** — the list endpoint already batches the latest version per dataset (`_latest_versions`), so this is one further aggregate plus the two columns in the view. Trigger: the slice that completes §5.3's Dataset list row. **Delivered 2026-08-23 (W32-3), as three fields rather than two.** `last_validated_at` cannot satisfy "the list states which" on its own — a date beside a `draft` badge is unreadable without the version it belongs to — so `last_validated_version` accompanies it, and a validator refuses either without the other. Neither field is stored: `latest_version_status` rides on the existing `_latest_versions` query via `DISTINCT ON`, and `last_validated_at` is the `finished_at` of the report that `validated_names_its_report` already guarantees a `validated` version has — so the "one further aggregate" budget is met exactly, at a statement count independent of page size, and no `validated_at` column was added. **The view columns remain W6b-3's**: this slice delivers the fields, not their rendering. **Rendered 2026-08-25 (W6b-3)**, as a status badge and a last-validated column that names its version only where it differs from the latest — the requirement's own predicate, with both branches tested. *(noted 2026-08-25, W6b-3: **three of five callers of the `Dataset` serialiser populate these fields, and one of the other two is wrong.** `to_schema` takes `latest_version` and `last_validated` as optional keywords, so population is per-caller. The list, the detail route and the owner-change route pass them. `create_dataset` does not, correctly — a Dataset with no versions genuinely has all four null. `put_dictionary` does not either, and that is a defect: `PUT /api/v1/datasets/{slug}/dictionary` returns all four as null however many versions exist, so the same artifact shape from two routes disagrees about whether the Dataset was ever validated. It breaks the rule the detail route had already written down beside it — "a detail page that showed nothing where the list showed a date would be its own defect (FR-55)". It is latent rather than live: `DatasetDetailView` assigns that response straight into its `dataset` ref but reads none of the four fields, so nothing renders wrongly today, and it becomes live the moment any view reads a derived field off a dictionary save. Roughly four lines plus a test, in the backend. Not fixed in W6b-3, which is a frontend slice under a no-backend-change constraint. **Owner: the WK-664 closure record**, where it must take one of `CLAUDE.md` §13's four verdicts — named there rather than assigned to a future slice, because a slice that may never touch this file would age into a false owner.)* |
| **FR-56** | *(appended 2026-08-23, WK-664 slice-map backlog item 7)* **Changing a validation rule's threshold authors a new rule version.** A threshold is part of what a rule *is*: it lives in the rule's own `params`/`tolerance` (§4.3) and moves only through §4.5 step 4's reviewed path — a new version, a dry run against a chosen Dataset Version, an approver who is not the author. A Rule Set entry keeps exactly the two overrides §4.3 declares, `enabled` and `severity_override`, and gains no third. **The reason is that no threshold has a safe direction.** A set-level severity override is permitted only because severity has two values and one safe way to move (`warn → fail`), so an override cannot weaken the gate without a reviewer seeing it; thresholds have no such ordering — tightening means *raising* `min_coverage`, *lowering* `max_reject_rate`, *lowering* `warn_above`. No generic may-only-tighten guard can be written over `params`, so a set-level threshold override would be strictly weaker than the rule sitting beside it, and raising `max_reject_rate` from 0.1 % to 5 % on one dataset is exactly the reviewer-invisible pass that severity invariant exists to stop. `params` is not overridable in part either: it mixes thresholds with the table and column a rule targets, and no parameter metadata exists from which a threshold allowlist could be derived — a set-level override needs a data-contract split across all 38 rules before it needs a field. **The cost is governance, not UX, and it is accepted rather than argued away**: an actuary raising `min_coverage` on one column buys a full approval cycle, per threshold, per rule. That is the same price §4.5 charges for every other change to what a rule asserts, and the alternative is a number deciding whether a dataset is fit to model on, changed by whoever last edited a Rule Set. What audit gets back is that a report's `rule_id` and `rule_version` (FR-49) fully determine the threshold that fired, with nothing to join. It settles for thresholds what FR-68 settled for `target` one day earlier and in the same direction; the two fields sit on one artifact, and governing them oppositely would be indefensible. *Built 2026-08-24 (`W6b-13b`): a built-in's default thresholds are carried in its catalogue entry and written by the seed. Fifteen of the thirty-eight name a check that reads a defaulted parameter; the other twenty-three publish `params: {}`, which is the accurate statement that their check has nothing to configure. VR-DST-1 carries `warn_above` only — the `fail_above` band is a second rule under the 2026-08-15 amendment, and is not yet in the set.* |
| **FR-57** | *(appended 2026-08-25, WK-664 docs backlog — `WF-698` cited this as a precondition and no requirement stated it)* **A Reference Dataset Version is pinned explicitly on the Rule Set, and is never inferred.** The distributional layer compares a candidate against a named prior, and which prior it is decides every PSI and mix-shift number the report carries — so it is authored, recorded on the Rule Set as `reference_dataset_version_id` (§4.3), and read from there and nowhere else. It is never derived from the Dataset's most recent `validated` version, from creation order, or from any other recency rule: a reference chosen by recency moves underneath the report without anyone editing anything, so two runs of the same Rule Set against the same Dataset Version could disagree with nothing in either report to say why. §2's glossary has carried this sentence since the module was written; it is promoted to a requirement here because a glossary defines terms rather than stating obligations, and `WF-698`'s preconditions were citing it as though it stated one. **This requirement does not make the pin mandatory.** `ValidationRuleSet.reference_dataset_version_id` is optional and stays optional; what a Rule Set that enables a distributional rule *without* pinning one should do is `OQ-570` and is deliberately not decided here. *Delivered as to the never-inferred half, and untested at the seam. The resolution reads the Rule Set's own field and no other source (`backend/src/app/worker/data_handlers.py`), so nothing infers a reference. But no Python test anywhere sets `reference_dataset_version_id`, so the resolution path — the pinned case, the `None` case, and the pinned-but-unprofiled case that deliberately falls back to `None` — has no coverage. The distributional rules themselves are well covered, by injecting `reference_profile` directly (`packages/pricing-core/tests/test_catalogue.py`), which is exactly why the gap is invisible: the rules are tested, the wiring that feeds them is not.* *(SUPERSEDED 2026-12-04, the coverage statement above, which is wrong on `main`: `backend/tests/test_reference_pin.py` sets `reference_dataset_version_id`, and `test_the_reference_pin_seam_three_paths` covers the pinned case, the `None` case and the pinned-but-unprofiled case. `backend/tests/test_rule_set_reference_check.py` adds the write check, the use-time check and the listing.)* *(Amended 2026-11-22 by the maintainer (by delegation).)* **The reference version is checked when the Rule Set is written, and again when it is used.** A `PUT /api/v1/datasets/{slug}/rule-set` that names a `reference_dataset_version_id` is accepted only if that Dataset Version is in the caller's workspace and the caller holds `dataset:read` on the Dataset the version belongs to (one `404` for every failing case, below). Any other id, whether the version is absent, in another workspace, or on a Dataset the caller may not read, is refused with one `404` `NOT_FOUND` ("Dataset version not found"), the same status, code, title, detail and body for every case; response time is not equalised across the three cases. The permission is decided at the write and is not read again at use. When a validation run loads the Rule Set, the worker checks only that the reference Dataset Version still exists and is in the Rule Set's workspace; one that is not is treated as absent (the distributional rules are skipped, as for a version with no profile) and the run logs one warning that carries identifiers only. A run of any actor, a Service Account's included, therefore uses a reference that was accepted at the write. An author's later loss of access does not unset the references that author made. *(Narrowed 2026-12-04, on the maintainer's ruling of 2026-11-24: the read-only listing below shows every reference to another Dataset's Version; it does not show who wrote one or whether that person has since lost access, and nothing more is promised.)* Rule Sets stored before this clause are not changed; `scripts/list-cross-dataset-references.py` lists, read-only, those whose reference is another Dataset's Version, for an administrator. |
| **FR-58** | *(appended 2026-08-25, WK-664 docs backlog — §1.3's load-bearing sentence carried no id)* **The fitness gate has no override: no "force fit", no admin bypass, and no caller privilege that permits fitting on a Dataset Version whose status forbids it.** The check is not conditional on the caller's role, no request parameter disables it, and a Dataset Version becomes fittable only by travelling §4.5's validation path. §1.3 has stated this in prose since the module was written and is cited by section number from at least three places, so it is load-bearing text that `req-coverage.py` cannot see; §1.3's prose stays as narrative and this row carries the obligation (§5: append, never renumber). **FR-55 is adjacent and does not carry it.** FR-55 says *what answers* the question "can I fit on this?" — `DatasetVersion.status` together with `is_fittable` — which is a different predicate from *that the answer is final*. Both requirements would remain satisfied by a platform with an escape hatch, which is precisely the reading this row exists to close: filed against §1.3 as a whole, the finding invites a reviewer to point at FR-55 and close it. *Not started as an enforcement proof. `CLAUDE.md` §13 rule 4 asks for enforcement to be demonstrated on deliberately broken input — a privileged caller attempting a fit against a `draft` version, refused — and no such test exists. The absence of an override in today's code is not evidence of the requirement, because nothing would fail if one were added.* |
| **FR-59** | *(appended 2026-08-26, OQ-570)* **A validation report carries `unrun_layers`, a projection of the layers that produced no verdict at promotion time; the report names each layer beside the pass badge. It is a projection of stored state — no migration.** |

> **Two enforcement gaps, recorded 2026-08-15 after an independent audit — and closed the
> same day.** Both were cases where the requirement was right and the code did not meet it,
> so the spec gained the precise obligation rather than being softened to match. The record
> of what was wrong stays below; what changed is that FR-40 and FR-43 are now
> delivered, each with the deliberately-broken-input proof `CLAUDE.md` §13 rule 4 requires —
> five injections, five caught.
>
> **FR-39's refusal does not happen.** `DIRECT_IDENTIFIER_PRESENT` is registered in
> the error catalogue and raised nowhere; `Dataset.modelling_forbidden_columns` has no
> caller. All four `FR-39` test markers sit on `pseudonymise`, the requirement's
> *other* half, and FR-12 — which states the same rule at system level — carries no
> marker at all. A dataset carrying a direct identifier ingests today.
>
> **FR-42's immutability is convention.** Only `audit_events` has append-only
> triggers. An audit rewrote 190 stored reports from `fail` to `pass` in one statement
> (rolled back). `docs/roadmap.md` §5 lists artifact immutability among the things that
> cannot be retrofitted cheaply, and Phase 1a was where it was meant to land.
>
> **Amended when FR-43 was built, 2026-08-15: `blobs` is not one of the append-only
> tables.** As first written the requirement named it, and building it found why it cannot
> be: `ref_count` is updated on every reference and release (FR-422), and
> reference-counted garbage collection *deletes* unreferenced rows. A blob's **content** is
> immutable for a stronger reason than a trigger — the row is keyed by the sha256 of its
> bytes, so changed content is a different row. What the trigger adds there is a guard that
> `sha256`, `bytes` and `media_type` can never be updated, leaving the lifecycle columns
> free. The requirement is corrected rather than the table quietly dropped from the
> migration.
>
> They were owned by WK-664 and delivered in Phase 1a as a gate on its exit demo (plan review
> 2, accepted 2026-08-15). The proofs: the refusal removed, the recipe remedy ignored, the
> row trigger dropped, the statement trigger dropped, and `UPDATE` granted back to the
> application role — a trigger nobody has tried to defeat is the same kind of claim these
> notes exist to stop.

### 3.4 Profiling

| ID | Requirement |
|---|---|
| **FR-60** | Profiling runs automatically after successful ingestion and produces, per column: null count and rate, distinct count, min/max, mean/std (numeric), percentiles (p1, p5, p25, p50, p75, p95, p99), top-20 levels by exposure and by count (categorical), and inferred semantic type (`identifier`, `categorical`, `ordinal`, `continuous`, `date`, `money`, `boolean`). **Amended 2026-08-19 (`OQ-566`): "top-20 levels by exposure **and** by count" is one list, selected by count, each level carrying its own `exposure_years` (FR-66).** The spec was the side that was wrong: it asked for two selections before anything read either, and a second ordering would put two top-20 lists on one screen with nothing telling an actuary which to trust. The exposure-ordered selection is deferred, with its trigger and owner in FR-67. *(Clarified 2026-10-18, WK-1178 SL-1770, on the maintainer's (by delegation) "2026-10-14 15:14:52 BST" ruling.)* **The profile is computed once per Dataset Version; a frozen version is never re-profiled.** A version's data freezes at its first `draft → validating` (`00` §2: the version is an immutable snapshot that carries its profile). A profile may still be recorded once after that if none was, and a second one is refused with `DATASET_VERSION_IMMUTABLE` (`409`). *(The refused code amended 2026-10-14, on the maintainer (by delegation), `to-lead.md` "2026-10-14 15:32:52 BST".)* |
| **FR-61** | Profiling additionally produces **one-way summaries** per candidate rating column: exposure, claim count, claim amount, observed frequency, severity, and burning cost by level or banded interval, with Poisson/Gamma confidence intervals. These are the inputs to the factor workbench in `02-modelling.md` and are computed once, here. |
| **FR-62** | Profiles are computed with DuckDB directly over the version's parquet files and persisted as an artifact. The UI never recomputes a profile client-side or ad-hoc on request. |
| **FR-63** | A **profile comparison** between any two Dataset Versions of the same Dataset is available on demand: per-column PSI, mean shift, null-rate shift, new/vanished levels. This is the same computation that the distributional validation layer consumes. |
| **FR-64** | *(appended 2026-08-17; OQ-544, decided)* FR-61's one-way row names its two mean fields **`mean_severity`** and **`mean_burning_cost`** — not `severity_minor` and `burning_cost_minor`. Both are means and therefore floats, kept as floats deliberately, because rounding a mean to whole minor units would lose the precision the confidence interval beside it expresses. The values are right; the *names* are what FR-10 objects to, since `_minor` is reserved for integer minor units. Both stay expressed in the workspace currency's minor unit, so only the names change. **Delivered 2026-08-18**, in the slice that added FR-65's histogram — the change to the profile contract OQ-544 was waiting for. The hand-written money-scan exclusion in `backend/tests/test_contracts.py` is deleted: `mean_severity` and `mean_burning_cost` do not match the scan's pattern, so nothing needs excluding. **Corrected 2026-08-19**: the rename carried the *names* and left the *types* — both fields went on declaring `MoneyMinor`, that is `{"type": "integer"}`, in the hand-authored `profile.schema.json` and `banding.schema.json`, so the published contract asserted exactly the rounding this requirement forbids. The divergence predates the rename; nothing caught it because every conformance test compared field names only. §4.7's note of that date carries the finding, the correction, and the type comparison that now enforces it. |
| **FR-65** | *(appended 2026-08-18; `ColumnProfile` had no `histogram` while `01` §4.7's contract example, `docs/contracts/schemas/profile.schema.json` and §5.3's Profile view all declared one — a divergence recorded in `docs/roadmap.md` and built around in silence since 2026-08-15.)* Profiling additionally produces, for every **numeric non-identifier** column, a **histogram**: `HISTOGRAM_BINS` (20) equal-width bins over the observed `[min, max]`, published as `edges` (one more than there are bins), `counts`, and — where the version carries an exposure column — one exact decimal `exposure` weight per bin. Bins are half-open, `[e(i), e(i+1))`, except the last, which is closed. A constant column yields a single bin. **Equal-width bins over the observed range, computed from edges chosen in Python rather than by either engine's own histogram function**: FR-62 requires one answer regardless of engine, and every divergence `test_the_two_profiling_paths_agree` has ever caught came from an engine default — tie-breaking, null handling, quantile interpolation. |
| **FR-66** | *(appended 2026-08-18, Task 6 — the profile contract's generated counterpart, comparing `docs/contracts/schemas/profile.schema.json` against `ColumnProfile` for the first time.)* **`ColumnProfile.top_levels` must carry `exposure_years` per level, not only `count`.** FR-60 asks for "top-20 levels by exposure and by count", and the contract has always declared each top level as `{level, count, exposure_years}` — but the model carries `top_levels: tuple[tuple[str, int], ...]`, a two-element tuple with no exposure weight and no field names, so a top-20 by count is silently substituted for a top-20 by exposure wherever it is read. **Delivered 2026-08-19.** `ColumnProfile.top_levels` is `tuple[LevelCount, ...]` — `{level, count, exposure_years}` — computed by both profiling engines and read under those names by `compare_profiles`, `_psi`, and `validate.py`'s `_level_counts`, `_psi_column`, `_new_level` and `_vanished_level`. **The contract was right and the model was wrong**: `docs/contracts/schemas/profile.schema.json` had declared this shape since Phase 0 and needed no edit, so the model moved to the document rather than the document to the built code. Three things the implementation found that this requirement did not predict, each recorded in place below: the null-level handling (§4.7's note), `VR-DST-3`'s count-as-exposure fallback (`VR-DST-3`'s row), and the conformance test's blindness to item shape, now closed and proven against deliberately broken input. |
| **FR-67** | *(appended 2026-08-19, `OQ-566` decided.)* **The exposure-ordered top-20 and an exposure-weighted `VR-DST-1` are deferred, and are one decision rather than two.** Selection stays by count and `VR-DST-1`'s PSI stays count-weighted until **a consumer needs an exposure-ordered view**, at which point both are decided together — an exposure-weighted PSI computed over a count-selected level set weights one basis by another and means nothing, so answering half of this is worse than answering neither. **The trigger is a named reader**: `02`'s factor workbench or a monitoring view asking for levels ranked by exposure, not a tidy-up. **Owner: unowned** — deliberately, because assigning it to a workstream would schedule work no consumer has asked for. Two things make the deferral cheap to reverse and were the reason it is a deferral rather than a refusal: `exposure_years` is now carried on every level (FR-66), so the data to decide with already exists, and `psi_from_weights` takes arbitrary weights, so the change is a call site rather than a signature. **What must not happen quietly**: re-basing `VR-DST-1` rewrites the meaning of every PSI figure the platform has already published — a dashboard that moves with no data change and no release note. Whoever lands it states the basis change in the requirement and in the UI. Part of the need is already met elsewhere: `VR-DST-8` (mix-shift-exposure) computes PSI on exposure for a *declared key factor*. |
| **FR-68** | The 38 rules §4.4 names are **built-in**: held as a catalogue in `model-schema`, seeded into every workspace as approved rules, and served by `GET /api/v1/validation-rules`. Added 2026-08-23 (W32-2). Before this date they existed only as prose — `scope-audit.py DATA --catalogue VR` scored 1 of 38, and its single hit was one rule's id appearing inside a different rule's skip message. A stored rule carries `catalogue_id`, which is what survives a workspace versioning a seeded rule and changing its slug; `None` means the workspace's own rule. A built-in rule is `approved` on seeding **without** an in-workspace approver or dry run, and the `builtin IS TRUE` arm of `approved_rule_dry_run_and_separate_approver` is where that is enforced: its review happened in this repository under §4.4's change control, in a pull request with a named author and reviewer, and requiring a workspace to re-approve 38 shipped rules would make the approval a formality — which is worse than not asking. The workspace path is unchanged and still requires an approver who is not the author, and a dry run. Thresholds stay out of the catalogue, per §4.4's rule that every threshold shown is a default. *Corrected 2026-08-23: the clause "and belongs to Rule Set configuration" went with a §4.4 sentence that has since been withdrawn — a threshold belongs to the rule, and changing one authors a new version (FR-56). What this requirement asserts is unaffected, but its consequence is inverted: a built-in's catalogue entry should carry its default thresholds rather than omit them, which the seed does not yet do.* The catalogue holds no `target` either, for the same reason: §4.4 says what a rule *is*, and which of a workspace's tables it runs against is Rule Set configuration — so a workspace pointing a shipped rule at its own data authors the next version of that slug (§4.5 step 4), which carries its own approver, its own dry run, and the `catalogue_id` it derives from. *Fixed 2026-08-24 (`W6b-13b`, found 2026-08-23): the create handler dropped `catalogue_id`, so that derivation was unreachable through the API and the lineage this sentence relies on could not be recorded by any caller. `RuleCreate` now carries it, and `create_rule` refuses a `catalogue_id` naming no catalogue entry — on the way in, before a version is allocated, rather than as a 500 on read-back.* |


### 3.5 Reference data

| ID | Requirement |
|---|---|
| **FR-69** | A **Reference Table** holds effective-dated lookup rows with a declared key, declared payload columns, and half-open `[effective_from, effective_to)` validity (FR-15). Overlapping intervals for the same key are rejected at load time. |
| **FR-70** | Reference Table Versions are immutable and independently approvable. Both validation (referential layer) and the rating engine pin an explicit Reference Table Version — neither ever resolves "latest" at runtime. *(Amended 2026-10-18, WK-1178 SL-1770.)* Enforced in the database: `reference_table_versions` may move only `draft` to `published`, and `reference_tables` and `reference_rows` are append-only (`a4d1f08c3b97`). |
| **FR-71** | A reference lookup is evaluated **as at a declared date** (typically the policy inception date), not as at "now". The date column used is declared on the rule or the rating step. |
| **FR-72** | The platform ships **loaders** for the common UK reference sets: ONS postcode directory, ABI vehicle group tables, occupation/industry code lists, and a bank-holiday calendar. Each is a Reference Table like any other — no special-casing in the engine. **Actual rows are shipped only where the licence is unambiguously permissive** (ONS NSPL and the bank-holiday calendar, both OGL); every other source ships a loader and a documented fetch step. **ABI vehicle group tables are never shipped** — they are not freely redistributable, and bundling them would put a licence breach in every clone of the repository (OQ-561, decided 2026-08-14). |

### 3.6 Derived datasets & lineage

| ID | Requirement |
|---|---|
| **FR-73** | Derived Dataset Versions are produced by declared operations — `sample` (with seed and method: random, stratified, exposure-weighted), `split` (train/test/validation with seed and method: random, temporal, grouped-by-key), `filter` (restricted expression), `union` — each recording its parameters and `parent_id`. |
| **FR-74** | A Derived Dataset Version inherits its parent's schema, Data Dictionary, and Rule Set, and must be validated in its own right — but rules can be marked `skip_on_derived` where they are meaningless (e.g. a volume-based distributional check on a 1 % sample). |
| **FR-75** | Lineage is queryable in both directions: "what was this built from?" and "what depends on this?" — the latter spanning Models, Rating Versions, and Monitoring baselines (used to compute the blast radius of FR-53). |
| **FR-76** | Train/test splits are recorded on the *parent* version as a named split artifact, so that two models can be compared on provably identical holdout rows. |
| **FR-77** | A derived version produced by `split` **holds its part's rows**, not its parent's. Added 2026-08-16 (WK-661, diagnostics), because FR-73's "produced by declared operations" and FR-74's "inherits its parent's schema, Data Dictionary and Rule Set" had been implemented as inheriting the parent's *data*: `dataset.derive` recorded the operation and pointed the child at the parent's blob. A 1 % sample therefore held 100 % of the rows, and a train/test split produced two versions each containing everything — so a model "fitted on train" was fitted on all of it and its "holdout" contained every training row. The partition is a pure function of the recorded method, seed and fractions, so the `train` Job and the `test` Job agree without coordinating. **Every other operation is refused rather than left inheriting** — FR-78, which is OQ-563 decided. |
| **FR-78** | *(appended 2026-08-17; OQ-563, decided)* Every declared operation **other than `split` is refused**, with `DERIVATION_NOT_MATERIALISED`, until it produces its own rows. FR-77 materialised `split` because the diagnostics slice needed an honest holdout; leaving the others inheriting is worse than refusing them, because the failure is silent — a version that records `sample` and holds 100 % of the parent's rows validates, profiles and fits, and every number it produces is the parent's. FR-73's purpose is that a derivation is reproducible, and a sample nobody sampled can be neither reproduced nor defended. Each is materialised **in the slice that first needs it**, on FR-77's terms: the child's rows written as its own content-addressed blob, computed as a pure function of the recorded parameters. **Owner: WK-665 for `sample`** — the demo seed's `--rows` path is the first real caller. `filter`, `join` and `aggregate` are unowned and stay refused until one exists. **Delivered 2026-08-17** (the refusal; the materialisation is the obligation above). |

> **FR-73's operation list and the implementation's disagree, and FR-78 is why it
> currently costs nothing.** The requirement names `sample`, `split`, `filter` and `union`;
> `dataset.derive` accepts `sample`, `split`, `filter`, `join` and `aggregate` — so `union`
> is refused as undeclared while two operations nobody specified are accepted. Recorded
> 2026-08-17 rather than silently reconciled (`CLAUDE.md` §0): which side is right is a real
> question — `union` (stack two versions of one schema), `join` (widen by key) and
> `aggregate` (change grain) are three different operations, not one renamed twice.
>
> **Neither side is edited to match the other here**, because FR-78 now refuses every
> one of them: no caller can reach the difference, and the set is settled by the slice that
> materialises the first of them, which must state which operations exist and amend this
> requirement in the same commit. Until then the implementation's set is the one the error
> message quotes, and `union` is refused twice over.

### 3.7 Access, retention, deletion

| ID | Requirement |
|---|---|
| **FR-79** | Dataset access is role- and dataset-scoped (`06-governance.md`). A user without read access to a Dataset cannot see it in lineage, in a model's provenance, or in search results — only an opaque "restricted" placeholder. |
| **FR-80** | `archived` Dataset Versions remain readable to Auditors and remain referenceable by existing Models; they cannot be the target of a new fit. |
| **FR-81** | GDPR erasure is supported as an Admin-only, audited **purge** of specific pseudonymous subject tokens across all versions of a Dataset, producing a new "redacted" version and a tombstone record explaining the gap. Historic Validation Reports and Models are annotated, never silently altered. *(Dated note, 2026-12-14, #1497 slice 3, FR-369: a purge reads its Dataset by id in the caller's workspace, after the Admin check and before anything is written. An unknown Dataset, or one in another workspace, is `404 NOT_FOUND`, and no purge row or event is written in either workspace; the event names the Dataset as `dataset:<slug>@1`, `06`'s dated note of 2026-11-21.)* |
| **FR-82** | *(appended 2026-08-19, OQ-565 decided)* `Dataset` carries an explicit **`owner_id`** — a non-null user id, set to the creating user at ingestion, changeable only by an Admin or the current owner, and audited as a metadata change (FR-7). It is **not** derived from `workspace_id`: that would make every Dataset in a workspace equally owned, and `06`'s RBAC and approval trails need a named subject — "who owns this data" is a question a workspace cannot answer. Ownership confers no privilege by itself; it names the accountable party a review, a retention decision (FR-80) or an erasure request (FR-81) is addressed to, and it is what §5.3's owner column displays. **Not delivered. Phase 1b, owner WK-664**, with FR-55 — a migration adding the column, backfilled from each Dataset's creating audit event, plus the field on `Dataset` in `model-schema`. Trigger: the same slice. **Delivered 2026-08-23 (W32-3).** `owner_id` is non-null on `datasets`, set from the creating principal, and changed only through `PATCH /api/v1/datasets/{dataset_id}` by an Admin or the current owner, audited as `dataset.owner_changed` with both owners in `before`/`after`. The Admin arm reads as `admin:manage_roles`, which the `admin` role holds and no other built-in role does — FR-344's permission set is closed, and one invented for a single route would be one no role grants. Two cases the requirement did not anticipate: `Principal.id` is null for `system`, so `create_dataset` refuses a system principal rather than accepting an ownerless dataset; and the change route is gated on `dataset:read` rather than `dataset:write`, because `admin` does not hold `dataset:write` and a write gate would refuse this requirement's own Admin arm before the rule was reached. The backfill matched the audit chain's `dataset.created` events on `entity_ref LIKE 'dataset:<slug>@%'` rather than `@1`, because two sites in `platform/datasets.py` write a UUID where the rest write the slug and one omits the version — a pre-existing inconsistency, recorded here rather than silently worked around. *(Dated note, 2026-12-14, #1497 slice 3, FR-369: those sites now write the subject's own ref (`dataset:<slug>@1`, or `dataset_version:<slug>@<n>` for the split), `06`'s dated note of 2026-11-21; events stored before keep the forms above (FR-370), and the backfill's `LIKE` match stays as it ran.)* *(Recorded 2026-08-27, W6b-21 — OQ-552 decided 2026-08-26 (a): the §5.3 owner column renders the principal's resolved display name, never the raw id. `Dataset` gains `owner_name`, a derived, read-only field resolved per request from `users` and `service_accounts` beside `owner_id`, and null when the id does not resolve — the view then falls back to the id, which is the correct interim and never a fabricated name. The batch principal-name endpoint OQ-552 (c) defers with the shared trigger.)* |

---

## 4. Data contracts

JSON Schemas live in `docs/contracts/schemas/`. Field types below use JSON Schema
vocabulary; every entity also carries the `ArtifactEnvelope` from `00-overview.md` §4.3.

### 4.1 `Dataset`

```json schema=Dataset
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "workspace_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "created_at": "2026-08-14T09:00:00Z",
  "slug": "motor-gb-quote-bind",
  "name": "Motor GB — quote & bind",
  "owner_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "line_of_business": "motor",
  "territory": "GB",
  "currency": "GBP",
  "default_record_grain": "policy_exposure",
  "data_dictionary": {
    "policy_id":        {"description": "Pseudonymous policy key", "semantic_type": "identifier", "pii_class": "pseudonymous_key"},
    "exposure_years":   {"description": "Time on risk", "semantic_type": "continuous", "unit": "years"},
    "driver_age":       {"description": "Age of main driver at inception", "semantic_type": "continuous", "unit": "years"},
    "vehicle_group":    {"description": "ABI group 1-50", "semantic_type": "ordinal", "reference_table": "abi-vehicle-group"}
  },
  "validation_rule_set_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "latest_version": 12,
  "latest_version_status": "validated"
}
```

`pii_class` ∈ `none | pseudonymous_key | quasi_identifier | direct_identifier | special_category`.
`direct_identifier` and `special_category` columns are rejected for modelling use (FR-12,
FR-39).

`owner_id` is FR-82's accountable party, and it is the **only** one of §5.3's three dataset-list
columns that is a field on `Dataset`. The other two — `latest_version_status` and `last_validated_at` —
are derived per request from the Dataset's versions and returned by `GET /api/v1/datasets`; they are
deliberately absent here, because `Dataset` is a container and FR-55 keeps `DatasetVersion.status`
the single answer to whether the data is fittable *(OQ-565, decided 2026-08-19)*.

### 4.2 `DatasetVersion`

```json illustrative
{
  "id": "uuid",
  "workspace_id": "uuid",
  "slug": "motor-book",
  "version": 12,
  "status": "draft | validating | validated | failed | archived",
  "kind": "ingested | derived",
  "created_at": "2026-08-14T09:00:00Z",
  "created_by": "uuid",
  "updated_at": "2026-08-14T09:00:00Z",
  "archived_at": "2026-08-14T09:00:00Z|null",
  "parent_id": "uuid|null",
  "labels": {},
  "description": "…|null",
  "schema_version": 1,
  "currency": "GBP",
  "dataset_id": "uuid",
  "tables": [
    {
      "name": "policy_exposure",
      "record_grain": "policy_exposure",
      "primary_key": ["policy_id", "exposure_start"],
      "row_count": 4821904,
      "blob": {"sha256": "…", "bytes": 412_000_000, "media_type": "application/vnd.apache.parquet", "part_count": 8},
      "pandera_schema_ref": "blob:sha256:…",
      "arrow_schema": {"policy_id": "large_string", "exposure_start": "date32", "exposure_years": "decimal128(9,6)"}
    },
    {"name": "claim", "record_grain": "claim", "primary_key": ["claim_id"], "row_count": 213_884, "blob": {"…": "…"}},
    {"name": "_rejected", "record_grain": "quarantine", "row_count": 17, "blob": {"…": "…"}}
  ],
  "source_id": "uuid",
  "source_fingerprint": {"kind": "file_sha256", "value": "…", "extracted_at": "2026-08-14T09:00:00Z"},
  "preparation_recipe_id": "uuid",
  "ingestion_run_id": "uuid",
  "period_covered": {"from": "2023-01-01", "to": "2026-06-30"},
  "totals": {"exposure_years": "4183221.482", "claim_count": 213884, "claim_amount_minor": 918_442_100_00},
  "validation_report_id": "uuid|null",
  "profile_id": "uuid|null",
  "derived_from": {"parent_version_id": "uuid", "operation": "split", "params": {"method": "temporal", "cutoff": "2025-07-01", "part": "train"}},
  "library_versions": {"polars": "1.x", "duckdb": "1.x", "pandera": "0.x"}
}
```

> **Amended 2026-10-18 (WK-1178, SL-1738, FD-1744).** The `_rejected` table is all text (the
> source's own cells) and carries three reason columns: `_reject_reason`, `_reject_column`
> (the column whose value failed the row) and `_reject_step` (`cast`, `parse_date` or
> `required_non_null`), on the maintainer's (by delegation) entry "2026-10-14 12:23:36 BST".

> **Amended 2026-08-26 (W6b-19).** OQ-568, decided (c): a version carries its
> envelope inline, and the example above now shows every field the envelope contributes.
> Per-field semantics: `slug` is the dataset's slug — a version is addressed as
> `dataset-slug@version`, so the slug is never unique across versions of one dataset;
> `parent_id` is the previous version id in the same dataset (the `Model.parent_model_id`
> precedent), null on version 1; `archived_at` is set only by archiving (FR-50);
> `labels` is a free-form object; `description` is nullable and free text; `schema_version`
> is the envelope schema version (ADR-704); `currency` is the dataset's reporting
> currency (FR-6). `updated_at` is non-null per OQ-553, resolved by this
> amendment: the envelope's `updated_at` is a required `date-time`, and a version is
> created and updated in the same moment.

**Invariants**

- `version` is unique per `dataset_id` and never reused (ID-2).
- `status = validated` ⟹ `validation_report_id` is set, that report's `overall = pass`, and
  every `warn` in it is acknowledged (FR-46).
- `kind = derived` ⟹ `derived_from` is set.
- `totals.exposure_years > 0`; monetary totals are integer minor units (FR-10).

### 4.3 `ValidationRule` and `ValidationRuleSet`

A rule is a tagged union on `layer` + `check`:

```json schema=ValidationRule
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "version": 2,
  "slug": "exposure-positive",
  "layer": "actuarial_sanity",
  "check": "range",
  "severity": "fail",
  "target": {"table": "policy_exposure", "column": "exposure_years"},
  "params": {"min_exclusive": 0, "max_inclusive": 1.05},
  "scope": {"filter": null, "skip_on_derived": false},
  "tolerance": {"max_violating_rows": 0, "max_violating_exposure_fraction": 0.0},
  "message": "Exposure must be > 0 and ≤ 1.05 policy-years per exposure row.",
  "rationale": "Zero/negative exposure breaks the frequency offset; > 1.05 indicates a period-splitting bug.",
  "status": "approved"
}
```

```json schema=ValidationRuleSet
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "slug": "motor-gb-standard",
  "version": 4,
  "dataset_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "entries": [
    {
      "rule": {
        "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
        "version": 2,
        "slug": "exposure-positive",
        "layer": "actuarial_sanity",
        "check": "range",
        "severity": "fail",
        "target": {"table": "policy_exposure", "column": "exposure_years"},
        "params": {"min_exclusive": 0, "max_inclusive": 1.05},
        "scope": {"filter": null, "skip_on_derived": false},
        "tolerance": {"max_violating_rows": 0, "max_violating_exposure_fraction": 0.0},
        "message": "Exposure must be > 0 and ≤ 1.05 policy-years per exposure row.",
        "rationale": "Zero/negative exposure breaks the frequency offset; > 1.05 indicates a period-splitting bug.",
        "status": "approved"
      },
      "enabled": true,
      "severity_override": null
    }
  ],
  "reference_dataset_version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "status": "approved"
}
```

**Invariants** — `severity_override` may only *raise* severity (`warn → fail`), never lower
it; lowering requires editing the rule itself, which is a reviewed change (FR-50).
A Rule Set used by a Dataset feeding an `approved` Model must contain only `approved` rules.
A rule's thresholds are not overridable at set level either, and for a stronger reason than severity's: no threshold has a safe direction to move in (FR-56, 2026-08-23).

> **Amended 2026-08-15 (WK-663).** `PUT /datasets/{slug}/rule-set` takes `rules` — the entries
> above — and not a bare list of rule ids. The first implementation took ids, so neither
> `enabled` nor `severity_override` could be expressed by any caller: a rule could be turned
> off nowhere but in the database, and the "may only raise" invariant guarded something
> unreachable. A downgrade attempt is refused with `RULE_SEVERITY_DOWNGRADE_FORBIDDEN`
> (409). Found by building §5.3's rule-set editor against the API and having nothing to
> bind its enable/disable control to.

> **Clarified 2026-11-05 (`RL-2054` row 4, FD-1381).** The read shape is `entries`, not `rules`:
> `GET` and `PUT /datasets/{slug}/rule-set` return a `ValidationRuleSet` whose `entries` each
> embed the whole `rule`, with `enabled` and `severity_override`. The `PUT` *body* is `rules`
> of `rule_id`, `enabled` and `severity_override`. Neither shape has the `rule_version` the
> example printed before this date, and the example above is now the read shape.

### 4.4 Built-in rule catalogue

Rule IDs here are stable and referenced by workflows and by the UI.

**Layer 1 — Structural** (executed against the version's stored `DatasetTableSchema`)

> **Amended 2026-08-15, after an independent audit.** This layer said "executed via the
> stored **pandera** schema", §5.2 declared `compile_pandera_schema(...)`, and §8 tied
> NFR-466's ≤ 2 min budget to pandera's lazy Narwhals backend. **pandera is not a
> dependency of this repository** — it appears in no `pyproject.toml` and no lockfile —
> and the structural checks are implemented directly over Polars in
> `pricing_core.data.validate`.
>
> The code is the right side here. Every `VR-STR-*` rule below is implemented and tested;
> what pandera would have added is schema *serialisation*, and the version already stores
> its schema as a `DatasetTableSchema`. Adopting a second schema system to restate a shape
> `model-schema` already owns would be the "shape defined twice" hazard `CLAUDE.md` §2
> forbids.
>
> `DatasetTable.pandera_schema_ref` (§4.1) is therefore **unset by anything** and is
> superseded rather than removed — field names are permanent for the same reason
> requirement ids are. NFR-466's budget is met without it: 0.1 s for the structural
> layer at 2 M rows, against 120 s.

| Rule | Default severity | Check |
|---|---|---|
| `VR-STR-1` column-presence | fail | Every column declared in the schema exists |
| `VR-STR-2` dtype-match | fail | Each column's Arrow dtype matches the declaration (no silent coercion) *(Amended 2026-10-18, WK-1178, SL-1738, FD-1744, on the maintainer's (by delegation) entry "2026-10-14 12:23:36 BST" (DP-C3 (ii)): it also counts the cells quarantined because of each declared column (`measured.coerced_cells`), violating at its declared severity whether or not the Rule Set carries `reject_rate`; there is no tolerance parameter.)* |
| `VR-STR-3` nullability | fail | Columns declared non-nullable contain no nulls |
| `VR-STR-4` primary-key-unique | fail | Declared primary key is unique and non-null (policy id × exposure period) |
| `VR-STR-5` date-parse | fail | All date columns parsed to `date32`/`timestamp` with no fallback-to-string *(Amended 2026-10-18, WK-1178, SL-1738, FD-1744, on the maintainer's (by delegation) entry "2026-10-14 12:23:36 BST" (DP-C3 (ii)): it also counts the cells quarantined because of each declared column (`measured.coerced_cells`), violating at its declared severity whether or not the Rule Set carries `reject_rate`; there is no tolerance parameter.)* |
| `VR-STR-6` encoding | warn | No mojibake / invalid UTF-8 sequences in string columns |
| `VR-STR-7` allowed-values | fail | Categorical columns contain only values in the declared domain |
| `VR-STR-8` no-unexpected-columns | warn | No columns present that are absent from the schema |
| `VR-STR-9` reject-rate | fail | Quarantined rows ≤ threshold (default 0.1 % of rows read) — FR-32 |

**Layer 2 — Referential**

| Rule | Default severity | Check |
|---|---|---|
| `VR-REF-1` reference-resolve | fail | Every value of a reference-backed column resolves in the pinned Reference Table Version, evaluated as at the declared date column (FR-71) |
| `VR-REF-2` reference-coverage | warn | ≥ X % of reference table keys are exercised by the data (catches a stale or wrong reference version) |
| `VR-REF-3` effective-date-in-range | fail | The declared as-at date lies within the Reference Table Version's covered period |
| `VR-REF-4` cross-table-key | fail | Every `claim.policy_id` exists in `policy_exposure` |
| `VR-REF-5` code-list-drift | warn | New codes present that did not exist in the reference dataset version |

**Layer 3 — Actuarial sanity**

| Rule | Default severity | Check |
|---|---|---|
| `VR-ACT-1` exposure-positive | fail | `exposure_years > 0` for every row |
| `VR-ACT-2` exposure-plausible | fail | `exposure_years ≤ 1.05` per row; annual policies sum to ≈ 1.0 per policy year |
| `VR-ACT-3` exposure-period-consistent | fail | `exposure_end > exposure_start`; `exposure_years ≈ (end − start)/365.25` within tolerance |
| `VR-ACT-4` no-overlapping-exposure | fail | A single `policy_id` has no overlapping exposure intervals |
| `VR-ACT-5` claim-date-in-exposure | fail | `date_of_loss ∈ [exposure_start, exposure_end)` for the linked row (FR-38) |
| `VR-ACT-6` claim-linkage-complete | fail | 100 % of claims link to exactly one exposure row |
| `VR-ACT-7` claim-not-multi-linked | fail | No claim links to more than one exposure row |
| `VR-ACT-8` claim-count-non-negative | fail | `claim_count ≥ 0`, integer |
| `VR-ACT-9` claim-amount-sign | warn | Negative incurred amounts exist only where recoveries/reversals are expected; flagged with counts |
| `VR-ACT-10` severity-outlier | warn | Claims above a configurable threshold (absolute, or a percentile of the peril's own distribution) are flagged for large-loss treatment — never auto-removed |
| `VR-ACT-11` frequency-plausible | warn | Portfolio and per-peril frequency within a configured band (e.g. motor AD 0.02–0.25) |
| `VR-ACT-12` severity-plausible | warn | Portfolio and per-peril mean severity within a configured band |
| `VR-ACT-13` zero-claim-cohort | warn | No factor level with material exposure (> 1 % of total) has exactly zero claims where the prior version had claims |
| `VR-ACT-14` development-maturity | warn | The most recent N months of experience are flagged as immature (IBNR risk) with the configured development pattern; modelling on them without an adjustment is a warning. **This is the platform's only treatment of development** — adjustment itself is out of scope (§1.2, OQ-560), so the warning exists to make fitting on immature periods a visible choice rather than an accident |
| `VR-ACT-15` currency-consistency | fail | All monetary columns share the Dataset's declared currency; no mixed-currency rows |
| `VR-ACT-16` duplicate-claim | warn | No two claims share (policy, date_of_loss, peril, amount) — a classic double-load signature |

**Layer 4 — Distributional / stability** (vs `reference_dataset_version_id`)

| Rule | Default severity | Check |
|---|---|---|
| `VR-DST-1` psi-column | the rule's own severity, at `warn_above` | Per-column PSI against the reference version. **Categorical, ordinal and boolean columns only** — the reference weights come from the Profile's `top_levels`, which numeric columns do not carry. Those weights are **counts**, not exposure — a choice, now that FR-66 makes exposure available per level, and one deliberately not changed in that slice: re-weighting drift would rewrite the meaning of every PSI figure already published. `OQ-566` held the question; it is decided 2026-08-19 (FR-67) — the exposure-weighted basis stays deferred with the exposure-ordered top-20, until a consumer needs one. Nulls are excluded from **both** sides of the comparison; `_level_counts` and `top_levels` must agree about that or the check invents drift on any column containing a null. **Known limitation:** because both sides are capped at the top-20, a reference top-20 that contains a null and a current top-20 that does not are unequal in size after the null is dropped from each — the reference contributes 19 real levels against the current's 20, and the level the reference had to drop to stay at 20 is floored (treated as absent) rather than compared, adding a small PSI term. This is inherent to computing PSI over a top-*N* level set rather than the full distribution; it is not a bug, and is recorded here rather than left for a reader to rediscover |
| `VR-DST-2` new-level | warn | Categorical levels present now, absent in reference |
| `VR-DST-3` vanished-level | warn | Levels with material reference exposure now absent. Corrected 2026-08-19 (FR-66): where no `one_ways` summary is available, the fallback reads `top_levels`' **`exposure_years`**, and drops to `count` only when the version carried no exposure column. It previously used the count *as if it were exposure*, which contradicted this rule's own definition — "levels with material reference exposure" — on every book where count and exposure rank differently. **Corrected again 2026-08-19 (whole-branch review):** the *primary* path — reference weights from `ctx.reference_profile.one_ways`, read before the `top_levels` fallback above is ever reached — carried the same null-coercion defect from the opposite direction. `OneWayRow.level` (`model-schema`) coerces a null level to the string `"None"` and was **not** changed by FR-66, while `LevelCount.level` (the same requirement's new shape) stays nullable and is never coerced. `_level_counts`, which builds the *current*-side set this rule compares against, now drops nulls to match `LevelCount`. Left uncorrected, a reference `one_ways` summary containing a null level always produced the key `"None"`, which the current side could never contain — so `"None"` reported as vanished on every run against a column with a material null share, including a byte-identical re-validation. Fixed by excluding the coerced `"None"` key from the `one_ways`-derived map. **This leaves two sibling shapes in one module treating nulls asymmetrically — `OneWayRow.level` still coerces, `LevelCount.level` does not — and that asymmetry is recorded here rather than resolved**: making `OneWayRow.level` nullable to match is a second shape change (one-way charts and tables read it) and is out of scope for this correction |
| `VR-DST-4` null-rate-shift | warn | Null rate moved by more than X percentage points (a broken feed's clearest signal) |
| `VR-DST-5` volume-shift | warn | Row count against the reference version's row count |
| `VR-DST-6` mean-shift | warn | Numeric column mean moved more than N reference standard errors |
| `VR-DST-7` target-rate-shift | warn | Observed frequency / severity / burning cost moved more than X % vs reference |
| `VR-DST-8` mix-shift-exposure | warn | Exposure distribution across a declared key factor moved (PSI on the exposure weights, not the row counts) |

Every threshold shown here is a default carried by the rule, and changing one authors a new rule version (FR-56).

> **Corrected 2026-08-23 (WK-664 slice-map backlog item 7).** This line read "Thresholds are Rule Set configuration, not code. Every threshold shown is a default." The first sentence was never implemented and §4.3 contradicted it on the same page — `params` and `tolerance` sit on the rule, and a Rule Set entry is declared with exactly `enabled` and `severity_override`. **The code was the faithful side and the spec was the wrong one**, which is why this is a correction and not a change of plan: nothing has to be unbuilt. What a threshold edit costs is now stated where it is charged, in FR-56.

> **Amended 2026-08-15, after an independent audit — a rule carries one severity.**
>
> `VR-DST-1` read "warn at PSI > 0.10, **fail at > 0.25**", and `VR-DST-5` read "total
> exposure or row count, period-adjusted". Neither two-band form is reachable: a
> `CheckOutcome` reports pass or fail against a single threshold, and `_run_one` then maps
> that through the **rule's** static severity. A `warn` rule measuring PSI 0.90 reports
> `warn`; there is no channel by which a check escalates itself.
>
> The spec is the wrong side here, and deliberately so: severity belongs to the Rule Set
> entry, where `01` §4.3 lets a workspace *raise* it under review, and a check that could
> escalate itself would route around that. **Two bands are two rules** — one `warn` at
> 0.10 and one `fail` at 0.25, both in the set — which is also how an actuary sees which
> threshold fired.
>
> `VR-DST-5` is corrected to what it does: row count. Exposure-weighted and period-adjusted
> volume shift is **not implemented**, and is a spec change away from being a new rule
> rather than a silent gap in this one.

### 4.5 Custom validation rule format

Custom rules use the same tagged-union shape (§4.3) with `check` drawn from a fixed
vocabulary — never arbitrary code (governance parity with custom objectives, ADR-705).
The vocabulary is enforced when the rule **runs**, not when it is authored: an unknown
`check` produces an `error` outcome that FR-48 refuses to count as a pass, and the
mandatory dry-run (step 2 below) is what stops it reaching approval.

**The column a check applies to is `target.column`**, not a param. Params configure the
check; the target says where it points. Only `uniqueness` takes a list, because a composite
key is one target with several columns.

| `check` | Target | Params | Meaning |
|---|---|---|---|
| `range` | `column` | `min_inclusive`, `min_exclusive`, `max_inclusive`, `max_exclusive` | Numeric bounds |
| `set_membership` | `column` | `allowed[]`, `case_sensitive` | Value domain (alias of the built-in `allowed_values`) |
| `regex` | `column` | `pattern` | String format. **Unanchored** — a pattern matches anywhere in the value unless it carries its own `^` and `$` |
| `uniqueness` | — | `columns[]` | Key uniqueness (alias of `unique_key`) |
| `not_null` | `column` | `key_columns[]` for the offending sample | Completeness |
| `relationship` | `column` | `left`, `right`, `operator` | Cross-column comparison (`exposure_end > exposure_start`) |
| `expression` | `column` | `expr` (restricted grammar: the `check` profile of `02-modelling.md` §4.6, amended 2026-09-28, OQ-1185), `expect` | Row-level boolean predicate |
| `aggregate` | `column` | `agg` (`sum`/`mean`/`count`/`quantile`/`min`/`max`), `group_by[]`, `quantile`, and a bound: `min`, `max` or `equals` | Group-level assertion |
| `reference_lookup` | `column` | `reference_table`, `as_at_column` or `as_at` | Referential resolution against the **pinned** reference version |
| `distribution_compare` | `column` | `metric` (`psi`/`mean_shift`), plus the delegate's params | Stability vs the reference version |
| `sql` | — | `query` (single `SELECT`, read-only, run in DuckDB against the version's parquet, must return a row count or a boolean), `timeout_s` | Escape hatch for genuinely bespoke checks |

> **Amended 2026-08-15, after an independent audit — this table did not describe the
> implementation, and a rule authored exactly as it read would fail.**
>
> `not_null` and `reference_lookup` were documented as taking `columns[]` and
> `key_columns[]`; both read `target.column`, so a rule written from this page raised
> `KeyError` and became an `error` outcome — which FR-48 correctly refuses to treat as
> a pass, so nothing was silently accepted, but the rule could never run either.
>
> Three params were declared and never read: `distribution_compare`'s `weight_column` and
> `thresholds` (the delegated built-in owns both), and `aggregate`'s `expect` (it takes
> `min`/`max`/`equals`). `aggregate` also implements `min` and `max` aggregations this
> table did not list.
>
> **`metric: ks` is withdrawn.** KS needs the reference column's *values*; FR-54 says
> a distributional rule reads the stored **Profile**, which keeps summaries and not values.
> The check skips it with that reason, which is right — the spec was asking for something
> the design excludes. Reinstating it would mean retaining reference values, and that is a
> different requirement.
>
> `scope.filter`, `scope.skip_on_derived` and `tolerance.max_violating_exposure_fraction`
> (§4.3) have **no reader** in the engine; `create_rule` stores `{}` for both. They are
> retained in the artifact as declared-but-inert and named here so nobody writes a rule
> that depends on them. `affected_exposure_fraction` *is* computed per result.

**Governance of custom rules (FR-50):**

1. Authored by an Analyst or Actuary → `draft`.
2. **Dry-run required** — the rule must execute successfully against at least one existing
   Dataset Version, and the dry-run result is attached to the approval request.
3. Submitted → `review` → approved by an Approver (never the author).
4. `approved` rules are immutable; edits create a new rule version needing re-approval. *(Amended 2026-10-05, `RL-1407`: the dry-run report is an approved rule's approval evidence, so it is immutable too. Attaching a new dry-run report to an `approved` rule is refused with `RULE_VERSION_IMMUTABLE` (409); a `draft` or `review` rule's dry run attaches as before. **Superseded 2026-12-14** by the amendment that follows: a `review` rule's dry run no longer attaches.)* *(Amended 2026-12-14, on the review of #1495 slice 1, per `06` FR-356: a `review` rule's dry run is refused too, with `RULE_VERSION_IMMUTABLE` (409), at the dry-run route before a job is queued and again at the attach, because its approval request pins its dry-run report. Only a `draft` rule's dry run attaches.)*
5. The `sql` check carries extra controls (**OQ-559, decided 2026-08-14**):

   - **Authored by an Admin only** — not by an Analyst or Actuary as in step 1. The
     control that matters is how few people can write one, not how many must approve it.
   - **A single Approver**, as for every other rule. Requiring two was the original
     proposal and was dropped: dual approval on a check nobody may author anyway adds
     ceremony without adding a decision, and ceremony is what turns review into signature.
   - **Gated by the `features.sql_validation_check_enabled` workspace setting, which
     defaults to off** (`07` FR-449). A workspace that never needs the escape hatch
     never carries its risk.
   - Parsed and rejected if it contains anything but a single `SELECT`; executed against a
     read-only DuckDB connection with no filesystem or extension access; subject to a hard
     time budget (FR-48).

   The declarative checks cover the great majority of real rules. This exists for the
   remainder, and is deliberately expensive to reach for. **Revisit after Phase 1** with
   evidence of what it was actually used for — if the answer is "nothing the declarative
   checks could not express", it should go.

### 4.6 `ValidationReport`

```json schema=ValidationReportView
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "dataset_version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "rule_set_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "rule_set_version": 4,
  "job_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "started_at": "2026-08-14T09:12:00Z",
  "finished_at": "2026-08-14T09:14:37Z",
  "overall": "pass_with_warnings",
  "counts": {"pass": 0, "warn": 1, "fail": 0, "error": 0, "skipped": 0},
  "results": [
    {
      "rule_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "rule_slug": "psi-driver-age", "rule_version": 2,
      "layer": "distributional", "severity": "warn", "outcome": "warn",
      "measured": {"psi": 0.148}, "threshold": {"warn_above": 0.10, "fail_above": 0.25},
      "affected_rows": null, "affected_exposure_fraction": null,
      "detail": "Driver age distribution shifted; largest contribution from band 17-21 (+2.1pp).",
      "offending_sample": [{"column": "driver_age"}],
      "acknowledgement": {
        "user_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "at": "2026-08-14T10:02:11Z",
        "justification": "Expected: new young-driver telematics product launched 2026-04."
      }
    }
  ],
  "reference_dataset_version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01"
}
```

> **Clarified 2026-11-05 (`RL-2054` row 5, FD-1381).** `overall` is one of `pass`, `pass_with_warnings`,
> `fail` or `error` (the invariants below). `evidence_blob` is no longer printed: no field carries it and
> FR-49 does not list one. `overall` and `counts` stay, because the authored `validation-report.schema.json`
> requires both, but `GET /validation-reports/{report_id}` does not yet serialise them: they are plain
> properties of the model. That is FD-2090 (working id; owner WK-1178), and until it lands this block is the
> spec's statement and not what the route returns.

> **Amended 2026-11-07 (FD-2090, WK-1178, SL-2088).** The note above is discharged: `GET /validation-reports/{report_id}`
> now returns `overall` and `counts`. The block is the **response**, `ValidationReportView`, and is validated as such
> (`schema=ValidationReportView`); the stored body is `ValidationReport`, the same object without `overall` and
> `counts`, which are derived from `results`, checked against them, and never stored (NFR-469). The example's counts
> now agree with its one result: they were `{"pass": 41, "warn": 3, ...}` beside one `warn` result, which the
> view refuses.

> **Amended 2026-08-26 (W6b-18).** The example previously printed `"offending_sample": []`, which settled nothing about the item encoding (OQ-567, decided 2026-08-26: (b)). The item shape is written out: one object per offending row, property keys are column names, values are the cell value as a string or null — `None` is distinct from `""`. A composite key is one item with several properties. A column-level check emits `{"column": <name>}`.

**Invariants** — `overall` is a function of the rule results alone:
`fail` if any result is `fail`; `error` if any is `error` and none is `fail`;
`pass_with_warnings` if any is `warn` and none is `fail`/`error`; `pass` otherwise.
The transition to `validated` is permitted for `pass` and `pass_with_warnings` only, and
`pass_with_warnings` **additionally requires every `warn` to carry an acknowledgement** —
checked at promotion (FR-46), not baked into `overall`.

> **Amended 2026-08-14 (WK-660).** `overall` previously read *"`pass_with_warnings` iff no
> `fail`/`error` and every `warn` has an `acknowledgement`"*, which had two problems.
>
> It left a state unnamed: a report with three warnings and no acknowledgements yet — the
> state *every* report with warnings is in the moment it is written — was none of the four
> values. Implementing it surfaced this immediately, because the field is `NOT NULL`.
>
> More seriously it made `overall` depend on acknowledgements, which arrive minutes or days
> after the run. A report is an immutable artifact and NFR-469 requires byte-identical
> bodies across runs; a verdict that changes when somebody clicks acknowledge is neither.
> Acknowledgement is a fact *about* a report, recorded beside it and scoped to
> `(dataset_version_id, rule_id, report_id)` by FR-47 — not a fact inside it.
>
> Nothing is lost: the promotion rule is unchanged, because `promote_to_validated` already
> took `unacknowledged_warnings` as a separate argument. `fail` outranks `error` when both
> are present — a definite failure is more actionable than "a rule could not tell", and
> both block promotion identically.

### 4.7 `Profile`

```json illustrative
{
  "id": "uuid",
  "dataset_version_id": "uuid",
  "job_id": "uuid",
  "computed_at": "2026-08-14T09:16:00Z",
  "row_count": 4824356,
  "weight_column": "exposure_years",
  "library_versions": {"polars": "1.9.0", "duckdb": "1.1.1"},
  "columns": [
    {
      "name": "driver_age", "semantic_type": "continuous", "dtype": "int32",
      "row_count": 4824356, "null_count": 412, "null_rate": 0.0000854, "distinct_count": 74,
      "minimum": 17, "maximum": 92, "mean": 43.8, "std": 15.2,
      "quantiles": {"p1": 19, "p5": 22, "p25": 32, "p50": 43, "p75": 55, "p95": 71, "p99": 80},
      "histogram": {"edges": [17, 20.75, 24.5, ..., 88.25, 92], "counts": [...], "exposure": [...]},
      "top_levels": []
    }
  ],
  "one_ways": [
    {
      "column": "driver_age", "banding": "profile_default_deciles",
      "rows": [
        {"level": "17-21", "exposure_years": "82141.20", "claim_count": 9142,
         "claim_amount_minor": 41_882_100_00, "frequency": 0.1113, "frequency_ci": [0.1090, 0.1136],
         "mean_severity": 458_128.42, "severity_ci": [449_200.0, 467_300.0],
         "mean_burning_cost": 50_987.93}
      ]
    }
  ]
}
```

> *(2026-08-18)* The example above has always shown a `histogram`, and so has the committed
> contract; `ColumnProfile` did not carry one until FR-65. **The contract was right and
> the requirement was incomplete** — FR-60 enumerates the statistics and never named
> this one. The example's edges were illustrative, not a specification, and were uneven:
> FR-65 fixes equal-width bins, because two engines must agree and quantile-derived
> edges collapse to duplicates on a low-cardinality column, with each engine deduplicating
> differently. The example above now shows the equal-width edges the requirement mandates.

> *(2026-08-18, Task 6 — `profile.schema.json` generated and compared against `Profile` for
> the first time.)* **The contract's `min`/`max` are renamed here to `minimum`/`maximum`,
> matching the model rather than the other way round.** `min` and `max` are Python
> builtins, `ColumnProfile` has named these fields `minimum`/`maximum` since Phase 1a, and
> every consumer — the validation layer's `_reference_column` reads, `ProfileView.vue` —
> already reads those names. Renaming the model to match a document nobody had compared it
> against would have broken a working consumer to tidy a schema; the example above is
> updated to match.
>
> The same comparison found the contract silent on five fields the model has always
> produced — `id`, `job_id`, `row_count` (on `Profile` and, separately, on each
> `ColumnProfile` — the count `VR-DST-6`'s standard-error check divides by), and
> `library_versions` — now added to the contract. `job_id` and `weight_column` ran the other
> way: the contract declared both and the model carried neither, so `Profile` gains
> `job_id: UUID | None` (matching the `job_id` every other per-Job artifact in this
> repository already carries, per `00` FR-6's `produced_by_job_id`) and
> `weight_column: str = "exposure_years"` (recording, on the artifact itself, which column
> `one_ways` was weighted by). Both are wired from the real profiling path, not left
> decorative: `profile_frame`/`profile_parquet` accept `job_id` and record their
> `exposure_column` argument as `weight_column`, and the worker's `_profile_version` handler
> now passes its own Job's id through — which it had never done, because `JobProgress`
> carried no public accessor for it before this slice added one.
>
> `top_levels`' item shape is a divergence this comparison found and did **not** fix: see
> FR-66.

> *(2026-08-19)* **The example above is corrected to match the model, not the other way
> round.** It had gone on showing FR-64's superseded one-way names — `severity_minor`
> and `burning_cost_minor`, both integer-looking and both `_minor`-suffixed — three commits
> after the rename to `mean_severity` / `mean_burning_cost` landed in `OneWayRow` and in the
> committed contract. `severity_ci` keeps its name: it is the interval *around* the mean
> severity, and renaming an unchanged field to match a neighbour's rename would break
> `ProfileView.vue` for symmetry alone. The values are unchanged in magnitude and now read
> as the floats they are: a mean severity is claim amount divided by claim count, a ratio
> rather than an amount, which is precisely why FR-10's `_minor` suffix had to go.
>
> The example also gained the fields the note above added to the contract — `id`, `job_id`,
> `row_count` on both `Profile` and each `ColumnProfile`, `weight_column` and
> `library_versions`. Three of those are `required` — `Profile.id`, `Profile.row_count` and
> `ColumnProfile.row_count` — so a reader copying the previous example produced an object
> the contract rejects. Enumerating them in prose was not enough: `01`
> §5.3's own audit exists because a Contents column was read and a view was not, and an
> example is read far more often than the paragraph under it.

> *(2026-08-19, found in this slice's closing review)* **FR-64's rename carried the
> field names across and left the types behind — the contract was wrong, and is corrected
> here.** `mean_severity` and `mean_burning_cost` went on `$ref`-ing
> `common/money.schema.json#/$defs/MoneyMinor`, which is `{"type": "integer"}`, in both
> `docs/contracts/schemas/profile.schema.json` and `docs/contracts/schemas/banding.schema.json`;
> `profile.schema.json` additionally typed `severity_ci`'s two interval bounds as integers
> where `banding.schema.json`'s copy of the identical shape typed them as numbers. The
> model has declared all three `float` since Phase 1a. A mean severity of 45812.42 — the
> ordinary case, not an edge one — fails all four declarations, so the published contract
> asserted precisely the rounding FR-64 exists to forbid.
>
> **All five predate this slice**: the divergence is `severity_minor: MoneyMinor` against
> `float | None` at the branch base, inherited rather than introduced, and the rename moved
> it under new names without ever looking beneath them. That is the more useful half of the
> finding, because it says what the *check* was missing rather than what one commit was.
>
> **Nothing compared types.** Every conformance test in `backend/tests/test_contracts.py`
> compared field *names* — `test_generated_and_authored_agree_on_field_names`,
> `test_an_artifact_shape_carries_exactly_what_its_contract_declares`, and even
> `test_the_column_profile_shape_matches_its_contract`, which was written specifically to
> look one level deeper and still compared only the set of property names it found there.
> Names agreeing is a much weaker claim than it reads as, and it is the claim four earlier
> `Banding`/`Grouping` divergences also satisfied. `test_generated_and_authored_agree_on_scalar_types`
> now compares the JSON types the two documents admit, across all six shapes that have both
> a generated and a hand-authored contract, following `$ref`s between files and unwrapping
> `anyOf` so an optional field is read the same way on both sides.
>
> Two limits of that comparison, both deliberate. It ignores `null`, because the generated
> contracts mark every `X | None` nullable and the authored ones mark almost none — a
> uniform difference of idiom worth reconciling on its own, not inside a test aimed at
> integer-for-a-float. And it compares only paths present on both sides, so it says nothing
> about `top_levels`, where the two documents disagree on *structure* rather than type;
> that one stays FR-66's, recorded with an owner rather than suppressed by an
> exemption list here.
>
> The non-obvious mechanism, which cost the first version of the walker its teeth:
> **Pydantic emits a fixed-length tuple as `prefixItems`, not `items`.** A walker reading
> only `items` is silently blind to every tuple field in every contract — `severity_ci`
> among them — and reports success. It passed with the bounds deliberately typed as
> integers, which is how the blindness was found.
> `test_the_type_comparison_reaches_the_one_way_row` names the three paths rather than
> counting them: a threshold expressed as a fraction of the walker's own output moves out
> of the way of the defect it is meant to catch, since a walker that stops descending
> shrinks the numerator and the denominator together.

> *(2026-08-19)* **Null levels stopped being coerced, and three checks changed verdicts as a
> result.** Both engines previously wrote `str(level)`, so a genuine null became the literal
> level name `"None"` — indistinguishable from a real level called "None", and reported as
> one. `LevelCount.level` is `str | None` and the value now passes through, ordered NULLS
> LAST by both engines. The consequence reaches further than the shape: a null cannot key a
> `Mapping[str, float]`, so **`VR-DST-1`'s PSI, `VR-DST-2` and `VR-DST-3` all now exclude
> nulls from both sides**. This *moves published numbers* — a column carrying nulls scores a
> different PSI than it did, and a column that had nulls in the reference and none now no
> longer reports `"None"` as a vanished level. Both changes are corrections: the old
> behaviour reported a phantom level and double-counted a signal that **`VR-DST-4`
> null-rate-shift** already owns and the catalogue itself calls "a broken feed's clearest
> signal". Said here rather than left to a changed dashboard to explain.

### 4.8 `ReferenceTable` / `ReferenceTableVersion`

A **table** declares what it is keyed by; a **version** holds effective-dated rows.

```json illustrative
{
  "table": {
    "slug": "ons-postcode-directory",
    "key_columns": ["postcode_outcode"],
    "payload_columns": ["rating_area", "urbanity", "region"],
    "latest_published_version": 7
  },
  "version": {
    "slug": "ons-postcode-directory",
    "version": 7,
    "status": "published",
    "row_count": 2987,
    "covers_from": "2026-04-01",
    "covers_to": null,
    "source_note": "ONS NSPL Feb 2026 release, aggregated to outcode."
  },
  "row": {
    "key": "SW1A",
    "payload": {"rating_area": 12},
    "effective_from": "2026-04-01",
    "effective_to": null
  }
}
```

**Invariants** — for a given key, validity intervals `[effective_from, effective_to)` across
versions must not overlap (FR-69), enforced by a PostgreSQL exclusion constraint. The
interval is **half-open**: a row ending on a date does not cover that date, which is what
lets consecutive versions abut without overlapping.

**Lifecycle: `draft → published`.** A version is loaded whole into `draft` and made
pinnable by publishing it. Validation and rating resolve a **published** version by id and
never "the latest" (FR-70); a lookup against a table with no published version is
refused with `REFERENCE_VERSION_NOT_PINNED` rather than falling back.

> **Amended 2026-08-15, after an independent audit.** The example above described one flat
> artifact carrying `effective_from`/`effective_to`/`blob`/`status: "approved"`, and the
> word "publish" appeared nowhere in this document. What was built is relational — table,
> version, and per-row intervals under the exclusion constraint — with **no blob**, and a
> `draft → published` lifecycle realising FR-70's "independently approvable".
>
> The code is the right side: per-row intervals are what the exclusion constraint can
> enforce, and a blob could not be. The gap was that the lifecycle existed in the
> implementation, in the database and in two API routes while being declared in no spec —
> which meant the endpoint audit, comparing §5.1 against the contract, reported a complete
> surface. **An endpoint missing from both is invisible to it.**

### 4.9 `DatasetLineage`

*(Added 2026-08-23, WK-664 slice-map backlog item 6. Not a new capability — FR-75 has
required this since Phase 0, and the response was the only documented `01` response with no
§4 subsection, which is how it stayed an untyped `dict[str, Any]` through six slices.)*

```json schema=DatasetLineage
{
  "version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "built_from": {"parent_version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "operation": "sample", "parameters": {}},
  "depends_on_this": {
    "derived_versions": [{"version_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "version": 3, "operation": "split"}],
    "models": [{"model_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "slug": "motor-freq-2026", "status": "approved"}],
    "rating_versions": [],
    "monitoring_baselines": []
  }
}
```

**Invariants.**

- **Every field is present in every response**, so a client renders one shape. A direction
  filter empties the arm it excludes rather than omitting it: `direction=up` returns
  `depends_on_this` with four empty arms, `direction=down` returns `built_from: null`. A
  key that appears and disappears is a second shape, and the generated client has to be
  told about both.
- **`rating_versions` and `monitoring_baselines` are declared and always empty**, until `03`
  and `05` exist to fill them. This is FR-207's declared-and-unbuilt state, and it
  carries the owner that requirement asks for: **`rating_versions` is WK-669's** (the Rating
  Version contract) and **`monitoring_baselines` is WK-687's** (monitors and baselines).
  Declaring them now is deliberate — FR-75 names all three downstream kinds, and a
  blast radius that silently omits two of them reads as a blast radius of one.
- **The response is assembled where the modules meet, not inside the `DATA` service.**
  `00` DEP-1 orders the build `PLAT → GOV → DATA → MODEL → RATE → OPT/MON` and forbids a
  module importing from its right, so the `DATA` service cannot query Models: it owns
  `built_from` and `derived_versions`, and each downstream arm is supplied by the module
  that owns that table. This is the one design constraint the shape imposes, and it is
  stated here because the obvious implementation — a `select(ModelRow)` beside the dataset
  queries — is the one DEP-1 refuses.
- The shape lives in `model-schema` and is generated into the contract like every other
  response (`CLAUDE.md` §2, FR-451). Nothing here is a new obligation; it is the
  standing one, applied to the response that escaped it.

---

## 5. Interfaces

### 5.1 REST API

| Method | Path | Purpose | Permission |
|---|---|---|---|
| `POST` | `/api/v1/sources` | Register a Source (FR-26) | `dataset:write` |
| `GET` | `/api/v1/sources` | List sources (credentials redacted) | `dataset:read` |
| `POST` | `/api/v1/sources/{id}/preview` | Read first N rows + inferred schema without creating a version. Body capped by `07` FR-450's request-body limit (`413` `PAYLOAD_TOO_LARGE`); an `.xlsx` is also bounded by FR-2188 (`413` `REJECT_RATE_EXCEEDED`, `422` `SCHEMA_INFERENCE_CONFLICT`, `503` `UPLOAD_READ_BUSY`). | `dataset:write` |
| `POST` | `/api/v1/datasets` | Create a Dataset (metadata + data dictionary) | `dataset:write` |
| `GET` | `/api/v1/datasets` | List / filter datasets, each with `latest_version`, `latest_version_status` and `last_validated_at` (FR-55). *(amended 2026-08-25, W6b-3: **and `last_validated_version`.** FR-55's own 2026-08-23 amendment records that it landed as three derived fields rather than two — "the list states which" cannot be satisfied by a bare date — but this row was written when the decision named two and was never brought forward. The endpoint has served four since W32-3. Code and published contract were right; this row was the stale side.)* | `dataset:read` |
| `GET` | `/api/v1/datasets/{slug}` | Dataset detail incl. `latest_version`. *(amended 2026-08-25, W6b-3: **and `latest_version_status`, `last_validated_at`, `last_validated_version`.** The detail route runs the same two aggregates the list does, over one id, deliberately — `backend/src/app/api/datasets.py` states why: "a detail page that showed nothing where the list showed a date would be its own defect (FR-55)". So it serves the same derived set, and this row named one of four.)* | `dataset:read` |
| `PUT` | `/api/v1/datasets/{slug}/dictionary` | Update the Data Dictionary (audited) | `dataset:write`, scoped to the named Dataset |
| `PATCH` | `/api/v1/datasets/{dataset_id}` | Change the owner — Admin or the current owner, audited as `dataset.owner_changed` (FR-82) | `dataset:read`, and the caller is the current owner or holds `admin:manage_roles` (FR-82) |
| `GET` | `/api/v1/datasets/{slug}/versions` | Version timeline, newest first, cursor-paginated | `dataset:read` |
| `POST` | `/api/v1/datasets/{slug}/versions` | **202** Start an Ingestion Run → Job (FR-27). **Amended 2026-09-28 (WK-1178, the deputy's DP-P1 ruling of that day, #869's ingest finding):** the `blob` digest is accepted only if the caller's workspace can read it by the rule `07` §5.1 states for `GET /api/v1/blobs/{sha256}`: an owner in that workspace references it (a Dataset Version's table, or a Job's `JobResult(kind="blob")`), and no quote-input store does. Any other digest, including one that is not in the blob store at all, is refused with the same `404` a missing blob gets, before a Job exists. `blobs` has no workspace column, so a well-formed digest proves nothing about who may read it. **Amended 2026-10-16 (WK-1178, `SL-1722`, `RL-1724`):** a client obtains an admissible digest through `07` FR-1776: request an upload URL, upload, complete the Blob Upload, and read the digest from the completing Job's result, which is the owner the rule above admits. The client never names a digest before the platform has computed it. | `dataset:write`, and read access to the named blob |
| `GET` | `/api/v1/datasets/{slug}/versions/{version}` | Dataset Version detail | `dataset:read` |
| `PATCH` | `/api/v1/datasets/{slug}/versions/{version}/schema` | Correct the inferred schema while `draft` (FR-29) | `dataset:write` |
| `GET` | `/api/v1/dataset-versions/{id}` | Dataset Version detail **by id** — the resource the nine routes below hang off | `dataset:read` |
| `POST` | `/api/v1/dataset-versions/{id}/validate` | **202** Run validation → Job (FR-42) | `dataset:validate` |
| `GET` | `/api/v1/dataset-versions/{id}/validation-reports` | Report history | `dataset:read` |
| `GET` | `/api/v1/validation-reports/{id}` | Full report | `dataset:read` |
| `POST` | `/api/v1/validation-reports/{id}/results/{rule_id}/acknowledge` | Acknowledge a warn, with justification (FR-46) | `dataset:acknowledge_warning`, scoped to the Dataset |
| `POST` | `/api/v1/dataset-versions/{id}/transition` | `{"to": "validated" \| "archived"}` — enforces §4.6 invariants | `dataset:validate` |
| `GET` | `/api/v1/dataset-versions/{id}/profile` | Profile artifact (FR-60) | `dataset:read` |
| `GET` | `/api/v1/dataset-versions/{id}/one-ways?column=` | One-way summary for a column (FR-61) | `dataset:read` |
| `GET` | `/api/v1/dataset-versions/{id}/compare?against={id}` | Profile comparison / PSI (FR-63) | `dataset:read` |
| `POST` | `/api/v1/dataset-versions/{id}/derive` | **202** A declared derivation (FR-73). Only `split` is materialised; the Job fails with `DERIVATION_NOT_MATERIALISED` for the rest (FR-78) | `dataset:write` |
| `POST` | `/api/v1/dataset-versions/{id}/splits` | **201** Record a named split over parts already derived (FR-76) | `dataset:write` |
| `GET` | `/api/v1/dataset-versions/{id}/splits` | Splits recorded on this version, for a Model Spec to cite (FR-76) | `dataset:read` |
| `GET` | `/api/v1/dataset-versions/{id}/lineage?direction=up\|down` | Lineage graph (FR-75), shaped by §4.9. *Typed 2026-08-23 (backlog item 6): the handler returned `dict[str, Any]`, so the contract published an untyped object and the generated client type was `Record<string, unknown>` — a hand-shaped response in a repository whose first architecture rule is that shapes are not hand-written. Three code defects go with it, owner `W6b-13`: the `direction` filter tests for `descendants`/`ancestors`, keys nothing has ever produced, so it filters nothing; `depends_on_this` is a flat list today and becomes §4.9's named object, which is a breaking wire change that is safe only because `getLineage` is exported and called by no view; and the existing FR-75 test reads `upstream["built_from"]["parent_version_id"]` and iterates `depends_on_this` as a list, so it does not survive the typing and must be rewritten in the same commit — it is the only FR-75 evidence marker the coverage script sees.* *Reassigned 2026-08-25 (WK-664 decision maker, slice-map P3): the lineage work and the three defects named above move from `W6b-13` to `W6b-12` — the clause above names the remainder as it stood on 2026-08-23 and is kept verbatim rather than rewritten. Two clarifications travel with the reassignment: `DatasetLineage` is spec-only — §4.9 is its definition, and no wire shape exists to hand-write — and typing the handler is `W6b-12`'s primary work, not a fourth defect.* | `dataset:read` |
| `GET` | `/api/v1/dataset-versions/{id}/rejected` | Quarantined rows (paged) (FR-32) | `dataset:read` |
| `GET` | `/api/v1/validation-rules` | The workspace's rules, cursor-paginated and filterable by `builtin` — §4.4's catalogue and the workspace's own (FR-68) | `dataset:read` |
| `POST` | `/api/v1/validation-rules` | Create a custom rule → `draft` (FR-50) | `dataset:write` for a declarative check; `admin:manage_settings` instead for a `sql` check (§4.5 step 5) |
| `POST` | `/api/v1/validation-rules/{id}/dry-run` | **202** Execute against a chosen version. A rule in `review` or `approved` is refused with `409` `RULE_VERSION_IMMUTABLE` before a job is queued (§4.5 step 4; `06` FR-356) *(added 2026-12-14)* | `dataset:write` |
| `POST` | `/api/v1/validation-rules/{id}/submit` | Submit for approval | `dataset:write` |
| `POST` | `/api/v1/validation-rules/{id}/approve` | Approve a rule in review — never its author (§4.5 step 3) | `approval:decide` |
| `GET` | `/api/v1/datasets/{slug}/rule-set` | Read the Rule Set | `dataset:read` |
| `PUT` | `/api/v1/datasets/{slug}/rule-set` | Replace the Rule Set (creates a new rule-set version); a named reference version is checked (FR-57) | `dataset:write`; and, when `reference_dataset_version_id` is given, dataset:read on the Dataset the referenced Dataset Version belongs to, checked in the service and not by the route (FR-57, *added 2026-11-24*) |
| `POST` | `/api/v1/reference-tables` | Declare a Reference Table (`admin:manage_settings`) | `admin:manage_settings` |
| `GET` | `/api/v1/reference-tables` | List declared Reference Tables | `dataset:read` |
| `POST` | `/api/v1/reference-tables/{slug}/versions` | Load a new Reference Table Version (FR-69) | `admin:manage_settings` |
| `GET` | `/api/v1/reference-tables/{slug}/versions` | The version timeline, with each version's covered period | `dataset:read` |
| `POST` | `/api/v1/reference-tables/{slug}/versions/{version}/publish` | `draft → published`; a version is pinnable only once published (FR-70) | `admin:manage_settings` |
| `GET` | `/api/v1/reference-tables/{slug}/versions/{version}/rows?as_at=` | Rows of a **pinned** version, optionally as at a date (FR-70) | `dataset:read` |
| `GET` | `/api/v1/reference-tables/{slug}/lookup?key=&as_at=` | Point lookup for debugging (FR-71) | `dataset:read` |

 *(Added 2026-11-05, `RL-1483` item 1, `SL-2011`: the `Permission` column. Each cell is the permission name(s) from `06` §4.1, `authenticated` or `open`; a row with two methods is one row per method. Cells follow `06` §4.1's `Governs` text and this module's own FRs (FR-82, FR-46, `01` §4.5 step 5).)*

> **Three reference read routes added 2026-08-15 (WK-663).** §5.3 asks the `/reference` view
> for a table list, a version timeline and an effective-date viewer, and §5.1 declared none
> of them: the surface was write-plus-lookup. The endpoint audit compares this table against
> the published contract, so an endpoint missing from **both** read as complete coverage —
> the same blind spot §13 records for requirement markers, one level up.
>
> The rows route always reads the version named in the path and never falls back to the
> latest, because FR-70 is the rule this screen is most likely to teach by example.

> **`GET /dataset-versions/{id}` added 2026-08-15 (WK-661).** Nine routes in this table are
> children of `/dataset-versions/{id}` — validate, transition, derive, profile, one-ways,
> compare, lineage, rejected, validation-reports — and the parent was not among them. The
> only version detail route was `/datasets/{slug}/versions/{version}`, so **anything holding
> a version id and not its dataset slug could not resolve it at all.**
>
> Found by building `02` §5.3's factor workbench, whose route is `/factors/:datasetVersionId`
> and which needs the `dataset_id` a Banding is keyed to. Not a new capability — the same
> resource, addressed by its own id — so it carries no new requirement; it is the row this
> table should always have had.

> **`GET /datasets/{slug}/versions` added 2026-08-15 (WK-663).** §5.3 requires the Dataset
> detail view to render a **version timeline**, and §5.1 offered only `latest_version` and
> per-version detail — so a client had to issue one request per version to draw it, and
> could not show a status without fetching them all. Found by building the view against the
> table.
>
> Newest first and cursor-paginated like every other collection (`00` §5.2): a dataset
> refreshed monthly for ten years has a hundred and twenty versions, and a timeline is read
> from the top.

> **`POST /validation-rules/{id}/approve` added 2026-08-15 (WK-663).** §4.5 step 3 describes
> the step — "submitted → `review` → approved by an Approver (never the author)" — and the
> service enforced it, but §5.1 exposed no route. A rule could be authored, dry-run and
> submitted, and then sat in `review` with no way out; since a Rule Set refuses any rule
> that is not `approved` (FR-50), nothing authored through the API could ever be used.
> Found by walking the chain the rule-set editor needs.
>
> Approval **policies** — quorum, escalation, evidence bundles — remain `06`'s (FR-351, FR-352, FR-353, FR-354, FR-355, FR-356, FR-357, FR-358, FR-359, FR-361, FR-363,
> WK-677). This is the module's own step in the module's own terms, which is what §4.5 states.
>
> **Amended 2026-10-05, `RL-1407` DP-1, DP-2 and DP-3 (WK-1178, the `FD-1356` fix).** The last sentence above is superseded: the approve route is no longer the module's own step. It is a client of `06`'s decision path. It finds the rule's open approval request and records an `approve` decision on it, as `POST /api/v1/approval-requests/{id}/decide` does, so the workspace's Approval Policy (`06` FR-354: approver count, approver roles, evidence) and the separation of duties (`06` FR-353) apply, and the rule reaches `approved` only when its request does (`06` FR-355). A self-approval is refused with `06`'s `SUBMITTER_CANNOT_APPROVE` or `AUTHOR_CANNOT_APPROVE` (`403`), no longer `409`. A rule not in `review`, and a rule in `review` with no open approval request, are each refused with `RULE_NOT_APPROVED` (`409`); the second is put to a decision by submitting a request through `POST /api/v1/approval-requests` (`06` §5.1). `POST /validation-rules/{id}/submit` creates the request (§4.5 steps 2 and 3), and its body carries the change summary `06` FR-352 requires. Both submission routes and both approval routes refuse a rule whose attached dry-run report cannot be read in the workspace, or records an `error` outcome, with `06`'s `EVIDENCE_INCOMPLETE` (`422`): §4.5 step 2 requires a dry run that executed. A `fail` outcome is a run that executed, and is accepted.

**Error codes owned by this module:** `DATASET_NOT_VALIDATED`, `DATASET_VERSION_IMMUTABLE`,
`SCHEMA_INFERENCE_CONFLICT`, `COLUMN_NAME_COLLISION`, `DIRECT_IDENTIFIER_PRESENT`,
`VALIDATION_HAS_FAILURES`, `WARN_NOT_ACKNOWLEDGED`, `ACKNOWLEDGE_FORBIDDEN_ROLE`,
`RULE_NOT_APPROVED`, `RULE_SEVERITY_DOWNGRADE_FORBIDDEN`, `RULE_TIMEOUT`,
`ACKNOWLEDGEMENT_ALREADY_RECORDED`,
`REFERENCE_INTERVAL_OVERLAP`, `REFERENCE_VERSION_NOT_PINNED`, `SOURCE_UNREACHABLE`,
`REJECT_RATE_EXCEEDED` (also an `.xlsx` that expands past FR-2188's limit), `UPLOAD_READ_BUSY` (503, FR-2188: the bounded upload reader's pool is full; carries `Retry-After`), `DERIVATION_NOT_MATERIALISED`, `RULE_VERSION_IMMUTABLE`, `EVIDENCE_INCOMPLETE` (re-raised from `06`).

### 5.2 `pricing-core` interfaces

```python
# packages/pricing-core/src/pricing_core/data/ingest.py     (added WK-660, 2026-08-14)
def normalise_column_name(name: str) -> str                  # FR-30
def normalise_columns(names: list[str]) -> ColumnMapping     # raises on collision
def infer_schema(frame: pl.DataFrame) -> InferredSchema      # FR-29
def partition_rejects(
    frame: pl.DataFrame, *, required_non_null: list[str] | None = None
) -> RejectPartition                                          # FR-32

# packages/pricing-core/src/pricing_core/data/prepare.py
def apply_recipe(
    tables: dict[str, pl.LazyFrame],
    recipe: PreparationRecipe,
    *,
    progress: ProgressCallback | None = None,
) -> PreparationResult:            # .tables, .rejected, .stats
# Amended 2026-10-18 (FD-1744, SL-1738): .rejected is now filled — each quarantined row's source text,
# named by the step that failed it (FR-32); .stats["steps"] gains rows_rejected/rows_removed/rows_added.
# The signature is unchanged.

# packages/pricing-core/src/pricing_core/data/validate.py
def run_validation(
    tables: Mapping[str, pl.DataFrame],
    rule_set: ValidationRuleSet,
    *,
    dataset_version_id: UUID,
    reference_tables: Mapping[str, pl.DataFrame] | None = None,
    reference_frames: Mapping[str, pl.DataFrame] | None = None,
    reference_profile: Profile | None = None,
    exposure_column: str = "exposure_years",
    rule_budget_s: float = DEFAULT_RULE_BUDGET_S,   # 60 s
    progress: ProgressCallback | None = None,
) -> ValidationReport

# packages/pricing-core/src/pricing_core/data/profile.py     (corrected 2026-08-15)
def profile_frame(
    frame: pl.DataFrame,
    *,
    dataset_version_id: UUID,
    one_way_columns: Sequence[str] | Literal["auto"] = (),
    exposure_column: str = "exposure_years",
    claim_count_column: str = "claim_count",
    claim_amount_column: str = "claim_amount_minor",
    job_id: UUID | None = None,
) -> Profile
def profile_parquet(...) -> Profile          # same shape, aggregated in DuckDB (FR-62)
def compare_profiles(current: Profile, reference: Profile) -> ProfileComparison   # PSI etc.
def candidate_rating_columns(columns, *, exposure_column="exposure_years") -> tuple[str, ...]

# packages/pricing-core/src/pricing_core/data/prepare.py     (corrected 2026-08-15)
def explode_period(
    frame: pl.DataFrame,
    *,
    key_column: str = "policy_id",
    start_column: str = "exposure_start",
    end_column: str = "exposure_end",
    exposure_column: str = "exposure_years",
    boundaries: Sequence[date] = (),
) -> pl.DataFrame                        # FR-37
def attach_claims(
    exposure: pl.DataFrame,
    claims: pl.DataFrame,
    *,
    key_column: str = "policy_id",
    loss_date_column: str = "date_of_loss",
    start_column: str = "exposure_start",
    end_column: str = "exposure_end",
) -> AttachResult                        # FR-38

# packages/pricing-core/src/pricing_core/data/expressions.py — the restricted AST that
# compiles a recipe expression to Polars without `eval` (FR-35)
# packages/pricing-core/src/pricing_core/data/reference.py   — effective-dated resolution
```

> **Amended 2026-08-15, after an independent audit.** §5.2 declared `profile_version(...)`
> with a `schema` argument and a `weight_column`, and put `explode_period`/`attach_claims`
> in an `exposure.py` that does not exist. It was amended for `ingest.py` in WK-660 and not for
> the rest, so it described the shape of the code as it was designed rather than as it was
> written. Two modules it never mentioned are listed above.
>
> **Amended 2026-08-27, at WK-664's close (plan review 5, proposal 4.1).** The 2026-08-15
> correction fixed the module names but not these four signatures, which a caller copying
> them could not invoke. The code was right in each case; the spec was the wrong side.
> `run_validation` names `rule_budget_s` (the per-rule budget, default 60 s), not a
> `time_budget_s`, and takes raw DataFrames — `reference_tables` is `Mapping[str,
> pl.DataFrame] | None`, plus a sibling `reference_frames` — with `dataset_version_id` and
> `exposure_column` required. `profile_frame` takes a single `frame`, not a `tables`
> mapping, defaults `one_way_columns` to `()` (auto-selection is opted into), and carries
> the claim-column names and an optional `job_id`. `explode_period` and `attach_claims`
> take column-name kwargs, not `spec:` objects — `ExplodePeriodSpec` and
> `AttachClaimsSpec` do not exist.

All of these are pure: no I/O, no database, `parquet_uris` read through an injected
filesystem object supplied by the caller (ADR-703).

`ingest.py` was added in WK-660. The §5.2 list originally began at preparation, but three
ingestion decisions are deterministic functions of a frame — how a column name normalises,
what the candidate schema is, which rows are unusable — and FR-30 requires the first of
them to be *deterministic and collision-detecting*, which is a property of a function
rather than of a service. Reading the file remains the caller's job; only the decisions
moved.

### 5.3 Frontend views

| View | Route | Contents |
|---|---|---|
| Dataset list | `/data` | Datasets with latest version, status badge, last validated, owner |
| Dataset detail | `/data/:slug` | Version timeline, data dictionary editor, rule set link, lineage graph |
| Version detail | `/data/:slug/v/:version` | Table inventory, row counts, totals, schema viewer, rejected-rows drawer |
| **Validation report** | `/data/:slug/v/:version/validation` | Four layer sections, per-rule outcome rows, measured-vs-threshold, offending sample table, acknowledge dialog with mandatory justification, and a prominent blocked/unblocked banner |
| Profile | `/data/:slug/v/:version/profile` | Per-column cards, histograms, one-way charts with CI bands (ECharts), PSI comparison selector |
| Rule set editor | `/data/:slug/rules` | Rule list by layer, enable/disable, severity override, rule versioning with pre-filled thresholds, custom-rule builder with dry-run. *(Corrected 2026-08-25, W6b-13: this cell read "threshold editing", which FR-56 forbade on 2026-08-23 — a Rule Set entry gains no third override. §4.4 was swept the same day and this cell was not, so the spec specified an operation the spec elsewhere prohibited. The capability is relocated, not withdrawn: a threshold is changed by authoring the rule's next version through FR-50's reviewed path, started from this screen.)* |
| Reference tables | `/reference` | Table list, version timeline, effective-date viewer, lookup debugger |

**Interaction requirement:** the validation view is the module's centrepiece. It must make
"why can I not fit a model on this?" answerable in one screen without scrolling past the
fold: overall banner → failing rules → warnings needing acknowledgement → everything else.

> *(2026-08-19)* **The Profile row's four Contents items are now all four built.** Histograms
> landed with FR-65; per-column cards and the one-way charts with their CI bands were
> built in WK-663; the **PSI comparison selector** was built in the slice that closed this note.
> It reads FR-63's endpoint through `compareProfiles()` — implemented, typed and exported
> with zero callers until then — and bands each column against `VR-DST-1`'s thresholds, so a
> rule's verdict and the screen an actuary is reading cannot disagree about one number.
>
> **Corrected 2026-08-25 (WK-664).** The sentence above justifies the banding by rule-agreement,
> and the banding as built cannot deliver it. `VR-DST-1` carries **`warn_above` only**: the
> 0.25 band belongs to a *second* rule, which the 2026-08-15 amendment on §4.4 created in
> principle — *"two bands are two rules"* — and which is **not in the set** (FR-56's
> build note says so in terms). So `psiBand`'s third band, `"broken"`, reports a `fail`
> severity **no rule in the workspace can emit** — the disagreement this note forbids, in the
> direction that *invents* severity rather than hiding it. The defect is quotable:
> `frontend/src/api/profiles.ts:42` states the struck two-band form as though `VR-DST-1` still
> said it, which is how a struck sentence goes on living.
>
> **Decided 2026-08-25: the screen collapses to two bands and reads its threshold from the
> catalogue.** `list_rules` (FR-68) returns `ValidationRule.params`, generated onto the
> frontend, so no PSI threshold is hard-coded there at all and FR-56's reviewed path
> stays the only way one moves. Sourcing 0.10 while leaving 0.25 a literal was rejected as
> worse than either alternative: it makes one band provably sourced and the other provably
> invented, and the invented one is the severe one. The third band returns with the rule that
> licenses it, owned by whoever mints that rule — **not WK-664's to mint**, because a governance
> rule minted to complete a colour scale inverts the amendment that split the bands, and
> §4.3 keeps severity on the Rule Set entry precisely so a check cannot escalate itself.
>
> **Three things the build settled that this note had left open.** The reference lives in the
> **route query** and not in a Pinia store (**OQ-556**): nothing required the selection to
> outlive a route, and a URL is shareable where a store is not — `frontend/src/stores/` is
> still empty, and the first store waits for state that is genuinely global. A version with no
> stored `profile_id` is **disabled in the picker** rather than offered and then explained,
> because the endpoint answers 404 for it and `DatasetVersion` already carries the answer. And
> `psiBand` now **refuses an absent PSI** at the type level: it answered `"stable"` for `null`,
> which is how an unmeasured continuous column would have rendered as a calm band the moment
> the function gained a caller — the defect this note recorded, fixed at the source rather
> than at the one call site that had it.
>
> **Resolved 2026-08-19 on the Dataset list row above: status badge, last validated, owner.**
> The question of which entity carries them was recorded as OQ-565 rather than picked, and the
> maintainer decided it — **two of the three are projections, one is a field**. `Dataset` gains an
> explicit `owner_id` (FR-82) because no version carries ownership and `06`'s RBAC needs a
> subject; the badge and the date are read off the Dataset's versions by the list endpoint
> (FR-55), so the container never holds a second status that could disagree with
> `DatasetVersion.status`. **Still undelivered, and still WK-664's** — the decision moved the row from
> *unanswerable* to *unbuilt*, which is a different and smaller thing.

---

## 6. Workflows

| Step | Actor | Action |
|---|---|---|
| 1 | Analyst | Registers/selects a Source, previews inferred schema (`POST /sources/{id}/preview`) |
| 2 | Analyst | Confirms or corrects the schema and Preparation Recipe |
| 3 | Frontend → Backend | `POST /datasets/{slug}/versions` → `202` + Job |
| 4 | Worker → pricing-core | `apply_recipe` → parquet written to blob store → Dataset Version `draft` |
| 5 | Worker → pricing-core | `profile_version` runs automatically (FR-60) |
| 6 | Analyst | Reviews profile; triggers `POST /dataset-versions/{id}/validate` |
| 7 | Worker → pricing-core | `run_validation` across four layers → Validation Report persisted |
| 8a | — | Any `fail` → version stays `draft`; the actuary fixes data, recipe, or rule |
| 8b | Pricing Actuary | Each `warn` acknowledged with justification (audited) |
| 9 | Pricing Actuary | `POST /dataset-versions/{id}/transition {"to":"validated"}` |
| 10 | Backend | Emits Audit Event; the version becomes eligible for model fitting (`02-modelling.md`) |

Full journey with screens and decision points: [`WF-698-dataset-to-model.md`](../workflows/WF-00698-dataset-to-approved-model.md).
Rule authoring governance mirrors [`WF-702-custom-objective-lifecycle.md`](../workflows/WF-00702-custom-objective-lifecycle.md).

---

## 7. Cross-module dependencies

### 7.1 This module consumes

| From | What | Why |
|---|---|---|
| `07-platform` | Jobs, blob storage, secrets, scheduling | Ingestion/validation/profiling are Jobs; credentials are secret references (FR-26) |
| `06-governance` | RBAC, approval workflow, audit sink | Acknowledgement role check (FR-46), custom rule approval (FR-50) |

### 7.2 This module provides

| To | What | Contract |
|---|---|---|
| `02-modelling` | `validated` Dataset Versions, profiles, one-way summaries, named splits | Fitting is gated on status (§1.3); one-ways feed the factor workbench (FR-61) |
| `03-rating-engine` | Reference Table Versions | Pinned by Rating Versions for lookup steps (FR-70) |
| `04-optimisation` | Portfolio Dataset Versions | The book that dislocation and optimisation are evaluated over |
| `05-monitoring` | Reference distributions and profiles | The baseline that live drift is measured against (`VR-DST-*` logic is reused) |
| `06-governance` | Dataset lineage and validation evidence | Included in generated model documentation |

### 7.3 Contract notes

- `02-modelling` must never re-derive a one-way summary itself; it reads the Profile
  (FR-62) so that the number in the factor workbench and the number in the validation
  report are provably the same number.
- `05-monitoring` reuses `compare_profiles` rather than reimplementing PSI, so that a drift
  alert and a validation warning use identical maths.

---

## 8. Tech dependencies

| Component | Used for | Notes for `skills-map.md` |
|---|---|---|
| **Polars** | Preparation recipe execution, row-level rules, exposure explosion | Lazy frames; strict dtypes are load-bearing (ADR-707) |
| **DuckDB** | Profiling, one-ways, PSI, `sql` custom checks, comparison queries | Runs directly over parquet; read-only connection for user SQL |
| ~~**pandera (Polars backend)**~~ | ~~Layer-1 structural schemas~~ — **not adopted** (2026-08-15) | The structural layer is implemented directly over Polars in `pricing_core.data.validate`, and the version already stores its schema as a `DatasetTableSchema`. Adopting pandera would restate a shape `model-schema` owns, which is the hazard `CLAUDE.md` §2 forbids; its serialisation is the only thing it would have added. NFR-466's ≤ 2 min structural budget is met without it — 0.1 s at 2 M rows. The research finding (F9) stands as a correct assessment of pandera; the decision went the other way. |
| **Apache Parquet / Arrow** | Dataset Version storage, `decimal128` for money and exposure | Row groups sized for predicate pushdown; explicit schema persisted |
| **Object storage (S3/MinIO)** | Content-addressed parquet blobs (ID-4) | Multipart upload for large versions |
| **PostgreSQL 16** | Version metadata, reports, rule sets, lineage edges | JSONB for report bodies + GIN indexes; exclusion constraint for reference effective dating (FR-69) |
| **Celery + Redis** | Ingestion, validation, profiling, derivation Jobs | Progress callbacks; per-rule time budgets (FR-48) |
| **SciPy** | Poisson/Gamma confidence intervals on one-ways (FR-61) | Exact CIs at low counts, not normal approximations |
| **ECharts + TanStack Table (frontend)** | One-way charts with CI bands; report and rejected-row grids | Virtualised grids for large offending samples |

New skills this spec adds to `skills-map.md`:
DuckDB read-only sandboxing; PostgreSQL exclusion constraints for effective dating;
PSI/KS implementation details; parquet decimal logical types.

---

## 9. Non-functional requirements

| ID | Requirement |
|---|---|
| **NFR-465** | Ingest + prepare 10 M rows × 80 columns from parquet in ≤ 15 min on a 16-core worker; from CSV in ≤ 30 min. |
| **NFR-466** | Full validation of a 10 M-row version with ~50 rules completes in ≤ 10 min; structural layer alone in ≤ 2 min so it can fail fast. |
| **NFR-467** | Profiling a 10 M-row version completes in ≤ 5 min, and its memory **does not scale with row count**: every statistic is aggregated in DuckDB and only aggregates are materialised (see the note below). |
| **NFR-468** | A one-way summary read from a stored Profile returns in < 300 ms (NFR-457); it is never computed on request. |
| **NFR-469** | Validation is deterministic: the same version + rule set version produces byte-identical report bodies apart from timestamps and job ids (FR-11). |
| **NFR-470** | Storage overhead of a Dataset Version is ≤ 1.2× the parquet payload; identical tables across versions are deduplicated by content hash (ID-4). *(Clarified 2026-10-22, WK-1178, SL-1736, PL-1735 DP-3 (b), on the maintainer's (by delegation) entry "2026-10-14 12:07:40 BST" in `to-lead.md`: **the subject is the Dataset Version's own storage** — its parquet tables, its validation reports and its profile — and the bound reads as that total ≤ 1.2× the parquet payload of its tables. The uploaded source file is not counted: it is the promotion Job's blob (RL-1724, O1), not the version's. The deduplication clause reads: a later version whose table is identical to an earlier version's adds no new parquet bytes for that table.)* |
| **NFR-471** | The validation report API returns the summary in < 500 ms for reports with up to 500 rules; offending samples are lazily paged. |
| **NFR-472** | Audit: dataset transitions, acknowledgements, dictionary edits, rule-set changes, and purges each emit an Audit Event with before/after state (FR-7). |
| **NFR-473** | A user-supplied `sql` check cannot read outside the target version's parquet files, cannot write, cannot load DuckDB extensions, and is killed at its time budget (FR-48, §4.5). |
| **NFR-474** | Ingestion of a source that fails mid-run leaves no partially-visible version: version rows become visible only on successful commit. |
| **NFR-2189** | *(Appended 2026-12-06, #2035; FR-2188.)* **Reading a workbook upload does not stall the event loop that serves other requests.** **Budget (proposed for the maintainer's acceptance):** while a workbook of 100,000 rows by 3 columns is read, the longest gap between two ticks of a 5 ms ticker on the serving loop stays **under 100 ms** for the dataset read (the preview route and `ingest_upload`) and **under 1,000 ms** for the rate-table import. **Measured** on one host, by a coroutine sleeping 5 ms in a loop that records the longest gap between its wakeups; each case is run twice and the second is quoted, the rate-table case three times in separate processes. Dataset read (`loopgap-ds-2035.py`, commit `9730b2b52`, a `python -I` process, load1 1.07, output kept, sha256 prefix `7cfd30c5c0c07eb9`): the read of a 100,000 × 3 workbook through the bounded pool, which is the product's path, 6 ms; the same read run on the loop, which the product does not do, 321 ms. Rate-table import (`loopgap-rt2-2035.py`, commit `9730b2b52`, load1 1.15, output kept, sha256 prefix `b274a60ebeff10f4`): the product's whole path, `service.import_preview` with only the database replaced by a stand-in session that returns the stored cells, on a table of 100,000 rows with two keys and a value whose workbook is its own export: 745, 786 and 754 ms; the pricing-core operation run on the loop, which the product does not do, 4,521, 4,366 and 4,498 ms. What remains on the loop in the rate-table figure is the build of the addressed version from its stored cells, which this requirement does not change: measured alone it is about 340 ms to read the cells (part of that is the stand-in's own row building) and about 350 ms to wrap them, about 700 ms in all for 100,000 rows. The rate-table parse itself is off the loop; it is Python code and shares the interpreter lock with the loop. Each ceiling is above the product's measured figure and below the figure of the same work run on the loop, so a read that returns to the loop fails it. Held by `test_a_reader_that_blocks_does_not_stop_the_event_loop` and `test_a_rate_table_parse_does_not_stop_the_event_loop` (blocking stand-ins, gap under 250 ms) and re-measured the same way when the reader or the pool changes. |

> **NFR-467 amended 2026-08-14.** It previously bounded profiling memory at "2× the
> largest column's compressed size". That number is not achievable and was never the
> property worth requiring. Measured on the WK-660 benchmark (`scripts/bench-data.py`), 80
> columns × 2 M rows: the largest compressed column is 15.4 MB, so the old bound was
> 30.7 MB — while a Python process with `polars`, `duckdb`, `scipy` and `pydantic`
> imported occupies 140 MB before it has read a byte. The bound counted the interpreter
> against the dataset.
>
> The property that actually protects the platform is that profiling does not hold the
> data, and that *is* measurable: over a 10× increase in payload (109 MB → 1,092 MB),
> peak RSS above the import baseline moved 113 MB → 236 MB. Sub-linear, so a 10 M-row
> version does not need 10 M rows' worth of memory.
>
> The requirement was met in intent and missed in fact by the first implementation, which
> ran `SELECT *` and handed the frame to the in-memory profiler — 2,278 MB peak on that
> same 1,092 MB payload, and roughly 11 GB at the scale the requirement is written
> against. The parenthetical "DuckDB streaming, not full materialisation" was already in
> the spec; the code did not do it, and no test asked.

---

## 10. Open questions

The rows below are the live record of this spec's open questions; `docs/open-questions.md` is frozen history as of ADR-2136 and is not updated.

| ID | Question |
|---|---|
| **OQ-557** | ~~Should large-loss handling (capping, spreading above a threshold) be a *preparation* step baked into the dataset, or a *modelling* decision applied at fit time? Baking it in makes exposure/claims totals consistent everywhere; applying it at fit time lets one dataset serve multiple capping assumptions.~~ **DECIDED 2026-08-14: a modelling decision, applied at fit time.** A Model Spec carries `loss_treatment` in `spec_hash` so two models differing only in their cap cannot collide, and the Peril Structure reconciles after restoration against uncapped observed data — one validated dataset serves many capping assumptions (FR-127/128). |
| **OQ-558** | ~~Do we support incremental/append ingestion (adding a new month to an existing version) or is every version a full snapshot? Full snapshots are simpler and match immutability; append is far cheaper for a 10-year book refreshed monthly.~~ **DECIDED 2026-08-14: full snapshots for Phase 1; append deferred to Phase 2 under a stated constraint.** Content-addressing already deduplicates unchanged parts, so most of append's saving exists without an append mode at all (FR-27, FR-34). |
| ~~**OQ-559**~~ ✔ | ~~Does the `sql` custom check earn its keep, and if kept, is dual approval the right control or should it be admin-only?~~ **Decided 2026-08-14: kept, Admin-authored, single Approver, behind a workspace flag defaulting to off (§4.5). Revisit after Phase 1.** |
| ~~**OQ-560**~~ ✔ | ~~Where do IBNR / claims-development adjustments live — a preparation step producing developed claim amounts, a modelling offset, or out of scope entirely (user supplies developed data)? `VR-ACT-14` currently only *warns*. |~~ **Decided 2026-08-14: out of scope — the user supplies developed data; `VR-ACT-14` warns about immature periods (§1.2).**
| ~~**OQ-561**~~ ✔ | ~~Should the platform hold the ONS/ABI reference sets as shipped data, given their licensing terms, or only ship loaders and require the user to supply the files? |~~ **Decided 2026-08-14: loaders for every source; rows shipped only under an unambiguous licence; ABI group tables never (FR-72).**
| ~~**OQ-562**~~ ✔ | ~~Nothing in the platform ever sets a Dataset Version to `failed`. `DatasetStatus.FAILED` exists in the enum and in `VALID_DATASET_TRANSITIONS`, and no code path transitions to it — so a version whose first validation fails rests in **`validating`**, which every screen reads as "still running". FR-27 uses `failed` for a broken ingestion run and FR-53 sends a *re-validated* version back to `draft`; the first-failure case was specified nowhere. Found by exercising Phase 1a's exit demo, 2026-08-15.~~ **Decided and delivered 2026-08-15: `failed`** (FR-52). |
| ~~**OQ-563**~~ ✔ | ~~`sample`, `filter`, `join` and `aggregate` derived versions inherit their parent's rows rather than being produced from them — a 1 % sample holds 100 % of them.~~ **DECIDED 2026-08-17: materialise all four, each in the slice that first needs it, and refuse them until then rather than leaving the silent version.** Specified as FR-78 and the refusal delivered the same day; `split` remains the one materialised operation (FR-77). Owner: WK-665 for `sample`; `filter`, `join` and `aggregate` unowned. Raised 2026-08-16 (WK-661). |
| ~~**OQ-564**~~ ✔ | ~~Is `warn` acknowledgement per-rule-per-report the right granularity, or should an actuary be able to pre-approve a recurring known warning for a defined period (with expiry) to avoid acknowledgement fatigue? |~~ **Decided 2026-08-14: per report as FR-47 specifies, plus a pre-fill affordance that still requires an explicit, separately audited act.**
| ~~**OQ-565**~~ ✔ | ~~§5.3 asks the dataset list to display a status badge, a last-validated date and an owner. `Dataset` carries none of the three: status and `validation_report_id` live on `DatasetVersion`, and ownership is only implied by `workspace_id`. Does `Dataset` gain the three fields, or does §5.3 mean the latest version's status and validated-at, plus a workspace-level owner?~~ **DECIDED 2026-08-19: two of the three are projections of the latest versions, one is a new field.** Specified as FR-55 (`latest_version_status` and `last_validated_at`, derived by the list endpoint, never stored) and FR-82 (`Dataset.owner_id`, explicit, not derived from `workspace_id`). Neither is delivered; both are WK-664's, with the trigger named in the requirements. Raised 2026-08-18 (WK-661). |
| ~~**OQ-566**~~ ✔ | ~~FR-60 asks for "top-20 levels by exposure and by count", and the platform produces one list selected by count with `exposure_years` carried per level (FR-66). Should there be a second, exposure-ordered selection, and should `VR-DST-1`'s PSI weight by exposure rather than count? The two are one question — an exposure-weighted PSI over a count-selected level set is meaningless.~~ **DECIDED 2026-08-19: defer both, together, until a consumer needs an exposure-ordered view.** FR-60 amended to say the platform produces one count-selected list; the deferral, its trigger and its unowned status are FR-67. Raised 2026-08-19 (WK-661). |
| ~~**OQ-556**~~ ✔ | ~~§5.3's PSI comparison selector needs somewhere to keep the chosen reference version. §5.3's own note and `docs/roadmap.md`'s Pinia row both predict the frontend's first Pinia store, on the premise that this is "the first piece of Profile state that must outlive a route". Is that premise right, or does the reference belong in the route query?~~ **DECIDED 2026-08-19: the route query (`?against=<version>`), not a Pinia store.** Nothing requires the reference to survive navigation — the premise behind the store prediction does not hold once checked — and the route query costs the first `useRoute`/`useRouter` in the frontend rather than the first Pinia store; `frontend/src/stores/` stays empty. Raised 2026-08-19 (WK-661, the comparison-selector slice). |
| ~~**OQ-567**~~ | ~~**What is an Offending Sample entry — an opaque string or a keyed object?**~~ Raised 2026-08-24 (W32-11), the day `validation-report` first gained a generated side and the two written sides could be compared at all. FR-49 and the §2 glossary both say "primary keys of rows" without choosing an encoding, and §4.6's example prints an empty array, so neither settles it. The model produces an array of `string` — key values joined with `\|` by `_sample` in `pricing_core.data.validate`, with no escaping, `None` rendered as the empty string, and the column names dropped — while this module's own contract declares an array of `object`. The recommendation is the keyed object with its item shape written out, because a sample exists to be traced back to rows and the string form is lossy in three independent ways at that job; it is recommended rather than done because the change spans the validation engine, its tests, the published contract, the generated frontend type and §4.6's example. Options and the full argument are in [`../open-questions.md`](../open-questions.md). Until it is decided, the contract guard's type comparison is pinned at that one path with a companion test that goes red when the pin stops earning its place. Owner: maintainer. **DECIDED 2026-08-26: (b) — the Offending Sample item is a keyed object, the item shape written out** |
| ~~**OQ-568**~~ | ~~**`DatasetVersion` and its published contract disagree on 22 of their 48 paths, and every comparison passes.**~~ Measured 2026-08-24 (W32-11), the day the slug first gained a generated side. Of 26 paths present on both sides none disagrees; the whole divergence is one-sided and so outside what the contract guard compares (`OQ-649`). The contract promises 17 paths the model does not carry — including `slug`, `description`, `created_by`, `updated_at`, `archived_at`, `currency`, `labels`, `parent_id` and `schema_version` — and the model carries 5 the contract does not. Three are the same concept in a different shape: the model holds a scalar `derived_from`, `period_from`/`period_to` and `source_fingerprint` where the contract declares objects carrying provenance the scalars cannot express. The recommendation is to split them — the flat fields are the model catching up to a specification that is ahead of it, the three structural ones are a real shape question about a Phase-1a artifact. Trimming the contract to match the code is rejected outright as deleting the specification to make the tooling agree. Options are in [`../open-questions.md`](../open-questions.md). **Dispositioned, not delivered** against FR-451. Owner: maintainer. **DECIDED 2026-08-26: (c) — 14 flat fields adopt the contract's scalars; derived_from, period_* and source_fingerprint adopt the contract's object forms** |
| ~~**OQ-569**~~ | ~~**`pii_class` cannot express "nobody has classified this column", so the platform's two different silences are both stored and displayed as the affirmative statement `none`.**~~ Raised 2026-08-24 (WK-664). `PiiClass` has five members and `DataDictionaryEntry.pii_class` defaults to `PiiClass.NONE`, while the `semantic_type` field immediately above it is optional; the dictionary is authored rather than inferred, so an unauthored field has no observation behind it. Two silences exist and neither is visible: **(i)** the column has no dictionary entry at all — 21 of 23 `create_dataset` call sites omit `data_dictionary`, including the dataset carrying the Phase 1b exit criterion — and **(ii)** an entry exists but was never classified — `examples/fremtpl2/seed.py`'s `DICTIONARY` describes 13 columns and classifies 1, leaving `driv_age`, `area`, `density` and `region` defaulting to the word `none`. §4's own canonical example at :231-234 does the same thing eleven lines above the sentence that enumerates what `pii_class` may be. The default is **persisted as a positive assertion** — `_dictionary_json` dumps without `exclude_unset`, so the authored/defaulted distinction is destroyed at write time for every row already stored, and the audit chain records the post-default value on both sides. §5.3's dataset detail then renders it as a considered answer beside an honest em-dash for `semantic_type`, and silence (i) is not merely mislabelled but invisible, since the displayed column list is derived from the dictionary's own keys. **No requirement is broken today**: FR-39 and FR-40 are phrased on the positive class, so an unclassified column is outside their scope by their own wording — this is `CLAUDE.md` §0's "a capability not yet specified". Options run from doing nothing, through a sixth `unclassified` enum member or an optional field, to a derived `unclassified_columns` projection in the shape FR-45's `empty_layers` already established; a separate and orthogonal question is whether an unclassified column blocks `draft → validated` under FR-46, warns, or only refuses Factor use. The recommendation is the derived projection plus a warning, on the grounds that only it reaches silence (i) and only it is correct about rows already written, and that the nearest precedent is `update_dictionary` being a replace and not a merge — "a merge would make a removal indistinguishable from an omission" — which is this question decided at the entry level and left open at the field level. Note that :241 states the five values as an exhaustive set and is amended by every option but the first. Options are in [`../open-questions.md`](../open-questions.md). Owner: unowned. **DECIDED 2026-08-26: (d) with (e)(ii) — a derived unclassified_columns, warn and name, do not block; (b) preferred over (c) if stored state is wanted** |
| ~~**OQ-570**~~ | ~~**A validation layer that is present but could not run is indistinguishable from one that passed, and the field written to prevent exactly that cannot see it.**~~ Raised 2026-08-25 (WK-664 docs backlog), while writing FR-57. A Rule Set that enables distributional rules but pins no Reference Dataset Version makes every one of them return `skipped`; `ValidationReport.overall` branches on `FAIL`, `ERROR` and `WARN` and falls through to `PASS`, so a report whose entire distributional layer never ran reads `pass` and `permits_validation` is `True` — the Dataset Version is promotable on checks that did not happen. `empty_layers` cannot catch it, because `covered_layers` is taken from the rule set's *enabled* entries, so an enabled-but-unrunnable layer counts as covered; the docstring's own justification, that silence would let a rule set "lose its whole distributional layer in an edit and look complete", describes this case measured by the very field written to refuse it. FR-45's completeness test is rule-set-side and no report-side analogue exists, and `replace_rule_set` adds no write-path guard. No requirement is broken: FR-48's "an unrun rule is never treated as a pass" is scoped to `error`, which §2's glossary separates from `skipped`, so this is `CLAUDE.md` §0's "a capability not yet specified". Options run from doing nothing, through a derived report-side `unrun_layers` in the shape `empty_layers` already established, to a `SKIPPED` branch in `overall` or a write-time refusal; a separate and orthogonal question is whether an unrun layer blocks `draft → validated` under FR-46 or only warns. The recommendation is the derived projection plus a warning, on the grounds that it needs no migration and is therefore correct about reports already written, that blocking is licensed only by reading FR-48 across a line the glossary draws, and that a write-time refusal fixes one cause where the condition is what governs promotion. Note that this mechanism is already cited inside `OQ-569` as licence for that row's recommendation, and nothing here reopens it. Options are in [`../open-questions.md`](../open-questions.md). Owner: unowned. **DECIDED 2026-08-26: (b), with (e) warn-and-name, do not block; (d) rejected** |
| **OQ-1944** | **OPEN** — **Which role performs role grants and break-glass once an admin API wires `grant_role` and `grant_break_glass`?** Raised 2026-10-26 (working id 8255; owner WK-1178) by the S1a run-3 classification (class A, FLAG), ruled to an OQ on the maintainer's (by delegation) entry "2026-10-26 00:38:27 GMT". Verbatim: “`grant_role` and `grant_break_glass` have no runtime caller today; when an admin API wires them, which role performs role grants and break-glass? Options: (a) the login role gains INSERT/UPDATE on `role_assignments` — the escalation path 22:17:05 refused for tests; (b) the admin API runs those two writes through a separate admin/owner DSN; (c) a SECURITY DEFINER function owned by the owner role, callable by the login role, with the grant audited (FR-44 line). Recommendation: (c), decided at the first slice that wires an admin API; owner WK-1178.” Mirrored in `docs/open-questions.md`. Status: **open** (owner WK-1178). |
| #2118 | **OPEN** — A row maximum for a Reference Table Version load (FR-69), and an upload path for a table larger than one request carries. Until both are stated, `07` FR-450 holds `POST /api/v1/reference-tables/{slug}/versions` to the upload limit; the question is also listed in `07` §10. |
