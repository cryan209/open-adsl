# Planet Metanoia host replay

Unicorn 2.1.4 ran the VC-2400MRx Xenos ARM dslcli and vdsl.ko download
routines against two packages. Each captured ioctl 0x7600 stream reached
the simulated HPI broadcast window at +0x300000 byte for byte. Each run
also wrote one byte each at +0x700000 and +0xb00000.

| Package and role | Range (end excluded) | Requests | Bytes | Last data chunk |
| --- | --- | ---: | ---: | ---: |
| Xenos 1416c4 OT | 0x10000–0x3ef20 | 378 | 192288 | 288 |
| Award 5 1413c1 OT | 0x10000–0x3eb9c | 376 | 191388 | 412 |
| Award 5 1413c1 RT | 0x3eb9c–0x6eb6f | 386 | 196563 | 467 |

Xenos RT is empty. Award 5 is the useful pair for comparing CO and CPE.
Its own MIPS host code was outside this experiment. The ARM driver
transports bytes without establishing whether the target can execute them.

## Experiment details

The scripts and archives below live in the ignored local directory
`specs/pdfs/dsl-co/public-archives`. Use PLANET-XENOS-REPLAY.md for
the baseline. For Award, the experiment used temporary script variants.

1. Use award_package in fingerprint-metanoia-isa.py on FW_VC-230v2_v2.0b130822.zip.
   The extracted package SHA-256 was
   `9062bd473093150c26e21d43d191cdc26003221a6530fda19335d5059348f15b`.
2. In replay-planet-dslcli.py replace the fixed report and checks with
   rep(role) for 1 and 2 on the full package. Read three big-endian
   24-bit boundaries starting at 0x27. Check return zero, begin/data/end
   phases and concatenated data against the corresponding range. Save
   each role separately using the existing ioctl serializer. Injecting
   error 7 on call two returned 7 for both roles.
3. Run replay-planet-vdsl-driver.py separately for each capture. For its
   reference comparison only, supply the first 65536 package bytes followed
   by the selected range so the existing pkg[0x10000:] check applies.
   The writes come from the captured calls.

Award OT and RT HPI SHA-256 respectively

    9b63f576317905d86eeab0bc4061426575940231fa7f17de91416127261e0b42
    824b9cdd19df526017f6e3716fd93b0a788d76b3403bc8d7716234a160785d8a

## DSP execution

The earlier XOR maps are incorrect. Subtract the rotating key modulo
2^24 from each big-endian data word. Start at 0x123fed and rotate left
one bit per word in transmission order, skipping record headers. XOR
also exposes zeros because the encrypted representation of zero is the
key. Subtraction preserves the carries needed for other values.

