"""The expanded size and the entry count of a workbook upload are bounded before a reader opens it
(FR-2188).

An `.xlsx` is a zip archive, and the sizes its headers state are written by the sender. The
archive is re-written through the standard library entry by entry, in pieces: the structure is
checked, the bytes the entries really expand to are counted against a limit, and the readers are
handed the file the platform wrote.

**The temporary file.** `rewrite_xlsx` creates it with the standard library's secure
temporary-file call in the default temporary directory, so its name is never built from request
text; whoever receives the path owns it (`rewritten_xlsx` deletes it on every way out). This is
the one stated exception to `formats.py`'s rule that readers take bytes.

**Off the event loop.** `run_bounded` runs a read on a small pool of threads that no other work
in the process shares, and refuses with 503 `UPLOAD_READ_BUSY` when that pool and its queue are
full. A thread cannot be cancelled: a request that goes away sets a stop flag the re-write
checks at its next piece, and a read already inside the reader runs to its end.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import io
import itertools
import os
import struct
import tempfile
import threading
import zipfile
import zlib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final

from app.errors import PlatformError

__all__ = [
    "MAX_ENTRIES",
    "MAX_IN_FLIGHT",
    "MIB",
    "PIECE_BYTES",
    "RATE_TABLE_MAX_EXPANDED_BYTES",
    "RewriteStopped",
    "rewrite_to_bytes",
    "rewrite_xlsx",
    "rewritten_xlsx",
    "run_bounded",
    "shutdown_pool",
]

MIB: Final = 1024 * 1024

#: How much of an entry is expanded at a time, so the limit is checked while the total grows.
PIECE_BYTES: int = MIB

#: An archive with more entries than this is refused. A workbook has a few dozen; directory
#: entries count, because they are entries in the archive.
MAX_ENTRIES: Final = 2000

#: The rate-table import's own, lower limit on the expanded size of a workbook (FR-2188): a rate
#: table is small, and its reader (openpyxl) costs processor time in proportion to the expansion.
RATE_TABLE_MAX_EXPANDED_BYTES: Final = 32 * MIB

#: Reads that may be running or waiting. Beyond it a request is refused busy rather than queued.
MAX_IN_FLIGHT: int = 6

_POOL_THREADS: Final = 2
_LOCAL_HEADER: Final = b"PK\x03\x04"
_LOCAL_HEADER_BYTES: Final = 30


class RewriteStopped(Exception):  # noqa: N818 - a signal, not a failure
    """The re-write was asked to stop at its next piece: nobody is waiting for its result."""


def _malformed(kind: str) -> PlatformError:
    """A workbook the standard library cannot read to its end. The detail names the kind of
    defect and nothing the sender submitted (NFR-499)."""
    return PlatformError(
        "SCHEMA_INFERENCE_CONFLICT",
        "The file could not be read",
        422,
        f"The workbook is not a well-formed archive ({kind}).",
    )


def _too_large(limit_bytes: int) -> PlatformError:
    return PlatformError(
        "REJECT_RATE_EXCEEDED",
        "Decompressed upload is too large",
        413,
        f"The workbook expands beyond the {limit_bytes} byte limit. Ingest it from an object "
        "store rather than as an upload.",
    )


def _check_structure(payload: bytes, archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The checks that need no inflation: entry count, names, methods, and where each entry's
    data lies. The standard library trusts the central directory, so the data ranges are
    computed from it (the local header only gives its own name and extra lengths); overlapping
    ranges are how a small file makes many entries inflate the same stream."""
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise _malformed("too many entries")
    names = [info.filename for info in infos]
    if len(set(names)) != len(names):
        raise _malformed("duplicate entry names")
    spans: list[tuple[int, int]] = []
    for info in infos:
        if info.flag_bits & 0x1:
            raise _malformed("an encrypted entry")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise _malformed("a compression method other than stored or deflate")
        start = info.header_offset
        header = payload[start : start + _LOCAL_HEADER_BYTES]
        if len(header) < _LOCAL_HEADER_BYTES or header[:4] != _LOCAL_HEADER:
            raise _malformed("an entry without its local header")
        name_len, extra_len = struct.unpack("<HH", header[26:30])
        spans.append(
            (start, start + _LOCAL_HEADER_BYTES + name_len + extra_len + info.compress_size)
        )
    spans.sort()
    if spans and spans[-1][1] > archive.start_dir:
        raise _malformed("entry data runs into the central directory")
    for (_, end), (next_start, _) in itertools.pairwise(spans):
        if end > next_start:
            raise _malformed("overlapping entry data")
    return infos


