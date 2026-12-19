# Reference modem and offline PCM tests

## What to look for

An OpenWrt router with an integrated **Lantiq DSL modem** and a working
DSL firmware image can provide reference statistics. An Ethernet-only
router cannot supply tone data from an external bridge on its own.
The [OpenWrt firmware selector](https://firmware-selector.openwrt.org/?id=bt_homehub-v5a&target=lantiq%2Fxrx200)
lists the BT Home Hub 5 Type A. Check the exact board revision, installed
firmware, support for the required annex and availability of the CPE pipe
before choosing a device. The firmware selector identifies the router
target. It makes no promise about DSL firmware or access to raw samples.

A normal customer modem implements the remote role. To observe SHOWTIME it
needs a compatible service or a lab DSLAM configured for G.992.1. Two
customer modems alone cannot form that link. The OpenWrt reference test
uses the modem's own DSP. It does not run this project's PHY on the modem.
There is no verified ADC/DAC interface from this bench to that hardware.

## Read-only OpenWrt snapshot

From the repository root, with SSH access already set up, substitute the
router's LAN hostname for `my-router`.

```sh
ssh root@my-router 'sh -s' < openwrt_dsl.sh > /tmp/gdmt-snapshot.txt
python3 openwrt_dsl.py /tmp/gdmt-snapshot.txt --margin 6
```

The script reads status with `dsl_cpe_pipe.sh` or `dsl_cpe_pipe`. It
does not set a profile, change the connection, install packages or reboot
the router. It reads the negotiated mode and TC sync status before and
after the tone queries. Failed optional tone queries leave rate-only
results. The Python reader also accepts the corresponding raw Lantiq
sections from [go-dsl](https://github.com/janh/go-dsl/tree/master/lantiq)
when the short allocation vectors are available. It ignores unrelated
sections and never executes the captured command text.

The reader accepts a single synchronized G.992.1 Annex A or B mode. ADSL2+
and VDSL measurements are different profiles. It reports actual net rate
in bits/s and compares bit counts only on loaded tones with valid SNR.
SNR bytes use half-dB steps starting at –32 dB. FF means unavailable.
Use `--trellis` when the link uses that code. The estimate uses the
bench's SNR gap, unity gain, supplied margin and no RS gain credit.
Power allocation, coding and vendor policy can all change loading. A bit
difference is diagnostic, and matching results do not prove wire compatibility.

## Replay aligned PCM

Generate an example using the sample bench. Choose a fresh capture directory.

```sh
python3 annex_c_bench.py --capture /tmp/gdmt-rx --hyperframes 3 --trellis \
  --aal5-down annex_b.py --aal5-up annex_b.py
python3 pcm_replay.py /tmp/gdmt-rx/attempt-1/C --expect annex_b.py
python3 pcm_replay.py /tmp/gdmt-rx/attempt-1/R --expect annex_b.py
```

The two directories are indexed by **transmitter**. C means downstream,
R upstream. Each contains the received signal after delay alignment and
clock recovery, before equalization. The receiver computes its own channel
estimate from MEDLEY and checks AAL5 payloads in order. Repeat `--expect`
once per packet. The output gives SHA-256 hashes and error counts. A
missing packet, a partial PDU, a reported CRC, HEC or uncorrectable error,
or a hash mismatch makes the command fail.

An independent instrument can provide the same three files per direction.

| File | Contents |
| --- | --- |
| `medley.f32le` | Real little-endian float32 samples starting at the prefix of MEDLEY symbol zero. Use the same scale and timing reference as SHOWTIME. |
| `showtime.f32le` | Same format, starting at SHOWTIME frame zero. Include complete groups of 69 symbols for A/B or 345 for C. |
| `link.json` | Decoded negotiation parameters for this direction. See the generated example. |

Use 2,208,000 samples/s, 544 samples per symbol including the first 32
prefix samples. The replay profile is FDM, framing 3, one interleaved ATM
bearer, static B&G and no rate change. The JSON fields are `annex` (A/B/C),
`side` (C/R), `sample_rate`, `framing`, `trellis` (boolean), `vci`, optional
`vpi` (default zero), `payload_bytes`, `parity` (RS parity per symbol),
`depth`, `span` (S) and `bits_gains` (hexadecimal wire bytes in transmission
order, excluding the CRC and including both C bitmaps for Annex C).
The recorder in the C bench only exports static ATM sessions.

Keep captures private. They can contain actual subscriber traffic.
A replay exercises the decoder against the supplied recording. It cannot
verify transmitter timing, analogue line levels or real-time hardware sync.

See [DSL firmware references](FIRMWARE.md) for the offline Vigor 130, VRX200 and FRITZ!Box 7390 comparison.

## Offline FRITZ!Box spectrum comparison

Confirm G.992.1 and the annex in modem status before exporting the spectrum.
Use the JSON response or a local go-dsl raw export containing the DSL Spectrum
section. Keep raw exports private as they may include identifying information.

```sh
python3 fritz_dsl.py /tmp/spectrum.json --annex A --margin 6
```

The parser follows the [go-dsl FRITZ!Box spectrum schema](https://github.com/janh/go-dsl/blob/master/fritzbox/spectrum.go).
It accepts a single port with 256 ungrouped bit and SNR values, upstream bands
and FDM allocation. It supports legacy and current JSON wrappers. The spectrum
alone cannot confirm the negotiated mode, TC sync or net rate. Compatibility
with an actual 7390 export remains unverified.

FRITZ!Box spectrum SNR uses half-dB units with zero indicating no measurement.
For example, 64 here and hex 80 in a Lantiq short SNR vector both represent
32 dB. Both readers use the same estimator after decoding. Compare the
per-tone errors with identical margin and trellis assumptions.

## Interpreting simulated bitswaps

The maintenance report's `swap_counts` groups local observations by the
direction of payload affected. An acknowledged change only counts as applied
at the switching boundary. A repeated ACK after a retry is counted separately
as `ack_repeated`. A conflicting request counts as `refused`. Compare the two
endpoints separately to avoid counting each successful change twice.

## First physical 502T check

Use a stock DSL-502T that supports G.dmt Annex A. Record its hardware
revision and exact installed firmware before the test; the downloaded NZ
Rev A image is a research fixture, not a flashing recommendation. Use an
isolated local pair, never a connected telco pair.

1. **Establish a hardware control.** On a stock lab DSLAM, choose Annex A,
   G.dmt and a single ATM PVC with matching VPI/VCI and encapsulation.
   Capture negotiated rates and line error counters, then confirm data
   both directions. A DSL LED alone does not verify the ATM configuration.
2. **Prove the sample interface.** Start with a passive isolated differential
   capture of the stock control. Before transmitting, verify the line
   interface's isolation, receive/transmit gain, polarity, clipping and
   timebase in a local loopback. The software represents full-band G.dmt
   Annex A downstream at 2.208 MS/s; do not substitute voice-rate audio.
3. **Replace only the exchange side.** Hold the 502T, pair and ATM settings
   constant. Try three cold starts and one deliberate loss-of-signal followed
   by retrain. Save the actual handshake, negotiated rate, and frame/ATM
   errors. Check independent pseudorandom payloads byte-for-byte in both
   directions before and after retrain.

The OpenADSL PHY currently lacks a verified duplex ADC/DAC connection to
a line interface, so step 3 is not runnable with the repository alone.

## CPU budget before a copper test

The optional native library accelerates the host DSP without changing how the
Nokia firmware participates in training. Reproduce the 4 MiB downstream /
1 MiB upstream PCM run (Python 3.9+, Unicorn and an R04 fixture):

```sh
cargo build --release --manifest-path native/Cargo.toml
rom=specs/pdfs/dsl-cpe/local/legacy/nokia/mrouter/Gx1x2230.R04
python3 -m tools.nokia.transfer_bench "$rom" \
  --down-bytes 4194304 --up-bytes 1048576 --superframes 650
```

Set `OPEN_ADSL_NATIVE=0` for the Python reference. The benchmark verifies
the ordered AAL5 packets, CRC/error counters and full payload hashes. On the
Mac, 650 Showtime superframes (~11.05 s on the line) plus initialization
ran in 33 s with the Rust kernels versus 386 s without them; both passed
at 7,616/1,024 kbps with the same hashes. These are offline two-endpoint
measurements, not I/O deadline or interoperability results. The fixture
uses the lab-only Nokia pilot tolerance.

Pass `--cpu-budget` to measure steady-state CPU time by 69-symbol block.
The fused coded transmitter keeps the spectrum and PSD statistics in Rust;
the clipping and arbitrary-clock paths still use the reference interface.
Before the native AAL5 CRC, the exchange-side TX+RX mean was 16.70 ms per
17 ms block (p95 24.58 ms). With the native CRC the mean was 10.68 ms
(p95 11.05 ms, max 11.56 ms; 0/649 measured blocks over budget). The
software remote endpoint is still slower than real time. This excludes
simulated line processing, the first block, hardware I/O and scheduler
waits. It does not prove continuity on copper.

For copper, measure the exchange-side processing separately: timestamp
full-duplex sample blocks on the converter side and check both the latency
distribution and dropped/late blocks. A fast offline run alone cannot show
that the system will meet those deadlines.

### Paced exchange-side PCM replay

The paced fixture first captures a successful Nokia-assisted test, then
replays only the ATU-C at the sample rate. It verifies the received AAL5
packets and compares every transmitted PCM sample with the unpaced
reference. A separate firmware or remote modem does not run inside the
paced loop.

```sh
python3 -m tools.nokia.pace_bench "$rom" \
  --down-bytes 4194304 --up-bytes 1048576 --superframes 650 \
  --block-symbols 17 --buffer-blocks 2 --wake-guard-us 1600
```

On the Mac, all 2,640 blocks met the 8.377 ms simulated deadline at a
4.188 ms release interval (p95 2.607 ms, max 3.633 ms to completion).
The 24,406,016 downstream samples and 1 MiB of upstream payload matched
exactly. A separate plain-sleep 17 ms single-block run missed one deadline
despite matching both directions.

The harness models bounded deadlines; if it misses, it logs the miss and
still replays the captured block for comparison. It has no independent
hardware producer, sink, DMA, real clock mismatch, or paced G.hs/ADSL
training. The wake guard busy-spins briefly to reduce timer wake delay;
it is a bench setting, not a device driver. Next test a real bounded
queue with an independent sample clock before using a live copper pair.

### Bounded duplex queue replay

Use `--duplex` to give the virtual converter its own absolute sample
clock. The converter releases captured PCM into one bounded queue and
consumes sequential DSP output from a second bounded queue after the
configured block delay. Outbound PCM is hashed on both sides and the
same streaming upstream AAL5 receiver still verifies packets. A full
input queue drops new input; the worker stops decoding upon a sequence
gap. Late output is not used to conceal a missed sample block.

```sh
python3 -m tools.nokia.pace_bench "$rom" --duplex --block-symbols 17 \
  --buffer-blocks 3 --wake-guard-us 300
# Expected to exit nonzero: hold the worker for eight sample periods.
python3 -m tools.nokia.pace_bench "$rom" --duplex --block-symbols 17 \
  --buffer-blocks 3 --wake-guard-us 300 --stall-block 100 --stall-periods 8
```

The independent virtual-device and DSP threads still share a process and
Python's GIL. This test measures observed loss at the queue boundary and
separately reports DSP thread CPU and wall time; it does not establish
real hardware, DMA, analog clock recovery, or physical-copper timing.
