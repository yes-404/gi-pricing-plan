"""A workbook upload is bounded in expanded size and entry count before a reader opens it (FR-2188).

An `.xlsx` is a zip archive whose stated sizes the sender writes. The expanded size and the entry
count of the archive are bounded before a reader opens it: the archive is checked and re-written
in pieces, and the reader is handed the file the platform wrote.

Every refusal test replaces the reader with a COUNTING spy that returns a sentinel frame and
never raises. The call count is asserted first and on its own line: a refusal that still reaches
the reader is wrong whatever status it ends with. The outcome is captured, not raised through
`pytest.raises`, so on the code that does not refuse, the first assertion that fails is the call
count and not a "did not raise".

The expanded-size limit is patched down (`formats._xlsx_limit_bytes`) so a few-megabyte
expansion stands for the real one.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import struct
import tempfile
import threading
import time
import tracemalloc
import warnings
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from openpyxl import Workbook

from app.data import formats
from app.errors import PlatformError

MIB = 1024**2
_SENTINEL = pl.DataFrame({"sentinel": ["1"]})


# ---------------------------------------------------------------------------------------
# archives
# ---------------------------------------------------------------------------------------
def _small_workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["a", "b"])
    sheet.append([1, 2])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


_WORKBOOK = _small_workbook()
_PARTS = [
    (info.filename, zipfile.ZipFile(io.BytesIO(_WORKBOOK)).read(info.filename))
    for info in zipfile.ZipFile(io.BytesIO(_WORKBOOK)).infolist()
]


def _zip(
    entries: list[tuple[str, bytes]],
    method: int = zipfile.ZIP_DEFLATED,
    *,
    unseekable: bool = False,
    force_zip64: bool = False,
) -> bytes:
    out = io.BytesIO()
    sink: Any = out
    if unseekable:

        class _Unseekable(io.RawIOBase):
            def write(self, data: Any) -> int:
                return out.write(data)

            def writable(self) -> bool:
                return True

            def seekable(self) -> bool:
                return False

            def tell(self) -> int:
                return out.tell()

        sink = _Unseekable()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(sink, "w", method) as writer:
            for name, data in entries:
                info = zipfile.ZipInfo(name)
                info.compress_type = method
                with writer.open(info, "w", force_zip64=force_zip64) as handle:
                    handle.write(data)
    return out.getvalue()


def _patch(data: bytes, signature: bytes, offset: int, value: int, fmt: str) -> bytes:
    patched = bytearray(data)
    position = 0
    while (position := bytes(patched).find(signature, position)) != -1:
        struct.pack_into(fmt, patched, position + offset, value)
        position += 4
    return bytes(patched)


_LOCAL, _CENTRAL = b"PK\x03\x04", b"PK\x01\x02"


def _bomb(size: int = 4 * MIB) -> bytes:
    return _zip([("xl/worksheets/sheet1.xml", b"\0" * size)])


def _shared_header(entries: int, blocks: int) -> bytes:
    """`entries` central records that all point at ONE local header holding a stream of empty
    deflate blocks: each record would inflate the same stream again."""
    stream = b"\x00\x00\x00\xff\xff" * blocks + b"\x01\x00\x00\xff\xff"
    name = b"a"
    local = (
        struct.pack("<4sHHHHHIIIHH", _LOCAL, 20, 0, 8, 0, 0, 0, len(stream), 0, len(name), 0) + name
    )
    body = local + stream
    central = b"".join(
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            _CENTRAL,
            20,
            20,
            0,
            8,
            0,
            0,
            0,
            len(stream),
            0,
            len(b"n%03d" % k),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + b"n%03d" % k
        for k in range(entries)
    )
    end = struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, entries, entries, len(central), len(body), 0
    )
    return body + central + end


def _nested_overlap() -> bytes:
    """A stored entry whose data holds another complete local record; both are listed."""
    name_b = b"b.xml"
    data_b = zlib.compress(b"x" * 100)[2:-4]
    crc_b = zlib.crc32(b"x" * 100)
    record_b = (
        struct.pack(
            "<4sHHHHHIIIHH", _LOCAL, 20, 0, 8, 0, 0, crc_b, len(data_b), 100, len(name_b), 0
        )
        + name_b
        + data_b
    )
    name_a = b"a.bin"
    crc_a = zlib.crc32(record_b)
    local_a = (
        struct.pack(
            "<4sHHHHHIIIHH",
            _LOCAL,
            20,
            0,
            0,
            0,
            0,
            crc_a,
            len(record_b),
            len(record_b),
            len(name_a),
            0,
        )
        + name_a
    )
    body = local_a + record_b
    offset_b = len(local_a)
    central_a = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            _CENTRAL,
            20,
            20,
            0,
            0,
            0,
            0,
            crc_a,
            len(record_b),
            len(record_b),
            len(name_a),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + name_a
    )
    central_b = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            _CENTRAL,
            20,
            20,
            0,
            8,
            0,
            0,
            crc_b,
            len(data_b),
            100,
            len(name_b),
            0,
            0,
            0,
            0,
            0,
            offset_b,
        )
        + name_b
    )
    central = central_a + central_b
    end = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 2, 2, len(central), len(body), 0)
    return body + central + end


def _central_records(data: bytes) -> list[tuple[int, str]]:
    records = []
    position = data.find(_CENTRAL)
    while position != -1 and data[position : position + 4] == _CENTRAL:
        name_len, extra_len, comment_len = struct.unpack(
            "<HHH", data[position + 28 : position + 34]
        )
        records.append((position, data[position + 46 : position + 46 + name_len].decode()))
        position += 46 + name_len + extra_len + comment_len
    return records


def _zip64_sizes(data: bytes, name: str, uncompressed: int, compressed: int) -> bytes:
    """The named central record's 32-bit sizes set to 0xFFFFFFFF and a zip64 extra carrying the
    given values."""
    patched = bytearray(data)
    position, _ = next(r for r in _central_records(data) if r[1] == name)
    name_len, extra_len = struct.unpack("<HH", data[position + 28 : position + 32])
    struct.pack_into("<II", patched, position + 20, 0xFFFFFFFF, 0xFFFFFFFF)
    extra = struct.pack("<HHQQ", 1, 16, uncompressed, compressed)
    insert_at = position + 46 + name_len + extra_len
    patched[insert_at:insert_at] = extra
    struct.pack_into("<H", patched, position + 30, extra_len + len(extra))
    end = bytes(patched).rfind(b"PK\x05\x06")
    central_size, _ = struct.unpack_from("<II", patched, end + 12)
    struct.pack_into("<I", patched, end + 12, central_size + len(extra))
    return bytes(patched)


# ---------------------------------------------------------------------------------------
# the spy, the capture and the limit
# ---------------------------------------------------------------------------------------
class _Spy:
    """Stands for polars' `read_excel`: counts the calls, remembers what it was handed, and
    returns a sentinel. It never raises, because `read_tabular` turns a raising reader into a
    422 and a refusal test must not be satisfied by that."""

    def __init__(self) -> None:
        self.calls = 0
        self.sources: list[Any] = []
        self.paths: list[str] = []
        self.entries: list[list[tuple[str, int, int]]] = []

    def __call__(self, source: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        self.calls += 1
        self.sources.append(source)
        if isinstance(source, (str, os.PathLike)) and os.path.exists(source):
            self.paths.append(os.fspath(source))
            with zipfile.ZipFile(source) as archive:
                self.entries.append(
                    [(i.filename, i.file_size, i.compress_type) for i in archive.infolist()]
                )
        return _SENTINEL


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    reader = _Spy()
    monkeypatch.setattr(pl, "read_excel", reader)
    return reader


def _limit(monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    # `raising=False`: where the limit is not a function of its own, the patch changes nothing
    # and the assertions below are what fail.
    monkeypatch.setattr(formats, "_xlsx_limit_bytes", lambda limit_mib=None: size, raising=False)


def _capture(data: bytes, name: str = "book.xlsx") -> PlatformError | pl.DataFrame:
    try:
        return formats.read_tabular(data, name)
    except PlatformError as error:
        return error


def _capture_anything(data: bytes, name: str) -> object:
    """Whatever the read raised, as a value: an exception that is not a coded refusal is then
    what `_refused` reports, at its own assertion."""
    try:
        return formats.read_tabular(data, name)
    except Exception as error:
        return error


def _refused(outcome: object, status: int, code: str) -> None:
    assert isinstance(outcome, PlatformError), f"read instead of refused: {outcome!r}"
    assert (outcome.status_code, outcome.code) == (status, code)


_BAD_STRUCTURE = (422, "SCHEMA_INFERENCE_CONFLICT")


# ---------------------------------------------------------------------------------------
# the expanded-size limit
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
def test_an_entry_that_expands_past_the_limit_is_refused_before_the_reader(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    _limit(monkeypatch, 1 * MIB)
    data = _bomb(4 * MIB)
    assert len(data) < 64 * 1024  # a few kilobytes on the wire
    outcome = _capture(data)
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_the_limit_is_exact_and_counts_every_entry_as_one_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expanded = sum(len(d) for _, d in _PARTS)
    _limit(monkeypatch, expanded)
    assert formats.read_tabular(_WORKBOOK, "book.xlsx").shape == (1, 2)
    _limit(monkeypatch, expanded - 1)
    with pytest.raises(PlatformError) as refusal:
        formats.read_tabular(_WORKBOOK, "book.xlsx")
    assert (refusal.value.status_code, refusal.value.code) == (413, "REJECT_RATE_EXCEEDED")
    # five entries of a quarter of the limit each: no entry is over the limit, the total is
    _limit(monkeypatch, 1 * MIB)
    quarters = _zip([(f"p{i}", b"\0" * (MIB // 4) + bytes([i])) for i in range(5)])
    outcome = _capture(quarters)
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_the_default_limit_is_the_typed_setting() -> None:
    from app.config import Settings

    assert "upload_xlsx_max_expanded_mib" in Settings.model_fields
    default = Settings.model_fields["upload_xlsx_max_expanded_mib"].default
    assert default >= 1
    assert formats._xlsx_limit_bytes() == default * MIB


@pytest.mark.req("FR-2188")
def test_the_default_limit_is_the_measured_one() -> None:
    from app.config import Settings

    # 128 MiB: at 256 MiB a one-sheet numeric workbook read to 501 MiB over baseline, past the
    # 400 MiB each of four readers may use (#2035 measurement); at 128 MiB it read to 259.
    assert Settings.model_fields["upload_xlsx_max_expanded_mib"].default == 128


@pytest.mark.req("FR-2188")
def test_the_environment_sets_the_limit(monkeypatch: pytest.MonkeyPatch, spy: _Spy) -> None:
    monkeypatch.setenv("GIP_UPLOAD_XLSX_MAX_EXPANDED_MIB", "1")
    outcome = _capture(_bomb(4 * MIB))
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


# ---------------------------------------------------------------------------------------
# what a header may claim
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
def test_a_stated_size_the_data_does_not_match_is_refused(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    _limit(monkeypatch, 1 * MIB)
    data = _patch(_patch(_bomb(), _LOCAL, 22, 100, "<I"), _CENTRAL, 24, 100, "<I")
    outcome = _capture(data)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_a_size_lie_with_a_matching_checksum_writes_only_the_honest_bytes(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    _limit(monkeypatch, 1 * MIB)
    crc = zlib.crc32(b"\0" * 100)
    data = _patch(_patch(_bomb(), _CENTRAL, 16, crc, "<I"), _LOCAL, 14, crc, "<I")
    data = _patch(_patch(data, _LOCAL, 22, 100, "<I"), _CENTRAL, 24, 100, "<I")
    outcome = _capture(data)
    assert spy.calls == 1
    assert outcome is _SENTINEL
    # what the reader was handed holds 100 bytes of that entry, not the 4 MiB it was packed from
    assert spy.entries, "the reader was not handed a file"
    assert spy.entries[0] == [("xl/worksheets/sheet1.xml", 100, zipfile.ZIP_DEFLATED)]


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize(
    ("where", "value", "refused"),
    [
        ("central", 10, True),
        ("central", 100, True),
        ("both", 10, True),
        ("both", 100, True),
        ("local", 10, False),
        ("local", 100, False),
    ],
)
def test_a_compressed_size_the_central_directory_gets_wrong_is_refused(
    spy: _Spy, where: str, value: int, refused: bool
) -> None:
    data = _WORKBOOK
    if where in ("central", "both"):
        data = _patch(data, _CENTRAL, 20, value, "<I")
    if where in ("local", "both"):
        data = _patch(data, _LOCAL, 18, value, "<I")
    outcome = _capture(data)
    if refused:
        assert spy.calls == 0
        _refused(outcome, *_BAD_STRUCTURE)
    else:  # the reader never uses the local header's size: the file is read from the central one
        assert spy.calls == 1
        assert outcome is _SENTINEL


@pytest.mark.req("FR-2188")
def test_a_central_uncompressed_size_larger_than_the_entry_is_refused_though_the_checksum_matches(
    spy: _Spy,
) -> None:
    records = _central_records(_WORKBOOK)
    infos = zipfile.ZipFile(io.BytesIO(_WORKBOOK)).infolist()
    for index in (0, len(records) - 1):  # a middle entry, and the last one
        data = bytearray(_WORKBOOK)
        struct.pack_into("<I", data, records[index][0] + 24, infos[index].file_size + 1000)
        outcome = _capture(bytes(data))
        assert spy.calls == 0
        _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_a_central_size_larger_than_the_data_is_refused_on_a_middle_and_the_last_entry(
    spy: _Spy,
) -> None:
    records = _central_records(_WORKBOOK)
    infos = zipfile.ZipFile(io.BytesIO(_WORKBOOK)).infolist()
    for index in (0, len(records) - 1):  # a middle entry, and the last one
        data = bytearray(_WORKBOOK)
        struct.pack_into("<I", data, records[index][0] + 20, infos[index].compress_size + 5000)
        outcome = _capture(bytes(data))
        assert spy.calls == 0
        _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_zip64_sizes_that_lie_are_refused_and_true_ones_are_read(spy: _Spy) -> None:
    name = "xl/worksheets/sheet1.xml"
    info = zipfile.ZipFile(io.BytesIO(_WORKBOOK)).getinfo(name)
    true = _zip64_sizes(_WORKBOOK, name, info.file_size, info.compress_size)
    assert _capture(true) is _SENTINEL
    assert spy.calls == 1
    for uncompressed, compressed in ((100, info.compress_size), (info.file_size, 10), (100, 10)):
        before = spy.calls
        outcome = _capture(_zip64_sizes(_WORKBOOK, name, uncompressed, compressed))
        assert spy.calls == before
        _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("side", ["central", "local"])
def test_a_name_that_differs_between_the_central_and_the_local_header_is_refused(
    spy: _Spy, side: str
) -> None:
    data = bytearray(_WORKBOOK)
    signature, offset = (_CENTRAL, 46) if side == "central" else (_LOCAL, 30)
    position = 0
    while (position := bytes(data).find(signature, position)) != -1:
        name_len = struct.unpack_from("<H", data, position + (28 if side == "central" else 26))[0]
        if bytes(data[position + offset : position + offset + name_len]).decode() == (
            "xl/worksheets/sheet1.xml"
        ):
            data[position + offset] ^= 0x01
        position += 4
    outcome = _capture(bytes(data))
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


# ---------------------------------------------------------------------------------------
# structure
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
def test_entries_that_share_one_local_header_are_refused_before_anything_is_inflated(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    constructed: list[int] = []
    real = zlib.decompressobj

    def counting(*a: Any, **k: Any) -> Any:
        constructed.append(1)
        return real(*a, **k)

    monkeypatch.setattr(zlib, "decompressobj", counting)
    data = _shared_header(200, 4_000_000)  # a 20 MB stream, 200 times over if each were read
    outcome = _capture(data)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)
    assert constructed == []


@pytest.mark.req("FR-2188")
def test_an_entry_inside_another_entrys_data_is_refused(spy: _Spy) -> None:
    outcome = _capture(_nested_overlap())
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_two_thousand_entries_are_read_and_the_next_is_refused_directory_entries_counting(
    spy: _Spy,
) -> None:
    pad = [(f"e{i}", b"") for i in range(2000 - len(_PARTS))]
    assert _capture(_zip(_PARTS + pad)) is _SENTINEL
    assert spy.calls == 1
    outcome = _capture(_zip(_PARTS + pad + [("one-more", b"")]))
    assert spy.calls == 1
    _refused(outcome, *_BAD_STRUCTURE)
    directories = [(f"d{i}/", b"") for i in range(2001 - len(_PARTS))]
    outcome = _capture(_zip(_PARTS + directories))
    assert spy.calls == 1
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_duplicate_entry_names_are_refused(spy: _Spy) -> None:
    outcome = _capture(_zip([*_PARTS, _PARTS[-1]]))
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_a_name_that_is_not_valid_utf8_is_refused_not_a_server_error(spy: _Spy) -> None:
    data = bytearray(_zip([("xl/worksheets/sheet1.xml", b"abc")]))
    for signature, flag_byte in ((_LOCAL, 7), (_CENTRAL, 9)):
        position = 0
        while (position := bytes(data).find(signature, position)) != -1:
            data[position + flag_byte] |= 0x08  # flag bit 11: the name is UTF-8
            position += 4
    for signature, name_at in ((_LOCAL, 30), (_CENTRAL, 46)):
        position = 0
        while (position := bytes(data).find(signature, position)) != -1:
            data[position + name_at] = 0xFF
            position += 4
    outcome = _capture(bytes(data))
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_an_encrypted_entry_is_refused(spy: _Spy) -> None:
    data = _patch(_patch(_WORKBOOK, _LOCAL, 6, 1, "<H"), _CENTRAL, 8, 1, "<H")
    outcome = _capture(data)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize(
    "payload",
    [b"", b"not a zip at all", _WORKBOOK[:-30], _WORKBOOK[: len(_WORKBOOK) // 3]],
    ids=["empty", "text", "cut-in-the-central-directory", "cut-inside-an-entry"],
)
def test_a_file_that_is_not_a_whole_zip_is_refused(spy: _Spy, payload: bytes) -> None:
    outcome = _capture(payload)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_a_password_protected_workbook_container_is_refused(spy: _Spy) -> None:
    ole = bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 512
    outcome = _capture(ole)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


# ---------------------------------------------------------------------------------------
# compression methods
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA], ids=["bzip2", "lzma"])
def test_an_entry_in_a_method_other_than_stored_or_deflate_is_refused_unread(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy, method: int
) -> None:
    ran: list[Any] = []
    import bz2
    import lzma

    def note(kind: str) -> Callable[..., None]:
        def hook(*a: Any, **k: Any) -> None:
            ran.append(kind)

        return hook

    monkeypatch.setattr(bz2, "BZ2Decompressor", note("bz2"))
    monkeypatch.setattr(lzma, "LZMADecompressor", note("lzma"))
    outcome = _capture(_zip(_PARTS, method=method))
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)
    assert ran == []  # no other decompressor runs on an upload


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("code", [9, 93, 99])
def test_an_unsupported_method_number_is_refused(spy: _Spy, code: int) -> None:
    data = _patch(_patch(_WORKBOOK, _LOCAL, 8, code, "<H"), _CENTRAL, 10, code, "<H")
    outcome = _capture(data)
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_stored_and_deflated_workbooks_are_read(method: int) -> None:
    assert formats.read_tabular(_zip(_PARTS, method=method), "book.xlsx").shape == (1, 2)


# ---------------------------------------------------------------------------------------
# what is read: the real reader, on archives a real writer can produce
# ---------------------------------------------------------------------------------------
def _twenty_thousand_rows() -> bytes:
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet()
    sheet.append(["a", "b", "c"])
    for i in range(20_000):
        sheet.append([i, f"v{i}", i * 0.5])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _positive_controls() -> dict[str, tuple[bytes, tuple[int, int]]]:
    parts = _PARTS
    comment = io.BytesIO()
    with zipfile.ZipFile(comment, "w", zipfile.ZIP_DEFLATED) as writer:
        for name, data in parts:
            writer.writestr(name, data)
        writer.comment = b"c" * 65535
    return {
        "plain": (_WORKBOOK, (1, 2)),
        "data-descriptor": (_zip(parts, unseekable=True), (1, 2)),
        "zip64": (_zip(parts, force_zip64=True), (1, 2)),
        "directory-entries": (_zip([("xl/", b""), ("xl/worksheets/", b""), *parts]), (1, 2)),
        "prefix-junk": (b"JUNK" * 100 + _WORKBOOK, (1, 2)),
        "archive-comment": (comment.getvalue(), (1, 2)),
        "20000-rows": (_twenty_thousand_rows(), (20_000, 3)),
    }


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("case", list(_positive_controls()))
def test_workbooks_a_real_writer_produces_are_read(case: str) -> None:
    data, shape = _positive_controls()[case]
    assert formats.read_tabular(data, "book.xlsx").shape == shape


@pytest.mark.req("FR-2188")
def test_the_archive_comment_and_directory_entries_are_not_carried_into_what_is_read(
    spy: _Spy,
) -> None:
    data, _ = _positive_controls()["archive-comment"]
    assert _capture(data) is _SENTINEL
    assert spy.entries, "the reader is handed a file, not the upload"
    # (the file is gone by now; what it held was recorded when the reader was called)
    assert [e[0] for e in spy.entries[0]] == [n for n, _ in _PARTS]


@pytest.mark.req("FR-2188")
def test_a_nested_archive_is_counted_as_bytes_and_never_opened(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    inner = _WORKBOOK
    outer = _zip([*_PARTS, ("embedded.xlsx", inner)])
    _limit(monkeypatch, sum(len(d) for _, d in _PARTS) + len(inner) - 1)
    outcome = _capture(outer)
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")  # the inner archive's bytes are in the total


# ---------------------------------------------------------------------------------------
# the temporary file
# ---------------------------------------------------------------------------------------
@pytest.fixture
def tmp_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def _leftovers(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir())


@pytest.mark.req("FR-2188")
def test_the_reader_is_handed_a_deflated_file_in_the_default_temporary_directory(
    tmp_root: Path, spy: _Spy
) -> None:
    assert _capture(_WORKBOOK) is _SENTINEL
    assert spy.calls == 1
    assert [type(s) for s in spy.sources] != [io.BytesIO], "the reader is handed the upload"
    assert len(spy.paths) == 1, "the reader was not handed a file path"
    assert Path(spy.paths[0]).parent == tmp_root
    assert {method for _, _, method in spy.entries[0]} == {zipfile.ZIP_DEFLATED}


@pytest.mark.req("FR-2188")
def test_the_temporary_file_is_gone_after_a_read_a_refusal_and_a_reader_that_raises(
    tmp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert formats.read_tabular(_WORKBOOK, "book.xlsx").shape == (1, 2)
    assert _leftovers(tmp_root) == []
    _limit(monkeypatch, 1 * MIB)
    _refused(_capture(_bomb()), 413, "REJECT_RATE_EXCEEDED")
    assert _leftovers(tmp_root) == []
    _refused(_capture(_zip([*_PARTS, _PARTS[-1]])), *_BAD_STRUCTURE)
    assert _leftovers(tmp_root) == []

    def broken(*args: Any, **kwargs: Any) -> pl.DataFrame:
        raise RuntimeError("the reader fails")

    monkeypatch.setattr(pl, "read_excel", broken)
    _refused(_capture(_WORKBOOK), *_BAD_STRUCTURE)
    assert _leftovers(tmp_root) == []


@pytest.mark.req("FR-2188")
def test_the_temporary_file_is_gone_after_a_cancelled_request(
    tmp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()

    def slow(source: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        started.set()
        release.wait(10)
        return _SENTINEL

    monkeypatch.setattr(pl, "read_excel", slow)

    async def scenario() -> None:
        task = asyncio.ensure_future(formats.read_tabular_off_loop(_WORKBOOK, "book.xlsx"))
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(500):  # the thread removes its own file when it ends
            if not _leftovers(tmp_root):
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert _leftovers(tmp_root) == []


@pytest.mark.req("FR-2188")
def test_the_rewrite_stops_at_its_next_piece_when_asked(
    tmp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.data import xlsx_bound

    monkeypatch.setattr(xlsx_bound, "PIECE_BYTES", 64 * 1024)
    stop = threading.Event()
    stop.set()
    with pytest.raises(xlsx_bound.RewriteStopped):
        xlsx_bound.rewrite_xlsx(_bomb(4 * MIB), limit_bytes=64 * MIB, stop=stop)
    assert _leftovers(tmp_root) == []


@pytest.mark.req("FR-2188")
def test_the_file_is_made_with_the_secure_temporary_call_and_no_name_from_the_request(
    tmp_root: Path, spy: _Spy
) -> None:
    formats.read_tabular(_WORKBOOK, "../../etc/passwd-AAAA-BBBB.xlsx")
    assert len(spy.paths) == 1, "the reader was not handed a file"
    name = Path(spy.paths[0]).name
    assert "AAAA" not in name
    assert "passwd" not in name
    assert Path(spy.paths[0]).parent == tmp_root


# ---------------------------------------------------------------------------------------
# memory
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
def test_a_large_expansion_is_refused_with_only_a_few_pieces_in_memory(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    _limit(monkeypatch, 1 * MIB)
    data = _bomb(64 * MIB)
    assert len(data) < 128 * 1024
    tracemalloc.start()
    try:
        outcome = _capture(data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")
    assert peak < 8 * MIB, f"{peak} bytes were held before the refusal"


# ---------------------------------------------------------------------------------------
# a compressed workbook: the outer layer is held to the same limit
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("outer", ["gz", "zst"])
def test_a_compressed_workbook_is_held_to_the_workbook_limit_at_its_outer_layer(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy, outer: str
) -> None:
    import gzip

    import zstandard

    _limit(monkeypatch, 1 * MIB)
    # a hand-made payload that is NOT a zip: its expansion alone passes the workbook limit and
    # stays under the 2 GiB limit of the other compressed formats
    raw = b"\0" * (4 * MIB)
    packed = gzip.compress(raw) if outer == "gz" else zstandard.ZstdCompressor().compress(raw)
    outcome = _capture(packed, f"book.xlsx.{outer}")
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_a_zstd_frame_without_a_content_size_is_held_to_the_limit_and_a_damaged_one_is_refused(
    monkeypatch: pytest.MonkeyPatch, spy: _Spy
) -> None:
    import zstandard

    _limit(monkeypatch, 1 * MIB)
    sizeless = zstandard.ZstdCompressor(write_content_size=False)
    outcome = _capture_anything(sizeless.compress(b"\0" * (4 * MIB)), "book.xlsx.zst")
    assert spy.calls == 0
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")
    damaged = sizeless.compress(_WORKBOOK)[:-8]
    outcome = _capture_anything(damaged, "book.xlsx.zst")
    assert spy.calls == 0
    _refused(outcome, *_BAD_STRUCTURE)


def _zstd_frame_stating(size: int) -> bytes:
    """A zstd frame whose header carries `size` as its content size, with an empty last block."""
    return b"\x28\xb5\x2f\xfd" + b"\xe0" + struct.pack("<Q", size) + b"\x01\x00\x00"


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("size", [3 * 1024**3 + 768 * MIB, 1024**4])
def test_a_zstd_outer_layer_that_states_a_size_past_the_limit_is_refused_413_under_an_address_cap(
    size: int,
) -> None:
    """The limit holds under a small address-space cap, set in a child process of the test."""
    import resource

    frame = _zstd_frame_stating(size)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pid = os.fork()
    if pid == 0:
        outcome = 1
        try:
            resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
            try:
                formats._decompress(frame, "book.xlsx.zst")
            except PlatformError as error:
                outcome = (
                    0 if (error.status_code, error.code) == (413, "REJECT_RATE_EXCEEDED") else 2
                )
            except BaseException:
                outcome = 3
        finally:
            os._exit(outcome)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0


@pytest.mark.req("FR-2188")
def test_a_zstd_workbook_without_a_content_size_under_the_limit_is_read(spy: _Spy) -> None:
    import zstandard

    packed = zstandard.ZstdCompressor(write_content_size=False).compress(_WORKBOOK)
    assert _capture(packed, "book.xlsx.zst") is _SENTINEL
    assert spy.calls == 1


@pytest.mark.req("FR-2188")
def test_the_request_body_limit_and_the_expansion_limit_have_different_codes() -> None:
    from app.api import body_limit

    assert body_limit._CODE == "PAYLOAD_TOO_LARGE"
    assert "REJECT_RATE_EXCEEDED" not in {body_limit._CODE}


# ---------------------------------------------------------------------------------------
# off the event loop
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
def test_a_reader_that_blocks_does_not_stop_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def sleepy(source: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        time.sleep(0.5)  # releases the interpreter lock, as the real readers do
        assert threading.current_thread().name.startswith("upload-reader")
        return _SENTINEL

    monkeypatch.setattr(pl, "read_excel", sleepy)

    async def scenario() -> float:
        gaps: list[float] = []
        stop = asyncio.Event()

        async def ticker() -> None:
            last = time.perf_counter()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        tick = asyncio.ensure_future(ticker())
        await asyncio.sleep(0.05)
        result = await formats.read_tabular_off_loop(_WORKBOOK, "book.xlsx")
        stop.set()
        await tick
        assert result is _SENTINEL
        return max(gaps)

    assert asyncio.run(scenario()) < 0.25


@pytest.mark.req("FR-2188")
def test_when_the_reader_pool_is_full_the_next_request_is_refused_busy(
    monkeypatch: pytest.MonkeyPatch, tmp_root: Path
) -> None:
    from app.data import xlsx_bound

    release = threading.Event()

    def blocked(source: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        release.wait(10)
        return _SENTINEL

    monkeypatch.setattr(pl, "read_excel", blocked)
    monkeypatch.setattr(xlsx_bound, "MAX_IN_FLIGHT", 2)

    async def scenario() -> PlatformError:
        first = [
            asyncio.ensure_future(formats.read_tabular_off_loop(_WORKBOOK, "book.xlsx"))
            for _ in range(2)
        ]
        await asyncio.sleep(0.2)
        try:
            with pytest.raises(PlatformError) as busy:
                await formats.read_tabular_off_loop(_WORKBOOK, "book.xlsx")
        finally:
            release.set()
            await asyncio.gather(*first)
        return busy.value

    busy = asyncio.run(scenario())
    assert _leftovers(tmp_root) == []  # the refused request made no file, and the others cleaned up
    assert (busy.status_code, busy.code) == (503, "UPLOAD_READ_BUSY")
    assert busy.headers.get("Retry-After")


@pytest.mark.req("FR-2188")
def test_the_busy_code_is_registered_where_the_other_data_codes_are() -> None:
    from app.errors import DATA_ERROR_CODES

    assert "UPLOAD_READ_BUSY" in DATA_ERROR_CODES


# ---------------------------------------------------------------------------------------
# the call sites: every reader of a workbook goes through the bound (a census)
# ---------------------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parents[2]
_READER_NAMES = ("read_excel", "load_workbook", "ZipFile")
# where a workbook reader or a zip opener may appear in source, and why (a census, FR-2188):
# every other file in the scanned trees must hold none.
_READER_SITES: dict[str, str] = {
    "backend/src/app/data/formats.py": "the bounded read of an uploaded workbook",
    "backend/src/app/data/xlsx_bound.py": "the re-write: the one place an upload's zip is opened",
    "packages/pricing-core/src/pricing_core/rate_tables/operations.py": (
        "the rate-table import and export; its input is the platform's own re-written file"
    ),
    "scripts/doc-id.py": "reads the repository's own archive of documents, never an upload",
}
_SCANNED = ("backend/src", "packages/pricing-core/src", "packages/model-schema/src", "scripts")


def _reader_calls(source: str) -> set[str]:
    import ast

    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            target = node.func
            name = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if name in _READER_NAMES:
                found.add(name)
    return found


def _reader_files(root: Path) -> dict[str, set[str]]:
    files: dict[str, set[str]] = {}
    for tree in _SCANNED:
        for path in sorted((root / tree).rglob("*.py")):
            names = _reader_calls(path.read_text(encoding="utf-8"))
            if names:
                files[path.relative_to(root).as_posix()] = names
    return files


@pytest.mark.req("FR-2188")
def test_every_reader_of_a_workbook_or_zip_is_a_listed_site() -> None:
    files = _reader_files(_ROOT)
    assert sorted(set(files) - set(_READER_SITES)) == [], "an unlisted reader of a workbook"
    assert sorted(set(_READER_SITES) - set(files)) == [], "a listed site that reads nothing"


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize(
    "planted", ["pl.read_excel(x)", "load_workbook(x)", "zipfile.ZipFile(x)", "ZipFile(x)"]
)
def test_the_reader_census_reports_each_planted_shape(planted: str) -> None:
    assert _reader_calls(f"def f(x):\n    return {planted}\n") != set()
    assert _reader_calls("def f(x):\n    return x.read()\n") == set()


@pytest.mark.req("FR-2188")
def test_the_callers_of_the_tabular_reader_are_the_three_known_ones() -> None:
    import re

    callers = sorted(
        path.relative_to(_ROOT).as_posix()
        for tree in _SCANNED
        for path in (_ROOT / tree).rglob("*.py")
        if re.search(r"\bread_tabular(_off_loop)?\(", path.read_text(encoding="utf-8"))
        and path.name != "formats.py"
    )
    assert callers == ["backend/src/app/api/datasets.py", "backend/src/app/data/ingestion.py"]


# ---------------------------------------------------------------------------------------
# the rate-table import: its own, lower limit, and no database connection while it parses
# ---------------------------------------------------------------------------------------
class _World:
    """The rate-table service without a database: the units of work are counted, the stored
    baseline is a real table, and what would be persisted is captured."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, row_ids: tuple[int, ...] = (2,)) -> None:
        from types import SimpleNamespace

        from app.platform import rate_tables as service

        self.tables = [_baseline()]
        self.row_ids = row_ids
        self.versions_loaded = 0
        self.entered = 0
        self.open = 0
        self.persisted: list[Any] = []
        self.loaded = 0

        async def load_table(*_: Any) -> Any:
            return SimpleNamespace(id=1)

        async def load_version(*_: Any) -> Any:
            row_id = self.row_ids[min(self.versions_loaded, len(self.row_ids) - 1)]
            self.versions_loaded += 1
            return SimpleNamespace(id=row_id, seeded_from=None, version_number=1)

        async def to_version(*_: Any) -> Any:
            table = self.tables[min(self.loaded, len(self.tables) - 1)]
            self.loaded += 1
            return table

        async def threshold(*_: Any) -> int:
            return 0

        async def persist(*_: Any, **kwargs: Any) -> Any:
            self.persisted.append(kwargs["derived"])
            return kwargs["derived"]

        for name, replacement in (
            ("_load_table", load_table),
            ("_load_version", load_version),
            ("_to_version", to_version),
            ("_resolve_threshold", threshold),
            ("_persist_new_version", persist),
            ("_baseline_state", lambda *_: {}),
        ):
            monkeypatch.setattr(service, name, replacement)

    @contextlib.asynccontextmanager
    async def unit_of_work(self) -> Any:
        self.entered += 1
        self.open += 1
        try:
            yield object()
        finally:
            self.open -= 1


