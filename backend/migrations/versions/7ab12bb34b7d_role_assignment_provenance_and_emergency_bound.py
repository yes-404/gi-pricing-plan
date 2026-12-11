"""who granted a role assignment and when, a seeded row is marked, and an emergency grant lasts at most eight hours

#1494 (WK-676), the decision on #2075 (ADR-2196). FR-348 and FR-349 each gain a dated sentence.

- `seeded` (`boolean NOT NULL DEFAULT false`): a row written by the seed, as the owner. The
  upgrade marks the existing rows that have no granter and are not emergency grants.
- `ck_role_assignments_seeded_or_granted`: `(seeded AND NOT break_glass) OR granted_by IS NOT
  NULL`. Every row has a granter, or is a seeded row, and a seeded row is never an emergency grant.
- `ck_role_assignments_break_glass_within_eight_hours`: an emergency grant expires after it is
  created and at most eight hours after (`MAX_BREAK_GLASS_HOURS` in `app.platform.rbac`, held
  equal by a test). The application computes `expires_at` in the database, from the same `now()`
  as `created_at`, so a grant of exactly eight hours passes.

`upgrade()` first counts the existing rows each check would refuse, from the same expression the
check is made of. If either count is above zero it raises, naming each rule and its count and
nothing of any row, and changes nothing. `downgrade()` drops the two checks and drops `seeded`;
it edits no other column and deletes no row. A downgrade loses the marker: run it only with an
application version from before this revision.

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

PROVENANCE_CHECK = "ck_role_assignments_seeded_or_granted"
PROVENANCE = "(seeded AND NOT break_glass) OR granted_by IS NOT NULL"
#: What `seeded` will hold once the backfill has run, for the count made before the column exists.
SEEDED_BY_BACKFILL = "(granted_by IS NULL AND NOT break_glass)"

BOUND_CHECK = "ck_role_assignments_break_glass_within_eight_hours"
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
        "a role assignment has a granter, or is a seeded row that is not an emergency grant",
    ),
    (
        f"SELECT count(*) FROM role_assignments WHERE NOT ({BOUND})",
        f"an emergency grant expires after it is created and at most {BOUND_HOURS} hours after",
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
    op.add_column(
        "role_assignments",
        sa.Column("seeded", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    marked = op.get_bind().execute(
        sa.text(f"UPDATE role_assignments SET seeded = true WHERE {SEEDED_BY_BACKFILL}")
    ).rowcount
    print(f"role_assignments marked seeded: {marked}")
    op.create_check_constraint(op.f(PROVENANCE_CHECK), "role_assignments", PROVENANCE)
    op.create_check_constraint(op.f(BOUND_CHECK), "role_assignments", BOUND)


def downgrade() -> None:
    op.drop_constraint(op.f(BOUND_CHECK), "role_assignments", type_="check")
    op.drop_constraint(op.f(PROVENANCE_CHECK), "role_assignments", type_="check")
    op.drop_column("role_assignments", "seeded")
