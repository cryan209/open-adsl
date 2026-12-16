import random
import unittest

import clear_eoc
import vdsl2_soc as S


def run(a, b, symbols, octets=2, corrupt=None):
    """Join two SOC ends octet by octet; `corrupt(direction, chunk)` may alter a chunk."""
    for n in range(symbols):
        x, y = a.take(octets), b.take(octets)
        if corrupt:
            x, y = corrupt("ab", n, x), corrupt("ba", n, y)
        b.push(x)
        a.push(y)


def reference_bits(count):
    """dn = dn-9 xor dn-11, registers all ONE (Figure 12-12), bit by bit."""
    reg = [1] * 11
    out = []
    for _ in range(count):
        d = reg[8] ^ reg[10]
        out.append(d)
        reg.insert(0, d)
        reg.pop()
    return out


class ScramblerTests(unittest.TestCase):
    def test_period_is_maximal(self):
        bits = reference_bits(3 * 2047)
        self.assertEqual(bits[:2047], bits[2047:4094])
        self.assertTrue(all(bits[:k] != bits[k:2 * k] for k in (89, 23, 1023)))

    def test_bits_per_subcarrier_from_dc(self):
        # Bits (b2i, b2i+1) belong to subcarrier i; Table 12-70 rotations.
        half = 64
        bits = reference_bits(2 * half)
        turn = {(0, 0): 1, (0, 1): 1j, (1, 1): -1, (1, 0): -1j}
        rot = S.rotations(0, range(1, half), half)
        self.assertEqual(rot, {k: turn[bits[2 * k], bits[2 * k + 1]] for k in range(1, half)})
        # (X, Y) -> (-Y, X) for 01 is a quarter turn anticlockwise.
        self.assertEqual(complex(2, 5) * 1j, complex(-5, 2))

    def test_free_running_skips_four_bits(self):
        half = 32
        bits = reference_bits(3 * (2 * half + 4))
        turn = {(0, 0): 1, (0, 1): 1j, (1, 1): -1, (1, 0): -1j}
        for s in range(3):
            base = s * (2 * half + 4)
            expect = {k: turn[bits[base + 2 * k], bits[base + 2 * k + 1]] for k in range(1, half)}
            self.assertEqual(S.rotations(s, range(1, half), half), expect)
            self.assertEqual(S.rotations(s, range(1, half), half, reset=True),
                             S.rotations(0, range(1, half), half))


class MappingTests(unittest.TestCase):
    def test_constellation_encoding(self):
        # 10.3.3.2: X and Y are odd integers whose sign bits are v1 and v0.
        self.assertEqual([S.point(v) for v in range(4)],
                         [1 + 1j, 1 - 1j, -1 + 1j, -1 - 1j])

    def test_two_octets_per_symbol(self):
        # Table 12-66 with b0..b15 = 1110 0100 then 0001 1011 (as written b7..b0).
        v = S.values(bytes([0b11100100, 0b00011011]), range(1, 41))
        self.assertEqual([v[k] for k in (1, 2, 3, 4)], [0, 1, 2, 3])
        self.assertEqual([v[k] for k in (6, 7, 8, 9)], [3, 2, 1, 0])
        self.assertEqual([v[k] for k in (5, 10, 15, 20)], [0, 0, 0, 0])
        self.assertEqual(v[21], v[1])
        self.assertEqual(v[39], v[9])

    def test_one_octet_per_symbol(self):
        # Table 12-67: odd 10n+1, 3, 5, 7 carry the octet; even and 10n+9 carry 00.
        v = S.values(bytes([0b11100100]), range(1, 41))
        self.assertEqual([v[k] for k in (1, 3, 5, 7)], [0, 1, 2, 3])
        self.assertTrue(all(v[k] == 0 for k in range(2, 41, 2)))
        self.assertEqual((v[9], v[19]), (0, 0))

    def test_read_back_through_noise(self):
        rng = random.Random(3)
        tones = list(range(33, 900))
        weight = {k: 1.0 for k in tones}
        for count in (1, 2):
            for s in range(20):
                octets = bytes(rng.getrandbits(8) for _ in range(count))
                rot = S.rotations(s, tones, 2048)
                sent = S.medley(octets, rot)
                noisy = {k: z + complex(rng.gauss(0, 0.8), rng.gauss(0, 0.8)) for k, z in sent.items()}
                got, points = S.read_medley(noisy, rot, weight, count)
                self.assertEqual(got, octets)
                self.assertEqual(points, sent)

    def test_synchro6(self):
        tones = list(range(1, 300))
        weight = {k: 1.0 for k in tones}
        reset = S.rotations(0, tones, 512, reset=True)
        scores = [S.synchro_score(S.synchro(i, reset), reset, weight) for i in range(15)]
        self.assertEqual(scores, [1.0] * 5 + [-1.0] * 5 + [1.0] * 5)
        idle = S.medley(b"\x7e\x7e", S.rotations(7, tones, 512))
        self.assertLess(abs(S.synchro_score(idle, reset, weight)), 0.3)


