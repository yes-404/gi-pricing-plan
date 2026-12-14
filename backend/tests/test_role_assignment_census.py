"""#1494 / #1980: a role assignment has one writer, and the writer takes the lock.

"No two identical live assignments" is held in code, not in the database: every insert of a
`role_assignments` row goes through `rbac.store_role_assignment`, which takes the transaction-
scoped lock and makes the live-duplicate check first. This census walks the AST of every Python
file under `backend/src`, `backend/migrations`, `examples/` and `scripts/` (a migration, an
example or a script is code too) and fails if any function outside the allow-list builds the row
(`RoleAssignmentRow(`, under any name an import or an assignment binds it to, or through
`getattr`), passes the row's class, its table or the table's name to an insert, a bulk insert or
a copy (also under a name bound to `RoleAssignmentRow.__table__`, `metadata.tables[...]` or
`table(...)`), or carries SQL (a literal, an f-string or a `+` of strings) that inserts into or
copies into the table. No database is needed.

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
CORPUS = ("backend/src", "backend/migrations", "examples", "scripts")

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

_TABLE = "role_assignments"
_SQL_INSERT = re.compile(
    r'\b(?:insert\s+into|copy)\s+(?:"?(?:\w+|\{\})"?\.)?"?' + _TABLE + r"\b", re.IGNORECASE
)
#: Calls that write rows of the class or table they are given.
_INSERT_CALLS = frozenset(
    {
        "insert",
        "pg_insert",
        "bulk_insert",
        "bulk_insert_mappings",
        "bulk_save_objects",
        "copy_records_to_table",
    }
)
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


def _binds_row(value: ast.AST, names: set[str]) -> bool:
    """An assignment's value that is the row's class or its table: one of `names`, its
    `__table__` (`RoleAssignmentRow.__table__`), or a subscript or call naming the table
    (`metadata.tables["role_assignments"]`, `table("role_assignments")`)."""
    if _name(value) in names:
        return True
    if isinstance(value, ast.Attribute) and value.attr == "__table__":
        return _name(value.value) in names
    if isinstance(value, ast.Subscript | ast.Call):
        return any(_is_text(n, _TABLE) for n in ast.walk(value))
    return False


def _row_names(tree: ast.AST) -> frozenset[str]:
    """The names a file binds the row's class or its table to: its own name, an import's `as`
    name, and the target of an assignment whose value is one of these or the table
    (`R = RoleAssignmentRow`, `S = R`, `T = R.__table__`, `t = table("role_assignments")`),
    followed until no new name appears."""
    names = {_ROW}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {a.asname for a in node.names if a.name == _ROW and a.asname}
    assigns = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)]
    while True:
        bound = {
            t.id
            for n in assigns
            if _binds_row(n.value, names)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        if bound <= names:
            return frozenset(names)
        names |= bound


def _is_text(node: ast.AST, text: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == text


def _mentions_row(node: ast.AST, rows: frozenset[str]) -> bool:
    """The row's class under one of its names, the string `"RoleAssignmentRow"` (as `getattr`
    takes it), or the table's name as a string (`metadata.tables["role_assignments"]`,
    `table("role_assignments")`)."""
    return any(_name(n) in rows or _is_text(n, _ROW) or _is_text(n, _TABLE) for n in ast.walk(node))


def _sql(node: ast.AST) -> str | None:
    """The text of a string literal, an f-string or a `+` of strings, each part that is not
    literal text standing as `{}`; None for any other node."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if _is_str(v) else "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _sql(node.left), _sql(node.right)
        if left is None and right is None:
            return None
        return (left if left is not None else "{}") + (right if right is not None else "{}")
    return None


