"""Boot the FRITZ!Box 7390 BME modem image from reset in QEMU.

The image is loaded whole at 0x40010060, where its own pointers place it,
and starts at offset zero: the reset code copies the vector stubs, window
handlers and the 0x60000000 overlays from its copy table, clears BSS and
starts the RTOS. QEMU's test_kc705_be core differs from the BME core, and
this harness stands in for the differences through the debug channel:

* The firmware is XEA1. RFUE, its return from a user exception, is not an
  XEA2 instruction, so it is emulated at breakpoints on the three handler
  exits. Exceptions QEMU raises at its own vectors are passed to the
  firmware's stubs at 0x40001000 (kernel) and 0x40002000 (user).
* The firmware's timers are interrupts 0 and 1 at level 1. QEMU raises
  CCOMPARE0 and CCOMPARE1 on bits 6 and 10 at levels 2 and 3. Their traps
  mark the firmware's bit pending and gate QEMU's level-1 software interrupt
  (bit 7) through INTENABLE, so QEMU applies the firmware's own masking.
  Every firmware access to INTENABLE, INTERRUPT and INTCLEAR is emulated
  against those virtual registers.
* CACHEATTR does not exist on this core and is skipped.
* Device registers at 0xe0000000 fault on this core and are emulated:
  a store keeps its value for later loads. The two 16550 UARTs collect
  console output, and the receive core's symbol counter advances.

`-icount shift=5` makes CCOUNT advance about 1.3 cycles per instruction.
The firmware's 100 Hz tick then runs at about one seventh of real time.
"""
import argparse
import collections
import json
import math
import functools
import os
import re
import struct
import subprocess
import sys
import tempfile
import time

import ghs
import xtensa_probe as probe
from firmware_reference import fritz_component
from xtensa_disasm import decode

LOAD = 0x40010060
COPY_TABLE = 0x4015519c        # (dst, end, src) triples, zero terminated.
CODE_END = 0x127b10            # Component offset where strings begin.
WINDOW_VECTORS = 0x190ae0      # Component offset of the firmware's 0x40005000.
FIRMWARE_VECTORS = {"kernel": 0x40001000, "user": 0x40002000}
RFUE = (0x40108ab2, 0x60023a31, 0x60023e82)

# test_kc705_be GDB register numbers, measured against QEMU 11.1.1.
PC, PS, EPC1, EPC2, EPC3 = 0, 42, 85, 86, 87
EPS2, EPS3, INTENABLE, EXCCAUSE, EXCVADDR, A = 93, 94, 110, 112, 118, 124
# This core's vectors at its reset VECBASE 0x2000.
LEVEL2, LEVEL3, KERNEL, USER, DOUBLE = 0x2180, 0x21c0, 0x2300, 0x2340, 0x23c0
SOFT_BIT = 0x80                # QEMU's level-1 software interrupt.
# Firmware timer n: QEMU's CCOMPAREn bit, vector and return registers.
TIMERS = {0: (0x40, LEVEL2, EPC2, EPS2), 1: (0x400, LEVEL3, EPC3, EPS3)}
STUB = 0x2400                  # Scratch code below the firmware.

