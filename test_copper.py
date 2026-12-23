import cmath
import math
import random
import unittest

import copper as c
import g9961
from tools import phone_line


class NetworkTests(unittest.TestCase):
    def test_existing_loop_and_reversal(self):
        loop = g9961.Loop('mixed', [('section', 24, 700), ('tap', 26, 75), ('section', 26, 50)])
        net = c.Network.from_loop(loop)
        rev = c.Network(reversed(net.parts))
        self.assertEqual(net.length, 750)
        for f in (1004, 160000, 600000, 1000000):
            p, q = net.ports(f), rev.ports(f)
            self.assertAlmostEqual(p.s21, loop.gain(f))
            self.assertAlmostEqual(net.gain(f, 75, 120), loop.gain(f, 75, 120))
            self.assertAlmostEqual(p.s21, q.s21)
            self.assertAlmostEqual(p.s11, q.s22)
            self.assertAlmostEqual(p.s22, q.s11)
            self.assertLess(abs(p.s11)**2+abs(p.s21)**2, 1)
            y = net.input_y(f)
            self.assertAlmostEqual(p.s11, (1-100*y)/(1+100*y))

    def test_dc(self):
        net = c.Network([c.Cable(1000), c.Series(5), c.LowPass()])
        self.assertAlmostEqual(net.gain(0), 200/(200+286.176+5+12))
        self.assertEqual(c.Network([c.Load(farads=1e-6)]).gain(0), 1)

    def test_splitter_location(self):
        f = 138*4312.5
        base = c.Network([c.Cable(3000)]).loss_db(f)
        jack = c.home(3000, stub=75, filtered=True)
        whole = c.home(3000, stub=75, central_filter=True)
        self.assertGreater(jack.loss_db(f)-base, 11)
        self.assertLess(abs(whole.loss_db(f)-base), .01)

    def test_invalid(self):
        for fn in (lambda: c.Cable(-1), lambda: c.Load(0), lambda: c.Series(-1),
                   lambda: c.Line(c.Network([]), 8000, taps=999),
                   lambda: c.home(100, filtered=True, central_filter=True)):
            with self.assertRaises(ValueError):
                fn()


class Streaming(unittest.TestCase):
    def test_both_ends(self):
        # A 100 ohm shunt has S11=S22=-1/3, S21=2/3 at every frequency.
        line = c.Line(c.Network([c.Load(100)]), 8000, taps=32, delay=5)
        a, b = line.push([1, 0]+[0]*40, [0, 1]+[0]*40)
        for i in range(42):
            self.assertAlmostEqual(a[i], {5: -1/3, 6: 2/3}.get(i, 0))
            self.assertAlmostEqual(b[i], {5: 2/3, 6: -1/3}.get(i, 0))

    def test_switch_weights_and_history(self):
        line = c.Line(c.Network([]), 8000, taps=32, delay=4)
        line.switch(6, c.Network([c.Series(200)]), fade=4)
        line.inject(7, 'R', [1, -1])
        _, first = line.push([1]*8, [0]*8)
        _, last = line.push([1]*5, [0]*5)
        expected = [0]*4+[1, 1, .875, 1.75, -.375]+[.5]*4
        for x, y in zip(first+last, expected):
            self.assertAlmostEqual(x, y)
        with self.assertRaises(ValueError):
            line.switch(12, c.Network([]))

    def test_partition_invariant(self):
        rng = random.Random(8)
        a, b = ([rng.random() for _ in range(500)] for _ in range(2))

        def capture(chunk):
            line = c.Line(c.home(600), 1104000, taps=128, delay=16, noise=-100)
            line.switch(100, c.home(600, off_hook=True), fade=150)
            line.switch(251, c.Network([]))
            line.inject(53, 'C', [1]*103)
            out = [[], []]
            for i in range(0, len(a), chunk):
                for dest, data in zip(out, line.push(a[i:i+chunk], b[i:i+chunk])):
                    dest.extend(data)
            return out
        for x, y in zip(capture(500), capture(37)):
            self.assertLess(max(abs(i-j) for i, j in zip(x, y)), 1e-10)

    def test_filtered_frequency_response(self):
        net = c.home(3000, filtered=True)
        line = c.Line(net, 2208000)
        _, h = line.push([1]+[0]*1023, [0]*1024)
        for k in (33, 64, 115, 132):
            gain = sum(x*cmath.exp(-2j*math.pi*k*(i-line.delay)/512) for i, x in enumerate(h))
            self.assertLess(abs(gain/net.gain(k*4312.5)-1), .001)

    def test_noise_density(self):
        line = c.Line(c.Network([]), 2e6, noise=-100)
        a, b = line.push([0]*8192, [0]*8192)
        self.assertNotEqual(a, b)
        # -100 dBm/Hz times 1 MHz into 100 ohms.
        self.assertAlmostEqual(sum(x*x for x in a)/len(a), 1e-5, delta=5e-7)


class Phone(unittest.TestCase):
    def test_duplex_lift(self):
        for filtered in (False, True):
            on, off = (c.home(3000, off_hook=s, filtered=filtered) for s in (False, True))
            down, up = phone_line.duplex(on, off)
            self.assertEqual((down[0], up[0]), (0, 0))
            self.assertEqual([r.intact for r in down[1]], [True, True, filtered, filtered])
            self.assertEqual(up[1][0].intact, filtered)

    def test_stale_and_restored(self):
        for mode in ('cap', 'gdmt'):
            _, events = phone_line.trial(mode, c.home(3000), c.home(3000, off_hook=True), impulse_mv=100)
            self.assertEqual([e.delivery.intact for e in events],
                             [True, False, False, True, False, False, True, False, True])


if __name__ == '__main__':
    unittest.main()
