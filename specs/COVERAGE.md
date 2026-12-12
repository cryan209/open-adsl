# G.992.1 coverage

This document maps each clause of G.992.1 (06/99, with Corrigenda 1 and 2) to its
status on the bench. Unqualified results refer to Annex A (ADSL over POTS). It is a
digital, sample-level simulation of an ATU-C and an ATU-R joined by a
modelled loop. Analogue hardware is covered by reference circuit models,
and field performance by the G.996.1 test loops and noise.

Status key:

- **Done**: implemented and covered by tests.
- **Done (vendor-defined content)**: the spec fixes only the frame (such
  as a duration) and leaves the content to the vendor. The bench's choice
  is documented.
- **Modelled (reference circuit)**: analogue requirements on hardware
  around the transceiver. A reference circuit in `splitter.py` meets each
  limit under linear circuit analysis, including a component-tolerance
  sweep. This shows the limits can be met. It does not show that any built
  part meets them; that takes measurement, which a software bench cannot do.
  `measured.py` runs the same checks on a built part's network analyser
  sweeps and meter readings (STARTUP.md, "Checking built hardware"), so
  only the measurement is missing.
- **Run (G.996.1 models)**: performance tests run with the G.996.1
  loop, crosstalk and impulse models in `g9961.py`, with the results as
  stated. The modem is the bench's own, so the results describe this bench
  rather than any product.
- **Partial** indicates profile restrictions detailed in [regional profiles](REGIONAL.md).

