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
                         ["O-P-QUIET1", "O-P-CHANNEL-DISCOVERY1", "O-P-SYNCHRO1", "O-P-PERIODIC1",
                          "O-P-SYNCHRO2", "O-P-CHANNEL-DISCOVERY2", "O-P-SYNCHRO3", "O-P-MEDLEY",
                          "O-P-SYNCHRO6", "O-SHOWTIME"])
        self.assertEqual([s for s, _, _ in self.r.states],
                         ["R-P-QUIET1", "R-P-CHANNEL-DISCOVERY1", "R-P-SYNCHRO1", "R-P-PERIODIC1",
                          "R-P-SYNCHRO2", "R-P-CHANNEL-DISCOVERY2", "R-P-SYNCHRO3", "R-P-MEDLEY",
                          "R-P-SYNCHRO6", "R-SHOWTIME"])
        o, r = durations(self.o), durations(self.r)
        self.assertEqual(o["O-P-QUIET1"], init.QUIET1)
        for e, side in ((o, "O"), (r, "R")):
            self.assertEqual(e[f"{side}-P-PERIODIC1"], init.PERIODIC)
            for n in (1, 2, 3, 6):
                self.assertEqual(e[f"{side}-P-SYNCHRO{n}"], 15)
        # O-IDLE (1500 to 2000 symbols) before O-SIGNATURE; R-IDLE (>= 512) before R-MSG 1.
        self.assertGreaterEqual(o["O-P-CHANNEL-DISCOVERY1"], init.O_IDLE)
        self.assertGreaterEqual(r["R-P-CHANNEL-DISCOVERY1"], init.R_IDLE)

    def test_synchro_handovers(self):
        # R-P-SYNCHRO 1 and 6 follow O's within 64 symbols of detection (12.3.3.1, 12.3.5.1);
        # O-P-SYNCHRO 3 follows R-P-SYNCHRO 3 within 64 symbols.
        for e, key, state in ((self.r, "synchro1", "R-P-SYNCHRO1"),
                              (self.r, "synchro", "R-P-SYNCHRO6"),
                              (self.o, "synchro3", "O-P-SYNCHRO3")):
            detected = e.far[key][1]
            start = next(i for s, i, _ in e.states if s == state)
            self.assertLessEqual(start - detected, init.SYNCHRO_LIMIT)
            self.assertGreaterEqual(start, detected)

    def test_message_sequence(self):
        # Figures 12-6 and 12-10: AR mode for O-SIGNATURE and R-MSG 1, then RQ.
        def messages(e, phase):
            return [c for _, s, c in e.socs[phase].sent if s & 0x0F <= 1 and c != soc.ACK_SEG]
        self.assertEqual(messages(self.o, "cd1"), [msg.O_SIGNATURE])
        self.assertEqual(messages(self.r, "cd1"), [msg.R_MSG1])
        self.assertEqual(messages(self.o, "cd2"), [msg.O_UPDATE, msg.O_PRM, msg.O_ACK])
        self.assertEqual(messages(self.r, "cd2"), [msg.R_UPDATE, msg.R_PRM])
        self.assertEqual(messages(self.o, "ca"), [msg.O_MSG1, msg.O_TPS, msg.O_PMS, msg.O_PMD])
        self.assertEqual(messages(self.r, "ca"), [msg.R_MSG2, msg.R_TPS_ACK, msg.R_PMS, msg.R_PMD])
        for e in (self.o, self.r):
            for phase in ("cd2", "ca"):
                channel = e.socs[phase]
                indices = [i for i, _, c in channel.sent]
                self.assertEqual(indices, list(range(1, len(indices) + 1)))
                self.assertNotIn(soc.REPEAT_REQUEST, [c for _, _, c in channel.sent])

    def test_signature_describes_the_band_plan(self):
        sig = self.r.got[msg.O_SIGNATURE]
        self.assertEqual(msg.tones_in(sig.supported_down), base.tones_of("down", init.PROFILE))
        self.assertEqual(msg.tones_in(sig.supported_up), base.tones_of("up", init.PROFILE))
        flat = link.transmit_psd("down", init.PROFILE)
        self.assertAlmostEqual(msg.psd_at(sig.cdpsd_down, 1000), flat, delta=0.1)
        self.assertAlmostEqual(msg.psd_at(sig.psdmask_down, 1000), flat + 3.5, delta=0.1)
        self.assertEqual((sig.prefix, sig.window), (init.PROFILE.prefix, 0))

    def test_electrical_length(self):
        # ELE-M0 from the received O-P-CHANNEL DISCOVERY level against the loop itself.
        p = init.PROFILE
        truth = init.electrical_length(
            {k: -20 * math.log10(g) for k, g in self.o.line_out.gain.items()
             if g > 1e-3}, p)
        self.assertAlmostEqual(self.r.ele, truth, delta=0.5)
        self.assertEqual(self.r.sent[msg.R_MSG1].ele, round(10 * self.r.ele))
        self.assertEqual(self.r.got[msg.O_UPDATE].final_ele, self.o.got[msg.R_MSG1].ele)

    def test_timing_advance(self):
        # After R-P-SYNCHRO 3 upstream symbols reach the VTU-O on its own symbol grid.
        p = init.PROFILE
        offset = self.o.pos % p.symbol
        self.assertLessEqual(min(offset, p.symbol - offset), 2)
        delay = 2 * 3000 % p.symbol
        self.assertEqual(self.r.got[msg.O_UPDATE].ta_correction,
                         init.ta_correction(delay, p.symbol))

    def test_medley_sets_from_periodic_snr(self):
        up = self.o.got[msg.R_PRM].medley_up
        down = self.r.got[msg.O_PRM].medley_down
        self.assertEqual(self.o.rx_tones, msg.tones_in(up))
        self.assertEqual(self.r.rx_tones, msg.tones_in(down))
        update = self.r.got[msg.O_UPDATE]
        self.assertTrue(all(update.lowest_up <= k <= update.highest_up for k in self.o.rx_tones))
        # R-UPDATE: the downstream subcarriers PERIODIC 1 showed good for 2 bits at TARSNRMds.
        good = init.usable(self.r.cd_snr, self.r.supported_rx, 6.0)
        r_update = self.o.got[msg.R_UPDATE]
        self.assertEqual((r_update.lowest_down, r_update.highest_down), (min(good), max(good)))
        for e in (self.o, self.r):
            self.assertTrue(set(e.rx_tones) <= set(e.supported_rx))

    def test_large_messages_are_segmented(self):
        r_pmd = self.r.sent[msg.R_PMD].encode()
        count = -(-len(r_pmd) // soc.MAX_PAYLOAD)
        self.assertGreater(count, 1)
        segs = [s for _, s, c in self.r.socs["ca"].sent if s >> 4 == count]
        self.assertEqual(segs, [count << 4 | n for n in range(1, count + 1)])
        acks = [c for _, _, c in self.o.socs["ca"].sent if c == soc.ACK_SEG]
        self.assertEqual(len(acks), count - 1)
        # Table 12-65: 2 NSCds + 3 ceil(NSCds / 2) table octets.
        nsc = len(self.r.rx_tones)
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
        for rx, tx in ((self.r, self.o), (self.o, self.r)):
            line = tx.line_out
            errors = [rx.snr[k] - (20 * math.log10(line.gain[k]) + msg.psd_at(tx.tx_psd, k) + 140.0)
                      for k in rx.choice.order if rx.choice.table[k - 1].bits]
            self.assertLess(abs(statistics.median(errors)), 1.0)

    def test_showtime_packets(self):
        self.assertEqual(self.r.showtime_packets, self.down_packets)
        self.assertEqual(self.o.showtime_packets, self.up_packets)
        for e in (self.o, self.r):
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertEqual(e.ptm.crc_errors, 0)


class UpboTests(unittest.TestCase):
    def test_upbo_mask(self):
        # 7.2.1.3.2.2: UPBOMASK = -a - b sqrt(f) + kl0 sqrt(f) + 3.5, kl0 below 1.8 taken as 1.8.
        self.assertAlmostEqual(init.upbo_mask(10.0, 53.0, 16.2, 4.0), -53 - 32.4 + 20 + 3.5)
        self.assertEqual(init.upbo_mask(0.5, 53.0, 16.2, 4.0), init.upbo_mask(1.8, 53.0, 16.2, 4.0))

    def test_upstream_psd(self):
        p = init.PROFILE
        tones = base.tones_of("up", p)
        bands = init.upbo_bands(tones, p)
        self.assertEqual(len(bands), len(msg.bands_of(tones)) - 1)     # All but US0.
        flat = link.transmit_psd("up", p)
        off = init.upstream_psd(tones, p, flat, None, 10.0)
        self.assertEqual({v for _, v in off}, {math.floor(10 * flat)})
        upbo = ((53.0, 16.2),) * len(bands)
        on = init.upstream_psd(tones, p, flat, upbo, 5.0)
        k = bands[0][1]
        f = k * p.spacing / 1e6
        self.assertAlmostEqual(msg.psd_at(on, k), min(flat, init.upbo_mask(5.0, 53.0, 16.2, f) - 3.5),
                               delta=0.1)
        # Longer loops back off less.
        self.assertGreater(msg.psd_at(init.upstream_psd(tones, p, flat, upbo, 40.0), k),
                           msg.psd_at(on, k))

    def test_ta_correction(self):
        self.assertEqual(init.ta_correction(100, 4416), 100)
        self.assertEqual(init.ta_correction(4400, 4416), -16)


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
