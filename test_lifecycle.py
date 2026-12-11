"""Annex D state diagrams and the D.2 persistence events."""
import os
import unittest
from types import SimpleNamespace

import lifecycle
from performance import Monitor

PER_SECOND = 1000 / 17


def feed(monitor, seconds, **primitives):
    for _ in range(round(seconds * PER_SECOND)):
        monitor.superframe(**primitives)


class AtuCTests(unittest.TestCase):
    def test_main_sequence(self):
        c = lifecycle.Atu("C")
        for event, state in (("pass", "C-SILENT1"), ("tones_req", "C-INIT/TRAIN"),
                             ("success", "C-SHOWTIME"), ("persistent_los", "C-SILENT1"),
                             ("tones_req", "C-INIT/TRAIN"), ("success", "C-SHOWTIME")):
            self.assertEqual(c.event(event), state)

    def test_train_try_counter(self):
        """Table D.1: retry C-TONES until Train_Try_Counter runs out, then C-SILENT1."""
        c = lifecycle.Atu("C", train_tries=3)
        c.event("pass")
        c.event("tones_req")
        self.assertEqual([c.event("timeout") for _ in range(3)],
                         ["C-INIT/TRAIN", "C-INIT/TRAIN", "C-SILENT1"])
        c.event("tones_req")                 # A fresh request restarts the counter.
        self.assertEqual(c.event("timeout"), "C-INIT/TRAIN")

    def test_idle_ignores_the_atu_r(self):
        c = lifecycle.Atu("C")
        c.event("pass")
        c.event("c:idle_ignore")
        self.assertEqual(c.event("tones_req"), "C-IDLE")
        self.assertFalse(c.transmitting)
        self.assertEqual(c.event("c:activate"), "C-INIT/TRAIN")
        self.assertTrue(c.transmitting)

    def test_self_test_failure(self):
        c = lifecycle.Atu("C")
        self.assertEqual(c.event("fail"), "C-UNIT-FAIL")
        self.assertEqual(c.event("tones_req"), "C-UNIT-FAIL")
        self.assertEqual(c.event("c:selftest"), "C-SELFTEST")

    def test_optional_states(self):
        """Resync and Retrain are vendor options; without them only
        persistent LOS or LOF leaves SHOWTIME."""
        plain = lifecycle.Atu("C")
        for e in ("pass", "tones_req", "success", "lof_rs", "high_ber"):
            plain.event(e)
        self.assertEqual(plain.state, "C-SHOWTIME")
        full = lifecycle.Atu("C", resync=True, retrain=True)
        for e in ("pass", "tones_req", "success"):
            full.event(e)
        self.assertEqual(full.event("lof_rs"), "C-RESYNC")
        self.assertEqual(full.event("success"), "C-SHOWTIME")
        self.assertEqual(full.event("c:reconfig2"), "C-RETRAIN")
        self.assertEqual(full.event("persistent_lof"), "C-SILENT1")


class AtuRTests(unittest.TestCase):
    def test_automatic_and_external_control(self):
        self.assertEqual(lifecycle.Atu("R").event("pass"), "R-SILENT0")
        self.assertEqual(lifecycle.Atu("R", automatic=False).event("pass"), "R-IDLE")

    def test_unit_fail_has_no_exit(self):
        r = lifecycle.Atu("R")
        r.event("fail")
        for e in ("r:activate", "pass", "eoc:selftest"):
            self.assertEqual(r.event(e), "R-UNIT-FAIL")

    def test_failed_training_and_showtime_loss(self):
        r = lifecycle.Atu("R")
        for event, state in (("pass", "R-SILENT0"), ("r:activate", "R-INIT/TRAIN"),
                             ("timeout", "R-SILENT0"), ("r:activate", "R-INIT/TRAIN"),
                             ("success", "R-SHOWTIME"), ("persistent_lof", "R-SILENT0"),
                             ("eoc:selftest", "R-SELFTEST")):
            self.assertEqual(r.event(event), state)


