# Nokia D50 DMT4 ADI flash update format

This offline reference follows the big-endian PowerPC `Dmt4.o` host driver in [Nokia D50 R5.1.2](https://www.freecalypso.org/pub/net/DSLAMs/D50/d50-fw-r5.1.2.tar.bz2). It does not contact a device, flash hardware, or emulate the ADI DSP. R5.1 and R5.1.2 carry a byte-identical `co_flash_data` symbol even though their host objects differ. The symbol is CO (exchange-side) data; the examined branch declines RT upgrades. It is not an M10 firmware image.

## Container and host transfer

- Big-endian 16-bit sector count, then that many records: a big-endian 32-bit destination address followed by 256 data bytes. The host processes records in file order. The archive's addresses are sparse and not sorted.
- Four bytes follow the last record. The host copies them verbatim into the completion message; their inner meaning is not established. The remainder of the 200,000-byte symbol is zero padding that is not sent.
- In R5.1.2 the CO branch near `.text:22dc` selects the symbol; `2358`–`2438` sends a request, skips the address, streams the data and waits for a reply before advancing 256 bytes. `dmtXcvrSendStreamedDataWriteRequest` (`a0ec`) puts the destination in a `535c 4310` message and computes reflected standard CRC-32 over the 256-byte record data (routine `f6b8`).
- `dmtXcvrSendStreamedDataWriteMessage` (`a410`) emits 18 sixteen-byte messages with 14 data bytes after `535c`, then a nineteenth with four data bytes and ten zeros. `dmtXcvrSendCompleteDownloadRequest` (`a2c8`) emits `535c 4210` followed by eight zeros and the four trailer bytes. The driver subsequently requests a modem CRC and checks the reply; the reference does not model acknowledgements or retries.

## Verified result

```sh
python3 -m tools.nokia_d50.adi_flash path/to/co_flash_data.bin
python3 -m unittest tools.nokia_d50.test_adi_flash
```

For the known block: 711 unique sectors, 182,016 bytes of sector data, highest sector end `0x2e300` (exclusive), trailer `03 00 00 fc`, and 15,134 trailing zeros. The offline output is 14,221 mailbox messages for the successful write and completion path. Its concatenated SHA-256 is `7087a5b9948154f203cb01e06b3393334fd1937dcb2c7265f94faaed984243fd`. Removing just the message envelopes reconstructs all 711 sectors byte for byte. Recovering the DSP's reset/overlay map from the flash addresses is a separate step; these addresses are not assumed to be DSP program counters.

## DSP reset probe

`python3 -m tools.nokia_d50.boot_probe path/to/co_flash_data.bin --steps 512`

Using the [ADSP-2183 data sheet](https://www.analog.com/media/en/technical-documentation/data-sheets/ADSP-2183.pdf)'s BDMA pin-boot mode, the 32 reset words are read as packed 24-bit instructions. The executed setup writes to the documented BDMA registers, rather than using a hardcoded table of flash offsets. Both recovered blocks give the same transfer sequence:

| Flash bytes, end exclusive | Destination | Words |
| --- | --- | ---: |
| `000–060` | PM `0000–001f`, automatic reset load | 32 |
| `060–1f5` | PM `0020–00a6`, first-stage continuation | 135 |
| `1f5–295` | DM `0604–0653` | 80 |
| `325–c7c` | PM `3c00–3f1c` | 797 |
| `295–325` | PM `0000–002f`, context reset | 48 |

After the context reset, the replacement vector calls `PM:3e7d`. Three subroutines configure integer multiply and interrupt control (`ICNTL=0x17`), initialise address registers, and perform a data-memory store. The reset vector then calls `PM:3c1f`, which saves registers and writes `0x0101` to `DM:0005` before reading `DM:0001` at `PM:3c2e`. That low data RAM is outside the observed `DM:0604..0653` boot transfer. The probe reports the read as unknown rather than treating it as zero or as an external modem register. Looking at the immediately following instructions, the code loads test constants `0x1111`, `0x2222`, `0x3333`, and `0x4444` around reads of `DM:0001..0004`; what originally supplies those words is unverified.

The probe models BDMA completion at IDLE or context reset, not cycle timing, physical board straps, later hardware initialization, or DSL training. Missing flash bytes stop the probe; it does not zero-fill holes or unknown data RAM.

## Release survey, R5.1 to 11.1.1

```sh
python3 -m tools.nokia_d50.survey specs/pdfs/dsl-co/local/nokia-d50/d50-fw-*.tar.bz2
python3 -m unittest tools.nokia_d50.test_survey
```

The survey reads each archive in memory, pulls `co_flash_data` out of the DMT4 host object by its ELF symbol, and lists the other line-card objects, FPGA bitstreams (`.rbf`) and DSP images (`.stm`) by size and hash. It does not unpack, run or flash anything.

| Release | DMT4 host object | `co_flash_data` | New line-card payloads |
| --- | --- | --- | --- |
| R5.1 | `bin/dmt4.o`, 574,555 bytes | `df348790…` | DMT4, DMT4F, DMT4FI, DMT8G, CAP4, SDSL8, IDSL8 |
| R5.1.2 | `Dmt4.o`, 574,555 bytes | `df348790…` | CPE-side builds `Dmt4f_cpe`, `Dmt8gCPE`, `Sdsl8Cpe` |
| R9.1.3 | `Dmt4.o`, 579,034 bytes | `df348790…` | Globespan DMT8C and DMT8XA/XB/XC, SHDSL8 |
| 11.1.0 | `Dmt4.o`, 585,807 bytes | `df348790…` | DMT8A4 with three TI `.stm` images |
| 11.1.1 | `bin/Dmt4.o`, 585,807 bytes | `df348790…` | None; the CPE-side objects are no longer shipped |

**The ADI payload never changed.** Every release carries the same 200,000-byte `co_flash_data` (SHA-256 `df3487900daa2454e0ba7f9c8f2bd27cbda67360c77dbed19dc539f53d2cf2ed`), even though the PowerPC host object around it was rebuilt each time. The DMT4 FPGA image `dmt4.rbf` is also identical throughout. Later Nokia work on the ADI card was host-side only, so the R5.1.2 decode above covers the DSP data of all five releases.

**FPGA images are shared between card types.** `dmt4f.rbf` changed in 11.1.0 while `dmt4fi.rbf` kept the earlier bitstream. In R9.1.3, `dmt8c.rbf` and `dmt8xa/xb/xc.rbf` are one file, and `dmt8c_cpe.rbf` and `shdsl8.rbf` match `dmt8g.rbf`. In 11.1.0 the `dmt8x?2.rbf` images become byte-identical to the new `dmt8a4.rbf`. Identical bitstreams suggest shared board logic; they do not prove the boards are interchangeable.

### Line-card chipsets named by the host objects

- **DMT4:** ADI, from the `ADI 2183` messages and the flash format above.
- **DMT4F and DMT4FI:** Alcatel, from SACHEM-specific functions and C++ G.hs capability classes.
- **DMT8G, DMT8C, DMT8XA/XB/XC:** Globespan. Each prints a "Globespan Firmware Version" status block and uses `GTI_` configuration items, including Annex C pilot and TTR (TCM-ISDN timing) settings in DMT8C and DMT8XA/XB/XC.
- **DMT8A4:** Texas Instruments. Its status header reads `DMT8TI`, it reads a register "from AC5", and it loads three images from flash: `dmt8a4co.stm` (`14-POTS`, the modem), `dmt8a4oa.stm` (`10-OAM`) and `dmt8a4od.stm` (`12-DIAG`). The host also has an ISDN modem load ID, but no ISDN image ships. AC5 is the name in the string, not a verified part number.

### DMT8A4 `.stm` header

| Bytes | Content |
| --- | --- |
| 0–1 | `1f c0` |
| 2–3 | `01 03` for POTS and DIAG, `00 02` for OAM; meaning unverified |
| 4–11 | NUL-padded label, for example `14-POTS` |
| 12–15 | POTS and DIAG: little-endian count of load records (89 and 36). OAM: `0x294a4`, not a count |
| 16–19 | Little-endian payload length, equal to file size minus 32 |
| 20–27 | Zero in POTS and DIAG; `0x00100400`, `0x00100420` in OAM (possible load and entry addresses, unverified) |
| 28–31 | Probably a check value. It is not CRC-32, nor an 8-, 16- or 32-bit sum of the payload |

Each payload starts with the version string `3 50 0` and a build time on 26 December 2002. The OAM payload then opens with ARM instructions that set the processor mode (`mov r0, #0xdb; msr cpsr_c, r0`), so that image runs on an ARM core. The POTS and DIAG images are TI C6000 DSP load tables, described next. 11.1.0 and 11.1.1 ship byte-identical copies of all three images.

| Image | SHA-256 |
| --- | --- |
| `dmt8a4co.stm` | `aa77bd4b9f21b435707afc254194bfdd80a88f08a1ddf87ca575d741ad72fe3d` |
| `dmt8a4oa.stm` | `99fb5cab43ff0e83050128ab497f841537e7d55b0d7a23d8f1968882c96aa43d` |
| `dmt8a4od.stm` | `a6a16b44c7394087e5715dab6aa73416562673a7a123704cf38b104674c67651` |

## DMT8A4 modem and diagnostics: C6000 disassembly

```sh
python3 -m tools.nokia_d50.ti_stm dmt8a4co.stm                  # load map and c_int00
python3 -m tools.nokia_d50.ti_stm dmt8a4co.stm --disasm 9f80:2f0 # one range
python3 -m tools.nokia_d50.ti_stm dmt8a4od.stm --strings        # strings and the code that loads them
python3 -m tools.nokia_d50.ti_stm dmt8a4co.stm --listing        # every program-space record
python3 -m unittest tools.nokia_d50.test_ti_stm
```

Disassembly uses [Capstone](https://www.capstone-engine.org/) 5's TMS320C64x decoder, which covers the C62x instruction set; the parsing tests run without it. The tool adds parallel bars from each word's p-bit, resolves `MVK`/`MVKLH` constant pairs and names the strings and peripheral blocks they point at. Resolved constants come from a straight-line sweep, so they are annotations rather than proven run-time values.

### Load table

After the 32-byte header and the version and date strings, each image holds a table at file byte `0x40` of 12-byte little-endian records: destination address, size, and an offset counted from file byte `0x34`. The data follow in table order, each padded with zeros to four bytes; the parser rejects any other gap or trailing byte. Both images tile exactly.

| Destination | Modem (`14-POTS`) | Diagnostics (`12-DIAG`) |
| --- | --- | --- |
| `0x0`, interrupt service table | 512 bytes (16 fetch packets) | 288 bytes |
| Rest of program space | `0x200`–`0x1ce20`, about 115 KB in five records | `0x400`–`0xb6c4`, about 45 KB |
| Data space, `0x8000xxxx` | 78 records | 33 records |
| Peripheral registers | DMA (`0x01840000`, 0x74 bytes), McBSP0 and McBSP1 (0x20 bytes each from SPCR), interrupt selector (0xC bytes: MUXH, MUXL, EXTPOL), and 0x20 bytes at `0x01a40008` (unidentified) | None |

The register records have exactly the extents of the TMS320C620x/C670x peripheral blocks in TI's [peripherals reference (SPRU190)](https://www.ti.com/lit/ug/spru190d/spru190d.pdf). Separate program space at `0x0` and data space at `0x80000000` matches the C620x memory map 1, and the program extent exceeds 64 KB. Together these make a C620x-class core the best fit. That is an inference from addresses; AC5 is still not a verified part number.

### Start-up

Both reset vectors branch to TI's C compiler start-up routine, `c_int00`:

| | Modem | Diagnostics |
| --- | --- | --- |
| Reset vector | `MVK 0x1a60,B0; MVKLH 0,B0; B B0`, clearing IER in the delay slots | `B 0xb560` |
| Stack (B15) | `0x80010028` + `0x7fc`, rounded down to 8 | `0x80000060` + `0x3fc`, rounded down to 8 |
| Data page (B14) | `0x800004d8` | `0x80000920` |
| `_auto_init(-1, B14)` | `0x15c0` | `0xb040` |
| `main` | `0x191dc`, with `argc`, `argv` and `envp` read from a `.args` block at `0x80010000` | `0x25a0` |
| `exit` | `0x1a08` | `0xacc0`, called with 1 |

A cinit pointer of −1 is the compiler's RAM model: the loader, not the DSP, initializes variables. That matches the data-space records above. The linear sweep resolves 115 distinct call targets in the modem and 85 in diagnostics. That is a lower bound, because calls through tables or computed registers are not counted.

### Diagnostics

`main` at `0x25a0` is the self-test driver. Its strings (from `--strings`) give the sequence:

1. Print `AC5 ADSLdiag Start...` with version, date, test type, system configuration and modem count.
2. Run the DSP memory test, the digital interface tests, the data path test and the AFE tests.
3. Report:
   - memory, BIST and interrupt results;
   - for each of modems 0–7, Data, OAM, CRC and FEC results;
   - the eight AFE serial control channels and the eight AFE data/DSPA channels;
   - codec ID and revision, `LineRanger Status`, and the DSP clock in kHz;
   - on a memory failure, the address and the write and read patterns.

So one DSP image serves all eight ports of the DMT8 card, each with its own analogue front end. `LineRanger` is the name in the string; its hardware is not identified.

### Execute the diagnostics reset prefix

```sh
python3 -m tools.nokia_d50.diag_probe dmt8a4od.stm
python3 -m tools.nokia_d50.diag_probe dmt8a4od.stm --parameters 3f000008
python3 -m tools.nokia_d50.diag_probe dmt8a4od.stm --parameters 3f000008 --clock-period 16
D50_DIAG_STM=/path/to/dmt8a4od.stm python3 -m unittest tools.nokia_d50.test_diag_probe
```

The strict run starts the original reset vector, using only the 36 image load
records. It reaches `c_int00`, `_auto_init(-1)`, then diagnostics `main` and
publishes a result-area pointer `0x800077a4` at `0x8001fffc`. It stops at PC
`0x2ba8` (639 execute packets, 1,047 cycles) on the first read of the four bytes
at `0x8001fff8`; the DSP image does not initialize these bytes.

The companion ARM OAM initializes the word in its diagnostics loader. At
`0x10b964–0x10b970` it passes address `0x8001fff8` and the four-byte value to
`0x10ed6c`, which writes the HPI address and data at ARM addresses
`0x00800004` and `0x00800000`. The bytes, in address order, are a test mask
`0x3f`, the low nibbles of cfg bytes `0x6f` (high nibble) and `0x70` (low),
board flags (bit 4 from the first read and bit 5 shifted left once from the
second read of `0x0040007c`), and the modem count (bits 6:4 of the
port-configuration byte; zero maps to eight). The ARM also writes
`0xffffffff` at `0x8001fffc`; the DSP overwrites it before reading these
parameters, and the probe does not need to seed it. Actual board values
have not been measured.

The explicit eight-modem fixture `3f 00 00 08` is copied by the native DSP
to `0x800074dc`. It reaches PC `0xaf78` in 942 packets (1,421 cycles) and stops
at the first hardware read: McBSP0 PCR0, `0x018c0024`. The next instruction
pair sets `0x2000` (XIOEN) without setting CLKXM, and the routine counts
rising edges of CLKXP (bit 1), which reads the CLKX pin in this mode.
See the [TI McBSP reference](https://www.ti.com/lit/ug/spru580g/spru580g.pdf#page=62).
With an explicitly simulated CLKX square wave, the original code completes
its clock count and restores PCR0. The clock field at `0x800077a8` reports
129,539 with a 16-cycle input, 259,040 with a 32-cycle input. These values
test the guest's response to a synthetic pin, not the actual D50 clock.
Both runs stop on the guest's first Timer0 control write,
`0x01940000 = 0x000003c1` at PC `0x988c`. No timer/interrupt, AFE, or line
test has passed. No extra CPU instructions or AR7 board behavior were
added to the shared core.

### Modem: transmit-filter presets chosen by far-end vendor

The modem has few strings. Most are 8-character display fields sent to the host, such as `LUP`, `TXF`, `ATN`, `MAR` and the failure codes `BAD_CRC`, `BAD_BIT`, `BADREVRB`, `BADSEGUE`, `TIMEOUT`, `LOS`, `RACKFAIL`, `BAD_CARS` and `BAD_TREL`. The most informative data is a 16-entry table at `0x80009a7c`. Each 60-byte entry has the following fields:

| Offset | Field |
| --- | --- |
| 0 | Far-end class bit |
| 4 | Line class |
| 6, 8 | Low and high limits, unsigned |
| 12 | Nine-character name |
| 24 | 18 signed 16-bit coefficients |

| Far-end bit | Entries and limits |
| --- | --- |
| `0x01` (any far end) | `SNGLTONE`, `PARATEST`, `HALFRATE` (line class 2), `SHRT ALL` 6700–11500, `MED0 ALL` 11500–12500, `MED1 ALL` 12500–15500, `LONG ALL` 15500–30000, `VSHRTALL` 0–30000 |
| `0x04` | `MID ALCA` 6700–8000 (line class 8), `MID2ALCA` 12500–14500, `LONGALCA` 14500–30000 |
| `0x08` | `GSI AN13` 12600–14000 |
| `0x10` | `SHRT ADI` 0–7500, `MED  ADI` 7500–12000, `LONG ADI` 12000–30000 |
| `0x20` | `SHRTPAIR` 6700–12500 |

The coefficient sets mostly contain two symmetric triples `(b, c, b)`, the shape of second-order filter numerators. `LONG ALL` reuses `PARATEST`'s coefficients exactly.

The selection routine runs from `0x9f80` to `0xa260`:

1. It interpolates a value from two halfword tables at `0x80009f18` and `0x80009f58`, clamps it to 0–30000, stores it and reports it as `LUP`.
2. It reads a halfword from the line's state and maps it to a far-end class mask. The codes match the T1.413 vendor IDs that the [M1122 firmware study](../../docs/NOKIA-CONFORMANCE.md#peer-vendor-workarounds) pairs with G.994.1 provider codes:

| Far-end code | Vendor (from the M1122 study) | Mask | Presets eligible besides `ALL` |
| --- | --- | --- | --- |
| `0x1c` | Analog Devices | `0x11` | ADI |
| `0x22` | Alcatel | `0x05` | ALCA; also sets line-class bit 8 |
| `0x39` | Globespan | `0x09` | GSI |
| `0x10` | Not identified here | `0x21` | SHRTPAIR |
| `0x4f` | Not identified here | `0x05` | ALCA; also sets line-class bit 8 |
| `0xaa` | Not identified here | `0x05` | ALCA except `MID ALCA`; sets line-class bit 4, which no entry uses |
| `0x04` | Not identified here | `0x03` | None by far-end bit |
| Anything else | | `0x01` | None |

3. Starting at entry 2, so never choosing `SNGLTONE` or `PARATEST`, it takes the first entry whose far-end bit is in the mask, whose line class matches, and whose limits contain `LUP`. It stores the index and reports it as `TXF`.

Vendor-specific presets come before the generic `ALL` rows, so a recognised ADI, Alcatel or Globespan modem gets its own filter where one covers its `LUP`. This is the exchange-side counterpart of the per-vendor workarounds in the Alcatel-based M1122. In New Zealand it would distinguish the ADI M10 from the Alcatel M11 and M1122 generations, if a DMT8A4 ever served them, which is not established. `LUP`'s units are not established. The 0–30000 range and limits such as 7500, 12000 and 15500 resemble loop lengths in feet, but nothing in the image confirms that.

### Provenance limits

The archive's install scripts load from an FTP path `/Speedlink/` and call the card a "Hitchhiker card", which is evidence of the product line's internal naming only. No archive here is tied to Telecom New Zealand's V3 or V5 cards; see [Early ADSL in New Zealand](../../docs/xdsl/new-zealand-adsl.md#nokia-d50-exchange-firmware).
