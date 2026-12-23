[xDSL wiki](README.md) · [Early DSL](early-dsl.md) · [Impulse tests](impulse-tests.md)

# Why ADSL engineers tested a telephone with a microphone

A DSL signal can produce audible noise **inside a telephone** even when there's no corresponding voice-band noise on the copper pair. That is why [G.996.1 (02/2001)](https://www.itu.int/rec/T-REC-G.996.1-200102-I/en) §5.3 specifies a microphone approximately **1 mm from the earpiece** for testing splitterless DSL.

## How the handset can make noise that the line analyser misses

The telephone's hybrid separates a two-wire connection into transmit and receive paths. Distortion on the line side can travel back onto the pair. Distortion in the earpiece amplifier, after the paths have separated, can reach the listener without travelling back to the exchange. With the handset on its cradle, the hook switch may disconnect the very components that cause the problem.

For a simple example of nonlinear mixing, suppose an amplifier has a small term proportional to the square of its input. Give it two sinusoids at 30 and 31 kHz. The cross term contains both their sum and their **1 kHz difference**. Neither input is audible, but the difference is. These are illustrative frequencies, not two G.dmt carriers. In fact, ideal steady tones on the standard 4.3125 kHz grid would have differences that are multiples of 4.3125 kHz. A real modulated waveform isn't a set of unchanging sinusoids.

G.996.1 §§5.3.2–5.3.3 use the same handset for three readings. The microphone is centred on the earpiece with the gap unsealed. The sound level meter uses B weighting and slow response.

| Reading | Telephone connection | DSL transmitters | What it establishes |
| --- | --- | --- | --- |
| SP1 | Quiet | Off | Acoustic floor |
| SP2 | Simulator adds the permitted telephone-network noise | Off | What acceptable line noise sounds like on this handset |
| SP3 | Simulator noise off | On | What the listener hears with DSL |

The comparison is **SP2 − SP3**, not SP3 − SP1. A positive result means the DSL case is quieter than the telephone-service reference for that handset. For example, readings of 25, 39 and 36 dB put DSL 11 dB above the quiet floor but still 3 dB below the reference. This says nothing about every other telephone model. For fax machines and dial-up modems the recommendation calls for performance measurements instead of listening tests.

## The reverse test: can the telephone break DSL?

With a customer splitter, G.996.1 §5.1.4 specifies a different procedure. Train with crosstalk, then let the phone ring 25 times, answer a ringing phone 25 times, perform 25 off-hook/on-hook cycles and try both pulse and tone dialling. Watch the DSL channels for errored seconds. Ringing, interrupting the ring by answering, and lifting an idle handset are distinct disturbances.

This helps explain why [G.lite kept retrain profiles](early-dsl.md#glite-remembered-the-telephone) and why a [home network sharing the sockets](phoneline-lan.md) had its own switched-load tests. A passive filter can protect both services: limit how much DSL reaches the phone and limit how much the phone changes the load seen by DSL.

Try the [two-port copper simulator](copper-sim.md) to switch the handset load while CAP or G.dmt packets are in flight, then compare a filter at the phone with one at the building entrance.

## The 4 kHz step was there for V.90

[Original G.992.1](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en) Annex A, Figures A.1–A.3, Note 5, records an explicit design change to protect **V.90 dial-up**. The proposed mask had sloped down at 21 dB per octave to reach −97.5 dBm/Hz at 3.4 kHz. The designers extended that low limit to 4 kHz instead.

For Figure A.1 the limit just below 4 kHz is −97.5 dBm/Hz; the formula just above starts at −92.5 dBm/Hz. That 5 dB step corresponds to a factor of about **3.16 in permitted power density**. It's a limit on leakage, not a demand to transmit a step in power. The figure also specifies a separate total voice-band power limit. Its PSD measurements use 100 Ω, while the POTS-band total power measurement uses 600 Ω.

## The gap above speech wasn't always empty

A simplified diagram often leaves the space between 4 kHz and the first DSL data tones blank. Real telephone networks used some of it:

- **Europe:** G.992.1 §E.1.9 specifies 12 or 16 kHz pulse metering, ±1%, with less than 3 dB splitter insertion loss in 200 Ω. These were signals for metering calls.
- **Japan:** §E.4.3.2 lists 16 kHz metering, 7.8 kHz OVS signals and OFFTALK services extending to 7 kHz. It leaves detailed measurement methods for further study.

That's why “pass speech and reject everything above 4 kHz” isn't a universal splitter design. Which services must survive depends on the local telephone network. See [the Annex E reference designs](splitters.md) for a European filter that passes metering.
