"""#1494 / #1980: a role assignment has one writer, and the writer takes the lock.

"No two identical live assignments" is held in code, not in the database: every insert of a
`role_assignments` row goes through `rbac.store_role_assignment`, which takes the transaction-
scoped lock and makes the live-duplicate check first. This census walks the AST of every Python
file under `backend/src`, `examples/` and `scripts/` (an example or a script is code too)
and fails if any function outside the allow-list builds the row (`RoleAssignmentRow(`), passes it
to an `insert`, or carries raw SQL that inserts into the table. No database is needed.

The allow-list is closed and each entry carries its reason. An entry that no longer matches a
write is stale and fails the census too: an exemption that exempts nothing is one a later writer
can hide behind.

Red before the writer exists: the writer's allow-list entry is stale, and
`grant_role` and `grant_break_glass` each build the row themselves.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

#: The corpus, relative to the repository root.
CORPUS = ("backend/src", "examples", "scripts")

#: Directories never read: generated or vendored, not code anyone writes.
_SKIPPED_PARTS = frozenset({".venv", "node_modules", "__pycache__"})


@dataclass(frozen=True)
class Writer:
    """A function allowed to insert a role assignment: a file, a function in it, and why."""

    path: str
    function: str
    reason: str


#: The closed allow-list. The first entry is the one writer; the second is the declared second
#: writer, the example's owner seed.
ALLOWED_WRITERS: tuple[Writer, ...] = (
    Writer(
        "backend/src/app/platform/rbac.py",
        "store_role_assignment",
        "The one writer (#1980): takes the transaction-scoped lock, then the live-duplicate read, "
        "then the insert.",
    ),
    Writer(
        "examples/fremtpl2/seed.py",
        "grant_demo_principals",
        "The demo seed runs as the database owner and writes seeded workspace-wide rows "
        "(`seeded=True`, ADR-2196), never through an application path.",
    ),
)

_SQL_INSERT = re.compile(r"\binsert\s+into\s+(?:\w+\.)?\"?role_assignments\b", re.IGNORECASE)
_INSERT_CALLS = frozenset({"insert", "pg_insert"})
_ROW = "RoleAssignmentRow"
_Func = ast.FunctionDef | ast.AsyncFunctionDef


@dataclass(frozen=True)
class Site:
    """One statement that writes a role assignment: where, and inside which functions."""

    path: str
    line: int
    functions: tuple[str, ...]

    def __str__(self) -> str:
        inside = ".".join(self.functions) or "<module>"
        return f"{self.path}:{self.line} ({inside})"


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _mentions_row(node: ast.AST) -> bool:
    return any(_name(n) == _ROW for n in ast.walk(node))


def _is_write(node: ast.AST) -> bool:
    """`RoleAssignmentRow(...)`; `insert(...)` or `x.insert(...)` naming the row's class; or a
    string holding `INSERT INTO role_assignments`."""
    if isinstance(node, ast.Call):
        called = _name(node.func)
        if called == _ROW:
            return True
        if called in _INSERT_CALLS and _mentions_row(node):
            return True
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _SQL_INSERT.search(node.value) is not None
    )


def _walk(node: ast.AST, functions: tuple[str, ...], path: str, found: list[Site]) -> None:
    for child in ast.iter_child_nodes(node):
        inside = (*functions, child.name) if isinstance(child, _Func) else functions
        if _is_write(child):
            found.append(Site(path, getattr(child, "lineno", 0), inside))
        _walk(child, inside, path, found)


def _files(repo: Path) -> list[Path]:
    files: list[Path] = []
    for top in CORPUS:
        root = repo / top
        if root.is_dir():
            files += [p for p in sorted(root.rglob("*.py")) if not _SKIPPED_PARTS & set(p.parts)]
    return files


def write_sites(repo: Path = REPO) -> list[Site]:
    """Every statement in the corpus that writes a role assignment."""
    found: list[Site] = []
    for path in _files(repo):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _walk(tree, (), path.relative_to(repo).as_posix(), found)
    return found


def _allowed_by(site: Site, writer: Writer) -> bool:
    return site.path == writer.path and writer.function in site.functions


def unlisted(sites: list[Site], writers: tuple[Writer, ...] = ALLOWED_WRITERS) -> list[str]:
    """The writes no allow-list entry covers."""
    return [str(s) for s in sites if not any(_allowed_by(s, w) for w in writers)]


def stale(sites: list[Site], writers: tuple[Writer, ...] = ALLOWED_WRITERS) -> list[Writer]:
    """The allow-list entries that cover no write."""
    return [w for w in writers if not any(_allowed_by(s, w) for s in sites)]


@pytest.mark.req("FR-345")
def test_the_only_code_that_inserts_a_role_assignment_is_the_function_that_locks_and_checks() -> (
    None
):
    """Every write in the corpus is inside an allow-listed function. Plant: a second
    `RoleAssignmentRow(` in `grant_role` -> red."""
    assert unlisted(write_sites()) == []


@pytest.mark.req("FR-345")
def test_every_allowed_writer_still_writes() -> None:
    """An entry that matches no write is stale: the writer was renamed, moved or removed, and
    the exemption would cover whatever next takes its name. Red before the writer exists, where
    `store_role_assignment` does not exist."""
    assert stale(write_sites()) == []


@pytest.mark.req("FR-345")
def test_each_allow_list_entry_names_a_function_and_a_reason() -> None:
    for writer in ALLOWED_WRITERS:
        assert writer.path.split("/", 1)[0] in {c.split("/", 1)[0] for c in CORPUS}, writer
        assert writer.function.isidentifier(), writer
        assert writer.reason.strip(), writer
    assert len({(w.path, w.function) for w in ALLOWED_WRITERS}) == len(ALLOWED_WRITERS)


@pytest.mark.req("FR-345")
def test_the_census_sees_each_shape_of_write_and_reports_a_stale_entry(tmp_path: Path) -> None:
    """The census is shown able to fail: planted writers of each shape, in each corpus root, are
    found; one inside an allowed function is not reported; and an entry naming a function that
    writes nothing is reported stale."""
    planted = tmp_path / "backend" / "src" / "planted.py"
    planted.parent.mkdir(parents=True)
    planted.write_text(
        "from sqlalchemy import insert, text\n"
        "from sqlalchemy.dialects.postgresql import insert as pg_insert\n"
        "from app.db.models import RoleAssignmentRow\n"
        "def a(s):\n    s.add(RoleAssignmentRow(role_id=1))\n"
        "def b(s):\n    s.execute(insert(RoleAssignmentRow).values(role_id=1))\n"
        "def c(s):\n    s.execute(text('INSERT INTO role_assignments (id) VALUES (1)'))\n"
        "def d(s):\n    s.execute(pg_insert(RoleAssignmentRow.__table__))\n"
        "def e(s):\n    s.execute(RoleAssignmentRow.__table__.insert())\n"
        "def f(s):\n    s.execute(text('insert  into public.role_assignments (id) values (1)'))\n"
        "def g(s):\n    s.execute(text('SELECT id FROM role_assignments'))\n"
        "async def allowed(s):\n    s.add(RoleAssignmentRow(role_id=1))\n",
        encoding="utf-8",
    )
    for top in ("examples", "scripts"):
        other = tmp_path / top / "elsewhere.py"
        other.parent.mkdir(parents=True)
        other.write_text(
            "from app.db.models import RoleAssignmentRow\n"
            "def h(s):\n    s.add(RoleAssignmentRow(role_id=1))\n",
            encoding="utf-8",
        )

    sites = write_sites(tmp_path)
    writers = (
        Writer("backend/src/planted.py", "allowed", "planted"),
        Writer("backend/src/planted.py", "g", "planted, and stale: g only reads"),
    )
    reported = unlisted(sites, writers)
    assert len(reported) == 8, reported  # a to f, and one in each of the other two roots
    assert not any("allowed" in r for r in reported)
    assert {r.split(":", 1)[0] for r in reported} == {
        "backend/src/planted.py",
        "examples/elsewhere.py",
        "scripts/elsewhere.py",
    }
    assert stale(sites, writers) == [writers[1]]
