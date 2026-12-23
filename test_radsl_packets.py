import unittest

import radsl as r
import rs
from tools import radsl_packets as bench


class Coding(unittest.TestCase):
    def test_equation_22(self):
        data = bytes(range(64))
        word = r.codeword(data)
        self.assertEqual(word[:64], data)
        self.assertEqual(word[-4:].hex(), '2ae77d80')
        self.assertNotEqual(word[-4:], rs.encode(data, 4))
        for root in (2, 4, 8, 16):
            syndrome = 0
            for b in word:
                syndrome = rs.mul(syndrome, root) ^ b
            self.assertEqual(syndrome, 0)
        bad = bytearray(word)
        bad[0] ^= 85
        bad[-1] ^= 170
        self.assertEqual(r.correct(bad), (data, 2))

    def test_implied_interleaving(self):
        data = bytes(range(256))*3
        wire = bytearray(r.protect(data))
        self.assertEqual(len(wire), 3*272+204)
        # Block two. Parity ends at one-based row 68, 17, 34, 51.
        for col, row in enumerate((68, 17, 34, 51)):
            last = 272+4*(row-1)+col
            word = wire[last-67*4:last+1:4]
            self.assertEqual(word, r.codeword(word[:64]))
        for i in range(297, 305):
            wire[i] ^= 0xff
        self.assertEqual(r.recover(wire), (data, 8, 0))
        with self.assertRaises(ValueError):
            r.recover(wire[:-1])

    def test_mapping_and_scrambling(self):
        data = bytes(range(256))*2
        self.assertNotEqual(r.scramble(data), data)
        self.assertEqual(r.scramble(r.scramble(data)), data)
        self.assertEqual(r.POINTS[0x12], r.A)
        self.assertEqual(r.POINTS[0xd2], -r.A)
        self.assertEqual(bytes(map(r.decide, r.POINTS)), data[:256])
        self.assertAlmostEqual(sum(abs(p)**2 for p in r.POINTS)/256, 1)

    def test_modulo_feedback(self):
        taps = (.6+.3j, -.3+.15j, .1j)
        tx = list(r.precode(r.POINTS, taps))
        self.assertNotEqual(tx[1], r.POINTS[1])
        for i, x in enumerate(tx):
            self.assertLess(max(abs(x.real), abs(x.imag)), 16/r.STEP+1e-10)
            seen = x + sum(c*tx[i-j] for j, c in enumerate(taps, 1) if j <= i)
            self.assertEqual(r.decide(r.wrap(seen)), i)

    def test_coefficient_record(self):
        taps = tuple(complex(i-9, 3-i)/16 for i in range(16))
        raw = r.coefficient_frame(taps)
        self.assertEqual(raw[:4], bytes.fromhex('6b000010'))
        self.assertEqual(raw[4:6], bytes.fromhex('f700'))
        self.assertEqual(raw[36:38], bytes.fromhex('0300'))
        points = r.exchange_points(raw)
        self.assertEqual(len(points), 1010)
        self.assertEqual(r.coefficients(r.exchange_bytes(points)), taps)
        points[-4] *= -1
        with self.assertRaisesRegex(ValueError, 'checksum'):
            r.coefficients(r.exchange_bytes(points))
        points[128] *= -1
        with self.assertRaisesRegex(ValueError, 'synchronization'):
            r.exchange_bytes(points)


class Packets(unittest.TestCase):
    def test_sampled_feedback(self):
        path = bench.Path(bench.qam.copper(3000), 85000, -140, 9)
        path.train()
        taps = tuple(complex(i-9, i)/23 for i in range(16))
        actual = path.feedback(taps)
        self.assertEqual(actual, r.coefficients(r.coefficient_frame(taps)))
        self.assertNotEqual(actual, taps)

    def test_packet(self):
        rows = bench.trial(3400)
        self.assertFalse(rows['dfe'].intact)
        self.assertFalse(rows['thp'].before_rs)
        self.assertTrue(rows['thp'].intact)
        self.assertGreater(rows['thp'].corrected, 0)
        self.assertEqual(rows['thp'].failed, 0)
        self.assertTrue(rows['gdmt'].intact)

    def test_repoll(self):
        fast = bench.trial(3500)
        slow = bench.trial(3500, baud=340, seed=6, retry=True)
        self.assertFalse(fast['thp'].intact)
        self.assertGreater(fast['thp'].failed, 0)
        self.assertTrue(slow['thp'].intact)
        self.assertTrue(slow['gdmt'].intact)
