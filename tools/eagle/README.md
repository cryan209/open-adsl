# Eagle USB ADSL firmware reset probe

This is an offline subscriber-side DSP research probe, not a USB modem
driver or full emulator. It starts the original firmware at PM:0000 after
unpacking boot page 0. It neither fakes a modem ready message nor sends DSL
samples. There are no included firmware binaries or external dependencies.

The [Linux ueagle-atm driver][driver] selects **DSPep.bin** for POTS on Eagle I–III
and **DSP9p.bin** for POTS on the older ADI930 instead. The separately loaded
`eagleI.fw` and `adi930.fw` are 8051 USB-controller binaries. The ELF-free
DSP archives can be supplied from the [historical firmware tree][fw].
The [ADSP-218x reference][isa] and [MAME ADSP2100 core][mame] are comparison
references. The probe does not run or require MAME.

```sh
python3 eagle_boot.py /path/to/DSPep.bin --usb /path/to/eagleI.fw
python3 -m unittest -v
EAGLE_FIXTURES=/path/to/firmware python3 -m unittest -v
```

The driver's page-table layout and little-endian IDMA block headers reproduce
each original upload byte. For the boot page, strip the verified FF marker
at each 64th position of program-memory payloads before mapping big-endian
24-bit words. Boot data-memory blocks have no marker and are loaded as
big-endian 16-bit words. The final single PM:0000 write releases IDMA boot.
Overlay pages are parsed for size/bounds but not interpreted or scheduled.

| DSP | Populated pages | Blocks | Boot PM words | Boot DM words | IDMA boot bytes | First unmodeled peripheral write |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Eagle I–III | 22/41 | 53 | 5,661 | 8,972 | 35,361 | PM:0156 → DM:3fe6 = 9afb |
| ADI930 | 19/41 | 47 | 5,877 | 7,710 | 33,483 | PM:0125 → DM:3fe6 = 9aff |

Eagle and ADI930 execute 77 and 75 instructions before stopping respectively. Their startup completes
three initial subroutines, configures the DSP/DAG, writes RAM and passes a
second subroutine's context-save prologue. This is an instruction subset
probe, not a CPU conformance test. It stops rather than inventing
unsupported instructions or peripheral interactions. No ready mailbox,
training phase or copper synchronization is verified. Both reach a write
to the programmable flag control register identified in the [ADI anomaly
list][flags]. Next: identify board pin wiring and move onto a complete core
with board-specific IDMA, interrupt, flag and SPORT models.

[driver]: https://github.com/torvalds/linux/blob/master/drivers/usb/atm/ueagle-atm.c
[fw]: https://github.com/wkennington/linux-firmware/tree/master/ueagle-atm
[isa]: https://www.analog.com/media/en/dsp-documentation/processor-manuals/5876423468xinset.pdf
[mame]: https://github.com/mamedev/mame/blob/master/src/devices/cpu/adsp2100/adsp2100.cpp
[flags]: https://www.analog.com/media/en/dsp-documentation/integrated-circuit-anomalies/83anom.pdf
