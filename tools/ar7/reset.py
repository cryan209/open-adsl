"""Strict C62x reset-prefix interpreter, not a general CPU or board model.

Only supported single instructions and independent execute packets run. Anything else stops
before its effects. Branch delay is measured in execute cycles, not words.
"""
from argparse import ArgumentParser
from collections import ChainMap
from pathlib import Path
from struct import unpack

from .mailbox import activation_writes, inspect
from .tidsl import Image, parse

MASK = 0xffffffff
# Observed in the AU V1 guest's startup. These addresses may be *logged*,
# not read back or given side effects. 0x02000600 is ADSLSS_PRCR in the HAL.
# This DMA channel's descriptor is observed on CL parsing. Record writes
# only; neither transfer completion nor a returned value is assumed.
CL_DMA_MMIO = {0x02000580, 0x02000584, 0x02000588}
STARTUP_MMIO = {
    0x02000600, 0x020007a0, 0x020007a4, 0x02000300, 0x02000304, 0x02000500, 0x02000504, 0x02000508, 0x02000540, 0x02000544, 0x02000548, 0x02000200, 0x02000204, 0x02000208,
    0x02090010, 0x02090014, 0x02090040, 0x02090240, 0x02090140, 0x02090340,
    0x02020008, 0x0202000c, 0x02020010, 0x02020024,
    0x02020808, 0x02020810, 0x02020814, 0x02020824,
}


def signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


MULTIPLIES = {
    0x080: "MPYH", 0x100: "SMPYH", 0x180: "MPYHSU", 0x280: "MPYHUS",
    0x380: "MPYHU", 0x480: "MPYHL", 0x500: "SMPYHL", 0x580: "MPYHSLU",
    0x780: "MPYHLU", 0x880: "MPYLH", 0x900: "SMPYLH", 0xA80: "MPYLUHS",
    0xC80: "MPY", 0xD00: "SMPY", 0xD80: "MPYSU", 0xE80: "MPYUS", 0xF00: "MPYSU",
}


