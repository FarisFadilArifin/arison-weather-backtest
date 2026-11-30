"""Resumable token-day downloads and a receipt-ordered Parquet tape."""

import hashlib
import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import cached_property, lru_cache
from pathlib import Path
from threading import local
from urllib.parse import urlsplit

import duckdb
import httpx
from filelock import FileLock, Timeout

from .inputs import sha
from .model import AGE, ONE, ZERO, Book, D, number

API = "https://api.telonex.io/v1"
CHANNELS = ("book_snapshot_full", "book_snapshot_25", "book_snapshot_5", "quotes")
REQUIRED = ("asset_id", "timestamp_us", "local_timestamp_us")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
RETRYABLE_HTTP = (429, 500, 502, 503, 504)
# Pruning is valid for maker matching only, since quotes below the target can
# establish resting time but cannot fill the order. Keep malformed ladders for
# the normal validation. Round the pruning threshold down to the SQL scale.
MAKER_PRICE_QUANTUM = D("1e-9")
MAKER_BIDS = r"""
    CASE WHEN bids IS NOT NULL
        AND list_max(list_transform(bids, entry -> try_cast(entry.price AS DECIMAL(18,9)))) < ?
        AND list_unique(list_transform(bids, entry -> try_cast(entry.price AS DECIMAL(18,9))))
            = len(bids)
        AND list_bool_and(list_transform(bids, entry -> coalesce(
            regexp_full_match(cast(entry.price AS VARCHAR), '[0-9]{1,9}(\.[0-9]{1,9})?')
            AND regexp_full_match(cast(entry.size AS VARCHAR), '[0-9]{1,18}(\.[0-9]{1,18})?'),
            false
        )))
    THEN '[]'::JSON ELSE cast(bids AS JSON) END
"""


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
    if stop <= start:
        return
    cursor = start.astimezone(UTC).date()
    last = (stop.astimezone(UTC) - timedelta(microseconds=1)).date()
    while cursor <= last:
        yield cursor
        cursor += timedelta(days=1)


def request(client, url, **kwargs):
    for attempt in range(3):
        try:
            response = client.get(url, **kwargs)
            if response.status_code not in RETRYABLE_HTTP:
                return response
            if attempt == 2:
                raise TransferInterrupted(
                    f"Market data endpoint returned HTTP {response.status_code}"
                )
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
                            check_space(root, min_free_bytes, len(chunk))
                            stream.write(chunk)
                    return
                if blob.status_code not in RETRYABLE_HTTP:
                    raise TransferInterrupted(
                        f"Historical file download returned HTTP {blob.status_code}"
                    )
        except httpx.TransportError:
            pass
        if attempt < 2:
            time.sleep(2**attempt)
    raise TransferInterrupted("Historical file transfer interrupted after three attempts")


def check_space(root, floor, extra_bytes=0):
    if shutil.disk_usage(root).free - extra_bytes < floor:
        raise RuntimeError("Download stopped at the configured free-space floor")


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


