# Open ADSL bench

Open ADSL is a Python test bench for developing DSL modems.
It models both ends of a DSL link so you can run the handshake, inspect
training and check the recovered data without line hardware.

New to DSL? Start with the [xDSL wiki](docs/xdsl/README.md) to compare
[ADSL generations](docs/xdsl/adsl.md), [VDSL2 profiles](docs/xdsl/vdsl.md) and
[SHDSL](docs/xdsl/shdsl.md). See [how far ADSL can reach](docs/xdsl/loop-reach.md)
or [read a modem's line statistics](docs/xdsl/line-stats.md).

## Current status

| Area | What works today |
| --- | --- |
| **ADSL (G.dmt)** | G.hs negotiation and G.dmt training reach SHOWTIME in simulation, with byte-exact AAL5 packet transfers in both directions. Annex A is the default; [Annex B and C](specs/REGIONAL.md) are also exercised in the bench. |
| **ADSL2+ and VDSL2** | Simulated links run channel discovery, training, channel analysis and parameter exchange, then carry AAL5 (ADSL2+) or PTM (VDSL2) packets. Both can swap bits in SHOWTIME; ADSL2/2+ also has a single-path [seamless rate change](docs/xdsl/adsl-files.md#change-the-rate-without-retraining). The ADSL2/2+ file bench can start with [sampled G.hs](docs/xdsl/adsl-files.md#start-with-ghs); VDSL2 starts after it. |
| **SHDSL (G.991.2)** | [Symbol bench](docs/xdsl/shdsl-lab.md) sends one aligned activation frame and tests synchronous data over 16- or 32-TCPAM. Includes a programmable trellis, modulo precoder and Viterbi receiver, not a full startup sequence or copper link. |
| **Firmware research** | Original vendor firmware runs in emulators against the bench. Two [Metanoia VDSL2](docs/PLANET-METANOIA.md) DSP endpoints reach SHOWTIME, carry PTM and bit swap with each other. The [Nokia M1122](tools/nokia/README.md) runs its original PowerPC router and ARM modem firmware: G.hs/G.dmt training, native DSL status pages, ATM/AAL5, PPPoA and two-client NAPT. [Recovery tests](tools/nokia/README.md#routed-wan-bench-atmaal5) pass repeated modem retrains and separate PPP-only reestablishment with a new WAN address, with byte-exact traffic. The [D-Link DSL-502T](tools/ar7/README.md) line DSP (TI AR7) completes G.hs and G.dmt training with the bench's central-office peer, which reaches SHOWTIME at 7,616 kbit/s down and 1,120 kbit/s up. From a [cold reset](tools/ar7/README.md#cold-reset-to-sustained-showtime) it then carries error-free ATM cells both ways for 101 superframes, about 1.7 seconds of simulated line time, and the firmware [reports link-up](tools/ar7/README.md#link-up-report-to-the-router) to its host driver. The [whole modem](tools/ar7/README.md#whole-modem) runs too: its own Linux, ADSL driver, PPP client and web interface, with web traffic over the line. It [lowers its rate](tools/ar7/README.md#line-noise) as line noise rises, and links over [copper pairs](tools/ar7/README.md#copper-pair) up to 5.5 km long. A cold start takes [about a minute](tools/ar7/README.md#native-interpreter-core). The [Zyxel DSLAM replay](docs/ZYXEL-HOST-UPLOAD.md) verifies a host upload byte for byte. None of this is a hardware test. See the [firmware references](docs/FIRMWARE.md) and [verified downloads for older modems](docs/EARLY-ADSL-FIRMWARE.md#get-the-exact-firmware-inputs). |

**Live interoperability has not been verified.** The bench has not been
shown to sync with a commercial modem or DSLAM over copper. The
[hardware notes](docs/HARDWARE.md) distinguish OpenWrt reference measurements
from offline PCM replay. See the [clause matrix](specs/COVERAGE.md) for
standards coverage and limitations.

## Run the bench

The bench uses Python 3 and the standard library.

For a quick end-to-end file transfer through two simulated CAP RADSL modems:

```sh
python3 -m tools.radsl_link --loop 3000 --input README.md --output received.bin
cmp README.md received.bin
```

Add `--upload FILE --received-up OTHER_FILE` to send a second file in the
opposite direction at the same time. Add `--ppm 40` for a remote clock
running 40 parts per million fast from the first poll. The [link driver](tools/radsl_link.py)
checks both byte streams before writing. It runs entirely in simulation,
not on a physical phone line. See [timing and retries](docs/xdsl/radsl-stream.md).

Optional native kernels in Rust (`native/`) cover:
- the FFT, synthesis and spectrum, about fourteen times faster
- the VDSL2 bench's line noise, MEDLEY symbol synthesis, equalizer and
  SOC decisions
- fused uncoded QAM transmission (mapping, gain, synthesis and cyclic
  prefix) and reception (FFT, equalization and slicing)
- the trellis encoder and Viterbi decoder, Reed-Solomon encoding and
  error correction, and the CRC-8
- the shared G.992/G.993.2 scrambler and the VDSL2 convolutional
  interleaver and deinterleaver
- the MIPS32 processor that runs the DSL-502T's own Linux (native only)
- the C62x interpreter that runs the D-Link DSL-502T's DSP firmware, about
  ninety times faster
- the G.dmt bench's line noise (Python's `random.gauss`, same sequence) and
  its clocked receive sampling

A VDSL2 8b initialization drops from 86 s to under 6 s, the slowest G.dmt
fault scenarios from about a minute to 6–10 s, and the test suite from about
four minutes to just over one. The kernels give results identical to the
Python code, bit for bit. At load time `dmt.py` checks a test transform
against its own and falls back to Python if they differ, or if the library
has not been built. `OPEN_ADSL_NATIVE=0` turns
them off. Building needs only `cargo`; the crate has no dependencies.

```sh
cargo build --release --manifest-path native/Cargo.toml
```

`run_tests.py` runs the unit tests across all cores (about 3.5 minutes on
10 cores, against about 17 minutes for plain `unittest`). `--quick` leaves
out tests that took over 10 s in the previous run (about 40 s), and
`--durations N` lists the slowest tests.

```sh
python3 run_tests.py
python3 run_tests.py --quick
OPEN_ADSL_LONG_TESTS=1 python3 -m unittest test_gdmt_init.LineFaultTests
python3 ghs_startup.py
python3 ghs_pcm.py --delay-samples 8534 --gain=-0.27 --noise 0.075
python3 gdmt_training.py --gain=-0.27 --noise 0.05
python3 gdmt_init.py
python3 gdmt_init.py --annex B --superframes 4
python3 annex_c_bench.py --trellis
python3 annex_c_bench.py --stm --fext-only
python3 gdmt_init.py --r-ack1 --gain=-0.5 --reverse-gain 0.42 --noise 0.005
python3 gdmt_init.py --framing 1 --dual-latency --no-trellis
python3 gdmt_init.py --noise 0.001 --half-s
python3 gdmt_init.py --stm --ntr-ppm 30 --superframes 4
python3 gdmt_init.py --superframes 20 --eoc-read 6 --eoc-read 7
python3 gdmt_init.py --superframes 56 --interferer 100
python3 gdmt_init.py --superframes 16 --power-loss 7
python3 gdmt_init.py --superframes 310 --outage 2 350 --no-trellis
python3 gdmt_init.py --superframes 4 --reduced-next --mtpr
python3 gdmt_init.py --superframes 12 --clock-ppm 50
python3 gdmt_init.py --superframes 12 --clock-ppm 50 --clock-start showtime --no-clock-recovery
```

The startup sequencer shows the remote-initiated duplex exchange. The PCM
bench continues through capability exchange and mode selection. Both endpoints
report `G.dmt Annex A (R-ACK2, ATM)` under the default capabilities after
G.hs cleardown. Use `python3 ghs_pcm.py --startup-only` to stop at the first
transaction boundary. See the [startup notes](STARTUP.md) for the message flow
and channel assumptions.

### Transfer binary packets

Send a file in each direction over the simulated G.dmt link and verify
the recovered bytes. Repeat either file option to queue more packets.

```sh
python3 gdmt_init.py --aal5-down README.md --aal5-up atm.py --superframes 6
```

See [Sending binary packets over ATM](STARTUP.md#sending-binary-packets-over-atm)
for packet sizes, bearer selection and the Python API.

### Run an ADSL2+ physical layer

`adsl2plus_link.py` runs a G.992.5 Annex A physical layer on 1024-point
symbols (512 tones at 4.416 MS/s, 64-sample prefix) over a G.996.1 PIC
loop with white noise in dBm/Hz. Each receiver finds the far symbol
timing from samples, measures per-tone SNR, loads bits and decodes
random data, with or without the trellis code. It is a bench of its own
rather than G.992.3/5 initialization or framing; the module notes list
what it leaves out. The DMT numbers of each standard live in `phy.py`.

With `--framed N`, each direction carries N AAL5 packets in ATM cells
through the G.992.3 PMS-TC in `pmstc.py`: mux data frames with sync
octets, the CRC-8, scrambler, Reed-Solomon code and interleaver on one
latency path, and the overhead channel's indicator bits and MDLC
messages. `pmstc.py` also validates any configuration against
G.992.3 Table 7-8 and runs up to four latency paths and frame bearers.

```sh
python3 adsl2plus_link.py --metres 1000 --noise -130
python3 adsl2plus_link.py --metres 3000 --noise -125 --trellis
python3 adsl2plus_link.py --metres 1500 --noise -125 --framed 4
```

`adsl2_init.py` models G.992.5 initialization, following the G.992.3
state sequence as amended for ADSL2+, between an ATU-C and an ATU-R that
share only the two sampled lines. Channel discovery uses COMB signals
and exchanges C/R-MSG-FMT and C/R-MSG-PCB. During training the receivers
learn symbol timing and estimate the channel. They then measure SNR
with MEDLEY and exchange C/R-PARAMS carrying each receiver's bits,
gains, tone ordering, trellis choice and PMS-TC framing. Both ends enter
SHOWTIME and carry AAL5 packets with those parameters. Message formats
are in `adsl2_messages.py`. The default starts after G.994.1 and omits
line probing, echo-canceller training and power cutbacks.

```sh
python3 adsl2_init.py --metres 1500 --noise -125
python3 adsl2_init.py --metres 3000 --noise -125 --no-trellis --margin 8
```

For [bidirectional file transfer](docs/xdsl/adsl-files.md), the trained pair
keeps sending ATM cells and inserts a sync symbol after every 68 data
symbols. Both recovered files are verified before either output is written.

```sh
python3 -m tools.adsl_files --mode 2+ --metres 1500 \
  --input README.md --output /tmp/adsl-down \
  --upload adsl2_messages.py --received-up /tmp/adsl-up
cmp README.md /tmp/adsl-down && cmp adsl2_messages.py /tmp/adsl-up
```

Start with [G.994.1 negotiation on the same sampled lines](docs/xdsl/adsl-files.md#start-with-ghs).
`--ghs` uses the fixed ATM profile with uncoded loading and a central
mode preference; the normal trellis and SRA experiments start after G.hs.

```sh
python3 -m tools.adsl_files --ghs --mode 2+ --clock-ppm 55 --loop-timing \
  --input README.md --upload adsl2_messages.py
```

For [automatic fallback](docs/xdsl/adsl-files.md#automatic-mode-fallback), `--mode auto`
implies G.hs. It tries ADSL2+, ADSL2, then reach-extended Annex L modes 2 and 1,
stopping at the first two-way connection. Try a long simulated loop:

```sh
python3 -m tools.adsl_files --mode auto --metres 6100 --noise -140 --margin 12 \
  --input adsl2_clock.py --upload radsl.py
```

Run [independent ADSL2/2+ sample clocks](docs/xdsl/clock-recovery.md#adsl2-and-adsl2-two-free-running-clocks-or-a-steered-transmitter)
from channel discovery. With `--loop-timing`, the remote modem also steers
its transmitter, so the exchange measures the remaining clock error.

```sh
python3 -m tools.adsl_files --mode 2+ --clock-ppm 55
python3 -m tools.adsl_files --mode 2+ --clock-ppm 55 --loop-timing
```

Test [timing recovery and selective retransmission](docs/xdsl/adsl-files.md#recover-from-a-sample-slip)
or allow a cold retrain on the same weakened channel. These file-level
acknowledgements are experimental, not G.INP.

```sh
python3 -m tools.adsl_files --mode 2 --metres 3000 --slip -11 --reliable
python3 -m tools.adsl_files --mode 2 --metres 3000 --loss-db 8 --retrain
```

Change a live ADSL2/2+ connection without retraining. The first command
adds noise on one tone and lets the receiver move bits. The second asks
for 24 fewer bits per downstream data symbol and five fewer upstream.

```sh
python3 -m tools.adsl_files --mode 2 --bitswap --tone-noise 155 5 --upload adsl2_messages.py
python3 -m tools.adsl_files --mode 2+ --sra-down -24 --sra-up -5 --upload adsl2_messages.py
```

For [automatic rate changes](docs/xdsl/adsl-files.md#automatic-rate-changes-as-noise-rises-and-falls),
raise the simulated noise floor in each direction by 4.5 dB for 1,000 line
symbols. Use files of at least 100 KiB each to watch both rates recover.

```sh
python3 -m tools.adsl_files --mode 2 --metres 4000 --auto-sra --bitswap \
  --noise-rise 4.5 1000 --up-noise-rise 4.5 1000 --input down.bin --upload up.bin
```

### Run a VDSL2 physical layer

`vdsl2_link.py` runs the same bench on a G.993.2 profile and band plan
from `phy.g993_2`: 17a on 998ADE17 by default, with 8192-point symbols at
35.328 MS/s and three downstream and three upstream bands (US0 included).
Profiles 8a-8d, 12a, 12b, 17a and 30a, and band plans 998ADE17 and 997
are available.

With `--framed N`, each direction carries N Ethernet-sized packets in the
64/65-octet PTM-TC (`ptm_tc.py`) through the G.993.2 PMS-TC
(`vdsl2_pmstc.py`): mux data frames with the OH frame (CRC, Syncbyte,
indicator bits, NTR and HDLC eoc messages), the scrambler, Reed-Solomon
code and the I x D convolutional interleaver on one latency path, with
framing checked against Table 9-8 and the clause 9 rules. The module
notes list what they leave out.

```sh
python3 vdsl2_link.py --metres 500
python3 vdsl2_link.py --profile 8b --metres 1000 --trellis
python3 vdsl2_link.py --profile 12a --plan 997 --no-us0
python3 vdsl2_link.py --framed 30
```

`vdsl2_init.py` runs G.993.2 channel discovery, training, and channel
analysis and exchange between a VTU-O and a VTU-R that share only the two
lines.

Channel discovery works like this:
- The VTU-R finds the O-P-CHANNEL DISCOVERY 1 onset and locks symbol
  timing and its equalizer on the repeated idle symbols.
- It reads O-SIGNATURE, sent in AR mode on the special operations channel
  (`vdsl2_soc.py`).
- It estimates the electrical length from the received level, applies
  upstream power back-off and sends R-MSG 1.
- Each side measures SNR on PERIODIC 1.
- O-UPDATE, R-UPDATE, O-PRM and R-PRM, in RQ mode, settle the usable
  subcarriers (the MEDLEY sets) and correct the timing advance, so
  upstream symbols reach the VTU-O on its own symbol grid.

Training works like this:
- Each receiver retrains its equalizer at the MEDLEY reference PSD on the
  known O-P-TRAINING 1 and R-P-TRAINING 1 symbols.
- SYNCHRO 4 starts the TEQ, echo-canceller and PERIODIC 2 stages, whose
  lengths come from O-PRM and R-PRM. The VTU-O measures the upstream
  timing error on R-P-PERIODIC 2.
- R-TA_UPDATE, O-TA_UPDATE and R-ACK correct the timing advance and set
  the SOC octets per MEDLEY symbol. SYNCHRO 5 then starts channel analysis.

In channel analysis, O-P-MEDLEY and R-P-MEDLEY carry the SOC in RQ mode at
two octets a symbol, with segmentation, ACK-SEG and repeat requests. The SOC
checks message indices and segment order; in RQ mode only ACK-SEG advances an
intermediate segment (G.993.2 §§12.2.2 and 12.2.6). Over it go O-MSG 1,
R-MSG 2, O-TPS, R-TPS-ACK, O-PMS, R-PMS, O-PMD and R-PMD. All
messages use their clause 12 field layouts (`vdsl2_messages.py`). Each
receiver estimates SNR on MEDLEY and sends its bits, gains, tone ordering,
trellis choice and framing. O-P-SYNCHRO 6 and R-P-SYNCHRO 6 then start
SHOWTIME, which carries PTM packets with those settings in superframes of
256 data symbols and a sync symbol. Zero-bit subcarriers carry the monitor
PRBS, and the VTU-O sends the VTU-R's chosen pilot tone. Each phase aborts
after 10 s, and a receiver aborts after 250 ms of unexpected silence.

In showtime each receiver measures per-subcarrier SNR from its decisions
(`vdsl2_olr.py`):
- When a loaded subcarrier falls 3 dB below the target margin, the
  receiver plans a bit swap. Bits move off the worst subcarriers onto the
  ones with the most margin to spare, keeping the data rate L unchanged.
- It sends an OLR Request Type 1 over the eoc at high priority, and sends
  it again if nothing answers within 400 ms.
- The far transmitter replies with Defer Type 1 and a reason code, or
  acknowledges with a Syncflag (an inverted sync frame).
- Both ends switch tables at symbol 9 of the next superframe.

`--interferer TONE DB` adds a downstream sinusoid in showtime to drive this.
With `--no-trellis`, the fused QAM transmitter and receiver rebuild their
plans at symbol 9 without resetting the filler PRBS or packet framer.
`--unfused-showtime` keeps the separate uncoded processing stages for
comparison. SRA, SOS and segmented requests are not modelled.

G.994.1 and the lineprobe are not modelled. Neither are TEQ filters and
echo cancellers: the bench line has no inter-symbol interference or echo.
Profile 8b takes about a minute and a half in Python, mostly sending the
5.6 KB R-PMD at two octets a symbol, and under 6 s with the native kernels.
12a and 17a take several minutes in Python, and about 7 s native. `--upbo A B` sets the
reference PSD for upstream power back-off.

```sh
python3 vdsl2_init.py --metres 500
python3 vdsl2_init.py --metres 1200 --upbo 53 16.2
python3 vdsl2_init.py --profile 12a --metres 800 --no-trellis --margin 8
python3 vdsl2_init.py --profile 17a --no-trellis --interferer 1500.5 35 --superframes 8
```

### Run the SHDSL symbol bench

```sh
python3 shdsl.py --kbps 2048 --levels 16
python3 shdsl.py --kbps 2048 --levels 32
python3 shdsl.py --kbps 5696 --levels 32 --sender R --noise .01
```

Compare nearest-level mistakes with payload errors after sequence decoding
and descrambling. The [experiment guide](docs/xdsl/shdsl-lab.md) explains
why three frames give only two CRC checks and what `--no-precoder` changes.

### Generate and inspect WAV vectors

`r` is the remote endpoint and `c` is the central endpoint. With no
`--signal`, the startup vector defaults to R-TONES-REQ for `r` and C-TONES
for `c`. The other choices are R-TONE1, C-GALF1, R-FLAG1, and C-FLAG1.

```sh
python3 ghs.py generate r /tmp/ghs-r.wav
python3 ghs.py inspect r /tmp/ghs-r.wav
python3 ghs.py generate c /tmp/ghs-galf.wav --signal C-GALF1
python3 ghs.py inspect c /tmp/ghs-galf.wav --signal C-GALF1
python3 ghs.py encode c /tmp/ghs-frame.wav --hex 7e7d1234
python3 ghs.py decode c /tmp/ghs-frame.wav
```

The final command prints `7e7d1234`. WAV vectors use mono signed 16-bit PCM
at 1,104,000 samples/s and uncalibrated levels. They are intended for offline
analysis. The WAV receiver starts at sample zero by default and accepts a
known onset via `--offset`. Isolated DBPSK vectors include a bench reference
symbol so each can be decoded independently.

## ITU-T specifications

[Interesting ADSL facts](docs/ADSL-FACTS.md) compares one G.dmt tone with
V.34 and explains the constellation, symbol timing and trellis coding.
[G.dmt bench notes](docs/ADSL-BENCH-NOTES.md) describe the offline echo and
multipath experiments and show how to reproduce them.

The [standards index](specs/README.md) provides official PDFs, edition
details, and a guide to the sections used by the bench. To download and
verify the collection locally, run `sh specs/fetch.sh`. Use
`sh specs/fetch.sh --check` to verify an existing copy.

`gdmt_init.py` runs the whole G.992.1 initialization after G.hs:
transceiver training, channel analysis and exchange, ending when both ends
enter SHOWTIME with agreed rates and bits-and-gains tables. See the
[startup notes](STARTUP.md#channel-analysis-and-exchange) for details.

In SHOWTIME both ends carry ATM cells over the G.992.1 data path in
`gdmt_data.py`, `trellis.py`, `rs.py` and `atm.py`. The path covers
framing structures 0-3, fast, interleaved and dual-latency buffers,
superframe CRC-8, scrambling, Reed-Solomon coding, convolutional
interleaving, tone ordering, Wei's trellis code with Viterbi decoding, and
the constellation encoder. Each receiver demodulates the first superframes and
reports RS corrections, CRC and HEC errors and lost or damaged cells. See
[SHOWTIME data path](STARTUP.md#showtime-data-path).

With STM selected in G.hs, `stm.py` carries byte streams on free-running
clocks instead of cells, adding and deleting bytes through the AEX and LEX
bytes under synchronization control. See [STM transport](STARTUP.md#stm-transport).

SHOWTIME maintenance is in `oam.py`, `maintenance.py` and `performance.py`. Each end sends
live indicator bits and counts near-end and far-end anomalies and defects
(FEC, CRC, HEC, NCD, LOS, SEF/RDI, LCD). The ATU-C runs EOC procedures
against the ATU-R registers. The CRC-corruption commands, dying gasp and
clear-EOC data also cross the EOC. Over the AOC, a receiver that sees a tone lose margin
requests a bit swap, and both ends switch tables on the acknowledged
superframe. G.992.1 §9.4 defers failures and performance counters to
G.997.1, so each end also keeps those: LOS/LOF/LPR-FE and NCD/LCD failures,
plus ES, SES, UAS and the channel and cell counters, near-end and far-end.
See [SHOWTIME maintenance](STARTUP.md#showtime-maintenance).

## Implementation roadmap

1. Extend the G.hs receiver to recover from damaged transactions.
2. Verify the data path and maintenance with an independent peer.
3. Model loop timing, non-flat loops and per-direction noise in dBm/Hz.

Current verification covers offline G.hs startup, streaming frames, Annex A
mode selection, and G.992.1 Annex A initialization through C-SHOWTIME and
R-SHOWTIME for both the R-ACK1 and R-ACK2 sequences. That includes power
cut-back, cyclic-prefix alignment, every control message and its CRC, MEDLEY
SNR estimation, rate adaptation, and the resets that CRC errors, timeouts
and failed options cause. It also covers error-free ATM cell delivery in
both directions in SHOWTIME, with the constellations checked against
Figures 7-17 to 7-20 and the trellis encoder against Figure 7-16 and
Table 7-11. Delivery is checked for every framing structure, for
fast-only and dual-latency options, and with trellis coding on and off.
In SHOWTIME the tests also cover RS codewords that span S = 2 to 16
symbols, S = 1/2 above 8 Mbit/s with every Table 7-9 dummy-byte case,
STM transport with synchronization control (a DS1 in AS0, offset clocks,
16 kbit/s C-channels) and NTR transport, near-end ATN and SNR margin with REQTPU and SLFTST, EOC register reads and writes, CRC
corruption reported as far-end FEBE and as errored seconds at both ends,
a dying gasp followed by LOS and SEF, G.997.1 failure timing and
retroactive unavailable time, and a bit swap that moves bits off an interfered tone without errors.