class FramingTests(unittest.TestCase):
    def test_segmentation_index(self):
        # 12.2.6: 93 is the third segment of nine.
        parts = S.segments(bytes(9 * 1000))
        self.assertEqual([seg for _, seg in parts][2], 0x93)
        self.assertEqual(S.segments(b"\x03" * 1024), [(b"\x03" * 1024, 0x11)])
        self.assertEqual(len(S.segments(bytes(1025))), 2)
        self.assertTrue(all(len(p) <= S.MAX_PAYLOAD for p, _ in S.segments(bytes(15 * 1024))))
        with self.assertRaises(ValueError):
            S.segments(bytes(15 * 1024 + 1))

    def test_frame_layout(self):
        # Figure 12-4: flag, message index, segmentation index, payload, FCS, flag.
        f = S.frame(0x01, 0x11, b"\x03\x7e")
        self.assertEqual(f[:5], bytes([0x7E, 0x01, 0x11, 0x03, 0x7D]))
        self.assertEqual(f[5], 0x5E)
        self.assertEqual(f[-1], 0x7E)

    def test_frame_payload_limits(self):
        for size in (0, 1025):
            with self.subTest(size=size), self.assertRaises(ValueError):
                S.frame(1, 0x11, bytes(size))

    def test_index_skips_zero(self):
        self.assertEqual(S.next_index(0xFE), 0xFF)
        self.assertEqual(S.next_index(0xFF), 0x01)


class ArProtocolTests(unittest.TestCase):
    def test_repeats_until_acknowledged(self):
        # 12.2.2: index 01, each frame followed by at least four idle flags.
        a, b = S.ArSoc("O"), S.ArSoc("R")
        a.send(b"\x01hello")
        one = S.frame(1, S.UNSEGMENTED, b"\x01hello") + bytes([S.FLAG] * 4)
        stream = a.take(3 * len(one))
        self.assertEqual(stream, one * 3)
        b.push(stream)
        self.assertEqual(list(b.messages), [b"\x01hello"])     # Delivered once.
        a.acknowledged()
        self.assertFalse(a.busy)
        self.assertEqual(a.take(5), bytes([S.FLAG] * 5))

    def test_segmented(self):
        a, b = S.ArSoc("O"), S.ArSoc("R")
        message = bytes(range(256)) * 5
        a.send(message)
        b.push(a.take(4000))
        self.assertEqual(list(b.messages), [message])


    def test_ar_requires_one_complete_ordered_repetition(self):
        r = S.ArSoc()
        tail = S.frame(1, 0x33, b"tail")
        r.push(tail + S.frame(1, 0x31, b"\x01head") + S.frame(1, 0x32, b"middle"))
        self.assertFalse(r.messages)       # The tail from the prior cycle cannot complete this one.
        r.push(S.frame(1, 0x31, b"\x01new") + S.frame(1, 0x33, b"tail"))
        self.assertFalse(r.messages)       # A missing middle invalidates this repetition.
        r.push(S.frame(1, 0x31, b"\x01new") + S.frame(1, 0x32, b"middle") + tail)
        self.assertEqual(list(r.messages), [b"\x01newmiddletail"])

    def test_ar_ignores_control_messages_and_wrong_index(self):
        r = S.ArSoc()
        for index, payload in ((1, b"\x0f"), (1, b"\x55"), (2, b"\x01ignored")):
            r.push(S.frame(index, 0x11, payload))
        self.assertFalse(r.messages)
        r.push(S.frame(1, 0x11, b"\x01valid"))
        self.assertEqual(list(r.messages), [b"\x01valid"])


