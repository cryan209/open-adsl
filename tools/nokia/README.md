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

With only these probes enabled, the bench reached 7616/544 kbps and
carried 256 AAL5 bytes each way. Later channel analysis and rate choice
run in software in this configuration. Use `--native-dispatch` below
to keep the firmware involved through runtime entry.

### Pilot timer and modem event dispatch

```sh
python -m tools.nokia.training "$ROM" --native-timers --native-reverb
```

`--native-timers` includes the monitor. It lets the original timer start
routine (`0x1975c`) allocate its callback object and arm a one-shot timer.
The bench supplies the RTOS clock and queue services. The firmware timer
task (`0x703c`) builds a 16-byte event and frees the pool slot. The modem
task (`0x14a70`) receives it and dispatches through `0x110d0` and the
callback object's virtual method to `0x31334`. Each task runs until its
next blocking wait. The checkpoint enables dispatch on an active modem.

The callback increments the receiver counter, requests two receiver
services (modeled as successful), and decides whether to rearm. From
reset it fires at ticks 150, 450 and 750. Starting the counter at two
in a test gives just the first expiry. The bench uses the cleared
active flag to release R-QUIET2 and begin R-REVERB1. This mapping and
one RTOS tick per unprefixed DMT symbol are bench assumptions. The
physical tick duration and actual transmitter trigger remain unverified.
Later training phases still use the bench schedule. The separate startup
registers programmed during message transmission are outside this model.

### Run the native dispatcher through SHOWTIME

```sh
python -m tools.nokia.training "$ROM" --native-dispatch --allow-nokia-pilot
```

`--native-dispatch` includes the pilot timers, native transmit mapper,
shared capabilities and all four native replies. The separate pilot option
relaxes the simulated peer's gain check. Strict checking remains the default.

The bench seeds modem state 4 at the G.hs handoff. Event zero at
`0x2cb80` enters state 6. The guest supervisor and modem task stay
live through runtime entry. Pilot lock and REVERB acquisition signal
the supervisor. The ROM dispatcher (`0x11a28`) posts events for the
modem task (`0x14a70`).

- **Upstream PCM.** The SACHEM transmitter in `training_tx.py` replaces
  the bench remote transmitter for the full training interval. Startup
  code at `0x31038` uploads a 73-word sequencer program and the
  REVERB map. The emulator renders the mapped tones and reverses
  their signs for SEGUE. MEDLEY advances 64 bits per symbol through
  the 63-bit PRU period initialized by the guest at `0x15540`.
  During MEDLEY the ROM rebuilds and uploads the next REVERB map
  at `0x2b6ac` and `0x2b6b8`.
- **REVERB acquisition.** The listener at `0x2adac` starts in state 2
  after C-RECOV. The emulator invokes the initial logger arm with the
  arguments from `0x2ac4e`. Each retry executes the ROM rearm at
  `0x2aeda`. Monitor word `0x1ab5` selects 32 symbols per window.
  The ROM checks tones 40, 56 and 64 plus a bench list of 72, 88 and
  104. Its decision at `0x2d664` must return 11 and take the
  C_REVERB_FR1 branch before equalizer training starts.
- **Rate exchange.** A modeled demapper interrupt invokes the native
  receiver through its virtual method at offset `0x18`. When the guest
  needs a reply, the emulator saves its CPU context and stack, then
  resumes that call when the wire is ready. The ROM selects the reply
  and retains the negotiated options. `TrainingSachem` clocks the FIFO
  from completed TX symbols. The four bursts drain in 464, 15, 9 and
  512 symbols. The first waits for the guest compare at symbol 474.
  The others signal the transmit sequencer at `0x31680` on drain
  through register `0x168`, bit 0. The transmitter reads the guest
  state to select adaptive rates, second rates or bits and gains.
  It waits for a suspended guest callback before each reply.
  The final SEGUE waits for the TX completion mask to be armed.
- **MEDLEY.** After R-RATES1 the guest checks capability 30 at
  `0xf9f8`, clears and enables the logger, selects pilot 64 and calls
  `0x14ea4` to update the monitor. The bench maps those writes to
  offsets `0x600/602/604`. The completion handler uses the same FEQ
  descriptor to stop logging. Disabling capability 30 blocks this path.
  The transmit sequencer starts the 280-tick timer.
  The logger arms at R-MEDLEY symbol 290. The receiver counts only
  samples taken while the logger is active, preserving the C-MEDLEY
  reference sequence index. The 512th sample completes the window and
  triggers the native capacity calculation. Rate selection reuses the
  result when the wire is ready for R-MSG-RA.
