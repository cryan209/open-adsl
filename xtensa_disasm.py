"""Decode big-endian Xtensa core instructions found in the 7390 modem image.

Covers the base ISA, windowed calls, loops, MUL16 and the MAC16 AR forms.
Other options decode as "?" so a listing never guesses. Field layout was
checked against QEMU execution: nibble fields keep their order mirrored, CALL
and ENTRY put n above m, and narrow branches keep i and z in the top bits.

    python3 xtensa_disasm.py 0x9b864 0x9baf8
"""
import struct
import sys

SR = {0: "lbeg", 1: "lend", 2: "lcount", 3: "sar", 4: "br", 5: "litbase",
      12: "scompare1", 16: "acclo", 17: "acchi", 32: "m0", 33: "m1", 34: "m2",
      35: "m3", 72: "windowbase", 73: "windowstart", 96: "ibreakenable",
      97: "memctl", 98: "cacheattr", 99: "atomctl", 104: "ddr", 128: "ibreaka0",
      129: "ibreaka1", 144: "dbreaka0", 145: "dbreaka1", 160: "dbreakc0",
      161: "dbreakc1", 177: "epc1", 178: "epc2", 179: "epc3", 192: "depc",
      194: "eps2", 195: "eps3", 209: "excsave1", 210: "excsave2", 211: "excsave3",
      224: "cpenable", 226: "interrupt", 227: "intclear", 228: "intenable",
      230: "ps", 231: "vecbase", 232: "exccause", 233: "debugcause", 234: "ccount",
      235: "prid", 236: "icount", 237: "icountlevel", 238: "excvaddr",
      240: "ccompare0", 241: "ccompare1", 242: "ccompare2"}
B4C = (-1, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16, 32, 64, 128, 256)
B4CU = (32768, 65536, 2, 3, 4, 5, 6, 7, 8, 10, 12, 16, 32, 64, 128, 256)


def signed(value, bits):
    return value - (1 << bits) if value >> (bits-1) & 1 else value


def l32r_target(pc, word):
    return ((pc+3) & ~3) + (((word & 0xffff) - 0x10000) << 2)


def decode(code, pc, base=0):
    """Return (length, text) for the instruction at code[pc-base]. Length 0
    means the first nibble selects an unsupported 64-bit or custom format."""
    p = pc - base
    op0 = code[p] >> 4
    if 8 <= op0 <= 0xd:
        return 2, narrow(code[p] << 8 | code[p+1], pc)
    if op0 >= 0xe:
        return 0, "?"
    w = code[p] << 16 | code[p+1] << 8 | code[p+2]
    return 3, wide(w, pc, code, base)


def narrow(h, pc):
    op0, t, s, r = h >> 12, h >> 8 & 15, h >> 4 & 15, h & 15
    if op0 == 8:
        return f"l32i.n a{t}, a{s}, {r*4}"
    if op0 == 9:
        return f"s32i.n a{t}, a{s}, {r*4}"
    if op0 == 0xa:
        return f"add.n a{r}, a{s}, a{t}"
    if op0 == 0xb:
        return f"addi.n a{r}, a{s}, {t or -1}"
    if op0 == 0xc:
        if t >> 3 == 0:
            value = (t & 7) << 4 | r
            return f"movi.n a{s}, {value-128 if value >= 96 else value}"
        return f"{'bnez' if t >> 2 & 1 else 'beqz'}.n a{s}, {pc+4+((t & 3) << 4 | r):#x}"
    if r == 0:
        return f"mov.n a{t}, a{s}"
    if r == 15 and s == 0:
        return {0: "ret.n", 1: "retw.n", 2: "break.n", 3: "nop.n", 6: "ill.n"}.get(t, "?")
    return "?"


