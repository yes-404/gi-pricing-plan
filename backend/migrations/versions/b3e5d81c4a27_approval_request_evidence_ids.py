"""an approval request records the evidence ids it was submitted with

#1495 (WK-677), its first slice. FR-356: an approval is pinned to the exact artifact version and
to the evidence artifact ids. `approval_requests.evidence_ids` holds those ids as a JSON list of
`{kind}:{id}` strings, written once at submission.

`upgrade()` adds the column NOT NULL with the server default `'[]'::jsonb`, so every existing row
reads as an empty list: a request written before this revision pinned no evidence by id, and the
column says so rather than inventing ids. `downgrade()` drops the column and touches no other.

Revision ID: b3e5d81c4a27
Revises: 8c908b2e1376
Create Date: 2026-12-12 12:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "b3e5d81c4a27"
down_revision: str | None = "8c908b2e1376"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "approval_requests",
        sa.Column(
            "evidence_ids",
            JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("approval_requests", "evidence_ids")
