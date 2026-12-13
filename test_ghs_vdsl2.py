import unittest

import ghs_vdsl2 as g
from ghs_negotiation import Message, decode_modes

# Award OT offer captured after provisioning the bench band table.
CL = bytes.fromhex(
    "0201b500000000000000c0808400000000a04017423f43"
    "001235000d26002b1e001e74000d25000021001e33001236003f3f002b5f"
    "4d01c00207b50000000000020ab500000000001413c13a")


class Vdsl2Handshake(unittest.TestCase):
    def test_offer(self):
        self.assertEqual(decode_modes(CL), (Message.CL, {}))
        offer = g.decode(CL)
        self.assertEqual(offer.profiles, g.PROFILES[:8])
        self.assertEqual(offer.idft, 8192)
        self.assertEqual(offer.upstream, ((870, 1205), (1972, 2782)))
        self.assertEqual(offer.downstream, ((33, 869), (1206, 1971), (2783, 4095)))
        p = g.agree(CL)
        self.assertEqual(p.size, 8192)
        self.assertEqual(p.prefix, 640)
        self.assertEqual(min(p.upstream), 870)

    def test_selection(self):
        self.assertEqual(g.decode(g.request()).profiles, ("17a",))
        self.assertEqual(g.decode(g.selection()).profiles, ("17a",))
        self.assertEqual(g.decode(g.selection()).us0_b, (0, 0))

    def test_incomplete_and_incompatible(self):
        for cl in (CL[:64], CL[:-1], CL + b"!", CL[:23] + CL[35:],
                   CL.replace(b"\x3f\x43", b"\x3f\x42"),
                   CL.replace(b"\x4d\x01", b"\x4c\x01"),
                   CL.replace(b"\x12\x35", b"\x12\x34")):
            with self.subTest(cl=cl.hex()), self.assertRaises(ValueError):
                g.agree(cl)
