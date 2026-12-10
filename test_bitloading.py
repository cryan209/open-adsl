from math import log10
import unittest

from bitloading import UNITY, Entry, allocate, capacity, decode, encode, fit, margin_for, tone_bits


class BitLoadingTests(unittest.TestCase):
    def test_wire_vectors(self):
        for sender, count in (("c", 31), ("r", 255)):
            rows = (Entry(5, 640),) + (Entry(),) * (count - 2) + (Entry(15, 512),)
            wire = encode(sender, rows)
            self.assertEqual(len(wire), 2 * count)
            self.assertEqual(wire[:2], bytes.fromhex("0528"))
            self.assertEqual(wire[-2:], bytes.fromhex("0f20"))
            self.assertEqual(decode(sender, wire), rows)
            with self.assertRaises(ValueError):
                decode(sender, wire[:-1])

    def test_snr_mask_pilot_and_ceiling(self):
        snr = {1: 45, 2: 29, 3: 11, 4: 60, 5: 45}
        options = dict(masked={4}, pilots={5: 512}, max_bits=7)
        rows = allocate("c", snr, **options)
        self.assertEqual([e.bits for e in rows[:6]], [7, 4, 0, 0, 0, 0])
        self.assertEqual(rows[4].gain, 512)
        self.assertLess(allocate("c", snr, margin_db=12, **options)[1].bits, rows[1].bits)


class RateFittingTests(unittest.TestCase):
    SNR = {k: 20 + k for k in range(1, 32)}

    def test_no_single_bit_tones(self):
        # 7.9.1: b is zero or from 2 to Nmax. 18.5 dB supports log2(1 + 10^0.27).
        self.assertEqual(tone_bits(18.5), 0)
        self.assertEqual(tone_bits(18.5, min_bits=1), 1)
        self.assertEqual(tone_bits(21.0), 2)
        self.assertEqual(tone_bits(None), 0)

    def test_fit_loads_exactly_the_target(self):
        full = capacity(self.SNR)
        for target in (full, full - 1, full - 7, 100, 2):
            rows = fit("c", self.SNR, target, keep=range(1, 32))
            self.assertEqual(sum(e.bits for e in rows), target, target)
            self.assertFalse(any(e.bits == 1 for e in rows))
            self.assertTrue(all(e.gain == UNITY for e in rows))
        rows = fit("c", self.SNR, 100)
        self.assertTrue(all(e.gain == (UNITY if e.bits else 0) for e in rows))
        with self.assertRaises(ValueError):
            fit("c", self.SNR, full + 1)

    def test_fit_trims_the_tightest_tones_first(self):
        def worst(rows):
            return min(self.SNR[k] - 15.8 - 10 * log10(2 ** e.bits - 1)
                       for k, e in enumerate(rows, 1) if e.bits)
        full = allocate("c", self.SNR)
        rows = fit("c", self.SNR, capacity(self.SNR) - 20)
        self.assertGreater(worst(rows), worst(full))

    def test_margin_for_target(self):
        self.assertEqual(margin_for(self.SNR, capacity(self.SNR, margin_db=9)), 9.0)
        self.assertIsNone(margin_for(self.SNR, capacity(self.SNR, margin_db=0) + 1))