def _baseline(note: str = "baseline") -> Any:
    from decimal import Decimal

    from model_schema.rating import (
        RateTableKey,
        RateTableKeyType,
        RateTableStorageMode,
        RateTableValue,
        RateTableValueType,
        RateTableVersion,
    )

    return RateTableVersion(
        slug="age",
        version=1,
        rateable=True,
        storage=RateTableStorageMode.ROWS,
        keys=[RateTableKey(name="band", type=RateTableKeyType.STRING, banding_ref=None)],
        value=RateTableValue(
            name="relativity",
            type=RateTableValueType.RELATIVITY,
            unit="factor",
            min=Decimal("0.2"),
            max=Decimal("5.0"),
        ),
        rows=[{"band": "a", "relativity": "1.0"}, {"band": "b", "relativity": "1.2"}],
        change_note=note,
    )


def _export(table: Any) -> bytes:
    from pricing_core.rate_tables.operations import export_to_xlsx

    return export_to_xlsx(table)


def _import(
    world: _World, function: str, data: bytes, name: str = "table.xlsx"
) -> PlatformError | object:
    from app.platform import rate_tables as service

    call = getattr(service, function)

    async def run() -> object:
        if function == "import_preview":
            return await call(world, None, "age", 1, None, filename=name, content=data)
        return await call(
            world,
            None,
            type("A", (), {"id": 1})(),
            None,
            None,
            slug="age",
            version=1,
            filename=name,
            content=data,
        )

    try:
        return asyncio.run(run())
    except PlatformError as error:
        return error


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("function", ["import_preview", "import_confirmed"])
def test_a_rate_table_workbook_over_the_constant_is_refused_before_the_reader_and_persists_nothing(
    monkeypatch: pytest.MonkeyPatch, function: str
) -> None:
    from app.data import xlsx_bound

    calls: list[int] = []
    monkeypatch.setattr(
        "app.platform.rate_tables.import_from_xlsx",
        lambda *a, **k: calls.append(1),
        raising=False,
    )
    monkeypatch.setattr(
        "app.platform.rate_tables.import_confirmed_op",
        lambda *a, **k: calls.append(1),
        raising=False,
    )
    monkeypatch.setattr(xlsx_bound, "RATE_TABLE_MAX_EXPANDED_BYTES", 1 * MIB, raising=False)
    world = _World(monkeypatch)
    outcome = _import(world, function, _bomb(4 * MIB))
    assert calls == []
    assert world.persisted == []
    assert world.entered <= 1
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_the_rate_table_limit_is_a_32_mib_constant_below_the_dataset_default() -> None:
    from app.config import Settings
    from app.data import xlsx_bound

    assert xlsx_bound.RATE_TABLE_MAX_EXPANDED_BYTES == 32 * MIB
    assert (
        Settings.model_fields["upload_xlsx_max_expanded_mib"].default * MIB
    ) > xlsx_bound.RATE_TABLE_MAX_EXPANDED_BYTES


