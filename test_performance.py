"""G.997.1 failures and performance counters as G.992.1 9.4 requires them."""
import unittest

import gdmt_data
import maintenance
import oam
import performance
from performance import Monitor

PER_SECOND = 1000 / 17          # Superframes in one second.


def feed(monitor, seconds, **primitives):
    for _ in range(round(seconds * PER_SECOND)):
        monitor.superframe(**primitives)


class FailureTests(unittest.TestCase):
    def test_declare_after_2_5_s_clear_after_10_s(self):
        f = performance.Failure()
        for _ in range(147):                       # 2.499 s.
            f.update(True, 0.017)
        self.assertFalse(f.active)
        f.update(True, 0.017)
        self.assertTrue(f.active)
        for _ in range(588):                       # 9.996 s.
            f.update(False, 0.017)
        self.assertTrue(f.active)
        f.update(False, 0.017)
        self.assertFalse(f.active)
        self.assertEqual(f.count, 1)

    def test_lof_yields_to_los(self):
        """LOF is not declared while LOS is present; LOS takes over (7.1.1.1)."""
        m = Monitor()
        feed(m, 3, los=True, sef=True)
        failures = m.report()["failures"]
        self.assertTrue(failures["LOS"])
        self.assertFalse(failures["LOF"])
        m = Monitor()
        feed(m, 3, sef=True)
        self.assertTrue(m.report()["failures"]["LOF"])

    def test_far_end_loss_of_power(self):
        """LPR-FE: an LPR-FE primitive, then 2.5 s of near-end LOS."""
        m = Monitor()
        m.superframe(lpr_fe=True)
        feed(m, 2.6, los=True)
        self.assertTrue(m.report()["failures"]["LPR-FE"])
        m = Monitor()
        feed(m, 3, los=True)
        self.assertFalse(m.report()["failures"]["LPR-FE"])

    def test_near_end_loss_of_power(self):
        m = Monitor()
        for _ in range(147):
            m.superframe(lpr=True)
        self.assertFalse(m.report()["failures"]["LPR"])
        m.superframe(lpr=True)
        report = m.report()
        self.assertTrue(report["failures"]["LPR"])
        self.assertEqual((report["SES-L"], report["LOSS-L"]), (3, 0))
        feed(m, 10.1)
        self.assertFalse(m.report()["failures"]["LPR"])

    def test_far_end_primitive_requires_qualified_gasps(self):
        m = maintenance.Maintenance("C", swap=False)
        config = gdmt_data.framing(3, [0], [40], 0, 0, 8, 1)
        m.start_receive(config, ())
        gasp = oam.Eoc(oam.ATU_C, True, True, False, oam.DGASP)
        for _ in range(4):
            m.eoc_endpoint.slot(gasp)
        m.sync_symbol(1)
        self.assertTrue(m._lpr_fe)
        for _ in range(29):
            m.sync_symbol(1)
        self.assertTrue(m._lpr_fe)                          # Only 493 ms elapsed.
        m.sync_symbol(1)
        self.assertFalse(m._lpr_fe)
        for _ in range(6):
            m.eoc_endpoint.slot(None)
        m.eoc_endpoint.slot(gasp)
        m.sync_symbol(1)
        self.assertFalse(m._lpr_fe)


