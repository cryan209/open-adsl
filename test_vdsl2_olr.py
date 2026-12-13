import unittest

import bitloading
import trellis
import vdsl2_olr as olr
from bitloading import Entry

U = bitloading.UNITY


def line(bits):
    """A table with `bits` on subcarriers 1.., all at unity gain."""
    return tuple(Entry(b, U) for b in bits)


class MessageTests(unittest.TestCase):
    def test_request_type1_layout(self):
        # Table 11-6: 01 04 Nf, then [0000 iiii iiii iiii gggg gggg gggg bbbb], then SC.
        m = olr.request_type1([(1500, 0x200, 9), (0x123, 0xABC, 15)])
        self.assertEqual(m.hex(), "0104" "0002" "05dc2009" "0123abcf" "c0")
        self.assertEqual(olr.parse(m), ("request1", [(1500, 0x200, 9), (0x123, 0xABC, 15)], 0xC0))

    def test_responses(self):
        self.assertEqual(olr.defer_type1(olr.BUSY).hex(), "018101")
        self.assertEqual(olr.parse(olr.defer_type1(olr.INVALID)), ("defer1", olr.INVALID))
        self.assertEqual(olr.parse(olr.iack(0x05)), ("iack", 0x05))

    def test_malformed(self):
        for m in (b"", b"\x01\x04", bytes.fromhex("0104000105dc2009"),     # No SC.
                  bytes.fromhex("010400011fff2009c0"),                    # Reserved bits.
                  bytes.fromhex("02810100"), bytes.fromhex("0199ff")):
            self.assertIsNone(olr.parse(m), m.hex())
        for bad in ([], [(1 << 12, 0, 0)], [(1, 0, 16)], [(1, 0, 2)] * 129):
            with self.assertRaises(ValueError):
                olr.request_type1(bad)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.table = line([0, 4, 4, 6, 6, 8, 8, 2])
        self.tones = range(1, 9)
        self.order = tuple(self.tones)

    def swap(self, changes, coded=True, pilots=()):
        return olr.apply(self.table, changes, self.tones, pilots, self.order, coded)

    def test_valid_swap_keeps_l(self):
        new = self.swap([(6, U, 7), (7, U, 9)])
        self.assertEqual([e.bits for e in new], [0, 4, 4, 6, 6, 7, 9, 2])
        # Unloading a subcarrier and loading another: L counts pairs, 10.3.2.1.
        self.assertIsNotNone(self.swap([(8, U, 0), (1, U, 2)]))

    def test_invalid(self):
        self.assertIsNone(self.swap([(6, U, 7)]))                  # L changes.
        self.assertIsNone(self.swap([(6, U, 5), (7, U, 9), (2, U, 5)]))
        self.assertIsNone(self.swap([(6, U, 1), (7, U, 9)], coded=False))   # 1 bit.
        self.assertIsNone(self.swap([(9, U, 2), (8, U, 0)]))       # Outside MEDLEY.
        self.assertIsNone(self.swap([(1, U, 2), (8, U, 0)], pilots=(1,)))
        self.assertIsNone(self.swap([(6, 50, 7), (7, U, 9)]))      # gi below -14.5 dB.


class PlanTests(unittest.TestCase):
    def run_plan(self, coded):
        bits = [0] * 4 + [10] * 60
        table = line(bits)
        order = tuple(range(1, 65))
        gap = olr.gap_db(coded)
        snr = {k: gap + 6.0 + 10 * __import__("math").log10(2 ** 10 - 1) + (k % 5) * 0.6
               for k in range(5, 65)}
        snr.update({k: 12.0 for k in range(1, 5)})                 # Unloaded, too poor.
        snr[30] = snr[31] = 25.0                                   # Hit by an interferer.
        changes = olr.plan(table, order, snr, range(1, 65), 6.0, coded)
        new = olr.apply(table, changes, range(1, 65), (), order, coded)
        return table, new, snr, order

    def test_moves_bits_off_the_bad_subcarriers(self):
        for coded in (True, False):
            with self.subTest(coded=coded):
                table, new, snr, order = self.run_plan(coded)
                self.assertIsNotNone(new)
                self.assertEqual(olr.data_bits(new, order, coded),
                                 olr.data_bits(table, order, coded))
                for k in (30, 31):
                    self.assertGreaterEqual(olr.margin(snr[k], new[k - 1].bits, coded), 6.0)
                for k in range(1, 65):
                    if new[k - 1].bits > table[k - 1].bits:
                        self.assertGreaterEqual(olr.margin(snr[k], new[k - 1].bits, coded), 4.5)
                self.assertEqual([new[k - 1].bits for k in range(1, 5)], [0] * 4)

    def test_nothing_to_do(self):
        table = line([0] + [6] * 10)
        snr = {k: 40.0 for k in range(1, 12)}
        self.assertIsNone(olr.plan(table, tuple(range(1, 12)), snr, range(1, 12), 6.0, True))


if __name__ == "__main__":
    unittest.main()
