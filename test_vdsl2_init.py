import math
import statistics
import unittest

import adsl2plus_link as base
import trellis
import vdsl2_init as init
import vdsl2_link as link
import vdsl2_messages as msg
import vdsl2_soc as soc


def durations(endpoint):
    """{state: symbols} from an endpoint's transmit log."""
    states = endpoint.states
    out = {name: nxt[1] - i for (name, i, _), nxt in zip(states, states[1:])}
    out[states[-1][0]] = endpoint.tx_count - states[-1][1]
    return out


class ShortLoop(unittest.TestCase):
    """One 8b initialization on 500 m of 26 AWG, shared by the tests."""

    @classmethod
    def setUpClass(cls):
        cls.down_packets = link.bench_packets(2, seed=1)
        cls.up_packets = link.bench_packets(2, seed=2)
        cls.result = init.initialize(
            central=init.Config(margin_db=6.0, up_margin_db=8.0, packets=cls.down_packets),
            remote=init.Config(trellis=False, depth=16, packets=cls.up_packets))
        cls.o, cls.r = cls.result.central, cls.result.remote

    def test_state_sequences(self):
        self.assertTrue(self.result.showtime)
        self.assertEqual([s for s, _, _ in self.o.states],
                         ["TRAIN", "SEGUE", "O-P-MEDLEY", "O-P-SYNCHRO6", "O-SHOWTIME"])
        self.assertEqual([s for s, _, _ in self.r.states],
                         ["TRAIN", "SEGUE", "R-P-MEDLEY", "R-P-SYNCHRO6", "R-SHOWTIME"])
        self.assertEqual(durations(self.o)["O-P-SYNCHRO6"], 15)
        self.assertEqual(durations(self.r)["R-P-SYNCHRO6"], 15)

    def test_r_synchro_follows_o_synchro(self):
        # 12.3.5.1: R-P-SYNCHRO 6 within 64 symbols of detecting O-P-SYNCHRO 6.
        detected = self.r.far["synchro"][1]
        start = next(i for s, i, _ in self.r.states if s == "R-P-SYNCHRO6")
        self.assertLessEqual(start - detected, init.SYNCHRO_LIMIT)
        self.assertGreaterEqual(start, detected)

    def test_message_sequence(self):
        # Figure 12-10, each message acknowledged by the reply (RQ mode).
        messages = lambda e: [c for _, s, c in e.soc.sent if s & 0x0F <= 1 and c != soc.ACK_SEG]
        self.assertEqual(messages(self.o), [msg.O_MSG1, msg.O_TPS, msg.O_PMS, msg.O_PMD])
        self.assertEqual(messages(self.r), [msg.R_MSG2, msg.R_TPS_ACK, msg.R_PMS, msg.R_PMD])
        for e in (self.o, self.r):
            indices = [i for i, _, c in e.soc.sent]
            self.assertEqual(indices, list(range(1, len(indices) + 1)))
            self.assertNotIn(soc.REPEAT_REQUEST, [c for _, _, c in e.soc.sent])

    def test_large_messages_are_segmented(self):
        r_pmd = self.r.sent[msg.R_PMD].encode()
        count = -(-len(r_pmd) // soc.MAX_PAYLOAD)
        self.assertGreater(count, 1)
        segs = [s for _, s, c in self.r.soc.sent if s >> 4 == count]
        self.assertEqual(segs, [count << 4 | n for n in range(1, count + 1)])
        acks = [c for _, _, c in self.o.soc.sent if c == soc.ACK_SEG]
        self.assertEqual(len(acks), count - 1)
        # Table 12-65: 2 NSCds + 3 ceil(NSCds / 2) table octets.
        nsc = len(base.tones_of("down", init.PROFILE))
        self.assertEqual(len(r_pmd), 2 + 2 * nsc + 3 * (-(-nsc // 2)) + 1 + 1 + 2)

    def test_configuration_matches_both_ends(self):
        for rx, tx, pms, pmd in ((self.r, self.o, msg.R_PMS, msg.R_PMD),
                                 (self.o, self.r, msg.O_PMS, msg.O_PMD)):
            choice = rx.choice
            got_pmd, got_pms = tx.got[pmd], tx.got[pms]
            self.assertEqual(init.table_from(got_pmd, tx.tx_tones, init.PROFILE), choice.table)
            self.assertEqual(got_pmd.order, choice.order)
            self.assertEqual(got_pmd.trellis, choice.trellis)
            self.assertEqual(got_pms.paths[0], choice.path)
            self.assertEqual(sorted(choice.order), list(tx.tx_tones))
        # Each receiver configures its own direction from its own Config.
        self.assertFalse(self.r.choice.trellis)
        self.assertTrue(self.o.choice.trellis)
        self.assertGreaterEqual(self.r.choice.path.d, 16)
        self.assertLess(self.o.choice.path.d, 16)
        self.assertEqual(self.r.got[msg.O_MSG1].tarsnrm, 60)

    def test_margins_meet_targets(self):
        self.assertGreaterEqual(self.r.choice.snrm, 6.0)
        self.assertGreaterEqual(self.o.choice.snrm, 8.0)

    def test_snr_estimate(self):
        for rx, line in ((self.r, self.o.line_out), (self.o, self.r.line_out)):
            psd = link.transmit_psd(rx.rx_dir, init.PROFILE)
            errors = [rx.snr[k] - (20 * math.log10(line.gain[k]) + psd + 140.0)
                      for k in rx.choice.order if rx.choice.table[k - 1].bits]
            self.assertLess(abs(statistics.median(errors)), 1.0)

    def test_showtime_packets(self):
        self.assertEqual(self.r.showtime_packets, self.down_packets)
        self.assertEqual(self.o.showtime_packets, self.up_packets)
        for e in (self.o, self.r):
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertEqual(e.ptm.crc_errors, 0)


class ChoiceTests(unittest.TestCase):
    def test_not_feasible(self):
        tones = base.tones_of("down", init.PROFILE)
        choice = init.choose({k: 5.0 for k in tones}, tones, init.PROFILE, 6.0, True, 8, "down")
        self.assertIsNone(choice.path)
        self.assertEqual(choice.status, msg.NOT_FEASIBLE)

    def test_tone_ordering_puts_unloaded_tones_first(self):
        tones = base.tones_of("up", init.PROFILE)
        snr = {k: (50.0 if k % 3 else 0.0) for k in tones}
        choice = init.choose(snr, tones, init.PROFILE, 6.0, True, 8, "up")
        zeros = [k for k in tones if k % 3 == 0]
        self.assertEqual(list(choice.order[:len(zeros)]), zeros)
        bits = {k: e.bits for k, e in enumerate(choice.table, 1)}
        self.assertEqual(choice.path.l, trellis.data_bits(bits, trellis.G993Order(choice.order)))


if __name__ == "__main__":
    unittest.main()
