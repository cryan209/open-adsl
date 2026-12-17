[xDSL wiki](README.md) · [VDSL2 bands](vdsl.md) · [Vectoring](vectoring.md) · [Reading line statistics](line-stats.md)

# Why would a short DSL line transmit less power?

A modem close to the cabinet can put a strong signal into the same cable as a distant neighbour's faint one. Increasing launch power might improve that modem's margin while costing the neighbour usable tones. **Power back-off limits interference before the signals mix.** There are two quite different distances to consider.

| Mechanism | Transmitter being limited | Distance that matters |
| --- | --- | --- |
| VDSL2 upstream power back-off (UPBO) | Subscriber modem | Electrical length of its own loop to the cabinet or exchange |
| Shaped downstream power back-off (DPBO) | Cabinet DSLAM | Electrical length from the exchange to the cabinet, even if the cabinet uses fibre for backhaul |

The examples below calculate **power spectral density masks**, in dBm/Hz. A mask is a ceiling, not a measurement of actual transmit power. A modem's total power in dBm is a different quantity.

## UPBO: give the long line a chance

```text
near home   ──────────────────┐
                              ├─ separate pairs in one cable ── DSLAM
far home    ── long section ──┘          upstream →
```

[ITU-T G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en) §7.2.1.3 specifies two methods. In the required **reference PSD** method, with frequency `f` in **MHz**:

```text
reference(f) = −a − b × √f
loss(f)      = kl₀ × √f
UPBOMASK(f)  = reference(f) + loss(f) + 3.5
```

`kl₀` is an electrical length parameter in dB, not a number of metres. The model's loss at 1 MHz equals `kl₀`. The network supplies `a` and `b` by upstream band. Here take illustrative `a = 65`, `b = 10` at 4 MHz in an upstream band. The reference is −85 dBm/Hz.

| Loop | `kl₀` | Modelled loss at 4 MHz | UPBO mask | Mask minus modelled path loss |
| --- | ---: | ---: | ---: | ---: |
| Shorter | 4 dB | 8 dB | −73.5 dBm/Hz | −81.5 dBm/Hz |
| Longer | 10 dB | 20 dB | −61.5 dBm/Hz | −81.5 dBm/Hz |

The shorter loop gets a **12 dB lower ceiling**. It has 12 dB less loss to overcome. The last column is an accounting check, not a guarantee of equal received signals or equal crosstalk. Other masks and total power constraints still apply. The `+3.5` is part of the mask formula, not an extra 3.5 dB of SNR margin. See also Annex B §B.4.1 on the distinction between mask and template PSD.

The optional **equalized FEXT** method can actually relax that ceiling for a short line. For `1.8 ≤ kl₀ < kl₀_REF` it adds `10 log₁₀(kl₀_REF / kl₀)` dB. With reference length 12 and `kl₀ = 4`, that's about **4.77 dB**. At or above the reference length there's no such addition. The short-loop branch uses 1.8 rather than dividing by a length approaching zero. A zero reference selects the reference-PSD calculation in that band.

### When is this decided?

The network sends the upstream PSD mask in `O-SIGNATURE`. The remote modem estimates electrical length and applies UPBO autonomously before sending significant information upstream. The network can subsequently adjust the PSD within the specified limits. The limit applies during initialization and showtime, **not during the G.994.1 handshake**. In this edition UPBO for US0 is left for further study. Don't use the US1 calculation to predict the power of an early [handshake tone](ghs-capabilities.md).

Two configuration details matter when reading a DSLAM dump ([G.997.1 §7.3.1.2.14](https://www.itu.int/rec/T-REC-G.997.1-201902-I/en)):

- `UPBOKLF = 1` forces the configured electrical length `UPBOKL` instead of the transceivers' estimate. The value is expressed in dB at 1 MHz, in 0.1 dB steps. It needn't be a live attenuation reading.
- `a = 40, b = 0` is the special **disable UPBO** setting for that band. That's different from setting `kl₀_REF = 0`, which selects the ordinary reference-PSD method.

## DPBO: make a nearby cabinet respect the distant exchange

```text
exchange DSLAM ── E-side copper ──┬── copper pair A ── ADSL home
                                  │   shared cable
fibre ────────────────── cabinet ─┴── copper pair B ── VDSL home
```

The lines share a cable sheath, not an electrical connection. The exchange signal has already lost power on the E-side copper before it reaches the cabinet. A cabinet transmitter begins **there**, with none of that preceding loss. One way to protect the exchange service is to make the cabinet's permitted downstream spectrum resemble what an exchange transmitter could deliver at that point.

[ITU-T G.997.1 (02/2019)](https://www.itu.int/rec/T-REC-G.997.1-201902-I/en) §7.3.1.2.13 and Appendix II describe shaped DPBO. The operator configures an assumed exchange mask `DPBOEPSD`, an E-side electrical length `DPBOESEL`, and cable coefficients `A`, `B`, `C`. With `f` in MHz:

```text
E-side loss(f) = (A + B × √f + C × f) × DPBOESEL
PEPSD(f)       = DPBOEPSD(f) − E-side loss(f)
```

For an illustrative flat exchange mask of −40 dBm/Hz, `A = C = 0`, `B = 1` and `DPBOESEL = 30 dB`:

| Frequency | E-side loss | Predicted exchange mask at cabinet |
| ---: | ---: | ---: |
| 250 kHz | 15 dB | −55 dBm/Hz |
| 1 MHz | 30 dB | −70 dBm/Hz |
| 2 MHz | 42.43 dB | −82.43 dBm/Hz |

This is only the **intermediate** prediction. If the minimum usable mask `DPBOMUS` is −80 dBm/Hz, the example crosses it near `(40/30)² ≈ 1.78 MHz`. The 2 MHz row is already below the assumed usable level. Don't keep extending that falling curve across the entire VDSL2 spectrum.

The procedure limits the shaped region to the configured span and the maximum usable frequency. It combines the prediction with the cabinet mask, a low-frequency override and a lower bound that rises over the final 175 kHz. Outside the span the ordinary maximum mask applies. The final implementable mask must respect the resulting limit and the technology's breakpoint constraints. `DPBOESEL = 0` disables this procedure.

## Reading an actual line

- **Low upstream power and good margin on a short loop:** compatible with UPBO. Check the per-band mask and electrical length before suspecting a weak line driver.
- **A broad downstream depression followed by stronger higher tones:** compare the cabinet's configured DPBO span with the transmit PSD. A recovery in bit loading isn't by itself evidence that the copper attenuates higher frequencies less.
- **A sharp missing frequency range:** also check [radio notches](phoneline-lan.md), band boundaries, disabled tones and [bridged taps](loop-reach.md). A bit-loading plot alone doesn't identify which mechanism caused it.

Back-off changes the launched signal. [Vectoring](vectoring.md) tries to cancel known cross-coupling, and [virtual noise](diagnostic-codes.md) changes what the loader budgets for. These can coexist. The numeric examples are mask arithmetic, not measurements or default operator profiles.
