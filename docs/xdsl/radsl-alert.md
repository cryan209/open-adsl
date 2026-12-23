[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [CAP versus DMT](radsl-lab.md) · [ANSI DMT fallback](t1413-lab.md)

# How single-carrier RADSL woke up

A modem can agree to 680 kbaud on a line that won't carry its training
signal at that speed. [tools/radsl_alert.py](../../tools/radsl_alert.py)
sends the request and reply **at different, fixed clocks**, then tests the
agreed clocks on the same copper. At 4.5 km a second poll recovers a usable
16-CAP probe. At 5 km both exchanges succeed but both downstream probes fail.

```sh
python3 -m tools.radsl_alert 3000 4500 5000 --probe
python3 -m tools.radsl_alert 3000 --local 0x20
python3 -m tools.early_qam 500 1500 3000 4500 --tr59
python3 -m tools.early_qam 3000 --tr59 --tap 75
python3 -m unittest -v test_radsl_alert
```

Source: [Committee T1 Technical Report 59, Single-Carrier Rate Adaptive
Digital Subscriber Line, September 1999](https://www.csd.uoc.gr/~hy530/docs/RADSL.pdf),
§§5.2.3.2–4 and 5.4.2.1, Figures 60–61 and 65–66. PDF SHA-256
`c94a068a84a892313e50280700adbd9ab405b0e0fef8987d84384fd8706cb8dc`.
This is a **technical report**, not the ANSI T1.413 DMT specification or a
claim that a particular CAP4 card implemented it.

## Two clocks just to say hello

The remote sends RS0 at 85 kbaud and the central end answers with CS0 at
340 kbaud (§5.4.2.1.5.2.1). The similar **S0′** signal later in the
sequence uses 136 kbaud downstream, not 340. Its minimum is only four
periods. The lab implements the first poll and reply, not S0′.

* Generate a 63-symbol sequence with `x[n] = x[n−5] XOR x[n−6]`, starting
  `000001` in printed order. Map zero to −A and one to +A. Its circular
  autocorrelation is 63 at zero lag and −1 at all 62 other offsets.
* Send 60 periods, then a zero start bit, 64 information bits, odd parity
  and two one stop bits. Each one sends a whole PN period. A **trailer
  zero** sends 63 zero-amplitude symbols, not 63 copies of −A. Figure 65
  marks the origin even though its caption calls this a two-point signal.
* This gives `(60 + 68) × 63 = 8,064` symbols per burst: 94.871 ms up,
  23.718 ms down. These are waveform durations, not total activation time.

Each end generates real eight-sample-per-symbol CAP, applies complex loop
response and white noise, and uses a matched filter. The receiver knows
the sampling clock and has a bounded recording, but not the symbol offset.
It averages the repeated interior, correlates all 63 phases and uses the
first missing period after the preamble as the start. A complex reference
from the received preamble handles polarity and phase. `@49` means the
first detected symbol in the record, including a 48-symbol bench guard;
it is not a distance measurement. Correlation and slicing thresholds are
local choices. Parity detects single bit changes, not all double errors.

## Reading a poll

At 3 km, limit the exchange to capability `0x20`:

```text
RS0  80 80 86 e0 80 80 80 00   remote asks for 680/85, offers both clocks
CS0  90 80 85 a0 80 80 80 00   central replies 340/85, offers only that pair
```

The trailer sends `i0` first. The high bit of each octet except the last
says another follows. `i4` distinguishes a reply. The low nibble of octet
three selects a pair from Table 14. Octet four advertises Table 15 bits:
`0x20` allows selection 5 (340/85); `0x40` allows 6 (680/85). These are
**not** Nokia host command numbers. The first octet lists cutback in the
order `i2,i3`; the codec takes that literally, so 6 dB sets `i3`. It encodes
but does not apply cutback. The demo uses zero reduction, version field zero,
normal data start, automatic constellation mode and zero variable-clock
parameters. The [variable-clock lab](radsl-clocks.md) also sends and
receives nonzero dividers. Unsupported fields are rejected, not silently
reinterpreted.

### The report's tables don't describe the same set

§5.2.3.2.1 and Table 2 list five predefined downstream clocks, including
**170 kbaud**, absent from the four selectors in the [D50 study](../../tools/nokia_d50/README.md#cap4-radsl-line-card).
Tables 14–15 instead give five combinations with 136 kbaud upstream and
only two with 85 kbaud upstream. Neither table gives a 170 kbaud selection.
The lab implements all seven trailer codes but only probes **5 and 6**:
those are the only pairs with a Table 2 centre for both directions. It
doesn't manufacture a missing code or infer the hardware's full capabilities.

## A successful poll followed by a failed probe

`--probe` sends independent S5-style arbitrary uncoded 16-CAP blocks using
Figure 66's bit labels. The [adaptive receiver](radsl-lab.md) trains on
part of each block, then scores 944 symbols. If either direction has a
wrong bit, the bench repolls without the failed clock. This is an experiment,
**not** the Figure 60 timer sequence, a BER guarantee or a bearer rate.

| 26 AWG loop | First 680 kbaud downstream | Second 340 kbaud downstream | 85 kbaud upstream |
|---:|---:|---:|---:|
| 3,000 m | 0 / 3,776 wrong | not needed | 0 wrong |
| 4,500 m | 1,021 / 3,776 | 0 / 3,776 | 0 wrong both times |
| 5,000 m | 1,231 / 3,776 | 165 / 3,776 | 0 wrong both times |

The PN trailer gets 63 symbols per decision and the reply uses a narrower,
lower band than the first data probe. Even at the **same** clock a clean
PN reply needn't imply clean four-bit symbols. S1/S2 scrambler transitions,
Tomlinson coefficient exchange, trellis coding and payload framing remain
outside this experiment. The [packet lab](radsl-packets.md) takes the next
step: sampled coefficient feedback, Tomlinson precoding and actual ATM/AAL5
delivery with a G.dmt control.

## Revisiting the earlier speed comparison

`--tr59` changes the nominal placement and available clocks in the original
CAP experiment. Table 2 gives downstream centres 318.2, 340, 435.5, 631,
787.4 kHz for 136, 170, 340, 680, 952 kbaud respectively; upstream is
85 kHz at 85 kbaud. The FIR-equivalent periodic synthesis rounds centres
to the nearest recording bin. The 10% roll-off, uncoded width choices and
margin search remain illustrative, not the report's complete modulation.

| Loop | Earlier CAP placement | Table 2 CAP placement | Same DMT8 control |
|---|---:|---:|---:|
| 500 m | 7,616 | 7,616 | 7,104 |
| 3,000 m | 5,712 | 4,080 | 5,236 |
| 3,000 m + 75 m open tap | 4,080 | 2,720 | 4,332 |
| 4,500 m | 1,360 | 680 | 1,596 |

Gross kbit/s, seed 1. **The earlier 3 km CAP lead disappears even without
the branch.** Moving 952 kbaud from 663.6 to 787.4 kHz drops its measured
probe SNR from 34.8 to 30.0 dB. The winner becomes 680 × 6. The extra
170 kbaud option isn't responsible for the loss. The report references
T1.413 masks and §5.2.3.4 separately limits aggregate power. A centre
frequency does not define a compliant pulse shape: the illustrative 952
kbaud spectrum extends above 1.104 MHz. `--limited` tests a hard cutoff,
not compliance. It leaves the 3 km winner unchanged.