class CounterTests(unittest.TestCase):
    def test_complete_seconds_close_at_exact_superframe_boundaries(self):
        m = Monitor()
        for step in range(1, 10001):
            m.superframe()
            self.assertEqual(m.seconds, step * 17 // 1000)
        self.assertEqual(m.report()["seconds"], 170)

    def test_two_corrected_codewords_in_one_half_s_frame(self):
        config = gdmt_data.framing(3, [0], [40], 0, 0, 8, 1, s=0)
        framer = gdmt_data.Framer(config)
        deframer = gdmt_data.Deframer(config)
        monitor = maintenance.Maintenance("R")
        monitor.start_receive(config, ())
        payload = bytes(range(40))
        line = bytearray(framer.push(interleaved=payload))
        second_word = config.interleaved.codewords[0]
        for index in (0, 1, second_word):
            line[index] ^= 1
        (report,) = deframer.push(line)
        self.assertEqual((report.bearer, report.corrected), (payload, 3))
        monitor.receive_report(report)
        monitor.sync_symbol(1)
        pm = monitor.report()["pm"]
        self.assertEqual(pm["FECS-L"], 1)
        self.assertEqual(pm["channel"]["FEC-I"], 2)

    def test_errored_and_severely_errored_seconds(self):
        m = Monitor()
        feed(m, 2)
        m.superframe(crc=1, channel={"CV-I": 1})              # One CRC: ES, not SES.
        feed(m, 2)
        for _ in range(20):                                   # 20 CRCs within a second.
            m.superframe(crc=1, channel={"CV-I": 1})
        feed(m, 2)
        r = m.report()
        self.assertEqual((r["ES-L"], r["SES-L"], r["UAS-L"]), (2, 1, 0))
        self.assertEqual(r["channel"]["CV-I"], 1)             # CV inhibited in the SES.

    def test_unavailable_time_is_retroactive(self):
        """10 contiguous SES start unavailable time and leave ES/SES; 10 clear
        seconds end it and leave UAS (7.2.1.1.5, 7.2.7.13)."""
        m = Monitor()
        feed(m, 2)
        feed(m, 9, sef=True)
        r = m.report()
        self.assertEqual((r["SES-L"], r["UAS-L"]), (9, 0))    # Not yet unavailable.
        feed(m, 4, sef=True)
        r = m.report()
        self.assertEqual((r["SES-L"], r["ES-L"]), (0, 0))
        self.assertIn(r["UAS-L"], (13, 14))
        uas = r["UAS-L"]
        feed(m, 12)
        r = m.report()
        self.assertEqual(r["UAS-L"], uas)
        self.assertEqual((r["SES-L"], r["ES-L"]), (0, 0))

    def test_far_end_counters(self):
        m = Monitor()
        feed(m, 1.5, febe=1, ffec=1)
        r = m.report()
        self.assertEqual((r["ES-LFE"], r["SES-LFE"], r["FECS-LFE"]), (2, 2, 0))
        m = Monitor()
        m.superframe(rdi=True)
        feed(m, 1)
        self.assertEqual(m.report()["SES-LFE"], 1)


class FarEndCellDelineationTests(unittest.TestCase):
    def test_missing_indicators_do_not_clear_delineation_defects(self):
        m = maintenance.Maintenance("C")
        m._far_cell_defects({"ncd_i"})
        self.assertEqual(m._far_cell_defects(None)["i"], (True, False, False))
        m._far_cell_defects(set())
        for _ in range(4):
            m._far_cell_defects({"ncd_i"})
        for _ in range(4):
            last = m._far_cell_defects(None)["i"]
        self.assertEqual(last, (False, True, True))

    def test_fncd_then_focd_then_flcd(self):
        """9.3.3.2/9.3.3.4: FNCD until the first NCD coded 1, then zeros are
        FOCD, and four in a row are FLCD unless RDI is present."""
        m = maintenance.Maintenance("C")
        states = [m._far_cell_defects({"ncd_i"})["i"] for _ in range(2)]
        self.assertEqual(states, [(True, False, False)] * 2)
        m._far_cell_defects(set())
        states = [m._far_cell_defects({"ncd_i"})["i"] for _ in range(4)]
        self.assertEqual([s[1] for s in states], [True] * 4)
        self.assertEqual([s[2] for s in states], [False, False, False, True])
        for _ in range(4):
            last = m._far_cell_defects(set())["i"]
        self.assertEqual(last, (False, False, False))


if __name__ == "__main__":
    unittest.main()
