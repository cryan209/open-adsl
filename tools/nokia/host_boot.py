"""MPC8xx exception entry and early R04 application peripherals."""
from dataclasses import dataclass, field
from hashlib import sha256
from struct import pack, unpack

from .ethernet import Ethernet
from .sar import SOURCE as SAR_SOURCE
from .host_upload import APP_HASH, SELECT, STATUS, WINDOW, RomDownload, Upload, transfer
from .modem import HOST_IRQ, MAILBOX, Modem

BOOT_HASH = "3efe520c5bf8e6775fc3b3d0658d190a15cf74e933a455f72f0ed2eee3d16d6e"
BOOT_BASE = 0x01000000
CPCR = 0x022009c0
FLASH = 0x01020000


class SerialDMA:
    """Polled SMC1 TX, monitor RX and interrupt-driven R04 RX."""

    DPRAM = 0x02202000
    PARAM = 0x02203e80
    MODE = 0x02200a82

    def __init__(self, vm, monitor_input):
        from unicorn import UC_HOOK_MEM_READ
        self.input = bytearray(monitor_input)
        self.output = bytearray()
        self.runtime_input = bytearray()
        self.rx_irqs = 0
        self.rx = self.tx = None
        self.boot = False
        for first, last in ((0x208, 0x228), (0xdf0, 0xdf8)):
            vm.hook_add(UC_HOOK_MEM_READ, self.poll, begin=self.DPRAM + first, end=self.DPRAM + last)

    def command(self, vm, command):
        if command == 0x8001:
            self.rx = self.tx = None
        elif command == 0x91:
            rx, tx = unpack(">HH", vm.mem_read(self.PARAM, 4))
            if (rx, tx) not in ((0x210, 0x208), (0xdf8, 0xdf0)):
                raise RuntimeError(f"unknown SMC1 rings {rx:#x}, {tx:#x}")
            self.boot = rx == 0x210
            self.rx = self.rx_base = self.DPRAM + rx
            self.tx = self.tx_base = self.DPRAM + tx

    def service_rx(self, exceptions, resume):
        """Offer one byte to the R04 SMC1 receiver at a scheduler boundary."""
        from unicorn.ppc_const import UC_PPC_REG_PC
        vm = exceptions.vm
        if not self.runtime_input or self.boot or self.rx is None:
            return
        if not (vm.mem_read(self.MODE + 1, 1)[0] & 1 and vm.mem_read(0x2200a8a, 1)[0] & 1
                and vm.mem_read(0x220094b, 1)[0] & 0x10):
            return
        flags, _, buffer = unpack(">HHI", vm.mem_read(self.rx, 8))
        if flags & 0x9000 != 0x9000:
            return
        vm.mem_write(buffer, bytes(self.runtime_input[:1]))
        vm.mem_write(self.rx, pack(">HH", flags & 0x7fff, 1))
        vm.mem_write(0x2200a86, b"\x01")
        exceptions.external(4, resume)
        vm.emu_start(exceptions.STUB, resume, count=2000)
        if vm.reg_read(UC_PPC_REG_PC) != resume or not vm.mem_read(self.rx, 1)[0] & 0x80:
            raise RuntimeError("SMC1 interrupt failed to return and rearm RX")
        # Consume the handler's write-one-to-clear acknowledgments.
        vm.mem_write(0x2200a86, b"\0")
        vm.mem_write(0x220094c, bytes(4))
        del self.runtime_input[0]
        self.rx_irqs += 1

    def poll(self, vm, access, address, width, value, data):
        if width != 2 or address not in (self.rx, self.tx):
            return
        flags, length, buffer = unpack(">HHI", vm.mem_read(address, 8))
        if not flags & 0x8000:
            return
        enabled = vm.mem_read(self.MODE + 1, 1)[0]
        if address == self.tx:
            if not enabled & 2:
                return
            self.output.extend(vm.mem_read(buffer, length))
            self.tx = self.tx_base if flags & 0x2000 else address + 8
        else:
            if not self.boot or not self.input or not enabled & 1:
                return
            vm.mem_write(buffer, bytes([self.input.pop(0)]))
            length = 1
            self.rx = self.rx_base if flags & 0x2000 else address + 8
        vm.mem_write(address, pack(">HH", flags & 0x7fff, length))


