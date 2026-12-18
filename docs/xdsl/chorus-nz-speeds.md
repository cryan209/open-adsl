[xDSL wiki](README.md) · [Chorus history and sources](chorus-nz.md) · [Speed limits](speed-limits.md) · [Power backoff](power-backoff.md)

# Why did some NZ lines get faster in both directions on 998?

**The old upload limit and the old upload capacity were different numbers.** Suppose a line could carry 42 Mbit/s upstream but was limited to 10. Give some of its upload frequencies to download and it might still carry 22. Remove the limit at the same time and the customer sees 10 → 22. A line that could only carry 9 had nothing to gain from lifting the limit.

[Chorus's May 2015 modem tests](https://web.archive.org/web/20180216002330id_/https://sp.chorus.co.nz/product-update/increasing-our-vdsl-coverage-and-speed-band-plan-change-update) reported this split between short and long loops. The operator published the distances and qualitative results, not the following numbers. These are **simulations** using [tools/nz_dslam.py](../../tools/nz_dslam.py) on 26 AWG PIC copper, not a reconstruction of the two line cards.

## Same three distances, two interference conditions

Run from the repository root:

```sh
python3 -m tools.nz_dslam 100 800 1000 --nz
python3 -m tools.nz_dslam 100 800 1000 --nz --neighbours 10 --explain
```

All rates below are Mbit/s. The first two rate columns show **framed bearer capacity down/up** before service limits. Only the final column applies the old upload restriction: `min(old upload, 10) → new upload`. This models the effect, not where Chorus enforced it. Neither side assumes a download cap.

| Loop | Other pairs | Profile | 997 capacity | 998 capacity | Upload with change of limit |
| ---: | ---: | --- | ---: | ---: | ---: |
| 100 m | 10 | 17a | 40.75/42.32 | 60.75/22.33 | **10 → 22.33** |
| 100 m | 10 | 8b | 34.54/21.55 | 45.03/9.65 | 10 → 9.65 |
| 800 m | 0 | 8b | 41.46/18.31 | 48.42/10.62 | **10 → 10.62** |
| 800 m | 10 | 8b | 21.67/8.89 | 24.51/5.82 | **8.89 → 5.82** |
| 1,000 m | 10 | 8b | 16.86/6.93 | 19.25/4.55 | 6.93 → 4.55 |

Even at the same 800 m, changing only the interference changes the sign of the upload result. At 100 m, 17a/998 can still use the 8.5–12 MHz upstream band; 8b/998 can't. That explains the difference between the first two rows. The simulated upload losses need not match the size of Chorus's reported losses.

## Where did the extra download come from?

```sh
python3 -m tools.nz_dslam 300 800 1500 --explain
```

This control fixes VDSL2 power density at −57 dBm/Hz in **both directions**. It removes the effect of changing power on shared tones. For 17a, every candidate tone belongs to exactly one direction before and after. With reciprocal loss and identical noise the combined gross rate must stay constant. Here is the change in **downstream bits per data symbol** from the [four strips that changed hands](chorus-nz.md#what-moved-on-the-copper):

| MHz | Tone indices | 300 m | 800 m | 1,500 m |
| --- | --- | ---: | ---: | ---: |
| 3.000–3.750 | 696–869 | +2,610 | +1,532 | 0 |
| 5.100–5.200 | 1183–1205 | −345 | −138 | 0 |
| 7.050–8.500 | 1635–1971 | +4,794 | +648 | 0 |
| 14.000–17.664 | 3247–4095 | +9,336 | 0 | 0 |
| **Gross download change** | | **+65.32 Mbit/s** | **+8.14 Mbit/s** | **0** |

At 800 m, `--explain` reports `+2180 −138 +0`: new tones, removed tones, then the change on shared tones. Multiply the net 2,042 by `4000 × 256/257` data symbols/s. Gross down/up goes from **41.89/18.90 to 50.03/10.76**. The widest transferred strip contributes nothing here: copper loss rises with frequency and distance. At 1,500 m even the 3 MHz strip is unusable in this control. On 8b the plan-specific upper limits also change the set of tones, so the conservation argument needn't hold.

## Why can 8b beat 17a?

```sh
python3 -m tools.nz_dslam 800 --aggregate --framed
```

At 800 m with no neighbours on 998, equal density gives **50.03 Mbit/s gross downstream on both profiles**. The extra 17a tones are too weak to help. With `--aggregate`, the tool instead spreads the profile's total power uniformly across all candidate tones, including those that ultimately load zero bits. G.993.2 Table 6-1 allows 20.5 dBm downstream for 8b versus 14.5 for 17a. With 1,603 versus 2,916 tones, the density advantage for 8b is `6 + 10 log10(2916/1603) ≈ 8.60 dB`. Gross rates become **65.37 vs 51.12**; framed rates **61.18 vs 47.83**. This flat-power control can exceed individual spectral limits. It is not a recommended transmit spectrum.

`--nz` uses a third model: the in-band B7-9 and B8-11 limits from [G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en), Tables B.4, B.5, B.6A and B.7A. It interpolates within each band, uses the simulation template 3.5 dB below the limit (§B.4), then reduces all tones equally in dB if total power exceeds the profile ceiling. On the same pair that yields **48.42 vs 39.64** framed. Actual [UPBO/DPBO](power-backoff.md), notches, transmit filtering, local interference rules and firmware can all change the result. The templates aren't measured NZ launch spectra or a compliance test.

## ADSL, margin and qualification

```sh
python3 -m tools.nz_dslam 800 --nz --neighbours 10 --margin 12 9 6 --up-margin 9
```

Hold upstream margin fixed while relaxing downstream protection, one example of independent controls available to [diagnosis-driven DLM](chorus-nz.md#two-generations-of-control). These are separate training budgets, **not** a simulation of its decisions.

| Downstream target | G.dmt | ADSL2+ | 8b/998 | 17a/998 |
| ---: | ---: | ---: | ---: | ---: |
| 12 dB | 6.18/1.12 | 10.64/1.31 | 14.36/4.62 | 14.24/4.62 |
| 9 dB | 7.07/1.12 | 12.41/1.31 | 19.00/4.62 | 17.52/4.62 |
| 6 dB | 7.62/1.12 | 14.19/1.31 | 24.51/4.62 | 22.00/4.62 |

ADSL2+ extends the ordinary downstream grid from 1.104 to 2.208 MHz while retaining essentially the same low upload band. VDSL2 adds higher upload and download bands. A 3 dB reduction in reserve buys roughly one bit on a well-loaded, unsaturated tone. It can also bring many marginal tones into use: 8b/998 rises from **837 to 1,311 loaded downstream tones** over this sweep. The price is less tolerance for a subsequent noise increase.

The tool uses −140 dBm/Hz background noise, a 9.8 dB gap, 2–15 bits per loaded tone and a default 6 dB margin. Neighbours are equal-length, same-spectrum statistical [FEXT](../../g9961.py) disturbers, added as noise powers, without vectoring. ADSL modes keep the repository's ordinary split-band power settings. Framing selects conventional G.dmt AS0/LS0 without half-S or a single ADSL2+/VDSL2 bearer. Gross loading, framed rate, provisioned rate and [application throughput](transport.md) are distinct; PTM/Ethernet or ATM/AAL5 overhead is not deducted here.

Finally, the 1,000 m example has **12.05 dB loss at 160 kHz**. It misses the old 10.8 dB screen and meets the later 15 dB one, even though nothing changed on that pair. Change to `--gauge 24` and the same length gives **8.68 dB**. Moving the DSLAM from an exchange to a nearer cabinet instead shortens the actual copper path, improving high-frequency SNR. Neither a map distance nor passing a prequalification screen guarantees a particular sync rate.