class RqProtocolTests(unittest.TestCase):
    def test_exchange_and_acknowledgement(self):
        o, r = S.Soc(name="O"), S.Soc(name="R")
        o.send(b"\x03hello")
        o.send(b"\x06second")                 # Waits for the first to be acknowledged.
        run(o, r, 40)
        self.assertEqual(list(r.messages), [b"\x03hello"])
        self.assertEqual([i for i, _, _ in o.sent], [1])
        r.messages.clear()
        r.send(b"\x83reply")
        run(o, r, 40)
        self.assertEqual(list(o.messages), [b"\x83reply"])
        self.assertEqual(list(r.messages), [b"\x06second"])
        self.assertEqual([(i, c) for i, _, c in o.sent], [(1, 0x03), (2, 0x06)])
        self.assertEqual([(i, c) for i, _, c in r.sent], [(1, 0x83)])

    def test_segments_take_ack_seg(self):
        o, r = S.Soc(), S.Soc()
        big = bytes([0x88]) + bytes(random.Random(1).getrandbits(8) for _ in range(3000))
        r.send(big)
        run(o, r, 3000)
        self.assertEqual(list(o.messages), [big])
        self.assertEqual([s for _, s, _ in r.sent], [0x31, 0x32, 0x33])
        self.assertEqual([(i, s, c) for i, s, c in o.sent], [(1, 0x11, S.ACK_SEG), (2, 0x11, S.ACK_SEG)])
        self.assertEqual([i for i, _, _ in r.sent], [1, 2, 3])
        self.assertIsNotNone(r.outstanding)          # The last one waits for the reply.
        o.send(b"\x03ok")
        run(o, r, 20)
        self.assertIsNone(r.outstanding)
        self.assertEqual(r.index, 4)

    def test_only_ack_seg_advances_an_intermediate_segment(self):
        o = S.Soc()
        o.send(b"\x08" + bytes(1024))
        for seg, payload in ((0x11, b"\x83reply"), (0x21, b"\x0f")):
            o.push(S.frame(1, seg, payload))
        self.assertEqual([(i, s) for i, s, _ in o.sent], [(1, 0x21)])
        self.assertFalse(o.messages)
        o.push(S.frame(1, 0x11, b"\x0f"))
        self.assertEqual([(i, s) for i, s, _ in o.sent], [(1, 0x21), (2, 0x22)])
        o.push(S.frame(2, 0x11, b"\x0f"))   # Does not acknowledge the final segment.
        self.assertEqual(o.outstanding[:2], (2, 0x22))
        o.push(S.frame(2, 0x11, b"\x83reply"))
        self.assertIsNone(o.outstanding)
        self.assertEqual(list(o.messages), [b"\x83reply"])

    def test_bad_segments_do_not_advance_receive_state(self):
        r = S.Soc()
        r.push(S.frame(1, 0x31, b"\x08head"))
        for index, seg, payload in ((2, 0x33, b"gap"), (2, 0x22, b"wrong total"),
                                    (3, 0x32, b"wrong index"), (2, 0x30, b"zero segment"),
                                    (2, 0x32, bytes(1025))):
            # A CRC-valid peer frame, bypassing the transmitter's length check.
            r.push(clear_eoc.stuffed(bytes([index, seg]) + payload))
        self.assertFalse(r.messages)
        self.assertEqual(r.sent, [(1, 0x11, S.ACK_SEG)])
        r.push(S.frame(2, 0x32, b"middle") + S.frame(3, 0x33, b"tail"))
        self.assertEqual(list(r.messages), [b"\x08headmiddletail"])

    def test_one_byte_continuation_is_data_not_a_control_message(self):
        for payload in (b"\x0f", b"\x55"):
            with self.subTest(payload=payload):
                r = S.Soc()
                r.push(S.frame(1, 0x21, b"\x08head") + S.frame(2, 0x22, payload))
                self.assertEqual(list(r.messages), [b"\x08head" + payload])
                self.assertEqual(r.sent, [(1, 0x11, S.ACK_SEG)])

    def test_fcs_error_brings_a_repeat(self):
        o, r = S.Soc(), S.Soc()
        o.send(b"\x03" + bytes(range(1, 40)))
        hit = []

        def corrupt(direction, n, chunk):
            if direction == "ab" and n == 6 and not hit:
                hit.append(n)
                return bytes([chunk[0] ^ 0x01]) + chunk[1:]
            return chunk
        run(o, r, 80, corrupt=corrupt)
        self.assertEqual(list(r.messages), [b"\x03" + bytes(range(1, 40))])
        self.assertIn((0, 0, S.REPEAT_REQUEST), r.sent)
        self.assertEqual([i for i, _, c in o.sent if c == 0x03], [1, 1])     # Same index again.

    def test_timeout_then_abort(self):
        o = S.Soc(timeout=10, name="O")
        o.send(b"\x03")
        with self.assertRaises(S.SocError):
            for _ in range(100):
                o.take(2)
        self.assertEqual([c for _, _, c in o.sent], [0x03, S.REPEAT_REQUEST, S.REPEAT_REQUEST])

    def test_duplicates_are_dropped(self):
        o, r = S.Soc(), S.Soc()
        o.send(b"\x03a")
        run(o, r, 10)
        o._emit(*((1, 0x11, b"\x03a")), track=False)
        run(o, r, 10)
        self.assertEqual(list(r.messages), [b"\x03a"])


if __name__ == "__main__":
    unittest.main()
