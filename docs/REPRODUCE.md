# Reproducing the backtest

Research replay for Polymarket daily maximum-temperature markets. The default study covers January 1–November 24, 2026 across 29 stations, including Taipei. The coverage report accounts for all 9,512 candidate station-days. Results are exploratory because parts of this period informed previous studies.

See the [Telonex pilot](PILOT.md) for the Shenzhen regression and January data checks.

## What a clean clone can run

The unit tests, CLI help, and synthetic fixtures run with the locked dependencies. The [release HTML](https://github.com/FarisFadilArifin/arison-weather-backtest/releases/tag/backtest-2026-11-24) opens offline with its embedded derived results. To reproduce those numbers from scratch, obtain the archived forecast exports, market and settlement snapshots, receipt-verified order books, and the reviewed rule maps through your own authorized access and the project owner. Keep those inputs outside Git.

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

Add `--entry-only --sliced-entry` to a `study` command to compare each strategy's settlement baseline against adding up to 5× in the same windows. Repeat `--variant` to select Top 1, Top 2, or NO strategies. A sliced study defaults to Top 2 at 80¢. Add-ons begin after all of the original 1× legs fill. Each add-on must clear the venue's captured share minimum and a modeled $1 notional minimum, stay within the leg's original fee-inclusive average cost, and use prices no higher than that leg's original worst fill. An add-on normally holds at most one baseline clip and can reach two clips to meet the minimum. The replay accounts for consumed depth on each price level, checks the entire clip at modeled arrival, and carries the shares it filled into settlement. It uses full-depth books and models immediate fills only. The `sliced_entry` result reports target fill, partial scaling, and P&L from the add-ons. Use `--ledger` to inspect the initial fills and each add-on.

## Adaptive capacity study

Run `scripts/run-capacity.py` in the backtest environment after staging the expanded-history rule maps in `out/` and the same archived data used by that study. The command accepts alternate roots through `--data-root`, `--recovery`, and `--original-rules`. The default study replays the 11-station roster from January 1 to November 24, 2026, excluding August and September. Each scenario has one shared cash balance across YES and NO. Each window is saved when its replay completes.

The adaptive cases lock an executable virtual 1× quote and allow 1¢ of fee-inclusive slippage per share. They respect the original YES caps and positive expected return for NO, consume the qualifying book up to the share target, and retry when fresh liquidity becomes available. A smaller clip may use available cash when the full clip would exceed the wallet. Top 2 tracks the filled fraction of each leg's own share target. The replay attempts to recover the lagging leg and includes all residual shares in official settlement P&L.

```powershell
uv run python scripts/run-capacity.py
uv run python scripts/build-capacity-report.py
```

Run `uv run python scripts/run-capacity.py --parameter-study --match-baseline out/capacity-parameters.json` for the six-configuration comparison at 30× YES and 120× NO. The reference settings are Top 2 at 80¢ combined, Top 1 at 60¢, and Best-edge NO below 10%. Each alternative changes one of those settings. The matched cohort requires the union of eligible tokens in both entry windows and uses rules verifiable before entry. The study includes every covered month, including August and September. It preserves the original study and saves the corrected replay to `out/capacity-parameters-corrected.json`.

Adaptive order decisions use archive receipt times. FOK matching uses a separate exchange-time full-depth stream. The replay enforces the collateral precision, signed share minimum, and limit for each market buy. The parameter study runs three cases using the same books. One uses captured fees, one uses the earlier published 5% coefficient for conflicting pre-change 1% weather metadata, and one adds a shared starting wallet of $1,000 to the dated-fee scenario. Use `--wallet` to change this amount. Peak funding uses the archived settlement timestamps as the assumed cash release times.

Use `--start 2026-11-01 --match-baseline out/capacity-audit-november.json --output out/capacity-parameters-corrected-november-exact.json` for a fresh wallet replay on the November issued forecasts. The original and corrected tables use matching coverage counts by month and station. The corrected replay also records a fingerprint of its station-day pairs. Use `scripts/check-capacity-fees.py` to verify the separate directory of sampled historical on-chain fee captures.

## Build the 15-minute report

The current report draws from three private checkpoint directories, `out/15m-replay`, `out/15m-picked-kuala-lumpur-top1-uncapped`, and `out/15m-all-scaled`. The `15m-replay` checkpoint supplies the 1× and 5× all-29 screen and the original pre-entry-only picked replay. The other two supply the revised picked portfolio and the 30× YES / 120× NO all-29 screen. The builder also reads `out/capacity-parameters-corrected-november-exact.json` for the original roster’s November 1–24 model-in-production sample. For the archived release, use `out/15m-picked-full-history` as the picked checkpoint instead.

When refreshing the replay, pass `--data-root`, `--recovery`, and `--original-rules` to point to your private archives. The runner expects the two reviewed recovery maps `wu-history-recovery-rule-map.json` and `noaa-official-bracket-rule-map.json` under `out/`. New default runs include eligible days with reviewed settlement mappings in both scopes. Write new runs to their own output directories to preserve the release checkpoints.

Example commands for the two expanded runs on Windows:

```powershell
uv run --locked python scripts/run-15m-report.py --picked-only --kuala-lumpur-top-one --uncapped-picked --output out/15m-picked-kuala-lumpur-top1-uncapped --workers 4
uv run --locked python scripts/run-15m-report.py --scaled-screen --output out/15m-scaled-new
```

The Kuala Lumpur replay keeps the original archive coverage requirements, so the same station-days qualify for both picked configurations. With no cash limit, two-week batches can execute independently. The builder combines settlement and capital events across all batches before calculating drawdown and funding. To build the report, supply an offline [Plotly.js 3.3.0 bundle](https://cdn.plot.ly/plotly-3.3.0.min.js). Chrome prints the separate PDF brief. Pass `-Chrome` if its executable is installed elsewhere.

```powershell
./scripts/render-15m-report.ps1 -PickedReplay out/15m-picked-kuala-lumpur-top1-uncapped -ScaledReplay out/15m-all-scaled -Plotly .private/plotly-3.3.0.min.js
```

The renderer writes the interactive HTML and a one-page findings PDF under `out/collaborator/`. `-Follow` updates both files when checkpoints complete. The standalone HTML can also be built with `uv run --locked python scripts/build-15m-summary.py --help` and the same checkpoint and Plotly paths.

For the separate five-station ML08 comparison, run `scripts/export-capacity-models.py` with the private weather research checkout’s Python environment and pass its output to `run-capacity.py --models-only --models <private-export> --end 2026-10-07 --output out/capacity-model-comparison.json`. The exporter uses frozen pre-2026 evaluation artifacts. `scripts/build-capacity-report.py` renders that study to `out/arison-adaptive-capacity.html`.

## Replay evidence

- Issued forecasts use their recorded availability or receipt. Eligible reconstructed forecasts use the 08:03 local timing assumption. The default reporting cutoff is midnight UTC three calendar days after the final local market date.
- Receipt time determines event order. Venue time determines the two-second maximum age. Orders have two seconds of latency. The entry loop applies ready book updates before opening checks and rechecks fresh cached evidence at cooldown expiry. Fresh top quotes can establish bid presence. Buys use executable ask depth and sells use executable bid depth.
- The current AWC templates and recognized legacy NOAA and Weather Underground rules bind the station and target date. Other legacy rules require a reviewed mapping supplied with `--legacy`. Map each condition ID to `station`, `day`, `source`, `contract`, and `description_sha256`. For a CDF with no native target contract, the mapping uses an empty contract field. Fee terms are the terms retained in the historical venue capture.
- The report distinguishes missing evidence from observed no-bid and separates unresolved payouts from closed P&L. Realized drawdown follows the net realized change at each timestamp. Shared-cohort results run every selected delay from fresh starting cash on the same station-days, with verified window-level depth for eligible tokens and complete fee and payout evidence.
- Arison actuals skill for forecasts with native brackets uses the matching target contract. CDF forecasts use a separate fixed-bin skill metric with same-source actuals. Official venue payouts remain the trading settlement authority.
- Numerical planning and the corrected receive-order method are adapted from Arison Weather Bot revision `f5665b05b6709e9bd802b16fc01720d075f43edf`.

[Telonex Polymarket coverage](https://telonex.io/docs/exchanges/polymarket) · [Telonex terms](https://telonex.io/terms) · [Polymarket fees](https://docs.polymarket.com/trading/fees)
