[xDSL wiki](README.md) · [Early DSL and competing line codes](early-dsl.md) · [HDSL 2B1Q](hdsl-lab.md)

# ISDN basic-rate frame lab

[g961.py](../../g961.py) builds and checks the two line systems most often
used for the ISDN basic-rate U interface. These are
[G.961 (03/93)](https://www.itu.int/rec/T-REC-G.961-199303-I/en) Appendix I
(MMS43, a ternary code) and Appendix II (2B1Q, a four-level code). Both carry
the same 144 kbit/s of 2B+D user data: two 64 kbit/s B channels and one
16 kbit/s D channel. They differ in how they add framing and maintenance.
The lab works on aligned, integer line symbols, one frame or multiframe per
call. It has no analogue front end, echo canceller, activation or call
control.

```sh
python3 g961.py
python3 -m unittest -v test_early_modes.BasicRate
```

## Two ways to carry 144 kbit/s

`multiplex` packs equal-duration B1, B2 and D streams into 18-bit slots: eight
B1 bits, eight B2 bits, then two D bits. Four slots carry one D byte, so
every group is 72 bits (nine bytes). `demultiplex` reverses it. Both line
systems frame the result differently:

| Per direction | MMS43 (Appendix I) | 2B1Q (Appendix II) |
| --- | ---: | ---: |
| Symbol rate | 120 kbaud, ternary | 80 kbaud, quaternary |
| Frame | 120 symbols, 1 ms | 120 symbols, 1.5 ms |
| 2B+D per frame | 108 symbols, 144 bits | 108 symbols, 216 bits |
| Frame word | 11 symbols at the end | 9 symbols at the start |
| Maintenance (CL) | 1 symbol per frame, 1 kbit/s | 6 M bits per frame, 4 kbit/s |
| Multiframe | none | 8 frames, 12 ms |
| Error check | line-code violations | CRC-12, delayed one multiframe |

The two Python classes have different call sizes. `MMS43.encode` takes 18
bytes (one 1 ms frame). `TwoB1Q.encode` takes 216 bytes (one 12 ms
multiframe) and eight six-bit M fields. Both scramble 2B+D with the
23rd-order polynomial of §§I.9 and II.9: `1 ⊕ x⁻⁵ ⊕ x⁻²³` from the LT
(exchange end) and `1 ⊕ x⁻¹⁸ ⊕ x⁻²³` from the NT1 (customer end). The
frame word is never scrambled.

`python3 g961.py` sends 216 bytes each way through both systems:

```text
LT MMS43: 1440 trits, offset=17, intact=True
LT 2B1Q: 960 quats, intact=True, delayed CRC=True
```

The NT1 lines match. `offset=17` is the aligner finding the frame start
behind 17 leading zero symbols.

### 128 versus 144 kbit/s

In 12 ms the B channels together transport 192 bytes (128 kbit/s). D adds
24 bytes, bringing the aggregate to 144 kbit/s. When interpreting **IDSL**
rates, distinguish the capacity of the U interface from which channels
carry subscriber data. This example transports all three transparently;
it doesn't model a particular IDSL access server or packet adaptation.

```python
from g961 import multiplex, demultiplex, TwoB1Q, MMS43
channels = bytes(range(96)), bytes(range(96, 192)), bytes(range(24))
data = multiplex(*channels)
assert len(data) == 216
wire = TwoB1Q().encode(data)
assert len(wire) == 960
assert demultiplex(TwoB1Q().decode(wire).data) == channels
tx, rx = MMS43(), MMS43()
frames = [tx.encode(data[i:i+18]) for i in range(0, 216, 18)]
assert demultiplex(b''.join(rx.decode(f).data for f in frames)) == channels
```

## MMS43: four bits in three ternary symbols

Figure I.1 maps each four-bit nibble to three symbols of `+`, `0` or `–`
using one of four alphabets, S1 to S4. Nibbles with a zero-sum word use the
same word in every alphabet. The others pick a positive word in the low
alphabets and a negative one in the high alphabets, and each row names the
alphabet for the next nibble. This bounds the running sum of the line, which
keeps it free of DC. `mms(nibble, state)` returns the word and the next
alphabet. The encoder starts in S1 and carries the alphabet across frames.
The tests check every nibble in every alphabet against the inverse table,
including `+++` (1100 in S1, next S4) and `---` (1001 in S4, next S1).

Three ternary symbols have 27 values and the code uses 26 of them. The 27th,
`000`, is decoded as 0000 (Figure I.1 note), so `INVERSE` has 27 entries.

**Errors show up as code violations.** The receiver decodes each word,
re-encodes the nibble in its own alphabet and counts any mismatch.
`TernaryFrame.violations` is that count. Overwriting three symbols of a
valid frame with zeros produces at least one violation. There is no CRC in
this appendix. §I.8.3 has the NT1 report an errored frame to the LT by
setting one CL symbol to `+`; the lab carries the CL trit but doesn't
generate that report.

The LT frame word is `+++–––+––+–` and the NT1 word is `–+––+–––+++`
(§I.4). `align` implements only the acquisition half of §I.5: it returns
the first position where four frame words sit exactly 120 symbols apart.
Three frames are not enough. Loss of alignment (60 to 200 misplaced frames)
is not modelled.

## 2B1Q: a 12 ms multiframe and a delayed CRC

Each 1.5 ms frame starts with the nine-quat frame word
`+3 +3 –3 –3 –3 +3 –3 +3 +3`. The first frame of a multiframe sends it
inverted, which marks the multiframe boundary in both directions (§§II.4,
II.6). The 216 scrambled data bits follow as 108 quats, then the six M bits
as three quats.

The CRC uses `x¹² ⊕ x¹¹ ⊕ x³ ⊕ x² ⊕ x ⊕ 1` (§II.8.3.1.2). It covers the
2B+D bits and the M4 bit of every frame, and nothing else (§II.8.3.1.3).
The result goes into M5 and M6 of frames 3 to 8 of the **next**
multiframe. So a receiver learns whether a multiframe was damaged one
multiframe after receiving it. `Multiframe.previous_ok` is `None` for the
first multiframe, then `True` or `False`.

The tests pin down details that are easy to get wrong:

- **Where the data enters.** Figure II.4 shifts data into register cell 1,
  with feedback from cell 12, and clocks no extra zeros at the end.
  `crc12([1] + [0]*11)` is `0x800`, and one more zero gives `0x80f`.
- **Only M4 counts.** Flipping each M bit of frame 1 in turn changes the
  CRC only for M4.
- **One flipped quat.** Inverting one data quat corrupts that multiframe's
  data. Its own `previous_ok` is still `True`, because that refers to the
  multiframe before. The next multiframe reports `False`, and the one after
  is `True` again.

The caller supplies the M fields. The lab inserts the CRC bits and leaves
the rest as given: the EOC, ACT, DEA, FEBE and other overhead bits of
Figure II.3 are not generated or interpreted.

**Limits.** No activation sequence, SIG states, loopbacks or timers. No
analogue levels, pulse masks or echo cancellation. The NT1's frame offset
(60 symbols in both appendices) isn't modelled, and neither are clock
tolerances or regenerators. Appendices III and IV and Annex A are not
covered.
