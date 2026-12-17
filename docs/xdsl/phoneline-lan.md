[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [Copper loops](loop-reach.md)

# When the telephone wiring was also the LAN

Why would a 1.104 MHz ADSL receiver care about a signal **above 4 MHz**? [G.992.1 Appendix III](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en) warns that home networking signals can alias into the downstream band. It even asks splitter designers to consider the impedance of the **telephone** port above 4 MHz. The wires behind that port might carry a local network between rooms as well as telephone calls.

## The 7 MHz example

Consider a receiver sampling directly at 2.208 million real samples/s, with inadequate filtering before sampling. A sinusoid at 7 MHz and a sinusoid at 376 kHz give identical samples at this rate, for matching amplitude and phase:

```text
7,000 kHz − 3 × 2,208 kHz = 376 kHz
376 / 4.3125 = 87.19 tone spacings
```

That's close to downstream tone 87, **not** a signal the receiver can remove by simply discarding bins above the ADSL band. The following checks the alias numerically:

```python
from math import cos, tau

fs = 2_208_000
def sample(f, n):
    return cos(tau * f * n / fs + 0.3)

assert max(abs(sample(7_000_000, n) - sample(376_000, n))
           for n in range(512)) < 1e-10
```

This is a single-frequency illustration. A modulated signal occupies a band, and the LAN standard actually calls for a notch around 7 MHz. Don't diagnose a home network from a single dip near tone 87. Real receivers may oversample, filter and decimate. Rejection has to happen **before the step that folds the two frequencies together**. Appendix III allows an external filter, one in the modem, or one in the splitter.

## Finding the right edition

The ITU reused the G.989 numbers for optical networking. For the copper documents, follow the **2001** entries. The ITU catalogues record their renumbering on 27 May 2005 without technical changes:

| Original | Later number | What to look for |
| --- | --- | --- |
| [G.989.1 (02/2001)](https://www.itu.int/rec/T-REC-G.989.1-200102-S/en) | [G.9951](https://www.itu.int/rec/T-REC-G.9951/en) | Spectrum, frame envelope, sharing the wire |
| [G.989.2 (11/2001)](https://www.itu.int/rec/T-REC-G.989.2-200111-S/en) | [G.9952](https://www.itu.int/rec/T-REC-G.9952/en) | QAM, payload encoding, per-packet rate adaptation |

This is a **shared local network**, not a faster DSL access link to the exchange. The 2001 payload specification lists 4–32 Mbit/s physical payload rates and describes nominal effective throughput comparable to 10BASE-T. It explicitly lists coexistence with POTS, V.90/V.92, ISDN and G.lite.

## Why send a zero after every QAM point?

G.989.2 §§5.2–5.2.4 specify a 7 MHz carrier locked to a 4 million interval/s QAM clock. There are two ways to use those intervals:

```text
2D mapping:    A  B  C  D  E  F  G  H
4D mapping:    A  0  B  0  C  0  D  0
```

Here `0` is a zero-amplitude input to the transmit filter, not necessarily a silent interval on the wire. At six bits per data point, 2D carries 24 Mbit/s and 4D carries 12 Mbit/s. The transmitter **must not narrow the filter** for the lower rate.

Why keep the bandwidth? Inserting zeros gives a discrete-time spectrum `Y(ω) = X(2ω)`: two copies fit in one frequency period. The wide filter preserves frequency redundancy, which the recommendation calls **FDQAM**. A deep null caused by [a branch in the wiring](loop-reach.md) may damage one copy more than the other. Compare [DMT](signals.md), which can instead assign fewer bits to the affected tones.

## Collisions were resolved with signals on the wire

G.989.1 §§8.3–8.4 define a distributed CSMA/CD protocol. After a collision, stations don't just start independent random timers. Three 32 µs signalling slots appear before the ordinary priority slots. Each contender picks one and sends a short signal made from 32 preamble symbols and eight end-of-frame symbols. Even idle stations listen to track the queue.

Suppose three stations of the same priority choose `S0`, `S2`, `S2`. The first heard no earlier signal and can compete immediately. The other two heard `S0` and move back. Once the first succeeds, the other two may collide again: the slots establish an order, not unique identities. Higher-priority traffic can pre-empt the process.

## What the later tests reveal about real houses

[G.9954 (01/2007)](https://www.itu.int/rec/T-REC-G.9954-200701-I/en) goes beyond a fixed attenuation and noise floor. Two phoneline receiver tests illustrate what a modem has to survive:

| Disturbance | Test and acceptance criterion |
| --- | --- |
| Someone picks up and replaces a handset (§6.9.4.5) | Switch a 330 pF termination on a branch between connected and open once per second. With −140 dBm/Hz white noise at 16 Mbaud and three bits/symbol, at most five errors in 3,000 frames of 1,518 octets. |
| The phone rings (§6.9.4.6) | Repeated two seconds on, four seconds off at 20 Hz. At 4 Mbaud and three bits/symbol, at most 0.1% frame errors over 100,000 maximum-MTU UDP frames. |

Even an **unplugged power supply** doesn't remove the device's electrical load from the phone line. Table 6-16's mode B impedance limits apply powered, in low power and unpowered. The accompanying note urges impedance well above the minimum for ADSL2+ compatibility up to 2.2 MHz.

## A notch can protect a radio, not the modem

G.989.1 §5 explains that the 4, 7 and 10 MHz notches reduce radiation into amateur radio bands. [First-generation VDSL](https://www.itu.int/rec/T-REC-G.993.1/en) makes the distinction especially clear:

- **Egress** (§6.2.4): the modem must be capable of reducing maximum transmit spectral density below −80 dBm/Hz in selected amateur bands, including 7.0–7.3 MHz.
- **Ingress** (§§14.2.4–14.2.5): the receiver faces separate interference models for relatively steady AM broadcast carriers and highly variable single-sideband amateur signals. The latter model uses speech-weighted noise. A signal picked up similarly by both conductors can become a differential disturbance through imbalance.

A gap in a [bits-per-tone plot](line-stats.md) could therefore reflect a deliberate transmit restriction, incoming interference or a wiring null. Check the band plan, transmitted spectrum and channel/noise diagnostics before assigning a cause.

The alias example is a sampling calculation, not a recording. The test limits above belong to the cited LAN equipment, not to an ADSL modem or the Open ADSL simulator.
