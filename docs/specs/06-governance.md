# 06 — Governance

**Status:** draft · **Phase:** 0 (specification) · **Module code:** `GOV`
**Prerequisites:** [`00-overview.md`](00-overview.md) §1.4 (actors), §3 (FR-4/7/20).

---

## 1. Purpose & scope

### 1.1 In scope

The controls that make the platform's output defensible to an internal reviewer, an
auditor, or a regulator:

1. **Identity, roles, and permissions** — who can do what, to which artifacts.
2. **Approval workflow** — submission, evidence bundles, review, decision, and the
   separation-of-duties rules that apply to every governed artifact.
3. **Audit log** — the append-only record of every state change that affects a price.
4. **Generated documentation** — model and rating dossiers assembled from persisted
   artifacts, never hand-maintained.
5. **Change control across artifact types** — one consistent lifecycle model, so
   "approved" means the same thing for a Model, a Custom Objective, a Validation Rule, and
   a Rating Version.
6. **Regulatory response support** — reconstructing "what was live on date D, and why" and
   exporting the evidence.

### 1.2 Out of scope

| Not here | Where instead |
|---|---|
| Authentication mechanics (OIDC, sessions, tokens) | `07-platform.md` — this module consumes an authenticated principal |
| The *content* of what is approved | The owning module spec (`01`–`05`) |
| Corporate policy (who *should* be an Approver at a given insurer) | Configuration, not platform logic |
| Legal advice on regulatory obligations | Out of platform; we produce evidence, humans interpret it |

### 1.3 Hard rules

> **R1 — Separation of duties.** The submitter of an approval request can never be its
> approver. This is enforced in the backend, not the UI, and cannot be configured away.
>
> **R2 — The audit log is append-only and complete.** No API, role, or admin operation can
> update or delete an Audit Event. Every governed transition writes its event in the same
> database transaction as the change (FR-7) — if the audit write fails, the change
> fails.
>
> **R3 — Documentation is generated, never authored.** Every figure in a model dossier
> traces to a persisted artifact. Free-text commentary is a distinct, attributed,
> versioned field — never a place where numbers are retyped.
>
> **R4 — Approval requires evidence, and the required evidence is defined per artifact
> type.** An approval request missing its required evidence cannot be submitted, let alone
> approved.
>
> **R5 — Approved state is checked against the chain after the fact.** An artifact in an
> approved state, and a deployment, can be reconciled against the approval request, the
> decisions and the Audit Events the decision path writes (FR-2163). The check is detective
> and read-only; it reports and prevents nothing.

---

## 2. Concepts & glossary

