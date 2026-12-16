[xDSL wiki](README.md) · [ADSL](adsl.md) · [Speed limits](speed-limits.md) · [V.34 and DMT illustrated](../ADSL-FACTS.md)

# Echo-cancelled ADSL: two directions on one tone

**Tone 20 is at 86.25 kHz. In one G.dmt simulation it carried eight mapped bits downstream and six upstream in the same symbol interval.** Neither modem took turns. Each knew what it had just transmitted, estimated how much of that signal came back into its own receiver, and subtracted it.

That's the same trick duplex V.34 uses on a telephone call. The surprise is that G.dmt can apply it to just part of the spectrum, leaving the rest exclusively downstream.

## Where the two directions meet

These are candidate tone numbers in the bench's Annex A configurations, not universal band edges. The downstream pilot at tone 64 isn't payload.

```text
Tone number             7 … 31       32       33 … 255
                       ─────────    ─────    ──────────
Split bands (FDM)      upstream      gap     downstream
Overlapped spectrum    both ways     down    downstream
```

Both modes are full duplex. **FDM separates by frequency; echo cancellation separates by knowledge of the local waveform.** The latter lets downstream reach into the low frequencies that tend to survive a long loop best. The 25 shared tones alone could add at most `25 × 15 × 4,000 = 1.5 Mbit/s` of gross downstream loading at this split. Tone 32 is an additional candidate but isn't shared.

The apparent free bandwidth comes at a price. At the DSLAM, the local downstream transmitter sits next to a receiver trying to hear a weak upstream signal. A filter that cuts out the downstream signal at 86.25 kHz would also cut out the upstream signal at 86.25 kHz.

## What the canceller actually subtracts

A **hybrid** connects separate transmit and receive circuits to a single pair. Imperfect isolation lets some of the local transmit signal leak back. Reflections can add delayed copies. Here is one end of the circuit; the other end does the same job independently.

```text
local samples x ───┬──► transmitter ──► hybrid ◄══► copper pair
                   │                      │
                   │                      ▼  wanted signal + own echo + noise
                   └──► echo estimate ──► (−) ──► receiver FFT and equalizer
```

You cannot just subtract `x`. In the [test fixture](../../test_echo_cancel.py), the local leakage arriving at sample `n` is:

```text
echo[n] = 0.30 x[n−1] − 0.15 x[n−2] + 0.06 x[n−4]
```

If those three past samples were `1.0`, `0.4` and `−0.5`, the echo would be `0.21`. A receiver reading `0.23` would have just `0.02` left after exact cancellation. That remainder still contains the far-end signal **and** noise. A real receiver knows the samples, not the three coefficients.

The bench [fits a 24-tap filter](../../echo_cancel.py) by least squares over eight training blocks. It keeps the coefficients and feeds the filter the **actual local transmit history** during data transfer. It doesn't need to guess the far end's bits first. A small regularization term stabilizes the fit, especially at the subscriber where training excites only a narrow upstream band.

### Three things called echo

| What arrives | What the receiver knows | What helps |
| --- | --- | --- |
| A copy of **my own** transmission | Exactly what I sent | Model the leakage path and subtract it: [echo_cancel.py](../../echo_cancel.py) |
| A delayed copy of **the other modem's** transmission | Training patterns, but not its future payload | Equalize or shorten the channel: [gdmt_echo.py](../../gdmt_echo.py) |
| Another subscriber's transmission leaking into my pair | Not present in my transmit history | Spectrum planning or coordinated crosstalk cancellation, as in [VDSL2 vectoring](vdsl.md) |

This is why the [cyclic prefix](signals.md) doesn't replace an echo canceller. It helps turn delayed copies of the wanted signal into a per-tone gain and phase correction. The local transmitter is sending an entirely different sequence. And if an analogue input clips before digitization, digital subtraction can't reconstruct the missing samples.

## The V.34 connection

| | Duplex V.34 | G.dmt ADSL |
| --- | --- | --- |
| Signal | One pulse-shaped QAM carrier per direction in the voice band. The carrier frequencies can differ. | Many simultaneous QAM tones. Only part of the spectrum need overlap. |
| Preparing the receiver | Phase 2 probes the line and estimates round-trip delay. Phase 3 trains the equalizer and echo canceller. | Training reserves a separate echo-canceller interval for each end. |
| Manufacturer freedom | Optional `MD` signal if `TRN` doesn't suffice. The sender announces the duration in `INFO1`; zero means absent. | `C-ECT` and `R-ECT` have vendor-defined contents but fixed durations of 512 DMT symbols each. Even an FDM modem respects the slots. |

