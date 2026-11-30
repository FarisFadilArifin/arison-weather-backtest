"""Run the 11-station adaptive capacity study against the expanded archives."""

import hashlib
import json
from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from arison_backtest import cli
from arison_backtest.capacity import (
    ROSTER,
    STRATEGIES,
    Scenario,
    measured,
    paired_changes,
    parameter_scenarios,
    scenarios,
    station_strategies,
)
from arison_backtest.inputs import cdf_forecast, normalized_source, probabilities
from arison_backtest.model import AGE, END, ONE, START, ZERO, D
from arison_backtest.replay import run_matrix
from arison_backtest.telonex import Tape

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = {"RJTT", "RKSI", "RKPK", "ZSPD", "RCSS"}
RECOVERY = Path(r"C:\arison-weather-backtest-recovery\telonex")


class CombinedTape(Tape):
    def __init__(self, root, recovery, *, known_digests=None):
        super().__init__(root, known_digests=known_digests)
        self.recovery = Tape(recovery, known_digests=self.known_digests)
        self.recovery._seen = self._seen

    def _partition(self, asset, day, channel):
        original = super()._partition(asset, day, channel)
        return (
            original
            if original and original.path
            else (self.recovery._partition(asset, day, channel) or original)
        )


def study_args(options):
    data = options.data_root
    out = ROOT / "out"
    values = [
        "study",
        "--cache",
        str(data / "telonex"),
        "--market-cache",
        str(data / "gamma"),
        "--catalog",
        str(data / "catalog.json"),
        "--oracle",
        str(data / "oracle-full.json"),
        "--templates",
        str(ROOT / "config" / "awc-templates.json"),
        "--output",
        str(options.output),
        "--entry-only",
        "--replay-workers",
        "6",
    ]
    for rules in (
        options.original_rules,
        out / "wu-history-recovery-rule-map.json",
        out / "noaa-official-bracket-rule-map.json",
    ):
        values += ["--legacy", str(rules)]
    for source in ("historical-native", "sealed-cdf", "issued-roster", "issued-november"):
        values += ["--forecast", str(data / "forecasts" / f"{source}.json")]
    for name in ("yes1-50", *STRATEGIES):
        values += ["--variant", name]
    return cli.parser().parse_args(values)


def progress(**row):
    print(json.dumps(row, default=str), flush=True)


def bridge_days(paths):
    types = ("wu_equals_noaa", "wu_equals_noaa", "noaa_in_official_bracket")
    return {
        (row["station"], date.fromisoformat(row["day"])): evidence
        for path, evidence in zip(paths, types, strict=True)
        for row in cli.read(path).values()
    }


def pairs(rows, export, bridges, tape, delays):
    candidate_rows = {}
    rejected = Counter()
    for old, market in rows:
        key = old.station, old.day
        record = export.get(key)
        if record is None:
            continue
        new = cdf_forecast(record, key)
        if (normalized_source(new.source), new.unit) != (normalized_source(old.source), old.unit):
            rejected[old.station, "target_source_or_unit"] += 1
            continue
        if record["provenance"]["original_target"]["rounding"] != "floor(x + 0.5)":
            rejected[old.station, "rounding"] += 1
            continue
        matched_clock = max(old.received, new.received)
        old = replace(old, received=matched_clock)
        new = replace(new, received=matched_clock, ranked=probabilities(new, market.brackets))
        variants = [STRATEGIES[name] for name in station_strategies(old.station)]
        assets = cli.assets_for(old, market, variants) | cli.assets_for(new, market, variants)
        if not assets or any(t.terms.fee_rate is None or t.payout is None for t in assets.values()):
            rejected[old.station, "fees_or_payouts"] += 1
            continue
        if not all(
            tape.covers(assets, opening - AGE, closing)
            for opening, closing in (old.window(delay) for delay in delays)
        ):
            rejected[old.station, "paired_book_coverage"] += 1
            continue
        candidate_rows[key] = (old, new, market, bridges.get(key))
    return candidate_rows, {f"{s}/{reason}": n for (s, reason), n in rejected.items()}


def forecast_skill(rows, column):
    counts = Counter()
    for row in rows:
        forecast, market = row[column], row[2]
        outcomes = [
            bracket.bounds for bracket in market.brackets.values() if bracket.yes.payout == ONE
        ]
        if len(outcomes) != 1 or any(
            bracket.yes.payout not in (ZERO, ONE) for bracket in market.brackets.values()
        ):
            continue
        counts["days"] += 1
        counts["top1_hits"] += forecast.ranked[0].bounds == outcomes[0]
        counts["top2_hits"] += outcomes[0] in {b.bounds for b in forecast.ranked[:2]}
    return dict(counts)


