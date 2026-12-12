"""The dmt backend hook and block scaling; opt-in runs on the firmware FFT."""
import math
import os
import struct
import unittest

import dmt
import firmware_fft
import xtensa_probe as probe

PINNED = os.getenv("OPEN_ADSL_XTENSA_TEST")


class BackendTests(unittest.TestCase):
    def test_hook_routes_synthesize_and_spectrum(self):
        calls = []

        def transform(x):
            calls.append(len(x))
            return dmt.float_fft(x)

        with firmware_fft.installed(dmt.float_fft):
            expected = dmt.synthesize({40: 3-1j}, 1.)
        previous = dmt.use_backend(transform)
        try:
            self.assertEqual(dmt.synthesize({40: 3-1j}, 1.), expected)
            self.assertAlmostEqual(dmt.spectrum(expected)[40], 3-1j)
        finally:
            self.assertIs(dmt.use_backend(previous), transform)
        self.assertEqual(calls, [dmt.N, dmt.N])

    def test_quantize_to_full_scale(self):
        samples, scale = firmware_fft.quantize([0.5, -2+1j, 1j])
        self.assertEqual(samples, [(8192, 0), (-32767, 16384), (0, 16384)])
        self.assertEqual(scale, 32767/2)
        self.assertEqual(firmware_fft.quantize([0j, 0j]), ([(0, 0), (0, 0)], 0.))
        with self.assertRaisesRegex(ValueError, "finite"):
            firmware_fft.quantize([math.inf])

    def test_tables_from_image(self):
        image = bytearray(probe.TABLE + 4096 + 20)
        for k in range(1024):
            struct.pack_into(">hh", image, probe.TABLE + 4*k, k, -k)
        struct.pack_into(">10h", image, probe.TABLE + 4096, *sum(firmware_fft.PLAN, ()))
        self.assertEqual(firmware_fft.twiddles(image)[:3], [(0, 0), (2, -2), (4, -4)])
        self.assertEqual(len(firmware_fft.twiddles(image)), dmt.N)
        self.assertEqual(firmware_fft.schedule(image), firmware_fft.PLAN)

    @unittest.skipUnless(PINNED, "requires AVM image and QEMU")
    def test_firmware_transform(self):
        transform = firmware_fft.FirmwareFFT()
        try:
            # The fixed-point path is exactly the firmware arithmetic.
            samples = [((k*7919) % 65536 - 32768, (k*104729) % 65536 - 32768) for k in range(dmt.N)]
            self.assertEqual(transform.fixed(samples),
                             probe.kiss_model(samples, firmware_fft.PLAN, transform.twiddles, False))
            # A full-scale tone lands in its bin with the bench's scaling.
            tone = [math.cos(2*math.pi*37*n/dmt.N) for n in range(dmt.N)]
            spectrum = transform(tone)
            self.assertAlmostEqual(abs(spectrum[37]), dmt.N/2, delta=dmt.N/2*1e-3)
            self.assertLess(max(abs(z) for k, z in enumerate(spectrum) if k not in (37, 475)), 1.)
            self.assertEqual(transform([0.]*dmt.N), [0j]*dmt.N)
            with self.assertRaisesRegex(ValueError, "512"):
                transform([0.]*511)
        finally:
            transform.close()

    @unittest.skipUnless(PINNED, "requires AVM image and QEMU")
    def test_error_against_float(self):
        result = firmware_fft.check(count=8)
        self.assertGreater(result["transmit_snr_db"][0], 45)
        self.assertGreater(result["receive_snr_db"][0], 40)


if __name__ == "__main__":
    unittest.main()
