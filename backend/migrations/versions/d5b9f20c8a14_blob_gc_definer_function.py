"""blob GC definer function: the only DELETE path on `blobs`, owned by the owner role

WK-1251 slice 3b-1 (FR-420; #1504; #1550 option (c), the maintainer's amendment of 2026-11-15).
The application role holds no `DELETE` on `blobs` (OQ-1943) and gets none here. It gets `EXECUTE`
on `blob_gc_delete_unreferenced(p_cutoff)`, a `SECURITY DEFINER` function owned by the migrating
role (the owner of `blobs` and of every `BLOB_OWNERS` table). The re-checks are inside it, where no
caller can skip them. **Four statements in one body**, in this order:

0. look for the blobs created before the cutoff that have a count above zero and that no owner
   place, edge or pin names: these are held. The function never collects one and returns its
   digest instead of raising (a row whose byte count is null is a held blob; the byte count is never
   null for a deleted one, since `blobs.bytes` is NOT NULL; `split_gc_rows` reads it), so the rest of the run is
   not rolled back; the caller ends the run with `BLOB_GC_UNNAMED_BLOB` (the count only selects
   rows below; a place's name decides);
1. lock the rows with `ref_count = 0` created before the cutoff, `SELECT … FOR UPDATE` (a concurrent
   `retain` is waited for and the count re-read);
2. a new `DELETE` of those rows that no owner place names, whose snapshot is taken after the locks;
3. a look, with a fresh snapshot and the locks still held, for an owner row that names a digest the
   `DELETE` just removed; if one exists the function raises `BLOB_GC_OWNER_APPEARED` and the whole
   run rolls back. This narrows, and does not close, the window for an owner writer that breaks the
   rule "every owner writer takes a reference" (#1855 (iv)).

The body is frozen here as a literal, not imported: a migration describes the schema as it was, and
one that imported the owner list would change its own body each time `BLOB_OWNERS` changes. A drift
test holds the function body equal to `app.platform.blobs.GC_FUNCTION_STATEMENTS`, so a later owner
added without a migration that `CREATE OR REPLACE`s this function fails the suite. A startup pin
holds the body's hash.

Hardening, each held by a test: `SET search_path = pg_catalog, public, pg_temp` (`pg_temp` last, so
a caller cannot shadow a table or operator with a temporary object); `REVOKE ALL ... FROM PUBLIC`
(PostgreSQL grants `EXECUTE` to `PUBLIC` on a new function by default); `EXECUTE` to `gip_app`
only, never to the login role directly (`b7e4c2a91d36`: "All grants go to `gip_app`"); no dynamic
SQL; and the **cutoff floor**: a cutoff younger than one day is refused, which is the
configuration's `blob_gc_grace_days >= 1` written where no caller can skip it.

**Amended before it is released** (#1901): this revision has not been applied to any deployed
database, so it is edited in place and its pin is new. The function reads a COMPLETE owner list:
the eleven places before, the schema's other blob fields a query can read (a model spec's
loss-treatment evidence, a peril structure's large-loss evidence, a transparency artifact's two
blobs, a diagnostics payload's two blobs), `blob_edges` (a blob named from inside another blob) and
`blob_pins` (the blobs kept for good). A blob any of them names is never deleted, whatever its
`ref_count` holds.

Two tables are created here. `blob_edges (parent_digest, child_digest)`: the application role holds
`SELECT` and `INSERT` only, so it can add an edge (which only protects more) and cannot remove one.
`blob_pins (sha256)`: written once, below, from the blobs that had no owner place a query can read
and a reference count above zero when this ran, and `SELECT`-only to the application role. **The
population trusts the count once, at this moment** ("no readable owner and count above 0"); the
number pinned and the number of unowned count-zero rows left are printed. **A pin is permanent**:
nothing in the application releases one; only a later migration run by the owner can.

Reversibility (FR-416): reversible, with a stated loss. `downgrade()` drops the function and both
tables. The edges are rewritten by the writers that record them; the pins are lost, and a
re-upgrade re-derives them from the then-current state (a blob held then and unowned is pinned
then). No privilege on any other table changes; after a downgrade the collector has nothing to call
and refuses to run non-dry.

Revision ID: d5b9f20c8a14
Revises: e5b2a7d94c13
Create Date: 2026-11-16 10:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5b9f20c8a14"
down_revision: str | None = "e5b2a7d94c13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: One `SELECT` per owner place at this revision, one row per reference, in a column named
#: `sha256`. Frozen: the list `c3a8e51f7d20` froze (its eleven first), then the places #1901 adds,
#: as `BLOB_OWNERS` stands at this slice.
_OWNERS: tuple[str, ...] = (
    "SELECT t->'blob'->>'sha256' AS sha256 FROM dataset_versions, jsonb_array_elements(tables) AS t",
    "SELECT result->>'ref' AS sha256 FROM jobs WHERE result->>'kind' = 'blob'",
    "SELECT sha256 FROM blob_uploads",
    "SELECT fit_result->'booster_blob'->>'sha256' AS sha256 FROM models",
    "SELECT fit_result->'covariance_blob'->>'sha256' AS sha256 FROM models",
    "SELECT cells->>'sha256' AS sha256 FROM rate_table_versions",
    "SELECT bundle->>'blob_sha256' AS sha256 FROM rating_versions",
    "SELECT evidence->>'structural_diff_blob' AS sha256 FROM rating_versions",
    "SELECT cases_blob_sha256 AS sha256 FROM regression_runs",
    "SELECT movers_blob_sha256 AS sha256 FROM dislocation_runs",
    "SELECT blob_sha256 AS sha256 FROM scoring_traces",
    "SELECT spec->'loss_treatment'->'evidence_blob'->>'sha256' AS sha256 FROM models",
    "SELECT p->'large_loss'->'evidence_blob'->>'sha256' AS sha256 FROM peril_structures, "
    "jsonb_array_elements(perils) AS p",
    "SELECT payload->'glm_approximation'->'relativity_table_blob'->>'sha256' AS sha256 "
    "FROM transparency_artifacts",
    "SELECT payload->'shap_summary'->'dependence_blob'->>'sha256' AS sha256 "
    "FROM transparency_artifacts",
    "SELECT payload->'glm'->>'residual_blob' AS sha256 FROM diagnostics",
    "SELECT payload->'glm'->>'leverage_blob' AS sha256 FROM diagnostics",
    "SELECT child_digest AS sha256 FROM blob_edges",
    "SELECT sha256 FROM blob_pins",
)

_OWNER_ROWS = " UNION ALL ".join(f"({owner})" for owner in _OWNERS)

#: The four statements, exactly `app.platform.blobs.GC_FUNCTION_STATEMENTS` at this revision.
_UNNAMED = (
    "SELECT coalesce(array_agg(h.sha256), ARRAY[]::text[]) INTO v_held FROM "
    "(SELECT blobs.sha256::text AS sha256 FROM blobs WHERE blobs.ref_count > 0 "
    "AND blobs.created_at < p_cutoff "
    f"AND NOT EXISTS (SELECT 1 FROM ({_OWNER_ROWS}) AS owned WHERE owned.sha256 = blobs.sha256)) "
    "AS h"
)
_LOCK = (
    "SELECT coalesce(array_agg(l.sha256), ARRAY[]::text[]) INTO v_locked FROM "
    "(SELECT blobs.sha256::text AS sha256 FROM blobs "
    "WHERE blobs.ref_count = 0 AND blobs.created_at < p_cutoff FOR UPDATE) AS l"
)
_DELETE = (
    "WITH d AS (DELETE FROM blobs WHERE blobs.sha256 = ANY(v_locked) "
    "AND blobs.ref_count = 0 AND blobs.created_at < p_cutoff "
    f"AND NOT EXISTS (SELECT 1 FROM ({_OWNER_ROWS}) AS owned WHERE owned.sha256 = blobs.sha256) "
    "RETURNING blobs.sha256, blobs.bytes) "
    "SELECT coalesce(array_agg(d.sha256::text), ARRAY[]::text[]), "
    "coalesce(array_agg(d.bytes::bigint), ARRAY[]::bigint[]) INTO v_deleted, v_bytes FROM d"
)
_RECHECK = (
    f"SELECT EXISTS (SELECT 1 FROM ({_OWNER_ROWS}) AS owned WHERE owned.sha256 = ANY(v_deleted)) "
    "INTO v_appeared"
)

#: The function body, verbatim: PostgreSQL stores it as written, so `md5(prosrc)` of the migrated
#: function is `md5(_BODY)`, and the startup pin in `app.db.immutability` is that value.
_BODY = f"""
DECLARE
  v_locked text[];
  v_deleted text[];
  v_bytes bigint[];
  v_appeared boolean;
  v_held text[];
