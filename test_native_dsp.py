"""The native kernels (native/, Rust) against dmt's Python code, bit for bit."""
from array import array
import random
import unittest

import dmt

BUILT = dmt.native() is not None


def bits(values):
    """Exact float identity, signed zeros included."""
    return [(complex(v).real.hex(), complex(v).imag.hex()) for v in values]


@unittest.skipUnless(BUILT, "native kernels not built (cargo build --release "
                             "--manifest-path native/Cargo.toml)")
class NativeKernelTests(unittest.TestCase):
    def setUp(self):
        self.rng = random.Random(7)

    def python(self, f, *args):
        previous = dmt.use_native(False)
        try:
            return f(*args)
        finally:
            dmt.use_native(previous)

    def test_fft_real_and_complex(self):
        for n in (2, 8, 64, 512, 4096, 8192):
            real = [self.rng.gauss(0, 1) for _ in range(n)]
            cplx = [complex(self.rng.gauss(0, 1), self.rng.gauss(0, 1)) for _ in range(n)]
            for x in (real, array("d", real), tuple(real), cplx):
                self.assertEqual(bits(dmt.float_fft(x)), bits(dmt.python_fft(x)), n)

    def test_spectrum(self):
        for n in (64, 512, 4096, 8192):
            x = array("d", (self.rng.uniform(-1, 1) for _ in range(n)))
            x[0] = -0.0
            self.assertEqual(bits(dmt.spectrum(x)), bits(self.python(dmt.spectrum, x)), n)

    def test_synthesize(self):
        for n in (512, 4096, 8192):
            bins = {k: complex(self.rng.choice((-3, -1, 1, 3)), self.rng.choice((-1, 1))) * 0.7
                    for k in self.rng.sample(range(1, n // 2), n // 4)}
            fast, slow = dmt.synthesize(bins, 0.01, n), self.python(dmt.synthesize, bins, 0.01, n)
            self.assertEqual([v.hex() for v in fast], [v.hex() for v in slow], n)
            with self.assertRaises(ValueError):
                dmt.synthesize({n // 2: 1}, 1.0, n)

    def test_bad_size(self):
        with self.assertRaises(ValueError):
            dmt.float_fft([0.0] * 12)

    def test_switch(self):
        self.assertTrue(dmt.use_native(False))
        self.assertIsNone(dmt.native())
        dmt.use_native(True)
        self.assertIsNotNone(dmt.native())


if __name__ == "__main__":
    unittest.main()
