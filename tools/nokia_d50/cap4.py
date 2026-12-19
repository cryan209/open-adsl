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

# ParamXCVR's CmdPnt choice for the other requests, as (CO, CPE). Requests 13,
# 16 and 22 also depend on BaudRateToUse; None means no entry, so ParamXCVR
# returns 5 (ATT_FAIL), and an empty CmdPnt_tbl entry returns 6.
REQUEST_CMDPNT = {
    2: (9, 9), 3: (9, 9), 6: (7, 7), 7: (8, 8), 8: (4, 4),
    13: {340: (40, 41), 680: (42, 43), 952: (44, 45)},
    14: (42, 43), 15: (21, 22),
    16: {340: (34, 35), 680: (36, 37), 952: (38, 39)},
    17: (36, 37), 18: None, 19: (5, 5), 20: (6, 6), 21: None,
    22: {340: (40, 41), 680: (42, 43), 952: (44, 45)},
    23: (10, 10), 24: (46, None)}
# ParamXCVR's jump table at 0x32f3c: these requests skip ParamBitFields,
# ParamConstellation and the other Param* calls, so they run on the variables
# the last startup or spectrum request left.
KEEP_PARAMETERS = (2, 3, 8, *range(13, 24))
# Who can issue a request: ValidateCommandValue (0x12e14) for the `sec` debug
# command, and SctCommonCommandMsgHandler's message-type table (0x84f4).
SEC_REQUESTS = (2, 3, 5, 6, 7, 8, *range(13, 23))
MESSAGE_REQUESTS = {10: 2, 12: 3, 14: 19, 16: 20, 18: 6, 20: 7, 22: 5}
# Starlet memory 5, word 0x6a holds the operational state that
# PrintOperationalStateStatus names; bit 8 is set while a BERT runs.
STATE_WORD = (5, 0x6a)
OP_STATES = {0: "ATT_IDLE_OP", 1: "ATT_DATA_OP", 2: "ATT_STBY_OP", 8: "ATT_BOOTUP_LOAD",
             16: "ATT_HANDSHAKE_OP", 24: "ATT_TRAINING_OP", 25: "ATT_STBY_CONFIG_OP",
             32: "ATT_RMT_GO_STBY_OP", 33: "ATT_RMT_GO_WARM_OP", 34: "ATT_RMT_GO_FULL_OP",
             35: "ATT_PRE_STBY_OP", 128: "ATT_LL_TEST_OP", 131: "ATT_DL_TEST_OP",
             132: "ATT_TX_TEST_OP"}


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


# StartXcvrCmd's opcode table (0x342b4): opcodes 1, 2 and 18 end the script and
# return this value from ExecuteXCVR. During startup the host treats 0 as
# training complete, 8 as a failed startup (minor error, then abort) and 1 as
# a major error. The names are the host's ATT result list.
EXITS = {1: 0, 2: 1, 18: 8}
RESULTS = {0: "ATT_COMPLETE_PASS", 1: "ATT_COMPLETE_FAIL", 8: "ATT_ILLEGAL_PARAM"}
NEXT = 0xffff
WAITS = range(0xfff3, 0xffff)   # select a Starlet and wait for its next state word
MEMLOAD, IMMR, IF = 6, 13, 16
# IMMR rows store a 16-bit script variable at port+140+offset; IF rows test one.
# Variable 6 is what StatusXCVR returns for ATT_LAST_FAILED_STATUS (1), and
# PrintLastFailedStatus names its values; 241-250 print "Undocumented Value".
FAILURE_VAR = 6
FAILURES = {0: "No Failure", 240: "ATT_RESERVED_ILLEGAL", 251: "ATT_CP_BAUD_ILLEGAL",
            252: "ATT_CP_CONST_ILLEGAL", 253: "ATT_MODE_ILLEGAL",
            254: "ATT_ACTUAL_DWN_CONST_ILLEGAL", 255: "ATT_ACTUAL_UP_CONST_ILLEGAL"}
# Who writes the variables the startup IF rows test: InitSTARInterrupt (22),
# ParamConstellation (32, 34) and ParamBitFields (114-124, 132), whose bits
# follow the host's BitFieldSettings legend. IMMR rows set 0-6 and 130.
VARIABLES = {0: "chip select (+140)", 2: "chip select (+142)", 4: "chip select (+144)",
             6: "last failure", 22: "Starlet interrupt enabled",
             32: "DownConstellationToUse", 34: "UpConstellationToUse",
             114: "FIX_BIT (0x80)", 116: "PWR_DN (0x02, CO only)", 118: "standby enable (0x40)",
             120: "crystal clock (0x04)", 122: "line driver (0x01)", 124: "CP filter (0x20)",
             130: "CPE retry flag", 132: "CO filter (0x10, CO only)"}