- **Runtime tone maps.** The TX channel constructor (`0x31488`) now runs
  before rate selection. Its Annex A getters return carriers 7–29. The
  simulated ATU-C uses this range for its offers and C-B&G, without
  changing the measured MEDLEY power. This is a bench configuration,
  not extra signalling over the wire. The same channel receives C-B&G
  and keeps the Annex A selection for runtime. The native demapper
  (`0xd374`) and mapper (`0x12298`) write SACHEM RAM at offsets `0x1400`
  and `0x3800`. Before handoff, the emulator checks the QAM carrier order,
  bit counts and odd-carrier padding against both negotiated tables.
  `training_runtime.py` uses the PR sign bits to generate upstream sync
  symbols and downstream sync references. The software peer computes
  its own signs independently.
- **Downstream equalizer.** At the REVERB measurement boundary the bench
  supplies the complex inverse channel. Guest `0xf414` quantizes it and
  `0xf868` writes 256 coefficients into the pilot monitor's indirect RAM.
  The original `0xfefc` reads that bank, applies the bit and gain rows
  and uploads the other bank. The emulator checks all 768 transfers.
  It decodes the signed 20-bit components and shared exponent and uses
  the new bank for data tones. The adapter accounts for normalization
  already performed by the software QAM slicer. The bench still tracks
  the pilot and supplies acquisition timing.
- **Upstream gains.** The ROM computes 256 TX coefficients at `0x10d10`.
  `training_gain.py` models the indirect RAM writes at `0x12044`: the
  guest sends three halfwords per pair and polls for completion. The
  emulator unpacks the pair and clears the busy bit on the first poll.
  All 128 transfers must reproduce the guest's coefficient array. For
  data symbols the emulator replaces the software mapper's gain and QAM
  normalization with the uploaded coefficient, using the full-rate
  reference at `0x10a18` and a constellation-dependent binary shift.
  Analog scaling is unverified. Bit swaps fall back to software TX gains
  and sync generation; the emulator does not reprogram RAM at runtime.
- **Framing.** The RX and TX setup routines (`0x1781c`, `0x179c0`) run
  through their returns. The bench transfers the four firmware-decoded
  C-RATES-RA rows to each runtime channel. The guest selects a row and
  programs RS byte counts and interleaver geometry at `0xcd78` and
  `0xed0c`. The emulator also checks the RX span, trellis enables and
  active-carrier monitor count. The remote's software framer and deframer
  use the programmed parameters after checking them against the peer.
  The modeled register descriptors are for the tested mode-3 configuration.
- **SHOWTIME.** SACHEM counts ten consecutive C-SEGUE3 reversals
  while the RX interrupt is armed. The ROM checks the options, selects
  the channel mode at `0xc97c` and uploads both runtime programs through
  `0x17cf4`. The receiver gets 45 words before C-SEGUE3 and the transmitter
  gets 37 on RX completion. The emulator checks the inferred `0xc944`
  counts (RX words 17 and 38, TX word 15) against the data path's 68
  frames per superframe before accepting each upload. These counts drive
  the remote's data/sync cadence, not a full sequencer interpreter. Ten outgoing R-SEGUE5 symbols trigger
  TX completion. The 50-tick timer runs during the first 50 data
  symbols. Upstream ATM sends idle cells until the guest enters
  state 9 and finishes runtime startup.

The emulator interprets a small subset of the uploaded programs. It
treats the low bytes of `0xc90a` and `0xc93a` as a ten-symbol SEGUE
and a 58-byte serial burst. These interpretations are inferred from
the 2230 programs and wire lengths. Startup word 61 supplies the first
SEGUE count. The 93-word exchange program uploaded at `0x31650`
supplies subsequent counts at words 12 and 40, indexed from zero.

The peripheral still models the fixed Annex A startup intervals,
20/64-symbol guards, 16384-symbol MEDLEY and 128-symbol R-REVERB4.
It assumes one tick per symbol and a 512-symbol measurement window.
Physical IRQ routing, register offsets and clock rates are unverified.
The bench supplies the peer, channel, equalizer scores and data path.
The emulator uses a software IFFT and skips some board setup, DSP
calls and background tasks.

With the native TX range, dispatch reaches 7616/512 kbps on the default
simulated line. At noise 0.0002 the link carried 8 KiB each way at
7616/928 kbps. The earlier 544 and 1024 kbps upstream results included
carriers 30 and 31, which the runtime mapper does not program. Starting
the measurement at logger arm changed the clean-line gross bit budget
from 3008 to 3004. A corrupt C-RATES-RA prevents the second rate reply.
Withholding the final TX interrupt leaves the modem in state 6. These
results use the 2230 slot 1 ROM.

### Spec audit of the firmware's output