def replay(rows, archive, arms, delay, cutoff, name, *, parameter_cases=None):
    cache, recovery, digests = (archive, RECOVERY, None) if isinstance(archive, Path) else archive
    tape = CombinedTape(cache, recovery, known_digests=digests)
    states = run_matrix(
        rows,
        tape,
        [],
        cutoff,
        delay=delay,
        capacity_scenarios=arms,
        progress=lambda n: progress(job=name, opened=n, total=len(rows)),
    )
    if parameter_cases is None:
        return {key: measured(state, packages) for key, (state, packages, _) in states.items()}
    cases = {}
    for case in parameter_cases:
        group = {key: states[case, key] for key in parameter_scenarios()}
        cases[case] = {
            "arms": {key: measured(state, packages) for key, (state, packages, _) in group.items()},
            "changes": {
                key: paired_changes(group["reference"], group[key], key)
                for key in group
                if key != "reference"
            },
        }
    return {
        "cases": cases,
        "archive_receipts": tape.evidence(),
    }


def original_screen(path):
    if not path.is_file():
        return {}
    old = cli.read(path)
    return {
        "start": old["start"],
        "end": old["end"],
        "common_station_days": old["common_station_days"],
        "metrics": {
            str(delay): {
                variant: records["shared_partitions"]
                for key, records in old["variants"].items()
                for variant, window, size, exit_strategy, account in (key.split("/"),)
                if (window, size, exit_strategy, account)
                == (f"{delay}m", "1x", "settle", "portfolio")
            }
            for delay in (0, 15)
        },
    }


def parameter_study(args, options, tape, bridges):
    arms = parameter_scenarios()
    cases = {
        "captured": {"fee_policy": "captured", "cash": None},
        "dated": {"fee_policy": "dated", "cash": None},
        "dated_wallet": {"fee_policy": "dated", "cash": D(options.wallet)},
    }
    matrix = {
        (case, name): replace(arm, **settings)
        for case, settings in cases.items()
        for name, arm in arms.items()
    }
    eligible = {
        station: tuple(
            dict.fromkeys(variant for arm in arms.values() for variant in arm.variants_for(station))
        )
        for station in args.station
    }
    only_days = set(cli.scope(args)) - bridges.keys()
    output = {
        "status": "validating",
        "start": args.start,
        "end": args.end,
        "arms": {key: asdict(value) for key, value in arms.items()},
        "execution": "venue_clock_signed_fok",
        "dated_fee_cutover": "per_arrival",
        "cases": cases,
        "cohorts": {},
        "original_screen": original_screen(
            options.original_rules.parent.parent / "fast" / "entry-study.json"
        ),
    }
    cli.write(options.output, output)
    coverage, rows, shared, _, _ = cli.load_study(
        args,
        tape,
        only_days=only_days,
        variants_by_station=eligible,
    )
    common = set.intersection(*(shared[delay] for delay in args.delay))
    rows = [
        (forecast, market)
        for forecast, market in rows
        if (forecast.station, forecast.day) in common
    ]
    cohort = {
        "station_days": len(rows),
        "by_month": dict(sorted(Counter(f.day.strftime("%Y-%m") for f, _ in rows).items())),
        "by_station": dict(sorted(Counter(f.station for f, _ in rows).items())),
        "forecast_evidence": dict(sorted(Counter(f.evidence for f, _ in rows).items())),
        "windows": {},
    }
    if options.match_baseline:
        baseline = cli.read(options.match_baseline)["cohorts"]["all_months"]
        for key in ("station_days", "by_month", "by_station"):
            if cohort[key] != baseline[key]:
                raise ValueError(f"Matched baseline cohort differs in {key}")
        output["baseline_sha256"] = cli.sha(options.match_baseline)
    output["scope_station_days_sha256"] = hashlib.sha256(
        "\n".join(sorted(f"{f.station}/{f.day}" for f, _ in rows)).encode()
    ).hexdigest()
    output["cohorts"]["all_months"] = cohort
    output["coverage"] = {
        "listed": sum(
            row["market"] in ("listed", "compatible", "rule_or_identity_unverified")
            for row in coverage
        ),
        "compatible": sum(row["market"] == "compatible" for row in coverage),
        "retrospective_exclusions": len(set(cli.scope(args)) & bridges.keys()),
    }
    output["sources"] = cli.input_evidence(args, tape)
    output["runner_sha256"] = cli.sha(Path(__file__))
    output["status"] = "running"
    cli.write(options.output, output)
    progress(phase="Matched cohort", all_months=len(rows))
    archive = args.cache, options.recovery, tape.known_digests
    cutoff = datetime.combine(args.end + timedelta(days=3), time(0), UTC)
    with ProcessPoolExecutor(max_workers=options.workers) as pool:
        jobs = {
            pool.submit(
                replay,
                rows,
                archive,
                matrix,
                delay,
                cutoff,
                f"all_months {delay}m parameters",
                parameter_cases=tuple(cases),
            ): delay
            for delay in args.delay
        }
        errors = {}
        for future in as_completed(jobs):
            delay = jobs[future]
            try:
                cohort["windows"][delay] = future.result()
                progress(phase="Completed", cohort="all_months", delay=delay)
            except Exception as exc:
                errors[f"all_months/{delay}"] = repr(exc)
                progress(phase="Failed", cohort="all_months", delay=delay, error=repr(exc))
            cli.write(options.output, output)
    output["status"] = "failed" if errors else "complete"
    if errors:
        output["errors"] = errors
    cli.write(options.output, output)
    if errors:
        raise RuntimeError(errors)