class Exceptions:
    """Set SRR0/1 with two PPC instructions outside the installed RAM."""

    STUB = 0x800000

    def __init__(self, vm):
        from unicorn import UC_HOOK_CODE, UC_HOOK_INTR, UC_HOOK_MEM_READ
        self.vm = vm
        self.source = None
        vm.hook_add(UC_HOOK_MEM_READ, self.vector, begin=0x2200930, end=0x2200930)
        self.calls = 0
        self.pending = None
        vm.mem_map(self.STUB, 4096)
        # mtsrr0 r12, mtsrr1 r11, nop. The hook restores both scratch
        # registers before entering the guest vector. rfi runs natively.
        vm.mem_write(self.STUB, bytes.fromhex("7d9a03a6 7d7b03a6 60000000"))
        vm.hook_add(UC_HOOK_CODE, self._enter, begin=self.STUB + 8, end=self.STUB + 8)
        vm.hook_add(UC_HOOK_INTR, self._interrupt)

    def vector(self, vm, access, address, width, value, data):
        if self.source is not None:
            vm.mem_write(address, pack(">H", self.source << 11))

    def external(self, source, resume):
        # R04 acknowledges CIVR before reading the CPM source ID.
        self.source = source
        self.vm.mem_write(0x220001c, b"\x24")
        self.vm.mem_write(0x220094c, pack(">I", 1 << source))
        self.post(0x500, resume)

    def _interrupt(self, vm, number, _):
        from unicorn.ppc_const import UC_PPC_REG_PC
        pc = vm.reg_read(UC_PPC_REG_PC)
        if number != 8 or vm.mem_read(pc - 4, 4) != bytes.fromhex("44000002"):
            raise RuntimeError(f"unhandled PPC exception {number} at {pc:#x}")
        self.calls += 1
        self.post(0xc00, pc)

    def post(self, vector, resume):
        from unicorn.ppc_const import UC_PPC_REG_11, UC_PPC_REG_12, UC_PPC_REG_MSR, UC_PPC_REG_PC
        vm = self.vm
        if self.pending:
            raise RuntimeError("nested exception during PPC vector entry")
        self.pending = vector, vm.reg_read(UC_PPC_REG_11), vm.reg_read(UC_PPC_REG_12)
        msr = vm.reg_read(UC_PPC_REG_MSR)
        vm.reg_write(UC_PPC_REG_12, resume)
        vm.reg_write(UC_PPC_REG_11, msr)
        vm.reg_write(UC_PPC_REG_MSR, msr & 0x1000)
        vm.reg_write(UC_PPC_REG_PC, self.STUB)

    def _enter(self, vm, pc, size, data):
        from unicorn.ppc_const import UC_PPC_REG_11, UC_PPC_REG_12, UC_PPC_REG_PC
        vector, r11, r12 = self.pending
        self.pending = None
        vm.reg_write(UC_PPC_REG_11, r11)
        vm.reg_write(UC_PPC_REG_12, r12)
        vm.reg_write(UC_PPC_REG_PC, vector)


