[xDSL wiki](README.md) · [Signals](signals.md) · [ADSL](adsl.md) · [G.dmt annexes](gdmt-annexes.md)

# Timing recovery: why a 1 ppm clock error breaks ADSL

Each modem has its own crystal, and no two crystals run at exactly the same speed. [G.992.1 (06/1999)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en) §7.11.1 allows the 4.3125 kHz subcarrier spacing, and with it the 2.208 MHz sample clock, a tolerance of **±50 ppm**. On the Open ADSL G.dmt bench, a receiver that ignores an error of just **1 ppm** loses every downstream superframe within 0.2 s. A receiver that tracks the far end's clock runs error-free at **100 ppm**.

## Why such a small error matters

At 2.208 MHz, a 50 ppm difference adds or loses **110 samples every second**. The 32-sample cyclic prefix doesn't help here. It absorbs the line's echo of the previous symbol, but it doesn't correct a receiver that's slowly sliding through the stream.

The damage starts long before the receiver's window slides out of the prefix. A timing error of `d` samples rotates tone `k` by `360 × k × d / 512` degrees. The receiver's equalizer learned the phase of every tone during training, so it reads this rotation as a different constellation point:

| Timing error | Rotation at tone 31 (top of Annex A upstream) | Rotation at tone 255 (top of downstream) |
| ---: | ---: | ---: |
| 0.05 samples | 1.1° | 9.0° |
| 0.45 samples | 9.8° | 80.7° |
| 1 sample | 21.8° | 179.3° |

A tone carrying many bits per symbol has points packed close together, so a few degrees is enough to decode the wrong one. Upstream tones are lower, so the same timing error does less damage to them.

## What the receiver locks to

**G.hs tones.** The handshake that comes before training already carries steady carriers. The bench's [G.hs receiver](../../ghs_pcm.py) fits the phase drift of those carriers over 128 blocks to make its first estimate. This happens before any G.dmt signal is sent.

**The pilot tone.** G.992.1 §7.11.1.2 reserves one downstream carrier as a pilot. It always carries the same point, `{0,0}`, and no data. Annex A puts it at tone 64, 276 kHz (§A.1.1); Annex B uses tone 96. Tone 64 repeats every eight samples, so its phase pins down timing only **modulo eight samples**. After a severe line hit, the receiver could be off by a multiple of eight samples. The sync symbol at the end of every superframe resolves that ambiguity.

**REVERB.** During training, REVERB repeats one waveform symbol after symbol. Any phase slope across its tones is pure clock error. The bench uses the first half of a REVERB measurement to fit that slope with [`ReverbClock`](../../clock_recovery.py), then the rest to measure the channel.

**Data decisions.** In showtime, the receiver compares each decoded point with what it actually received. The [`TimingLoop`](../../clock_recovery.py) weights each tone's phase error by its bin number and power, then steers both the sampling phase and the sampling period.

## Who follows whom

G.992.1 §10.5.1 requires **loop timing** at the ATU-R. The subscriber modem slaves its ADC clock to the received downstream signal, then ties its own DAC to the same clock. Its upstream then arrives at the exchange already on the exchange's clock. The ATU-R must lock between the start of R-QUIET2 and the last 512 symbols of R-REVERB1, because the ATU-C may train its equalizer on those symbols. After a gap of up to 512 symbols without a pilot, such as C-QUIET5, the ATU-R must lock again within 512 symbols. Annex B has no upstream pilot at all (§B.2.4): the ATU-R times everything from the downstream pilot.

The network may also need its own 8 kHz **network timing reference** (NTR) at the subscriber end. The modem's sample clock (the local timing reference, LTR) can't simply stand in for it. §7.3.2 allows the NTR ±32 ppm and the LTR ±50 ppm, a mismatch of up to 82 ppm. That works out to about three 2.208 MHz clock cycles per 17 ms superframe. The ATU-C sends the change in phase offset each superframe in four indicator bits, `ntr3`–`ntr0`, as a signed value from −8 to +7. It can instead lock its sample clock to exactly 276 times the NTR and send zero.

