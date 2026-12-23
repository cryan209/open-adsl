import math
import random
import unittest

from tools import radsl_stream as stream


class Timing(unittest.TestCase):
    def test_fractional_grid(self):
        wave = [math.sin(2*math.pi*i/8) for i in range(512)]
        for step in (1, .997, 1.004):
            got = stream.resample(wave, step)
            self.assertLess(max(abs(z-math.sin(math.pi*i*step/4)) for i, z in enumerate(got)), .0005)

    def test_no_reference(self):
        with self.assertRaises(stream.ClockLoss):
            stream.estimate([0.]*32768, 8)

    def test_refit(self):
        rng = random.Random(2)
        x = [rng.gauss(0, 1) for _ in range(4*stream.BLOCK)]
        far = [rng.gauss(0, .001) for _ in x]
        mixed = [far[i]+.25*z+(.17 if i < len(x)//2 else -.15)*x[i-4] for i, z in enumerate(x)]
        def mse(mode):
            y = stream.cancel(mixed, x, mode)
            return sum((a-b)**2 for a, b in zip(y, far))/len(x)
        self.assertLess(mse('adaptive'), 1e-8)
        self.assertGreater(mse('frozen'), .01)


class Simultaneous(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = stream.prepare(3000, rate=170000)

    def test_distinct_packets_and_drift(self):
        fs, down, up = self.record
        self.assertEqual(fs, 1360000)
        self.assertEqual(len(down.launch), len(up.launch))
        self.assertEqual(len({packet for packet, _ in down.reference+up.reference}), 3)
        for ppm in (-75, 40):
            results = stream.run(self.record, ppm)
            for r, expected, count in zip(results, (ppm, -ppm), (2, 1)):
                self.assertAlmostEqual(r.ppm, expected, delta=.6)
                self.assertGreater(r.suppression, 60)
                self.assertEqual(len(r.deliveries), count)
                self.assertTrue(all(d.intact for d in r.deliveries))

    def test_no_clock(self):
        for r in stream.run(self.record, track=False):
            self.assertTrue(r.deliveries)
            self.assertFalse(any(d.intact for d in r.deliveries))

    def test_changed_hybrid(self):
        fs, down, up = self.record
        failed = stream.receive(down, up, fs, 1/1.00004, mode='frozen')
        self.assertIsNone(failed.ppm)
        self.assertFalse(failed.deliveries)
        stable = stream.receive(down, up, fs, 1/1.00004, mode='frozen', change=False)
        self.assertEqual(sum(d.intact for d in stable.deliveries), 2)

    def test_band_separation(self):
        for r in stream.run(self.record, mode='off', filtered=True):
            self.assertAlmostEqual(r.suppression, 0, delta=.1)
            self.assertTrue(r.deliveries)
            self.assertTrue(all(d.intact for d in r.deliveries))
