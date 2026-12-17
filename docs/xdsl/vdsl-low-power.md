[xDSL wiki](README.md) · [VDSL2](vdsl.md) · [G.INP](ginp.md) · [ADSL2 power management](link-events.md#adsl2-waking-up-without-a-retrain)

# VDSL2 can go quiet for 55 symbols at a time

A downstream VDSL2 recording with regularly spaced bursts of **nine active positions followed by 55 quiet ones** needn't be a modem repeatedly losing sync. It's the pattern specified for the optional **L2.2** keep-alive state. Look in [G.998.4 (11/2018) Annex E](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en), the retransmission recommendation, not just the base VDSL2 specification.

This edition specifies downstream low-power operation. It leaves upstream low-power operation for further study. Vectoring is neither required nor prohibited. These are capabilities to negotiate, not evidence that a particular cabinet uses them.

## Two steps down, two steps back

```text
L0  ←→  L2.1  ←→  L2.2
full     continuous   scheduled bursts
```

There is no direct L0 ↔ L2.2 procedure. The two intermediate transitions solve different problems:

- **L2.1:** keep sending symbols continuously but reduce power per tone, the number of active tones, or both. Intended traffic includes voice over IP and keep-alives. Protection against isolated bursts may fall to zero, but the configured minimum against repetitive interference must still be met.
- **L2.2:** keep the L2.1 bit loading, active tones and fine gains at entry. Save additional power by transmitting only at scheduled times. This is for keep-alives when there's no user activity.

The L2.1 entry decision uses incoming traffic from higher layers, measured in complete seconds, **not the sync rate**. Its threshold is 75% of the configured minimum L2.1 expected throughput. For a 2,048 kbit/s minimum, traffic must stay below 1,536 kbit/s for longer than the configured entry time. A second at or above the threshold resets the timer. The timer starts after the first below-threshold second (§E.3.1.1).

For L2.2, the transmitter must have received no higher-layer data for **more than 500 ms** and assessed the channel as sufficiently stable. It requests entry; the receiver can reject it. An idle application alone doesn't prove the modem changed state.

## What to look for in a recording

Section E.3.2 divides the 256 downstream data positions of each superframe into four identical groups. In each group the first nine positions carry data and the other 55 have zero constellation values on **all** subcarriers.

```text
Group    Data positions    Quiet positions
  0           0–8               9–63
  1          64–72             73–127
  2         128–136           137–191
  3         192–200           201–255
```

That's **36 active and 220 quiet data positions**. At an average 4,000 data positions/s, a superframe spans 64 ms. Don't treat the sync symbol as a 257th data position. In a recording, the separate sync position also means the four group starts aren't perfectly equidistant across the superframe boundary.

The active fraction is `9/64 = 14.0625%`. If active symbols have the same mean energy as in L2.1 and quiet positions contribute none, `10 log₁₀(9/64) ≈ −8.52 dB` for the **data positions alone**. This is neither a measured drop in wall-plug consumption nor a guarantee of 14% application throughput. It excludes sync signalling, analogue circuitry and the rest of the modem.

At entry or exit, `L2-SYNCHRO` occupies the sync position and the first nine positions of group 0, replacing those nine data symbols. Without vectoring the marker starts with an inverted sync symbol; with G.993.5 vectoring it starts with a sync symbol with inverted **flag tones** instead (§§E.3.1.1, E.3.2). The quiet pattern describes steady operation, not the entire transition.

## The counter trap

The equipment continues framing [data transfer units](ginp.md), but **retransmission is disabled in both directions** during L2.2. Transmitters ignore return-channel requests. The specified FEC and CRC anomalies and low-throughput defects don't occur in this state. Expected throughput, error-free throughput and actual retransmission delay are undefined; the error-free bit tally at the specified receiver reference point counts zero.

That distinction matters when interpreting logs. A flat CRC counter during L2.2 is not proof of a clean pair, and a zero contribution to the error-free bit tally doesn't mean the keep-alive path disappeared. The receiver still monitors the channel. If it detects repetitive electrical impulse noise (REIN), it requests a return to L2.1.

Table E.16 distinguishes two receiver requests. The second message octet is `07` hex in both cases; the third is `01` for online reconfiguration or `02` for REIN. A falling margin can therefore cause a wake-up **without a new download**. Once the exit is complete the line is back in L2.1, not necessarily at full power.

## Don't apply these rules to ADSL2

[ADSL2's L2](link-events.md#adsl2-waking-up-without-a-retrain) is a different procedure. In this edition of G.998.4, §§A.3.5 and B.3.5 explicitly say that ADSL2 and ADSL2+ L2 operation **with G.INP enabled** isn't supported. The same recommendation that documents this restriction also defines the VDSL2 low-power states above.

These are standard-derived timing and energy calculations. Open ADSL doesn't simulate this low-power state machine.
