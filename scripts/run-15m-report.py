"""Replay the fixed 15-minute report and write compact, private daily checkpoints."""

import hashlib
import runpy
from argparse import ArgumentParser
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from arison_backtest import cli
from arison_backtest.capacity import ROSTER, Scenario, measured, parameter_scenarios
from arison_backtest.model import END, ONE, START, STATIONS, VARIANTS, ZERO, D
from arison_backtest.replay import run_matrix

ROOT = Path(__file__).resolve().parents[1]
BASE = runpy.run_path(str(ROOT / "scripts" / "run-capacity.py"))
DELAY = 15

# P&L, spend, fees, fills, winning fills, payout, target shares, filled shares,
# price difference from 1× times shares, attempted packages, quote locks, thin locks.
WIDTH = 12


class KualaLumpurTopOneScenario(Scenario):
    def variants_for(self, station):
        if station == "WMKK":
            scenario = replace(self, assignment=("yes1-60",))
            return Scenario.variants_for(scenario, station)
        return super().variants_for(station)


def strategies(scope, *, scaled_screen=False, kuala_lumpur_top_one=False, uncapped_picked=False):
    if scope == "all":
        if scaled_screen:
            return {
                f"{variant.name}/scaled": Scenario(
                    30, 120, assignment=(variant.name,), fee_policy="dated"
                )
                for variant in VARIANTS
            }
        return {
            f"{variant.name}/{mode}": Scenario(
                size,
                size,
                assignment=(variant.name,),
                one_shot=mode == "one",
                fee_policy="dated",
            )
            for variant in VARIANTS
            for mode, size in (("base", 1), ("one", 5), ("split", 5))
        }
    scenario_type = KualaLumpurTopOneScenario if kuala_lumpur_top_one else Scenario
    starting_cash = None if uncapped_picked else D(1000)
    portfolio = {
        mode: scenario_type(size, size, cash=starting_cash, one_shot=mode == "one", fee_policy="dated")
        for mode, size in (("base", 1), ("one", 5), ("split", 5))
    }
    portfolio.update(
        {
            f"large/{name}": replace(scenario_type(**vars(case)), cash=starting_cash, fee_policy="dated")
            for name, case in parameter_scenarios().items()
        }
    )
    return portfolio


def event_series(amounts):
    return [[stamp.isoformat(), value] for stamp, value in sorted(amounts.items())]


def compact(state, packages, *, funding):
    daily = defaultdict(lambda: [ZERO] * WIDTH)
    groups = defaultdict(lambda: [ZERO] * WIDTH)
    settled = defaultdict(lambda: defaultdict(lambda: ZERO))
    capital = defaultdict(lambda: ZERO)
    reasons = Counter()
    unmatched = ZERO
    unsettled = 0
    for fill in state.fills:
        day = fill["day"].isoformat()
        spend = fill["notional"] + fill["fee"]
        values = [
            fill["net"] if fill["net"] is not None else ZERO,
            spend,
            fill["fee"],
            1,
            int(fill["net"] is not None and fill["net"] > ZERO),
            fill["payout"] or ZERO,
        ]
        for series, key in (
            (daily, (fill["station"], day)),
            (groups, (fill["strategy"], fill["station"], day)),
        ):
            for index, value in enumerate(values):
                series[key][index] += value
        if fill["net"] is not None:
            settled[fill["day"]][fill["settled_at"]] += fill["net"]
            capital[fill["settled_at"]] -= spend
        else:
            unsettled += 1
        capital[fill["filled_at"]] += spend
    for package in packages:
        adaptive = package.adaptive
        thin = adaptive.initial_depth is not None and adaptive.initial_depth < ONE
        key = package.forecast.station, package.forecast.day.isoformat()
        if not any(leg.filled for leg in adaptive.legs.values()):
            reasons[package.last_reason or "window_unavailable"] += 1
        legs = list(adaptive.legs.values())
        if len(legs) == 2:
            low, high = sorted(legs, key=lambda leg: leg.fraction)
            unmatched += (high.fraction - low.fraction) * high.target
        values = [
            sum((leg.target for leg in legs), ZERO),
            sum((leg.filled for leg in legs), ZERO),
            sum((leg.paid - leg.reference * leg.filled for leg in legs), ZERO),
            1,
            int(bool(legs)),
            int(thin),
        ]
        for row in (daily[key], groups[package.variant.name, *key]):
            for index, value in enumerate(values, start=6):
                row[index] += value
    results = {
        "rows": [[*key, *row] for key, row in sorted(daily.items())],
        "groups": [[*key, *row] for key, row in sorted(groups.items())] if funding else [],
        "settled": [[day, event_series(events)] for day, events in sorted(settled.items())],
        "capital": event_series(capital),
        "no_fill": reasons,
        "unmatched": unmatched,
        "unsettled_fills": unsettled,
        "total": sum((row[0] for row in daily.values()), ZERO),
    }
    if funding:
        results["funding"] = {
            "peak": state.peak_funding,
            "open": state.peak_open_cost,
            "drawdown": state.drawdown,
        }
        assert results["total"] == measured(state, packages)["closed_pnl"]
    return results


