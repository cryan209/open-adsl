[xDSL wiki](README.md) · [Impulse monitor](impulse-monitor.md) · [Line statistics](line-stats.md) · [VDSL2 low power](vdsl-low-power.md)

# G.INP: what if the request to resend gets damaged too?

A burst of noise can corrupt downstream data **and** the upstream message asking for another copy. G.INP gives that feedback its own protected return channel. At 4,000 data frames/s it spends **96 kbit/s** sending 12 bits of status and 12 bits of protection per frame. A repeat request doesn't have to wait for a TCP timeout or even involve an IP packet.

The source here is [ITU-T G.998.4 (11/2018)](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en). It isn't exclusive to VDSL2: Annex A covers ADSL2, B covers ADSL2+ and C covers VDSL2. This is a standards walkthrough with a small coding experiment, not a retransmitting modem implementation.

For ADSL specifically, see [how the exchange selects RETX and what the modem driver reports](adsl-ginp.md), then [recover a damaged ATM packet](adsl-ginp-lab.md).

## Three different numbers identify what's happening

The unit sent again is a **data transfer unit (DTU)**, not necessarily a DMT symbol or Ethernet frame. It contains whole 53-byte ATM cells or 65-byte PTM codewords, plus identifiers and possibly CRC and padding. It occupies an integer number of Reed–Solomon codewords. A DTU can therefore cut across the boundaries of [the user's packets](transport.md).

| Field | What advances it | Wrap rule |
| --- | --- | --- |
| Sequence identifier (SID) | Each **new** DTU; a repeat retains the original SID | `FF → 00` |
| Time stamp (TS) | DMT symbol clock, **including sync symbols**; marks the planned first-bit time assuming no intervening retries | `FE → 00`; `FF` reserved |
| Absolute DTU count, low bits | Every received transmission, including repeats and errored copies | Five bits, `31 → 0` |

For example, if the first four arrivals carry SIDs `0, 1, 2, 1`, the fourth can be a repeat of the second. Its absolute count is **3**, not 1. The timestamp lets the equipment discard data it can no longer deliver within the retransmission delay budget. `delay_max` limits the added retransmission delay, not end-to-end ping time (§§8.1.5–8.3).

## Inside a return message

The **retransmission return channel (RRC)** is different from VDSL2's [robust overhead channel (ROC)](link-events.md#how-does-the-request-get-through-a-noisy-link). Figure 8-5 defines this word, sent **least significant bit first**:

| Bits | Meaning |
| --- | --- |
| 0–4 | Low five bits of the last absolute DTU count |
| 5 | `Nack[0]`: 1 if the newest DTU isn't acknowledged |
| 6 | `Nack[1]`: same for the preceding DTU |
| 7–11 | `ConsecutiveGoodDTUs`, a compact report of earlier successes |
| 12 | Overall even parity |
| 13–23 | Eleven check bits in a specified permutation |

When the penultimate DTU is acknowledged, the run count describes earlier acknowledged units, capped at 31. When it isn't, the counting origin moves back by the configured look-back distance `lb` (§8.4, Figure 8-6). It isn't a bitmap of the last 31 transmissions.

The peculiar startup rule in §8.4.1 makes the very first message predictable: **pretend 33 good DTUs arrived before showtime**. If the first real DTU arrives correctly and is reported as the newest, its absolute count is zero, both NACK bits are clear and the run field is 31. The 12-bit payload is `31 << 7 = 0xF80`.

## Experiment: damage the first acknowledgement

Section 8.4.2 specifies a modified extended Golay code. Two details are easy to miss: bit 0 is the **highest** coefficient of the message polynomial, and the remainder doesn't go into consecutive bit positions in polynomial order. This standalone Python example generates every word and compares the received bits with all candidates. Hex numbers are packed integers, not a display of transmission order.

```python
from collections import Counter

def rrc(m):
    # G(D) = D^11 + D^9 + D^7 + D^6 + D^5 + D + 1
    reg = int(f'{m:012b}'[::-1], 2) << 11
    for i in range(22, 10, -1):
        if (reg >> i) & 1:
            reg ^= 0xAE3 << (i - 11)
    w = m
    # Destinations of the coefficients of D^0 through D^10.
    for j, dst in enumerate((16, 15, 20, 13, 23, 19, 14, 21, 22, 18, 17)):
        w |= ((reg >> j) & 1) << dst
    return w | ((bin(w).count('1') % 2) << 12)

words = [rrc(i) for i in range(4096)]
assert words[0xF80] == 0x482F80
assert Counter(bin(w).count('1') for w in words) == {
    0: 1, 8: 759, 12: 2576, 16: 759, 24: 1}
for mask in (0x7, 0xF):
    rx = words[0xF80] ^ mask
    distances = [bin(rx ^ w).count('1') for w in words]
    best = min(distances)
    print(best, [f'{i:03X}' for i, d in enumerate(distances) if d == best])
```

| Flipped positions | Nearest distance | Equally close 12-bit messages |
| --- | ---: | --- |
| 0, 1, 2 | 3 | `F80` |
| 0, 1, 2, 3 | 4 | `5CF`, `B1F`, `E8F`, `F80`, `F8F`, `FAF` |

Because the code is linear, the lowest nonzero word weight is also the minimum distance between words: **eight bits**. Any three flipped bits are uniquely correctable. Four flips in this example leave six equally close candidates. A decoder using only hard bits cannot reliably choose one by distance. This search includes all mathematical payloads, even those that might be inconsistent with the modem's recent history. The weight check verifies the distance property, not interoperability or the on-wire permutation by itself.

Is that six-way tie special to these four positions? Compute the **syndrome** of each possible error mask: XOR it with the codeword predicted by its low 12 bits. For this linear, systematic code the transmitted message cancels out. Two masks with the same syndrome are indistinguishable without additional information.

```python
from itertools import combinations

seen = set()
for k in range(5):
    masks = (sum(1 << i for i in bits) for bits in combinations(range(24), k))
    counts = Counter(m ^ rrc(m & 4095) for m in masks)
    assert seen.isdisjoint(counts)
    seen.update(counts)
    print(k, len(counts), set(counts.values()))
assert len(seen) == 4096
```

The zero-, one-, two- and three-error cases use `1 + 24 + 276 + 2,024 = 2,325` distinct syndromes. All **10,626** four-bit masks share the remaining **1,771** syndromes, exactly **six masks per syndrome**. So the tie isn't a peculiarity of the startup message or adjacent errors. It occurs for every choice of four flipped positions in this hard-bit experiment.

The [sampled return-channel experiment](adsl-rrc-lab.md) goes beyond four errors. It shows a seven-bit disturbance turning a NACK into an ACK with the correct count, then tests whether checking the previous report can detect the mistake.

## Why the retransmission counters don't add up

Suppose a DTU fails, its first repeat fails and its second repeat works before the deadline. For this incident alone, §12 gives:

- `rtx-tx`: **+2** at the transmitter, one per repeated transmission.
- `rtx-c`: **+1** at the receiver, one recovered DTU.
- `rtx-uc`: **+0** at the receiver, because the unit was recovered in time.

So `rtx-tx − rtx-c` does **not** measure lost DTUs. Compare corresponding ends of the same direction across the same interval. These are wrapping 32-bit counters. Power-on resets them; reads and link-state transitions do not.

There's also an accelerated laboratory test that deliberately suppresses retries (§10.4). With stationary noise only, it measures single-transmission failures instead of waiting to observe rare failures after recovery. The minimum mean time between error events in §10.3 is 14,400 seconds, or four hours, derived from an HDTV quality target. It isn't an uptime guarantee.

## Which rate does the modem report?

Section 11.2 distinguishes three quantities. **NDR** is the net data rate. **ETR** is expected throughput after budgeting for repeat overhead, and is mapped to the management parameter *Actual Data Rate*. **EFTR** is the receiver's measured error-free throughput over each complete, non-overlapping second of showtime. None is an application speed test.

For an illustrative NDR of 80 Mbit/s and expected loss fraction of 0.05, the uncapped ETR is `80 × 0.95 = 76 Mbit/s`. Assume the configured maximum doesn't lower it. A `leftr_thresh` setting of zero doesn't disable the low-throughput alarm: it selects `0.998 × ETR`, here **75.848 Mbit/s**. For a nonzero setting `t`, the threshold is `max(t × NDR, ETR/2)` (§11.3.3). So even setting `t = 0.1` would give 38 Mbit/s here, not eight.

The budget distinguishes isolated **SHINE** events from repetitive **REIN** interference. The two REIN settings are 100 and 120 Hz, assuming two events per mains cycle. The [continuous retry experiment](adsl-ginp-rein.md) shows why the same 15-slot separation can work at 100 Hz and repeatedly collide at 120 Hz. Compare the [ADSL2 impulse monitor](impulse-monitor.md), whose default timing bins can't distinguish those periods. Another exception is [VDSL2's L2.2 keep-alive mode](vdsl-low-power.md): retransmission stops and EFTR isn't defined there.
