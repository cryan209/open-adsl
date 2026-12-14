import random
import unittest

import adsl2_messages as msg
import bitloading
import gdmt_data
from gdmt_messages import MessageError
import pmstc
import trellis


def crc16_reference(bits):
    """c(D) = a(D) D^16 mod (D^16 + D^12 + D^5 + 1), a0 the highest degree."""
    value = 0
    for bit in bits:
        value = value << 1 | bit
    value <<= 16
    poly = (1 << 16) | (1 << 12) | (1 << 5) | 1
    for shift in range(value.bit_length() - 17, -1, -1):
        if value >> (shift + 16) & 1:
            value ^= poly << shift
    return [(value >> (15 - i)) & 1 for i in range(16)]


def prbs(seed_bits, a, b, length):
    d = [None] + [1] * seed_bits
    while len(d) <= length:
        n = len(d)
        d.append(d[n - a] ^ d[n - b])
    return d


class PatternTests(unittest.TestCase):
    def test_c_medley_takes_2_nsc_bits_per_symbol(self):
        # G.992.5 8.13.5.1.4: symbol i modulates d(1024i+1)..d(1024(i+1)), pair 0 on DC.
        d = prbs(9, 4, 9, 1024 * 8)
        sym = msg.medley("down", 7, range(1, 512))
        for k in (1, 33, 300, 511):
            n = 1024 * 7 + 2 * k + 1
            self.assertEqual(sym[k], complex(1 - 2 * d[n], 1 - 2 * d[n + 1]))

    def test_r_medley_uses_the_23_bit_prbs(self):
        # 8.13.5.2.4: dn = dn-18 xor dn-23, 2 x NSCus = 64 bits per symbol.
        d = prbs(23, 18, 23, 64 * 600)
        sym = msg.medley("up", 555, range(1, 32))
        for k in (1, 7, 31):
            n = 64 * 555 + 2 * k + 1
            self.assertEqual(sym[k], complex(1 - 2 * d[n], 1 - 2 * d[n + 1]))

    def test_reverb_patterns(self):
        up = prbs(6, 5, 6, 64)                          # 8.13.4.2.1
        self.assertEqual(msg.reverb("up", [9])[9], complex(1 - 2 * up[19], 1 - 2 * up[20]))


