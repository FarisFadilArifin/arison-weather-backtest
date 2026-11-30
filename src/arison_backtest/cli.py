"""Backtest census, acquisition and portfolio study commands."""

import argparse
import hashlib
import ipaddress
import json
import subprocess
from collections import Counter, defaultdict
from concurrent.futures import (
    FIRST_COMPLETED,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    as_completed,
    wait,
)
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

import duckdb
import httpx

from .inputs import forecasts, gamma_market, probabilities, read, sha, skill_input, slug
from .model import (
    AGE,
    DELAYS,
    END,
    ONE,
    START,
    STATIONS,
    VARIANTS,
    ZERO,
    D,
    days,
    instant,
    local,
)
from .replay import arm_key, breakdown, maker_lookup, prepare, run, run_matrix, summarize
from .slicing import MAX_SIZE_MULTIPLE, slice_summary
from .telonex import (
    CHANNELS,
    Tape,
    TransferInterrupted,
    fetch,
    key_from_env,
    merged_windows,
    micros,
    request,
    stamp,
    utc_days,
)

GAMMA = "https://gamma-api.polymarket.com/events/slug/"
ORACLE = "https://data-api.polymarket.com/v2/resolutions"


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, default=str, indent=2)
            stream.write("\n")
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def combine(paths):
    output = {}
    for path in paths:
        output.update(read(path))
    return output


def scope(args):
    return [(station, day) for day in days(args.start, args.end) for station in args.station]


def event_map(path):
    value = read(path)
    if isinstance(value, list):
        return {row["slug"]: row for row in value if row.get("slug")}
    if "slug" in value:
        return {value["slug"]: value}
    return value


def load_events(paths, directory, required=None):
    result = {}
    for path in paths:
        files = sorted(path.glob("*.json")) if path.is_dir() else [path]
        for source in files:
            result.update(event_map(source))
    if directory:
        for path in event_files(directory, required):
            result[path.stem] = read(path)
    return result


def event_files(directory, required):
    if required is None:
        return sorted(directory.glob("*.json"))
    return [path for name in sorted(required) if (path := directory / f"{name}.json").is_file()]


def catalog(args):
    aliases = {}
    for station, day in scope(args):
        canonical = slug(station, day)
        entry_date = local(station, day, 8).date()
        aliases[canonical] = (canonical, day, entry_date)
        aliases[canonical.rsplit("-", 1)[0]] = (canonical, day, entry_date)
    market_index = defaultdict(lambda: {"market_count": 0, "depth_on_entry_date": 0})
    with duckdb.connect(config={"threads": 4}) as con:
        rows = con.execute(
            "SELECT event_slug, end_date_us, book_snapshot_full_from, book_snapshot_full_to "
            "FROM read_parquet(?) WHERE event_slug IN (SELECT unnest(?))",
            [str(args.catalog_parquet), list(aliases)],
        )
        while batch := rows.fetchmany(2048):
            for observed, ends, low, high in batch:
                canonical, day, entry_date = aliases[observed]
                if observed != canonical and (ends is None or stamp(ends).date() != day):
                    continue
                row = market_index[canonical]
                row["market_count"] += 1
                row["depth_on_entry_date"] += int(
                    bool(low and high and low <= str(entry_date) <= high)
                )
    result = {
        "source": "Telonex public Polymarket market catalog",
        "start": args.start,
        "end": args.end,
        "station_days": len(scope(args)),
        "markets": dict(sorted(market_index.items())),
    }
    write(args.output, result)
    print(json.dumps({"station_days": len(scope(args)), "listed": len(market_index)}))


def client():
    return httpx.Client(
        trust_env=False, timeout=httpx.Timeout(40, connect=10), follow_redirects=False
    )


