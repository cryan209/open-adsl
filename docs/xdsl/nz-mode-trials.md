[xDSL wiki](README.md) · [G.hs automode](nz-automode.md) · [Annex L spectra](reach-extended.md) · [NZ training](nz-training.md)

# When the predicted ADSL mode fails training

At **6,100 m** the simulated DSLAM selected ordinary ADSL2. The modem could send upstream packets but the downstream receiver couldn't find a framing configuration. A second handshake on the **same pair**, this time selecting Annex L Mode 2, delivered all four packets at **47.5/230.1 kbit/s**. Nothing about the wire or noise setting changed.

```sh
python3 -m tools.nz_automode 6100 --retry --trace
python3 -m tools.nz_automode 6150 6200 --compare
python3 -m tools.nz_automode 6150 --train --no-single
python3 -m tools.nz_automode 4500 --compare
python3 -m tools.nz_automode 4500 --profile typical --compare
```

These switches answer different questions:

- `--train`: run the [sampled G.hs exchange](nz-automode.md) and then train the selected ADSL2, ADSL2+ or split Annex L mode. Success requires two intact 1,492-byte IP datagrams in **each** direction over PPPoA 0/100.
- `--compare`: also train the other enabled ADSL2-family candidates, even when the estimator found no framing. These are independent controls started after mode selection, **not** extra negotiated calls. Rank only successful two-way trials. The predicted winner is not changed retroactively.
- `--retry`: after failed DMT training the central policy excludes that mode and starts another sampled G.hs session. The remote advertises the **same** capabilities. Stop on success, a selection outside this training engine, or an empty selection. This is an experimental retry policy, not evidence that Telecom used this algorithm.
- `--no-single`: leave the predictor alone but require at least two bits when initially loading tones from measured SNR. The older standalone `nz_training.trial` still defaults to this policy. The automode driver allows one-bit tones by default, matching the predictor.

## Same physical pair, different training results

These are **sampled training results**, not the predicted table printed before each call. Each number is the net bearer rate in kbit/s recovered from the opposite end's PARAMS message, rounded to 0.1. Each numeric pair delivered four of four packets. A dash means no two-way service, not necessarily silence in both directions. L1 and L2 are separate [mode sets](nz-automode.md), not two modes selected in the same handshake.

| 26 AWG PIC | ADSL2+ | ADSL2 | Annex L Mode 1 | Annex L Mode 2 |
| ---: | ---: | ---: | ---: | ---: |
| 500 m | 23999.9/1200.0 | 11504.9/1200.0 | 4922.3/894.1 | 4922.3/405.3 |
| 2,500 m | 6404.6/1200.0 | 6873.6/1200.0 | 4427.8/894.1 | 4427.8/405.3 |
| 3,000 m | 3801.0/1200.0 | 4470.9/1200.0 | 3574.9/894.1 | 3574.9/405.3 |
| 4,500 m | 723.6/886.9 | 900.7/886.9 | 1112.7/695.9 | 1112.7/364.3 |
| 5,500 m | 123.8/593.0 | 203.7/596.3 | 261.0/498.1 | 261.0/282.3 |
| 6,000 m | — | 53.3/445.9 | 72.7/405.3 | 72.7/233.2 |
| 6,150 m | — | — | 38.9/364.3 | 38.9/216.8 |
| 6,200 m | — | — | — | — |

The 4.5 km policy difference survives actual training. On the wide-upstream set L1 beats ADSL2 on the sum, about **1,809 vs 1,788** kbit/s. Substituting the 2012 narrow mask leaves L2 at only **1,477** combined, so ADSL2 wins. With the same random seeds both L modes have identical downstream measurements here: they share a downstream mask and the two directions are isolated. That equality is not a prediction about real echo, noise or neighbouring pairs.

## The last few bits: pilot choice and the framing cliff

The predictor assumes pilot 64. The sampled remote measures the permitted C-COMB2 tones, chooses one with the best estimated SNR, and tells the central end via R-MSG-PCB. The bench requests a fixed pilot, so that tone carries no user bits. Near the reach limit, **tone 64 would carry zero bits anyway**. Reserving a strong low tone instead costs real capacity.

| Downstream case | Analytic bits with pilot 64 | Same calculation with 35 | Sampled bits, seed 1 |
| --- | ---: | ---: | ---: |
| ADSL2, 6,100 m | 18 | 16 | 15 |
| L2, 6,100 m | 22 | 20 | 19 |
| L2, 6,150 m | 18 | 16 | 17 |
| L2, 6,200 m | 16 | 15 | 15 |

The middle column changes **only** the omitted tone. It doesn't predict the exact sample result: MEDLEY estimates come from a finite noisy waveform. Recalculate the first two columns:

