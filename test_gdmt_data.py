import random
import unittest

import atm
import gdmt_data
import rs
from bitloading import Entry, UNITY
from gdmt_data import (FRAMES, NO_SYNC_ACTION, SYNC_AOC, Deframer, Deinterleaver, Framer,
                       Interleaver, Scrambler, constellation, crc8, demodulate, framing,
                       map_frame, modulate, overhead_role, point, tone_order, unmap_frame)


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


class MultiFrameCodewordTests(unittest.TestCase):
    """S > 1: one RS codeword over S mux data frames (7.4.1.2.2, Table 7-7)."""

    def test_buffer_sizes(self):
        config = gdmt_data.framing(3, [0] * 7, [30] + [0] * 6, 4, 0, 4, 8, 2)
        b = config.interleaved
        self.assertEqual((b.k, b.parity, b.n, b.codeword), (31, 8, 35, 70))
        self.assertEqual(config.bytes, 35)

    def test_invalid_s(self):
        with self.assertRaises(ValueError):
            gdmt_data.Buffer((10,), 8, 1, s=3)
        with self.assertRaises(ValueError):
            gdmt_data.Buffer((10,), 6, 1, s=4)          # RI not a multiple of S.

    def test_round_trip_with_errors(self):
        for s, rsi, depth, k in ((2, 4, 4, 30), (4, 2, 16, 17), (16, 1, 2, 6)):
            config = gdmt_data.framing(3, [0] * 7, [k] + [0] * 6, 4, 0, rsi, depth, s)
            framer, deframer = gdmt_data.Framer(config), gdmt_data.Deframer(config)
            rng = random.Random(s)
            sent, got = [], []
            for i in range(250):
                payload = bytes(rng.randrange(256) for _ in range(k))
                sent.append(payload)
                line = bytearray(framer.push(interleaved=payload))
                if i % 37 == 5:
                    line[1] ^= 0x55
                got += [r.bearer for r in deframer.push(bytes(line))]
            self.assertGreater(len(got), 150)       # Less the S x D frame delay.
            self.assertEqual(got, sent[:len(got)])
            self.assertGreater(deframer.count("corrected"), 0)
            self.assertEqual(deframer.count("crc_errors"), 0)

    def test_codewords_start_with_the_superframe(self):
        """7.4.1.2.2: S x D symbols after the first, the first codeword is whole.

        The 502T's firmware expects this, and a codeword interleaved in one
        go must give the same line bytes.
        """
        for s, rsi, depth, k in ((2, 8, 16, 83), (4, 4, 8, 40), (8, 2, 4, 20), (16, 1, 4, 6)):
            with self.subTest(s=s):
                b = gdmt_data.framing(3, [0] * 7, [k] + [0] * 6, 4, 0, rsi, depth, s).interleaved
                self.assertEqual(gdmt_data.start_fill(b), 0)
                transmit = gdmt_data._Transmit(b, True)
                scrambler, whole = gdmt_data.Scrambler(), gdmt_data.Interleaver(b.codeword, depth)
                deinterleaver = gdmt_data.Deinterleaver(b.codeword, depth)
                message, line, expected, words = b"", b"", b"", []
                rng = random.Random(s)
                for frame in range(10 * s * depth):
                    payload = bytes(rng.randrange(256) for _ in range(k))
                    out = transmit.push(1, 0, None, payload, False)
                    self.assertEqual(len(out), b.n)
                    line += out
                    message += scrambler(bytes([0]) + payload)
                    if frame % s == s - 1:
                        word = message + gdmt_data.rs.encode(message, b.parity)
                        expected += whole.push(word)
                        words.append(word)
                        message = b""
                    if not frame:
                        first = None
                    got = deinterleaver.push(out)
                    if got and first is None:
                        first = frame
                        self.assertEqual(got[0], words[0])
                self.assertEqual(line, expected)
                self.assertLess(first, s * depth)
                self.assertGreaterEqual(first, s * (depth - 1))

    def test_a_shallow_interleaver_starts_late(self):
        for s, rsi, depth, late in ((2, 8, 1, True), (2, 0, 1, False), (2, 8, 2, False)):
            b = gdmt_data.framing(3, [0] * 7, [30] + [0] * 6, 4, 0, rsi, depth, s).interleaved
            self.assertEqual(gdmt_data.start_fill(b), b.n * late)


