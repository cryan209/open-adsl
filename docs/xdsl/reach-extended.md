[xDSL wiki](README.md) · [Echo-cancelled ADSL](echo-cancellation.md) · [Speed limits](speed-limits.md)

# Reach Extended ADSL2: when is a shared tone worth it?

On a long line, the frequencies you most want for download are the ones already carrying upload. **G.992.3 Annex L** (READSL2) gives the network four ways to handle that trade. Two keep the directions separate. Two let both modems talk over each other, much like duplex V.34.

There's a catch. The signal returning from the other end weakens with every kilometre. Leakage from your own transmitter can travel just a few centimetres inside the modem. **The longer the line, the more valuable the low tones become and the harder they are to share.**

## Four modes, not a single long-line switch

The grid still has 256 downstream and 32 upstream positions at 4.3125 kHz spacing. Annex L changes the distribution of power on that grid. All four modes coexist with analogue telephone service.

| Mode | Downstream passband (kHz) | Upstream passband (kHz) | Support within Annex L |
| --- | ---: | ---: | --- |
| 1 | 138–552 | 25.875–103.5 | Mandatory, split / wide |
| 2 | 138–552 | 25.875–60.375 | Mandatory, split / narrow |
| 3 | 25.875–552 | 25.875–103.5 | Optional, overlap / wide |
| 4 | 25.875–552 | 25.875–60.375 | Optional, overlap / narrow |

The subscriber modem must support modes 3 and 4 together if it supports either. Annex L specifies performance requirements for the mandatory split masks, not the optional overlapping ones. An Annex L device must support Annex A too; the reverse isn't required. **ADSL2+ doesn't double this plan:** G.992.5 leaves Annex L blank.

### Where the power goes

* **Downstream:** the passband ends at 552 kHz, half the usual ADSL2 upper edge. The illustrative split template rises from about −40 dBm/Hz near 138 kHz to −37 dBm/Hz above 276 kHz. That's roughly twice the power per Hz in the upper part, not twice the total power. The passband limits are 19.3 dBm split and 19.4 dBm overlapped.
* **Upstream:** both templates have the same nominal passband power, 12.5 dBm. The wide one spreads it across 77.625 kHz at −36.4 dBm/Hz. Narrowing to 34.5 kHz raises the density to −32.9 dBm/Hz. Check: `10 log₁₀(77.625 / 34.5) ≈ 3.52 dB`.
* **Overlap isn't flat:** the downstream template steps from −40 to −44 to −52 dBm/Hz at 91 and 99.2 kHz before rising again above 138 kHz. In mode 4, frequencies between 60.375 and 138 kHz are inside the downstream passband but outside the narrow upstream passband. Those tones don't all need to be shared.

The templates describe nominal spectral shapes for spectrum management. The mask figures specify limits. A passband edge isn't a brick wall on a real modem.

