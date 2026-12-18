import unittest
from dataclasses import replace

import bitloading
import gdmt_data
import gdmt_messages
import glite
import hdsl


class HDSL(unittest.TestCase):
    def test_geometry_and_crc_positions(self):
        for n, length, first, protected in ((3, 2351, 1185, 4682), (2, 3503, 1761, 6986),
                                             (1, 6959, 3489, 13898)):
            tx = hdsl.Line(n)
            self.assertEqual(min(tx.skip)+15, first)  # one-based, including SW
            self.assertEqual(2*length - 14 - len(tx.skip), protected)
            plain = bytes(hdsl.CORE//n)
            short = tx.encode(plain)
            long = tx.encode(plain, stuffed=True)
            self.assertEqual((len(short), len(long)), (length, length+2))
            self.assertEqual(short[:7], (3, 3, 3, -3, -3, 3, -3))
            self.assertEqual((len(short)+len(long))*1000, 12*hdsl.BAUD[n])
            self.assertEqual(short[7:13], (1, 3, -3, -3, 1, 1))
            with self.assertRaises(ValueError):
                hdsl.Line(n).decode(short+(3,))
            with self.assertRaises(ValueError):
                hdsl.Line(n).decode((-3,)+short[1:])

    def test_crc_against_polynomial_division(self):
        for value in (1, 13, 0x6524, 0x734cda52f37b):
            remainder = value << 6
            while remainder.bit_length() > 6:
                remainder ^= 0x43 << (remainder.bit_length()-7)
            self.assertEqual(hdsl.crc6(map(int, bin(value)[2:])), remainder)

    def test_frames_and_crossed_pairs(self):
        core = bytes((i*37+1) % 251 for i in range(hdsl.CORE))
        for n in (1, 2, 3):
            stripes = hdsl.split(core, n)
            self.assertEqual(stripes[-1][:3], core[n-1:3*n:n])
            tx = [hdsl.Line(n) for _ in stripes]
            rx = [hdsl.Line(n) for _ in stripes]
            ids = hdsl.PairOrder(n) if n > 1 else None
            for frame in range(6):
                wires = [line.encode(stripes[i], z=bytes([hdsl.identity(n, i+1)])+b'12345',
                                     eoc=0x125a, stuffed=bool(frame%2)) for i, line in enumerate(tx)]
                decoded = [line.decode(q) for line, q in zip(rx, reversed(wires))]
                for item in decoded:
                    self.assertEqual(item.eoc, 0x125a)
                    self.assertEqual(item.z[1:], b'12345')
                    self.assertIs(item.previous_ok, True if frame else None)
                if ids:
                    order = ids.observe([item.z[0] for item in decoded])
                    self.assertEqual(order, tuple(reversed(range(n))) if frame == 5 else None)
                else:
                    order = (0,)
            self.assertEqual(hdsl.join([decoded[i].payload for i in order]), core)

    def test_identification_reset_and_duplicates(self):
        ids = hdsl.PairOrder(2)
        for _ in range(7):
            self.assertIsNone(ids.observe([0xbf, 0xbf]))
        for _ in range(5):
            self.assertIsNone(ids.observe([0xbf, 0x7f]))
        self.assertIsNone(ids.observe([0xbf, 0xff]))
        for _ in range(5):
            self.assertIsNone(ids.observe([0xbf, 0x7f]))
        self.assertEqual(ids.observe([0xbf, 0x7f]), (0, 1))

    def test_delayed_check_and_error_multiplication(self):
        for sender, offset in [('LTU', 5), ('NTU', 18)]:
            tx, rx = hdsl.Line(2, sender), hdsl.Line(2, sender)
            for i, expected in enumerate((None, True, False, True)):
                q = list(tx.encode(bytes(864), stuffed=True))
                q[-2:] = [-3, 3]  # vendor choice; never enters CRC or scrambler
                if i == 1:
                    q[12] *= -1
                result = rx.decode(q)
                errors = [j for j, b in enumerate(hdsl.bits(int.from_bytes(result.payload[:4], 'big'), 32)) if b]
                self.assertEqual(errors, [7, 7+offset, 30] if i == 1 else [])
                self.assertIs(result.previous_ok, expected)


class Lite(unittest.TestCase):
    def test_recovery_patterns(self):
        self.assertEqual(set(glite.recovery('down')), {64, 68})
        self.assertEqual(set(glite.recovery('up')), {20})
        for d, period in [('up', 63), ('down', 511)]:
            self.assertEqual(glite.pattern(d, 0), glite.pattern(d, period))
            self.assertNotEqual(glite.pattern(d, 0), glite.pattern(d, 1))
            self.assertEqual(69 * glite.SIZE[d]*17/16 / (4312.5*glite.SIZE[d]), .017)
        self.assertEqual(glite.pattern('down', 1), glite.pattern('down', 2, stride=256))
        self.assertEqual(glite.pattern('down', 50)[64], 1+1j)

    def test_messages_and_crc(self):
        self.assertEqual([glite.politeness(x) for x in (0, 1, 1.1, 5, 6, 6.01)], [12, 12, 10, 4, 2, 0])
        self.assertEqual(glite.fr1('up', 8, 14, True), 0x0724)
        self.assertEqual(glite.fr2(3, True), 0x13)
        with self.assertRaises(ValueError):
            glite.fr1('up', 7)
        with self.assertRaises(ValueError):
            glite.fr2(16)
        for d, word, crc, k in [('down', 5, 0x1d7e, 33), ('up', 0x724, 0x370c, 7)]:
            symbols = glite.message_bins(d, word)
            reference = glite.pattern(d)
            flags = [int(row[k] != reference[k]) for row in symbols]
            self.assertEqual(flags, gdmt_messages.bits_of(word, 16)+list(map(int, f'{crc:016b}')))
            if d == 'down':
                self.assertTrue(all(row[64] == 1+1j for row in symbols))
            self.assertEqual(glite.receive(d, symbols, reference), word)
            symbols[4] = {k: -z for k, z in symbols[4].items()}
            with self.assertRaises(gdmt_messages.MessageError):
                glite.receive(d, symbols, reference)

    def test_frequency_order_and_framing(self):
        p = glite.bank('down')[0]
        self.assertEqual(p.framing().bytes, 57)
        self.assertEqual(p.table[63].bits, 0)
        points = gdmt_data.map_bits(1, p.table, glite.ORDER['down'])
        self.assertEqual(points[33], gdmt_data.modulate(1, 5))
        self.assertNotEqual(points, gdmt_data.map_bits(1, p.table))
        with self.assertRaises(ValueError):
            replace(p, depth=3)
        with self.assertRaises(ValueError):
            replace(p, table=(bitloading.Entry(1, 512),)+p.table[1:])

    def test_sampled_selection(self):
        for relative, upstream, ds, us in [(0, 0, 1536, 512), (16, 0, 768, 512), (0, 32, 1536, 256)]:
            state, cuts, result = glite.trial(3000, relative=relative, upstream=upstream)
            self.assertEqual((state, cuts), ('showtime', (relative, upstream)))
            self.assertEqual(result['down'][1:3], (ds, True))
            self.assertEqual(result['up'][1:3], (us, True))

    def test_exit_points(self):
        self.assertEqual(glite.trial(500, truncate=True), ('truncate', (2, 0), {}))
        state, _, result = glite.trial(3000, relative=28)
        self.assertEqual((state, result), ('unknown', {'down': 16, 'up': 0}))


if __name__ == '__main__':
    unittest.main()
