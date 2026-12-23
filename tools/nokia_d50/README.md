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
- **CAP4:** Diamond Lane RADSL card with an AT&T "Starlet" CAP transceiver; see [CAP4 RADSL line card](#cap4-radsl-line-card).
- **DMT8A4:** Texas Instruments. Its status header reads `DMT8TI`, it reads a register "from AC5", and it loads three images from flash: `dmt8a4co.stm` (`14-POTS`, the modem), `dmt8a4oa.stm` (`10-OAM`) and `dmt8a4od.stm` (`12-DIAG`). The host also has an ISDN modem load ID, but no ISDN image ships. The same host object names the part: `TNETD5800 Load Process Failed` and `TNETD5800 Management Interface Test Done with ERROR`. AC5 is the name the diagnostics use for it.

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

## CAP4 RADSL line card

```sh
python3 -m tools.nokia_d50.cap4 specs/pdfs/dsl-co/local/nokia-d50/d50-fw-r5.1*.tar.bz2
python3 -m unittest tools.nokia_d50.test_cap4
```

R5.1 ships `bin/cap4.o` and R5.1.2 ships `Cap4.o`. These are unstripped big-endian PowerPC relocatables, 716,066 bytes each, with different hashes. R5.1.2 also includes the load scripts and a 332-byte `attrCAP4.bin` card attribute record. The record carries a Diamond Lane Communications copyright (1997–1999), part number `90-0005-800 R3.0` and card type `CAP4`. The developer script calls the board a "Hitchhiker" card running vxWorks (`vxCLC800`), so this is a Diamond Lane design that Nokia carried into the D50. The host strings call the transceiver a **Starlet**: `ATT_STARLET_VERSION`, `InitSTARLETs` and AT&T-prefixed commands. A second part is set up by `InitSLADE`. Neither chip is identified further here.

The RADSL logic is legible from its messages. It tries four symbol rates, with these codes:

| kbaud | Code |
| ---: | --- |
| 136 | `0x06`; `ATT_NONE_RS` (`0x20`) is "136Kbaud Only" |
| 340 | `0x00` |
| 680 | `0x01` |
| 952 | `0x03` |

Each rate has its own training and frame-up timeout counters. The fallback messages include "Try Next Baud Rate" and "GoBackToPreviousBaudRateSinceItWasBetter". One more skips 136 kbaud when the CPE cannot do it downstream. If the upstream constellation settles too high, the card switches to fixed-rate operation.

### Six download sets

`InitPointers(port, n)` (`0x3241c`) uses a six-way jump table to store the twenty blocks of set `_a` to `_f` at port offsets 48–124. The tool groups them in that order:

| Set | Bytes | IPU | AVM | BE | TR | COEF | Load rows |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| a | 75,212 | 27,664 | 6,210 | 8,454 | 346 | 4,522 | 268 |
| b | 36,340 | 13,662 | 3,354 | 6,342 | 114 | 3,374 | 85 |
| c | 38,766 | 13,680 | 3,078 | 6,366 | 114 | 5,726 | 96 |
| d, e | 168 | 2 | 6 | 6 | 2 | 4 | placeholders |
| f | 40,027 | 14,620 | 3,036 | 3,522 | 154 | 5,310 | 93 |

All six sets are byte-identical in R5.1 and R5.1.2, even though the host code around them changed.

### Commands and memory loads

`StartXcvrCmd` (`0x34228`) steps through `CmdTable` one 12-byte row at a time. A row holds an opcode byte, three bytes that `StartXcvrCmd` does not read, a 32-bit index and a 32-bit argument. The host stops after row 1279. A jump table at `0x342b4` sends opcodes 0–18 to these handlers:

| Opcode | Handler | Opcode | Handler |
| ---: | --- | ---: | --- |
| 0 | none: a plain jump, below | 10 | `ParseFILL` |
| 1, 2, 18 | end of script, below | 11 | `ParseHOSTL` |
| 3 | `ParseREGR` | 12 | `ParseIMML` |
| 4 | `ParseREGL` | 13 | `ParseIMMR` |
| 5 | `ParseMEMR` | 14 | `ParseREGInd` |
| 6 | `ParseMEMLoad` | 15 | `ParseINDL` |
| 7, 8 | none: result 7 | 16 | `ParseIF` |
| 9 | `ParseDELAY` | 17 | `ParseCONTEX` |

`ParseMEMLoad` (`0x3455c`) uses the index to select a 12-byte `MEML_tbl` row: chip, memory ID, flag, page, then the byte offsets of the first and last word to send. It writes the page to Starlet register 4 and the memory ID to register 5. `SendCodeROM` (`0x34c18`) then calls `WriteStarBlock` with `last − first + word size` bytes. A chip byte of 5, 6 or 7 means the port's own select, stored at +140, +142 or +144. A jump table at `0x34670` gives the source block for each memory ID, and `GetWordSize` (`0x34900`) gives its word size:

| Memory IDs | Source | Bytes per word |
| --- | --- | ---: |
| 6–15 | `IPU_code` | 2 |
| 124 | `AVM_code` | 6 |
| 125 | `BE_code` | 6 |
| 31 | `TR_code` | 2 |
| 5, 24–27, 80–85, 87 | `COEF_code` | 2 |
| 16–21, 23 | `COEF_code` | 3 |
| 30 | `SendSpecialROM`, from `COEF_code` | 3 |

Two checks confirm this decoding:
- In sets a, b, c and f, every load row lies inside its source block, and the furthest rows end exactly at each block's last byte.
- Opcode 6 appears in `CmdTable` exactly as many times as `MEML_tbl` has rows: 268, 85, 96 and 93.

The IPU and TR code is therefore made of 16-bit words, and the AVM and BE code of 48-bit words. Which processor runs them has not been identified.

After every command, `StartXcvrCmd` reads the row's argument to find the next row (`0x343d0`):
- `0xffff` steps to the next row.
- A value up to `0xefff` is a jump. Opcode 0 does nothing else, so scripts use it for plain jumps.
- From `0xf000` to `0xffef` the row would be read from a 16-bit port variable, but no row in any set uses that.
- From `0xfff3` to `0xfffe` the table at `0x34460` selects a Starlet, through port bytes +140 to +144 or a constant, and hands over to the chip. The host either polls the IPU, or returns `ATT_ACTIVE` (2) and waits for the chip's interrupt. Either way `GetNextState` then reads the chip's state word, which is normally the next row number.

Opcodes 1, 2 and 18 end the script and return 0, 1 and 8 from `ExecuteXCVR`. The host's result list calls these `ATT_COMPLETE_PASS`, `ATT_COMPLETE_FAIL` and `ATT_ILLEGAL_PARAM`. During startup, `SctStarInterruptJustOccuredMsgHandler` handles them as follows:
- 0: training complete.
- 8: a failed startup. The host logs a minor error and sends an abort.
- 1: a major error, followed by an abort.

Opcodes 7 and 8 and any row past 1279 return 7, and a `CONTEX` index above 13 returns 9. The startup handler also treats both as major errors.

An earlier version of this table gave opcodes 1, 2 and 18 to `ParseREGR`; only opcode 3 goes there.

### Script variables and `IF` tests

`IMMR` and `IF` rows work on 16-bit little-endian variables at port+140 plus an offset:
- An `IMMR_tbl` row is 8 bytes: the offset and a value.
- An `IF_tbl` row is 12 bytes: a variable offset, an operand, and a flag byte. Bit 7 of the flag byte makes the operand a second variable. The low bits pick `==`, `!=`, `<`, `>`, `>=` or `<=` from `ParseIF`'s table at `0x35844`.

When the test holds, the row's argument is the jump; otherwise `ParseIF` sets the argument to `0xffff`. The host fills the variables that the startup path tests:

| Variable | Set by | Meaning |
| ---: | --- | --- |
| 0, 2, 4 | `IMMR` rows | the chip selects at +140, +142 and +144 |
| 6 | `IMMR` rows | last failure, what `StatusXCVR` returns for `ATT_LAST_FAILED_STATUS` (1) |
| 22 | `InitSTARInterrupt` | 1 when the Starlet interrupt is enabled |
| 32, 34 | `ParamConstellation` | down and up constellation |
| 114 | `ParamBitFields` | `FIX_BIT`, bit-field `0x80` |
| 116 | `ParamBitFields`, CO only | `PWR_DN`, bit-field `0x02` |
| 118 | `ParamBitFields` | standby detection, bit-field `0x40` |
| 120 | `ParamBitFields` | crystal clock, bit-field `0x04` |
| 122 | `ParamBitFields` | Burr-Brown line driver, bit-field `0x01`: 62 on a CO, 16 on a CPE |
| 130 | `IMMR` rows | CPE retry flag |

The bit meanings come from the host's own `BitFieldSettingsToUse` legend. From each startup entry to its first wait:
- the CO script tests `PWR_DN`, the interrupt, the clock and `FIX_BIT`;
- the CPE script tests the interrupt, the clock and the line driver.

Each test chooses which register, host or immediate loads to send. None of them looks at the symbol rate. The up-constellation test (variable 34 == 0) comes after the branch, at a:287 and a:294.

`PrintLastFailedStatus` names the last-failure values:

| Value | Name |
| ---: | --- |
| 0 | No Failure |
| 240 | `ATT_RESERVED_ILLEGAL` |
| 251 | `ATT_CP_BAUD_ILLEGAL` |
| 252 | `ATT_CP_CONST_ILLEGAL` |
| 253 | `ATT_MODE_ILLEGAL` |
| 254 | `ATT_ACTUAL_DWN_CONST_ILLEGAL` |
| 255 | `ATT_ACTUAL_UP_CONST_ILLEGAL` |

Values 241–250 print "Undocumented Value"; other values print "Startup failed during" followed by a phase.

### Symbol rate selects the set

`InitXCVR` (`0x320b4`) stores two static 8-byte-per-entry tables, each entry a start row and a set number. `CmdPnt_tbl`, at port+40, has 47 command entries. `YAT_tbl`, at port+44, has 14 state entries.

`ParamXCVR` (`0x32ab8`) turns an AT&T request into a `CmdPnt_tbl` number. The jump table at `0x32b7c` is indexed by the request code from the host's own list: 0 startup, 2 abort, 3 disconnect, 5 spectrum, 6 and 7 loopbacks, 8 download, 19 and 20 BERT. Two arguments matter here:
- the first byte of the parameter record, `WhichEndWeAre` in the debug listing: 0 for CO (exchange side), 1 for CPE (see [The port's role](#the-ports-role));
- byte 4, which the debug listing calls `4 - BaudRateToUse`.

A spectrum request from a CO port goes through the table at `0x32d88`. That ties each symbol rate to a set:

| Symbol rate | Code | `CmdPnt` | Starts at |
| ---: | --- | ---: | --- |
| 340 kbaud | `0x00` | 2 | set a, row 0 |
| 680 kbaud | `0x01` | 11 | set b, row 144 |
| 952 kbaud | `0x03` | 12 | set c, row 158 |
| 136 kbaud | `0x06` | 13 | set f, row 271 |

On a CPE port, every rate goes to `CmdPnt` 3 or 17, both in set a. Sets b, c and f are therefore the 680, 952 and 136 kbaud microcode. Set a holds the 340 kbaud code together with the shared control script, which fits its larger size. The other `CmdPnt` entries all start in set a. Startup is request 0: a CO port starts at `CmdPnt` 0 (a:188) and a CPE port at `CmdPnt` 1 (a:562).

### Startup hands over between sets on the chip's report

`GetNextState` (`0x359d8`) writes 121 to register 4 and 133 to register 5, then reads a state word back from the Starlet. If the current row's argument is `0xfff4` or `0xfff3`, the host uses that word to index `YAT_tbl`. It loads the entry's set with `InitPointers` and continues at the entry's row. Set a has exactly two such rows, a:269 and a:638. Both are `IMML` commands immediately after a `MEMLoad`. Between each startup entry and its branch row there are only short forward jumps:

| Startup entry | Branch row | Continue in set a | 952 kbaud (c) | 680 kbaud (b) | 136 kbaud (f) |
| --- | --- | --- | --- | --- | --- |
| a:188 | a:269 | `YAT` 0 → a:270 | `YAT` 7 → c:0 | `YAT` 9 → b:0 | `YAT` 12 → f:0 |
| a:562 | a:638 | `YAT` 1 → a:639 | `YAT` 8 → c:206 | `YAT` 10 → b:192 | `YAT` 13 → f:319 |

`ParseCONTEX` makes the same lookup with the command's index. Sets b, c and f always use it to go back to set a:

| From | `CONTEX` rows | Back to |
| --- | --- | --- |
| b | 137, 351, 380 | a:189, a:564, a:1126 |
| c | 151, 365, 393 | a:189, a:564, a:1126 |
| f | 263, 609 | a:189, a:564 |

So the transceiver's own state report at a:269 or a:638 decides whether startup carries on in set a, the 340 kbaud code, or switches to the 680, 952 or 136 kbaud set.

Every `CONTEX` block in b, c and f begins on the row after a script exit, and no row jumps into it. The script reaches one only when the chip's state word names its first row.

a:189 and a:564 are the rows just after each startup entry. The rows they skip, a:188 and a:562, are `IMMR` rows that clear the last-failure variable. From a:189 or a:564, the script reloads all of set a's microcode before its first wait. So a return through `YAT` 2 or 3 starts that role's startup over at 340 kbaud and keeps the recorded failure. An earlier version of these notes guessed that it reran startup with the other rate's code in place; it does not.

### What each state entry does

`cap4.py` follows each `YAT_tbl` entry until the script waits for the chip, ends, jumps backwards or leaves through `CONTEX`. It takes `IF` rows both ways:

| Entry | Row | Reached from | Leads to |
| ---: | --- | --- | --- |
| 0, 1 | a:270, a:639 | CO, CPE branch | the next row, one load, then a wait: carry on at 340 kbaud |
| 2, 3 | a:189, a:564 | `CONTEX` in b, c, f | that role's startup again: 29 loads of set a, last failure kept |
| 4, 5 | a:493, a:894 | CO, CPE branch | state word set to `ATT_IDLE_OP` and a `MEMR`, then back to a:196 or a:569 |
| 6 | a:498 | CO branch | last failure 251 (`ATT_CP_BAUD_ILLEGAL`), then result 8 |
| 7, 8 | c:0, c:206 | CO, CPE branch | 952 kbaud code, then a wait |
| 9, 10 | b:0, b:192 | CO, CPE branch | 680 kbaud code, then a wait |
| 11 | a:1126 | `CONTEX` at b:380, c:393 | set a's AVM, BE, IPU and coefficient blocks again (25 loads), then result 0 |
| 12, 13 | f:0, f:319 | CO, CPE branch | 136 kbaud code, then a wait |

The CO/CPE split for entries 4–6 follows from where they lead.

**Entries 4 and 5.** a:196 and a:569 are each role's interrupt test (`IF` 7), just after the clock choice. So these entries restart the role's startup with set a's code, skipping the chip-select reset and the clock choice.

**Entry 6.** a:498 belongs to a block of four CO failure rows, a:496–502. Each stores a last failure and then ends at a:507:

| Row | Value | Name |
| --- | ---: | --- |
| a:496 | 250 | undocumented |
| a:498 | 251 | `ATT_CP_BAUD_ILLEGAL` |
| a:500 | 252 | `ATT_CP_CONST_ILLEGAL` |
| a:502 | 240 | `ATT_RESERVED_ILLEGAL` |

The chip can name those rows directly; `YAT` 6 is the one the branch table offers. The CPE's counterparts are a:912 (252) and a:914 (240), which end at a:919. Before that, a:905 tests the CPE retry flag: the first time it sets the flag and goes back to a:578, and the second time it clears the flag and goes back to a:575. Sets b, c and f each follow their `CONTEX` blocks with a failure block that stores 252 and ends with result 8.

**Entry 11.** a:1126 is the tail of the script that `CmdPnt` 46, 34 and 40 start (a:1044, a:1072, a:1076). It reloads the same 340 kbaud blocks as the CO startup (a:225–260) and ends with a pass. The rate sets reach it from b:358 and c:372, which send registers, wait for the chip once, load their own coefficient blocks and then use `CONTEX` 11. Set f has no such block. The requests that start that script are covered in [The unnamed requests](#the-unnamed-requests).

### The operational-state word

The scripts set the chip's operational state by writing word `0x6a` of Starlet memory 5. That word holds what `PrintOperationalStateStatus` names. In `IMML_tbl` rows the word follows the address, low byte first. Bit 8 marks a running BERT:

| Value | Name | Value | Name |
| ---: | --- | ---: | --- |
| 0 | `ATT_IDLE_OP` | 25 | `ATT_STBY_CONFIG_OP` |
| 1 | `ATT_DATA_OP` | 32 | `ATT_RMT_GO_STBY_OP` |
| 2 | `ATT_STBY_OP` | 33 | `ATT_RMT_GO_WARM_OP` |
| 8 | `ATT_BOOTUP_LOAD` | 34 | `ATT_RMT_GO_FULL_OP` |
| 16 | `ATT_HANDSHAKE_OP` | 35 | `ATT_PRE_STBY_OP` |
| 24 | `ATT_TRAINING_OP` | 128, 131, 132 | `ATT_LL_TEST_OP`, `ATT_DL_TEST_OP`, `ATT_TX_TEST_OP` |

The scripts write only a few of these values:
- **Spectrum.** Every spectrum script, in all four rate sets, writes 132 (`ATT_TX_TEST_OP`). So the spectrum request is the transmit test.
- **Abort, disconnect and the failure exits** write 0 (idle).
- **BERT start** (`CmdPnt` 5) reads the word into variable 16. It accepts data mode or either loopback (1, 128 or 131) and sets bit 8; BERT stop clears it.
- **Pre-standby.** a:1042 and a:1202 write 35 (`ATT_PRE_STBY_OP`), and so do b:384 and c:397, which the script reaches only through a row number reported by the chip.

No row writes the standby, warm or full-power values; presumably the chip sets those itself.

### The unnamed requests

`ParamXCVR` accepts requests up to 24, but the host's list of names stops at the nine above. Two things decide whether a request can run at all:
- **What issues it.** `SctCommonCommandMsgHandler` turns message types 10–22 into requests 2, 3, 19, 20, 6, 7 and 5. `ValidateCommandValue` lets the `sec` debug command issue 2, 3, 5–8 and 13–22. So 13–22 come only from `sec`, whose help lists none of them, and nothing issues 23 or 24.
- **Whether parameters are loaded.** `ParamXCVR`'s second jump table (`0x32f3c`) skips `ParamBitFields`, `ParamConstellation` and the other parameter calls for 2, 3, 8 and 13–23. So these requests run on whatever variables the last startup or spectrum request left.

Following each `CmdPnt` script to its first wait, exit or backward jump gives:

| Request | CO | CPE | What the script does |
| ---: | --- | --- | --- |
| 13, 22 | 340 kbaud: a:1076; 680: a:1168 | a:1209; a:1261 | At 340 kbaud: clear the last failure, select chip 0, write 0 to memory 5 word `0x2d` and reload part of the IPU code. The CO also saves 36 script variables into memory 15 (see [Saving and restoring](#saving-and-restoring-the-startup-variables)). It then waits at a:1121; the rows after that lead into the a:1126 reload. The CPE waits at a:1215; the rows after that reload all of set a, kick the chip (word `0x7f` ← `0x8000`) and pass. At 680 kbaud it is the same as 14. |
| 14 | a:1168 | a:1261 | write 0 to memory 5 word `0x27` and hand over to the chip |
| 15 | a:1194 | a:562 | CO: read back the variables request 13 saved in memory 15, words `0x36`–`0x54`, then restart at a:189. CPE: the CPE startup entry itself, with nothing restored. |
| 16 | 340: a:1072; 680: a:1169 | a:1205; a:1262 | At 340 kbaud: a few register writes and a three-word BE write, then as 13. At 680 kbaud it is the same as 17. |
| 17 | a:1169 | a:1262 | write `0x8000` to word `0x27` and hand over to the chip |
| 18, 21 | none | none | `ParamXCVR` returns 5 (`ATT_FAIL`) |
| 23 | a:164 | a:164 | host-interface test: write `0x1234`, `0xaa55`, `0x00ff`, then `0x1234`, `0x5678`, `0x9abc`, read them back, then pass or fail |
| 24 | a:1044 | none | CO only: a startup-style header (chip selects, clock and interrupt choice), word `0x2d` ← `0x8000`, then the same path as 13 |

At 952 kbaud the `CmdPnt` entries for 13, 16 and 22 are empty, so `ParamXCVR` returns 6 (`ATT_NOT_SUPPORTED`). There is no 136 kbaud choice, so that rate returns 5.

So 14 and 17 clear and set bit 15 of word `0x27`, and 13 and 16 reduce to those at 680 kbaud. On a CO port, 13 and 15 are a save and restore pair around a restart. [Bit 15 of word `0x27`](#bit-15-of-word-0x27) explains what the 14/17 rows lead into.

Seven `CmdPnt` entries have scripts that no request selects: 14, 15, 18, 19, 20, 32 and 33. Entries 32 (a:1041, CO) and 33 (a:1201, CPE) are the pre-standby scripts: each sends a register, sets `ATT_PRE_STBY_OP` and passes. Together with the standby bit-field and the standby states the host can print, this suggests the chip supports a standby mode that this host never requests. Whether 14/17 or 13/16 are its "go standby" and "wake" requests is a guess the code doesn't settle.

Still open:
- which state words the chip reports, since the chip's own microcode decides;
- what the chip's microcode does when bit 15 of word `0x27` changes;
- which handshake flag bit 6 of word `0x1f` is, and what word `0x20` holds.

The ATT identifiers do not appear in any public document this search found. The closest is the ANSI T1 RADSL technical report ([T1.TR.59](https://www.csd.uoc.gr/~hy530/docs/RADSL.pdf)), which does not define them.

### What the ITU recommendations cover

No ITU-T recommendation defines CAP RADSL. All the ITU ADSL recommendations (G.992.x) use DMT. G.994.1 has no code points for CAP or QAM ADSL, so the CAP4's handshake is not G.hs. The G-series overview (G.Sup50) mentions CAP only as one of G.991.1's two HDSL line codes. The one ITU CAP specification is [G.991.1](../../specs/README.md) Annex B, CAP-based HDSL, from the same AT&T modulation family. Its relevant parts:

| G.991.1 Annex B | The CAP4 card |
| --- | --- |
| B.5.6.1.4: Signal Quality (SQ) is CAP's equivalent of noise margin, estimated from signal to interference ratio including residual echo | `ATT_SQ_AVER_STATUS` (22), `ATT_RMT_SQ_AVER_STATUS` (26), and the `SignalQualityMarginToUse` and remote-margin parameters |
| B.5.6.5.2, B.5.6.5.6: each end picks high or low transmit power from the alerting signal's loss and tells the far end in the Tomlinson-exchange control field. That field also carries a regenerator bit and a vendor-specific word. | transmit power and remote transmit power parameters, `ATT_RMT_XMIT_POWER_STATUS` (25), `ATT_RMT_VENDOR_ID_STATUS` (18), and the remote "spec" words (19, 20) |
| B.5.6.5: alerting, analogue front-end training, timing, echo-canceller and equaliser training, Tomlinson coefficient exchange on a 4-point CAP signal, then trellis-coded data | handshake behind the memory 4 doorbell, rate choice through `YAT_tbl`, then training in the chosen rate set |
| B.5.3.6: one fixed symbol rate per bit rate, 233.6 or 386.667 kbaud | four rates chosen at startup: 136, 340, 680 and 952 kbaud, with the far end's requested rate and capability in words `0x21`–`0x22` |
| B.5.6.6: a retrain always starts again from silence and alerting | the bit-15 path resumes data mode without training, so it has no counterpart in Annex B |
| 5.6.1.1: start-up detects and compensates tip-ring polarity reversal and pair interchanges | a plausible meaning for `ATT_LINE_SWAP_STATUS` (2), but this host never implements it (see [Status 2](#status-2-att_line_swap_status)) |

So the ITU text confirms what the SQ, power and vendor statuses mean in CAP terms, and shows the overall shape of a CAP startup. It doesn't settle any of the open chip words. RADSL's rate negotiation, its handshake and the resume path are outside every ITU CAP specification. The `WARM` strings in the CAP4 host (`cap4WarmInit`, "WARM start not yet implemented") are about restarting the card's software, not the line.

### Memory 5 parameter words

Before each startup hands over to the chip, the script copies its parameter variables into memory 5 with `INDL` rows. An `INDL_tbl` row is 8 bytes: chip, memory, address and variable. Both roles write most of the same words:

| Word | Variable | From |
| --- | ---: | --- |
| `0x1b` | 126 | `RemoteSignalQualityMarginToUse`, low nibble (CO only) |
| `0x27` | 124 | CP filter bit-field `0x20` (CO only) |
| `0x28` | 26 | `WhichEndWillInitiateStartup`, as the high byte |
| `0x2b` | 24 | `TransmitPowerToUse` |
| `0x2c` | 30 | `BaudRateToUse` |
| `0x30` | 120 | crystal clock bit-field |
| `0x31` | 118 | standby bit-field |
| `0x32` | 102 | `RemoteTransmitPowerToUse` |
| `0x33` | 116 | `PWR_DN` bit-field (CO only) |

The variable numbers come from `ParamTXLevel`, `ParamRmtTXPwr`, `ParamInitiate`, `ParamDepth` and the two `ParamXCVR` stores for margin and baud rate. Once training is done, the same words carry results instead. The CO's a:304–314 copy chip words back into `0x28`–`0x2f`, and read the far end's parameters from `0x2e`–`0x3f`; the CPE reads them from `0x28`–`0x39` (a:722). `StatusXCVR` answers most of the remote and "actual" status requests from those variables. For example, `ATT_RMT_VENDOR_ID_STATUS` is variable 78, word `0x3a` at the CO.

**Word `0x2d` is the trained symbol rate.** The first row after each startup branch, in every rate set, copies `0x2d` into variable 96: a:270, a:639, b:18, b:224, c:25, c:238, f:23 and f:356. Status 17, `ATT_ACTUAL_BAUD_STATUS`, returns variable 96, and `PrintBaudStatusValue` prints its low byte as 340, 680, 952 or 136 kbaud. Other uses:
- the CO's post-training copy (a:311) writes chip word `0x66` back into `0x2d`;
- the CPE's remote-parameter read covers it as variable 64;
- requests 13 and 16 clear it, and request 24 writes `0x8000` and zeroes variable 96;
- request 13's reload (a:1129, and a:1228 on a CPE) writes variable 96 into `0x2c`, the baud-rate word, so the restarted chip is offered the rate it last trained at.

**Word `0x27` is only ever written, never read.** The CO startup fills it from the CP filter bit-field (a:219): `0x20` for `ATT_UPSTREAM_TX_2` (25 kHz) or 0 for the 35 kHz filter. The CPE startup never writes it. No `MEMR` row and no status request reads it back. Requests 14 and 17 overwrite it with 0 and `0x8000` on either role, and request 13's reloads (a:1127, a:1226) clear it. So bit 5 is the upstream filter the CO should expect.

### Bit 15 of word `0x27`

Bit 15 is a command to a chip that is already running. Four facts from the scripts:

1. **Only one pair of rows on each role sets or clears it.** The rows are a:1168/a:1169 on the CO and a:1261/a:1262 on the CPE. The first row of each pair writes 0 and is the entry for request 14, and for 13 and 22 at 680 kbaud. The second writes `0x8000` and is the entry for request 17, and for 16 at 680 kbaud.
2. **The chip picks the next row.** After each write the row's argument hands over to the chip and waits. `GetNextState` then reads the chip's answer for the next row. Apart from the two doorbells, memory 5 word `0x7f` and memory 4 word `0x1a`, which are always written with `0x8000`, `0x27` is the only word any script writes and then waits on. Every other parameter word is just set before a doorbell rings.
3. **Only the chip can continue the sequence.** No script row jumps to a:1169, a:1170, a:1262 or a:1263. The rows after a:1168 run only if the chip answers with a:1169 and then a:1170 (a:1262 and a:1263 on the CPE).
4. **The continuation resumes data mode without training.** At a:1170 and a:1263 the script:
   - reads words `0x1f`–`0x20` into variables 104 and 106 (see [Words `0x1f`–`0x20`](#words-0x1f0x20-and-status-28));
   - reloads part of the IPU code;
   - on the CO, reads all 36 words of the memory-15 block back (a:1172–1178), and writes `0x40` to word `0x69` if `FIX_BIT` is set;
   - rings the doorbell.

   The rows after that load the rest of the code and write the constellation and margin words. Then a:1192 jumps to a:292 and a:1281 jumps to a:686. Those are the points in each startup just after training, so handshake and training are skipped.

So clearing bit 15 stops something in the running chip, and setting it again asks the chip to resume. The script then brings the line back up on the saved settings without retraining. This is the most likely reading, but what the microcode actually does with the bit is in the chip, not in the host.

The CO's restore at a:1172–1178 drifts from request 13's save in the same way as request 15's, and for longer. It reads `0x50`–`0x58` as nine consecutive variables 108–124, so `0x52`–`0x58` each land one variable early:
- `FIX_BIT` gets `PWR_DN`;
- `PWR_DN` gets the standby setting;
- standby, clock and line driver each get the next one;
- the CP-filter variable gets the remote margin.

Only `0x59` (the CO filter) matches again. At 680 kbaud request 13 enters at a:1168 and saves nothing, so this restore reads whatever an earlier 340 kbaud request 13 left in memory 15.

### Words `0x1f`–`0x20` and status 28

A `REGL` row names a list in `REGL_tbl`: 8-byte rows of chip, address, two padding bytes and a 32-bit word, ended by a row whose chip is 255. `ParseREGL` writes the low 16 bits of each word to memory 4 at that address. Memory 4 word `0x1a` is a second doorbell (see [The memory 4 doorbell](#the-memory-4-doorbell)). Fourteen of its `0x8000` writes hand over to the chip. Six are in set a: a:127, a:264, a:631, a:1033, a:1121 and a:1215. The others follow each rate set's `0x2d` reads (b:19, b:225, c:26, c:239, f:24, f:357), or come just before the `CONTEX` 11 return (b:364, c:378).

Each startup reads words `0x1f`–`0x20` straight after the memory 4 doorbell at a:264 (CO) or a:631 (CPE). Before that doorbell the script writes memory 4 words `0x40` ← `0x800a` and `0x42` ← `0x880a`. After it, the reads are:

| Words | Variables | Status |
| --- | --- | --- |
| `0x4e`, `0x4f` | 98, 100 | 21 `ATT_PROTOCOL_STATUS` |
| `0x1f`, `0x20` | 104, 106 | 28 (unnamed) returns bit 6 of 104 |
| `0x21`, `0x22` | 108, 110 | 23 `ATT_RMT_BAUD_STATUS`: requested rate (108 & `0x0f`) and capability (110 & `0x7f`) |
| `0x23` (CPE only) | 112 | none |
| `0x01`, `0x02` (CPE only) | 124, 126 | none |

Then the script loads a short IPU block and rings the `0x7f` doorbell, and the chip's answer picks the rate set through `YAT_tbl`. So this is the moment between the handshake, where each end learns the other's protocol and symbol rates, and training at the chosen rate. Words `0x1f`–`0x20` are read as part of that handshake result. The bit-15 continuation (a:1170, a:1263) reads them again, but not `0x21`–`0x23`.

The host uses almost none of it:
- `StatusXCVR` case 28 returns `byte 244 & 0x40`, bit 6 of the low byte of word `0x1f`, with the other three result bytes zero. Port byte 244 is variable 104, and this is the only place the host reads it.
- Variable 106 (word `0x20`) and variable 112 are never read: no status case, no `IF` row and no `IMMR` row uses them.
- Status 28 has no name. The name tables and both printers (`PrintStatusRequested`, `PrintStarStatusResult`) stop at 27, so `sec` shows it as "Unknown Value", and none of the `sec` status groups asks for it. Nothing in the host requests it either. Only a status request that passes the code through can reach it: the HIP serial path (`ATTGetStatus`) or `SctGetStatusCommandMsgHandler`.

So word `0x1f` carries at least one handshake flag in bit 6 that a remote manager could poll as status 28. Which flag it is isn't recorded anywhere in this host. The only named status with an empty case is 2, `ATT_LINE_SWAP_STATUS`, but nothing links the two. R5.1.2 has the same reads and the same case 28.

### The memory 4 doorbell

Memory 4 is the Starlet's register file. Most `REGL` lists write a full block of about 56 registers from `0x00` to `0x53`. Word `0x1a` only ever takes three values:

| Value | Writes | Where |
| --- | ---: | --- |
| `0xa000` | 31 | at power-up, in every full register list, and before set a loads its code |
| `0x2000` | 8 | each rate set's CO startup entry (b:1, c:1, f:0), and the spectrum scripts (a:10, a:55, b:155, c:169, f:282) |
| `0x8000` | 16 | after the code is loaded; 14 then hand over to the chip |

The two values with bit 13 set hold the chip while its code is loaded. Four things show this:
- **The host holds every chip at power-up.** `InitSTARLETs` selects chip 4, which no script uses, and writes `0xa000` to memory 4 word `0x1a` after setting up interrupts, ISRAM and the SLADE. Nothing else in the host touches the word.
- **`0x8000` comes after a hold and the code loads.** On 15 of the 18 script paths that end with `0x1a` ← `0x8000` and a wait, the same path first writes `0x2000` or `0xa000` and then loads code. The other three are the CPE rate-set entries (b:192, c:206, f:319). These start from the chip's `YAT` answer and load their blocks without a hold of their own.
- **The `0x7f` doorbell is only rung on a running chip.** None of the 140 paths that end at a `0x7f` wait writes a hold first. Twice (a:126, a:1032) the script clears `0x7f` to 0 just before starting the chip through `0x1a`. The startups ring `0x1a` once, at the handshake (a:264, a:631), then `0x7f` for every later phase.
- **The spectrum scripts never start the chip.** They leave `0x1a` at `0x2000`, set the state word to 132 (`ATT_TX_TEST_OP`) themselves and pass. Two other scripts write `0x8000` and pass without waiting: a:560, reached from `CmdPnt` 14–16 and 18, and a:985, reached from 17, 19 and 20.

So `0x1a` is the chip's run control. Writing `0x8000` starts the code just loaded, which answers with the next row at its first stopping point. `0x7f` then asks the running code for each later step. The tables don't show what bit 15 means alongside bit 13: `0xa000` is the power-up and register-list value, `0x2000` the rate-set and spectrum value. `doorbell_paths` lists the paths and whether each holds the chip first.

### Status 2, `ATT_LINE_SWAP_STATUS`

The host names status 2 but never implements it:

- **`StatusXCVR` returns success with nothing filled in.** Entry 2 of its jump table points straight at the common exit, `li r3, 3`, so it returns `ATT_OK` (3) without writing to the caller's 4-byte result. No other status shares that entry. Codes above 28 return `ATT_NOT_SUPPORTED` (6) instead, so a caller can't tell status 2 apart from a real answer by its result code.
- **Callers get an echo and stack bytes.** A caller puts the status code in byte 0 before the call, so that byte comes back as 2. `GetStarStatusCmd` sets nothing else and copies all four bytes into the reply, so bytes 1–3 are whatever was on its stack. `ATTGetStatus`, the HIP serial path, sets byte 1 from the HIP mailbox (or 0) and sends bytes 2–3 unset.
- **The debug printers mark it unimplemented.** `sec`'s printer shows "2 ATT_LINE_SWAP_STATUS = Unimplemented". Status group 98 (All Statuses) asks for it, but group 97 (All Applicable Statuses) leaves it out, along with 11, 16, 18, 19 and 20.
- **No other code is involved.** No script row, port variable or other host function deals with line swaps. The only "swap" strings in the host belong to the DMT cards' bit swap.

R5.1.2 is the same. The name comes from AT&T's status list, which the host copies whole (`ATT_FW_REL` 0 to `ATT_RMT_GAIN_STATUS` 27). The chip may detect a swapped line, as G.991.1 requires of CAP HDSL for tip-ring reversal, but this host never reads or reports it. `empty_statuses` finds the empty case from the jump table.

### Saving and restoring the startup variables

On a CO port, request 13 at 340 kbaud writes 36 script variables to IPU memory 15, words `0x36`–`0x59` (a:1085–1120). Request 15 reads words `0x36`–`0x54` back (a:1194–1199) and restarts the CO startup at a:189, which skips clearing the last failure. The saved block includes:
- the transmit power and initiate settings;
- both constellations;
- the far end's constellation capability;
- the actual constellation, interleave and symbol rate;
- the remote baud rate and bit-field variables.

The two maps agree for 28 words, `0x36`–`0x51`. After that they disagree:

| Word | Saved from | Restored into |
| --- | --- | --- |
| `0x52` | 114 `FIX_BIT` | 112 |
| `0x53` | 116 `PWR_DN` | 114 `FIX_BIT` |
| `0x54` | 118 standby | 116 `PWR_DN` |
| `0x55`–`0x59` | 120 clock, 122 line driver, 124 CP filter, 126 remote margin, 132 CO filter | not read |

The restore reads `0x50`–`0x54` as five consecutive variables, but the save skipped variable 112. So after a restore, `FIX_BIT` holds the saved `PWR_DN` setting and `PWR_DN` holds the standby setting. Clock, line driver and filters keep whatever they held before. Since nothing in this host issues 13 or 15 outside the `sec` debug command, the mismatch would never show in service.

### The port's role

`InitPortStruct` points each port's +316 field at its `PortNCurrentStartupParameters` record. It then reads `PBDAT`, the MPC8xx port B data register at IMMR+`0xac4`, and tests bit `0x200`, pin PB22. If the bit is clear it prints "PBDAT PPC_32_BIT_PORT_BIT_22 is zero so We Are A CPE Port". It then calls `noMCP` and `saptip` and sets the port up with `SctSetupForOperationAsCpe`. If the bit is set it calls `SctSetupForOperationAsCo`. The debug commands `becpe` and `beco` force all four ports one way. So the same `Cap4.o` runs at either end of the line, and a board strap chooses which.

Both setup routines write the startup record's defaults. `cap4.py` reads them from the `li`/`stb` pairs:

| Byte | Field from the debug listing | CO | CPE |
| ---: | --- | ---: | ---: |
| 0 | `WhichEndWeAre` | 0 | 1 |
| 1 | `DownConstellationToUse` | `0x80` | `0x00` |
| 2 | `UpConstellationToUse` | `0x00` | `0x80` |
| 3, 13 | `SignalQualityMarginToUse`, `RemoteSignalQualityMarginToUse` | 9 (`ATT_6DB_MARGIN`) | 9 |
| 4 | `BaudRateToUse` | `0x00`, 340 kbaud | `0x03`, 952 kbaud |
| 5 | `WhichEndWillInitiateStartup` | `0xf0` (`ATT_DEFAULT_INITIATE`) | `0xf0` |
| 6, 14 | `TransmitPowerToUse`, `RemoteTransmitPowerToUse` | 0 (`ATT_FULL_TX`) | 0 |
| 7 | `InterleaveDepth` | 1 (`ATT_SHORT_INTERLEAVE`) | 1 |
| 8 | `BitFieldSettingsToUse` | `0x20` | `0x21` |
| 12 | `MaxUpConstellationToUse` | `0x80` | `0x80` |

The field names come from `PrintCurrentStartupParameters`, which prints each field at these offsets. Byte 9 is padding.

Both routines also store `0x29` as a halfword at bytes 10–11, which the listing calls `VendorIDToSend`. In the bit-field legend:
- `0x20` is the CP filter selection, `ATT_UPSTREAM_TX_2` (25 kHz). The legend prints the CO filter under bit `0x20` as well, but its values and `ParamBitFields` use `0x10`.
- The CPE's extra `0x01` selects the Burr-Brown line driver over the Elantec one. The two constellation bytes are mirrored between the roles. Assuming the field names follow the CO's view of the line, each end would set `0x80` (`ATT_256U_CONST`) for its own transmit direction and `0x00` (`ATT_AUTO_CONST`) for the other; that reading is unverified. These are only defaults; provisioning and the `pes` debug command change them.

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

The register records have exactly the extents of the TMS320C620x/C670x peripheral blocks in TI's [peripherals reference (SPRU190)](https://www.ti.com/lit/ug/spru190d/spru190d.pdf). Separate program space at `0x0` and data space at `0x80000000` matches the C620x memory map 1, and the program extent exceeds 64 KB. Together these make a C620x-class core the best fit for the TNETD5800's DSP. That is an inference from addresses, not from a TI data sheet for the TNETD5800.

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

1. It estimates the loop length, clamps it to 0–30000 and reports it as `LUP` (see [LUP is a loop length in feet](#lup-is-a-loop-length-in-feet)).
2. It reads a halfword from the line's state and maps it to a far-end class mask. The codes match the T1.413 vendor IDs that the [M1122 firmware study](../../docs/NOKIA-CONFORMANCE.md#peer-vendor-workarounds) pairs with G.994.1 provider codes:

| Far-end code | Vendor (from the M1122 study) | Mask | Presets eligible besides `ALL` |
| --- | --- | --- | --- |
| `0x1c` | Analog Devices | `0x11` | ADI |
| `0x22` | Alcatel | `0x05` | ALCA; also sets line-class bit 8 |
| `0x39` | Globespan | `0x09` | GSI |
| `0x10` | PairGain Technologies | `0x21` | SHRTPAIR |
| `0x4f` | Alcatel Microelectronics | `0x05` | ALCA; also sets line-class bit 8 |
| `0xaa` | Not in the 1998 list | `0x05` | ALCA except `MID ALCA`; sets line-class bit 4, which no entry uses |
| `0x04` | Texas Instruments | `0x03` | None by far-end bit |
| Anything else | | `0x01` | None |

3. Starting at entry 2, so never choosing `SNGLTONE` or `PARATEST`, it takes the first entry whose far-end bit is in the mask, whose line class matches, and whose limits contain `LUP`. It stores the index and reports it as `TXF`.

Vendor-specific presets come before the generic `ALL` rows, so a recognised ADI, Alcatel or Globespan modem gets its own filter where one covers its `LUP`. This is the exchange-side counterpart of the per-vendor workarounds in the Alcatel-based M1122. In New Zealand it would distinguish the ADI M10 from the Alcatel M11 and M1122 generations, if a DMT8A4 ever served them, which is not established.

### Far-end vendor codes

The host prints this field as the ATU-R `VID`, separately from the G.994.1 provider code. Its values are T1.413 vendor ID numbers. The names above come from the list in the [udslctl driver source](https://sabi.co.uk/Proj/udsl/udslctl.c), which says it copies Annex D of T1.413-1998. That list agrees with the three IDs found independently in the M1122 firmware (`0x1c`, `0x22`, `0x39`). The wiki's [vendor ID page](../../docs/xdsl/vendor-ids.md) has the full list.

- **`0x4f`, Alcatel Microelectronics:** Alcatel's chip division. It gets the same presets and line-class bit as Alcatel Network Systems (`0x22`).
- **`0x10`, PairGain:** gets its own preset, so `SHRTPAIR` reads as short-loop PairGain rather than "short pair".
- **`0x04`, Texas Instruments:** TI's own modems get mask `0x03`. No entry has far-end bit `0x02`, so only the generic presets apply.
- **`0xaa` (170): probably Alcatel's MTK-20141.** It is beyond the 82 entries of the 1998 list, and the firmware always groups it with Alcatel. Besides this selector, the functions at `0x101d4` and `0x10ac4` each test `0x22`, `0x4f` and `0xaa` together. The routine at `0x177a0` then splits the family. Alcatel `0x22` with a flag set leads to an adjustment logged as `ALCA REV` (`0x178c8`), while `0xaa` leads to a different one logged as `A141 REV` (`0x17830`). Alcatel Microelectronics' MTK-20141 was its 1999 "DynaMiTe" PCI ADSL chipset, built on the MTC-20154 front end ([product brief](https://www.insidegadgets.com/wp-content/uploads/2012/05/mtk20154.pdf)). `A141` is most likely that part, so `0xaa` would be the ID those PCI modems sent. The label is the only link; no MTK-20141 firmware or capture showing `0xaa` has been examined.
- **`GSPN_BUG`:** `0x17f00`–`0x17fc0` sets bit 7 of line-state byte +15 and logs `GSPN_BUG` when the far end is Globespan (`0x39`), a mode field equals 4, and `LUP` is between 14,000 and 15,500 ft. That is a Globespan workaround applied only on loops of about 14–15.5 kft.

### LUP is a loop length in feet

The calculation from `0x9f80` to `0x9ffc` is:

```text
M   = log2q8(P)                         0x1b6e8: 256 × log2 of line-state word +0x2c
LUP = B[i] − ((M − 85·g − 0xE00) · A[i] >> 8)     clamped to 0..30000
```

- `0x1b6e8` is a fixed-point log2 in Q8. It normalises with `LMBD` and adds a 256-entry mantissa table at `0x80000a58`. So one unit of `M` is 3.0103/256 ≈ 0.01176 dB of power.
- `g` is a signed byte from line state +5. Its multiplier, 85/256 of an octave, is 0.9996 dB, so `g` is a gain in whole dB, removed from the measurement.
- `0xE00` is 14 octaves, a 42.1 dB reference.
- `i` is line-state byte +0x26, or 17 when bit 0 of byte +3 is set. The slope table `A` (`0x80009f18`) and intercept table `B` (`0x80009f58`) have 32 entries. Entries 0–5 are empty: slope 0 and intercept 12000. That matches upstream ADSL tones 6–31, so `i` is the tone whose received power is measured.

`LUP` therefore falls by A[i]/3.0103 per dB of received power. Read as feet, the slopes give cable attenuations that follow 26 AWG PIC cable across the whole upstream band. The cable model is this repo's G.996.1 model (`g9961.Loop`), with slopes taken between 8 and 12 kft:

| Tone | kHz | A[i] | Firmware dB/kft | 26 AWG dB/kft | 24 AWG dB/kft |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 6 | 25.9 | 1219 | 2.47 | 2.41 | 1.75 |
| 12 | 51.8 | 996 | 3.02 | 2.93 | 2.03 |
| 20 | 86.2 | 901 | 3.34 | 3.25 | 2.25 |
| 31 | 133.7 | 828 | 3.64 | 3.54 | 2.51 |

The agreement is within 3% at every tone. Read as metres, the same slopes would be under 1 dB/kft, far below any telephone cable. So `LUP` is the estimated loop length in feet of 26 AWG-equivalent cable, capped at 30 kft. The preset limits then read naturally: `SHRT ADI` up to 7.5 kft, `MED  ADI` 7.5–12 kft, `LONG ALL` beyond 15.5 kft. The intercepts `B[i]` (about 8,000–12,000) set the length at the 42 dB reference.

### What P measures

P is the received power of the customer modem's single-tone activation signal, averaged over about 32 symbols. The exchange measures it before training starts, then uses that one tone's loss to estimate loop length and pick the transmit filter before any wideband signal is sent.

**State tables.** The startup states are 32-byte entries in two tables, one for T1.413/G.992.1 starting at `0x80017cc0` and one for G.hs starting at `0x80017e08`. Each entry holds two state-number bytes, an 8-character name, a duration in symbols, a per-symbol handler, flags and a receive function at +0x18. That function is run on every symbol, not just on entry (see the `REVERB3B` reference under [The receive data path](#the-receive-data-path)); this section calls it the entry function. The dispatcher at `0x14b24` calls it with `b4 = *(port + 0xb0)` (the receiver block) and `b6 = port + 0x100` (the line state). `0x9f40` is not called directly; it is the entry function of these states:

| Table | State running `0x9f40` | Duration | Next state |
| --- | --- | ---: | --- |
| T1.413 / G.992.1 (`0x800180c8`) | `CQUIET3A` | 2 | `CQUIET3B` (4000), `CQUIET3C` (512), `CREVERB1` |
| G.hs (`0x80017e48`) | `QIET3AHS` | 2 | `QIET3BHS` (9000) |

So LUP and TXF are computed as soon as the exchange goes quiet after activation, before `CREVERB1`, its first wideband signal.

**The store.** P (line state +0x2c) is written by the activation detector at `0xd548`, the entry function of state `C_T1ACT` (`0x80017ce8`; `C_T1adi` at `0x80017fc0` in the other table). That state has duration `0xffff`, so it waits until the remote answers.

1. `0xc8a8` arms the tone detector (see [The tone accumulator](#the-tone-accumulator)). Its first output, detector block +0x38/+0x3c, is the power on tone 8.
2. On each pass, the detector reads a 64-bit energy from detector block +0x38/+0x3c (`ldw *+b10[14]`/`[15]` at `0xd5c0`, where `b10` holds its `a6` argument). It tests that energy against `0x9c4000` and 10000, logging `IN DELTA`, `OUTDELTA`, `ST_T1ACT` or `ACT_RST`. It keeps a smoothed copy in receiver-block word +8: `avg += (x − avg) >> 5` (`0xd8d8`–`0xd8ec`), an exponential average with a 32-symbol time constant.
3. When `0xc360` confirms the detection, `0xd790`–`0xd7a4` sets line-state byte +0x26 (the LUP tone index `i`) to **8** and copies the smoothed energy into line state +0x2c, which is **P**.

`0xd44c`–`0xd464` and `0xcf94`–`0xcfb0` copy a second accumulator (word 23, +0x5c, of the block in `b10`, summed in steps of x >> 5) into the same field on other detection paths. Which block `b10` holds there, and which tone index those paths set, have not been decoded.

**Meaning.** Tone 8 is 34.5 kHz. To my knowledge it is the T1.413 tone for R-ACT-REQ and R-ACK1, with 10 for R-ACK2, which matches the detector parameters 8 and 10. That comes from memory of T1.413; no copy of the standard has been checked here. In G.hs mode, line-state byte +3 bit 0 makes LUP use tone 17 instead, one of the three A43 upstream G.hs carriers (9, 17, 25 in [`ghs.py`](../../ghs.py)). Either way:

- `P` is the received power of the remote's activation tone.
- `g` is the receive gain applied while measuring it.
- `LUP` turns that tone's loss into feet of 26 AWG.

A single 34.5 kHz tone is a reasonable probe: a modem's activation tone is sent at a fixed level, and at that frequency loss grows steadily with length.

**Shared detector blocks.** The receiver block (`*(port + 0xb0)`) and the detector block (`*(port + 0xd0)`) are fixed RAM areas, and four ports share each pair: `0x8000b778` and `0x8000bb28`, or `0x80019448` and `0x80019a58` for the other four. So each group of four lines has one tone detector, which fits activation handling one line at a time.

The neighbouring display labels `RXF` (receive filter), `TEQ_32` and `TEQ_64` (time-domain equaliser lengths) and `CAP` come from the later training phase.

### The tone accumulator

`0xc8a8` is both the detector's setup and its per-call measurement. `a4` selects which.

**Arguments.** Both callers swap the two block pointers in the last delay slot of the call (`MV a11, a6 || MV a6, b4` at `0xd5a0`–`0xd5b0`, and likewise at `0xcbcc`–`0xcbd8`). So inside `0xc8a8`, `b4` is the detector block (`*(port + 0xd0)`) and `a6` is the receiver block (`*(port + 0xb0)`).

**Setup (`a4` ≠ 0).** It writes a list of seven tone indices into the receiver block at +0x1c: **8, 6, 10, c, c − 2, c + 2, 17**, where c is line-state byte +0x27. The first three cover the 25.9–43.1 kHz upstream activation tones, and 17 is a G.hs upstream carrier. It also sets `b10` = detector block + 0x38, the start of the output array.

**Measurement (`a4` = 0).** This runs with interrupts masked (CSR GIE cleared):

1. `0xc990`–`0xca90` takes each listed tone's FFT output (re, im; 8 bytes per tone) and adds it into a running complex sum in the detector block, words 0–13. These are coherent sums, not power sums, so a steady tone adds up while noise partly cancels.
2. `0xcad8`–`0xcb10` turns each sum into power. It shifts re and im left 8 bits (`sshl`), squares the high halves (`mpyh`), halves and adds them, and stores |sum|² as a 64-bit value at detector-block words 14–27: 32-bit power, with a high word from `shr 0x1f`.
3. `0xcb18` zeroes the 14 sum words through the fill routine `0x280` for the next window.

**Readers.** The output layout explains every reader:

| Words | Tone list entry | Read by |
| --- | --- | --- |
| 14/15 (+0x38) | 0: tone 8 | `C_T1ACT` detector `0xd548`; its average becomes `P`, with `i` = 8 |
| 20/21 (+0x50) | 3: centre tone c | `C_TONES` detector `0xcb8c` |
| 26/27 (+0x68) | 6: tone 17 | `C_TONES` detector `0xcb8c` (G.hs) |

So `P` is the 32-symbol average of |Σ FFT[tone 8]|², the coherently integrated received power of the activation tone.

### The receive data path

The samples reach memory by DMA from an external line-interface device on EMIF CE0, not through the host port. Each symbol takes this path:

```text
line-interface device (CE0, 0x00400000 + line*0x4000)
  │  window + 0x1200, 32 words = 64 x 16-bit samples
  ▼  DMA channel 2, programmed record by record by channel 3
DMA ring, 512 samples per line (0x8000768c for line 0)
  │  0x788: 128 samples from the read index, scaled << 9
  ▼
FFT input *(port + 0x28) (0x800012dc)  →  FFT driver 0x1cae0
```

**The line-interface device.** Each of the eight lines has a 16 KB window: `0x00400000 + (line << 14)`. Start-up (`0x18fc8`–`0x19180`) does the following:
- writes device registers `0x00400040`, `0x00400044` and `0x00400070`;
- writes the same value to every line's `+0x320` and `+0x324`;
- clears and polls CPU interrupt 5.

Other code uses shared registers at `0x00401000`–`0x00401c00` and `0x0040015c`.

**Interrupt routing.** Start-up (`0x1920`) writes the interrupt multiplexer: `0x082039a3` (high) and `0x250e308b` (low). With the C6201 selector codes as I remember them, the CPU interrupts map like this:

| CPU interrupt | Event | Handler |
| --- | --- | --- |
| INT4 | DMA channel 3 done (`0xb`) | `0x1b40` |
| INT5 | external pin `EXT_INT4` (`0x4`) | `0xf80` → `0x195f4` |
| INT6 / INT7 | McBSP0 / McBSP1 transmit (`0xc`, `0xe`) | `0x1b70`, `0x1c28` |
| INT8–INT15 | DMA 0/1, McBSP receive, host port (`DSPINT`, on INT13), timers | none: the vectors spin in place |

**No host port.** Nothing in the image touches host-port or expansion-bus registers (`0x0188xxxx`). The host-port interrupt has no handler. The boot image also loads registers at `0x01a40008`, which matches a third serial port (McBSP2 on the C6202/C6203, as I remember the map). So the DSP looks like a C6202/C6203-class part with its host links on serial ports.

**Symbol tick (INT5).** The `EXT_INT4` pin from the device is the symbol clock.
- **Entry.** The dispatcher `0xf80` switches to an interrupt stack at `0x80010818`. It then calls entry 5 of the handler table at `0x800005f4`. That entry is in the image at `0x80000644`: handler `0x195f4`, mask `0x20`.
- **The handler (`0x195f4`).**
  - It guards against re-entry with a flag (`b14 + 0x222`), then re-enables INT5.
  - It flips the double-buffered record queues and starts the DMA (`0x8154`).
  - It builds the next records (`0x79e0`).
  - It calls the per-line symbol routine `0x143f8` for two lines per tick (`0x1991c`–`0x199d0`). `0x143f8` calls the receive routine and the FFT.
- **Consequence.** The FFT and the state handlers run inside this interrupt, not in a main loop.

**Acknowledging the tick.** No code writes to the device to acknowledge the interrupt.
- **Edge-triggered, so nothing needs clearing.** The external polarity register is 0, so `EXT_INT4` interrupts on a rising edge. The CPU latches the edge in IFR bit 5 and clears it when it takes the interrupt. The device just pulses the pin once per tick.
- **Start-up waits for one pulse.** It clears IFR bit 5 (ICR `0x20`), spins until the next edge sets it, then clears it again (`0x19170`–`0x1919c`). Only then does it enable interrupts: IER `0xe2`, or `0xf2` with INT4. It also sets the INT6/INT7 flags by hand (ISR `0xc0`) to start the serial transmit handlers. It does not access the device between these steps.
- **Masking while the handler runs.** The dispatcher clears the entry's mask (`0x20`) from IER while the handler runs. It then restores IER. The handler turns INT5 back on early so ticks can nest, guarded by a busy flag at `b14 + 0x222`. It turns INT5 off again before returning (`0x199ec`).
- **The first thing the handler calls (`0x8154`)** does three things:
  - **Ends the last DMA chain.** It clears bit 1 of `0x019c0200` and reads channel 3's status (PRICTL3 bits 3–2). If the chain is still running, it counts an overrun in the line table (word 12) and stops channels 3 and 2. It also points DST3 back at `0x01840024`. It then clears the channel-3 interrupt flag (ICR `0x10`).
  - **Reads device register `0x00400000` (16-bit).** This is a slot number, not an acknowledgement. A value of 8 or more means skip. Otherwise the tick serves lines v − 1 and v + 3 (`0x8250`–`0x8c48`). So the four line pairs take turns, one pair per tick. Whether reading this register also clears anything in the device can't be told from the DSP code.
  - **Re-initialises flagged lines.** Where a line's table word 13 is set, it rewrites that line's device registers at window `+0x80`: `[0]` = 2, `[7]` = `0x6c`, with others cleared.
- **`0x019c0200` is a flag register, not an acknowledgement.** It sits in the interrupt-selector block but is not part of the C6201 map. The bit assignments come from which code sets and clears them:

| Bit | Set by | Cleared by | Meaning (inferred) |
| --- | --- | --- | --- |
| 1 | INT4 handler `0x1b40` (DMA channel 3 done) | tick start `0x8154` | DMA chain finished |
| 2 | `0x195d0` | `0x18f48`, when McBSP0 SPCR bit 17 (XRDY) is checked | McBSP0 transmit pending |
| 3 | `0x19564` | `0x90cc`, together with masking INT7 | McBSP1 transmit pending |
| 4 | start-up `0x19374` | — | set once after device init |

The bits likely drive output pins that signal the host or the device. Nothing in the image says which.

**Linked-list DMA.** Channel 3 writes each five-word record into channel 2's registers.
- **Boot settings (loaded registers):**
  - DST3 = `0x01840024` (XFRCNT2);
  - global count reload A = 5;
  - global index B = `0x0020fff8` (element index −8).
- **Record order.** Each element steps down 8 bytes, so a record lands in XFRCNT2, DST2, SRC2, SECCTL2, PRICTL2, in that order. Writing PRICTL last starts channel 2.
- **Channel 3 (`0x8d84`–`0x8dc0`).** Priority control `0x0702a0d1`: read-synchronised on event 10, which I read as channel 2's completion. So each finished transfer pulls in the next record.
- **Queues.** Records come from the queue whose pointer is at `b14 + 0x228` (`0x80000700`; `b14` = `0x800004d8`), up to six per pass. A second queue (`b14 + 0x22c`) holds 8-byte device-register writes, for example registers `0xc1`–`0xc3`.

| Builder | Count | DST | SRC | PRICTL | Purpose |
| --- | --- | --- | --- | --- | --- |
| `0x8760`–`0x8828` | 32 words (64 samples) | ring + 2 × write index | window + `0x1200` | `0x03000051` (both increment) | **receive samples** |
| `0x199a4` → `0x8dc4` | 128 words | window + `0x1400` | buffer returned by the state's transmit handler | `0x03000051` | **transmit samples** |
| `0x9d8c`–`0x9dc8` | 32 words | window + `0x1700` | `0x80000720` | `0x03000041` (source fixed) | 32 copies of one RAM word (loaded as `0xffffffff`); purpose unknown |
| `0x7a20`–`0x7a9c` | 10 words | window + `0x328` | per-line RAM | `0x03000051` | device register block |

**Transmit.** For each line it serves, the tick calls `0x13ea0`.
- **Handler call.** `0x13ea0` looks up the line's state entry and calls the entry's per-symbol handler (word 4, `+0x10`). It passes the line state and a buffer pointer, `*(port + 0x2c)`, in `b8`.
- **Return value.** The handler returns a pointer to the symbol it built, or 0 if there is nothing to send. A nonzero return becomes the source of a 128-word record into the device window at `+0x1400` (`0x8dc4` appends the record).
- **Main handler (`0x1774c`, 50 states, REVERB through SHOWTIME).** It writes 16-bit samples into the buffer (`sth b4, *+b5[b6]` at `0x17a98`). Then it calls `0x9ba8` with mode 2 and returns the buffer (`0x17acc`–`0x17b08`).
- **Quiet handler (`0x17720`, 16 states).** It calls `0x9ba8` with mode 0 and returns 0, so no transmit record is queued.
- **`0x9ba8`** queues the per-line device-register writes (registers `0xc0`–`0xc3`, values such as `0x48000000` and `0x3ca5c3f0`) and the 32-word `+0x1700` fill. Mode 3 skips part of it.

**The receive ring.** The per-line control table at `0x8000869c` has entries 0x54 bytes apart. Word 17 points at a 0x400-byte ring (`0x8000768c`, `0x80016c98`, `0x80007a90`, … for lines 0–7). Its write index sits right after the ring (at `+0x400`; `0x80007a8c` for line 0). The receive record builder advances that index by 64 samples, modulo 512 (`b11` = 0x200).

**Ring to FFT input.**
- **Hand-off.** `0x143f8` passes the ring to the receive routine `0x141c0` in `b6`, and `0x141c0` keeps it in `a10`.
- **Copy (`0x788`).**
  - **Source.** It reads 128 samples (or 64) from the ring. It starts at a read index 0x80 behind port halfword `+0x11e`, wrapping at 512.
  - **Scaling.** It shifts each sample left by 9 bits.
  - **Destination.** It writes them to `*(port + 0x28)`, the FFT input (`0x800012dc` or `0x80010828`).
- **Receive mode.** The low nibble of the state entry's word 7 (`+0x1c`, sign-extended) selects what `0x143f8` does with the samples:

| Mode | States | Receive processing |
| --- | --- | --- |
| 0 | 13: the quiet states (`C_QUIET*`, `QIET*HS`, `CREVERB1`) | copy and FFT |
| 1 | 5: `C_TONES`, `C_DPSK`, `C_GHSEND`, `FR_ABORT`, `PARAMMEA` | copy and FFT |
| 2 | 50: `REVERB3D` onward, through `SHOWTIME` | copy and FFT |
| 3 | 29: `C_ACTX`, `REVEILLE`, `C_ECT*`, `REVERB2*`, `REVB_RAE`–`RAK`, `REVERB5D`–`5G` and others | none: `0x141c0` is not called |
| 4 | `REVERB3B` only | `0x600` first subtracts 64 or 128 16-bit values, the `C_ECTB` average at the start of `*(port + 0xd0)`, from the ring samples in place, then copy and FFT |
| 5 | none in this table | `0x1c7c0` instead of `0x141c0` |

  Modes 0–2 take the same path through `0x141c0`, so they must differ somewhere after it, which hasn't been found.

**The `REVERB3B` reference.** The array that mode 4 subtracts is the first 64 or 128 halfwords of the detector block (`*(port + 0xd0)`). It is filled during `C_ECTB`, seven states earlier, so it looks like an echo estimate: the exchange's own transmit signal as it comes back on the receive side.

- **Count.** `0x141c0` passes 64 when the halfword at `port + 0x68` is set, otherwise 128 (`0x14288`–`0x142a0`). That flag is set to 1 whenever the line enters a new state (`0x14ea4`); where it is cleared hasn't been traced.
- **Per-symbol receive function.** Word 6 of a state entry (`+0x18`) is not only run on entry. `0x143f8` calls it on every symbol, after the receive routine, through `0x14b24`–`0x14b50`. The arguments:
  - `a4` = flags bits 4–7 ANDed with the state-entry flag at `port + 0x68`, so it is 1 on a state's first symbol when bit 4 is set;
  - `a6` = the detector block `*(port + 0xd0)`;
  - `b4` = the receiver block;
  - `b6` = `port + 0x100`;
  - `b8` = the receive routine's frame slot, normally the FFT buffer `*(port + 0x28)`.
- **The writer.** `C_ECTB`'s function `0x18300` points at the newest 128 samples in the DMA ring: write index `port + 0x11e` minus 0x80, wrapped at 512, in the ring at `*(port + 0xc8)`. It then calls `0x1c694` with the detector block as output and the block + `0x100` as 32-bit accumulators.
- **The averaging.** `0x1c694` keeps an exponential average with weight 1/32, `acc += ((x << 15) − acc + 16) >> 5`, and writes `(acc + 0x4000) >> 15` to the output halfword. When `a4` is set it skips loading the accumulator, which leaves `acc = x << 15`. So the first symbol seeds the average.
- **Timing.** `C_ECTB` lasts 480 symbols, so the average settles over roughly the last 100–150. Its receive mode is 3: no copy, no FFT, so the function reads the raw ring. Its transmit handler is `0x1774c`, so the exchange is sending while it listens. `REVERB3B`, the only mode-4 state, uses the same transmit handler.

`C_ECT` is a vendor-defined echo-canceller training signal in T1.413 (from memory, not checked against the standard). If the exchange repeats the same symbol in `C_ECTB` and `REVERB3B`, the subtraction removes the time-domain echo before the FFT. That relies on the transmit pattern being identical, which hasn't been confirmed. Two other things are unconfirmed:

- **Nothing in between overwrites it.** Traced: nothing does, apart from another line sharing the block; see [What `0x74dc` does with the block](#what-0x74dc-does-with-the-block) below.
- **Lines don't collide.** Four lines share one detector block, so two lines training at once would overwrite each other's reference.

#### What `0x74dc` does with the block

`0x74dc` is the per-symbol function of `REVERB2B`, `C_QUIET5` and `REVERB3A`, the states between `C_ECTB` and `REVERB3B` (and of `REVERB3C`). It uses the detector block only from `+0x100` up, so the 128-halfword reference at `+0x000`–`+0x0ff` survives. It does overwrite the 32-bit accumulators behind it, which `REVERB3B` doesn't need.

- **Pointers it sets up** (`0x7524`–`0x75a0`):
  - `b15[2]` = block + `0x700`;
  - `b15[3]` = block + `0x100`;
  - `b15[4]` = `*(port + 0x84)`, the averaged received symbol from `0x18290`/`0x182c8`.

  It runs a sub-state machine on the halfword at `port + 0x100`.
- **Callees that write the block:**

| Callee | Block argument | What it writes there |
| --- | --- | --- |
| `0x5430` | `+0x100` | 48 values, then a 64-point FFT. The values are a default table (`0x8000ab1c`, via the copy `0x24c`), or the averaged received symbol from `*(port + 0x84)`, read backwards and shifted left 14. The remaining words are zeroed. The FFT output starts at `+0x300`. `0x304` then writes from `+0x500`. The pointers are saved in line-state words 3, 4 and 6. |
| `0x52ac` | `+0x100` | The same with 96 values (default table `0x8000abdc`) and a 128-point FFT |
| `0x57f4` | `+0x100` and `+0x700` | A byte table from `+0x700` upward, and a 128-point FFT of the FFT buffer into `+0x100`. Its other stores go to the FFT buffer (`b12`), not the block. |

So in these states the block is workspace for frequency responses of 48- or 96-sample time-domain responses. That fits TEQ or channel estimation, but this is a reading of the data flow, not confirmed.

**The remaining callees.** None of them writes below block + `0x100` either.

- **Where the pointers come from.** `0x5430`, `0x52ac` and `0x57f4` leave their FFT results in line-state words 3, 4 and 6 (`port + 0x10c`, `+0x110`, `+0x118`). Those hold block + `0x100`, `0x300` or `0x500`. `0x71b8` and `0x63c8` get only these words, the FFT buffer and block + `0x700`.
- **Port data.** The port structures are filled in from the image's own data (8 ports, stride `0xec8`, from `0x80001adc` and `0x80011028`). That data shows `*(port + 0x84)` and `*(port + 0x98)` are per-line buffers inside each port: `port + 0xd94` and `port + 0x8d4`. The shared block appears only at `port + 0xb0` and `+0xd0`.

| Routine | Writes |
| --- | --- |
| `0x71b8` | Zeroes 0x80 words from `*(port + 0x110)` (block + `0x500`). Then an in-place loop there, FFTs between words 4 and 6, and in-place scaling with `0x304`. Also writes the pointer words at `port + 0x110`, `+0x118` and `+0x11c`. |
| `0x63c8` | Rewrites the first two words of `*(port + 0x10c)`, then writes in place over tones b7…b8 of that FFT result; the tone range comes from the 24-byte table at `0x8000ad94`, indexed by the sub-state-0 flag. It also writes halfwords into `*(port + 0x84)` (per line) and the line-state words at `port + 0x10c`, `+0x114` and `+0x120`. |
| `0x1b830` | Called only from `0x57f4`, on pairs of complex values in the FFT buffer. It copies them to its own stack and, through the divide helper `0x1b748`, writes a two-word result to the caller's stack slot. It never sees a block pointer. |
| `0x304`, `0x5c4`, `0x55b0` (shared helpers) | `0x304` shifts 0x80 words in place. `0x5c4` zeroes words at a masked index inside the buffer it is given, which clears tones in an FFT result. `0x55b0` finds a peak (`0x388`, `0x46c`) and returns it through a stack slot. |
| `0x7988` zero-fill | 0x60 words of `*(port + 0x98)`, the per-line buffer at `port + 0x8d4`, not the shared block |

So by static reading, the `C_ECTB` average reaches `REVERB3B` intact, as long as no other line on the same block runs these states in the meantime. This was traced by reading the code by hand, with no emulation, so it is subject to the usual risk of misreading the C62x pipeline.

**The other averaging functions.** The same per-symbol hook averages the received block in other states, using `0x1c640`, the 32-bit-input version (output `>> 8`):

| State | Function | Input | Output | Accumulator |
| --- | --- | --- | --- | --- |
| `CQUIET4E`, `REVERB3I`, `REVERB4C` | `0x18290` | FFT buffer (`b8`), 128 words | `*(port + 0x84)` | output + `0x440` |
| `REVERB3B` | `0x182c8` | FFT buffer (`b8`), 128 words | `*(port + 0x84)` | `*(receiver block + 0x18)` |

`CQUIET4E` is a quiet state, so its average is probably a noise reference; the `REVERB` ones average the received reverb symbol.

### The receive FFT

The FFT runs inside the INT5 symbol interrupt (see [The receive data path](#the-receive-data-path)). The per-line routine `0x143f8` calls the receive routine and then the state's entry function.

**Receive routine `0x141c0`.** `0x143f8` calls it at `0x14a64` with the port structure, a mode in `b4` (1, 2 or 4), the DMA ring in `b6`, and a pointer to a slot in its own frame (`b15 + 0xc`).

1. It copies the newest 0x80 (or 0x40) samples from the DMA ring into `*(port + 0x28)` with `0x788`, or runs `0x600` on the other path.
2. It calls the FFT driver `0x1cae0` (`0x14344`, or `0x143a4` on the other path). The input is `*(port + 0x28)`, a per-line-group sample buffer at `0x800012dc` or `0x80010828`, and the output starts `0x200` bytes later. `b6` is log2 N: 6 for 64 points, the 32 upstream tones of Annex A, or 7 for 128 points.
3. It stores the driver's result into the frame slot (`0x14374`/`0x143cc`).

**FFT driver `0x1cae0` and passes `0x19aa0`.**

- The driver calls `0x19aa0` (log2 N + 1) / 2 times, alternating buffers with a ping-pong flag. So the FFT is radix-4, with a radix-2 pass when log2 N is odd.
- `0x19aa0` is hand-written assembly. It saves every register on two stacks, uses circular addressing (AMR), and picks a twiddle descriptor from `0x80000498`. Its butterflies are complex multiplies built from Q15 partial products: `smpyh`, `smpylh` and `smpyhl`, plus `mpyus`/`mpyluhs` for 32 × 16-bit precision.
- **Twiddle tables.** The descriptor at `0x80000498` (`0x800004b8` for the other line group) points to interleaved Q15 (sin, cos) tables: `0x80000800` (N = 64, sin(2πk/64) = 0, 3212, 6393, 9512, …) and `0x80000958` (N = 128). The remaining pointers (`0x80000900`, `0x80000940`, `0x800009e1`, …) are probably bit-reversal and stage tables; they were not checked.
- The output is 8 bytes per bin (32-bit re and im), which is the stride `0xc8a8` uses.

**Hand-off to the detector.** The dispatcher loads the frame slot into `b8` (`0x14b44`) before calling the entry function. Both detectors move it into `b6` in the delay slots of their call to `0xc8a8` (`MV b8, b6` at `0xd5a8` in `C_T1ACT` and `0xcbe8` in `C_TONES`). Inside `0xc8a8`, `b6` becomes the per-tone base (`MV b6, a13` at `0xc90c`), and the accumulate loop reads bin k at base + 8k. So the chain from samples to `P` is:

samples → `0x141c0` → FFT `0x1cae0`/`0x19aa0` → bins → `0xc8a8` coherent sums → |sum|² → `0xd548` 32-symbol average → `P` → `LUP`.

**Other energy routines.** Two other energy routines are separate from this path:

- `0x504` sums squares of signed 16-bit samples for the later REVERB gain controller. See the gain trace below.
- `0x5684` is a sliding-window energy over a circular sample buffer: it adds each new sample's square and subtracts the oldest. It is a time-domain signal detector.

`0x17514` (state `PARAMEAS`, a diagnostic mode with `TxREVERB`, `TxMEDLEY`, `PARAMTST` and `LOOPBACK`) computes the same per-tone |X|² for 64 tones and keeps 64-bit totals and per-tone peaks. It is not the activation path.

### Disassembler note

Capstone 5.0.7's TMS320C64x decoder ignores the `y` bit (bit 7) of basic-format loads and stores. It prints every one as `.D1` with A-side base and offset registers, so `stw b10, *b15--[4]` came out as `*a15--[4]`. That affected 4105 of 7474 such instructions in `dmt8a4co.stm`. `ti_stm.py` now corrects the unit and the memory operand (`_fix_d_unit`). Notes written before the fix were rechecked for the detector path. The block assignment in [The tone accumulator](#the-tone-accumulator) changed as a result: the sums and powers are in the detector block, not the receiver block.

### Gain during activation and REVERB

In the 14-POTS 3 50 0 image the **activation gain starts at 18 dB**.
The state records are 32 bytes each, with a routine pointer at +24.

- `C_ACTMON` and `C_ACTadi` enter `0xdc88`. Substate zero branches at
  `0xdd78` to `0xdfac`. Its delay slots load 18 into a4 and 3 into a0.
  The routine calls `0x80e4` with 18 and saves 3 in receiver halfword 9.
  At `0xdfbc`–`0xdfe4` it loads that index, multiplies by six and
  writes line-state byte +5. The line pointer comes from b6 via b12.
- `C_T1ACT` at `0xd548` keeps b6 in a12. For substate 3 the branch at
  `0xd654` tests tone-8 power **strictly above** `0x9c4000`.
  The strong branch calls `0x80e4` with zero and clears byte +5 at
  `0xd93c`. A weaker tone leaves the byte alone. The loop estimator
  reads this signed byte at `0x9f9c`. Its value describes the requested
  gain before board compensation. The setter adds 0 or 5 from
  `0x8000aa78` and limits the device setting to 42.
- `CQUIET3A` runs the loop estimator before `CREVERB1` and `CQUIET4B`
  call `0xbd78` (pointers at `0x80018140` and `0x80018180`). This
  later controller starts at 6 dB. It sums four 128-sample energies,
  computes `step = ((0x2700 - log2q8(energy)) * 3) >> 8` and normally
  requests `clamp(gain + step - 17, 0, 37)`. The setter call at
  `0xc310` and byte store at `0xc328` are gated by b13.

Run `python3 -m tools.nokia_d50.activation capture.s16le --gain 18`
on aligned, fixed-gain, signed little-endian mono PCM. Use `--size 128`
for the longer transform. The first block reports the substate-3 decision
separately. Supply the actual gain for the measured interval, splitting
captures at gain changes. The tool cannot model a new analog gain from
samples already acquired. It uses a normalized single-bin DFT, one block
per measurement, zero initial average and the firmware's integer power,
smoothing and length formulas. The FFT scaling, hardware settling,
neighbour-tone checks and activation timing remain unverified. A length
estimate alone does not confirm activation.

### Provenance limits

The archive's install scripts load from an FTP path `/Speedlink/` and call the card a "Hitchhiker card", which is evidence of the product line's internal naming only. No archive here is tied to Telecom New Zealand's V3 or V5 cards; see [Early ADSL in New Zealand](../../docs/xdsl/new-zealand-adsl.md#nokia-d50-exchange-firmware).

### M1122 upstream PCM experiment

With Unicorn and the archived 2230 image, run

```sh
python3 -m tools.nokia_d50.m1122 "$NOKIA_ROM_DIR/Gx1x2230.R04"
```

The detector receives the same upstream samples as the simulated central
receiver, after 387 samples of delay, gain −0.7 and noise σ = 0.002.
It sees no transmitter labels or decoded messages. The M1122 ROM supplies
message and framing operations. The G.hs bench generates startup timing
and waveforms. The D50 model alone triggers C-TONES in this experiment.
While waiting for the request, the central modem ignores its usual
request classification. Its receiver continues tracking the waveform
and handles subsequent events and messages.

The A43 signal fits below bin 32. Taking every fourth sample of a 256-point
period gives a 64-point period at 276 kHz. This simple sampling also folds
wideband noise into the band. The assumed ADC scale is 8192 counts per
unit. The same reference DFT and integer power calculation as the tone-8
experiment apply. Neither ADC nor FFT scaling is calibrated to hardware.

The monitor tries the three centre settings from `0x156a0` in parallel.
It models the `R-TONE1` test at `0xcca4`–`0xcd2c` as nine consecutive
blocks with power above 10000 and power shifted right two bits greater
than the summed powers two bins either side. The latter models detector
words 30/31 from `0xcb68`–`0xcb84`. Bin 8 uses the same test as a
comparison only. The model combines those energy tests with a bench timing rule.
Three tone-17 phase reversals about 16 ms apart trigger C-TONES.
The monitor also records 50 ms of quiet and the return of all three
carriers. These latter observations do not drive the exchange.

| Observation on R04 | End of observation from bench start |
| --- | ---: |
| Bins 9, 17 and 25 each pass nine blocks | 2.319 ms |
| Three reversals, each interval 69 blocks | 50.551 ms |
| 50 ms quiet | 158.609 ms |
| All three bins pass again during R-TONE1 | 174.377 ms |
| Bin 8 passes nine blocks | Never |

The R04 bench selected G.dmt Annex A (R-ACK2 and ATM), received
ACK1 at 1446 ms and completed remote cleardown at 1553 ms.
Suppressing the normal receiver's request event still allows negotiation.
Muting only the D50 input leaves the central modem in `wait_request`.

To continue into M1122 training with this trigger, run

```sh
python3 -m tools.nokia.training "$NOKIA_ROM_DIR/Gx1x2230.R04" --d50-activation --native-dispatch --rms-pilot
```

Both endpoints reached simulated SHOWTIME at 7616/512 kbit/s under
strict validation with the [sender correction](../nokia/README.md#strict-validation-with-a-corrected-sender).
Omitting `--rms-pilot` leaves the firmware reply unchanged. G.hs still
completes but training stops after R-B&G (pilot gain 483, RMS data gain 528).
The central endpoint after activation is the Python bench. This experiment
does not run the full D50 DSP or establish interoperability over copper.

### Running the 14-POTS activation firmware

With Capstone 5 and the Nokia bench dependencies installed, supply local images.

```sh
python3 -m tools.nokia_d50.dsp_probe /path/to/dmt8a4co.stm --rom /path/to/Gx1x2230.R04
D50_STM=/path/to/dmt8a4co.stm python3 -m unittest tools.nokia_d50.test_dsp_probe
```

For replay, replace the ROM option with `--pcm upstream.f32` (mono float32 little-endian, 1.104 MHz, whole 256-sample blocks). Events record the one-based block and either firmware log bytes or the old state, new state and A4 return value.

The probe interprets C62x packets for setup and accumulation at 0xc8a8, activation at 0xcb8c and confirmation at 0xc360. It enters those routines directly with zeroed working memory, centre 17 and a synthetic tick per block. The bench supplies the upstream startup waveform and a 64-point DFT with assumed scaling. Word fill and logging are hooked and gain writes have no analogue effect. The runner depends on this specific image and Capstone text format. It does not boot the board.

On the simulated line (gain −0.7, noise 0.002, reverse gain 0.8, reverse delay 511 samples), phase events occurred at blocks 72, 141, 210 and 279. The last returned 2 and advanced state 5 to 6, triggering bench C-TONES. The detector continued through WAIT-RT1 and R-TONE1 at blocks 745 and 813. The bench handled subsequent G.hs states and negotiated G.dmt Annex A with the M1122 message firmware.

The ROM run also executes the transmit handler from C_TONES record
`0x80017da8` at offset +16. Each block runs `0x151e0` and its fill loop
(`0x294`, `0x200`). The 512-byte buffer contains 253 words of `0xc0c0`
and `0xc000` at indices 40, 56 and 64. The probe skips board setup
at `0x7aa0` and captures the arguments to `0x9ba8` (1, 0x1a96).
It interprets the changed words as enabled carriers and the signed
second argument as a common phase polarity, using bench amplitude
and cosine phase. The actual hardware conversion to PCM is unverified.

The R04 bench received 607 blocks of C-TONES. It stopped requesting
at 122 ms and sent R-TONE1 at 186 ms. Adding `--mute-tones` leaves the
handler running but silences its output. The D50 logged RTREQRST and
the transaction timed out. Startup detection on the remote side is
the PCM model. The M1122 ROM participates in message negotiation.

### Firmware G.hs DBPSK transmission

The ROM run continues from C-TONES into the 14-POTS modulator at
`0x15588`. Its serialiser at `0x15490` initialises the idle GALF
(`0x81`), holds the initial phase for eight grid periods, then takes
each octet low bit first. A set bit negates the signed phase word at
`0x1565c` once per eight periods. The same carrier writer at `0x151e0`
runs every period. The probe converts its output to PCM as above.

The bench schedules the switch from GALF to FLAG and transfers framed
octets through the DSP byte queue at octet boundaries. The firmware controls
bit timing and phase for the full downstream exchange. The M1122 side
uses the bench receiver for startup and its ROM for message handling.

On R04, C-GALF1 began at 205 ms, R-FLAG1 at 235 ms and C-FLAG1 at
261 ms. The remote queued CLR at 294 ms, received CL at 962 ms and
ACK1 at 1437 ms, and completed cleardown at 1544 ms with G.dmt Annex A
selected. The modulator ran for 5768 periods (8 initial periods and
90 octets of 64 periods each). The firmware tests compare the phase
against known bit patterns and check recognition with phase held fixed.

### Firmware G.hs frame builder

The ROM run passes each central message payload to `0x15290` with its
length in A4, writable input in B4, output workspace in A6 and queue
state in B6. The routine initialises a 16-bit accumulator to 0xffff,
calls `0x1a708` for every byte, complements the result and appends it
low byte first. It escapes 0x7d and 0x7e in both payload and checksum.
The queue starts at A6 + 80 with length at B6 + 12 and cursor at B6 + 14.
The probe uses a separate staging queue so framing cannot overwrite
the octet currently being serialised. The bench adds three opening and
two closing flags and still chooses the message contents and timing.

On the R04 PCM run the DSP appended bytes `87 6b` to CL and `5f 8b`
to ACK1. The M1122 accepted both and selected G.dmt Annex A. The ROM
run prints both input and escaped output in hex. The opt-in tests
compare the firmware output with the reference codec including every
single-byte payload, escaped data and a 255-byte run of flags.

### D50 ARM negotiation with the M1122 ROM

Use the matching 10-OAM image and Unicorn to replace the central Python
message transaction. Without `--oam` the probe retains the Python transaction.

```sh
python3 -m tools.nokia_d50.dsp_probe /path/to/dmt8a4co.stm --oam /path/to/dmt8a4oa.stm --rom /path/to/Gx1x2230.R04
D50_OAM=/path/to/dmt8a4oa.stm python3 -m unittest tools.nokia_d50.test_oam_ghs
```

The ARM image loads at 0x100400 after the 32-byte header. The probe
initialises line zero with 0x10de14, copies each FCS-checked segment
into line + 0x3d4 and follows the call pair at 0x1077f4 and 0x107800.
The parser at 0x10de78 feeds the state machine at 0x10e54c. Its sender
at 0x10e914 constructs replies in line + 0x424. The probe intercepts
the board command at 0x10915c and passes the exact payload to 14-POTS
for framing and modulation. The two sides exchange PCM through the bench.

| Line config +0x88 | CL bytes | M1122 receives CL | M1122 receives ACK1 | Remote cleardown |
| --- | ---: | ---: | ---: | ---: |
| 4 (default probe profile) | 28 | 1155 ms | 1630 ms | 1737 ms |
| 0 (`--profile 0`) | 29 | 1170 ms | 1645 ms | 1752 ms |

Both runs selected G.dmt Annex A, R-ACK2 and ATM. The ARM state byte at
line + 0x38d moved from 0 to 3 on CLR, back to 0 on ACK1, then to 13 on
MS. Supplying MS first in an isolated test yielded 37 01 instead of ACK1.
The reporting adapter reads the G.dmt selection from line + 0x44d and
+ 0x450. It only supports the Annex A bench.

This enters firmware routines directly. Uninitialised RAM, including
vendor configuration, starts at zero. The profiles are test inputs, not
known factory settings. Logging and DSP register I/O are stubbed. The
bench supplies startup scheduling, M1122 demodulation, frame boundaries,
board transport and cleardown timing. This test ends before DSL training.

### Original upstream DBPSK demodulator

The ROM command above now switches the central receiver to 14-POTS
`0x156f0` when C-GALF1 begins. The upstream PCM after delay, gain and
noise is sampled one point in four for a 64-point reference DFT. The
probe supplies the complex bin for tone 17, with A4 set on the first
call, B4 pointing to persistent receiver state, A6 holding the tone
number and B6 pointing to the FFT array. A4 returns −1 or an aligned
octet. The normal bench DBPSK receiver is bypassed from this point.
The ROM run now uses the DSP frame parser described below.

The timing loop at `0x15a60` clears a metric in parallel with reading
it. All packet operands must see memory before that store. Immediate
stores originally caused a one-bit slip after CLR on the noisy R04 run.

With profile 4 the firmware ran 6609 receive periods. The ARM received
CLR at 636 ms, ACK1 at 1289 ms and MS at 1497 ms. Two consecutive GALFs
triggered cleardown at 1660 ms and the remote finished at 1737 ms.
The raw RX trace includes idle flags and unframed decisions in the
noise after the remote stops transmitting. Only validated segments
reach the ARM. This run covers G.hs through cleardown.

### Native receive parser and ARM handoff

With both ROMs supplied, the probe enters C_DPSK at `0x15bc4` on each
grid period from C-GALF1. It calls `0x156f0` itself, recognises flags,
removes octet escapes and runs `0x1a708` over the payload and both FCS
bytes. The comparison at `0x160d8` checks for residue `0xf0b8`.
The bench still uses flag and GALF observations for startup and cleardown.

The DSP's `0x1ca00` posts eight-byte events in a 16-slot ring at port
+0x35c. The probe drains the ring in Python and dispatches event 15
using the firmware length. The ARM runs from `0x1077c0` to `0x107e68`.
Its own word readers fetch the pointer at port +0x2a8 and copy the
payload to line +0x3d4 through an emulated host port at `0x800000`.
The adapter compares that copy with DSP memory. The Python frame
decoder is bypassed on this path. The full board interrupt dispatcher
and the reverse ARM command transport are still modelled.

In the R04 exchange, event 15 delivered CLR (16 bytes), ACK1 (2) and
MS (7), each with residue `0xf0b8`. In a separate PCM test changing
ACK1's first FCS octet from 5f to 5e produced residue `0xe960`. The
DSP substituted the error byte f0 and the ARM emitted 20 01. Another
test sends an escaped frame immediately after the corrupt one and
verifies that the parser recovers.

```sh
D50_STM=/path/to/dmt8a4co.stm D50_OAM=/path/to/dmt8a4oa.stm python3 -m unittest tools.nokia_d50.test_dsp_probe tools.nokia_d50.test_oam_ghs
```

### Hybrid G.dmt training from the same G.hs session

```sh
python3 -m tools.nokia_d50.dsp_probe /path/to/dmt8a4co.stm --oam /path/to/dmt8a4oa.stm --rom /path/to/Gx1x2230.R04 --training
```

The probe keeps the M1122 session after G.hs cleardown and enables
native M1122 training dispatch. On the central side the bench clocks
the D50 transmit routine at 0x1774c for C-REVERB1, 2, 3 and C-SEGUE1
(512, 1536, 1024 and 10 periods). It uses the first table record for
each stage, including its selector at +22. The 0x1bf04 helper writes
a 256-halfword device buffer. Each stage produced one buffer, with
zero returned on subsequent calls to retain the previous settings.
The mode-2 control argument was +4813 for REVERB and −4813 for SEGUE.

The device interpretation is experimental. Nonzero entries enable
standard downstream PRD at equal level, with tone 64 supplied separately
as a fixed pilot. This produces tones 24–255. Individual code values,
the actual device IFFT and analogue filtering are unverified. The
bench computes power cutback (nPCB 4 here). The D50 gain controller at
0xbd78 sees 512 upstream windows decimated by four to 128 samples at
8192 units per full scale at 6 dB. It requested 26 dB at window 19.
That gain feeds its own simulated ADC only. The bench still handles
timing, other receiver decisions, later training messages and data.
This is not a boot of the complete D50 training state machine.

| Extra option | R04 result with strict validation |
| --- | --- |
| none | Native acquisition passed. R-B&G pilot gain 483 failed against RMS 528. |
| `--rms-pilot` | Sender corrected to 528 before R-CRC5. SHOWTIME at 7616/512 kbit/s, 256 AAL5 payload bytes verified each way and three superframes per direction without CRC errors. |
| `--mute-reverb1` | M1122 failed to acquire C-REVERB1 during R-REVERB1. |

### C-RATES1 and C-MSG1 transmission

The same `--training` command now runs three more state records.
The bench packs four rate options and the six C-MSG1 bytes. It sets
the payload pointer at port +0x44 and the byte count at line +0x1c.
The firmware generates the wire bits, including both CRCs.

| State | Record | Routine | Output |
| --- | --- | --- | --- |
| CRATES1A | 0x80018428 | 0xfb00 | 32 alternating bits, four 55 bytes |
| CRATES1B | 0x80018448 | 0x1a894 | 120 bytes plus C-CRC1 |
| C_MSGS1 | 0x80018468 | 0x1a894 | 6 bytes plus C-CRC2 |

The DSP calls 0x1a708 once per data byte and emits each bit least
significant first. Each of the 1072 symbols uses its own buffer and
signed mode-2 control word. The board model above supplies the PRD
mapping, IFFT and cyclic prefix. The default R04 run produced CRC
bytes `12 0c` and `47 d1` in transmission order. The M1122 accepted
both messages. With `--rms-pilot`, the hybrid link reached SHOWTIME
at 7616/512 kbit/s and verified a 256-byte AAL5 packet each way.
Without that correction strict validation stopped at R-B&G as above.

Adding either `--corrupt C-RATES1` or `--corrupt C-MSG1` flips the
first payload symbol on the simulated line while leaving the DSP
checksum untouched. Each separate run triggered the M1122 firmware
CRC rejection before rate exchange.

### C-MEDLEY

With `--training` the bench calls the CMEDLEYA transmit entry
(`0x80018488 + 16` points to `0xfb9c`) for all 16384 symbols.
It assumes a short loop, a 223-tone span (line +12), a ceiling of 255
(port +0x2a1) and an all-ones carrier bitmap (pointer at port +0x2c8).
The first call programs mode 3, gain 4813 and 223 nonzero entries
across tones 32–255 excluding pilot 64. Later calls return zero and
the device retains that configuration. The bench supplies timing,
continuous PRD, the fixed pilot, IFFT and prefix. It treats nonzero
device words as equal-amplitude carriers and skips the hardware
helper at 0x98ec. The DSP test also clears bitmap bit 80 and checks
that tone 80 disappears from the PCM while 81 remains.

R04 measured 512 symbols and selected option 1 in both rate exchanges.
Strict validation rejected the uncorrected R-B&G pilot (483 versus
528). With `--rms-pilot` both ends reached SHOWTIME at 7616/512 kbit/s,
with three error-free superframes and 256 verified AAL5 bytes each way.

### R-MEDLEY and initial upstream bit allocation

The same `--training` run now sends the first 4096 aligned R-MEDLEY
symbols to the CMEDLEYI receive handler (record 0x80018588, entry
0x11360). The bench supplies the FFT and corrects the window phase.
It scales coefficients by 2^19, rounds and saturates to signed 16 bits,
then shifts left eight bits for the DSP input. This scaling and the
choice of window start are bench assumptions.

The handler calls 0x1c860 with the firmware PRU table at 0x80009298.
The detector block at +0x100 holds complex sums of the received tones
multiplied by the conjugate reference. At +0x200 it holds 64-bit sums
of squared magnitudes. For n symbols the bench computes signal power
as squared correlation magnitude divided by 4n² and noise power as
energy divided by 2n less signal power, before undoing the FFT scale.

The bench converts SNR and the coding gap plus margin to Q8 log2
units and calls 0x11580 directly using the calling convention observed
at 0x11da4. It supplies Annex A tones 7–31 and the R-MSG1 bit limit.
The DSP's bit bytes at offset 1 of each four-byte row determine the
C-MSG2 capacity and the starting C-B&G allocation. Rate selection,
trimming to the exact payload plus trellis overhead, unity fine gains
and message packing remain in the bench. The intermediate SNR and
margin control states are not running.

R04 produced 9 bits on each of tones 7–29 and zero elsewhere, or
207 coded bits per symbol before trimming. The previous bench estimate
was 184 with a shorter measurement window and different rounding.
Both runs selected 7616/512 kbit/s. With `--rms-pilot` both ends reached
SHOWTIME and verified 256 AAL5 bytes each way with no CRC errors in
three superframes per direction. Without it the strict R-B&G pilot
check still rejected 483 versus 528.

### Firmware SNR, margin and C-B&G

The full 4096-symbol run now supersedes the initial allocation experiment
above. CMEDLEYJ (0x101d4) consumes the correlation and energy buffers
in four groups of eight, using 0x1b6e8 for the fixed-point logarithms.
The bench still derives total power for attenuation. Short diagnostic
windows retain the floating-point SNR calculation.

The bench selects the rate option, supplies the coding gap, target
margin and payload size, and enters 0x126a8 at iteration zero after
the option scan. The firmware calls 0x11580 and can adjust individual
bits at 0x123c4. The next handler, 0xece8, calculates fine gains and
writes the 31 little-endian C-B&G words. The bench transmits these
62 bytes directly with C-CRC5. It assumes gain scale index zero and
the ordinary R04 vendor path. The synthetic regression exercises
individual bit adjustments as well as a known 30 dB input.

The M1122's existing mapper plan must also reach the DSP through the
bitmap at port +0x2cc. Without it the first run loaded tone 30 and
the Nokia runtime mapper check failed. With tones 7–29 enabled,
the margin handler completed in two calls and fine gains in five.
Each of the 23 carriers took eight bits, with Q3.9 gains 505–518.
The resulting 184 coded bits include 16 trellis overhead bits.
With `--training --rms-pilot`, strict validation reached 7616/512
kbit/s SHOWTIME, three superframes per direction without CRC errors
and 256 verified AAL5 bytes each way. With `--training` alone the
same C-B&G was produced but R-B&G still failed the pilot check.

### D50 rate selection and final messages

The live `--training` path now starts 0x126a8 with its entry flag set.
The bench supplies the four C-RATES-RA offers it already sent, framing
mode, coding flag, bit limit, margin policy and the M1122 carrier plan.
The DSP scans the 30-byte records from iteration −4. It uses 0x11804
and 0x11500 to evaluate the offering and framing, then runs its margin
and gain handlers. The bench checks the DSP target against the selected
option after selection. A synthetic regression makes the first option
too large and checks that the DSP selects option 2 and emits 0x12
for downstream option 1.

0xea34 builds C-MSG2 using the line measurements and 0xe878 consumes
the checked R-RATES2 byte and builds C-RATES2. The probe skips the
notification at 0x18a0. Records 0x80018968, 0x80018988 and 0x800189a8
call 0x1a760 to emit 6, 3 and 64 symbols including the DSP's CRCs.
The bench checks the two mode-1 banks at tones 43 and 91 for agreement
and renders their sign bits with its usual pilot, IFFT and prefix.

The R04 run selected option 1 both ways. C-MSG2 with CRC was
`e6 00 06 cc a0 a7` and C-RATES2 with CRC was `11 08 01`. The DSP
reported Bmax 230, margin 6 dB and attenuation 25.5 dB. The previous
bench estimate was 3.27 dB. The scale of the ADC energy and gain
inputs to 0xe060 remains uncalibrated. No attenuation override was
applied. Strict validation with `--rms-pilot` reached 7616/512 kbit/s,
verified 256 AAL5 bytes each way and checked three superframes each
way without CRC errors. Without the correction the exchange stopped
at R-B&G (483 versus 528).

### D50 R-B&G reception with the original M1122 pilot

Add `--training --native-rbg` to the ROM/OAM probe command, leaving
`--rms-pilot` off. The bench finds R-SEGUE4, supplies the 512 timed
FFT windows and equalizes the two upstream banks. The probe stages
these complex values with a unity channel reference. REVERB5C
(0x1ab90) calls 0x1c700 for tones 10–13 and 20–23 and 0x1a9cc for
the two CRCs and backup selection. The separate 0x17b14 signal
monitor is stubbed to zero. The regression corrupts one bank and
checks byte-exact recovery, then corrupts both and gets status 3.

REVERB5D (0xe4b8) expands 32 rows per call, finishing on call eight.
The hardware upload at 0x8078 is stubbed. The bench compares all
255 bit counts with the received table and checks payload size,
constellation limits and valid gains. The firmware computes a separate
sync gain from loaded tones at offset 18 of the block pointed to by
port +4. The bench checks that result against RMS within one Q3.9
unit and uses it for downstream sync symbols. It keeps the received
pilot gain for data symbols. This models the board output, which
has not been measured on hardware.

R04 sent 483 unchanged. R-CRC5 passed (status 0), the DSP calculated
528 for sync and the hybrid link reached 7616/512 kbit/s SHOWTIME.
Both directions verified 256 AAL5 bytes and three superframes without
CRC errors. The control run with only `--training` still rejected
483 against 528. The firmware result demonstrates interoperability
in this model and does not establish strict pilot equality.

### Final SEGUE and SHOWTIME entry

Run the same `--training --native-rbg` exchange without `--rms-pilot`.
The bench clocks the last training records and assumes zero extra
hardware delay. The REVERB5I/C-SEGUE3 timer at 0xe0a8 starts the
transition and returns completion after ten calls in C-SEGUE3.
The DSP writer at 0x1774c requests mode 2, gain −4813. The bench
renders the prefixed PCM using the returned mask. The M1122 must
observe all ten reversals before sending R-SEGUE5.

On entry to RSEGUE5A, 0x18360 selects mode 4. The probe stages the
packed R-B&G pilot word at A10 + 0x11e in its split context. With
gain 483 the control word was 4540 (4813 × 483 shifted right nine).
The bench continues to synthesize data with the negotiated table.
Register services 0x9470, 0x9660 and 0x95a4 are stubbed.

The bench supplies equalized FFT windows, a linked list of loaded
upstream tones in ascending order and a matching REVERB reference.
The original 0x181c0 handler calls 0x17b14 on each window here.
The earlier R-B&G monitor stub applies only inside 0x1ab90.
In RSEGUE5A the fourth window returned 1. In RSEGUE5B all nine
remaining windows returned 0 as required. A premature return to
REVERB and silence both produced status 3 in separate tests.

On the first upstream data symbol, the probe executes the SHOWTIME
receive entry 0x18710. It requires a normal return and an increment
of the line counter at +8 before reporting C-SHOWTIME. This tests
the entry path only. The bench supplies scratch buffers, framing,
and subsequent central data processing. R04 reached 7616/512 kbit/s
and verified 256 AAL5 bytes and three CRC-clean superframes each way.

### Continuous SHOWTIME handlers

For the sustained R04 test, append
`--training --native-rbg --superframes 64 --bulk` to the ROM/OAM
probe command. Leave `--rms-pilot` off. The default run retains three
superframes and one 256-byte AAL5 packet each way. Bulk mode queues
numbered 256-byte packets for the 7616/512 kbit/s profile, leaving
room for cell synchronization and interleaver delay.

The probe now clocks 0x18360 and 0x18710 for every downstream and
upstream symbol respectively, checking the DSP's 68 data / 1 sync
phase against the line schedule. The mode-4 entry is the first TX
data call. The TX handler maintains the frame counter and services
pending changes. For the initial table the board model uses the
mantissas and packed exponents written by 0xe4b8, normalized against
the firmware 4-QAM coefficient. The data pilot retains its negotiated
gain. No bit swaps were requested in this test.

Upstream, the bench FFT and channel equalizer feed 0x1c420 with
signed fixed-point values (4096 units per amplitude, shifted left
eight bits). The DSP starts with unity coefficients and its complex
output at port pointer +76, scaled by 1/256, feeds the trellis decoder.
Sync symbols use the REVERB scaling and the firmware sync path.
The bench also checks sync independently. Framing, trellis coding,
the mapper hardware model, ATM/AAL5 and CRC accounting remain outside
the D50 DSP. This is a routine-level run on the simulated line.

The 64-superframe run clocked 4430 TX and 4416 RX symbols including
the TX lead. It verified 2976 downstream and 186 upstream packets
(761856 and 47616 bytes), in order and byte for byte. The deframers
reported 63 CRC checks each way, zero CRC errors, zero corrected or
uncorrectable codewords, zero HEC errors and zero AAL5 errors.

### D50 framing setup at 0x139cc

With `--training --native-rbg --superframes 64 --bulk`, the probe now
runs 0x139cc before data mode. The adapter supplies the four C-RATES-RA
records at port + 0x5f8, zero-based upstream and downstream selections
at +0x690 and +0x6a8, and negotiated trellis and mode at +0x69b and
+0x6a0. The board descriptor and completion mailbox are simulated.
The DSP writes 2 to the mailbox after returning from 0x132a4.

The adapter reads the record pointed to by port + 0x2b4. For this
mode-3 interleaved AS0/LS0 profile with S=1, the following word
indices drive the bench framer and deframer. Each layout must agree
with the corresponding negotiated option before the transfer starts.

| Field | Downstream word | Value | Upstream word | Value |
| --- | ---: | ---: | ---: | ---: |
| Mux bytes including sync | 19 | 239 | 37 | 17 |
| RS parity bytes | 14 | 16 | 32 | 4 |
| Encoded bytes | 20 | 255 | 38 | 21 |
| Interleave depth | 17 | 32 | 35 | 8 |
| Trellis enabled | 21 | 1 | 39 | 1 |

The 64-superframe repeat matched the byte counts and zero-error
results above. In a separate eight-superframe control, a temporary
bench hook inverted the first populated CRC byte in each transmitter
before scrambling and FEC. Each receiver flagged exactly one of seven
checks and all AAL5 payloads matched.

This establishes firmware configuration only. The bench still muxes
the bytes, runs the trellis codec and computes and checks CRC-8.
No per-frame D50 implementation of those operations was identified.

### SHOWTIME board command queue

On the native R-B&G path the DSP now executes 0x9ba8 in mode 4,
0x9660 and 0x95a4. Other transmit modes still use the argument hook.
The probe supplies a line-zero queue at 0x8001b100 through the pointer
at 0x80000704 and copies the mode table from 0x8000aa34. Each entry
after the four-byte header holds a 16-bit address and a 32-bit value
at offset four. The model checks command order and clears the count
after each batch.

TX entry writes C1, C2, C0, C3, 92 and 94 (hex). For the initial
table, the data pilot uses (C3 >> 4) / 4813. With the M1122 pilot
word 483 the DSP queued 72640, giving 4540 / 4813 after truncation.
RX entry writes 2B and 27. The probe requires 27 to be one before
accepting RX entry. Other writes are recorded without modeling their
electrical effects. The board and per-frame codec are still simulated.

The 64-superframe transfer repeated at 7616/512 kbit/s with all
761856 downstream and 47616 upstream bytes verified and 0/63 CRC
failures each way. The eight-superframe corruption control again
reported 1/7 failures each way.

### Line-zero framing DMA and CRC model

The native R-B&G run now calls 0x9330 after 0x139cc. This executes
the transfer builder called at 0x14d70. The harness schedules it and
provides an empty queue via 0x80000700. The DSP emits a five-word
descriptor with a count of 66 words, destination 0x0040015c, source
from port + 0x2b4 and control 0x03000051. The model snapshots the
source when it consumes the descriptor. Changes to DSP RAM alone
do not reprogram the peripheral.

For this interleaved mode-3 profile, the model reads TX/RX mode
at words 0/23, AS0/LS0 at 2/25 and S at 15/34, alongside the fields
listed above. Words 21/39 select the existing trellis codecs. The
negotiated options are an independent check on the latched values.
Remaining words are retained without assigning undocumented behavior.

Each D50 direction uses a streaming reflected CRC-8 accumulator
(0xb8). It clocks K-1 bytes on frame zero and K on frames 1–67,
using the programmed mux length K. CRC insertion and checking follow
the mode-3 sync slot. This is inferred hardware behavior. No separate
firmware-controlled CRC enable, polynomial or error counter register
has been verified. The peer continues to use the whole-superframe CRC.

With 64 superframes and bulk traffic, the D50 model completed 64 TX
and 63 RX CRC periods due to TX lead. Both receivers checked 63 CRCs
with no failures. All 761856 downstream and 47616 upstream bytes
matched. In the eight-superframe control, inverting the first populated
CRC byte at each transmitter produced exactly one failure in seven
checks in each direction, with every AAL5 packet intact.

### CRC status and original ARM counters

Use `--training --native-rbg --bulk --superframes 8 --crc-fault up`
with the R04 and OAM images. Substitute `down` or `both` to exercise
the D50 TX path. The fault changes the first populated CRC byte before
scrambling and FEC, leaving the bearer bytes intact.

* On TX the harness requests a single error by setting port byte +1
  (OAM name bCorruptCRC) to 4. The DSP block at 0x8860 writes that
  byte to 0x400174 and clears the request when bit 2 is set. The model
  interprets this as inversion of the next CRC. The exact electrical
  corruption pattern is unknown.
* On RX the modeled CRC comparator drives bit 7 of line-zero status
  0x4000a8 for an interleaved mismatch. The DSP block at 0x84d4
  extracts bits 5–7 and ORs them into byte 3 of the active indicator
  bank at port + 0x5cc or + 0x5dc. The harness now supplies separate
  strobes from the decoded upstream indicator bytes. The next bank
  switch publishes the completed bank at port + 0x5c8.
* ARM dispatch at 0x115e24 reads the bank index via HPI. The original
  0x116e3c handler increments 16-bit CONFIG + 0x348 (crc-i) for bit 7
  or +0x34a (crc-f) for bit 5, then acknowledges the bank via HPI.
  Counter names follow the 0x10999c diagnostic and its 0x11e838 table.
  The probe calls 0x107f6c once at run end to publish the interval at
  LINE + 0x8e0 and clear the working counts. These are ARM RAM
  counters. The harness does not copy bench counts into them.
  The RTOS queue submission at 0x106794 is captured, not delivered.

The clean 64-superframe run passed 63 checks per direction with zero
ARM errors. An upstream-only eight-superframe run gave one crc-i,
zero crc-f and an ARM event with argument 0xf00. A downstream-only
run gave one peer CRC error and zero D50 local CRC errors. Both short
runs verified 73728 downstream and 4608 upstream AAL5 bytes. The
separate D50_STM/D50_OAM test injects both status bits and checks
interval reset. The original alarm test used idle indicators and omitted the first
indicator word. The current runs below include that word.

### Far-end CRC feedback over SHOWTIME PCM

Repeat the eight-superframe bulk run with no fault, then with
`--crc-fault down`, `--crc-fault up` and `--crc-fault both`.
The M1122-side maintenance model sets active-low bit 8 on detection
of a downstream interleaved CRC failure. Its framer sends the three
indicator bytes in mux frames 1, 34 and 35. The D50 adapter takes
the bytes recovered by the upstream deframer before the bench decodes
their meaning. It replays the three strobes (4, 8, 16) at 0x4000a8
when a complete word is available. The first also carries local CRC
status. No downstream error count is passed to the D50.

The original DSP fills the alternating banks. The ARM handler at
0x116e3c saves the indicator word at LINE + 0x808. On the following
valid CRC it calls 0x1171dc, which counts active-low bits 8 and 10
at CONFIG + 0x344 and +0x346. The last word needs a later CRC to
be counted. An isolated firmware test also checks rejection when
that CRC fails.

| Injected CRC | Third upstream word | ARM febe-i | ARM crc-i |
| --- | --- | ---: | ---: |
| None | FF FF FF | 0 | 0 |
| Downstream | FF FE FF | 1 | 0 |
| Upstream | FF FF FF | 0 | 1 |
| Both | FF FE FF | 1 | 1 |

Each run verified 73728 downstream and 4608 upstream AAL5 bytes.
No queued ARM alarm messages were observed in these four runs.
The M1122-side CRC and indicator generation are modeled. The
D50 DSP and ARM indicator handling execute the original images.

### M1122 SACHEM overhead routing and FEBE

With `--training --native-rbg`, the M1122 R04 routines at 0xd014
(RX) and 0x10648 (TX) program the mode-3 overhead tables. The
descriptor offsets follow the constructors at 0xcf44 and 0x10574.

| Direction | Control | Three 16-bit registers | Interleaved-only values |
| --- | --- | --- | --- |
| RX | 0x612 | 0x61a, 0x61c, 0x61e | 0x3248, 0x7fff, 0x003a |
| TX | 0x502 | 0x51e, 0x520, 0x522 | 0x3248, 0x7fff, 0x003a |

The writes are observed. The selector meanings are inferred. Reading
0x3248 as five three-bit fields from the low end gives 0,1,1,1,3.
The model interprets the first field as CRC and the next three as
indicator slots 1, 34 and 35. It checks the complete program on
startup and reads the CRC and slot 34 selectors live. Only this
interleaved profile is supported.

The modeled comparator checks the previous downstream mux bytes
against the received CRC-8. A mismatch sets an internal latch until
the next upstream indicator word, where selector 1 sends active-low
IB8. No separate latch address has been identified. FEBE generation
remains independent of the statistics handler and snapshot 0x3f65c.

#### R04 statistics IRQ timing

The state transition at 0x2cbae writes state 9 before calling 0x2ce5c.
At 0x2ce70 it calls 0x159c8 with the object at interface +0x80.
The native indicator bench runs that part of the startup routine after
the final 50-tick timer, skipping the surrounding services. The isolated
setup trace saw just one SACHEM write, 0x0010 to mask 0x14a. The 8
passed to 0x11914 is stored in the subscription record at 0x11950.
There is no interval programmed by this registration. Shutdown at
0x2ceda calls 0x15e80 to remove the subscription.

The first 0x15a68 callback clears object +0x71 and returns before
reading the statistics bank. The bench injects that first interrupt
immediately after SHOWTIME. Later callbacks read 0x541a into +0x6c
and conditionally add it to +0x0e. The isolated test seeds 9 during
the inhibited callback, then supplies 0, 1, 0 and 5. The four reads
give a cumulative 6. This shows that the handler accepts batches.
It cannot establish how often hardware delivers them.

The adjacent call at 0x2ce7a starts the alarm monitor. Its timer
registration at 0x2b8bc passes 500 ticks and Thumb callback 0x2b8f5.
That monitor reads 0x542c and 0x542e. Its timer and the statistics
subscription are independent.

#### SpeedTouch Home hardware seconds

The strongest evidence for a **one-second statistics IRQ** comes from
the [Alcatel SpeedTouch Home 2.8.1 images](../../docs/LEGACY-ADSL-ARCHIVES.md).
Their SACHEM debug code counts each accepted callback as one hardware
second. The PM and BER reports have separate enables and counters.
Each enabled path increments its own count by one and passes the count
directly to a format string labelled `measured time = %u hardware s.`.
Both reporting thresholds initialize to 60. A 500 ms callback would
double the displayed time unless another layer divided the events.

The first expanded ADNT stream contains big-endian i960 instruction
words. See the [GNU i960 decoder](https://gnu.googlesource.com/binutils-gdb/%2B/refs/heads/msnyder-checkpoint-072509-branch/opcodes/i960-dis.c)
for the `addo` and compare-and-branch encodings.
Offsets below are file offsets. The callback and format pointers
in this trace use a bias of 0x117000 for GSV7 and GV8B and 0x517000 for
KHDS. GV8B and KHDS share the relevant code layout.

| Checkpoint | GSV7 | GV8B / KHDS |
| --- | --- | --- |
| Subscribe 0x148 bit 4, mode 8 (argument setup) | 0x567d4 | 0x65aa0 |
| Callback with initial inhibit | 0x567f0 | 0x65ac0 |
| CRC register literals 0x5418 / 0x541a | 0x56874 / 0x568a8 | 0x65b7c / 0x65bc8 |
| BER status base 0xc0c | 0x56c20 | 0x661ac |
| Call into report accumulator | 0x56d94 → 0x37360 | 0x66394 → 0x41b60 |
| PM increment / format pointer | 0x374a0 / 0x37538 | 0x41ca0 / 0x41d38 |
| BER increment / format pointer | 0x37888 / 0x37bc8 | 0x42088 / 0x423d8 |

The fast BER branch also labels its excluded count `Resynch seconds`
at 0x37c7c / 0x42484. This supports a resynchronization interpretation
for the corresponding R04 counter. It does not establish standardized
unavailable seconds. The three builds are related, and none measures
the M1122 clock directly. Retain the 500 ms override for comparison.

**Comparison with Nokia R04.** The subscription and dispatch paths
agree on how to deliver the statistics IRQ. No software divide-by-two
step was found. Addresses below refer to the same expanded streams
as above and the Nokia slot-1 Thumb image.

| Operation | GSV7 | GV8B / KHDS | R04 |
| --- | --- | --- | --- |
| Subscribe | 0x4fd70 | 0x5d080 | 0x11914 |
| Set the local mask bit | 0x59220 | 0x69160 | 0x1713c |
| Dispatch one pending bit | 0x50170 | 0x5d4d0 | 0x11afc |
| Post message 0x106 | 0x48bc0 | 0x55180 | 0x11018 |
| Main mask setter | 0x503c0 | 0x5d800 | 0x11be0 |
| Sync period setter | 0x59d70 | 0x6aba0 | 0x17800 |

* Subscription saves mode 8 in the handler record. It checks pending
  enabled events, then sets bit 4 at status + 2 (0x14a). On SpeedTouch
  the pending scan and normal IRQ scan call the same dispatcher.
* The dispatcher tests mode bits 1, 2 and 4 (numbered from zero).
  All three are clear in 0x08. This queues the callback and bypasses
  both one-shot removal and masking. The initial inhibit in the
  callback discards only the first event. The R04 test checks that
  each of the next three events reads 0x541a and leaves 0x14a armed.
* Both use main masks 0x0c7c and 0x0df2 and the same 127/127,
  68/127 and 68/68 RX/TX sync settings. The RX output shaper has
  the same 57634.32 constant. SpeedTouch compares the interleaved
  product against 53 at 0x5aed0 / 0x6c1e0 where R04 uses 106.
  This changes a flag in 0xc06, the word following the rate divider
  at 0xc04. There is no observed connection to the IRQ mask or cadence.

The agreement strengthens the one-second inference. Neither the
physical SACHEM timebase nor the behavior of undocumented control
bits can be verified from these paths alone.

`test_speedtouch_home_pm` checks the image hashes, subscription, dispatch,
mask and sync settings, shaper constants, register
literals, relative call target, increments, thresholds and report arguments
statically. It does not execute the i960 code.

```sh
DSL_CPE_FIXTURES=specs/pdfs/dsl-cpe/local python -m unittest test_speedtouch_home_pm
```

#### D50 DMT4F and DMT4FI hardware seconds

The R11.1.0 PowerPC line-card drivers have separate clocks for SACHEM
reports and port management. The PM callback, polling routine, debug
accumulator and watchdog handler have identical instruction bytes in
`Dmt4f.o` and `Dmt4fi.o` before relocation. Addresses below are DMT4F
.text offsets unless indicated.

* `Pm::updateCounters` at `0x4994c` (DMT4FI `0x49000`) skips the first
  callback when PM+0x70 is set. It reads the fast CRC count at `0x5418`
  and adds it to the halfword at PM+0x0c. `Pm::defCounterPoll` at
  `0x49ea0` copies 48 bytes starting at PM+8 without resetting them.
* The callback calls `DebugSubsystem::updatePerformanceCounters` at
  `0x49e80`. With reporting enabled, `0x2f59c–0x2f5b8` increments
  debug+0x1bc once and compares it with debug+0x1c0. The default is
  60 at `0x2e5a0`. The formatted report uses that count as hardware
  seconds at `0x2f634` and reads the CRC total separately at `0x2f6dc`.
* In steady state `lcmIntraModMsgsHandle` rearms the watchdog for
  `sysClkRateGet()` ticks at `0x79fd4–0x79fec`. The initial arm at
  `0x79b50` uses ten times that delay. `pgOneSecWDTimerHandle`
  increments LCM+0x1fc at `0x7ad90–0x7ad9c`. The handler tests this
  field modulo 900 at `0x7a074` and calls `pgPMHandle` at `0x7a090`.
  No SACHEM callback count enters that test. The comparison with 59
  at `0x762e0` belongs to `prtSupTestWDTimerHandle`, which arms a
  60-second test watchdog for longer durations.

`test_nokia_d50_pm.py` runs both guest callbacks and the separate
watchdog increment and modulo test. It resolves the PM register calls,
supplies one CRC error per superframe, emulates the poll's memcpy and
captures the report before storage and printing. The comparison below
assumes ideal steady-state host ticks, alignment immediately after the
inhibited callback and inclusion of an IRQ exactly at the endpoint.

| Supplied IRQ period | Duration of 60 samples | Accepted by 900 s | Complete reports | Samples pending |
| --- | ---: | ---: | ---: | ---: |
| 1000 ms | 60.00 s | 900 | 15 | 0 |
| 59 superframes (1003 ms) | 60.18 s | 897 | 14 | 57 |

Both streams pass through unchanged. The debug counter does not
compensate for drift at the host boundary. The test runs the paths
separately and does not model queue delays or measure either clock on
silicon. A 15-minute bin on its own cannot establish the IRQ period.

```sh
D50_ROM_DIR=specs/pdfs/dsl-co/local/nokia-d50 python3 -m unittest test_nokia_d50_pm
```

#### DMT4F CPE statistics and CRC suppression

The CPE object has a shorter callback (0x4d0 bytes versus 0x554).
The start, callback, poll and two CRC suppression functions have
identical bytes before relocation across R5.1.2, R9.1.3 and 11.1.0.
`test_dmt4f_cpe_statistics` executes 11.1.0. Addresses below are
`Dmt4f_cpe.o` .text offsets.

* `Pm::start` at `0x36e58` clears PM+0x70, sets PM+0x71 and
  subscribes to status `0x148`, bit 4, mode 8. The first callback
  at `0x36f74` clears +0x71 and returns. Later callbacks accumulate
  samples directly, with no network-side debug report call.
* `cmdNotCorruptCrc` at `0x1ce8c` sets the ignore flag at PM+0x70
  through `0x374b0`. `cmdNotEndCrc` at `0x1cec0` clears it through
  `0x374bc`. The separate request path at `0x1ce30` controls the
  framer's CRC generation. No timer determines the ignore interval.
* With the flag set, `0x5418` still reaches PM+0x66 but skips the
  fast total at PM+0x0c. For the revision field above `0x1a02`,
  `0x541a` likewise reaches PM+0x6c but skips PM+0x0e. At or below
  that revision the branch at `0x37058` uses a channel field instead.
  With the flag set and samples 5 and 7, the poll returns 0 and 7
  for field 7, then 0 and 0 for field 8 in a fresh run.
* The host rearms its periodic watchdog for 15 OS ticks at `0x3ce0`.
  On the active path, `0x1938` checks the low two bits of the state
  manager's invocation count and calls `xcvrGetChipCounterData` when
  they equal 3. `Pm::defCounterPoll` at `0x37444` copies 48 bytes
  from PM+8. Neither a poll nor the independent 900-tick management
  gate at `0x60750` establishes the IRQ period.

For a hardware experiment, verify that CRC suppression is clear
before using host totals. The emulator supplies one fast CRC error
per superframe after the inhibited and suppressed samples. Across
17 accepted callbacks the native poll preserves 1000 errors for the
one-second input and 1003 for the fixed-59 input. These results test
the counter path only. Neither input is selected by the CPE driver.

#### One second or a fixed superframe count?

The [R04 DSTU trace](../nokia/README.md#dstu-showtime-schedules)
shows both directions settling on 68 data frames per superframe.
The schedule swaps program zero in both compare fields. Neither
the trace nor the identified schedule counts reveal how many
superframes the statistics block accumulates before raising an IRQ.

The report code establishes the nominal unit. The physical divider
remains unknown. In GV8B/KHDS the PM and BER command handlers copy
the parsed durations into the callback thresholds at 0x47eec and
0x481d8 (GSV7 0x3e260 and 0x3e410). The separate periodic debug
timer multiplies seconds by 1000 at 0x4732c (GSV7 0x3dcf0).
The BER calculation uses observed cells and 384 payload bits per
cell at 0x42304 (GSV7 0x37af4). None of those operations calibrates
the hardware interval against a count of data frames.

The [SACHEM design in WO1999067911A2](https://patents.google.com/patent/WO1999067911A2/en)
gives 58 as the maximum per-second count in its ADSL_Performance
description. The management application polls modem software and
also exposes free-running counters. This is a reason to test 58,
but it does not specify the IRQ divider. At 17 ms per superframe,
58 is the truncated average and 59 is the nearest integer.

The [EP1280375A2 loopback patent](https://patents.google.com/patent/EP1280375A2/en)
repeats that management interface. Table 12 defines byte 3 as a count
of interleaved near-end CRC failures by superframe. Its stated ceiling
of 58 cannot distinguish the clocks. With continuous errors and no
inhibition, both a fixed 59 and a one-second clock can produce 59.
Even the quoted approximate 18-minute wrap time fits both. At one
error per 17 ms superframe, 65,536 errors take 18.57 minutes with
either batching scheme. This is overlapping documentation, not an
independent measurement.

The DMT Symbol Timing Unit descriptions in the
[ST70235A](https://manuals.plus/m/4ec2e14a9d8005d244ccedaa24417029db6294d80e51d734912d51f9c8af16d9.pdf#page=13)
and [MTC20455](https://datasheet.octopart.com/MTC20455MB-I-STMicroelectronics-datasheet-181245622.pdf#page=15)
datasheets describe a hierarchy of sample, symbol and sync counters.
The sync counter supplies hyperframe timing. The deframer sections
describe CRC event counters separately. Neither sheet specifies a
59-sync rollover or connects that rollover to the statistics IRQ.
These are related designs, not a register specification for R04.

In the ITeX 1483 object, `Dstu::getSymbCnt` (0x1c420) and
`Dstu::getSyncCnt` (0x1c3d0) select TX 0x212/0x214 and RX 0x252/0x254.
`test_nokia_itex_pm` checks the register arguments in both builds.
The three direct getter relocations for the sync count are in
`BsRx::txBsReq`, `BsTx::checkSwap` and `ReceiveSoc::sendCompleteMessage`.
The add of 47 at 0x12dac is for bitswap scheduling.
`test_runtime_crc_irq_and_indicator` watches all four registers
from R04 PM construction through subscription, inhibit and three
accepted IRQs. No guest reads occur. This excludes a software test
of those registers in the replay, leaving the hardware source open.

The bench starts with zero phase after the inhibited callback.
For a time-based period it posts at the first completed RX sync on
or after each deadline. These are model predictions.

| Clock | Period | First six sample syncs | Samples after 1000 syncs |
| --- | --- | --- | --- |
| Time-based | 1000 ms | 59, 118, 177, 236, 295, 353 | 17 |
| 58 superframes | 986 ms | 58, 116, 174, 232, 290, 348 | 17 |
| 59 superframes | 1003 ms | 59, 118, 177, 236, 295, 354 | 16 |
| 60 superframes | 1020 ms | 60, 120, 180, 240, 300, 360 | 16 |

For the D50 ROM/OAM probe use `--training --native-rbg --superframes 354`
and compare the default with `--statistics-superframes 59`. The probe
prints the first 17 sample syncs. The ARM regression supplies one CRC
anomaly per sync to distinguish the interval sizes in the guest reads.

For a physical check, count RX syncs between 18 consecutive statistics
edges (17 intervals) on a stable line. A nominal one-second clock spans
1000 syncs with a mixture of 58 and 59. A fixed 59 spans 1003, all
intervals equal. Capture at IRQ assertion where possible to exclude
modem task scheduling latency. This distinguishes the candidate
clocks without relying on the phase of the first event.

#### Timing evidence from the ITeX Linux objects

Both archived 2.4.16 drivers use the same subscription, startup inhibit
and CRC registers as R04. The table gives 1483 x86 offsets in `.text`.
Add 0x150 for the matching code in 1577.

| Code | Observation |
| --- | --- |
| `Pm::start` 0x248fa | Sets the inhibit and subscribes to 0x148 bit 4 with mode 8. |
| `Pm::updateCounters` 0x2493c | The first call clears the inhibit and returns. |
| 0x249a6 and 0x24a0f | Each read from 0x5418 (fast) or 0x541a (interleaved) above 27 increments a consecutive-interval byte at interface +0x144 or +0x145. A smaller or equal value clears it. |
| `Fm::start` 0xdb3b and `ISR_xtm_startmsgtimer` 0x2c784 | The alarm callback requests 500 units. The timer multiplies by 1000 before adding the microsecond timestamp. |
| `Fm::updateDefectsBitmap` 0xe277 | Near-end LOS increments the run at interface +0x11c. A clear sample resets it. |
| `checkLinkStatus` 0x922d | Reports failure for five consecutive high CRC samples on the active path or ten LOS samples. `amsw_timeout` polls this at 0xa8e4. |

With one CRC per path per 17 ms superframe, five consecutive intervals
of at least 28 errors require at least 140 CRC opportunities. A single
superframe per interval cannot explain this policy. The ten LOS samples
represent five nominal seconds. **If the two thresholds target the same
duration**, five CRC samples imply one second per statistics interrupt.
A 500 ms interval could also accommodate 28 errors. The drivers do not
establish equal durations or the SACHEM oscillator phase. R04 lacks these
ITeX streak checks, so the emulator does not apply the ITeX retrain policy.

Run the x86 branch tests against both pinned objects with

```sh
DSL_CPE_FIXTURES=specs/pdfs/dsl-cpe/local python -m unittest test_nokia_itex_pm
```

The native R04 bench defaults to `--statistics-period-ms 1000`.
Use 500 to test the shorter hypothesis or 17 for one IRQ per RX sync.
The clock advances by 17 ms per received superframe, including erasures,
starting with the first sync after state 9. The first one-second sample
arrives at sync 59. The bench carries the 3 ms remainder forward.
At each deadline it presents the accumulated CRC errors at 0x541a and
raises 0x148 bit 4. It compares the sum of the guest samples at +0x6c
plus pending errors against the comparator total. Short runs leave the
partial interval pending. FEBE transmission does not wait for the IRQ.

Repeating the four eight-superframe transfers reproduced the table
and byte counts above. In a negative control, changing TX 0x51e to
0x33c8 after setup selected 7 (modeled disabled) for slot 34. The
same downstream mismatch then produced FF FF FF and zero D50 FEBE,
triggering the expected probe count failure. This checks the modeled
routing dependency. Physical SACHEM selector behavior remains unverified.

#### ITeX BER status and R04 interval counts

The archived 1483 utility `itexconfig` gives the clearest names.
`show_dsl_line` prints the near-end interleaved and fast rows using
the format at 0x804e2c0. Its last field is labelled BER. The loads at
0x804aa24 and 0x804aa71 select report offsets +0x14 and +0x16.
These are raw 16-bit readings. The utility applies no rate conversion.

| Near-end path | Status bit 15 | BER word | ITeX PM inverted flag | Report offset | ARM running sum | ARM included / excluded samples |
| --- | --- | --- | --- | --- | --- | --- |
| Fast | 0xc0c | 0xc0e | +0x3c | +0x16 | 0x3f614 | 0x3f668 / 0x3f66c |
| Interleaved | 0xc10 | 0xc12 | +0x52 | +0x14 | 0x3f640 | 0x3f670 / 0x3f674 |

In 1483, `Pm::updateCounters` at 0x24d33–0x24dc2 reads both pairs.
The relocation at 0x24dab names `BERActive`. When it equals one,
the routine copies both readings into the report regardless of the
flags. `Pm::defCounterPoll` at 0x24dd0 copies PM bytes [0x0c, 0x3c),
excluding both flags. Add 0x150 for 1577. `test_nokia_itex_pm` runs
the relocated register helpers and report copy for all four bit
combinations in both objects.

R04 uses the same report order. With 123 and 456 injected into the
two BER words, `test_arm_statistics_interval_accounting` observes
both values in every report. Only a clear bit allows the corresponding
value into the running sum at 0x5e44. A set bit therefore acts as a
BER sample exclusion flag. Neither driver identifies what asserts
it, and the excluded interval counts have no demonstrated UAS or
seconds semantics.

**Measurement setup.** In 1483, `Pm` binds descriptors for 0x5400 and
0xc0c at 0x2470f and 0x24721. `RxTcLayer` also binds 0xc0c at 0x285d1.
The immediate 0xc0c at 0x151d1 is EOC transmit data. The 16-bit
`BERActive` symbol is in .bss. `Pm::start` sets it to one at 0x2484a
and subscribes to 0x148 bit 4. `Pm::stop` unsubscribes and clears it
at 0x24e11. The test watches guest writes across the SACHEM aperture
in both builds during start up to subscription, the BER read and
report paths, and stop around the external unsubscribe call. None of
these paths writes a measurement interval. The corresponding
[ARM setup trace](../nokia/README.md#ber-measurement-setup) covers
the guest's actual interrupt subscription and line configuration.

#### R04 selector and latch probes

`test_sachem_overhead_programs` executes both sets of Thumb routines
with isolated register descriptors. The observed words are in ascending
address order starting at RX 0x61a or TX 0x51e.

| Mode and path | RX / TX routine | Interleaved | Fast | Extra fields |
| --- | --- | --- | --- | --- |
| 3 interleaved | 0xd014 / 0x10648 | 3248 | 7fff | 3a |
| 3 fast | 0xd014 / 0x10648 | 7fff | 3248 | 17 |
| 2 both | 0xd090 / 0x106c8 | 2490 | 3248 | 1a |
| 0 or 1 both, fourth argument zero | 0xd0f0 / 0x1072c | 7ff8 | 3248 | 1f |

The candidate decode agrees with `gdmt_data.roles` over 68 frames.
Selector 0 occurs in the proposed CRC field even in 7ff8, where
the other four fields are 7. Selector 1 follows the group of three
indicator bytes. The split mode suggests 2 for AOC and 3 for EOC.
The low and high three-bit fields of the last word track interleaved
and fast respectively. Selector 7 also appears where the framer
generates sync in full overhead mode, so it need not silence a byte.
The tables alone cannot distinguish permutations of the three IB
slots. In particular, bits 8:6 selecting frame 34 remains a hypothesis.

`test_sachem_tx_queue_registers` executes 0x1d5f4, which initializes
0x518 and 0x51a to 0x0c0c and 0xe7bf. Calling its registered handler
0x1d78c with a seeded queue sends the data and count to 0x500 and
0x508 through 0x1d75c. Neither initialization word changed in this test.
`test_runtime_crc_irq_and_indicator` watches guest writes across the
modeled SACHEM bank (0x0000–0x54ff) during three single-comparison statistics interrupts.
The samples were 0, 1, 0 with no guest bank writes. These probes
do not establish a CPU-visible FEBE latch or rule out an internal
hardware connection or another interrupt path.

#### R04 alarm, AOC and EOC interrupts

`test_sachem_alarm_and_overhead_irqs` runs the original dispatcher
at 0x11a28 and the modem task for deferred callbacks. It uses isolated
objects, stubs timer services, startup registration and the higher-level
AOC consumer, and supplies a one-byte AOC FIFO and empty EOC RX FIFO.

| Status | Bits in execution order | Thumb callbacks in the same order |
| --- | --- | --- |
| 0x148 | 1, 2, 3, 0 | 10528, 10530, 10538, 104f4 |
| 0x140 | 0, 1, 3, 2 | 2be98, 1cc48, 1ceb4, 1d78c |
| 0x110 | 0, 2, 1, 3 | 1b8a8, 1b248, 1b510, 1b44c |

The periodic monitor at 0x2b8f4 logged FELOF for 0x602 bit 8
and FELOS for 0x612 bit 6 during single-bit sweeps including 0xc00.
The dying-gasp callback set 0x502 bit 2. The two seeded TX queues
wrote EOC data/count at 0x500/508 and AOC data/control at 0x50a/516.
These were the only writes in 0x500–0x5ff. All twelve callbacks
had identical register read addresses and writes with 0x541a set to
zero and one. None read that counter. This comparison changes the
counter alone and cannot emulate an unknown hardware interrupt source.

`test_arm_indicator_slots` tags the modeled interleaved slots with
distinct bytes and moves an active-low bit 0 through frames 1, 34
and 35. The D50 DSP and ARM preserve the bytes in that order at
LINE + 0x808. Only frame 34 increments FEBE-I. This verifies the
bench mapping through the D50 adapter, which supplies strobes 4, 8
and 16. The M1122 selector fields all contain 1, so the firmware
writes observed here cannot distinguish their individual ordering.
