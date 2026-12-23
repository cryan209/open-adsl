"""The 502T bench's copper pair and programmed receive path. No firmware needed."""

import random
import unittest

import dmt
from gdmt_init import AnnexA
from tools.ar7 import loop
from tools.ar7.line import Noise, TrainingPeer, rebuild


class FirTests(unittest.TestCase):
    def test_kernel_and_python_agree(self):
        rng = random.Random(1)
        taps = [rng.gauss(0, 1) for _ in range(33)]
        before, x = [rng.gauss(0, 1) for _ in range(32)], [rng.gauss(0, 1) for _ in range(100)]
        self.assertEqual(list(dmt.fir(before, x, taps)), list(dmt.python_fir(before, x, taps)))
        with self.assertRaises(ValueError):
            dmt.fir(before[1:], x, taps)


class CableTests(unittest.TestCase):
    def test_blocks_of_any_size_join_up(self):
        network = loop.parse_loop("1000")
        x = [random.Random(2).gauss(0, 1) for _ in range(1500)]
        whole, parts = loop.Cable(network), loop.Cable(network)
        out = []
        for a, b in ((0, 507), (507, 512), (512, 1056), (1056, 1500)):
            out += parts.push(x[a:b])
        self.assertEqual(out, list(whole.push(x)))

    def test_upstream_equalizer_flattens_the_band(self):
        network = loop.parse_loop("3000")
        up = loop.Upstream(network, 0, 1)
        n, size = 8192, 512
        out = list(up.push([1.0] + [0.0] * (n - 1)))
        gains = [abs(z) for z in dmt.float_fft(out)[7 * n // size:32 * n // size:n // size]]
        self.assertAlmostEqual(min(gains) / loop.up_gain(network), 1, 2)
        self.assertAlmostEqual(max(gains) / loop.up_gain(network), 1, 2)

    def test_named_and_measured_loops(self):
        self.assertAlmostEqual(loop.parse_loop("T#7").loss_db(3e5), loop.parse_loop("4116/26").loss_db(3e5))
        for bad in ("T#99", "1000/99", "-5"):
            with self.assertRaises(ValueError):
                loop.parse_loop(bad)


class ReceiverTests(unittest.TestCase):
    def test_frame_length_applies_two_frames_later(self):
        r = loop.Receiver()
        lengths = []
        for value in (0x400, 0x480, 0x400, 0x440, None, None):
            lengths.append(r.next_length())
            r.program([(0, loop.FRAME, value)] if value else [])
        self.assertEqual(lengths, [512, 512, 512, 576, 512, 544])

    def test_equalizer_taps(self):
        r = loop.Receiver()
        x = list(range(512))
        self.assertEqual(r.period(x), tuple(x))
        # Taps 0 and 1 share the first word, low half first.
        r.program([(0, loop.TEQ, 0xC000 << 16 | 0x4000)])
        self.assertEqual(r.period(x), (-511.0,) + (1.0,) * 511)

    def test_gain_steps(self):
        r = loop.Receiver()
        for low, third, db in ((0x00, 0x50, 0), (0x0D, 0x50, 39), (0x0F, 0x50, 39), (0x4F, 0x50, 51),
                               (0x7F, 0x52, 53)):
            r.program([(0, loop.PGA_12, low), (0, loop.PGA_3, third)])
            self.assertAlmostEqual(r.gain(), 10 ** ((db + loop.OFFSET) / 20))


class FaultTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(loop.Fault.parse("700:10", False), loop.Fault(700, 10))
        self.assertEqual(loop.Fault.parse("700:10:-110:up", True), loop.Fault(700, 10, -110.0, "up"))
        for text, burst in (("700", False), ("700:10:left", False), ("700:0", False), ("700:10", True),
                            ("700:10:-20", True), ("a:b", False)):
            with self.assertRaises(ValueError):
                loop.Fault.parse(text, burst)

    def test_extent_and_direction(self):
        fault = loop.Fault(5, 2, way="up")
        self.assertEqual([fault.hits(n, "up") for n in (4, 5, 6, 7)], [False, True, True, False])
        self.assertFalse(fault.hits(5, "down"))
        self.assertTrue(loop.Fault(5, 2, way="both").hits(5, "down"))
        self.assertEqual(fault.apply([1.0, 2.0], 0, 1), [0.0, 0.0])
        burst = loop.Fault(5, 2, -100)
        self.assertEqual(burst.apply([1.0] * 4, 3, 1), burst.apply([1.0] * 4, 3, 1))
        self.assertNotEqual(burst.apply([1.0] * 4, 3, 1), burst.apply([1.0] * 4, 3, 2))


class RebuildTests(unittest.TestCase):
    def test_a_rebuilt_peer_continues_identically(self):
        selection = AnnexA.R_ACK1 | AnnexA.ATM
        network, noise = loop.parse_loop("2000"), Noise(*loop.noise_snr(-140))
        rng = random.Random(3)

        def step(peer, length, samples):
            down = peer.pull(length)
            peer.observe(samples)
            return down, peer.up.buf[peer.up.pos:]

        peer = TrainingPeer(selection, noise, network)
        blocks = [[rng.randrange(-9000, 9000) for _ in range(128)] for _ in range(12)]
        for i, samples in enumerate(blocks[:10]):
            step(peer, 507 if i == 4 else 512, samples)
        again = rebuild(selection, bytes(peer.observed), noise, network)
        for samples in blocks[10:]:
            self.assertEqual(step(peer, 512, samples), step(again, 512, samples))
        self.assertEqual(peer.pulled, again.pulled)


if __name__ == "__main__":
    unittest.main()
