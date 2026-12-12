import cmath
import math
import random
import unittest

import annex_b
import dmt
import gdmt_training as training
import phy


class G9921ProfileTests(unittest.TestCase):
    def test_annex_a_numbers(self):
        p = phy.G992_1_A
        self.assertEqual(p.tones, 256)
        self.assertEqual(p.spacing, 4312.5)          # 7.11.1
        self.assertEqual(p.symbol, 544)
        # 68 data symbols and one sync symbol give 4000 data symbols/s (7.4.1.1).
        self.assertAlmostEqual(p.symbol_rate * 68 / 69, 4000, places=9)

    def test_module_constants_come_from_profiles(self):
        a, b = phy.G992_1_A, phy.G992_1_B
        self.assertEqual((dmt.N, dmt.CP, dmt.SYMBOL, dmt.WINDOW), (512, 32, 544, 16))
        self.assertEqual((training.FS, training.N, training.PILOT_BIN), (a.sample_rate, a.size, a.pilot))
        self.assertEqual(training.R_BINS, tuple(range(7, 32)))
        self.assertEqual(training.C_BINS, tuple(range(33, 256)))
        self.assertEqual((training.C_LOW_FDM, training.C_LOW_OVERLAP), (33, 7))
        self.assertEqual(training.CUTBACK_BINS, tuple(range(7, 19)))
        self.assertEqual((annex_b.PILOT, annex_b.UPSTREAM, annex_b.DOWNSTREAM, annex_b.CUTBACK),
                         (96, tuple(range(33, 64)), tuple(range(65, 256)), tuple(range(36, 48))))
        self.assertEqual(b.overlap_low, 33)

    def test_annex_lookup(self):
        self.assertIs(phy.for_annex("B"), phy.G992_1_B)
        self.assertEqual(phy.for_annex("C").upstream, phy.G992_1_A.upstream)
        with self.assertRaises(ValueError):
            phy.for_annex("M")

    def test_rejects_inconsistent_profiles(self):
        base = dict(name="x", sample_rate=1000, size=64, prefix=4, pilot=8,
                    upstream=(2, 3), downstream=(10, 11), overlap_low=2, cutback=(2,))
        phy.PhyProfile(**base)
        for change in ({"size": 96}, {"prefix": 64}, {"pilot": 32}, {"downstream": (10, 40)}):
            with self.assertRaises(ValueError):
                phy.PhyProfile(**{**base, **change})


class OtherSizeTransformTests(unittest.TestCase):
    """Sizes other than the default always use the exact float FFT."""

    WIDE = phy.PhyProfile(name="bench 4096", sample_rate=17_664_000, size=4096, prefix=320,
                          pilot=64, upstream=tuple(range(7, 32)),
                          downstream=tuple(range(33, 2048)), overlap_low=7, cutback=(7,))

    def test_fft_matches_direct_dft(self):
        rng = random.Random(5)
        x = [rng.uniform(-1, 1) for _ in range(256)]
        fast = dmt.fft(x)
        for k in (0, 1, 50, 128, 200):
            direct = sum(v * cmath.exp(-2j * math.pi * k * n / 256) for n, v in enumerate(x))
            self.assertAlmostEqual(fast[k], direct, places=9)
        with self.assertRaises(ValueError):
            dmt.fft(x[:-3])

    def test_round_trip_prefix_and_rotation(self):
        p = self.WIDE
        self.assertEqual((p.tones, p.spacing, p.symbol), (2048, 4312.5, 4416))
        bins = {7: 1 + 1j, 1000: -1 + 1j, 2047: 1 - 1j}
        x = dmt.synthesize(bins, 0.5, p.size)
        s = dmt.spectrum(x)
        for k in (7, 8, 1000, 2047):
            self.assertAlmostEqual(s[k], 0.5 * bins.get(k, 0), places=12)
        framed = dmt.with_prefix(x, p)
        self.assertEqual(len(framed), p.symbol)
        self.assertEqual(framed[:p.prefix], x[-p.prefix:])
        late = dmt.spectrum(framed[p.prefix + 9:] + framed[p.prefix:p.prefix + 9])
        self.assertAlmostEqual(late[1000], s[1000] * dmt.rotation(1000, 9, p.size), places=12)
        with self.assertRaises(ValueError):
            dmt.synthesize({2048: 1}, 1, p.size)
        with self.assertRaises(ValueError):
            dmt.with_prefix(x)                       # Default profile expects 512.


if __name__ == "__main__":
    unittest.main()
