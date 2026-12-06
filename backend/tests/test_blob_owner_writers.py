"""FR-420, #1855 (iv): every writer of a blob owner place takes a reference, and what this holds.

The collector's safety rests on the reference count: a blob with `ref_count` > 0 is never collected.
That holds only if every function that writes an owner place that names a digest takes a reference
to that digest in the same transaction, with `put`, `retain` or `promote_upload` on the blob store,
so a writer that follows the rule waits on the row lock the collector holds.

`OWNER_WRITERS` (in `blobs.py`) names, for each owner place, the functions that write it and how
each takes its reference. This test holds, by reading the syntax tree of `backend/src`,
`backend/migrations`, `scripts` and `examples`:

1. the registry covers exactly the owner places;
2. every registered function exists and takes its reference as it says: a call on the blob store's
   `put` or `retain` (by the receiver's name or the imported name, never any `.put(` such as a
   router's), or the named helper, which the writer must really call, or its callers;
3. every function that writes an owner column is registered. A write is an attribute assignment, a
   constructor keyword, an `insert(...).values(...)` or `update(...).values(...)` that names an
   owner column of its table, or a `setattr` with a literal name;
4. a writer that says its callers take the reference (`record_fit`, `persist_run`,
   `record_bundle_blob`) is checked at EVERY call site found, by name or by import alias: each call
   site must be inside a registered function that takes a reference or says why it names none;
5. a `**kwargs` constructor, `.values(**x)` or a positional `.values(rows)` whose argument is not a
   dict literal, on an owner table, and a `setattr` with a computed
   name, cannot be read: each FAILS unless the function is in `READ_BY_HAND` with the reason.

**What this does not see**, said plainly because FR-420 and ADR-2156 say it too: raw SQL
(`text("UPDATE … SET …")`) and an owner place held in a JSON subscript (`row.fit_result["x"] = …`,
`dict` updates) are not read by a syntax tree. They are read by hand at review. A function that
reaches a blob digest through a name the tree cannot resolve (a stored callable, `getattr`, a
decorator that wraps a store) is also outside it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.platform.blobs import BLOB_OWNERS, OWNER_WRITERS

REPO = Path(__file__).resolve().parents[2]
ROOTS = (
    REPO / "backend" / "src",
    REPO / "backend" / "migrations",
    REPO / "scripts",
    REPO / "examples",
)

#: Attribute assignments that write an owner column, by attribute name.
ATTRIBUTES = frozenset(
    {"tables", "fit_result", "cells", "bundle", "evidence", "cases_blob_sha256",
     "movers_blob_sha256", "blob_sha256", "sha256"}
)
#: Attribute names that count only in one file (`result` is a column of `jobs` and a common word).
FILE_ATTRIBUTES = {"backend/src/app/platform/jobs.py": frozenset({"result"})}
#: Row classes and the column keyword that names a digest on each.
CONSTRUCTORS = {
    "DatasetVersionRow": frozenset({"tables"}),
    "ModelRow": frozenset({"fit_result", "spec"}),
    "PerilStructureRow": frozenset({"perils"}),
    "TransparencyArtifactRow": frozenset({"payload"}),
    "DiagnosticsRow": frozenset({"payload"}),
    "BlobEdgeRow": frozenset({"child_digest"}),
    "RateTableVersionRow": frozenset({"cells"}),
    "RatingVersionRow": frozenset({"bundle", "evidence"}),
    "RegressionRunRow": frozenset({"cases_blob_sha256"}),
    "DislocationRunRow": frozenset({"movers_blob_sha256"}),
    "ScoringTraceRow": frozenset({"blob_sha256"}),
    "BlobUploadRow": frozenset({"sha256"}),
}
TAKES = frozenset({"put", "retain", "promote_upload"})
#: Receivers whose `put`/`retain` is the blob store's (the last name of the receiver expression).
STORE_RECEIVERS = frozenset({"blob_store", "blobs"})
#: Functions that match the detector and are not writes of an owner place, each with its reason.
NOT_OWNER_WRITES: dict[str, str] = {}
#: Functions with a site this test cannot read (a computed `setattr` name or a `**kwargs` row),
#: each with what a reviewer read by hand and why it is no owner write.
READ_BY_HAND: dict[str, str] = {
    "backend/src/app/platform/datasets.py::_transition": (
        "`setattr(row, field, value)` over `also_set`: its callers pass only the validation "
        "report and the profile's own columns (read by hand at this slice), never `tables`"
    ),
    "backend/src/app/platform/blobs.py::record_edges": (
        "`pg_insert(BlobEdgeRow).values(rows)` inserts a list of `{parent_digest, child_digest}` "
        "dicts built two lines above: it writes the edge place itself, and `record_edges` is the "
        "writer the registry already lists for it (its callers take the reference)"
    ),
    "scripts/measure-p2-nfr-sweep.py::_one_way": (
        "`setattr(profile_module, fn, …)` replaces a function of a module for a timing run: the "
        "target is a module, not a row"
    ),
}


def _py_files() -> list[Path]:
    return sorted(p for root in ROOTS if root.is_dir() for p in root.rglob("*.py"))


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _qualified(tree: ast.AST) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every function with its qualified name (`_derive.work` for a function nested in `_derive`,
    `BlobStore.put` for a method), so two nested functions both called `work` stay apart."""
    out: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                qualified = prefix + child.name
                out.append((qualified, child))
                visit(child, qualified + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, prefix + child.name + ".")
            else:
                visit(child, prefix)

    visit(tree, "")
    return out


