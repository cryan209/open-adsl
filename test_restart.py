"""Annex D restart over PCM with the line fault carried across epochs."""
import os
import unittest
from unittest.mock import patch

from gdmt_init import Profile, run
from ghs_pcm import simulate_negotiation


class BenchRestartTests(unittest.TestCase):
    def assert_restored(self, result, reason, attempts):
        self.assertTrue(result.link_up, (result.central_reason, result.remote_reason))
        self.assertEqual(result.restart_attempts, attempts)
        departed, = result.previous_sessions
        self.assertEqual({side: exit_info[2] for side, exit_info in departed.showtime_exit.items()},
                         {"C": reason, "R": reason})
        self.assertTrue(any("G.hs restart cleardown complete" in event for _, event in result.trace))
        self.assertEqual(result.trace, sorted(result.trace, key=lambda event: event[0]))
        for counts in (result.downstream, result.upstream):
            self.assertGreater(counts["cells"], 20)
            self.assertEqual(counts["cell_state"], "SYNC")
            for key in ("crc_errors", "uncorrectable", "hec_errors",
                        "damaged_cells", "sequence_gaps"):
                self.assertEqual(counts[key], 0, key)
        return departed

    def test_los_restarts_while_the_line_is_still_muted(self):
        profile = Profile(showtime_superframes=24, outage=(("up", 2, 40), ("down", 2, 40)))
        with patch("performance.DECLARE_S", 0.10), patch(
                "ghs_pcm.simulate_negotiation", wraps=simulate_negotiation) as handshake:
            result = run(noise=0.005, profile=profile)
        departed = self.assert_restored(result, "persistent LOS", 1)
        self.assertEqual(handshake.call_count, 2)
        self.assertEqual(handshake.call_args_list[1].kwargs["mute_samples"],
                         {path: (length + 1) // 2
                          for path, length in departed.mute_remaining.items()})
        self.assertTrue(all(length > 0 for length in departed.mute_remaining.values()))

    def test_lof_restarts_with_the_data_signal_still_present(self):
        profile = Profile(showtime_superframes=24, sync_outage=(("up", 2, 40), ("down", 2, 40)))
        with patch("performance.DECLARE_S", 0.10):
            result = run(noise=0.005, profile=profile)
        departed = self.assert_restored(result, "persistent LOF", 1)
        for oam in departed.oam.values():
            self.assertFalse(oam["pm"]["failures"]["LOS"])

    def test_restart_retries_when_the_first_ghs_attempt_times_out(self):
        profile = Profile(showtime_superframes=16, outage=(("up", 2, 355), ("down", 2, 355)))
        with patch("performance.DECLARE_S", 0.05):
            result = run(noise=0.005, profile=profile, max_restarts=2)
        self.assert_restored(result, "persistent LOS", 2)
        self.assertTrue(any("G.hs restart timed out" in event for _, event in result.trace))

    @unittest.skipUnless(os.environ.get("OPEN_ADSL_LONG_TESTS"), "real Annex D timers")
    def test_nominal_persistence_and_restart(self):
        profile = Profile(showtime_superframes=310, c_trellis=False, r_trellis=False,
                          n_down_max=4, n_up_max=4,
                          outage=(("up", 2, 350), ("down", 2, 350)))
        result = run(noise=0.005, profile=profile)
        self.assert_restored(result, "persistent LOS", 1)
