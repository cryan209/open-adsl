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
# StatusXCVR's own results, from PrintAttResult's list.
ATT_OK, ATT_NOT_SUPPORTED = 3, 6
STATUS_CODES = 29          # StatusXCVR's jump table covers status 0 to 28
BCTR, LI_R3 = 0x4e800420, 0x38600000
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


def reached(cmds: list[tuple[int, int, int]], start: int, limit: int = 400) -> list[int]:
    """Rows a script runs from `start` before it waits, exits, jumps back or leaves.

    Every row's argument is its successor: `NEXT` for the following row, a row
    number for a jump (taken by IF only when its test holds), or a wait. IF
    rows are followed both ways.
    """
    seen, todo = set(), [start]
    while todo and len(seen) < limit:
        r = todo.pop()
        if r in seen or r >= len(cmds):
            continue
        seen.add(r)
        op, _, arg = cmds[r]
        if op in EXITS or op == CONTEX or arg in WAITS or (arg <= 0xefff and arg <= r):
            continue
        if arg == NEXT or arg <= 0xefff:
            todo.append(r + 1 if arg == NEXT else arg)
            if op == IF and arg != NEXT:
                todo.append(r + 1)
    return sorted(seen)


def follow(cmds: list[tuple[int, int, int]], imm: list[tuple[int, int]], start: int,
           limit: int = 400, writes: dict[int, int] | None = None) -> Path:
    """Summarise the rows `reached` finds. `writes` maps rows to the state word
    they write (see state_writes)."""
    rows = reached(cmds, start, limit)
    loads, failures, exits, waits, rejoins, contex, tests, states = (0, *(set() for _ in range(7)))
    for r in rows:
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
    return Path(len(rows), loads, *(tuple(sorted(x)) for x in (failures, exits, waits, rejoins, contex, tests, states)))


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


# StatusXCVR answers these status requests from script variables rather than
# from the chip (port byte 140 + variable); the names are the host's list.
STATUS_VARIABLES = {1: ("ATT_LAST_FAILED_STATUS", (6,)), 13: ("ATT_RMT_CONST_REQ_STATUS", (54, 56)),
                    14: ("ATT_RMT_CONST_CAPAB_STATUS", (58, 60)), 15: ("ATT_ACTUAL_CONST_STATUS", (90, 92)),
                    16: ("ATT_ACTUAL_INTERLEAVE_STATUS", (94,)), 17: ("ATT_ACTUAL_BAUD_STATUS", (96,)),
                    18: ("ATT_RMT_VENDOR_ID_STATUS", (78,)), 19: ("ATT_RMT_SPEC_1_2_STATUS", (80, 82)),
                    20: ("ATT_RMT_SPEC_3_4_STATUS", (84, 86)), 21: ("ATT_PROTOCOL_STATUS", (98, 100)),
                    23: ("ATT_RMT_BAUD_STATUS", (108, 110)), 25: ("ATT_RMT_XMIT_POWER_STATUS", (62,)),
                    26: ("ATT_RMT_SQ_AVER_STATUS", (66,)), 27: ("ATT_RMT_GAIN_STATUS", (64, 88)),
                    # Unnamed: both printers stop at 27. Returns only bit 6 of the low byte.
                    28: ("status 28", (104,))}
# The Param* helpers ParamXCVR calls for startup and spectrum requests.
PARAM_VARIABLES = {24: "TransmitPowerToUse", 26: "WhichEndWillInitiateStartup (high byte)",
                   28: "SignalQualityMarginToUse", 30: "BaudRateToUse", 38: "InterleaveDepthToUse",
                   102: "RemoteTransmitPowerToUse", 126: "RemoteSignalQualityMarginToUse (low nibble)"}


def variable_name(var: int) -> str:
    for name, variables in STATUS_VARIABLES.values():
        if var in variables:
            return name
    return VARIABLES.get(var) or PARAM_VARIABLES.get(var) or f"var {var}"


def status_cases(code: bytes) -> list[int]:
    """Offsets into StatusXCVR's code of the case for each status. Its jump table
    follows the first bctr; each entry is relative to the table's start."""
    words = [unpack_from(">I", code, i)[0] for i in range(0, len(code) - 3, 4)]
    base = 4 * (words.index(BCTR) + 1)
    return [base + unpack_from(">i", code, base + 4 * i)[0] for i in range(STATUS_CODES)]


def empty_statuses(symbols: dict[str, bytes]) -> list[int]:
    """Status codes whose case is the common exit: StatusXCVR returns ATT_OK
    without writing anything to the caller's result."""
    code = symbols["StatusXCVR"]
    return [n for n, off in enumerate(status_cases(code))
            if unpack_from(">I", code, off)[0] == LI_R3 | ATT_OK]


