[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [Link events](link-events.md)

# Before seamless rate adaptation: G.dmt could ask how much data it might lose

The original [G.992.1 (1999)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en) describes a way to change speed **without restarting the modem but with possible loss of user data**. Appendix II calls it *Dynamic Rate Adaptation* (DRA). It's an informative proposal, not a mandatory G.dmt capability. Its most unusual message asks the other end to estimate its disruption window **without committing to a change**.

## What could change during showtime?

The proposal covers both directions, including upgrades, downgrades, error correction, interleaving and redistribution between fast and interleaved paths. The network decides policy. Appendix II §§II.1–II.2 explicitly allow interruptions of tens of milliseconds. The procedure depends on a working ADSL overhead control channel (AOC); a warm restart for a failing AOC was left for further study.

| Stage | Request / reply command bytes (hex) | Purpose |
| --- | --- | --- |
| Monitor | `00` / `20` | Ask how many downstream bits would fit at a specified margin. |
| Configure | `40`–`42` / `60` | Propose and accept or reject a configuration. |
| Exchange | `80`–`9F` / `A0` | Transfer the settings needed to use it. |
| Swap | `C0` / `E0` | Ask about disruption or arrange the switch. |

All share header `DF` (Table II.1). Each message is sent five times. For a configuration request split into three 13-byte parts, that's `3 × 13 × 5 = 195` AOC bytes. The order matters: five copies of part 1, then five of part 2, then five of part 3. Negotiating while traffic flows is separate from the eventual interruption.

The **monitor** query is a what-if calculation. The central modem can ask for `Bmax` at a target margin of 0–15 dB. The reply distinguishes that target from the current noise margin and includes the assumptions about coding gain, Reed–Solomon payload and overhead, and tone count. `Bmax` is bits per DMT symbol under those assumptions, not a measured download rate. The remote may volunteer a report if conditions deteriorate, but must then wait for a monitor request before volunteering another (§II.3).

## Reading a swap request

Here are illustrative *logical message bytes*, not a capture or a complete AOC wire encoding. Compare Tables II.12–II.15:

```text
DF C0 02 00 02 03 00 00   ask for swap information; no switch scheduled
DF C0 01 2F 02 03 00 00   request a switch at superframe reference 47
DF E0 01 2F 00 00 00 05   remote acknowledges that switch
```

Byte 3 is the status, counting from one. In a request, `02` means information only; `01` requests the actual swap. Byte 4 is reserved for the information query. For the real swap it names a reference on a modulo-256 superframe counter. The final four bytes describe the sender's transmit and receive uncertainty before and after that boundary.

The reference must be of the form `4N − 1`, so its two low bits are both set. This aligns the switch with codeword boundaries for the mandatory `S` values. The request must give at least 47 superframe counts of notice. If sent at count 0, the first eligible reference is 47 (`2F` hex). **47 counts span 799 ms** at 17 ms per superframe. That's scheduling lead time, not 799 ms of lost traffic.

## Why two five-symbol windows can cost seven symbols

In the example from §II.6.1, the downstream transmitter may be wrong for two symbols before and three after the reference. The downstream receiver may fail for zero before and five after. Both intervals touch the same boundary, so take the longer interval on **each side**:

```text
                         reference
                             |
central transmitter      X X | X X X . .
remote receiver          . . | X X X X X
potentially affected     X X | X X X X X

max(2, 0) + max(3, 5) = 7 symbol positions
```

Adding the two window lengths would double-count the overlap. Taking only the longer total would miss the early transmitter errors. These seven positions aren't necessarily seven lost packets. Even synchronization symbols may be corrupted, but the proposal requires the pilot to stay up so the modems can keep track of framing.

## What ADSL2 standardized instead

[G.992.3 (04/2009)](https://www.itu.int/rec/T-REC-G.992.3/en) §10.2.1 separates three kinds of online reconfiguration (OLR):

| Mechanism | Total rate | Rates per latency path | Support |
| --- | --- | --- | --- |
| Type 1: bit swapping | Unchanged | Unchanged | Mandatory |
| Type 2: dynamic rate repartitioning (DRR) | Unchanged | Redistributed | Optional |
| Type 3: seamless rate adaptation (SRA) | Changes | At least one changes | Optional |

Those request numbers describe ordinary G.992.3. With [G.INP negotiated on ADSL2 or ADSL2+](adsl-ginp.md), G.998.4 §§A.3.4 and B.3.4 replace type 2 and 3 requests with type 5 to accommodate changes in retransmission framing.

A modem can therefore change how much traffic uses the interleaved path without changing the total line rate. Conversely, an old product labelled [rate adaptive](early-dsl.md) might only choose a rate at startup. Neither description proves support for Appendix II DRA or ADSL2 SRA. The [ADSL2/2+ file bench](adsl-files.md#change-the-rate-without-retraining) exercises type 1 and a single-path subset of type 3 over sampled signals.

This is a reading of the specifications, not a DRA implementation or evidence of deployment. See also [G.dmt's less familiar annexes](gdmt-annexes.md) and [VDSL2 emergency rate reduction](link-events.md).
