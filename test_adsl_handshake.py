import unittest

import adsl2_init as init
import phy
from tools import adsl_handshake, nz_adsl, nz_ghs, nz_training
from tools.adsl_files import Session


class ContinuousStartup(unittest.TestCase):
    def test_clr_through_reused_clocked_showtime(self):
        s = Session('2+', ghs=True, clock_ppm=55, loop_timing=True, vci=100)
        h = s.handshake
        self.assertEqual(h.selected, nz_ghs.Offer(('2+',), nz_training.CASES['depth']))
        self.assertEqual(''.join(side for _, side, _ in h.frames), 'CRCRCCRC')
        self.assertEqual(h.frames[1][2], nz_ghs.MORE)
        self.assertEqual(len(h.frames[0][2]), 64)
        self.assertGreater(h.seconds, 4)
        self.assertAlmostEqual(h.rates[0]*1e6, 55, delta=.1)
        self.assertAlmostEqual(h.rates[1]*1e6, -55, delta=.1)
        c, r = s.call.central, s.call.remote
        for i, modem in enumerate((c, r)):
            self.assertEqual(modem.states[0][2], h.launch[i])
            self.assertGreater(modem.line_out.base, h.launch[i])
            self.assertGreater(modem.line_out.wire.cursor, h.launch[i])
            self.assertEqual(modem.line_out.rx_rate, h.rates[i])
            self.assertFalse(modem.olr.tx.trellis)
            path = s.framing[i].paths[0]
            self.assertLessEqual(path.net_rate(), (24000000, 1200000)[i])
            self.assertGreaterEqual(nz_adsl.inp(path), 2)
            self.assertLessEqual(path.delay_ms, 8)
        payloads = bytes(range(256))*75, bytes(range(251))*70
        self.assertEqual(s.transfer(*payloads), payloads)
        self.assertAlmostEqual(c.timing.ppm, 0, delta=.1)
        self.assertAlmostEqual(r.timing.ppm, 55, delta=.1)
        s.idle(80)
        self.assertEqual(s.transfer(b'next', b'batch'), (b'next', b'batch'))
        self.assertEqual(s.retrains, 0)
        self.assertEqual(c.report.uncorrectable+r.report.uncorrectable, 0)

    def test_cold_restart_repeats_negotiation_on_weaker_line(self):
        s = Session('2', metres=3000, ghs=True, retrain=True)
        line = s.call.remote.line_in
        old = s.rates[0]
        for k in line.gain:
            line.gain[k] *= 10**(-8/20)
        weakened = line.gain.copy()
        pair = bytes(range(256))*64, bytes(range(128))*48
        self.assertEqual(s.transfer(*pair), pair)
        self.assertEqual(s.retrains, 1)
        self.assertEqual(s.handshake.activations, 2)
        self.assertIs(s.call.remote.line_in, line)
        self.assertEqual(line.gain, weakened)
        self.assertLess(s.rates[0], old)
        self.assertGreater(s.repeats, 0)

    def test_no_common_mode_stops_before_dmt(self):
        h = adsl_handshake.Handshake('2', nz_ghs.Offer(('2+',), nz_training.CASES['depth']))
        with self.assertRaisesRegex(init.InitError, 'did not agree'):
            init.initialize(profile=phy.G992_3_A, delay=750, handshake=h)
        self.assertIsNone(h.selected)

    def test_unsupported_sra_is_not_silently_enabled(self):
        with self.assertRaisesRegex(ValueError, 'does not negotiate SRA'):
            Session(ghs=True, sra=True)
