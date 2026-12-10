# G.hs offline startup sequencer

Run `python3 ghs_startup.py` to show the remote and central endpoint traces.

The model covers the remote-initiated A43 duplex sequence of ITU-T
G.994.1 (06/99), section 11.1.1, through the first transaction boundary.
The demo passes classified signals between endpoints with a simulated delay.
The state machine uses a local watchdog and flag hold as bench policies.
See the [standards index](specs/README.md) for the exact edition and corrigendum.

## PCM-driven startup

Run `python3 ghs_pcm.py` for two endpoints negotiating G.dmt Annex A over
simulated PCM. To exercise delay, inversion, and noise, run
`python3 ghs_pcm.py --delay-samples 8534 --gain=-0.27 --noise 0.075`.
The receiver looks for the startup carriers and phase reversals, and
recognises repeated GALF/FLAG patterns without a supplied symbol phase.
Tests include asymmetrical paths, fractional-block delay, sign inversion,
noise, and an independently generated R-TONES-REQ waveform.

After startup, the remote sends CLR and the central responds with CL. The
remote acknowledges CL and sends MS for the selected Annex A options. The
central checks the selection against both capability lists and returns
ACK(1). Each modem acts on FCS-validated frames recovered from its PCM input.
Transmitters preserve DBPSK phase across idle flags and frame boundaries.

The remote then sends four GALFs and goes quiet. The central detects the
cleardown and finishes its flags before going quiet. The default mode uses
R-ACK2 training and ATM transport. The bench uses nominal sample clocks,
an eight-octet placeholder Vendor ID, and a single-frame Annex A profile.
It ends the simulation after cleardown, before G.992.1 training.

## Isolated waveform checks

`ghs.py generate` and `ghs.py inspect` accept `--signal` to choose a startup
signal. The isolated inspector requires an aligned sample offset. It
checks tone levels and phase reversals for tone vectors, or repeated
octets for GALF and FLAG vectors. The PCM receiver acquires startup
patterns from the simulated stream separately.

## Streaming G.hs frames and Annex A bitloading primitives

Run `python3 ghs_frames.py` to exercise startup followed by one CRC-checked
frame in each direction on the same PCM streams, with no phase reset.
This standalone test uses arbitrary frame payloads.

Run `python3 bitloading.py` for an example SNR-to-bits allocation. The codec
uses G.992.1 (07/99) §§10.8.13 and 10.9.14: 31 upstream values in C-B&G,
255 downstream values in R-B&G, each with four bit-count bits and twelve
Q3.9 gain bits. The allocator consumes supplied SNR; it does not yet measure
MEDLEY, control the power budget, serialize CRC5 or train a G.dmt link.

## First G.dmt training signals

Run `python3 gdmt_training.py` to negotiate Annex A, clear G.hs, and start a
separate 2.208 MS/s training epoch in the simulated channel. The R-ACK2 path
generates and detects the 276 kHz C-PILOT1, waits 128 symbols after detection
before sending R-REVERB1, and starts the central's 512-symbol timer when it
acquires the repeating upstream waveform. See G.992.1 §§10.4.1–2, 10.5.1–2,
A.3.4–5.

During that timer the central coherently averages R-REVERB1 on subcarriers
7–18 and selects the Annex A power cut-back (§10.4.5.1, A.3.1, Table A.1).
It then sends 512 symbols of C-REVERB1, built from the 511-bit PRD over
subcarriers 33–255 with the pilot at {+,+}, followed by 3072 symbols of
C-PILOT2 at the reduced level (§§10.4.5–6). The remote detects C-REVERB1,
measures its received PSD, and sends R-REVERB1 for 4096 symbols before going
to R-QUIET3 (§§10.5.2–3). The run stops at the C-ECT and R-QUIET3 boundaries.

Levels use a bench calibration: an R-REVERB1 tone is −38 dBm/Hz, and a
downstream tone at the C-PILOT1 digital level is −40 dBm/Hz. A unity path
gain is therefore a lossless loop, which puts 9.14 dBm on subcarriers 7–18
and selects the full −52 dBm/Hz cut-back. Subcarrier 33 as the downstream
lower edge is a bench FDM choice. The receiver assumes nominal clocks. The
bench does not perform loop-timing recovery, define C-ECT or R-ECT, train
equalizers, or reach Showtime.
