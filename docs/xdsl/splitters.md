[xDSL wiki](README.md) · [ADSL](adsl.md) · [Telephone coexistence](telephone-coexistence.md) · [Phoneline LAN](phoneline-lan.md)

# Splitters and microfilters: why every phone needs one

ADSL shares the pair with an ordinary telephone. A low-pass filter between them has **two jobs**, set out in [G.992.1 (06/1999)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en) §E.2.1. It keeps ADSL energy out of the phone, where it can cause [audible distortion](telephone-coexistence.md) or upset a fax or dial-up modem. It also shields ADSL from the phone: ringing, answering a ringing phone, dialling and lifting the handset all change the load on the line and throw transients onto it.

## One splitter or a filter at every socket?

**A splitter** sits where the line enters the building. Its line port faces the exchange. Its xDSL port goes to the modem, and its low-pass POTS port feeds all the house wiring. Figure E.18 runs the modem on its own cable. If DSL and phone pairs share a cable, §E.2.5.1 assumes at least 80 dB of pair-to-pair isolation, such as Category 5 cable. The exchange has a matching splitter, so G.992.1 Annex E specifies both a CO and a remote (R) version.

**Microfilters**, also called in-line or distributed filters, are plugged in at each telephone instead. Nobody has to rewire the house, but every phone, fax and alarm panel must have one, and the house wiring itself then carries DSL. G.992.1 Annex E doesn't specify these. The splitterless [G.992.2](early-dsl.md#glite-remembered-the-telephone) works through installation examples with and without in-line filters in Appendix II.

## What Annex E asks of a splitter

Annex E has a section for each region: E.1 for Europe, E.2 for North America, E.3 (ADSL over ISDN, left for further study) and E.4 for Japan. These are the main E.2 limits:

| Requirement | Limit | Clause |
| --- | --- | --- |
| Added loss at 1004 Hz | < 1.0 dB on short test loops, < 0.75 dB on long ones | E.2.3.1.2 |
| DC resistance, tip to ring | ≤ 25 Ω | E.2.2 |
| Capacitance at 20–30 Hz, one splitter, no modem | 20 to 115 nF | E.2.3.3.1 |
| Longitudinal balance | 58 dB to 1 kHz, falling to 53 dB at 3 kHz | E.2.3.2.1 |
| Attenuation of ADSL reaching the phone, at 10 dBm | > 65 dB from 32 to 300 kHz, > 55 dB to 1,104 kHz | E.2.4.1 |
| Loss the filter adds to the ADSL path | ≤ 0.25 dB from 30 to 1,104 kHz | E.2.4.2 |

The capacitance limit exists for the exchange's line testers, which measure the pair at ringing frequencies. Across the whole circuit, both splitters and both modems, the 20–30 Hz capacitance must stay under **300 nF**. A splitter may also carry an optional maintenance signature (§E.2.1.7) so those testers can recognise it: a zener clamp that stays off at normal line voltages and conducts only at the test set's voltages.

## Try the reference designs

[splitter.py](../../splitter.py) has reference LC ladders for both E.2 ends and for E.1. A random search found the component values, so they're models, not production designs. Every requirement is evaluated by linear circuit analysis:

```python
import splitter as s

for end, design in (("R", s.E2_REMOTE), ("CO", s.E2_CO)):
    checks = s.e2_checks(end, design)
    (name, value, low, high), margin = s.worst(checks)
    print(end, len(checks), "checks;", sum(s.margin(c) < 0 for c in checks), "failed;",
          "tightest:", name, round(margin, 3))
    print("  attenuation", [round(s.adsl_band_attenuation(end, design, f), 1)
                            for f in (32e3, 138e3, 1104e3)])
```

| End | Checks | Failed | Tightest margin | Capacitance | Attenuation at 32 / 138 / 1,104 kHz |
| --- | ---: | ---: | --- | ---: | --- |
| Remote | 503 | 0 | Voiceband distortion on loop T#13, 0.13 dB | 106 nF | 78.7 / 105.0 / 158.3 dB |
| CO | 503 | 0 | 1004 Hz loss on loop T#7, 0.02 dB | 83 nF | 79.7 / 77.8 / 109.7 dB |

The hard part isn't blocking ADSL; both designs clear the 55–65 dB targets easily. It's leaving the voice band alone on every test loop while staying under 25 Ω and 115 nF. The CO design meets everything with components within ±1 %, but only about 90 % of builds pass at ±2 % ([test_splitter.py](../../test_splitter.py)).

The E.1 design uses two elliptic sections that notch near 60 and 160 kHz. This blocks the ADSL band while still passing the 12 and 16 kHz [metering pulses](telephone-coexistence.md) some European exchanges used for call charging.

