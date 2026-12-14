"""S1a (FD-1729, PL 8227 S1a; PL-1769 Task 3, Step 3.1): the fixtures' default flips.

`conftest_db.test_database_url()` returns the application (login-role) DSN;
`test_owner_database_url()` returns the owner's and is called only inside `conftest_db.py`;
`OWNER_FIXTURE_USERS` is a closed, labelled tuple. No `req` marker rule exception: these are
S1a evidence for FR-44, so each carries it.

NOTE for the GO: `test_conftest_db.py` (existing) asserts `test_database_url()` returns the
`GIP_TEST_DATABASE_URL` override and derives the owner URL. After the flip those cases
describe `test_owner_database_url()`; renaming their target is part of S1a-3 and is a lead
disposition (never a silent weakening). They are not edited here.

Every test is RED at `origin/main` (3cd5fcf7): `conftest_db` has no
`test_owner_database_url`, `OWNER_FIXTURE_USERS` or `owner_database`.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from backend.tests import conftest_db

_ROOT = Path(__file__).resolve().parents[2]
_LABELS = {"migration", "provisioning", "DP-22", "owner-subject", "bootstrap"}


@pytest.fixture(autouse=True)
def _clean_slate(monkeypatch: pytest.MonkeyPatch) -> None:
    conftest_db._per_worktree_test_database_url.cache_clear()
    for name in ("GIP_TEST_DATABASE_URL", "GIP_TEST_APP_DATABASE_URL", "GIP_APP_DB_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    yield
    conftest_db._per_worktree_test_database_url.cache_clear()


@pytest.mark.req("FR-44")
def test_database_url_is_the_login_role_on_the_owner_databases_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step 3.1 bullet 1: the same database, the login role's credentials, password from
    `GIP_APP_DB_PASSWORD` (default `gip_app_login`). Red at main: it returns the owner DSN.
    """
    monkeypatch.setenv(
        "GIP_TEST_DATABASE_URL", "postgresql+asyncpg://gipricing:gipricing@h:5432/wt_db"
    )
    assert (
        conftest_db.test_database_url()
        == "postgresql+asyncpg://gip_app_login:gip_app_login@h:5432/wt_db"
    )
    monkeypatch.setenv("GIP_APP_DB_PASSWORD", "non-default-pw")
    assert (
        conftest_db.test_database_url()
        == "postgresql+asyncpg://gip_app_login:non-default-pw@h:5432/wt_db"
    )


@pytest.mark.req("FR-44")
def test_app_database_url_override_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Step 3.1 ("`GIP_TEST_APP_DATABASE_URL` overrides it"). Red at main: the variable is
    not read.
    """
    monkeypatch.setenv(
        "GIP_TEST_DATABASE_URL", "postgresql+asyncpg://gipricing:gipricing@h:5432/wt_db"
    )
    monkeypatch.setenv("GIP_TEST_APP_DATABASE_URL", "postgresql+asyncpg://x:y@z/explicit")
    assert conftest_db.test_database_url() == "postgresql+asyncpg://x:y@z/explicit"


@pytest.mark.req("FR-44")
def test_owner_database_url_keeps_the_meaning_of_gip_test_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Step 3.1 bullet 2 (CI sets the owner there, unchanged). Red at main: the function
    does not exist (AttributeError).
    """
    monkeypatch.setenv(
        "GIP_TEST_DATABASE_URL", "postgresql+asyncpg://gipricing:gipricing@h:5432/wt_db"
    )
    assert (
        conftest_db.test_owner_database_url()
        == "postgresql+asyncpg://gipricing:gipricing@h:5432/wt_db"
    )


