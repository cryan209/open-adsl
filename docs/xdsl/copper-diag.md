[xDSL wiki](README.md) · [Copper simulator](copper-sim.md) · [Line statistics](line-stats.md)

# Finding a fault without reading the wiring diagram

[The diagnostic bench](../../tools/copper_diag.py) has two separate instruments. One needs only the launch and local reflection at C. The other takes turns transmitting from C and R and records both ends. The fixture builder knows the wiring. Neither receiver is passed a `Network`, a cable length, a gauge, a fault type or an event location.

These are experimental single- and double-ended measurements, **not** standardized SELT, DELT or metallic line tests. For a separate simulation of DC loop resistance, insulation, leakage to earth, foreign voltage and longitudinal balance, see the [metallic test bench](metallic-lab.md).

## No working modem at the other end

```sh
python3 -m tools.copper_diag 837 --end open
python3 -m tools.copper_diag 1439 --gauge 24 --end short
python3 -m tools.copper_diag 900 --end matched
python3 -m tools.copper_diag 3000 --end open
python3 -m tools.copper_diag 4000 --end open
```

`copper.Terminated` ends the cable in an open circuit, a metallic short or 100 Ω. The other instrument port is disconnected from the cable. `reflect()` receives **only two real PCM arrays**. It estimates the complex reflection at the calibrated launch plane and tries all three terminations on each of two cable types.

| Hidden fixture, seed 1 | Estimated from C | Echo RMS / residual RMS |
|---|---|---:|
| 837 m, 26 AWG, open | 837.0 m, 26 AWG, open | 1913.5 |
| 1,439 m, 24 AWG, short | 1,439.0 m, 24 AWG, short | 1148.0 |
| 900 m, 26 AWG, 100 Ω | 900.0 m, 26 AWG, 100 Ω | 373.0 |
| 3 km, 26 AWG, open | 3,002.0 m, 26 AWG, open | 12.4 |
| 4 km, 26 AWG, open | Inconclusive | 1.7 |

Why can it see a 'matched' end? That 100 Ω resistor matches the **instrument**, not the frequency-dependent complex characteristic impedance of the cable. For each trial gauge let `p = (Z0−100)/(Z0+100)`. Remove the near-end mismatch from the measured reflection `s` with `(s−p)/(1−p s)`. The predicted result is `r exp(−2γL)` with `r` equal to +1 for an open, −1 for a short or `−p` for 100 Ω. The factor of two is important: an echo pays the cable loss twice. Reject RMS errors ≥0.003 or echo/error ratios ≤5. These are simulator heuristics, not qualification thresholds.

For simulated pulse traces and installations outside the single-fault family below, see [two bridged taps or a change of wire gauge?](copper-map.md). The traces are simulated voltage samples, not measurements from field equipment.

## A connected line with a suspected fault

```sh
python3 -m tools.copper_diag 3000 --fault tap --at 1457 --value 75
python3 -m tools.copper_diag 1987 --fault joint --at 384 --value 23
python3 -m tools.copper_diag 1123 --gauge 24 --fault shunt --at 888 --value 450
python3 -m tools.copper_diag 4321 --fault plain
```

| Hidden fixture | Result from measured waves | Held-out RMS |
|---|---|---:|
| 3 km 26 AWG, 75 m open extension | 2,999.8 m 26 AWG, 75.0 m tap at 1,457.0 m | 0.01400 |
| 1,987 m 26 AWG, 23 Ω series joint | 1,987.0 m 26 AWG, 23.0 Ω at 384.0 m | 0.00287 |
| 1,123 m 24 AWG, 450 Ω across pair | 1,123.0 m 24 AWG, 453.1 Ω at 888.0 m | 0.00165 |
| 4,321 m 26 AWG, no fault | 4,320.9 m 26 AWG, plain | 0.01591 |

The receiver captures a quiet interval followed by the two probe directions. Each probe is a random-phase 0.2 V RMS multitone with 73 frequencies from 34.5 to 966 kHz. Discard a 4,096-sample lead-in and analyse the next period at 2.208 MS/s. The acquisition assumes synchronized clocks, known voltage calibration and removal of the simulator's 64-sample processing latency. It does **not** subtract propagation delay.

* Divide return and through spectra by the known launch spectrum. Average the reciprocal through estimates; their disagreement sets a noise floor. The displayed loss is positive insertion loss, not a raw management Hlog code. Return loss describes reflection, not forward attenuation.
* Quiet noise uses separate C/R records, 17-bin power averages (about 9.16 kHz), one-sided PSD and 100 Ω. The SNR column assumes a hypothetical −40 dBm/Hz downstream launch at each printed frequency. It is not measured probe SNR or an ADSL transmit mask.
* Change both port references to each trial cable's `Z0`. In that basis, for one discontinuity at `x` on a trunk of length `L`, the three observations are `r exp(−2γx)`, `t exp(−γL)` and `r exp(−2γ(L−x))`. **Through transmission alone does not locate the fault in this basis.** Swapping the recorded ports mirrors the estimated location while preserving trunk length.
* Search 0–6 km, using a symmetric coarse mismatch so that a deep tap null doesn't favour an almost silent long line. Try a plain pair, one open same-gauge tap, one series resistance or one shunt resistance. Search position using the reflections, then jointly refine. The final score combines relative through error with a floor and both absolute echo errors weighted by four in voltage. A 0.003 penalty discourages inventing a component on a plain line.
* Fit alternate frequencies and reserve the others to check the selected model. Both RMS scores must be below 0.03. The tests include a mixed-gauge line and a telephone with two house extensions; both fail the single-fault fit. Not every unsupported network will be distinguishable from a simpler one.

The fine numerical agreement here reflects **shared cable equations** between simulation and inference. The receiver does not know the fixture, but it knows the candidate cable families, temperature model, reference planes and probe calibration. A tenth of a metre on the display is not a field accuracy claim. Real cables can have several simultaneous faults, unknown terminations and poorly calibrated hybrids. See [the tests](../../test_copper_diag.py) for independent port reversal, corrupted validation tones, weak echoes and absent signals.
