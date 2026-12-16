"""Checks for the standalone reach and echo experiments in docs/xdsl."""
import os
import random
import unittest

import dmt
import g9961
import phy
from tools import echo_lab, loop_reach


class EchoLabTests(unittest.TestCase):
    def test_block_has_unit_rms_and_cyclic_prefix(self):
        block = echo_lab.block(random.Random(10))
        self.assertEqual(block[:dmt.CP], block[-dmt.CP:])
        self.assertAlmostEqual(echo_lab.power(block[dmt.CP:]), 1.0)

    def test_tracking_after_echo_path_change(self):
        scores = echo_lab.tracking()
        before, first, last = scores['fixed FFT']
        self.assertGreater(before, 100)
        self.assertLess(first, 15)
        self.assertAlmostEqual(first, last, places=5)
        for name in ('LMS', 'NLMS', 'RLS', 'tracking FFT'):
            before, first, last = scores[name]
            self.assertGreater(before, first + 10, name)
            self.assertGreater(last, first + 10, name)

    def test_adc_headroom(self):
        self.assertGreater(echo_lab.adc(12, 40), echo_lab.adc(16, 0))
        self.assertAlmostEqual(echo_lab.adc(14, 20) - echo_lab.adc(12, 20), 12, delta=1)

    def test_known_neighbour_changes_sinr(self):
        local, joint = echo_lab.coordination()
        self.assertLess(local, 0)
        self.assertGreater(joint, 15)


class ReachTests(unittest.TestCase):
    def test_wire_and_tap_loss(self):
        def rates(gauge, tap=0):
            section = ('section', gauge, 2000)
            loop = g9961.Loop('test', [section, ('tap', gauge, tap), section])
            return loop_reach.gross(loop, -140, phy.G992_1_A)
        self.assertEqual(rates(26), (2700, 1408))
        self.assertLess(rates(26, 250)[0], rates(26)[0])
        self.assertGreater(rates(24)[0], rates(26)[0])

    def test_handshake_on_long_loop(self):
        loop = g9961.Loop('long', [('section', 26, 6000)])
        self.assertTrue(loop_reach.handshake(loop, -140))

    @unittest.skipUnless(os.getenv('OPEN_ADSL_LONG_TESTS'), 'slow packet trial')
    def test_packet_trial_rate_direction(self):
        self.assertEqual(loop_reach.trial(6000, 26, -140, 1), '118/716 packets OK')
