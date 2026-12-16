[xDSL wiki](README.md) · [SHDSL explained](shdsl.md) · [V.34 and echo cancellation](echo-cancellation.md)

# Inside an SHDSL transmission

In one noisy 16-TCPAM run, **23 samples were closer to the wrong amplitude, but every payload bit arrived correctly**. To see why, follow the bits from the receiver's request to the far transmitter, through the trellis and precoder, and back into the receiver.

```sh
python3 shdsl.py --kbps 2048 --levels 16
python3 shdsl.py --kbps 2048 --levels 32
python3 shdsl.py --kbps 2048 --levels 32 --noise .01
python3 shdsl.py --kbps 5696 --levels 32 --noise .01 --sender R
```

Run from the repository root with Python 3. These are **one-way symbol experiments**, not copper reach tests. The activation frame travels the other way. `--sender C` sends data from network to subscriber; `R` reverses those roles.

## What changed when we doubled the number of levels?

Results for three 6 ms frames, seed 1. Noise is the standard deviation of a real Gaussian sample in normalized mapper units, not dBm/Hz.

| Payload kbit/s | Levels | Noise | Symbols | Wrong nearest levels | Bit errors after Viterbi | Payload bit errors |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2,048 | 16 | 0.02 | 12,336 | 23 | 0 | 0 / 36,864 |
| 2,048 | 32 | 0.02 | 9,252 | 1,080 | 66 | 193 / 36,864 |
| 2,048 | 32 | 0.01 | 9,252 | 21 | 0 | 0 / 36,864 |
| 5,696 | 32 | 0.01 | 25,668 | 47 | 0 | 0 / 102,528 |

At the same payload rate the denser alphabet needs **25% fewer symbols**. But adjacent levels are now `2/32` apart instead of `2/16`. Halving the noise standard deviation restores the same spacing-to-noise ratio. The experiment holds noise per sample fixed, not physical receiver bandwidth or transmit PSD. These short runs illustrate the mechanism, not a measured error-rate curve.

## 1. The receiver chooses the code

G.991.2 doesn't prescribe a single universal pair of convolutional encoder polynomials. The **receiver** supplies two 21-bit masks, `A` and `B`, during activation. That lets a receiver request a code it knows how to decode. The transmitter also receives the channel precoder coefficients. In a downstream trial the subscriber sends `Tr` to configure the network transmitter; in an upstream trial the network sends `Tc`.

[shdsl_framing.py](../../shdsl_framing.py) builds the following 4,227-bit activation frame (Table 7-2):

| Bits, starting at 1 | Contents |
| --- | --- |
| 1–14 | Unscrambled sync `11111001101011` for Tc/Tr |
| 15–3,974 | 180 slots of 22 bits each for signed filter coefficients with 17 fractional bits; unused slots are zero |
| 3,975–4,016 | `A`, then `B`, least significant bit first within each |
| 4,017–4,144 | 128 vendor bits |
| 4,145–4,211 | Two pair-mode bits and 65 reserved bits; zero in this experiment |
| 4,212–4,227 | CRC-16 over bits 15–4,211, most significant coefficient first |

How do you tell a modem what code to use **before** it knows the code? Send the request using **uncoded 2-PAM**, at `−9/16` and `+9/16`. These are also points in the 16-TCPAM alphabet. The demo slices a clean, aligned Tc or Tr and checks its CRC before using the received parameters. `--noise` affects data only.

## 2. Only one bit per symbol enters the convolutional encoder

In 16-TCPAM, group the serial input as `X1, X2, X3`, first bit first. The encoder replaces `X1` with two parity outputs. `X2` and `X3` bypass that encoder and pick one of four levels with the selected low bits. In 32-TCPAM a fourth input bit also bypasses it.

The lab chooses `A = 111₂` and `B = 101₂` (a four-state example, **not** an ITU default). Let `p` be the previous `X1` and `q` the one before that:

```text
Y0 = X1 XOR p XOR q
Y1 = X1 XOR q
16-TCPAM label, high bit first: X3 X2 Y1 Y0
32-TCPAM label, high bit first: X4 X3 X2 Y1 Y0
```

The mapper isn't simply a signed integer DAC. As 16-TCPAM amplitude rises, the **high two bits** visit groups in Gray order `00, 01, 11, 10`. The low two bits count `00, 01, 10, 11` within each group. For example, `1100` is `+1/16` but `1000` is `+9/16`.

Try an impulse in `X1` with all bypass bits zero:

```sh
python3 - <<'PY'
from shdsl import encode, decode
bits = [1,0,0, 0,0,0, 0,0,0, 0,0,0]
points = encode(bits, 16, 7, 5)
print([int(x * 16) for x in points])  # [-9, -13, -9, -15]
points[0] -= .20  # Closer to the legal starting point -15/16 than -9/16.
print(decode(points[:1], 16, 7, 5))       # [0, 0, 0] if we stop here
print(decode(points, 16, 7, 5) == bits)  # True after seeing all four symbols
PY
```

The first decision affects which low-bit pairs are possible later. The Viterbi receiver keeps the lowest accumulated squared error for each state, then traces the winning sequence backward. It can choose a locally worse point because the following observations fit much better. The bypass bits have no such memory: the receiver picks the nearest level within each allowed group of candidates.

## 3. The transmitter can deliberately wrap a symbol around

In [shdsl.py](../../shdsl.py) the synthetic channel adds delayed copies of transmitted samples, with coefficients `+1/2, −1/4, +1/8`. Assume the receiver knows those values and requests matching precoding. Let `v` be the weighted sum of past **transmitted** symbols, not past mapper outputs.

```text
Transmitter sends y = wrap(x − v), where wrap keeps −1 ≤ y < 1
Channel delivers  r = y + v + noise
Receiver scores the distance wrap(r − candidate)
```

For a mapper output `x = −15/16` and feedback `v = +15/32`, subtraction gives `−45/32`. The transmitter adds two and sends `+19/32`. The channel adds `+15/32`, so the receiver sees `+34/32`. Subtracting two restores `−15/16` exactly. A conventional distance calculation without wrapping could make a large error at the boundary.

```sh
python3 shdsl.py --noise 0
python3 shdsl.py --noise 0 --no-precoder
```

The second command sends zero filter coefficients but leaves the delayed copies in the channel. It makes errors even with no random noise because this receiver has no substitute equalizer. This is **intersymbol interference**, not [leakage from your own transmitter](echo-lab.md).

## 4. Another V.34 connection: the same scrambler taps

Compare [V.34 §7](https://www.itu.int/rec/T-REC-V.34-199802-I/en) with G.991.2 Figures 7-1 and 7-2. The polynomials match in pairs:

| V.34 primary channel | SHDSL transmitter | Delayed scrambled bits XORed with the next input |
| --- | --- | --- |
| Answer modem | STU-C (network) | 5 and 23 |
| Call modem | STU-R (subscriber) | 18 and 23 |

The receiver uses the **received scrambled history**. One wrong scrambled bit at position `n` can therefore flip descrambled bits at `n`, `n+5` and `n+23` downstream, or `n`, `n+18` and `n+23` upstream. Positions count scrambler clocks; sync and stuff bits bypass it. This explains how 66 Viterbi bit errors can become 193 payload errors. Effects can cancel or fall in overhead, so the count isn't always exactly three times larger.

## 5. Why three frames give only two CRC checks

At 2,048 kbit/s, a synchronous frame carries four 3,072-bit payload blocks and **48 other bits**: 14 sync, four fixed indicators, 20 embedded operations channel bits, six CRC bits, two stuff IDs and two stuff bits. The six CRC bits arrive as **three separated pairs in the following frame**. They cover the preceding frame except its sync, CRC and stuff bits.

```text
Frame 1: payload A + no earlier check available to the receiver
Frame 2: payload B + CRC(A)
Frame 3: payload C + CRC(B)     ← CRC(C) is still pending
```

The lab compares the original payload directly as well. A last-frame error can therefore be visible even when the CRC counter says `0/2`. A real receiver doesn't have that copy of the original bits.

## Boundaries and evidence

This lab starts at a known frame boundary and uses one clean activation frame, a known channel, zero initial histories and bench-selected data sync words. The full-burst decoder supports up to eight delays (256 states); the wire fields allow twenty. It has no G.hs A4 negotiation, PMMS line probe, full activation sequence, filter training, pulse shaping, clock recovery, duplex echo path, EOC protocol or multi-pair alignment. It does **not** estimate SHDSL reach.

[Tests](../../test_shdsl.py) check the bit layout, independent polynomial division, scrambling, error propagation, modulo feedback, exhaustive short-sequence decoding and noisy bursts. Run `python3 -m unittest test_shdsl`.

**Primary source:** [pinned G.991.2 (12/2003)](../../specs/README.md), §§6.1.2–3, 6.2.4, 7.1–2, Tables A.9, F.1 and F.2. For distance, regenerators and other profiles see [SHDSL explained](shdsl.md).
