# FRITZ!Box 7390 BME board-profile map

Source: the decompressed Ikanos BME from the [AVM international 06.88
image](https://download.avm.de/fritzbox/fritzbox-7390/other/fritz.os/).
Component SHA-256:
`0a911d05d4a1aeb9ce8337d7dcf0db57dbdd935141932096e2caa0f77f038122`.

These IDs select internal board/band setup, not negotiated Annex A/B or
ISP line profiles. The descriptor supplies the port-count limit used by
system provisioning. This is not a count of physical RJ11 jacks. Each
of the 23 accepted IDs has a distinct callback tuple, even when several
share the same descriptor. Labels below come from the corresponding
code and logs, not from a vendor list of retail board names.

## Map

| ID | Descriptor | Port limit | Constructor guest address | Identifying evidence |
| --: | --: | --: | --- | --- |
| 1 | 3 | 4 | `0x400c0534` | `998_3B_8800`; CPE5 front-end code referenced |
| 2 | 4 | 2 | `0x400c0b80` | No distinguishing label verified |
| 3 | 16 | 2 | `0x400cb2f4` | ADSL2+; AVM shaping, IFE6 gain tables |
| 4 | 16 | 2 | `0x400cad24` | ADSL2; IFE5/IFE6 and Annex-specific filter branches |
| 15 | 3 | 4 | `0x400c71b0` | `997_3B_8800` constructor; runtime PSD log says `997_4B_8800` |
| 18 | 16 | 2 | `0x400ca438` | ADSL; AVM transformer/gain branches and IFE6 path |
| 23 | 14 | 2 | `0x400c15fc` | No distinguishing label verified |
| 25 | 5 | 2 | `0x400c1888` | No distinguishing label verified |
| 39 | 5 | 2 | `0x400c2548` | No distinguishing label verified |
| 40 | 9 | 2 | `0x400c271c` | No distinguishing label verified |
| 41 | 12 | 4 | `0x400c0f48` | AVM-specific behavior and CPE5 filter code referenced |
| 42 | 12 | 4 | `0x400c6bac` | CPE5 filter code referenced |
| 52 | 5 | 2 | `0x400c28f0` | No distinguishing label verified |
| 53 | 9 | 2 | `0x400c2ac4` | Unnamed; accepted far enough to set mask `0x11` in QEMU trial |
| 55 | 9 | 2 | `0x400c2c98` | No distinguishing label verified |
| 56 | 13 | 2 | `0x400c1d24` | No distinguishing label verified |
| 57 | 12 | 4 | `0x400c2224` | No distinguishing label verified |
| 60 | 13 | 2 | `0x400c1ecc` | `30A_USA` |
| 61 | 13 | 2 | `0x400c588c` | `30A_Ade` |
| 62 | 13 | 2 | `0x400c5a78` | `30A_998E30` |
| 63 | 13 | 2 | `0x400c5334` | `30A_997E30` |
| 64 | 12 | 4 | `0x400c5574` | AVM `BP64` transmit PSD-mask correction |
| 65 | 12 | 4 | `0x400c503c` | `997_6B_17A_4K_E` |

## Callback tuples

Words at record offsets +4, +8, +12, +16, and +20, in order. The
second word is the constructor. A dash is a null pointer.

| ID | +4 | +8 | +12 | +16 | +20 |
| --: | --- | --- | --- | --- | --- |
| 1 | `0x400f561c` | `0x400c0534` | `0x400c073c` | `0x400c0934` | `0x400c0920` |
| 2 | `0x400c0c28` | `0x400c0b80` | `0x400c0c64` | `0x400c0d00` | – |
| 3 | `0x400cbc3c` | `0x400cb2f4` | `0x400cb2f4` | – | – |
| 4 | `0x400cb29c` | `0x400cad24` | `0x400cad24` | – | – |
| 15 | `0x400f561c` | `0x400c71b0` | `0x400c7370` | `0x400c752c` | `0x400c7518` |
| 18 | `0x400cac8c` | `0x400ca438` | `0x400ca438` | – | – |
| 23 | `0x400c16c0` | `0x400c15fc` | `0x400c16fc` | `0x400c17b4` | – |
| 25 | `0x400c1928` | `0x400c1888` | `0x400c1964` | `0x400c19f4` | – |
| 39 | `0x400c2678` | `0x400c2548` | `0x400c25c8` | `0x400c263c` | – |
| 40 | `0x400c284c` | `0x400c271c` | `0x400c279c` | `0x400c2810` | – |
| 41 | `0x400f561c` | `0x400c0f48` | `0x400c1204` | `0x400c147c` | – |
| 42 | `0x400f561c` | `0x400c6bac` | `0x400c6d10` | `0x400c6e78` | – |
| 52 | `0x400c2a20` | `0x400c28f0` | `0x400c2970` | `0x400c29e4` | – |
| 53 | `0x400c2bf4` | `0x400c2ac4` | `0x400c2b44` | `0x400c2bb8` | – |
| 55 | `0x400c2dc8` | `0x400c2c98` | `0x400c2d18` | `0x400c2d8c` | – |
| 56 | `0x400f561c` | `0x400c1d24` | `0x400c1da4` | `0x400c1e28` | – |
| 57 | `0x400f561c` | `0x400c2224` | `0x400c232c` | `0x400c2444` | – |
| 60 | `0x400f561c` | `0x400c1ecc` | `0x400c1f60` | `0x400c2000` | – |
| 61 | `0x400f561c` | `0x400c588c` | `0x400c5920` | `0x400c59c0` | – |
| 62 | `0x400c5bfc` | `0x400c5a78` | `0x400c5b0c` | `0x400c5bac` | – |
| 63 | `0x400c54b8` | `0x400c5334` | `0x400c53c8` | `0x400c5468` | – |
| 64 | `0x400f561c` | `0x400c5574` | `0x400c5678` | `0x400c5788` | – |
| 65 | `0x400f561c` | `0x400c503c` | `0x400c5140` | `0x400c5244` | – |

## How to verify

- System-provision opcode `0x09` copies payload byte 61 into
  `0x4028f000` at guest PC `0x400e7796`. It is absolute byte 67
  including the six-byte command header.
- The validator around `0x400e7839` checks the ID, then checks the
  constructor pointer in the 24-byte table entry at
  `0x4015e1fc + 24 * ID`.
- The descriptor index is the first big-endian 16-bit field. The limit
  comes from byte 27 of the 28-byte descriptor at
  `0x4013b6e4 + 28 * descriptor`.
- Populated entries `19`, `28–36`, and `43–50` are rejected by this
  validation path; ID `20` is explicitly excluded too. Table presence
  alone does not establish support.
- **Stock 06.88 config maps to internal profile 1 (0x01).** This is a
  static trace through the shipped config and host code, not a live
  capture. Profiles 3, 4, and 18 are separate ADSL constructors, not
  the configured system-provision default.

## Stock host evidence

- The AVM startup script `etc/init.d/E40-dsl` selects an Annex A/B
  configuration for mixed, ADSL-only or VDSL2-only mode. All six
  shipped files specify `Band Plan Selection : [3]` and label that
  menu entry `998-138-8500 Long Reach`.
- In `/usr/bin/vdsld` (SHA-256
  `465daacdbf9c6fbe8a6dbf915d58ced3fb366e2ac0387f3f851f01d8144ec507`),
  `getBmeBandPlan` at `0x42a638` indexes the signed-byte table at
  `0x4567b4` by menu value minus one. Its first four entries are
  `13, 6, 1, 2`. `autoRestart` calls it at `0x416750`, then uses
  that result in the `sysprov` command built at `0x4167d2`.
- The command parser stores the band plan at byte 61 of the provision
  struct (`0x41c574`, SP+93 with the struct at SP+32); the wrapper
  copies the struct to context+36. `bmeSystemProvision` copies
  context+97 into complete packet byte 67 at `0x40db48–0x40db50`.
  The Xtensa side stores it in its profile word at `0x4028f000`.
- `IFE II Board Type [1]` means ETSI and is a separate port-provision
  field. It is not the evidence for system profile 1, and the system
  profile does not tell us which modulation the line negotiates.
- The first profile-1 emulation trial used a synthetic provision
  packet, not a capture. It stored ID 1 and set the port mask to
  `0x33` before stopping at unmodeled MMIO `0xe007874c`. It did not
  complete provisioning or establish a DSL link.


## Constructor band and mask differences

These are **default receive/transmit tone-index ranges in the modem
firmware**, not measured output or negotiated bit loading. The ends are
inclusive. This intentionally does not turn the indices into kHz:
the applicable tone grid depends on the mode. Some paths can replace
these defaults according to line mode, negotiated options, or AFE
configuration.

The 20 rows below come from an immediate ROM settings pointer passed
to `0x400bee34` by the constructor. That helper places the ROM block’s
first pointer on the path its log calls RX and the second on TX. The
range records have a count byte at +0 and big-endian start/end arrays
at +2 and +18; `0x400beef8` checks and edits a range using those exact
offsets. Profiles 3/4/18 instead have mode-dependent ADSL constructors;
there is no single comparable settings pointer at this call site.

| ID | ROM settings | RX tone ranges | TX tone ranges |
| --: | --- | --- | --- |
| 1 | `0x40161c70` | 35–864, 1209–1954 | 6–32, 874–1202 |
| 2 | `0x401620e0` | 19–430, 606–981 | 3–16, 438–600, 989–1388 |
| 15 | `0x40188dac` | 35–691, 1186–1631 | 6–32, 699–1178 |
| 23 | `0x40165768` | 19–430, 605–980, 1393–1932 | 3–16, 439–597, 989–1385 |
| 25 | `0x40165a80` | 19–430, 605–980, 1393–1932 | 3–16, 439–597, 989–1385, 1938–2045 |
| 39 | `0x401677e4` | 19–430, 606–817, 1394–1932 | 3–15, 620–1995 |
| 40 | `0x40167b44` | 19–430, 606–817, 1394–1932 | 3–15, 620–1995 |
| 41 | `0x40165450` | 35–864, 1209–1965 | 6–32, 874–1200, 1975–2778 |
| 42 | `0x40187090` | 35–691, 1186–1631 | 6–32, 699–1178, 1638–2779 |
| 52 | `0x40167ed0` | 19–430, 606–817, 1394–1932 | 3–15, 620–1995 |
| 53 | `0x4016825c` | 19–430, 606–817, 1394–1932 | 3–15, 620–1995 |
| 55 | `0x401685ec` | 19–430, 606–817, 1394–1932 | 3–15, 620–1995 |
| 56 | `0x40166184` | 19–430, 607–982, 1394–2095 | 3–16, 438–600, 990–1388, 2102–3478 |
| 57 | `0x40167488` | 35–864, 1209–1960, 2789–4092 | 6–32, 874–1200, 1975–2780 |
| 60 | `0x40166624` | 19–430, 607–982, 1394–2666 | 3–16, 438–600, 989–1388, 2669–3478 |
| 61 | `0x40174c04` | 19–430, 607–982, 1394–2883 | 3–16, 438–600, 989–1388, 2889–3474 |
| 62 | `0x401750b8` | 19–430, 607–982, 1626–2484, 2889–3478 | 3–16, 438–600, 989–1391, 1392–1620, 2490–2883 |
| 63 | `0x40173dfc` | 19–430, 607–982, 1394–2666 | 3–16, 438–600, 989–1388, 2669–3478 |
| 64 | `0x40174750` | 35–864, 1209–1965, 3252–4092 | 6–32, 874–1200, 1975–3243 |
| 65 | `0x40173978` | 35–691, 1186–1631, 2786–3243 | 6–32, 699–1178, 1638–2779, 3251–4092 |

### What actually changes

- **23 vs 25:** same default RX windows. ID 25 adds TX tones
  1938–2045. The RX masks differ; the default TX mask is the same.
- **39/40/52/53/55:** the default RX/TX ranges and initial mask records
  match byte-for-byte. They are different entries and callbacks, but not
  five different default spectra. In their linked setup routines, the
  first six 16-bit constants sent to the same helper also match.
  A board-level behavioral distinction has not yet been verified.
- **41 vs 42:** the default mask records match, but their windows do
  not. The third TX window starts at 1975 for 41 and 1638 for 42.
- **60 vs 63:** different 30A constructor labels, but the same default
  windows and initial masks. The 63 constructor registers distinct
  setup/rebuild callbacks; that is not proof their real behavior differs.
  **61** shifts the upper RX/TX split to 2883/2889; **62** repartitions
  that upper spectrum into additional windows.
- **3 vs 4 vs 18:** the descriptor is identical. ID 3's ADSL2+ setup
  selects AVM transmit shaping, IFE6 gain tables and optional conjugate
  compensation. ID 4's ADSL2 setup branches on front-end and Annex to
  choose external filters. ID 18's ADSL setup looks up transformer gain
  and short-loop behavior, with vendor-dependent precompensation, rather
  than borrowing either of the other two paths. A reference to a branch
  does not establish which branch an actual 7390 takes.

The mask comparisons above cover the initial records at +12/+16 of the
settings block, as read by the shared setup path. They do not compare
every alternative mask, run-time adjustment, power setting, or
hardware write.
