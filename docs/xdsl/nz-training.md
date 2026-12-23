[xDSL wiki](README.md) · [Telecom NZ profile](telecom-nz-adsl-profile.md) · [G.hs fields](ghs-capabilities.md) · [NZ PPPoA](nz-uba.md)

# From six ADSL2+ capability bytes to packets on the line

On the same simulated 500 m pair, the receivers measured **7,170 downstream bits per data symbol** in all three trials. Yet the selected bearer rates were **7.16, 22.20 and 24.00 Mbit/s**. The difference came after channel measurement, when the receiver had to fit two-symbol impulse protection, a delay limit and the assumed modem capabilities together.

[tools/nz_training.py](../../tools/nz_training.py) by itself starts with a supplied G.994.1 parameter block. To recover it over the wire first, run [the sampled G.hs automode experiment](nz-automode.md) with `--train`. That driver also enables adaptive parity and [one-bit loading for ADSL2/2+ and Annex L](nz-mode-trials.md); long-loop results below use the original two-bit minimum for initial loading. It runs the existing [sampled ADSL2+ initialization](../../adsl2_init.py) with a new receiver policy. REVERB, MEDLEY, the actual PARAMS messages and SHOWTIME packets travel through the sampled link. No captured NZ firmware, line trace or modem interoperability is implied.

```sh
python3 -m tools.nz_training
python3 -m tools.nz_training --metres 3000 --case large --delay 16
```

## Which bits changed?

