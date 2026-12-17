# Nokia M11x2 firmware against G.994.1 and G.992.1

[`tools/nokia/conformance.py`](../tools/nokia/conformance.py) checks what the
Gx1x2230 slot 1 firmware actually emits against the pinned 1999 texts of
G.994.1 and G.992.1, including their corrigenda (see
[specs/README.md](../specs/README.md)). Its inputs are:

- the G.hs octets the firmware's message layer composes;
- the four G.dmt replies drained from its transmit FIFO, with their CRCs;
- its R-REVERB1 mapper upload and PRU table;
- the runtime transmit coefficients it programs for SHOWTIME.

The audit has its own CRC, bit-field, G.hs parser and PRU code, transcribed
from the spec rather than taken from the bench. A bench decoding error
therefore cannot hide a firmware deviation. The tests build conformant
messages with the bench's encoders and require the audit to accept them.
Then they break each rule once and require the audit to report that rule.

```sh
python -m tools.nokia.conformance "$N"/mrouter/Gx1x2230.R04
NOKIA_ROM_DIR="$N/mrouter" python -m unittest -v test_nokia_conformance
```

The run uses `--native-dispatch` on the simulated Annex A line at noise
0.0002 (7616/928 kbps). It also runs two G.hs transactions without PCM: one
with the non-standard field enabled and one against an STM-only CL. The
lab-only pilot tolerance lets the run reach SHOWTIME, so every reply is
available. The audit then judges the pilot itself, strictly. A second
dispatch run, `run(..., mask_upstream=False)`, lets the simulated ATU-C load
every upstream carrier the firmware trained.

## Results

46 checks: 43 conform and 3 deviate.

| Clause | Rule | Result |
| --- | --- | --- |
| G.992.1 10.9.2.8 | Bmax = 8(K + R/S) + roundup(ncloaded/2) + 4 with trellis | **Deviates.** Bmax 3010, but K 361, R 0, 217 tones give 3001: K leaves out the sync byte (8 bits), and Bmax is the raw Σbi (1 bit). |
| G.992.1 10.9.14, A.1.2.3.4 | R-B&G pilot g64 = gsync | **Deviates.** g64 is 483 against an RMS of 528.18 (−0.78 dB). |
| G.992.1 10.8.13, A.2.4.3.1 | C-B&G bits on every trained carrier are transmitted | **Deviates.** The firmware accepts 14 bits on carriers 30 and 31 but maps only 7–29: 317 of 345 bits per symbol. |
| G.994.1 9–11, Tables 5–13 | CLR and MS structure, reserved points, silent period, MS ⊆ CLR ∩ CL, empty MS | Conforms |
| G.994.1 9.5 | NS block: Belgium (`0f 00`), provider `ALCB` | Conforms |
| G.992.1 10.7.4–10.7.7 | R-RATES1 copies C-RATES1 upstream fields; prefix, FS(LS2), both CRCs, m15, Nupmax 14, R-MSG1 reserved bits zero | Conforms |
| G.992.1 10.9.2–10.9.11 | R-MSG-RA, R-RATES-RA, R-MSG2, R-RATES2: CRCs, reserved bits, patterns, offered option, margin | Conforms |
| G.992.1 7.8–7.10, 10.9.14 | R-B&G: CRC, bi in {0, 2..15}, gi 0 or 0.19–1.33, b64 = 0, Σbi ≤ Bmax | Conforms |
| G.992.1 A.1.2.3.4 (should) | Loaded gi within 2.5 dB of gsync | Conforms |
| G.992.1 A.2.2, A.3.5, A.2.4.3.1 | PRU per (A-5)/(A-6), Table 7-13 points, no gain scaling, carriers from the first to 31 | Conforms |

### R-MSG1 and the operation mode

The firmware's R-MSG1 is `0e f6 02 00 00 00` (m0 first): Nupmax 14,
framing structure 3, m15 = 1, trellis, S = 1/2 and dual latency both
ways, with every reserved bit of Table 10-9 zero.

The builder at `0x2ddb4` has two layouts and picks one with `isITU`
(`0xc454`, bit `0x400` of the capability mode word at `caps + 0x220`):

- ITU: set m15 and leave m18–m47 zero, as Table 10-9 requires.
- Not ITU, the T1.413 layout: m15 depends on capability 18, two 5-bit
  fields from getters indexed by operation mode go to m18–m22 and
  m23–m27, and the constant `0x22` from `0xc5e8` goes to m28–m35.

Earlier versions of the bench wrote the mode word as `0x0200` and never
set the ITU bit, so the firmware sent the T1.413 layout: `0e f6 02 20 02 00`,
with reserved bits 29 and 33 set. The bench now applies the G.hs result
the way the firmware's own handler (`0x1f0e4`) does, in
`select_itu_gdmt`:

1. `caps + 0x28d` = 2 (G.dmt in the Annex A mode set) and `caps + 0x29e`
   = 0 (no Annex B modes), then `0x13dbc`, which resets the capability
   manager and calls `0xc2b0`. That sets the mode word to `0x0402`.
2. `0xc660(manager, 1)` sets operation mode 4 (ITU G.dmt, Annex A).

