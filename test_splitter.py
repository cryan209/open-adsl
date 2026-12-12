"""Reference line interface (G.992.1 A.4) and POTS splitters (Annex E)."""
import math
import unittest

import splitter as s


def failures(checks):
    return [(name, round(value, 3)) for name, value, *_ in
            [c for c in checks if s.margin(c) < 0]]


class CircuitTest(unittest.TestCase):
    def test_transfer_of_a_through_connection_is_the_divider(self):
        self.assertAlmostEqual(s.transfer((1, 0, 0, 1), 100.0, 100.0), 0.5)
        self.assertAlmostEqual(s.transfer((1, 0, 0, 1), 100.0, math.inf), 1.0)

    def test_series_resistor_chain(self):
        m = s.chain(s.series(50.0), s.series(50.0))
        self.assertAlmostEqual(s.input_impedance(m, 100.0), 200.0)
        self.assertAlmostEqual(s.transfer(m, 0.0, 100.0), 0.5)

    def test_shunt_and_parallel(self):
        self.assertAlmostEqual(s.input_impedance(s.shunt(1 / 100.0), 100.0), 50.0)
        self.assertAlmostEqual(s.parallel(100.0, 100.0, math.inf), 50.0)
        self.assertEqual(s.parallel(100.0, 0.0), 0)

    def test_nodal_divider(self):
        net = s.Network()
        a, b = net.node(), net.node()
        net.add(a, b, 100.0)
        net.add(b, 0, 100.0)
        v = net.voltages({a: 1.0})
        self.assertAlmostEqual(abs(v[a]), 200.0, places=3)
        self.assertAlmostEqual(abs(v[b]), 100.0, places=3)

    def test_balance_falls_with_leg_mismatch(self):
        balanced = s.longitudinal_balance_db(s.ZHP_R.attach, 300e3)
        unbalanced = s.longitudinal_balance_db(s.mismatched(s.ZHP_R).attach, 300e3)
        self.assertGreater(balanced, 150)
        self.assertLess(unbalanced, 80)
        worse = s.longitudinal_balance_db(
            s.mismatched(s.ZHP_R, stray=(10e-12, 60e-12)).attach, 300e3)
        self.assertLess(worse, unbalanced)


class A4Test(unittest.TestCase):
    def test_reference_interfaces_meet_a4(self):
        for atu, kind in ((s.ZHP_R, "ATU-R"), (s.ZHP_C, "ATU-C external splitter")):
            with self.subTest(kind):
                self.assertEqual(failures(s.a4_checks(atu, kind)), [])

    def test_integrated_splitter_meets_a4_balance(self):
        checks = s.a4_checks(s.ZHP_R, "ATU-R", splitter=s.E2_REMOTE)
        self.assertEqual(failures(checks), [])

    def test_reactance_window(self):
        # 27 nF is about 1.47 kΩ at 4 kHz: inside the ATU-R window (A.4.2.1),
        # too high for an ATU-C used with an external splitter.
        self.assertEqual(failures(s.a4_checks(s.ZHP_R, "ATU-R")), [])
        bad = failures(s.a4_checks(s.ZHP_R, "ATU-C external splitter"))
        self.assertTrue(any("4 kHz" in name for name, _ in bad))

    def test_low_insulation_fails_dc_resistance(self):
        leaky = s.AtuInterface(leakage=1e6)
        self.assertIn("A.4.1 DC resistance (MΩ)", [n for n, _ in failures(s.a4_checks(leaky, "ATU-R"))])


