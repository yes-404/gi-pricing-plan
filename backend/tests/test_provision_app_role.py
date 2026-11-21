"""S1a (FD-1729, PL 8227 S1a; PL-1769 Task 1, Steps 1.1 and 1.2): the application's login
role is provisioned by `deploy/postgres/app-login-role.sql` and `scripts/provision-app-role.py`.

DB-free by design: the SQL file is read as text, the verifier is checked against the
RFC 7677 vector, and the script's refusals fire before it connects. The convergence proof
(applied twice, attributes reset) is a DB-window act in S1a's `LG-`, not a test here.
*(Amended 2026-10-26, SL-1962, FD-1951: the module is DB-backed from S1c, for the last test
only, which plants a state as the owner in a rolled-back transaction and applies the SQL file
over it.)*

**Interface drafted here, to be ratified at the GO** (the plan fixes behaviour, not names):
`scripts/provision-app-role.py` exposes `scram_sha256_verifier(password, *, salt,
iterations=4096) -> str`; its CLI reads `GIP_MIGRATION_DATABASE_URL` and
`GIP_APP_DB_PASSWORD` and takes `--allow-default-password`.

Every test is RED at `origin/main` (3cd5fcf7): neither the script nor the SQL file exists.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import asyncpg
import pytest
from sqlalchemy import text

from app.db.session import Database

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "provision-app-role.py"
_SQL = _ROOT / "deploy" / "postgres" / "app-login-role.sql"

#: Roles are cluster-wide in PostgreSQL, so a case that alters, grants or creates a role does so
#: on the live `gip_app` and `gip_app_login` of whatever server it connects to, even inside a
#: rolled-back transaction (#1760). Such a case runs only where the cluster is a throwaway one,
#: declared by `GIP_TEST_ROLE_CLUSTER_ISOLATED=1` and nothing else: `CI=true` does not declare
#: it (#1760 S6b, D3). The CI workflow's `Tests` step sets the flag, and so does any run on a
#: throwaway cluster of one's own. Anywhere else the case skips with this one reason, and
#: `test_a_role_mutating_case_skips_only_for_the_isolation_reason` pins it.
ROLE_CLUSTER_SKIP_REASON = (
    "role-mutating case: runs only on an isolated cluster (GIP_TEST_ROLE_CLUSTER_ISOLATED=1); "
    "roles are cluster-wide"
)


def _role_cluster_isolated(environ: Mapping[str, str]) -> bool:
    """The flag alone declares a throwaway cluster."""
    return environ.get("GIP_TEST_ROLE_CLUSTER_ISOLATED") == "1"


_ROLE_CLUSTER_ISOLATED = _role_cluster_isolated(os.environ)
requires_isolated_role_cluster = pytest.mark.skipif(
    not _ROLE_CLUSTER_ISOLATED, reason=ROLE_CLUSTER_SKIP_REASON
)

# RFC 7677 §3 example exchange (user "user", password "pencil").
_SALT = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
_AUTH_MESSAGE = (
    b"n=user,r=rOprNGfwEbeRWgbNEkqO,"
    b"r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0,s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096,"
    b"c=biws,r=rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
)
_SERVER_SIGNATURE = "6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("_provision_app_role", _SCRIPT)
    assert _SCRIPT.is_file(), f"{_SCRIPT} does not exist"
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_script(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("GIP_")}
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        env={**base, **env},
        timeout=60,
        check=False,
    )


@pytest.mark.req("FR-44")
def test_the_scram_verifier_matches_the_rfc_7677_vector() -> None:
    """Plan step 1.2 (R8). Red at main: `scripts/provision-app-role.py` is absent, so the
    load fails. Proves the verifier's keys: its ServerKey must reproduce the RFC's
    ServerSignature, and its StoredKey must be the SHA-256 of a ClientKey derived the same way.
    """
    verifier = _load_script().scram_sha256_verifier("pencil", salt=_SALT, iterations=4096)
    head, keys = verifier.split("$", 2)[0], verifier.split("$", 2)[2]
    iterations_salt = verifier.split("$", 2)[1]
    assert head == "SCRAM-SHA-256"
    assert iterations_salt == f"4096:{base64.b64encode(_SALT).decode()}"
    stored_b64, server_b64 = keys.split(":")
    signature = hmac.new(base64.b64decode(server_b64), _AUTH_MESSAGE, hashlib.sha256).digest()
    assert base64.b64encode(signature).decode() == _SERVER_SIGNATURE
    salted = hashlib.pbkdf2_hmac("sha256", b"pencil", _SALT, 4096)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    assert base64.b64decode(stored_b64) == hashlib.sha256(client_key).digest()


@pytest.mark.req("FR-44")
def test_the_verifier_salt_is_random_per_call() -> None:
    """Plan step 1.2 ("a random 16-byte salt"). Red at main: script absent."""
    script = _load_script()
    first = script.scram_sha256_verifier("pencil")
    second = script.scram_sha256_verifier("pencil")
    assert first != second
    assert len(base64.b64decode(first.split("$")[1].split(":")[1])) == 16


@pytest.mark.req("FR-44")
def test_the_script_refuses_the_default_password_without_the_flag() -> None:
    """Plan step 1.2 (R8: "refuses the default unless --allow-default-password").
    Red at main: script absent, so the interpreter exits 2 with "can't open file" and the
    asserted refusal message is not on stderr. The refusal must fire before any connection
    (the DSN here points at a closed port), and name the flag.
    """
    done = _run_script(
        GIP_MIGRATION_DATABASE_URL="postgresql+asyncpg://owner:owner@127.0.0.1:1/none",
        GIP_APP_DB_PASSWORD="gip_app_login",
    )
    assert done.returncode != 0
    assert "--allow-default-password" in done.stderr
    assert "gip_app_login" not in done.stdout.replace("--allow-default-password", "")


@pytest.mark.req("FR-44")
def test_the_script_refuses_when_the_migration_dsn_is_unset_and_leaks_no_secret() -> None:
    """Plan step 1.2 and Task 2 (the owner DSN is the only one it connects with, and the
    password never appears in output). Red at main: script absent.
    """
    secret = "s3cret-not-a-default-9f2c"
    done = _run_script("--allow-default-password", GIP_APP_DB_PASSWORD=secret)
    assert done.returncode != 0
    assert "GIP_MIGRATION_DATABASE_URL" in done.stderr
    assert secret not in done.stdout + done.stderr


@pytest.mark.req("FR-44")
def test_the_login_role_sql_converges_and_carries_no_password() -> None:
    """Plan step 1.1 (R7: "Converge, not only create"). Red at main: the file is absent."""
    sql = _SQL.read_text(encoding="utf-8")
    flat = " ".join(sql.split()).upper()
    assert "CREATE ROLE GIP_APP NOLOGIN" in flat
    assert "CREATE ROLE GIP_APP_LOGIN LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE" in flat
    assert (
        "ALTER ROLE GIP_APP_LOGIN LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION"
        " NOBYPASSRLS INHERIT" in flat
    )
    assert "GRANT GIP_APP TO GIP_APP_LOGIN" in flat
    assert "PASSWORD" not in flat
    assert "SUPERUSER;" not in flat.replace("NOSUPERUSER", "")


@pytest.mark.req("FR-44")
def test_compose_mounts_the_login_role_sql_for_fresh_volumes() -> None:
    """Plan step 1.2 (initdb mount). Red at main: `docker-compose.yml` has no such mount."""
    compose = (_ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert (
        "./postgres/app-login-role.sql:/docker-entrypoint-initdb.d/10-app-login-role.sql:ro"
        in compose
    )


#: `{case id: (state the owner plants, a probe over the state after the SQL file, the value the
#: probe must return)}`. The SQL file is applied over the planted state, in one rolled-back
#: transaction, exactly as `provision-app-role.py` applies it.
_CONVERGENCE: dict[str, tuple[str, str, object]] = {
    "b1_gip_app_attributes": (
        "ALTER ROLE gip_app CREATEROLE CREATEDB REPLICATION",
        "SELECT rolcreaterole OR rolcreatedb OR rolreplication FROM pg_roles "
        "WHERE rolname = 'gip_app'",
        False,
    ),
    "b2_membership_options": (
        "REVOKE gip_app FROM gip_app_login; "
        "GRANT gip_app TO gip_app_login WITH INHERIT FALSE, SET TRUE",
        "SELECT inherit_option AND NOT set_option AND NOT admin_option FROM pg_auth_members "
        "WHERE roleid = 'gip_app'::regrole AND member = 'gip_app_login'::regrole",
        True,
    ),
    "m4_role_settings": (
        "ALTER ROLE gip_app_login SET search_path = shadow, public",
        "SELECT count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
        "WHERE r.rolname IN ('gip_app', 'gip_app_login') AND s.setdatabase = 0",
        0,
    ),
    "m4b_database_role_settings": (
        "DO $p$ BEGIN EXECUTE format("
        "'ALTER ROLE gip_app_login IN DATABASE %I SET search_path = shadow, public', "
        "current_database()); END $p$",
        "SELECT count(*) FROM pg_db_role_setting s JOIN pg_roles r ON r.oid = s.setrole "
        "WHERE r.rolname IN ('gip_app', 'gip_app_login') AND s.setdatabase <> 0",
        0,
    ),
    # #1760: the provisioner revokes every other membership held by the two roles. Each plant is a
    # plain NOLOGIN role that `P_OWN` would not refuse, so only the provisioner can remove it.
    "m5_extra_membership_of_login": (
        "CREATE ROLE gip_scratch_s6a NOLOGIN; GRANT gip_scratch_s6a TO gip_app_login",
        "SELECT count(*) FROM pg_auth_members "
        "WHERE member = 'gip_app_login'::regrole AND roleid <> 'gip_app'::regrole",
        0,
    ),
    "m5b_extra_membership_of_app": (
        "CREATE ROLE gip_scratch_s6b NOLOGIN; GRANT gip_scratch_s6b TO gip_app",
        "SELECT count(*) FROM pg_auth_members WHERE member = 'gip_app'::regrole",
        0,
    ),
    # Membership rows are per grantor: a plain REVOKE removes only the current role's grant, so
    # this plant is granted BY another role and only `REVOKE ... GRANTED BY` removes it.
    "m5c_other_grantor": (
        "CREATE ROLE gip_scratch_s6c NOLOGIN; CREATE ROLE gip_scratch_s6g NOLOGIN; "
        "GRANT gip_scratch_s6c TO gip_scratch_s6g WITH ADMIN OPTION; "
        "GRANT gip_scratch_s6c TO gip_app_login GRANTED BY gip_scratch_s6g",
        "SELECT count(*) FROM pg_auth_members "
        "WHERE member = 'gip_app_login'::regrole AND roleid <> 'gip_app'::regrole",
        0,
    ),
    # The intended membership survives the strip, once, with its options, beside the extras.
    "m5d_intended_membership_survives": (
        "CREATE ROLE gip_scratch_s6d NOLOGIN; GRANT gip_scratch_s6d TO gip_app_login",
        "SELECT count(*) FROM pg_auth_members WHERE roleid = 'gip_app'::regrole "
        "AND member = 'gip_app_login'::regrole "
        "AND inherit_option AND NOT set_option AND NOT admin_option",
        1,
    ),
    # #1760 S6b: the pair is revoked from EVERY grantor before the one GRANT, so a second
    # grantor's row of the intended pair (ADMIN + SET) cannot survive beside it.
    "m5e_second_grantor_of_the_intended_pair": (
        "CREATE ROLE gip_scratch_s6h NOLOGIN; "
        "GRANT gip_app TO gip_scratch_s6h WITH ADMIN OPTION; "
        "GRANT gip_app TO gip_app_login WITH ADMIN OPTION, INHERIT TRUE, SET TRUE "
        "GRANTED BY gip_scratch_s6h",
        "SELECT count(*) FROM pg_auth_members "
        "WHERE roleid = 'gip_app'::regrole AND member = 'gip_app_login'::regrole",
        1,
    ),
    # ADMIN OPTION on the provisioner's own row is cleared too: the revoke-then-GRANT rewrites it.
    "m5f_admin_option_on_the_provisioners_own_row": (
        "GRANT gip_app TO gip_app_login WITH ADMIN OPTION",
        "SELECT bool_or(admin_option) FROM pg_auth_members "
        "WHERE roleid = 'gip_app'::regrole AND member = 'gip_app_login'::regrole",
        False,
    ),
}


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
@pytest.mark.parametrize("case", list(_CONVERGENCE))
async def test_the_login_role_sql_converges_a_planted_state(
    owner_database: Database, case: str
) -> None:
    """S1c (FD-1951): a pre-existing `gip_app` with CREATEROLE, CREATEDB or REPLICATION, a
    membership with other options, and role settings (role-wide or per-database) are all
    reset by the SQL file. The file is applied with the raw driver connection's `execute()`
    (simple protocol, as `provision-app-role.py` does): a `text()` cannot carry a `DO` block
    and several statements."""
    plant, probe, expected = _CONVERGENCE[case]
    async with owner_database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(text("SELECT 1"))  # opens the transaction on the driver
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            assert driver is not None
            await driver.execute(plant)
            await driver.execute(_SQL.read_text(encoding="utf-8"))
            assert (await connection.execute(text(probe))).scalar_one() == expected
        finally:
            await transaction.rollback()


@pytest.mark.req("FR-44")
def test_the_provisioner_names_the_role_pair_when_it_cannot_revoke() -> None:
    """#1760, Q1 (a): a membership the provisioning role may not revoke fails the run loudly,
    naming the role pair and never a value. The refusal cannot be planted when the test
    database's owner is a superuser (it may revoke anything), so the file's text is pinned."""
    sql = _SQL.read_text(encoding="utf-8")
    assert "insufficient_privilege" in sql
    assert "dependent_objects_still_exist" in sql
    assert "GRANTED BY" in sql
    assert "RAISE EXCEPTION" in sql
    assert "cannot revoke membership of role % in role %" in sql
    assert "CASCADE" not in sql.upper().replace("NEVER CASCADE", "")


async def _apply_over(owner_database: Database, plant: str, sql: str | None = None) -> None:
    """Plant a state as the owner, apply the SQL file (or `sql`, a piece of it) over it as
    `provision-app-role.py` does, in one transaction that is always rolled back. Raises what the
    SQL raises."""
    async with owner_database.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(text("SELECT 1"))  # opens the transaction on the driver
            raw = await connection.get_raw_connection()
            driver = raw.driver_connection
            assert driver is not None
            await driver.execute(plant)
            await driver.execute(sql if sql is not None else _SQL.read_text(encoding="utf-8"))
        finally:
            await transaction.rollback()


#: `{case id: (state the owner plants, whether the end-state assertion must raise)}`.
_ASSERTION_STATES: dict[str, tuple[str, bool]] = {
    "two_rows": (
        "CREATE ROLE gip_scratch_s6k NOLOGIN; "
        "GRANT gip_app TO gip_scratch_s6k WITH ADMIN OPTION; "
        "GRANT gip_app TO gip_app_login WITH ADMIN OPTION, INHERIT TRUE, SET TRUE "
        "GRANTED BY gip_scratch_s6k",
        True,
    ),
    "admin_option": ("GRANT gip_app TO gip_app_login WITH ADMIN OPTION", True),
    "set_option": ("GRANT gip_app TO gip_app_login WITH SET TRUE", True),
    "no_row": ("REVOKE gip_app FROM gip_app_login", True),
    "the_intended_row": (
        "REVOKE gip_app FROM gip_app_login; "
        "GRANT gip_app TO gip_app_login WITH INHERIT TRUE, SET FALSE",
        False,
    ),
}


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
@pytest.mark.parametrize("case", list(_ASSERTION_STATES))
async def test_the_final_assertion_judges_the_end_state(
    owner_database: Database, case: str
) -> None:
    """#1760 S6b: the file's last block, run ALONE over a planted state, raises unless the pair
    holds exactly one INHERIT-only row. Run as part of the whole file the assertion cannot be
    seen to fail, because the revoke loop and the GRANT before it have already made the state
    right; alone, it is shown to fail on a second row, on ADMIN OPTION, on SET and on no row."""
    sql = _SQL.read_text(encoding="utf-8")
    assertion = "DO $do$" + sql.rsplit("DO $do$", 1)[1]
    assert "exactly one INHERIT-only row" in assertion
    assert "GRANT " not in assertion  # the block only judges
    assert "REVOKE" not in assertion
    plant, must_raise = _ASSERTION_STATES[case]
    if not must_raise:
        await _apply_over(owner_database, plant, assertion)
        return
    with pytest.raises(asyncpg.PostgresError) as raised:
        await _apply_over(owner_database, plant, assertion)
    assert raised.value.sqlstate == "P0001"
    assert "gip_app_login" in str(raised.value)
    assert "gip_app" in str(raised.value)


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
async def test_the_provisioner_names_the_role_pair_when_a_dependent_grant_blocks_the_revoke(
    owner_database: Database,
) -> None:
    """#1760 S6b, D2 (PostgreSQL's own 2BP01 `dependent privileges exist` escapes a
    42501-only handler). A role granted onward through a membership being revoked fails the
    run, naming the pair; never CASCADE."""
    plant = (
        "CREATE ROLE gip_scratch_s6r NOLOGIN; CREATE ROLE gip_scratch_s6x NOLOGIN; "
        "GRANT gip_scratch_s6r TO gip_app_login WITH ADMIN OPTION; "
        "SET ROLE gip_app_login; GRANT gip_scratch_s6r TO gip_scratch_s6x; RESET ROLE"
    )
    with pytest.raises(asyncpg.PostgresError) as raised:
        await _apply_over(owner_database, plant)
    assert raised.value.sqlstate == "P0001"
    assert "gip_app_login" in str(raised.value)
    assert "gip_scratch_s6r" in str(raised.value)


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
async def test_a_provisioner_that_is_not_a_superuser_is_refused_first(
    owner_database: Database,
) -> None:
    """#1760 S6b (a CREATEROLE role without SUPERUSER fails at the first
    ALTER ROLE, whatever the state): the file refuses it at its first statement, naming the role."""
    plant = (
        "CREATE ROLE gip_scratch_s6n LOGIN CREATEROLE NOSUPERUSER; SET ROLE gip_scratch_s6n"
    )
    with pytest.raises(asyncpg.PostgresError) as raised:
        await _apply_over(owner_database, plant)
    assert "must run as a superuser: gip_scratch_s6n is not one" in str(raised.value)


@pytest.mark.req("FR-44")
@pytest.mark.parametrize(
    ("environ", "isolated"),
    [
        ({"CI": "true"}, False),
        ({}, False),
        ({"GIP_TEST_ROLE_CLUSTER_ISOLATED": "true"}, False),
        ({"GIP_TEST_ROLE_CLUSTER_ISOLATED": "1"}, True),
        ({"CI": "true", "GIP_TEST_ROLE_CLUSTER_ISOLATED": "1"}, True),
    ],
)
def test_the_isolation_guard_is_the_flag_alone(environ: dict[str, str], isolated: bool) -> None:
    """#1760 S6b, D3: `CI=true` alone does not declare a throwaway cluster."""
    assert _role_cluster_isolated(environ) is isolated


