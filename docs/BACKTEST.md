# Backtest methodology and results

The release covers January 1 through November 24, 2026, by station-local market date. It simulates 15-minute delayed entries, generally 08:15 through 09:12 local time, with a shorter window when the forecast arrived late. Positions hold to official settlement. Results are net of modeled fees.

## Which results to compare

| Sample | Station-days | Forecast inputs and settlement evidence |
|---|---:|---|
| Picked 11, full history | 2,160 | 1,986 reconstructed and 174 issued forecasts. 1,360 days used after-settlement matching. |
| Original picked 11, pre-entry settlement rules | 800 | Separate $1,000 wallet replay on Aug 23–Nov 24, with only rules verifiable before entry. |
| Original picked 11, model in production | 173 | Nov 1–24 with originally issued forecasts and simulated trades. These dates overlap the other samples and informed rule selection. |
| All 29, same coverage across settings | 3,679 | 3,210 reconstructed and 469 issued forecasts. 2,229 days used settlement rules verifiable before entry. |

One station-day is one station on one market date. A verified station-day passed the archive, forecast, market, and settlement checks. It can have zero fills. The all-29 screen and picked 11 require different sets of order books. Each all-29 variant trades independently. The current picked portfolio replays the assigned YES and NO rules together. Both views replay orders without a cash limit and still enforce executable liquidity, price caps and fees.

### Picked portfolio rules

| Strategy | Stations |
|---|---|
| Top 2 YES · 80¢ combined | Beijing, Dallas, Houston, Shenzhen, Tokyo |
| Top 1 YES · 60¢ | Austin, Amsterdam, Kuala Lumpur, London City, Los Angeles, Seoul–Incheon |
| Best-edge NO · below 10% | Austin, Los Angeles, Shenzhen, Tokyo |

The original nine YES assignments came from the documented live lineup. Historical results informed the additions of Austin, Amsterdam, and the four NO overlays, as well as the later decision to switch Kuala Lumpur from Top 2 to Top 1. The two separate historical checks and the frozen December plan use Top 2 in Kuala Lumpur and a $1,000 starting wallet. The all-29 screen includes both NO selection methods and multiple caps and thresholds. See [the reproduction guide](REPRODUCE.md#strategy-matrix) for all 13 settings.

### Picked portfolio headline

The full-history run at 30× YES and 120× NO earned **+$27,212.25** on **$195,478.64** of cumulative fee-inclusive spend (**13.92%**). Kuala Lumpur contributed **+$2,361.03**. Fill totals and P&L matched the archived replay at the other ten stations. The original roster’s clean-settlement replay earned **+$11,804.38** on 800 verified days. Return on spend divides profit by turnover, which includes money reused across positions.

## How results are calculated

- **Net P&L** is settlement proceeds less entry cost and fees. The all-29 and picked replays use the same modeled latency and dated fee assumptions.
- **Return on spend** is net P&L divided by cumulative entry spend including fees. Drawdown is the peak-to-trough decline in simulated realized equity. For a replay without a cash limit, the strategy drawdown percentage uses the peak cost of open positions as the starting reference equity.
- **Profit factor and EV** in Strategies combine fills by station-day. EV is historical net P&L per traded station-day. The annualized Sharpe uses daily P&L, including verified dates with no fills.
- **Date filters** slice the completed replay and preserve its fills. Strategy drawdown in a selected date range starts from its reference equity.
- **Peak open cost** is the highest fee-inclusive spend tied up in unsettled positions. **Peak cash needed for fills after reinvestment** offsets open cost by realized P&L. It counts filled orders and assumes proceeds become available at modeled settlement.
- **Monte Carlo** resamples historical seven-day blocks. It retains cross-station outcomes within each day and reuses the historical fills.

## Evidence limits

Historical reconstruction and after-settlement matching can affect the results. The extra historical dates passed checks using weather or winning brackets known after entry. The selection evidence section shows the separate replay restricted to settlement rules verifiable before entry. Use the [forward validation plan](../config/15m-roster-forward-validation-2026-12.json) for the fixed-roster comparison on new dates.

The main report uses archived forecasts. A separate five-station comparison used frozen models trained on pre-2026 data and ended October 7. That comparison did not provide the forecasts for the release. Both the full-history and model-in-production results use simulated executions, so live fills and wallet performance require their own evidence.