def model_replay(archive, comparison, delay, cutoff):
    cache, recovery, digests = (archive, RECOVERY, None) if isinstance(archive, Path) else archive
    output = {}
    for station in sorted(CANDIDATES):
        rows = [row for (key_station, _), row in comparison.items() if key_station == station]
        if not rows:
            continue
        for subset, selected in (
            ("matched_all", rows),
            ("ex_aug_sep", [row for row in rows if row[0].day.month not in (8, 9)]),
            (
                "pre_entry_rules_ex_aug_sep",
                [row for row in rows if row[0].day.month not in (8, 9) and not row[3]],
            ),
        ):
            output[f"{station}/{subset}"] = {
                "incumbent": forecast_skill(selected, 0),
                "candidate": forecast_skill(selected, 1),
            }
        active = station in ROSTER
        arms = (
            {key: scenarios()[key] for key in ("adaptive-5-5", "adaptive-30-120")}
            if active
            else {name: Scenario(5, 5, assignment=(name,)) for name in station_strategies(station)}
        )
        for column, label in ((0, "incumbent"), (1, "candidate")):
            tape = CombinedTape(cache, recovery, known_digests=digests)
            states = run_matrix(
                [(row[column], row[2]) for row in rows],
                tape,
                [],
                cutoff,
                delay=delay,
                capacity_scenarios=arms,
                progress=lambda n: progress(
                    job=f"{delay}m {station} {label}",
                    opened=n,
                    total=len(rows),
                ),
            )
            subsets = {
                "matched_all": {row[0].day for row in rows},
                "ex_aug_sep": {row[0].day for row in rows if row[0].day.month not in (8, 9)},
                "pre_entry_rules_ex_aug_sep": {
                    row[0].day for row in rows if row[0].day.month not in (8, 9) and not row[3]
                },
            }
            for subset, days in subsets.items():
                output[f"{station}/{subset}"][f"{label}_execution"] = {
                    key: execution_metrics(state, packages, days)
                    for key, (state, packages, _) in states.items()
                }
    return output


