[xDSL wiki](README.md) · [Splitters](splitters.md) · [Telephone coexistence](telephone-coexistence.md) · [CAP packet bench](radsl-packets.md)

# Picking up the telephone mid-packet

[The shared line simulator](../../copper.py) takes two real voltage streams and returns two receiver streams. It models **both the signal that crosses the line and the wave reflected back at each end**. Change the wiring at a specified sample without clearing the cable history. The line has no knowledge of symbols, packets or training.

```text
C modem ─── 3,000 m 26 AWG ───┬── R modem
                              ├── 15 m ── [optional filter] ── phone
                              └── 30 m ── open
```

Run [the phone experiment](../../tools/phone_line.py) from the repository root:

```sh
python3 -m tools.phone_line 3000 --duplex --impulse-mv 100
python3 -m tools.phone_line 3000 --duplex --filter
python3 -m tools.phone_line 3000 --duplex --splitter
```

## Simultaneous packets

Two CAP modems train in separate bursts on the same line, including sampled coefficient returns. Then both launch different 1,500-byte AAL5 packets at once: four downstream at 340 kbaud and one upstream at 85 kbaud. The ADC sees the superposition of the distant transmitter, its own reflection and receiver noise. The receivers keep their original settings. The second run lifts the phone halfway through the recording, **between downstream packets but inside the upstream packet**.

| Seed 1, 14-bit ADC | Downstream raw bit errors per block | Upstream errors | Intact PDUs down / up |
|---|---|---:|---:|
| Unfiltered, no change | 0, 0, 0, 0 | 0 | 4/4, 1/1 |
| Unfiltered, lift | 0, 0, 11784, 11723 | 3231 | 2/4, 0/1 |
| Handset filter, lift | 0, 0, 0, 0 | 0 | 4/4, 1/1 |

There were **no clipped samples** in these runs. The filter kept the previously learned channel usable. This test uses matched filtering in disjoint bands, known sample alignment, shared clocks and burst RMS gain setting; it does not apply perfect echo subtraction. See the [separate oscillator and adaptive cancellation experiment](radsl-stream.md) for drifting clocks with a synthetic hybrid.

## Why restoring the old settings works

The other part of the driver sends downstream packets one at a time. The phone changes state 3 ms into the selected record with a 100 µs transition. Each row below is a fresh packet, not a cumulative counter. The comparison holds the physical network fixed but not the rates, symbol counts or error protection.

| Unfiltered, 3 km | CAP raw bit errors | G.dmt raw bit errors | Packet result, both |
|---|---:|---:|---|
| On-hook | 0 | 0 | OK |
| Lift during record | 8790 | 5191 | Lost |
| Remain off-hook with stale settings | 11841 | 6108 | Lost |
| Update for off-hook | 0 | 0 | OK |
| Replace during record | 10019 | 3650 | Lost |
| Remain on-hook with stale settings | 13492 | 4428 | Lost |
| Restore original settings | 0 | 0 | OK |
| Inject Test Impulse 2, 100 mV setting | 24 | 104 | Lost |
| Next record, no update | 0 | 0 | OK |

The distinction is persistent mismatch versus short interference. Waiting for the hook transition to finish was insufficient. Waiting out the impulse was sufficient. For CAP the retained profile includes timing, gain, receive equalizer **and** corresponding transmit Tomlinson coefficients. For the fixed 1,536 kbit/s G.dmt control, the bench supplies a stationary channel response for bit allocation, window and frequency equalizer, not a measured retrain. The old response stays in use until the explicit update. This is a demonstration of why [stored profiles](glite-lab.md) can help, not an implementation of automatic G.lite retrain. With `--filter` all seven hook-test packets passed in both modes.

`--impulse-mv` scales the original [G.996.1 table](impulse-tests.md) before band limiting. The disturbance is injected locally at R, after the cable, not through the telephone filter. The two burst modes have different clocks and injection positions. No standardized immunity result or BER comparison follows from one packet.

