# G.hs offline startup sequencer

This guide follows the default Annex A path. See [regional profiles](specs/REGIONAL.md)
for B43, C43, Annex B initialization and the Annex C hyperframe bench.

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
R-ACK2 training and ATM transport. The bench uses nominal clocks by default,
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
Q3.9 gain bits. Run on its own, the allocator consumes a supplied SNR and an
optional tone budget. During training, `gdmt_init.py` measures SNR from MEDLEY
(`MedleyMeter`) and sends the resulting tables with C-CRC5 and R-CRC5. See
[Channel analysis and exchange](#channel-analysis-and-exchange).

## G.dmt transceiver training

Run `python3 gdmt_training.py` to negotiate Annex A, clear G.hs, and run
G.992.1 transceiver training (§§10.4–10.5) in a separate 2.208 MS/s epoch.
It stops where the cyclic prefix starts; `gdmt_init.py` continues to
SHOWTIME. The R-ACK2 path generates and detects the 276 kHz C-PILOT1, waits 128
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
1024-symbol R-REVERB2. The bench does not shorten the last R-QUIET3 symbol
for frame alignment.

With R-ACK1 (§§10.4.3–4) the ATU-C sends C-PILOT1A, which can last at most
4000 symbols. It goes to C-QUIET3A on the symbol after it acquires R-REVERB1
and sends C-REVERB1 512 symbols after acquisition. It then sends C-QUIET5
instead of C-PILOT3. To select it, run `python3 gdmt_init.py --r-ack1`. The
remote then offers only R-ACK1 in CLR, while CL always offers both
sequences.

## Channel analysis and exchange

Run `python3 gdmt_init.py` for the full initialization (§§10.6–10.9). Each
transceiver is an independent pair of state machines. The transmitter
emits one DMT symbol at a time. The receiver reads its own sample stream
and sets its own framing. A small event scheduler interleaves the four
machines in sample time. The paths carry only waveforms, so neither side
reads the other's state.

**Symbol alignment.** Before the prefix, each receiver reads 512-sample
blocks on its own grid. From its REVERB tone mean, M_k = c_k·S_k·e^(−j2πkd/N),
it takes the far symbol boundary d from the phase slope across adjacent
tones. Removing that slope gives a one-tap equalizer for each tone. The
scores of the two blocks around the SEGUE1 reversal place it within about
a quarter of a block. The boundary then fixes it to the sample. From the
first prefixed symbol, the receiver reads 544-sample symbols and starts its
DFT window 16 samples into the prefix. It uses the same rounded boundary
for framing and equalization. A rounding error therefore leaves only a
window offset within the prefix, which costs nothing.

**Signalling methods.** C-RATES1 through C-CRC2 (1072 symbols) and R-RATES1
through R-CRC2 (464 symbols) send one bit per symbol: REVERB for 0 and
SEGUE for 1. The receiver correlates each window with the REVERB waveform it
expects. Every later message sends eight bits per symbol, two on each of
four carriers, with the same bits repeated on backup carriers. Annex A uses
subcarriers 43 and 91 downstream and 10 and 20 upstream (A.3.8, A.3.9). The
receiver combines each carrier with its backup in proportion to tone power.
Messages go least significant bit first. The CRC is c(D) = a(D)·D¹⁶ mod
(D¹⁶ + D¹² + D⁵ + 1), with the first bit sent as the highest-order term.

**Sequence.** The bench follows Figures 10-5 and 10-6:

| ATU-C | ATU-R |
| --- | --- |
| C-RATES1, C-CRC1, C-MSG1, C-CRC2 | R-REVERB3 until C-CRC2, then 20 more symbols |
| C-MEDLEY (16384) | R-SEGUE2, R-RATES1, R-CRC1, R-MSG1, R-CRC2 |
| C-REVERB4 until R-CRC-RA2, then 80 more symbols (≤ 6000) | R-MEDLEY (16384), R-REVERB4 (128), R-SEGUE3 |
| | R-MSG-RA, R-CRC-RA1, R-RATES-RA, R-CRC-RA2 |
| C-SEGUE2, C-RATES-RA, C-CRC-RA1, C-MSG-RA, C-CRC-RA2 | R-REVERB-RA until C-CRC-RA2, then 64 more symbols |
| C-REVERB-RA until R-CRC4, then 80 more symbols | R-SEGUE-RA, R-MSG2, R-CRC3, R-RATES2, R-CRC4 |
| C-SEGUE-RA, C-MSG2, C-CRC3, C-RATES2, C-CRC4, C-B&G, C-CRC5 | R-REVERB5 until C-CRC5, then 64 more symbols |
| C-REVERB5 until R-CRC5 | R-SEGUE4, R-B&G (510), R-CRC5 |
| C-SEGUE3, C-SHOWTIME | R-REVERB6 until all ten C-SEGUE3 symbols, then R-SEGUE5, R-SHOWTIME |

The MEDLEY data continues the PRD or PRU stream from symbol to symbol. Each
receiver knows the sequence. It uses the first 512 MEDLEY symbols to
estimate the gain and noise on every tone. From those it gets SNR, total
received power and loop attenuation: 12.5 dBm upstream and 20.3 − 2·nPCB dBm
downstream, less the received power (A.3.2, A.3.3). Bmax counts the bits
the SNR supports at a 9.8 dB gap plus the required margin. A tone carries
either no bits or 2 to Nmax bits (§7.9.1). With trellis coding the gap is
3 dB smaller, and the table also carries ⌈ncloaded/2⌉ + 4 coded bits
(§10.9.2.8). Bmax counts them, and R-MSG-RA reports 3 dB of coding gain.

**Rates.** The ATU-C offers four C-RATES1 options. By default each carries
AS0 downstream and LS0 upstream in the interleaved buffer with S = 1;
`option(..., fast=True)` and `dual()` build fast-buffer and dual-latency
options. The framing structure is the lower of the C-MSG1 and R-MSG1 values
(§10.6.4.4). Trellis coding is used when both messages set bit 17. An
option is only chosen if it fits that structure (structure 3 has no dual
latency) and R-MSG1 bits 13 and 12 allow its dual latency. R-RATES-RA
names the fastest option that the measured downstream Bmax supports.
C-RATES-RA then offers 100%, 87.5%, 75% and 50% of both Bmax values, with
the channel split of the first usable C-RATES1 option. RS
parity drops when it would take more than a quarter of a small symbol.
R-RATES2 picks the downstream option and C-RATES2 adds the upstream one. The
B&G tables carry exactly the selected bit counts: start from the full
allocation and remove bits from the tones with the least SNR to spare. The
downstream pilot entry is b = 0 and g = gsync. Each receiver checks the
table it gets against the agreed rate and its constellation limits.

**Resets.** A CRC or syntax error, a timeout in a REVERB wait, or a failed
rate selection sends the transceiver to C-SILENT1 or R-SILENT0 (§10.1.4). It
then goes silent and the far end times out. Tests inject single-bit faults
with `Profile(faults={"R-B&G"})`. The simulation ends when both ends are in
SHOWTIME or have reset.

Bench choices and limits:

- Upstream signals use the 2.208 MS/s grid with a 32-sample prefix. This
  equals the 64-point IDFT with a 4-sample prefix followed by ideal
  interpolation.
- Noise is white and given in digital units. Upstream tones are about
  21 dB smaller in those units, so the same `--noise` costs upstream SNR
  roughly 19 dB more than downstream.
- The bench has no S > 1, S = 1/2, 16 kbit/s C-channel, synchronization
  control (AEX and LEX bytes always idle) or fine gain adjustment. After C-SEGUE3 and R-SEGUE5 both ends send SHOWTIME data
  symbols (see below).
- The text of G.992.1 (06/99) has two inconsistencies. A.2.3 starts the
  upstream prefix at "C-REVERB3", but the bench follows §10.7.2 and starts
  it at R-REVERB3. Table 10-9 puts NTR at R-MSG1 bit 11, while §10.7.6.5
  says bit 4. The bench sends 0 in both positions.

## SHOWTIME data path

After C-SEGUE3 and R-SEGUE5 each transmitter sends superframes: data frames
0 to 67, then a synchronization symbol (§7.4.1.1). By default every bearer channel
with bytes in the selected option carries its own numbered ATM cell
stream, in the fast buffer, the interleaved buffer or both (dual latency).
The interleaved buffer may span S = 1, 2, 4, 8 or 16 symbols per RS
codeword, or use S = 1/2 downstream. Each step is in `gdmt_data.py` unless noted:

| Step | Spec | Bench |
| --- | --- | --- |
| Buffers | §7.4.1.2, eqs. 7-1 to 7-10 | KF = fast byte + bearer bytes + AEX + LEX and KI likewise, with AEX and LEX only in structures 0 and 1 (full overhead). Structures 0-2 always send both the fast and sync bytes; structure 3 sends only the used buffer. The fast buffer is RS coded but not interleaved. |
| Overhead bytes, structures 0-2 | Figure 7-6, Tables 7-4 and 7-5 | Fast byte: CRC in frame 0, indicator bits in frames 1, 34 and 35, and EOC message halves in the other even/odd frame pairs ("no sync action" `00001100` when there is no message). Sync byte: CRC in frame 0, then AOC (structure 2), or `00001101` with the LEX byte carrying AOC (structures 0 and 1). Structures 0 and 1 share one layout. |
| Merged overhead byte, structure 3 | Table 7-6 | Frame 0 carries the CRC. Frames 1, 34 and 35 carry indicator bits. Frames 4n+2 and 4n+3 carry EOC. Frames 4n and 4n+1 carry AOC. |
| CRC-8 | §7.4.1.5 | G(D) = D^8+D^4+D^3+D^2+1 over the previous superframe of each buffer, sent in frame 0 with crc_i in bit i. |
| Scrambler | §7.5 | d'n = dn ⊕ d'n-18 ⊕ d'n-23, LSB first, continuous across frames. |
| Reed-Solomon | §7.6.1 | `rs.py`: GF(256) from x^8+x^4+x^3+x^2+1, roots α^0..α^(R-1). Corrects up to R/2 byte errors. |
| S > 1 | §7.4.1.2.2, eq. 7-7, Table 7-7 | One interleaved codeword holds S mux frames and RI = S × RSI parity bytes, so each symbol carries NI = (S·KI + RI)/S bytes. C-RATES and R-MSG-RA carry RSI, parity per symbol. The codeword closes only after its last mux frame, so the transmitter's FEC output starts with (S − 1)·NI fill bytes and the receiver drops them. Rate adaptation halves S while S·KI + RI would exceed 255. |
| S = 1/2 | §7.6.4, Table 7-9, C-RATES-RA, R-MSG1 bit 14 | Optional, downstream AS0 only. It is used when both `Profile.c_half_s` and R-MSG1 bit 14 allow it and KI + RI > 255. Each mux frame is split into two codewords, the first one byte longer when KI is odd, each with RI = RSI/2 parity bytes, so NI = KI + RSI < 511. Dummy bytes at the front bring both codewords to one odd interleaver width (no action, 1 + 1, 0 + 1 or 1 + 2), and the deinterleaver skips the same slots. C-RATES-RA codes S as 000000 with BI(AS0) bit 8 in RSI bit 7. On a clean loop the downstream rate rises from 7616 to 11424 kbit/s. |
| Interleaver | §7.6.3 | Byte i is delayed by (D-1)·i. A dummy byte is added when N is even. |
| Tone ordering | §7.7 | Fast bytes, then interleaved bytes, go LSB first to tones sorted by bit count, then by tone index. |
| Trellis code | §7.8.1-7.8.3 | `trellis.py`: Wei's 16-state 4-D code over pairs of ordered tones. A leading (0, y) pair is used when an odd number of tones is loaded, and the last two pairs return the encoder to state 0. The receiver is a 16-state Viterbi decoder. |
| Constellation | §§7.8.4, 7.9 | Even b, b = 3 (Figure 7-19), odd b > 3 (Table 7-12). Points are scaled to the MEDLEY 4-QAM power and by g_i. |
| ATM TC | §§7.2.3–7.2.4 | `atm.py`: HEC with the 0x55 coset, idle cells, x^43+1 payload scrambling, and HUNT/PRESYNC/SYNC delineation (ALPHA 7, DELTA 6). The ATU-C searches bit by bit in framing mode 0. All other receivers search by byte. A bad HEC drops the cell without correction. |

The downstream pilot (tone 64) keeps the fixed (+1, +1) point. The sync
symbol is the REVERB pattern without gain scaling (§7.10). Receivers
reuse the training FEQ, check `Profile.showtime_superframes` superframes
(default 3) and report the counts in `Result.downstream` and
`Result.upstream`. The receiver checks numbered cells as they arrive.
It counts sequence discontinuities (including a missing initial run) and
payload mismatches separately from RS, CRC and HEC errors. A gap counts
once regardless of its length. With no later cell, trailing loss is unknown.

Figure 7-14's wiring did not survive the text extraction. The bench uses
T0 = S1 ⊕ S3 ⊕ u1, T1 = S2 ⊕ u2, T2 = S0, T3 = S1 with u0 = S0. A search
over all linear state updates found that this is the only one that
reproduces both columns of the Figure 7-16 trellis diagram, given the
§7.8.2 zero-forcing rule (u1 = S1 ⊕ S3, u2 = S2). It also follows the
S2 → S1 → S3 → S0 delay chain drawn in Figure 7-14. On the same
constellations the Viterbi decoder gains about 5 dB over symbol-by-symbol
decisions. The bench credits 3 dB when loading bits.

### Sending binary packets over ATM

The optional `aal5.py` layer uses the [AAL5 CPCS format](https://www.rfc-editor.org/rfc/rfc2684#section-4).
Each packet occupies one or more 48-byte cell payloads. The final cell
carries the end marker in PTI. The receiver checks the length, CPI and
CRC-32 before delivering a packet. No PPP, LLC or IP header is added.

```sh
python3 gdmt_init.py --aal5-down README.md --aal5-down atm.py --aal5-up aal5.py --superframes 6
```

To exercise bit-level acquisition, add `--framing 0 --atm-up-offset 5`.
The ATU-R shifts the continuous upstream cell stream by five bits before
the G.dmt framer. The ATU-C acquires alignment from the HEC alone.

Each file is one packet of 1–65535 bytes. The first active bearer (fast
before interleaved) carries the packets on VPI/VCI 0/35 downstream or
0/36 upstream, followed by idle cells. Other bearers keep sending numbered
cells. The command compares delivered packets in order with the inputs and
exits with status 1 on incomplete or invalid delivery. Increase
`--superframes` to allow for idle lead-in, line rate and interleaving.
After a restart the bench replays the inputs from the beginning and
verifies the final session.

In Python, pass a tuple of byte strings for each selected direction.
An empty tuple sends idle cells. The default `None` selects numbered cells.

```python
from gdmt_init import Profile, initialize

packets = (bytes(range(256)), b"second packet")
result = initialize(profile=Profile(aal5_down=packets))
assert result.link_up and result.downstream["aal5_packets"] == packets
```

`aal5_errors` counts rejected PDUs and `aal5_partial` flags unfinished
reassembly. A wholly missing packet leaves no trailer to check, so compare
the returned packets even when both diagnostics are clear.

## STM transport

G.hs selects STM when both ends offer it and the ATU-C does not prefer
ATM. Each bearer channel is then a byte stream on its own clock
(`Profile.stm_rates` in kbit/s, nominal otherwise). The data frame rate
is exactly 4000/s, so BF or BI bytes per frame carry BF × 32 kbit/s.

| Function | Spec | Bench |
| --- | --- | --- |
| Synchronization control | §7.4.2, Tables 7-3 and 7-4 | `stm.Mux` keeps about one byte in each channel FIFO. A byte more adds one: AEX for ASx, LEX for LSx, or AEX and LEX for two on ASx. A byte less deletes the channel's last byte in that frame. Each buffer acts on one ASx and one LSx channel per frame. The demux reads the control byte and rebuilds each stream. |
| Where actions may go | §§7.4.2.1-7.4.2.2 | Framing structure 0 only (structure 1 is synchronous). Fast buffer: the fast byte pairs in frames 2-33 and 36-67 that carry no EOC message; both bytes have bit 0 = 0. Interleaved buffer: the sync byte in frames 1-67. sc0 = 1 keeps AOC in the LEX byte (add AEX or delete only). sc0 = 0 frees the LEX byte for data and is used only between AOC messages. |
| 16 kbit/s C-channel | §7.4.1.2.1, eqs. 7-1 and 7-5 | BF(LS0) or BI(LS0) = 255: LS0 has no bytes of its own and travels in added LEX bytes, every other frame on average. The LEX byte is present even with no other channel. |
| Rates | §7.1, C-RATES-RA | STM rates are fixed by the interface. C-RATES-RA repeats the C-RATES1 options unscaled, and the 255 code counts as 16 kbit/s. |
| Indicator bits | Table 7-2 | NCD and HEC bits stay 1 for STM. |
| NTR | §7.3.2, C-MSG1 bit 11 | The ATU-C counts the NTR phase offset from its LTR (2.208 MHz / 276) in whole clock cycles. It sends the change per superframe, −8 to +7, in ib23-ib20, positive when the LTR is higher. The ATU-R sums the changes to estimate the NTR offset in ppm (`Result.oam["R"]["ntr"]`). R-MSG1 support goes in bit 11 per Table 10-9. §10.7.6.5's text says bit 4, and the corrigenda do not settle it. |

### Sample-clock recovery

`--clock-ppm` applies a signed ATU-R sample-rate offset of up to 100 ppm
relative to the ATU-C from first G.hs acquisition. The two receive paths
see opposite relative offsets. G.hs estimates each receive rate from
carrier phase across blocks, folding out DBPSK reversals. The rate
estimate seeds the separate G.dmt sample epoch. Repeated REVERB blocks
refine the rate before the receiver measures channel phase and acquires
the cyclic-prefix boundary.

In SHOWTIME the downstream receiver uses pilot phase and the upstream
receiver uses decisions on data tones. Both also use the known sync
symbol. The CLI reports the estimated offsets at each stage and the
SHOWTIME sample displacement alongside the payload counters. Use
`--clock-start showtime --no-clock-recovery` to run the payload control
with nominal-clock acquisition followed by free-running sampling.

### SHOWTIME transmit spectrum

`gdmt_init.py` reports each transmitter's nominal and peak-bin PSD,
aggregate power, sync reference and clipping rate. `--reduced-next`
selects the downstream mask from Annex A Figure A.2. `--tx-clip-db 9`
models a transmitter limited to 9 dB above nominal data-symbol RMS.
The sync waveform uses the positive-gain tones at the reference fixed
during initialization. PSD rules are checked separately for each
bits-and-gains allocation used during SHOWTIME.

`--mtpr` runs a separate repetitive-comb test on the negotiated data
tones. The reported PSD checks use the modulator's 4.3125 kHz FFT bins
on a 2.208 MS/s sample grid. Hardware measurements through the analogue
front end and splitter, including the POTS-band and 1 MHz sliding-window
limits, are outside the simulation.

### Overlapped spectrum and echo cancelling (§§10.1.2, 10.4.7, 10.5.4)

For the V.34 comparison and a reproducible [shared-tone experiment](docs/xdsl/echo-cancellation.md), see the xDSL wiki.

By default the bench separates the directions by FDM: upstream on tones
7-31 and downstream on 33-255. `Profile.hybrid_echo` adds a near-end
echo path at each ATU, made of (delay, gain) taps from its own transmit
samples into its own receiver. With FDM, the downstream echo still leaks
into the upstream band and costs upstream capacity.

`c_echo_canceller` and `r_echo_canceller` set C-MSG1/R-MSG1 bit 16. An
ATU-C with a canceller sends C-REVERB, C-SEGUE and C-MEDLEY from tone 7
(the lowest tone i in A.1.2.3.1 is vendor discretionary). C-ECT and R-ECT
are vendor defined. The bench sends REVERB during them, so the near end
can fit a 24-tap least-squares FIR (`echo_cancel.Canceller`) over 8
blocks while the far end is quiet (R-QUIET3) or sends only its pilot
(C-PILOT3). From then on the near end subtracts the canceller output from
every read.

The ATU-R trains its equalizer on C-REVERB1, which comes before R-ECT and
arrives under the echo of its own R-REVERB1. Tones below 33 therefore
take their equalizer gain from C-MEDLEY. The ATU-R measures SNR from
tone 7 and loads whatever those tones support, so an ATU-R without a
canceller loads fewer low tones. The sync symbol uses every tone with a
nonzero gain.

## SHOWTIME maintenance

`gdmt_data.roles()` names the job of every overhead byte (Tables 7-5
and 7-6). The Framer takes the content from an overhead source. In the bench that source is
each end's `maintenance.Maintenance`. On receive, the same object reads
the decoded overhead, the cell delineators and per-tone decision errors.
The two ends share no state, so everything crosses the line.

| Function | Spec | Bench |
| --- | --- | --- |
| Indicator bits | Table 7-2, §9.3 | Active low in frames 1, 34 and 35. Each superframe a buffer reports FEC (any RS correction), CRC, HEC and NCD for the previous superframe, plus LOS and SEF (as RDI). The far end counts the indicators it sees active and ignores those from uncorrectable codewords. |
| Defects | §9.3.1.3, 9.3.3.3 | LOS: received power averaged over 6 superframes (≈0.1 s) falls 6 dB below the first 0.1 s of SHOWTIME, using the pilot downstream. SEF: two sync symbols in a row fail to correlate with REVERB. LCD: OCD in 4 consecutive superframes. |
| EOC message | §9.2.2, Table 9-1, Figure 7-6 | 13 bits: address, data/opcode, odd/even, autonomous/protocol, 8 information bits. eoc6-1 go in the even-frame byte and eoc13-7 in the odd-frame byte, with bit 0 = 1. |
| EOC protocol | §9.2.4-9.2.5, Figures 9-1 and 9-2 | The ATU-C `EocMaster` runs a script, keeps at most 3 messages outstanding and needs 3 identical consecutive answers. The ATU-R `EocSlave` acts on the third identical message: it echoes it, holds latched REQCOR/NOTCOR, reads registers with NEXT (odd/even alternating, then EOD) and writes registers 4-5. Reads of registers 9-F answer UTC. |
| Registers | §9.2.6, Table 9-3 | Vendor ID, version, serial number, self test, two vendor registers, attenuation and SNR margin from initialization, and the 30-byte configuration register (BF/BI, RSF, RSI, S, D). |
| Test parameters | §§9.2.4, 9.5 | Each end keeps near-end ATN and SNR margin. ATN is the trained attenuation corrected by the change in received data-tone power over the last 1 s (58 superframes). SNR margin is the mean of the per-tone margins. REQTPU loads both into registers 6 and 7 (0.5 dB steps: ATN unsigned, margin signed). |
| Self test | §9.2.4, Table 9-3 | SLFTST runs RS, CRC, scrambler and trellis checks. Register 3, which the spec leaves to the vendor, holds 0x00 for pass or a bit per failed check. |
| CRC corruption | §9.2.5.3 | REQCOR: the ATU-R inverts its transmitted CRC until REQEND or RTN. NOTCOR: the ATU-C does the same downstream until NOTEND. Each receiver counts CRC anomalies, and its far end sees FEBE. |
| Dying gasp | §9.2.5.4 | The ATU-R sends 6 autonomous DGASP messages, then goes quiet. The ATU-C declares far-end LPR when 4 of the last 6 slots (12 EOC bytes) carry it. |
| AOC | §11.1 | `00` stuffing. Each message is sent 5 times back to back, with at least 20 stuffing bytes between messages. The receiver acts on 3 identical copies. |
| Bit swap | §11.2, Tables 11-2 to 11-5 | A receiver estimates each tone's margin per superframe from decision errors (after trellis decoding it re-encodes the decided frame). When a tone falls 3 dB below target it sheds up to 3 bits and adds them to the tones with most spare margin, keeping the data bits the same. It sends a request (extended when a tone appears twice). The transmitter checks the new table and acknowledges with superframe counter n at least 47 ahead. Both ends switch at frame 0 of superframe n + 1. The receiver retries the same bytes after 29 superframes (about 500 ms). The transmitter repeats the original ACK for a duplicate pending request. After two unsuccessful retries the receiver leaves SHOWTIME for retraining. |

### Failures and performance monitoring

G.992.1 §9.4 says failures and performance parameters follow G.997.1.
§9.3.2 and G.997.1 §§7.1.3 and 7.2.3 leave STM primitives for further
study. `performance.Monitor` takes each received superframe's primitives
(17 ms) from `Maintenance` and works in 1 s intervals:

| Item | G.997.1 | Bench |
| --- | --- | --- |
| Line failures | 7.1.1 | LOS, LOF (SEF) and LPR are declared after 2.5 s of contiguous defects or primitives and cleared after 10 s. LOF yields to LOS. Far end: LOS-FE, LOF-FE (RDI), and LPR-FE, which is a dying gasp followed by 2.5 s of near-end LOS. |
| ATM failures | 7.1.4 | NCD and LCD, and far-end NCD-FE and LCD-FE from the NCD indicators. Far-end FNCD lasts until the first NCD coded 1. Later zeros are FOCD, and four of them with no RDI are FLCD (G.992.1 §§9.3.3.2, 9.3.3.4). |
| Line counters | 7.2.1 | FECS, ES (any CRC, LOS, SEF or LPR), SES (18 or more CRC anomalies, or any LOS, SEF or LPR), LOSS and UAS, near-end and far-end (from FEBE, FECC, LOS and RDI indicators and far-end LPR). |
| Unavailable time | 7.2.1.1.5 | Starts at the onset of 10 contiguous SES and ends at the onset of 10 contiguous non-SES seconds. Pending seconds are held and then committed or dropped, so the inhibition is retroactive. |
| Channel and ATM counters | 7.2.2, 7.2.4 | CV and FEC per buffer, near-end and far-end. Near-end FEC counts corrected Reed–Solomon codewords. HEC-P, CD-P (cells through HEC in SYNC), CU-P and IBE-P (idle-payload bit errors). All are inhibited during SES and unavailable seconds (7.2.7.13). |

`Result.oam[side]["pm"]` reads the counters with the open second counted
as if it closed then, since short bench runs last well under a second.
`gdmt_init.py` prints the line, channel and ATM counters for each end.
Far-end LPR ends after at least 0.5 s (30 superframes) with no qualifying dying gasp and no
near-end LOS (G.992.1 §9.3.4.2).

### Payload transfer delay (§§7.1.4, 7.2.2)

`Result.transfer_delay` gives each direction's worst one-way payload
delay per buffer. It runs from the start of the symbol that carries a
frame to the moment that frame's payload leaves the far deframer, wire
delay included. Each figure is checked against 2 ms (fast) or
4 + (S − 1)/4 + S·D/4 ms (interleaved, S = 1/2 included). The bench framer
takes payload as the symbol is built, so V-C is that symbol's start.

### Clear EOC (§9.1)

Either ATU can send autonomous EOC data messages, one byte each, between
any other EOC messages (§9.2.3.4). The ATU-C sends them to address 00 and
the ATU-R to address 11. When both ends set the G.994.1 "G.997.1 – Clear
EOC OAM" bit (Table 11-a, 0x20, `AnnexA.EOC_CLEAR`), `clear_eoc.Link` runs
the G.997.1 §6.3 data link over those bytes:

- 7E flags, FF 03, then the information field (510 bytes at most).
- FCS-16, sent LSB first.
- 7E/7D stuffing.
- Flags as time fill.
- Short, aborted, badly escaped or bad-FCS frames are discarded.

`clear_eoc.snmp` adds the §6.4.1 814C protocol ID. Give frames in
`Profile.c_clear_eoc` / `r_clear_eoc`; `Result.oam[side]["clear_eoc"]`
lists the frames received. Framing structure 0 carries about 15 kbit/s,
as §9.2.3.4 states. Structure 3 gives alternate EOC pairs to AOC (§7.4.3),
so about 7.5 kbit/s. Both exceed G.997.1's 4 kbit/s minimum.

### ATU states (Annex D)

`lifecycle.Atu` holds the ATU-C and ATU-R states of Figures D.1 and D.2.
That covers self test, unit fail, idle and silent states, and init/train
with Table D.1's Train_Try_Counter. The optional Resync and Retrain
states are off unless enabled.

On the link, each receiver checks `performance.Monitor.persistent()` at
the end of every superframe. Persistent LOS (D.2.3) or LOF (D.2.2) is
2.5 s of failure with the defect still present, so about 5 s after the
signal goes. The receiver then stops, the line becomes unavailable from
the start of its SES run (G.997.1 7.2.1.1.5), and the ATU goes to
C-SILENT1 or R-SILENT0 (10.1.4). Its transmitter falls quiet, and
`Result.showtime_exit` records the time, state and reason.

The command-line bench and `gdmt_init.run()` restart with a fresh G.hs
PCM exchange after persistent LOS or LOF. An ongoing line outage carries
into the new exchange. G.hs retries if its watchdog expires while the
line is still muted. The default budget is three restart attempts
(`--restarts N`), and `--restarts 0` stops after the initial epoch.
Each successful restart runs a fresh G.dmt initialization and checks
payload in SHOWTIME. `Result.previous_sessions` keeps the earlier
G.dmt results, and the final result reports the recovered link.
SHOWTIME fault schedules apply to the first epoch in this automatic run.
The permanent ATU-R power-loss fixture stays powered down.

`lifecycle.Session` runs the whole loop on the bench. It starts with each
ATU's self test, and an ATU that fails it stays in unit fail. Each pass
through init/train is one scripted `gdmt_init.run` attempt: G.994.1 over PCM,
initialization and SHOWTIME. A failed attempt (a 10.1.4 reset) counts
down Train_Try_Counter at the ATU-C and sends the ATU-R to R-SILENT0.
In automatic training mode the ATU-R then requests tones again. A
SHOWTIME exit on persistent LOS or LOF also leads to a fresh attempt.
The session ends in SHOWTIME, in unit fail, or after `max_attempts`.

While LOS is present the receiver measures power on one symbol per
superframe and advances the deframer with erasures. Codewords affected
by missing bytes carry no bearer or overhead data to the receive path.
The clock loop retains its rate estimate until a signal returns. The
persistent-failure scenario runs with
`OPEN_ADSL_LONG_TESTS=1`.

Bench faults for these tests come from `Profile`: `interference` adds a
tone at one bin, `outage` blanks the far signal, `sync_outage` blanks the
sync symbols while leaving data symbols in place, `r_power_loss` stops the
ATU-R transmitter, and `eoc_script` drives the ATU-C. Superframe counters
start at the first SHOWTIME superframe on both ends, so they match the
spec's count from C-SEGUE3/R-SEGUE5 up to a fixed offset.

## Performance tests (Annexes F and G)

`g9961.py` models the G.996.1 test loops and noise. Loops are chains of
cable sections and open bridged taps (Figure 9 for North America, ETSI
0.4 mm cable for Annex G) between 100 Ω terminations. The crosstalk
models are DSL, HDSL, T1, ADSL NEXT and FEXT, ETSI A and B, Euro-K, and
−140 dBm/Hz AWGN. The model loops agree with G.996.1 Table 2 within
2 dB, except C#7 near 200 kHz.

`annex_fg.py` builds each case of Tables F.2–F.6 and G.1–G.2. For each
direction it picks the Reed-Solomon and interleaving option with the
best margin under the 12 ms delay limit. The RS coding gain is analytic:
the decoder input byte error rate that gives 1e-7 after decoding, against
uncoded QAM.

```sh
python3 annex_fg.py
```

That prints the analysis. Every Category I case and every Annex G case
passes, and so do Category II T#7, T#9, T#13 and Mid-C. Category II
C#4, C#6 and C#8 do not reach 640 kbit/s upstream at 6 dB margin under
10 overlapped ADSL NEXT disturbers plus HDSL or DSL NEXT. The bench's
loader holds every tone at the MEDLEY level and rounds bits down. With it,
the upstream margins are 2, 1 and 3.5 dB, which is 2.5–5 dB short.

The "fine gains" column is the most a transmitter can do with the same
code. `bitloading.fine_gain_loading` moves power between tones as the
B&G table allows: gi from −14.5 to +2.5 dB (7.10, 8.10), loaded tones
at most 0.7 dB over nominal, and the 12.5 dBm upstream aggregate
(A.2.4.3). It loads bit by bit, choosing the least added power
(Levin-Campello). That adds about 1.5–2.5 dB on the Annex F cases. C#4,
C#6 and C#8 still reach only 3.7, 2.9 and 5.0 dB upstream, 1–3.1 dB short. The
test setup itself is not in question: the note to Table F.2 requires
full-overhead framing, and G.996.1 7.4 defines the ADSL downstream
disturber over all subcarriers, so its NEXT covers the upstream band.
The rest is coding. The Shannon bound at 6 dB margin is 209–226 bits per
symbol against 200 needed, and the RS plus trellis credit already leaves
only a 2.1 dB gap. Category II is optional (F.1), so the bench qualifies
as a Category I ATU and does not claim Category II.

`annex_fg.run(case)` trains the bench itself on the case. The link
applies a flat gain plus per-tone noise variances referred through
1/|H|², so each FFT window sees the case's SNR per tone. This is an
ideal TEQ. Receiver AGC (`initialize(rx_agc=...)`) restores the far
signal's level for the absolute training detectors and is divided out
of the power measurements, so A.3.1 cutback and the attenuation
estimates still see the loop. `Profile.fixed_rates` offers C-RATES1 as
written, like STM, and `Profile.rs_coding_gain_db` sets the coding
gain used in bit loading. On every case the bench lands within about
1 dB of the analysis margin.

The impulse test (F.2.2, G.996.1 5.1.3.2) uses the loops of Tables F.7
and F.8, with the crosstalk composite 4 dB down. Impulse waveforms 1 and
2 (G.996.1 Tables 35 and 36) are scaled to a peak level and referred to
the bench by g/H on each tone (`Profile.impulses`). Fifteen impulses are
sent per level. An impulse errs when a payload-carrying buffer reports a
CRC error or an uncorrectable codeword. The fast byte alone, with no
payload in the fast buffer, does not count. ue1 and ue2 are found by
bisection, and E = 0.0037·P(u > ue1) + 0.0208·P(u > ue2) must be under
0.14 %.

Two coding choices were run on the ten loops that pass F.2.1:

| Loop | 12 ms option: ue1 / ue2 (mV), E | Depth 64: E |
| --- | --- | --- |
| Cat I T#7 | 103 / 14.4, 0.25 % (fail) | < 0.004 % |
| Cat I T#13 | 288 / 30.5, 0.057 % | < 0.004 % |
| Cat I C#4 | 85 / 17.4, 0.18 % (fail) | < 0.004 % |
| Cat I C#6 | 25 / 7.5, 0.94 % (fail) | < 0.004 % |
| Cat I C#7 | 44 / 9.0, 0.64 % (fail) | < 0.004 % |
| Cat I Mid-C | 382 / 78, 0.017 % | < 0.004 % |
| Cat II T#7 | 113 / 17.4, 0.17 % (fail) | < 0.004 % |
| Cat II T#9 | 263 / 33.5, 0.047 % | < 0.004 % |
| Cat II T#13 | 348 / 36.8, 0.039 % | < 0.004 % |
| Cat II Mid-C | ≥ 400 / 59, 0.023 % | < 0.004 % |

The 12 ms option is the one the crosstalk test chooses. G.992.1 sets the
12 ms limit only "for the crosstalk interference test" (F.2.1). With its shallow
interleaving, one impulse-hit symbol exceeds what RS can correct on five
loops. F.2.2 sets no delay limit, so a modem may switch to depth-64
interleaving for this test. There one hit symbol is spread over 64
codewords and corrected even at 400 mV, the top of the search. In that
configuration every impulse case passes. Category II C#4, C#6 and C#8
already fail F.2.1, so their impulse tests are not run. Annex G defines
no impulse test. F.2.3 (POTS interference) leaves its bit error
requirements for further study, and G.996.1 uses real telephone sets,
so no waveform exists to simulate.

The bench-run tests over every case and every impulse level need
`OPEN_ADSL_LONG_TESTS=1`.

## Line interface and splitters (A.4, Annex E)

`splitter.py` gives reference circuits for the analogue parts around the
transceiver and checks each requirement by linear circuit analysis.
Metallic quantities use chain matrices. Longitudinal balance uses a nodal
model with each leg's own component values, so a capacitor mismatch and
unequal strays to ground set the result.

- `AtuInterface`: blocking capacitors in each leg, then a transformer
  across 100 Ω. `ZHP_R` is 27 nF and `ZHP_C` is 50 nF (Figure E.4).
  Both meet A.4: DC resistance, the 4 kHz reactance window with its
  monotonic rise, and > 40 dB balance from 30 to 1104 kHz with 5 %
  capacitor mismatch.
- `E2_REMOTE` and `E2_CO`: LC ladders found by random search over every
  E.2 requirement. Those are insertion loss, attenuation and delay
  distortion on the short and long loops, return loss (Table E.4), DC
  resistance, capacitances, balance, ADSL-band attenuation and loading.
  The CO splitter needs damping resistors in its shunt arms to keep
  long-loop gain under 1.5 dB.
- `E1_SPLITTER`: Zcomplex(1), with notches near 60 and 160 kHz. It meets
  E.1 and still passes 12/16 kHz metering. E.1 sets no ADSL-band
  attenuation, so the bench sets its own goal of 20 dB from 60 kHz and
  35 dB from 138 kHz.

`tolerance_yield` builds each design many times with every component
randomly off by up to a given tolerance. At ±2 %, every remote and E.1
build passes, and so do about 90 % of CO builds. At ±5 %, about 98 % of
remote and E.1 builds pass, but only 40 % of CO builds. The CO limits on
long-loop insertion loss and long-loop gain pull against each other.
These show that the limits can be met by a circuit. They are reference
models, not measured hardware.

### Checking built hardware

`measured.py` runs the same checks on a built splitter or line interface,
from measurements in place of the circuit model. A software bench cannot
take those measurements. This only makes the measurement the last step.

| Input | Instrument | Covers |
| --- | --- | --- |
| Splitter low-pass path, `.s2p`: port 1 the line port, port 2 the POTS, PSTN or TELE port, xDSL port open | Network analyser with balanced (100 Ω differential) ports or baluns, 150 Hz to 1.2 MHz, about 10 Hz steps below 4.1 kHz | E.2.3.1.2–E.2.3.1.5 on every loop, E.2.4.1–E.2.4.2; E.1.2–E.1.4, E.1.9 |
| ATU-x interface, `.s1p` at the U interface | Same, 150 Hz to 1.2 MHz | A.4.2.1 |
| DC resistance, capacitance at 25 Hz, capacitance to ground, insulation | Meter, LCR meter, insulation tester | A.4.1, E.1.5, E.2.2, E.2.3.3 |
| Longitudinal balance, {Hz: dB} | Balance test set wired as Figure A.4, E.10 or E.11 | A.4.3.1, E.1.8, E.2.3.2.1 |

The voiceband and ADSL-band checks chain the measured low-pass path with
the G.996.1 loops and the reference ZHP of Figure E.4, as the model checks
do. So one sweep covers every loop of Tables E.1–E.4. The ZHP is a
reference load, not the device under test. A CO splitter with blocking
capacitors on its xDSL port gives their value as `blocking_nf`. Readings
are interpolated between sweep points and never extrapolated: a sweep that
misses a check's frequency raises an error naming it.

```sh
python3 measured.py remote-splitter.json
```

The command exits with 0 when all checks pass, 1 when any check fails,
and 2 for input errors such as missing readings or a sweep that ends too
early. Supply finite meter readings and unique positive frequencies in
the balance and LCL tables.

The manifest names the check and the files (see `measured.load`):

```json
{"check": "E.2", "end": "R", "lpf": "remote-lpf.s2p",
 "dc_resistance_ohm": 9.4, "capacitance_nf": 104, "capacitance_to_ground_nf": 0.3,
 "balance_db": {"200": 71, "500": 70, "1000": 68, "2000": 63, "3000": 60}}
```

The tests write each reference design's response as a Touchstone file,
read it back as a measurement, and get the model's result on all 503 E.2
checks to within 0.05 dB and 0.01 µs. A splitter with ten times the
winding resistance, or an interface with the wrong blocking capacitor,
fails the same checks measured as modelled. Still not covered:
E.2.3.1.6 intermodulation (a 4-tone generator and analyser),
E.2.3.2.2 (1-port balance with a line card), E.1.6–E.1.7 and the A.4.1
voltage ratings (component ratings).
