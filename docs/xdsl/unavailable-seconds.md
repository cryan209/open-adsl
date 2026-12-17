[xDSL wiki](README.md) · [Line statistics](line-stats.md) · [Link events](link-events.md) · [G.INP counters](ginp.md)

# Why did my DSL error counters go backwards?

A modem reports nine severely errored seconds. A moment later it reports **zero** and ten unavailable seconds. No reboot, no counter wrap and no missing samples. The tenth second changed how the previous nine were classified.

This is a permitted way to report [G.997.1 (02/2019)](https://www.itu.int/rec/T-REC-G.997.1-201902-I/en) line performance. It doesn't mean every falling number on a router dashboard is explained by the standard. First check which interval, direction and monitored layer the number describes.

## One event, one second, or an outage?

For the receiver at the reporting end, §§7.2.1.1.1–7.2.1.1.5 distinguish:

| Counter | What can make one second qualify, before inhibition? |
| --- | --- |
| FECS-L | One or more forward error correction anomalies. A thousand corrections in one second still make one correction second. |
| ES-L | At least one CRC-8 anomaly, or a loss of signal (LOS), severely errored frame (SEF) or loss of power (LPR) defect. |
| SES-L | At least 18 CRC-8 anomaly units in the second, or one of those defects. With retransmission enabled, a severe loss of error-free throughput defect (`seftr`) also qualifies. |
| LOSS-L | At least one LOS defect. This counts seconds, not separate losses of sync. |
| UAS-L | Time classified as unavailable by the availability rules below. |

These aren't five disjoint buckets. A second with 18 qualifying CRC anomalies can count as both ES and SES. A second with only corrected errors needn't be an ES at all. Far-end reporting (§7.2.1.2) uses far-end indications including FEBE and RDI. A missing far-end report during a failure isn't proof that the distant receiver saw zero errors.

### Why 18 on the display needn't mean one SES

First, 18 events spread over a minute needn't put 18 in any one second. Second, where the DSL mode specifies a **normalized** CRC increment, the SES test uses that value. A CRC shared across multiple bearers is counted only once.

For example, [G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en) Table 9-8 gives a per-path increment of 1 for an overhead period `PER` from 15 through 20 ms and `PER/15` below 15 ms. At an illustrative 7.5 ms, each anomaly contributes 0.5: it would take 36 in the same second to reach 18 by this criterion alone. Don't apply that conversion to a counter already normalized by the modem, an AAL5 packet CRC, or the optional [G.INP DTU tail CRC](adsl-ginp-rein.md).

## The ten-second rule works in both directions

For ordinary `RIPOLICY = 0`, or when that policy parameter is unsupported or undefined, assume the near end starts available and **does not retrain**:

1. Nine consecutive SES followed by a non-SES stay nine SES. The outage threshold was never reached.
2. Ten consecutive SES make the line unavailable from the **start of the first**. Those ten seconds go into UAS, not the final SES tally.
3. While unavailable, nine consecutive non-SES followed by another SES do not restore availability.
4. Ten consecutive non-SES restore availability from the **start of that run**. Those ten seconds are excluded from UAS. They needn't be error-free: a second can have a CRC anomaly without being severe.

There are important exceptions. With `RIPOLICY = 1`, the configured `REINIT_TIME_THRESHOLD` determines the run needed for entry. Regardless of policy, when the receiver stops processing showtime symbols to prepare for reinitialization, unavailability includes any contiguous severe run leading up to it. After initialization the line becomes available immediately at the start of showtime. **Don't automatically add ten seconds to every retrain.** Also, explicitly forcing L3 freezes all the PM counters, including UAS (§7.2).

## Reproduce the counter reversal

Run this from the repository root. [performance.py](../../performance.py) implements the G.dmt monitoring case. It takes 17 ms superframes and exposes the open second provisionally as if it ended at the instant of the read. The input here is synthetic: one CRC anomaly in every superframe for roughly ten seconds, then none. No actual modem is needed.

```python
from performance import Monitor
m = Monitor()
for n in range(1, 1177):
    m.superframe(crc=int(n <= 589))
    if n in (529, 588, 1117, 1176):
        r = m.report()
        print(r['seconds'], r['ES-L'], r['SES-L'], r['UAS-L'])
```

| Read at | ES | SES | UAS | Why |
| ---: | ---: | ---: | ---: | --- |
| 8.993 s | 9 | 9 | 0 | Nine provisional severe seconds |
| 9.996 s | 0 | 0 | 10 | The tenth provisional second moves the whole run to unavailable |
| 18.989 s | 0 | 0 | 19 | Nine provisional non-severe seconds aren't enough |
| 19.992 s | 0 | 0 | 10 | All ten recovery seconds now belong to available time |

The fractional timestamps are a consequence of the simulator's read convention, not a shortened ITU timer. Section 7.2.7.13 explicitly discusses subtracting provisional counts. A device that delays publishing them may never show the reversal. See [the performance tests](../../test_performance.py).

## What to save from a real modem

- **The interval and its validity.** Section 7.2.7.9 calls for a current 15-minute register and at least 16 completed 15-minute registers for ES, SES and UAS at the management interface, plus current and previous 24-hour registers. A consumer web page may expose far less. A partial interval after restart or incomplete far-end collection can be marked invalid.
- **UAS alongside ES, SES and LOSS.** Those three line counters stop accumulating during unavailable time, retroactively. Many other PM counts are inhibited during both SES and UAS. The rules apply per monitored entity; don't assume a line event suppresses every ATM counter. Failure counts, `leftr` seconds and MINEFTR have separate treatment.
- **The counter family.** The interval registers in §§7.2.7.10–11 saturate at their maximum rather than rolling over. The [G.INP retransmission counters](ginp.md) have different lifetime and wrap rules. Don't apply unsigned wrap arithmetic indiscriminately to a negative delta.
- **Showtime and restart timestamps.** Compare readings from the same end and interval. A jump at a quarter-hour boundary may simply be a new bucket. A falling SES count accompanied by rising UAS within one bucket is a different clue.

For a provider's automated line-management decision, the above tells you how the measurements can be formed, **not** what threshold the provider uses to change a profile.
