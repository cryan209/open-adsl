import math
import unittest

import copper
import g9961
import metallic as m
from tools import metallic_lab as lab


class Metallic(unittest.TestCase):
    def test_dc_and_capacitance(self):
        for gauge in (24, 26, '0.4mm'):
            pair = m.Pair([copper.Cable(2100, gauge)])
            r, _, c, _ = g9961.primary(gauge, 0)
            report = m.test_pair(pair.read)
            self.assertAlmostEqual(report.loop, 2.1*r, places=5)
            self.assertAlmostEqual(report.farads, 2.1*c, delta=5e-12)
            for length in report.distances(gauge):
                self.assertAlmostEqual(length, 2100, delta=.1)
            self.assertTrue(all(math.isinf(x) for x in (report.insulation, report.tip, report.ring)))

    def test_extra_wire_vs_joint(self):
        plain, tap, joint = [m.test_pair(lab.fixture(kind).read) for kind in ('plain', 'tap', 'joint')]
        self.assertAlmostEqual(plain.loop, tap.loop)
        self.assertAlmostEqual(joint.loop-plain.loop, 40)
        self.assertAlmostEqual(tap.distances(26)[1]-plain.distances(26)[1], 75, delta=.1)
        self.assertAlmostEqual(joint.distances(26)[1], plain.distances(26)[1], delta=.1)
        self.assertGreater(plain.balance, 150)
        self.assertTrue(60 < joint.balance < 63)

    def test_differential_equivalence(self):
        # Check the LF discretization against the exact differential cascade,
        # including a loaded extension and reference POTS splitter.
        for filtered in (False, True):
            net = copper.home(1700, filtered=filtered, off_hook=True)
            pair = m.Pair(net.parts)
            for hz in (25, 1000, 3400):
                measured = m._metallic(m.admittance(pair.read, hz))
                reference = net.input_y(hz, copper.Load())
                self.assertLess(abs(measured/reference-1), .001)

    def test_separate_legs(self):
        for leg in ('tip', 'ring'):
            pair = lab.fixture(leg, at=700, value=12000)
            result = m.test_pair(pair.read)
            measured, other = (result.tip, result.ring) if leg == 'tip' else (result.ring, result.tip)
            self.assertAlmostEqual(measured, 12000+.7*286.176/2, places=3)
            self.assertTrue(math.isinf(other))
            self.assertTrue(math.isinf(result.insulation))
            with self.assertRaises(ValueError):
                pair.differential()

    def test_pair_leakage(self):
        report = m.test_pair(lab.fixture('bridge', at=1550, value=47000).read)
        self.assertAlmostEqual(report.insulation, 47000+1.55*286.176, places=3)
        self.assertTrue(math.isinf(report.tip) and math.isinf(report.ring))

    def test_foreign_interlock(self):
        for case, mains in [('dc', 50), ('ac', 50), ('ac', 60)]:
            pair = lab.fixture(case, mains=mains)
            calls = []

            def read(hz, drive, source):
                calls.append((hz, drive))
                return pair.read(hz, drive, source)

            result = m.test_pair(read, mains=mains)
            self.assertEqual(calls, [(0, (0, 0)), (mains, (0, 0))])
            self.assertTrue(result.foreign)
            self.assertIsNone(result.loop)
            with self.assertRaises(ValueError):
                result.distances(26)
            if case == 'dc':
                self.assertAlmostEqual(result.dc[1], -48*1e7/(1e7+20000+1.75*286.176/2), places=4)
            else:
                self.assertGreater(abs(result.ac[0]), 10)
                self.assertGreater(abs(result.ac[1]), 1)

    def test_balance_requires_earth_capacitance(self):
        parts = [copper.Cable(1000), m.Joint(40), copper.Cable(1000)]
        balanced = m.Pair([copper.Cable(1000), m.Joint(20, 20), copper.Cable(1000)])
        self.assertGreater(m.test_pair(balanced.read).balance, 150)
        self.assertGreater(m.test_pair(m.Pair(parts, earth_cap=0).read).balance, 150)
        self.assertLess(m.test_pair(m.Pair(parts).read).balance, 80)

    def test_invalid(self):
        for build in (lambda: m.Contact('other', 100), lambda: m.Contact('tip', 0),
                      lambda: m.Joint(-1), lambda: lab.fixture('tap', at=-5),
                      lambda: m.Pair([copper.Cable(1)], earth_cap=1e-6).read(25, (1, 1), 50)):
            with self.assertRaises(ValueError):
                build()


class Intermittent(unittest.TestCase):
    def test_hidden_in_dc(self):
        rows = lab.replay(lab.fixture('plain', 3500), lab.fixture('tap', 3500))
        self.assertEqual([s.delivery.intact for s in rows], [True, False, False, True, False, True])
        self.assertTrue(all(s.updated.intact for s in rows))
        self.assertTrue(all(abs(s.report.loop-rows[0].report.loop) < .001 for s in rows))

    def test_fault_below_bearer_rate(self):
        rows = lab.replay(lab.fixture('plain'), lab.fixture('bridge', value=.5), (True, False))
        self.assertIsNone(rows[0].updated)
        self.assertFalse(rows[0].delivery.intact)
        self.assertTrue(rows[1].updated.intact)
        self.assertEqual(rows[1].updated, rows[1].delivery)

    def test_visible_before_packet_loss(self):
        healthy = lab.fixture('plain', 3500)
        for ohms, intact in ((40, True), (100, False)):
            rows = lab.replay(healthy, lab.fixture('joint', 3500, value=ohms), (False, True, False))
            self.assertAlmostEqual(rows[1].report.loop-rows[0].report.loop, ohms)
            self.assertEqual([s.delivery.intact for s in rows], [True, intact, True])
            self.assertTrue(all(s.updated.intact for s in rows))


if __name__ == '__main__':
    unittest.main()
