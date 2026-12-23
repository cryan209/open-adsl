import math
import unittest
from dataclasses import replace

import copper
from tools import copper_diag as diag


def record(net, noise=-140, seed=1):
    line = copper.Line(net, diag.FS, taps=2048, delay=diag.DELAY, noise=noise, seed=seed)
    return diag.capture(line.push, seed)


class Diagnostics(unittest.TestCase):
    def test_pcm_calibration(self):
        net = diag.fixture(900, 24, 'tap', 160, 65)
        rows = diag.measure(record(net))
        for m in rows:
            expected = net.ports(m.hz)
            self.assertLess(abs(m.left-expected.s11), .001)
            self.assertLess(abs(m.right-expected.s22), .001)
            self.assertLess(abs(m.through-expected.s21), .001)
        for pos in ('quiet_c', 'quiet_r'):
            density = sum(10**(getattr(m, pos)/10) for m in rows)/len(rows)
            self.assertAlmostEqual(10*math.log10(density), -140, delta=.5)
        self.assertAlmostEqual(m.snr_db(-38, upstream=True), -38-m.loss_db-m.quiet_c)

    def test_hidden_fixture(self):
        for length, gauge, kind, pos, value in [(1733, 24, 'plain', 0, 0),
                                                 (1987, 26, 'joint', 384, 23),
                                                 (1123, 24, 'shunt', 888, 450),
                                                 (3000, 26, 'tap', 1457, 75),
                                                 (600, 24, 'tap', 575, 123)]:
            with self.subTest(kind=kind, length=length):
                samples = record(diag.fixture(length, gauge, kind, pos, value))
                guess = diag.diagnose(diag.measure(samples))
                self.assertTrue(guess.accepted, guess)
                self.assertEqual((guess.gauge, guess.kind), (gauge, kind))
                self.assertAlmostEqual(guess.length, length, delta=1)
                self.assertAlmostEqual(guess.position, pos, delta=1)
                self.assertAlmostEqual(guess.value, value, delta=max(1, value*.02))

    def test_reverse_ports(self):
        samples = record(diag.fixture(1217, 26, 'tap', 233, 65), seed=9)
        a, b, c, d = samples.received
        rev = replace(samples, received=(c, d, a, b), quiet=samples.quiet[::-1])
        guess = diag.diagnose(diag.measure(rev))
        self.assertTrue(guess.accepted)
        self.assertAlmostEqual(guess.position, 984, delta=1)

    def test_incompatible_wiring(self):
        for net in (copper.home(1500, off_hook=True),
                    copper.Network([copper.Cable(1200, 26), copper.Cable(1200, 24)])):
            self.assertFalse(diag.diagnose(diag.measure(record(net))).accepted)

    def test_held_out_rejection(self):
        rows = diag.measure(record(copper.Network([copper.Cable(1000)])))
        for i in range(1, len(rows), 2):
            rows[i] = replace(rows[i], through=-rows[i].through)
        guess = diag.diagnose(rows)
        self.assertLess(guess.error, .01)
        self.assertGreater(guess.check, 1)
        self.assertFalse(guess.accepted)

    def test_one_end_only(self):
        for length, gauge, load, kind in [(837, 26, copper.Load(), 'open'),
                                           (1439, 24, None, 'short'),
                                           (900, 26, copper.Load(100), 'matched')]:
            net = copper.Terminated(copper.Network([copper.Cable(length, gauge)]), load)
            line = copper.Line(net, diag.FS, taps=2048, noise=-140)
            probe = diag.probe_signal()
            echo, far = line.push(probe*2, [0.]*(2*diag.N))
            self.assertLess(max(map(abs, far)), .001)
            fit = diag.reflect(probe, echo[diag.N:])
            self.assertTrue(fit.accepted, fit)
            self.assertEqual((fit.gauge, fit.kind), (gauge, kind))
            self.assertAlmostEqual(fit.length, length, delta=1)

    def test_weak_reflection(self):
        net = copper.Terminated(copper.Network([copper.Cable(4000)]))
        self.assertFalse(diag.single(copper.Line(net, diag.FS, taps=2048, noise=-140).push).accepted)

    def test_no_signal(self):
        samples = record(copper.Network([]))
        zero = [0.]*diag.N
        with self.assertRaisesRegex(ValueError, 'probe tone'):
            diag.measure(replace(samples, probe=zero))
        with self.assertRaisesRegex(ValueError, 'no reliable'):
            diag.diagnose(diag.measure(replace(samples, received=(zero,)*4)))


if __name__ == '__main__':
    unittest.main()
