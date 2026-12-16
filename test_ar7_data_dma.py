import unittest

from tools.ar7.data_dma import ARM, Buffer, RX_ARM, RX_POINTER, TX_ARM, TX_POINTER, armed_buffers, compare_payload


def writes():
    # State-116 IRQ: downstream armed first, then upstream.
    return [(0x3bc0, RX_POINTER, 0x8000e951), (0x3be4, RX_ARM, 238),
            (0x3bfc, RX_ARM, ARM | 238), (0x3b2c, TX_POINTER, 0x8000e901),
            (0x3b4c, TX_ARM, 35), (0x3b64, TX_ARM, ARM | 35)]


class DataDmaTraceTests(unittest.TestCase):
    def test_native_descriptor_lengths_match_negotiated_symbol_rates(self):
        tx, rx = armed_buffers(writes())
        self.assertEqual((tx, rx), (Buffer(0x8000e901, 35), Buffer(0x8000e951, 238)))
        self.assertEqual((tx.octets * 32, rx.octets * 32), (1120, 7616))

    def test_reject_missing_count_and_stale_pointer(self):
        for omitted in (0, 1, 2, 3, 4, 5):
            with self.subTest(omitted=omitted):
                events = writes()
                del events[omitted]
                with self.assertRaises(ValueError):
                    armed_buffers(events)

    def test_reject_wrong_count_or_duplicate_arm(self):
        events = writes()
        events[-2] = (0x3b4c, TX_ARM, 34)
        for bad in (events, writes() + writes()[-1:]):
            with self.assertRaises(ValueError):
                armed_buffers(bad)


    def test_compare_reports_payload_bursts_and_length_errors(self):
        expected = bytes(range(238))
        for first in (231, 223, 215):
            damaged = expected[:first] + bytes(238-first)
            self.assertEqual(compare_payload(expected, damaged).mismatches,
                             tuple(range(first, 238)))
        self.assertEqual(compare_payload(expected, expected[:-1]).mismatches, (237,))
        self.assertEqual(compare_payload(expected, expected+b"\0").mismatches, (238,))
        self.assertFalse(compare_payload(expected, expected).mismatches)
