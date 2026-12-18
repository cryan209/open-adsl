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

    def test_entry_and_command_tables(self):
        table = pack(">IB3x", 188, 0) + pack(">IB3x", 0xffff, 255) + pack(">IB3x", 0, 5)
        self.assertEqual(cap4.entries(table), [(188, "a"), (None, None), (0, "f")])
        self.assertEqual(cap4.commands(bytes((17, 0, 0, 0)) + pack(">II", 2, 0xffff)), [(17, 2, 0xffff)])
        with self.assertRaises(ValueError):
            cap4.entries(bytes(7))
        with self.assertRaises(ValueError):
            cap4.commands(bytes(11))

    def test_transfers_follow_branch_rows_and_contex(self):
        symbols = elf_symbols(synthetic())
        symbols.update({f"CmdTable_{s}": b"" for s in cap4.SETS})
        symbols["YAT_tbl"] = pack(">IB3x", 2, 0) + pack(">IB3x", 0, 1)
        symbols["CmdTable_a"] = (bytes(4) + pack(">II", 0, 0xffff)
                                 + bytes((12, 0, 0, 0)) + pack(">II", 7, 0xfff4))
        symbols["CmdTable_b"] = bytes((17, 0, 0, 0)) + pack(">II", 0, 0xffff)
        self.assertEqual(cap4.transfers(symbols), [("a", 1, "branch", 0, "a"), ("a", 1, "branch", 1, "b"),
                                                   ("b", 0, "CONTEX", 0, "a")])

    def test_record_stores_follow_the_record_pointer(self):
        code = pack(">7I",
                    0x39400001,   # li r10, 1
                    0x81230000 | 316,  # lwz r9, 316(r3)
                    0x99490000,   # stb r10, 0(r9)
                    0x390000F0,   # li r8, 240
                    0x99090005,   # stb r8, 5(r9)
                    0x81230040,   # lwz r9, 64(r3): another pointer
                    0x99490002)   # stb r10, 2(r9): not the record
        self.assertEqual(cap4.record_stores(code), {0: 1, 5: 240})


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

    def test_startup_flag_is_the_port_role(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        defaults = cap4.roles(symbols)
        self.assertEqual((defaults["CO"][0], defaults["CPE"][0]), (0, 1))
        # Default BaudRateToUse: CO 340 kbaud, CPE 952 kbaud.
        self.assertEqual((cap4.BAUD[defaults["CO"][4]], cap4.BAUD[defaults["CPE"][4]]), (340, 952))

    def test_symbol_rate_sets_and_chip_state_branches(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.tar.bz2")
        cmdpnt = cap4.entries(symbols["CmdPnt_tbl"])
        self.assertEqual({baud: cmdpnt[n][1] for baud, n in cap4.SPECTRUM_CMDPNT.items()},
                         {340: "a", 680: "b", 952: "c", 136: "f"})
        self.assertEqual([cmdpnt[n] for n in cap4.STARTUP_CMDPNT], [(188, "a"), (562, "a")])
        yat = cap4.entries(symbols["YAT_tbl"])
        moves = cap4.transfers(symbols)
        branches = sorted({(s, row) for s, row, kind, _, _ in moves if kind == "branch"})
        self.assertEqual(branches, [("a", 269), ("a", 638)])
        # YAT 0 and 1 continue on the row after each branch; 7-13 enter b, c and f.
        self.assertEqual(yat[0], (270, "a"))
        self.assertEqual(yat[1], (639, "a"))
        self.assertEqual({yat[i] for i in (7, 9, 12)}, {(0, "c"), (0, "b"), (0, "f")})
        # Every CONTEX returns to set a, after a startup entry or at row 1126.
        returns = {(s, yat[i][0]) for s, _, kind, i, target in moves if kind == "CONTEX"}
        self.assertTrue(all(target == "a" for _, _, kind, _, target in moves if kind == "CONTEX"))
        self.assertEqual(returns, {("b", 189), ("b", 564), ("b", 1126), ("c", 189), ("c", 564),
                                   ("c", 1126), ("f", 189), ("f", 564)})


if __name__ == "__main__":
    unittest.main()
