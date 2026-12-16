# Nokia M-series: PowerPC wrapper and DynaMiTe/SACHEM ARM firmware

The eight M-series ZIMG updates in the [NZDSL archive](https://web.archive.org/web/20040923130344/http://www.nzdsl.co.nz/software/nokia/private/)
are not eight separate DSL implementations. Their big-endian PowerPC host images contain a
descriptor for two little-endian ARM/Thumb modem executables.

| Slot | Host application builds | Bytes | SHA-256 prefix |
| --- | --- | ---: | --- |
| 1 | 2210, 2211, 2220 | 249176 | `2e89cf5f8092306a` |
| 1 | 2230 R02–R04 | 269084 | `3c3bbdebef7335a7` |
| 2 | All eight | 176090 | `a49e7612f27bbe82` |

In 2230 R04 the descriptor starts at expanded file offset `0x234af8`. Each
image entry is an address, length, and repeated address; a zero separates the
entries. The addresses are `0x234c14` and `0x276730`, corresponding to file
offsets `0x234b14` and `0x276630` with the host installation bias of `0x100`.
Each image has a marker word (different between slots), followed at `+4` by
an ARM branch into startup. Both images contain SACHEM reset, RX/TX Showtime,
and initialization diagnostic strings. Those strings are not evidence of a
live link. Do not assign the two slots to particular Nokia models or Annexes
without tracing the PowerPC selection and upload code.

## Running the probes

Use the original ZIMG path as `$ROM`. Only the extractor needs no optional dependencies;
both trace probes use Unicorn 2.1 with PowerPC and ARM support.

```sh
python -m tools.nokia.sachem "$ROM"
python -m tools.nokia.sachem "$ROM" --trace
python -m tools.nokia.sachem "$ROM" --trace --accept-startup-writes
python -m tools.nokia.sachem "$ROM" --trace --accept-startup-writes --control-initial 0xffffffff --selector 0x7a
python -m tools.nokia.wrapper "$ROM"   # inspected 2230 R04 wrapper only
NOKIA_ROM_DIR=/path/to/archived/mrouter python -m unittest -v test_nokia_zimg test_nokia_sachem
```

- **PowerPC wrapper**: preloads the image at its header address `0x270000`, with
  `r3` pointing at the header and a bench stack. The original entry `0x270104`
  relocates the wrapper to `0x300000`, and the original bzip2 routine expands
  2,789,784 byte-exact bytes at staging address `0x1100`. The shim supplies
  a candidate selector nibble `0x20` at `0x03000000` and tracks a small set of
  MPC8xx SPRs without simulating their hardware effects (see the
  [MPC850 user manual](https://www.nxp.com/docs/en/reference-manual/MPC850UM.pdf)).
  It stops at `0x3005c8` before the first timer-wait read. The guest has copied
  the decrementer handler to vector `0x900`; that handler clears the wait word
  at `0x306e84`. Timer delivery, the post-decompression copy to `0x100`, and
  entry into the host application are not verified by this probe. This is not
  a flash reset test.
- **ARM images**: a separate probe places one payload at zero with 1 MiB scratch
  RAM and begins at `+4`. Native ARM/Thumb startup gets through the RAM
  initialization and calls board setup. The strict control stops at the first
  32-bit device write (`0xffff` to `0x8000000c`). The optional probe accepts
  exactly five shared writes into scratch storage and stops before an unknown
  read. All three distinct payloads reach `0x80000018`; native instructions
  clear bit 5 of the read value and write it back. PCs: older slot 1 `0x314e4`,
  newer slot 1 `0x14b4`, slot 2 `0x21614`. The register's reset value, identity
  and side effects are still unknown; no read value is supplied. ARM926 is an
  instruction execution surrogate, not an identification of the actual core.

### Beyond the first register (opt-in)

- Treating `0x80000018` as scratch storage, all three payloads clear bit 5,
  write `0x20` to `0x80000008`, then read a selector byte at `0x0200001c`.
  With no selector seed the probe stops at that byte; no ID is assumed.
- An explicit selector seed takes the normal firmware through Thumb `SVC #0x99`.
  The harness installs the normal ARM supervisor exception state and enters
  the guest vector at `0x08`; the firmware itself handles call 1 and returns.
  Afterwards it additionally clears bits 15 and 14 of the scratch control word.
- Selector `0x7a` writes a command sequence at `0x900000xx` ending with
  `0x70` at `0x90000008`, then tests status starting at `0x90000018`.
  Selector `0x7c` follows the other branch, ending its first setup sequence
  with `0x03` at `0x90000004`, then checks bit 6 at `0x90000014`.
  The same split held with all-zero and all-one initial control words. Status
  is not emulated and the actual selector on a Nokia board is unverified.
- Serial/analog-front-end setup is a working hypothesis, not an identification:
  the [Alcatel MTK-20141 brief](https://www.insidegadgets.com/wp-content/uploads/2012/05/mtk20154.pdf)
  documents separate analog-front-end and DMT devices for a related DynaMiTe
  design, but does not assign these ARM addresses or identify the Nokia silicon.

Next: identify the selector source and the two register sequences before
providing any peripheral-completion event, and trace the PPC upload. The [archived ITeX Linux package](https://web.archive.org/web/20040801190814id_/http://www.nzdsl.co.nz/software/other/Kernel-2.4.16.tar.gz)
contains named SACHEM routines that can help with comparison. No ARM/PPC mailbox,
line handshake, Showtime, or data link has been demonstrated yet. Firmware
binaries are not tracked in git.

### PowerPC upload handoff (2230 R04)

The host has **two upload stages**. It first chooses a small boot payload and
later chooses **one**, not both, of the larger modem binaries identified above.
The new probe starts at the selection checkpoint of each stage independently,
after the preceding initialization or handshakes would have happened.

| PowerPC inputs (bench) | Boot payload source and length | Modem payload source and length |
| --- | --- | --- |
| Bit 8 set in halfword at `0x03000000`, byte at `0x00403a84` zero | `0x234408`, `0x444` | Slot 1, `0x234c14`, `0x41b1c` |
| Bit 8 clear, or variant byte nonzero | `0x23484c`, `0x3a6` | Slot 2, `0x276730`, `0x2afda` |

For all four combinations tested, native PPC writes the first 498 selected
image bytes verbatim to `0x0500000e..0x050001ff` and reads `0x05000002` next.
The probe stops before supplying that status. No later commands, boot
acknowledgments, physical board strap, or relation between the two PPC inputs
and the ARM byte at `0x0200001c` were verified. The next step is to decode the
rest of the host transaction and trace the original small ARM boot payload.

```sh
python -m tools.nokia.host_upload "$ROM" --strap 0x100 --variant 0
python -m tools.nokia.host_upload "$ROM" --strap 0 --variant 0
```

### Recovered FFT/IFFT program words

The archived `itex1483-2.4.16.o` names two data objects `FFT` and `IFFT`, and
its receive and transmit loaders reference them directly. The objects
(`0x70` and `0x30` bytes including headers) match byte-for-byte in both slots of
all eight Nokia updates. The Nokia Thumb references and native packers match too.

| ARM image family | FFT table / loader | IFFT table / loader | Indirect-write entry |
| --- | --- | --- | --- |
| Earlier slot 1 | `0x3ac40` / `0x9748` | `0x3acb0` / `0xa588` | `0xb374` |
| Later slot 1 | `0x3f558` / `0x102a0` | `0x3f5c8` / `0x11190` | `0x12044` |
| Slot 2 | `0x28f94` / `0x794c` | `0x29004` / `0x8710` | `0x90e0` |

Tables contain 26 FFT / 10 IFFT records. Each record occupies four bytes
in software and holds 14 primary bits and four secondary bits. The loader
pairs records into **13 FFT rows / 5 IFFT rows**, each emitted as three
16-bit halfwords. The upper nine bits of the first halfword are zero, a
middle bit is reserved, and one bit from each record is duplicated. For
example the common first pair packs to `0074 0027 1002`. This is a verified
program-RAM transfer format, not proof of the logical instruction width or
the meaning of each opcode.

The ARM bench runs the original packing and iteration code and intercepts the
indirect-write calls; bank, row index, and all three supplied halfwords are
verified. Static inspection of the R04 indirect writer confirms it consumes
three halfwords on both paths. Separately, running ITeX's original x86
`FftLoadBlock` on the same 18 pairs reproduced every halfword. No FFT engine
was executed. Alcatel's [architecture paper](https://s3-us-west-1.amazonaws.com/ptab-filings%2FIPR2022-00665%2F1027#page=3)
describes radix-2/radix-4 butterflies, resolve and multiply operations, but
does not map them to these encodings. Next: distinguish operation bits from
batch/address fields by tracing the FFT setup registers and comparing program
variants or observing the engine against known input vectors.

```sh
llvm-objcopy --dump-section .data=/tmp/itex1483.data /path/to/itex1483-2.4.16.o /tmp/itex-copy.o
python -m tools.nokia.fft_words "$ROM" --replay --itex-data /tmp/itex1483.data
NOKIA_ROM_DIR=/path/to/mrouter NOKIA_ITEX_DATA=/tmp/itex1483.data python -m unittest -v test_nokia_fft_words
```

### Native FFT control-port transactions

`python -m tools.nokia.fft_bus "$ROM" --bank fft` runs both the constructor and
initialization from the R04 slot 1 ARM image, including the indirect writer
that the earlier probe intercepted. It traces the actual halfword accesses
against a scratch register aperture. Offsets are relative to that aperture,
not a claim about a physical Nokia address.

| | Receive FFT | Transmit IFFT |
| --- | --- | --- |
| Three staging writes per row | `0x000 / 0x002 / 0x004` | `0x008 / 0x00a / 0x00c` |
| Commit and busy register | `0x006` | `0x00e` |
| Commit value in a zeroed aperture | `0x9800 \| row` | `0x9000 \| row` |
| Writes after final row | `0x700 = 13`, `0x706 = 8` | `0x806 = 2`, set bit 0 then clear bit 1 at `0x800` |

The native writer stages all three halfwords in both paths. It places
the row index in bits 0–8 and the loader's transfer-count argument (3 or 2)
in bits 11–13 of the separate control register, then sets and polls bit 15.
The count and row index are therefore **not** fields in the packed
microprogram. The receive `0x700` write also uses 13, the number of packed
rows, but the hardware meaning of that register value is not established.
The ITeX symbol `getFSC__3Fft` reads the low nibble of the receive scaling
register `0x706` as exponent `e` and returns `2^-e`. This is host-side
interpretation, not evidence of the engine's per-stage scaling or rounding.

Without synthetic completion both banks stop polling row 0. With
`--clear-after 1` or `--clear-after 3`, the ARM uploads every row in order
and completes the firmware initialization; delaying it does not change the
data or destination. This flag only supplies a simulated write acknowledgement.
It doesn't produce FFT output or imply a physical device has been tested.
The [related ST70235A datasheet](https://www.manuallib.com/download/pdf13/ST-ST70235A-HANDBOOK.PDF#page=10)
describes the program-RAM DSP design but does not publish an opcode table.
A hardware trace or a genuinely different program with identifiable operations
is still needed to pin down the arithmetic instructions.

### SpeedTouch and ITeX cross-check; program RAM readback

Both SpeedTouch USB firmware revisions from the
[SpeedTouchConf archive](https://steve-parker.org/speedtouchconf/) contain the
same complete FFT and IFFT tables as Nokia. So do the archived Windows
Ni200 driver and both Linux ITeX objects. This was a full comparison of each
112-byte FFT and 48-byte IFFT blob, not a shared-prefix match.

| Candidate | FFT / IFFT offsets in original file |
| --- | --- |
| SpeedTouch KQD6 P2 ENI | `0xa475d` / `0xa47cd` |
| SpeedTouch ZZZL P2 ENI | `0xb63d6` / `0xb6446` |
| ITeX Ni200 Windows driver | `0x5ea70` / `0x5eae0` |
| ITeX Linux 1483 / 1577 | `0xaac40` / `0xaacc0`; `0xaaec0` / `0xaaf40` |

In KQD6 RAM the two programs are at `0xa4e7c` / `0xa4eec`.
Native ARM loaders at `0x73724` / `0x73c70` plus the shared writer reproduce
both complete Nokia write sequences. The companion native reader at `0x6e8f8`
sets **bit 14** before setting bit 15 to request a program-RAM read. For row
zero, receive write/read commands are `0x9800` / `0xd800` and transmit commands
are `0x9000` / `0xd000`. After bit 15 clears it reads the same three data
ports used for writes. The bench simulates only program RAM and acknowledges
transactions; a one-bit read-data perturbation changes exactly the selected
halfword returned by the original ARM routine. This demonstrates a route to
verify uploaded program words, **not** a route proven to capture FFT samples,
and does not identify the arithmetic opcodes. The shared firmware tables are
one program pair, not extra independent examples for decoding the ISA.

```sh
python -m tools.nokia.fft_compare "$ROM" /path/to/KQD6P2.eni /path/to/ZZZLP2.eni --replay-kqd6
DSL_CPE_FIXTURES=/path/to/local python -m unittest -v test_nokia_fft_compare
```

### Native G.994.1 messages against the bench ATU-C (2230 slot 1)

`tools/nokia/ghs.py` runs the image's own handshake message layer. The
classes were mapped from the ITeX object by matching call sequences and vtable
slots, anchored on `HsNSif::initCompose` (the only user of `ALCB`). The probe
builds `HsCapabilities` and `HsMessage` with the image's constructors. It
supplies the configuration words their getters read (DMT and Lite allowed,
revision, `txNsif`), a heap and a segment pool. It then trades octets, without
framing or FCS, with `ghs_negotiation.Negotiation` as the ATU-C:

| From | Octets | Meaning |
| --- | --- | --- |
| Nokia | `03 01 00×8 80 80 84 89 d2 ca` | CLR: G.992.1 A (R-ACK2, ATM), G.992.2 |
| Bench | `02 01 00×8 80 80 84 81 d3` | CL: G.992.1 A (R-ACK1/2, ATM) |
| Nokia | `10 01` | ACK(1) |
| Nokia | `00 01 80 80 80 81 d2` | MS: G.992.1 A, R-ACK2, ATM (its own `determineCommonMode`) |
| Bench | `10 01` | ACK(1) |

The Nokia side selects only what both ends offer. An STM-only CL gives an
empty MS, and it never selects clear EOC. With `txNsif` set, it sets
identification NPar(1) bit 7 and appends an NS block: T.35 country `0f 00`
(Belgium), provider `ALCB`, and 8 vendor octets. Our parser accepts every
message. Addresses are only valid for the 2230 slot 1 image (hash checked).
`LINE_CHECK` (0xc628) is answered by the host. Timers, HDLC, tones and
segmentation beyond one 64-octet segment are not exercised.

```sh
python -m tools.nokia.ghs "$ROM" [--nsif]
NOKIA_ROM_DIR=/path/to/mrouter python -m unittest -v test_nokia_ghs
```

### Native frames and phase decisions over simulated A43 tones

`python -m tools.nokia.ghs "$ROM" --pcm --nsif` runs the Nokia message and
framing code during the live simulated handshake, not a parallel byte replay.
The guest's CRC constructor `0x201ac` creates the reflected lookup table in
scratch BSS. TX `0x20200 / 0x20250 / 0x20318` computes the FCS, escapes both
payload and FCS octets, and emits little-endian FIFO words plus closing flags.
An odd body gets a padding flag. RX `0x20530 / 0x20480` unescapes the recovered
wire octets and requires residue `0xf0b8` before handing an incoming segment
to the native message parser. The software ATU-C retains its independent bench
codec. Received Nokia frames are not reconstructed by the host.

The Nokia converter at `0x23ba4` applies differential phase changes to TX
words. The bench calls it on octets (zero-extended to words) and uses the
first eight native phase bits to pick the polarity of its generated A43
carrier waveform. Phase carries across octets. A test compares sample output
for all 256 octets and both initial polarities against the reference modulator.

With unequal roughly 8-ms delays, inverted upstream gain and noise, both
sides select G.992.1 Annex A / R-ACK2 / ATM. The exchange closes in 1.878 s
after the ATU-C detects R-GALF2 and both stop transmitting. Flipping one
bit in the on-wire MS leaves the central side waiting for MS; damaging CL
instead makes the guest RX codec reject it without a capability ACK. Escaped
FCS bytes and 64-octet segments also pass in both codec directions.

The bench still supplies the sequencer, leading idle flags, waveform synthesis,
receive tone detection and bit/octet alignment. This is not a cold boot,
native SACHEM sample processing, G.dmt training, Showtime or a live copper test.
The archived ITeX symbol `HsReceiveSoc::doBitByteSync` is a lead for moving
receive alignment into the guest.

### First G.dmt training gate after G.hs

```sh
python -m tools.nokia.training "$ROM"
NOKIA_ROM_DIR=/path/to/archived/mrouter python -m unittest -v test_nokia_training
```

After the firmware-backed G.hs exchange selects Annex A / ATM, the existing
G.dmt ATU-C sends C-PILOT1 over a delayed, noisy simulated line. The Nokia ARM
starts its pilot detector (Thumb `0x2074c`), programs the monitor (`0x1ab5`)
and requests 32 unprefixed DMT symbols. The bench correlates the received PCM
on tone 64 (276 kHz), publishes the complex sum and mean tone power in the
emulated SACHEM aperture, and supplies a unity-gain dBFS calibration in place
of the hardware AGC power conversion. The bench does not set a pilot flag.

The original logger reader (`0x12c20`) reads signed 24-bit real/imaginary sums
from `0x2200/02/04`. It reconstructs power from the halfwords at
`0x2206/0x2900/0x2902`; the final low byte is the separate status. The
original detector (`0x20a08`, with constants from its dispatcher) decides
whether the tone is present. On success, the original training callback
(`0x31154`) cancels the pilot timeout, asks for monitor event 6, writes
`0x1a35` and requests a transparent demapper. The harness records the
scheduler/demapper calls rather than emulating those services. Adjacent tones,
noise, and an on-frequency tone with phase alternating each DMT symbol do
not cause this transition.

The rest of the hybrid test uses the **software** ATU-R, including REVERB,
channel analysis, bit loading, and data. On the fixture line the two ends
reach simulated Showtime at **7,616 / 544 kbit/s** and deliver one 256-byte
AAL5 datagram exactly in each direction. Those are bench-selected rates, not
Nokia firmware rates. There is no autonomous boot or copper interoperability
claim. The next native step is the monitor-completion handler (`0x31210`);
its pilot logger reads use the same bus routines, but the subsequent
equalizer/channel state and software interrupt scheduling are not modeled.

### Extended training checkpoints

```sh
python -m tools.nokia.training "$ROM" --monitor --native-reverb --native-messages
```

These options move three more decisions or operations into the original
firmware, without implying that the modem is running autonomously.

- **Pilot follow-up:** Native Thumb `0x31210` reads a second pilot measurement
  through the logger, computes the gain for the frequency-domain equalizer
  (FEQ), reads the existing pilot row, and writes the replacement row.
  The harness interprets the monitor count as 16 symbols and loads those
  samples from the wire. It replays the native reset writes into the model,
  mirrors the active pilot coefficient into the inactive bank, and completes
  the firmware's indirect read/write at its busy poll. It does not model
  hardware bank-swap timing. Halving pilot voltage doubles the native gain
  request and changes the written coefficient. The native handler then asks
  for timing/receiver setup and a timer (callback `0x31335`, value 150);
  the harness records those calls rather than servicing them.
- **R-REVERB1:** The PR table constructor, mapper, and uploader produce 251
  halfwords at the SACHEM mapper aperture. The emitted sign bits specify all
  25 configured Annex A upstream QAM tones and match the reference PRU.
  The bench interprets the uploaded map and synthesizes PCM with its IFFT.
  The existing ATU-C acquires that R-REVERB1 signal over the simulated line.
  The transmit state schedule itself is still supplied by the software ATU-R.
- **C-RATES1 / C-MSG1:** With the cyclic-prefix boundary and per-tone
  equalization supplied by the bench, two disjoint groups of eight received
  carrier decisions feed the real C-MESSAGES1 callback (`0x29fb8`). Native
  code votes on the bits, verifies both CRCs and retries from the backup tone
  bank if needed. Clean input yields all 134 octets exactly. Corrupting just
  the primary bank uses the backup; corrupting both reaches the native CRC
  failure callback. The selected vote carriers stand in for the original
  ASIC demapper, whose detailed carrier routing has not been implemented.
  The accepted branch runs the native parameter consumer (`0x299a4`) with
  checkpoint local capabilities. It copies the four 30-byte advertised rate
  alternatives into modem memory and applies the peer max bits per tone, PSD,
  target margin and framing settings. It does not select the final rate.

The combined run is still a **hybrid bench**: 7,616 / 544 kbit/s and 256
byte-exact AAL5 bytes each way, but the later channel analysis and the rate
choice are software results. Full Nokia-controlled training needs the
remaining interrupt/timer-driven receiver/transmitter integration, then
firmware-owned parameter application and rate exchanges through Showtime.

### MEDLEY measurements and firmware-selected rates

```sh
python -m tools.nokia.training "$ROM" --monitor --native-reverb --native-medley
```

The useful comparison here is **the same four offered rates over different
simulated lines**, not just a successful link:

| Fixed-rate fixture | Firmware downstream option | Simulated payload rate |
| --- | --- | --- |
| Downstream gain 0.8, background noise 0.002 | 1 | 6,144 / 256 kbit/s |
| Downstream gain 0.16, same upstream | 2 | 4,096 / 256 kbit/s |
| Added per-tone downstream variance `1e-5`, same upstream | 3 | 2,048 / 256 kbit/s |
| Added per-tone downstream variance `1e-4`, same upstream | none | No Showtime |

The optional adapter takes 512 received C-MEDLEY symbols. The software FFT
and known transmitted symbols yield unaveraged per-tone complex sums and
energy sums. The adapter quantizes these into the SACHEM logger aperture
(signed 24-bit sums, 40-bit accumulated squared magnitude in units of eight).
The native channel analysis (`0x2e6b8`) calls its own logger reader
(`0x12cc0`) and computes the mean, residual noise and SNR in dB per tone,
including its DMT band masking. A single interworking veneer at `0x3aaea`
requires word-aligning the ARM branch target in Unicorn to execute the
firmware’s own logarithm. With only `--native-medley`, the bench converts
the resulting SNR table to the aggregate bit budget.

The original C-MESSAGES-RA receiver (`0x2a8e0`) reads both real simulated
carrier banks, verifies both CRCs, and loads the refreshed offers. The
original option chooser (`0x16560`) then chooses among options validated by
the firmware at both the initial and adaptive exchanges. The selected
options drive the transmitted R-RATES-RA and R-RATES2 messages, and the
simulated ATU-C agrees to the selected downstream option. A corrupted
C-RATES-RA in both banks stops before Showtime, with no adaptive choice.

### Native downstream bit loading

```sh
python -m tools.nokia.training "$ROM" --monitor --native-reverb --native-bits-gains
```

`--native-bigi` computes the rate-exchange bit budget in the original code
(`0x16a7c` → Bigi `0x9b8c`). The receive-channel constructor (`0x2e37c`) and
downstream setup (`0x2aac4`) install the original virtual methods, configure
the 14-bit local constellation limit, and initialize the power controls.
An incomplete checkpoint with zero power controls initially loaded tones,
but then repeatedly complained that power was not decreasing and discarded
every data bit. With the original configuration routine the allocator
converges, and its reported capacity equals the sum of its per-tone counts.
This path explicitly selects the Annex A, full-rate carrier plan (bins
38 to 255, pilot 64); it does not change the standalone MEDLEY checkpoint.

The bridge converts MEDLEY SNR to normalized error statistics at the
SACHEM FEQ register boundary. The original `0x12f10` converts these samples
to the fixed-point per-tone inputs. This is not a hardware FEQ capture.
`--native-bits-gains` also runs the original final allocator (`0x9f14`) on
the selected rate. The bench supplies the gross count after accounting for
the trellis overhead, translates the firmware's per-tone gain into wire
units, and sets the pilot gain to the mean gain of the loaded tones. The
peer validates the effective bit count and pilot gain when reading R-B&G.
With fixed offers and successively worse simulated conditions, the bench
passed 256 byte-exact AAL5 payload bytes in each direction at 6144/256,
4096/256, and 2048/256 kbps. A noisier line produced a 308-bit gross budget
and was rejected rather than entering Showtime.

### Final DSLAM messages and the Nokia’s R-B&G reply

```sh
python -m tools.nokia.training "$ROM" --monitor --native-reverb --native-final
```

`--native-final` feeds 73 sampled C-MSG2, C-RATES2 and C-B&G symbols to
the original receiver (`0x2a3d8`). The bench demaps both carrier banks,
preserving their independent hard decisions. The firmware checks all
three CRCs, tries the backup bank per block, verifies the DSLAM did not
change the downstream choice, and loads the upstream bit/gain rows.
The bench consumes those native rows on carriers 7–29; other entries come
from the CRC-validated wire payload. Corrupting any of the three blocks on
both banks in the waveform prevents Showtime.

### Send the firmware’s R-B&G unchanged

```sh
python -m tools.nokia.training "$ROM" --monitor --native-reverb --native-rate1 --native-rate-ra --native-rate2 --native-rbg --allow-nokia-pilot
```

`--native-rbg` sends all 512 bytes from the original builder (`0x2dc80`),
including the firmware-generated CRC. The bench only maps them to the
wire symbols. The captured data tones match the previously verified
allocation. The original idle-tone gain routine at `0x9abc` writes
−0.5 dB to the pilot at `0x9b4a`; on the 6144/256 kbps test the builder
then writes gain 483 (Q3.9) where the data tones imply 529. The strict
simulated ATU-C still rejects this difference. Annex A defines sync gain
as the RMS of the loaded-tone gains, not their arithmetic mean
([G.992.1 A.1.2.3.4](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.992.1-199907-I%21%21PDF-E&lang=e&type=items#page=141)).

`--allow-nokia-pilot` is a separate, lab-only peer option: accept a pilot
gain within 1 dB of the RMS value and use the advertised value at both
ends of the simulated downstream link. It does not change the firmware,
the reply, or CRC and bit-count checks. Without the option, rejection is
intentional. With it, the unchanged reply reaches simulated Showtime and
passes 256 byte-exact AAL5 payload bytes both ways at 6144/256, 4096/256,
and 2048/256 kbps. Corruption of the emitted reply still fails R-CRC5.

`--native-rate2` also sends the Nokia's R-MSG2 and R-RATES2 (builder
`0x2e030`), including both firmware-generated CRCs. The bench supplies
the measured loop attenuation and the original selector's chosen option
and required bit count to the receive-channel state. The firmware writes
the message and the selected-rate pattern. Corrupting R-RATES2 still
fails R-CRC4 at the simulated peer.

`--native-rate-ra` sends the earlier R-MSG-RA and R-RATES-RA as 15
unmodified carrier bytes, including both firmware-generated CRCs. It uses
the measured Bigi budget and tone count, the first native selector result,
and the original coding-gain calculation (`0x2e4b8`) before the builder
(`0x2e1f4`). The bench still supplies loop attenuation from the
simulated line. The first exchange's no-match code means “no initial
selection,” not the final exchange's failure. The peer checks both CRCs
independently. Under noise that cut the budget to 308 bits, the peer
accepted the first no-selection reply, proceeded to adaptive rate
exchange, and correctly failed when no final option fit. With adaptive
offers enabled and the explicit pilot tolerance, the bench negotiated
7616/544 kbps and carried 8 KiB byte-for-byte each way, with zero frame
CRC errors or uncorrectable blocks.

`--native-rate1` runs the original R-RATES1/R-MSG1 constructor and
builder (`0x15f38`, `0x2ddb4`) against the accepted peer offers and a
separate firmware-initialized local capability container. The original
queue routine (`0x17e74`, refill `0x17e2c`) writes all 29 words through
a modeled one-word FIFO; the bench clears the hardware-full bit after
each drain. The original code also programs the modeled startup timer
fields; the harness does not fire the timer or dispatch its events. The
58 transmitted bytes match the builder buffer exactly,
including the prefix and both CRCs. The simulated receiver follows the
advertised 14-bit upstream limit, rather than the bench's default 15.

The bench still schedules training phases, models the SACHEM signal
processing and carries the data. This is not autonomous training from
cold boot or sync with a commercial DSLAM.

### Share the firmware capability state

Add `--shared-capabilities` to the command above. The original firmware
initializes one capability container before C-MSG1 and carries it through
the first reply, MEDLEY, rate adaptation and final bit loading. Two
details mattered:

- The firmware adds trellis overhead itself when capability 21 is active.
  Passing the gross count added it twice. At the fixed-rate checkpoint,
  the original allocator turned 1672 net bits into 1785 gross bits.
- The simulated peer reserves the downstream pilot. Run the original
  deactivation routine for `DATA_ON_DS_PILOT` (the G.hs branch at
  `0x1f254`) to represent that choice. Otherwise the stock defaults assign
  two data bits to the pilot and the peer rejects the reply.

The shared path leaves all transmitted fields and CRCs untouched.
The bench still has to allow the observed pilot-gain difference; the
shared container does not make that difference conformant.

### Upstream rate on the simulated line

With all native reply options above and the lab-only pilot tolerance,
the default line noise setting (0.002) and 6 dB target margin negotiate
7616/544 kbps. Change the simulated noise to 0.0002 with the same gain,
delay and target margin and the link negotiates 7616/1024 kbps. The
cleaner run carries 8 KiB of pseudorandom AAL5 data byte-for-byte in each
direction without frame CRC errors or uncorrectable blocks. The
advertised upstream limit remains 14 bits per tone: 544 kbps was a
line/offer result, not a firmware rate ceiling. Neither result establishes
rates on physical copper.

### First-rate timer interrupt checkpoint

Add `--native-rate1-timer` with `--native-rate1`. After serializing the
58-byte first reply (464 one-bit symbols), the bench advances a logical
symbol counter to the original timer compare, 474. The guest registration
(`0x11914`) and IRQ dispatcher (`0x11a28`) post a native deferred event.
The harness queues it at the RTOS boundary and runs the guest event's
virtual method. Through the fixed-pilot callback at `0x2b408`, the guest
writes the counter-reload command `0x8000`. No event is posted early, and
the masked interrupt cannot post a second event. This is a timer/IRQ
checkpoint, not a native sample clock or a complete transition to MEDLEY.

### Strict pilot gain remains unresolved

With shared capabilities the strict peer reads an unchanged CRC-valid
R-B&G with b=0 and gain 483 on tone 64. The native idle-tone path
(`0x9b4a`) writes Q4 gain −8 before quantization. The 217 loaded data tones
in the default adaptive run give RMS gain 528; their geometric mean is
about 521 and their arithmetic mean about 524. Neither mean explains
the advertised pilot value. The builder's inactive-pilot branch would
emit fixed unity (512), not the measured RMS either. No strict fix is
claimed: the compatibility option still changes only the simulated
peer's acceptance threshold.

### Measurement-complete interrupt checkpoint

With `--native-measurement-irq`, feed the same PCM-derived FEQ error
statistics through the guest's MEDLEY measurement-complete IRQ instead
of calling SNR conversion and Bigi directly. The native exchange callback
at `0x2b2bc` turns off the modeled logger, converts its statistics, and
runs native bit budgeting. The harness checks that no deferred event or
capacity calculation occurs before completion and that the masked IRQ
does not post again. The measured Q4 SNR is read before bit budgeting.

This still begins at a prepared receive-channel checkpoint, but the guest
now creates its own 280-tick timer via `0x1975c`; only the OS queue and expiry
delivery are modeled. The timer's original virtual event method dispatches
`0x2b650`, clears the pending flag and installs `0x128:7` itself. The
guest's `0x14ea4(11, 1, 3)` then changes the modeled control halfword from
`0xa045` to `0xa07b`, preserving everything outside the low six bits.
The interrupt is not enabled and the control word is unchanged before
timer expiry. This is a descriptor-relative register operation, not proof
of its absolute address or analog effect.

The original caller is the state-zero branch of the category-8
`0x168:0` handler `0x31680`, which calls `0x2b5f0`. Its RX setup and
logger startup before timer creation are not run in this checkpoint.
The timer handler is deliberately stopped at `0x2b688`, where it next
loads the `itf+0x74` TX channel and its vtable bounds for the `0x2c000`
table builder; `itf+0xdc` supplies the following command/FIFO object.
Neither this code nor the analog acquisition is modeled here. The bench
still provides the initial MEDLEY accumulation and measurement-complete
event.