UARTS = (0xe00a0000, 0xe00a2000)
SYMBOL_COUNTER = 0xe0078780    # RMC sync count, checked by a watchdog.
FMC_SYNC = 0xe0008194         # 0xc0de until FMC microcode runs, then a count.
SYMBOLS_PER_TICK = 40          # 4000 DMT symbols a second, 100 ticks.
# Host port interface (HPI). A host frame is src, dest, op, -, ctag, len
# and up to 249 payload bytes, in a buffer the firmware allocates.
HPI_RX_BUFFER, HPI_TX_BUFFER = 0x40192848, 0x4019284c   # Pointers.
HPI_RX_READY = 0xe007000c      # Bit 0: a host frame is waiting.
HPI_TX_FULL = 0xe0070000       # Bit 7: the firmware posted a frame.
SYNC_STATUS = 0xe0070002       # Bit 0: sync interrupt, virtual bit 9.
SYNC_BIT = 9
# Serial register port to the analogue front end: command (bit 31 read,
# bit 30 write, register in the low 5 bits), read data, write data, status.
AFE_PORT = 0xe0018000
AFE_STATUS_DONE = 0x4          # Bit 0 busy clear, bit 2 read done.
# Register 0 bits 4-12 are the device ID. The driver accepts 225 and 241.
# Which part the 7390 carries is not known: 241 is an assumption.
AFE_ID = 241
RX_POWER = 0xe00c0600
RX_CONFIG = 0xe00c1800
# G.hs AGC on this image shifts the driver result down another 13 bits.
AGC_SHIFT = 13
# Bench reference level at minimum gain, in ADC counts per normalized unit.
ADC_SCALE = 256
# Eight DMA channels. Control at DMA_CONTROL + 4*ch: bits 16-28 cover byte count - 1,
# bit 12 active, bit 8 done, bit 0 start. Three address registers per
# channel follow at +0x40, +0x80 and +0xc0. A channel's interrupt is 20 + ch.
DMA_CONTROL, DMA_CHANNELS, DMA_IRQ = 0xe0030000, 8, 20
SHUTDOWN_LOOP = LOAD + 0xbc1c2
TX_MAP, TX_VALUES = 0xca000000, 0xca010000
BFIFO = 0xc5000008
BFIFO_SIZE = 0x304
BFIFO_INITIAL_SIZE = 0x1904
AFIFO = 0xc4000000
AFIFO_SIZE = 0x8000
AFIFO_CAPTURE = 0x4033fd40
HPI_DEBUG = 0x402cb314         # 2 or more logs every executed host frame.
LOG = 0x403566a8               # u16 head, then 1000 records of 48 bytes.
LOG_RECORDS, LOG_SIZE = 1000, 48


@functools.cache
def image():
    return fritz_component()[1]


def copy_table(data=None):
    """The reset code's (runtime address, component offset, length) copies."""
    data = image() if data is None else data
    out, o = [], COPY_TABLE - LOAD
    while True:
        dst, end, src = struct.unpack_from(">3I", data, o)
        o += 12
        if not (dst or end or src):
            return out
        out.append((dst, src - LOAD, end - dst))


def code_regions(data=None):
    """Executable (runtime address, component offset, length) ranges."""
    data = image() if data is None else data
    return [(LOAD, 0, CODE_END)] + [r for r in copy_table(data) if r[0] >= 0x60000000]


def scan(pattern, data=None):
    """Runtime addresses of RST-format instructions whose text matches."""
    data = image() if data is None else data
    hits = []
    for dst, off, n in code_regions(data):
        for i in range(off, off + n - 2):
            if data[i] >> 4 == 0 and data[i+2] in (0x00, 0x30, 0x31):
                if re.fullmatch(pattern, decode(data, i)[1]):
                    hits.append((dst - off + i, decode(data, i)[1]))
    return hits


@functools.cache
def sites():
    """Interrupt-register accesses and timer writes the harness emulates."""
    intregs = dict(scan(r"(rsr|wsr) a\d+, (intenable|interrupt|intclear)"))
    ccompare = {a: int(t[-1]) for a, t in scan(r"wsr a\d+, ccompare[01]")}
    return intregs, ccompare


# Host API ops, named from strings in their handlers.
OPS = {3: "apiProvisionPort", 4: "apiEnable", 5: "apiActivate", 6: "apiDeactivate",
       8: "apiReset", 9: "apiSetSystemInfo", 66: "apiAVMSetDslConfig",
       75: "apiAVMGetDslStats", 77: "apiAVMGetDslParams", 192: "apiPortStatus",
       194: "apiSystemStatus", 198: "apiVersions"}
OK, BAD_PORT, BAD_LENGTH, BAD_VALUE, NOT_PROVISIONED = 0x01, 0x88, 0x8a, 0x8b, 0x8c


@functools.cache
def _ghs_refs():
    # Three A43 downstream carriers, with three guard bins on each side.
    refs = []
    for k in ghs.carriers("c"):
        for tone in range(k - 3, k + 4):
            phases = [math.tau * tone * n / 256 for n in range(256)]
            refs.append((tuple(map(math.cos, phases)), tuple(map(math.sin, phases))))
    return refs


