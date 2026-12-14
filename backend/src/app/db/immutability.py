"""The start-up proof that the database's own immutability is intact (FR-44, FD-1729 part 2).

The artifact tables are append-only or guarded by **triggers**, and the triggers are only a
guard if the connecting role cannot take them away. Two things are therefore checked before
the process serves or consumes anything, on the connection it will run on:

1. **P-own.** The connecting role is not an owner of a table in `public`, not a superuser and
   not a role that bypasses row security -- directly or through any membership, `INHERIT FALSE`
   included -- and reaches no role with `CREATEROLE`, no predefined role that bypasses the grant
   map, no owner of a pinned guard function or of schema `public`, and may not set
   `session_replication_role` (FD-1951). An owner can `DISABLE TRIGGER`; a superuser can
   `SET session_replication_role`; `CREATEROLE` can grant itself the owner.
2. **The triggers.** Every trigger the ORM declaration says a table carries (`_declared`, DP-8)
   exists, is enabled for every session (`tgenabled IN ('O', 'A')`), and runs a function whose body
   hashes to the pinned value. A trigger that was disabled, set to replica-only, dropped or
   given a `RETURN NEW` body is reported by table and trigger name.

Both are *detective* controls (`06` FR-372): the database cannot stop an owner tampering, it can
only make the tampering refuse the next start.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.base import Base

__all__ = [
    "CAN_SET_REPLICATION_ROLE",
    "PINNED_DEFINER_FUNCTION_MD5",
    "PINNED_GUARD_FUNCTION_MD5",
    "PREDEFINED_ROLES",
    "P_OWN",
    "LeastPrivilegeError",
    "assert_definer_functions_pinned",
    "assert_least_privilege",
]


class LeastPrivilegeError(RuntimeError):
    """The database connection holds more power than the platform may run with."""


#: `md5(prosrc)` of every trigger function the migrations create, read from the head database
#: (never typed by hand; `test_the_pinned_guard_function_hashes_match_the_head`). A function the
#: declaration reaches that is absent here is refused as unpinned. The values are filled from a
#: throwaway migrated to head in S1b's DB window (LG-1947): an empty value never matches.
PINNED_GUARD_FUNCTION_MD5: dict[str, str] = {
    "approval_guard": "b0ca8a31d23d186b24749286f4053110",
    "approval_requests_decision_guard": "e6112fb9936222e182a253bf8b1c8442",
    "artifact_append_only": "c37e697febc245839b2672b90cf0b0ac",
    "audit_events_append_only": "1db7015bf61710795ac45ff15476fa06",
    "blobs_content_immutable": "73dbe02fec4b21b62649add0bea1e3d2",
    "custom_metrics_definition_immutable": "c6d3635fb58481053b519eba13b9e12c",
    "custom_metrics_undeletable": "2b0dd007c255ddcf2d0c4fea547d0140",
    "custom_objectives_definition_immutable": "d1632812ed74bd6752c02179f3aca414",
    "custom_objectives_undeletable": "ab2cbcacacd4f23e63344ac9e811176a",
    "dataset_versions_snapshot_guard": "3f3dd1ac44588b1f4c2e9d88154cb476",
    "dataset_versions_stamp_archived_from": "a7c8918ba05d35252eecbc5b5c744a33",
    "models_fit_immutable": "1be27a4ea6ec706b7062b1dd1d1af3d5",
    "models_fitted_undeletable": "52df4a4825e7971dfdee640a6d1712fc",
    "peril_structures_composition_immutable": "53d6958a1db9583f458168c72da2e8f8",
    "peril_structures_reconciled_undeletable": "1e1dfaf61c4cb9240da81c7015b2c842",
    "rate_tables_pointer_only": "cd911971d3cf0d2e98a5e26397cb7843",
    "rating_versions_content_guard": "3fe3e58a617a2ca25125a3921c31db2e",
    "reference_table_versions_publish_only": "be3b2a9ff80fcc600e098725b7ff23c9",
}

#: `md5(prosrc)` of every `SECURITY DEFINER` function the migrations create (#1550 (c), slice 3b):
#: the only code that deletes from a table the application role cannot delete from. Measured, never
#: typed by hand: it is `md5` of the migration's `_BODY` (PostgreSQL stores a function body as
#: written), and `test_the_pinned_definer_function_hashes_match_the_head` holds it equal to the
#: migrated head's `md5(prosrc)`. A definer function present in the database but absent here is
#: refused.
PINNED_DEFINER_FUNCTION_MD5: dict[str, str] = {
    "blob_gc_delete_unreferenced": "5aeecbb92cacbea9b9b3e4c6a7699574",
}

#: The migration that creates each pinned definer function, named in the refusal. Keys equal
#: `PINNED_DEFINER_FUNCTION_MD5`'s.
_DEFINER_MIGRATION: dict[str, str] = {
    "blob_gc_delete_unreferenced": "d5b9f20c8a14_blob_gc_definer_function",
}

#: What a definer function's `proconfig` must hold: the pinned `search_path`, `pg_temp` last, so a
#: caller cannot shadow a table or operator with a temporary object. The body is pinned by its hash;
#: this and `prosecdef` are the parts of the definition the hash does not cover.
_DEFINER_SEARCH_PATH = "search_path=pg_catalog, public, pg_temp"

#: The predefined roles that hand out what the grant map withholds: write or read every table,
#: run a program or write a file as the server's operating-system user (FD-1951).
PREDEFINED_ROLES = (
    "pg_write_all_data",
    "pg_execute_server_program",
    "pg_write_server_files",
    "pg_read_server_files",
)

_PINNED_GUARD_FUNCTIONS = ", ".join(f"'{name}'" for name in PINNED_GUARD_FUNCTION_MD5)
_PREDEFINED_ROLES = ", ".join(f"'{name}'" for name in PREDEFINED_ROLES)

#: P-own: the roles `current_user` is a member of -- itself, directly or indirectly, `INHERIT
#: FALSE` and admin-only memberships included (`'MEMBER'`, not `'USAGE'`, which an `INHERIT FALSE`
#: membership fails) -- that can take the immutability triggers away. One row per such role, with
#: the first route that makes it one; no rows is the only passing result. The routes: a
#: superuser, `BYPASSRLS`, `CREATEROLE` (it can grant itself the owner), a predefined role, the
#: owner of a `public` table, of a pinned guard function or of schema `public`. Defined once:
#: tests import this constant. Both constants name only the module's own literals, never input.
P_OWN = text(f"""
    SELECT rolname, route FROM (
      SELECT r.rolname,
             CASE
               WHEN r.rolsuper THEN 'superuser'
               WHEN r.rolbypassrls THEN 'bypasses row security'
               WHEN r.rolcreaterole THEN 'createrole'
               WHEN r.rolname IN ({_PREDEFINED_ROLES}) THEN 'predefined role'
               WHEN EXISTS (
                 SELECT 1 FROM pg_class c
                 WHERE c.relowner = r.oid
                   AND c.relnamespace = 'public'::regnamespace
                   AND c.relkind IN ('r', 'p')
               ) THEN 'owns a table'
               WHEN EXISTS (
                 SELECT 1 FROM pg_namespace n WHERE n.nspowner = r.oid AND n.nspname = 'public'
               ) THEN 'owns schema public'
               WHEN g.guard IS NOT NULL THEN 'owns ' || g.guard || '()'
             END AS route
      FROM pg_roles r
      LEFT JOIN LATERAL (
        SELECT min(p.proname) AS guard FROM pg_proc p
        WHERE p.proowner = r.oid
          AND p.pronamespace = 'public'::regnamespace
          AND p.proname IN ({_PINNED_GUARD_FUNCTIONS})
      ) g ON true
      WHERE pg_has_role(current_user, r.oid, 'MEMBER')
    ) reachable
    WHERE route IS NOT NULL
    ORDER BY rolname
