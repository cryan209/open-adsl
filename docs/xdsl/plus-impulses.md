[xDSL wiki](README.md) · [G.dmt impulse tests](impulse-tests.md) · [ADSL2+](adsl.md) · [Impulse monitor](impulse-monitor.md)

# Does the extra ADSL2+ octave admit more impulse noise?

**In this experiment, yes.** On a simulated 1.5 km pair, loading the upper octave raised the gross downstream rate from 13.064 to 23.240 Mbit/s. With no impulse, both configurations delivered all 16 packets. With one 10 mV disturbance, the lower-band configuration still delivered all 16; the full-band configuration delivered 13. The result held at five positions within the same symbol.

The reason to try this particular waveform was a clue in the [G.dmt experiment](impulse-tests.md): the largest positive-frequency DFT bin of G.996.1 Test Impulse 1 lies near **2.054 MHz**. That's above the usual ADSL band but inside the extra ADSL2+ octave.

The [follow-up experiment](adsl-ginp-waveform.md) holds the path rate fixed and changes the recovery policy instead: interleaving versus a delayed second copy.

## What changed, and what didn't

Use the **same ADSL2+ receiver** for both runs. It samples at 4.416 MS/s and processes 1,024-point transforms. Both use the same 26 AWG cable model, training sequence, noise seed, −140 dBm/Hz background, 6 dB target margin, depth-16 interleaving, Reed–Solomon protection and 16 deterministic 1,500-byte packets. Trellis coding is off.

- **Lower only:** allow downstream data on tones 33–255 except pilot 64.
- **Full:** also allow tones 256–511. No additional power is given to the lower tones in the restricted run.

This isolates the decision to **load** the extra tones, not the effect of swapping analogue filters or changing modem generations. Training still uses the full grid. Per-tone transmit density is held at the full-band bench value (about −42.75 dBm/Hz); total data power and bits per symbol are not held constant. The framer adapts to each capacity. This is not an equal-rate test or a comparison against a real G.dmt modem.

## From wrong bits to lost packets

The table shows one injection beginning 200 samples into the receiver's FFT window for data symbol 16, counting from zero. Voltage is the **source table peak** before filtering. Each row is a fresh run, not a sequence of disturbances on one connection.

| Impulse | Loading | Wrong bits before correction | RS octets corrected | Uncorrectable codewords | Packets delivered |
| --- | --- | ---: | ---: | ---: | ---: |
| None | Lower | 0 | 0 | 0 | 16/16 |
| None | Full | 0 | 0 | 0 | 16/16 |
| 1 at 5 mV | Lower | 1 | 1 | 0 | 16/16 |
| 1 at 5 mV | Full | 143 | 70 | 1 | 15/16 |
| 2 at 5 mV | Lower | 71 | 41 | 0 | 16/16 |
| 2 at 5 mV | Full | 114 | 68 | 0 | 16/16 |
| 1 at 10 mV | Lower | 90 | 47 | 0 | 16/16 |
| 1 at 10 mV | Full | 482 | 4 | 16 | 13/16 |

Notice the **fall** from 70 corrected octets to four as the full-band disturbance doubles. The decoder is failing to repair more codewords, not seeing a cleaner signal. Read corrected and uncorrectable counts together. Also, one failed codeword needn't equal one lost packet: the receiver has to reconstruct ATM cells and check complete AAL5 packets.

Moving the 10 mV impulse to offsets `0, 200, 400, 600, 800` gave **73–114** wrong bits on the restricted grid and **436–482** on the full grid. These aren't independent field observations: the same payload, channel and noise realization were reused. The five placements don't cover every possible arrival time, particularly impulses straddling two receiver windows.

## Reproduce it without modifying the modem

Run the following Python from the repository root. It temporarily overrides two functions for each call to [run_direction](../../adsl2plus_link.py). The first limits data allocation after training. The second adds [the ITU waveform](../../g9961.py) to received samples after the line, so it represents a local disturbance at the subscriber, not a signal attenuated by the entire loop.

```python
from unittest.mock import patch
import math
import adsl2plus_link as link
import g9961

p = link.PROFILE
packets = link.bench_packets(16)
loop = g9961.Loop('PIC', [('section', 26, 1500)])
psd = link.transmit_psd('down')
vrms = math.sqrt(100 * 1e-3 * 10**(psd/10) * p.spacing)
original = link.Line.received
load = link.bit_table

def trial(stop, number, mv, offset=200):
    def limited(snr, tones, top, **kw):
        return load(snr, {k for k in tones if k < stop}, top, **kw)

    def disturbed(line, extra=0):
        samples = original(line, extra)
        first = 1500 + (link.REVERB + link.SEGUE) * p.size
        start = first + (link.MEDLEY + 16) * p.symbol + p.window + offset
        if number and len(samples) > start:  # not the training-only read
            wave = g9961.impulse(number, p.sample_rate, mv)
            assert start + len(wave) <= len(samples)
            for j, v in enumerate(wave):
                samples[start+j] += v * 1e-3 * line.scale / vrms
        return samples

    with patch.object(link, 'bit_table', limited), patch.object(link.Line, 'received', disturbed):
        r = link.run_direction('down', loop=loop, delay=1500, seed=1,
                               framed=True, packets=packets, depth=16)
    assert all(packet in packets for packet in r.packets)
    return (r.rate//1000, r.bit_errors, r.report.corrected,
            r.report.uncorrectable, len(r.packets))

for number, mv in [(0, 0), (1, 5), (2, 5), (1, 10)]:
    for stop in (256, 512):
        print(number, mv, stop, trial(stop, number, mv))
for offset in (0, 200, 400, 600, 800):
    print(offset, trial(256, 1, 10, offset), trial(512, 1, 10, offset))
```

The two occurrences of `1500` in the timing calculation and `delay` argument denote **samples of bench delay**, unrelated to the cable length in metres. `vrms` converts one tone's PSD over 4,312.5 Hz into RMS volts across 100 Ω. A training point `±1 ± j` produces a real sinusoid of RMS `line.scale` before line attenuation, giving the conversion above.

This uses the link bench's abbreviated training and per-tone cable magnitude model, not full G.994.1 negotiation, dispersive copper, a clipping ADC or a hardware conformance test. The common receiver sees the same injected waveform in both cases. What changes is which disturbed coefficients carry useful bits and how those bits are framed. A wider band won't necessarily cost packets on another line: on [long loops](loop-reach.md) the higher tones may carry no bits to begin with.
