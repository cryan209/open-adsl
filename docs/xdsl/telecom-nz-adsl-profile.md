[xDSL wiki](README.md) · [Early JetStream](new-zealand-adsl.md) · [Chorus DLM](chorus-nz.md) · [ADSL2 speed limits](speed-limits.md)

# What did Telecom NZ's “Unlimited” ADSL profile actually allow?

Telecom NZ published a named multi-ADSL DSLAM profile, **`TNZ_MM_Unlimited_NM12dB_interleaved`**, in [PTC 273, 26 November 2012](https://web.archive.org/web/20190125035003id_/http://www.telepermit.co.nz/PTC273_Nov_26_2012.pdf), §4, p. 8. This is the default **for modem testing**. It doesn't tell us which ports ran it commercially, how long they kept it, or which options a particular line card negotiated.

## Same name, different limits in 2007 and 2012

[PTC 273, 20 April 2007](https://web.archive.org/web/20100602093806id_/http://www.telepermit.co.nz/PTC273_2007.pdf), §§3–4, pp. 8–9, already has that exact name, the same rates, 12 dB targets and INP 2. It retained earlier PTC 270 approvals as *Restricted Telepermits* for plain ADSL. Two differences matter:

| Edition | Maximum delay down/up | Reach-extended mode |
| --- | ---: | --- |
| April 2007 | 16 / 16 ms | L Mode 1 |
| November 2012 | 8 / 8 ms | L Mode 2 |

The 2007 table actually prints ordinary PSDs of **−40 upstream / −38 downstream** and reach-extended **−37 upstream / −32.9 downstream**. This looks transposed relative to 2012. Also, the 2007 §6.2.2.4 Mode 1 *limit* is −32.9 dBm/Hz through 103.5 kHz, not a nominal setting. Rather than silently correcting the old table and calling it a measured spectrum, `--delay 16` changes **only the delay ceiling**, retaining the same launch model and showing both Annex L modes.

```sh
python3 -m tools.nz_adsl 500 3000 5000 --delay 16
python3 -m tools.nz_adsl 500 3000 5000 --delay 8
```

At 3 km ADSL2+ has **4,480 kbit/s gross** in either run. The 16 ms case fits `L=1120, N=140, D=64` for 3,957 kbit/s net; the 8 ms search chooses `L=1024, N=128, D=32` for 3,573. At 500 m the selected 22,202 kbit/s path needs only 5 ms, so changing the ceiling has **no effect**. A maximum delay isn't a fixed wait. The later [Chorus UBA ordering options](nz-uba.md) weren't simply these two test profiles relabelled HIGH and LOW.

## The 2012 settings on the test port

| Setting | Downstream | Upstream |
| --- | ---: | ---: |
| Minimum / planned / maximum, kbit/s | 32 / 16,000 / 24,000 | 32 / 600 / 1,200 |
| Minimum / target / maximum margin, dB | 0 / 12 / Inf (51.1) | 0 / 12 / Inf (51.1) |
| Maximum interleaving delay | 8 ms | 8 ms |
| Minimum impulse noise protection | 2 symbols | 2 symbols |
| Maximum aggregate power | 20.4 dBm | 12 dBm |
| Maximum nominal PSD, ordinary ADSL/2/2+ | −40 dBm/Hz | −38 dBm/Hz |
| Maximum nominal PSD, reach extended | −37 dBm/Hz | −32.9 dBm/Hz |

The test used the default central-office mask, no cabinet mask, no configured RFI bands or carrier masking, and upstream power backoff disabled. Don't transplant that into a [cabinet coexistence model](power-backoff.md). The planned rate isn't the minimum, and “Unlimited” doesn't mean the maximum fields are absent.

The port allowed T1.413 Issue 2, G.992.1 Annex A, G.992.3 Annex A, **G.992.3 Annex L Mode 2**, and G.992.5 Annex A. Section 6.5 calls for advertising supported modes in G.994.1 CLR and leaving mode selection to the DSLAM. Section 6.6 instead compares a modem's average downstream speed over two tests against 60% of a reference modem's two-test average. Neither establishes a 16 Mbit/s subscriber guarantee. [The automode experiment](nz-automode.md) sends a multi-mode CLR and lets the simulated central end choose via G.hs transaction B.

## Why the reach mode lost upload frequencies

[Telepermit's 27 November 2012 notice](https://web.archive.org/web/20160402122502id_/http://www.telepermit.co.nz/news.html) gives the reason for **Mode 1 → Mode 2**: reducing mutual interference with Basic Rate ISDN. This isn't [Annex M](adsl.md) and doesn't put ISDN on the customer's POTS pair. The two split-band [Annex L modes](reach-extended.md) use the same downstream passband. The upstream upper edge changes from **103.5 to 60.375 kHz**.

PTC 273 §6.2 gives a −29.4 dBm/Hz upstream **limit** at 25.875 and 60.375 kHz. Section 4's −32.9 is the nominal setting, 3.5 dB lower. Even that setting over eight full 4.3125 kHz bins gives `−32.9 + 10 log10(34500) = 12.48 dBm`. The bench reduces it to **−33.38 dBm/Hz** to respect the separate 12 dBm aggregate setting. This is a passband calculation, not the PTC analyser test with its specified resolution bandwidths and filters. The `L1` comparison uses the ITU Mode 1 template and the same ATP ceiling.

## How fast can you go while protecting two symbols?

Run from the repository root:

```sh
python3 -m tools.nz_adsl 500 --basic-depths
python3 -m tools.nz_adsl 500
python3 -m tools.nz_adsl 500 --large
```

[The experiment](../../tools/nz_adsl.py) gives all three ADSL2+ cases the same **28,680 kbit/s gross** short-loop budget. It then asks for a single conventional Reed–Solomon path meeting the rate limits, ≥2 symbols of protection without erasure decoding and ≤8 ms of nominal delay. No G.INP. The selected configurations are examples, not global maxima.

| Downstream capability | ITU reference, kbit/s | Bench net, kbit/s | L bits/symbol | N bytes | Depth D | T | Delay | INP |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Depths through 64 | 7,104 | 7,158.86 | 2,048 | 128 | 64 | 7 | 8 ms | 2.00 |
| Optional depths, 16,002-byte bound | 22,244 | 22,201.73 | 7,168 | 71 | 224 | 45 | 5 ms | 2.00 |
| Optional depths, 24,000-byte bound | 24,703 | 23,999.89 | 7,132 | 101 | 224 | 32 | 7 ms | 2.01 |

The ITU column is [G.992.5 (01/2009)](https://www.itu.int/rec/T-REC-G.992.5-200901-I/en) Annex K Tables K.3a, K.3c and K.3d, row 8 ms, column INP 2. These are configuration references under their own assumptions, **not measured rates or universal ceilings**. For instance, the first row has 8,192 kbit/s gross, of which 1,024 is parity. Subtract 64 kbit/s overhead and get 7,104. Our overhead is only 9.14 kbit/s there. The last bench row enforces Telecom's 24,000 kbit/s cap. A rate in kbit/s and an interleaver capability in bytes happen to have the same number.

### The arithmetic behind the difference

With `R` parity octets per `N`-octet codeword, [G.992.3](https://www.itu.int/rec/T-REC-G.992.3-200904-I/en) Table 7-7 gives:

```text
S = 8N/L                          symbols per codeword
INP_no_erasure = S D R/(2N) = 4RD/L
delay_ms = ceil(S D/4) = ceil(2ND/L)
```

For `R = 16`, INP ≥2 requires `L ≤ 32D`. At depth 64, even infinite SNR can't push this path above 2,048 bits per data symbol. Meanwhile delay ≤8 requires `ND ≤ 4L`. Together they imply `N ≤ 128`: at least one eighth of each word is parity.

At depth 224 the memory condition becomes decisive. `(N−1)(D−1)` is **15,610** for N=71 but **22,300** for N=101. The second word carries 85 rather than 55 non-parity octets for the same 16 parity octets. Both lengths are coprime to 224. G.992.5 §7.10 Table 7-18's *24000 bytes interleaver size* capability permits the second combination. [pmstc.py](../../pmstc.py) requires explicit `interleaver_24k=True` to validate it on ADSL2+ downstream; this doesn't negotiate the capability or change the modem defaults.

[Run these three configurations through sampled initialization](nz-training.md) to see the six capability bytes, R-PARAMS, bit maps and PPPoA delivery. The same experiment shows why a marginal long-loop configuration can pass the INP calculation but fail a two-symbol burst at some byte alignments.

### Actually damage the data

```sh
python3 -m unittest test_nz_adsl.TelecomProfile.test_two_consecutive_symbols
```

[The test](../../test_nz_adsl.py) passes 180 symbols through the repository's real PMS-TC transmitter and receiver. Starting at data symbol 40 it flips **every bit** for two or three consecutive symbols, then compares the received bearer bytes with the corresponding transmitted prefix. This is a digital error injection at the interleaver output, not a sampled voltage impulse or hardware test.

| N, depth 224 | Two symbols: octets corrected | Received bytes matching sent prefix | Three symbols: uncorrectable words |
| --- | ---: | ---: | ---: |
| 71 | 1,792 | 112,759 of 112,759 | 208 |
| 101 | 1,783 | 116,237 of 116,237 | 212 |

Both two-symbol runs passed the overhead CRC checks. Both three-symbol runs corrupted payload and failed a CRC check. The third symbol exceeds the guarantee; that doesn't mean every possible three-symbol disturbance will cause a failure.

## Why a long line might choose an older mode

```sh
python3 -m tools.nz_adsl 3000 5000 6000
python3 -m tools.nz_adsl 3000 --margin 6
```

Selected framed down/up kbit/s, rounded, at the **12 dB** test target:

| 26 AWG PIC | ADSL2+ | ADSL2 | Annex L Mode 1 (comparison only) | Annex L Mode 2 |
| --- | ---: | ---: | ---: | ---: |
| 3 km | 3,573 / 1,199 | 4,128 / 1,199 | 3,573 / 874 | 3,573 / 329 |
| 5 km | 290 / 734 | 442 / 734 | 569 / 566 | 569 / 241 |

The flat ADSL2+ launch has to spread 20.4 dBm over 479 candidate tones, giving **−42.75 dBm/Hz** instead of ADSL2's −40. At long distances its extra octave contributes little. Annex L concentrates power below 552 kHz. At 5 km the narrower NZ mode buys downstream capacity compared with ordinary ADSL2, but loses considerably more upstream. Reducing the target margin from 12 to 6 dB at 3 km changes ADSL2+ downstream from 3,573 to 5,019 kbit/s in this model. Neither comparison recovers Telecom's automode thresholds.

**Bench limits:** −140 dBm/Hz white noise, no neighbours or taps, split bands, tone 64 reserved, one-bit loading allowed, no trellis gain, no reallocation of unused-tone power. The search fixes `M=1`, `R=16`, `SEQ=22`, message minimum 6 kbit/s and varies depth, word size, bits and overhead spacing. It checks both directions independently. `no witness` at 6 km means this restricted search found no qualifying configuration, not that training is impossible. A usable line needs both directions, handshake and training. See [loop reach](loop-reach.md) for separate sampled trials.
