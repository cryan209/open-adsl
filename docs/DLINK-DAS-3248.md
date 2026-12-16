# D-Link DAS-3248 exchange-side ADSL firmware

The **DSLB** record contains the DSL firmware, separate from the DSLAM's
**CTRL** host software and **DATA** image. The two D-Link releases use the
same internal DSL filename but contain different E.67 builds. The lower
numbered rev C release actually has the newer DSL build.

| Vendor download | DSL version | Embedded build date | Decoded bytes |
| --- | --- | --- | ---: |
| [DAS-3248 3.07 Annex A](https://ftp.dlink.ru/pub/IPDSLAM/DAS-3248/Firmware/3.07/) | E.67.1.69 | 2007-01-24 | 620,606 |
| [DAS-3248AC rev C 2.55 r122](https://ftp.dlink.ru/pub/IPDSLAM/DAS-3248_revC/Firmware/2.55_r122/) | E.67.1.128 | 2009-06-04 | 623,821 |

This is static analysis of the vendor files. Neither image was executed.
The results identify a central-office (ATU-C) firmware family, not a working
peer for the simulator or evidence of line synchronization.

## Hardware evidence

The rev C **MANU** record at inflated flash offset `0x420000` defines
`e_DSLME_G24 = 0` and selects `ChipType = 0`. It sets `MaxPorts = 48` and
`AdslAtucInvVendorId = "FFB5GSPN"`, consistent with Globespan/Conexant G24.
The chip and local bus lists both read `0.1`; the two base addresses in
order are `0x84a00000` and `0x84a00c00`. These are host-side configuration
values, not DSP entry points. The port lists run in opposite directions:
logical 47 through 0 against physical 0 through 47, despite a nearby comment
about a one-to-one reference board mapping.

The board identification comes from rev C. The common filename and header
layout link 3.07 to this family but do not prove identical board wiring.
Do not generalize this map to the separate DAS-3248EC.

## From vendor file to DSL payload

Despite the `.gz` suffix, the outer file has a **zlib** stream at file
offset `0x2c`. All offsets in this table are relative to the **inflated
flash image**, not the download.

| Release | CTRL | DATA | DSLB record | DSLB raw DEFLATE |
| --- | --- | --- | --- | --- |
| 3.07 | `0x60009` | `0x2c0009` | `0x340009` | `0x3400a3` |
| rev C | `0x60000` | `0x380000` | `0x440000` | `0x44009a` |

A search for `DSLB` alone also finds an earlier list of record types.
Check the tag at record `+0x08` and the filename at `+0x12`. The bytes
`68 81` at `+0x98` precede the raw stream. Starting at `+0x9a` reaches
DEFLATE end-of-stream in both files. This bypasses wrapper validation:
the next four bytes (`7ec47f3d` and `b3b4c1e4`, respectively) do not match
the decoded Adler-32 values (`9bd92b34` and `7f2c6b67`). Also, the big-endian
words at `+0x94` are 620,514 and 623,602, **not** the decoded lengths.
Do not truncate the output to those values. The hashes below establish
reproducibility, not vendor integrity or correctness of every decoded byte.

### Reproduce with Python 3

Run from the directory containing the downloads (locally
`specs/pdfs/dsl-co/`, ignored by Git). This reads both images in memory and
prints the header offsets, versions and timestamps without writing binaries.

```python
from hashlib import sha256
from pathlib import Path
import re
import zlib

images = [
    ('IP4800_FLASH_V307_IP1000_AnnexA_D-Link.bin.gz', 0x340009,
     '82c75b05245eeea708273478b4a29560bbc2125baa06313dd72104705ae2685e',
     '59bfb5a7889838bf7a8acb1f7c1faa4dcc47c45e59563453f03fa4d150a7f46e'),
    ('DAS-3248AC_revC_2.55_r122.bin.gz', 0x440000,
     '6b51080703a17bec68547d894f6640bd65a8eb66c44707456dfef470e3c2d4ef',
     'cb59b5452fcb9ba3f6e37999b015617c2c7703bf163a1a3803379bc6bef08d5d'),
]
for name, offset, source_hash, decoded_hash in images:
    source = Path(name).read_bytes()
    assert sha256(source).hexdigest() == source_hash
    record = zlib.decompress(source[0x2c:])[offset:]
    assert record[8:12] == b'DSLB'
    assert record.startswith(b'dsl_10_330000003C00000D.bin.gz~', 0x12)
    assert record[0x98:0x9a] == bytes.fromhex('68 81')
    stream = zlib.decompressobj(-15)
    payload = stream.decompress(record[0x9a:])
    assert stream.eof and sha256(payload).hexdigest() == decoded_hash
    print(name, len(payload))
    for match in re.finditer(bytes.fromhex('8000270400048050a001d400'), payload):
        i = match.start()
        version = payload[i+0x50:i+0x60].rstrip(b'\0')
        assert payload.startswith(version, i+0x256a)
        print(hex(i), version.decode(), payload[i+0x60:i+0x74].decode())
```

## Inside DSLB

Each decoded payload has four copies of the 12-byte signature above.
Relative to each signature, the version appears at `+0x50` and `+0x256a`,
and a distinct ASCII build timestamp starts at `+0x60`.

| Header | 3.07 payload offset | rev C payload offset |
| --- | --- | --- |
| 1 | `0x0` | `0x0` |
| 2 | `0xee68` | `0xeefe` |
| 3 | `0x449ec` | `0x44e78` |
| 4 | `0x74cdf` | `0x758d3` |

These are byte offsets, not load addresses. The fourth is odd in both
files. The four headers do not imply four chips, and the role of each
region is unknown.

## Host loader landmarks

For loader analysis, start with **3.07 CTRL**. Raw inflation from CTRL
`+0x9a` reaches end-of-stream after 6,619,652 output bytes. The same
operation on rev C fails with `invalid block type` in the 64-byte input
chunk starting at inflated flash offset `0x35ffda`. The following strings
are visible before that failure. Offsets here are **decoded CTRL bytes**.

| String | 3.07 | rev C (partial) |
| --- | --- | --- |
| `/sdram/dsl/` near the NVRAM path | `0x314987` | `0x2ba2ab` |
| `/nvram/bin/dslphy/` | `0x314997` | `0x2ba2bb` |
| `Loading chip %d` | `0x317eaf` | `0x2bd7cb` |

The strings identify places to trace firmware selection and per-chip
loading. They do not establish the transfer order, bus writes or which
regions run on each chip. The rev C CTRL failure is separate from DSLB:
the latter is accessible directly from the outer flash image.
