---
id: ADR-2196
family: decision
title: The database holds who granted a role assignment and when, and bounds an emergency grant
status: draft                  # draft → active → superseded | retired (§1.2a)
created: 2026-12-11
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 818fff71cf566631c23979905b5363f7ea83e6e3
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-344, FR-348, FR-349, FR-2163, ADR-2162, ADR-2169]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2196 — The database holds who granted a role assignment and when, and bounds an emergency grant

- **Status:** Draft (front matter `draft`), with an addendum of 2026-12-14 (see Addendum). Supersedes nothing. **This record narrows decision 1 of ADR-2169.** ADR-2169's file is not edited: its decision still holds in what it allows, and this record allows less.
- **Deciders:** the maintainer.
- **Decision issue:** [#2075](https://github.com/yes-404/gi-pricing-plan/issues/2075), within Work #1494 (WK-676).
- **Decision:** [comment of 2026-12-11](https://github.com/yes-404/gi-pricing-plan/issues/2075#issuecomment-7632382715): B1, B2 and D for provenance, and a database bound on an emergency grant's expiry. Option C is held.
- **Also:** point 2 of the maintainer's decisions on custom roles, [#1494 comment of 2026-12-11](https://github.com/yes-404/gi-pricing-plan/issues/1494#issuecomment-7634429136): the application cannot write `roles.builtin`, and the database checks a role's slug.
- **Enacted by:** the pull request that adds this record and the revision `7ab12bb34b7d`.

## Context

A role assignment decides what a principal may do. Before this decision the database held who
granted one (`granted_by`) and when (`created_at`) only as the writer chose to supply them:

- the application's database role held table-level `INSERT` on `role_assignments` and `roles`
  (ADR-2169), so it could supply any `created_at`;
- `granted_by` could be null, which is right for the rows the seed writes as the owner and wrong
  for any row the application writes;
- nothing outside the two grant functions tied a row to the audit event that records its grant;
- the 8-hour maximum of an emergency grant was in code only (`rbac.MAX_BREAK_GLASS_HOURS`), in no
  requirement, and the expiry was computed from the application's clock.

The options considered, from #2075:

- **B1**, a column grant: the application's role inserts on named columns, never `created_at`.
- **B2**, a marker: a `seeded` column the application cannot set, and a check that every row has
  a granter or the marker.
- **C**, a row tied to its audit event in the database. It changes the write order of both grant
  functions and touches the append-only audit design of FR-370. **Held**, to be decided with
  revocation.
- **D**, a reconciliation rule: the read-only run of ADR-2162 reports an assignment with no grant
  event, and one with neither a granter nor the marker.
- **E-A**, the bound held by the application only, and **E-B**, the bound held by the database
  with the expiry computed in the same insert. E-B is taken: computed by the application's clock,
  which is later than the transaction's start, a correct grant of exactly 8 hours would be refused.

## Decision

1. **The application's role inserts on named columns (narrows decision 1 of ADR-2169).**
   ADR-2169 decision 1 reads: "The application's own database role holds `INSERT`, and no other
   privilege, on `roles` and `role_assignments`. No `UPDATE`, no `DELETE`, no column grant, no
   `TRUNCATE`, no `REFERENCES` and no `TRIGGER`." This record narrows that `INSERT` to named
   columns: on `role_assignments` and `roles` the role loses the table-level `INSERT` and holds
   `INSERT` on every column except `created_at`, on `role_assignments` except `seeded`, and on
   `roles` except `builtin`. `roles.builtin` gains a server default of `false`, so every role the
   application writes is a custom role; the seed, as the owner, writes the built-in roles. The
   column grant is the only change; everything else in decision 1, and decisions 2 to 4 of
   ADR-2169, stands. The role still holds no `UPDATE` on either table, and this revision states
   that revocation. The column lists are literal in the revision, so a later column is a
   deliberate grant.
2. **A seeded row is marked, and every other row has a granter.** `seeded boolean NOT NULL
   DEFAULT false`. The check is `(seeded AND granted_by IS NULL AND NOT break_glass) OR (NOT
   seeded AND granted_by IS NOT NULL)`: a row is a seeded row, with no granter and not an
   emergency grant, or it is not seeded and has a granter; never both (decided by the maintainer, 2026-12-12, #1494 comment 7644072116).
   The upgrade marks the existing rows that have no
   granter and are not emergency grants; the seed sets the marker as the owner.
3. **An emergency grant lasts at most 8 hours.** The check is `NOT break_glass OR (expires_at >
   created_at AND expires_at <= created_at + interval '8 hours')`. `grant_break_glass` computes
   `expires_at` in the insert, as `now()` plus the hours asked for, so both columns read one
   clock. A test holds the database's 8 equal to `MAX_BREAK_GLASS_HOURS`.
4. **The upgrade refuses a database it cannot make hold.** It first counts the existing rows each
   check would refuse, from the same expression the check is made of. If any count is above
   zero it raises, naming the rule and the count and nothing of any row, and changes nothing.
5. **The reconciliation covers role assignments** (extending ADR-2162). **RA1**: an assignment
   that is not seeded has a matching grant event. An event carrying `assignment_id` matches that
   row only; an earlier one matches by principal, role, scope, actor and whether it is an
   emergency grant, one event per row. **RA2**: an assignment is seeded or has a granter. Seeded
   rows are left out of RA1 and counted. Neither rule is ever legacy: an assignment has no chain
   sequence of its own, and ADR-2162 places legacy by sequence only. Either is a mismatch, exit 1.
   RA2 reports a row that is neither seeded nor granted. It does not report a seeded row with a
   granter or a seeded emergency grant: the check of decision 2 refuses both, and the upgrade
   counts them before it adds the check, so no stored row has either shape (decided by the
   maintainer, 2026-12-12, #1494 comment 7645377738). The check is added validated, not `NOT VALID`
   (`backend/migrations/versions/7ab12bb34b7d_role_assignment_provenance_and_emergency_bound.py:181`),
   and the upgrade's count is built from the check's own expression (`_PRECOUNTS`, same file,
   lines 93-99).
6. **The grant events carry the assignment's id** (`after.assignment_id`), on
   `role_assignment.granted` and `break_glass.granted`.
7. **The database checks a role's slug.** `ck_roles_slug_pattern` is `slug ~
   '^[a-z][a-z0-9_]{1,62}$'`: a lower-case letter, then 1 to 62 lower-case letters, digits or
   underscores, matched whole. The application checks the same rule before it writes; the
   database refuses a row that reaches it anyway, and the upgrade counts the existing rows
   that break it, as in point 4.

## Consequences

**Positive.**

- The time of every assignment and role the application writes is the database's, not the
  writer's: a compromised or buggy writer cannot backdate a grant.
- No row the application writes lacks a granter, and the application cannot claim to be the seed.
- The 8-hour bound is a requirement (FR-349) held by the database, and a grant of exactly 8
  hours is accepted.
- The run finds an assignment written around the grant functions.

**Negative.**

- A downgrade drops the marker: run it only with an application version from before this
  revision. It restores the table-level `INSERT` and drops the three checks, and deletes no row.
- A new column on either table is not insertable by the application until a revision grants it.
  That is intended, and it is one more step for every such column.
- An assignment written before its grant event carried the id is matched by a tuple. Two rows
  alike in that tuple share the events in chain order, so which of them is reported when one
  event is missing is not fixed.
- Option C is held, so the database still does not tie a row to its event: D detects a missing
  event after the fact and prevents no write, as ADR-2162 says of the run.

**Neutral.**

- `COVERED_TABLES` is unchanged: it is the approval-guard census, and `role_assignments` is not
  approval-guarded. The rule has its own loader.
- Revocation's `UPDATE (revoked_at)` is not granted here; its own slice grants it by column.

---

## Addendum — 2026-12-14: the backfill's residual, stated

**This addendum does not change the decision** and does not supersede the ADR. It states a
residual of decision 1's backfill, decided by the maintainer on 2026-12-14 to stand as it is,
with the list below.

The migration cannot tell a row the seed wrote from a row written directly before provenance
existed, so every such row becomes seeded and is outside RA1 and RA2 from then on.

| Residual risk | Now specified as |
|---|---|
| A row written around the application before this revision, with no granter, is marked seeded and is never reported by RA1 or RA2 | The upgrade prints, per workspace, the count it marks seeded and each row's assignment id, role id, principal id and scope (the first 50, with a line when there are more): `backend/migrations/versions/7ab12bb34b7d_role_assignment_provenance_and_emergency_bound.py`, `_marked_report`. `deploy/README.md` says to check that list against the seed's rows before serving, and how to remove a row that is not the seed's. `06` FR-2163, dated sentence of 2026-12-14 |

Evidence: `test_the_upgrade_names_each_row_it_marks_seeded_a_seed_row_and_a_direct_row_alike`
in `backend/tests/test_role_assignment_provenance.py`.
