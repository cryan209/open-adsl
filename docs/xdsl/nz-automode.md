[xDSL wiki](README.md) · [Telecom test profile](telecom-nz-adsl-profile.md) · [G.hs map](ghs-capabilities.md) · [ADSL2+ training](nz-training.md)

# Which ADSL mode would the DSLAM choose?

On one simulated 4.5 km pair, three defensible choices were **Annex L Mode 1, ordinary ADSL2, and Annex L Mode 2**. The copper didn't change. The enabled upstream masks and what the selector tried to maximize did.

[Telecom PTC 273:2012](https://web.archive.org/web/20190125035003id_/http://www.telepermit.co.nz/PTC273_Nov_26_2012.pdf) §6.5(3–5) asks the CPE to support G.992.5 A, G.992.3 A, G.992.3 L Mask 2 and G.992.1 A, advertise all supported modes in CLR, and follow the DSLAM's choice. It **doesn't publish the scoring algorithm**. [G.992.3 (04/2009)](https://www.itu.int/rec/T-REC-G.992.3-200904-I/en) Appendix VII gives an *informative* example: maximize downstream **plus** upstream **net** rate subject to constraints, using ADSL2+, ADSL2 and non-overlapped Annex L with **wide** upstream. That's Mode 1, not the narrow Mode 2 in the 2012 test profile.

## Run the comparison

```sh
python3 -m tools.nz_automode 500 2000 2500 3000 4500 5500 6100 6150 6250
python3 -m tools.nz_automode 4500 --profile typical --trace
python3 -m tools.nz_automode 4500 --metric down --trace
python3 -m tools.nz_automode 500 3000 6150 6250 --train
python3 -m tools.nz_automode 500 --profile legacy --ghs
```

[The selector](../../tools/nz_automode.py) estimates each candidate from the known loop response, **not from the three handshake tones**. It uses 26 AWG PIC, −140 dBm/Hz white noise, 12 dB targets, an 8 ms delay ceiling and no crosstalk. The next table shows predicted down/up net kbit/s before ATM. `–` means no two-way candidate in the search. Only one L mode is enabled at a time.

| m | G.dmt | ADSL2+ | ADSL2 | L1 | L2 | 2012 set, total |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 500 | 3552/928 | 24000/1200 | 11505/1200 | 4922/894 | 4922/405 | ADSL2+ |
| 2000 | 3552/928 | 10971/1200 | 9241/1200 | 4862/894 | 4862/405 | ADSL2+ |
| 2500 | 3552/928 | 6415/1200 | 6877/1200 | 4428/894 | 4428/405 | ADSL2 |
| 4500 | 864/736 | 748/887 | 920/887 | 1130/699 | 1130/364 | ADSL2 |
| 5500 | 128/480 | 135/596 | 212/596 | 274/498 | 274/286 | ADSL2 |
| 6100 | – | – | 45/426 | 62/377 | 62/230 | ADSL2 |
| 6150 | – | – | – | 45/361 | 45/217 | L2 |
| 6250 | – | – | – | – | – | none |

At 4.5 km, switching from ADSL2 to either split [Annex L mask](reach-extended.md) adds **209.2 kbit/s down**. Mode 1 costs **187.7 up**, a small net win. Mode 2 costs **522.6 up**, a large net loss. The resulting scores are:

- `--profile typical`: L1 totals **1,828.8** versus ordinary ADSL2 **1,807.3** kbit/s.
- Default `--profile 2012`: L1 is disabled. L2 totals **1,493.9**; ordinary ADSL2 wins.
- `--profile 2012 --metric down`: the selector ignores upload when ranking feasible pairs, so L2 wins.

The `2007` and `2012` options vary the mode set only, **not** the historical delay or PSD columns. `legacy` permits only G.dmt. Ties favour ADSL2+, then ADSL2, then L, then G.dmt. T1.413 is not modelled. These are not distance thresholds or measurements from a Telecom line card.

### Why ordinary ADSL2 can win before Annex L

With the [fixed launch model](telecom-nz-adsl-profile.md), ADSL2+ spreads the permitted power across more tones. When its upper band contributes little, ADSL2's stronger low tones can win. A transmitter redistributing power or a different noise spectrum could move or remove the crossover. At 500 m, `--case basic` also makes ADSL2 win: this synthetic receiver advertises optional D=224 for ADSL2 but **not** for ADSL2+. The default `large` case allows it in both.

ADSL2-family scores use [the framing search](../../tools/nz_adsl.py) with even parity counts 2–16, nominal INP ≥2, at least 32 kbit/s each way and a single ATM bearer. ADSL2/L advertise a 16,000 kbit/s downstream capability; ADSL2+ uses the supplied path field. No extra burst-alignment guard. The G.dmt comparison uses the ordinary ADSL spectrum, 2-bit minimum loading, 13-bit upstream maximum and [mode 3 framing](../../gdmt_init.py), S=1, D=32/16, one overhead byte and `N ≤ RD/4` as a two-symbol protection proxy. This restricts its short-loop downstream result to `32 × (128−16−1) = 3,552` kbit/s. It isn't a G.dmt limit, an exact equivalence to ADSL2 INP, or a recovered DSLAM template.

## What actually went over the wire?

`--ghs` runs [two G.hs transactions](../../tools/nz_ghs.py) on the [sampled A43 paths](../../tools/loop_reach.py) using the repository's startup, DBPSK modem, escaping, FCS and cleardown. `--trace` prints received segments after FCS verification. [G.994.1 (02/2021)](https://www.itu.int/rec/T-REC-G.994.1-202102-I/en) Table 13 gives **C then B**, rather than C then A: the remote requests that the central end choose.

| Direction | Received at 500 m | Purpose |
| --- | ---: | --- |
| R → C | 64 bytes | CLR first segment; selectors `01 00 01 81` and the first capability blocks |
| C → R | 2 | `11 01` = ACK(2), request next segment |
| R → C | 36 | Rest of CLR, including `2e 38 0f 10 00 60` |
| C → R | 57 | CL restricted to ADSL2+; the central policy ran on the reassembled CLR |
| R → C | 2 | `10 01` = ACK(1), completing transaction C |
| R → C | 2 | `01 01` = MR, starting transaction B |
| C → R | 35 | MS: selected mode, overhead and ATM bearer parameters |
| R → C | 2 | ACK(1); the **central** end initiates cleardown |

The ceiling in §10.3 is **64 octets per segment** before FCS and transparency bytes. The 100-byte CLR needs two frames. The second has no repeated message header. A missing ACK(2) cannot release the tail. ACK(2) is not the G.dmt R-ACK2 training option. At 500 m the eight segments plus startup and cleardown took **4.268 simulated seconds**. This excludes controller computation time.

Three important details for decoding the trace:

1. **Annex L isn't a separate top-level bit.** G.992.3 A/L shares a selector. G.994.1 Tables 11.30.6/11.30.6.1 and G.992.3 L.3.3 put supported masks in CLR (`03 41` for both mandatory upstream masks and non-overlapped downstream). CL and MS use `01 41` for L1 or `02 41` for L2. Here ordinary Annex A omits that child.
2. **The same integer can mean two different rates.** G.992.3 Table 7-18 and Annex K use 4 kbit/s units; G.992.5 Table 7-18 and Annex K use 8. Thus 1,200 kbit/s upstream is `04 2c` for ADSL2 but `02 16` for ADSL2+, before delimiters. The ATM children carry min, max, reserve, delay, error/INP and policy (G.992.3 Tables K.6/K.6a/K.15/K.16). Both paths request 6 kbit/s message overhead.
3. **MS doesn't repeat the path-depth bitmap.** G.992.3 Table 7-19 excludes those capability children. The remote validates MS against CL and retains the earlier [path 0 capabilities](nz-training.md). The eventual actual depth and bit map are selected in DMT training, not MS.

## Where the demonstration ends

`--train` implies G.hs. For the 500 m ADSL2+ choice the decoded capability is handed to [sampled initialization](../../tools/nz_training.py), including an independent tone measurement and adaptive parity search. **Four of four IP datagrams** arrived intact over PPPoA 0/100, at approximately 24,000/1,200 kbit/s bearer rates. This automode driver hands off between two simulations of the same loop, not one phase-continuous ADC recording. The file bench keeps the ADC cursors, clock estimates and noise streams running through the change from A43 to DMT, with either [a fixed central preference](adsl-files.md#start-with-ghs) or [automatic fallback after failed training](adsl-files.md#automatic-mode-fallback). The G.hs stage uses a per-carrier steady-state response and fixed gain; it doesn't estimate full-band channel loss or probe other modes.

For **ADSL2 and Annex L Modes 1 and 2**, `--train` now also runs the selected 512-point waveform through packet recovery. [Compare predictions against independent training and retry a failed call](nz-mode-trials.md) with `--compare` and `--retry`. The table above remains predictions, not observed SHOWTIME. Only **G.dmt** stops after G.hs in this driver. At 6,250 m the handshake still completed, but the central end sent an **empty MS**, acknowledged without starting data training. That differs from losing the handshake. Even a successful selection is not evidence of service qualification or reliable long-loop operation.

The codec accepts only the bench's fixed ATM profile, canonical fields, placeholder vendor ID and at most two CLR segments. No general unknown-field handling, full error recovery, equipment certification or proprietary operator selection logic is claimed. [Regression tests](../../test_nz_automode.py) check the received segments, incompatible choices, mode-dependent scoring, no-mode termination and the ADSL2+ packet handoff.
