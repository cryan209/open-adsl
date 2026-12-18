[xDSL wiki](README.md) · [Early DSL and competing line codes](early-dsl.md)

# G.lite fast-retrain lab

[glite.py](../../glite.py) samples G.992.2 (06/1999) split-spectrum G.lite fast
retrain on a simulated 26 AWG loop. It covers the FR1 power exchange, MEDLEY-FR
SNR measurement, the FR2 profile choice and the return to SHOWTIME carrying AAL5.
It assumes known symbol boundaries, runs each direction separately and uses
preinstalled profiles. It is not the whole §12 state machine.

```sh
python3 glite.py
python3 glite.py 5500 6000
python3 glite.py 3000 --relative 6 --truncate
python3 -m unittest -v test_early_dsl.Lite
```

## Results with the defaults (noise −140 dBm/Hz, seed 1)

| Loop | Outcome | Cutback DS/US | Downstream | Upstream |
| ---: | --- | --- | --- | --- |
| 500 m | SHOWTIME | 2 / 0 dB | profile 0, 1536 kbit/s | profile 0, 512 kbit/s |
| 3000 m | SHOWTIME | 0 / 0 dB | profile 0, 1536 kbit/s | profile 0, 512 kbit/s |
| 4500 m | SHOWTIME | 0 / 0 dB | profile 1, 768 kbit/s | profile 0, 512 kbit/s |
| 5500 m | unknown | 0 / 0 dB | no stored profile fits | profile 0 |
| 6000 m | unknown | 0 / 0 dB | no stored profile fits | profile 1 |

AAL5 packets arrived intact in every SHOWTIME run. "Unknown" means one receiver
set the FR2 flag saying no stored profile fits, so the bench stops before
SHOWTIME.

## The steps

1. **RECOV.** Unprefixed recovery tones, 64 and 68 downstream and 20 upstream. The
   ATU-C estimates loop loss from R-RECOV, as §12.2.1 allows.
2. **FR1.** The ATU-C reports a politeness cutback taken from Table 25 with strict
   inequalities. Less estimated loss gives more cutback, from 0 up to 12 dB.
   The 500 m loop got 2 dB, and a non-positive estimate gets the full 12 dB. The ATU-R reports a relative downstream cutback and an absolute
   upstream cutback, and can set the truncate bit, which ends the trial.
3. **MEDLEY-FR.** Each direction measures SNR per tone. `--stride` chooses
   256- or 512-symbol MEDLEY periods (§11.9.6).
4. **FR2.** The receiver picks the first of 16 stored profiles that fits with
   6 dB margin, or sets the unknown bit.
5. **SHOWTIME.** Framing uses merged overhead and the interleaved path only
   (§7.3.1). It carries AAL5 over ATM until the packets reassemble.

FR messages are 16 bits sent LSB first, followed by a 16-bit CRC. One bit is sent
per symbol, as REVERB or SEGUE, and the pilot keeps its phase.

## Limits

- The phase of the recovery tones and the profile bank are bench choices.
- Timing, the full retrain state machine and the L3 path are not modelled.
