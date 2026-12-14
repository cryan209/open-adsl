import unittest

import adsl2_init as init
import adsl2_messages as msg
import adsl2plus_link as link

SYMBOL, N = init.SYMBOL, init.N
C_DISCOVERY = ["C-QUIET1", "C-COMB1", "C-QUIET2", "C-COMB2", "C-QUIET3", "C-COMB3", "C-ICOMB2",
               "C-MSG-FMT", "C-MSG-PCB", "C-QUIET4"]
R_DISCOVERY = ["R-QUIET1", "R-COMB1", "R-QUIET2", "R-COMB2", "R-QUIET3", "R-COMB3", "R-ICOMB2",
               "R-MSG-FMT", "R-MSG-PCB"]


def durations(endpoint):
    """{state: (symbols, start sample)} from an endpoint's transmit log."""
    states = endpoint.states
    out = {}
    for (name, i, t), nxt in zip(states, states[1:]):
        out[name] = (nxt[1] - i, t)
    name, i, t = states[-1]
    out[name] = (endpoint.tx_count - i, t)
    return out


class InitScenario:
    """One initialization shared by a test class."""
    kwargs = {}
    central = {}
    remote = {}

    @classmethod
    def setUpClass(cls):
        cls.c_packets = link.bench_packets(cls.central.pop("count", 2), seed=1)
        cls.r_packets = link.bench_packets(cls.remote.pop("count", 2), seed=2)
        cls.result = init.initialize(
            central=init.Config(packets=cls.c_packets, **cls.central),
            remote=init.Config(packets=cls.r_packets, **cls.remote), **cls.kwargs)
        cls.c, cls.r = cls.result.central, cls.result.remote
        cls.cd, cls.rd = durations(cls.c), durations(cls.r)

    def test_state_sequences(self):
        self.assertTrue(self.result.showtime)
        self.assertEqual([s for s, _, _ in self.c.states],
                         C_DISCOVERY + ["C-REVERB1", "C-TREF1", "C-REVERB2", "C-ECT", "C-REVERB3",
                          self.c_tref2_state, "C-REVERB4", "C-SEGUE1", "C-MSG1", "C-REVERB5", "C-SEGUE2", "C-MEDLEY",
                          "C-EXCHMARKER", "C-MSG2", "C-REVERB6", "C-SEGUE3", "C-PARAMS", "C-REVERB7",
                          "C-SEGUE4", "C-SHOWTIME"])
        self.assertEqual([s for s, _, _ in self.r.states],
                         R_DISCOVERY + ["R-REVERB1"] + self.r_quiet4_state + [
                          "R-REVERB2", "R-QUIET5", "R-REVERB3", "R-ECT", "R-REVERB4", "R-SEGUE1",
                          "R-REVERB5", "R-SEGUE2", "R-MSG1", "R-MEDLEY",
                          "R-EXCHMARKER", "R-MSG2", "R-REVERB6", "R-SEGUE3", "R-PARAMS", "R-REVERB7",
                          "R-SEGUE4", "R-SHOWTIME"])

    c_tref2_state = "C-TREF2"
    r_quiet4_state = []

    def lengths(self):
        """LEN_R-REVERB1, LEN_R-QUIET4, LEN_C-TREF1 and LEN_C-REVERB4 as both ends agreed."""
        c_fmt, r_fmt = self.r.far["c_fmt"][0], self.c.far["r_fmt"][0]
        return ((592 if c_fmt.r_reverb1 or r_fmt.r_reverb1 else 272), 512 * c_fmt.r_quiet4,
                512 * r_fmt.c_tref1, (1024 if c_fmt.c_reverb4 or r_fmt.c_reverb4 else 256))

    def test_discovery_and_training_fixed_lengths(self):
        c, r = self.cd, self.rd
        r_fmt = self.c.far["r_fmt"][0]
        len_r1, len_q4, _, len_c4 = self.lengths()
        for name, count in (("COMB1", 128), ("COMB3", 64), ("ICOMB2", 10), ("MSG-FMT", 96)):
            self.assertEqual((c["C-" + name][0], r["R-" + name][0]), (count, count), name)
        self.assertEqual((c["C-QUIET2"][0], c["C-COMB2"][0], r["R-COMB2"][0]), (256, 1024, 256))
        self.assertEqual(c["C-MSG-PCB"][0], 96 + (3 * 32 if self.c.c_fmt.blackout else 0))
        self.assertEqual(r["R-MSG-PCB"][0], 144 + (3 * 512 if r_fmt.blackout else 0))
        self.assertEqual(c["C-REVERB1"][0], len_r1 + len_q4 - 80)              # 8.13.4.1.1
        self.assertEqual(r["R-REVERB1"][0], len_r1)
        if len_q4:
            self.assertEqual(r["R-QUIET4"][0], len_q4)
        self.assertEqual((c["C-REVERB2"][0], c["C-ECT"][0], c[self.c_tref2_state][0]), (64, 512, 576))
        self.assertEqual((c["C-REVERB4"][0], c["C-SEGUE1"][0]), (len_c4, 10))
        self.assertEqual((r["R-REVERB3"][0], r["R-ECT"][0], r["R-SEGUE1"][0]), (64, 512, 10))
        # Discovery and training symbols carry no cyclic prefix.
        self.assertEqual(c["C-MSG1"][1] - c["C-QUIET1"][1], N * sum(
            c[s][0] for s in c if c[s][1] < c["C-MSG1"][1]))

    def test_discovery_and_training_hand_overs(self):
        c, r = self.cd, self.rd
        _, _, len_tref1, len_c4 = self.lengths()
        after = lambda mine, theirs: (mine[1] - theirs[1]) / N
        bounds = {"C-QUIET1": (512, 4204), "C-QUIET3": (256, 906), "C-QUIET4": (314, 474 + 3 * 512),
                  "C-TREF1": (len_tref1, 15872), "C-REVERB3": (448, 15936),
                  "R-QUIET1": (640, 4396), "R-QUIET2": (64 + 1024, 714 + 1024), "R-QUIET3": (266, 410 + 96),
                  "R-REVERB2": (432, 15888), "R-QUIET5": (1024, 16384),
                  "R-REVERB4": (len_c4, len_c4 + 80)}
        for name, (low, high) in bounds.items():
            length = (c if name[0] == "C" else r)[name][0]
            self.assertTrue(low <= length <= high, f"{name}: {length}")
        self.assertEqual(c["C-TREF1"][0] % 512, 0)
        self.assertEqual(r["R-QUIET5"][0] % 512, 0)
        self.assertTrue(0 < after(r["R-COMB1"], c["C-QUIET2"]) <= 64)          # 8.13.3.2.1
        self.assertTrue(0 < after(r["R-COMB2"], c["C-QUIET3"]) <= 64)          # 8.13.3.2.3
        self.assertTrue(0 < after(c["C-COMB3"], r["R-QUIET3"]) <= 64)          # 8.13.3.1.7
        self.assertTrue(0 < after(r["R-COMB3"], c["C-QUIET4"]) <= 80)          # 8.13.3.2.7
        self.assertTrue(0 < after(c["C-REVERB1"], r["R-REVERB1"]) <= 80)       # 8.13.3.1.12
        self.assertTrue(0 < after(r["R-QUIET5"], c["C-REVERB2"]) <= 64)        # 8.13.4.2.3
        self.assertTrue(0 < after(c[self.c_tref2_state], r["R-REVERB3"]) <= 64)  # 8.13.4.1.5
        # The ATU-C estimates the upstream channel from symbolcount LEN_C-TREF1 - 512.
        self.assertGreaterEqual(self.c.far["up_estimate"][1],
                                self.c.states[[s for s, _, _ in self.c.states].index("C-TREF1")][1]
                                + len_tref1 - 512)

    def test_discovery_messages_cross_intact(self):
        self.assertEqual(self.r.far["c_fmt"][0], self.c.c_fmt)
        self.assertEqual(self.r.far["c_pcb"][0], self.c.c_pcb)
        self.assertEqual(self.c.far["r_fmt"][0], self.r.r_fmt)
        self.assertEqual(self.c.far["r_pcb"][0], self.r.r_pcb)

    def test_pilot(self):
        pilot = self.r.pilot
        self.assertEqual(self.c.pilot, pilot)
        self.assertIn(pilot, msg.C_COMB_TONES)
        self.assertIn(pilot, self.r.rx_tones)
        self.assertEqual(self.r.far["down_params"][0].table[pilot - 1].bits, 0)
        self.assertNotIn(pilot, self.c.far["r_msg2"][0])        # Not a C-PARAMS subcarrier.

    def test_fixed_state_lengths(self):
        c, r = self.cd, self.rd
        medley = msg.len_medley(self.c.c_msg1, self.r.r_msg1)
        self.assertEqual(c["C-MSG1"][0], 240)                        # Table 8-37.
        self.assertEqual(r["R-MSG1"][0], 80)                         # Table 8-38.
        self.assertEqual((c["C-MEDLEY"][0], r["R-MEDLEY"][0]), (medley, medley))
        self.assertEqual((c["C-EXCHMARKER"][0], r["R-EXCHMARKER"][0]), (64, 64))
        self.assertEqual(c["C-MSG2"][0], 32 + 16)                    # NSCus + 16.
        self.assertEqual(r["R-MSG2"][0], 512 + 16)                   # NSCds + 16 (G.992.5).
        for name in ("SEGUE2", "SEGUE3", "SEGUE4"):
            self.assertEqual((c["C-" + name][0], r["R-" + name][0]), (10, 10))
        self.assertEqual(c["C-PARAMS"][0], msg.params_length(32, self.c.far["r_msg2"][0]))
        self.assertEqual(r["R-PARAMS"][0], msg.params_length(512, self.r.far["c_msg2"][0]))

    def test_variable_states_and_hand_overs(self):
        c, r = self.cd, self.rd
        after = lambda mine, theirs: (mine[1] - theirs[1]) / SYMBOL
        self.assertTrue(10 <= c["C-REVERB5"][0] <= 218 + 80)
        self.assertTrue(10 <= r["R-REVERB5"][0] <= 192 + 240)
        self.assertTrue(0 < after(r["R-SEGUE2"], c["C-REVERB5"]) <= 128)   # 8.13.5.2.1
        self.assertTrue(0 < after(c["C-SEGUE2"], r["R-MEDLEY"]) <= 80)     # 8.13.5.1.2
        self.assertTrue(246 - 32 <= c["C-REVERB6"][0] <= 2246 - 32)
        self.assertTrue(80 <= r["R-REVERB6"][0] <= 2000)
        self.assertTrue(80 <= after(c["C-SEGUE3"], r["R-REVERB6"]) <= 2000)  # 8.13.6.1.2
        first, second = sorted((("C", c["C-REVERB7"]), ("R", r["R-REVERB7"])), key=lambda x: x[1][1])
        end = {"C": c["C-SEGUE4"], "R": r["R-SEGUE4"]}
        # The later one sends 128..2048; the earlier waits for it, then 128..2048 more.
        self.assertTrue(128 <= second[1][0] <= 2048)
        self.assertTrue(128 <= after(end[first[0]], second[1]) <= 2048)

    def test_parameters_cross_intact(self):
        self.assertEqual(self.c.far["r_params"][0], self.r.far["down_params"][0])
        self.assertEqual(self.r.far["c_params"][0], self.c.far["up_params"][0])
        self.assertEqual(self.r.far["c_msg1"][0], self.c.c_msg1)
        self.assertEqual(self.c.far["r_msg1"][0], self.r.r_msg1)
        down = self.r.far["down_params"][0]
        self.assertGreaterEqual(down.snrm, self.c.c_msg1.tarsnrm)      # TARSNRMds honoured.
        for e in (self.c, self.r):
            p = e.far["up_params" if e.side == "C" else "down_params"][0]
            self.assertEqual(p.framing.problems(e.rx_dir, msg.NSC[e.rx_dir], msg_min=6000), [])

    def test_showtime_packets(self):
        self.assertEqual(self.r.showtime_packets, self.c_packets)
        self.assertEqual(self.c.showtime_packets, self.r_packets)
        for e in (self.c, self.r):
            self.assertEqual((e.report.crc_errors, e.report.uncorrectable), (0, 0))


