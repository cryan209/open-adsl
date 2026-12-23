"""Execute the SpeedTouch 330 Rev 4 performance monitor on supplied samples."""
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack
import unittest

LOCAL = os.environ.get("DSL_CPE_FIXTURES")


class Rev4PmTests(unittest.TestCase):
    @unittest.skipUnless(LOCAL and find_spec("unicorn"), "requires Rev 4 firmware and Unicorn")
    def test_rev4_hardware_seconds(self):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
        from unicorn import arm_const as arm
        from tools.speedtouch.trace import decode

        chunks, _ = decode((Path(LOCAL) / "speedtouch/ZZZLP2.eni").read_bytes())
        base = 0x10000000
        cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        cpu.mem_map(base, 0x100000)
        for address, data in chunks:
            cpu.mem_write(address, data)
        cpu.mem_map(0x1000, 0x20000)
        pm, itf, debug, bank, dsp = 0x1000, 0x2000, 0x3000, 0x4000, 0x10000
        for addr, value in ((pm + 4, itf), (pm + 0x84, bank), (itf + 4, debug),
                            (itf + 0x60, dsp), (itf + 0xb0, 0x9000),
                            (itf + 0x138, bank), (debug + 4, itf)):
            cpu.mem_write(addr, pack("<I", value))
        cpu.mem_write(dsp + 0x6438, pack("<H", 0x1a03))
        # Diagnostic format strings distinguish elapsed hardware seconds
        # from the two per-path resynchronization counters.
        formats = {0x5438c: b"Performance Report (measured time = %u hardware s.)",
                   0x54554: b"   Super Frames with CRC errors",
                   0x54af8: b"Bit Error Rate Report (measured time = %u hardware s.)",
                   0x54b94: b"  Resynch seconds"}
        for offset, label in formats.items():
            self.assertEqual(cpu.mem_read(base + offset, len(label)), label)
        reports = []

        def service(cpu, pc, size, data):
            if pc == base + 0x77264:
                fmt = cpu.reg_read(arm.UC_ARM_REG_R1)
                if fmt - base in formats:
                    reports.append((index, fmt - base, cpu.reg_read(arm.UC_ARM_REG_R2)))
            cpu.reg_write(arm.UC_ARM_REG_PC, cpu.reg_read(arm.UC_ARM_REG_LR))

        # Bypass indicator notifications, report storage and formatted output.
        for pc in (0x3a234, 0x3a310, 0x52c3c, 0x77264):
            cpu.hook_add(UC_HOOK_CODE, service, begin=base + pc, end=base + pc)

        def call(pc, obj):
            cpu.reg_write(arm.UC_ARM_REG_SP, 0x20000)
            cpu.reg_write(arm.UC_ARM_REG_LR, base + 0x717af)
            cpu.reg_write(arm.UC_ARM_REG_R0, obj)
            cpu.reg_write(arm.UC_ARM_REG_R1, 0)
            cpu.emu_start(base + pc + 1, base + 0x717ae, count=20000)
            self.assertEqual(cpu.reg_read(arm.UC_ARM_REG_PC), base + 0x717ae)

        call(0x529a0, debug)
        self.assertEqual(cpu.mem_read(debug + 0x26c, 4), pack("<I", 60))
        self.assertEqual(cpu.mem_read(debug + 0x278, 4), pack("<I", 60))
        cpu.mem_write(debug + 0x270, bytes([1, 1]))
        cpu.mem_write(pm + 0x80, bytes([1]))
        # Supply the initial inhibited callback, then two default windows.
        # Repeat with a shorter threshold to distinguish N-1 from a fixed 59.
        index = 0
        call(0x717c0, pm)
        self.assertEqual(cpu.mem_read(pm + 0x80, 1), b"\0")
        for length, flags, resync, fixed in ((60, 0, 0, False), (60, 0x8000, 59, True),
                                             (17, 0x8000, 16, False), (17, 0x8000, 16, True)):
            with self.subTest(length=length, flags=flags, fixed=fixed):
                if length != 60:
                    for offset in (0x26c, 0x278):
                        cpu.mem_write(debug + offset, pack("<I", length))
                for offset in (0xc0c, 0xc10):
                    cpu.mem_write(bank + offset, pack("<H", flags))
                reports.clear()
                previous = 0
                for index in range(1, length + 1):
                    # One CRC error per superframe, starting on a boundary.
                    frames = index * 59 if fixed else index * 1000 // 17
                    cpu.mem_write(bank + 0x4418, pack("<H", frames - previous))
                    previous = frames
                    call(0x717c0, pm)
                    for offset in (0x268, 0x274):
                        self.assertEqual(cpu.mem_read(debug + offset, 4), pack("<I", index % length))
                self.assertEqual(reports, [(length, 0x5438c, length), (length, 0x54554, frames),
                                           (length, 0x54554, 0), (length, 0x54af8, length),
                                           (length, 0x54b94, resync), (length, 0x54b94, resync)])
