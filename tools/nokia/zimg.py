"""Unpack the PowerPC application from a Nokia M-series ZIMG file."""
from argparse import ArgumentParser
from bz2 import BZ2Decompressor
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from struct import unpack_from

MAX_IMAGE = 8 * 1024 * 1024


@dataclass(frozen=True)
class NokiaApp:
    version: str
    load_base: int
    entry: int
    stub_offset: int
    compressed_offset: int
    compressed_size: int
    payload: bytes


def unpack_zimg(data: bytes) -> NokiaApp:
    if len(data) < 0x100 or data[8:12] != b"ZIMG":
        raise ValueError("not a Nokia ZIMG application")
    base, entry, offset, size, expanded, stub = unpack_from(">6I", data, 0x80)
    version = data[0xa0:0xb0].split(b"\0", 1)[0]
    if not re.fullmatch(rb"Gx1x\d{4}\.R\d{2}", version):
        raise ValueError("unexpected build label")
    if not (0x100 <= stub < offset and 0 < size <= MAX_IMAGE and offset + size == len(data)
            and 0 < expanded <= MAX_IMAGE and entry >= base):
        raise ValueError("invalid image bounds")
    stream = data[offset:offset + size]
    if not re.match(rb"BZh[1-9]1AY&SY", stream):
        raise ValueError("missing bzip2 stream")
    dec = BZ2Decompressor()
    try:
        payload = dec.decompress(stream, max_length=expanded + 1)
    except (OSError, EOFError) as exc:
        raise ValueError("bad bzip2 stream") from exc
    if len(payload) != expanded or not dec.eof or dec.unused_data:
        raise ValueError("bzip2 length mismatch")
    return NokiaApp(version.decode("ascii"), base, entry, stub, offset, size, payload)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        app = unpack_zimg(args.input.read_bytes())
        if args.output:
            with args.output.open("xb") as out:
                out.write(app.payload)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"{app.version}: bzip2 @{app.compressed_offset:#x} {app.compressed_size} -> {len(app.payload)}")
    print(f"SHA256 {sha256(app.payload).hexdigest()}")


if __name__ == "__main__":
    main()
