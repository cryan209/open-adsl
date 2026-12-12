"""Sample clock, event timing and aligned training for G.992.1 Annex C."""
import os
import unittest

import annex_c as ac
import annex_c_bench as bench
import dmt
import gdmt_messages as msg
from annex_c_clock import LineClock


class EventTests(unittest.TestCase):
    def test_response_waits_for_receipt(self):
        timeline = ac.Exchange(remote=208)
        self.assertEqual(timeline.segments["R"], ())
        with self.assertRaisesRegex(msg.MessageError, "unexpected"):
            timeline.receive("R", "MSG-RA")
        timeline.receive("C", "RATES1", 1)
        self.assertEqual(timeline.events, [("C-RATES1", 2885, "R-SEGUE2", 3437)])
        self.assertEqual(timeline.pending, ("R", "MSG-RA"))
        with self.assertRaisesRegex(msg.MessageError, "unexpected"):
            timeline.receive("C", "RATES1")

    def test_arrival_after_deadline_does_not_advance_state(self):
        timeline = ac.Exchange(remote=2623)
        with self.assertRaisesRegex(msg.MessageError, "response window"):
            timeline.receive("C", "RATES1", 1)
        self.assertEqual(timeline.pending, ("C", "RATES1"))
        self.assertEqual(timeline.events, [])

    def test_bad_crc_never_releases_response(self):
        path = bench.Path("C", .7, .001, .004, True, 7)
        path.timeline = ac.Exchange()
        path.schedule = path.timeline.segments
        path.train()
        path.faults = {"C-MSG1"}
        with self.assertRaisesRegex(msg.MessageError, "C-MSG1 CRC"):
            path.exchange("RATES1", [[0]*960, [0]*48])
        self.assertEqual(path.timeline.segments["R"], ())

    def test_delayed_pilot_lock_enters_on_nswf_zero(self):
        for missed in (1, 97, 343, 344, 345, 1036):
            path = bench.Path("C", -.6, .001, .005, False, 8, 3151)
            self.assertEqual(path.acquire_pilot(missed), missed % 345)
            self.assertEqual(path.pilot_symbols % 345, 0)
            self.assertIn(path.pilot_symbols - missed, range(347, 692))
        with self.assertRaises(ValueError):
            path.acquire_pilot(31*345 + 1)

    def test_quiet3_adjusts_to_received_frame_grid(self):
        for phase in (0, 1, 255, 511):
            path = bench.Path("R", 1., 0., 0., True, 7)
            path.align_remote(phase)
            path.repeat = lambda *args: None
            path.finish_training(ac.TRAINING["R"])
            self.assertEqual((phase+path.sample_count) % 512, 0)
            self.assertLess(path.sample_count, 512)
        with self.assertRaises(ValueError):
            path.align_remote(512)

    def test_training_slots_are_complete(self):
        for ack1 in (True, False):
            for side in "CR":
                states = ac.central_training(ack1) if side == "C" else ac.TRAINING["R"]
                path = bench.Path(side, .7, 0., 0., False, 1)
                runs = []
                path.repeat = lambda name, start, count: runs.append((name, start, count))
                path.finish_training(states)
                cursor = 1725 if side == "C" else 0
                cursor += ac.SYMBOLS + bench.SEARCH_BLOCKS
                for name, start, length in runs:
                    self.assertEqual(cursor, start, name)
                    self.assertGreater(length, 0)
                    cursor += length
                self.assertEqual(cursor+52, 23805)
                if side == "C":
                    self.assertIn("QUIET5" if ack1 else "PILOT3", dict(states))


class ClockTests(unittest.TestCase):
    def test_tracking_rejects_seed_error_and_holds_in_gaps(self):
        points = {k: complex(1, (-1)**k) for k in range(8, 32)}
        samples = dmt.with_prefix(dmt.synthesize(points, 1.))
        for ppm in (12, -12):
            clock = LineClock(ppm, "C", 0.)
            for i in range(345):
                received = clock.sample(samples)
                if ac.fext("R", i):
                    clock.observe(dmt.spectrum(received[dmt.CP:]), points, dict.fromkeys(points, 1.))
            report = clock.report()
            self.assertAlmostEqual(report["estimated_ppm"], ppm, delta=.1)
            self.assertLess(abs(report["displacement_samples"]), .01)
            self.assertEqual(report["samples"], 345*544)
            self.assertEqual(report["updates"], 128)
            uncorrected = LineClock(ppm, "C", 0.)
            with self.assertRaisesRegex(ValueError, "lost lock"):
                for i in range(345):
                    uncorrected.sample(samples)

    def test_remote_adc_trim_controls_upstream_dac(self):
        remote = LineClock(80, "C", 79e-6)
        central = LineClock(80, "R", -80e-6)
        central.tie_remote_dac(remote)
        self.assertAlmostEqual(central.adc.period * (remote.adc.period + remote.loop.rate), 1)
        self.assertAlmostEqual(central.report()["residual_ppm"], -1., delta=.01)
        self.assertAlmostEqual(central.report()["estimated_ppm"], -80., delta=.01)
        with self.assertRaises(ValueError):
            central.tie_remote_dac(remote)

    def test_zero_trim_is_also_latched(self):
        central = LineClock(0, "R", 0.)
        remote = LineClock(0, "C", 0.)
        central.tie_remote_dac(remote)
        self.assertEqual(central.report()["residual_ppm"], 0.)
        with self.assertRaises(ValueError):
            central.tie_remote_dac(remote)

    def test_quiet_and_ect_hold_average_rate(self):
        # A transient 0.3 ppm error would drift by more than a sample
        # over the combined R-QUIET3 and R-ECT intervals.
        clock = LineClock(-50, "R", 50e-6)
        quiet = (0.,) * dmt.N
        for _ in range(128):
            clock.sample(quiet)
            clock.observe({8: 1}, {8: 1}, {8: 1})
        clock.loop.rate += .3e-6
        clock.hold()
        for _ in range(6144 + 1536):
            clock.sample(quiet)
        self.assertLess(abs(clock.report()["displacement_samples"]), .01)

    @unittest.skipUnless(os.environ.get("OPEN_ADSL_LONG_TESTS"), "full clocked PCM")
    def test_clocked_continuous_link(self):
        packets = ((bytes(range(256)),), (b"remote",))
        reports = bench.run(*packets, clock_ppm=-50, dual=False, advance=False,
                            delays=(8534, 3151), continuous=True)
        for result, expected, ppm, n in zip(reports, packets, (-50, 50), (45010080, 44656800)):
            self.assertEqual(result["packets"], expected)
            self.assertEqual(result["sample_count"], n)
            self.assertEqual(result["clock"]["samples"], n)
            self.assertAlmostEqual(result["clock"]["estimated_ppm"], ppm, delta=3)
            self.assertEqual(result["crc_errors"], 0)
