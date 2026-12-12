"""Synthetic coefficient and IFFT model checks, opt-in execution on the pinned image."""
import cmath
import math
import os
import random
import struct
import unittest

import xtensa_probe as probe
from xtensa_disasm import walk


def inverse_dft(x):
    if len(x) == 1:
        return list(x)
    even, odd = inverse_dft(x[::2]), inverse_dft(x[1::2])
    turn = [cmath.exp(2j*math.pi*k/len(x))*odd[k] for k in range(len(odd))]
    return [e+t for e, t in zip(even, turn)] + [e-t for e, t in zip(even, turn)]


def noise(seed):
    rng = random.Random(seed)
    return [(rng.randint(-32768, 32767), rng.randint(-32768, 32767)) for _ in range(1024)]


class ProbeTests(unittest.TestCase):
    def test_forward_roots_and_corrupt_pair(self):
        image = bytearray(probe.TABLE)
        for k in range(1024):
            theta = math.pi*k/512
            image.extend(struct.pack(">hh", int(32767*math.cos(theta)), -int(32767*math.sin(theta))))
        self.assertLess(probe.coefficients(image)["peak_error"], .000044)
        image[-1] ^= 1
        with self.assertRaisesRegex(ValueError, "coefficient 1023"):
            probe.coefficients(image)
        with self.assertRaisesRegex(ValueError, "truncated"):
            probe.coefficients(image[:-4])

    def test_ifft_model_tracks_exact_inverse(self):
        x = noise(3)
        exact = inverse_dft([complex(*pair) for pair in x])
        errors = [abs(complex(*y) - e/1024) for y, e in zip(probe.ifft_model(x), exact)]
        # Fixed seed regression: five truncating radix-4 stages at full scale.
        self.assertLess(max(errors), 8)
        self.assertLess(math.sqrt(sum(e*e for e in errors)/1024), 3)

    def test_ifft_model_sign_and_truncation(self):
        x = [(0, 0)]*1024
        x[1] = (16384, 0)
        y = probe.ifft_model(x)
        self.assertEqual(y[0], (16, 0))
        self.assertEqual(y[256], (0, 16))          # exp(+j*pi/2): inverse sign.
        x[1] = (1023, 0)
        self.assertEqual(set(probe.ifft_model(x)), {(0, 0)})   # 1023/4**5 truncates.
        x[1] = (-1024, 0)
        self.assertEqual(probe.ifft_model(x)[0], (-1, 0))
        with self.assertRaisesRegex(ValueError, "1024"):
            probe.ifft_model(x[:-1])

    def test_window_vectors_decode(self):
        table = probe.window_vectors()
        listing = {pc: text for start, stop in ((0, 0x10), (0x40, 0x50), (0x80, 0x9e),
                                                (0xc0, 0xde), (0x100, 0x12a), (0x140, 0x16a))
                   for pc, _, text in walk(table, start, stop)}
        self.assertNotIn("?", listing.values())
        self.assertEqual(listing[0x00], "s32e a0, a5, -16")
        self.assertEqual(listing[0x0c], "rfwo")
        self.assertEqual(listing[0x4c], "rfwu")
        self.assertEqual(listing[0x83], "l32e a0, a1, -12")
        self.assertEqual(listing[0x9b], "rfwo")
        self.assertEqual(listing[0xd8], "l32e a7, a7, -20")
        self.assertEqual(listing[0x124], "s32e a11, a0, -20")
        self.assertEqual(listing[0x167], "rfwu")

    @unittest.skipUnless(os.getenv("OPEN_ADSL_XTENSA_TEST"), "requires AVM image and QEMU")
    def test_pinned_bme(self):
        _, image = probe.fritz_component()
        self.assertEqual(probe.coefficients(image)["pairs"], 1024)
        result = probe.emulate(image)
        self.assertEqual(result["start_steps"], 25)
        self.assertEqual(result["pc_after_0x60"], "0x2300")
        self.assertEqual([case["result"] for case in result["cases"]], [3, 61, 0, 1, 16383, 4])

    @unittest.skipUnless(os.getenv("OPEN_ADSL_XTENSA_TEST"), "requires AVM image and QEMU")
    def test_pinned_ifft(self):
        _, image = probe.fritz_component()
        impulse = [(0, 0)]*1024
        impulse[5] = (-32768, 12345)
        inputs = [impulse, [(32767, -32768)]*1024, [(-32768, -32768)]*1024, noise(1), noise(2)]
        result = probe.emulate_ifft(image, inputs)
        self.assertEqual((result["nfft"], result["inverse"]), (1024, 1))
        self.assertEqual(result["factors"], list(probe.FACTORS))
        for x, y in zip(inputs, result["outputs"]):
            self.assertEqual(y, probe.ifft_model(x))


if __name__ == "__main__":
    unittest.main()
