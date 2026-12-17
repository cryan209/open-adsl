# DSL firmware references

Run `python3 firmware_reference.py` from the checkout. It reads five archives
in the ignored `specs/pdfs/` directory and prints JSON. Keep original filenames.
No firmware is executed, flashed or included in Git. SHA-256 checks pin the files
inspected here. Only the driver hash was independently matched to a published
[OpenWrt build recipe](https://github.com/openwrt/openwrt/blob/main/package/kernel/lantiq/ltq-vdsl-vr9/Makefile).

Separate ADSL firmware studies (not inputs to `firmware_reference.py`):

- [Nokia M1122 and M11x2 family: native SNR selection, trellis arithmetic and training schedules](NOKIA-M-SERIES.md)
- [Nokia D50 DSLAM: ADI CO flash format, DSP boot probe and a five-release line-card survey](../tools/nokia_d50/README.md)

- [DSL-502T modem: TI AR7 line DSP, AU and NZ builds](DLINK-DSL-502T.md)
- [DAS-3248 DSLAM: exchange-side G24 firmware](DLINK-DAS-3248.md)

## DrayTek Vigor 130

Get [3.8.5.1 STD, modem 8 and modem 9](https://www.draytek.com.au/support/downloads/vigor130/).
The scanner reads only the .all member of each ZIP. It lists complete
six-component version markers in file order. Compressed data can hide markers.

| Build | Published ADSL | Published VDSL2 | Observed in .all |
| --- | --- | --- | --- |
| STD | 544401 | 548006 | VDSL2 marker twice, incomplete ADSL marker |
| 8 | 573F01 | 579F17 | Both published versions and VRX MEI 1.4.4.3 |
| 9 (NZ) | 571801 | 574307 | Both published versions and VRX MEI 1.4.4.3 |

8 and 9 also share 5.7.3.3.0.7 and 5.7.1.5.0.2 markers. Their presence
doesn't establish which code runs. STD has a different MEI version string
and a V4.9.2.1 marker where 8 and 9 show V4.16.6.X. Compare 8 and 9 first.
For a line test record the active firmware version, negotiated standard,
annex, DSLAM identity, margin, bits per carrier and error counts across
several retrains. A build change alone doesn't isolate the ADSL algorithm.

## Lantiq VRX200

The [OpenWrt driver source](https://sources.openwrt.org/drv_dsl_cpe_api_vrx-4.17.18.6.tar.gz)
provides host-side reference code. In src/device/drv_dsl_cpe_msg_vrx.c,
lines 206, 2220 and 2892 start the bit, SNR and gain readers respectively.
The G.997 wrapper in src/g997/drv_dsl_cpe_api_g997_vrx.c checks SHOWTIME
before querying SNR. The bench additionally requires TC sync.

Beware of using one gain conversion for both directions. In this driver
the ADSL upstream path shifts unsigned Q3.13 values right by four. The
downstream path handles Q8.8 dB and excess margin reduction. Check the
specific driver and any subsequent API conversions before feeding these
values to the allocator. The [snapshot reader](HARDWARE.md) assumes unity
gain and compares SNR against loaded tones only.

## FRITZ!Box Fon WLAN 7390

Use AVM's [international 06.88 image](https://download.avm.de/fritzbox/fritzbox-7390/other/fritz.os/).
The German build has the same filename and different contents.
The [AVM source archive index](https://osp.avm.de/fritzbox/fritzbox-7390/)
lists 06.86 as the newest source bundle seen during this review.
That bundle was not used to infer 06.88 behavior.

At byte 9,133,865 within var/tmp/kernel.image a gzip stream expands to
1,689,382 bytes with Ikanos, VX180 and BME firmware markers. It includes
G.992.1 Annex A and B descriptions, 72 distinct XDSL_PROTO labels including
a MAX_STATES sentinel, and diagnostics for SEGUE detection, R-RATES-RA,
and successful and rejected bitswaps by direction. Multiple DSL standards
share this component. String order cannot establish timing or transitions.

Use this as an independent checklist for traces. In particular, distinguish
handshake gain acquisition, pre-training equalization, REVERB, MEDLEY and
entry to SHOWTIME. Compare bitswap rejections separately from accepted
changes. A stock 7390 would need its own telemetry adapter. The Lantiq CPE
pipe is not established on this platform. None of these files provides a
verified path to raw line samples or proves interoperability.

## Matching a simulated trace

```sh
python3 gdmt_init.py > /tmp/gdmt-trace.txt
python3 firmware_reference.py --trace /tmp/gdmt-trace.txt
```

This mode needs only the international 7390 image. Each row is a transmitted
simulator event with a corresponding firmware label. The matcher groups
PILOT1A with PILOT1 and maps SHOWTIME to SHOW_TIME. It retains both sides
and repeated entries and excludes receiver detection messages. Times are
simulated milliseconds. The output measures neither hardware timing nor
standard coverage. For real spectrum data see [offline comparison](HARDWARE.md).

## Executing a small part of the 7390 modem image

Run with the pinned international image above and QEMU's big-endian Xtensa
system emulator (tested with 11.1.1).

```sh
python3 xtensa_probe.py
OPEN_ADSL_XTENSA_TEST=1 python3 -m unittest test_xtensa_disasm test_xtensa_probe test_firmware_reference
```

The probe uses the sim machine and test_kc705_be CPU. It copies only the
startup prefix, an inspected arithmetic fragment and the inverse FFT below
to temporary guest RAM.
QEMU starts paused, with no NIC, and steps over a private stdio connection.
Offsets below are relative to the decompressed modem component. Guest base
0x100000 is arbitrary. This experiment does not establish the board memory map.

* At offset zero the first jump targets 0x14. The prefix initializes processor
  state and loads 0x22222222. At 0x60 the bytes 02 62 31 decode as
  WSR a2, CACHEATTR. After 24 successful steps QEMU raises a kernel exception
  and transfers to 0x2300, consistent with this CPU model having no CACHEATTR.
  The probe stops there. QEMU's own big-endian disassembler had reported the
  instruction as unknown.
* Separately the original CALL8 at 0xdf241 targets 0xdf220. The function
  extracts two 14-bit fields at shifts 15 and 0, adds the size to the high
  field, subtracts the low field and masks with size minus one. Six inputs
  with power-of-two sizes match modular subtraction. The probe checks the
  return PC and register window. The function's use in the modem is unknown.
* At 0x14af98 the 1,024 big-endian signed 16-bit pairs match the real and
  imaginary parts of exp(-2πik/1024) scaled by 32767 and truncated toward zero.
  Every second pair agrees with the 512-point bench FFT of an impulse at
  index one within quantization error. This checks the phase convention.
  Code that reads this table is executed separately, as described below.

### The firmware's inverse FFT

`python3 xtensa_disasm.py START STOP` lists big-endian Xtensa code from the
component. It decodes the base ISA, windowed calls, loops, MUL16 and the AR
forms of MAC16, and prints `?` for anything else. In big-endian encoding the
4-bit fields appear in mirrored order. CALL, CALLX and ENTRY put n above m.
Narrow branches keep i and z in the top bits. Each rule was confirmed by
QEMU execution.

Strings and the coefficient table are addressed at component offset plus
0x40010060. Pointer tables of format strings land on string starts under
this mapping. The literal at 0x84ec8 holds 0x4015aff8, the table's address.
It is loaded by L32R at 0x9a87e. Nearby strings mention channel estimation, holes
logic and TSSI. The caller at 0x99fa1 is in that routine.

The function at 0x9a860 matches a KISS FFT allocation followed by a transform.
It stores the size and inverse = 1. It copies the radix schedule
(4, 256), (4, 64), (4, 16), (4, 4), (4, 1) from offset 0x14bfac rather than
factoring. It conjugates the first 1,024 table pairs as twiddles at state offset 264.
Then it calls the recursive kf_work at 0x9c290. That dispatches radix 2, 3, 4
and 5 butterflies and a generic one. 0xfb31c multiplies and 0xfb1a8 divides.
Every butterfly divides its inputs by its radix with C truncation: shifts for
radices 2 and 4, __divsi3 for 3 and 5. Stock KISS FFT multiplies by
32767/radix and rounds instead. Complex products use MUL16S and MAC16, adding
2^14 and shifting right by 15. Radix 3 halves its twiddled sum toward zero
where KISS shifts right. Everything else matches KISS FFT with 16-bit samples.

`emulate_ifft` copies only the code ranges listed in `IFFT_CODE`, their L32R
literals and the tables. Literals that point into the data segment are rewritten
to the copied tables in guest RAM. A synthetic CALL8 at 0xa0000 enters
0x9a860. Recursion overflows the 32 physical registers, but the component has no
window exception handlers. The standard spill handlers are therefore
assembled at the CPU's reset VECBASE, 0x2000. One QEMU session runs each
input to a breakpoint after the call.

`ifft_model` reproduces the stock output bit for bit. The opt-in test covers an
impulse, positive and negative full-scale constants and two full-scale noise
inputs. The output is the inverse DFT divided by 1,024. Full-scale noise errs
by up to about six counts. This establishes the arithmetic of one routine on
supplied inputs. It doesn't establish which tones, scaling or data the
channel estimator passes in, or that the modem's other transforms share it.

The stock plan reaches only the radix-4 butterfly. `FFTGuest.kiss` writes
its own plan, with a size, inverse flag, factors and KISS twiddles. It enters
the kf_work wrapper at 0x9c37c through a second stub at 0xa0008.
`kiss_model` covers radices 2 to 5. The opt-in test runs 2 to 1,024 points
through single radices, 3^6, 5^4, 2^10 and mixed orders such as 2×3×5,
5×3×2, 4×5×3 and 4×4×4×2×2. They also include the 512-point schedule
(4, 128), (4, 32), (4, 8), (4, 2), (2, 1) stored at offset 0x14bf98, just
before the 1,024-point one. Each runs forward and inverse on full-scale
constants and noise. Every output matches. A model that floor-divides
instead mismatches every plan tried, so the comparison discriminates.
Which plans the firmware builds at run time is not established. Code that
reads the 512-point schedule hasn't been identified, and 0x9a860 writes ones over
that range. These runs check the code on plans written here. Twiddles come from KISS's own formula, not the
firmware. The generic butterfly at 0x9c14c, used for other radices, has not been run.

### Testing the bench against the firmware FFT

`firmware_fft.py` computes the bench's 512-point transform with the
firmware's kf_work in QEMU. It uses the 512-point schedule stored in the image and
every second pair of the firmware's coefficient table as twiddles. Each
input is block scaled so its largest component is full scale. The bench's
unnormalised scaling is restored on the way out. A transform takes about
half a millisecond, so whole links run at near float speed.

```sh
OPEN_ADSL_FFT=firmware python3 run_tests.py      # every dmt.fft on firmware
python3 firmware_fft.py run gdmt_init            # one bench run on it
python3 firmware_fft.py check                    # SNR against the float FFT
```

`OPEN_ADSL_FFT=firmware` routes `dmt.fft`, and so `dmt.synthesize` and
`dmt.spectrum`, through the firmware in each process that uses it.
`dmt.float_fft` stays the float reference. Instruments that measure a modem
use `dmt.analyse`, which is always exact. These are the transmit PSD monitor
and the 7.13 MTPR test in psd.py. A firmware analyser would add its own floor.
At tone 128 its structured error cancels and reports a false 300 dB pass.

Under this setting the whole suite passes, including every link, retrain and
echo test. Tests marked `needs_exact_transform` skip, each with its reason.
They assert float-exact values, exact zeros, a 100 dB ideal modulator, or
identical bit tables from separate noisy runs. A firmware-mode failure
anywhere else is a behaviour change worth reading.

Findings, checked by the opt-in `FindingTests`:

* On loaded random symbols the firmware transform is 51 to 56 dB from the
  float one on transmit and 45 to 48 dB on receive. That's the floor of a 16-bit FFT
  that truncates at every stage. On a noiseless Annex C line the bench then
  measures 52 dB at the ATU-C and 58 dB at the ATU-R.
* Transmit precision depends on how full the symbol is. The fixed 1/512
  scaling leaves a lone tone few output counts: 38 dB for one tone, 47 dB
  for 32 and 55 dB for 250. Pilot-only symbols are the worst case.
* As a transmitter IFFT it meets the 7.13 MTPR requirement of 3b + 20 dB up to
  14 bits per tone (62.9 dB at tone 128), but not 15 bits.
* Bit tables move by threshold flips only. Tones within about 0.04 dB of a
  bit boundary change, as for any noise of that size.
* A full Annex A link trains to SHOWTIME error-free. Downstream drops from
  7,616 to 7,104 kbit/s as the allocator sees the lower SNR.

The block scaling is the bench's choice. How the modem scales its
transforms, and whether its transmit path uses this code, is not established.

### Booting the whole BME image

`bme_boot.py` runs the 7390 modem image from its reset vector in QEMU.
It boots, starts its RTOS and runs every initialisation task, then idles
waiting for the host.

```sh
python3 bme_boot.py 30                  # consoles, firmware log, devices
OPEN_ADSL_XTENSA_TEST=1 python3 -m unittest test_bme_boot
```

The image is loaded whole at 0x40010060. Words in the image point at
function entries 2,472 times at that base, against at most 269 at
the other bases tried. The reset code walks a copy table at 0x4015519c and
jumps to `_start` at 0x40108860. The table places nine vector bytes and
literals at 0x40001000 to 0x40004000, the window handlers at 0x40005000,
and four overlays at 0x60000000 to 0x60023fba. `_start`, at component offset 0xf8800,
clears BSS from 0x401ac998 to 0x403fca18 and enters the scheduler.

The core is XEA1. Its handlers return with RFUE, and the user vector stub
dispatches on EXCCAUSE: 1 syscall, 4 level-1 interrupt, 5 alloca. The
interrupt prioritiser at 0x60023f7e takes the lowest pending enabled bit,
clears it and masks it, and the dispatcher calls the handler registered
for that bit. In the booted image those are:

| Bit | Handler | Evidence |
|---|---|---|
| 0 | 0x40108c04 | CCOMPARE0 tick, period 0x195460 cycles (100 Hz) |
| 1 | 0x400cc5c0 | Disarms CCOMPARE1 |
| 8 | 0x401067ac | Walks two descriptor channels, a DMA engine |
| 9 | 0x600232b4 | Clears bit 0 at 0xe0070002 and posts a semaphore |
| 20-27 | 0x60023518 | One per channel register at 0xe0030000 |

QEMU's test_kc705_be core is XEA2 with another interrupt map, so the
harness emulates the differences through the debug channel. It emulates
RFUE, skips CACHEATTR and passes QEMU's exceptions to the firmware's stubs.
QEMU's CCOMPARE0 and CCOMPARE1 are bits 6 and 10 at levels 2 and 3. Their
traps set the firmware's bit 0 or 1 in virtual interrupt registers and
gate QEMU's level-1 software interrupt, bit 7. So QEMU masks interrupts
exactly as the firmware's PS asks. The harness emulates the 33
INTENABLE, INTERRUPT and INTCLEAR accesses in the image against the virtual
registers. `-icount shift=5` gives about 1.3 cycles per instruction. The
tick then runs at about a seventh of real time.

Device registers from 0xe0000000 fault on this core and the harness models
them. A store is kept for later loads. Two 16550 UARTs, with registers 4 bytes
apart, print `Application Init` and `Trace console init`. The firmware's own printf
writes a 1,000-record ring at 0x403566ac, which the harness decodes.
The log shows four ports, 4,096 samples a sync and 2,048 tones. It then
creates the OAMP, HPI transmit and receive, EOC and slicer tasks.

A watchdog at 0x400ed724 reads the receive core's 16-bit sync count at
0xe0078780. If two readings match it logs `Rmc Sync1:1 Sync2: 1` and shuts
down with errno 17. Without a model this happened at tick 119. The harness
advances the counter 40 a tick, 4,000 symbols a second, plus one on each
read. A second check wants `0xc0de` at 0xe0008194, which the firmware
writes itself. With these models the image idles past 150 ticks with no
fatal error.

Initialisation continues only while the sync task runs. That task is
created as `sync` with entry 0x600230e8 and is woken by interrupt 9 after bit 0 of 0xe0070002
is set. The harness raises interrupt 9 once a tick. The real rate is not
known. The task then reaches the AFE driver. It talks to the AFE through a serial port at
0xe0018000:

| Address | Use |
|---|---|
| 0xe0018000 | Command: bit 31 read, bit 30 write, register in bits 0-4 |
| 0xe0018004 | Read data |
| 0xe0018008 | Write data |
| 0xe001800c | Status: bit 0 busy, bit 2 read done |

Bits 4 to 12 of AFE register 0 are a device ID, and only 225 and 241 are
accepted. Without the port the driver timed out, logged `AFE Device ID 0x0
not supported` and shut down with errno 307. The harness answers 241, which
is the simplest path. Which part the 7390 carries is not established. The
driver then writes AFE registers 3, 9, 10, 18 and 27.

#### Host messages

The host and the firmware exchange frames through a 256-byte mailbox. Its
buffers are at the addresses held in 0x40192848 (receive) and 0x4019284c
(transmit). Both are 0x40008000 and 0x40008100 after boot. A frame is source,
destination, op, status, ctag and length, then up to 249 payload bytes. The
host sets bit 0 of 0xe007000c. On the sync interrupt the task gives the HPI
receive semaphore. The receive task dispatches ops 3 to 275 through a jump
table at 0x40148be0, and the release clears the bit. Replies go out when bit 7 of
0xe0070000 is clear. The firmware copies the frame and sets the bit, and the
host clears it.

`Boot.send`, `Boot.receive` and `Boot.request` drive this. After boot the
firmware has posted op 0x4c with payload 05 00 00 00. A reply echoes op and
ctag and puts a status in byte 3. The destination byte is 0 for system-wide
ops and port + 1 for port ops. A sweep of ops 3 to 255 with destination 0
and empty payloads gave:

| Status | Ops | Reading |
|---|---|---|
| 0x01 | 21, 23, 24, 75, 77, 194, 198, 203 | Success, 24, 75, 77, 198 and 203 with data |
| 0x88 | 31 ops, among them 3-6 and 192-207 | Port op sent to destination 0 |
| 0x89 | 204 ops | No handler |
| 0xa0 | 48-52, 204 | Not established |
| 0x8a | 9, 126, 196 | Payload length rejected |

Op 198 returns the version text:

```
Firmware-VTU-R:9.5.10.8.ENGIKF6850 Time Jul 10 2017, 12:51:20
RTOS 1.13.1
1.68.26.61 AVM4
BME R:0 AFE<num, ver>  <0:f1>
IFE<num:Dev.Rev> <0:241.0>
```

The AFE fields echo the modelled ID. Setting 0x402cb314 to 2 makes the
firmware log `API: Executing src() dest() op() ctag() len()` for each frame.

The handlers name themselves in their log strings. Among them are
apiProvisionPort (3), apiEnable (4), apiActivate (5), apiDeactivate (6),
apiReset (8), apiSetSystemInfo (9), apiPortStatus (192) and apiVersions (198).

#### Starting a line

Run a line startup check against the image with the same prerequisites as
the boot tests above.

```sh
python3 bme_boot.py --line
python3 bme_boot.py --line --profile 18 --modes 1 --tones 0x11 --board 1
```

The first command uses profile 1. It exits zero when the first two requests
succeed, enable has no explicit error, and the firmware logs both G.hs idle
and a normal G.hs attempt without shutdown. The JSON includes the settings,
reply status bytes in decimal (null for no reply), tick count and log.
The runner stops sending commands on a rejection or timeout. The optional
positional seconds limit applies to the initial 150-tick boot only.

The second command is a negative control. With this minimal system payload,
profiles 3, 4 and 18 returned 139 (0x8b) and logged missing LOS tones.
The profile selects system payload byte 61. The other three options affect
only the later port request, so changing them cannot fix that rejection.

`Boot.start_line` sends three ops, and each step needed something modelled
or found:

1. apiSetSystemInfo, 88 bytes to destination 0. Byte 61 is a PSD mask ID
   from the firmware's table, and 1 is accepted. Byte 62 caps the port count. The
   log then shows the customer ID and keys, the band plan, gains and PSD
   mask, and one port at 8,192 samples a sync and 4,096 tones. It sets port 0 in
   the mask at 0x4018ff74, which provisioning checks. The DMT driver then
   needs a free DMA channel. A channel at 0xe0030000 + 4·ch is free if bit 12
   (active) is clear, or if bit 12 and bit 8 (done) are both set. Without
   completion it logged `Selected DMA Channel not available 0` and shut down
   with errno 314. The harness sets done and raises interrupt 20 + ch at the
   tick after a start. These startup transfers still move no data.
   The firmware then loads microcode into two
   engines, `FMC: CorrCRC Merged` to 0xe00a8000 and `DMC: INM changes ported
   to AVx180` to 0xe00b0000, with data at 0xe0008040 and 0xe0020040. The
   FMC data overwrites the `0xc0de` heartbeat at 0xe0008194, which then
   becomes the FMC sync count that a watchdog checks. Without a model it
   logged `Fmc Sync 0 0x0000` and shut down with errno 20. The harness advances it
   like the RMC count.
2. apiProvisionPort, 130 bytes to destination 1. The payload is zeros apart
   from three fields the firmware rejects with status 0x8b when they are wrong:
   a non-zero word at bytes 2-5, a tone configuration at byte 79 and a board
   type of 1 or 2 at byte 124. In the tone configuration the transmit set is
   bits 0-1 and the receive set bits 4-5, each 1 to 4. The offsets were
   measured with breakpoints at the checks. What the values select is not
   established. The reply is OK, preceded by an apiPortStatus frame with payload
   fb 00.
3. apiEnable, empty, to destination 1. The log shows `Mgr(0): 0 -> 2`,
   `state change 2 = XDSL_PROTO_GHS_IDLE`, the VTU-R G.hs pilots 360, 520,
   700 and 800 and `Try Normal GHS`. No reply to this op has been seen.
   apiActivate afterwards returns 0x82 and logs `startLine: 130`.

### Live G.hs receive test

```sh
python3 bme_boot.py --c-tones
OPEN_ADSL_XTENSA_TEST=1 python3 -m unittest test_bme_boot.LineTests.test_live_a43_receiver
```

This boots profile 1 and sends 48 silent windows followed by 64 windows of
A43 C-TONES in the same guest. The JSON `receive` field records how many
reports reached DMA and whether the firmware logged signal detection.
A pass requires every report to transfer and detection only after C-TONES.
The guest runs from reset without redirecting its PC to a detector.

The minimal `--line` payload leaves byte 80 zero. In that case the firmware
can print `Try Normal GHS` and still sit idle indefinitely. The parser at
component offset 0xd7fa9 reads byte 80. At 0xd3c4d a zero flag replaces the
start event with 109, which skips the normal receiver path for mode 1.
With `--ghs-sets 4` the firmware starts the A43 path. The CPE6 driver writes
1 to registers 12 and 13 and polls register 7 bit 16 and register 15 bit 4.
The emulator reports ADC and DAC calibration complete immediately. Missing
completion caused shutdown 304. The driver also uses halfword-aligned
32-bit accesses to FMC data RAM.

The link task configures BFIFO at 0xc5000008 on DMA channel 3. The first
descriptors request 0x1904 bytes and later ones 0x304. The emulator holds
the transfer until input is available, writes the guest's chosen buffer,
then raises interrupt 23. The guest advances its own 16-slot ring at
0x403f61e8 and delivers event 317 to the link task. The producer and
consumer indices are at 0x40191e78 and 0x40191e74.

Use `boot.queue_ghs(samples)` for normalized 1.104 MHz PCM in multiples of
256 samples. Each window produces a type-3 report with signed big-endian
complex bins around tones 40, 56 and 64. The guest routine at component
offset 0xd918 accumulates eight reports and compares bins 3, 10 and 17
against their six neighbours each. The decision and the resulting
`signal Det for Set` message come from the firmware. For direct report
tests, `boot.queue_bfifo(report)` accepts 0x304 bytes including the header.

This models only the detector input. Bin scaling, phase convention and one
report per timer tick are bench assumptions. Unused bins are zero-filled.
The model does not execute the receive microcode or reproduce real-time
line timing. A longer run reached gain control with zero reported RMS.
A transmitted handshake response and SHOWTIME remain unverified.

### Receive FIFO diagnostic capture

```sh
OPEN_ADSL_XTENSA_TEST=1 python3 -m unittest -v test_bme_boot.AfifoTests
```

`bme_boot.capture_afifo(snapshot)` takes exactly 32 KiB of bytes and returns
the diagnostic buffer read back from guest RAM. Each call boots a disposable
guest. During system setup the harness breaks just after the entry instruction
of the AFIFO initializer (component offset 0xe4483). It redirects execution
to the capture block at offset 0x450ba and stops at 0x450cb after the copy
returns. This deliberately bypasses the diagnostic command dispatcher.
The guest cannot resume normal line startup from this point.

The firmware passes source 0xc4000000, destination 0x4033fd40 and count
0x8000 to 0x400f550c. The observed channel 0 control word is 0x1fff1001
for each of four consecutive 8192-byte transfers. Registers +0x80 and
+0xc0 hold source and destination, both advancing by 0x2000. The harness
copies the requested slice before signalling completion. Other DMA sources
still receive completion only.

The test supplies eight DBPSK symbols from `ghs.modulate` as big-endian
signed 16-bit samples. This packing is a bench convention. The capture
checks byte transport, and the Python demodulator uses a separate reference
symbol to check the result. The firmware does not demodulate this buffer.
No AFIFO DMA reads were observed in ordinary profile-1 G.hs startup.
The running receiver uses the separate BFIFO path above.

### Engine microcode

The signal path runs through three microcoded engines: FMC, DMC and RMC.
Their images are in the component, each headed `XASM version 1.10.2` and a
build note (`FMC: CorrCRC Merged`, `DMC: INM changes ported to AVx180`,
`RMC: No Erasure on Sync + Fast FEQ On/Off`). Each image has a code
section table and a data section table, and each table is a count followed
by (name, source, offset, length) records. `bme_microcode.sections()` reads
all 16 sections. There is an init program per engine, plus showtime overlays
for AVDSL, VDSL2, ADSL2 and retransmission, loaded above the init code.
The loader at 0x40106a60 copies code to program memory: FMC at 0xe00a8000,
DMC at 0xe00b0000. It copies data to data memory at 0xe0008040 (FMC),
0xe0020040 (DMC) and 0xe0078040 (RMC), and writes a 96-byte parameter
block near the top of each data memory.

All three engines share one instruction set. Instructions are 16-bit
big-endian words, and code addresses count words. Data addresses count
bytes from the data base, and data words are 16 bits. So the DMC mailboxes at
0xe0021300 and the RMC count at 0xe0078780 are words of engine data memory.
The engines and the Xtensa talk through shared memory. The forms in the
table below are established by the code's own structure:

| Form | Meaning | Evidence |
|---|---|---|
| `0010 h0rr iiiiiiii` | load the low or high byte of a0-a3 | Every init program sets a3 first (FMC 0x1f7c, just below the parameter block at 0x1f80) |
| `0001 hiii iiiii ddd` | load the low or high byte of d0-d7 | DMC init zeroes d0-d7 and copies d0 into a0-a3 |
| `1010 t12` | call absolute word address | 62% of targets in fmc_init follow a return or start the entry sequence, against 2% of words |
| `1100 ccc o9` | branch, offset from its own word; `b0` is unconditional | Poll loops close on the load they re-read |
| `ce00`, `0e0f` | return through lr, and the DMC handler return | They end functions; `ce00` is `b7` with offset 0 |
| `4ec2 3238 84c0` | entry: `sub a3, 2; mov d0, lr; st d0, [a3]` | Mirrored by the exit `ld d1, [a3]; mov lr, d1; add a3, 2; ret` |
| `1000 0b00 rr xxx 000` | `st dX, [aR]` | |
| `1001 0b0c mm aaa ddd` | `ld dD, [aA]` | |

The FMC main loop at word 0x23 increments the words at 0x2a2 and 0x154.
The second is the sync count that the Xtensa watchdog reads at
0xe0008194, which the boot harness now fakes. An indirect call pushes its
own return address and jumps through lr. About 38% of words are not decoded
yet: class 5 (compares that set the branch flags), class 4 arithmetic (0x4408 is
the increment in the counter loop), the class 0xd I/O register accesses
(port number in the low byte), and classes 0xe, 0xf and 7, which may drive
the FIFO, FFT and DMA hardware. Branch conditions 1 to 6 and the load
modes are also open. Running the engines needs all of these, and the
hardware ones can only be worked out from how the code uses them.

`python3 bme_microcode.py` lists the sections, and `python3 bme_microcode.py fmc_init`
disassembles one.

The Vigor .all files have no directly visible ELF header. Their version
markers alone do not establish an executable entry point. No Vigor code
was run. The 7390 probe cannot be assumed to work on Lantiq firmware.
