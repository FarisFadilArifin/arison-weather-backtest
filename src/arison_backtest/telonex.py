"""Resumable token-day downloads and a receipt-ordered Parquet tape."""

import json
import os
import re
import shutil
import time
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from urllib.parse import urlsplit

import duckdb
import httpx
from filelock import FileLock

from .inputs import sha
from .model import ONE, ZERO, Book, number

API = "https://api.telonex.io/v1"
CHANNELS = ("book_snapshot_full", "book_snapshot_25", "book_snapshot_5", "quotes")
REQUIRED = ("asset_id", "timestamp_us", "local_timestamp_us")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class TransferInterrupted(RuntimeError):
    """A partition can be retried without treating its evidence as absent."""


def key_from_env():
    key = os.environ.get("TELONEX_API_KEY")
    if not key and os.name == "nt":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as handle:
                key = winreg.QueryValueEx(handle, "TELONEX_API_KEY")[0]
        except FileNotFoundError:
            pass
    return key.strip() if key else ""


def micros(value):
    return (value - EPOCH) // timedelta(microseconds=1)


def stamp(value):
    return EPOCH + timedelta(microseconds=value)


def cache_path(root, asset, day, channel):
    if not re.fullmatch(r"\d{1,78}", asset) or channel not in CHANNELS:
        raise ValueError("Unexpected Telonex asset or channel")
    date.fromisoformat(str(day))
    return root / channel / str(day) / f"{asset}.parquet"


def utc_days(start, stop):
    cursor = start.date()
    while cursor <= (stop - timedelta(microseconds=1)).date():
        yield cursor
        cursor += timedelta(days=1)


def request(client, url, **kwargs):
    for attempt in range(3):
        try:
            response = client.get(url, **kwargs)
            if response.status_code not in (429, 500, 502, 503, 504):
                return response
            if attempt == 2:
                return response
            retry = response.headers.get("Retry-After", "")
            time.sleep(min(30, int(retry)) if retry.isdecimal() else 2**attempt)
        except httpx.TransportError:
            if attempt == 2:
                raise TransferInterrupted("Market data endpoint could not be reached") from None
            time.sleep(2**attempt)


def stream_partition(client, signed, partial, root, min_free_bytes):
    for attempt in range(3):
        try:
            with client.stream("GET", signed, follow_redirects=True) as blob:
                if blob.status_code == 200:
                    with partial.open("wb") as stream:
                        for chunk in blob.iter_bytes(1024 * 1024):
                            if shutil.disk_usage(root).free - len(chunk) < min_free_bytes:
                                raise RuntimeError(
                                    "Download stopped at the configured free-space floor"
                                )
                            stream.write(chunk)
                    return
                if blob.status_code not in (429, 500, 502, 503, 504):
                    raise TransferInterrupted(
                        f"Historical file download returned HTTP {blob.status_code}"
                    )
        except httpx.TransportError:
            pass
        if attempt < 2:
            time.sleep(2**attempt)
    raise TransferInterrupted("Historical file transfer interrupted after three attempts")


def merged_windows(windows):
    result = []
    for start, stop in sorted(windows):
        if result and start <= result[-1][1]:
            result[-1][1] = max(stop, result[-1][1])
        else:
            result.append([start, stop])
    return result


def contains_windows(available, requested):
    return available is None or all(
        any(low <= start and stop <= high for low, high in available) for start, stop in requested
    )


