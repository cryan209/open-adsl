import math
import unittest

import g9961
import phy
import vdsl2_link as v


class ProfileTests(unittest.TestCase):
    def test_table_6_1_numbers(self):
        p = phy.G993_2_PROFILES
        self.assertEqual([p[n].max_down for n in ("8a", "8b", "8c", "8d")], [17.5, 20.5, 11.5, 14.5])
        self.assertEqual({p[n].spacing for n in p if n != "30a"}, {4312.5})
        self.assertEqual(p["30a"].spacing, 8625.0)
        self.assertEqual(p["17a"].tops["998ADE17"], (4095, 2782))
        self.assertEqual(p["30a"].tops["998ADE17"], (2885, 3478))
        self.assertEqual([p[n].d_max for n in ("8a", "17a", "30a")], [2048, 3072, 4096])
        self.assertEqual([p[n].inverse_s for n in ("8a", "12a", "17a")], [(24, 12), (24, 24), (48, 24)])
        self.assertEqual([p[n].us0 for n in ("12a", "17a", "30a")],
                         ["required", "regional", "not supported"])

    def test_top_subcarriers_depend_on_the_plan(self):
        # Table 6-1, Annex B 997E: 8a reaches 8.832 MHz upstream, 8c 5.1 MHz.
        self.assertEqual(phy.g993_2("8a", "997").upstream[-1], 2047)
        self.assertEqual(phy.g993_2("8c", "997").upstream[-1], 1182)
        self.assertEqual(phy.g993_2("8a", "998ADE17").upstream[-1], 1205)

    def test_30a_has_no_us0(self):
        self.assertEqual(phy.g993_2("30a").upstream[0], 435)          # US1 from 3.75 MHz.
        with self.assertRaises(ValueError):
            phy.g993_2("30a", us0=True)

    def test_dmt_sizing(self):
        # 2N-point IDFT at 2N x spacing; cyclic extension m x N/32 with m = 5.
        for name, size, rate, ce, symbols in (("8a", 4096, 17_664_000, 320, 4000),
                                               ("12a", 8192, 35_328_000, 640, 4000),
                                               ("17a", 8192, 35_328_000, 640, 4000),
                                               ("30a", 8192, 70_656_000, 640, 8000)):
            p = phy.g993_2(name)
            self.assertEqual((p.size, p.sample_rate, p.prefix), (size, rate, ce), name)
            self.assertEqual(p.symbol_rate, symbols, name)
        self.assertAlmostEqual(v.data_symbol_rate(phy.g993_2("17a")), 4000 * 256 / 257)

    def test_998_band_edges_meet_the_profile_limits(self):
        p = phy.g993_2("17a", "998ADE17")
        self.assertEqual(v.bands(p.upstream), [(6, 32), (870, 1205), (1972, 2782)])
        self.assertEqual(v.bands(p.downstream), [(33, 869), (1206, 1971), (2783, 4095)])
        # 8.5 MHz and 5.2 MHz edges are the 8x profiles' top subcarriers.
        p8 = phy.g993_2("8a", "998ADE17", us0=False)
        self.assertEqual(v.bands(p8.downstream), [(33, 869), (1206, 1971)])
        self.assertEqual(v.bands(p8.upstream), [(870, 1205)])
        self.assertFalse(set(p.upstream) & set(p.downstream))

    def test_997(self):
        p = phy.g993_2("12a", "997")
        self.assertEqual(v.bands(p.downstream), [(33, 695), (1183, 1634)])
        self.assertEqual(v.bands(p.upstream), [(6, 32), (696, 1182), (1635, 2782)])

    def test_flat_psd_spends_the_aggregate_power(self):
        p = phy.g993_2("17a")
        self.assertAlmostEqual(v.transmit_psd("down", p), 14.5 - 10 * math.log10(2916 * 4312.5))


class LinkTests(unittest.TestCase):
    def test_17a_short_loop(self):
        loop = g9961.Loop("26 AWG 500 m", [("section", 26, 500)])
        for direction in ("down", "up"):
            d = v.run_direction(direction, loop=loop, noise_psd=-140.0, symbols=2, seed=3)
            self.assertEqual(d.first, d.expected_first)
            self.assertEqual(d.bit_errors, 0)
            self.assertEqual(v.bands(d.loaded), v.bands(v.base.tones_of(direction, v.PROFILE)))
            for k in d.loaded[::97]:
                self.assertLess(abs(d.snr_db[k] - d.predicted_db[k]), 2.0, (direction, k))
            if direction == "down":
                self.assertGreater(max(d.loaded), 2783)          # DS3 above 12 MHz.
                self.assertGreater(d.rate, 80e6)

    def test_8b_long_loop_with_trellis(self):
        loop = g9961.Loop("26 AWG 1200 m", [("section", 26, 1200)])
        profile = phy.g993_2("8b")
        d = v.run_direction("down", loop=loop, noise_psd=-135.0, coded=True, symbols=2,
                            seed=5, profile=profile, delay=700)
        self.assertEqual((d.first, d.bit_errors), (d.expected_first, 0))
        # DS1 carries data throughout; DS2 (5.2-8.5 MHz) is lost at 1200 m.
        self.assertEqual(v.bands(d.loaded), [(33, 869)])
        self.assertGreater(d.rate, 20e6)


class FramedLinkTests(unittest.TestCase):
    def test_17a_carries_packets_and_eoc(self):
        loop = g9961.Loop("26 AWG 500 m", [("section", 26, 500)])
        for direction, seed in (("down", 1), ("up", 2)):
            packets = v.bench_packets(12, seed=seed)
            d = v.run_direction(direction, loop=loop, noise_psd=-140.0, framed=True, packets=packets,
                                seed=seed, eoc=[b"\x41\x01inventory"])
            self.assertEqual(d.packets, packets)
            self.assertEqual(d.messages, [b"\x41\x01inventory"])
            self.assertEqual(d.bit_errors, 0)
            self.assertGreaterEqual(d.report.crc_checked, 2)
            self.assertEqual((d.report.crc_errors, d.report.sync_errors), (0, 0))
            self.assertEqual((d.ptm.crc_errors, d.ptm.coding_violations), (0, 0))
            self.assertEqual(d.framing.problems(v.PROFILE, direction=direction), [])

    def test_reed_solomon_corrects_line_errors(self):
        loop = g9961.Loop("26 AWG 800 m", [("section", 26, 800)])
        packets = v.bench_packets(8, seed=3)
        d = v.run_direction("up", loop=loop, noise_psd=-130.0, margin_db=-4.0,
                            profile=phy.g993_2("8b"), framed=True, packets=packets, seed=4,
                            depth=32, delay=700)
        self.assertGreater(d.bit_errors, 0)
        self.assertGreater(d.report.corrected, 0)
        self.assertEqual(d.report.uncorrectable, 0)
        self.assertEqual(d.packets, packets)


if __name__ == "__main__":
    unittest.main()
