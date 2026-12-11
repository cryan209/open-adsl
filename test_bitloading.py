from math import log10
import unittest

from bitloading import (UNITY, Entry, allocate, capacity, decode, encode, fine_gain_capacity,
                        fine_gain_loading, fine_gain_margin, fit, margin_for, tone_bits)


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


class FineGainTests(unittest.TestCase):
    """Annex A fine gains: power moves between tones within -14.5..+2.5 dB."""

    def test_flat_tones_gain_the_rounding(self):
        # Ten tones each worth 4.6 bits at nominal power: fixed gains carry
        # 4 each (40). Five tones at 5 bits take 5 x 31/23.25 and five at 4
        # take 5 x 15/23.25, 9.89 tone-powers of the 10 available: 45 bits.
        snr = {k: 10 * log10(2 ** 4.6 - 1) + 15.8 for k in range(10, 20)}
        self.assertEqual(capacity(snr), 40)
        table = fine_gain_loading(snr, margin_db=6.0, gap_db=9.8)
        self.assertEqual(sorted(b for b, _ in table.values()), [4] * 5 + [5] * 5)
        power = sum(10 ** (g / 10) for b, g in table.values() if b)
        self.assertLessEqual(power, 10.0)
        self.assertAlmostEqual(power, 5 * (31 + 15) / (2 ** 4.6 - 1), places=6)

    def test_gain_ceiling_and_floor(self):
        # Tone 1 needs +3 dB for two bits, past the +2.5 dB ceiling, even
        # with tone 2's spare power; tone 2 holds 2 bits at the -14.5 dB floor.
        need_2 = 9.8 + 6.0 + 10 * log10(3)
        table = fine_gain_loading({1: need_2 - 3.0, 2: need_2 + 40}, margin_db=6.0, gap_db=9.8,
                                  max_bits=2)
        self.assertEqual(table[1], (0, None))
        self.assertEqual(table[2][0], 2)
        self.assertAlmostEqual(table[2][1], -14.5)

    def test_never_below_fixed_gains_and_within_limits(self):
        import random
        rng = random.Random(4)
        for _ in range(20):
            snr = {k: rng.uniform(10, 55) for k in range(6, 32)}
            for margin in (0.0, 6.0):
                table = fine_gain_loading(snr, margin_db=margin)
                self.assertGreaterEqual(fine_gain_capacity(snr, margin_db=margin),
                                        capacity(snr, margin_db=margin))
                gains = [g for b, g in table.values() if b]
                self.assertTrue(all(-14.5 - 1e-9 <= g <= 2.5 + 1e-9 for g in gains))
                self.assertLessEqual(sum(10 ** (g / 10) for g in gains), len(snr) + 1e-9)
                self.assertLessEqual(sum(10 ** (g / 10) for g in gains),
                                     len(gains) * 10 ** 0.07 + 1e-9)

    def test_margin_bisection(self):
        snr = {k: 30.0 + k for k in range(6, 32)}
        need = fine_gain_capacity(snr, margin_db=7.3)
        m = fine_gain_margin(snr, need)
        self.assertGreaterEqual(m, 7.3)
        self.assertGreaterEqual(fine_gain_capacity(snr, margin_db=m), need)
        self.assertLess(fine_gain_capacity(snr, margin_db=m + 0.1), need)
        self.assertIsNone(fine_gain_margin(snr, fine_gain_capacity(snr, margin_db=0) + 1))
