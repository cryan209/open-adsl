"""Sampled upstream data and RRC on a common DMT symbol."""
import unittest

from tools import adsl_ginp_upload as bench


class SharedUpstreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.down = bench.lab.Waveform()

    def test_allocation(self):
        tones = bench.lab.P.upstream
        for bits, capacity in [(0, 296), (12, 272), (8, 264), (6, 248), (4, 224), (2, 152)]:
            for high in (False, True):
                order, widths = bench.allocation(bits, high)
                self.assertCountEqual(order, tones)
                split = 24 // bits if bits else 0
                self.assertEqual(sum(widths[k] for k in order[split:]), capacity)
                if bits:
                    self.assertEqual(order[:split], tones[-split:] if high else tones[:split])
                    self.assertEqual(sum(widths[k] for k in order[:split]), 24)
                if bits and bits != 2:
                    order, widths = bench.allocation(bits, high, hold_rate=True)
                    self.assertEqual(sum(widths.values()), 296)
                    self.assertLessEqual(max(widths.values()), 15)
        with self.assertRaises(ValueError):
            bench.allocation(2, hold_rate=True)

    def test_clean_upload_and_downstream_recovery(self):
        for bits, rate, count in [(0, 1120, 10), (12, 1024, 9), (2, 544, 5)]:
            up, down = bench.run(self.down, bits)
            self.assertEqual((up.atm_kbps, up.kbps), (rate, rate + 64))
            self.assertEqual((up.packets, up.delivered, up.errors), (count, count, 0))
            if bits:
                self.assertEqual((down.feedback_errors, down.recovered, down.delivered), (0, 1, 10))
            else:
                self.assertIsNone(down)

    def test_same_widths_different_feedback_outcome(self):
        self.assertEqual(bench.allocation(12, False)[1], bench.allocation(12, True)[1])
        a, low = bench.run(self.down, 12, False, 850, 250)
        b, high = bench.run(self.down, 12, True, 850, 250)
        self.assertEqual((a.delivered, b.delivered), (8, 8))
        self.assertEqual((low.feedback_errors, low.false_acks, low.delivered), (14, 1, 8))
        self.assertEqual((high.feedback_errors, high.erased, high.delivered), (20, 2, 10))
        guarded, result = bench.run(self.down, 12, False, 850, 250, check_history=True)
        self.assertEqual(guarded, a)  # Extra downstream slot doesn't extend upload scoring.
        self.assertEqual((result.inconsistent, result.delivered), (2, 10))

    def test_repacking_at_equal_rate_can_cost_upload_packets(self):
        for bits, delivered in [(12, 9), (6, 7)]:
            up, down = bench.run(self.down, bits, peak_mv=100, hold_rate=True)
            self.assertEqual((up.atm_kbps, up.delivered), (1024, delivered))
            self.assertEqual((down.feedback_errors, down.delivered), (0, 10))