def rewrite_xlsx(payload: bytes, *, limit_bytes: int, stop: threading.Event | None = None) -> Path:
    """Re-write a workbook into a temporary file and return its path; the caller deletes it.

    Raises 422 `SCHEMA_INFERENCE_CONFLICT` for a structure the standard library refuses, 413
    `REJECT_RATE_EXCEEDED` as soon as the entries have expanded past `limit_bytes` in total,
    and `RewriteStopped` when `stop` is set between two pieces.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (zipfile.BadZipFile, ValueError, OSError, EOFError) as exc:
        raise _malformed("not a readable zip") from exc
    with archive:
        infos = _check_structure(payload, archive)
        descriptor, name = tempfile.mkstemp(prefix="upload-", suffix=".xlsx")
        os.close(descriptor)
        path = Path(name)
        try:
            _copy(archive, infos, path, limit_bytes, stop)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


def _copy(
    archive: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    path: Path,
    limit_bytes: int,
    stop: threading.Event | None,
) -> None:
    total = 0
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as writer:
        for info in infos:
            if info.is_dir():
                continue  # carries no data
            try:
                source = archive.open(info)
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError, ValueError) as exc:
                raise _malformed("an entry that cannot be opened") from exc
            entry_total = 0
            with source, writer.open(info.filename, "w", force_zip64=True) as target:
                while True:
                    if stop is not None and stop.is_set():
                        raise RewriteStopped
                    try:
                        piece = source.read(PIECE_BYTES)
                    except (
                        zipfile.BadZipFile,
                        RuntimeError,
                        NotImplementedError,
                        zlib.error,
                        EOFError,
                        ValueError,
                    ) as exc:
                        raise _malformed("an entry whose data does not match its header") from exc
                    if not piece:
                        break
                    entry_total += len(piece)
                    total += len(piece)
                    if total > limit_bytes:
                        raise _too_large(limit_bytes)
                    target.write(piece)
            # the library checks a stated size that is too small, not one that is too large
            if entry_total != info.file_size:
                raise _malformed("an entry whose data does not match its header")


@contextlib.contextmanager
def rewritten_xlsx(
    payload: bytes, *, limit_bytes: int, stop: threading.Event | None = None
) -> Iterator[Path]:
    """The re-written file for the length of the block; deleted on every way out of it."""
    path = rewrite_xlsx(payload, limit_bytes=limit_bytes, stop=stop)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def rewrite_to_bytes(
    payload: bytes, *, limit_bytes: int, stop: threading.Event | None = None
) -> bytes:
    """The re-written workbook as bytes, for a reader that takes bytes (the rate-table import).
    The temporary file is deleted before this returns."""
    with rewritten_xlsx(payload, limit_bytes=limit_bytes, stop=stop) as path:
        return path.read_bytes()


# ---------------------------------------------------------------------------------------
# off the event loop
# ---------------------------------------------------------------------------------------
_pool: ThreadPoolExecutor | None = None
_pool_guard = threading.Lock()
_in_flight = 0


def _executor() -> ThreadPoolExecutor:
    """Created on first use, never at import: a forked worker child makes its own."""
    global _pool
    with _pool_guard:
        if _pool is None:
            _pool = ThreadPoolExecutor(
                max_workers=_POOL_THREADS, thread_name_prefix="upload-reader"
            )
        return _pool


def shutdown_pool() -> None:
    """Drop work that has not started and let the running reads end on their own."""
    global _pool
    with _pool_guard:
        pool, _pool = _pool, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


def _reset_after_fork() -> None:
    """A forked child inherits neither the parent's threads nor the slots they hold."""
    global _pool, _pool_guard, _in_flight
    _pool = None
    _pool_guard = threading.Lock()
    _in_flight = 0


os.register_at_fork(after_in_child=_reset_after_fork)


def _release(_: object) -> None:
    global _in_flight
    with _pool_guard:
        _in_flight -= 1


async def run_bounded[T](function: Callable[..., T], /, *args: object) -> T:
    """Run `function(*args, stop=<event>)` on the reader pool.

    A slot is held until the work ends, whether or not the caller is still waiting, so the pool
    and its queue stay bounded by `MAX_IN_FLIGHT`. When the caller is cancelled the stop flag is
    set; work that has not started is dropped, and a re-write stops at its next piece.
    """
    global _in_flight
    with _pool_guard:
        if _in_flight >= MAX_IN_FLIGHT:
            busy = True
        else:
            busy = False
            _in_flight += 1
    if busy:
        raise PlatformError(
            "UPLOAD_READ_BUSY",
            "Uploads are being read at capacity",
            503,
            "Too many uploads are being read at once. Retry shortly.",
            headers={"Retry-After": "5"},
        )
    stop = threading.Event()
    try:
        future = _executor().submit(functools.partial(function, *args, stop=stop))
    except BaseException:
        _release(None)
        raise
    future.add_done_callback(_release)
    try:
        return await asyncio.wrap_future(future)
    except asyncio.CancelledError:
        stop.set()
        future.cancel()
        raise
