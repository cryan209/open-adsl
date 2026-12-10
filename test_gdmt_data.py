import random
import unittest

import atm
import rs
from bitloading import Entry, UNITY
from gdmt_data import (FRAMES, Deframer, Deinterleaver, Framer, Interleaver, PathConfig,
                       Scrambler, constellation, crc8, demodulate, map_frame, modulate,
                       overhead_role, point, tone_order, unmap_frame)


class ConstellationTests(unittest.TestCase):
    def test_b2_and_b4_labels_follow_figure_7_17(self):
        self.assertEqual([point(n, 2) for n in range(4)], [(1, 1), (1, -1), (-1, 1), (-1, -1)])
        self.assertEqual(point(0, 4), (1, 1))
        self.assertEqual(point(3, 4), (3, 3))
        self.assertEqual(point(9, 4), (-3, 3))
        self.assertEqual(point(14, 4), (-1, -3))

    def test_b3_and_b5_labels_follow_figures_7_19_and_7_20(self):
        self.assertEqual(point(4, 3), (-3, 1))
        self.assertEqual(point(7, 3), (3, -1))
        rows = {5: (None, 24, 26, 20, 22, None), 3: (19, 9, 11, 1, 3, 17),
                1: (18, 8, 10, 0, 2, 16), -1: (31, 13, 15, 5, 7, 29),
                -3: (30, 12, 14, 4, 6, 28), -5: (None, 25, 27, 21, 23, None)}
        for y, labels in rows.items():
            for x, label in zip((-5, -3, -1, 1, 3, 5), labels):
                if label is not None:
                    self.assertEqual(point(label, 5), (x, y), label)

    def test_larger_constellations_expand_each_point_into_a_2x2_block(self):
        # Figure 7-18: label n becomes 4n, 4n+1, 4n+2, 4n+3 around 2·(X, Y).
        # Odd sizes expand from b = 5; b = 3 -> 5 uses Table 7-12 instead.
        for b in (2, 4, 6, 8, 10, 12, 5, 7, 9, 11, 13):
            for n in range(1 << b):
                x, y = point(n, b)
                block = {point(4 * n + i, b + 2) for i in range(4)}
                self.assertEqual(block, {(2 * x + dx, 2 * y + dy)
                                         for dx in (-1, 1) for dy in (-1, 1)}, (b, n))

    def test_points_round_trip_with_unit_power(self):
        rng = random.Random(3)
        for b in range(2, 16):
            points, _, scale, _ = constellation(b)
            power = sum(abs(complex(*p) * scale) ** 2 for p in points.values()) / len(points)
            self.assertAlmostEqual(power, 2.0)
            for _ in range(50):
                label = rng.randrange(1 << b)
                self.assertEqual(demodulate(modulate(label, b), b), label)


class ToneOrderTests(unittest.TestCase):
    def test_figure_7_11_example(self):
        bits = {0: 2, 1: 3, 2: 6, 3: 3, 4: 2, 5: 0}
        self.assertEqual(tone_order(bits), [0, 4, 1, 3, 2])

    def test_frame_bits_go_lsb_first_to_the_ordered_tones(self):
        table = (Entry(4, UNITY), Entry(2, UNITY), Entry(0, 0), Entry(2, UNITY))
        mapped = map_frame(bytes([0b10_01_11_00]), table)
        self.assertEqual(demodulate(mapped[2], 2), 0b00)   # Tone 2 first (2 bits).
        self.assertEqual(demodulate(mapped[4], 2), 0b11)
        self.assertEqual(demodulate(mapped[1], 4), 0b1001)
        self.assertEqual(unmap_frame(mapped, table), bytes([0b10011100]))