`python -m tools.nokia.conformance "$ROM"` runs native dispatch and
checks the firmware's G.hs messages, four G.dmt replies, R-REVERB1 map
and runtime carriers against G.994.1 and G.992.1. It uses its own CRC,
parser and PRU code. It finds three deviations: the R-MSG-RA Bmax/K
relation (K leaves out the sync byte and Bmax isn't rounded), the R-B&G pilot gain (an idle-tone gain of −0.5 dB, never
gsync), and a C-B&G
with bits on carriers 30 and 31 that the firmware accepts but never maps
(its Annex A TX getters return the constants 7 and 29).
`run(..., mask_upstream=False)` reproduces the last one. Outside the
bench's G.dmt mode, a ROM test also finds that G.lite (operation mode 6)
sends R-MSG1 with bits 12–14 set, which G.992.2 reserves. The Annex B
plan (operation mode 2) transmits upstream on 29–48, not Annex B's 33–63.
Its CLR never offers Annex B. See
[docs/NOKIA-CONFORMANCE.md](../../docs/NOKIA-CONFORMANCE.md).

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
The standalone checkpoint consumes those native rows on carriers 7–29;
other entries come from the CRC-validated wire payload. In dispatch mode
only the native rows carry upstream data. Corrupting any of the three blocks on
both banks in the waveform prevents Showtime.

### Strict validation with a corrected sender

```sh
python3 -m tools.nokia.training "$ROM" --native-dispatch --d50-activation --rms-pilot
```

The optional `--rms-pilot` emulator hook runs at `0x2dd50` after the
2230 builder packs 510 octets, one per halfword, at reply + 0x14.
It computes the rounded RMS of the transmitted Q3.9 gains on loaded
tones. It replaces only the dedicated pilot entry before the firmware
calls its CRC routine at `0x2dd5e`. The guest generates R-CRC5, duplicates
the banks and drains the FIFO. The ROM on disk is unchanged. The wire
reply includes this sender-side correction.

On the default D50-triggered R04 run, the gain changed from 483 to 528.
Both ends reached SHOWTIME at 7616/512 kbit/s with strict pilot validation.
The correction and `--allow-nokia-pilot` are mutually exclusive.
Omit both for the stock strict control.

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
fields. Standalone `--native-rate1` leaves the timer pending. The
58 transmitted bytes match the builder buffer exactly,
including the prefix and both CRCs. The simulated receiver follows the
advertised 14-bit upstream limit, rather than the bench's default 15.

Standalone probes use the bench transmitter and its phase schedule.
The native dispatch test covers a simulated Annex A peer after G.hs.
Cold boot and sync with a commercial DSLAM remain unverified.

### Firmware transmit queue

All four native replies run through the original timer and queue routines.
The bench drains one word at a time until the guest clears its active
pointer. It checks that a full FIFO stalls the sender, the remaining count
falls to zero and every queued word matches the builder buffer. In native
dispatch mode the builder buffer supplies the local parameter report.
The live FIFO word drives PCM. The first burst shifts bits LSB first,
selecting REVERB or SEGUE. Later bursts map each byte to its own
four-tone bank with the quadrature bit first. SACHEM clears the full bit and
calls the guest refill routine after 16 serial symbols for R-RATES1
or one symbol for each later dual-bank word. Standalone probes drain
the queue immediately.

| Exchange | Message constructor | FIFO words |
| --- | --- | ---: |
| R-RATES1 / R-MSG1 | `0x15f38` | 29 |
| R-MSG-RA / R-RATES-RA | `0x160bc` | 15 |
| R-MSG2 / R-RATES2 | `0x15fbc` | 9 |
| R-B&G | `0x15eb0` | 512 |

The constructor selects the firmware's length getter. Reading a fixed
prefix directly from the builder hid incorrect lengths for both later
rate exchanges. Those exchanges and R-B&G carry duplicate carrier banks,
so one FIFO word yields one carrier byte after bank and bit-order checks.
The adaptive builder also posts request 11 via `0x18164`. The emulator
checks that request before releasing the first word.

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
For an unchanged reply the bench still has to allow the observed pilot-gain difference; the
shared container does not make that difference conformant.

### Upstream rate on the simulated line

With all native reply options above and the lab-only pilot tolerance,
but without `--native-dispatch` and its narrower TX carrier plan,
the default line noise setting (0.002) and 6 dB target margin negotiate
7616/544 kbps. Change the simulated noise to 0.0002 with the same gain,
delay and target margin and the link negotiates 7616/1024 kbps. The
cleaner run carries 8 KiB of pseudorandom AAL5 data byte-for-byte in each
direction without frame CRC errors or uncorrectable blocks. The
advertised upstream limit remains 14 bits per tone: 544 kbps was a
line/offer result, not a firmware rate ceiling. Neither result establishes
rates on physical copper.
