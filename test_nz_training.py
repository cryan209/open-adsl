"""An ADSL2+ G.hs capability fragment, the framing choice and sampled PARAMS."""
from collections import Counter
import unittest

import bitloading
import pmstc
from tools import nz_adsl as nz, nz_burst, nz_training as training


class CapabilityTests(unittest.TestCase):
    def test_fields(self):
        for name, wire in [('basic', '2e380f000040'), ('depth', '2e380f100040'),
                           ('large', '2e380f100060')]:
            cap = training.CASES[name]
            self.assertEqual(cap.encode().hex(), wire)
            self.assertEqual(training.Capability.decode(bytes.fromhex(wire)), cap)
        self.assertEqual(training.Capability.decode(bytes.fromhex('2e384f')), training.CASES['basic'])
        self.assertEqual(training.Capability.decode(bytes.fromhex('2e380f50')), training.CASES['depth'])
        for i, depth in enumerate(pmstc.EXTRA_D0_DOWN):
            cap = training.Capability(16000, 3, (depth,), True)
            self.assertEqual(cap.encode()[3+i//6] & (1 << (i%6)), 1 << (i%6))
            self.assertEqual(training.Capability.decode(cap.encode()), cap)

    def test_bad_fields(self):
        for bad in ('', '2e78', '2e380f', '2e388f', '2e38cf', '2e384f000040',
                    '2e380f00000040', '2e3840', '00014f'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                training.Capability.decode(bytes.fromhex(bad))
        with self.assertRaises(ValueError):
            training.Capability(24001, 16, (), False)

    def test_min_s_and_delay(self):
        for delay, depth in [(8, 64), (16, 224)]:
            c = nz.framing(7170, 'down', 512, large=True, delay_ms=delay,
                           optional_depths=(224,), s_den=6)
            a = c.paths[0]
            self.assertEqual(a.d, depth)
            self.assertGreaterEqual(a.s * 6, 1)
            self.assertLessEqual(a.delay_ms, delay)
        c = nz.framing(7170, 'down', 512, large=True, max_kbps=16000)
        self.assertLessEqual(c.paths[0].net_rate(), 16000000)

    def test_trim(self):
        table = (bitloading.Entry(3, bitloading.UNITY), bitloading.Entry(),
                 bitloading.Entry(2, bitloading.UNITY))
        entries, order, snrm = training.trim(table, {1: 55, 3: 20}, 3)
        self.assertEqual([x.bits for x in entries], [3, 0, 0])
        self.assertEqual(order, (2, 3, 1))
        self.assertEqual(snrm, 367)
        with self.assertRaises(ValueError):
            training.trim(table, {1: 55, 3: 20}, 6)


class AlignmentTests(unittest.TestCase):
    def test_two_symbol_bursts(self):
        a, results = nz_burst.sweep(False)
        self.assertEqual(list(nz_burst.words(a, 41)), [6, 5, 4, 11, 10, 9, 8, 7, 6])
        self.assertEqual(sum(results.values()), 112)
        self.assertEqual(results[0, 0, True], 21)
        self.assertEqual(results[1, 0, False], 1)
        self.assertEqual(sum(n for (_, _, ok), n in results.items() if not ok), 84)
        b, guarded = nz_burst.sweep(True)
        self.assertEqual((b.l, b.nfec), (28, 11))
        self.assertEqual(guarded, {(0, 0, True): 22})

    def test_guard_covers_all_alignments(self):
        for bits in (31, 33, 91, 177, 1087, 7170):
            c = nz.framing(bits, 'down', 512, parity=2 if bits < 100 else 16, guard=True)
            a = c.paths[0]
            for k in range(nz_burst.period(a)):
                counts = Counter(nz_burst.words(a, k))
                self.assertLessEqual(max(counts.values()), a.r//2)


class SampledLink(unittest.TestCase):
    def test_short_words_restore_two_way_link(self):
        field = training.CASES['large'].encode()
        result, raw = training.trial(field, 5500, adaptive_r=True, guard=True)
        self.assertTrue(result.showtime)
        self.assertIsNone(nz.framing(raw['down'], 'down', 512, large=True))
        c, r = result.central, result.remote
        self.assertEqual(c.showtime_packets, r.config.packets)
        self.assertEqual(r.showtime_packets, c.config.packets)
        a = c.far['r_params'][0].framing.paths[0]
        self.assertTrue(nz.burst_safe(a.l, a.nfec, a.r, a.d))
        self.assertEqual(a.r, 2)

    def test_capability_to_showtime(self):
        for case, rd, depth, kbps in [('basic', 0x86, 64, 7159), ('depth', 0x4f, 224, 22202),
                                      ('large', 0x4f, 224, 24000)]:
            with self.subTest(case=case):
                result, raw = training.trial(training.CASES[case].encode())
                self.assertTrue(result.showtime)
                c, r = result.central, result.remote
                self.assertEqual(c.far['r_params'][0], r.far['down_params'][0])
                self.assertEqual(r.far['c_params'][0], c.far['up_params'][0])
                down = c.far['r_params'][0]
                self.assertEqual(down.pms()[10], rd)
                self.assertEqual(down.framing.paths[0].d, depth)
                self.assertEqual(round(down.framing.paths[0].net_rate()/1000), kbps)
                for tx, rx, direction, key in [(c, r, 'down', 'r_params'), (r, c, 'up', 'c_params')]:
                    p = tx.far[key][0]
                    self.assertEqual(p.framing.bits, sum(e.bits for e in p.table))
                    self.assertLessEqual(p.framing.bits, raw[direction])
                    self.assertGreaterEqual(nz.inp(p.framing.paths[0]), 2)
                    self.assertGreaterEqual(p.snrm, 120)
                    self.assertEqual(rx.showtime_packets, tx.config.packets)
                    self.assertEqual(rx.report.uncorrectable, 0)
                    self.assertEqual(rx.report.crc_errors, 0)