def _functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [fn for _, fn in _qualified(tree)]


def _own_nodes(fn: ast.AST) -> list[ast.AST]:
    """The nodes of `fn` that are not inside a nested function (those belong to that function)."""
    out: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            continue
        out.append(node)
        stack.extend(ast.iter_child_nodes(node))
    return out


def _aliases(tree: ast.AST) -> dict[str, str]:
    """`{alias: original}` for every `from x import name as alias` in the module."""
    return {
        a.asname: a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for a in node.names
        if a.asname
    }


def _original(name: str, aliases: dict[str, str]) -> str:
    return aliases.get(name, name)


def _receiver_tail(func: ast.Attribute) -> str | None:
    return _name(func.value)


def _takes_a_reference(fn: ast.AST) -> set[str]:
    """The reference-taking calls in `fn`: `put`, `retain` or `promote_upload` on the blob store.

    A call counts when it is an attribute call whose receiver ends in `blob_store` or `blobs`
    (`blob_store.put`, `progress.blob_store.put`, `blobs.retain`), or the bare name `retain` /
    `promote_upload` (imported from `app.platform.blobs`). A router's `router.put` is not one.
    """
    found: set[str] = set()
    for node in _own_nodes(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in TAKES:
            if _receiver_tail(func) in STORE_RECEIVERS:
                found.add(func.attr)
        elif isinstance(func, ast.Name) and func.id in {"retain", "promote_upload"}:
            found.add(func.id)
    return found


def _calls(fn: ast.AST, aliases: dict[str, str] | None = None) -> set[str]:
    """Every callee name in `fn`, an alias resolved to the name it imports."""
    names: set[str] = set()
    for node in _own_nodes(fn):
        if isinstance(node, ast.Call):
            called = _name(node.func)
            if called is not None:
                names.add(_original(called, aliases or {}))
    return names


def _calls_including_nested(fn: ast.AST) -> set[str]:
    """Every callee name in `fn` and in the functions nested inside it (a helper called from an
    inner `async def` the writer then runs still counts as the writer's own)."""
    return {
        n
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and (n := _name(node.func)) is not None
    }


def _chain_target(call: ast.Call) -> str | None:
    """The row class of an `insert(Row)` / `pg_insert(Row)` / `update(Row)` at the root of a
    `.values(...)` chain, or None."""
    node: ast.expr = call.func
    while isinstance(node, ast.Attribute | ast.Call):
        if isinstance(node, ast.Attribute):
            node = node.value
            continue
        if _name(node.func) in {"insert", "pg_insert", "update"} and node.args:
            return _name(node.args[0])
        node = node.func
    return None


def _owner_sites(
    fn: ast.AST, rel: str, *, owner_module: bool = True
) -> tuple[list[str], list[str]]:
    """`(writes, unreadable)` for `fn`: the owner-column writes the tree shows, and the sites it
    cannot read (a `**` row, a computed `setattr` name). A computed `setattr` is reported only in a
    module that names an owner row class (`owner_module`): in any other it cannot be on an owner."""
    attrs = ATTRIBUTES | FILE_ATTRIBUTES.get(rel, frozenset())
    writes: list[str] = []
    unreadable: list[str] = []
    for node in _own_nodes(fn):
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr in attrs:
                    writes.append(f"assigns .{t.attr}")
        if not isinstance(node, ast.Call):
            continue
        called = _name(node.func)
        if called == "setattr" and len(node.args) >= 2:
            literal = node.args[1]
            if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                if literal.value in attrs:
                    writes.append(f"setattr {literal.value!r}")
            elif owner_module:
                unreadable.append("setattr with a computed name")
        elif called in CONSTRUCTORS:
            if any(kw.arg is None for kw in node.keywords):
                unreadable.append(f"{called}(**…)")
            if any(kw.arg in CONSTRUCTORS[called] for kw in node.keywords):
                writes.append(f"{called}(…) keyword")
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "values":
            target = _chain_target(node)
            if target in CONSTRUCTORS:
                if any(kw.arg is None for kw in node.keywords):
                    unreadable.append(f".values(**…) on {target}")
                if any(kw.arg in CONSTRUCTORS[target] for kw in node.keywords):
                    writes.append(f".values(…) on {target}")
                for arg in node.args:
                    if not isinstance(arg, ast.Dict):
                        unreadable.append(f".values(<not a dict literal>) on {target}")
                    elif any(k is None for k in arg.keys):
                        unreadable.append(f".values({{**…}}) on {target}")
                    elif any(
                        isinstance(k, ast.Constant) and k.value in CONSTRUCTORS[target]
                        for k in arg.keys
                    ):
                        writes.append(f".values(…) on {target}")
    return writes, unreadable


def _owner_modules() -> set[str]:
    """The files that name an owner row class (so a computed `setattr` there may be on one)."""
    return {
        path.relative_to(REPO).as_posix()
        for path in _py_files()
        if any(row in path.read_text(encoding="utf-8") for row in CONSTRUCTORS)
    }


def _walk() -> dict[str, dict[str, ast.AST]]:
    """`{file relative to the repo: {function name: its node}}` for every source file."""
    found: dict[str, dict[str, ast.AST]] = {}
    for path in _py_files():
        rel = path.relative_to(REPO).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found[rel] = dict(_qualified(tree))
    return found


def _alias_maps() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for path in _py_files():
        rel = path.relative_to(REPO).as_posix()
        out[rel] = _aliases(ast.parse(path.read_text(encoding="utf-8")))
    return out


def _registered() -> dict[str, str]:
    """`{file::function: owner place}` over the whole registry."""
    return {
        f"{writer.file}::{writer.function}": owner
        for owner, writers in OWNER_WRITERS.items()
        for writer in writers
    }


def _call_sites(name: str) -> list[str]:
    """`file::function` of every function that calls `name`, by name or by an import alias."""
    tree = _walk()
    aliases = _alias_maps()
    return sorted(
        f"{rel}::{qualified}"
        for rel, functions in tree.items()
        for qualified, fn in functions.items()
        if name in _calls(fn, aliases[rel]) and qualified.split(".")[-1] != name
    )


@pytest.mark.req("FR-420")
def test_the_registry_covers_exactly_the_owner_places() -> None:
    assert set(OWNER_WRITERS) == {owner.name for owner in BLOB_OWNERS}
    for owner, writers in OWNER_WRITERS.items():
        assert writers, f"{owner}: no writer listed; list its writers or say it has none"


@pytest.mark.req("FR-420")
def test_every_registered_writer_exists_and_takes_its_reference() -> None:
    tree = _walk()
    problems: list[str] = []
    for owner, writers in OWNER_WRITERS.items():
        for writer in writers:
            where = f"{owner}: {writer.file}::{writer.function}"
            functions = tree.get(writer.file)
            if functions is None or writer.function not in functions:
                problems.append(f"{where} does not exist")
                continue
            fn = functions[writer.function]
            if writer.takes in TAKES:
                if writer.takes not in _takes_a_reference(fn):
                    problems.append(
                        f"{where} says it takes its reference with {writer.takes}() on the blob "
                        "store and its body never calls it"
                    )
            elif writer.takes == "via":
                via_file, _, via_name = writer.via.rpartition("::")
                helpers = (tree.get(via_file) if via_file else functions) or {}
                helper = helpers.get(via_name)
                if via_name.split(".")[-1] not in _calls_including_nested(fn):
                    problems.append(f"{where} names {writer.via} but never calls it")
                if helper is None or not _takes_a_reference(helper):
                    problems.append(f"{where} names {writer.via}, which takes no reference")
            elif writer.takes == "callers":
                sites = _call_sites(writer.function.split(".")[-1])
                registered = set(_registered()) | set(NOT_OWNER_WRITES)
                if not sites:
                    problems.append(f"{where} says its callers take the reference; it has none")
                problems.extend(
                    f"{where} is called from {site}, which is not in OWNER_WRITERS"
                    for site in sites
                    if site not in registered
                )
            elif not writer.reason:
                problems.append(f"{where} gives no reason")
    assert problems == []


@pytest.mark.req("FR-420")
def test_every_function_that_writes_an_owner_column_is_registered() -> None:
    tree = _walk()
    registered = set(_registered()) | set(NOT_OWNER_WRITES)
    unlisted = sorted(
        f"{rel}::{name}"
        for rel, functions in tree.items()
        for name, fn in functions.items()
        if _owner_sites(fn, rel)[0] and f"{rel}::{name}" not in registered
    )
    assert unlisted == [], (
        "a function writes an owner column and is not in OWNER_WRITERS: list it with how it takes "
        "its reference, or fix it to take one"
    )


@pytest.mark.req("FR-420")
def test_a_site_this_test_cannot_read_fails_unless_read_by_hand() -> None:
    tree = _walk()
    owner_modules = _owner_modules()
    unreadable = sorted(
        f"{rel}::{name}: {site}"
        for rel, functions in tree.items()
        for name, fn in functions.items()
        for site in _owner_sites(fn, rel, owner_module=rel in owner_modules)[1]
        if f"{rel}::{name}" not in READ_BY_HAND
    )
    assert unreadable == [], (
        "a `**kwargs` row or a `setattr` with a computed name cannot be read by this test: read it "
        "by hand and add the function to READ_BY_HAND with the reason, or write it so it can be "
        "read"
    )
    for key, reason in READ_BY_HAND.items():
        rel, _, name = key.partition("::")
        assert name in tree.get(rel, {}), f"READ_BY_HAND names {key}, which does not exist"
        assert reason


@pytest.mark.req("FR-420")
def test_a_fit_result_naming_another_digest_than_the_one_stored_is_refused() -> None:
    """The gap the first census found: `record_fit` stored the `BlobRef` `pricing-core` computed
    and nothing checked it against the bytes `put` stored. The check refuses a difference before
    the model row is written, and the fit handler makes it after each of its two puts."""
    from app.errors import PlatformError
    from app.worker.model_handlers import _assert_stored_the_named_digest

    _assert_stored_the_named_digest("a" * 64, "a" * 64)
    with pytest.raises(PlatformError) as raised:
        _assert_stored_the_named_digest("a" * 64, "b" * 64)
    assert raised.value.code == "BLOB_REFERENCE_INVARIANT_BREACHED"

    store = _walk()["backend/src/app/worker/model_handlers.py"]["_fit.store"]
    checks = [
        node
        for node in _own_nodes(store)
        if isinstance(node, ast.Call) and _name(node.func) == "_assert_stored_the_named_digest"
    ]
    assert len(checks) == 2  # the booster and the covariance


# --- one plant per detector: the same shape, written wrongly, is seen -----------------------------


def _first(source: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    return _functions(ast.parse(source))[0]


@pytest.mark.req("FR-420")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("async def f(r, d):\n    r.blob_sha256 = d\n", "assigns .blob_sha256"),
        (
            "async def f(s, d):\n    s.add(ScoringTraceRow(blob_sha256=d))\n",
            "ScoringTraceRow(…) keyword",
        ),
        (
            "async def f(s, d):\n"
            "    await s.execute(insert(RegressionRunRow).values(cases_blob_sha256=d))\n",
            ".values(…) on RegressionRunRow",
        ),
        (
            "async def f(s, d):\n    await s.execute(\n"
            "        update(DislocationRunRow).where(x).values(movers_blob_sha256=d))\n",
            ".values(…) on DislocationRunRow",
        ),
        ("def f(r, d):\n    setattr(r, 'fit_result', d)\n", "setattr 'fit_result'"),
        (
            "async def f(s, d):\n"
            "    await s.execute(insert(RegressionRunRow).values({'cases_blob_sha256': d}))\n",
            ".values(…) on RegressionRunRow",
        ),
    ],
)
def test_each_new_write_shape_is_seen(source: str, expected: str) -> None:
    writes, unreadable = _owner_sites(_first(source), "backend/src/app/planted.py")
    assert expected in writes
    assert unreadable == []


