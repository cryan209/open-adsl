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
| What were CAP, RADSL, HDSL and G.lite? Was VDSL always DMT? | [Early DSL and competing line codes](early-dsl.md) |
| How did a CAP modem agree to a speed it couldn't use? | [RADSL wake-up, clock exchange and retry](radsl-alert.md) |
| Can a receiver teach the transmitter to undo copper distortion? | [Precoded CAP versus G.dmt: ATM packet trials](radsl-packets.md) |
| Which variable CAP clocks actually work, and can both ends transmit together? | [Divider search, two-way packets and ADC isolation](radsl-clocks.md) |
| Can 40 ppm of clock error wipe out every packet? | [Simultaneous CAP streams, clock recovery and adaptive echo cancellation](radsl-stream.md) |
| Can an open branch change which modem is faster? | [Sampled CAP RADSL, DMT and original QAM VDSL](radsl-lab.md) |
| Why might a modem wait 2.1 seconds before trying ANSI? | [T1.413 fallback and Nokia R-MSG1](t1413-lab.md) |
| Could G.dmt be symmetric or use 2.208 MHz? | [Annexes C, H and I: timing, spectrum and framing](gdmt-annexes.md) |
| Could original ADSL change rate without retraining? | [G.dmt's proposed dynamic rate changes](gdmt-rate-changes.md) |
| How could a 7 MHz home LAN interfere with 1.1 MHz ADSL? | [Phone wiring, aliasing and radio notches](phoneline-lan.md) |
| Why did ADSL engineers put a microphone against a phone? | [Handsets, V.90 and metering pulses](telephone-coexistence.md) |
| Can two 50 mV spikes give completely different error counts? | [ITU impulse waveforms and an interleaving experiment](impulse-tests.md) |
| Does loading the extra ADSL2+ tones cost packets during a burst? | [A controlled upper-band experiment](plus-impulses.md) |
| Can a modem spot periodic noise even when CRCs stay clean? | [ADSL2 impulse histograms and their hidden settings](impulse-monitor.md) |
| Can ADSL2+ use G.INP over ATM? How can I tell? | [Handshake fields, upload cost and Lantiq driver evidence](adsl-ginp.md) |
| How much memory does an ADSL retry need? | [Recover an AAL5 packet and calculate the retry window](adsl-ginp-lab.md) |
| When does interleaving beat a retry? | [Sampled ADSL2+ burst recovery and delivery timing](adsl-ginp-waveform.md) |
| Can periodic interference hit both the original and its retry? | [Continuous G.INP, 100/120 Hz bursts, queue limits and CRC-8](adsl-ginp-rein.md) |
| What does downstream G.INP cost an actual ATM upload? | [Sharing upstream tones with the return channel](adsl-ginp-upload.md) |
| Can upstream noise make the exchange skip a needed retry? | [Sampled G.INP feedback and false ACKs](adsl-rrc-lab.md) |
| How does G.INP protect the request to resend? | [Retransmission, Golay coding and counters](ginp.md) |
| Why would VDSL2 transmit only nine symbols out of 64? | [Low-power states L2.1 and L2.2](vdsl-low-power.md) |
| How far can ADSL reach? How do branches affect the line? | [Loop lengths, handshake and packet tests](loop-reach.md) |
| Can one pair carry 2 Mbit/s each way? | [SHDSL, TC-PAM and regenerators](shdsl.md) |
| Why can SHDSL pick the wrong amplitude but recover the right bits? | [Run the 16- and 32-TCPAM lab](shdsl-lab.md) |
| How did ISDN basic rate find its frames and spot errors? | [MMS43 and 2B1Q basic-rate frames](isdn-lab.md) |
| How can a crossed DS1 circuit pass both CRCs? | [HDSL 2B1Q frames, DS1 and pair labels](hdsl-lab.md) |
| Why does a 64-CAP frame end in the middle of a symbol? | [Sampled 64/128-CAP HDSL and trellis decoding](hdsl-cap.md) |
| How fast could G.lite retrain without a full startup? | [G.lite fast retrain: FR1, FR2 and stored profiles](glite-lab.md) |
| Are 8, 12 and 24 Mbit/s absolute limits? | [Speed limits: tones, framing and net rates](speed-limits.md) |
| Will ADSL2+ double my speed? What does Annex M change? | [ADSL, ADSL2 and ADSL2+](adsl.md) |
| Can ADSL send both ways on one frequency like V.34? | [Echo cancellation and the shared-tone experiment](echo-cancellation.md) |
| Can an adaptive filter track changing echoes? How many ADC bits help? | [Echo lab: tracking, conversion and neighbouring ports](echo-lab.md) |
| When does sharing frequencies help a long copper line? | [Reach Extended ADSL2: four Annex L modes and a 6 km experiment](reach-extended.md) |
| What do 17a, 35b and 998 mean? | [VDSL and VDSL2](vdsl.md) |
| Why did NZ uploads sometimes improve when 998 took away upload spectrum? | [Compare 997 and 998 on the same copper](chorus-nz-speeds.md) |
| Why could a PPPoA modem work on Ethernet-based ADSL? What did HIGH, LOW and OFF do? | [NZ JetStream and UBA: 0/100, 0/110, ACKs and qualification](nz-uba.md) |
| What if the predicted fastest mode can't train? | [Sampled ADSL2 and Annex L calls, one-bit tones and retry at 6.1 km](nz-mode-trials.md) |
| How could a Telecom DSLAM select G.dmt, ADSL2, Annex L or ADSL2+? | [Automode scoring, sampled G.hs and handoff to packets](nz-automode.md) |
| Can the NZ test profile actually carry 24 Mbit/s? Does INP 2 always cover two whole symbols? | [Sampled ADSL2+ training, capability fields and burst alignment](nz-training.md) |
| What did Telecom NZ's 12 dB “Unlimited” ADSL test profile allow? | [PTC 273, Annex L Mode 2 and a two-symbol corruption test](telecom-nz-adsl-profile.md) |
| Did Chorus NZ use different VDSL frequencies? What were DLM-1 to DLM-8? | [New Zealand: DLM, 8b/17a and the 997 to 998ADE migration](chorus-nz.md) |
| What did Chorus mean by “other lines protected”? | [NZ vectoring trials, G.INP diagnostics and mixed-binder experiment](chorus-nz-vectoring.md) |
| How does a cabinet learn the interference between pairs? | [Vectoring, error feedback and friendly modems](vectoring.md) |
| Why would a short line transmit less power? | [Upstream and downstream power back-off](power-backoff.md) |
| Is G.fast just a wider VDSL2 profile? | [G.fast versus VDSL2](gfast.md) |
| How does a modem decide how many bits each frequency can carry? | [From handshake to showtime](signals.md) |
| What hardware did New Zealand's first JetStream network use? | [Early ADSL in New Zealand](new-zealand-adsl.md) |
| Which DSL chipsets went into Nokia's D50 exchange cards? | [D50 releases, from ADI to Texas Instruments](new-zealand-adsl.md#nokia-d50-exchange-firmware) |
| Why does a 1 ppm clock error break ADSL? What is the pilot tone for? | [Timing recovery, pilots and loop timing](clock-recovery.md) |
| Do I need a filter on every phone? What does a splitter do? | [Splitters and microfilters](splitters.md) |
| What happens if I pick up a phone mid-packet? | [Two-port copper simulator: CAP and G.dmt on changing wiring](copper-sim.md) |
| Can a modem locate an open circuit, joint or bridged tap? | [Single- and double-ended copper diagnostics from sampled voltages](copper-diag.md) |
| What do two extensions look like in a pulse trace? | [Mapping two bridged taps and mixed-gauge pairs](copper-map.md) |
| Can a bad joint pass packets while an open extension breaks DSL? | [Metallic tests: resistance, capacitance, leakage, foreign voltage and balance](metallic-lab.md) |
| How can the same loop resistance give very different radio interference? | [Common-mode conversion, noisy tones and predictive cancellation](common-mode.md) |
| What do the capability bytes in a DSL handshake mean? | [G.hs capability bit map](ghs-capabilities.md) |
| Which company is vendor ID 0x22 or ANDV? Why does the exchange care? | [T1.413 vendor numbers and G.hs provider codes](vendor-ids.md) |
| Why is sync faster than a download? | [ATM, PTM and packet overhead](transport.md) |
| Can one download use two copper pairs? | [Ethernet bonding, delay budgets and group membership](bonding.md) |
| Is the line noisy, capped or losing sync? | [Reading line statistics](line-stats.md) |
| Can nine severely errored seconds disappear without a reboot? | [Unavailable seconds and retroactive counters](unavailable-seconds.md) |
| Can a zero-bit tone still transmit? Why is the noise plot frozen? | [Raw diagnostic codes, blackouts and virtual noise](diagnostic-codes.md) |
| What do SOS, L2 exit and dying gasp mean in a log? | [What the modems say when a line goes wrong](link-events.md) |

## Which DSL is it?

Look for **mode** or **modulation** on the modem's status page. An advertised list of supported modes isn't necessarily the one in use. Frequencies below are approximate upper edges for common deployments, not guaranteed usable bandwidth.

| Mode | ITU-T recommendation | Distinguishing feature |
| --- | --- | --- |
| [HDSL](early-dsl.md) | G.991.1 | Symmetric 1.544 or 2.048 Mbit/s service using 2B1Q or, for some configurations, CAP |
| ADSL (G.dmt) | G.992.1 | Typically asymmetric; about 1.1 MHz over analogue telephone service in Annex A |
| G.lite | G.992.2 | Reduced-rate ADSL designed for splitterless installation |
| ADSL2 | G.992.3 | Similar spectrum to ADSL, revised framing and adaptation |
| [Splitterless ADSL2](early-dsl.md) | G.992.4 | Reduced mandatory rates; higher rates optional |
| ADSL2+ | G.992.5 | Extends downstream to about 2.2 MHz |
| VDSL | G.993.1 | First-generation very-high-speed DSL; distinct from VDSL2 |
| VDSL2 | G.993.2 | Multiple bands per direction; up to about 35 MHz on profile 35b |
| [SHDSL](shdsl.md) | [G.991.2](https://www.itu.int/rec/T-REC-G.991.2/en) | Symmetric service using pulse amplitude modulation rather than DMT |
| G.fast | [G.9701](https://www.itu.int/rec/T-REC-G.9701/en) | Very short loops; separates directions in time, with 106 or 212 MHz profiles |

## From the wiki to the bench

The articles explain real DSL and label examples specific to Open ADSL. The table above is **not** a support list. See [current status](../../README.md#current-status) and the [implementation matrix](../../specs/COVERAGE.md) for what runs in simulation. For primary sources, the [standards catalogue](../../specs/README.md) gives editions, downloads and clause references.
