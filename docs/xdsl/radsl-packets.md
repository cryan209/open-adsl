[xDSL wiki](README.md) · [CAP wake-up](radsl-alert.md) · [CAP versus DMT](radsl-lab.md) · [ATM](transport.md)

# Sending a packet through a precoded CAP modem

At 3.4 km the receiver can recover the packet **if it sends its equalizer
coefficients back to the transmitter**. With seed 1, leaving feedback at the
receiver loses the packet. Moving it to the transmitter leaves two wrong bits
in the burst. Reed–Solomon correction then makes the difference between a
lost packet and a valid 1,500-byte AAL5 PDU.

```sh
python3 -m tools.radsl_packets 3000 3400 3500 --retry
python3 -m tools.radsl_packets 3400 --seed 3
python3 -m tools.radsl_packets 3000 --tap 75
python3 -m unittest -v test_radsl_packets
```

[tools/radsl_packets.py](../../tools/radsl_packets.py) runs the link;
[radsl.py](../../radsl.py) handles the wire fields, modulo arithmetic and
error correction. Source: [T1.TR.59, September 1999](https://www.csd.uoc.gr/~hy530/docs/RADSL.pdf),
§§5.2.1–3, 5.3.1.2–3, 5.4.2.1.5.4, Figures 10, 18, 24–25, 62 and 67.
This is a fixed-profile experiment, not a claim of interoperability with a
commercial RADSL card.

## What actually crosses the copper model

1. The [sampled poll and reply](radsl-alert.md) select 680/85 or 340/85
   kbaud. Each end sends a known 1,536-symbol uncoded 16-CAP S5 block on
   its selected clock. The receiver estimates delay and gain, then fits a
   13-tap feed-forward filter and 16 complex feedback coefficients. The
   training data never includes the test packet.
2. The remote sends its estimate of the **downstream** postcursors over
   the **upstream** waveform. The central receiver uses its own decision
   feedback to decode the two-point signal, checks the marker, length,
   checksum and fixed profile, and uses the recovered quantized taps. It
   doesn't get the remote's floating-point array through a side channel.
3. AAL5 segments 1,500 bytes into 32 ATM cells on 0/35. The source supplies
   ten leading idle cells for delineation, then traffic and idle fill. The
   same 3,072-byte ATM stream goes to all four controls. The final check
   requires exactly one reassembled PDU equal to the original, not just a
   count of good headers or corrected codewords.
4. CAP uses implied interleaving, RS(68,64), a locked downstream scrambler,
   and 256-CAP with trellis disabled. Each scrambled byte selects one point
   using the Figure 67 layout. The receiver reverses these steps, finds cell
   boundaries and checks AAL5. `bypass` repeats the packet check on the
   **same decisions** after removing parity but skipping RS correction.

The channel and ideal clocks are as in the [single-carrier experiment](radsl-lab.md):
26 AWG PIC, complex insertion gain, optional midpoint open stub, nominal
−40/−38 dBm/Hz and −140 dBm/Hz white noise. Each burst uses separate
real PCM, known record boundaries and guard intervals. The three CAP
controls replay the same downstream noise samples. A finite burst needn't
have exactly identical energy after modulo reduction.

## What moves from receiver to transmitter?

For a symbol `x[n]` the feed-forward output approximates
`x[n] + Σ p[k] x[n−k] + noise`. The postcursors `p` are the **negatives**
of the weights added by the trained receiver feedback branch. Three controls:

* `ffe`: train a separate linear equalizer without feedback.
* `dfe`: subtract postcursors using previous hard decisions. A wrong point
  can cause another bad decision, even after the original disturbance ends.
* `thp`: transmit `x[n] = wrap(a[n] − Σ p[k] x[n−k])` using the actual
  previous **transmitted** points. Reduce the feed-forward output modulo
  the same interval before slicing. Unlike the receiver, the transmitter
  knows which points it sent. The wrap bounds the signal instead of letting
  an inverse filter grow unchecked.

Figure 18 shows the feedback and modulo operation. The bench wraps each
coordinate into `[−16,16)` in odd-integer constellation units and divides
by `sqrt(170)` for unit mean point energy. The coefficient transfer uses
Figure 67 points A = `(7,7)` and B = `(−7,−7)`, a 128-symbol `AABB` repeat
and `BB` marker, then 110 bytes: **1,010 symbols** total, about 11.88 ms
at 85 kbaud. This is not the separate 256-symbol RS timestamp preamble.

### Explicit conventions, not verified wire format

The report calls Size one word but describes its first eight bits as a
byte count. This codec sends `6b 00`: 107 following data bytes, including
a zero low byte and excluding the checksum. It sends 16-bit big-endian
words, signed taps in units of 1/4096, all real components first, then
imaginary. A is one, B zero. It interprets “two’s complement of a zero
run checksum” as a 16-bit word sum including Size that totals zero after
adding the checksum. The extension uses the tables' bit 7 for uncoded
256-CAP, default short RS both ways, placeholder telemetry, and Class 1
ATM **without the optional framing layer enabled**. No peer-specific size,
coefficient scaling or checksum interpretation has been validated. The
scrambler uses a shared seed of one instead of acquiring lock via S3/S4.

## Why not just call the existing G.dmt encoder?

Equation 22 uses generator roots `α¹…α⁴`. [rs.py](../../rs.py) uses
`α⁰…α³` for four parity bytes, over the same field. Evaluate `C(αx)`
instead of `C(x)`: multiply the coefficient of degree `j` by `αʲ`, use
the existing codec, then undo the scaling. The tests evaluate all four
specified roots independently. Input bytes `00…3f` give `2a e7 7d 80`.

For depth four, parity ends in rows **68, 17, 34, 51** of the four
columns. Thus three columns cross block boundaries. The payload stays in
its original order between parity slots. This finite burst has 48 whole
words, 192 parity bytes and 204 edge-fill bytes, giving 3,468 transmitted
symbols. Raw errors count the entire burst including fill. RS counts are
bytes the decoder reports correcting, not proof of correct delivery.

## Reproducing the crossover

Seed 1, downstream raw bit errors; **bold** means the PDU was recovered.

| Loop / CAP clock | Linear | Receiver feedback | Transmitter precoding | G.dmt control |
|---|---:|---:|---:|---:|
| 3,000 m / 680 | 3,660 | **0** | **0** | **0** |
| 3,400 m / 680 | 6,242 | 5,590 | **2** | **0** |
| 3,500 m / 680 | 5,045 | 12,303 | 23 | **0** |
| 3,500 m / 340, fresh poll | 5,383 | **0** | **0** | **0** |

At 3,400 m the precoded packet arrived for seeds 1–5, versus one out of
five with receiver feedback. At seed 3 all four precoded errors were
corrected but even `bypass` succeeded: damage elsewhere in the burst need
not destroy this PDU. At 3,500 m seed 1, 19 repairs still leave a failed
word. `--retry` excludes 680, repeats negotiation and training with a new
noise realization (seed + 5), and resends. This is a bench retry, not an
ITU retransmission protocol or a prescribed RADSL decision threshold.

`gdmt` uses a fixed 1,536 kbit/s downstream bearer, merged overhead,
48 payload bytes per symbol, R=4, D=4 and S=1. It transmits 68 data
symbols with cyclic prefixes and exterior guards, using the shared
[DMT control](radsl-lab.md) with known channel gain, first differencing
and an eight-bit limit. It skips the comparison if this allocation does
not fit. There is no G.dmt startup or continuous sync train in this test.
The two systems use **different rates and burst lengths**; compare delivery,
not raw counts as if they were BERs. CAP's steady-state RS input budget is
`baud × 8 × 64/68`, or 5.12/2.56 Mbit/s before ATM overhead, not TCP goodput.

The [variable-clock and duplex lab](radsl-clocks.md) adds reverse-direction
precoder exchange, two-way packets and simultaneous payload waveforms.
Remaining gaps include the complete S0–S7 timed sequence, trellis options,
optional framing and continuous clock recovery. No stock modem or DSLAM was used.
