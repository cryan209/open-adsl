"""Big-endian Xtensa decoding, checked on encodings confirmed by QEMU execution."""
import unittest

from xtensa_disasm import decode, l32r_literals, walk


def text(hexcode, pc=0x100):
    code = bytes(0x100) + bytes.fromhex(hexcode)
    return decode(code, pc)


class DecodeTests(unittest.TestCase):
    def test_fields(self):
        cases = {
            "6c1004": "entry a1, 32",
            "02f44d": "extui a4, a2, 15, 14",
            "02440c": "sub a4, a4, a2",
            "026231": "wsr a2, cacheattr",
            "02e631": "wsr a2, ps",
            "060000": "retw",
            "0b5000": "callx8 a5",
            "004300": "rfwo",
            "005300": "rfwu",
            "001d90": "l32e a0, a1, -12",
            "4970c7": "muls.aa.ll a7, a9",
            "48a087": "mula.aa.ll a10, a8",
            "6d490e": "loopnez a4, 0x112",
            "2c1910": "l16si a12, a1, 32",
            "2d2a00": "movi a13, 512",
            "00e811": "slli a8, a14, 16",
            "090913": "srai a9, a9, 16",
        }
        for code, expected in cases.items():
            self.assertEqual(text(code), (3, expected), code)

    def test_narrow(self):
        cases = {
            "d10f": "retw.n", "c081": "movi.n a8, 1", "c74f": "movi.n a4, -1",
            "cc43": "bnez.n a4, 0x107", "c192": "movi.n a9, 18",
            "c84b": "beqz.n a4, 0x10f", "b033": "addi.n a3, a3, -1",
            "df20": "mov.n a15, a2", "9821": "s32i.n a8, a2, 4",
        }
        for code, expected in cases.items():
            self.assertEqual(text(code), (2, expected), code)

    def test_relative_targets(self):
        # The pinned image's CALL8 at 0xdf241 enters 0xdf220.
        self.assertEqual(decode(bytes.fromhex("5bfff7"), 0xdf241, 0xdf241), (3, "call8 0xdf220"))
        self.assertEqual(text("600009", 0x100), (3, "j 0x10d"))
        self.assertEqual(text("75b2cb", 0x100), (3, "blt a11, a5, 0xcf"))

    def test_l32r_literal(self):
        code = bytes.fromhex("12345678") + bytes(12) + bytes.fromhex("1cfffc")
        self.assertEqual(decode(code, 16), (3, "l32r a12, 0x0 ; 0x12345678"))
        self.assertEqual(l32r_literals(code, [(16, 19)]), [0])

    def test_unknown_formats_stop_walk(self):
        self.assertEqual(text("e00000"), (0, "?"))
        self.assertEqual([t for _, _, t in walk(bytes.fromhex("d10fe000"), 0, 4)], ["retw.n", "?"])
        self.assertEqual(text("000e60")[1], "?")


if __name__ == "__main__":
    unittest.main()
