[xDSL wiki](README.md) · [ADSL](adsl.md) · [VDSL2](vdsl.md) · [Packet overhead](transport.md)

# How fast can one DSL pair go?

**8, 12 and 24 Mbit/s are familiar downstream service figures, not three absolute physical limits.** For a precise answer, fix the direction, usable tones, bits per tone and framing. A perfect line can fill the available tones. It can't create more of them or remove mandatory overhead.

## One concrete answer: a perfect split-band line

Assume a single pair, the frequency split below, one reserved downstream pilot, no trellis coding and 15 bits on every remaining tone. These are **gross mapped rates** before DSL framing, not modem sync rates. All rates here use decimal Mbit/s.

| Mode | Downstream data tones | Gross down | Gross up (tones 7–31) |
| --- | ---: | ---: | ---: |
| ADSL (G.dmt) | 33–255 except 64: 222 | 13.320 | 1.500 |
| ADSL2 | Same split and pilot assumption: 222 | 13.320 | 1.500 |
| ADSL2+ | 33–511 except 64: 478 | 28.680 | 1.500 |

These are the [bench's Annex A tone selections](../../phy.py) for G.dmt and ADSL2+, with the ADSL2 row calculated for comparison. ADSL2 and ADSL2+ can also carry data on the pilot in showtime under the appropriate negotiated format (G.992.3 §8.8.1.2, `FMT_C-PILOT`). That would add at most another 60 kbit/s to these examples.

The arithmetic is easiest to see on ADSL2+:

```text
511 − 33 + 1 − 1 pilot = 478 payload tones
478 × 15 bits          = 7,170 bits per data symbol
7,170 × 4,000          = 28,680,000 bit/s
```

The [4,000 data symbols/s](signals.md) already account for sync symbols. The 4.3125 kHz tone spacing isn't the multiplier. The extra octave alone adds at most `256 × 15 × 4,000 = 15.36 Mbit/s` in this example.

## What if we remove the frequency split?

G.992.3 Table 7-8 bounds the total bits per data symbol across latency paths by `15 × (NSC − 1)`, where `NSC` is the number of subcarriers for that direction. Index zero is DC. G.992.5 extends the downstream grid. This gives **outer bounds** before applying the actual permitted tone set:

| Direction and mode | NSC | At most bits/data symbol | Gross upper bound |
| --- | ---: | ---: | ---: |
| ADSL2 downstream | 256 | 3,825 | 15.300 Mbit/s |
| ADSL2+ downstream | 512 | 7,665 | 30.660 Mbit/s |
| ADSL2/2+ Annex A upstream | 32 | 465 | 1.860 Mbit/s |
| ADSL2/2+ Annex M upstream | 64 | 945 | 3.780 Mbit/s |

**30.660 Mbit/s is a mathematical bound, not a possible Annex A service offer.** It counts even low tones normally left for telephone service and upstream. [Overlapped operation with echo cancellation](echo-cancellation.md) can reuse some frequencies, but power masks, filters and excluded tones still apply. The direction maxima aren't a simultaneous down/up service pair.

For example, extending upstream from tones 7–31 to 7–63 would give 57 tones, or **3.420 Mbit/s gross**. That's an illustrative split, not a rule for every Annex M submode. If the extra tones come out of the downstream allocation, the extra upload costs download capacity.

## Why does original ADSL so often stop at 8,128 kbit/s?

G.992.1 §7.6.4 explains a second limit: a Reed–Solomon codeword is at most 255 bytes. With one codeword per frame on one latency path:

```text
255 bytes × 8 × 4,000 frames/s = 8,160 kbit/s including overhead
254 bytes × 8 × 4,000 frames/s = 8,128 kbit/s with one byte reserved
```

The second line illustrates a familiar low-overhead configuration. More parity or framing reduces the bearer rate. This is why a modem can have signal quality to spare yet hit a sharp ceiling.

The same clause defines optional **S = 1/2** for downstream AS0 on the interleaved path. Two codewords fit in one frame, raising that path's framing ceiling to `510 × 8 × 4,000 = 16.320 Mbit/s`. It doesn't double the tones. On the split-band example above, **13.320 Mbit/s gross** would bind first, even with that option. Neither number is a promise of net sync. In the [shared-tone experiment](echo-cancellation.md), enabling both overlap and half-S produced **8,448 kbit/s downstream** in the G.dmt simulator.

A later exception is [G.992.1 Annex I](gdmt-annexes.md). It extends the grid to 2.208 MHz and adds an optional three-codeword mode whose mux-rate formula reaches **24,448 kbit/s**. That's a different calculation from the similarly numbered ADSL2+ requirement below.

## Why do ITU tables say 14,656 and 24,432 kbit/s?

The informative Appendix V in each of G.992.3 and G.992.5 gives configuration rules for controlling differential delay in a bonding group. Read the rows as limits **under those rules**, per member line. For example, with the 1 ms delay setting and minimum impulse noise protection of zero:

| Recommendation | Downstream (Table V.1) | Upstream (G.992.3 V.2 / G.992.5 V.3) |
| --- | ---: | ---: |
| ADSL2 | 14,656 kbit/s | 3,520 kbit/s |
| ADSL2+ | 24,432 kbit/s | 3,520 kbit/s |

These aren't universal caps. The upstream column alone exceeds the entire Annex A upstream grid. Conversely, other framing choices can exceed those table entries. Always check the annex, delay, protection and number of bits the endpoints support.

For a real profile requiring **two symbols of INP at no more than 8 ms delay**, see [Telecom NZ's 2012 test configuration](telecom-nz-adsl-profile.md). The optional ADSL2+ 24,000-byte interleaver capability changes what fits even when the copper and bit budget stay the same.

## Reproduce a result above 24 Mbit/s

Run from the repository root:

```sh
python3 adsl2plus_link.py --metres 100 --noise -150 --framed 4
```

On this deliberately quiet simulated loop the receiver loaded all 478 downstream data tones to 15 bits. Both directions delivered all four test packets.

| Direction | Gross mapped | Net bearer with the bench's framing |
| --- | ---: | ---: |
| Down | 28.680 Mbit/s | 26.872 Mbit/s |
| Up | 1.500 Mbit/s | 1.394 Mbit/s |

The downstream path uses 16 parity bytes per 255-byte codeword plus framing overhead. To isolate that cost, keep the same bit budget but ask the [framing calculator](../../pmstc.py) for a single path without parity or interleaving:

```sh
python3 - <<'PY'
import pmstc
for name, nsc, tones in [('ADSL2', 256, 222), ('ADSL2+', 512, 478)]:
    cfg = pmstc.choose(15 * tones, 'down', nsc, r=0, d=1)
    print(name, round(float(cfg.paths[0].net_rate()) / 1e6, 3), 'Mbit/s')
PY
```

This gives **13.311 and 28.671 Mbit/s** respectively. It's a framing calculation, not another transmission test. The simplified [link model](../../adsl2plus_link.py) doesn't demonstrate commercial interoperability or predict live copper performance. Even the net bearer still carries [ATM and higher-layer overhead](transport.md).

## VDSL2: why 17a doesn't mean 100 Mbit/s

Use the same method but count each direction's bands separately and use the correct symbol cadence. In the [17a/998ADE17 model](vdsl.md) with US0 enabled, there are 2,916 downstream and 1,174 upstream candidate tones. With one sync symbol per 256 data symbols, the model's ideal bounds are:

```text
Down: 2,916 × 15 × 4,000 × 256/257 ≈ 174.28 Mbit/s
Up:   1,174 × 15 × 4,000 × 256/257 ≈  70.17 Mbit/s
```

These are all-tones-full calculations, not achievable-rate claims. Change the plan, power masks or US0 setting and the answer changes. The minimum bidirectional net data rate capability in G.993.2 Table 6-1 is a **required capability**, not a downstream cap. Vectoring can recover bits lost to crosstalk; it can't raise the 15-bit assumption used here.

## Is there a limit to the copper itself?

Not a single bit rate independent of bandwidth, signal power and noise. For an ideal channel with flat signal-to-noise ratio and additive white Gaussian noise, Shannon's capacity is `B × log₂(1 + SNR)` bit/s, with bandwidth `B` in Hz and SNR as a linear ratio. DSL has different SNR on each tone. A modem also needs coding margin and is limited by its constellation, framing and negotiated settings. A higher-frequency standard or a second bonded pair changes the problem.

**Primary sources:** [pinned ITU editions](../../specs/README.md), especially G.992.1 §7.6.4, G.992.3 Tables 7-7 and 7-8, G.992.3/5 Annexes A and M and Appendix V, and G.993.2 §§6 and 10. See also [how the bench handles these standards](../../specs/COVERAGE.md).
