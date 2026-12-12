import unittest

from dmt import CP
from gdmt_echo import fit_echo, inverse_fir, measure, medley_capture
from firmware_fft import needs_exact_transform


class EchoBenchTests(unittest.TestCase):
    @needs_exact_transform("ISI-free EVM below 1e-8")
    def test_in_prefix_echo_needs_a_valid_fft_window(self):
        early = measure(16, 0.7, window=8)
        self.assertGreater(early.evm_percent, 5)
        self.assertGreater(early.wrong_points, 0)
        for start in (16, 24, CP):
            with self.subTest(start=start):
                good = measure(16, 0.7, window=start)
                self.assertLess(good.evm_percent, 1e-8)
                self.assertEqual(good.wrong_points, 0)

    @needs_exact_transform("ISI-free EVM below 1e-8")
    def test_long_echo_beats_all_legal_windows_but_extended_guard_recovers(self):
        for start in range(CP + 1):
            with self.subTest(start=start):
                normal = measure(64, 0.7, window=start, frames=8)
                self.assertGreater(normal.evm_percent, 5)
                self.assertGreater(normal.wrong_points, 0)
        extended = measure(64, 0.7, prefix=64, window=64)
        self.assertLess(extended.evm_percent, 1e-8)
        self.assertEqual(extended.wrong_points, 0)


    def test_sparse_fir_recovers_long_echo_without_changing_prefix(self):
        for gain, seed in ((0.7, 49), (-0.7, 237)):
            with self.subTest(gain=gain):
                same = dict(window=CP, prefix=CP, noise=0.2, frames=48, seed=seed)
                bad = measure(64, gain, **same)
                recovered = measure(64, gain, fir=inverse_fir(64, gain, 12), **same)
                self.assertGreater(bad.wrong_points, 0)
                self.assertEqual(recovered.wrong_points, 0)
                self.assertLess(recovered.evm_percent, bad.evm_percent / 4)

    def test_two_tap_filter_is_not_sufficient_for_strong_echo(self):
        weak = measure(64, 0.7, window=CP, fir=inverse_fir(64, 0.7, 2))
        self.assertGreater(weak.wrong_points, 0)


class TrainedEchoTests(unittest.TestCase):
    def test_fit_drives_fir_and_feq_on_separate_payload(self):
        for delay, gain, direct in ((64, 0.7, 1.0), (73, -0.6, -0.75)):
            with self.subTest(delay=delay, gain=gain, direct=direct):
                ref, received = medley_capture(delay, gain, noise=0.2, direct=direct)
                fit = fit_echo(ref, received)
                self.assertEqual(fit.delay, delay)
                self.assertAlmostEqual(fit.direct, direct, delta=0.02)
                self.assertAlmostEqual(fit.gain, gain, delta=0.02)
                self.assertGreater(fit.improvement, 0.9)
                params = dict(window=CP, frames=64, seed=331, noise=0.2,
                              channel_estimate=fit, direct=direct)
                baseline = measure(delay, gain, **params)
                tested = measure(delay, gain, fir=fit.shortener(CP), **params)
                self.assertGreater(baseline.wrong_points, 0)
                self.assertEqual(tested.wrong_points, 0)

    def test_bypass_fir_on_flat_short_and_strong_reflection_cases(self):
        for delay, gain in ((64, 0.0), (16, 0.7), (64, 0.9)):
            with self.subTest(delay=delay, gain=gain):
                fit = fit_echo(*medley_capture(delay, gain, noise=0.2))
                self.assertEqual(fit.delay, 0 if gain == 0 else delay)
                self.assertEqual(fit.shortener(CP), ((0, 1.0),))


if __name__ == "__main__":
    unittest.main()
