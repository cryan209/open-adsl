[xDSL wiki](README.md) · [ADSL reach](loop-reach.md) · [Echo cancellation](echo-cancellation.md)

# SHDSL: symmetric data on a single pair

**Single-pair high-speed digital subscriber line** (SHDSL, G.991.2) sends the same payload rate in both directions at once. A 2,048 kbit/s SHDSL connection carries 2,048 kbit/s **each way**, not 1,024 each way. The network endpoint is the STU-C and the remote endpoint the STU-R.

Unlike ADSL over POTS, SHDSL doesn't reserve a voice band for a telephone behind an analogue splitter. It uses a dedicated pair. Voice can still travel inside the digital service. And unlike a pair of one-way circuits, a single pair carries both directions using echo cancellation.

**Try it:** the [SHDSL symbol lab](shdsl-lab.md) sends the filter settings, encodes six-millisecond frames and compares 16- and 32-TCPAM on a noisy synthetic channel.

## More like V.34 or ADSL?

| | Duplex V.34 | G.dmt ADSL | SHDSL |
| --- | --- | --- | --- |
| What the mapper chooses | A complex QAM point | Many QAM points, one per loaded tone | One real amplitude level per symbol |
| How directions coexist | Echo cancellation | Split or partially overlapping bands | Echo cancellation |
| Adapting to the line | Carrier, symbol rate, equalization and precoding | Per-tone bits and gains | Line rate, spectrum, equalization and precoding |
| Sharing with an analogue call on the pair | Uses the voice channel | Possible over POTS | No analogue splitter mode |

SHDSL uses **trellis-coded pulse amplitude modulation** (TC-PAM). The 16-TCPAM mapper has 16 levels but takes only **three information bits per symbol**. The convolutional encoder supplies a fourth bit that constrains which sequences are valid. With 32-TCPAM the corresponding numbers are four information bits and one redundant bit. These are mapper levels, not necessarily 16 or 32 discrete voltages on an oscilloscope after precoding and pulse shaping.

## Rates and the missing 8 kbit/s

These are single-pair payload rates from the December 2003 edition of G.991.2, including its optional Region 1 Annex F. They're not guarantees that a specific product supports every increment. Later amendments and regional profiles need their own checks.

| Encoding and scope | Payload range (kbit/s) | Symbol rate (kbaud), for payload `R` in kbit/s |
| --- | ---: | ---: |
| Base 16-TCPAM | 192–2,312 | `(R + 8) / 3` |
| Annex F extended 16-TCPAM | 2,320–3,840 | `(R + 8) / 3` |
| Annex F 32-TCPAM | 768–5,696 | `(R + 8) / 4` |

Where does the eight come from? In the synchronous framing example, **48 overhead bits every 6 ms** give 8,000 bit/s. For a 2,048 kbit/s payload:

```text
2,048,000 × 0.006 = 12,288 payload bits per frame
12,288 + 48       = 12,336 information bits with framing
12,336 / 3        =  4,112 symbols per frame at 16-TCPAM
12,336 / 4        =  3,084 symbols per frame at 32-TCPAM
```

That's **685.33 versus 514 kbaud** for the same payload. The denser alphabet needs 25% fewer symbols per second, but distinguishing closer levels at a given power demands a cleaner signal. At the Annex F maximum, `(5,696 + 8) / 4 = 1,426 kbaud`. The payload is still 5.696 Mbit/s **in each direction**.

## A second connection to V.34: the receiver programs the far transmitter

An echo canceller subtracts a model of **my own** signal at my receiver. A channel **precoder** changes what **the other modem** sends to me so that consecutive symbols interfere less after travelling through the cable.

* [V.34 (02/1998)](https://www.itu.int/rec/T-REC-V.34-199802-I/en) §9.6 describes three complex precoding coefficients supplied by the receiver in Phase 4.
* G.991.2 §§6.1.3 and 7.2.1.2 specify **128–180 real coefficients**, each a signed 22-bit value with 17 fractional bits. The activation messages `Tc` and `Tr` carry them. At 180 coefficients that's 3,960 bits of filter parameters. Unused coefficient positions are zero-filled.

The SHDSL precoder uses a modulo operation to keep its output in `−1 ≤ y < 1`. For example, an intermediate value of `1.25` becomes `−0.75` by subtracting two. Clipping it at `1` would lose the distinction between many possible inputs. The filter lengths above don't directly compare performance: the symbol rates and signals differ.

SHDSL can also use an optional line probe called **PMMS** (Power Measurement Modulation Session). G.994.1 negotiates probe choices, the modems send uncoded 2-PAM probes, and another handshake exchanges results. Seeing two handshakes can be intentional rather than a failed first attempt.

## How far does SHDSL go?

The standard gives a better answer than a single distance. G.991.2 Annex B Table B.1 specifies **electrical loss** for noise model A and gives *illustrative* cable lengths to produce it. Here are two of the test topologies from Figure B.1. Both use 135 Ω measurement terminations.

| Symmetric payload | Required loss at test frequency | Loop 2: PE04 | Loop 5: mostly PE08 |
| --- | --- | ---: | ---: |
| 384 kbit/s | 43 dB at 150 kHz | 4.106 km | 11.064 km |
| 768 kbit/s | 29 dB at 150 kHz | 2.773 km | 7.153 km |
| 1,024 kbit/s | 25.5 dB at 150 kHz | 2.439 km | 6.174 km |
| 2,048 kbit/s, symmetric PSD | 17.5 dB at 200 kHz | 1.558 km | 3.285 km |
| 2,304 kbit/s, symmetric PSD | 15.5 dB at 200 kHz | 1.381 km | 2.789 km |

Loop 2 is uniform 0.4 mm polyethylene-insulated cable. Loop 5 has a thick 0.8 mm centre section with 100 m of PVC04 at each end. **11.064 km is a test-loop example, not a universal maximum.** Don't compare these noise-loaded test points directly with the [white-noise-only ADSL experiment](loop-reach.md). Another subtlety: Annex B's *asymmetric PSD* rows describe different transmit spectra, not different user rates.

## More pairs versus more distance

* **M-pair operation** puts up to four pairs in parallel in this edition. Four pairs each delivering 2.048 Mbit/s give 8.192 Mbit/s each way. That buys capacity, not four times the range.
* **Regenerators** put active equipment in series. An SHDSL regenerator terminates one segment and creates a new one. Annex D's management addressing supports eight regenerators per span, i.e. nine segments. This doesn't promise nine times the distance at arbitrary rates; §D.3 sets separate symbol-rate conditions.

**Source and scope:** [ITU-T G.991.2 (12/2003)](https://www.itu.int/rec/T-REC-G.991.2-200312-I/en), §§5–8, Annexes A, B, D and F; [catalogue with amendments](https://www.itu.int/rec/T-REC-G.991.2/en). The [symbol bench](../../shdsl.py) covers a single-pair subset, not complete activation or a physical copper link. The DMT bit loader cannot predict TC-PAM performance.
