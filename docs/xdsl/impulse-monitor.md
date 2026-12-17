[xDSL wiki](README.md) · [Diagnostic codes](diagnostic-codes.md) · [Impulse tests](impulse-tests.md)

# ADSL2's hidden impulse histograms

A modem can deliver every packet and still detect a burst of interference. In the [ADSL2+ packet experiment](plus-impulses.md), 114 wrong bits before correction produced no lost packets in one run. **Impulse noise monitoring (INM)** asks a different question from the CRC counter: which data symbols looked severely degraded before allowing for the protection that might save them?

[G.992.3 (04/2009)](https://www.itu.int/rec/T-REC-G.992.3/en) §§8.12.6 and 9.4.1.11 describe an optional facility at the subscriber modem (ATU-R). The standard defines how to count and report events, but leaves the sensor implementation to the vendor. The bench experiment counts known bit errors, not INM events. You cannot reconstruct a particular modem's histogram from those errors alone.

## One burst or three?

Suppose the sensor flags this sequence of data symbols. `X` is severely degraded and `.` is not. Sync symbols are ignored entirely: a sync symbol between two degraded data symbols doesn't split them.

```text
position   1 2 3 4 5 6 7 8 9
sensor     X X . X . . X X X
```

The **cluster continuation** parameter `INMCC` is the longest good gap allowed inside a cluster. The test is inclusive. With `INMCC = 2`, the diagram is one cluster with length `INCL = 9`, degraded count `INCD = 6` and gap count `INCG = 2`. The two gaps contain three good symbols in total, but there are still only two gaps.

The equivalent protection estimate (`INP_eq`) depends on the chosen mode:

| Mode | Rule | Result for the diagram |
| ---: | --- | --- |
| 0 | Force `INMCC = 0`; count contiguous runs | Three events: 2, 1 and 3 |
| 1 | Count the full span, including gaps | 9 |
| 2 | Count only degraded symbols in the cluster | 6 |
| 3 | Account for gaps and erasure gain | 8 when erasure gain is 1 |
| 4 | Use the receiver's own estimate | Vendor-dependent |

Modes 1–4 here assume `INMCC = 2`. For mode 3, let `g = INP / INP_no_erasure`. If `INCG < 8g`, take the smaller of `INCL` and `ceil(INCD / (1 − INCG/(8g)))`. Here that's `min(9, ceil(6/0.75)) = 8`. Otherwise use the whole span. The recommendation qualifies the estimate for different Reed–Solomon redundancy settings; it isn't a guarantee of recovery. Mode 4 with `INMCC = 64` even allows a proprietary clustering method.

**Compare the settings before comparing two histograms.** The exact same sensor decisions above can add three events to one histogram and a single event to another.

## Can it distinguish 100 Hz from 120 Hz interference?

The second histogram measures **start-to-start** inter-arrival time (IAT) in data symbols, excluding sync symbols. At an average 4,000 data symbols/s, one cluster per 10 ms gives about 40 counts. One per 8.33 ms gives about 33 or 34. Those are plausible repetition rates for interference tied to both halves of a 50 or 60 Hz mains cycle, not proof of its source.

There's a catch. With the initial downstream defaults `INMIATO = 3` and `INMIATS = 0`, **every interval of nine or more lands in the same overflow bin**. Both patterns look identical there.

The offset `O = INMIATO` sets the first regular bin's lower edge. The width is `W = 2**INMIATS`, not the step field itself. Bin 0 covers 2 through `O−1`; bins 1–6 each cover `W` values; bin 7 starts at `O + 6W`. For example, choose `O = 32`, `INMIATS = 1`:

| Bin | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Interval | 2–31 | 32–33 | 34–35 | 36–37 | 38–39 | 40–41 | 42–43 | ≥44 |

Now the nominal 120 Hz pattern falls around bins 1–2 and 100 Hz around bin 5. The sensor must actually identify distinct clusters; a continuation setting that merges neighbouring events defeats this interpretation. Histograms also discard ordering, so they cannot prove a stable period on their own.

## What the exchange reads

G.992.3 Tables 9-4 and 9-30a–e specify a low-priority overhead message. The exchange sends `89 02` (hex) to read counters. The **107-octet** response consists of:

| Octets (one-based) | Contents |
| --- | --- |
| 1–2 | `89 82` |
| 3–70 | 17 big-endian 32-bit equivalent protection counts: exactly 1 through 16, then **more than 16** |
| 71–102 | Eight big-endian 32-bit IAT counts, bins 0–7 |
| 103–106 | `INMAME`: total data symbols examined, **not** number damaged |
| 107 | `INMDF`: one if every active setting is at its default, zero otherwise |

At 4,000 data symbols/s, 15 minutes continuously monitored would contribute 3.6 million to the measurement count. A local management display may instead show interval totals; [G.997.1](https://www.itu.int/rec/T-REC-G.997.1/en) §§7.2.1.4–5 distinguish near- and far-end performance counts.

Reading the raw counters doesn't clear them. Neither does a link-state transition. Power-up does, and so does activating changed monitor settings. If the exchange submits an unsupported setting, the remote rejects the whole set without resetting the counters. **Save the old counts before changing the histogram scale.**