COMPARE = ("==", "!=", "<", ">", ">=", "<=")   # ParseIF's table at 0x35844


def assignments(table: bytes) -> list[tuple[int, int]]:
    """Decode IMMR_tbl: (variable offset, 16-bit value) per 8-byte row."""
    if len(table) % 8:
        raise ValueError("IMMR table is not a whole number of 8-byte rows")
    return [(var, value & 0xffff) for var, value in
            (unpack_from(">II", table, i) for i in range(0, len(table), 8))]


def conditions(table: bytes) -> list[tuple[int, str, int, bool]]:
    """Decode IF_tbl: (variable, comparison, operand, operand is a variable).

    ParseIF jumps to the row's argument when the comparison holds and
    otherwise steps to the next row.
    """
    if len(table) % 12:
        raise ValueError("IF table is not a whole number of 12-byte rows")
    out = []
    for i in range(0, len(table), 12):
        var, operand = unpack_from(">II", table, i)
        flags = table[i + 8]
        out.append((var, COMPARE[flags & 0x7f], operand, bool(flags & 0x80)))
    return out


@dataclass(frozen=True)
class Path:
    rows: int                 # rows reached
    loads: int                # MEMLoad rows among them
    failures: tuple           # last-failure values stored
    exits: tuple              # script results reached
    waits: tuple              # rows that hand over to the chip
    rejoins: tuple            # rows reached by a backward jump
    contex: tuple             # YAT entries left through by CONTEX
    tests: tuple = ()         # IF_tbl rows tested on the way
    states: tuple = ()        # operational-state words written on the way


def follow(cmds: list[tuple[int, int, int]], imm: list[tuple[int, int]], start: int,
           limit: int = 400, writes: dict[int, int] | None = None) -> Path:
    """Walk a script from one row until it waits, exits, jumps back or leaves.

    Every row's argument is its successor: `NEXT` for the following row, a row
    number for a jump (taken by IF only when its test holds), or a wait. IF
    rows are followed both ways. `writes` maps rows to the state word they
    write (see state_writes).
    """
    seen, todo = set(), [start]
    loads, failures, exits, waits, rejoins, contex, tests, states = (0, *(set() for _ in range(7)))
    while todo and len(seen) < limit:
        r = todo.pop()
        if r in seen or r >= len(cmds):
            continue
        seen.add(r)
        op, index, arg = cmds[r]
        loads += op == MEMLOAD
        if op == IF:
            tests.add(index)
        if writes and r in writes:
            states.add(writes[r])
        if op == IMMR and imm[index][0] == FAILURE_VAR:
            failures.add(imm[index][1])
        if op in EXITS:
            exits.add(EXITS[op])
        elif op == CONTEX:
            contex.add(index)
        elif arg in WAITS:
            waits.add(r)
        elif arg <= 0xefff and arg <= r:
            rejoins.add(arg)
        elif arg == NEXT or arg <= 0xefff:
            todo.append(r + 1 if arg == NEXT else arg)
            if op == IF and arg != NEXT:
                todo.append(r + 1)
    return Path(len(seen), loads, *(tuple(sorted(x)) for x in (failures, exits, waits, rejoins, contex, tests, states)))


def states(symbols: dict[str, bytes]) -> list[tuple[int, int, str, Path]]:
    """Follow every YAT_tbl entry: (entry, row, set, path)."""
    out = []
    for i, (row, s) in enumerate(entries(symbols["YAT_tbl"])):
        if row is not None:
            cmds = commands(symbols[f"CmdTable_{s}"])
            out.append((i, row, s, follow(cmds, assignments(symbols[f"IMMR_tbl_{s}"]), row)))
    return out


def test_text(condition: tuple[int, str, int, bool]) -> str:
    var, compare, operand, is_var = condition
    name = lambda v: VARIABLES.get(v, f"var {v}")
    return f"{name(var)} {compare} {name(operand) if is_var else operand}"


def describe(s: str, path: Path) -> str:
    parts = [f"{path.rows} rows, {path.loads} loads"]
    parts += [f"last failure {v} ({FAILURES.get(v, 'Undocumented Value')})" for v in path.failures if v]
    parts += [f"state {state_text(v)}" for v in path.states]
    parts += [f"ends {r} ({RESULTS[r]})" for r in path.exits]
    parts += [f"waits at {s}:{r}" for r in path.waits]
    parts += [f"rejoins {s}:{r}" for r in path.rejoins]
    parts += [f"CONTEX {i}" for i in path.contex]
    return "; ".join(parts)