All three reset vectors now read 0af080 000100 (JMP $100). The
[DSP56300 interpreter](https://github.com/dsp56300/dsp56300) executed
126 steps per image. The evidence establishes DSP56300 compatibility
for this path. It does not identify the exact silicon.

| Image | 0bf080 words with mapped targets | PC after step 46 | PC after step 126 |
| --- | ---: | ---: | ---: |
| Xenos OT | 580/580 | 0062b8 | 006312 |
| Award OT | 666/666 | 006165 | 0061bf |
| Award RT | 605/605 | 006663 | 0066bd |

The target counts are static scans. At steps 8–10 each image loads
X:006c70, adds one and stores the result. The harness checks the final
value of one. It assumes regions 0/1/2 are P/X/Y. PeripheralsNop
returns zero and discards writes, so the JSET at $13a falls through.
The original 126-step command stops just before `BSET #$12,X:>$fff70d`.
Ordinary absolute X/Y operands in the interpreter used RAM, not the
external-bus device hook. Out-of-range writes could therefore disappear
silently, including step 79's write of `010106` to `X:fff70c`.

`metaTrace --boot STEPS` uses the interpreter bus patch below to catch
these accesses. The two X registers are zero-initialized, 24-bit latches
with readback, not hardware models. At step 127 all three images read
`000000` from `X:fff70d` and set bit 18 (`040000`). At step 131 all three
write `000204` to the same register. The next unsupported access is a
write of zero to `Y:fffb01`.

The optional `--probe-y-zero` accepts only the 43 observed zero writes
in the `Y:fffbxx` initialization block. It does not accept reads, nonzero
writes, or writes to the holes in that block. This reaches the next block,
where all three images write zero to `Y:fffc01`:

| Image | Strict stop at `Y:fffb01` (step / PC) | Zero-write probe stop at `Y:fffc01` (step / PC) |
| --- | --- | --- |
| Xenos OT | 331 / `001e18` | 383 / `001e7c` |
| Award OT | 331 / `001df0` | 383 / `001e54` |
| Award RT | 329 / `001da7` | 381 / `001e0b` |

`--probe-y-zero=both` accepts the second block's 62 observed zero writes
under the same restrictions. The images then diverge:

| Image | Next stop after both blocks |
| --- | --- |
| Xenos OT | PC `000a97` writes `000700` to `X:ffffba`; PC `000a9b` then repeatedly branches while bit 4 of `X:ffffbb` is clear. The stub returns zero; the trace stops on the third poll (step 543). |
| Award OT | Step 3859, PC `0042cf`, writes `4b7008` to `Y:fffa06`. |
| Award RT | Step 4209, PC `003ff4`, writes `4b7008` to `Y:fffa06`. |

The Award code begins a transfer from X RAM to consecutive Y-space
addresses. The probe stops before accepting that data; it does not assign a
function to the block. The corresponding Xenos ready bit is not forced:
DSP56300 derivatives give `X:ffffbb` different register names, so those
maps alone don't identify this part's status source.

### What follows the first wait and the shared transfer

The opt-in `--probe-xenos-ready-once` returns bit 4 once, on the third
poll after the `000700` write. The firmware completes that call, reads the
next command from its Y-memory table, writes `200b00` to `X:ffffba`, and
polls `X:ffffbb` again at the same PC. This is a wait per command, not just
one startup wait. It does not establish what the hardware does to set the
bit.

The table at `Y:2324` contains 12 nonzero command words interleaved with
zeros before the next zero command at `Y:233c`. `--probe-xenos-ready-table`
applies the same single pulse after each of those 12 writes, in order.
A different command or unexpected X read after a pulse stops the probe.
With this input Xenos reaches the same `Y:fffa06` write as Award at
step 3074, PC `0044d0`, with the same `4b7008` value.

`--probe-transfer` records one ordered 24-write sequence in the
`Y:fffaxx` block. It doesn't implement reads or infer device behavior.
All three images write the same sequence except for `Y:fffa0a`, which is
`000001` in Award RT and zero in both OT images:

| Y address(es) | Value(s) |
| --- | --- |
| `fffa06–fffa09` | `4b7008 000000 000000 000000` |
| `fffa0a–fffa0c` | `000000` or `000001`, then `0004b0 001002` |
| `fffa0f–fffa1e` | Sixteen zeros from one `REP` dispatch |
| `fffa1f` | `000003` |

The next routine packs pairs of words from Y RAM and begins writing them
at `Y:fffa00`. It stops on the first such write:

| Image | Outer step | Store PC | Value |
| --- | --- | --- | --- |
| Xenos OT | 3256 | `004594` | `028038` |
| Award OT | 4041 | `004393` | `028038` |
| Award RT | 4357 | `0040b8` | `009011` |

### Packed table and the first read-dependent stage

`--probe-packed` records the five ordered writes at `Y:fffa00–fffa04`.
Each word contains two 12-bit fields. Award OT and Xenos OT both write
`028038 040048 058060 10117f 1ff000`; Award RT writes
`009011 019000 000000 000000 000000`. This establishes role-dependent
values but not what the fields represent. All images next write zero to
`Y:fffd00`.

`--probe-fffd` records 15 setup writes in `Y:fffdxx`, identical on all
three images. They include clearing `Y:fffd17`, then writing `001ce0` to
`Y:fffd18`. The firmware subsequently writes `100000` and `103800` to
on-chip `Y:ffffc5`, runs delay loops, and reads `Y:fffd17`. The strict
probe stops at that read (Xenos OT step 3308 / `005b00`, Award OT
4093 / `005950`, Award RT 4409 / `004231`). The read is not treated as
readback of the earlier zero write.

Only after that setup, `--probe-fffd-count=N` can supply a small
synthetic sample (1–16) to the **first** read. All three images use the
sample as a loop bound: inputs 2, 4, and 8 generate that many words in
`X:000200`, identically across images. For example, a sample of 4 gives
`ca6200 170100 000017 000001` and leaves the following word unchanged.
That probe stops at a second read of `Y:fffd17`, three program words after
the first read site. `--probe-fffd-upload-count=M` supplies a separate
one-shot value there (`2 ≤ M ≤ N`). Across all images, with `N=4`, values
`M=2` and `M=3` upload one generated word (`ca6200`); `M=4` uploads two
(`ca6200 170100`). The firmware shifts the second result right by one and
uses it as the count of words copied from `X:000200` to on-chip `Y:ffffc4`.
It writes `110000` to `Y:ffffc5` before the copy and `400008` to `Y:ffffc7`
after it. These writes are traced, not modeled. The two reads have
separate software uses; this does not show whether real hardware returns
the same value twice or what the uploaded table configures.

All three images then attempt `Y:fff800 = 02f699`, which the probe does
not accept:

| Image | Outer step (`N=4`) | Store PC |
| --- | --- | --- |
| Xenos OT | 3876 | `005ca0` |
| Award OT | 4661 | `005b63` |
| Award RT | 4977 | `00449a` |

### Y-space configuration and bulk clear

`--probe-fff8` records one ordered pass of 61 writes and one read in
`Y:fff8xx`. For that single read at `Y:fff828`, the diagnostic returns
`22a258`, the value just written there. The firmware writes `22a258`
back. This is an explicit latch assumption, not evidence about how a
physical register responds. Under these inputs all 62 accesses match
between the two OT images; Award RT differs only at `Y:fff81d`
(`d6bf00` instead of `aa9f00`).

The same pass exposes two streams sent to the unmodeled on-chip Y port:

| Command at `Y:fffffd` | Following writes at `Y:fffffc` |
| --- | --- |
| `102000` | 1200 identical words of `800300` on all three images |
| `1024b0` | Two identical words: `800c00` on OT, `5aaa00` on Award RT |

The first count equals the earlier `Y:fffa0b = 0004b0`. The trace
counts all writes, including writes inside `DO` loops, without assigning
meaning to the port or its commands.

Next, a single `DO` clears 1792 consecutive Y words, from `fff000`
through `fff6ff` inclusive. `--probe-fff0-clear` observes only that
ordered zero-write pass; it is not a RAM model. All images then write
`200000` to `Y:fff620`, inside the cleared range. The diagnostic stops
rather than accepting the overwrite:

| Image | Bulk clear step / store PC | Next write step / store PC |
| --- | --- | --- |
| Xenos OT | 4156 / `0081ea` | 4171 / `008200` |
| Award OT | 4941 / `00815d` | 4956 / `008173` |
| Award RT | 5261 / `0089d5` | 5276 / `0089eb` |

A step is an outer interpreter dispatch, not a hardware instruction count
or a timing measurement: a dispatch can run a full `DO` or `REP`. A bus
stop reports the actual accessing PC even inside those loops. On-chip
peripherals still have Nop behavior. Complete boot and line training have
not been established.

### Award cold-boot peripheral frontier

The opt-in `--probe-fff0-memory` treats the already-cleared Y window
(`fff000–fff6ff`) as provisional read/write storage. It is disabled until
the guest has performed the complete ordered zero pass. Both Award roles
write the same six nonzero words: `200000` at `fff620`, `fff660`,
`fff520`, and `fff5a0`; `200100` at `fff6a0` and `fff480`.
No readback was observed in this boot segment, so this is not proof that
the physical region is RAM.

With `--probe-x-control`, the next initialization writes in
`X:fff800–fff87f` are recorded separately from the Y address space. No
reads or completion flags are supplied. The guest then writes `000013`
to `Y:fff904`. A final diagnostic flag, `--probe-y-command`, lets that
one observed write through with no side effect. Both images set bit 1 in
`Y:ffffcf` after the write, then wait for bit 23 (`0x800000`) in
`Y:ffffce`. The wait is reproducible and is not skipped.

| Image | First X configuration write | Y command | Poll PC / dispatch |
| --- | --- | --- | --- |
| Award OT | 4999 / P:001593 | 5131 / P:003201 | P:003206 / 5135 |
| Award RT | 5319 / P:00154a | 5451 / P:00325e | P:003263 / 5455 |

The earlier count/status probes are still synthetic; these traces do not
show a model-only cold boot, an idle scheduler, or DSL training. The next
target is the command/start/status interface and the event that supplies
bit 23, not a patch that forces the branch. The full enabled sequence and
the stops with progressively fewer probes are checked by
`python3 -m unittest test_metanoia_boot`.

### Conditional ready-event probe

`--probe-y-ready` is an opt-in hypothesis about the command transport.
After the observed write of command 13 hex, a rising edge of bit 1 in
`Y:ffffcf` queues a single completion eight outer dispatches later.
No PC match is used to generate the event, and the original branch still
polls the status. The eight-dispatch delay is synthetic, not hardware
timing. A negative control substitutes BSET #0 for BSET #1; both
roles stay in the original wait and no completion is queued.

Once released, both guests issue 320 writes to the data port
`Y:ffffcc`, followed by value 2 to `Y:fff900` and then `Y:fff904`.
Those two writes are admitted in that order for tracing only. The
setup routine returns. Both roles next stop on a nonzero write
`Y:fffc02 = 008a0a`: Award OT at dispatch 5388/P:0018e7,
Award RT at 5708/P:00189e. The same address was zeroed earlier.
This does not identify the physical controller, validate the transferred
data in hardware, or establish that the scheduler can start.

### Post-transfer reconfiguration and the next wait

The first `Y:ffffcc` burst is identical in Award OT and RT, not a
blank fill: 108 of 320 words are nonzero. OT reads 80 consecutive
X-memory words starting at `X:003ed8`; RT starts at `X:003ed9`.
The guest repeats each successive pair four times before fetching the
next pair. The optional word trace verifies all 320 values in order.

`--probe-y-reconfigure` extends the trace only after that burst and
both follow-up writes. It accepts ten ordered writes beginning with
`Y:fffc02 = 008a0a` and ending at `Y:fffc01 = 12e12e`. The guest
composes four of the values from working memory; the other six are
literals. The probe does not supply reads, implement the hardware
behind these addresses, or alter on-chip state. A changed first
literal is rejected. A static scan of explicit references to
`Y:fffc02` in Award OT found only writes; that does not rule out
indirect accesses.

Both guests return from the configuration routine, write to
`Y:fffff3` and `Y:fffff7`, and directly call a routine that exits via
`RTI`. This is not evidence of an externally delivered interrupt.
The caller then loops on bit 23 of `Y:ffffee`: OT at `P:006373`
and RT at `P:006873`. The on-chip stub reads zero and the trace
returns status 10 after three visits to the loop. The register's
event source is not established; the next test should identify what
arms it before supplying a status bit. Neither guest reaches the
scheduler from reset.

### The receive-status wait and dispatcher entry

Both Award images explicitly wait for bit 23 of `Y:ffffee` after
setting bit 1 of `Y:ffffef`, setting bit 11 beside the existing bit 12
in `Y:fffff7`, and writing `040000` to `Y:fffff6`. Both images'
vector `P:000034` handlers write `800000` back to `Y:ffffee`
(OT at `P:0043e6`, RT at `P:00410b`); neighboring handlers write the
bit 21 and bit 22 masks. That is consistent with a receive-side
status/acknowledgement register, not a firmware routine setting the
ready bit. The vector numbering also matches the serial-interface
receive-exception slot in the [DSP56364 user manual](https://www.nxp.com/docs/en/user-guide/DSP56364UM.pdf#page=162).
This is corroboration for the interpretation, not proof of the exact
Metanoia peripheral or what physical event sets bit 23.

The opt-in `--probe-y-rx-event` models one pending receive-side event
only after the ten reconfiguration writes, both control enables and
the service write. It latches the two control registers, returns
bit 23 after 48 outer dispatches, and treats a subsequent write of
that bit to the status address as an acknowledgement. It does not
inject an interrupt, a sample, or a new program counter. The delay
and acknowledgement behavior are hypotheses, not measured hardware
timing. Changing the service word or disabling either guest enable
leaves both roles at the original wait.

With that probe, the original firmware enters its dispatcher at
`P:00623a` (OT, dispatch 5694) and `P:006736` (RT, dispatch 6033);
both set bit 18 of `X:006c66` and continue around the dispatch loop
for the rest of a 50,000-dispatch trace. This demonstrates reset to
dispatcher **with synthetic peripherals**, not reset to line training
or SHOWTIME. The next experiment is to connect the booted dispatcher
to modelled line/sample events and observe which native callbacks it
actually schedules, without restoring the later SHOWTIME fixture.

### First line interrupts from the cold-boot dispatcher

From the dispatcher reached above, `--probe-first-symbol` queues the
same two vectors used by the later replay (hex 36 and 18). This is a
single diagnostic pair, not a periodic symbol clock. Both accept level
2 with the guest's boot-time mask (0), without forcing interrupt
priorities, the status register, callbacks, or the program counter.
Vector 36 immediately exposes a missing readback at `Y:fffa0a`.
`--probe-symbol-latches` returns the guest's earlier write (OT 0,
RT 1) and stores the handler's four configuration writes. It supplies
no reads of never-written words. With it, both handlers return to the
dispatcher with the original stack; vector 18 does no DMA work
because `Y:003ee9` has no pending completion.

`--probe-rx-mailbox` posts one synthetic channel-zero completion, as
the later replay does, but supplies no samples. Both guests now
enter the receive work and stop on unmapped `X:fff863` (OT
`P:001092`; RT `P:001049`). In the OT code the next routine reads two
words starting there and four starting at `X:fff84c`, subtracts
saved readings, masks each difference to six bits, and accumulates it.
These look like wrapping counters. What they count and when the board updates them are not established.
Without an explicit counter fixture, the probe still stops at the
first read. Neither this run nor the interrupt-only control
demonstrates line acquisition.

### Counter snapshots and the inactive receive callbacks

The opt-in `--probe-rx-counters=low|high` supplies only the observed
two-plus-four reads in order after the posted DMA completion. Low
supplies six test inputs; high adds 64 to each. The guest
produces the same totals (64 and 9) on both samples and both roles,
confirming the six-bit differencing behavior without assuming that the
values are physical counters or modelling their ticking rules. The
next untouched read is `Y:fffc30` (OT `P:00133f`; RT `P:0012f6`).
The OT code reads that register and `Y:fffc31`, saves the last
readings, and accumulates differences in a separate pair of totals.

A further isolated probe, `--probe-rx-line-counters`, provides the
two nonzero sample readings once. Both guests now consume the DMA
completion and return to the dispatcher with their stack restored.
The eight OT and nine RT indirect receive calls reach bare `RTS`
stubs (OT `P:0003c3`; RT `P:0003c5`), then the dispatcher calls
its normal service routine. Thus the next blocker is not another
immediate register read: the cold-boot training callbacks have not
been installed. Trace the guest's activation path and its inputs before
trying to feed real symbols. This diagnostic only supplies counter
samples and IRQs; it does not start training or pass line samples.

### Activation after sustained line ticks

The return-only hooks on the first completion are normal. The guest
decrements its own `X:20` countdown on each receive completion and
advances its table when the count reaches zero. With
`--probe-activation-clock`, the trace queues up to 1,300 TX/RX pairs
at the native dispatcher, waits for stack restoration between
interrupts, and reuses the fixed counter fixtures on each RX. As in
the post-PMD clock, the synthetic line drains the previous TX latch
before the next TX. Ticks count completed event pairs; this is not a
wall-clock model and does not deliver a sampled signal.

| Award role | First non-idle callbacks | Calibration hands off to start gate | Wait gate |
|---|---:|---:|---|
| OT | 250 | 1175 | `P:00315a`, bit 1 of `X:003c1c` |
| RT | 251 | 1176 | `P:0031b7`, bit 1 of `X:003c19` |

Both images install the first non-idle callbacks themselves and run
through the calibration control flow. The control flow can finish
with the synthetic inputs; the result is not validated calibration.
Both then reach and repeatedly take the branch on the unset start
flag. No PCs, callback pointers, or activation flags are forced.
A static OT lead is the command dispatcher at `P:0031ae`: table index
3 at `P:003111` selects `P:00314d`, which sets that bit. The receive
path can also set the bit when its own input conditions are satisfied.
The next task is to validate which external transaction or receive
indication the board uses to request start from this state. The trace
has not reached G.hs, training, or SHOWTIME from reset.

### DrayTek comparison from reset

The [Vigor2750 v1.5.4.2 update](https://fw.draytek.com.tw/Vigor2750/Firmware/v1.5.4.2/)
contains a distinct Metanoia package (header tag `1412f0`, not a verified
MT5311 image). Extract `firmware_package.b` from the update's SquashFS and
place it at `specs/pdfs/dsl-cpe/local/draytek-metanoia/firmware_package.b`
for the optional comparison. The decoder verifies the package SHA-256.

Both roles use the same time and register sequence as the Planet Award
probe up to the start gate. The branch PCs are seven words earlier in
the DrayTek image:

| Role | Dispatcher (DSP step) | Start gate (modeled tick) |
|---|---|---|
| OT | `P:0061dd` (5694) | `P:003153`, bit 1 of `X:003c1c` (1176) |
| RT | `P:00672f` (6033) | `P:0031b0`, bit 1 of `X:003c19` (1177) |

The fixtures supply the same synthetic peripheral responses, interrupt
clock and DMA completion as for Award. Neither build received a real
line signal or performed G.hs; the shared result is a repeatable wait
for activation, not validated electrical calibration or Showtime.

#### What the DrayTek host sends

Offline ARM execution of the Vigor2750 host binaries distinguishes boot
from connect. The original `vdslcli` helper at `0x2666c` sends
`ioctl(0x7602, [0, role])` for zero-based chip 0; the native kernel
dispatch selects `init_chip`, which resets and uploads the selected
firmware slot. The connect helper at `0x26aac` sends
`ioctl(0x7605, [0])`. The driver's native ioctl path selects
`connect_port`, reads logical modem register `2.1.8` until it is idle,
then requests a write of `3` to `2.1.7`. As a control, disconnect
(`0x7606`) requests `4` instead. An injected read error returns unchanged
and prevents the write.

The idle reply in this replay is synthetic. The write is verified at
the driver's logical-register boundary, not at the DSP: the full
driver returned its missing-binary-driver-data status (111) rather than
emitting a bus frame. The same package contains the `ATEM` driver
table at `0xd6e0`, but runtime MIB base addresses are fetched from the
DSP and are not yet reproduced. So the host's connect command is
identified; whether injecting its actual bus transaction opens the
cold DSP start gate is not yet proved. No flag or DSP PC was forced.

### Reproduce from the checkout on macOS

Use a fresh temporary clone. The emulator requires its pinned asmjit
dependency even in interpreter mode. Supply the extracted .b package
as PACKAGE. For Award use the extraction in step 1 above and repeat
with role rt. Xenos has only ot.

```sh
work=$(mktemp -d)
git clone https://github.com/dsp56300/dsp56300.git "$work/core"
git -C "$work/core" checkout f0c3a00c85615a59af8d0b32f1927616b22f9dbd
git -C "$work/core" submodule update --init
git -C "$work/core" apply "$PWD/tools/metanoia/interpreter-external-bus.patch"
printf '\nadd_subdirectory("%s/tools/metanoia" metanoia)\n' "$PWD" >> "$work/core/CMakeLists.txt"
cmake -S "$work/core" -B "$work/build" -DCMAKE_BUILD_TYPE=Release \
  -DDSP56K_FORCE_INTERPRETER=ON -DCMAKE_POLICY_VERSION_MINIMUM=3.5
cmake --build "$work/build" --target metaTrace -j4
PACKAGE=specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
python3 tools/metanoia/decode.py "$PACKAGE" ot > "$work/image.map"
"$work/build/metanoia/metaTrace" < "$work/image.map"
"$work/build/metanoia/metaTrace" --boot 600 < "$work/image.map"
"$work/build/metanoia/metaTrace" --boot 600 --probe-y-zero < "$work/image.map"
"$work/build/metanoia/metaTrace" --boot 6000 --probe-y-zero=both < "$work/image.map"
# Xenos only: probe the twelve handshakes, then record the shared transfer.
"$work/build/metanoia/metaTrace" --boot 6000 --probe-y-zero=both \
  --probe-xenos-ready-table --probe-transfer < "$work/image.map"
# Extend that trace with independent synthetic counts. Omit the Xenos probe for Award.
"$work/build/metanoia/metaTrace" --boot 6000 --probe-y-zero=both \
  --probe-xenos-ready-table --probe-transfer --probe-packed --probe-fffd \
  --probe-fffd-count=4 --probe-fffd-upload-count=3 --probe-fff8 --probe-fff0-clear \
  < "$work/image.map"
# Award only: re-decode the Award package for ot and rt, then run for each role.
"$work/build/metanoia/metaTrace" --boot 6000 --probe-y-zero=both \
  --probe-transfer --probe-packed --probe-fffd --probe-fffd-count=4 \
  --probe-fffd-upload-count=4 --probe-fff8 --probe-fff0-clear --probe-fff0-memory \
  --probe-x-control --probe-y-command --probe-y-ready --probe-y-reconfigure \
  --probe-y-rx-event \
  < "$work/image.map"
# For first-symbol diagnostics use a budget of at least 7000. Append:
#   --probe-first-symbol
#   --probe-first-symbol --probe-symbol-latches
#   --probe-first-symbol --probe-symbol-latches --probe-rx-mailbox
# Then optionally append --probe-rx-counters=low (or high),
# and --probe-rx-line-counters to trace the complete first RX handler.
# With all of those options, add --probe-activation-clock and use a
# 1000000-dispatch budget to reach the post-calibration start gate.
```

An `unsupported external` stop intentionally returns exit status 6 and
reports the guest PC, address space, address and write value. The Xenos
poll diagnostic returns status 8; an unexpected X read after an injected
pulse returns status 9. The Award receive-status wait returns 10, and
exhausting the Award probe budget returns 5 even after dispatcher entry.
To run the
regressions, copy the rebuilt `metaTrace` to
`specs/pdfs/dsl-co/metanoia-local/metaTrace` and run
`python3 -m unittest test_metanoia_boot`.

## Connecting the DSP to the VDSL2 bench

Run from the repository root on the development Mac. The local executable
and extracted firmware live under ignored specs/pdfs. The second invocation
substitutes the Xenos central-office routine.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.link "$bench/metaFcs" "$bench/award.b"
python3 -m tools.metanoia.link "$bench/metaFcs" "$bench/award.b" \
  --xenos specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

Use the CMake setup above and build target `metaFcs`. Pass
`$work/build/metanoia/metaFcs` and the extracted Award package as the
first two arguments, or copy the executable to the local bench path.
Rebuild older `metaFcs` binaries: the Python link bench requires `--stream`.
No vendor code or emulator binary is tracked.

The bridge uses the actual firmware's reflected FCS update for every byte
that enters the PTM transmitter and every payload the receiver checks.
The host initializes A1 to FFFF, puts each octet in X0, executes the
original JSR through RTS, and complements the final 16 bits. One
interpreter process stays open per endpoint, with the CPU reset and
checksum state initialized for each packet. The wrapper verifies the
return PC on each call. It has no Python fallback. Run
`python3 -m unittest test_metanoia_fcs` to check repeated packets against
the reference CRC using the local runner and firmware.

| Package | JSR site | Entry | Role |
| --- | --- | --- | --- |
| Xenos | 006bc6 | 002ef7 | OT |
| Award | 006ab5 | 002ed4 | OT |
| Award | 006f8b | 002f37 | RT |

The routine XORs the octet into A, applies eight rotate-right and
conditional XOR pairs with polynomial 8408, then masks to 16 bits.
The nearby 7D/7E escaping code suggests HDLC. The bench repurposes this
routine for PTM because the CRC matches. Its native use in PTM is unknown.

The test checks 123456789 against 906E, all 256 octet values against the
bench, and rejection of a single flipped payload bit. Each pairing sent
64, 257 and 1518 octets downstream and upstream on a simulated 500 m
26 AWG loop using profile 17a. All 12 packets matched byte for byte with
zero bit errors and zero unexpected CRC errors.

The host still supplies packets, PTM framing, PMS-TC, training and DMT.
The two DSP routines run independently of reset. This experiment does
not establish firmware-originated signalling or modem interoperability.

## Firmware-originated G.hs CLR and CL over PCM

The local Mac demo uses the same extracted packages. For a new build
use the metaHandshake CMake target and substitute its executable path.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.handshake "$bench/metaHandshake" "$bench/award.b"
python3 -m tools.metanoia.handshake "$bench/metaHandshake" "$bench/award.b" \
  --xenos specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

Each replay runs the capability initialization calls before transition lookup. The harness sets state Y:1eaf to zero,
initializes the firmware log pointers and supplies event Y:1eac. Event
43 hex was selected from the Award RT transition table at Y:21a7.
The bench waits for a valid PCM reception before passing the received wire octets
to the central DSP, which derives CLR type 03 itself. The DSP chooses the next state, message
type, revision and contents and writes the escaped frame with FCS at
Y:3601, with length at Y:3600.

| Image | Entry PC | Logged transition | Steps | Queued bytes |
| --- | --- | --- | ---: | ---: |
| Award RT | 008d11 | 043203 | 2600 | 53 |
| Award OT | 00848a | 003202 | 2947 | 50 |
| Xenos OT | 00850a | 003202 | 2953 | 50 |

Step counts cover dispatch and message construction only.
The wrapper adds flag octets only. Open ADSL supplies carrier startup,
DBPSK modulation, delayed noisy PCM and deframing. With delay 8534 and
noise 0.075 both pairings recovered the 51- and 48-byte segments exactly with
valid FCS in 2022 ms of simulated time. The receiver regression injects a
damaged request before a valid one to check the callback sees only the latter.

## Python and DSP interoperability

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.interop "$bench/metaHandshake" "$bench/award.b" \
  --xenos specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

The Python PCM receiver preserves the escaped octets and FCS from the
successful bit lane, normalizing only the number of idle flags. After
a valid reception, the harness feeds those octets into Y:1e5f one at
a time. The DSP removes escapes, verifies FCS, parses the message and
runs its own transition table. The receive harness initializes the
buffer pointer Y:1ea3 to 1908 and sets flag bit 7. It calls the byte
handler and parser directly, without emulating timing interrupts.

| Firmware | Byte handler | Parser entry | Python peer | Result |
| --- | --- | --- | --- | --- |
| Award RT | 008a26 | 008ce7 | Central | CLR, CL, ACK in 1676 ms |
| Award OT | 0081ae | 008460 | Remote | CLR, CL in 1280 ms |
| Xenos OT | 00823b | 0084e0 | Remote | CLR, CL in 1280 ms |

For the remote DSP receive test a fresh interpreter replays the initial
CLR transition via P:008ce5 to reach state 2 before taking the Python CL.
It logs 202010 and emits 10 03 4d a8. Python accepts the two-octet
revision 3 ACK and advances to wait_ms. Each negative control flips
one bit after PCM recovery and sends the damaged wire directly to a
separate DSP instance. All three rejected it before dispatch.

G.994.1 (06/99) Table 8 and §9.5 identify the 40 hex bit in C0 as the
non-standard information indicator. The Python decoder validates the
two length-prefixed blocks (7 and 10 bytes), leaving vendor data opaque.
This G.dmt-only Python peer finds no common G.992.1 mode. Its empty
selection remains local. The following test instead handles G.993.2.

## VDSL2 mode selection

Run either central image against the Python remote. The local binary
must be rebuilt from the updated metaHandshake target if it predates
the PROFILES trace. The two package files remain outside Git.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.vdsl2 "$bench/metaHandshake" "$bench/award.b"
python3 -m tools.metanoia.vdsl2 "$bench/metaHandshake" \
  specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

### Why the original offer was empty

The previous dispatch-only harness omitted the call that builds SPar(1)
from the handler table. P:008450 on Award OT calls 008d26. Award RT
calls 009532 from 008cd3 and Xenos calls 008d91 from 0084d0. All three
build the same mask. The wire value 00 00 00 00 a0 is G.993.2, bit 6 of
octet 5. The profile field 3f 43 advertises 8a, 8b, 8c, 8d, 12a, 12b,
17a and 30a. The 1999 G.hs edition predates this coding.

References include [G.994.1 (02/2021)](https://www.itu.int/rec/T-REC-G.994.1-202102-I/en)
sections 9.2, 10.1, 10.3 and Tables 11.0.4, 11.68 through 11.68.8.2,
and [G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en)
section 12.3.2 and Tables 12-7 through 12-15. The downloaded G.994.1
edition is cached in the ignored specs/pdfs directory.

### Inferred board configuration

The central images have empty X RAM band arrays at this entry point.
Their default CL sets band flags but omits the band limits. The bench
supplies the following RAM inputs before execution. They are inferred
from the firmware handlers and do not establish a retail board preset.
Addresses are hexadecimal for Award OT. Add nine for Xenos.

| X address | Input | Purpose |
| --- | --- | --- |
| 7b44 | 3b | Annex B selector used by the MS builder |
| 7ba0 | 40 | Disable US0 for 17a |
| 7da5 | 231 | Advertise Annex B US0 parameters |
| 7da9, 7db1 | Four end/start pairs each, zero padded | US and DS limits from phy.g993_2 |
| 7dc7 | 1 | Mask A without the 17a US0 support bit |

No program words, profile masks or transmitted bytes are patched.
The bench checks only 17a. The band arrays describe this plan even
though the firmware advertises other profiles.

### Transaction C followed by A

Python sends a 17a-only CLR. The native CL has 76 octets. Python
requests the second part with ACK(2) after the first 64, validates the
12 remaining octets and both FCS values, then checks the entire offer.
The IDFT size is 8192. Upstream uses 870–1205 and 1972–2782. Downstream
uses 33–869, 1206–1971 and 2783–4095. US0 is disabled. Both use the
mandatory cyclic extension of 640 samples.

Python sends ACK(1) followed by MS. Both DSPs return ACK(1) 10 03 at
2986 ms with simulated noise 0.075. For each new input a new interpreter
replays the accumulated received frames in order with continuous guest
state within the replay. Python supplies the interrupt boundaries and
PCM. Each DSP handles octets, FCS, parsing, segmentation and dispatch.

ACK alone is insufficient. Both DSPs also ACKed an empty selection and
an unadvertised 35b bit in negative controls. The harness additionally
checks the local and peer profile words (Award X:7da7/7da8, Xenos
X:7db0/7db1). They change from 033f/0100 after CLR to 0100/0100
after MS. These are guest RAM observations, not proof of physical sync.

In a separate byte-level transaction B probe, Python sent MR 01 01
after ACK(1) instead of MS. Both DSPs selected the offered profile for
17a, 12a and 8a individually. The generated MS also retained NPar(1)
84, which requests silence under G.994.1 Table 10. That path is a
diagnostic only. The PCM demo uses Python's MS with NPar(1) 80.

The optional `--bench` passes the checked profile to vdsl2_init.initialize
with two Python VTUs on a 500 m loop. This starts a new simulation after
ACK. It does not continue the DSP into training or simulate the G.hs
cleardown. The transmit overlap beta is zero in these rectangular
waveforms (G.993.2 Table 12-21 field 13). The receive DFT offset of
320 samples is independent of that one-byte field.

A separate run with the same 17a profile, 998ADE17 and US0 disabled
reached O-SHOWTIME and R-SHOWTIME and recovered one 64-byte packet
byte-exact in each direction. The simulation uses the existing
vdsl2_init model, which omits the dedicated training phase and lineprobe.
The DSP did not process those channel discovery or SHOWTIME samples.

Run the short native controls with
`python3 -m unittest test_metanoia_vdsl2`. They require both local images
and the runner, and otherwise skip. The decoder tests
`python3 -m unittest test_ghs_vdsl2` require no external binaries.

## Two native endpoints through SHOWTIME and continuous symbol timing

Build metaHandshake with Verilator as described in the Ethernet PTM section. Use Award for
the remote in both runs because the Xenos package lacks an RT image.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b"
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b" \
  --central specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

Both commands run 4,000 SHOWTIME symbols by default. Append
`--symbols 40000` for ten simulated seconds or `--symbols 0` to run
until Ctrl-C. The clock advances in simulated time, independent of
wall-clock speed. A finite run needs at least 32 symbols for the packet
check.

The DSPs generate CLR, segmented CL, ACK2, ACK1, MS, ACK1 and GALF.
The G.hs PCM model sees GALF at 3769 ms in both runs. The RT selects
C:A via Y:2158 and advertises only 17a via X:7da8. X:7da0 is zero
so P:9193 emits NPar(1) 80 in MS. The host checks the recovered MS
and both profile words on the central side. RX flag bit 7 is initialized
only on the first frame to retain segment state across CL.

The host drains the last transmission, enters the completion routine
and schedules a discovery job. Y:16 identifies the firmware task and
X:29 identifies its outgoing SOC callback. The runner reads each octet
from X:1 and enters the opposite DSP's HDLC receiver with the recovered
octet in A0. The DSP checks the FCS before its message parser runs.

| Image | TX task | SOC RX init | Message parser |
| --- | --- | --- | --- |
| Award OT | 468e | 8025 | 4f15 |
| Xenos OT | 488d | 80ce | 50c7 |
| Award RT | 4cd3 | 8550 | 51ff |

Both central images produce a 72-byte O-SIGNATURE including framing.
The remote reads three downstream bands, two upstream bands and a
640-sample prefix, then emits a 30-byte R-MSG 1. The central parser
reports electrical length 129 in tenths, upstream ceiling code 490,
two PSD breakpoints, one pilot on tone 33 and prefix 640. The tests
also bypass the Python monitor to inject a single-bit error into each
frame and require the DSP receiver to reject it.

This is deterministic replay. Each invocation runs one DSP from setup
through its accumulated receive history. Python supplies the carrier
startup, interrupt scheduling, inferred board RAM, masks and measurements.
The SOC path uses reset scrambler rotations, one octet per DMT symbol,
a 500 m 26 AWG loop, -140 dBm/Hz noise, known timing and loop gain.
The sample streams start afresh for discovery and continue through the
UPDATE messages. The harness skips acquisition and synchronization
sequences. It checks octet equality and independently verifies the first
exchange with ArSoc and the UPDATE frames with Soc.

### Discovery 2

For each direction the host estimates per-tone SNR from the squared
error between the equalized samples and recovered 4-QAM points in the
first exchange. It supplies the lowest and highest usable tones to the
receiving DSP. Award OT uses X:3b23–3b24, Xenos OT uses X:3b30–3b31,
and Award RT uses X:3289 and X:3b23. The mask value 0x1000 follows
the literal in Award OT P:47b1. Its meaning in this firmware is inferred.

| Image | UPDATE builder | Segment setup | RQ framer | Unpack | UPDATE parser |
| --- | --- | --- | --- | --- | --- |
| Award OT | 4793 | b433 | b60e | b47e | 5110 |
| Xenos OT | 4986 | b515 | b6ee | b560 | 5336 |
| Award RT | 4d54 | ba4d | bc1e | ba98 | 55fd |

The host initializes the first RQ transaction and schedules these jobs.
Each DSP builds its message in packed Y memory starting at 0100,
computes the segment count, frames the data and emits the octets through
its SOC callback. The peer checks FCS, unpacks into X:0100 and parses
the message. The runner checks the consumed length, both tone limits,
mask, blackout count and the returned electrical length in guest RAM.
The 500 m run produced 20 framed bytes downstream and 16 upstream.
The corruption test covers all four frames in each image pairing.

Calling native.discover(o, r) stops after R-UPDATE. The CLI continues
with showtime=True. Both use unsegmented RQ frames without retries.

### Training and channel analysis

The CLI limits MEDLEY to the first 128 usable contiguous tones in each
direction (33–160 down and 870–997 up on this loop). This keeps the PMD
tables within a single RQ segment. It retains the 17a transform size
and prefix. The host uses discovery errors for a per-tone SNR estimate,
a 9 dB margin, uncoded loading and interleaver depth 1. It supplies
measurement and framing results in receiver RAM, including the local
path at X:3461. The remote reserves the downstream pilot.

The two images execute their own message builders for O-PRM, R-PRM,
O-ACK, R-TA-UPDATE, O-TA-UPDATE, R-ACK, O-MSG 1, R-MSG 2, O-TPS,
R-TPS-ACK, O-PMS, R-PMS, O-PMD and R-PMD. The host schedules jobs and
resets RQ indices at phase boundaries. Every frame crosses the Python
sample model. Firmware checks FCS. The harness dispatches payload
parsers and checks single-byte acknowledgements against the decoded
header and length. The central PMS parser leaves one trailing erasure
octet unread. The host verifies the peer path, bit/gain words and
tone ordering in the receiving image before accepting the run.

### Evidence for SHOWTIME

The DSP writes the RX cursor X:2a and timer X:20. After the individually
scheduled exchanges the runner clears the old TX countdown X:1f and
enters the training table initializer at P:3b66 (Award OT), P:3b7f
(Xenos OT) or P:3f58 (Award RT). It runs the guest dispatcher up to
its indirect jump for each previously replayed slot, skipping those
handlers. At the PMD expectation job it follows the jump. The guest
then selects the RQ handler and parser through its own table.

After the HDLC check the runner enters the valid-frame branch of RQ.
It services the posted tasks in X:2d and clocks the completion callbacks
in X:21. For the hardware setup job (X:1d bit 8) it runs only the guest
task retirement routine. RT also clocks its 1024-symbol accumulation
and schedules R-PMD. The final segment check at P:bc2a releases the
RT receive timer. The RX cursor values below are observations.

The central TX jobs generate
the 5/5/5 SYNCHRO 6 pattern. Python carries those decisions over DMT
and supplies the recovered hard decisions at the output of the DSP
slicer. The RT detector arms the response sequence. The DSPs set the
completion bit, advance their own timers and install the data handlers.
The runner clocks the installed handlers once. It checks both directions
in X:6c6c, mode bits in X:6c35 and X:14, Y:1e2c = 6, X:20 = fd and
both callback addresses. All addresses in this table are hexadecimal.

| Image | X:2a before SYNCHRO 6 | X:21 | X:22 |
| --- | --- | --- | --- |
| Award OT | 4632 | 5658 | 73ce |
| Xenos OT | 4835 | 5838 | 748b |
| Award RT | 4c77 | 5dc7 | 78ef |

Run `python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_firmware_showtime`
for the two image pairs and negative controls. A damaged PMD fails
the guest FCS check. Replacing the synchronization decisions with
zeros prevents the receive transition. Replacing the timer store at
P:5625 (Award OT), P:5805 (Xenos OT) or P:bc33 (Award RT) with NOPs
in the test image stalls the corresponding DSP before SYNCHRO 6.

### Continuous SHOWTIME clock

Each endpoint keeps the interpreter, registers and RAM from its final
training replay. The runner executes the firmware's stack and callback
initializers for services skipped during startup. It selects channel
zero, fills unused board callback slots with the image's RTS routine
and parks the CPU at the existing self-loop at P:00000a. Only idle
spins are skipped between events.

Python sends a shared deadline every 250 microseconds and waits for
both DSPs before advancing. At each deadline the runner clears the TX
latch flag in Y:18, injects vector 36, then posts channel zero in Y:3ee9
and injects vector 18 (hexadecimal). The emulator executes the guest
vector, register save, scheduler and interrupt return. Both dispatchers
must run exactly once per symbol. Each interrupt must restore the stack
and return to idle. The runner checks the RX pending mask and SHOWTIME
flags every symbol. A 100,000-step interpreter watchdog bounds each interrupt.

Both pairs completed 40,000 symbols with 40,000 TX and 40,000 RX
interrupts per DSP. Both ends finished with TX/RX countdowns of 91/88
(decimal). The native test checks timer transitions across two
257-symbol superframes. It also skips a deadline and disables TX and RX
vectors individually in separate test images to verify fail-stop behavior.

Interrupt timing starts at SHOWTIME. Earlier exchanges still use scheduled
replay. The clock models symbol boundaries and serializes interrupt service
without modelling CPU frequency, nested priorities or hardware latency.
Unmodelled line registers read as zero and discard writes.

### Award firmware Type 1 bit swap over the simulated line

Run `python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_award_firmware_stages_type1_bit_swap`
with the local RTL-enabled runner and firmware images. The opt-in `OLR`
clock mode executes the guest's idle EOC priority initializer, services
DMA1 completions, and runs the guest's posted management task. The runner
provides tone-index metadata from the simulated training profile and models
the ESAI coefficient service used by the task. The host supplies the Type 1
request but does not write the requested changes to the firmware's table.

The Award RT ignores a corrupted HDLC frame, accepts the valid request,
and stages a one-bit move from upstream tone 870 to 871 in its working
bits-and-gains RAM. The test reads that RAM and checks that no other entry
changed.

`python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_award_firmware_bit_swap_over_sample_line`
runs the whole upstream exchange over the sample line with both guests
doing their own part. The OT allocates the upstream loading during training
(`guest_loading=True`, see "Award OT upstream bit allocation"), which also
builds its Sync detector tables. The fixture supplies two candidate rows at
the guest planner's hand-off: one bit moves from tone 886 (15 bits) to tone
870 (11 bits). The OT guest serializes the Type 1 request and generates the
HDLC frame and FCS. The bench checks those bytes, forwards them through the
downstream PMS-TC/DMT sample path, and sees the RT guest's EOC receiver hold
the request before it acts.

- The runner observes the RT firmware's PHY transmit command, tone table
  uploads and bank-select register. The upstream sample model sends Sync at
  the RT's slot with the polarity of its latest command, and takes its bit
  counts from the selected firmware bank. The RT commands the flipped frame
  at 1009 and writes its bank select at 1019. The Syncflag goes out at 1025
  and the transmit map changes at 1035, data symbol count 9 (counting from
  zero).
- The bench does not correlate the received Sync symbols. It writes each
  received Sync symbol's FFT output into the OT's line memory, and the OT's
  own detector (P:3675) reads it. At tick 1027 all five detector tones flip
  to the all-zeros pattern: the OT sets X:14 bits 15 and 19 (Syncflag),
  flips bit 18 (the expected polarity) and loads the receive switch
  countdown X:3a59, which reads 9. X:4095 (unexpected flips) stays zero.
- The receive map follows the OT's own switch (`native.GuestRxBank`). When
  the countdown expires, P:3836 toggles the receive bank selects, Y:a bits 6
  and 7, at tick 1036. The receive model then demaps with the OT's receive
  bit table X:183c, read at the toggle. The OT rewrote that table at tick
  1031, five ticks earlier, with tone 870 at 12 bits and tone 886 at 14.
  The test requires the toggle to apply from line symbol 1035, the RT's
  transmit switch, and the OT's table to equal the RT's transmitted one.
- Three 1,518-byte Ethernet frames cross the 60-deep interleaver intact:
  queued at startup, just before the switch, and after the switch. A probe
  whose receive model kept the old map stopped at tick 1042 with
  uncorrectable Reed-Solomon codewords, so the traffic depends on the OT's
  switch.

Bench assumptions in this test:

- The bench supplies the FFT output and the FEQ coefficients the detector
  reads. FFT output is written only for Sync symbols, at the receive level
  `RECEIVE_RMS`. The FEQ is the line model's ideal phase correction (see
  "Sync slots, Y:a and the Sync detector" below). The power meter for the
  loss-of-signal monitor is also modelled.
- The runner sets the quadrant scrambler flag X:10 bit 2, commits the
  detector tables as the skipped SHOWTIME entry would, and writes the
  identity tone map into both line-map banks.
- A bank select written during tick N + 1 applies from line symbol N. The
  receive model therefore decodes each data symbol one tick after it is
  sent. This is the same two-tick detector pipeline (latch, then detect)
  described in "Award OT following an upstream bit swap".
- The demapper's bit table is the guest's X:183c. The hardware register or
  line memory that holds the active receive bit loading has not been
  identified. Between ticks 1000 and 1059 the OT writes nothing to the
  line-map banks (0x120000 to 0x1217ff) or to the first 256 words of either
  FEQ bank.
- The OT does not choose the candidate tones. Its planner hand-off is the
  `OLR PLAN` fixture.
- The transmitter's switch point uses the line engine's record of the
  flipped Sync it sent, not a receive-side detection.

Modulation and demodulation are still modelled; this is not a
physical-hardware test. The opt-in DMA clock also runs an RT training
callback left pending by the replay, so the first flipped Sync command is
at harness tick 1009 and the switch at tick 1035. Those are fixture
coordinates, not a claim about live training or absolute line phase.

### Award OT Sync detector: inputs in the default replay

`python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_award_ot_sync_detector_inputs`
records why the OT firmware cannot detect Syncflag in the default replay,
which uses host loading. With guest loading the inputs exist (see the
sections that follow). The
runner now keeps the line memory behind Y:ffffcd (address, auto-increment)
and Y:ffffcc (data) instead of discarding writes. `PEEK X|Y|P addr n` and
`LINE addr n` read guest RAM and that memory without side effects.

What the Award OT image does, from static reading (addresses hexadecimal):

- The RX tail at P:386b copies Y:a bit 1 into X:17 bit 4. Y:a is never
  written by the image, so it is taken to be a line-engine status word.
  Bit 1 marks the Sync symbol: the data-path jobs at P:3457, 3509, 3548,
  3590 and 35cb return early when it is set. The next RX interrupt calls
  the detector at P:3675 (from P:381d).
- For each of X:4060 tones the detector reads two words at
  `0x100000 + 2*X:4068[i]` and two at `0x101700` or `0x106a00` (Y:a bit 7)
  `+ 2*X:408b[i]` (taken to be FFT output and FEQ coefficient). It keeps the
  quadrant of their complex product and counts matches against two
  patterns at X:4062/4063. The better count goes to X:407a/407b. At or above
  threshold X:4061 it sets X:14 bit 10; a polarity change toggles X:14 bit 12
  and, if an OLR request is pending (X:31 bit 2 and Y:22 bit 2), sets bit 13.
  Otherwise it counts an unexpected flip in X:4095.
- On bit 13 it loads the switch countdown X:3a59 from X:3a58 (10 once the
  fixture request is sent). When the countdown expires, P:3836 toggles X:a
  and Y:a bits 6 and 7, the receive bank selects.
- P:7891 builds the staged tables X:406d onwards: the strongest tones from
  the receive bit table (Y:d00 when X:1b is 15, else X:183c), up to
  min(X:351c, 5) of them, and the polarity patterns X:4071 to X:4074.
  P:7964 maps the tones through line memory at 0x120000 or 0x120c00
  (Y:a bit 8) using the RX job at P:349c, and P:7993 commits.

In the default replay none of these inputs exist. The OT never ran its
receive allocator (P:25fd, which calls P:2859). The host supplied X:183c
instead, and X:7f50 and X:351c stay zero. Line memory holds only the
guest's 0x1081xx register writes from training. The tone map, FEQ and FFT
regions are empty. The test above pins that default.

### Award OT upstream bit allocation

`python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_award_ot_allocates_upstream_bits`
runs the OT's own receive allocator during training (`discover(...,
guest_loading=True)`). The division of work:

- The OT chooses the PMS-TC framing itself. The runner sets X:10 bit 2
  (the quadrant scrambler flag, see below) before allocation. P:25fd then
  takes the branch P:23da, which runs the framing search P:2285 over the
  negotiated limits in the record at X:3461: once with the rate cap at
  X:3461+49 raised to 61A80, and once with it restored. The allocator's
  target rate is X:3520 = X:3490 + X:34e7, and X:3490 is the framing L
  field (X:3461+2f). The runner reports the chosen record as `FRAMING`.
  `guest_loading` builds the PMS-TC path from it and checks that the table
  carries exactly L bits.
- The bench emulates the channel estimator's result. It writes the upstream
  receive band plan at X:7f42 (count X:7f4c, totals X:7f50/7f51) and one
  SNR word per tone at Y:100. It no longer writes X:183c or the tone order.
- The runner services the allocation task before the OT builds O-PMS. In
  the firmware the MEDLEY job at P:53ca posts P:25fd once X:10 bit 4 marks
  the measurement complete; the replay skips that job. The runner calls P:25fd
  from a scratch JSR and reports the table, the loaded-tone count X:428b
  and the order X:283d as `LOADED`.
- P:26e9 binary-searches the margin X:3512 between F60A00 and 13EC00. Each
  pass reruns P:2859 until the achieved rate X:3524 matches the target.

With the 500 m fixture the firmware picks B0 = 110, B1 = 0, T = 3, G = 1,
F = 10, M = 1, R = 16, I = N = 127 and D = 60, so L = 1,904 bits. The
bench's own policy chose L = 1,724 with D = 1. R comes from the
negotiation: the record gives the same framing whether or not the host
writes anything there. The estimate is about 76 dB on every tone, so the
guest loads exactly L bits with 124 tones at the 15-bit maximum and 4 at
11 (tones 870–873). Its gains are not unity (0x17b to 0x29d, 0x200 being
unity), and its tone order interleaves the band with a stride of 12 (870,
882, 894 and so on). The OT's O-PMS and O-PMD carry this framing and
table. The RT parses them, its transmit map matches X:183c, and Ethernet
crosses the upstream sample model through the 60-deep interleaver.

Earlier runs allocated from a damaged estimate: the replayed training
messages overwrite Y:100 after the image loads (see "Award RT reporting
measured SNR" below). From that input the OT chose L = 1,265 (T = 2,
N = 129, D = 40), with 99 tones at 11 bits, 16 at 10, one at 15 and one
at 1 bit (tone 870). G.993.2 defines the 1-bit constellation
(10.3.3.2.2.1): the 4-QAM points labelled 00 and 11. The bench's mapper
still supports it. The SHOWTIME traffic loop
allows (D − 1)(I − 1) octets of interleaver delay per path on top of its
32-symbol window, so these runs clock 256 symbols.

An earlier run with host framing (L = 1,724) loaded 107 tones at 15 bits,
5 at 14, 4 at 11 and one at 5.

The SNR word format is inferred, not confirmed. The thresholds at X:3ce6
(copied to X:3cf7 by P:2614) rise by close to 0x10000 per bit at high
bit counts, as log2(2^b − 1) does, so the bench writes log2 of the SNR power
ratio with 16 fractional bits. The host-framing run was not consistent with
a single margin over these words. Eleven tones near 61 dB carry no bits,
and the final X:3512 is slightly negative (FDEB17). Either a final trim
pass in P:2859 (the running total X:428c reaches 1,740 before the table
settles at 1,724) or a scale error in the inferred format could explain
this. A measured estimator output from real hardware would settle it.
The RT's SNR report now supports the format: it turns these words into
G.993.2 SNR values that agree with the bench's dB figures to within one
code (see "Award RT reporting measured SNR").

The allocation also sets X:7f50 = 128 and X:351c (the loaded-tone count),
two of the Sync detector's missing inputs. P:25fd then runs the detector
table builder P:7891. It stages five tones, threshold 5 and the polarity
patterns at X:406d onwards. Nothing commits them to X:4060: the commit
(P:7964, P:7993) belongs to the SHOWTIME entry at P:7541, which the replay
skips. Y:d00 stays zero in this run.

### Sync slots, Y:a and the Sync detector on received Sync symbols

Findings from static reading and clocked probes (addresses hexadecimal),
and how the runner now models them:

- **Y:a is the latched copy of X:a.** The firmware sets request bits in
  X:a (and likewise X:8). Its interrupt handlers act on the matching Y:a
  (Y:8) bits and then clear both, for example P:3a11–3a12. No code or DMA
  setup copies X:a into Y:a, so the line engine is taken to latch it at a
  symbol boundary. In OLR clock mode the runner copies X:a into Y:a before
  each symbol's interrupts.
- **The firmware schedules its own Sync symbols.** The SHOWTIME state
  table at P:4636 counts FD data symbols and then calls P:566f, which
  installs P:7763 as the symbol callback. P:7763 sets X:a bits 1 and 9,
  the symbol-type words X:5/X:6, and the superframe counter X:3b87; P:778a
  restores the data-symbol settings. Both Award images raise X:a bit 1 at
  harness ticks 254, 511, 768 and 1025.
- **The bench puts Sync on the line at those slots.** `payload(...,
  slots=endpoint)` inserts a Sync symbol whenever the transmitter flags
  its slot (X:a bit 1). Its polarity is the one from the transmitter's
  latest Sync command. In the bit-swap fixture the RT commands the flipped
  frame (PHY command 0xf, frame 0) at 1009 and writes its new bank select
  at 1019. Both are 16 symbols before the line events. The Syncflag goes
  out at the RT's slot, 1025, and the bit-swap model applies the new bank
  at Syncflag + 1 + 10 (G.993.2 13.3).
- **The line service is timer 2 compare, vector 2C (P:37cc).** It runs
  the detector P:3675 when X:17 bit 4 is set. It then copies Y:a bit 1
  into X:17 bit 4 for the next symbol, writes the symbol-type registers,
  counts down the receive switch (X:3a59 → P:3836) and runs the line
  memory jobs. The runner raises it each symbol in OLR mode, but only once
  the detector tables are committed. With X:4060 zero, the detector
  accepts any symbol as a Syncflag.
- **Detector tables.** Allocation runs the builder P:7891. It picks the
  five tones with the most bits, the first ones on ties (positions 4–8,
  which are upstream tones 874–878), and computes their expected 4-QAM
  bit pairs.
  X:10 bit 2 is the quadrant scrambler flag. It selects the reset-mode
  scrambler (P:9a8, seed 7FF) for those pairs, the scrambled Sync symbol
  type (X:5/X:6 = 66) and Y:ffffcf bit 12. The replay skips the training
  step P:3ffb that sets it (RT P:6484). Without it the OT expects
  unscrambled Sync symbols, while G.993.2 10.5.1 requires reset-mode
  scrambling. The runner sets it before allocation, so the allocator also
  chooses the framing (above), and commits the tables as the SHOWTIME
  entry does (P:7964 then P:7993). P:7964 waits at P:797a for the line service
  to run job P:349c, and the runner calls that job in place of the wait.
- **Tone map.** Boot line init (P:3246–3251) uploads an identity map
  (i<<8) to line memory 0x120000, and P:3253–3259 uploads Y:100 to
  0x120c00. The runner enters after boot and writes the identity map into
  both banks. P:349c reads the map with dual X/Y moves. Those reach the
  line port only through the memory bus, so the commit widens the
  external bus range as OLR mode does. The commit runs with Y:a bit 8
  clear and fills X:4090 from bank 0x120c00. P:739e then sets X:a bit 8,
  and from then on the detector reads X:4090. So the fetch prepares the
  table for the bank state after the next toggle.
- **FFT and FEQ words.** `LINESET` stores words in line memory.
  `publish_feq` writes one coefficient conj(H)/|H|/2 per upstream position
  into both FEQ banks (0x101700 and 0x106a00, selected by Y:a bit 7).
  `payload(..., fft=endpoint)` writes each Sync symbol's received FFT
  output at 0x100000 + 2·position, at the receive level `RECEIVE_RMS`
  (an RMS tone amplitude of 1/32 of full scale; see the loss-of-signal
  monitor below). Data symbols' FFT output is not written, since the
  detector reads only Sync symbols.

Result: on every upstream Sync symbol, all five tones match the all-ones
pattern (X:407b = 5, threshold 5). X:14 bits 16 and 17 are set, and X:14
bit 18 (the expected polarity) is unchanged. X:4095 stays zero. So the
OT firmware's own detector accepts the bench's G.993.2 Sync symbol.

### Award OT following an upstream bit swap

`test_award_ot_follows_upstream_bit_swap` combines guest loading with the
OT guest's Type 1 request. One bit moves from tone 886 (15 bits) to tone
870 (11 bits).

- The RT commands the flipped Sync frame at 1009 and the bench sends it at
  the RT's slot, 1025. The RT's transmit table changes at 1035, which is
  Syncflag + 10. The RT lists its PHY table in tone order (the stride-12
  interleave), so the bench now matches the table by tone, not by
  position.
- At tick 1027 the OT detector finds all five tones on the all-zeros
  pattern. It sets X:14 bit 19 (Syncflag), flips bit 18 (the expected
  polarity), sets bit 15 and loads the receive switch countdown X:3a59
  from X:3a58 (10). At tick 1036 the count expires and P:3836 toggles
  Y:a bits 6 and 7, the receive bank selects. Allowing for the detector's
  two-tick pipeline (latch, then detect), the new bank applies from line
  symbol 1035, the RT's transmit switch. The receive model follows that
  toggle (`native.GuestRxBank`) and does not correlate Sync itself.
- The next Sync, at 1282, keeps the zeros polarity. The OT detects it
  with no second flag, and X:4095 stays zero.
- After the Syncflag the OT schedules P:ad03 through P:5b7. P:ad03 rebuilds
  the receive bit table X:183c from the new loading and commits the
  detector tables. X:183c changes at tick 1031, five ticks before the bank
  toggle. Two runner gaps got in the way. Boot parks the
  deferred-task slot X:2e on the idle task (P:6401–6403); in the replayed
  state X:2e was 0, so P:5b7's check sent the OT to its crash handler
  P:584, which saves a register dump at X:6d53 and restarts the line.
  The runner now parks X:2e on the idle task as boot does. It also runs
  the main loop's dispatch (OT P:6268) for any task the guest promotes
  into X:2d, not only the RT's OLR task. With both in place, X:183c holds
  870 at 12 bits and 886 at 14 bits, and the task slots return to idle.

### Award OT symbol service and loss-of-signal monitor

Once the Sync detector tables are committed, the runner raises the OT's
ESAI interrupt (vector 78, P:5d78) on every symbol before the RX service.
This is the guest's per-symbol receive service:

- P:49a is the guest's own symbol latch. It copies X:1–X:b into Y:1–Y:b.
  The runner's Y:a = X:a copy stood in for this; on the Award OT the guest
  now does it. Y:8 then carries X:8's line-service requests (0x36 after
  training), so job P:3989 (bit 5) runs for the first time.
- P:5daa posts the symbol handshake Y:3ee9 that the RX service consumes.
  The runner seeds the slot masks as reset does (P:6180–618a: Y:3ee0 bit 0,
  Y:3ee1 0x8421, Y:3ee5 0x111) and no longer writes Y:3ee9 itself.
- P:5dd7 counts down X:3a5a, which the Sync detector loads at a Syncflag
  (P:3705). When the count expires the OT toggles X:a/Y:a bit 8 (which
  detector table set is live: X:4090 or X:408b), X:8 bit 14, X:10 bit 22
  and Y:fffffb bit 19, and runs job P:6132 (X:13 bit 11). In the bit swap
  it counts 9 to 0 from tick 1027 and expires at 1036, the same tick as the
  receive countdown X:3a59.
- P:6042 reads the pilot tone's FFT output (X:3a30, which stays 0) and
  takes its phase (P:854, an atan2). The timing loop (P:2e7) only uses it
  when X:18 bit 5 is set. On the OT, the loop-timing master, it never is:
  G.993.2 pilot tones serve the VTU-R's timing recovery.

P:3989 is a loss-of-signal monitor. Every symbol it adds the line engine's
received power meter (up to four 48-bit accumulators at line memory
0x108230, each a pair of 16-bit halves) into X:3b2e. After X:3b2b symbols
it closes a window (X:3b2d). The first window must exceed 8 << 4 or it
raises fatal error 0x12 through P:513. Fatal errors log `0xee0000 | code`
at X:6d53, park the receive callback X:22 on 0x3c3 and stop logging. The
first window also sets the baseline X:3b2f (a quarter of the window). A
later window below the baseline clears X:3cd8 bit 7 (signal lost). X:3b33
counts symbols without signal and raises 0x12 once it reaches X:3b32.
The window sum passes through a signed 24-bit register, so a sum of 2^23
or more also reads as a failure.

Two inputs were missing:

- The thresholds come from P:799c, which the SHOWTIME entry calls
  (P:7545) and the replay skipped. It sets X:3b2b = 400, X:3b32 = 40000
  (both doubled when X:10 bit 21 is set) and sizes the meter from X:351c,
  the number of loaded receive tones: X:3b28 is the largest power of two
  up to min(X:351c, 16), X:3b29 is the matching shift, and X:3b2a
  (written to 0x108238 at boot) is (X:3b28 + 3) / 4 − 1, the tones per
  accumulator minus one. With X:3b32 left at 0, the first symbol raised
  0x12. The runner now calls P:799c before the detector commit.
- The meter itself. The RT programs the same register format for its
  tone-group block (count / 4 − 1 at 0x108200, then a start position and
  a tone map address). The OT writes no start position, so the bench
  models the meter as re² + im² of the FFT output at positions 0 onwards:
  X:3b28 tones (16 here), (X:3b28 + 3) / 4 per accumulator. `payload(...,
  fft=ot)` writes it every symbol. This is a model, not a documented
  register map.

The meter's scale matters. The window sum must stay between 144 and 2^23,
which means tone amplitudes of roughly 0.0006 to 0.14 of full scale. The
earlier FFT feed normalized each Sync symbol to a peak of 1/2, so typical
tones sat near 0.14 and the first window overflowed at symbol 401. The
bench now sets one receive level for both the FFT output and the meter
(`RECEIVE_RMS`): an RMS tone amplitude of 1/32 of full scale. The Sync
detector uses only signs, so its results do not change. Over the bit swap
run the windows sum to about 0x1ab22. The baseline is set, X:3cd8 bit 7
stays set and the error log stays empty.

The OT's receive callback X:22 sits on 0x3c3 (a bare `rts`) for most of
each superframe. That is the guest's own design, not a fault. The SHOWTIME
event schedule at P:4638 is a list of (handler, symbols to the next
entry) pairs that the line service walks through X:2a and the countdown
X:20 (P:337):

| Entry | Handler | Next after | Effect |
| --- | --- | --- | --- |
| P:4638 | P:566f | 1 | X:22 = 0x7763 |
| P:463a | P:5686 | 6 | X:22 = 0x778a |
| P:463c | P:7db0 | 1 | superframe bookkeeping |
| P:463e | P:5698 | 54 | X:22 = 0x3c3 (no receive work) |
| P:4640 | P:af3f | 4 | stage a pending transmit table change (X:12 bits 14, 16) |
| P:4642 | P:af52 | 1 | commit it: X:a bit 12, clear X:12 bits 14, 16 |
| P:4644 | P:5698 | 190 | X:22 = 0x3c3 |
| P:4646 | P:569c | 0 | restart at P:4638 |

The delays add up to 257 symbols, one superframe. The per-symbol receive
work at 0x7763 and 0x778a returns X:22 to 0x73ce, so X:22 cycles
0x7763, 0x73ce, 0x778a, 0x73ce, then 0x3c3 until the next superframe.

### Award OT transmitting a downstream bit swap

`test_award_ot_transmits_downstream_bit_swap` runs the other direction:
the OT guest is the transmitter. The RT allocates downstream
(`guest_loading="down"`): 11 bits on tones 33–36 and 15 elsewhere. The OT's
transmit working table (X:183b points to X:2000) starts equal to the RT's
X:18bc. The RT guest requests one bit from tone 48 onto tone 33 through its
planner hand-off. The RT-following test below moves a different pair.

The host used to stand in for the RT's requester, adding the Type 1 frame
to the upstream overhead. That no longer works once the RT's own detector
decides the switch. The RT detector treats a polarity flip as a Syncflag
only while its own request is pending (X:31 bit 2 and Y:22 bit 2). With a
host-injected request it saw the flip at 513, counted it as unexpected
(X:4096 = 1) and never toggled its bank. The downstream deframer then
stopped at tick 528 with an uncorrectable codeword.

- The OT's OLR task P:ad99 stages the change in its working table (the
  one X:183b points to), changing only tones 33 and 48, and sends no EOC
  reply. In G.993.2 the Syncflag is the acceptance. The
  task ends by setting X:14 bits 10 and 11.
- At the next Sync, P:68c6 clears bit 11 and toggles X:14 bit 14, the
  transmit Sync polarity. It then sets the Sync handler X:29 to P:6b42
  (polarity 0) or P:6b3f (polarity 3). The transmit symbol handler (P:4456)
  calls X:29, which writes the polarity into the symbol word X:1. The handler
  then copies X:1 to the PHY command register Y:fffa0a: 0x0a for a data
  symbol, 0x0e or 0x3e for a Sync. The OT writes the flipped command at 256
  and the new 128-tone PHY table and bank select at 266, ten symbols later.
- The OT's Sync slot (X:a bit 1) is at 254 + 257k, the same as the RT's. The
  RT writes its Sync command and bank select 16 symbols before its slot.
  The OT writes them 2 symbols after its slot. On the slot-driven line the
  command applies at the next slot, so the Syncflag goes out at 511 and the
  bank switches at 521. A line engine that sent Sync on the command symbol
  would give 256 and 266. Both readings keep the G.993.2 spacing, and the
  bench cannot tell them apart. The test uses the slot-driven model chosen
  for the RT.
- The RT detects the Syncflag with its own detector and toggles its
  receive bank. The receive model follows that toggle (`native.GuestRxBank`).
  The switch applies from symbol 521, the same symbol as the OT's new PHY
  table, which holds tone 33 at 12 bits and tone 48 at 14. The RT's receive
  table X:18bc matches it, and X:4096 stays zero. Three 1,518-byte downstream
  Ethernet frames arrive intact: one before, one across and one after the
  switch.

No Award bit-swap test now has the bench correlate the received Sync.
`native.payload` refuses a firmware swap without a `GuestRxBank`.

The runner's SHOWTIME guard used to require X:14 bit 14 on the OT whenever
its Sync detector ran, so the OT's own Syncflag stopped the clock (exit 59).
The guard now drops bit 14 once an OLR has been handled and bit 18 once the
detector runs.

### Award RT following a downstream bit swap

`test_award_rt_follows_downstream_bit_swap` puts both firmware endpoints on
both sides of the same swap. The RT guest computes the downstream loading,
sends the request and detects the OT's Syncflag with its own detector.

- With `guest_loading="down"`, the bench writes the downstream band-plan
  block (start X:7f52, count X:7f5a, totals X:7f5e) and SNR words into the RT.
  The runner then calls the RT allocator P:2595 between O-PMS and R-PMS. The
  table goes to X:183a = X:183b = 0x183c + the upstream count (0x18bc). The
  allocator places 124 tones at 15 bits and 4 at 11 (tones 33–36), for
  L = 1,904. R-PMS carries the guest's table.
- Before R-PMS, the runner also runs the RT's detector builder: thresholds
  P:7ec2, mapping P:7e8a (the job P:34f1, waited on at P:7ea0) and commit
  P:7eb9. The RT's tables sit one word above the OT's:

  | Field | Address |
  | --- | --- |
  | Count | X:4061 |
  | Threshold | X:4062 |
  | Patterns | X:4063/4064 |
  | Positions | X:4069 (tones 37–41, positions 4–8) |
  | Results | X:407b/407c |
  | Unexpected-flip counter | X:4096 |

  The RT's X:4060 is a mode word, not the count. Its power-meter count is at
  X:3b25 (`native.meter_count`) and its persistence at X:3b2f.
- Once X:4061 is nonzero, the RT gets the same per-symbol services as the
  OT: the line timer (vector 2C, P:3821) and the ESAI symbol service
  (vector 78, P:46b7, the same structure as OT P:5d78). The downstream
  payload publishes the FFT, FEQ and power meter to it on Sync symbols.
- The `OLR PLAN` fixture fills the RT planner's hand-off (P:acc4–acec):
  pairs at X:1100, row count X:3a64, Type 1 in X:4166, X:3f6a cleared, then
  Y:20 bit 2. The RT guest serializes and frames the Type 1 request. It
  moves one bit from tone 47 (15 bits) to tone 34 (11 bits).
- The OT stages the change and sends the Syncflag at 511, as in the previous
  section. Two ticks later the RT detector sees all five tones in the zeros
  pattern (X:407b = 5, X:407c = 0). Because its own request is pending, it
  sets X:14 bit 19 and toggles its expected polarity (bit 18), and counts no
  unexpected flip. The RT switches its receive bank (Y:a bits 6 and 7) at
  tick 522, which is line symbol 521, the same symbol as the OT's transmit
  switch. After the Syncflag the RT's task P:b09b rewrites X:18bc at tick
  517, five ticks before the toggle, so tone 34 has 12 bits and tone 47 has
  14.
- The receive model follows the RT's own switch, as in the upstream
  sample-line test: `native.GuestRxBank` watches the RT's Y:a bits 6 and 7
  and, at the toggle, demaps with X:18bc. The RT's receive table follows its
  128 upstream entries (0x183c + 128). The bench correlates no Sync. The
  test requires the switch at line symbol 521 and the RT's table to equal
  the OT's transmitted one. Three 1,518-byte frames cross the switch intact.
  A probe whose receive model kept the old map stopped at tick 530 with an
  uncorrectable codeword.

Background tasks that read line memory in blocks post a line-service job as
an X:16 bit and poll it with `nop; brset #n,x:$16`. Examples are the RT's
P:a7fc, which the RT starts on its own once the loss monitor runs, and OT
P:a0f4. The runner's background-task service now suspends at any such poll
while its bit is set, as it already did for the OLR waits. Before, it
stopped with exit 74, which now also prints the task's state.

### Award endpoints swapping in both directions

`test_award_endpoints_swap_both_directions` runs with `guest_loading="both"`,
so each receiver allocates its own table and commits its own detector. Each
guest asks for one bit swap on its receive direction, and both guests act as
transmitter for the other's request.

| Symbol | Event |
| --- | --- |
| 4 | The RT requests a downstream swap (tones 34 and 47). |
| 511 | The OT sends the Syncflag. |
| 521 | Both endpoints switch the downstream tables. |
| 775 | The RT starts its post-swap measurement window (Y:21 bit 0). |
| 1,100 | The OT is asked for an upstream swap (tones 870 and 886). |
| 1,497 | The OT sends the request. |
| 1,563 | The RT replies Defer Type 1, reason busy (`01 81 01`). |
| 42,409 | The window closes. The OT is asked again and sends the request at once. |
| 42,659 | The RT sends the Syncflag. |
| 42,669 | Both endpoints switch the upstream tables. |

Both receive maps follow the receiving firmware's own Syncflag detection
and bank switch (`native.GuestRxBank` on each side). The bench correlates
no Sync symbols in this test. Each receiving guest's table equals the
transmitter's new table at the switch.

Two pieces of firmware behaviour decide this schedule:

- **Requests that cross are dropped.** While an endpoint waits for the
  response to its own request, its EOC coroutine (OT P:92af–92c2) compares
  each received message only with the two expected response codes. It drops
  anything else, including the peer's request, without replying. The busy
  test (OT P:96a1, RT P:9dfb) never runs, so neither the OT's X:3a5e nor the
  RT's X:3a5b counts it. Each side then waits out its response time-out
  (X:3f62 = 1,600 symbols) and does not resend. G.993.2 11.2.3.6 allows both
  VTUs to request at once, but neither Award endpoint handles that. The bench
  confirmed it: with the OT's own request open, a request injected at symbol 4
  was dropped. The same request injected at 1,700, after the time-out, was
  accepted.
- **A measurement window follows each swap.** The RT then runs a measurement
  cycle, stepped once a superframe through X:4113 from P:a95e. It sets Y:21
  bit 0, starts the line-measurement task P:a7fc (X:17 bits 2, 5 and 7) and
  counts 96 superframes, then 32, then 32 (X:4114). It ends at P:a9ce once
  X:153c is below 0x28. That is 160 superframes, about 10 s of line time.
  While Y:21 bit 0 is set, the RT's request handler defers every OLR request
  with reason busy and counts it in X:3aff. The deferral follows G.993.2: the
  initiator abandons the request and may send it again.

The OT holds the first request from 1,100 to 1,497 because of its own EOC
traffic, not the RT's window:

- **Polling:** the OT polls the RT with PMD Test Parameter Block Reads
  (`81 05 0000 001f`, subcarrier groups 0–31). It sent one at 1,034 and
  again at 1,062.
- **Send scheduler:** while a transaction is open (X:31 bit 5), the OT's EOC
  send scheduler (P:90d7) holds a planned request (Y:20 bit 2). The
  scheduler skips its pacing countdown X:3f68 only for that request.
- **The reply:** the RT queued a valid 136-octet Block Read ACK at 1,198
  (`81 84`, Hlog time and 32 values, QLN time and 32, SNR time and 32). The
  upstream message channel carries 17.2 kbit/s, or 0.538 octets per symbol
  (G = 1, T = 3, M = 1, L = 1,904, N_FEC = 127). That much framed overhead
  takes about 266 symbols, plus the interleaver delay (D = 60).
- **Release:** the OT received the reply and closed the transaction at
  1,495, then sent its request at 1,497. The second request, at 42,409, found
  no transaction open and went out within two symbols.

The runner now accepts `OLR PLAN` between symbols as well as before the
first one, so a test can post a request at any symbol.

#### PMD test parameters over the EOC

The same run logs the OT's PMD Test Parameter traffic over the first 9,000
symbols:

- **The sweep:** the OT reads the RT's test parameters with Block Reads
  (G.993.2 11.2.3.11) in 32-group blocks, 0–31 up to 480–511, then
  group 512. It sent the first at 283 and the last at 8,517, then a Single
  Read at 8,647.
- **Unanswered and repeated reads:** the read at 283 arrived while the RT's
  own OLR request was open and got no reply, so the OT sent the same range
  again at 1,034. After the OT answers one of the RT's normal-priority
  commands (`05 01`, and `43 01`, whose reply carries the vendor ID "META"),
  it sends its outstanding low-priority read again, as it did for 0–31 at
  1,062. Eleven ranges went out more than once, giving 29 reads and 17
  Block Read ACKs in all.
- **Measured SNR:** every ACK is well formed: the Hlog, QLN and SNR
  measurement times, each followed by one value per group. The SNR values
  are the RT's own measurement from its channel estimate (next section).
  Hlog and QLN carry the invalid codes, 0x3ff and 0xff, in every group.

The test clocks about 42,700 symbols. Two bench changes bring it from 144 s
to 41 s:

- `dmt.spectrum_at` returns the FFT as a lazy view. The Sync and
  power-meter paths read only a few bins of each 8,192-point spectrum.
- The native uncoded QAM path now covers 1-bit tones. The OT's upstream
  allocation loaded one before the runner restored the estimate (next
  section), which used to force that receiver onto the Python slicer.

### Award RT reporting measured SNR

The RT answers each PMD Test Parameter Block Read from three arrays (the
ACK builder P:a1cf): Hlog at X:736a, QLN at X:756a and SNR at X:7615, with
the measurement times X:6f37, X:6f43 and X:6f45. On the bench all three
used to stay at zero, so every ACK reported invalid groups. The replay
skips the training steps that fill them. The runner now runs the RT's own
code for those steps when it allocates the downstream bits:

| Step | Firmware | What it does |
| --- | --- | --- |
| Reset | P:82c6 → P:1262 → P:127d | Sets every group to its invalid code (0x3ff, 0xff, 0xff) at line start. |
| Group sizes | P:53fc–5410, P:5422–5436 (through P:129e, P:12bd) | Computes G and log2 G for each test parameter from the highest tone of each band setup (X:6f36, X:6f40, X:3b96–3bb5). |
| Per-tone SNR | P:7874–7896 | The tail of the channel estimator. It keeps log2 of each tone's SNR in 1/16 steps (the Y:100 word shifted right by 12) in the low 12 bits of X:5c00 + band index. |
| Band tables | P:98d0 | Builds the band lists X:402b, X:4038, X:4045 and X:4052 that the ACK builder checks groups against (P:a37e). The SHOWTIME entry calls it from P:7a98. |
| Refresh | X:13 bit 22 (P:5b5f) | Asks the idle task (P:694d → P:0f10) to compute the SNR array. |

The refresh, P:0f82, sets the SNR time to 1,024 symbols. For each group
it maps the first tone to its band index (P:6ba0), averages the power of
the group's words (P:0fa8: antilog P:08b6, sum, log2 P:0897, × 0x302a3,
which is 3.0103 dB per log2 unit) and packs 0x40 + 2 × dB, the G.993.2
encoding of −32 dB + byte/2. X:10 bit 13 (set at the end of a hardware
setup routine, P:1bc1, and already set in SHOWTIME on the bench) selects the estimator's half of X:5c00. The other
half belongs to the SHOWTIME noise monitor (P:a52d–a551), which does not
run on the bench. The runner normally skips the RT's idle task. It now
dispatches it while X:13 bit 22 asks for a refresh.

