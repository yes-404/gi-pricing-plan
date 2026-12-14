"""a Dataset Version records the status it was archived from

`01` FR-53 and `02` FR-205 as amended 2026-12-14: a model's fit holds on a Dataset Version that
is `validated`, or `archived` straight from `validated`. A version archived from `draft` (after
FR-53's failed re-run) or from `failed` was never fixed, so it keeps flagging the models fitted
on it. Which of the two an archived version is, is a recorded fact, not an inference.

- `archived_from` (`varchar(16) NULL`): the status the version held when it moved to
  `archived`. NULL on every version that is not archived, and on an archived version whose
  prior status is not known. A NULL on an archived version does not hold (it fails closed).
- `ck_dataset_versions_archived_from_only_when_archived`: a value is one of `draft`,
  `validated` or `failed`, and only on an archived version.
- Trigger `dataset_versions_stamp_archived_from` (`BEFORE UPDATE`, row): on the move to
  `archived` it sets `archived_from` to the old status. The application never writes the
  column. Row triggers of one event fire in name order, so this one fires after
  `dataset_versions_snapshot_guard`, which compares every column not in its moving list and so
  refuses any write to `archived_from` by the application. The guard also refuses any `UPDATE`
  of an archived row, so the value, once set, never changes.
- The back-fill, for the archived versions that exist: the `before.status` of the version's own
  `dataset_version.archived` Audit Event, when there is exactly one such event, its value is
  `draft`, `validated` or `failed`, and a `validated` value agrees with the row (it still names
  its validation report, which `01` §4.2 clears only on the failed re-run). Every other archived
  version stays NULL. The guard refuses an `UPDATE` of an archived row, so the back-fill runs
  with that one trigger disabled, inside this migration's transaction. The upgrade prints the
  count of archived versions left NULL and names each one.

`downgrade()` drops the trigger, its function, the check and the column. It deletes no row.

The revision runs online only: its upgrade reads the database to print the count, so
`alembic upgrade --sql` cannot render it.

Revision ID: 2d23ba9833c0
Revises: 7ab12bb34b7d
Create Date: 2026-12-14 21:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "2d23ba9833c0"
down_revision: str | None = "7ab12bb34b7d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECK = "ck_dataset_versions_archived_from_only_when_archived"
CHECK_SQL = (
    "archived_from IS NULL OR "
    "(status = 'archived' AND archived_from IN ('draft', 'validated', 'failed'))"
)

FUNCTION = "dataset_versions_stamp_archived_from"
TRIGGER = "dataset_versions_stamp_archived_from"
GUARD_TRIGGER = "dataset_versions_snapshot_guard"

#: The function body, as PostgreSQL stores it (`prosrc`). Its `md5` is
#: `app.db.immutability.PINNED_GUARD_FUNCTION_MD5[FUNCTION]`, held equal to the migrated head by
#: `test_the_pinned_guard_function_hashes_match_the_head`.
_BODY = """
BEGIN
  IF NEW.status = 'archived' AND OLD.status IS DISTINCT FROM 'archived' THEN
    NEW.archived_from := OLD.status;
  END IF;
  RETURN NEW;
END;
"""

#: The archived versions whose prior status the audit chain states exactly. `datasets._transition`
#: records `dataset_version.<status>` against `dataset_version:<slug>@<version>`, with
#: `before = {"status": <old>}`; `archived` is terminal, so a version has at most one such event.
BACK_FILL_SQL = """
UPDATE dataset_versions dv
   SET archived_from = e.prior
  FROM (
    SELECT dv2.id, min(a.before ->> 'status') AS prior, count(*) AS events
      FROM dataset_versions dv2
      JOIN audit_events a
        ON a.workspace_id = dv2.workspace_id
       AND a.action = 'dataset_version.archived'
       AND a.entity_ref = 'dataset_version:' || dv2.slug || '@' || dv2.version
     WHERE dv2.status = 'archived'
     GROUP BY dv2.id
  ) e
 WHERE dv.id = e.id
   AND e.events = 1
   AND e.prior IN ('draft', 'validated', 'failed')
   AND (e.prior <> 'validated' OR dv.validation_report_id IS NOT NULL)
"""

LEFT_NULL_SQL = """
SELECT dv.id, dv.slug, dv.version
  FROM dataset_versions dv
 WHERE dv.status = 'archived' AND dv.archived_from IS NULL
 ORDER BY dv.slug, dv.version
"""


def upgrade() -> None:
    op.add_column("dataset_versions", sa.Column("archived_from", sa.String(16), nullable=True))
    op.execute(f"ALTER TABLE dataset_versions DISABLE TRIGGER {GUARD_TRIGGER}")
    filled = op.get_bind().execute(sa.text(BACK_FILL_SQL)).rowcount
    op.execute(f"ALTER TABLE dataset_versions ENABLE TRIGGER {GUARD_TRIGGER}")
    left = op.get_bind().execute(sa.text(LEFT_NULL_SQL)).all()
    print(f"dataset_versions archived_from back-filled: {filled}")
    print(f"dataset_versions archived with archived_from NULL (not holding): {len(left)}")
    for version_id, slug, version in left:
        print(f"  dataset_version:{slug}@{version} ({version_id})")
    op.create_check_constraint(op.f(CHECK), "dataset_versions", CHECK_SQL)
    op.execute(
        f"CREATE OR REPLACE FUNCTION {FUNCTION}() RETURNS trigger AS $fn${_BODY}$fn$ "
        "LANGUAGE plpgsql"
    )
    op.execute(
        f"CREATE TRIGGER {TRIGGER} BEFORE UPDATE ON dataset_versions "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER} ON dataset_versions")
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}()")
    op.drop_constraint(op.f(CHECK), "dataset_versions", type_="check")
    op.drop_column("dataset_versions", "archived_from")