`0xc2b0` adds bit `0x200`, the Annex B carrier plan, when the Annex B set
is non-empty, and `0xc660` then picks operation mode 2 (`0x602`) instead
of 4. The firmware's mode-request handler `0x2c950` (referenced from the
table at `0x28ccc`) also sets operation mode 4 directly for request 4,
through `0xbfa4` at `0x2cadc`. The mode setter's literals give the words:
mode 1 `0x201` (T1.413 with `0x200`), mode 2 `0x602`, mode 4 `0x402` and
mode 6 `0x508` (ITU, Lite).

Operation mode 4 turns trellis (capability 21) off unless bit 0 of the
operator-profile word at `caps + 0x290` is set (mode 2 reads
`caps + 0x2a2`). It also turns capability 6 off (`0xc254`).
The firmware only reads that block, which the host supplies. The bench sets
the bit, which keeps the trellis offer the earlier runs made. Trellis in
G.992.1 is agreed in C-MSG1/R-MSG1, not in G.hs, so this is a profile
choice, not a negotiated value. Link rates and every other pinned
training value are unchanged.

Capability 6 chooses how the C-MESSAGES-RA extractor (`0x2a78c`) reads
the C-MSG-RA margins (bytes 4 and 5, m32–m47). New initial margin
m44–m47 is read the same way on every path. With capability 6 enabled
it takes a non-ITU layout: min margin from m40–m43 and max margin from
m35–m39. Otherwise, with capability 7, it takes the Table 10-12 layout:
max margin m32–m37 and min margin m38–m43, with a negative value read
as 0. G.992.2 Table 35 uses the same layout as G.992.1, so the other one
comes from neither Recommendation.

Capability 7 has no other reader. The mode setter leaves these states
(on a freshly reset manager):

| Operation mode | Mode word | Cap 6 | Cap 7 | C-MSG-RA margins |
| --- | --- | --- | --- | --- |
| 1 | `0x201` | off | off | only the new initial margin |
| 2 | `0x602` | off | on | G.992.1 layout |
| 3, Alcatel proprietary | `0x001` | on | off | the other layout |
| 3, standard compliant | `0x001` | off | off | only the new initial margin |
| 4 | `0x402` | off | on | G.992.1 layout (the bench) |
| 5 | `0x104` | on | off | the other layout |
| 6 | `0x508` | off | on | G.992.1 layout |

Modes 3 and 5 disable capability 7 through `0xbe4c`, and mode 1 disables
6 and 7 through `0xbef0`. `0xc274` marks 7 unsupported, with 9, 10 and 16,
when the selected modes have no DMT bit. Capability 6 stays on only in
modes without the ITU bit: T1.413 mode 3 with standard-compliant
initialization, and mode 5. So the other layout is Alcatel's
proprietary one, used with an Alcatel T1.413 peer.
`test_c_msg_ra_layout_per_mode` pins the table, except mode 3, which
`test_operation_mode_3_initialization` pins.

The mode setter's `0xbf5c` disables capabilities 10 and 6 in both ITU
G.dmt modes, and mode 4 also clears capability 6's supported flag. The
manager's reset (`0xbdf4`) enables every supported capability, so the
bench before `select_itu_gdmt`, which never set a mode, left capability
6 on. In that state the firmware decoded the bench's C-MSG-RA (max 31 dB,
min 0, new 6 dB) as max 3 dB. In mode 4 it decodes 31 dB. The link rates
were the same either way on this line.

`0xbf5c` also disables capability 10, which has no reader in this
image. Every operation mode disables it: `0xbef0` in mode 1, `0xbf5c` in
modes 2, 4 and 6, and `0xbe4c` in modes 3 and 5. `0xc274` also marks it
unsupported, with capabilities 7, 9 and 16, when the selected modes have
neither DMT bit (`0xa`). Only the manager's reset enables it. No accessor
call reads it, through `0xbcf0` or with a computed index, and no code
loads its entry at `caps + 0xb0`. In a full dispatch run to SHOWTIME,
watching that entry recorded no access at all; the same watch saw
capability 6 read once by the C-MESSAGES-RA extractor. It may be read by
the host through shared memory, which this bench doesn't model.

### Operation mode 1

The event dispatcher `0x2cb80` selects operation mode 1. In state 5 its
event 0 writes state 6 and calls the mode setter at `0x2cc4a`. That call
passes 1 when the Annex B bit is set and 3 otherwise. Mode 1's case
(`0xbfd8`) disables capability 31 and runs `0xbef0`, then writes mode word
`0x201`: bit `0x1` and the Annex B carrier-plan bit `0x200`, with no ITU
bit and no G.dmt bit `0x2`. Mode 3, which the request handler does
select, writes `0x001`, and its configuration check (`0xc35c`) compares a
byte with `0x22`, the constant the R-MSG1 builder's T1.413 branch writes.
So bit `0x1` reads as T1.413, and mode 1 as T1.413 on the Annex B carrier
plan. Unlike mode 3, mode 1 skips the initialization check. That matches ETSI's ADSL over ISDN, which predates G.992.1 Annex B;
nothing in `specs/` confirms it.

| | Mode 1 (`0x201`) | Mode 3 (`0x001`, standard compliant) | Mode 4 (`0x402`, the bench) |
| --- | --- | --- | --- |
| Annex B plan `0x200` | set | clear | clear |
| ITU bit `0x400` | clear | clear | set |
| Capabilities disabled | 4, 6, 7, 9, 10, 16, 26, 27, 31 | 2, 4–7, 9–11, 16, 21, 26, 27, 31 | 6, 10, 21, 31 |
| Trellis (capability 21) | left on | per T1.413 profile bit | per profile bit |
| C-MSG-RA margins | only the new initial margin | only the new initial margin | G.992.1 layout |

