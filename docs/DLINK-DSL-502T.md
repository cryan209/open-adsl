# D-Link DSL-502T: from ADSL to ADSL2+

**D-Link added ADSL2 and ADSL2+ to the Australian Rev A in V2.00B02.AU.**
The [Australian release notes][notes] list “ADSL 2/2+ Support (only available
with selected ISPs)” under the original V2.00B02.AU, not the subsequent
`_20050811` update. The [original updater][v2] is dated 26 April 2005 in
D-Link's directory. Gen II hardware was not required for this upgrade.

The extracted modem firmware agrees with the release notes. Both Australian
V1 releases contain the **same** DSL binary. V2 replaces it with a different
binary containing explicit `ADSL2` and `ADSL2_PLUS` diagnostics. Those labels
are in resident data, not in the new overlay sections. The evidence dates the
product feature; it does not identify a single “ADSL2+ overlay”.

- [Full inventory: 823 section descriptors across five distinct DSP images](DLINK-DSL-502T-sections.csv)
- [DSP versions and all 45 overlay transfer records](DLINK-DSL-502T-overlays.csv)
- [118 central-office compatibility records and training tone ranges](DLINK-DSL-502T-profiles.csv)
- [Inventory generator](../tools/dlink_502t_sections.py) · [Reproduction steps](#reproduce-the-comparison)

## Which firmware is being compared?

The DSL-502T is the subscriber modem (ATU-R), not the [DAS-3248 DSLAM](DLINK-DAS-3248.md).
The TI AR7 platform runs Linux on a MIPS processor and the DSL PHY on a
TMS320C62x-family DSP. The vendor package, Linux router image and line DSP
image have different versions and hashes. This comparison follows the
`/lib/modules/ar0700xx.bin` **TIDSL** member, not the whole updater.

| Vendor release | Board | SquashFS offset in router image | DSP bytes | Inventory ID |
| --- | --- | ---: | ---: | --- |
| [AU V1.00B05][au1] | Rev A | `0x79ab4` | 197,338 | `au-v1` |
| [AU V1.00B06][v1b] | Rev A | `0x70308` | 197,338 | `au-v1` |
| [AU V2.00B02][v2] | Rev A | `0x81000` | 345,194 | `au-v2` |
| [NZ V3.00B02, 2006-07-10][nz1] | Rev A | `0x81000` | 361,898 | `nz-v3` |
| [AU V3.02B01T01, 2007-03-06][au2] | Gen II Rev C | `0x91000` | 356,930 | `au-2007` |
| [NZ V3.02B01T01, 2008-12-04][nz3] | Gen II Rev C | `0x91000` | 385,738 | `au-nz-2008` |
| [AU V3.02B01T01, 2008-12-11][au3] | Gen II Rev C | `0x91000` | 385,738 | `au-nz-2008` |

The two December 2008 DSPs are byte-identical. This does not imply identical
router images, line settings or ISP defaults. Release numbers also vary by
region; NZ V3 is not evidence that Australian Rev A needed V3 for ADSL2+.

**Telecom/Xtra:** The [DSL-502T_TX archive][tx] refers users to Xtra. An
[owner report][report] pairs `V3.00B01T01.TX.20070418` with Annex A DSP
`7.03.01.00`. This matches the **version number** in both generic December
2008 images below. No corresponding TX binary was verified, so we cannot
compare hashes or label either generic NZ release Xtra.

## Embedded datapump versions

The DSP carries its own version and timestamp, independent of the router
release. These come from the resident shared interface, not filename guesses
or a string search. Timestamps are interpreted as Unix seconds in UTC.

| DSP | Datapump | Timestamp (UTC) | Host interface version | Shared interface address |
| --- | --- | --- | --- | --- |
| `au-v1` | `01.01.00.00` | 2003-10-02 02:15:02 | `01.01.00.00` | `0x800108cc` |
| `au-v2` | `03.02.06.00` | 2005-01-19 23:30:12 | `03.02.04.01` | `0x80015bec` |
| `nz-v3` | `05.00.03.00` | 2005-10-12 02:58:15 | `05.00.02.00` | `0x80013468` |
| `au-2007` | `06.00.04.00` | 2006-03-03 15:33:34 | `06.00.01.00` | `0x800016c8` |
| `au-nz-2008` | `07.03.01.00` | 2007-03-15 19:07:07 | `07.03.01.00` | `0x8000170c` |

All five datapumps store `netService = 1` (POTS, versus 2 for ISDN in
`tn7dsl.c`). In particular, the Rev A upgrade that introduced ADSL2+ went
from datapump **1.1 to 3.2.6**, not to a DSP version numbered 2. The 2008
packages carry a datapump timestamped March 2007.

## Evidence for the change in line modes

ADSL2 (G.992.3) and ADSL2+ (G.992.5) are distinct modes. For conventional
Annex A downstream operation, ADSL2+ doubles the nominal upper frequency
from about 1.1 to 2.2 MHz and the DMT grid from 256 to 512 bins at the same
4.3125 kHz spacing. This is a change to the physical layer, not just a new
router status label. Actual tone use depends on negotiation and line quality.

The following are **file offsets in the extracted DSP**, not runtime
addresses. The section index is zero-based, as in the CSV. The first two
columns of offsets locate `ADSL2......%d  %d` and `ADSL2_PLUS............%d  %d`;
the last locates `ADSL2+ Annex M PSD shape (inband shaping) used/supported.`

| DSP | Resident section | ADSL2 | ADSL2_PLUS | Annex M PSD |
| --- | ---: | ---: | ---: | ---: |
| `au-v1` | — | absent | absent | absent |
| `au-v2` | 142 | `0x1f063` | `0x1f077` | absent |
| `nz-v3` | 162 | `0x1ecb7` | `0x1eccb` | `0x1e24c` |
| `au-2007` | 186 | `0x1d64c` | `0x1d660` | `0x1d7d9` |
| `au-nz-2008` | 201 | `0x1af86` | `0x1af9a` | `0x1ae0e` |

V1 already has `Try G.hs` and G.dmt message labels such as `C-RATES1` and
`C-MSGS1`. G.hs is a shared handshake, not proof of ADSL2+. V2 also has
`Trainmode=READSL` diagnostics. From the NZ 2006 sample onward there are
Annex M submode-mask and PSD messages. Annex M extends upstream spectrum;
it is not synonymous with ADSL2+. Strings establish that the build contains
those diagnostics, not that a given board enables the mode. Likewise, an
absent string alone cannot rule out an implementation.

### Desired modes versus negotiated modes

TI separates the host's requested modes from the DSP's selected mode.
The initial four bytes at the host negotiation pointer are `ff 01 00 00`
(V1 and V2), `ff 01 00 24` (NZ V3 and AU 2007) and `ff 01 00 2d` (2008).
In TI's later layout bytes **0 and 3** form the requested mask; bytes 1 and
2 are the G.hs sequence and upstream pilot flag. The later samples therefore
start with `0x24ff` and `0x2dff`. Both include the ADSL2 Annex M (`0x0400`)
and ADSL2+ Annex M (`0x2000`) bits. The 2008 mask adds `0x0900`, the two
Annex I bits. These values agree with the later Annex M diagnostics.

Do not apply this interpretation backwards indiscriminately: TI's header
history documents an older eight-bit multimode value `0xff`. The same low
byte occurs in V1 and V2 despite their different feature sets. These are
initial values before host configuration, not proof that any mode trained.

## How the loader describes memory

All five files start with `54 49 44 53 4c 01` (`TIDSL`, format 1). The
little-endian header contains a 16-bit section count at `+0x06` and a
32-bit total file length at `+0x08`. Descriptor *i* starts at `0x0c + 16*i`.

| Descriptor offset | Little-endian u32 | Interpretation |
| --- | --- | --- |
| `+0x00` | Address | Address in the loader's map, not necessarily the final execution address |
| `+0x04` | Byte count | Size of the section in memory |
| `+0x08` | File offset | Start of data in TIDSL; `0xffffffff` requests zero-fill |
| `+0x0c` | Page | Zero for non-overlay sections; otherwise the overlay number |

A **section** is a loader record, not necessarily a function or executable
module. An **overlay** is a section with a nonzero page number that can be
transferred into DSP memory when needed. The table does not name functions
or say which line modes use a page. The inventory follows the AR7 reader's
classification for these files: page-zero addresses beginning `0x00` or
`0x80` are resident code/data; other page-zero addresses are host profiles.
This last split is an address-based interpretation, not a TIDSL type field.

| DSP | Resident | Profiles | Overlays | Total sections | Resident bytes | Profile bytes | Overlay bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `au-v1` | 77 | 1 | 3 | 81 | 149,365 | 8,800 | 37,792 |
| `au-v2` | 140 | 4 | 10 | 154 | 101,184 | 24,106 | 217,312 |
| `nz-v3` | 159 | 5 | 10 | 174 | 105,593 | 33,934 | 234,880 |
| `au-2007` | 184 | 5 | 10 | 199 | 102,751 | 33,990 | 232,224 |
| `au-nz-2008` | 198 | 5 | 12 | 215 | 89,565 | 39,766 | 273,888 |

Byte counts sum descriptor sizes, not file length or simultaneous DSP RAM
use. In the last three images, a profile at `0x147f9c00` requests zero-fill
of 15,448, 15,448 and 21,160 bytes respectively. It consumes no payload
bytes. The CSV marks it `zero-fill` instead of hashing nonexistent data.

**The V1 to V2 change is a reorganization, not just an append.** The DSP file
grows by 147,856 bytes while the resident sections shrink by 48,181 bytes
and the overlays grow by 179,520 bytes. A page number alone is therefore
not a reliable identifier for the same code across releases.

## Overlay map

Sizes in bytes, sorted by page rather than physical file order. A dash
means there is no descriptor for that page. The [CSV](DLINK-DSL-502T-sections.csv)
provides the address, source file offset and SHA-256 for every section.

| Page | AU V1 | AU V2 | NZ V3 | AU 2007 | AU/NZ 2008 | 2008 descriptor address |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 18,464 | 48,160 | 52,416 | 56,128 | 59,040 | `0x14000000` |
| 2 | 6,272 | 22,656 | 25,824 | 22,752 | 24,032 | `0x1400fc00` |
| 3 | 13,056 | 43,360 | 43,200 | 42,848 | 48,864 | `0x14015c00` |
| 4 | — | 13,632 | 14,368 | 13,504 | 16,608 | `0x14022b00` |
| 5 | — | 11,200 | 11,040 | 9,664 | 9,888 | `0x14031e00` |
| 6 | — | 14,624 | 13,888 | 13,760 | 22,176 | `0x14037600` |
| 7 | — | 32 | 32 | 32 | 13,024 | `0x1403ce00` |
| 8 | — | 2,272 | 2,304 | 2,304 | 2,080 | `0x14040200` |
| 9 | — | 27,328 | 35,328 | 34,560 | 20,384 | `0x14040b00` |
| 10 | — | 34,048 | 36,480 | 36,672 | 35,840 | `0x14047700` |
| 11 | — | — | — | — | 10,432 | `0x14051300` |
| 12 | — | — | — | — | 11,520 | `0x14054300` |

- V1 stores pages 1, 2, 3 in order. The ten-page files store 1, 2, 8, 7,
  3, 4, 5, 6, 9, 10. The 2008 order is 3, 7, 1, 2, 4, 5, 6, 9, 10, 11, 12, 8.
- The only exact overlay match across the five distinct images is the
  32-byte page 7 shared by V2, NZ V3 and AU 2007. It starts `62 03 0c 00
  00 80` followed by zeros. Its purpose is unknown. The 2008 page 7 is
  substantially different.
- Pages 11 and 12 cannot explain the initial introduction of ADSL2+:
  the advertised Rev A V2 release has only ten pages. No individual page
  has been proven to implement G.992.5, Annex M or a specific training phase.

### Where the overlays execute

The descriptor addresses above are **source** addresses. A separate resident
table gives the program-memory destination and a count in 32-bit words. In
all 45 cases its original host address matches the TIDSL entry for that page.
The [transfer inventory](DLINK-DSL-502T-overlays.csv) records both sizes and
the exclusive end address. These are declared windows, not measurements of
how much data the physical hardware transferred.

The ten-page images have a particularly clear layout. Each line below is a
different way to cover the **same** program-memory interval exactly. Vertical
bars separate adjacent regions; slashes indicate alternatives at one address.

```text
AU V2:                [0x0fd60, 0x20000)     66,208 bytes
NZ V3 and AU 2007:    [0x109e0, 0x20000)     63,008 bytes

  1 or 7                       whole window
  2 | 9 or 10                  split into two regions
  8 | 4                        short prefix and remainder
  8 | 3 | 5 or 6               same prefix, remainder split again
```

For example, on V2, page 2 ends at `0x17660`, exactly where both pages 9
and 10 begin. Pages 9 and 10 each end at `0x20000`; they replace each other
without touching page 2. Pages 5 and 6 likewise share `[0x1bc00, 0x20000)`.
NZ V3 and AU 2007 have identical window boundaries despite different code.
TI's `dev_host_interface.h` history records expansion to eight pages on
2004-04-01 and two additional pages for training on 2004-04-15. This makes
9/10 plausible training pages, but the comment does not name them or assign
either to a particular standard.

The 2008 map extends down to `0x0d000`. Its layout explains how the extra
pages fit without needing separate permanent memory for each:

```text
[0x0d000, 0x20000)     77,824 bytes

  7 | 1
  7 | 2 | 10
  7 | 2 | 11 or 12 | 9
  7 | 4 | 8
  3 | 5 or 6 | 8
```

Pages 11 and 12 occupy the same 12,288-byte range, `[0x16400, 0x19400)`.
Either one followed by page 9 covers exactly the range of page 10. Page 7
now occupies `[0x0d000, 0x10400)`, not the full window as in V2. These fits
show which pages can coexist, **not** the actual order of requests. An active
page trace is needed to assign handshake, training or showtime functions.

### What V1 actually requests during activation

The separate AR7 emulator work at Git commit `b07a625` documents a partial
C62x activation trace (`tools/ar7/README.md`). This is a simulated interrupt
with explicit hardware assumptions, not a capture from a physical modem.

| V1 section | Page | File offset | Descriptor address | Known role |
| ---: | ---: | --- | --- | --- |
| 78 | 1 | `0x26f38` | `0x14fe8000` | Requested during activation |
| 79 | 2 | `0x2b758` | `0x14fed000` | Unknown |
| 80 | 3 | `0x2cfd8` | `0x14ff2000` | Unknown |

With a queued host activation request, a synthetic INT4 and the probe's
quiet register snapshot, the native mailbox handler emits `0c 01 00 00`
(overlay start, page 1). Without the request the probe observes no overlay
start. At PC `0x18948` the guest programs DMA source `0x14fe8000`, destination
`0x0001b000` and control `0x80205000`. The destination coincides with V1
section 1, a 96-byte reset routine. This is consistent with reusing startup
memory. The resident page record at `0x80010400` gives **5,120 words =
20,480 bytes = `0x5000`**, matching the low control bits. The file contains
only `0x4820` bytes for page 1. The difference is 2,016 bytes. All three V1
records specify the same `[0x1b000, 0x20000)` window despite different file
lengths. This explains the count without assuming the extra bytes are zero.
The trace stops short of DMA completion, line training or showtime. It does
not establish V2 behavior.

## How to read the resident interface

The layout reference is TI's [Sangam 07.01.00.10 driver source][hal],
particularly `dev_host_interface.h`, `dev_host_verdef.h` and
`dsl_hal_support.c`. It is a reference for the shared fields, not necessarily
the exact driver shipped in every router. Read little-endian 32-bit pointers
from file-backed resident sections. The word at DSP address `0x80000000`
points to the shared interface. Offsets below are relative to that pointer.

| Offset | Pointer target | Relevant fields |
| --- | --- | --- |
| `+0x00` | Host interface version | Four version bytes at `+0` |
| `+0x04` | Datapump version | Unix seconds at `+0`, four version bytes at `+4`, service at `+8` |
| `+0x0c` | DSP-written negotiation | Selected train mode at `+0`; a live result, not a capability list |
| `+0x10` | Host-written negotiation | Requested modes described above |
| `+0x28` | Overlay control | Three status words, then page pointers, including slot zero |
| `+0x3c` | Mailbox control | Host/DSP communication used in the V1 trace |
| `+0x50` | Profile list | CO profile base, then up to four scratch pointers in the later layout |

For each nonzero page `p` in the TIDSL file, follow the pointer at
`control + 12 + 4*p`. The resulting 12-byte record is `(host address,
word count, DSP address)`. Use the image's page numbers, not the older
header's fixed array length: the 2008 images have two more pages. The HAL
can relocate the host buffer and rewrite the address; the CSV reports the
**pre-relocation** values. Never read `4*word_count` bytes directly out of
the file: use its section length or the read can run into the next page.

The profile list also refines the CSV's broad `profile` classification.
V1's first pointer is `0x16040000` (8,800 bytes). In every later file the
first pointer is `0x147f2e00` (10,396 bytes in V2; 12,300 thereafter). The
other profile-class entries correspond to scratch pointers, not additional
CO vendor profiles. V2 has a pointer `0x147fbc00` without a matching file
section. In NZ V3 and the Gen II images the third scratch pointer is
`0x147f9c00`, exactly the zero-fill region. Do not infer a missing firmware
payload from the zero-fill marker.

## Inside the CO compatibility profiles

One profile **section** holds many compatibility **records**. Following the
CO base pointer and splitting that block at the following strides recovers
118 records across the five distinct images. Each ends in a little-endian
`profileVendorId`: zero first, then successive single-bit values without gaps.
These are TI profile selectors, not the literal G.hs vendor strings.

| Image | Section bytes | Bytes per record | Records | Highest ID |
| --- | ---: | ---: | ---: | --- |
| AU V1 | 8,800 | 440 | 20 | `0x040000` |
| AU V2 | 10,396 | 452 | 23 | `0x200000` |
| NZ V3, AU 2007, AU/NZ 2008 | 12,300 each | 492 | 25 each | `0x800000` |

The 452- and 492-byte strides agree with `DEV_HOST_coData_t` in the TI
header without and with `OHIO_SUPPORT`: the second transmit FIR array grows
from 64 to 84 signed 16-bit coefficients. The older V1 interpretation is
inferred from the repeated structure and matching tail, not a full V1 ABI.
Seven signed 16-bit values starting 28 bytes before each record's end give
first/last bins for full REVERB, REVERB and MEDLEY, then optional last MEDLEY
bin. The [CSV](DLINK-DSL-502T-profiles.csv) lists the full table in file order.

| Profile ID | First observed | Full REVERB | REVERB | MEDLEY | Optional last |
| --- | --- | --- | --- | --- | ---: |
| `0` | V1 | 0–31 | 7–31 | 7–31 | 31 |
| `0x100000` | V2 | 0–31 | 6–31 | 6–24 | 24 |
| `0x200000` | V2 | 0–31 | 7–31 in V2, 6–31 later | 6–14 | 14 |
| `0x800000` | NZ V3 | 0–63 | 7–31 | 7–31 | 56 |

The last record is the only one in these images with a full REVERB limit
above bin 31. It appears in the same three images that introduce Annex M
mask bits and diagnostics. Its extended upstream range is consistent with
Annex M, but the profile selection logic has not been traced; `0x800000` is
not itself an Annex M mode bit. These fields describe training ranges, not
a measured bit-loading table. No specific DSLAM brand is assigned.

## Reproduce the comparison

Work offline in a scratch directory. No updater needs to run and no modem
needs to be flashed. The input files are not distributed with this project.
Set `repo` to the checkout's absolute path. The legacy SquashFS reader below
is from the separate AR7 worktree; the `git show` command requires that
commit to be available locally.

### 1. Extract both Rev A generations

Use 7-Zip on the V1 router images, each in a separate directory. For B05:

```sh
dd if=DSL-502T_V1.00B05.AU.bin of=502t.sqfs bs=1 skip=498356
7z e 502t.sqfs lib/modules/ar0700xx.bin
mv ar0700xx.bin au-v1.bin
```

For B06 use `DSL-502T_V1.00B06.AU_20050801.bin` and `skip=459528`
(`0x70308`). Compare the extracted members with `cmp`.

For the original V2 updater, keep the InstallShield CABs and header together:

```sh
7z e DSL-502T_V2.00B02.AU.exe '*/data*' -r
unshield x data1.cab
git -C "$repo" show b07a625:tools/ar7/squashfs_v1.py > squashfs_v1.py
python3 squashfs_v1.py Applications/DLinkAU_DSL-502T_singleimage_kernel_fs_V2.00B02.AU \
  --output au-v2.bin
```

The V2 and later files use legacy little-endian SquashFS 1.0 with LZMA
blocks. For NZ V3, unpack the embedded ZIP to recover the router image.
For Gen II, unpack any enclosing ZIP, then the InstallShield files as above.
Run the same Python reader on each router image, naming outputs by inventory
ID. Compare the AU and NZ 2008 files before retaining one copy.

### 2. Verify hashes and regenerate the inventory

SHA-256 of extracted TIDSL files:

```text
dcc3678457d202b37cd983a56d8dd617ecc63aadac26bfcc93747004a3c84d64  au-v1.bin
72ac502c279a5ab49abd4ddd2de54dd9c616fde443d9616afc9a5a8855baacf2  au-v2.bin
1587329eb132e13506877dea3716fafae182a3a10d45a957e32a48dc054a3e15  nz-v3.bin
7b5b420c15b7875c417bf44d588f1d76371afa0fe2376da64d5f127c87ed5b2e  au-2007.bin
6d9aac313ed507edfd1b1bf3f673f6e6c45f49177cf61260f0605846af77cfec  au-nz-2008.bin
```

For the Australian transition, the input hashes are:

```text
ce41320ba61554b4d28df09b1bf89a64df88c95b229cf1e5971192b650f941bb  DSL-502T_V1.00B05.AU.bin
d78f479e616518fee3d4098e6b5bfe98c004fc5da340e0d4485f620cc0d561b6  DSL-502T_V1.00B06.AU_20050801.bin
33a6050c85fbd69b61a51b8b42dfd3e14e80290ceb67af31cf4a46742e73b630  DSL-502T_V2.00B02.AU.exe
105a3cedac4e96dc8ed802f664494a1e148e68438e80f13af879a876239f25a9  DLinkAU_DSL-502T_singleimage_kernel_fs_V2.00B02.AU
```

```sh
python3 "$repo/tools/dlink_502t_sections.py" au-v1.bin au-v2.bin nz-v3.bin \
  au-2007.bin au-nz-2008.bin > sections.csv
cmp sections.csv "$repo/docs/DLINK-DSL-502T-sections.csv"
python3 "$repo/tools/dlink_502t_sections.py" --interface au-v1.bin au-v2.bin \
  nz-v3.bin au-2007.bin au-nz-2008.bin > overlays.csv
cmp overlays.csv "$repo/docs/DLINK-DSL-502T-overlays.csv"
python3 "$repo/tools/dlink_502t_sections.py" --profiles au-v1.bin au-v2.bin \
  nz-v3.bin au-2007.bin au-nz-2008.bin > profiles.csv
cmp profiles.csv "$repo/docs/DLINK-DSL-502T-profiles.csv"
python3 - <<'PY'
from pathlib import Path
for name in ('au-v1', 'au-v2', 'nz-v3', 'au-2007', 'au-nz-2008'):
    data = Path(name + '.bin').read_bytes()
    for label in (b'ADSL2......', b'ADSL2_PLUS', b'ADSL2+ Annex M'):
        pos = data.find(label)
        print(name, label.decode(), hex(pos) if pos >= 0 else 'absent')
PY
```

The generator reads the table in file order. It checks the format, length
and section bounds, not a vendor signature. The hashes identify the inspected
bytes; they do not verify execution or negotiated line modes.

[hal]: https://mirror2.openwrt.org/sources/sangam_atm-07.01.00.10.tar.bz2
[notes]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/Release_Notes.txt
[au1]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/v1.00B05.AU/DSL-502T_V1.00B05.AU.bin
[v1b]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/v1.00B06.AU_20050801/DSL-502T_V1.00B06.AU_20050801.bin
[v2]: https://files.dlink.com.au/DSL-502T/REV_A/Firmware/v2.00B02.AU/DSL-502T_V2.00B02.AU.exe
[nz1]: https://files.dlink.com.au/DSL-502T_NZ/REV_A/Firmware/Firmware_3.00B02.NZ.20060710_EXE/
[au2]: https://files.dlink.com.au/DSL-502T-GenII/REV_C/Firmware/Firmware_V3.02B01T01.AU.20070306_EXE/
[au3]: https://files.dlink.com.au/DSL-502T-GenII/REV_C/Firmware/Firmware_V3.02B01T01.AU.20081211_EXE/
[nz3]: https://files.dlink.com.au/DSL-502T-GenII_NZ/REV_C/Firmware/Firmware_V3.02B01T01.NZ.20081204_EXE/
[tx]: https://files.dlink.com.au/DSL-502T_TX/REV_A/Firmware/
[report]: https://www.geekzone.co.nz/forums.asp?forumid=39&topicid=21336
