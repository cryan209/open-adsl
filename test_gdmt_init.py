import math
import os
import random
import unittest
from unittest.mock import patch

import oam
import psd

from dmt import N, SYMBOL, spectrum, with_prefix
from gdmt_init import (FS, Equalizer, Profile, best_option, byte_bins, c_byte, c_medley,
                       dual, initialize, medley_bins, option, run)
from gdmt_messages import C_MSG_CARRIERS, Latency, RateOption
from gdmt_training import (C_BINS, PILOT_BIN, PILOT_LEVEL, c_reverb, c_reverb_bins,
                           c_segue, train)
from ghs_negotiation import AnnexA
from firmware_fft import needs_exact_transform


def first(trace):
    """Sample time of the first event with each name (nPCB suffix dropped)."""
    out = {}
    for sample, name in trace:
        out.setdefault(name.split(" (")[0].split(":")[0], sample)
    return out


class SignalTests(unittest.TestCase):
    @needs_exact_transform("constellation points to 7 places")
    def test_medley_data_continues_across_symbols(self):
        # Symbol 0 uses d1..d512, which is exactly the C-REVERB1 pattern.
        self.assertEqual(medley_bins("down", 0), c_reverb_bins())
        self.assertNotEqual(medley_bins("down", 1), medley_bins("down", 0))
        self.assertEqual(medley_bins("down", 511), medley_bins("down", 0))
        self.assertEqual(medley_bins("up", 63), medley_bins("up", 0))
        self.assertNotEqual(medley_bins("up", 1), medley_bins("up", 0))
        self.assertTrue(all(medley_bins("down", i)[PILOT_BIN] == 1 + 1j for i in range(9)))
        s = spectrum(c_medley(5, 2)[32:])
        self.assertAlmostEqual(s[100], medley_bins("down", 5)[100] * PILOT_LEVEL / math.sqrt(2)
                               * 10 ** (-2 / 10))

    @needs_exact_transform("constellation points to 7 places")
    def test_eight_bit_symbols_use_both_carrier_sets(self):
        bins = byte_bins(0b11100100, C_MSG_CARRIERS)
        self.assertEqual([bins[43 + i] for i in range(4)], [1 + 1j, -1 + 1j, 1 - 1j, -1 - 1j])
        self.assertEqual([bins[91 + i] for i in range(4)], [bins[43 + i] for i in range(4)])
        s = spectrum(c_byte(0x5A, 0)[32:])
        self.assertAlmostEqual(abs(s[PILOT_BIN]), PILOT_LEVEL)
        self.assertAlmostEqual(abs(s[50]), 0)

    def test_equalizer_recovers_timing_and_decodes(self):
        rng = random.Random(8)
        reverb, segue = c_reverb(0), c_segue(0)
        for delay, gain in ((774, 1.0), (6302, -0.42), (1999, 0.7), (511, 0.3)):
            stream = [0.0] * delay + list(reverb) * 40 + list(segue) * 10
            stream += [x for v in (0x00, 0x3C, 0xFF, 0xA5) for x in c_byte(v, 0)]
            stream = [gain * x + rng.gauss(0, 0.01) for x in stream]
            sums = [0j] * 256
            for b in range(16, 32):
                s = spectrum(stream[b * N:(b + 1) * N])
                for k in range(1, 256):
                    sums[k] += s[k]
            eq = Equalizer({k: sums[k] / 16 for k in range(1, 256)}, c_reverb_bins(), C_BINS)
            self.assertEqual(eq.boundary, delay % N)
            edge = delay + 40 * N
            for block in range(edge // N, edge // N + 2):
                f = (edge - (block - 1) * N) / N   # Fraction of REVERB in two blocks.
                before, after = min(1, 2 * f - 1), max(-1, 2 * f - 3)
                self.assertEqual(eq.edge(block, before, after), edge, (delay, block))
            start = edge + 10 * N
            symbols = [stream[start + i * SYMBOL:start + (i + 1) * SYMBOL] for i in range(4)]
            self.assertEqual([eq.byte(s, C_MSG_CARRIERS) for s in symbols],
                             [0x00, 0x3C, 0xFF, 0xA5])
            reverb_cp = [gain * x for x in with_prefix(reverb)]
            self.assertAlmostEqual(eq.score(reverb_cp), 1, delta=0.05)

    def test_best_option_prefers_the_highest_rate(self):
        options = (option(64, 8), option(192, 24), option(32, 4), option(128, 16))
        self.assertEqual(best_option(options, "down", 8 * 209), 2)
        self.assertEqual(best_option(options, "down", 8 * 145), 4)
        self.assertEqual(best_option(options, "up", 8 * 13), 3)   # 4 + 1 + 8 bytes.
        self.assertIsNone(best_option(options, "up", 8 * 13 - 1))


class ShowtimeTests(unittest.TestCase):
    """G.hs handoff, then initialization over an inverted asymmetric loop."""
    UP_DELAY, DOWN_DELAY = 17068, 6302

    @classmethod
    def setUpClass(cls):
        cls.result = run(8534, gain=-0.5, noise=0.005, reverse_gain=0.42, reverse_delay=3151)
        cls.t = first(cls.result.trace)

    def symbols(self, a, b, size=SYMBOL):
        span = self.t[b] - self.t[a]
        self.assertEqual(span % size, 0, (a, b))
        return span // size

    def test_both_ends_reach_showtime_with_agreed_tables(self):
        r = self.result
        self.assertTrue(r.showtime, (r.central_reason, r.remote_reason))
        self.assertEqual(r.down_table[0], r.down_table[1])
        self.assertEqual(r.up_table[0], r.up_table[1])
        # Trellis coding is on by default: sum(b_i) = 8(K + R) + ceil(n/2) + 4.
        self.assertTrue(r.rates["trellis"])
        self.assertEqual(r.rates["framing"], 3)
        down = sum(e.bits for e in r.down_table[0])
        loaded = sum(1 for e in r.down_table[0] if e.bits)
        self.assertEqual(down, 8 * (r.rates["down_kbps"] // 32 + 1 + 16) + (loaded + 1) // 2 + 4)
        self.assertEqual(r.down_table[0][PILOT_BIN - 1].bits, 0)
        self.assertFalse(any(e.bits == 1 for e in r.down_table[0] + r.up_table[0]))
        self.assertGreaterEqual(r.rates["down_margin"], 6)
        self.assertGreaterEqual(r.rates["up_margin"], 6)
        # Attenuation is maximum transmit power less received power (A.3.2, A.3.3).
        self.assertAlmostEqual(r.rates["down_attenuation"], 0.47 - 20 * math.log10(0.42),
                               delta=0.3)
        self.assertAlmostEqual(r.rates["up_attenuation"], 0.17 - 20 * math.log10(0.5),
                               delta=0.3)
        self.assertLess(self.t["R-SHOWTIME"] / FS, 11.3)

    def test_showtime_carries_atm_cells_error_free_both_ways(self):
        for name, counts in (("downstream", self.result.downstream),
                             ("upstream", self.result.upstream)):
            with self.subTest(name):
                self.assertIsNotNone(counts)
                self.assertEqual(counts["cell_state"], "SYNC")
                self.assertGreater(counts["cells"], 10)
                self.assertGreaterEqual(counts["crc_checked"], 2)
                for key in ("uncorrectable", "crc_errors", "hec_errors", "damaged_cells",
                            "sequence_gaps"):
                    self.assertEqual(counts[key], 0, key)

    def test_fixed_durations_from_figures_10_5_and_10_6(self):
        self.assertEqual(self.symbols("C-SEGUE1", "C-RATES1", N), 10)
        self.assertEqual(self.symbols("R-SEGUE1", "R-REVERB3", N), 10)
        fixed = (("C-RATES1", "C-CRC1", 992), ("C-CRC1", "C-MSG1", 16),
                 ("C-MSG1", "C-CRC2", 48), ("C-CRC2", "C-MEDLEY", 16),
                 ("C-MEDLEY", "C-REVERB4", 16384), ("C-SEGUE2", "C-RATES-RA", 10),
                 ("C-RATES-RA", "C-MSG-RA", 122), ("C-MSG-RA", "C-REVERB-RA", 8),
                 ("C-SEGUE-RA", "C-MSG2", 10), ("C-MSG2", "C-RATES2", 6),
                 ("C-RATES2", "C-B&G", 3), ("C-B&G", "C-REVERB5", 64),
                 ("C-SEGUE3", "C-SHOWTIME", 10),
                 ("R-SEGUE2", "R-RATES1", 10), ("R-RATES1", "R-MSG1", 400),
                 ("R-MSG1", "R-MEDLEY", 64), ("R-MEDLEY", "R-REVERB4", 16384),
                 ("R-REVERB4", "R-SEGUE3", 128), ("R-SEGUE3", "R-MSG-RA", 10),
                 ("R-MSG-RA", "R-RATES-RA", 12), ("R-RATES-RA", "R-REVERB-RA", 3),
                 ("R-SEGUE-RA", "R-MSG2", 10), ("R-MSG2", "R-REVERB5", 9),
                 ("R-SEGUE4", "R-B&G", 10), ("R-B&G", "R-REVERB6", 512),
                 ("R-SEGUE5", "R-SHOWTIME", 10))
        for a, b, count in fixed:
            self.assertEqual(self.symbols(a, b), count, (a, b))

    def test_interactive_waits(self):
        # Each side continues REVERB for a fixed count after the far CRC.
        waits = (("received C-RATES1/C-MSG1", "R-SEGUE2", 20),
                 ("received R-MSG-RA", "C-SEGUE2", 80),
                 ("received C-RATES-RA/C-MSG-RA", "R-SEGUE-RA", 64),
                 ("received R-MSG2 / R-RATES2", "C-SEGUE-RA", 80),
                 ("received C-MSG2/C-RATES2", "R-SEGUE4", 64),
                 ("received R-B&G", "C-SEGUE3", 0),
                 ("received all of C-SEGUE3", "R-SEGUE5", 0))
        for seen, sent, count in waits:
            gap = self.t[sent] - self.t[seen]
            self.assertTrue(count * SYMBOL <= gap < (count + 1) * SYMBOL, (seen, sent, gap))
        bounds = (("R-REVERB3", "R-SEGUE2", 1092, 4000), ("C-REVERB4", "C-SEGUE2", 727, 6000),
                  ("R-REVERB-RA", "R-SEGUE-RA", 288, 4000),
                  ("C-REVERB-RA", "C-SEGUE-RA", 163, 4000),
                  ("R-REVERB5", "R-SEGUE4", 227, 4000), ("C-REVERB5", "C-SEGUE3", 586, 4000),
                  ("R-REVERB6", "R-SEGUE5", 0, 4000))
        for a, b, low, high in bounds:
            self.assertTrue(low <= self.symbols(a, b) <= high, (a, b, self.symbols(a, b)))

    def test_receivers_align_to_the_far_cyclic_prefix(self):
        t = self.t
        self.assertEqual(t["aligned to C-RATES1 cyclic prefix"] - t["C-RATES1"], self.DOWN_DELAY)
        self.assertEqual(t["aligned to R-REVERB3 cyclic prefix"] - t["R-REVERB3"], self.UP_DELAY)
        for name, delay in (("C-SEGUE2", self.DOWN_DELAY), ("C-SEGUE-RA", self.DOWN_DELAY),
                            ("C-SEGUE3", self.DOWN_DELAY), ("R-SEGUE2", self.UP_DELAY),
                            ("R-SEGUE3", self.UP_DELAY), ("R-SEGUE-RA", self.UP_DELAY),
                            ("R-SEGUE4", self.UP_DELAY), ("R-SEGUE5", self.UP_DELAY)):
            self.assertEqual(t[f"detected {name}"] - t[name], delay, name)


class DualLatencyTests(unittest.TestCase):
    """Framing structure and trellis negotiation, then two cell streams per direction."""

    @classmethod
    def setUpClass(cls):
        rates = (dual(96, 96, 12, 12), option(64, 8), option(32, 4), option(16, 2))
        profile = Profile(c_framing=2, r_framing=1, r_trellis=False, c_rates1=rates)
        cls.result = initialize(noise=0.005, profile=profile)

    def test_lowest_framing_structure_and_no_trellis_are_used(self):
        r = self.result
        self.assertTrue(r.showtime, (r.central_reason, r.remote_reason))
        self.assertEqual((r.rates["framing"], r.rates["trellis"]), (1, False))
        # Without trellis coding the table carries exactly 8 x (KF+RF+KI+RI) bits.
        self.assertEqual(sum(e.bits for e in r.down_table[0]) % 8, 0)

    def test_fast_and_interleaved_streams_arrive_intact(self):
        for counts in (self.result.downstream, self.result.upstream):
            self.assertEqual(set(counts["streams"]), {"fast:0", "interleaved:1"})
            self.assertTrue(all(n > 0 for n in counts["streams"].values()))
            self.assertEqual(counts["crc_checked"], 4)   # Two superframes, two buffers.
            for key in ("uncorrectable", "crc_errors", "hec_errors", "damaged_cells",
                        "sequence_gaps"):
                self.assertEqual(counts[key], 0, key)

    def test_payload_transfer_delay(self):
        """7.1.4 / 7.2.2: fast buffer within 2 ms, interleaved within
        4 + (S - 1)/4 + S x D/4 ms, both directions."""
        for direction, buffers in self.result.transfer_delay.items():
            self.assertEqual(set(buffers), {"fast", "interleaved"}, direction)
            self.assertEqual(buffers["fast"]["limit_ms"], 2.0)
            for name, delay in buffers.items():
                self.assertTrue(delay["ok"], (direction, name, delay))
            self.assertLess(buffers["fast"]["max_ms"], buffers["interleaved"]["max_ms"])


class OamTests(unittest.TestCase):
    """EOC procedures, indicator bits and CRC corruption in framing structure 2."""

    SCRIPT = (("read", 0), ("read", 8), ("command", "REQCOR"), ("pause", 60),
              ("command", "REQEND"), ("write", 4, b"\x12\x34"), ("read", 4),
              ("read", 9), ("command", "NOTCOR"), ("pause", 60), ("command", "NOTEND"),
              ("command", "RTN"))

    @classmethod
    def setUpClass(cls):
        profile = Profile(c_framing=2, r_trellis=False, showtime_superframes=26,
                          eoc_script=cls.SCRIPT)
        cls.result = initialize(noise=0.005, profile=profile)
        cls.c, cls.r = cls.result.oam["C"], cls.result.oam["R"]

    def test_eoc_script_completes(self):
        self.assertEqual([entry for entry, _ in self.c["eoc"]], list(self.SCRIPT))
        outcomes = dict(self.c["eoc"])
        self.assertEqual(outcomes[("read", 0)], self.r["registers"][0])
        self.assertEqual(len(outcomes[("read", 8)]), 30)
        self.assertEqual(outcomes[("read", 4)], b"\x12\x34\x00\x00")
        self.assertEqual(outcomes[("read", 9)], "UTC")
        self.assertEqual(self.r["latched"], [])

    def test_crc_corruption_is_reported_both_ways(self):
        """REQCOR corrupts upstream CRCs; NOTCOR announces downstream ones."""
        self.assertGreater(self.result.upstream["crc_errors"], 0)
        self.assertGreater(self.result.downstream["crc_errors"], 0)
        self.assertEqual(self.c["near"].get("crc_i"), self.r["far"].get("febe_i"))
        self.assertEqual(self.r["near"].get("crc_i"), self.c["far"].get("febe_i"))
        self.assertEqual(self.result.downstream["damaged_cells"], 0)

    def test_performance_counters_see_corrupted_crcs(self):
        """G.997.1 via G.992.1 9.4: the CRC anomalies make errored seconds at
        each receiver, and the FEBE indicators the matching far-end ones."""
        c, r = self.c["pm"], self.r["pm"]
        self.assertGreaterEqual(c["ES-L"], 1)
        self.assertEqual(r["ES-LFE"], c["ES-L"])
        self.assertGreaterEqual(r["ES-L"], 1)
        self.assertEqual(c["ES-LFE"], r["ES-L"])
        self.assertEqual(c["UAS-L"] + r["UAS-L"], 0)

    def test_near_end_test_parameters(self):
        """9.5.1: ATN near the trained value, SNR margin near the target."""
        for side, direction in (("C", "up"), ("R", "down")):
            test = self.result.oam[side]["test"]
            self.assertAlmostEqual(test["attenuation"],
                                   self.result.rates[f"{direction}_attenuation"], delta=0.5)
            self.assertGreater(test["margin"], 3)


class MultiFrameCodewordShowtimeTests(unittest.TestCase):
    def test_upstream_codeword_over_four_symbols(self):
        options = (option(192, 12, up=Latency(rsi=2, s=4, depth=8)),) + Profile.c_rates1[1:]
        result = initialize(noise=0.005, profile=Profile(c_rates1=options,
                                                         showtime_superframes=4))
        self.assertTrue(result.showtime)
        self.assertEqual(result.oam["R"]["registers"][8][27:29], bytes([2, 4]))  # RSI, S.
        up = result.transfer_delay["up"]["interleaved"]
        self.assertEqual(up["limit_ms"], 4 + 3 / 4 + 4 * 8 / 4)    # S = 4, D = 8.
        self.assertTrue(up["ok"], up)
        for counts in (result.downstream, result.upstream):
            self.assertEqual(counts["crc_errors"], 0)
            self.assertEqual(counts["damaged_cells"], 0)
            self.assertEqual(counts["cell_state"], "SYNC")


class HalfSShowtimeTests(unittest.TestCase):
    def test_s_half_lifts_the_8_mbits_ceiling(self):
        """7.6.4: two RS codewords per symbol carry AS0 above 255 bytes."""
        result = initialize(noise=0.001, profile=Profile(c_half_s=True, r_half_s=True,
                                                         showtime_superframes=3))
        self.assertTrue(result.showtime)
        self.assertGreater(result.rates["down_kbps"], 8160)
        config = result.oam["R"]["registers"][8]
        self.assertEqual(config[24], 0)                        # Downstream S = 1/2.
        self.assertEqual(result.downstream["crc_errors"], 0)
        self.assertEqual(result.downstream["damaged_cells"], 0)
        self.assertEqual(result.downstream["cell_state"], "SYNC")

    def test_not_used_without_atu_r_support(self):
        result = initialize(noise=0.001, profile=Profile(c_half_s=True, r_half_s=False,
                                                         showtime_superframes=1))
        self.assertTrue(result.showtime)
        self.assertLessEqual(result.rates["down_kbps"], 8160)
        self.assertNotEqual(result.oam["R"]["registers"][8][24], 0)


class StmShowtimeTests(unittest.TestCase):
    """STM transport in framing structure 0 with synchronization control."""

    @classmethod
    def setUpClass(cls):
        bf, bi = [0] * 10, [0] * 10
        bi[0], bf[1], bf[4], bf[7], bi[8] = 48, 24, 255, 255, 4
        stm_option = RateOption(tuple(bf), tuple(bi), Latency(rsf=4, rsi=8, depth=16),
                                Latency(rsf=2, rsi=4, depth=4))
        profile = Profile(c_framing=0, r_framing=0, c_rates1=(stm_option,) * 4,
                          showtime_superframes=5, ntr_ppm=-23.0,
                          stm_rates=(("down", 0, 1544), ("down", 1, 768 * (1 - 300e-6)),
                                     ("up", 1, 128 * (1 + 500e-6))))
        cls.result = initialize(AnnexA.R_ACK2 | AnnexA.STM, noise=0.005, profile=profile)

    def test_fixed_rates_are_kept(self):
        self.assertTrue(self.result.showtime)
        self.assertEqual(self.result.rates["down_kbps"], 48 * 32 + 24 * 32 + 16)
        self.assertEqual(self.result.rates["up_kbps"], 4 * 32 + 16)

    def test_every_channel_arrives_intact(self):
        down, up = self.result.downstream, self.result.upstream
        self.assertEqual(set(down["stm"]), {"AS0", "AS1", "LS0"})
        self.assertEqual(set(up["stm"]), {"LS0", "LS1"})
        for counts in (down, up):
            self.assertEqual(counts["stm_errors"], 0)
            self.assertEqual(counts["crc_errors"], 0)
            self.assertGreater(counts["sync_actions"]["add"], 0)
        self.assertGreater(down["sync_actions"]["delete"], 0)          # The slow AS1.
        # DS1 needs a quarter byte a frame beyond 48: about one AEX byte every 4 frames.
        added = down["sync_actions"]["add"] + 2 * down["sync_actions"]["add2"]
        self.assertGreater(added, down["frames"] / 5)

    def test_ntr_is_reconstructed(self):
        self.assertAlmostEqual(self.result.oam["R"]["ntr"], -23.0, delta=3.0)


class TransmitSpectrumTests(unittest.TestCase):
    """A.1.2.3 / A.2.4.3 steady-state PSD and sync symbol, and 7.13.1 clipping."""

    def test_showtime_signals_meet_annex_a(self):
        result = initialize(noise=0.005, profile=Profile(showtime_superframes=4,
                                                         c_reduced_next=True))
        for side in "CR":
            report = result.transmit[side]
            self.assertEqual(report["violations"], [], side)
            self.assertEqual(report["clip_rate"], 0)
        c = result.transmit["C"]
        self.assertEqual(c["nominal_psd"], -40 - 2 * result.measurements.n_pcb)
        self.assertAlmostEqual(result.transmit["R"]["max_psd"], -38, delta=0.5)
        self.assertEqual(result.oam["R"]["near"].get("sef", 0), 0)   # New sync still found.

    def test_too_little_headroom_clips(self):
        result = initialize(noise=0.005, profile=Profile(showtime_superframes=4, tx_clip_db=9))
        for side in "CR":
            self.assertGreater(result.transmit[side]["clip_rate"], psd.CLIP_LIMIT)
            self.assertLess(result.transmit[side]["crest_db"], 10)     # About 13 dB unclipped.
            self.assertTrue(any(v.startswith("7.13.1") for v in result.transmit[side]["violations"]))


class LineFaultTests(unittest.TestCase):
    def test_short_outage_recovers_without_leaving_showtime(self):
        """Under LOS the receiver decodes nothing; once the signal returns the
        defects clear and cells delineate again (9.3.1.3, Annex D)."""
        result = initialize(noise=0.005, profile=Profile(showtime_superframes=45,
                                                         clock_ppm=50, clock_start="showtime",
                                                         outage=(("down", 2, 20),)))
        r = result.oam["R"]
        self.assertEqual(result.showtime_exit, {})
        self.assertGreater(r["near"].get("los", 0), 0)
        self.assertFalse(any(r["defects"].values()), r["defects"])
        self.assertEqual(result.downstream["cell_state"], "SYNC")
        self.assertGreater(result.downstream["uncorrectable"], 0)
        self.assertAlmostEqual(result.downstream["clock"]["estimated_ppm"], 50, delta=4)
        self.assertEqual(r["pm"]["UAS-L"], 0)
        self.assertFalse(r["pm"]["failures"]["LOS"])           # Under 2.5 s.

    def test_one_way_los_propagates_when_the_first_atu_goes_quiet(self):
        # Shorten the persistence timers to exercise the cascade in the
        # regular suite. The opt-in test uses the nominal 2.5 s timers.
        profile = Profile(showtime_superframes=64, outage=(("down", 2, 64),))
        with patch("performance.DECLARE_S", 0.15):
            result = initialize(noise=0.005, profile=profile)
        remote, central = result.showtime_exit["R"], result.showtime_exit["C"]
        self.assertEqual(remote[1:], ("R-SILENT0", "persistent LOS"))
        self.assertEqual(central[1:], ("C-SILENT1", "persistent LOS"))
        self.assertLess(remote[0], central[0])
        self.assertGreater(result.oam["C"]["far"].get("rdi", 0), 0)

    @unittest.skipUnless(os.environ.get("OPEN_ADSL_LONG_TESTS"), "about 100 s; set OPEN_ADSL_LONG_TESTS=1")
    def test_persistent_los_leaves_showtime(self):
        """Annex D: 2.5 s of LOS failure (itself 2.5 s of LOS) with LOS still
        present ends SHOWTIME at both ends, and the line is unavailable from
        the start of the SES run (G.997.1 7.2.1.1.5)."""
        result = initialize(noise=0.005, profile=Profile(
            showtime_superframes=400, outage=(("down", 2, 400), ("up", 2, 400))))
        self.assertEqual({s: e[1:] for s, e in result.showtime_exit.items()},
                         {"C": ("C-SILENT1", "persistent LOS"),
                          "R": ("R-SILENT0", "persistent LOS")})
        for side in "CR":
            pm = result.oam[side]["pm"]
            self.assertAlmostEqual(pm["seconds"], 5.15, delta=0.2)
            self.assertEqual((pm["SES-L"], pm["ES-L"]), (0, 0))
            self.assertGreaterEqual(pm["UAS-L"], 5)
            self.assertEqual(pm["UAS-LFE"], 0)                # The reverse indicators were lost.
            self.assertTrue(pm["failures"]["LOS"])

    def test_dying_gasp_then_loss_of_signal(self):
        result = initialize(noise=0.005, profile=Profile(showtime_superframes=16,
                                                         r_power_loss=7))
        c, r = result.oam["C"], result.oam["R"]
        self.assertTrue(c["lpr"])
        self.assertGreaterEqual(c["gasps"], 6)
        self.assertTrue(c["defects"]["los"] and c["defects"]["sef"])
        self.assertGreater(r["far"].get("rdi", 0), 0)       # C reports SEF as RDI.
        self.assertGreaterEqual(c["pm"]["LOSS-L"], 1)
        self.assertGreaterEqual(c["pm"]["SES-L"], 1)
        self.assertEqual(r["pm"]["SES-L"], 1)                # Local power loss.
        self.assertEqual(r["pm"]["LOSS-L"], 0)               # Downstream signal stays up.
        self.assertGreaterEqual(r["pm"]["SES-LFE"], 1)

    def test_unanswered_swap_leaves_showtime(self):
        # Shorten the timer here. The OAM unit test checks the full 29 slots.
        profile = Profile(showtime_superframes=16, interference=(("down", 2, 100, 0.002),))
        with patch("maintenance.SWAP_TIMEOUT", 2), patch.object(oam.AocTransmitter, "send"):
            result = initialize(noise=0.005, profile=profile)
        self.assertEqual(result.showtime_exit["R"][1:],
                         ("R-SILENT0", "bit swap acknowledgement timeout"))
        self.assertEqual([e[1] for e in result.oam["R"]["swaps"]],
                         ["requested", "resent", "resent", "retrain"])

    def test_lost_bit_swap_ack_keeps_original_activation(self):
        sent = []
        send = oam.AocTransmitter.send

        def drop_first_ack(sender, message):
            if len(message) == 3 and message[0] == oam.SWAP:
                sent.append(message)
                if len(sent) == 1:
                    return
            send(sender, message)

        profile = Profile(showtime_superframes=56, interference=(("down", 2, 100, 0.002),))
        with patch.object(oam.AocTransmitter, "send", drop_first_ack):
            result = initialize(noise=0.005, profile=profile)
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])
        self.assertEqual([e[1] for e in result.oam["R"]["swaps"]],
                         ["requested", "resent", "acknowledged", "applied"])
        self.assertEqual(result.downstream["crc_errors"], 0)
        self.assertEqual(result.downstream["damaged_cells"], 0)

    def test_bit_swap_moves_bits_off_an_interfered_tone(self):
        profile = Profile(showtime_superframes=56, interference=(("down", 2, 100, 0.002),))
        result = initialize(noise=0.005, profile=profile)
        c, r = result.oam["C"], result.oam["R"]
        events = [(role, event) for role, event, *_ in r["swaps"]]
        self.assertEqual(events, [("receiver", "requested"), ("receiver", "acknowledged"),
                                  ("receiver", "applied")])
        self.assertEqual([e for _, e, *_ in c["swaps"]], ["acknowledged", "applied"])
        ack = next(x for x in r["swaps"] if x[1] == "acknowledged")[3]
        applied = [x[2] for x in r["swaps"] + c["swaps"] if x[1] == "applied"]
        self.assertEqual(applied, [(ack + 1) % 256] * 2)    # Frame 0 of superframe n+1.
        request = r["swaps"][0][3]
        self.assertIn((oam.DECREASE, 100), request)
        self.assertEqual(result.downstream["crc_errors"], 0)
        self.assertEqual(result.downstream["damaged_cells"], 0)
        # The sync symbol follows the swapped gains and still meets A.1.2.3.4.
        self.assertEqual(result.transmit["C"]["violations"], [])


class ResetTests(unittest.TestCase):
    def test_r_ack1_training_sequence(self):
        log, m = train(AnnexA.R_ACK1 | AnnexA.ATM, gain=0.658, noise=0.05)
        t = {name.split(" (")[0]: n for n, name in log}
        self.assertEqual(t["C-PILOT1A"], 128)
        self.assertEqual(t["C-QUIET3A"] - t["detected R-REVERB1"], 1)       # Within 16.
        self.assertEqual(t["C-REVERB1"] - t["detected R-REVERB1"], 512)     # 512 to 516.
        self.assertEqual(t["C-QUIET5"] - t["detected R-REVERB1"], 6144)
        self.assertNotIn("C-PILOT3", t)
        self.assertEqual(m.n_pcb, 3)
        with self.assertRaisesRegex(ValueError, "R-ACK1 and R-ACK2"):
            train(AnnexA.R_ACK1 | AnnexA.R_ACK2 | AnnexA.ATM)

    def test_crc_error_resets_both_ends(self):
        result = initialize(noise=0.005, profile=Profile(faults=frozenset({"R-B&G"})))
        self.assertEqual((result.central, result.central_reason), ("C-SILENT1", "R-CRC5 CRC error"))
        self.assertEqual((result.remote, result.remote_reason),
                         ("R-SILENT0", "R-REVERB6 timed out before C-SEGUE3"))
        t = first(result.trace)
        self.assertEqual(self.symbols(t, "R-REVERB6", "R-SILENT0"), 4000)

    def symbols(self, t, a, b):
        return (t[b] - t[a]) // SYMBOL

    def test_all_options_fail_on_a_weak_upstream(self):
        result = initialize(gain=0.1, reverse_gain=1.0, noise=0.005)
        self.assertEqual(result.central, "C-SILENT1")
        self.assertIn("no upstream option", result.central_reason)
        self.assertEqual((result.remote, result.remote_reason),
                         ("R-SILENT0", "C-RATES2 reports that all options fail"))
        self.assertEqual(result.rates["up_bmax"], 0)


class DownTableCheckTests(unittest.TestCase):
    """Central.check_down_table keeps the exact pilot rule on every path."""

    def central(self):
        from types import SimpleNamespace
        profile = Profile()
        return SimpleNamespace(c_rates_ra=profile.c_rates1, r_msg2={"option": 1}, mode=3,
                               coded=False, profile=profile, pilot=PILOT_BIN, rx_pos=0,
                               down_pilot_tolerance_db=0.0, log=lambda *_: None)

    def table(self, pilot_gain):
        import bitloading
        target = Profile().c_rates1[0].bits("down", 3)
        rows, left = [], target
        for k in range(1, 256):
            if k == PILOT_BIN:
                rows.append(bitloading.Entry(0, pilot_gain))
            elif k >= 33 and left:
                bits = min(8, left) if left - min(8, left) != 1 else 7
                rows.append(bitloading.Entry(bits, 512))
                left -= bits
            else:
                rows.append(bitloading.Entry(0))
        self.assertEqual(left, 0)
        return tuple(rows)

    def test_firmware_sync_does_not_replace_the_pilot_rule(self):
        from gdmt_init import Central
        from gdmt_messages import MessageError
        c = self.central()
        Central.check_down_table(c, self.table(512), firmware_sync=512)
        with self.assertRaisesRegex(MessageError, "pilot entry must be"):
            Central.check_down_table(c, self.table(483), firmware_sync=512)
        with self.assertRaisesRegex(MessageError, "D50 sync gain"):
            Central.check_down_table(c, self.table(512), firmware_sync=528)


if __name__ == "__main__":
    unittest.main()
