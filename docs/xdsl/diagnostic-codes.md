[xDSL wiki](README.md) · [Reading line statistics](line-stats.md) · [Link events](link-events.md)

# What a modem graph leaves out

Imagine a line that synced at noon. At 19:00 the margin drops, several tones lose bits, but the quiet-line noise graph looks identical. Has the modem ruled out new interference? **No. On ADSL2 the modem can return a fresh reply containing a seven-hour-old measurement.**

## Which graphs can change without a retrain?

| G.992.3 quantity | When measured | What a refresh during showtime means |
| --- | --- | --- |
| Hlin, complex channel response | Diagnostics, using REVERB | Not a routine live measurement; unlike Hlog it preserves phase |
| Hlog, channel magnitude | Diagnostics or initialization | Read back the stored measurement |
| QLN, quiet-line noise | Diagnostics or initialization, both ends silent | Read back the stored measurement |
| SNR per tone | Diagnostics, initialization or showtime | Can be measured again while data flows |
| Bits and gains | Chosen at initialization, adjustable online | May reflect changes since Hlog and QLN were taken |

The distinction is physical: to measure **quiet** noise both transmitters on this pair must stop. Other pairs can still be active, so quiet doesn't mean free of crosstalk. G.992.3 specifies one second of QLN measurement in diagnostics and at least 256 symbols during initialization. A brief interferer can be missing from either snapshot.

For the 19:00 event, compare per-tone SNR, bit allocations and changes in error counters before and during the incident. Preserve the old measurements before restarting: a retrain can replace the baseline.

## A zero in the bits graph doesn't mean silence

ADSL2 describes each tone using a bit count `b` and a gain `g`. A plot of `b` alone throws away useful evidence.

| Case | What happens on the wire |
| --- | --- |
| `b > 0` | The tone carries mapped bits. |
| `b = 0`, `g > 0` on a monitored subcarrier | The transmitter still sends energy. The receiver can keep observing the tone without trusting it with payload. |
| `b = 0`, `g = 0` | No energy assigned to that tone in the data symbol. The table alone doesn't tell you why. |
| Negotiated blackout | The receiver explicitly asks the far transmitter to leave the tone silent from the training phase onward. |

A blackout request travels in the **opposite direction** to the affected transmission. For example, `R-MSG-PCB` goes upstream but its blackout map tells the network transmitter which **downstream** tones to omit.

The [ADSL2+ initialization test](../../test_adsl2_init.py) has the subscriber exclude tones 100, 101 and 300 while the network excludes 20 and 21. It checks both endpoints' tone sets and the exchanged bit tables, not just a plot. Run it from the repository root:

```sh
python3 -m unittest test_adsl2_init.BlackoutAndOptions.test_blacked_out_subcarriers_stay_silent
```

## Decoding the raw numbers

These are **G.992.3 field encodings**, not a promise about a router's web API. If a dump already contains dB values, don't scale them a second time. Check the special code **before** applying the formula.

| Field | Raw code `x` | Decode | Unavailable or out of range |
| --- | --- | --- | --- |
| Hlog | Unsigned 10-bit | `6 − x/10` dB | 1023 |
| QLN | Unsigned 8-bit | `−23 − x/2` dBm/Hz | 255 |
| SNR per tone | Unsigned 8-bit | `−32 + x/2` dB | 255 |
| SNR margin | Signed 10-bit two's complement | `x/10` dB | −512 |

For example, `Hlog=360`, `QLN=214`, `SNR=144` decode to **−30 dB, −130 dBm/Hz and 40 dB**. A raw SNR of 255 is **not** 95.5 dB. Plot it as a gap. Otherwise excluded tones can look like the best part of the line.

The same bits can mean different things in different fields. The ten-bit pattern `1111111111` is unavailable in Hlog but means **−0.1 dB** in the signed margin field. Here's a check using raw unsigned bit patterns:

```sh
python3 - <<'PY'
def margin(raw):
    assert 0 <= raw < 1024
    signed = raw - 1024 if raw >= 512 else raw
    return None if signed == -512 else signed / 10

for raw in (60, 1009, 1023, 512):
    print(raw, margin(raw))  # 6.0, -1.5, -0.1, None
PY
```

## Bursts that don't show up in CRC counts

ADSL2's optional [impulse noise monitor](impulse-monitor.md) reports two histograms: estimated protection needed per cluster and time between clusters. Its default timing bins group all intervals of nine or more data symbols together. Check the histogram settings before concluding that two lines have the same interference pattern.

## Virtual noise: why the margin can look pessimistic

In optional `SNRM_MODE = 2`, the receiver uses the **larger** of the current external noise and a configured virtual noise floor at the same reference point. It doesn't add the two powers or inject a signal onto the pair. The transmitter-referred floor is converted to a received value using the channel power gain `|H(f)|²`.

Suppose on one tone the received signal is −90 dBm/Hz, the external noise is −140 dBm/Hz and the received virtual floor is −130 dBm/Hz:

* Physical SNR: `−90 − (−140) = 50 dB`.
* SNR against the margin calculation's reference noise: `−90 − (−130) = 40 dB`.

The second number isn't the displayed line margin. It's the starting point for assessing headroom on that tone. The virtual floor affects margin and attainable-rate calculations but is **excluded** from reported QLN and per-tone SNR. That lets a line reserve capacity for noisier conditions without falsifying the measured noise graph.

**Sources:** [G.992.3 (04/2009)](../../specs/README.md), §3.25 (monitored subcarrier), §§8.12.3.1–3 (measurement timing and formats), §§8.12.3.6–7 (margin and attainable rate), §8.13.2.4 (blackout). These details describe ADSL2; check the applicable recommendation before interpreting other DSL families or vendor exports.
