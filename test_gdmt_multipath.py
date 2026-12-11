import unittest

from dmt import CP
from gdmt_echo import measure
from gdmt_multipath import CASES, capture, channel_taps, fit_paths, fractional_taps


class MultipathTests(unittest.TestCase):
    def test_fractional_fixture_is_distributed_and_unity_at_dc(self):
        taps = fractional_taps(48.37, 20)
        self.assertGreater(len(taps), 2)
        self.assertAlmostEqual(sum(v for _, v in taps), 1.0)
        self.assertEqual(fractional_taps(48, 20), ((48, 1.0),))

    def test_noisy_fit_improves_independent_payload_with_standard_prefix(self):
        for paths in CASES:
            with self.subTest(paths=paths):
                physical = channel_taps(paths)
                fit = fit_paths(*capture(physical, 0.2, seed=117))
                for (actual_d, actual_g), (fitted_d, fitted_g) in zip(paths, fit.paths):
                    self.assertAlmostEqual(fitted_d, actual_d, delta=0.08)
                    self.assertAlmostEqual(fitted_g, actual_g, delta=0.035)
                self.assertEqual(len(fit.paths), 2)
                self.assertGreater(fit.heldout_improvement, 0.85)
                opts = dict(frames=32, prefix=CP, window=CP, seed=719, noise=0.2,
                            channel_taps=physical, estimated_taps=fit.taps)
                bare = measure(0, 0, **opts)
                improved = measure(0, 0, fir=fit.shortener(), **opts)
                self.assertGreater(bare.wrong_points, 0)
                self.assertLess(improved.wrong_points, bare.wrong_points / 2)
                self.assertLess(improved.evm_percent, bare.evm_percent * 0.6)

    def test_no_detectable_echo_does_not_engage_filter(self):
        fit = fit_paths(*capture(((0, 1.0),), 0.2))
        self.assertEqual(fit.paths, ())
        self.assertEqual(fit.shortener(), ((0, 1.0),))


if __name__ == "__main__":
    unittest.main()
