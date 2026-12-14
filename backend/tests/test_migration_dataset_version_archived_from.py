"""`2d23ba9833c0`: the back-fill of `archived_from`, the owner-only exception, the round trip.

`01` FR-53 as amended 2026-12-14. Each test migrates a scratch database to the revision before
(`b3e5d81c4a27`), where an archived Dataset Version has no `archived_from` and the guard does not
fire on `INSERT`, seeds archived versions with their Audit Events, and upgrades. That is the only
place an archived row with no recorded prior status exists: at the head the guard records it at
the move, and refuses a row born archived.

* **The back-fill** reads the version's own `dataset_version.archived` event exactly: one event,
  a `before.status` the guard accepts, and a `validated` that agrees with the row's report.
  Everything else stays NULL, which does not hold. The printed counts are asserted.
* **The exception** the back-fill runs through: on an archived row, `archived_from` from NULL to
  a value, with no other column changing, by the table's owner only. The guard is never
  disabled.
* **The round trip**: the guard's `md5(prosrc)` is the new pin after the upgrade, the previous
  pin after the downgrade (the function restored byte for byte), and the new pin again.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import pathlib
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import ModuleType
from uuid import UUID

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.db.immutability import PINNED_GUARD_FUNCTION_MD5
from app.db.session import Database
from model_schema import ActorKind, JobSource, Principal, new_uuid7

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_REVISION = "2d23ba9833c0"
_PREVIOUS_REVISION = "b3e5d81c4a27"
_GUARD = "dataset_versions_snapshot_guard"
#: The guard's `md5(prosrc)` at `a4d1f08c3b97` .. `b3e5d81c4a27`, the pin before this revision.
_PREVIOUS_GUARD_MD5 = "3f3dd1ac44588b1f4c2e9d88154cb476"

_INSERT_VERSION = """
INSERT INTO dataset_versions (id, slug, workspace_id, dataset_id, version, status, kind, tables,
    library_versions, labels, schema_version, currency, created_by, validation_report_id,
    archived_at)
VALUES (:id, :slug, :ws, gen_random_uuid(), 1, 'archived', 'ingested', CAST('[]' AS jsonb),
    CAST('{}' AS jsonb), CAST('{}' AS jsonb), 1, 'GBP', gen_random_uuid(), :report, now())
"""

_INSERT_EVENT = """
INSERT INTO audit_events
    (id, workspace_id, actor, source, action, entity_ref, before, event_hash, sequence, at)
VALUES
    (:id, :ws, CAST(:actor AS jsonb), CAST(:source AS job_source), 'dataset_version.archived',
     :entity_ref, CAST(:before AS jsonb), :event_hash, :sequence, :at)
"""

#: `slug: (prior statuses of its archived events, names a report, expected archived_from)`.
_CASES: dict[str, tuple[tuple[str, ...], bool, str | None]] = {
    "from-validated": (("validated",), True, "validated"),
    "from-draft": (("draft",), False, "draft"),
    "from-failed": (("failed",), False, "failed"),
    "returned-with-report": (("draft",), True, "draft"),
    "no-event": ((), False, None),
    "two-events": (("validated", "validated"), True, None),
    "validated-without-report": (("validated",), False, None),
    "from-validating": (("validating",), False, None),
}
#: A version whose only event names ANOTHER version (`@2`): it resolves nothing.
_OTHER_VERSION = "other-versions-event"


@pytest_asyncio.fixture
async def scratch_database(owner_database: Database) -> AsyncIterator[str]:
    """A throwaway database with no migrations applied, dropped on the way out."""
    admin_url = owner_database.engine.url
    name = f"gip_scratch_{secrets.token_hex(6)}"
    engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL not reachable at {admin_url.database}: {type(exc).__name__}")
    try:
        yield admin_url.set(database=name).render_as_string(hide_password=False)
    finally:
        async with engine.connect() as conn:
            await conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        await engine.dispose()


def _alembic_config() -> Config:
    cfg = Config(str(_REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO_ROOT / "backend" / "migrations"))
    cfg.set_main_option("prepend_sys_path", str(_REPO_ROOT / "backend" / "src"))
    return cfg


async def _migrate(cfg: Config, direction: str, revision: str) -> None:
    """`env.py` calls `asyncio.run` at import: run alembic on a thread with no loop."""
    step = command.upgrade if direction == "up" else command.downgrade
    await asyncio.to_thread(step, cfg, revision)


async def _seed(engine: AsyncEngine) -> dict[str, UUID]:
    """The `_CASES` versions, archived, each with its events, at `b3e5d81c4a27`."""
    ws = new_uuid7()
    actor = json.dumps(
        Principal(kind=ActorKind.USER, id=new_uuid7(), display="a.actuary@example").model_dump(
            mode="json"
        )
    )
    ids: dict[str, UUID] = {}
    sequence = 0
    async with engine.begin() as conn:
        seeded = {**_CASES, _OTHER_VERSION: (("validated",), True, None)}
        for slug, (priors, report, _) in seeded.items():
            ids[slug] = new_uuid7()
            await conn.execute(
                text(_INSERT_VERSION),
                {
                    "id": ids[slug],
                    "slug": slug,
                    "ws": ws,
                    "report": new_uuid7() if report else None,
                },
            )
            for prior in priors:
                sequence += 1
                version = 2 if slug == _OTHER_VERSION else 1
                await conn.execute(
                    text(_INSERT_EVENT),
                    {
                        "id": new_uuid7(),
                        "ws": ws,
                        "actor": actor,
                        "source": JobSource.API.value,
                        "entity_ref": f"dataset_version:{slug}@{version}",
                        "before": json.dumps({"status": prior}),
                        "event_hash": f"sha256:{secrets.token_hex(32)}",
                        "sequence": sequence,
                        "at": datetime.now(UTC),
                    },
                )
    return ids


async def _guard_md5(engine: AsyncEngine) -> str:
    async with engine.connect() as conn:
        return (
            await conn.execute(
                text("SELECT md5(prosrc) FROM pg_proc WHERE proname = :name"), {"name": _GUARD}
            )
        ).scalar_one()


async def _attempt(engine: AsyncEngine, sql: str, params: dict) -> DBAPIError | None:
    """Run one statement and commit it; return the database's refusal, if any."""
    try:
        async with engine.begin() as conn:
            await conn.execute(text(sql), params)
    except DBAPIError as refused:
        return refused
    return None


