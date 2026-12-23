[xDSL wiki](README.md) · [CAP wake-up](radsl-alert.md) · [Precoded packets](radsl-packets.md) · [Echo cancellation](echo-cancellation.md)

# Variable-baud RADSL and simultaneous CAP traffic

At 3.7 km the fastest fixed setting to pass this packet test is 340 kbaud.
The variable clock reaches **510 kbaud**, raising the downstream RS input
budget from 2,560 to 3,840 kbit/s without changing upstream baud, modulation
order or code rate. At 3.5 km the answer changes depending on how many
packets we check. Neither result is a commercial reach guarantee.

```sh
python3 -m tools.radsl_clocks                       # list exact clock witnesses
python3 -m tools.radsl_clocks 3000 3500
python3 -m tools.radsl_clocks 3500 3600 3700 3800 --verify 3
python3 -m tools.radsl_clocks 4500 4800 --all
python3 -m tools.radsl_duplex 3000
python3 -m tools.radsl_duplex 3000 --headroom 2 --adc 12 --isolation 20 60
python3 -m unittest -v test_radsl_clocks
```

## Which clocks are actually encodable?

[T1.TR.59 (September 1999)](https://www.csd.uoc.gr/~hy530/docs/RADSL.pdf)
§5.2.3.2.2 gives the optional CAP clocks. Write them in Hz:

```text
Rd = 34,560,000 × N0 / (D0 × D1)
Ru = 2 × Rd / D2
1/2.3 < N0/D0 < 3.2
```

The printed ranges include 256 for N0 and D1 and 32 for D2. The trailer
in §§5.4.2.1.5.2.7–10 gives them **eight, eight and five bits**. The
[codec](../../tools/radsl_alert.py) doesn't assume zero means maximum.
It uses 1–255, 1–255 and 2–31, with D0 from 1–48 and nominal maxima of
1,088/136 kbaud. D1=256 could matter outside this search. The strict
oscillator ratio already rules out N0=256. These are nominal clocks, not
measurements against ppm tolerances.

Holding Ru at exactly 85,000 makes Rd a multiple of 42,500. For each D2,
[the search](../../tools/radsl_clocks.py) tries every D0 and D1 until it
finds an **integer** `N0 = Rd × D0 × D1 / 34560000` satisfying the bounds.
There are 15 distinct realizable downstream rates in this slice. For
example, 722.5 kbaud would need D2=17, but no literal tuple works. At
765 kbaud the first witness is `(17,6,128,18)`.

The remote sends `80 b0 86 e0 91 86 80 52` for that witness. Relative to
the fixed [680/85 poll](radsl-alert.md), byte two adds i12 and i13 (variable
request and support). The last four octets split N0 and D1 across fields;
D1's high bit is **i62**, not part of D2. The exchange replies with i4 set.
The bench keeps a shared predefined fallback in bytes three and four,
requires an exact echo of the dividers for the variable trial, and derives
the clocks from the **decoded reply**. A fixed-only responder can clear the
variable fields; that isn't counted as successful variable negotiation.

### A clock isn't a frequency plan

Table 2 supplies centres for predefined rates. For the others we extend the
line through its 340, 680 and 952 kbaud points: `fc = 240000 + 0.575 Rd`.
That interpolation/extrapolation is a **bench choice**. At 85 kbaud down
we use 288.875 kHz, not the 85 kHz centre listed for **upstream**. A 10%
roll-off pulse must fit wholly between 138 and 1,104 kHz in this experiment.
This leaves **12** candidates, in kbaud:

```text
765  680  637.5  595  510  425  382.5  340  255  170  127.5  85
```

The 765 kbaud upper edge is 1,100.625 kHz. This screen is not a PSD mask
test. The periodic waveform rounds the centre to its recording grid. The
fixed baseline uses only Table 14 codes 5 and 6 (340 and 680 with 85 up),
not every rate in Table 2 or every clock a vendor might implement.

## Selecting on packet delivery

Each candidate gets a fresh sampled poll, reply and S5 training. Both
receivers send their 16 complex coefficients back over the opposite
waveform. The same fixed coefficient record is used both ways, including
16 taps upstream rather than the minimum three. Each sender uses its
received quantized vector. The upstream locked scrambler uses delays 18/23,
not the downstream 5/23. New 1,500-byte AAL5 packets travel each way.

For the search, the bursts are separate. A candidate must recover both
packets byte for byte and have no declared uncorrectable RS words, even
in the idle tail. This uses test payload knowledge, not a line card's own
selection rule. The default then repeats once with fresh payloads and
noise, retaining the trained filters. `--verify 3` means **four** pairs
including the first. A single failure vetoes the candidate. Search goes
fastest first and can stop at the first passing fixed rate, because all
faster alternatives have been tested. `--all` disables that shortcut.

| Loop | Pairs required | Fixed kbaud | Best kbaud | Best downstream RS input kbit/s |
|---:|---:|---:|---:|---:|
| 3,000 m | 2 | 680 | 765 | 5,760 |
| 3,500 m | 2 | 680 | 680 | 5,120 |
| 3,500 m | 4 | 340 | 637.5 | 4,800 |
| 3,600 m | 4 | 340 | 595 | 4,480 |
| 3,700 m | 4 | 340 | 510 | 3,840 |
| 3,800 m | 4 | 340 | 425 | 3,200 |
| 4,500 m | 2 | none | 170 | 1,280 |
| 4,800 m | 2 | none | 85 | 640 |

Seed 1, 26 AWG PIC, no stub, −140 dBm/Hz. The budgets use `8 × Rd × 64/68`
for uncoded 256-CAP and RS(68,64), before ATM overhead. At 3,500 m the
680 kbaud downstream raw errors are 22, 25, 25, 19. The **fourth** burst
fails the screen despite having the fewest errors: one RS word is declared
uncorrectable. The AAL5 packet itself still arrives intact. Counting only
packet losses would have kept the faster clock. At 4,800 m the fastest two attempts fail at the coefficient
checksum, before payload testing. None of this establishes a target BER.

## Can the two transmitters run at once?

[tools/radsl_duplex.py](../../tools/radsl_duplex.py) puts both directions
on a common real sample clock for the **payload** after isolated training.
Use 170, 340 or 680 kbaud down with 85 up, so record lengths have a
power-of-two ratio. At 680 the two ADCs run at 5.44 MS/s. One upstream
record spans eight downstream records. The shorter launch repeats; the
remote scores one middle repetition without averaging. Each receiver gets
its far signal through the complex loop plus a local hybrid leakage model:

```text
e[n] = 10^(−isolation/20) × (local[n] − 0.35 local[n−3])
ADC input = far signal + white noise + e[n]
receiver input = quantize(ADC input) − e[n]
```

The two-tap hybrid is illustrative. A signed uniform ADC spans ±5 times
the mixed burst RMS by default. Perfect digital subtraction deliberately
gives cancellation every advantage. No quantizer can restore detail lost
**before** subtraction. Seed 1, 3,000 m, 680/85 kbaud:

| ADC | Isolation parameter | Down errors | Up errors | Down / up packet |
|---:|---:|---:|---:|---|
| 10 bits | 20 dB | 347 | 0 | lost / intact |
| 10 bits | 40 dB | 0 | 0 | intact / intact |
| 12 bits | 20 dB | 0 | 0 | intact / intact |

**No clipping** in these three cases. The low-frequency local transmitter
still consumes ADC range even though its band doesn't overlap the wanted
one. Reducing headroom to two at 12 bits and 20 dB isolation clips 982
samples down and 11,684 up; both packets fail. The converter counts have
different denominators (32,768 and 262,144). The model has no independent
clock drift, measured hybrid, analogue preselection, adaptive echo tracking
or continuous activation. The [simultaneous stream experiment](radsl-stream.md)
adds separate clocks, distinct packets and a learned hybrid filter. See also
the [echo lab](echo-lab.md).
