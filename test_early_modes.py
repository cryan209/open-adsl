import itertools
import unittest

import g961
import gdmt_messages
from tools import early_qam as qam, t1413


class BasicRate(unittest.TestCase):
    def test_bbd(self):
        channels = bytes(range(96)), bytes(range(96, 192)), bytes(range(24))
        data = g961.multiplex(*channels)
        self.assertEqual(data[:2], b'\x00\x60')
        self.assertEqual(len(data), 216)
        self.assertEqual(g961.demultiplex(data), channels)
        self.assertEqual(g961.multiplex(bytes(4), bytes(4), b'\x01'), bytes(8)+b'\x01')

    def test_figure_i1(self):
        self.assertEqual(len(g961.INVERSE), 27)
        self.assertEqual(g961.INVERSE[0, 0, 0], 0)
        for state in range(1, 5):
            for nibble in range(16):
                word, dest = g961.mms(nibble, state)
                self.assertEqual(g961.INVERSE[word], nibble)
                self.assertIn(dest, range(1, 5))
        self.assertEqual(g961.mms(9, 4), ((-1, -1, -1), 1))
        self.assertEqual(g961.mms(12, 1), ((1, 1, 1), 4))

    def test_mms_frames(self):
        for side in ('LT', 'NT1'):
            tx, rx = g961.MMS43(side), g961.MMS43(side)
            wire = (0,)*23
            for n in range(4):
                p = bytes(range(n, 18+n))
                frame = tx.encode(p, -1)
                self.assertEqual(frame[84], -1)
                self.assertEqual(rx.decode(frame), g961.TernaryFrame(p, -1, 0))
                wire += frame
            self.assertIsNone(g961.align(wire[:-1], side))
            self.assertEqual(g961.align(wire, side), 23)
            self.assertGreater(g961.MMS43(side).decode((0,)*3+frame[3:]).violations, 0)

    def test_figure_ii4(self):
        # Data enters cell 1, not the feedback bus. No extra zero clocks.
        self.assertEqual(g961.crc12([1]+[0]*11), 0x800)
        self.assertEqual(g961.crc12([1]+[0]*12), 0x80f)
        for n in range(6):
            a, b = g961.TwoB1Q(), g961.TwoB1Q()
            a.encode(bytes(216))
            b.encode(bytes(216), [63 ^ (1 << n)] + [63]*7)
            self.assertEqual(a.previous != b.previous, n == 2)

    def test_delayed_crc(self):
        for side in ('LT', 'NT1'):
            tx, rx = g961.TwoB1Q(side), g961.TwoB1Q(side)
            for i, expected in enumerate((None, True, False, True)):
                payload = bytes(range(216))
                wire = list(tx.encode(payload))
                self.assertEqual(tuple(wire[:9]), g961.INVERTED)
                self.assertEqual(tuple(wire[120:129]), g961.QUAT)
                if i == 1:
                    wire[50] *= -1
                got = rx.decode(wire)
                self.assertEqual(got.previous_ok, expected)
                self.assertEqual(got.data == payload, i != 1)


class Legacy(unittest.TestCase):
    def test_schedule(self):
        for ms, expected in ((0, 'R-TONES-REQ'), (2000, 'silence'), (2100, 'R-ACK-REQ'),
                             (4100, 'silence'), (4200, 'R-TONES-REQ')):
            self.assertEqual(t1413.remote(ms*t1413.FS_MS), (expected, 0))
        self.assertEqual(list(t1413.waveform(2100*t1413.FS_MS-1, 2, t1413.tone8)), [0., 1.])
        for start, expected in ((0, 'R-TONES-REQ'), (2000, None), (2100, 'tone-8 candidate')):
            pcm = list(t1413.waveform(start*t1413.FS_MS, 32*t1413.FS_MS, t1413.tone8))
            self.assertEqual(t1413.monitor(pcm), expected)
        self.assertIsNone(t1413.handoff('c', 'tone-8 candidate'))
        self.assertEqual(t1413.handoff('c', 'R-ACK-REQ'), 'T1.413')
        self.assertEqual(t1413.handoff('r', 'C-ACT4'), 'T1.413')
        self.assertEqual(t1413.handoff('r', 'C-TONES'), 'G.994.1')

    def test_m1122(self):
        raw = t1413.r_msg1(0x2f60e, itu=False)
        self.assertEqual(raw.hex(), '0ef602200200')
        self.assertEqual(t1413.parse(raw, itu=False)['vendor'], 0x22)
        with self.assertRaises(gdmt_messages.MessageError):
            t1413.parse(raw, itu=True)
        itu = t1413.r_msg1(0x2760e, itu=True)
        self.assertEqual(itu.hex(), '0ef602000000')
        self.assertEqual(t1413.parse(itu, itu=True)['max_bits'], 14)
        self.assertEqual(t1413.parse(t1413.r_msg1(7, itu=False, field18=31, field23=17), itu=False),
                         dict(common=7, field18=31, field23=17, vendor=34))


class Modulation(unittest.TestCase):
    def test_differential(self):
        self.assertEqual(qam.encode([1], 6)[0]*qam.scale(6), complex(1, 3))
        self.assertEqual([round(z.real) + 1j*round(z.imag) for z in qam.encode([0, 1, 2, 3], 2, True)],
                         [1+1j, 1-1j, 1+1j, -1-1j])
        for bits, diff in itertools.product((2, 4, 6, 8, 10, 12), (False, True)):
            q = 0
            for word, point in enumerate(qam.encode(range(1 << bits), bits, diff)):
                label, _, q = qam.decide(point, bits, q if diff else 0)
                self.assertEqual(label, word)

    def test_cap_matched_power(self):
        clean = qam.cap(qam.copper(0), 136000, 4, noise=-90)
        self.assertAlmostEqual(clean.snr, 50, delta=1)
        self.assertEqual(clean.errors, 0)
        for rate in qam.BAUD:
            self.assertEqual(qam.cap(qam.copper(500), rate, 8).errors, 0)

    def test_feedback_and_dmt_tail(self):
        loop = qam.copper(3000)
        self.assertEqual(qam.cap(loop, 952000, 6).errors, 0)
        self.assertGreater(qam.cap(loop, 952000, 6, feedback=0).errors, 0)
        self.assertEqual(qam.dmt_trial(loop, seed=2), (5236000, 0, 36652))
        self.assertGreater(qam.dmt_trial(loop, seed=2, difference=False)[1], 0)

    def test_branch_reversal(self):
        loop = qam.copper(3000, 75)
        rows, gross = qam.comparison(loop)
        self.assertEqual(max(rows)[:3], (4080000, 680000, 6))
        self.assertEqual(gross, 5520000)
        self.assertEqual(qam.dmt_trial(loop, seed=2), (4332000, 0, 30324))

    def test_two_carriers(self):
        for plan in qam.PLANS:
            for direction in ('down', 'up'):
                streams = qam.vdsl(qam.copper(300), plan, direction)
                self.assertEqual(len(streams), 2)
                for rate, fc, result in streams:
                    self.assertEqual(rate % 33750, 0)
                    self.assertEqual(fc % 16875, 0)
                    self.assertEqual(result.errors, 0)
        low, high = qam.vdsl(qam.copper(800), '998', 'up')
        self.assertEqual(low[2].errors, 0)
        self.assertGreater(high[2].errors, 0)
