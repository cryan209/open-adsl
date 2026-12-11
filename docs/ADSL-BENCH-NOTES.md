# G.dmt: what a clean software loop can hide

These are follow-on tests for Open ADSL, not hardware results. The goal is
to separate acquisition, analogue level, tone mapping and transport errors
instead of treating every failed link as a bad handshake. The baseline is
G.992.1 Annex A; later ADSL variants can make different choices.

## 1. The pilot is a clock reference, not just a state marker

During initialization, the remote modem (ATU-R) locks its sampling to the
signal from the central modem (ATU-C) and ties its transmit and receive
clocks together. A correct 276 kHz pilot frequency alone does not prove
loop timing is working. A receiver can spot the pilot and still drift away
from the useful FFT window over a long run. See G.992.1 §10.5.1 and A.3.4.

**Useful fault injection:** at 2.208 MS/s, a 50 ppm relative offset means
about 110 samples of slip per second. An uncompensated receiver with a
16-sample guard in the direction of drift can use it up in about 145 ms,
even on a perfect flat loop. That is a rough timing budget, not a predicted
failure point or a compliance limit.

**Bench check:** inject fractional sample-rate error, not a one-time integer
delay. Try both signs, first at ±25 ppm and then ±50 ppm as lab test points.
Log estimated frequency, FFT-window drift, first CRC failure and whether
both sides keep delivering exact payloads over several seconds. A common
clock in the fixture is a good control run, not the only test.

## 2. A short pair can make the DSLAM turn its transmit power down

G.dmt Annex A measures **total received upstream power on bins 7–18**
during R-REVERB1 to decide how much downstream power to back off. Table A.1
spans a maximum downstream PSD of **−40 to −52 dBm/Hz** in 2 dB steps.
The selected reference applies from C-REVERB1 onward, not to the earlier
C-PILOT1 level. The remote learns the chosen reference through C-MSG1.
See §§10.4.5.1, 10.6.4 and Annex A.3.1.

A 12 dB reduction is about one-quarter the signal amplitude when measured
at the same impedance. A receiver that assumes the −40 dBm/Hz reference
after cut-back misreads the level by 12 dB. Also keep three quantities
separate: per-bin power in dBm, PSD in dBm/Hz, and summed power measured
over the specified group of bins.

**Bench check:** run a short-pair case and a case with calibrated loss.
Record R-REVERB1 power on the specified bins, the selected step in C-MSG1,
and measured downstream PSD before interpreting the reported attenuation.
Use the appropriate measurement bandwidth; do not compare an uncalibrated
sample amplitude directly with the ITU table.

## 3. A flat attenuator and an echo are different tests

A flat attenuator makes every tone quieter. An echo adds a delayed copy,
which can cancel the direct signal at some frequencies even if the average
level looks good. A useful first model is a direct path plus one echo:
H(f) = 1 + a exp(−j2πfτ). For a positive echo coefficient, nulls occur for
an equal-strength echo at (2m + 1)/(2τ); weaker echoes give notches rather
than perfect nulls. The spacing is roughly 1/τ. An open branch off a
telephone pair (a bridged tap) can produce this sort of reflection, but a
notch by itself does not identify the wiring fault.

**Bench check:** add a delayed tap at 16 samples, then 64 samples, on the
2.208 MS/s grid. Keep received power comparable between the two and sweep
the FFT window. The first echo can fit within the nominal 32-sample prefix
with suitable alignment; the second exceeds it and is a test of channel
shortening, not just one gain correction per bin. Keep both cases separate
from sample-clock drift and from a single-frequency interferer. For a more
realistic second step, use the loop models in G.996.1.

**Reproduce the isolated test:** run `python3 gdmt_echo.py` and
`python3 -m unittest -v test_gdmt_echo`. The default run sends 2,144
independent 64-QAM points over 32 symbols, with no additive noise and
exact knowledge of the two-tap channel. With a 16-sample echo, starting
the FFT eight samples into the prefix gives 126 wrong points; starting
16 samples in gives zero. A 64-sample echo gives 498 wrong points even
with the FFT placed at the end of the 32-sample prefix. A longer
64-sample prefix recovers all points as an experimental control; that
prefix is not part of G.dmt. The regression also checks every FFT start
position from 0 to 32 on the long-echo case. This isolates the limit of
a simple per-tone equalizer; it is not a test of live link acquisition,
Reed–Solomon correction or real-world error rate.

**Receive-filter follow-up.** With the delay and gain of one isolated
echo known, a sparse causal receive FIR can cancel most of its energy
without lengthening the transmitted prefix. For a direct path plus an
echo of gain a and delay d, the prototype weights samples spaced d apart
by 1, −a, a², … . With L terms the cascade leaves one residual echo of
magnitude |a|^L at delay Ld. The filter does not remove receiver noise.
It is an idealized two-tap inversion experiment, not a trained TEQ.

Run `python3 gdmt_echo.py --frames 128 --noise 0.2` for the 64-sample,
0.7-amplitude echo and the standard 32-sample prefix:

| Receive filter | Wrong QAM points out of 8,576 |
| --- | ---: |
| None | 2,100 |
| 2 terms | 2,704 |
| 5 terms | 1,656 |
| 8 terms | 6 |
| 12 terms | 0 |

The 12 coefficients span 704 samples; it is sparse, not a low-latency
12-sample filter. Two terms can be worse than no filter, and the filter
is not a universal improvement: at echo gain 0.9, the same 12-term
design raised errors from 2,092 to 4,662 out of 6,432 points in a
separate 96-frame run (seed 79, noise RMS 0.2). The residual still has
about 28% of the direct-path amplitude at that gain (0.9¹²).

