# Open ADSL implementation handoff

## Where things stand

The simulated G.dmt bench runs G.hs and G.992.1 initialization to SHOWTIME,
then carries ATM, AAL5 and STM traffic both ways. ADSL2+ and VDSL2 benches
reach SHOWTIME without G.hs. Read these first:

- [README.md](README.md#current-status): what works today, run commands.
- [STARTUP.md](STARTUP.md): the G.dmt state machine, timing and data path.
- [specs/COVERAGE.md](specs/COVERAGE.md): clause-by-clause coverage and limits.
- [docs/FIRMWARE.md](docs/FIRMWARE.md): vendor firmware studies and benches.

```sh
python3 run_tests.py
python3 gdmt_init.py --help
python3 gdmt_init.py
```

Tests that need archived firmware, Unicorn, QEMU or a native build skip
without them. Each skip message names what is missing.

## Done: measured SNR drives bit loading

`python3 -m unittest -v test_gdmt_channel`. MEDLEY is interfered with on one
downstream bin, and only that tone's unbudgeted allocation changes. A full
initialization with the interferer keeps both endpoints' B&G tables in
agreement. A wire fixture decodes all four C-RATES1 options over impaired
PCM and rejects a bit flipped after CRC generation.

## Done: SHOWTIME bytes in simulation

`python3 -m unittest -v test_aal5 test_atm`. Binary packets cross
superframes in both directions with unequal delays and gains. STARTUP.md
lists the framing, trellis, latency and STM cases covered since.

## Open work

### 1. An independent peer

Nothing has yet been shown to sync with a commercial modem or DSLAM over
copper. Use [go-dsl](https://github.com/janh/go-dsl) on a supported stock
modem locked to G.dmt Annex A. Record the negotiated mode, rates and
per-tone bits and SNR where exposed. Use the profiles as a cross-check of
the allocator, not as proof that training messages match. The UNH scope
capture method checks startup timing and messages separately. The local,
Git-ignored `specs/pdfs/` folder holds the tool source and bench references.
Do not commit downloaded materials or private captures.

### 2. Vendor firmware against the bench

These benches run original firmware in emulators against the Python bench
or each other. None is a physical-hardware test.

- **Metanoia VDSL2** ([PLANET-METANOIA.md](docs/PLANET-METANOIA.md)): two
  Award DSP56300 endpoints reach SHOWTIME, carry Ethernet PTM and bit swap
  in both directions over the simulated line. The document names the
  inputs the runner still supplies.
- **Nokia M1122 / M11x2** ([tools/nokia/README.md](tools/nokia/README.md),
  [NOKIA-M-SERIES.md](docs/NOKIA-M-SERIES.md)): the 2230 slot 1 ARM image
  negotiates G.hs with the bench ATU-C and runs G.dmt training through its
  own bit loading and R-B&G reply. Original R01/R04 firmware now runs both
  the PowerPC router and ARM modem: ATM/AAL5, PPPoA and NAPT, with native
  DSL statistics. The routed WAN regressions verify two carrier outages
  and three fresh WAN addresses (347,944 payload bytes total); a distinct
  PPP-only termination renews its WAN address without retraining or
  rebooting. Real copper and independent peer testing are still open.
  More of the training schedule is moving from bench stand-ins to the
  firmware's own timers and interrupts.
- **D-Link DSL-502T (TI AR7)** ([DLINK-DSL-502T.md](docs/DLINK-DSL-502T.md)):
  the firmware runs from cold reset to link-up with error-free ATM cells
  ([tools/ar7/README.md](tools/ar7/README.md)), and adapts its rate to
  white noise, to copper pairs up to 5.5 km and to crosstalk. It repairs a
  lost symbol, rides out dropouts of up to 0.35 s, drops the link after that, and connects again when the
  driver asks, also after a failed start. The whole modem
  runs from its own image (`tools/ar7/modem.py`): Linux, the ADSL driver, PPPoE
  and the web interface, with traffic over the line and working line tests. Its analog
  equaliser, second receive path, second equaliser, echo, hybrid choice and echo canceller are modelled too. The
  bench's own central end trains its equaliser and cancels its echo, and
  spreads Reed-Solomon codewords over up to eight symbols on slow lines. The firmware
  picks the better receive path for each tone, and steers its clock to follow the
  central end's, up to 100 ppm away. Beyond 5.5 km it gets no answer, which can wait.

### 3. Roadmap

1. Extend the G.hs receiver to recover from damaged transactions.
2. Verify the data path and maintenance with an independent peer (above).
3. Model loop timing, non-flat loops and per-direction noise in dBm/Hz.

### Not closable in simulation

- **Annex F Category II upstream** (C#4, C#6, C#8) stays 1–3.1 dB short.
  COVERAGE.md explains why this is a coding limit, not a bench defect.
  Category II is optional; Category I and Annex G pass.
- **A.4 and Annex E** are modelled from reference circuits. Meeting them
  needs measurements of built hardware; see
  [Checking built hardware](STARTUP.md#checking-built-hardware).

Spec references: G.992.1 (1999) plus the corrigenda indexed in
[specs/README.md](specs/README.md).
