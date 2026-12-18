[xDSL wiki](README.md) · [Reach Extended ADSL2](reach-extended.md) · [SHDSL](shdsl.md) · [Echo experiments](echo-lab.md)

# How far can ADSL go?

For an ordinary **single, unregenerated, unloaded pair**, use **roughly 5–5.5 km (3.1–3.4 miles)** as a long-loop planning reference for low-rate ADSL on thin 26 AWG copper. If you need at least 1 Mbit/s downstream, start closer to **4.8 km** under quiet test conditions. Crosstalk and bad wiring can shorten either figure. Measure the **cable route to the DSLAM**, not straight-line distance to the exchange.

There isn't a standard maximum in metres. On clean, thicker cable a modem can go farther. In our white-noise simulations, a 26 AWG pair carried packets at **6 km** and a thicker 24 AWG pair at **8 km**, both at low downstream rates. Neither is a field-service guarantee.

## What published tests expect

[Broadband Forum TR-067 Issue 2](https://www.broadband-forum.org/pdfs/tr-067-2-0-0.pdf), Table A.1.5.1.1, gives these expected G.dmt sync rates on straight 26 AWG loops with −140 dBm/Hz white noise at each end. These are interoperability test points, **not** a survey of deployed lines. The test group calls for 72 passes out of 80, not every modem passing every row.

| Cable route | Fast path, down / up kbit/s | Interleaved, down / up kbit/s |
| --- | ---: | ---: |
| 12,000 ft / 3.66 km | 4,032 / 800 | 4,064 / 800 |
| 15,000 ft / 4.57 km | 1,600 / 608 | 1,696 / 640 |
| 16,000 ft / 4.88 km | 1,088 / 512 | 1,216 / 544 |
| 17,000 ft / 5.18 km | 704 / 416 | 832 / 448 |
| 18,000 ft / 5.49 km | 448 / 320 | 512 / 352 |

That last row explains why **18,000 feet** is a useful reference but not a physical cliff. A requirement for 4 Mbit/s would put the practical boundary much closer. A few surviving tones are not enough to provide even the slowest service if the modems can't train, agree on framing and stay synchronized.

For a selected-mode handoff between sampled handshake and training, see [ADSL2 and Annex L mode trials](nz-mode-trials.md). The older reach sweep below intentionally tests acquisition and training separately.

## Three separate experiments, not one continuous call

[tools/loop_reach.py](../../tools/loop_reach.py) asks three questions about the same straight G.996.1 PIC cable. Run it from the repository root:

```sh
python3 -m tools.loop_reach 4000 5000 5500 6000 6500 7000
python3 -m tools.loop_reach --ghs --train 5000 5500 6000 6100 6500
python3 -m tools.loop_reach --ghs --train --noise -130 4500 5000 5500 5750
python3 -m tools.loop_reach --ghs --train --gauge 24 7500 8000 8500 9000
```

1. **How many bits fit?** The fast calculation sums uncoded G.dmt and ADSL2+ split-band tone budgets with a 9.8 dB gap, 6 dB margin, two-bit minimum and reserved pilot. It doesn't enforce framing or rate caps. ADSL2+ spreads a limited total power over more tones in this model, even if high tones turn out to be useless.
2. **Can the modems negotiate?** `--ghs` runs G.dmt Annex A negotiation over the A43 carriers using the [PCM handshake](../../ghs_pcm.py). Each carrier gets the cable's complex gain at its centre frequency and the maximum per-carrier transmit power in G.994.1 (1999) Table 1. The model uses fixed gain normalization, one block of transport delay, synchronous clocks and white noise. It ignores channel transients at phase reversals. Success requires matching mode selection and cleardown at both ends.
3. **Will packets arrive?** `--train` independently runs [ADSL2+ initialization](../../adsl2_init.py), starting **after** mode selection. It uses trellis coding, chooses a pilot, negotiates framing and checks one 1,500-byte test packet in each direction. A `packets OK` result requires byte-for-byte agreement. Its net rate can exceed the separate *uncoded* estimate because the coding and loading assumptions differ.

### Where the trials stopped

These are the seed 1 results. Rates are net bearer kbit/s before ATM overhead. The G.hs column is **not** the handshake for the ADSL2+ trial.

| Wire / noise (dBm/Hz) | Distance | G.dmt G.hs | ADSL2+ down / up or failure |
| --- | ---: | --- | --- |
| 26 AWG / −140 | 5.0 km | OK | 773 / 1,041 |
| 26 AWG / −140 | 5.5 km | OK | 372 / 877 |
| 26 AWG / −140 | 6.0 km | OK | 118 / 716 |
| 26 AWG / −140 | 6.1 km | OK | Network transmitter silent; no two-way showtime |
| 26 AWG / −140 | 6.5 km | Failed | Discovery timed out in C-QUIET3 |
| 26 AWG / −130 | 4.5 km | OK | 571 / 888 |
| 26 AWG / −130 | 5.0 km | OK | 227 / 736 |
| 26 AWG / −130 | 5.5 km | OK | 35 / 574 |
| 26 AWG / −130 | 5.75 km | Failed | Discovery timed out in C-QUIET3 |
| 24 AWG / −140 | 7.5 km | OK | 329 / 972 |
| 24 AWG / −140 | 8.0 km | OK | 170 / 854 |
| 24 AWG / −140 | 8.5 km | OK | Network transmitter silent; no two-way showtime |
| 24 AWG / −140 | 9.0 km | Failed | Discovery timed out in C-QUIET3 |

With `--seed 2` and `--seed 3` on 26 AWG at −140 dBm/Hz, 6 km again delivered both packets (135 and 125 kbit/s downstream respectively), and 6.1 km again stopped with `C-SILENT, R-SHOWTIME`. **6.0–6.1 km brackets a transition in these trials**, not a universal threshold. The bench's framing choices, acquisition thresholds and transmit spectra affect the result. More seeds, impulsive interference and long error runs would be needed for a reliability estimate.

At 6.1 km the separate ADSL2+ tone estimate still gives 100 kbit/s downstream. During initialization the receiver has to fit an actual coded frame into the measured allocation. The bench can return `NOT_FEASIBLE` and silence the transmitter. At 6.5 km it doesn't even get that far. Conversely, an `OK` handshake only means a small set of control carriers worked; it doesn't measure payload capacity.

## Why an extra branch can hurt more than extra distance

An open **bridged tap** is an unterminated side branch. The modem sees the direct signal and reflections. For a low-loss open stub the first strong notch is near a quarter wavelength; subsequent notches repeat approximately every half wavelength. Estimate branch length from adjacent notch spacing:

```text
branch length ≈ propagation velocity / (2 × notch spacing in Hz)
```

Try a 250 m branch halfway along a 4 km working line. Compare to the same line with the branch removed so the ordinary cable loss doesn't hide the notches:

```sh
python3 - <<'PY'
import g9961, phy
from tools.loop_reach import gross
section = ('section', 26, 2000)
plain = g9961.Loop('straight', [section, section])
tapped = g9961.Loop('branch', [section, ('tap', 26, 250), section])
extra = [tapped.loss_db(k*4312.5) - plain.loss_db(k*4312.5) for k in range(1, 256)]
peaks = [k for k in range(7, 255) if extra[k-2] < extra[k-1] > extra[k]]
print('Notch tones:', peaks)
print('Approximate branch metres:', round(1.9e8 / (2*(peaks[1]-peaks[0])*4312.5)))
for loop in (plain, tapped):
    print(loop.name, gross(loop, -140, phy.G992_1_A))
PY
```

The model puts notches at tones **39, 124 and 211**. Using the first spacing and an assumed velocity of 190 million m/s gives **259 m**, close to the inserted 250 m. The gross downstream estimate falls from 2,700 to 2,084 kbit/s even though the working route is still 4 km. Real cable velocity varies with frequency and construction. Multiple branches, mixed gauges or interference can make a single length estimate misleading. Check [Hlog against QLN and SNR](diagnostic-codes.md) rather than treating every gap in a bit plot as a reflection.

## A 100-fold discrepancy in a published loop drawing

[G.996.1 (02/2001)](https://www.itu.int/rec/T-REC-G.996.1-200102-I/en) Figure 9 labels the second section of T Loop #13 **“6.10 m (2 kft)”**. That's in the drawing itself, not just extracted PDF text. Two thousand feet is 609.6 m. [g9961.py](../../g9961.py) uses 610 m, interpreting the metric decimal point as a typo. That's an engineering interpretation, not an official correction.

How much does the choice matter? Keep both 457 m bridged taps and every other section fixed:

```python
from g9961 import LOOPS, Loop

model = LOOPS['T#13']
literal = Loop('literal', [model.parts[0], ('section', 24, 6.10), *model.parts[2:]])
for loop in (model, literal):
    print(loop.length, [round(loop.loss_db(f), 2) for f in (138000, 300000, 1000000)])
```

| Second section | Through length | Loss at 138 kHz | At 300 kHz | At 1 MHz |
| --- | ---: | ---: | ---: | ---: |
| 610 m | 3,658 m | 46.47 dB | 60.68 dB | 95.87 dB |
| 6.10 m | 3,054.1 m | 41.44 dB | 53.94 dB | 83.42 dB |

The short interpretation makes the simulated loop **12.45 dB less lossy at 1 MHz**. Always check both units and the actual section list when comparing test reports. For a different use of the same family of loops, see the [T#7 impulse experiment](impulse-tests.md).

## What isn't included

These trials use a single straight pair except for the explicit branch example. They don't include loading coils, changing impedance, crosstalk, radio interference, wet joints, operator service minima or a real analogue front end. The ADSL2+ model applies per-tone magnitude and a fixed delay rather than a dispersive waveform channel. See [Annex L](reach-extended.md) for another spectrum plan and [SHDSL test lengths](shdsl.md) for why the same loss can correspond to such different cable distances.
