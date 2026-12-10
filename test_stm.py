"""STM transport: synchronization control (G.992.1 7.4.2), C-channel and NTR."""
import unittest

import gdmt_data
import maintenance
import oam
import stm
from gdmt_messages import RateOption


def run(config, rates, asx_count, frames=68 * 12, overhead=None):
    framer = gdmt_data.Framer(config, overhead)
    deframer = gdmt_data.Deframer(config)
    mux, demux = stm.Mux(framer, rates, asx_count), stm.Demux(config, asx_count)
    for _ in range(frames):
        fast, interleaved = mux.frame()
        for report in deframer.push(framer.push(fast, interleaved)):
            demux.push(report)
    return mux, demux, deframer


class SyncByteTests(unittest.TestCase):
    def test_no_sync_action_code(self):
        """7.4.2: "no synchronization action" is XX0011X0."""
        self.assertEqual(stm.sync_byte(), gdmt_data.NO_SYNC_ACTION)
        self.assertEqual(stm.sync_byte(sc0=1), gdmt_data.SYNC_AOC)

    def test_table_7_3_fields(self):
        byte = stm.sync_byte(2, stm.AS_ADD_BOTH, 1, ls_add=True)
        self.assertEqual(byte, 0b10_11_01_1_0)
        self.assertEqual(stm.parse_sync(byte), (2, stm.AS_ADD_BOTH, 1, "add", 0))
        self.assertEqual(stm.parse_sync(stm.sync_byte(0, stm.AS_DELETE, 0)),
                         (0, stm.AS_DELETE, 0, "delete", 0))


class CChannelTests(unittest.TestCase):
    def test_c16_buffer_layout(self):
        """BF(LS0) = 255: no LS0 bytes, but the LEX byte is present (7-1, 7-5)."""
        config = gdmt_data.framing(0, [0, 0, 0, 0, 255, 0, 0], [48] + [0] * 6, 4, 2, 8, 8)
        self.assertTrue(config.fast.c16)
        self.assertEqual((config.fast.payload, config.fast.k), (0, 2))   # Fast byte + LEX.
        with self.assertRaises(ValueError):
            gdmt_data.framing(3, [0, 0, 0, 0, 255, 0, 0], [0] * 7, 4, 2, 8, 8)

    def test_c16_rate(self):
        bf = [0] * 10
        bf[4] = 255
        bi = [0] * 10
        bi[0] = 48
        self.assertEqual(RateOption(tuple(bf), tuple(bi)).kbps("down"), 48 * 32 + 16)


class SynchronizationTests(unittest.TestCase):
    def test_ds1_and_offset_clocks_downstream(self):
        """DS1 (48.25 bytes/frame) in AS0 plus a slow AS1, the C-channel and a fast LS1."""
        config = gdmt_data.framing(0, [0, 24, 0, 0, 255, 0, 0], [48, 0, 0, 0, 0, 2, 0],
                                   4, 4, 8, 8)
        rates = {0: 1544 / 32, 1: 24 * (1 - 300e-6), 4: 0.5, 5: 2 * (1 + 2e-3)}
        mux, demux, deframer = run(config, rates, 4)
        self.assertEqual(mux.actions["underflow"], 0)
        self.assertEqual({len(s.fifo) for s in mux.sources.values()}, {1})
        self.assertGreater(mux.actions["add"] + mux.actions["add2"], 200)
        self.assertGreater(mux.actions["delete"], 0)
        for sink in demux.sinks.values():
            self.assertGreater(sink.received, 0)
            self.assertEqual(sink.errors, 0)
        self.assertEqual(deframer.count("crc_errors"), 0)

    def test_upstream_lsx_only(self):
        config = gdmt_data.framing(0, [255, 0, 0], [0, 4, 0], 0, 2, 4, 4)
        mux, demux, _ = run(config, {1: 4 * (1 + 1e-3)}, 0)
        self.assertEqual(mux.actions["underflow"], 0)
        self.assertEqual([s.errors for s in demux.sinks.values()], [0, 0])

    def test_lex_add_waits_for_aoc_gap(self):
        """Table 7-4: sc0 = 0 (LEX as data) only between AOC messages."""
        class Busy(gdmt_data.Overhead):
            def aoc_idle(self):
                return False
        config = gdmt_data.framing(0, [0] * 7, [0, 0, 0, 0, 255, 0, 0], 4, 0, 4, 2)
        mux, demux, _ = run(config, {4: 0.5}, 4, frames=200, overhead=Busy())
        self.assertEqual(demux.sinks[4].received, 0)          # No LEX was ever free.
        mux, demux, _ = run(config, {4: 0.5}, 4, frames=200)
        self.assertGreater(demux.sinks[4].received, 90)

    def test_no_action_in_eoc_pair(self):
        framer = gdmt_data.Framer(gdmt_data.framing(0, [8] + [0] * 6, [0] * 7, 4, 2, 0, 1))
        options = []
        for _ in range(4):
            options.append(framer.sync_options("fast"))
            framer.push(fast=bytes(8))
        self.assertEqual(options[:2], [None, None])            # CRC and ib0-ib7 frames.
        self.assertIsNotNone(options[2])


class NtrTests(unittest.TestCase):
    def test_ntr_bits_and_estimate(self):
        """7.3.2: change of phase offset in ib23-ib20, positive when the LTR is higher."""
        c = maintenance.Maintenance("C", ntr_ppm=-50.0)
        r = maintenance.Maintenance("R", ntr=True)
        values = []
        for n in range(40):
            ib = c.indicators()
            c.tx_superframe = n + 1
            nibble = ib[2] >> 4
            values.append(nibble - 16 if nibble & 8 else nibble)
            r.ntr_values.append(values[-1])
        self.assertTrue(all(v in (1, 2) for v in values))      # 50 ppm x 37536 = 1.88.
        self.assertAlmostEqual(r.ntr_estimate(), -50.0, delta=1.0)

    def test_stm_leaves_atm_indicators_inactive(self):
        m = maintenance.Maintenance("R", stm=True)
        m.reported = {"hec_i": True, "ncd_i": True, "crc_i": True}
        self.assertEqual(oam.indicators_from(m.indicators()), {"febe_i"})


if __name__ == "__main__":
    unittest.main()
