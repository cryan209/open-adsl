from importlib.util import find_spec
from math import cos, pi, tau
import os
from pathlib import Path
from random import Random
import unittest

from gdmt_training import N, PILOT_BIN, c_pilot

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class NokiaTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1

        cls.image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())

    def pilot(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import NativePilot

        return NativePilot(NativeHandshake(self.image))

    def test_logger_reads_signed_xy_power_and_status_from_sachem_aperture(self):
        from struct import pack, unpack

        pilot = self.pilot()
        power = 0x1A23456
        pilot._load_logger(complex(-0x34567, 0x12345), power)
        decoded = unpack("<fffH", pilot.native.cpu.mem_read(pilot.detector + 8, 14))
        expected_power, = unpack("<f", pack("<f", power))
        self.assertEqual(decoded, (-0x34567, 0x12345, expected_power, 0))
        self.assertEqual(pilot.arm_writes, (0x1AB5,))
        self.assertEqual(pilot.logger_reads,
                         [0x2200, 0x2202, 0x2200, 0x2204, 0x2206, 0x2900, 0x2902, 0x2902])

    def test_silent_wrong_bin_and_noncoherent_windows_do_not_advance(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(171)
        for tone in ((0.,) * N, c_pilot(pilot=PILOT_BIN - 1),
                     c_pilot(pilot=PILOT_BIN + 1), c_pilot()):
            for i in range(2 * WINDOW):
                polarity = -1 if i & 1 else 1
                samples = [polarity * x + noise.gauss(0, 0.002) for x in tone]
                self.assertFalse(pilot.push(samples))
        self.assertEqual(pilot.monitor_writes, [])
        self.assertEqual(pilot.requests, [])

    def test_correct_pilot_advances_original_firmware(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(172)
        for i in range(WINDOW):
            samples = [0.1 * cos(tau * PILOT_BIN * n / N + pi / 7) +
                       noise.gauss(0, 0.002) for n in range(N)]
            self.assertEqual(pilot.push(samples), i == WINDOW - 1)
        self.assertEqual(pilot.carrier, PILOT_BIN)
        self.assertEqual(pilot.detected_at, WINDOW * N)
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertIn(("subscribe training monitor", (0x128, 6)), pilot.requests)
        self.assertIn("C_PILOT detected", pilot.native.log)

    def test_hybrid_bench_reaches_showtime_and_exchanges_data(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(range(255, -1, -1))
        result, pilot = run(self.image, profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertTrue(any("detected C-REVERB1" in event for _, event in result.trace))
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))
