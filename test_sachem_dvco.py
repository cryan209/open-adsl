"""Cross-check the SACHEM DVCO and PM controls in archived modem images."""
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack, unpack_from
import tarfile
import unittest

from tools.speedtouch.trace import decode


class SachemDvcoTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("DSL_CPE_FIXTURES") and find_spec("unicorn"),
                         "requires SpeedTouch USB images and Unicorn")
    def test_speedtouch_signs(self):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_WRITE
        from unicorn import arm_const as arm

        root = Path(os.environ["DSL_CPE_FIXTURES"]) / "speedtouch"
        chunks, _ = decode((root / "ZZZLP2.eni").read_bytes())
        base = 0x10000000
        image = bytearray()
        for address, data in chunks:
            self.assertEqual(address, base + len(image))
            image.extend(data)

        def half(pc):
            return unpack_from("<H", image, pc)[0]

        # Menu switch at 0x5cd34, followed by flag lookup at 0x5d824.
        for index, name in enumerate(("RxFilterSign", "TxFilterSign", "RxIntSign", "TxIntSign"), 67):
            pc = 0x5cd38 + half(0x5cd38 + 2 * index)
            self.assertEqual(half(pc) >> 8, 0xa0)  # Thumb ADR r0
            label = ((pc + 4) & ~3) + 4 * (half(pc) & 255)
            self.assertTrue(image.startswith(f"Interpolator : {name} (0=+ 1=-)".encode(), label))

        cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        cpu.mem_map(base, 0x100000)
        cpu.mem_write(base, bytes(image))
        pll, itf, config, bank = 0x1000, 0x2000, 0x3000, 0x4000
        cpu.mem_map(pll, 0x8000)
        cpu.mem_write(pll + 4, pack("<I", itf))
        cpu.mem_write(itf + 0x138, pack("<I", bank))
        cpu.mem_write(itf + 4, pack("<I", config))
        writes = []
        cpu.hook_add(UC_HOOK_MEM_WRITE, lambda u, op, a, size, v, data: writes.append((a - bank, v)),
                     begin=bank, end=bank + 0xfff)

        def run(start, end):
            cpu.emu_start(base + start + 1, base + end, count=500)
            self.assertEqual(cpu.reg_read(arm.UC_ARM_REG_PC), base + end)

        # Let the guest construct the register descriptor from its literal pool.
        cpu.reg_write(arm.UC_ARM_REG_R7, pll)
        cpu.reg_write(arm.UC_ARM_REG_R4, itf)
        cpu.reg_write(arm.UC_ARM_REG_SP, 0x6000)
        run(0x7a86e, 0x7a87a)
        self.assertEqual(cpu.mem_read(pll + 0x20, 8), pack("<II", bank, 0x26e // 2))

        def check(signs, initial):
            writes.clear()
            cpu.reg_write(arm.UC_ARM_REG_R7, pll)
            cpu.reg_write(arm.UC_ARM_REG_SP, 0x6000)
            for bit in range(4):
                cpu.mem_write(config + 0x2c0 + 4 * (67 + bit),
                              pack("<HH", int(signs is not None), ((signs or 0) >> bit) & 1))
            if signs is None:
                run(0x7a8bc, 0x7a9b8)
            else:
                run(0x7a8bc, 0x7a960)
                run(0x7a964, 0x7a9b8)  # skip diagnostic print
            self.assertEqual(writes, [(0x26e, initial), (0x26e, initial | 16), (0x26e, initial | 48)])

        # The same AFE virtual method chooses the DVCO default and the
        # diagnostic string. Execute both paths with the guest's own vtables.
        for menu, ident, line, mode, initial in (
            (0x5a0fe, 0x404, "POTS", "ROTOR", 0x184),
            (0x5a106, 0x405, "POTS", "INTERPOLATOR", 0x103),
            (0x5a10e, 0x407, "ISDN", "ROTOR", 0x184),
            (0x5a116, 0x408, "ISDN", "INTERPOLATOR", 0x103),
        ):
            with self.subTest(afe=hex(ident)):
                run(menu, menu + (6 if ident == 0x408 else 4))
                self.assertEqual(cpu.reg_read(arm.UC_ARM_REG_R1), ident)
                label = cpu.reg_read(arm.UC_ARM_REG_R0) - base
                option = "rotor" if mode == "ROTOR" else "interp"
                self.assertIn(f"{line}_SEA ({option})".encode(), image[label:image.index(0, label)])

                # Factory at 0x8a018. Supply storage for its allocation, then
                # run the selected constructor and store the returned object.
                cpu.reg_write(arm.UC_ARM_REG_R0, 0)
                cpu.reg_write(arm.UC_ARM_REG_R2, itf)
                cpu.reg_write(arm.UC_ARM_REG_LR, base + 0x3c495)
                cpu.reg_write(arm.UC_ARM_REG_R7, pll)
                cpu.reg_write(arm.UC_ARM_REG_SP, 0x6000)
                run(0x8a018, 0x3230)
                cpu.mem_write(0x5100, bytes(0x100))
                cpu.reg_write(arm.UC_ARM_REG_R0, 0x5100)
                run((cpu.reg_read(arm.UC_ARM_REG_LR) & ~1) - base, 0x3c49c)
                self.assertEqual(cpu.mem_read(itf + 0x12c, 4), pack("<I", 0x5100))
                run(0x80c72, 0x77320)
                message = cpu.reg_read(arm.UC_ARM_REG_R1) - base
                self.assertTrue(image.startswith(f"USING {mode}\r\n".encode(), message))
                check(None, initial)

                # Separate PM subscription fragment, immediately before its call.
                cpu.reg_write(arm.UC_ARM_REG_R7, 0x5000)
                cpu.mem_write(0x5004, pack("<I", itf))
                cpu.reg_write(arm.UC_ARM_REG_SP, 0x5ff8)
                run(0x7178e, 0x717aa)
                self.assertEqual(cpu.reg_read(arm.UC_ARM_REG_R1), 0x148)
                self.assertEqual(cpu.reg_read(arm.UC_ARM_REG_R2), 4)
                self.assertEqual(cpu.mem_read(0x5ff8, 8), pack("<II", base + 0x717c1, 8))

                # First callback clears the inhibit. The next reads the
                # first PM sample at 0x4400 + 0x20 and adds it to PM+8.
                cpu.mem_write(bank + 0x4420, pack("<H", 7))
                cpu.mem_write(0x5008, pack("<H", 0))
                cpu.reg_write(arm.UC_ARM_REG_R0, 0x5000)
                cpu.reg_write(arm.UC_ARM_REG_LR, base + 0x717af)
                run(0x717c0, 0x717ae)
                self.assertEqual(cpu.mem_read(0x5080, 1), b"\x00")
                self.assertEqual(cpu.mem_read(0x5008, 2), pack("<H", 0))
                cpu.reg_write(arm.UC_ARM_REG_R0, 0x5000)
                run(0x717c0, 0x71822)
                self.assertEqual(cpu.mem_read(0x5008, 2), pack("<H", 7))

                for signs in range(16):
                    check(signs, 0x100 | signs)

    @unittest.skipUnless(os.getenv("D50_ROM_DIR"), "requires Nokia D50 archives")
    def test_d50_dpll_and_pm(self):
        root = Path(os.environ["D50_ROM_DIR"])
        for version in ("r5.1", "r5.1.2", "r9.1.3", "11.1.0", "11.1.1"):
            expected = {"dmt4f.o": 0x144, "dmt4fi.o": 0x144}
            if version in ("r5.1.2", "r9.1.3", "11.1.0"):
                expected["dmt4f_cpe.o"] = 0x184
            with tarfile.open(root / f"d50-fw-{version}.tar.bz2", "r|bz2") as archive:
                for member in archive:
                    name = Path(member.name).name.lower()
                    if name not in expected:
                        continue
                    with self.subTest(version=version, name=name):
                        blob = archive.extractfile(member).read()
                        # PPC Dpll constructor and init use the same +0x30 descriptor.
                        ctor = bytes.fromhex("387d0030 7f84e378 38a0026e 48000001")
                        self.assertEqual(blob.count(ctor), 1)
                        init = blob.index(ctor) + 0x124
                        self.assertEqual(unpack_from(">III", blob, init),
                                         (0x387f0030, 0x38800000 | expected.pop(name), 0x48000001))
                        # Pm::start loads status, bit and mode into r4, r5 and r8.
                        pm = bytes.fromhex("38800148 38a00004")
                        self.assertEqual(blob.count(pm), 1)
                        start = blob.index(pm)
                        self.assertIn(bytes.fromhex("39000008 48000001"), blob[start:start + 32])
            self.assertFalse(expected, version)
