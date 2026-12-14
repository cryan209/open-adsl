import math
import statistics
import unittest

import adsl2plus_link as base
import bitloading
import dmt
import gdmt_data
import phy
import trellis
import vdsl2_init as init
import vdsl2_link as link
import vdsl2_messages as msg
import vdsl2_olr as olr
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
            remote=init.Config(trellis=False, depth=16, packets=cls.up_packets), superframes=1)
        cls.o, cls.r = cls.result.central, cls.result.remote

    def test_state_sequences(self):
        self.assertTrue(self.result.showtime)
        self.assertEqual([s for s, _, _ in self.o.states],
                         ["O-P-QUIET1", "O-P-CHANNEL-DISCOVERY1", "O-P-SYNCHRO1", "O-P-PERIODIC1",
                          "O-P-SYNCHRO2", "O-P-CHANNEL-DISCOVERY2", "O-P-SYNCHRO3",
                          "O-P-TRAINING1", "O-P-SYNCHRO4", "O-P-PILOT2", "O-P-TEQ", "O-P-PERIODIC2",
                          "O-P-TRAINING2", "O-P-SYNCHRO5", "O-P-MEDLEY", "O-P-SYNCHRO6",
                          "O-SHOWTIME"])
        self.assertEqual([s for s, _, _ in self.r.states],
                         ["R-P-QUIET1", "R-P-CHANNEL-DISCOVERY1", "R-P-SYNCHRO1", "R-P-PERIODIC1",
                          "R-P-SYNCHRO2", "R-P-CHANNEL-DISCOVERY2", "R-P-SYNCHRO3",
                          "R-P-QUIET2", "R-P-TRAINING1", "R-P-SYNCHRO4", "R-P-TEQ", "R-P-QUIET3",
                          "R-P-PERIODIC2", "R-P-TRAINING2", "R-P-SYNCHRO5", "R-P-MEDLEY",
                          "R-P-SYNCHRO6", "R-SHOWTIME"])
        o, r = durations(self.o), durations(self.r)
        self.assertEqual(o["O-P-QUIET1"], init.QUIET1)
        for e, side in ((o, "O"), (r, "R")):
            self.assertEqual(e[f"{side}-P-PERIODIC1"], init.PERIODIC)
            for n in (1, 2, 3, 4, 5, 6):
                self.assertEqual(e[f"{side}-P-SYNCHRO{n}"], 15)
        # O-IDLE (1500 to 2000 symbols) before O-SIGNATURE; R-IDLE (>= 512) before R-MSG 1.
        self.assertGreaterEqual(o["O-P-CHANNEL-DISCOVERY1"], init.O_IDLE)
        self.assertGreaterEqual(r["R-P-CHANNEL-DISCOVERY1"], init.R_IDLE)

    def test_training_durations(self):
        # 12.3.4.1: TEQ, EC and periodic stages from the O-PRM and R-PRM requests.
        o_prm, r_prm = self.r.got[msg.O_PRM], self.o.got[msg.R_PRM]
        self.assertEqual((o_prm.teq_o, o_prm.teq_r, o_prm.ec, o_prm.periodic), (64, 0, 0, 256))
        self.assertEqual((r_prm.teq_r, r_prm.teq_o, r_prm.ec, r_prm.periodic, r_prm.train_min),
                         (64, 0, 0, 256, 128))
        self.assertEqual(self.o.durations(), (64, 64, 0, 0, 256))
        self.assertEqual(self.r.durations(), self.o.durations())
        o, r = durations(self.o), durations(self.r)
        self.assertEqual(o["O-P-PILOT2"], 64)            # T_VTU-O_TEQ
        self.assertEqual(r["R-P-TEQ"], 64)
        self.assertEqual(o["O-P-TEQ"], 64)               # T_VTU-R_TEQ
        self.assertEqual(r["R-P-QUIET3"], 64)            # T_VTU-R_TEQ + T_VTU-O_EC
        self.assertEqual(o["O-P-PERIODIC2"], 256)
        self.assertEqual(r["R-P-PERIODIC2"], 256)
        self.assertNotIn("O-P-ECT", o)                   # T_VTU-O_EC = T_VTU-R_EC = 0.
        self.assertEqual(r["R-P-QUIET2"], init.R_QUIET2)
        self.assertLessEqual(r["R-P-QUIET2"], 4096)
        self.assertGreater(r["R-P-TRAINING1"], r_prm.train_min)
        # O-P-SYNCHRO 4 only after TMIN-R-P-Train R-P-TRAINING 1 symbols were received.
        start = next(i for s, i, _ in self.o.states if s == "O-P-SYNCHRO4")
        self.assertGreaterEqual(start, self.o.far["tmin"][1])

    def test_synchro_handovers(self):
        # R-P-SYNCHRO 1, 5 and 6 follow O's within 64 symbols of detection (12.3.3.1, 12.3.4.1,
        # 12.3.5.1); O-P-SYNCHRO 3 follows R-P-SYNCHRO 3 within 64 symbols.
        for e, key, state in ((self.r, "synchro1", "R-P-SYNCHRO1"),
                              (self.r, "synchro5", "R-P-SYNCHRO5"),
                              (self.r, "synchro", "R-P-SYNCHRO6"),
                              (self.o, "synchro3", "O-P-SYNCHRO3")):
            detected = e.far[key][1]
            start = next(i for s, i, _ in e.states if s == state)
            self.assertLessEqual(start - detected, init.SYNCHRO_LIMIT)
            self.assertGreaterEqual(start, detected)
        # R-P-SYNCHRO 4: between 48 and 64 symbols after detecting O-P-SYNCHRO 4.
        start = next(i for s, i, _ in self.r.states if s == "R-P-SYNCHRO4")
        self.assertTrue(48 <= start - self.r.far["synchro4"][1] <= 64)
        # O-P-SYNCHRO 5 at least 64 symbols after R-ACK.
        start = next(i for s, i, _ in self.o.states if s == "O-P-SYNCHRO5")
        self.assertGreaterEqual(start - self.o.far["r_ack"][1], init.TRAINING2_TAIL)

    def test_message_sequence(self):
        # Figures 12-6 and 12-10: AR mode for O-SIGNATURE and R-MSG 1, then RQ.
        def messages(e, phase):
            return [c for _, s, c in e.socs[phase].sent if s & 0x0F <= 1 and c != soc.ACK_SEG]
        self.assertEqual(messages(self.o, "cd1"), [msg.O_SIGNATURE])
        self.assertEqual(messages(self.r, "cd1"), [msg.R_MSG1])
        self.assertEqual(messages(self.o, "cd2"), [msg.O_UPDATE, msg.O_PRM, msg.O_ACK])
        self.assertEqual(messages(self.r, "cd2"), [msg.R_UPDATE, msg.R_PRM])
        self.assertEqual(messages(self.o, "tr"), [msg.O_TA_UPDATE])
        self.assertEqual(messages(self.r, "tr"), [msg.R_TA_UPDATE, msg.R_ACK])
        self.assertEqual(messages(self.o, "ca"), [msg.O_MSG1, msg.O_TPS, msg.O_PMS, msg.O_PMD])
        self.assertEqual(messages(self.r, "ca"), [msg.R_MSG2, msg.R_TPS_ACK, msg.R_PMS, msg.R_PMD])
        for e in (self.o, self.r):
            for phase in ("cd2", "tr", "ca"):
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
        # Training finds nothing left to correct (12.3.4.2).
        self.assertEqual(self.o.residual, 0)
        r_ta = self.o.got[msg.R_TA_UPDATE]
        self.assertEqual((r_ta.current, r_ta.correction), (init.ta_correction(delay, p.symbol), 0))
        self.assertEqual(self.r.got[msg.O_TA_UPDATE].correction, 0)
        self.assertEqual(self.o.bex(), (2, 2))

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
        # Then the pilot tone descriptor: a count and 12 bits per tone in pairs.
        pilots = len(self.r.choice.pilots)
        self.assertEqual(len(r_pmd), 2 + 2 * nsc + 3 * (-(-nsc // 2)) + 1 + 3 * (-(-pilots // 2))
                         + 1 + 2)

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

    def test_sync_symbols_and_pilot(self):
        # 10.2, 10.5: a sync symbol after every 256 data symbols; 10.4.5.1: the
        # VTU-R's showtime pilot tone carries 00 on every data symbol.
        for e in (self.o, self.r):
            self.assertGreaterEqual(e.monitor["sync"], 1)
            self.assertEqual(e.monitor["sync_errors"], 0)
        pilots = self.r.choice.pilots
        self.assertEqual(len(pilots), 1)
        self.assertEqual(self.o.got[msg.R_PMD].pilots, pilots)
        k = pilots[0]
        self.assertEqual(self.r.choice.table[k - 1].bits, 0)
        self.assertEqual(self.r.choice.table[k - 1].gain, bitloading.UNITY)
        self.assertLess(self.r.monitor["pilot_phase"], 0.05)
        self.assertEqual(self.o.choice.pilots, ())

    def test_no_bit_swaps_on_a_quiet_line(self):
        for e in (self.o, self.r):
            self.assertEqual(e.olr["requests"], 0)
            self.assertEqual(e.olr["syncflags"], 0)

    def test_showtime_packets(self):
        self.assertEqual(self.r.showtime_packets, self.down_packets)
        self.assertEqual(self.o.showtime_packets, self.up_packets)
        for e in (self.o, self.r):
            self.assertEqual(e.report.uncorrectable, 0)
            self.assertEqual(e.report.crc_errors, 0)
            self.assertEqual(e.ptm.crc_errors, 0)


class TimingFault(unittest.TestCase):
    """Upstream 40 samples late after SYNCHRO 3, and Bex 1: training puts it right."""

    @classmethod
    def setUpClass(cls):
        # Stop once O-MSG 1 has crossed O-P-MEDLEY.
        cls.result = init.initialize(remote=init.Config(timing_error=40, soc_bytes=1),
                                     limit=12600)
        cls.o, cls.r = cls.result.central, cls.result.remote

    def test_correction_measured_and_applied(self):
        self.assertEqual(self.o.residual, 40)
        self.assertEqual(self.r.got[msg.O_TA_UPDATE].correction, 40)
        self.assertEqual(self.o.pos % init.PROFILE.symbol, 0)
        self.assertEqual(self.r.ta_now, self.o.got[msg.R_TA_UPDATE].current + 40)

    def test_soc_octets_per_medley_symbol(self):
        # min(Bex-O, Bex-R) each way (Tables 12-41, 12-42).
        self.assertEqual(self.o.got[msg.R_TA_UPDATE].bex_down, 1)
        self.assertEqual(self.o.bex(), (1, 1))
        self.assertEqual(self.r.bex(), (1, 1))
        self.assertIn(msg.O_MSG1, self.r.got)


INTERFERER = ("down", 1, 1500.5, 35.0)    # Between subcarriers 1500 and 1501, DS2.


class BitSwap(unittest.TestCase):
    """13.4: an interferer appears on the downstream in showtime; the VTU-R
    moves bits off the subcarriers it hits with OLR Type 1 requests."""

    @classmethod
    def setUpClass(cls):
        cls.result = init.initialize(superframes=8, limit=60000, interferer=INTERFERER)
        cls.o, cls.r = cls.result.central, cls.result.remote

    def test_bits_move_off_the_interfered_subcarriers(self):
        before, after = self.r.choice.table, self.r.rx_table
        self.assertGreaterEqual(self.r.olr["rx_swaps"], 1)
        for k in (1500, 1501):
            self.assertLess(after[k - 1].bits, before[k - 1].bits)

    def test_syncflag_switches_both_ends_together(self):
        self.assertEqual(self.o.olr["syncflags"], self.r.olr["rx_swaps"])
        self.assertEqual(self.o.olr["tx_swaps"], self.r.olr["rx_swaps"])
        self.assertEqual(self.o.tx_table, self.r.rx_table)
        self.assertEqual(self.r.monitor["sync_errors"], 0)
        self.assertEqual(self.r.olr["unexpected_syncflags"], 0)

    def test_data_rate_unchanged(self):
        choice = self.r.choice
        self.assertEqual(olr.data_bits(self.r.rx_table, choice.order, choice.trellis),
                         olr.data_bits(choice.table, choice.order, choice.trellis))

    def test_no_errors_and_margins_restored(self):
        report = self.r.report
        self.assertEqual(report.crc_errors, 0)
        self.assertEqual(report.uncorrectable, 0)
        snr, table, choice = self.r.olr["snr"], self.r.rx_table, self.r.choice
        worst = min(olr.margin(snr[k], table[k - 1].bits, choice.trellis)
                    for k in snr if table[k - 1].bits)
        self.assertGreater(worst, choice.margin - 3.0 - 0.5)

    def test_requests_fit_one_segment(self):
        for changes in self.r.olr["changes"]:
            self.assertLessEqual(len(changes), olr.MAX_TONES)
        self.assertEqual(self.o.olr["requests"], 0)          # The upstream stayed quiet.


@unittest.skipUnless(dmt.native() is not None, "native kernels not built")
class UncodedBitSwap(unittest.TestCase):
    def test_17a_fused_matches_unfused_with_packets_across_switch(self):
        profile = phy.g993_2("17a", "998ADE17")
        # Fill the downstream long enough to span the last swap, and vary
        # every packet so missing, duplicated or reordered data is visible.
        downstream = [i.to_bytes(4, "big") + bytes(1514) for i in range(4000)]
        upstream = link.bench_packets(4, seed=2)
        snapshots = []
        for fused in (True, False):
            with self.subTest(fused=fused):
                result = init.initialize(
                    profile=profile, interferer=INTERFERER, superframes=8, limit=60000,
                    central=init.Config(trellis=False, fused_showtime=fused, packets=downstream),
                    remote=init.Config(trellis=False, fused_showtime=fused, packets=upstream))
                o, r = result.central, result.remote
                self.assertTrue(result.showtime)
                self.assertEqual(r.showtime_packets, downstream)
                self.assertEqual(o.showtime_packets, upstream)
                self.assertEqual(o.tx_table, r.rx_table)
                self.assertEqual(o.olr["tx_swaps"], r.olr["rx_swaps"])
                self.assertGreater(r.olr["rx_swaps"], 0)
                self.assertGreater(r.olr["packets_at_switch"], 0)
                self.assertLess(r.olr["packets_at_switch"], len(downstream))
                self.assertEqual(r.olr["errors_at_switch"], (0, 0))
                for endpoint in (o, r):
                    self.assertEqual((endpoint.report.crc_errors, endpoint.report.uncorrectable), (0, 0))
                    self.assertEqual((endpoint.monitor["sync_errors"], endpoint.monitor["monitor_errors"]), (0, 0))
                snapshots.append((result.symbols, o.states, r.states, r.rx_table, r.olr["changes"],
                                  r.olr["switched_at"], r.olr["packets_at_switch"], r.monitor, r.report, o.report))
        if len(snapshots) == 2:
            self.assertEqual(*snapshots)


class BitSwapFaults(unittest.TestCase):
    def test_lost_request_is_sent_again(self):
        # Table 11-1: no Syncflag within 400 ms, so the VTU-R sends it again.
        r = init.initialize(superframes=11, limit=60000, interferer=INTERFERER,
                            central=init.Config(drop_olr=1))
        o, r = r.central, r.remote
        self.assertEqual(o.olr["dropped"], 1)
        self.assertGreaterEqual(r.olr["resent"], 1)
        self.assertGreaterEqual(r.olr["rx_swaps"], 1)
        self.assertEqual(o.tx_table, r.rx_table)
        self.assertEqual(r.report.uncorrectable, 0)

    def test_deferred_request_keeps_the_table(self):
        r = init.initialize(superframes=5, limit=60000, interferer=INTERFERER,
                            central=init.Config(defer_olr=True))
        o, r = r.central, r.remote
        self.assertGreaterEqual(o.olr["defers_sent"], 1)
        self.assertGreaterEqual(r.olr["deferred"], 1)
        self.assertEqual((o.olr["syncflags"], r.olr["rx_swaps"]), (0, 0))
        self.assertEqual(r.rx_table, r.choice.table)
        self.assertEqual(o.tx_table, r.rx_table)


class Faults(unittest.TestCase):
    def test_phase_timeout(self):
        # 12.3.1: each phase has a 10 s time-out; here 0.5 s against 2012 symbols of
        # O-P-QUIET 1 and O-IDLE.
        with self.assertRaisesRegex(init.InitError, "VTU-O: channel discovery phase timed out"):
            init.initialize(central=init.Config(phase_timeout=0.5))

    def test_unscheduled_silence(self):
        # 12.3.1: 250 ms of unscheduled silence aborts. The VTU-R falls silent in
        # R-P-CHANNEL DISCOVERY 1, after the VTU-O has locked onto it.
        with self.assertRaisesRegex(init.InitError, "VTU-O: 250 ms of unscheduled silence"):
            init.initialize(remote=init.Config(mute_after=2400))

    def test_phases(self):
        self.assertEqual(init.phase_of("O-P-SYNCHRO3"), "channel discovery")
        self.assertEqual(init.phase_of("R-P-QUIET2"), "training")
        self.assertEqual(init.phase_of("O-P-PERIODIC2"), "training")
        self.assertEqual(init.phase_of("R-P-SYNCHRO6"), "channel analysis and exchange")
        self.assertIsNone(init.phase_of("O-SHOWTIME"))


class ShowtimeSymbolTests(unittest.TestCase):
    def test_prbs(self):
        # 10.3.3.1: d1..d23 = 1, dn = dn-18 xor dn-23, d1 extracted first.
        d = [None] + [1] * 23
        for n in range(24, 400):
            d.append(d[n - 18] ^ d[n - 23])
        self.assertEqual(init.ShowtimePrbs().take(399), d[1:400])

    def test_filler_and_pilot(self):
        # Monitored subcarriers (bi = 0, gi > 0) take 2 PRBS bits each in tone order,
        # v0 first; a pilot takes its 2 bits too but sends 00.
        table = [bitloading.Entry()] * 20
        table[4] = bitloading.Entry(0, 512)      # Subcarrier 5: monitored.
        table[6] = bitloading.Entry(4, 512)      # 7: loaded.
        table[8] = bitloading.Entry(0, 1024)     # 9: pilot, gain 2.
        order = (9, 5, 7)
        prbs, ref = init.ShowtimePrbs(), init.ShowtimePrbs()
        points = init.fill_points(prbs, table, order, {9})
        bits = ref.take(4)
        self.assertEqual(set(points), {5, 9})
        self.assertEqual(points[9], gdmt_data.modulate(0, 2) * 2)
        self.assertEqual(points[5], gdmt_data.modulate(bits[3] << 1 | bits[2], 2))
        self.assertEqual(prbs.take(8), ref.take(8))

    def test_sync_symbol(self):
        # 10.5.1: 11 on every MEDLEY subcarrier with gi > 0, reset scrambler, scaled by gi.
        table = [bitloading.Entry(2, 512)] * 50
        table[9] = bitloading.Entry(0, 0)
        tones = range(5, 30)
        points = init.sync_points(table, tones, 64)
        reset = soc.rotations(0, tones, 64, reset=True)
        self.assertNotIn(10, points)
        self.assertEqual(points[7], soc.point(3) * reset[7])

    def test_choice_with_pilot(self):
        tones = base.tones_of("down", init.PROFILE)
        snr = {k: (50.0 if k % 7 else 0.0) for k in tones}
        choice = init.choose(snr, tones, init.PROFILE, 6.0, True, 8, "down", pilots=(100,))
        self.assertEqual(choice.pilots, (100,))
        self.assertEqual(choice.table[99], bitloading.Entry(0, bitloading.UNITY))
        # Zero-bit MEDLEY subcarriers stay monitored at unity gain.
        self.assertEqual(choice.table[7 * 20 - 1], bitloading.Entry(0, bitloading.UNITY))
        self.assertEqual(choice.table[0], bitloading.Entry())       # Outside MEDLEY.


class TrainingSignalTests(unittest.TestCase):
    def test_training1_prbs(self):
        # 12.3.4.3.1.1: the quadrant scrambler's PRBS from all ones, 8 bits a symbol.
        reg, bits = [1] * 11, []
        for _ in range(8 * 300):
            d = reg[8] ^ reg[10]
            bits.append(d)
            reg.insert(0, d)
            reg.pop()
        for j in (0, 1, 255, 299):
            self.assertEqual(init.training1_octet(j)[0],
                             sum(bits[8 * j + i] << i for i in range(8)))

    def test_r_training1_mapping(self):
        # Table 12-45: 01, 11, 11, 10 on 10n+1, 3, 5, 7; 00 on even subcarriers and 10n+9.
        values = soc.values(init.R_TRAINING1, range(870, 890))
        self.assertEqual([values[k] for k in (871, 873, 875, 877, 879, 870, 872)],
                         [0b01, 0b11, 0b11, 0b10, 0, 0, 0])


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
