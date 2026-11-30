# Arison Weather Backtest

A historical order-book replay for Polymarket daily maximum-temperature markets. This release covers **January 1 through November 24, 2026**, with a **15-minute entry delay**.

**[Open the interactive report](https://farisfadilarifin.github.io/arison-weather-backtest/)** · [Download the original report from the release archive](https://github.com/FarisFadilArifin/arison-weather-backtest/releases/download/backtest-2026-11-24/arison-weather-backtest-15m.html)

## What the report covers

| View | Coverage | Comparison |
|---|---:|---|
| Picked 11 portfolio | 2,160 verified station-days | Assigned YES rules and NO overlays replayed together without a cash limit |
| All 29 stations | 3,679 verified station-days | 13 settings, each replayed separately with unrestricted funding |

The picked portfolio’s **30× YES / 120× NO** replay earned **$27,212.25 after fees**, or **13.92% on $195,478.64 in cumulative spend**. Kuala Lumpur uses Top 1 YES at 60¢. The historical total includes **1,360 station-days matched using settlement outcomes**. Historical results informed the portfolio selection. The report uses archived forecasts and simulated fills.

## Start here

- [AI handoff](AGENTS.md) gives the repo map, checks, and evidence boundaries.
- [Backtest methodology](docs/BACKTEST.md) explains setup, metrics, model provenance, and which results can be compared.
- [Reproduction guide](docs/REPRODUCE.md) lists the private inputs and commands for rebuilding the study.
- [Forward validation plan](config/15m-roster-forward-validation-2026-12.json) records the rules for comparing the picked 11 with the nine-station YES lineup on new dates.

## Run the tests

Install Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). The unit tests use local fixtures.

```sh
uv sync --locked
uv run --locked pytest -q
uv run --locked ruff check src tests scripts
```

The report bundle includes Plotly.js 3.3.0. [Plotly license](docs/third-party/plotly.js-LICENSE.txt)
