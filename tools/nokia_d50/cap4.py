"""Survey the Diamond Lane / Nokia D50 CAP4 line-card host object offline.

`cap4.o` (R5.1 `bin/cap4.o`, R5.1.2 `Cap4.o`) is a PowerPC ELF relocatable
that carries the RADSL host logic and six named download sets, `_a` to `_f`,
for the AT&T "Starlet" CAP transceiver. `InitPointers(port, set)` stores
the twenty blocks of one set at port-structure offsets 48–124; the order
below is that order. Nothing is extracted, executed or flashed.
"""

import argparse
import tarfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import PurePosixPath
from struct import unpack_from

from tools.nokia_d50.survey import elf_symbols

# (symbol prefix, offset in the port structure written by InitPointers)
BLOCKS = (("CmdTable", 48), ("Time_tbl", 52), ("Fill_tbl", 56), ("Delay_tbl", 60),
          ("Fun_tbl", 64), ("MEML_tbl", 68), ("MEMR_tbl", 72), ("REGL_tbl", 76),
          ("REGR_tbl", 80), ("HOSTL_tbl", 84), ("IMML_tbl", 88), ("IMMR_tbl", 92),
          ("REGLInd_tbl", 96), ("INDL_tbl", 100), ("IF_tbl", 104), ("IPU_code", 108),
          ("AVM_code", 112), ("BE_code", 116), ("TR_code", 120), ("COEF_code", 124))
SETS = "abcdef"
CODE = ("IPU_code", "AVM_code", "BE_code", "TR_code", "COEF_code")

# ParseMEMLoad (0x3455c) picks the source block from the row's memory ID
# through its jump table at 0x34670; ID 30 goes to SendSpecialROM instead.
SOURCE = {**{m: "IPU_code" for m in range(6, 16)}, 31: "TR_code", 124: "AVM_code",
          125: "BE_code", **{m: "COEF_code" for m in (5, 16, 17, 18, 19, 20, 21, 23, 24,
                                                     25, 26, 27, 80, 81, 82, 83, 84, 85, 87)}}
# GetWordSize (0x34900): bytes per chip word; every other ID is 2.
WORD = {**{m: 3 for m in (16, 17, 18, 19, 20, 21, 23, 30)}, 124: 6, 125: 6}
# A chip field of 5, 6 or 7 is replaced by the port's own byte at +140, +142, +144.
PORT_CHIP = (5, 6, 7)


@dataclass(frozen=True)
class Load:
    chip: int     # Starlet select; 5-7 mean "this port's" (see PORT_CHIP)
    memory: int   # Chip memory ID, written to Starlet register 5
    flag: int     # Byte 2; nonzero takes another path, not traced
    page: int     # Byte 3, written to Starlet register 4
    first: int    # Byte offset of the first word in the source block
    last: int     # Byte offset of the last word

    @property
    def source(self):
        return SOURCE.get(self.memory)

    @property
    def end(self):
        return self.last + WORD.get(self.memory, 2)


def loads(meml: bytes) -> list[Load]:
    """Decode MEML_tbl: 12-byte rows of chip, memory, flag, page, first, last."""
    if len(meml) % 12:
        raise ValueError("MEML table is not a whole number of 12-byte rows")
    return [Load(*meml[i:i + 4], *unpack_from(">II", meml, i + 4)) for i in range(0, len(meml), 12)]


def check(blocks: dict[str, bytes]) -> dict[str, int]:
    """Return the furthest byte each block's load rows reach; reject overruns."""
    reach = {}
    for row in loads(blocks["MEML_tbl"]):
        if row.source is None:
            continue
        size = len(blocks[row.source])
        if row.last < row.first or row.end > size or (row.end - row.first) % WORD.get(row.memory, 2):
            raise ValueError(f"row {row} does not fit {row.source} ({size} bytes)")
        reach[row.source] = max(reach.get(row.source, 0), row.end)
    return reach


def download_sets(symbols: dict[str, bytes]) -> dict[str, dict[str, bytes]]:
    """Group the symbols of each set; reject an object missing any block."""
    missing = [f"{name}_{s}" for s in SETS for name, _ in BLOCKS if f"{name}_{s}" not in symbols]
    if missing:
        raise ValueError(f"missing download blocks: {', '.join(missing[:4])}")
    return {s: {name: symbols[f"{name}_{s}"] for name, _ in BLOCKS} for s in SETS}


def placeholder(blocks: dict[str, bytes]) -> bool:
    """True for a set whose microcode blocks are only a few bytes (d and e)."""
    return sum(len(blocks[name]) for name in CODE) < 32


def digest(blocks: dict[str, bytes]) -> str:
    """SHA-256 over the blocks in InitPointers order."""
    h = sha256()
    for name, _ in BLOCKS:
        h.update(blocks[name])
    return h.hexdigest()


def from_archive(path):
    """Yield (member name, sets) for each CAP4 host object in a release archive."""
    with tarfile.open(path, "r:bz2") as tar:
        for member in tar.getmembers():
            if member.isfile() and PurePosixPath(member.name).name.lower() == "cap4.o":
                yield member.name, download_sets(elf_symbols(tar.extractfile(member).read()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="d50-fw-*.tar.bz2 archives or cap4.o files")
    for path in parser.parse_args().inputs:
        if path.endswith(".o"):
            with open(path, "rb") as f:
                found = [(path, download_sets(elf_symbols(f.read())))]
        else:
            found = list(from_archive(path))
        print(f"== {PurePosixPath(path).name}" + ("" if found else ": no cap4.o"))
        for name, sets in found:
            print(f"  {name}")
            for s, blocks in sets.items():
                sizes = " ".join(f"{n.split('_')[0]}={len(blocks[n])}" for n in CODE)
                total = sum(map(len, blocks.values()))
                if placeholder(blocks):
                    note = "placeholder"
                else:
                    reach = check(blocks)
                    full = all(reach.get(n) == len(blocks[n]) for n in CODE)
                    note = f"{len(loads(blocks['MEML_tbl']))} load rows" + (", every block loaded to its end" if full else "")
                print(f"    set {s}: {total:6} bytes  {sizes}  sha256 {digest(blocks)[:16]}  {note}")


if __name__ == "__main__":
    main()
