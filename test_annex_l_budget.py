"""Sanity checks for the illustrative Annex L passband experiment."""
import math
import unittest

import g9961
from tools.annex_l_budget import MODES, SPACING, budget, templates


class AnnexLBudgetTests(unittest.TestCase):
    loop = g9961.Loop('long PIC', [('section', 26, 6000)])

    def test_template_edges(self):
        self.assertEqual(templates(1, 32), (-math.inf, -math.inf))
        self.assertEqual(templates(3, 21), (-40, -36.4))
        self.assertEqual(templates(3, 22), (-44, -36.4))
        self.assertEqual(templates(3, 24), (-52, -36.4))
        self.assertEqual(templates(4, 14), (-40, -32.9))
        self.assertEqual(templates(4, 15), (-40, -math.inf))
        self.assertEqual(templates(2, 128), (-37, -math.inf))
        self.assertEqual(templates(3, 129), (-math.inf, -math.inf))

    def test_rectangular_sums_near_nominal_passband_power(self):
        for mode, (overlap, _) in MODES.items():
            spectra = zip(*(templates(mode, k) for k in range(7, 129)))
            for values, nominal in zip(spectra, (18.9 if overlap else 18.8, 12.5)):
                watts = SPACING * sum(g9961.dbm_to_w(x) for x in values)
                self.assertAlmostEqual(g9961.w_to_dbm(watts), nominal, delta=0.1)

    def test_ideal_isolation_and_neighbour_interference(self):
        split = budget(self.loop, 1, math.inf)
        shared = budget(self.loop, 3, math.inf)
        self.assertEqual(split, budget(self.loop, 1, 60, neighbours=10))
        self.assertEqual(shared[1], split[1])  # Same wide upstream template.
        self.assertGreater(shared[0], split[0])
        noisy = budget(self.loop, 3, math.inf, neighbours=10)
        self.assertEqual(noisy[0], shared[0])  # NEXT only at the network end.
        self.assertLess(noisy[1], shared[1])

    def test_tradeoff_reverses_with_better_isolation(self):
        split = sum(budget(self.loop, 1, 80))
        self.assertLess(sum(budget(self.loop, 3, 80)), split)
        self.assertGreater(sum(budget(self.loop, 3, 100)), split)
