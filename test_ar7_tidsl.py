import os
from pathlib import Path
import struct
import unittest

from tools.ar7.reset import CPU
from tools.ar7.tidsl import parse


def fixture(entries, contents=b"abcd"):
    table = b"".join(struct.pack("<4I", *entry) for entry in entries)
    return struct.pack("<6sHI", b"TIDSL\x01", len(entries), 12 + len(table) + len(contents) + 2) + table + contents + bytes(2)


class TidslTests(unittest.TestCase):
    def test_keeps_overlays_out_of_resident_memory(self):
        image = parse(fixture([(0, 2, 60, 0), (2, 2, 62, 7), (0x80001000, 3, 0xFFFFFFFF, 0)]))
        self.assertEqual(image.read_resident(0, 2), b"ab")
        self.assertEqual(image.read_resident(0x80001000, 3), bytes(3))
        self.assertEqual(image.payload(image.sections[1]), b"cd")
        with self.assertRaisesRegex(ValueError, "unmapped"):
            image.read_resident(2, 2)

    def test_classifies_non_resident_profile(self):
        image = parse(fixture([(0x16040000, 4, 28, 0)]))
        self.assertEqual(image.sections[0].kind, "profile")

    def test_rejects_truncated_and_out_of_range(self):
        good = fixture([(0, 4, 28, 0)])
        with self.assertRaisesRegex(ValueError, "length"):
            parse(good[:-1])
        for bad_offset in (12, 29):
            with self.subTest(offset=bad_offset), self.assertRaisesRegex(ValueError, "outside image"):
                parse(fixture([(0, 4, bad_offset, 0)]))


class ResetTests(unittest.TestCase):
    def test_native_branch_waits_five_cycles_and_honors_delay_slots(self):
        words = (0x0080102A, 0x0080006A, 0x00040362, 0x018000AA, 0x00006000,
                 0, 0, 0, 0xFFFFFFFF)
        data = struct.pack("<9I", *words)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        for _ in range(3):
            cpu.step()
        self.assertEqual(cpu.pc, 12)
        self.assertEqual(cpu.reg[1][3], None)
        cpu.step()
        self.assertEqual(cpu.reg[1][3], 1)
        self.assertEqual(cpu.pc, 16)
        cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0x20, 8))
        with self.assertRaisesRegex(ValueError, "parallel"):
            cpu.step()
        self.assertEqual(cpu.pc, 0x20)

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_dlink_2004_guest_reset(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        self.assertEqual(len(image.sections), 81)
        cpu = CPU(image)
        for _ in range(36):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0xDF68, 51))
        self.assertEqual(cpu.ram, {0x80003218: 0x1B044, 0x80003210: None,
                                   0x80003214: None, 0x80003200: 0xF9B4})
        self.assertEqual(cpu.reg[0][1], 0)
        with self.assertRaisesRegex(ValueError, "030008c2"):
            cpu.step()


if __name__ == "__main__":
    unittest.main()