class HostLink:
    """Interleave the running PPC with the ARM at modeled timer boundaries."""

    PCDIR, PCPAR, PCDAT = 0x02200970, 0x02200972, 0x02200976
    MODEM_RESET = 0x80

    def __init__(self, exceptions, modem, console, upload):
        self.console = console
        self.ethernet = Ethernet(exceptions.vm)
        self.sar = None  # Attach before running a line with live ATM traffic.
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        self.exceptions = exceptions
        self.commands = []
        self.replies = []
        self.pending = None
        self.modem, self.upload = modem, upload
        self.reset_held = False
        self.resets = self.reloads = 0
        self.download = None
        self.base = STATUS - 2
        exceptions.vm.hook_add(UC_HOOK_MEM_WRITE, self._command, begin=self.base, end=self.base)
        exceptions.vm.hook_add(UC_HOOK_MEM_WRITE, self._port_c, begin=self.PCDIR, end=self.PCDAT)
        self._attach_arm_mailbox()
        exceptions.vm.hook_add(UC_HOOK_MEM_READ, self._consume, begin=self.base + 1, end=self.base + 1)

    @property
    def arm_running(self):
        return not self.reset_held and self.download is None

    def _attach_arm_mailbox(self):
        from unicorn import UC_HOOK_MEM_WRITE

        # ARM 0x5764 writes +1. PPC 0x12b7a4 tests +3 before reading +1.
        self.modem.cpu.hook_add(UC_HOOK_MEM_WRITE, self._reply, begin=MAILBOX + 1, end=MAILBOX + 1)

    def _port_c(self, cpu, access, address, width, value, data):
        # 0x12a9cc and 0x12aa4c drive the active-low modem reset on Port C.
        if width != 2 or address not in (self.PCDIR, self.PCPAR, self.PCDAT):
            return

        def pin(reg):
            return (value if address == reg else
                    int.from_bytes(cpu.mem_read(reg, 2), "big")) & self.MODEM_RESET

        if not pin(self.PCDIR) or pin(self.PCPAR):
            return
        held = not pin(self.PCDAT)
        if held == self.reset_held:
            return
        self.reset_held = held
        if held:
            self.resets += 1
            self.pending = self.download = None
            if self.sar is not None:
                self.sar.line_reset()
        else:
            self.download = RomDownload((self.upload.boot, self.upload.modem),
                                        slot=self.upload.slot, selector=self.modem.selector)

    def _reply(self, cpu, access, address, width, value, data):
        cpu.mem_write(MAILBOX + 3, b"\x01")

    def _consume(self, cpu, access, address, width, value, data):
        if cpu.mem_read(self.base + 3, 1)[0]:
            self.replies.append(cpu.mem_read(address, 1)[0])
            cpu.mem_write(self.base + 3, b"\x00")

    def _command(self, cpu, access, address, width, value, data):
        if width != 1 or self.pending is not None:
            raise RuntimeError("overlapping host mailbox commands")
        if self.reset_held:
            return
        if self.download is not None and not self.download.complete:
            window = bytes([value]) + bytes(cpu.mem_read(self.base + 1, 511))
            cpu.mem_write(self.base + 1, self.download.command(window)[1:])
            self.commands.append((self.modem.ticks, value))
            return
        self.pending = value

    def step(self, modem):
        from unicorn.ppc_const import UC_PPC_REG_MSR, UC_PPC_REG_PC
        vm = self.exceptions.vm
        vm.mem_write(self.base, bytes(modem.cpu.mem_read(MAILBOX, 512)))
        pc = vm.reg_read(UC_PPC_REG_PC)
        if vm.reg_read(UC_PPC_REG_MSR) & 0x8000:
            self.console.service_rx(self.exceptions, pc)
            if self.ethernet.service(vm):
                self.exceptions.external(29, pc)
            elif self.sar is not None and self.sar.service():
                self.exceptions.external(SAR_SOURCE, pc)
            else:
                self.exceptions.post(0x900, pc)
            pc = self.exceptions.STUB
        vm.emu_start(pc, 0x16244, count=50_000)
        # When rfi resumes at the idle branch, execute it and allow the
        # scheduler to run before considering the next timer expiration.
        if vm.reg_read(UC_PPC_REG_PC) == 0x16244:
            vm.emu_start(0x16244, 0x161e0, count=1)
            vm.emu_start(vm.reg_read(UC_PPC_REG_PC), 0x16244, count=50_000)
        window = bytes(vm.mem_read(self.base, 512))
        if self.download is not None and self.download.complete:
            modem.boot(self.download.images[-1], window)
            self._attach_arm_mailbox()
            self.download = None
            self.reloads += 1
            if self.pending is not None:
                modem.cpu.mem_write(MAILBOX, window)
        else:
            modem.cpu.mem_write(MAILBOX, window)
        if self.pending is not None:
            self.commands.append((modem.ticks, self.pending))
            self.pending = None
            modem._interrupt(HOST_IRQ)


@dataclass(frozen=True)
class HostStartup:
    pc: int
    syscalls: int
    commands: tuple[int, ...]
    flash_ids: tuple[int, ...]
    boot_version: int
    board_config: int | None
    ticks: int
    console: SerialDMA = field(repr=False)
    upload: Upload | None = field(repr=False)
    modem: Modem | None = field(repr=False)


def image_flash(raw, startup_cfg=None):
    """Build a volatile R01 volume using the record layout written by R04."""
    array = bytearray(b"\xff" * 0x200000)
    files = [(b"image.exe", raw)]
    if startup_cfg is not None:
        files.append((b"startup.cfg", startup_cfg))
    offset = 0
    for ident, (name, content) in enumerate(files, 1):
        blocks = (len(content) + 505) // 506
        if not blocks or offset + (blocks + 1) * 512 > 0x1e0000:
            raise ValueError(f"{name.decode()} is empty or exceeds the R01 filesystem")
        for index in range(blocks):
            chunk = content[index * 506:(index + 1) * 506]
            array[offset:offset + 6 + len(chunk)] = pack(">BBHH", 0x40, 0xff, ident, index) + chunk
            offset += 512
        array[offset:offset + 22] = pack(">B15sIH", 0x81, name, len(content), ident)
        offset += 512
    return array