@pytest.mark.req("FR-2188")
def test_a_malformed_rate_table_workbook_is_refused_and_persists_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch)
    outcome = _import(world, "import_preview", _zip([*_PARTS, _PARTS[-1]]))
    assert world.persisted == []
    assert world.entered <= 1
    _refused(outcome, *_BAD_STRUCTURE)


@pytest.mark.req("FR-2188")
def test_the_bytes_form_for_the_rate_table_leaves_no_file_on_success_or_refusal(
    tmp_root: Path,
) -> None:
    from app.data import xlsx_bound

    rewritten = xlsx_bound.rewrite_to_bytes(_WORKBOOK, limit_bytes=32 * MIB)
    assert zipfile.is_zipfile(io.BytesIO(rewritten))
    assert _leftovers(tmp_root) == []
    with pytest.raises(PlatformError) as refusal:
        xlsx_bound.rewrite_to_bytes(_bomb(4 * MIB), limit_bytes=1 * MIB)
    assert (refusal.value.status_code, refusal.value.code) == (413, "REJECT_RATE_EXCEEDED")
    assert _leftovers(tmp_root) == []


# ---------------------------------------------------------------------------------------
# the rate-table import: the parse runs in the pool with no connection held, and the verdict
# keeps the received file's digest
# ---------------------------------------------------------------------------------------
@pytest.mark.req("FR-2188")
@pytest.mark.parametrize(
    ("function", "operation"),
    [("import_preview", "import_from_xlsx"), ("import_confirmed", "import_confirmed_op")],
)
def test_the_rate_table_parse_runs_in_the_pool_and_holds_no_connection(
    monkeypatch: pytest.MonkeyPatch, function: str, operation: str
) -> None:
    world = _World(monkeypatch)
    seen: list[tuple[str, int]] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append((threading.current_thread().name, world.open))
        raise ValueError("IMPORT_KEY_MISMATCH: stands for a parse")

    monkeypatch.setattr(f"app.platform.rate_tables.{operation}", spy)
    outcome = _import(world, function, _export(world.tables[0]))
    assert len(seen) == 1
    name, connections_open = seen[0]
    assert name.startswith("upload-reader")
    assert connections_open == 0
    _refused(outcome, 422, "IMPORT_KEY_MISMATCH")