## What the wiring changes

The phone is an **illustrative** parallel RC: 1 MΩ and 100 pF on-hook, 600 Ω and 4.7 nF off-hook. At 500 kHz the bare installation changes from 55.65 to 62.00 dB insertion loss; at 160 kHz the change is only 1.45 dB. The phase changes too. These are not measurements of a particular handset.

`--filter` puts the repository's [E.2 remote LC reference ladder](splitters.md) immediately before the phone. `--splitter` places the same low-pass before **both** extensions, leaving the modem on the line side. This isolates placement, not brand or filter quality. Try `--stub 75`: at G.dmt tone 138 (595.125 kHz) the on-hook open extension and phone wiring add 11.72 dB loss relative to plain cable, still 11.71 dB with a handset filter. Putting both extensions behind the splitter reduces the difference to less than 0.01 dB. A phone filter cannot remove a separate bridged tap.

## What can a receiver infer about this wiring?

The [diagnostic receiver](copper-diag.md) estimates cable length, gauge and a single fault using recorded probes rather than the network description. A separate one-ended test can locate an open or short without a remote modem.

## Build another line

```python
from copper import Network, Cable, Series, Branch, Load, Line

spur = Branch(Network([Cable(45, 26)]), Load(800, 2e-9))
net = Network([Cable(800, 24), spur, Series(3), Cable(500, 26)])
print(net.loss_db(300000), net.ports(300000))
line = Line(net, 2208000, noise=-140, seed=3)
line.switch(1200, Network([Cable(1300, 26)]), fade=64)
line.inject(1600, 'R', [.002, -.002])
central_rx, remote_rx = line.push([.1]+[0.]*2047, [0., .05]+[0.]*2046)
assert len(central_rx) == len(remote_rx) == line.at == 2048
```

* `Network.from_loop(loop)` converts [G.996.1](../../g9961.py) test loops. `Cable` uses the same frequency-dependent primary constants. `Network.gain()` is compatible with the insertion-gain interface; `.ports()` gives 100 Ω scattering coefficients. `1/net.input_y(f)` is the input impedance looking into the network terminated in 100 Ω.
* Cascade ABCD matrices for the trunk. A branch terminated by admittance Y contributes shunt admittance `(C+D Y)/(A+B Y)`. With `den = A+B/Z+C Z+D`, transmission is `2/den` both ways by reciprocity. Reflections use `(A+B/Z−C Z−D)/den` at C and `(−A+B/Z−C Z+D)/den` at R. An asymmetric network need not have equal reflections.
* `Line.push()` accepts equal-duration incident waves in volts into 100 Ω. It returns **outgoing waves**, not total terminal voltages. There is no extra direct local leakage term. Independent one-sided white noise densities in dBm/Hz give sample variance `100 × (fs/2) × 10^((noise−30)/10)` V² per receiver. Omit `noise` for noiseless operation.
* Overlap-save convolution retains both launch histories across calls. `switch()` crossfades stationary responses evaluated on the same history at **output** sample indices; `inject()` adds local voltage samples. This is not a time-domain solution of switching currents, ringing voltage, a nonlinear telephone or a DC battery feed. It does not model the travel time of a change propagating from an interior fault.
* Default FIR: 1,024 taps, 64 samples of modelling latency in addition to cable delay. Push zeros to drain tails. A tapered truncation avoids leaking long voice-band LC ringing into weak DSL bins. Check against `Network.ports()` for your bandwidth and length: this approximation is least reliable near DC and Nyquist. In the filtered 3 km example at 2.208 MS/s, complex relative through-response error is below 0.001 on tones 33–132 but about 0.15 at tone 255. Leave sampling headroom and increase taps and precursor delay for demanding cases.

[Tests](../../test_copper.py) check reciprocity, reversal, passive shunt signs, delay, chunk boundaries, noise power, frequency response, filter placement and packet recovery. The packet examples exercise a bounded timeline with separate training and fixed controls, not a claim of hardware interoperability.
