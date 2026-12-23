# Files over a trained ADSL2 or ADSL2+ connection

[ADSL](adsl.md) · [Signals](signals.md) · [ATM transport](transport.md) · [Annex L](reach-extended.md) · [NZ profile experiments](nz-training.md)

The [file driver](../../tools/adsl_files.py) trains two simulated modems, then queues files in both directions. Try it from the repository root:

```sh
python3 -m tools.adsl_files --mode 2+ --metres 1500 \
  --input README.md --output /tmp/adsl-down \
  --upload adsl2_messages.py --received-up /tmp/adsl-up
cmp README.md /tmp/adsl-down && cmp adsl2_messages.py /tmp/adsl-up
python3 -m tools.adsl_files --mode 2 --metres 3000 --vci 100
python3 -m tools.adsl_files --mode L2 --metres 5000 --noise -140 --no-trellis --vci 100
```

Without input files the last two commands send 16,384 bytes down and 6,144 up. Both received files must pass byte comparison before the driver writes results. Seed 1, 26 AWG, 6 dB target margin:

| Mode | Loop | Noise (dBm/Hz) | Net down/up (kbit/s) | Down/up sync symbols seen | Files verified |
|---|---:|---:|---:|---:|---|
| ADSL2+ Annex A, trellis | 1,500 m | −125 | 15,174.5 / 1,330.5 | 8 / 8 | 18,935 / 18,046 bytes |
| ADSL2 Annex A, trellis | 3,000 m | −125 | 3,098.4 / 1,215.3 | 4 / 4 | 16,384 / 6,144 bytes |
| ADSL2 Annex L Mode 2, uncoded | 5,000 m | −140 | 1,100.1 / 411.8 | 12 / 12 | 16,384 / 6,144 bytes |

These are **different conditions**, not a controlled reach comparison. Net is the negotiated PMS-TC bearer rate, not file throughput. The receiver keeps consuming idle cells after its file arrives while the other direction finishes. `--vci 100` selects ATM 0/100, not an ISP profile or a PPP session. `L1` and `L2` select Annex L spectrum modes, **not** low-power states. The uncoded option permits one-bit tones.

## Start with G.hs

```sh
python3 -m tools.adsl_files --ghs --mode 2+ --clock-ppm 55 --loop-timing \
  --input README.md --output /tmp/ghs-down \
  --upload adsl2_messages.py --received-up /tmp/ghs-up
cmp README.md /tmp/ghs-down && cmp adsl2_messages.py /tmp/ghs-up
python3 -m tools.adsl_files --ghs --mode L2 --metres 5000 --noise -140 --clock-ppm -80
```