def wide(w, pc, code, base):
    op0, t, s, r = w >> 20, w >> 16 & 15, w >> 12 & 15, w >> 8 & 15
    op1, op2, imm8 = w >> 4 & 15, w & 15, w & 0xff
    if op0 == 0:
        return qrst(t, s, r, op1, op2)
    if op0 == 1:
        target = l32r_target(pc, w)
        text = f"l32r a{t}, {target:#x}"
        if 0 <= target-base <= len(code)-4:
            text += f" ; {struct.unpack_from('>I', code, target-base)[0]:#x}"
        return text
    if op0 == 2:
        names = {0: "l8ui", 1: "l16ui", 2: "l32i", 4: "s8i", 5: "s16i", 6: "s32i",
                 9: "l16si", 11: "l32ai", 14: "s32c1i", 15: "s32ri"}
        scale = {0: 1, 1: 2, 4: 1, 5: 2, 9: 2}
        if r in names:
            return f"{names[r]} a{t}, a{s}, {imm8*scale.get(r, 4)}"
        if r == 10:
            return f"movi a{t}, {signed(s << 8 | imm8, 12)}"
        if r == 12:
            return f"addi a{t}, a{s}, {signed(imm8, 8)}"
        if r == 13:
            return f"addmi a{t}, a{s}, {signed(imm8, 8)*256}"
        return "?"
    if op0 == 4 and op2 == 7:
        return (f"{('umul', 'mul', 'mula', 'muls')[op1 >> 2]}.aa."
                f"{('ll', 'hl', 'lh', 'hh')[op1 & 3]} a{s}, a{t}")
    if op0 == 5:
        return f"call{(t >> 2)*4} {(pc & ~3) + (signed(w & 0x3ffff, 18) << 2) + 4:#x}"
    if op0 == 6:
        n, m = t >> 2, t & 3
        if n == 0:
            return f"j {pc+4+signed(w & 0x3ffff, 18):#x}"
        if n == 1:
            return f"{('beqz', 'bnez', 'bltz', 'bgez')[m]} a{s}, {pc+4+signed(w & 0xfff, 12):#x}"
        if n == 2:
            return f"{('beqi', 'bnei', 'blti', 'bgei')[m]} a{s}, {B4C[r]}, {pc+4+signed(imm8, 8):#x}"
        if m == 0:
            return f"entry a{s}, {(w & 0xfff)*8}"
        if m == 1:
            if r in (8, 9, 10):
                return f"{('loop', 'loopnez', 'loopgtz')[r-8]} a{s}, {pc+4+imm8:#x}"
            if r in (0, 1):
                return f"{('bf', 'bt')[r]} b{s}, {pc+4+signed(imm8, 8):#x}"
            return "?"
        return f"{('bltui', 'bgeui')[m-2]} a{s}, {B4CU[r]}, {pc+4+signed(imm8, 8):#x}"
    if op0 == 7:
        target = pc + 4 + signed(imm8, 8)
        if r in (6, 7, 14, 15):
            return f"{'bbsi' if r & 8 else 'bbci'} a{s}, {(r & 1) << 4 | t}, {target:#x}"
        names = ("bnone", "beq", "blt", "bltu", "ball", "bbc", "", "",
                 "bany", "bne", "bge", "bgeu", "bnall", "bbs")
        return f"{names[r]} a{s}, a{t}, {target:#x}"
    return "?"