def venue_json(web, url, params, address):
    if address is None:
        response = request(web, url, params=params, headers={"Accept-Encoding": "gzip"})
        if response.status_code != 200:
            raise RuntimeError(f"Venue metadata returned HTTP {response.status_code}")
        return response.json(parse_float=D)
    # Let curl retain TLS hostname verification when the workstation's DNS
    # resolver is unavailable. This path is only for public market metadata.
    from urllib.parse import urlencode, urlsplit

    host = urlsplit(url).hostname
    endpoint = f"{url}?{urlencode(params)}"
    completed = subprocess.run(
        [
            "curl",
            "--fail",
            "--silent",
            "--show-error",
            "--compressed",
            "--noproxy",
            "*",
            "--max-time",
            "25",
            "--retry",
            "2",
            "--resolve",
            f"{host}:443:{address}",
            endpoint,
        ],
        capture_output=True,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError(f"Public venue metadata transfer failed (curl {completed.returncode})")
    return json.loads(completed.stdout, parse_float=D)


def discover(args):
    proposed = scope(args)
    gamma = args.market_cache
    gamma.mkdir(parents=True, exist_ok=True)
    gamma_seeds = load_events(args.gamma, None)
    wanted = {slug(*item) for item in proposed}
    if args.catalog:
        wanted &= set(read(args.catalog)["markets"])
    slugs = [s for s in sorted(wanted) if not (gamma / (s + ".json")).exists()]
    attempted = Counter()
    unresolved = []
    for event_slug in slugs[: args.limit]:
        seeded = gamma_seeds.get(event_slug)
        if seeded and "markets" in seeded:
            write(gamma / (event_slug + ".json"), seeded)
            attempted["seeded"] += 1
        else:
            unresolved.append(event_slug)
    with client() as web:
        for offset in range(0, len(unresolved), 25):
            batch = unresolved[offset : offset + 25]
            expected = {}
            for canonical in batch:
                expected[canonical] = canonical
                expected[canonical.rsplit("-", 1)[0]] = canonical
            query = [("slug", name) for name in expected] + [("limit", "100")]
            by_slug = {}
            for event in venue_json(web, GAMMA.removesuffix("/slug/"), query, args.venue_address):
                exact = event.get("slug")
                canonical = expected.get(exact)
                if not canonical or not valid_listing_year(event, canonical):
                    continue
                previous = by_slug.get(canonical)
                if previous is None or exact == canonical:
                    by_slug[canonical] = event
            for name in batch:
                data = by_slug.get(name) or {"error": "missing_market"}
                attempted["missing" if "error" in data else "listed"] += 1
                write(gamma / (name + ".json"), data)
            if (offset // 25) % 10 == 0:
                print(json.dumps(dict(attempted)), flush=True)
    print(json.dumps({"new": dict(attempted), "scope": len(proposed)}))


def valid_listing_year(event, canonical):
    year = canonical.rsplit("-", 1)[-1]
    # Historical yearless slugs must prove the year from venue dates.
    stamp = event.get("eventDate") or event.get("endDate")
    return bool(stamp and stamp[:4] == year)


def oracle(args):
    requested_days = scope(args)
    events = load_events(args.gamma, args.market_cache, {slug(*day) for day in requested_days})
    source = combine(args.oracle)
    if args.output.is_file():
        source.update(read(args.output))
    ids = {}
    for item in requested_days:
        event = events.get(slug(*item), {})
        conditions = {child["conditionId"].casefold() for child in event.get("markets", [])}
        if conditions - source.keys():
            ids[str(event["id"])] = conditions
    requested = list(sorted(ids))[: args.limit]
    with client() as web:
        for start in range(0, len(requested), 20):
            batch = requested[start : start + 20]
            expected = set().union(*(ids[event] for event in batch))
            body = venue_json(web, ORACLE, {"event_id": ",".join(batch)}, args.venue_address)
            rows = body if isinstance(body, list) else body["data"]
            for row in rows:
                payouts = row.get("payouts")
                condition = (row.get("condition_id") or "").casefold()
                if condition in expected and row.get("status") == "resolved":
                    if payouts:
                        yes, no = map(D, payouts)
                        denominator = yes + no
                        if denominator in (D(10**6), D(10**18)):
                            yes, no = yes / denominator, no / denominator
                        if yes + no != ONE:
                            raise ValueError("Official payouts do not sum to 1")
                    elif str(row.get("price")) in (
                        "0",
                        "500000000000000000",
                        "1000000000000000000",
                    ):
                        yes = D(row["price"]) / D(10**18)
                    else:
                        continue
                    source[condition] = {
                        "payout": yes,
                        "resolved_at": utc_text(row.get("resolved_at")),
                        "last_updated_at": utc_text(row["last_update_timestamp"]),
                    }
            if start % 200 == 0:
                write(args.output, source)
                print(
                    json.dumps(
                        {"events_checked": start + len(batch), "saved_conditions": len(source)}
                    ),
                    flush=True,
                )
    write(args.output, source)
    print(json.dumps({"saved_conditions": len(source), "requested_events": len(requested)}))


def utc_text(value):
    if value is None:
        return None
    if isinstance(value, (int, Decimal)) or str(value).isdecimal():
        return datetime.fromtimestamp(int(value), UTC).isoformat()
    return instant(value).isoformat()


def selected_variants(args):
    return [v for v in VARIANTS if not args.variant or v.name in args.variant]


def assets_for(forecast, market, variants):
    packages = [prepare(forecast, market, variant, 5) for variant in variants]
    unique = {
        token.asset: token
        for p in packages
        for token in (*p.selected, *(choice[0] for choice in p.choices))
    }
    return unique


def check_entry_depth(tape, eligible, windows):
    statuses, present, usable = {}, set(), False
    for delay, (opening, closing) in windows.items():
        if opening >= closing:
            statuses[delay] = "forecast_after_deadline"
            continue
        start = opening - AGE
        complete = tape.covers(eligible, start, closing)
        available = complete or bool(tape.files(eligible, start, closing, True))
        statuses[delay] = (
            "partitions_present" if complete else ("partial" if available else "missing")
        )
        if complete:
            present.add(delay)
        usable |= available
    return statuses, present, usable


def load_study(args, tape, *, assess_depth=True, only_days=None, variants_by_station=None):
    inputs, rejected, actuals = forecasts(args.forecast)
    requested_days = scope(args)
    if only_days is not None:
        requested_days = [day for day in requested_days if day in only_days]
    gamma = load_events(args.gamma, args.market_cache, {slug(*day) for day in requested_days})
    templates = read(args.templates)
    old_rules = combine(args.legacy)
    official = combine(args.oracle)
    catalogued = read(args.catalog)["markets"] if args.catalog else {}
    coverage = []
    depth_tasks = []
    markets, shared = [], defaultdict(set)
    requests = defaultdict(list)
    skill = defaultdict(lambda: [0, 0, 0, ZERO, defaultdict(lambda: [0, ZERO, 0])])
    variants = selected_variants(args)

    for station, day in requested_days:
        forecast = inputs.get((station, day))
        event = gamma.get(slug(station, day))
        record = {
            "station": station,
            "day": day,
            "forecast": (
                forecast.evidence if forecast else rejected.get((station, day), "missing")
            ),
            "market": "listed"
            if event and "markets" in event
            else (
                "missing"
                if event and event.get("error") in ("missing_market", "http_404")
                else "unknown"
            ),
            "fees": "unknown",
            "payouts": "unknown",
            "entry_depth": "unknown",
        }
        public = catalogued.get(slug(station, day))
        if public:
            record["catalog_depth_range_matches"] = public["depth_on_entry_date"]
            if record["market"] == "unknown":
                record["market"] = "listed_catalog_only"
        elif args.catalog and record["market"] == "unknown":
            record["market"] = "not_in_catalog"
        coverage.append(record)
        if assess_depth and forecast and (sample := skill_input(forecast, actuals)):
            scored, actual, basis = sample
            score(skill, scored, temperature_winner(scored, actual), basis)
        if not forecast or record["market"] != "listed":
            continue
        try:
            market, _ = gamma_market(forecast, event, templates, old_rules, official)
            ranked = probabilities(forecast, market.brackets)
            forecast = replace(forecast, ranked=ranked)
        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
            record["market"] = "rule_or_identity_unverified"
            record["market_detail"] = str(exc)
            continue
        record["market"] = "compatible"
        winner = [b.bounds for b in market.brackets.values() if b.yes.payout == ONE]
        if (
            assess_depth
            and len(winner) == 1
            and all(b.yes.payout in (ZERO, ONE) for b in market.brackets.values())
        ):
            score(skill, forecast, winner[0], "official_payout")
        eligible = assets_for(
            forecast, market, variants if variants_by_station is None else variants_by_station[station]
        )
        if not eligible:
            record["entry_depth"] = "no_eligible_tokens"
            continue
        record["eligible_tokens"] = len(eligible)
        record["fees"] = (
            "complete"
            if all(t.terms.fee_rate is not None for t in eligible.values())
            else "incomplete"
        )
        record["payouts"] = (
            "complete" if all(t.payout is not None for t in eligible.values()) else "incomplete"
        )
        windows = {delay: forecast.window(delay) for delay in args.delay}
        for opening, closing in windows.values():
            if opening >= closing:
                continue
            start = opening - AGE
            for asset in eligible:
                for partition in utc_days(start, closing):
                    window = partition_window(start, closing, partition)
                    requests[asset, partition, tape.depth_channel].append(window)
                    if args.quotes:
                        requests[asset, partition, "quotes"].append(window)
        if assess_depth:
            depth_tasks.append((record, forecast, market, eligible, windows))
        else:
            statuses = {
                delay: "planned" if opening < closing else "forecast_after_deadline"
                for delay, (opening, closing) in windows.items()
            }
            record["entry_depth_by_delay"] = statuses
            record["entry_depth"] = statuses[args.delay[0]]

    def check(task):
        _, _, _, eligible, windows = task
        return check_entry_depth(tape, eligible, windows)

    def collect(task, result):
        record, forecast, market, _, _ = task
        statuses, present, usable = result
        record["entry_depth_by_delay"] = statuses
        record["entry_depth"] = statuses[args.delay[0]]
        if record["fees"] == record["payouts"] == "complete":
            for delay in present:
                shared[delay].add((forecast.station, forecast.day))
        if usable:
            markets.append((forecast, market))

    workers = min(getattr(args, "replay_workers", 1), len(depth_tasks))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = pool.map(check, depth_tasks)
            for index, (task, result) in enumerate(zip(depth_tasks, results, strict=True), 1):
                collect(task, result)
                if index % 100 == 0 or index == len(depth_tasks):
                    print(
                        json.dumps({"days_validated": index, "days_planned": len(depth_tasks)}),
                        flush=True,
                    )
    else:
        for task in depth_tasks:
            collect(task, check(task))
    return coverage, markets, shared, requests, score_report(skill)


def temperature_winner(forecast, value):
    return next(
        (
            b.bounds
            for b in forecast.ranked
            if (b.bounds[0] is None or value >= b.bounds[0])
            and (b.bounds[1] is None or value <= b.bounds[1])
        ),
        None,
    )


def score(groups, forecast, winner, basis):
    if winner is None or winner not in {r.bounds for r in forecast.ranked}:
        return
    for period in ("all", forecast.station, forecast.day.strftime("%Y-%m")):
        n, top1, top2, brier, bins = groups[basis, forecast.evidence, period]
        for b in forecast.ranked:
            hit = int(b.bounds == winner)
            group = bins[min(int(b.probability * 10), 9)]
            group[0] += 1
            group[1] += b.probability
            group[2] += hit
            brier += (b.probability - hit) ** 2
        groups[basis, forecast.evidence, period] = [
            n + 1,
            top1 + int(forecast.ranked[0].bounds == winner),
            top2 + int(winner in {b.bounds for b in forecast.ranked[:2]}),
            brier,
            bins,
        ]


def score_report(groups):
    return {
        "/".join(k): {
            "samples": n,
            "top1_hit_rate": D(top1) / n,
            "top2_hit_rate": D(top2) / n,
            "multiclass_brier": brier / n,
            "calibration": {
                str(i): {
                    "count": count,
                    "mean_probability": p / count,
                    "actual_frequency": hits / D(count),
                }
                for i, (count, p, hits) in sorted(bins.items())
            },
        }
        for k, (n, top1, top2, brier, bins) in sorted(groups.items())
    }


def partition_window(start, stop, day):
    midnight = datetime.combine(day, time(0), UTC)
    return (micros(max(start, midnight)), micros(min(stop, midnight + timedelta(days=1))))


def download(args, jobs):
    key = key_from_env()
    if not key:
        raise RuntimeError("TELONEX_API_KEY is unavailable")
    args.cache.mkdir(parents=True, exist_ok=True)
    received = Counter()
    new_files = 0
    processed = 0
    ordered = iter(sorted(jobs, key=lambda item: (item[1], item[0], item[2])))
    with client() as web, ThreadPoolExecutor(max_workers=args.workers) as pool:

        def transfer(job):
            asset, day, channel = job
            try:
                return fetch(
                    web,
                    args.cache,
                    asset,
                    day,
                    channel,
                    key,
                    int(args.min_free_gib * 1024**3),
                    jobs[job],
                )
            except TransferInterrupted:
                return {"status": "transfer_interrupted"}, False

        pending = set()
        while True:
            # An in-flight job may each publish a receipt, so reserve its place in the limit.
            while len(pending) < min(args.workers, args.limit - new_files):
                job = next(ordered, None)
                if job is None:
                    break
                pending.add(pool.submit(transfer, job))
            if not pending:
                break
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in finished:
                receipt, new = future.result()
                processed += 1
                received[receipt["status"]] += 1
                if new:
                    new_files += 1
                    received["bytes"] += receipt.get("bytes", 0)
                if processed % 100 == 0 or (new and new_files % 25 == 0):
                    print(
                        json.dumps(
                            {
                                "planned": len(jobs),
                                "processed": processed,
                                "new_partitions": new_files,
                                **received,
                            }
                        ),
                        flush=True,
                    )
    print(
        json.dumps(
            {"planned": len(jobs), "processed": processed, "new_partitions": new_files, **received}
        ),
        flush=True,
    )


def check_ledger(state, cutoff):
    for fill in state.fills:
        shares = sum(q for p, q in fill["levels"])
        notional = sum(p * q for p, q in fill["levels"])
        fees = sum(
            (q * fill["fee_rate"] * p * (ONE - p)).quantize(D(".00001"), ROUND_HALF_UP)
            for p, q in fill["levels"]
        )
        assert (shares, notional) == (fill["shares"], fill["notional"])
        assert fees == fill["fee"]
        assert fill["worst"] <= fill["limit"] and shares > ZERO
        remaining = shares
        if fill["sale"]:
            at, qty, price = fill["sale"]
            assert fill["filled_at"] < at <= cutoff and qty <= shares
            assert fill["sale_proceeds"] == qty * price
            remaining -= qty
        if fill["payout"] is not None:
            assert fill["filled_at"] <= fill["settled_at"] <= cutoff
            assert fill["payout"] == remaining * fill["payout_per_share"]
            assert fill["net"] == fill["sale_proceeds"] + fill["payout"] - (
                fill["notional"] + fill["fee"]
            )
    if state.cash is not None:
        cash = state.starting_cash + sum(
            (
                row["sale_proceeds"] + (row["payout"] or ZERO) - row["notional"] - row["fee"]
                for row in state.fills
            ),
            ZERO,
        )
        assert cash == state.cash and cash >= ZERO
    assert state.reserved == ZERO


def results_for(state, packages, cutoff):
    check_ledger(state, cutoff)
    result = {
        **summarize(state.fills),
        "breakdown": breakdown(state.fills),
        "realized_pnl": state.realized,
        "realized_drawdown": state.drawdown,
        "cash": state.cash,
        "entry_attempts": dict(sum((p.reasons for p in packages), Counter())),
        "final_entry_state": dict(
            Counter(
                ("filled" if len(p.filled) == len(p.selected) else "partial_entry")
                if p.filled
                else (p.last_reason or "no_decision")
                for p in packages
            )
        ),
    }
    if packages and packages[0].slices is not None:
        result["sliced_entry"] = slice_summary(packages, state.fills)
    return result


def exit_requests_for(exit_jobs, entries, cutoff, depth_channel, multiple):
    for at, _, intent, fill in entries:
        token = intent.token
        stop = min(filter(None, (cutoff, token.closed, token.settled)))
        if at >= stop or fill[2][0] / fill[0] * multiple >= ONE:
            continue
        for day in utc_days(at - AGE, stop):
            exit_jobs[token.asset, day, depth_channel].append(partition_window(at - AGE, stop, day))


def record_matrix(rows, matrix, arms, tape, delay, cutoff, exit_jobs, choose_sale):
    for variant, scale, multiple in arms:
        state, packages, entries = matrix[arm_key(variant, scale, multiple)]
        name = f"{variant.name}/{delay}m/{scale}x/{multiple or 'settle'}/portfolio"
        yield name, state, packages
        if scale != 5 or variant.sliced:
            continue
        exit_requests_for(exit_jobs, entries, cutoff, tape.depth_channel, multiple or 3)
        if multiple == 0 and choose_sale is not None:
            for target in (3, 5):
                fixed, _, _ = run(
                    rows,
                    tape,
                    variant,
                    scale,
                    target,
                    cutoff,
                    delay=delay,
                    starting_cash=None,
                    fixed_entries=entries,
                    choose_sale=choose_sale,
                )
                yield (
                    f"{variant.name}/{delay}m/{scale}x/{target}/matched-entries",
                    fixed,
                    [],
                )


def replay_delay(
    rows, shared_days, tape, variants, delay, cutoff, entry_only, include_ledger, sliced_entry=False
):
    result = {}
    exit_jobs = defaultdict(list)
    ledger = {}
    if sliced_entry:
        arms = [
            arm
            for variant in variants
            for arm in (
                (variant, 1, 0),
                (
                    replace(variant, name=f"{variant.name}-sliced", sliced=True),
                    MAX_SIZE_MULTIPLE,
                    0,
                ),
            )
        ]
    else:
        schedules = ((1, (0,)), (5, (0,) if entry_only else (0, 3, 5)))
        arms = [
            (v, scale, target) for v in variants for scale, exits in schedules for target in exits
        ]

    def progress(opened):
        print(
            json.dumps({"delay_running": delay, "days_opened": opened, "days_planned": len(rows)}),
            flush=True,
        )

    choose_sale = None if entry_only else maker_lookup(tape)
    replay_options = {"delay": delay, "progress": progress, "choose_sale": choose_sale}
    if len(shared_days) == len(rows):
        matrix = run_matrix(rows, tape, arms, cutoff, **replay_options)
        common = None
    else:
        matrix, common = run_matrix(rows, tape, arms, cutoff, shared=shared_days, **replay_options)
    for name, state, packages in record_matrix(
        rows, matrix, arms, tape, delay, cutoff, exit_jobs, choose_sale
    ):
        result[name] = {"all_available": results_for(state, packages, cutoff)}
        if include_ledger:
            ledger[name] = {"all_available": state.fills}
    if common is None:
        for name, row in result.items():
            row["shared_partitions"] = row["all_available"]
            if include_ledger:
                ledger[name]["shared_partitions"] = ledger[name]["all_available"]
    else:
        for name, state, packages in record_matrix(
            rows, common, arms, tape, delay, cutoff, exit_jobs, choose_sale
        ):
            result[name]["shared_partitions"] = results_for(state, packages, cutoff)
            if include_ledger:
                ledger[name]["shared_partitions"] = state.fills
    return result, ledger, dict(exit_jobs)


def replay_process(
    rows,
    shared_days,
    cache,
    depth,
    known_digests,
    variants,
    delay,
    cutoff,
    entry_only,
    ledger,
    sliced_entry,
):
    tape = Tape(cache, depth, known_digests=known_digests)
    replay = replay_delay(
        rows, shared_days, tape, variants, delay, cutoff, entry_only, ledger, sliced_entry
    )
    return *replay, tape.evidence()


def completed_windows(args, rows, shared_days, tape, variants, cutoff):
    workers = min(getattr(args, "replay_workers", 1), len(args.delay))
    sliced_entry = getattr(args, "sliced_entry", False)
    if workers == 1:
        for delay in args.delay:
            replay = replay_delay(
                rows,
                shared_days,
                tape,
                variants,
                delay,
                cutoff,
                args.entry_only,
                bool(args.ledger),
                sliced_entry,
            )
            yield delay, (*replay, None)
        return
    with ProcessPoolExecutor(max_workers=workers) as pool:
        pending = {
            pool.submit(
                replay_process,
                rows,
                shared_days,
                tape.root,
                tape.depth_channel,
                tape.known_digests,
                variants,
                delay,
                cutoff,
                args.entry_only,
                bool(args.ledger),
                sliced_entry,
            ): delay
            for delay in args.delay
        }
        for future in as_completed(pending):
            yield pending[future], future.result()


def study(args, tape, coverage, rows, shared, jobs, skill, *, inventory=False):
    cutoff = args.cutoff or datetime.combine(args.end + timedelta(days=3), time(0), UTC)
    result = {}
    exit_jobs = defaultdict(list)
    ledger = {}
    evidence = {}
    per_delay = {delay: shared[delay] for delay in args.delay}
    shared_days = set.intersection(*per_delay.values())
    variants = [] if inventory else selected_variants(args)
    if variants:
        for delay, (window, fills, requests, source) in completed_windows(
            args, rows, shared_days, tape, variants, cutoff
        ):
            result.update(window)
            ledger.update(fills)
            for key, value in requests.items():
                exit_jobs[key].extend(value)
            if source:
                evidence[delay] = source
            if len(args.delay) > 1:
                path = args.output.parent / f"{args.output.stem}.windows" / f"{delay}.json"
                write(
                    path,
                    {
                        "entry_delay_minutes": delay,
                        "start": args.start,
                        "end": args.end,
                        "report_cutoff_utc": cutoff,
                        "common_station_days": len(shared_days),
                        "entry_only": args.entry_only,
                        "variants": window,
                        "telonex_evidence": source or tape.evidence(),
                    },
                )
            print(json.dumps({"delay_completed": delay, "regimes": len(result)}), flush=True)
    counts = {
        name: dict(Counter(row[name] for row in coverage))
        for name in ("forecast", "market", "fees", "payouts", "entry_depth")
    }
    report = {
        "study": "exploratory",
        "start": args.start,
        "end": args.end,
        "report_cutoff_utc": cutoff,
        "station_days": len(coverage),
        "listing_coverage_before_jan19": dict(
            Counter(row["market"] for row in coverage if row["day"] < date(2026, 1, 19))
        ),
        "counts": counts,
        "coverage": coverage,
        "model_skill": skill,
        "entry_partitions_planned": len(jobs),
        "entry_delays_minutes": args.delay,
        "common_station_days": len(shared_days),
        "covered_station_days_by_delay": {delay: len(days) for delay, days in per_delay.items()},
        "exit_requests": [
            (*key, merged_windows(windows)) for key, windows in sorted(exit_jobs.items())
        ],
        "variants": result,
        "input_evidence": input_evidence(args, tape),
    }
    if evidence:
        report["input_evidence"]["window_telonex"] = dict(sorted(evidence.items()))
    write(args.output, report)
    if args.ledger:
        write(args.ledger, ledger)
    print(
        json.dumps(
            {
                "station_days": len(coverage),
                "counts": counts,
                "regimes": len(result),
                "entry_partitions_planned": len(jobs),
                "exit_partitions_planned": len(exit_jobs),
                "replay_inputs": len(rows),
            }
        )
    )


def input_evidence(args, tape):
    captures = (*args.gamma, *((args.market_cache,) if args.market_cache else ()))
    manifests = {}
    required = {slug(*day) for day in scope(args)}
    for folder in (p for p in captures if p.is_dir()):
        digest = hashlib.sha256()
        count = 0
        for item in event_files(folder, required if folder == args.market_cache else None):
            digest.update(f"{item.name} {sha(item)}\n".encode())
            count += 1
        manifests[str(folder)] = {"files": count, "sha256": digest.hexdigest()}
    paths = (*args.forecast, *captures, *args.oracle, *args.legacy, args.templates, args.catalog)
    return {
        "file_sha256": {str(p): sha(p) for p in paths if p and p.is_file()},
        "market_directory_manifests": manifests,
        "telonex": tape.evidence(),
        "runtime_sha256": {
            path.name: sha(path) for path in sorted(Path(__file__).parent.glob("*.py"))
        },
    }


def parser():
    cli = argparse.ArgumentParser(prog="arison-backtest")
    cli.add_argument(
        "action",
        choices=(
            "inventory",
            "catalog",
            "discover",
            "oracle",
            "plan",
            "acquire",
            "study",
            "acquire-exits",
            "check-acquisition",
        ),
    )
    cli.add_argument("--start", type=date.fromisoformat, default=START)
    cli.add_argument("--end", type=date.fromisoformat, default=END)
    cli.add_argument("--station", action="append", choices=STATIONS)
    cli.add_argument("--forecast", type=Path, action="append", default=[])
    cli.add_argument("--gamma", type=Path, action="append", default=[])
    cli.add_argument("--market-cache", type=Path)
    cli.add_argument("--oracle", type=Path, action="append", default=[])
    cli.add_argument("--legacy", type=Path, action="append", default=[])
    cli.add_argument("--templates", type=Path, default=Path("config/awc-templates.json"))
    cli.add_argument("--cache", type=Path, required=True)
    cli.add_argument("--catalog", type=Path)
    cli.add_argument("--catalog-parquet", type=Path)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--ledger", type=Path)
    cli.add_argument("--from-study", type=Path)
    cli.add_argument("--from-plan", type=Path)
    cli.add_argument("--plan-output", type=Path)
    cli.add_argument("--cutoff", type=instant)
    cli.add_argument("--limit", type=int, default=100)
    cli.add_argument("--workers", type=int, choices=range(1, 9), default=4)
    cli.add_argument("--replay-workers", type=int, choices=range(1, 9), default=1)
    cli.add_argument("--min-free-gib", type=D, default=D(8))
    cli.add_argument("--depth", choices=CHANNELS[:-1], default=CHANNELS[0])
    cli.add_argument("--quotes", action="store_true")
    cli.add_argument("--delay", type=int, choices=DELAYS, action="append")
    cli.add_argument("--entry-only", action="store_true")
    cli.add_argument(
        "--sliced-entry",
        action="store_true",
        help="Compare baseline 1× and sliced up to 5× for each selected strategy",
    )
    cli.add_argument("--variant", choices=[v.name for v in VARIANTS], action="append")
    cli.add_argument("--venue-address", type=ipaddress.IPv4Address)
    return cli


def main():
    cli = parser()
    args = cli.parse_args()
    args.station = list(dict.fromkeys(args.station or STATIONS))
    args.delay = sorted(set(args.delay or DELAYS))
    if args.sliced_entry:
        if args.action != "study" or not args.entry_only:
            cli.error("--sliced-entry requires an entry-only study")
        if args.depth != "book_snapshot_full":
            cli.error("--sliced-entry requires full-depth order books")
        args.variant = args.variant or ["yes2-80"]
    if args.start > args.end or args.limit < 1 or args.min_free_gib < ZERO:
        cli.error("Invalid study date range, batch limit or disk floor")
    if args.action == "discover" and not args.market_cache:
        cli.error("discover requires --market-cache")
    if args.action in ("inventory", "study", "oracle", "catalog", "plan") and not args.output:
        cli.error("This command requires --output")
    if args.action == "catalog" and not args.catalog_parquet:
        cli.error("catalog requires --catalog-parquet")
    if args.action == "acquire-exits" and not args.from_study:
        cli.error("acquire-exits requires --from-study")
    if args.action == "check-acquisition" and bool(args.from_plan) == bool(args.from_study):
        cli.error("check-acquisition requires exactly one of --from-plan or --from-study")
    try:
        if args.action == "catalog":
            return catalog(args)
        if args.action == "discover":
            return discover(args)
        if args.action == "oracle":
            return oracle(args)
        tape = Tape(args.cache, args.depth)
        if args.action == "acquire-exits":
            return download(args, read_jobs(args.from_study, "exit_requests"))
        if args.action == "acquire" and args.from_plan:
            return download(args, read_jobs(args.from_plan, "entry_requests"))
        if args.action == "check-acquisition":
            jobs = (
                read_jobs(args.from_plan, "entry_requests")
                if args.from_plan
                else read_jobs(args.from_study, "exit_requests")
            )
            counts = Counter(tape.partition_status(*job, windows) for job, windows in jobs.items())
            return print(json.dumps({"planned": len(jobs), **dict(counts)}), flush=True)
        assess_depth = args.action not in ("acquire", "plan")
        coverage, rows, shared, jobs, skill = load_study(args, tape, assess_depth=assess_depth)
        if not assess_depth:
            path = args.output if args.action == "plan" else args.plan_output
            if path:
                write(
                    path,
                    {
                        "entry_requests": [
                            (*key, merged_windows(v)) for key, v in sorted(jobs.items())
                        ]
                    },
                )
            if args.action == "plan":
                return print(
                    json.dumps(
                        {
                            "planned": len(jobs),
                            "station_days": len(coverage),
                            "compatible_station_days": sum(
                                row["market"] == "compatible" for row in coverage
                            ),
                        }
                    )
                )
            return download(args, jobs)
        return study(
            args, tape, coverage, rows, shared, jobs, skill, inventory=args.action == "inventory"
        )
    except RuntimeError as exc:
        cli.exit(1, f"{exc}\n")


def read_jobs(path, field):
    return {
        (asset, date.fromisoformat(day), channel): windows
        for asset, day, channel, windows in read(path)[field]
    }


if __name__ == "__main__":
    main()