@pytest.mark.req("FR-44")
def test_ci_sets_the_role_cluster_flag_on_the_tests_step() -> None:
    """#1760 S6b, condition 4: with the guard the flag alone, CI must set it on the `Tests`
    step, or every role-mutating case skips there."""
    workflow = (_ROOT / ".github" / "workflows" / "python.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Tests", 1)[1].split("- name:", 1)[0]
    assert 'GIP_TEST_ROLE_CLUSTER_ISOLATED: "1"' in step


@pytest.mark.req("FR-44")
def test_a_role_mutating_case_skips_only_for_the_isolation_reason() -> None:
    """#1760, Q3 (a): a role-mutating case that is not run on an isolated cluster skips with
    exactly `ROLE_CLUSTER_SKIP_REASON`, so a skip for any other cause (an unreachable server, a
    missing fixture) is not mistaken for the guard. Asserts the guard's reason and its
    condition, and that the case carries the guard."""
    assert ROLE_CLUSTER_SKIP_REASON == (
        "role-mutating case: runs only on an isolated cluster (GIP_TEST_ROLE_CLUSTER_ISOLATED=1); "
        "roles are cluster-wide"
    )
    mark = requires_isolated_role_cluster.mark
    assert mark.name == "skipif"
    assert mark.kwargs["reason"] == ROLE_CLUSTER_SKIP_REASON
    assert mark.args == (not _ROLE_CLUSTER_ISOLATED,)
    guarded = test_the_login_role_sql_converges_a_planted_state.pytestmark
    assert any(
        m.name == "skipif" and m.kwargs["reason"] == ROLE_CLUSTER_SKIP_REASON for m in guarded
    )


