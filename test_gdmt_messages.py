import unittest

from gdmt_messages import (C_MSG1, C_MSG2, C_MSG_RA, FAIL, NO_SELECTION, PREFIX, R_MSG1,
                           R_MSG2, R_MSG_RA, Latency, MessageError, RateOption, bits_of,
                           bits_to_bytes, bytes_to_bits, check_crc, crc16, decode_c_rates,
                           decode_r_rates1, encode_c_rates, encode_r_rates1, half_db,
                           parse_pattern, prefixed, select_pattern, value_of, with_crc)


def option(as0, ls0, rsi_down=16, depth_down=32):
    bi = [0] * 10
    bi[0], bi[7] = as0, ls0
    return RateOption(bi=tuple(bi), down=Latency(rsi=rsi_down, depth=depth_down),
                      up=Latency(rsi=8, depth=8))


class CrcTests(unittest.TestCase):
    def test_generator_matches_crc16_ccitt_with_zero_preset(self):
        # a0 is the highest-order coefficient, so bytes sent MSB first give
        # the familiar CRC-16/XMODEM check value.
        bits = [(b >> (7 - i)) & 1 for b in b"123456789" for i in range(8)]
        self.assertEqual(value_of(crc16(bits)[::-1]), 0x31C3)

    def test_crc_detects_every_single_bit_error(self):
        message = with_crc(bits_of(0x8000_1234_ABCD, 48))
        self.assertEqual(check_crc(message, "C-CRC2"), bits_of(0x8000_1234_ABCD, 48))
        for i in range(len(message)):
            damaged = list(message)
            damaged[i] ^= 1
            with self.assertRaisesRegex(MessageError, "C-CRC2"):
                check_crc(damaged, "C-CRC2")


class HalfSRatesTests(unittest.TestCase):
    def test_c_rates_ra_carries_s_half_and_bi_msb(self):
        """10.9.2.x: S field 000000 codes S = 1/2; BI(AS0) bit 8 rides in RSI bit 7."""
        bi = [0] * 10
        bi[0], bi[7] = 356, 20
        half = RateOption(bi=tuple(bi), down=Latency(rsi=16, s=0, depth=32),
                          up=Latency(rsi=8, depth=8))
        raw = encode_c_rates((half,) * 4, extended=True)
        self.assertEqual(raw[10], 356 & 0xFF)
        self.assertEqual(raw[21], 16 | 1 << 7)
        self.assertEqual(raw[22] & 63, 0)
        self.assertEqual(decode_c_rates(raw, extended=True)[0], half)
        layout = half.framing("down")
        self.assertEqual(layout.interleaved.codewords, (187, 186))
        self.assertEqual(half.bits("down"), 8 * (357 + 16))

    def test_half_s_only_for_downstream_as0(self):
        bi = [0] * 10
        bi[1], bi[7] = 100, 20
        with self.assertRaises(ValueError):
            RateOption(bi=tuple(bi), down=Latency(rsi=16, s=0)).framing("down")
        bi = [0] * 10
        bi[0], bi[7] = 100, 20
        with self.assertRaises(ValueError):
            RateOption(bi=tuple(bi), up=Latency(rsi=8, s=0)).framing("up")


