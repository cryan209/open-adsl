import math
import random
import unittest

import bitloading
import trellis
from bitloading import Entry, UNITY
from gdmt_data import constellation, map_frame, unmap_frame
from gdmt_messages import Latency, RateOption
from gdmt_init import best_option, dual, option, scaled

# Figure 7-16: 4-D cosets leaving each state S and entering each state T,
# uppermost branch first.
LEAVING = ["0246", "1357", "2064", "3175", "4602", "5713", "6420", "7531",
           "2064", "3175", "0246", "1357", "6420", "7531", "4602", "5713"]
ENTERING = ["0426", "2604", "4062", "6240", "1537", "3715", "5173", "7351",
            "2604", "0426", "6240", "4062", "3715", "1537", "7351", "5173"]


def table_for(bits):
    return tuple(Entry(b, UNITY if b else 0) for b in bits)


class EncoderTests(unittest.TestCase):
    def test_state_machine_reproduces_figure_7_16(self):
        entering = {t: [] for t in range(16)}
        for s in range(16):
            branches = sorted((trellis.next_state(s, u1, u2), u2 << 2 | u1 << 1 | (s & 1))
                              for u1 in (0, 1) for u2 in (0, 1))
            self.assertEqual("".join(str(c) for _, c in branches), LEAVING[s], s)
            for t, coset in branches:
                entering[t].append((s, coset))
        for t in range(16):
            self.assertEqual("".join(str(c) for _, c in sorted(entering[t])), ENTERING[t], t)

    def test_zero_forcing_reaches_state_zero_in_two_steps(self):
        for s in range(16):
            for _ in range(2):
                s = trellis.next_state(s, ((s >> 1) ^ (s >> 3)) & 1, (s >> 2) & 1)
            self.assertEqual(s, 0)

    def test_coset_mapping_follows_table_7_11(self):
        # (u3 u2 u1 u0) -> 2-D cosets (v, w), from the table's last column.
        rows = {0b0000: (0, 0), 0b1000: (3, 3), 0b0100: (0, 3), 0b1100: (3, 0),
                0b0010: (2, 2), 0b1010: (1, 1), 0b0110: (2, 1), 0b1110: (1, 2),
                0b0001: (0, 2), 0b1001: (3, 1), 0b0101: (0, 1), 0b1101: (3, 2),
                0b0011: (2, 0), 0b1011: (1, 3), 0b0111: (2, 3), 0b1111: (1, 0)}
        for u, expected in rows.items():
            self.assertEqual(trellis.cosets(u & 1, u >> 1 & 1, u >> 2 & 1, u >> 3), expected)

    def test_point_labels_lie_in_their_figure_7_15_coset(self):
        for b in range(2, 16):
            points = constellation(b)[0]
            for label, (x, y) in points.items():
                self.assertEqual(label & 3, ((x >> 1) & 1) << 1 | ((y >> 1) & 1))

    def test_figure_7_12_bit_counts(self):
        bits = {1: 3, 2: 5, 3: 7, 4: 5, 5: 3, 6: 0}
        self.assertEqual(trellis.pairs(bits), [(None, 1), (5, 2), (4, 3)])
        self.assertEqual(trellis.data_bits(bits), 16)
        self.assertEqual(sum(bits.values()), 16 + bitloading.trellis_overhead(5))


class DecoderTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(8)

    def table(self, n, low, high):
        while True:
            bits = [self.rng.randint(low, high) for _ in range(n)]
            if trellis.data_bits(dict(enumerate(bits, 1))) % 8 == 0:
                return table_for(bits)

    def test_clean_round_trip_for_odd_and_even_tone_counts(self):
        for n in (4, 5, 17, 40):
            for low, high in ((2, 4), (2, 15), (8, 15)):
                table = self.table(n, low, high)
                size = trellis.data_bits({i: e.bits for i, e in enumerate(table, 1)}) // 8
                frame = bytes(self.rng.randrange(256) for _ in range(size))
                self.assertEqual(trellis.decode(trellis.encode(frame, table), table), frame)

    def test_g993_2_tone_ordering(self):
        # 10.3.2.1: zero-bit entries of b' carry nothing; the loaded tones pair
        # in t order, with b'0 = 0 prepended when their count is odd.
        bits = {1: 0, 2: 3, 3: 4, 4: 0, 5: 2, 6: 5, 7: 6}
        order = trellis.G993Order((4, 1, 7, 2, 6, 3, 5))
        self.assertEqual(trellis.pairs(bits, order), [(None, 7), (2, 6), (3, 5)])
        self.assertEqual(trellis.data_bits(bits, order), (6 - 1) + (3 + 5 - 1) + (4 + 2 - 1) - 4)
        table = table_for([bits[k] for k in range(1, 8)])
        stream = self.rng.getrandbits(trellis.data_bits(bits, order))
        points = trellis.encode_bits(stream, table, order)
        self.assertEqual(trellis.decode_bits(points, table, order), stream)
        with self.assertRaises(ValueError):
            trellis.pairs({1: 1, 2: 1, 3: 2, 4: 2, 5: 2}, trellis.G993Order((1, 2, 3, 4, 5)))

    def test_viterbi_beats_uncoded_decisions_on_the_same_constellations(self):
        table = self.table(40, 6, 6)
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        size = trellis.data_bits(bits) // 8
        coded_errors = uncoded_errors = 0
        for _ in range(30):
            frame = bytes(self.rng.randrange(256) for _ in range(size))
            points = trellis.encode(frame, table)
            # 21 dB SNR: uncoded 64-QAM makes errors, the code should not.
            sigma = math.sqrt(sum(abs(z) ** 2 for z in points.values())
                              / len(points) / 10 ** 2.1 / 2)
            noise = {k: complex(self.rng.gauss(0, sigma), self.rng.gauss(0, sigma))
                     for k in points}
            got = trellis.decode({k: z + noise[k] for k, z in points.items()}, table)
            coded_errors += sum(a != b for a, b in zip(got, frame))
            raw = bytes(self.rng.randrange(256) for _ in range(sum(bits.values()) // 8))
            uncoded = map_frame(raw, table)
            got = unmap_frame({k: z + noise[k] for k, z in uncoded.items()}, table)
            uncoded_errors += sum(a != b for a, b in zip(got, raw))
        self.assertEqual(coded_errors, 0)
        self.assertGreater(uncoded_errors, 5)


class LoadingTests(unittest.TestCase):
    def test_fit_adds_the_trellis_overhead(self):
        snr = {k: 40.0 + (k % 7) for k in range(1, 32)}
        table = bitloading.fit("c", snr, 200, trellis=True, gap_db=6.8)
        loaded = sum(1 for e in table if e.bits)
        self.assertEqual(sum(e.bits for e in table), 200 + (loaded + 1) // 2 + 4)
        self.assertEqual(trellis.data_bits({i: e.bits for i, e in enumerate(table, 1)}), 200)

    def test_fit_drops_a_tone_and_its_overhead(self):
        # 25 two-bit tones carry 33 data bits, 24 carry 32.
        snr = {k: 20.0 for k in range(7, 32)}
        table = bitloading.fit("c", snr, 32, trellis=True, gap_db=6.8)
        self.assertEqual(sorted(e.bits for e in table), [0] * 7 + [2] * 24)
        self.assertEqual(trellis.data_bits({i: e.bits for i, e in enumerate(table, 1)}), 32)

    def test_best_option_respects_framing_and_dual_latency(self):
        options = (dual(96, 96, 12, 12), option(64, 8))
        self.assertEqual(best_option(options, "down", 4000, mode=2), 1)
        self.assertEqual(best_option(options, "down", 4000, mode=3), 2)
        self.assertEqual(best_option(options, "down", 4000, mode=2, dual=False), 2)

    def test_scaled_options_keep_the_template_split(self):
        template = dual(96, 96, 12, 12)
        o = scaled(template, {"down": 1600, "up": 160}, 2)
        self.assertLessEqual(o.bits("down", 2), 1600)
        self.assertLessEqual(o.bits("up", 2), 160)
        self.assertEqual(o.bf[0], o.bi[1])
        self.assertEqual(o.bf[7], o.bi[8])
        self.assertGreater(o.bits("down", 2), 1600 - 8 * 3)



class FarPointTests(unittest.TestCase):
    """Received points far outside a constellation, as after an impulse."""

    def test_nearest_beyond_a_cross_corner(self):
        # The 15-bit cross leaves out corners wider than the local search
        # reaches; each coset still gets its nearest point.
        _, inverse, scale, _ = constellation(15)
        rng = random.Random(1)
        for _ in range(300):
            z = complex(rng.gauss(0, 3), rng.gauss(0, 3))
            px, py = z.real / scale, z.imag / scale
            for c, (d, label) in enumerate(trellis._nearest(z, 15)):
                rx, ry = (3 if c & 2 else 1), (3 if c & 1 else 1)
                best = min((x - px) ** 2 + (y - py) ** 2
                           for x, y in inverse if x % 4 == rx and y % 4 == ry)
                self.assertEqual(d, best)
                x, y = next(p for p, v in inverse.items() if v == label)
                self.assertEqual((x % 4, y % 4), (rx, ry))

    def test_decoder_survives_an_impulse(self):
        table = tuple(Entry(15, 512) for _ in range(40))
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        stream = random.Random(2).getrandbits(trellis.data_bits(bits))
        points = trellis.encode_bits(stream, table)
        hit = {k: z * (8 if k % 7 == 0 else 1) for k, z in points.items()}
        self.assertIsInstance(trellis.decode_bits(hit, table), int)
        self.assertEqual(trellis.decode_bits(points, table), stream)


if __name__ == "__main__":
    unittest.main()
