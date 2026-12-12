---
name: dev-commands
description: The commands that build, gate, migrate, benchmark and demo this repository, each with the trap that makes the obvious form of it wrong — why `uv sync` without `--all-packages` produces a venv that looks fine and fails, why a "gate" covering only Python has been green while the frontend was red, why `cmd | tail -1 && echo ok` reports the wrong exit code, why a benchmark number taken on this shared machine can read as a 2.3x regression, and the alembic DSN that the bare command does not use. Use when running the gate, setting up a fresh checkout or worktree, migrating, benchmarking an NFR, or starting the demo.
---

# Development commands

`CONTRIBUTING.md` ("The gate") carries the bare invocations. This carries the commentary — which is the
part that was learned by something failing, and the part a bare command list cannot hold.

> **Under the new frame (from 2026-11-13, ADR-2136).** The gate is the one in
> `CONTRIBUTING.md`: both halves, run before pushing. No ledger is kept, so every "record in
> the ledger" below means "say it in the pull request's evidence". Retired and not to be run:
> `doc-id.py migrate` (including `--verify` and its slot wrapper), the owed-list generator,
> the register linter, `doc-index.py` generation and `--check`, and every other record-process
> command in the sections marked RETIRED. `doc-id.py next` and `doc-id.py check` stay.

## Setup — `--all-packages` is not optional

```bash
uv sync --all-packages --dev
```

The root sets `package = false` and depends on no member, so a plain `uv sync` installs the
dev tools and **none of the workspace packages**. `mypy` and `pytest` then fail on
`No module named 'pydantic'` in a venv that looks fine. A fresh worktree with no `.venv`
reports ~690 phantom errors that read as real code defects.

## A borrowed venv silently tests the wrong tree

Pointing `uv run`/`pytest` at another worktree's (or the main checkout's) `.venv` to skip a
sync — via `cd`, `UV_PROJECT_ENVIRONMENT`, or `--no-sync` — does not test the tree you think
it does. This repo's packages are installed **editable**, and an editable install's `.pth`
shim (`_editable_impl_gi_backend.pth` for the backend) hardcodes the **absolute path** it
was synced from. Running from `/tmp/some-other-worktree` with that shim still imports
`app` from wherever it was originally synced — silently; no error names the mismatch.

Confirmed the hard way auditing PR #371 (2026-08-29): `backend/tests/test_rating_versions.py`
run from an isolated worktree, reusing the main checkout's `.venv`, gave 2 failed / 5 passed
(`POST /rating-versions` → 405, the pre-fix symptom) — the shim was resolving to the main
checkout's code, not the worktree's, and the main checkout happened to be on an unrelated
branch at the time. A real `uv sync --all-packages --dev` inside the worktree fixed it: 7/7
passed. **A test run against borrowed tooling is not evidence about the tree under audit —
sync fresh, every time, for any worktree whose code differs from wherever the venv was
built.** Check a `.pth` file's target path (`grep -r . <venv>/lib/*/site-packages/*.pth`)
before trusting a reused venv at all.

## The gate is two halves, and one of them is not Python

This repository is polyglot and CI runs two workflows. **A "gate" that covers only Python
has been green here while the frontend was red.** Run both.

**Hold ONE gate-1 flock across both halves.** Take the slot before the first Python stage and release it after the last frontend command. A release between the halves is not a release: a queued run takes the slot in the gap. *(Amended 2026-10-14 by the maintainer, dated line by delegation, on the entry "2026-10-14 10:45:59 BST — Your two process corrections ACCEPTED; root cause: neither rule is in a role or skill file → fix the FILES in D16 (re lead 10:45:15)" in `to-lead.md`, item 2; the same line is in `.claude/roles/executor.md` and `.claude/agents/gate-runner.md`.)*

### Python (`.github/workflows/python.yml`) and docs (`docs.yml`)

**A gate or a `migrate --verify` run, launched with no thread cap, costs ~4.5 CPU cores by
itself on this machine — cap every native runtime before running either.** Measured
2026-09-04 (W37-6, multiple executors saturating a 16-core box at once, load average
59–60): inside one gate's `pytest` process (`/proc/<pid>/task/*/comm`), 98 threads are the
suite's own Python thread pools (expected, left alone), but **16 `tokio-rt-worker` + 16
`async-executor-`** (Rust runtimes — Polars/DuckDB — each sized to `nproc` by default) plus
jemalloc and further Polars threads pushed one process to 152 threads / 400–470% CPU, with
**no thread-cap variable set in its environment** (`/proc/<pid>/environ` carried none of
`OMP_*`, `POLARS_MAX_THREADS`, `RAYON_NUM_THREADS`, `TOKIO_WORKER_THREADS`) — every native
runtime the process loads assumed it owned the box alone.

**The wrapped line below IS the gate command — copy it verbatim, do not compose your own.**
Found 2026-09-04: a prose description of "export the thread caps, then wrap in flock" was
relayed to every executor and none of them actually ran it — every real `pytest` binary's
parent was still bare `uv run pytest -q`, `/tmp/slots/` had no files, and the budget existed
in the brief and nowhere else. A dispatch brief must carry the literal script, and
compliance is checked externally (below), not self-reported.

**Every executor worktree gets its own test database — shared-DB test contention, below,
is why.** Once per worktree, before its first gate (its release drops the database):

```bash
WT="$(basename "$PWD" | cut -c1-44)_$(pwd -P | tr -d '\n' | sha1sum | cut -c1-8)"
docker exec gi-pricing-postgres-1 createdb -U gipricing -T gipricing "gipricing_${WT}"
GIP_DATABASE_URL="postgresql+asyncpg://gipricing:gipricing@localhost:5432/gipricing_${WT}" \
    uv run alembic upgrade head
```

**`createdb` runs inside the container, not on the host — the host form does not work
here.** This block used to read `PGPASSWORD=gipricing createdb -h localhost -U gipricing
…`. Checked 2026-09-06 on this box: `which psql createdb` finds neither, and
`/usr/lib/postgresql/*/bin/createdb` does not exist — there is no PostgreSQL client
package installed at all. The server is a container (`docker ps` shows
`gi-pricing-postgres-1`, `postgres:16-alpine`), and `createdb` ships inside that image.
The host form fails with `createdb: command not found`, which — piped into anything, or
followed by `; echo $?` after a pipe — reads as success. Two of the per-worktree databases
on this box are named with underscores rather than the hyphens `basename "$PWD"` produces
(`gipricing_w37_6_gate_base` beside `gipricing_wt-d8-fix`), which is the residue of people
working around this by hand and not agreeing on how.

**The template DB `gipricing` is migrations-only at main's head: rebuilt (`dropdb`, `createdb`, `alembic upgrade head`) after a migration lands, never seeded.** Rows other than `alembic_version` and migration-inserted rows (`environments`, `tenant_marker`), or `BLOB_NOT_FOUND` on a clone, mean template drift: a stale `blobs` row makes a fixture `put` dedup to an object missing from the test bucket, a wrong-cause red. Rebuilt 2026-10-17 at `d4e81b7a2c95` (main `cf509df8`), as the lead and the maintainer's ruling report it; not re-read by this author.

**The per-worktree name is `gipricing_<leaf>_<hash>`: the leaf directory name plus the first
8 hex characters of the SHA-1 of the full resolved checkout path.** `WT` above and
`_worktree_database_name()` in `backend/tests/conftest_db.py` compute the same string, and
`test_conftest_db.py` asserts two checkouts sharing a leaf get different names and that the
name fits PostgreSQL's 63-byte identifier limit (the leaf is cut to 44 characters so the
server never truncates the hash off). This closed FD-1196: until 2026-09-28 the name was
the leaf alone, so every `<job-dir>/<member>/tree` checkout derived `gipricing_tree`, two
gates shared one database, and `python-test`'s "mutually destructive" case applied. **Two
consequences:** a database made under the old leaf-only name is no longer found (create the
new one with the block above; `dropdb` the old), and moving or renaming a checkout changes
its database name. An explicit `GIP_TEST_DATABASE_URL` still bypasses the derivation
(`test_database_url()` reads it first), which remains the way to name a database for a
branch.

**Reproduction of the pre-fix collision** (2026-09-28, main `ed123cb0`, leaf-only naming). Two throwaway worktrees were added at
`<job-dir>/r1/tree` and `<job-dir>/r2/tree`. A probe script ran the fixture's own
`_worktree_database_name` in each: it extracts the function's source from
`backend/tests/conftest_db.py` with `ast` and sets `__file__` to that file's path. Each
run was launched with `env -C <checkout> python3 dbname-probe.py`:

```text
…/hardener/r1/tree/backend/tests/conftest_db.py -> gipricing_tree
…/hardener/r2/tree/backend/tests/conftest_db.py -> gipricing_tree
…/hardener/tree/backend/tests/conftest_db.py -> gipricing_tree
…/hardener/tree2/backend/tests/conftest_db.py -> gipricing_tree2
```

Three different checkouts gave one name. Only the checkout with a different leaf
(`tree2`) got its own database. Both throwaway worktrees were removed afterwards.

**THE GATE BODY. This block is the single definition** — `.claude/agents/gate-runner.md`
points at it rather than restating it, because two copies of a gate body is how they
diverge. Copy it verbatim.

```bash
mkdir -p /tmp/slots
WT="$(basename "$PWD" | cut -c1-44)_$(pwd -P | tr -d '\n' | sha1sum | cut -c1-8)"
gate_body='
set -u
L=$(mktemp -d)
export POLARS_MAX_THREADS=4 RAYON_NUM_THREADS=4 TOKIO_WORKER_THREADS=4 OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4
export GIP_TEST_DATABASE_URL=postgresql+asyncpg://gipricing:gipricing@localhost:5432/gipricing_'"$WT"'
case $GIP_GATE_SLOT in */gate-1) export GIP_REDIS_URL=redis://localhost:6379/1;; */gate-1b) export GIP_REDIS_URL=redis://localhost:6379/2;; *) echo "unknown GIP_GATE_SLOT $GIP_GATE_SLOT"; exit 3;; esac
( uv run ruff check .                                 >$L/ruff.log          2>&1; echo $? >$L/ruff.rc ) &
( uv run mypy                                         >$L/mypy.log          2>&1; echo $? >$L/mypy.rc ) &
( uv run lint-imports                                 >$L/import_linter.log 2>&1; echo $? >$L/import_linter.rc ) &
( python3 scripts/audit-docs.py                       >$L/audit_docs.log    2>&1; echo $? >$L/audit_docs.rc ) &
( uv run python scripts/req-coverage.py               >$L/req_coverage.log  2>&1; echo $? >$L/req_coverage.rc ) &
( uv run python scripts/generate-contracts.py --check >$L/contracts.log     2>&1; echo $? >$L/contracts.rc ) &
( uv run pytest -q                                    >$L/pytest.log        2>&1; echo $? >$L/pytest.rc ) &
wait
nfail=0; failed=""
echo "| stage | result | detail |"
echo "|---|---|---|"
for s in ruff mypy import_linter audit_docs req_coverage contracts pytest; do
  rc=$(cat $L/$s.rc)
  if [ "$rc" = "0" ]; then
    echo "| $s | pass | exit=$rc |"
  else
    echo "| $s | FAIL | exit=$rc |"
    nfail=$((nfail+1)); failed="$failed $s"
  fi
done
echo ""
if [ "$nfail" = "0" ]; then
  echo "GATE: pass — 7 of 7 stages passed"
else
  echo "GATE: FAIL — $nfail of 7 stages failed:$failed"
  echo "logs: $L"
fi
[ "$nfail" = "0" ]
'
got=0
final=1
for i in 1; do
  flock -n -E 99 /tmp/slots/gate-$i -c "export GIP_GATE_SLOT=/tmp/slots/gate-$i; $gate_body"
  final=$?
  if [ "$final" -ne 99 ]; then got=1; break; fi
done
if [ "$got" = "0" ]; then
  flock -w 7200 -E 98 /tmp/slots/gate-1 -c "export GIP_GATE_SLOT=/tmp/slots/gate-1; $gate_body"
  final=$?
fi
( exit "$final" )
```

**The seven stages are independent, so they run at once inside one slot.** All seven are
read-only checks against the same tree, and the three that write, write to different
places: `.ruff_cache`, `.mypy_cache`, `.pytest_cache`. `pytest` is the only one that
touches the database, and it has the per-worktree DSN to itself. Nothing here reads
another stage's output, so there is no ordering to preserve — the old `&&` chain was
sequencing them for no reason beyond it being the obvious way to type a list.

**The slot count did not change, and neither did the lock.** There is still one
`flock` — one non-blocking attempt, then a single blocking wait on slot 1 — and it
still wraps the whole body. The parallelism is *inside* the slot, so the box still runs at
most one gate at once (`RL-1445`) and the thread caps still hold each stage to 4. **Do not give
each stage its own `flock`**: that is seven locks where the budget assumed one, and it
reinstates exactly the double-lock deadlock `GIP_GATE_SLOT` exists to prevent.