def immediates(table: bytes) -> list[tuple[int, int, int, int]]:
    """Decode the first word of each 9-byte IMML_tbl row: (chip, memory, address, value).

    For 16-bit memories ParseIMML writes byte 2 to register 4, byte 1 to
    register 5 and then the word, low byte first.
    """
    if len(table) % 9:
        raise ValueError("IMML table is not a whole number of 9-byte rows")
    return [(table[i], table[i + 1], table[i + 2], table[i + 3] | table[i + 4] << 8)
            for i in range(0, len(table), 9)]


def state_writes(symbols: dict[str, bytes], s: str) -> list[tuple[int, int]]:
    """(row, value) for every IMML row of set s that writes the operational-state word."""
    imm = immediates(symbols[f"IMML_tbl_{s}"])
    return [(r, imm[i][3]) for r, (op, i, _) in enumerate(commands(symbols[f"CmdTable_{s}"]))
            if op == 12 and imm[i][1:3] == STATE_WORD]


def state_text(value: int) -> str:
    name = OP_STATES.get(value & 0xff, f"state {value & 0xff}")
    return name + (" + BERT" if value & 0x100 else "")


def request_entries(request: int) -> list[tuple[str, int | None, int | None]]:
    """(symbol rate or "", CO CmdPnt, CPE CmdPnt) for one request."""
    choice = REQUEST_CMDPNT.get(request)
    if choice is None:
        return [("", None, None)]
    if isinstance(choice, dict):
        return [(f"{baud} kbaud", *pair) for baud, pair in choice.items()]
    return [("", *choice)]


def unreached(symbols: dict[str, bytes]) -> list[int]:
    """CmdPnt_tbl entries with a script that no ParamXCVR request selects."""
    used = {*STARTUP_CMDPNT, *SPECTRUM_CMDPNT.values(), 3, 16, 17}   # CPE and odd spectrum codes
    for request in REQUEST_CMDPNT:
        for _, co, cpe in request_entries(request):
            used.update(n for n in (co, cpe) if n is not None)
    return [n for n, (row, _) in enumerate(entries(symbols["CmdPnt_tbl"])) if row is not None and n not in used]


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
            conds = conditions(symbols["IF_tbl_a"])
            for role, n in zip(ROLE_SETUP, STARTUP_CMDPNT):
                row = cmdpnt[n][0]
                path = follow(commands(symbols["CmdTable_a"]), assignments(symbols["IMMR_tbl_a"]), row)
                print(f"  {role} startup a:{row} to its first wait: {describe('a', path)}")
                for t in path.tests:
                    print(f"    IF {t:2}: {test_text(conds[t])}")
            print("  requests (CO / CPE scripts to their first wait, exit or backward jump):")
            for request in sorted(REQUEST_CMDPNT):
                who = ", ".join(w for w, ok in (("sec", request in SEC_REQUESTS),
                                                ("messages", request in MESSAGE_REQUESTS.values())) if ok)
                params = "keeps parameters" if request in KEEP_PARAMETERS else "loads parameters"
                print(f"    {request:2} {REQUESTS.get(request, 'unnamed')}; issued by {who or 'nothing'}; {params}")
                for rate, *pair in request_entries(request):
                    for role, n in zip(ROLE_SETUP, pair):
                        label = f"      {rate + ' ' if rate else ''}{role}: "
                        if n is None or cmdpnt[n][0] is None:
                            print(label + ("no CmdPnt (ATT_FAIL)" if n is None else f"CmdPnt {n} empty (ATT_NOT_SUPPORTED)"))
                            continue
                        row, s = cmdpnt[n]
                        path = follow(commands(symbols[f"CmdTable_{s}"]), assignments(symbols[f"IMMR_tbl_{s}"]),
                                      row, writes=dict(state_writes(symbols, s)))
                        print(label + f"CmdPnt {n} {s}:{row}: {describe(s, path)}")
            print("  CmdPnt entries no request selects: " + ", ".join(
                f"{n} ({cmdpnt[n][1]}:{cmdpnt[n][0]})" for n in unreached(symbols)))
            print("  YAT entries followed to their first wait, exit or backward jump:")
            for i, row, s, path in states(symbols):
                print(f"    {i:2} {s}:{row:<5} {describe(s, path)}")


if __name__ == "__main__":
    main()
