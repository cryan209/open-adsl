# G.hs capability bit map

G.hs (ITU-T G.994.1) lets the modem and exchange advertise what they support in `CLR` and `CL`. `MS` selects a mode and its options. This reference maps the **standard information field (S)**, not the preceding message header, revision or vendor ID. Sync rate and DMT bit loading are decided later, during training.

## How to read the bytes

1. Read the `NPar(1)` block: standalone flags, with no child blocks.
2. Read `SPar(1)`: the mode and feature bitmap. Every set parameter bit has a corresponding `Par(2)` block after the bitmap, in octet order, least-significant bit first. Consume even the blocks you do not recognize or the later options will be misaligned.
3. Read each mode's `NPar(2)` options and any `SPar(2)` bits that introduce deeper `NPar(3)` blocks.

ITU bit numbers are 1-based: bit 1 is `0x01`, bit 8 is `0x80`. At level 1, `0x80` ends the `NPar(1)` or `SPar(1)` block. At level 2 it ends the entire `Par(2)` block; `0x40` ends its current sub-block. In the common one-byte, `NPar(2)`-only case, both delimiters are set (`0xC0` before options).

## Standalone flags (`NPar(1)`)

| Mask | Meaning |
| --- | --- |
| `01` | Voiceband V.8; if selected, exit G.hs and start V.8 |
| `02` | Voiceband V.8bis |
| `04` | Fixed silent period; advertised by CL/CLR, requested by MS |
| `08` | G.997.1 top-level flag; defined for further study, kept clear in CL/CLR/MS |
| `10`, `20`, `40` | Reserved |

## Mode and feature bitmap (`SPar(1)`)

Masks are hexadecimal. An octet counts from the start of `SPar(1)`, not the start of the frame. A mask alone is ambiguous without its octet number.

| Octet | `01` | `02` | `04` | `08` | `10` | `20` | `40` |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | G.dmt A | G.dmt B | G.dmt C | G.lite A/B | G.lite C | G.dmt H | G.dmt I |
| 2 | SHDSL A/F | SHDSL B/G | T1E1 trial multicarrier VDSL | T1E1 trial single-carrier VDSL | ETSI multicarrier VDSL | ETSI single-carrier VDSL | Reserved for T1 enhanced SHDSL |
| 3 | ADSL2 A/L | ADSL2 B | ADSL2 I | ADSL2 J | Splitterless ADSL2 A (G.992.4) | Splitterless ADSL2 I (G.992.4) | ADSL2 C |
| 4 | ADSL2+ A | ADSL2+ B | ADSL2+ I | ADSL2 M | ADSL2+ J | 2BASE-TL | 10PASS-TS |
| 5 | ADSL2+ M | VDSL1 / ANSI T1.424 | VDSL1 Annex I / T1E1 TRQ 12 | Variable silence period | ADSL2+ C | VDSL2 | G.fast |
| 6 | G.9711 (MGfast) | Reserved | Reserved | Reserved | Reserved | Reserved | Reserved |

This is the February 2021 base edition's top-level map. The later amendments and each mode's lower-level tables should be consulted when decoding newer or mode-specific features.

## G.dmt options (`NPar(2)`)

| Mask | Annex A | Annex B | Annex C, first octet |
| --- | --- | --- | --- |
| `01` | R-ACK1 training | Same | Same |
| `02` | R-ACK2 training | Same | Same |
| `04` | Reserved | Upstream tones 1–32 | Dual bitmap (DBM); interpret according to the message |
| `08` | STM transport | Same | Same |
| `10` | ATM transport | Same | Same |
| `20` | Clear EOC operations/management | Same | Same |

Annex C can also carry profile bits 1–6 (`01` through `20`) in a second `NPar(2)` octet. Annex A's optional `SPar(2)` can announce sub-channel information (`01`), upstream spectrum bounds (`02`) and downstream spectrum bounds (`04`). The latter are informational in CL/CLR, not negotiated per-tone bit counts. The bench's compact G.dmt encoder uses only the single-octet `NPar(2)` form; this table does not imply that all optional blocks are implemented.

## ADSL2 Annexes A/L and ADSL2+ Annex A

Their top-level selectors are `SPar(1)` octet 3 mask `01` and octet 4 mask `01`, respectively. ADSL2 Annex A and reach-extended Annex L share the selector; the Annex L power-mask parameters have their own child field. Unlike G.dmt, ATM and PTM are not standalone `NPar(2)` flags here.

| `NPar(2)` octet | `01` | `02` | `04` | `08` | `10` | `20` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Network timing reference (NTR) | Short initialization | Diagnostics mode | Reserved | Downstream virtual noise | ADSL2+: time-domain-only downstream spectrum shaping; reserved for ADSL2 A/L |
| 2 | Erasure-decoding reporting | Downstream virtual noise in diagnostics mode | Reserved | Reserved | Reserved | Reserved |

The first three `SPar(2)` octets point to these child blocks. DS and US mean downstream and upstream.

| Octet | `01` | `02` | `04` | `08` | `10` | `20` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | US spectrum bounds | US shaping | DS spectrum bounds | DS shaping | Transmit images above Nyquist | Annex L power masks; reserved for ADSL2+ A |
| 2 | DS overhead rate | US overhead rate | DS transport-function count limits | US transport-function count limits | Reserved | DS virtual-noise breakpoint count |
| 3 | DS STM #0 | US STM #0 | DS ATM #0 | US ATM #0 | DS PTM #0 | US PTM #0 |