def qrst(t, s, r, op1, op2):
    sr = s << 4 | r
    if op1 == 0 and op2 == 0:
        if r == 0:
            n, m = t >> 2, t & 3
            if m == 2 and n < 3:
                return ("ret", "retw", f"jx a{s}")[n]
            return f"callx{n*4} a{s}" if m == 3 else "ill" if t == 0 and s == 0 else "?"
        if r == 1:
            return f"movsp a{t}, a{s}"
        if r == 2:
            return {0: "isync", 1: "rsync", 2: "esync", 3: "dsync", 8: "excw",
                    12: "memw", 13: "extw", 15: "nop"}.get(t, "?")
        if r == 3:
            if t == 1:
                return f"rfi {s}"
            return {0: "rfe", 1: "rfue", 2: "rfde", 4: "rfwo", 5: "rfwu"}.get(s, "?") if t == 0 else "?"
        return {4: "break", 5: "syscall", 6: f"rsil a{t}, {s}", 7: f"waiti {s}"}.get(r, "?")
    if op1 == 0:
        if op2 in (1, 2, 3):
            if op2 == 2 and s == t:
                return f"mov a{r}, a{s}"
            return f"{('and', 'or', 'xor')[op2-1]} a{r}, a{s}, a{t}"
        if op2 == 4:
            if r == 4:
                return f"ssai {s | (t & 1) << 4}"
            return {0: f"ssr a{s}", 1: f"ssl a{s}", 2: f"ssa8l a{s}", 3: f"ssa8b a{s}",
                    8: f"rotw {signed(t, 4)}", 14: f"nsa a{t}, a{s}",
                    15: f"nsau a{t}, a{s}"}.get(r, "?")
        if op2 == 6:
            return f"{('neg', 'abs')[s]} a{r}, a{t}" if s < 2 else "?"
        if op2 >= 8:
            names = ("add", "addx2", "addx4", "addx8", "sub", "subx2", "subx4", "subx8")
            return f"{names[op2-8]} a{r}, a{s}, a{t}"
        return "?"
    if op1 == 1:
        if op2 in (0, 1):
            return f"slli a{r}, a{s}, {32-((op2 & 1) << 4 | t)}"
        if op2 in (2, 3):
            return f"srai a{r}, a{t}, {(op2 & 1) << 4 | s}"
        if op2 == 4:
            return f"srli a{r}, a{t}, {s}"
        if op2 == 6:
            return f"xsr a{t}, {SR.get(sr, sr)}"
        return {8: f"src a{r}, a{s}, a{t}", 9: f"srl a{r}, a{t}", 10: f"sll a{r}, a{s}",
                11: f"sra a{r}, a{t}", 12: f"mul16u a{r}, a{s}, a{t}",
                13: f"mul16s a{r}, a{s}, a{t}"}.get(op2, "?")
    if op1 == 2:
        name = {8: "mull", 10: "muluh", 11: "mulsh", 12: "quou", 13: "quos",
                14: "remu", 15: "rems"}.get(op2)
        return f"{name} a{r}, a{s}, a{t}" if name else "?"
    if op1 == 3:
        if op2 in (0, 1):
            return f"{('rsr', 'wsr')[op2]} a{t}, {SR.get(sr, sr)}"
        if op2 in (2, 3):
            return f"{('sext', 'clamps')[op2-2]} a{r}, a{s}, {t+7}"
        names = ("min", "max", "minu", "maxu", "moveqz", "movnez", "movltz", "movgez")
        return f"{names[op2-4]} a{r}, a{s}, a{t}" if 4 <= op2 < 12 else "?"
    if op1 in (4, 5):
        return f"extui a{r}, a{t}, {(op1 & 1) << 4 | s}, {op2+1}"
    if op1 == 9 and op2 in (0, 4):
        return f"{('l32e', 's32e')[op2 >> 2]} a{t}, a{s}, {(r-16)*4}"
    return "?"


def walk(code, start, stop, base=0):
    """Yield (pc, length, text) linearly; stops at an undecodable length."""
    pc = start
    while pc < stop:
        length, text = decode(code, pc, base)
        yield pc, length, text
        if not length:
            return
        pc += length


def l32r_literals(code, ranges, base=0):
    """Literal addresses loaded by L32R within the given code ranges."""
    found = set()
    for start, stop in ranges:
        for pc, length, text in walk(code, start, stop, base):
            if text.startswith("l32r"):
                p = pc - base
                found.add(l32r_target(pc, code[p] << 16 | code[p+1] << 8 | code[p+2]))
    return sorted(found)


if __name__ == "__main__":
    from firmware_reference import fritz_component
    start, stop = (int(x, 0) for x in sys.argv[1:3])
    _, data = fritz_component()
    for pc, length, text in walk(data, start, stop):
        print(f"{pc:06x}: {data[pc:pc+max(length, 2)].hex():8} {text}")