Mode 3's column is for the bench's zeroed configuration. The stored operation mode has only two readers, through the getter
`0xc3dc`. `0x16c3e`, just before the final allocator `0x9f14`, picks the
limit its third argument is checked against: 31 minus a configuration
byte in modes 2 and 4, 15 in mode 3, and 31 otherwise, which covers mode
1. `0x299b0` checks only for mode 5. No code tests bit `0x1` of the word
at the offset the word helpers use. Mode 1 is a non-ITU mode, so
G.992.1 doesn't apply to it, and the bench never enters it.
`test_operation_mode_1_is_t1413_annex_b` pins the callers, the readers,
the words and mode 1's capabilities.

### Operation mode 2

Mode 2 is ITU G.dmt on the Annex B carrier plan. `0xc660(manager, 1)`
picks it instead of mode 4 when the mode word has bit `0x200`, which
`0xc2b0` sets when the host's Annex B mode set (`caps + 0x29e`) is not
empty. Its case (`0xbfee`) disables capability 31, keeps trellis
(capability 21) only if bit 0 of `caps + 0x2a2` is set, runs `0xbf5c`
(capabilities 6 and 10), and writes `0x602`.

The firmware can't negotiate Annex B. Its CLR offers only G.992.1 Annex
A (SPar(1) `0x81`), with or without bit `0x200`, so G.hs never agrees
Annex B or its "Tones 1 to 32" option (Tables B.3 and B.4). Mode 2 then
runs the Annex B plan after G.hs agreed Annex A, purely on the host's
configuration. The Nokia M11x2 is an Annex A product, so the host
presumably never sets it.

The plan getters (transmit vtable `0x890`, receive `0x7e0`) against
Annex B:

| Getter | Mode 4 (`0x402`) | Mode 2 (`0x602`) | Annex B | |
| --- | --- | --- | --- | --- |
| Pilot (`0x7e0 + 0x34`) | 64 | 96 | 96 (B.1.2) | conforms |
| C-MSG2 carriers (`+0x38`, `+0x3c`) | 43, 91 | 75, 91 | 75, 91 (B.3.9) | conforms |
| R-MSG2 carriers (`0x890 + 0x38`, `+0x3c`) | 10, 20 | 44, 49 | 44, 49 (B.3.10) | conforms |
| Downstream first (`0x7e0 + 0x10`) | 38 | 63 | 33 or the FDM filter (B.1.1) | allowed |
| Upstream range (`0x890 + 0x10`, `+0x14`) | 7–29 | 29–48 | 33–63; 1–32 only if negotiated (B.1, B.2.3) | **deviates** |

In a full mode 4 run, the upstream range pair is the only transmit range
the firmware reads, at `0x10d10`, `0x122a8` and `0x2a19a`. The wider
transmit pair (`+0x8`, `+0xc`: 5–63, or 20–54 in Annex B) is never
called. So in mode 2 the ATU-R would use tones 29–32 without the
"Tones 1 to 32" bit, which B.2.3 requires for those tones. It would
also stop at 48. B.2.3 leaves the upper limit to the manufacturer's FDM filters, but
B.1 requires the ATU-R to transmit on tones 33 to 63. The bench never
runs the Annex B plan (it clears `0x200` around plan-dependent calls,
and its peer is Annex A), so neither point is counted in the 46 checks.
`test_operation_mode_2_annex_b` pins the getters, the CLR and the
trellis profile bit.

### Operation mode 3

The mode-request handler `0x2c950` selects mode 3 for request 5, at
`0x2cac0`. The event dispatcher `0x2cb80` also selects it when the Annex
B bit is clear (see mode 1). Its case (`0xc052`) disables capability 31,
runs `0xbe4c`, writes mode word `0x001` and then runs `0xc35c`, which
takes three values from a host configuration block (`[owner + 0x88]`,
where `owner` is `[manager + 4]`). `0xbe4c` turns trellis (capability 21)
off unless bit 0 of `caps + 0x28e` is set, the T1.413 counterpart of
mode 4's `caps + 0x290`.

`0x22` is Alcatel's T1.413 vendor ID. The R-MSG1 builder's T1.413
branch sends it in m28–m35 as this modem's own ID, and the vendor
classifier `0x2871c` pairs it with the G.994.1 provider code `ALCB`.
`0xc35c` sets two flags from the host's halfword `+0x16` and byte
`+0x18` (byte `+0x19` is passed but unused). Once C-MSG1 arrives, the
C-MSG1 handler `0x299a4` reads the peer's vendor ID from m28–m35 and a
version from m18–m22. It passes them to `0xc39c`, which sets flag A
whenever the peer isn't `0x22`, and it logs the result:

| Host `+0x16` and peer ID | Version (host `+0x18`, then peer m18–m22) | Flag A (`0xc3e8`) | Flag B (`0xc3f4`) | Logged |
| --- | --- | --- | --- | --- |
| either is not `0x22` | any | 1 | 0 | STANDARD COMPLIANT INITIATIZATION |
| both `0x22` | 0 | 0 | 1 | ALCATEL PROPRIETARY INITIATIZATION, VERSION 0 MODE STARTUP |
| both `0x22` | not 0 | 0 | 0 | ALCATEL PROPRIETARY INITIATIZATION |

