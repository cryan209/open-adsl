import unittest
from math import cos, tau

from tools.nokia_d50.activation import activation_gain, bin_power, reverb_gain_request, log2q8, loop_feet, replay, tone_power


class ActivationTests(unittest.TestCase):
    def test_four_blocks_and_gain_limits(self):
        self.assertEqual(log2q8(1 << 39), 0x2700)
        self.assertEqual(log2q8(0x103ff), 16 * 256 + 4)
        self.assertEqual(reverb_gain_request([2048] * 512), 13)
        self.assertEqual(reverb_gain_request([1] * 512), 37)
        self.assertEqual(reverb_gain_request([-32768] * 512), 0)
        with self.assertRaises(ValueError):
            reverb_gain_request([1] * 511)

    def test_fixed_point_power_and_length(self):
        self.assertEqual(tone_power(3 << 8, -3 << 8), 8)
        self.assertEqual(tone_power(1 << 24, -(1 << 24)), 1073709056)
        self.assertEqual(loop_feet(16384, 0), 11668)
        self.assertEqual(loop_feet(32768, 0), 10536)
        self.assertEqual(loop_feet(1, 37), 30000)
        self.assertEqual(loop_feet(1 << 30, 0), 0)

    def test_activation_gain(self):
        self.assertEqual(activation_gain(0x9C4000), 18)
        self.assertEqual(activation_gain(0x9C4001), 0)
        self.assertEqual(activation_gain(0, 0), 0)
        strong = [round(5000 * cos(tau * 8 * i / 64)) for i in range(64)]
        self.assertEqual(activation_gain(bin_power(strong)), 0)

    def test_aligned_pcm(self):
        for size in (64, 128):
            def tone(k, level):
                return [round(level * cos(tau*k*i/size)) for i in range(size)] * 256
            self.assertEqual(replay(tone(10, 512), 6, size), (0, None))
            power, feet = replay(tone(8, 512), 6, size)
            self.assertEqual((power, feet), (130504, 10541))
            self.assertLess(replay(tone(8, 1024), 6, size)[1], feet)
            self.assertEqual(replay([0]*512, 6, size), (0, None))


class HandshakeGateTests(unittest.TestCase):
    def test_strict_energy_and_flank_thresholds(self):
        from tools.nokia_d50.m1122 import qualifies
        self.assertFalse(qualifies(10000, 0))
        self.assertFalse(qualifies(10003, 2500))
        self.assertTrue(qualifies(10004, 2500))

    def test_reject_silence_and_wrong_carrier(self):
        from tools.nokia_d50.m1122 import Monitor
        monitor = Monitor()
        for _ in range(12):
            monitor([0.0]*256)
        self.assertFalse(any(monitor.hits.values()))
        for _ in range(10):
            monitor([cos(tau*8*i/256) for i in range(256)])
        self.assertEqual(monitor.hits[8], [21])
        self.assertFalse(any(monitor.hits[k] for k in (9, 17, 25)))
        self.assertIsNone(monitor.request)

    def test_steady_a43_is_not_a_request(self):
        from ghs import table
        from tools.nokia_d50.m1122 import Monitor
        monitor = Monitor()
        block = table("r")
        for _ in range(300):
            monitor(block)
        self.assertEqual(monitor.hits[17], [9])
        self.assertIsNone(monitor.request)
