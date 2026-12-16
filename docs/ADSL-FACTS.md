# Interesting ADSL facts

A field guide to G.dmt (ITU-T G.992.1 Annex A), with V.34 as the point of
comparison. The [startup notes](../STARTUP.md) cover the implementation. For
hardware pitfalls and capture plans, see the [bench notes](ADSL-BENCH-NOTES.md).

Duplex V.34 and G.dmt also share a trick: [subtracting the local transmitter's echo](xdsl/echo-cancellation.md) lets both ends send on the same frequencies at the same time.

## One ADSL tone really does look like a little QAM modem

Both V.34 and one G.dmt tone send a point with two coordinates: in-phase
(I) and quadrature (Q). Distance from the origin gives amplitude; angle
gives phase. On a 4-bit G.dmt tone there are 16 possible points.

![Ideal I/Q points: a 16-point G.dmt example next to V.34's full 1664-point reference grid](figures/qam-constellation-adsl-vs-v34.png)

The figure deliberately contrasts a small ADSL example with the full
V.34 reference grid, not two equivalent rates. V.34 can also operate
near the low end:

| Example | Data bits per symbol | Available QAM points |
| --- | ---: | ---: |
| G.dmt tone loaded with 4 bits, uncoded mapping | 4 mapped bits | 16 |
| V.34 at 9,600 bps and 2,400 baud | 4 on average | 24 minimum / 28 expanded |
| V.34 at 9,600 bps and 3,000 baud | 3.2 on average | 16 |

V.34's trellis coding and shaping mean the number of plotted points is
not a direct measure of user bits per symbol. Its 1,664-point grid is a
reference set; each mode picks a subset.

## 4,000 data symbols/s isn't 4.3125 kHz

- **4.3125 kHz** is the spacing between tones, and the inverse of the
  useful FFT window. For example, bin 100 is at 431.25 kHz. Annex A bin
  64 is the downstream pilot at 276 kHz, not a payload tone.
- **246.38 µs** is one downstream symbol slot: (512 useful samples + 32
  prefix samples) ÷ 2.208 MS/s. That is about **4,058.82 slots/s**.
- **4,000** is the number of data symbols per second after reserving
  one of every 69 slots for a sync symbol. A superframe is 17 ms.

The cyclic prefix copies the end of the current symbol to its front. If the
effective channel impulse response fits in the guard interval and the FFT
window is aligned, echoes can be handled as a complex gain per tone rather
than spilling over as interference from another symbol. V.34 instead sends
a pulse-shaped stream on one carrier and equalizes that stream.

![Illustrative baseband traces: V.34 overlaps pulse-shaped symbols; a G.dmt tone holds one I/Q value for each block](figures/adsl-tone-vs-v34.png)

## The 15-bit tone is a dense cross, not a bigger V.34 circle

At 15 mapped bits, an uncoded G.dmt tone has 32,768 possible points.
Picture a 192 × 192 lattice with a 32 × 32 square removed from each corner:
36,864 − 4,096 = 32,768. At 4,000 data symbols/s this is **60 kbps gross
on that tone**, before any framing or error-correction overhead. It is a
ceiling for a well-behaved tone, not a promise about every tone or a real loop.
For the same average power, packing more points in puts them closer together,
so the receiver needs better SNR to tell them apart.

## What the trellis actually buys

A single noisy point may be closer to the wrong dot. Trellis coding restricts
how point pairs may follow one another, based on the encoder's current state.
Instead of deciding each point independently, a Viterbi decoder scores legal
paths and picks the one that best fits the received samples. Redundancy is
built into the allowed choices. **16-state** refers to the encoder's memory,
not the number of points.

- **V.34:** A 4D pair is two consecutive 2D symbols on the same carrier.
  It supports 16-, 32- and 64-state trellises and uses shell mapping.
- **G.dmt:** With optional 16-state Wei trellis coding, a 4D pair is two
  tones in one DMT symbol, paired in bit-loading order. They do not have to
  be neighbours in frequency. Reed–Solomon and interleaving are separate
  layers; turning off trellis does not remove either from the design.

## Reading a real bit-loading plot

- **A single interferer need not spoil the whole link.** In the bench
  regression, adding interference at bin 100 dropped that tone from
  three bits to zero, while the other tones' initial allocations held.
  Under a fixed total-rate target, the final allocation can redistribute
  bits. The full simulated exchange still agreed on both bit-and-gain
  tables. Run `python3 -m unittest -v test_gdmt_channel` to reproduce the test.
- **Zero bits does not always mean silence.** In Annex A, downstream bin
  64 is an active pilot but carries no data bits. Read the pilot and bit
  allocation separately when looking at a stock modem's per-tone dump.

## Bit swapping can change the tone map without changing the rate

MEDLEY is a known test pattern sent during training. It lets the receiver
measure the condition of each tone before the modems agree on bits and gains.
A **bit swap** happens later, while the link is in Showtime. If a narrowband
interferer turns up after sync, the receiver can ask to give a noisy tone
fewer bits and move those bits to healthier tones, keeping the total rate
fixed. If there is not enough headroom elsewhere, a bit swap alone cannot
save the rate.

Two details worth testing in an implementation:

- One-bit loading is not allowed in G.dmt. A tone going from two bits to
  zero (or back) uses an extended request to cross that gap in one change.
- The transmitter acknowledges with a superframe counter. Both ends
  switch at frame zero of the **following** superframe. Applying a swap
  immediately on receipt would leave them decoding with different tone
  maps. The adjust-and-retry protocol is specified in G.992.1 §11.2.

This is not ADSL2's **seamless rate adaptation** (SRA), which can change
the data rate without retraining when supported. A different rate chosen
on the next G.dmt retrain is not SRA either.

## Use three plots to tell loss from noise

| Plot | What it measures | What to look for |
| --- | --- | --- |
| Hlog | Channel magnitude in dB vs. frequency | A dip suggests the signal itself is being attenuated in that band. |
| QLN | Quiet-line noise power spectral density, typically in dBm/Hz | A peak suggests extra noise is arriving in that band. |
| SNR per tone | Signal-to-noise ratio at the receiver | A hole can come from either loss or noise; compare against the other plots. |
| Bits per tone | The actual negotiated loading | Shows where capacity was used. A zero can also be a pilot, a mask, or an unused frequency. |

These clues are not diagnoses. A snapshot may miss intermittent noise, and
channel/noise estimates may come from training or a diagnostic run rather
than updating alongside live SNR. In particular, do not assume a modem
forced to base G.dmt will expose Hlog or QLN: capture the negotiated mode,
direction and whichever measurements the modem actually reports.
[go-dsl](https://github.com/janh/go-dsl) can collect these on supported gear.

## Interleaving buys protection against bursts, at a delay cost

A short impulse can corrupt several adjacent bytes on the wire.
Interleaving spreads those bytes across multiple Reed–Solomon codewords
after deinterleaving, so each codeword may see few enough errors to fix.
The tradeoff is buffering delay. G.dmt defines fast and interleaved paths;
**fast** does not in itself mean **no** Reed–Solomon parity. Record the delay
and both corrected and uncorrected error counts when comparing profiles.
A rising corrected count can mean the protection is working, not that
payload was lost. See G.992.1 §§7.4 and 7.6.

## A line rate is not an IP speed test

In an ATM-mode ADSL profile, each 53-byte cell has 48 bytes available to
the adaptation layer. Then AAL5 adds an 8-byte trailer and pads to a cell
boundary. For example, 1,500 bytes handed directly to AAL5, with no other
encapsulation, take 32 cells (1,696 bytes on the ATM stream). It is normal
for measured IP throughput to be below the modem's reported bearer rate.
Similarly, DSL sync alone does not prove that ATM, PPP or IP data works.

## References

- [ITU-T G.992.1 (G.dmt)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en):
  §§7.6–7.12 for framing-related coding, constellation mapping and DMT;
  §§10.6.6 and 10.7.8 for MEDLEY; §11.2 for bit swaps; Annex A for the pilot.
- [ITU-T V.34](https://www.itu.int/rec/T-REC-V.34-199802-I/en):
  §9, Figure 5 and Table 10 for the reference constellation and mode sizes.
- [ITU-T G.992.3 (ADSL2)](https://www.itu.int/rec/T-REC-G.992.3-200207-S/en):
  on-line reconfiguration (bit swapping and SRA).
- [ITU-T G.997.1, April 2009](https://www.itu.int/rec/T-REC-G.997.1-200904-S/en):
  physical-layer diagnostics and parameter support tables.
- [RFC 2684](https://www.rfc-editor.org/rfc/rfc2684.html): ATM cell and AAL5
  overhead.