def replay(scope, key, rows, archive, cutoff, checkpoint, signature, case_options):
    cache, recovery, digests = archive
    tape = BASE["CombinedTape"](cache, recovery, known_digests=digests)
    states = run_matrix(
        rows,
        tape,
        [],
        cutoff,
        delay=DELAY,
        capacity_scenarios=strategies(scope, **case_options),
        progress=lambda n: BASE["progress"](job=key, opened=n, total=len(rows)),
    )
    report = {
        "signature": signature,
        "scope": scope,
        "key": key,
        "archive": tape.evidence(),
        "arms": {
            name: compact(state, packages, funding=scope == "picked")
            for name, (state, packages, _) in states.items()
        },
    }
    cli.write(checkpoint, report)
    return key


def coverage_row(item, bridges, common):
    station, day = item["station"], item["day"]
    return [
        station,
        day,
        (station, day) in common,
        item["forecast"],
        bridges.get((station, day), ""),
        item["market"],
        item.get("entry_depth_by_delay", {}).get(DELAY, "unknown"),
    ]


def forecast_hits(rows):
    result = []
    for forecast, market in rows:
        wins = {b.bounds for b in market.brackets.values() if b.yes.payout == ONE}
        if len(wins) == 1 and all(b.yes.payout in (ZERO, ONE) for b in market.brackets.values()):
            winner = next(iter(wins))
            result.append(
                [
                    forecast.station,
                    forecast.day,
                    int(forecast.ranked[0].bounds == winner),
                    int(winner in {b.bounds for b in forecast.ranked[:2]}),
                ]
            )
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(r"D:\arison-weather-backtest-data"))
    parser.add_argument("--recovery", type=Path, default=BASE["RECOVERY"])
    parser.add_argument(
        "--original-rules",
        type=Path,
        default=ROOT.parent
        / "arison-weather-backtest"
        / "out"
        / "detailed-report"
        / "noaa-wu-verified-rule-map.json",
    )
    parser.add_argument("--output", type=Path, default=ROOT / "out" / "15m-replay")
    parser.add_argument("--start", type=date.fromisoformat, default=START)
    parser.add_argument("--end", type=date.fromisoformat, default=END)
    parser.add_argument("--workers", type=int, default=7)
    parser.add_argument("--picked-only", action="store_true", help="Replay only the assigned 11-station portfolio")
    parser.add_argument("--scaled-screen", action="store_true", help="Replay only the 29-station screen at 30× YES and 120× NO")
    parser.add_argument(
        "--kuala-lumpur-top-one",
        action="store_true",
        help="Assign Top 1 YES at 60¢ to Kuala Lumpur in the picked portfolio",
    )
    parser.add_argument(
        "--uncapped-picked", action="store_true", help="Replay the picked portfolio without a cash limit"
    )
    options = parser.parse_args()
    if options.start > options.end:
        parser.error("Start must precede end")
    target = options.output
    target.mkdir(parents=True, exist_ok=True)
    args = BASE["study_args"](options)
    args.start, args.end, args.delay = options.start, options.end, [DELAY]
    tape = BASE["CombinedTape"](args.cache, options.recovery)
    bridges = BASE["bridge_days"](args.legacy)
    dependencies = (
        Path(__file__),
        ROOT / "scripts" / "run-capacity.py",
        *sorted((ROOT / "src" / "arison_backtest").glob("*.py")),
        *args.forecast,
        *args.legacy,
        *args.oracle,
    )
    digest = hashlib.sha256(
        repr((args.start, args.end, [cli.sha(path) for path in dependencies])).encode()
    ).hexdigest()
    result = {
        "status": "validating",
        "start": args.start,
        "end": args.end,
        "scopes": {},
        "jobs": {},
    }
    manifest = target / "manifest.json"
    cutoff = datetime.combine(args.end + timedelta(days=3), time(), UTC)
    if options.picked_only and options.scaled_screen:
        parser.error("Choose one replay scope")
    if (options.kuala_lumpur_top_one or options.uncapped_picked) and options.scaled_screen:
        parser.error("Picked portfolio options require the picked replay scope")
    scopes = [] if options.scaled_screen else [("picked", sorted(ROSTER))]
    if not options.picked_only:
        scopes.append(("all", sorted(STATIONS)))
    with ProcessPoolExecutor(max_workers=options.workers) as pool:
        futures = {}
        for scope, roster in scopes:
            args.station = roster
            revised = scope == "picked" and options.kuala_lumpur_top_one
            uncapped = scope == "picked" and options.uncapped_picked
            case_options = {
                "scaled_screen": options.scaled_screen,
                "kuala_lumpur_top_one": revised,
                "uncapped_picked": uncapped,
            }
            cases = strategies(scope, **case_options)
            # Use the same archive requirements as the original portfolio, so the
            # comparison changes the orders but retains the original verified cohort.
            coverage_cases = strategies(scope) if revised else cases
            variants = {
                station: tuple(
                    dict.fromkeys(v for case in coverage_cases.values() for v in case.variants_for(station))
                )
                for station in roster
            }
            coverage, rows, verified, _, _ = cli.load_study(
                args,
                tape,
                variants_by_station=variants,
            )
            common = verified[DELAY]
            rows = [(f, m) for f, m in rows if (f.station, f.day) in common]
            groups = defaultdict(list)
            for pair in rows:
                epoch = (pair[0].day - args.start).days // 14
                # Only the wallet-limited portfolio needs one chronological execution batch.
                key = f"{scope}-{epoch:02d}" if scope == "all" or uncapped else scope
                groups[key].append(pair)
            result["scopes"][scope] = {
                "station_days": len(rows),
                "stations": roster,
                "coverage": [coverage_row(item, bridges, common) for item in coverage],
                "hits": forecast_hits(rows),
                "jobs": sorted(groups),
                "arm_count": len(cases),
            }
            if scope == "picked":
                result["scopes"][scope]["starting_cash"] = None if uncapped else int(cases["base"].cash)
                result["scopes"][scope]["assignments"] = {
                    station: [variant.name for variant in cases["base"].variants_for(station)]
                    for station in roster
                }
            BASE["progress"](
                phase="Validated", scope=scope, station_days=len(rows), jobs=len(groups)
            )
            # A private checkpoint is reused only when inputs and the verified receipt set agree.
            signature = f"{digest}:{tape.evidence()['sha256']}:{scope}:{tuple(case_options.values())}"
            archive = args.cache, options.recovery, tape.known_digests.copy()
            for key, subset in groups.items():
                saved = target / f"{key}.json"
                if saved.is_file() and cli.read(saved).get("signature") == signature:
                    result["jobs"][key] = "complete"
                else:
                    result["jobs"][key] = "running"
                    future = pool.submit(
                        replay, scope, key, subset, archive, cutoff, saved, signature, case_options
                    )
                    futures[future] = key
            cli.write(manifest, result)
        result["status"] = "running"
        cli.write(manifest, result)
        errors = {}
        for future in as_completed(futures):
            key = futures[future]
            try:
                future.result()
                result["jobs"][key] = "complete"
                BASE["progress"](phase="Completed replay batch", job=key)
            except Exception as exc:
                result["jobs"][key] = "failed"
                errors[key] = repr(exc)
                BASE["progress"](phase="Failed", job=key, error=repr(exc))
            cli.write(manifest, result)
    result["status"] = "failed" if errors else "complete"
    result["errors"] = errors
    cli.write(manifest, result)
    if errors:
        raise RuntimeError(errors)


if __name__ == "__main__":
    main()