class E2Test(unittest.TestCase):
    def test_reference_splitters_meet_every_e2_requirement(self):
        for end, sp in (("R", s.E2_REMOTE), ("CO", s.E2_CO)):
            with self.subTest(end):
                checks = s.e2_checks(end, sp)
                self.assertGreater(len(checks), 400)
                self.assertEqual(failures(checks), [])

    def test_capacitance_window(self):
        self.assertTrue(20 <= s.capacitance_25hz(s.E2_REMOTE) * 1e9 <= 115)
        heavy = s.Splitter(sections=((10e-3, 0, 150e-9), (5e-3, 0, 0)))
        self.assertIn("E.2.3.3.1 capacitance (nF)", [n for n, _ in failures(s.e2_checks("R", heavy))])

    def test_weak_filter_fails_adsl_band_attenuation(self):
        weak = s.Splitter(sections=((1e-3, 0, 20e-9), (1e-3, 0, 0)))
        bad = [n for n, _ in failures(s.e2_checks("R", weak))]
        self.assertTrue(any(n.startswith("E.2.4.1") for n in bad))

    def test_balance_limit_line(self):
        self.assertEqual(s.balance_limit_db(500), 58.0)
        self.assertAlmostEqual(s.balance_limit_db(3000), 53.0)

    def test_insertion_loss_grows_with_splitter_resistance(self):
        lossy = s.Splitter(sections=s.E2_REMOTE.sections, r_dc=40.0)
        loop = s.LONG_LOOPS[0]
        self.assertGreater(s.insertion_loss_1004("R", lossy, loop),
                           s.insertion_loss_1004("R", s.E2_REMOTE, loop))
        self.assertIn("E.2.2 DC resistance", [n for n, _ in failures(s.e2_checks("R", lossy))])


class ToleranceTest(unittest.TestCase):
    """Random builds with every component off by up to ±2 %."""

    def test_e2_remote(self):
        self.assertEqual(s.tolerance_yield(s.E2_REMOTE, lambda sp: s.e2_checks("R", sp)), 1.0)

    def test_e2_co(self):
        """The CO design is tight: all builds at ±1 %, most at ±2 %."""
        checks = lambda sp: s.e2_checks("CO", sp)
        self.assertEqual(s.tolerance_yield(s.E2_CO, checks, tolerance=0.01), 1.0)
        self.assertGreaterEqual(s.tolerance_yield(s.E2_CO, checks), 0.85)

    def test_e1(self):
        self.assertEqual(s.tolerance_yield(
            s.E1_SPLITTER, lambda sp: s.e1_checks(sp, s.ZHP_R) + s.e1_design_checks(sp, s.ZHP_R)), 1.0)


class E1Test(unittest.TestCase):
    def test_return_loss_mask(self):
        self.assertEqual(s.return_loss_mask_db(300), 14.0)
        self.assertEqual(s.return_loss_mask_db(1000), 18.0)
        self.assertAlmostEqual(s.return_loss_mask_db(3400), 14.0)

    def test_reference_splitter_meets_e1(self):
        checks = s.e1_checks(s.E1_SPLITTER, s.ZHP_R) + s.e1_design_checks(s.E1_SPLITTER, s.ZHP_R)
        self.assertEqual(failures(checks), [])


if __name__ == "__main__":
    unittest.main()


class SignatureTest(unittest.TestCase):
    def test_co_blocks_normal_battery_and_conducts_reversed(self):
        co = s.SIGNATURES["CO"]
        self.assertEqual(co.dc_current(-60), 0.0)
        self.assertEqual(co.dc_current(30), 0.0)
        self.assertAlmostEqual(co.dc_current(45) * 1e6, (45 - 36.6) / 110e3 * 1e6)

    def test_remote_blocks_dc_and_clamps_ac(self):
        r = s.SIGNATURES["R"]
        self.assertEqual(r.dc_current(60), 0.0)
        self.assertEqual(r.peak_current(5, 20), 0.0)
        # A very large series C drops no voltage: the clamp and 33 kΩ alone.
        stiff = s.replace(r, capacitance=1.0)
        self.assertAlmostEqual(stiff.peak_current(50, 20) * 1e6, (50 - 7.4) / 33e3 * 1e6, places=1)
        self.assertLess(r.peak_current(50, 20), stiff.peak_current(50, 20))

    def test_four_tone_peak(self):
        rms = math.sqrt(10 ** -0.9 / 1000 * 900)
        self.assertAlmostEqual(s.four_tone_peak(), 4 * rms / 2 * math.sqrt(2))

    def test_reference_signatures_stay_off_in_normal_working(self):
        for end, splitter in (("CO", s.E2_CO), ("R", s.E2_REMOTE)):
            with self.subTest(end=end):
                self.assertEqual(failures(s.signature_checks(end, splitter)), [])

    def test_bounds_cover_the_tolerance_box(self):
        low, high = s.signature_bounds("CO", lambda sig: sig.dc_current(45))
        self.assertAlmostEqual(low, (45 - 39.6 - 0.75) / 111.1e3)
        self.assertAlmostEqual(high, (45 - 32.4 - 0.45) / 108.9e3)
