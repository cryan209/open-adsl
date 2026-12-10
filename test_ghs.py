import math
import random
import unittest

import ghs


class GhsTests(unittest.TestCase):
    def test_frequencies(self):
        self.assertEqual(ghs.tones("r"), (38812.5, 73312.5, 107812.5))
        self.assertEqual(ghs.tones("c"), (172500, 241500, 276000))

    def test_waveforms(self):
        for side in "rc":
            x = ghs.startup(side)
            info = ghs.inspect_startup(side, x)
            self.assertTrue(info["present"])
            self.assertEqual(info["reversals"], [7 if side == "r" else 0] * 3)
            for tone in info["levels"]:
                self.assertAlmostEqual(tone, 1 / 3)
            sign = -1 if side == "r" else 1
            self.assertAlmostEqual(x[ghs.REVERSAL], sign * x[0])

    def test_receiver_rejects_interferers(self):
        n = 3 * ghs.REVERSAL
        self.assertFalse(ghs.inspect_startup("r", [0.0] * n)["present"])
        one_tone = [math.cos(math.tau * 9 * k / 256) for k in range(n)]
        self.assertFalse(ghs.inspect_startup("r", one_tone)["present"])
        no_reversals = ghs.table("r") * (n // 256)
        self.assertFalse(ghs.inspect_startup("r", no_reversals)["present"])

    def test_crc_and_escaping(self):
        self.assertEqual(ghs.fcs(b"123456789"), 0x906e)
        self.assertEqual(ghs.fcs(b"123456789\x6e\x90") ^ 0xffff, 0xf0b8)
        self.assertEqual(ghs.frame(b"123456789"), b"~~~123456789\x6e\x90~~")
        self.assertIn(b"\x7d\x5e\x7d\x5d", ghs.frame(b"\x7e\x7d"))
        self.assertEqual(ghs.unframe(ghs.frame(bytes(range(256)))), bytes(range(256)))
        with self.assertRaises(ValueError):
            ghs.unframe(b"~~~023456789\x6e\x90~~")
        with self.assertRaises(ValueError):
            ghs.unframe(b"~~~123\x7d~~~")
        # If a decoder unescapes the interior flag to "^", the CRC would pass.
        with self.assertRaisesRegex(ValueError, "aborted"):
            ghs.unframe(ghs.frame(b"^").replace(b"^", b"\x7d\x7e", 1))

    def test_payload_through_noisy_waveform_both_directions(self):
        payload = b"\x7e\x7d\x80\xff\x00"
        rng = random.Random(241)
        for side in "rc":
            wave = ghs.modulate(side, ghs.frame(payload))
            wave = [0.0] * 137 + [-0.4 * x + rng.gauss(0, 0.08) for x in wave]
            got = ghs.demodulate(side, wave, offset=137)
            self.assertEqual(ghs.unframe(got), payload)

    def test_independent_dbpsk_vector(self):
        # Single carrier, nonzero phase, explicit 1,0,1,0,0,0,0,0 (LSB first).
        signs = (1, -1, -1, 1, 1, 1, 1, 1, 1)
        x = [sign * math.cos(math.tau * 17 * i / 256 + 0.4)
             for sign in signs for i in range(ghs.SPS)]
        self.assertEqual(ghs.demodulate("r", x), b"\x05")


if __name__ == "__main__":
    unittest.main()
