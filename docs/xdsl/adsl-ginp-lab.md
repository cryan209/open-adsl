[xDSL wiki](README.md) · [ADSL G.INP negotiation](adsl-ginp.md) · [Return-channel coding](ginp.md) · [ATM](transport.md)

# Recover an AAL5 packet with one ADSL2+ retransmission

This experiment takes a 1,500-byte packet, places its 32 ATM cells into three **data transfer units (DTUs)**, damages the middle unit and tries to recover the packet. The second question is whether a modem could keep that unit long enough to resend it. For the example below, the answer depends on **one bit in C-MSG1**.

Run both Python blocks from the repository root. They use existing Open ADSL components and the framing rules in [G.998.4 (11/2018)](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) §§7–9 and Annexes A/B. This is a byte-level experiment and a separate timing calculation, not a complete G.INP link or a waveform trial.

## Build one repeatable unit

Choose **type 1** framing, with no extra DTU CRC. This doesn't remove the AAL5 CRC or Reed–Solomon parity. The DTU consists of:

```text
1 byte SID + 1 byte timestamp + 3 bytes padding + 15 × 53-byte ATM cells = 800 bytes
4 RS words × (200 data + 8 parity)                                    = 832 bytes on path 1
```

The scramblers are easy to get wrong. Section 7.1 **disables the ATM payload scrambler**. Section 9.1 **resets the path-1 scrambler to zero at the start of every DTU**. Its feedback taps reach back 18 and 23 bits, so the first two bytes pass through unchanged. The receiver can read the SID and timestamp after RS decoding, before descrambling. Losing the preceding DTU doesn't leave the next one's descrambler in an unknown state.

The snippet therefore takes the output of [aal5.segment](../../aal5.py) directly, rather than using the ordinary [ATM cell source](../../atm.py), which scrambles the payload. It assumes known DTU and cell boundaries. Each repeat uses the **same** SID, timestamp and contents. At two data symbols per DTU, the short test sequence fits before the first sync symbol.

```python
import aal5, atm, rs
from gdmt_data import Scrambler

packet = bytes(i % 251 for i in range(1500))
cells = [h + b for h, b in aal5.segment(packet, 35)]
assert len(cells) == 32
idle = atm.IDLE_HEADER + bytes([atm.hec(atm.IDLE_HEADER)]) + bytes([atm.IDLE_PAYLOAD])*48
cells += [idle] * (45 - len(cells))

def encode(sid):
    header = bytes([sid, 2*sid])
    body = b''.join(cells[15*sid:15*sid+15])
    data = Scrambler()(header + bytes(3) + body)
    assert len(data) == 800 and data[:2] == header
    wire = bytearray()
    for i in range(0, 800, 200):
        block = data[i:i+200]
        wire.extend(block + rs.encode(block, 8))
    return bytes(wire)

def decode(wire):
    blocks = [rs.decode(wire[i:i+208], 8) for i in range(0, 832, 208)]
    plain = Scrambler(descramble=True)(b''.join(b for b, n in blocks))
    return plain[0], plain[5:], sum(n for b, n in blocks)

sent = [encode(i) for i in range(3)]

def trial(damaged_bytes, retry):
    received = {}
    fixes = repeats = 0
    for slot, wire in enumerate(sent):
        bad = bytearray(wire)
        if slot == 1:
            for j in range(damaged_bytes):
                bad[40+j] ^= 0xFF  # all in the first RS word
        try:
            sid, data, fixed = decode(bad)
        except rs.DecodeFailure:
            continue
        received[sid] = data
        fixes += fixed
    if retry and 1 not in received:
        sid, data, fixed = decode(sent[1])  # model one successful repeat
        received[sid] = data
        repeats += 1
    rx = aal5.Reassembler(35)
    delivered = []
    for sid in sorted(received):  # no sequence wrap in this short example
        for j in range(0, 795, 53):
            result = rx.push(received[sid][j:j+53])
            if result is not None:
                delivered.append(result)
    return fixes, repeats, rx.errors, delivered == [packet]

for case in [(0, False), (4, False), (5, False), (5, True)]:
    print(case, trial(*case))
```

| Changed bytes in one word | RS bytes repaired | Repeats | AAL5 errors | Original packet recovered? |
| ---: | ---: | ---: | ---: | --- |
| 0 | 0 | 0 | 0 | Yes |
| 4 | 4 | 0 | 0 | Yes |
| 5 | 0 | 0 | 1 | No |
| 5 | 0 | 1 | 0 | Yes |

