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

    def test_assignments_and_conditions(self):
        self.assertEqual(cap4.assignments(pack(">II", 6, 251) + pack(">II", 128, 0x10081)),
                         [(6, 251), (128, 0x81)])
        table = pack(">II4B", 22, 1, 0, 0, 0, 0) + pack(">II4B", 130, 32, 0x82, 0, 0, 0)
        self.assertEqual(cap4.conditions(table), [(22, "==", 1, False), (130, "<", 32, True)])
        self.assertEqual(cap4.test_text((22, "==", 1, False)), "Starlet interrupt enabled == 1")
        with self.assertRaises(ValueError):
            cap4.assignments(bytes(9))
        with self.assertRaises(ValueError):
            cap4.conditions(bytes(13))

    def test_follow_stops_at_waits_exits_backward_jumps_and_contex(self):
        nxt = cap4.NEXT
        cmds = [(13, 0, nxt),       # 0: last failure 252
                (16, 0, 4),         # 1: IF, both ways
                (6, 0, nxt),        # 2: load
                (12, 0, 0xfff4),    # 3: wait for the chip
                (6, 0, nxt),        # 4: load
                (0, 0, 1),          # 5: backward jump
                (18, 0, nxt),       # 6: never reached
                (17, 11, nxt)]      # 7: CONTEX
        imm = [(6, 252)]
        path = cap4.follow(cmds, imm, 0)
        self.assertEqual(path, cap4.Path(rows=6, loads=2, failures=(252,), exits=(), waits=(3,),
                                         rejoins=(1,), contex=(), tests=(0,)))
        self.assertEqual(cap4.follow(cmds, imm, 6).exits, (8,))
        self.assertEqual(cap4.follow(cmds, imm, 7).contex, (11,))
        self.assertEqual(cap4.describe("a", path),
                         "6 rows, 2 loads; last failure 252 (ATT_CP_CONST_ILLEGAL); waits at a:3; rejoins a:1")

    def test_immediates_state_names_and_request_entries(self):
        self.assertEqual(cap4.immediates(bytes((0, 5, 0x6a, 0x80, 0x01, 0, 0, 0, 0))), [(0, 5, 0x6a, 0x180)])
        self.assertEqual(cap4.state_text(0x180), "ATT_LL_TEST_OP + BERT")
        self.assertEqual(cap4.state_text(0x23), "ATT_PRE_STBY_OP")
        self.assertEqual(cap4.request_entries(14), [("", 42, 43)])
        self.assertEqual(cap4.request_entries(18), [("", None, None)])
        self.assertEqual(cap4.request_entries(16)[1], ("680 kbaud", 36, 37))
        with self.assertRaises(ValueError):
            cap4.immediates(bytes(10))

    def test_word_moves_decode_imml_indl_and_memr(self):
        symbols = {"CmdTable_a": (bytes((12, 0, 0, 0)) + pack(">II", 0, cap4.NEXT)
                                  + bytes((15, 0, 0, 0)) + pack(">II", 0, cap4.NEXT)
                                  + bytes((5, 0, 0, 0)) + pack(">II", 0, cap4.NEXT)),
                   "IMML_tbl_a": bytes((0, 5, 0x27, 0, 0x80, 0, 0, 0, 0)),
                   "INDL_tbl_a": bytes((0, 5, 0x27, 0)) + pack(">I", 124),
                   "MEMR_tbl_a": bytes((0, 5, 0, 0)) + pack(">III", 0x2c, 0x2d, 94)}
        self.assertEqual(cap4.word_moves(symbols, "a"),
                         [(0, "write", 5, 0x27, "0x8000"), (1, "write", 5, 0x27, "var 124"),
                          (2, "read", 5, 0x2c, "var 94"), (2, "read", 5, 0x2d, "var 96")])
        self.assertEqual(cap4.variable_name(96), "ATT_ACTUAL_BAUD_STATUS")
        self.assertEqual(cap4.variable_name(30), "BaudRateToUse")
        self.assertEqual(cap4.reached([(0, 0, cap4.NEXT), (16, 0, 3), (0, 0, 0xfff4), (1, 0, cap4.NEXT)], 0),
                         [0, 1, 2, 3])
        with self.assertRaises(ValueError):
            cap4.indirects(bytes(9))
        with self.assertRaises(ValueError):
            cap4.readbacks(bytes(17))

    def test_status_cases_follow_the_jump_table(self):
        # Two instructions, bctr, then a 29-entry table, then the two cases.
        table_start = 12
        exit_at = table_start + 4 * cap4.STATUS_CODES
        cases = [exit_at + 4 if n != 2 else exit_at for n in range(cap4.STATUS_CODES)]
        code = (pack(">III", 0x60000000, 0x60000000, cap4.BCTR)
                + b"".join(pack(">i", c - table_start) for c in cases)
                + pack(">II", cap4.LI_R3 | cap4.ATT_OK, 0x981c0000))
        self.assertEqual(cap4.status_cases(code), cases)
        self.assertEqual(cap4.empty_statuses({"StatusXCVR": code}), [2])

    def test_register_loads_run_to_the_end_row(self):
        table = (bytes((0, 0x40, 0, 0)) + pack(">I", 0x800a) + bytes((0, 0x1a, 0, 0)) + pack(">I", 0x8000)
                 + bytes((255, 0, 0, 0, 0, 0, 0, 0)))
        self.assertEqual(cap4.register_loads(table, 0), [(0, 0x40, 0x800a), (0, 0x1a, 0x8000)])
        self.assertEqual(cap4.register_loads(table, 1), [(0, 0x1a, 0x8000)])
        with self.assertRaises(ValueError):
            cap4.register_loads(table[:16], 0)
        with self.assertRaises(ValueError):
            cap4.register_loads(table[:7], 0)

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

    def test_yat_entries_lead_to_waits_retrains_a_failure_and_a_pass(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        paths = {i: (f"{s}:{row}", path) for i, row, s, path in cap4.states(symbols)}
        # Every rate entry, the two carry-ons and the two restarts load code, then wait.
        for i in (0, 1, 2, 3, 7, 8, 9, 10, 12, 13):
            self.assertEqual(len(paths[i][1].waits), 1, i)
            self.assertFalse(paths[i][1].exits or paths[i][1].rejoins, i)
        # 4 and 5 go back into each role's startup without reloading anything.
        self.assertEqual((paths[4][1].rejoins, paths[4][1].loads), ((196,), 0))
        self.assertEqual((paths[5][1].rejoins, paths[5][1].loads), ((569,), 0))
        # 6 records the remote baud rate as illegal and ends the startup as failed.
        self.assertEqual((paths[6][1].failures, paths[6][1].exits), ((251,), (8,)))
        # 11 reloads the 340 kbaud code and coefficients, then passes.
        self.assertEqual((paths[11][1].exits, paths[11][1].loads, paths[11][1].waits), ((0,), 25, ()))
        # The rows skipped by the restarts are the ones that clear the last failure.
        imm = cap4.assignments(symbols["IMMR_tbl_a"])
        cmds = cap4.commands(symbols["CmdTable_a"])
        self.assertEqual([imm[cmds[r][1]] for r in (188, 562)], [(6, 0), (6, 0)])
        conds = cap4.conditions(symbols["IF_tbl_a"])
        # Entries 4 and 5 start by setting the chip's state word to idle.
        writes = dict(cap4.state_writes(symbols, "a"))
        self.assertEqual((writes[493], writes[894]), (0, 0))
        self.assertEqual([cap4.test_text(conds[t]) for t in (0, 7, 20, 21, 41)],
                         ["PWR_DN (0x02, CO only) == 0", "Starlet interrupt enabled == 1",
                          "crystal clock (0x04) != 0", "FIX_BIT (0x80) == 0", "line driver (0x01) == 0"])

    def test_unnamed_requests(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        cmdpnt = cap4.entries(symbols["CmdPnt_tbl"])
        a = cap4.commands(symbols["CmdTable_a"])
        imm = cap4.assignments(symbols["IMMR_tbl_a"])
        imml = cap4.immediates(symbols["IMML_tbl_a"])
        writes = dict(cap4.state_writes(symbols, "a"))

        def path(n):
            return cap4.follow(a, imm, cmdpnt[n][0], writes=writes)

        # Only `sec` reaches 13-22; nothing issues 23 or 24.
        self.assertEqual([r for r in range(13, 25) if r in cap4.SEC_REQUESTS], list(range(13, 23)))
        self.assertFalse({13, 14, 15, 16, 17, 18, 21, 22, 23, 24} & set(cap4.MESSAGE_REQUESTS.values()))
        # 14 and 17 (and 13/16 at 680 kbaud) write word 0x27 and hand over at once.
        for n, value in ((42, 0), (43, 0), (36, 0x8000), (37, 0x8000)):
            op, i, arg = a[cmdpnt[n][0]]
            self.assertEqual((op, imml[i][1:], arg in cap4.WAITS), (12, (5, 0x27, value), True), n)
        # No 952 kbaud scripts for 13 and 16.
        self.assertEqual([cmdpnt[n] for n in (38, 39, 44, 45)], [(None, None)] * 4)
        # 15: the CO reads chip memory 15 into variables and restarts; the CPE starts up.
        self.assertEqual(path(21).rejoins, (189,))
        self.assertEqual(cmdpnt[22], (562, "a"))
        # 23 is a host-interface pattern test that passes or fails without waiting.
        self.assertEqual((path(10).exits, path(10).waits), ((0, 1), ()))
        # BERT start marks the state word, stop clears the mark.
        self.assertEqual(path(5).states, (0x101, 0x180, 0x183))
        self.assertEqual(path(6).states, (0x1, 0x80, 0x83))
        # The pre-standby scripts exist but no request selects them.
        self.assertEqual(cap4.unreached(symbols), [14, 15, 18, 19, 20, 32, 33])
        self.assertEqual((path(32).states, path(33).states), ((0x23,), (0x23,)))
        # Every spectrum script sets the transmit-test state.
        for s, row in (("a", 0), ("b", 144), ("c", 158), ("f", 271)):
            setw = dict(cap4.state_writes(symbols, s))
            p = cap4.follow(cap4.commands(symbols[f"CmdTable_{s}"]), cap4.assignments(symbols[f"IMMR_tbl_{s}"]),
                            row, writes=setw)
            self.assertIn(0x84, p.states, s)

    def test_words_0x27_and_0x2d(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        w27 = cap4.accesses(symbols, 5, 0x27)
        # Only writes: the CO startup's CP-filter variable, then 0 or 0x8000 from requests.
        self.assertEqual({kind for _, _, kind, _ in w27}, {"write"})
        self.assertEqual([(s, r, what) for s, r, _, what in w27 if what.startswith("var")], [("a", 219, "var 124")])
        cpe_startup = set(cap4.reached(cap4.commands(symbols["CmdTable_a"]), 562))
        self.assertFalse(cpe_startup & {r for _, r, _, _ in w27})
        # 0x2d: copied to the actual-baud variable on the first row after every startup branch.
        reads = {(s, r) for s, r, kind, what in cap4.accesses(symbols, 5, 0x2d) if what == "var 96"}
        yat = cap4.entries(symbols["YAT_tbl"])
        firsts = set()
        for i in (0, 1, 7, 8, 9, 10, 12, 13):
            row, s = yat[i]
            cmds = cap4.commands(symbols[f"CmdTable_{s}"])
            firsts |= {(s, r) for r in cap4.reached(cmds, row)}
        self.assertEqual(len(reads), 8)
        self.assertTrue(reads <= firsts)
        self.assertEqual(cap4.STATUS_VARIABLES[17], ("ATT_ACTUAL_BAUD_STATUS", (96,)))
        # Request 13 saves the variables to memory 15; request 15 reads them back one word out from 0x52.
        saved, restored = cap4.save_and_restore(symbols)
        self.assertEqual([a for a in saved if restored.get(a) == saved[a]], list(range(0x36, 0x52)))
        self.assertEqual([(saved[a], restored[a]) for a in (0x52, 0x53, 0x54)], [(114, 112), (116, 114), (118, 116)])
        self.assertEqual(sorted(set(saved) - set(restored)), list(range(0x55, 0x5a)))

    def test_bit_15_of_0x27_is_a_chip_command(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        waited = cap4.waited_writes(symbols)
        # Besides the two doorbells, always rung with 0x8000, 0x27 is the only word
        # written before handing over to the chip.
        self.assertEqual({(m, a) for _, _, m, a, _ in waited}, {(5, 0x27), (5, 0x7f), (4, 0x1a)})
        self.assertEqual({w for _, _, m, a, w in waited if a != 0x27}, {"0x8000"})
        self.assertEqual([(s, r, w) for s, r, m, a, w in waited if a == 0x27],
                         [("a", 1168, "0x0000"), ("a", 1169, "0x8000"),
                          ("a", 1261, "0x0000"), ("a", 1262, "0x8000")])
        cmdpnt = cap4.entries(symbols["CmdPnt_tbl"])
        self.assertEqual([cmdpnt[n][0] for n in (42, 36, 43, 37)], [1168, 1169, 1261, 1262])
        # No script row leads past the toggles: only the chip's next-state answer can.
        cmds = cap4.commands(symbols["CmdTable_a"])
        self.assertFalse({arg for _, _, arg in cmds} & {1169, 1170, 1262, 1263})
        row, back = cap4.resume_restore(symbols)
        self.assertEqual(row, 1170)
        self.assertIn(cmds[cap4.reached(cmds, row)[-1]][2], cap4.WAITS)   # the a:1181 doorbell
        # After that, the rows rejoin each startup after training.
        self.assertEqual((cmds[1192][2], cmds[1281][2]), (292, 686))
        saved, _ = cap4.save_and_restore(symbols)
        self.assertEqual(sorted(back), list(range(0x36, 0x5a)))
        self.assertEqual([a for a in saved if back[a] != saved[a]], list(range(0x52, 0x59)))

    def test_words_0x1f_0x20_are_read_with_the_handshake_results(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        self.assertEqual([(s, r, k, w) for s, r, k, w in cap4.accesses(symbols, 5, 0x1f)],
                         [("a", r, "read", "var 104") for r in (267, 634, 1170, 1263)])
        self.assertEqual([r for _, r, _, w in cap4.accesses(symbols, 5, 0x20) if w == "var 106"],
                         [267, 634, 1170, 1263])
        moves = cap4.word_moves(symbols, "a")
        cmds = cap4.commands(symbols["CmdTable_a"])
        for wait, first in ((264, 265), (631, 632)):
            # The memory 4 doorbell, then the protocol words and the remote baud words.
            self.assertIn(cmds[wait][2], cap4.WAITS)
            self.assertEqual([(m, a, w) for r, _, m, a, w in moves if r == wait], [(4, 0x1a, "0x8000")])
            reads = {(a, w) for r, k, m, a, w in moves if first <= r < first + 3 and m == 5}
            self.assertTrue({(0x4e, "var 98"), (0x4f, "var 100"), (0x21, "var 108"), (0x22, "var 110")} <= reads)
        self.assertEqual(cap4.STATUS_VARIABLES[21][1], (98, 100))
        self.assertEqual(cap4.STATUS_VARIABLES[23][1], (108, 110))
        self.assertEqual(cap4.STATUS_VARIABLES[28][1], (104,))
        # No script row tests or writes the variables those words fill.
        for s in "abcf":
            tests = cap4.conditions(symbols[f"IF_tbl_{s}"])
            self.assertFalse({v for v, _, o, isvar in tests} & {104, 106}, s)
            self.assertFalse({o for v, _, o, isvar in tests if isvar} & {104, 106}, s)
            self.assertFalse({v for v, _ in cap4.assignments(symbols[f"IMMR_tbl_{s}"])} & {104, 106}, s)

    def test_line_swap_status_is_empty(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        self.assertEqual(cap4.empty_statuses(symbols), [2])
        cases = cap4.status_cases(symbols["StatusXCVR"])
        self.assertEqual(cases.count(cases[2]), 1)

    def test_memory_4_word_0x1a_holds_and_starts_the_chip(self):
        (_, symbols), = cap4.objects(ARCHIVES / "d50-fw-r5.1.2.tar.bz2")
        writes = [(s, r, w, cap4.commands(symbols[f"CmdTable_{s}"])[r][2] in cap4.WAITS)
                  for s in "abcf" for r, k, m, a, w in cap4.word_moves(symbols, s)
                  if (m, a) == cap4.IPU_CONTROL]
        self.assertEqual({w for _, _, w, _ in writes}, {"0x2000", "0xa000", "0x8000"})
        self.assertEqual({w for _, _, w, waits in writes if waits}, {"0x8000"})
        self.assertEqual(sorted((s, r) for s, r, w, waits in writes if w == "0x8000" and not waits),
                         [("a", 560), ("a", 985)])
        self.assertEqual(sorted((s, r) for s, r, w, _ in writes if w == "0x2000"),
                         [("a", 10), ("a", 55), ("b", 1), ("b", 155), ("c", 1), ("c", 169), ("f", 0), ("f", 282)])
        paths = cap4.doorbell_paths(symbols)
        # Starting the chip follows a hold, except where a CPE rate set takes over from the chip's answer.
        self.assertEqual(sorted((s, start) for s, start, _, bell, held in paths
                                if bell == cap4.IPU_CONTROL and not held),
                         [("b", 192), ("c", 206), ("f", 319)])
        # The command doorbell is only rung on a running chip.
        self.assertFalse([p for p in paths if p[3] == cap4.COMMAND_BELL and p[4]])
        # The host's power-up holds every Starlet: memory 4 word 0x1a <- 0xa000.
        init = symbols["InitSTARLETs"]
        for word in (0x38c0001a, 0x38c00004, 0x38c000a0):   # li r6, 26 / 4 / 160
            self.assertIn(pack(">I", word), init)


if __name__ == "__main__":
    unittest.main()
