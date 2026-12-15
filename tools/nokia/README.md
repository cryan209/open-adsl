# Nokia M-series: PowerPC wrapper and DynaMiTe/SACHEM ARM firmware

The eight M-series ZIMG updates in the [NZDSL archive](https://web.archive.org/web/20040923130344/http://www.nzdsl.co.nz/software/nokia/private/)
are not eight separate DSL implementations. Their big-endian PowerPC host images contain a
descriptor for two little-endian ARM/Thumb modem executables.

| Slot | Host application builds | Bytes | SHA-256 prefix |
| --- | --- | ---: | --- |
| 1 | 2210, 2211, 2220 | 249176 | `2e89cf5f8092306a` |
| 1 | 2230 R02–R04 | 269084 | `3c3bbdebef7335a7` |
| 2 | All eight | 176090 | `a49e7612f27bbe82` |

In 2230 R04 the descriptor starts at expanded file offset `0x234af8`. Each
image entry is an address, length, and repeated address; a zero separates the
entries. The addresses are `0x234c14` and `0x276730`, corresponding to file
offsets `0x234b14` and `0x276630` with the host installation bias of `0x100`.
Each image has a marker word (different between slots), followed at `+4` by
an ARM branch into startup. Both images contain SACHEM reset, RX/TX Showtime,
and initialization diagnostic strings. Those strings are not evidence of a
live link. Do not assign the two slots to particular Nokia models or Annexes
without tracing the PowerPC selection and upload code.

## Running the probes

Use the original ZIMG path as `$ROM`. Only the extractor needs no optional dependencies;
both trace probes use Unicorn 2.1 with PowerPC and ARM support.

```sh
python -m tools.nokia.sachem "$ROM"
python -m tools.nokia.sachem "$ROM" --trace
python -m tools.nokia.sachem "$ROM" --trace --accept-startup-writes
python -m tools.nokia.sachem "$ROM" --trace --accept-startup-writes --control-initial 0xffffffff --selector 0x7a
python -m tools.nokia.wrapper "$ROM"   # inspected 2230 R04 wrapper only
NOKIA_ROM_DIR=/path/to/archived/mrouter python -m unittest -v test_nokia_zimg test_nokia_sachem
```

- **PowerPC wrapper**: preloads the image at its header address `0x270000`, with
  `r3` pointing at the header and a bench stack. The original entry `0x270104`
  relocates the wrapper to `0x300000`, and the original bzip2 routine expands
  2,789,784 byte-exact bytes at staging address `0x1100`. The shim supplies
  a candidate selector nibble `0x20` at `0x03000000` and tracks a small set of
  MPC8xx SPRs without simulating their hardware effects (see the
  [MPC850 user manual](https://www.nxp.com/docs/en/reference-manual/MPC850UM.pdf)).
  It stops at `0x3005c8` before the first timer-wait read. The guest has copied
  the decrementer handler to vector `0x900`; that handler clears the wait word
  at `0x306e84`. Timer delivery, the post-decompression copy to `0x100`, and
  entry into the host application are not verified by this probe. This is not
  a flash reset test.
- **ARM images**: a separate probe places one payload at zero with 1 MiB scratch
  RAM and begins at `+4`. Native ARM/Thumb startup gets through the RAM
  initialization and calls board setup. The strict control stops at the first
  32-bit device write (`0xffff` to `0x8000000c`). The optional probe accepts
  exactly five shared writes into scratch storage and stops before an unknown
  read. All three distinct payloads reach `0x80000018`; native instructions
  clear bit 5 of the read value and write it back. PCs: older slot 1 `0x314e4`,
  newer slot 1 `0x14b4`, slot 2 `0x21614`. The register's reset value, identity
  and side effects are still unknown; no read value is supplied. ARM926 is an
  instruction execution surrogate, not an identification of the actual core.

### Beyond the first register (opt-in)

- Treating `0x80000018` as scratch storage, all three payloads clear bit 5,
  write `0x20` to `0x80000008`, then read a selector byte at `0x0200001c`.
  With no selector seed the probe stops at that byte; no ID is assumed.
- An explicit selector seed takes the normal firmware through Thumb `SVC #0x99`.
  The harness installs the normal ARM supervisor exception state and enters
  the guest vector at `0x08`; the firmware itself handles call 1 and returns.
  Afterwards it additionally clears bits 15 and 14 of the scratch control word.
- Selector `0x7a` writes a command sequence at `0x900000xx` ending with
  `0x70` at `0x90000008`, then tests status starting at `0x90000018`.
  Selector `0x7c` follows the other branch, ending its first setup sequence
  with `0x03` at `0x90000004`, then checks bit 6 at `0x90000014`.
  The same split held with all-zero and all-one initial control words. Status
  is not emulated and the actual selector on a Nokia board is unverified.
- Serial/analog-front-end setup is a working hypothesis, not an identification:
  the [Alcatel MTK-20141 brief](https://www.insidegadgets.com/wp-content/uploads/2012/05/mtk20154.pdf)
  documents separate analog-front-end and DMT devices for a related DynaMiTe
  design, but does not assign these ARM addresses or identify the Nokia silicon.

Next: identify the selector source and the two register sequences before
providing any peripheral-completion event, and trace the PPC upload. The [archived ITeX Linux package](https://web.archive.org/web/20040801190814id_/http://www.nzdsl.co.nz/software/other/Kernel-2.4.16.tar.gz)
contains named SACHEM routines that can help with comparison. No ARM/PPC mailbox,
line handshake, Showtime, or data link has been demonstrated yet. Firmware
binaries are not tracked in git.

### PowerPC upload handoff (2230 R04)

The host has **two upload stages**. It first chooses a small boot payload and
later chooses **one**, not both, of the larger modem binaries identified above.
The new probe starts at the selection checkpoint of each stage independently,
after the preceding initialization or handshakes would have happened.

| PowerPC inputs (bench) | Boot payload source and length | Modem payload source and length |
| --- | --- | --- |
| Bit 8 set in halfword at `0x03000000`, byte at `0x00403a84` zero | `0x234408`, `0x444` | Slot 1, `0x234c14`, `0x41b1c` |
| Bit 8 clear, or variant byte nonzero | `0x23484c`, `0x3a6` | Slot 2, `0x276730`, `0x2afda` |

For all four combinations tested, native PPC writes the first 498 selected
image bytes verbatim to `0x0500000e..0x050001ff` and reads `0x05000002` next.
The probe stops before supplying that status. No later commands, boot
acknowledgments, physical board strap, or relation between the two PPC inputs
and the ARM byte at `0x0200001c` were verified. The next step is to decode the
rest of the host transaction and trace the original small ARM boot payload.

```sh
python -m tools.nokia.host_upload "$ROM" --strap 0x100 --variant 0
python -m tools.nokia.host_upload "$ROM" --strap 0 --variant 0
```
