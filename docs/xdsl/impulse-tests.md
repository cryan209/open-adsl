[xDSL wiki](README.md) · [Line statistics](line-stats.md) · [Loop reach](loop-reach.md)

# Two 50 mV impulses, two different outcomes

On the Open ADSL G.dmt bench, one standardized impulse caused **zero errors in 15 injections**. Another at the same nominal peak caused **15 out of 15** to disturb downstream payload. Changing the interleaver depth brought that second count back to zero. Two things matter here: how much of the disturbance reaches the receiver's band, and how the affected bytes are distributed across error-correcting codewords.

## The ITU published the actual samples

[G.996.1 (02/2001)](https://www.itu.int/rec/T-REC-G.996.1-200102-I/en) §8, Tables 35 and 36, lists two voltage sequences at 160 ns intervals, equivalent to 6.25 million samples/s. All 620 entries in [g9961.py](../../g9961.py) match the tables by interval number. These aren't single bad samples or rectangular bursts of white noise.

| Quantity | Impulse 1 | Impulse 2 |
| --- | ---: | ---: |
| Samples, including padding | 140 | 480 |
| Record length (`N × 160 ns`) | 22.4 µs | 76.8 µs |
| Largest absolute table value | 23.4959 mV | 46.7487 mV |
| DFT energy below 1.104 MHz | 12.4% | 69.2% |
| Peak after bench filtering and resampling, for a 50 mV input peak | 11.52 mV | 50.25 mV |

The last two rows are calculations, not ITU limits. Here's a direct, unpadded discrete Fourier transform (DFT) of each finite record. Counting positive and negative frequencies makes the fraction relative to the whole record. The second calculation uses the bench's windowed-sinc filter and the G.dmt sampling rate.

```python
from cmath import exp, pi
import g9961

for number, x in g9961.IMPULSES.items():
    n = len(x)
    power = [abs(sum(v * exp(-2j*pi*k*j/n) for j, v in enumerate(x)))**2
             for k in range(n)]
    low = sum(p for k, p in enumerate(power)
              if min(k, n-k) * 6_250_000 / n < 1_104_000)
    wave = g9961.impulse(number, 2_208_000, peak_mv=50)
    print(number, f'{low/sum(power):.1%}', f'{max(map(abs, wave)):.2f} mV')
```

`peak_mv` scales the **source table**, not the filtered result. A filter can even produce a slight peak overshoot. The DFT fraction counts *all* frequencies below the Nyquist edge, including unused tones. It's not a prediction of how many data bits will fail. For example, the largest positive-frequency DFT bin of impulse 1 is around **2.054 MHz**, outside conventional Annex A G.dmt but inside the [ADSL2+ grid](adsl.md). The G.dmt results below shouldn't be extrapolated to that receiver. The [ADSL2+ follow-up](plus-impulses.md) tests both tone allocations on the same receiver and counts delivered packets.

## Reproduce the payload experiment

Run from the repository root. This uses the existing [Annex F bench](../../annex_fg.py), Category I loop T#7 (4,116 m of 26 AWG), with the impulse test's crosstalk setting. `impulse_trial` initializes the simulated link and counts injections followed by a downstream payload error, not individual bad bytes.

```python
import annex_fg as af

case = next(c for c in af.impulse_cases() if c.name == 'F cat I T#7')
for deep in (False, True):
    cfg = af.impulse_option(case, deep).down
    for number in (1, 2):
        hit, before = af.impulse_trial(case, number, 50, count=15, seed=1, deep=deep)
        print(cfg.s, cfg.depth, number, round(15 * hit), before)
```

| Downstream `S` | Depth `D` | Impulse 1 hits | Impulse 2 hits | Errors before first injection |
| ---: | ---: | ---: | ---: | ---: |
| 4 | 4 | 0/15 | 15/15 | 0 in both runs |
| 4 | 64 | 0/15 | 0/15 | 0 in both runs |

Interleaving doesn't shrink the voltage spike. It distributes nearby corrupted bytes over more Reed–Solomon codewords so fewer may need repair in any one word. The cost is delay: the `S × D / 4` term increases from **4 to 64 ms** here. That's one delay component, not a round-trip ping time. See [G.992.1](https://www.itu.int/rec/T-REC-G.992.1/en) §7.6 and the [bench coverage notes](../../specs/COVERAGE.md) for the distinction between the Annex F crosstalk and impulse tests.

**This is a fixed-level comparison, not a compliance test.** The simulator uses a tone-domain channel, a repeatable random schedule, downstream injection and six superframes (102 ms) between events. The laboratory procedure requires at least one second, multiple amplitudes and random phase. Zero hits in 15 attempts doesn't imply immunity.

## The field estimate weights one waveform much more heavily

G.996.1 §5.1.3.2 asks for the amplitude `u` at which about half the injections of a given waveform cause errors. Call those two thresholds `u1` and `u2`, in mV. The estimated probability of an errored second is:

```text
E = 0.0037 × P(u1) + 0.0208 × P(u2)

P(u) = 25 / u²      for 5 to 40 mV
       0.625 / u    above 40 mV
```

The two expressions meet at 40 mV. The target is **E < 0.14%**. Consider two hypothetical receivers that simply exchange their thresholds:

| Threshold 1 | Threshold 2 | Estimated errored seconds | Meets target? |
| ---: | ---: | ---: | --- |
| 15 mV | 40 mV | 0.0736% | Yes |
| 40 mV | 15 mV | 0.2369% | No |

The second waveform carries about **5.62 times** the statistical weight of the first. This is separate from the spectral difference measured above. It's a historical model based on measurements at several sites (§5), not a universal law of copper noise. The fixed-level trial alone doesn't give either threshold.

[Check the calculation](../../g9961.py) with `errored_second_probability(15, 40)` and the reversed arguments. [Broadband Forum TR-067 Issue 2](https://www.broadband-forum.org/pdfs/tr-067-2-0-0.pdf) Table A.1.3.1 calls for both waveforms at both ends of the loop, despite naming only Test Impulse 1 in the heading. The procedure, not just the title, matters.
