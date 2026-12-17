"""NZ-era band plans, controlled budgets and a sampled 997E17 packet path."""
import math
import unittest

import g9961
import phy
import vdsl2_link as vdsl
from tools import nz_dslam as nz


def copper(length):
    return g9961.Loop('PIC', [('section', 26, length)])


class PlanTests(unittest.TestCase):
    def test_997e17_extends_but_does_not_replace_997(self):
        base = phy.g993_2('17a', '997')
        full = phy.g993_2('17a', '997E17')
        self.assertEqual(full.downstream, base.downstream + tuple(range(2783, 3247)))
        self.assertEqual(full.upstream, base.upstream + tuple(range(3247, 4096)))
        self.assertEqual((len(full.downstream), len(full.upstream)), (1579, 2511))
        self.assertEqual(set(full.downstream) | set(full.upstream), set(range(6, 4096)))
        self.assertEqual(phy.g993_2('17a', '997E17', us0=False).upstream[0], 696)
        self.assertEqual(phy.g993_2('8b', '997E17').upstream[-1], 2047)
        with self.assertRaises(ValueError):
            phy.g993_2('30a', '997E17')

    def test_sampled_extended_bands(self):
        p = nz.MODES['17a-997']
        packets = vdsl.bench_packets(3)
        for direction, top in [('down', 3246), ('up', 4095)]:
            r = vdsl.run_direction(direction, loop=copper(300), profile=p,
                                   framed=True, packets=packets)
            self.assertIn(top, r.loaded)
            self.assertEqual(r.bit_errors, 0)
            self.assertEqual(r.packets, packets)


class BudgetTests(unittest.TestCase):
    def test_constant_psd_changes_direction_not_total_17a_capacity(self):
        loop = copper(800)
        old = nz.line(loop, '17a-997')
        new = nz.line(loop, '17a-998')
        self.assertEqual(nz.split_delta(old[0], new[0]), (2180, -138, 0))
        self.assertEqual(nz.split_delta(old[1], new[1]), (138, -2180, 0))
        self.assertAlmostEqual(sum(r.gross for r in old), sum(r.gross for r in new))
        for r in old + new:
            self.assertLessEqual(r.psd + 10 * math.log10(len(r.bits)*4312.5), 14.5)

    def test_common_tones_change_with_power_density(self):
        loop = copper(800)
        old = nz.budget(loop, '17a-997', 'down', aggregate=True)
        new = nz.budget(loop, '17a-998', 'down', aggregate=True)
        delta = nz.split_delta(old, new)
        self.assertLess(new.psd, old.psd)
        self.assertLess(delta[2], 0)
        self.assertAlmostEqual(sum(delta)*vdsl.data_symbol_rate(), new.gross-old.gross)

    def test_reach_and_margin(self):
        for mode in ('8b-998', '17a-998'):
            quiet = nz.budget(copper(800), mode, 'down')
            busy = nz.budget(copper(800), mode, 'down', neighbours=10)
            cautious = nz.budget(copper(800), mode, 'down', neighbours=10, margin=12)
            self.assertGreater(quiet.gross, busy.gross)
            self.assertGreater(busy.gross, cautious.gross)
        for length, better in [(300, True), (800, False)]:
            a, b = (nz.budget(copper(length), m, 'down') for m in ('17a-998', '8b-998'))
            self.assertEqual(a.gross > b.gross, better)
            self.assertGreaterEqual(a.gross, b.gross)

    def test_framing_and_silence(self):
        for mode in ('gdmt', 'adsl2+', '17a-997'):
            down, up = nz.line(copper(800), mode, framed=True)
            for r in (down, up):
                self.assertGreater(r.net, 0)
                self.assertLess(r.net, r.gross)
            if mode == 'gdmt':
                self.assertEqual(down.net, 7616000)
            for r in nz.line(copper(800), mode, noise=-40, framed=True):
                self.assertEqual(r.loaded, 0)
                self.assertIsNone(r.net)
