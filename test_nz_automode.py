import unittest

import g9961
from ghs_negotiation import Message
from tools import nz_automode as auto, nz_ghs as hs, nz_training


CAP = nz_training.CASES['large']
FULL = hs.Offer(hs.MODES, CAP)


def pair(length):
    return g9961.Loop('PIC', [('section', 26, length)])


class Capabilities(unittest.TestCase):
    def test_fields(self):
        clr = hs.message(Message.CLR, FULL)
        self.assertEqual(len(clr), 100)
        self.assertEqual(clr[13:25], bytes.fromhex('01 00 01 81 d3 40 20 0f 0c 43 03 41'))
        self.assertEqual(clr[-9:], bytes.fromhex('2e 38 0f 10 00 60 02 16 ce'))
        self.assertEqual(hs.parse(Message.CLR, clr), FULL)
        for m in hs.MODES:
            selected = hs.Offer((m,), CAP if m == '2+' else None)
            cl = hs.message(Message.CL, selected)
            self.assertEqual(hs.parse(Message.CL, cl), selected)
            ms = hs.message(Message.MS, selected)
            self.assertNotIn(CAP.encode(), ms)
            if m == 'L2':
                self.assertEqual(ms[8:16], bytes.fromhex('40 20 03 4c 02 41 45 45'))
            if m == '2+':
                self.assertEqual(ms[-20:-10], bytes.fromhex('00 04 2e 38 00 00 08 0e 00 41'))
        for bad in (clr[:64], clr[:-1], clr+b'\x00', clr[:23]+b'\x02'+clr[24:]):
            with self.assertRaises(ValueError):
                hs.parse(Message.CLR, bad)

    def test_reject_unoffered_and_wrong_ack(self):
        r = hs.Transaction(FULL)
        r.start(0)
        with self.assertRaises(ValueError):
            r.receive(1, hs.ACK)
        c = hs.Transaction(choose=lambda p: 'L2')
        c.start(0)
        with self.assertRaises(ValueError):
            c.receive(1, hs.message(Message.CLR, hs.Offer(('2',))))
        with self.assertRaises(ValueError):
            hs.message(Message.CLR, hs.Offer(('2', 'L2')))

    def test_refuse_changed_mode_select(self):
        r = hs.Transaction(hs.Offer(('2', 'L1', 'L2')))
        self.assertLess(len(r.start(0)[0]), 64)
        self.assertEqual(r.receive(1, hs.message(Message.CL, hs.Offer(('L2',)))), (hs.ACK, hs.MR))
        with self.assertRaises(ValueError):
            r.receive(2, hs.message(Message.MS, hs.Offer(('L1',))))


class Automode(unittest.TestCase):
    def test_policy(self):
        def rates(length):
            return {m: auto.estimate(pair(length), m, CAP) for m in hs.MODES}
        for length, mode in ((500, '2+'), (3000, '2'), (6150, 'L2'), (6250, None)):
            self.assertEqual(auto.select(rates(length), hs.MODES), mode)
        row = rates(4500)
        self.assertEqual(auto.select(row, hs.MODES, 'typical'), 'L1')
        self.assertEqual(auto.select(row, hs.MODES), '2')
        self.assertEqual(auto.select(row, hs.MODES, metric='down'), 'L2')
        self.assertEqual(auto.select(row, ('gdmt',)), 'gdmt')
        self.assertIsNone(auto.select(row, ('gdmt',), 'typical'))

    def test_pcm_to_packets(self):
        loop = pair(500)
        def choose(peer):
            self.assertEqual(peer, FULL)
            rates = {m: auto.estimate(loop, m, peer.cap) for m in peer.modes}
            return auto.select(rates, peer.modes)
        selected, frames, elapsed = hs.exchange(loop, FULL, choose)
        self.assertEqual(selected, hs.Offer(('2+',), CAP))
        self.assertGreater(elapsed, 0)
        self.assertEqual([side for _, side, _ in frames], list('CRCRCCRC'))
        data = [f for _, _, f in frames]
        self.assertEqual(data[0]+data[2], hs.message(Message.CLR, FULL))
        self.assertEqual(data[1], hs.MORE)
        self.assertEqual(data[4:], [hs.ACK, hs.MR, hs.message(Message.MS, selected), hs.ACK])
        down, up = auto.train(selected, 500)
        self.assertTrue(23999000 < down <= 24000000 and 1199000 < up <= 1200000)

    def test_unsegmented_and_empty(self):
        offer = hs.Offer(('gdmt',))
        selected, frames, _ = hs.exchange(pair(500), offer, lambda p: None)
        self.assertEqual(selected.modes, ())
        self.assertEqual(len(frames), 6)
        self.assertEqual(frames[-2][2], bytes.fromhex('00 01 80 80 80 80'))
        with self.assertRaises(ValueError):
            auto.train(selected, 500)


if __name__ == '__main__':
    unittest.main()
