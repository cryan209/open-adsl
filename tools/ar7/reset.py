"""Strict C62x reset-prefix interpreter, not a general CPU or board model.

Only unconditional, serial encodings below execute. Anything else stops
before its effects. Branch delay is measured in execute cycles, not words.
"""
from argparse import ArgumentParser
from pathlib import Path
from struct import unpack

from .tidsl import Image, parse

MASK = 0xffffffff


def signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


class CPU:
    def __init__(self, image: Image):
        self.image = image
        self.reg = [[None] * 16 for _ in range(2)]
        self.pc = self.cycles = 0
        self.branch = None
        self.loads = []
        self.amr = None
        self.ram = {}
        self.trace = []

    def read(self, bank, index):
        if index >= 16 or self.reg[bank][index] is None:
            raise ValueError(f"unknown register {'AB'[bank]}{index}")
        return self.reg[bank][index]

    def step(self):
        pc = self.pc
        w, = unpack("<I", self.image.read_resident(pc, 4))
        if w & 1:
            raise ValueError(f"unsupported parallel packet: {w:08x}")
        predicate = (w >> 29) & 7
        if predicate and w & 0x7c != 0x10:
            raise ValueError(f"unsupported predicate: {w:08x}")
        if predicate > 5:
            raise ValueError(f"reserved predicate: {w:08x}")
        side = (w >> 1) & 1
        dst, src2, src1 = (w >> 23) & 31, (w >> 18) & 31, (w >> 13) & 31
        cycles, update, target = 1, None, None
        if w & 0x3c == 0x28:
            imm = (w >> 7) & 0xffff
            high = bool(w & 0x40)
            update = ((self.read(side, dst) & 0xffff) | (imm << 16)) if high else signed(imm, 16)
            name = "MVKH" if high else "MVK"
        elif w & 0x0f83effe == 0x362:
            target = self.read(side ^ ((w >> 12) & 1), src2)
            name = f"B {target:08x}"
        elif w & 0x7c == 0x10:
            enabled = True
            if predicate:
                bank, reg = ((1, 0), (1, 1), (1, 2), (0, 1), (0, 2))[predicate - 1]
                enabled = bool(self.read(bank, reg)) != bool(w & (1 << 28))
            elif w & (1 << 28):
                raise ValueError("reserved branch predicate")
            if enabled:
                target = ((pc & ~31) + 4 * signed((w >> 7) & 0x1fffff, 21)) & MASK
                name = f"B {target:08x}"
            else:
                name = "B not taken"
        elif w & 0xfffe1ffe == 0 and (w >> 13) <= 8:
            cycles = (w >> 13) + 1
            name = f"NOP {cycles}"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x10, 0x12):
            update = self.read(side, src2) + (src1 if (w >> 7) & 63 == 0x12 else self.read(side, src1))
            name = "ADD"
        elif w & 0xffc == 0x1a0:
            update = self.read(side ^ ((w >> 12) & 1), src2) + signed(src1, 5)
            name = "ADD"
        elif w & 0xffc == 0x7a0:
            update = self.read(side ^ ((w >> 12) & 1), src2) & signed(src1, 5)
            name = "AND"
        elif w & 0x0f83fffe == 0x3a2:  # MVC .S2 Bn,AMR only
            self.amr = self.read(1, src2)
            name = "MVC AMR"
        elif w & 0x17c == 0x64:  # LDW, positive immediate only
            if (w >> 9) & 15 != 1 or dst >= 16:
                raise ValueError("load addressing mode not modeled")
            addr = (self.read((w >> 7) & 1, src2) + 4 * src1) & MASK
            if addr & 3:
                raise ValueError(f"unaligned load at {addr:08x}")
            value = self.ram[addr] if addr in self.ram else unpack("<I", self.image.read_resident(addr, 4))[0]
            self.loads.append((self.cycles + 5, side, dst, value))
            name = f"LDW [{addr:08x}]=" + ("unknown" if value is None else f"{value:08x}")
        elif w & 0x17c == 0x74:  # STW, immediate offset or post-decrement
            if self.amr not in (0, None) or src2 in (4, 5, 6, 7):
                raise ValueError("addressing mode not modeled")
            base_bank = (w >> 7) & 1
            base = self.read(base_bank, src2)
            mode = (w >> 9) & 15
            if mode not in (0, 1, 10):
                raise ValueError(f"store mode {mode} not modeled")
            addr = (base + (4 * src1 * (1 if mode == 1 else -1) if mode != 10 else 0)) & MASK
            if not 0x80000000 <= addr < 0x80020000 or addr & 3:
                raise ValueError(f"store outside modeled internal RAM at {addr:08x}")
            if dst >= 16:
                raise ValueError("register outside C62x register set")
            # ABI saves can spill unknown reset values; preserve them as unknown.
            value = self.ram[addr] = self.reg[side][dst]
            if mode == 10:
                self.reg[base_bank][src2] = (base - 4 * src1) & MASK
            name = f"STW [{addr:08x}]=" + ("unknown" if value is None else f"{value:08x}")
        else:
            raise ValueError(f"unsupported instruction: {w:08x}")
        if update is not None:
            if dst >= 16:
                raise ValueError("register outside C62x register set")
            self.reg[side][dst] = update & MASK
            name += f" {'AB'[side]}{dst}={update & MASK:08x}"
        new_pc = pc + 4
        if self.branch:
            destination, remaining = self.branch
            if target is not None or cycles > remaining:
                raise ValueError("unsupported instruction in branch delay")
            if cycles == remaining:
                new_pc = destination
                self.branch = None
            else:
                self.branch = (destination, remaining - cycles)
        if target is not None:
            self.branch = (target, 5)
        self.trace.append((pc, w, name))
        self.pc = new_pc
        self.cycles += cycles
        pending = []
        for ready, bank, reg, value in self.loads:
            if ready <= self.cycles:
                self.reg[bank][reg] = value
            else:
                pending.append((ready, bank, reg, value))
        self.loads = pending


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("--steps", type=int, default=100)
    args = p.parse_args()
    cpu = CPU(parse(args.image.read_bytes()))
    stop = "step budget"
    try:
        for _ in range(args.steps):
            cpu.step()
    except ValueError as exc:
        stop = str(exc)
    for pc, word, name in cpu.trace:
        print(f"{pc:08x} {word:08x} {name}")
    print(f"STOP pc={cpu.pc:08x} cycles={cpu.cycles} words={len(cpu.trace)} ram_writes={len(cpu.ram)}: {stop}")


if __name__ == "__main__":
    main()
