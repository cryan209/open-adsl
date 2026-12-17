[xDSL wiki](README.md) · [Retry timing](adsl-ginp-lab.md) · [Impulse waveforms](impulse-tests.md) · [Upstream feedback](adsl-rrc-lab.md)

# When the next electrical burst hits the retry

At **120 Hz**, a simulated ADSL2+ link with a retry separation of 12 DTUs recovered **354 out of 354** detected failures. With a separation of 15 DTUs, **164 retries failed**. Both schedules fit the same 8 ms delay limit. What changed was where the retry landed relative to the next burst.

This is why [G.998.4 (11/2018)](https://www.itu.int/rec/T-REC-G.998.4-201811-I/en) §9.5.1 imposes a separate timing constraint for repetitive electrical impulse noise (REIN). The larger queue isn't always a better choice. The runs outside the constraint below are deliberate counterexamples, not proposed modem settings.

## Reproduce it

```sh
# 850 ms, one pulse per event, no retry versus two retry separations
python3 -m tools.adsl_ginp_rein --frames 50 --hz 100 120

# Six pulses spaced one physical symbol apart; print the six-symbol INP bound
python3 -m tools.adsl_ginp_rein --frames 50 --hz 100 120 --burst 6 --inp 6 --qtx 11 12 13 14 15

# Optional type-2 CRC, single pulses
python3 -m tools.adsl_ginp_rein --frames 50 --hz 120 --qtx 11 --crc
```

[The tool](../../tools/adsl_ginp_rein.py) sends a continuous backlog through the [sampled downstream](adsl-ginp-waveform.md). Each original contains one 712-byte AAL5 packet: with the eight-byte trailer it fills 15 ATM payloads exactly. Four RS(208,200) words occupy two data symbols. At 2,000 slots/s that gives a clean **11,392 kbit/s** of packet bytes. This packet size isolates DTU loss; a larger packet spanning a lost boundary can behave differently.

Each superframe has 68 data symbols plus one sync position, taking 17 ms. The trace covers 1,700 slots, several SID and timestamp wraps and 50 sync positions. The source is never paused to drain the queue. The retry uses the same bytes, SID and timestamp as the original and replaces a slot that could have carried a new packet.

The receiver sees [G.996.1 Test Impulse 1](impulse-tests.md), scaled to a 50 mV source-table peak. The first pulse starts 200 samples into the first FFT window. Events repeat every 44,160 samples at 100 Hz or 36,800 at 120 Hz. A pulse can cross a window boundary or fall into a discarded prefix or sync position. The clock advances over sync; the simulator doesn't synthesize a sync waveform or attempt tracking through damage to it.

`--burst 6` generates six copies of the pulse, one physical DMT symbol apart, not a solid six-symbol voltage step. It stresses several consecutive FFT windows. **Pulse count isn't measured INP.** `--inp 6` independently sets the hypothetical protection target for the printed standards calculation. The simulator doesn't calibrate a G.996.1 compliance test.

## Why 100 and 120 Hz differ

Sections 7 and 11.1.9 specify the two repetition choices and, for 4.3125 kHz spacing, a configured REIN target of 0–7 symbols. For a positive target `I`, §9.5.1 constraint 3 simplifies for this two-symbol DTU to:

```text
quiet = fDMT / fREIN − I                    # physical symbol periods
sync  = ceil(quiet / 69)                    # fSync = fDMT / 69
Nret × Qtx ≤ floor((floor(quiet) − sync) / 2) − 1
```

Use **4,058.8235 physical symbols/s**, not the 4,000 data-symbol average. With `I = 6`:

| Event rate | Period | Quiet positions before rounding | Sync allowance | Maximum `Nret × Qtx` |
| ---: | ---: | ---: | ---: | ---: |
| 100 Hz | 10 ms | 34.588 | 1 | 15 |
| 120 Hz | 8.333 ms | 27.824 | 1 | 12 |

With the [earlier roundtrip assumptions](adsl-ginp-lab.md), `Qtx ≥ 11`. Extended 12,000-byte memory holds at most 15 originals of 800 bytes each, excluding parity. The 8 ms budget permits only one retry here. Combining these selected limits leaves **11–15 at 100 Hz but only 11–12 at 120 Hz**. This isn't proof of complete negotiation. The mixed SHINE/REIN rules in §9.5.2 are different.

## Six-pulse results

Seed 1, 50 superframes, type 1. `Failed` counts detected bad originals, `saved` successful retries and `lost` exhausted attempts. `Tail` counts failed units still awaiting a retry plus later units waiting for in-order release when the window closes.

| Hz | Qtx | Failed | Retries | Saved | Lost | Tail | Max extra wait | AAL5 kbit/s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100 | 11 | 270 | 270 | 270 | 0 | 0 | 5.67 ms | 9,582.7 |
| 100 | 15 | 270 | 270 | 270 | 0 | 0 | 7.64 ms | 9,582.7 |
| 120 | 11 | 354 | 354 | 354 | 0 | 0 | 5.67 ms | 9,019.8 |
| 120 | 12 | 354 | 354 | 354 | 0 | 0 | 6.16 ms | 9,019.8 |
| 120 | 13 | 348 | 348 | 342 | 6 | 0 | 6.65 ms | 9,019.8 |
| 120 | 14 | 273 | 272 | 191 | 81 | 12 | 7.14 ms | 8,946.1 |
| 120 | 15 | 190 | 188 | 24 | 164 | 15 | 7.64 ms | 8,932.7 |

The first failures of retries in this sweep occurred just past the calculated bound. This isn't a universal threshold: the pattern depends on event duration, amplitude, phase and DTU alignment. At 120 Hz, changing to seed 2 and phase 500 samples for ten superframes gave 0 failed retries out of 65 at `Qtx=11` versus 31 out of 35 at `Qtx=15`.

**Why are there fewer failed originals at 15?** Noise is now hitting the repeat instead. Counting errors on first transmissions alone would reward the worse schedule. Equally, the small rate difference between 11 and 15 hides very different packet loss. Here 15 packets at the cutoff account for the entire observed difference in delivered bytes. They aren't classified as permanent losses.

## How quickly does the queue fill?

The CLI prints three separate high-water marks (`queue/wait/held`):

- **Retained originals:** the circular transmit history reaches 11 entries after 11 slots on a clean start, about 5.42 ms. This bench keeps even good originals until their decision slot. Full history isn't a backlog of 11 bad packets.
- **Awaiting repair:** at 120 Hz with six pulses and `Qtx=11`, at most four detected bad originals were waiting at once. With single pulses the maximum was one.
- **Held for ordering:** in the six-pulse run up to eight completed units waited behind a hole. With single pulses up to ten waited: more of the following units had arrived intact. These maxima need not coincide.

With one pulse per event, `Qtx=11` delivered **10,822.4 kbit/s at 100 Hz** and **10,708.5 kbit/s at 120 Hz**, versus 11,392 clean. In both cases the no-retry control delivered the same number of packet bytes. Under saturation a repaired packet takes the place of a new packet. It changes *which* packets arrive and whether there are gaps, not the number of usable transmission opportunities. The bench doesn't model TCP congestion response, application retries or a source running below capacity.

## One corrupted packet that didn't ask for a retry

At 120 Hz with single pulses, type 1, seed 1 and `Qtx=11`, there were 102 events but only 101 detected bad originals. All 101 retries succeeded. **One more packet failed AAL5 verification.** At zero-based slot 400 (SID 120, timestamp 46), 142 wrong bits changed 0, 0, 1 and 45 octets in the four RS words. The decoder reported five corrected octets across the DTU and returned the expected SID, but 48 payload octets were wrong after descrambling. Beyond the four-octet correction radius of one word, an RS decoder can return a different valid codeword.

G.998.4 §8.1.2 offers **type 2**: trade one of this layout's three padding bytes for a CRC-8 at the tail. The CRC covers SID, timestamp, two padding octets and all 15 cells before scrambling. It uses the G.993.2 §9.5.2.3 polynomial `x⁸ + x⁴ + x³ + x² + 1`, LSB first per byte. The total remains 800 data bytes and 832 coded bytes.

Two checks answer different questions:

1. [Replay the exact post-demapper XOR mask](../../test_adsl_ginp_rein.py) on valid words of each format. With type 1 the SID survives and the body is wrong. With type 2 the CRC rejects the miscorrection. The mask test uses a known idle-cell body to isolate the error pattern.
2. Run `--crc` through the waveform again. Changing the bytes also changes the QAM labels and hence the observed error mask. All 102 bad originals were detected and recovered, with **zero CRC-only detections**: RS itself reported failure this time. It would be wrong to credit that waveform result specifically to the CRC check.

The continuous experiment assumes reliable, timely feedback, tracks known slot identity, and tests only a fixed one-repeat policy. It deliberately isolates scheduling from the separate [sampled return-word](adsl-rrc-lab.md) and [shared upload](adsl-ginp-upload.md) experiments. `--hz 180` is an extra near-collision stress case, **not** a third standardized REIN frequency. No hardware interoperability is implied.
