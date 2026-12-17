import io
import tarfile
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from struct import pack

from tools.nokia_d50.survey import elf_symbols, stm_header, survey


def elf(symbols):
    """Build a minimal big-endian ELF32 object: null, .data, .symtab, .strtab."""
    data = b"".join(blob for _, blob in symbols)
    strtab, syms, offset = b"\0", [bytes(16)], 0
    for name, blob in symbols:
        syms.append(pack(">IIIBBH", len(strtab), offset, len(blob), 0x11, 0, 1))
        strtab += name.encode() + b"\0"
        offset += len(blob)
    symtab = b"".join(syms)
    data_off = 52
    sym_off = data_off + len(data)
    str_off = sym_off + len(symtab)
    sh_off = str_off + len(strtab)
    sections = [bytes(40),
                pack(">10I", 0, 1, 3, 0, data_off, len(data), 0, 0, 4, 0),
                pack(">10I", 0, 2, 0, 0, sym_off, len(symtab), 3, 1, 4, 16),
                pack(">10I", 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)]
    header = (b"\x7fELF\x01\x02\x01" + bytes(9)
              + pack(">HHIIIIIHHHHHH", 1, 20, 1, 0, 0, sh_off, 0, 52, 0, 0, 40, 4, 0))
    return header + data + symtab + strtab + b"".join(sections)


def stm(label=b"14-POTS", payload=b"3 50 0\0\0Dec 26 2002 18:23:48\0" + bytes(64)):
    return (b"\x1f\xc0\x01\x03" + label.ljust(8, b"\0") + pack("<II", 0x59, len(payload))
            + bytes(8) + b"\x63\x77\x1c\xfb" + payload)


class SurveyTests(unittest.TestCase):
    def test_elf_symbols_returns_each_sized_symbol(self):
        symbols = elf_symbols(elf([("co_flash_data", b"\x02\xc7" + bytes(6)),
                                   ("other", b"xyz")]))
        self.assertEqual(symbols, {"co_flash_data": b"\x02\xc7" + bytes(6), "other": b"xyz"})

    def test_elf_symbols_rejects_little_endian(self):
        with self.assertRaises(ValueError):
            elf_symbols(b"\x7fELF\x01\x01" + bytes(60))

    def test_stm_header_fields_and_length_check(self):
        image = stm_header(stm())
        self.assertEqual((image.kind, image.label, image.version, image.built),
                         (0x0103, "14-POTS", "3 50 0", "Dec 26 2002 18:23:48"))
        with self.assertRaises(ValueError):
            stm_header(stm()[:-1])
        with self.assertRaises(ValueError):
            stm_header(b"\x00" + stm()[1:])

    def test_survey_reads_archive_in_memory(self):
        blob = b"\x02\xc7" + bytes(30)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "d50-fw-test.tar.bz2"
            with tarfile.open(path, "w:bz2") as tar:
                for name, data in (("./bin/Dmt4.o", elf([("co_flash_data", blob)])),
                                   ("./bin/dmt8a4co.stm", stm()),
                                   ("./bin/notes.txt", b"ignored")):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            rows = dict(survey(path))
        self.assertEqual(set(rows), {"Dmt4.o", "dmt8a4co.stm"})
        self.assertIn(sha256(blob).hexdigest(), rows["Dmt4.o"])
        self.assertIn("14-POTS", rows["dmt8a4co.stm"])


if __name__ == "__main__":
    unittest.main()
