"""Build the interactive 15-minute report and its separate findings print source."""

import base64
import gzip
import json
from argparse import ArgumentParser
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
CITIES = dict(
    line.split(":", 1)
    for line in (
        "CYYZ:Toronto|EDDM:Munich|EGLC:London City|EHAM:Amsterdam|KATL:Atlanta|"
        "KAUS:Austin|KDAL:Dallas|KHOU:Houston|KLAX:Los Angeles|KLGA:New York|"
        "KMIA:Miami|KORD:Chicago|KSEA:Seattle|KSFO:San Francisco|LEMD:Madrid|"
        "LFPB:Paris|LIMC:Milan|MMMX:Mexico City|RCSS:Taipei|RJTT:Tokyo|RKPK:Busan|"
        "RKSI:Seoul–Incheon|WMKK:Kuala Lumpur|WSSS:Singapore|ZBAA:Beijing|"
        "ZGGG:Guangzhou|ZGSZ:Shenzhen|ZSPD:Shanghai|ZUUU:Chengdu"
    ).split("|")
)
YES_LABELS = {"yes1-60": "Top 1 · 60¢", "yes2-80": "Top 2 · 80¢"}
PLOTLY = ROOT.parent / "arison-weather-backtest" / "out" / "detailed-report" / "plotly-bundle.js"
ZERO = Decimal(0)


def read(path):
    return json.loads(path.read_bytes())


def coerce(row, key_columns):
    return row[:key_columns] + [float(item) for item in row[key_columns:]]


def run_metrics(events):
    cumulative = peak = drawdown = ZERO
    for value in (v for _, v in sorted(events.items())):
        cumulative += value
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
    return peak, drawdown, cumulative


def gather(replay):
    manifest = read(replay / "manifest.json")
    scope_data = {}
    for scope, info in manifest["scopes"].items():
        wallet_limited = scope == "picked" and info.get("starting_cash", 1000) is not None
        arms = defaultdict(list)
        jobs = [
            key
            for key in info["jobs"]
            if manifest["jobs"].get(key) == "complete" and (replay / f"{key}.json").is_file()
        ]
        if manifest["status"] == "complete":
            assert len(jobs) == len(info["jobs"])
        verified = {tuple(r[:2]) for r in info["coverage"] if r[2]}
        assert len(verified) == info["station_days"]
        for job in jobs:
            for key, arm in read(replay / f"{job}.json")["arms"].items():
                arms[key].append(arm)
        if manifest["status"] == "complete" and verified:
            assert len(arms) == info.get("arm_count", 39 if scope == "all" else 9)
        compact = {}
        for key, parts in arms.items():
            rows = [r for part in parts for r in part["rows"]]
            groups = [r for part in parts for r in part["groups"]]
            row_ids = {tuple(row[:2]) for row in rows}
            assert len(row_ids) == len(rows) and row_ids <= verified
            if manifest["status"] == "complete":
                assert row_ids == verified
            pnl = sum((Decimal(part["total"]) for part in parts), ZERO)
            assert pnl == sum((Decimal(r[2]) for r in rows), ZERO)
            for index in range(2, 8):
                if groups:
                    assert sum((Decimal(r[index]) for r in rows), ZERO) == sum(
                        (Decimal(r[index + 1]) for r in groups), ZERO
                    )
            settlements = defaultdict(lambda: ZERO)
            capital = defaultdict(lambda: ZERO)
            skips = Counter()
            for part in parts:
                for _, dates in part["settled"]:
                    for stamp, v in dates:
                        settlements[stamp] += Decimal(v)
                for stamp, v in part["capital"]:
                    capital[stamp] += Decimal(v)
                skips.update(part["no_fill"])
            _, drawdown, settled_pnl = run_metrics(settlements)
            peak, _, open_cost = run_metrics(capital)
            assert settled_pnl == pnl
            unsettled = sum(p["unsettled_fills"] for p in parts)
            if not unsettled:
                assert open_cost == ZERO
            if wallet_limited:
                assert drawdown == Decimal(parts[0]["funding"]["drawdown"])
                peak_funding = Decimal(parts[0]["funding"]["peak"])
            elif scope == "picked":
                # Cash required by executed fills is open cost minus realized profit.
                # Combine both streams across shards before taking the peak.
                cash_debits = {stamp: capital[stamp] - settlements[stamp] for stamp in capital.keys() | settlements.keys()}
                peak_funding, _, _ = run_metrics(cash_debits)
            else:
                peak_funding = None
            compact[key] = {
                "rows": [coerce(r, 2) for r in rows],
                "groups": [coerce(r, 3) for r in groups],
                "total": float(pnl),
                "realized_drawdown": float(drawdown),
                "peak_open": float(peak),
                "peak_funding": float(peak_funding) if peak_funding is not None else None,
                "skips": dict(skips),
                "unresolved": unsettled,
                "unmatched": float(sum((Decimal(p["unmatched"]) for p in parts), ZERO)),
            }
        scope_data[scope] = {**info, "arms": compact, "complete_jobs": len(jobs)}
    return {
        "start": manifest["start"],
        "end": manifest["end"],
        "status": manifest["status"],
        "scopes": scope_data,
    }