def reset(vm, boot, exceptions, raw, app, board_config, step, monitor_input, startup_cfg, mac):
    """Run the archived R01 vector, RAM relocation and image.exe loader."""
    from unicorn import UC_HOOK_CODE
    from unicorn.ppc_const import UC_PPC_REG_1, UC_PPC_REG_3

    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_WRITE
    from unicorn.ppc_const import UC_PPC_REG_PC

    if sha256(boot).hexdigest() != BOOT_HASH:
        raise ValueError("expected the archived Bxxxx110.R01 boot image")
    if sha256(app.payload).hexdigest() != APP_HASH:
        raise ValueError("expected the inspected R04 application")
    if board_config is not None:
        # The archived update leaves both selectors erased. R04 0x15e2f8
        # falls back to this word when the byte at +0x34 is erased.
        boot = boot[:0x30] + board_config.to_bytes(4, "big") + boot[0x34:]
    if mac is not None:
        boot = boot[:0x72] + mac + boot[0x78:]
    vm.mem_map(BOOT_BASE, 0x20000)
    vm.mem_write(BOOT_BASE, boot)
    vm.mem_write(BOOT_BASE + len(boot), b"\xff" * (0x20000 - len(boot)))
    vm.mem_map(FLASH, 0x200000)
    array = image_flash(raw, startup_cfg)
    vm.mem_write(FLASH, bytes(array))
    console = SerialDMA(vm, monitor_input)
    commands, ids = [], []
    mode = 0xff

    def boot_window(cpu, access, address, width, value, data):
        # Ignore the alternate flash type probes at 0x15d660 and 0x15d7cc.
        # Read the immutable boot array even after a command write.
        offset = address - BOOT_BASE
        if access == UC_MEM_WRITE:
            if width != 1 or (offset, value) not in (
                    (0, 0xf0), (0xaa, 0x98), (0xaaa, 0xaa), (0x555, 0x55), (0xaaa, 0x90)):
                raise RuntimeError(f"unexpected boot flash command {offset:#x} = {value:#x}")
        else:
            cpu.mem_write(address, boot[offset:offset + width].ljust(width, b"\xff"))

    def complete(cpu, access, address, width, value, data):
        # Complete CPCR synchronously. The optional SAR handles writes separately.
        command = int.from_bytes(cpu.mem_read(address, width), "big")
        if command & 1:
            if width != 2 or command not in (0x8001, 0x851, 0x41, 0x641, 0x341, 0x91, 0x691,
                                           0xfc1, 0x1fc1, 0x2fc1, 0x3fc1, 0x4fc1, 0x5fc1):
                raise RuntimeError(f"unknown CPM command {command:#x}")
            console.command(cpu, command)
            commands.append(command)
            cpu.mem_write(address, (command & ~1).to_bytes(2, "big"))

    def flash(cpu, access, address, width, value, data):
        nonlocal mode
        offset = address - FLASH
        if access == UC_MEM_WRITE:
            if width != 1:
                raise RuntimeError("expected byte flash command")
            if mode == 0x40:
                array[offset] &= value
                mode = 0x70
            elif mode == 0x20 and value == 0xd0:
                sector = offset & ~0xffff
                array[sector:sector + 0x10000] = b"\xff" * 0x10000
                mode = 0x70
            elif value in (0xff, 0x90, 0x40, 0x70, 0x50, 0x20):
                mode = value
            else:
                raise RuntimeError(f"unsupported flash command {value:#x}")
        elif mode == 0x90 and width == 1 and offset < 2:
            code = (0x89, 0xaa)[offset]
            ids.append(code)
            cpu.mem_write(address, bytes([code]))
        elif mode == 0xff:
            cpu.mem_write(address, bytes(array[offset:offset + width]))
        elif mode in (0x40, 0x70, 0x50) and width == 1:
            cpu.mem_write(address, b"\x80")
        else:
            raise RuntimeError(f"unexpected flash read in mode {mode:#x} at {address:#x}")

    vm.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, boot_window, begin=BOOT_BASE, end=FLASH - 1)
    vm.hook_add(UC_HOOK_MEM_READ, complete, begin=CPCR, end=CPCR)
    vm.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, flash, begin=FLASH, end=FLASH + 0x1fffff)
    timebase = 0

    def read_timebase(cpu, pc, size, data):
        nonlocal timebase
        # Accelerate the monitor key timeout.
        timebase = (timebase + 50_000) & 0xffffffff
        cpu.reg_write(UC_PPC_REG_3, timebase)
        cpu.reg_write(UC_PPC_REG_PC, pc + 4)

    hooks = [vm.hook_add(UC_HOOK_CODE, read_timebase, begin=0xf61c, end=0xf61c)]
    for start, end in ((BOOT_BASE + 0x2000, BOOT_BASE + 0x2264),
                       (BOOT_BASE + 0xf6c8, BOOT_BASE + 0xf6c8),
                       (0x900, 0x974), (0x2500, 0x2554), (0x7110, 0x7198), (0xf630, 0xf6c8)):
        hooks.append(vm.hook_add(UC_HOOK_CODE, step, begin=start, end=end))
    vm.emu_start(BOOT_BASE + 0x100, 0x26d0, count=500_000)
    if vm.reg_read(UC_PPC_REG_PC) != 0x26d0 or vm.mem_read(0, 0x20000) != vm.mem_read(BOOT_BASE, 0x20000):
        raise RuntimeError("R01 boot sector relocation failed")
    vm.emu_start(0x26d0, 0x718c, count=50_000_000)
    if vm.reg_read(UC_PPC_REG_PC) != 0x718c or vm.mem_read(0x14a58, 4) != b"\0\0\0\1":
        raise RuntimeError(f"R01 image loader stopped at {vm.reg_read(UC_PPC_REG_PC):#x}")
    exceptions.post(0x900, 0x718c)
    vm.emu_start(exceptions.STUB, app.entry, count=2000)
    if (vm.reg_read(UC_PPC_REG_PC) != app.entry or vm.reg_read(UC_PPC_REG_1) != 0x7ffff0
            or vm.reg_read(UC_PPC_REG_3) != app.load_base or vm.mem_read(app.load_base, len(raw)) != raw):
        raise RuntimeError("R01 failed to hand off the exact ZIMG to its wrapper")
    for hook in hooks:
        vm.hook_del(hook)
    return commands, ids, console