| Term | Definition |
|---|---|
| **Principal** | An authenticated identity acting on the platform: a User or a Service Account (a Consumer System calling the scoring API). |
| **Role** | A named bundle of Permissions. The platform ships the roles of `00` §1.4 and allows custom roles. |
| **Permission** | An atomic `(action, resource_type)` capability, e.g. ~~`model:approve`~~ `approval:decide` *(amended 2026-09-28, `RL-1236` DP-C)*, `dataset:acknowledge_warning`, ~~`rating_version:deploy_prod`~~ `deployment:promote`. *(Amended 2026-09-28, `RL-1232` DP-6: there is one deploy permission, `deployment:promote`, and no per-environment family. Environments are configurable (`07` FR-428), so a per-environment name would make the permission vocabulary that FR-344's custom roles compose from open-ended.)* |
| **Scope** | The subset of artifacts a role assignment applies to: workspace-wide, or restricted to named Datasets, Model Families, or Rating Algorithms (e.g. a motor actuary who cannot approve home pricing). |
| **Governed Artifact** | Any artifact with an approval-bearing lifecycle: Dataset Version, Validation Rule, Model, Custom Objective, Custom Metric, Peril Structure, ~~Rate Table Version~~, Rating Version, Optimisation Run (when cited as evidence). *(Rate Table Version struck 2026-09-28: it has no approval lifecycle and is governed through the Rating Version that pins it. See `03` FR-1186 and OQ-620.)* |
| **Evidence Bundle** | The set of artifact references required for that artifact type (§3.3), resolved and pinned at submission time. |
| **Approval Policy** | The workspace configuration stating, per artifact type and environment, how many approvers are needed, which roles may approve, and what evidence is required. |
| **Approval Decision** | An approve / reject / request-changes act by an Approver, with a ~~mandatory comment~~ comment, mandatory when requesting changes (FR-355) *(amended 2026-10-05, `RL-1522` DP-5)*. |
| **Attestation** | A periodic, recorded confirmation by a named role that a live artifact remains fit for purpose (annual model review). |

---

## 3. Functional requirements

### 3.1 Identity, roles, permissions

| ID | Requirement |
|---|---|
| **FR-342** | Every API call resolves to a Principal. Anonymous access exists only for health checks and the OpenAPI document. |
| **FR-343** | Permissions are checked in the backend on every request against `(principal, permission, resource, scope)`. The frontend hides what a user cannot do; it never *enforces* it. *(Amended 2026-10-22, RL-1848, adopted by the maintainer 2026-10-22 17:21:38 BST with one amendment.)* **Order:** a route's permission check precedes any lookup of an id its path names, so a caller without the permission is refused with 403 whether or not the id exists. **One exception:** where the permission is checked with an **Environment** as the resource (FR-345; `RL-1301` B.2), the Environment is loaded first, and an unknown slug is 404 `NOT_FOUND` for every caller. ~~Environments are deployment-wide (`00` FR-16) and can be listed under `settings:read` (`07` FR-428), so the 404 tells a caller nothing it cannot list. The exception lapses if Environments become per-workspace, or if **any role, built-in or custom, holds an Environment-scoped write permission without `settings:read`**.~~ *(Amended 2026-10-22, SL-1878.)* *(Superseded 2026-12-14 by the premise that follows, on the maintainer's ruling of the same day, #1494: the premise rested on every caller being able to list Environments, which a member who holds no role cannot.)* Environment names are deployment-wide and are not confidential among principals who are members of any workspace in the deployment; an Environment-scoped route answers 404 for an unknown Environment before it checks permission, and a principal that is a member of no workspace is refused (403, `UNAUTHENTICATED`) before the Environment is looked up. A member who holds no role assignment therefore reaches the 404 and so learns whether an Environment name exists; that is accepted, because the names are not confidential among members. The order for a member of no workspace is held by a test. *(Amended 2026-12-14, #1494, on the maintainer's ruling of the same day.)* For a permission held on a named Dataset, the order is FR-345's (its clause of 2026-10-22). |
| **FR-344** | The platform ships the roles from `00` §1.4 (Analyst, Pricing Actuary, Approver, Deployer, Auditor, Admin) with documented default permission sets, and supports custom roles composed from the same permission vocabulary. *(Dated line, 2026-12-11, #1494: `GET /api/v1/roles` and `POST /api/v1/roles` are built, both under `admin:manage_roles`, which the route holds, so a caller without it is refused before anything is read. A custom role has a slug of 2 to 63 characters (`^[a-z][a-z0-9_]{1,62}$`), an optional description and a non-empty list of permissions of the vocabulary; a permission outside the vocabulary or an empty list is a 422, and a slug already in use in the workspace, a built-in slug included, is a 409 `ROLE_ALREADY_EXISTS`, also when two creations of one slug race. A holder of `admin:manage_roles` may list any permission of the vocabulary, including one it does not hold, as decided for grants (#1843): creating a role confers nothing on its creator, because assigning a role is a separate right. One `role.created` Audit Event is written in the same transaction (FR-348). The writer never supplies the role's `created_at`: the database sets it. The list is a cursor page (`00` §5.2) in creation order, the built-in roles first. A role cannot be edited or deleted: an edit changes what every existing assignment confers, and is its own decision.)* *(Dated line, 2026-12-11, #1494, on the maintainer's decisions in #1494 comment 7634429136: a custom role listing an Environment-scoped write (`deployment:promote` or `admin:manage_settings`) without `settings:read` is a 422 naming `permissions`, because the Environment routes answer "not found" before they check the permission, which FR-343 allows only while every role that can write to an Environment can also list them; the set is one constant, held by a test equal to the permissions the platform checks with an Environment as the resource. *(Dated note, 2026-12-14, #1494, on FR-343's amendment of the same day: the rule stays, as a role-design guard: a role that can write to an Environment can also list the Environments. It is no longer FR-343's condition, which now rests on membership, not on listing.)* A custom role may not list `admin:break_glass`, `score:execute` or `score:batch` (a 422 naming `permissions`): the emergency grant has its own rules (FR-349) and no built-in role holds the scoring permissions (FR-347). This fails closed; it is looked at again when the emergency-grant slice and the service accounts of #1979 are planned, and lifting it is a decision recorded there. The refusal is the writer's: the built-in Admin keeps `admin:break_glass`. A built-in slug is reserved by its name, so it is a 409 `ROLE_ALREADY_EXISTS` in a workspace whose built-in roles were never seeded, and the seed stops on a custom role holding a built-in slug. The writer checks the slug with a whole match, so a trailing newline or a look-alike letter is a 422 naming `slug`; the same slug in another workspace is accepted. A permission listed twice is stored once, and the `role.created` event holds the description. The rule that a creator may list a permission it does not hold, decided for grants (#1843), covers creation (point 4 of that comment).)* |
| **FR-345** | Role assignments are **scoped**: workspace-wide, or limited to named Datasets, Model Families, or Rating Algorithms — so a motor actuary cannot approve home pricing without an explicit assignment. *(Amended 2026-10-03, WK-674 Slice 2, `RL-1301` B and `CR-1212` item 4: the list of scopes gains **Environments**, so that a Deployer can be limited to named environments. The scope kind is the `ScopeType` value `environment`, and `scope_id` is the Environment's id. A workspace-wide Deployer still covers every environment. `deployment:promote` is checked with the target Environment as the resource, so a Deployer whose assignment names only `uat` is refused on `prod`.)* *(Amended 2026-10-22, RL-1849, adopted by the maintainer 2026-10-22 17:36:24 BST, as amended 17:38:11 BST.)* **Where a dataset scope reaches.** A `dataset`-scoped `dataset:*` grant is checked with the Dataset as the resource on every route that acts on one Dataset or one of its Dataset Versions, including blob download through an owning Dataset Version. Staging a blob upload (`POST /api/v1/blobs/upload-url` and its completion) binds no Dataset and needs the permission under any scope; the Dataset is checked when the blob is ingested. A route that acts on no particular Dataset — a list, a Job-result blob, a Reference Table — needs a workspace-wide grant (FR-350's closed default). **Reference Tables are not Datasets**: a dataset-scoped grant does not reach them. **Order, for a dataset-scoped check:** the permission is first checked as held under any scope, before any lookup (403 `PERMISSION_DENIED`); the Dataset or Dataset Version is then loaded (404 `NOT_FOUND`); the scoped check follows (403 `SCOPE_DENIED`). It applies to every route this clause scopes, PL-1877's three routes included. **Residual, accepted:** a principal holding the permission on another Dataset can tell an unknown id from an out-of-scope one; revisit if Dataset slugs or ids become sensitive across scopes. *(Amended 2026-10-22, SL-1878, FD-1852; the maintainer 2026-10-22 17:38:11 BST and 18:21:15 BST.)* **Order and count.** The order of checks for a dataset-scoped permission is the clause above (403 `PERMISSION_DENIED`, then 404 `NOT_FOUND`, then 403 `SCOPE_DENIED`). A route-level check that names no resource refuses every scoped grant, which is the failure `RL-1301` B.2 item 2 names, so such a route gates on the permission held under any scope and the handler checks the resource. A 403 at either step is never counted against the management limit; a load 404 is counted, because FR-452 exempts only 401 and 403 (`07` FR-452). *(Amended 2026-10-22, SL-1878, the maintainer 2026-10-22 17:46:43 BST.)* No Phase 2 API creates a scoped role assignment; role assignments ship with WK-676. *(Amended 2026-10-22, SL-1878, the maintainer 2026-10-22 17:46:43 BST.)* The `ScopeType` values `MODEL_FAMILY` and `RATING_ALGORITHM` are declared, not yet enforced; enforcement ships with role assignments (WK-676). *(Added 2026-12-07, #1494: a role assignment names a role of its own workspace. The database holds this rule: `role_assignments (workspace_id, role_id)` is a foreign key to `roles (workspace_id, id)`, and every read that joins an assignment to its role also requires the role's workspace to equal the assignment's.)* **Where an approval's scope reaches.** *(Added 2026-12-07, #1494: the approval decision reads the assignment's scope.)* The role check of an approval decision (FR-354) counts a role assignment only where its scope covers the request's resource: a workspace-wide assignment covers every request, and a scoped assignment covers only its own kind and id. For a `deployment` request, the Environment is the one its Deployment Request targets, read from the Deployment Request row its reference names in the request's own workspace: it chooses the policy entry, and so the approver roles and the approver count, and it is the request's resource. The request's own `environment` column is read for none of these while its Deployment Request exists; a submission with no `environment` stores the target's slug, and a submission whose `environment` names another Environment is refused with 422 `VALIDATION_FAILED` naming `environment`. *(Amended 2026-12-11, #1494: the Environment comes from the Deployment Request, not from the request's `environment` column.)* A `dataset_version` request's resource is the Dataset its reference names in the request's own workspace. A `model`, `custom_objective`, `custom_metric`, `peril_structure`, `rating_version` or `validation_rule` request has no resource that a scope kind identifies, so only a workspace-wide assignment covers it. A `deployment` request whose reference names no Deployment Request in the workspace, and a request whose Environment or Dataset is not found, have no resource either, so only a workspace-wide assignment covers them. A role assigned at an Environment or a Dataset decides within that Environment or Dataset only, and only for a principal who also holds `approval:decide` workspace-wide: until the route that assigns roles lands, the decision routes and `decide` check that permission with no resource. *(Amended 2026-12-07, #1494: the decision still needs `approval:decide` held workspace-wide. The route's permission dependency is unchanged.)* **The assignment route.** `POST /api/v1/role-assignments` accepts the scope kinds `workspace`, `dataset` and `environment`; `model_family` and `rating_algorithm` are refused with 422, declared and not yet assignable, until their identifier is decided. *(Added 2026-12-14, #1494.)* **The route's refusals, in order;** nothing is written before the last step: 403 without `admin:manage_roles`, before any lookup; 422 `VALIDATION_FAILED` for a scope kind not yet assignable, or a `scope_id` that does not fit its kind (a workspace-wide assignment takes none, a scoped one exactly one); 403 for a grant to the caller itself (FR-348); 404 `NOT_FOUND` for a scope that names nothing in the caller's workspace, one answer for an unknown id and for another workspace's Dataset; 403 for a Service Account grantee (FR-347), whether or not it is a member here; 404 `NOT_FOUND` for a grantee who is not a member of this workspace; 404 `NOT_FOUND` for a role that is not of this workspace; 409 `ROLE_ALREADY_ASSIGNED` for an identical live ordinary assignment. *(Added 2026-12-14, #1494, on the review of the route.)* *(Amended 2026-12-14, #1494, on the review of the emergency-grant route: the last step also answers 409 `BREAK_GLASS_ALREADY_ACTIVE` for an identical live emergency grant, by the **Any kind of assignment** clause below.)* **No two identical live assignments.** Two ordinary (not emergency) role assignments with the same workspace, principal, role and scope are never both live. Live means not revoked and with no expiry, or an expiry after the transaction's time: the database's `now()`, the same time the transaction's rows and events are stamped with. An assignment that expires exactly at that time is not live, and the permission read uses the same rule. An expired or revoked assignment does not block a new one. An emergency grant is outside this rule: it is not refused as a duplicate, and a live emergency grant does not block an ordinary one; the emergency grant's own rule (#1980) is a later change. The rule is held in code, in one place: every writer of a role assignment goes through one function, which takes a transaction-scoped lock on the workspace, principal, role and scope and then makes the check, and a census test fails if any other code inserts the row. The one listed exception is the demo seed, which runs as the database owner before the application serves and writes seeded rows; the census lists it by name. A duplicate is refused with 409 `ROLE_ALREADY_ASSIGNED`. *(Added 2026-12-14, #1980, decided 2026-11-22.)* **Any kind of assignment.** No two identical live assignments, whatever kind each is: an ordinary assignment over a live identical emergency grant is refused with 409 `BREAK_GLASS_ALREADY_ACTIVE`, and an emergency grant is refused by FR-349's rule. The code says which kind the live assignment is. The same one function, lock and liveness rule hold it. *(Added 2026-12-14, #1494, on #1980's two decisions of 2026-11-22; the sentence above that puts an emergency grant outside the rule is superseded by this one and left as written.)* **A scoped approver after the route.** The precondition above holds after the route that assigns roles lands: an approval decision still needs `approval:decide` held workspace-wide, so an `approver` assigned at an Environment or a Dataset decides there only with that permission held workspace-wide. Deciding on the scoped permission alone is a later change, with its own plan. *(Added 2026-12-14, #1494, on the maintainer's ruling of the same day.)* |
| **FR-346** | The **Auditor** role is read-everything, write-nothing, including access to the audit log, superseded artifacts, and archived datasets. No role, including Admin, can hide an artifact from an Auditor. |
| **FR-347** | Service Accounts (for Consumer Systems) hold scoring permissions only, scoped to named environments, with credentials issued and rotated per `07-platform.md`. A Service Account can never hold an approval or deployment permission. *(Amended 2026-11-15, #1843: FR-347 and FR-389: a Service Account is never granted a role. `grant_role` refuses any grant to one, and `effective_permissions` ignores a role assignment on a Service Account's id; only the credential's own grants count.)* |
| **FR-348** | Permission changes, role creation/edit, and role assignment are themselves audited and require the `admin:manage_roles` permission. A user cannot grant themselves a permission they do not hold. *(Amended 2026-11-15, #1843, the maintainer's decision, option (A): the last sentence is replaced. A principal cannot grant a role to itself. FR-347 and FR-389: a Service Account is never granted a role, for any role and whoever the granter is; the refusal has its own reason. A granter holding `admin:manage_roles` may otherwise grant any role, including one conferring permissions it does not hold. A refused grant writes no audit event. The accepted cost, in the decision's words: two colluding accounts can defeat separation of duties, and the audit event is the control. No new requirement id.)* *(Added 2026-12-07, #1494: the database also holds the self-grant rule, with its one exception. A `role_assignments` row whose `granted_by` equals its `principal_id` is refused by a check constraint unless it is an emergency grant (`break_glass`).)* *(Amended 2026-12-07, #1494, the maintainer's decision of that date (comment 7481631577): the sentence of the 2026-11-15 amendment "A principal cannot grant a role to itself" reads "A principal cannot grant a role to itself, except an emergency grant (FR-349)". No new requirement id.)* *(Added 2026-12-11, #1494, the maintainer's decision on #2075, ADR-2196: the database holds who granted an assignment and when. The application's database role inserts into `role_assignments` and `roles` on named columns only, never `created_at`, so the database sets the time of every row it writes, and it holds no `UPDATE` on either table. A `seeded` column marks a row the seed wrote as the owner; the application cannot set it. Every assignment has a granter, or is a seeded row that is not an emergency grant, and a check constraint refuses any other. The grant events of an assignment and of an emergency grant carry the assignment's id. No new requirement id.)* *(Dated sentence, 2026-12-11, #1494, point 2 of the maintainer's decisions on custom roles in #1494 comment 7634429136: on `roles` the application's database role inserts neither `created_at` nor `builtin`, which the database fills (`false`), so the application cannot write a built-in role; and a check constraint refuses a role whose slug is not a lower-case letter followed by 1 to 62 lower-case letters, digits or underscores, matched whole (FR-344).)* *(Dated sentence, 2026-12-12, decided by the maintainer, #1494 comment 7644072116: the provenance check is exact. A row is a seeded row, with no granter and not an emergency grant, or it is not seeded and has a granter; a row that is both seeded and granted, and a seeded emergency grant, are refused.)* |
| **FR-349** | **Break-glass** access (emergency elevation) is supported as a time-boxed, reason-required, immediately-notified grant that expires automatically and is prominently flagged in the audit log. *Clause added 2026-11-05 (PL-2059 DP-14 (b)):* **expiry is a read, not a transition.** `effective_permissions` skips an assignment whose `expires_at` is not after now (`backend/src/app/platform/rbac.py:190` to `191`, at the base of SL-2060), so nothing changes in storage at expiry and no state transition exists to audit; the grant's own Audit Event records `expires_at`. `backend/tests/test_rbac.py::test_break_glass_is_time_boxed_and_expires` proves an expired grant confers nothing, and deleting those two lines of `rbac.py` turns it red (LG-2061). **Role revocation is not built on this surface:** `revoked_at` is honoured on read and has no writer (carried, owner the P2 closure record's carry-forward list as `FD-2007`). *(Dated 2026-11-08 (written 09:24:57 GMT), docs batch 24, by the lead, on the maintainer's ruling to-lead "2026-11-08 08:50:28 GMT": the `FD-2007` above is an error at source. The carry this clause describes is `FD-2034`'s C5. The ruling of 2026-11-05 16:39:14 GMT said "as FD-2007", meaning in the manner of FD-2007, the precedent carry owned by the P2 closure record; the clause read that comparison as the id. The text above is left as written.)* *(Added 2026-12-07, #1494, the maintainer's decision of that date (comment 7481631577): the holder of `admin:break_glass` may be the grantee of an emergency grant. Its controls are the ones this requirement names: the reason, the expiry, and the flagged audit event.)* *(Added 2026-12-11, #1494, the maintainer's decision on #2075, ADR-2196: an emergency grant lasts at most 8 hours. Its expiry is after its creation and at most 8 hours after, and a check constraint holds that. The expiry is computed by the database in the same insert, from the same clock as the creation time, so a grant of exactly 8 hours is accepted. No new requirement id.)* **The emergency-grant route.** `POST /api/v1/break-glass` grants one role, workspace-wide, to a member of the caller's workspace, for 1 to 8 hours, with a reason of at most 2000 characters. It answers in this order, and writes nothing before the last step: 403 without `admin:break_glass`, before any other check, through the route and in `grant_break_glass` alike *(amended 2026-12-14, #1494: a body that is not JSON at all is refused with 422 before it, by the framework, as on every route)*; 422 for a window or body out of bounds; 403 for a Service Account grantee (FR-347), with the text of an ordinary grant's refusal; 404 for a grantee who is not a member of the workspace, with no row, no event and no log line; 422 for a blank reason (`BREAK_GLASS_REASON_REQUIRED`); 404 for an unknown role; then the grant. *(Order amended 2026-12-14, #1494: the Service Account and membership checks are the route's, made before `grant_break_glass` checks the reason and the role, the shape of FR-345's role-assignment route, so a blank reason to a non-member is the membership's 404. `grant_break_glass` keeps its own Service Account refusal, with the same 403, for a direct caller.)* Until alerting (#1517) exists, the `break_glass.granted` Audit Event is the notification this requirement names: it carries the reason as its justification and the assignment's id and expiry. *(Added 2026-12-14, #1494, the emergency-grant slice's plan, accepted.)* **One live emergency grant of a role.** An emergency grant is refused when the principal holds the same role live at the same scope by any assignment: by an emergency grant with 409 `BREAK_GLASS_ALREADY_ACTIVE`, whose detail gives the live grant's expiry and nothing else, and by an ordinary assignment with 409 `ROLE_ALREADY_ASSIGNED`, since there is nothing to elevate. One elevation is one audited act with one window: nothing extends a window, and a longer emergency is a new grant after the first has expired. An assignment of the role at another scope does not block, and neither does an expired one. The rule is FR-345's, held by the same function. *(Added 2026-12-14, #1494, on #1980's two decisions of 2026-11-22.)* |
| **FR-350** | **Identity and role membership are the identity provider's; artifact *scope* is the platform's.** (OQ-634, decided 2026-08-18; **Phase 3**.) An IdP group maps to a platform Role by configuration (`07` FR-390), so a leaver removed from the group loses platform access without anyone here remembering to act — which is the requirement large insurers actually impose, and the one a platform-authoritative model quietly fails. **Scope (FR-345's dataset, model-family and rating-algorithm restrictions) is assigned in-platform and never inferred from a group**, because scope names artifacts that exist here and nowhere else: an IdP administrator cannot express "motor-* but not household-*" against objects their directory has never heard of, and a mapping that pretended otherwise would silently widen access whenever a new model family was created. The two halves fail differently on purpose: a group that maps to no Role grants **nothing** (FR-390), and a principal whose Role is granted but whose scope is unassigned holds the role's permissions over **no artifacts** rather than over all of them. Both defaults are closed, and the second is the one an implementation gets wrong. |

### 3.2 Approval workflow

| ID | Requirement |
|---|---|
| **FR-351** | The approval lifecycle is uniform across artifact types: `draft → review → (approved \| changes_requested \| rejected)`. Post-approval states (`live`, `superseded`, `retired`) belong to the owning module but are governed by the same audit rules. **Clause added 2026-09-28 (WK-1178), on the deputy's decisions by delegation of that day (the approval status bypass, recorded in #855's approval-bypass finding): only a version in its type's reviewable state can be put to a decision.** The reviewable state is `review` for `model`, `custom_objective`, `custom_metric`, `peril_structure`, `validation_rule` and `rating_version`, and `validated` for `dataset_version`, whose lifecycle has no `review` state. `POST /approval-requests` refuses any other state with `APPROVAL_SUBJECT_NOT_IN_REVIEW` (409), naming it, because a version reaches its reviewable state only through its owning module's own path, where that module's gates run; and the decision hooks refuse it again on the row they hold locked. A hook moves the version only once the request is decided, as FR-355 says: nothing while it is still in review, the approved state on approval, and the returned state on a rejection, a request for changes or a withdrawal; its Audit Event's `before` is the row's real prior state. `peril_structure`, `validation_rule` and `dataset_version` have no decision hook: approving one records the governance decision and does not move the version's row. **Amended 2026-10-05, `RL-1407` DP-1 (WK-1178, the `FD-1356` fix):** `validation_rule` now has a decision hook. A decision on a validation rule's request moves the rule as FR-355 says: `approved` on approval, and `draft` on a rejection, a request for changes or a withdrawal. Before it writes `approved`, the hook refuses a rule whose attached dry-run report cannot be read in the workspace, or records an `error` outcome, with `EVIDENCE_INCOMPLETE` (FR-363). The sentence of this requirement that names the types with no decision hook now holds for `peril_structure` and `dataset_version` only. `01`'s `POST /validation-rules/{id}/approve` records its decision through this path and moves nothing itself. *Clauses added 2026-11-05 (PL-2059 DP-12, DP-13):* an Approval Request is created in `review`, so `draft → review` and `changes_requested → draft` are not edges of `VALID_APPROVAL_TRANSITIONS`; the return to `draft` is the artifact's. **The sentence above that says `peril_structure` has no decision hook is stale:** `peril_structure` has one (`perils.apply_approval_decision`, called at `backend/src/app/api/approvals.py:566` and tested at `backend/tests/test_api_approvals.py:1051` to `1053`, FD-1456), and a non-approval returns the structure to `reconciled`. `dataset_version` has no hook, so that half stands. *(Clause added 2026-11-16, #1907.)* A rating version in a status after approval (`live`, `retired`) is held as an approved one is: the approval guard requires the decided approval request for its reference, whatever the write form. A decided approval request's decision (`status`, `decided_at`, `withdrawn_reason`) changes only along the state machine's own edges: `review` to `approved`, `rejected` or `changes_requested` with `decided_at` set and no `withdrawn_reason`; `review` to `withdrawn` with `decided_at` set and a non-empty `withdrawn_reason`; and `approved` to `withdrawn` with `decided_at` unchanged and a non-empty `withdrawn_reason`. Withdrawing the request of an approved rating version is refused with `APPROVAL_SUBJECT_NOT_IN_REVIEW` and moves nothing: the request stays approved and the version stays approved. *(Added 2026-11-21, #1907.)* A rating version in `draft` whose reference has an approved approval request is held: no column and no status of it changes, and it never moves to `approved` or `live`. The database refuses it (`01` FR-44). |
| **FR-352** | Submission requires: a complete Evidence Bundle (§3.3), a change summary, and a completed checklist for that artifact type. Missing items block submission with a field-level explanation (R4). *(Added 2026-12-14, #1495 slice 1: the checklist limb.)* A policy entry lists its checklist items, each a short `key` and a `label`, with keys unique within the entry (§4.2). A submission answers by key: `checklist` is a list of answers, each a `key` and `checked`. `approvals.submit` checks the answers after it finds the policy entry. An item with no answer, or an item answered `checked: false`, is refused with 422 `CHECKLIST_INCOMPLETE` and a field error on `checklist` that names each such key, never its label. An answer for a key that the entry does not list is not refused. An entry with no items asks nothing, and no entry of the default policy lists one. **Until the module submit routes carry a checklist, they fail closed.** On its module route, an artifact type whose entry lists items is refused, and the refusal names each missing key. Until a type's own submit route carries the checklist, an entry that lists items makes that type unsubmittable: `POST /api/v1/approval-requests` takes only a version already in review (FR-351), and only the type's own route moves it there. A Dataset Version is the exception: it has no submit route of its own, and the general route, which passes the submission's checklist, submits it. This is a stated limit, not a design change; the module routes gain `checklist` in a later change. The Evidence Bundle limb is not changed by this. *(Added 2026-12-14, on the review of #1495 slice 1, ruled by the maintainer: duplicate answers and the strict boolean.)* An answer list that carries one key twice is refused with 422 `VALIDATION_FAILED` and a field error on `checklist`, naming that key, whether or not the two answers agree. `checked` is the JSON boolean: an answer whose `checked` is a string or a number is refused with 422. *(Added 2026-12-14, on the review of #1495 slice 1, ruled by the maintainer: a bound on both lists.)* A policy entry lists at most 100 checklist items, and a submission carries at most 100 answers; a longer list is refused with 422 by its shape (`TOO_LONG` on the submission's `checklist`), before any check reads it. *(Added 2026-12-14, on the review of #1495 slice 1, ruled by the maintainer: the refusal codes, the order and the record.)* The registered code is the refusal's: an incomplete checklist, an item missing or answered `checked: false`, is `CHECKLIST_INCOMPLETE` (422); a malformed answer list, a key answered twice or an answer of the wrong type or shape, is `VALIDATION_FAILED` (422). A key, in an item and in an answer, is at most 64 characters and has the item key's pattern (§4.2); an answer outside it is `VALIDATION_FAILED`. On `POST /api/v1/approval-requests` the artifact is resolved before the checklist is read, so a version that does not exist (FR-386, 404) or is not in its reviewable state (FR-351, 409) is refused for that, and the refusal does not list the entry's keys. The submission's Audit Event records what was attested: `checklist_answers`, each answer's `key` and `checked` in the order sent, and `checklist_item_keys`, the entry's item keys as they stood at submission. Unlisted answers are recorded as sent: an answer for a key the entry does not list is not refused, so what a submission can put in the event is at most 100 keys, each bound by the pattern and the 64 characters. Nothing else of the checklist that the submitter wrote is recorded there. A refused submission records no event. |
| **FR-353** | **Separation of duties**: the submitter cannot approve, and where two approvals are required they must be distinct Principals (R1). Enforced in the backend. **Amended 2026-09-28 (WK-1178), on #856's DP-A and the deputy's decisions by delegation of that day, the second refining the first: neither the submitter nor the Author of an artifact version may decide on it — approve, reject or request changes — exactly as R1 bars the submitter.** The **Author** is the actor of the version's **creation Audit Event** (`00` §2.5), one definition for all seven approvable types — `model` (`model.reserved`), `custom_objective`, `custom_metric`, `peril_structure`, `validation_rule`, `dataset_version` and `rating_version` (`<type>.created`). For a `model` the creation event is `model.reserved`, not `model.fitted`: the Author is **whoever reserved the version**, and the fit that follows is not authorship. The audit trail is the governance record of who did what, so it is the one source: four of the seven carry no author column, and where one exists (`created_by` on `rating_version` and `dataset_version`, `authored_by` on `validation_rule`) it is a copy that a test holds equal to the event's actor, never a second source the check reads. The check refuses any decision by the Author with `AUTHOR_CANNOT_APPROVE`, after R1 and before the permission for R1's own reason; and it **fails closed** — a version with no creation Audit Event is refused with `APPROVAL_AUTHOR_UNRESOLVED`, never approved unchecked. A built-in validation rule is seeded `approved` with no creation event and so cannot be put through an approval request, which is correct: it was reviewed in the specification. The reason for the widening: the coarse write rights of #856's DP-A let one person author a version that someone else submits, and the submitter-only rule then let that person approve it. **Scope limit: the Authors of the components a version pins** — a rate table version's or a model version's creator, reaching approval inside a Rating Version — **are not covered here.** That is the harder maker-checker question and is carried to **WK-677**, this requirement's owner, as a named carry with #855's approver ≠ author finding; it sits beside `03` FR-1186, that a Rate Table Version has no approval lifecycle of its own, which is the path by which a component Author's work reaches approval unchecked. *(Added 2026-09-28, `PL-1189`, the deputy's decision on audit finding F4.) For a Rating Version, an approver who authored any golden-quote change listed in the submission's delta (`03` FR-260) is refused with `APPROVAL_BY_EVIDENCE_AUTHOR` (403). This is not the general component-author rule, which WK-677 owns.* *(Noted 2026-09-29: "#856's DP-A" above is `RL-1236` DP-A, the record #856 minted. Its adoption by the decision-maker is in that record's section of this date.)* *(Amended 2026-10-03, `RL-1401` (WK-674 Slice 2): an eighth approvable type, `deployment`, whose subject is a Deployment Request (`03` §4.12; `RL-1301` A.1). Its creation Audit Event is `deployment_request.created`, recorded by the deployment module in the transaction that writes the request and submits it, with `entity_ref` exactly the request's reference `deployment:<environment slug>@<n>` and the submitting Principal as actor. The Author of a Deployment Request is therefore its submitter, whom R1 refuses first; the fail-closed half is unchanged, so a Deployment Request with no `deployment_request.created` event is refused with `APPROVAL_AUTHOR_UNRESOLVED`. A deployment approval request is on the Deployment Request, not on the Rating Version it pins: the Author of that Rating Version is the Author of a component the request pins, and is within the scope limit above, carried to WK-677 beside the rate-table and model-version Authors, not barred by this clause.)* |
| **FR-354** | An **Approval Policy** per workspace defines, per artifact type (and per target environment for Rating Versions): required approver count, permitted approver roles, and required evidence. Defaults are specified in §4.2. |
| **FR-355** | `changes_requested` returns the artifact to **its pre-submission state** and requires a comment. The request and the subsequent resubmission are both audited, so a reviewer's concerns and their resolution are traceable. *(Amended 2026-08-17, WK-661. This said `draft`, and for a Model that is wrong: `02` uses `draft` for a specification reserved but not yet fitted, and `02` R2 makes a fitted model's coefficients immutable — so a model returned from review cannot un-fit, and `draft` would describe an artifact with numbers as one without. A Model returns to `fitted`; `rejected` and `withdrawn` return it there too. For artifact types whose pre-submission state **is** `draft`, nothing changes. **Extended 2026-08-18, WK-661: a Custom Objective returns to `certified`**, for the same reason and with a sharper edge — a certificate is pinned to the objective version (`02` FR-146), the version did not change when an approver asked for one, and returning it to `draft` would discard evidence that is still valid and make re-certification the price of a comment.)* *(Amended 2026-10-04, `RL-1404` (WK-674 Slice 2): **a subject created by its own submission has no pre-submission state, and a request for changes ends it `rejected`.** A Deployment Request (`03` §4.12; `RL-1301` A.1) is written in `review` by the transaction that submits it, and its evidence is pinned once (FR-356), so there is no state to return it to and nothing a resubmission could change. A request for changes on a `deployment` approval request therefore ends the Deployment Request `rejected`, as a rejection does, and the way forward is a new Deployment Request, which pins its evidence afresh. The comment is still required. The reviewer's concern stays traceable through the decision's Audit Event; its resolution is the new request for the same Rating Version and Environment. Every other approvable type's subject exists before its submission (FR-351, FR-386) and is unaffected. An approvable type added later whose subject is created by its own submission states its `changes_requested` outcome in the commit that adds it.)* |
| **FR-356** | Approvals are **pinned**: the decision records the exact artifact version and evidence artifact ids. If any referenced artifact changes, the approval does not carry over — a new version needs a new approval (FR-4). *(Added 2026-12-14, #1495 slice 1: the evidence ids.)* The request records the evidence ids that its submitting path resolved, as `{kind}:{id}` strings in `evidence_ids` (§4.3). The ids are stored with the request and in its submission's Audit Event. A request written before this change pins no evidence by id (`[]`). The module paths pass these ids: a custom metric `metric_certificate:{id}`; a custom objective `objective_certificate:{id}`; a validation rule `dry_run_result:{id}`, the id of its dry-run report; a deployment `rating_version_approval:{id}`, and also `uat_deployment:{id}` when the predecessor item is a Deployment. A permitted skip is a recorded permission, not a Deployment, so it pins no id. `POST /api/v1/approval-requests` and the model, peril structure and rating version paths pass no ids yet. *(Added 2026-12-14, on the review of #1495 slice 1, ruled by the maintainer.)* The submission's Audit Event also records the checklist answers and the entry's item keys (FR-352). A validation rule in `review` keeps the dry-run report its request pins: a new dry run is refused with `RULE_VERSION_IMMUTABLE` (409), as for an `approved` rule, so the decision rests on the pinned report. The dry-run route refuses it before a job is queued, and the job's attach refuses again; the attach and the submission each read the rule `FOR UPDATE`, so a dry run that finishes during a submission cannot replace the pinned report. |
| **FR-357** | An approval can be **withdrawn** before deployment by an Approver or an Admin with a reason; it cannot be withdrawn after the artifact is live (the correct action is then a rollback or a new version). |
| **FR-358** | The **Approvals inbox** shows each Approver their pending requests with the evidence inline — diffs, diagnostics, dislocation, GIPP — so review does not require assembling context by hand. |
| **FR-359** | Flags raised elsewhere propagate into the approval surface: `dataset_invalidated` (`01` FR-53), missing transparency artifact (`02` R3), unapproved custom objective (`02` R4), failing GIPP (`04` R4). A flagged artifact cannot be approved until the flag is cleared or explicitly overridden by an Admin with a recorded justification. *(Amended 2026-12-14, #1495, on the maintainer's rulings of the same day.)* A flag on a Model propagates to every Rating Version and Peril Structure that references it (`02` FR-205), and the propagation is a refusal: a Rating Version cannot be submitted or approved, and a Peril Structure cannot be approved, while a component it references carries a flag. The components are the Rating Version's `model_ref`, each Model in `pins.models`, each component Model of a Peril Structure in `pins.models`, and the offset-source Model of each of those (`02` FR-116, one hop). The refusal is 409 `ARTIFACT_FLAGGED`, naming each component's reference and the flag's name, at most 20 of them with the total; it is checked at the final approval only, with the flag's referents read locked, and a partial approval, a rejection, a request for changes and a withdrawal are not refused. Until FR-360 is built there is no override, and a flag clears only when its referent is fixed (the flag is computed, not stored). Limits: the Rating Version's own `dataset_version_id` is not a component (it is not a scoring input; FR-53's flag reaches the version through the Model fitted on a Dataset Version); a reference that resolves to no Model carries no flag: a pin that resolves to nothing fails compile (`03` FR-240), so its version holds no bundle and cannot be deployed, though it can be submitted and approved when its algorithm has no current Regression Suite; the `model_ref` column is not resolved at submission or deploy (#2117), and it is walked as a Model only, so a `model_ref` naming a Peril Structure has its components unwalked; the flag is enforced as a refusal and is not yet carried on the Rating Version read or in the Approvals inbox (FR-53's and `02` FR-205's surfacing; where it is shown is #2120). |
| **FR-360** | **An Admin may override a flag, and the override is built to be expensive and permanent: `admin:manage_roles`-held Admin only, a mandatory written justification, **two** distinct Admins, a badge on the artifact that never expires, an entry in the exception log (FR-385), and its own line in the dossier's approval history (§4.4 §16).** (OQ-635, decided 2026-08-18; **Phase 3**.) Refusing overrides outright is the cleaner rule and the wrong one: flags come from other modules and can be *false* — a dataset invalidated and since re-validated, a transparency artifact whose generation job failed — and a governance system with no recourse gets bypassed outside itself, in a spreadsheet nobody audits. So the escape hatch exists **and leaves a scar**: the artifact carries `flag_overridden` for the rest of its life, not merely a line in a log that has to be searched for. **The permanence is the requirement, not the ceremony.** Two approvers and a justification make an override deliberate; only the permanent badge makes it *visible to the next reader*, who is the person an auditor will ask why this model was approved with a flag raised against it. An override is never a way to clear a flag: the underlying condition stays raised, and re-running the check is the only thing that lowers it. *(Amended 2026-12-14, #1495, on the maintainer's rulings of the same day.)* Archiving the Dataset Version does not lower `dataset_invalidated` either (`01` FR-53): only a fixed referent clears a flag, and until this override is built nothing else does. |
| **FR-361** | **Attestation**: governed artifacts that are live can carry a periodic review requirement (default annual). An overdue attestation is surfaced on the artifact, in the inbox, and in monitoring dashboards — it does not automatically retire anything. |
| **FR-362** | **TAS 200 (Insurance) v2.0 *does* apply to this platform's work, through its `Pricing frameworks` scope item — determined 2026-08-18 by reading the standard, not assumed.** (OQ-638, decided 2026-08-18; the obligations land in **Phase 3** with the dossier.) §1.2 of TAS 200 v2.0 lists *"Pricing frameworks — Technical actuarial work to support pricing frameworks"* among the work in scope, and its glossary defines a pricing framework as the product pricing principles **and the methodologies, assumptions and models implementing those principles** that support an insurer's premium rates or product charges. `insurer` is defined as any undertaking effecting or carrying out contracts of insurance or reinsurance, with no life/general split — so general insurance premium rating is not excluded, and the models, assumptions and rationale this platform produces are framework components by the standard's own definition. It applies to work completed on or after **1 January 2025** (§1.3), and TAS 200 work is also TAS 100 work (§1.4). **The unit of scope is the framework, not the quote:** a scoring call is not technical actuarial work, and nothing here implies otherwise. **There is no pricing-specific provisions section** — sections 2–6 cover valuation, capital, transformations, audit and with-profits — so what binds is §1, *Provisions for all work in scope*: P1.1 (consider and **document** material factors from customer-outcome obligations, which is where Consumer Duty enters), P1.2 (assumptions consistent with those used for other purposes — business planning, reserving, capital), P1.3 (a persistent gap between actual experience and assumed must be considered and documented), P1.4 (communications describe material inconsistencies). §4.4 gains sections **18** and **19** to carry P1.1 and P1.2/P1.4 respectively — appended, never inserted, because section numbers here are identifiers (`CLAUDE.md` §5). |

### 3.3 Required evidence by artifact type

| ID | Requirement |
|---|---|
| **FR-363** | Required evidence is defined per artifact type and enforced at submission (R4): |

| Artifact | Required evidence |
|---|---|
| **Dataset Version** → `validated` | Validation Report with no `fail`; every `warn` acknowledged with justification (`01` FR-46) |
| **Validation Rule** | Successful dry-run result against a real Dataset Version (`01` FR-50) *(Clarified 2026-10-05, `RL-1407` DP-3, on the maintainer's reading of `01` §4.5 step 2 of 2026-09-30: "successful" means the dry run executed. Its report can be read in the workspace and records no `error` outcome. A `fail` outcome is a run that executed and caught rows, and is accepted. A refusal is `EVIDENCE_INCOMPLETE`.)* |
| **Custom Objective** | Objective Certificate with `overall ≠ failed`; applicability declaration; usage impact if a new version of an in-use objective (`02` FR-146/164) |
| **Custom Metric** | Metric Certificate with `overall ≠ failed` (`02` FR-154/157/162) |
| **Model** | Diagnostics (train + holdout); transparency artifact where non-GLM; model comparison where a predecessor exists; factor/banding/grouping rationale; dataset lineage (`02` FR-202) |
| **Peril Structure** | Per-peril model approvals; reconciliation result within tolerance (`02` FR-190) |
| ~~**Rate Table Version**~~ | ~~Change note; diff vs previous; diff vs technical seed where seeded (`03` FR-230/231)~~ **Struck 2026-09-28** (`03` FR-1186, OQ-620): not a Governed Artifact. Its diffs reach approval inside the Rating Version row's rate table diffs, and `03` FR-229 requires its change note on every version. |
| **Rating Version** | Structural diff; rate table diffs; passing regression suite; dislocation run with attribution; GIPP check where enabled; change summary (`03` FR-257) |
| **Deployment to `prod`** | A complete Rating Version approval; a successful `uat` deployment; Deployer permission (`03` FR-267) |

> **`proxy_assessment` is an optional evidence kind, added 2026-11-14 for #1501 (WK-691).**
> `02` FR-91's Proxy Assessment (`02` §4.14) is evidence, never a gate. It is **not** in this
> table's floor and never enters `EVIDENCE_FLOOR`. A workspace's `ApprovalPolicy` may add
> `proxy_assessment` to the `model` entry (FR-364), and submission then checks that an assessment
> **naming the model exists**, and nothing else. **Its numbers are never read**: requiring the
> existence of the evidence is the insurer's own governance, and what the evidence measured never
> refuses a submission, a Factor or an approval (`02` FR-2141, OQ-581).

> **`custom_metric` added 2026-08-22 (WK-661, the audit-remediation slice).** §4.2's
> `DEFAULT_POLICY` has named `metric_certificate` for `custom_metric` since 2026-08-20 and
> this table had no row for it — so `EVIDENCE_FLOOR` had no key for the type,
> `below_floor()` returned nothing, and a workspace could edit `metric_certificate` out of
> its own policy entry and be accepted. **§3.3 is the side that was wrong**: the evidence
> was decided when §4.2 gained the entry, and the floor that entry sits on was never
> written down.
>
> **It was not exploitable, and this record must not imply it was.** What protects a metric
> is the lifecycle rather than the policy: submission requires status `certified`, only
> `record_certificate` sets that status, it sets it alongside a `certificate_id`, and the
> `certified_metric_has_a_certificate` CHECK refuses the pair coming apart at a layer a
> direct `UPDATE` cannot walk past — so an uncertified metric cannot be submitted even
> under an emptied policy. The real defect is the one `POLICY_BELOW_EVIDENCE_FLOOR` was
> added to prevent: **the policy reader was told a floor existed where none did.**
>
> The row is deliberately **exactly what is checkable**, and no more. `record_certificate`
> sets `certified` only when `overall` is not `failed`, so the enforced floor is a complete
> projection of this row and leaves FR-364 no remainder to name.

| ID | Requirement |
|---|---|
| **FR-364** | **The table above is a floor. §4.2's `ApprovalPolicy` may add to it and may never remove from it.** (OQ-639, decided 2026-08-18.) The two tables have disagreed since Phase 0 and the code could only enforce one of them, because a check has to read a list and there were two. The deciding case is `02` §4.8 R3: a transparency artifact for a non-GLM model is an invariant of the artifact, not a workspace preference, and a policy edit that removes it is a mispricing waiting for an audit. Three mechanisms, so that neither table can be read alone: (i) the floor is restated in §4.2's own text, so a reader of the defaults sees what the defaults may not drop below — the objection to a floor was always that a submission refused for evidence the policy does not mention is an error nobody can act on; (ii) `PUT /api/v1/approval-policy` refuses an entry whose `evidence` omits a floor kind for that artifact type with `POLICY_BELOW_EVIDENCE_FLOOR`, naming the artifact type and the kinds, because a policy document that says less than it enforces misleads its reader; (iii) submission checks the **union** of the floor and the matching policy entry, so a policy stored before this requirement cannot dodge the floor by being old. **The enforced floor is the checkable projection of §3.3, and the remainder is named with an owner rather than asserted**: for `model` it is `diagnostics` and `transparency_artifact_if_non_glm`; `model_comparison_if_predecessor` stays out until a comparison names its models in a queryable column rather than inside `payload` (owner: the slice that adds it), and §3.3's factor/banding/grouping rationale is unmodelled (owner: Phase 1b). Submission continues to **fail closed** on any evidence kind it cannot verify (R4), so a tightened policy can never silently do nothing. An artifact type with **no §3.3 row has an empty floor** — `peril_structure` is that case — and a floor that says nothing permits anything, which is the right default for an artifact §3.3 predates rather than a gap to be filled by inference. **Amended 2026-08-22 (WK-661, the audit-remediation slice), on both halves.** `custom_metric` joins the floor with `metric_certificate`, §3.3 having gained the row that entry projects — the spec row first, because the entry alone would have put the code above its own specification. And the `peril_structure` sentence above rested on a false premise: §3.3 has carried a Peril Structure row since 2026-08-14, four days *before* this requirement was written, so "no §3.3 row" was never true of it. The empty floor survives the correction, for a reason the original did not give — the row's **reconciliation** half is enforced structurally, since `review` is reachable only from `reconciled` and a `fail` verdict is refused at submission, so a floor entry would restate a lifecycle edge rather than add a control. Its other half, **per-peril model approvals**, sits in `peril_structures.perils` as JSONB and cannot be queried, which is `model_comparison_if_predecessor`'s case exactly: naming it in the floor would fail every peril-structure submission closed on evidence nothing can verify. **Owner: WK-677**, which owns FR-351, FR-352, FR-353, FR-354, FR-355, FR-356, FR-357, FR-358, FR-359, FR-361, FR-363 and evidence enforcement, and is where a queryable per-peril approval projection belongs — an owner that is a workstream rather than "the slice that touches it next", which is a phrase. **Amended 2026-08-29 (WK-671 Slice 2), naming the `rating_version` remainder this requirement had left unnamed since it was written.** The enforced floor for `rating_version` is `structural_diff`, `regression_run` and `dislocation_run`; its §3.3 row also carries rate table diffs, a GIPP check where enabled, and the change summary, which is enforced separately at submission (FR-352). `regression_run` becomes verifiable in **WK-672** (`03` FR-261) and `dislocation_run` in **WK-673** (`03` FR-263). `structural_diff` carries a **trigger rather than an owner** *(superseded by the 2026-09-28 amendment at the end of this row)* — no workstream row names a persisted structural-diff artifact, and `03` FR-219's diff is computed on demand, so the trigger is the first artifact that stores one; naming a workstream that does not own it would be the phrase this requirement already rejects. **And the invariant that was implicit until now, because the three kinds above look like a contradiction of the checkable-projection rule without it: a floor entry that no submission path can yet verify is permitted only while no submission path consults it, and the path that will consult it carries the owner.** That is what distinguishes `rating_version`'s entry, which nothing reads (`effective_evidence("rating_version")` has no caller), from `model_comparison_if_predecessor`, which a live submission check would have refused every model on. Wiring the rating-version check is WK-673's, the last of the two enablers. Ruled in `docs/rulings/RL-00885-finding-1-the-rating-version-evidence-floor-stands-the-specification-is-the-side-that-moves.md` RL-885, with `docs/rulings/RL-00881-dp2-fr-257-splits-into-four-limbs-wk-671-delivers-one-defers-two-with-owners-and-does-not-wire-a-gate-that-could-only-refuse-everything.md` RL-881 for the wiring. **Amended 2026-09-28 (`RL-1184` E4): `structural_diff` has an owner, WK-673.** At submission, WK-673 persists `03` FR-219's structural diff as a content-addressed blob and registers a verifier for the `structural_diff` kind. It does this before it wires `03` FR-257's gate (RL-881). Until then no submission path consults the kind, which this requirement's 2026-08-29 invariant permits. **Amended 2026-10-10 (WK-1178, SL-1462, `RL-1457`; the maintainer's (by delegation) entries "2026-10-10 06:15:34 BST" and "2026-10-10 06:16:11 BST" in `to-lead.md`, a local file): the per-peril model approvals half is enforced now, at approval, by `backend/src/app/platform/perils.py:708` (`_require_approved_components`), which reads the stored `perils` and refuses a structure whose component model is not approved; the clause above stands as written, and the empty floor is unchanged.** **Amended 2026-10-10 (WK-673 Slice 6, RL-1504): the `rating_version` floor is wired.** Submission of a Rating Version checks the union of the floor and the matching policy entry, in that order, and fails closed on any kind it cannot verify, naming it. `change_summary` is verified when the submitted summary is non-blank, the test FR-352's guard in `approvals.submit` applies; `gipp_check_if_enabled` is verified while no workspace can enable the GIPP check (`04` FR-294, Phase 4), and the slice that builds FR-294 replaces that verifier. `rate_table_diffs` has no persisted artifact yet and is refused, naming the kind, when a policy names it; owner: ~~WK-673, the slice named in Slice 6's dispatch record~~. **Re-owned 2026-11-03 to P3 (the entries name no Work; ~~the owner is the P3 plan review's to assign~~): the `rate_table_diffs` limb is not on the exit-demo path** (`approvals.py` names no such kind in `DEFAULT_POLICY`; CR-1981 `:209`, `:290`, `:306-310`), by the maintainer's (by delegation) dated lines in `to-lead.md`, a local channel file: "2026-11-03 16:03:37 GMT" ruling (A) ("FR-364's rate_table_diffs limb: re-owned to P3 by a dated line") and "2026-11-03 16:28:44 GMT" ("re-owned to P3 by this dated line"); no WK-673 slice row is owed for it. The behaviour is unchanged: a policy naming the kind is refused, naming it. **Owner clause corrected 2026-11-03** by the maintainer's entry "2026-11-03 19:30:13 GMT" in `to-lead.md`: "the P3 plan review's to assign" above is struck, because an unowned carry is not a permitted state (`CLAUDE.md` §14, §13): **owner WK-1178 until the P3 plan review assigns a P3 Work; discharge event: the P3 plan review.** |
| **FR-365** | **A Model Family and a Rating Algorithm each carry a `risk_tier` (`1 \| 2 \| 3`, 1 the most material), and `ApprovalPolicy` entries may key on it — approver count, evidence, and attestation cadence (FR-361).** (OQ-636, decided 2026-08-18; **Phase 3**, and previously deferred there.) Tiering is how UK insurer model governance already works, and per-artifact-type policy cannot express it: `artifact_type: model` treats a headline motor frequency model and a windscreen burning-cost model as the same risk, so a workspace wanting two approvers on the first has to impose them on both and then watch the requirement be resented into irrelevance. **The tier sits on the *family* and the *algorithm*, never on the version**, so it is a standing statement about a line of business rather than a per-fit judgement someone could set to 3 on the day they need a quicker approval; changing it is itself audited (FR-368). It **extends** the policy shape rather than replacing it — an entry with no `risk_tier` applies to every tier, so FR-364's floor and the §4.2 defaults keep working unchanged and a workspace that never tiers anything sees no difference. |
| **FR-366** | **`model:fit` governs Custom Objectives for as long as the catalogue is the only kind, and whether an `expression` objective needs an authoring permission of its own is answered *before* `expression_objectives_enabled` may be lifted — not after.** (OQ-632, **deferred to Phase 2** 2026-08-18, with this requirement as its trigger.) For a §4.5 template objective the two acts are one: choosing `capped_gamma` with a cap is choosing how a model is fitted, by the person who fits it, and a permission no role would grant separately is vocabulary without a decision behind it (§4.1's superseding note). An `expression` objective is different in kind — author-written maths a reviewer must read, whose blast radius spans every model using it (`02` FR-164) — and the answer turns on how much of that review an Objective Certificate can carry (FR-146), which nobody knows until a user-authored loss has been through one. **Deferring is therefore the decision, and this is what stops it decaying into an omission:** the flag is the trigger, **WK-690 is the owner**, and the enum stays closed with nothing unchecked in it meanwhile (§3.1). The separation a distinct permission would buy is not absent in the interim — it is bought by FR-353's submitter-cannot-approve and `02` FR-163's non-author Approver — so what is deferred is an *additional* control, never the only one. **Amended 2026-08-18: the trigger is discharged.** OQ-632 was decided the same day rather than at the flag, as `FR-367`, so what this requirement now carries is its first half — `model:fit` governs template objectives — plus the record that the precondition was met before WK-690 rather than by WK-690. The deferral was answerable sooner than it looked: it rested on how much review a certificate can carry, and that is the wrong dependency, because certification analyses the artifact and never authorises the author. **Noted 2026-10-05 (WK-690 Slice 3, `PL-1382` Task 3):** the discharge `FR-367` names has landed — `custom_objective:author` is built and checked on `expression` create and derive, in addition to `model:fit` (`RL-1362` DP-S3-2). A note, not a change of rule. |
| **FR-367** | **Authoring, editing or versioning an `expression` Custom Objective requires `custom_objective:author`, a permission distinct from `model:fit` and **not** granted by any built-in role's default set. Selecting a §4.5 *template* objective remains `model:fit`, and submitting either for approval remains `model:submit`.** (OQ-632, decided 2026-08-18, discharging FR-366's trigger.) The test is §4.1's own, the one that superseded these strings in the first place: *would a role plausibly grant one and withhold the other?* For a template it would not — choosing `capped_gamma` with a cap is choosing how one's own model is fitted. For an expression it plainly would: "every pricing actuary may fit models" and "a nominated few may write the loss function everyone's models are fitted with" are two statements an insurer makes separately, and an objective is **reusable across models** (§7) whose blast radius spans every model using it (`02` FR-164). Authoring one is a platform-level act wearing the clothes of a per-model one. **Certification and the non-author Approver do not substitute for it**, which is the argument that decided this rather than the cost comparison: `02` FR-146 analyses the artifact — convexity, domain, sampling — and FR-163 gates *approval*, so both act after authoring and neither says anything about whether this principal should be writing loss functions at all. An objective that is merely `draft` can already fit models whose numbers reach a pack. The controls are complementary; the authorisation one was missing. **Not default-granted** is the operative half — a permission every fitter holds is the vocabulary-without-a-decision that §4.1 removed — so it is granted explicitly by an Admin (`admin:manage_roles`) and appears in no built-in role. **The enum member and its check land together in WK-690**, with the `expression` kind: adding a member now that nothing checks would recreate the exact defect §4.1 records. **Clarified 2026-10-04 (`RL-1362` DP-S3-2): `custom_objective:author` is required in addition to `model:fit`, never instead of it, on create and on derive.** Create and derive are one act, so a principal must not derive an objective that it cannot create. Both routes keep their `model:fit` dependency, and an `expression` objective adds the author check to it. Template create and certify remain `model:fit`, and submit remains `model:submit`. This row is silent on the conjunction; the clarification is the ruling's reading, not a reading of the text above. |

### 3.4 Audit log

| ID | Requirement |
|---|---|
| **FR-368** | Every governed state change, permission change, acknowledgement, approval decision, deployment, rollback, suppression, and data purge emits an Audit Event, written in the same transaction as the change (R2). *Pointer added 2026-10-17 (FD-1727):* failed authentication is audited under `07` FR-392, which states its scope (failures that resolve to a workspace) and its own-transaction rule. It is not a governed state change, so this row's same-transaction clause (R2) does not govern it. *Clause added 2026-11-05 (PL-2059 DP-2):* `approval_request.<decision kind>` (`approve`, `reject`, `request_changes`) names a decision that happened, not a state reached: on the first of two required approvals the request stays in `review` and the row says so in `after.status` and `after.approvers_recorded`. |
| **FR-369** | An Audit Event records: actor (Principal), timestamp (UTC), action, entity reference (`{type}:{slug}@{version}`), before state, after state, justification where the action requires one, `trace_id`, and source (`ui` / `api` / `job` / `system`). |
| **FR-370** | The audit table is append-only enforced at the **database privilege level** — the application role holds `INSERT` and `SELECT` only, with `UPDATE`/`DELETE` revoked (NFR-458). |
| **FR-371** | The audit log is queryable by actor, entity, action, time range, and free text over justifications, with cursor pagination and export to CSV/JSON. |
| **FR-372** | Audit events are chained with a hash of the previous event per workspace, so tampering at the storage layer (below the application) is detectable. The chain head is checkpointed and exportable. *(Clause added 2026-11-15, #1497 Q7 (a), #1839: "checkpointed" means the `audit.anchored` event FR-373 (3) appends. The platform keeps no separate checkpoint table, and a checkpoint is durable outside the platform only where the customer stores the anchor (FR-373).)* *(Clause added 2026-12-14: a verification reports every row that does not verify, not only the first. After a broken row the check carries on from that row's stored hash and sequence, so each later row is judged on its own: its sequence and link first and, when those hold, its content. In this report a stored row the models refuse is a break too. Each break has a class: `number_form` when the row's hash matches with its stored numbers read in the form they were written before 2026-12-14 (an int of 1e16 or more that is a float's shortest decimal form read as that float, `0.0` read as `-0.0`; at most 1024 readings of one row are tried, and a row with more is tried in the one reading with every such number converted), and `content` for every other break; only a listed break (at most 1000, §5's verify row) is classed. Both are failures: nothing is re-hashed, rewritten or passed. `POST /api/v1/audit/anchor` still refuses at the first break, and so does the approval reconciliation. How the numbers of a new event are written is §4.5's dated note of 2026-12-14.)* |
| **FR-373** | **The audit chain is per workspace, self-held, and described as tamper-*evident* rather than tamper-proof — and the platform ships an explicit `POST /api/v1/audit/anchor` that exports a signed chain head for the customer to store somewhere the operator does not control.** (OQ-633, decided 2026-08-18; **Phase 3**.) Per workspace is already FR-372's shape and this confirms it rather than changing it: a global chain serialises writes across workspaces for no detection benefit, since tampering is detected within the chain that covers the altered event. **What the decision adds is honesty about the threat model, in the product rather than in a footnote.** A self-held chain detects storage-layer tampering — someone editing rows underneath the application — and does **not** detect a determined platform operator, who can recompute every subsequent hash. The UI and the dossier must therefore say *tamper-evident against modification below the application*, and must not say tamper-proof; a claim an auditor can falsify in one question is worse than no claim. The anchor operation closes the operator gap **only to the extent the customer automates it**, so it is offered, documented and never described as enabled by default: it is the customer's ritual, on the customer's schedule, into the customer's store. *(Clauses added 2026-11-15, #1839, decided 2026-11-15: Ed25519 through `cryptography`, and the anchor refuses a chain that does not verify; #1497 slice 10. The plan's questions Q-A to Q-G were answered by the maintainer on #1497 (https://github.com/yes-404/gi-pricing-plan/issues/1497#issuecomment-6900988245): Q-B to Q-G on 2026-11-15, and Q-A (#1497's Q7 and Q9) on 2026-11-14. The decision is recorded in ADR-2155.)* **(1) What is signed.** The anchor signs the bytes of an `AnchorStatement` `{anchor_version: 1, workspace_id, head_sequence, head_event_hash, anchored_at, key_id, previous_key_id}`, serialised by the same canonical rule as the chain (§4.5: JSON, keys sorted, no insignificant whitespace, UTF-8, non-ASCII unescaped). `head_sequence` and `head_event_hash` are the last event the anchor verified. `anchored_at` is the database `now()` of the anchoring transaction. `key_id` is inside the signed bytes, so a signature cannot be shown under another key's name. **An empty chain** is anchored with `head_sequence` 0 and `head_event_hash` null: a true statement, and the customer's ritual does not fail on a new workspace. **(2) Algorithm and key format.** Ed25519 (RFC 8032, pure, no pre-hash), through `cryptography`. The private key is the setting `GIP_AUDIT_ANCHOR_SIGNING_KEY`, a `SecretStr` that holds an unencrypted PKCS#8 PEM Ed25519 key (the output of `openssl genpkey -algorithm ed25519`). It moves to `07` FR-424's `secret:` resolution when that backend exists. A value that is set and does not load as an Ed25519 private key refuses start-up (`ConfigInvalidError`, which names the setting and never the value). An unset value starts the platform, and the route refuses (4). `key_id` is `sha256:<hex>` of the 32-byte raw public key: derived, never configured, so it cannot disagree with the key. The response carries `public_key` as the base64 (RFC 4648 section 4, padded) of the 32 raw bytes, and `signature` as the base64 of the 64-byte signature. The platform serves no public-key endpoint: anything it serves is operator-controlled, so the key arrives with each anchor and the customer pins it out of band. **(3) The checkpoint.** A successful anchor appends one event, `audit.anchored`, to the workspace's chain, in the same transaction as the response (R2), with `entity_ref` `workspace:<slug>@1` (FR-369's `{type}:{slug}@{version}`, the form the workspace switch writes, `@1` for an unversioned subject) and `after` the full `AuditAnchor` (statement, `algorithm`, `public_key`, `signature`). This is FR-372's checkpoint. The event sits after the head it signs, so the next anchor covers it. **(4) The refusals, and the order of the work.** The anchor reads the head (sequence N and its hash) and verifies the chain from sequence 1 to N **without** the workspace lock, because rows up to N cannot change through the application (FR-370), and holding the lock for a whole-chain verify would block every write to the workspace. It then takes the lock, and under the lock re-reads that row N's hash is the one it verified. It signs N and appends `audit.anchored` under that lock. It never signs a later head than the one it verified. A chain that does not verify is refused with **409 `AUDIT_CHAIN_BROKEN`**, the detail naming the first failing sequence and reason. Nothing is signed and no event is appended: appending to a broken chain is not evidence of anything, so the refusal is logged at ERROR with the sequence, and the 409 goes to the caller. Signing a tampered head would certify the tampering. A row N whose hash changed between the verify and the lock is refused the same way. An unset key is refused with **503 `AUDIT_ANCHOR_KEY_UNCONFIGURED`** (a new code, owned by this module), with no event: the deployment lacks a configured capability, which is not a client error. Permission: `audit:read` (#1547). **(5) Key rotation.** Rotation is: generate a new key, set `GIP_AUDIT_ANCHOR_SIGNING_KEY`, restart. The platform keeps no retired key, and needs none: an anchor is verified with the public key it carries, which the customer already holds in its own store, and which `audit.anchored` also records in the chain. The first anchor signed under a new key carries `previous_key_id` (the `key_id` of the workspace's last `audit.anchored`, or null) inside the signed statement, so every rotation is visible in the chain and in the customer's store. **Rotation does not revoke.** A signature made with a key that later leaked stays mathematically valid. What the customer relies on is the time it stored the anchor, in a store the operator does not control. `deploy/README.md`, "The audit anchor signing key", says so. **(6) How a customer verifies an anchor** (set out in `deploy/README.md`, "The audit anchor signing key"; it needs no platform access except steps (i) and (v)): (i) call `POST /api/v1/audit/anchor` with an `audit:read` credential and store the whole response, unchanged, in a store the operator does not control; (ii) **pin the key**: check that `key_id` equals `sha256:` plus the hex SHA-256 of the base64-decoded `public_key`, and that this `public_key` is one the customer pinned out of band (at onboarding, or announced by the operator at a rotation and matched by `previous_key_id`). A public key taken only from the response proves nothing against the operator, who could sign with a key of their own; (iii) rebuild the signed bytes from `statement` with the canonical rule in (1), for example `json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()`; (iv) verify the Ed25519 signature over those bytes with that public key, with any RFC 8032 implementation. A failure means the stored anchor was altered or was not issued by the pinned key; (v) **later, to detect a rewrite of history**: export the log (`GET /audit/export?format=json`), check that the event at `head_sequence` has `event_hash` equal to `head_event_hash`, and that `GET /audit/verify` is intact over the range. A mismatch is the evidence this requirement exists for: the chain the platform holds now is not the chain it attested. |
| **FR-374** | Automated (`job` / `system`) actions are audited identically to human ones, with the triggering job id and, where applicable, the schedule or event that caused them. |
| **FR-375** | Sensitive values never enter the audit log verbatim: secrets, credentials, and full quote inputs are recorded as references or hashes, not values (NFR-499). |
| **FR-2163** | **Every artifact in an approved state, and every deployment, reconciles against the verified audit chain.** A run covers every workspace id in the union of the `workspaces` table, `audit_events.workspace_id` and the `workspace_id` of each covered table's rows: no foreign key ties an event or a governed row to a `workspaces` row, so an id can lack one. An id with no `workspaces` row is reconciled like any other, reported on its own line, counted in the summary, and makes the exit code at least `1`. A run, per workspace, first verifies the chain (FR-372); a chain that does not verify is reported as broken, and a workspace holding a stored row the models refuse is reported as `unreadable` while the run prints every other workspace; no rule runs for either. The report's detail for either is authored text and a number only: the verifier's reason and the sequence it broke at, or the exception's type name, never an exception's text (NFR-499). Then it checks, over the stored rows and events: (1) every artifact in an approved state, or in a state reachable only through approval (computed from its lifecycle graph: five graphs are read from `model-schema`, three are written from their only writer; the covered tables are a literal dict whose census checks the key set), has an approved approval request naming its reference, except a built-in validation rule (FR-68, `builtin IS TRUE`: seeded `approved` with no request) and a `validation_rule_set` row (written `approved` with no request under the PL-1303 Acceptance 7 allowance; the table stays covered, the census needs it), and a row in a status no lifecycle edge leads to (today a rating version that is `live` or `retired`) is reported whatever requests exist; (2) every approved request has at least `approvers_required` approving decisions from distinct approvers, none of them its submitter (FR-353), and the reconciliation compares a request with its own events: its stored `approvers_required` equals the `approvers_required` recorded in its submitted event, and a difference is a mismatch. This limb reports nothing for a request whose submitted event does not carry `approvers_required`, and nothing for any request of a reference whose number of requests differs from its number of submitted events (a request is paired with the submitted event of the same position, so no request of that reference can be paired). A recorded value is compared as `int(value)`; one that `int()` refuses makes the workspace `unreadable`, and no rule runs for it; (3) every decision row has exactly one matching Audit Event, whose actor, action and entity reference are the row's, and every decision event has its decision row; (4) the chain order is the process order: the request's submitted event, then its decision events, then the artifact's approval event, exactly once, and a request whose status is `approved` has a final decision event recording status `approved` (a request approved with only decision events recording another status is a mismatch). Of the decision events matched to the request's decision rows, the one with the highest sequence that records a status decides, and a decision event that records no status is not read as another status. The detail names a recorded status only when it is one of the approval statuses of FR-351, never a raw stored value. This is the check on what the chain recorded when the rows already satisfy (2) and (3); a request approved by a row write alone is also reported by (2) to (4); (5) every deployment rests on a version that is approved or later (FR-238: a draft or review version does not deploy) and passes (1) to (4), has its own creation or rollback event (FR-269), and, where it names a deployment request, that request is `executed` and passes (1) to (4). The decision event's `after` carries `approval_request_id` and `decision_id` (new events only), so (3) matches exactly; an earlier event is matched by `(entity_ref, actor, decision)` in order. A mismatch whose chain evidence (every event naming its reference) all lies at a sequence before the workspace's first decision event that carries those ids is marked `legacy`; the mark is by chain sequence, never by a timestamp, because an event's time is its writer's choice. A mismatch with no event naming its reference is not marked, and in a workspace with no decision event carrying those ids nothing is marked: there is no cut-over to place it before, so `legacy` means "no later than the cut-over as far as the chain shows", never "benign". A legacy mismatch is reported and counted like any other. A rule 5 mismatch is never marked `legacy`. The run is read-only and writes no event. Exit `0` when every chain verifies and nothing mismatches, `1` when any rule reports (legacy included) or a workspace id has no `workspaces` row, `2` when a chain is broken or unreadable or the run cannot complete. The issue's sixth rule, checking caller-supplied anchors (FR-373), is deferred to #1919. **The check is detective: it reports after the fact and prevents no write, and it does not widen FR-372 or FR-373.** What the run cannot show: a chain rewritten consistently (FR-373: the chain is tamper-evident, not tamper-proof). The anchors of FR-373, kept in a store the operator does not control, are the record outside the platform. (Work #1915; decided 2026-11-17, see ADR-2162; amended 2026-11-21 after review of #1926: the two exceptions to (1), the rollback event in (5), the never-legacy rule for (5) and the wording of the derivation in (1); the workspace ids covered, the no-row line and the exit code, same date; the two limbs comparing a request with its own events, in (2) and (4), 2026-11-21; the final decision event in (4), the statuses its detail names, and the exemptions of the limb in (2), 2026-11-21.) *(Added 2026-12-11, #1494, the maintainer's decision on #2075, ADR-2196: the run also covers role assignments. It reports an assignment that is not a seeded row and has no matching grant event, and an assignment that is neither a seeded row nor has a granter; it leaves seeded rows out and counts them. A grant event carrying the assignment's id matches that row; an earlier one matches by principal, role, scope and actor. Neither is ever legacy.)* *(Dated sentence, 2026-12-12, decided by the maintainer, #1494 comment 7644072116: the run's workspace ids also take the `workspace_id` of each role assignment, so an id that only an assignment carries is reconciled and reported as an id with no `workspaces` row. Dated sentence, 2026-12-12, decided by the maintainer, #1494 comment 7645377738: `RA2` reports a role assignment that is neither seeded nor granted, and is not widened to a seeded row with a granter or a seeded emergency grant. The provenance check refuses both, added validated and not `NOT VALID` (`backend/migrations/versions/7ab12bb34b7d_role_assignment_provenance_and_emergency_bound.py:181`), and the upgrade counts them with the check's own expression before it adds it (`_PRECOUNTS`, same file, lines 93-99), so no stored row has either shape.)* *(Dated sentence, 2026-12-14, to state ADR-2196 decision 5 whole: an earlier grant event matches by principal, role, scope, actor and whether it is an emergency grant; an event of an emergency grant does not match an assignment that is not one, nor the reverse. The line range of `_PRECOUNTS` cited above is corrected from 89-93 to 93-99, the whole provenance entry, and the line of the validated check from 134 to 181. The residual of the upgrade's backfill (ADR-2196, addendum of 2026-12-14): the migration cannot tell a row the seed wrote from a row written directly before provenance existed, so every such row becomes seeded and is outside RA1 and RA2 from then on. The upgrade prints, per workspace, each row it marks seeded, by its assignment id, role id, principal id and scope, for the operator to check against the seed's rows.)* |

### 3.5 Generated documentation

| ID | Requirement |
|---|---|
| **FR-376** | The platform generates a **Model Dossier** for any Model, Peril Structure, or Rating Version, assembled entirely from persisted artifacts (R3). Sections are specified in §4.4, and the dossier states the platform build that produced the figures (`00` FR-18) — under ADR-710 each tenant runs its own deployment, so the build is not inferable from the date. |
| **FR-377** | Human commentary is supported as named, versioned, attributed **Commentary Blocks** slotted into defined positions in the dossier. Commentary is clearly distinguished from generated content in the rendered output. |
| **FR-378** | **Exactly two Commentary Blocks are mandatory before an approval may be submitted — §4.4 §1 *Purpose, scope and intended use* and §15 *Limitations and known issues* — each with a minimum length and **no pre-filled default text to accept**. Every other block stays optional.** (OQ-637, decided 2026-08-18; **Phase 3**.) Requiring commentary in ten slots reliably produces ten paragraphs of boilerplate, which is worse than silence because it *looks* like documentation and an approver stops reading it. Two is the number a person can be made to actually write, and these two are the ones a reviewer asks for first: what is this for, and where does it break. **The absence of default text is load-bearing** — a template with placeholder prose is a boilerplate generator with extra steps, and the platform ships no starter sentence for either block. A minimum length is a blunt instrument and is used anyway, because it costs a determined author nothing and stops "N/A" from being a purpose statement. |
| **FR-379** | Dossiers render to HTML and PDF, and are exportable as a self-contained bundle (document plus the referenced artifact JSON) so an external reviewer can verify a figure without platform access. |
| **FR-380** | A dossier is generated **as at a point in time** and can be regenerated for any historical state — "produce the model documentation as it stood when version 27 went live" is a supported operation, not an archaeology exercise. |
| **FR-381** | Dossiers are versioned artifacts themselves; the version submitted with an approval request is retained exactly as reviewed. |
| **FR-382** | A **regulatory response export** assembles, for a stated date or date range: what was live in each environment, the artifacts it pinned, the approvals behind them, the validation and GIPP evidence, the monitoring results, and the audit trail — as one signed, self-contained archive. |

### 3.6 Change control across the platform

| ID | Requirement |
|---|---|
| **FR-383** | Every governed artifact exposes a uniform **history view**: versions, transitions, actors, timestamps, justifications, and diffs, in one place with one shape regardless of type. *(Amended 2026-11-14, #1497 slice 7, on Q1 (a) and Q2 (a): `{ref}` is a full `ArtifactRef`, and the response is that one version's events, read from the audit log by exact `entity_ref`, oldest first (§4.6). "Versions" is navigation: a view moves to `@v-1` and `@v+1`, because versions are sequential from 1 (ID-2). A **diff** is the field-level difference of each event's `before` and `after`; an artifact's own content diff between versions belongs to its owning module, and `06` may not import `01`–`05` (§7.1). A `{ref}` that is not an `ArtifactRef` is `422`; a ref with no recorded event in the workspace is `404` `NOT_FOUND`.)* |
| **FR-384** | **Blast-radius queries** are available for any artifact: "what depends on this?" spanning datasets → models → peril structures → rating versions → deployments, and "what does this depend on?" in the other direction (`01` FR-75, `02` FR-164). |
| **FR-385** | Emergency changes follow the same path with an `expedited` marker: the same evidence is required, but the Approval Policy may permit a reduced approver count for `expedited` requests, and every expedited approval is reported in a standing exception log reviewed at the next committee. *(Added 2026-12-14, #1495 slice 2, on #1668's decision of 2026-11-14 (E-b).)* The policy's `expedited` is `{"approvers_required": n}`, with `n` at least 1; when it is absent, no expedited request is accepted, and the default policy carries none. An expedited submission sets `expedited: true` and carries `expedited_reason`, a non-blank text of at most 2000 characters. A submission that sets the marker where the policy permits none, sets it with a blank or missing reason, or carries a reason without the marker is refused with 422 `VALIDATION_FAILED` and a field error, and nothing is written. On every path the artifact is resolved first, then the marker is checked, then the checklist (FR-352): a version that does not exist (FR-386, 404) or is not in its reviewable state (FR-351, 409) is refused for that, before its marker is read. The expedited count is `max(1, min(entry, expedited))`, plus `02` FR-152's one for a non-convex Custom Objective (§4.2). The evidence and the checklist an expedited submission must show are those of a normal one. The marker is carried by `POST /api/v1/approval-requests`, `POST /api/v1/rating-versions/{id}/submit` and `POST /api/v1/environments/{env}/deployment-requests`, each from one shared shape. The request records the marker and the reason, and its submission's Audit Event records both. The reason is shown only to a holder of `audit:read`: a request read returns the marker and never the reason, and the exception log (§5.1, `GET /api/v1/approval-exceptions`, `audit:read`) lists every expedited request, whatever its status, newest first, with its reason. |
| **FR-386** | **Submission resolves the artifact it pins.** `POST /approval-requests` must refuse a reference naming an artifact version that does not exist, with `NOT_FOUND`. *(Appended 2026-08-17, WK-661, from building the model lifecycle — where the spec is right and the code is not, the spec gains the obligation rather than being edited down to what was built.* `CLAUDE.md` *§14.)* FR-356 makes an approval **pinned** to an exact artifact version; a request pinned to a version that was never created is pinned to nothing, and it can be submitted today because the endpoint validates only the `{type}:{slug}@{version}` grammar. The consequence is worse than a bad row: the owning module cannot move an artifact that does not exist, so the request decides without effect and there is nothing for a reader to reconcile the decision against. **Not fixable from the owning module** — resolution needs a lookup per artifact type and DEP-1 forbids `GOV` importing `DATA`–`MON`, so this is a resolver registered *with* governance by each owning module, or a check in each module's own submit path. **Owner: WK-661's peril-structure slice**, which is the first to add a second artifact type to this path and therefore the first where a per-type resolver pays for itself. Until then, a `model:` reference produced by any route in this platform resolves by construction (`02` FR-202's submission holds the row it names), and a decision on a request naming a model that does not exist moves nothing rather than failing — a request nobody can close being the worse of the two. *(Amended 2026-08-22, WK-661's audit-remediation slice.* **Built — and in neither of the two shapes this requirement names.** The fan-out lives in the **route**. `api/approvals.py` already fans out per artifact type for the *decide* direction — `_carry_to_the_artifact`, one call per type, each module's function returning `None` for a request that is not its own — and the route sits above both governance and the owning modules, so DEP-1 is satisfied with no registry and no per-module submit check. `_resolve_the_artifact` mirrors it for the *submit* direction, and `approvals.submit` gained an optional `resolve` callback so governance keeps the **order**: the policy check answers first, because "no approval policy for this artifact type" is the actionable half of the two correct refusals an unpolicied reference earns. This requirement's two options were not wrong so much as incomplete — a resolver registry would have been a second mechanism for a seam that already had one, and the one registry precedent in the codebase, `worker/handlers.register_handler`, is registered from the worker entrypoint and never runs on the API path.* **Six of the twenty artifact types resolve**: `model`, `custom_objective`, `custom_metric`, `peril_structure`, `validation_rule`, `dataset_version`. **A type no module in this build can resolve fails closed**, with the `06`-owned `ARTIFACT_TYPE_NOT_RESOLVABLE` (422). `rating_version` has a policy entry and no module because `03` is unbuilt; thirteen more types have neither. `07`'s `JOB_HANDLER_NOT_REGISTERED` settles what is owed — a platform deployable before every kind has an implementation must **say the capability is absent** rather than accept work it cannot move, and accepting the submission would recreate this very defect one level up. The code is deliberately not `VALIDATION_FAILED`, which the malformed-reference branch still uses correctly: there the caller's input is bad, here it is not. **One divergence stands and is deliberate**: `metrics.resolve_ref` raises `METRIC_REF_UNRESOLVED` where this requirement names `NOT_FOUND`, because `02` §4.13's fit-path caller must tell a stale reference from a missing artifact; the route translates it at the boundary rather than changing the fit path's answer. **Owner for the durable fix: WK-677** — a sibling `resolve_artifact_ref` on `platform.metrics` raising `NOT_FOUND`, alongside moving the three route adapters into their own modules and making `resolve` a required parameter, which is the shape that would be fail-closed by construction rather than by every caller remembering. |

---

## 4. Data contracts

### 4.1 `Role`, `RoleAssignment`, `Permission`

```json illustrative
{
  "role": {
    "slug": "pricing-actuary",
    "name": "Pricing Actuary",
    "permissions": "BUILTIN_ROLES[\"pricing_actuary\"] — see below",
    "builtin": true
  },
  "assignment": {
    "principal_id": "uuid",
    "role_slug": "pricing-actuary",
    "scope": {"kind": "restricted",
              "datasets": ["motor-gb-quote-bind"],
              "model_families": ["motor-*"],
              "rating_algorithms": ["motor-gb"]},
    "granted_by": "uuid", "granted_at": "2026-01-05T09:00:00Z",
    "expires_at": null
  }
}
```

*(Amended 2026-09-30, `RL-1305` item D4, on `CR-1247` Proposal 1 (c): the
example's permission list is replaced by a reference.)* A built-in role's permission set is
**`BUILTIN_ROLES`** in `packages/model-schema/src/model_schema/permissions.py`, the one
definition of the names and of the built-in role sets (ADR-704). This page states what each
name governs (the tables below) and never restates a role's set. The list this example
carried named sixteen permissions, twelve of which the platform never defined. Their
successors are in the tables below.

Notably absent from Pricing Actuary: ~~every `*:approve` permission~~ `approval:decide`
*(amended 2026-09-28, `RL-1236` DP-C: one approval permission)* and
~~`rating_version:deploy_*`~~ `deployment:promote` (R1, FR-347). *(Amended 2026-09-28,
`RL-1232` DP-6.)*

> **An `environments` scope, dated 2026-10-03 (WK-674 Slice 2; `RL-1301` B.4, amending the scope example of `RL-1232` DP-6).** An assignment may be scoped to Environments, as it may be to Datasets: a Deployer limited to `uat` carries `"scope": {"kind": "restricted", "environments": ["uat"]}` in the example's form, and is stored as `scope_type` `environment` with `scope_id` the Environment's id (FR-345). The example above is not rewritten.

> **Superseded 2026-08-18 (WK-661, the custom-objectives slice).** The role above lists
> `custom_objective:author` and `custom_objective:submit`. **Neither exists**, and the built
> surface checks `model:read`, `model:fit` and `model:submit` instead — the same three
> permissions that govern the fits those objectives are for.
>
> The spec was the wrong side. Phase 1's objectives are the §4.5 template catalogue
> (FR-150): choosing `capped_gamma` with a cap is choosing how a model is fitted, by
> the person who fits it, and a permission no role would ever grant separately is vocabulary
> without a decision behind it. The `Permission` enum is closed by design (`06` §3.1) so
> that a screen can enumerate what a role grants; two strings in it that nothing checks are
> exactly what a closed enum exists to prevent.
>
> **The separation this would have bought is intact and is bought elsewhere**: FR-353
> keeps the submitter out of the approval, and `02` FR-163 requires an Approver who is
> not the author. What is *not* settled is Phase 2, where an `expression` objective is
> author-written maths rather than a parameter on a shipped loss — a case for a distinct
> authoring permission that the template catalogue does not make. Recorded as **OQ-632**
> rather than decided here — and **decided later the same day as FR-367**: an
> `expression` objective *does* need `custom_objective:author`, distinct from `model:fit`
> and granted by no built-in role's default set.
>
> **`custom_objective:author` therefore returns to the vocabulary, and the name is reused
> deliberately.** It was removed because nothing checked it and the template catalogue made
> no case for it; it comes back with a case and with its check, which land together in WK-690.
> `custom_objective:submit` does **not** return — the same test fails for it, since
> FR-353 already keeps a submitter out of their own approval. The Pricing Actuary set
> above no longer lists either, which is the point of the decision rather than an omission:
> a permission every fitter holds by default would be the vocabulary-without-a-decision this
> note was written about.

> **Permission catalogue, amended 2026-09-28 (`RL-1236`).** The permission names this spec
> uses and the names the code's closed `Permission` enum defines had drifted: 24 on each side,
> 7 shared. The names below are ruled~~; names whose verdict changes scope wait on a
> maintainer decision and are not listed here~~. *(Corrected 2026-09-29: all four of
> `RL-1236`'s decision points are decided, and every ruled name is listed.)*
>
> **Built and now specified.** Each is checked by the route or service named in `RL-1236`, and
> is part of the closed vocabulary §3.1 describes. *(Amended 2026-09-30, `RL-1305`
> item D4.)* **This table has exactly one row per member of `model_schema.Permission`.** The
> names are the enum's, and this table states their meaning. A gate check holds the two equal
> in both directions (`RL-1305` D1 and D2). A new permission lands in one commit: its row
> here, its enum member, and its check (FR-367). **Check owner** names the Work that builds a
> member's first check, and is empty once a check exists. The eleven members this table
> lacked until 2026-09-30 are added, each with its governing text and that text's source:
>
> | Permission | Governs | Check owner |
> |---|---|---|
> | `dataset:read` | Reading Datasets, Dataset Versions and their validation reports and profiles (the dataset read routes; before 2026-09-30 no `06` text described it, and it was named only in the role example's list, now replaced) and Reference Tables, workspace-wide only (FR-345). *(Amended 2026-10-22, RL-1849, adopted by the maintainer 2026-10-22 17:36:24 BST: this records the pairing the code already has.)* |  |
> | `dataset:write` | Creating Datasets and Dataset Versions, and writing blobs, validation rules and ingestion (`RL-1236` DP-A, which folds `dataset:create_version` into it) |  |
> | `dataset:validate` | Running validation on a Dataset Version |  |
> | `dataset:acknowledge_warning` | Acknowledging a validation `warn` with a justification (§3.3's Dataset Version row, `01` FR-46; §2's Permission term) |  |
> | `model:read` | Reading Models, Model Specs and their diagnostics (the superseded note above: "the built surface checks `model:read`, `model:fit` and `model:submit`") |  |
> | `model:fit` | Fitting a Model, and writing Factors, Bandings and Groupings (`RL-1236` DP-A). It governs catalogue Custom Objectives (FR-366) |  |
> | `model:submit` | Submitting a Model, or a catalogue Custom Objective, for approval (the notes above; FR-367) |  |
> | `custom_objective:author` | Authoring, editing or versioning an `expression` Custom Objective (FR-367) |  |
> | `rating:read` | Reading Rating Algorithms, Sub-graphs, Regression Suites, Rate Tables, Rating Versions and scoring traces, and an Environment's Deployment history (`03` §4.12; `GET /api/v1/environments/{env}/deployments`, WK-674 Slice 2). *(Amended 2026-10-04, `RL-1404`: a Deployment is a rating record; the Environment's own record is `settings:read`'s.)* |  |
> | `rating:write` | Writing Rating Algorithms and Rate Tables, and creating a Rating Version (`RL-1236` DP-A) |  |
> | `rating:submit` | Submitting a Rating Version for approval (the mapped note below) |  |
> | `rating:compile` | Compiling a Rating Version to its Bundle, and running its Regression Suite against that bundle. *(Amended 2026-11-05, `SL-2011`, on the maintainer's entry "2026-11-05 12:14:32 GMT": the capability is the same person's; `rating:write` writes suites and `rating:read` reads runs, each the wrong verb for a run.)* |  |
> | `approval:decide` | Deciding an approval request. Which roles may decide which artifact type is §4.2's `approver_roles` (`RL-1236` DP-C, the note below) |  |
> | `deployment:promote` | Deploying an approved Rating Version to an Environment (`03` FR-267; R1, FR-347; `RL-1232` DP-6) |  |
> | `audit:read` | Reading the audit log *(Decided 2026-11-14, #1497 slice 1, on #1548 (b) (https://github.com/yes-404/gi-pricing-plan/issues/1548#issuecomment-6882618416, "Decided by the maintainer, 2026-11-14"): it is held by the built-in `approver`, `deployer`, `auditor` and `admin`, and not by `analyst` or `pricing_actuary`. The set is `BUILTIN_ROLES`'s, the one source this section names above; this cell records the decision and keeps no second list. `OQ-1726`.)* |  |
> | `score:execute` | Real-time scoring (a Service Account may hold it, FR-347) |  |
> | `score:batch` | Batch scoring (a Service Account may hold it, FR-347) |  |
> | `job:read` | Reading Jobs |  |
> | `job:cancel` | Cancelling a Job |  |
> | `settings:read` | Reading workspace settings, and listing and reading Environments (`07` FR-428, FR-431; `GET /api/v1/environments`, WK-674 Slice 2). *(Amended 2026-10-03, WK-674 Slice 2, on the maintainer's dated decision.)* *(Amended 2026-11-21, #1505, the maintainer's decision of 2026-11-21 (issue comment 7060618416), answer 1: also reading the System status, `GET /api/v1/admin/status` (`07` §5.1, §4.6). Every built-in role holds `settings:read`, so every built-in role may read it.)* |  |
> | `admin:manage_roles` | Changing permissions, roles and role assignments (FR-348), and the workspace Approval Policy (`PUT /approval-policy` requires it, as this spec's route permission table states) |  |
> | `admin:manage_settings` | Changing workspace settings and reference data, and every per-environment setting value: `07` FR-431's settings, and FR-270/FR-271's routing and shadow switches and shadow configuration (DP-D). Each change writes an Audit Event naming the environment, the key, the old value and the new value. Nothing it guards can change which Rating Version prices a live quote |  |
> | `admin:manage_service_accounts` | Creating, rotating and revoking Service Accounts |  |
> | `admin:break_glass` | Break-glass elevation (FR-349). Checked in the service layer, not by a route (`RL-1305` D1). *(2026-12-14, #1494: also by the dependency of `POST /api/v1/break-glass`, FR-349; the service layer still checks it.)* |  |
> | `admin:manage_environments` | The Environment record's lifecycle: create, rename, retire (`07` FR-428). Not its settings, which are `admin:manage_settings`. Its route, WK-674 Slice 2's, is its first check |  |
>
> **Mapped: the same capability under two names; the code's name survives.**
> `rating_version:submit` (the Pricing Actuary set above) is `rating:submit`.
> `custom_objective:submit` was already superseded by `model:submit` (the note above, and
> FR-367). The deploy permission is ruled separately, in ~~the WK-674 ruling~~ `RL-1232` DP-6
> *(2026-09-29)*: it is `deployment:promote`. The spec name is
> kept in this note as the alias for one release: no code ever carried it, so there is no
> code alias to keep.
>
> **Coarse write rights are the Phase 2 catalogue (decided 2026-09-28, `RL-1236` DP-A):**
> `rating_algorithm:write` and `rate_table:write` are `rating:write`, which also covers creating
> a Rating Version, and writing Sub-graphs and Regression Suites (`RL-1309` DP-S1-1). `factor:write`, `banding:write` and `grouping:write` are `model:fit`, which
> also covers fitting. `dataset:create_version` is `dataset:write`, which also covers
> datasets, blobs, validation rules and ingestion. The per-artifact split in the role example
> above is carried to WK-676 (Phase 3, scoped assignments).
>
> **Names used before, and the enum name each maps to** *(added 2026-09-30, `RL-1305` item D4: the aliases of the notes above, as a table the gate check reads)*:
>
> | Name used before | Enum name |
> |---|---|
> | `rating_version:submit` | `rating:submit` |
> | `custom_objective:submit` | `model:submit` |
> | `rating_algorithm:write` | `rating:write` |
> | `rate_table:write` | `rating:write` |
> | `factor:write` | `model:fit` |
> | `banding:write` | `model:fit` |
> | `grouping:write` | `model:fit` |
> | `dataset:create_version` | `dataset:write` |
>
> **One approval permission (decided 2026-09-28, `RL-1236` DP-C):** `approval:decide`. Which
> roles may approve an artifact type is the `ApprovalPolicy` entry's `approver_roles` (§4.2),
> and from Phase 3 also the scope of the assignment. There are no per-type `*:approve`
> permissions.
>
> **Specified and not yet built, carried to the Work that builds it.** A name here is **not**
> an enum member. Its row moves to the table above in the commit that adds the member and its
> check *(table form 2026-09-30, `RL-1305` item D4)*:
>
> | Permission | Owner Work |
> |---|---|
> | `monitor:write` | WK-687 |
> | `alert:acknowledge` | WK-688 |
> | `alert:resolve` | WK-688 |
> | `optimisation:run` | WK-684 |
> | `optimisation:materialise` | WK-686 |
> | `reference_population:upload` | WK-691 |
>
> `reference_population:upload` *(added 2026-11-14 for #1501 (WK-691))* governs supplying a
> Reference Population for a Proxy Assessment (`02` FR-2142; `POST
> /api/v1/models/{id}/proxy-assessments`). The input is special-category data (UK GDPR
> Art. 9), so it is distinct from `model:fit` and, like `custom_objective:author`, **granted
> to no built-in role; a workspace Admin grants it** (decided 2026-11-14 by the lead, on the
> maintainer's behalf by delegation). Reading a stored assessment is `model:read`, because it
> holds aggregates only.

### 4.2 `ApprovalPolicy` (workspace defaults)

```json illustrative
{
  "policies": [
    {"artifact_type": "validation_rule", "approvers_required": 1,
     "approver_roles": ["approver", "admin"], "evidence": ["dry_run_result"]},
    {"artifact_type": "custom_objective", "approvers_required": 1,
     "approver_roles": ["approver"], "evidence": ["objective_certificate"]},
    {"artifact_type": "custom_metric", "approvers_required": 1,
     "approver_roles": ["approver"], "evidence": ["metric_certificate"]},
    {"artifact_type": "model", "approvers_required": 1,
     "approver_roles": ["approver"],
     "evidence": ["diagnostics", "transparency_artifact_if_non_glm", "model_comparison_if_predecessor"]},
    {"artifact_type": "peril_structure", "approvers_required": 1,
     "approver_roles": ["approver"], "evidence": ["reconciliation"]},
    {"artifact_type": "rating_version", "approvers_required": 2,
     "approver_roles": ["approver"],
     "evidence": ["structural_diff", "rate_table_diffs", "regression_run", "dislocation_run", "gipp_check_if_enabled", "change_summary"]},
    {"artifact_type": "deployment", "environment": "prod", "approvers_required": 1,
     "approver_roles": ["deployer"],
     "evidence": ["rating_version_approval", "uat_deployment"],
     "skippable_predecessors": []}
  ],
  "expedited": {"approvers_required": 1},
  "submitter_may_approve": false
}
```

`submitter_may_approve` is not configurable: `false` is the only value a policy accepts (R1).

> **Dated 2026-12-14 (#1495 slice 2, on #1668's decision of 2026-11-14).** The example now validates as
> `model-schema`'s `ApprovalPolicy`, and a test reads it from here. `expedited` is the reduced shape E-b
> decided: `{"approvers_required": n}` only. The reason and the exception log are always required, so they
> are not policy keys, and absent `expedited` means no expedited request is accepted. The example shows a
> workspace that permits one; the default policy does not carry `expedited`, so a workspace opts in.
> Separation of duties is the flat `submitter_may_approve` (S-a), which the policy refuses as `true`.

> **A non-convex Custom Objective needs the policy's count plus one, and that is not a policy
> key** (`02` FR-152; added 2026-10-04, `RL-1362` DP-S3-4). When the latest
> certificate of a submitted `custom_objective` version has a `convexity` check with status
> `violated`, the request's `approvers_required` is the matching entry's `approvers_required`
> plus one. That is two under the defaults above and three under a policy of two. It applies to
> both objective kinds. When FR-385 is built, it applies to the expedited count too. It is
> stored on the request row (§4.3) at submission, and no policy can configure it, for R1's
> reason: a rule that a policy edit can remove is not a rule. It replaces the entry's former
> `"escalation": {"when": "certificate.convexity == 'violated'", "approvers_required": 2}`. That
> was an absolute count, which added nobody under a policy of two, and the model never accepted
> it (`FD-1281`).

> **The `deployment` entry in `DEFAULT_POLICY`, dated 2026-10-03 (WK-674 Slice 2; `RL-886`).** The `deployment` entry above, for `prod`, is added to `DEFAULT_POLICY` in `model-schema` by this slice. `RL-886` ruled that the spec was right and the code was one entry short: §3.3's floor already names `deployment` (FR-364), and `submit` refused a Deployment Request with "no approval policy for this artifact type" for want of the entry. Its `environment` is an Environment's slug (`07` §4.2).

> **`skippable_predecessors`, dated 2026-10-03 (WK-674 Slice 2; `RL-1296`).** The `prod` entry above carries the field that `OQ-1234` decided (`03` FR-429; `07` FR-429's amendment of 2026-09-30). It names the predecessor Environment slugs a deployment into the entry's environment may skip, and is empty by default, so no skip is permitted until a workspace lists one. `ApprovalPolicyEntry` refuses a non-empty value unless the entry's `artifact_type` is `deployment` and it names an `environment`: an unqualified entry applies to every environment, and a skip listed there would grant one to all of them. The reason for a skip is always required and is not configurable; it is the `uat_deployment` evidence item's `PromotionSkip.reason` (`03` §4.12).

> **`checklist`, dated 2026-12-14 (#1495 slice 1; FR-352).** An entry may list `checklist` items, each `{"key": …, "label": …}`. A `key` is lower-case letters, digits and hyphens, starting with a letter or a digit, at most 64 characters, and is unique within the entry; a `label` is at most 200 characters. The list is empty by default, and no entry above lists an item, so no submission is asked for one until a workspace adds it. A submission answers by key (FR-352, §4.3). An entry lists at most 100 items, the most a submission may answer (added 2026-12-14, on the review of #1495 slice 1).

> **`approximation_deviation` and `dislocation_baseline_environment`, dated 2026-10-10 (WK-673 Slice 5; `RL-1264` DP-3 (b); RL-1504).** The `rating_version` entry carries FR-224's threshold, `{"quantile": 0.99, "max_abs_change_pct": 10}` by default, and the Environment whose live version is FR-257's baseline, `"prod"` by default. Both are refused on any other artifact type. An entry that leaves the threshold unset is governed by the default; a workspace sets its own value in its policy, and no value switches the gate off. Neither is a Setting (`07` FR-446 does not reach them). The default was ruled with these stated assumptions, not measured data: the per-policy deviation ln(approximation ÷ exact) is normal with mean 0; the premium deviation equals the model deviation; its spread is s × √(1 − R²) with s = 0.5 or 0.3. Under them it admits GLM approximations from R² ≈ 0.994 (s = 0.5) or 0.983 (s = 0.3). It is re-read against Slice 5's first observed quantiles.

> **`risk_tier` joins the entry shape in Phase 3 with FR-365** (OQ-636, decided
> 2026-08-18): an entry may carry `"risk_tier": 1`, and an entry **without** one applies to
> every tier. That default is what keeps this document true as written — the defaults above
> gain nothing and lose nothing, and a workspace that never tiers a Model Family sees no
> change at all. Tier is read from the artifact's Model Family or Rating Algorithm, never
> from the version under approval.

> **These defaults sit on top of §3.3's floor, and may only add to it (FR-364, OQ-639 decided
> 2026-08-18).** An entry whose `evidence` omits a floor kind for its artifact type is refused when
> the policy is saved. The enforced floor is: `validation_rule` — `dry_run_result`;
> `custom_objective` — `objective_certificate`; `custom_metric` — `metric_certificate`; `model` —
> `diagnostics` and `transparency_artifact_if_non_glm`; `rating_version` — `structural_diff`,
> `regression_run` and `dislocation_run`; `deployment` — `rating_version_approval` and
> `uat_deployment`. `peril_structure` has an **empty** floor — not for want of a §3.3 row, which it
> has had since 2026-08-14, but because its reconciliation half is enforced structurally and its
> per-peril approvals half is enforced at approval *(amended 2026-10-09, RL-1457: it read "is unqueryable" until A-1 built the approval carry; deciding `approve` on a Peril Structure now refuses `422 EVIDENCE_INCOMPLETE`, naming each component model — `frequency_model`, `severity_model`, `burning_cost_model`, or a `separate_model` treatment's `excess_model` — whose status is not `approved`, and rolls the decision back. Neither half is an evidence kind a policy entry stores, so the floor stays empty)*. Submission checks the union of the floor and the entry,
> so an older stored policy cannot sit below it either.
>
> *(Corrected 2026-08-29, WK-671 Slice 2. This restatement named four artifact types while the
> enforced floor held six, so mechanism (i) — the reader of the defaults sees what they may not
> drop below — was two thirds true; and it still carried the "`peril_structure` has no §3.3 row"
> premise that FR-364's own 2026-08-22 amendment had already withdrawn. Ruled in `docs/rulings/RL-00885-finding-1-the-rating-version-evidence-floor-stands-the-specification-is-the-side-that-moves.md` RL-885.)*
>
> **Which is also where this document was ahead of the build, recorded rather than quietly aligned
> (`CLAUDE.md` §0).** The `model` entry above lists `transparency_artifact_if_non_glm` and
> `model_comparison_if_predecessor`; `DEFAULT_POLICY` in `model-schema` shipped `diagnostics` alone,
> and the `rating_version` entry above lists six kinds against the three it ships. The **defaults in
> code were right for the day they were written** — an uncheckable kind fails closed (R4), so a
> default naming `model_comparison_if_predecessor` would have refused every model submission — and
> the page was right about the destination. FR-364 is what reconciles them: the checkable kinds
> become the enforced floor and move into `DEFAULT_POLICY`, the rest keep their place here with an
> owner. `transparency_artifact_if_non_glm` is the kind's name on both sides from 2026-08-18; the
> submission check had been answering a kind it called `transparency_artifact`, so a workspace that
> copied the name off this page got a fail-closed refusal for evidence it had.

> **`peril_structure` added 2026-08-18 (WK-661, the peril-structure slice).** `02` FR-191
> has made a Peril Structure approvable since Phase 0, and `peril_structure` has been in
> `ARTIFACT_TYPES` for as long — but with no entry here, `submit` refuses it with "no
> approval policy for this artifact type". That is a *correct* refusal, which is what made
> it invisible: the machine was working exactly as FR-354 specifies, on an artifact
> nobody could ever approve.
>
> Its evidence is the **reconciliation**, because `02` FR-190 makes that the coherence
> check an approver is being asked to accept. It is enforced structurally as well as by
> policy: `reconciled` is the only state with an edge into `review`, and a reconciliation
> whose status is `fail` is refused at submission — the tolerance is the submitter's own
> declaration, so missing it is failing a test they set themselves.
>
> This is an **addition** to §3.3's evidence floor and removes nothing, so it sits inside
> OQ-639's recommendation rather than pre-empting it.

> **`custom_metric` added 2026-08-20 (WK-661, the custom-metrics slice).** `02` FR-154
> gives a Custom Metric the same lifecycle and grammar as a Custom Objective, and
> `platform.metrics._require_evidence` has expected this entry since the slice that added
> `submit` — but with no entry here, `certified -> review` refused with 409 in every
> workspace, on "no approval policy for this artifact type", before `_require_evidence` was
> ever reached. The approval lifecycle was unreachable without it, the same defect class as
> `peril_structure` above.
>
> Its evidence is the **metric certificate**, mirroring `custom_objective`'s
> `objective_certificate`, because `02` FR-157 makes certification the check an
> approver is being asked to accept.
>
> This is an **addition** to §3.3's evidence floor and removes nothing, so it sits inside
> OQ-639's recommendation rather than pre-empting it.

### 4.3 `ApprovalRequest` and `ApprovalDecision`

```json schema=ApprovalRequest
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "workspace_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "artifact_ref": "rating_version:motor-gb@27",
  "artifact_type": "rating_version",
  "submitted_by": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "submitted_at": "2026-09-12T14:02:00Z",
  "change_summary": "AD frequency model refit on 2026H1 data; driver-age relativities softened at young ages; minimum premium raised to £280.",
  "status": "review",
  "decisions": [
    {"approver_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "decision": "approve", "at": "2026-09-13T10:11:00Z",
     "comment": "Dislocation is within the agreed envelope; young-driver softening is supported by the refit and the GIPP evidence is clean."}
  ],
  "approvers_required": 2, "approvers_recorded": 1
}
```

The block above validates as an `ApprovalRequest`. The block below is FR-352's full submission:
`change_summary`, with the `expedited`, `evidence_bundle`, `checklist` and `flags` keys, as the example
first printed them.

```json illustrative
{
  "change_summary": "AD frequency model refit on 2026H1 data; driver-age relativities softened at young ages; minimum premium raised to £280.",
  "expedited": false,
  "evidence_bundle": {
    "structural_diff": "blob:sha256:…",
    "rate_table_diffs": ["rate_table:motor-driver-age-relativity@5→@6"],
    "regression_run": "uuid",
    "dislocation_run": "uuid",
    "gipp_check": "uuid",
    "model_dossier": "dossier:motor-gb@27-v1"
  },
  "checklist": [
    {"item": "Dislocation reviewed with the pricing committee", "checked": true, "by": "uuid"},
    {"item": "GIPP check passing", "checked": true, "by": "uuid", "auto_verified": true},
    {"item": "Reinsurance impact considered", "checked": true, "by": "uuid"}
  ],
  "flags": []
}
```

> **Dated 2026-11-05 (`RL-2054` row 19, FD-1381; `RL-1522` DP-4 (a)).** The first block validates against
> `model-schema`'s `ApprovalRequest`. The second block is FR-352's full submission, which is **ahead of the
> code**: `expedited`, `evidence_bundle`, `checklist` and `flags` are not fields of the shape now, and
> FR-352's checklist and evidence limbs are owned by WK-677. FR-352 is not amended by this note.

> **Dated 2026-12-14 (#1495 slice 1).** Two of the second block's keys now have a shape. `checklist` is a
> field of the submission (`ApprovalSubmission`), and each answer is `{"key": …, "checked": …}`. It is not
> the example's `item`, `by` and `auto_verified` form, which stays illustrative. The request gains
> `evidence_ids`, the `{kind}:{id}` strings its submitting path resolved (FR-356); `[]` when none were passed.
> `expedited`, `evidence_bundle` and `flags` are still not fields of the shape. **Superseded 2026-12-14** for `expedited` by the note that follows (#1495 slice 2).
> A submission carries at most 100 answers (added 2026-12-14, on the review of #1495 slice 1; FR-352).

> **Dated 2026-12-14 (#1495 slice 2; FR-385).** `expedited` and `expedited_reason` are fields of the
> submission (`ApprovalSubmission`): the marker, `false` by default, and its reason, required exactly when the
> marker is set. The request (`ApprovalRequest`) carries `expedited` only. The reason is stored with the
> request and shown only to a holder of `audit:read`, in the exception log's entries (`ApprovalException`).
> `evidence_bundle` and `flags` are still not fields of either.

*Amended 2026-10-05 (WK-1178), on `RL-1522` DP-1 and DP-4.* A decision's value is
the act: `approve`, `reject` or `request_changes`, as §5.1's decide row and the glossary's
Approval Decision entry write it. The request's `status` is the state that act produces
(`approved`, `changes_requested`, `rejected`). The example wrote the participle `approved`
as a decision value, which mixed the two value sets. The example illustrates FR-352's full submission. Its
`expedited`, `evidence_bundle`, `checklist` and `flags` are not fields of the `ApprovalRequest`
the API returns: FR-352's checklist and evidence limbs are WK-677's, and a Deployment Request's
pinned evidence lives on the Deployment Request (`RL-1301` A.2). The example is not a key list.
**Superseded 2026-12-15** for `expedited` by the 2026-12-14 note above (#1495 slice 2): the request carries it.
The authoritative shape is `model-schema`'s `ApprovalRequest` (ADR-704).

### 4.4 `Dossier` structure

Generated sections, in order (R3). Each cites the artifacts it drew from.

| § | Section | Source |
|---|---|---|
| 1 | Purpose, scope, and intended use | Commentary Block (attributed) |
| 2 | Data — dataset versions, lineage, period, volumes | `01` Dataset Version, lineage |
| 3 | Data quality — validation report summary, acknowledged warnings and their justifications | `01` Validation Report |
| 4 | Factors — definitions, intents, bandings and groupings with methods and rationale | `02` Factor / Banding / Grouping |
| 5 | Model specification — type, family, link, offset, weights, objective (incl. custom objective and its certificate) | `02` Model Spec, Objective Certificate |
| 6 | Results — coefficients/relativities with standard errors, or booster summary | `02` Fit Result |
| 7 | Diagnostics — train vs holdout, A/E, lift, calibration, CV | `02` Diagnostics |
| 8 | Transparency — GLM approximation, SHAP summary, fidelity statement | `02` Transparency Artifact |
| 9 | Peril structure and reconciliation | `02` Peril Structure |
| 10 | Rating structure — DAG summary, rate tables, constraints, premium ladder | `03` Rating Algorithm, Rate Tables |
| 11 | Impact — dislocation, attribution, regression results | `03` Dislocation, Regression |
| 12 | Commercial — optimisation run, constraints, elasticities | `04` Optimisation Run |
| 13 | Compliance — GIPP evidence, price walking, fairness constraints and rationales | `04` GIPP Check |
| 14 | Monitoring plan and live performance to date | `05` Monitors, Results |
| 15 | Limitations and known issues | Commentary Block (attributed) |
| 16 | Approval history and attestations | This module |
| 17 | Appendix — artifact references with content hashes | All |
| 18 | Regulatory considerations — material factors arising from customer-outcome obligations, and what was allowed for | Commentary Block (attributed), FR-362 |
| 19 | Assumption consistency — material assumptions against those used for business planning, reserving and capital, and any material inconsistency | Commentary Block (attributed), FR-362 |

> **18 and 19 added 2026-08-18 with FR-362** (OQ-638), appended rather than slotted in beside §13's compliance material because the numbers are cited from other documents and behave like every other identifier here (`CLAUDE.md` §5). They carry TAS 200 v2.0's P1.1 and P1.2/P1.4 respectively.
>
> **They are not part of FR-378's mandatory two**, and the distinction is deliberate rather than an oversight. FR-378 governs what an *approver* must be given before a submission is accepted, and the answer stays exactly two blocks. These two serve a different reader — someone assessing the work against TAS 200 — so they are required for a dossier to be **complete for that purpose**, and a workspace outside the standard's geographic or membership scope may leave them empty without blocking an approval. Making them mandatory at submission would have quietly turned "exactly two" into four, which is the boilerplate slope OQ-637 was decided to avoid.

### 4.5 `AuditEvent`

*(Dated note, 2026-10-18, WK-674 Slice 5, on the maintainer's (by delegation) entry "2026-10-18 23:22:15 BST" in `to-lead.md`: this module keeps no table of action names. The action `deployment.switched` (FR-268) is `03`'s, named and defined once in `03` §5.1's list of this Work's audit actions; it is chained and verified like every other event here.)*

```json schema=AuditEvent
{
  "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "workspace_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
  "at": "2026-09-13T10:11:00.482Z",
  "actor": {"kind": "user", "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "display": "a.actuary@insurer.example"},
  "source": "ui",
  "action": "rating_version.approved",
  "entity_ref": "rating_version:motor-gb@27",
  "before": {"status": "review", "approvers_recorded": 1},
  "after": {"status": "approved", "approvers_recorded": 2},
  "justification": "Dislocation within the agreed envelope; GIPP clean.",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "job_id": null,
  "prev_event_hash": "sha256:3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e3b8e",
  "event_hash": "sha256:9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c"
}
```

*`entity_ref` names the subject of the event: an `ArtifactRef` when the subject is an artifact, a scoped `type:name` otherwise. *(Recorded 2026-08-26, OQ-653.)*

*(Dated note, 2026-11-21, #1497 slice 3, FR-369, on #1783 C4: an artifact subject's `entity_ref` is its `ArtifactRef`, `{type}:{slug}@{version}`. Its slug is never an identifier, and an unversioned artifact (a Dataset) is `@1`. *(Dated sentence, 2026-12-14, #1497 slice 3: a Reference Table is versioned (FR-70). Its creation is recorded under `reference_table:{slug}@1`, the reference of its first version, so that version's history begins with the creation; until a version is loaded, that history holds only the Reference Table's creation and, until #2122 is decided, the creation event of a Source with the same slug.)* Eight writers wrote a uuid or no version; they now write the subject's own ref: the ingestion and schema-correction events of a Dataset Version, a Dataset's dictionary, owner and subject-purge events, a Dataset Version's recorded splits, a Reference Table's creation, and a Model's transparency artifact. A ninth, a Dataset Version's status change, already wrote the subject's own ref; its placeholder fallback, which no code path reached because no code deletes a Dataset, is removed. **Stored rows keep the refs they were written with (FR-370):** a history read by exact `entity_ref` starts, for those events, at this change, and the platform does not look the old uuid forms up.)*

*(Dated note, 2026-12-14, #1497 slice 3, FR-369: two of those writers now read their subject before they record, and refuse one that is not in the caller's workspace. `purge_subject` reads the Dataset after the Admin check: an unknown Dataset, or one in another workspace, is `404 NOT_FOUND`, and no purge row or event is written (`01` FR-81). `record_transparency` reads the Model: an unknown Model, or one in another workspace, is `404 NOT_FOUND`, and no transparency row or event is written. Before, each wrote its row and event in the caller's workspace under the id it was sent.)*

*(Dated note, 2026-12-12, #2093, FR-383, on the decision of 2026-12-11 on #2093: a Dataset Version's `dataset_version.ingested` and `dataset_version.schema_corrected` events are recorded with its own `ArtifactRef`, so its history holds them beside `dataset_version.created`. Events stored before this change keep the reference they were written with and are not rewritten: the ingestion event's `dataset_version:<dataset uuid>@<n>` and the schema correction's `dataset_version:<version uuid>`. The history matches the canonical reference only, so it does not show those earlier events. The Dataset slug grammar admits a lowercase uuid, so a Dataset whose slug is the uuid that an older ingestion event used in place of a slug finds that older event in its own history, within the same workspace; no event recorded after this change carries a uuid in place of a slug.)*

*(Dated note, 2026-11-14, #1497 slice 4, on #1783 C1 and Q3 (a2), extended 2026-11-15 (#1858): a return from `review` is written as `<type>.returned` for `model`, `custom_objective`, `custom_metric` and `peril_structure`, **whichever decision ends in the return state: `request_changes`, `reject` and `withdraw` alike**. FR-355 names the state an artifact returns to and no audit action, so this note is where the action is named. Before, these four wrote the forward state's name for the return (`model.fitted`, `custom_objective.certified`, `custom_metric.certified`, `peril_structure.reconciled`), so one name meant two transitions. **The decision is read through the request:** the request id in a `<type>.returned` event's `after` (`approval_request_id`) names the approval request, whose decision event (`approval_request.<decision>`, with the approver's comment as its justification; `approval_request.withdrawn` for a withdrawal) shares its entity and trace. A subject created by its own submission has no state to return to: a Deployment Request that a request for changes ends `rejected` (FR-355, amended 2026-10-04) keeps its own action `deployment_request.rejected`, and the Validation Rule return (`validation_rule.draft`) and `rating_version.returned_to_draft` are unchanged. **Stored rows keep the old spelling (FR-370), and the readings differ:** `action=<type>.returned` finds new and legacy returns (a legacy return is the legacy name with `before.status` `review`); `action=<type>.<state>` (for example `model.fitted`) finds forward transitions and legacy returns but NOT new returns; `q` matches stored names only. **One rule for the audit explorer and the artifact history:** the stored `action` is always shown as stored; where an event is recognised as a legacy return, the response the two views read carries the derived `current_action` (`<type>.returned`) beside it (derived, not stored, not exported), and a view shows both. The history API no longer replaces the stored name. **The export is the record:** neither the JSON Lines export nor the CSV carries `current_action`, so an exported line is the stored event and nothing derived, and a customer verifies the chain from it.)*

*(Dated note, 2026-12-14, FR-372: the numbers in `before` and `after`. Until this date the canonical form above did not say how a number is written. `audit.record()` now writes each number in the form the store hands back, before the hash: `-0.0` is written as `0.0`, and a float that is integral with a magnitude of 1e16 or more is written as that int. At the audit record, a float that is not finite, or a value that is not JSON (a `Decimal`, a date), is refused with `422` `AUDIT_VALUE_NOT_REPRESENTABLE`, naming its path in the event (for example `after.exposure_per_parameter`) and never the value (NFR-499), and no event is written. A route that stores the same value in its own record before the event (a custom metric's parameters, a workspace setting) meets the value there first; refusing it at that route's own validation is the route's rule, not this note's. Only `before` and `after` carry such values: every other hashed field has a fixed shape or is text. The canonical bytes, the hash and every stored event are unchanged.)*

*(Dated note, 2026-11-15, #1839, FR-373: the `AuditAnchor` is what `POST /api/v1/audit/anchor` returns and what the `audit.anchored` event carries in `after`. The example is tagged `schema=AuditAnchor`, and the spec-example check validates it against `model_schema.AuditAnchor`.)*

```json schema=AuditAnchor
{
  "statement": {
    "anchor_version": 1,
    "workspace_id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01",
    "head_sequence": 41822,
    "head_event_hash": "sha256:9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c9f2c",
    "anchored_at": "2026-11-15T10:11:00.482Z",
    "key_id": "sha256:4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d4a1d",
    "previous_key_id": null
  },
  "algorithm": "Ed25519",
  "public_key": "<base64 of the 32 raw public-key bytes>",
  "signature": "<base64 of the 64 signature bytes>"
}
```

### 4.6 `ArtifactHistory`

*(Added 2026-11-14, #1497 slice 7, FR-383.)* The response of `GET /api/v1/artifacts/{ref}/history` (§5.1): the events written under exactly one `ArtifactRef`, oldest first. Each entry has the same shape for every artifact type. `transition` is `{from, to}` read from `before.status` and `after.status` when both are present and differ, else `null`. `diff` lists the fields the event changed, with a dotted `path` for nested state; a list is one value. An event stored before §4.5's `<type>.returned` rename, whose `before.status` is `review`, is shown under its stored name, with `current_action` (`<type>.returned`) beside it; `current_action` is `null` for every other event, and is derived, never stored.

```json schema=ArtifactHistory
{
  "ref": "rating_version:motor-gb@27",
  "events": [
    {
      "sequence": 41,
      "at": "2026-09-13T10:11:00.482Z",
      "actor": {"kind": "user", "id": "0190b5a2-7c3e-7a10-9d21-4f6b8c2e1a01", "display": "a.actuary@insurer.example"},
      "source": "ui",
      "action": "rating_version.approved",
      "transition": {"from": "review", "to": "approved"},
      "justification": "Dislocation within the agreed envelope; GIPP clean.",
      "diff": [
        {"path": "approvers_recorded", "before": 1, "after": 2},
        {"path": "status", "before": "review", "after": "approved"}
      ],
      "job_id": null,
      "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"
    }
  ]
}
```

---

## 5. Interfaces

### 5.1 REST API

| Method | Path | Purpose | Permission |
|---|---|---|---|
| `GET` | `/api/v1/me` | Current principal, roles, effective permissions. `roles` lists the principal's live assignments (not revoked, not expired). *(Added 2026-12-14, #1494.)* | `authenticated` |
| `GET` | `/api/v1/me/workspaces` | The principal's own memberships, unscoped — the list first selection chooses from (FR-396) | `authenticated` |
| `POST` | `/api/v1/me/workspace` | Audits a switch into both chains; an absent `Workspace-Id` is `left=None`, the first selection (FR-396) | `authenticated` |
| `GET` | `/api/v1/roles` | List roles (FR-344) | `admin:manage_roles` |
| `POST` | `/api/v1/roles` | Create a role (FR-344) | `admin:manage_roles` |
| `POST` | `/api/v1/role-assignments` | Assign a scoped role (FR-345) | `admin:manage_roles` |
| `POST` | `/api/v1/break-glass` | Time-boxed elevation with reason (FR-349) | `admin:break_glass` |
| `GET` | `/api/v1/approval-policy` | Read the workspace policy (FR-354) | `authenticated` |
| `PUT` | `/api/v1/approval-policy` | Update the workspace policy (FR-354) | `admin:manage_roles` |
| `POST` | `/api/v1/approval-requests` | Submit an artifact; validates evidence and checklist (FR-352) *(Clarified 2026-10-05, `RL-1524` DP-2: a Rating Version is submitted through its own route, `POST /api/v1/rating-versions/{id}/submit` (`03` FR-260 (1)), which moves it to `review` and opens its request. This route refuses a Rating Version that is not in `review` with `APPROVAL_SUBJECT_NOT_IN_REVIEW` (FR-351).)* | `authenticated` |
| `GET` | `/api/v1/approval-requests?assigned_to=me&status=review` | Approvals inbox (FR-358) | `authenticated` |
| `GET` | `/api/v1/approval-requests/{id}` | Request with resolved evidence inline | `authenticated` |
| `POST` | `/api/v1/approval-requests/{id}/decide` | `approve` / `reject` / `request_changes` + comment (FR-353/355) | `approval:decide` |
| `POST` | `/api/v1/approval-requests/{id}/withdraw` | Withdraw before deployment (FR-357) | `approval:decide` |
| `GET` | `/api/v1/approval-exceptions` | The exception log: every expedited request, whatever its status, newest first, each with its reason; read-only, cursor-paginated (FR-385) *(Added 2026-12-14, #1495 slice 2.)* | `audit:read` |
| `POST` | `/api/v1/attestations` | Record a periodic review (FR-361) | `approval:decide` |
| `GET` | `/api/v1/audit?actor=&entity=&action=&from=&to=&q=` | Query the audit log (FR-371) *(Amended 2026-11-15, #1858: `from` and `to` carry a UTC offset (for example a trailing `Z`). A bound without one, or a pair mixing the two, is `422` `VALIDATION_FAILED`, and the detail names the parameter and never echoes the value. Before, a bound without an offset was read in the API process's local timezone, so a range could shift without notice. The same rule holds on `GET /audit/verify` and `GET /audit/export`.)* | `audit:read` |
| `GET` | `/api/v1/audit/verify?from=&to=` | Verify the hash chain (FR-372) *(Amended 2026-11-14, #1497 slice 1, on #1809 C: `from` and `to` are optional. With neither, the whole workspace chain is verified, and that form is NFR-521's proof. With either, the contiguous sequence span they select is verified. The spec was right that a range exists and wrong to give only the range form, which left NFR-521 with no stated proof form. The code was right to verify the whole chain and wrong to take no range: unknown query parameters are dropped, so `?from=` was accepted and silently ignored.)* *(Amended 2026-11-15, #1858, on its audit: `from` and `to` carry a UTC offset, and a bound without one is `422` `VALIDATION_FAILED` (the detail names the parameter and never echoes the value; the same rule is on `GET /audit` and `GET /audit/export`). `from` after `to` is `422`. On a break the response's `last_sequence` is the last event actually verified, which is not the sequence before the break when an event is absent.)* *(Amended 2026-12-14, FR-372: the response lists every row that did not verify in `breaks`, in sequence order, each with `sequence`, `event_id`, `reason` and `kind` (`number_form` or `content`); at most 1000 are listed, `break_count` counts them all and `breaks_truncated` says when the list is cut. `broken_at_sequence` and `reason` remain the first break, and `first_sequence`, `last_sequence` and `events_checked` describe the span verified before it, as before.)* | `audit:read` |
| `POST` | `/api/v1/audit/anchor` | Export a signed chain head for external anchoring (FR-373) *(Dated line, 2026-11-15, #1839: **200** `AuditAnchor` (§4.5); **409** `AUDIT_CHAIN_BROKEN` when the chain does not verify, with nothing signed and no event appended; **503** `AUDIT_ANCHOR_KEY_UNCONFIGURED` when no signing key is set. The cell stays `audit:read`, decided with #1547.)* | `audit:read` |
| `GET` | `/api/v1/audit/export` | Export CSV/JSON *(Amended 2026-10-17, SL-1709, FD-1684: **200** `text/csv` for `format=csv` (the default), or JSON Lines, `application/x-ndjson`, one audit event per line, for `format=json`.)* *(Amended 2026-11-14, #1497 slice 5, on Q5 (b) and FR-371: the export takes the query's filters (`actor`, `entity`, `action`, `from`, `to`, `q`). **JSON Lines is the evidence form**: one `AuditEventRecord` (`AuditEvent` plus `sequence`) per line, so each hash and link recomputes from the file with `model_schema`. **The CSV is a report**, with the two hashes but not the whole event, and cannot be recomputed. A filtered export is the matching events with gaps, so the chain is checked by `/audit/verify`, not from the file.)* *(Amended 2026-11-15, #1858: `from` and `to` carry a UTC offset; a bound without one is `422` `VALIDATION_FAILED`, as on `GET /audit`.)* | `audit:read` |
| `POST` | `/api/v1/dossiers` | **202** Generate a dossier for an artifact (FR-376) | `audit:read` |
| `GET` | `/api/v1/dossiers/{id}?format=html\|pdf\|bundle` | Render / export (FR-379) | `audit:read` |
| `POST` | `/api/v1/dossiers/{id}/commentary` | Add/update an attributed Commentary Block (FR-377) | `approval:decide` |
| `POST` | `/api/v1/regulatory-exports` | **202** Point-in-time evidence archive (FR-382) | `audit:read` |
| `GET` | `/api/v1/artifacts/{ref}/history` | Uniform history view (FR-383) | `audit:read` |
| `GET` | `/api/v1/artifacts/{ref}/dependencies?direction=up\|down` | Blast radius (FR-384) | `audit:read` |

 *(Added 2026-11-05, `RL-1483` item 1, `SL-2011`: the `Permission` column. Each cell is the permission name(s) from `06` §4.1, `authenticated` or `open`; a row with two methods is one row per method. The approval-request and approval-policy cells are the former `Route | Requires` table (below). **The cells of the routes not yet built (`GET`/`POST /roles`, `POST /role-assignments`, `POST /break-glass`, `POST /attestations`, `POST /audit/anchor`, the dossier routes, `POST /regulatory-exports` and the two artifact reads) are the proposal for routes that do not exist; the pin reads built routes only, and `OQ-2015` decides them before each route is built.**)*

*(Dated line, 2026-11-14, #1497 slice 1, on #1547 and #1548 (b): `POST /audit/anchor` and `GET /artifacts/{ref}/history` are decided as declared, `audit:read`. The history cell follows `OQ-1726`, decided the same day (§10). The cells do not change; the pin reads each row when its route is built.)*

*(Dated note, 2026-10-12, on the maintainer's (by delegation) entry "2026-10-12 01:30:34 BST — SL-1527 condition 4" in `to-lead.md`, which decides `CR-823` Q2(a) (`docs/closures/CR-00823-plan-review-5-at-wk-664-s-close.md`, lines 55 to 58) as that record recommends: the three routes `GET`/`POST /api/v1/roles`, `POST /api/v1/role-assignments` and `POST /api/v1/break-glass` above are **spec-ahead-of-phase**. They are owned by `WK-676` (Phase 3, "Full scoped RBAC, custom roles, break-glass", which owns FR-342 to FR-349), and none is built in Phase 2: the machinery exists at the service layer only (`rbac.py`). A caller who copies this table gets a 404 on those three until `WK-676` delivers them. Finding: `FD-1658` (working id 9801; a product identifier is the spec's, this id is the findings family's). No membership route is specified here (FR-350 is Phase 3), so there is no second finding.)*

*(Dated line, 2026-12-11, #1494: `GET` and `POST /api/v1/roles` are built (FR-344). The note above is left as written; `POST /api/v1/role-assignments` and `POST /api/v1/break-glass` are still not built.)*

*(Dated line, 2026-12-14, #1494: `POST /api/v1/role-assignments` is built (FR-345). `POST /api/v1/break-glass` is still not built.)*

*(Dated line, 2026-12-14, #1494: `POST /api/v1/break-glass` is built (FR-349). The two lines above are left as written.)*

*(Dated note, 2026-11-05, `RL-1483` item 1, `SL-2011`: the blockquoted `| Route | Requires |` table that stood here since 2026-08-15 is **folded into the `Permission` column above**: one declaration, not two. Its six rows are the cells of the approval-request and approval-policy rows; nothing in them changed. The prose below is that note's reasoning, kept because it explains the `authenticated` cells.)*

> **Permissions on this table, stated 2026-08-15 after an independent audit.** Four of
> these six require **authentication only**, and nothing said so — a route sweep found them
> answering a principal holding no roles at all, which read as a hole until the handlers
> were read.
>
> **Submitting is asking.** The module owning the artifact has already decided whether this
> principal could create it; gating the ask as well would stop an analyst who built a model
> from putting it forward. Reading the queue and the policy follow from FR-358's purpose:
> an approvals inbox that only approvers could see would hide from a submitter what is
> waiting on whom, and the policy is the rule everyone is being held to.
>
> All four remain **workspace-scoped** — a caller sees their own workspace and no other —
> and none of them decides anything. The deciding routes carry `approval:decide`, and
> FR-353's separation of duties is enforced in three independent layers, database
> constraint included.

**Error codes owned by this module:** `PERMISSION_DENIED`, `SCOPE_DENIED`,
`SUBMITTER_CANNOT_APPROVE`, `AUTHOR_CANNOT_APPROVE`, `APPROVAL_AUTHOR_UNRESOLVED`,
`APPROVAL_SUBJECT_NOT_IN_REVIEW`, `APPROVAL_BY_EVIDENCE_AUTHOR`,
`DUPLICATE_APPROVER`, `EVIDENCE_INCOMPLETE`,
`POLICY_BELOW_EVIDENCE_FLOOR`, `CHECKLIST_INCOMPLETE`, `ARTIFACT_FLAGGED`,
`APPROVAL_PINNED_ARTIFACT_CHANGED`, `APPROVAL_ALREADY_DECIDED`,
`WITHDRAW_AFTER_DEPLOY_FORBIDDEN`,
`BREAK_GLASS_REASON_REQUIRED`, `AUDIT_CHAIN_BROKEN`, `ATTESTATION_OVERDUE`,
`ARTIFACT_TYPE_NOT_RESOLVABLE`, `APPROVAL_OUTSIDE_DECISION_PATH`,
`AUDIT_ANCHOR_KEY_UNCONFIGURED`, `ROLE_ALREADY_EXISTS`, `ROLE_ALREADY_ASSIGNED`, `BREAK_GLASS_ALREADY_ACTIVE`, `AUDIT_VALUE_NOT_REPRESENTABLE`. *(`BREAK_GLASS_ALREADY_ACTIVE` added 2026-12-14, #1494 and #1980, FR-349 and FR-345: **409**, the principal holds the same role live at the same scope by an emergency grant; the detail gives that grant's expiry and nothing else.)* *(`AUDIT_VALUE_NOT_REPRESENTABLE` added 2026-12-14, FR-372 and §4.5: **422**, a value in an audit event's `before` or `after` that the audit record cannot store, a float that is not finite or a value that is not JSON; the problem names the value's path in the event and never the value (NFR-499), and no event is written. A route that stores the value elsewhere before the event answers by its own rule (§4.5's dated note of 2026-12-14).)* *(`ROLE_ALREADY_ASSIGNED` added 2026-12-14, #1494 and #1980, FR-345: **409**, an identical live ordinary role assignment, the same principal, role and scope, already exists; the problem names nothing the caller did not send.)* *(`ROLE_ALREADY_EXISTS` added 2026-12-11, #1494, FR-344: **409**, a custom role's slug is already used in its workspace, a built-in role's slug included; the refusal of an existing thing has its own code, not the generic validation code.)* *(`AUDIT_ANCHOR_KEY_UNCONFIGURED` added 2026-11-15, #1839, FR-373 (4): **503**, a deployment that has not configured the signing key, not a client error; `AUDIT_CHAIN_BROKEN` is first raised by the same route, as **409**.) *(`APPROVAL_BY_EVIDENCE_AUTHOR` added 2026-09-28, `PL-1189`,
the deputy's decision on audit finding F4: 403, FR-353's golden-quote delta rule. `APPROVAL_OUTSIDE_DECISION_PATH` added 2026-09-30, `PL-1303` (WK-674 Slice 2a), `RL-1301` A.4.2: **500**, the database's refusal of an `approved` write that did not come through the decision path: a backstop no client request can reach, so reaching it is a defect in the platform's own code and is logged at ERROR with the table and ref, not a permission problem as a 403 would say.)*

### 5.2 Backend service interfaces

Governance is backend-side; it has no `pricing-core` surface (it contains no actuarial
maths — ADR-703).

```python
# backend/app/governance/authz.py
def require(principal: Principal, permission: str, resource: ArtifactRef) -> None
def effective_permissions(principal: Principal) -> set[str]

# backend/app/governance/approvals.py
async def submit(artifact: ArtifactRef, submitter: Principal,
                 change_summary: str, checklist: Checklist) -> ApprovalRequest
async def decide(request_id: UUID, approver: Principal,
                 decision: Decision, comment: str) -> ApprovalRequest

# backend/app/governance/audit.py
async def emit(session: AsyncSession, event: AuditEventDraft) -> AuditEvent
   # MUST be called inside the caller's transaction (R2)

# backend/app/governance/dossier.py
async def generate(artifact: ArtifactRef, as_at: datetime | None) -> Dossier

# backend/app/platform/reconcile.py  (FR-2163; read-only)
async def reconcile(session: AsyncSession, workspace_id: UUID) -> WorkspaceReport
   # verifies the chain first; a broken or unreadable chain returns no rule output
def reconcile_data(data: WorkspaceData) -> list[Mismatch]
   # the rules over in-memory rows; no database
```

`scripts/reconcile-approvals.py` runs `reconcile` for every workspace and prints one JSON
line per workspace and a summary; its exit code is `0`, `1` or `2` as FR-2163 says.

### 5.3 Frontend views

| View | Route | Contents |
|---|---|---|
| Approvals inbox | `/approvals` | Pending requests with artifact type, submitter, age, flags; evidence rendered inline (diffs, dislocation charts, diagnostics) so no context-gathering is needed |
| Approval detail | `/approvals/:id` | Evidence bundle, checklist, flags, decision panel with ~~mandatory comment~~ a comment, mandatory when requesting changes (FR-355) *(amended 2026-10-05, `RL-1522` DP-5)*, prior decisions and change requests |
| Audit explorer | `/audit` | Filterable timeline, entity-centric view, justification search, chain verification status, export |
| Artifact history | `/artifacts/:ref/history` | Uniform version/transition timeline with diffs and actors |
| Dependencies | `/artifacts/:ref/dependencies` | Blast-radius graph in both directions |
| Dossier | `/dossiers/:id` | Rendered document with generated content and clearly-marked commentary; regenerate-as-at control; export buttons |
| Roles & access | `/admin/access` | Roles, permission matrix, scoped assignments, break-glass grants and their expiry |
| Attestations | `/attestations` | Live artifacts with review status and overdue flags |

**Interaction requirement:** the approval detail view is where the platform earns its
keep. An Approver must be able to make a defensible decision without opening another
module — that means dislocation charts, diagnostics, and diffs rendered in place, not
linked away.

---

## 6. Workflows

| Step | Actor | Action |
|---|---|---|
| 1 | Analyst / Pricing Actuary | Completes work on a governed artifact |
| 2 | Frontend → Backend | `POST /approval-requests` — evidence and checklist validated (FR-352) |
| 3 | Backend | Resolves and pins the evidence bundle; emits an Audit Event; notifies eligible Approvers |
| 4 | Approver | Opens the inbox, reviews inline evidence |
| 5a | Approver | `request_changes` with a comment → artifact returns to its pre-submission state (FR-355) — `draft` for most types, `fitted` for a Model; a Deployment Request, which has no pre-submission state, ends `rejected` (FR-355, amended 2026-10-04). |
| 5b | Approver | `approve` with a comment → decision recorded, separation of duties enforced (R1) |
| 6 | Backend | On the final required approval, transitions the artifact and emits Audit Events |
| 7 | Deployer | For a Rating Version, deploys (`03` FR-267) — itself an audited, permissioned act |
| 8 | Backend | Periodically flags overdue attestations on live artifacts (FR-361) |

Governance appears in every workflow document; the custom-objective path is the most
governance-heavy: [`WF-702-custom-objective-lifecycle.md`](../workflows/WF-00702-custom-objective-lifecycle.md).

---

## 7. Cross-module dependencies

### 7.1 Consumes

| From | What |
|---|---|
| `07-platform` | Authenticated principals **and their workspace memberships** (FR-395, FR-396 — the identity endpoint carries the list a selector renders), user directory/OIDC claims, notification channels, job identity for `system` audit events |

**Not a dependency:** the artifact states, evidence artifacts and flags that gate approval
(FR-359) are **pushed to** this module by `01`–`05` — they appear in those modules'
§7.2. Governance does not read their tables, which is what keeps DEP-1 intact.

### 7.2 Provides

| To | What |
|---|---|
| `01`–`05` | Permission checks, the approval workflow, the audit sink, and the flag surface |
| External reviewers / regulators | Dossiers and point-in-time evidence exports (FR-379/382) |

### 7.3 Contract note

Every module calls `governance.audit.emit` **inside its own transaction**. There is no
asynchronous audit path, no buffered audit queue, and no best-effort audit write (R2) —
this is the single most important integration rule in the platform.

---

## 8. Tech dependencies

| Component | Used for | Notes for `skills-map.md` |
|---|---|---|
| **PostgreSQL 16** | Audit log (append-only via privileges), approval state machines, role/permission tables | Revoking `UPDATE`/`DELETE` from the application role; `BEFORE UPDATE` triggers as belt-and-braces; partitioning the audit table by month; hash chaining in a trigger vs in application code |
| **SQLAlchemy 2.x (async)** | Transactional audit writes alongside domain changes | Ensuring the audit insert shares the caller's session and transaction (R2); avoiding autocommit surprises |
| **FastAPI dependencies** | Permission enforcement as a dependency on every route | Dependency injection for the principal; failing closed by default; making an unprotected route impossible to write by accident |
| **OIDC claims (via `07`)** | Mapping external groups to platform roles | Claim-to-role mapping configuration, group sync, and why platform roles remain the authority |
| **WeasyPrint / Typst (PDF)** | Dossier rendering to PDF | Deterministic rendering, embedded fonts, chart images from the same data as the UI, reproducible output for the same artifact set |
| **Jinja2 or a typed template layer** | Dossier HTML assembly | Keeping generated content and commentary structurally distinct (R3) |
| **Content hashing** | Audit chain, artifact references, export integrity | Canonical JSON serialisation so a hash is stable across processes and versions |
| **`cryptography` (Ed25519)** *(added 2026-11-15, #1839)* | Signing the audit-chain anchor (FR-373) | A direct dependency of `backend` (it was already in the lock through `pyjwt[crypto]`); `pricing-core` and `model-schema` do not import it. Raw versus PKCS#8 key encodings; pure Ed25519 has no pre-hash; a signature proves origin, not time; a public key taken from the same response proves nothing (pinning); rotation without revocation |

New skills this spec adds to `skills-map.md`: append-only tables via PostgreSQL
privileges and triggers; hash-chained audit logs; deterministic PDF generation;
separation-of-duties enforcement patterns in a web API.

---

## 9. Non-functional requirements

| ID | Requirement |
|---|---|
| **NFR-518** | Permission checks add < 5 ms to a request, using a cached effective-permission set invalidated on assignment change. |
| **NFR-519** | Audit writes never fail silently: an audit write failure rolls back the domain change (R2). |
| **NFR-520** | Audit queries over 100 M events return a filtered page in < 2 s, supported by partitioning and indexes on `(workspace_id, at)`, `(entity_ref)`, `(actor_id)`. |
| **NFR-521** | Audit retention ≥ 7 years (NFR-459); the hash chain is verifiable over the whole retained range. *(Amended 2026-11-14, #1497 slice 1, on #1809 C: the proof is `GET /audit/verify` with no range (§5.1). "Retained ≥ 7 years" holds because FR-370 leaves no delete path; a test seeds a chain older than 7 years and verifies it whole.)* |
| **NFR-522** | Dossier generation for a full Rating Version completes in < 2 min and is byte-reproducible for the same artifact set and template version. |
| **NFR-523** | A regulatory export for a one-year range assembles in < 30 min and is self-contained (verifiable without platform access). |
| **NFR-524** | The approvals inbox loads in < 1 s with evidence summaries; full evidence renders progressively. |
| **NFR-525** | Separation of duties, append-only audit, and permission enforcement are covered by explicit negative tests in CI — the test suite must prove that a submitter *cannot* approve, not merely that an approver can. |

---

## 10. Open questions

The rows below are the live record of this spec's open questions; `docs/open-questions.md` is frozen history as of ADR-2136 and is not updated.

| ID | Question |
|---|---|
| **OQ-633** | ~~Audit hash chain: per workspace or global, and is a self-held chain enough?~~ **DECIDED 2026-08-18: per workspace, self-held, described as tamper-evident rather than tamper-proof, with an explicit chain-head anchor operation the customer automates into a store the operator does not control — FR-373.** |
| **OQ-634** | ~~Are platform roles authoritative, or is IdP group membership?~~ **DECIDED 2026-08-18: hybrid — the IdP owns identity and role membership so a leaver loses access automatically; the platform owns artifact scope, which names objects no directory has heard of — FR-350.** |
| **OQ-635** | ~~Can an Admin override a flag (FR-359)?~~ **DECIDED 2026-08-18: yes, and it leaves a scar — two Admins, a written justification, a badge on the artifact that never expires, the exception log, and its own line in the approval history — FR-360.** An override never clears the underlying flag. |
| **OQ-636** | ~~Do we need formal model risk tiering?~~ **DECIDED 2026-08-18: yes — `risk_tier` on Model Family and Rating Algorithm, which `ApprovalPolicy` entries may key on — FR-365.** On the family and the algorithm rather than the version, so it cannot be lowered on the day a quicker approval is wanted. |
| **OQ-637** | ~~How much commentary is required before an approval can be submitted?~~ **DECIDED 2026-08-18: exactly two Commentary Blocks — §4.4 §1 and §15 — with a minimum length and no default text to accept — FR-378.** Ten mandatory slots produce ten paragraphs of boilerplate; two produce two paragraphs somebody wrote. |
| **OQ-638** | ~~Does TAS 200 (Insurance) cover pricing and premium rating, or only reserving, capital and Solvency II actuarial-function work?~~ **DETERMINED 2026-08-18 by reading TAS 200 v2.0: it applies, through the `Pricing frameworks` scope item, whose glossary definition names the methodologies, assumptions and models behind an insurer's premium rates — FR-362.** No pricing-specific provisions section exists, so §1's P1.1–P1.4 bind, plus TAS 100. |
| **OQ-639** | ~~Does `06` §3.3's per-artifact evidence table or `06` §4.2's `ApprovalPolicy` defaults decide what a submission actually requires?~~ **DECIDED 2026-08-18: §3.3 is a floor per artifact type and §4.2 may only add to it — FR-364**, with the floor restated in §4.2 so a reader of the defaults sees it, refused at policy save, and applied as a union at submission. The enforced floor is §3.3's checkable projection; the uncheckable remainder is named with an owner. |
| **OQ-632** | ~~Does an `expression` Custom Objective (Phase 2, `02` FR-150) need an authoring permission distinct from `model:fit`?~~ **DECIDED 2026-08-18: yes — `custom_objective:author`, granted by no built-in role's default set — FR-367**, discharging FR-366's trigger before WK-690 rather than at it. Template selection stays `model:fit`; submission stays `model:submit`. |
| ~~**OQ-1486**~~ ✔ | ~~**OPEN**~~ — **Is a Validation Rule Set a Governed Artifact?** §2 (`:64`) lists Validation Rule, but not Rule Set. `replace_rule_set` publishes each set version `approved` with no review, so a new version can drop member rules or re-point the Reference Dataset Version unreviewed. Raised 2026-09-30 by the decision-maker (`RL-1485`). Mirrored in `docs/open-questions.md`. *Amended 2026-10-05 before mint (currency only, at `47d770e8`): the cites above are at `65b33479`; at `47d770e8` they are `validation_rules.py:549` (`replace_rule_set`), `:654` (`status=APPROVED`), `models.py:1247` and `validation.py:400-432`. `RL-1407` (#1109) has since ruled that a rule set runs only approved, existing members (FD-1414; delivered by `SL-1409`, not yet in the code); that does not review a change of composition, and the options are not re-weighed here (`RL-1485` J2).* Status: ~~**open**~~ (owner WK-1178). **DECIDED 2026-11-15, confirmed 2026-12-04 (#1546): option (a). A Validation Rule Set is a Governed Artifact with its own draft, review and approved lifecycle; a new version is no longer created `approved`, existing versions are kept as approved and not re-reviewed, and the temporary allowance in the code is removed in the same change. Not yet enacted: it follows the change of #2013 as its own slice.** |
| **OQ-2015** | **DECIDED 2026-11-14 (#1547's decision comment, https://github.com/yes-404/gi-pricing-plan/issues/1547#issuecomment-6882599737, "Decided by the maintainer, 2026-11-14"; marked by #1497 slice 1, Q10 (a))** — #1547's decision table gives every route of this question its permission and adds no new permission member. **Built:** `POST /audit/anchor` and `GET /artifacts/{ref}/history` (both `audit:read`; owner #1497). **Decided, not yet built:** `GET /roles`, `POST /roles`, `POST /role-assignments`, `POST /break-glass`, `POST /attestations`, the dossier routes, `POST /regulatory-exports` and `GET /artifacts/{ref}/dependencies`; the first commit of the Work that builds each route amends that route's §5.1 cell, and the pin then holds it (#1547, "How it lands"). The cells stay the record until then. **Original text follows.** **Which permission does each of `06`'s unbuilt §5.1 routes need?** The routes are `GET`/`POST /roles`, `POST /role-assignments`, `POST /break-glass`, `POST /attestations`, `POST /audit/anchor`, the dossier routes, `POST /regulatory-exports` and the two artifact reads. Their `Permission` cells are the proposal; the pin reads only built routes; decided before the route is built, by the phase that builds it. Options and recommendation: [`open-questions.md`](../open-questions.md) OQ-2015. Owner: the Work that builds each route (WK-676, WK-677, WK-680, WK-681). *(Dated line, 2026-11-14, #1497 slice 1, on #1547 and #1811 A: rows 6 and 11 of #1547's decision table, `POST /audit/anchor` and `GET /artifacts/{ref}/history`, are decided as declared (`audit:read`); their owner is #1497. Q10 of #1497's plan: the first Work to land marks the row, the others add only their dated cell lines.)* *(Dated line, 2026-11-16, #1873, on the maintainer's acceptance, https://github.com/yes-404/gi-pricing-plan/issues/1497#issuecomment-6906836347: the sentence "The status above stays OPEN for the other routes" in the 2026-11-14 dated line above is struck. #1547's decision comment decides every route; what remains is each route's cell being amended when its Work builds it, as the status above says. The triage on #1873 that said only two rows were decided was wrong. No permission cell changes.)* |
| **OQ-1726** | **DECIDED 2026-11-14 (#1548 (b), https://github.com/yes-404/gi-pricing-plan/issues/1548#issuecomment-6882618416, "Decided by the maintainer, 2026-11-14")** — the holders of `audit:read` are `approver`, `deployer`, `auditor` and `admin`, and not `analyst` or `pricing_actuary`; the decision is recorded in §4.1's `audit:read` cell and pinned by `test_audit_read_is_held_by_exactly_the_four_read_everything_roles`. **Original text follows.** **Who may read the audit log: which roles hold `audit:read`?** §5's permission table (`:287`) defines `audit:read` as "Reading the audit log" and names no holders; FR-346 requires only the Auditor. At `8eaf6d5f`, `BUILTIN_ROLES` gives it to `approver`, `deployer`, `auditor` and `admin` (`packages/model-schema/src/model_schema/permissions.py:145-148`, through `READ_PERMISSIONS` `:82-91`), but not to `analyst` or `pricing_actuary`. An event body carries the actor's id and display name, free-text justifications and the changed state (FR-369; FR-375 keeps secrets and full quote inputs out). Options: (a) all workspace roles, (b) a restricted set, (c) role-scoped reading. Raised 2026-10-14 (working id 8032; minted as OQ-1726 in the D17 batch mint PR), drafted by the planner as the maintainer's (by delegation) entry "2026-10-14 11:34:03 BST" item 1 permits. *2026-10-14: per the maintainer's (by delegation) "2026-10-14 11:45:50 BST" item 1 — "OQ 8032: KEEP, as minter-d17 drafted it on the TRUE holder set … I rule on it when D17 lands"; and "2026-10-14 12:05:33 BST" — "audit:read CLOSED BY RUN (analyst-only 403; analyst+approver 200), with no FD. OQ 8032 stands on the four-role set."* Mirrored in `docs/open-questions.md`. Status: **decided** 2026-11-14 (originally: decided before the P2 phase close; today's behaviour stands until then). |
| **OQ-2036** | **OPEN** — **Should a write to a model (archive, and the other model write routes) require per-object ownership or a creator check, rather than the workspace-wide rights P2 grants?** Raised 2026-11-05 (working id 8397; P3), on the maintainer's entry "2026-11-05 14:06:02 GMT" (FD-2079, SURFACED 2): an analyst or an actuary holding `model:fit` can archive a colleague's draft or fitted model workspace-wide, because P2's model is **coarse rights** (`RL-1236` DP-A) and no requirement says otherwise. The entry rules it **not a finding**: an OQ candidate for P3, "per-object ownership on model writes", **spec only**. At `2f108b1e` `archive()` accepts draft, fitted and superseded and refuses approved, review and archived with 409 on state (`modelling.py:1208-1224`), and checks no owner. The options and the recommendation are in [`open-questions.md`](../open-questions.md). No requirement changes while this is open. |
