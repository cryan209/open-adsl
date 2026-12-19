import unittest
from tools.nokia.duplex import run_duplex
from gdmt_training import FS


class DuplexRingTests(unittest.TestCase):
    def test_independent_clock_transfers_every_sequence(self):
        payload = [bytes((i,)) * 16 for i in range(10)]
        stats, _, completions, misses = run_duplex(
            payload, lambda b: b, buffer_blocks=3, block_samples=FS//50)
        self.assertEqual(len(completions), len(payload))
        self.assertFalse(misses)
        self.assertEqual(stats['played'], len(payload))
        self.assertTrue(stats['wire_exact'])

    def test_stall_not_hidden_by_lossless_late_replay(self):
        payload = [bytes((i,)) * 16 for i in range(12)]
        stats, _, _, misses = run_duplex(
            payload, lambda b: b, buffer_blocks=2, block_samples=FS//50,
            stall_block=3, stall_periods=5)
        self.assertIn(3, [row[0] for row in misses])
        self.assertGreater(stats['rx_overflow'], 0)
        self.assertGreater(stats['tx_underrun'], 0)
        self.assertGreater(stats['work_wall_max_ns'], stats['work_cpu_max_ns'])
        self.assertFalse(stats['wire_exact'])


if __name__ == '__main__':
    unittest.main()
