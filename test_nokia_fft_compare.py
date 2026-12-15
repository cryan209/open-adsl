from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack
import unittest

from tools.nokia.fft_compare import match_tables, replay_kqd6
from tools.nokia.fft_words import profile_for, program_table, rows
from tools.nokia.sachem import modem_images
from tools.nokia.zimg import unpack_zimg

LOCAL = os.environ.get("DSL_CPE_FIXTURES")


def reference():
    path = Path(LOCAL) / "legacy/nokia/mrouter/Gx1x2230.R04"
    image = modem_images(unpack_zimg(path.read_bytes()).payload)[0].data
    return tuple(program_table(image, off) for off in profile_for(image).tables)


class FftCompareTests(unittest.TestCase):
    def test_exact_table_match_rejects_single_byte_change(self):
        fft = pack("<II", 26, 0) + b"\x01\0\0\0" * 26
        ifft = pack("<II", 10, 0) + b"\x02\0\0\0" * 10
        self.assertEqual(match_tables((fft, ifft), b"A" + fft + ifft), ((1,), (113,)))
        self.assertEqual(match_tables((fft, ifft), fft[:-1] + b"\x01" + ifft), ((), (112,)))

    @unittest.skipUnless(LOCAL, "legacy firmware fixtures not supplied")
    def test_cross_family_tables(self):
        inputs = {
            "speedtouch/KQD6P2.eni": (0xa475d, 0xa47cd),
            "speedtouch/ZZZLP2.eni": (0xb63d6, 0xb6446),
            "legacy/nokia/ni200/ITeXWANA.sys": (0x5ea70, 0x5eae0),
            "legacy/nokia/itex/itex1483-2.4.16.o": (0xaac40, 0xaacc0),
            "legacy/nokia/itex/itex1577-2.4.16.o": (0xaaec0, 0xaaf40),
        }
        ref = reference()
        for path, (fft, ifft) in inputs.items():
            with self.subTest(path=path):
                self.assertEqual(match_tables(ref, (Path(LOCAL) / path).read_bytes()), ((fft,), (ifft,)))

    @unittest.skipUnless(LOCAL and find_spec("unicorn"), "requires KQD6 firmware and Unicorn")
    def test_native_speedtouch_upload_and_readback(self):
        blob = (Path(LOCAL) / "speedtouch/KQD6P2.eni").read_bytes()
        for bank, table in enumerate(reference()):
            target = rows(table)
            out = replay_kqd6(blob, bank)
            cmd = (0x9800, 0x9000)[bank]
            self.assertEqual(out.write_commands, tuple(cmd | i for i in range(len(target))))
            self.assertEqual(out.read_commands, tuple((cmd | i | 0x4000) for i in range(len(target))))
            self.assertEqual(out.values, target)
            control = replay_kqd6(blob, bank, inject_read_xor=1)
            a, b, c = target[0]
            self.assertEqual(control.values, ((a, b ^ 1, c),) + target[1:])
            self.assertEqual(control.write_commands, out.write_commands)