def fetch(client, root, asset, day, channel, key, min_free_bytes, windows=None):
    path = cache_path(root, asset, day, channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(path.with_suffix(".lock"), timeout=30):
        return fetch_partition(
            client, root, path, asset, day, channel, key, min_free_bytes, windows
        )


def fetch_partition(client, root, path, asset, day, channel, key, min_free_bytes, windows):
    receipt = path.with_suffix(".json")
    retain = merged_windows(windows) if windows else None
    if receipt.exists():
        prior = json.loads(receipt.read_bytes())
        if prior.get("status") == "available" and path.is_file() and prior["sha256"] == sha(path):
            previous = prior.get("windows_us")
            if previous is None or retain is not None and contains_windows(previous, retain):
                return prior, False
            if retain is not None:
                retain = merged_windows(previous + retain)
        if prior.get("status") == "missing":
            return prior, False
    if not key:
        raise RuntimeError("Set TELONEX_API_KEY before requesting historical files")
    if shutil.disk_usage(root).free < min_free_bytes:
        raise RuntimeError("Download stopped at the configured free-space floor")
    response = request(
        client,
        f"{API}/downloads/polymarket/{channel}/{day}",
        params={"asset_id": asset},
        headers={"Authorization": f"Bearer {key}"},
    )
    if response.status_code == 404:
        record = {"status": "missing"}
    elif response.status_code in (401, 403):
        raise RuntimeError(f"Telonex denied this download (HTTP {response.status_code})")
    elif response.status_code not in (302, 303, 307, 308):
        raise RuntimeError(f"Unexpected Telonex response (HTTP {response.status_code})")
    else:
        signed = response.headers.get("location", "")
        destination = urlsplit(signed)
        if (
            destination.scheme != "https"
            or not destination.hostname
            or destination.username
            or destination.password
        ):
            raise RuntimeError("Unexpected download redirect")
        partial = path.with_suffix(".partial")
        stream_partition(client, signed, partial, root, min_free_bytes)
        with duckdb.connect(config={"threads": 2}) as con:
            schema = {
                row[0]
                for row in con.execute(
                    "DESCRIBE SELECT * FROM read_parquet(?)", [str(partial)]
                ).fetchall()
            }
            for field in REQUIRED:
                if field not in schema:
                    raise ValueError(f"Telonex file missing {field}")
            total, foreign = con.execute(
                "SELECT count(*), count(*) FILTER (WHERE asset_id IS NULL OR asset_id != ?) "
                "FROM read_parquet(?)",
                [asset, str(partial)],
            ).fetchone()
            if foreign:
                raise ValueError("File contains an unrelated asset")
            if retain is not None:
                subset = path.with_suffix(".slice.partial")
                query = " OR ".join(
                    "(local_timestamp_us >= ? AND local_timestamp_us < ?)" for _ in retain
                )
                binds = [value for window in retain for value in window]
                output = str(subset).replace("'", "''")
                total = con.execute(
                    f"COPY (SELECT * FROM read_parquet(?) WHERE {query}) TO '{output}' "
                    "(FORMAT PARQUET, COMPRESSION ZSTD)",
                    [str(partial), *binds],
                ).fetchone()[0]
                subset.replace(partial)
        record = {
            "status": "available",
            "rows": total,
            "bytes": partial.stat().st_size,
            "sha256": sha(partial),
            "windows_us": retain,
        }
        partial.replace(path)
    record.update(asset=asset, day=str(day), channel=channel)
    temporary = receipt.with_suffix(".tmp")
    temporary.write_text(json.dumps(record), encoding="utf-8")
    temporary.replace(receipt)
    return record, True


def levels(raw, *, bid):
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = json.loads(raw, parse_float=number)
    if isinstance(raw, dict):
        raw = raw.items()
    result = []
    for level in raw:
        if isinstance(level, dict):
            price, size = level["price"], level.get("size", level.get("quantity"))
        else:
            price, size = level
        if price is None or size is None:
            continue
        price, size = number(price), number(size)
        if ZERO < price < ONE and size > ZERO:
            result.append((price, size))
    if len({p for p, _ in result}) != len(result):
        raise ValueError("Duplicate order-book price level")
    return tuple(sorted(result, reverse=bid))


class ArchivedLevels:
    """Decode price levels only when a replay needs the executable ladder."""

    def __init__(self, rows, *, bid):
        self.rows = rows
        self.bid = bid

    @cached_property
    def parsed(self):
        return levels(self.rows, bid=self.bid)

    def __bool__(self):
        for level in self.rows:
            price, size = level["price"], level["size"]
            if price is not None and size is not None and ZERO < number(price) < ONE:
                if number(size) > ZERO:
                    return True
        return False

    def __len__(self):
        return len(self.parsed)

    def __getitem__(self, key):
        return self.parsed[key]

    def __iter__(self):
        return iter(self.parsed)


def side(row, name, *, depth):
    if name + "s" in row:
        raw = row[name + "s"]
        if isinstance(raw, list) and (not raw or "size" in raw[0]):
            return ArchivedLevels(raw, bid=name == "bid")
        return levels(raw, bid=name == "bid")
    prefix = f"{name}_price"
    if not depth and prefix in row:
        price, size = row[prefix], row.get(f"{name}_size")
        return levels([(price, size)], bid=name == "bid")
    matching = [k for k in row if re.fullmatch(rf"{prefix}_?\d+", k)]
    if matching:
        return levels(
            [(row[k], row.get(k.replace("_price", "_size"))) for k in matching], bid=name == "bid"
        )
    raise ValueError(f"Unsupported Telonex schema for {name}")


class Tape:
    def __init__(self, root, depth_channel=CHANNELS[0]):
        self.root = Path(root)
        self.depth_channel = depth_channel

    def files(self, assets, start, stop, depth_only):
        channels = (self.depth_channel,) if depth_only else (self.depth_channel, "quotes")
        return [
            candidate
            for asset in sorted(set(assets))
            for day in utc_days(start, stop)
            for channel in channels
            if (candidate := cache_path(self.root, asset, day, channel)).is_file()
        ]

    def covers(self, assets, start, stop, *, exit=False):
        for asset in assets:
            for day in utc_days(start, stop):
                path = cache_path(self.root, asset, day, self.depth_channel)
                if not path.is_file():
                    return False
                receipt = path.with_suffix(".json")
                if not receipt.is_file():
                    return False
                meta = json.loads(receipt.read_bytes())
                midnight = datetime.combine(day, datetime.min.time(), UTC)
                bounds = [
                    [micros(max(start, midnight)), micros(min(stop, midnight + timedelta(days=1)))]
                ]
                if not meta.get("rows") or not contains_windows(meta.get("windows_us"), bounds):
                    return False
        return bool(assets)

    def events(self, assets, start, stop, depth_only=False):
        paths = self.files(assets, start, stop, depth_only)
        if not paths:
            return
        # DuckDB merges receipt order across tokens and channels. Use a separate
        # connection per active market so portfolio iteration can interleave.
        with duckdb.connect(config={"threads": 1}) as con:
            cursor = con.execute(
                "SELECT *, contains(replace(filename, chr(92), '/'), '/quotes/') AS is_quote "
                "FROM read_parquet(?, union_by_name=true, filename=true) "
                "WHERE local_timestamp_us >= ? AND local_timestamp_us < ? "
                "ORDER BY local_timestamp_us, timestamp_us, asset_id, is_quote, filename",
                [[str(p) for p in paths], micros(start), micros(stop)],
            )
            keys = [col[0] for col in cursor.description]
            while batch := cursor.fetchmany(128):
                for values in batch:
                    row = dict(zip(keys, values, strict=True))
                    depth = not row["is_quote"]
                    if not depth:
                        # Unioned depth columns are null for the quote channel.
                        row.pop("asks", None)
                        row.pop("bids", None)
                    yield Book(
                        str(row["asset_id"]),
                        stamp(row["local_timestamp_us"]),
                        stamp(row["timestamp_us"]),
                        side(row, "bid", depth=depth),
                        side(row, "ask", depth=depth),
                        depth,
                    )
