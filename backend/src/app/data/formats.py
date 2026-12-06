"""Reading the formats FR-28 accepts.

> CSV, TSV, parquet, and Excel (`.xlsx`, first sheet or a named sheet) for
> `upload`/`object_store` sources, and any query result for `sql`. Compressed variants
> (`.gz`, `.zst`) are transparently handled.

Every reader takes **bytes** rather than a path. Uploads arrive over HTTP and object-store
reads arrive as streams; neither is a file on this machine, and a signature that takes a
path invites a temporary file whose lifetime somebody has to own.

The one exception is a workbook (FR-2188): its reader is handed a file the platform wrote. The
bounded re-write in `xlsx_bound.py` creates that file with the standard library's secure
temporary-file call, hands it to the reader and deletes it on every way out (success, a
refusal, an exception, a cancelled request); it is never named from request text.

Parsing is deliberately permissive: dates that do not match are read as strings and become
nulls, which `pricing_core.data.ingest.partition_rejects` then quarantines with a reason.
Failing the whole file because one row has a bad date would discard 4.8 million good rows
to punish seventeen.
"""

from __future__ import annotations

import gzip
import io
import threading
from typing import Final

import polars as pl
import zstandard

from app.config import load_settings
from app.data import xlsx_bound
from app.errors import PlatformError

__all__ = ["SUPPORTED_SUFFIXES", "read_tabular", "read_tabular_off_loop"]

SUPPORTED_SUFFIXES: Final[tuple[str, ...]] = (
    ".csv",
    ".tsv",
    ".txt",
    ".parquet",
    ".pqt",
    ".xlsx",
)

#: A compressed upload that expands beyond this is refused rather than decompressed. A
#: 100 kB file that becomes 40 GB in memory is a decompression bomb, and an ingestion
#: endpoint that accepts uploads is exactly where one arrives.
MAX_DECOMPRESSED_BYTES: Final = 2 * 1024**3


def _xlsx_limit_bytes(limit_mib: int | None = None) -> int:
    """What an uploaded workbook may expand to, in total (FR-2188): one typed setting, the
    caller's when it passes one (the app's own `Settings`), otherwise the environment's."""
    if limit_mib is None:
        limit_mib = load_settings().upload_xlsx_max_expanded_mib
    return limit_mib * xlsx_bound.MIB


def _is_workbook(name: str) -> bool:
    lowered = name.lower()
    return lowered.endswith((".xlsx", ".xlsx.gz", ".xlsx.zst"))


def _limit_for(inner_name: str, xlsx_limit_mib: int | None) -> int:
    """A compressed workbook is held to the workbook limit at its outer layer too."""
    if inner_name.lower().endswith(".xlsx"):
        return _xlsx_limit_bytes(xlsx_limit_mib)
    return MAX_DECOMPRESSED_BYTES


#: How much of a `.gz` upload is expanded at a time, so the limit is checked while it grows and
#: not after the whole expansion is in memory (FD-2031).
_GZIP_PIECE_BYTES: Final = 1024**2


def _decompress(
    data: bytes, name: str, xlsx_limit_mib: int | None = None
) -> tuple[bytes, str]:
    """Transparently handle `.gz` and `.zst`, returning the inner name (FR-28)."""
    lowered = name.lower()
    if lowered.endswith(".gz"):
        inner = name[: -len(".gz")]
        return _gunzip_bounded(data, _limit_for(inner, xlsx_limit_mib)), inner
    if lowered.endswith(".zst"):
        inner = name[: -len(".zst")]
        limit = _limit_for(inner, xlsx_limit_mib)
        _refuse_if_zstd_states_more_than(data, limit)
        decompressor = zstandard.ZstdDecompressor()
        try:
            expanded = decompressor.decompress(data, max_output_size=limit)
        except zstandard.ZstdError as exc:
            # A frame that states no content size fails the same way whether it expands past the
            # limit or is damaged: read it in pieces to tell which.
            _refuse_if_zstd_oversized(data, limit)
            raise PlatformError(
                "SCHEMA_INFERENCE_CONFLICT",
                "The file could not be read",
                422,
                "The zstd frame is damaged or incomplete.",
            ) from exc
        _refuse_if_oversized(len(expanded), limit)
        return expanded, inner
    return data, name


def _refuse_if_zstd_states_more_than(data: bytes, limit: int) -> None:
    """A frame whose header states a size past `limit` is refused before it is expanded."""
    try:
        stated = zstandard.frame_content_size(data)
    except zstandard.ZstdError:
        return  # not a frame: the expansion below refuses it
    if stated > limit:
        _refuse_if_oversized(stated, limit)


def _refuse_if_zstd_oversized(data: bytes, limit: int) -> None:
    """Refuse 413 if the frame expands past `limit`; return if it ends or fails first."""
    total = 0
    try:
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(data)) as reader:
            while piece := reader.read(_GZIP_PIECE_BYTES):
                total += len(piece)
                _refuse_if_oversized(total, limit)
    except zstandard.ZstdError:
        return