A real regional choice: [Telecom NZ's 2012 ADSL test profile](telecom-nz-adsl-profile.md) changed from Mode 1 to Mode 2 to reduce interference with Basic Rate ISDN. Tone 20 is one of the upstream tones it gave up.

## Follow tone 20 through six kilometres of copper

Take the [G.996.1 cable model](../../g9961.py), one straight 6 km section of 26 AWG PIC cable, 100 Ω terminations and mode 3. The model gives these insertion losses:

| Tone | Frequency | Loss |
| ---: | ---: | ---: |
| 10 | 43.125 kHz | 55.1 dB |
| 20 | 86.25 kHz | 63.9 dB |
| 33 | 142.3125 kHz | 70.7 dB |
| 64 | 276 kHz | 85.4 dB |
| 128 | 552 kHz | 114.6 dB |

At tone 20 the subscriber receives roughly `−40 − 63.9 = −103.9 dBm/Hz` from the network. Its **own** transmitter starts at −36.4 dBm/Hz. Suppose the hybrid, analogue circuitry and digital echo canceller together give 80 dB of isolation at that frequency:

```text
Wanted downstream signal                    −103.9 dBm/Hz
Residual upstream echo   −36.4 − 80  =       −116.4 dBm/Hz
Signal above residual echo                     12.5 dB
```

The [bit loader](../../bitloading.py) in this experiment needs 9.8 dB gap plus 6 dB margin for one bit. **Even with almost no background noise, this tone fails the 15.8 dB threshold.** It needs roughly 83.3 dB total isolation before counting background noise. With 90 dB it can carry two bits. Mode 4 takes a different approach: tone 20 is outside its upstream passband, so this simplified model has no local upstream echo there.

This is the same frequency that [carried eight downstream bits in the G.dmt experiment](echo-cancellation.md). That run used a different channel. Its training-window power reduction is not a measurement of total isolation at 86.25 kHz.

## Experiment: change only the residual echo

Run the [budget calculator](../../tools/annex_l_budget.py) from the repository root:

```sh
python3 -m tools.annex_l_budget
```

Gross **down / up kbit/s** for the 6 km example, with −140 dBm/Hz white noise. Each row assumes the same isolation at both ends. Ideal means that only local echo has been eliminated.

| Total isolation | Mode 1 | Mode 2 | Mode 3 | Mode 4 |
| --- | ---: | ---: | ---: | ---: |
| 60 dB | 308 / 632 | 308 / 368 | 320 / 0 | 548 / 4 |
| 80 dB | 308 / 632 | 308 / 368 | 380 / 192 | 576 / 152 |
| 90 dB | 308 / 632 | 308 / 368 | 544 / 404 | 660 / 260 |
| 100 dB | 308 / 632 | 308 / 368 | 724 / 568 | 756 / 336 |
| Ideal | 308 / 632 | 308 / 368 | 840 / 632 | 840 / 368 |

Three ways to read the table:

1. **A download gain can hide a larger upload loss.** At 80 dB, changing from mode 1 to 3 gains 72 kbit/s down but costs 440 up. At 90 dB the two totals are nearly tied: 940 versus 948 kbit/s.
2. **The narrower upstream can improve downstream.** At 80 dB mode 4 gets 196 kbit/s more downstream than mode 3. The downstream template didn't change. The subscriber stopped transmitting on part of the shared band.
3. **ADSL can have a larger upstream budget than downstream.** In mode 1 the upstream gets the least attenuated frequencies. These numbers are independent directional budgets, not a negotiated reverse-asymmetric service. A zero in either direction doesn't describe a working link.

### Put ten other lines in the cable

```sh
python3 -m tools.annex_l_budget --neighbours 10
```

Even with ideal local cancellation, mode 3 falls from **840 / 632 to 840 / 16** in this deliberately one-sided stress test. At tone 20 the network receives its subscriber at about −100.3 dBm/Hz. The model predicts about −100.7 dBm/Hz of combined near-end crosstalk from the neighbouring downstream transmitters. That's less than 1 dB of separation. Subtracting the DSLAM port's own waveform cannot remove ten independent signals.

Only network-end NEXT is added here. The unchanged downstream number is by construction. Split modes get an optimistic advantage because this calculation omits spectral skirts and assumes identical plans across neighbours. It's a way to isolate one effect, not a prediction for a real binder.

### Same length, different wire

```sh
python3 -m tools.annex_l_budget --gauge 24
python3 -m tools.annex_l_budget --metres 7500
```

At 6 km the thicker 24 AWG pair loses 44.1 dB at tone 20 instead of 63.9 dB. That's nearly **20 dB** back in the echo budget without changing either modem. At 7.5 km on 26 AWG the split calculation runs out of downstream bits while the ideal overlap case still finds some. Neither result establishes a maximum sync distance. For [sampled split Annex L packet delivery](nz-mode-trials.md), see how a second handshake recovered a 6.1 km call. For published G.dmt reach targets and ADSL2+ runs, see [How far can ADSL go?](loop-reach.md).

## How a modem chooses a mode

The Annex A/L decision is controlled by the network end during G.hs. In a trace, look for the reach-extended PSD masks block under the **Annex A** capability tree:

1. The subscriber advertises supported masks in `CLR`. That's capability, not selection.
2. The network indicates its choice in `CL`. In the first mask octet, bits 1 and 2 select wide or narrow upstream. In the second, bits 1 and 2 select split or overlapping downstream. For example, bit 2 in both selects mode 4.
3. In `MS`, an absent mask block or all-zero mask bits means Annex A. If the subscriber initially proposed shaping for a different upstream mask, the standard permits another `CLR`/`CL` exchange or a new session after recalculation. A repeated handshake needn't mean that the line went noisy.

An unexpected detail: the *informative* automode example in Appendix VII compares ADSL2+ Annex A, ADSL2 Annex A and **Annex L mode 1**. It maximizes **downstream plus upstream net rate**, subject to minima and margins. It neither selects the newest standard automatically nor tries all four reach modes. The gross sums above aren't a substitute for that policy. [Run the net-rate comparison and sampled G.hs exchange](nz-automode.md) to see why changing the permitted upstream mask can change the winner on identical copper.

## What the calculator models

It samples the informative passband templates at tone centres in `(low, high]`, reserves downstream tone 64, and uses 1–15 bits per loaded tone at 4,000 data symbols/s. Desired power is transmit density times squared cable gain. White noise, residual local echo and optional NEXT add in **linear power**, not dB. The per-tone calculation assumes flat densities within a bin and ignores out-of-band energy.

There is no G.hs exchange, training, dynamic power adjustment, coding gain, framing, FEXT, analogue clipping or error test here. Real modems must acquire timing and exchange control messages before any payload flows. See [the tests](../../test_annex_l_budget.py) for template boundaries, integrated passband power and isolation checks.

**Sources:** [G.992.3 (04/2009) and G.992.5 (01/2009)](../../specs/README.md). G.992.3 Annex L Tables L.1 and L.6 define the grids; L.2, L.4, L.7 and L.9 give the templates; Figures L.1–L.4 give the masks. See Table L.11 for the four modes, §§L.3.1–3 for selection, and Appendix VII for automode. The cable and NEXT functions use the bench's G.996.1 model.