class ShortLoopTrellis(InitScenario, unittest.TestCase):
    kwargs = dict(metres=1500, noise_psd=-125.0)
    central = dict(trellis=True, depth=8)
    remote = dict(trellis=True, depth=16)

    def test_downstream_uses_the_adsl2plus_band(self):
        down = self.r.far["down_params"][0]
        loaded = [k for k, e in enumerate(down.table, 1) if e.bits]
        self.assertGreater(max(loaded), 255)
        self.assertTrue(down.trellis)
        # Zero-bit tones lead the ordering table, then the loaded tones.
        self.assertEqual(list(down.order[-len(loaded):]), loaded)


class BlackoutAndOptions(InitScenario, unittest.TestCase):
    """Both receivers black out subcarriers; the long REVERBs, R-QUIET4,
    a longer C-TREF1 and C-QUIET5 during R-ECT."""
    kwargs = dict(metres=2000, noise_psd=-125.0, seed=3)
    central = dict(blackout=frozenset({20, 21}), r_quiet4=1, long_reverb=True, count=1)
    remote = dict(blackout=frozenset({100, 101, 300}), c_tref1=3, c_tref2=False, count=1)
    c_tref2_state = "C-QUIET5"
    r_quiet4_state = ["R-QUIET4"]

    def test_lengths_follow_both_formats(self):
        self.assertEqual(self.lengths(), (592, 512, 1536, 1024))

    def test_blacked_out_subcarriers_stay_silent(self):
        self.assertEqual(self.c.far["r_pcb"][0].blackout, {100, 101, 300})
        self.assertEqual(self.r.far["c_pcb"][0].blackout, {20, 21})
        for tx, rx, tones in ((self.c, self.r, {100, 101, 300}), (self.r, self.c, {20, 21})):
            self.assertFalse(tones & set(tx.tx_tones))
            self.assertFalse(tones & set(rx.rx_tones))
            params = rx.far["down_params" if rx.side == "R" else "up_params"][0]
            self.assertEqual([params.table[k - 1].bits for k in sorted(tones)], [0] * len(tones))
            self.assertIn(min(tones) - 1, tx.tx_tones)


class LongLoopUncodedSkewed(InitScenario, unittest.TestCase):
    kwargs = dict(metres=3000, noise_psd=-125.0, delay=300, reverse_delay=5000, seed=7)
    central = dict(trellis=False, margin_db=8.0, count=1)
    remote = dict(trellis=False, ca_medley=2, depth=4, count=1)

    def test_options_reach_the_far_end(self):
        down = self.r.far["down_params"][0]
        self.assertFalse(down.trellis)
        self.assertEqual(self.cd["C-MEDLEY"][0], 1024)               # CA-MEDLEYds = 2.
        self.assertEqual(self.r.far["c_msg1"][0].tarsnrm, 80)
        self.assertEqual(down.framing.paths[0].d, 4)
        self.assertLess(max(k for k, e in enumerate(down.table, 1) if e.bits), 256)


if __name__ == "__main__":
    unittest.main()
