# Telonex replay pilot

The Shenzhen market for November 22, 2026 is the missing-bid regression. The corrected retained Pendulum replay recovered both losing YES legs and matched the live cost of **2.72012 pUSD** to ledger precision. The Telonex replay also found both losing brackets. Its baseline 1× fills cost **2.77044 pUSD**, about **0.05032 pUSD** more. The simulated fills occurred later than the live bid check and used different executable prices.

## Timing check on Shenzhen

This table uses the 5× share plan with official settlement. It covers one station-day.

| Delay from 08:00 local | Top-two YES, 80¢ cap | Best-edge NO, below 10% YES probability |
|---|---:|---:|
| Original window | −14.11349 | +2.97360 |
| 15 minutes | −14.67543 | +2.72552 |
| 30 minutes | −14.06220 | +2.97360 |
| 45 minutes | −14.85529 | +3.96640 |
| 60 minutes | −13.61320 | +4.21472 |

The fixed lowest-probability NO rule found no executable buy under its gate in any of the five windows. The eligible entries in the table use different contracts or prices across timings. The sample establishes that all schedule and order paths can execute with historical data. A strategy comparison needs the larger cohort.

## Early January data

The London data-only smoke test found order-book rows within the sampled hour on January 18 and 19. The sampled January 20 partition existed and contained zero rows inside that hour. Availability of a daily partition therefore needs a window-level check before it counts as execution evidence.

## Full-period coverage before replay

The study census spans **9,512 station-days** across all 29 stations. It found **564 issued forecasts**, **8,312 reconstructed forecasts**, and **636 station-days without a usable forecast** in the reviewed exports.

The rule audit admitted **2,306 station-days across all 29 stations** to the compatible market cohort. On **4,941 station-days**, the supplied forecast and the venue's historical rule lacked a reviewed source mapping. The first eligible entry window is **March 29, 2026**. January listings and Telonex books remain visible in the coverage audit. P&L on the compatible cohort depends on verified book coverage and the actual fills under each strategy.

## November 22 roster pilot

The one-day pilot checked all 29 stations. Twenty had the entry partitions available in the pilot snapshot. The three selected 5× arms had the following settlement P&L in pUSD.

| Strategy | Original window | 60-minute delay |
|---|---:|---:|
| Top-one YES, 60¢ cap | +16.57 | +10.52 |
| Top-two YES, 80¢ cap | −31.84 | −38.66 |
| Best-edge NO, below 10% YES probability | +24.29 | +17.44 |

Each cell contains the trades that arm could actually enter in that window. The roster pilot validates the multi-station path on one day. Its results need the full compatible cohort before they can support strategy selection.