Two details from [V.34 (02/1998)](https://www.itu.int/rec/T-REC-V.34-199802-I/en) make the comparison concrete:

* **A stopwatch built into the handshake.** The caller times its Tone B phase reversal to the second received Tone A reversal, then subtracts 40 ms (§11.2.1.1.4). A 72 ms interval implies a 32 ms round-trip estimate. That's a timing measurement, not an estimate of echo amplitude.
* **Energy doesn't prove the far modem is there.** In duplex operation V.34 §6.6.1 doesn't apply the ordinary signal-level thresholds to circuit 109, the received-line-signal detector. A loud signal could be the modem hearing itself.

For the V.34 carrier choices and training sequence see §§5.3, 10.1.3.5 and 11.3, especially Figure 19. The common principle doesn't imply identical filters, sample rates or training waveforms.

## G.dmt gives each end a turn to listen to itself

During **training**, unlike payload transfer, the two modems deliberately get out of each other's way:

| Interval | Network end (ATU-C) | Subscriber end (ATU-R) |
| --- | --- | --- |
| First 512 symbols of `R-QUIET3` | Sends `C-ECT` and learns its own echo | Silent |
| Next 1,536 symbols of `R-QUIET3` | Sends `C-REVERB2` | Still silent; can train its receiver on the far signal |
| `R-ECT` (512 symbols) | Sends `C-PILOT3` in the default R-ACK2 sequence, or stays quiet with R-ACK1 | Sends `R-ECT` and learns its own echo |

**Bit 16 isn't a switch that both ends must agree to turn on.** `C-MSG1` and `R-MSG1` report echo cancellation *after* those training intervals. The indications are informational. G.992.1 §10.1.2 keeps control signalling within the narrower separated bands so mixed designs can start together. The actual bit tables reveal what capacity survived.

There's a subtle ordering problem in the [bench receiver](../../gdmt_init.py): the subscriber first hears `C-REVERB1` while echoing its own `R-REVERB1`, **before** it has trained its canceller. For downstream tones below 33 it estimates equalizer gain again from `C-MEDLEY`, after cancellation is available. See the [implementation notes](../../STARTUP.md#overlapped-spectrum-and-echo-cancelling-1012-1047-1054).

## Experiment: can the extra tones beat the framing limit?

I ran four line configurations twice, first with ordinary framing and then with both modems allowed to use [S = 1/2](speed-limits.md). The numbers are negotiated **downstream / upstream kbit/s** in simulation, not IP throughput. The last column is the ordinary-framing bit table at tone 20, downstream / upstream.

| Hybrid leakage | Cancellers | Ordinary framing | Half-S allowed | Tone 20 bits |
| --- | --- | ---: | ---: | ---: |
| None | Neither, FDM | 7,616 / 416 | 7,712 / 416 | 0 / 7 |
| Three taps | Neither, FDM | 7,072 / 192 | 7,072 / 192 | 0 / 3 |
| Three taps | Network only, overlap | 7,392 / 416 | 7,392 / 416 | 3 / 6 |
| Three taps | Both, overlap | 7,616 / 416 | **8,448 / 416** | **8 / 6** |

All eight runs reached showtime with zero CRC errors in both directions over three superframes. That's a short functional check, not a stability test.

* **Watch the receiver, not the transmitter.** Adding the subscriber canceller in the last row improves *downstream* loading. Its own *upstream* signal was what it needed to subtract.
* **The same sync rate can hide a different spectrum.** The first and last rows both give 7,616 downstream with ordinary framing. Allowing two codewords per frame exposes a 736 kbit/s difference between them.
* **The network switch changes two things.** In this bench `c_echo_canceller=True` enables both cancellation and downstream overlap. The second-to-third-row difference isn't a measurement of cancellation alone. Even FDM suffers some leakage in this model.

Run from the repository root:

```sh
python3 - <<'PY'
from gdmt_init import Profile, initialize
from test_echo_cancel import ECHO

cases = [('isolated', (), False, False), ('FDM', ECHO, False, False),
         ('network', ECHO, True, False), ('both', ECHO, True, True)]
for half in (False, True):
    for name, taps, c, r in cases:
        p = Profile(showtime_superframes=3, hybrid_echo=taps,
                    c_echo_canceller=c, r_echo_canceller=r,
                    c_half_s=half, r_half_s=half)
        s = initialize(noise=0.005, profile=p)
        assert s.showtime, (s.central, s.remote)
        down, up = s.down_table[0], s.up_table[0]  # Index 0 is tone 1.
        shared = [k for k, (a, b) in enumerate(zip(down, up), 1) if a.bits and b.bits]
        print(name, 'half allowed:', half, 'kbit/s:', s.rates['down_kbps'],
              s.rates['up_kbps'], 'tone 20:', down[19].bits, up[19].bits,
              'shared:', shared, 'CRC:', s.downstream['crc_errors'], s.upstream['crc_errors'])
PY
```

For a shorter regression check run `python3 -m unittest test_echo_cancel`. The [test](../../test_echo_cancel.py) also checks the transmit masks and both ends' agreement on the downstream bit table.

## Why not always overlap?

Consider two adjacent pairs at a DSLAM. Line A can subtract its own downstream transmitter. But line B's nearby downstream transmitter also leaks into A's upstream receiver. That's **near-end crosstalk (NEXT)**. A's ordinary echo canceller doesn't have B's samples. Keeping downstream out of the upstream band reduces that problem across a whole cable. A well-behaved single-pair simulation can't settle which plan is better in a busy binder.

**Change the echo path:** the [echo lab](echo-lab.md) compares LMS, NLMS, RLS and per-tone cancellation, then tests ADC resolution and joint cancellation across two ports.

**Follow tone 20 down a longer line:** the [Annex L experiment](reach-extended.md) compares four frequency plans on 6 km of copper, then adds ten neighbouring transmitters. It shows why a tone can be worth sharing on one loop and unusable on another.

**Primary sources:** [G.992.1 (1999)](../../specs/README.md) §§10.1.2, 10.4.7, 10.4.10, 10.5.3–4, 10.6.4 and 10.7.6; Annex A §§A.1.2–3 for the downstream masks; Annex G Tables G.1 and G.2 for the separate crosstalk test cases. The three-tap hybrid, filter length, training waveform and measured rates above are bench choices, not ITU requirements.
