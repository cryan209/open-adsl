# G.992.1 regional profiles

Use the 06/1999 edition and its two corrigenda listed in the
[specification index](README.md). All sample tests use simulated links.

## G.994.1 and Annex B

Run from the repository root with Python 3.

```sh
python3 ghs_pcm.py --annex B --clock-ppm 50
python3 ghs_pcm.py --annex C --startup-only
python3 ghs_pcm.py --remote-modes CBA --central-modes AB
python3 adsl_link.py --remote-modes CBA --central-modes AB
python3 gdmt_init.py --annex B --aal5-up annex_b.py --superframes 4
```

With `--annex`, both peers offer one annex. G.hs negotiates the training
and transport options using A43, B43 or C43 and the corresponding SPar.

With `--remote-modes` and `--central-modes`, each peer offers several
annexes, the remote's in order of preference. Each peer modulates the
carrier sets of every annex it offers with the same bits (G.994.1 §6.2).
Each receiver records which of the peer's carrier sets are present.
CL and CLR set one SPar(1) bit per annex, each followed by its own Par(2)
block. Receivers skip the Par(2) blocks of modes they do not implement,
such as G.992.2. The remote selects the first annex in its list that both
CL and CLR offer and whose downstream carrier set it heard. That last
condition is a bench choice. If the peers share no carrier set, neither
detects the other and G.hs times out.

`python3 adsl_link.py --remote-modes CBA --central-modes AB` continues
from that G.hs session to SHOWTIME. `gdmt_init.py` initializes Annex A
or B and `annex_c_bench.py` initializes Annex C. One AAL5 packet is
checked in each direction. The bench CLIs still take a single `--annex`.
Annex D restarts in `gdmt_init.py` repeat the discovery with the same
modes.

Annex B runs through the shared initialization state machines. The FDM
profile uses upstream bins 33–63, downstream bins 65–255 and pilot 96.
The upstream 128-point waveform uses ideal 4× interpolation. B.3.3 power
estimation uses bins 36–47. For the low power rows the implementation
follows Table B.5's thresholds, including the steps below 3 dBm despite
the introductory text. The negotiation codec supports permission for
upstream bins 1–32. The bench leaves them unused. The mask checker supports
both 2B1Q and 4B3T. ISDN coexistence on physical equipment is unverified.

## Annex C

```sh
python3 annex_c_bench.py --trellis --full-medley --delays 8534 3151
python3 annex_c_bench.py --fext-only --pause-prbs --stm
python3 annex_c_bench.py --hyperframes 14 --eoc-read 6
python3 annex_c_bench.py --continuous --r-ack1 --clock-ppm=-50
python3 annex_c_bench.py --turnaround 13 --processing 500 700
python3 annex_c_bench.py --fault R-RATES2 --retries 1
python3 -m unittest test_annex_c test_annex_b
```

The C43 exchange selects dual bitmapping by default. The remote advertises
both modes and the central end can request FEXT-only. The default R-ACK2 path keeps the pilot on.
`--r-ack1` selects C-PILOT1A and the C-QUIET3A and C-QUIET5 intervals
in Figure C.21. A48 supplies
sliding-window phase. REVERB onset and phase slope resolve delays of
0–16,383 samples independently in each direction. Repeated
training intervals are compressed. MEDLEY samples 345 symbols by default
and 49,152 with `--full-medley`. The receiver evaluates both Corrigendum 2
PRBS policies. `--pause-prbs` changes the transmitter policy.

### Training and exchange timing

Use `--missed-pilot N` to start detection partway through C-PILOT1.
The recovered A48 phase determines how many symbols the remote waits
before entering R-REVERB1 at NSWF zero. The receiver checks both pilot carriers and requires coherent REVERB
energy across FEXT observations. Both coherence thresholds are bench
choices. The two endpoints then process the final unprefixed blocks one
slot at a time. Two inverted FEXT observations after a REVERB baseline
confirm C-SEGUE1. R-SEGUE1 starts on the next eligible slot and lasts
5–14 symbols. Its duration plus R-REVERB2 stays at 3,648 symbols.
`--turnaround` adds remote processing delay in unprefixed symbol periods.
A missed deadline ends that attempt.

`--processing CENTRAL REMOTE` sets minimum exchange response times in
prefixed symbols. The scheduler selects the earliest response that meets
both the peer message completion constraint and the local REVERB duration
in Figures C.21–C.22. Times refer to aligned symbol clocks after sample
delay recovery. They exclude the cost of running Python. The report gives
the number of prefixed exchange symbols before each end enters SHOWTIME.

`--fault` flips one bit of the named control message after CRC generation
on the first attempt. The receiver checks each message separately.
`--retries` allows a bounded number of fresh G.hs negotiations after a
handshake timeout, training error or message error. The default is zero. The report records previous
failures under `initialization_resets`. Retry boundaries discard training
and negotiation state. The bench does not simulate the intervening silent
interval or carry a time-varying channel across retries.

### SHOWTIME