def saved_context(data, source, strict_picked):
    original = read(source / "capacity-parameters-corrected-november-exact.json")
    last = original["cohorts"]["all_months"]
    reference = last["windows"]["15"]["cases"]["dated_wallet"]["arms"]["reference"]
    data["issued"] = {
        "dates": [original["start"], original["end"]],
        "days": last["station_days"],
        "net": float(reference["closed_pnl"]),
        "spend": float(reference["buy_cost"]),
        "strategies": {key: float(value["closed_pnl"]) for key, value in reference["strategies"].items()},
    }
    protocol_path = ROOT / "config" / "15m-roster-forward-validation-2026-12.json"
    protocol_bytes = protocol_path.read_bytes()
    protocol = json.loads(protocol_bytes)
    original_rules = protocol["portfolio"]["station_rules"]
    picked = data["scopes"].get("picked", {})
    rules = picked.get("assignments", original_rules)
    if set(rules) != set(original_rules):
        raise ValueError("The picked replay station roster differs from the report roster")
    kuala_lumpur_top_one = rules["WMKK"] == ["yes1-60"]
    reference = picked.get("arms", {}).get("large/reference")
    if reference:
        assert all(variant in rules[station] for variant, station, *_ in reference["groups"])
    data["selectionEvidence"] = {
        "kualaLumpurTopOne": kuala_lumpur_top_one,
        "protocol": {
            "file": protocol_path.name,
            "bytes": base64.b64encode(protocol_bytes).decode("ascii"),
            "sha256": sha256(protocol_bytes).hexdigest(),
            "recorded": protocol["recorded_at"],
            "dates": protocol["market_dates_inclusive"],
        },
    }
    strict_arm = strict_picked.get("arms", {}).get("large/reference")
    if strict_arm and len(strict_arm["rows"]) == strict_picked["station_days"]:
        verified = [row for row in strict_picked["coverage"] if row[2]]
        if not any(row[4] for row in verified):
            dates = [row[1] for row in verified]
            data["selectionEvidence"]["strict"] = {
                "dates": [min(dates), max(dates)],
                "days": len(verified),
                "net": strict_arm["total"],
                "spend": sum(row[3] for row in strict_arm["rows"]),
            }
    data["cities"] = CITIES
    data["assignments"] = {
        code: [YES_LABELS[names[0]], "no-edge-10" in names] for code, names in rules.items()
    }


def money(value):
    return ("−" if value < 0 else "+" if value > 0 else "") + f"${abs(value):,.2f}"


def period_label(start, end):
    first, last = (date.fromisoformat(day) for day in (start, end))
    beginning = f"{first:%B} {first.day}"
    if first.year != last.year:
        beginning += f", {first.year}"
    return f"{beginning} to {last:%B} {last.day}, {last.year}"


def sum_rows(rows):
    return sum(Decimal(str(row[2])) for row in rows)


def comparison(data, variant="yes2-80"):
    arms = data["scopes"].get("all", {}).get("arms", {})
    one, split = (arms.get(f"{variant}/{mode}") for mode in ("one", "split"))
    if one is None or split is None:
        return None
    split_index = {tuple(row[:2]): row for row in split["rows"]}
    paired = [(row, split_index[tuple(row[:2])]) for row in one["rows"]]
    thin = [(a, b) for a, b in paired if a[12] and a[13]]
    return len(thin), sum_rows([a for a, _ in thin]), sum_rows([b for _, b in thin])


