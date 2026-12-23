[xDSL wiki](README.md) · [The copper simulator](copper-sim.md) · [Reflection diagnostics](copper-diag.md) · [Splitters](splitters.md)

# A bad joint that passes packets and a tap that passes DC

The [metallic tester](../../metallic.py) works on separate tip, ring and earth nodes. The [experiment](../../tools/metallic_lab.py) compares a disconnected test copy with a sampled G.dmt line undergoing the same sequence of wiring changes. **Neither an unchanged loop resistance nor successful packet delivery proves the wiring is healthy.**

```sh
python3 -m tools.metallic_lab 3500 --packets
python3 -m tools.metallic_lab 3500 --case joint --value 100 --packets
python3 -m tools.metallic_lab 3500 --case bridge --value 0.5 --packets
python3 -m tools.metallic_lab 2000 --case ring --at 700 --value 10000
python3 -m tools.metallic_lab --case ac --mains 60
```

These are simulation commands, not a procedure for live telephone plant. The model is not a certified metallic line test or an operator acceptance test. The normal exchange battery and customer equipment are disconnected. A foreign voltage in this experiment means an unexpected source **on that isolated fixture**.

## Two measurements of length

The default trunk is 3,500 m of 26 AWG PIC. Each fault is independently added at the midpoint. The resistance estimate assumes 286.176 Ω/km **for the loop**, not per leg. Capacitance assumes 51.56 nF/km. The two primary constants come from the [G.996.1 cable model](../../g9961.py).

| Fixture | Loop Ω | C at 25 Hz, nF | Length from R / C, m | 1 kHz balance, dB |
|---|---:|---:|---:|---:|
| Healthy | 1,001.62 | 180.44 | 3,500 / 3,500 | ≥160 |
| 75 m open extension | 1,001.62 | 184.31 | 3,500 / 3,575 | ≥160 |
| Extra 40 Ω on tip | 1,041.62 | 180.44 | 3,640 / 3,500 | 61.41 |
| Extra 100 Ω on tip | 1,101.62 | 180.44 | 3,849 / 3,500 | 53.59 |
| 100 kΩ between conductors | 999.11 | 179.10 | 3,491 / 3,474 | ≥160 |
| 10 kΩ tip to earth | 995.47 | 177.16 | 3,479 / 3,436 | 47.51 |

An open stub adds no DC path but does add capacitance. A bad series joint adds resistance without adding wire. Compare the signs of the two length discrepancies before treating either number as distance. The estimates become ambiguous with mixed gauges, terminating equipment or leakage. For example, a short bypasses much of the far cable and can make a long line look short. The [pulse and multitone tools](copper-map.md) provide independent observations for locating discontinuities.

## The packet experiment

Each row uses six new 1,500-byte AAL5 PDUs. The state sequence is **healthy, fault, fault, healthy, fault, healthy**. Two persistent PCM simulations receive the same event timeline, payloads and noise seeds. A 100 µs crossfade changes the network at the start of an affected record. The first receiver retains the original window, tone allocation and equalizer. The second is given the current stationary channel and recalculates all three. Both use the [fixed 1,536 kbit/s G.dmt control](radsl-packets.md), with independent framing per burst. This is not a continuous showtime protocol or an automatic retraining implementation.

| Change, 3.5 km, seed 1 | Raw errors in the three faulty records, old profile | Delivered, original | Delivered, updated |
|---|---|---:|---:|
| 75 m open tap | 7,409 / 7,368 / 7,356 | 3/6 | 6/6 |
| 40 Ω tip joint | 0 / 0 / 0 | 6/6 | 6/6 |
| 100 Ω tip joint | 880 / 834 / 936 | 3/6 | 6/6 |
| 100 kΩ across pair | 0 / 0 / 0 | 6/6 | 6/6 |
| 0.5 Ω across pair | 12,744 / 12,657 / 12,805 | 3/6 | 3/6; no rate during fault |

The `updated` result is an optimistic control, not an observed retrain. It separates **stale settings** from **insufficient capacity for the selected bearer**. With 0.5 Ω across the pair the allocation cannot fit the fixed rate, so no packet is launched in those control slots. The same 75 m tap at 2 km passes all six packets even on the original profile. These short runs do not establish a BER, a universal fault threshold or a voice-service pass.

## How the instrument measures instead of reading the fixture

`metallic.test_pair()` takes only a terminal-voltage callback. The fixture builds a nodal circuit with the solver from [splitter.py](../../splitter.py). It accepts cables, open or loaded branches, series impedances, the splitter low-pass ladder, unbalanced joints and earth contacts.

1. **Foreign voltage.** Read tip and ring relative to earth, each loaded by 10 MΩ, at DC and the selected 50 or 60 Hz. Check both legs and their difference. Above an illustrative 0.5 V in any reading, skip the active tests. The −48 V source through 20 kΩ on ring reads −47.90 V. A 12 V RMS source through 5 kΩ on tip gives 11.42 V on tip and **5.04 V on ring** at 50 Hz through capacitive coupling. A voltage on both legs need not mean two contacts. A single-frequency check cannot exclude other foreign signals.
2. **Input admittance.** With the far end open, measure the two terminal voltages under two independent unit drives through equal 1 kΩ impedances. Subtract the undriven baseline. With the voltage responses as columns of `V`, the input admittance matrix is `Y = (V⁻¹ − I)/1000` in siemens. No original fault value or position is passed to the meter.
3. **Insulation.** Fit an equivalent three-resistor network at DC. Tip–ring conductance is minus the average off-diagonal entry, and tip–earth and ring–earth conductances are the corresponding row sums. The midpoint 100 kΩ bridge measures **100,500.8 Ω** including both conductors to the contact. A midpoint 10 kΩ earth leak reads **10,250.4 Ω** including one conductor. Values above the 10 GΩ display range are not a claim of infinite physical insulation.
4. **Loop and capacitance.** Define balanced admittance `Ym = (Ytt − Ytr − Yrt + Yrr)/4`. With the simulated remote relay closed, report `1/Re(Ym)` at DC minus the calibrated 1 Ω strap. With the relay open, use `Im(Ym)/(2π × 25)` for apparent capacitance. Leakage biases both numbers. The loop test requires remote cooperation, unlike the open-ended capacitance test.
5. **Longitudinal balance.** Apply equal 1 V phasors through 50 Ω per leg at 1 kHz. Measure the resulting differential voltage at the near end. Display `20 log10(1/|Vtip−Vring|)` capped at 160 dB. The cap avoids presenting numerical round-off as meaningful isolation. A symmetric 20 Ω addition on each leg has the same DC loop resistance as 40 Ω on tip alone, but much better simulated balance.

## Physical limits

At AC each cable is divided into π sections no longer than 125 m. Each conductor gets half the series loop resistance and inductance. The differential cable model alone does not determine earth capacitance: this experiment assumes **40 nF/km per leg to earth**, subtracting half that value from the mutual capacitance to preserve the original balanced differential capacitance. This is an illustrative common-mode model, not measured cable geometry. Balance results depend on it. The [tests](../../test_metallic.py) compare the low-frequency differential response against the independent distributed two-port calculation, including a loaded extension and a splitter.

The separate [mixed-mode experiment](common-mode.md) models radio pickup through individual series joints and passive earth contacts. In the `metallic_lab` replay above, only differential faults are projected into the DSL model. It uses the sum of series joint resistances and does not synthesize common-mode noise from imbalance. Earth contacts and foreign sources are refused by that projection rather than silently treated as ordinary DSL attenuators. Intermittence is a prescribed sequence of linear faults, not a chemical model of corrosion.
