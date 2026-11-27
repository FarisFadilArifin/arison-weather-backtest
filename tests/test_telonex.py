from datetime import UTC, date, datetime, timedelta

import duckdb
import httpx

from arison_backtest.telonex import Tape, fetch, micros


def test_partition_clips_resumes_and_does_not_forward_key(tmp_path):
    day = date(2026, 1, 19)
    start = datetime(2026, 1, 19, 8, tzinfo=UTC)
    raw = tmp_path / "fixture.parquet"
    output = str(raw).replace("'", "''")
    stamp = micros(start)
    with duckdb.connect() as con:
        con.execute(
            f"""COPY (
                SELECT '123' AS asset_id, {stamp} + offset_us AS timestamp_us,
                  {stamp} + offset_us AS local_timestamp_us,
                  [{{price: '0.40', size: '10'}}] AS bids,
                  [{{price: '0.41', size: '20'}}] AS asks
                FROM (VALUES (0), (3000000), (8000000)) AS rows(offset_us)
            ) TO '{output}' (FORMAT PARQUET)"""
        )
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
    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        receipt, new = fetch(client, root, "123", day, "book_snapshot_full", "synthetic", 0, first)
        assert new and receipt["rows"] == 2
        _, new = fetch(client, root, "123", day, "book_snapshot_full", "synthetic", 0, first)
        assert not new
        receipt, new = fetch(
            client, root, "123", day, "book_snapshot_full", "synthetic", 0, extended
        )
        assert new and receipt["rows"] == 3
    assert calls == ["api.telonex.io", "downloads.example"] * 2
    books = list(Tape(root).events(("123",), start, start + timedelta(seconds=10)))
    assert len(books) == 3
    assert books[-1].received == start + timedelta(seconds=8)
    assert books[0].depth
