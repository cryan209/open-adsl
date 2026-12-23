import cmath
import math
import unittest

import copper
import metallic
import mixed_pair as mixed
from tools import common_mode as lab


def fixture(fault, left=2900, right=100):
    return mixed.Circuit(copper.Cable(left), fault, copper.Cable(right))


class Modes(unittest.TestCase):
    def test_balanced_reduces_to_differential(self):
        circuit = fixture(metallic.Joint(5, 5))
        normal = circuit.meter().differential()
        for f in (0, 1000, 160000, 621000):
            self.assertEqual(circuit.conversion(f), mixed.Conversion(0, 0, 0, 0))
            for attr in ('s11', 's21', 's22'):
                self.assertAlmostEqual(getattr(circuit.ports(f), attr), getattr(normal.ports(f), attr))

    def test_conductor_swap(self):
        for tip, ring in ((metallic.Joint(10), metallic.Joint(0, 10)),
                          (metallic.Contact('tip', 1000), metallic.Contact('ring', 1000))):
            a, b = fixture(tip), fixture(ring)
            self.assertEqual(a.ports(623000), b.ports(623000))
            for attr in ('s11', 's21', 's12', 's22'):
                self.assertAlmostEqual(getattr(a.conversion(623000), attr),
                                       -getattr(b.conversion(623000), attr))

    def test_exact_dc_voltage_divider(self):
        # Zero cable, 2 V source through 50 ohms per leg into 50 at far end.
        joint = fixture(metallic.Joint(10), 0, 0)
        self.assertAlmostEqual(joint.conversion(0).s21, 100/110-1)
        self.assertAlmostEqual(joint.conversion(0).s11, 1-100/110)
        contact = fixture(metallic.Contact('tip', 50), 0, 0)
        self.assertAlmostEqual(contact.conversion(0).s21, 2/3-1)

    def test_against_nodal_meter(self):
        for fault in (metallic.Joint(10), metallic.Contact('tip', 200)):
            for left, right in ((1600, 130), (130, 1600)):
                circuit = fixture(fault, left, right)
                # Terminate the distant end of the independent pi ladder
                # with the same 50 ohms per conductor as the wave instrument.
                meter = metallic.Pair([circuit.left, fault, circuit.right,
                                       metallic.Contact('tip', 50), metallic.Contact('ring', 50)])
                for f in (0, 50, 1000, 3400):
                    tip, ring = meter.read(f, (2, 2), 50)
                    self.assertLess(abs((tip-ring)/circuit.conversion(f).s11-1), .001)
                    tip, ring = meter.read(f, (1, -1), 50)
                    self.assertLess(abs((tip-ring)-1-circuit.ports(f).s11), .001)

    def test_pcm_four_paths(self):
        for fault in (metallic.Joint(10), metallic.Contact('ring', 200)):
            circuit = fixture(fault, 700, 90)
            f = 144*lab.GRID
            truth = circuit.conversion(f)
            n = 4096
            wave = [math.cos(math.tau*f*i/lab.FS) for i in range(n)]
            zeros = [0.]*n
            for common, expected in [({'common_c': wave}, (truth.s11, truth.s21)),
                                     ({'common_r': wave}, (truth.s12, truth.s22))]:
                wire = mixed.Line(circuit, lab.FS)
                measured = wire.push(zeros, zeros, **common)
                for x, target in zip(measured, expected):
                    z = sum(x[i]*cmath.exp(-1j*math.tau*f*(i-wire.delay)/lab.FS)
                            for i in range(n//2, n))*4/n
                    self.assertLess(abs(z/target-1), .002)

    def test_switch_and_partition(self):
        sequence = [math.cos(.85*i) for i in range(2048)]
        def run(chunk):
            line = mixed.Line(fixture(metallic.Joint(5, 5)), lab.FS, taps=256)
            line.switch(511, fixture(metallic.Joint(10)), fade=77)
            out = []
            for i in range(0, len(sequence), chunk):
                x = sequence[i:i+chunk]
                z = [0.]*len(x)
                out.extend(line.push(z, z, common_r=x)[1])
            return out
        a, b = run(2048), run(93)
        self.assertEqual(max(map(abs, a[:511])), 0)
        self.assertGreater(max(map(abs, a[700:])), .01)
        self.assertLess(max(abs(x-y) for x, y in zip(a, b)), 1e-10)

    def test_invalid(self):
        with self.assertRaises(ValueError):
            fixture(metallic.Contact('tip', 1000, dc=5))
        w = mixed.Line(fixture(metallic.Joint()), lab.FS)
        with self.assertRaises(ValueError):
            w.push([0], [0], common_r=[])
        self.assertEqual(w.at, 0)


class Radio(unittest.TestCase):
    def test_equal_resistance_unequal_pickup(self):
        split, tip = fixture(metallic.Joint(5, 5)), fixture(metallic.Joint(10))
        self.assertLess(abs(split.loss_db(623000)-tip.loss_db(623000)), .01)
        clean, dirty = lab.trial(split, predict_tone=True), lab.trial(tip, predict_tone=True)
        self.assertIsNone(clean.prediction)
        self.assertAlmostEqual(dirty.prediction.hz, 623000, delta=.25)
        self.assertEqual(dirty.cancelled.errors, 0)
        self.assertTrue(dirty.cancelled.intact)
        self.assertEqual(clean.original.errors, 0)
        self.assertEqual(clean.excluded, ())
        self.assertGreater(dirty.rms_mv, 2)
        self.assertFalse(dirty.original.intact)
        self.assertIn(144, dirty.excluded)
        self.assertGreater(len(dirty.excluded), 10)
        self.assertTrue(dirty.adapted.intact)

    def test_prediction_requires_validation(self):
        signal = [math.cos(.7+math.tau*319435.5*i/lab.FS) for i in range(8704)]
        estimate = lab.predict(signal[:8192])
        self.assertAlmostEqual(estimate.hz, 319435.5, delta=.2)
        self.assertLess(max(abs(a-b) for a, b in zip(estimate.wave(512), signal[8192:])), .005)
        # Phase reversal in the withheld interval must not be extrapolated.
        self.assertIsNone(lab.predict(signal[:6144]+[-v for v in signal[6144:8192]]))
        self.assertIsNone(lab.predict([0.]*8192))

    def test_mains_is_not_broadband_interference(self):
        r = lab.trial(fixture(metallic.Contact('tip', 1000)), frequency=50, predict_tone=True)
        self.assertGreater(r.rms_mv, 3)
        self.assertEqual(r.original.errors, 0)
        self.assertEqual(r.excluded, ())
        self.assertIsNone(r.prediction)

    def test_grid_aligned(self):
        r = lab.trial(fixture(metallic.Joint(10)), frequency=621000)
        self.assertEqual(r.excluded, (144,))
        self.assertGreater(r.original.errors, 0)
        self.assertTrue(r.original.intact)
        self.assertEqual(r.adapted.errors, 0)

    def test_opposite_source(self):
        r = lab.trial(fixture(metallic.Joint(10)), end='C')
        self.assertLess(r.rms_mv, .06)
        self.assertEqual(r.original.errors, 0)
        self.assertEqual(r.excluded, ())


if __name__ == '__main__':
    unittest.main()
