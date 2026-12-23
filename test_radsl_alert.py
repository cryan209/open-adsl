import unittest

from tools import early_qam as qam, radsl_alert as alert


class Alert(unittest.TestCase):
    def test_pn_period_and_correlation(self):
        p = alert.PN
        self.assertEqual(p[:6], (-1, -1, -1, -1, -1, 1))
        self.assertEqual(sum(p), 1)
        self.assertEqual([sum(x*y for x, y in zip(p, p[j:]+p[:j])) for j in range(63)],
                         [63]+[-1]*62)

    def test_trailer(self):
        for clock in range(7):
            for db, field in ((0, 0), (6, 8), (12, 4), (18, 12)):
                t = alert.Trailer(clock, 127, True, db, 3)
                self.assertEqual(t.octets()[0], 0x90 | field)
                self.assertEqual(len(t.bits()), 68)
                self.assertEqual(alert.Trailer.parse(t.bits()), t)
        poll = alert.Trailer(6, 96)
        self.assertEqual(poll.octets().hex(), '808086e080808000')
        self.assertEqual(alert.respond(poll, 32).octets().hex(), '908085a080808000')
        with self.assertRaisesRegex(alert.AlertError, 'no shared'):
            alert.respond(poll, 1)

    def test_single_errors_and_bad_continuation(self):
        t = alert.Trailer(6, 96)
        for i in range(68):
            seq = t.bits()
            seq[i] ^= 1
            with self.assertRaises(alert.AlertError):
                alert.Trailer.parse(seq)
        seq = t.bits()
        seq[8] ^= 1
        seq[65] ^= 1
        with self.assertRaisesRegex(alert.AlertError, 'continuation'):
            alert.Trailer.parse(seq)

    def test_phase_and_polarity(self):
        t = alert.Trailer(5, 32)
        wave = [-.3j*z for z in alert.symbols(t)]
        self.assertEqual(len(wave), 8064)
        for offset in (0, 1, 31, 62, 63, 90, 128):
            self.assertEqual(alert.acquire([0]*offset+wave+[0]*(128-offset)), (offset, t))
        with self.assertRaises(alert.AlertError):
            alert.acquire([0]*8192)
        with self.assertRaises(alert.AlertError):
            alert.acquire(wave[:-1])

    def test_sampled_clocks(self):
        a, poll, b, reply = alert.exchange(qam.copper(3000), alert.Trailer(6, 96), 32)
        self.assertEqual((a, b), (49, 54))
        self.assertEqual((poll.clock, reply.clock), (6, 5))
        self.assertTrue(reply.reply)

    def test_probe_fallback(self):
        first, second = alert.attempts(qam.copper(4500))
        self.assertEqual(first[3].clock, 6)
        self.assertGreater(first[4].errors, 0)
        self.assertEqual(first[5].errors, 0)
        self.assertEqual(second[1].capabilities, 32)
        self.assertEqual(second[3].clock, 5)
        self.assertEqual(second[4].errors+second[5].errors, 0)

    def test_figure_66(self):
        labels = qam.s5_labels()
        self.assertEqual(sorted(labels), list(range(16)))
        grid = {complex(round(p.real), round(p.imag)): labels[i]
                for i, z in enumerate(qam.encode(range(16), 4)) for p in [z*qam.scale(4)]}
        self.assertEqual([grid[x+3j] for x in (-3, -1, 1, 3)], [7, 6, 2, 3])
        self.assertEqual(grid[1-1j], 8)

    def test_table_two(self):
        self.assertEqual(qam.TR59[170000], 340000)
        rows, dmt = qam.comparison(qam.copper(3000), tr59=True)
        self.assertEqual(len(rows), 5)
        self.assertEqual(max(rows)[:3], (4080000, 680000, 6))
        self.assertEqual(dmt, 6748000)