So the Alcatel-proprietary startup runs only when the host allows it
and the peer is also Alcatel. Flag A, standard compliant (`0xc118`),
disables capabilities 2, 4, 5, 6, 11, 26 and 27, Alcatel's proprietary
extras. Flag B (`0xc184`) disables 1 and 22 and enables 26 and 27. It
also masks a bit out of two words that `0x18338` and `0x184bc` pass on
to `0x17188`, and it changes a count in `0x1781c`. With the bench's
zeroed block, mode 3 would run the standard-compliant initialization.
Alcatel-proprietary mode 3 keeps capability 6, so the C-MSG-RA
extractor reads its margins in the other layout. The stored mode's reader
`0x16c3e` gives mode 3 a limit of 15, where the G.dmt modes get 31 minus
a configuration byte.

T1.413 is not in `specs/`, and the bench always selects mode 4, so none
of this is checked against a standard. `test_operation_mode_3_initialization`
pins the three rows.

### Operation mode 5

Operation mode 5 has no caller in this image. Every call to the mode
setter `0xbfa4` passes a constant: 2 or 4 from `0xc660` (by the Annex B
bit), 6 from `0xc6bc` and the request handler, 3 and 4 from the request
handler, and 1 or 3 from the event dispatcher `0x2cb80` (by the Annex B
bit). No code holds the setter's address, so nothing reaches it
indirectly either.

Mode 5's case (`0xc07c`) runs `0xbf80`, which disables capabilities 0 and
20 as mode 6 does, then `0xbe4c`, as mode 3 does, then disables trellis
(capability 21) unconditionally. It writes mode word `0x104`: the Lite
bit `0x100` and bit `0x4`, with no ITU bit and no G.dmt bit `0x2`. No
code tests bit `0x4`; the word helpers test `0x2`, `0x8`, `0x100`,
`0x200` and `0x400`. Compared with ITU G.lite (mode 6, `0x508`):

| | Mode 5 (`0x104`) | Mode 6 (`0x508`, G.992.2) |
| --- | --- | --- |
| ITU bit `0x400` | clear | set |
| Lite bit `0x100` | set | set |
| Capabilities disabled | 0, 7, 9, 10, 16, 20, 21 | 0, 3, 6, 10, 20 |
| C-MSG-RA margins | the other layout (capability 6) | G.992.1 layout (capability 7) |
| Trellis | capability off | capability on, never offered (see mode 6) |

With the ITU bit clear, the R-MSG1 builder `0x2ddb4` would take its
T1.413 branch, as the bench did before it selected an ITU mode. The mode
looks like a pre-standard, non-ITU G.lite left in the code but
unreachable. Since nothing selects the mode, none of it can be a
deviation of this firmware. `test_operation_mode_5_is_non_itu_lite` pins the callers, the
word and the capability states.

### Operation mode 6

Mode 6 is ITU G.lite, G.992.2. After G.hs, `0x1f0e4` reads the agreed
modes from the parameter table (entry 2, 3: byte 0 G.992.1, byte 1
G.992.2). It calls `0xc660(manager, 1)` if G.992.1 was agreed, and
otherwise `0xc6bc(manager, 1)` if G.992.2 was. `0xc6bc` sets mode 6. The
mode-request handler also sets it for requests 6 and 14. When building
its own G.hs capabilities, `0x1ed74` offers G.992.2 only when the mode
word has bit `0x8`, which `0xc2b0` derives from the selected modes. The
bench's Annex A G.dmt word `0x402` lacks it.

The case (`0xc09c`) disables capability 3 unless bit 3 of
`caps + 0x296` is set. It runs `0xbf80` (capabilities 0 and 20) and
`0xbf5c` (6 and 10), and writes word `0x508`: ITU, Lite and bit `0x8`.
Capability 7 stays on, so C-MSG-RA is read in the G.992.1 layout, which
G.992.2 Table 35 shares. Two code paths test the Lite bit (`0xc51c`):

- The R-MSG1 builder sets the trellis bit m17 only outside Lite
  (`0x2dfb2`), even though capability 21 stays on. G.992.2 has no
  trellis coding; Appendix I leaves it to G.994.1 Non-Standard
  Facilities. This conforms.
- In Lite, "Calculate final TEQ" (`0x2ef98`) skips the TEQ solver
  `0x30974` and loads preset taps instead (see "The TEQ solver" below).

R-MSG1 in mode 6, built natively against the bench's G.992.1 C-MSG1,
compared with Table 32/G.992.2:

| Bits | Table 32 | Mode 6 | |
| --- | --- | --- | --- |
| m3–m0 | upstream max bits | 14 | conforms |
| m10, m9 | framing mode, both 1 | 1, 1 | conforms |
| m11 | NTR | 0 | conforms |
| m14–m12 | reserved, 0 | 1, 1, 1 | **deviates** |
| m15 | 1 | 1 | conforms |
| m16 | echo cancelling | 0 | conforms |
| m47–m17 | reserved, 0 | 0 | conforms |

