---
family: reference
title: Local stack
status: active                  # active → retired (§1.2a)
created: 2026-08-14
owner: lead
corrected_by: []
relates: []                      # ids only
---

# Local stack

Brings up the services Phase 1a needs: PostgreSQL 16, Redis 7 and MinIO. No cloud
dependency (NFR-462).

```bash
docker compose -f deploy/docker-compose.yml up -d --wait
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml down          # add -v to drop the volumes
```

`--wait` blocks until every healthcheck passes, so a green exit means the stack is
genuinely usable rather than merely started.

*(Dated 2026-10-25, on the maintainer's (by delegation) entry "2026-10-25 11:53:23 GMT".)*
Every published port of this stack (PostgreSQL 5432, Redis 6379, MinIO 9000 and 9001, Keycloak
8080 and the `lb` port, `GIP_LB_PORT`, default 8000) is bound to `127.0.0.1`. A host outside this
machine reaches none of them. To use one from another machine, forward it over SSH
(`ssh -L 8080:127.0.0.1:8080 <host>`). `backend/tests/test_compose_binds.py` fails if a
service is published without the bind. A running container keeps its old binding until it is
recreated from a checkout that has this change.

*(Dated 2026-11-15, #1510 slice S6b.)* On a fresh volume PostgreSQL runs
`deploy/postgres/app-login-role.sql` once, at first start, through its `initdb` entry
(`docker-entrypoint-initdb.d`); that run is not wrapped in one transaction. The provisioner
`scripts/provision-app-role.py` runs the same file in one transaction, and that is the form to
use on an existing volume.

*(Dated 2026-12-06, #1857.)* The provisioner needs a PostgreSQL superuser: the file refuses
any other role at its first statement. Whether a managed PostgreSQL service, which gives its
customers no superuser, is supported is decided when a deployment target is chosen.

## The local identity provider (FR-398)

Off by default. Three containers start as before; the provider is a fourth, behind a profile:

```bash
docker compose -f deploy/docker-compose.yml --profile auth up -d --wait
```

It imports `deploy/keycloak-local/realm-gi-pricing.json` on first start — a public PKCE client
for the SPA, an audience mapper putting the API in the token, and one demo user. Point the API
at it (the prefix is `GIP_`, `backend/src/app/config.py:92`):

```bash
export GIP_OIDC_ISSUER=http://localhost:8080/realms/gi-pricing
export GIP_OIDC_AUDIENCE=gi-pricing-api
export GIP_OIDC_JWKS_URL=http://localhost:8080/realms/gi-pricing/protocol/openid-connect/certs
```

| What | Value |
|---|---|
| Realm | `gi-pricing` |
| SPA client | `gi-pricing-frontend` — public, PKCE `S256`, no secret |
| Demo login | `analyst` / `analyst` |
| Keycloak admin | `admin` / `admin` at `http://localhost:8080/admin` |

**This is a local provider and never a production one.** It serves plain HTTP, its realm sets
`sslRequired: "none"`, and its passwords are in a file in this repository. `FR-437` decides
that no identity provider ships in the production stack and that `deploy/` carries a
*reference* Keycloak deployment the deployer operates and patches — that is a different
artifact, owned by WK-674, and `deploy/keycloak/` is left free for it. This directory is
`keycloak-local` so the two can never be confused.

**It is an alternative to `dev_auth_enabled`, not a replacement.** Both test suites run with no
container at all, which is why every test covering this provider asserts against the committed
realm file or the database rather than a live one. `scripts/demo.py` now starts the auth profile
(`docker compose --profile auth up`) and sets the `GIP_OIDC_*` variables, so the one-command
demo runs all four containers and the browser signs in through this provider
(*corrected 2026-08-27, WK-664: it previously ran no profile and used the dev headers*).

**The browser uses it.** The PKCE flow is `FR-393`; the SPA learns the issuer and client id
from `FR-394`'s `/api/v1/auth/config` (W6b-10), and the seeded membership answers the
`analyst` / `analyst` login (FR-398).

## Verified

**2026-08-14, Debian 13 / Docker 26.1.5 / Compose v5.4.0**

| Measure | Result | Requirement |
|---|---|---|
| Cold start, images pulled | **21 s** | NFR-529: < 5 min |
| Warm start, images cached | **6 s** | — |
| Memory, all three services | **117 MB** | — |
| Disk, images + volumes | **~1 GB** | — |

**2026-08-26, Debian 13 / Docker 26.1.5 / Compose v5.4.0** — `--profile auth`, warm images

| Measure | Result | Requirement |
|---|---|---|
| Four-service start (`--profile auth up --wait`) | **80 s** | NFR-529: < 5 min |
| Second start (import done, images warm) | **53 s** | — |
| Memory with the provider | **~777 MB** (keycloak 632 MB) | — |

Three specification assumptions were tested against the real services rather than assumed:

- **FR-69** — reference-table validity intervals must not overlap. A `btree_gist`
  exclusion constraint on `(slug =, key =, validity &&)` **rejected** the overlapping insert
  on PostgreSQL 16.15. The constraint the spec relies on is enforceable as written.
- **FR-10** — money exactness. `bigint` round-trips minor units exactly, and
  `numeric` addition is exact where binary float is not.
- **ID-4** — content-addressed blobs. Put and get round-tripped through MinIO's S3 API.

## Setup gotchas

Two things cost time on Debian 13 and are worth knowing:

- **`docker-compose-v2` is not a package name here.** Debian ships the legacy v1
  `docker-compose`, which does not understand this file's v2 syntax (the top-level `name:`
  key). Install the v2 plugin binary from the Docker releases instead.
- **A plugin in `~/.docker/cli-plugins` is invisible to `sudo docker`**, because root reads
  `/root/.docker`. Install it to `/usr/local/lib/docker/cli-plugins/` so both see it — or
  add your user to the `docker` group and drop `sudo` altogether (needs a new login).

## The deployment path (WK-674 Slice 4)

`api`, `worker` and `migrate` are one image run under three commands, behind the `app` profile,
so the default `up` is still the three backing services. Build from the repository root and give
the image the commit it was built from (FR-18):

```bash
export GIP_BUILD=$(git rev-parse HEAD)
docker compose -f deploy/docker-compose.yml --profile app build api
docker build -f deploy/frontend.Dockerfile -t gi-pricing-frontend:$GIP_BUILD .
docker compose -f deploy/docker-compose.yml --profile app up -d --wait --scale api=2 lb
```

  `frontend` is built with `docker build`, not `compose build`: the buildx on this box is below the
  0.17.0 that `compose build` needs. A bare `--profile app up` starts `frontend`, so build its image
  first.

- **Upgrading to the build that applies a Factor's `unseen_level_behaviour`** (`02` FR-2143): a
  GLM `model_call` refuses a quote carrying a level of a categorical Factor that its fit never
  saw, unless the Factor declares `map_to_base`. **Before upgrading, run the sweep**, a read-only
  script that lists the stored versions that can refuse such quotes:
  `uv run python scripts/sweep-unseen-levels.py [--dsn <read-only URL>] [--workspace <id>]`. It
  prints its denominators first, then one line per version and class (reference only, never a
  level or a hash), and exits 0 (none reachable in the shapes the sweep examines; it says nothing of an operand's `map_to_base` under an undeclared cross and a nested-interaction operand, #1944, nor of how an unseen source level maps through a Grouping (counted on `NOTEXAMINED-GROUPING-SOURCE`, never classified), nor of an offset chain of three models, which the scorer refuses with `MODEL_OFFSET_MISSING`: #1943, to be fixed by #1949), 1 (a version is reachable), 2 (a bundle could
  not be read), 3 (no version with a bundle was found, so nothing was checked), 64 (an argument
  error) or 70 (the sweep itself failed: it prints the exception's type only; never read 70 as
  clean or as reachable). A version whose GLM has an indicator term for a level its numeric input
  can never produce refuses EVERY quote on that path, not only the affected values; the sweep
  lists such versions as `NOTEXAMINED-NUMERIC-TERMS` until their models are refitted (the line
  lists every identity label that starts like a number, so it is a floor on what the tool
  examined, not a count of faults). The NOTEXAMINED lines are information: they never change the
  exit code. A version whose every undeclared identity Factor cannot be reached by a quote, and that
  carries no other class and no line the sweep did not examine (a NOTEXAMINED line, or a model of another family), is listed as `NOTREACHABLE`, never `PLAIN`,
  with a reason word on its line: `closed-input` (the Factor is fed only by an input that is a
  closed enum over the fit's own levels, on every GLM that input feeds, and no interaction Factor
  of that fit takes it as an operand, and no other GLM takes it only as an operand of a cross
  whose cells show a level short of the input's domain) or `not-scored` (nothing the runtime scores reads the GLM:
  no `model_call` names it, directly or through a Peril Structure, and no scored GLM reads it as
  its offset model). An `expression` Factor with no Banding and with relativities is `PLAIN`, and so is a cross whose operand is an `expression` with no Banding, a spline, a polynomial or an offset (the sweep reads the scorer's own rule for which operand levels it can compute, and does not examine these). Every `NOTREACHABLE` line says that an offset chain of three models is not checked (#1943, to be fixed by #1949). A version with no reachable class and a model of another family is `not-examined-other-family`, never `NOTREACHABLE`: its GLMs were examined and its other models were not. A version the runtime
  cannot load (a GLM whose Factor the bundle does not carry, or whose fit names a level its Factor
  cannot produce) is `UNREADABLE` with the refusal's registered code, or the exception's type
  when the refusal carries no registered code, and exit 2 now also means that the
  runtime could not load a version's bundle: the sweep takes what is scored from the runtime's
  own loader. `PLAIN` is what the sweep
  cannot classify, an upper bound. The sweep classifies each model in a bundle by its model type: a GLM is examined; a
  model of another family (a GBM or an EBM) keeps the `02` FR-131 refusal whatever a Factor
  declares, is not examined, and is counted on the `not-examined-other-family` line; a model with
  no fit result, no model type or an unknown one makes its version unreadable (exit 2). The GLMs of every version are examined, whatever else the version pins: a reachable class in a GLM is listed and counts in the exit code even when the version also pins a model of another family. A version with no reachable class and a model of another family is listed as `not-examined-other-family`, never as `NOTREACHABLE`, and its line says that its GLMs were examined and its other models were not. Every
  unreadable line names the version and one word: a fixed reason word, the refusal's registered
  code, or the exception's type when the refusal carries no registered code; never its text. A version it
  lists will refuse the quotes it names until a new model is approved: a declaration changes only
  by a new Factor version, a refit and a new Rating Version. A batch carrying many such rows can
  abort above `rating.batch_abort_failure_rate`.
- **Upgrading to the build that refuses a stored bundle on a `control` operand** (WK-2113 S3,
  FD-1495): a stored Rating Version compiled before the `control`-intent guards existed is now
  refused wherever it is hydrated, and a deploy, a rollback or a deployment request for it is
  refused too (`CONTROL_FACTOR_IN_RATEABLE_PATH`, a 409 problem; one Audit Event
  `rating_version.load_refused` per process per bundle). **Before upgrading, run the sweep**, a
  read-only script that lists every stored version the new build will refuse:
  `uv run python scripts/sweep-stored-bundles.py [--dsn <read-only URL>] [--workspace <id>]`.
  It runs three halves on each stored bundle: the load half (the guards above), the keys half
  (rate table keys and GBM features, re-resolved from the pins) and the loss-treatment half (a model with a loss treatment is reached only through a Peril Structure that
  states the same treatment, `02` FR-127 and FR-189; `03` FR-240; ADR-2179). The loss half is not a
  load guard: a version it lists keeps loading and pricing as it did. It prints its denominators
  first (`versions`, `with a bundle`, `checked`), then one `OFFENDER` line per half that offends
  (reference, hash, which half found it, the refusal; the keys half runs only when the load half
  found nothing, so a version has at most two such lines, and a Bundle that cannot be read runs no
  half), then `unreadable` and `offenders`, which
  counts versions, each once. A version that offends in one half and cannot be read in another
  gets both an `OFFENDER` line and an `UNREADABLE` line. It exits 1 while any offender exists
  (this wins over 2), 2 only when a bundle could not be read and no offender is found (so it is not
  shown clean), and 0 when every bundle was checked and none offends. The
  remedy for an offender is a **new version** (a compiled version is never mutated: compile is
  draft-only), not an edit. **Do not enable blob garbage collection (FR-420, OQ-1943) before every existing bundle blob is retained**: versions compiled before this build hold their bundle blob at `ref_count` 0, and the compile Job now retains the blob only for new compiles. **Restart every `api` replica and every `worker` after the upgrade:**
  a running process holds the bundles it already hydrated and re-validates nothing it holds
  (`roll-api.sh` keeps the old replicas serving until the new ones pass their healthcheck, so an
  old process serves until it is removed).
- **Upgrading to the build that holds a Rating Version's content in the database** (`01` FR-44,
  `06` FR-351, ADR-2157): once a Rating Version has left `draft`, the database refuses a change
  to its content, and its `status` must be one of the five the platform defines (`draft`,
  `review`, `approved`, `live`, `retired`). **This upgrade is not a rolling upgrade: stop the
  `api` and the `worker`, run `migrate`, then start them. There is no rolling order, and
  `roll-api.sh` is not used for it.** Each build's start-up check compares the database's guards
  with its own, so, for this upgrade, a process of one release does not start against the other's
  schema. The wrong
  order fails closed: a process refuses to start, and a running process of the previous release
  answers one action (withdrawing an approved approval request) with a server error that is
  rolled back.
  **Before upgrading, run this read-only query** on the database the upgrade will run on. It
  lists the rows the upgrade refuses:

  ```sql
  BEGIN READ ONLY;
  SELECT id, workspace_id, slug, version, status, created_at
    FROM rating_versions
   WHERE status NOT IN ('draft', 'review', 'approved', 'live', 'retired')
   ORDER BY workspace_id, slug, version;
  ROLLBACK;
  ```

  An empty result means the upgrade does not stop on data. A listed row holds a status the
  product never writes, so it came from outside the application. The upgrade does not rewrite
  it and no migration does: decide what the row is, and correct it with the database owner's
  rights, before you upgrade. **If a row is missed**, `migrate` (`alembic upgrade head`, FR-435)
  exits non-zero and prints `<n> rating_versions row(s) hold a status outside the lifecycle;
  nothing was rewritten and the CHECK was not added`, in that step's output (the `migrate`
  container's log). The revision is not applied and the listed rows are unchanged. Correct the
  rows and run the step again.

  Optional, and not a condition of the upgrade: `live` and `retired` are held like `approved`,
  so an update that names `status`, `workspace_id`, `slug` or `version` of such a row, even one
  that changes nothing, is refused without a decided approval request for the version's
  reference. To list versions in `approved`, `live` or `retired` with none:

  ```sql
  BEGIN READ ONLY;
  SELECT rv.id, rv.workspace_id, rv.slug, rv.version, rv.status
    FROM rating_versions rv
   WHERE rv.status IN ('approved', 'live', 'retired')
     AND NOT EXISTS (
           SELECT 1 FROM approval_requests r
            WHERE r.workspace_id = rv.workspace_id
              AND r.status = 'approved'
              AND r.artifact_ref = 'rating_version:' || rv.slug || '@' || rv.version);
  ROLLBACK;
  ```

  Held drafts: a rating version in `draft` whose reference has an approved approval request is
  held: no column of it and no status of it changes, and it never moves to `approved` or `live`.
  The upgrade reports each such row by workspace and reference, as a warning in the `migrate`
  step's log, and does not stop on them. The row stays held; make a new version from it. To list
  them in advance:

  ```sql
  BEGIN READ ONLY;
  SELECT rv.id, rv.workspace_id, rv.slug, rv.version
    FROM rating_versions rv
   WHERE rv.status = 'draft'
     AND EXISTS (
           SELECT 1 FROM approval_requests r
            WHERE r.workspace_id = rv.workspace_id
              AND r.status = 'approved'
              AND r.artifact_ref = 'rating_version:' || rv.slug || '@' || rv.version);
  ROLLBACK;
  ```
- **Rolling `api` to a new image is health-gated** (NFR-531). A plain `up --scale api=2`
  recreates every replica at once, so none is healthy until the new ones pass their healthcheck.
  Run `GIP_BUILD=<new> deploy/roll-api.sh [-t <seconds>] <project> <compose-file>...`. `lb`
  re-resolves `api` every second and retries the next upstream, so it needs no change.
  `roll-api.sh` fails loud, and a failed roll before the old replicas are stopped returns to the
  pre-roll replicas, removing the new ones. A pre-roll replica that is already stopped counts as
  an old one: a failed roll leaves it in place, and a successful roll removes it with the others
  (FD-1816).
- **`migrate`** is a one-shot step (FR-435). `api` and `worker` wait for it to exit 0; nothing
  migrates at application start.
  Take a database backup before you run `migrate` against a database that holds production
  artifacts (`07` FR-416, as amended): a conditionally irreversible migration can be undone only by
  restoring that backup.
- **`api`** has no dependency on `worker` (FR-434): `up api lb` starts the scoring API with no
  compute worker present (NFR-534). `lb` is the stated topology: one nginx, round-robin over the
  `api` replicas through Docker DNS (`deploy/lb.conf`).
- **`api` restart policy and memory limit** (#2067): `api` has `restart: unless-stopped`. A
  replica whose process ends abnormally is started again, and so is every replica after the
  Docker daemon restarts or the host reboots. A replica stopped on purpose (by `docker compose
  stop`, or by `roll-api.sh`, which stops each old replica and then removes it) is not. Each
  replica runs under `mem_limit: ${GIP_API_MEM_LIMIT:-3g}`. **3 GiB is an unmeasured starting
  value**: the 2 GiB expansion bound of a compressed upload plus 1 GiB of headroom. Set
  `GIP_API_MEM_LIMIT` (a compose size such as `4g`) to override it.
- **Upload body limit** (FR-450): the API refuses a request body past `GIP_MAX_UPLOAD_BODY_MIB`
  (default 64) on the two upload routes with an RFC 9457 `413`. `client_max_body_size` in
  `deploy/lb.conf` and in `deploy/frontend.nginx.conf` is that limit plus 1 MiB (`65m`), so the
  proxy never answers first: nginx's default of 1 MiB would return its own HTML `413`. A tested
  default is held to both files; **a deployer who raises `GIP_MAX_UPLOAD_BODY_MIB` raises both
  nginx values to the new limit plus 1 MiB**, and nothing in the stack does it for them.
- **Request body limit** (FR-450): every other `POST`, `PUT` or `PATCH` refuses a request body
  past `GIP_MAX_REQUEST_BODY_MIB` (default 1, at most 64) with an RFC 9457 `413`; a reference-table
  version load is held to `GIP_MAX_UPLOAD_BODY_MIB` instead. The proxy values above stay as they
  are: they are set for the upload limit, and this limit is always below them.
- **Workbook expansion limit** (FR-2188): a workbook upload is refused with `413` once its
  contents expand past `GIP_UPLOAD_XLSX_MAX_EXPANDED_MIB` in total (default 128, at most 2048);
  a `.xlsx.gz` or `.xlsx.zst` is held to the same limit, and a rate-table import to 32 MiB. The
  limit is applied to the compressed upload after the body limit above, so it needs no proxy
  change. Set `GIP_UPLOAD_XLSX_MAX_EXPANDED_MIB` on the API and on the worker: the worker reads its
  own environment. A read waits for one of a few reader threads: when they are all busy the API answers
  `503` `UPLOAD_READ_BUSY` with `Retry-After: 5`.
- **`worker`** runs Celery with a container `mem_limit`; a Job's own `resource_budget.memory_gb`
  is checked inside the process and fails the Job naming the budget (FR-412, FR-415).
- **`scheduler`** is the Celery beat process (FR-432, FR-413, FR-406): the outbox relay is a beat
  schedule entry, so without it a committed Job stays `queued`. It is one process and never
  scaled; its schedule file is under `/tmp`, because the image's working directory is not writable.
- **`frontend`** is the built SPA on nginx (FR-432), built from `deploy/frontend.Dockerfile` with
  the repository root as the context. It serves `/` with a history fallback and proxies `/api/`
  to `lb`, so the browser stays same-origin. It publishes `127.0.0.1:${GIP_WEB_PORT:-5173}`, the
  port the local realm admits; stop the Vite dev server first, or set `GIP_WEB_PORT`.
- **Shutdown** (FD-1211): each process finalizes the interpreter on SIGTERM, then the container is
  replaced.
- **Production identity provider:** `deploy/keycloak/` is a reference you operate (FR-437).

`deploy/docker-compose.isolated.yml` is for the runtime tests: it publishes the backing services
on ephemeral ports so a test project cannot collide with the dev stack.

## Thread count of a model fit

A GLM fit runs at a fixed OpenMP thread pool of 4, which the platform sets around the fit and
restores afterwards (ADR-2190). Nothing needs to be set in the worker's environment: the fit does
not read `OMP_NUM_THREADS` for its own pool, and the fit result records the pool as
`openmp_threads`. If the pool cannot be set to 4, the fit is refused with
`GLM_THREAD_POOL_UNSETTABLE`. So is every GLM fit under an `OMP_THREAD_LIMIT` below 4 or an
`OMP_DYNAMIC` set true in the worker's environment, or on an OpenMP runtime where either cannot be
read: both let OpenMP run fewer threads than the pool it reports, so such a fit would run at fewer
threads than it records. What an operator sees: every job that makes a GLM fit fails with
`GLM_THREAD_POOL_UNSETTABLE`: a GLM fit job, and a GBM transparency job that fits its GLM
approximation (one that reuses a stored approximation fits nothing and is not refused). The
message states what was read and names `OMP_THREAD_LIMIT` or `OMP_DYNAMIC`; nothing is fitted or
stored. GBM and EBM fits are not affected. Leave `OMP_THREAD_LIMIT` unset or set it to 4 or more,
leave `OMP_DYNAMIC` unset or set it to false, restart the worker (the OpenMP runtime reads both when
it loads), and submit the fit again. A host with
fewer than four CPUs still runs four threads; this was
measured to cost 7 ms on a small Poisson fit on one CPU.

The reason is that a GLM's result depended on the pool. Measured with glum 3.5.0: a negative
binomial fit was refused with `GLM_DID_NOT_CONVERGE` at one thread and converged at two or more,
and one visible CPU gives one thread when nothing is set (issue #2009). GBM and EBM fits did not
change with the thread count, and the platform does not fix their pools.

*Added 2026-12-14, on an independent read of the change:* The measurements above were taken under the earlier rule, which judged convergence from the text of a warning. Under the gradient rule as first written, a Gaussian fit on the identity link with no L1 penalty was refused, because glum solves it in closed form and reports no gradient; the rule now counts that solve as converged, and a test crosses every family with every solver path glum takes.

## The audit anchor signing key (FR-373)

The audit anchor (`POST /api/v1/audit/anchor`) is the customer's ritual: it is offered, never on by
default. It signs the chain head with an Ed25519 key you hold.

- **The key** is the setting `GIP_AUDIT_ANCHOR_SIGNING_KEY`: an unencrypted PKCS#8 PEM Ed25519
  private key, for example the output of `openssl genpkey -algorithm ed25519`. It is a secret
  setting until `07` FR-424's secret backend exists, so keep it out of the compose file you commit.
  A value that is set and is not an Ed25519 key refuses start-up. With no value the platform starts
  and the anchor route answers `503` `AUDIT_ANCHOR_KEY_UNCONFIGURED`.
- **Rotation** is: generate a new key, set the setting, restart. The platform keeps no retired key
  and needs none: an anchor carries the public key that verifies it, and the first anchor under a
  new key carries the `previous_key_id` of the one before it, so the rotation is visible in the
  chain and in what the customer stored. **Rotation does not revoke.** A signature made with a key
  that later leaked stays valid; what the customer relies on is the time it stored the anchor, in a
  store you do not control.
- **How a customer verifies an anchor** (it needs no platform access except steps 1 and 5):
  1. Call `POST /api/v1/audit/anchor` with an `audit:read` credential and store the whole response,
     unchanged, in a store the operator does not control.
  2. Pin the key: check that `key_id` equals `sha256:` plus the hex SHA-256 of the base64-decoded
     `public_key`, and that this key is one the customer pinned out of band (at onboarding, or
     announced by the operator at a rotation and matched by `previous_key_id`). A public key taken
     only from the response proves nothing against the operator.
  3. Rebuild the signed bytes from `statement`: `json.dumps(statement, sort_keys=True,
     separators=(",", ":"), ensure_ascii=False).encode()`.
  4. Verify the Ed25519 signature over those bytes with that public key, using any RFC 8032
     implementation. A failure means the stored anchor was altered or was not issued by the pinned key.
  5. Later, to detect a rewrite of history, export the log (`GET /api/v1/audit/export?format=json`)
     and check that the event at `head_sequence` has an `event_hash` equal to `head_event_hash`, and
     that `GET /api/v1/audit/verify` is intact over the range.

## Reconciling approvals against the audit chain (FR-2163)

`scripts/reconcile-approvals.py` checks, per workspace, that every artifact in an approved state and
every deployment has the approval request, the decisions and the Audit Events the decision path
writes, in order, in a chain that verifies. It is **detective and read-only**: it reports after the
fact, writes nothing (not even an Audit Event) and prevents no write.

- **Run:** `uv run python scripts/reconcile-approvals.py`; `GIP_DATABASE_URL` overrides the DSN.
  Use a read-only login where one exists. The application login is acceptable, because the run only
  reads.
- **Output:** one JSON line per workspace (`chain`, counts, and each mismatch with its `rule`,
  `ref`, `detail` and `legacy` mark), then a summary line. The workspaces are every id in the
  `workspaces` table, in `audit_events` or on a governed row: no foreign key ties an event or a
  governed row to a `workspaces` row. An id with no `workspaces` row prints its own line
  (`"workspace_row": false`), is counted in the summary as `workspaces_without_row`, and makes
  the exit code `1`.
- **Exit code:** `0` every chain verifies and nothing mismatches; `1` at least one mismatch or one
  workspace id with no `workspaces` row;
  `2` a chain is broken or unreadable (a stored row the models refuse) or the run could not
  complete. Such a workspace prints no rule output; every other workspace still prints. Its `chain_detail` is
  the verifier's reason and the sequence it broke at, or the exception's type name, never an
  exception's text: a stored row can carry input.
- **`legacy`:** a mismatch whose chain evidence lies wholly before the workspace's first decision event that
  carries the request and decision ids, by chain sequence and never by timestamp. It is reported and counted like any other; the exit code stays `1`. `legacy` means "no later than the cut-over as far as the chain shows", never "benign": a workspace with no decision event carrying the ids has no cut-over, and nothing in it is marked legacy. A deployment's mismatch is never marked legacy.
- **Role assignments (ADR-2196):** the run also reports a role assignment that is not a seeded row
  and has no matching grant event (`RA1`), and one that is neither a seeded row nor has a granter
  (`RA2`), each by `role_assignment:<id>`. Each workspace line counts `assignments_checked` and
  `assignments_seeded`, the seeded rows `RA1` leaves out. Neither rule is ever `legacy`. `RA2`
  covers a row that is neither seeded nor granted; it does not report a seeded row with a granter
  or a seeded emergency grant, because the provenance check refuses both and the upgrade counts
  them with the check's own expression before it adds the check, which it adds validated. The run's
  workspace ids also take each role assignment's `workspace_id`, so an id that only an assignment
  carries is reconciled, and reported as an id with no `workspaces` row.
- **The revision behind it (`7ab12bb34b7d`):** the upgrade first counts the existing rows that
  any of its three checks would refuse: an emergency grant that expires no later than it is
  created, or more than 8 hours after, or that has no granter, and a role whose slug is not a lower-case letter followed by 1 to 62 lower-case
  letters, digits or underscores. If any count is above zero it stops, names the rule and the
  count, and changes nothing: correct or remove those rows, then upgrade again. An emergency grant
  of the full 8 hours written before this revision took its expiry from the application's clock,
  so it can exceed the bound by that clock's lead, and is then refused; no route of the application calls
  `grant_break_glass`, so only a grant written by a script can be one, and it is an audited row.
  A correction or removal of a refused row is an edit made as the database owner, and the
  platform writes no audit event for it: record each one outside the platform (the row, what was
  changed, who changed it and why) before the upgrade is run again.
  The upgrade marks every existing assignment with no granter that is not an emergency grant as
  seeded. It cannot tell a row the seed wrote from a row written directly before this revision,
  and a seeded row is outside RA1 and RA2 from then on. So it prints, per workspace, each row it
  marks (`workspace <id>: <n> row(s) marked seeded`, then
  `assignment <id> role <id> principal <id> scope <type> <id or ->`, the first 50 rows with a
  note when there are more; the whole set is `SELECT id, workspace_id, role_id, principal_id,
  scope_type, scope_id FROM role_assignments WHERE seeded`). Before
  serving, check that list against what the seed writes: a workspace-wide assignment of a
  built-in role to each of the seed's own users. A row that is not the seed's is removed as the
  database owner (`DELETE FROM role_assignments WHERE id = ...`, the id the list prints after
  `assignment`), recorded as above, and, if
  the access is still wanted, granted again through the application, which records the granter
  and the grant event.
  A downgrade drops the `seeded` marker and the three checks, removes the default of
  `roles.builtin`, and restores
  the application's table-level `INSERT`; run it only with an application version from before
  the revision.
- **What the run cannot show:** a chain rewritten consistently (FR-373: the chain is tamper-evident,
  not tamper-proof). The anchors of FR-373, kept in a store the operator does not control, are the
  record outside the platform. This check does not widen FR-372 or FR-373.
