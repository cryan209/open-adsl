[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [HDSL 2B1Q](hdsl-lab.md)

# HDSL with carrierless amplitude/phase modulation

[hdsl_cap.py](../../hdsl_cap.py) sends the same 2,304 kbit/s HDSL core as
[hdsl.py](../../hdsl.py), but through quadrature pulse-shaping filters instead
of mapping dibits to four levels. The receiver gets **real samples**, not a
copy of the transmitter's coordinates. It applies two matched filters and
compares independent point decisions with an eight-state Viterbi decoder.
This is [G.991.1 (10/1998)](https://www.itu.int/rec/T-REC-G.991.1-199810-I/en)
Annex B data mode, not the proprietary CAP RADSL of an ADSL line card.

```sh
python3 hdsl_cap.py --frames
python3 hdsl_cap.py --snr 18 21 24
python3 -m unittest -v test_hdsl_annexes.CAP
```

## Where does the next frame start?

| Per physical line | Two-pair 64-CAP | One-pair 128-CAP |
| --- | ---: | ---: |
| Line kbit/s before trellis coding | 1,168 | 2,320 |
| Input bits per symbol | 5 | 6 |
| kbaud | 233.600 | 386.667 |
| Nominal centre, kHz | 138.30 | 226.33 |
| Frame bits, zero / one / two stuffing pairs | 7006 / 7008 / 7010 | 13918 / 13920 / 13922 |
| Symbols in five nominal frames | 7,008 | 11,600 |

**A nominal 64-CAP frame ends inside a symbol.** Divide 7,008 by five:
1,401 symbols and three bits. The next two bits of that symbol belong to
the following frame. Over five nominal frames the start offsets cycle
through 0, 3, 1, 4, 2 and back to 0. Padding each frame to a symbol boundary
would insert ten spurious bits in 30 ms. With 128-CAP, nominal frames align,
but adding or deleting a stuffing pair breaks alignment there too.

`--frames` concatenates five nominal frames on each line. It runs the locked
scrambler, trellis and pulse filters continuously, and checks the reassembled
core bytes. Both configurations deliver **5/5 cores**. The delayed CRC-6
checks are **8/8** for two lines and **4/4** for one. The last frame has no
successor carrying its CRC. Tests also vary stuffing across frame boundaries.

Unlike [2B1Q](hdsl-lab.md), CAP scrambles **even sync and stuff**. Figure
B.6 feeds the inverted XOR of delays 5 and 23 (LTU) or 18 and 23 (NTU)
back into the register, independent of the input. A single wrong bit at
the descrambler input therefore stays a single wrong bit. That does not
mean an erroneous Viterbi path changes only one bit. Start-up uses a
different, self-synchronizing connection (Figure B.5).

## Why a wrong point need not cost a data bit

Figures B.2–B.4 and §B.5.3.5.1 specify a systematic code. The first two
bits of each group, least significant first, drive the state transition.
The old middle state bit becomes `Z0`; the original bits occupy `Z1` and
above. The receiver keeps the closest point for each of eight low-three-bit
subsets, then finds the least total squared distance along a legal path.
Upper bits can still select the wrong point **within** a subset.

The 64-point diagram is an 8 × 8 square with specific labels, not a generic
Gray mapper. The 128-point diagram staggers alternate rows by two units.
Figure B.3b prints `10` between `9` and `13`; the implementation uses `11`
to preserve the odd-coordinate lattice. The tests compare all 32 transitions
with Figure B.4, plus selected coordinates and mean energies (42 and 170).

Seed 1, 2,000 symbols, white Gaussian sample noise, wrong **input bits**
for independent nearest label / soft sequence decoding:

| Es/N0 | 64-CAP (10,000 bits) | 128-CAP (12,000 bits) |
| ---: | ---: | ---: |
| 18 dB | 550 / 6 | 1,082 / 1,017 |
| 21 dB | 94 / 0 | 425 / 7 |
| 24 dB | 7 / 0 | 68 / 0 |

These are short simulation runs, not BER guarantees. Both decisions use
the same received samples and discard the redundant bit. This is not a
comparison against a separately optimized uncoded modem. Noise variance
per real sample is `mean_symbol_energy / (2 × linear_Es/N0)` for the
unit-energy filters. Equal Es/N0 does not mean equal energy per data bit.

## How carrierless gets into a passband

The two finite filters multiply a root-raised-cosine pulse by cosine and
sine **when the taps are built**. Each symbol scales and adds that same
pair of real pulses into the output, eight samples per symbol. The symbol
clock need not advance a separate carrier phase. With the 15% roll-off of
§B.5.8.4.2, the ideal edges are `centre ± 0.575 × baud`. For 64-CAP that
is 3.98–272.62 kHz, matching Figure B.23. The bench truncates at ±16
symbols. This is not a transmit-mask or absolute power test.

**Limits.** A flat channel permits zero Tomlinson feedback. No training,
coefficient exchange, timing search, hybrid, echo, physical loop or pair
skew is simulated. The endpoints agree on state zero for the trellis,
seed 1 for the locked register, frame boundaries and stuffing counts.
For the 14-bit “double Barker” in Tables B.1–B.2 the bench repeats the
seven Barker signs as bits, and fills stuffing with ones. These conventions
are not verified against a modem. The binary body inherits the
[one-pair CRC interpretation](hdsl-lab.md#the-missing-ten-bits). No E1
application adaptation or identification of crossed CAP pairs is implied;
§B.5.6.5.5 uses `CD` versus `DC` markers during coefficient exchange.
