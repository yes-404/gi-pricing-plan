"""who granted a role assignment and when, a seeded row is marked, and an emergency grant lasts at most eight hours

#1494 (WK-676), the decision on #2075 (ADR-2196), and point 2 of the decisions on custom roles
(#1494 comment 7634429136). FR-348, FR-349 and FR-2163 each gain a dated sentence.

- `seeded` (`boolean NOT NULL DEFAULT false`): a row written by the seed, as the owner. The
  upgrade marks the existing rows that have no granter and are not emergency grants.
- `ck_role_assignments_seeded_or_granted`: `(seeded AND granted_by IS NULL AND NOT break_glass)
  OR (NOT seeded AND granted_by IS NOT NULL)`. A row is a seeded row, with no granter and not an
  emergency grant, or it is not seeded and has a granter; never both.
- `ck_role_assignments_break_glass_within_eight_hours`: an emergency grant expires after it is
  created and at most eight hours after (`MAX_BREAK_GLASS_HOURS` in `app.platform.rbac`, held
  equal by a test). The application computes `expires_at` in the database, from the same `now()`
  as `created_at`, so a grant of exactly eight hours passes.
- The application's role loses the table-level `INSERT` on `role_assignments` and `roles` and
  holds `INSERT` on named columns only: never `created_at`, on `role_assignments` never
  `seeded`, and on `roles` never `builtin`. The database sets the time of every row the
  application writes, the application cannot set the marker, and it cannot write a built-in role:
  `roles.builtin` gains a server default of `false`. It holds no `UPDATE` on either table; the
  revocation is stated, so a later table-level grant is a census failure rather than a silent one.
- `ck_roles_slug_pattern`: a role's slug is a lower-case letter, then 1 to 62 lower-case letters,
  digits or underscores, matched whole.

`upgrade()` first counts the existing rows each check would refuse, from the same expression the
check is made of. If any count is above zero it raises, naming each rule and its count and
nothing of any row, and changes nothing. `downgrade()` restores the table-level `INSERT`, removes
the default of `roles.builtin`, drops the three checks and drops `seeded`; it edits no other
column and deletes no row. A downgrade loses the marker: run it only with an application version
from before this revision.

The revision runs online only: its upgrade reads the database before it changes it, so
`alembic upgrade --sql` cannot render it.

Revision ID: 7ab12bb34b7d
Revises: 8c908b2e1376
Create Date: 2026-12-11 20:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7ab12bb34b7d"
down_revision: str | None = "8c908b2e1376"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The application's own database role, as `b7e4c2a91d36` names it.
APP_ROLE = "gip_app"

#: Every column the application inserts, literal so a later column is a deliberate grant.
INSERTABLE = {
    "role_assignments": (
        "id",
        "workspace_id",
        "principal_kind",
        "principal_id",
        "role_id",
        "scope_type",
        "scope_id",
        "granted_by",
        "expires_at",
        "reason",
        "break_glass",
        "revoked_at",
    ),
    "roles": ("id", "workspace_id", "slug", "description", "permissions"),
}

PROVENANCE_CHECK = "ck_role_assignments_seeded_or_granted"
PROVENANCE = (
    "(seeded AND granted_by IS NULL AND NOT break_glass) OR (NOT seeded AND granted_by IS NOT NULL)"
)
#: What `seeded` will hold once the backfill has run, for the count made before the column exists.
SEEDED_BY_BACKFILL = "(granted_by IS NULL AND NOT break_glass)"

BOUND_CHECK = "ck_role_assignments_break_glass_within_eight_hours"
SLUG_CHECK = "ck_roles_slug_pattern"
#: A role's slug, matched whole: PostgreSQL's `$` matches only at the end of the string.
SLUG_PATTERN = "^[a-z][a-z0-9_]{1,62}$"
SLUG = f"slug ~ '{SLUG_PATTERN}'"
BOUND_HOURS = 8
BOUND = (
    "NOT break_glass OR (expires_at > created_at "
    f"AND expires_at <= created_at + interval '{BOUND_HOURS} hours')"
)

#: Each rule's count of the rows it refuses, built from the expression its check is made of.
_PRECOUNTS = (
    (
        "SELECT count(*) FROM role_assignments WHERE NOT ("
        + PROVENANCE.replace("seeded", SEEDED_BY_BACKFILL)
        + ")",
        "a role assignment is a seeded row with no granter that is not an "
        "emergency grant, or is not seeded and has a granter",
    ),
    (
        f"SELECT count(*) FROM role_assignments WHERE NOT ({BOUND})",
        f"an emergency grant expires after it is created and at most {BOUND_HOURS} hours after",
    ),
    (
        f"SELECT count(*) FROM roles WHERE NOT ({SLUG})",
        "a role's slug is a lower-case letter, then 1 to 62 lower-case letters, digits or "
        "underscores",
    ),
)


def _refused_rows() -> list[str]:
    bind = op.get_bind()
    refused = []
    for statement, rule in _PRECOUNTS:
        count = bind.execute(sa.text(statement)).scalar_one()
        if count:
            refused.append(f"rule '{rule}': {count} existing row(s) do not hold")
    return refused


#: The most marked rows the upgrade lists for one workspace; the count is always printed whole.
LISTED_PER_WORKSPACE = 50


def _marked_report(rows: Sequence[Sequence[object]]) -> list[str]:
    """The upgrade's list of the rows it marks seeded, as lines: per workspace, the count and each
    row's assignment id, role id, principal id and scope (its type, then its id or `-`), sorted by
    role, principal and assignment, the first `LISTED_PER_WORKSPACE` only, with a note when there
    are more. Ids and the scope type only: no text a person wrote. The upgrade cannot tell a row the seed wrote from a row written directly
    before provenance existed: the list is what an operator checks against the seed's rows."""
    by_workspace: dict[str, list[tuple[str, str, str, str, str]]] = {}
    for assignment_id, workspace_id, role_id, principal_id, scope_type, scope_id in rows:
        by_workspace.setdefault(str(workspace_id), []).append(
            (
                str(role_id),
                str(principal_id),
                str(assignment_id),
                str(scope_type),
                "-" if scope_id is None else str(scope_id),
            )
        )
    lines = []
    for workspace_id, marked in sorted(by_workspace.items()):
        marked.sort()
        head = f"workspace {workspace_id}: {len(marked)} row(s) marked seeded"
        if len(marked) > LISTED_PER_WORKSPACE:
            head += f"; the first {LISTED_PER_WORKSPACE} are listed"
        lines.append(head)
        lines.extend(
            f"  assignment {assignment} role {role} principal {principal} scope {kind} {scope}"
            for role, principal, assignment, kind, scope in marked[:LISTED_PER_WORKSPACE]
        )
    return lines