def _is_str(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _is_write(node: ast.AST, rows: frozenset[str]) -> bool:
    """The row built (`RoleAssignmentRow(...)` under any of its names, or
    `getattr(m, "RoleAssignmentRow")(...)`); an insert, bulk insert or copy call given the row's
    class or the table's name; or SQL text that inserts into or copies into the table."""
    if isinstance(node, ast.Call):
        if _name(node.func) in rows:
            return True
        built_by_getattr = (
            isinstance(node.func, ast.Call)
            and _name(node.func.func) == "getattr"
            and any(_is_text(a, _ROW) for a in node.func.args)
        )
        if built_by_getattr:
            return True
        if _name(node.func) in _INSERT_CALLS and _mentions_row(node, rows):
            return True
    text = _sql(node)
    return text is not None and _SQL_INSERT.search(text) is not None


def _walk(
    node: ast.AST, functions: tuple[str, ...], path: str, rows: frozenset[str], found: list[Site]
) -> None:
    for child in ast.iter_child_nodes(node):
        inside = (*functions, child.name) if isinstance(child, _Func) else functions
        if _is_write(child, rows):
            site = Site(path, getattr(child, "lineno", 0), inside)
            if site not in found:  # a `+` of strings and its own literal part are one write
                found.append(site)
        _walk(child, inside, path, rows, found)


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
        _walk(tree, (), path.relative_to(repo).as_posix(), _row_names(tree), found)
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
def test_the_one_listed_exception_is_the_demo_seed() -> None:
    """FR-345 names one exception to the one writer: the demo seed, run as the database owner
    before the application serves. Any other entry is a second writer the specification does
    not admit."""
    writer = ("backend/src/app/platform/rbac.py", "store_role_assignment")
    exceptions = [(w.path, w.function) for w in ALLOWED_WRITERS if (w.path, w.function) != writer]
    assert exceptions == [("examples/fremtpl2/seed.py", "grant_demo_principals")]
    assert writer in {(w.path, w.function) for w in ALLOWED_WRITERS}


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
        "async def allowed(s):\n    s.add(RoleAssignmentRow(role_id=1))\n"
        "def i(s):\n    s.bulk_insert_mappings(RoleAssignmentRow, [{}])\n"
        "def j(s, m):\n    s.execute(m.tables['role_assignments'].insert())\n"
        "def k(s):\n    s.execute(insert(table('role_assignments')))\n"
        'def l(s):\n    s.execute(text(\'INSERT INTO "public"."role_assignments" VALUES (1)\'))\n'
        "def m(s, t):\n    s.execute(text(f'insert into {t}.role_assignments values (1)'))\n"
        "def n(s, c):\n    s.execute(text('insert into ' + 'role_assignments' + c))\n"
        "def o(s, m):\n    s.add(getattr(m, 'RoleAssignmentRow')(role_id=1))\n"
        "def p(c):\n    c.copy_records_to_table('role_assignments', records=[])\n"
        "def q(s):\n    s.execute(text('COPY role_assignments FROM STDIN'))\n",
        encoding="utf-8",
    )
    for top in ("examples", "scripts"):
        other = tmp_path / top / "elsewhere.py"
        other.parent.mkdir(parents=True)
        other.write_text(
            "from app.db.models import RoleAssignmentRow as RA\n"
            "Alias = RA\n"
            "def h(s):\n    s.add(RA(role_id=1))\n"
            "def h2(s):\n    s.add(Alias(role_id=1))\n",
            encoding="utf-8",
        )

    migration = tmp_path / "backend" / "migrations" / "versions" / "x_planted.py"
    migration.parent.mkdir(parents=True)
    migration.write_text(
        "import sqlalchemy as sa\n"
        "from alembic import op\n"
        "from app.db.models import RoleAssignmentRow\n"
        "def upgrade():\n    op.bulk_insert(sa.table('role_assignments'), [])\n"
        "def upgrade2():\n    T = RoleAssignmentRow.__table__\n    op.execute(T.insert())\n"
        "def upgrade3(m):\n    t = m.tables['role_assignments']\n    op.execute(t.insert())\n"
        "def upgrade4():\n    t = sa.table('role_assignments')\n    op.execute(sa.insert(t))\n"
        "def downgrade():\n    op.execute('GRANT SELECT ON role_assignments TO app')\n",
        encoding="utf-8",
    )

    sites = write_sites(tmp_path)
    writers = (
        Writer("backend/src/planted.py", "allowed", "planted"),
        Writer("backend/src/planted.py", "g", "planted, and stale: g only reads"),
    )
    reported = unlisted(sites, writers)
    # a to f and i to q in the planted file, the two aliased builds in each other root, and the
    # four writes in the migration (a bulk insert, and an insert through each table alias); the
    # migration's GRANT is not a write
    assert len(reported) == 23, reported
    assert not any("allowed" in r for r in reported)
    assert {r.split(":", 1)[0] for r in reported} == {
        "backend/src/planted.py",
        "examples/elsewhere.py",
        "scripts/elsewhere.py",
        "backend/migrations/versions/x_planted.py",
    }
    assert stale(sites, writers) == [writers[1]]
