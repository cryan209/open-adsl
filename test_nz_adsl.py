"""Telecom NZ PTC 273 reference-profile budget and PMS-TC checks."""
from dataclasses import replace
import math
import unittest

import g9961
from test_pmstc import run
from tools import nz_adsl as nz


class TelecomProfile(unittest.TestCase):
    def test_launch(self):
        for mode in nz.MODES:
            for direction, limit in nz.MAX_DBM.items():
                levels = nz.spectrum(mode, direction)
                power = sum(map(g9961.dbm_to_w, levels.values())) * 4312.5
                self.assertLessEqual(g9961.w_to_dbm(power), limit + 1e-9)
        self.assertEqual(set(nz.spectrum('L2', 'up')), set(range(7, 15)))
        self.assertEqual(nz.spectrum('L1', 'down'), nz.spectrum('L2', 'down'))
        self.assertAlmostEqual(nz.spectrum('L2', 'up')[14], -33.37819, places=5)

    def test_reach_and_margin(self):
        loop = g9961.Loop('PIC', [('section', 26, 5000)])
        def down(mode, margin=12):
            return nz.capacity(loop, mode, 'down', margin)
        self.assertGreater(down('L2'), down('2'))
        self.assertGreater(down('2'), down('2+'))
        self.assertGreater(down('2+', 6), down('2+'))
        self.assertLess(nz.capacity(loop, 'L2', 'up'), nz.capacity(loop, 'L1', 'up'))

    def test_witness_constraints(self):
        for direction, nsc in [('up', 32), ('down', 256), ('down', 512)]:
            for bits in (0, 8, 32, 98, 120, 375, 1120, 3330, 7170):
                c = nz.framing(bits, direction, nsc)
                if bits <= 8:
                    self.assertIsNone(c)
                if c is None:
                    continue
                c.validate(direction, nsc, msg_min=6000)
                a = c.paths[0]
                self.assertLessEqual(a.l, bits)
                self.assertGreaterEqual(a.net_rate(), 32000)
                self.assertLessEqual(a.net_rate(), 1000*nz.MAX_KBPS[direction])
                self.assertLessEqual(math.ceil(a.delay_ms), 8)
                self.assertGreaterEqual(4*a.r*a.d, 2*a.l)
        self.assertIsNotNone(nz.framing(375, 'up', 32))

    def test_optional_memory_only_for_plus_downstream(self):
        small = nz.framing(7170, 'down', 512, extended=False)
        normal = nz.framing(7170, 'down', 512)
        large = nz.framing(7170, 'down', 512, large=True)
        self.assertLess(small.paths[0].net_rate(), normal.paths[0].net_rate())
        self.assertLess(normal.paths[0].net_rate(), large.paths[0].net_rate())
        self.assertGreater(large.paths[0].net_rate(), 23999000)
        large.validate('down', 512, interleaver_24k=True)
        for direction, nsc, enabled in [('down', 512, False), ('down', 256, True), ('up', 32, True)]:
            problems = large.problems(direction, nsc, interleaver_24k=enabled)
            self.assertTrue(any('(NFEC - 1)' in p for p in problems))
        too_big = replace(large, paths=(replace(large.paths[0], b=(92,)),))
        self.assertTrue(any('24000' in p for p in too_big.problems('down', 512, interleaver_24k=True)))

    def test_two_consecutive_symbols(self):
        for large in (False, True):
            c = nz.framing(7170, 'down', 512, large=large)
            a = c.paths[0]
            for count in (2, 3):
                faults = {40+i: (1 << a.l)-1 for i in range(count)}
                _, rx, sent, got = run(c, 180, faults=faults)
                report = rx.reports[0]
                self.assertGreater(len(got[0]), 100000)
                self.assertEqual(got[0] == sent[0][:len(got[0])], count == 2)
                self.assertEqual(report.uncorrectable == 0, count == 2)
                self.assertGreater(report.crc_checked, 0)
                self.assertEqual(report.crc_errors == 0, count == 2)
                if count == 2:
                    self.assertEqual(report.corrected, 2*a.l//8)