def afe_gain(afe):
    """CPE6 gain indices. Model one dB per step pending board measurements."""
    lna = afe[31] & 15
    # Invert the PGA1 table selected at 0x401552cc. Its four banks begin
    # at indices 0, 6, 12 and 18. Register 1 holds bank and fine code.
    bank = (afe[1] >> 6) & 15
    pga1 = {0: 0, 8: 6, 12: 12, 14: 18}.get(bank, 0) + ((afe[1] >> 22) & 7)
    pga2 = afe[8] & 7
    return 10 ** ((lna + pga1 + pga2) / 20)


def ghs_report(samples):
    """Model the A43 receive engine for one 256-sample window at ghs.FS.

    Type 3 delivers signed complex bins to the guest detector. The gain and
    quadrature convention are bench choices. Unmodelled fields stay zero.
    """
    if len(samples) != 256:
        raise ValueError("expected 256 samples")
    report = bytearray(BFIFO_SIZE)
    report[3] = 3
    for i, z in enumerate(ghs.project(samples, 0, 256, _ghs_refs())):
        pair = [max(-32768, min(32767, round(v * 32767))) for v in (z.real, -z.imag)]
        struct.pack_into(">hh", report, 4 + 4*i, *pair)
    return bytes(report)


def system_info(psd_mask=1, ports=1):
    """apiSetSystemInfo payload (88 bytes, destination 0). Byte 61 is the
    PSD mask ID, checked against the firmware's table, and byte 62 caps
    the port count. Customer ID and keys (bytes 0-57) are left zero."""
    payload = bytearray(88)
    payload[61], payload[62] = psd_mask, ports
    return bytes(payload)


def provisioning(modes=1, tones=0x11, board=1, ghs_sets=0):
    """apiProvisionPort payload (130 bytes, destination port + 1). Only the
    fields the firmware rejects when zero are set: the 32-bit word at
    bytes 2-5, the tone configuration at byte 79 (transmit in bits 0-1,
    receive in bits 4-5, each 1 to 4) and the board type at byte 124 (1 or
    2). Byte 80 selects G.hs tone sets. Zero keeps the idle-only
    baseline. The parser rejects bits 2 and 3 set together."""
    payload = bytearray(130)
    payload[2:6] = struct.pack(">I", modes)
    payload[79] = tones
    payload[80] = ghs_sets
    payload[124] = board
    return bytes(payload)


def cformat(fmt, args):
    """Render a C printf format against 32-bit argument words."""
    args = list(args)

    def conv(m):
        spec = m.group(0)
        if spec == "%%":
            return "%"
        v = args.pop(0) if args else 0
        kind = spec[-1]
        if kind == "s":
            text = string_at(v)
            return text if text is not None else f"<str@{v:x}>"
        if kind == "p":
            return f"{v:#x}"
        if kind == "c":
            return chr(v & 0xff)
        if kind in "di":
            v -= (v & 0x80000000) << 1
        return ("%" + spec[1:].replace("l", "").replace("u", "d")) % v
    return re.sub(r"%[-+ #0]*\d*(?:\.\d+)?l*[diuxXcsp%]", conv, fmt)


def string_at(addr, data=None):
    """A NUL-terminated string from the image, or None outside it."""
    data = image() if data is None else data
    o = addr - LOAD
    if 0 <= o < len(data) and b"\0" in data[o:o+512]:
        return data[o:data.index(b"\0", o)].decode("latin1")
    return None


