"""The DSL-502T's processor board: enough AR7 to boot its own firmware.

The firmware image holds a Linux 2.4 kernel and a file system. This gives them
the flash chip, serial port, interrupt controller and clocks they start with.
"""
import struct
from collections import deque

from .ethernet import Lan, Mac, Mdio
from .mips import Mips
from .sar import Sar
from .usb import Usb

RAM, FLASH, FLASH_SIZE, BLOCK = 0x14000000, 0x10000000, 0x400000, 0x10000
MEGABYTE = 1 << 20
REGISTERS = 0x08610000
RESET = 0x1600                          # A bit for each part of the chip that runs.
LOADER = b"\x42\xfa\xed\xfe"            # Then the size and load address of the kernel loader.
IRQ_UART, IRQ_ETHERNET, IRQ_ATM, IRQ_USB, IRQ_DSP = 7, 19, 15, 24, 39
USB_RUNS = 1 << 8                       # The USB controller's bit in the reset register.


class Interrupts:
    """The interrupt controller at 0x08612400: 40 channels into CPU interrupt 2."""

    def __init__(self, cpu):
        self.cpu, self.enabled, self.latched, self.level = cpu, 0, 0, 0

    def set(self, channel, on):
        """Drive a channel's line; its rising edge is latched until the kernel clears it."""
        bit = 1 << channel
        if on:
            self.latched |= bit & ~self.level
            self.level |= bit
        else:
            self.level &= ~bit
        self.update()

    def update(self):
        pending = self.latched & self.enabled
        self.cpu.state.lines = 1 << 10 if pending else 0

    def read(self, offset):
        if offset in (0x00, 0x04):
            return self.latched >> offset * 8 & 0xFFFFFFFF
        if offset in (0x20, 0x24):
            return self.enabled >> (offset - 0x20) * 8 & 0xFFFFFFFF
        if offset == 0x40:
            pending = self.latched & self.enabled
            channel = (pending & -pending).bit_length() - 1 if pending else 40
            return channel << 16 | channel
        return 0

    def write(self, offset, value):
        shift = (offset & 4) * 8
        if offset in (0x10, 0x14):
            self.latched &= ~(value << shift)
        elif offset in (0x20, 0x24):
            self.enabled |= value << shift
        elif offset in (0x30, 0x34):
            self.enabled &= ~(value << shift)
        self.update()


class Uart:
    """The 16550 serial port at 0x08610e00, one register per word."""

    def __init__(self, interrupts, sent):
        self.interrupts, self.registers, self.divisor = interrupts, [0] * 8, [0, 0]
        self.received, self.sent, self.empty = deque(), sent, False

    def update(self):
        enable = self.registers[1]
        self.interrupts.set(IRQ_UART, bool(enable & 1 and self.received or enable & 2 and self.empty))

    def feed(self, data):
        self.received.extend(data)
        self.update()

    def read(self, register):
        value = self.registers[register]
        if self.registers[3] & 0x80 and register < 2:
            return self.divisor[register]
        if register == 0:
            value = self.received.popleft() if self.received else 0
        elif register == 2:
            enable = self.registers[1]
            value = 0xC0 if self.registers[2] & 1 else 0
            if enable & 1 and self.received:
                value |= 4
            elif enable & 2 and self.empty:
                value |= 2
                self.empty = False
            else:
                value |= 1
        elif register == 5:
            value = 0x60 | bool(self.received)
        elif register == 6:
            value = 0xB0
        self.update()
        return value

    def write(self, register, value):
        value &= 0xFF
        if self.registers[3] & 0x80 and register < 2:
            self.divisor[register] = value
            return
        if register == 0:
            self.sent.append(value)
            self.empty = True
        else:
            if register == 1 and value & 2 and not self.registers[1] & 2:
                self.empty = True
            self.registers[register] = value
        self.update()


class Flash:
    """A 4 MB, 16-bit flash chip with the Intel command set."""
    # Offset 0x10 on: "QRY", Intel commands, voltages, timing, 4 MB of 64 blocks of 64 KB.
    QUERY = dict(enumerate(b"QRY\x03\0\x31\0\0\0\0\0\x27\x36\0\0\x04\0\x0a\0\x04\0\x03\0\x16\x01\0\0\0\x01\x3f\0\0\x01", 0x10))
    EXTENDED = dict(enumerate(b"PRI10" + bytes(12), 0x31))

    def __init__(self, cpu, data):
        self.cpu, self.data, self.mode, self.status = cpu, data, 0xFF, 0x80
        cpu.map(FLASH, data, False)

    def read(self, offset, size):
        if self.mode in (0x90, 0x98):
            word = offset >> 1 & 0xFFFF
            identity = {0: 0x89, 1: 0x8896}
            table = identity if word < 2 else {**self.QUERY, **self.EXTENDED}
            return table.get(word, 0)
        return self.status | self.status << 16 if size == 4 else self.status

    def write(self, offset, value):
        value &= 0xFFFF
        mode = self.mode
        if mode in (0x40, 0x10):
            old = struct.unpack_from("<H", self.data, offset & ~1)[0]
            struct.pack_into("<H", self.data, offset & ~1, old & value)
            value = 0x70
        elif mode == 0x20 and value & 0xFF == 0xD0:
            start = offset & ~(BLOCK - 1)
            self.data[start:start + BLOCK] = b"\xff" * BLOCK
            value = 0x70
        elif mode == 0x60:
            value = 0x70
        elif value & 0xFF == 0x50:
            value = 0xFF
        value &= 0xFF
        if value == 0xFF and mode != 0xFF:
            self.cpu.map(FLASH, self.data, False)
        elif value != 0xFF and mode == 0xFF:
            self.cpu.unmap(FLASH)
        self.mode = value