Each hyperframe carries 340 frames and five sync symbols. Inverse sync
occurs at zero-based indices 275 downstream and 68 upstream. Separate
FEXT and NEXT measurements drive the two bits-and-gains tables. The rate
converter removes fast padding per subframe and interleaved padding over
the hyperframe. `buffer_delay` reports calculated extra buffering in ms
for active payload paths under C.4.1.2 and C.4.2.2. This excludes
serialization, FEC, interleaving and propagation. The simulation batches
both directions by hyperframe and cannot establish real-time latency.

C-SHOWTIME begins before R-SHOWTIME. The bench transmits and decodes
the initial downstream hyperframes while the upstream is completing
initialization. `--hyperframes` counts the subsequent bidirectional
hyperframes. The report includes the actual `showtime_superframes` in
each direction. Bit swap ACK counters use the transmitting direction's
clock. After two failed retries the C bench raises a reset and ends the
run. Initialization retries apply only before SHOWTIME.

The bench selects interleaved AS0 and LS0. ATM uses framing mode 3 and
verifies AAL5 packets in order. Repeat either file flag for multiple
packets and allow sufficient hyperframes for framing and interleaving.
STM uses mode 0 with deterministic byte streams. Each channel reports
received bytes and errors. The C.8 test sends a bitmap-specific swap
over AOC and checks application by both peers at SPF#0 while reading
an EOC register. The ATU-R exposes the Table 9-3 register bank. Repeat
`--eoc-read` for multiple reads. Each protocol exchange waits for repeated
responses, so a read can span many hyperframes. The upstream report lists
completed reads and the CLI exits with an error if any are outstanding.

### Clocks and sample coverage

`--clock-ppm` models an ATU-R oscillator offset of up to ±100 ppm.
Each receiver starts with its own C43 estimate. The remote latches
its ADC period correction onto the DAC before R-REVERB1. The central
receiver reports the residual upstream offset after this trim.
Digital phase and period
corrections carry over between sampled blocks. Known training patterns,
decoded control fields, MEDLEY correlations and FEXT data decisions and
sync symbols provide feedback. Before long quiet intervals the loop averages
the accumulated phase and period adjustments over recent observations.
With `--continuous --tx-phase N`, the remote uses up to 511 extra quiet
samples to align the transmitter to the recovered frame grid in R-QUIET3.
The phase argument is the initial transmit offset in samples, 0–511.
The report includes the G.hs seed, estimated offset, peak timing error,
sample displacement and observation count.

The default run shortens repeated intervals. `--continuous` includes
the remaining REVERB, pilot, ECT and quiet blocks and all 49,152 MEDLEY
symbols. FDM uses silent ECT. The receiver checks the sample totals from
C-PILOT1 and R-REVERB1 respectively. Each validated response event
releases the next local REVERB wait using the estimated arrival delay.
`responses` records the received message, arrival slot, response and
transmit slot. Both directions use their own symbol counters.

This is an event-driven simulation. The paths are processed in blocks,
with fixed gain, two noise levels and symbol-aligned state deadlines.
The bench assumes a shared TTR epoch following pilot lock and a fixed
frequency offset. It does not emulate an arbitrary free-running ADC
stream or a live full-duplex line port.
Annex D restart during C SHOWTIME and physical interoperability remain
open. See [hardware tests and capture format](../docs/HARDWARE.md).

## Instrument readings

`python3 measured.py manifest.json` accepts one test condition per file.
Use the [spectrum fixtures](../test_spectrum_readings.py) and
[splitter fixtures](../test_splitter_readings.py) as field examples.
Generate synthetic JSON examples from the repository root with

```sh
python3 -c 'import json, test_spectrum_readings as t; print(json.dumps(t.readings("B", "R"), indent=2))'
python3 -c 'import json, test_splitter_readings as t; print(json.dumps(t.fixture(), indent=2))'
```

Frequency keys are in Hz. Supply band endpoints and all measured interior
points. The checks evaluate supplied samples only. The operator must cover
the required sweep density, termination, bias, bandwidth and calibration.

- `PSD` takes peak and average dBm/Hz, aggregate dBm, group delay in
  microseconds and 1 MHz window power in dBm keyed by start frequency.
  Include readings through 11.04 MHz. For Annex B include ISDN-port PSD
  through 80 kHz for 2B1Q or 90 kHz for 4B3T. For A and C include voice
  power in dBrn. C downstream requires the `reduced_next` flag.
- `E.2.3.1.6` takes positive second- and third-order rejection in dB.
  `E.2.3.2.2` takes calibrated one-port balance with the line card.
- `E.2.1.7` takes a metallic loop tester's signature readings in µA,
  keyed by tip-to-ring volts (ring relative to tip, negative in normal
  working). The CO signature takes `dc_ua`. The remote signature also
  takes `ac_peak_ua` at `ac_hz`, keyed by peak volts. Each reading must
  fall within the Figure E.5 tolerances, plus or minus 1 µA, and at least
  one reading must put the signature into conduction.
- `E.4` checks Japanese splitter or integrated equipment readings at
  either end. The modem-only configuration checks capacitance only.

These examples exercise the checker. Physical measurements remain outstanding.
