import unittest
from struct import pack

from tools.nokia_d50.ti_stm import OFFSET_BASE, TABLE, _fix_d_unit, parse

try:
    import capstone
    HAVE_C6X = hasattr(capstone, "CS_ARCH_TMS320C64X")
except ImportError:
    HAVE_C6X = False


def mvk(value, reg):            # MVK.S2 value, B<reg>
    return (reg << 23) | ((value & 0xffff) << 7) | 0x2a


def mvklh(value, reg):          # MVKLH.S2 value, B<reg>
    return (reg << 23) | ((value & 0xffff) << 7) | 0x6a


B_B0, NOP5 = 0x00000362, 0x00008000


def words(*ws):
    return b"".join(pack("<I", w) for w in ws)


def call(at, target):
    """Set B3 to the return address, then branch through B0."""
    return words(mvk(at + 24, 3), mvklh(0, 3), mvk(target, 0), mvklh(0, 0), B_B0, NOP5)


def image(records, label=b"14-POTS"):
    body = b"3 50 0\0\0Dec 26 2002 18:23:48\0\0\0\0".ljust(TABLE - 32, b"\0")
    table, data = b"", b""
    start = TABLE + 12 * len(records)
    for dest, blob in records:
        data += bytes(-len(data) % 4)
        table += pack("<III", dest, len(blob), start + len(data) - OFFSET_BASE)
        data += blob
    payload = body + table + data
    return (b"\x1f\xc0\x01\x03" + label.ljust(8, b"\0") + pack("<II", len(records), len(payload))
            + bytes(12) + payload)


def program():
    vector = words(mvk(0x100, 0), mvklh(0, 0), B_B0, NOP5).ljust(32, b"\0")
    entry = call(0x100, 0x200) + call(0x118, 0x300) + call(0x130, 0x400)
    return [(0, vector), (0x100, entry), (0x01900008, bytes(0x20)),
            (0x80000000, b"AC5 ADSLdiag Start...\0"), (0x80000040, b"odd")]


class LoadTableTests(unittest.TestCase):
    def test_records_and_spaces(self):
        ti = parse(image(program()))
        self.assertEqual([r.dest for r in ti.records], [0, 0x100, 0x01900008, 0x80000000, 0x80000040])
        self.assertEqual([r.space for r in ti.records],
                         ["program", "program", "registers (McBSP1)", "data", "data"])
        self.assertEqual(ti.read(0x80000000, 3), b"AC5")
        self.assertEqual(list(ti.strings()), [(0x80000000, "AC5 ADSLdiag Start...")])

    def test_rejects_count_that_does_not_fit_and_stray_bytes(self):
        raw = image(program())
        with self.assertRaises(ValueError):
            parse(raw[:12] + pack("<I", 0x294a4) + raw[16:])
        pad = parse(raw).records[3].file_offset + 22      # Alignment after the string.
        with self.assertRaises(ValueError):
            parse(raw[:pad] + b"\x01" + raw[pad + 1:])


class DUnitSideTests(unittest.TestCase):
    """Bit 7 (y) of a basic-format load/store selects .D2 and a B-side base."""

    def test_y_bit_moves_base_and_offset_to_b_side(self):
        self.assertEqual(_fix_d_unit(0x053c94f6, "stw.D1T2 b10, *a15--[4]"), "stw.D2T2 b10, *b15--[4]")
        self.assertEqual(_fix_d_unit(0x0529c2e5, "ldw.D1T1 *+a10[14], a10"), "ldw.D2T1 *+b10[14], a10")
        self.assertEqual(_fix_d_unit(0x2290aaf6, "ldw.D1T2 *+a4[a5], b5"), "ldw.D2T2 *+b4[b5], b5")

    def test_d1_and_other_formats_are_unchanged(self):
        self.assertEqual(_fix_d_unit(0x02140275, "stw.D1T1 a4, *+a5[0]"), "stw.D1T1 a4, *+a5[0]")
        # b14-relative 15-bit offset format (bits 3-2 = 11) already names B14.
        self.assertEqual(_fix_d_unit(0x03808a6e, "ldw.D2T2 *+b14[0x8a], b7"), "ldw.D2T2 *+b14[0x8a], b7")


@unittest.skipUnless(HAVE_C6X, "needs Capstone with the TMS320C64x decoder")
class DisassemblyTests(unittest.TestCase):
    def test_reset_vector_and_c_int00_calls(self):
        from tools.nokia_d50.ti_stm import boot
        ti = parse(image(program()))
        self.assertEqual(ti.entry(), 0x100)
        self.assertEqual(boot(ti), {"entry": 0x100, "auto_init": 0x200, "main": 0x300, "exit": 0x400})

    def test_constant_pairs_are_annotated_with_strings(self):
        from tools.nokia_d50.ti_stm import disassemble
        records = program()
        records[1] = (0x100, words(mvk(0x0000, 4), mvklh(0x8000, 4)))
        lines = disassemble(parse(image(records)), 0x100, 8)
        self.assertIn("0x80000000 'AC5 ADSLdiag Start...'", lines[1])


if __name__ == "__main__":
    unittest.main()