@pytest.mark.req("FR-2188")
def test_a_rate_table_parse_does_not_stop_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch)

    def sleepy(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.5)  # releases the interpreter lock, as a blocked parse would on a thread
        raise ValueError("IMPORT_KEY_MISMATCH: stands for a parse")

    monkeypatch.setattr("app.platform.rate_tables.import_from_xlsx", sleepy)
    upload = _export(world.tables[0])

    async def scenario() -> float:
        from app.platform import rate_tables as service

        gaps: list[float] = []
        stop = asyncio.Event()

        async def ticker() -> None:
            last = time.perf_counter()
            while not stop.is_set():
                await asyncio.sleep(0.01)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        tick = asyncio.ensure_future(ticker())
        await asyncio.sleep(0.05)
        with contextlib.suppress(PlatformError):
            await service.import_preview(
                world, None, "age", 1, None, filename="t.xlsx", content=upload
            )
        stop.set()
        await tick
        return max(gaps)

    assert asyncio.run(scenario()) < 0.25


@pytest.mark.req("FR-2188")
def test_the_preview_verdict_carries_the_digest_of_the_received_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    world = _World(monkeypatch)
    upload = _export(world.tables[0])
    outcome = _import(world, "import_preview", upload)
    assert not isinstance(outcome, PlatformError), outcome
    assert outcome.created_by_import.content_sha256 == hashlib.sha256(upload).hexdigest()  # type: ignore[attr-defined]