def startup(vm, entry, boot, exceptions, payload, board_config, board_selector, peripherals):
    """Continue on the same CPU and flash after wrapper installation."""
    from unicorn.ppc_const import UC_PPC_REG_PC

    commands, ids, console = peripherals
    vm.emu_start(entry, 0x16244, count=70_000_000)
    pc = vm.reg_read(UC_PPC_REG_PC)
    if pc != 0x16244:
        raise RuntimeError(f"PPC application did not reach the idle loop: {pc:#x}")
    ticks = 0
    upload = None
    modem = None

    def schedule(stop):
        from unicorn.ppc_const import UC_PPC_REG_MSR
        nonlocal pc, ticks
        # Instruction quanta are a scheduling model, not measured DEC periods.
        for _ in range(2000):
            if vm.reg_read(UC_PPC_REG_MSR) & 0x8000:
                exceptions.post(0x900, pc)
                pc = exceptions.STUB
                ticks += 1
            vm.emu_start(pc, stop, count=50_000)
            pc = vm.reg_read(UC_PPC_REG_PC)
            if pc == stop:
                return
        raise RuntimeError(f"PPC did not reach {stop:#x}, stopped at {pc:#x}")

    if board_config is not None:
        vm.mem_map(STATUS - 2, 4096)
        schedule(SELECT[1])
        if vm.mem_read(WINDOW, 2) != b"\x5a\xc3":
            raise RuntimeError("missing PPC mailbox self-test pattern")
        variant = vm.mem_read(0x403a84, 1)[0]
        strap = (board_selector & 1) << 8
        upload = transfer(vm, payload, strap, variant)
        pc = vm.reg_read(UC_PPC_REG_PC)
        if upload.slot == 1:
            modem = Modem(upload.modem, mailbox=upload.mailbox)
            # Exchange snapshots at reset and immediately after the native
            # command store. The two CPUs are scheduled serially.
            vm.mem_write(STATUS - 2, bytes(modem.cpu.mem_read(MAILBOX, 512)))
            schedule(0x12b350)
            window = bytes(vm.mem_read(STATUS - 2, 512))
            if window[0] != 3:
                raise RuntimeError(f"expected PPC activation, saw {window[0]:#x}")
            modem.cpu.mem_write(MAILBOX, window)
            modem.host_link = HostLink(exceptions, modem, console, upload)
    return HostStartup(pc, exceptions.calls, tuple(commands), tuple(ids),
                       int.from_bytes(boot[4:8], "big"), board_config, ticks, console, upload, modem)
