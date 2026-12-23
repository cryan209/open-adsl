[xDSL wiki](README.md) · [Variable clocks and duplex](radsl-clocks.md) · [Packet modem](radsl-packets.md) · [Echo lab](echo-lab.md)

# Can CAP recover the clock while both modems are transmitting?

At 340/85 kbaud the two modems can exchange five distinct 1,500-byte
packets in one simulated recording. Give the remote oscillator a 40 ppm
error and all five packets fail without timing correction. The receiver
can recover them by comparing two short repeated signals. **What it
compares matters:** a strong copy of its own transmitter can obscure the
far-end clock, even though the data bands do not overlap.

## Transfer your own bytes

For a working link rather than a clock experiment, run [tools/radsl_link.py](../../tools/radsl_link.py):

```sh
python3 -m tools.radsl_link --loop 3800 --input README.md --output received.bin \
    --upload radsl.py --received-up uploaded.bin
cmp README.md received.bin
cmp radsl.py uploaded.bin
```

The driver uses a single [copper line](copper-sim.md) at 2.72 MS/s for the sampled poll/reply, separate training bursts, both coefficient returns and simultaneous payloads. It keeps the filters and channel history across bursts. `Link.transfer(down, up)` returns the bytes recovered through ATM/AAL5, not copies of the inputs. Reuse the same `Link` for another transfer without a fresh poll.

### What happens when a packet goes missing?

The [two endpoints](../../tools/radsl_flow.py) exchange acknowledgements **inside the opposite direction's AAL5 PDUs**. Each 15-byte bench header carries direction, total byte count, sequence number, cumulative acknowledgement and a 16-bit receive bitmap. Up to 1,485 user bytes follow. The reserved sequence `0xffffffff` carries only feedback. Empty files still send a numbered zero-length chunk that must be acknowledged.

A burst carries eight downstream slots at 680 kbaud (four at 340) and one upstream slot. Both transmitters prepare their headers before either receives the burst. Feedback can therefore arrive only in the **next** burst. Each sender can have 16 chunks in flight. A receiver holds later arrivals until the gap fills; a bitmap lets the sender skip them when retrying. An ACK lost on the return path can cause a duplicate transmission but not a duplicate write. `DATA` counts in-order bytes; `ACK` counts consecutively acknowledged chunks, so they need not advance together.

The [sampled recovery tests](../../test_radsl_flow.py) damage the second of six downstream chunks on a 3 km line. Only that chunk repeats; the 7,680-byte transfer finishes at 680/85 kbaud. A separate run corrupts the upstream ACK after the payload has already arrived. The receiver discards one duplicate and acknowledges again. Run `python3 -m unittest -v test_radsl_flow` to reproduce both.

After two unacknowledged attempts at 680 the driver repolls at 340/85, retaining delivered bytes and receive maps. Three unacknowledged attempts at 340 stop the transfer. These are experimental transport rules, **not** T1.TR.59 signalling or G.INP. The driver still coordinates burst boundaries and retraining. It does not implement the complete timed T1.TR.59 startup.

### Separate clocks from the first poll

```sh
python3 -m tools.radsl_link --loop 3000 --ppm 40 --input README.md --output received.bin
cmp README.md received.bin
python3 -m tools.radsl_link --loop 3000 --ppm 40 --no-track
```

`--ppm` sets the remote oscillator relative to C, up to ±100 ppm. Positive means R runs fast. The second link run keeps startup acquisition and filtering but disables **payload** clock correction. With the default test payload at +40 ppm the uncorrected link times out. Omit `--ppm` for the original common-clock control.

The [S0 poll and reply](radsl-alert.md) already repeat a 63-symbol sequence. Each receiver compares ten periods inside the preamble with a second window 42 periods later. At 2.72 MS/s this separates the windows by 84,672 samples upstream and 21,168 downstream. Fractional correlation gives a clock estimate **before** decoding the trailer, without reading the simulated oscillator setting. The 3 km, +40 ppm run measures +40.00 ppm at R and −39.99 ppm at C.

R accounts for time spent sending its own poll as well as receiving the reply. S5 training and the two coefficient exchanges use the S0 rate estimates. Repeated guard probes carry the learned training phase into data. When fallback requires another poll, the modems reacquire the estimates but the underlying oscillator and line history keep advancing.

[The timing adapter](../../tools/radsl_timing.py) keeps the line on C's grid and resamples R's transmitted waveform onto that grid. It samples R's received mixture of distant data, noise and local reflections on R's own clock before quantization. The receiver sees only those samples, not the imposed frequency offset. A band filter isolates each direction. The displacement between two identical guard probes estimates the relative sampling rate. Comparing each leading probe with the first received one estimates residual phase. The probes are rate-corrected before that comparison, so a changing slope does not masquerade as a phase jump.

The receiver resamples each burst fractionally. R adjusts its next transmit/receive cursor by whole samples in the guard, using its measured downstream rate and phase. Physical oscillator drift accumulates even when a burst is lost or a new `transfer()` starts. With 19 bursts of 131,072 data samples plus 64 processing samples each, +40 ppm accumulates **99.66 samples**, not just the first burst's 5.25 samples. At 680/85 kbaud startup adds 622,976 samples of elapsed time, or another 24.92 samples of drift. The complete run therefore needs about 125 samples of adjustment. The up and down logs have opposite signs because the receiver and transmitter swap roles.

To exercise a rate change on the same trained link:

```python
import copper
from tools.radsl_link import Link

link = Link(copper.Network([copper.Cable(3000)]), ppm=40)
first = link.transfer(bytes(range(256))*51, b'upstream'*220)
clock = link.clocks
clock.set_rate(-65)
second = link.transfer(b'reply', b'still connected')
assert link.clocks is clock and second.baud == first.baud == 680000
assert (second.down, second.up) == (b'reply', b'still connected')
```