Eight parity bytes guarantee correction of four unknown byte errors **per codeword**, not per DTU. This particular five-byte pattern triggers a decoder failure. Beyond the correction radius, detection isn't guaranteed for every pattern. The failed run omits the missing cells to show what the AAL5 check sees; it doesn't prescribe how hardware should handle an expired DTU.

The receiver holds the later unit and restores order before passing cells to AAL5. The repeat restores 15 cells, not the entire packet. The example assumes perfect knowledge of the missing SID and a clean retry; it doesn't simulate the [Golay-coded feedback](ginp.md), intervening traffic, retry scheduler or actual timers.

For a retry that actually occupies a transmission slot, [run the sampled ADSL2+ experiment](adsl-ginp-waveform.md). It also tests what happens when a second impulse damages the repeat.

## Would the modem have room to resend it?

Use the same `Q = 4` RS words and `H = 200` payload bytes per word. With `R₁ = 8`, `N_FEC,1 = 208`. For a path carrying `L₁ = 3,328` bits per data symbol:

```text
S₁ = 8 × 208 / 3,328 = 0.5 data symbols per codeword
Q × S₁ = 2 data symbols per DTU
4,000 / 2 = 2,000 DTUs/s
2,000 × 795 × 8 = 12.720 Mbit/s of ATM cells before retries
```

That's not IP goodput. It includes the ATM headers and counts idle cells if the source runs dry. The path consumes 13.312 Mbit/s before adding the separate overhead path.

Now assume the [example MSG1 fields](adsl-ginp.md) give transmitter and receiver half-roundtrips of 9 and 10 DMT symbols, respectively, with zero extra DTU components. These are modem processing bounds, not a measurement of copper propagation. Section 8.5 includes an extra symbol for possible sync misalignment:

```text
Qtx,min = ceil((9 + 10 + 1) / 2) + 0 + 0 + 1 = 11 DTUs
memory  = 11 × 800 = 8,800 octets
```

Queue accounting uses **800**, not 832: §§A.1.1 and B.1.1 bound `Qtx × Q × H`, excluding the RS parity. ADSL2 and baseline ADSL2+ have room for only ten such DTUs. An ADSL2+ exchange advertising 12,000 octets has room for 15. The receiver must provide at least the corresponding transmit queue memory. The DTU itself must not exceed 1,024 octets.

## Can lowering the rate make the queue fit?

Keep the same DTU and processing assumptions. For the additional constraint at 100 and 120 Hz see the [continuous REIN experiment](adsl-ginp-rein.md). For an isolated burst only, use `INP_min = 16` symbols, `delay_max = 8 ms`, no REIN and one reference retry. Section 9.5.1 subtracts the possible sync positions from the time budget. At this delay there are **31** usable positions in the conservative bound, not 32.

```python
from fractions import Fraction as F
from math import ceil, floor

fdmt = F(69, 17)  # all symbols/ms, including sync
fsync = F(1, 17)  # sync symbols/ms
available = floor(8 * fdmt) - ceil(8 * fsync)
assert available == 31
for L in (3328, 2560):
    span = F(4 * 208 * 8, L)
    roundtrip = ceil(20 / span) + 1
    protection = ceil(16 / span) + 1
    for memory in (8001, 12000):
        low = max(roundtrip, protection)
        high = min(63, memory // 800, floor(available / span))
        print(L, memory, list(range(low, high + 1)))
```

| Path bits/symbol | DTU span | 8,001-byte queue: possible `Qtx` | 12,000-byte queue: possible `Qtx` |
| ---: | ---: | --- | --- |
| 3,328 | 2 | None | 11–15 |
| 2,560 | 2.6 | 9–10 | 9–11 |

At the lower rate, each stored DTU covers more time. Nine units now cover the roundtrip bound and need only 7,200 bytes. The larger queue cannot use all 15 slots as a retry interval here: `12 × 2.6 = 31.2` already exceeds the conservative delay budget. So either **memory or delay** can bind, even with the same packet and noise target.

These ranges satisfy the illustrated memory, roundtrip and single-burst timing constraints for one retry. They don't certify a complete initialization: the measured tone budget, both latency paths, negotiated capabilities and rate policy still have to work. Repetitive noise and mixed environments add further constraints. A real transmitter can schedule retries differently from the reference machine (§8.6.4).