def _refused_by_the_guard(refused: DBAPIError | None, what: str) -> None:
    assert refused is not None, f"DID NOT RAISE: {what}"
    assert getattr(refused.orig, "sqlstate", None) == "42501", f"{what}: {refused}"
    # 42501 is also a missing grant: the guard's own message is what makes it the guard's.
    assert "an archived version takes no UPDATE" in str(refused), f"{what}: {refused}"


@pytest.mark.req("FR-53")
async def test_the_back_fill_reads_each_archived_event_exactly(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each case lands on its stated value, and the upgrade prints both counts and each NULL."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _migrate(cfg, "up", _PREVIOUS_REVISION)
    engine = create_async_engine(scratch_database)
    try:
        ids = await _seed(engine)
        capsys.readouterr()
        await _migrate(cfg, "up", _REVISION)
        printed = capsys.readouterr().out
        async with engine.connect() as conn:
            recorded = dict(
                (await conn.execute(text("SELECT slug, archived_from FROM dataset_versions"))).all()
            )
    finally:
        await engine.dispose()
    expected = {slug: value for slug, (_, _, value) in _CASES.items()} | {_OTHER_VERSION: None}
    assert recorded == expected
    left_null = sorted(slug for slug, value in expected.items() if value is None)
    filled = len(expected) - len(left_null)
    assert f"dataset_versions archived_from back-filled: {filled}\n" in printed
    assert (
        f"dataset_versions archived with archived_from NULL (not holding): {len(left_null)}\n"
        in printed
    )
    for slug in left_null:
        assert f"  dataset_version:{slug}@1 ({ids[slug]})\n" in printed


@pytest.mark.req("FR-53")
async def test_only_the_owner_back_fills_and_only_once(
    scratch_database: str, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard's one exception, on rows the back-fill left NULL:

    * the application's role, the back-fill's own `UPDATE`: refused;
    * the owner, NULL to a value: applied, once;
    * the owner, that value to another: refused;
    * the owner, NULL to a value with another column in the same `UPDATE`: refused.
    """
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _migrate(cfg, "up", _PREVIOUS_REVISION)
    owner = create_async_engine(scratch_database)
    application = create_async_engine(
        database.engine.url.set(database=owner.url.database).render_as_string(hide_password=False)
    )
    back_fill = "UPDATE dataset_versions SET archived_from = :value WHERE id = :id"
    try:
        ids = await _seed(owner)
        await _migrate(cfg, "up", _REVISION)
        no_event, two_events = {"id": ids["no-event"]}, {"id": ids["two-events"]}

        _refused_by_the_guard(
            await _attempt(application, back_fill, {**no_event, "value": "draft"}),
            "the application's role back-filling archived_from",
        )
        assert await _attempt(owner, back_fill, {**no_event, "value": "draft"}) is None
        _refused_by_the_guard(
            await _attempt(owner, back_fill, {**no_event, "value": "failed"}),
            "the owner changing a recorded archived_from",
        )
        _refused_by_the_guard(
            await _attempt(
                owner,
                "UPDATE dataset_versions SET archived_from = 'draft', updated_at = now() "
                "WHERE id = :id",
                two_events,
            ),
            "the owner back-filling archived_from with another column",
        )
        async with owner.connect() as conn:
            values = dict(
                (
                    await conn.execute(
                        text("SELECT id, archived_from FROM dataset_versions WHERE id IN (:a, :b)"),
                        {"a": ids["no-event"], "b": ids["two-events"]},
                    )
                ).all()
            )
        assert values == {ids["no-event"]: "draft", ids["two-events"]: None}
    finally:
        await application.dispose()
        await owner.dispose()


@pytest.mark.req("FR-53")
async def test_the_guard_round_trips_byte_for_byte(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New pin after the upgrade, the previous pin and trigger events after the downgrade (and
    no column), the new pin again after a second upgrade."""
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    engine = create_async_engine(scratch_database)
    events = text(
        "SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t "
        "WHERE t.tgrelid = 'dataset_versions'::regclass AND t.tgname = :name"
    )
    try:
        await _migrate(cfg, "up", _PREVIOUS_REVISION)
        assert await _guard_md5(engine) == _PREVIOUS_GUARD_MD5
        await _migrate(cfg, "up", _REVISION)
        assert await _guard_md5(engine) == PINNED_GUARD_FUNCTION_MD5[_GUARD]
        async with engine.connect() as conn:
            assert (
                "BEFORE INSERT OR DELETE OR UPDATE"
                in (await conn.execute(events, {"name": _GUARD})).scalar_one()
            )

        await _migrate(cfg, "down", _PREVIOUS_REVISION)
        assert await _guard_md5(engine) == _PREVIOUS_GUARD_MD5
        async with engine.connect() as conn:
            assert (
                "BEFORE DELETE OR UPDATE"
                in (await conn.execute(events, {"name": _GUARD})).scalar_one()
            )
            with pytest.raises(DBAPIError, match="archived_from"):
                await conn.execute(text("SELECT archived_from FROM dataset_versions"))

        await _migrate(cfg, "up", _REVISION)
        assert await _guard_md5(engine) == PINNED_GUARD_FUNCTION_MD5[_GUARD]
    finally:
        await engine.dispose()


_DRAFT = _INSERT_VERSION.replace("1, 'archived', 'ingested'", "1, 'draft', 'ingested'").replace(
    ":report, now())", "NULL, NULL)"
)
_WITH_ARCHIVED_FROM = _DRAFT.replace("archived_at)", "archived_at, archived_from)").replace(
    "NULL, NULL)", "NULL, NULL, 'validated')"
)
_TO_ARCHIVED = "UPDATE dataset_versions SET status = 'archived', archived_at = now() WHERE id = :id"


def _refused_with(refused: DBAPIError | None, what: str) -> None:
    assert refused is not None, f"DID NOT RAISE: {what}"
    assert getattr(refused.orig, "sqlstate", None) == "42501", f"{what}: {refused}"


@pytest.mark.req("FR-53")
async def test_the_guard_records_archived_from_at_the_revision(
    scratch_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shared-copy guard cases, on this revision's own SQL (so a put-back migration reds them):

    * a row born `archived`, or born with `archived_from` set: refused by the guard;
    * the archive move records the old status;
    * the old status supplied as itself is accepted; any other supplied value is refused.
    """
    assert _DRAFT != _INSERT_VERSION
    assert _WITH_ARCHIVED_FROM != _DRAFT
    monkeypatch.setenv("GIP_MIGRATION_DATABASE_URL", scratch_database)
    cfg = _alembic_config()
    await _migrate(cfg, "up", _REVISION)
    engine = create_async_engine(scratch_database)

    def row(slug: str) -> dict:
        return {"id": new_uuid7(), "slug": slug, "ws": new_uuid7()}

    try:
        _refused_with(
            await _attempt(engine, _INSERT_VERSION, {**row("born-archived"), "report": None}),
            "INSERT of a version born archived",
        )
        _refused_with(
            await _attempt(engine, _WITH_ARCHIVED_FROM, row("born-with")),
            "INSERT of a version born with archived_from",
        )
        stamped, itself, forged = row("stamped"), row("itself"), row("forged")
        for params in (stamped, itself, forged):
            assert await _attempt(engine, _DRAFT, params) is None
        assert await _attempt(engine, _TO_ARCHIVED, stamped) is None
        assert (
            await _attempt(
                engine,
                "UPDATE dataset_versions SET status = 'archived', archived_at = now(), "
                "archived_from = 'draft' WHERE id = :id",
                itself,
            )
            is None
        )
        _refused_with(
            await _attempt(
                engine,
                "UPDATE dataset_versions SET status = 'archived', archived_at = now(), "
                "archived_from = 'validated' WHERE id = :id",
                forged,
            ),
            "a draft archived as from validated",
        )
        async with engine.connect() as conn:
            values = dict(
                (await conn.execute(text("SELECT slug, archived_from FROM dataset_versions"))).all()
            )
        assert values == {"stamped": "draft", "itself": "draft", "forged": None}
    finally:
        await engine.dispose()


def test_the_previous_guard_is_a4d1f08c3b97s_rendering_byte_for_byte() -> None:
    """DB-free: the copy `downgrade()` restores is the earlier revision's own output."""

    def load(stem: str) -> ModuleType:
        path = next((_REPO_ROOT / "backend" / "migrations" / "versions").glob(f"{stem}_*.py"))
        spec = importlib.util.spec_from_file_location(f"m_{stem}", path)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    previous = load("a4d1f08c3b97").snapshot_guard_function()
    assert previous == load(_REVISION).PREVIOUS_GUARD_FUNCTION
    body = previous.split("$fn$")[1]
    assert hashlib.md5(body.encode()).hexdigest() == _PREVIOUS_GUARD_MD5
