"""a Dataset Version records the status it was archived from

`01` FR-53 and `02` FR-205 as amended 2026-12-14: a model's fit holds on a Dataset Version that
is `validated`, or `archived` straight from `validated`. A version archived from `draft` (after
FR-53's failed re-run) or from `failed` was never fixed, so it keeps flagging the models fitted
on it. Which of the two an archived version is, is a recorded fact, not an inference.

- `archived_from` (`varchar(16) NULL`): the status the version held when it moved to
  `archived`. NULL on every version that is not archived, and on an archived version whose
  prior status is not known. A NULL on an archived version does not hold (it fails closed).
- `ck_dataset_versions_archived_from_only_when_archived`: a value is one of `ARCHIVE_SOURCES`
  (every status with an edge to `archived` in `VALID_DATASET_TRANSITIONS`), and only on an
  archived version.
- `dataset_versions_snapshot_guard` is replaced, keeping its name and every rule it had, with
  four additions:
  * the move to `archived` stamps `archived_from` with the old status. A value the statement
    supplies is refused unless it is that status, so the column never holds another value;
  * any other change to `archived_from` is refused;
  * the trigger also fires on `INSERT`, and refuses a row born `archived` or with
    `archived_from` set;
  * one write to an archived row is allowed: `archived_from` from NULL to a value, with no other
    column changing, when `current_user` is the table's owner (`pg_class.relowner`, by name
    equality, not by role membership). Migrations run as the owner; the application's role
    cannot be the owner or a member of it (`app.db.immutability.P_OWN` refuses it at startup).
    The guard is never disabled.
- The back-fill, for the archived versions that exist, runs as the owner through that
  exception: the `before.status` of the version's own `dataset_version.archived` Audit Event,
  when there is exactly one such event, its value is one of `ARCHIVE_SOURCES`, and a
  `validated` value agrees with the row (it still names its validation report). Every other
  archived version stays NULL. The upgrade prints the back-filled count and the count left
  NULL, and names each NULL version.

`downgrade()` restores the previous guard function byte for byte (`PREVIOUS_GUARD_FUNCTION`, a
copy of `a4d1f08c3b97`'s rendering) and its `BEFORE UPDATE OR DELETE` trigger, then drops the
check and the column. It deletes no row. After a downgrade the previous rule is back with the
previous code: an archived Dataset Version holds.

The revision runs online only: its upgrade reads the database to print the counts, so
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

#: Every status with an edge to `archived` in `model_schema.datasets.VALID_DATASET_TRANSITIONS`,
#: transcribed (a migration is a frozen record and imports no table that may change).
#: `test_archive_sources_are_every_status_with_an_edge_to_archived` holds it to the source.
ARCHIVE_SOURCES: tuple[str, ...] = ("draft", "validated", "failed")

#: `a4d1f08c3b97`'s lists, transcribed, with `archived_from` added to the moving columns.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "draft": ("validating", "archived"),
    "validating": ("validated", "failed", "draft"),
    "validated": ("validating", "archived"),
    "failed": ("validating", "archived"),
    "archived": (),
}
FROZEN_DATA_COLUMNS = (
    "tables",
    "source_fingerprint",
    "totals",
    "derived_from",
    "library_versions",
    "ingestion_run_id",
)
MOVING_COLUMNS = (
    *FROZEN_DATA_COLUMNS,
    "status",
    "validation_report_id",
    "archived_at",
    "profile_id",
    "updated_at",
    "data_frozen_at",
    "archived_from",
)

CHECK = "ck_dataset_versions_archived_from_only_when_archived"


def _array(names: tuple[str, ...]) -> str:
    return "ARRAY[" + ", ".join(f"'{n}'" for n in names) + "]"


def _in(names: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{n}'" for n in names) + ")"


def _transition_values() -> str:
    return ", ".join(
        f"('{source}', '{target}')" for source, targets in TRANSITIONS.items() for target in targets
    )


CHECK_SQL = (
    f"archived_from IS NULL OR (status = 'archived' AND archived_from IN {_in(ARCHIVE_SOURCES)})"
)


def snapshot_guard_function() -> str:
    """`a4d1f08c3b97`'s guard with the four additions the module docstring names."""
    return f"""
CREATE OR REPLACE FUNCTION dataset_versions_snapshot_guard() RETURNS trigger AS $fn$
DECLARE
  col text;
  -- Frozen once the marker is set. A row outside `draft` with no marker was INSERTed there (no
  -- production path does it): it has been through validation, so it is frozen too.
  was_frozen boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status = 'archived' THEN
      RAISE EXCEPTION
        'dataset_versions: a version is never born archived (01 FR-53): INSERT rejected (00 §2)'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF NEW.archived_from IS NOT NULL THEN
      RAISE EXCEPTION
        'dataset_versions: archived_from is recorded only by the move to archived: INSERT rejected (00 §2)'
        USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION
      'dataset_versions is an immutable snapshot: DELETE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege',
            HINT = 'A Dataset Version is archived, never deleted; Models were fitted on it.';
  END IF;

  was_frozen := OLD.data_frozen_at IS NOT NULL OR OLD.status <> 'draft';

  -- The one write an archived version takes: the back-fill of archived_from, NULL to a value
  -- and no other column, by the table's owner (the migrations' role) only.
  IF OLD.status = 'archived' AND OLD.archived_from IS NULL
     AND NEW.archived_from IN {_in(ARCHIVE_SOURCES)}
     AND (to_jsonb(NEW) - 'archived_from') = (to_jsonb(OLD) - 'archived_from')
     AND current_user = (SELECT pg_get_userbyid(c.relowner) FROM pg_class c WHERE c.oid = TG_RELID) THEN
    RETURN NEW;
  END IF;

  IF OLD.status = 'archived' THEN
    RAISE EXCEPTION
      'dataset_versions: an archived version takes no UPDATE (terminal state): UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF (to_jsonb(NEW) - {_array(MOVING_COLUMNS)}::text[])
     IS DISTINCT FROM (to_jsonb(OLD) - {_array(MOVING_COLUMNS)}::text[]) THEN
    RAISE EXCEPTION
      'dataset_versions: identity columns never change (state %): UPDATE rejected (00 §2)',
      OLD.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.data_frozen_at IS DISTINCT FROM OLD.data_frozen_at AND OLD.data_frozen_at IS NOT NULL THEN
    RAISE EXCEPTION
      'dataset_versions: data_frozen_at is set once by this guard and never changed: UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- An UPDATE that leaves status unchanged is not a transition; the rules below still bind it.
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
       SELECT 1 FROM (VALUES {_transition_values()}) AS t(source, target)
        WHERE t.source = OLD.status AND t.target = NEW.status) THEN
    RAISE EXCEPTION
      'dataset_versions: status % -> % is not a valid transition (01 §4.2, 00 §2): UPDATE rejected',
      OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- archived_from: recorded by this guard at the move to archived, as the old status. A
  -- supplied value is refused unless it is that status; any other change is refused.
  IF NEW.archived_from IS DISTINCT FROM OLD.archived_from
     AND NOT (NEW.status = 'archived' AND NEW.archived_from IS NOT DISTINCT FROM OLD.status) THEN
    RAISE EXCEPTION
      'dataset_versions: archived_from is recorded by the move to archived, as the old status %: UPDATE rejected (01 FR-53)',
      OLD.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  IF NEW.status = 'archived' THEN
    NEW.archived_from := OLD.status;
  END IF;

  -- The marker: set the first time the version leaves `draft` for validation, never again.
  IF OLD.data_frozen_at IS NULL AND NEW.status NOT IN ('draft', 'archived') THEN
    NEW.data_frozen_at := now();
  END IF;

  IF was_frozen THEN
    FOREACH col IN ARRAY {_array(FROZEN_DATA_COLUMNS)} LOOP
      IF to_jsonb(NEW) -> col IS DISTINCT FROM to_jsonb(OLD) -> col THEN
        RAISE EXCEPTION
          'dataset_versions: data-frozen since the first validation: % cannot change in state % (00 §2): UPDATE rejected',
          col, OLD.status
          USING ERRCODE = 'insufficient_privilege',
                HINT = 'Models were fitted on this data. Derive a new Dataset Version instead.';
      END IF;
    END LOOP;
  END IF;

  IF NEW.validation_report_id IS DISTINCT FROM OLD.validation_report_id
     AND NOT (OLD.status = 'validating' AND NEW.status <> 'validating') THEN
    RAISE EXCEPTION
      'dataset_versions: validation_report_id moves only out of validating, not in state % -> %: UPDATE rejected (00 §2)',
      OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF was_frozen AND OLD.profile_id IS NOT NULL
     AND NEW.profile_id IS DISTINCT FROM OLD.profile_id THEN
    RAISE EXCEPTION
      'dataset_versions: the profile of a data-frozen version is set once and never re-pointed (01 FR-60): UPDATE rejected'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.archived_at IS DISTINCT FROM OLD.archived_at
     AND NOT (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL
              AND NEW.status = 'archived') THEN
    RAISE EXCEPTION
      'dataset_versions: archived_at is set only by the move to archived: UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  RETURN NEW;
END;
$fn$ LANGUAGE plpgsql;
"""


