import os
from pathlib import Path
import struct
import unittest

from tools.ar7.mailbox import Mailbox, activation_writes, inspect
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
        with self.assertRaisesRegex(ValueError, "reserved predicate"):
            cpu.step()
        self.assertEqual(cpu.pc, 0x20)

    def test_parallel_lanes_use_old_registers_and_one_cycle(self):
        # MVK 2,B4 || ADD .S1X 0,B4,A0
        data = struct.pack("<2I", 0x0200012B, 0x001011A0)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[1][4] = 17
        cpu.step()
        self.assertEqual((cpu.reg[0][0], cpu.reg[1][4]), (17, 2))
        self.assertEqual((cpu.pc, cpu.cycles), (8, 1))

    def test_unknown_parallel_lane_does_not_commit_other_lanes(self):
        data = struct.pack("<2I", 0x0200012B, 0xFFFFFFFF)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        with self.assertRaisesRegex(ValueError, "reserved predicate"):
            cpu.step()
        self.assertIsNone(cpu.reg[1][4])
        self.assertEqual((cpu.pc, cpu.cycles, cpu.trace), (0, 0, []))

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_dlink_2004_guest_reset(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        self.assertEqual(len(image.sections), 81)
        cpu = CPU(image)
        for _ in range(38):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0xDF70, 53))
        self.assertEqual(cpu.ram, {0x80003218: 0x1B044, 0x80003210: None,
                                   0x80003214: None, 0x80003200: 0xF9B4})
        self.assertEqual(cpu.reg[0][1], 0)
        with self.assertRaisesRegex(ValueError, "unmodeled write 02000600=00000000"):
            cpu.step()
        self.assertEqual(cpu.mmio, [])

    def test_host_ring_commit_order_and_full_control(self):
        box = Mailbox(0x80010000, 0x80011000, 0x80012000, 0x80012020, 0x80012040)
        self.assertEqual(activation_writes(box, 7, 1),
                         ((0x8001201C, b"\0" * 4), (0x80011000, b"\0")))
        with self.assertRaisesRegex(ValueError, "ring full"):
            activation_writes(box, 7, 0)

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_board_probe_reaches_foreground_and_host_request_is_not_consumed(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        box = inspect(image)
        self.assertEqual(box, Mailbox(0x800108CC, 0x800106A8, 0x80010628,
                                      0x80010648, 0x80010668))

        def run(**options):
            cpu = CPU(image, trace_mmio=True, **options)
            try:
                for _ in range(22000):
                    if options.get("probe_308c") is not None and cpu.pc == 0xF9B8:
                        return cpu, None
                    cpu.step()
            except ValueError as exc:
                return cpu, str(exc)
            self.fail("boot probe did not reach an unmodeled read or the foreground loop")

        no_seed, error = run()
        self.assertEqual((no_seed.pc, len(no_seed.mmio)), (0xE1B4, 19))
        self.assertEqual(no_seed.probe_reads, [])
        self.assertIn("unmodeled read 02000300", error)
        one_seed, error = run(probe_0300=0)
        self.assertEqual((one_seed.pc, len(one_seed.trace), len(one_seed.mmio)),
                         (0x199D0, 5992, 164))
        self.assertIn("unmodeled read 0203008c", error)
        for seed_a, seed_b in [(0, 0), (0xA5A5FFFF, 0x5A5A00FF)]:
            with self.subTest(seed_a=seed_a, seed_b=seed_b):
                startup, error = run(probe_0300=seed_a, probe_308c=seed_b)
                self.assertIsNone(error)
                self.assertEqual((startup.ier, startup.csr & 1, len(startup.mmio)), (0x72, 1, 349))
                self.assertIn((0xE1C8, 0x02000300, seed_a & ~14), startup.mmio)
                self.assertIn((0x199E8, 0x0203008C, (seed_b & ~3) | 2), startup.mmio)
                self.assertIn((0x132FC, 0x02040100, 0xFF89), startup.mmio)
                self.assertEqual(startup.guest_byte(box.control), 0)
                startup.queue_activation(box)
                for _ in range(2000):
                    startup.step()
                self.assertEqual(tuple(startup.guest_byte(box.control + i) for i in (0, 4, 8, 12)),
                                 (1, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
