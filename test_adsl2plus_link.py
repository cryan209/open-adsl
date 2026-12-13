import math
import unittest

import adsl2plus_link as link
import phy


class ProfileTests(unittest.TestCase):
    def test_g992_5_annex_a_numbers(self):
        p = phy.G992_5_A
        self.assertEqual((p.tones, p.size, p.prefix), (512, 1024, 64))   # NSCds, 2 x NSC, NSC/8.
        self.assertEqual(p.spacing, 4312.5)
        self.assertEqual(p.symbol, 1024 * 17 // 16)                      # 8.8.3
        self.assertAlmostEqual(p.symbol_rate * 68 / 69, 4000, places=9)
        self.assertEqual(p.upstream[-1], 31)                             # NSCus = 32.

    def test_transmit_psd_meets_aggregate_power(self):
        self.assertEqual(link.transmit_psd("up"), -38.0)
        down = link.transmit_psd("down")
        self.assertLess(down, -40.0)
        total = down + 10 * math.log10(len(phy.G992_5_A.downstream) * 4312.5)
        self.assertAlmostEqual(total, 20.4, places=9)

    def test_downstream_reverb_is_the_g992_3_prbs(self):
        # 8.13.4.1.1: d_n = 1 for n = 1..9, then d_n = d_(n-4) xor d_(n-9);
        # pair (d_2i+1, d_2i+2) sets subcarrier i, bit 1 giving -1.
        d = [None] + [1] * 9
        for n in range(10, 2 * 512 + 1):
            d.append(d[n - 4] ^ d[n - 9])
        bins = link.reverb_bins("down")
        for i in (33, 64, 255, 256, 511):
            self.assertEqual(bins[i], complex(1 - 2 * d[2 * i + 1], 1 - 2 * d[2 * i + 2]))


class LinkTests(unittest.TestCase):
    def test_short_loop_uses_the_adsl2plus_band_without_errors(self):
        r = link.run(metres=300, noise_psd=-130, delay=4321, symbols=3)
        for d in r.values():
            self.assertEqual(d.first, d.expected_first)
            self.assertEqual(d.bit_errors, 0)
        down = r["down"]
        self.assertIn(511, down.loaded)
        self.assertNotIn(phy.G992_5_A.pilot, down.loaded)
        # More than G.992.1's 255 tones could carry even at 15 bits each.
        self.assertGreater(down.rate, 255 * 15 * 4000)

    def test_long_loop_loses_the_high_tones(self):
        short = link.run(metres=1000, noise_psd=-125, symbols=2)["down"]
        long = link.run(metres=3500, noise_psd=-125, symbols=2, delay=17)["down"]
        self.assertEqual(long.first, long.expected_first)
        self.assertEqual(long.bit_errors, 0)
        self.assertLess(max(long.loaded), 256)
        self.assertLess(long.rate, short.rate / 2)

    def test_measured_snr_follows_the_loop(self):
        r = link.run(metres=2500, noise_psd=-125, symbols=1, delay=999)
        for d in r.values():
            usable = [k for k, p in d.predicted_db.items() if p > 15]
            self.assertGreater(len(usable), 20)
            for k in usable:
                self.assertAlmostEqual(d.snr_db[k], d.predicted_db[k], delta=2.0, msg=f"tone {k}")

    def test_trellis_code_adds_downstream_rate(self):
        coded = link.run(metres=2000, noise_psd=-125, symbols=2, coded=True)
        plain = link.run(metres=2000, noise_psd=-125, symbols=2)
        self.assertEqual(coded["down"].bit_errors + coded["up"].bit_errors, 0)
        self.assertGreater(coded["down"].rate, plain["down"].rate)

    def test_framed_link_delivers_aal5_packets(self):
        packets = {"down": link.bench_packets(3, seed=1), "up": link.bench_packets(2, seed=2)}
        for coded in (False, True):
            r = link.run(metres=2500, noise_psd=-125, framed=True, packets=packets, coded=coded)
            for d in r.values():
                self.assertEqual(d.framing.problems(d.direction, 512 if d.direction == "down" else 32,
                                                    msg_min=6000), [])
                self.assertEqual(d.framing.paths[0].l, d.data_bits)
                self.assertEqual(d.packets, packets[d.direction])
                self.assertEqual((d.report.crc_errors, d.report.uncorrectable), (0, 0))
                self.assertGreater(d.report.crc_checked, 0)

    def test_reed_solomon_corrects_line_errors(self):
        # Loading at -5 dB margin makes the line err; RS and interleaving hide it.
        packets = {"down": link.bench_packets(3, seed=1)}
        d = link.run_direction("down", loop=link.g9961.Loop("26 AWG 3 km", [("section", 26, 3000)]),
                               noise_psd=-125, margin_db=-5.0, framed=True,
                               packets=packets["down"])
        self.assertGreater(d.bit_errors, 0)
        self.assertGreater(d.report.corrected, 0)
        self.assertEqual((d.report.uncorrectable, d.report.crc_errors), (0, 0))
        self.assertEqual(d.packets, packets["down"])

    def test_rejects_delay_beyond_acquisition(self):
        with self.assertRaises(ValueError):
            link.run_direction("down", delay=link.SETTLE * phy.G992_5_A.size)


if __name__ == "__main__":
    unittest.main()