def register_loads(table: bytes, index: int) -> list[tuple[int, int, int]]:
    """Decode the REGL_tbl list starting at `index`: (chip, address, value) per
    8-byte row until chip 255. ParseREGL writes each value to memory 4."""
    if len(table) % 8:
        raise ValueError("REGL table is not a whole number of 8-byte rows")
    out = []
    for i in range(8 * index, len(table), 8):
        if table[i] == 255:
            return out
        out.append((table[i], table[i + 1], unpack_from(">I", table, i + 4)[0] & 0xffff))
    raise ValueError("REGL list has no end row")


def indirects(table: bytes) -> list[tuple[int, int, int, int]]:
    """Decode INDL_tbl: (chip, memory, address, variable) per 8-byte row; ParseINDL
    writes the variable's 16-bit value to that chip word."""
    if len(table) % 8:
        raise ValueError("INDL table is not a whole number of 8-byte rows")
    return [(*table[i:i + 3], unpack_from(">I", table, i + 4)[0]) for i in range(0, len(table), 8)]


def readbacks(table: bytes) -> list[tuple[int, int, int, int, int]]:
    """Decode MEMR_tbl: (chip, memory, first, last, variable) per 16-byte row;
    ParseMEMR reads words first..last into consecutive variables."""
    if len(table) % 16:
        raise ValueError("MEMR table is not a whole number of 16-byte rows")
    return [(table[i], table[i + 1], *unpack_from(">III", table, i + 4)) for i in range(0, len(table), 16)]


def word_moves(symbols: dict[str, bytes], s: str, rows=None) -> list[tuple[int, str, int, int, str]]:
    """(row, "write" or "read", memory, address, what) for IMML, INDL, REGL and MEMR rows."""
    regl = symbols.get(f"REGL_tbl_{s}", b"")
    imml = immediates(symbols[f"IMML_tbl_{s}"])
    indl = indirects(symbols[f"INDL_tbl_{s}"])
    memr = readbacks(symbols[f"MEMR_tbl_{s}"])
    cmds = commands(symbols[f"CmdTable_{s}"])
    out = []
    for r in (range(len(cmds)) if rows is None else rows):
        op, i, _ = cmds[r]
        if op == 12:
            out.append((r, "write", imml[i][1], imml[i][2], f"0x{imml[i][3]:04x}"))
        elif op == 15:
            out.append((r, "write", indl[i][1], indl[i][2], f"var {indl[i][3]}"))
        elif op == 4:
            out.extend((r, "write", 4, a, f"0x{v:04x}") for _, a, v in register_loads(regl, i))
        elif op == 5:
            _, memory, first, last, var = memr[i]
            out.extend((r, "read", memory, a, f"var {var + 2 * k}") for k, a in enumerate(range(first, last + 1)))
    return out


def accesses(symbols: dict[str, bytes], memory: int, address: int) -> list[tuple[str, int, str, str]]:
    """Every script row in sets a, b, c and f that touches one chip word."""
    return [(s, r, kind, what) for s in "abcf" for r, kind, m, a, what in word_moves(symbols, s)
            if (m, a) == (memory, address)]


# The two doorbells: writing 0x8000 and waiting hands over to the chip.
# Memory 4 word 0x1a also holds the chip (0x2000 or 0xa000) while code loads.
IPU_CONTROL, COMMAND_BELL = (4, 0x1a), (5, 0x7f)
IPU_HOLDS, IPU_GO = ("0x2000", "0xa000"), "0x8000"


def path_starts(symbols: dict[str, bytes], s: str) -> list[int]:
    """Rows of set `s` where a script can start: CmdPnt and YAT entries and the
    row after every wait."""
    cmds = commands(symbols[f"CmdTable_{s}"])
    starts = {r for table in ("CmdPnt_tbl", "YAT_tbl") for r, t in entries(symbols[table]) if t == s}
    starts |= {r + 1 for r, (_, _, arg) in enumerate(cmds) if arg in WAITS and r + 1 < len(cmds)}
    return sorted(starts)


def doorbell_paths(symbols: dict[str, bytes]) -> list[tuple[str, int, int, tuple[int, int], bool]]:
    """(set, start, row, doorbell, held) for every path that ends by ringing a
    doorbell and waiting: held is whether the path first holds the chip
    through memory 4 word 0x1a."""
    out = []
    for s in "abcf":
        cmds = commands(symbols[f"CmdTable_{s}"])
        writes = {}
        for r, kind, m, a, what in word_moves(symbols, s):
            if kind == "write" and (m, a) in (IPU_CONTROL, COMMAND_BELL):
                writes[r] = ((m, a), what)
        for start in path_starts(symbols, s):
            rows = reached(cmds, start)
            held = False
            for r in rows:
                if r not in writes:
                    continue
                bell, what = writes[r]
                if bell == IPU_CONTROL and what in IPU_HOLDS:
                    held = True
                elif cmds[r][2] in WAITS and what == IPU_GO:
                    out.append((s, start, r, bell, held))
    return out