class DiscoveryTests(unittest.TestCase):
    def test_comb_tones(self):
        # G.992.5 8.13.3.1.2: sixteen base tones plus ten extensions.
        # The next extension (515) is outside the 512-tone profile.
        self.assertEqual(msg.C_COMB_TONES,
                         (11, 23, 35, 47, 59, 64, 71, 83, 95, 107, 119, 143, 179, 203, 227, 251,
                          275, 299, 323, 347, 371, 395, 419, 443, 467, 491))
        self.assertEqual(msg.R_COMB_TONES, (6, 12, 18, 24, 30))
        comb = msg.comb("down", range(33, 512))
        self.assertEqual(set(comb), set(msg.C_COMB_TONES) - {11, 23})
        reverb = msg.reverb("down", range(33, 512))
        self.assertTrue(all(comb[k] == reverb[k] for k in comb))     # Same bits as C-REVERB.

    def test_field_layouts(self):
        # Table 8-26 (G.992.5): FMT_R-QUIET4 = 0b10110 in bits 7..3, MSB high.
        self.assertEqual(msg.CMsgFmt(r_reverb1=True, r_quiet4=22, blackout=True).bits(),
                         [1, 0, 0, 0, 1, 1, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0])
        # Table 8-31: FMT-C-TREF1 = 5 in bits 6..3; C-TREF2 bit 8, C-PILOT bit 9.
        self.assertEqual(msg.RMsgFmt(c_tref1=5, c_tref2=True, c_pilot=False).bits(),
                         [0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0])
        # Table 8-32: C-PILOT 0x4c3 in bits 26..16, hook 2 in bits 13..12, PCBds 5 in 5..0.
        m = msg.RMsgPcb(c_pilot=0x4C3, min_pcb_ds=5, hook=msg.HOOK_OFF).bits(False)
        self.assertEqual(len(m), 32)
        self.assertEqual(m[0:6], [1, 0, 1, 0, 0, 0])
        self.assertEqual(m[12:14], [0, 1])
        self.assertEqual(m[16:27], [1, 1, 0, 0, 0, 0, 1, 1, 0, 0, 1])
        self.assertEqual(m[27:], [0] * 5)
        # Table 8-27b: C-BLACKOUT bit 16 + k for subcarrier k.
        m = msg.CMsgPcb(min_pcb_us=40, blackout=frozenset({1, 31})).bits(True)
        self.assertEqual(len(m), 16 + 32)
        self.assertEqual(m[6:12], [0, 0, 0, 1, 0, 1])
        self.assertEqual([i - 16 for i, b in enumerate(m) if b and i >= 16], [1, 31])

    def test_lengths(self):
        self.assertEqual(msg.fmt_length(), 96)
        self.assertEqual((msg.c_pcb_length(False), msg.c_pcb_length(True)), (96, 96 + 3 * 32))
        self.assertEqual((msg.r_pcb_length(False), msg.r_pcb_length(True)), (144, 144 + 3 * 512))

    def test_three_symbols_a_bit_with_crc(self):
        body = msg.RMsgPcb(c_pilot=64, blackout=frozenset({100})).bits(True)
        symbols = msg.discovery_bits(body)
        self.assertEqual(len(symbols), msg.r_pcb_length(True))
        self.assertEqual(symbols[0::3], body + crc16_reference(body))
        self.assertEqual(symbols[0::3], symbols[2::3])
        scores = [-1.0 if b else 1.0 for b in symbols]
        # One weak symbol of three does not flip its bit.
        scores[3 * 16] = -scores[3 * 16] * 0.4
        parsed = msg.parse_discovery(msg.RMsgPcb, scores, "R-MSG-PCB", True)
        self.assertEqual(parsed, msg.RMsgPcb(c_pilot=64, blackout=frozenset({100})))
        scores[3 * 20:3 * 21] = [-x for x in scores[3 * 20:3 * 21]]
        with self.assertRaises(MessageError):
            msg.parse_discovery(msg.RMsgPcb, scores, "R-MSG-PCB", True)

    def test_round_trips_and_ranges(self):
        for m in (msg.CMsgFmt(), msg.CMsgFmt(True, True, 31, True, True, True)):
            self.assertEqual(msg.CMsgFmt.parse(m.bits()), m)
        for m in (msg.RMsgFmt(), msg.RMsgFmt(True, True, 15, True, False, False, True)):
            self.assertEqual(msg.RMsgFmt.parse(m.bits()), m)
        with self.assertRaises(ValueError):
            msg.RMsgFmt(c_tref1=0).bits()
        with self.assertRaises(ValueError):
            msg.RMsgPcb(c_pilot=2048).bits(False)
        with self.assertRaises(ValueError):
            msg.CMsgPcb(blackout=frozenset({3})).bits(False)


class MessageTests(unittest.TestCase):
    def test_msg1_lengths_prefix_and_crc(self):
        self.assertEqual(msg.msg1_length(msg.CMsg1), 240)          # Table 8-37.
        self.assertEqual(msg.msg1_length(msg.RMsg1), 80)           # Table 8-38.
        bits = msg.msg1_bits(msg.CMsg1())
        self.assertEqual(bits[:4], [1, 0, 1, 0])                    # p0 = 1 first.
        self.assertEqual(bits[-16:], crc16_reference(bits[32:-16]))
        damaged = list(bits)
        damaged[100] ^= 1
        with self.assertRaises(MessageError):
            msg.parse_msg1(msg.CMsg1, damaged, "C-MSG1")

    def test_c_msg1_octets(self):
        m = msg.CMsg1(tarsnrm=300, bimax=12, ca_medley=5, ratio_bc=(60, 40, 0, 0))
        data = m.octets()
        self.assertEqual(len(data), 24)                             # Npmd 160 + Npms 32 bits.
        self.assertEqual((data[0], data[1]), (300 & 255, 1))         # TARSNRMds, Table 8-12.
        self.assertEqual((data[16], data[18]), (12, 5))              # BIMAXds, CA-MEDLEYus.
        self.assertEqual(data[20:], bytes([60, 40, 0, 0]))           # RATIO_BCds, Table 7-20.
        self.assertEqual(msg.parse_msg1(msg.CMsg1, msg.msg1_bits(m), "C-MSG1"), m)
        self.assertEqual(msg.len_medley(m, msg.RMsg1(ca_medley=2)), 5 * 512)

    def test_msg2(self):
        bits = msg.msg2_bits("down", (40, 41, 300, 511))
        self.assertEqual(len(bits), 512 + 16)                        # G.992.5 R-MSG2.
        self.assertEqual(msg.parse_msg2(bits, "R-MSG2"), (40, 41, 300, 511))
        self.assertEqual(len(msg.msg2_bits("up", (7, 8, 9, 10))), 32 + 16)
        with self.assertRaises(ValueError):
            msg.msg2_bits("up", (7, 8, 9))