class HalfSTests(unittest.TestCase):
    """S = 1/2: two RS codewords per frame and Table 7-9 dummy bytes."""

    def test_table_7_9_dummy_bytes(self):
        cases = {(41, 41): (41, (0, 0)), (40, 40): (41, (1, 1)),
                 (41, 40): (41, (0, 1)), (40, 39): (41, (1, 2))}
        for lengths, expected in cases.items():
            self.assertEqual(gdmt_data.interleaver_width(lengths), expected)

    def test_constant_bytes_per_frame(self):
        for lengths in ((41, 40), (40, 39), (40, 40)):
            for depth in (1, 4, 64):
                interleaver = gdmt_data.Interleaver(lengths, depth)
                sizes = {sum(len(interleaver.push(bytes(n))) for n in lengths)
                         for _ in range(150)}
                self.assertEqual(sizes, {sum(lengths)})

    def test_round_trip_above_255_bytes(self):
        for k, depth in ((300, 64), (301, 16), (299, 1), (302, 64), (302, 2)):
            config = gdmt_data.framing(3, [0] * 7, [k] + [0] * 6, 4, 0, 16, depth, 0)
            b = config.interleaved
            self.assertEqual(b.n, b.k + 16)                   # RI = RSI/2 per codeword.
            self.assertEqual(sum(b.codewords), b.n)
            framer, deframer = gdmt_data.Framer(config), gdmt_data.Deframer(config)
            rng = random.Random(k)
            sent, got = [], []
            for i in range(200):
                payload = bytes(rng.randrange(256) for _ in range(k))
                sent.append(payload)
                line = bytearray(framer.push(interleaved=payload))
                if i % 29 == 7:
                    line[5] ^= 0xFF
                got += [r.bearer for r in deframer.push(bytes(line))]
            self.assertGreater(len(got), 150)
            self.assertEqual(got, sent[:len(got)])
            self.assertGreater(deframer.count("corrected"), 0)
            self.assertEqual(deframer.count("crc_errors"), 0)


