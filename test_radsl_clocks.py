import unittest

import radsl
from tools import early_qam as qam, radsl_alert as alert, radsl_clocks as clocks
from tools import radsl_duplex as duplex


class Variable(unittest.TestCase):
    def test_fields(self):
        div = alert.Dividers(17, 6, 128, 18)
        self.assertEqual((div.down, div.up), (765000, 85000))
        poll = alert.Trailer(6, 96, dividers=div)
        self.assertEqual(poll.octets().hex(), '80b086e091868052')
        self.assertEqual(alert.Trailer.parse(poll.bits()), poll)
        self.assertIsNone(alert.respond(poll, 96).dividers)
        self.assertEqual(alert.respond(poll, 96, variable=True).dividers, div)
        # Both high bits in separate octets; D2 must not absorb D1[7].
        high = alert.Dividers(129, 48, 200, 16)
        self.assertEqual(high.fields(), (129, 240, 200, 80))
        self.assertEqual(alert.Dividers.decode(high.fields()), high)
        with self.assertRaises(alert.AlertError):
            alert.Trailer.parse([0]+[0]*64+[1, 1, 1])

    def test_invalid_dividers(self):
        for args in ((10, 23, 200, 16), (16, 5, 200, 16), (17, 6, 128, 32),
                     (17, 6, 256, 16), (17, 6, 128, 2), (17, 6, 80, 24)):
            with self.assertRaises(alert.AlertError, msg=str(args)):
                alert.Dividers(*args)

    def test_search(self):
        all_divs = list(clocks.clocks())
        self.assertEqual(len(all_divs), 15)
        self.assertTrue(all(d.up == 85000 for d in all_divs))
        self.assertEqual([d.d2 for d in clocks.candidates()], [18, 16, 15, 14, 12, 10, 9, 8, 6, 4, 3, 2])
        self.assertEqual(clocks.centre(85000), 288875)
        self.assertNotIn(722500, [d.down for d in all_divs])

    def test_both_directions(self):
        data = bytes(range(64))
        up = radsl.scramble(data, upstream=True)
        self.assertNotEqual(up, radsl.scramble(data))
        self.assertEqual(radsl.scramble(up, upstream=True), data)
        pair = clocks.train(qam.copper(4800), list(clocks.candidates())[-1])
        self.assertFalse(pair.down.upstream)
        self.assertTrue(pair.up.upstream)
        self.assertTrue(clocks.passes(pair.packets(5)))

    def test_verified_winner(self):
        rows = list(clocks.sweep(qam.copper(3000)))
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(len(r.bursts) == 2 for r in rows))
        self.assertEqual(clocks.winners(rows), (680000, 765000))

    def test_fresh_payload_can_veto(self):
        div = next(d for d in clocks.candidates() if d.down == 680000)
        link = clocks.train(qam.copper(3500), div)
        pairs = tuple(link.packets(i) for i in range(5, 9))
        self.assertTrue(clocks.Trial(680000, pairs[:2]).accepted)
        self.assertFalse(clocks.Trial(680000, pairs).accepted)
        self.assertTrue(pairs[-1][0].intact)
        self.assertEqual(pairs[-1][0].failed, 1)


class Duplex(unittest.TestCase):
    def test_converter_limits(self):
        data, clips = duplex.convert([0., 1., 0., -1.], [0.]*4, 10, 1)
        self.assertEqual(clips, 2)
        self.assertLess(data[1], 1)
        self.assertGreater(data[3], -1)
        with self.assertRaises(ValueError):
            duplex.convert([1.], [], 12, 5)

    def test_pre_adc_isolation(self):
        down, up = duplex.prepare(3000)
        self.assertEqual(len(down.launch)*8, len(up.launch))
        self.assertEqual(down.fs, up.fs)
        self.assertNotEqual(down.packet, up.packet)
        bad, clips = duplex.receive(down, up, 10, 20)
        self.assertFalse(bad.intact)
        self.assertEqual(clips, 0)
        for bits, isolation in ((12, 20), (10, 40)):
            got, _ = duplex.receive(down, up, bits, isolation)
            self.assertTrue(got.intact)
        self.assertTrue(duplex.receive(up, down, 10, 20)[0].intact)
