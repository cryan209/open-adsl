import cmath
import math
import random
import unittest

from dmt import CP, N, SYMBOL, fft, rotation, spectrum, synthesize, with_prefix
from firmware_fft import needs_exact_transform


class DmtTests(unittest.TestCase):
    @needs_exact_transform("matches a direct DFT to 9 places")
    def test_fft_matches_direct_dft(self):
        rng = random.Random(3)
        x = [rng.uniform(-1, 1) for _ in range(N)]
        fast = fft(x)
        for k in (0, 1, 7, 64, 255, 256, 400):
            direct = sum(v * cmath.exp(-2j * math.pi * k * n / N) for n, v in enumerate(x))
            self.assertAlmostEqual(fast[k], direct, places=9)
        with self.assertRaises(ValueError):
            fft(x[:-1])

    @needs_exact_transform("round trip exact to 12 places")
    def test_synthesis_round_trip_and_hermitian_symmetry(self):
        bins = {7: 1 + 1j, 64: -1 + 1j, 255: 1 - 1j}
        x = synthesize(bins, 0.25)
        self.assertTrue(all(isinstance(v, float) for v in x))
        s = spectrum(x)
        for k in range(1, 256):
            self.assertAlmostEqual(s[k], 0.25 * bins.get(k, 0), places=12)
        with self.assertRaises(ValueError):
            synthesize({256: 1}, 1)

    @needs_exact_transform("rotation matches to 12 places")
    def test_cyclic_prefix_and_window_rotation(self):
        x = synthesize({40: 1 + 1j}, 1)
        p = with_prefix(x)
        self.assertEqual(len(p), SYMBOL)
        self.assertEqual(p[:CP], x[N - CP:])   # 7.12: samples 480..511, then 0..511.
        self.assertEqual(p[CP:], x)
        late = spectrum(p[CP + 5:] + p[CP:CP + 5])
        self.assertAlmostEqual(late[40], (1 + 1j) * rotation(40, 5), places=12)
        early = spectrum(p[CP - 16:CP - 16 + N])
        self.assertAlmostEqual(early[40], (1 + 1j) * rotation(40, -16), places=12)


if __name__ == "__main__":
    unittest.main()