class Router:
    """The board with firmware `image` in its flash.

    `flash` is the content of the chip from an earlier run, with its settings.
    `extra` devices stay through a restart, as (start, end, device).
    `log` collects (writing, address, value, pc) of accesses to registers that
    no device here models."""
    HZ = 150000000
    KERNEL, IDLE = 0x94020470, 0x94028548   # Its entry point, and a place in its idle loop.
    PRINT, STACK, TABLE = 0x90000800, 0x94005000, 0x94003000

    def __init__(self, image, environment=None, flash=None):
        self.image, self.lan, self.sent, self.elapsed = image, Lan(), bytearray(), 0
        self.extra, self.log, self.restarts, self.restarting = [], {}, 0, False
        self.on_reset = lambda old, new: None   # Sees the subsystem reset register change.
        filesystem = image.index(b"hsqs")
        # A boot ROM only as far as the kernel calls it: to print, and to reset.
        data = flash or bytearray(b"\xff" * FLASH_SIZE)
        if not flash:
            data[:0x1000] = struct.pack("<I", 0x08000000 | self.PRINT >> 2 & 0x3FFFFFF).ljust(4, b"\0") + bytes(0xFFC)
            for at in range(0x500, 0x600, 4):
                struct.pack_into("<I", data, at, self.PRINT)
            # lui v0, 0xbe00; sw a1, (v0); jr ra; move v0, zero
            struct.pack_into("<4I", data, 0x800, 0x3C02BE00, 0xAC450000, 0x03E00008, 0x00001021)
            data[BLOCK:BLOCK + len(image)] = image
        self.storage = data
        base = FLASH + 0x80000000 + BLOCK
        top = FLASH + 0x80000000 + FLASH_SIZE
        self.environment = {
            "memsize": "0x01000000", "flashsize": "0x00400000", "modetty0": "38400,n,8,1,hw",
            "bootserport": "tty0", "cpufrequency": "150000000", "sysfrequency": "125000000",
            "maca": "02.00.00.00.00.01", "macb": "02.00.00.00.00.02", "ethaddr": "02.00.00.00.00.01",
            "ProductID": "AR7RD", "HWRevision": "Unknown", "SerialNumber": "none",
            "mtd0": f"{base + filesystem:#x},{top - BLOCK:#x}", "mtd1": f"{base + 0x90:#x},{base + filesystem:#x}",
            "mtd2": f"{base - BLOCK:#x},{base:#x}", "mtd3": f"{top - BLOCK:#x},{top:#x}", **(environment or {})}
        if not flash:
            # The boot loader's copy, in the settings partition: 128-byte records.
            for index, pair in enumerate(self.environment.items()):
                text = b"".join(part.encode() + b"\0" for part in pair)
                record = bytes((0x42, sum(text) & 0xFF, index + 1, len(text))) + text
                assert len(text) < 0x7D
                at = FLASH_SIZE - BLOCK + index * 128
                data[at:at + len(record)] = record
        self.power_on()

    def power_on(self):
        """Start the board from its flash: unpack the kernel and enter it."""
        self.cpu = Mips(0, self.read, self.write)
        self.ram, self.vectors = bytearray(16 * MEGABYTE), bytearray(0x1000)
        self.cpu.map(RAM, self.ram)
        self.cpu.map(0, self.vectors)
        self.interrupts = Interrupts(self.cpu)
        self.uart = Uart(self.interrupts, self.sent)
        # Clocks from the 25 MHz crystal, and input pins high: nobody holds the reset button.
        self.registers = {0x1A00: 0x00454000, 0xA30: 0x47FE, 0x900: 0xFFFFFFFF, RESET: 0}
        self.lan.reset()
        self.mac = self.lan.mac = Mac(self.ram, lambda on: self.interrupts.set(IRQ_ETHERNET, on), self.lan.frame)
        self.sar = Sar(self.ram, lambda on: self.interrupts.set(IRQ_ATM, on),
                       lambda: self.cycles / self.HZ)
        self.usb = Usb(self.ram, lambda on: self.interrupts.set(IRQ_USB, on))
        self.devices = [(REGISTERS, REGISTERS + 0x800, self.mac), (REGISTERS + 0x1E00, REGISTERS + 0x1F00, Mdio()),
                        (Sar.BASE, Sar.BASE + Sar.SIZE, self.sar),
                        (Usb.BASE, Usb.BASE + Usb.SIZE, self.usb),
                        (Usb.RINGS, Usb.RINGS + Usb.RINGS_SIZE, self.usb.rings)] + self.extra
        self.flash = Flash(self.cpu, self.storage)
        self.unpack()
        self.start(self.KERNEL)

    def unpack(self):
        """Run the image's own loader, which unpacks the kernel into RAM."""
        at = BLOCK + self.image.index(LOADER)
        _, size, load = struct.unpack_from("<3I", self.storage, at)
        self.ram[load & 0xFFFFFF:(load & 0xFFFFFF) + size] = self.storage[at + 12:at + 12 + size]
        state = self.cpu.state
        state.pc, state.npc, state.r[29], state.stop_pc = load, load + 4, 0x94F00000, self.KERNEL
        self.cpu.run(3 * self.HZ)
        if state.pc != self.KERNEL:
            raise ValueError("the firmware image did not unpack its kernel")
        state.stop_pc = 0xFFFFFFFF

    @property
    def cycles(self):
        """CPU cycles since the first start."""
        return self.elapsed + self.cpu.state.cycles

    def run(self, cycles):
        """Run for `cycles`, and on through a restart that the firmware asks for."""
        self.lan.poll(self.cycles / self.HZ)
        self.sar.poll()
        self.cpu.run(cycles)
        if self.restarting:
            self.elapsed, self.restarting, self.restarts = self.cycles, False, self.restarts + 1
            self.on_reset(self.registers[RESET], 0)
            self.power_on()

    def text(self, address, limit=4096):
        at = address & 0xFFFFFF
        return bytes(self.ram[at:at + limit]).split(b"\0")[0]

    def start(self, entry):
        """Enter the kernel as the boot loader does, with the environment as a table of pointers."""
        at, table = 0x400, self.TABLE & 0xFFFFFF     # The kernel reuses all but the first page.
        for pair in self.environment.items():
            for text in pair:
                self.ram[at:at + len(text) + 1] = text.encode() + b"\0"
                struct.pack_into("<I", self.ram, table, 0x94000000 + at)
                at, table = at + len(text) + 1, table + 4
        assert at <= 0x1000
        struct.pack_into("<2I", self.ram, table, 0, 0)
        state = self.cpu.state
        state.pc, state.npc, state.idle_pc = entry, entry + 4, self.IDLE
        state.r[4], state.r[5], state.r[6], state.r[29] = 0, self.STACK, self.TABLE, self.STACK - 0x100

    def read(self, address, size):
        offset = address - REGISTERS
        if FLASH <= address < FLASH + FLASH_SIZE:
            return self.flash.read(address - FLASH, size)
        if 0xE00 <= offset < 0xE20:
            return self.uart.read(offset >> 2 & 7)
        if 0x2400 <= offset < 0x2480:
            return self.interrupts.read(offset - 0x2400)
        for start, end, device in self.devices:
            if start <= address < end:
                return device.read(address - start, size)
        if offset in self.registers:
            return self.registers[offset]
        self.note(False, address, 0)
        return 0

    def write(self, address, size, value):
        offset = address - REGISTERS
        if FLASH <= address < FLASH + FLASH_SIZE:
            self.flash.write(address - FLASH, value)
        elif 0xE00 <= offset < 0xE20:
            self.uart.write(offset >> 2 & 7, value)
        elif 0x2400 <= offset < 0x2480:
            self.interrupts.write(offset - 0x2400, value)
        elif address == 0x1E000000:
            self.uart.sent += self.text(value)
        else:
            for start, end, device in self.devices:
                if start <= address < end:
                    return device.write(address - start, size, value)
            if offset == 0x1604 and value & 1:
                self.restarting, self.cpu.state.stop_pc = True, self.cpu.state.pc
            elif 0xA00 <= offset < 0xB00:
                self.registers[offset] = value
            elif offset == RESET:
                old, self.registers[RESET] = self.registers[RESET], value
                if old & ~value & USB_RUNS:
                    self.usb.power_on()
                self.on_reset(old, value)
            else:
                self.note(True, address, value)

    def note(self, writing, address, value):
        if len(self.log) < 4096:
            self.log.setdefault((writing, address), []).append((value, self.cpu.state.pc))
            del self.log[writing, address][8:]
