"""Annex A transmit masks, SHOWTIME PSD rules, sync symbol and 7.13 (psd.py)."""
import math
import unittest

import bitloading
import dmt
import psd
from gdmt_training import c_reverb_bins
from firmware_fft import needs_exact_transform

E = bitloading.Entry
DOWN_SCALE = 0.25 / math.sqrt(2)


def down_table(low=40, high=250, bits=8, gain=512):
    return tuple(E(bits, gain) if low <= k <= high else E(0, 0) for k in range(1, 256))


class MaskTests(unittest.TestCase):
    def test_figure_a1_breakpoints(self):
        self.assertIsNone(psd.mask("C", 3000))
        self.assertAlmostEqual(psd.mask("C", 4001), -92.5, places=1)
        self.assertAlmostEqual(psd.mask("C", 25874), -36.5, places=2)
        self.assertEqual(psd.mask("C", 500e3), -36.5)
        self.assertAlmostEqual(psd.mask("C", 3093e3), -90)
        self.assertAlmostEqual(psd.mask("C", 2208e3), -36.5 - 36, delta=0.1)  # 36 dB/octave.
        self.assertEqual(psd.mask("C", 5e6), -90)

    def test_figure_a2_reduced_next(self):
        self.assertAlmostEqual(psd.mask("C", 80e3 - 1, reduced_next=True), -72.5, places=2)
        self.assertAlmostEqual(psd.mask("C", 138e3, reduced_next=True), -44.2, places=2)
        self.assertEqual(psd.mask("C", 200e3, reduced_next=True), -36.5)

    def test_figure_a3(self):
        self.assertAlmostEqual(psd.mask("R", 25874), -34.5, places=2)
        self.assertEqual(psd.mask("R", 138e3), -34.5)
        self.assertAlmostEqual(psd.mask("R", 307e3), -90)
        self.assertLess(psd.mask("R", 276e3), -34.5 - 48)             # At least 48 dB/octave.
        self.assertEqual(psd.mask("R", 500e3), -90)

    def test_rule_constants(self):
        down, up = psd.Rules("C"), psd.Rules("R")
        self.assertAlmostEqual(down.tone_dbm, -3.65, places=2)
        self.assertAlmostEqual(up.tone_dbm, -1.65, places=2)
        self.assertAlmostEqual(psd.Rules("C", n_pcb=3).max_aggregate, 14.4)
        self.assertEqual(down.passband_peak, -36.5)


class SteadyStateTests(unittest.TestCase):
    def test_sync_amplitude_is_rms_of_loaded_tones(self):
        self.assertAlmostEqual(psd.gsync((E(4, 256), E(4, 768), E(0, 512))),
                               math.sqrt((0.5**2 + 1.5**2) / 2))

    def monitor(self, table, data, sync, g_sync=1.0):
        m = psd.TransmitMonitor("C", DOWN_SCALE)
        m.g_sync = g_sync
        m.data_symbol(data, table, ())
        m.sync_symbol(sync, ())
        return m.report()

    def test_conforming_signal(self):
        table = down_table()
        data = {k: 1 + 1j for k in range(40, 251)}
        r = self.monitor(table, data, psd.sync_bins("C", table, 1.0))
        self.assertEqual(r["violations"], [])
        self.assertAlmostEqual(r["max_psd"], -40, places=2)

    def test_sync_symbol_sends_only_gi_above_zero(self):
        """A full REVERB sync symbol breaks rule (c) for the gi = 0 tones."""
        table = down_table()
        data = {k: 1 + 1j for k in range(40, 251)}
        sync = psd.sync_bins("C", table, 1.0)
        self.assertEqual(set(sync), set(range(40, 251)) & set(c_reverb_bins()))
        r = self.monitor(table, data, c_reverb_bins())
        self.assertTrue(any("(c) sync" in v for v in r["violations"]))

    def test_gain_and_bits_zero_tone_limits(self):
        table = list(down_table())
        table[99] = E(0, 256)                        # Tone 100: b=0, g=0.5 (-6 dB).
        data = {k: 1 + 1j for k in range(40, 251) if k != 100}
        data[100] = 1 + 1j                           # At the full REVERB level: too loud.
        r = self.monitor(tuple(table), data, psd.sync_bins("C", table, 1.0))
        self.assertTrue(any(v.startswith("(b)") for v in r["violations"]))

    def test_passband_ripple_and_aggregate(self):
        table = down_table(gain=int(512 * 10 ** (4 / 20)))   # +4 dB: past the +3.5 dB ripple.
        data = {k: (1 + 1j) * table[k - 1].gain / 512 for k in range(40, 251)}
        r = self.monitor(table, data, psd.sync_bins("C", table, psd.gsync(table)),
                         g_sync=psd.gsync(table))
        rules = {v.split(":")[0].split(" ")[0] for v in r["violations"]}
        self.assertIn("mask", rules)
        self.assertIn("(a)", rules)

    def test_power_cutback_lowers_the_limits(self):
        table = down_table()
        m = psd.TransmitMonitor("C", DOWN_SCALE, n_pcb=2)    # Unscaled: 4 dB too loud.
        m.g_sync = 1.0
        m.data_symbol({k: 1 + 1j for k in range(40, 251)}, table, ())
        self.assertTrue(any("aggregate" in v for v in m.report()["violations"]))

    def test_sync_requires_all_positive_gain_tones(self):
        table = down_table(low=40, high=41)
        data = {40: 1 + 1j, 41: 1 + 1j}
        r = self.monitor(table, data, {40: 1 + 1j})
        self.assertTrue(any(v.startswith("sync: tone 41") for v in r["violations"]))

    def test_bit_swap_keeps_prior_allocations_separate(self):
        m = psd.TransmitMonitor("C", DOWN_SCALE)
        m.g_sync = 1.0
        for k in (40, 41):
            table = down_table(low=k, high=k)
            m.data_symbol({k: 1 + 1j}, table, ())
            m.sync_symbol(psd.sync_bins("C", table, 1.0), ())
        self.assertEqual(m.report()["violations"], [])
        self.assertAlmostEqual(m.report()["loaded_dbm"], -3.65, places=2)