""")

#: A role that may `SET session_replication_role` switches the origin-only triggers off without
#: owning anything (`GRANT SET ON PARAMETER`, PostgreSQL 15+). Read-only, on `current_user`.
CAN_SET_REPLICATION_ROLE = text(
    "SELECT has_parameter_privilege(current_user, 'session_replication_role', 'SET')"
)

#: `pg_trigger.tgenabled`: `O` (origin, the default) and `A` (`ENABLE ALWAYS`) both fire in a normal
#: session; `D` (disabled) and `R` (replica only) do not (PL-1769 Step 4.2).
_ENABLED_FOR_EVERY_SESSION = frozenset({"O", "A"})

_TRIGGERS = text("""
    SELECT c.relname AS tbl, t.tgname AS trigger, t.tgenabled::text AS enabled,
           p.proname AS function, md5(p.prosrc) AS body_md5
    FROM pg_trigger t
    JOIN pg_class c ON c.oid = t.tgrelid
    JOIN pg_proc p ON p.oid = t.tgfoid
    WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal
""")


#: Every function that is `SECURITY DEFINER`, in ANY schema but the system ones, plus every function
#: (of any kind, in any schema) that carries a pinned name, so an overload is seen. A function that
#: belongs to an installed extension (`pg_depend` deptype `e`) is left out, so a deployment with an
#: extension still starts. `owner_is_table_owner` compares the function's owner with the owner of
#: `public.blobs`. `acl` is one `grantee:privilege:grantable` item per ACL entry, a NULL ACL read as
#: the default (`acldefault`), PUBLIC written as `PUBLIC`.
_DEFINER_FUNCTIONS = text("""
    SELECT n.nspname AS schema, p.proname AS function,
           pg_get_function_identity_arguments(p.oid) AS args, p.prosecdef AS secdef,
           p.proconfig::text[] AS config, md5(p.prosrc) AS body_md5,
           pg_get_userbyid(p.proowner) AS owner,
           p.proowner = (SELECT relowner FROM pg_class WHERE oid = to_regclass('public.blobs'))
               AS owner_is_table_owner,
           ARRAY(
               SELECT (CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END)
                      || ':' || a.privilege_type || ':' || a.is_grantable::text
               FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) AS a
           ) AS acl
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
      AND n.nspname NOT LIKE 'pg\\_temp\\_%' AND n.nspname NOT LIKE 'pg\\_toast\\_temp\\_%'
      AND (p.prosecdef OR p.proname::text = ANY(CAST(:pinned_names AS text[])))
      AND NOT EXISTS (
          SELECT 1 FROM pg_depend d
          WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e'
      )
