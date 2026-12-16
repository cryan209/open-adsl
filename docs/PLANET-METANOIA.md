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

## Two native endpoints through firmware SHOWTIME entry

Rebuild the metaHandshake target with the current handshake.cpp. Use Award for
the remote in both runs because the Xenos package lacks an RT image.

```sh
bench=specs/pdfs/dsl-co/metanoia-local
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b"
python3 -m tools.metanoia.native "$bench/metaHandshake" "$bench/award.b" \
  --central specs/pdfs/dsl-co/public-archives/planet-xenos-v1416c4-firmware_package.b
```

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

The harness resumes the firmware RX state table at the post-PMD
boundary. It initializes X:2a to the table address below and clocks
the image's own dispatch instructions. The central TX jobs generate
the 5/5/5 SYNCHRO 6 pattern. Python carries those decisions over DMT
and supplies the recovered hard decisions at the output of the DSP
slicer. The RT detector arms the response sequence. The DSPs set the
completion bit, advance their own timers and install the data handlers.
The runner clocks the installed handlers once. It checks both directions
in X:6c6c, mode bits in X:6c35 and X:14, Y:1e2c = 6, X:20 = fd and
both callback addresses. All addresses in this table are hexadecimal.

| Image | RX table | X:21 | X:22 |
| --- | --- | --- | --- |
| Award OT | 4632 | 5658 | 73ce |
| Xenos OT | 4835 | 5838 | 748b |
| Award RT | 4c77 | 5dc7 | 78ef |

Run `python3 -m unittest test_metanoia_vdsl2.NativeSelection.test_firmware_showtime`
for the two image pairs and negative controls. A damaged PMD fails
the guest FCS check. Replacing the synchronization decisions with
zeros prevents the receive transition.

This is a scheduled firmware replay. It omits autonomous boot,
continuous hardware interrupt timing, the full training waveforms
and dedicated channel estimation hardware. The packet check uses
the Python PMS-TC, PTM and DMT models with the actual peer parameters
read from guest RAM. It sends a 64-byte packet in each direction
over the same simulated loop. It does not demonstrate a firmware-only
packet path, a physical modem link or full-band throughput.
