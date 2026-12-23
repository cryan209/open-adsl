[xDSL wiki](README.md) · [Metallic tester](metallic-lab.md) · [Copper simulator](copper-sim.md) · [Signal fundamentals](signals.md)

# The same loop resistance, different radio pickup

A receiver looks at the **difference** between the two wires. A disturbance that raises both voltages equally should disappear in that subtraction. But if the two paths are unequal, some of that common voltage arrives as a difference. A joint can therefore cost almost nothing in measured DSL attenuation compared with a balanced joint of the same resistance, yet make an interfering signal much more damaging.

[The mixed-mode line](../../mixed_pair.py) and [packet experiment](../../tools/common_mode.py) test this with sampled G.dmt. The source is a controlled sine wave applied equally to both wires, not a recording of a broadcast station or a measured coupling level.

```sh
python3 -m tools.common_mode --predict
python3 -m tools.common_mode --hz 621000 --predict
python3 -m tools.common_mode --end C
python3 -m tools.common_mode --hz 50 --predict
```

## The joint experiment

A 3 km, 26 AWG trunk has one discontinuity 100 m from the remote modem R. Inject a 623 kHz common wave at R, 50 mV RMS **incident per conductor**. The table compares the continuous-frequency through loss and calculated differential pickup with errors counted after the sampled waveform is demodulated. Quiet receiver RMS in the CLI additionally includes noise and the finite impulse response approximation.

| Wiring | Loss at 623 kHz | Converted RMS at R | Original raw errors / packet | Tones excluded | New errors / packet |
|---|---:|---:|---:|---:|---:|
| No joint | 60.738 dB | 0 | 0 / OK | 0 | 0 / OK |
| 5 Ω on each wire | 61.134 dB | 0 | 0 / OK | 0 | 0 / OK |
| 10 Ω on tip only | 61.125 dB | 2.246 mV | 477 / lost | 44 | 5 / OK |
| 10 Ω on ring only | 61.125 dB | 2.246 mV | 491 / lost | 44 | 8 / OK |
| 1 kΩ tip to earth | 60.848 dB | 1.093 mV | 239 / OK | 19 | 0 / OK |

The two series arrangements have the same extra DC loop resistance. The unbalanced arrangement actually has **0.009 dB less** through loss at this frequency. That small advantage doesn't compensate for the converted interference. Swapping conductors reverses the interference phase, not its magnitude; the errors differ because the payload and noise stay fixed. A perfectly balanced pair here is an ideal control, not an estimate of real cable rejection.

Move just the source to C with `--end C`. For the 10 Ω tip joint, only 0.03089 mV converts at R and the packet survives without errors. The common wave now has to travel 2.9 km to reach the joint. A near-end interferer does not pay that loss.

## Why 2 kHz matters

For the tip-only joint with the source back at R:

| Sine frequency | Converted RMS | Raw errors | PDU | Quiet-screen exclusions |
|---|---:|---:|---|---|
| 621 kHz | 2.247 mV | 58 | OK | Tone 144 |
| 623 kHz | 2.246 mV | 477 | Lost | Tones 129–172 |

621 kHz is exactly `144 × 4.3125 kHz`. In the 512-sample rectangular DFT window it occupies one bin. 623 kHz lies between bins and leaks into many, despite nearly identical total voltage. The 44 exclusions are the result of a particular threshold, not the physical bandwidth of a radio transmitter. The fixed 1,536 kbit/s control can redistribute enough bits to carry the same bearer. A saturated line might have to reduce rate instead.

A pure **50 Hz** common wave with the 1 kΩ earth contact converts to **3.65 mV**, more than the damaging 623 kHz case, but produces no bit errors here. The receiver uses a first difference and no voice-band data tones. A linear 50 Hz sine is not a train of switching impulses, harmonics or front-end overload. See [impulse testing](impulse-tests.md) for a different interference mechanism.

## Two ways to recover the packet

The simulator records the quiet receiver before launching the PDU. The three controls replay the same waveform phase, packet and noise seed. Neither interference estimator receives the generator's frequency, phase or amplitude.

1. **Avoid noisy tones.** Average power over 16 quiet FFT windows, with the same first difference used in the data receiver. Exclude candidate data bins whose measured impairment exceeds 4% of the expected receive signal power, using the existing control's channel gains and −40 dBm/Hz assumption. Rebuild the allocation at the original rate. This is an experimental reallocation, not a negotiated bit swap. The channel gains and window are supplied by the bench, not acquired from a full G.dmt startup.
2. **Predict the interference.** `--predict` uses the last 8,192 quiet samples. Estimate the strongest in-band sine on the first 6,144 samples, refining its frequency from the phase change between two halves. Require residual power below 10% of the input on the **withheld** 2,048 samples. Extrapolate from the end of the recording and subtract at R. Do not remove any tones. In the 623 kHz tip case the estimate is **622,999.949 Hz**, with **zero** raw errors on the original allocation. Noise alone, a phase reversal in the validation interval or the 50 Hz control does not qualify.

Prediction relies on a stationary sinusoid over a short recording. It is not an adaptive tracker for drifting carriers, modulated programmes or bursts. Real analogue clipping occurs before digital subtraction and cannot be undone this way.

## How the two modes interact

The ordinary [copper model](copper-sim.md) has one differential voltage per port. This extension uses two modal voltage/current pairs:

```text
Vd = Vtip − Vring             Id = (Itip − Iring)/2
Vc = (Vtip + Vring)/2         Ic = Itip + Iring
```

These definitions preserve instantaneous power. The line ends have 50 Ω per conductor to earth, equivalent to 100 Ω differential and 25 Ω common. The differential cable uses the same G.996.1 constants as before. The common cable **assumes** no mutual inductance, one quarter the differential series impedance and twice the per-leg earth capacitance (40 nF/km per leg by default). Differential constants alone cannot determine common-mode propagation. This is a sensitivity experiment, not a measured common-mode cable model.

At a series joint, the voltage-drop matrix multiplying `(Id, Ic)` has diagonal terms `Rtip + Rring` and `(Rtip + Rring)/4`; both off-diagonal terms are `(Rtip − Rring)/2`. Splitting the added resistance evenly makes these coupling terms vanish. An earth conductance `G` gives a shunt admittance matrix with diagonal `G/4, G` and off-diagonal `+G/2` on tip or `−G/2` on ring. Solving with the impedances looking both ways from the discontinuity gives the through response **and** the converted voltage; the interference is not an arbitrary differential noise multiplier.

`mixed_pair.Line.push()` takes differential C and R launches plus optional `common_c` and `common_r` arrays on the same sample clock. It returns the two differential receiver voltages. Mixed transfers C-common→R-differential and R-common→C-differential need not match: reversing the direction without exchanging the modes is not a reciprocity test. Both signal paths retain history across calls and share scheduled fault changes. The present geometry permits one joint or one passive earth contact between two uniform arms, not an arbitrary four-wire network.

[Tests](../../test_mixed_pair.py) check DC dividers, the independent low-frequency nodal meter with matched end loads, all four sampled conversion paths, conductor reversal, block boundaries, transition timing, quiet-screen recovery and prediction rejection. The 1 kHz balance test in the metallic article uses a different far-end termination; it must not be substituted directly for conversion at 623 kHz.
