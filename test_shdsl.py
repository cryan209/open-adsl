"""G.991.2 bit order, frame boundaries and independent trellis checks."""
import itertools
import math
import random
import unittest

import shdsl as s
from shdsl_framing import Activation, Scrambler, Synchronous, crc6


def remainder(bits, polynomial):
    """Direct polynomial division, independent of the streaming CRC registers."""
    n = polynomial.bit_length() - 1
    word = int(''.join(map(str, bits)), 2) << n
    while word.bit_length() > n:
        word ^= polynomial << (word.bit_length() - n - 1)
    return [int(b) for b in format(word, f'0{n}b')]


class ActivationTests(unittest.TestCase):
    taps = (-(1 << 21), (1 << 21) - 1, -1) + (0,) * 125

    def test_fields_and_crc(self):
        msg = Activation(self.taps, 1, 1 << 20, 123)
        b = msg.bits()
        self.assertEqual(len(b), 4227)
        self.assertEqual(b[:14], list(map(int, '11111001101011')))
        self.assertEqual(b[14:36], [0]*21 + [1])
        self.assertEqual(b[36:58], [1]*21 + [0])
        self.assertEqual(b[58:80], [1]*22)
        self.assertEqual(b[3974:4016], [1] + [0]*40 + [1])
        self.assertEqual(b[-16:], remainder(b[14:-16], 0x11021))
        for sender in 'CR':
            symbols = msg.symbols(sender)
            self.assertEqual(set(symbols), {-9/16, 9/16})
            decoded = Activation.receive(symbols, sender)
            self.assertEqual(decoded.taps, self.taps + (0,)*52)
            self.assertEqual(decoded.bits(), b)

    def test_corruption(self):
        samples = Activation(self.taps, 7, 5).symbols('R')
        for i, reason in [(1, 'sync'), (121, 'CRC'), (-1, 'CRC')]:
            changed = samples.copy()
            changed[i] *= -1
            with self.assertRaisesRegex(ValueError, reason):
                Activation.receive(changed, 'R')

    def test_invalid_coefficients(self):
        for taps in ((0,)*127, (0,)*181, (1 << 21,)*128):
            with self.assertRaises(ValueError):
                Activation(taps, 7, 5).bits()


class FrameTests(unittest.TestCase):
    def test_descrambler_error_multiplication(self):
        for side, delay in [('C', 5), ('R', 18)]:
            restored = Scrambler(side).apply([1] + [0]*40, receive=True)
            self.assertEqual([i for i, b in enumerate(restored) if b], [0, delay, 23])

    def test_table_7_1_overhead_and_crc(self):
        tx, rx = Synchronous('R', 192), Synchronous('R', 192)
        rng = random.Random(7)
        data = [rng.getrandbits(1) for _ in range(1152)]
        eoc = [rng.getrandbits(1) for _ in range(20)]
        wire = tx.send(data, eoc)
        self.assertEqual(len(wire), 1200)
        first = rx.receive(wire)
        self.assertEqual((first.payload, first.eoc), (data, eoc))
        self.assertIsNone(first.previous_crc_ok)
        second = tx.send(data, eoc)
        self.assertTrue(rx.receive(second).previous_crc_ok)
        # One-based frame positions, including sync. Scrambler pauses over
        # the 14 sync bits and both stuff bits and continues across frames.
        sc = Scrambler('R')
        body = sc.apply(wire[14:-2], receive=True)
        following = sc.apply(second[14:-2], receive=True)
        indexes = [288*i + pos - 15 for i in (1, 2, 3) for pos in (10*i+11, 10*i+12)]
        protected = [b for i, b in enumerate(body) if i not in indexes]
        self.assertEqual(len(protected), 1152 + 26)
        self.assertEqual([following[i] for i in indexes], remainder(protected, 0x43))
        self.assertEqual(crc6(protected), remainder(protected, 0x43))

    def test_delayed_failure_and_recovery(self):
        tx, rx = Synchronous('C', 192), Synchronous('C', 192)
        frames = [tx.send([0]*1152) for _ in range(3)]
        frames[0][100] ^= 1
        reports = [rx.receive(f) for f in frames]
        self.assertEqual(sum(reports[0].payload), 3)
        self.assertEqual([r.previous_crc_ok for r in reports], [None, False, True])

    def test_sync_and_stuff_bits_bypass_scrambler(self):
        tx, rx = Synchronous('C', 192), Synchronous('C', 192)
        wire = tx.send([0]*1152)
        wire[0] ^= 1
        wire[-1] ^= 1
        self.assertFalse(rx.receive(wire).sync_ok)
        self.assertTrue(rx.receive(tx.send([0]*1152)).previous_crc_ok)


