"""an approval request records whether it was expedited, and why

#1495 (WK-677), its second slice. FR-385: an emergency change follows the same path with an
`expedited` marker and a reason, and every expedited request is listed in the exception log.

`upgrade()` adds `expedited` NOT NULL with the server default `false` and `expedited_reason`
nullable, so every existing row reads as a request that was not expedited and has no reason. The
CHECK `ck_approval_requests_expedited_reason_iff_expedited` holds the two together, which every
existing row satisfies. The partial index serves the exception log. `downgrade()` drops the
index, the CHECK and the two columns, and touches nothing else.

Revision ID: accc3a097f85
Revises: b3e5d81c4a27
Create Date: 2026-12-14 20:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "accc3a097f85"
down_revision: str | None = "b3e5d81c4a27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "ck_approval_requests_expedited_reason_iff_expedited"


def upgrade() -> None:
    op.add_column(
        "approval_requests",
        sa.Column("expedited", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column("approval_requests", sa.Column("expedited_reason", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f(CHECK), "approval_requests", "expedited = (expedited_reason IS NOT NULL)"
    )
    op.create_index(
        "ix_approval_requests_expedited",
        "approval_requests",
        ["workspace_id", "id"],
        postgresql_where=sa.text("expedited"),
    )


def downgrade() -> None:
    op.drop_index("ix_approval_requests_expedited", table_name="approval_requests")
    op.drop_constraint(op.f(CHECK), "approval_requests", type_="check")
    op.drop_column("approval_requests", "expedited_reason")
    op.drop_column("approval_requests", "expedited")
