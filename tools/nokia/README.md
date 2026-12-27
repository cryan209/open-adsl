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
  At both waits (`0x3005c8` and `0x300640`) a modeled decrementer
  expiration enters the guest vector at `0x900`. The handler clears
  `0x306e84`, reloads DEC with 125000 and returns via `rfi`. The wrapper
  copies the verified bytes to `0x100` and enters `0x2000` with stack
  `0x7ffff0`. Without `--boot` this probe starts at the ZIMG entry.
  With `--boot` the R01 loader supplies the image and initial registers.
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

The [archived ITeX Linux package](https://web.archive.org/web/20040801190814id_/http://www.nzdsl.co.nz/software/other/Kernel-2.4.16.tar.gz)
contains named SACHEM routines for comparison. Firmware
binaries are not tracked in git.

### PowerPC upload handoff (2230 R04)

The host has **two upload stages**. It first chooses a small boot payload and
later chooses **one**, not both, of the larger modem binaries identified above.
The default probe starts at each stage independently and stops on the first
status read. With `--full`, PPC execution runs from `0x129de4` through both
stages to the success checkpoint at `0x12a494`.

| PowerPC inputs (bench) | Boot payload source and length | Modem payload source and length |
| --- | --- | --- |
| Bit 8 set in halfword at `0x03000000`, byte at `0x00403a84` zero | `0x234408`, `0x444` | Slot 1, `0x234c14`, `0x41b1c` |
| Bit 8 clear, or variant byte nonzero | `0x23484c`, `0x3a6` | Slot 2, `0x276730`, `0x2afda` |

For all four combinations tested, native PPC writes the first 498 selected
image bytes verbatim to `0x0500000e..0x050001ff` and reads `0x05000002` next.
The full model handles command `0x12` with a little-endian destination at
+8 and length at +12, then acknowledges immediately with bytes `65 00 01`
at +1. Command `0x14` closes an image at entry zero and gets `80 00 00`.
Both images match the source byte for byte, including the short final
batches. Slot 1 takes 3 and 541 batches, slot 2 takes 2 and 354.
Mailbox +0x1fa ends at 2. Byte +0x1fd ends at 2 with strap bit 8 set
and 10 with it clear, even when the variant forces slot 2.

`modem --host-upload` uses strap `0x100` and variant zero, carries the
512-byte mailbox and uploaded slot 1 image into ARM reset, and runs the
guest RTOS. The selector remains an independent bench input. The physical
strap, acknowledgment timing and shared mailbox state at reset remain
unverified. Earlier PPC initialization is skipped. Slot 2 stops at transfer verification. Slot 1 can continue through
training and showtime on a modeled line using the command below.

```sh
python -m tools.nokia.host_upload "$ROM" --strap 0x100 --variant 0 --full
python -m tools.nokia.host_upload "$ROM" --strap 0 --variant 0 --full
python -m tools.nokia.modem "$ROM" --host-upload --ticks 20
```

#### Slot 1 ARM boot diagnostic

At the first execute command the uploaded ARM code starts at +4. It
checks 0x1ac bytes at `0x02000000`, tests RAM from `0x4000` through
`0x1fffff` in both directions, builds a translation table at `0x180000`,
and initializes the shared mailbox. It writes status at +1 and branches
to Thumb entry `0x02000017`. The second upload receiver therefore lies
outside this payload. The emulator stops at that branch.

| Selector | Guest expected signature | Zero-filled ROM with selector |
| --- | --- | --- |
| 0x7a | 0x9b8c2f15 | 0xa4eaa7f4 |
| 0x7c | 0x3ff563ef | 0x4c2f90ad |

Without an on-chip ROM dump the guest reports `0x82` (signature mismatch,
RAM test passed). The PPC poll at `0x12b11c` requires exactly `0x80`.
The bench reports both results and supplies the modeled success byte to
continue. With `--full --boot-rom FILE --selector 0x7c` the file must
start at the ROM base and the guest must report success. A mismatched
dump stops the transfer. ROM command handling remains simulated in either case.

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

### R01 flash boot, R04 startup and activation

```sh
BOOT="$(dirname "$ROM")/1-Bxxxx110.R01"
python -m tools.nokia.wrapper "$ROM" --boot "$BOOT"
python -m tools.nokia.wrapper "$ROM" --boot "$BOOT" --board-config 0 --board-selector 0x21
python -m tools.nokia.training "$ROM" --host-boot "$BOOT" --board-config 0 --native-dispatch --rms-pilot --native-indicators
```

All three commands start the PPC at the R01 vector mapped at
`0x01000100`. The actual board reset alias and power-on strap state remain
unknown. The vector branches to `0x01002000`, sets up the MPC8xx registers,
tests the first 256 bytes of RAM and copies the 128 KiB boot sector to
zero. The emulator checks that copy before execution continues at `0x26d0`.
By default the monitor receives no serial input. Each timebase read at `0xf61c`
advances the simulated counter by 50,000 to expire the keypress timeout.

The bench constructs a volatile flash filesystem from the record layout
observed in R04's startup.cfg writes. Each 512-byte data record starts
with `40 ff`, a big-endian file ID and zero-based block index, followed
by up to 506 bytes. A directory record holds `81`, the 15-byte padded
name `image.exe`, a 32-bit length and the same 16-bit ID. R01 mounts
this volume, finds the file and loads all 910,126 bytes into RAM.
A modeled DEC expiration at `0x718c` runs the guest vector before the
handoff at `0xf7a4`. The emulator verifies every loaded byte against R04,
entry `0x270104`, r3 `0x270000` and stack `0x7ffff0`. The same RAM,
peripherals and flash continue through wrapper and application startup.

The first command stops at the first idle dispatch at `0x16244` after 62
system calls. R04 reads boot version 2 from the R01 image at `0x01000004`.
The board lookup at `0x15e2f8` falls back from the erased byte at +0x34
to the big-endian word at +0x30. Both fields are erased in this update.
With the erased word the task reaches the repeating blink path at `0x7e6c`.
The second command overlays zero at +0x30 in memory after checking the
archive hash. The third uses the same selector 0x21 for slot 1. These
inputs are bench assumptions. No archived bytes are changed on disk.

One PPC instance handles decompression, installation, RTOS system calls,
the mailbox self-test (`5a c3` at `0x0500000e`) and both transfers.
The bench maps a volatile 2 MiB flash array at `0x01020000` with
modeled IDs 89/aa, byte programming and assumed 64 KiB erase units.
Command completion is immediate for flash and CPM. The model supports
SMC1 serial transfers and SCC2 Ethernet DMA.
The scheduler offers a decrementer interrupt every 50,000 instructions
when enabled. This quantum gives no evidence for SACHEM IRQ timing.

Slot 1 boots the uploaded ARM application and returns its 512-byte reset
mailbox to the PPC. The host writes `01 00 00` at +0x4a and stores command
3 at `0x12b34c`. The wrapper CLI stops at `0x12b350`. Training delivers the host
IRQ to that ARM instance and interleaves the same PPC through showtime.
The missing on-chip ROM still requires the modeled acknowledgment above.

Each ARM timer tick allows a PPC scheduling slice. The CPUs exchange
512-byte snapshots at slice boundaries. Runtime writes to command byte
zero cause an ARM host IRQ after the slice. The PPC issues `0x31` at
`0x12b764`. The ARM writes replies at `0x5764` to mailbox +1, while the
PPC polls +3 at `0x12b7a4` and then reads +1. The model sets +3 on the
ARM write and clears it on the first PPC status read. Without that
assumption the PPC keeps retrying without consuming the reply. The
64-superframe test checks that polling continues in showtime and that
the PPC reads both `0x13` and `0x12`. Latch semantics, relative clocks,
and the full meanings of the status codes still need verification.
The separate [routed WAN bench](#routed-wan-bench-atmaal5) attaches the
PPC's ATM descriptor rings to the AAL5 line path; the mailbox is still only
the host-to-modem control path.

### Host serial console

```sh
python -m tools.nokia.wrapper "$ROM" --boot "$BOOT" --board-config 0 --board-selector 0x21 --monitor-roundtrip --console
```

The console captures bytes from SMC1 transmit buffers. The CLI escapes
control characters. CPCR command `0x91` selects the descriptor rings from
parameter RAM at `0x02203e80`. R01 sets RX/TX offsets `0x210/0x208`
relative to `0x02202000`. R04 switches to `0xdf8/0xdf0` after CPM reset.
On a descriptor poll the model transfers the buffer and clears ownership
bit 15, following wrap bit 13. Without transmit completion R01 times out
after its first output buffer.

The optional round trip queues `mo\rexit\r` for Mboot on the synthesized
volume. R01 consumes eight single-byte buffers across its four-entry RX
ring, echoes `exit` and loads R04. R04 prints the Mbridge banner and login
prompt. With the two CPUs running, bytes queued in `host.console.runtime_input`
are offered one per enabled scheduling boundary. The model fills the RX
descriptor, asserts the SMC1 receive event and posts external vector
`0x500` with SIU offset `0x24`. The RTOS acknowledges CIVR and receives
source 4. The guest handler at `0x40dc8` rearms the descriptor and the
console task echoes the character. The regression sends one character
without submitting a login. SMC1 and SCC2 share the modeled CPM vector. Baud timing,
arbitration and other CPM sources remain unverified. This console is
separate from the ARM modem UART.

### Isolated R04 Ethernet

```sh
NOKIA_ROM_DIR="$(dirname "$ROM")" python -m unittest -v test_nokia_training.NokiaTrainingTests.test_router_ethernet
```

With selector `0x21`, provisioning word 0 produces the Mbridge banner and
rejects the Ethernet IP configuration. Word 1 produces Mrouter and installs
the IP callback `0xc15ec` at `0x401990`. The firmware reads the Ethernet
address from R01 offset `0x72`, confirmed by varying that field separately
from `0x7a` and observing the source in the ARP reply. These are simulated
board settings. The actual unit's provisioning remains unknown.

`boot_wrapper(..., board_config=1, board_selector=0x21, boot=boot,
startup_cfg=cfg, mac=mac)` installs the supplied configuration bytes as
`startup.cfg` on the volatile volume and a six-byte unicast address in
the boot overlay. The test uses an indented `ip address 192.0.2.1
255.255.255.0` line under `eth`. Once the ARM is running,
`host.modem.host_link.ethernet.send(frame)` queues an Ethernet frame
without FCS. Advance the modem clock to service the queue and read the
guest's transmitted frames from the port's `outgoing` deque. The port
has no connection to a physical network.

R04 sets up 16-entry TX and RX rings at `0x02202c00` and `0x02202c80`.
The model adds padding and FCS to ingress frames, transfers one frame
per descriptor and raises SCC2 events 8 (RX) and 2 (TX) on CPM source
29. R04's handler at `0x23be0` strips four bytes from the RX length,
returns descriptor ownership and accounts for transmitted buffers.
The test checks a native ARP reply and 20 ICMP replies across ring wrap,
including payloads, IP and ICMP checksums and guest completion counts.
The model assumes clean frames already selected for this port. PHY
timing, filtering, error events and fragmented DMA remain unmodeled.

### Original web interface

With the same archived R01 loader and R04 update, start the browser relay:

```sh
python -m tools.nokia.webui "$ROM" "$BOOT" --port 8080
```

Wait for the printed URL, then open **http://127.0.0.1:8080/**. When the
firmware prompts, enter **`admin` with an empty password**. This is a fresh,
volatile lab configuration, not a claim about credentials on physical units.
The R04 HTTP task waits before opening port 80, so startup takes longer than
an ARP or ping test. The welcome page, login, cookies, graphics and CGI pages
are served by the original guest. The relay only forwards HTTP on loopback;
Ethernet frames remain inside the emulator. Changes are lost when it exits.

Without `--train`, **Statistics → DSL** shows the firmware's idle line state.
To connect it to the G.dmt bench, use:

```sh
python -m tools.nokia.webui "$ROM" "$BOOT" --train --port 8113
```

Wait for training and the printed URL (typically a couple of minutes). While
serving a request, the same simulator advances both DMT directions, the ARM
modem, and the PowerPC host; a healthy line pauses between requests. The
main page reads **upstream 512, downstream 7616 kbit/s** and the DSL page
reports **OPER / FULL** through the native driver and mailbox, not a rendered
copy of the bench result. If the PPC resets the modem, the relay continues
serving the same PPC and clocks the upload and retraining even when the browser
is idle. Add `--demo-retrain` with `--train` for a one-time downstream outage
125 superframes into the first SHOWTIME. In this mode the first epoch keeps
running between requests so the outage occurs without repeated refreshes.
The budget is 2,048 superframes per training epoch. The relay does not
bridge Ethernet packets to the WAN. Set `NOKIA_WEBUI_RETRAIN=1` when running
`test_nokia_webui` with the archived ROM fixtures to exercise this recovery.

On the original startup probe the PowerPC wrote the IMMR register during
application boot, which incorrectly cleared the chip's read-only part/mask
number in the emulator. The guest SAR initializer at `0x254b0` rejected that
revision and its ATM task spun at `0x24d28`, starving the status CGI. The shim
now preserves the low half of IMMR: with the existing `0x2101`/CPM `0x67`
profile, the guest loads its own SAR patch and the driver continues polling.
These are simulated board settings, not a dump of an individual M1122's
configuration or evidence of physical WAN interoperability.

```sh
NOKIA_ROM_DIR="$(dirname "$ROM")" NOKIA_WEBUI_LIVE=1 python -m unittest -v test_nokia_webui
```

### Routed WAN bench (ATM/AAL5)

```sh
NOKIA_ROM_DIR="$(dirname "$ROM")" python -m unittest -v test_nokia_wan
```

The bench boots the original R01 loader and R04 router with a volatile
configuration. The WAN tests exercise different PVCs:

- **Concurrent PVCs:** VCC1 uses `0/100 ppp-vc` with NAPT and VCC2
  uses `0/35 ip-llc` with static routed IP. The same LAN client sends
  a UDP datagram to the PPP network and an ICMP echo to the static
  network on each of 24 rounds. Independent ATU-C peers validate the
  IP addresses, checksums and distinct 1,200-byte payloads; the PPP
  peer requires the negotiated WAN address, while the static peer
  requires the unchanged LAN address. The downstream test holds each
  pair of replies until both are queued and alternates their ATM cells
  on the same trained G.dmt bearer. Both AAL5 reassemblers and both
  guest descriptor rings must deliver the exact replies, with no
  CRC failures, dropped PDUs or modem resets. This tests separation,
  not ATM QoS, traffic shaping or a physical DSLAM.
  On 2026-12-27 all 24 rounds passed: 28,800 payload bytes each way
  on each PVC (115,200 total), 630 cells each way on VCC1 and 624 on
  VCC2, including 1,224 downstream cell selections while both queues
  were nonempty. The first run with immediate rather than interleaved
  replies also delivered all 24 pairs, but did not overlap its queues.

  ```sh
  NOKIA_ROM_DIR="$(dirname "$ROM")" python -m unittest -v test_nokia_wan.NokiaWanTests.test_simultaneous_pppoa_and_routed_pvcs
  ```

- **Static IP on `0/35 ip-llc`:** a LAN client's ICMP request reaches a reply
  peer at the ATU-C and returns to the client. The test verifies that the guest
  reclaims both ATM descriptors.
- **PPPoA on `0/100 ppp-vc`:** the guest negotiates LCP, sends its lab-only PAP
  credentials, and gets `203.0.113.10` through IPCP. R04 requires an explicit
  `ip address 0.0.0.0 0.0.0.0` on the PVC to request automatic addressing;
  omitting `ip address` leaves it unconfigured. With `ip napt`, two LAN
  clients send UDP from the same source port to the same peer. The peer sees
  the negotiated address and two distinct source ports, then replies in
  reverse order. The test checks both clients receive their own reply at the
  original port, with valid IP and UDP checksums. Twenty-one rounds spaced
  250 modem ticks apart exercise recycling of both 16-entry ATM rings.
  The bulk variant sends 24 pairs of 1,400-byte, independently generated
  payloads (67,200 bytes upstream, 67,488 downstream including echo
  prefixes). Each LAN reply is compared byte-for-byte; no external
  network or traffic generator is required. Two cold runs passed on 2026-12-27, including
  a verified native DSP kernel run with zero reported AAL5 errors.

  The repeated-retrain stress test keeps both clients transmitting until
  two scripted downstream outages (420 superframes into SHOWTIME, each
  240 superframes long). The native PPC reloads the modem ARM twice and
  renegotiates PPPoA with a new ATU-C peer each time. Its assigned WAN
  addresses change from 203.0.113.10 to .11 to .12. On December 27 the
  native kernel test completed 19, 19 and 24 exact two-client round
  trips respectively: 124 UDP datagrams each way (173,600 bytes up,
  174,344 bytes down including echo prefixes). There were no AAL5
  errors or SAR drops before loss or in the final clean epoch. The
  test uses unique data for each epoch and checks the actual translated
  IP, ports, checksums and payloads. It asserts the same PPC instance
  and exactly two native ARM reloads. In-flight packets at carrier
  loss are not guaranteed delivered. This is simulation, not copper.

  ```sh
  NOKIA_ROM_DIR="$(dirname "$ROM")" python -m unittest -v test_nokia_wan.NokiaWanTests.test_pppoa_napt_bulk_across_two_retrains
  ```

  A separate PPP-only fault test leaves the G.dmt receiver in SHOWTIME
  and the ATM VCC up. After four exact two-client bulk rounds the ATU-C
  peer sends LCP Terminate-Request (RFC 1661 §5.5). The original router
  sends the matching Terminate-Ack and starts LCP again on its own;
  PAP/IPCP negotiate 203.0.113.77 rather than 203.0.113.10. Both clients
  reuse their source ports with distinct epoch-tagged, 1,400-byte
  payloads. In two cold runs, all eight two-client rounds passed:
  22,400 bytes up, 22,496 down, zero AAL5 errors or SAR drops. The
  guest acknowledgment was 13 modeled RTOS ticks after the request;
  fresh LCP/IPCP was open after 1,051 ticks (about 1.05 seconds of
  simulated time); first exact replies for both clients after 1,176
  ticks. The test asserts no carrier loss, SET.CLOSE, or modem reset,
  and retains the same ARM and PPC instances. It does not claim this
  delay as a measurement on real copper.

  ```sh
  NOKIA_ROM_DIR="$(dirname "$ROM")" python -m unittest -v test_nokia_wan.NokiaWanTests.test_pppoa_napt_session_restart_without_carrier_loss
  ```

`tools/nokia/sar.py` models the queue interface of the ATM microcode R04
loads. The guest kicks TX through CPCR; the model segments the owned
descriptors into AAL5 cells and reassembles cells from the DSL receiver into
the RX descriptors. CPM source 21 and the completion ring notify the guest
in both directions. AAL5 reassembly failures are counted in both
`aal5_errors` and `dropped`, even when no complete PDU reaches the guest.
Those counters persist after channel close or retrain. Retraining discards
partial PDUs and wire queues. The ATU-C peers only exchange cells over the simulated
line; no host network sockets or external authentication services are used.

At each downstream superframe, SACHEM `0xc00` bits 14 (fast) and 13
(interleaved) reflect the receive ATM delineators. The PM interrupt also
carries the interval's delineated-cell counts, including idles, at `0x540c`
(fast) and `0x5408` (interleaved). The ARM uses both sources to detect loss
of cell delineation and publishes its own defect bitmap. Missing inputs
made R04 report an interleaved defect (`0x08`) on an intact line and send
`SET.CLOSE` after five consecutive defect polls.

In the downstream-outage regression, the receive delineator loses lock,
the native host sends `SET.CLOSE`, and the ARM clears SACHEM `0x32` at
`0x25e98`. The host then disables the SAR and pulses the active-low reset
on Port C (`0x02200976`, mask `0x0080`). The line epoch stops at reset.
The PPC keeps running and uploads both images over the mailbox, using the
same modeled ROM acknowledgments as cold boot. The ARM starts again from
the uploaded image's reset vector and receives a fresh activation command
from the PPC. The reset also discards wire-side SAR cells and partial AAL5
packets without changing the PPC's descriptor ownership. The PPPoA recovery
bench supplies a fresh G.hs/G.dmt epoch on the same router, negotiates a new
PPP session, and checks UDP round trips through NAPT for both LAN clients.
The PPC is not rebooted and keeps its volatile configuration. A separate
`ip-llc` probe also passed a routed ICMP round trip after the same retrain.
The WAN test harness starts the second epoch explicitly. The trained HTTP
relay handles the same modem reset automatically without the WAN peer.

Runtime PVC changes, OAM channels, UTOPIA pin timing, and hardware shaping
are unmodeled. The loopback-only web relay does not attach the WAN bench.

### Booted G.hs receiver through simulated showtime

```sh
python -m tools.nokia.training "$ROM" --host-upload --native-dispatch --rms-pilot --native-indicators
```

With both flags `--host-upload --native-dispatch`, one ARM CPU runs
from slot 1 reset through G.hs, training, showtime and EOC. The booted
path does not create a NativeHandshake checkpoint. The bench supplies
the central peer, sample clock, FFT, signal detectors, demapper and
data path. The PPC upload and modeled ROM acknowledgment are described
above. The other native training modes below remain useful as isolated
firmware probes.

The R04 slot 1 guest receives host command 3 after reset. Its RTOS and
SACHEM logger run on downstream PCM after line delay, noise and gain.
The adapter doubles the sample rate by linear interpolation and assumes
one RTOS tick per millisecond. On the default line the guest scans
seven bins, then 255 bins, then bin 40. At tick 167 it clears bit 0
of DPLL register `0x26a`. A fourth logger window ends at tick 470.
It uses mask `0x40` at `0x12a` and control `0x1a34` at `0xe00`.
The model returns 16 symbols of measurements through the same aperture
as the earlier bit 7 events and posts bit 6 at `0x128`. The guest
reads bin 40 again and toggles the DPLL. At tick 550 it arms bit 2
of `0x11a`. The bench requires this RX subscription before counting
50 ms of continuous C-TONES. Silence alone leaves the loop open in
the 278 ms regression case.

At tick 560 the guest releases FIFO reset. The line adapter projects
each received 256-sample grid period onto carriers 40, 56 and 64. It
compares their combined polarity to the first period after reset and
packs one decision per period, least significant bit first. This is a
model of the demapper. The physical threshold and combining rule remain
unverified.

`Modem.receive_words` posts bit 2 at `0x118` and `0x104`. The ARM
handler at `0x23d7c` checks `0xd00` bit 1 for empty and reads up to nine
halfwords at `0xd02` into its alignment buffer. It counts votes across
eight samples per bit. On the default line the first three bursts have
constant polarity and the fourth spans the beginning of C-GALF.
Two guest matches of `0x7f` at `0x24144` lead to the subscriptions at
`0x24354`. The change at `0x11a` from 4 to 7 drives R-FLAG1 at tick
799.

With this receiver the central transmitter finishes the current GALF
octet before switching to FLAG. The adapter interprets the guest write
of 25 to `0x25a` as a grid offset from the start of the last 144-period
burst. This skips nine further periods modulo 64. The register timing
is inferred from the bench. The handler at `0x247e8` now gets four
halfwords per octet. It votes on groups of eight samples at `0x246ac`
and decodes phase changes at `0x24718`. On the default line the ARM
comparison at `0x24840` sees `81 81 7e`. The resulting bit 0 enables
at `0x122` and `0x13a` mark readiness at tick 845.

The booted guest continues receiving C-FLAGs while its RTOS runs.
At tick 1360 on the default PCM line it programs 40 octets at `0x21a`
and writes 20 little-endian phase words through `0xd06`. The bench
buffers the entire frame and plays the guest phase bits directly on
the upstream carriers, preserving polarity at the octet boundary.
The FIFO capacity and drain timing are modeled. A separate differential
decode and FCS check records the CLR payload for inspection.

```text
03 01 0f 00 41 4c 43 42 00 00 c0 80 84 89 d2 da
01 0e 0f 00 41 4c 43 42 81 89 01 17 c0 01 07 c0
```

The simulated ATU-C accepts CLR at 1955 ms and replies with CL.
The same ARM guest receives CL through its demapper FIFO. The bench
clears `0x218` and raises bit 0 at `0x138` after each complete phase
burst. The handler at `0x239dc` can queue another burst immediately.
The following times are simulated RTOS ticks on the default line.

| Guest transmission | Queued | Octets | Completion |
| --- | ---: | ---: | ---: |
| CLR | 1360 | 40 | 1956 |
| ACK(1) | 2270 | 10 | 2431 |
| MS | 2431 | 16 | 2668 |
| R-GALF2 including four flags | 2775 | 8 | 2906 |

The bench checks guest output and reports the selected mode. Its
parallel receiver logs incoming frames independently, so its timestamps
can lag the guest decision by a trailing flag. The boot path uses no
checkpoint message composer. The same guest consumes the quiet interval
and detects C-PILOT1 on bin 64 at tick 3005. The follow-up measurement
ends at tick 3009 with native monitoring enabled. Logger bit 7 uses the
low exponent in `0xe00`, while bit 6 uses bits 7–10. For `0x1a35`
these give 32 and 16 grid periods respectively.

With `--native-dispatch` the same booted receiver continues through
the three pilot callbacks at ticks 3159, 3459 and 3759. The RTOS timer
advances at the modeled 1 ms rate during R-QUIET2. The bench checks
that the booted callback owner's active byte at +0x20 has cleared
before releasing quiet. The default line takes 3234 unprefixed grid
periods after the monitor window.

At tick 2987 the booted ARM had already written its startup mapper at
`0x3800` and sequencer at `0x3c00`. The model reads the 73 sequencer
words and checks the SEGUE count at index 61. It uses the booted
mapper's bits 9 and 8 for I/Q signs through R-SEGUE1. The upload
contains additional tones outside the simulated upstream band of
7–31. The bench filters them, ignores bit 11 on the message banks
and models the IFFT, level and stage durations. The physical band
selection and transmit trigger are unverified.

The strict-peer example above uses an RMS pilot correction. To leave
the ARM's pilot gain untouched, substitute `--allow-nokia-pilot` for
`--rms-pilot`. This relaxes the simulated peer's gain tolerance to
1 dB. With the original pilot and a four-sample, 0.02 gain echo, the
software ATU-R canceller recovered both 256-byte AAL5 payloads in
six superframes. The ARM receives the analysis windows during this
test. The bench still fits and applies the cancellation filter.

A software detector checks broadband REVERB coherence on the PCM
line. The modeled sequencer samples this decision every 32 periods
using the low exponent in `0xe00`. With the default PCM line the booted guest gets bit 0 at
`0x138` at tick 3885 and programs `0xe0e` through 0, 8, `0x1008`
and `0x5008`. The bench interprets the low nibble as a window exponent,
averaging squared FFT magnitudes in ADC units across the accepted
block and the 255 following REVERB periods. Scaling, event source,
and window timing are unverified.

At tick 3944 bit 5 at `0x128` invokes `0x31398`. The loop at
`0x19bc4` calls `0x19ac8` with tone index minus three. Each 32-bit
value occupies two halfwords at `0x1c00 + 4 * (tone - 3)`, high half
first. The guest accesses 241 distinct rows and arms bit 6 at
`0x12a`.

With native dispatch, the guest continues receiving
PCM during the interval previously skipped before R-REVERB2. The bench
posts sequencer interrupts at R-REVERB1 offsets 1152, 4736 and 6272.
These are modeled offsets 128 periods after the nominal C-PILOT2,
C-REVERB2 and C-PILOT3 boundaries. They are unverified on silicon.
The handler at `0x29870` selects echo measurement, starts the delayed
channel measurement and then advances to message exchange. Its timer
callback at `0x29920` arms the channel logger after 20 ticks.

| Measurement | Periods | Completion tick |
| --- | ---: | ---: |
| Pilot rescale | 16 | 3957 |
| Echo | 256 | 4085 |
| Channel | 256 | 4936 |

The ARM writes port 6 rows 256–511 during channel processing and
port 14 rows 2048–2175 at tick 5222. The software equalizer still
provides the two vote banks. The booted guest receives 67 batches
of 16 halfwords through the RX FIFO. Its 58-byte R-RATES1 reply and
DSTU fields (90, 3, 160) drive the serial waveform. The bench checks
both CRCs and the echoed offers against the ARM's accepted payload.
It clocks 16 prefixed symbols per word. When the bench echo canceller
is enabled, the analysis clock also advances during R-ECT.

At the end of R-RATES1 the modeled compare posts bit 7 at `0x128`.
The booted guest reloads the counter through `0x206`. TX sequence
bit 0 at `0x168` then dispatches MEDLEY setup. On the default line the
guest writes `0x11b5` to `0xe00` at tick 5922, then `0x11bb` at
tick 6202. The model uses the low exponent 11 for 2048 received
symbols, retaining the C-MEDLEY reference index while waiting for the
guest. Measurement ends at tick 6706. The software meter estimates SNR
directly from PCM correlation and energy sums. It packs normalized
per-tone error using the standalone capacity probe's scale. The ARM
reads rows 38–255 and builds both banks of R-MSG-RA and R-RATES-RA.
The model reads the PRU sequence from guest memory at `0x7d382`
and uses the new mapper's active upstream band of tones 7–29.

On the default line the ARM reports a 2908-bit initial budget, 217
loaded tones and attenuation code 13. The previous parallel checkpoint
quantized PCM moments and ran a separate channel analysis before
supplying SNR. That gave 2791 bits initially and 2961 after rate
adaptation. The difference measures sensitivity to the logger model.
Neither measurement establishes the hardware scaling.

The booted ARM receives C-MESSAGES-RA in seven batches of 16 words
and one of 18, then C-MESSAGES2 in three batches of 16 and one of 25.
The default R-MSG2 reports 3018 bits and selects option 1. The ARM
supplies both R-MSG2/R-RATES2 and R-B&G to the simulated transmitter.
At `0x2dd50` the adapter captures the 218 downstream allocation rows.
With `--rms-pilot` it also changes the pilot gain before the guest
computes R-CRC5. The bench verifies both 512-byte banks, the CRC,
the data allocation and the selected trellis bit budget.
The call at `0x17966` reads the channel halfword at +0x64 through
`0xcbe8`, then scales it by 64
for the RX monitor. The runtime check compares this with the active
carriers in the programmed map.

After R-B&G, the ARM enables bit 2 at `0x162`. C-SEGUE3 posts that
bit at `0x160` (summary bit 11). The ARM then switches `0x20e` from
127 to 68 and arms bit 2 at `0x16a`. R-SEGUE5 completion posts the
corresponding TX interrupt at tick 10250 on the default line. The
booted ARM enters state 9 at tick 10300. User traffic waits for state 9. The
host-upload CLI with native dispatch observes six superframes to
include payload after the modeled 50 ms startup delay.

The runtime reads both QAM maps from the booted SACHEM and checks
the ordered carrier allocations against the negotiated tables. On
the default line eight RX control words differ from the checkpoint.
TX map words agree. The model checks the booted runtime programs
at `0x4000` (RX) and `0x3c00` (TX) for termination and 68-frame counts. Controller
descriptors at `+0x158` and `+0x24a0` identify the framing registers.

| Function | RX | TX |
| --- | --- | --- |
| Interleaved K and parity | 0x900/902 | 0xa00/a02 |
| Fast K and parity | 0x904/906 | 0xa04/a06 |
| Bank control | 0x908 | 0xa08 |
| Codeword and interleaving geometry | 0x920 | 0xa20 |
| Trellis enable | 0x402 bit 15 | 0xf00 bit 0 |

RX monitor enable and count use `0xe04` and `0xe02`. The software
mapper takes its gain corrections from port 14 rows 2048–2175,
checked against all 256 ARM coefficients at controller +0x689c.
The software FFT and guest logger have different phase and amplitude
references. For each loaded carrier the model multiplies the measured
REVERB inverse by the ratio of port 6 row k to row 256+k and compensates
for the slicer's constellation scaling. This uses the booted FEQ bank
change while retaining the software channel estimate.

The booted RTOS continues on the TX sample clock during showtime.
With native indicators enabled the model posts bit 4 at `0x148`
(summary bit 8) on entry to clear the statistics inhibit. Subsequent
RX sync intervals drive the guest using the modeled period and
count at `0x541a`. The 64-superframe packet regression covers
one periodic sample at the provisional 1000 ms setting. It also
checks that injecting seven errors yields seven at statistics
offset `+0x6c`. The ARM writes `0x8000` then zero to `0x94000010`
at ticks 10499 and 10999. The output function is unknown. These
writes do not establish the statistics IRQ period.

The bench
supplies the startup transmitter, sustained tone detection and the
modeled ROM acknowledgment described above. The observed 7616/512 kbit/s
uses the RMS pilot correction. It is a simulated result.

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
one RTOS tick per unprefixed DMT symbol are standalone checkpoint
assumptions. The booted path above uses the fractional grid clock. The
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
  In standalone checkpoint runs the logger arms at R-MEDLEY symbol 290. The receiver counts only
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

### R04 SACHEM setup and statistics timing

The reset and training probes cover different parts of startup.
`test_reset_interrupt_and_line_setup` boots the ARM from its reset vector
with both selectors, sends mailbox command 3 and runs the RTOS until the
first logger arm. The training checkpoint recreates the relevant register
descriptors and runs the original RX and TX configuration routines.
Offsets below are bytes from the SACHEM base.

| Offset | Evidence | Interpretation |
| --- | --- | --- |
| `0x102` | `0x117c4` binds the descriptor. `0x17762` and `0x2faca` pass `0x0c7c` to `0x11be0`. The call at `0x30334` passes `0x0df2`. | Main IRQ mask. Bit 8 enables the group at `0x148` before state 9. |
| `0x14a` | Cleared during activation. The state-9 statistics subscription sets bit 4. | Local mask for `0x148`. Both masks must pass for the training bench to post statistics. |
| `0x20e`, `0x24e` | `0x17800` writes the low seven bits. TX/RX progress from 127/127 to 127/68 at `0x2b52a` and 68/68 at `0x3025e`. | Sync periods. The 68 matches the runtime programs. |
| `0xc04`, `0xc06` | `0x18314` initializes `0xc04` to `0xffff`. RX setup calls `0x1839c` at `0x17936`. | Receive TC output shaper. |
| `0xc44` | `0x17b74` packs two five-bit fields, bit 10 and mode bits. The reset trace gives `0x07bc`. | UTOPIA addressing and mode. |

The archived ITeX `itex1483-2.4.16.o` names the corresponding routines
`setMaskMainIrq`, `setSyncPeriod`, `RxTcLayer::programOutputShaper` and
`programUtopia`. The shaper at x86 `.text+0x28760` uses the same double
at `.rodata+0x7aa8` as R04 at `0x18414` (ARM stores the high word first).
For selected row fields F, I and S at +0x10, +0x12 and +0x15 relative
to the channel plus eight times the row index, R04 writes

- `0xc04 = trunc(57634.32 / max(F, I)) - 1` for a nonzero maximum.
- `0xc06` bit 0 for F ≤ 53 and bit 1 for I × S ≤ 106. The ITeX
  second threshold is 53, so the ARM result matters here.

`test_sachem_line_divider` sweeps I from 1 through 255 and checks
mixed rows around both thresholds. At 7616 kbit/s the bench sees
`0xc04 = 241` and `0xc06 = 1`. The emulator records these settings
without simulating cell pacing. None of these writes establishes a
statistics clock. The [statistics IRQ trace](../nokia_d50/README.md#r04-statistics-irq-timing)
describes the first inhibited callback. The
[SpeedTouch Home report code](../nokia_d50/README.md#speedtouch-home-hardware-seconds)
provides the strongest evidence for the one-second bench default.
The [ITeX driver comparison](../nokia_d50/README.md#timing-evidence-from-the-itex-linux-objects)
gives a separate policy-based clue and the alternative periods.

#### ARM timer and SACHEM clock controls

R04 loads 4416 from `0x414bc` at `0x33c82` and calls `0x2160` with
selector zero. The writes are a reload of `0x1140` at `0x84000108`
and control `0x48c0` at `0x84000100`. The elapsed-count routine at
`0x21b0` computes `(ticks + 1) * reload - 1 - downcounter`, reading
ticks at `0x3d6bc` and the low half of `0x8400010c`. A 4.416 MHz input
would give a 1 ms tick. The firmware trace does not measure that input.
The other two aligned literals of 4416 at `0x18470` and `0x184b8` are
the TX TC object's virtual table address. Its first entry points to
the Thumb destructor at `0x18478`.

`test_arm_timer_and_sachem_clocks` halves the reload in guest RAM
before reset. Through the first logger arm, both runs require the
same number of injected ARM timer expirations and issue identical
SACHEM writes. This checks software dependencies only. ARM timer
IRQ mask `0x20` is separate from DSP IRQ mask `0x40`.

The SACHEM block at `0x260–0x27a` matches the ITeX 1483 `Dpll`
constructor at .text+0x1af00. Both startup passes write 1 to
`0x26a` (disable at `0xe140`), then `0x184` to `0x26e` at `0xe070`.
The RX and TX interrupt source setters at `0xe09c` and `0xe0b8`
set bits 4 and 5 in succession, producing `0x194` and `0x1b4`.
Those changes select sources. No observed write ties the ARM reload or PLL setup to
the statistics interrupt at `0x148` bit 4. In particular a 1000-tick
mailbox publication interval is compatible with either IRQ period.

#### DPLL control at 0x26e

R04 binds this halfword at `0xdf5c` to the Dpll descriptor at object
offset `+0x30`. ITeX 1483 does the same at .text+0x1af79.

| Bits | Observed use |
| --- | --- |
| 4 | RX source. Argument 0 sets the bit, 1 clears it. |
| 5 | TX source. Same polarity. The handshake calls at `0x1dd46` and `0x1dd54` select RX 0 and TX 1. |
| 0–3 | SpeedTouch 330 Rev 4 identifies RX filter, TX filter, RX interpolator and TX interpolator signs respectively. R04 sets only bit 2 of these four. |
| 6–7 | D50 network-side builds set bit 6 and customer-side builds set bit 7. SpeedTouch Rev 4 can clear both. Exact function unknown. |
| 8 | Set in every initial value compared, including the manual sign path. Function unknown. |
| 9–15 | Written clear at initialization. Their function and whether they are writable on silicon remain unknown. |

SpeedTouch GV8B and KHDS retain the assertion naming the two choices
`REGISTER` and `DPLL`. Its order alone does not establish the enum values.
Both write `0x184` at `0x4e1f4` and call the source setters with zero.
GSV7 binds the register at `0x27304` and writes the combined `0x1b4`
directly at `0x27424`. These three Home images agree on the initial sign and high bits.

`test_dpll_sources` runs the ARM constructor, initialization and loop
closure with the board callback stubbed and codec completion supplied.
Changing overlay mode changes the gains written to `0x260/0x262` from
`0x1e8/0x60bf` to `0x14f/0x416e`. Loop closure clears bit 0 of
`0x26a` and leaves `0x26e` at `0x1b4`. Single-bit inputs confirm
the source setters preserve all unrelated bits in the modeled bank.

The separate training checkpoint stubs loop closure. Its guest access
trace in `test_showtime_statistics_irq` sees no read or write of
`0x26e` during statistics setup or callbacks. This excludes a software
period selection through that register on the traced path. A fixed
hardware function of the constant bits cannot be inferred from these
images, so they do not distinguish 1000 ms from 59 superframes.

#### DVCO comparison across SACHEM devices

SpeedTouch 330 Rev 4 provides names for the low bits. In the decoded
`ZZZLP2.eni` image (offsets relative to `0x10000000`), the constructor
at `0x7a86e` binds Dpll+0x20 to `0x26e`. The menu switch at `0x5cd34`
maps indices 67–70 to `RxFilterSign`, `TxFilterSign`, `RxIntSign` and
`TxIntSign` (0 positive, 1 negative). The lookup at `0x5d824` uses
`0x2c0 + 4 * index`, matching the flags at `0x3cc–0x3d8` read by
`0x7a8bc`. Each enabled value at flag+2 shifts by 0, 1, 2 or 3.
The diagnostic at `0x7a9c0` calls this manual DVCO configuration.
The code ORs in bit 8 before writing the result. This supports the
same sign interpretation for M1122 by analogy across revisions.

| Firmware | Initial word before source setters | Evidence |
| --- | --- | --- |
| M1122 R04, ITeX 1483, SpeedTouch USB KQD6 | `0x184` | KQD6 binds at `0x6782c` and writes at `0x6787c`. |
| SpeedTouch 330 ZZZL defaults | `0x184` or `0x103` | Rotor or interpolator respectively, selected by the analog front end (AFE). |
| SpeedTouch 330 ZZZL manual | `0x100–0x10f` | All 16 binary sign combinations. Both source setters subsequently add `0x30`. |
| D50 DMT4F and DMT4FI | `0x144` | 10 network-side objects in R5.1, R5.1.2, R9.1.3, 11.1.0 and 11.1.1. |
| D50 DMT4F CPE | `0x184` | Three customer-side objects in R5.1.2, R9.1.3 and 11.1.0. |

In D50 11.1.0 `Dmt4f.o`, the PowerPC constructor loads `0x26e` at
.text+0x3acac and `Dpll::init` loads `0x144` at +0x3adcc.
The corresponding CPE initializer loads `0x184` at +0x29678.
All 13 objects and the Rev 4 subscription at `0x717aa` use status
`0x148`, bit 4, mode 8. The shared subscription
does not establish the hardware period.

##### SpeedTouch 330 Rev 4 front-end selection

Without manual sign overrides, the choice follows **rotor versus
interpolator**. Both POTS and ISDN support both paths. Offsets below
are relative to the decoded ZZZL image base. The menu at `0x5a0fe`
pairs each numeric ID with an AFE name. The factory at `0x8a018`
constructs the selected object, stored at interface offset `+0x12c`
by `0x3c49a` on the direct path.

| AFE ID | Menu option | Constructor | Method at vtable +0x54 | Initial → after RX/TX selection |
| --- | --- | --- | --- | --- |
| `0x404` | POTS rotor | `0x88b3c` | `0x89200` returns 0 | `0x184` → `0x1b4` |
| `0x405` | POTS interpolator | `0x89218` | `0x89648` returns 1 | `0x103` → `0x133` |
| `0x407` | ISDN rotor | `0x89660` | `0x89b44` returns 0 | `0x184` → `0x1b4` |
| `0x408` | ISDN interpolator | `0x89b5c` | `0x89f90` returns 1 | `0x103` → `0x133` |

The call at `0x7a986` dispatches through that slot via `bx r1` at
`0x2739e`. An independent call at `0x80c7e` selects the diagnostic
`USING ROTOR` or `USING INTERPOLATOR`. Manual configuration bypasses
this choice for the DVCO write. The default words differ by XOR
`0x087`, changing three signs and bit 7 together. This associates
bit 7 with the rotor preset on Rev 4 without isolating its electrical
function. Bit 8 stays set. The M1122 value matches the rotor preset,
but this alone cannot identify its analog front end.

`test_speedtouch_signs` supplies allocation storage and executes the
factory, constructors, virtual calls and register writes. For each ID
it also runs the separate PM subscription and callback fragments.
The first callback clears the inhibit at PM+0x80. The next obtains
the fixed base `0x4400` from `0x85030` and adds the sample at `0x4420`
to PM+8. The test stops after that addition. It supplies callback
entries, so the identical results cannot distinguish 1000 ms from
59 superframes (1003 ms). No timing selector surfaced in these paths.

Run the comparison with the local USB images and D50 release archives.

```sh
DSL_CPE_FIXTURES=specs/pdfs/dsl-cpe/local D50_ROM_DIR=specs/pdfs/dsl-co/local/nokia-d50 python3 -m unittest test_sachem_dvco
```

#### SpeedTouch 330 Rev 4 hardware seconds

`test_speedtouch_rev4_pm.py` runs the ZZZL Thumb callback at `0x717c0`
through both debug reports. It supplies register samples and callback
entries, stubs indicator notifications and report storage, and captures
format arguments at `0x77264`. Run it with `DSL_CPE_FIXTURES` as above.

* `0x529a0` initializes the PM and BER limits at debug offsets
  `+0x26c` and `+0x278` to 60 and disables reporting. The test enables
  both. The initial inhibit discards one callback before either count starts.
* The call at `0x71cc8` enters `0x53fa8`. It increments PM count
  `+0x268` at `0x540b8` and BER count `+0x274` at `0x54326`.
  The comparisons at `0x540c8` and `0x54696` use those counts directly.
  Both headers label their units hardware seconds. A separate debug
  timer multiplies seconds by 1000 at `0x5994e–0x59954`.
* With bit 15 set continuously at both `0xc0c` and `0xc10`, each BER
  resynchronization count is 59 in a 60-sample report and 16 when
  the test sets the limits to 17. The checks at `0x54630` and
  `0x54678` exclude the first sample of each window from these counts.
  This 59 is unrelated to the number of superframes in one IRQ.
* The aligned literal 1003 at `0x82424` is passed alongside the
  `EocRx.cc` source path in a diagnostic at `0x82416`. It provides
  no evidence for a 1003 ms timer.

The fast CRC sample at `0x4418` reaches the superframe error report
at `0x541ce`. With a synthetic error on every superframe, the guest
reports **1000** errors for 17 nominal one-second samples and **1003**
for 17 fixed 59-superframe samples. Both reports say 17 hardware seconds.
The totals are inputs accumulated by the firmware, not measurements of
the silicon. A hardware capture under continuous CRC errors without
retraining, inhibition or counter saturation could use this difference.
The M1122 uses a different statistics bank, and Rev 4 alone cannot
establish its divider.

#### DSTU showtime schedules

The dispatched bench runs the R04 TX and RX constructors at `0x1a294`
and `0x16fa0`. Both call `0xe894`, with RX registers displaced by
`0x40`. The synchronous swap at `0xea6c` writes the same packed value
to the compare and reload registers. The force operation at `0xeb08`
sets bit 15 on the reload write. `test_showtime_statistics_irq`
captures the final sequence of guest writes across the handoff.

| ARM call | SACHEM writes in order |
| --- | --- |
| RX and TX force, `0x2b4d8`, `0x2b4f8` | `0x246 = 0x8100`, `0x206 = 0x8000` |
| RX swap and sync periods, `0x2b51e`, `0x2b52a` | `0x24a = 0`, `0x246 = 0`, `0x24e = 68`, `0x20e = 127` |
| TX swap and sync periods, `0x30252`, `0x3025e` | `0x20a = 0`, `0x206 = 0`, `0x24e = 68`, `0x20e = 68` |
| TX enterShowtime, `0x30182` | `0x218 = 6` |

The apparent 4000-symbol interval earlier in training belongs to the
TX message builder at `0x1a318`. For R-B&G it splits 522 into 10 and
4 at `0x21a` and `0x21c`, then writes `floor((522 + 4000) / 128) + 1 = 36`
to `0x216`. That write precedes the final TX force reload.

`test_dstu_showtime_schedules` compares the length-prefixed uploads.
Counting words from zero after the length, TX at `0x3f50c` has
`c900` at 7 and `c944` at 15. RX at `0x3f0e8` has `c900` at 11 and
`c944` at 17 and 38. The ITeX 1483 and 1577 Linux objects and NI200
Windows driver match all 37 TX words. Only RX word 6 differs among
the 45 words (R04 `e121`, ITeX `e101`). SpeedTouch KHDS AA3.281
also matches TX and retains the same C9 values in its longer RX program.

The only nonzero C9 operand is 68, consistent with one superframe
of data. There is no visible C9 count of 59. The bench supplies a
training symbol position at `0x214` and does not execute the complete
DSTU instruction set. A separate hardware divider could still count
59 superframes (1003 ms). The trace cannot distinguish that from
the current 1000 ms default.

#### BER measurement setup

R04 binds the RX TC descriptor at object +0x10 to `0xc0c` at
`0x18278`. The constructor stores a bank pointer and a halfword index
in RAM. The descriptor at +8 targets `0xc00`. The routine at `0x18338`
(ITeX `RxTcLayer::setCellFunctions`) writes that second register.
`test_sachem_line_divider` exercises all 32 combinations of four boolean
arguments and two version modes. Bit 1 is set, the arguments control
bits 0, 8, 5 and 2 respectively, and bit 12 is clear for version mode 1.
There is no separate period argument.

`test_showtime_statistics_irq` hooks guest stores to `0xc00..0xc1f` and
`0x5400..0x54ff` from interrupt-bank creation through showtime. At
7616 kbit/s the complete sequence for bench periods 17, 500 and 1000 ms
is four halfword writes in order.

| Offset | Value | Source |
| --- | --- | --- |
| 0xc04 | 0xffff | RX TC initialization |
| 0xc00 | 0x1123 | Cell functions |
| 0xc04 | 241 | Output shaper |
| 0xc06 | 1 | Shaper flags |

The hooks exclude host-injected samples. The separate reset trace above
covers the RX TC window before training. The [ITeX replay](../nokia_d50/README.md#itex-ber-status-and-r04-interval-counts)
also found no explicit BER period. These traces cannot determine a
hardware default or exclude an undocumented effect of a control bit.
Changing the bench clock only changes when the emulator posts the IRQ.

#### R04 deliberate CRC corruption and PM suppression

`RuntimeStatistics.crc_command(opcode)` passes a decoded command to
the native EOC dispatcher at `0x31c58` using the table at `0x410ec`.
The standalone probe bypasses wire decoding and command repetition.

With host upload, native dispatch and native indicators the booted
ARM instead receives overhead pairs at `0x610` with empty status at
`0x612` bit 5. The model queues early pairs until subscription and
posts `0x140` bit 1. The guest writes the reply to `0x500` and its
repeat count to `0x508`. The model posts bit 2 after those slots drain.
Register 0 returns `0f 00 41 4c 43 42 00 00`. In the CRC regression
the central peer sends five copies while waiting for three echoes.
The ARM dispatcher runs for copies three through five. The booted
report records those calls and the observed TX and RX CRC flags.
The FIFO timing and depth remain modeled.

On the checkpoint-only path with native indicators, the modeled EOC slave accepts
three matching repetitions before dispatch. The simulated transmitter
then uses guest register `0x502` to corrupt CRCs seen by the peer.
`test_showtime_eoc_crc_commands` checks both directions and recovery.

| Opcode | Thumb handler | Effect |
| --- | --- | --- |
| `0x07` / `0x08` | `0x31d48` / `0x31d68` | Start / end TX corruption. Set / clear bits 0 and 1 of `0x502`. |
| `0x0b` / `0x0d` | `0x31d90` / `0x31dac` | Start / end RX suppression through `0x15ea0` / `0x15ea8`. The EOC latch is +0xd2 and the PM flag is +0x70. |
| `0xf0` | `0x31dd0` | End both operations. |

The separate PM+0x71 startup inhibit skips the first callback entirely.
After that, the callback reads fast and interleaved CRC counts from
`0x5418` and `0x541a` even during suppression. The raw samples reach
PM+0x66 and +0x6c and the snapshots at `0x3f630` and `0x3f65c`.
The poll at `0x15e6c` instead exposes cumulative totals at PM+0x0c
and +0x0e. Fast accumulation checks the flag at `0x15ac6`.

Interleaved accumulation depends on the DSP controller halfword at
+0x6cd4. The bench now reserves the full 0x6cdc bytes and uses the
constructor default `0x1a01` from `0x17584`. Below `0x1a03`, the branch
at `0x15af2` bypasses the flag and counts when the selected RX row's
byte at +0x15 is below 16. At or above `0x1a03` the flag controls
both paths. This resembles the [D50 CPE branch](../nokia_d50/README.md#dmt4f-cpe-statistics-and-crc-suppression)
with a different channel threshold.

`test_arm_eoc_crc_suppression` verifies 17 suppressed callbacks with
both status bits clear. Both interval counts advance. Switching the
flag just before successive bench callbacks excludes one entire batch
of 59 errors and includes the next. No timer or superframe count in
the command handlers selects the IRQ period. To distinguish 1000 ms
from 1003 ms on hardware, prefer raw samples over gated poll totals.

#### ARM interval accounting and errored seconds

The R04 ARM paths traced here give no conversion from statistics IRQs
to seconds. `test_arm_statistics_interval_accounting` calls the Thumb
callback at `0x15a68` directly, independently of the bench clock.

* The callback inverts bit 15 of `0xc0c` and `0xc10` independently.
  With the bit clear, `0x5e44` increments the first word of the
  corresponding pair at `0x3f668` or `0x3f670`. With it set, the
  companion starts counting only after the first word is positive.
  Switching back takes effect immediately. Across 21 consecutive
  flagged samples the companion increments every time, including
  samples 10 and 20. The reset at `0x5e24` clears both pairs.
* The separate query at `0x13d36` calls `0x15e6c` to copy 48 bytes
  from the statistics object at +8. With 21 samples of 28 interleaved
  CRC failures followed by one failure, only the CRC total changes
  (589). The final six halfwords retain the constructor's `0x00ff`
  values from `0x15968`. No errored-second count appears in this reply.

The only aligned address literals into the `0x3f610..0x3f677` block
in slot 1 belong to the reset, accumulator and mailbox serializer.
The [ITeX BER fields](../nokia_d50/README.md#itex-ber-status-and-r04-interval-counts)
associate these pairs with fast and interleaved receive paths.
Bit 15 set excludes that sample from the ARM running BER total.
The exact hardware condition is unknown. There is no basis here for
converting the excluded samples to unavailable seconds or choosing
between 500 ms and 1 s.

#### R04 PowerPC heartbeat

The host checks for progress. Both 500 ms and 1 s statistics intervals
pass the check. There are three separate clocks to consider.

* **Accumulation.** The ARM statistics callback calls `0x5e44` at
  `0x15df2`. With both status bits clear each accepted sample increments
  the words at `0x3f668` and `0x3f670`. Each has a companion at +4
  for excluded samples after counting has started.
* **Publication.** ARM timer ID 1 requests 1000 ticks at `0x2606c`.
  Its state-9 path at `0x2638c` calls `0x27140` to publish the pairs
  little-endian at mailbox offsets `0xa5/0xa9` and `0xb2/0xb6`.
  The adjacent 500-tick timer (ID 2) calls `0x26ba4` instead.
  The 1000-tick snapshot can include multiple IRQs.
* **Polling.** In the PowerPC OPER loop at `0x1308ec`, fifteen clean
  GET.SIGNAL.LOST and DEFECT.BITMAP pairs lead to a HEARTBEAT.
  Each reply requests a delay of 1000 at `0xa5fc`, giving 31 delays
  between checks, excluding transport latency. At `0x130c74` the host
  calls `0x131920` to compare the OR of the two pair sums with the
  previous value at `0x6bd82c`. One quirk at `0x131a94` is that it
  reads offset `0xb5` again for the low byte of the last word instead
  of `0xb6`. Both bytes are zero in the active-line replay.
  Repeated zero is allowed. Repeated
  nonzero means LOCK. The post-close MODEM.STATUS path at `0x130e80`
  reuses this check if still in OPER, with a delay of only 100.

`test_nokia_host_pm.py` runs the ARM accumulator and serializer and
feeds their mailbox bytes to the PowerPC reply handlers. It supplies
successful replies and intercepts logging and timer requests. Both
31 and 62 additional samples pass, then a frozen count trips LOCK.
These are injected sample counts, not a measurement of elapsed time.

```sh
NOKIA_ROM_DIR=specs/pdfs/dsl-cpe/local/legacy/nokia/mrouter python -m unittest test_nokia_host_pm
```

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
