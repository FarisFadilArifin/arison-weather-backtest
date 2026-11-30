# Backtest methodology and results

The release covers January 1 through November 24, 2026, by station-local market date. It simulates 15-minute delayed entries, generally 08:15 through 09:12 local time, with a shorter window when the forecast arrived late. Positions hold to official settlement. Results are net of modeled fees.

## Which results to compare

| Sample | Station-days | Forecast inputs and settlement evidence |
|---|---:|---|
| Picked 11, full history | 2,160 | 1,986 reconstructed and 174 issued forecasts. 1,360 days used after-settlement matching. |
| Picked 11, pre-entry settlement rules | 800 | Separate $1,000 wallet replay on Aug 23–Nov 24, with only rules verifiable before entry. |
| Picked 11, model in production | 173 | Nov 1–24 with originally issued forecasts and simulated trades. These dates overlap the other samples and informed rule selection. |
| All 29, same coverage across settings | 3,679 | 3,210 reconstructed and 469 issued forecasts. 2,229 days used settlement rules verifiable before entry. |

One station-day is one station on one market date. A verified station-day passed the archive, forecast, market, and settlement checks. It can have zero fills. The all-29 screen and picked 11 require different sets of order books. Each all-29 variant trades independently with unrestricted funding. The picked portfolio shares one simulated $1,000 wallet across every assigned strategy.

### Picked portfolio rules

| Strategy | Stations |
|---|---|
| Top 2 YES · 80¢ combined | Beijing, Dallas, Houston, Kuala Lumpur, Shenzhen, Tokyo |
| Top 1 YES · 60¢ | Austin, Amsterdam, London City, Los Angeles, Seoul–Incheon |
| Best-edge NO · below 10% | Austin, Los Angeles, Shenzhen, Tokyo |

Nine YES assignments were carried over from the documented live lineup. Austin, Amsterdam, and the four NO overlays were research choices informed by historical results. The all-29 screen includes both NO selection methods and multiple YES caps and NO thresholds. See [the reproduction guide](REPRODUCE.md#strategy-matrix) for all 13 settings.

### Picked portfolio headline

The full-history run at 30× YES and 120× NO earned **+$24,887.05** on **$194,532.25** of cumulative fee-inclusive spend (**12.79%**). The clean-settlement historical replay earned **+$11,804.38** on 800 verified days. Both are historical simulations. The return divides profit by turnover, which includes money reused across positions.

## How results are calculated

- **Net P&L** is settlement proceeds less entry cost and fees. The all-29 and picked replays use the same modeled latency and dated fee assumptions.
- **Return on spend** is net P&L divided by cumulative entry spend including fees. Drawdown is the peak-to-trough decline in simulated realized equity.
- **Profit factor and EV** in Strategies combine fills by station-day. EV is historical net P&L per traded station-day. The annualized Sharpe uses daily P&L, including verified dates with no fills.
- **Date filters** slice the completed replay. They preserve the fills and wallet path from that replay. Strategy drawdown in a selected date range starts from its reference equity.
- **Monte Carlo** resamples historical seven-day blocks. It retains cross-station outcomes within each day and does not replay the wallet’s decisions within each simulated path.

## Evidence limits

Historical reconstruction and after-settlement matching can affect the results. The extra historical dates passed checks using weather or winning brackets known after entry. The selection evidence section shows the separate replay restricted to settlement rules verifiable before entry. Use the [forward validation plan](../config/15m-roster-forward-validation-2026-12.json) for the fixed-roster comparison on new dates.

The main report uses archived forecasts. A separate five-station comparison used frozen models trained on pre-2026 data and ended October 7. That comparison did not provide the forecasts for the release. Both the full-history and model-in-production results use simulated executions, so live fills and wallet performance require their own evidence.