[G.994.1 (02/2021)](https://www.itu.int/rec/T-REC-G.994.1-202102-I/en) Table 11.44.0.3, `SPar(2)` octet 4 bit 1, introduces the G.992.5 Annex A **downstream PMS-TC latency path 0** `NPar(3)` child. Tables 11.44.19 through 11.44.19.5 give the wire layout; [G.992.5 §7.10, Table 7-18](https://www.itu.int/rec/T-REC-G.992.5-200901-I/en) gives the meanings. These are illustrative capability fields, not historical Chorus packet captures.

| Case | Downstream child, hex | Optional depth 224 | 24,000-byte capability |
| --- | --- | --- | --- |
| `basic` | `2e 38 0f 00 00 40` | No | No |
| `depth` | `2e 38 0f 10 00 40` | Yes | No |
| `large` | `2e 38 0f 10 00 60` | Yes | Yes |

- Octets 1–2 carry six rate bits each, high part first: `(0x2e × 64 + 0x38) × 8 = 24,000 kbit/s`. This is a capability ceiling, not an instruction to load 24 Mbit/s.
- Octet 3 `0f` permits `S₀` down to `1/(15+1) = 1/16` data symbol per codeword.
- Octets 4–6 advertise **individual** extra depths. `10` in octet 4 adds 224, not all depths through 224. Octet 6 `20` increases the permitted `(N−1)(D−1)` from 16,002 to 24,000. Changing just this bit lets a longer codeword fit at the same depth.
- `40` terminates the child. `80` isn't set because the upstream path 0 child follows in the parent block. Under §9.2.3, trailing empty payloads can be omitted: `2e 38 4f` is the compact basic example. The tool decodes only this known child, not the parent or other capabilities.

## What crossed the sampled link?

The bench applies [PTC 273](telecom-nz-adsl-profile.md) launch and rate limits, 12 dB targets, 8 ms maximum delay and INP 2. It uses 26 AWG PIC, −140 dBm/Hz noise, seed 1, no trellis or erasures. Each receiver measures its own tones, searches the permitted framing choices, then removes bits from the least robust constellations until the map fits `L`. It recomputes the ordering and minimum margin before encoding PARAMS. This replaces a rate estimate with an actual bit map.

| Case | Downstream `L` | RS(N,K) | Depth | Nominal delay | Down net kbit/s | R-PARAMS PMS bytes 8–12, zero-based |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| basic | 2,048 | (128,112) | 64 | 8 ms | 7,158.86 | `01 07 86 00 08` |
| depth | 7,168 | (71,55) | 224 | 5 ms | 22,201.73 | `01 2d 4f 00 1c` |
| large | 7,132 | (101,85) | 224 | 7 ms | 23,999.89 | `01 20 4f dc 1b` |

The **remote** receiver sends downstream choices in **R-PARAMS**. Under G.992.3 Tables 7-21/7-21a, these five bytes encode `M`, `T`, redundancy/depth and little-endian `L`. For the last row `4f` selects optional depth index 4 (224) and `R=2×(7+1)=16`. The bearer size is elsewhere in the message. The fastest path actually loads **36 fewer coded bits** than the middle row: parity costs 16 of 101 bytes instead of 16 of 71.

Upstream was unchanged: 375 → 373 bits/symbol and 1,198.93 kbit/s. [The regression](../../test_nz_training.py) compares decoded C-PARAMS and R-PARAMS against what the opposite receivers selected. All **12 packets** (two 1,492-byte IP datagrams per direction per case) arrived intact over PPPoA 0/100. This is a finite test, not a sustained TCP speed measurement. This trial omits the preceding G.hs transaction but inserts [SHOWTIME sync symbols](adsl-files.md). The [continuous G.hs file bench](adsl-files.md#start-with-ghs) reuses the same receiver policy with the path capability decoded from the handshake.

### Why more memory might do nothing

```sh
python3 -m tools.nz_training --field '2e 38 05 10 00 60' --delay 8
python3 -m tools.nz_training --field '2e 38 05 10 00 60' --delay 16
```

This modem advertises the same memory and optional depth, but `S₀,min = 1/6`. Depth 224 now requires **at least** `ceil(224/6/4) = 10 ms`. It cannot fit an 8 ms ceiling. The first run therefore uses depth 64 at 7,158.86 kbit/s. The second uses 224 at 17,462.86 kbit/s with 10 ms delay. These are controlled capabilities, not evidence of a particular retail modem or the settings of every port.

## When a failed initialization isn't the copper's limit

```sh
python3 -m tools.nz_training --metres 5500 --case large              # expected failure
python3 -m tools.nz_training --metres 5500 --case large --adaptive-r
python3 -m tools.nz_training --metres 5500 --case large --adaptive-r --guard
python3 -m tools.nz_burst
```

At 5.5 km the measured downstream budget was just 31 bits/symbol. The fixed search uses one mux frame per codeword, `SEQ=22`, and `T≥1`. Its 20 ms overhead-period limit requires `2NT×22/L ≤ 20`, hence **N ≤ 14**. Sixteen parity octets alone exceed that. The bench ended in `C-SILENT / R-SHOWTIME`, not a working bidirectional service. This is a limit of the selected search, not proof that all fixed-R implementations fail there.

Allowing `R=2,4,…,16` recovered both directions with **97.43/592.95 kbit/s**. Both packets each way arrived intact over five seeds (rates vary slightly). At 5.7 km seed 1 still delivered both ways at **38.86/538.83**. The modelled 160 kHz loss there is 68.99 dB, beyond the [56.4 dB historical qualification screen](nz-uba.md). Passing a quiet simulation and qualifying for service are different tests.

### Why 2.06 symbols of calculated protection didn't always protect two symbols

The first 5.5 km result uses `L=31, N=14, R=2, D=8`. The Table 7-7 calculation gives `4RD/L = 64/31 ≈ 2.06`. But a 62-bit error run can touch **nine octets**, depending on where it starts. Also, G.992.3 §7.7.1.5 inserts a dummy byte before interleaving an even-length word at this depth and removes it before transmission. Two bytes of the same word can end up only seven transmitted octets apart.

[tools/nz_burst.py](../../tools/nz_burst.py) inverts every demapped bit of two consecutive data symbols. It labels each wire octet by its original RS word independently of the receiver, then checks real PMS-TC delivery. For a padded width `W`, wire slot `t` before dummy removal satisfies `t = jW + iD` for original word `j`, byte `i`. Recover `i` with the inverse of `D` modulo `W`. The start repeats modulo one transmitted word every `8N/gcd(8N,L)` symbols.

For example, starting at symbol 41 hits words `6,5,4,11,10,9,8,7,6`. Word 6 takes two errors but RS(14,12) can correct only one. Starting at 46 hits only eight octets, yet word 9 is hit twice. The dummy matters even without a ninth byte.

| Search | L / N / R / D | Net down | Start phases | Within RS radius | Intact bearer prefix |
| --- | --- | ---: | ---: | ---: | ---: |
| Adaptive R | 31 / 14 / 2 / 8 | 97.43 kbit/s | 112 | 21 | 28 |
| Plus guard | 28 / 11 / 2 / 8 | 81.45 kbit/s | 22 | 22 | 22 |

One unguarded phase produced corrupt bearer bytes **without an uncorrectable RS indication**. Seven others exceeded the radius and raised a failure but left the compared bearer prefix intact. These are deterministic alignments and one data pattern, not probabilities of real disturbances.

The optional guard is a **bench policy**, not a replacement definition of ITU INP. For `q=R/2`, positions `q` bytes apart in one word start `qD` interleaver slots apart. Subtract at most `ceil(qD/(N+1))` for a deleted dummy stream when present. Require that many remaining slots to cover `ceil((2L + 8 − gcd(L,8))/8)` touched octets. This sufficient bound can reject viable alignments. Here it sacrificed about 16 kbit/s but protected all tested phases. The guarded sampled call still delivered both packets each way. For physical voltage disturbances rather than digital bit inversion, see [the impulse experiments](impulse-tests.md).