m12–m14 are G.992.1's dual-latency and S = 1/2 bits (Table 10-9), which
the builder writes in every ITU mode. A G.992.2 ATU-C should ignore
reserved bits, so this is unlikely to break a link, but it deviates from
the "reserved bits shall be set to 0b" note. The bench never negotiates
G.992.2, so this deviation isn't counted in the 46 checks above.
`test_operation_mode_6_r_msg1` pins it.

Not checked: the carrier-plan getters (`0x1a59c`, `0x1a5b8`, `0xdbe4`,
`0xdd44`, `0xdc24`) ignore the Lite bit. In mode 6 they return the Annex
A plan, with the receiver range ending at carrier 255. G.992.2 has 128
downstream subcarriers (Table 8). Whether bits would ever be loaded
above 127 depends on the G.992.2 ATU-C's C-B&G and the receiver's
R-B&G, which needs a G.992.2 peer the bench doesn't have.

### The TEQ solver

`0x30974` is the receiver's time-domain equalizer (TEQ) solver. Its one
caller, `0x2ef98`, logs "Calculate final TEQ" and is called once per
training. It first fills a parameter block (`0x2e620`): 32 taps, a
512-sample block, the receive band from the receive-plan getters (38–255
on the Annex A plan), and constants 15 and −8 (−14 on the Annex B plan).
If `0x2871c()` returns 4 it logs "inserting virtual noise for TEQ
calculation" and adjusts 32 noise entries first. Then:

- Outside Lite, `0x30974` allocates two work buffers and computes taps
  from the measured channel in floating point (`0x35f10`, `0x3654c`,
  then `0x307d4`). `0x30a64` follows.
- In Lite (mode word bit `0x100`), it doesn't call the solver. It copies
  one of three preset 32-tap tables, chosen by the estimated downstream
  loop attenuation: the halfword the R-MSG-RA builder (`0x2e062`) clamps
  to 127 and sends in 0.5 dB units. Below 50 (25 dB) it uses `0x40754`,
  below 94 (47 dB) `0x40814`, and otherwise `0x40854`.

Both paths write the 32 taps to the receiver block (`+0x88`) and load
them with `0x186f8`.

Neither G.992.1 nor G.992.2 specifies the TEQ, which is internal to the
receiver, so there's nothing here to check against the standards. The
bench can't run the solver either. `training_medley_irq.py` stubs
`0x2ef98`, with "Calculate final window move" (`0x2ed6c`) and two more,
because the wire's PCM meter stands in for the receiver front end and
there are no time-domain samples to solve from. A watched full run
confirms `0x2ef98` is entered once and returns at once.
`test_teq_solver_is_skipped_in_lite` pins the caller, the Lite branch
and the three tables.

### Peer vendor workarounds

`0x2871c` classifies the ATU-C by vendor, from a record at `0x40694`.
`+0x14` says where the identity came from: 1 for T1.413 (vendor ID at
`+8`, revision at `+0xc`) and 2 for G.994.1 (provider code at `+0`,
revision halfword at `+4`). The code pairs the two kinds of ID:

| Class | G.994.1 provider code | T1.413 vendor ID |
| --- | --- | --- |
| 4 | `ALCB` (Alcatel) | `0x22` |
| 3 | `ANDV` (Analog Devices) | `0x1c` |
| 1 | `ANDV` with revision 0 | `0x1c` with revision 9 |
| 2 | `GSPN` (Globespan) with revision below 2 | `0x46` revision `0x12`, `0x39` revision below 2 |
| 0 | anything else | anything else |

`0x28890` uses the same record for a narrower Globespan check.

The record's setter is `0x28694(field, ...)`, a variadic function: it
pushes r0–r3 before its frame at `0x28696`, so calls target `0x28694`.
Its seven callers:

