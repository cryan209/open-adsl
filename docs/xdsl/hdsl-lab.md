[xDSL wiki](README.md) · [Early DSL and competing line codes](early-dsl.md) · [SHDSL lab](shdsl-lab.md)

# HDSL 2B1Q frame lab

[hdsl.py](../../hdsl.py) builds and checks the G.991.1 (10/1998) 2304 kbit/s core
over one, two or three pairs of 2B1Q (§§5.3–5.4, 6.2). It handles one 6 ms frame per call
and works on whole, aligned symbols. It has no analogue front end, activation or
regenerators. It does not cover the 1544 kbit/s Annex A format or the CAP option
in Annex B.

```sh
python3 hdsl.py
python3 -m unittest -v test_early_dsl.HDSL
```

## What one run shows

Each pair carries the same 1728-byte core, split into stripes, at a lower baud as
pairs are added:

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
  CRC bits, and the result is sent in the next frame. A single corrupted frame
  therefore shows up as a mismatch one frame later.
- **Scrambling.** Each direction uses a 23-bit self-synchronising scrambler, tap 5
  from the LTU and tap 18 from the NTU. It runs across frame boundaries. When it
  descrambles, one channel error damages more than one bit; the tests count how
  many.
- **2B1Q.** The sign bit goes first, then the magnitude (Table 2): `00 → −3`,
  `01 → −1`, `10 → +3`, `11 → +1`.

## Telling the pairs apart

With two or three pairs, the first eight Z bits name the pair. The NTU accepts a
label only after six identical valid frames in a row, and keeps the assignment
until a reset (§6.2.2). `PairOrder` then returns the permutation that puts
crossed pairs back in order. The tests cover crossed pairs, labels that occur
twice and a reset.

## Limits

- The scrambler seed is a bench choice.
- Every HOH bit is idle except the CRC, the EOC and the ready indicator.
- Frames are aligned and noiseless unless a test corrupts them deliberately.
