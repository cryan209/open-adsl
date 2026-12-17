"""Load map and C6000 disassembly of the Nokia D50 DMT8A4 (TI) .stm DSP images.

Offline only. The POTS modem (`dmt8a4co.stm`) and diagnostics
(`dmt8a4od.stm`) images are load tables for a little-endian TMS320C6000
DSP; the OAM image is ARM code in a different layout and is rejected here.
Disassembly needs Capstone 5 (TMS320C64x decoder, a superset of C62x).
"""

import argparse
import re
from dataclasses import dataclass
from struct import unpack_from

from tools.nokia_d50.survey import StmImage, stm_header

TABLE = 0x40          # First load record.
OFFSET_BASE = 0x34    # Record offsets count from this file byte.
PROGRAM_END = 0x01800000
DATA_SPACE = 0x80000000

# TMS320C620x/C670x peripheral register blocks (SPRU190).
PERIPHERALS = (
    (0x01800000, "EMIF"),
    (0x01840000, "DMA"),
    (0x01880000, "HPI"),
    (0x018c0000, "McBSP0"),
    (0x01900000, "McBSP1"),
    (0x01940000, "Timer0"),
    (0x01980000, "Timer1"),
    (0x019c0000, "interrupt selector"),
)


@dataclass(frozen=True)
class Record:
    dest: int
    data: bytes
    file_offset: int

    @property
    def end(self):
        return self.dest + len(self.data)

    @property
    def space(self):
        if self.dest < PROGRAM_END:
            return "program"
        if self.dest < DATA_SPACE:
            names = [name for base, name in PERIPHERALS if base <= self.dest < base + 0x40000]
            return f"registers ({names[0]})" if names else "registers (unidentified)"
        return "data"


@dataclass(frozen=True)
class TiImage:
    header: StmImage
    records: tuple

    def code(self):
        return [r for r in self.records if r.space == "program"]

    def read(self, address, size):
        for r in self.records:
            if r.dest <= address < r.end:
                return r.data[address - r.dest:address - r.dest + size]
        raise KeyError(f"{address:#x}+{size} is not loaded")

    def entry(self):
        """Resolve the reset vector's branch target (fetch packet at address 0)."""
        return _sweep(self, 0, 32).branches[0]

    def strings(self, minimum=6):
        """Yield (address, text) for printable runs in data-space records."""
        for r in self.records:
            if r.space != "data":
                continue
            for m in re.finditer(rb"[\x20-\x7e]{%d,}" % minimum, r.data):
                yield r.dest + m.start(), m.group().decode("ascii")


def parse(raw: bytes) -> TiImage:
    header = stm_header(raw)
    count, = unpack_from("<I", raw, 12)
    if TABLE + 12 * count > len(raw):
        raise ValueError("record count does not fit; not a C6000 load-table image")
    records, position = [], TABLE + 12 * count
    for i in range(count):
        dest, size, offset = unpack_from("<III", raw, TABLE + 12 * i)
        start = OFFSET_BASE + offset
        if not 0 <= start - position < 4 or any(raw[position:start]):
            raise ValueError(f"record {i} does not follow the previous one")
        records.append(Record(dest, raw[start:start + size], start))
        position = start + size
    if not 0 <= len(raw) - position < 4 or any(raw[position:]):
        raise ValueError("unexpected bytes after the last record")
    return TiImage(header, tuple(records))


@dataclass
class Sweep:
    lines: list
    branches: list     # Resolved branch targets, in order.
    calls: list        # Resolved targets of branches that set B3 to a return address.


def _decoder():
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_TMS320C64X, capstone.CS_MODE_LITTLE_ENDIAN)
    md.detail = True
    return md


def _sweep(image, start, size, strings=None, md=None):
    """Linear sweep with constant tracking across MVK/MVKL and MVKH/MVKLH pairs.

    Tracking is per straight-line run and ignores control flow, so a resolved
    value is an annotation, not proof of the register's value at run time.
    """
    import capstone.tms320c64x as c6x
    md = md or _decoder()
    data = image.read(start, size)
    known, lines, branches, calls = {}, [], [], []
    pending = None          # (target, branch address, instructions left)
    previous_p = False
    for offset in range(0, len(data) - 3, 4):
        address = start + offset
        word = int.from_bytes(data[offset:offset + 4], "little")
        bar = "||" if previous_p else "  "
        previous_p = bool(word & 1)
        insns = list(md.disasm(data[offset:offset + 4], address))
        if not insns:
            lines.append(f"{address:08x} {word:08x} {bar} .word {word:#010x}")
            known.clear()
            continue
        insn = insns[0]
        ops = insn.operands
        note = ""
        dest = (insn.reg_name(ops[-1].reg)
                if ops and ops[-1].type == c6x.TMS320C64X_OP_REG else None)
        mnemonic = insn.mnemonic.split(".")[0].lower()
        conditional = insn.condition.reg != 0
        if mnemonic in ("mvk", "mvkl") and ops[0].type == c6x.TMS320C64X_OP_IMM:
            value = ops[0].imm & 0xffff
            value = value - 0x10000 if value & 0x8000 else value
            known[dest] = value & 0xffffffff
        elif mnemonic in ("mvkh", "mvklh") and dest in known:
            known[dest] = ((ops[0].imm & 0xffff) << 16) | (known[dest] & 0xffff)
            note = _describe(image, known[dest], strings)
        elif mnemonic == "b":
            target = None
            if ops and ops[0].type == c6x.TMS320C64X_OP_IMM:
                target = ops[0].imm & 0xffffffff
            elif ops and ops[0].type == c6x.TMS320C64X_OP_REG:
                target = known.get(insn.reg_name(ops[0].reg))
            if target is not None and not conditional:
                branches.append(target)
                note = f"-> {target:#x}"
                if _returns_to(known.get("b3"), address):
                    calls.append(target)
                else:
                    pending = (target, address, 6)
        elif dest:
            known.pop(dest, None)
        if conditional and dest:
            known.pop(dest, None)
        if pending and dest == "b3" and _returns_to(known.get("b3"), pending[1]):
            calls.append(pending[0])
            pending = None
        elif pending:
            pending = pending[:2] + (pending[2] - 1,) if pending[2] > 1 else None
        text = _fix_d_unit(word, f"{insn.mnemonic} {insn.op_str.replace(chr(9) + '||', '')}".strip())
        lines.append(f"{address:08x} {word:08x} {bar} {text:34}{'; ' + note if note else ''}")
    return Sweep(lines, branches, calls)


