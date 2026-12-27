# TI AR7 / D-Link DSL-502T line DSP

This emulates the **C62x DSL PHY** offline, not the MIPS router around it.
The DSP's own transmit samples drive the bench's central-office peer, which
[reaches G.dmt SHOWTIME](#ghs-cleardown-and-gdmt-peer-showtime) in
simulation. From a cold reset it has [carried exact ATM data both ways for
101 superframes](#cold-reset-to-sustained-showtime). The firmware then
[reports link-up](#link-up-report-to-the-router) to its host driver. With
the native kernels that takes about a minute, with the firmware's
[foreground program](#foreground-program) running as well. On a
[noisy line](#line-noise) it lowers its rate and still connects. The
router's network stack and copper operation are unverified.

## Original router image

[D-Link DSL-502T Rev A, AU V1.00B05 (December 2004)][au] contains a SquashFS 1.0
root filesystem at offset `0x79ab4`. Extract only the C62x image:

```sh
dd if=DSL-502T_V1.00B05.AU.bin of=502t.sqfs bs=1 skip=498356
7z e 502t.sqfs lib/modules/ar0700xx.bin
python3 -m tools.ar7.tidsl ar0700xx.bin --sections --vectors vectors.bin
python3 -m tools.ar7.reset ar0700xx.bin
AR7_DLINK_DSP="$PWD/ar0700xx.bin" python3 -m unittest -v test_ar7_tidsl
```

For independent instruction decoding, use GNU binutils configured with
`--target=tic6x-elf`:
`tic6x-elf-objdump -D -b binary -m tic6x -EL vectors.bin`.

- AU router image SHA-256: `ce41320ba61554b4d28df09b1bf89a64df88c95b229cf1e5971192b650f941bb`.
- Extracted DSL DSP SHA-256: `dcc3678457d202b37cd983a56d8dd617ecc63aadac26bfcc93747004a3c84d64`.
- The [NZ V3 installer][nz] is also archived locally. Its embedded ZIP
  yields the router image. The [legacy SquashFS extractor](XTRA-502T.md)
  now recovers the generic NZ V3 DSP from it. The activation trace here
  is still **AU V1**, not NZ V3 or Xtra.

## Reproduced checkpoints

The [TI hardware bulletin][ti] identifies the C62x PHY. The [Sangam
driver source archive][openwrt] has the TIDSL header, host loader, and
Annex A/B DSP fixtures. The MD5 matched OpenWrt's [build record][recipe].
Resident code/data, host profiles, and overlays are classified separately.

| Input | TIDSL sections | Native reset target | Strict frontier |
| --- | ---: | ---: | --- |
| DSL-502T AU V1.00B05 (197,338 bytes) | 81 | `0x1b000` | 38 words; first ADSL subsystem reset write, `0x02000600` |
| Sangam 07.01.00.10 Annex A | 199 | `0xd580` | 66 words; unimplemented instruction at `0x2b1c` |

The 502T builds its own stack and computes the reset write from native
code. The archived TI HAL identifies this address as `ADSLSS_PRCR`.
The emulator now runs the parallel execute packets of the image's memory
clearing routines. Each lane sees the pre-packet registers; supported
writes commit together. Delay slots are counted in execute cycles.
Unspecified register saves remain unknown.

### Board and mailbox probe

```sh
python3 -m tools.ar7.reset ar0700xx.bin --steps 40000 --trace-mmio \
    --probe-0300 0 --probe-308c 0 --host-actreq
```

The board probe logs guest writes in startup windows without implementing
their hardware effects. Two explicit **hypothetical configuration inputs**
bypass read-modify-write stops at `0x02000300` and `0x0203008c`; a short list
of later configuration reads reuses the guest's last write. None supplies
ready status, an event, or RX samples. With either a zero pair or the
independent pair `0xa5a5ffff` / `0x5a5a00ff`, the guest reaches foreground
code at `0xf9b8` after 349 logged MMIO writes, including loading a 64-word
coefficient table. GIE is set and IER is `0x72`. In the strict controls,
no configuration input stops at `0xe1b4`; only the first input stops at
`0x199d0`. This does not prove full board initialization.

The matched D-Link MIPS driver is the `tiatm.o` in the same SquashFS.
Its `dslhal_support_writeHostMailbox` reads the interface pointer table,
mailbox control pointer at offset `0x3c`, and command ring pointer at
control offset `0x18`. The DSP image resolves these to `0x800108cc`,
`0x800106a8`, and `0x80010628`. The host writes a four-byte message then
updates the producer byte; the old MIPS function does not directly raise
an interrupt. The optional probe queues `HOST_ACTREQ` once with that
ordering. Without a hardware event the command stays queued, producer/consumer
`1/0`, and the foreground repeatedly scans a lookup table against zero
at `0x800035cc`.

### Native interrupt and overlay frontier

```sh
python3 -m tools.ar7.activation ar0700xx.bin --quiet-snapshot
python3 -m tools.ar7.activation ar0700xx.bin --quiet-snapshot --no-request
python3 -m tools.ar7.activation ar0700xx.bin --irq 5
```

The probe presents a **synthetic** maskable core interrupt at a clean
boundary and enters the image's actual vector. INT5 and INT6 return
without reading the queued command. Plain INT4 reaches the native
handler at `0xfac8`, stops at its first unsupported board read of
`0x02010400`, and leaves the command unread. With the explicit quiet
snapshot (nine register values plus one unbacked RAM counter), INT4
runs through the actual mailbox consumer. The firmware advances the
consumer index from 0 to 1 and sets its internal state word at
`0x80007ffc` to 1. It emits `00 00 00 00` (idle),
`0c 01 00 00` (overlay start, page 1), and `13 00 00 00` (no ATM
TC sync). With no host command there is no overlay-start message or
activation DMA.

At guest PC `0x18948`, the DMA registers specify source `0x14fe8000`,
destination `0x0001b000`, and command `0x80205000`. The descriptor tracked
through `0x80010430 + 4*page` contains the same addresses and a word count
of 0x1400. The native DMA helper shifts that count by two, giving a
20,480-byte transfer window that ends at the next overlay's source.
The archive provides only the first 18,464 bytes of this window. On the
host side, the matched driver allocates and copies the section length
before word swapping; it does not establish the contents of the
remaining 2,016 bytes.

### Staged DMA completion

```sh
python3 -m tools.ar7.overlay ar0700xx.bin
```

The probe maps only the original page bytes in DSP byte order at
`0x1b000`. Any read or fetch in the remainder of the DMA window fails
rather than reading invented zeros or the following overlay. It then
parks a copy of the guest state at the foreground check `0xbff0` and
presents synthetic INT6. The original guest vector enters `0x19b28`,
changes the software completion flag at `0x80010424` from 1 to 2, and
returns. The foreground checks the flag and posts `0d 01 00 00`
(OVERLAY_END, page 1); the no-interrupt control posts nothing. The
staged probe stops at `0xc04c`, before the next routine.

This staged control verifies the guest handshake, not the hardware
routing of DMA completion. A stronger AU path now traverses the original
FFT, including 40-bit arithmetic, the packed multiplies and circular
addressing. Starting with unknown B12 produces an unknown warm-up
result, but no unknown-valued sample is stored by the traced FFT loop.
The original INT4 epilogue returns to `0xf9b8` without altering PC or
supplying a B12 seed.

```sh
python3 -m tools.ar7.overlay ar0700xx.bin --continuous
```

From that returned state, the model stages the backed overlay bytes and
delivers synthetic INT6. Its native epilogue also returns to `0xf9b8`.
The next INT4 then reaches the original foreground completion check
as part of normal execution, without setting the PC to `0xbff0`.
With no sample-pointer input it stops at `0xfb80` on `0x0201045c`.
With the exact pair that the guest checks against for this frame
(`0x8000d294` and `0x8000db14` at `0x0201045c`/`0x0201085c`), it
emits `OVERLAY_END` and reaches `0xc04c`. Those are comparator-derived
fixtures, not hardware observations or incoming audio. With the same
inputs but no completion interrupt there is still no `OVERLAY_END`.

This confirms continuous guest instruction flow through the first
overlay acknowledgement under the board model. The rest of the second
frame IRQ is not qualified, and page-1 execution, line training and
Showtime are still unverified. The generic NZ V3 build remains a
separate target with an earlier reset-model blocker at `0x238`.

CPU interrupt-entry and return semantics were checked against the
[TI C62x CPU guide](https://www.ti.com/lit/ug/spru731a/spru731a.pdf).
This identifies an emulator path to native mailbox service, not a
measured validation of the real board's interrupt routing.

[au]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/v1.00B05.AU/DSL-502T_V1.00B05.AU.bin
[nz]: https://files.dlink.com.au/DSL-502T_NZ/REV_A/Firmware/Firmware_3.00B02.NZ.20060710_EXE/DSL-502T_V3.00B02.NZ.20060710.exe
[ti]: https://www.ti.com/pdfs/vf/bband/ar7_prod_bulletin.pdf
[openwrt]: https://mirror2.openwrt.org/sources/sangam_atm-07.01.00.10.tar.bz2
[recipe]: https://dev.archive.openwrt.org/changeset/7020.html

### Beyond the first overlay acknowledgement

```sh
python3 -m tools.ar7.overlay ar0700xx.bin --continuous --quiet-frames 100
```

The second INT4 now finishes and returns to the foreground. Follow-up
frames use the guest's own alternating buffer selector to derive the
same pointer comparison inputs; they add no incoming samples or host
commands. A quiet run completed 99 frame returns after `OVERLAY_END`.
The guest stayed in state 1; its two dispatched handlers are resident
at `0x134a0` and `0x19b50`. The state-2 descriptor instead dispatches to
`0x1c340` and `0x1c4e0`, both within the backed overlay. Those page addresses are not executed by the short quiet run.

With the guest frame counter at 100, the next frame stalls in its
hardware poll around `0xe224`: the original code requires bit 1 in both
`0x02010400` and `0x02010800`. Neither is asserted in the quiet model.
No new mailbox reply or overlay instruction occurred. This distinguishes
an absent board event from another unimplemented instruction in the
post-overlay frame. No G.hs transmission or receiver behavior on real
media is implied.

With the opt-in `--timeout-ready-probe`, the model asserts those two bits
only once the guest is already blocked in that poll. It also supplies the
last value the guest actually wrote to `0x02030010` for the subsequent
read-modify-write. The firmware then writes `0x0f3f` followed by
`0x0fff` to its ADSL subsystem reset register and returns to
`0xf9b8`, with no new mailbox reply. The reset does not immediately change the guest state.

### Native page execution and sample loads

```sh
python3 -m tools.ar7.overlay ar0700xx.bin --continuous --quiet-frames 100 \
    --timeout-ready-probe --post-reset-frames 925 --afe-config-readback --sample-probe
```

Continue frame interrupts after the first AFE reset. The original state-1
descriptor sets a 1,000-frame limit. The uninterrupted replay crosses it
without modifying the counter, state or PC. It executes the original page-1
entry at `0x1c340` (bytes `f654bc01`) after 899 more frame returns.
The first overlay frame returns in state 3. Without additional readback,
the next frame stops at `0xaf74` reading AFE control `0x02010478`.

The opt-in readback serves the last native values written to that control
and its partner `0x02010878` (both 1); this is a model, not a measurement.
The guest reaches state 4. Its overlay code reads signed 16-bit samples
from alternating buffers at `0x8000ce54` and `0x8000d294`. The sample
probe checks zero and both polarities; injecting the other channel does
not change those loads. This proves the modeled sample path reaches
native instructions, not the physical port, codec clock, or G.hs.

### Acquisition from waveform input

```sh
python3 -m tools.ar7.line ar0700xx.bin --rate 2208000 --level 12000 \
    --frames 240 --cases c-tones quiet offset pilot
```

The input spans all 544 signed samples of each alternating bank. At the
2.208 MS/s bench clock, the A43 three-tone waveform drives the unchanged
guest from state 4 into 5, 6 and 7 on frames 64, 120 and 139. The first 150
frames of silence and the one-bin-offset control find no candidate and
take the state-4 retry path instead. A single bin-64 pilot also passes
the first gate, so it is not proof of G.hs recognition. The original
state-7 routine runs, but no negotiation reply or Showtime is observed.
The modeled rate is a bench input, not a recovered clock measurement.

The source-only probe reports exact load matches, native accumulator
writes and candidate decisions separately from state changes and host
mailbox replies. It does not supply detector results or skip the boot
timer.

### Separate transmit observation and phase controls

```sh
python3 -m tools.ar7.line ar0700xx.bin --rate 2208000 --level 12000 \
    --frames 360 --cases c-tones --phase-after 139 --phase-case steady galf drop
python3 -m tools.ar7.line ar0700xx.bin --rate 2208000 --level 12000 \
    --frames 450 --cases c-tones --respond-to-tx
```

The receive stimulus does not touch the separately observed output region.
The guest writes 128 signed samples per observed frame via its native copy
at `0x4ec` into alternating blocks within `0x8000cc34..0x8000ce53`. An
exact 128-point transform of the initial output peaks at bins 9, 17 and 25:
the Annex A upstream G.hs carriers on a candidate 552-kS/s output clock.
The native output also reverses polarity. The peer-triggered case starts
its three downstream tones only after observing that carrier combination
and a reversal. In a replay from the native state-4 entry, the first
reversal was frame 59, the response started on frame 60, and the guest
reached states 5, 6, and 7 on frames 92, 148, and 167. The transmit copy
was quiet from frame 167 through 450. This trace reverses again at frame
128; the measured 69-block spacing is 16 ms at 128 samples per block and
552 kS/s, consistent with R-TONES-REQ. It does not independently establish
the ADC sample clock or DMA interrupt cadence.

This is an acquisition probe, not a full G.hs peer. The fixed-frame GALF
case is a phase stimulus, not the standard duplex sequence: the exchange
end should maintain C-TONES while the modem is silent, and wait for
R-TONE1 before sending GALF (ITU-T G.994.1 (02/2001), §11.1.1).

In state 7, the phase detector consumes the injected adjacent signed words
at receive bank offsets `+0x100` and `+0x102` before the later transform
overwrites those same addresses for the transmit path. A 180-degree flip
and scripted GALF alter the native phase observation; silence keeps it
zero. None of these alone establishes framing. The transmit tap sees zeros
after the fixed-tone run enters state 7; it measures one native copy, not
every possible hardware output. The correct modem input representation
and receive timing during this phase are not verified.

### Post-silence signal classification

The extended run from a snapshot taken at the native state-7 entry (after
139 uninterrupted receive frames) advances into state 8 after another
1,490 frames and into state 9 after another ten. Keeping C-TONES on or
dropping input to zero at that snapshot gives the same schedule. This
proves that the later transitions can be timer-driven and must not be
reported as a decoded peer message.

The output classifier uses the bench G.hs receiver on the separate native
sample copy, not internal state numbers. It reports what it sees in
`upstream_events`. The experimental `--handshake duplex` and
`--handshake half-duplex` options change the bench output in response to
classified signals and log those changes in `downstream_events`; neither
option assumes that state 9 means the transaction layer has started.
A missing transmit copy is treated as unknown, not as silence.

For a through-boot diagnostic, run one peer mode at a time:

```sh
python3 -m tools.ar7.line ar0700xx.bin --rate 2208000 --level 12000 \
    --frames 2400 --cases c-tones --respond-to-tx --handshake duplex
```

Group detection and flag detection are separate from
`upstream_segments`: that field only contains segments that passed the
existing G.hs alignment and FCS checks. An empty list rules out a verified
transaction even if a tone or flag was identified.

The post-silence capture identified `R-TONE1` on the upstream output; the
peer began `C-GALF1` on its next frame. At state 9, the guest receiver
reads the signed pair at `RX + 4*40` before the later transmit transform
overwrites that scratch region. A diagnostic supplying the corresponding
scaled 512-point receive FFT allowed the guest phase decoder to return
GALF (`0x81`) and advance to state 10. This did not happen by the same
frame with tones moved one bin lower. The adapter is opt-in (`--fft-input`)
and still does not model calibrated AFE gain or prove copper operation.
It now follows the [firmware's own switch](#receive-fft-switch).
`native_rx_octets` reports the decoder output separately from the
software receiver's CRC-validated upstream segments.

Extending the same state-8 replay through state 10 produced a native
`R-FLAG1` on the output tap (classified at relative frame 403). The peer
then switched from GALF to `C-FLAG1` at frame 404. This observation alone
does not yet establish that the firmware accepted the peer flag or entered
capability negotiation.

A matched replay from the native state-10 snapshot varied only the peer's
switch from GALF to the repeated C flag. Starting at the original instant
gave the guest a recurring `0x3f`; starting eight grid periods earlier
gave `0x9f`. Holding GALF for one additional G.hs bit (eight FFT grid
periods) gave recurring, correctly aligned `0x7e`. The optional
`--flag-delay-blocks 8` reproduces that timing when used with the
`--fft-input --handshake duplex` peer. It changes peer PCM, not firmware
state, and is a measured bench alignment rather than a general PHY rule.

The aligned run decoded `0x7e` at relative frames 475, 539, 603, 667 and
731. At frame 731 its native path called the CRC helper at `0x1ab00` with
first byte `0x03`. That call exposed an unimplemented .L-unit register
XOR, now covered both by an instruction test and by a direct comparison
of the original firmware CRC helper against the bench's G.hs FCS.
This is evidence of entering native frame generation, not evidence of an
emitted or accepted CRC-valid capability segment.

After the aligned third peer flag, the guest entered the next local
handshake substate. It constructed a native CLR capability request with
a matching CRC-16 (stored FCS bytes `27 b0`). The request advertises
Annex A with R-ACK1 and ATM, as well as an unsupported mode which the
bench ignores. The parser now accepts a clear CL/CLR Silent Period bit,
per G.994.1 (06/99), Table 10. The experimental `--negotiate` switch
queues capability replies only after the peer validates a full CRC from
samples. Building the CLR in guest memory does not prove it was decoded
by the peer or that the modem reached training.

Capture the upstream flags before the first capability payload. A receiver
started late from the state-10 snapshot after the third peer flag does not
necessarily see enough leading flags to verify the first frame, even if
part of its payload is visible in the transmit samples. G.994.1 §8.2
requires at least three leading flags. The software monitor deliberately
keeps that framing check; for transaction tests, start it before the
state-10 preamble rather than relaxing it or seeding a carrier lock.

An independent differential-phase read of the native 128-sample output
copy recovered the complete 16-byte CLR plus wire FCS `27 b0`. The
checksum recomputed from those samples matched. Two overlapping trace
spans agreed on polarity in their overlap; the late span starts within
the flag preamble and has only two complete opening flags. That confirms
the transmitted payload and checksum without treating a partial-preamble
capture as a validated frame at the software peer.

A fresh monitor started before the full upstream preamble decoded and
validated the CLR from the native waveform at relative frame 2,011. The
reactive ATU-C peer recognised it as CLR and queued its CL in the same
frame, for transmission at the next whole flag boundary. That is a
confirmed waveform-level capability request and a peer reply in progress;
it does not yet show that the guest accepted CL, completed G.hs, or
entered the G.dmt data phase.

The next downstream frame was not just queued: the guest decoded the CL
message type (`0x02`) at relative frame 2,267, and its local transaction
parser entered receive substate 4 on that frame. The rest of that frame,
its CRC acceptance, and any subsequent ACK/MS are separate checks.

A continuation from the received CL header reached both closing flags.
The native CRC routine processed the 15-byte CL body with wire FCS
`87 6b`, and the guest built ACK(1) (`10 01 5f 8b`, including FCS) in
its transmit buffer at relative frame 3,419. The same frame entered
local substate 8 and programmed a separate DMA descriptor at
`0x02000580/584/588`: source `0x160412e8` in a TIDSL profile section,
destination `0x80011878`, control `0x802001b8`. The bench logs these
writes without inventing a completed transfer or register readback.
This confirms CL acceptance and ACK construction, not ACK reception by
the peer, mode selection, or line training.

A differential-polarity capture of the actual native output resolves the
ACK body and FCS at relative frames 3427, 3491, 3555 and 3619:
`10 01 5f 8b`. The next two octets are both `7e` (closing flags).
The earlier replay did not deliver this ACK to the software peer but
did deliver CRC-valid mode-select bytes `00 01 80 80 80 81 d1` at frame
5467. The peer correctly remained in its wait-for-ACK state. The ACK was
therefore emitted at the native sample tap; sufficient uninterrupted
leading flags and receiver delivery are separate checks. This is not
training or Showtime.

A waveform capture started at frame 2268 included 18 complete opening
flags before ACK; restarting the decoder at frame 3355 gave it only
one. The same bit-lane parser accepted ACK at frame 3803 in the early
capture and rejected the late capture without relaxing framing rules.
In a continuous continuation from the received CL header, the ATU-C
peer accepted ACK(1) at frame 3803 and Mode Select at 5467, then queued
its final ACK(1). Both replies were decoded from native output samples,
with the peer’s CL recreated from the previously measured valid CLR.
This run ended at the queue event; it does not show the final ACK being
accepted by the modem, the transition to G.dmt training, or Showtime.

### G.hs cleardown and G.dmt peer Showtime

Run the negotiating ATU-C against the AU Rev A image with a budget that
includes startup and training. The default short replay stops much earlier.

```sh
python3 -m tools.ar7.line ar0700xx.bin --rate 2208000 --level 12000 \
    --frames 50000 --cases c-tones --respond-to-tx --handshake duplex \
    --flag-delay-blocks 8 --fft-input --negotiate
```

Add `--checkpoint run.ckpt` to save progress every 128 frames up to
Showtime. The same command resumes from the file. It is a Python pickle,
so open only files you made. A mismatched image or line setup is refused.

The following observations are from checkpoint continuations, with the
frame origin of the state-8 experiment above. A cold run counts from
state 4 instead. The continuation reconstructed the peer from the measured
CLR, ACK and MS bodies. The CLI receives them from the sample tap.

| Relative frame | Observation |
| ---: | --- |
| 5723–5915 | Native phase decoder returned `10 01 5f 8b` for the final ACK. |
| 6043 | Second closing flag, guest CRC input and substate 7. |
| 6171 | Peer saw R-GALF2. |
| 6236 | First C-QUIET2 block after one more flag. |
| 6364 | First C-PILOT1A block. |
| 6427 | Guest left state 10 for 14. Holding flags kept the control in state 10. |
| 8475 | State 17 after states 15 and 16. |
| 8604 | Page 2 requested in state 18, source `0x14fed000`, destination `0x1b000`, control `0x80205000`. |
| 9363 | Guest reached state 27 after INT6 completion. The withheld-transfer control entered state 117. |
| 9377 | The central detector acquired R-REVERB1 from native 128-sample blocks. |
| 9889 | Central sent C-REVERB1 with nPCB 6. |
| 10401 | Central sent C-PILOT2. |
| 13473 | C-ECT began. |
| 13985 | C-REVERB2 began. |
| 14524 | Guest entered state 44. |
| 17057 | Peer detected R-SEGUE1. Guest entered state 53. |
| 17067 | First 136-sample native block. The first eight samples repeated at the end. |
| 18631 | R-RATES1 and R-MSG1 passed CRC and decoding, Nupmax 15. |
| 35168 | R-MSG-RA and R-RATES-RA passed, Bmax 3323. |
| 35575 | R-MSG2 and R-RATES2 passed, option 1. |
| 37630 | Peer accepted the 512-symbol R-B&G message and began C-SEGUE3. |
| 37641 | C-SHOWTIME and detection of R-SEGUE5. Guest entered state 115. |

The measured peer result is **C-SHOWTIME, 7616 kbps down and 1120 kbps
up**, framing mode 3 with trellis. The final 21 frames were rerun through
`replay` from the frame-37620 guest checkpoint with receiver history
reconstructed from the native TX capture. The result exposes
`downstream_kbps`, `upstream_kbps` and `training_events`. Event times in
that trace are sample offsets from C-QUIET2.

The strict pilot check rejected the 502T's R-B&G pilot gain of 512
against a calculated RMS gain of 509 (+0.05 dB). The AR7 peer uses
the existing interoperability option with a 0.1 dB limit and the modem's
advertised gain. CRC, bit totals and constellation checks still apply.
The default for other links remains strict.

Before the prefix transition each frame spans 512 samples. Afterward
the adapter consumes 544 downstream samples, strips the prefix before
the FFT, and interpolates all 136 native upstream samples including
the prefix. Gain, clock and FFT routing are bench hypotheses. The
continuation reconstructed the central receive clock with quiet blocks
before state 27 and captured native TX thereafter.

### Data-mode interrupt after the 502T's rate exchange

A separate diagnostic resumed the frame-37673 checkpoint with the existing
synthetic DSP-RAM and peripheral fixtures. The exact stop without an
additional reply is PC `0x5070`, reading `0x02010008` (32 bits). An
explicit test reply of zero allows the interrupted frame to return; replies
of one and all-ones also return. This is not an identification of the
hardware reset value. Without an explicit `0x02090148` byte reply the
next frame stops on that read at PC `0x5620`. Byte replies of 0, 1, 128
and 255 all let four consecutive data-frame interrupts return in state 116
with identical TX samples for the same input.

The guest arms `0x8000e901` with 35 bytes and `0x8000e951` with
238 bytes. Those are the negotiated upstream and downstream byte budgets
per data symbol (1120 and 7616 kbit/s respectively at 4000 data symbols/s).
On three runs of the same interrupted frame, the guest read the injected
35-byte upstream test pattern. All three runs returned 136 TX samples,
including the prefix, and the sample streams differed. This establishes a
native data-buffer-to-line-samples path for one symbol; it does not prove
correct coding, peer payload decode, ATM transfer, or link-up notification.

`tools/ar7/data_dma.py` identifies both buffers from the guest's observed
register writes and rejects incomplete or stale descriptors. Its ordinary
unit tests use captured register values only and do not need the firmware.

### Peer-decoded ATM and downstream buffer comparison

With an additional explicit zero diagnostic reply at `0x02090048`, the
checkpoint replay completed three peer Showtime superframes. The software
DSLAM received 121 consecutive numbered user cells upstream (5,808 exact
payload bytes), two idle cells, no header errors or uncorrectable RS
codewords, and one failure in two DSL framing CRC checks. The hardware
meaning of the new status reply has not been established.

A separate per-symbol capture compared the modem's downstream DMA output
with the software DSLAM's emitted ATM byte stream, not with a synthetic
receiver. After the deinterleaver filled, seven distinct consecutive
238-byte source blocks (indices 32–38) matched byte for byte. The modem
also exposed source block 36 twice, on frames 37709 and 37710, and the
next error burst started at the end of block 39. Its first bad position
moved from byte 231 to 223 to 215 and kept moving eight bytes earlier per
block. This is consistent with a bad input propagating through the
deinterleaver, not a persistent rate or byte offset error. A separate
numbered ATM check recovered exact cells downstream but also found
damaged cells and header errors. Neither direction is a clean link
qualification. The repeated DMA entry near the first sync symbol and the
first erroneous deinterleaver input need to be traced separately.

The timed comparison excludes the known first sync frame (37710), where
the DMA output repeats the preceding block. The burst remains after
excluding that repeat. Between frames 37713 and 37742 there are 29
captured damaged blocks and one missing DMA arm (frame 37719), then
21 consecutive matching blocks (4,998 bytes, frames 37743–37763).
Corruption therefore begins before the frame-37719 register stop and
cannot be explained solely by that read or by counting the stale
sync-frame buffer as a new block.

### Localizing the first downstream burst

In the longer baseline, two more bursts began at IRQs 37770 and 37839.
Both began nine IRQs before the next scheduled receive-side sync slot.
These starts alone do not identify the input symbol: the depth-32
deinterleaver releases the affected bytes later.

A focused replay recorded the 255-byte writes at firmware PC 0x10c0 and
the deinterleaved codewords at 0x1120. The software decoder recovered
the transmitted line bytes from the same quantized receive FFT input.
The native 0x10c0 writes matched those bytes at IRQ 37708 and IRQs
37711–37715. At IRQ 37709 the exchange sent its sync symbol, but the
firmware wrote 255 bytes to the data ring anyway. At IRQ 37710 the
exchange sent data and the firmware did not advance that ring.

Substituting the 255 native bytes from IRQ 37709 for the missing data
at IRQ 37710 in the software deinterleaver exactly reproduced the
firmware's observed 0x1120 output: codeword 36 clean, then codewords
37–42 with 7 to 8 altered bytes each. The software Reed–Solomon decoder
corrected those codewords. This localizes the first error to the bench's
receive-symbol timing and exposes a second discrepancy: the firmware
replay did not deliver equally corrected payload to DMA. The reason is
not yet known. This trace does not diagnose every later burst.

The reference test uses the negotiated framing (238 bearer bytes,
one overhead byte, 16 parity bytes, depth 32). One completely corrupted
data symbol is corrected; two adjacent corrupted symbols produce a
30-block burst with the observed 231, 223, 215 byte-position progression.
That two-symbol control illustrates the geometry; it is not a diagnosis
of two corrupt native symbols.

For DMA buffers 37713–37725 that armed, simply descrambling the affected
codewords without correction reproduced every byte written by the
guest. The native code also points register 0x02010040 at each 0x1120
codeword buffer and writes 0x21ff to 0x02010000. That is the hardware
decoder, now modelled: see [error correction](#error-correction).

Moving the software peer's sync waveform one IRQ later (swapping it
with the immediately following data waveform) removed the first burst
without changing payload order or decoder logic. In that replay, all
63 captured data blocks from IRQ 37705 through 37769 matched (14,994
bytes). The sync slot was excluded, and the capture still lacked one
record at IRQ 37719. The last 50 data blocks in that span were
consecutive with no missing record.

Later errors remained with timing fixed. The independent receiver
traced one to input IRQ 37767: two PCM samples clipped at the bench's
signed-16-bit conversion and 57 of 255 decoded line bytes differed.
The same recorded peer replay had four affected symbols (183 bad
bytes total); both halving the pre-FFT gain with matching receiver
normalization and widening the intermediate PCM eliminated all 183
in the independent decoder. This is a software input-path control,
not yet a complete native downstream pass.

The completed replay with both changes matched all 147 observed
downstream blocks in its comparison window (34,986 bytes, IRQs
37705–37856 inclusive). It excluded three sync slots and had no capture
record at IRQs 37719 and 37788, exactly one superframe apart. It did not
verify those slots. The peer's upstream counter still measured 121
numbered cells without payload errors and one DSL framing CRC failure.

TrainingPeer.emit(wide_showtime_pcm=True) exposes the verified headroom
behavior as an opt-in for FFT-backed replay. It retains the signed
16-bit FFT output and leaves training samples unchanged. The explicit
one-IRQ sync swap remains specific to the diagnostic capture schedule.

The apparent gap at IRQ 37719 was a capture filter, not missing payload.
The native trace arms a 238-byte downstream DMA but takes a different
upstream path (writes at 0x02090050 and 0x02090054, no usual 35-byte TX
arm). The downstream buffer matched the expected block, and 136 native
upstream waveform samples were still returned. Nine diagnostic replies
to 0x02090048 left this distinction unchanged. Capture RX and TX arm
events independently; absent TX alone is not a downstream failure.

The upstream CRC failure occurs on the first tested superframe (wire
CRC 0xc0, software 0x66), not the second (both 0xfc). The first decoded
upstream block preceded the initial regular TX injection; subsequent
numbered ATM payload passed. This locates the discrepancy to startup
but does not yet show how to reproduce the hardware CRC initialization.

The first upstream CRC also has a reproducible cause. At the first TX
data frame the native scrambler loads 0x00400000 at PC 0x1c1fc from
0x80003484, the bit-reversed 23-bit history represented as 1 by the
software decoder. Native input payload is zero; with initial history
zero, the peer falsely decodes 0x42 into its second payload byte. That
single bit-history difference accounts for the entire CRC mismatch.

Starting the software peer with the traced history
(Profile(ar7_up_descrambler_state=1)) makes the same unmodified native
waveform pass both upstream framing CRC checks (0xc0 and 0xfc), keeping
all 121 numbered ATM cells exact, with no skipped checks. The default
history stays zero. A firmware-free test reproduces the first-block
0x42 and first CRC failure with the wrong history.

For cold-run troubleshooting, add `--live` to the negotiating CLI. It
flushes the simulated frame counter, guest state changes, both sides'
observed G.hs signals, and decoded octets as they happen. A live counter
during a quiet tone interval means interrupts still return; it is not
equivalent to a valid G.hs transaction or line synchronization.

### Bidirectional ATM check

The default replay stops on peer Showtime. Add `--showtime-superframes 10`
to the command above to continue through ten upstream sync symbols.
Leave enough room in `--frames` for training plus 700 more interrupts.
The verification mode requires at least three superframes so it can
check multiple CRCs. It targets the AU image and the mode 3 allocation
above. Inspect `reason`, `downstream_data` and `upstream_data` in the result.
A frame limit, incomplete interrupt or lost sync cannot yield
`sustained Showtime`.

The data adapter holds one downstream symbol at the handoff from
C-SEGUE3. The first RX transfer occurs one interrupt after C-SHOWTIME.
The guest skips the 69th FFT for sync. Saturating the time samples
before this FFT clipped peaks and corrupted the deinterleaved stream.
The bench now preserves that headroom and saturates the packed I/Q
components. The upstream descrambler starts at 1 for this peer. The
first scrambled idle block showed bits 17 and 22 set, consistent with
the two scrambler taps and a single initial one. The zero-seed control
had a first-superframe CRC mismatch. All CRCs are checked.

* Downstream, the central transmitter sends numbered ATM cells on VCI
  35. On each armed RX transfer the bench reads 238 bytes at
  `0x8000e951`. It allows 64 transfers for the D=32 pipeline to fill,
  then compares every bearer byte to a separate serialized reference
  and checks delineated headers, sequence numbers and payloads.
* Upstream, the bench supplies 35 bytes of VCI 36 traffic at
  `0x8000e901` only when the firmware arms TX DMA. The central receiver
  decodes the native 136-sample blocks and checks sync, Reed-Solomon,
  CRC, HEC, payloads and sequence continuity. Both descriptors must
  follow the 68-data-plus-one-sync cadence.

The adapter assumes zero for the observed unmapped scratch ranges and
status inputs listed in `Showtime.input`. The two native packing loads
at `0xc14` and `0xc30` use aligned halfword reads with the original
pointer updates. These are bench assumptions. The checks use received
data and native state transitions independently of status pins.
This experiment does not verify the router host stack or a copper line.

The frame-37620 checkpoint continuation ran 720 interrupts through
frame 38340. State 116 began at 37651 and held through ten complete
upstream superframes (170 ms of line time). The receiver on each side
finished in ATM SYNC. The guest requested 689 RX and 680 TX transfers.

| Direction | Numbered cells checked | HEC errors | Damaged cells |
| --- | ---: | ---: | ---: |
| Downstream | 2800 | 0 | 0 |
| Upstream | 435 | 0 | 0 |

All 148750 downstream bytes checked after fill matched. Upstream had
no sequence gaps, corrected or uncorrectable codewords, or CRC errors.
Nine CRCs were available because the next superframe carries the CRC
for the previous one. This is a bounded bench run from a training
checkpoint.

### Extended 502T verification

With `--showtime-superframes 110`, allow 7600 interrupts from
C-SHOWTIME including its ten-symbol lead. The firmware held state 116
for 7590 symbols (110 consecutive superframes, 1.870 seconds of line
time) at 7616/1120 kbps. The run started at the frame-37620 training
checkpoint and ended at relative frame 45240.

At superframe 100, the original interpreter stopped at PC `0x1b2e0`.
The data overlay updates bits 16 and 15 of `0x02090140` and
`0x02090340`. These loads now read the last firmware writes at the
identified instructions. The continuation used the superframe-95
checkpoint, reconstructed central receiver history from the native
waveform and checked all 335 overlapping upstream symbols byte for
byte. State and cumulative DMA counts matched at all 19 five-superframe
checkpoints through superframe 95.

| Direction | DMA transfers | Unique numbered cells | HEC or payload errors |
| --- | ---: | ---: | ---: |
| Downstream | 7489 | 33336 | 0 |
| Upstream | 7480 | 4926 | 0 |

Downstream had 1767150 matching bytes after the initial 64 transfers.
The original checker counted 30242 cells, the restarted checker counted
4574, and 1480 of those overlapped. The central receiver saw 110 sync
symbols, 109 clean CRCs, no corrected or uncorrectable codewords and
no sequence gaps. A separate decode of the combined upstream capture
confirmed every VCI 36 header and numbered payload. Both receivers
finished in ATM SYNC. This measures simulated line time across a
checkpoint continuation, with the same hardware assumptions as above.

### Cold reset to sustained Showtime

Two runs on 18–19 December 2026 started from reset with no snapshot
loaded. Both negotiated G.hs, trained at 7616/1120 kbps and held native
state 116 until the bench stopped them after 101 Showtime superframes, at
frame 46276. Their recorded waveforms are byte-identical in both directions.

| Direction | Numbered cells | Payload bytes | Errors |
| --- | ---: | ---: | ---: |
| Downstream | 30587 | 1468176 | 0 |
| Upstream | 4522 | 217056 | 0 |

All 100 upstream framing CRCs that could be checked passed, with no
corrected codewords. Downstream was checked by comparing DMA bytes.
The runs used this bench plus a local wrapper that has since become
`--showtime-superframes` and `--checkpoint`.

This is about 1.7 seconds of simulated line time, on an ideal channel,
with the zero status replies and scratch values listed above. It does
not show real-time operation, the router's host stack or a copper line.

### Link-up report to the router

The matched D-Link `tiatm.o` marks the line connected only on mailbox
message `0x12`, `DSP_ATM_TC_SYNC`. Messages `0x00` (idle), `0x03` (active)
and `0x13` (`DSP_ATM_NO_TC_SYNC`) mark it down. Names come from the
[later driver source][openwrt]; the compare instructions at `0x78a0` to
`0x7938` in the original object confirm the codes. A second path,
`readDelineationState`, polls for state 2 in shared memory.

Two bench gaps hid this message:

* **The reply ring was full.** It has eight slots and the bench never
  advanced the host's read index at control +8. Seven unread messages
  from G.hs and earlier blocked everything after them. `Host` in
  `mailbox.py` now empties the ring after each frame.
* **The ATM hardware always answered "hunt".** The firmware routine at
  `0x3e0c` reads the low two bits of `0x02090144` every data frame, copies
  them to the driver's `delineationState` at `0x800104d8`, and posts
  `0x12` when the value becomes 2 or `0x13` when it stops being 2. The
  bench had fixed that register at zero.

The register now follows a cell delineator fed only the bytes the DSP
hands to its RX DMA, including the interleaver's initial fill. It is a
software stand-in for the ATM hardware. No mailbox or DSP state is written
to produce the message.

| Frame | Firmware output |
| ---: | --- |
| 39298 | State 115. |
| 39299 | Posts `0x03`. The driver decodes bit 30 of state word 2 as `ATU_RSHOWTIME`. |
| 39308 | State 116. |
| 39359 | Posts `0x12`; the driver would mark the line connected. |

A complete cold start on `682c46d` produced these frames, stayed connected
through three superframes and matched every recorded cold-2 sample through
frame 39514. That commit predates the cell counters below. In a control run,
resumed from the cold-2 checkpoint at 39296, that dropped cell alignment
from Showtime symbol 90, the firmware posted `0x12` at the same frame and `0x13` at 39388.

`--showtime-superframes` now also requires this report for `sustained
Showtime`. The result lists every message in `host_messages`, and `--live`
prints them. The driver also sets a TC-sync feature flag at `0x80010328`,
but this routine does not test it and the report appears without it.

### ATM cell counters

`atm_tc.py` models the counters behind the driver's cell statistics. The
firmware writes 1 to a select register, reads the shared data register and
adds the value to a total in shared memory:

| Select | Data | Total |
| --- | --- | --- |
| `0x02090050` | `0x02090048` | Upstream good cells |
| `0x02090054` | `0x02090048` | Upstream idle cells |
| `0x02090150` | `0x02090148` | Downstream good cells |
| `0x02090154` | `0x02090148` | Downstream idle cells |
| `0x02090160` | `0x02090148` | Downstream bad-HEC cells |
| `0x02090164` | `0x02090148` | Downstream overflow drops |

A select is modelled as capturing one count and clearing it. That is
inferred: the firmware adds each reading to a total, and the routine at
`0x3ed8` writes every select without reading. Upstream counts come from the
cells offered to the DSP; downstream counts come from the delineator fed by
the RX DMA. Overflow is always zero because the bench drops nothing.
`0x02090168` also selects `0x02090148`, at `0x5614`. Its meaning is unknown
and it reads zero.

Over three superframes, resumed from the cold-2 checkpoint, the firmware's
totals were 127 good and 8 idle cells upstream, and 647 good, 0 idle and 1
bad-HEC downstream. `--showtime-superframes` now fails if these totals
differ from the values the model supplied. They lag the line slightly,
because the firmware collects them periodically. `cell_counts` in the
result holds them.

The bad-HEC cell is a start-up effect of this model. The delineator gains
sync at receive frame 60, while the D=32 interleaver is still filling; the
bad header arrives in frame 61, and every byte is correct from frame 64.
Whether the real hardware counts such a cell is unknown.

The firmware reports that cell to the central office. In the next
superframe's frame 35 the overhead byte changes from `0xff` to `0xfe`,
clearing `ib16`, the HEC-I indicator (G.992.1 Table 7-2). The transmitted
samples therefore differ from the cold-2 recording from frame 39412, since
that run read every counter as zero. Hiding only the bad-HEC count restored
an exact match through frame 39480; supplying only that count reproduced
the difference.

### Native interpreter core

With the [native kernels](../../README.md) built, a cold start to link-up
takes about a minute instead of 98. `native/src/c62x.rs` ports the
instruction set of `reset.py`; `native.py` connects the two.

Python stays the authority. The Rust core stops before any packet it
cannot reproduce exactly: most hardware reads, reads of memory never
written, refused operands, conflicts and faults. Python then runs that
packet or raises its error. Without the library, or with
`OPEN_ADSL_NATIVE=0`, everything runs in Python as before.

The evidence that both give the same results:

* `test_ar7_native.py` runs random packets through both and compares
  registers, pending branches and loads, control registers, register
  writes and memory. About 240,000 more were run by hand without a
  difference.
* A cold start matched every cold-2 sample through frame 39411. From 39412
  it differs by the [HEC-I report](#atm-cell-counters).
* On 983 frames spread over that run, the interpreter also ran the frame
  and its complete state matched. So did 493 stretches of the
  [foreground program](#foreground-program) in the same run.

That comparison found one error that the random packets had missed: a
packet at frame 18763 stores twice to one address. The interpreter's
conflict check used a second copy of memory that the native CPU did not
keep. The copy is gone and the case has a test.

### Foreground program

Until December 2026 the bench parked the firmware at its foreground loop,
`0xf9b8`, and ran only interrupts. The foreground is not idle. During
training the firmware sets a flag at `0x80011268`, and the loop then calls
`0x93a8`. That call takes about 6.2 million cycles of software
floating-point arithmetic, some 31 ms at 200 MHz. It fills a triangular
array at `0x80004fe8` and a table at `0x80012408`. Its purpose has not
been identified. In data mode the loop also calls three maintenance
routines, including the EOC receiver at `0x1dbb0`.

`--negotiate` now runs this program between frame interrupts, for the
cycles that the handler left over. The next interrupt enters at a point
where the C62x accepts one: interrupts enabled, no branch in its delay
slots and, more strictly than the hardware needs, no load in flight.

The DSP clock is an assumption, 200 MHz by default. Change it with
`--dsp-mhz`; 0 parks the loop again. Memory stalls are not modelled. The
longest frame handler takes 39288 cycles, so meeting every frame needs at
least 160 MHz. Cold starts with 100, 150, 200 and 250 MHz budgets all
reached the same rates, link-up frame and cell totals without errors. At
200 MHz a run also held 101 superframes, with 30587 cells down and 4522 up.

What running it changes, measured over two cold starts at 0 and 200 MHz:

* The firmware sets the flag at frame 28019, during C-MEDLEY. Parked, the
  request stayed pending for the rest of the connection. Now it clears at
  frame 28156, 137 frames later.
* At the next frame the firmware writes `0x8080e` to `0x0201088c`, a gain
  field of its second channel that otherwise kept `0x80e`. That is a
  read-modify-write at `0x196a4` of its own last value, which the bench now
  allows as it already did for the first channel.
* Every transmitted sample is identical in both runs. The bench does not
  model the analog front end, so the gain has no effect on the signal.

The EOC receiver loads a word whose upper two bytes, `0x80011862`, were
never written. `0x1db5c` masks them off, so they are seeded with zero.

`test_ar7_cold.py` runs both variants from reset to link-up when
`AR7_DLINK_DSP` names the image.

### Receive FFT switch

`0x02010478` selects what the hardware puts in the receive bank: 1 for FFT
bins, 0 for raw samples. The name is inferred from what the firmware does.
It is 1 from boot. The firmware clears it at frame 93, scans 512 samples
for their peak at each of five gain settings, and sets it again at 148. It
does the same during C-REVERB1, and clears it once more in C-QUIET5.

`--fft-input` used to go by state number: raw samples before state 9 and
bins during all of training. Both were wrong:

* States 4, 6 and 7 read bins 40, 56, 64 and 88 to choose which G.hs tone
  to follow. Given raw samples, the choice was arbitrary. A silent line
  passed by luck. With noise the firmware often followed tone 88, of the
  B43 set, and never heard C-GALF1. Three of four runs failed at 24 dB SNR.
* In training the second gain scan measured FFT bins. The firmware then
  reported 48.5 dB of downstream attenuation on a line that has none.

Following the register, 32 of 32 G.hs exchanges passed, from a silent line
down to 5 dB, and the firmware reports 0 dB. Its gain settings have no
effect on the flat bench's signal; behind a [copper pair](#copper-pair) they do.

### Line noise

`--down-snr` and `--up-snr` add white Gaussian noise from the first frame,
G.hs included, at the 502T or at the central end. The value is the SNR of
each MEDLEY tone. The loop stays flat and lossless.

| SNR, dB | Firmware Bmax, bits | Downstream, kbit/s | Bench Bmax, bits | Upstream, kbit/s |
| ---: | ---: | ---: | ---: | ---: |
| silent | 3323 | 7616 | 375 | 1120 |
| 50 | | | 295 | 800 |
| 45 | 2659 | 7616 | | |
| 40 | | | 203 | 576 |
| 35 | 1771 | 6080 | | |
| 30 | 1547 | 5184 | 125 | 320 |
| 25 | 1107 | 3424 | 84 | 192 |
| 20 | 659 | 1632 | 50 | 96 |
| 17 | | | 0 | no link |
| 15 | 443 | 960 | | |
| 12 | 0 | no link | | |

Noise was in one direction at a time. With both at 30 or both at 20 dB the
rates were the same as in the table. Every link in it held four superframes
without a cell, CRC or byte error, and the firmware reported link-up. Other
noise seeds at 30/30, 20 and 15 dB down and 20 dB up gave the same rates.

* `Bmax` is each receiver's own count of the bits a symbol can carry.
  Downstream it is the firmware's, from R-MSG-RA; the central end scales
  its offers to it. Upstream it is the bench's, so that column tests the
  firmware's transmitter and framing at each rate, not its receiver.
* 7616 kbit/s is the bench's framing limit (one 255-byte Reed-Solomon
  codeword a symbol), not the firmware's.
* At 12 dB and below the firmware reports a capacity of zero. The bench
  still offers its smallest option, 32 kbit/s, and carries no cells.
* Four superframes, about 70 ms, are too short to measure the bit error
  rate of 1e-7 that the 6 dB margin aims for.
* Downstream the reference tone is 12 dB under nominal, because the
  central end cuts back its power on so short a loop.

New ground for the firmware at these rates:

* The ATM blocks shrink with the rate: 30 to 238 bytes down, 3 to 35 up.
  The firmware also reads the byte after its upstream block, so the bench
  seeds `0x8000eba9` plus the block size.
* At 35, 30 and 15 dB it decoded an EOC message while the interleaver was
  still filling, and posted `0x21`, `DSP_EOC`. It compares each EOC word
  with the last one, at `0x80011868`, which nothing had written. That is
  seeded with zero.
* A run at 15 dB, before the FFT switch was followed, reached a `CLR` with
  its bit range in a register. Both interpreters now have it and `SET`.

### Copper pair

`--loop` puts a cable from [`copper.py`](../../copper.py) between the two
ends: a length (`--loop 3000`, or `3000/24` for 24 AWG) or a G.996.1 test loop
(`--loop T#13`). `--noise-floor` sets white noise at both ends, -140 dBm/Hz by
default. Symbols now arrive late, misshapen and overlapping, and the firmware
has to sort that out with hardware the flat bench ignored:

| Register | What the bench does with it |
| --- | --- |
| `0x02040004`, `0x02040005` | Receive gain. Stage 1 (low nibble) is 3 dB a step up to 13, stage 2 (high nibble) 3 dB a step up to 4, stage 3 (low nibble of the second) 1 dB a step up to 2. The high nibble of the second sets the [analog equaliser](#analog-equaliser-and-second-receive-path). |
| `0x02010424` | Receive frame length in bytes, applied two frames later. The firmware moves its symbol boundary by writing one odd length, at frame 17171 or soon after, and sets 544 samples when the prefix starts. |
| `0x02030100` to `0x0203017c` | Time-domain equaliser: Q14 taps, two a word, low half first. Loaded in C-REVERB2, cleared in C-QUIET5, then loaded again. |
| `0x02010824`, `0x02031100` | The same two for the second receive path. |
| `0x02040010` | [Hybrid](#echo-and-hybrid): one bit each for balance networks 1 to 4, or none. |
| `0x02040024` to `0x0204003a` | Receive filter, two second-order sections of six registers each: exponent, a1, a2, b0, b1, b2. |
| `0x02030400` to `0x020306cc` | [Echo canceller](#the-502ts-echo-canceller): 360 taps, two a word. |
| `0x0203008c` | Its control: receive paths served (bits 0 and 1), delay in transmitted samples (8 to 13), right shift (16 to 19). |

Results at -140 dBm/Hz, each held for four superframes with no cell, CRC or
byte error, and with link-up reported by the firmware:

| Loop | Downstream, kbit/s | Upstream, kbit/s | Attenuation, firmware | Attenuation, cable |
| --- | ---: | ---: | ---: | ---: |
| 300 m, 26 AWG | 7616 | 1312 | 6.0 dB | 5.7 dB |
| 1000 m | 7616 | 1312 | 18.0 | 17.7 |
| 2000 m | 7616 | 1312 | 33.0 | 32.5 |
| 3000 m | 7424 | 1216 | 46.5 | 46.0 |
| 3500 m | 4736 | 1056 | 53.0 | 52.6 |
| 4000 m | 3104 | 896 | 59.5 | 59.1 |
| 4500 m | 1760 | 832 | 63.5 (field limit) | |
| 5000 m | 928 | 672 | 63.5 | |
| 5500 m | 352 | 512 | 63.5 | |
| 6000 m | no link: see [redialling](#redialling) | | | |
| T#7 | 2688 | 864 | 61.0 | 60.5 |
| T#9, three bridged taps | 3104 | 352 | 57.0 | 56.6 |
| T#13, two bridged taps | 2784 | 576 | 57.5 | 57.1 |
| C#4, two bridged taps | 7616 | 992 | 46.0 | 45.9 |

5500 m connects with each of four noise seeds, at the same rates. One of them used to fail, until the
[echo canceller](#the-502ts-echo-canceller) was modelled.

The cable column is the mean power loss over tones 33 to 255. The one level
constant in the model was fitted on a lossless line, so the agreement is a
check on both the cable and the gain steps.

How the register meanings were found:

* **Gain.** With the signal held low until the firmware's search reached a
  given step, then restored, the attenuation it reported moved by its own
  value for that step. All 25 steps were measured. The search raises the gain
  until the peak passes 4600, then goes back one step.
* **Frame length.** The boundary shift follows the cable: 66 samples at 300 m,
  75 at 1000 m, 96 at 3000 m, of which 64 are the model's own lead. With one
  frame of latency instead of two, the first prefixed window would end 29
  samples into the next symbol, and training fails there.
* **Equaliser.** Before the analog equaliser and the dither below were modelled,
  ignoring the firmware's taps on 3000 m gave 2592 kbit/s instead of 7264.

Assumptions and limits:

* The receive FFT is scaled by 1/32 here, not 1/128. The flat bench's scale
  left the weakest tones one count high. Rounding a fixed 4-point tone then
  looked noise-free in MEDLEY and drew bits the tone could not carry, which
  gave errors from 1 to 3 km. The scale and the level constant are fixed
  only as a product.
* That FFT is also dithered: a random fraction before rounding makes the error
  behave as noise. Without it, the top tones of a 1 km line, some 50 counts
  high, still drew up to 15 bits. Whether that caused errors depended on when
  training began. The weakest tone's SNR, over 2^bits - 1, rose from -5 to 29 dB.
* The central end's gain is set from the cable. Its equaliser and echo canceller are
  [trained](#the-central-end).
* Noise here is white. [Crosstalk](#crosstalk) lowers these rates.
* The 502T has no transmit gain to model. The firmware sets its converter's transmit
  registers once, at boot, and sends at the same level on every line from 300 to 4000 m.
* On a long line a few strong low tones dominate, and now and then they line up
  beyond the converter's 16 bits. At 4 km 4 symbols in 13800 did in one run.
  The firmware repairs the damage. That was before the analog equaliser was modelled.

### Analog equaliser and second receive path

The AR7 has two receive paths behind one converter. Each has its own FFT switch,
frame length, time-domain equaliser and DMA buffer. The second path's registers lie
0x400 (0x1000 for the equaliser) above the first's, and its buffers are at
`0x8000d6d4` and `0x8000db14`. TI's `dev_host_interface.h` also keeps two of each
SNR array. The bench used to leave the second path silent.

The firmware listens there in C-REVERB1, with the analog equaliser at 0, to set it.
Over 16 symbols it sums the power X in tones 40 to 103 and Y in tones 184 to 247.
From `0x11ca4`: X up to 80000 gives 5, else the first n from 0 to 4 with
X < 2^(n+1) Y, else 5. So each step answers 3 dB of tilt. With silence it always
chose 5, and the bench ignored that too.

The header gives the setting in dB/MHz but not the size of a step. The firmware
shows it. It estimates the cable's length in feet at `0x8001023a`, and allows for
the equaliser. The estimate for a 1000 m pair, with the setting forced:

| Modelled slope a step | Setting 0 | Setting 3 | Setting 5 |
| --- | ---: | ---: | ---: |
| none | 4657 | 8325 | 10839 |
| 5 dB/MHz | 4657 | 5431 | 6017 |
| 6.5 dB/MHz | 4657 | 4561 | 4569 |

Only the right slope makes the estimate independent of the setting: 6.4 dB/MHz, by
interpolation. Left to itself, the firmware now chooses 1 at 300 m, 2 at 800 m, 3 at
1000 m, 4 at 1200 m and 5 from 2000 m.

* The filter is minimum-phase and straight in dB up to 1.1 MHz. Both are assumed.
* So is where it has 0 dB, 300 kHz. That only trades against the gain stages.
* The estimate itself is some 1400 ft too long at 1000 m. What the firmware expects
  there is not known.
* The second path is fed only with `--loop`, not on the flat bench.

### The second equaliser

In C-MEDLEY, from about frame 25030 to 28100, the firmware switches the second path's
buffer to raw samples and trains its equaliser. Every third frame:

1. It transforms the last 512 of the frame's 544 samples.
2. The code at `0x8f00` subtracts samples 512 apart: the 32 of the cyclic prefix, and the
   end of the symbol that they copy. With those `0x19ce0` slides the window back a
   sample at a time, without another transform. That gives one tone, number 40, at
   32 window positions.
3. `0x173e0` adds the products of the 32 values to a matrix at `0x80012400`, and `0x17554`
   their products with the known MEDLEY data to a right-hand side at `0x80004de8`.

After 1024 of those it solves the equations by elimination, and loads the taps at frame 28272
or so. Solving the matrix exactly did not give the same taps, so a step is still missing here.

The bench gave the path only the last 512 samples of each frame, and filled the buffer up with
the first 32 of those again. So every difference was zero, and every window position said the
same. The solution was numbers without a shape, up to 4000 either way and different with
each noise seed. The path now keeps the whole frame:

| Second equaliser | Before | Now |
| --- | ---: | ---: |
| Correlation at 4000 m between two noise seeds | 0.37 | 0.93 |
| 4000 m, kbit/s | 2752/896 | 3104/896 |
| 5500 m, four noise seeds | 256/512 or 320/512 | 352/512 each |
| T#9 | 2464/352 | 3104/352 |
| T#13 | 2208/576 | 2784/576 |
| 2000 m, 10 `t1` | 3616/1312 | 4032/1312 |

None of 34 lines, with and without crosstalk, got slower.

**Very quiet lines** can still train badly. At 980 and 1000 m, at -140 dBm/Hz, the second path
ends up some 25 to 30 dB worse than the first, with each noise seed. At 950 and 1020 m it does
not, nor at 1000 m with 10 dB more noise. The 32 window positions then differ by so little
that the equations hardly have a solution. It costs nothing: the firmware uses the
first path there, and 7616 kbit/s is the most it can do.

### Combining the two paths

The firmware does not add the two paths up. It picks one for each tone, once, at frames 36269
and 36270, just after C-MEDLEY:

* `0x18468` compares the SNR of each tone on the second path (`0x80010e90`) with the first
  (`0x8000867c`). Where the second is higher it writes a 1 to a table of 256 bytes at
  `0x80011090`, and copies that SNR and the tone's one-tap equaliser over the first path's.
  The pilot, tone 64, always stays with the first.
* From then on, with the flag at `0x80010e84` set, `0x18440` takes each tone from the path
  in the table. The bits are loaded by the combined SNR.

TI's header calls this `MATH_FUNC_combineArrays`. The bench has nothing to add, as it feeds
both paths. What the second is worth, with noise put in its place from C-MEDLEY on:

| Loop | Tones on the second path | Its gain there, tones 33 to 249 | Both paths, kbit/s | First only |
| --- | ---: | ---: | ---: | ---: |
| 1000 m | 4 | 2.6 dB | 7616/1312 | 7616/1312 |
| 4000 m | 149 | 2.8 dB | 3104/896 | 2624/896 |
| 5500 m | 157 | 4.0 dB | 352/512 | no link |
| T#9 | 193 | 4.5 dB | 3104/352 | 2272/352 |

It wins most clearly on tones 33 to 45, next to the upstream band. Only the second path has
an [echo canceller](#the-502ts-echo-canceller): at 4000 m tone 34 has 36 dB there and 4 dB on the first.

### Two clocks

The two modems have a crystal each. With `--loop`, the 502T samples the line with its own, and
`--clock-ppm 50` makes it 50 ppm faster than the central end's. `modem.py` has the option too.

**How the firmware follows.** It turns the pilot, tone 64, against a stored reference
(`0x80012264`), and what is left of the angle drives a proportional and integral loop at
`0x80012248`. The result is a signed 9-bit number: its low byte goes to `0x0204000a` and its
top bit to `0x0204000b`, once a frame.

1. **In G.hs** tone 64 is one of the carriers, and the loop locks within some hundred frames. It
   holds the result while there is no pilot.
2. **From C-PILOT2 on**, state 36, it follows the pilot.
3. **In state 42** it pushes the clock 128 steps away for 100 frames, to the side with more room,
   and then locks wherever that left it. What it learns from this was not followed. Its samples
   end up about 3.5 from where they were.
4. **In state 59**, when the prefix starts, it takes a new reference: up to 0.3 samples more.

While the firmware holds its correction it can be a few ppm off, after a redial up to 7, and
its samples drift by up to 15. So the central end has to measure the upstream again after
step 3. It does so in R-REVERB2, before it looks for R-SEGUE1; otherwise some redials
failed. After step 4 it refines that in R-MEDLEY. With R-REVERB1 alone, as before,
training failed or the data was full of errors.

| Loop | Offset, ppm | Steps settled at | kbit/s |
| --- | ---: | ---: | ---: |
| 300 m | -50 | -100 | 7616/1152 |
| 1000 m | 0 | 0 | 7616/1312 |
| 1000 m | 50 | 100 | 7616/1312 |
| 1000 m | -100 | -200 | 7616/1216 |
| 2000 m | 100 | 200 | 7616/1216 |
| 4000 m | 0 | 0 | 3072/928 |
| 4000 m | 50 | 100 | 3072/928 |
| 5000 m | 50 | 100 | 960/672 |
| 5500 m | 0 | 0 | 352/544 |

Before, both ends shared a clock, the pilot stayed 33 degrees off, and the number ran to its limit.
The tables in the other sections are from then. The rates at 4000 and 5500 m were 3104/896
and 352/512. Redials connect too, with offsets of -100 to 50 ppm.

* **Assumed:** half a ppm a step. The firmware's loop settles only if a higher number slows the
  clock, so the sign is not a guess. In a run at 1000 m, 1 ppm a step locked just as well.
* **Not modelled:** the 502T's clock in the upstream half of G.hs. The central end needs no
  exact timing there.
* **5500 m with an offset** fails with some noise seeds. In R-REVERB1 the firmware also sends a tone at
  276 kHz, the pilot's own frequency. At 5500 m its echo is as strong as the pilot, and
  the two can cancel. How strong the echo is depends on the assumed
  [transmit filter](#echo-and-hybrid).

### Echo and hybrid

A modem hears its own transmitter. With `--loop` the 502T now does too. The hybrid
subtracts a copy of the transmitted signal, made with a balance network that imitates
the line. What the network gets wrong comes back as echo.

**Choosing a hybrid.** The firmware does this itself when it starts to send
R-REVERB1, at frame 11031 or soon after. It sets `0x02040010` to `0x80`, `0x81`, `0x82`,
`0x84` and `0x88` for 18 frames each, and keeps the cheapest. These are TI's
"none" and hybrids 1 to 4: the driver's `DEV_HOST_phyPerf_t`, here at `0x800106d0`,
holds the five costs and the choice. Until echo was modelled there was nothing to
measure, and the choice meant nothing. Now the cost follows the echo's power (measured before
the analog high-pass below was added):

| Loop | Echo with none, then 1 to 4, dB | Cost, thousands | Choice |
| --- | --- | --- | --- |
| 300 m | -11, -18, -16, -17, -11 | 4657, 568, 1537, 803, 4435 | 1 |
| 600 m | -11, -22, -18, -29, -12 | 2057, 268, 279, 111, 1469 | 3 |
| 4000 m | -12, -31, -22, -27, -14 | 2374, 83, 341, 155, 2014 | 1 |
| C#4 | -14, -14, -17, -12, -15 | 2745, 3982, 3617, 6751, 5145 | none |

The dB are means over the upstream tones, against the transmitted signal.

**Receive filter.** The firmware loads a high-pass at 120 kHz for training, a band-pass
for G.hs, and nothing while it searches for its receive gain. So it sets the gain with
the echo included, as the converter has to carry both.

**Symbols do not line up.** The firmware moves its receive boundary, but never writes an
odd length to the transmit frame registers `0x0201041c` and `0x02030068`. So the edges of
upstream symbols fall inside downstream ones, and spill into the lowest downstream tones.
An earlier note here of a transmit shift was wrong: that was the second receive path's.

What echo costs without a canceller, at -140 dBm/Hz, with the receive filter in both
cases (measured before [codewords were spread](#codewords-over-several-symbols)):

| Loop | Without echo | With echo |
| --- | ---: | ---: |
| 1000 m | 7616 | 7616 |
| 3000 m | 7616 | 6912 |
| 4000 m | 3232 | 2368 |

Assumed, as neither firmware nor driver says:

* **Balance networks.** Each is a resistor in series with a resistor and a capacitor in
  parallel, in standard values near the best fit to four typical lines.
* **Transmit filter.** It just meets G.992.1's upstream mask, 48 dB an octave from
  138 kHz. This sets how much echo reaches the downstream tones, and so the rates above.
* **Analog high-pass.** Second order at 138 kHz, ahead of the converter. Without it
  the standard test loops T#9 and T#13 do not connect. A fourth-order one changes
  the rates by 10% at most.

### The 502T's echo canceller

The AR7 has an echo canceller of its own, a filter that turns what is being sent into an
estimate of its echo and subtracts that. The bench used to ignore it. TI's driver source
has a header for it, `phy_ec.h`, whose frame counts match what the firmware does from
frame 17383, in the 502T's silence between R-REVERB1 and R-REVERB2:

1. It zeroes the equalisers and loads one tap of -512. Then it stores a single sample of
   32767 in the transmit buffer and looks for the sample that comes out. Nothing else can
   be there, so the canceller must work after the equaliser.
2. It sets the second equaliser to unity and sends one such sample in every frame. It
   averages what comes back over 256 frames and makes the filter from that.
3. Late in C-MEDLEY it gives the second path its real equaliser, and a new filter to match.

The bench had missed the samples, as the firmware stores them past the copy routine that
the bench watched. It trained on silence.

| Check | Result |
| --- | --- |
| Echo over the filter it fits, 1000, 3000 and 5500 m | 1/512 each time, to 0.1%, correlation 0.992 to 0.996 |
| Second filter against the first one put through the new equaliser, six runs | correlation 0.9999 or more, gain 0.999 to 1.000 |

So one tap of 512 is unity, and the -512 of the first step is just that. Only the second
receive path is served. The firmware leaves the control's low bits at 2.

**What was wrong at 5500 m.** The firmware reads C-RATES-RA three ways: from tones 43 to
46, from 91 to 94, and from the two combined. Each needs all its 122 bytes right. Without the canceller
the echo on tone 43 was as strong as the signal, and spoiled the same bytes each time.
Noise on the upper tones then only had to hit one of those: with one seed it did, in byte
22, all three failed, and the 502T went silent.

These rates are from before the [second equaliser](#the-second-equaliser) was put right:

| Loop | Before, kbit/s | With the canceller |
| --- | ---: | ---: |
| 3000 m | 6944/1216 | 6976/1216 |
| 4000 m | 2624/896 | 2752/896 |
| 4500 m | 1536/832 | 1696/832 |
| 5000 m | 672/672 | 864/672 |
| 5250 m | 352/576 | 544/576 |
| 5500 m | 192/512, 1 of 8 failed | 256/512 or 320/512 |
| 4000 m, 10 `t1` | 448/864 | 608/864 |

* **Timing** is assumed. The firmware measures the canceller's delay but adds a fixed 128
  samples, so an echo that comes sooner is cut off. The bench's filters give theirs an
  arbitrary delay, and `CANCELLER_LATE` makes up for it. From 240 to 360 samples
  the filter comes out the same. At 0 most of the echo was cut off, and no rate changed.
* The filter leaves echo above tone 42 or so.

### The central end

The other end of the line is the bench's own: `Central` in
[`gdmt_init.py`](../../gdmt_init.py). With `--loop` it hears its own transmitter too,
and has to train its receiver on what arrives. It used to be handed the exact inverse
of the cable, and heard no echo.

| Part | Trained in | How |
| --- | --- | --- |
| Equaliser, 8 taps at 552 kS/s | first half of R-REVERB1 | Shortens the line's response to the length of the cyclic prefix, at the delay that promises most bits. The rest of R-REVERB1 measures the result. |
| Echo canceller, 128 taps at 2.208 MS/s | C-REVERB2, while the 502T is silent | Least squares from what the central end sends to what it hears |

What a trained receiver costs, in kbit/s upstream at -140 dBm/Hz (measured before
[codewords were spread](#codewords-over-several-symbols)):

| Loop | Exact inverse, no echo | Trained, with echo |
| --- | ---: | ---: |
| 2000 m | 1120 | 1120 |
| 3000 m | 1120 | 1024 |
| 4000 m | 1056 | 768 |
| 5000 m | 800 | 544 |
| T#9 | 960 | 352 |
| C#4 | 1120 | 800 |

Neither part changes what goes out on the line. Both log a line in the central end's trace.

* **The canceller is needed.** The two directions' symbols do not line up, so
  downstream tones spill into the upstream ones. In an offline model of 4000 m,
  with random upstream data, echo alone took upstream capacity from some 1050 kbit/s to
  between 100 and 200.
* **What it cannot learn.** The central end sends nothing below tone 33, so the
  echo there is a guess. What is left falls mainly on the highest upstream tones.
* **The equaliser needs more than its own tones.** Fitted to tones 7 to 31 alone, it
  rang for longer than the prefix, and 2000 m gave 768 kbit/s. So the estimate of
  the line is carried on to tones 1 and 60, along the curve of a plain cable.
* **More taps are worse**, at 16 as at 32. They follow the estimate's errors.

Assumed for this end:

* **Transmit high-pass.** A seventh-order Butterworth at 145 kHz, which just meets
  G.992.1's reduced-NEXT mask (Figure A.2). As at the 502T, it is applied to the echo alone.
* **Hybrid.** One fixed balance network, the same as the 502T's hybrid 1.
* **Converter.** None. In the offline model 14 bits made no difference.
* G.hs is not affected: this echo starts with training.

### Codewords over several symbols

Reed-Solomon check bytes take room whatever the line carries. With one codeword a
symbol (S = 1) they are 16 bytes down and 8 up, or 512 and 256 kbit/s. G.992.1 lets a
codeword span up to 16 symbols, which share the check bytes. With `--loop` the central
end offers the span that carries most: 1, 2, 4 or 8 symbols down, 1, 2 or 4 up.
The interleaver's depth falls as the span grows, so the delay stays the same.

| Loop | S = 1, kbit/s | Best span, kbit/s | S down/up |
| --- | ---: | ---: | --- |
| 1000 m | 7616/1120 | 7616/1312 | 1/4 |
| 3000 m | 6944/1024 | 6944/1216 | 1/4 |
| 4000 m | 2368/768 | 2624/896 | 2/4 |
| 4500 m | 1280/704 | 1536/832 | 4/4 |
| 5000 m | 544/544 | 672/672 | 8/4 |
| 3000 m, 10 `t1` | 1504/1024 | 1696/1216 | 2/4 |

A codeword still has at most 255 bytes, so fast lines keep S = 1 downstream. A lost
symbol is still repaired at 4000 m. These were measured before the
[502T's echo canceller](#the-502ts-echo-canceller) was modelled.

This turned up an error in the bench. Its framer sent S - 1 symbols of fill before the
first codeword. The firmware expects codewords to start with the superframe, as
G.992.1 7.4.1.2.2 has it, so no codeword decoded. Its own upstream codewords start
there too. The bench's two ends shared the error and never noticed. The interleaver
delays later bytes for longer, so a frame's bytes are ready when they are due, except
at very small depths.

With S > 1 upstream the firmware's scrambler and CRC leave out its first frame, which is
whatever its memory held. The first superframe therefore always costs one CRC error,
and after a redial one codeword too, as the memory then holds the last connection's data.
None follow. The router's
status page shows it as one CRC and 68 HEC errors upstream, which then stay put.

### Crosstalk

With `--loop`, `--crosstalk KIND:N` adds the noise that N other pairs in the
cable couple into this one, on top of `--noise-floor`. Repeat it to mix
services. `modem.py` takes it too. The spectra and coupling are those of G.996.1
clause 7, from [`g9961.py`](../../g9961.py):

| Kind | Neighbours | At the 502T | At the central end |
| --- | --- | --- | --- |
| `adsl` | G.992.1 ADSL | upstream NEXT, downstream FEXT | downstream NEXT, upstream FEXT |
| `dsl` | ISDN basic access | NEXT | NEXT |
| `hdsl` | HDSL | NEXT | NEXT |
| `t1` | T1 in an adjacent binder | NEXT | NEXT |

NEXT is coupled from transmitters at the same end, FEXT from those at the far
end, through the cable. White noise is filtered to the spectrum, and a test checks
the result to within 1 dB at both ends. It is present from the first frame, G.hs included.

Downstream/upstream in kbit/s, at -140 dBm/Hz. Every link held four superframes
with no byte error, and no CRC error after the first superframe:

| Loop | None | 24 `dsl` | 10 `hdsl` | 24 `adsl` | 10 `t1` |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1000 m | 7616/1312 | 7616/1248 | 7616/1024 | 5760/992 | 7424/1312 |
| 2000 m | 7616/1312 | 7616/992 | 7616/736 | 5888/640 | 4032/1312 |
| 3000 m | 7424/1216 | 6656/672 | 5568/384 | 6016/320 | 2080/1216 |
| 4000 m | 3104/896 | 2432/320 | 1408/160 | 2752/96 | 768/864 |

With `t1` the rates looked lower than the SNR on each tone allows. The firmware does
load the bits, more than a simple count predicts: 548 a symbol at 3000 m against 517, and 1143
at 2000 m against 1049. The rest went on check bytes, 128 bits of each symbol, which weigh most
where few bits are left. [Longer codewords](#codewords-over-several-symbols) win part of it back.

The [analog equaliser](#analog-equaliser-and-second-receive-path) matters here.
Without it the firmware trained on a signal it had not asked for, and noise that
grows with frequency upset its time-domain equaliser and symbol boundary:

| 1000 m, 24 `adsl` | Boundary shift | Downstream, kbit/s |
| --- | ---: | ---: |
| Neither modelled | 63 | 1376 |
| Second receive path only | 63 | 1632 |
| Both | 70 | 5472 |

These were measured before [echo](#echo-and-hybrid) was modelled.

Limits:

* The ADSL neighbours transmit at full power on every tone from 7 up, as in G.996.1,
  also downstream. Neighbours that keep to separate bands, as this bench's central
  end does, would disturb upstream less.
* Our own downstream is cut back on short loops, by 12 dB at 1000 m and 6 dB at
  2000 m. The neighbours' is not.
* The neighbours are there from start to end. None switches on during SHOWTIME.

### Error correction

The firmware does not decode Reed-Solomon codewords itself. A hardware unit
does, and the bench models it in [`corrector.py`](corrector.py):

| Register | Meaning |
| --- | --- |
| `0x02010040`, `0x02010044` | Address of the deinterleaved codeword, and its length in words |
| `0x02010000` | Bit 0 starts it, bits 1-8 are the codeword's bytes with the sync byte, bits 9-13 its check bytes |
| `0x02010008` | Bits 0 and 1: not repaired. Bits 16-19: number of wrong bytes |
| `0x02010010`, `0x02010028` | Their positions, and the values to XOR, a byte each |

The firmware reads the result a symbol later, at `0x1c440`, and makes the
corrections in its buffer itself. The meanings come from that routine. As a
check, the codewords at the start command are valid ones for the code of
G.992.1. Which of the two failure bits means what is not known.

Until this was modelled `0x02010008` read as 0, "no errors", so nothing was ever
repaired. It showed as one burst of 14 wrong bytes, 2.5 s into a 4000 m run.
One symbol had peaked at 39545, over the converter's 32767, and damaged one byte
in each of 5 codewords; descrambling made 14 of them. Without the converter's
limit, or with two other noise seeds, that run had no errors. Now the
firmware's own FEC counter rises by 5 there and all 200 superframes are free of
errors.

A few codewords fail at the start of each connection, while the interleaver
fills. That costs one CRC error.

### Dropouts and noise bursts

With `--loop`, `--drop 700:100` loses the signal for 100 symbols, 700 symbols
into SHOWTIME, and `--burst 700:200:-125` adds noise at -125 dBm/Hz instead.
Append `:up` or `:both` for the other direction. A symbol is 0.246 ms. All of
these start at symbol 700, downstream (measured before the echo canceller was modelled):

| Line | Fault | Bytes in error | What the firmware does |
| --- | --- | ---: | --- |
| 4000 m | 1 symbol lost | 0 | Repairs it: see [error correction](#error-correction) |
| 4000 m | 10 lost | 865 | Nothing |
| 4000 m | 10 at -110 dBm/Hz | 856 | Nothing |
| 4000 m | 100 lost | 8155 | `0x13` 28 symbols in, `0x12` 37 symbols after the end |
| 4000 m | 200 at -125 dBm/Hz | 13570 | `0x13`, then `0x12` 34 symbols after the end |
| 4000 m | 1400 lost | 112791 | `0x13`, then `0x12` |
| 4000 m | 1450 lost | | Leaves SHOWTIME at symbol 2140 |
| 1000 m | 1 symbol lost | 0 | Repairs it |
| 1000 m | 200 at -125 dBm/Hz | 0 | Nothing: the line has margin to spare |
| 1000 m | 200 at -110 dBm/Hz | 0 | Nothing |

`0x13` and `0x12` are `DSP_ATM_NO_TC_SYNC` and `DSP_ATM_TC_SYNC`. In short:

* **Reports.** Each fault raises the far-end error indicators (FEBE, HEC) that
  the central end counts, and long ones the remote defect indicator (RDI).
* **Giving up.** The firmware leaves SHOWTIME, state 116, after 21 missed sync
  symbols in a row, 0.36 s. 1400 symbols cover 20 and it recovers; 1450 cover
  21 and it does not, at 1000 or 4000 m, or from symbol 735.
* **After that.** It waits in state 117 for 16000 symbols (3.9 s) even if the
  signal is back, returns to state 0 and posts `DSP_IDLE` with `0x74`, the
  state that failed. The run ends there as `502T dropped the link`, unless
  `--redials` is given.
* **Upstream.** 100 lost symbols cost the central end 3 CRC errors and 3 cells.
  The firmware does not notice, and 2000 lost symbols do not drop the link.
* During long dropouts it also posts `0x21`, `DSP_EOC`, for noise it takes for
  EOC messages.

### Redialling

`--redials N` plays the router's driver after the link drops, up to N times.
The driver answers `DSP_IDLE` with `HOST_ACTREQ`; the bench adds nothing else.
The DSP keeps its memory and registers, and a new central end answers it. Each
connection prints its own result. `--frames` applies to each of them, 60000 is
enough, and faults keep counting from the first SHOWTIME:

    --loop 4000 --drop 700:20000 --redials 2 --showtime-superframes 11

* **Recovery.** The firmware runs through states 0 to 116 again, fetching its
  overlays again on the way. At 1000 m it returns to
  7616/1312, as at first. At 4000 m, with 3104/896 at first, it gets 3040/896
  after a failed start, and at 5500 m 352/512 both times. None had errors. Redials
  used to land on other rates, 3104 or 2560 down at 4000 m, through a fault of the bench:
  between connections the firmware sends longer frames than it receives, and the echo fell up to
  3600 samples behind. Cells flow 40368 symbols
  (9.9 s) after the request. Its cell counters start again from zero.
* **Line still dead.** It repeats its opening tones (states 3, 4 and 13, every
  107 symbols) until it hears an answer, then connects as usual. The driver does
  not have to ask again.
* **Failed starts.** When the central end or the firmware gives up during
  G.hs or training, the central end falls silent. The firmware waits 16000
  symbols in state 117, as after a dropped link, then posts `DSP_IDLE` with the
  state that failed, and the next redial meets a new central end. The result
  reads, for example, `502T gave up in state 97`, with the central end's reason.
* **Dropouts in a start.** At 4000 m, 3000 symbols lost while the firmware trains its
  equalisers (Bmax 0, then state 87) or right at the start of C-MEDLEY (state 60) fail
  that attempt, and the next one returns to the full rates. Lost 4000 symbols into C-MEDLEY they
  cost only speed, 672 kbit/s down (before echo was modelled): the firmware measures the line on its first receive
  path there and on the second later. 12000 symbols cover both and fail. Later in
  C-MEDLEY 3000 do no harm. Before the second path was modelled 3000 symbols lost in
  G.hs also failed an attempt, and 300 to 2000 elsewhere in training did no harm.
* **Very long lines.** At 5750, 6000 and 6250 m the first attempt fails in
  state 17, waiting for the pilot, and the second in state 87, unable to carry
  the lowest rate. Before echo was modelled the second connected, at
  480/608, 352/576 and 192/480 kbit/s.

### Whole modem

`modem.py` runs the 502T's own firmware on both of its processors, joined as on
the board. The router side boots the AU V1 image's Linux 2.4 on an emulated
MIPS32 core. Its `tiatm` driver loads the DSP and talks to it, and `pppd`,
the firewall and the web server run on top:

```sh
(cd native && cargo build --release)
python3 -m tools.ar7.modem DSL-502T_V1.00B05.AU.bin ar0700xx.bin --far-port 8503
```

Then open <http://127.0.0.1:8502/>. The pages work after about 20 s and the line
connects after about two minutes. `--flash FILE` keeps the settings between runs,
and `--loop` sets the copper pair. The script listens only on 127.0.0.1 and
supplies the factory login. Nothing reaches a real network.

| Module | Models |
|---|---|
| `mips.py`, `native/src/mips.rs` | MIPS32 processor with TLB, exceptions and timer; native only |
| `router.py` | flash, serial port, interrupt controller, clocks and restarts |
| `ethernet.py` | the Ethernet port, and a computer at 10.1.2.1, outside the router's DHCP range, that relays local connections |
| `sar.py` | the ATM unit: AAL5 packets to cells and back, and [line tests](#line-tests) |
| `atm_oam.py` | the maintenance cells of ITU-T I.610 |
| `usb.py` | the [USB port](#usb-port), as the device side of a USB bus |
| `usbhost.py` | a small USB host with an RNDIS network driver, for tests |
| `usbport.py` | the USB port offered [to an emulated PC](#usb-to-an-emulated-pc) over a socket |
| `dspport.py` | the router's window onto DSP memory, and the DSP's interrupt |
| `exchange.py` | the far end: PPPoE or PPPoA login, then ping, DNS and one web page |
| `internet.py` | an optional way from there [to the real internet](#the-real-internet) |

The driver runs unmodified. It writes the DSP firmware through the window, sets
two of its options (`0x80010328` = 2, `0x800107e8` = 1) and releases it with bit 23
of the reset register `0x08611600`. The bench then starts the same firmware with
those options, and from there the driver and the DSP share the mailbox. The
driver's first connect request is dropped, because the bench's start-up already made it.
Its overlay pointers stay hidden from the DSP, since the bench has its own copy of the pages.

- **Status:** the pages show what the DSP reports. On the default pair that is
  Connected, 7616/1120 kbit/s, with margins of 29 and 14 dB.
- **Traffic:** `pppd` logs in with the image's default account (`username`) on VPI/VCI
  8/35 and gets 203.0.113.10. `--far-port` opens a web page at the far end,
  through the router's NAT and over the line.
- **Settings:** changing the modulation makes the driver send `HOST_QUIET`. The
  firmware drops the link and waits 16,000 symbols, and the driver redials.
- **Speed:** once connected, the bench is about thirty times slower than the real line.
  The router's clock therefore runs 4 times faster than the DSP's in training and
  40 times faster afterwards, close to real time.
- **Not modelled:** line rates in the ATM unit, and the boot loader. The
  reset button always reads as released.
- **Firewall:** once connected, the router accepts one new connection a second
  after a burst of five. The script keeps images and scripts, so only the first
  visit to a page is slow.

### Simultaneous ATM virtual circuits

The AU V1 firmware's factory configuration defines eight connection slots
(`nas0` to `nas7`); the TI SAR model supports 16 channels including its
unknown-circuit channel. On the original guest Linux, the factory
PPPoE/NAPT connection on `8/35` remains active while the guest opens a
second RFC 2684 bridged-LLC PVC `0/100` using its own `br2684ctl`:

```sh
br2684ctl -b -c 1 -e 0 -a 0.0.100
ifconfig nas1 198.51.100.1 netmask 255.255.255.0 up
cat /proc/net/atm/pvc
```

In the isolated bench, the guest allows forwarding between `br0` and
`nas1`; the existing PPPoE NAT rule on `ppp0` is retained. Wait for IPCP
and the default route to be installed by the guest before injecting
traffic. The second network is statically routed, not NATed, and its
independent far-end peer answers Ethernet ARP. No live device or outside
network is involved.

Cold-run result on 2026-12-27: the original DSP trained one DSL bearer,
the native driver reported both PVCs, and 24 pairs of independent
1,200-byte ICMP payloads completed both ways. The PPP peer saw its
negotiated address and the static peer saw the original LAN address;
the client received both exact replies. That's 115,200 payload bytes,
665/666 cells (up/down) on 8/35 and 650/650 on 0/100, with 1,273
downstream selections while both queues were nonempty, zero AAL5
reassembly errors and zero SAR drops. The SAR-only regression also
passes the same payload volume with separate descriptors.

```sh
AR7_DLINK_DSP=/path/to/ar0700xx.bin python -m unittest -v test_ar7_multipvc
python -m unittest -v test_ar7_router.DeviceTests.test_interleaved_pvcs
```

This verifies the data paths and concurrent native Linux VC setup, not
the web UI configuration persistence, ATM traffic shaping/QoS or a
physical copper line. The native command-line configuration is volatile.

### Line tests

Tools > Test on the modem's pages sends ATM loopback cells to find out how far the
line works. "Segment" asks the DSLAM and "end to end" the provider's router. The
ATM unit does this without the CPU, on microcode that the driver loads. That is
3,940 bytes in `tiatm.o` (`SarPdspFirmware`), and it is code for TI's PRU core:

| Register | Meaning |
| --- | --- |
| `0x20` | Starts a loopback: the channel, and `0x1000` F5 end to end, `0x2000` F4 end to end, `0x4000` F5 segment or `0x8000` F4 segment |
| `0x24`, `0x83d0` | Its tag and the location ID it is for |
| `0x28` | The result, 1 or 0. Bit 26 of `0x0c` and code `0x1a` in the interrupt vector announce it |
| `0x85b4` | How long to wait, in ticks of 50 MHz. The driver sets 5 s |
| `0x83c0` | The modem's own ID. The driver leaves it all ones |
| `0x2c`, `0x30` | How many loopbacks from the far end it answered, F5 and F4 |
| `0x34` | The channel for cells of unknown circuits. The driver uses 15 |

F5 is a test of one circuit, F4 of the whole path that carries it. An answer
counts only with the same flow, tag and source ID. The unit also answers an
alarm from the network (AIS) with an RDI cell every second, until the alarm has
been gone for 2.5 s (2.5 to 5 s in the microcode). The driver lists the circuits that pass a test, and unknown
ones it hears, in `/proc/avalanche/avsar_pvc_table`. The modem's search for its
VPI/VCI reads that file.

From the router's shell, `echo e8p35c > /proc/sys/dev/dslmod` starts a test (`s`
for segment, VCI 0 for F4), and `/proc/avalanche/avsar_oam_ping` shows 1 for
passed, 0 for failed and 2 for still waiting. Before this was modelled it
stayed at 2.

- **Far end:** `exchange.py` answers for the circuits it has, segment and end to
  end alike. Its `test()` and `alarm()` send a loopback and an AIS cell to the modem.
- **Inferred:** how the unit recognises a path. The microcode only sees the
  result of that lookup. Here the paths of open circuits are known.
- **Not modelled:** continuity-check cells, alarms that the driver raises itself,
  and damaged maintenance cells beyond dropping them.

### USB port

The modem is also a USB network adapter, "TI RNDIS Network Adapter" (`0451:6060`). The
AU V1 image's `avalanche_usb` driver runs it and the router bridges it with Ethernet. With the
test host attached, the router's DHCP server gives it an address and its pages open over USB.
`modem.py --usb-port` offers it [to an emulated PC](#usb-to-an-emulated-pc).

```sh
python3 -m unittest test_ar7_usb test_ar7_usbport
```

Everything here comes from the driver's code; no data sheet was used. Registers are at
`0x03401000`, one byte to a 32-bit word, and the interrupt is channel 24.

| Endpoint | Carries | Through |
|---|---|---|
| 0 | control requests | 8-byte buffers on the chip |
| 1, in and out | network packets | two rings of 256 packets of 64 bytes in RAM, placed by registers at `0x08611200` |
| 2, in | "an answer is ready" | two 8-byte buffers on the chip, in turn |

The driver polls the rings from a kernel timer. The other two endpoints interrupt, and
the register at `0x03401e48` gives the cause.

Two things the chip must do, since the driver does not:

- **New address:** the driver writes it before the request that sets it has ended. The chip has to
  answer to the old one until then.
- **Data toggles:** a bus reset starts them again. Otherwise the modem fails when plugged in a second time.

**Not known:** the order of simultaneous interrupt causes (the model gives the earliest first), what
the DMA channel settings mean, and bus timing, which is not modelled. V3 images have
a newer driver for the same registers, which has not been run.

### USB to an emulated PC

The USB port can be offered to another program on the same computer, such as 86Box with its
"D-Link DSL-502T ADSL Modem (USB)" network card. The first command runs the
[whole modem](#whole-modem), and the PC reaches the far end of the line. The second runs only
the router, at its real speed:

```sh
IMAGES=specs/pdfs/dsl-cpe/local/ar7
python3 -m tools.ar7.modem $IMAGES/dlink-au-v1.img $IMAGES/ar0700xx.bin --usb-port
python3 -m tools.ar7.usbport $IMAGES/dlink-au-v1.img
```

With Tiny Core Linux 16.2 in 86Box, pings to the far end take about 0.65 s and its page loads in
1.4 s. The PC can be restarted without losing the line. While the line trains, the router runs at
about a third of its real speed, so the PC can wait a minute or two for its address.

A PC polls a USB device thousands of times a second, too often to pass each transaction on.
So there are two USB hosts. This program is the modem's: it handles bus resets, addresses, toggles
and repeats. The device in the PC answers the PC's host from queues.

Either listens on TCP port 15502, on `127.0.0.1` only, for one PC at a time. Each message is a
type, an argument (one byte each), a 16-bit little-endian length, and that many bytes:

| From the modem | Argument | Content |
|---|---|---|
| `V` | protocol version, 1 | |
| `D`, `C` | 0 | device or configuration descriptor |
| `S` | index | string descriptor, as ASCII |
| `P`, `U` | 0 | plugged in, with the descriptors sent before; unplugged, as when the modem restarts |
| `R` | number | that bus reset is done; what came before it is out of date |
| `A`, `N` | number | the answer to that control request, or its stall |
| `I` | endpoint | a packet to the PC |
| `O` | endpoint | the modem took a packet |

| To the modem | Argument | Content |
|---|---|---|
| `R` | number | reset the bus |
| `F` | configuration | choose it |
| `C` | number | a control request: its 8 bytes, then its data |
| `O` | endpoint | a packet from the PC |
| `I` | endpoint | the PC took a packet |

At most 64 packets wait on an endpoint each way. Suspend is not passed on, and `usbport.py` does
not keep settings.

### The real internet

The far end is a model, and nothing leaves this computer unless `modem.py` is given `--internet`:

```sh
brew install libslirp
python3 -m tools.ar7.modem $IMAGES/dlink-au-v1.img $IMAGES/ar0700xx.bin --usb-port --internet
```

libslirp then makes ordinary connections of this computer from the router's packets, so it needs no
special rights. `example.test` and 203.0.113.x remain the model's.

- **Blocked, both ways:** this computer, the networks its interfaces are on (looked up every two
  seconds), and all private and reserved addresses. The router gets an "administratively
  prohibited" answer. Nothing listens for connections from outside.
- **Names:** this computer looks them up. Private addresses are left out of the answers, and names
  such as `printer.local` are not looked up.
- **Not blocked:** the public address of the home's own router. The model cannot know it, and some
  routers answer on it from inside. Nor is anything on the internet: an old, unpatched PC is
  behind two NATs, but can still open a bad page.
- **Only IPv4**, and packets that would wait more than two or three seconds for the line are dropped.

```sh
python3 -m unittest test_ar7_internet
```

### Web interface without the driver

This earlier version runs only the management programs, of another image (NZ
V3.00B02), under QEMU user mode:

```sh
python3 -m tools.ar7.webui \
  DLinkNZ_DSL-502T_singleimage_kernel_fs_V3.00B02.NZ.20060710 \
  qemu-user-static_7.2+dfsg-7+deb12u18+b3_arm64.deb \
  --bench ar0700xx.bin --loop 4000
```

Then open <http://127.0.0.1:8502/>. It needs Docker on an arm64 host with the
`debian:bookworm-slim` and `python:3.13-slim` images. The modem's container has
no network; the script passes requests in through `docker exec`, listens only on
127.0.0.1 and supplies the factory login. Nothing is kept: stopping the script
removes the containers. Changing the modem's LAN address makes its page send the
browser to that address on the real network.

The firmware's process manager (`cm_pc`), configuration manager (`cm_logic`),
`thttpd` and `webcm` run from the image. Three things differ from the router:

- QEMU user mode raises SIGBUS for unaligned MIPS accesses, which the router's
  kernel fixes up. `cm_logic` makes one at `0x4222d4` while reading
  `strings.xml`. The script changes the instruction in QEMU that picks this.
- `/proc/avalanche`, `/proc/ticfg` and `/proc/led_mod` are read from `/var`.
  The script writes the DSL driver's files there in the layout of the image's
  own `tiatm.o`. Without `--bench` they show an idle line.
- There is no ATM, bridge or PPP support, so the WAN never gets an address.
  `pppd` waits 30 s before each attempt; it would otherwise restart continuously.

When the line comes up the manager searches for a VPI/VCI and then reads
`avsar_pvc_table`. It crashes if that file is missing, so an empty one is supplied.

**With `--bench`**, the AU V1 DSP firmware runs on the line bench beside it. It
starts cold, trains over the `--loop` pair and stays connected until the script
stops, redialling when it goes idle. `driver.py` reads the status from the DSP's
memory at the addresses the matched driver uses, and the modem's own ADSL page
shows it. Nothing comes from the central end's copy of the figures.

- **Shown:** line state, modulation, rates, margins and attenuation. The
  driver's file also has the superframe, CRC, FEC and cell counts.
- **Not modelled:** transmit power (0), AAL5 packets (0) and the firmware
  version (blank).
- **Speed:** the bench runs about ten times slower than the real line. Training
  takes about 110 s and the page follows within about 10 s, its own polling interval.
- **Losing the line:** `--drop 12000:3000` cuts the signal 12000 symbols into
  SHOWTIME. The rates go to 0, the page shows Disconnected once the firmware goes
  idle, and Connected again after it retrains.

The two images differ: the web interface is NZ V3.00B02, the DSP firmware AU V1.
Only status passes between them. ADSL settings changed on the pages do not
reach the DSP, and no network traffic crosses the line.
