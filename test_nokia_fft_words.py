from importlib.util import find_spec
import os
from pathlib import Path
import random
from struct import pack
import unittest

from tools.nokia.fft_words import pack_pair, profile_for, program_table, replay_arm, rows, unpack_pair
from tools.nokia.sachem import modem_images
from tools.nokia.zimg import unpack_zimg

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
ITEX_DATA = os.environ.get("NOKIA_ITEX_DATA")


class FftWordsTests(unittest.TestCase):
    def test_shared_first_word(self):
        self.assertEqual(pack_pair(0x3400, 2, 0x3100, 2), (0x74, 0x27, 0x1002))

    def test_round_trip_and_redundant_fields(self):
        rng = random.Random(0x53414348)
        for _ in range(512):
            raw = (rng.randrange(16384), rng.randrange(16), rng.randrange(16384), rng.randrange(16))
            packed = pack_pair(*raw)
            self.assertEqual(unpack_pair(*packed), raw)
            for lane, mask in ((0, 0x40), (1, 4), (1, 8)):
                bad = list(packed)
                bad[lane] ^= mask
                with self.assertRaises(ValueError):
                    unpack_pair(*bad)

    def test_truncation_and_bad_padding(self):
        with self.assertRaises(ValueError):
            program_table(pack("<II", 10, 0), 0)
        with self.assertRaises(ValueError):
            rows(pack("<II", 10, 0) + pack("<HBBHBB", 0, 0, 1, 0, 0, 0) * 5)
        with self.assertRaises(ValueError):
            pack_pair(0, 16, 0, 0)

    @unittest.skipUnless(ROM_DIR and ITEX_DATA, "requires both archived firmware and ITeX .data")
    def test_nokia_matches_itex(self):
        ref = Path(ITEX_DATA).read_bytes()
        files = sorted(Path(ROM_DIR).glob("*Gx1x*"))
        self.assertEqual(len(files), 8)
        for file in files:
            for modem in modem_images(unpack_zimg(file.read_bytes()).payload):
                for bank, offset in enumerate(profile_for(modem.data).tables):
                    table = program_table(modem.data, offset)
                    origin = (0xc60, 0xce0)[bank]
                    self.assertEqual(table, ref[origin:origin + len(table)])
                    self.assertEqual(len(rows(table)), (13, 5)[bank])

    @unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived firmware and Unicorn")
    def test_all_three_native_arm_loaders(self):
        unique = {m.data for f in Path(ROM_DIR).glob("*Gx1x*")
                  for m in modem_images(unpack_zimg(f.read_bytes()).payload)}
        self.assertEqual(len(unique), 3)
        for image in unique:
            self.assertEqual(len(replay_arm(image, 0)), 13)
            self.assertEqual(len(replay_arm(image, 1)), 5)

    @unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived firmware and Unicorn")
    def test_native_bus_transactions_and_busy_gate(self):
        from tools.nokia.fft_bus import trace_init

        image = modem_images(unpack_zimg((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()).payload)[0].data
        profile = profile_for(image)
        for bank in (0, 1):
            expected = rows(program_table(image, profile.tables[bank]))
            data_offsets = (0, 2, 4) if bank == 0 else (8, 10, 12)
            ctl = (6, 14)[bank]
            stage = (0x1800, 0x1000)[bank]
            with self.subTest(bank=bank):
                pending = trace_init(image, bank)
                self.assertFalse(pending.completed)
                self.assertEqual([a.value for a in pending.accesses if a.mode == "write" and a.offset in data_offsets],
                                 list(expected[0]))
                self.assertEqual([a.value for a in pending.accesses[-4:]], [stage | 0x8000] * 4)
                for delay in (1, 3):
                    run = trace_init(image, bank, clear_after=delay)
                    self.assertTrue(run.completed)
                    self.assertEqual([(a.offset, a.value) for a in run.accesses
                                      if a.mode == "write" and a.offset in data_offsets],
                                     [(off, word) for triple in expected for off, word in zip(data_offsets, triple)])
                    self.assertEqual([a.value for a in run.accesses if a.mode == "write"
                                      and a.offset == ctl and a.value & 0x8000],
                                     [0x8000 | stage | i for i in range(len(expected))])
                    self.assertEqual(sum(a.mode == "read" and a.offset == ctl and bool(a.value & 0x8000)
                                         for a in run.accesses), (delay - 1) * len(expected))
                    high = [(a.offset, a.value) for a in run.accesses if a.mode == "write" and a.offset >= 0x700]
                    self.assertEqual(high, [(0x700, 13), (0x706, 8)] if bank == 0
                                     else [(0x806, 2), (0x800, 1), (0x800, 1)])