class SymbolTests(unittest.TestCase):
    def test_rates(self):
        self.assertEqual(s.symbol_rate(5696, 32), 1426000)
        self.assertEqual(s.symbol_rate(2048, 32), 514000)
        self.assertAlmostEqual(s.symbol_rate(2048, 16) * .006, 4112)
        for rate, levels in [(192, 32), (3856, 16), (2049, 16), (512, 8)]:
            with self.assertRaises(ValueError):
                s.symbol_rate(rate, levels)

    def test_label_order(self):
        for levels, labels in ((16, [0, 4, 12, 8]), (32, [0, 4, 12, 8, 24, 28, 20, 16])):
            points = s.constellation(levels)
            order = [label + i for label in labels for i in range(4)]
            self.assertEqual([levels * points[l] for l in order],
                             list(range(1-levels, levels, 2)))

    def test_first_bit_and_polynomial_order(self):
        # A=111, B=101: X1 impulse produces low labels 3,1,3,0.
        bits = [1,0,0, 0,1,0, 0,0,1, 0,1,1]
        self.assertEqual(s.encode(bits, 16, 7, 5), [-9/16, -5/16, 15/16, 1/16])

    def test_later_symbols_overturn_first_decision(self):
        bits = [1] + [0]*11
        points = s.encode(bits, 16, 7, 5)
        points[0] -= .20
        self.assertEqual(s.decode(points[:1], 16, 7, 5), [0, 0, 0])
        self.assertEqual(s.decode(points, 16, 7, 5), bits)

    def test_viterbi_matches_exhaustive_search(self):
        samples = [-.99, 1.04, -.3]
        for levels in (16, 32):
            def cost(bits):
                points = s.encode(bits, levels, 5, 7)
                return sum(s.wrap(x-y)**2 for x, y in zip(points, samples))
            words = itertools.product((0, 1), repeat=len(samples)*s.width(levels))
            best = min(map(cost, words))
            self.assertAlmostEqual(cost(s.decode(samples, levels, 5, 7)), best)

    def test_modulo_feedback(self):
        self.assertEqual(s.wrap(1), -1)
        taps = (1 << 16,) + (0,)*126 + (-(1 << 15),)
        points = [15/16, -15/16] * 130
        sent = s.precode(points, taps)
        self.assertEqual(sent[1], 19/32)
        self.assertTrue(all(-1 <= y < 1 for y in sent))
        self.assertEqual([s.wrap(x) for x in s.channel(sent, taps)], points)

    def test_bad_decoder_inputs(self):
        for a, b in [(2, 4), (-1, 7), (1 << 20, 5)]:
            with self.assertRaises(ValueError):
                s.decode([0.], 16, a, b)
        with self.assertRaises(ValueError):
            s.decode([math.nan], 16, 7, 5)

    def test_bursts(self):
        for sender, levels, kbps, noise in [('C', 16, 2048, .02), ('R', 32, 5696, .01)]:
            result = s.trial(kbps, levels, sender=sender, noise=noise)
            self.assertGreater(result.hard_errors, 0)
            self.assertEqual((result.decoded_errors, result.payload_errors, result.sync_errors,
                              result.crc_errors, result.checked), (0, 0, 0, 0, 2))
        self.assertGreater(s.trial(192, frames=2, noise=0, precoding=False).payload_errors, 0)