class Boot:
    """The BME image running from reset. Use as a context manager."""

    def __init__(self, log=None):
        data = image()
        self.file = tempfile.NamedTemporaryFile(suffix=".bin")
        self.file.write(data)
        self.file.flush()
        args = ["qemu-system-xtensaeb", "-cpu", "test_kc705_be", "-M", "sim", "-m", "2G",
                "-S", "-icount", "shift=5", "-display", "none", "-nodefaults", "-nic", "none",
                "-monitor", "none", "-gdb", "stdio",
                "-device", f"loader,file={self.file.name},addr={LOAD:#x},force-raw=on,cpu-num=0"]
        if log:
            args += ["-d", "int,unimp,guest_errors", "-D", log]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except BaseException:
            self.file.close()
            raise
        try:
            self._reset(data)
        except BaseException:
            self.close()
            raise

    def _reset(self, data):
        self.g = probe.Guest(self.proc)
        self.events = collections.Counter()
        self.mmio = {}
        self.accesses = collections.Counter()
        self.console = {u: bytearray() for u in UARTS}
        self.venable = self.vpending = 0
        self.armed = set()
        self.symbols = 0
        self.dma_started = set()
        self.afifo = None
        self.bfifo = collections.deque()
        self.rx_rms = 0.0
        self.tx_tables = {}
        self.afe = [0] * 32
        self.afe[0] = AFE_ID << 4
        self.intregs, self.ccompare = sites()
        self.write(0x2000, data[WINDOW_VECTORS:WINDOW_VECTORS+0x180])
        # QEMU's level-1 software interrupt stays pending; INTENABLE gates it.
        self.write(STUB, bytes.fromhex("05e231"))             # wsr a5, intset
        self.g.put(PC, STUB)
        self.g.put(A+5, SOFT_BIT)
        self.g.command("s")
        stops = [LEVEL2, LEVEL3, KERNEL, USER, DOUBLE, SHUTDOWN_LOOP, *RFUE, *self.intregs, *self.ccompare]
        for bp in stops:
            if self.g.command(f"Z0,{bp:x},3") != "OK":
                raise RuntimeError(f"breakpoint at {bp:#x} refused")
        self.g.put(PS, 0x1f)
        self.g.put(PC, LOAD)
        self.sync()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        for pipe in (self.proc.stdin, self.proc.stdout):
            pipe.close()
        self.file.close()

    def write(self, addr, raw):
        if self.g.command(f"M{addr:x},{len(raw):x}:{raw.hex()}") != "OK":
            raise RuntimeError(f"guest write at {addr:#x} failed")

    def read(self, addr, n):
        return self.g.read_memory(addr, n)

    def word(self, addr):
        return struct.unpack(">I", self.read(addr, 4))[0]

    def insn(self, pc):
        return decode(self.read(pc, 4), pc, pc)

    def sync(self):
        """Program QEMU's INTENABLE from the virtual interrupt state."""
        real = sum(TIMERS[n][0] for n in self.armed)
        if self.vpending & self.venable:
            real |= SOFT_BIT
        self.g.put(INTENABLE, real)

    def resume_after(self, pc, length):
        self.g.put(PC, pc + length)
        self.g.put(PS, self.g.get(PS) & ~0x10)       # Leave the exception.

    def step_over(self, pc):
        self.g.command(f"z0,{pc:x},3")
        self.g.command("s")
        self.g.command(f"Z0,{pc:x},3")

    def intreg(self, pc):
        op, t, reg = re.fullmatch(r"(rsr|wsr) a(\d+), (\w+)", self.intregs[pc]).groups()
        t = int(t)
        if op == "rsr":
            self.g.put(A+t, self.venable if reg == "intenable" else self.vpending)
        else:
            v = self.g.get(A+t)
            if reg == "intenable":
                self.venable = v
            elif reg == "interrupt":     # INTSET
                self.vpending |= v
            else:
                self.vpending &= ~v
            self.sync()
        self.events[reg] += 1
        self.g.put(PC, pc + 3)

    def load(self, addr, size):
        """A device register read."""
        if addr == RX_POWER:
            # At 0x400153f0 the driver selects a 2- or 4-bit shift from
            # bit 3 of RX_CONFIG. Keep the raw word positive for SRAI.
            shift = 2 if self.mmio.get(RX_CONFIG, 0) & 8 else 4
            counts = self.rx_rms * ADC_SCALE * afe_gain(self.afe)
            self.events["rms_reads"] += 1
            return min(0x7fffffff, round(counts * (1 << (AGC_SHIFT + shift))))
        if addr == SYMBOL_COUNTER:
            # Never the same on two reads, so the watchdog sees symbols.
            self.symbols += 1
            return (SYMBOLS_PER_TICK * self.events["timer0"] + self.symbols) & 0xffff
        if addr == FMC_SYNC and self.mmio.get(addr, 0) != 0xc0de:
            # The FMC's sync count, which its microcode would advance.
            self.symbols += 1
            return (self.mmio.get(addr, 0) + SYMBOLS_PER_TICK * self.events["timer0"]
                    + self.symbols) & 0xffff
        if addr & ~0xfff in self.console and addr & 0xfff == 20:
            return 0x60                  # 16550 LSR: transmitter empty.
        if addr == AFE_PORT + 12:
            return AFE_STATUS_DONE
        return self.mmio.get(addr, 0)

    def store(self, addr, size, value):
        """A device register write."""
        self.mmio[addr] = value
        if DMA_CONTROL <= addr < DMA_CONTROL + 4 * DMA_CHANNELS:
            channel = (addr - DMA_CONTROL) // 4
            if value & 0x1001 == 0x1001:
                self.dma_started.add(channel)
            else:
                self.dma_started.discard(channel)
        if addr == AFE_PORT:
            reg = value & 0x1f
            if value & 0x80000000:
                self.mmio[AFE_PORT + 4] = self.afe[reg]
            elif value & 0x40000000:
                self.afe[reg] = self.mmio.get(AFE_PORT + 8, 0)
                # CPE6 driver starts ADC/DAC calibration, then polls completion.
                if reg == 12 and self.afe[reg] == 1:
                    self.afe[7] |= 0x10000
                if reg == 13 and self.afe[reg] == 1:
                    self.afe[15] |= 0x10
            self.events["afe"] += 1
        uart = addr & ~0xfff
        if uart in self.console and addr == uart and not self.mmio.get(uart+12, 0) & 0x80:
            self.console[uart].append(value & 0xff)

    def device(self, epc, length, text):
        m = re.fullmatch(r"(l32i|s32i|l16ui|l16si|s16i|l8ui|s8i)(?:\.n)? a(\d+), a\d+, -?\d+", text)
        if not m:
            return False
        op, t = m.group(1), int(m.group(2))
        addr = self.g.get(EXCVADDR)
        size = {"32": 4, "16": 2, "8": 1}[re.search(r"32|16|8", op).group()]
        if op.startswith("s"):
            self.store(addr, size, self.g.get(A+t) & ((1 << 8*size) - 1))
            self.accesses[("w", addr)] += 1
        else:
            value = self.load(addr, size) & ((1 << 8*size) - 1)
            if op == "l16si" and value & 0x8000:
                value -= 0x10000
            self.g.put(A+t, value & 0xffffffff)
            self.accesses[("r", addr)] += 1
        self.resume_after(epc, length)
        return True

    def cont(self, seconds):
        return self.g.continue_for(seconds)

    def handle(self, pc):
        """Service one stop. Returns a reason to stop, or None to carry on."""
        g = self.g
        if pc == SHUTDOWN_LOOP:
            return ("shutdown", pc)
        if pc in self.intregs:
            self.intreg(pc)
            return None
        if pc in self.ccompare:
            # The real write clears QEMU's pending timer bit and rearms it.
            n = self.ccompare[pc]
            self.step_over(pc)
            self.armed.add(n)
            self.sync()
            self.events[f"ccompare{n}"] += 1
            return None
        if pc in RFUE:
            # XEA1 return from user exception: to EPC1, interrupts open.
            self.events["rfue"] += 1
            g.put(PC, g.get(EPC1))
            g.put(PS, (g.get(PS) & ~0x1f) | 0x20)
            return None
        for n, (_, vector, epc, eps) in TIMERS.items():
            if pc == vector:
                # Disarmed until the firmware writes CCOMPAREn again.
                self.events[f"timer{n}"] += 1
                self.vpending |= 1 << n
                if n == 0:
                    self.sync_interrupt()
                    self.complete_dma()
                self.armed.discard(n)
                self.sync()
                g.put(PC, g.get(epc))
                g.put(PS, g.get(eps))
                return None
        if pc in (KERNEL, USER):
            epc, cause = g.get(EPC1), g.get(EXCCAUSE)
            length, text = self.insn(epc)
            if cause == 0 and re.fullmatch(r"[rwx]sr a\d+, cacheattr", text):
                self.events["cacheattr"] += 1
                self.resume_after(epc, length)
                return None
            # The driver writes 32-bit values at halfword offsets in FMC RAM.
            unaligned_fmc = cause == 9 and 0xe0008040 <= g.get(EXCVADDR) < 0xe000a040
            if (cause in (13, 15) or unaligned_fmc) and self.device(epc, length, text):
                return None
            self.events[("exception", cause)] += 1
            if cause not in (1, 4, 5):           # syscall, interrupt, alloca
                return ("exception", epc, cause, text, g.get(EXCVADDR))
            g.put(PC, FIRMWARE_VECTORS["user" if pc == USER else "kernel"])
            return None
        return ("stop", pc)

    def queue_ghs(self, samples):
        """Queue normalized downstream PCM for the live A43 detector."""
        if len(samples) % 256:
            raise ValueError("G.hs input must contain whole 256-sample windows")
        for i in range(0, len(samples), 256):
            window = samples[i:i+256]
            rms = math.sqrt(math.fsum(float(x)**2 for x in window) / 256)
            self.bfifo.append((ghs_report(window), rms))

    def queue_bfifo(self, report):
        """Supply one complete receive-engine report, including its header."""
        if len(report) != BFIFO_SIZE:
            raise ValueError(f"expected a {BFIFO_SIZE}-byte BFIFO report")
        self.bfifo.append((bytes(report), 0.0))

    def complete_dma(self):
        """Finish every started DMA transfer: set done, raise its interrupt.
        BFIFO waits for input. Other transfers finish on the next tick."""
        for ch in sorted(self.dma_started):
            addr = DMA_CONTROL + 4 * ch
            control = self.mmio[addr]
            src = self.mmio.get(addr + 0x80, 0)
            size = ((control >> 16) & 0x1fff) + 1
            dst = self.mmio[addr + 0xc0]
            data = None
            if ch == 4 and 0x40000000 <= src < 0x41000000 and 0x40000000 <= dst < 0x41000000:
                # The DMT driver stages its tables in RAM before uploading them.
                data = self.read(src, size)
            elif dst in (TX_MAP, TX_VALUES) and size == 8192:
                self.tx_tables[dst] = self.read(src, size)
            elif src == BFIFO:
                if size not in (BFIFO_SIZE, BFIFO_INITIAL_SIZE):
                    raise ValueError(f"unexpected BFIFO transfer size {size}")
                if not self.bfifo:
                    continue
                # The initial descriptor spans 1600 bins, later ones 192.
                # Only the first 21 bins are populated by the A43 model.
                # Latch the input level when DMA consumes the window. The
                # firmware samples it later, after adjusting the AFE gain.
                report, self.rx_rms = self.bfifo.popleft()
                data = report.ljust(size, b"\0")
                self.events["bfifo_reports"] += 1
            elif self.afifo is not None and AFIFO <= src < AFIFO + AFIFO_SIZE:
                offset = src - AFIFO
                data = self.afifo[offset:offset + size]
                if len(data) != size:
                    raise ValueError("DMA extends beyond the AFIFO snapshot")
                self.events["afifo_bytes"] += size
            if data is not None:
                for i in range(0, size, 1024):
                    self.write(dst + i, data[i:i+1024])
            self.dma_started.remove(ch)
            self.mmio[addr] = control | 0x100
            self.vpending |= 1 << (DMA_IRQ + ch)
            self.events[f"dma{ch}"] += 1
        self.sync()

    def raise_interrupt(self, bit):
        self.vpending |= 1 << bit
        self.sync()

    def sync_interrupt(self):
        """Wake the firmware's sync task. Raised once a tick, which is a
        guess at the rate: it polls the HPI mailbox in both directions."""
        self.mmio[SYNC_STATUS] = self.mmio.get(SYNC_STATUS, 0) | 1
        self.raise_interrupt(SYNC_BIT)

    def send(self, src, dest, op, ctag=0, payload=b""):
        """Post one host frame to the firmware's receive buffer."""
        if len(payload) > 249:
            raise ValueError("HPI payloads are at most 249 bytes")
        if self.mmio.get(HPI_RX_READY, 0) & 1:
            raise RuntimeError("the previous host frame is still waiting")
        frame = bytes([src, dest, op, 0, ctag, len(payload)]) + payload
        self.write(self.word(HPI_RX_BUFFER), frame)
        self.mmio[HPI_RX_READY] = self.mmio.get(HPI_RX_READY, 0) | 1
        self.sync_interrupt()

    def receive(self):
        """The frame the firmware posted to the host, or None. Frees the slot."""
        if not self.mmio.get(HPI_TX_FULL, 0) & 0x80:
            return None
        base = self.word(HPI_TX_BUFFER)
        head = self.read(base, 6)
        frame = head + self.read(base + 6, head[5]) if head[5] else head
        self.mmio[HPI_TX_FULL] &= ~0x80
        return frame

    def request(self, src, dest, op, ctag=0, payload=b"", ticks=10):
        """Send a host frame and return the firmware's frames for it, waiting
        up to `ticks` timer ticks for the one that echoes op and ctag."""
        self.send(src, dest, op, ctag, payload)
        frames, deadline = [], self.events["timer0"] + ticks
        while self.events["timer0"] < deadline:
            reason = self.run(30, ticks=self.events["timer0"] + 1)
            if reason[0] != "ticks":
                raise RuntimeError(f"firmware stopped: {reason}")
            while (frame := self.receive()) is not None:
                frames.append(frame)
                if frame[2] == op and frame[4] == ctag:
                    return frames
        return frames

    def start_line(self, port=0, *, profile=1, modes=1, tones=0x11, board=1, ghs_sets=0):
        """Set system information, provision and enable a port. Enabling
        starts the line in G.hs; no reply to it has been seen. Returns the
        reply status of each attempted step, None where none came.
        Stop at the first rejection or missing reply."""
        self.receive()
        steps = (("system info", 0, 9, system_info(profile, port + 1), 120),
                 ("provision", port + 1, 3, provisioning(modes, tones, board, ghs_sets), 60),
                 ("enable", port + 1, 4, b"", 170 if ghs_sets else 60))
        statuses = {}
        for ctag, (name, dest, op, payload, ticks) in enumerate(steps, 1):
            frames = self.request(0, dest, op, ctag, payload, ticks)
            reply = [f for f in frames if f[2] == op and f[4] == ctag]
            statuses[name] = reply[0][3] if reply else None
            if statuses[name] != OK:
                break
        return statuses

    def run(self, seconds=10.0, ticks=None):
        """Run for `seconds` of host time or until `ticks` timer interrupts.
        Returns ("running", pc), ("ticks", pc) or the reason it stopped."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if ticks is not None and self.events["timer0"] >= ticks:
                return ("ticks", self.g.get(PC))
            interrupted = self.cont(min(left, 0.5) if ticks is not None else left)
            pc = self.g.get(PC)
            if interrupted:
                continue
            reason = self.handle(pc)
            if reason:
                return reason
        return ("running", self.g.get(PC))

    def log(self):
        """The firmware's printf ring: (timestamp, text), oldest first."""
        head = struct.unpack(">H", self.read(LOG, 2))[0]
        raw = self.read(LOG + 4, LOG_RECORDS * LOG_SIZE)
        entries = []
        for i in range(LOG_RECORDS):
            record = raw[LOG_SIZE*i:LOG_SIZE*(i+1)]
            stamp, fmt = struct.unpack_from(">I4xI", record, 4)
            if not fmt:
                continue
            text = string_at(fmt)
            args = struct.unpack_from(">8I", record, 16)
            entries.append(((i - head - 1) % LOG_RECORDS, stamp,
                            cformat(text, args) if text is not None else f"<format {fmt:#x}>"))
        return [(stamp, text.rstrip()) for _, stamp, text in sorted(entries)]


