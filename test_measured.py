"""Checking built A.4 interfaces and Annex E splitters from measurements."""
import contextlib
import io
import json
import math
import os
import tempfile
import unittest
from dataclasses import replace

import measured as m
import splitter as s

# A 50 Ω series resistor in a 50 Ω system: S11 = S22 = 1/3, S21 = S12 = 2/3,
# so ABCD = (1, 50, 0, 1). Written by hand in three formats and units.
SERIES_50 = {
    "RI": "! series 50 ohm\n# KHZ S RI R 50\n1 0.333333333333 0 0.666666666667 0 "
          "0.666666666667 0 0.333333333333 0\n2 0.333333333333 0 0.666666666667 0 "
          "0.666666666667 0 0.333333333333 0\n",
    "MA": "# MHZ S MA R 50\n0.001 0.333333333333 0 0.666666666667 0 0.666666666667 0 "
          "0.333333333333 0\n0.002 0.333333333333 0 0.666666666667 0 0.666666666667 0 "
          "0.333333333333 0\n",
    "DB": "# HZ S DB R 50\n1000 -9.54242509 0 -3.52182518 0 -3.52182518 0 -9.54242509 0\n"
          "2000 -9.54242509 0 -3.52182518 0 -3.52182518 0 -9.54242509 0\n",
}
# 100 Ω in a 50 Ω system: S11 = 1/3. A 100 Ω load in a 100 Ω system: S11 = 0.
SHUNT_100 = "# HZ S MA R 50\n100 0.333333333333 0\n200 0.333333333333 180\n"

VOICE = [150 + 10 * i for i in range(396)]                         # 150-4100 Hz.
HIGH = [4100 * (1200e3 / 4100) ** (i / 600) for i in range(1, 601)]  # To 1.2 MHz.
SWEEP_HZ = VOICE + HIGH


def sweep_of_splitter(device, z0=100.0):
    text = m.format_touchstone(SWEEP_HZ, [m.abcd_to_s(device.lpf(f), z0) for f in SWEEP_HZ], z0)
    return m.Sweep(*m.parse_touchstone(text, 2))


def sweep_of_interface(atu, z0=100.0):
    text = m.format_touchstone(SWEEP_HZ, [m.z_to_s(atu.impedance(f), z0) for f in SWEEP_HZ], z0)
    return m.Sweep(*m.parse_touchstone(text, 1))


def as_measured(end, device):
    """The model's metallic sweep, meter readings and balance readings."""
    return m.MeasuredSplitter(
        sweep_of_splitter(device), device.dc_resistance(),
        capacitance_f=s.capacitance_25hz(device), ground_capacitance_f=device.stray_to_ground(),
        balance={f: s.splitter_balance_db(end, device, f) for f in (200, 500, 1000, 2000, 3000)},
        blocking=device.blocking)


def agree(test, model_checks, measured_checks, delay_tol=3e-6, db_tol=0.05):
    test.assertEqual([c[0] for c in model_checks], [c[0] for c in measured_checks])
    for (name, a, *_), (_, b, *_) in zip(model_checks, measured_checks):
        if math.isinf(a):
            test.assertEqual(a, b, name)
        else:
            tol = delay_tol if "delay" in name else max(db_tol, abs(a) * 1e-3)
            test.assertAlmostEqual(a, b, delta=tol, msg=name)


class TouchstoneTest(unittest.TestCase):
    def test_hand_written_series_resistor(self):
        for fmt, text in SERIES_50.items():
            with self.subTest(fmt):
                freqs, mats, z0 = m.parse_touchstone(text, 2)
                self.assertEqual((freqs, z0), ([1000.0, 2000.0], 50.0))
                a, b, c, d = m.s_to_abcd(mats[1], z0)
                for got, want in ((a, 1), (b, 50), (c, 0), (d, 1)):
                    self.assertAlmostEqual(abs(got - want), 0, places=6)

    def test_one_port(self):
        sweep = m.Sweep(*m.parse_touchstone(SHUNT_100, 1))
        iface = m.MeasuredInterface(sweep, 1e10)
        self.assertAlmostEqual(abs(iface.impedance(100) - 100), 0, places=6)
        self.assertAlmostEqual(abs(iface.impedance(200) - 25), 0, places=6)   # S11 = -1/3.

    def test_writer_round_trips_through_the_reader(self):
        mats = [m.abcd_to_s(s.E2_REMOTE.lpf(f), 100.0) for f in (300, 3000, 300e3)]
        freqs, back, z0 = m.parse_touchstone(m.format_touchstone((300, 3000, 300e3), mats, 100.0), 2)
        for f, mat in zip(freqs, back):
            for x, y in zip(m.s_to_abcd(mat, z0), s.E2_REMOTE.lpf(f)):
                self.assertAlmostEqual(abs(x - y) / max(abs(y), 1e-9), 0, places=8)

    def test_rejects_other_parameters_and_ragged_data(self):
        with self.assertRaises(ValueError):
            m.parse_touchstone("# HZ Z MA R 50\n1 1 0\n", 1)
        with self.assertRaises(ValueError):
            m.parse_touchstone("# HZ S MA R 50\n1 1 0 1\n", 1)
        with self.assertRaises(ValueError):
            m.parse_touchstone("# HZ S MA R 50\n2 1 0\n1 1 0\n", 1)

    def test_no_extrapolation(self):
        sweep = m.Sweep(*m.parse_touchstone(SERIES_50["RI"], 2), name="lpf.s2p")
        with self.assertRaisesRegex(ValueError, r"lpf.s2p: 500 Hz is outside"):
            sweep.s(500)
        with self.assertRaisesRegex(ValueError, r"no reading covers 100 Hz"):
            m.table_value({200: 60, 3000: 55}, 100, "balance")
        self.assertAlmostEqual(m.table_value({200: 60, 3000: 55}, 3000, "b"), 55)
        self.assertAlmostEqual(m.table_value({100: 60, 10000: 40}, 1000, "b"), 50)


