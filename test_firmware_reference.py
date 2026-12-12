"""Trace matching requires no vendor files."""
import unittest

from firmware_reference import trace_matches


class TraceTests(unittest.TestCase):
    def test_keep_restarts_and_ignore_detection_and_absent_labels(self):
        lines = [" 1.00 ms  C-PILOT1A", " 2.00 ms  detected C-PILOT1",
                 " 3.00 ms  R-REVERB1", " 4.00 ms  C-REVERB1 (nPCB=6)",
                 " 5.00 ms  C-MEDLEY", " 6.00 ms  R-SHOWTIME",
                 " 7.00 ms  C-PILOT1"]
        matches = trace_matches(lines, {"PILOT1", "REVERB1", "SHOW_TIME"})
        self.assertEqual([m["simulated_ms"] for m in matches], [1, 3, 4, 6, 7])
        self.assertEqual([m["side"] for m in matches], list("CRCRC"))
        self.assertEqual(matches[0]["state"], "PILOT1A")
        self.assertEqual(matches[3]["label"], "SHOW_TIME")
        with self.assertRaises(ValueError):
            trace_matches(lines, {"GHS_IDLE"})