class FramingTests(unittest.TestCase):
    def test_missing_line_symbols_follow_interleaving_and_skip_crc(self):
        for s in (0, 1, 2):
            with self.subTest(symbols_per_codeword=s):
                config = framing(3, [0], [40], 0, 0, 8, 8, s=s)
                framer, deframer = Framer(config), Deframer(config)
                reports = []
                for i in range(4 * FRAMES):
                    line = framer.push(interleaved=bytes([i % 256]) * 40)
                    reports.extend(deframer.erase() if FRAMES <= i < 2 * FRAMES
                                   else deframer.push(line))
                self.assertEqual([r.frame for r in reports], list(range(len(reports))))
                lost = [r for r in reports if r.erased]
                self.assertGreaterEqual(len(lost), FRAMES)
                self.assertTrue(all(r.uncorrectable and r.crc_error is None for r in lost))
                self.assertEqual(reports[-1].bearer, bytes([reports[-1].frame % 256]) * 40)
                self.assertEqual(deframer.count("crc_errors"), 0)
                self.assertGreater(deframer.count("crc_checked"), 0)

    def test_merged_sync_byte_roles_follow_table_7_6(self):
        roles = [overhead_role(f) for f in range(FRAMES)]
        self.assertEqual(roles[:6], ["crc", "ib", "eoc", "eoc", "aoc", "aoc"])
        self.assertEqual(roles[34:36], ["ib", "ib"])
        self.assertEqual(roles[66:], ["eoc", "eoc"])

    def test_burst_errors_are_spread_and_corrected(self):
        config = framing(3, [0], [40], 0, 0, 8, 8)
        framer, deframer = Framer(config), Deframer(config)
        rng = random.Random(11)
        sent, got = [], []
        for frame in range(3 * FRAMES):
            bearer = bytes(rng.randrange(256) for _ in range(40))
            sent.append(bearer)
            line = bytearray(framer.push(interleaved=bearer))
            if frame % 10 == 5:                 # 20-byte burst in one symbol.
                for i in range(10, 30):
                    line[i] ^= 0xA5
            got += [r.bearer for r in deframer.push(bytes(line))]
        self.assertEqual(got, sent[:len(got)])
        self.assertGreater(deframer.count("corrected"), 0)
        self.assertEqual(deframer.count("uncorrectable"), 0)
        self.assertEqual((deframer.count("crc_checked"), deframer.count("crc_errors")), (2, 0))

    def test_buffer_sizes_follow_equations_7_1_to_7_10(self):
        down_bf, down_bi = [10, 0, 0, 0, 2, 0, 0], [0, 20, 0, 0, 0, 0, 0]
        full = framing(1, down_bf, down_bi, 4, 4, 16, 8)
        # KF = fast byte + 12 bearer bytes + AEX + LEX; KI = sync + 20 + AEX + LEX.
        self.assertEqual((full.fast.k, full.fast.n), (15, 19))
        self.assertEqual((full.interleaved.k, full.interleaved.n), (23, 39))
        reduced = framing(2, down_bf, down_bi, 4, 4, 16, 8)
        self.assertEqual((reduced.fast.k, reduced.interleaved.k), (13, 21))
        # Upstream LSx only: LEX but no AEX in full overhead framing.
        self.assertEqual(framing(0, [5, 0, 0], [0, 0, 0], 0, 2, 0, 1).fast.k, 7)
        # Single latency in modes 0-2 still sends the other buffer's byte.
        single = framing(2, [0], [40], 0, 0, 8, 8)
        self.assertEqual((single.fast.n, single.interleaved.n), (1, 49))
        merged = framing(3, [0], [40], 0, 0, 8, 8)
        self.assertEqual((merged.fast.n, merged.interleaved.n), (0, 49))
        with self.assertRaises(ValueError):
            framing(3, down_bf, down_bi, 4, 4, 16, 8)

    def test_overhead_bytes_follow_tables_7_5_and_7_6(self):
        def first_frames(config, buffer):
            deframer = Deframer(config)
            framer = Framer(config)
            reports = []
            for _ in range(FRAMES + 40):
                fast = bytes(config.fast.payload)
                inter = bytes(config.interleaved.payload)
                reports += [r for r in deframer.push(framer.push(fast, inter))
                            if r.buffer == buffer]
            return [r.sync for r in reports[:FRAMES]]

        full = framing(1, [4, 0, 0, 0, 0, 0, 0], [0, 8, 0, 0, 0, 0, 0], 4, 0, 0, 2)
        fast = first_frames(full, "fast")
        self.assertEqual(fast[1], 0xFF)
        self.assertEqual(fast[34:36], [0xFF, 0xFF])
        self.assertEqual(set(fast[2:34] + fast[36:]), {NO_SYNC_ACTION})
        self.assertEqual(set(first_frames(full, "interleaved")[1:]), {SYNC_AOC})
        reduced = framing(2, [4, 0, 0, 0, 0, 0, 0], [0, 8, 0, 0, 0, 0, 0], 4, 0, 0, 2)
        self.assertEqual(set(first_frames(reduced, "interleaved")[1:]), {0x00})

    def test_dual_latency_frames_round_trip(self):
        config = framing(2, [6, 0, 0, 0, 2, 0, 0], [0, 30, 0, 0, 0, 0, 0], 4, 4, 8, 16)
        framer, deframer = Framer(config), Deframer(config)
        rng = random.Random(3)
        sent = {"fast": [], "interleaved": []}
        got = {"fast": [], "interleaved": []}
        for _ in range(2 * FRAMES):
            fast = bytes(rng.randrange(256) for _ in range(8))
            inter = bytes(rng.randrange(256) for _ in range(30))
            sent["fast"].append(fast)
            sent["interleaved"].append(inter)
            line = framer.push(fast, inter)
            self.assertEqual(len(line), config.bytes)
            for report in deframer.push(line):
                got[report.buffer].append(report.bearer)
        self.assertEqual(got["fast"], sent["fast"])           # No interleaving delay.
        self.assertEqual(got["interleaved"], sent["interleaved"][:len(got["interleaved"])])
        self.assertLess(len(got["interleaved"]), len(got["fast"]))
        self.assertEqual(deframer.count("crc_errors"), 0)
        self.assertEqual(deframer.buffers["fast"].crc_checked, 1)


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