def capture_afifo(data):
    """Run the image's diagnostic capture in a disposable guest.

    Enter the capture block from the AFIFO init task's 32-byte stack
    frame. Stop before its caller-specific logging and state transition.
    """
    if len(data) != AFIFO_SIZE:
        raise ValueError("expected a 32768-byte AFIFO snapshot")
    with Boot() as boot:
        boot.afifo = bytes(data)
        reason = boot.run(120, ticks=30)
        if reason[0] != "ticks":
            raise RuntimeError(f"boot failed: {reason}")
        boot.receive()
        boot.send(0, 0, 9, 1, system_info())
        for offset in (0xe4483, 0x450cb):
            pc = LOAD + offset
            if boot.g.command(f"Z0,{pc:x},3") != "OK":
                raise RuntimeError(f"breakpoint at {pc:#x} refused")
            reason = boot.run(120, ticks=180)
            if reason != ("stop", pc):
                raise RuntimeError(f"expected {pc:#x}, stopped at {reason}")
            if offset == 0xe4483:
                boot.g.put(PC, LOAD + 0x450ba)
        if boot.events["afifo_bytes"] != AFIFO_SIZE:
            raise RuntimeError("incomplete AFIFO capture")
        return boot.read(AFIFO_CAPTURE, AFIFO_SIZE)