| Field | Record | Set by |
| --- | --- | --- |
| 0 | `+0` provider code, `+4` version, `+6` byte | `0x30cb0` "+++ TRAINING +++" (vtable `0x968`), from the G.hs vendor ID it logs as "vendor code"/"version code", in ITU modes only |
| 1 | `+8` vendor ID, `+0xc`, `+0x10` | the C-MSG1 handler `0x299a4`, in T1.413: m28–m35 and the m18–m22, m23–m25 fields |
| 2 | `+0x14` source | `0x7b64` (vtable `0xb5c`): 1 on "ANSI_FOUND", 2 on "ITU_HS_FOUND"; "ITU_FR_FOUND" leaves it |
| 3 | `+0x18`, the received power at the line input, capped at 2^32 | `0x31414` in `0x31398`, a callback `0x30cb0` subscribes (pointer at `0x30e9c`) |
| 4 | `+0x1c`, the estimated loop attenuation in whole dB | `0x16322` in `0x161d4`, which the post-C-MSG2 state `0x2b4b0` calls at `0x2b59a` |
| 5 | `+0x24` | `0x2a21e` in the C-MSG2 handler, the upstream rate in kbps (928 on the bench, the link's upstream rate) |

The image initializes the record to provider `ALCB`, vendor `0x22`,
source 0 and `+0x20` = 1. Until field 2 is set, `0x2871c` returns 0
whatever the IDs say.

### The interop restart

Field 3 is the total received power referred to the line input.
`0x19bc4` sums the measured power over the receive carriers ("P_Rx")
and over the transmit carriers ("P_echo"), and logs them with their sum
"P_tot". `0x31398` divides P_tot by 10^(G/10), where G is the analog
receive gain in dB that the gain controller at interface `+0x8c` last
set (`0x7d58`, which logs "Putting analog gain to %i dB"). The result
is in the DSP's own power units, so the threshold of 10^8 has no
absolute meaning without the front end's scaling.

Field 4 is the same downstream loop attenuation the firmware reports.
`0x161d4` computes it in dB as −10·log10 of the measured receive power
(scaled by 2^−30 and by the receive gain step `0x1034c` reads from the
DSP), plus a difference of two values from the object at interface
`+0x10c`. It then adds 14.91 dB, or, depending on a flag at the
channel's `+0xc`, 24.07 dB plus a signed byte at `+0x6a` minus a
channel value. Negative results become 0. It doubles and rounds the
result into the channel's halfword `+0x56`, the 0.5 dB attenuation that
R-MSG-RA and R-MSG2 carry, and passes half of it to the record. So the
arm check's 16–39 is the attenuation from 16 to 39.5 dB.

Fields 3–5 are read only by `0x287c0`. The C-MSG2 handler `0x2a3d8`
("C_MESSAGES2 received completely") calls it once C-MSG2 decodes and
its options check passes. If it returns 1, the handler logs
"Initialization is stopped because of interop issues" and posts event
`0xf` to the startup state machine (`0x114e4`), which restarts
initialization. Three other handlers post the same event. Otherwise
initialization goes on to the next state (`0x2b4b0`). It has three
checks:

| Check | When | Then |
| --- | --- | --- |
| Arm | flag `+0x28` clear, class 1 (older ADI), field 3 above 10^8, field 4 from 16 to 39, field 5 below 400 | set the flag, restart |
| Disarm | flag set, and either the class isn't 1 or field 3 is below 10^8 | clear the flag, restart |
| Globespan once | `+0x20` set (it starts at 1), class 2 and source 1 (a T1.413 Globespan peer), or `+0x2c` nonzero | clear `+0x20`, restart |

The flag is read in three places: `0x30d0a` logs "we are sending less
power in upstream for Cisco ADI interop", and the nominal TX gain
computation `0x195d4` logs "sending less power in upstream for ADI
interop" and divides the gain it passes on to `0xe7d4` by 2.5. So an
older ADI peer gets one restart, and the next attempt transmits less
upstream power, when the loop attenuation is 16 to 39.5 dB, the received
power is high and the upstream rate is below 400 kbps. Nothing I found writes
`+0x2c`; it stays 0 from the image.

The restart itself carries no instructions for the next attempt.
`0x114e4` hands reason `0xf` to `0x2ce24`, which stops the startup
state machine and posts a message of type `0x204` carrying the reason
(`0x13e0c`) to the queue at `0x3fb30`. That queue's other users
(`0x116cc`, `0x5de6`, `0x3bd1a`) only pass messages on, and I found no
code that treats reason `0xf` differently from other stop reasons. What
makes the second attempt differ is the record. Only the setter and the
record's own helpers write it, so nothing clears it between attempts. The one-shot `+0x20` relies on
that, or the Globespan check would restart forever.

That matters for the Globespan restart. In T1.413, the source is set
on "ANSI_FOUND" during the handshake, but the vendor ID only arrives
with C-MSG1. Until then the record holds the previous attempt's ID, or
the image's `0x22`, so on the first T1.413 attempt after boot every
class check before C-MSG1 sees an Alcatel peer (class 4). On the second
attempt the same checks see class 2. That's the point of the restart:
it gives the Globespan workarounds that act before C-MSG1 a chance to
apply. Two of the class-2 sites are such training-time checks:

- `0x31052`, in the training class's method `0x31038` (vtable slot
  `+0x28` at `0x980`), logs "fix for Globespan: do not send complex
  conjugate on tones 32-64". It ends the transmit tone range passed to
  `0x2c000` at 32 instead of the upstream plan's last tone. I haven't
  found what calls that slot, and it doesn't run on the bench.
