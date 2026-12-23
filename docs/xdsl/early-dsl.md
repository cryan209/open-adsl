[xDSL wiki](README.md) · [Unusual G.dmt annexes](gdmt-annexes.md) · [Signals](signals.md)

# Early DSL: what did the modem actually transmit?

An old modem might advertise **ANSI T1.413, G.dmt, G.lite and rate adaptation**. Those aren't four competing waveforms. The first three identify specifications; the last describes how the modem chooses a rate. A useful first question about an unfamiliar DSL system is **how many independent signals does the receiver have to equalize?**

Run the [CAP versus DMT copper experiment](radsl-lab.md), inspect the [T1.413 fallback schedule](t1413-lab.md), or compare [two ISDN line codes](isdn-lab.md).

## CAP versus DMT

**CAP** (carrierless amplitude/phase modulation) sends two streams of coordinates through a pair of pulse-shaping filters in quadrature. Their outputs add to form a real passband waveform. “Carrierless” means the filters do the work of placing the signal in its band without a separate carrier multiplication stage. It doesn't mean the spectrum starts at DC. A distortion anywhere in that band can affect the stream of received symbols.

**DMT** (discrete multitone) divides the band into many narrow channels, each with its own constellation. With sufficient channel shortening and cyclic prefix, the receiver can correct each occupied tone with a complex multiplier. A narrow interferer may cost a few tones rather than force the whole band to use a smaller constellation. Both designs can use quadrature coordinates; seeing **QAM** in a chip manual doesn't by itself distinguish them.

Period documents help separate the labels:

