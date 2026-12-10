import random
import unittest

from ghs import frame, modulate
from ghs_frames import FrameReceiver, exchange


class FrameStreamTests(unittest.TestCase):
    def test_unaligned_stream_rejects_damage_and_resumes(self):
        for side in "rc":
            first = b"\x03\x01\x7e\x7d"
            second = b"\x02\x01\x00\xff"
            bad = bytearray(frame(first))
            bad[4] ^= 0x02
            rng = random.Random(31)
            wave = [0.0] * 387 + modulate(side, bytes(bad) + frame(second) * 2)
            wave.extend([0.0] * (-len(wave) % 256))
            wave = [-0.32 * v + rng.gauss(0, 0.07) for v in wave]
            self.assertEqual(list(FrameReceiver(side).decode(wave)), [second, second])

    def test_duplex_after_startup_same_pcm_stream(self):
        remote, central, ms = exchange(b"\x03\x01\x7e\x7d", b"\x02\x01\x55\xaa",
                                       delay=8534, noise=0.075)
        self.assertEqual(remote.hex(), "020155aa")
        self.assertEqual(central.hex(), "03017e7d")
        self.assertLess(ms, 1200)
