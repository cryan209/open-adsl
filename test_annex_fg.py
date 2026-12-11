"""G.996.1 loops and noise, and the G.992.1 Annex F and G performance tests."""
import math
import os
import random
import unittest
from dataclasses import replace

import annex_fg
import bitloading
import g9961
from dmt import N, SYMBOL, spectrum

LONG = os.environ.get("OPEN_ADSL_LONG_TESTS") == "1"

# G.996.1 Table 2: insertion loss (dB) between 100 Ω at 70 °F.
TABLE_2_KHZ = (20, 40, 100, 200, 260, 300, 400, 500, 600, 780, 1100)
TABLE_2 = {
    "T#7": (29.8, 36.7, 45.2, 52.8, 57.3, 60.2, 67.7, 74.8, 81.7, 93.0, 110),
    "T#9": (27.6, 36.4, 52.5, 47.5, 55.7, 62.0, 60.3, 71.5, 72.2, 82.7, 96.2),
    "T#13": (26.6, 34.1, 47.9, 48.3, 55.7, 61.3, 62.2, 71.4, 74.1, 85.3, 100),
    "C#4": (17.6, 22.0, 29.6, 39.6, 40.1, 42.5, 49.2, 50.2, 53.8, 55.7, 70.7),
    "C#6": (20.0, 24.4, 30.1, 35.2, 38.2, 40.2, 45.1, 49.9, 54.4, 62.0, 73.6),
    "C#7": (17.3, 20.9, 26.8, 33.6, 37.8, 38.6, 43.1, 49.9, 57.9, 60.2, 72.7),
    "C#8": (19.2, 22.8, 27.7, 34.4, 38.3, 40.8, 46.9, 52.4, 57.4, 65.4, 77.8),
    "Mid-C": (13.3, 16.2, 20.0, 23.4, 25.4, 26.8, 30.1, 33.2, 36.3, 41.3, 49.1),
}


def dbm(fn, lo, hi):
    return g9961.w_to_dbm(g9961.integrate(fn, lo, hi, steps=4000))


class LoopTests(unittest.TestCase):
    def test_north_american_loops_match_table_2(self):
        for name, losses in TABLE_2.items():
            for khz, expected in zip(TABLE_2_KHZ, losses):
                got = g9961.LOOPS[name].loss_db(khz * 1000)
                # Table 2 shows no notch from C#7's 244 m tap at 200 kHz; the
                # two-port model does (its quarter wave is near 190 kHz).
                tolerance = 6.0 if (name, khz) == ("C#7", 200) else 2.0
                self.assertAlmostEqual(got, expected, delta=tolerance, msg=f"{name} {khz} kHz")

    def test_etsi_loop_1_lengths_match_tables_6_and_g1(self):
        for km, loss in ((2.55, 36), (3.6, 51), (4.3, 61), (2.8, 40), (3.5, 50), (1.4, 20),
                         (2.15, 30), (4.2, 60)):
            self.assertAlmostEqual(g9961.etsi1(km).loss_db(300e3), loss, delta=0.8)
        self.assertAlmostEqual(annex_fg.etsi1_for_loss(40).loss_db(300e3), 40, delta=0.01)
        self.assertEqual(g9961.etsi1(0).loss_db(300e3), 0.0)