@pytest.mark.req("FR-44")
def test_owner_database_url_is_called_only_inside_conftest_db() -> None:
    """Step 3.1 ("a test asserts that `git grep -n 'test_owner_database_url(' -- backend/tests`
    hits only that file"). Red at main: zero hits, so the set of hit files is not exactly
    {conftest_db.py}.
    """
    out = subprocess.run(
        ["git", "-C", str(_ROOT), "grep", "-l", "test_owner_database_url(", "--", "backend/tests"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    own = {"backend/tests/conftest_db.py", "backend/tests/test_conftest_db_login_role.py"}
    assert set(out) - own == set()
    assert "backend/tests/conftest_db.py" in out


@pytest.mark.req("FR-44")
def test_owner_fixture_users_is_a_closed_labelled_tuple() -> None:
    """Step 3.1 (`OWNER_FIXTURE_USERS`, a closed tuple of `(node id, label, reason)`; labels
    `migration`, `provisioning`, `DP-22`, `owner-subject`, `bootstrap`; `api_settings` not
    among them). Red at main: the name is absent.
    """
    users = conftest_db.OWNER_FIXTURE_USERS
    assert isinstance(users, tuple)
    assert users
    for entry in users:
        node_id, label, reason = entry
        assert label in _LABELS, entry
        assert reason.strip(), entry
        assert "api_settings" not in node_id
        assert "api_client" not in node_id
    assert len({u[0] for u in users}) == len(users)


@pytest.mark.req("FR-44")
def test_the_owner_database_fixture_exists() -> None:
    """Step 3.1 ("a new `owner_database` fixture uses the owner's"). Red at main: absent."""
    assert hasattr(conftest_db, "owner_database")


def _src_files_naming(root: Path, *names: str) -> list[str]:
    """Every `.py` under `root` whose text contains any of `names`."""
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if any(n in p.read_text(encoding="utf-8") for n in names)
    )


_SEAM_NAMES = ("conftest_db", "seed_as_owner")


@pytest.mark.req("FR-44")
def test_the_owner_seam_exists_and_is_not_named_anywhere_in_backend_src() -> None:
    """Condition (i) of the S1a seeding-seam ruling (to-lead 2026-10-25 22:24:25 GMT): the
    owner-engine seam `conftest_db.seed_as_owner` is test-only -- nothing under
    `backend/src` names it or its module. Import-linter cannot say this: `backend` is a
    namespace package, not one of the contract's root packages.

    RED means the seam is absent (`seed_as_owner` missing from `conftest_db`); the zero-hit
    half is green by construction until a source file names the seam, which the negative
    case below proves it would notice.
    """
    assert callable(getattr(conftest_db, "seed_as_owner", None))
    assert _src_files_naming(_ROOT / "backend" / "src", *_SEAM_NAMES) == []


@pytest.mark.req("FR-44")
def test_the_seam_guard_notices_a_source_file_that_imports_the_seam(tmp_path: Path) -> None:
    """Negative case: the same scan, on a copy of `backend/src` with one injected file."""
    import shutil

    copy = tmp_path / "src"
    shutil.copytree(_ROOT / "backend" / "src", copy)
    assert _src_files_naming(copy, *_SEAM_NAMES) == []
    (copy / "app" / "injected.py").write_text(
        "from backend.tests.conftest_db import seed_as_owner\n", encoding="utf-8"
    )
    assert _src_files_naming(copy, *_SEAM_NAMES) == ["app/injected.py"]


# ---- OWNER_FIXTURE_USERS against the tests that take `owner_database`, without a database ----
#
# The `owner_database` fixture refuses an unlisted test at setup, by construction; that refusal
# stays, and it is only ever seen in a run with a database. These two checks see the same
# registry with none: an AST walk picks the files whose tests can reach `owner_database` (any
# chain of fixtures, conftest ones included) plus every file the registry names, and ONE
# collect-only subprocess on those files reports each item's node id and the fixtures pytest
# itself computed for it. Node ids are pytest's own, parametrised ids included, so the registry
# is compared with exactly what a run would see. A dynamic `request.getfixturevalue(<variable>)`
# is invisible to both the walk and the collection; the fixture's refusal still holds it.

_OWNER_FIXTURE = "owner_database"
#: Environment names the collection must not see: every database, Redis or service URL, libpq's
#: own variables, and options a caller's pytest run could pass through.
_SERVICE_ENV = re.compile(r"DATABASE|REDIS|DSN|_URL$|^PG|^PYTEST_ADDOPTS$")
_COLLECT_FLAGS = ("--collect-only", "-q", "-p", "no:cacheprovider", "-p", "no:xdist")
_COLLECTOR = "backend.tests.owner_registry_collector"
#: `backend/tests/conftest.py` ends any run whose Redis URL is unset (it would default to
#: database 0), so the collection gets one that reaches nothing: a scratch database number on a
#: port where no server listens. Collection opens no connection; this keeps it so if one did.
_UNREACHABLE_REDIS = "redis://127.0.0.1:1/12"


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


class _Module:
    """One walk of a module: its fixtures `(name, parameter names, autouse)`, every parameter
    name of any function in it, and every string constant (a `usefixtures` or a literal
    `getfixturevalue` argument)."""

    def __init__(self, tree: ast.Module) -> None:
        self.fixtures: list[tuple[str, set[str], bool]] = []
        self.params: set[str] = set()
        self.strings: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.strings.add(node.value)
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            self.params |= params
            for deco in node.decorator_list:
                if not _dotted(deco).endswith("fixture"):
                    continue
                kw = {k.arg: k.value for k in deco.keywords} if isinstance(deco, ast.Call) else {}
                name, autouse = kw.get("name"), kw.get("autouse")
                self.fixtures.append(
                    (
                        name.value if isinstance(name, ast.Constant) else node.name,
                        params,
                        isinstance(autouse, ast.Constant) and autouse.value is True,
                    )
                )


def _owner_candidate_files(tests: Path, registry_files: set[str]) -> list[str]:
    """Every test file under `tests` that can reach `owner_database`, plus `registry_files`
    (repository-relative). Over-inclusive by design: the collection decides."""
    root = tests.parents[1]
    mods = {p: _Module(ast.parse(p.read_text(encoding="utf-8"))) for p in tests.rglob("*.py")}
    fixtures = [f for m in mods.values() for f in m.fixtures]
    reach = {_OWNER_FIXTURE}
    grew = True
    while grew:
        before = len(reach)
        reach |= {name for name, params, _ in fixtures if params & reach}
        grew = len(reach) != before
    files = {f for f in registry_files if (root / f).is_file()}
    for path, mod in mods.items():
        if any(auto and name in reach for name, _, auto in mod.fixtures):
            # an autouse fixture reaching the owner: every test beside and below it
            files |= {q.relative_to(root).as_posix() for q in path.parent.rglob("test_*.py")}
        elif path.name.startswith("test_") and (mod.params | mod.strings) & reach:
            files.add(path.relative_to(root).as_posix())
    return sorted(files)


def _collection_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not _SERVICE_ENV.search(k)}


