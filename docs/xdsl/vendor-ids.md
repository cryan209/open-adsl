[xDSL wiki](README.md) · [G.hs capabilities](ghs-capabilities.md) · [Line statistics](line-stats.md) · [Early ADSL in New Zealand](new-zealand-adsl.md)

# Vendor IDs: T1.413 numbers and G.hs provider codes

A DSL modem tells the far end who made it, in one of two forms:

| Startup | Field | Example for Alcatel |
| --- | --- | --- |
| ANSI T1.413 Issue 2 | **Vendor ID number**, sent in C-MSG1 or R-MSG1 | `0x0022` |
| ITU-T G.994.1 (G.hs) | T.35 country code plus a four-character **provider code** | `ALCB` |

A status page or log showing `VID 0022` is reporting the T1.413 form. One showing `ALCB` or `ANDV` is reporting the G.hs form. Equipment uses these IDs for more than display: both the Nokia M1122 modem and the Nokia D50's TI line card change their behaviour by the far end's vendor.

## Seen in firmware

| T1.413 ID | G.hs code | Vendor | Firmware that tests it |
| --- | --- | --- | --- |
| `0x04` | `TSTC` | Texas Instruments | D50 DMT8A4 (TI exchange card): generic presets only |
| `0x10` | | PairGain Technologies | D50 DMT8A4: `SHRTPAIR` transmit filter |
| `0x1c` | `ANDV` | Analog Devices | M1122 vendor classifier; D50 DMT8A4 ADI presets |
| `0x22` | `ALCB` | Alcatel Network Systems | M1122 Alcatel proprietary start-up; D50 DMT8A4 Alcatel presets |
| `0x39`, `0x46` | `GSPN` | Globespan | M1122 vendor classifier; D50 DMT8A4 `GSI AN13` preset (`0x39` only) |
| `0x4f` | | Alcatel Microelectronics | D50 DMT8A4, grouped with `0x22` |
| `0xaa` | | Probably Alcatel MTK-20141 (PCI chipset); not in the 1998 list | D50 DMT8A4: Alcatel group, but its own `A141 REV` adjustment |

Sources: [Nokia M1122 peer vendor workarounds](../NOKIA-CONFORMANCE.md#peer-vendor-workarounds) and [D50 far-end vendor codes](../../tools/nokia_d50/README.md#far-end-vendor-codes). The G.hs codes are those [go-dsl](https://github.com/janh/go-dsl) uses to label modems. The 1998 list gives `0x46` to Cisco Systems; see the note under the list.

## The 1998 list

ANSI T1.413-1998 assigns the numbers in its Annex D. The list below is the copy in the [udslctl driver source](https://sabi.co.uk/Proj/udsl/udslctl.c), which says it follows Annex D. It agrees with every ID the firmware above confirms independently (`0x1c`, `0x22`, `0x39`), but it was not checked against the standard's own text. IDs 0 and 1 are unassigned. It ends at 82, so later numbers such as `0xaa` are missing. The D50's TI firmware labels `0xaa` `A141`, which points to Alcatel's MTK-20141 PCI chipset; see [D50 far-end vendor codes](../../tools/nokia_d50/README.md#far-end-vendor-codes). The [T1.413a-2001 supplement](https://webstore.ansi.org/standards/atis/t1413a2001) describes deriving 16-bit IDs from T1.220 four-letter company codes instead.

| ID | Vendor | ID | Vendor | ID | Vendor |
| ---: | --- | ---: | --- | ---: | --- |
| 2 `0x02` | Westell | 29 `0x1d` | Nokia | 56 `0x38` | Ascom |
| 3 `0x03` | ECI Telecom | 30 `0x1e` | Ericsson Information Systems | 57 `0x39` | Globespan Semiconductor |
| 4 `0x04` | Texas Instruments | 31 `0x1f` | Tellabs Operations | 58 `0x3a` | STMicroelectronics |
| 5 `0x05` | Intel | 32 `0x20` | Orckit Communications | 59 `0x3b` | Coppercom |
| 6 `0x06` | Amati Communications | 33 `0x21` | AWA | 60 `0x3c` | Compaq Computer |
| 7 `0x07` | General Data Communications | 34 `0x22` | Alcatel Network Systems | 61 `0x3d` | Integrated Technology Express |
| 8 `0x08` | Level One Communications | 35 `0x23` | National Semiconductor | 62 `0x3e` | Bay Networks |
| 9 `0x09` | Crystal Semiconductor | 36 `0x24` | Italtel | 63 `0x3f` | Next Level Communications |
| 10 `0x0a` | Lucent Technologies | 37 `0x25` | SAT (Société Anonyme de Télécommunications) | 64 `0x40` | Multi-Tech Systems |
| 11 `0x0b` | Aware | 38 `0x26` | Fujitsu Network Transmission Systems | 65 `0x41` | AMD |
| 12 `0x0c` | Brooktree | 39 `0x27` | Mitel | 66 `0x42` | Sumitomo Electric |
| 13 `0x0d` | NEC | 40 `0x28` | Conklin | 67 `0x43` | Philips M&N Systems |
| 14 `0x0e` | Samsung | 41 `0x29` | Diamond Lane | 68 `0x44` | Efficient Networks |
| 15 `0x0f` | Northern Telecom | 42 `0x2a` | Cabletron Systems | 69 `0x45` | Interspeed |
| 16 `0x10` | PairGain Technologies | 43 `0x2b` | Davicom Semiconductor | 70 `0x46` | Cisco Systems |
| 17 `0x11` | Paradyne | 44 `0x2c` | Metalink | 71 `0x47` | Tollgrade Communications |
| 18 `0x12` | Adtran | 45 `0x2d` | Pulsecom | 72 `0x48` | Cayman Systems |
| 19 `0x13` | INC | 46 `0x2e` | US Robotics | 73 `0x49` | FlowPoint |
| 20 `0x14` | ADC Telecommunications | 47 `0x2f` | AG Communication Systems | 74 `0x4a` | I.C.COM |
| 21 `0x15` | Motorola | 48 `0x30` | Rockwell | 75 `0x4b` | Matsushita |
| 22 `0x16` | IBM | 49 `0x31` | Harris | 76 `0x4c` | Siemens Semiconductor |
| 23 `0x17` | Newbridge Networks | 50 `0x32` | Hayes Microcomputer Products | 77 `0x4d` | Digital Link |
| 24 `0x18` | DSC | 51 `0x33` | Co-optic | 78 `0x4e` | Digitel |
| 25 `0x19` | Teltrend | 52 `0x34` | NetSpeed | 79 `0x4f` | Alcatel Microelectronics |
| 26 `0x1a` | Exar | 53 `0x35` | 3Com | 80 `0x50` | Centillium |
| 27 `0x1b` | Siemens Telecom Networks | 54 `0x36` | Copper Mountain | 81 `0x51` | Applied Digital Access |
| 28 `0x1c` | Analog Devices | 55 `0x37` | Silicon Automation Systems | 82 `0x52` | Smart Link |

`0x46` (70) is Cisco Systems in this list. The M1122's pairing of `0x46` with Globespan may therefore reflect a Cisco modem with a Globespan chipset, or a reuse of the number; the firmware alone doesn't say which.

For New Zealand: Nokia (29), Conklin (40) and Diamond Lane (41) each held their own number. A management dump or modem log that shows a far-end `VID` of `0x28` would point at Conklin's own transceiver code rather than a chipset vendor's. No such log has been found.
