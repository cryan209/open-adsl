# One-modem G.hs capture

This receive-only check does not require a DSLAM or an ADSL transmit
interface. It looks for an Annex A request burst in a modem-started
G.hs exchange, not for data, an annex negotiation or SHOWTIME.

1. Connect the stock modem's DSL jack to an isolated bench pair, with no
   live telephone service or ATA attached. Measure differentially with a
   suitable isolated probe across the pair. Do not ground one wire with
   a conventional grounded scope clip.
2. Use at least 1 MS/s; allow for boot/retries. Once a burst is found,
   retain the original samples and rate. Export a roughly half-second
   mono signed 16-bit PCM WAV with some pretrigger. Scale to use ADC
   headroom without clipping.
3. Run `python3 ghs_capture.py capture.wav`. Exit 0 and `candidate: true`
   mean three A43 carriers showed repeated phase edges about 16 ms apart.
   Exit 1 means no candidate; an exchange-initiated modem may stay silent.
   Treat it as a hint, not a conformance judgment. No hardware trace
   has been validated yet.

The short phase windows are intended to reject steady near-carrier tones
that can fool the aligned inspector. The magnitude and phase thresholds
are bench defaults and have only been checked with synthetic samples.
See ITU-T G.994.1 (05/2003), §11.1.1 and Figure 14.
