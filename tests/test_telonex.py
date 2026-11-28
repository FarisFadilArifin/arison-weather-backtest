import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import pytest
from filelock import Timeout

from arison_backtest import telonex
from arison_backtest.inputs import sha
from arison_backtest.model import D
from arison_backtest.telonex import Tape, TransferInterrupted, cache_path, fetch, micros

DAY = date(2026, 1, 19)
START = datetime(2026, 1, 19, 8, tzinfo=UTC)
CHANNEL = "book_snapshot_full"


def fixture_parquet(output: Path):
    quoted = str(output).replace("'", "''")
    stamp = micros(START)
    with duckdb.connect() as con:
        con.execute(
            f"""COPY (
                SELECT '123' AS asset_id, {stamp} + offset_us AS timestamp_us,
                  {stamp} + offset_us AS local_timestamp_us,
                  [{{price: '0.40', size: '10'}}] AS bids,
                  [{{price: '0.41', size: '20'}}] AS asks
                FROM (VALUES (0), (3000000), (8000000)) AS rows(offset_us)
            ) TO '{quoted}' (FORMAT PARQUET)"""
        )


def test_partition_clips_resumes_and_does_not_forward_key(tmp_path):
    raw = tmp_path / "fixture.parquet"
    fixture_parquet(raw)
    stamp = micros(START)
    calls = []

    def serve(request):
        calls.append(request.url.host)
        if request.url.host == "api.telonex.io":
            assert request.headers["Authorization"] == "Bearer synthetic"
            return httpx.Response(302, headers={"Location": "https://downloads.example/fixture"})
        assert "Authorization" not in request.headers
        return httpx.Response(200, content=raw.read_bytes())

    root = tmp_path / "cache"
    first = [(stamp, stamp + 4_000_000)]
    extended = [(stamp + 4_000_000, stamp + 10_000_000)]
    tape = Tape(root)
    with httpx.Client(transport=httpx.MockTransport(serve), follow_redirects=True) as client:
        receipt, new = fetch(client, root, "123", DAY, CHANNEL, "synthetic", 0, first)
        assert new and receipt["rows"] == 2
        _, new = fetch(client, root, "123", DAY, CHANNEL, "synthetic", 0, first)
        assert not new
        pinned = tape.events(("123",), START, START + timedelta(seconds=10))
        assert next(pinned).received == START
        assert tape.partition_status("123", DAY, CHANNEL, extended) == "unverified"
        receipt, new = fetch(client, root, "123", DAY, CHANNEL, "synthetic", 0, extended)
        assert new and receipt["rows"] == 3
        assert tape.partition_status("123", DAY, CHANNEL, extended) == "verified"
        assert [book.received for book in pinned] == [START + timedelta(seconds=3)]
    assert calls == ["api.telonex.io", "downloads.example"] * 2
    books = list(tape.events(("123",), START, START + timedelta(seconds=10)))
    assert len(books) == 3
    assert books[-1].received == START + timedelta(seconds=8)
    assert books[0].depth
    maker_books = list(tape.maker_books("123", START, START + timedelta(seconds=10), D(".40")))
    assert [(book.received, tuple(book.bids)) for book in maker_books] == [
        (book.received, tuple(book.bids)) for book in books
    ]
    assert all(book.asks is None for book in maker_books)
    pruned = list(tape.maker_books("123", START, START + timedelta(seconds=10), D(".41")))
    assert [book.received for book in pruned] == [book.received for book in books]
    assert all(book.bids == () for book in pruned)
    assert tape.evidence()["partitions"] == 1
    assert tape.evidence()["verified_generations"] == 2


def test_maker_projection_keeps_duplicate_prices_for_validation():
    with duckdb.connect() as con:
        pruned = con.execute(
            "SELECT " + telonex.MAKER_BIDS + " FROM (SELECT ["
            "{price: '0.4', size: '10'}, {price: '0.40', size: '20'}] AS bids)",
            [D(".50")],
        ).fetchone()[0]
    with pytest.raises(ValueError, match="Duplicate order-book price level"):
        tuple(telonex.ArchivedLevels(pruned, bid=True))


def test_legacy_receipt_and_exact_window_coverage(tmp_path):
    path = cache_path(tmp_path, "123", DAY, CHANNEL)
    path.parent.mkdir(parents=True)
    fixture_parquet(path)
    tape = Tape(tmp_path)
    stop = START + timedelta(seconds=10)
    assert not tape.files(("123",), START, stop, depth_only=True)
    assert not list(tape.events(("123",), START, stop))
    assert tape.partition_status("123", DAY, CHANNEL) == "unverified"

    # The older canonical Parquet format is accepted with a valid receipt.
    receipt = {
        "asset": "123",
        "day": str(DAY),
        "channel": CHANNEL,
        "status": "available",
        "sha256": sha(path),
        "bytes": path.stat().st_size,
        "rows": 3,
        "windows_us": [[micros(START), micros(stop)]],
    }
    path.with_suffix(".json").write_text(json.dumps(receipt), encoding="utf-8")
    assert tape.covers(("123",), START, stop)
    assert not tape.covers(("123",), START + timedelta(seconds=4), START + timedelta(seconds=8))
    assert tape.covers(("123",), START + timedelta(seconds=8), stop)
    assert not tape.covers(("123",), START, START)
    assert not tape.covers(iter(()), START, stop)

    worker = Tape(tmp_path, known_digests=dict(tape.known_digests))
    telonex.verified_digest.cache_clear()
    assert worker.partition_status("123", DAY, CHANNEL) == "verified"
    assert telonex.verified_digest.cache_info().misses == 0

    # Even same-size alterations change the generation from verified to unusable.
    contents = bytearray(path.read_bytes())
    contents[len(contents) // 2] ^= 1
    path.write_bytes(contents)
    assert worker.partition_status("123", DAY, CHANNEL) == "unverified"
    assert tape.partition_status("123", DAY, CHANNEL) == "unverified"
    assert not tape.files(("123",), START, stop, depth_only=True)


@pytest.mark.parametrize("status", (429, 503))
def test_exhausted_retryable_response_leaves_no_missing_receipt(tmp_path, monkeypatch, status):
    monkeypatch.setattr(telonex.time, "sleep", lambda _: None)
    calls = []

    def serve(request):
        calls.append(request.url.host)
        return httpx.Response(status)

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        with pytest.raises(TransferInterrupted, match=f"HTTP {status}"):
            fetch(client, tmp_path, "123", DAY, CHANNEL, "synthetic", 0)
    assert calls == ["api.telonex.io"] * 3
    assert Tape(tmp_path).partition_status("123", DAY, CHANNEL) == "unverified"


def test_busy_partition_is_retryable(tmp_path, monkeypatch):
    def busy(path, *, timeout):
        raise Timeout(path)

    monkeypatch.setattr(telonex, "FileLock", busy)
    with pytest.raises(TransferInterrupted, match="Another process"):
        fetch(None, tmp_path, "123", DAY, CHANNEL, "synthetic", 0)