def file_identity(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@lru_cache(maxsize=65_536)
def receipt_for(path, identity):
    if identity is not None:
        try:
            record = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return None
        if isinstance(record, dict) and file_identity(path) == identity:
            return record
    return None


@lru_cache(maxsize=65_536)
def verified_digest(path, identity):
    try:
        digest = sha(path)
    except OSError:
        return None
    return digest if file_identity(path) == identity else None


@dataclass(frozen=True)
class Partition:
    meta: dict
    path: Path | None = None
    identity: tuple | None = None


def generation_path(path, digest):
    return path.with_name(f"{path.stem}.{digest}.parquet")


def valid_windows(value):
    return value is None or (
        isinstance(value, list)
        and bool(value)
        and all(
            isinstance(window, list)
            and len(window) == 2
            and all(type(bound) is int for bound in window)
            and window[0] < window[1]
            for window in value
        )
        and value == merged_windows(value)
    )


def verified_partition(path, asset, day, channel, known_digests=None):
    receipt = path.with_suffix(".json")
    record = receipt_for(receipt, file_identity(receipt))
    if not record or (record.get("asset"), record.get("day"), record.get("channel")) != (
        asset,
        str(day),
        channel,
    ):
        return None
    if record.get("status") == "missing":
        return Partition({"status": "missing", "asset": asset, "day": str(day), "channel": channel})
    digest = record.get("sha256")
    if (
        record.get("status") != "available"
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or type(record.get("bytes")) is not int
        or type(record.get("rows")) is not int
        or record["rows"] < 0
        or not valid_windows(record.get("windows_us"))
    ):
        return None
    if "generation" in record:
        if record["generation"] != digest:
            return None
        path = generation_path(path, digest)
    identity = file_identity(path)
    if not identity or identity[2] != record["bytes"]:
        return None
    known = known_digests is not None and known_digests.get(path) == (identity, digest)
    if not known and verified_digest(path, identity) != digest:
        return None
    return Partition(record, path, identity)


def fetch(client, root, asset, day, channel, key, min_free_bytes, windows=None):
    path = cache_path(root, asset, day, channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(path.with_suffix(".lock"), timeout=30):
            return fetch_partition(
                client, root, path, asset, day, channel, key, min_free_bytes, windows
            )
    except Timeout:
        raise TransferInterrupted("Another process is updating this Telonex partition") from None


def fetch_partition(client, root, path, asset, day, channel, key, min_free_bytes, windows):
    receipt = path.with_suffix(".json")
    retain = merged_windows(windows) if windows else None
    prior = verified_partition(path, asset, day, channel)
    if prior:
        if prior.path:
            previous = prior.meta.get("windows_us")
            if previous is None or retain is not None and contains_windows(previous, retain):
                return prior.meta, False
            if retain is not None:
                retain = merged_windows(previous + retain)
        else:
            return prior.meta, False
    if not key:
        raise RuntimeError("Set TELONEX_API_KEY before requesting historical files")
    check_space(root, min_free_bytes)
    response = request(
        client,
        f"{API}/downloads/polymarket/{channel}/{day}",
        params={"asset_id": asset},
        headers={"Authorization": f"Bearer {key}"},
        follow_redirects=False,
    )
    if response.status_code == 404:
        if prior:
            raise TransferInterrupted("Telonex returned 404 for a previously verified partition")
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
        record = publish_partition(client, signed, root, path, asset, retain, min_free_bytes)
    record.update(asset=asset, day=str(day), channel=channel)
    temporary = receipt.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(record), encoding="utf-8")
        for attempt in range(3):
            try:
                temporary.replace(receipt)
                break
            except PermissionError:
                if attempt == 2:
                    raise TransferInterrupted("Could not replace the Telonex receipt") from None
                time.sleep(0.1 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)
    return record, True


def publish_partition(client, signed, root, path, asset, retain, min_free_bytes):
    partial = path.with_suffix(".partial")
    subset = path.with_suffix(".slice.partial")
    try:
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
                check_space(root, min_free_bytes, partial.stat().st_size)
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
                check_space(root, min_free_bytes)
                subset.replace(partial)
        digest = sha(partial)
        target = generation_path(path, digest)
        size = partial.stat().st_size
        identity = file_identity(target)
        # A prior reader can finish on its pinned file while the receipt switches
        # to an immutable new generation. An interrupted publication is ignored.
        if identity is None or verified_digest(target, identity) != digest:
            partial.replace(target)
        return {
            "status": "available",
            "rows": total,
            "bytes": size,
            "sha256": digest,
            "windows_us": retain,
            "generation": digest,
        }
    finally:
        partial.unlink(missing_ok=True)
        subset.unlink(missing_ok=True)


level_number = lru_cache(maxsize=16_384, typed=True)(number)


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
        price, size = level_number(price), level_number(size)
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
        return levels(self.decoded, bid=self.bid)

    @cached_property
    def decoded(self):
        return json.loads(self.rows) if isinstance(self.rows, str) else self.rows

    @cached_property
    def available(self):
        for level in self.decoded:
            price, size = level["price"], level["size"]
            if price is not None and size is not None and ZERO < level_number(price) < ONE:
                if level_number(size) > ZERO:
                    return True
        return False

    def __bool__(self):
        return self.available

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
    def __init__(self, root, depth_channel=CHANNELS[0], *, known_digests=None):
        self.root = Path(root)
        self.depth_channel = depth_channel
        self.known_digests = {} if known_digests is None else known_digests
        self._seen = set()
        self._window_connections = local()
        self._clock_groups = lru_cache(maxsize=65_536)(self._read_clock_groups)
        self._window_has_rows = lru_cache(maxsize=131_072)(self._scan_window)

    @property
    def _window_db(self):
        database = getattr(self._window_connections, "database", None)
        if database is None:
            database = duckdb.connect(config={"threads": 1})
            database.execute("PRAGMA disable_progress_bar")
            self._window_connections.database = database
        return database

    def _partition(self, asset, day, channel):
        partition = verified_partition(
            cache_path(self.root, asset, day, channel), asset, day, channel, self.known_digests
        )
        if partition:
            row = partition.meta
            if partition.path:
                self.known_digests[partition.path] = (partition.identity, row["sha256"])
            windows = row.get("windows_us")
            self._seen.add(
                (
                    asset,
                    str(day),
                    channel,
                    row["status"],
                    row.get("sha256"),
                    row.get("bytes"),
                    row.get("rows"),
                    tuple(map(tuple, windows)) if windows is not None else None,
                )
            )
        return partition

    def evidence(self):
        """Identify the validated receipts consulted, regardless of their cache path."""
        lines = sorted(json.dumps(record, separators=(",", ":")) for record in self._seen)
        digest = hashlib.sha256()
        for line in lines:
            digest.update(line.encode("utf-8") + b"\n")
        return {
            "sha256": digest.hexdigest(),
            "partitions": len({record[:3] for record in self._seen}),
            "verified_generations": sum(record[3] == "available" for record in self._seen),
            "provider_missing": sum(record[3] == "missing" for record in self._seen),
        }

    def partition_status(self, asset, day, channel, windows_us=None):
        """Return transfer state. A verified download can still have an empty book interval."""
        partition = self._partition(asset, day, channel)
        if not partition:
            return "unverified"
        if not partition.path:
            return "missing"
        if windows_us is None or contains_windows(partition.meta.get("windows_us"), windows_us):
            return "verified"
        return "unverified"

    def _views(self, assets, start, stop, channels):
        assets = sorted(set(assets))
        first, last = micros(start), micros(stop)
        for day in utc_days(start, stop):
            midnight = datetime.combine(day, datetime.min.time(), UTC)
            after = midnight + timedelta(days=1)
            lower, upper = max(first, micros(midnight)), min(last, micros(after))
            for asset in assets:
                for channel in channels:
                    yield self._partition(asset, day, channel), lower, upper

    def _read_clock_groups(self, path, identity):
        return self._window_db.execute(
            "SELECT try_cast(stats_min_value AS DOUBLE), try_cast(stats_max_value AS DOUBLE), "
            "min_is_exact, max_is_exact, stats_null_count, row_group_num_rows "
            "FROM parquet_metadata(?) WHERE path_in_schema = 'local_timestamp_us'",
            [str(path)],
        ).fetchall()

    def _scan_window(self, path, identity, lower, upper):
        groups = self._clock_groups(path, identity)
        needs_scan = not groups
        for first, last, first_exact, last_exact, nulls, rows in groups:
            if nulls == rows:
                continue
            if first_exact and first is not None and lower <= first < upper:
                return True
            if last_exact and last is not None and lower <= last < upper:
                return True
            if (first_exact and first is not None and first >= upper) or (
                last_exact and last is not None and last < lower
            ):
                continue
            needs_scan = True
        if not needs_scan:
            return False
        return (
            self._window_db.execute(
                "SELECT 1 FROM read_parquet(?) "
                "WHERE local_timestamp_us >= ? AND local_timestamp_us < ? LIMIT 1",
                [str(path), lower, upper],
            ).fetchone()
            is not None
        )

    def _has_rows(self, partition, lower, upper):
        return (
            partition
            and partition.path
            and partition.meta["rows"] > 0
            and self._window_has_rows(partition.path, partition.identity, lower, upper)
        )

    def files(self, assets, start, stop, depth_only):
        channels = (self.depth_channel,) if depth_only else (self.depth_channel, "quotes")
        return [
            partition.path
            for partition, lower, upper in self._views(assets, start, stop, channels)
            if self._has_rows(partition, lower, upper)
        ]

    def covers(self, assets, start, stop, *, exit=False):
        assets = tuple(assets)
        return (
            stop > start
            and bool(assets)
            and all(
                self._has_rows(partition, lower, upper)
                and contains_windows(partition.meta.get("windows_us"), [(lower, upper)])
                for partition, lower, upper in self._views(
                    assets, start, stop, (self.depth_channel,)
                )
            )
        )

    def maker_books(self, asset, start, stop, target):
        return self.events(
            (asset,), start, stop, depth_only=True, include_asks=False, maker_target=target
        )

    def events(
        self,
        assets,
        start,
        stop,
        depth_only=False,
        *,
        include_asks=True,
        maker_target=None,
        venue_clock=False,
    ):
        paths = self.files(assets, start, stop + AGE if venue_clock else stop, depth_only)
        if not paths:
            return
        # Keep nested ladders in a compact scalar across the DuckDB/Python boundary.
        # Most updates accumulate in the book without a fill or order decision.
        params = [[str(p) for p in paths], micros(start), micros(stop)]
        clock = "timestamp_us" if venue_clock else "local_timestamp_us"
        sort = (
            "timestamp_us, local_timestamp_us, asset_id"
            if venue_clock
            else "local_timestamp_us, timestamp_us, asset_id"
        )
        source = (
            "FROM read_parquet(?, union_by_name=true, filename=true) "
            f"WHERE {clock} >= ? AND {clock} < ? "
            "AND timestamp_us <= local_timestamp_us "
        )
        if not venue_clock:
            source += "AND local_timestamp_us - timestamp_us <= 2000000 "
        with duckdb.connect(config={"threads": 1}) as con:
            con.execute("PRAGMA disable_progress_bar")
            if self.depth_channel == "book_snapshot_full" and all(
                p.parent.parent.name != "quotes" for p in paths
            ):
                ask_projection = "cast(asks AS JSON)" if include_asks else "NULL"
                bid_projection = MAKER_BIDS if maker_target is not None else "cast(bids AS JSON)"
                bindings = params
                if maker_target is not None:
                    threshold = maker_target.quantize(MAKER_PRICE_QUANTUM, rounding="ROUND_FLOOR")
                    bindings = [threshold, *params]
                try:
                    cursor = con.execute(
                        "SELECT asset_id, local_timestamp_us, timestamp_us, "
                        f"{bid_projection}, {ask_projection} "
                        + source
                        + f"ORDER BY {sort}, filename",
                        bindings,
                    )
                except duckdb.BinderException:
                    pass
                else:
                    while batch := cursor.fetchmany(512):
                        for asset, received, venue, bids, asks in batch:
                            yield Book(
                                asset,
                                stamp(venue if venue_clock else received),
                                stamp(venue),
                                archived_bids(bids),
                                ArchivedLevels(asks, bid=False) if asks is not None else None,
                                True,
                            )
                    return
            cursor = con.execute(
                "SELECT *, contains(replace(filename, chr(92), '/'), '/quotes/') AS is_quote "
                + source
                + f"ORDER BY {sort}, is_quote, filename",
                params,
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
                        stamp(row[clock]),
                        stamp(row["timestamp_us"]),
                        side(row, "bid", depth=depth),
                        side(row, "ask", depth=depth) if include_asks else None,
                        depth,
                    )


def archived_bids(raw):
    if raw is None:
        return None
    return () if raw == "[]" else ArchivedLevels(raw, bid=True)