class NoiseTests(unittest.TestCase):
    """Integrated powers published in G.996.1 clause 7."""

    def test_dsl_hdsl_t1(self):
        self.assertAlmostEqual(dbm(g9961.psd_dsl, 0, 3e6), 13.60, delta=0.1)
        self.assertAlmostEqual(dbm(lambda f: g9961.psd_dsl(f) * g9961.next_coupling(24, f),
                                   0, 3e6), -52.62, delta=0.3)
        self.assertAlmostEqual(dbm(lambda f: g9961.psd_hdsl(f) * g9961.next_coupling(10, f),
                                   0, 3e6), -46.3, delta=0.3)
        self.assertAlmostEqual(dbm(g9961.psd_t1, 0, 1.544e6), 14.1, delta=0.1)
        self.assertAlmostEqual(dbm(lambda f: g9961.psd_t1(f) * g9961.next_coupling(24, f),
                                   0, 1.544e6), -30.0, delta=0.3)

    def test_adsl(self):
        c6 = g9961.LOOPS["C#6"]
        self.assertAlmostEqual(dbm(g9961.psd_adsl_down, 0, 1.104e6), 18.99, delta=0.1)
        self.assertAlmostEqual(dbm(lambda f: g9961.psd_adsl_down(f)
                                   * g9961.fext_coupling(10, c6, f), 0, 1.104e6), -69.61, delta=0.3)
        self.assertAlmostEqual(dbm(lambda f: g9961.psd_adsl_down(f)
                                   * g9961.next_coupling(49, f), 0, 1.104e6), -25.4, delta=0.5)

    def test_etsi_models(self):
        a = dbm(lambda f: g9961.dbm_to_w(g9961._log_interp(g9961.ETSI_A, f)), 1e3, 1.5e6)
        b = dbm(lambda f: g9961.dbm_to_w(g9961._log_interp(g9961.ETSI_B, f)), 1e3, 1.5e6)
        self.assertAlmostEqual(a, -49.4, delta=0.5)
        self.assertAlmostEqual(b, -43.0, delta=0.5)
        self.assertEqual(g9961.euro_k_dbm(200e3), -94.0)
        self.assertEqual(g9961.euro_k_dbm(1.1e6), -140.0)
        self.assertEqual(len(g9961.Noise([("etsi-a", 0)]).tones), 10)

    def test_impulse_waveforms_and_errored_seconds(self):
        self.assertEqual((len(g9961.IMPULSE_1), len(g9961.IMPULSE_2)), (140, 480))
        self.assertEqual(max(map(abs, g9961.IMPULSE_2)), 46.7487)
        wave = g9961.impulse(2, 2.208e6, peak_mv=10)
        self.assertLess(max(map(abs, wave)), 11)
        self.assertAlmostEqual(g9961.errored_second_probability(40, 40),
                               0.0037 * 25 / 1600 + 0.0208 * 25 / 1600)
        self.assertEqual(g9961.errored_second_probability(80, 80), 0.0245 * 0.625 / 80)


class CodingGainTests(unittest.TestCase):
    def test_reed_solomon_gain(self):
        self.assertEqual(bitloading.rs_gain_db(255, 0), 0.0)
        g8, g16 = bitloading.rs_gain_db(255, 8), bitloading.rs_gain_db(255, 16)
        self.assertGreater(g16, g8)
        self.assertTrue(3.0 < g8 < g16 < 6.0)
        self.assertEqual(bitloading.coding(False, 4.0)["gap_db"], bitloading.GAP_DB - 4.0)


class AssessmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = {c.name: annex_fg.assess(c) for c in annex_fg.cases()}

    def test_every_table_row_is_a_case(self):
        names = list(self.results)
        self.assertEqual(sum(n.startswith("F cat I ") for n in names), 6)
        self.assertEqual(sum(n.startswith("F cat II ") for n in names), 7)
        self.assertEqual(sum(n.startswith("G.1 ") for n in names), 7)
        self.assertEqual(sum(n.startswith("G.2 ") for n in names), 7)

    def test_category_i_and_annex_g_pass(self):
        for name, a in self.results.items():
            if not name.startswith("F cat II"):
                self.assertTrue(a.ok, f"{name}: {a.margin}")

    def test_category_ii_upstream_short_on_c_loops(self):
        """640 kbit/s upstream under 10 overlapped ADSL NEXT disturbers."""
        for name, a in self.results.items():
            if name.startswith("F cat II"):
                short = name.split()[-1] in ("C#4", "C#6", "C#8")
                self.assertEqual(a.ok, not short, name)
                if short:
                    self.assertGreaterEqual(a.have["down"], a.need["down"])

    def test_fine_gains_do_not_close_category_ii(self):
        """The fine gains of 7.10/8.10 and A.2.4.3 never lose margin, but
        leave C#4, C#6 and C#8 upstream 1-3.1 dB under the 6 dB margin."""
        for name, a in self.results.items():
            for d in ("down", "up"):
                if a.margin[d] is not None:
                    self.assertGreaterEqual(a.fine_margin[d], a.margin[d], f"{name} {d}")
            if name.split()[-1] in ("C#4", "C#6", "C#8") and name.startswith("F cat II"):
                short = a.case.margin_db - a.fine_margin["up"]
                self.assertTrue(0.5 < short < 3.5, f"{name}: {a.fine_margin}")
                self.assertGreaterEqual(a.case.margin_db - a.margin["up"], 2.5, name)

    def test_delay_under_12_ms(self):
        for a in self.results.values():
            for latency in (a.option.down, a.option.up):
                self.assertLess(annex_fg.transfer_ms(latency), 12.0)


