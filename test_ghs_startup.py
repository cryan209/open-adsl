import unittest

import ghs
from ghs_startup import Signal, Startup, WATCHDOG_MS, simulate


class StartupTests(unittest.TestCase):
    def test_two_ends_with_propagation(self):
        for delay in (1, 7, 40, 200):
            r, c = simulate(delay)
            self.assertEqual([t[1] for t in r.trace],
                             ["R-TONES-REQ", "silence", "R-TONE1", "R-FLAG1", "R-FLAG1"])
            self.assertEqual([t[1] for t in c.trace],
                             ["silence", "C-TONES", "C-GALF1", "C-FLAG1", "C-FLAG1"])
            self.assertGreater(r.trace[2][0] - r.trace[1][0], 50)
            self.assertLess(r.trace[2][0] - r.trace[1][0], 500)
            self.assertTrue(r.ready and c.ready)

    def test_tone_must_persist(self):
        r = Startup("r")
        r.step(4, Signal.C_TONES)
        self.assertIs(r.step(53, Signal.C_TONES), Signal.R_REQUEST)
        r.step(54, None)
        r.step(55, Signal.C_TONES)
        self.assertIs(r.step(104, Signal.C_TONES), Signal.R_REQUEST)
        self.assertIs(r.step(105, Signal.C_TONES), Signal.SILENCE)
        self.assertIs(r.step(168, Signal.C_TONES), Signal.SILENCE)
        self.assertIs(r.step(169, Signal.C_TONES), Signal.R_TONE)

    def test_central_does_not_skip_startup(self):
        c = Startup("c")
        self.assertIs(c.step(0, Signal.R_FLAG), Signal.SILENCE)
        self.assertIs(c.step(1, Signal.R_REQUEST), Signal.C_TONES)
        self.assertIs(c.step(2, Signal.R_TONE), Signal.C_TONES)
        c.step(3, Signal.SILENCE)
        self.assertIs(c.step(4, Signal.R_TONE), Signal.C_GALF)
        self.assertFalse(c.ready)

    def test_silent_peer_times_out(self):
        r = Startup("r")
        self.assertIs(r.step(WATCHDOG_MS - 1), Signal.R_REQUEST)
        self.assertIs(r.step(WATCHDOG_MS), Signal.SILENCE)
        self.assertEqual(r.state, "timeout")

    def test_time_is_monotonic(self):
        r = Startup("r")
        r.step(1)
        with self.assertRaises(ValueError):
            r.step(0)


class WaveformPrimitiveTests(unittest.TestCase):
    def test_startup_symbols_through_dpsk(self):
        vectors = (
            ("c", Signal.C_GALF, 0x81),
            ("r", Signal.R_FLAG, 0x7e),
            ("c", Signal.C_FLAG, 0x7e),
        )
        for side, signal, octet in vectors:
            with self.subTest(signal=signal):
                samples = [0.0] * 137 + ghs.startup(side, signal=signal)
                self.assertEqual(ghs.demodulate(side, samples, offset=137), bytes([octet]) * 8)
                self.assertTrue(ghs.inspect_startup(side, samples, 137, signal=signal)["present"])

        flag = ghs.startup("c", signal=Signal.C_FLAG)
        self.assertFalse(ghs.inspect_startup("c", flag, signal=Signal.C_GALF)["present"])

    def test_remote_tone1_does_not_reverse_phase(self):
        steady = ghs.startup("r", signal=Signal.R_TONE)
        report = ghs.inspect_startup("r", steady, signal=Signal.R_TONE)
        self.assertTrue(report["present"])
        self.assertEqual(report["reversals"], [0, 0, 0])
        self.assertFalse(ghs.inspect_startup("r", steady)["present"])
        with self.assertRaises(ValueError):
            ghs.startup("c", signal=Signal.R_TONE)


if __name__ == "__main__":
    unittest.main()

