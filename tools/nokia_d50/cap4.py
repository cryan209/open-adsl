"""Survey the Diamond Lane / Nokia D50 CAP4 line-card host object offline.

`cap4.o` (R5.1 `bin/cap4.o`, R5.1.2 `Cap4.o`) is a PowerPC ELF relocatable
that carries the RADSL host logic and six named download sets, `_a` to `_f`,
for the AT&T "Starlet" CAP transceiver. `InitPointers(port, set)` stores
the twenty blocks of one set at port-structure offsets 48–124; the order
below is that order. Nothing is extracted, executed or flashed.
"""

from __future__ import annotations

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


# ATT request codes (the host's own list) and the RADSL symbol-rate codes.
REQUESTS = {0: "startup", 2: "abort", 3: "disconnect", 5: "spectrum", 6: "analog loopback",
            7: "digital loopback", 8: "download", 19: "BERT start", 20: "BERT stop"}
BAUD = {0x00: 340, 0x01: 680, 0x03: 952, 0x06: 136}
# ParamXCVR (0x32ab8), request 5 with record byte 0 clear: the jump table at
# 0x32d88 turns BaudRateToUse into a CmdPnt_tbl number.
SPECTRUM_CMDPNT = {340: 2, 680: 11, 952: 12, 136: 13}
STARTUP_CMDPNT = (0, 1)   # request 0, record byte 0: 0 = CO, 1 = CPE
# Record byte 0 is the port's role. InitPortStruct reads PBDAT (IMMR+0xac4)
# bit 0x200, PB22: clear calls SctSetupForOperationAsCpe, set calls ...AsCo.
ROLE_SETUP = {"CO": "SctSetupForOperationAsCo", "CPE": "SctSetupForOperationAsCpe"}
BRANCH = (0xfff4, 0xfff3)  # GetNextState consults YAT_tbl after these arguments
CONTEX = 17


def entries(table: bytes) -> list[tuple[int, str | None]]:
    """Decode CmdPnt_tbl or YAT_tbl: 8-byte rows of start row and set number."""
    if len(table) % 8:
        raise ValueError("entry table is not a whole number of 8-byte rows")
    out = []
    for i in range(0, len(table), 8):
        row, number = unpack_from(">IB", table, i)
        out.append((None, None) if row == 0xffff else (row, SETS[number]))
    return out


def commands(table: bytes) -> list[tuple[int, int, int]]:
    """Decode CmdTable: (opcode, index, argument) per 12-byte row."""
    if len(table) % 12:
        raise ValueError("command table is not a whole number of 12-byte rows")
    return [(table[i], *unpack_from(">II", table, i + 4)) for i in range(0, len(table), 12)]


def transfers(symbols: dict[str, bytes]) -> list[tuple[str, int, str, int, str]]:
    """Every script row that leaves its set: (set, row, kind, YAT entry, target set)."""
    yat = entries(symbols["YAT_tbl"])
    out = []
    for s in SETS:
        for r, (op, index, arg) in enumerate(commands(symbols[f"CmdTable_{s}"])):
            if op == CONTEX:
                out.append((s, r, "CONTEX", index, yat[index][1]))
            elif arg in BRANCH:
                out.extend((s, r, "branch", i, target) for i, (_, target) in enumerate(yat)
                           if target is not None)
    return out


def record_stores(code: bytes) -> dict[int, int]:
    """Constant byte stores through the record pointer in a setup routine.

    Follows `li rD, imm` and `stb rD, off(r9)` after `lwz r9, 316(r3)`, the
    pattern of SctSetupForOperationAsCo/Cpe. Returns {record offset: value}.
    """
    consts, base, out = {}, False, {}
    for i in range(0, len(code) - 3, 4):
        word, = unpack_from(">I", code, i)
        op, rd, ra, imm = word >> 26, (word >> 21) & 31, (word >> 16) & 31, word & 0xffff
        if op == 14 and ra == 0:                  # li rD, imm
            consts[rd] = imm - 0x10000 if imm & 0x8000 else imm
        elif op == 32 and rd == 9 and ra == 3:    # lwz r9, off(r3)
            base = imm == 316
        elif op == 38 and ra == 9 and base and rd in consts:   # stb rS, off(r9)
            out[imm] = consts[rd] & 0xff
    return out


def roles(symbols: dict[str, bytes]) -> dict[str, dict[int, int]]:
    """Startup record defaults written for each port role."""
    return {role: record_stores(symbols[name]) for role, name in ROLE_SETUP.items()}


def objects(path):
    """Yield (member name, symbols) for each CAP4 host object in a release archive."""
    with tarfile.open(path, "r:bz2") as tar:
        for member in tar.getmembers():
            if member.isfile() and PurePosixPath(member.name).name.lower() == "cap4.o":
                yield member.name, elf_symbols(tar.extractfile(member).read())


def from_archive(path):
    """Yield (member name, sets) for each CAP4 host object in a release archive."""
    for name, symbols in objects(path):
        yield name, download_sets(symbols)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="d50-fw-*.tar.bz2 archives or cap4.o files")
    for path in parser.parse_args().inputs:
        if path.endswith(".o"):
            with open(path, "rb") as f:
                found = [(path, elf_symbols(f.read()))]
        else:
            found = list(objects(path))
        print(f"== {PurePosixPath(path).name}" + ("" if found else ": no cap4.o"))
        for name, symbols in found:
            sets = download_sets(symbols)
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
            cmdpnt = entries(symbols["CmdPnt_tbl"])
            print("  spectrum request by symbol rate: " + ", ".join(
                f"{baud} kbaud -> CmdPnt {n} (set {cmdpnt[n][1]} row {cmdpnt[n][0]})"
                for baud, n in sorted(SPECTRUM_CMDPNT.items())))
            defaults = roles(symbols)
            print("  startup entries: " + ", ".join(
                f"{role} (record byte 0 = {defaults[role][0]}) CmdPnt {n} set {cmdpnt[n][1]} row {cmdpnt[n][0]}"
                for role, n in zip(ROLE_SETUP, STARTUP_CMDPNT)))
            yat = entries(symbols["YAT_tbl"])
            print("  YAT_tbl: " + ", ".join(f"{i}={s}:{row}" for i, (row, s) in enumerate(yat)))
            branches = sorted({(s, row) for s, row, kind, _, _ in transfers(symbols) if kind == "branch"})
            print("  chip-state branches: " + ", ".join(f"{s}:{row}" for s, row in branches))
            for s, row, kind, index, target in transfers(symbols):
                if kind == "CONTEX":
                    print(f"  set {s} row {row:4} CONTEX -> YAT {index:2}: set {target} row {yat[index][0]}")


if __name__ == "__main__":
    main()
