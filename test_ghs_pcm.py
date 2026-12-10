import math
import unittest

from ghs_pcm import BLOCK, Receiver, simulate
from ghs_startup import Signal


class PcmStartupTests(unittest.TestCase):
    def check_exchange(self, *args, **kwargs):
        r, c = simulate(*args, **kwargs)
        self.assertTrue(r.ready and c.ready)
        self.assertEqual([s for _, s, _ in r.trace],
                         ["R-TONES-REQ", "silence", "R-TONE1", "R-FLAG1", "R-FLAG1"])
        self.assertEqual([s for _, s, _ in c.trace],
                         ["silence", "C-TONES", "C-GALF1", "C-FLAG1", "C-FLAG1"])
        self.assertEqual(r.trace[2][0] - r.trace[1][0], 64)
        self.assertLess(max(r.entered_ms, c.entered_ms), 500)

    def test_off_grid_delays(self):
        for delay in (256, 387, 511, 8191):
            with self.subTest(delay=delay):
                self.check_exchange(delay)

    def test_noisy_inverted_unequal_paths(self):
        self.check_exchange(8534, gain=-0.27, noise=0.075,
                            reverse_gain=0.42, reverse_delay=3151)

    def test_independent_remote_request_waveform(self):
        rx = Receiver("r")
        seen = []
        for start in range(0, 250 * BLOCK, BLOCK):
            # Independent frequencies, offset and phases; no transmitter helper.
            values = [(-1 if (n - 103) // 17664 % 2 else 1) *
                      sum(0.15 * math.sin(math.tau * f * n / 1104000 + phase)
                          for f, phase in ((38812.5, 0.7), (73312.5, -0.53), (107812.5, 2.1)))
                      for n in range(start, start + BLOCK)]
            seen.append(rx.receive(values))
        self.assertIn(Signal.R_REQUEST, seen)
        self.assertNotIn(Signal.R_FLAG, seen)

    def test_no_false_start_on_silent_or_wrong_band(self):
        for frequency in (0, 40000, 172500):
            rx = Receiver("r")
            seen = [rx.receive([0.3 * math.sin(math.tau * frequency * n / 1104000)
                                for n in range(i, i + BLOCK)])
                    for i in range(0, 250 * BLOCK, BLOCK)]
            self.assertNotIn(Signal.R_REQUEST, seen)
            self.assertNotIn(Signal.R_TONE, seen)
            self.assertNotIn(Signal.R_FLAG, seen)


if __name__ == "__main__":
    unittest.main()