class DynamicRangeTests(unittest.TestCase):
    def test_clipping_rate(self):
        table = down_table(low=40, high=40)
        m = psd.TransmitMonitor("C", DOWN_SCALE, clip_db=-3.0)
        m.g_sync = 1.0
        level = m.clip_level(table)
        bins = {40: 1 + 1j}
        samples = dmt.with_prefix(dmt.synthesize(bins, DOWN_SCALE))
        clipped = m.data_symbol(bins, table, samples)
        self.assertLessEqual(max(map(abs, clipped)), level)
        self.assertGreater(m.psd()[120], -80)  # Third harmonic of the clipped carrier.
        m.sync_symbol(bins, samples)
        self.assertGreater(m.psd("sync")[120], -80)
        r = m.report()
        self.assertEqual(r["clip_rate"], sum(abs(x) > level for x in samples) / len(samples))
        self.assertTrue(any(v.startswith("7.13.1") for v in r["violations"]))

    @needs_exact_transform("an ideal transmitter above 100 dB; the firmware IFFT gives 63-72 dB")
    def test_mtpr(self):
        """A linear modulator has no distortion; clipping at 9 dB fails 3b + 20."""
        table = down_table()
        clean = psd.mtpr("C", table, tones=[128])
        self.assertGreater(clean[128][0], 100)
        self.assertEqual(clean[128][1], 44)
        clipped = psd.mtpr("C", table, clip_db=9, tones=[60, 128, 200])
        self.assertTrue(any(m < req for m, req in clipped.values()))
        self.assertEqual(psd.mtpr("C", down_table(bits=4), tones=[100])[100][1], 38)

    def test_quantize(self):
        self.assertEqual(psd.quantize((0.1, -0.1, 0.9, 5.0, -5.0), 1.0, 2), (0.25, -0.25, 0.75, 0.75, -0.75))

    @needs_exact_transform("an ideal IFFT; the firmware's alone is 61-64 dB at 15 bits (test_firmware_fft)")
    def test_mtpr_with_a_dac(self):
        """7.13: the D/A converter's quantization joins the floor. With full
        scale at the Gaussian 1e-7 crest factor, 14 bits meet 3b + 20 for
        15-bit tones; 10 bits do not."""
        table = down_table(bits=15)
        wide = psd.mtpr("C", table, clip_db=psd.GAUSS_CLIP_DB, dac_bits=14, tones=[60, 128, 200])
        self.assertTrue(all(m >= req for m, req in wide.values()), wide)
        narrow = psd.mtpr("C", table, clip_db=psd.GAUSS_CLIP_DB, dac_bits=10, tones=[60, 128, 200])
        self.assertTrue(all(m < req for m, req in narrow.values()), narrow)
        with self.assertRaises(ValueError):
            psd.mtpr("C", table, dac_bits=12, tones=[60])

    def test_mtpr_for_a_tone_without_loaded_neighbours(self):
        table = down_table(low=40, high=40)
        self.assertEqual(psd.mtpr("C", table), {40: (300.0, 44)})
        self.assertEqual(psd.mtpr("C", table, tones=[]), {})


if __name__ == "__main__":
    unittest.main()