## What goes wrong without a filter

A phone without a filter is a load across the ADSL path. Its impedance at ADSL frequencies isn't specified anywhere, so the figures below are illustrations, not measurements of a real phone. They are the loss between a 100 Ω source and a 100 Ω receiver, the same setup as §E.2.4.2:

| Load across the line | 30 kHz | 138 kHz | 1,104 kHz |
| --- | ---: | ---: | ---: |
| One E.2 remote filter, phone off hook | 0.000 dB | 0.000 dB | 0.000 dB |
| Bare phone looking like 600 Ω | 0.7 dB | 0.7 dB | 0.7 dB |
| Bare phone with 10 nF across its terminals | 0.0 dB | 0.7 dB | 11.1 dB |
| Bare phone with 100 nF across its terminals | 2.8 dB | 13.0 dB | 30.8 dB |

A fixed loss is only part of the problem. When the handset lifts, the load changes in an instant, and the modem has to cope with a different channel from one symbol to the next. This is what the G.996.1 [ringing and off-hook tests](telephone-coexistence.md#the-reverse-test-can-the-telephone-break-dsl) exercise.

## Why a splitter design can't simply go at every socket

A filter designed as the single splitter isn't automatically a good microfilter. With five sockets, five filters hang on the line, but usually only one phone is off hook. The others are filters with nothing on their phone port. Here is the E.2 remote design at every idle socket, with one phone off hook, modelled as 600 Ω (its own filter is left out):

```python
import math
import splitter as s

def idle_filter(f):                 # E2_REMOTE with nothing on its phone port
    return s.input_impedance(s.E2_REMOTE.lpf(f), math.inf)

for f in (1004, 2820, 3400):
    for idle in (0, 1, 3, 5):
        z = 1 / (1 / 600 + idle / idle_filter(f))
        print(f, idle, round(20 * math.log10(abs(0.5 / (z / (600 + z)))), 2))
```

| Idle filters on the line | Added voice loss at 1,004 Hz | At 2,820 Hz | At 3,400 Hz | Idle filters' capacitance at 25 Hz |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 0.00 dB | 0.0 dB | 0.00 dB | — |
| 1 | 0.23 dB | 34.9 dB | 5.10 dB | 106 nF |
| 3 | 1.70 dB | 44.3 dB | 13.15 dB | 318 nF |
| 5 | 3.67 dB | 48.8 dB | 17.43 dB | 530 nF |

With nothing on its phone port, the filter's inductors and shunt capacitors form a series resonance at about **2.8 kHz**, inside the voice band. There an idle filter looks like 5.5 Ω, nearly a short across the line. A single idle filter takes 35 dB out of that part of a call. Three copies also exceed the 300 nF that line testers allow for the whole circuit. Annex E never tests this case, because it assumes the splitter's phone port always carries the house wiring. A microfilter has to stay high-impedance when its own phone is idle, so it needs a different design.

These figures use a 600 Ω source and load with no loop between them, and they hold the filter's components at their nominal values. They show the effect, not what a particular house will measure.

## Check a built filter

[measured.py](../../measured.py) runs the same checks on a real device. It takes a Touchstone `.s2p` sweep of the low-pass path from a network analyser, meter readings for DC resistance and capacitance, and balance readings. It never extrapolates beyond the measured frequencies:

```sh
python3 measured.py manifest.json
```

The docstring of `load` in that file describes the JSON manifest for E.1, E.2, E.2.1.7 signatures and E.4 lab readings. The tool exits with an error if any check fails.

## Bench limits

- The models are linear. They don't include inductor saturation under 100 mA loop current, ringing voltage or nonlinearity in the filter or the phone.
- The bench's G.dmt link simulations don't include a splitter. Annex E is checked separately, as circuits.
- The idle-filter and bare-phone tables are illustrations using the reference designs and simple loads. Real microfilter requirements are outside G.992.1.

## References

- [ITU-T G.992.1 (06/1999)](https://www.itu.int/rec/T-REC-G.992.1-199907-I/en): Annex E, especially §§E.2.1, E.2.2, E.2.3 and E.2.4, and §E.2.5.1 for home wiring. Appendix III covers the filter and home networks.
- [ITU-T G.992.2 (06/1999)](https://www.itu.int/rec/T-REC-G.992.2-199907-I/en): Appendix II installation examples with in-line filters.
- [splitter.py](../../splitter.py), [splitter_readings.py](../../splitter_readings.py), [measured.py](../../measured.py), [test_splitter.py](../../test_splitter.py) and [test_splitter_readings.py](../../test_splitter_readings.py).
