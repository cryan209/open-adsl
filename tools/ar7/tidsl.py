"""Inspect TI AR7 line-DSP images without executing the router or DSP."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from struct import Struct

HEADER = Struct("<6sHI")
ENTRY = Struct("<4I")
ZERO_FILL = 0xFFFFFFFF


@dataclass(frozen=True)
class Section:
    address: int
    size: int
    offset: int
    page: int

    @property
    def kind(self) -> str:
        if self.page:
            return "overlay"
        return "resident" if self.address >> 24 in (0, 0x80) else "profile"


@dataclass(frozen=True)
class Image:
    data: bytes
    sections: tuple[Section, ...]

    def payload(self, section: Section) -> bytes:
        if section.offset == ZERO_FILL:
            return bytes(section.size)
        return self.data[section.offset:section.offset + section.size]

    def read_resident(self, addr: int, size: int) -> bytes:
        """Return a mapped resident range; never fall through to an overlay."""
        for sec in self.sections:
            if sec.kind == "resident" and sec.address <= addr and addr + size <= sec.address + sec.size:
                if sec.offset == ZERO_FILL:
                    return bytes(size)
                start = sec.offset + addr - sec.address
                return self.data[start:start + size]
        raise ValueError(f"unmapped DSP range {addr:#010x}+{size:#x}")


def parse(data: bytes) -> Image:
    if len(data) < HEADER.size + 2:
        raise ValueError("truncated header")
    sig, count, declared_len = HEADER.unpack_from(data)
    if sig != b"TIDSL\x01":
        raise ValueError("not a revision-1 TIDSL image")
    if declared_len != len(data):
        raise ValueError("declared length does not match file size")
    start = HEADER.size + ENTRY.size * count
    end = len(data) - 2
    if not count or start > end:
        raise ValueError("invalid section table size")
    sections = tuple(Section(*row) for row in ENTRY.iter_unpack(data[HEADER.size:start]))
    for s in sections:
        if not s.size or s.address + s.size > 1 << 32:
            raise ValueError("invalid DSP address range")
        if s.offset == ZERO_FILL and s.kind == "overlay":
            raise ValueError("zero-fill overlay not supported by this reader")
        if s.offset != ZERO_FILL and not (start <= s.offset <= end - s.size):
            raise ValueError("section points outside image payload")
    # Keep the on-disk trailer opaque: actual payloads end two bytes before EOF.
    return Image(data, sections)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    parser.add_argument("--vectors", type=Path, help="write resident bytes 0x00..0xff")
    parser.add_argument("--sections", action="store_true")
    args = parser.parse_args()
    try:
        image = parse(args.firmware.read_bytes())
        vectors = image.read_resident(0, 0x100)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"TIDSL v1, {len(image.data)} bytes, {len(image.sections)} sections")
    print(", ".join(f"{kind}={count}" for kind, count in sorted(Counter(s.kind for s in image.sections).items())))
    print(f"Reset bytes: {vectors[:32].hex(' ', 4)}")
    if args.sections:
        for s in image.sections:
            print(f"{s.kind:8s} {s.address:08x} {s.size:08x} {s.offset:08x} page={s.page}")
    if args.vectors:
        args.vectors.write_bytes(vectors)


if __name__ == "__main__":
    main()