class LineNoiseTests(unittest.TestCase):
    def test_each_tone_sees_its_variance(self):
        from gdmt_init import Link
        link = Link(0, 1.0, 0.0, 3)
        variances = {10: 4e-4, 40: 1e-6, 200: 2.5e-5}
        link.set_line_noise(variances)
        link.write([0.0] * (60 * SYMBOL))
        sums = dict.fromkeys(variances, 0.0)
        rng = random.Random(1)
        for _ in range(60):
            block = link.read(SYMBOL)
            start = rng.randrange(SYMBOL - N + 1)     # Any window of the block.
            z = spectrum(block[start:start + N])
            for k in sums:
                sums[k] += abs(z[k]) ** 2 / 60
        for k, v in variances.items():
            self.assertAlmostEqual(math.log10(sums[k] / v), 0, delta=0.15)


class BenchRunTests(unittest.TestCase):
    """The bench trains on a case's line and lands near the analysis."""

    def test_category_i_c6(self):
        case = next(c for c in annex_fg.cases() if c.name == "F cat I C#6")
        run = annex_fg.run(case)
        self.assertEqual(run.problems, [])
        expected = annex_fg.assess(case).margin
        for d in ("down", "up"):
            self.assertAlmostEqual(run.result.rates[f"{d}_margin"], expected[d], delta=1.5)

    @unittest.skipUnless(LONG, "set OPEN_ADSL_LONG_TESTS=1")
    def test_every_case(self):
        for case in annex_fg.cases():
            run = annex_fg.run(case)
            self.assertEqual(not run.problems, annex_fg.assess(case).ok, case.name)

    def test_impulse_cases(self):
        """Tables F.7, F.8: their own loop lists, crosstalk 4 dB down (F.2.2)."""
        names = [c.name for c in annex_fg.impulse_cases()]
        self.assertEqual(len(names), 13)
        self.assertNotIn("F cat I C#8", names)
        self.assertIn("F cat II C#8", names)
        case = annex_fg.impulse_cases()[0]
        self.assertEqual(case.noise_level_db, -4.0)
        full = annex_fg.noise_dbm_per_hz(replace(case, noise_level_db=0.0).noise("R"), 100)
        self.assertAlmostEqual(annex_fg.noise_dbm_per_hz(case.noise("R"), 100), full - 4, places=6)
        self.assertEqual(annex_fg.impulse_option(case, deep=True).down.depth, 64)
        self.assertLessEqual(annex_fg.impulse_option(case, deep=False).down.depth, 64)

    @unittest.skipUnless(LONG, "set OPEN_ADSL_LONG_TESTS=1")
    def test_impulse_levels(self):
        """A small impulse passes; a large one errs within the 12 ms delay
        limit, but depth-64 interleaving corrects one hit symbol."""
        case = next(c for c in annex_fg.impulse_cases() if c.name == "F cat I C#6")
        self.assertEqual(annex_fg.impulse_trial(case, 2, 0.5, count=3, deep=False), (0.0, 0))
        self.assertEqual(annex_fg.impulse_trial(case, 2, 300, count=3, deep=False)[0], 1.0)
        self.assertEqual(annex_fg.impulse_trial(case, 2, 300, count=3, deep=True)[0], 0.0)


if __name__ == "__main__":
    unittest.main()