- [RFC 2662](https://www.rfc-editor.org/rfc/rfc2662.html) (1999) lists `dmt(2)`, `cap(3)` and `qam(4)` in `AdslLineCodingType`. It separately defines **RADSL** as rate-adaptive ADSL and cites distinct ADSL Forum DMT and CAP management drafts. These are management categories, not a requirement that one modem implement all three codes.
- [RFC 3440](https://www.rfc-editor.org/rfc/rfc3440.html) lists ANSI T1.413 Issue 2 separately from G.992.1 modes, even though both use DMT. The [Nokia M-series documentation](../NOKIA-M-SERIES.md) is a real example of a product listing both. Don't infer the selected standard from a DMT tone plot alone.
- The Nokia D50 exchange shipped a CAP RADSL line card next to its DMT cards. Its [host driver](../../tools/nokia_d50/README.md#cap4-radsl-line-card) steps between 136, 340, 680 and 952 kbaud. It moves on when the required margin is not met and goes back to an earlier rate that did better, and loads transceiver microcode in sets chosen by the chip's own state reports.

## HDSL: compare two line codes on the same service

[ITU-T G.991.1](https://www.itu.int/rec/T-REC-G.991.1/en) (10/1998), §§5.3.2–5.3.7, Annex A and Annex B §B.5.3.5, gives a controlled comparison. Each pair carries traffic in both directions using [echo cancellation](echo-cancellation.md). The service rate is **not** simply the sum of the transceiver bit rates: framing and mapping also take space.

| Service (kbit/s) | Pairs | Line kbit/s per pair | 2B1Q kbaud | Trellis-coded CAP kbaud |
| ---: | ---: | ---: | ---: | ---: |
| 1,544 | 2 | 784 | 392 | — |
| 2,048 | 3 | 784 | 392 | — |
| 2,048 | 2 | 1,168 | 584 | 233.600 (64-CAP) |
| 2,048 | 1 | 2,320 | 1,160 | 386.667 (128-CAP) |

The last row shows why comparing baud alone is misleading. **2B1Q** maps two bits to one of four levels (`00 → −3`, `01 → −1`, `11 → +1`, `10 → +3`). **128-CAP** has seven label bits, but its eight-state trellis encoder adds one redundant bit. That leaves six input bits per symbol: `2,320 / 6 ≈ 386.667 kbaud`. The lower symbol rate does not establish longer reach: constellation spacing, pulse shape and noise matter too. Annex B also specifies Tomlinson precoding to compensate for channel distortion.

HDSL borrowed 2B1Q from the ISDN basic-rate U interface; the [basic-rate frame lab](isdn-lab.md) runs it alongside the older MMS43 code. Try the [2B1Q and DS1 frame lab](hdsl-lab.md) or send the same core through the [sampled 64/128-CAP link](hdsl-cap.md). The 64-CAP transmitter must carry bits across frame boundaries; even its nominal 6 ms frame isn't a whole number of symbols.

**HDSL2** is a separate single-pair specification. [RFC 4319](https://www.rfc-editor.org/rfc/rfc4319.html) manages it alongside [SHDSL](shdsl.md) but distinguishes their pair capabilities. And G.992.1 **SSDSL** is [synchronized DMT](gdmt-annexes.md), not either of these.

## The ISDN neighbour that set the DSL clock

[ITU-T G.961](https://www.itu.int/rec/T-REC-G.961/en) (03/1993) describes several ways to carry basic-access ISDN. The same service does not imply the same noise on a neighbouring pair.

| Appendix | Line signal | Distinctive choice |
| --- | --- | --- |
| I | MMS43, 120 kbaud | Four bits mapped to three ternary symbols |
| II | 2B1Q, 80 kbaud | Two bits per symbol, 160 kbit/s on the wire |
| III | AMI, 320 kbaud during bursts | A 377-bit frame sent in 1.178 ms, repeated every 2.5 ms per direction |
| IV | SU32, 108 kbaud | Three bits mapped to two ternary symbols, with a repeat code |

SU32 exploits a spare symbol pair: three bits have eight values, but two ternary symbols give nine combinations. If the next mapped pair would duplicate the previously transmitted pair, the transmitter sends `00` instead. For example, starting without a previous match, three copies of binary `000` become `−−`, `00`, `−−` (Table IV.1).

Appendix III is the one to look for in ADSL specifications. Its **time-compression multiplexing** alternates the direction of bursts. That changes which transmitter is close to a DSL receiver every cycle. [G.dmt Annexes C, H and I](gdmt-annexes.md) exploit the predictability of that interference.

## G.lite remembered the telephone

[G.992.2](https://www.itu.int/rec/T-REC-G.992.2/en) (06/1999) was designed for splitterless installation. Lifting a handset can change the load presented to the DSL modem. Instead of always starting from scratch, **fast retrain** can select a stored line profile. Sections 12.1.1–12.2 require profiles 0 and 1 and allow up to 16. They store bits and gains per tone, error-correction parameters `R` and `S`, and interleaver depth `D`. The numbers don't prescribe which handset state goes in which slot.

There are recognizable recovery signals: the remote sends tone 20; the central end sends tone 68 plus pilot 64, without cyclic prefix. The specification even discusses loud sound in a headset during a hook change and defines *politeness power cutback* (Tables 29 and 44). A receiver may need to change power as well as reload its bit allocation.

The later splitterless ADSL2 recommendation **[G.992.4](https://www.itu.int/rec/T-REC-G.992.4/en)** (07/2002), §6, limits the **mandatory** transport settings to 1,536/512 kbit/s. Higher rates are explicitly optional, not forbidden.

## VDSL before VDSL2

The [two-carrier QAM experiment](radsl-lab.md#original-vdsl-two-qam-carriers-at-once) sends both bands of one direction through the same real waveform and measures errors separately.

[G.993.1](https://www.itu.int/rec/T-REC-G.993.1/en) has two quite different receiver designs. Annex I §I.2.2.3.2.1 describes QAM with up to **two carriers per direction**, nominal symbol-rate steps of 33.75 kbaud and centre-frequency steps of 16.875 kHz. That's a handful of wide signals, not thousands of DMT tones. [VDSL2](vdsl.md) took the DMT path.

The first-generation DMT path had an unusual option too. **Express swapping** (§§10.6.3.8–9) sends a request to change bits or gains once, with **no acknowledgement message**. The requesting receiver watches the incoming DMT signal at the appointed superframe. If it doesn't see the change, it can retry, send a different command or retrain. The waveform itself confirms the change.

## A LAN on the same phone sockets

A different family of modems used a 7 MHz carrier to send packets between rooms. The [phoneline LAN standards](phoneline-lan.md) explain why one mapping deliberately sent a zero after every data point, and why ADSL designers cared about signals far above the DSL band.

## When DSL was called Ethernet

IEEE 802.3ah-2004 defined two copper Ethernet PHYs based on DSL. [RFC 5066 §1](https://www.rfc-editor.org/rfc/rfc5066.html#section-1) summarizes the single-pair capabilities at a mean bit error rate of 10⁻⁷:

| Ethernet PHY | Technology | At least | Length | Target noise margin |
| --- | --- | ---: | ---: | ---: |
| 2BASE-TL | G.991.2 | 2 Mbit/s | 2,700 m | 5 dB |
| 10PASS-TS | G.993.1 | 10 Mbit/s | 750 m | 6 dB |

These are capability points, not maximum distances. Both allow optional aggregation of multiple pairs. This is different from merely carrying [Ethernet frames over an ATM service](transport.md): here the Ethernet specification reaches down to the copper PHY.

These are historical specifications and calculations, not a list of implemented modems. See the [bench coverage matrix](../../specs/COVERAGE.md).
