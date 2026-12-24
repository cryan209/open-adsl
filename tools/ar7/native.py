"""Run the C62x interpreter through native/src/c62x.rs, with Python in charge.

The native core stops before any packet it cannot reproduce exactly, and
reset.CPU then executes it. Results are therefore the interpreter's own;
only `trace` differs: it lists Python's packets and the memory accesses at
WATCH, in the same text form, and omits the rest.
"""
import ctypes
from array import array
from collections.abc import MutableMapping

import dmt

from .reset import CPU

RAM, SIZE = 0x80000000, 0x20000
LOG = 4096
# line.py reads these from the trace: G.hs input, its sum, and the TX copy.
WATCH = (0x1B3E8, 0x1B3EC, 0x1B40C, 0x1B414, 0x1B44C, 0x4EC)
DECISION = 0x1C708  # A compare line.py reads by name, left to Python.
NO_PC = 0xFFFFFFFF
NEVER = (1 << 64) - 1
NAMES = {0x04: "LDHU", 0x14: "LDBU", 0x24: "LDB", 0x34: "STB",
         0x44: "LDH", 0x54: "STH", 0x64: "LDW", 0x74: "STW"}
BRANCHES, LOADS, SATS, REGS, SLOTS = 12, 25, 218, 283, 315


class Config(ctypes.Structure):
    _fields_ = [(n, ctypes.c_void_p) for n in ("image", "image_tag", "ram", "ram_tag", "payload")] + [
        (n, ctypes.c_uint64) for n in ("payload_len", "overlay_base", "overlay_window", "stop_pc", "stop_end", "bail_pc")] + [
        ("watch", ctypes.c_uint64 * 6), ("mmio_writes", ctypes.c_uint64), ("config_reads", ctypes.c_uint64),
        ("pause_after", ctypes.c_uint64)]


class GuestRam(MutableMapping):
    """reset.CPU.ram_bytes over flat buffers: address to byte, or None if unknown."""

    def __init__(self, known=()):
        self.data, self.tag = bytearray(SIZE), bytearray(SIZE)
        self.update(known)

    @staticmethod
    def index(addr):
        if not RAM <= addr < RAM + SIZE:
            raise KeyError(addr)
        return addr - RAM

    def __getitem__(self, addr):
        i = self.index(addr)
        if not self.tag[i]:
            raise KeyError(addr)
        return self.data[i] if self.tag[i] == 1 else None

    def __contains__(self, addr):
        return RAM <= addr < RAM + SIZE and bool(self.tag[addr - RAM])

    def __setitem__(self, addr, value):
        i = self.index(addr)
        if value is None:
            self.tag[i] = 2
        else:
            self.data[i] = value
            self.tag[i] = 1

    def write(self, addr, data):
        """Store consecutive known bytes."""
        i, end = self.index(addr), self.index(addr + len(data) - 1) + 1
        self.data[i:end] = data
        self.tag[i:end] = b"\1" * len(data)

    def __delitem__(self, addr):
        self[addr]
        self.tag[addr - RAM] = 0

    def __iter__(self):
        return (RAM + i for i, tag in enumerate(self.tag) if tag)

    def __len__(self):
        return SIZE - self.tag.count(0)


def flatten(image):
    """Resident bytes as reset.CPU finds them: the first section wins."""
    data, tag = bytearray(2 * SIZE), bytearray(2 * SIZE)
    for sec in image.sections:
        if sec.kind == "resident":
            for i, value in enumerate(image.payload(sec)):
                at = sec.address + i
                at = at - RAM + SIZE if at >= RAM else at
                if at < 2 * SIZE and not tag[at]:
                    data[at], tag[at] = value, 1
    return data, tag


def available():
    lib = dmt.native()
    return lib if lib and hasattr(lib, "oa_c62x_run") else None


def accelerate(cpu):
    """A NativeCPU continuing from `cpu`'s state, or `cpu` without the library.

    `cpu` must not be used afterwards: the two share their logs.
    """
    if type(cpu) is not CPU or not available():
        return cpu
    fast = object.__new__(NativeCPU)
    fast.__dict__.update(cpu.__dict__)
    fast.ram_bytes = GuestRam(cpu.ram_bytes)
    fast.__dict__.setdefault("mmio_last", [0, {}])  # Absent from older checkpoints.
    fast.link()
    return fast


def plain(cpu):
    """An ordinary CPU for a checkpoint that loads without the library."""
    if type(cpu) is not NativeCPU:
        return cpu
    slow = object.__new__(CPU)
    slow.__dict__.update({k: v for k, v in cpu.__dict__.items() if not k.startswith("_n_")})
    slow.ram_bytes = dict(cpu.ram_bytes)
    return slow


def number(value):
    return -1 if value is None else value


def maybe(value):
    return None if value < 0 else value


