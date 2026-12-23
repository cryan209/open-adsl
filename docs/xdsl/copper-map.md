[xDSL wiki](README.md) · [Line simulator](copper-sim.md) · [Probe measurements](copper-diag.md)

# Two bridged taps or a change of wire gauge?

[The mapping tool](../../tools/copper_map.py) extends the [two-ended receiver](copper-diag.md). It compares a uniform trunk with two open stubs against a trunk made of two different wire gauges. It first tries the simpler plain, single-tap, series and shunt models. The estimator receives sampled sweep results, not the wiring diagram.

```sh
python3 -m tools.copper_map --svg /tmp/trace.svg --csv /tmp/trace.csv
python3 -m tools.copper_map --length 2000 --taps 225 42 1421 73
python3 -m tools.copper_map --length 2400 --splice 1200
python3 -m tools.copper_map --length 1800 --gauge 24 --splice 542
```

## Reading a pulse trace

The default fixture is a 26 AWG pair. Distances are in metres. The far end of each extension is open.

```text
C ─── 300 ───┬────── 700 ──────┬─── 300 ─── R
             │                 │
             75                120
             │                 │
            open              open
```

![Measured pulse reflections at C and R versus round-trip time](copper-trace.svg)

The top trace looks from the exchange, the bottom from the subscriber. Each has its own voltage scale. Both see a negative return at 3.17 µs: the nearest tee is 300 m away either way. The extra branch lowers the impedance at the junction. A positive return follows from the open end of that branch. It peaks around 4.08 µs from C but 4.53 µs from R. **Equal distance to the first junction does not mean equal branch lengths.** The other junction is much harder to see: in the C trace look for a small dip around 11–12 µs.

[The pulse recorder](../../tools/copper_trace.py) performs a separate experiment after the sweep. It sends a real 1 V peak band-limited pulse at one end with the other end quiet, discards one lead-in period and averages eight returns. It then repeats from the opposite end. The 20 kHz to 1 MHz spectrum has tapered edges. Correction removes the fixed processing delay and the near-end 100 Ω to cable impedance mismatch using the **estimated** gauge at that end. The CSV preserves both the raw (delay-aligned) and impedance-corrected voltage traces. `--span 60` displays 60 µs instead of 30. No estimated fault locations or ideal echoes are drawn onto the traces.

At 2.208 MS/s the samples are about 0.453 µs apart. Real pulses spread out, overlap and ring. Peak spacing alone is not a high-resolution ruler. The finer estimates below come from a separate complex multitone fit, not rounding a time-domain sample index to metres.

## What the inverse model fits

For a uniform pair with two stubs, use distances `x` and `y` from each end to its closest tee, a gap `d` between tees and two spur lengths. For propagation constant `γ` and open spur length `u`, the normalized shunt admittance is `a = tanh(γu)`, so `r = −a/(2+a)` and `t = 1+r`. If `E = exp(−γd)`, the repeated round trips between tees contribute the denominator `D = 1−r₁r₂E²`. In cable-referenced voltage waves:

```text
C echo  = exp(−2γx) × (r₁ + t₁² r₂ E² / D)
through = exp(−γ(x+y)) × t₁ t₂ E / D
R echo  = exp(−2γy) × (r₂ + t₂² r₁ E² / D)
```

Adding two isolated echoes would miss the extra paths. The search starts from the closest reflection at each end, estimates the gap from the through response and refines all five distances together. For a gauge change the junction has `r = (Z₂−Z₁)/(Z₂+Z₁)` from C and `−r` from R. The two port impedances now differ, so the voltage transmission coefficients in these references differ too. Reciprocity still holds in the original 100 Ω instrument measurements.

The receiver tries both 24→26 and 26→24 AWG and both uniform gauges. It uses the original alternating 37 fit frequencies and reserves 36 for checking. The simpler family gets first refusal on **training error only**. Failure on withheld frequencies is a rejection, not a reason to search them for a better answer. The dimensionless RMS here weights both echoes and the through response; it is not a distance error.

| Hidden wiring (seed 1) | Recovered layout | Held-out RMS |
|---|---|---:|
| Default 1,300 m | 75.0 m tap at 300.0 m; 120.0 m tap at 1,000.0 m | 0.00112 |
| 2,000 m, taps 42 and 73 m | 42.0 m at 225.0 m; 73.0 m at 1,421.1 m | 0.00842 |
| 1,200 m of each gauge | 1,200.4 m of 26 AWG then 1,199.6 m of 24 AWG | 0.00392 |
| 542 m then 1,258 m | 542.0 m of 24 AWG then 1,258.0 m of 26 AWG | 0.00123 |

## Where it fails

```sh
python3 -m tools.copper_map --length 1500 --taps 300 75 340 120
```

With these junctions just 40 m apart, the fit scores 0.45212 and the check 0.45487, far above the 0.03 acceptance threshold. The local search can converge on the wrong explanation when several returns overlap. This is **not** a proven 40 m resolution limit. The mixed-gauge model has no taps and the taps model assumes the same gauge everywhere. A loaded telephone, corrosion or three spurs may not fit either. The [tests](../../test_copper_map.py) check the analytical expressions against independent ABCD cascades, reverse the instruments, corrupt the withheld tones and reject a loaded house network. The synthetic cables use the same primary-constant model as the receiver, so the displayed precision should not be read as field accuracy.
