# Agent handoff

This repository is the historical research replay for Arison Weather’s Polymarket temperature strategies. It contains the replay engine, tests, and report generator. View the [interactive report](https://farisfadilarifin.github.io/arison-weather-backtest/) or get the offline HTML from the [release page](https://github.com/FarisFadilArifin/arison-weather-backtest/releases/tag/backtest-2026-11-24).

## Read first

1. [README.md](README.md) for the release scope and quick start.
2. [docs/BACKTEST.md](docs/BACKTEST.md) for cohort definitions, the portfolio rules, and how to interpret results.
3. [docs/REPRODUCE.md](docs/REPRODUCE.md) for the commands and private inputs needed to rerun a study.

## Code map

| Location | Purpose |
|---|---|
| `src/arison_backtest/cli.py` | CLI, campaign planning, input checks, and verified cohort construction |
| `src/arison_backtest/inputs.py` | Forecast and market parsing, station and settlement rule checks, and payouts |
| `src/arison_backtest/telonex.py` | Archive acquisition, checksum receipts, and receipt-time and exchange-time book streams |
| `src/arison_backtest/replay.py` | Chronological event loop, matching, cash and settlement accounting |
| `src/arison_backtest/capacity.py` | Picked station assignments, adaptive order sizing, and the one-shot comparison |
| `scripts/run-15m-report.py` | 15-minute runs and private per-arm checkpoints |
| `scripts/build-15m-summary.py`, `scripts/report-15m.html`, `scripts/report-15m.js` | Aggregate report builder and interactive UI |
| `tests/` | Local fixtures and regressions for inputs, market books, the replay, and execution |

## Verify changes

Run `uv sync --locked`, `uv run --locked pytest -q`, and `uv run --locked ruff check src tests scripts`. Use `node --check scripts/report-15m.js` for dashboard changes. For a report change, check the generated file offline against the saved ledger in both station scopes.

- Preserve the difference between the forecast and quote receipt clock and the exchange clock at order arrival.
- Keep fees, coverage exclusions, and simulated fills explicit when reporting results. Treat the full historical portfolio as exploratory and read the cohort notes before quoting its P&L.
- Keep keys, raw archives, source model exports, private ledgers, and acquisition manifests outside Git. Use synthetic fixtures and reviewed derived results for collaboration.
