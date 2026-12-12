"""Microcode of the 7390 BME's FMC, DMC and RMC engines.

The BME firmware carries three microcode images built with "XASM version
1.10.2". Each one has a code section table and a data section table. Each
table is a count followed by (name, source, offset, length) records. The
Xtensa loader at component offset 0xf6a00 copies code to the engine's
program memory (FMC 0xe00a8000, DMC 0xe00b0000) and data to its data memory
(FMC 0xe0008040, DMC 0xe0020040, RMC 0xe0078040). Microcode data address 0
is the data base: the FMC's main loop increments its word at 0x154, which
is the sync count the Xtensa watchdog reads at 0xe0008194.

Instructions are 16-bit big-endian words, and code addresses count words.
Data addresses count bytes and data words are 16 bits. The encodings
decoded here are the ones the code's own structure establishes:

  0000                      nop
  0001 h iiiiiiii ddd       ldl/ldh dD, imm8   (h: high byte)
  0010 h 0 rr iiiiiiii      ldl/ldh aR, imm8
  0011 0100 rr xxx 000      mov aR, dX
  0011 0010 rr 111 000      mov dR, lr
  0011 0101 10 xxx 000      mov lr, dX
  0100 11s0 rr iiiiii       add/sub aR, imm6   (s: subtract)
  1000 0b00 rr xxx 000      st dX, [aR]        (b clear: st.x)
  1001 0b0c mm aaa ddd      ld dD, [aA]        (b clear: ld.x; c, mm unknown)
  1010 tttttttttttt         call T             (absolute word address)
  1100 ccc ooooooooo        b<c> T             (offset from this word)
  1100 1110 0000 0000       ret                (jump to lr)
  0000 1110 0000 1111       ret.s              (return used by DMC handlers)

a3 is the stack pointer: function entry is `sub a3, 2; mov d0, lr;
st d0, [a3]`, and exit is `ld d1, [a3]; mov lr, d1; add a3, 2; ret`. b0
is unconditional. Words of classes 5 (compares that feed branches), 7, 0xd
(I/O register access: a port number in the low byte), 0xe and 0xf, and
the remaining class 3 and 4 forms, are listed by class and fields only.
"""

import struct

from firmware_reference import fritz_component

LOAD = 0x40010060

# Section tables: (engine, kind, address of the table's count word).
TABLES = (("fmc", "code", 0x40196b24), ("fmc", "data", 0x40198b78),
          ("dmc", "code", 0x4019bb00), ("dmc", "data", 0x4019d9ac),
          ("rmc", "code", 0x4019ee80), ("rmc", "data", 0x4019f598))
PROGRAM = {"fmc": 0xe00a8000, "dmc": 0xe00b0000}
DATA = {"fmc": 0xe0008040, "dmc": 0xe0020040, "rmc": 0xe0078040}


def _image():
    return fritz_component()[1]


def string_at(addr, data):
    start = addr - LOAD
    return data[start:data.index(b"\0", start)].decode("latin-1")


def sections(data=None):
    """{name: (engine, kind, offset, bytes)} for every microcode section,
    read from the image's section tables. Offsets are bytes from the start
    of the engine's program or data memory."""
    data = data or _image()
    out = {}
    for engine, kind, table in TABLES:
        at = table - LOAD
        for k in range(struct.unpack_from(">I", data, at)[0]):
            name, src, offset, length = struct.unpack_from(">4I", data, at + 4 + 16 * k)
            key = string_at(name, data)
            if key in out:                   # dmc_Vdsl2Showtime has code and data.
                key += "." + kind
            out[key] = (engine, kind, offset, data[src - LOAD:src - LOAD + length])
    return out


def words(code):
    return list(struct.unpack(f">{len(code) // 2}H", code))


def _signed(value, bits):
    return value - (1 << bits) if value & 1 << (bits - 1) else value


def branch_target(word, addr):
    """Target of a branch or call word at word address addr, else None."""
    if word >> 12 == 0xa:
        return word & 0xfff
    if word >> 12 == 0xc and word != 0xce00:
        return addr + _signed(word & 0x1ff, 9)
    return None


def decode(word, addr=0):
    """Mnemonic for one instruction word at word address addr."""
    cls = word >> 12
    if word == 0:
        return "nop"
    if word == 0xce00:
        return "ret"
    if word == 0x0e0f:
        return "ret.s"
    if cls == 1:
        half = "ldh" if word & 0x800 else "ldl"
        return f"{half} d{word & 7}, 0x{word >> 3 & 0xff:02x}"
    if cls == 2 and not word & 0x400:
        half = "ldh" if word & 0x800 else "ldl"
        return f"{half} a{word >> 8 & 3}, 0x{word & 0xff:02x}"
    if cls == 3 and not word & 7:
        op, r, x = word >> 8 & 15, word >> 6 & 3, word >> 3 & 7
        if op == 4:
            return f"mov a{r}, d{x}"
        if op == 2 and x == 7:
            return f"mov d{r}, lr"
        if op == 5 and r == 2:
            return f"mov lr, d{x}"
    if cls == 4 and word >> 8 & 0xd == 0xc:
        op = "sub" if word & 0x200 else "add"
        return f"{op} a{word >> 6 & 3}, {word & 0x3f}"
    if cls == 8 and not word & 0xb07:
        flag = "" if word & 0x400 else ".x"
        return f"st{flag} d{word >> 3 & 7}, [a{word >> 6 & 3}]"
    if cls == 9 and not word & 0xa00:
        mode = word >> 6 & 3
        flags = ("" if word & 0x400 else ".x") + (".c" if word & 0x100 else "")
        flags += f".m{mode}" if mode else ""
        return f"ld{flags} d{word & 7}, [a{word >> 3 & 7}]"
    if cls == 0xa:
        return f"call 0x{word & 0xfff:03x}"
    if cls == 0xc:
        return f"b{word >> 9 & 7} 0x{branch_target(word, addr):03x}"
    if cls == 0xd:
        return f"io.{word >> 8 & 15:x} 0x{word & 0xff:02x}"
    return f".word 0x{word:04x}"


def disassemble(code, base=0):
    """Lines 'addr: word  mnemonic' for a code section loaded at byte offset
    base."""
    first = base // 2
    return [f"{first + i:03x}: {w:04x}  {decode(w, first + i)}"
            for i, w in enumerate(words(code))]


def calls(code, base=0):
    """Sorted call targets in a code section."""
    return sorted({w & 0xfff for w in words(code) if w >> 12 == 0xa})


def main(argv):
    secs = sections()
    if len(argv) < 2:
        for name, (engine, kind, offset, body) in secs.items():
            print(f"{name:24} {engine} {kind} offset 0x{offset:04x} {len(body):5d} bytes")
        return 0
    engine, kind, offset, body = secs[argv[1]]
    if kind != "code":
        raise SystemExit(f"{argv[1]} is a data section")
    print("\n".join(disassemble(body, offset)))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv))