@pytest.mark.req("FR-2188")
def test_the_created_version_carries_the_digest_of_the_received_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    world = _World(monkeypatch)
    upload = _export(world.tables[0])
    outcome = _import(world, "import_confirmed", upload)
    assert not isinstance(outcome, PlatformError), outcome
    assert len(world.persisted) == 1
    verdict = world.persisted[0].created_by_import
    assert verdict.content_sha256 == hashlib.sha256(upload).hexdigest()


@pytest.mark.req("FR-2188")
def test_a_confirm_refuses_when_the_addressed_row_is_not_the_one_parsed_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch, row_ids=(2, 3))
    outcome = _import(world, "import_confirmed", _export(world.tables[0]))
    assert world.persisted == []
    _refused(outcome, 409, "VALIDATION_FAILED")


@pytest.mark.req("FR-2188")
def test_a_confirm_persists_when_the_addressed_row_is_the_one_parsed_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _World(monkeypatch)
    outcome = _import(world, "import_confirmed", _export(world.tables[0]))
    assert not isinstance(outcome, PlatformError), outcome
    assert len(world.persisted) == 1
    assert world.entered == 2
    assert world.loaded == 1  # the baseline is built once, before the parse


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("function", ["import_preview", "import_confirmed"])
def test_a_busy_pool_refuses_the_rate_table_import_with_503_and_persists_nothing(
    monkeypatch: pytest.MonkeyPatch, function: str
) -> None:
    from app.data import xlsx_bound

    world = _World(monkeypatch)
    monkeypatch.setattr(xlsx_bound, "MAX_IN_FLIGHT", 0)
    outcome = _import(world, function, _export(world.tables[0]))
    assert world.persisted == []
    assert world.entered == 1  # the baseline read only; the second unit of work is never opened
    _refused(outcome, 503, "UPLOAD_READ_BUSY")


