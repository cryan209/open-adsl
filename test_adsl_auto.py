import os
import unittest
from unittest.mock import patch

import adsl2_init as init
import phy
from tools import adsl_handshake as hs, nz_adsl
from tools.adsl_files import Session


class AutoActivation(unittest.TestCase):
    def test_long_loop_falls_back_twice(self):
        s = Session('auto', metres=6100, noise=-140, margin=12)
        self.assertEqual(s.handshake.attempts, [('2+', 'C-SILENT/R-SHOWTIME'),
                                               ('2', 'C-SILENT/R-SHOWTIME'), ('L2', 'SHOWTIME')])
        self.assertEqual(s.handshake.activations, 3)
        self.assertEqual(s.mode, 'L2')
        self.assertEqual(s.call.remote.profile, phy.G992_3_L2)
        self.assertEqual(s.call.central.line_out.delay, 750)
        self.assertEqual(s.call.remote.states[0][2], s.handshake.launch[1])
        self.assertEqual(s.call.central.states[0][2], s.handshake.launch[0])
        pair = bytes(range(251))*7, bytes(range(256))*3
        self.assertEqual(s.transfer(*pair), pair)
        self.assertEqual(s.transfer(b'two', b'calls'), (b'two', b'calls'))
        self.assertEqual(s.handshake.activations, 3)
        self.assertEqual(s.call.remote.report.uncorrectable, 0)

    @unittest.skipUnless(os.environ.get('OPEN_ADSL_LONG_TESTS') == '1', 'three full sampled activations')
    def test_resume_across_mode_change(self):
        s = Session('auto', metres=4000, noise=-140, margin=12, retrain=True)
        r = s.call.remote
        line = r.line_in
        send = line.send
        hit = []

        def fade(points, prefixed):
            if not hit and r.rx_data >= 180:
                hit.append(r.rx_data)
                for k in line.gain:
                    line.gain[k] *= 10**(-26/20)
            send(points, prefixed)

        pair = bytes(range(256))*60, bytes(range(251))*23
        with patch.object(line, 'send', fade):
            self.assertEqual(s.transfer(*pair), pair)
        self.assertEqual(hit, [180])
        self.assertEqual([m for m, _ in s.handshake.attempts], ['2+', '2+', '2'])
        self.assertEqual(s.mode, '2')
        self.assertIs(s.call.remote.line_in, line)
        self.assertGreater(s.repeats, 0)
        self.assertLess(s.call.central.source.sent*48, len(pair[0]))

    def test_retune_preserves_physical_state(self):
        c, r = init.Config(), init.Config()
        down, up = init.open_lines(c, r, phy.G992_5_A, 3100, 26, -135, 1500, None, 2, -42)
        for line in (down, up):
            rng, wire = line.rng, line.wire
            state, period = rng.getstate(), wire.period
            for k in line.gain:
                line.gain[k] *= .4
            line.raise_noise(3., 80)
            line.retune(phy.G992_3_L2, nz_adsl.spectrum('L2', line.direction))
            self.assertIs(line.rng, rng)
            self.assertNotEqual(rng.getstate(), state)
            self.assertIs(line.wire, wire)
            self.assertEqual(wire.period, period)
            self.assertEqual(line.noise_left, 80)
            self.assertEqual(line.delay, 750)
            self.assertEqual(len(wire.grid), 4*750+3)
            for k, g in line.gain.items():
                self.assertAlmostEqual(g/line.initial_gain[k], .4)

    def test_no_handshake_is_not_a_dmt_failure(self):
        with patch.object(hs.Handshake, '__call__', side_effect=init.InitError('A43 absent')) as attempt:
            with self.assertRaisesRegex(init.InitError, 'A43 absent'):
                Session('auto')
            self.assertEqual(attempt.call_count, 1)

    def test_all_modes_exhausted(self):
        def fail(handshake, down, up, central, remote):
            handshake.peer = handshake.selected = handshake.offer
            raise init.InitError('training failed')
        with patch.object(hs.Handshake, '__call__', fail):
            with self.assertRaisesRegex(init.InitError, r'2\+: training failed; 2: training failed; L2: .*L1:'):
                Session('auto')