class CodingTests(unittest.TestCase):
    def test_reed_solomon_corrects_up_to_r_over_2_byte_errors(self):
        rng = random.Random(5)
        for r in (2, 4, 8, 16):
            message = bytes(rng.randrange(256) for _ in range(60))
            word = bytearray(message + rs.encode(message, r))
            for p in rng.sample(range(len(word)), r // 2):
                word[p] ^= rng.randrange(1, 256)
            self.assertEqual(rs.decode(bytes(word), r), (message, r // 2))

    def test_reed_solomon_generator_roots_are_alpha_0_to_r_minus_1(self):
        message = bytes(range(1, 20))
        word = message + rs.encode(message, 8)
        for i in range(8):
            value = 0
            for byte in word:
                value = rs.mul(value, rs.EXP[i]) ^ byte
            self.assertEqual(value, 0)

    def test_scrambler_follows_equation_7_15(self):
        # A zero input stays zero; a single 1 echoes at delays 18 and 23.
        scrambled = Scrambler()(bytes([1]) + bytes(5))
        stream = int.from_bytes(scrambled, "little")
        self.assertEqual([i for i in range(30) if stream >> i & 1], [0, 18, 23])
        data = bytes(random.Random(1).randrange(256) for _ in range(100))
        self.assertEqual(Scrambler(descramble=True)(Scrambler()(data)), data)

    def test_crc8_follows_equations_7_11_to_7_14(self):
        self.assertEqual(crc8(b""), 0)
        # Byte 0x01 clocked LSB first is M(D) = D^7, so crc(D) = D^15 mod G(D).
        remainder = 1
        for _ in range(15):
            remainder <<= 1
            if remainder & 0x100:
                remainder ^= 0x11D
        # crc(D) = c0·D^7 + ... + c7 and Figure 7-6 puts crc_i in bit i.
        expected = int(f"{remainder:08b}"[::-1], 2)
        self.assertEqual(crc8(bytes([1])), expected)

    def test_interleaver_delays_byte_i_by_d_minus_1_times_i(self):
        interleaver = Interleaver(5, 2)
        out = b"".join(interleaver.push(bytes(16 * j + i for i in range(5))) for j in range(3))
        self.assertEqual(list(out), [0, 0, 1, 0, 2, 16, 3, 17, 4, 18, 32, 19, 33, 20, 34])

    def test_deinterleaver_restores_codewords_with_dummy_bytes(self):
        rng = random.Random(7)
        for n, depth in ((5, 2), (30, 8), (245, 32), (64, 1)):
            words = [bytes(rng.randrange(256) for _ in range(n)) for _ in range(60)]
            tx, rx, got = Interleaver(n, depth), Deinterleaver(n, depth), []
            for w in words:
                got += rx.push(tx.push(w))
            self.assertEqual(got, words[:len(got)])
            self.assertGreaterEqual(len(got), 60 - depth)


class FramingTests(unittest.TestCase):
    def test_merged_sync_byte_roles_follow_table_7_6(self):
        roles = [overhead_role(f) for f in range(FRAMES)]
        self.assertEqual(roles[:6], ["crc", "ib", "eoc", "eoc", "aoc", "aoc"])
        self.assertEqual(roles[34:36], ["ib", "ib"])
        self.assertEqual(roles[66:], ["eoc", "eoc"])

    def test_burst_errors_are_spread_and_corrected(self):
        config = PathConfig(payload=40, parity=8, depth=8)
        framer, deframer = Framer(config), Deframer(config)
        rng = random.Random(11)
        sent, got = [], []
        for frame in range(3 * FRAMES):
            bearer = bytes(rng.randrange(256) for _ in range(config.payload))
            sent.append(bearer)
            line = bytearray(framer.push(bearer))
            if frame % 10 == 5:                 # 20-byte burst in one symbol.
                for i in range(10, 30):
                    line[i] ^= 0xA5
            got += [r.bearer for r in deframer.push(bytes(line))]
        self.assertEqual(got, sent[:len(got)])
        self.assertGreater(deframer.corrected, 0)
        self.assertEqual(deframer.uncorrectable, 0)
        self.assertEqual((deframer.crc_checked, deframer.crc_errors), (2, 0))


class AtmTests(unittest.TestCase):
    def test_idle_cell_hec_is_0x52(self):
        self.assertEqual(atm.hec(atm.IDLE_HEADER), 0x52)

    def test_delineation_finds_cells_from_an_arbitrary_offset(self):
        source = atm.CellSource()
        for i in range(30):
            source.submit(atm.header(0, 35), bytes([i]) * 48)
        cells = atm.Delineator()
        cells.push(bytes(17) + source.take(53 * 40))
        self.assertEqual(cells.state, "SYNC")
        payloads = [c[5] for c in cells.cells]
        self.assertEqual(payloads, list(range(payloads[0], payloads[0] + len(payloads))))
        self.assertGreater(len(payloads), 20)


if __name__ == "__main__":
    unittest.main()
