"""R04 ARM statistics publication and PowerPC OPER reply checkpoints."""
from hashlib import sha256
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack, unpack
import unittest

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class HostHeartbeatTests(unittest.TestCase):
    def test_oper_heartbeat(self):
        from unicorn import Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE
        from unicorn.ppc_const import (UC_PPC_REG_1, UC_PPC_REG_3, UC_PPC_REG_4,
                                       UC_PPC_REG_PC, UC_PPC_REG_LR)
        from tools.nokia.ghs import NativeHandshake, late_slot1
        from tools.nokia.host_upload import APP_HASH, HOST_BIAS, unpack_zimg

        raw = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        payload = unpack_zimg(raw).payload
        self.assertEqual(sha256(payload).hexdigest(), APP_HASH)
        arm = NativeHandshake(late_slot1(raw))
        arm.cpu.mem_map(0x04000000, 0x1000)
        host = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)
        host.mem_map(0, 0x800000)
        host.mem_write(HOST_BIAS, payload)
        host.mem_map(0x05000000, 0x1000)
        host.reg_write(UC_PPC_REG_1, 0x7ff000)
        delays = []

        def service(cpu, pc, size, data):
            if pc == 0xa5fc:
                delays.append(cpu.reg_read(UC_PPC_REG_4))
            cpu.reg_write(UC_PPC_REG_3, 0)
            cpu.reg_write(UC_PPC_REG_PC, cpu.reg_read(UC_PPC_REG_LR))

        for address in (0xa5fc, 0x131b44):  # timer arm and logging
            host.hook_add(UC_HOOK_CODE, service, begin=address, end=address)

        def call(entry):
            host.reg_write(UC_PPC_REG_LR, 0x7fff00)
            host.reg_write(UC_PPC_REG_3, 0x7f0000)  # successful all-zero reply
            host.emu_start(entry, 0x7fff00, count=5000)
            self.assertEqual(host.reg_read(UC_PPC_REG_PC), 0x7fff00)
            return host.reg_read(UC_PPC_REG_3)

        def reply(state):
            # Skip the request transport and enter its corresponding reply state.
            host.mem_write(0x6bd824, pack(">I", state))
            result = call(0x1308ec)
            return result, unpack(">I", host.mem_read(0x6bd824, 4))[0]

        call(0x130894)
        total = 0
        for increment in (0, 0, 31, 62, 0):
            delays.clear()
            for i in range(15):
                self.assertEqual(reply(3), (3, 4))
                self.assertEqual(reply(5), (3, 6 if i == 14 else 2))
            # Both BER flags clear. Enter the accumulator after IRQ inhibition.
            for _ in range(increment):
                arm._call(0x5e44, 1, 0, 0, 0, stack=(0,) * 7 + (1,) + (0,) * 10)
            arm._call(0x27140)
            window = bytes(arm.cpu.mem_read(0x04000000, 256))
            total += increment
            for offset in (0xa5, 0xb2):
                self.assertEqual(window[offset:offset + 8], pack("<II", total, 0))
            host.mem_write(0x05000000, window)
            stalled = total and not increment
            self.assertEqual(reply(7), (5, 0) if stalled else (3, 2))
            self.assertEqual(delays, [1000] * 31)

        # After close, MODEM.STATUS can still report OPER. The same check
        # runs here even though the requested delay is much shorter.
        call(0x130894)
        host.mem_write(0x7f0000, pack(">II", 0, 3))
        delays.clear()
        self.assertEqual(reply(11), (3, 10))
        self.assertEqual(reply(11), (5, 0))
        self.assertEqual(delays, [100, 100])