def build_print(data):
    picked = data["scopes"].get("picked", {})
    issued = data["issued"]
    arm = picked.get("arms", {}).get("large/reference")
    picked_dates = sorted({row[1] for row in picked.get("coverage", []) if row[2]})
    picked_period = f" from {period_label(picked_dates[0], picked_dates[-1])}" if picked_dates else ""
    retrospective = sum(bool(row[4]) for row in picked.get("coverage", []) if row[2])
    evidence = (
        f" {retrospective:,} required matching observed temperatures or the official winning range after settlement."
        if retrospective
        else ""
    )
    revised = data["selectionEvidence"]["kualaLumpurTopOne"]
    starting_cash = picked.get("starting_cash", 1000)
    funding = "No cash limit" if starting_cash is None else f"${starting_cash:,} starting wallet"
    issued_label = "November 1–24 · original roster" if revised else "Live forecast period · November 1–24"
    entries = [(issued_label, issued["net"], issued["spend"])]
    if arm:
        entries.insert(0, ("Picked 11 historical replay", arm["total"], sum(r[3] for r in arm["rows"])))
    body = "".join(
        f"<tr><th>{escape(label)}</th><td>{money(value)}</td><td>"
        f"{format(value / spend, '.1%') if spend else '—'}</td></tr>"
        for label, value, spend in entries
    )
    thin = comparison(data)
    if thin is None or not thin[0]:
        liquidity = "The interactive report compares thin books with those that can take a full order."
    else:
        count, one, split = thin
        liquidity = (
            f"In the 29-station screen, Top 2 YES at 80¢ had {count:,} days where the first qualifying book "
            f"was too thin for the 5× target. One-shot earned {money(one)} and slicing earned {money(split)} on those days."
        )
    contributions = [
        (label, sum(row[3] for row in arm["groups"] if row[0] == key))
        for key, label in (
            ("yes1-60", "Top 1 YES"),
            ("yes2-80", "Top 2 YES"),
            ("no-edge-10", "Best-edge NO"),
        )
        if arm
    ]
    ceiling = max((abs(value) for _, value in contributions), default=1) or 1
    bars = ""
    for label, value in contributions:
        length = abs(value) / ceiling * 50
        left = 50 - length if value < 0 else 50
        color = "#9b4252" if value < 0 else "#176b64"
        bars += (
            f'<div class="bar"><span>{escape(label)}</span><span class="track"><i '
            f'style="--left:{left:.3f}%;--width:{length:.3f}%;--color:{color}"></i></span>'
            f"<strong>{money(value)}</strong></div>"
        )
    update = data.get("pickedUpdate", {}).get("status")
    status = ""
    if update not in (None, "complete"):
        status = "<p class='note'>The figures below use the August–November replay while earlier dates are being checked.</p>"
        if update == "failed":
            status = "<p class='note'>The earlier-month replay stopped. The figures below use the August–November sample.</p>"
    elif data["status"] != "complete":
        status = "<p class='note'>Replay in progress. Figures reflect completed batches.</p>"
    return_on_spend = entries[0][1] / entries[0][2] if entries[0][2] else 0
    conclusion = (
        "The updated roster uses Top 1 YES at 60¢ in Kuala Lumpur. Historical results informed this change. "
        "The separate November check and the frozen forward test use the original Top 2 rule there."
        if revised
        else "Nine YES assignments came from the documented live roster. Two stations and four NO overlays were "
        "chosen during research. See Selection evidence in the interactive report for the checks and frozen test."
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Arison Weather | 15-minute findings</title>
<style>
@page {{ size:A4; margin:17mm 18mm; }} *{{box-sizing:border-box}} body{{font:11pt/1.5 'Segoe UI',Arial,sans-serif;color:#16343e;margin:0}}
section{{print-color-adjust:exact}}
header{{color:#176b64;border-bottom:2px solid #176b64;padding-bottom:10px;margin-bottom:20px;font-weight:600}}
h1,h2,h3,p{{margin:0}}h1{{font-size:27pt;line-height:1.1}}h2{{font-size:21pt;line-height:1.15}}h3{{font-size:13pt;margin-bottom:5px}}
p,li{{max-width:80ch}}.lead{{color:#49646c;margin-top:8px}}article{{margin-top:23px;break-inside:avoid}}
table{{width:100%;border-collapse:collapse;margin-top:8px}}th,td{{border-bottom:1px solid #d7e4e2;padding:9px 7px;text-align:left}}
td{{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}}ul{{margin:4px 0;padding-left:17px}}
.bar{{display:grid;grid-template-columns:1.35fr .8fr 75px;align-items:center;gap:9px;margin:8px 0;font-size:9pt}}
.track{{position:relative;height:10px;background:#edf2f1}}.track:before{{content:'';position:absolute;left:50%;height:10px;border-left:1px solid #64817d}}
.bar i{{position:absolute;left:var(--left);background:var(--color);width:var(--width);height:10px}}.bar strong{{text-align:right}}.note{{font-size:9.5pt;color:#49646c}}
.take{{padding:11px 13px;background:#eaf3f1;border-left:3px solid #176b64}}footer{{margin-top:auto;text-align:right;color:#49646c;font-size:9pt}}
</style><main>
<section><header>Arison Weather · Picked 11 portfolio</header><h1>{return_on_spend:.1%} return on spend</h1>
<p class="lead">30× YES / 120× NO · 15-minute entry delay · {funding}</p>{status}
<article><h3>Portfolio results after fees</h3><table><thead><tr><th>Replay</th><td>Net P&amp;L</td><td>Return on spend</td></tr></thead><tbody>{body}</tbody></table>
<p class="note">The historical replay has {picked.get("station_days", 0):,} station-days{picked_period}.{evidence} The live forecast period overlaps that history and uses simulated fills.</p></article>
<article><h3>Historical P&amp;L by strategy</h3>{bars}</article>
<article><h3>What thin books changed at 5×</h3><p>{liquidity}</p></article>
<article class="take"><h3>Conclusion</h3><p>{conclusion}</p></article>
</section></main></html>"""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, default=OUT / "15m-replay")
    parser.add_argument("--picked-replay", type=Path)
    parser.add_argument("--scaled-replay", type=Path)
    parser.add_argument("--output", type=Path, default=OUT / "collaborator")
    parser.add_argument("--print-source", type=Path, required=True)
    parser.add_argument("--plotly", type=Path, default=PLOTLY, help="Path to the Plotly JavaScript bundle")
    args = parser.parse_args()
    report = gather(args.replay)
    strict_picked = report["scopes"].get("picked", {})
    if args.picked_replay:
        manifest = args.picked_replay / "manifest.json"
        update = gather(args.picked_replay) if manifest.is_file() else {"status": "validating"}
        report["pickedUpdate"] = {"status": update["status"]}
        if update["status"] == "complete":
            if (update["start"], update["end"]) != (report["start"], report["end"]):
                raise ValueError("Picked portfolio and strategy screen cover different date ranges")
            report["scopes"]["picked"] = update["scopes"]["picked"]
    if args.scaled_replay:
        manifest = args.scaled_replay / "manifest.json"
        update = gather(args.scaled_replay) if manifest.is_file() else {"status": "validating"}
        scaled = update["scopes"].get("all", {}) if "scopes" in update else {}
        report["allScaled"] = {
            "status": update["status"],
            "complete": scaled.get("complete_jobs", 0),
            "jobs": len(scaled.get("jobs", [])),
        }
        if scaled:
            broad = report["scopes"]["all"]
            old_days = {tuple(r[:2]) for r in broad["coverage"] if r[2]}
            new_days = {tuple(r[:2]) for r in scaled["coverage"] if r[2]}
            if old_days != new_days:
                raise ValueError("Scaled screen and earlier sizes have different station-days")
            broad["arms"].update(scaled["arms"])
    saved_context(report, OUT, strict_picked)
    serialized = json.dumps(report, separators=(",", ":"), ensure_ascii=False)
    compressed = base64.b64encode(gzip.compress(serialized.encode(), mtime=0)).decode()
    template = (ROOT / "scripts" / "report-15m.html").read_text(encoding="utf-8")
    javascript = (ROOT / "scripts" / "report-15m.js").read_text(encoding="utf-8")
    plotly = args.plotly.read_text(encoding="utf-8").replace("</script", r"<\/script")
    plotly_license = (ROOT / "docs/third-party/plotly.js-LICENSE.txt").read_text(encoding="utf-8")
    content = template.replace("__PLOTLY__", plotly).replace("__REPORT_DATA__", compressed)
    content = content.replace("__DASHBOARD_SCRIPT__", javascript)
    content = content.replace("<!doctype html>", f"<!doctype html>\n<!--\n{plotly_license}\n-->", 1)
    args.output.mkdir(parents=True, exist_ok=True)
    html = args.output / "arison-weather-backtest-15m.html"
    staged = html.with_suffix(".tmp")
    staged.write_text(content, encoding="utf-8")
    staged.replace(html)
    args.print_source.write_text(build_print(report), encoding="utf-8")
    print(html)


if __name__ == "__main__":
    main()
