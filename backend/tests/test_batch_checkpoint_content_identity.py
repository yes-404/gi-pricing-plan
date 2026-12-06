"""FR-254's amendment of 2026-12-06: a batch chunk is stored under the run's content identity.

No database. The chunk loop of `score.batch` (`_score_one_ref`) and, in one test, the handler
entry (`_score_batch_handler`) run against an in-memory scratch store with the bundle lookup and
`score_batch` replaced by stand-ins: the bundle is
named by a fixed content hash and payload digest, and scoring passes the stamped frame through
(its row values and its `rating_version_ref` column), so a chunk read back from another run
shows exactly which run wrote it. The parts of the identity that decide what a chunk holds are
the table, the chunk size, the Rating Version reference and the build; the first two decide
which rows, the third what is stamped, the fourth which code produced the bytes. The tests that
read the stored keys against a real Blob store are in `test_scoring_handlers.py`.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import polars as pl
import pytest

from app.config import load_settings
from app.platform import datasets as dataset_service
from app.worker import scoring_handlers as handler
from model_schema.refs import ArtifactRef

WORKSPACE = UUID("22222222-2222-2222-2222-222222222222")
DATASET_VERSION = UUID("11111111-1111-1111-1111-111111111111")
REF_V1 = ArtifactRef(type="rating_version", slug="motor-base", version=1)
REF_V2 = ArtifactRef(type="rating_version", slug="motor-base", version=2)
BUILD = "0.1.0+" + "a" * 40


class _CancelledError(Exception):
    pass


class _Store:
    """The scratch half of the Blob store, in memory."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.output: bytes | None = None
        self.after_write: Any = None
        self.written: list[str] = []
        self.blob = b""

    def clear_output(self) -> None:
        self.output = None

    async def read_scratch(self, key: str) -> bytes | None:
        return self.objects.get(key)

    async def write_scratch(self, key: str, content: bytes) -> None:
        self.objects[key] = content
        self.written.append(key)
        if self.after_write is not None:
            hook, self.after_write = self.after_write, None
            hook()

    async def delete_scratch(self, key: str) -> None:
        self.objects.pop(key, None)

    async def read(self, ref: Any) -> bytes:
        return self.blob

    async def put(self, session: Any, content: bytes, content_type: str) -> Any:
        self.output = content
        return SimpleNamespace(sha256="sha256:output")


class _Session:
    async def get(self, model: Any, key: Any) -> Any:
        return SimpleNamespace(sha256=key)


class _Database:
    @asynccontextmanager
    async def unit_of_work(self) -> Any:
        yield None

    @asynccontextmanager
    async def session(self) -> Any:
        yield _Session()


class _Progress:
    def __init__(self, store: _Store, cancel_after: int | None) -> None:
        self.blob_store = store
        self.database = _Database()
        self._cancel_after = cancel_after
        self._checks = 0

    def run_on_loop(self, coroutine: Any) -> Any:
        return asyncio.run(coroutine)

    def check_cancelled(self) -> None:
        self._checks += 1
        if self._cancel_after is not None and self._checks > self._cancel_after:
            raise _CancelledError

    def update(self, *args: Any, **kwargs: Any) -> None:
        pass


