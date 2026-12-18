[xDSL wiki](README.md) · [VDSL2 profiles](vdsl.md) · [Power back-off](power-backoff.md) · [Echo lab](echo-lab.md)

# How does VDSL2 vectoring learn what to cancel?

The cabinet knows what it sent on every coordinated downstream pair. It **doesn't** automatically know how much of line B's signal arrived on line A, or with what phase. The missing measurement comes back from the subscriber modem. It can even travel in an Ethernet frame.

[ITU-T G.993.5 (02/2019)](https://www.itu.int/rec/T-REC-G.993.5-201902-I/en) specifies this cooperation for **self-FEXT**: far-end crosstalk between VDSL2 lines under common control. It doesn't prescribe a single vendor algorithm for estimating every coefficient. The example below illustrates one way to use the measurements.

## Where the cancellation happens

| Direction | What the cabinet has | What it can do |
| --- | --- | --- |
| Downstream | All the outgoing symbols, but the receivers are in different homes | **Precode** the symbols so the wanted combination arrives at each home. Get measurement errors back from each modem. |
| Upstream | All the received mixtures, but the transmitters are in different homes | Jointly process the observations at the cabinet to separate the incoming signals. |

The **vectoring control entity** (VCE) coordinates the group. It isn't combining the subscribers' connections into a faster shared subscription. That's a different function, [bonding](bonding.md). It also isn't subtracting one's own transmitted waveform from a local receiver as in [echo cancellation](echo-cancellation.md).

## One tone, two pairs

Suppose direct gains have been normalized to one. On one tone the samples arriving at the homes are:

```text
yA = xA + 0.10 xB
yB = 0.05 xA + xB
```

For desired symbols `sA = +1` and `sB = −1`, sending them unmodified gives `+0.90` and `−0.95`. Instead solve the two equations before transmitting:

```python
a, b = 0.10, 0.05
sA, sB = 1, -1
xA = (sA - a*sB) / (1 - a*b)
xB = (sB - b*sA) / (1 - a*b)
assert abs(xA + a*xB - sA) < 1e-12
assert abs(b*xA + xB - sB) < 1e-12
```

Transmit about `+1.106` and `−1.055`. The unwanted coupling now helps produce the requested samples. Notice the larger transmit amplitudes. Real coefficients are complex, vary by tone and can change over time. An exact inverse that demands too much power or clips the transmitter isn't a usable solution. Nor does this calculation remove thermal noise or unknown signals from outside the coordinated group.

## Measuring the cross terms without switching everyone off

G.993.5 §§6.2.1–6.2.4 require the network-side transceivers in a group to use the same spacing and symbol rate and start DMT symbols together, with a maximum 1 µs phase error tolerance at U-O2. **Symbol boundaries lining up doesn't require the sync symbols to occupy the same positions.** The VCE can assign different positions. A sync symbol counter identifies the measurement opportunity.

The VCE assigns binary **pilot sequences**. These aren't the continuous [clock-recovery pilot](clock-recovery.md). On downstream sync symbols the probe tones carry known patterns; flag tones can still signal a Syncflag. The ordinary sequence lengths are powers of two from 8 through 512; a negotiated option admits multiples of four in that range. A frequency-dependent form repeats its bit pattern every ten tone positions within the symbol. The actual sequence is vendor discretionary.

For a simplified synchronous example, represent two known patterns by signs. Suppose A's residual contains a small direct gain error plus leakage from B:

```python
A = [1, 1, 1, 1, -1, -1, -1, -1]
B = [1, 1, -1, -1, 1, 1, -1, -1]
e = [0.02*a + 0.10*b for a, b in zip(A, B)]
for probe in (A, B):
    print(round(sum(x*p for x, p in zip(e, probe)) / len(e), 3))
# 0.02
# 0.1
```

The cross-products of the two patterns sum to zero. Correlating with B therefore recovers B's contribution even with A's gain error present. If the two patterns were identical, this observation would give only their sum. This is a teaching example, not a required pilot codebook or full estimator.

## What the modem sends back

Sections 7.2.1–7.2.2 define the normalized **complex error** `E = Z − Ĉ`: the received sample minus the decided 4-QAM point, before constellation descrambling. It isn't a bit error count. A sample at `1.125 + 0.9375j` can decide correctly as `1 + 1j` while reporting a useful residual `0.125 − 0.0625j`.

With `N_max = 12`, multiply each component by `2¹¹`, floor and clip to `−2^B_max … 2^B_max−1`. Before clipping that example gives `(256, −128)`. The VCE configures which bands and samples to report. The components can be compressed into error report blocks; don't assume every tone returns two full-width numbers on every symbol.

The report can use the embedded operations channel, a special operations channel during initialization, or a **Layer 2 backchannel**. For the last of these, §7.4.1 and Figure 7-9 specify this distinctive header:

```text
VCE destination MAC | modem source MAC | 802.3 length
AA AA 03 | 00 19 A7 | 00 03
Line_ID | Sync Symbol Count | Segment Code | Backchannel Data | [pad] | FCS
```

The eight bytes on the second line are LLC/SNAP, not an Ethernet II EtherType. Length includes those eight bytes and cannot exceed 1,032. A larger protocol payload needs segmentation; at most 16 segments per error report block. The modem inserts this traffic into an upstream stream internally. A capture on a customer's LAN isn't necessarily on that path. This feedback isn't a [G.INP return word](ginp.md): one reports constellation residuals, the other reports received data units.

## Why a joining line trains in stages

In the downstream sequence in §10.1, `O-P-VECTOR 1` lets the VCE estimate interference **from the joining line into lines already in service**. `O-P-VECTOR 1-1` updates that estimate. Later `O-P-VECTOR 2` and `2-1` help estimate coupling in both directions between the new and existing members. Upstream has corresponding `R-P-VECTOR` signals. Protecting existing subscribers is a separate problem from finding out how fast the newcomer can run.

## Does “vectoring-friendly” mean vectored?

See the [Chorus NZ diagnostic examples and mixed-binder experiment](chorus-nz-vectoring.md) for a line reporting “Other lines protected” upstream but gain only downstream.

No. [G.993.2 (02/2019)](https://www.itu.int/rec/T-REC-G.993.2-201902-I/en) defines two ways to help protect **other** subscribers:

- **Annex X**, downstream friendly: the cabinet can send probe patterns on this line and its receiver must tolerate them. This lets the group cancel downstream leakage **from** the friendly line **into** vectored lines.
- **Annex Y**, fully friendly: extends that cooperation to upstream too. The remote can change its upstream pilot sequence but needn't send clipped error samples during initialization or showtime. The network may also cancel upstream crosstalk into the friendly line; Annex Y doesn't require that benefit.

That's why the [G.hs bitmap](ghs-capabilities.md) distinguishes these flags from G.993.5 capabilities. For a field diagnosis, distinguish a vectoring-capable modem from an active member of the expected group. A noisy uncoordinated pair, a radio ingress source or a [bridged tap](loop-reach.md) won't disappear just because the modem reports vectoring. Open ADSL's [coordinated echo experiment](echo-lab.md) uses known **near-end** transmitters; it isn't a G.993.5 implementation.
