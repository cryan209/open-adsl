# G.992.1 coverage

This document maps each clause of G.992.1 (06/99, with Corrigenda 1 and 2) to its
status on the bench. The bench targets Annex A (ADSL over POTS). It is a
digital, sample-level simulation of an ATU-C and an ATU-R joined by a
modelled loop. Clauses that specify analogue hardware or field performance
are listed with the reason they are out of scope.

Status key:

- **Done**: implemented and covered by tests.
- **Bench**: implemented with a documented bench choice. These are places
  where the spec leaves the choice to the vendor.
- **Analogue**: a physical or electrical requirement that a sample-level
  simulation cannot check.
- **N/A**: applies only to Annex B or Annex C.

| Clause | Subject | Status | Where |
| --- | --- | --- | --- |
| 1–4 | Scope, references, definitions, abbreviations | Informative | — |
| 5.1–5.2 | ATU-C and ATU-R transmitter reference models (STM, ATM) | Done | `gdmt_data.py`, `stm.py`, `atm.py` |
| 5.3 | Transmitter timing model | N/A (Annex C) | — |
| 6 | Transport capacity, overheads and total bit rates | Done | `gdmt_data.py`, `stm.py` |
| 7.1 | STM: V interfaces, simplex and duplex bearers, framing | Done | `stm.py` |
| 7.1.4, 7.2.2 | Payload transfer delay | Done | `gdmt_init.transfer_delay` |
| 7.2 | ATM: cell delineation, HEC, idle cells, cell-rate decoupling | Done | `atm.py` |
| 7.3 | Network timing reference | Done | `stm.py`, `gdmt_data.py` |
| 7.4 | Framing: superframes, fast and interleaved buffers, sync bytes, structures 0–3 | Done | `gdmt_data.py` |
| 7.5 | Scramblers | Done | `gdmt_data.py` |
| 7.6 | Reed-Solomon, FEC superframe sync, interleaving, S = 1/2 | Done | `rs.py`, `gdmt_data.py` |
| 7.7 | Tone ordering | Done | `gdmt_data.py` |
| 7.8 | Trellis-coded constellation encoder | Done | `trellis.py` |
| 7.9 | Uncoded constellation encoder | Done | `gdmt_data.py` |
| 7.10 | Gain scaling | Done | `bitloading.py` |
| 7.11.1–7.11.3, 7.12 | Subcarriers, IDFT, sync symbol, cyclic prefix | Done | `dmt.py`, `psd.py` |
| 7.11.4 | Inverse sync symbol | N/A (Annex C) | — |
| 7.13 | Transmitter dynamic range: clipping rate, noise and distortion floor | Bench | `psd.py` (checked on synthesized signals; no DAC model) |
| 7.14, A.1.2 | Downstream transmit spectral mask | Done | `psd.py` |
| 7.15–7.16 | Dual bitmapping, FEXT bitmapping | N/A (Annex C) | — |
| 8.1–8.13 | ATU-R functional characteristics (mirror of clause 7) | Done | as for clause 7 |
| 8.14, A.2.4 | Upstream transmit spectral mask | Done | `psd.py` |
| 8.15–8.16 | Dual bitmapping, FEXT bitmapping | N/A (Annex C) | — |
| 9.1 | Clear EOC (G.997.1 HDLC link) | Done | `clear_eoc.py`, `oam.py` |
| 9.2 | EOC: organization, messages, ATU-R data registers, protocol states | Done | `oam.py`, `maintenance.py` |
| 9.3 | Indicator bits, line, STM and ATM primitives | Done | `oam.py`, `performance.py` |
| 9.4 | Failures and performance parameters (with G.997.1 §7) | Done | `performance.py` |
| 9.5 | Near-end and far-end test parameters (ATN, SNR margin, power) | Done | `maintenance.py` |
| 10.1.1 | Initialization overview | Done | `gdmt_init.py` |
| 10.1.2 | FDM or echo cancelling (overlapped spectrum) | Done | `echo_cancel.py`, `gdmt_init.py` |
| 10.1.3 | Service options: transport, framing, trellis, dual latency, NTR | Done | `gdmt_init.Profile`, `ghs_negotiation.py` |
| 10.1.4 | Resetting during initialization and data transmission | Done | `gdmt_init.py`, `lifecycle.py` |
| 10.1.5 | Hyperframe initialization | N/A (Annex C) | — |
| 10.2–10.3 | Handshake through G.994.1 | Done | `ghs*.py` |
| 10.4–10.5 | Transceiver training: pilots, REVERBs, QUIETs, cutback | Done | `gdmt_training.py`, `gdmt_init.py` |
| 10.4.7, 10.5.4, A.3.6–A.3.7 | C-ECT, R-ECT | Bench | Vendor-defined. The bench sends the pilot or silence for FDM and REVERB when echo cancelling. |
| 10.6–10.7 | Channel analysis: SEGUEs, RATES1, MSG1, CRCs, MEDLEY | Done | `gdmt_messages.py`, `gdmt_init.py` |
| 10.8–10.9 | Exchange: RA messages, MSG2, RATES2, B&G, SEGUE3/5, timing | Done | `gdmt_messages.py`, `bitloading.py`, `gdmt_init.py` |
| 11.1 | AOC channel and protocol | Done | `oam.py` |
| 11.2 | Bit swap, extended bit swap, superframe counting | Done | `oam.py`, `maintenance.py` |
| A.1.1, A.2.5 | Pilot tone 64, Nyquist tone | Done | `gdmt_training.py`, `psd.py` |
| A.1.3 | Reduced-NEXT downstream mask | Done | `psd.py`, `gdmt_init.Profile` |
| A.2.1–A.2.3 | ATU-R IDFT, sync symbol, cyclic prefix | Done | `dmt.py` |
| A.3.1–A.3.5 | Power cutback, loop attenuation estimates, C-PILOT1, R-REVERB1 | Done | `gdmt_training.py`, `gdmt_init.py` |
| A.3.8–A.3.9 | C-MSG2, R-MSG2 | Done | `gdmt_messages.py` |
| A.4 | Electrical characteristics: DC, voiceband, ADSL-band impedance | Analogue | Requires a line interface model. The bench loop is a flat gain, a delay, noise and optional reflections. |
| Annex B | ADSL over ISDN | N/A | — |
| Annex C | ADSL alongside TCM-ISDN | N/A | — |
| Annex D | ATU-C and ATU-R state diagrams, persistent LOS/LOF | Done | `lifecycle.py`, `performance.py` |
| Annex E | POTS and ISDN splitters | Analogue | Passive filters outside the ATU |
| Annex F, G | Performance on regional test loops with crosstalk | Not run | Requires cable-loop and crosstalk-noise models (G.996.1). The bench checks margin and error-free SHOWTIME on its own loop models instead. |

## Bench choices left to the vendor

- Upstream uses tones 7–31.
- With FDM, downstream uses tones 33–255.
- With echo cancelling, downstream uses tones 7–255.
- The echo canceller has 24 taps and is fitted by least squares over 8 blocks within ECT.
- Equalizer and SNR measurement methods.
- Bit allocation within the margin and power constraints.