class ParamsTests(unittest.TestCase):
    def setUp(self):
        rng = random.Random(5)
        self.table = tuple(bitloading.Entry(b, 512 if b else 0)
                           for b in [0] * 32 + [rng.choice((0, 2, 5, 9, 15)) for _ in range(479)])
        self.order = tuple(range(511, 0, -1))
        self.config = pmstc.Config((pmstc.Path(b=(238,), m=1, t=7, r=16, d=16, l=4049),), 0, 14)

    def test_lengths(self):
        p = msg.Params(self.table, self.order, True, self.config, snrm=-51)
        self.assertEqual(len(p.pmd(512)), 12 + 4 * 512)
        self.assertEqual(len(p.pms()), 28)                           # Npms = 224.
        self.assertEqual(len(p.bits(512)), 336 + 32 * 512)           # G.992.5 Table 8-39/8-40.
        self.assertEqual(msg.params_length(512, range(7, 32)), -(-(336 + 32 * 512) // 50))

    def test_pms_octets(self):
        data = msg.Params(self.table, self.order, False, self.config).pms()
        self.assertEqual(data[0], 0x00)                              # Success, MSGLP 0.
        self.assertEqual((data[1], data[2]), (0x0F, 0xFF))           # Bearer 0 in path 0.
        self.assertEqual((data[3], data[4]), (14, 238))              # MSGC, B00.
        self.assertEqual((data[8], data[9], data[10]), (1, 7, 0x84))  # M, T, R/2 and log2 D.
        self.assertEqual(data[11] | data[12] << 8, 4049)
        odd = pmstc.Config((pmstc.Path(b=(9,), m=1, t=1, r=4, d=511, l=200),), 0, 3)
        self.assertEqual(msg.Params(self.table, self.order, False, odd).pms()[10], 13 << 4 | 8 | 1)
        failed = msg.Params(self.table, self.order, False, None, success=msg.NOT_FEASIBLE).pms()
        self.assertEqual(failed, bytes([2 << 4]) + bytes(27))

    def test_round_trip_through_modulation(self):
        for config in (self.config, pmstc.Config((pmstc.Path(b=(9,), m=1, t=1, r=4, d=511, l=200),), 0, 3)):
            p = msg.Params(self.table, self.order, True, config, snrm=-51)
            tones = tuple(range(40, 300, 3))
            q = msg.parse_params(msg.params_symbols(p.bits(512), tones), tones, 512, "R-PARAMS")
            self.assertEqual(q, p)

    def test_scrambler_passes_the_first_18_bits(self):
        rng = random.Random(2)
        bits = [rng.getrandbits(1) for _ in range(100)]
        out = msg.scramble_params(bits)
        self.assertEqual(out[:18], bits[:18])                        # 8.13.6.1.4.
        self.assertNotEqual(out, bits)
        self.assertEqual(msg.descramble_params(out), bits)


class ToneOrderingTests(unittest.TestCase):
    def test_zero_tones_first_matches_g9921_pairing(self):
        rng = random.Random(8)
        table = tuple(bitloading.Entry(b, 512 if b else 0) for b in [rng.choice((0, 2, 4, 7)) for _ in range(63)])
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        zeros = [k for k in bits if not bits[k]]
        order = zeros + gdmt_data.tone_order(bits)
        self.assertEqual(trellis.pairs(bits, order), trellis.pairs(bits))
        self.assertEqual(trellis.data_bits(bits, order), trellis.data_bits(bits))

    def test_any_ordering_maps_and_decodes(self):
        rng = random.Random(9)
        table = tuple(bitloading.Entry(b, 512 if b else 0) for b in [0] * 5 + [rng.choice((2, 3, 6, 11)) for _ in range(58)])
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        order = [k for k in bits if not bits[k]] + sorted((k for k in bits if bits[k]), reverse=True)
        value = rng.getrandbits(trellis.data_bits(bits, order))
        self.assertEqual(trellis.decode_bits(trellis.encode_bits(value, table, order), table, order), value)
        plain = rng.getrandbits(sum(bits.values()))
        points = gdmt_data.map_bits(plain, table, order)
        self.assertEqual(gdmt_data.unmap_bits(points, table, order), plain)

    def test_disallowed_pairs(self):
        table = tuple(bitloading.Entry(b, 512) for b in (4, 0, 4, 4, 4, 4))
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        with self.assertRaises(ValueError):                         # (x > 1, y = 0): Table 8-17.
            trellis.pairs(bits, [3, 1, 2, 4, 5, 6])


if __name__ == "__main__":
    unittest.main()
