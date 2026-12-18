"""NZ-era band plans, controlled budgets and a sampled 997E17 packet path."""
import math
import unittest

import g9961
import phy
import vdsl2_link as vdsl
from tools import nz_dslam as nz, nz_vectoring as vector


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


class VectorTests(unittest.TestCase):
    def test_power_partition(self):
        cases = vector.residuals(10, 1, 20)
        self.assertAlmostEqual(cases['foreign'][0], .109)
        self.assertEqual(cases['full'], (.01, .01))
        self.assertEqual(cases['down-help'], (.01, cases['foreign'][1]))
        for inputs in [(0, 0, 20), (10, 3, 0)]:
            self.assertEqual(set(vector.residuals(*inputs).values()), {(1, 1)})
        for inputs in [(1, 2, 3), (50, 1, 2), (10, -1, 1), (10, 1, -1), (10, 1, math.nan)]:
            with self.assertRaises(ValueError):
                vector.residuals(*inputs)

    def test_directional_gain_and_clipping(self):
        rows = {k: nz.line(copper(100), '17a-998', nz=True, neighbours=10,
                           residual=r, framed=True)
                for k, r in vector.residuals(10, 1, 20).items()}
        self.assertEqual(rows['foreign'][1], rows['down-help'][1])
        self.assertEqual(rows['down-help'][0], rows['full'][0])
        self.assertGreater(rows['full'][1].net, rows['down-help'][1].net)
        self.assertEqual(vector.capped(rows['down-help']), (120e6, 30e6))
        self.assertEqual(vector.capped(rows['down-help']), vector.capped(rows['full']))
        self.assertEqual(vector.capped(rows['off']), tuple(x.net for x in rows['off']))

    def test_cancellation_leaves_background(self):
        loop = copper(800)
        quiet = nz.line(loop, '17a-998', nz=True)
        self.assertEqual(nz.line(loop, '17a-998', nz=True, neighbours=49, residual=(0, 0)), quiet)
        self.assertEqual(vector.capped(quiet), (None, None))
        with self.assertRaises(ValueError):
            nz.budget(loop, '17a-998', 'down', residual=1.1)


class TemplateTests(unittest.TestCase):
    def test_in_band_only(self):
        self.assertEqual(nz.mask('997', 'up', 14000), -56.5)
        self.assertAlmostEqual(nz.mask('998', 'down', 1363), -41.5)
        self.assertAlmostEqual(nz.mask('998', 'up', 4475), -51.95)
        with self.assertRaises(ValueError):
            nz.mask('998', 'up', 3450)
        with self.assertRaises(ValueError):
            nz.budget(copper(100), '8b-998', 'up', nz=True, aggregate=True)

    def test_template_power_and_shape(self):
        for mode, profile in nz.MODES.items():
            if '-' not in mode:
                continue
            limits = vdsl.vdsl2_profile(profile)
            for direction, ceiling in [('down', limits.max_down), ('up', limits.max_up)]:
                levels = nz.template(mode, direction)
                power = sum(map(g9961.dbm_to_w, levels.values())) * profile.spacing
                self.assertLessEqual(g9961.w_to_dbm(power), ceiling + 1e-8)
                for k, level in levels.items():
                    limit = nz.mask(mode[-3:], direction, k * profile.spacing / 1000)
                    self.assertLessEqual(level, limit - 3.5 + 1e-8)
        self.assertAlmostEqual(nz.template('8b-998', 'up')[10], -38)

    def test_screen_and_upload_cap(self):
        for length, screens in [(800, (True, True)), (1000, (False, True)), (1500, (False, False))]:
            self.assertEqual(nz.prequal(copper(length))[1:], screens)
        for length in (100, 800):
            old, new = [nz.line(copper(length), '17a-' + plan, nz=True, neighbours=10,
                                framed=True)[1] for plan in ('997', '998')]
            self.assertGreater(old.net, new.net)
            before, after = nz.migration(old, new)
            self.assertEqual(before, min(10_000_000, old.net))
            self.assertEqual(after > before, length == 100)

    def test_independent_margin(self):
        a, b = [nz.line(copper(800), '8b-998', margin=m, up_margin=9, neighbours=10,
                        nz=True, framed=True) for m in (6, 12)]
        self.assertGreater(a[0].net, b[0].net)
        self.assertEqual(a[1], b[1])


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
