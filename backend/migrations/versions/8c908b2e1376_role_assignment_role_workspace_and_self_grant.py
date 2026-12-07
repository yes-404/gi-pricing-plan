"""a role assignment names a role of its own workspace, and is not granted by its own principal unless it is an emergency grant

#1494 (WK-676). FR-345 and FR-348, each with a sentence added 2026-12-07: the database holds both
rules.

- `uq_roles_workspace_id_id`: `roles (workspace_id, id)` is unique. `id` is the primary key, so
  this adds no rule of its own; the foreign key below needs it as its target.
- `fk_role_assignments_role_in_workspace`: `role_assignments (workspace_id, role_id)` names a row
  of `roles (workspace_id, id)`. An assignment can name only a role of its own workspace, and only
  a role that exists.
- `ck_role_assignments_not_granted_by_principal`: `break_glass OR granted_by IS NULL OR
  granted_by <> principal_id`. A principal cannot grant a role to itself, except an emergency
  grant (FR-349), as the maintainer decided on #1494 on 2026-12-07.

`upgrade()` first counts the existing rows each rule refuses. If either count is above zero it
raises, naming each rule and its count and nothing of any row, and changes nothing: the rows are
never deleted or edited here. `downgrade()` drops the three constraints in reverse order and
touches no row.

Revision ID: 8c908b2e1376
Revises: f6c2d8a41b73
Create Date: 2026-12-07 12:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "8c908b2e1376"
down_revision: str | None = "f6c2d8a41b73"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UNIQUE = "uq_roles_workspace_id_id"
FOREIGN_KEY = "fk_role_assignments_role_in_workspace"
CHECK = "ck_role_assignments_not_granted_by_principal"
CHECK_CONDITION = "break_glass OR granted_by IS NULL OR granted_by <> principal_id"

#: Each rule's count of the rows it refuses, and how the refusal names it.
_PRECOUNTS = (
    (
        "SELECT count(*) FROM role_assignments a WHERE NOT EXISTS ("
        "SELECT 1 FROM roles r WHERE r.id = a.role_id AND r.workspace_id = a.workspace_id)",
        "a role assignment names a role of its own workspace",
    ),
    (
        f"SELECT count(*) FROM role_assignments WHERE NOT ({CHECK_CONDITION})",
        "a role assignment is not granted by its own principal unless it is an emergency grant",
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


def upgrade() -> None:
    refused = _refused_rows()
    if refused:
        raise RuntimeError(
            "Not upgraded: " + "; ".join(refused) + ". Correct or remove those rows, then run "
            "the upgrade again. Nothing was changed."
        )
    op.create_unique_constraint(UNIQUE, "roles", ["workspace_id", "id"])
    op.create_foreign_key(
        FOREIGN_KEY,
        "role_assignments",
        "roles",
        ["workspace_id", "role_id"],
        ["workspace_id", "id"],
    )
    op.create_check_constraint(op.f(CHECK), "role_assignments", CHECK_CONDITION)


def downgrade() -> None:
    op.drop_constraint(op.f(CHECK), "role_assignments", type_="check")
    op.drop_constraint(FOREIGN_KEY, "role_assignments", type_="foreignkey")
    op.drop_constraint(UNIQUE, "roles", type_="unique")
