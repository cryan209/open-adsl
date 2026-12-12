"""External analyser fixtures for out-of-band power and passband checks."""
import unittest

import measured


def readings(annex="A", side="C"):
    low = 138000 if annex == "B" else 25875
    high = 1104000 if side == "C" else (276000 if annex == "B" else 138000)
    floor = 3093000 if side == "C" else (614000 if annex == "B" else 307000)
    start, flat = (3093000, 4545000) if side == "C" else (1221000, 1630000)
    return dict(check="PSD", side=side, annex=annex, reduced_next=annex=="C" and side=="C",
                window_dbm={start:-40, flat:-50, 11040000:-51}, average_dbm_hz=-41,
                aggregate_dbm=10, group_delay_us={low:50, high:100}, voice_dbrn=15,
                isdn_dbm_hz={4000:-91, 80000:-85},
                peak_dbm_hz={100:-100, 4000:-97.5, low:-90, high:-41, floor:-90, 11040000:-91})


class SpectrumTests(unittest.TestCase):
    def test_examples_at_limits(self):
        for annex in "ABC":
            for side in "CR":
                text, bad = measured.report(*measured.load(readings(annex, side)))
                self.assertEqual(bad, 0, text)

    def test_stop_band_and_window_fail_independently(self):
        m = readings()
        m["peak_dbm_hz"][8000000] = -89
        m["window_dbm"][5599000] = -49
        m["group_delay_us"][100000] = 100.1
        m["voice_dbrn"] = 16
        text, bad = measured.report(*measured.load(m))
        self.assertEqual(bad, 4, text)
        self.assertIn("8e+06", text)
        self.assertIn("5.599e+06", text)

    def test_isdn_and_cutback(self):
        m = readings("B")
        m["isdn_dbm_hz"][40000] = -89
        m["n_pcb"] = 3
        text, bad = measured.report(*measured.load(m))
        self.assertEqual(bad, 3, text)
        m = readings("C")
        del m["reduced_next"]
        with self.assertRaisesRegex(ValueError, "reduced_next"):
            measured.load(m)

    def test_analyser_must_cover_windows(self):
        m = readings("A","R")
        del m["window_dbm"][11040000]
        with self.assertRaisesRegex(ValueError, "11040000"):
            measured.load(m)


if __name__ == "__main__":
    unittest.main()
