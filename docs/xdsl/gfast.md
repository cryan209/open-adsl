# G.fast versus VDSL2

Both use **discrete multitone (DMT)**: split the copper channel into many narrow tones, put QAM symbols on them and load fewer bits onto noisy tones. The main difference is what the two directions share. **VDSL2 splits the spectrum; G.fast splits the time.** G.fast isn't an extension of profile 35b.

| | VDSL2 (G.993.2) | G.fast (G.9700/G.9701) |
| --- | --- | --- |
| Duplexing | Frequency division (FDD): the upstream and downstream bands are separate and can operate simultaneously. | Time division (TDD): upstream and downstream use the same band in alternating windows. |
| Example upper band edges | About 17.7 MHz (17a), 30 MHz (30a) and 35.3 MHz (35b). | About 106 MHz (106a/106b) and 212 MHz (212a). |
| Tone spacing | 4.3125 kHz for 17a/35b; 8.625 kHz for 30a. | 51.75 kHz for the example profiles above. |
| Useful symbol time, before the cyclic prefix | ~232 µs for 17a/35b; ~116 µs for 30a. | ~19.3 µs. |
| Typical use | Fibre to a street cabinet, then copper to the premises. | Fibre closer to the premises, then a short copper run, often from a distribution point or in a building. |

## What changes on the wire?

```text
VDSL2:  frequency ->  [ US ][ DS ][ US ][ DS ] ... all active at once
G.fast: time      ->  [   downstream   ][gap][ upstream ][gap] ...
```

These are sketches, not a specific band plan or frame. For G.fast, allocating more of the frame to upload leaves less time for download. The turnaround gaps and framing also use time, so the slot ratio isn't an exact prediction of payload throughput. Higher frequencies give a short, clean pair more capacity, but suffer more attenuation on longer runs; the nominal band edge isn't a promise that every tone is usable.

Both standards have vectoring to deal with crosstalk. With G.fast, coordinating the TDD timing across nearby lines also matters: otherwise a strong transmitter at one end can interfere with an adjacent line receiving at that same end.

## Same handshake family, different mode

[G.hs](ghs-capabilities.md) can advertise either mode, but they have separate selectors in octet 5 of `SPar(1)`: `0x20` for VDSL2 and `0x40` for G.fast. The common handshake doesn't make their training or data framing interchangeable. This page is a comparison only; Open ADSL does not implement G.fast.

## References

- [ITU-T G.993.2: VDSL2 PHY](https://www.itu.int/rec/T-REC-G.993.2/en); see also [VDSL2 profiles and band plans](vdsl.md).
- [ITU-T G.9700: G.fast power spectral density specification](https://www.itu.int/rec/T-REC-G.9700/en) and [G.9701: G.fast PHY](https://www.itu.int/rec/T-REC-G.9701/en).
- [G.9701 profile parameters](https://www.itu.int/rec/dologin_pub.asp?id=T-REC-G.9701-201911-I%21Cor1%21PDF-E&lang=e&type=items#page=36); the symbol times above are the inverse of the tone spacing.
