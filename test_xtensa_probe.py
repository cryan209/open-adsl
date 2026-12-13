"""Synthetic coefficient and IFFT model checks, opt-in execution on the pinned image."""
import cmath
import io
import math
import os
import random
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import xtensa_probe as probe
from xtensa_disasm import walk


def inverse_dft(x):
    if len(x) == 1:
        return list(x)
    even, odd = inverse_dft(x[::2]), inverse_dft(x[1::2])
    turn = [cmath.exp(2j*math.pi*k/len(x))*odd[k] for k in range(len(odd))]
    return [e+t for e, t in zip(even, turn)] + [e-t for e, t in zip(even, turn)]


def dft(x, sign):
    n = len(x)
    return [sum(complex(*x[k])*cmath.exp(sign*2j*math.pi*j*k/n) for k in range(n)) for j in range(n)]


def noise(seed, n=1024):
    rng = random.Random(seed)
    return [(rng.randint(-32768, 32767), rng.randint(-32768, 32767)) for _ in range(n)]


class DebugChannelTests(unittest.TestCase):
    def guest(self, initial):
        guest = object.__new__(probe.Guest)
        guest.proc = SimpleNamespace(stdin=io.BytesIO())
        guest.buffer = bytearray(initial)
        return guest

    def test_continue_handles_fragmented_stop(self):
        guest = self.guest(b"+$T")

        def fill():
            self.assertEqual(guest.deadline, 30 + guest.TIMEOUT)
            guest.buffer.extend(b"05#b9")

        guest.fill = fill
        with patch("xtensa_probe.time.monotonic", side_effect=[10, 20, 30]):
            self.assertFalse(guest.continue_for(0.1))
        self.assertEqual(guest.proc.stdin.getvalue(), b"$c#63+")

    def test_continue_sends_interrupt_only_when_no_stop_arrives(self):
        guest = self.guest(b"+")

        def fill():
            if not guest.proc.stdin.getvalue().endswith(b"\x03"):
                raise TimeoutError()
            guest.buffer.extend(b"$S02#b5")

        guest.fill = fill
        self.assertTrue(guest.continue_for(0.1))
        self.assertEqual(guest.proc.stdin.getvalue(), b"$c#63\x03+")

    def test_bad_stop_packets(self):
        for payload, error in [(b"?T05#b9", "packet start"),
                               (b"$T05#00", "checksum mismatch"),
                               (b"$W00#b7", "unexpected QEMU stop")]:
            with self.subTest(payload=payload):
                guest = self.guest(b"+" + payload)
                with self.assertRaisesRegex(RuntimeError, error):
                    guest.continue_for(0.1)

    def test_memory_reads_cross_packet_boundary(self):
        guest = self.guest(b"")
        guest.command = Mock(side_effect=["aa" * 0x800, "beef"])
        self.assertEqual(guest.read_memory(0x1000, 0x802), b"\xaa" * 0x800 + b"\xbe\xef")
        self.assertEqual(guest.command.call_args_list, [call("m1000,800"), call("m1800,2")])

    def test_memory_read_rejects_incomplete_and_error_replies(self):
        for reply in ("", "aa", "aabbcc", "E14"):
            with self.subTest(reply=reply):
                guest = self.guest(b"")
                guest.command = Mock(return_value=reply)
                with self.assertRaisesRegex(RuntimeError, "guest read at 0x1000"):
                    guest.read_memory(0x1000, 2)
                guest.command.assert_called_once_with("m1000,2")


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

    def test_mixed_radix_model_tracks_dft(self):
        for name, factors in probe.PLANS[:3]:
            n = factors[0][0]*factors[0][1]
            x = noise(len(name), n)
            for inverse, sign in ((True, 1), (False, -1)):
                y = probe.kiss_model(x, factors, probe.kiss_twiddles(n, inverse), inverse)
                error = max(abs(complex(*a) - e/n) for a, e in zip(y, dft(x, sign)))
                self.assertLess(error, 6, (name, inverse))   # Fixed seeds, full scale.

    def test_truncating_division_and_halving(self):
        # Radix 3: -5/3 is -1 and the twiddled sum -3 halves to -1. Floor
        # division would give -2 for both and move the first output to -5.
        tw = probe.kiss_twiddles(3)
        self.assertEqual(probe.kiss_model([(-5, 0), (-9, 0), (0, 0)], [(3, 1)], tw),
                         [(-4, 0), (0, -3), (0, 3)])
        self.assertEqual(probe.kiss_model([(-3, 7), (0, 0)], [(2, 1)], probe.kiss_twiddles(2)),
                         [(-1, 3), (-1, 3)])
        self.assertEqual(probe.kiss_model([(-4, 0)]*5, [(5, 1)], probe.kiss_twiddles(5))[0], (0, 0))

    def test_plan_checks(self):
        tw = probe.kiss_twiddles(12)
        for factors in ([(3, 4), (2, 2)], [(6, 2), (2, 1)], [(3, 4), (4, 1), (1, 1)], []):
            with self.assertRaisesRegex(ValueError, "radices"):
                probe.kiss_model([(0, 0)]*12, factors, tw)
        with self.assertRaisesRegex(ValueError, "twiddle"):
            probe.kiss_model([(0, 0)]*12, [(3, 4), (4, 1)], tw[:11])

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

    @unittest.skipUnless(os.getenv("OPEN_ADSL_XTENSA_TEST"), "requires AVM image and QEMU")
    def test_pinned_radix_2_3_5(self):
        _, image = probe.fritz_component()
        plans = (*probe.PLANS, ("2", ((2, 1),)), ("3", ((3, 1),)), ("5", ((5, 1),)),
                 ("4x4x4x2x2", ((4, 64), (4, 16), (4, 4), (2, 2), (2, 1))),
                 # The 512-point schedule stored at offset 0x14bf98.
                 ("512", ((4, 128), (4, 32), (4, 8), (4, 2), (2, 1))))
        with probe.FFTGuest(image) as guest:
            for name, factors in plans:
                n = factors[0][0]*factors[0][1]
                for inverse in (True, False):
                    tw = probe.kiss_twiddles(n, inverse)
                    for x in ([(32767, -32768)]*n, [(-32768, -32768)]*n, noise(n, n)):
                        with self.subTest(plan=name, inverse=inverse):
                            self.assertEqual(guest.kiss(x, factors, tw, inverse),
                                             probe.kiss_model(x, factors, tw, inverse))
            # The plan written for kf_work doesn't disturb the stock IFFT path.
            x = noise(4)
            self.assertEqual(guest.ifft(x), probe.ifft_model(x))


if __name__ == "__main__":
    unittest.main()
