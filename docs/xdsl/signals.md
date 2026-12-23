[xDSL wiki](README.md) · [ADSL](adsl.md) · [VDSL2](vdsl.md) · [Packet transport](transport.md)

# From handshake to showtime

When the DSL light flashes, the modems are trying to agree on a way to communicate. **Showtime** is the state in which the DSL link can carry user traffic. It doesn't mean the router has an IP address yet.

## What the modems learn

The exact signals and ordering differ by generation. These are the questions to ask when reading a trace:

| Stage | Question | What to look for |
| --- | --- | --- |
| Handshake (G.hs, G.994.1) | Is there a mutually supported mode? | Capability lists and mode selection, not a final data rate |
| Discovery and training | Where does each symbol start? How does the line distort it? | Known signals for timing, gain and equalizer training |
| Channel analysis | How reliably can each tone carry data? | Measurements against known patterns such as MEDLEY |
| Parameter exchange | How should each end encode and decode data? | Agreed framing, error protection, bits and gains per tone |
| Showtime | Can the link keep carrying traffic as noise changes? | Data, error counters and negotiated adjustments |

In ADSL traces, **ATU-C** is the network transceiver and **ATU-R** is the remote (subscriber) transceiver. In VDSL2 the equivalents are **VTU-O** and **VTU-R**. Thus `C-` or `O-` signals travel downstream; `R-` signals travel upstream.

## One symbol, many tones

**Discrete multitone (DMT)** divides a wide channel into narrow, regularly spaced carriers. Imagine a chord played for a fixed time. The receiver knows the notes to listen for. On each note, the sender can vary both amplitude and phase to represent a value. This is **quadrature amplitude modulation (QAM)**.

1. Map groups of bits to points on each tone's in-phase and quadrature axes. For a simple uncoded 4-bit mapping there are 16 choices.
2. An inverse Fourier transform combines the tones into one block of time samples. A cyclic prefix copies samples from the end to the front to accommodate echoes.
3. With the right timing and a short enough effective echo response, the receiver removes the prefix, takes an FFT and corrects the gain and phase of each tone. It can then estimate which points were sent.

See the [constellation and waveform diagrams](../ADSL-FACTS.md) or follow the transforms in [dmt.py](../../dmt.py).

### Turning a bit table into a rate

The receiver can tell more points apart on a clean tone than a noisy one. **Bit loading** assigns more bits to the clean tones, leaving some unused. Consider four illustrative G.dmt data tones:

| Tone | Before | After interference on tone 42 |
| --- | ---: | ---: |
| 40 | 6 | 7 |
| 41 | 5 | 5 |
| 42 | 3 | 2 |
| 43 | 0 | 0 |
| Total bits per data symbol | 14 | 14 |

At 4,000 G.dmt data symbols/s these four tones contribute **56 kbit/s gross** either way. That count comes from 68 data symbols per 17 ms superframe. Don't multiply by the 4.3125 kHz tone spacing or assume every DSL mode has the same sync-symbol overhead.

Moving a bit like this is a **bit swap**. It requires spare capacity elsewhere and coordination between the two ends. **Seamless rate adaptation (SRA)** can change the total rate without a restart if supported and enabled. A **retrain** interrupts service and repeats initialization.

An earlier [G.dmt dynamic rate adaptation proposal](gdmt-rate-changes.md) fell between the two: no restart, but an explicit allowance for lost data during the change.

## Follow a trace in Open ADSL

Run `python3 ghs_pcm.py` to inspect mode negotiation and `python3 gdmt_init.py` to follow G.dmt through to data. See [startup notes](../../STARTUP.md) for the message sequence. The [ADSL2+](../../adsl2_init.py) and [VDSL2](../../vdsl2_init.py) Python initialization benches start with a mode already chosen by default. Use [the ADSL2/2+ file bench with `--ghs`](adsl-files.md#start-with-ghs) to include the sampled A43 exchange. Add `--clock-ppm 50` to either G.dmt command to watch both ends [recover each other's sample clock](clock-recovery.md).
