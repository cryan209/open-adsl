"""Execute the Nokia C-PILOT1 follow-up logger and FEQ update in a checkpoint."""
from __future__ import annotations

from struct import pack, unpack

from gdmt_training import C_BINS, N, PILOT_BIN, coefficient
from .training import ADC_SCALE, NativePilot

MONITOR_DONE = 0x31210
FEQ_CTOR = 0xF654
FEQ_RESET = 0xF760
FEQ_SCALE_PILOT = 0xFB34
FEQ_BUS = 0x11000000
FEQ_DATA = 0x00
FEQ_COMMAND = 0x06
FEQ_ROW = 0x100 + PILOT_BIN
HOOK_BASE = 0x5E004
CLOCK_SETUP = 0x1703C
RECEIVER_SETUP = 0xE0D4
TIMER_START = 0x1975C


class NativePilotMonitor(NativePilot):
    """Supply the next PCM measurement block, and capture native FEQ and timer requests.

    The code uses a checkpoint for the Annex A band plan and FEQ reset. It
    does not model the next receiver/timing stages or fire a synthetic timer.
    """

    execute_timers = False

    def __init__(self, native):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

        super().__init__(native)
        self.post_pilot = []
        self.feq_gain = None
        self.feq_transfers = []
        self.feq_rows = {}
        self.next_services = []
        self.timer_request = None
        self._command = None
        vm, read, write, call = native.cpu, native._r32, native._w32, native._call
        itf = read(self.training + 4)
        channel = read(itf + 0x68)
        vtable = read(channel)
        config = native._alloc(0x304)
        vm.mem_map(FEQ_BUS, 0x4000)
        # Runtime table checked by FEQ_RESET. This checkpoint leaves the
        # generic REVERB sign table at reset; the native pilot override is
        # unconditional and is the only coefficient this probe uses.
        if not any(first <= 0x7D000 and last >= 0x7DFFF for first, last, _ in vm.mem_regions()):
            vm.mem_map(0x7D000, 0x1000)
        for address, value in (
            (itf + 0x70, channel), (itf + 8, config), (itf + 0x114, FEQ_BUS),
            (config + 0xD0, 1), (config + 0xD4, 1),  # active pilot adaptation capability
            (vtable + 8, HOOK_BASE | 1), (vtable + 0xC, (HOOK_BASE + 2) | 1),
            (vtable + 0x30, (HOOK_BASE + 4) | 1),
        ):
            write(address, value)
        for address in (HOOK_BASE, HOOK_BASE + 2, HOOK_BASE + 4, FEQ_SCALE_PILOT,
                        CLOCK_SETUP, RECEIVER_SETUP, TIMER_START):
            vm.hook_add(UC_HOOK_CODE, self._follow_up, begin=address, end=address)
        vm.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self._feq,
                    begin=FEQ_BUS, end=FEQ_BUS + 0x3FFF)
        self.feq = call(FEQ_CTOR, 0, itf)
        write(itf + 0xD8, self.feq)
        call(FEQ_RESET, self.feq)
        # The checkpoint begins with the inactive pilot bank mirrored from
        # the reset bank. The actual bank-swap timing is not emulated.
        self.feq_rows.setdefault(FEQ_ROW, self.feq_rows[PILOT_BIN])
        self.initial_words = self.feq_rows[FEQ_ROW]
        self.feq_transfers.clear()
        self.window_size = None

    def _follow_up(self, cpu, address, _size, _user):
        n, arm = self.native, self.native.arm
        if HOOK_BASE <= address <= HOOK_BASE + 4:
            values = {HOOK_BASE: C_BINS[0], HOOK_BASE + 2: C_BINS[-1], HOOK_BASE + 4: PILOT_BIN}
            n._return(values[address])
        elif address == FEQ_SCALE_PILOT:
            # Observation only; execute the original routine after capturing r1.
            self.feq_gain, = unpack("<f", pack("<I", cpu.reg_read(arm.UC_ARM_REG_R1)))
        elif address == TIMER_START:
            callback = cpu.reg_read(arm.UC_ARM_REG_R2)
            if callback in (0x2B651, 0x302F1):
                return
            ticks = cpu.reg_read(arm.UC_ARM_REG_R3)
            self.timer_request = callback, ticks
            if not self.execute_timers:
                n._return()
        else:
            self.next_services.append(address)
            n._return()

    @property
    def feq_words(self):
        return self.feq_rows[FEQ_ROW]

    def _feq(self, cpu, kind, address, size, value, _user):
        from unicorn import UC_MEM_READ

        offset = address - FEQ_BUS
        if size != 2:
            raise RuntimeError(f"unexpected FEQ bus width {size}")
        if kind != UC_MEM_READ:
            if offset == FEQ_COMMAND and value & 0x8000:
                self._command = value
            return
        # Apply a transaction only when the original guest actually polls the
        # busy bit. The model persists the exact indirect FEQ words.
        pc = cpu.reg_read(self.native.arm.UC_ARM_REG_PC)
        if offset != FEQ_COMMAND or pc != 0x17174 or self._command is None:
            return
        command, self._command = self._command, None
        row = command & 0x3FFF
        if row > 0x1FF:
            raise RuntimeError(f"unexpected FEQ row command {command:#06x}")
        if command & 0x4000:
            if row not in self.feq_rows:
                raise RuntimeError(f"FEQ read before firmware initialized row {row:#x}")
            words = self.feq_rows[row]
            cpu.mem_write(FEQ_BUS + FEQ_DATA, words)
            action = "read"
        else:
            words = bytes(cpu.mem_read(FEQ_BUS + FEQ_DATA, 6))
            self.feq_rows[row] = words
            action = "write"
        cpu.mem_write(address, pack("<H", command & 0x7FFF))
        self.feq_transfers.append((action, command, words))

    def push(self, samples):
        if self.detected_at is None:
            if super().push(samples):
                self.window_size = 1 << ((self.monitor_writes[-1] >> 7) & 0xF)
            return False  # wait for native processing of the second window
        if self.timer_request is not None:
            raise RuntimeError("pilot monitor completion was already delivered")
        if len(samples) != N:
            raise ValueError(f"expected one {N}-sample DMT block")
        self.samples_seen += N
        if self.boot_receiver:
            self.boot_receiver.pilot(samples)
        self.post_pilot.append(coefficient(samples, self.refs) * ADC_SCALE)
        count = len(self.post_pilot)
        if count < self.window_size:
            return False
        self._load_logger(sum(self.post_pilot), sum(abs(z)**2 for z in self.post_pilot) / count)
        self.native._call(MONITOR_DONE, self.training, 0)
        if self.feq_gain is None or self.timer_request is None:
            raise RuntimeError("native monitor completion did not set FEQ and schedule the next event")
        return True
