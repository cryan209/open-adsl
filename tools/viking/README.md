# D-Link DSL-302G: Viking DSL firmware extraction

The NZ revision C DSL-302G is a first-generation G.dmt subscriber modem.
The D-Link B3NZ release notes say it connects to newer ADSL2/2+ DSLAMs
at **regular ADSL speed**, not that it supports ADSL2/2+. Its Viking setup
is not the later TI AR7 used in D-Link T-series models. The NZ firmware
contains coherent big-endian SPARC startup code and the name
`VIKING-SPARC`. [GlobespanVirata's G8000 brochure][viking]
distinguishes the network CPU from the integrated, programmable line DSP;
the host's SPARC instruction set does not identify the line DSP ISA.

## Verified samples

| Official archive | Source | DSLC offset | Packed → unpacked bytes |
|---|---|---:|---:|
| [NZ revision C R2.01M.B2NZ][b2] | TEPatch.bin | 0x44f70 | 68,991 → 154,832 |
| [NZ revision C R2.01M.B3NZ][b3] | TEImage.bin | 0x81f00 | 70,590 → 158,904 |
| [Xtra revision C R2.01M.B06.XT][xt] | TEPatch.bin | 0x53680 | 70,590 → 158,904 |

The NZ B3NZ ZIP and loose TEImage download match byte-for-byte.
B3NZ and the Xtra variant contain **identical compressed and
decompressed DSL sections**, despite different overall firmware.
B2NZ is distinct. The expanded SHA-256 values are:

- B2NZ: `eeb6a674ffa9138d4cc10f1462d2837cf28d0b2a7a04d400d160ec519aef084b`
- B3NZ and B06.XT: `ecdd027b4b1f551f27ff4e7ea2c36c7ef34fb3b07053b5af2090179977ea2adb`

The patch header's tagged records supply the location and physical
sector sizes of DSLC. FACT uses 512 bytes per record when present; the DSL
section uses 528. The first 44 bytes of DSLC give two big-endian sizes at
+0x24/+0x28. The zlib payload is physically contiguous, including across
528-byte boundaries. Do not strip 16 bytes from each page. Full-image
extraction scans 528-byte section starts, then verifies zlib lengths and
checks the common post-decompression layout.

The extracted output begins with 68 address slots, the SPARC instructions
`retl; nop` at +0x110, and a common block of 16-bit tables at +0x118.
This is a **mixed DSL-related section**, not a verified standalone DSP
program. No original DSP loader execution, DSL DSP ISA identification,
training, or interoperability is claimed. Next, trace how the SPARC host
accesses the section and distinguish coefficient loads from DSP program
writes. The three validated images narrow this to two actual NZ payloads.

An original [US revision A May 2002 installer][usa] was also downloaded
and unpacked with [unshieldv3][unshield]; the InstallShield archive
contains the separate 9,316-byte `NPimage` with little-endian ARM reset
instructions and an 820,433-byte `image200mb10t2` with a proprietary
`LZ01` header. That older payload has not been expanded or analyzed as
a DSP image. Do not assume interchangeability with the NZ rev C images.

```sh
python3 viking_dslc.py /path/to/TEPatch.bin --output /tmp/viking-dslc.bin
python3 -m unittest -v
VIKING_FIXTURES=/path/to/firmware python3 -m unittest -v
```

Optional fixture tests expect `TEPatch.bin` (B2NZ), `TEImage.bin` (B3NZ),
and `XT-TEPatch.bin` (B06.XT). No firmware binaries are included.

[b2]: https://files.dlink.com.au/DSL-302G_NZ/REV_C/Firmware/Firmware_R2.01M.B2NZ/TEPatch.bin
[b3]: https://files.dlink.com.au/DSL-302G_NZ/REV_C/Firmware/Firmware_R2.01M.B3NZ/TEImage.bin
[xt]: https://files.dlink.com.au/DSL-302G_TX/REV_C/Firmware/R2.01M.B06.XT/TEPatch.bin
[viking]: https://corz.org/public/docs/comms/router/viking-chipset-brochure.pdf
[usa]: https://legacyfiles.us.dlink.com/DSL-302G/REVA/DSL-302G_FIRMWARE_R200MB10T2.ZIP
[unshield]: https://github.com/wfr/unshieldv3
