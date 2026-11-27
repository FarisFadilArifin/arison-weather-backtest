# Telonex replay pilot

The Shenzhen market for November 22, 2026 is the missing-bid regression. The corrected retained Pendulum replay recovered both losing YES legs and matched the live cost of **2.72012 pUSD** to ledger precision. After the entry timing audit, the Telonex replay still found both losing brackets. Its baseline 1× fills cost **2.77028 pUSD**, about **0.05016 pUSD** more. The simulated fills occurred later than the live bid check and used different executable prices.

## Timing check on Shenzhen

This table uses the 5× share plan with official settlement. It covers one station-day.

| Delay from 08:00 local | Top-two YES, 80¢ cap | Best-edge NO, below 10% YES probability |
|---|---:|---:|
| Original window | −14.11315 | +2.97360 |
| 15 minutes | −14.12306 | +2.72552 |
| 30 minutes | −14.12306 | +2.97360 |
| 45 minutes | −14.85529 | +3.96640 |
| 60 minutes | −13.79482 | +4.21472 |

The fixed lowest-probability NO rule found no executable buy under its gate in any of the five windows. The eligible entries in the table use different contracts or prices across timings. The sample establishes that all schedule and order paths can execute with historical data. A strategy comparison needs the larger cohort.

## Early January data

The London data-only smoke test found order-book rows within the sampled hour on January 18 and 19. The sampled January 20 partition existed and contained zero rows inside that hour. Availability of a daily partition therefore needs a window-level check before it counts as execution evidence.

## Full-period coverage before replay

The study census spans **9,512 station-days** across all 29 stations. It found **564 issued forecasts**, **8,312 reconstructed forecasts**, and **636 station-days without a usable forecast** in the reviewed exports.

The original preflight admitted **2,306 station-days across all 29 stations**. The implementation audit recovered **53 additional eligible Taipei station-days** and corrected a one-degree shift in CDF bracket probabilities. The revised plan contains **14,857 token-day partitions**. Its first eligible entry window is **March 29, 2026**. January listings and Telonex books remain visible in the coverage audit. P&L on the compatible cohort depends on verified book coverage and the actual fills under each strategy.

## November 22 roster pilot

The audited one-day pilot checked all 29 stations. Each window had verified entry coverage on 25 station-days. The same **22 station-days** qualified in both windows. Each of the three 5× arms below was replayed on that common cohort with fresh starting cash. Figures show settlement P&L in pUSD.

| Strategy | Original window | 60-minute delay |
|---|---:|---:|
| Top-one YES, 60¢ cap | +16.69 | +19.30 |
| Top-two YES, 80¢ cap | +11.91 | +0.84 |
| Best-edge NO, below 10% YES probability | +37.32 | +29.92 |

Each cell contains the trades the arm could enter in that window. The roster pilot validates the multi-station path on one day. Strategy selection requires the full compatible cohort.