def _collection_command(files: list[str], out: Path) -> tuple[list[str], dict[str, str]]:
    env = _collection_env()
    env["GIP_REDIS_URL"] = _UNREACHABLE_REDIS
    env["OWNER_REGISTRY_COLLECT_OUT"] = str(out)
    return [sys.executable, "-m", "pytest", *_COLLECT_FLAGS, "-p", _COLLECTOR, *files], env


def _collect(root: Path, files: list[str], out: Path) -> dict[str, set[str]]:
    """Node id -> fixtures, by a collect-only subprocess at `root`, with no service in reach."""
    cmd, env = _collection_command(files, out)
    done = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
    return {i["nodeid"]: set(i["fixturenames"]) for i in json.loads(out.read_text("utf-8"))}


def find_owner_registry_problems(
    root: Path, registry: tuple[tuple[str, str, str], ...], out: Path
) -> tuple[list[str], list[str]]:
    """`(unregistered, stale)`: collected tests taking `owner_database` that the registry does
    not list, and registry node ids that name no collected test (a missing file included)."""
    listed = [node_id for node_id, _, _ in registry]
    files = _owner_candidate_files(root / "backend" / "tests", {n.split("::")[0] for n in listed})
    items = _collect(root, files, out)
    unregistered = sorted(n for n, fx in items.items() if _OWNER_FIXTURE in fx and n not in listed)
    stale = sorted(n for n in listed if n not in items)
    return unregistered, stale


@pytest.fixture(scope="module")
def owner_registry_problems(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[list[str], list[str]]:
    out = tmp_path_factory.mktemp("owner-registry") / "items.json"
    return find_owner_registry_problems(_ROOT, conftest_db.OWNER_FIXTURE_USERS, out)


@pytest.mark.req("FR-44")
def test_every_test_that_takes_owner_database_is_in_owner_fixture_users(
    owner_registry_problems: tuple[list[str], list[str]],
) -> None:
    """The registry is complete: a test reaching `owner_database`, directly or through any
    fixture, is listed. Without a database, so a missing entry is not first seen as a setup
    failure in a database run."""
    unregistered, _ = owner_registry_problems
    assert unregistered == [], (
        "these tests take owner_database but are not in OWNER_FIXTURE_USERS "
        f"(backend/tests/conftest_db.py): {unregistered}"
    )


@pytest.mark.req("FR-44")
def test_every_owner_fixture_users_entry_names_a_test_that_exists(
    owner_registry_problems: tuple[list[str], list[str]],
) -> None:
    """The registry is current: every node id it lists is one pytest collects, parametrised ids
    as pytest writes them. A renamed, re-parametrised or removed test leaves a stale entry."""
    _, stale = owner_registry_problems
    assert stale == [], f"OWNER_FIXTURE_USERS names node ids that no test has: {stale}"


@pytest.mark.req("FR-44")
def test_the_registry_collection_reaches_no_service_and_writes_no_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The collection's environment carries no database, Redis or service URL from the caller,
    its Redis URL reaches no server, and it runs collect-only, without the cache and without
    xdist."""
    for name, value in {
        "GIP_TEST_DATABASE_URL": "postgresql+asyncpg://o:o@h/db",
        "GIP_TEST_APP_DATABASE_URL": "postgresql+asyncpg://a:a@h/db",
        "GIP_MIGRATION_DATABASE_URL": "postgresql+asyncpg://m:m@h/db",
        "GIP_DATABASE_URL": "postgresql+asyncpg://p:p@h/db",
        "GIP_REDIS_URL": "redis://localhost:6379/12",
        "GIP_BLOB_ENDPOINT_URL": "http://localhost:9000",
        "PGHOST": "localhost",
        "PYTEST_ADDOPTS": "-p xdist",
    }.items():
        monkeypatch.setenv(name, value)
    cmd, env = _collection_command(["backend/tests/test_audit.py"], tmp_path / "items.json")
    assert [k for k in env if _SERVICE_ENV.search(k)] == ["GIP_REDIS_URL"]
    assert env["GIP_REDIS_URL"] == _UNREACHABLE_REDIS
    assert "PGHOST" not in env
    assert "PYTEST_ADDOPTS" not in env
    assert cmd[1:4] == ["-m", "pytest", "--collect-only"]
    assert cmd[5:7] == ["-p", "no:cacheprovider"]
    assert cmd[7:9] == ["-p", "no:xdist"]
