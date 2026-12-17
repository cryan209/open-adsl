"""G.998.4 return-channel code, status fields and sampled feedback trials."""
from itertools import combinations, product
import unittest

from tools import adsl_ginp as lab, adsl_rrc as rrc


class ReturnCodeTests(unittest.TestCase):
    def test_check_order_and_all_clean_messages(self):
        self.assertEqual(rrc.encode(1), 0xCB5001)
        self.assertEqual(rrc.encode(0xF80), 0x482F80)
        self.assertEqual(rrc.encode(0xFAA), 0x7C7FAA)
        for m in range(4096):
            word = rrc.encode(m)
            self.assertEqual(word & 4095, m)
            self.assertEqual(rrc.decode(word), m)

    def test_all_masks_through_weight_four(self):
        for weight in range(5):
            for positions in combinations(range(24), weight):
                mask = sum(1 << i for i in positions)
                self.assertEqual(rrc.decode(0x7C7FAA ^ mask), 0xFAA if weight < 4 else None)

    def test_history_guard_cannot_detect_every_false_ack(self):
        false_acks = passed = 0
        for idx in combinations(range(24), 5):
            decoded = rrc.decode(0x7C7FAA ^ sum(1 << i for i in idx))
            if decoded is not None and decoded & 63 == 10:
                false_acks += 1
                passed += rrc.consistent(0xF89, decoded)
        self.assertEqual((false_acks, passed), (1848, 56))

    def test_history_and_counter_wrap(self):
        self.assertEqual(rrc.status([True], 11), 0xF80)
        self.assertEqual(rrc.status([False], 11), 0xFA0)
        self.assertEqual(rrc.status([True]*33, 11), 0xF80)
        # Figure 8-6: run starts at n-31; n-3 failed; n failed.
        a = [True]*28 + [False, True, True, False, True]
        self.assertEqual(rrc.status(a, 31), (28 << 7) | 64)
        b = [False] + [True]*29
        self.assertEqual(rrc.status(b, 31) >> 7, 27)

    def test_history_guard_accepts_clean_windows(self):
        for pattern in product((True, False), repeat=8):
            hist = [True]*29 + list(pattern)
            for lb in (1, 11, 31):
                self.assertTrue(rrc.consistent(rrc.status(hist[:-1], lb), rrc.status(hist, lb)))
        self.assertFalse(rrc.consistent(0xF89, 0x10A))
        # The newest status isn't predictable. A plausible false ACK can pass.
        self.assertTrue(rrc.consistent(0xF89, 0xF8A))


class SampledFeedbackTests(unittest.TestCase):
    def test_no_report_is_not_an_ack(self):
        line = lab.Waveform(peak_mv=0)
        single = lab.ReturnChannel(peak_mv=300, events=[32], bits=12)
        both = lab.ReturnChannel(peak_mv=300, events=[32, 33], bits=12)
        a = lab.trial(line, retry=True, feedback=single)
        b = lab.trial(line, retry=True, feedback=both)
        self.assertEqual((a.erased, a.repeats, a.delivered), (1, 0, 10))
        self.assertEqual((b.erased, b.repeats, b.duplicates), (2, 1, 1))
        self.assertEqual((b.delivered, b.recovered, b.lost), (10, 0, 0))
        self.assertEqual(b.last_slot, a.last_slot + 1)

    def test_duplicate_and_two_losses_can_drain_past_sync(self):
        line = lab.Waveform(events=[10, 46])
        up = lab.ReturnChannel(peak_mv=300, events=[32, 33], bits=12)
        r = lab.trial(line, retry=True, feedback=up)
        self.assertEqual((r.repeats, r.duplicates, r.recovered, r.delivered), (3, 1, 2, 10))
        self.assertEqual(r.last_slot, 34)
        self.assertAlmostEqual(r.elapsed_ms, 71 * 1000 / lab.P.symbol_rate)
        self.assertAlmostEqual(r.max_extra_ms, 27 * 1000 / lab.P.symbol_rate)

    def test_upstream_loading_and_golay_correction(self):
        line = lab.Waveform(peak_mv=0)
        for bits, flips, corrected in [(2, 0, 0), (12, 4, 2)]:
            up = lab.ReturnChannel(peak_mv=235, events=[32, 33], bits=bits)
            r = lab.trial(line, retry=True, feedback=up)
            self.assertEqual((r.feedback_errors, r.corrected, r.repeats), (flips, corrected, 0))

    def test_rejected_counts_cause_recovery_not_a_false_ack(self):
        up = lab.ReturnChannel(peak_mv=300, events=[32, 33], bits=12)
        r = lab.trial(lab.Waveform(), retry=True, feedback=up)
        self.assertEqual((r.rejected, r.false_acks, r.delivered), (2, 0, 10))

    def test_repeated_false_ack_and_conflict_policies(self):
        line = lab.Waveform()
        for events in ([32], [32, 33]):
            up = lab.ReturnChannel(peak_mv=850, events=events, bits=12, offset=250)
            self.assertEqual(up.symbol(32, 0x7C7FAA), 0x7C2502)
            a = lab.trial(line, retry=True, feedback=up)
            b = lab.trial(line, retry=True, feedback=up, nack_wins=True)
            c = lab.trial(line, retry=True, feedback=up, check_history=True)
            self.assertEqual((a.wrong, a.false_acks, a.delivered), (len(events), 1, 8))
            self.assertEqual(a.conflicts, int(len(events) == 1))
            self.assertEqual(b.delivered, 10 if len(events) == 1 else 8)
            self.assertEqual((c.inconsistent, c.recovered, c.delivered), (len(events), 1, 10))

    def test_return_channel_clean_during_two_downstream_failures(self):
        sampled = lab.ReturnChannel()
        line = lab.Waveform(peak_mv=10, events=[20, 40])
        result = lab.trial(line, retry=True, feedback=sampled, check_history=True)
        self.assertEqual((result.repeats, result.recovered, result.delivered), (2, 2, 10))
        self.assertEqual(result.feedback_words, 2 * (result.last_slot + 1 - lab.REPORT_LAG))
        self.assertEqual((result.feedback_errors, result.inconsistent), (0, 0))
