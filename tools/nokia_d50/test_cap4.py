import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from struct import pack

from tools.nokia_d50 import cap4
from tools.nokia_d50.survey import elf_symbols
from tools.nokia_d50.test_survey import elf

ARCHIVES = Path(__file__).resolve().parents[2] / "specs/pdfs/dsl-co/local/nokia-d50"


def row(chip, memory, first, last, flag=0, page=0):
    return bytes((chip, memory, flag, page)) + pack(">II", first, last)


def synthetic(meml=row(0, 6, 0, 2) + row(0, 124, 0, 6) + row(0, 31, 0, 0)):
    """Every block of every set, with a small IPU/AVM/TR load list in set a."""
    blocks = []
    for s in cap4.SETS:
        for name, _ in cap4.BLOCKS:
            size = {"IPU_code": 4, "AVM_code": 12, "TR_code": 2}.get(name, 2)
            blocks.append((f"{name}_{s}", meml if name == "MEML_tbl" else bytes(size)))
    return elf(blocks)


class Cap4Tests(unittest.TestCase):
    def test_groups_twenty_blocks_per_set(self):
        sets = cap4.download_sets(elf_symbols(synthetic()))
        self.assertEqual(list(sets), list("abcdef"))
        self.assertEqual(list(sets["a"]), [name for name, _ in cap4.BLOCKS])
        self.assertEqual([offset for _, offset in cap4.BLOCKS], list(range(48, 128, 4)))

    def test_missing_block_rejected(self):
        symbols = elf_symbols(synthetic())
        del symbols["BE_code_f"]
        with self.assertRaisesRegex(ValueError, "BE_code_f"):
            cap4.download_sets(symbols)

    def test_load_rows_and_word_sizes(self):
        rows = cap4.loads(row(5, 124, 6, 12, flag=0, page=14) + row(0, 30, 0, 3))
        self.assertEqual((rows[0].chip, rows[0].memory, rows[0].page), (5, 124, 14))
        self.assertEqual((rows[0].source, rows[0].end), ("AVM_code", 18))
        self.assertEqual((rows[1].source, rows[1].end), (None, 6))
        with self.assertRaises(ValueError):
            cap4.loads(bytes(13))

    def test_check_reports_reach_and_rejects_overrun(self):
        blocks = cap4.download_sets(elf_symbols(synthetic()))["a"]
        self.assertEqual(cap4.check(blocks), {"IPU_code": 4, "AVM_code": 12, "TR_code": 2})
        blocks = dict(blocks, MEML_tbl=row(0, 125, 0, 6))  # BE word 6 bytes past a 2-byte block
        with self.assertRaisesRegex(ValueError, "BE_code"):
            cap4.check(blocks)

    def test_placeholder_and_archive_reader(self):
        data = synthetic()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "d50-fw-test.tar.bz2"
            with tarfile.open(path, "w:bz2") as tar:
                info = tarfile.TarInfo("./Cap4.o")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            (name, sets), = cap4.from_archive(path)
        self.assertEqual(name, "./Cap4.o")
        self.assertTrue(cap4.placeholder(sets["d"]))


@unittest.skipUnless((ARCHIVES / "d50-fw-r5.1.tar.bz2").exists(),
                     "needs local specs/pdfs/dsl-co/local/nokia-d50 archives")
class Cap4ArchiveTests(unittest.TestCase):
    def test_r51_and_r512_share_every_set_and_load_each_block_to_its_end(self):
        found = {}
        for release in ("r5.1", "r5.1.2"):
            (_, sets), = cap4.from_archive(ARCHIVES / f"d50-fw-{release}.tar.bz2")
            found[release] = {s: cap4.digest(blocks) for s, blocks in sets.items()}
            for s in "abcf":
                reach = cap4.check(sets[s])
                self.assertEqual(reach, {n: len(sets[s][n]) for n in cap4.CODE}, s)
            self.assertEqual([len(cap4.loads(sets[s]["MEML_tbl"])) for s in "abcf"], [268, 85, 96, 93])
            self.assertEqual([sum(t[i] == 6 for i in range(0, len(t), 12))
                              for t in (sets[s]["CmdTable"] for s in "abcf")], [268, 85, 96, 93])
            self.assertTrue(cap4.placeholder(sets["d"]) and cap4.placeholder(sets["e"]))
        self.assertEqual(found["r5.1"], found["r5.1.2"])


if __name__ == "__main__":
    unittest.main()