class RatesTests(unittest.TestCase):
    def test_c_rates1_layout_and_bit_order(self):
        options = (option(192, 24), option(128, 16), option(64, 8), option(32, 4))
        raw = encode_c_rates(options)
        self.assertEqual(len(raw), 120)
        self.assertEqual(raw[:10], bytes(10))                 # BF of option 1.
        self.assertEqual(raw[10], 192)                        # BI(AS0).
        self.assertEqual(raw[17], 24)                         # BI(LS0 upstream).
        self.assertEqual(raw[20:30], bytes([0, 16, 1, 32, 0, 0, 8, 1, 8, 0]))
        bits = prefixed(raw)
        self.assertEqual(len(bits), 32 + 960 + 16)           # 992 symbols, then C-CRC1.
        self.assertEqual(bits[:8], [1, 0, 1, 0, 1, 0, 1, 0])  # 55h, LSB first.
        # The LSB of option 1 BI(AS0) (192 = 11000000b) is the 113th symbol.
        self.assertEqual(bits[32 + 80:32 + 88], [0, 0, 0, 0, 0, 0, 1, 1])
        self.assertEqual(decode_c_rates(raw), options)

    def test_c_rates_ra_extended_syntax(self):
        wide = option(300, 6, depth_down=512)
        raw = encode_c_rates((wide,) * 4, extended=True)
        self.assertEqual(raw[10], 300 & 0xFF)
        self.assertEqual(raw[21], 16 | 0x80)    # B8 of BI(AS0) in RSI bit 7.
        self.assertEqual(raw[22], 1 | 2 << 6)   # I9, I8 in S bits 7, 6.
        self.assertEqual(raw[23], 0)
        self.assertEqual(decode_c_rates(raw, extended=True)[0], wide)
        with self.assertRaises(ValueError):
            encode_c_rates((wide,) * 4)

    def test_r_rates1_copies_the_upstream_fields(self):
        options = (option(192, 24), option(128, 16), option(64, 8), option(32, 4))
        raw = encode_r_rates1(options)
        self.assertEqual(len(prefixed(raw)), 32 + 352 + 16)   # 384 symbols + R-CRC1.
        rows = decode_r_rates1(raw)
        self.assertEqual(rows[1], ((0, 0, 0), (16, 0, 0), Latency(rsi=8, depth=8)))

    def test_bits_per_symbol(self):
        o = option(192, 24)
        self.assertEqual(o.bits("down"), 8 * (192 + 1 + 16))
        self.assertEqual(o.bits("up"), 8 * (24 + 1 + 8))
        self.assertEqual((o.kbps("down"), o.kbps("up")), (6144, 768))

    def test_option_patterns(self):
        # Tables 10-14, 10-17 and 10-19, MSB first.
        self.assertEqual([select_pattern(n) for n in (1, 2, 3, 4)],
                         [0b00010001, 0b00100010, 0b01000100, 0b10001000])
        self.assertEqual(select_pattern(2, 3), 0b00100100)
        self.assertEqual(select_pattern(4, 1), 0b10000001)
        self.assertEqual(select_pattern(), FAIL)
        self.assertEqual(parse_pattern(0b01000010, combined=True), (3, 2))
        self.assertEqual(parse_pattern(NO_SELECTION, allow_none=True), "none")
        self.assertIsNone(parse_pattern(FAIL))
        for reserved in (0b00010010, 0b00110001, NO_SELECTION):
            with self.assertRaises(MessageError):
                parse_pattern(reserved)


class MessageFieldTests(unittest.TestCase):
    def test_spec_examples(self):
        # 10.8.9.1-3: 21.5 dB -> 101011b, 9 dB -> 01001b, 127 bits.
        m = value_of(C_MSG2.encode(attenuation=half_db(21.5, 6), margin=9, bmax=127))
        self.assertEqual((m >> 26, (m >> 16) & 31, m & 511), (0b101011, 0b01001, 127))
        # 10.9.8.1-3: 21.5 dB -> 0101011b in bits 31-25, 1724 bits.
        m = value_of(R_MSG2.encode(attenuation=half_db(21.5, 7), margin=9, bmax=1724))
        self.assertEqual((m >> 25, m & 4095), (0b0101011, 0b11010111100))
        self.assertEqual(half_db(80, 6), 63)

    def test_c_msg1_fixed_bit_and_psd(self):
        bits = C_MSG1.encode(margin=6, framing=3, psd=7 - 3, max_bits=13)
        m = value_of(bits)
        self.assertEqual(m >> 15 & 1, 1)                      # m15 shall be 1.
        self.assertEqual((m >> 6) & 7, 0b100)                 # Table 10-7: -46 dBm/Hz.
        self.assertEqual(m & 15, 0b1101)
        self.assertEqual(m >> 44, 6)
        self.assertEqual(C_MSG1.decode(bits, "C-MSG1")["framing"], 3)
        bits[15] = 0
        with self.assertRaisesRegex(MessageError, "bit 15"):
            C_MSG1.decode(bits, "C-MSG1")

    def test_signed_margins_and_r_msg_ra(self):
        fields = C_MSG_RA.decode(C_MSG_RA.encode(margin=6, min_margin=-3, max_margin=31),
                                 "C-MSG-RA")
        self.assertEqual(fields, {"margin": 6, "min_margin": -3, "max_margin": 31})
        with self.assertRaises(ValueError):
            C_MSG_RA.encode(max_margin=32)
        ra = dict(r=16, k=233, loaded=210, attenuation=1, coding_gain=0, margin=6,
                  max_depth=0, bmax=1992)
        bits = R_MSG_RA.encode(**ra)
        self.assertEqual(len(bits), 80)
        self.assertEqual(R_MSG_RA.decode(bits, "R-MSG-RA"), ra)
        self.assertEqual(value_of(R_MSG1.encode(max_bits=15)), 1 << 15 | 15)

    def test_byte_helpers(self):
        self.assertEqual(bytes_to_bits(PREFIX[:1]), [1, 0, 1, 0, 1, 0, 1, 0])
        self.assertEqual(bits_to_bytes(bytes_to_bits(b"\x01\xfe")), b"\x01\xfe")
        with self.assertRaises(ValueError):
            bits_to_bytes([1, 0, 1])


if __name__ == "__main__":
    unittest.main()
