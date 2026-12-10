import unittest

from bitloading import Entry, allocate, decode, encode


class BitLoadingTests(unittest.TestCase):
    def test_wire_vectors(self):
        for sender, count in (("c", 31), ("r", 255)):
            rows = (Entry(5, 640),) + (Entry(),) * (count - 2) + (Entry(15, 512),)
            wire = encode(sender, rows)
            self.assertEqual(len(wire), 2 * count)
            self.assertEqual(wire[:2], bytes.fromhex("0528"))
            self.assertEqual(wire[-2:], bytes.fromhex("0f20"))
            self.assertEqual(decode(sender, wire), rows)
            with self.assertRaises(ValueError):
                decode(sender, wire[:-1])

    def test_snr_mask_pilot_and_ceiling(self):
        snr = {1: 45, 2: 29, 3: 11, 4: 60, 5: 45}
        options = dict(masked={4}, pilots={5: 512}, max_bits=7)
        rows = allocate("c", snr, **options)
        self.assertEqual([e.bits for e in rows[:6]], [7, 4, 0, 0, 0, 0])
        self.assertEqual(rows[4].gain, 512)
        self.assertLess(allocate("c", snr, margin_db=12, **options)[1].bits, rows[1].bits)