**The estimate itself was being overwritten.** The bench supplies the
estimator's result as image words at Y:100. The replayed training
messages reuse that RAM before the allocators run: they overwrote all 128
of the OT's upstream words and the first 13 of the RT's downstream words.
So until now both allocators chose their bits partly or wholly from
message data. The runner now keeps the Y:100 words from the image and
writes them back, one per receive band tone (X:7f50 on the OT, X:7f5e on
the RT), when the replay reaches the estimator's completion. This changed
both allocations: each direction now loads 124 tones at 15 bits and 4 at
11, for L = 1,904, and the Sync detectors moved to the first five 15-bit
tones. The swap tests now move bits onto the 11-bit edge tones.

With these steps the 500 m line reports, in
`test_award_endpoints_swap_both_directions`:

- **Values:** the downstream SNR runs from about 77 dB at tone 34 to 72 dB
  at tone 159. The last group, tones 160 and 161, reads 201 (68.5 dB): its
  second word lies past the band and counts as 0 dB, which halves the
  average. `native.reported_snr` models this arithmetic from the estimate
  that `native.estimate` hands the RT. Every reported value agrees with it
  to within one code.
- **Group sizes:** the RT measures in two-tone groups (X:3b9d = 2, from
  the band setup that reaches tone 997). It reports one-tone groups (the
  other band setup's G = 1, shift X:3bb1 = 1). So reported group g
  carries measured group g >> 1, and each value appears twice. A reported
  group is valid only if its tone is in the downstream band (tones 33–160).
  Tone 33 shares measured group 16 with tone 32, which is outside the band,
  so reported groups 34–160 carry values.
- **Other parameters:** Hlog and QLN keep their invalid codes, since the
  bench has no line measurement for the RT to read.
- **Stability:** the post-swap measurement window does not touch the
  array. The values at 42,700 symbols are the ones the idle task
  computed on the first clocked symbols.

### Single Read ACKs: band counts and ACTATP

The RT polls the OT with Single Reads (`81 01`) every 1,300 to 1,800
symbols. The OT answers them only once its own Block Read sweep is done,
from about 9,800 on. The RT answers the OT's Single Reads at once. A Single
Read ACK carries G.993.2 Table 11-28's parameters 21–26 in 40 octets:

| Parameter | Format | OT (upstream) | RT (downstream) |
| --- | --- | --- | --- |
| LATN | 5 × 2 octets | 0x3ff | 0x3ff |
| SATN | 5 × 2 octets | 0x3ff | 0x3ff |
| SNRM | overall, then 5 bands | 6.5 dB; US1 6.5 dB | 20.9 dB; DS1 20.9 dB |
| ATTNDR | 4 octets | 6,611 kbit/s | 6,611 kbit/s |
| ACTATP near-end | 0.1 dBm | −11.2 dBm (downstream) | +4.7 dBm (upstream) |
| ACTATP far-end | 0.1 dBm | +4.7 dBm (upstream) | −11.2 dBm (downstream) |

The SNRM values fit the estimates. Upstream SNR is about 62 dB, and a
15-bit tone needs about 55 dB, which leaves 6.5 dB. Downstream is about
76 dB, which leaves about 21 dB. LATN and SATN are not measured on the
bench. Bands without a value carry 0x3ff (LATN, SATN) or 0xfe00 (SNRM),
and the RT fills the reserved fifth downstream slot with 0xfe00.
G.993.2 11.2.3.11 asks for 0x0000 in disabled bands and zero in reserved
octets. That is firmware behaviour, not a bench artefact.

Two replay gaps used to break these ACKs:

- **The OT sent 12 octets.** Each per-band field loops over two band
  counts, Y:205d/205e or Y:205f/2060, which sum to 5. The SHOWTIME entry
  copies them from Y:2055 and Y:2059 (OT P:7560 → P:917c, RT P:98d0). The
  runner ran the RT's copy but not the OT's, so the OT's loops emitted
  nothing: SNRM overall, ATTNDR and the two ACTATP values only. The runner
  now calls P:917c as well.
- **ACTATP sat at the floor.** Three of the four values read −20.0 dBm,
  the clamp at the end of the conversion (OT P:9fa3, `cmp #ffff38`). The
  conversion sums PSD × gain² over the band's tones. It adds 36.3 dB for
  the 4.3125 kHz tone spacing and subtracts 40.0 dB, plus 3 dB for
  8.625 kHz spacing. Each value comes from its own job:

  | Value | OT | RT | Reads |
  | --- | --- | --- | --- |
  | Downstream (X:6da1) | near-end, P:5600 | far-end, P:5b67 (from P:5b51) | PSD X:16d4 |
  | Upstream (X:6da2) | far-end, P:5425 (from P:5409) | near-end, P:5cea | PSD X:308a |

  The jobs walk a band list of first tones (X:16b4 downstream, X:16b9
  upstream). The firmware builds it from the band plan (OT P:65c3/P:6597,
  RT P:6ad3/P:6aa7), but the bench writes the band plan directly, so the
  lists held tone 0. The PSD lookup (P:0694) then rejected every tone. The
  OT's near-end downstream value, computed in the replay, read −12.5 dBm,
  1.3 dB low: as if only tones 33–127 counted (10·log10(95/128)). The gains come from
  the bit tables, so the runner now builds the lists and runs the jobs
  once the gains exist:
  - the far-end jobs right after each receiver allocates;
  - the near-end jobs after the PMD messages.

  The far-end jobs also write Y:100, which is why they run after the
  allocator has used the estimate. In the firmware they run during channel
  analysis, when the tables presumably still hold the MEDLEY gains. G.993.2
  11.4.1.1.8 asks for the assigned gains.

The results agree with the bench in both directions:

- **Downstream:** −56.5 dBm/Hz over 128 tones at gain 0x80 (−12 dB)
  integrates to −11.1 dBm. Both sides report −11.2 dBm.
- **Upstream:** −52.4 dBm/Hz over 128 tones integrates to about +5 dBm
  before the near-unity gains. Both sides report +4.7 dBm.

`test_award_endpoints_swap_both_directions` checks both endpoints' Single
Read ACKs octet for octet.

### Native packet transport in SHOWTIME

The commands above send distinct 64-, 257- and 1,518-byte test packets
in both directions over the negotiated PMS-TC overhead message slots.
Both image pairs delivered all three sizes byte for byte by symbols
38, 175 and 946 respectively. Short runs use smaller probes to fit
the symbol budget. The two DSPs stay live across the transfers.

The host puts FF 03 and the payload in the 64-word Y:24c0 source ring.
It advances the producer and signals start and end with bits 5 and 4
of the flags word. The guest consumes the octets, generates flags,
escapes 7D and 7E, computes the FCS and fills the X:49c0 transmit ring.
Python drains that ring through X:3559 and X:355a. It sends the actual
wire bytes through PMS-TC, Reed-Solomon coding, interleaving and DMT
on the simulated loop. The opposite deframer forwards raw message
slots directly into the Y:2500 receive ring via X:355c. The guest
consumes them via X:355b, removes escaping, checks the F0B8 residue
and packs three octets per word in Y:3a00. The runner reads this RAM
only when the receiver signals a valid frame at the dispatch PC.

| Image | TX routine | RX routine | Source pointers | Flags | RX length | Dispatch PC |
| --- | --- | --- | --- | --- | --- | --- |
| Award OT | 2e6d | 2eea | 3f5f/3f60 | 32 | 3f6f | 9018 |
| Xenos OT | 2e90 | 2f0d | 40c0/40c1 | 33 | 40d0 | 9081 |
| Award RT | 2ed0 | 2f4d | 3f60/3f61 | 32 | 3f70 | 976c |

The interpreter executes the first repeated instruction even at a
zero repeat count. At the receive packer's REP R2 / LSL pair the runner
skips both words when R2 is zero, after checking the PC and opcodes.
Without this correction the third octet shifts the packed word by an
extra byte even when the guest FCS passes.

The native test also isolates the rings from the sample model. It flips
one payload bit each way, requires both receivers to withhold delivery,
then sends intact frames on the same running DSPs. It compares escaped
wire bytes against an independent reference and checks both RAM outputs.

FF 03 selects a bench payload outside the firmware's management command
set. The host observes acceptance before command dispatch. The 1,518-byte
case stresses the firmware buffers beyond the standard EOC message size.
This demonstrates native HDLC transport on the overhead channel.
After the probes finish, Ethernet traffic and DMT sampling continue
until the symbol limit or Ctrl-C. Full training and autonomous boot
remain open.

### Ethernet PTM with the simulated hardware peripheral

The default native command requires a Verilator-enabled runner. Using
the interpreter checkout and build directory above, the tested setup was

```sh
python3 -m pip install --target "$work/rtl" verilator==5.38.0
cmake -S "$work/core" -B "$work/build" -DMETA_VERILATOR_ROOT="$work/rtl/verilator"
cmake --build "$work/build" --target metaHandshake -j4
cp "$work/build/metanoia/metaHandshake" specs/pdfs/dsl-co/metanoia-local/
```

The runner reports `READY RTL` and fails with exit 68 if built without
the device. The [SystemVerilog peripheral](../tools/metanoia/ptm_device.sv)
implements start, continuation, end, idle, bit order, TC-CRC generation
and checking, and aligned sync acquisition and loss. Each endpoint has
its own instance. The [adapter](../tools/metanoia/rtl.h) clocks byte
strobes and copies bytes. No PTM routine is installed at P:c000, the
host issues no DSP checksum requests and the Python PTM codec is unused.
The RTL runs in software through Verilator. It is a new implementation
of the inferred peripheral, with a simulated MAC interface and no
claim of cycle accuracy. The DSPs run their own SHOWTIME handlers.
PMS-TC, DMT and the 500 m loop remain software models.

Each direction repeatedly sends 64-, 257-, and 1,518-byte frames with
sequence numbers. The host checks each received frame byte for byte
and reports cumulative frame and byte counts. In finite runs it stops
queuing frames near the deadline to let outstanding frames drain.
PMS-TC sync symbols are still sent every 257 symbols.

The device supports a single outstanding 64–1518 byte frame per
direction, starts frames on a fresh control word and requires aligned
65-byte words. Two consecutive valid sync bytes at word boundaries
acquire lock and two invalid ones remove it. There is no byte-slip
hunt, preemption or physical SMII timing. Tests compare transmitted
bytes against the reference model, damage one bit, check rejection
and recovery, and interrupt and restore sync in both directions.
The line tests disable both Python PTM classes.

Run the Ethernet check alone, with no HDLC test frames, on each pair.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b" --ptm-only --symbols 32
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b" --ptm-only --symbols 32 \
  --central specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

### Evidence for hardware PTM

The VC-2400MR driver at `get_xdsl_ptmstatus` (ARM offset 4828 hex)
selects OID 0.3.14 with indices 1–4. The CLI labels it outOfSync.
The package ATEM table at file offset d6e0 gives group 0.3 a stride
of 14 words and four rows. The base is the low 16 bits of X:6c0b.
The RX monitor tests X:ffff90 bit 13 and latches a zero bit as a
fault in X:1547. The one-second routine consumes that latch, counts
bad or good intervals in X:1548 and X:1549, and clears the latch.

| Image | Test PC | Filter PC | Expected status word |
| --- | --- | --- | --- |
| Award OT | 0c36 | 1282 | X:6f09 |
| Xenos OT | 0ce1 | 127c | X:6f12 |
| Award RT | 0c45 | 1239 | X:6f25 |

The RTL mode runs the two line-enable instruction pairs omitted by
the training replay, supplies the package's initial 4000-symbol count
as the timer reload, and clocks vector 28 hex before TX and RX.
The guest reads the simulated lock bit once per symbol. With no
incoming words for 12000 symbols both Award builds publish an alarm.
After acquiring lock the alarm persists for nine clean intervals
and clears on the tenth. Xenos reaches the same counter thresholds
but reloads R4 with the counter address before calling P:07b1.
The indexed stores at P:128f and P:129c therefore target X:1555
and X:1556. The observed X:1555 stays set and X:6f12 stays zero.
The emulator preserves that behaviour.

The board preset maps SMII settings 2.1.30 and 2.1.32 to X:6c4e and
X:6c50. Award OT copies them to X:ffff94 and X:ffffa3 at P:169a and
P:16a2. The hardware lock signal and separate MAC configuration favour
a hardware data path. The register trace establishes the sync boundary.
It cannot establish the physical location of every framing and CRC
operation or exclude other on-chip firmware.

### Optional host framer

With `--ptm-host` the runner reports `READY BOARD`. It leaves P:c000 and the
extension buffers alone and uses the usual firmware RTS for an empty
X:24 slot. The host [PTM model](../ptm_tc.py) frames and deframes bearer
0. After both symbol interrupts return, the host requests a TC-CRC from
the same live DSP for each outgoing and reconstructed frame. The runner
saves the registers, executes an existing JSR and CRC update once per
octet, checks the return address and stack, then restores the registers.
No extra interpreter or Python checksum handles these requests.

| Image | JSR (P, hex) | CRC update (P, hex) |
| --- | --- | --- |
| Award OT | 6ab5 | 2ed4 |
| Xenos OT | 6bc6 | 2ef7 |
| Award RT | 6f8b | 2f37 |

The host schedules those calls. The original Metanoia PTM codec remains
unidentified. Each image has nine direct calls to the reflected CRC
update. The callers examined handle control traffic, including HDLC and
G.hs. Searching decoded P/X/Y words for the 64 C(k) values in sequence,
in both bit orders, found no table in individual byte lanes or packed
24-bit words. This search cannot exclude computed controls, indirect
calls or a peripheral implementation. The archived Planet driver exposes
`get_xdsl_ptmstatus` and the board script configures SMII. Neither
establishes how Ethernet payloads enter the chipset.

### Optional DSP56300 PTM extension

Add `--ptm-extension` to either command to run the experimental guest
implementation. CMake embeds [ptm.asm](../tools/metanoia/ptm.asm)
in the runner. At SHOWTIME [ptm.h](../tools/metanoia/ptm.h) assembles
it into free program RAM starting at P:c000 and registers it in the empty
X:24 board callback slot. The package files and original program words
stay unchanged. The normal receive interrupt invokes the extension on
the same CPU that runs training and the SHOWTIME scheduler.

The extension generates start, continuation, end and idle fields,
reverses bearer bit order, reconstructs frames and verifies the TC-CRC
residue F0B8. It calls the image's original CRC update at P:2ed4
(Award OT), P:2ef7 (Xenos OT) or P:2f37 (Award RT). Host-provided
constant lookup tables hold bit reversals and C(k) control values.

| DSP X memory (hex) | Purpose |
| --- | --- |
| d000–d009 | Frame length, cursors, codeword counts, CRC, delivery and rejection status |
| d100 / d400 | Received / transmitted bearer octets |
| d600–d8ff | Bit reversal and end-control lookup tables |
| e000 / f000 | Ethernet transmit / receive buffers, one octet per word |

Python supplies Ethernet II frames with distinct locally administered
addresses, experimental EtherType 88B5 and a MAC FCS. The simulated DMA
interface hands raw 65-octet codewords to and from bearer 0 of the
negotiated PMS-TC path. Python still models PMS-TC, error correction,
interleaving, DMT and the 500 m loop. Delivery comes from peer X:f000
after the guest publishes a length in X:d007. Both pairs delivered
64-, 257- and 1,518-byte frames in both directions within 32 symbols.

The bench assumes aligned codewords and one outstanding frame per
direction. It omits hardware DMA timing, sync hunt after byte slips and
physical MAC traffic. The firmware extension checks the PTM checksum.
The host checks all received octets including the Ethernet FCS.

The extension regression disables the Python PTM transmitter and receiver
during its line test. A separate FIFO test compares the DSP output to
the reference encoder, exercises an exact-full-word C(0) ending, flips
one bit each way, checks the DSP rejection counters and verifies the
next clean transfer without restarting either interpreter.
