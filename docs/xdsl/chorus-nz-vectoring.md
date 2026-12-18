[xDSL wiki](README.md) · [NZ DLM and band plans](chorus-nz.md) · [Speed comparisons](chorus-nz-speeds.md) · [G.INP](ginp.md)

# Chorus VDSL2: what did “other lines protected” mean?

In a Chorus diagnostic example the **same line** had retransmission active both ways, protected neighbouring lines both ways, but showed vectoring gain **only downstream**. These are three different questions: can the cabinet suppress interference **from** this line, can it suppress interference **into** this line, and can the link retry corrupted data?

## Read the operator's own line statistics

The [September 2017 Chorus vectoring FAQ](https://web.archive.org/web/20180206215035id_/https://sp.chorus.co.nz/chorus/files/files/VDSL2_Vectoring_FAQs.pdf), pp. 1–2, includes two eSPM screenshots. The original has **upstream first**; this table puts download first. These aren't identified as before/after measurements of one pair.

| eSPM field | Enabled example, down / up | Disabled example, down / up |
| --- | --- | --- |
| Vectoring operating mode | With gain and other lines protected / Other lines protected | — / — |
| Actual RTX mode | in use / in use | not in use, Forbidden / same |
| Noise margin, dB | 9.3 / 8.8 | 6.3 / 7.1 |
| Actual PSD, dBm/Hz | −53.4 / −70.5 | −52.4 / −78.3 |
| Output power, dBm | 14.9 / −8.6 | 15.9 / −16.4 |
| Conventional FEC actual bitrate, kbit/s | — / — | 64,211 / 12,349 |
| Conventional INP, symbols | — / — | 1 / 1 |
| Conventional interleaving delay, ms | — / — | 6 / 7 |
| RTX actual net data rate, kbit/s | 72,834 / 13,470 | — / — |
| RTX actual expected throughput, kbit/s | 72,098 / 13,334 | — / — |
| RTX attainable net data rate, kbit/s | 77,296 / 13,095 | — / — |
| RTX attainable expected throughput, kbit/s | 76,390 / 12,941 | — / — |
| RTX actual delay, ms | 0 / 0 | — / — |

Three traps when interpreting the screen:

1. A blank conventional bitrate isn't zero sync. On the first line the rates are under **RTX**. Nor does zero displayed delay imply an instantaneous retry. The screenshots provide no retry counts.
2. The enabled line's upstream **attainable** net rate is 375 kbit/s *below* its actual rate. Attainable is an estimate, not a ceiling retroactively imposed on the last sync. See [G.998.4](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) §C.1.4 for calculation methods and assumptions.
3. The interface's directional descriptions aren't the integer G.997.1 §7.5.1.43.1 `ACTVECTORMODE` enumeration. Don't map one label directly to a handshake annex. Likewise, these **VDSL2** screenshots don't establish Chorus activation of [ADSL2+ retransmission](adsl-ginp.md).

### A clue to the missing profile

Both examples report attenuation for US0, US1, DS1 and DS2, not US2 or DS3. More intriguingly, subtract each displayed PSD from its corresponding power. **Both** examples give 68.3 dB downstream and 61.9 dB upstream relative to a 1 Hz bandwidth, despite very different upstream powers.

If the reported density is a linear-power average over the occupied bandwidth, `P = PSD + 10 log10(B_Hz)`. Compare the implied bandwidths with the candidate grid:

```python
from phy import g993_2
print('eSPM', *(round(10**(db/10) / 1e6, 3) for db in (68.3, 61.9)))
for name in ('8b', '17a'):
    p = g993_2(name, '998ADE17')
    print(name, *(round(len(band)*p.spacing / 1e6, 3)
                  for band in (p.downstream, p.upstream)))
```

| Source | Down MHz | Up MHz |
| --- | ---: | ---: |
| Implied by either screen | 6.761 | 1.549 |
| 8b candidate grid | 6.913 | 1.565 |
| 17a candidate grid | 12.575 | 5.063 |

That's consistent with **8b-like spectral use**, not proof of a negotiated profile. Display rounding, excluded tones, power averaging and a partially used wider profile matter. The two fields may even be derived from one another. Don't enter the displayed average as a flat per-tone launch mask.

### Why exactly 736 and 136 kbit/s less?

G.998.4 Table 9-2 defines unlimited expected throughput as `NDR × (1 − RTxOH)` and then applies an ETR ceiling. For a candidate configuration with no REIN allowance, 1% SHINE allowance and the specified `0.0001` stationary term:

```python
for ndr, etr in [(72834, 72098), (13470, 13334)]:
    assert round(ndr * (1 - .010 - .0001)) == etr
    print(ndr - etr)  # 736, 136 kbit/s
```

That's a close fit in **both** directions, not a recovered configuration or a measurement of lost traffic. Applying the same factor to the *attainable* numbers does **not** reproduce that row. Check [retransmission counters](ginp.md) over time for actual activity.

## What changed between the two trials?

- **September 2017:** The [Chorus zero-touch white paper](https://web.archive.org/web/20180206215031id_/https://sp.chorus.co.nz/chorus/files/files/VDSL2_Vectoring%20white%20paper%20final.pdf), pp. 4–7, describes Nokia ISAMs. Its zero-touch case suppresses downstream leakage from legacy modems into vectored lines without upgrading the legacy modem. It doesn't promise upstream cancellation for that case or higher rates for the legacy customer. A line on a different DSLAM is a different problem: its interfering signal isn't under the same controller. See [vectoring and friendly modems](vectoring.md).
- **20 December 2017:** [Beckenham, Christchurch](https://web.archive.org/web/20190220201417id_/https://sp.chorus.co.nz/product-update/vdsl-vectoring-trial-results): 7,448 lines in 33 cabinets, of which **3,546 were VDSL**. Four activation phases; reported mean downstream gain **12 Mbit/s**. The [first scatter plot](https://web.archive.org/web/20190220201435id_/https://sp.chorus.co.nz/sites/default/files/inline-images/vectoring-trial-chart.png) shows a vertical stack near 108 Mbit/s before, spread widely afterwards. Its dashed ±15% guides label ordinary variation, not confidence intervals. The notice also reports G.INP introduction, so this isn't an isolated vectoring experiment.
- **30 April 2018:** The [second trial and rollout notice](https://web.archive.org/web/20190220201339id_/https://sp.chorus.co.nz/product-update/vectoring-rollout-increase-speed-and-stability-vdsl) describes an automatic legacy group for modems incorrectly claiming compatibility, a **4 ms minimum interleaving setting for non-G.INP modems** because impulse noise became more significant, and 120/30 maxima to work around a DSLAM limitation. The [second plot](https://web.archive.org/web/20190220201358id_/https://sp.chorus.co.nz/sites/default/files/inline-images/vectoring-downstream-rate.png) has horizontal concentrations near the top. Don't assume a plotted sync rate is identical to a service limit or infer a framing factor from those dots.

Cancelling ongoing crosstalk lets training load more bits onto a tone. An independent switching transient hasn't become smaller, so it can still break the more densely packed constellation. [G.INP](ginp.md) deals with that damage; it doesn't estimate or cancel the crosstalk channel.

## Experiment: one neighbour outside the group

```sh
python3 -m tools.nz_vectoring 100 300 800
python3 -m tools.nz_vectoring 300 --suppression 40
python3 -m tools.nz_vectoring 100 --neighbours 1 --suppression 30
```

[The tool](../../tools/nz_vectoring.py) holds the **victim** fixed at 17a/998 on 26 AWG PIC using the [NZ bench's template and framing assumptions](chorus-nz-speeds.md). It changes the residual far-end crosstalk power, not the background noise. This is a sensitivity study, not a vector processor or a fit to Chorus's charts.

Start with ten equal contributors to **one** G.996.1 aggregate. With illustrative 20 dB suppression a coordinated path retains 1% of its power. Leave one alone and the residual fraction is `(1 + 9 × 0.01)/10 = 10.9%`, only 9.63 dB suppression overall. Real coupling needn't be equal. Splitting the binder into two separately scaled G.996.1 aggregates would change the initial noise because its population scaling is nonlinear.

| Treatment of the ten neighbours | FEXT remaining down/up | 300 m framed Mbit/s | 800 m framed Mbit/s |
| --- | ---: | ---: | ---: |
| `off`: none cancelled | 100% / 100% | 44.10 / 16.04 | 22.00 / 5.82 |
| `foreign`: one uncontrolled both ways | 10.9% / 10.9% | 76.64 / 29.10 | 32.01 / 8.94 |
| `down-help`: tenth controlled downstream only | 1% / 10.9% | 106.72 / 29.10 | 38.20 / 8.94 |
| `full`: all coordinated both ways | 1% / 1% | 106.72 / 43.48 | 38.20 / 10.33 |

At 300 m, increasing suppression on nine paths from 20 to 40 dB with the tenth uncontrolled only moves download **76.64 → 77.90**. Bringing that tenth path under downstream control at the original 20 dB instead gives **106.72**.

At 100 m, `down-help` and `full` give **127.37/35.87** and **127.37/50.59**. Applying a simple 120/30 ceiling after framing makes them look identical. The last command gives an even sharper example: compare the old **uncapped** `off` upload of 30.75 with `full` capacity of 65.67 capped to **30**. A speed decrease needn't mean the physical channel got worse. The tool doesn't simulate how a DSLAM negotiates a limit, the trial's G.INP framing, or the 4 ms fallback.
