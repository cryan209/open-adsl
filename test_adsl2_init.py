import unittest

import adsl2_init as init
import adsl2_messages as msg
import adsl2plus_link as link

SYMBOL = init.SYMBOL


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
                         ["TRAIN", "SEGUE1", "C-MSG1", "C-REVERB5", "C-SEGUE2", "C-MEDLEY",
                          "C-EXCHMARKER", "C-MSG2", "C-REVERB6", "C-SEGUE3", "C-PARAMS", "C-REVERB7",
                          "C-SEGUE4", "C-SHOWTIME"])
        self.assertEqual([s for s, _, _ in self.r.states],
                         ["TRAIN", "SEGUE1", "R-REVERB5", "R-SEGUE2", "R-MSG1", "R-MEDLEY",
                          "R-EXCHMARKER", "R-MSG2", "R-REVERB6", "R-SEGUE3", "R-PARAMS", "R-REVERB7",
                          "R-SEGUE4", "R-SHOWTIME"])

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
