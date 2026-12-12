# Open ADSL implementation handoff

## Where to start

The local checkout already implements the cyclic-prefix transition, C/R-RATES1,
MEDLEY, rate selection and bits-and-gains exchange. Do not reimplement those from
the published C-PILOT2 snapshot. Review the local diff and preserve work in progress.
The current `gdmt_init.py` carries SHOWTIME payload on simulated links.
See [the data path](STARTUP.md#showtime-data-path) for ATM and STM support.
Hardware sync and interoperability with an independent peer remain open.

```sh
python3 -m unittest -q
python3 gdmt_init.py --help
python3 gdmt_init.py
```

- [STARTUP.md](STARTUP.md#channel-analysis-and-exchange) maps the state machine
  and timing to Figures 10-5 and 10-6.
- `gdmt_training.py` and `dmt.py`: training waveforms, FFT, prefix.
- `gdmt_init.py`: `Link`, `Equalizer`, `MedleyMeter`, negotiated rates and
  per-direction tables. `initialize(until="training")` isolates the SEGUE1 exit.
- `gdmt_messages.py`, `bitloading.py`: message formats, CRCs and bit/gain
  allocation. `test_gdmt_init.py` exercises both training paths, timing and resets.

## Ticket 1: Prove measured SNR drives bits on the affected tone

**Verified in the local checkout.** Run `python3 -m unittest -v test_gdmt_channel`.
The sample-level MEDLEY test interferes with downstream bin 100 and checks
that only its unbudgeted allocation changes. A second test carries the
interferer through full initialization and verifies both endpoints agree on
both B&G tables. A separate wire fixture recovers all four C-RATES1 options
over impaired PCM, then rejects a single transmitted bit flip with C-CRC1.

Add a deterministic regression alongside the existing MEDLEY tests. Use one
active downstream data tone away from pilot bin 64 and band edges. Inject
symbol-varying interference confined to that FFT bin (plus its conjugate for
real PCM); use reproducible noise phase or amplitude so it cannot be mistaken
for a constant channel coefficient. Feed waveform samples into the same
`MedleyMeter` and allocator used by initialization. Do not inject an SNR value
directly or alter transmitted MEDLEY bits to simulate noise.

1. Compare clean and impaired runs. Give the clean run finite baseline noise
   and choose the interference level so the target crosses a bit threshold
   with the same margin in both runs.
2. Assert that measured SNR falls and unconstrained bit capacity drops on the
   impaired tone. Check adjacent tones within a stated SNR tolerance and
   verify that the pilot remains excluded. A fixed-rate allocation can
   redistribute bits, so check neighbour stability before the total-rate fit.
3. Assert that the resulting B&G table respects its negotiated total and that
   C and R still agree on both tables after a mild-impairment integration run.
   Keep noise in digital units for this test; calibration and realistic loop
   models are separate work.

Spec: G.992.1 §§10.6.6 and 10.7.8 (MEDLEY), §§10.8.13 and 10.9.14
(B&G), Annex A (tone and pilot rules). Also add a small C-RATES1 over-PCM
fixture as an independent check: hard-code expected bits from Table 10-5,
decode a known profile at a non-block-aligned delay with gain/noise, assert
all four options, then flip a bit **after** CRC generation and require
rejection. Do not generate the expected values with the decoder under test.
See §§10.6.1–10.6.5 and §7.12.

## Ticket 2: Carry the first real Showtime bytes

**Simulated transfer verified.** Run `python3 -m unittest -v test_aal5 test_atm`.
The bidirectional test compares binary packets across superframes with
unequal delays and gains. A separate test shifts the ATU-R cell stream by
five bits in framing mode 0. The original milestone below still needs the
independent peer comparison in step 3.

Use one explicitly pinned profile: Annex A, no trellis, single interleaved
latency, S=1, and an already negotiated B&G table. Capture both directions'
selected rate/framing parameters and table at the Showtime boundary. Make
the transmit and receive paths consume those parameters rather than inventing
a separate rate. Reuse the DMT transforms and prefix; keep per-endpoint
alignment and do not let the simulated receiver see transmitter state.

1. Build independent fixtures for framing, scrambling, RS, interleaving and
   the uncoded constellation. Verify expected wire bytes/points, not just
   paired encode/decode. Keep ATM transport out of the first DSP fixture:
   feed known bearer bytes at the framer boundary.
2. Compose the data path over the sample link. Test a known binary payload
   with all byte values both ways, across a superframe boundary (68 data
   symbols plus the sync symbol). Then repeat with unequal delays and gains.
   Compare actual decoded bytes; a SHOWTIME flag or sync pattern is not a pass.
3. Add ATM cell handling and an independent peer/stock-modem comparison
   after the byte path works. Keep loop timing drift, trellis, multiple
   latencies and physical AFE out of the initial milestone.

Spec: G.992.1 §§7.4–7.7 and 8.4–8.7 (framing, scrambler, FEC and tone
ordering), §§7.9–7.12 and 8.9–8.12 (uncoded mapping, gain, modulation and
prefix); §§7.2 and 8.2 for ATM transport. Use the 1999 base text plus the
corrigenda indexed in [specs/README.md](specs/README.md).

## Independent bench evidence

Use [go-dsl](https://github.com/janh/go-dsl) on a supported stock modem
locked to G.dmt Annex A, recording the actual mode, rates and per-tone
bits/SNR where exposed. Use the measured profiles as a cross-check of the
allocator, not as proof that training messages match. The UNH scope
capture method checks startup timing and messages separately. The local,
Git-ignored `specs/pdfs/` folder has the tool source and bench references;
do not commit downloaded materials or private captures.