#: `a4d1f08c3b97.snapshot_guard_function()` as rendered at that revision, copied byte for byte:
#: what `downgrade()` restores. Its body's `md5` is the previous pin,
#: `3f3dd1ac44588b1f4c2e9d88154cb476`, which the round-trip test reads back after a downgrade.
PREVIOUS_GUARD_FUNCTION = """
CREATE OR REPLACE FUNCTION dataset_versions_snapshot_guard() RETURNS trigger AS $fn$
DECLARE
  col text;
  -- Frozen once the marker is set. A row outside `draft` with no marker was INSERTed there (no
  -- production path does it): it has been through validation, so it is frozen too.
  was_frozen boolean;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION
      'dataset_versions is an immutable snapshot: DELETE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege',
            HINT = 'A Dataset Version is archived, never deleted; Models were fitted on it.';
  END IF;

  was_frozen := OLD.data_frozen_at IS NOT NULL OR OLD.status <> 'draft';

  IF OLD.status = 'archived' THEN
    RAISE EXCEPTION
      'dataset_versions: an archived version takes no UPDATE (terminal state): UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF (to_jsonb(NEW) - ARRAY['tables', 'source_fingerprint', 'totals', 'derived_from', 'library_versions', 'ingestion_run_id', 'status', 'validation_report_id', 'archived_at', 'profile_id', 'updated_at', 'data_frozen_at']::text[])
     IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['tables', 'source_fingerprint', 'totals', 'derived_from', 'library_versions', 'ingestion_run_id', 'status', 'validation_report_id', 'archived_at', 'profile_id', 'updated_at', 'data_frozen_at']::text[]) THEN
    RAISE EXCEPTION
      'dataset_versions: identity columns never change (state %): UPDATE rejected (00 §2)',
      OLD.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.data_frozen_at IS DISTINCT FROM OLD.data_frozen_at AND OLD.data_frozen_at IS NOT NULL THEN
    RAISE EXCEPTION
      'dataset_versions: data_frozen_at is set once by this guard and never changed: UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- An UPDATE that leaves status unchanged is not a transition; the rules below still bind it.
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT EXISTS (
       SELECT 1 FROM (VALUES ('draft', 'validating'), ('draft', 'archived'), ('validating', 'validated'), ('validating', 'failed'), ('validating', 'draft'), ('validated', 'validating'), ('validated', 'archived'), ('failed', 'validating'), ('failed', 'archived')) AS t(source, target)
        WHERE t.source = OLD.status AND t.target = NEW.status) THEN
    RAISE EXCEPTION
      'dataset_versions: status % -> % is not a valid transition (01 §4.2, 00 §2): UPDATE rejected',
      OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  -- The marker: set the first time the version leaves `draft` for validation, never again.
  IF OLD.data_frozen_at IS NULL AND NEW.status NOT IN ('draft', 'archived') THEN
    NEW.data_frozen_at := now();
  END IF;

  IF was_frozen THEN
    FOREACH col IN ARRAY ARRAY['tables', 'source_fingerprint', 'totals', 'derived_from', 'library_versions', 'ingestion_run_id'] LOOP
      IF to_jsonb(NEW) -> col IS DISTINCT FROM to_jsonb(OLD) -> col THEN
        RAISE EXCEPTION
          'dataset_versions: data-frozen since the first validation: % cannot change in state % (00 §2): UPDATE rejected',
          col, OLD.status
          USING ERRCODE = 'insufficient_privilege',
                HINT = 'Models were fitted on this data. Derive a new Dataset Version instead.';
      END IF;
    END LOOP;
  END IF;

  IF NEW.validation_report_id IS DISTINCT FROM OLD.validation_report_id
     AND NOT (OLD.status = 'validating' AND NEW.status <> 'validating') THEN
    RAISE EXCEPTION
      'dataset_versions: validation_report_id moves only out of validating, not in state % -> %: UPDATE rejected (00 §2)',
      OLD.status, NEW.status
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF was_frozen AND OLD.profile_id IS NOT NULL
     AND NEW.profile_id IS DISTINCT FROM OLD.profile_id THEN
    RAISE EXCEPTION
      'dataset_versions: the profile of a data-frozen version is set once and never re-pointed (01 FR-60): UPDATE rejected'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  IF NEW.archived_at IS DISTINCT FROM OLD.archived_at
     AND NOT (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL
              AND NEW.status = 'archived') THEN
    RAISE EXCEPTION
      'dataset_versions: archived_at is set only by the move to archived: UPDATE rejected (00 §2)'
      USING ERRCODE = 'insufficient_privilege';
  END IF;

  RETURN NEW;
END;
$fn$ LANGUAGE plpgsql;
"""

