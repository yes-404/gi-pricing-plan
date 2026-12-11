---
id: ADR-2169
family: decision
title: The application's own database role may INSERT into roles and role_assignments, and nothing more
status: active               # draft → active → superseded | retired (§1.2a)
created: 2026-11-19
owner: decision-maker          # creates via adr-write; maintainer accepts draft → active
tree: 7c8e535310f598286d7848f1f308e59848a5cbaa
supersedes: []
superseded_by: ~
corrected_by: []
relates: [FR-344, FR-345, FR-348, FR-349]   # ids only — the FR-/NFR-/ADR- this decision touches
---

# ADR-2169 — The application's own database role may INSERT into roles and role_assignments, and nothing more

- **Status:** Accepted (front matter `active`). Supersedes nothing.
- **Deciders:** the maintainer; decided on the maintainer's behalf by delegation, 19 Nov 2026.
- **Decision issue:** [#1494](https://github.com/yes-404/gi-pricing-plan/issues/1494) (Work #1494, WK-676)
- **Decision:** [comment of 2026-11-19](https://github.com/yes-404/gi-pricing-plan/issues/1494#issuecomment-7003433069), option A; the plan is [accepted](https://github.com/yes-404/gi-pricing-plan/issues/1494#issuecomment-7003524873).
- **Enacted by:** the pull request that adds this record and the revision `f6c2d8a41b73` (the grant slice of #1494).

## Context

The grants revision `b7e4c2a91d36` made five tables read-only to the application's own database role:
`roles`, `role_assignments`, `workspaces`, `workspace_members` and `subject_purges`. They were
written by the seed as the owner (decision DP-22), and the application had no reason to write them.

`06` FR-344 and FR-345 specify routes that write two of them: `POST /api/v1/roles` creates a custom
role, and `POST /api/v1/role-assignments` and `POST /api/v1/break-glass` write an assignment. The
first of those was built and run on a database at head: every successful create ended in
`insufficient_privilege`. A route that writes the two tables cannot work until the application may
insert into them.

The options considered: a table grant of `INSERT` only on the two tables (A); a function that inserts
a role, owned by the owner and made executable by the application (a narrower mechanism, with more
parts to keep correct); holding the write routes and shipping the read route alone.

## Decision

1. **The application's own database role holds `INSERT`, and no other privilege, on `roles` and
   `role_assignments`.** No `UPDATE`, no `DELETE`, no column grant, no `TRUNCATE`, no `REFERENCES`
   and no `TRIGGER`. The other three seed-only tables (`workspaces`, `workspace_members`,
   `subject_purges`) stay read-only to it. The grants census states it: the two rows of the
   expected-grants map hold `SELECT` and `INSERT`.
2. **One revision enacts it** (`f6c2d8a41b73`). Its `downgrade()` revokes `INSERT`, which leaves
   `SELECT` only and touches no row: a row the application wrote while the grant stood is kept, and
   stays readable.
3. **An edit of a role, a revocation of an assignment, and a delete each need their own decision and
   their own grant.** This decision grants none of them.
4. **The applied grants revision is not edited.** DP-22 is amended by this record and by the new
   revision's docstring, each dated.

## Consequences

- **Positive.** The role routes and the assignment and break-glass routes can write their rows as
  the application, with the permission checks they already make, and the application's privileges on
  those tables stay the narrowest the routes need.
- **Positive.** A later wider grant is a failing test: the census compares the grants both ways, and
  a test asserts that the five privileges above are not held on the two tables.
- **Negative.** The access-control tables are no longer unwritable by the application. A defect in a
  route that writes them can now create a role or an assignment, so those routes carry the
  permission checks and the audit events (FR-348) that the grant itself does not.
- **Negative.** The revision is re-parented if another revision lands on `main` before it: it was
  written after `c3a8e51f7d20` and is rebuilt after `d5b9f20c8a14`, `main`'s one head, and a
  revision that lands first is followed by re-parenting at the merge turn.
- **Neutral.** The seed still writes these tables as the owner; nothing about it changes.