class PersistenceTests(unittest.TestCase):
    def test_persistent_los_after_five_seconds(self):
        """D.2.3: 2.5 s of LOS failure, itself declared after 2.5 s of LOS."""
        m = Monitor()
        feed(m, 4.9, los=True)
        self.assertTrue(m.failures["LOS"].active)
        self.assertIsNone(m.persistent())
        feed(m, 0.2, los=True)
        self.assertEqual(m.persistent(), "LOS")

    def test_persistence_needs_the_defect_to_stay(self):
        m = Monitor()
        feed(m, 4, los=True)
        m.superframe()                       # One clear superframe: failure stays, timer resets.
        feed(m, 2, los=True)
        self.assertTrue(m.failures["LOS"].active)
        self.assertIsNone(m.persistent())

    def test_persistent_lof(self):
        m = Monitor()
        feed(m, 5.1, sef=True)
        self.assertEqual(m.persistent(), "LOF")

    def test_leaving_showtime_makes_the_line_unavailable(self):
        """7.2.1.1.5: the contiguous SES before the receiver stops count as
        unavailable time, near-end and far-end, and the counters freeze."""
        m = Monitor()
        feed(m, 2)
        feed(m, 5.2, los=True, rdi=True)
        r = m.report()
        self.assertEqual((r["UAS-L"], r["SES-L"]), (0, 6))    # Open second included.
        m.stop_showtime()
        r = m.report()
        self.assertEqual((r["UAS-L"], r["SES-L"], r["ES-L"], r["LOSS-L"]), (6, 0, 0, 0))
        self.assertEqual((r["UAS-LFE"], r["SES-LFE"]), (6, 0))
        feed(m, 3, los=True)
        self.assertEqual(m.report()["UAS-L"], 6)


def outcome(showtime, exits=None):
    return SimpleNamespace(showtime=showtime, showtime_exit=exits or {})


def stub(*outcomes):
    """A runner that returns the given results in turn, recording its calls."""
    calls = []

    def runner(**options):
        calls.append(options)
        return outcomes[len(calls) - 1]
    runner.calls = calls
    return runner


class SessionTests(unittest.TestCase):
    def test_retries_until_showtime(self):
        runner = stub(outcome(False), outcome(True))
        s = lifecycle.Session([{"try": 1}, {"try": 2}], runner=runner).run()
        self.assertEqual(s.states, ("C-SHOWTIME", "R-SHOWTIME"))
        self.assertEqual(runner.calls, [{"try": 1}, {"try": 2}])

    def test_train_try_counter_ends_in_silent(self):
        runner = stub(*[outcome(False)] * 2)
        s = lifecycle.Session([{}], train_tries=2, max_attempts=2, runner=runner).run()
        self.assertEqual(s.states, ("C-SILENT1", "R-SILENT0"))
        self.assertEqual(len(runner.calls), 2)

    def test_self_test_failure_stops_before_training(self):
        runner = stub()
        s = lifecycle.Session([{}], c_selftest=lambda: False, runner=runner).run()
        self.assertEqual(s.states, ("C-UNIT-FAIL", "R-SILENT0"))
        self.assertEqual(runner.calls, [])

    def test_showtime_exit_reinitializes(self):
        lost = outcome(True, {"C": (0, "C-SILENT1", "persistent LOS"),
                              "R": (0, "R-SILENT0", "persistent LOF")})
        runner = stub(lost, outcome(True))
        s = lifecycle.Session([{}], runner=runner).run()
        self.assertEqual(s.states, ("C-SHOWTIME", "R-SHOWTIME"))
        self.assertIn(("persistent_lof", "R-SILENT0"), s.r.history)
        self.assertEqual(len(runner.calls), 2)


class BenchSessionTests(unittest.TestCase):
    def test_failed_attempt_is_retried(self):
        """A corrupted R-B&G resets both ATUs (10.1.4); the ATU-R requests
        tones again and the second attempt reaches SHOWTIME."""
        from gdmt_init import Profile
        bad = dict(noise=0.005, profile=Profile(showtime_superframes=2,
                                                faults=frozenset({"R-B&G"})))
        good = dict(noise=0.005, profile=Profile(showtime_superframes=2))
        s = lifecycle.Session([bad, good]).run()
        self.assertEqual(s.states, ("C-SHOWTIME", "R-SHOWTIME"))
        self.assertEqual([r.showtime for r in s.results], [False, True])
        self.assertEqual(s.results[0].central, "C-SILENT1")

    @unittest.skipUnless(os.environ.get("OPEN_ADSL_LONG_TESTS"), "about 2 min; set OPEN_ADSL_LONG_TESTS=1")
    def test_persistent_los_then_reinitialization(self):
        from gdmt_init import Profile
        outage = dict(noise=0.005, profile=Profile(
            showtime_superframes=400, outage=(("down", 2, 400), ("up", 2, 400))))
        good = dict(noise=0.005, profile=Profile(showtime_superframes=2))
        s = lifecycle.Session([outage, good]).run()
        self.assertEqual(s.states, ("C-SHOWTIME", "R-SHOWTIME"))
        self.assertIn(("persistent_los", "C-SILENT1"), s.c.history)
        self.assertEqual(len(s.results), 2)


class HighBerTests(unittest.TestCase):
    def test_threshold(self):
        self.assertFalse(lifecycle.high_ber(0, 10))
        self.assertTrue(lifecycle.high_ber(30, 58))
        self.assertFalse(lifecycle.high_ber(1, 0))


if __name__ == "__main__":
    unittest.main()
