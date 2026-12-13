import unittest

import bitloading
import vdsl2_messages as M
import vdsl2_pmstc as P

PATH = P.Path(b=(200, 0), r=16, m=1, t=10, g=20, f=8, l=12000, d=9)


class FieldTests(unittest.TestCase):
    def test_subcarrier_pairs(self):
        # Tables 12-22 and 12-59: field value 400200 is 200 = 512 and 400 = 1024.
        self.assertEqual(M._pairs12([512, 1024]), bytes.fromhex("400200"))
        self.assertEqual(M._pairs12([7]), bytes.fromhex("000007"))      # Odd count: last 12 bits 0.
        r = M._Reader(bytes.fromhex("01400200"), "bands")
        self.assertEqual(M._read_bands(r), ((512, 1024),))

    def test_bits_and_gains_field(self):
        # 12.3.5.2.1.4: gi = 001.010000000 is 1.25; [bbbb gggg gggg gggg].
        pmd = M.OPmd(bits_gains=((5, 0b001010000000),), order=(40,))
        data = pmd.encode()
        self.assertEqual(data[:4], bytes([M.O_PMD, 0, 0x52, 0x80]))
        self.assertEqual(0b001010000000 / bitloading.UNITY, 1.25)

    def test_variable_length_field(self):
        # Table 12-26: a single 00 when not supported.
        self.assertEqual(M.RTpsAck().encode(), bytes([0x86, 0, 0]))
        self.assertEqual(M.RTpsAck(g993_5=b"\x01\x02").encode(), bytes([0x86, 0, 2, 1, 2]))

    def test_message_codes(self):
        # Table 12-6.
        self.assertEqual([M.O_MSG1, M.O_TPS, M.O_PMS, M.O_PMD], [0x03, 0x06, 0x07, 0x08])
        self.assertEqual([M.R_MSG2, M.R_TPS_ACK, M.R_PMS, M.R_PMD], [0x83, 0x86, 0x87, 0x88])


class MessageTests(unittest.TestCase):
    def round_trip(self, message, nsc=None):
        data = message.encode()
        self.assertEqual(data[0], message.code)
        self.assertEqual(M.decode(data, nsc), message)
        self.assertEqual(M.decode(data + b"\xaa\xbb", nsc), message)   # Extra fields ignored.
        return data

    def test_o_msg1(self):
        m = M.OMsg1(tarsnrm=75, minsnrm=10, maxsnrm=200, ntr=1, g998_4=b"\x05")
        data = self.round_trip(m)
        self.assertEqual(data[1:9], bytes([0, 75, 0, 10, 0, 200, 1, 1]))
        # Table 12-50: one PTM TPS-TC each way [ssaapp00], PTM on bearer 0.
        self.assertEqual(data[9:13], bytes([0x04, 0x04, 0x20, 0x20]))
        # Table 12-51: 8 kbit/s units, reserve = minimum.
        self.assertEqual(data[13:19], bytes.fromhex("0001" "30d4" "0001"))

    def test_r_msg2(self):
        caps = M.PmsCapabilities(msg_down=32000, max_down=(80_000_000, 0), inverse_s_down=48)
        data = self.round_trip(M.RMsg2(pms=caps, tsp=20))
        pms = data[1 + 4 + 18:]
        # Table 12-62: message rate as kbit/s - 1, rates in 8 kbit/s units.
        self.assertEqual(pms[:4], bytes([0, 0, 31, 15]))
        self.assertEqual(pms[4:6], (10000).to_bytes(2, "big"))
        self.assertEqual(pms[12:14], bytes([48, 64]))

    def test_o_tps(self):
        data = self.round_trip(M.OTps(dv_max=(25,)))
        # Table 12-54: PTM (0010) on bearer 0, bearer 1 inactive.
        self.assertEqual(data[1:4], bytes([0x20, 0x20, 100]))
        with self.assertRaises(M.MessageError):
            M.OTps(dv_max=()).encode()

    def test_pms(self):
        data = self.round_trip(M.OPms(paths=(PATH, None), max_delay_down=(1000, 0)))
        self.assertEqual(data[1:5], bytes([0, 0x0F, 200, 0]))
        # Table 12-57: T, G, F, M, L (2), R, I, D (2); LP1 all zero.
        self.assertEqual(data[5:15], bytes([10, 20, 8, 1, 0x2E, 0xE0, 16, 218, 0, 9]))
        self.assertEqual(data[15:25], bytes(10))
        self.assertEqual(data[25:28], (1000).to_bytes(3, "big"))
        r = self.round_trip(M.RPms(paths=(PATH, None), erasure=0x01))
        self.assertEqual(r[25], 0x01)
        self.assertEqual(M.decode(r).paths[0].nfec, PATH.nfec)

    def test_pms_interleaver_blocks(self):
        path = P.Path(b=(200, 0), r=16, m=1, t=10, g=20, f=8, l=12000, d=11, q=2)
        self.assertEqual(M.decode(M.RPms(paths=(path, None)).encode()).paths[0], path)

    def test_pmd_sizes(self):
        nsc = 7
        bg = tuple((b, 512 if b else 0) for b in (0, 2, 4, 15, 0, 3, 8))
        order = (1, 5, 2, 6, 3, 7, 4)
        o = self.round_trip(M.OPmd(trellis=True, bits_gains=bg, order=order), nsc)
        # Table 12-59: 1 + 1 + 2 NSC + 3 ceil(NSC / 2) + status + two empty fields.
        self.assertEqual(len(o), 1 + 1 + 2 * nsc + 3 * 4 + 1 + 2)
        r = self.round_trip(M.RPmd(bits_gains=bg, order=order, pilots=(10, 20, 30)), nsc)
        self.assertEqual(len(r), len(o) + 1 + 6)
        self.assertEqual(r[-3], M.SUCCESS)
        with self.assertRaises(M.MessageError):
            M.decode(o)

    def test_bad_input(self):
        with self.assertRaises(M.MessageError):
            M.decode(b"\x42")
        with self.assertRaises(M.MessageError):
            M.decode(M.OMsg1().encode()[:20])
        with self.assertRaises(M.MessageError):
            M.OPmd(bits_gains=((16, 0),), order=(1,)).encode()


if __name__ == "__main__":
    unittest.main()
