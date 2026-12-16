# xDSL wiki

**DSL** means *digital subscriber line*. The **x** stands for a family of ways to send data over a copper telephone pair. ADSL and VDSL2 can use the very same pair. What changes is which frequencies the modems can use, how they share them and how much data the line can sustain.

```text
Provider network ── DSLAM port ═════ copper pair ═════ modem ── home network
                              ──── downstream ────►
                              ◄──── upstream ──────
```

A **DSLAM** (digital subscriber line access multiplexer) has a modem for each subscriber line. It might be in an exchange, a street cabinet or a building. With fibre to the cabinet (FTTC), only the last stretch is DSL. That's why the cable distance to the cabinet can matter more than the distance to the exchange.

## Find a topic

| Question | Article |
| --- | --- |
| How far can ADSL reach? How do branches affect the line? | [Loop lengths, handshake and packet tests](loop-reach.md) |
| Can one pair carry 2 Mbit/s each way? | [SHDSL, TC-PAM and regenerators](shdsl.md) |
| Why can SHDSL pick the wrong amplitude but recover the right bits? | [Run the 16- and 32-TCPAM lab](shdsl-lab.md) |
| Are 8, 12 and 24 Mbit/s absolute limits? | [Speed limits: tones, framing and net rates](speed-limits.md) |
| Will ADSL2+ double my speed? What does Annex M change? | [ADSL, ADSL2 and ADSL2+](adsl.md) |
| Can ADSL send both ways on one frequency like V.34? | [Echo cancellation and the shared-tone experiment](echo-cancellation.md) |
| Can an adaptive filter track changing echoes? How many ADC bits help? | [Echo lab: tracking, conversion and neighbouring ports](echo-lab.md) |
| When does sharing frequencies help a long copper line? | [Reach Extended ADSL2: four Annex L modes and a 6 km experiment](reach-extended.md) |
| What do 17a, 35b, 998 and vectoring mean? | [VDSL and VDSL2](vdsl.md) |
| How does a modem decide how many bits each frequency can carry? | [From handshake to showtime](signals.md) |
| Why is sync faster than a download? | [ATM, PTM and packet overhead](transport.md) |
| Is the line noisy, capped or losing sync? | [Reading line statistics](line-stats.md) |
| Can a zero-bit tone still transmit? Why is the noise plot frozen? | [Raw diagnostic codes, blackouts and virtual noise](diagnostic-codes.md) |
| What do SOS, L2 exit and dying gasp mean in a log? | [What the modems say when a line goes wrong](link-events.md) |

## Which DSL is it?

Look for **mode** or **modulation** on the modem's status page. An advertised list of supported modes isn't necessarily the one in use. Frequencies below are approximate upper edges for common deployments, not guaranteed usable bandwidth.

| Mode | ITU-T recommendation | Distinguishing feature |
| --- | --- | --- |
| ADSL (G.dmt) | G.992.1 | Asymmetric; about 1.1 MHz over analogue telephone service |
| G.lite | G.992.2 | Reduced-rate ADSL designed for splitterless installation |
| ADSL2 | G.992.3 | Similar spectrum to ADSL, revised framing and adaptation |
| ADSL2+ | G.992.5 | Extends downstream to about 2.2 MHz |
| VDSL | G.993.1 | First-generation very-high-speed DSL; distinct from VDSL2 |
| VDSL2 | G.993.2 | Multiple bands per direction; up to about 35 MHz on profile 35b |
| [SHDSL](shdsl.md) | [G.991.2](https://www.itu.int/rec/T-REC-G.991.2/en) | Symmetric service using pulse amplitude modulation rather than DMT |
| G.fast | [G.9701](https://www.itu.int/rec/T-REC-G.9701/en) | Very short loops; separates directions in time, with 106 or 212 MHz profiles |

## From the wiki to the bench

The articles explain real DSL and label examples specific to Open ADSL. The table above is **not** a support list. See [current status](../../README.md#current-status) and the [implementation matrix](../../specs/COVERAGE.md) for what runs in simulation. For primary sources, the [standards catalogue](../../specs/README.md) gives editions, downloads and clause references.
