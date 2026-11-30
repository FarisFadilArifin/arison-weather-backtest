"""Build the standalone collaborator report from the completed capacity runs."""

import json
from argparse import ArgumentParser
from datetime import date
from decimal import Decimal
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "out"
NAME = "arison-weather-backtest-summary.html"
DELAYS = ("0", "15")

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="Arison's weather-market backtest results, strategy choices and the fresh November check.">
<title>Arison Weather | Backtest summary</title>
<style>
:root {
  color-scheme: light;
  --ink: #172b37;
  --muted: #495f6c;
  --accent: #00645b;
  --line: #d6e2e2;
  --paper: #fff;
  --loss: #982d3e;
  --loss-bg: #faf0f0;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: #eef3f2;
  color: var(--ink);
  font-family: "Segoe UI", Arial, sans-serif;
  font-size: 16px;
  line-height: 1.55;
}
main { max-width: 830px; margin: 0 auto; padding: 35px 20px 55px; }
.page {
  padding: 42px 48px 36px;
  margin-bottom: 22px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}
.brand {
  display: flex; align-items: baseline; justify-content: space-between; gap: 8px 24px;
  flex-wrap: wrap; padding-bottom: 14px; margin-bottom: 22px;
  border-bottom: 2px solid var(--accent); color: var(--muted); font-size: .83rem;
}
.brand strong { color: var(--accent); font-size: .98rem; }
h1, h2, h3, p { margin: 0; }
h1 { font-size: 2.55rem; line-height: 1.08; letter-spacing: -.045em; }
h2 { font-size: 1.65rem; line-height: 1.16; letter-spacing: -.025em; }
h3 { font-size: 1.04rem; line-height: 1.25; }
p + p { margin-top: 10px; }
.intro { margin-top: 10px; color: var(--muted); }
.section { margin-top: 25px; }
.section h3 { margin-bottom: 7px; }
table {
  width: 100%; border-collapse: collapse; table-layout: fixed;
  font-variant-numeric: tabular-nums; line-height: 1.35;
}
caption { text-align: left; font-weight: 650; margin-bottom: 9px; }
thead th {
  background: #eaf3f1; padding: 10px 11px; text-align: right;
  font-size: .81rem; color: #274752; font-weight: 650;
}
thead th:first-child { width: 54%; text-align: left; }
tbody th, td { border-bottom: 1px solid var(--line); padding: 12px 11px; }
tbody th { text-align: left; font-weight: 650; }
td { text-align: right; font-weight: 650; white-space: nowrap; }
.row-note { display: block; color: var(--muted); font-size: .81rem; font-weight: 400; margin-top: 3px; }
.profit { color: var(--accent); }
.loss { background: var(--loss-bg); }
.loss td, .ending { color: var(--loss); }
.note { color: var(--muted); font-size: .88rem; margin-top: 11px; }
.definitions { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 13px; margin: 12px 0 0; }
.definitions div { border-top: 2px solid var(--line); padding-top: 7px; }
dt { font-weight: 650; }
dd { margin: 3px 0 0; color: var(--muted); font-size: .91rem; }
.findings { padding: 0; margin: 0; list-style: none; }
.findings li { padding: 7px 0; border-bottom: 1px solid var(--line); }
.findings li:first-child { padding-top: 0; }
.findings li:last-child { border-bottom: 0; padding-bottom: 0; }
.takeaway { padding: 11px 15px; border-left: 3px solid var(--accent); background: #eaf3f1; }
.page-number { display: none; }
@media (max-width: 550px) {
  main { padding: 0; }
  .page { padding: 22px 15px 27px; border-radius: 0; margin-bottom: 10px; border-inline: 0; }
  h1 { font-size: 2.05rem; }
  h2 { font-size: 1.5rem; }
  .definitions { grid-template-columns: 1fr; gap: 10px; }
  thead th:first-child { width: 46%; }
  thead th, tbody th, td { padding: 8px 6px; }
  td { font-size: .88rem; }
}
@page { size: A4 portrait; margin: 17mm 18mm 15mm; }
@media print {
  * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  html, body { background: #fff; font-size: 11.1pt; }
  main { max-width: none; margin: 0; padding: 0; }
  .page {
    padding: 0; border: 0; margin: 0; min-height: 262mm;
    display: flex; flex-direction: column;
  }
  .page + .page { break-before: page; }
  .brand { margin-bottom: 17px; }
  .section { margin-top: 20px; }
  thead th:first-child { width: 54%; }
  thead th, tbody th, td { padding: 9px 11px; }
  .definitions { grid-template-columns: 1fr 1fr 1fr; gap: 13px; }
  .section, tr { break-inside: avoid; }
  .page-number {
    display: block; margin-top: auto; padding-top: 9px;
    color: var(--muted); text-align: right; font-size: .8rem;
  }
}
</style>
</head>
<body>
<main>
  <section class="page" aria-labelledby="title">
    <header class="brand"><strong>Arison Weather</strong><time datetime="2026-11-30">November 30, 2026</time></header>
    <h1 id="title">Weather market backtest</h1>
    <p class="intro">The reference strategy earned money in the historical replay. Its large order sizes lost almost the full starting wallet in a separate four-day check.</p>
    <div class="section">
      <table>
        <caption>Net results after fees with a __WALLET__ starting wallet</caption>
        <thead><tr><th scope="col">Sample</th><th scope="col">Original entry</th><th scope="col">15-minute delay</th></tr></thead>
        <tbody>__ROWS__</tbody>
      </table>
      <p class="note">A station-day is one weather station on one local date. The issued November sample is part of the historical sample. The fresh check is separate. Each column and sample starts with its own __WALLET__ wallet.</p>
    </div>
    <div class="section">
      <h3>What happened in the fresh check</h3>
      <p>The simulated wallet finished with <strong class="ending">__ENDING_0__</strong> at original entry and <strong class="ending">__ENDING_15__</strong> at 15 minutes. Two Shenzhen bets against low-probability temperature ranges drove most of the loss. The model gave those ranges __CHANCES__ chances of winning. Both won.</p>
    </div>
    <div class="section">
      <h3>The reference strategy</h3>
      <p>The portfolio covered __STATIONS__ weather stations. Each station used either Top 1 with a __TOP_ONE_CAP__ price cap or Top 2 with a __TOP_TWO_CAP__ combined cap. __OVERLAY__ stations could also take one NO position when the model gave that range less than a __NO_THRESHOLD__ chance of winning.</p>
      <p>The replay targeted __YES__ times the starting share count on YES and __NO__ times on NO. Original entry starts when the 8 a.m. forecast becomes available. The delayed window starts at 8:15 a.m. station-local time or when the forecast arrives, whichever is later.</p>
    </div>
    <p class="page-number">1 / 2</p>
  </section>
  <section class="page" aria-labelledby="tested">
    <header class="brand"><strong>Arison Weather</strong><span>Backtest summary</span></header>
    <h2 id="tested">What we tested and learned</h2>
    <div class="section">
      <h3>Why these settings</h3>
      <p>The first pass screened __SCREEN__ settings with small orders. Top 2 at 80¢ and NO below 10% earned the most in their groups at both entry times. For Top 1, 50¢ earned more in that screen and 60¢ traded more often. The corrected large-order replay tested nearby settings one at a time on the same station-days.</p>
      <dl class="definitions">
        <div><dt>Top 1</dt><dd>Buy YES on the forecast's most likely temperature range.</dd></div>
        <div><dt>Top 2</dt><dd>Buy YES on the two highest-ranked ranges, subject to one combined price cap.</dd></div>
        <div><dt>Best-edge NO</dt><dd>Buy against one range outside the top two when the forecast suggests a positive return at the quoted price after fees.</dd></div>
      </dl>
    </div>
    <div class="section">
      <h3>What changed when we varied the settings</h3>
      <ul class="findings">
        <li><strong>Top 1 at 60¢</strong> earned more dollars than 50¢ at both entry times.</li>
        <li><strong>Top 2 at 90¢</strong> improved original-entry profit in the full historical sample. It earned less after the 15-minute delay and at both times in the issued November sample.</li>
        <li><strong>Wider NO thresholds</strong> earned more in the full historical sample. The 10% threshold led at both entry times in issued November using the fee schedule in effect at arrival.</li>
      </ul>
    </div>
    <div class="section">
      <h3>What the evidence can support</h3>
      <p>The corrected replay matches orders against the exchange book at arrival, applies venue order rounding and minimum size, and uses official outcomes. We spot-checked actual fees from recorded trades. For the two full-sample station-days that crossed a fee change, we used the archived fee.</p>
      <p>From January through July, no station-days met the study requirements for both verified order books and compatible settlement rules. __RECONSTRUCTED__ historical station-days used forecasts rebuilt from archived data. The fresh check covered __FRESH_STATIONS__ stations over four days.</p>
    </div>
    <div class="section takeaway">
      <h3>Sizing takeaway</h3>
      <p>Hold off on scaling to __YES__× YES and __NO__× NO. The fresh check shows how quickly these sizes can use up the wallet. Four days is too short to estimate a monthly return.</p>
    </div>
    <p class="page-number">2 / 2</p>
  </section>
</main>
</body>
</html>
"""


def read(directory, filename):
    return json.loads((directory / filename).read_bytes())


def money(value, *, signed=False):
    value = Decimal(value)
    prefix = "-" if value < 0 else "+" if value > 0 and signed else ""
    return f"{prefix}${abs(value):,.2f}"


def row(title, count, arms, *, fresh=False):
    amounts = [Decimal(arm["closed_pnl"]) for arm in arms]
    assert all(arm["unresolved"] == 0 for arm in arms)
    style = ' class="loss"' if fresh else ""
    cells = "".join(
        f'<td class="{"" if value < 0 else "profit"}">{money(value, signed=True)}</td>'
        for value in amounts
    )
    return (
        f'<tr{style}><th scope="row">{title}'
        f'<span class="row-note">{count:,} station-days</span></th>{cells}</tr>'
    )


def build(directory):
    historical = read(directory, "capacity-parameters-corrected.json")
    issued = read(directory, "capacity-parameters-corrected-november-exact.json")
    fresh = read(directory, "capacity-holdout-results.json")
    shenzhen = read(directory, "capacity-holdout-shenzhen.json")
    first_pass = read(directory, "capacity-parameters.json")
    assert historical["status"] == issued["status"] == fresh["status"] == "complete"
    assert issued["dated_fee_cutover"] == "per_arrival"

    history_data = historical["cohorts"]["all_months"]
    issued_data = issued["cohorts"]["all_months"]
    first_month = date.fromisoformat(f"{next(iter(history_data['by_month']))}-01")
    last = date.fromisoformat(historical["end"])
    start_fresh, end_fresh = date.fromisoformat(fresh["start"]), date.fromisoformat(fresh["end"])
    wallet = Decimal(historical["cases"]["dated_wallet"]["cash"])
    assert wallet == Decimal(issued["cases"]["dated_wallet"]["cash"])
    assert history_data["forecast_evidence"]["issued"] == issued_data["station_days"]
    assert issued_data["forecast_evidence"] == {"issued": issued_data["station_days"]}
    assert (end_fresh - start_fresh).days == 3 and start_fresh > last
    assert all(fresh["windows"][delay]["reference_wallet"]["peak_funding"] for delay in DELAYS)

    history_arms = [history_data["windows"][d]["cases"]["dated_wallet"]["arms"] for d in DELAYS]
    issued_arms = [issued_data["windows"][d]["cases"]["dated_wallet"]["arms"] for d in DELAYS]
    fresh_arms = [fresh["windows"][d]["reference_wallet"] for d in DELAYS]
    for arms in (*history_arms, *issued_arms):
        assert Decimal(arms["reference"]["closed_pnl"]) > Decimal(arms["yes1-50"]["closed_pnl"])
    for arms in issued_arms:
        assert max(arms, key=lambda key: Decimal(arms[key]["closed_pnl"])) == "reference"
    assert Decimal(history_arms[0]["yes2-90"]["closed_pnl"]) > Decimal(
        history_arms[0]["reference"]["closed_pnl"]
    )
    assert Decimal(history_arms[1]["yes2-90"]["closed_pnl"]) < Decimal(
        history_arms[1]["reference"]["closed_pnl"]
    )
    assert all(
        Decimal(arms[variant]["closed_pnl"]) > Decimal(arms["reference"]["closed_pnl"])
        for arms in history_arms
        for variant in ("no-edge-15", "no-edge-20")
    )
    loss_days = sorted(shenzhen["0"].values(), key=lambda entry: Decimal(entry["pnl"]))[:2]
    assert all(Decimal(entry["pnl"]) < 0 for entry in loss_days)
    chances = " and ".join(
        f"{Decimal(entry['forecast_yes_probability']):.1%}" for entry in loss_days
    )
    assert all(Decimal(arm["closed_pnl"]) < 0 for arm in fresh_arms)
    assert first_month.month == 8 and last.month == start_fresh.month == end_fresh.month == 11

    reference = historical["arms"]["reference"]
    rows = [
        row(
            f"Historical · {first_month:%b} to {last:%b %d}",
            history_data["station_days"],
            [arms["reference"] for arms in history_arms],
        ),
        row(
            f"Issued forecasts · Nov 1 to {last.day}",
            issued_data["station_days"],
            [arms["reference"] for arms in issued_arms],
        ),
        row(
            f"Fresh check · Nov {start_fresh.day} to {end_fresh.day}",
            fresh["station_days"],
            fresh_arms,
            fresh=True,
        ),
    ]
    fields = {
        "ROWS": "".join(rows),
        "WALLET": f"${wallet:,.0f}",
        "ENDING_0": money(wallet + Decimal(fresh_arms[0]["closed_pnl"])),
        "ENDING_15": money(wallet + Decimal(fresh_arms[1]["closed_pnl"])),
        "CHANCES": chances,
        "STATIONS": str(len(history_data["by_station"])),
        "FRESH_STATIONS": str(len({s for s, _ in fresh["station_day_ids"]})),
        "RECONSTRUCTED": str(history_data["forecast_evidence"]["reconstructed"]),
        "SCREEN": str(len(first_pass["original_screen"]["metrics"]["0"])),
        "YES": str(reference["yes"]),
        "NO": str(reference["no"]),
        "TOP_ONE_CAP": "60¢",
        "TOP_TWO_CAP": "80¢",
        "NO_THRESHOLD": "10%",
        "OVERLAY": "Four",
    }
    html = PAGE
    for key, value in fields.items():
        html = html.replace(f"__{key}__", value)
    return html


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, default=OUT)
    parser.add_argument("--output", type=Path, default=OUT / "collaborator")
    args = parser.parse_args()
    html = build(args.inputs)
    args.output.mkdir(parents=True, exist_ok=True)
    output = args.output / NAME
    output.write_text(html, encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
