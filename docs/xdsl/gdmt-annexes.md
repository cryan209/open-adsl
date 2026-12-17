[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [ADSL](adsl.md) · [Speed limits](speed-limits.md)

# G.dmt beyond Annex A: synchronized, symmetric and wideband modes

**G.992.1 doesn't always mean asymmetric service or a 1.104 MHz downstream band.** Annex H specifies symmetric DMT. Annex I doubles the downstream frequency grid. Both address the same problem as Annex C: a neighbouring time-compression multiplexed ISDN pair whose interference changes direction on a predictable schedule.

The relevant texts are separate entries in the [ITU-T G.992.1 catalogue](https://www.itu.int/rec/T-REC-G.992.1/en): [Annex H (10/2000)](https://www.itu.int/rec/T-REC-G.992.1-200010-I!AnnH/en) and [Amendment 1 (03/2003)](https://www.itu.int/rec/T-REC-G.992.1-200303-I!Amd1/en). The latter revises Annex C and introduces Annex I. The ITU catalogue notes that the December 2003 correction is already incorporated. The original July 1999 PDF alone won't show these additions.

## Annex C: two bit allocations for one line

Imagine a DSL receiver at the customer's end. During one part of the [2.5 ms ISDN cycle](early-dsl.md), the interfering transmitter is at the exchange. Its signal has traversed the cable: **far-end crosstalk** (FEXT). Then the nearby ISDN terminal transmits: **near-end crosstalk** (NEXT). At the exchange the roles reverse. This is interference from *another pair*, not the [echo of the DSL modem's own transmitter](echo-cancellation.md).

Rather than load tones for the worst instant all day, a modem can alternate between two bit allocations (*bitmaps*), or use only the favourable periods for data. Amendment 1 §C.3.4 defines six optional profiles. The last two even change whether downstream can occupy upstream frequencies **within the cycle**.

| Profile | Upstream data periods | Downstream data periods | Downstream spectrum in FEXT / NEXT periods |
| ---: | --- | --- | --- |
| 1 | FEXT | FEXT | Split / no data |
| 2 | Both | Both | Split / split |
| 3 | FEXT | FEXT | Overlap / no data |
| 4 | Both | Both | Overlap / overlap |
| 5 | FEXT | Both | Overlap / split |
| 6 | Both | Both | Overlap / split |

“No data” is not always silence. In the downstream NEXT intervals, Profile 1 keeps the pilot; Profile 3 sends nothing. That's a useful distinction when interpreting a recording. The repository's [Annex C bench](../../specs/REGIONAL.md#annex-c) exercises dual bitmaps and FEXT-only operation; it isn't a demonstration of all six amended profiles.

## Annex H: symmetric service by taking turns

**SSDSL** means *Synchronized Symmetrical DSL*. It delivers 192–1,600 kbit/s **each way** in 32 kbit/s steps, with a separate optional 1,544 kbit/s synchronous transport mode (§§H.1, H.5.3.4, H.6.3.4). It uses DMT, unlike [G.991.2 SHDSL](shdsl.md).

Each end suppresses its entire signal, even the pilot, in the periods classified as NEXT at the intended receiver. In showtime each direction gets **128 of 345 symbol positions**: 126 for its bitmap, one synchronization symbol and one inverted synchronization symbol. The other 217 positions are silent for that transmitter. The two sets of 128 are disjoint in the standard's symbol-index schedules.

### Reconstruct the schedule

These are the strict inequalities in §§H.5.3.2 and H.6.3.2. `s` is a phase within the ISDN timing cycle, not a tone index. This counts nominal positions, not the timing of samples captured at one end after propagation.

```python
from collections import Counter

slots = Counter()
for n in range(345):
    s = 272 * n % 2760
    down = s + 271 < 1243 or s > 1243 + 1461
    up = s > 1315 and s + 271 < 1315 + 1293
    slots[down, up] += 1

assert slots == {(True, False): 128, (False, True): 128, (False, False): 89}
```

The same **345 symbols** span two different lengths of time (§H.8.1):

- Without cyclic prefix in training: `345 / 4,312.5 = 80 ms`, or 32 ISDN cycles.
- With cyclic prefix: `345 / (4,000 × 69/68) = 85 ms`, or 34 cycles.

That explains the buffering problem. Five superframes supply `5 × 68 = 340` ordinary data frames in 85 ms. The rate converter has just **126** bitmap-bearing symbols per direction to carry them. For an illustrative interleaved stream of 400 bits per frame *including overhead*, §H.5.4.2 requires `ceil(340 × 400 / 126) = 1,080` bits per active symbol. The last symbol leaves `126 × 1,080 − 340 × 400 = 80` dummy bits. This is a packing calculation, not a claim that a particular loop can load 1,080 bits.

### A mode bit that changes the analogue input

Ordinary AFT starts data at tone 6. Expanded-band EFT also allows tones 1–5 when voice service is absent. This is more than a software mask: §H.10.1 specifies **1 µF ±10%** line-to-line input capacitance at DC–30 Hz in EFT. The central and remote ends switch to it during `C-QUIET2` and `R-QUIET2` respectively, after the initial handshake. A modem with the right FFT but a fixed analogue front end could still miss this requirement.

## Annex I: a 2.208 MHz G.dmt mode

Amendment 1 §I.1 targets **short loops in the same cable as TCM-ISDN**. Section I.4.7 sets `NSC = 512`, so the downstream inverse transform has 1,024 real output samples and the Nyquist edge is `512 × 4.3125 kHz = 2.208 MHz`. Tone 512 itself cannot carry user data. That's the familiar [ADSL2+](adsl.md) upper edge, but this is **G.992.1**, not G.992.5. The upper edge alone doesn't identify a recording.

There is a matching framing change. Where ordinary G.dmt makes [two Reed–Solomon codewords per frame](speed-limits.md) optional, Annex I §I.4.9 makes `S = 1/2` mandatory and permits `S = 1/4`. Section I.4.10 adds a third option: **`S = 1/3`**, three equal-length codewords per frame. Its mux rate is `32 × (3N − 1)` kbit/s for integer `N` from 171 to 255:

| N (bytes each) | Mux rate (kbit/s) |
| ---: | ---: |
| 171 | 16,384 |
| 172 | 16,480 |
| 255 | 24,448 |

The 96 kbit/s step follows from adding one byte to **each** of three codewords at 4,000 frames/s. The minus one accounts for 32 kbit/s of frame overhead. **24,448 kbit/s is the endpoint of this framing formula**, not a measured sync speed, an Annex I maximum across all options, or an application throughput figure. A working link still needs a compatible negotiated mode, enough loaded tones and an error-protection budget. The receiver advertises the third- and quarter-frame options separately in bits 18 and 19 (§I.7.8.4).

The schedule and rate examples above are calculations from the recommendations. Open ADSL's ordinary G.dmt trials do not implement Annex H or Annex I.
