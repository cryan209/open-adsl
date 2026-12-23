[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [HDSL CAP](hdsl-cap.md) · [VDSL](vdsl.md)

# CAP RADSL versus DMT on the same copper

What happens if a 3 km line acquires a 75 m open branch? In this experiment
**the fastest CAP setting changes from 952 to 680 kbaud**. DMT stays on its
original clock but drops bits on affected frequencies. With an eight-bit
ceiling for both, that one branch reverses the order of the gross rates
**for the illustrative frequency placement below**. Using the historical
[T1.TR.59 centre frequencies](radsl-alert.md#revisiting-the-earlier-speed-comparison)
puts DMT ahead at 3 km even before adding the branch.

Run [tools/early_qam.py](../../tools/early_qam.py) from the repository root:

```sh
python3 -m tools.early_qam 500 1500 3000 4500
python3 -m tools.early_qam 3000 --tap 75
python3 -m tools.early_qam 3000 --tr59
python3 -m tools.early_qam 3000 --feedback 0
python3 -m tools.early_qam 3000 --no-difference
python3 -m tools.early_qam 500 3000 --limited
python3 -m tools.early_qam 500 1500 3000 --dmt-bits 15
```

## What comes from the line card?

The [Nokia D50 CAP4 driver study](../../tools/nokia_d50/README.md#cap4-radsl-line-card)
and [decoded rate selectors](../../tools/nokia_d50/cap4.py) give the four
symbol rates: command values `06`, `00`, `01`, `03` for 136, 340, 680 and
952 kbaud. A line card can try another rate when margin is inadequate.
**The rest of this receiver is an experiment.** In particular the 4-, 16-,
64- and 256-point square constellations, carrier placements, 10% excess
bandwidth, gains, equalizer and search policy are not claims about its DSP.
Don't substitute [HDSL's trellis labels](hdsl-cap.md) just because both use CAP.

Both transmitters use nominal −40 dBm/Hz passband density, a 26 AWG PIC
[loop](loop-reach.md) with 100 Ω terminations, −140 dBm/Hz real white
receiver noise, 9.8 dB gap and 6 dB margin. An optional open stub is at the
midpoint. The channel applies **complex insertion gain**, including phase,
to the spectrum of a periodic recording, then produces real noisy ADC
samples. It doesn't just subtract loop loss from a reported SNR. No echo,
FEXT, saturation, independent clocks, acquisition, FEC or service cap.

| Metres | Open tap | CAP kbaud × bits | CAP kbit/s | DMT8 kbit/s | DMT15 ideal budget |
|---:|---:|---:|---:|---:|---:|
| 500 | – | 952 × 8 | 7,616 | 7,104 | 13,320 |
| 1,500 | – | 952 × 8 | 7,616 | 7,104 | 13,248 |
| 3,000 | – | 952 × 6 | 5,712 | 5,236 | 6,748 |
| 3,000 | 75 m | 680 × 6 | 4,080 | 4,332 | 5,520 |
| 4,500 | – | 340 × 4 | 1,360 | 1,596 | 1,660 |

These are gross modulation rates. Each chosen CAP trial and each sampled
DMT8 row above had zero observed errors over its short scoring window.
DMT15 is a **calculation**, not a G.dmt bearer rate. With `--dmt-bits 15`
the sampled test returns 69 errors in 92,736 bits at 1,500 m, but none
in 47,236 at 3,000 m, where the allocation is much less aggressive.

### Why the comparison changes

* CAP uses a fixed pair of quadrature root-raised-cosine pulses. In the
  frequency-domain implementation, rotating each input by `−2π fc n / R`
  cancels the carrier advance between successive symbols; the receiver
  undoes that rotation after matched filtering. Eight samples per symbol.
  The nominal band starts at 140 kHz and ends at `140 + 1.10 R` kHz for
  R in kbaud. At 952 kbaud that reaches **1,187.2 kHz**, beyond G.dmt.
  `--limited` removes transmit bins at and above 1,104 kHz without boosting
  the remainder. It preserves the winning rates at 500 and 3,000 m for
  seed 1; that sharp filter isn't a regulatory mask or an optimized design.
* DMT uses tones 33–255 except pilot 64, so its eight-bit ceiling is
  `222 × 8 × 4000 = 7,104,000` bit/s. The 4,000 data symbols/s already
  account for prefix and sync time. The recorded burst has 30 symbols
  with 32-sample prefixes; 28 interior symbols are scored. The allocation
  and one-tap frequency equalizer use the known loop. There is no G.hs,
  actual sync symbol, trained TEQ or rate-option exchange in this control.
* Equal ceiling per constellation is **not** equal total launch power,
  occupied bandwidth, payload overhead or implementation complexity.
  Lifting only the DMT ceiling changes the result. This isn't a historical
  product speed test or proof that one line code always wins.

### What the receiver learned

The CAP receiver finds a correlation peak, then uses a known first half of
an independently generated 2,048-symbol block to fit 13 complex feed-forward
and eight feedback coefficients by regularized least squares. The last
944 scored symbols use **its own previous decisions**, not the transmitter's
answers. The error-to-signal measurement uses the known test sequence only
for scoring. A 4-QAM probe proposes a width; a new block with a different
seed must meet the margin and have no wrong bits. Otherwise the search
steps down by two bits. The bench chooses the fastest passing combination.

At 3,000 m the 952 kbaud probe falls from 34.8 to 30.6 dB with the stub.
Four bits there give 3,808 kbit/s, less than six at 680 kbaud. With no
stub but `--feedback 0`, none of the four rates passes. That shows the
limits of this short symbol-spaced linear equalizer, not of all linear
receivers.

DMT has its own trap. At 3,000 m `--no-difference` causes **966 wrong bits
out of 36,652** with the very same allocation. The default first difference
`y[n] = x[n] − x[n−1]` attenuates the slow channel tail before the FFT.
The frequency equalizer includes its response `1 − exp(−j2πk/512)`.
Without intersymbol leakage this filter and its inverse would buy no SNR.
A known per-tone gain is not enough if the channel spills beyond the prefix.

## Original VDSL: two QAM carriers at once

```sh
python3 -m tools.early_qam 300 800 --vdsl 997
python3 -m tools.early_qam 300 800 --vdsl 998
python3 -m tools.early_qam 800 --vdsl 998 --bits 6 2
```

[G.993.1 (06/2004)](https://www.itu.int/rec/T-REC-G.993.1-200406-I/en)
Annex I calls this **single-carrier modulation** even though there may be
two carriers per direction. Each band carries one independently equalized
stream. Here both streams share one real 34.56 MS/s recording per direction.
The two directions run separately. Nominal density is −60 dBm/Hz, not a
compliance mask. Example placements inside Tables A.1 (998) and B.1 (997):

| Plan | Direction | Low carrier MHz / Mbaud | High carrier MHz / Mbaud |
|---|---|---:|---:|
| 997 | Down | 1.5525 / 2.16 | 6.075 / 1.08 |
| 997 | Up | 4.05 / 1.08 | 9.45 / 2.16 |
| 998 | Down | 1.85625 / 2.16 | 6.78375 / 2.16 |
| 998 | Up | 4.455 / 1.08 | 10.26 / 2.16 |

Tables I.6–7 give differential quadrant transitions and Gray-coded
first-quadrant magnitudes. The initial quadrant is agreed. For `00,01,10,11`
the rotation is `0,−90,+90,180` degrees respectively. The other quadrants
are **rotations**, not independent sign changes. The code supports square
QAM only. Here the oscillators keep advancing, unlike CAP. Both carriers
use the default 20% excess bandwidth. §I.2.2.3.2.1 specifies `R=s×33.75`
kbaud and `fc=k×16.875` kHz. This implies `k=2fc/BSR`, not the `0.5fc/BSR`
printed in the later centre-frequency profile note (Note 5 following the
STP parameter definitions). The waveform uses the former, not a VOC codec.

At 300 m all four streams in either plan pass the short test at six and
four bits per symbol. At 800 m on 998 the lower upstream carrier has
**0/2,592** errors, the upper **455/3,776**. Reducing the latter to QPSK
leaves **4/1,888**. The modem would still need to do something about that
band. There is no trained link, coding, express swapping or guaranteed
service rate here. For modern multitone plans see [VDSL2](vdsl.md).