def waited_writes(symbols: dict[str, bytes]) -> list[tuple[str, int, int, int, str]]:
    """(set, row, memory, address, what) for every chip write whose row then
    waits, so that the chip itself picks the next row."""
    out = []
    for s in SETS:
        if f"CmdTable_{s}" not in symbols:
            continue
        cmds = commands(symbols[f"CmdTable_{s}"])
        out += [(s, r, m, a, what) for r, kind, m, a, what in word_moves(symbols, s)
                if kind == "write" and cmds[r][2] in WAITS]
    return out


def resume_restore(symbols: dict[str, bytes]) -> tuple[int, dict[int, int]]:
    """The CO row after request 17's 0x27 write, and the {memory 15 address:
    variable} map it reads back. Only the chip's next-state answer leads there."""
    row = entries(symbols["CmdPnt_tbl"])[REQUEST_CMDPNT[17][0]][0] + 1
    rows = reached(commands(symbols["CmdTable_a"]), row)
    return row, {a: int(what.split()[1]) for _, k, m, a, what in word_moves(symbols, "a", rows)
                 if k == "read" and m == 15}


def save_and_restore(symbols: dict[str, bytes]) -> tuple[dict[int, int], dict[int, int]]:
    """{memory 15 address: variable} written by request 13's CO script and read
    back by request 15's CO script."""
    cmdpnt = entries(symbols["CmdPnt_tbl"])
    cmds = commands(symbols["CmdTable_a"])
    maps = []
    for n, kind in ((REQUEST_CMDPNT[13][340][0], "write"), (REQUEST_CMDPNT[15][0], "read")):
        rows = reached(cmds, cmdpnt[n][0])
        maps.append({a: int(what.split()[1]) for _, k, m, a, what in word_moves(symbols, "a", rows)
                     if k == kind and m == 15})
    return maps[0], maps[1]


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
            print("  StatusXCVR returns ATT_OK with no result for status " +
                  ", ".join(str(n) for n in empty_statuses(symbols)))
            print("  CmdPnt entries no request selects: " + ", ".join(
                f"{n} ({cmdpnt[n][1]}:{cmdpnt[n][0]})" for n in unreached(symbols)))
            for address in (0x1f, 0x20, 0x27, 0x2d):
                print(f"  memory 5 word 0x{address:02x}: " + "; ".join(
                    f"{s}:{r} {kind} {what}" + (f" ({variable_name(int(what.split()[1]))})" if what.startswith("var") and variable_name(int(what.split()[1])) != what else "")
                    for s, r, kind, what in accesses(symbols, 5, address)))
            saved, restored = save_and_restore(symbols)
            same = [a for a in saved if restored.get(a) == saved[a]]
            print(f"  request 13 saves {len(saved)} variables in memory 15, request 15 restores {len(restored)}; "
                  f"{len(same)} match (0x{min(same):x}-0x{max(same):x})")
            for a in sorted(set(saved) | set(restored)):
                if saved.get(a) != restored.get(a):
                    print(f"    0x{a:x}: saved from {variable_name(saved[a]) if a in saved else '-'}, "
                          f"restored into {variable_name(restored[a]) if a in restored else '-'}")
            waited = {}
            for s, r, m, a, what in waited_writes(symbols):
                waited.setdefault((m, a), []).append(f"{s}:{r}={what}")
            paths = doorbell_paths(symbols)
            for bell in (IPU_CONTROL, COMMAND_BELL):
                mine = [p for p in paths if p[3] == bell]
                print(f"  memory {bell[0]} word 0x{bell[1]:02x} doorbell: {len(mine)} paths, "
                      f"{sum(p[4] for p in mine)} hold the chip first" +
                      ("; unheld: " + ", ".join(f"{s}:{start}" for s, start, _, _, held in mine if not held)
                       if 0 < sum(not p[4] for p in mine) <= 8 else ""))
            print("  chip writes the script then waits on: " + "; ".join(
                f"memory {m} word 0x{a:02x} x{len(v)}" + ("" if len(v) > 8 else f" ({' '.join(v)})")
                for (m, a), v in sorted(waited.items())))
            row, back = resume_restore(symbols)
            off = [a for a in saved if back.get(a) != saved[a]]
            print(f"  a:{row} (after request 17's wait) reads memory 15 words 0x{min(back):x}-0x{max(back):x} back; "
                  f"differs from the save at " + ", ".join(f"0x{a:x}" for a in off))
            print("  YAT entries followed to their first wait, exit or backward jump:")
            for i, row, s, path in states(symbols):
                print(f"    {i:2} {s}:{row:<5} {describe(s, path)}")


if __name__ == "__main__":
    main()