**Start no background process inside a held slot; if unavoidable, stop it and its children
by their own pids before release; check with `fuser <lockfile>` that only your pid holds
it.** Why: on 2026-10-08 (S2) a pnpm/vite wrapper started inside `flock -c` inherited the
lock fd and held gate-1 for about 17 minutes after the run ended.

**Gate-2 standing rule: one docs check beside one code gate, and nothing else.** From the entry "2026-10-10 03:41:56 BST — RULINGS: S4's test_audit_docs_ids.py 82→83 YES; evidence form accepted; GATE-2 pairing becomes STANDING (docs ∥ one code gate only)" in `~/gi-pricing-plan.local/channel/to-lead.md`, item 3, verbatim: *"From now on, gate-2 may run ONE DOCS check (audit-docs, (retired: doc-index, the register lint, migrate --verify) the docs pytest subset) concurrently with ONE code full gate on gate-1, never beside a measurement. Two concurrent code gates remain NOT allowed (untested). Any timing-sensitive failure while gate-2 is busy is re-run ALONE before it counts."* The rule rests on three clean pairs, and is limited to exactly what they tested: pair 1, #1250's gate beside finisher-s3's docs checks (00:24–01:10); pair 2, S4's gate beside D2's checks (01:53–02:40); pair 3, S4's re-gate beside D3's checks (02:54–03:40), all on 2026-10-10 BST.

**The rule and the roles' sweep-pause bullet do not conflict** *(added 2026-10-12, on the maintainer's (by delegation) entry "2026-10-11 23:25:12 BST" item 4(a) in `to-lead.md`)*. The charters' bullet pauses a *sweep or batch* of checks (audit-docs, merge-tree or doc-id over many PRs, check loops) for the whole of any held gate slot. The standing rule permits *one* docs check, run **through** `flock /tmp/slots/gate-2` (so two cannot overlap), beside *one* code gate on gate-1. A single gate-2 docs check is not a sweep. It is a breach if two docs checks overlapped, if the gate-2 flock was skipped, or if the run was a batch over many PRs. It never runs beside a measurement or an ALONE window, and a timing-sensitive red seen while gate-2 was busy is re-run alone before it counts. The roles' bullet was never reconciled with this rule until the clarifying line of 2026-10-12 (seven role files); the original paragraph above was owed to "the next docs batch" by the 03:41:56 entry and landed in D6.

**The PreToolUse hook command works from any working directory, and a rename of its script changes `.claude/settings.json` in the same commit.** The `if` filter on `.claude/settings.json`'s retry-cap hook is best-effort **by documented design** (the [hooks reference](https://code.claude.com/docs/en/hooks#bash-if-matching)): a Bash call Claude Code cannot parse statically (a pipe, `$(…)`, a heredoc) runs the hook whatever the pattern says. So the registered command names `scripts/hooks/retry_cap_hook.py` by `"${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"/…`, not relative to the cwd; a relative path exited 2 (a blocking exit) on every such call after a `cd`. This is documented behaviour, not a Claude Code bug (measured on 2.1.296 for PL 9617). Every session runs the checkout's copy of the script by that path, so moving or renaming it without editing the settings in the same commit locks every Bash call; `tests/test_hook_registration.py` reds the gate if the script named is missing.

**Read the table, not the exit code alone.** The body's last statement is
`[ "$nfail" = "0" ]`, so a failing gate exits 1 and a passing one 0 — and 1 is
distinguishable from the wrapper's busy-slot 99, which is what the `-E 99` fix below is
for. **The block now ends with the gate's own status** (`( exit "$final" )`: a subshell, so
it sets `$?` without exiting an interactive shell that pasted it). A slot that ran gives the
body's rc; the blocking fallback runs only when no slot ran, and a fallback whose `flock -w`
expires exits **98** (`-E 98`), never 0 and not the body's own 1. **The old tail is a trap:**
it ended `[ "$got" = "0" ] && flock -w 7200 …`, so when a slot ran (`got=1`) the last command
was the false test and **a 7-of-7 pass exited 1**. A caller checking `$?` read every
first-slot pass as a failure, and the stage table was the only truthful result. On a failure the body prints the scratch directory holding all seven logs; read the
failing stage's log there rather than re-running the gate to see the output.

**`generate-contracts.py` runs with `--check` here, and that is a change.** This block
used to end with a bare `uv run python scripts/generate-contracts.py` — no `--check` — so
the local gate *regenerated* the contracts instead of detecting drift. Two consequences,
both bad: the local gate could never fail the way CI's `--check` fails, so "gate green
locally" said nothing about the check that actually gates the merge; and it wrote into
`docs/contracts/`, which for an executor whose brief forbids touching `docs/` is a
surprise edit appearing in `git status` from a command labelled as a check.
`.github/workflows/python.yml` and `.claude/agents/gate-runner.md` both already used
`--check`; this block was the odd one out. When `--check` reports drift, regenerate
deliberately with `uv run python scripts/generate-contracts.py` and commit the result.