For example, `0C` in **octet 3 of `SPar(2)`** points to both ATM #0 blocks. That is not the same as putting `0C` in `NPar(2)` or reusing G.dmt's `10` ATM mask. Later `SPar(2)` octets describe latency paths and additional transport or PHY features; use the corresponding annex tables rather than applying the Annex A/L rows to every mode.

For a downstream path 0 example, [decode `2e 38 0f 10 00 60`](nz-training.md). This child of G.992.5 Annex A `SPar(2)` octet 4 bit 1 advertises a rate limit, minimum S, optional depth 224 and the larger interleaver. This isn't a full handshake message. [The NZ automode bench](nz-automode.md) carries it in a segmented CLR, negotiates with CL and MR/MS, and hands the decoded constraints to sampled ADSL2+ initialization.

## VDSL2 (`G.993.2`)

VDSL2 is `SPar(1)` octet 5 mask `20`. If it's the only mode listed, the bitmap is `00 00 00 00 A0`. Profile, band limits and vectoring are separate children of the VDSL2 block, not independent bits alongside G.dmt or ADSL2+.

| `NPar(2)` octet | `01` | `02` | `04` | `08` | `10` | `20` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | All-digital mode | DS virtual noise | Line probing | Loop diagnostics | US0 spectrum shaping | Equalized-FEXT upstream power backoff |
| 2 | DS vectoring-friendly operation | Alternative electrical-length estimate | Full vectoring-friendly operation | Pilot length multiple of four for full friendly mode | US frequency-domain pilot sequence for full friendly mode | DS showtime adaptive virtual noise (SAVN) |

| `SPar(2)` octet | `01` | `02` | `04` | `08` | `10` | `20` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Profiles | US bands | DS bands | RFI bands | Initial IDFT size | Cyclic extension lengths |
| 2 | Annex A US0 | Annex B US0 | Annex C US0 | G.993.5 vectoring parameters | G.998.4 extensions | Long-reach VDSL2 support |
| 3 | LR US bounds | LR US shaping | LR DS bounds | LR DS shaping | LR transmit images above Nyquist | LR DS IDFT sample-zero offset |
| 4 | LR US IDFT sample-zero offset | Annex N US0 | Reserved | Reserved | Reserved | Reserved |

The **Profiles** child is an `NPar(3)` bitmap, with the same six payload bits per octet:

| Octet | `01` | `02` | `04` | `08` | `10` | `20` |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 8a | 8b | 8c | 8d | 12a | 12b |
| 2 | 17a | 30a | 35b | Reserved | Reserved | Reserved |

So a profile field of `00 43` advertises 17a and 30a; `00 44` advertises 35b. Here the profile block ends with `40`, not `C0`, when more children follow. The `G.993.5` child is distinct from the standalone flags for **vectoring-friendly** operation: a friendly line is not necessarily itself vectored.

**35b has a separate transform-size extension.** The `04` in Profiles octet 2 means 35b. It does not set the transform size. That lives in the Initial IDFT Size child (`SPar(2)` octet 1 mask `10`): the child's low four bits hold the base exponent `n` (`2N = 2ⁿ`, `n = 6…13`), and mask `10` **inside that child** flags the extended size for 35b. These are two different uses of `10` at different levels. See Table 11.68.5. The current bench decoder accepts the base exponent only; the 17a example below does not exercise the extension.

## Worked bytes

These are **S-field slices from the bench format**, not complete wire frames:

| S field | Decode |
| --- | --- |
| `84 81 D3` | CL/CLR: silent-period capability; G.dmt Annex A; R-ACK1 or R-ACK2 and ATM |
| `80 81 D1` | MS: no standalone selection; G.dmt Annex A with R-ACK1 and ATM |
| `80 81 D2` | MS: no standalone selection; G.dmt Annex A with R-ACK2 and ATM |
| `84 83 D3 D3` | CL/CLR: G.dmt A and B, with separate options bytes in that order |

For `D3`, strip `C0`: the remaining `13` is `01 + 02 + 10` in hex. `R-ACK1` and `R-ACK2` here are training choices; `ACK(1)` and `ACK(2)` are G.hs message types, not option bits.

The [VDSL2 bench](../../ghs_vdsl2.py) emits this MS S field for **17a**, with mandatory cyclic extension lengths only and Annex B US0 disabled:

```text
80 | 00 00 00 00 A0 | 40 | 01 42 | 00 41 | 00 C0
```

- `80`: no standalone level-one feature selected.
- `00 00 00 00 A0`: VDSL2 only.
- `40`: empty VDSL2 `NPar(2)`, followed by `SPar(2)`.
- `01 42`: profile and Annex B US0 children present.
- `00 41`: select 17a; another child follows.
- `00 C0`: US0 disabled; end of the last child and of the enclosing `Par(2)` block.

## References

- [ITU-T G.994.1 (02/2021)](https://www.itu.int/rec/T-REC-G.994.1-202102-I): §9.2 and Figure 8 for parsing, §9.4 Tables 10–11.0.5 for level 1, and Tables 11.1–11.6 for G.dmt A/B/C options.
- In the same edition: §9.4.15 Tables 11.29–11.30 for ADSL2 A/L, §9.4.22 Tables 11.43–11.44 for ADSL2+ A, and §9.4.34 Tables 11.67–11.68.1.1 for VDSL2 options and profiles.
- [Open ADSL encoder and decoder](../../ghs_negotiation.py) and [PCM startup walkthrough](../../STARTUP.md#pcm-driven-startup).