class MeasuredSplitterTest(unittest.TestCase):
    def test_e2_measurements_of_the_reference_splitters_agree_with_the_models(self):
        for end, device in (("R", s.E2_REMOTE), ("CO", s.E2_CO)):
            with self.subTest(end):
                agree(self, s.e2_checks(end, device), s.e2_checks(end, as_measured(end, device)))

    def test_e2_failure_shows_up_in_the_measurement(self):
        # Ten times the winding resistance: the 1004 Hz insertion loss of
        # E.2.3.1.2 fails in the model and in the measurement alike.
        lossy = replace(s.E2_REMOTE, r_dc=20.0)
        bad = [c[0] for c in s.e2_checks("R", as_measured("R", lossy)) if s.margin(c) < 0]
        self.assertIn("E.2.3.1.2 insertion loss long T#7", bad)
        self.assertIn("E.2.2 DC resistance", bad)
        self.assertEqual(bad, [c[0] for c in s.e2_checks("R", lossy) if s.margin(c) < 0])

    def test_e1_measurement_agrees_with_the_model(self):
        device = s.E1_SPLITTER

        def lcl(f):
            def attach(net, tip, ring, freq):
                device.attach(net, tip, ring, freq, pots_load=600.0, atu=s.ZHP_R)
            return s.longitudinal_balance_db(attach, f)
        meas = m.MeasuredSplitter(sweep_of_splitter(device), device.dc_resistance(),
                                  lcl={f: lcl(f) for f in (15, 50, 600, 3400)},
                                  isolation_earth_mohm=math.inf)
        agree(self, s.e1_checks(device, s.ZHP_R), s.e1_checks(meas, s.ZHP_R))

    def test_missing_reading_is_named(self):
        meas = m.MeasuredSplitter(sweep_of_splitter(s.E2_REMOTE), 8.0)
        with self.assertRaisesRegex(ValueError, "capacitance at 25 Hz"):
            s.e2_checks("R", meas)


class MeasuredInterfaceTest(unittest.TestCase):
    def test_a4_measurement_agrees_with_the_model(self):
        for atu, kind in ((s.ZHP_R, "ATU-R"), (s.ZHP_C, "ATU-C external splitter")):
            with self.subTest(kind):
                worst = s.mismatched(atu)
                meas = m.MeasuredInterface(
                    sweep_of_interface(atu), atu.dc_resistance(),
                    balance={f: s.longitudinal_balance_db(worst.attach, f) for f in s.A4_BALANCE_HZ})
                agree(self, s.a4_checks(atu, kind), s.a4_checks(meas, kind))

    def test_wrong_capacitor_fails_the_reactance_window(self):
        big = replace(s.ZHP_R, c_tip=0.2e-6, c_ring=0.2e-6)    # 100 nF: about 400 Ω at 4 kHz.
        meas = m.MeasuredInterface(sweep_of_interface(big), big.dc_resistance(),
                                   balance={f: 60.0 for f in s.A4_BALANCE_HZ})
        bad = [c[0] for c in s.a4_checks(meas, "ATU-R") if s.margin(c) < 0]
        self.assertEqual(bad, ["A.4.2.1 |Im Z| at 4 kHz, ATU-R"])


class ManifestTest(unittest.TestCase):
    def test_nan_cannot_pass_either_limit(self):
        text, failed = m.report("bench", [("min", math.nan, 1, None),
                                          ("max", math.nan, None, 2)])
        self.assertEqual(failed, 2)
        self.assertEqual(text.count("FAIL"), 2)
        self.assertIn("0 of 2 checks met", text)

    def test_invalid_sweep(self):
        for data in ("# Hz S RI R 0", "# Hz S RI R", "nan 0 0", "10 nan 0"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                m.parse_touchstone(data + "\n100 0 0", 1)

    def test_invalid_balance_table(self):
        for table in ([42], {}, {100: math.nan}, {0: 42}, {"100": 42, "100.0": 55}):
            with self.subTest(table=table), self.assertRaisesRegex(ValueError, "balance"):
                m.table_value(table, 100, "balance")

    def test_invalid_meter_reading_is_an_input_error(self):
        with tempfile.NamedTemporaryFile(mode="w") as fh:
            fh.write('{"check":"A.4","dc_resistance_ohm":1e999}')
            fh.flush()
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(m.main([fh.name]), 2)
            self.assertIn("dc_resistance_ohm", err.getvalue())

    def test_manifest_runs_and_exit_status_follows_the_checks(self):
        atu = s.ZHP_R
        text = m.format_touchstone(SWEEP_HZ, [m.z_to_s(atu.impedance(f), 50.0) for f in SWEEP_HZ])
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "atu.s1p"), "w") as fh:
                fh.write(text)
            manifest = {"check": "A.4", "role": "ATU-R", "interface": "atu.s1p",
                        "dc_resistance_ohm": 1e11,
                        "balance_db": {str(int(f)): 55 for f in s.A4_BALANCE_HZ}}
            path = os.path.join(d, "a4.json")
            for balance, status in ((55, 0), (35, 1)):
                manifest["balance_db"] = {str(int(f)): balance for f in s.A4_BALANCE_HZ}
                with open(path, "w") as fh:
                    json.dump(manifest, fh)
                with self.subTest(balance=balance):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(m.main([path]), status)
                    self.assertIn(f"{9 if status == 0 else 3} of 9 checks met", out.getvalue())


if __name__ == "__main__":
    unittest.main()
