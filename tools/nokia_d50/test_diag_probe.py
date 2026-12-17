import os
import unittest
from hashlib import sha256
from pathlib import Path

from tools.nokia_d50.diag_probe import CLOCK_FIELD, PARAMETER_COPY, PCR0, RESULT_POINTER, host_parameters, run
from tools.nokia_d50.test_ti_stm import image, mvk, words


class ParameterTests(unittest.TestCase):
    def test_oam_packs_the_two_board_samples_independently(self):
        self.assertEqual(host_parameters(0xf2, 0xe9, 0x10, 0x20, 0xf0),
                         bytes.fromhex("3f 29 50 07"))
        self.assertEqual(host_parameters(0, 0, 0x20, 0x10, 0x80),
                         bytes.fromhex("3f 00 00 08"))

    def test_rejects_unrepresentable_inputs(self):
        with self.assertRaisesRegex(ValueError, "configuration"):
            host_parameters(256, 0, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "32-bit"):
            host_parameters(0, 0, 0, -1, 0)

    def test_empty_program_is_not_zero_filled(self):
        raw = image([(0, words(mvk(0x12, 0)))], label=b"12-DIAG")
        reason, packets, cpu = run(raw)
        self.assertEqual((reason, packets, cpu.pc, cpu.reg[1][0]),
                         ("uninitialized/unmapped memory 00000004+4", 1, 4, 0x12))
        with self.assertRaisesRegex(ValueError, "four parameter bytes"):
            run(raw, parameters=b"foo")

    def test_wrong_image_type(self):
        with self.assertRaisesRegex(ValueError, "diagnostics"):
            run(image([(0, words(0))]))


@unittest.skipUnless(os.getenv("D50_DIAG_STM"), "set D50_DIAG_STM to the local archived image")
class ArchivedDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.raw = Path(os.environ["D50_DIAG_STM"]).read_bytes()
        self.assertEqual(sha256(self.raw).hexdigest(),
                         "a6a16b44c7394087e5715dab6aa73416562673a7a123704cf38b104674c67651")

    def test_strict_reset_stops_before_reading_uninitialized_parameters(self):
        reason, packets, cpu = run(self.raw)
        self.assertEqual((cpu.pc, packets, cpu.cycles), (0x2ba8, 639, 1047))
        self.assertEqual(reason, "uninitialized/unmapped memory 8001fff8+1")
        self.assertEqual(cpu.ram[RESULT_POINTER], 0x800077a4)
        visited = {pc for pc, _, _ in cpu.trace}
        self.assertTrue({0, 0xb560, 0xb040, 0x25a0}.issubset(visited))

    def test_distinct_fixtures_are_copied_and_reach_the_real_serial_port_boundary(self):
        for inputs in ((0, 0, 0, 0, 0), (0xf2, 0xe9, 0x10, 0x20, 0xf0)):
            with self.subTest(inputs=inputs):
                parameters = host_parameters(*inputs)
                reason, packets, cpu = run(self.raw, parameters=parameters)
                copied = bytes(cpu.ram_bytes[PARAMETER_COPY+i] for i in range(4))
                self.assertEqual(copied, parameters)
                self.assertEqual((cpu.pc, packets, cpu.cycles), (0xaf78, 942, 1421))
                self.assertEqual(reason, "unmodeled read 018c0024 (4 bytes)")
                self.assertEqual(cpu.mmio, [])

    def test_guest_clock_measurement_changes_with_fixture_and_stops_at_timer0(self):
        parameters = host_parameters(0, 0, 0, 0, 0)
        for period, wanted in ((16, 129539), (32, 259040)):
            with self.subTest(period=period):
                reason, _, cpu = run(self.raw, parameters=parameters, clock_period=period)
                self.assertEqual((cpu.pc, reason),
                                 (0x988c, "unmodeled write 01940000=000003c1"))
                self.assertEqual(cpu.ram[PCR0], 0)  # Restored by the guest.
                self.assertEqual(cpu.ram[CLOCK_FIELD], wanted)