@pytest.fixture
def scored(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Stand-ins for the bundle lookup and `score_batch`; the list counts the chunks scored."""

    async def _held(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(content_hash="sha256:bundle"), "sha256:payload"

    calls: list[int] = []

    def _score(bundle: Any, lazy: pl.LazyFrame, chunk_rows: int) -> pl.LazyFrame:
        calls.append(lazy.collect().height)
        return lazy.with_columns(
            pl.lit("quoted").alias("outcome"),
            pl.lit(None, dtype=pl.Utf8).alias("error_code"),
            pl.lit(None, dtype=pl.Utf8).alias("error_message"),
        )

    monkeypatch.setattr(handler, "_compiled_held_for", _held)
    monkeypatch.setattr(handler, "score_batch", _score)
    return calls


def _table(tag: str, rows: int = 10) -> pl.DataFrame:
    return pl.DataFrame({"row_id": list(range(rows)), "val": [f"{tag}{i}" for i in range(rows)]})


def _run(
    store: _Store,
    table: pl.DataFrame,
    *,
    chunk_rows: int = 4,
    ref: ArtifactRef = REF_V1,
    build: str = BUILD,
    cancel_after: int | None = None,
) -> pl.DataFrame | None:
    """One run of the chunk loop; `None` when it was cancelled after `cancel_after` chunks."""
    store.clear_output()
    arguments: dict[str, Any] = {
        "progress": _Progress(store, cancel_after),
        "workspace_id": WORKSPACE,
        "dataset_version_id": DATASET_VERSION,
        "table": table,
        "table_sha256": "sha256:" + table["val"][0],
        "ref": ref,
        "chunk_rows": chunk_rows,
        "build": build,
        "effective_threshold": None,
        "fraction_span": (0.0, 1.0),
    }
    # The table digest and the build are passed only to a function that takes them, so that this
    # file also runs against a handler without them.
    accepted = inspect.signature(handler._score_one_ref).parameters
    arguments = {name: value for name, value in arguments.items() if name in accepted}
    try:
        handler._score_one_ref(**arguments)
    except _CancelledError:
        return None
    assert store.output is not None
    return pl.read_parquet(io.BytesIO(store.output))


def _rows(frame: pl.DataFrame | None) -> list[tuple[int, str]]:
    assert frame is not None
    return list(zip(frame["row_id"].to_list(), frame["val"].to_list(), strict=True))


def _expected(table: pl.DataFrame) -> list[tuple[int, str]]:
    return _rows(table)


@pytest.mark.req("FR-254")
def test_a_run_alone_on_an_empty_store_returns_its_table(scored: list[int]) -> None:
    table = _table("x")

    assert _rows(_run(_Store(), table)) == _expected(table)


@pytest.mark.req("FR-254")
def test_a_cancelled_run_leaves_chunks_that_a_run_with_another_chunk_size_does_not_read(
    scored: list[int],
) -> None:
    table = _table("x")
    store = _Store()
    assert _run(store, table, chunk_rows=4, cancel_after=2) is None
    assert store.objects, "setup: the cancelled run left chunk parts"

    assert _rows(_run(store, table, chunk_rows=3)) == _expected(table)


@pytest.mark.req("FR-254")
def test_a_cancelled_run_leaves_chunks_that_a_run_on_another_table_does_not_read(
    scored: list[int],
) -> None:
    store = _Store()
    assert _run(store, _table("x"), cancel_after=1) is None
    assert store.objects, "setup: the cancelled run left a chunk part"
    other = _table("y")

    assert _rows(_run(store, other)) == _expected(other)


@pytest.mark.req("FR-254")
def test_runs_with_different_chunk_sizes_keep_separate_keys_while_they_overlap(
    scored: list[int],
) -> None:
    table = _table("x")
    store = _Store()
    inner: dict[str, Any] = {}

    def _other_run() -> None:
        try:
            inner["rows"] = _rows(_run(store, table, chunk_rows=3))
        except BaseException as error:
            inner["rows"] = error

    def _in_another_thread() -> None:
        worker = threading.Thread(target=_other_run)
        worker.start()
        worker.join()

    store.after_write = _in_another_thread

    assert _rows(_run(store, table, chunk_rows=4)) == _expected(table)
    assert inner["rows"] == _expected(table)


@pytest.mark.req("FR-254")
def test_a_cancelled_run_leaves_chunks_that_a_run_under_another_reference_does_not_read(
    scored: list[int],
) -> None:
    table = _table("x")
    store = _Store()
    assert _run(store, table, ref=REF_V1, cancel_after=2) is None
    assert store.objects, "setup: the cancelled run left chunk parts"

    frame = _run(store, table, ref=REF_V2)

    assert frame is not None
    assert set(frame["rating_version_ref"].to_list()) == {str(REF_V2)}
    assert _rows(frame) == _expected(table)


@pytest.mark.req("FR-254")
def test_a_chunk_written_by_another_build_is_not_read(scored: list[int]) -> None:
    table = _table("x")
    store = _Store()
    assert _run(store, table, build="0.1.0+" + "b" * 40, cancel_after=2) is None
    scored.clear()

    assert _rows(_run(store, table)) == _expected(table)
    assert scored == [4, 4, 2], "every chunk was scored again under this build"
    assert len(store.objects) == 2, "the chunks of the other build stay in the scratch store"


@pytest.mark.req("FR-254")
def test_an_identical_later_run_reuses_the_chunks_a_cancelled_run_left(scored: list[int]) -> None:
    table = _table("x")
    store = _Store()
    assert _run(store, table, cancel_after=2) is None
    assert len(store.objects) == 2
    scored.clear()

    assert _rows(_run(store, table)) == _expected(table)
    assert scored == [2], "only the chunk the cancelled run never reached was scored"


@pytest.mark.req("FR-254")
def test_the_handler_names_the_table_digest_and_the_build_in_every_chunk_key(
    scored: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    table = _table("x")
    buffer = io.BytesIO()
    table.write_parquet(buffer)
    store = _Store()
    store.blob = buffer.getvalue()

    async def _no_threshold(*args: Any, **kwargs: Any) -> None:
        return None

    async def _version(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(tables=[{"name": "scoring_frame", "blob": {"sha256": "sha256:tbl"}}])

    async def _no_edges(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(handler, "_bridge", lambda progress: progress)
    monkeypatch.setattr(handler, "_effective_threshold", _no_threshold)
    monkeypatch.setattr(dataset_service, "load_version", _version)
    monkeypatch.setattr(handler, "to_ref", lambda row: row)
    monkeypatch.setattr(handler, "record_edges", _no_edges)

    handler._score_batch_handler(
        {
            "workspace_id": str(WORKSPACE),
            "dataset_version_id": str(DATASET_VERSION),
            "rating_version_refs": [str(REF_V1)],
            "chunk_rows": 4,
        },
        _Progress(store, None),
    )

    settings = load_settings()
    stem = (
        f"score-batch/sha256:bundle/sha256:payload/{REF_V1}/sha256:tbl/4/"
        f"{settings.version}+{settings.build}/{DATASET_VERSION}/"
    )
    assert [key.removeprefix(stem) for key in store.written] == ["0", "1", "2"], store.written
