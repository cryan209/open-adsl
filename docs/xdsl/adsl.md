[xDSL wiki](README.md) · [VDSL](vdsl.md) · [Line statistics](line-stats.md)

# ADSL, ADSL2 and ADSL2+

The **A** means *asymmetric*: more capacity is normally available towards the subscriber. On a shared voice line, analogue calls occupy the bottom of the spectrum. A filter keeps DSL energy out of the telephone and stops the phone's changing electrical load from disturbing DSL. The modem must see the DSL frequencies, so it doesn't go behind the phone's low-pass filter. See [splitters and microfilters](splitters.md) for what that filter must do and why every phone needs one. See [why the original power mask protects V.90 and what else the filter may need to pass](telephone-coexistence.md).

## What changed between generations?

| Mode | Common downstream headline rate | What changed |
| --- | ---: | --- |
| G.dmt | 8 Mbit/s | Splits the channel into hundreds of narrow tones |
| ADSL2 | 12 Mbit/s | More flexible framing, improved diagnostics and optional seamless rate adaptation |
| ADSL2+ | 24 Mbit/s | Adds a second octave of downstream spectrum to ADSL2 |

These are familiar service figures, not [absolute limits](speed-limits.md) or expected download rates. On a noisy or long loop, two generations may deliver nearly the same rate.

### Why the plus can make little difference

In the bench's Annex A frequency-division examples, each step in tone number adds 4.3125 kHz. The new tones go **above** the old ones. The existing ones don't get wider.

```text
Tone number       7–31      33–255          256–511
G.dmt             upstream  downstream      —
ADSL2+            upstream  downstream      extra downstream
```

These are candidate regions from [phy.py](../../phy.py), not a bit allocation. Some tones carry a reference signal or no bits at all. [Echo-cancelled ADSL](echo-cancellation.md) can use tones 7–31 in **both directions at once** in the bench.

Suppose a modem reports ADSL2+ but its [bits-per-tone plot](line-stats.md) falls to zero by tone 240. It isn't getting payload from the extra octave. Check whether those tones arrive weakly or face high noise before blaming mode negotiation. Conversely, just **one** extra bit on each of 200 tones at 4,000 data symbols/s adds 800 kbit/s before overhead.

## Annexes describe operating conditions

An annex letter only makes sense alongside a recommendation. **G.992.1 Annex B** and **G.993.2 Annex B** aren't names for the same frequency plan.

| ADSL annex | What it accommodates |
| --- | --- |
| A | Plain old telephone service (POTS) below DSL |
| B | ISDN on the pair; leaves more low-frequency spectrum for the underlying service |
| [C](gdmt-annexes.md) | Operation in a cable alongside time-compression multiplexed ISDN; interference changes with the ISDN timing |
| [H (G.992.1)](gdmt-annexes.md) | Synchronized symmetric DMT, taking turns around the ISDN interference |
| [I (G.992.1)](gdmt-annexes.md) | Short-loop operation up to 2.208 MHz alongside time-compression multiplexed ISDN |
| J (ADSL2/2+) | All-digital operation with extended upstream use of low frequencies |
| [L (ADSL2)](reach-extended.md) | Reach Extended ADSL2 over POTS; concentrates power below 552 kHz with split or overlapping directions |
| M (ADSL2/2+) | Extends upstream above the usual Annex A split, potentially trading downstream capacity for upload speed |

Annex M doesn't create more spectrum. Moving the split can give away some of the strongest downstream tones. Both endpoints and the operator's configuration must allow the change.

## Can ADSL use G.INP?

ADSL2 and ADSL2+ can negotiate [downstream retransmission over ATM or PTM](adsl-ginp.md). The return channel uses 24 bits of every upstream data frame. A data interleaver depth of one is normal in this mode, not evidence that protection is disabled. The [packet experiment](adsl-ginp-lab.md) shows why retry memory matters even when there's plenty of SNR.

## Try it

Run these from the repository root. Change only the simulated loop length and compare the downstream and upstream results separately.

```sh
python3 adsl2plus_link.py --metres 1000 --noise -125
python3 adsl2plus_link.py --metres 3000 --noise -125
```

| Simulated loop | Loaded downstream tones | Gross downstream | Gross upstream |
| --- | ---: | ---: | ---: |
| 1,000 m | 478 | 23.428 Mbit/s | 1.500 Mbit/s |
| 3,000 m | 114 | 2.492 Mbit/s | 1.280 Mbit/s |

In this run the highest loaded downstream tone fell from 511 to 148. At 3,000 m **none of the extra ADSL2+ tones carried bits**, while all 25 upstream tones still carried data. This is a [physical-layer experiment](../../adsl2plus_link.py), not a prediction for a particular address. For the full sequence modelled here, see [ADSL2+ initialization](../../adsl2_init.py) and [transferring files over an established connection](adsl-files.md). For G.dmt see [regional implementations](../../specs/REGIONAL.md) and the [illustrated ADSL field guide](../ADSL-FACTS.md).
