"""Synthetic instrument inputs at E.2/E.4 boundaries."""
import json
import unittest

import measured


def fixture():
    return dict(check="E.4", end="CO", configuration="splitter", capacitance_nf=250,
                dc_resistance_ohm=40, isolation_mohm=10, ground_mohm=10,
                capacitance_to_ground_nf=.999, im2_rejection_db=57, im3_rejection_db=60,
                insertion_db={200: .8, 1000: .5, 3400: -.25, 4000: -.99},
                added_delay_us={200: -50, 600: 0, 3200: 200, 4000: 200},
                return_loss_db={200: 11, 1500: 11, 2000: 10, 3400: 9},
                balance_db={200: 58.1, 3400: 59},
                attenuation_db={25000: 66, 300000: 66, 1104000: 56},
                loading_db={25000: .3, 1104000: .34})


def report(m):
    return measured.report(*measured.load(json.loads(json.dumps(m))))


class ReadingTests(unittest.TestCase):
    def test_limits(self):
        for end in ("CO", "R"):
            text, errors = report(dict(fixture(), end=end))
            self.assertEqual(errors, 0, text)
            self.assertIn("19 of 19 checks met", text)
            self.assertIn("> 58", text)
            self.assertIn("< 0.35", text)

    def test_strict_limits_and_interior_failures(self):
        for table, hz, value in (("insertion_db", 500, 1.5), ("insertion_db", 4000, 2),
                                 ("added_delay_us", 300, 201), ("balance_db", 2500, 58),
                                 ("return_loss_db", 1000, 10.99), ("attenuation_db", 300000, 65),
                                 ("attenuation_db", 800000, 55), ("loading_db", 999999, .35)):
            m = fixture()
            m[table][hz] = value
            with self.subTest(table=table, hz=hz):
                text, errors = report(m)
                self.assertEqual(errors, 1, text)
        self.assertEqual(report(dict(fixture(), capacitance_to_ground_nf=1))[1], 1)

    def test_capacitance_configurations(self):
        self.assertEqual(report(dict(fixture(), configuration="integrated", capacitance_nf=285))[1], 0)
        modem = dict(check="E.4", end="R", configuration="modem", capacitance_nf=35)
        self.assertEqual(report(modem)[1], 0)
        self.assertEqual(report(dict(modem, capacitance_nf=35.1))[1], 1)

    def test_missing_reference_and_invalid_readings(self):
        m = fixture()
        del m["insertion_db"][1000]
        with self.assertRaisesRegex(ValueError, "1000 Hz"):
            report(m)
        m = fixture()
        m["balance_db"][201] = float("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            report(m)
        m = fixture()
        del m["attenuation_db"][300000]
        with self.assertRaisesRegex(ValueError, "300000 Hz"):
            report(m)

    def test_one_port_and_distortion(self):
        one = dict(check="E.2.3.2.2", calibration_db=71, voltage_vpp=3, bias_ma=25,
                   balance_db={200: 52.01, 3200: 54})
        self.assertEqual(report(one)[1], 0)
        one["balance_db"][501] = 52
        self.assertEqual(report(dict(one, calibration_db=70, voltage_vpp=3.1, bias_ma=24))[1], 4)
        self.assertEqual(report(dict(check="E.2.3.1.6", im2_rejection_db=57, im3_rejection_db=59))[1], 1)


if __name__ == "__main__":
    unittest.main()


class SignatureReadingTests(unittest.TestCase):
    CO = dict(check="E.2.1.7", end="CO", dc_ua={-60: 0, 30: 0.2, 45: 76, 60: 213})
    R = dict(check="E.2.1.7", end="R", dc_ua={-60: 0, 60: 0.1}, ac_hz=20,
             ac_peak_ua={5: 0, 50: 1175})

    def test_reference_readings_pass(self):
        for m in (self.CO, self.R):
            text, errors = report(m)
            self.assertEqual(errors, 0, text)

    def test_leakage_and_wrong_parts_fail(self):
        for key, volts, value in (("dc_ua", -60, 5), ("dc_ua", 45, 130), ("dc_ua", 45, 30)):
            m = json.loads(json.dumps(self.CO))
            m[key][str(volts)] = value
            with self.subTest(volts=volts, value=value):
                self.assertEqual(report(m)[1], 1)
        m = json.loads(json.dumps(self.R))
        m["ac_peak_ua"]["50"] = 1600     # Beyond even a shorted series capacitor (1330 µA).
        self.assertEqual(report(m)[1], 1)

    def test_readings_must_show_the_signature(self):
        for m in (dict(self.CO, dc_ua={-60: 0, 30: 0}), dict(self.R, ac_peak_ua={5: 0})):
            with self.assertRaises(ValueError):
                report(m)
        with self.assertRaises(ValueError):
            report(dict(self.CO, end="X"))