With `--ghs` the [A43 handshake](../../tools/adsl_handshake.py) runs on the **same two sampled lines** that carry DMT training and the files. The remote offers ADSL2 Annex A, both Annex L masks and ADSL2+. `--mode` sets the central preference and the simulation grid in advance. The exchange must decode that mode in the offer; an empty or mismatched selection cannot start DMT. For [automatic fallback](#automatic-mode-fallback) use `--mode auto`. For a different experiment that ranks predicted rates see [NZ automode](nz-automode.md).

* The [G.hs modems](../../ghs_pcm.py) send A43 polarity changes and the [canonical transactions C and B](../../tools/nz_ghs.py). The long CLR uses two segments separated by ACK(2). CL, ACK(1), MR, MS and the final ACK(1) bring the total to eight. The remote checks MS against the decoded CL. Both modems finish cleardown before training.
* One 256-sample G.hs block spans one unprefixed 512- or 1,024-sample DMT interval. The transmitter synthesizes the A43 carriers on that faster grid, including A43 tones outside the eventual Annex L mask. The receiver averages groups of two or four ADC samples, setting gain from the initial quiet block and received power. The ADC that finishes first continues consuming samples through the peer's final flags.
* The [initialization engine](../../adsl2_init.py) continues from the first unread sample and the actual transmit times. Neither the noise generators, sample histories nor fractional clock cursors restart at the handoff. The receivers retain the G.hs frequency estimates through COMB and refine them on REVERB. On a weak 6.1 km ADSL2+ attempt, replacing a +39.94 ppm G.hs estimate with the short COMB fit gave +12.53 ppm instead and lost discovery. The optional [upstream DAC steering](clock-recovery.md#adsl2-and-adsl2-two-free-running-clocks-or-a-steered-transmitter) begins during DMT training, **not** during G.hs.
* The [PARAMS policy](../../tools/nz_training.py) uses the selected path capability, measured MEDLEY SNR and adaptive RS parity. The fixed profile uses uncoded loading, 8 ms maximum delay, nominal INP ≥ 2 and net ceilings of 24,000/1,200 kbit/s for ADSL2+ or 16,000/1,200 for G.992.3. This is why `--ghs` can change the rate compared with the default trellis run. `--vci` is still a local file-bench setting. SRA is not negotiated in this profile; requests to combine it with `--ghs` are rejected.

In the first example, negotiation took **4.255 simulated seconds**. The remote and exchange acquired +55.00 and −55.00 ppm. After training the upstream residual was about +0.001 ppm. Both files verified at **13,068.8/1,200.0 kbit/s**. On the 5 km Annex L Mode 2 example, G.hs took 4.285 s and both streams verified at **995.1/376.7 kbit/s**. These are separate conditions, not a mode ranking. The [regression](../../test_adsl_handshake.py) also sends another batch after an idle period and rejects an incompatible offer.

## Automatic mode fallback

```sh
python3 -m tools.adsl_files --mode auto --metres 6100 --noise -140 --margin 12 \
  --input adsl2_clock.py --output /tmp/auto-down \
  --upload radsl.py --received-up /tmp/auto-up
cmp adsl2_clock.py /tmp/auto-down && cmp radsl.py /tmp/auto-up
```

The [connection driver](../../tools/adsl_handshake.py) tries **ADSL2+ → ADSL2 → Annex L Mode 2 → Annex L Mode 1**. `auto` implies the uncoded G.hs ATM profile above. The order is a bench policy, not a standard or a claim about deployed DSLAMs. A fresh A43 exchange precedes each DMT attempt. An explicit empty selection can rule out unadvertised modes. Failure to acquire A43 itself stops the call; changing the DMT grid is not a remedy for a missing handshake.

The driver checks for **both** modems in SHOWTIME with receive framing established. `C-SILENT/R-SHOWTIME` means that the upstream transmitter started, not that a usable bidirectional service exists. The driver does not read the loop length, predicted capacity or injected noise level to choose the winner. It stops at the first usable mode, even if another would have been faster. Unlike [predictive automode](nz-automode.md), no oracle ranks these candidates.

| 26 AWG loop, seed 1 | Attempts, in order | Net down/up (kbit/s) | Files |
|---|---|---:|---|
| 6,000 m | 2+, **2** | 61.6 / 442.6 | both verified |
| 6,100 m | 2+, 2, **L2** | 53.3 / 230.1 | both verified |
| 6,150 m | 2+, 2, **L2** | 36.6 / 216.8 | both verified |
| 6,200 m | 2+, 2, L2, L1 | no two-way service | no output |

These are shared-clock simulated runs at −140 dBm/Hz with a 12 dB margin target. The driver changes the sampling grid, not the cable. Each cold retry flushes old PCM and restarts the sample-time origin. The per-direction line objects, random streams, oscillator settings and overlapping tones' extra attenuation survive. The same physical delay of 1,500 samples at 4.416 MS/s becomes 750 samples at 2.208 MS/s. The handshake-to-training handoff *within* each attempt remains continuous. The noise sequence advances rather than repeating, so a stand-alone trial on the same mode can give a different answer.

With `--clock-ppm 40 --loop-timing` at 6,100 m, the ADSL2+ receiver missed the C-MSG1 prefix. ADSL2 reached upstream only. Annex L Mode 2 then carried both files at 47.5/230.1 kbit/s. The A43 front end avoids suppressing the weak third carrier by increasing gain when the block RMS exceeds 1.35 times the quiet RMS. That threshold is an experimental receiver choice. A signal weaker than the total broadband noise can still be detected by correlating just its carrier.

`--retrain` also allows fallback after a service interruption. The first retry uses the established mode, then tries the remaining lower preferences. A 4 km run with `--noise -140 --margin 12 --retrain --loss-db 26` started at 1,333.3/1,037.7 kbit/s on ADSL2+. After the extra downstream loss, a second ADSL2+ activation failed and ADSL2 delivered the files at 38.9/1,047.2 kbit/s. This is a cold restart, not [seamless rate adaptation](#change-the-rate-without-retraining).

The [mid-transfer regression](../../test_adsl_auto.py) instead applies the loss after 180 received data symbols. Both files matched, and the replacement connection sent only 12,864 ATM payload bytes for a 15,360-byte download. Already acknowledged data did not have to start over.

```sh
OPEN_ADSL_LONG_TESTS=1 python3 -m unittest test_adsl_auto
```

## Reuse the same connection

```python
from tools.adsl_files import Session

s = Session('2', metres=3000, vci=100, trellis=False)
assert s.transfer(b'first', b'reply') == (b'first', b'reply')
s.idle(400)  # at least 100 ms of data-symbol time, carrying idle cells
payload = bytes(range(256))*277
assert s.transfer(payload) == (payload, b'')
print(s.call.remote.rx_sync, s.call.central.rx_sync)
```

`Result.step()` advances the transmitter with the earlier sample clock and lets both receivers consume available samples. Each receiver retains a bounded PCM history for training and timing. The ATM payload scramblers, delineators, RS interleavers and PMS-TC framing continue through the pause. The CLI still holds whole files in memory. File PDUs contain an experimental eight-byte big-endian offset and total length, then up to 1,492 bytes. Even an empty file sends a header. In this default mode a missing PDU causes a timeout and requires reconnection. `--reliable` uses a different file header and sends acknowledgements over the reverse channel (below). Neither mode is [G.INP](adsl-ginp.md).

## What goes on the line every 17 ms?

G.992.3 §§8.4 and 8.7 specify 68 data symbols followed by one synchronization symbol. The [transmitter](../../adsl2_init.py) pauses the data mapper and framer for that symbol. The [sync mapper](../../adsl2_messages.py) uses the REVERB pattern and negotiated gains. The first sync is SS-REVERB. A Synchflag request reverses phase on the next sync and the phase stays reversed until another request. The fixed downstream pilot is an exception: §8.8.1.2 overwrites it with the same {0,0} point on data and sync symbols.

The receiver correlates equalized tones with its own reference, weighting by trained channel power and excluding the fixed pilot. An inverse transform evaluates integer delays within ±one cyclic prefix (32 samples on ADSL2 or 64 on ADSL2+). The largest absolute peak gives the window adjustment; its sign distinguishes SS-REVERB from SS-SEGUE. The peak must reach half the expected projection and 0.8 normalized correlation. These are bench thresholds. The [test](../../test_adsl_files.py) reverses phase independently at each end and erases one downstream marker. The receiver holds its previous timing and polarity and delivers a 51,200-byte PDU without advancing the data deframer on that slot.

## Move bits off a noisy tone

```sh
python3 -m tools.adsl_files --mode 2 --bitswap --tone-noise 155 5 --upload adsl2_messages.py
```

At 1,500 m on the default 26 AWG loop, the downstream receiver moved one bit from tone 155 (668.44 kHz, 13 → 12 bits) to tone 144 (621 kHz, 13 → 14 bits). The net downstream rate stayed **10,496 kbit/s**. The two endpoints applied the new table at data index 273, counted from zero and excluding sync symbols.

`--tone-noise` adds independent Gaussian noise on one bin after startup. Its power is specified relative to the white noise already on that bin, not to signal power. The receiver isn't told the tone or level. It remaps its own decoded data and estimates per-tone SNR from errors over 68 data symbols. The [selection rule](../../adsl2_olr.py) considers moving one bit when the worst eligible margin is below 3.5 dB and the destination's **post-change** margin beats it by at least 1.5 dB. These are bench choices, not ITU thresholds. Wrong decisions can make an impaired tone look better than it is.

Compare the same files and noise sequence with and without swaps:

```python
from tools.adsl_files import Session

for enabled in (False, True):
    s = Session('2', bitswap=enabled, trellis=False)
    r = s.call.remote
    r.line_in.tone_noise[155] = 12
    files = bytes(range(256))*350, bytes(range(251))*125
    assert s.transfer(*files) == files
    print(enabled, r.report.corrected, r.olr.rx_changes)
```

Both delivered 89,600 and 31,375 bytes. With no swaps, RS repaired three downstream octets. With swaps, it repaired none: tone 155 fell from 12 to 9 bits in steps at indices 205, 477 and 749. Measurements that straddle a table change are discarded. Tones 201, 202 and 204 each gained one. This is a single seeded comparison, not an error-rate estimate.

## Change the rate without retraining

```sh
python3 -m tools.adsl_files --mode 2+ --sra-down -24 --sra-up -5 --upload adsl2_messages.py
```

Here the **operator requests a change**, rather than the modem deciding to change the rate autonomously. The signed arguments change bits per data symbol, not kbit/s. The initial downstream/upstream net bearer rates were 15,174.5/1,330.5 kbit/s. Removing 24/5 bits per symbol reduced the gross capacity by 96/20 kbit/s and the net rates to **15,084.5/1,311.9 kbit/s**. The change uses the same overhead, RS and interleaving geometry. Unlike a retrain it doesn't flush queued cells, partial octets or codewords.

The [live test](../../test_adsl2_olr.py) changes both directions during a 281,600-byte download and 30,120-byte upload, then restores the original tables during a second transfer. The two modems must agree on the activation index in each direction and deliver every byte with no uncorrectable RS words or framing CRC errors. `Session.request_rate('down', -8)` queues a request on a session created with `sra=True`. It does not wait for acceptance. The CLI continues sending idle cells if a file finishes before the response.

### What carries the change?

1. The receiving modem sends a high-priority MDLC command in the **opposite** direction's [PMS-TC overhead](../../pmstc.py). Type 1 preserves the bit budget; type 3 includes the new path bit count and unchanged bearer size. For G.992.3 the count and tone index are one octet each. G.992.5 widens both to two octets; the low 11 bits of the tone index are significant. Unlike PARAMS, these fields are sent high octet first.
2. The transmitter independently validates the command. It can defer or reject over MDLC. Acceptance is a change of sync polarity, **not** an ACK in the file protocol. The receiver must observe the change in the waveform.
3. After the marker, the downstream table changes at symbolcount **1** (the second data symbol), the upstream at **4** (the fifth). In the example the zero-based data indices were 545 and 276 respectively. Subsequent sync symbols retain the changed phase until the next accepted request.

Sources: [G.992.3](https://www.itu.int/rec/T-REC-G.992.3/en) §§7.11.1.2, 8.16.2, 9.4.1.1, 10.2 and Tables 7-17, 9-6 to 9-9; [G.992.5](https://www.itu.int/rec/T-REC-G.992.5/en) §9.4.1.1. See also [how G.dmt differs](gdmt-rate-changes.md).

Scope: one path and one bearer, at most 32 changed tones per command, no loading/unloading tones or changing gains, no DRR or segmented requests. SRA support is prearranged, with dynamic RA-MODE in C-MSG1, not a full capability negotiation. The 400 ms timeout starts at local overhead queue drain, an approximation to the last transmitted command octet. A lost phase marker can leave the tables temporarily inconsistent. This isn't a demonstration of error-free operation under arbitrary disturbances.

## Automatic rate changes as noise rises and falls

`--auto-sra` lets each receiver request changes without being told when the noise changes. Add `--bitswap` to move bits rather than reduce the rate for isolated weak tones. The two `--noise-rise` options affect the simulated line only. Durations count **all** transmitted symbols, including sync. The activation indices count **data only**. Short files can finish before the noise subsides or before the overhead response arrives.

This [4 km test](../../test_adsl2_olr.py) raises both white noise floors from −125 to −120.5 dBm/Hz for 1,000 line symbols (about 246 ms). The seed is 1, the loop is 26 AWG and the initial target margin is 6 dB.

```python
from tools.adsl_files import Session
from adsl2_olr import Policy

s = Session('2', metres=4000, auto_sra=Policy(), bitswap=True)
c, r = s.call.central, s.call.remote
for receiver in c, r:
    receiver.line_in.raise_noise(4.5, 1000)
files = bytes(range(256))*400, bytes(range(251))*405
assert s.transfer(*files) == files
for receiver in r, c:
    print(receiver.rx_dir, receiver.olr.rate_changes, receiver.report)
```

| Net rate (kbit/s) | At startup | During noise | First increase | Restored |
|---|---:|---:|---:|---:|
| Down | 936.1 | 839.9 at index 885 | 891.7 at 1,769 | 936.1 at 2,517 |
| Up | 898.8 | 854.5 at index 752 | 865.5 at 1,704 | 898.8 at 2,520 |

The entire 102,400-byte download and 101,655-byte upload arrived without retransmission, retraining, RS repairs or framing CRC errors. A subsequent 50-symbol disturbance at the same level triggered no further changes. Zero repairs in this run doesn't establish that a fixed rate would have lost packets. The response includes the time needed to send a command over the reverse overhead channel; a rate reduction may even take effect **after** a short disturbance ends.

[ITU-T G.997.1 (02/2019)](https://www.itu.int/rec/T-REC-G.997.1/en) §§7.3.1.4.3–10 define separate upshift and downshift margins and minimum intervals in each direction. The intervals are in whole seconds. The [bench policy](../../adsl2_olr.py) instead uses accelerated timers and a per-tone rule, **not** a deployed DSLAM configuration:

* Each valid 68-data-symbol measurement contributes 17 ms. A missed marker, timing correction, mixed-table window or outstanding request invalidates the run. The same tones must stay below 3.5 dB for **more than** 34 ms (three windows). Four or more eligible weak tones trigger a reduction. Smaller groups can trigger a bit swap.
* Restore one bit on a previously reduced tone only after its margin stays above 8 dB for **more than** 68 ms (five windows). The total budget stays between half and all of the trained bits per symbol. Neither the active tone set nor the bearer octet count changes.
* Each command changes at most 32 tones by one bit apiece. If a proposed frame would violate the PMS-TC constraints, the receiver tries fewer tones. This is not an autonomous search for a new maximum above the startup rate.

## Recover from a sample slip

```sh
python3 -m tools.adsl_files --mode 2 --metres 3000 --slip -11
python3 -m tools.adsl_files --mode 2 --metres 3000 --slip -11 --reliable
```

The line removes 11 downstream samples during data transmission. A positive value inserts silence instead. The receiver gets neither the offset nor its time. A later sync marker restores timing, but cannot repair the 16 failed RS words already received. The first run times out. The second measures −11 samples, repeats **one** PDU, and verifies 16,384 bytes down and 6,144 up without retraining. A separate test inserts nine samples downstream while deleting nine upstream, across a symbol boundary. A delayed or missing sync marker can postpone correction. This corrects a sudden displacement, not an unknown superframe boundary. For [continuous sample-clock tracking](clock-recovery.md#adsl2-and-adsl2-two-free-running-clocks-or-a-steered-transmitter), add `--clock-ppm 40 --loop-timing` to the second command. In that run the exchange measured +0.034 ppm residual upstream error and the subscriber still corrected the −11 sample hit with one repeated PDU.

`--reliable` uses the [selective-repeat protocol](../../tools/radsl_flow.py) above AAL5, not the single-carrier RADSL physical layer. Each endpoint sends up to 1,485 file bytes with a 15-byte header plus a four-byte batch identifier to reject stale reports. Acknowledgements carry the next missing sequence and a 16-slot receive bitmap. The modem sends an ACK-only PDU if no data is ready to carry it. Only decoded reverse traffic can retire a pending sequence. A lost ACK can cause a repeat, but the receiver delivers the bytes once. Retries are timed in local data symbols, with a budget of four attempts per activation. Source comparison is only the final verification.

## Retrain without restarting the file

```sh
python3 -m tools.adsl_files --mode 2 --metres 3000 --loss-db 8 --retrain
```

`--retrain` implies reliable transfer. After three consecutive sync misses (about 51 ms) or exhausted ACK retries, the driver permits one cold activation per batch. It flushes in-flight PCM, retains the channel gains and noise generators, and starts new ATUs with the same configuration. The new MEDLEY measurements and PARAMS exchange determine the rate. The file endpoints keep acknowledged sequences, out-of-order data and delivered bytes. The activation itself is coordinated by the simulator, not an on-wire request for online reconfiguration.

With 8 dB of additional downstream attenuation applied **after** startup, the 3 km pair renegotiated from 3,098.4/1,215.3 to **1,758.1/1,219.0 kbit/s**. Both files verified with 13 repeats and two suppressed duplicates. The slight upstream change comes from fresh measurements. At 80 dB additional loss, startup timed out instead of restoring a fresh, healthy line. A regression applies the 8 dB change partway through a 51,200-byte download and checks that the new connection sends fewer ATM payload bytes than the original file size.

To include negotiation in both activations:

```sh
python3 -m tools.adsl_files --ghs --mode 2 --metres 3000 --clock-ppm 40 --retrain --loss-db 8
```

In this fixed-profile example, the 8 dB hit reduced the downstream rate from 2,678.9 to 1,504.8 kbit/s. Both files verified after 12 repeated PDUs and two suppressed duplicates. The [cold restart test](../../test_adsl_handshake.py) checks that G.hs completes twice on the same line object and that switching from DMT to A43 and back doesn't restore the original gain.

Without `--ghs` or `--mode auto` the simulation starts after mode selection. Both paths use separate per-tone channel gains, delays and sampled noise, not a shared analogue front end or hardware modem. A cold restart flushes in-flight samples and repeats G.hs if enabled; this is distinct from the continuous handoff within a single activation.
