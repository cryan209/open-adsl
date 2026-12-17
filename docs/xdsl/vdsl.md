[xDSL wiki](README.md) · [ADSL](adsl.md) · [Line statistics](line-stats.md)

# VDSL and VDSL2

**VDSL** stands for *very-high-speed digital subscriber line*. A router labelled “VDSL” often means VDSL2. Check the negotiated recommendation: [G.993.1](https://www.itu.int/rec/T-REC-G.993.1/en) is first-generation VDSL; [G.993.2](https://www.itu.int/rec/T-REC-G.993.2/en) is VDSL2. First-generation VDSL even had a [QAM alternative to DMT and an unacknowledged bit-swap option for DMT](early-dsl.md#vdsl-before-vdsl2). The rest of this page describes VDSL2.

Higher frequencies give a short copper pair room for many more tones than ADSL2+. They also tend to suffer more loss as cable length increases. Moving the DSLAM from the exchange to a nearby cabinet can therefore make a bigger difference than changing the modem.

## Profile, band plan and service rate

A modem might show **17a**, **998ADE17** and **80/20 Mbit/s**. Those answer three different questions:

* **Profile:** What capabilities and limits apply, including tone spacing, highest usable tones and transmit power?
* **Band plan:** Which parts of the spectrum carry each direction?
* **Service rate:** What downstream and upstream rates has the operator provisioned? Even a capable line may be capped below its attainable rate.

| Profile | Approximate spectrum | Tone spacing |
| --- | --- | ---: |
| 8a–8d | 8 MHz class | 4.3125 kHz |
| 12a, 12b | 12 MHz class | 4.3125 kHz |
| 17a | 17.664 MHz | 4.3125 kHz |
| 30a | 30 MHz | 8.625 kHz |
| 35b | 35.328 MHz | 4.3125 kHz |

The number isn't a speed in Mbit/s. See [the 17a speed calculation](speed-limits.md) for how to count the two directions separately. Even profiles in the same frequency class can differ in power limits. **30a** is an important exception when converting a tone number to frequency. The bench's [profile table](../../phy.py) covers 8a through 30a, not 35b.

[G.fast](gfast.md) is a different standard, not the next VDSL2 profile. It keeps DMT but alternates upstream and downstream in time rather than assigning separate bands.

## Reading the bands

Here's the bench's 17a example using the 998ADE17 plan with the low upstream band enabled. **US** is upstream; **DS** is downstream. Edges are nominal, not instructions to transmit at full power right up to each boundary.

| Band | Frequency (MHz) | Direction |
| --- | ---: | --- |
| US0 | 0.025–0.138 | Up |
| DS1 | 0.138–3.75 | Down |
| US1 | 3.75–5.2 | Up |
| DS2 | 5.2–8.5 | Down |
| US2 | 8.5–12 | Up |
| DS3 | 12–17.664 | Down |

A downstream-only plot should have gaps at US1 and US2. They aren't faults. To see why the plan matters, try tone 800 at 3.45 MHz. The bench's 997 plan puts the first downstream boundary at 3 MHz instead of 3.75 MHz:

```sh
python3 - <<'PY'
import phy
for plan in ('998ADE17', '997'):
    p = phy.g993_2('17a', plan)
    print(plan, 800 * p.spacing / 1e6, 'MHz',
          'down' if 800 in p.downstream else 'up' if 800 in p.upstream else 'unused')
PY
```

Expect **down** on 998ADE17 and **up** on 997. See G.993.2 Table 6-1 and Annex B Table B.1 for the profile and band-plan definitions. The bench's `997` key stops at 12 MHz. For a full 17a comparison including 997E17's extra bands, see [Chorus NZ's 997 to 998ADE migration](chorus-nz.md).

A gap inside a band can also be a deliberate [radio protection notch](phoneline-lan.md#a-notch-can-protect-a-radio-not-the-modem), not a fault on the pair.

## Why neighbouring lines matter

Signals leak between pairs in the same cable. A new subscriber can raise the noise floor on an existing line without changing its length. Several techniques address different parts of the problem:

* [Upstream power back-off (UPBO)](power-backoff.md) limits the power of short loops to protect longer loops at the DSLAM. Downstream back-off can instead protect exchange-fed lines passing a cabinet.
* [Vectoring](vectoring.md) (G.993.5) coordinates a group of lines to cancel far-end crosstalk between them. It can't generally cancel interference from unrelated transmitters outside the group.
* [G.INP retransmission](ginp.md) resends damaged data units. It helps with bursts of noise rather than removing the coupling between pairs. In the optional [L2.2 keep-alive state](vdsl-low-power.md) retries stop and most downstream symbol positions go quiet.

If a burst of interference affects hundreds of tones, [Save Our Showtime (SOS)](link-events.md) can cut the rate in groups of tones to avoid a retrain.

For the bench, compare the simplified [VDSL2 link](../../vdsl2_link.py) with [VDSL2 initialization](../../vdsl2_init.py) and [online reconfiguration](../../vdsl2_olr.py). The presence of a feature in this article doesn't imply the simulator implements it.