BEGIN
  IF p_cutoff IS NULL OR p_cutoff > now() - interval '1 day' THEN
    RAISE EXCEPTION 'BLOB_GC_CUTOFF_TOO_RECENT: cutoff % is inside the 1-day floor', p_cutoff
      USING ERRCODE = 'check_violation';
  END IF;
  {_UNNAMED};
  {_LOCK};
  {_DELETE};
  {_RECHECK};
  IF v_appeared THEN
    RAISE EXCEPTION 'BLOB_GC_OWNER_APPEARED: an owner row names a digest this run deleted'
      USING ERRCODE = 'raise_exception';
  END IF;
  RETURN QUERY
    SELECT u.s, u.b FROM unnest(v_deleted, v_bytes) AS u(s, b)
    UNION ALL
    SELECT h.s, NULL::bigint FROM unnest(v_held) AS h(s);
END
"""

_SIGNATURE = "public.blob_gc_delete_unreferenced(timestamptz)"


def populate_pins(bind: sa.engine.Connection) -> tuple[int, int]:
    """The pins: the blobs held now (count above zero) that no owner place a query can read names.

    This trusts the count ONCE, here. Printed: how many were pinned, how many unowned count-zero
    rows were left (they stay collectable). Returns `(pinned, left)`. A function of its own so a
    test can run the population on planted blobs.
    """
    unowned = f"NOT EXISTS (SELECT 1 FROM ({_OWNER_ROWS}) AS owned WHERE owned.sha256 = b.sha256)"
    pinned = bind.execute(
        sa.text(
            "INSERT INTO blob_pins (sha256) SELECT b.sha256 FROM blobs AS b "
            f"WHERE b.ref_count > 0 AND {unowned}"
        )
    ).rowcount
    left = bind.execute(
        sa.text(f"SELECT count(*) FROM blobs AS b WHERE b.ref_count = 0 AND {unowned}")
    ).scalar_one()
    print(
        f"blob pins: pinned {pinned} blobs (no readable owner, count above zero); "
        f"left {left} unowned count-zero rows collectable"
    )
    return pinned, left


def upgrade() -> None:
    # The two tables first: the function and the pin population read them.
    op.create_table(
        "blob_edges",
        sa.Column("parent_digest", sa.String(length=64), nullable=False),
        sa.Column("child_digest", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
                  nullable=False),
        sa.ForeignKeyConstraint(
            ["parent_digest"], ["blobs.sha256"],
            name=op.f("fk_blob_edges_parent_digest_blobs"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["child_digest"], ["blobs.sha256"], name=op.f("fk_blob_edges_child_digest_blobs")
        ),
        sa.PrimaryKeyConstraint("parent_digest", "child_digest", name=op.f("pk_blob_edges")),
    )
    op.create_index("ix_blob_edges_child_digest", "blob_edges", ["child_digest"], unique=False)
    op.create_table(
        "blob_pins",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["sha256"], ["blobs.sha256"], name=op.f("fk_blob_pins_sha256_blobs")
        ),
        sa.PrimaryKeyConstraint("sha256", name=op.f("pk_blob_pins")),
    )
    # Privileges: written out, never left to a default. One-way for the application role.
    for table in ("blob_edges", "blob_pins"):
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC")
        op.execute(f"REVOKE ALL ON TABLE {table} FROM gip_app")
    op.execute("GRANT SELECT, INSERT ON TABLE blob_edges TO gip_app")
    op.execute("GRANT SELECT ON TABLE blob_pins TO gip_app")

    populate_pins(op.get_bind())

    # The OUT names differ from the column names (`sha256`, `bytes`), so PL/pgSQL never resolves a
    # column as a variable.
    op.execute(
        sa.text(
            "CREATE FUNCTION public.blob_gc_delete_unreferenced(p_cutoff timestamptz) "
            "RETURNS TABLE (deleted_sha256 text, deleted_bytes bigint) "
            "LANGUAGE plpgsql SECURITY DEFINER "
            "SET search_path = pg_catalog, public, pg_temp "
            f"AS $fn${_BODY}$fn$"
        )
    )
    op.execute(f"ALTER FUNCTION {_SIGNATURE} OWNER TO CURRENT_USER")
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO gip_app")


def downgrade() -> None:
    # Loses the pins (a re-upgrade re-derives them from the then-current state) and the edges (the
    # writers that record them write them again). See the module docstring.
    op.execute(f"DROP FUNCTION {_SIGNATURE}")
    op.drop_table("blob_edges")
    op.drop_table("blob_pins")
