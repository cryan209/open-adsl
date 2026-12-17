[xDSL wiki](README.md) · [Echo-cancelled ADSL](echo-cancellation.md) · [Loop reach](loop-reach.md) · [SHDSL](shdsl.md)

# Echo lab: what happens when the line changes?

A modem can learn its own echo while the far end is quiet. How long is that estimate good for? What if the analogue input loses the wanted signal before the digital filter sees it? And could neighbouring DSLAM ports help each other?

Run these three small, deterministic signal experiments from the repository root:

```sh
python3 -m tools.echo_lab
```

[tools/echo_lab.py](../../tools/echo_lab.py) uses the bench's DMT transforms but doesn't modify the [G.dmt receiver](../../echo_cancel.py). The first experiment measures **echo rejection**, the second **signal to quantization error**, the third **signal to interference plus noise**. Higher is better, but the three dB figures aren't interchangeable.

## 1. Tracking an abrupt change

Start with a local transmitter on tones 7–255. The far end is silent for one training block, then sends independent data on tones 7–31 at 1% of local RMS amplitude. After three blocks, change the leakage coefficients and introduce another delayed copy. This is a controlled stand-in for a change in line impedance, not a measured telephone going off-hook.

Each filter sees its own samples and the mixed receiver input. Only the scorer knows the actual echo. It measures `10 log₁₀(echo power / residual echo power)` over each 512-sample FFT interval. The wanted signal isn't counted as residual echo. Time-domain filters predict each sample **before** updating from its error; frequency-domain filters predict an entire block before adapting.

| Estimator | Last block before change | First changed block | Third changed block |
| --- | ---: | ---: | ---: |
| LMS | 46.4 dB | 21.5 dB | 39.8 dB |
| Normalized LMS | 44.3 dB | 22.7 dB | 40.2 dB |
| Recursive least squares | 46.4 dB | 21.2 dB | 39.4 dB |
| Fixed complex gain per tone | Numerical floor | 11.5 dB | 11.5 dB |
| Tracking complex gain per tone | 36.7 dB | 11.4 dB | 23.1 dB |

**Why does the fixed FFT model start out nearly perfect?** The impulse response fits inside the cyclic prefix, symbol timing is exact, there's no receiver noise in this trial, and the first block excites every local tone with the far end silent. Dividing received by transmitted complex values gives each tone's exact gain up to numerical precision. The enormous initial rejection number printed by the script is not a hardware result.

After the change that model keeps subtracting the old echo. The tracking FFT estimator moves halfway toward the observed gain after every block. It recovers, but the observation now includes the far modem's data. Adapting when the path was already correct actually hurt the initial result.

### Why not always use RLS?

All three time-domain filters have eight coefficients. LMS follows the error gradient with a fixed step of 0.01. NLMS scales its 0.1 step by the recent transmit energy. RLS uses a forgetting factor of 0.99 and maintains an inverse correlation matrix. That matrix costs roughly quadratically with filter length, versus linear work for LMS. On this short, wideband example the extra work doesn't yield a clear winner. Different step sizes, a narrow transmit band or a longer leakage path could change the result.

The connection to **duplex V.34** is the adaptive filter driven by known local samples, not the FFT. A time-domain canceller can operate on a pulse-shaped voiceband waveform too. The simple one-gain-per-tone model depends on synchronized DMT blocks and a sufficiently long guard interval. It cannot be transferred unchanged to V.34. Also distinguish local cancellation from the [V.34 and SHDSL precoders](shdsl.md), which act at the far transmitter.

## 2. How much work must happen before the ADC?

Put the wanted waveform **80 dB below** the local leakage in RMS level. Suppress the leakage in the analogue domain, adjust gain so the largest mixed sample reaches 90% of bipolar full scale, then round to the nearest ADC code. Finally grant the digital canceller *perfect* knowledge of the remaining echo.

| Ideal ADC | No analogue suppression | 20 dB suppression | 40 dB suppression |
| --- | ---: | ---: | ---: |
| 12 bits | −15.1 dB | 5.1 dB | 25.3 dB |
| 14 bits | −2.8 dB | 17.2 dB | 36.8 dB |
| 16 bits | 9.1 dB | 29.3 dB | 49.3 dB |

These are **whole-waveform** ratios of wanted signal power to quantization error, not per-tone margins. In this example a 12-bit converter with 40 dB of front-end suppression beats a 16-bit one with none. Reducing the echo lets the gain stage amplify the wanted signal farther before hitting full scale. At roughly 6 dB per bit, 20 dB of headroom is worth about 3.3 ideal bits while leakage dominates.

If the mixed input is `wanted + echo + rounding error`, perfect subtraction still leaves `wanted + rounding error`. No digital algorithm can decide which of several analogue input values produced the same code. The experiment deliberately avoids clipping and doesn't include thermal noise, converter nonlinearity, jitter, oversampling or receive filtering. It is not an ADC specification for a modem.

## 3. What if two ADSL ports shared their transmit samples?

On one shared frequency at a DSLAM, model the receiver as:

```text
received = own coupling × own downstream symbol
         + neighbour coupling × neighbour downstream symbol
         + wanted upstream symbol + noise
```

Give each transmitter 32 isolated pilot slots to estimate its complex coupling. Then send 1,024 independent combinations of symbols. With local cancellation alone the output signal-to-interference-plus-noise ratio is **−17.2 dB**. With access to the neighbour's transmitted symbols and its estimated coupling, it rises to **20.0 dB**.

This is **coordinated near-end cancellation**, not a G.993.5 implementation. [VDSL2 vectoring](vectoring.md) addresses far-end crosstalk. Here both interfering transmitters are at the same end as the receiver, so their exact symbols can be available without decoding a distant modem. It works only to the extent that the ports share timing and data, the coupling estimate stays valid, and the receiver has enough dynamic range. An uncontrolled neighbour remains an interferer.

Compare the [ten-neighbour Annex L experiment](reach-extended.md), where the other signals are modelled as unknown noise. The difference is access to their waveforms, not an increase in transmit power.
