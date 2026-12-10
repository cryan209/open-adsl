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

## G.dmt transceiver training

Run `python3 gdmt_training.py` to negotiate Annex A, clear G.hs, and run
G.992.1 transceiver training (§§10.4–10.5) in a separate 2.208 MS/s epoch.
The R-ACK2 path generates and detects the 276 kHz C-PILOT1, waits 128
symbols after detection before sending R-REVERB1, and starts the central's
512-symbol timer when it acquires the repeating upstream waveform
(§§10.4.1–2, 10.5.1–2, A.3.4–5).

During that timer the central coherently averages R-REVERB1 on subcarriers
7–18 and selects the Annex A power cut-back (§10.4.5.1, A.3.1, Table A.1).
Every later downstream signal uses that level. From then on, each side
follows a fixed schedule counted from its own synchronization point: the
central from its timer, the remote from the first R-REVERB1 symbol.

| Symbols | ATU-C | ATU-R |
| --- | --- | --- |
| 0–512 | C-PILOT1 tail | R-REVERB1 |
| 512–1024 | C-REVERB1 | R-REVERB1 |
| 1024–4096 | C-PILOT2 | R-REVERB1 |
| 4096–4608 | C-ECT (pilot only) | R-QUIET3 |
| 4608–6144 | C-REVERB2 | R-QUIET3 |
| 6144–6656 | C-PILOT3 | R-ECT (quiet) |
| 6656–7680 | C-REVERB3 | R-REVERB2 |
| 7680–7690 | C-SEGUE1 | R-SEGUE1 |

C-REVERB signals use the 511-bit PRD on subcarriers 33–255 with the pilot
at {+,+}. SEGUE1 reverses every tone except the downstream pilot
(§§10.6.1, 10.7.1). Each receiver keeps the REVERB tone vector it measured
and scores later blocks against it: +1 for REVERB, −1 for SEGUE and near 0
for silence or pilot. Each side reports the far SEGUE1 in the block where it
arrives. The run stops at the boundaries of C-RATES1 and R-REVERB3, the first
signals with a cyclic prefix.

Levels use a bench calibration: an R-REVERB1 tone is −38 dBm/Hz, and a
downstream tone at the C-PILOT1 digital level is −40 dBm/Hz. A unity path
gain is therefore a lossless loop, which puts 9.14 dBm on subcarriers 7–18
and selects the full −52 dBm/Hz cut-back. Bench choices: subcarrier 33 as
the downstream lower edge, a pilot-only C-ECT, a quiet R-ECT, and a
1024-symbol R-REVERB2. Receivers assume nominal clocks. The bench does not
recover loop timing, shorten the last R-QUIET3 symbol for frame alignment,
or train equalizers.