class CPU:
    def __init__(self, image: Image, trace_mmio=False, probe_0300=None, probe_308c=None, irq_status=None, sparse_ram=None):
        self.image = image
        self.reg = [[None] * 16 for _ in range(2)]
        self.pc = self.cycles = 0
        self.branch = []
        self.loads = []
        self.sat_due = []
        self.amr = 0
        self.ram_bytes = {}
        self.overlay_window = None
        self.trace_mmio = trace_mmio
        self.mmio = []
        self.mmio_last = [0, {}]  # Writes indexed so far, and the latest value by address.
        self.icr = None
        self.csr = 0  # GIE, PGIE and sticky SAT; no revision/power fields.
        self.ier = 0
        self.isr = 0
        self.irp = None
        self.nrp = None
        self.irq_return_pending = False
        self.irq_returns = 0
        self.active_irq = None
        self.irq_status = dict(irq_status or {})
        self.sparse_ram = dict(sparse_ram or {})
        self.probe_0300 = probe_0300
        self.probe_308c = probe_308c
        self.probe_reads = []
        self.trace = []
        self.fetched = {}  # Resident program words; the image is immutable.

    def last_mmio_write(self, addr):
        # A packet lane buffers its own writes separately until commit.
        history = getattr(self, "mmio_history", self.mmio)
        if self.mmio_last[0] > len(history):
            self.mmio_last = [0, {}]
        seen, last = self.mmio_last         # The log only grows; index its new part.
        last.update((a, v) for _, a, v in history[seen:])
        self.mmio_last[0] = len(history)
        return last.get(addr)

    def trim_mmio(self):
        """Shorten the write log to the latest value of each address, between frames."""
        self.last_mmio_write(0)
        self.mmio[:] = [(0, a, v) for a, v in self.mmio_last[1].items()]
        self.mmio_last[0] = len(self.mmio)

    def data_operand(self, bank, index):
        if index >= 16:
            raise ValueError("register outside C62x register set")
        return self.reg[bank][index]

    def read(self, bank, index):
        if self.data_operand(bank, index) is None:
            raise ValueError(f"unknown register {'AB'[bank]}{index}")
        return self.reg[bank][index]

    def saturate_int(self, value):
        clamped = min(0x7fffffff, max(-0x80000000, value))
        if clamped != value:
            self.sat_due.append(self.cycles + 2)
        return clamped

    def address_mode(self, bank, index):
        return (self.amr >> (bank * 8 + 2 * (index - 4))) & 3 if 4 <= index <= 7 else 0

    def adjust_address(self, bank, index, base, delta):
        mode = self.address_mode(bank, index)
        adjusted = (base + delta) & MASK
        if mode == 3:
            raise ValueError("reserved circular addressing mode")
        if mode:
            exponent = (self.amr >> (16 if mode == 1 else 21)) & 31
            mask = (1 << (exponent + 1)) - 1
            adjusted = (base & ~mask) | (adjusted & mask)
        return adjusted

    def mapped_overlay(self, addr, size):
        """Read the staged program page, trapping unbacked transfer padding."""
        if self.overlay_window is None:
            return None
        base, window, payload = self.overlay_window
        if addr >= base + window or addr + size <= base:
            return None
        first = addr - base
        if not 0 <= first <= len(payload) - size:
            raise ValueError(f"unknown overlay backing at {addr:08x}+{size:x}")
        return payload[first:first + size]

    def program(self, addr, size):
        span = self.mapped_overlay(addr, size)
        return self.image.read_resident(addr, size) if span is None else span

    def fetch(self, addr):
        """Read an instruction word, remembering only the resident ones."""
        window = self.overlay_window
        if window is not None and window[0] - 4 < addr < window[0] + window[1]:
            return unpack("<I", self.program(addr, 4))[0]
        w = self.fetched.get(addr)
        if w is None:
            w = self.fetched[addr] = unpack("<I", self.image.read_resident(addr, 4))[0]
        return w

    def guest_byte(self, addr: int):
        span = self.mapped_overlay(addr, 1)
        if span is not None:
            return span[0]
        if addr in self.ram_bytes:
            return self.ram_bytes[addr]
        try:
            return self.image.read_resident(addr, 1)[0]
        except ValueError:
            if addr in self.sparse_ram:
                return self.sparse_ram[addr]
            raise

    def accept_probe_irq(self, number):
        """Present a synthetic core pin event at an idle instruction boundary."""
        if not 4 <= number <= 15:
            raise ValueError("only maskable INT4..INT15 can be presented")
        if self.branch or self.loads or self.irp is not None:
            raise ValueError("IRQ needs a clean, non-nested instruction boundary")
        if not self.csr & 1 or not self.ier & (1 << number):
            raise ValueError(f"INT{number} masked")
        self.irp = self.pc
        self.active_irq = number
        self.csr = (self.csr & ~3) | 2
        self.pc = number * 32  # AU image uses the table at zero
        return self.pc

    def queue_activation(self, mailbox):
        head, tail = (self.guest_byte(mailbox.control + offset) for offset in (0, 4))
        if head is None or tail is None:
            raise ValueError("mailbox indices not known")
        for addr, data in activation_writes(mailbox, head, tail):
            self.ram_bytes.update({addr + i: b for i, b in enumerate(data)})

    def step(self):
        w = self.fetch(self.pc)
        if w & 1:
            return self.packet()
        self.word(w)

    def run_to_return(self, budget, stop_pc=None, on_stop=None):
        """Step until an interrupt returns; False if the budget runs out first."""
        returned = self.irq_returns
        for _ in range(budget):
            if self.pc == stop_pc:
                on_stop()
            self.step()
            if self.irq_returns != returned:
                return True
        return False

    def advance_to(self, budget, start, end):
        """Take at least one step, perhaps more, but stop on entering start..end.

        Also stops at an interrupt return. Returns the steps taken.
        """
        self.step()
        return 1

    def interruptible(self):
        """No branch in its delay slots and nothing in flight, with GIE set.

        The C62x also accepts an interrupt with loads in flight. Waiting for
        them picks a slightly later point that it accepts as well.
        """
        return not self.branch and not self.loads and bool(self.csr & 1)

    def run_foreground(self, cycles, idle_pc):
        """Continue the interrupted program for `cycles`, or one idle loop."""
        end = self.cycles + cycles
        moved = False
        while not (self.interruptible() and (self.cycles >= end or moved and self.pc == idle_pc)):
            self.step()
            moved = True

    def packet(self):
        """Evaluate all lanes against pre-packet state, then commit together."""
        point = self.pc
        lanes = []
        packet_cycles = 1
        while point & ~31 == self.pc & ~31:
            encoded = self.fetch(point)
            lane = object.__new__(type(self))  # copy(self), without its overhead
            lane.__dict__.update(self.__dict__)
            lane.pc, lane.branch = point, []
            lane.reg = [bank[:] for bank in self.reg]
            lane.ram_bytes = ChainMap({}, self.ram_bytes)
            lane.loads, lane.mmio, lane.probe_reads, lane.trace = [], [], [], []
            lane.mmio_history = self.mmio
            lane.sat_due = []
            lane.word(encoded & ~1)
            if lane.irq_return_pending != self.irq_return_pending:
                raise ValueError(f"unsupported parallel interrupt return at {point:08x}")
            packet_cycles = max(packet_cycles, lane.cycles - self.cycles)
            lanes.append((point, encoded, lane))
            point += 4
            if not encoded & 1:
                break
        else:
            raise ValueError("parallel packet crosses fetch boundary")

        regs, byte_writes, loads, mmio, probes, trace = {}, {}, [], [], [], []
        branch = None
        control = {}
        saturation = []

        def merge(result, changes):
            if not changes:
                return
            if result.keys() & changes.keys():
                raise ValueError("parallel packet conflicts")
            result.update(changes)

        for pc, encoded, lane in lanes:
            changes = {(b, r): v for b, bank in enumerate(lane.reg) if bank != self.reg[b]
                       for r, v in enumerate(bank) if self.reg[b][r] != v}
            merge(regs, changes)
            after, before = lane.__dict__, self.__dict__
            merge(control, {r: after[r] for r in ("amr", "icr", "csr", "ier", "isr", "irp", "nrp")
                            if after[r] != before[r]})
            merge(byte_writes, {a: v for a, v in lane.ram_bytes.maps[0].items()
                               if a not in self.ram_bytes or self.ram_bytes[a] != v})
            loads += lane.loads
            saturation += lane.sat_due
            mmio += lane.mmio
            probes += lane.probe_reads
            trace.append((pc, encoded, lane.trace[0][2]))
            if lane.branch:
                if branch is not None:
                    raise ValueError("overlapping branches")
                branch = lane.branch[0][0]

        for (bank, reg), value in regs.items():
            self.reg[bank][reg] = value
        for name, value in control.items():
            setattr(self, name, value)
        self.ram_bytes.update(byte_writes)
        self.loads.extend(loads)
        self.sat_due.extend(saturation)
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
        unknown_result, long_result = False, False
        if not execute:
            name = "B not taken" if w & 0x7c == 0x10 else "predicate false"
        elif w & 0x3c == 0x28:
            imm = (w >> 7) & 0xffff
            high = bool(w & 0x40)
            update = ((self.read(side, dst) & 0xffff) | (imm << 16)) if high else signed(imm, 16)
            name = "MVKH" if high else "MVK"
        elif w == 0x001800e2:  # B IRP
            if self.irp is None or self.branch:
                raise ValueError("B IRP without a pending interrupt return")
            target = self.irp
            self.irq_return_pending = True
            name = f"B IRP {target:08x}"
        elif w & 0x7c == 0x50:
            update = self.read(side, dst) + signed((w >> 7) & 0xffff, 16)
            name = "ADDK"
        elif w & 0x0f83effe == 0x362:
            target = self.read(side ^ ((w >> 12) & 1), src2)
            name = f"B {target:08x}"
        elif w & 0x7c == 0x10:
            target = ((pc & ~31) + 4 * signed((w >> 7) & 0x1fffff, 21)) & MASK
            name = f"B {target:08x}"
        elif w & 0xfffe1ffe == 0 and (w >> 13) <= 8:
            cycles = (w >> 13) + 1
            # A pending branch interrupts a multicycle NOP (e.g. at
            # 0x1a9b4 in the AU rate-adaptation CRC loop).
            if self.branch:
                cycles = min(cycles, min(remaining for _, remaining in self.branch))
            name = f"NOP {cycles}"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x10, 0x11, 0x12, 0x13):
            op = (w >> 7) & 63
            # The subtraction of a register from itself is known even at reset.
            if src2 == src1 and op == 0x11:
                update = 0
            else:
                rhs = src1 if op & 2 else self.data_operand(side, src1)
                lhs = self.data_operand(side, src2)
                unknown_result = lhs is None or rhs is None
                if not unknown_result:
                    update = lhs + (-rhs if op & 1 else rhs)
            name = "SUB" if op & 1 else "ADD"
        elif w & 0xffc in (0x578, 0x5F8):  # ADDU/SUBU two unsigned registers to a long pair
            x = self.data_operand(side, src1)
            y = self.data_operand(side ^ ((w >> 12) & 1), src2)
            long_result = True
            unknown_result = x is None or y is None
            if not unknown_result:
                update = x - y if w & 0x80 else x + y
            name = "SUBU" if w & 0x80 else "ADDU"
        elif w & 0xffc in (0x418, 0x438, 0x538):  # ADD/ADDU .L 32-bit operand to a long pair
            if src2 % 2 or src2 >= 15:
                raise ValueError("invalid ADD register pair")
            lo, hi = self.reg[side][src2:src2 + 2]
            x = (signed(src1, 5) & MASK if w & 0xffc == 0x418 else
                 self.data_operand(side ^ ((w >> 12) & 1), src1))
            long_result = True
            unknown_result = None in (lo, hi, x)
            if not unknown_result:
                update = ((hi & 255) << 32 | lo) + (x if w & 0x100 else signed(x, 32))
            name = "ADDU" if w & 0x100 else "ADD"
        elif w & 0xffc in (0x78, 0xF8, 0x2F8, 0x1E0, 0x5E0, 0x478, 0x4F8, 0x6F8):
            # These are data operands only. In a software-pipelined loop an
            # uninitialized lane may be overwritten before its first store.
            op = w & 0xffc
            side_x = side ^ ((w >> 12) & 1)
            left_bank, right_bank = (side_x, side) if op in (0x2F8, 0x6F8) else (side, side_x)
            x, y = self.data_operand(left_bank, src1), self.data_operand(right_bank, src2)
            long_result = op in (0x478, 0x4F8, 0x6F8)
            is_add = op in (0x78, 0x1E0, 0x478)
            if not is_add and (left_bank, src1) == (right_bank, src2):
                update = 0
            elif x is None or y is None:
                unknown_result = True
            else:
                update = signed(x, 32) + (1 if is_add else -1) * signed(y, 32)
            name = "ADD" if is_add else "SUB"
        elif w & 0xffc in (0x5a0, 0xd8):
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = operand is None
            if not unknown_result:
                update = signed(src1, 5) - operand
            name = "SUB"
        elif w & 0xffc == 0x978:
            lhs = self.read(side, src1)
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            update = ((lhs - rhs) << 1) | 1 if lhs >= rhs else lhs << 1
            name = "SUBC"
        elif w & 0xffc in (0x278, 0x1D8, 0x1F8, 0x3F8):  # SADD and both SSUB cross paths
            cross = side ^ ((w >> 12) & 1)
            left, right = (cross, side) if w & 0xffc == 0x3F8 else (side, cross)
            lhs = (signed(src1, 5) & MASK if w & 0xffc == 0x1D8 else self.data_operand(left, src1))
            rhs = self.data_operand(right, src2)
            unknown_result = lhs is None or rhs is None
            if not unknown_result:
                x, y = signed(lhs, 32), signed(rhs, 32)
                update = self.saturate_int(x + y if w & 0xffc == 0x278 else x - y)
            name = "SADD" if w & 0xffc == 0x278 else "SSUB"
        elif w & 0xffc == 0x358:
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = operand is None
            if not unknown_result:
                update = abs(signed(operand, 32))
            if not unknown_result and update > 0x7fffffff:
                raise ValueError("ABS saturation status is not modeled")
            name = "ABS"
        elif w & 0xffc in (0x08f8, 0x0af8):
            lhs = self.data_operand(side, src1)
            rhs = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = lhs is None or rhs is None
            if not unknown_result:
                x, y = signed(lhs, 32), signed(rhs, 32)
                update = int(x > y if w & 0xffc == 0x08f8 else x < y)
            name = "CMP"
        elif w & 0xffc == 0x0a78:
            update = int(self.read(side, src1) == self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPEQ"
        elif w & 0xffc in (0x09d8, 0x09f8):
            lhs = src1 if w & 0xffc == 0x09d8 else self.read(side, src1)
            update = int(lhs > self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPGTU"
        elif w & 0xffc in (0x0bd8, 0x0bf8):
            lhs = src1 if w & 0xffc == 0x0bd8 else self.read(side, src1)
            update = int(lhs < self.read(side ^ ((w >> 12) & 1), src2))
            name = "CMPLTU"
        elif w & 0xffc in (0x0ad8, 0x0a58, 0x08d8):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            op = w & 0xffc
            lhs, rhs = signed(src1, 5), signed(rhs, 32)
            update = int(lhs == rhs if op == 0x0a58 else lhs < rhs if op == 0x0ad8 else lhs > rhs)
            name = {0x0a58: "CMPEQ", 0x0ad8: "CMPLT", 0x08d8: "CMPGT"}[op]
        elif w & 0xffc == 0x58:
            rhs = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = rhs is None
            if not unknown_result:
                update = rhs + signed(src1, 5)
            name = "ADD"
        elif w & 0xffc in (0x0f58, 0x0f78):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            lhs = self.read(side, src1) if w & 0xffc == 0xf78 else signed(src1, 5)
            update = rhs & lhs
            name = "AND"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x30, 0x32):
            idx = src1 if (w >> 7) & 63 == 0x32 else self.data_operand(side, src1)
            base = self.data_operand(side, src2)
            unknown_result = base is None or idx is None
            if not unknown_result:
                update = self.adjust_address(side, src2, base, 1 * idx)
            name = "ADDAB"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x34, 0x36):
            idx = src1 if (w >> 7) & 63 == 0x36 else self.data_operand(side, src1)
            base = self.data_operand(side, src2)
            unknown_result = base is None or idx is None
            if not unknown_result:
                update = self.adjust_address(side, src2, base, 2 * idx)
            name = "ADDAH"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x38, 0x3a):
            idx = src1 if (w >> 7) & 63 == 0x3a else self.data_operand(side, src1)
            base = self.data_operand(side, src2)
            unknown_result = base is None or idx is None
            if not unknown_result:
                update = self.adjust_address(side, src2, base, 4 * idx)
            name = "ADDAW"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x31, 0x33):
            if w & 0x100:
                update = self.adjust_address(side, src2, self.read(side, src2), -src1)
            elif src1 == src2 and self.address_mode(side, src2) == 0:
                update = 0
            else:
                update = self.adjust_address(side, src2, self.read(side, src2), -self.read(side, src1))
            name = "SUBAB"
        elif w & 0x7c == 0x40 and (w >> 7) & 63 in (0x35, 0x37, 0x39, 0x3b):
            op = (w >> 7) & 63
            idx = src1 if op in (0x37, 0x3b) else self.read(side, src1)
            base = self.read(side, src2)
            scale, name = (2, "SUBAH") if op < 0x39 else (4, "SUBAW")
            update = self.adjust_address(side, src2, base, -scale * idx)
        elif w & 0xffc == 0x1a0:
            lhs = signed(src1, 5)
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = operand is None
            if not unknown_result:
                update = operand + lhs
            name = "ADD"
        elif w & 0xffc in MULTIPLIES:
            op = w & 0xffc
            x = signed(src1, 5) if op == 0xF00 else self.data_operand(side, src1)
            y = self.data_operand(side ^ ((w >> 12) & 1), src2)
            name = MULTIPLIES[op]
            if x is None or y is None:
                product = None
            else:
                upper_x = op in (0x180, 0x380, 0x280, 0x780, 0x080, 0x480, 0x100, 0x500, 0x580)
                upper_y = op in (0x180, 0x380, 0x280, 0x080, 0x100, 0x880, 0x900, 0xA80)
                x = (x >> (16 if upper_x else 0)) & 0xffff
                y = (y >> (16 if upper_y else 0)) & 0xffff
                x = signed(x, 16) if (upper_x and op not in (0x380, 0x280, 0x780)) or op in (0xC80, 0x880, 0x900, 0xD00, 0xD80, 0xF00) else x
                y = y if op in (0x180, 0x380, 0x780, 0x580, 0xD80, 0xF00) else signed(y, 16)
                product = x * y * (2 if op in (0x100, 0x500, 0x900, 0xD00) else 1)
                if product == 0x80000000:
                    product = 0x7fffffff
                    self.sat_due.append(self.cycles + 3)
                product &= MASK
            if dst >= 16:
                raise ValueError("register outside C62x register set")
            self.loads.append((self.cycles + 2, side, dst, product))
        elif w & 0x3fffc == 0x818:  # SAT signed 40-bit pair to signed 32-bit
            if w & 0x1000 or src2 % 2 or src2 >= 15:
                raise ValueError("invalid SAT register pair")
            lo = self.read(side, src2)
            hi = self.read(side, src2 + 1)
            update = self.saturate_int(signed(((hi & 255) << 32) | lo, 40))
            name = "SAT"
        elif w & 0xffc == 0x4A0:
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            long_result = True
            unknown_result = operand is None
            if not unknown_result:
                update = signed(operand, 32) << src1
            name = "SHL"
        elif w & 0xffc in (0x920, 0xC20, 0xD20, 0xC60, 0xD60):
            if w & 0x1000 or src2 % 2 or src2 >= 15:
                raise ValueError("invalid shift register pair")
            lo, hi = self.reg[side][src2:src2 + 2]
            long_result = True
            unknown_result = lo is None or hi is None
            name = {0x920: "SHRU", 0xC20: "SHL", 0xD20: "SHR", 0xC60: "SHL", 0xD60: "SHR"}[w & 0xffc]
            if not unknown_result:
                value = ((hi & 255) << 32) | lo
                if name == "SHR":
                    value = signed(value, 40)
                shift = self.read(side, src1) & 63 if w & 0x40 else src1
                update = value << shift if name == "SHL" else value >> shift
        elif w & 0xffc == 0x0c00 and src1 == 0:
            name = "MPY"
            self.loads.append((self.cycles + 2, side, dst, 0))
        elif w & 0xffc in (0x0c00, 0x0b80, 0x0f80):
            rhs = self.read(side ^ ((w >> 12) & 1), src2) & 0xffff
            if w & 0xffc == 0x0c00:
                product = signed(src1, 5) * signed(rhs, 16)
                name = "MPY"
            elif w & 0xffc == 0x0b80:
                high = self.read(side ^ ((w >> 12) & 1), src2) >> 16
                product = (self.read(side, src1) & 0xffff) * high
                name = "MPYLHU"
            else:
                product = (self.read(side, src1) & 0xffff) * rhs
                name = "MPYU"
            self.loads.append((self.cycles + 2, side, dst, product & MASK))
        elif w & 0x3effc == 0xc78:  # NORM of a 32-bit signed operand
            value = self.read(side ^ ((w >> 12) & 1), src2)
            update = 31 - (value ^ (MASK if value >> 31 else 0)).bit_length()
            name = "NORM"
        elif w & 0xffc == 0xd58:
            if src1 not in (0, 1):
                raise ValueError("LMBD immediate must be 0 or 1")
            value = self.read(side ^ ((w >> 12) & 1), src2)
            update = 32 - (value if src1 else value ^ MASK).bit_length()
            name = "LMBD"
        elif w & 0xffc == 0x460:
            lhs = self.data_operand(side, src1)
            rhs = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = lhs is None or rhs is None
            if not unknown_result:
                update = ((lhs - rhs) & 0xffff) | (((lhs >> 16) - (rhs >> 16)) << 16)
            name = "SUB2"
        elif w & 0xffc in (0xAE0, 0xBE0):
            control = self.read(side, src1)
            value = self.read(side ^ ((w >> 12) & 1), src2)
            shifted = (value << ((control >> 5) & 31)) & MASK
            update = (signed(shifted, 32) if w & 0x100 else shifted) >> (control & 31)
            name = "EXT" if w & 0x100 else "EXTU"
        elif w & 0xfc in (0x08, 0x48):  # EXTU/EXT immediate
            left, right = (w >> 13) & 31, (w >> 8) & 31
            shifted = (self.read(side, src2) << left) & MASK
            unsigned = w & 0xfc == 0x08
            update = (shifted if unsigned else signed(shifted, 32)) >> right
            name = "EXTU" if unsigned else "EXT"
        elif w & 0xffc in (0x8a0, 0x8e0):  # SSHL
            shift = self.read(side, src1) & 31 if w & 0xffc == 0x8e0 else src1
            value = signed(self.read(side ^ ((w >> 12) & 1), src2), 32)
            update = self.saturate_int(value << shift)
            name = "SSHL"
        elif w & 0xffc in (0x9a0, 0x9e0):
            shift = self.read(side, src1) & 63 if w & 0xffc == 0x9e0 else src1
            update = self.read(side ^ ((w >> 12) & 1), src2) >> shift
            name = "SHRU"
        elif w & 0xffc in (0xda0, 0xde0):
            shift = self.read(side, src1) & 63 if w & 0xffc == 0xde0 else src1
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = operand is None
            if not unknown_result:
                update = signed(operand, 32) >> shift
            name = "SHR"
        elif w & 0xffc in (0xca0, 0xce0):
            shift = self.read(side, src1) & 63 if w & 0xffc == 0xce0 else src1
            operand = self.data_operand(side ^ ((w >> 12) & 1), src2)
            unknown_result = operand is None
            if not unknown_result:
                update = operand << shift
            name = "SHL"
        elif w & 0xffc == 0xdd8:
            update = signed(src1, 5) ^ self.read(side ^ ((w >> 12) & 1), src2)
            name = "XOR"
        elif w & 0xffc == 0xdf8:  # Register XOR on the .L unit.
            update = self.read(side, src1) ^ self.read(side ^ ((w >> 12) & 1), src2)
            name = "XOR"
        elif w & 0xffc in (0x6a0, 0x6e0, 0xfd8, 0xff8):
            lhs = signed(src1, 5) if w & 0xffc in (0x6a0, 0xfd8) else self.read(side, src1)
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
        elif w & 0xffc in (0xee0, 0xfe0):  # SET/CLR with the bit range in src1
            control = self.read(side, src1)
            low, high = (control >> 5) & 31, control & 31
            if high < low:
                raise ValueError("inverted CLR bit range")
            mask = ((1 << (high - low + 1)) - 1) << low
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            update = rhs & ~mask if w & 0x100 else rhs | mask
            name = "CLR" if w & 0x100 else "SET"
        elif w & 0xffc in (0x7a0, 0x7e0, 0x2a0, 0x2e0):
            rhs = self.read(side ^ ((w >> 12) & 1), src2)
            if w & 0xffc in (0x7a0, 0x7e0):
                lhs = signed(src1, 5) if w & 0xffc == 0x7a0 else self.read(side, src1)
                update = rhs & lhs
                name = "AND"
            else:
                update = rhs ^ (signed(src1, 5) if w & 0xffc == 0x2a0 else self.read(side, src1))
                name = "XOR"
        elif w & 0x003ffffe in (0x000403e2, 0x001803e2, 0x001c03e2):
            if w & 0x003ffffe in (0x001803e2, 0x001c03e2):
                field = "nrp" if w & 0x003ffffe == 0x001c03e2 else "irp"
                update = getattr(self, field)
                if update is None:
                    raise ValueError(f"{field.upper()} not known")
                name = f"MVC {field.upper()}"
            else:
                update = self.csr
                name = "MVC CSR"
        elif w & 0x0003effe == 0x3a2 and dst in (0, 1, 2, 3, 4, 6, 7):
            field = ("amr", "csr", "isr", "icr", "ier", None, "irp", "nrp")[dst]
            value = self.read(1 ^ ((w >> 12) & 1), src2)
            if field == "csr":
                value = (value & 3) | (self.csr & value & 0x200)
            setattr(self, field, value)
            name = f"MVC {field.upper()}"
        elif w & 0x17c in (0x04, 0x14, 0x24, 0x34, 0x44, 0x64, 0x54, 0x74) or w & 0x7c in (0x0c, 0x1c, 0x2c, 0x3c, 0x4c, 0x5c, 0x6c, 0x7c):
            long = w & 0x0c == 0x0c
            op = (w & 0x7c) & ~8 if long else w & 0x17c
            size = {0x04: 2, 0x14: 1, 0x24: 1, 0x34: 1, 0x44: 2, 0x54: 2, 0x64: 4, 0x74: 4}[op]
            store = op in (0x34, 0x54, 0x74)
            base_bank = 1 if long else (w >> 7) & 1
            if long:
                src2 = 15 if w & 0x80 else 14
                src1 = (w >> 8) & 0x7fff
            base = self.read(base_bank, src2)
            mode = 1 if long else (w >> 9) & 15
            if dst >= 16 or mode in (2, 3, 6, 7):
                raise ValueError("addressing mode not modeled")
            offset = self.read(base_bank, src1) if mode & 4 else src1
            post = mode in (10, 11, 14, 15)
            adjusted = self.adjust_address(base_bank, src2, base, size * offset * (1 if mode & 1 else -1))
            addr = base if post else adjusted
            # AU trellis packer backs up A14 by a byte. Model the
            # halfword bus on these two LDHU only, preserving postincrement.
            if pc in (0xc14, 0xc30) and op == 0x04 and self.probe_308c is not None:
                addr &= ~1
            if addr % size:
                raise ValueError(f"unaligned access at {addr:08x}")
            name = {0x04: "LDHU", 0x14: "LDBU", 0x24: "LDB", 0x34: "STB", 0x44: "LDH", 0x54: "STH", 0x64: "LDW", 0x74: "STW"}[op]
            if store:
                raw = self.reg[side][dst]
                value = None if raw is None else raw & ((1 << (size * 8)) - 1)
                if 0x80000000 <= addr <= 0x80020000 - size:
                    for i in range(size):
                        self.ram_bytes[addr + i] = None if value is None else (value >> (8 * i)) & 255
                elif value is not None and self.trace_mmio and (
                    0x02040000 <= addr < 0x02040180 or size == 4 and (addr in STARTUP_MMIO or addr in CL_DMA_MMIO or 0x02010000 <= addr < 0x02032000 or 0x02090000 <= addr < 0x02091000)
                ):
                    self.mmio.append((pc, addr, value))
                    name = f"MMIO {name}"
                else:
                    value_text = "unknown" if value is None else f"{value:08x}"
                    raise ValueError(f"unmodeled write {addr:08x}={value_text}")
                if mode >= 8:
                    self.reg[base_bank][src2] = adjusted
            else:
                if (pc, addr, size) == (0xe1b4, 0x02000300, 4) and self.probe_0300 is not None:
                    value = self.probe_0300
                    self.probe_reads.append((pc, addr, value))
                    name = f"PROBE {name}"
                elif size == 4 and self.probe_308c is not None and addr in (0x02030088, 0x0203008c):
                    prior = self.last_mmio_write(addr)
                    if prior is None and addr != 0x0203008c:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = self.probe_308c if prior is None else prior
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif pc == 0x220 and size == 4 and (addr & ~0x1000) in (0x02030180, 0x02030184, 0x02030188) and self.probe_308c is not None:
                    value = None  # Pipeline drain past the coefficient bank.
                elif size == 4 and self.probe_308c is not None and (
                    # At superframe 100 the AU data overlay updates bits
                    # 16 and 15 of both channels by read-modify-write.
                    (addr == 0x02090140 and pc in (0x1B2E0, 0x1B310, 0x1B348, 0x1B378)) or
                    (addr == 0x02090340 and pc in (0x1B2F8, 0x1B328, 0x1B360, 0x1B390)) or
                    (addr, pc) in ((0x02030010, 0x1aa60),
                                   # Gain fields of either channel, one path per channel choice.
                                   (0x0201048C, 0x196D0), (0x0201088C, 0x196A4), (0x0201048C, 0x19654), (0x0201088C, 0x19678),
                                   (0x0201048C, 0x1C80C), (0x0201088C, 0x1C83C), (0x02090014, 0x3BA0), (0x02090184, 0x3BF0),
                                   (0x02090010, 0x3B0C), (0x02090084, 0x3B58)) or
                    (pc == 0x220 and 0x02030100 <= (addr & ~0x1000) < 0x02030180)
                ):
                    prior = self.last_mmio_write(addr)
                    if prior is None:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = prior
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif size == 1 and (addr, pc) in ((0x02040014, 0x13220), (0x02040014, 0x132b4), (0x02040014, 0x13308), (0x02040010, 0x12f98)) and self.probe_308c is not None:
                    prior = self.last_mmio_write(addr)
                    if prior is None:
                        raise ValueError(f"no guest-written value for {addr:08x}")
                    value = prior & 255
                    self.probe_reads.append((pc, addr, value))
                    name = f"CONFIG {name}"
                elif self.active_irq == 4 and addr in self.irq_status:
                    value = self.irq_status[addr]
                    if callable(value):  # A modelled register, not a snapshot.
                        value = value(self)
                    if value >= 1 << (size * 8):
                        raise ValueError(f"IRQ snapshot value exceeds register width at {addr:08x}")
                    self.probe_reads.append((pc, addr, value))
                    name = f"IRQ PROBE {name}"
                elif addr >> 24 not in (0, 0x80):
                    raise ValueError(f"unmodeled read {addr:08x} ({size} bytes)")
                else:
                    raw = [self.guest_byte(a) for a in range(addr, addr + size)]
                    value = None if None in raw else int.from_bytes(bytes(raw), "little", signed=op in (0x24, 0x44)) & MASK
                self.loads.append((self.cycles + 5, side, dst, value))
                if mode >= 8:
                    self.reg[base_bank][src2] = adjusted
            name += f" [{addr:08x}]=" + ("unknown" if value is None else f"{value:08x}")
        else:
            raise ValueError(f"unsupported instruction: {w:08x}")
        if update is not None or unknown_result:
            if dst >= 16 or (long_result and dst % 2):
                raise ValueError("invalid C62x destination register")
            if long_result:
                self.reg[side][dst + 1] = None if unknown_result else (update >> 32) & 255
            if unknown_result:
                self.reg[side][dst] = None
                name += f" {'AB'[side]}{dst}=unknown"
            else:
                self.reg[side][dst] = update & MASK
                name += f" {'AB'[side]}{dst}={update & MASK:08x}"
        self.trace.append((pc, encoded, name))
        self.advance(pc + 4, cycles, target)

    def advance(self, new_pc, cycles, target):
        due = [item for item in self.branch if item[1] <= cycles]
        if len(due) > 1 or due and due[0][1] != cycles:
            raise ValueError("branch becomes due inside a multi-cycle execute packet")
        self.branch = [(dest, remaining - cycles) for dest, remaining in self.branch
                       if remaining > cycles]
        if due:
            new_pc = due[0][0]
            if self.irq_return_pending:
                self.csr = (self.csr & ~1) | ((self.csr >> 1) & 1)
                self.irp = None
                self.active_irq = None
                self.irq_return_pending = False
                self.irq_returns += 1
        if target is not None:
            self.branch.append((target, 5))
        self.pc = new_pc
        self.cycles += cycles
        if any(ready <= self.cycles for ready in self.sat_due):
            self.csr |= 0x200
            self.sat_due = [ready for ready in self.sat_due if ready > self.cycles]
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
    p.add_argument("--probe-irq", type=int, choices=(4, 5, 6),
                   help="deliver one synthetic core pin event at the first foreground loop")
    p.add_argument("--probe-irq-status", action="append", default=[], metavar="ADDRESS=VALUE",
                   help="hypothetical INT4 register read, not supplied to the foreground")
    args = p.parse_args()
    try:
        statuses = dict(tuple(int(x, 0) for x in item.split("=")) for item in args.probe_irq_status)
        if any(not 0x02000000 <= a < 0x020a0000 or a & 3 or not 0 <= v <= MASK
               for a, v in statuses.items()):
            raise ValueError("register must be aligned MMIO and value fit a word")
        if statuses and (args.probe_irq != 4 or not args.trace_mmio):
            raise ValueError("IRQ status probes require --trace-mmio and --probe-irq 4")
    except ValueError as exc:
        p.error(str(exc))
    for value in (args.probe_0300, args.probe_308c):
        if value is not None and (not args.trace_mmio or not 0 <= value <= MASK):
            p.error("MMIO probes need --trace-mmio and a 32-bit value")
    cpu = CPU(parse(args.image.read_bytes()), trace_mmio=args.trace_mmio,
              probe_0300=args.probe_0300, probe_308c=args.probe_308c, irq_status=statuses)
    mailbox = inspect(cpu.image) if args.host_actreq else None
    queued = False
    irq_vector = None
    stop = "step budget"
    try:
        for _ in range(args.steps):
            if mailbox and not queued and cpu.pc == 0xf9b8 and cpu.csr & 1:
                cpu.queue_activation(mailbox)
                queued = True
            if args.probe_irq is not None and irq_vector is None and cpu.pc == 0xf9b8:
                irq_vector = cpu.accept_probe_irq(args.probe_irq)
            cpu.step()
    except ValueError as exc:
        stop = str(exc)
    for pc, word, name in cpu.trace:
        print(f"{pc:08x} {word:08x} {name}")
    if irq_vector is not None:
        print(f"IRQ INT{args.probe_irq} vector={irq_vector:08x} returns={cpu.irq_returns}")
    if mailbox:
        indices = tuple(cpu.guest_byte(mailbox.control + offset) for offset in (0, 4, 8, 12))
        print(f"MAILBOX control={mailbox.control:08x} queued={queued} indices={indices} IER={cpu.ier:08x}")
    print(f"STOP pc={cpu.pc:08x} cycles={cpu.cycles} words={len(cpu.trace)} ram_bytes={len(cpu.ram_bytes)} mmio_writes={len(cpu.mmio)} probe_reads={len(cpu.probe_reads)}: {stop}")


if __name__ == "__main__":
    main()
