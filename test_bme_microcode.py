import os
import unittest

import bme_microcode as mc

PINNED = os.environ.get("OPEN_ADSL_XTENSA_TEST") == "1"


class DecodeTests(unittest.TestCase):
    def test_established_forms(self):
        cases = {0x0000: "nop", 0x237c: "ldl a3, 0x7c", 0x2b1f: "ldh a3, 0x1f",
                 0x17f9: "ldl d1, 0xff", 0x1ff9: "ldh d1, 0xff",
                 0x3448: "mov a1, d1", 0x3238: "mov d0, lr", 0x3588: "mov lr, d1",
                 0x4ec2: "sub a3, 2", 0x4cc2: "add a3, 2", 0x84c0: "st d0, [a3]",
                 0x8008: "st.x d1, [a0]", 0x9400: "ld d0, [a0]",
                 0x9459: "ld.m1 d1, [a3]", 0xa332: "call 0x332", 0xce00: "ret",
                 0x0e0f: "ret.s", 0x4408: ".word 0x4408"}
        for word, text in cases.items():
            self.assertEqual(mc.decode(word), text, hex(word))

    def test_branches_are_relative_to_their_own_word(self):
        self.assertEqual(mc.decode(0xc3fe, 0x1a), "b1 0x018")
        self.assertEqual(mc.decode(0xc007, 0x1c), "b0 0x023")
        self.assertEqual(mc.branch_target(0xa0c8, 5), 0xc8)
        self.assertIsNone(mc.branch_target(0xce00, 5))


@unittest.skipUnless(PINNED, "requires AVM image")
class ImageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.secs = mc.sections()

    def test_section_tables(self):
        self.assertEqual(len(self.secs), 16)
        self.assertEqual(self.secs["fmc_init"][2:], (0, self.secs["fmc_init"][3]))
        self.assertEqual(len(self.secs["fmc_init"][3]), 0xdda)
        self.assertEqual(self.secs["fmc_main"][:3], ("fmc", "data", 0))
        self.assertEqual(len(self.secs["fmc_main"][3]), 0x2000)
        self.assertEqual(self.secs["rmc_main"][2], 0x200)
        # Every code length is a whole number of 16-bit words.
        for name, (_, kind, offset, body) in self.secs.items():
            if kind == "code":
                self.assertEqual((offset % 2, len(body) % 2), (0, 0), name)

    def test_main_loop_counts_syncs(self):
        # fmc_init sets the stack below the 96-byte parameter block the
        # loader writes at data 0x1f80, then each pass of its main loop
        # increments the word at 0x154 (0xe0008194 to the Xtensa).
        lines = mc.disassemble(self.secs["fmc_init"][3])
        self.assertEqual(lines[0:2], ["000: 237c  ldl a3, 0x7c", "001: 2b1f  ldh a3, 0x1f"])
        self.assertEqual([l[11:] for l in lines[0x29:0x2f]],
                         ["ldl a0, 0x54", "ldh a0, 0x01", "nop", "ld d0, [a0]",
                          ".word 0x4408", "st d0, [a0]"])
        self.assertEqual(mc.DATA["fmc"] + 0x154, 0xe0008194)

    def test_calls_land_on_function_entries(self):
        # Call targets follow a return or begin with the entry sequence far
        # more often than words in general do, so the call and return
        # decodings agree. (62% of fmc_init's targets against 2% of words.)
        w = mc.words(self.secs["fmc_init"][3])

        def entry(t):
            return w[t:t + 3] == [0x4ec2, 0x3238, 0x84c0] or w[t - 1] in (0xce00, 0x0e0f)

        targets = [t for t in mc.calls(self.secs["fmc_init"][3]) if t < len(w)]
        hit = sum(map(entry, targets)) / len(targets)
        base = sum(map(entry, range(1, len(w)))) / (len(w) - 1)
        self.assertGreater(hit, 0.6)
        self.assertGreater(hit, 8 * base)
        self.assertEqual(w.count(0xce00), 25)

    def test_engines_share_the_instruction_set(self):
        for name in ("fmc_init", "dmc_init", "rmc_init"):
            w = mc.words(self.secs[name][3])
            # Each sets its stack pointer (a3) before anything else touches it.
            first = next(i for i, x in enumerate(w) if x & 0xff00 in (0x2300, 0x2b00))
            self.assertLess(first, 16, name)


if __name__ == "__main__":
    unittest.main()
