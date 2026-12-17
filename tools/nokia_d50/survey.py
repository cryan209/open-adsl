"""Compare Nokia D50 release archives offline: ADI flash data and TI DSP images.

Reads each .tar.bz2 in memory; nothing is extracted, executed or flashed.
"""

import argparse
import tarfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
from struct import unpack_from

SHT_SYMTAB, SHT_NOBITS = 2, 8
STM_MAGIC = b"\x1f\xc0"
STM_HEADER = 32


def elf_symbols(raw: bytes) -> dict[str, bytes]:
    """Return the bytes of each sized, section-defined symbol in a big-endian ELF32 object."""
    if raw[:6] != b"\x7fELF\x01\x02":
        raise ValueError("not a big-endian ELF32 file")
    sh_off, = unpack_from(">I", raw, 0x20)
    entsize, count = unpack_from(">HH", raw, 0x2e)
    sections = [unpack_from(">IIIIIIIIII", raw, sh_off + i * entsize) for i in range(count)]
    found = {}
    for sec in sections:
        if sec[1] != SHT_SYMTAB:
            continue
        strtab = sections[sec[6]][4]
        for j in range(sec[5] // 16):
            name, value, size, _, _, index = unpack_from(">IIIBBH", raw, sec[4] + j * 16)
            if not size or not 0 < index < count:
                continue
            target = sections[index]
            if value + size > target[5]:
                raise ValueError("symbol extends past its section")
            label = raw[strtab + name:raw.index(b"\0", strtab + name)].decode()
            found[label] = (bytes(size) if target[1] == SHT_NOBITS
                            else raw[target[4] + value:target[4] + value + size])
    return found


@dataclass(frozen=True)
class StmImage:
    kind: int          # Header bytes 2-3, big-endian; meaning unverified.
    label: str         # For example "14-POTS".
    payload: int       # Bytes after the 32-byte header.
    version: str       # First NUL-terminated string in the payload.
    built: str         # Build timestamp string that follows it.


def stm_header(raw: bytes) -> StmImage:
    """Parse the 32-byte Dmt8a4 .stm header; reject a length that does not match."""
    if len(raw) < STM_HEADER + 8 or raw[:2] != STM_MAGIC:
        raise ValueError("not a Dmt8a4 .stm image")
    payload, = unpack_from("<I", raw, 16)
    if payload != len(raw) - STM_HEADER:
        raise ValueError(f"payload length {payload} does not match file")
    version = raw[32:40].split(b"\0")[0].decode("ascii")
    built = raw[40:72].split(b"\0")[0].decode("ascii")
    return StmImage(unpack_from(">H", raw, 2)[0], raw[4:12].split(b"\0")[0].decode("ascii"),
                    payload, version, built)


def survey(path):
    """Yield (member, description) for the DSL card payloads in one release archive."""
    with tarfile.open(path, "r:bz2") as tar:
        for member in sorted(tar.getmembers(), key=lambda m: m.name.lower()):
            name = PurePosixPath(member.name).name
            lower = name.lower()
            if not member.isfile():
                continue
            if lower == "dmt4.o":
                symbols = elf_symbols(tar.extractfile(member).read())
                blob = symbols.get("co_flash_data")
                yield name, ("co_flash_data missing" if blob is None
                             else f"co_flash_data {len(blob)} bytes sha256 {sha256(blob).hexdigest()}")
            elif lower.endswith(".stm"):
                image = stm_header(tar.extractfile(member).read())
                yield name, (f"stm {image.label} kind {image.kind:#06x} payload {image.payload}"
                             f" version {image.version!r} built {image.built}")
            elif lower.startswith(("dmt", "shdsl", "sdsl", "idsl", "cap")) and lower.endswith((".o", ".rbf")):
                data = tar.extractfile(member).read()
                yield name, f"{len(data)} bytes sha256 {sha256(data).hexdigest()[:16]}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archives", nargs="+", help="d50-fw-*.tar.bz2 release archives")
    for path in parser.parse_args().archives:
        print(f"== {PurePosixPath(path).name}")
        for name, text in survey(path):
            print(f"  {name:16} {text}")


if __name__ == "__main__":
    main()
