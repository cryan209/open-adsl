[xDSL wiki](README.md) · [ADSL](adsl.md) · [VDSL2](vdsl.md) · [Packet transport](transport.md)

# Reading DSL line statistics

Start with **negotiated mode, direction and time since the last sync**. Record two snapshots a known time apart, ideally spanning the symptom. A lifetime count of 10,000 errors means very different things over a year and over a minute.

## Rates and signal levels

| Modem label | What it tells you | Common misreading |
| --- | --- | --- |
| Actual / sync rate | Current negotiated data rate in each direction | Not a speed test |
| Attainable / max rate | Modem's estimate under assumed margin and framing conditions | Not a guaranteed upgrade speed; it can fall below current sync as noise rises |
| SNR margin (dB) | Headroom above the signal-to-noise ratio needed for the current loading | Not the SNR itself. A target of 6 dB is common, not a universal pass mark |
| Attenuation (dB) | Loss along the path, often summarised per band | Not a distance meter. Cable gauge, frequency and joints matter |
| Output power (dBm) | Absolute transmitted power relative to 1 mW | Not received strength or a quality score |
| DSL uptime | Time since the link came up | Router uptime and PPP session uptime can differ |

**Near end** and **far end** depend on who is reporting. At the subscriber modem, local receive errors concern downstream traffic. At the DSLAM the local receiver sees upstream. Check the vendor's labels before comparing columns.

## Errors and protection

* **FEC** (forward error correction): a correction count often records Reed–Solomon codewords repaired without retransmitting. A rising count alone doesn't mean packets were lost.
* **CRC** (cyclic redundancy check): failed integrity checks. A CRC event isn't necessarily one lost IP packet.
* **ES / SES** (errored / severely errored seconds): count affected seconds rather than individual errors. Several failures can fall in one second. Exact criteria depend on the monitored layer and standard. [Unavailable seconds (UAS)](unavailable-seconds.md) can retroactively replace a run of ES and SES, making provisional counters go backwards.
* **LOS / retrains**: loss of signal and restarts. Not every restart is a line fault; configuration changes and modem reboots also interrupt sync.

**Interleaving** spreads a short burst of errors across codewords so each may still be correctable, at the cost of delay. Interleaver depth isn't a delay in milliseconds. The [two-impulse experiment](impulse-tests.md) shows what changing depth from 4 to 64 buys on one simulated loop. **INP** describes impulse noise protection; it isn't a count of observed impulses. [G.INP retransmission](ginp.md) offers another way to protect data. Its `rtx-tx` counter counts attempts, while `rtx-c` counts recovered units, so their difference isn't a loss count.

An operator's **Dynamic Line Management (DLM)** system can use a line's history to change the balance between rate, protection and delay. The [Chorus New Zealand example](chorus-nz.md) explains why DLM-3 to DLM-4 could mean *less* latency even though the number went up.

### Worked example: did the DSL link drop?

| Downstream reading | 19:00 | 19:15 |
| --- | ---: | ---: |
| DSL uptime | 3 h 00 min | 3 h 15 min |
| Sync (kbit/s) | 60,000 | 60,000 |
| SNR margin (dB) | 6.2 | 3.1 |
| CRC | 120 | 210 |
| ES | 14 | 17 |

Uptime advanced continuously. The modem recorded **90 more CRC failures but only three more errored seconds** in 900 seconds. Assuming matching counter scopes and no resets, that suggests clustered errors, not a 15-minute outage. The lower margin shows less headroom at the second snapshot; it doesn't establish when the errors occurred. Compare timestamps with the router's event log. If uptime or a counter reset, start a new interval rather than subtracting across the reset.

## Reading frequency plots together

Align the plots by **frequency**, direction and measurement time. Check the [band plan](vdsl.md) first. A gap reserved for upstream is normal on a downstream plot.

| Plot | What to look for |
| --- | --- |
| Hlog (log channel response) | A trend towards more loss at higher frequencies is expected. Repeated deep notches can suggest reflections from a branch of unterminated cable (see [estimating bridged-tap length](loop-reach.md#why-an-extra-branch-can-hurt-more-than-extra-distance)). |
| QLN (quiet-line noise) | A peak means more noise at that frequency: −110 dBm/Hz is noisier than −140 dBm/Hz. |
| SNR per tone | Shows where the signal stands out above noise. This isn't the single margin number on the summary page. |
| Bits per tone | Shows the resulting allocation. A zero can indicate a reserved tone, a deliberate mask or an unusable channel. |

A narrow dip in bits with a matching QLN peak but smooth Hlog points towards interference. A dip with a matching Hlog notch but quiet QLN points towards signal loss. Neither pattern alone identifies the source. On ADSL2, Hlog and QLN aren't updated during showtime even if the bit table changes through [bit swaps](signals.md). See [measurement timing and raw diagnostic codes](diagnostic-codes.md) before interpreting a gap or spike.

## Where to look next

* **Rate suddenly drops or power alarm appears:** check [SOS, low-power states and dying gasps](link-events.md) against the DSL uptime.
* **Never reaches showtime:** check the last successful [startup stage](signals.md) and the selected mode.
* **Stable sync, no IP address:** check [transport and encapsulation](transport.md), provider settings and session logs.
* **Actual rate repeatedly stops at a round number with spare margin:** compare the service cap and attainable rate before assuming a wiring fault.

For definitions see [ITU-T G.997.1](https://www.itu.int/rec/T-REC-G.997.1/en). For real modem readings versus simulated signals see the [hardware notes](../HARDWARE.md) and [ADSL field guide](../ADSL-FACTS.md).