## Try it

Run these from the repository root. `--clock-ppm` sets the ATU-R's crystal offset relative to the ATU-C, from −100 to +100 ppm.

```sh
python3 ghs_pcm.py --clock-ppm 50
python3 gdmt_init.py --clock-ppm 50
python3 gdmt_init.py --clock-ppm 100
python3 gdmt_init.py --clock-ppm 50 --no-clock-recovery
```

With 50 ppm, the handshake alone estimates the offset to within 0.01 ppm at each end. Training refines it, and both directions reach showtime without CRC errors. Each end reports the opposite sign, because each sees the other's clock as fast or slow:

```text
G.hs ATU-C clock: estimated offset -50.01 ppm
G.hs ATU-R clock: estimated offset +50.00 ppm
G.dmt training ATU-C clock: estimated offset -50.00 ppm
G.dmt training ATU-R clock: estimated offset +50.00 ppm
```

At 100 ppm the bench still reaches showtime with no CRC or HEC errors. With `--no-clock-recovery` from the start, training fails: the ATU-R can't decode C-RATES1, and initialization stops.

### Let a working link drift

`--clock-start showtime` trains on matched clocks, then applies the offset only when showtime starts. Twelve superframes cover 0.204 s:

```sh
python3 gdmt_init.py --clock-ppm 50 --clock-start showtime --superframes 12
python3 gdmt_init.py --clock-ppm 1 --clock-start showtime --superframes 12 --no-clock-recovery
```

| Offset | Receiver clock | Displacement after 0.204 s | Downstream CRC errors | Downstream cells | Upstream CRC errors |
| ---: | --- | ---: | ---: | ---: | ---: |
| 50 ppm | Tracked | +0.004 samples | 0/11 | 3,517 | 0/11 |
| 50 ppm | Free-running | −22.52 samples | 11/11 | 0 | 11/11 |
| 5 ppm | Free-running | −2.25 samples | 11/11 | 0 | 9/11 |
| 1 ppm | Free-running | −0.45 samples | 11/11 | 52 | 1/11 |

The displacement is just the offset multiplied by the elapsed samples: 50 ppm × 2.208 MHz × 0.204 s is 22.5 samples. At 1 ppm the slip never leaves the cyclic prefix, but 0.45 samples rotates the top downstream tone by about 80°. Upstream, whose highest tone is 31, survives most of the same run.

### Annex C: trimming the transmitter

The [Annex C bench](../../annex_c_bench.py) models the DAC tie as well. Before R-REVERB1 the ATU-R copies its ADC period correction onto its DAC. The exchange then measures only the residual:

```sh
python3 annex_c_bench.py --continuous --r-ack1 --clock-ppm=-50
```