""")

#: A pinned definer function's schema and identity arguments, as
#: `pg_get_function_identity_arguments` prints them. A function with the pinned name and any other
#: identity is an overload and refused.
_DEFINER_IDENTITY: dict[str, tuple[str, str]] = {
    "blob_gc_delete_unreferenced": ("public", "p_cutoff timestamp with time zone"),
}

#: The role the application's login role is a member of, the one the function's `EXECUTE` goes to.
_APPLICATION_ROLE = "gip_app"


def _declared(kind: str) -> tuple[str, ...]:
    """The tables whose ORM declaration says `kind` (DP-8): derived, never restated.

    Every mapped table declares `immutability` in `__table_args__` (`app/db/models.py`); a table
    that declares nothing fails `test_every_mapped_table_declares_its_immutability`. The set of
    tables Layer 1 locks is therefore read from where the table is written, and a new artifact
    table cannot be forgotten silently (FD-1728). It replaces the list that was written out in
    the tests, which had thirteen names and was why eleven artifact tables were missed.
    """
    # Imported here: `app.db.models` registers every table on `Base`, and this module must be
    # importable by `app.db.session` without that cost at import time.
    import app.db.models  # noqa: F401

    return tuple(
        sorted(t.name for t in Base.metadata.sorted_tables if t.info.get("immutability") == kind)
    )


def _expected_triggers() -> list[tuple[str, str]]:
    """`(table, trigger)` for every trigger the declaration says exists."""
    import app.db.models  # noqa: F401

    expected: list[tuple[str, str]] = []
    for table in Base.metadata.sorted_tables:
        kind = table.info.get("immutability")
        if kind == "append_only":
            expected += [(table.name, f"{table.name}_no_modify")]
        elif kind == "guarded":
            expected += [(table.name, guard) for guard in table.info["guards"]]
        else:
            continue
        expected.append((table.name, f"{table.name}_no_truncate"))
    return expected


async def assert_least_privilege(connection: AsyncConnection) -> None:
    """Raise `LeastPrivilegeError` unless `connection`'s role passes P-own and every declared
    trigger is present, enabled and unmodified. Reads only; changes nothing."""
    routes = [f"{row.rolname} ({row.route})" for row in (await connection.execute(P_OWN)).all()]
    if routes:
        raise LeastPrivilegeError(
            f"the database connection is, or is a member of, {', '.join(routes)}: a role that "
            "owns a table or a guard function, is a superuser, bypasses row security, has "
            "CREATEROLE or holds a predefined role can disable the immutability triggers. "
            "Connect as the application login role (scripts/provision-app-role.py)."
        )
    if (await connection.execute(CAN_SET_REPLICATION_ROLE)).scalar_one():
        raise LeastPrivilegeError(
            "the database connection may set session_replication_role, which switches the "
            "immutability triggers off. Connect as the application login role "
            "(scripts/provision-app-role.py)."
        )
    found = {(row.tbl, row.trigger): row for row in (await connection.execute(_TRIGGERS)).all()}
    for table, name in _expected_triggers():
        row = found.get((table, name))
        if row is None:
            raise LeastPrivilegeError(f"trigger {name} on {table} is missing (dropped?)")
        if row.enabled not in _ENABLED_FOR_EVERY_SESSION:
            raise LeastPrivilegeError(
                f"trigger {name} on {table} is not enabled for every session "
                f"(tgenabled={row.enabled!r})"
            )
        if PINNED_GUARD_FUNCTION_MD5.get(row.function) != row.body_md5:
            raise LeastPrivilegeError(
                f"trigger {name} on {table} runs {row.function}() whose body is not the pinned "
                "one (replaced, or not pinned)"
            )
    await assert_definer_functions_pinned(connection)


async def assert_definer_functions_pinned(connection: AsyncConnection) -> None:
    """Raise `LeastPrivilegeError` unless the definer functions are exactly the pinned ones.

    **What is compared.** For every `SECURITY DEFINER` function in any schema but the system ones
    (and not one that belongs to an installed extension): it is on the pinned list. For each pinned
    function: its body (`md5(prosrc)`), its configuration (`search_path`), its OWNER (the owner of
    `public.blobs`, and not the application role), its exact ACL (`EXECUTE` for that owner and for
    `gip_app` and for no one else, `PUBLIC` revoked, nothing grantable), and that it is the ONLY
    function of its name in any schema (an overload is refused, same body or not).

    A pinned function that is absent is not refused here (a database before its migration, or after
    a downgrade): the collector refuses to run non-dry without it. **A check that cannot read what
    it compares refuses**: a failed catalogue read is a refusal, never a pass. A failure is a
    refusal to start (never a warning), and names the migration that owns the function, so the
    operator knows what to re-run or restore. Split out so a test can run it on a connection that
    holds a planted replacement, which `assert_least_privilege` would refuse earlier as an owner.
    """
    try:
        rows = (
            await connection.execute(
                _DEFINER_FUNCTIONS, {"pinned_names": list(PINNED_DEFINER_FUNCTION_MD5)}
            )
        ).all()
    except Exception as exc:  # a catalogue this role cannot read is a refusal, not a pass
        raise LeastPrivilegeError(
            "the start-up check could not read the function catalogue it compares "
            f"({type(exc).__name__}): refusing to start rather than pass unchecked"
        ) from exc
    seen: dict[str, int] = {}
    for row in rows:
        if row.function in PINNED_DEFINER_FUNCTION_MD5:
            seen[row.function] = seen.get(row.function, 0) + 1
    for name, count in seen.items():
        if count > 1:
            raise LeastPrivilegeError(
                f"{name}() is defined {count} times (an overload, or a copy in another schema): "
                f"it must be the only function of its name; restore it by re-running migration "
                f"{_DEFINER_MIGRATION[name]}"
            )
    for row in rows:
        pinned = PINNED_DEFINER_FUNCTION_MD5.get(row.function)
        if pinned is None:
            raise LeastPrivilegeError(
                f"{row.schema}.{row.function}({row.args}) is a SECURITY DEFINER function no "
                "migration pinned: a new elevation path"
            )
        migration = _DEFINER_MIGRATION[row.function]
        if (row.schema, row.args) != _DEFINER_IDENTITY[row.function]:
            raise LeastPrivilegeError(
                f"definer function {row.schema}.{row.function}({row.args}) is not the pinned "
                f"one (the pinned one is {_DEFINER_IDENTITY[row.function]}); restore it by "
                f"re-running migration {migration}"
            )
        if not row.owner_is_table_owner or row.owner == _APPLICATION_ROLE:
            raise LeastPrivilegeError(
                f"definer function {row.function}() is owned by {row.owner!r}, not by the owner "
                f"of the blobs table; restore it by re-running migration {migration}"
            )
        expected_acl = {f"{row.owner}:EXECUTE:false", f"{_APPLICATION_ROLE}:EXECUTE:false"}
        if set(row.acl or []) != expected_acl:
            raise LeastPrivilegeError(
                f"definer function {row.function}() has the privileges {sorted(row.acl or [])!r}, "
                f"not exactly {sorted(expected_acl)!r} (EXECUTE for its owner and the application "
                f"role only, PUBLIC revoked); restore it by re-running migration {migration}"
            )
        if pinned != row.body_md5:
            raise LeastPrivilegeError(
                f"definer function {row.function}() has a body that is not the pinned one "
                f"(replaced, or not pinned); restore it by re-running migration {migration}"
            )
        if list(row.config or []) != [_DEFINER_SEARCH_PATH]:
            raise LeastPrivilegeError(
                f"definer function {row.function}() does not run with the pinned search_path "
                f"({_DEFINER_SEARCH_PATH!r}); it holds {list(row.config or [])!r}; restore it "
                f"by re-running migration {migration}"
            )
