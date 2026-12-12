"""Independent sine fixtures: no production transmitter or timing code."""
import math
import random
import unittest

from ghs_capture import request_edges

FS = 1_004_003  # Not an integer number of samples per phase-search step.


def fixture(ppm=0, flips=True, bias=0, onset=.00764, noise=0):
    rng = random.Random(9941)
    skew = 1 + ppm / 1e6
    samples = []
    for i in range(round(FS * .176)):
        t = (i / FS - onset) * skew
        signal = 0.0
        if 0 <= t < .150:
            sign = -1 if flips and int(t / .016) % 2 else 1
            signal = sign * sum(a * math.cos(math.tau * (f * t + bias * i / FS) + phase)
                                for f, a, phase in ((38812.5, .24, .123),
                                                    (73312.5, .16, 1.07),
                                                    (107812.5, .09, 2.31)))
        samples.append(signal + rng.uniform(-noise, noise))
    return samples


class CaptureTests(unittest.TestCase):
    def test_rotating_and_shifted_bursts(self):
        for ppm, onset in ((0, .00764), (-200, .01121), (200, .00764)):
            with self.subTest(ppm=ppm):
                edges = request_edges(fixture(ppm=ppm, onset=onset, noise=.10), FS)
                self.assertGreaterEqual(len(edges), 4)
                phase_errors = [abs((t - onset) * (1 + ppm / 1e6) / .016 -
                                    round((t - onset) * (1 + ppm / 1e6) / .016)) for t in edges]
                self.assertLess(max(phase_errors), .07)

    def test_no_reversal(self):
        for bias in (0, 31.25):
            with self.subTest(bias=bias):
                self.assertFalse(request_edges(fixture(flips=False, bias=bias), FS))

    def test_noise_only(self):
        rng = random.Random(3)
        self.assertFalse(request_edges([rng.uniform(-.4, .4) for _ in range(FS // 10)], FS))

    def test_undersampled(self):
        with self.assertRaisesRegex(ValueError, "1 MS/s"):
            request_edges([], 192000)


if __name__ == "__main__":
    unittest.main()
