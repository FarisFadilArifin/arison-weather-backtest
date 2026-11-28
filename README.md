# Arison Weather Backtest

Research replay for Polymarket daily maximum-temperature markets. The default study covers January 1–November 24, 2026 across 29 stations, including Taipei. The coverage report accounts for all 9,512 candidate station-days. Results are exploratory because parts of this period informed previous studies.

See the [Telonex pilot](docs/PILOT.md) for the Shenzhen regression and January data checks.

## Run a study

Install Python 3.12+ and uv. Run `uv sync --locked` and `uv run pytest`. Use the same external `--cache` directory throughout a study. Pass `--start`, `--end`, and repeat `--station` to limit a pilot.

1. Set `TELONEX_API_KEY` in the process environment or Windows user environment. Keep it outside Git.
2. Run `inventory` with one or more `--forecast` arguments. The reader accepts original ML08 records, audited research feeds, and sealed CDF exports. Pass retained Gamma captures or event-batch directories with `--gamma`, and verified payout captures with `--oracle`.
3. Run `discover --market-cache <directory>` to retrieve missing venue events. Repeat to resume. Use `oracle --market-cache <directory> --output <payouts.json>` to obtain timestamped payouts. Add these paths to subsequent commands. Optionally run `catalog --catalog-parquet <Telonex markets parquet> --output <catalog.json>` and pass the result with `--catalog` to audit listings before retrieving venue details.
4. Run `acquire` with the same inputs. Start with a small `--limit` and `--quotes` to compare depth and top-of-book evidence. Each completed Parquet has a checksum receipt and retains the requested time windows. The default disk floor is 8 GiB. Run `plan --output <entry-plan.json>` to save a private job list, then use `acquire --from-plan` and `check-acquisition --from-plan` to track verified files, provider omissions, and pending transfers.
5. Run `study --output out/study.json`. Use `--ledger .private/ledger.json` for a private fill audit or `--variant yes2-80` for a narrow regression. Use `acquire-exits --from-study out/study.json` to acquire post-entry coverage, then rerun the study. Repeat if earlier sales enable additional entries.

```powershell
uv run arison-backtest inventory --forecast C:/research/forecasts.json --gamma C:/research/gamma --oracle C:/research/payouts.json --cache C:/research/telonex --output out/coverage.json
uv run arison-backtest acquire --forecast C:/research/forecasts.json --gamma C:/research/gamma --cache C:/research/telonex --limit 12 --quotes
uv run arison-backtest study --forecast C:/research/forecasts.json --gamma C:/research/gamma --oracle C:/research/payouts.json --cache C:/research/telonex --output out/study.json
```

Publish derived aggregate findings and synthetic fixtures. The full study JSON, raw market data, forecast exports, and fill-level ledgers contain private research inputs or acquisition details.

The PowerShell campaign runner in `scripts/run-campaign.ps1` expects a data directory with `forecasts/historical-native.json`, `forecasts/sealed-cdf.json`, `forecasts/issued-roster.json`, `forecasts/issued-november.json`, `gamma/`, `catalog.json`, and `oracle-full.json`. Run it with `-DataRoot <directory>` to resume verified downloads and replay. Use `-PlanOnly` to generate the scope without acquiring data. The runner reports outstanding transfers separately from partitions the provider reported missing.

Use `--replay-workers` with `study`, or `-ReplayWorkers` with the PowerShell campaign, to evaluate timing windows in independent processes. Multi-window studies save each completed timing under `<output-name>.windows/` before writing the combined report. The campaign can use `-ResumeInventoryDirectory <prior-output-directory>` after a verified inventory to start at the replay phase. Add `-ResumeEntryStudy` when the output directory already contains a completed `entry-study.json` to start with exit coverage. Use the same forecast and market cache for the resumed campaign.

## Strategy matrix

| Family | Settings |
|---|---|
| Top-one YES | 50¢, 60¢, 70¢, uncapped |
| Top-two YES | 70¢, 80¢, 90¢ combined cap |
| NO, lowest YES probability | Strictly below 10%, 15%, or 20% |
| NO, best executable expected return after fees | Strictly below 10%, 15%, or 20% |

NO policies exclude both forecast leaders and buy at most one NO token. The lowest-probability choice is fixed from the forecast. The edge policy selects a positive expected return using executable cost and freezes the choice on submission.

The 5× arms multiply the baseline $1 share count after venue minimums, then walk depth again. FOK buys use the resulting collateral budget. The 1× settlement controls measure how scale changes fills. Package caps use the sum of the worst executable price on each leg. After one leg fills, its worst price consumes part of the remaining cap.

The exits hold to settlement, sell half at 3×, or sell half at 5× entry VWAP. Unfilled shares settle. The maker model first requires a resting order and then enough fresh bid depth strictly above its target. Each portfolio starts with $1,000. The matched-entry overlays use the settlement arm's entry fills to isolate exit P&L from changes in buying power.

Every arm runs on five schedules. The original starts at ML08 receipt and ends at 09:00 station-local. The four delayed windows open at 08:15, 08:30, 08:45, and 09:00, with a 57-minute retry window anchored to each opening. A later forecast receipt shortens the available window. Repeat `--delay` to select a subset, such as `--delay 0 --delay 60`.

## Replay evidence

- Issued forecasts use their recorded availability or receipt. Eligible reconstructed forecasts use the 08:03 local timing assumption. The default reporting cutoff is midnight UTC three calendar days after the final local market date.
- Receipt time determines event order. Venue time determines the two-second maximum age. Orders have two seconds of latency. The entry loop applies ready book updates before opening checks and rechecks fresh cached evidence at cooldown expiry. Fresh top quotes can establish bid presence. Buys use executable ask depth and sells use executable bid depth.
- The current AWC templates and recognized legacy NOAA and Weather Underground rules bind the station and target date. Other legacy rules require a reviewed mapping supplied with `--legacy`. Map each condition ID to `station`, `day`, `source`, `contract`, and `description_sha256`. For a CDF with no native target contract, the mapping uses an empty contract field. Fee terms are the terms retained in the historical venue capture.
- The report distinguishes missing evidence from observed no-bid and separates unresolved payouts from closed P&L. Realized drawdown follows the net realized change at each timestamp. Shared-cohort results run every selected delay from fresh starting cash on the same station-days, with verified window-level depth for eligible tokens and complete fee and payout evidence.
- Arison actuals skill for forecasts with native brackets uses the matching target contract. CDF forecasts use a separate fixed-bin skill metric with same-source actuals. Official venue payouts remain the trading settlement authority.
- Numerical planning and the corrected receive-order method are adapted from Arison Weather Bot revision `f5665b05b6709e9bd802b16fc01720d075f43edf`.

[Telonex Polymarket coverage](https://telonex.io/docs/exchanges/polymarket) · [Telonex terms](https://telonex.io/terms) · [Polymarket fees](https://docs.polymarket.com/trading/fees)
