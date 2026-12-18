"""ADSL2/Annex L mode handoff, wire formats and sampled packet checks."""
from contextlib import redirect_stdout
import io
import math
import unittest
from unittest.mock import patch

import adsl2_init as init
import adsl2_messages as msg
import bitloading
import g9961
import gdmt_data
from test_adsl2_init import durations
from tools import nz_adsl, nz_automode, nz_ghs, nz_training


class NarrowFormats(unittest.TestCase):
    def test_params_both_directions(self):
        for nsc in (32, 256):
            table = (bitloading.Entry(0, 0),) * (nsc-1)
            p = msg.Params(table, tuple(reversed(range(1, nsc))), False, None, success=msg.NOT_FEASIBLE)
            data = p.pmd(nsc, plus=False)
            self.assertEqual(len(data), 12 + 3*nsc)
            self.assertEqual(data[12+2*nsc:], bytes([0, *p.order]))
            bits = p.bits(nsc, plus=False)
            self.assertEqual(len(bits), 336 + 24*nsc)
            tones = range(7, 15)
            symbols = msg.params_symbols(bits, tones)
            self.assertEqual(len(symbols), msg.params_length(nsc, tones, plus=False))
            self.assertEqual(msg.parse_params(symbols, tones, nsc, 'PARAMS', plus=False), p)

    def test_short_grid(self):
        p = msg.RMsgPcb(35, blackout=frozenset({255}))
        bits = p.bits(True, 256)
        self.assertEqual(bits[16:24], [1, 1, 0, 0, 0, 1, 0, 0])
        self.assertEqual(len(msg.discovery_bits(bits)), msg.r_pcb_length(True, 256))
        self.assertEqual(msg.RMsgPcb.parse(bits, True), p)
        with self.assertRaises(ValueError):
            msg.RMsgPcb(256).bits(False, 256)
        tones = range(33, 129)
        # Two 512-bit PRBS strides equal one 1024-bit stride.
        self.assertEqual(msg.medley('down', 2, tones, nsc=256), msg.medley('down', 1, tones))
        self.assertNotEqual(msg.medley('down', 1, tones, nsc=256), msg.medley('down', 1, tones))
        self.assertEqual(len(msg.msg2_bits('down', tones, nsc=256)), 272)

    def test_shape_and_constellation(self):
        for mode, last in [('L1', 24), ('L2', 14)]:
            p = nz_training.PROFILES[mode]
            self.assertEqual(p.upstream, tuple(range(7, last+1)))
            self.assertEqual(p.downstream, tuple(range(33, 129)))
            levels = nz_adsl.spectrum(mode, 'down')
            line = init.StreamLine('down', None, 0, -140, 1, levels, p)
            self.assertAlmostEqual(20*math.log10(line.gain[33]/line.gain[128]), levels[33]-levels[128])
            self.assertLess(line.gain[33], line.gain[64])
        self.assertEqual([gdmt_data.point(i, 1) for i in (0, 1)], [(1, 1), (-1, -1)])
        with self.assertRaises(ValueError):
            init.receiver_tables({}, (), 32, 12, 15, True, one_bit=True)


class SampledModes(unittest.TestCase):
    def test_three_handshakes_through_packets(self):
        offer = nz_ghs.Offer(nz_ghs.MODES, nz_training.CASES['large'])
        for mode, length, policy in [('2', 3000, '2012'), ('L1', 4500, 'typical'), ('L2', 6150, '2012')]:
            with self.subTest(mode=mode):
                loop = g9961.Loop('PIC', [('section', 26, length)])

                def choose(peer):
                    rates = {m: nz_automode.estimate(loop, m, peer.cap) for m in peer.modes}
                    return nz_automode.select(rates, peer.modes, policy)

                selected, frames, _ = nz_ghs.exchange(loop, offer, choose)
                self.assertEqual(selected.modes, (mode,))
                self.assertEqual(frames[-2][2], nz_ghs.message(nz_ghs.Message.MS, selected))
                result, raw = nz_training.trial(None, length, mode=selected.modes[0], adaptive_r=True, one_bit=True)
                self.assertTrue(result.showtime)
                c, r = result.central, result.remote
                self.assertEqual((c.n, c.profile.prefix, c.profile.sample_rate), (512, 32, 2208000))
                self.assertEqual(c.pilot, r.pilot)
                self.assertIn(c.pilot, msg.C_COMB_TONES)
                self.assertEqual(durations(r)['R-MSG2'][0], 272)
                self.assertEqual(durations(c)['C-MSG2'][0], 48)
                for tx, rx, key, name, nsc in ((c, r, 'r_params', 'down_params', 256),
                                              (r, c, 'c_params', 'up_params', 32)):
                    p = tx.far[key][0]
                    self.assertEqual(p, rx.far[name][0])
                    self.assertEqual(len(p.table), nsc-1)
                    self.assertTrue(all(not e.bits or k in tx.tx_tones for k, e in enumerate(p.table, 1)))
                    self.assertEqual(len(rx.showtime_packets), 2)
                    self.assertEqual(rx.showtime_packets, tx.config.packets)
                if mode == 'L2':
                    self.assertEqual(raw['down'], 17)
                    self.assertEqual(sum(e.bits == 1 for e in c.far['r_params'][0].table), 13)
                    self.assertEqual(len(r.far['c_msg2'][0]), 8)

    def test_isolated_noise_peak_before_narrow_comb(self):
        # Seed 2 puts a 10.95 x floor energy spike on the sole R-COMB tone
        # at quiet window 474. It must not establish the COMB reference.
        result, _ = nz_training.trial(None, 6100, mode='L2', seed=2, adaptive_r=True, one_bit=True)
        c, r = result.central, result.remote
        self.assertEqual(set(c.comb_ref), {12})
        self.assertTrue(result.showtime)
        self.assertEqual(c.showtime_packets, r.config.packets)
        self.assertEqual(r.showtime_packets, c.config.packets)

    def test_retry_repeats_handshake(self):
        output = io.StringIO()
        with patch('sys.argv', ['nz_automode', '6100', '--retry']), redirect_stdout(output):
            nz_automode.main()
        trace = output.getvalue()
        self.assertEqual(trace.count('PCM: 8 segments'), 2)
        self.assertIn('C-SILENT/R-SHOWTIME', trace)
        self.assertIn('handoff L2 47.5/230.1 PPPoA 4/4', trace)

    def test_without_one_bit_tones(self):
        selected = nz_ghs.Offer(('L2',))
        with self.assertRaisesRegex(init.InitError, 'C-SILENT/R-SHOWTIME'):
            nz_automode.train(selected, 6150, one_bit=False)


if __name__ == '__main__':
    unittest.main()
