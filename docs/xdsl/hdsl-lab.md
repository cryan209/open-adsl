[xDSL wiki](README.md) · [Early DSL and competing line codes](early-dsl.md) · [SHDSL lab](shdsl-lab.md)

# HDSL 2B1Q frame lab

[hdsl.py](../../hdsl.py) builds and checks the G.991.1 (10/1998) 2304 kbit/s core
over one, two or three pairs of 2B1Q (§§5.3–5.4, 6.2). It handles one 6 ms frame per call
and works on whole, aligned symbols. It has no analogue front end, activation or
regenerators. `DS1` handles the different 1544 kbit/s Annex A mapping below.
The [sampled CAP lab](hdsl-cap.md) uses the same binary frame body for Annex B.

```sh
python3 hdsl.py
python3 -m unittest -v test_early_dsl.HDSL test_hdsl_annexes.DS1
```

## What one run shows

The pairs share one 1728-byte core. Each carries a narrower stripe at a lower
symbol rate as pairs are added:

| Pairs | Baud | Quats per frame (plain / stuffed) | Bytes per pair |
| ---: | ---: | ---: | ---: |
| 1 | 1,160,000 | 6,959 / 6,961 | 1,728 |
| 2 | 584,000 | 3,503 / 3,505 | 864 |
| 3 | 392,000 | 2,351 / 2,353 | 576 |

The first frame has no earlier CRC to check (`prior CRC=None`). The second frame
carries the CRC-6 of the first, and it matches.

## How a frame is put together

- **Sync and stuffing.** A seven-quat word `+3 +3 +3 −3 −3 +3 −3` starts the frame.
  A frame is the nominal length minus one quat, or one quat longer when two
  stuffing quats `+1 −1` are added at the end.
- **Payload and Z bits.** Tables 3–5 arrange four groups of 12 payload blocks. Each
  block starts with one Z bit and holds `36 / pairs` bytes. The housekeeping
  overhead before each group is 2, 10, 10 and 10 bits.
- **CRC-6 is delayed one frame.** `x⁶ + x + 1` covers the frame except its own six
  CRC bits, sync and stuffing. The result goes into the next frame. A sign
  error at zero-based quat 12 of an LTU frame flips payload bits 7, 12 and 30
  after descrambling. The CRC mismatch appears in the following frame.
- **Scrambling.** Each direction uses a 23-bit self-synchronising scrambler, tap 5
  from the LTU and tap 18 from the NTU. It runs across frame boundaries. When it
  descrambles, one channel error damages more than one bit; the tests count how
  many.
- **2B1Q.** The sign bit goes first, then the magnitude (Table 2): `00 → −3`,
  `01 → −1`, `10 → +3`, `11 → +1`.

### The missing ten bits

[G.991.1](https://www.itu.int/rec/T-REC-G.991.1-199810-I/en) §5.4.2.2,
printed page 25, says **13,888** bits enter the one-pair CRC. Applying the
exclusions in the same paragraph gives `2 × 6959 − 14 − 6 = 13,898`.
Counting the protected fields independently gives `1728 × 8 + 48 + 32 − 6`
= **13,898** too. The implementation follows those fields, not the printed
total. There is no instruction to skip another ten bits. The two- and
three-pair counts agree with the text (6,986 and 4,682). This is an
interpretation, not a verified correction from a hardware capture.

## Telling the pairs apart

With two or three pairs, the first eight Z bits name the pair. The NTU accepts a
label only after six identical valid frames in a row, and keeps the assignment
until a reset (§6.2.2). `PairOrder` then returns the permutation that puts
crossed pairs back in order. The tests cover crossed pairs, labels that occur
twice and a reset.

## DS1: two good CRCs, wrong channels

Annex A Figure A.1 and Table A.1 use **two** 392 kbaud lines. Each line
looks like one stripe of the three-pair format above, but the leading bit of
each 97-bit block is now the DS1 framing bit F, duplicated on both lines.
The first pair takes bytes 1–12 and the second takes 13–24. Every 6 ms the
receiver reconstructs 48 frames of `1 + 24 × 8 = 193` bits: **1,544 kbit/s**.
The extra copy of F isn't a second 8 kbit/s channel.

```python
from hdsl import DS1
tx, rx = DS1(), DS1()
for long_frame in (False, True):
    wires = tx.encode(bytes(range(24))*48, b'\xaa'*6, stuffed=long_frame)
    received = rx.decode(wires[::-1])
assert received.previous_ok == (True, True)
assert received.payload[:24] == bytes(range(12, 24)) + bytes(range(12))
```

The two halves have traded places. The CRC tracks **each physical line**,
so consistently crossed wiring passes both checks. There are no Z labels
for §6.2 to recover the order. The bench rejects disagreeing F copies but
cannot detect a permutation this way. F is supplied by the caller; this is
not a DS1 frame-pattern generator or an alarm processor.

## Limits

- The scrambler seed is a bench choice.
- Every HOH bit is idle except the CRC, the EOC and the ready indicator.
- Frames are aligned and noiseless unless a test corrupts them deliberately.
