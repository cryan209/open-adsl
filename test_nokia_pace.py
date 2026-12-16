"""Deterministic scheduling tests for the virtual G.dmt converter."""
import unittest

from tools.nokia.pace_bench import BLOCK_NS, pace


class VirtualClock:
    def __init__(self):
        self.ns = 0

    def now(self):
        return self.ns

    def wait(self, secs):
        self.ns += round(secs * 1e9)


class PacingTests(unittest.TestCase):
    def run_blocks(self, durations_ms, allowed):
        clock = VirtualClock()
        work = tuple(((0, "rx", ms),) for ms in durations_ms)

        def execute(block):
            clock.ns += block[0][2] * 1_000_000

        return pace(work, execute, buffer_blocks=allowed, clock=clock.now, wait=clock.wait)

    def test_absolute_17ms_releases_do_not_drift(self):
        self.assertEqual(BLOCK_NS, 17_000_000)
        expired, wake, completion, late = self.run_blocks((6, 10, 15, 6), 1)
        self.assertEqual(wake, [0] * 4)
        self.assertEqual(completion, [6_000_000, 10_000_000, 15_000_000, 6_000_000])
        self.assertEqual((expired, late), (0, []))

    def test_single_deadline_misses_and_two_blocks_absorb_short_stall(self):
        expired, wake, _, late = self.run_blocks((22, 6, 6), 1)
        self.assertEqual(late, [(0, 0.0, 22.0)])
        self.assertEqual(wake, [0, 5_000_000, 0])
        self.assertEqual(expired, 0)
        expired, _, _, late = self.run_blocks((22, 6, 6), 2)
        self.assertEqual((expired, late), (0, []))

    def test_fractional_block_period_preserves_sample_clock(self):
        from gdmt_init import SYMBOL
        from gdmt_training import FS

        clock = VirtualClock()
        samples = 17 * SYMBOL
        pace([()] * 2_640, lambda _: None, block_samples=samples,
             clock=clock.now, wait=clock.wait)
        self.assertEqual(clock.ns, (2 * samples * 10**9 // FS)
                         + (2_639 * samples * 10**9 // FS))

    def test_long_stall_expires_next_input(self):
        expired, _, _, late = self.run_blocks((37, 6, 6), 1)
        self.assertEqual(expired, 1)
        self.assertEqual([block for block, _, _ in late], [0, 1])