def check_c_tones(boot):
    """Exercise the guest detector first with silence, then A43 C-TONES."""
    result = {}
    for name, samples, ticks in (("silence", [0.0] * (48 * 256), 100),
                                 ("c_tones", ghs.startup("c")[:64 * 256], 70)):
        before = boot.events["bfifo_reports"]
        boot.queue_ghs(samples)
        stop = boot.run(120, ticks=boot.events["timer0"] + ticks)
        count = boot.events["bfifo_reports"] - before
        detected = any("signal Det for Set:" in line for _, line in boot.log())
        result[name] = dict(reports=count, detected=detected, stop=stop)
        if stop[0] != "ticks" or count != len(samples) // 256 or detected != (name == "c_tones"):
            return False, result
    return True, result


def main(argv):
    parser = argparse.ArgumentParser(description="Run the 7390 BME firmware in QEMU")
    parser.add_argument("seconds", type=float, nargs="?", help="boot time limit")
    parser.add_argument("--line", action="store_true", help="test line startup and emit JSON")
    parser.add_argument("--c-tones", action="store_true",
                        help="run the profile 1 A43 line test with silence then C-TONES")
    defaults = dict(profile=1, modes=1, tones=0x11, board=1, ghs_sets=0)
    for name in defaults:
        parser.add_argument("--" + name.replace("_", "-"), type=lambda v: int(v, 0))
    args = parser.parse_args(argv[1:])
    if args.c_tones:
        args.line = True
        if args.profile not in (None, 1) or args.ghs_sets not in (None, 4):
            parser.error("--c-tones requires profile 1 and --ghs-sets 4")
        args.ghs_sets = 4
    settings = defaults.copy()
    for name in defaults:
        value = getattr(args, name)
        if value is None:
            continue
        if not args.line:
            parser.error("line settings require --line")
        bits = 32 if name == "modes" else 8
        if not 0 <= value < 1 << bits:
            parser.error(f"--{name} must fit in {bits} unsigned bits")
        settings[name] = value
    seconds = args.seconds if args.seconds is not None else (120 if args.line else 30)
    if args.line:
        with Boot() as boot:
            reason = boot.run(seconds, ticks=150)
            statuses = boot.start_line(**settings) if reason[0] == "ticks" else {}
            receive_ok, receive = True, {}
            if args.c_tones and "enable" in statuses and statuses["enable"] in (None, OK):
                receive_ok, receive = check_c_tones(boot)
            log = [line for _, line in boot.log()]
            passed = (receive_ok and statuses.get("system info") == statuses.get("provision") == OK
                      and "enable" in statuses and statuses["enable"] in (None, OK)
                      and any("XDSL_PROTO_GHS_IDLE" in line for line in log)
                      and any("Try Normal GHS" in line for line in log)
                      and not any("shut down" in line for line in log))
            print(json.dumps(dict(settings=settings, boot=reason, statuses=statuses, receive=receive,
                                  ticks=boot.events["timer0"], passed=passed, log=log), indent=2))
            return 0 if passed else 1
    with Boot() as boot:
        reason = boot.run(seconds)
        print("stopped:", reason[0], *(f"{v:#x}" if isinstance(v, int) else v for v in reason[1:]))
        for uart, text in boot.console.items():
            print(f"UART {uart:#x}: {text.decode('latin1')!r}")
        print("events:", dict(boot.events))
        print(f"interrupts enabled {boot.venable:#x}, pending {boot.vpending:#x}")
        for stamp, text in boot.log():
            print(f"  log {stamp:>8} {text}")
        blocks = collections.Counter()
        for (kind, addr), n in boot.accesses.items():
            blocks[(addr & ~0xfff, kind)] += n
        for (block, kind), n in sorted(blocks.items()):
            print(f"  device {block:#x} {kind} x{n}")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
