"""#1888 option (d), #1901 — a deadlock Job's message says only what holds for every handler.

A Job that loses a deadlock fails with `CONCURRENT_WRITE_RETRY` whatever handler ran it. A handler
with more than one unit of work (the ingest commits the Dataset Version, then profiles in later
units; a score batch commits its outputs before its summary) may have committed an earlier unit
when a later one lost, so a message that says "nothing was written" is false for it, and
"submit the Job again" without a check can make a second Dataset Version.

The census reads the syntax tree: for each registered handler, the `unit_of_work` calls in its
body and in the module-level functions of its module that it names (transitively). It does not
see a unit opened through another module; it says so rather than counting zero for it.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Iterator

import pytest
from sqlalchemy.exc import DBAPIError

from app.platform.safe_exception import coded_job_error
from app.worker import handlers
from app.worker.data_handlers import register_data_handlers
from app.worker.dislocation_handlers import register_dislocation_handlers
from app.worker.model_handlers import register_model_handlers
from app.worker.rate_table_handlers import register_rate_table_handlers
from app.worker.rating_handlers import register_rating_handlers
from app.worker.scoring_handlers import register_scoring_handlers
from app.worker.trace_handlers import register_trace_handlers
from model_schema import JobKind


class _DriverError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("driver text that must never reach a response")
        self.sqlstate = sqlstate


def _deadlock() -> DBAPIError:
    return DBAPIError("SELECT 1", {}, _DriverError("40P01"))


@pytest.fixture
def registered() -> Iterator[dict[JobKind, object]]:
    original = dict(handlers.HANDLERS)
    handlers.HANDLERS.clear()
    for register in (
        register_data_handlers,
        register_model_handlers,
        register_rate_table_handlers,
        register_rating_handlers,
        register_scoring_handlers,
        register_dislocation_handlers,
        register_trace_handlers,
    ):
        register()
    try:
        yield dict(handlers.HANDLERS)
    finally:
        handlers.HANDLERS.clear()
        handlers.HANDLERS.update(original)


def _called_names(node: ast.AST) -> set[str]:
    return {
        n.func.id
        for n in ast.walk(node)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }


def _units_of_work(source: str, name: str) -> int:
    """`unit_of_work` calls in the module-level function `name` and the module-level functions it
    names, transitively, within the same module source."""
    tree = ast.parse(source)
    functions = {
        n.name: n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    seen: set[str] = set()
    todo = [name]
    total = 0
    while todo:
        current = todo.pop()
        if current in seen or current not in functions:
            continue
        seen.add(current)
        node = functions[current]
        total += sum(
            1
            for n in ast.walk(node)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "unit_of_work"
        )
        todo.extend(_called_names(node))
    return total


def _handler_units(handler: object) -> int:
    module = inspect.getmodule(handler)
    assert module is not None
    return _units_of_work(inspect.getsource(module), getattr(handler, "__name__", ""))


@pytest.mark.req("FR-420")
def test_the_census_counts_units_of_work_by_the_syntax_tree() -> None:
    """Positive control: a planted module with two units of work in a helper counts two."""
    source = (
        "def helper(db):\n    db.unit_of_work()\n    db.unit_of_work()\n\n"
        "def handler(db):\n    helper(db)\n\n"
        "def single(db):\n    db.unit_of_work()\n"
    )
    assert _units_of_work(source, "handler") == 2
    assert _units_of_work(source, "single") == 1


@pytest.mark.req("FR-420")
def test_the_ingest_handler_has_more_than_one_unit_of_work(
    registered: dict[JobKind, object],
) -> None:
    """The census sees the case the message must not lie about."""
    assert _handler_units(registered[JobKind.DATASET_INGEST]) > 1


@pytest.mark.req("FR-420")
def test_no_handler_with_more_than_one_unit_of_work_is_told_that_nothing_was_written(
    registered: dict[JobKind, object],
) -> None:
    multi = sorted(
        kind.value for kind, handler in registered.items() if _handler_units(handler) > 1
    )
    assert multi, "the census found no handler with more than one unit of work"
    coded = coded_job_error(_deadlock())
    assert coded is not None
    code, message = coded
    assert code == "CONCURRENT_WRITE_RETRY"
    assert "nothing was written" not in message.lower(), (
        f"the message is the same for every handler, and {multi} have more than one unit of work"
    )
    assert "committed" in message.lower()