class NativeCPU(CPU):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.ram_bytes = GuestRam()
        self.link()

    def link(self):
        """Allocate the buffers shared with Rust; they hold nothing between runs."""
        self._n_image = flatten(self.image)
        self._n_state = array("q", bytes(8 * SLOTS))
        self._n_mmio = array("q", bytes(8 * 3 * LOG))
        self._n_events = array("q", bytes(8 * 5 * LOG))
        self._n_counts = array("Q", (0, 0))

    def __deepcopy__(self, memo):
        from copy import deepcopy
        return accelerate(deepcopy(plain(self), memo))

    def __reduce__(self):
        slow = plain(self)
        return accelerate, (slow,)

    def _store(self):
        s = self._n_state
        s[:12] = array("q", (self.pc, self.cycles, self.amr, number(self.icr), self.csr, self.ier, self.isr,
                             number(self.irp), number(self.nrp), int(self.irq_return_pending),
                             self.irq_returns, number(self.active_irq)))
        for at, items in ((BRANCHES, [v for item in self.branch for v in item]),
                          (LOADS, [v for ready, bank, reg, value in self.loads
                                   for v in (ready, 16 * bank + reg, number(value))]),
                          (SATS, self.sat_due)):
            s[at + 1:at + 1 + len(items)] = array("q", items)
        s[BRANCHES], s[LOADS], s[SATS] = len(self.branch), len(self.loads), len(self.sat_due)
        s[REGS:] = array("q", [-1 if v is None else v for bank in self.reg for v in bank])

    def _load(self):
        s = self._n_state
        (self.pc, self.cycles, self.amr, icr, self.csr, self.ier, self.isr, irp, nrp, pending,
         self.irq_returns, active) = s[:12]
        self.icr, self.irp, self.nrp, self.active_irq = maybe(icr), maybe(irp), maybe(nrp), maybe(active)
        self.irq_return_pending = bool(pending)
        self.branch = [(s[i], s[i + 1]) for i in range(BRANCHES + 1, BRANCHES + 1 + 2 * s[BRANCHES], 2)]
        self.loads = [(s[i], s[i + 1] >> 4, s[i + 1] & 15, maybe(s[i + 2]))
                      for i in range(LOADS + 1, LOADS + 1 + 3 * s[LOADS], 3)]
        self.sat_due = list(s[SATS + 1:SATS + 1 + s[SATS]])
        regs = [None if v < 0 else v for v in s[REGS:]]
        self.reg = [regs[:16], regs[16:]]
        wrote, seen = self._n_counts
        if wrote:
            m = self._n_mmio[:3 * wrote]
            self.mmio.extend(zip(m[::3], m[1::3], m[2::3]))
        if seen:
            e = self._n_events[:5 * seen]
            self.trace.extend(
                (pc, w, f"{NAMES[kind]} [{addr:08x}]=" + ("unknown" if v < 0 else f"{v:08x}"))
                for pc, w, kind, addr, v in zip(e[::5], e[1::5], e[2::5], e[3::5], e[4::5]))

    def run(self, budget, stop_pc=NO_PC, pause_after=NEVER, stop_end=None):
        """Execute natively; returns (packets, reason) as oa_c62x_run does."""
        lib = available()
        if (not lib or len(self.branch) > 5 or len(self.loads) > 64 or len(self.sat_due) > 64
                or any(a >> 24 in (0, 0x80) for a in self.irq_status)):
            return 0, 3
        base, window, payload = self.overlay_window or (0, 0, b"")
        address = lambda buf: ctypes.addressof((ctypes.c_char * len(buf)).from_buffer(buf))
        page = ctypes.c_char_p(payload)
        config = Config(address(self._n_image[0]), address(self._n_image[1]),
                        address(self.ram_bytes.data), address(self.ram_bytes.tag),
                        ctypes.cast(page, ctypes.c_void_p), len(payload), base, window,
                        stop_pc, stop_pc + 1 if stop_end is None else stop_end, DECISION, (ctypes.c_uint64 * 6)(*WATCH),
                        bool(self.trace_mmio), self.probe_308c is not None, pause_after)
        self._store()
        at = dmt.address
        result = lib.oa_c62x_run(ctypes.byref(config), at(self._n_state), budget, at(self._n_mmio),
                                 at(self._n_events), LOG, at(self._n_counts))
        self._load()
        return result >> 8, result & 255

    def run_to_return(self, budget, stop_pc=None, on_stop=None):
        returned = self.irq_returns
        stop = NO_PC if stop_pc is None else stop_pc
        while budget > 0:
            if self.pc == stop:
                on_stop()
            done, reason = self.run(budget, stop)
            budget -= done
            if reason == 3 and budget > 0:
                self.step()
                budget -= 1
            if self.irq_returns != returned:
                return True
        return False

    def advance_to(self, budget, start, end):
        done, reason = self.run(budget, start, stop_end=end)
        if reason == 3 and done < budget and not (done and start <= self.pc < end):
            self.step()
            done += 1
        return done

    def run_foreground(self, cycles, idle_pc):
        end = self.cycles + cycles
        moved = False
        while not (self.interruptible() and (self.cycles >= end or moved and self.pc == idle_pc)):
            done, reason = self.run(cycles + 1, idle_pc, end)
            if reason == 3:
                self.step()
            moved |= bool(done) or reason == 3