| Clause | Subject | Status | Where |
| --- | --- | --- | --- |
| 1–4 | Scope, references, definitions, abbreviations | Informative | — |
| 5.1–5.2 | ATU-C and ATU-R transmitter reference models (STM, ATM) | Done | `gdmt_data.py`, `stm.py`, `atm.py` |
| 5.3 | Transmitter timing model | Partial | Nominal TTR and sliding windows in `annex_c.py` and `annex_c_bench.py`. |
| 6 | Transport capacity, overheads and total bit rates | Done | `gdmt_data.py`, `stm.py` |
| 7.1 | STM: V interfaces, simplex and duplex bearers, framing | Done | `stm.py` |
| 7.1.4, 7.2.2 | Payload transfer delay | Done | `gdmt_init.transfer_delay` |
| 7.2 | ATM: cell delineation, HEC, idle cells, cell-rate decoupling | Done | `atm.py`, `test_atm.py`. The ATU-C searches bit by bit in framing mode 0 (§7.2.4). `test_aal5.py` verifies a five-bit upstream shift over the sampled G.dmt link. AAL5 provides optional test traffic above the ATM layer. |
| 7.3 | Network timing reference | Done | `stm.py`, `gdmt_data.py` |
| 7.4 | Framing: superframes, fast and interleaved buffers, sync bytes, structures 0–3 | Done | `gdmt_data.py` |
| 7.5 | Scramblers | Done | `gdmt_data.py` |
| 7.6 | Reed-Solomon, FEC superframe sync, interleaving, S = 1/2 | Done | `rs.py`, `gdmt_data.py` |
| 7.7 | Tone ordering | Done | `gdmt_data.py` |
| 7.8 | Trellis-coded constellation encoder | Done | `trellis.py` |
| 7.9 | Uncoded constellation encoder | Done | `gdmt_data.py` |
| 7.10 | Gain scaling | Done | `bitloading.py` |
| 7.11.1–7.11.3, 7.12 | Subcarriers, IDFT, sync symbol, cyclic prefix | Done | `dmt.py`, `psd.py` |
| 7.11.4 | Inverse sync symbol | Partial | Inverse sync at hyperframe indices 275 and 68 in `annex_c.py` and `annex_c_bench.py`. |
| 7.13 | Transmitter dynamic range: clipping rate, noise and distortion floor | Done | `psd.py`: clip-rate monitor in SHOWTIME, and the Figure 7-21 MTPR test with clipping and a D/A quantizer (`psd.quantize`). A 14-bit converter with full scale at the 1e-7 Gaussian crest meets 3b + 20 dB for 15-bit tones. |
| 7.14, A.1.2 | Downstream transmit spectral mask | Done | `psd.py` |
| 7.15–7.16 | Dual bitmapping, FEXT bitmapping | Partial | Downstream FEXT and NEXT allocations in `annex_c.py` and `annex_c_bench.py`. |
| 8.1–8.13 | ATU-R functional characteristics (mirror of clause 7) | Done | as for clause 7 |
| 8.14, A.2.4 | Upstream transmit spectral mask | Done | `psd.py` |
| 8.15–8.16 | Dual bitmapping, FEXT bitmapping | Partial | Upstream FEXT and NEXT allocations in `annex_c.py` and `annex_c_bench.py`. |
| 9.1 | Clear EOC (G.997.1 HDLC link) | Done | `clear_eoc.py`, `oam.py` |
| 9.2 | EOC: organization, messages, ATU-R data registers, protocol states | Done | `oam.py`, `maintenance.py` |
| 9.3 | Indicator bits, line, STM and ATM primitives | Done | `oam.py`, `performance.py` |
| 9.4 | Failures and performance parameters (with G.997.1 §7) | Done | `performance.py` |
| 9.5 | Near-end and far-end test parameters (ATN, SNR margin, power) | Done | `maintenance.py` |
| 10.1.1 | Initialization overview | Done | `gdmt_init.py` |
| 10.1.2 | FDM or echo cancelling (overlapped spectrum) | Done | `echo_cancel.py`, `gdmt_init.py` |
| 10.1.3 | Service options: transport, framing, trellis, dual latency, NTR | Done | `gdmt_init.Profile`, `ghs_negotiation.py` |
| 10.1.4 | Resetting during initialization and data transmission | Done | `gdmt_init.py`, `lifecycle.py` |
| 10.1.5 | Hyperframe initialization | Partial | Pilot acquisition, paired SEGUE1 detection, response timers, continuous sampling, CRC recovery and rate conversion in `annex_c.py` and `annex_c_bench.py`. |
| 10.2–10.3 | Handshake through G.994.1 | Done | `ghs*.py` |
| 10.4–10.5 | Transceiver training: pilots, REVERBs, QUIETs, cutback | Done | `gdmt_training.py`, `gdmt_init.py` |
| 10.4.7, 10.5.4, A.3.6–A.3.7 | C-ECT, R-ECT | Done (vendor-defined content) | The spec fixes only the duration (512 symbols) and leaves the signal to the vendor. The bench sends the pilot or silence for FDM, and REVERB when echo cancelling. |
| 10.6–10.7 | Channel analysis: SEGUEs, RATES1, MSG1, CRCs, MEDLEY | Done | `gdmt_messages.py`, `gdmt_init.py` |
| 10.8–10.9 | Exchange: RA messages, MSG2, RATES2, B&G, SEGUE3/5, timing | Done | `gdmt_messages.py`, `bitloading.py`, `gdmt_init.py` |
| 11.1 | AOC channel and protocol | Done | `oam.py` |
| 11.2 | Bit swap, extended bit swap, superframe counting | Done | `oam.py`, `maintenance.py` |
| A.1.1, A.2.5 | Pilot tone 64, Nyquist tone | Done | `gdmt_training.py`, `psd.py` |
| A.1.3 | Reduced-NEXT downstream mask | Done | `psd.py`, `gdmt_init.Profile` |
| A.2.1–A.2.3 | ATU-R IDFT, sync symbol, cyclic prefix | Done | `dmt.py` |
| A.3.1–A.3.5 | Power cutback, loop attenuation estimates, C-PILOT1, R-REVERB1 | Done | `gdmt_training.py`, `gdmt_init.py` |
| A.3.8–A.3.9 | C-MSG2, R-MSG2 | Done | `gdmt_messages.py` |
| A.4 | Electrical characteristics: DC, voiceband, ADSL-band impedance | Modelled (reference circuit); checker ready for measurements | `splitter.py`, `measured.py`: reference ATU-C and ATU-R line interfaces (blocking capacitors and transformer) meet the DC resistance (A.4.1), the 4 kHz reactance window and its monotonic rise (A.4.2.1), and > 40 dB longitudinal balance over 30–1104 kHz (A.4.3.1, Figures A.4 and A.5) with 5 % capacitor mismatch and unequal strays. Voltage and ringing ratings (A.4.1) are component ratings. A.4.2.2 is the voiceband PSD of 7.14/8.14. `measured.py` checks A.4.1–A.4.3.1 on a built interface from a `.s1p` sweep, a DC resistance reading and balance readings. |
| Annex B | ADSL over ISDN | Partial | `gdmt_init.py --annex B`, B43, FDM, pilot 96, ISDN masks and extended B&G. |
| Annex C | ADSL alongside TCM-ISDN | Partial | C43, clock recovery, sliding windows, ATM and STM, C.6 EOC reads and C.8 AOC swaps in `annex_c.py` and `annex_c_bench.py`. |
| Annex D | ATU-C and ATU-R state diagrams, persistent LOS/LOF | Done | `lifecycle.py`, `performance.py` |
| Annex E | POTS splitters | Modelled (reference circuits); checker ready for measurements | `splitter.py`, `measured.py`. E.1 (Europe): a two-notch LC splitter for Zcomplex(1) meets return loss (Figure E.1), insertion loss and its distortion, isolation, DC resistance, LCL and 12/16 kHz pulse metering. E.1.6–E.1.7 (signal power, ringing) are ratings. E.2 (North America): remote and CO splitters meet Tables E.1–E.4 on the short and long loops, DC resistance, tip-ring capacitance and capacitance to ground, 2-port longitudinal balance, ADSL-band attenuation and loading. Under random component tolerance, every remote and E.1 build passes at ±2 % (98 % at ±5 %). The CO splitter passes on every build at ±1 % and about 90 % at ±2 %, so it would need 1 % parts. The [instrument checks](REGIONAL.md#instrument-readings) accept E.2.3.1.6, E.2.3.2.2 and E.4 readings in addition to E.1/E.2 network analyser sweeps. The tests use synthetic data. E.2.1.7 (optional): `splitter.Signature` models both Figure E.5 signatures across their stated tolerances. They draw no current at 0 to −60 V normal battery. The 4-tone set, the 3.0 V p-p balance test and ADSL leaking through either reference filter all stay below the lowest clamp threshold (6.6 V remote, 32.9 V CO), so the linear voiceband checks stand. Ringing does make them conduct: 103 V rms on −48 V peaks at 0.56 mA through the CO signature and 3.8 mA through the remote. `measured.py` checks a built signature's tester readings against the tolerance bounds. E.3 is for further study. |
| Annex F, G | Performance on regional test loops with crosstalk | Run (G.996.1 models): Category I and Annex G met; Category II not met | `g9961.py`, `annex_fg.py`. Crosstalk (F.2.1, G.1, G.2) is analysed and also run on the bench. All Category I and Annex G cases pass. The bench therefore qualifies as a Category I ATU, the basic category every ATU must support (F.1). Category II is optional. The bench passes it on T#7, T#9, T#13 and Mid-C, but not upstream on C#4, C#6 and C#8, so it does not claim Category II. Its fixed-gain loader is 2.5–5 dB short there. Even with optimal fine gains (−14.5 to +2.5 dB per tone within the 12.5 dBm aggregate, `bitloading.fine_gain_loading`), it is still 1–3.1 dB short. This is a coding limit, not a bench defect. The Shannon bound at 6 dB margin is 209–226 bits per symbol on these loops against 200 needed, a margin a G.992.1 code (RS plus trellis) cannot reach. The bench already credits that combination with about 7.7 dB of coding gain, leaving a 2.1 dB effective gap, closer to Shannon than the 4–4.5 dB usually quoted. The test conditions are as G.992.1 sets them: full-overhead framing (Table F.2 note), and all-subcarrier ADSL disturbers whose NEXT covers the upstream band (G.996.1 7.4). Impulse noise (F.2.2) passes on every Category I loop and on the Category II loops it runs, with depth-64 interleaving. G.992.1 sets the 12 ms delay limit only "for the crosstalk interference test" (F.2.1); F.2.2 carries over rates and crosstalk but not that limit. With the 12 ms option, impulse noise fails on five loops. F.2.3 POTS interference has no criterion (for further study). See STARTUP.md. |

## Bench choices left to the vendor

- Upstream uses tones 7–31.
- With FDM, downstream uses tones 33–255.
- With echo cancelling, downstream uses tones 7–255.
- The echo canceller has 24 taps and is fitted by least squares over 8 blocks within ECT.
- Equalizer and SNR measurement methods.
- Bit allocation within the margin and power constraints.