def execution_metrics(state, packages, days):
    from arison_backtest.replay import summarize

    result = summarize([row for row in state.fills if row["day"] in days])
    result["opportunities"] = sum(package.forecast.day in days for package in packages)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=START)
    parser.add_argument("--end", type=date.fromisoformat, default=END)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--parameter-study", action="store_true")
    parser.add_argument("--wallet", type=int, default=1000)
    parser.add_argument("--match-baseline", type=Path)
    parser.add_argument("--models", type=Path)
    parser.add_argument("--models-only", action="store_true")
    parser.add_argument("--pre-entry-rules-only", action="store_true")
    parser.add_argument("--data-root", type=Path, default=Path(r"D:\arison-weather-backtest-data"))
    parser.add_argument("--recovery", type=Path, default=RECOVERY)
    parser.add_argument(
        "--original-rules",
        type=Path,
        default=ROOT.parent
        / "arison-weather-backtest"
        / "out"
        / "detailed-report"
        / "noaa-wu-verified-rule-map.json",
    )
    parser.add_argument("--delay", type=int, choices=(0, 15), action="append")
    parser.add_argument("--scenario", action="append", choices=tuple(scenarios()))
    parser.add_argument("--workers", type=int, default=4)
    options = parser.parse_args()
    if options.models_only and not options.models:
        parser.error("--models-only requires --models")
    if options.parameter_study and (
        options.models or options.scenario or options.pre_entry_rules_only
    ):
        parser.error("--parameter-study supplies its own scenarios and pre-entry cohort")
    if options.output is None:
        name = (
            "capacity-parameters-corrected.json"
            if options.parameter_study
            else "capacity-study.json"
        )
        options.output = ROOT / "out" / name
    if options.wallet <= 0:
        parser.error("--wallet must be positive")
    if options.parameter_study and options.output.resolve() == (
        ROOT / "out" / "capacity-parameters.json"
    ):
        parser.error("Use a new path to preserve the original parameter results")
    args = study_args(options)
    args.start, args.end = options.start, options.end
    args.delay = options.delay or [0, 15]
    args.station = sorted(
        CANDIDATES if options.models_only else CANDIDATES | ROSTER if options.models else ROSTER
    )
    tape = CombinedTape(args.cache, options.recovery)
    arms = {
        key: value
        for key, value in scenarios().items()
        if not options.scenario or key in options.scenario
    }
    progress(phase="Validating archives")
    bridges = bridge_days(args.legacy)
    if options.parameter_study:
        parameter_study(args, options, tape, bridges)
        return
    exact_days = None
    if options.pre_entry_rules_only:
        exact_days = {
            (station, day)
            for station, day in cli.scope(args)
            if day.month not in (8, 9) and (station, day) not in bridges
        }
    _, rows, shared, _, _ = cli.load_study(args, tape, only_days=exact_days)
    common = set.intersection(*(shared[delay] for delay in args.delay))
    primary = [
        (forecast, market)
        for forecast, market in rows
        if forecast.station in ROSTER
        and forecast.day.month not in (8, 9)
        and (forecast.station, forecast.day) in common
    ]
    output = {
        "start": args.start,
        "end": args.end,
        "excluded_months": [8, 9],
        "pre_entry_rules_only": options.pre_entry_rules_only,
        "capacity_days": len(primary),
        "capacity_station_days": dict(Counter(forecast.station for forecast, _ in primary)),
        "arms": {key: asdict(value) for key, value in arms.items()},
        "capacity_evidence_days": dict(
            Counter(
                bridges.get((forecast.station, forecast.day), "source_compatible")
                for forecast, _ in primary
            )
        ),
        "capacity": {},
        "model_comparison": {},
        "status": "running",
        "sources": cli.input_evidence(args, tape),
        "runner_sha256": cli.sha(Path(__file__)),
    }
    cli.write(options.output, output)
    cutoff = datetime.combine(args.end + timedelta(days=3), time(0), UTC)
    with ProcessPoolExecutor(max_workers=options.workers) as pool:
        jobs = {}
        if not options.models_only:
            archive = args.cache, options.recovery, tape.known_digests
            for delay in args.delay:
                future = pool.submit(
                    replay, primary, archive, arms, delay, cutoff, f"{delay}m capacity"
                )
                jobs[future] = "capacity", delay
        if options.models:
            export = {
                (row["station"], date.fromisoformat(row["day"])): row
                for row in cli.read(options.models)["predictions"]
            }
            comparison, rejected = pairs(rows, export, bridges, tape, args.delay)
            output["model_rejections"] = rejected
            output["model_pairs"] = dict(Counter(station for station, _ in comparison))
            output["model_export_sha256"] = cli.sha(options.models)
            cli.write(options.output, output)
            archive = args.cache, options.recovery, tape.known_digests
            for delay in args.delay:
                future = pool.submit(model_replay, archive, comparison, delay, cutoff)
                jobs[future] = "model_comparison", delay
        for future in as_completed(jobs):
            section, delay = jobs[future]
            output[section][delay] = future.result()
            cli.write(options.output, output)
            progress(phase="Completed", study=section, delay=delay)
    output["status"] = "complete"
    cli.write(options.output, output)


if __name__ == "__main__":
    main()
