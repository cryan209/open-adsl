"""Timing, queue accounting and the type-1 miscorrection from the REIN bench."""
import unittest

from tools import adsl_ginp as lab, adsl_ginp_rein as rein


class ReinTests(unittest.TestCase):
    def test_rein_only_queue_bound(self):
        self.assertEqual(rein.rein_limit(100, 6), 15)
        self.assertEqual(rein.rein_limit(120, 6), 12)
        self.assertEqual(rein.rein_limit(120, 1), 14)
        with self.assertRaises(ValueError):
            rein.rein_limit(180, 6)

    def test_sync_and_sample_boundaries(self):
        self.assertEqual([rein.physical(i) for i in (67, 68, 136)], [67, 69, 138])
        # One event entirely inside the sync position, then one in the next FFT.
        phase = 68 * lab.P.symbol + lab.P.window + 200
        self.assertEqual(rein.trial(1, 0, 2, phase=phase).failed, 0)
        self.assertEqual(rein.trial(1, 0, 2, phase=phase+lab.P.symbol).failed, 1)
        wave = rein.Periodic(120, 50, 1, 0, 1)
        self.assertEqual(wave.starts(lab.P.sample_rate), 120)
        self.assertEqual(wave.starts(lab.P.sample_rate + 1), 121)

    def test_saturation(self):
        clean = rein.trial(0, 11, 1)
        self.assertEqual((clean.new, clean.peak_queue, clean.peak_failed), (34, 11, 0))
        self.assertEqual(clean.kbps, 11392)
        for qtx in (0, 11, 15):
            r = rein.trial(120, qtx, 3, burst=6)
            self.assertEqual(r.new + r.repeats, 102)
            self.assertEqual(r.failed, r.saved + r.lost + r.pending)
            self.assertEqual(r.delivered + r.lost + r.aal5_losses + r.pending + r.blocked, r.new)
            self.assertEqual(r.peak_queue, qtx)
            self.assertLessEqual(r.wait_ms, 8)
            if qtx == 11:
                self.assertEqual((r.lost, r.saved, r.peak_failed), (0, 19, 4))
            if qtx == 15:
                self.assertEqual((r.lost, r.saved), (9, 3))

    def test_type2_crc_and_observed_error_mask(self):
        # 120 Hz, seed 1, type 1, Qtx=11, slot 400. Replay the same post-QAM
        # XOR mask on both formats, not the same voltage on different labels.
        mask = bytearray(832)
        mask[416] = 0x80
        mask[-48:] = bytes.fromhex('801a0008140285400000d029d402c1e5f9170c9cd440351a'
                                   '201477de03229fe01072e7230a894eb7d77e039142341410')
        for crc in (False, True):
            words = list(lab.words(120, 46, lab.EMPTY, crc=crc))
            self.assertEqual(lab.recover(words, crc=crc), (120, lab.EMPTY, 0))
            if crc:
                # Independently divide the LSB-first bit stream by x^8+x^4+x^3+x^2+1.
                plain = lab.data.Scrambler(descramble=True)(b''.join(w[:200] for w in words))
                reg = 0
                for byte in plain:
                    for i in range(8):
                        reg = (reg << 1) | ((byte >> i) & 1)
                        if reg & 256:
                            reg ^= 0x11D
                self.assertEqual(reg, 0)
            damaged = bytes(a ^ b for a, b in zip(b''.join(words), mask))
            blocks = [damaged[i:i+208] for i in range(0, 832, 208)]
            if crc:
                with self.assertRaises(lab.CrcFailure):
                    lab.recover(blocks, crc=True)
            else:
                sid, payload, repaired = lab.recover(blocks)
                self.assertEqual((sid, repaired), (120, 5))
                self.assertEqual(sum(a != b for a, b in zip(payload, lab.EMPTY)), 48)