#: The archived versions whose prior status the audit chain states exactly. `datasets._transition`
#: records `dataset_version.<status>` against `dataset_version:<slug>@<version>`, with
#: `before = {"status": <old>}`; `archived` is terminal, so a version has at most one such event.
BACK_FILL_SQL = f"""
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
   AND e.prior IN {_in(ARCHIVE_SOURCES)}
   AND (e.prior <> 'validated' OR dv.validation_report_id IS NOT NULL)
"""

LEFT_NULL_SQL = """
SELECT dv.id, dv.slug, dv.version
  FROM dataset_versions dv
 WHERE dv.status = 'archived' AND dv.archived_from IS NULL
 ORDER BY dv.slug, dv.version
"""


def _create_guard_trigger(events: str) -> None:
    op.execute(
        f"CREATE TRIGGER dataset_versions_snapshot_guard BEFORE {events} ON dataset_versions "
        "FOR EACH ROW EXECUTE FUNCTION dataset_versions_snapshot_guard()"
    )


def upgrade() -> None:
    op.add_column("dataset_versions", sa.Column("archived_from", sa.String(16), nullable=True))
    op.create_check_constraint(op.f(CHECK), "dataset_versions", CHECK_SQL)
    op.execute(snapshot_guard_function())
    op.execute("DROP TRIGGER dataset_versions_snapshot_guard ON dataset_versions")
    _create_guard_trigger("INSERT OR UPDATE OR DELETE")
    filled = op.get_bind().execute(sa.text(BACK_FILL_SQL)).rowcount
    left = op.get_bind().execute(sa.text(LEFT_NULL_SQL)).all()
    print(f"dataset_versions archived_from back-filled: {filled}")
    print(f"dataset_versions archived with archived_from NULL (not holding): {len(left)}")
    for version_id, slug, version in left:
        print(f"  dataset_version:{slug}@{version} ({version_id})")


def downgrade() -> None:
    op.execute("DROP TRIGGER dataset_versions_snapshot_guard ON dataset_versions")
    op.execute(PREVIOUS_GUARD_FUNCTION)
    _create_guard_trigger("UPDATE OR DELETE")
    op.drop_constraint(op.f(CHECK), "dataset_versions", type_="check")
    op.drop_column("dataset_versions", "archived_from")