def _gunzip_bounded(data: bytes, limit: int | None = None) -> bytes:
    """Expand a gzip payload in pieces, refusing as soon as the output passes the limit.

    `gzip.decompress` expands everything before a limit can look at it; here at most the limit
    plus one piece is held when the refusal is raised. Concatenated members expand as they do
    there.
    """
    pieces: list[bytes] = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as reader:
        while piece := reader.read(_GZIP_PIECE_BYTES):
            total += len(piece)
            _refuse_if_oversized(total, limit)
            pieces.append(piece)
    return b"".join(pieces)


def _refuse_if_oversized(size: int, limit: int | None = None) -> None:
    limit = MAX_DECOMPRESSED_BYTES if limit is None else limit
    if size > limit:
        raise PlatformError(
            "REJECT_RATE_EXCEEDED",
            "Decompressed upload is too large",
            413,
            f"The archive expands beyond the {limit} byte limit. Ingest it from "
            "an object store rather than as an upload.",
        )


def read_tabular(
    data: bytes,
    filename: str,
    *,
    sheet: str | None = None,
    xlsx_limit_mib: int | None = None,
) -> pl.DataFrame:
    """Read an uploaded file into a frame, choosing the reader by suffix (FR-28).

    `xlsx_limit_mib` is the expanded-size limit of a workbook (FR-2188), in MiB; a caller that
    holds the application's `Settings` passes its value, and without one the environment's
    setting applies."""
    return _read(data, filename, sheet, None, xlsx_limit_mib)


async def read_tabular_off_loop(
    data: bytes,
    filename: str,
    *,
    sheet: str | None = None,
    xlsx_limit_mib: int | None = None,
) -> pl.DataFrame:
    """`read_tabular`, with a workbook read on the bounded reader pool (FR-2188).

    A workbook parse holds a thread for as long as the reader takes, so it never runs on the
    event loop; the pool is bounded and answers 503 `UPLOAD_READ_BUSY` when full. Every other
    format is read where the caller is, as before.
    """
    if not _is_workbook(filename):
        return read_tabular(data, filename, sheet=sheet, xlsx_limit_mib=xlsx_limit_mib)
    return await xlsx_bound.run_bounded(_read_for_pool, data, filename, sheet, xlsx_limit_mib)


def _read_for_pool(
    data: bytes,
    filename: str,
    sheet: str | None,
    xlsx_limit_mib: int | None,
    *,
    stop: threading.Event,
) -> pl.DataFrame:
    return _read(data, filename, sheet, stop, xlsx_limit_mib)


def _read(
    data: bytes,
    filename: str,
    sheet: str | None,
    stop: threading.Event | None,
    xlsx_limit_mib: int | None,
) -> pl.DataFrame:
    payload, name = _decompress(data, filename, xlsx_limit_mib)
    lowered = name.lower()

    try:
        if lowered.endswith((".parquet", ".pqt")):
            return pl.read_parquet(io.BytesIO(payload))
        if lowered.endswith(".xlsx"):
            # The reader opens the archive the platform re-wrote, not the upload (FR-2188).
            # `sheet_name=None` reads the first sheet, which is FR-28's default.
            with xlsx_bound.rewritten_xlsx(
                payload, limit_bytes=_xlsx_limit_bytes(xlsx_limit_mib), stop=stop
            ) as path:
                return pl.read_excel(path, sheet_name=sheet, infer_schema_length=0)
        if lowered.endswith((".tsv", ".txt")):
            return _read_delimited(payload, separator="\t")
        if lowered.endswith(".csv"):
            return _read_delimited(payload, separator=",")
    except PlatformError:
        raise
    except Exception as exc:
        raise PlatformError(
            "SCHEMA_INFERENCE_CONFLICT",
            "The file could not be read",
            422,
            f"{type(exc).__name__} while reading {filename!r}. The file may be corrupt, "
            "or its extension may not match its contents.",
        ) from exc

    raise PlatformError(
        "SCHEMA_INFERENCE_CONFLICT",
        "Unsupported file type",
        422,
        f"{filename!r} is not one of {list(SUPPORTED_SUFFIXES)} (FR-28).",
    )


def _read_delimited(payload: bytes, *, separator: str) -> pl.DataFrame:
    """Read delimited text with **everything as a string**.

    Type inference happens later, from the confirmed schema (FR-29). Letting the CSV
    reader guess means a policy id of `007` becomes `7`, and a column that is numeric in
    this extract and alphanumeric in the next changes type between versions of the same
    dataset — which is a schema change nobody made.
    """
    return pl.read_csv(
        io.BytesIO(payload),
        separator=separator,
        infer_schema=False,
        try_parse_dates=False,
        null_values=["", "NA", "N/A", "NULL", "null"],
        truncate_ragged_lines=False,
    )
