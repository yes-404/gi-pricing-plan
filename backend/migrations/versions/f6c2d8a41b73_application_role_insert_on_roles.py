"""the application's own database role may INSERT into `roles` and `role_assignments`

#1494 (WK-676), the grant slice for the role routes. The grants revision `b7e4c2a91d36` made five
tables read-only to the application, because the seed wrote them as the owner (DP-22): `roles`,
`role_assignments`, `workspaces`, `workspace_members` and `subject_purges`. A route that creates a
role (FR-344) or assigns one (FR-345, FR-349) writes `roles` and `role_assignments`, which the
application cannot do while it holds `SELECT` alone.

**DP-22, amended 2026-11-19 (#1494, the decision of that date):** `roles` and `role_assignments`
are `INSERT`-only to the application's own database role: no `UPDATE`, no `DELETE`, no column
grant, nothing beyond `SELECT` and `INSERT`. An edit of a role, a revocation or a delete is its own
decision and needs its own grant. `workspaces`, `workspace_members` and `subject_purges` stay
read-only. The applied revision `b7e4c2a91d36` is not edited.

`upgrade()` grants `INSERT` on the two tables. `downgrade()` revokes it, which leaves `SELECT`
only (the previous state) and touches no row: a row the application wrote while the grant stood is
kept and stays readable.

**Parent.** This revision names `d5b9f20c8a14`, the one head of `main`'s migration chain when it
was rebuilt there (it was first written after `c3a8e51f7d20`). If another revision lands on `main`
first, this one is re-parented onto it before it merges, at the merge turn.
`tests/test_repository_invariants.py` asserts a single head.

Revision ID: f6c2d8a41b73
Revises: d5b9f20c8a14
Create Date: 2026-11-19 09:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "f6c2d8a41b73"
down_revision: str | None = "d5b9f20c8a14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The application's own database role, as `b7e4c2a91d36` names it.
APP_ROLE = "gip_app"

#: The two tables, and only these: the other three seed-only tables are not touched.
TABLES = ("roles", "role_assignments")


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"GRANT INSERT ON {table} TO {APP_ROLE}")


def downgrade() -> None:
    for table in TABLES:
        op.execute(f"REVOKE INSERT ON {table} FROM {APP_ROLE}")