The simulation still schedules **buffered bursts** and supplies a coarse acquisition window. Rate is constant within each burst, the data receiver uses its trailing probe, and clock correction consumes guard space. This is not yet a causal sample-by-sample timing loop. The extra guard probes are experimental, not a T1.TR.59 requirement.

## Separate clock and echo experiment

Run [tools/radsl_stream.py](../../tools/radsl_stream.py) from the repository root:

```sh
python3 -m tools.radsl_stream 3000 --compare
python3 -m tools.radsl_stream 3000 --compare --stable
python3 -m tools.radsl_stream 3000 --baud 680
python3 -m tools.radsl_stream 3000 --frames 2 --ppm -40
python3 -m tools.radsl_stream 3000 --adc 10 --isolation 20
python3 -m tools.radsl_stream 3000 --adc 10 --isolation 40
python3 -m unittest -v test_radsl_stream
```

## What changed from the duplex control?

The [earlier ADC experiment](radsl-clocks.md) repeats a short downstream
waveform and gives the receiver the exact local echo. Here every data block
has a different AAL5 packet. Each direction is pulse-shaped and filtered as
one real PCM record. Clock phase runs across block boundaries. The two
receivers see simultaneous launches, but neither receives the echo taps,
far-only samples or imposed clock offset as inputs to its estimator.

This is a **buffered experiment with a constant clock error**. It uses the
existing sampled alert exchange, isolated S5 equalizer training and
coefficient transfer before the simultaneous payload stage. It assumes
initial time alignment. Each 4,096-symbol block restarts the packet codec
and precoder with guards. There is no unbounded streaming FIFO, sample-by-
sample PLL or claim that the probes are part of T1.TR.59.

## Timing from the waveform

At 340/85 the nominal ADC rate is 2.72 MS/s. A 131,072-sample recording
contains 16,384 downstream and 4,096 upstream symbols, about 48.19 ms.
At 40 ppm the displacement reaches **5.24 samples**, or about 0.66 of a
downstream symbol. A small oscillator mismatch can invalidate a good
symbol-spaced equalizer in a single recording.

1. Place the same 96-symbol 16-CAP probe near both ends of each block.
   Each transmitter has its own pattern. The receiver compares a central
   64-symbol window from the first probe with the last probe of the record.
2. With `r = 1 + ppm/10⁶`, the remote samples the incoming signal at
   transmitter positions `n/r`; the exchange samples at `n × r`. The
   simulation uses 16-point Lagrange interpolation, 1,024 fractional phases
   and periodic FFT boundaries. Local leakage stays on the local clock.
3. Search the displacement over ±100 ppm, then interpolate the correlation
   peak. Reject a peak below 0.6 normalized correlation. This search uses
   the nominal probe spacing, not a supplied copy of the transmitted data.
4. Divide the measured displacement by the nominal spacing and resample
   the record before matched filtering. The two estimates have opposite
   signs because the clocks are reciprocal. The last probe is needed before
   decoding, so this method adds record-length buffering latency.

## Echo estimation and the controls

The local hybrid starts as `g × (x[n] − 0.35 x[n−3])`, with `g=0.1` at
20 dB isolation. Halfway through the record the delayed multiplier changes
from −0.35 to +0.25. This is a synthetic impedance step, not a measured
telephone. `--stable` removes it. The ADC uses a signed uniform quantizer
with full scale five times the mixed record RMS.

[echo_cancel.Canceller](../../echo_cancel.py) fits six FIR taps by regularized
least squares on the mixed ADC input and the local DAC history. `adaptive`
refits on each buffered 4,096-sample block and subtracts on that block;
`frozen` retains the first fit. The step is on a block boundary. Neither
fit has a far-end quiet period. Reported rejection compares actual echo
power with residual power **including converter error**. Only the scoring
code gets the separated signals.

Seed 1, 3 km of 26 AWG PIC, 14-bit ADC, 20 dB isolation, 40 ppm offset:

| Receiver | Estimated correction down / up | Packets down / up |
|---|---:|---:|
| Adaptive echo fit, timing on | +40.08 / −40.17 ppm | 4/4, 1/1 |
| Same fit, timing off | zero applied | 0/4, 0/1 |
| Frozen fit, timing on | no lock / −40.17 ppm | no decode, 1/1 |
| No cancellation, broadband timing | no lock either way | no decode |
| No cancellation, band-limited timing | +40.08 / −40.17 ppm | 4/4, 1/1 |

The adaptive case measures 74.0/72.8 dB rejection. Without timing correction
it still gets that rejection but makes 52,333/11,566 raw bit errors. With
a stable hybrid the frozen fit recovers all packets. Losing probe correlation
is reported separately from demodulating a packet incorrectly.

The last row is an important control. An ideal digital filter keeps only
`fc ± 0.60 × baud` for the **timing estimator**. The data receiver still
uses its normal matched filters. These bands are separate, so the timing
filter alone can reject the interfering transmitter here. This result does
not establish that overlapped DSL can dispense with echo cancellation.

## What a digital fix cannot repair

With adaptive cancellation and a **10-bit** ADC, 20 dB isolation gives
+40.13/−40.16 ppm and zero clips, yet 263 downstream errors and **0/4**
packets. Raising isolation to 40 dB restores all four. The upstream packet
survives either way. Good timing and a small residual don't guarantee enough
ADC resolution. Compare the [perfect subtraction control](radsl-clocks.md#can-the-two-transmitters-run-at-once).
