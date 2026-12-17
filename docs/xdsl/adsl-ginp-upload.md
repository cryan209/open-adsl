[xDSL wiki](README.md) · [ADSL G.INP](adsl-ginp.md) · [Return-channel decoding](adsl-rrc-lab.md) · [Sampled downstream](adsl-ginp-waveform.md)

# How much upload capacity does downstream G.INP cost?

**The return word occupies 96 kbit/s. The upload tradeoff depends on the tone map.** In this sampled ADSL2+ experiment a fixed map gave up exactly 96 kbit/s of ATM capacity. Reducing the bits per feedback tone cost more when the other tones stayed capped. We could get that capacity back by loading the other tones more heavily, but then a weaker impulse damaged the upload.

[tools/adsl_ginp_upload.py](../../tools/adsl_ginp_upload.py) puts the return word and an actual AAL5 upload in the **same upstream FFT window**. It also runs the [downstream retry experiment](adsl-ginp-waveform.md), so a badly decoded return word can cost downstream packets. These are controlled comparisons, not negotiated rates or hardware measurements.

```sh
python3 -m tools.adsl_ginp_upload
python3 -m tools.adsl_ginp_upload --hold-rate --up-mv 100
python3 -m tools.adsl_ginp_upload --up-mv 850 --up-offset 250
python3 -m tools.adsl_ginp_upload --up-mv 850 --up-offset 250 --check-history
```

## Where the bits go

[G.998.4 §9.3](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) maps the retransmission return channel (RRC) first, then the latency paths. In this bench the low 24 bits of the mapping integer contain the protected return word, least significant bit first. The remaining bits carry the coded upload. **First in the bit stream needn't mean lowest in frequency.** An explicit tone ordering puts feedback on either the lowest (`low`) or highest (`high`) upstream tones, then maps the upload on the remaining tones in ascending order. All 25 tones, 7–31, are active.

The benchmark caps each ordinary tone at 12 bits, even though the measured quiet-line SNR permits 15. It rounds the total down to whole bytes by reducing tone 19 when needed. The control without RRC therefore has `25 × 12 − 4 = 296` bits per data symbol. The `low12` case uses the *same* widths, but spends 24 bits on feedback instead of upload. At 4,000 data symbols/s the difference is 96 kbit/s. The 48 kbit/s information rate in [Table 9-2](adsl-ginp.md) isn't a second charge.

| Feedback bits/tone | Tones for RRC | Coded upload bits/symbol | Coded upload kbit/s | ATM kbit/s | Loss vs control kbit/s |
| ---: | ---: | ---: | ---: | ---: | ---: |
| None | 0 | 296 | 1,184 | 1,120 | 0 |
| 12 | 2 | 272 | 1,088 | 1,024 | 96 |
| 8 | 3 | 264 | 1,056 | 992 | 128 |
| 6 | 4 | 248 | 992 | 928 | 192 |
| 4 | 6 | 224 | 896 | 832 | 288 |
| 2 | 12 | 152 | 608 | 544 | 576 |

The last row does **not** mean G.INP requires 576 kbit/s. Twelve tones that could carry 12 bits each now carry only two each. That's an additional 120 unused bits per symbol, or 480 kbit/s, on top of the 96 kbit/s return word. This is the price of one deliberately conservative allocation under a fixed cap.

The upload uses **eight RS parity bytes per four data symbols**, costing 64 kbit/s across all maps. At 272 upload bits/symbol that's RS(136,128). `ATM kbit/s` includes cell headers, not just application data. The upload uses 88-byte packets: two cells per packet with the AAL5 trailer and no padding. With a continuous supply of these packets, 1,024 kbit/s of ATM capacity could carry `1024 × 88/106 ≈ 850` kbit/s of packet bytes before losses. The finite experiment scores nine whole packets and fills the remainder with idle-cell bytes. It doesn't claim a measured sustained throughput.

## Hold upload capacity fixed instead

`--hold-rate` targets the same 272 coded upload bits per frame for every feedback map. With six feedback bits per tone, four tones carry the RRC, leaving 21 for upload. Twenty carry 13 bits and one carries 12. With four feedback bits per tone the remaining 19 upload tones need six at 15 bits and thirteen at 14. The two-bit feedback option is omitted: even `13 × 15 = 195` can't reach the target.

Now inject [Test Impulse 2](impulse-tests.md) at 100 mV in upstream symbols 32 and 33, 200 samples into each FFT window. Leave the default 50 mV downstream Test Impulse 1 at symbol 20. Seed 1:

| Map | ATM kbit/s | Upload bit errors before RS | Upload packets | RRC bit errors | Downstream packets |
| --- | ---: | ---: | ---: | ---: | ---: |
| low12 | 1,024 | 0 | 9/9 | 0 | 10/10 |
| low8 | 1,024 | 7 | 8/9 | 0 | 10/10 |
| high8 | 1,024 | 0 | 9/9 | 0 | 10/10 |
| low6 | 1,024 | 34 | 7/9 | 0 | 10/10 |
| low4 | 1,024 | 67 | 8/9 | 0 | 10/10 |

Across seeds 1–5, `low12` delivered 9/9 and `low6` delivered 7/9 every time. The latter saw 32–40 wrong upload bits. **All feedback was clean in both cases.** Moving bits into denser upload constellations protected the nominal rate, not the packets. Both impulses hit the same RS word. Which cells and packet boundaries they damage matters more than the raw bit count alone.

## More return errors, better downstream delivery

At 850 mV and offset 250, the [false-ACK example](adsl-rrc-lab.md) still works with all the upstream data tones active. This is a selected stress case, not an estimate of how often a line experiences such noise.

| RRC tones | Raw RRC errors | Decoded reports for the failed attempt | Downstream | Upload, seed 1 |
| --- | ---: | --- | ---: | ---: |
| 7–8 | 14 | Two false ACKs | 8/10 | 8/9 |
| 30–31 | 20 | Two erasures | 10/10 | 8/9 |

The **per-tone widths are identical**; only the mapping order changes. The high-frequency placement produced *more* wrong bits but no credible ACK. The exchange retried on silence. Both downstream outcomes held for seeds 1–5. Enabling `--check-history` also recovered 10/10 with tones 7–8 by rejecting the implausible ACKs. Neither placement is universally better: the damage depends on the waveform, phase and transmitted constellation points.

## What the simulator counts

- Both streams go through one upstream QAM mapper, real waveform, local impulse injection, equalized FFT and hard demapper. Downstream and upstream still use separate sampled paths, without echo, clipping or coupled analogue noise.
- The upload always spans data symbols **12–43**, eight RS words. A later downstream retry doesn't extend that scoring window. Extra feedback symbols use zero-filled upload labels. The `none` row is an upstream-only control, not a working retransmission mode without feedback.
- The upload uses a continuous PMS scrambler, no ATM payload scrambling (§7.1), known cell alignment, HEC checks and AAL5 reassembly. After a failed RS decode the receiver passes through damaged systematic bytes. Delivery requires a valid AAL5 CRC and original bytes in order. There is **no upstream retransmission**.
- The fixed framing omits negotiated overhead, trellis coding, interleaving, rate adaptation and full initialization. The rates use the long-term data-frame cadence; the 32-symbol sample is not a full superframe. Tests are in [test_adsl_ginp_upload.py](../../test_adsl_ginp_upload.py).
