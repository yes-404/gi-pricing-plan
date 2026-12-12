"""A gzip upload is expanded in bounded pieces and refused at the limit (FD-2031, FR-28).

The zstd arm stops at its `max_output_size`; the gzip arm used to expand the whole payload
before the limit looked at it, so a small `.gz` could allocate its full expansion first. The
limit is patched down so a few-megabyte expansion stands for the 2 GiB one.
"""

from __future__ import annotations

import gzip
import tracemalloc

import pytest

from app.data import formats
from app.errors import PlatformError

MIB = 1024**2


@pytest.mark.req("FR-28")
def test_a_gzip_bomb_is_refused_without_expanding_past_the_limit(monkeypatch) -> None:
    monkeypatch.setattr(formats, "MAX_DECOMPRESSED_BYTES", 1 * MIB)
    bomb = gzip.compress(b"\0" * (32 * MIB))  # a few tens of kilobytes on the wire
    assert len(bomb) < 1 * MIB
    tracemalloc.start()
    try:
        with pytest.raises(PlatformError) as refusal:
            formats.read_tabular(bomb, "bomb.csv.gz")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert refusal.value.status_code == 413
    assert refusal.value.code == "REJECT_RATE_EXCEEDED"
    # Held while it was refused: the limit plus a piece or two, not the 32 MiB expansion.
    assert peak < 8 * MIB, f"{peak} bytes were held before the refusal"


@pytest.mark.req("FR-28")
def test_a_gzip_payload_at_the_limit_is_read_and_one_byte_over_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(formats, "MAX_DECOMPRESSED_BYTES", 2 * MIB)
    text = b"policy_id\n" + b"P\n" * ((2 * MIB - 10) // 2)
    assert len(text) == 2 * MIB
    assert formats._decompress(gzip.compress(text), "x.csv.gz") == (text, "x.csv")
    with pytest.raises(PlatformError) as refusal:
        formats._decompress(gzip.compress(text + b"P"), "x.csv.gz")
    assert refusal.value.code == "REJECT_RATE_EXCEEDED"


@pytest.mark.req("FR-28")
def test_concatenated_gzip_members_expand_as_they_did() -> None:
    whole = gzip.compress(b"a,b\n1,2\n") + gzip.compress(b"3,4\n")
    assert formats._decompress(whole, "x.csv.gz") == (b"a,b\n1,2\n3,4\n", "x.csv")
    frame = formats.read_tabular(whole, "x.csv.gz")
    assert frame.shape == (2, 2)