**Training from samples.** Run
`python3 gdmt_echo.py --train --frames 128 --noise 0.2`. The receiver
fits the direct path and searches integer echo delays using the first
half of a noisy, simulated C-MEDLEY capture. It checks the error
reduction on the second half. The payload then uses independent QAM
symbols with the fitted channel response for frequency equalization
and the fitted echo for the receive FIR. Neither stage is given the
simulator's actual delay or gain.

| Injected echo | Fitted echo | Wrong points before → after FIR |
| --- | --- | --- |
| 64 samples, +0.7 | 64 samples, +0.6986 | 2,093 → 0 of 8,576 |
| 73 samples, −0.6 | 73 samples, −0.6007 | 1,856 → 0 of 8,576 |
| 64 samples, +0.9 | 64 samples, +0.8991 | FIR bypassed (2,828 of 8,576) |

A sweep of 16 integer-delay channels (lags 36, 51, 80 and 96; gains
±0.5 and ±0.75) found the right lag in every case at noise RMS 0.2
and 0.6. At 0.2 the FIR recovered all 34,304 QAM points; at 0.6 it
missed 297 of 34,304 despite finding the right lag. This used 32
payload frames per case, training seeds 300 + lag and payload seeds
400 + lag. Finding the delay and decoding reliably are separate tests.

The second and third cases use `--echo-delay 73 --echo-gain=-0.6`
and `--echo-gain 0.9` respectively. The bypass is deliberate: with a
fixed coefficient budget, a well-estimated echo can still be a bad
candidate for this inverse. The test also bypasses a flat channel or
an echo that already fits at the chosen FFT start. This is a
two-tap model with pre-aligned timing, not live receiver integration
or evidence from real copper.

**Two reflections at fractional delays.** Run `python3 gdmt_multipath.py`
for the 520-sample receiver filter, or add `--span 1024` for a longer
control. The fixture and estimator use different interpolation lengths.
The receiver fits direct and two delayed paths from the first half of
noisy C-MEDLEY, then scores on the unused half. The fit, not the injected
channel, drives equalization on independent 64-QAM payload. Both tests
use the standard 32-sample transmitted cyclic prefix.

| Simulated reflection delays | Fitted delays | FEQ only | 520-sample span | 1,024-sample span |
| --- | --- | ---: | ---: | ---: |
| 48.37, 93.68 | 48.38, 93.68 | 885 | 9 | 0 |
| 64.61, 107.23 | 64.60, 107.22 | 1,651 | 465 | 0 |

Values in the last three columns are wrong QAM points out of 8,576 per
case, at noise RMS 0.2 in uncalibrated digital units. At noise RMS 0.6
with the longer filter, 66 and 141 points were still wrong respectively;
echo removal does not remove receiver noise. The longer filter
uses 452 and 905 nonzero coefficients respectively. At 2.208 MS/s
the denser case costs about two billion multiply-accumulates per second
if implemented directly. That is an offline control, not a practical default. The compact next experiment
is to design a filter that concentrates energy inside the cyclic prefix
subject to a coefficient budget and noise penalty, rather than trying
to invert the entire echo tail. A real receiver still needs to acquire
timing and deal with delay spreads the two-reflection model cannot fit.

## 4. Make the first live bit-swap test distinguish swap from retrain

The current narrowband regression exercises **initial bit allocation**.
A live swap test needs interference to change **after** Showtime. The
Broadband Forum's TR-067 §8.1.1 does exactly this: it starts with a weak
disturber, chooses a loaded data bin (70–100 in its downstream test), then
raises interference after the baseline is recorded. It checks that loading
moves without changing the net rate or forcing a retrain.

**Bench check:** pick a loaded tone other than the pilot, and record the
before/after maps, rate, link uptime and payload errors. Verify that both
ends apply the new allocation on the same superframe boundary. If uptime
resets, it retrained. If the maps change but the rate stays fixed, that is
consistent with a swap; an AOC trace is stronger evidence. A short-pair
test modelled on this procedure is not a TR-067 conformance test.

## Capture order for the first real peer

1. **Stock modem ↔ stock DSLAM, clean isolated pair.** Force G.dmt Annex A
   if both units allow it. Record the mode they actually negotiate, firmware,
   upstream/downstream rates and available per-tone data. Repeat on fresh
   starts and record whether ATM data flows, not just whether DSL syncs.
2. **Passively capture startup on the same pair.** Use an isolated,
   high-impedance differential measurement so the fixture does not change
   the loop. For full downstream G.dmt, use an anti-aliased sample rate
   comfortably above 2.208 MS/s. Save raw samples, actual sample rate and
   gain calibration. Mark G.hs close, first 276 kHz pilot, prefixed-symbol
   boundary and entry to Showtime separately.
3. **Replay captured samples before transmitting to the stock peer.**
   Compare known G.hs frames and training boundaries against the software
   receiver. One waveform interpreted by two independent receivers tells
   us more than two copies of our own bench agreeing.

## Source map

- [ITU-T G.992.1, July 1999](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en):
  §§7.12, 10.4.5.1, 10.5.1, 10.6.4, 11.2 and Annex A.3.
- [ITU-T G.996.1](https://www.itu.int/ITU-T/recommendations/rec.aspx?rec=G.996.1):
  copper loops and noise test models.
- [Broadband Forum TR-067 Issue 2](https://www.broadband-forum.org/pdfs/tr-067-2-0-0.pdf):
  §8.1.1 functional bit swap and Annex A loop tests.
- [UNH-IOL G.hs protocol analyzer](https://www.iol.unh.edu/sites/default/files/knowledgebase/dsl/An_ITU-T_G.994.1_Protocol_Analysis_Tool_For_ADSL.pdf):
  a real scope capture and offline protocol analysis method.