```python
import bitloading, g9961
from tools import nz_adsl

for mode, m in [('2', 6100), ('L2', 6100), ('L2', 6150), ('L2', 6200)]:
    loop = g9961.Loop('PIC', [('section', 26, m)])
    bits = {k: bitloading.tone_bits(db - loop.loss_db(k*4312.5) + 140,
                                    margin_db=12, min_bits=1)
            for k, db in nz_adsl.spectrum(mode, 'down').items()}
    print(mode, m, [sum(bits.values()) - bits[pilot] for pilot in (64, 35)])
```

In this [bounded framing search](telecom-nz-adsl-profile.md), 15 bits/symbol gives no candidate. At 16, `M=1, T=1, N=7, R=2, D=4` fits four bearer bytes per word, giving `4000 × 16 × 4/7 = 36,571` bit/s. At 17, `D=8` permits **38,857** bit/s. These are witnesses under the bench's 32 kbit/s minimum, 8 ms delay, INP 2 and overhead constraints, not universal minimum modulation rates.

At 6,150 m the L2 map has **thirteen one-bit tones and two two-bit tones**. G.992.3 §8.6.3.2 Figure 8-15 maps `0` to `(1,1)` and `1` to `(−1,−1)`. Removing the one-bit tones leaves just **four bits/symbol**, not enough to serve the downstream. This option is uncoded only; it does not implement the special pairing required for trellis. The nominal INP calculation is not an [all-alignment burst guarantee](nz-training.md).

## A false start on the narrow mask

The bench sends R-COMB on multiples of six **inside its modelled passband**. Mode 1 leaves 12, 18 and 24; Mode 2 leaves only **tone 12**. With seed 2 on the 6,100 m trial, noise alone on that bin reached 10.95 times the measured quiet floor in window 474. The old detector accepted anything over 10 times the floor, acquired a reference before the remote had started transmitting, then failed waiting for R-QUIET2.

The [receiver](../../adsl2_init.py) now checks for a second loud window when only one COMB bin is available. It uses the window already skipped to avoid straddling the onset. With this change Mode 2 delivered all four packets for seeds 1, 2 and 3 at 6,100 m, measuring 19, 19 and 18 bits/symbol respectively. Ordinary ADSL2 measured 15, 14 and 16; only seed 3 passed. This is a bench detector fix, not a requirement of the standard or a field failure rate.

## What changes inside the modem?

[phy.py](../../phy.py), [the initialization engine](../../adsl2_init.py) and [the message codec](../../adsl2_messages.py) use per-call grids. Running one mode doesn't alter the next call's constants.

| Parameter | G.992.5 A | G.992.3 A | G.992.3 L1 | G.992.3 L2 |
| --- | ---: | ---: | ---: | ---: |
| Sample clock, MS/s | 4.416 | 2.208 | 2.208 | 2.208 |
| Transform + prefix, samples | 1024 + 64 | 512 + 32 | 512 + 32 | 512 + 32 |
| Downstream passband bins | 33–511 | 33–255 | 33–128 | 33–128 |
| Upstream passband bins | 7–31 | 7–31 | 7–24 | 7–14 |
| C-MEDLEY PRBS stride, bits | 1024 | 512 | 512 | 512 |
| R-MSG2 including CRC, symbols | 528 | 272 | 272 | 272 |
| R-PARAMS including CRC, bits | 16720 | 6480 | 6480 | 6480 |
| C-PARAMS including CRC, bits | 1360 | 1104 | 1104 | 1104 |

The Annex L **mask is not the transform size**. Even eight usable upstream bins still require the 32-position upstream grid. G.992.3 Tables 8-15/16 use one reserved byte and one byte per ordering index; G.992.5 widens both. That changes **both directions** of PARAMS even though upstream `NSC` stays 32. The comb, blackout, pilot and PRBS changes follow G.992.3 §§8.13.3–6 and the corresponding G.992.5 amendments. See [the wire and packet tests](../../test_nz_modes.py).

The same [PTC launch model](../../tools/nz_adsl.py) drives forecast and sampled paths. For L1/L2, downstream rises from −39.91 dBm/Hz on bin 33 to −37 above 276 kHz. Each tone gets a voltage factor `10**((PSD[k]−peak)/20)`; noise stays referenced to the peak. Upstream is −36.90 and −33.38 dBm/Hz respectively after the 12 dBm total-power ceiling. Delay is 1,500 samples at 4.416 MS/s or 750 at 2.208 MS/s, the same physical time.

**Limits:** 12 dB target, −140 dBm/Hz white noise, seed 1 unless stated, no FEXT. The DMT model uses magnitude-only per-tone cable gain, pure delay, passband samples rather than a filter or spectral compliance test, and a shared clock with ideal upstream interpolation. Discovery is restricted to the bench passbands. No overlapping L3/L4, line probe, adaptive power cutback or SHOWTIME sync insertion. G.hs and DMT are separate sampled stages, not one continuous recording. G.dmt still stops at selection in this driver. A few clean packets at 6 km don't establish field stability, interoperability or [wholesale eligibility](nz-uba.md).