**The body sets `GIP_TEST_DATABASE_URL` and `GIP_REDIS_URL`, and the suite refuses to run without a
usable `GIP_REDIS_URL`.** `backend/src/app/config.py` defaults `redis_url` to
`redis://localhost:6379/0`, the live database 0 on a shared box, and a backend test run with the variable
unset once deleted a Celery list from it (#1806). So `backend/tests/conftest.py`'s `pytest_configure`
ends the run with **exit code 4** and a message, before any test or app starts, when
`GIP_REDIS_URL` is unset or empty, names database 0, or has no database index (redis-py reads that as 0).
Set a scratch database, 1 or higher, for every backend test run outside a gate, e.g.
`export GIP_REDIS_URL=redis://localhost:6379/12`; the gate template sets its slot's own. The message
never prints the URL. The default in `config.py` stays: it is the app's, not the suite's. CI's `Tests` step
sets `/1`. `GIP_BLOB_ENDPOINT_URL` is still omitted from this block, because `config.py` defaults it to
exactly the value CI sets (`blob_endpoint_url: str = "http://localhost:9000"`); if the compose stack
moves off its default ports it comes back into this block.

**`nproc` lies inside this body.** GNU `nproc` honours `OMP_NUM_THREADS`, so once the
caps above are exported it reports `4` on this 16-core box. That is the intended effect
for anything sizing a pool off it — but it means `nproc` cannot be used *inside* the gate
to learn how big the machine is. Read `/proc/cpuinfo` or `getconf _NPROCESSORS_ONLN` for
that.

**`GIP_GATE_SLOT` is the announcement, not a second lock.** The repository-root
`conftest.py` (W37-6) enforces the same budget for a *bare* `uv run pytest -q` — thread
caps by `os.environ.setdefault` and a `flock` on the identical `/tmp/slots/gate-1`
file this wrapper uses — because the wrapped form above was typed wrong three times in
one day and a bare invocation should still be safe. `export GIP_GATE_SLOT=/tmp/slots/gate-$i`
before the `&&`-chain is what stops that conftest hook from taking a *second* lock on a
file its own ancestor process (this `flock`) already holds: `pytest_configure` checks the
variable first and does nothing when it is set, trusting the wrapper. Without the
announcement, a correctly-wrapped run and the conftest's own enforcement would each try to
lock the same file from unrelated open file descriptions — the child's `flock()` blocking
forever on a lock its own parent holds and never releases until the child exits. Never
compose the gate command without this export; it is not optional decoration.

The same variable names the deployment switch's Redis channels (FD-1838): `switch_stack` in
`app.platform.deployment_switch` appends the slot's basename, so two slots do not share a
PREPARE quorum. A process with no slot (production) is unchanged.

**Why every worktree needs its own database.** `backend/tests/conftest_db.py`'s
session-scoped teardown `TRUNCATE`s the whole test database at every `pytest` session's
end. Two executors running full suites concurrently against the same DSN are two sessions
sharing one database — the first to finish truncates every table out from under the
second, mid-run, and it presents as an unrelated flaky regression (see
[`python-test`](../python-test/SKILL.md)'s "mutually destructive" section for the full
symptom table). Measured 2026-09-04: a capped, correctly-`flock`ed gate still came back
2 failed / 3119 passed in code its own branch never touched, because a second worktree's
suite was executing concurrently — confirmed via the decisive diff check
(`git diff --stat origin/main...HEAD -- '*.py' … backend/ … scripts/`, empty) that the
failing branch could not have caused it. **This is why the gate block above exports
`GIP_TEST_DATABASE_URL` pointing at `gipricing_<leaf>_<hash>`, not the shared `gipricing`
DB** — the `gipricing` role is superuser with `rolcreatedb` (confirmed by direct query),
so per-worktree databases cost nothing to create. **CI is unaffected**: GitHub-hosted
runners get a fresh Postgres/Redis/MinIO per run
(`.github/workflows/python.yml`), so this is a shared-local-box problem only — no merge
decision, which is always made on CI state via `ci-watcher`, needs re-examination for it.
Until every gate exports its own `GIP_TEST_DATABASE_URL`, a local "gate green" or "gate
shows two unrelated failures" claim is not evidence either way — say so in the PR body and
let CI decide, as it already does.

**Fallback, not the default**: if a branch's `alembic upgrade head` cannot run cleanly
against a fresh per-worktree copy, serialise instead — a single system-wide lock file
(e.g. `flock /tmp/slots/db-exclusive`) held only for the portion of a run that executes
tests (`--collect-only` never enters test setup, so the teardown never fires and needs no
lock). Record in the ledger when this fallback is used; it re-serialises the gates the
process slots were widened to parallelise, so it is the exception.

**RETIRED (ADR-2136):** the same shape for `migrate --verify`, also two slots; kept for history:

```bash
verify_body='POLARS_MAX_THREADS=4 RAYON_NUM_THREADS=4 TOKIO_WORKER_THREADS=4 OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 MKL_NUM_THREADS=4 python3 scripts/doc-id.py migrate --verify <root>'
got=0
final=1
for i in 1 2; do
  flock -n -E 99 /tmp/slots/verify-$i -c "export GIP_VERIFY_SLOT=/tmp/slots/verify-$i; $verify_body"
  final=$?
  if [ "$final" -ne 99 ]; then got=1; break; fi
done
if [ "$got" = "0" ]; then
  flock -w 7200 -E 98 /tmp/slots/verify-1 -c "export GIP_VERIFY_SLOT=/tmp/slots/verify-1; $verify_body"
  final=$?
fi
( exit "$final" )
```

Same announcement shape as `GIP_GATE_SLOT` above: (the deleted verifier)'s `verify()`
checks `GIP_VERIFY_SLOT` first and skips its own `/tmp/slots/verify-{1,2}` lock when the
wrapper has already announced one, so a correctly-wrapped `migrate --verify` run never
double-locks against itself.

**Both slot wrappers above carry `-E 99` on the non-blocking attempts and `-E 98` on the
blocking fallback, and both are load-bearing, not decoration.** Before
it was added, each loop read `flock -n /tmp/slots/<name>-$i -c "..." && { got=1; break; }`.
`flock -n`'s exit code, when the lock IS acquired, is the wrapped command's own exit code —
and `flock`'s exit code when the lock could NOT be acquired is **also 1**, the same value an
ordinary failing command returns. `&&` cannot tell "this slot was busy, try the next one"
apart from "this slot ran the command and the command failed", so on any non-zero exit the
loop wrongly assumed the lock was busy and re-ran the full command on the next slot, then
again in the blocking fallback. Verified directly: `flock -n <lock> -c 'exit 3'` returns 3
(a command exit passes through untouched), but `flock -n <lock> -c 'exit 1'` also returns 1
— indistinguishable from a busy lock using only `&&`. `-E 99` makes `flock` return 99
specifically for "lock not acquired" (a code no wrapped command here produces on its own),
so the loop now checks `$rc -ne 99` instead of relying on `&&` — a busy slot is
distinguishable from any exit code the wrapped command itself can produce.

**The two wrappers bit asymmetrically, and neither bite is rare.** `migrate --verify`'s
*normal, successful* pass exits 1 (the standing red with the verdict set unchanged is a PASS
under RL-1045 §1), and a moved set exits 3 — neither is 0, so under the old loop **every
run** hit two busy-looking slots plus the blocking fallback and executed the instrument
**three times**. The gate wrapper only mistriggers when the gate **fails** (a green gate
exits 0 and the old `&&` correctly stopped after one pass) — but a failing gate ran **four
times** (one run per slot plus the fallback), exactly when someone is iterating on a red gate and
least wants triple-cost turnaround.

**Correctness was never in question — only timing and scratch cost.** All the slot passes (or plus the fallback)
passes agree byte-for-byte; nothing about `migrate --verify`'s or the gate's verdict was
ever wrong. What the bug corrupted is **any elapsed-time figure taken under the old
wrapper**: a "how long does a verify take" reading is roughly 3x the instrument's true
per-run cost, because it silently timed three sequential runs as if they were one. Each pass
also creates its own `/tmp/doc-id-verify-*` scratch tree, so a triple run under the old loop
leaves up to three such trees behind — `/tmp` is tmpfs here, so that cost is RAM, and it
does not show up in `df /`.

**How it was found:** one run's captured log carried the full verify report three times
over, against three separate scratch trees, byte-for-byte identical each time. Three
separate agents had independently reproduced the exact same triplication — which is the tell
that the defect is in the documented procedure itself, not in any one user of it.

**Broken-input proof, runnable by anyone reading this:**

```bash
flock -n /tmp/slots/probe -c 'exit 1' && echo ran-once
flock -n /tmp/slots/probe -c 'exit 1' && echo ran-again   # both echo under the OLD (&&) loop shape
```

Under the old loop shape (`&&`-chained, no `-E`), a body that exits 1 runs on **every** slot
the loop tries, because `flock`'s own busy-lock code and the body's failure code are the
same value. Under the corrected loop (`-E 99`, checked via `$rc`), the same body still fails
once per slot attempt — but a lock genuinely held by another process now short-circuits with
`rc=99` and is skipped without ever invoking the body, where the old shape could not tell the
difference.

Iterate with targeted tests (`pytest <file> -k <symbol>`) while working, uncapped and
unslotted — the slot budget is for the full gate and full `--verify` only, run once each,
before push.

**Compliance is checked externally, never self-reported:** `ps -o ppid= -p <real pytest
pid>` (find the pid via `ps -eo pid,args | grep '[/]\.venv/bin/pytest'` — the real binary
path, never a bare `pytest` string match, which self-matches a `pgrep -f pytest` wait-loop
wrapper's own argv) must resolve to a `flock` process, and `/proc/<pid>/environ` must carry
the six thread-cap variables. A gate whose parent is `uv run pytest -q` directly is a
violation, full stop — the dispatch brief's prose is not evidence it ran.

**Concurrency budget on a shared box (multiple executors/worktrees at once): 1 gate slot (`RL-1445`),
2 verify slots.** *(Was 3 gate slots until 2026-09-29, when the box was resized to 8 vCPU.)* Read load as **CPU demand**, not the load-average number alone: 150+
Python test threads plus Polars/DuckDB's `tokio-rt-worker`/`async-executor-` pools (sized to
`nproc` by default, hence the cap above) make the load average count runnable/blocked
threads, which inflates it well past actual CPU-seconds. The honest figure is
`(sum of %CPU over every real pytest binary) / (100 × core count)` — measured at ≈1.15 on
this box with six real gates running (load average read 82 the same moment), i.e. mildly
oversubscribed, not the six-fold the raw load number suggests. Report both numbers together.
Re-measure after one cycle with the cap applied and every real gate's parent confirmed as
`flock`: if capped gates hold at ≤2 cores each, the slot count can rise to 4 (record the new
figure in whatever ledger governs the run before changing this number); if not, it stays
at 3.

Use `generate-contracts.py --check` rather than the plain regenerate when auditing: the
plain form *writes* the drift away instead of reporting it.

**`pytest -q` needs the compose stack up, and nothing in the command says so.** CI starts
Postgres and Redis as `services:` and **MinIO as an explicit step** (`python.yml:125-129` —
a `services:` entry cannot express it, because `minio/minio` needs `server /data`). Locally
that infrastructure is yours to start, from the *Local infrastructure* section far below:

```bash
docker compose -f deploy/docker-compose.yml up -d --wait   # BEFORE the gate, not just the demo
```

**Without it the suite does not error usefully — it comes back mostly green with a handful
of failures**, which is the dangerous shape. Seen 2026-08-30 on WK-671 Task 3A: 2,347 collected,
**5 failed**, and **255 `botocore.EndpointConnectionError`** entries that were only visible
because the run was piped through `tail`. Most infra-dependent tests skip when the stack is
absent; a few fail instead. **A test that fails rather than skips on missing infrastructure is
indistinguishable from a real regression**, and on that occasion the lead misdiagnosed it as
F45 contention and the executor agreed — while the refuting `botocore` line sat in the
executor's own report. F45 needs a database that exists and gets truncated; there was no
database at all.

So: **bring the stack up before the gate, and if the suite is red, check `docker ps` before
diagnosing anything.**

### Before pushing, scan every commit, not only the final diff

A push publishes every commit in the range, not only the branch's final tree. A line added in one commit and removed in a later one is gone from the final diff, but it is still in the history the push makes public. Once pushed, it cannot be taken back. So the check before a push reads each commit on its own: its message, and the lines its own diff adds.

The range is what the push publishes: `origin/<branch>..HEAD` for a branch that already has a pull request, and `origin/main..HEAD` for a new branch. A merge of `main` into the branch brings `main`'s own commits into that range. They are scanned too, and any hit in them is `main`'s own text, already public.

CI's `history-policy` workflow checks commit messages for one pattern, a session link. It does not read diffs. Before every push, save this as a script file and run it with `bash`, not by pasting it into a login shell (its `exit 1` would close that shell):

```bash
range=origin/main..HEAD   # or origin/<branch>..HEAD for a branch with a pull request
# Every pattern that must never be published. Add the project's other banned patterns here.
# Each alternative is written with a bracket class, so this line does not match itself
# when the commit that adds it is scanned.
pattern='[c]laude[.]ai/code/session|[C]laude-Session:|/hom[e]/[a-z]|[.]local/share|scratc[h]/'
# Positive control: a 0 below means something only if the pattern matches a known positive.
# The positive is assembled from two pieces, so no line of this script holds a match.
probe="see /ho""me/user/x"
printf '%s\n' "$probe" | grep -qE "$pattern" || { echo "pattern matches nothing: fix it"; exit 1; }
for c in $(git rev-list $range); do
  msg=$(git show -s --format=%B "$c" | grep -cE "$pattern")
  diff=$(git show --format= "$c" | grep '^+' | grep -v '^+++' | grep -cE "$pattern")
  echo "${c:0:8} message=$msg added-lines=$diff"
done
```

Every row reads `message=0 added-lines=0`, or each hit is read and listed in the pull request body with the reason it may stand. Some text may name a working directory on purpose, for example a skill that tells a reader where local logs live. An unread hit is a stop. Merge commits are included: their message counts, and `git show` of a merge prints only lines that differ from both parents.

A non-zero row on a commit that is already pushed cannot be fixed by a new commit. Stop and ask the maintainer before anything else.

### Running a check beside a gate: a probe that gates, not one that prints

The sweep-pause rule in every command-running role file (`.claude/roles/*.md`, the bullet
beginning "A sweep or batch of checks … PAUSES for the WHOLE of any held gate slot") needs a
probe whose result **stops** the check. Two incidents on 2026-10-06 show the difference: a
chain ran `audit-docs` in the same command as a slot probe that printed `HELD1` — the probe
reported, it did not gate (`channel/from-lead-2026-10-06.md`, entry "01:51:00 BST"); and a
sweep ran beside a held gate-1 (same file, entry "01:41:35 BST"). **A probe whose result is
only printed is not a control.**

```bash
held=
for s in /tmp/slots/gate-1 /tmp/slots/gate-2; do
  flock -n -E 75 "$s" true; rc=$?
  [ "$rc" -eq 0 ] || held="$held ${s##*/}(rc=$rc)"
done
[ -z "$held" ] || { echo "SLOT HELD:$held — check not run" >&2; exit 75; }
python3 /abs/path/to/scripts/audit-docs.py   # or any batch of checks
```

- **`-E 75`** makes "busy" a distinct code, so it reads apart from any other `flock` failure
  (the `-E 99`/`-E 98` reasoning in the slot wrappers above; `flock -- cmd` is a different
  trap and exits 69 here).
- **Any nonzero refuses**, not only 75: an error is not a free slot.
- **The refusal exits**, so the check after it cannot run. Printing and carrying on is the
  defect.
- **Never `cd` inside the wrapper**: pass absolute paths or `--directory` to the checks.
- **Check scratch (`TMPDIR`, `--verify` dirs) goes under `/home` or the job dir, never `/tmp`**: `/tmp` is a 16 GB tmpfs, i.e. RAM. It hit 99% on 2026-10-06, and a full `/tmp` shows up as odd `mypy` or `pytest` internal errors.

**Residual, named:** a gate can take a slot between the probe and the check. The pattern
bounds the overlap; it does not remove it. For a long check, re-probe between stages.

Verified: 2026-10-06 on this box against main a9ef6777. Held: gate-1 held by another
session's gate → `SLOT HELD: gate-1(rc=75) — check not run`, exit 75, check not run. Free
case: same loop over scratch lock files → check ran. See the PR body for output.

### `mypy`'s `files` list, and why it cannot be one flat list covering everything

Since 2026-08-30 the bare `uv run mypy` above also covers the repo-level `tests/` root, the
demo seed (`examples/fremtpl2`), and the two live operational skill scripts
(`.claude/skills/balance-watch/scripts`, `.claude/skills/reporter-cycle/scripts`) — before
that, nothing under `.claude/` and no test file anywhere was type-checked at all, and both
gaps had already concealed real defects (a wrong import path in a test, and three real bugs
in `balance_watch.py`).

**It still does not cover `packages/model-schema/tests`, `packages/pricing-core/tests` or
`backend/tests`, and cannot by adding them to `files`.** Every test directory lacks
`__init__.py` (deliberate — `python-test`'s own note explains why: it mirrors pytest's
`--import-mode=importlib`, which is what lets two packages each own a `conftest.py` and a
`test_money.py`). mypy has no equivalent of importlib mode: combining any two such
directories in **one invocation** is not a size problem, it is a hard failure —

```
error: Duplicate module named "conftest" (also at "packages/model-schema/tests/conftest.py")
```

— confirmed by actually trying it, not assumed. Each test directory needs its **own**
scoped invocation, one src tree combined with only its own tests — the same shape this
skill already uses for `bench-model.py --only curve`, one phase at a time.

Two settings make even the *current* `files` list work, and both are load-bearing:
`explicit_package_bases = true` is required the moment any `__init__.py`-less directory is
in `files` at all (without it, mypy's own fallback inference is what produces the
duplicate-module collision above, even for a single directory). And `mypy_path` must then
name every source root explicitly, `backend/src` included — leaving it out made `backend/src`
unable to resolve its own internal imports (`app.errors` etc.) once the flag was on, 536
bogus `import-untyped` errors that looked exactly like a real defect until `mypy_path` was
corrected and the count went to zero.

**Real per-directory debt, measured 2026-08-30** (`--strict --explicit-package-bases`, own
`mypy_path`, `--no-incremental` so concurrent runs don't race the cache) — not yet reduced,
reported so the next PR knows the shape rather than re-deriving it:

```bash
MYPYPATH="packages/model-schema/src" uv run mypy --strict --explicit-package-bases \
  packages/model-schema/src packages/model-schema/tests           # 144 errors / 14 files

MYPYPATH="packages/model-schema/src:packages/pricing-core/src" uv run mypy --strict \
  --explicit-package-bases packages/model-schema/src packages/pricing-core/src \
  packages/pricing-core/tests                                     # 107 errors / 23 files

MYPYPATH="packages/model-schema/src:packages/pricing-core/src:backend/src" uv run mypy \
  --strict --explicit-package-bases packages/model-schema/src packages/pricing-core/src \
  backend/src backend/tests                                       # 1243 errors / 82 files
```

`backend/tests`' 1243 is dominated by `no-untyped-def` (769 of them — mechanical, a missing
`-> None` or parameter type), but the remaining ~470 (`arg-type`, `union-attr`,
`no-untyped-call`, `index`…) are not. Large enough that fixing it is its own PR (or several),
not a config edit.

**A reused `async with ... as session:` name can make mypy misresolve an unrelated overload,
not just look untidy.** `examples/fremtpl2/seed.py`'s `run()` rebinds the name `session`
nine times across the function body and two nested closures — ordinary here, since each
`async with database.unit_of_work() as session:` / `database.session() as session:` block
scopes cleanly at runtime. Under `--strict` with the `explicit_package_bases`/`mypy_path`
pair this file now needs, one specific occurrence (`session.get(DatasetVersionRow, first)`,
guarding the "was the failed version left mid-run" check) resolved `AsyncSession.get()`'s
generic overload against `ValidationRuleRow` — the entity type an *earlier, unrelated*
`row = ValidationRuleRow(...)` binds `row` to, nothing to do with this call — and reported a
real-looking `arg-type` error (`type[DatasetVersionRow]` "incompatible" with what `.get()`
expected) for a line that was correct as written. A same-shaped fix already in this file
(renaming the *result* to `version_row`, adding `assert version_row is not None`) narrowed a
genuine `X | None` correctly but left this one standing, because it renamed the wrong
binding — the risk is `session`'s reuse, not `row`/`version_row`'s. Renaming *this*
occurrence's `session` to `verify_session`, nothing else, took the file from 4 errors to 0.
No other reused `session` binding in the file triggers it, so the fix is the one rename, not
a repo-wide rule against the pattern — but the shape (many `async with X as <name>:` blocks
sharing one name in a long function, one `.get()`/generic call among them) is worth
recognising before re-diagnosing it as a real type bug a second time.

### Frontend (`.github/workflows/frontend.yml`)

```bash
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend generate:api        # then type-check: the client is git-ignored,
                                        # so a diff against it can never fail
pnpm --dir frontend lint && pnpm --dir frontend type-check
pnpm --dir frontend test && pnpm --dir frontend build
```

`--frozen-lockfile` from a **clean** `node_modules` is what CI does, and a populated one
hides a missing dependency.

**pnpm is not on this image** and `corepack enable pnpm` fails on it. The way in is:

```bash
npm config set prefix ~/.npm-global && npm i -g pnpm    # then put that bin on PATH
```

### `pnpm add` leaves an `allowBuilds` prompt that fails every later install

pnpm 11 refuses to run a dependency's build script until someone decides whether to allow
it. When `pnpm --dir frontend add <pkg>` pulls in a transitive dependency with a build
script, it does three things:

- it adds the dependency and updates the lockfile;
- it writes `frontend/pnpm-workspace.yaml` with an **unanswered** placeholder;
- it prints `ERR_PNPM_IGNORED_BUILDS` and **exits 1**, although the add succeeded.

Here is the placeholder that `@vue-flow/core@1.48.2` produced through `vue-demi@0.14.10`:

```yaml
allowBuilds:
  vue-demi: set this to true or false
```

**While the placeholder stays, every later install fails.**

- `pnpm --dir frontend install --frozen-lockfile` exits 1. That is CI's first frontend step.
- `pnpm --dir frontend generate:api` exits 1 too, before `openapi-typescript` runs. Its
  deps-status pre-check runs `pnpm install` and prints:

  ```text
  [ERR_PNPM_IGNORED_BUILDS] Ignored build scripts: vue-demi@0.14.10
  Run "pnpm approve-builds" to pick which dependencies should be allowed to run scripts.
  [ERROR] Command failed with exit code 1: pnpm install
  ```

Nothing was generated, so `src/api/generated/` does not exist. Every later `type-check`
then reports **phantom type errors in views you did not touch**: 143 at `df8e5811`. It
reads like a regression in the dependency you just added. It is not one.

**The fix is to answer the placeholder** in `frontend/pnpm-workspace.yaml`, and to commit
the file with the lockfile in the same PR:

```yaml
allowBuilds:
  vue-demi: false
```

`false` is safe for `vue-demi` because its build script only picks which of its builds to
use. `scripts/postinstall.js` calls `switchVersion(3)` for any Vue `3.x`. The `lib/`
shipped in the tarball is already that build: `lib/index.mjs` opens with
`var isVue3 = true`. Skipping the script leaves the Vue 3 build in place.

**For any other package, read its build script before you answer.** `false` is right
only when the script does nothing the package needs at runtime. When it compiles a native
binary, the answer is `true`, and the PR says why.

### Read each command's own exit code

`cmd | tail -1 && echo ok` reports **tail's** exit code, and has produced a false "clean"
here more than once. The same trap in other clothes: a `✓` echoed on `head`'s status rather
than the command's, and a `\echo` in `psql` that printed unconditionally and read as success
while the `ERROR` line above it proved the opposite.

### `gh --jq` always exits 0, whatever the predicate says

`gh`'s built-in `--jq` filters the output but **does not adopt jq's exit code**, so a
boolean predicate prints `false` and still succeeds. Verified 2026-08-30 against a merged
PR #438:

```bash
gh pr view 438 --json state --jq '.state == "OPEN"'   # prints: false   exit: 0
gh pr view 438 --json state | jq -e '.state == "OPEN"' # prints: false   exit: 1
```

**This silently breaks every loop and `&&` built on it.** `until gh pr view N --json … --jq
'<done?>'; do sleep 60; done` exits on the first iteration regardless of the answer, because
the condition is always true. A CI watcher written that way reports "terminal" the moment it
starts. Pipe through real `jq -e` when the exit code is load-bearing; `--jq` is fine for
formatting output a human or a later command will read.

Same family as the two above, and as `pgrep -af 'pytest'` matching its own wrapper
(`python-test`): **a check whose exit code is decoupled from the thing it checks.** The
question to ask of any guard is not "is it the right command" but "can this ever come back
negative" — run it once against a case you know is false, and see.

### vitest exits 1 while printing every test as passed

The worst form of the trap above, because here the command's **own** exit code is the honest
one and its **own** printed summary is the misleading one. An unhandled error thrown outside
a test — from a timer, an animation frame, a promise nothing awaits — is counted separately
from assertions:

```
 Test Files  39 passed (39)
      Tests  231 passed (231)
     Errors  80 errors          <- the only line that says anything is wrong
```

Exit code 1. Every test genuinely passed. A gate read by eye calls this green, and W6b-1b
shipped two commits that were red this way before anyone noticed.

**The cause here is ECharts.** `vue-echarts` paints to a canvas jsdom does not provide, so
every render leaks `TypeError: Cannot read properties of null (reading 'clearRect')` out of
zrender's animation loop — asynchronously, after the test that mounted the chart has already
passed. Any component test that mounts a real chart does this.

**The fix is to stub the renderer**, not to shim a canvas. Each chart asserts the `option`
object it computes, which is the thing worth asserting anyway:

```ts
vi.mock("vue-echarts", () => ({
  default: { name: "VChart", props: ["option"], template: "<div data-testid='chart' />" },
}));
```

`HistogramChart.test.ts` is the precedent. A **view** test that mounts charts incidentally
needs the same stub even though it asserts nothing about them.

**To detect it:** `echo "exit=$?"` on its own line after the run — never `&&`, never piped —
and treat a non-zero exit as failure even when the summary says otherwise. Grep the output
for `Errors ` as well as `Tests `; the two are different counters and only one of them is
in the line most readers stop at.

### Never end a turn with a command still running — the suite, a benchmark, anything

`uv run pytest -q` collects a number of tests that drifts as tests are added — read it
fresh with `uv run pytest --collect-only -q | tail -1` rather than trusting a pasted
figure — and routinely runs past the **10-minute foreground limit**, so the tool
backgrounds it. That is fine for the main thread, which is
re-invoked when the command exits. **It is a trap for a subagent**: a backgrounded command
does not notify an agent that has already ended its turn, so the agent stops "waiting for
the completion notification" and waits forever. Seen 2026-08-30, WK-671 Task 3A — the executor
had a green gate and a finished commit and sat idle on a run that was healthy the whole time.

**The primary form has no wait loop at all.** The gate/verify slot wrapper above
(`flock -n /tmp/slots/gate-N -c "..."` / `flock -w 7200 /tmp/slots/gate-1 -c "..."`) is
itself a foreground blocking call — it returns when the wrapped command exits, keeping the
agent's turn open with nothing to poll. Reach for a wait loop only when there is no such
foreground call to make: waiting on a process someone else started, or one launched via
`run_in_background` that cannot be re-issued in the foreground.

**Corrected 2026-09-04, after this exact loop stalled fifteen shells across six agents in
one session** — the loop this section prescribed matches its own command line every time,
because the pattern is a literal substring of the `until ! pgrep -f '<pattern>'` shell's
own argv, however specific `<pattern>` is made. `bin/pytest -q` does not save it: the
wrapper shell's command line still contains the string `bin/pytest -q` verbatim, inside
the quotes. **Any `pgrep -f PATTERN` run from inside a shell whose own command line
contains `PATTERN` matches that shell.** Fixed two ways, in order of preference:

- **Where a PID is available** (the command was launched by this same agent),
  `while kill -0 "$pid" 2>/dev/null; do sleep 20; done` — `kill -0` tests a specific PID,
  never a text pattern, so it cannot self-match.
- **Where only a pattern is available** (waiting on someone else's process), bracket one
  character of the pattern so the wait shell's own argv no longer contains the literal
  substring `pgrep` is searching for: `pgrep -f '[b]in/pytest -q'` — the search string
  `[b]in/pytest -q` does not appear anywhere in a shell whose own command line spells it
  `[b]in/pytest -q` (the brackets break the substring match against themselves, while
  still matching the target process, whose argv has a plain `b`, not `[b]`).

**Positive control — a check that has never been shown to fail has not been tested (§13):**

```bash
# The old, wrong form: self-matches, never exits.
( until ! pgrep -f 'bin/pytest -q' >/dev/null; do sleep 1; done ) &
sleep 2; pgrep -af 'bin/pytest -q'   # shows the wait shell itself in the match list
# → confirms the old form can never observe "no longer running"

# The fixed form: does not self-match, exits when the target process ends.
( until ! pgrep -f '[b]in/pytest -q' >/dev/null; do sleep 1; done ) &
sleep 2; pgrep -af '[b]in/pytest -q'  # empty — the wait shell is absent from its own match
```

**Corrected 2026-08-30, after this section failed to prevent two further stalls.** It
originally scoped the rule to `pytest` and phrased it as "poll". Both were wrong:

- **The scope is any long-running command.** The third stall was a *benchmark*
  (`scripts/bench-score-batch.py`), not the suite. An executor reading a `pytest`-specific
  rule has no reason to apply it to a benchmark.
- **"Poll" is not the rule; "do not end your turn" is.** The third stall came from an agent
  that *did* poll — it wrote a poller, **backgrounded the poller**, and ended its turn. The
  wait loop must block the agent's **own turn**, in the foreground. A backgrounded waiter is
  the same bug wearing the waiter's clothes.
- **Delegating the wait is the same bug again.** The fifth stall came from an executor that
  handed the gate to a `gate-runner` subagent and ended its turn to await the result. **A
  nested agent's completion notification reaches the session that is still running, not an
  agent whose turn has ended.** Five occurrences on 2026-08-30 across four mechanisms — a
  backgrounded command, a background poller, a `Monitor` task, and a delegated subagent. The
  invariant is the turn, not the mechanism.

The dispatching lead's half: **say this in the dispatch**, and if a subagent reports it is
waiting on a background run, **resume it and tell it the result** — do not re-dispatch the
task, which throws away completed work. In all three cases on 2026-08-30 the work was
finished and correct; only the agent was unreachable.

### A pytest total is only honest against `--collect-only`

A pass count from a run that silently collected fewer tests than exist reads as clean —
the summary reports what ran, not what should have. A `conftest.py` import error, a
misnamed `test_*.py` file, or a path excluded from `testpaths` all shrink what gets
collected without failing the run itself.

```bash
uv run pytest --collect-only -q | tail -1   # 'N tests collected'
uv run pytest -q                            # reconcile N against what actually ran
```

Reconcile the two before citing a pass count in a closure record or an audit — a smaller
collected total than expected is itself the finding, not something a green run rules out.

### `req-coverage.py`'s percentage has four silent failure modes — two inflate it, two deflate it

The script counts a requirement as **specified** only where its id appears in bold
(`**FR-XXX-N**`) somewhere in `docs/specs/`, and **claimed** wherever any test carries
`@pytest.mark.req("FR-XXX-N")` — both are per-id presence checks, with no notion of degree
or cross-linkage between related ids (`scripts/req-coverage.py`, read in full to confirm
this before writing it here).

- **Bold-coupling** (inflates): a requirement defined without bold markup — a typo, or a
  citation outside the standard `| **FR-XXX-N** | ... |` table row — never enters the
  `specified` set. The denominator shrinks; the percentage rises for a requirement suite
  that did not actually get smaller.
- **Clause-conflation** (inflates): one `@pytest.mark.req(...)` marker marks an id **fully
  claimed**, regardless of how many distinct clauses that requirement actually bundles. A
  compound requirement with five behaviours and one test covering one of them reports as
  100% claimed for that id.
- **Shared-clause-attribution** (deflates): a clause shared across several requirement ids
  gets tagged against only one of them in practice. The untagged siblings show zero
  coverage even though the same test exercises their shared behaviour too.
- **One-marker-form** (deflates, FD-1725): `scripts/req-coverage.py:58` and
  `scripts/scope-audit.py:82` read only `@pytest.mark.req("X")`. A multi-argument
  `req("A", "B")` and a module-level `pytestmark = pytest.mark.req("X")` are invisible to both.
  Unlike the other three, this one is a defect, carried to P3-D. Also, the `test file(s)` column
  appends once per marker, so it counts markers, not files.

None of the first three are bugs — the script counts exactly what it says it counts. Read `N%
claimed` as a floor on attention, not a measure of test quality.

## The RFC-937 id instruments — `doc-id.py` and `doc-index.py`

> **Retired by ADR-2136.** The record families (plans, ledgers, rulings, closures, findings, rfcs), `docs/roadmap.md`, `docs/INDEX.md` and `docs/open-questions.md` are frozen and no longer audited, minted or regenerated. `doc-id.py migrate`/`widen`, the register linter, the owed-list generator, the ruling census and audit-docs checks 4, 15-20, 23, 25, 28, 29, 38 and 39 are removed; `doc-id.py next` and `check` remain, and `doc-index.py` is no longer run. Read any passage below that tells you to run a retired tool as history.

Five commands govern document ids and the generated index. `migrate` is the sixth and is
**not** here: it is a one-way instrument, its run is done, and re-running it re-migrates
already-migrated text — see *Migration run* below for the only form still permitted.

```bash
python3 scripts/doc-id.py next                    # the next free id integer
python3 scripts/doc-id.py check                   # duplicates, agreement, contiguity
python3 scripts/doc-id.py check --classify        # per-family file counts instead
python3 scripts/doc-id.py widen --to <WIDTH>      # re-pad every id filename
python3 scripts/doc-index.py                      # (re)generate docs/INDEX.md
python3 scripts/doc-index.py --check              # exit 1 if regeneration would change it
python3 scripts/doc-index.py --phase P<n>         # the RFC-937 §1.10 (c) phase report
python3 scripts/doc-index.py --show <ID>          # one record's fields, incl. `execution`
```

### `doc-id.py next` — the trap is the *ref*, not the output stream

**It allocates against `origin/main`, not against your branch.** `--ref` defaults to
`origin/main` (`python3 scripts/doc-id.py next --help`), so **every id sitting on an
unmerged branch is invisible to it**. Two planners drafting the same night are both told
the same integer and **neither is wrong** — the reconciliation is the lead's, before push.
This has already bitten by **five at once**, not by one: a close record plus the four `FD-`
findings its `relates:` named were all on one unmerged branch, so `next` under-allocated
across a contiguous block, and "the close record took N, so N+1 is mine" collided too.
Before taking `next`'s answer, check the branches in flight; `--ref` lets you ask a
different one.

**Run it at the head you branch from, then reconcile with the lead before push — and never
paste the integer anywhere.** An allocation number is a property of the tree it was run at,
not a fact about the command; written into a skill, a plan or a PR body it goes stale by
exactly the duplicated-constant mechanism of `RFC-756`. Record the command and the rule,
never a value.

**That allocation trap is the only trap `next` has.** In particular there is no
stream-capture trap to work around: the `doc-id.py next: N file(s) skipped …` line and the
integer go to different streams, so ordinary command substitution already captures the
integer alone and needs no "take the last line" treatment.

The skipped-count line prints **unconditionally, including zero** — by design, so "nothing
was skipped" is a printed, falsifiable claim rather than the absence of a line. A zero
there is the check reporting what it covered, not noise to suppress.

### `doc-id.py check` — and why `--classify` is not a quieter `check`

`check` verifies duplicate numbers, header-versus-filename agreement, and contiguity, and
exits non-zero on a violation. `--classify` **does not check anything**: its own help says
it prints a per-family file count *instead of* checking. A gate step that reaches for
`--classify` because the output is tidier has stopped gating.

Contiguity is the clause that surprises people: a gap in the allocation is a failure, so a
branch holding ids N…N+k makes `check` red on `main` until it merges — the same
unmerged-branch fact that makes `next` under-allocate, arriving through the other command.

### `doc-id.py widen --to <WIDTH>` — `--to` is required and it is a rewrite

`--to` has no default; `widen` without it exits on the argument parse. It re-pads every id
filename and every reference to it, so it is a corpus-wide rewrite, not a formatting pass:
run it on a clean tree, in its own commit, and regenerate `docs/INDEX.md` afterwards.

### `doc-index.py` — the generated file, and the only legitimate conflict resolution

`docs/INDEX.md` is **generated and never hand-edited**, the same rule `CLAUDE.md` §2 states
for `docs/contracts/`. `--check` exits 1 when regeneration would change the file on disk;
check 39 pins the same invariant inside `audit-docs.py`, and a CI step runs it too.

**When two branches both regenerate it, resolve by regenerating — never by hand-merging.**
A hand-merged generated file can satisfy a reviewer's eye and still differ from what its
source produces, which is precisely the state `--check` exists to make impossible.

`--root` defaults to `docs` and exists so the test suite can point the generator at
`tests/fixtures/docs-ids/…` instead of the live corpus.

### Migration run — `migrate --verify` only, and the sweep's exclusion is by construction

`migrate` itself is not re-run. `migrate --verify` is the surviving form, it spawns its own
disposable snapshot (never a real checkout), and its slot wrapper is the two-slot block
above.

**The venv is out of the sweep by construction, and no literal refusal guard exists — do
not add one.** `_enumerate_tree` (`scripts/doc-id.py:3854`) enumerates through
`git -C <root> ls-files -z --cached --others --exclude-standard`
(`_LS_FILES_ARGS`, `scripts/doc-id.py:3851`), so `--exclude-standard` applies the
checkout's own `.gitignore` and a gitignored path is never a candidate in the first place.
There is no `if ".venv" in path` anywhere in `scripts/doc-id.py` or
the since-deleted verify module; a reader who goes looking for the guard should stop looking rather
than write one, because a second, name-based exclusion would drift from `.gitignore` and
then disagree with it.

This replaced a working-tree walk, and the replacement was not theoretical: on 2026-09-17 a
`migrate --repo-root <checkout>` over a checkout carrying a synced `.venv/` rewrote
`certifi/cacert.pem`'s Buypass Class 2 Root CA base64 and two `hypothesis` URLs — and
because uv hardlinks site-packages from its cache, that one in-place write corrupted the CA
bundle of **40 venvs** on the box (inode 410131), surfacing hours later as
`ssl.SSLError: [X509] PEM lib` in an unrelated gate. `sweep_exclusion_reason` names paths
the *repository* excludes and cannot know what a given checkout's `.gitignore` excludes;
`git ls-files` can, which is the whole reason the enumeration is git's. Untracked files are
kept deliberately — `migrate`'s own new files (`docs/INDEX.md`, the split indexes,
`REDIRECTS.csv`) are untracked until committed. The walk survives only for a `root` that is
not inside a work tree at all.

## Closure audit — expected scope first, then evidence (the `scope-audit.py` part stays; the closure record is retired)

```bash
uv run python scripts/scope-audit.py PLAT --sections 3.1,3.2,3.3,3.7,3.8
uv run python scripts/scope-audit.py DATA --endpoints    # §5.1 table vs the contract
uv run python scripts/scope-audit.py DATA --catalogue VR # a spec's named-item catalogue
```

The three axes answer different questions and none substitutes for another —
[`close-workstream`](../close-workstream/SKILL.md) has the method and the incident behind each.

**RETIRED (ADR-2136): the owed-list generator is deleted; the findings register is frozen. Do not run it.** Kept for history:

```bash
# (deleted) owed-list generator: <work-id | phase | review>   # e.g. W11, 2, review
```

RFC-896 P5's owed-list generator (RL-912) — every open `docs/findings/register.md` row
owed by, or blocking, the named close, searched across both the Work item and Decision
columns so an owner named only in prose is still found. **On-demand, not gated**: it is not
part of `CLAUDE.md` §11's gate command list (same treatment as `scope-audit.py` above), and
it refuses to run against an uncommitted register rather than citing a dirty tree.
`close-workstream` §5b has the closure-record citation format.

## NFR measurement — and the contention factor that reads like a regression

`bench-data.py` knows `01`'s budgets; `bench-model.py` knows `02`'s. Run phases in separate
processes: glibc does not return freed arenas, so a peak-RSS reading taken after an earlier
phase is **that phase's**.

```bash
uv run python scripts/bench-model.py --only curve   # one phase at a time
```

**This machine is shared between concurrent agent sessions.** The same grouping proposal
measured **8.58 s at load 1.6 and 20.01 s at load 8.4** — a **2.3x contention factor that
reads exactly like a regression**. Both harnesses report `/proc/loadavg` and CPU seconds
beside wall-clock for that reason.

**Quote the load with every number, and re-take a headline figure in a quiet window before
recording it in a spec.**

## The demo entrance (FR-408)

```bash
uv run python scripts/demo.py                # then open http://localhost:5173/demo
uv run python scripts/demo.py --rows 60000   # a sample; the full seed is 678 013 rows
```

```bash
uv run python scripts/demo.py --no-compose   # the four infrastructure services are already up
```

`--no-compose` skips the `docker compose up` and refuses, naming the service, when postgres,
redis, minio or keycloak is not running. Use it from any worktree but tools-main: `name:
gi-pricing` makes a plain `docker compose up` act on the shared stack from any worktree, and
recreates keycloak onto that worktree's bind mount (SL-1968, FD-1661).

One command from a clean checkout to a browser: compose, migrations, freMTPL2 seeded
through the **real Job path**, the API and the frontend, with a development identity for the
seeded workspace. Ctrl-C stops everything it started.

It **refuses outside local/dev before starting anything** — the whole path hangs off
`dev_auth_enabled`, `False` by default and fatal at startup in a deployed environment.

The demo *guide* (FR-409) is derived, not written, so there is nothing to update — but
check that it still derives: `uv run pytest backend/tests/test_demo_guide.py`, which also
runs in the gate.

## Local infrastructure

```bash
docker compose -f deploy/docker-compose.yml up -d --wait
docker compose -f deploy/docker-compose.yml down
```

`deploy/README.md` has the credentials and ports. Compose brings up **postgres/redis/minio
only** — there is no app container, because a Dockerfile for it is deployment (WK-674) rather
than a dev loop.

## Migrations — the bare command does not work against the compose stack

```bash
GIP_MIGRATION_DATABASE_URL=postgresql+asyncpg://gipricing:gipricing@localhost:5432/gipricing \
    uv run alembic upgrade head
```

**Run it from the worktree root**, where `alembic.ini` is: `uv run --directory <worktree> alembic …`. `uv run --directory <worktree>/backend alembic …` fails with `No 'script_location' key found in configuration` (exec-seedproof, 2026-10-29, while proving the seed fixture's defect).

**Two DSNs (FD-1729).** `GIP_MIGRATION_DATABASE_URL` is the owner's and only Alembic (and
`scripts/provision-app-role.py`) reads it; `migrations/env.py` raises a `RuntimeError` naming it when
unset and never falls back. `GIP_DATABASE_URL` is the application's, default
`gip_app_login:gip_app_login@localhost:5432/gipricing`. Create the login role once per database
cluster: `GIP_MIGRATION_DATABASE_URL=… GIP_APP_DB_PASSWORD=… uv run python scripts/provision-app-role.py`
(`--allow-default-password` for a fresh local volume or CI only).

`CLAUDE.md` §11 claimed the bare `alembic upgrade head` worked until 2026-08-22. It did
not (then, `backend/src/app/config.py`'s `database_url` defaulted to `gip:gip@localhost:5432/gip`
while `deploy/docker-compose.yml` provisions `gipricing:gipricing@…/gipricing`, and Alembic
reads `Settings`, so it dies with
`InvalidPasswordError: password authentication failed for user "gip"`).

**Why it survived every green suite:** `backend/tests/conftest_db.py`'s `DEFAULT_TEST_DSN`
carries the compose credentials itself, so the tests never touch the default.
[`fastapi-service`](../fastapi-service/SKILL.md) carries the full post-mortem and the other
paths that route around it.

## Serving the API and the frontend by hand

```bash
GIP_DEV_AUTH_ENABLED=true uv run uvicorn app.main:create_app \
    --factory --reload --app-dir backend/src --port 8000
pnpm --dir frontend dev                      # proxies /api to localhost:8000
```

Without `GIP_DEV_AUTH_ENABLED`, a browser gets 401 on everything — see
[`vue-frontend`](../vue-frontend/SKILL.md).

## Worker and outbox relay

```bash
celery -A app.worker.entrypoint worker --queues compute,default,io,scoring
celery -A app.worker.entrypoint beat
```

The relay is what moves a committed job to the broker. **Without `beat` running, jobs stay
`queued` and nothing explains why.**

## Small targeted runs beside a held code gate — `scripts/run-small.sh` (`RL-1626`)

*(Amended 2026-10-14 by the maintainer (by delegation), on the entries "2026-10-14 10:45:59 BST" items 1 and 3 and "2026-10-14 11:34:58 BST" in `to-lead.md`: the script lives in the repository, and this section moved with it in the same commit.)*

`RL-1626` allows a seat to run **at most three named test files** while a **code** gate is held, under five
conditions: (a) under `nice -n 19 ionice -c3`; (b) through the small-test flock, one run at a time; (c) load1
below 6 at the start; (d) no database-schema migration; (e) never beside an ALONE or measurement window, and never
a full suite (a seat that needs one is a gate holder). **A change that needs `alembic upgrade` waits for a gate
gap**, and the database must already be migrated.

```bash
scripts/run-small.sh <worktree> <target> [<target> [<target>]]
# e.g. scripts/run-small.sh /abs/path/to/worktree backend/tests/test_x.py
#      scripts/run-small.sh /abs/path/to/worktree 'backend/tests/test_x.py::test_name[param]'
```

It runs `uv run --directory <worktree> pytest -q <files>` itself; the command is not an argument. That is what
lets "at most 3 named files" and "never a migration" be enforced by the script. A `<target>` is a test file or one
pytest node id (`file::test`, `file::test[param]`, `file::Class::test`), relative to the worktree or absolute; the
file part passes every check below. `-k` and every other option stay refused (71). **It exits with pytest's own exit
code, and a run that ran no test is an error:** pytest's exit 5 (nothing collected) and exit 4 (a node id not found)
come back non-zero with a `NO TEST RAN` line on stderr, never a green. Each refusal below ends the run before pytest and is
proven by `backend/tests/test_run_small_script.py`:

| Exit | Refusal |
|---|---|
| 64 | no worktree or no test file (usage), or the worktree is not a directory |
| 65 | the caller's shell exports `GIP_GATE_SLOT`. No seat shell does; only a wrapper that holds a slot |
| 66 | load1 (first field of `/proc/loadavg`) is not below 6. **Refused, not waited on**: retry later |
| 67 | any argument names `alembic` (case-insensitive) |
| 68 | more than 3 targets |
| 71 | the file part of an argument is not an existing `.py` file: a directory, a pytest option (`-k` included) or a typo |
| 72 | a test file resolves (after `realpath`, so a symlink counts) outside `<worktree>` |
| 73 | a `.py` file is not named `test_*.py` or `*_test.py` (pytest's default `python_files`; `conftest.py` and helpers are refused) |
| 75 | the small-test flock stayed held for the whole wait (`flock -E 75`, clear of pytest's 0-5) |

Otherwise it takes `/tmp/slots/small-test` with `flock -w 7200 -E 75 <file> <command>` (never `flock --`, which exits 69
here; an ALONE window holds that slot, so a compliant run waits until the window ends) and runs the command as
`env GIP_GATE_SLOT=/tmp/slots/small-test nice -n 19 ionice -c3 uv run …`. Setting `GIP_GATE_SLOT` inside the flock is
what stops the root conftest from also taking gate-1, so a small test is not stalled behind a whole code gate.
The slot path, the load source and the wait are constants in the script: **no environment variable changes them**
(a hook a seat could set would bypass the load refusal and the one-at-a-time flock). The script's own test runs a
`sed`-patched copy.

**A run under `backend/tests` also triggers the per-worktree database teardown**, whatever the file tests: the
session-scoped autouse fixture `_empty_the_database_after_the_session` (`backend/tests/conftest_db.py:408`, the
`empty_the_database()` call and its warning at `:432-441`) empties the test database at the end of the session.
The database must therefore already be migrated and created for the worktree; if it is not, the run still exits with
pytest's code and only prints a "could not empty the test database" warning.

## A held blob — what the collector's `BLOB_GC_UNNAMED_BLOB` names, and the checks before any release

A collection run that ends with `BLOB_GC_UNNAMED_BLOB` (the Job fails with it; the detail lists digests and nothing
else) has collected everything else it could. Each digest it lists is a blob created before the cutoff with a count above
zero that no place in `BLOB_OWNERS` names (FR-420). The function never collects it, and every later run ends with the
code until a place names it or its count is lowered. **The default is to leave it held.** The count is not evidence that
nothing needs the blob: the application role can write `blobs.ref_count` (migration `b7e4c2a91d36`, the `blobs` entry of
its grants; FR-420's 2026-11-22 clause), and a place that no query can read can name a blob from inside another blob.

**Never release these two kinds by hand**, whatever the checks print: a rate-table cell-diff chunk (named from inside the
manifest blob's `chunks`) and a score batch's output blob (named from inside the summary blob's `output_blob_sha256`).
Both are named only by a `blob_edges` row the writer records, and a body that names a blob is not readable from SQL. They
are told apart by the media type the code stores them under: a cell-diff chunk is `application/x-ndjson`
(`backend/src/app/platform/rate_tables.py:853`, in `build_cells_artifact`) and a score batch's output is
`application/x-parquet` (`backend/src/app/worker/scoring_handlers.py:282`, in `_score_one_ref._store_output`). Check 6
below reads the blob's media type: a row means stop, the blob stays held. (A benchmark script,
`scripts/bench-score-batch.py:159`, stores an input blob under `application/x-parquet` too; it is stopped for as well, because
the media type cannot tell it from an output.) If the digest might be one of them, or that cannot be told, stop: it stays held.

**Release is a sequence, in this order: (A) stop every worker and check none runs (below), (B) run the six checks, (C) a
person decides, (D) release, (E) start the workers and the scheduler again.** A job that runs while the checks run can write a place that
names the blob after a check read it: a `rate_table.diff_cells` job in flight can take a reference to a chunk, or a score
batch can record an edge, between a check and the release. The checks are read-only and are run as the owner role, after
step (A). **Each has its own expected result, and release goes ahead only if every one is met**: check 1 prints one row
per place and every `n` is 0; checks 2, 3, 4 and 6 print no row; check 5 prints exactly one row (the blob's own: its
`ref_count` above 0 and its `created_at` older than the collector's cutoff). Set `D` to the held digest first.

```bash
D=<held digest, 64 lowercase hex digits>
# 1. The places: every place in BLOB_OWNERS (the owner columns and JSON paths, the edges, the pins, the Job results,
#    the upload rows), one count per place. Every count must be 0.
uv run python -c 'import re,sys
from app.platform.blobs import BLOB_OWNERS
assert re.fullmatch("[0-9a-f]{64}", sys.argv[1])
print(" UNION ALL ".join("SELECT %r AS place, count(*) AS n FROM (%s) AS x WHERE sha256 = :\x27d\x27" % (o.name, o.digests) for o in BLOB_OWNERS) + ";")' "$D" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
# 2. The edges that name it, and the edges it names (a blob that is a manifest or a summary is not released by hand).
echo "SELECT parent_digest, child_digest FROM blob_edges WHERE child_digest = :'d' OR parent_digest = :'d';" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
# 3. A Job whose parameters or result mention it.
echo "SELECT id, kind, status FROM jobs WHERE parameters::text LIKE '%' || :'d' || '%' OR result::text LIKE '%' || :'d' || '%';" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
# 4. An audit event that mentions it, other than the collector's own: the collector's report (held digests, deleted
#    digests) names the blob in every run that held it, so its two actions, as `blobs.py` names them, are excluded.
echo "SELECT id, action FROM audit_events WHERE action NOT IN ('blob.garbage_collected', 'blob.garbage_collection_previewed') AND (before::text LIKE '%' || :'d' || '%' OR after::text LIKE '%' || :'d' || '%');" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
# 5. The blob's own row (it must be exactly one row): its size, count and age, for the person who decides.
echo "SELECT sha256, media_type, bytes, ref_count, created_at FROM blobs WHERE sha256 = :'d';" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
# 6. Is it one of the two never-release kinds? Prints no row if its media type is neither; a row means STOP.
#    The media type is the one recorded at the FIRST store of those bytes (a later `put` of the same bytes keeps it).
echo "SELECT sha256, media_type FROM blobs WHERE sha256 = :'d' AND media_type IN ('application/x-ndjson', 'application/x-parquet');" \
  | docker exec -i gi-pricing-postgres-1 psql -U gipricing -d gipricing -v d="$D"
```

**Step (A): stop every worker and the scheduler, and check that none is running.** The same step is taken before the migration that
installs the collector's function runs, for a worker of the old release writes places without the rules this release adds,
and the migration's pin population reads the state it finds. Every `worker-*` service of `deploy/docker-compose.yml` is
stopped (`worker-compute`, `worker-scoring`, `worker-io`, `worker-default`): the services are those the file defines, and
each runs the queue it names, which together are the queues of the job-to-queue map in
`backend/src/app/platform/jobs.py` (a rate-table cell-diff job runs on `compute`, a score batch on `scoring`, a blob
promotion and the collector on `io`, a rating compile on `default`). A service added to the file is added here. **The scheduler (`scheduler`, `celery … beat`) is stopped too.**
Its one schedule entry, `relay-outbox` (`backend/src/app/worker/entrypoint.py:60-66`), only SENDS the relay task every
second; a worker runs that task, on the `default` queue (`backend/src/app/worker/tasks.py:332-343`), and the task publishes
the committed Jobs. With the workers stopped nothing is relayed or run, and the scheduler is stopped all the same: it is the
only sender of the relay task, so no celery process of the app is left running (the `pgrep` line below can then print
nothing), and nothing is sent to a worker that is being replaced. A Job submitted while it is stopped stays `queued` in the
outbox and is relayed after step (E).

```bash
docker compose -f deploy/docker-compose.yml stop scheduler worker-compute worker-scoring worker-io worker-default
docker compose -f deploy/docker-compose.yml ps --status running scheduler worker-compute worker-scoring worker-io worker-default
```

The second command must print no service row. It sees only compose services: a worker or scheduler run outside compose, on the host
or in another container, is not in its list. Check for one by process, `pgrep -af "celery.*app.worker.entrypoint"`, which
matches every celery process of the app (workers and beat) and, with all five stopped, must print no line (and the same on
every host that runs one). A worker stops by Celery's warm shutdown (the compose file's comment at line
149) with a stop grace period of 20 s (`stop_grace_period`, `deploy/docker-compose.yml:172`, the workers' anchor): a job
that does not finish in that time is killed with its worker, and what its units of work already committed stays committed.
Without this step a `rate_table.diff` or `rate_table.diff_cells` job in flight could hold a reference to a blob the checks found
unnamed, and write its naming row after them.

Step (D): only after every check above meets its expected result, and a person has decided, release by lowering the count, as the owner role (the
compose stack's owner role and database are `gipricing`; against another database use its own), once for each digest:

```bash
docker exec gi-pricing-postgres-1 psql -U gipricing -d gipricing -c "UPDATE blobs SET ref_count = 0 WHERE sha256 = '$D' AND ref_count > 0"
```

The next run finds the row at count 0 and collects it if no place names it by then; a place that names it keeps it,
whatever the count holds. The command lowers one count and touches no other column. It is an operator's act outside
the audit trail: it writes no audit event. An audited release is a later Work.

Step (E): start the five services again, and read `ps --status running` for them. Two cases, and the step says which
applies:

- **A release only** (no new image, no migration since step (A)): the stopped containers are the ones to start,
  `docker compose -f deploy/docker-compose.yml start scheduler worker-compute worker-scoring worker-io worker-default`.
- **After the migration that installs the collector's function** (the same step (A) was taken before it): `start` would
  restart the OLD containers, whose workers write places without the rules this release adds. Start the new release's
  services instead, with `GIP_BUILD` set to the new build (`image: gi-pricing-app:${GIP_BUILD:-unset}`), so compose
  recreates them from the new image: `docker compose -f deploy/docker-compose.yml up -d --no-deps scheduler
  worker-compute worker-scoring worker-io worker-default`. Then `ps --status running` must list the five, and none is a
  container of the old image.

Not verified by a run: the six checks and the worker steps were not run against a database; the release command's text
is the one a throwaway database copy was given in an earlier window.

## A demo STOP is a branch in the command, never a line you read afterwards

A timed stage (the demo, a benchmark) is a measurement, so nothing runs beside it. Put the guard first in every
command that runs a script or test:

```bash
pgrep -af "[d]emo.py|[v]itest" && { echo STOP; exit 75; };
```

The bracket stops `pgrep` matching its own shell. Printing the `pgrep` output and reading it afterwards failed
twice on the night of 2026-11-07, for a lead and for a seat, so the check must end the command. A brief that
holds the rule does not reach a seat that never read it: the spawn prompt carries the line too. Before a gate
launches, the lead quiesces seats' runs in its path or gives each seat its start time. `exit 75` here means a
demo is live; in the slot probes above it means a slot is held. (`docs/process/process-backlog.md`, rows of
2026-11-03 19:26, 2026-11-07 22:13 and 22:33, and 2026-11-08 01:11 GMT.)

## A DB window, and `run-heavy`

**A DB window is single-tenant on the shared server.** A brief that grants a second seat any `createdb` or other
DB write inside another seat's window is a defect in the brief. The window's first and last commands are the
template-guard reads; a seat that skips the START guard has not opened the window, so stop at the first missing
quote. No backend test is DB-free in practice: `backend/tests/conftest_db.py`'s session-autouse teardown
TRUNCATEs, so a backend run outside its window sets `GIP_TEST_DATABASE_URL` and `GIP_TEST_APP_DATABASE_URL` first.
(`process-backlog.md`, rows of 2026-10-29 18:57, 2026-11-03 19:26 and 2026-11-04 10:12 GMT.)

**`run-heavy.sh` is outside the repository**, at `~/gi-pricing-plan.local/handover/run-heavy.sh`; its header is the
usage. Only `scripts/run-small.sh` is under `scripts/`. A refusal is a stop, not a bypass: the seat reports and waits.
`--light` is for `scripts/audit-docs.py` or `scripts/doc-index.py` only (rc 78 otherwise), so a brief's tool route must
be one the tool allows, checked before seating.

## Expensive-run checklist — pytest, gate, frontend as one pattern

**Expensive runs (full suite, full gate, full frontend build) cost 4.5+ cores and 13+ 
minutes each.** Three traps found in W37-6 (to-lead.md entries 10:55, 11:02:41, 11:48):

1. **Tool-call timeout kills pytest mid-run with no summary.** A full `uv run pytest -q` 
   invoked inside a Bash tool call dies silently when the tool timeout (10 min) arrives. The 
   suite's collected-test count drifts as tests are added — read it fresh with `uv run 
   pytest --collect-only -q | tail -1` rather than pasting a figure here — and routinely 
   runs 11+ minutes, so the timeout cuts it off mid-execution, mid-worker-pool, leaving no 
   `N passed / M failed` summary. Never invoke the full suite directly from a Bash tool call. 
   Use the `flock` gate wrapper (foreground blocking, returns when done) or background it 
   with `run_in_background` for a notification when it finishes.

2. **Gate script's frontend block runs from wrong cwd.** The frontend `pnpm` commands 
   (`pnpm install --frozen-lockfile`, `generate:api`, `lint`, `type-check`, `test`, 
   `build`) must run with `--dir frontend` or from inside `frontend/`. A gate block that 
   sourced the gate script from the root's cwd, then tried to run `pnpm …` directly (without 
   `--dir`), silently did nothing — no build, no error, exit 0. Measured W37-6 11:02:41 BST: 
   git workflow changed to run from root only, `pnpm --dir frontend` is the only form now.

3. **`mktemp -d` result dirs measured with identical inodes under concurrency.** When three 
   gate slots ran simultaneously, `ls -i` on two slots' `mktemp -d` results showed the same 
   inode — two processes sharing one working directory and truncating each other's output. 
   The symptom is measured; the cause is not established (`mktemp -d`'s own contract is an 
   atomic, exclusive create, so a same-second collision on the random suffix is not a 
   mechanism this note can stand behind — do not repeat it as an explanation). The rule 
   holds regardless of cause: use `mktemp -d` once per gate slot, reuse the same dir inside 
   the body, and delete it explicitly at the end (do not rely on auto-cleanup); or use 
   `$TMPDIR` with a slot-specific prefix if the infrastructure already provides it 
   (`$GIP_GATE_SLOT` for this project — its value is the flock path, convert 
   `/tmp/slots/gate-N` to `GIP_GATE_TMPDIR=/tmp/gate-$N`).

Each trap is measured, not presumed: (1) confirmed by running a gate with the timeout 
diagnostic enabled mid-pytest; (2) by git-logging when the build output vanished; (3) by 
two concurrent slots' mktemp calls returning the same dir (verified with `ls -i` on 
identical inodes).

## Two code-gate slots, and what each must own

Rulings: the maintainer (by delegation), `to-lead.md` 2026-10-17 16:12 BST (the adoption, relayed in `from-lead-2026-10-09.md` at "16:13:41 BST: PAIR TRIAL ADOPTED"), 17:58:43 BST and 18:03:09 BST.

**Slots.** `/tmp/slots/gate-1` and `/tmp/slots/gate-1b` are the two code-gate slots; a gate runs only on one it holds. Each gate has its own slot, its own database and its own demo database, and the demo runs under `/tmp/slots/demo` (the demo-stage lock). Conditions, each a ruling and not a preference:

- **A measurement gate runs ALONE** (no other gate, docs check or DB window).
- **Memory:** start a gate only with MemAvailable of 8 GB or more; below 4 GB the newest gate is parked as NOT RUN.
- **Beside two held gates:** at most one gate-2 docs check and at most one DB window (small-test slot, load1 below 8).
- **A failure seen only in a paired run re-runs solo before it counts.** Passes stand (cross-gate interference loses or steals jobs; it does not fake a pass).
- **SL-1258 always runs SOLO** (it changes the compose stack by design). After it merges, the compose reference moves with main.

**Per-slot isolation (why: the 2026-10-17 17:58 BST verdict was SHARED).** Until then every gate's pytest and demo used Redis db 0 and the queues `default`/`compute` (`config.py` `redis_url` default; `celery_app.py`; the demo worker runs `--queues default,compute`), and an SL-1543 demo job went missing while another gate's pytest ran. The gate template now sets, per slot:

| What | gate-1 | gate-1b |
|---|---|---|
| `GIP_REDIS_URL` for pytest | db 1 | db 2 |
| `GIP_REDIS_URL` for the demo | db 3 | db 4 |
| `GIP_TEST_BUCKET` | `gip-test-blobs-gate-1` | `gip-test-blobs-gate-1b` |
| demo `GIP_BLOB_BUCKET` | `gip-blobs-demo-gate-1` | `gip-blobs-demo-gate-1b` |

An unknown slot exits 3. The demo db is `FLUSHDB`'d at demo start and again after its stop; both buckets are force-removed at START and END. The isolation line in the gate log prints the **effective** values, as the app resolves them (`Settings().redis_url`, masked), inside the gate's env and the demo worker's env, because a variable nobody reads would pass by luck (`config.py` reads `GIP_` through `env_prefix`, and an environment variable beats the `.env` file).

**Pairing resumes only on a paired run that meets all of (a)–(e):** (a) no `default`/`compute` keys in db 0 throughout (the pair-sampler); (b) zero "job not found" in both demo logs and both worker logs; (c) both demos reach their designed stop; (d) the effective-URL line above; (e) before any paired START the lead checks that both branches' `deploy/docker-compose.yml` and the files it bind-mounts (`deploy/keycloak-local`) are byte-identical to `origin/main`, and logs it; if either differs, that gate runs SOLO. The frontend half and library caches are uncovered (low risk).

**`LOKY_MAX_CPU_COUNT=2` in every gate script** (`export` after `GIP_GATE_SLOT`): the maintainer's load alert of 2026-10-17 17:35 BST (`from-lead-2026-10-09.md`, "17:36:03 BST — load alert 17:35", item 2). It caps joblib/loky workers per gate (the load alert's remedy); it discharges the WK-1178 LOKY item. Running scripts are not edited (bash reads a script incrementally).

**Cap the vitest workers in the gate's frontend test step** (the maintainer, 21:11 BST 2026-10-17, load alert): run `pnpm --dir frontend test --maxWorkers=2` (vitest ^4.1.11 supports `--maxWorkers`; do not rely on environment variables for it), beside `LOKY_MAX_CPU_COUNT=2` for the Python half. **Frontend red on FR-1530 only:** a flake in main (FD-1800, WK-1178); re-run ONCE, record both run ids in the PR; a second failure = STOP.

**Two runs of one tree never agree on hashes — do not diff them without the noise floor.** Measured by the SL-1543 hash diff (`from-lead-2026-10-09.md`, "17:16:54 BST", ruled 17:17:40 BST): uuid7 ids embedded in model specs make `spec_hash` and the bundle hash differ between two seeds of the same tree; model specs differ at 1e-7 to 1e-6 (fit float jitter); covariance and diagnostic blobs carry a random 6-hex slug suffix. Compare A against B **and** B against a second run of B: only rows that differ in A≠B and not in B≠C are signal. The deterministic rows (rate tables and versions, goldens, factors, bandings, datasets, peril structures, validation rules) matched run to run.

## Fail-closed wrapper pattern

A wrapper prints its own `<NAME>_EXIT=<n>` line; an empty inner exit or `collected != ran`
is a named non-zero exit (91/92), never 0; strip ANSI before grepping pytest output.

Verified: 2026-09-17

## Shared-inode diagnosis — a PEM/TLS failure that is not a code change

When a test fails on a certificate/PEM/TLS or "corrupted vendored file" error on a box
where the tree did not change:

1. `stat -c '%i %h %y' <file>` — links > 1 and a recent mtime mean a uv-cache inode
   shared by every venv.
2. Diff against `uv pip install --no-cache --no-deps <pkg>==<ver>` into a throwaway venv.
3. Find the writer by the run's own log (`wrote <path>` lines) or the session
   transcripts' `tool_use` Bash commands around the mtime — never by a directory's birth
   time.
4. Restore IN PLACE (`cp` over the same path so every link heals), recording sha256
   before/after/pristine.

Verified: 2026-09-17

## Verified

2026-11-14 (base tree of main `416ab152`; the paragraph on `GIP_REDIS_URL` and the exit-code-4 refusal, read against `backend/tests/conftest.py` `pytest_configure` in the same commit).

2026-11-08 (tree `c4ae584a`) — The fourth `req-coverage` failure mode (review P12, FD-1725), the demo STOP (skills-gap A3) and the DB-window and `run-heavy` section (A7) added; each read against its cited process rows, the two script lines and `run-heavy.sh`'s header. The rest of this file was not re-read.

2026-10-17, against main `cf509df89dbebff329bb6b319bcc9bcd2a2c2352`. **The template-DB paragraph was added** (the maintainer's ruling, relayed by the lead): `gipricing` is migrations-only, rebuilt after a migration, never seeded. The rebuild at `d4e81b7a2c95` is the lead's report; this author did not query the database.

2026-10-14, against main `ba68a6daf3cfb7634258915a6e542bc658ae3f62`. **The one-flock-across-both-halves line was added.** The `RL-1626` small-run section moves to `scripts/run-small.sh`'s own commit (the maintainer's (by delegation) entry "2026-10-14 11:34:58 BST").

2026-09-29, against main `633c6f34b7e841e09c7f108cd4696658c524fcfc`. **The gate and verify
blocks now exit with the gate's own status.** The old tail (`[ "$got" = "0" ] && flock -w 7200
…`) exited 1 on every pass that ran in a slot. Proved at shell level with trivial bodies on
private slot files (`/tmp/slots/test-gaterc-*`, never the real slots), each rc quoted for the
old text and the new text, both blocks:
`true` 1 → 0; `false` 1 → 1; `exit 7` 1 → 7; all slots busy then released (body `true` or
`exit 5`) 0 and 5, unchanged; all slots busy and `-w 1` expiring 1 → 98. Sourcing the block
into a shell leaves that shell alive.

2026-09-28, against main `f91af639`. **The per-worktree database name is now
`gipricing_<leaf>_<hash of the full path>`** (FD-1196, WK-1178), replacing the leaf-only name;
the collision remedies were removed as no longer needed. Checked by running
`_worktree_database_name()` in this checkout and computing the shell `WT` for the same
`pwd -P`: both gave the same 8-hex suffix.

2026-09-28, against main `ed123cb0fcf91e44872963bf8a8bad32b87c99bc`. **The per-worktree
database name's leaf-name collision was added**, with its two remedies, next to the
per-worktree database block. executor-s1 found it: every job-dir checkout named
`…/<member>/tree` derives `gipricing_tree`. The derivation was read from
`backend/tests/conftest_db.py:48-55`, and the override order from `test_database_url()`
(`:132-133`), at that tree. The collision was reproduced there by running the function's
own source in two throwaway worktrees, `…/r1/tree` and `…/r2/tree`. Both printed
`gipricing_tree`; the output is quoted in the section. `test_conftest_db.py:48-50` was
read to confirm that the test asserts only the derivation.

2026-09-28, against main `8a8cded3b92bcbea2b4c7e221daecc3fbfb96981`. **The `pnpm add`
`allowBuilds` trap was added.** Spike F2 hit it while adding `@vue-flow/core` for WK-675.
It was then reproduced on a fresh detached worktree at `df8e5811`, with pnpm 11.21.0,
before this entry was written.

1. `pnpm install --frozen-lockfile` → rc 0.
2. `pnpm add @vue-flow/core@1.48.2` → rc 1 with `ERR_PNPM_IGNORED_BUILDS`, and the
   placeholder was written.
3. `pnpm generate:api` → rc 1 with the three quoted lines.
4. `pnpm install --frozen-lockfile` → rc 1.
5. With `vue-demi: false`, both `generate:api` and `install --frozen-lockfile` → rc 0.

The 143 phantom errors were counted with `vue-tsc --build --force 2>&1 | grep -c error` in
the spike's scratch tree. The `vue-demi` claim was read from the installed package: the
`postinstall` script and `lib/index.mjs`. The first time, in the spike's own scratch
tree, `generate:api`'s pre-check passed once the placeholder was restored over an install
that had already succeeded. That is why the fresh tree is the reproduction of record.

2026-09-19 — **the RFC-937 id instruments section added**: `doc-id.py next/check/widen` and
`doc-index.py`/`--check`/`--phase`/`--show`, each with its trap, plus the
exclusion-by-construction paragraph at the `migrate --verify` entry. W37-7 Task 2,
`PL-1070`; the R13-3 half is `CR-1064:541`.

Behaviour was read from each command's own `--help` and from the source at `7d5d6e0`, not
recalled. Two things measured rather than assumed, both of which changed what was written:

- **`next`'s trap is the ref, not the output stream.** `--ref` defaults to `origin/main`
  (`python3 scripts/doc-id.py next --help`), so ids on unmerged branches are invisible to
  it. The plan directed a *stream-capture* trap be written instead — that `ID=$(python3
  scripts/doc-id.py next)` "captures both lines, not the number", remedied by "take the
  last line". That is false: `_report_skipped()` writes the diagnostic with
  `file=sys.stderr` (`scripts/doc-id.py:10253-10268`) and `_cmd_next()` writes the integer
  with a bare `print(result.number)` (`:10278`), so command substitution already captures
  the integer alone. The plan carries the planner's dated correction; this skill teaches
  the one real trap and **no allocation integer**, a pasted value being `RFC-756` by
  construction.
- **The venv exclusion is by construction and has no refusal guard.** `_enumerate_tree`
  (`:3854`) enumerates through `git ls-files -z --cached --others --exclude-standard`
  (`_LS_FILES_ARGS`, `:3851`), so `.gitignore` applies before anything is a candidate.
  Predicate `grep -n '\.venv' scripts/doc-id.py scripts/_docverify.py` (script retired 2026-11-13; kept as the command that was run) at `7d5d6e0` → **4
  lines, all prose in a comment or docstring** (`scripts/doc-id.py:544`, `:3826`, `:5011`,
  `:5028`), no conditional anywhere.

2026-09-17 (three traps, expensive-run section) — W37-6, executor-h's gate runs at 
10:55 BST (full suite timeout), 11:02:41 BST (frontend cwd wrong), 11:48 BST (mktemp 
collision). All three traps measured directly before writing. Evidence: to-lead.md 
entries, one gate log showing a tests-collected line but no final summary (timeout), one 
build log showing no actual build (wrong cwd), one tmpdir ls -i showing identical inodes 
(collision). This section drafted by executor-h; verified by deputy as measured. Reference: 
to-lead.md entries 10:55:17, 11:02:41, 11:48:50, 14:33:28 (maintainer instruction).

Verified: 2026-10-29 against the gated head 67284ea12daab613b67353e3eb8b728a35ca5023 of draft/sl-8275 (a committed tree: the demo `--no-compose` paragraph was in the full gate's tree, whose END is 21:02:28Z, rc_infra 0 and demo 0; the earlier line read "the tree of sl-8275 at 90ef474d plus its uncommitted edits"); previously 2026-10-29 against the tree 45ac1d6730e0a8c34d0dd99e22447a19f4cfefd0 (docs/tue27-lanec-2026-10-27 at c427e92e, before this commit; new paragraph in the Migrations section: alembic runs from the worktree root, from exec-seedproof's report, not re-run here); previously 2026-10-18 against main 8ac6290b (the tree of merge 96260086 on docs-d21-2026-10-17) (new line in the two-code-gate-slots section: vitest `--maxWorkers=2` and the FR-1530 re-run-once rule, both from the rulings it cites, not re-run here); previously 2026-10-17 against main 9469721d (the tree of merge 40bb4694 on docs-d20-2026-10-17) (new section: two code-gate slots, per-slot isolation, LOKY_MAX_CPU_COUNT, run-to-run hash noise; the rulings are cited in it, not re-run here); previously 2026-10-14 against main 8eaf6d5f (new section: scripts/run-small.sh, RL-1626; its test passes at this tree); previously 2026-10-10 against the PL 9617 slice branch (based on main fe0b0627; gate wrapper and bare-pytest lock take gate-1 only, RL-1445); previously 2026-10-10 against main db0642c4 (new paragraph: the gate-2 standing rule, one docs check beside one code gate); previously 2026-10-08 against main d85cf854 (new rule: no background process inside a held slot, `fuser` check); previously 2026-10-06 against main a9ef6777 (new section: a slot probe that gates a check); previously 2026-09-29 against main 4819ec88 (gate slot budget 3 → 2 for the 8-vCPU box, WK-1178; the wrapper loop and `conftest.py` `_SLOT_COUNT` re-read together)
Prior: 2026-09-17 against main 71f5a2208c7a92bad486ae128775a4a42c7ebc63

2026-09-06 — the gate body's seven stages now run in parallel inside one slot, each
capturing its own exit code, ending in a per-stage table and a `GATE:` verdict line. Three
defects in the block it replaced were found while doing it, and all three are fixed above:
(1) `createdb` was documented in its host form, and there is no PostgreSQL client on this
box at all — `which psql createdb` finds neither and `/usr/lib/postgresql/*/bin/createdb`
does not exist, so the documented command failed with `command not found`; the server is
the `gi-pricing-postgres-1` container and `createdb` ships inside it. (2)
`generate-contracts.py` was invoked without `--check`, so the local gate *regenerated* the
contracts rather than detecting drift — it could never fail the way CI's `--check` fails,
and it wrote into `docs/contracts/` from a command labelled as a check.
(3) `.claude/agents/gate-runner.md` carried a second copy of the command list which had
already drifted from this one in two ways (no thread caps, no per-worktree database); it
now points here instead of restating.

Wall time, measured on this box the same day — see the parallel-versus-serial note above
for the numbers and, more importantly, for what a single paired measurement under varying
multi-agent load can and cannot establish. The `-E 99` fix below is preserved unchanged:
the parallelism is inside the slot, and there is still exactly one `flock`.

2026-09-06 — both slot wrappers (gate, three slots; `migrate --verify`, two slots) corrected
from `flock -n ... && { got=1; break; }` to `flock -n -E 99 ...` with the busy code checked
via `$rc -ne 99`. `flock -n`'s exit code on a lock actually acquired is the wrapped command's
own exit code, and `flock`'s own busy-lock code is also 1 by default — indistinguishable
from an ordinary command failure under `&&`, so every busy-slot guess that happened to be a
failing command instead re-ran the whole body on the next slot and again in the blocking
fallback. `migrate --verify`'s normal successful pass exits 1 and a moved set exits 3, so
every run triplicated under the old loop; the gate wrapper triplicated (quadruplicated,
counting the fallback) only when the gate failed. Correctness was never affected — all
passes agreed byte-for-byte — only elapsed-time figures (~3x inflated) and `/tmp` scratch
usage (up to three `/tmp/doc-id-verify-*` trees per run, tmpfs so it costs RAM invisible to
`df /`). Found when one run's log carried the identical report three times over against
three separate scratch trees, independently reproduced by three separate agents. Verified
directly: `flock -n <lock> -c 'exit 3'` returns 3; `flock -n <lock> -c 'exit 1'` also returns
1 (the old, ambiguous shape); with `-E 99` a busy lock returns 99, distinguishable from any
exit code the wrapped body itself can produce.

2026-09-04 (fourth entry, same day) — the wait-loop section's `pgrep -f 'bin/pytest -q'`
example rewritten after it stalled fifteen shells across six agents (executor-30-2 ×7,
verify105 ×3, triage-other ×2, triage-docs, rowe2, alloc), each running `until ! pgrep -f
'<pattern>'` — a pattern that is always a literal substring of the wait shell's own
argv, however specific it is made, so the loop never observes its own target's exit.
Replaced with: the foreground `flock` wrapper as the primary form (no loop, since it
already blocks and returns); `while kill -0 "$pid"` where a PID is available; a bracketed
pattern (`pgrep -f '[b]in/pytest -q'`) where only a pattern is available. **Proved on
deliberately broken input, not merely reasoned through**: `pgrep -af 'gipselfmatchtarget'`
(unbracketed) matched its own invocation's argv; `pgrep -af '[g]ipselfmatchtarget'`
(bracketed) did not — same binary, same shell, the only variable was the bracket. Confirms
the section's own positive control is real, not aspirational. `.claude/roles/executor.md`
corrected the same way in the same session (finding against the file, `CLAUDE.md` §15) —
that file cited this section as the pattern to follow, so both had to move together.

2026-09-04 (third entry, same day) — per-worktree test database added to the gate block,
per the deputy's ruling (relayed via `to-lead.md`), fixing the shared-DB truncation-race
`python-test`'s "mutually destructive" section documents. Confirmed directly before
writing it: `SELECT rolsuper, rolcreatedb FROM pg_roles WHERE rolname='gipricing'` via
`asyncpg` returned `(True, True)` — the role is superuser with `rolcreatedb`, so
`createdb -T gipricing gipricing_<leaf>_<hash>` costs nothing; only the one shared `gipricing`
database existed before this change. The DB-exclusive-lock fallback (for a branch whose
migrations cannot run against a fresh copy) is written but not exercised — no branch has
needed it yet. Two-worktrees-in-parallel proof delegated to a one-shot agent (see its
report) rather than run inline, since it needs two genuinely concurrent ~13-minute suites.

2026-09-04 (second entry, same day) — the first version of this section described the
thread-cap/slot mechanism in prose, relayed to executors as instructions rather than a
literal script; none of them actually ran it — `ps -o ppid=` on every real `pytest` binary
still showed `uv run pytest -q` directly, `/tmp/slots/` had no files, load reached 82 on 16
cores. Rewritten as a literal, copy-verbatim script with an externally-checked compliance
predicate (`ps -o ppid=` must show `flock`), because prose was not sufficient to make this
happen even once it had already been agreed.

2026-09-04 — thread-cap env line and the `/tmp/slots` concurrency budget added to the gate
section, W37-6, per the deputy's ruling (relayed via `to-lead.md`). Measured directly on
this machine before writing it: a single uncapped `pytest` gate process carried 152 threads
(`ps -o nlwp`) — 98 the suite's own Python pools, 16 `tokio-rt-worker` + 16
`async-executor-` (Polars/DuckDB, sized to `nproc`) plus jemalloc/Polars threads — and
`/proc/<pid>/environ` had no `OMP_*`/`POLARS_MAX_THREADS`/`RAYON_NUM_THREADS`/
`TOKIO_WORKER_THREADS` set, at 400–470% CPU. A prior instruction in the same incident to
kill "duplicate" `pytest` sessions was itself found to be a self-match on `pgrep -f pytest`
matching its own `until … pgrep -f pytest … sleep` wait-loop wrappers (a bare grep counts
its own probe) — corrected before acting; the real count was one `pytest` binary per
worktree throughout, confirmed with `ps -eo pid,args | grep '[/]\.venv/bin/pytest'` (the
real binary path, never a bare string match).

2026-08-31 — the owed-list generator added to the closure-audit section, RFC-896 P5 (RL-912).
Deliberately not added to `CLAUDE.md` §11's gate command list: it is on-demand, the same
treatment `scope-audit.py` already has here.

2026-08-30 (third entry, the reused-`session` note immediately above) — `225c0dd`'s own
message claimed the extension's 8 surfaced errors fixed, `examples/fremtpl2/seed.py`
included. Re-running `uv run mypy` fresh against that commit found 4 of the 8 still
present, all in `seed.py`, all at the `session.get(DatasetVersionRow, first)` call the
commit's diff had touched — its fix (renaming the *result* to `version_row`, adding
`assert version_row is not None`) narrowed a real `X | None` correctly but never renamed
`session` itself, so the actual cause (above) survived it. The claim was not re-verified
against a clean run before being written; this entry is that verification, done the second
time. Confirmed both ways, directly: `uv run mypy` against `225c0dd`'s own committed
`seed.py` reproduces exactly those 4; the one-line rename on top, nothing else, gives
`Success: no issues found in 163 source files`.

2026-08-30 (second entry, the mypy-coverage section immediately above) — extended `files`
to `tests/`, `examples/fremtpl2` and the two skill script dirs; documented why
`packages/*/tests` and `backend/tests` cannot join the same invocation. The
"structural blocker" a first dry-run reported for `backend/src` under
`--explicit-package-bases` (536 errors, even checking it completely alone) was re-run with
`mypy_path` naming `backend/src` itself and went to zero — not a defect in `backend/src`,
a missing one-line config the flag requires. The duplicate-module collision, by contrast,
was re-verified as genuine: combining any two test directories in one invocation fails the
same way every time, with or without `mypy_path` set correctly.

2026-08-30 — the `gh --jq` section added, found by a CI watcher on PR #438 whose polling
loop terminated immediately. Reproduced directly against that PR once merged, so the
predicate had a known-false answer: `--jq '.state == "OPEN"'` printed `false` and exited 0,
while the same predicate through `jq -e` exited 1. Filed here rather than in `python-test`
because it is a property of `gh`, not of the suite — and beside the exit-code pitfall
because it is the same defect, a check whose exit code cannot report what it checked.

2026-08-29 — the borrowed-venv section above added, found auditing PR #371's task-brief
regression fix. A false 2-failed/5-passed test result was traced, before being reported as
a finding, to `_editable_impl_gi_backend.pth` hardcoding the main checkout's absolute path;
re-run with a real `uv sync --all-packages --dev` inside the PR's own worktree gave the
genuine 7/7 the PR itself claimed.

2026-08-29 — the `--collect-only` reconciliation note and `req-coverage.py`'s three
failure modes added (task #30, item 3), found by the auditor checking `close-workstream`,
`dev-commands`, `python-test` and the script's own source and finding none of the four
stated either. Each failure mode re-derived and confirmed directly against
`scripts/req-coverage.py`'s actual logic before writing it here, not taken as given: the
bold-only regex, the per-id binary presence check with no clause-level granularity, and
the absence of any cross-id linkage that would catch a shared clause tagged against only
one sibling.

2026-08-24 — the vitest exit-code trap was found during W6b-1b, by running `echo "exit=$?"`
after a suite whose summary read `231 passed`; the same run at the preceding commit
reproduced it, which is what showed the redness predated the change rather than being caused
by it.

2026-08-23 — extracted from `CLAUDE.md` §11 verbatim when that section was cut to bare
invocations. Every trap here was recorded in `CLAUDE.md` at the date its own line states;
the alembic mismatch was found 2026-08-22 during WK-661 audit remediation, and the contention
factor during a WK-661 grouping measurement.