@pytest.mark.req("FR-2188")
def test_an_upper_case_csv_extension_is_held_to_the_bound_like_a_workbook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pricing-core routes by the case-sensitive `.csv` suffix, so `.CSV` is parsed as a workbook
    and must be bounded as one."""
    from app.data import xlsx_bound

    monkeypatch.setattr(xlsx_bound, "RATE_TABLE_MAX_EXPANDED_BYTES", 1 * MIB, raising=False)
    world = _World(monkeypatch)
    outcome = _import(world, "import_preview", _bomb(4 * MIB), name="table.CSV")
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_the_expansion_setting_cannot_exceed_the_cap_of_the_compressed_formats() -> None:
    from app.config import Settings

    limits = [
        meta.le
        for meta in Settings.model_fields["upload_xlsx_max_expanded_mib"].metadata
        if hasattr(meta, "le")
    ]
    assert limits == [formats.MAX_DECOMPRESSED_BYTES // MIB]


@pytest.mark.req("FR-2188")
def test_a_forked_child_starts_with_no_pool_and_no_reads_in_flight() -> None:
    from app.data import xlsx_bound

    xlsx_bound._in_flight = xlsx_bound.MAX_IN_FLIGHT
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pid = os.fork()
        if pid == 0:
            ok = xlsx_bound._in_flight == 0 and xlsx_bound._pool is None
            os._exit(0 if ok else 1)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0
    finally:
        xlsx_bound._in_flight = 0


# ---------------------------------------------------------------------------------------
# the limit comes from the caller's settings, not only from the environment
# ---------------------------------------------------------------------------------------
def _outcome_of(call: Callable[[], Any]) -> object:
    """Whatever the call raised, or returned, as a value: `_refused` then reports it at its
    own assertion, so a read that is not refused (or fails some other way) is a plain failure."""
    try:
        return call()
    except Exception as error:
        return error


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("outer", ["", "gz", "zst"])
def test_a_limit_given_by_the_caller_is_the_one_applied_not_the_environments(outer: str) -> None:
    import gzip

    import zstandard

    raw = _bomb(2 * MIB)  # 2 MiB expanded: inside the shipped 128 MiB, over a limit of 1 MiB
    packed = {
        "": raw,
        "gz": gzip.compress(raw),
        "zst": zstandard.ZstdCompressor().compress(raw),
    }[outer]
    name = "book.xlsx" + (f".{outer}" if outer else "")
    outcome = _outcome_of(lambda: formats.read_tabular(packed, name, xlsx_limit_mib=1))
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_a_limit_given_by_the_caller_is_held_on_the_pool_path_too() -> None:
    async def run() -> object:
        try:
            return await formats.read_tabular_off_loop(
                _bomb(2 * MIB), "book.xlsx", xlsx_limit_mib=1
            )
        except Exception as error:
            return error

    _refused(asyncio.run(run()), 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_without_a_given_limit_the_environments_setting_still_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GIP_UPLOAD_XLSX_MAX_EXPANDED_MIB", "1")
    outcome = _outcome_of(lambda: formats.read_tabular(_bomb(2 * MIB), "book.xlsx"))
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")


@pytest.mark.req("FR-2188")
def test_a_request_that_goes_away_stops_a_running_rewrite_before_the_end_of_the_entry(
    tmp_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling the awaiting request sets the stop flag, and the running re-write ends at its
    next piece instead of expanding the whole entry for nobody."""
    import functools

    from app.data import xlsx_bound

    monkeypatch.setattr(xlsx_bound, "PIECE_BYTES", 4096)
    pieces = 0
    started, release = threading.Event(), threading.Event()
    original_read = zipfile.ZipExtFile.read

    def counting_read(self: zipfile.ZipExtFile, n: int | None = -1) -> bytes:
        nonlocal pieces
        pieces += 1
        if pieces == 1:
            started.set()
            release.wait(10)
        return original_read(self, n)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counting_read)
    payload = _bomb(4 * MIB)  # 1,024 pieces of 4 KiB

    async def scenario() -> None:
        task = asyncio.ensure_future(
            xlsx_bound.run_bounded(
                functools.partial(xlsx_bound.rewrite_to_bytes, limit_bytes=64 * MIB), payload
            )
        )
        for _ in range(500):
            if started.is_set():
                break
            await asyncio.sleep(0.01)
        assert started.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(500):  # the slot is freed when the thread's work ends
            if xlsx_bound._in_flight == 0:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert xlsx_bound._in_flight == 0
    assert pieces < 10, f"the re-write read {pieces} pieces after the request went away"
    assert _leftovers(tmp_root) == []


@pytest.mark.req("FR-2188")
@pytest.mark.parametrize("outer", ["gz", "zst"])
def test_the_outer_layer_of_a_compressed_workbook_applies_the_limit_the_caller_passes(
    outer: str,
) -> None:
    """The inner file is not a zip, so only the outer layer can refuse it with 413: a layer that
    ignored the given limit would hand it on and the re-write would answer 422."""
    import gzip

    import zstandard

    raw = b"\0" * (2 * MIB)  # inside the shipped 128 MiB, over a limit of 1 MiB
    packed = gzip.compress(raw) if outer == "gz" else zstandard.ZstdCompressor().compress(raw)
    outcome = _outcome_of(
        lambda: formats.read_tabular(packed, f"book.xlsx.{outer}", xlsx_limit_mib=1)
    )
    _refused(outcome, 413, "REJECT_RATE_EXCEEDED")