_DEFINER_PLANT = (
    "CREATE FUNCTION public.gip_scratch_definer() RETURNS integer LANGUAGE sql "
    "SECURITY DEFINER AS $f$ SELECT 1 $f$; "
)


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
async def test_a_security_definer_function_owned_by_another_role_fails_provisioning(
    owner_database: Database,
) -> None:
    """#1550 (c), slice 3b, #1550's condition (iv) (not #1855's): a definer function runs with
    its owner's rights, so one
    owned by a role other than the owner of `blobs` is refused by the provisioner, naming the
    function and its owner. Red before the file's check exists: the run completes."""
    plant = (
        "CREATE ROLE gip_scratch_3b NOLOGIN; "
        + _DEFINER_PLANT
        + "ALTER FUNCTION public.gip_scratch_definer() OWNER TO gip_scratch_3b"
    )
    with pytest.raises(asyncpg.PostgresError) as raised:
        await _apply_over(owner_database, plant)
    assert raised.value.sqlstate == "P0001"
    assert "gip_scratch_definer" in str(raised.value)
    assert "gip_scratch_3b" in str(raised.value)


@requires_isolated_role_cluster
@pytest.mark.req("FR-44")
async def test_a_security_definer_function_owned_by_the_table_owner_passes_provisioning(
    owner_database: Database,
) -> None:
    """The check's other side: the same function, owned by the owner of `blobs` as the migrations
    make it, does not stop provisioning."""
    await _apply_over(owner_database, _DEFINER_PLANT)
