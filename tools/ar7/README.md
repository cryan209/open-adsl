# TI AR7 / D-Link DSL-502T line DSP

This is an offline reset trace of the **C62x DSL PHY**, not an emulated MIPS
router. It neither generates DSL symbols nor claims line-side readiness.

## Original router image

[D-Link DSL-502T Rev A, AU V1.00B05 (December 2004)][au] contains a SquashFS 1.0
root filesystem at offset `0x79ab4`. Extract only the C62x image:

```sh
dd if=DSL-502T_V1.00B05.AU.bin of=502t.sqfs bs=1 skip=498356
7z e 502t.sqfs lib/modules/ar0700xx.bin
python3 -m tools.ar7.tidsl ar0700xx.bin --sections --vectors vectors.bin
python3 -m tools.ar7.reset ar0700xx.bin
AR7_DLINK_DSP="$PWD/ar0700xx.bin" python3 -m unittest -v test_ar7_tidsl
```

For independent instruction decoding, use GNU binutils configured with
`--target=tic6x-elf`:
`tic6x-elf-objdump -D -b binary -m tic6x -EL vectors.bin`.

- AU router image SHA-256: `ce41320ba61554b4d28df09b1bf89a64df88c95b229cf1e5971192b650f941bb`.
- Extracted DSL DSP SHA-256: `dcc3678457d202b37cd983a56d8dd617ecc63aadac26bfcc93747004a3c84d64`.
- The [NZ V3 installer][nz] is also archived locally. Its embedded ZIP
  yields the router image, but its older LZMA SquashFS was not extracted
  with 7-Zip. The current DSP trace is **AU V1**, not NZ V3.

## Reproduced checkpoints

The [TI hardware bulletin][ti] identifies the C62x PHY. The [Sangam
driver source archive][openwrt] has the TIDSL header, host loader, and
Annex A/B DSP fixtures. The later archive's MD5 matched OpenWrt's
[build record][recipe]. Resident code/data, host profiles, and overlays
are classified separately. The strict interpreter loads resident sections
and does not install overlays, run the host driver, or supply hardware
responses. Unspecified register saves remain unknown.

| Input | TIDSL sections | Native reset target | Words executed | Strict stop |
| --- | ---: | ---: | ---: | --- |
| DSL-502T AU V1.00B05 (197,338 bytes) | 81 | `0x1b000` | 36 | `0xdf68`, `030008c2` |
| Sangam 07.01.00.10 Annex A | 199 | `0xd580` | 34 | `0x2a9c`, `0204e26e` |

The D-Link build initializes its stack, branches through its own startup
code, and reads the original resident word at `0x800115f8` (zero).
Its own conditional branch then calls `0xdf60`; return addresses are
written by the guest, not the harness. The next stops above are
**instruction coverage**, not proven hardware waits. GNU disassembly
independently confirms the reset vector, branches, and delay slots.

Next: extend the strict prefix, model the AR7 host/shared-memory startup,
and identify the first real hardware dependency without inventing status.

[au]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/v1.00B05.AU/DSL-502T_V1.00B05.AU.bin
[nz]: https://files.dlink.com.au/DSL-502T_NZ/REV_A/Firmware/Firmware_3.00B02.NZ.20060710_EXE/DSL-502T_V3.00B02.NZ.20060710.exe
[ti]: https://www.ti.com/pdfs/vf/bband/ar7_prod_bulletin.pdf
[openwrt]: https://mirror2.openwrt.org/sources/sangam_atm-07.01.00.10.tar.bz2
[recipe]: https://dev.archive.openwrt.org/changeset/7020.html
