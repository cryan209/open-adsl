# Zyxel IES-1248-51: BCM ATU-C host upload

Observed in 3.53(ABQ.11)C0, with the extracted big-endian MIPS host linked at
`0x80020400`. This base resolves the startup jump and the instruction references
to the log strings and module names. Addresses in the trace table are **host
payload file offsets**, not router flash offsets.

## Which record does what?

The ZyNOS flash module table answers this directly. The 24-byte type-1 entry at
file offset `0x18108` is named `Booter` and points to `0xbfc49000`; the
one at `0x18120` is named `Modem` and points to `0xbfc4e800`. Subtracting
`0xbfc30000` (the flash base for this update image) gives the two SIG record
offsets `0x19000` and `0x1e800`. Both SIG labels say “BCM ATU-C”, but the
host looks up the distinct table names, skips the 48-byte SIG headers and
uses each header's length at +10.

| Host offset | Observed behavior |
|---|---|
| `0x2ed41c`, caller `0x2ff280` | Looks up type-1 `Booter` and `Modem` entries. Stores the modem pointer and byte length for HMI upload. |
| `0x3013c4` | For chip index i, uses host window `0xb0200000 + i*0x10000`. Writes page index through window +`0x4000`, then copies up to 16,384 bytes to window +0. The 21,692-byte booter fills 16,384 + 5,308 bytes across pages 0 and 1. |
| `0x30c9e0` | Prepares the chip, invokes the page-copy routine, and on success arms the next host state. |
| `0x30c408` | Host boot state machine: HMI start request, image chunks, then a terminal record. |
| `0x30b86c` | Window access helper. The normal path copies to/from the mapped window; an alternative write path also touches window +`0x4254`. |

HMI uses a selector of `0x0200` plus descriptors whose first 16-bit words
are `0x0200` (start), `0x0201` (data) and `0x0202` (end).
The start calls with the native 16-bit value 10. The data call has a
12-byte native MIPS header: signed -1, byte offset, byte count, followed
by that slice of the modem payload. The host caps the message body at
`min(488, available_size)` bytes, including that header. With the
488-byte cap available, this image takes 978 × 476-byte chunks plus a
392-byte tail (979 data messages). The end body is three native 32-bit
words: -1, 465920, -2. These are values **at the HMI call boundary**,
not a claim about serialization on the DSP side.

## Reproduce offline

Use your own copy of the `353ABQ11C0` archive (the exact Annex A build).
The [Serial Port archive](https://files.serialport.org/network/Zyxel/IES-1248-51_DSLAM/firmware/) lists it as `IES-1248-51-353ABQ11C0.zip`.
From the repository root, with Unicorn 2.1.4 installed in your Python
environment:

```sh
scratch=$(mktemp -d)
python tools/zyxel/extract-upload-inputs.py /path/to/353abq11c0.zip "$scratch/images"
python tools/zyxel/replay-host-upload.py "$scratch/images"
```

The extractor checks the three headers and SHA-256 hashes. No firmware
images are distributed in this repository. The replay script executes
the original host's MIPS page-copy routine and HMI state machine directly.
Flash inputs are preloaded, the MMIO/HMI calls are intercepted, successful
DSP replies are stubbed, and the buffer allowance is set to 488. The script
asserts exact equality of both reconstructed images, checks each HMI
offset and count, and checks the end record.

Verified result: both payloads reproduced byte for byte; host download
reached state 6. This is **not** a full ZyNOS boot, a completed FirePath
boot, or DSL synchronization. No hardware or live network is touched.

For booting the actual host under emulation, implement the page window and
booter-ready indication first, then trace the transport below the HMI
call boundary. For a standards-level independent ATU-C peer, a convincing
test still needs the actual FirePath DSP behavior (or a suitable physical
DSLAM); faking the host's ready state alone cannot yield line samples.
