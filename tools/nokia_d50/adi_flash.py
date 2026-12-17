"""Decode the Nokia D50 DMT4's embedded ADI CO upgrade, offline only."""

import argparse
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from
from zlib import crc32


@dataclass(frozen=True)
class Sector:
    address: int
    data: bytes


@dataclass(frozen=True)
class Upgrade:
    sectors: tuple[Sector, ...]
    trailer: bytes
    padding: bytes

    def serialize(self) -> bytes:
        return (pack(">H", len(self.sectors))
                + b"".join(pack(">I", s.address) + s.data for s in self.sectors)
                + self.trailer + self.padding)

    def mailbox_frames(self):
        """Yield 16-byte host mailbox messages, without I/O or reply simulation."""
        prefix = b"\x53\x5c"
        for sector in self.sectors:
            yield pack(">HHHIHI", 0x535c, 0x4310, 0, sector.address, 0,
                       crc32(sector.data))
            for offset in range(0, 252, 14):
                yield prefix + sector.data[offset:offset + 14]
            yield prefix + sector.data[252:] + bytes(10)
        yield pack(">HH", 0x535c, 0x4210) + bytes(8) + self.trailer


def parse(blob: bytes) -> Upgrade:
    """Read records in transfer order; do not reorder or fill flash holes."""
    if len(blob) < 6:
        raise ValueError("truncated upgrade")
    count, = unpack_from(">H", blob)
    end = 2 + count * 260
    if count == 0 or end + 4 > len(blob):
        raise ValueError("invalid sector count or truncated upgrade")
    sectors = []
    seen = set()
    for offset in range(2, end, 260):
        address, = unpack_from(">I", blob, offset)
        if address % 256 or address in seen:
            raise ValueError("unaligned or duplicate sector address")
        seen.add(address)
        sectors.append(Sector(address, blob[offset + 4:offset + 260]))
    trailer, padding = blob[end:end + 4], blob[end + 4:]
    if any(padding):
        raise ValueError("nonzero bytes after completion trailer")
    return Upgrade(tuple(sectors), trailer, padding)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("image", type=Path, help="local co_flash_data dump")
    args = cli.parse_args()
    blob = args.image.read_bytes()
    image = parse(blob)
    frames = tuple(image.mailbox_frames())
    extent = max(sector.address for sector in image.sectors) + 256
    print(f"{len(image.sectors)} sectors, {256 * len(image.sectors)} data bytes, "
          f"address extent {extent:#x}")
    print(f"completion trailer: {image.trailer.hex(' ')}; padding: {len(image.padding)} bytes")
    print(f"offline mailbox frames: {len(frames)}; sha256: {sha256(b''.join(frames)).hexdigest()}")


if __name__ == "__main__":
    main()