@pytest.mark.req("FR-420")
def test_a_values_call_on_a_table_that_is_not_an_owner_is_not_a_write() -> None:
    """The control: `put` inserts a `blobs` row with `.values(sha256=…)`; that is the blob's own
    row, not an owner place, and must not be flagged."""
    source = (
        "async def f(s, d):\n"
        "    await s.execute(pg_insert(BlobRow).values(sha256=d, bytes_=1))\n"
    )
    assert _owner_sites(_first(source), "x.py") == ([], [])


@pytest.mark.req("FR-420")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f(s, kw):\n    s.add(ModelRow(**kw))\n", "ModelRow(**…)"),
        (
            "def f(s, kw):\n    s.execute(insert(ModelRow).values(**kw))\n",
            ".values(**…) on ModelRow",
        ),
        ("def f(r, name, v):\n    setattr(r, name, v)\n", "setattr with a computed name"),
        (
            "def f(s, rows):\n    s.execute(pg_insert(BlobEdgeRow).values(rows))\n",
            ".values(<not a dict literal>) on BlobEdgeRow",
        ),
    ],
)
def test_a_site_the_tree_cannot_read_is_reported_not_passed(source: str, expected: str) -> None:
    assert expected in _owner_sites(_first(source), "x.py")[1]


@pytest.mark.req("FR-420")
def test_only_the_blob_stores_put_and_retain_are_a_reference() -> None:
    assert _takes_a_reference(_first("async def f(s, b):\n    await b.blob_store.put(s, x, 't')\n"))
    assert _takes_a_reference(_first("async def f(s):\n    await blobs.retain(s, d)\n"))
    assert _takes_a_reference(_first("async def f(s):\n    await retain(s, d)\n"))
    # a router's `put`, and any other object's, are not a reference
    assert not _takes_a_reference(_first("def f(router):\n    router.put('/x')\n"))
    assert not _takes_a_reference(_first("def f(slot):\n    slot.put(x)\n"))


@pytest.mark.req("FR-420")
def test_a_call_site_through_an_import_alias_is_found() -> None:
    tree = ast.parse(
        "from app.platform.dislocation_runs import persist_run as persist_dislocation_run\n"
        "async def caller(s):\n    await persist_dislocation_run(s)\n"
    )
    fn = _functions(tree)[0]
    assert "persist_run" in _calls(fn, _aliases(tree))
    assert "persist_run" not in _calls(fn)  # without the alias map it is invisible
