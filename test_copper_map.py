import csv
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET

import copper
from tools import copper_diag as diag, copper_map as mapping, copper_trace as trace


def line(net):
    return copper.Line(net, diag.FS, taps=2048, noise=-140, seed=7)


def sweep(net):
    return diag.measure(diag.capture(line(net).push, seed=4))


class Mapping(unittest.TestCase):
    def test_forward_equations(self):
        # Independent ABCD cascade versus the matched reflection-series model.
        for net, first, last, params in [
                (copper.Network([copper.Cable(710, 24), copper.Cable(250, 26)]), 24, 26, (710, 250)),
                (mapping.pair(800, 26, [(200, 60), (300, 90)]), 26, 26, (200, 500, 100, 60, 90))]:
            for f in (34500, 150000, 625000, 966000):
                s = net.ports(f)
                reading = diag.Reading(f, s.s11, s.s21, s.s22, 0, -140, -140)
                row, = mapping._rows([reading], first, last)
                for predicted, actual in zip(mapping._predict(row, params), row[3:]):
                    self.assertAlmostEqual(predicted, actual, places=12)

    def test_two_taps(self):
        net = mapping.pair(2000, 24, [(386, 37), (1634, 110)])
        readings = sweep(net)
        for rev in (False, True):
            if rev:
                readings = [replace(m, left=m.right, right=m.left) for m in readings]
            result = mapping.diagnose(readings)
            self.assertTrue(result.accepted, result)
            self.assertEqual(result.gauges, (24, 24, 24))
            expected = (386, 1248, 366, 37, 110) if not rev else (366, 1248, 386, 110, 37)
            for got, target in zip(result.sections+result.taps, expected):
                self.assertAlmostEqual(got, target, delta=1)

    def test_gauge_splice(self):
        for g, h in ((26, 24), (24, 26)):
            readings = sweep(copper.Network([copper.Cable(542, g), copper.Cable(1258, h)]))
            result = mapping.diagnose(readings)
            self.assertTrue(result.accepted, result)
            self.assertEqual(result.gauges, (g, h))
            self.assertAlmostEqual(result.sections[0], 542, delta=2)
            self.assertAlmostEqual(result.length, 1800, delta=1)

    def test_prefer_simple(self):
        result = mapping.diagnose(sweep(mapping.pair(1500, 26, [(500, 75)])))
        self.assertTrue(result.accepted)
        self.assertEqual(result.kind, 'tap')

    def test_reject_phone(self):
        result = mapping.diagnose(sweep(copper.home(1500, off_hook=True)))
        self.assertFalse(result.accepted)

    def test_validation_does_not_select_model(self):
        readings = sweep(mapping.pair(1300, 26, [(300, 75), (1000, 120)]))
        for i in range(1, len(readings), 2):
            readings[i] = replace(readings[i], through=-readings[i].through)
        fit = mapping.diagnose(readings)
        self.assertLess(fit.error, .01)
        self.assertGreater(fit.check, 1)
        self.assertFalse(fit.accepted)


class Reflectogram(unittest.TestCase):
    def test_open_and_short(self):
        pair = copper.Network([copper.Cable(300)])
        for load, sign in ((None, -1), (copper.Load(), 1)):
            result = trace.trace(line(copper.Terminated(pair, load)).push, 26)
            peak = max(range(40), key=lambda i: abs(result.corrected[i]))
            self.assertIn(peak, (7, 8))
            self.assertGreater(sign*result.corrected[peak], .2)

    def test_export(self):
        wire = line(mapping.pair(1300, 26, [(300, 75), (1000, 120)]))
        c = trace.trace(wire.push, 26)
        r = trace.trace(wire.push, 26, remote=True)
        self.assertLess(c.corrected[7], -.09)
        self.assertGreater(c.corrected[9], .09)
        self.assertGreater(r.corrected[10], .06)
        with tempfile.TemporaryDirectory() as folder:
            svg, data = Path(folder)/'pulse.svg', Path(folder)/'pulse.csv'
            trace.save_svg(svg, c, r)
            trace.save_csv(data, c, r)
            self.assertEqual(len(ET.parse(svg).findall('.//{*}polyline')), 2)
            with data.open() as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(len(rows), diag.N+1)
            self.assertEqual(float(rows[8][2]), c.corrected[7])


if __name__ == '__main__':
    unittest.main()