- `0x30d64`, in `0x30cb0`, waits 100 ms ("interop fix for GSPN: wait
  100 msec to avoid protocol error"). It only checks the class when the
  training object's `+0x24` is 1. The dispatcher sets that flag with
  `0x11428`: 0 on the T1.413 path at `0x2cc56` (after selecting mode 1
  or 3), and 1 at `0x2caa8` (mode 6) and `0x2cc68`. So it never helps
  the T1.413 Globespan peer the restart is for; it can only apply after
  G.994.1.

The same staleness also works against the firmware. A first T1.413
attempt after boot runs any class-4 (Alcatel) workaround that comes
before C-MSG1 against whatever DSLAM is there. A first attempt after a
link to a different vendor uses that vendor's workarounds. This
includes the TEQ virtual noise at `0x2efac`, if the TEQ is solved
before C-MSG1. The bench can't show it because it stubs the TEQ.

On the bench in mode 4 the heuristic runs once and returns 0. Fields 3
and 4 are never set, field 5 is 928 and the class is 0. The bench skips
the call at `0x2b596` (`training_timer.py`) and writes the attenuation
halfword itself. The two measurements can't run anyway: the gain
controller and the power objects they read (interface `+0x8c`, `+0xcc`,
`+0x104`, `+0x10c`) are null on the bench. G.992.1 doesn't define restarting initialization
after C-MSG2 or a lower upstream transmit power for a given peer; the
restart path goes back through the standard startup, so it doesn't
break a message format.

Thirteen call sites act on the class. Those whose purpose shows:

| Site | Class | Effect |
| --- | --- | --- |
| `0x2efac` "Calculate final TEQ" | 4 | adds virtual noise before solving the TEQ |
| `0x8b04` `setTargetMargin` | not 4 | raises the target margin to at least 192 (12 dB) on downstream carriers above 190 |
| `0x7372`, `0x737c` | 3 or 1 | "use elliptic biquad filter for ADI" |
| `0x16e7a`, `0x16e8a` | 3 or 1 | skips a step for ADI |
| `0x2e514` pre-builder coding gain, `0x2e1fe` R-MSG-RA builder | 2 | "CODING GAIN SETTINGS FOR GSI" |
| `0x30d64` | 2 | "interop fix for GSPN: wait 100 msec to avoid protocol error" |
| `0x31052` | 2 | "fix for Globespan: do not send complex conjugate on tones 32-64" |
| `0x287d0`, `0x2880c`, `0x28830` | 1, 2 | inside the record's own helpers |

On the bench, every one of the 440 calls in a full run returns 0. That
isn't because of the bench's zero vendor ID. `0x7b64` never runs, so the
source stays 0, and `0x30cb0` skips the G.hs vendor record because the
bench's checkpoint word at that point (`0x0200`) has no ITU bit. A run
whose CL carried `TSTC` left the record at its image defaults. Only
the setTargetMargin clamp applies. Its first call passes 96 (6 dB, the margin C-MSG1 asked for). It leaves
carriers 38–190 at 96 and sets 191–255 to 192. Forcing class 4 at that
site gives the same rates (7616/928 kbps) and the same 2153 downstream
bits per symbol, with 644 bits rather than 715 on carriers 191–255.

Forcing class 2 at both GSI sites changes R-MSG-RA only in its coding
gain field, which goes from 3.5 dB to 0. The message stays well formed,
and the audit's other R-MSG-RA checks don't change. None of these
workarounds breaks a G.992.1 message format that the bench checks.
They're chipset interop choices the Recommendation doesn't constrain.
The "complex conjugate on tones 32-64" fix (`0x31038`) never runs on
the bench, so I haven't checked what it transmits.
`test_peer_vendor_classes` pins the classifier and the log strings.

`MessageFieldTests` in `test_nokia_conformance.py` pins the mode
word, the operation mode for both annex sets and the T1.413 constant.
No T1.413 text is in `specs/`, so what that standard assigns to m28–m35
is not checked here.

### Bmax and K in R-MSG-RA

10.9.2.8 gives an equality, Bmax = 8 × (K + R/S) + roundup(ncloaded/2) + 4 = Σbi,
when both ends support trellis. The firmware sends Bmax 3010 and K 361
with R 0 and 217 loaded tones. The trellis overhead is 113 bits, so K
implies 2888 + 113 = 3001 bits: 9 fewer than Bmax. The bench ATU-C builds
C-RATES-RA from Bmax and ignores K, so the link is unaffected.

The R-MSG-RA builder (`0x2e1f4`) takes Bmax from the receive channel's
measured bit total (`channel + 0x52`, capped by `0x2f298`). It takes K
from `0x2e48c`, which computes:

    K = floor((Bmax − trellis) / 8) − overhead

`0xc940` subtracts the trellis overhead, ⌈ncloaded/2⌉ + 4, when
capability 21 (trellis) is on. `0xc9a4` adds up the overhead bytes of
both buffers for the framing structure at `caps + 0x21c`. Per `0x15470`,
that is 1 fast and 3 interleaved bytes for framing 0 and 1, 1 and 1 for
framing 2, and 0 and 1 for framing 3, which this link uses. Here that
gives floor(2897 / 8) − 1 = 361.

The 9 bits come from two separate departures:

- **8 bits: K leaves out the overhead byte.** Table 10-15 defines K as
  "KI or KF, as defined in 7.4.1.2". In 7.4.1.2, K counts the fast or
  sync byte (and AEX/LEX with full overhead). In framing 3 (7.4.3.2),
  the interleaved buffer keeps the 7.4.1.2.2 structure, sync byte
  included. The firmware subtracts exactly those bytes, so it reports the
  payload bytes, not K. Even with Bmax 3009, which fits the equality
  exactly at K = 362, `0x2e48c` returns 361.
- **1 bit: Bmax is the raw Σbi.** (3010 − 113) mod 8 = 1, so no integer K
  fits 3010. The firmware doesn't round Bmax down to an achievable total.

`test_r_msg_ra_k_omits_overhead_bytes` in `test_nokia_conformance.py`
runs `0x2e48c` and `0x15470` directly and pins both.

### Pilot gain

This deviation is the one in
[NOKIA-M-SERIES.md](NOKIA-M-SERIES.md#power-redistribution-the-complete-loader),
seen here from the transmitted reply. The firmware sends g64 = 483
(0.94, −0.5 dB). The loaded gains have an RMS of 528.18, the gsync
defined by A.1.2.3.4. `Central.check_down_table` rejects the reply by
default. The audit passes the pilot only when g64 equals the rounded gsync.

The firmware treats the pilot as an idle carrier and never computes
gsync. The idle-tone routine `0x9abc` runs inside the bit loader (it is
called from `0xa4e5`, `0xa525` and `0xa551`). For every tone record with
b = 0 and an active flag (byte 0 = 1), it stores one idle gain at
`0x9b4a` and adds the power change to a running total. On this link the
only such record is index 26 of the list starting at bin 38: the pilot,
bin 64.

The idle gain is `0x90cc(channel, base − step, base)`, with gains in
1/16 dB:

- base `[channel + 0x64]` = 0, step `[channel + 0x68]` = 16 (1 dB), grid
  offset `[channel + 0x6a]` = 8.
- `0x90cc` rounds offset + x up to a multiple of the step, subtracts the
  offset, and clamps the result to about base ± 2.5 dB. The allowed gains
  are 16k − 8: ±0.5, ±1.5 and ±2.5 dB, never 0 dB.
- The target, base − step = −16 (−1 dB), rounds up to −8 (−0.5 dB).
  In Q3.9 that is round(512 × 10^(−0.5/20)) = 483.

So the pilot sits half a dB below unity whatever the loaded gains are.
7.11.1.2 and A.1.2.3.4 require g64 = gsync, here 528.18 (+0.27 dB), so the
gap on this link is −0.78 dB. `test_idle_gain_sets_the_pilot` in
`test_nokia_conformance.py` calls `0x90cc` directly and pins the grid
and the −8.

The standalone loader probe in NOKIA-M-SERIES.md packs a unity pilot
(512) instead. It marks bin 64 inactive and never runs the final
allocator `0x9f14`, which is the only caller of `0x9abc`.

### Upstream carriers 30 and 31

The firmware's R-REVERB1 map covers carriers 7–31, as A.2.4.3.1 requires
from the first carrier up. The bench supplies the first carrier. Its
full-rate TX channel getters cover only 7–29, so the bench normally limits
its C-B&G to 7–29. With that limit, every loaded carrier gets a coefficient.

The probe run removes the limit. The simulated ATU-C measures R-MEDLEY on
carriers 30 and 31 and gives each 14 bits. The firmware's C-MESSAGES2
receiver (`0x2a3d8`) accepts the message: both CRCs pass, nothing is
logged and the backup bank is not used. Its TX rows still end at 29. It
sends R-B&G and prepares both SHOWTIME paths. Its runtime mapper (`0x12298`)
then writes 23 QAM rows for carriers 7–29 and nothing for 30 or 31. That is
317 bits per symbol against the 345 the ATU-C will decode. The firmware
neither transmits the negotiated table nor rejects it, so a real link would
lose upstream framing. The bench's map check stops the run at C-SEGUE3,
before any data symbol.

The 7–29 limit is a pair of constants. The TX channel (`0x31488`, vtable
`0x890`) reports its first and last carriers through `+0x10` (`0x1a59c`)
and `+0x14` (`0x1a5b8`). Each getter returns one of two constants chosen
by `0xc418`, which tests bit `0x200` of the capability mode word. The RX
channel's getters (vtable `0x7e0`) use the same bit:

| Mode word | Plan | TX first–last | RX first–last | Pilot |
| --- | --- | ---: | ---: | ---: |
| `0x402` (bit `0x200` clear, operation mode 4) | Annex A | 7–29 | 38–255 | 64 |
| `0x602` (bit `0x200` set, operation mode 2) | Annex B | 29–48 | 63–255 | 96 |

No capability, C-B&G content or other state widens the Annex A range, and
the C-MESSAGES2 receiver doesn't compare C-B&G with it. The runtime mapper
writes rows only from first to last, so carriers 30 and 31 can never be
transmitted. G.992.1 Annex A allows upstream on carriers up to 31, and
A.2.4.3.1 has the firmware train them in R-REVERB1, so a C-B&G that loads
them is valid.

In native dispatch the firmware is in operation mode 4 (`0x402`), so
these getters already give the Annex A plan. The bench still clears bit
`0x200` around the plan-dependent calls (`_full_rate_annex_a` and the TX
constructor) for its standalone checkpoints, which start from a `0x0200`
template. `test_carrier_plan_getters` in `test_nokia_conformance.py`
pins both rows of the table.

## What the audit cannot judge

- **Timing.** The bench assumes one RTOS tick per DMT symbol. R-REVERB1
  starts 751 symbols after the firmware detects C-PILOT1. That meets the
  128-symbol minimum in 10.5.1 only under the assumption.
- **Analogue requirements.** PSD, power and clipping depend on the
  emulator's software IFFT and level model, not the SACHEM hardware.
- **Bench-supplied values.** Loop attenuation in R-MSG-RA and R-MSG2,
  the first R-REVERB1 carrier, the equalizer and acquisition timing all
  come from the bench.
- **Other images.** Only 2230 slot 1 runs through native dispatch. The
  2210 pilot is covered by the loader tests in NOKIA-M-SERIES.md.

The G.hs vendor ID is all zeros: T.35 country `00` with provider 0. That
is a valid code but identifies no vendor, even when the NS block names
`ALCB`. The text has an inconsistency that the firmware avoids: Table 10-9
puts NTR at R-MSG1 bit 11, but 10.7.6.5 says bit 4. The firmware sets
neither.