def upgrade() -> None:
    refused = _refused_rows()
    if refused:
        raise RuntimeError(
            "Not upgraded: " + "; ".join(refused) + ". Correct or remove those rows, then run "
            "the upgrade again. Nothing was changed."
        )
    op.add_column(
        "role_assignments",
        sa.Column("seeded", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    marked = (
        op.get_bind()
        .execute(
            sa.text(
                f"UPDATE role_assignments SET seeded = true WHERE {SEEDED_BY_BACKFILL} "
                "RETURNING id, workspace_id, role_id, principal_id, scope_type, scope_id"
            )
        )
        .all()
    )
    print(f"role_assignments marked seeded: {len(marked)}")
    for line in _marked_report(marked):
        print(line)
    op.create_check_constraint(op.f(PROVENANCE_CHECK), "role_assignments", PROVENANCE)
    op.create_check_constraint(op.f(BOUND_CHECK), "role_assignments", BOUND)
    op.create_check_constraint(op.f(SLUG_CHECK), "roles", SLUG)
    # The application names neither `builtin` nor `created_at`: the database fills both.
    op.alter_column("roles", "builtin", server_default=sa.false())
    for table, columns in INSERTABLE.items():
        # A table-level REVOKE also removes the column grants of that privilege; a column REVOKE
        # alone would do nothing while the table-level grant stands.
        op.execute(f"REVOKE INSERT ON {table} FROM {APP_ROLE}")
        op.execute(f"GRANT INSERT ({', '.join(columns)}) ON {table} TO {APP_ROLE}")
    op.execute(f"REVOKE UPDATE ON {', '.join(INSERTABLE)} FROM {APP_ROLE}")


def downgrade() -> None:
    for table in INSERTABLE:
        op.execute(f"REVOKE INSERT ON {table} FROM {APP_ROLE}")
        op.execute(f"GRANT INSERT ON {table} TO {APP_ROLE}")
    op.alter_column("roles", "builtin", server_default=None)
    op.drop_constraint(op.f(SLUG_CHECK), "roles", type_="check")
    op.drop_constraint(op.f(BOUND_CHECK), "role_assignments", type_="check")
    op.drop_constraint(op.f(PROVENANCE_CHECK), "role_assignments", type_="check")
    op.drop_column("role_assignments", "seeded")
