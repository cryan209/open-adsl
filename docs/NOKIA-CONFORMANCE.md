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

46 checks: 42 conform and 4 deviate. The R-MSG1 reserved bits come from how the bench sets the firmware's operation mode, not from its G.992.1 path; see below.

| Clause | Rule | Result |
| --- | --- | --- |
| G.992.1 Table 10-9 Note 2 | R-MSG1 reserved bits are zero | **Deviates** as run. Bits 29 and 33 are set by the firmware's T1.413 branch, which the bench selects. |
| G.992.1 10.9.2.8 | Bmax = 8(K + R/S) + roundup(ncloaded/2) + 4 with trellis | **Deviates.** Bmax 3010, but K 361, R 0, 217 tones give 3001. |
| G.992.1 10.9.14, A.1.2.3.4 | R-B&G pilot g64 = gsync | **Deviates.** g64 is 483 against an RMS of 528.18 (−0.78 dB). |
| G.992.1 10.8.13, A.2.4.3.1 | C-B&G bits on every trained carrier are transmitted | **Deviates.** The firmware accepts 14 bits on carriers 30 and 31 but maps only 7–29: 317 of 345 bits per symbol. |
| G.994.1 9–11, Tables 5–13 | CLR and MS structure, reserved points, silent period, MS ⊆ CLR ∩ CL, empty MS | Conforms |
| G.994.1 9.5 | NS block: Belgium (`0f 00`), provider `ALCB` | Conforms |
| G.992.1 10.7.4–10.7.7 | R-RATES1 copies C-RATES1 upstream fields; prefix, FS(LS2), both CRCs, m15, Nupmax 14 | Conforms |
| G.992.1 10.9.2–10.9.11 | R-MSG-RA, R-RATES-RA, R-MSG2, R-RATES2: CRCs, reserved bits, patterns, offered option, margin | Conforms |
| G.992.1 7.8–7.10, 10.9.14 | R-B&G: CRC, bi in {0, 2..15}, gi 0 or 0.19–1.33, b64 = 0, Σbi ≤ Bmax | Conforms |
| G.992.1 A.1.2.3.4 (should) | Loaded gi within 2.5 dB of gsync | Conforms |
| G.992.1 A.2.2, A.3.5, A.2.4.3.1 | PRU per (A-5)/(A-6), Table 7-13 points, no gain scaling, carriers from the first to 31 | Conforms |

### R-MSG1 reserved bits

The firmware's R-MSG1 is `0e f6 02 20 02 00` (m0 first). Its defined
fields are consistent: Nupmax 14, framing structure 3, m15 = 1, trellis,
S = 1/2 and dual latency both ways. Bits 29 and 33 are reserved in
Table 10-9, and neither corrigendum changes that table. The bench's R-MSG1
decoder never reads reserved bits, so the simulated ATU-C accepted the
message.

The bits come from the builder at `0x2ddb4`, which has two layouts. It
calls `isITU` (`0xc454`, bit `0x400` of the capability mode word at
`caps + 0x220`):

- ITU: set m15 and leave m18–m47 zero, as Table 10-9 requires.
- Not ITU, the T1.413 layout: m15 depends on capability 18, two 5-bit
  fields from getters indexed by operation mode go to m18–m22 and
  m23–m27, and the constant `0x22` from `0xc5e8` goes to m28–m35. The
  constant puts its two set bits at m29 and m33.

The bench writes the mode word as `0x0200` directly and never sets the
ITU bit, so the builder takes the T1.413 branch. On the firmware's own
path, the G.hs result handler (`0x1f0e4`) calls `0xc2b0` and `0xc660`.
With G.dmt selected these set the word to `0x0602` and operation mode to
2, which makes `isITU` true. Running the whole link with those two calls
gives R-MSG1 `0e f6 00 00 00 00`: no reserved bits set. That run also
loses trellis (m17), because in ITU mode capability 21 reads its
negotiated slot (`+8`/`+0xc`, written by `0xbde4`), which the bench's
separate G.hs emulation never fills. So the deviation shows how the
bench configures the firmware, not what it sends after a real G.992.1
handshake. Fixing it means feeding the G.hs result into those slots.
`Msg1ReservedBitsTests` in `test_nokia_conformance.py` pins the branch
choice, the constant and the mode switch.

No T1.413 text is in `specs/`, so what that standard assigns to
m28–m35 is not checked here.

### Bmax and K in R-MSG-RA

10.9.2.8 gives an equality, Bmax = 8 × (K + R/S) + roundup(ncloaded/2) + 4 = Σbi,
when both ends support trellis. The firmware reports Bmax as the measured
bit total (3010). Its K of 361 is not the value that satisfies the equation.
With 217 loaded tones, the trellis overhead is 113 bits, so Bmax − 113 would
have to be a multiple of eight. It is not. The bench ATU-C builds C-RATES-RA
from Bmax and ignores K, so the link is unaffected. K implies 3001 bits,
9 fewer than Bmax.

### Pilot gain

This deviation is the one in
[NOKIA-M-SERIES.md](NOKIA-M-SERIES.md#power-redistribution-the-complete-loader),
seen here from the transmitted reply. In this run the idle-tone routine
gives the pilot 483 (0.94). The loaded gains have an RMS of 528.18, the gsync
defined by A.1.2.3.4. `Central.check_down_table` rejects the reply by
default. The audit passes the pilot only when g64 equals the rounded gsync.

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
