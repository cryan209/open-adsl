"""Static i960 checkpoints in the SpeedTouch Home 2.8.1 SACHEM firmware."""
from hashlib import sha256
import os
from pathlib import Path
from struct import pack, unpack_from
import unittest
import zlib

LOCAL = os.environ.get("DSL_CPE_FIXTURES")
IMAGES = {
    "GSV7": "6ec8fb1edb58afbcd0a159b0f9808c1724df3662e0cd802b81a57acb4f0b5288",
    "GV8B": "8861a1e8392da2f9ef3488819c67787366b83a8f7be39401c2cc7578b21fb8f6",
    "KHDS": "93eb289005f210d2b2715170e97cf11993637e871d9285b6a7b4a9db13bdb47a",
}


@unittest.skipUnless(LOCAL, "requires archived SpeedTouch Home images")
class SpeedTouchHomePmTests(unittest.TestCase):
    def test_statistics_hardware_seconds(self):
        for variant, digest in IMAGES.items():
            with self.subTest(variant=variant):
                path = Path(LOCAL) / "legacy/alcatel-ethernet/unpacked" / (variant + "AA3.281")
                image = zlib.decompress(path.read_bytes()[0x12d:])
                self.assertEqual(sha256(image).hexdigest(), digest)
                self.check_irq_setup(image, variant == "GSV7")
                self.check_report(image, variant)

    def check_irq_setup(self, image, gs):
        def word(pc):
            return unpack_from(">I", image, pc)[0]

        def target(pc):
            self.assertIn(word(pc) >> 24, (8, 9), hex(pc))  # b or call
            return pc + int.from_bytes(image[pc + 1:pc + 4], "big", signed=True)

        # The older Dpll writes the final control word directly. Later
        # builds write the base word and select RX and TX separately.
        if gs:
            self.assertEqual((word(0x272fc), word(0x27304)), (0x8c80e044, 0x8c90026e))
            self.assertEqual((word(0x2741c), word(0x27420)), (0x8c80e044, 0x8c8801b4))
            self.assertEqual(target(0x27424), 0x592f0)
            self.assertEqual(word(0x5930c) >> 24, 0x8a)  # halfword store
        else:
            self.assertEqual((word(0x4e064), word(0x4e070)), (0x8ca00030, 0x8c90026e))
            self.assertEqual((word(0x4e1e8), word(0x4e1f0)), (0x8c400030, 0x8c880184))
            self.assertEqual(word(target(0x4e1f4) + 16) >> 24, 0x8a)
            self.assertIn(b"(src == REGISTER) || (src == DPLL)", image)
            for pc, bit in ((0x4e200, 4), (0x4e20c, 5)):
                self.assertEqual(word(pc - 4), 0x5c881e00)  # source 0
                self.assertEqual(word(target(pc) + 0x44), 0x5c881e00 | bit)
                self.assertEqual(word(target(pc) + 0x58), 0x5c881e00 | bit)

        # The PM subscription saves mode 8 in RAM, selects status+2,
        # then sets the requested bit with a halfword read/OR/write.
        subscribe = target(0x567e4 if gs else 0x65ab0)
        self.assertEqual(subscribe, 0x4fd70 if gs else 0x5d080)
        if gs:
            self.assertEqual(unpack_from(">II", image, 0x4fe3c), (0x8248fc0c, 0x14))
        else:
            self.assertEqual(word(0x5d170), 0x824ba014)
        select = 0x4fee8 if gs else 0x5d218
        self.assertEqual(word(select - 4), 0x59894802)
        self.assertEqual(word(target(select)), 0x59944c01)  # byte offset >> 1
        self.assertEqual(word(select + 12), 0x5c881608)
        set_bit = target(select + 16)
        self.assertEqual(word(set_bit + 12), 0x59905612)  # 1 << bit
        self.assertEqual(word(set_bit + (48 if gs else 36)), 0x58954392)
        self.assertEqual(word(set_bit + (52 if gs else 40)) >> 24, 0x8a)

        # Pending-on-subscribe and normal status scans use the same handler.
        dispatch = target(0x50114 if gs else 0x5d474)
        self.assertEqual(dispatch, target(0x4fed4 if gs else 0x5d204))
        self.assertEqual(dispatch, 0x50170 if gs else 0x5d4d0)
        # Follow bbc (branch on bit clear) for mode 8 to the queue call,
        # past the one-shot cleanup and past the mask-only path.
        checks = ((0x501ac, 0x5027c, 0x50344) if gs else (0x5d590, 0x5d688, 0x5d780))
        for pc, bit in zip(checks, (1, 2, 4)):
            self.assertEqual(word(pc) >> 24, 0x30)
            self.assertEqual((word(pc) >> 19) & 31, bit)
            self.assertTrue(word(pc) & 0x2000)  # literal bit number
        queue = checks[0] + (word(checks[0]) & 0x1ffc)
        post = target(queue + (44 if gs else 60))
        self.assertEqual(post, 0x48bc0 if gs else 0x55180)
        self.assertEqual(word(post + 0x5c), 0x8c980106)  # same message ID as R04
        self.assertEqual(checks[1] + (word(checks[1]) & 0x1ffc), 0x50334 if gs else 0x5d768)
        self.assertEqual(checks[2] + (word(checks[2]) & 0x1ffc), 0x50390 if gs else 0x5d7cc)

        # Main IRQ mask and sync-period writes use the same values as R04.
        self.assertEqual(word(0x4fa90 if gs else 0x5cd50), 0x8c900102)
        for pc, mask in zip((0x59d34, 0x2d524) if gs else (0x6ab68, 0x35708), (0xc7c, 0xdf2)):
            self.assertEqual(word(pc), 0x8c880000 | mask)
            self.assertEqual(target(pc + 4), 0x503c0 if gs else 0x5d800)
        calls = (0x59d54, 0x2f6b4, 0x2f7bc) if gs else (0x6ab88, 0x2cc18, 0x35598)
        for pc, (rx, tx) in zip(calls, ((127, 127), (68, 127), (68, 68))):
            self.assertEqual(word(pc - 8), 0x8c880000 | rx)
            self.assertEqual(word(pc - 4), 0x8c900000 | tx)
            self.assertEqual(target(pc), 0x59d70 if gs else 0x6aba0)

        # The factor-of-two threshold difference is in the shaper flags.
        self.assertEqual(word(0x5aed0 if gs else 0x6c1e0), 0x8ca00035)
        low = 0x5af54 if gs else 0x6c264
        self.assertEqual(pack(">II", word(low + 8), word(low)), pack(">d", 57634.32))
        self.assertEqual(word(0x5af94 if gs else 0x6c2b0), 0x8c880c04)
        self.assertEqual(word(0x5afac if gs else 0x6c2d4), 0x59ad4801 if gs else 0x59bdc801)

    def check_report(self, image, variant):
        def words(pc, *expected):
            self.assertEqual(unpack_from(f">{len(expected)}I", image, pc), expected, hex(pc))

        def word(pc):
            return unpack_from(">I", image, pc)[0]

        gs = variant == "GSV7"
        code_bias = 0x517000 if variant == "KHDS" else 0x117000
        callback = 0x567f0 if gs else 0x65ac0
        # Callback pointer, then g2=4, g3=this, g1=0x148, g6=8.
        words(callback - (0x34 if gs else 0x38), code_bias + callback)
        words(callback - (0x1c if gs else 0x20), 0x5c901e04, 0x5c981603,
              0x8c880148, 0x5cb01e08)
        for pc, offset in zip((0x56874, 0x568a8) if gs else (0x65b7c, 0x65bc8),
                              (0x5418, 0x541a)):
            words(pc - 4, 0x8c883000, offset)
        words(0x56c20 if gs else 0x661ac, 0x8c880c0c)

        # i960 call displacement is signed, relative to the instruction.
        call = 0x56d94 if gs else 0x66394
        self.assertEqual(word(call) >> 24, 9)
        report = call + int.from_bytes(image[call+1:call+4], "big", signed=True)
        self.assertEqual(report, 0x37360 if gs else 0x41b60)
        pm = 0x15c if gs else 0x1bc
        ber = pm + 12
        # ld, addo 1, st, then reload count and threshold for comparison.
        words(report + 0x13c, 0x90b8e000 | pm, 0x59bdc801, 0x92b8e000 | pm,
              0x9080e000 | pm, 0x9088e000 | (pm + 4), 0x348443a8)
        words(report + 0x524, 0x90a8e000 | ber, 0x59ad4801, 0x92a8e000 | ber)
        if gs:
            words(0x378fc, 0x9088e194, 0x598c4801, 0x9288e194)
            words(0x37948, 0x9080e168, 0x9088e16c, 0x3d84480c)
        else:
            words(0x42104, 0x9090e1f4, 0x59948801, 0x9290e1f4)
            words(0x42158, 0x9090e1c8, 0x9098e1cc, 0x3d94c7fc)
        # Both thresholds initialize to 60.
        init = 0x35f10 if gs else 0x40588
        words(init, 0x8cb0003c if gs else 0x8c70003c,
              (0x92b0e000 if gs else 0x9270e000) | (pm + 4))
        words(init + 0x20, 0x8c50003c if gs else 0x8c90003c,
              (0x9250e000 if gs else 0x9290e000) | (ber + 4))

        # User-supplied seconds go straight from the parsed stack word to
        # those thresholds. The separate periodic debug timer scales by 1000.
        words(0x3e25c if gs else 0x47ee8, 0x909fe040, 0x929ca000 | (pm + 4))
        if gs:
            words(0x3e40c, 0x906fe040, 0x926b216c)
            words(0x3dcf0, 0x8c9003e8, 0x708c4092)
        else:
            words(0x481d4, 0x907fe040, 0x927ba1cc)
            words(0x4732c, 0x8ca003e8, 0x708c4094)
        # BER denominator uses 384 payload bits per cell.
        words(0x37af4 if gs else 0x42304, 0x5c801e00, 0x8c883000, 0x40780000)

        # lda format,g1; ld field(r3),g2; mov 0,g14; call.
        for pc, field, label in (
            (report + 0x1d8, pm, b"Performance Report (measured time = %u hardware s.)"),
            (0x37bc8 if gs else 0x423d8, ber, b"Bit Error Rate Report (measured time = %u hardware s.)"),
            (0x37c7c if gs else 0x42484, ber + 0x2c, b"  Resynch seconds"),
        ):
            words(pc - 4, 0x8c883000, code_bias + image.index(label),
                  0x9090e000 | field, 0x5cf01e00)
            self.assertEqual(word(pc + 12) >> 24, 9)
