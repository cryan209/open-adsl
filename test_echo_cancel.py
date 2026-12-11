"""Overlapped spectrum with echo cancelling (G.992.1 10.1.2, 10.4.7, 10.5.4, 10.6.4, 10.7.6)."""
import random
import unittest

import echo_cancel

ECHO = ((1, 0.3), (2, -0.15), (4, 0.06))


class HybridTests(unittest.TestCase):
    def test_echo_follows_transmit_history(self):
        h = echo_cancel.Hybrid(((2, 0.5),))
        h.record(10, [1.0, 2.0, 3.0])
        self.assertEqual(h.add_echo(10, [0.0] * 5), [0.0, 0.0, 0.5, 1.0, 1.5])
        h.record(20, [4.0])                         # A gap is silence.
        self.assertEqual(h.history(12, 9), [3.0] + [0.0] * 7 + [4.0])

    def test_canceller_learns_the_echo_from_a_wideband_signal(self):
        rng = random.Random(3)
        h = echo_cancel.Hybrid(ECHO)
        h.record(0, [rng.gauss(0, 1) for _ in range(6000)])
        received = h.add_echo(1000, [rng.gauss(0, 0.001) for _ in range(4096)])
        c = echo_cancel.Canceller().fit(h, 1000, received)
        taps = dict(c.coefficients)
        for delay, gain in ECHO:
            self.assertAlmostEqual(taps[delay], gain, places=2)
        self.assertLess(c.residual_db, -40)
        later = h.add_echo(5200, [0.0] * 512)
        residual = c.cancel(h, 5200, later)
        self.assertLess(max(abs(v) for v in residual), 0.01 * max(abs(v) for v in later))


class OverlappedSpectrumTests(unittest.TestCase):
    """A bench hybrid echoes each ATU's own signal into its receiver."""

    @classmethod
    def setUpClass(cls):
        from gdmt_init import Profile, initialize
        cls.overlap = initialize(noise=0.005, profile=Profile(
            showtime_superframes=3, hybrid_echo=ECHO,
            c_echo_canceller=True, r_echo_canceller=True))
        cls.fdm = initialize(noise=0.005, profile=Profile(
            showtime_superframes=1, hybrid_echo=ECHO))

    def test_downstream_uses_the_upstream_band(self):
        r = self.overlap
        self.assertTrue(r.showtime)
        loaded = [k for k, e in enumerate(r.down_table[0], 1) if e.bits]
        self.assertEqual(min(loaded), 7)
        self.assertEqual(r.down_table[0], r.down_table[1])
        self.assertGreater(r.rates["down_bmax"], self.fdm.rates["down_bmax"])

    def test_cancellers_train_in_their_own_ect(self):
        lines = [text for _, text in self.overlap.trace if "echo canceller" in text]
        self.assertEqual([t.split(" (")[0] for t in lines],
                         ["trained echo canceller in C-ECT", "trained echo canceller in R-ECT"])

    def test_echo_without_cancelling_costs_upstream_capacity(self):
        """FDM alone leaves the downstream echo's leakage on upstream tones."""
        self.assertLess(self.fdm.rates["up_bmax"], self.overlap.rates["up_bmax"])

    def test_showtime_is_clean_and_within_the_masks(self):
        r = self.overlap
        for counts in (r.downstream, r.upstream):
            self.assertEqual(counts["crc_errors"], 0)
            self.assertEqual(counts["cell_state"], "SYNC")
        for side in "CR":
            self.assertEqual(r.transmit[side]["violations"], [], side)


if __name__ == "__main__":
    unittest.main()
