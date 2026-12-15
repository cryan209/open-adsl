"""Strict C62x reset-prefix interpreter, not a general CPU or board model.

Only supported single instructions and independent execute packets run. Anything else stops
before its effects. Branch delay is measured in execute cycles, not words.
"""
from argparse import ArgumentParser
from copy import copy
from pathlib import Path
from struct import unpack

from .mailbox import activation_writes, inspect
from .tidsl import Image, parse

MASK = 0xffffffff
# Observed in the AU V1 guest's startup. These addresses may be *logged*,
# not read back or given side effects. 0x02000600 is ADSLSS_PRCR in the HAL.
STARTUP_MMIO = {
    0x02000600, 0x02000300, 0x02000540, 0x02000544, 0x02000548, 0x02000200, 0x02000204, 0x02000208,
    0x02090010, 0x02090014, 0x02090040, 0x02090240, 0x02090140, 0x02090340,
    0x02020008, 0x0202000c, 0x02020010, 0x02020024,
    0x02020808, 0x02020810, 0x02020814, 0x02020824,
}


def signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


class CPU:
    def __init__(self, image: Image, trace_mmio=False, probe_0300=None, probe_308c=None):
        self.image = image
        self.reg = [[None] * 16 for _ in range(2)]
        self.pc = self.cycles = 0
        self.branch = None
        self.loads = []
        self.amr = 0
        self.ram = {}
        self.ram_bytes = {}
        self.trace_mmio = trace_mmio
        self.mmio = []
        self.icr = None
        self.csr = 0  # Model GIE/PGIE only, not the revision/status fields.
        self.ier = 0
        self.isr = 0
        self.probe_0300 = probe_0300
        self.probe_308c = probe_308c
        self.probe_reads = []
        self.trace = []

    def read(self, bank, index):
        if index >= 16 or self.reg[bank][index] is None:
            raise ValueError(f"unknown register {'AB'[bank]}{index}")
        return self.reg[bank][index]

    def guest_byte(self, addr: int):
        return self.ram_bytes[addr] if addr in self.ram_bytes else self.image.read_resident(addr, 1)[0]

    def queue_activation(self, mailbox):
        head, tail = (self.guest_byte(mailbox.control + offset) for offset in (0, 4))
        if head is None or tail is None:
            raise ValueError("mailbox indices not known")
        for addr, data in activation_writes(mailbox, head, tail):
            self.ram_bytes.update({addr + i: b for i, b in enumerate(data)})

    def step(self):
        pc = self.pc
        w, = unpack("<I", self.image.read_resident(pc, 4))
        if w & 1:
            return self.packet()
        self.word(w)

    def packet(self):
        """Evaluate all lanes against pre-packet state, then commit together."""
        point = self.pc
        lanes = []
        packet_cycles = 1
        while point & ~31 == self.pc & ~31:
            encoded, = unpack("<I", self.image.read_resident(point, 4))
            lane = copy(self)
            lane.pc, lane.branch = point, None
            lane.reg = [bank[:] for bank in self.reg]
            lane.ram, lane.ram_bytes = self.ram.copy(), self.ram_bytes.copy()
            lane.loads, lane.mmio, lane.probe_reads, lane.trace = [], [], [], []
            lane.word(encoded & ~1)
            if any(getattr(lane, r) != getattr(self, r) for r in ("amr", "icr", "csr", "ier", "isr")):
                raise ValueError(f"unsupported parallel control write at {point:08x}")
            packet_cycles = max(packet_cycles, lane.cycles - self.cycles)
            lanes.append((point, encoded, lane))
            point += 4
            if not encoded & 1:
                break
        else:
            raise ValueError("parallel packet crosses fetch boundary")

        regs, mem, byte_writes, loads, mmio, probes, trace = {}, {}, {}, [], [], [], []
        branch = None

        def merge(result, changes):
            if result.keys() & changes.keys():
                raise ValueError("parallel packet conflicts")
            result.update(changes)

        for pc, encoded, lane in lanes:
            changes = {(b, r): v for b, bank in enumerate(lane.reg) for r, v in enumerate(bank)
                       if self.reg[b][r] != v}
            merge(regs, changes)
            merge(mem, {a: v for a, v in lane.ram.items() if a not in self.ram or self.ram[a] != v})
            merge(byte_writes, {a: v for a, v in lane.ram_bytes.items()
                               if a not in self.ram_bytes or self.ram_bytes[a] != v})
            loads += lane.loads
            mmio += lane.mmio
            probes += lane.probe_reads
            trace.append((pc, encoded, lane.trace[0][2]))
            if lane.branch:
                if branch is not None or self.branch is not None:
                    raise ValueError("overlapping branches")
                branch = lane.branch[0]

        for (bank, reg), value in regs.items():
            self.reg[bank][reg] = value
        self.ram.update(mem)
        self.ram_bytes.update(byte_writes)
        self.loads.extend(loads)
        self.mmio.extend(mmio)
        self.probe_reads.extend(probes)
        self.trace.extend(trace)
        self.advance(point, packet_cycles, branch)

    def word(self, w):
        pc = self.pc
        encoded = w
        predicate = (w >> 29) & 7
        if predicate > 5 or (not predicate and w & (1 << 28)):
            raise ValueError(f"reserved predicate: {w:08x}")
        execute = True
        if predicate:
            bank, reg = ((1, 0), (1, 1), (1, 2), (0, 1), (0, 2))[predicate - 1]
            execute = bool(self.read(bank, reg)) != bool(w & (1 << 28))
            w &= 0x0fffffff
        side = (w >> 1) & 1
        dst, src2, src1 = (w >> 23) & 31, (w >> 18) & 31, (w >> 13) & 31
        cycles, update, target = 1, None, None
        if not execute:
            name = "B not taken" if w & 0x7c == 0x10 else "predicate false"
        elif w & 0x3c == 0x28:
            imm = (w >> 7) & 0xffff
            high = bool(w & 0x40)
            update = ((self.read(side, dst) & 0xffff) | (imm << 16)) if high else signed(imm, 16)
            name = "MVKH" if high else "MVK"
        elif w & 0x0f83effe == 0x362:
            target = self.read(side ^ ((w >> 12) & 1), src2)
            name = f"B {target:08x}"
        elif w & 0x7c == 0x10:
            target = ((pc & ~31) + 4 * signed((w >> 7) & 0x1fffff, 21)) & MASK
            name = f"B {target:08x}"
        elif w & 0xfffe1ffe == 0 and (w >> 13) <= 8:
            cycles = (w >> 13) + 1
            name = f"NOP {cycles}"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x10, 0x11, 0x12, 0x13):
            op = (w >> 7) & 63
            # The subtraction of a register from itself is known even at reset.
            if src2 == src1 and op == 0x11:
                update = 0
            else:
                rhs = src1 if op & 2 else self.read(side, src1)
                update = self.read(side, src2) + (-rhs if op & 1 else rhs)
            name = "SUB" if op & 1 else "ADD"
        elif w & 0xffc == 0x78:
            update = self.read(side, src1) + self.read(side ^ ((w >> 12) & 1), src2)
            name = "ADD"
        elif w & 0xffc == 0x5e0 and src1 == src2 and not w & 0x1000:
            update = 0
            name = "SUB"
        elif w & 0xffc in (0x08f8, 0x0af8):
            lhs, rhs = self.read(side, src1), self.read(side ^ ((w >> 12) & 1), src2)
            update = int(signed(lhs, 32) > signed(rhs, 32) if w & 0xffc == 0x08f8 else signed(lhs, 32) < signed(rhs, 32))
            name = "CMP"
        elif w & 0xffc == 0x0a78:
            update = int(self.read(side, src1) == self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPEQ"
        elif w & 0xffc == 0x09f8:
            update = int(self.read(side, src1) > self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPGTU"
        elif w & 0xffc == 0x0bd8:
            update = int(src1 < self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPLTU"
        elif w & 0xffc == 0x0f8 and src1 == src2 and not w & 0x1000:
            update = 0
            name = "SUB"
        elif w & 0xffc in (0x0ad8, 0x0a58, 0x08d8):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            op = w & 0xffc
            lhs, rhs = signed(src1, 5), signed(rhs, 32)
            update = int(lhs == rhs if op == 0x0a58 else lhs < rhs if op == 0x0ad8 else lhs > rhs)
            name = {0x0a58: "CMPEQ", 0x0ad8: "CMPLT", 0x08d8: "CMPGT"}[op]
        elif w & 0xffc in (0x0058, 0x0f58):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            # ADD .L and AND .L with signed five-bit immediate.
            update = rhs + signed(src1, 5) if w & 0xffc == 0x58 else rhs & signed(src1, 5)
            name = "ADD" if w & 0xffc == 0x58 else "AND"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 == 0x3a:
            update = self.read(side, src2) + 4 * src1
            name = "ADDAW"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 == 0x31 and src1 == src2:
            update = 0
            name = "SUBAB"
        elif w & 0xffc in (0x1a0, 0x1e0):
            lhs = signed(src1, 5) if w & 0xffc == 0x1a0 else self.read(side, src1)
            update = self.read(side ^ ((w >> 12) & 1), src2) + lhs
            name = "ADD"
        elif w & 0xfc == 0x08 and (w >> 6) & 3 == 0:  # EXTU immediate
            left, right = (w >> 13) & 31, (w >> 8) & 31
            update = ((self.read(side, src2) << left) & MASK) >> right
            name = "EXTU"
        elif w & 0xffc == 0x9a0:
            update = self.read(side ^ ((w >> 12) & 1), src2) >> src1
            name = "SHRU"
        elif w & 0xffc in (0xda0, 0xde0):
            shift = self.read(side, src1) & 63 if w & 0xffc == 0xde0 else src1
            update = signed(self.read(side ^ ((w >> 12) & 1), src2), 32) >> shift
            name = "SHR"
        elif w & 0xffc == 0xca0:
            update = self.read(side ^ ((w >> 12) & 1), src2) << src1
            name = "SHL"
        elif w & 0xffc in (0x6a0, 0x6e0):
            lhs = signed(src1, 5) if w & 0xffc == 0x6a0 else self.read(side, src1)
            update = self.read(side ^ ((w >> 12) & 1), src2) | lhs
            name = "OR"
        elif w & 0xfc in (0x88, 0xc8):  # SET/CLR immediate, inclusive bit range
            low, high = (w >> 13) & 31, (w >> 8) & 31
            if high < low:
                raise ValueError("inverted CLR bit range")
            mask = ((1 << (high - low + 1)) - 1) << low
            rhs = self.read(side, src2)
            update = rhs & ~mask if w & 0xfc == 0xc8 else rhs | mask
            name = "CLR" if w & 0xfc == 0xc8 else "SET"
        elif w & 0xffc in (0x7a0, 0x7e0, 0x2a0):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            if w & 0xffc in (0x7a0, 0x7e0):
                lhs = signed(src1, 5) if w & 0xffc == 0x7a0 else self.read(side, src1)
                update = rhs & lhs
                name = "AND"
            else:
                update = rhs ^ signed(src1, 5)
                name = "XOR"
        elif w & 0x003ffffe == 0x000403e2:  # MVC CSR,Bn
            update = self.csr
            name = "MVC CSR"
        elif w & 0x0003effe == 0x3a2 and dst in (0, 1, 2, 3, 4):
            field = ("amr", "csr", "isr", "icr", "ier")[dst]
            value = self.read(1 ^ ((w >> 12) & 1), src2)
            if field == "csr":
                value &= 3
            setattr(self, field, value)
            name = f"MVC {field.upper()}"
        elif w & 0x17c in (0x04, 0x14, 0x34, 0x44, 0x64, 0x54, 0x74) or w & 0x7c in (0x6c, 0x7c):
            long = w & 0x0c == 0x0c
            op = (w & 0x7c) & ~8 if long else w & 0x17c
            size = {0x04: 2, 0x14: 1, 0x34: 1, 0x44: 2, 0x54: 2, 0x64: 4, 0x74: 4}[op]
            store = op in (0x34, 0x54, 0x74)
            base_bank = 1 if long else (w >> 7) & 1
            if long:
                src2 = 15 if w & 0x80 else 14
                src1 = (w >> 8) & 0x7fff
            base = self.read(base_bank, src2)
            mode = 1 if long else (w >> 9) & 15
            if dst >= 16 or (self.amr != 0 and src2 in (4, 5, 6, 7)):
                raise ValueError("addressing mode not modeled")
            if mode not in ((0, 1, 5, 10, 11) if store else (0, 1, 5, 9, 11)):
                raise ValueError(f"memory mode {mode} not modeled")
            offset = self.read(base_bank, src1) if mode == 5 else src1
            addr = (base + (size * offset * (1 if mode in (1, 5, 9) else -1) if mode not in (10, 11) else 0)) & MASK
            if addr % size:
                raise ValueError(f"unaligned access at {addr:08x}")
            name = {0x04: "LDHU", 0x14: "LDBU", 0x34: "STB", 0x44: "LDH", 0x54: "STH", 0x64: "LDW", 0x74: "STW"}[op]
            if store:
                raw = self.reg[side][dst]
                value = None if raw is None else raw & ((1 << (size * 8)) - 1)
                if 0x80000000 <= addr <= 0x80020000 - size:
                    self.ram[addr] = value
                    for i in range(size):
                        self.ram_bytes[addr + i] = None if value is None else (value >> (8 * i)) & 255
                elif value is not None and self.trace_mmio and (
                    0x02040000 <= addr < 0x02040180 or size == 4 and (addr in STARTUP_MMIO or 0x02010000 <= addr < 0x02032000 or 0x02090000 <= addr < 0x02091000)
                ):
                    self.mmio.append((pc, addr, value))
                    name = f"MMIO {name}"
                else:
                    value_text = "unknown" if value is None else f"{value:08x}"
                    raise ValueError(f"unmodeled write {addr:08x}={value_text}")
                if mode in (10, 11):
                    self.reg[base_bank][src2] = (base + size * src1 * (1 if mode == 11 else -1)) & MASK
            else:
                if (pc, addr, size) == (0xe1b4, 0x02000300, 4) and self.probe_0300 is not None:
                    value = self.probe_0300
                    self.probe_reads.append((pc, addr, value))
                    name = f"PROBE {name}"
                elif size == 4 and self.probe_308c is not None and addr in (0x02030088, 0x0203008c):
                    prior = next((v for _, a, v in reversed(self.mmio) if a == addr), None)
                    if prior is None and addr != 0x0203008c:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = self.probe_308c if prior is None else prior
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif size == 4 and (addr, pc) == (0x02030010, 0x1aa60) and self.probe_308c is not None:
                    prior = next((v for _, a, v in reversed(self.mmio) if a == addr), None)
                    if prior is None:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = prior
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif size == 1 and (addr, pc) in ((0x02040014, 0x13220), (0x02040014, 0x132b4), (0x02040014, 0x13308), (0x02040010, 0x12f98)) and self.probe_308c is not None:
                    prior = next((v for _, a, v in reversed(self.mmio) if a == addr), None)
                    if prior is None:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = prior & 255
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif addr >> 24 not in (0, 0x80):
                    raise ValueError(f"unmodeled read {addr:08x} ({size} bytes)")
                else:
                    raw = [self.guest_byte(a) for a in range(addr, addr + size)]
                    value = None if None in raw else int.from_bytes(bytes(raw), "little", signed=op == 0x44) & MASK
                self.loads.append((self.cycles + 5, side, dst, value))
                if mode in (9, 11):
                    self.reg[base_bank][src2] = addr if mode == 9 else (addr + size * src1) & MASK
            name += f" [{addr:08x}]=" + ("unknown" if value is None else f"{value:08x}")
        else:
            raise ValueError(f"unsupported instruction: {w:08x}")
        if update is not None:
            if dst >= 16:
                raise ValueError("register outside C62x register set")
            self.reg[side][dst] = update & MASK
            name += f" {'AB'[side]}{dst}={update & MASK:08x}"
        self.trace.append((pc, encoded, name))
        self.advance(pc + 4, cycles, target)

    def advance(self, new_pc, cycles, target):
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
    p.add_argument("--trace-mmio", action="store_true", help="log known startup writes without hardware effects")
    p.add_argument("--probe-0300", type=lambda s: int(s, 0),
                   help="hypothetical input for the AU V1 startup RMW, not a hardware default")
    p.add_argument("--probe-308c", type=lambda s: int(s, 0),
                   help="hypothetical initial config word at 0x0203008c; read back guest writes to 0x02030088/8c")
    p.add_argument("--host-actreq", action="store_true",
                   help="queue the original host activation command once at the AU foreground loop; no injected interrupt")
    args = p.parse_args()
    for value in (args.probe_0300, args.probe_308c):
        if value is not None and (not args.trace_mmio or not 0 <= value <= MASK):
            p.error("MMIO probes need --trace-mmio and a 32-bit value")
    cpu = CPU(parse(args.image.read_bytes()), trace_mmio=args.trace_mmio,
              probe_0300=args.probe_0300, probe_308c=args.probe_308c)
    mailbox = inspect(cpu.image) if args.host_actreq else None
    queued = False
    stop = "step budget"
    try:
        for _ in range(args.steps):
            if mailbox and not queued and cpu.pc == 0xf9b8 and cpu.csr & 1:
                cpu.queue_activation(mailbox)
                queued = True
            cpu.step()
    except ValueError as exc:
        stop = str(exc)
    for pc, word, name in cpu.trace:
        print(f"{pc:08x} {word:08x} {name}")
    if mailbox:
        indices = tuple(cpu.guest_byte(mailbox.control + offset) for offset in (0, 4, 8, 12))
        print(f"MAILBOX control={mailbox.control:08x} queued={queued} indices={indices} IER={cpu.ier:08x}")
    print(f"STOP pc={cpu.pc:08x} cycles={cpu.cycles} words={len(cpu.trace)} ram_locations={len(cpu.ram)} mmio_writes={len(cpu.mmio)} probe_reads={len(cpu.probe_reads)}: {stop}")


if __name__ == "__main__":
    main()