def _fix_d_unit(word, text):
    """Correct Capstone's base register for basic-format loads and stores.

    In the C62x load/store format (bits 3-2 = 01), bit 7 (y) selects .D2 and
    makes the base and offset registers B-side. Capstone 5.0.7 ignores y and
    always prints .D1 with A registers, so `*b15--[4]` comes out as `*a15--[4]`.
    """
    if (word >> 2) & 3 != 1 or not (word >> 7) & 1:
        return text
    memory = re.search(r"\*[^,\s]*(?:\[[^\]]*\])?", text)
    if not memory:
        return text
    operand = re.sub(r"\ba(\d+)\b", r"b\1", memory.group())
    head = text[:memory.start()].replace(".D1", ".D2", 1)
    return head + operand + text[memory.end():]


def _returns_to(b3, branch):
    """A call leaves a return address in B3 just past the branch and its delay slots."""
    return b3 is not None and branch < b3 <= branch + 0x40


def _describe(image, value, strings):
    parts = [f"{value:#010x}"]
    if strings and value in strings:
        parts.append(repr(strings[value][:40]))
    elif PROGRAM_END <= value < DATA_SPACE:
        parts += [name for base, name in PERIPHERALS if base <= value < base + 0x40000]
    return " ".join(parts)


def disassemble(image, start, size, md=None):
    return _sweep(image, start, size, dict(image.strings()), md).lines


def boot(image, md=None):
    """Follow c_int00 from the reset vector: return its first three calls."""
    entry = image.entry()
    sweep = _sweep(image, entry, 0x100, md=md)
    if len(sweep.calls) < 3:
        raise ValueError("c_int00 call sequence not found")
    auto_init, main, exit_ = sweep.calls[:3]
    return {"entry": entry, "auto_init": auto_init, "main": main, "exit": exit_}


def call_graph(image, md=None):
    """Return {caller record start: sorted resolved call targets} over program space."""
    md = md or _decoder()
    targets = set()
    for r in image.code():
        targets.update(_sweep(image, r.dest, len(r.data), md=md).calls)
    return sorted(targets)


def string_xrefs(image, md=None):
    """Return {string address: [code addresses that build it with a constant pair]}."""
    strings = dict(image.strings())
    refs = {}
    for r in image.code():
        for line in disassemble(image, r.dest, len(r.data), md):
            m = re.search(r"; (0x[0-9a-f]{8}) '", line)
            if m:
                refs.setdefault(int(m.group(1), 16), []).append(int(line[:8], 16))
    return {a: refs.get(a, []) for a in strings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="dmt8a4co.stm or dmt8a4od.stm")
    parser.add_argument("--disasm", metavar="ADDR[:SIZE]",
                        help="disassemble from ADDR (hex); SIZE defaults to 0x100")
    parser.add_argument("--listing", action="store_true",
                        help="disassemble every program-space record")
    parser.add_argument("--strings", action="store_true",
                        help="list strings with the code that loads their address")
    args = parser.parse_args()
    with open(args.image, "rb") as f:
        image = parse(f.read())
    h = image.header
    print(f"{h.label} version {h.version!r} built {h.built}; {len(image.records)} records")
    if args.disasm:
        start, _, size = args.disasm.partition(":")
        print("\n".join(disassemble(image, int(start, 16), int(size or "100", 16))))
    elif args.listing:
        for r in image.code():
            print(f"\n; record {r.dest:#010x}-{r.end:#010x}")
            print("\n".join(disassemble(image, r.dest, len(r.data))))
    elif args.strings:
        for address, refs in string_xrefs(image).items():
            text = dict(image.strings())[address]
            where = " ".join(f"{a:#x}" for a in refs) or "-"
            print(f"{address:#010x} {where:24} {text[:60]!r}")
    else:
        for r in image.records:
            print(f"  {r.dest:#010x}-{r.end:#010x} {len(r.data):7} bytes  {r.space}")
        b = boot(image)
        print("c_int00 {entry:#x}: _auto_init {auto_init:#x}, main {main:#x}, "
              "exit {exit:#x}".format(**b))
        print(f"resolved call targets in program space: {len(call_graph(image))}")


if __name__ == "__main__":
    main()
