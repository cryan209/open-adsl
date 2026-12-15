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

    def test_native_follow_up_scales_pilot_and_arms_timer(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import WINDOW
        from tools.nokia.training_monitor import FEQ_ROW, NativePilotMonitor

        results = []
        for level in (0.20, 0.10):
            pilot = NativePilotMonitor(NativeHandshake(self.image))
            block = tuple(x * level / 0.25 for x in c_pilot())
            wrong = c_pilot(pilot=PILOT_BIN - 1)
            for _ in range(WINDOW):
                self.assertFalse(pilot.push(wrong))
            self.assertIsNone(pilot.timer_request)
            self.assertEqual(pilot.feq_transfers, [])
            for _ in range(WINDOW + 32):
                if pilot.push(block):
                    break
            else:
                self.fail("native monitor never completed")
            self.assertEqual(pilot.window_size, 16)
            self.assertEqual(pilot.timer_request, (0x31335, 150))
            self.assertEqual(pilot.feq_transfers,
                             [("read", 0xC000 | FEQ_ROW, pilot.initial_words),
                              ("write", 0x8000 | FEQ_ROW, bytes(pilot.feq_words))])
            self.assertNotEqual(pilot.feq_words, pilot.initial_words)
            results.append(pilot)
        self.assertAlmostEqual(results[1].feq_gain / results[0].feq_gain, 2.0, places=3)
        self.assertNotEqual(results[0].feq_words, results[1].feq_words)

    def test_native_reverb_tone_map_matches_reference(self):
        from gdmt_training import r_reverb, r_reverb_bins
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_reverb import build_reverb

        reverb = build_reverb(NativeHandshake(self.image))
        self.assertEqual(len(reverb.schedule), 251)
        self.assertEqual(len(reverb.bins), 25)
        self.assertEqual(reverb.bins, r_reverb_bins("A"))
        self.assertEqual(reverb.samples, r_reverb("A"))

    def test_c_messages1_native_crc_and_backup_votes(self):
        from gdmt_init import Profile
        from gdmt_messages import C_MSG1, bits_to_bytes, encode_c_rates, prefixed, with_crc
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_messages import NativeMessages1

        decoder = NativeMessages1(NativeHandshake(self.image))
        p = Profile()
        bits = prefixed(encode_c_rates(p.c_rates1)) + with_crc(C_MSG1.encode(
            margin=p.down_margin, framing=p.c_framing, trellis=1, psd=6, max_bits=12,
        ))
        words = [0x3D90 ^ (0xFFFF * b) for b in bits]
        result = decoder.decode(words)
        self.assertTrue(result.accepted)
        self.assertFalse(result.backup)
        self.assertEqual(result.payload, bits_to_bytes(bits))
        self.assertEqual(result.parameters.offers, encode_c_rates(p.c_rates1))
        self.assertEqual((result.parameters.max_bits, result.parameters.psd_dbm_hz,
                          result.parameters.target_margin, result.parameters.framing),
                         (12, -42, p.down_margin, p.c_framing))
        # First block and second block have independent native CRC gates.
        for i in (38, 1012):
            repaired_by_backup = words.copy()
            repaired_by_backup[i] ^= 0xFF
            check = decoder.decode(repaired_by_backup)
            self.assertTrue(check.accepted)
            self.assertTrue(check.backup)
            self.assertEqual(check.payload, result.payload)
            repaired_by_backup[i] ^= 0xFF00
            self.assertFalse(decoder.decode(repaired_by_backup).accepted)

    def test_hybrid_bench_reaches_showtime_and_exchanges_data(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(range(255, -1, -1))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertTrue(any("detected C-REVERB1" in event for _, event in result.trace))
        self.assertTrue(any("detected R-REVERB1" in event for _, event in result.trace))
        self.assertEqual(pilot.timer_request, (0x31335, 150))
        self.assertEqual([check.accepted for check in pilot.messages.checks], [True])
        self.assertEqual(pilot.messages.checks[0].payload[:4], b"\x55" * 4)
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_corrupted_peer_rates_prevent_showtime_through_native_gate(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(faults=frozenset({"C-RATES1"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES1/C-MSG1 CRC")
        self.assertEqual([(c.accepted, c.parameters) for c in pilot.messages.checks],
                         [(False, None)])
