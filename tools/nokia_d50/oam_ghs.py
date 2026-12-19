"""DMT8A4 line-zero G.hs transaction using the 10-OAM 3 50 0 ARM image."""
import hashlib

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP,
                               UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2,
                               UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R7)

from ghs_negotiation import AnnexA

LINE = 0x123070
CONFIG = 0x120870
STOP = 0x13f000
SHA256 = '99fb5cab43ff0e83050128ab497f841537e7d55b0d7a23d8f1968882c96aa43d'


class OamTransaction:
    """Expose the ARM receive/dispatch pair to the PCM modem."""
    def __init__(self, image, profile=4):
        if hashlib.sha256(image).hexdigest() != SHA256:
            raise ValueError('expected DMT8A4 10-OAM 3 50 0')
        self.cpu = cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        cpu.mem_map(0x100000, 0x40000)
        cpu.mem_write(0x100400, image[32:])
        cpu.mem_write(CONFIG + 0x88, bytes([profile, 0]))
        # Logging, interprocessor command submission and DSP register access.
        for addr in (0x10096c, 0x10915c, 0x10ed3c, 0x10eea4, 0x10ed0c):
            cpu.hook_add(UC_HOOK_CODE, self._board, begin=addr, end=addr)
        self.annex = 'A'
        self.modes = {'A': AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.ATM}
        self.selection = AnnexA(0)
        self.trace = []
        self.state = 'idle'
        self.out = []

    def attach_dsp(self, probe):
        """Connect the ARM HPI read window to the 14-POTS line-zero port."""
        from .dsp_probe import PORT
        self.dsp = probe
        self.cpu.mem_write(LINE + 8, PORT.to_bytes(4, 'little'))
        self.cpu.mem_map(0x800000, 4096)
        self.cpu.hook_add(UC_HOOK_MEM_WRITE, self._address, begin=0x800004, end=0x800007)
        self.cpu.hook_add(UC_HOOK_MEM_READ, self._read_word, begin=0x800000, end=0x800003)

    def start_counters(self):
        from .dsp_probe import PORT
        # ARM alarm output at 0x20000c and the RTOS message queue.
        self.cpu.mem_map(0x200000, 4096)
        self.alarm_messages = []
        self.cpu.hook_add(UC_HOOK_CODE, self._board, begin=0x106794, end=0x106794)
        self.cpu.mem_write(LINE+4, CONFIG.to_bytes(4, 'little'))
        self.cpu.mem_write(LINE+0x8cd, bytes([3]))
        self.cpu.mem_write(LINE+0x808, bytes([255]*3+[0]))
        self.cpu.hook_add(UC_HOOK_MEM_WRITE, self._write_word, begin=0x800000, end=0x800003)
        self.dsp.memory(0x800086c0, 2, 0)
        for offset in range(0x5c4, 0x5ec, 4):
            self.dsp.memory(PORT+offset, 4, 0)
        self.pending = False
        self.indicator_words = []

    def _write_word(self, cpu, access, address, size, value, data):
        from .dsp_probe import PORT
        if not PORT+0x5c8 <= self.pointer < PORT+0x5ec:
            raise RuntimeError(f"unexpected OAM indicator write {self.pointer:#x}")
        self.dsp.memory(self.pointer, 4, value)
        if self.increment:
            self.pointer += 4

    def _strobe(self, status):
        self.dsp.indicator_registers.update({0x4000a8: status, 0x4000b0: 0})
        self.dsp.execute(training=(0x84d4, False))

    def indicator(self, flags, octets=(255, 255, 255)):
        """Clock IB0/1/2 separately. IB0 switches banks and publishes the previous one."""
        first, second, third = octets
        self._strobe(first << 16 | 4 | flags)
        if self.pending:
            self._call(0x115e24, stop=0x115e50)
        self._strobe(second << 16 | 8)
        self._strobe(third << 16 | 16)
        self.indicator_words.append(bytes(octets))
        self.pending = True

    def read_counters(self):
        """Publish the last bank and run the ARM performance interval close."""
        import struct
        if self.pending:
            self._strobe(0xff0004)
            self._call(0x115e24, stop=0x115e50)
            self.pending = False
        self._call(0x107f6c)
        return struct.unpack('<8H', self.cpu.mem_read(LINE+0x8e0, 16))

    def _address(self, cpu, access, address, size, value, data):
        self.pointer = value & ~3
        self.increment = not (value & 2)

    def _read_word(self, cpu, access, address, size, value, data):
        word = self.dsp.memory(self.pointer)
        cpu.mem_write(0x800000, word.to_bytes(4, 'little'))
        if self.increment:
            self.pointer += 4

    def _board(self, cpu, addr, size, data):
        if addr == 0x106794:
            self.alarm_messages.append(bytes(cpu.mem_read(cpu.reg_read(UC_ARM_REG_R1), 12)))
        if addr == 0x10915c:
            line = cpu.reg_read(UC_ARM_REG_R0)
            command = cpu.reg_read(UC_ARM_REG_R1)
            length = cpu.reg_read(UC_ARM_REG_R2)
            if line != LINE or command not in (11, 12) or not 1 <= length <= 36:
                raise ValueError((hex(line), command, length))
            self.out.append((command, bytes(cpu.mem_read(line + 0x424, length))))
        cpu.reg_write(UC_ARM_REG_R0, 0)
        cpu.reg_write(UC_ARM_REG_PC, cpu.reg_read(UC_ARM_REG_LR))

    def _call(self, entry, size=0, stop=STOP):
        cpu = self.cpu
        for reg, value in ((UC_ARM_REG_R0, LINE), (UC_ARM_REG_R1, CONFIG),
                           (UC_ARM_REG_R2, size), (UC_ARM_REG_SP, STOP),
                           (UC_ARM_REG_LR, STOP)):
            cpu.reg_write(reg, value)
        cpu.emu_start(entry, stop, count=50000)
        if cpu.reg_read(UC_ARM_REG_PC) != stop:
            raise RuntimeError('OAM instruction limit')

    def start(self, now):
        self._call(0x10de14)
        self.state = 'active'
        return ()

    def receive(self, now, segment):
        if not 1 <= len(segment) <= 80:
            raise ValueError('invalid OAM receive length')
        self.out.clear()
        if hasattr(self, 'dsp'):
            # Enter event 15 with the dispatcher registers, stop at its join.
            self.cpu.reg_write(UC_ARM_REG_R4, LINE)
            self.cpu.reg_write(UC_ARM_REG_R5, CONFIG)
            self.cpu.reg_write(UC_ARM_REG_R7, len(segment))
            self._call(0x1077c0, stop=0x107e68)
            if self.cpu.mem_read(LINE + 0x3d4, len(segment)) != segment:
                raise RuntimeError('ARM HPI copy differs from DSP queue')
        else:
            self.cpu.mem_write(LINE + 0x3d4, bytes(segment))
            self._call(0x10de78, len(segment))
            self._call(0x10e54c)
        read = lambda offset: self.cpu.mem_read(LINE + offset, 1)[0]
        self.trace.append((now, segment.hex(), read(0x38d),
                           [(cmd, msg.hex()) for cmd, msg in self.out]))
        for command, message in self.out:
            if command == 12 and message[0] == 0x10:
                if read(0x846) != 0:
                    raise RuntimeError('OAM selected G.lite')
                self.selection = AnnexA(read(0x450)) | AnnexA(read(0x44d) & 0x18)
                self.state = 'wait_cleardown'
        return tuple(msg for cmd, msg in self.out)