The upstream report shows the remote starting from a 50 ppm G.hs estimate and the central receiver measuring a **residual of −0.15 ppm** after the trim. The run takes about 100 seconds. See the [regional notes](../../specs/REGIONAL.md#clocks-and-sample-coverage) for the full set of feedback sources.

## ADSL2 and ADSL2+: two free-running clocks or a steered transmitter

The [file bench](adsl-files.md) starts after mode selection by default. `--ghs` or [automatic fallback](adsl-files.md#automatic-mode-fallback) starts with A43 instead. A nonzero `--clock-ppm` runs the remote crystal at that offset from the exchange from the first quiet samples, not just in SHOWTIME. Add `--loop-timing` to drive the remote transmitter from the recovered downstream period. Compare:

```sh
python3 -m tools.adsl_files --mode 2+ --clock-ppm 55
python3 -m tools.adsl_files --mode 2+ --clock-ppm 55 --loop-timing
python3 -m tools.adsl_files --mode 2 --clock-ppm 40 --no-clock-recovery
```

With the default 1,500 m loop and **longer files** (102,400 bytes down and 101,655 up, generated as in the [automatic rate test](adsl-files.md#automatic-rate-changes-as-noise-rises-and-falls)), the two receivers measured:

| ADSL2+ remote transmitter | Downstream estimate at R | Upstream estimate at C | Failed RS words |
|---|---:|---:|---:|
| Free running | +55.002 ppm | −55.000 ppm | 0 |
| Steered | +55.000 ppm | +0.002 ppm | 0 |

Both runs verified the files. The upstream reading is the **residual** after steering, not the remote crystal's original error. At 4.416 MS/s, 55 ppm amounts to about 243 samples per second. The short ADSL2 control without recovery failed to detect C-COMB2 even at +40 ppm. These are seeded simulations, not limits on real crystals or interoperability results.

### From COMB to payload

1. The [wire sampler](../../adsl2_clock.py) synthesizes the channel output at four times the line sampling frequency. Eight-point interpolation at fractional ADC times resolves tones close to Nyquist. Adjacent symbols share one bounded sample history. White noise is added on the ADC grid. The simulated clock ratio sets physical sample times and the order of transmitter steps, not the receiver estimates.
2. Each [receiver](../../adsl2_init.py) fits phase slopes on the stronger tones of 64 repeated COMB windows unless it already has a frequency correction from the longer G.hs measurement. With loop timing, the ATU-R starts steering its DAC at R-REVERB1, before the upstream equalizer measurement. [G.992.3 (04/2009)](https://www.itu.int/rec/T-REC-G.992.3/en) §8.13.4.2.3 requires loop timing before the final 512 symbols of C-TREF1. The bench models a period tie at symbol boundaries, not a hardware PLL or proof of meeting every acquisition deadline.
3. The first 64 of 128 REVERB windows refine frequency; the last 64 measure the channel after that correction. This matters when the upstream DAC changes rate. Averaging all 128 before applying the trim gave 1,222.7 instead of 1,330.5 kbit/s upstream in the steered example. Rotating a completed FFT can fix a common timing displacement but cannot remove leakage that occurred **within** the FFT window.
4. Known training signals, local decisions remapped to constellation points, the fixed downstream pilot and sync markers supply feedback. The receiver weights phase slope by learned channel power. A small correction to phase and period is separate from [recovering deleted samples](adsl-files.md#recover-from-a-sample-slip). `peak accepted error` excludes observations rejected by the timing loop.

The [clock tests](../../test_adsl2_clock.py) also move the remote oscillator from +40 to −20 ppm in steps of 1 ppm every 20 data symbols, then transfer two files without resetting the connection. Use `session.call.set_clock_ppm(ppm)` on a clocked session to change the physical oscillator. The zero-offset default retains the original shared-clock fast path. A cold retrain restarts acquisition and the sample-time origin; this is not phase-continuous holdover through a disconnect.

## Bench limits

- The G.dmt Annex A and B bench doesn't tie the ATU-R's DAC to its ADC. Both receivers interpolate digitally against a free-running transmitter, so the ATU-C also tracks a full offset. For G.dmt, the Annex C bench models loop timing. ADSL2/2+ has the separate option above.
- The interpolator samples an ideal transmitted waveform. There is no stochastic jitter or physical temperature model. The ADSL2/2+ driver can impose explicit rate changes.
- The ±100 ppm limit is the bench's, not the standard's: G.992.1 allows each end ±50 ppm.

## References

- [ITU-T G.992.1 (06/1999)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en): §7.3.2 NTR transport, §7.11.1 subcarrier tolerance, §7.11.1.2 pilot, §10.5.1 loop timing, §A.1.1 and §B.2.4 pilots by annex.
- [clock_recovery.py](../../clock_recovery.py): interpolation, REVERB slope fit and showtime timing loop. [annex_c_clock.py](../../annex_c_clock.py): Annex C DAC trim and holdover.
- [test_clock_recovery.py](../../test_clock_recovery.py) and [test_annex_c_timing.py](../../test_annex_c_timing.py).
