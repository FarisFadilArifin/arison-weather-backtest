"""Compare archived on-chain weather taker fees against candidate fee coefficients."""

import json
from argparse import ArgumentParser
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb

from arison_backtest.inputs import sha
from arison_backtest.model import STATIONS, D

CODES = {"austin": "KAUS", "dallas": "KDAL", "shenzhen": "ZGSZ"}
RATES = (D(".05"), D(".01"))
TOLERANCE = D(".0002")


def check(paths):
    grouped = defaultdict(list)
    for path in paths:
        parts = path.stem.split("-")
        city, day_text = parts[0], "-".join(parts[1:4])
        grouped[city, date.fromisoformat(day_text)].append(path)
    query = """
        SELECT tx_hash, max(block_timestamp_us), max(amount), max(price), max(taker_fee)
        FROM read_parquet(?)
        WHERE NOT mirrored
        GROUP BY tx_hash, taker_order_hash
        HAVING count(*) = 1 AND max(taker_side) = 'buy'
    """
    results = []
    with duckdb.connect(config={"threads": 1}) as connection:
        for (city, market_day), files in sorted(grouped.items()):
            opening = datetime.combine(market_day, time(8), ZoneInfo(STATIONS[CODES[city]]))
            close = opening + timedelta(minutes=72)
            counts = dict.fromkeys(map(str, RATES), 0)
            entry_counts = counts.copy()
            usable = 0
            sample = {}
            trades = connection.execute(query, [list(map(str, files))]).fetchall()
            for tx, stamp, amount, price, fee in trades:
                if any(value is None for value in (amount, price, fee, stamp)):
                    continue
                amount, price, fee = map(D, (amount, price, fee))
                if amount < 5 or not D(".05") <= price <= D(".95"):
                    continue
                usable += 1
                matching = next(
                    (
                        rate
                        for rate in RATES
                        if abs(fee / (amount * price * (1 - price)) - rate) < TOLERANCE
                    ),
                    None,
                )
                if matching is None:
                    continue
                rate = str(matching)
                counts[rate] += 1
                seen = datetime.fromtimestamp(stamp / 1_000_000, UTC)
                if opening <= seen < close:
                    entry_counts[rate] += 1
                sample.setdefault(rate, {"transaction": tx, "block_timestamp": seen.isoformat()})
            results.append(
                {
                    "station": CODES[city],
                    "day": market_day.isoformat(),
                    "qualified_buy_fills": usable,
                    "candidate_coefficients": counts,
                    "entry_hour_coefficients": entry_counts,
                    "examples": sample,
                    "archive_sha256": {path.name: sha(path) for path in files},
                }
            )
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[1] / "out"
    parser.add_argument("--archive", type=Path, default=root / "capacity-fee-evidence")
    parser.add_argument("--output", type=Path, default=root / "capacity-fee-evidence.json")
    options = parser.parse_args()
    result = check(sorted(options.archive.glob("*.parquet")))
    if not result:
        parser.error("No on-chain fee evidence files found")
    options.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Verified archived taker fees on {len(result)} sampled station-days")


if __name__ == "__main__":
    main()
