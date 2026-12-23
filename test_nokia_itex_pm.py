"""Execute the archived ITeX PM and link policy branches without a kernel."""
from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack, unpack
import unittest

LOCAL = os.environ.get("DSL_CPE_FIXTURES")


@unittest.skipUnless(LOCAL and find_spec("unicorn"), "requires ITeX objects and Unicorn")
class ItexPmTests(unittest.TestCase):
    def test_link_thresholds(self):
        from unicorn import Uc, UC_ARCH_X86, UC_MODE_32, UC_HOOK_MEM_WRITE
        from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_ESI,
                                       UC_X86_REG_EIP, UC_X86_REG_ESP)

        # Both ELF32 objects have .text at file offset 0x40. In the 1577
        # build the relevant functions are all displaced by 0x150.
        for build, delta, digest in (
            (1483, 0, "e0d7bdf00a935cadbde876c80098e62c36fbf7c6b93b9fc75dc3faf4922d4921"),
            (1577, 0x150, "49d72d70e51f4422c7615595cacd77821d48d51e944236f8f8ade69ee573ebc5"),
        ):
            with self.subTest(build=build):
                blob = (Path(LOCAL) / f"legacy/nokia/itex/itex{build}-2.4.16.o").read_bytes()
                self.assertEqual(sha256(blob).hexdigest(), digest)
                cpu = Uc(UC_ARCH_X86, UC_MODE_32)
                cpu.mem_map(0, 0x80000)
                cpu.mem_write(0x40000, blob[0x40:0x30040])
                pm, itf, rx = 0x31000, 0x32000, 0x33000
                cpu.mem_write(pm + 4, pack("<I", itf))
                cpu.mem_write(itf + 0x70, pack("<I", rx))
                cpu.reg_write(UC_X86_REG_ESI, pm)
                cpu.reg_write(UC_X86_REG_ESP, 0x3ff00)

                def execute(start, end):
                    cpu.emu_start(0x40000 + start + delta, 0x40000 + end + delta, count=200)
                    self.assertEqual(cpu.reg_read(UC_X86_REG_EIP), 0x40000 + end + delta)

                # Dstu::getSymbCnt and getSyncCnt up to the Register
                # constructor. Read its byte-offset argument on the stack.
                pm_context = cpu.context_save()
                for ctor, bias in ((0x2a157, 0), (0x26ad7, 0x40)):
                    self.assertEqual(blob[0x40 + delta + ctor:0x42 + delta + ctor],
                                     bytes((0x6a, bias)))  # push TX/RX displacement
                    cpu.mem_write(rx + 0x9c, pack("<I", bias))
                    for entry, offset in ((0x1c420, 0x212), (0x1c3d0, 0x214)):
                        cpu.reg_write(UC_X86_REG_ESP, 0x3ff00)
                        cpu.mem_write(0x3ff00, pack("<II", 0, rx))
                        execute(entry, entry + 0x20)
                        sp = cpu.reg_read(UC_X86_REG_ESP)
                        self.assertEqual(unpack("<I", cpu.mem_read(sp + 8, 4))[0], offset + bias)
                cpu.context_restore(pm_context)

                # Pm::start through the call to subscribe. Bind the two
                # Register descriptors and relocate the callback and globals.
                base = 0x40000 + delta
                active, bank, report = 0x34000, 0x35000, 0x3b000
                writes = []
                cpu.hook_add(UC_HOOK_MEM_WRITE,
                             lambda cpu, op, addr, *args: writes.append(addr - bank),
                             begin=bank, end=bank + 0x54ff)
                cpu.mem_write(pm + 0x78, pack("<4I", bank, 0x5400 // 2, bank, 0xc0c // 2))
                for operand, target in ((0x24846, base + 0x24930), (0x2484d, active),
                                        (0x248e8, active + 4), (0x248f2, active + 8),
                                        (0x24dab, active), (0x24e14, active)):
                    cpu.mem_write(base + operand, pack("<I", target))
                cpu.mem_write(0x3ff00, pack("<II", 0, pm))
                execute(0x247d0, 0x24917)
                self.assertEqual(cpu.mem_read(active, 2), pack("<H", 1))
                sp = cpu.reg_read(UC_X86_REG_ESP)
                self.assertEqual(unpack("<III", cpu.mem_read(sp + 4, 12)), (0x148, 4, pm))
                self.assertEqual(unpack("<I", cpu.mem_read(sp + 24, 4)), (8,))
                self.assertEqual(cpu.mem_read(pm + 0x75, 1), b"\x01")
                execute(0x2493c, 0x24dc2)
                self.assertEqual(cpu.mem_read(pm + 0x75, 1), b"\x00")

                def failed(mode):
                    # checkLinkStatus after subsystem lookup. Relocations for
                    # the debug level read zero, so no printk calls execute.
                    cpu.mem_write(rx + 12, pack("<I", mode))
                    cpu.reg_write(UC_X86_REG_EAX, itf)
                    execute(0x922d, 0x92e2)
                    return cpu.reg_read(UC_X86_REG_EAX)

                # Feed AX just after Register::read in Pm::updateCounters.
                for mode, start, end in ((1, 0x249a6, 0x249ca), (2, 0x24a0f, 0x24a3a)):
                    for count, expected in ((28, 1), (27, 0), (28, 1), (29, 2),
                                            (28, 3), (28, 4), (28, 5), (0, 0)):
                        cpu.reg_write(UC_X86_REG_EAX, count)
                        execute(start, end)
                        self.assertEqual(cpu.mem_read(itf + 0x143 + mode, 1)[0], expected)
                        self.assertEqual(failed(mode), int(expected >= 5))
                        self.assertEqual(failed(3 - mode), 0)

                # Fm::updateDefectsBitmap uses the high bit of the NE byte.
                for i in range(11):
                    cpu.mem_write(pm + 0x78, bytes([0x80 if i < 10 else 0]))
                    execute(0xe277, 0xe29d)
                    self.assertEqual(failed(2), int(i == 9))

                # ISR_xtm_startmsgtimer scales the delay before adding the
                # microsecond timestamp returned by myGetCurrentSystemTime.
                execute(0xdb3b, 0xdb57)
                sp = cpu.reg_read(UC_X86_REG_ESP)
                delay, = unpack("<I", cpu.mem_read(sp + 16, 4))
                self.assertEqual(delay, 500)
                cpu.reg_write(UC_X86_REG_ESI, delay)
                execute(0x2c784, 0x2c790)
                self.assertEqual(cpu.reg_read(UC_X86_REG_EAX), 500000)

                # Restore the descriptor reused as Fm scratch above. Relocate
                # the Register calls in the tail of updateCounters. Both
                # builds shift the callees by the same delta as the caller.
                cpu.mem_write(pm + 0x78, pack("<II", bank, 0x5400 // 2))
                for operand, target in ((0x24d40, 0x26f10),  # setOffset
                                        (0x24d4a, 0x26dd0), (0x24d5a, 0x26dd0),  # readBit
                                        (0x24d6b, 0x26e30),  # read
                                        (0x24d7c, 0x26dd0), (0x24d8c, 0x26dd0),
                                        (0x24d9d, 0x26e30)):
                    cpu.mem_write(base + operand, pack("<i", target - operand - 4))
                cpu.reg_write(UC_X86_REG_ESI, pm)
                for enabled in (0, 1):
                    cpu.mem_write(active, pack("<H", enabled))
                    for a, b in ((0, 0), (1, 0), (0, 1), (1, 1)):
                        cpu.mem_write(bank + 0xc0c, pack("<4H", a << 15, 123, b << 15, 456))
                        cpu.reg_write(UC_X86_REG_ESP, 0x3ff00)
                        execute(0x24d33, 0x24dc2)
                        self.assertEqual(cpu.mem_read(pm + 0x3c, 1)[0], 1 - a)
                        self.assertEqual(cpu.mem_read(pm + 0x52, 1)[0], 1 - b)
                        # defCounterPoll copies exactly 48 bytes from PM+12.
                        cpu.reg_write(UC_X86_REG_ESP, 0x3ff00)
                        cpu.mem_write(0x3ff00, pack("<III", 0, pm, report))
                        execute(0x24dd0, 0x24de9)
                        self.assertEqual(cpu.mem_read(report, 48), cpu.mem_read(pm + 12, 48))
                        self.assertEqual(cpu.mem_read(report + 20, 4),
                                         pack("<HH", 456, 123) if enabled else bytes(4))

                # Pm::stop, skipping only the external unsubscribe call.
                cpu.reg_write(UC_X86_REG_ESP, 0x3ff00)
                execute(0x24df0, 0x24e07)
                execute(0x24e0c, 0x24e1b)
                self.assertEqual(cpu.mem_read(active, 2), bytes(2))
                self.assertEqual(writes, [])
