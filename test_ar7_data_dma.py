import unittest
from random import Random
from types import SimpleNamespace

import gdmt_data
from tools.ar7.line import TrainingPeer, fft_bank

from tools.ar7.data_dma import ARM, Buffer, RX_ARM, RX_POINTER, TX_ARM, TX_POINTER, armed_buffers, compare_payload


def writes():
    # State-116 IRQ: downstream armed first, then upstream.
    return [(0x3bc0, RX_POINTER, 0x8000e951), (0x3be4, RX_ARM, 238),
            (0x3bfc, RX_ARM, ARM | 238), (0x3b2c, TX_POINTER, 0x8000e901),
            (0x3b4c, TX_ARM, 35), (0x3b64, TX_ARM, ARM | 35)]


class UpstreamScramblerStartTests(unittest.TestCase):
    def test_native_seed_recovers_first_block_without_skipping_crc(self):
        config = gdmt_data.framing(3, (0,), (35,), 1, 0, 8, 8)
        framer = gdmt_data.Framer(config)
        # Native C62x packs history MSB-first as 0x00400000; the
        # receiver's last transmitted bit lives at bit 0 instead.
        framer.buffers["interleaved"].scrambler.state = 1
        lines = [framer.push(interleaved=bytes(35)) for _ in range(150)]

        def replay(seed):
            receiver = gdmt_data.Deframer(config, descrambler_state=seed)
            frames = [report for line in lines for report in receiver.push(line)]
            return frames, receiver.count("crc_errors")

        wrong, wrong_crc = replay(0)
        right, right_crc = replay(1)
        self.assertEqual(wrong[0].bearer[:2], b"\x00\x42")
        self.assertEqual(right[0].bearer, bytes(35))
        self.assertEqual((wrong_crc, right_crc), (1, 0))
        self.assertTrue(wrong[68].crc_error)
        self.assertFalse(right[68].crc_error)
        self.assertEqual(wrong[1].bearer, right[1].bearer)


class DownstreamPcmHeadroomTests(unittest.TestCase):
    def test_headroom_widens_showtime_only_and_keeps_fft_scaling(self):
        peer = TrainingPeer.__new__(TrainingPeer)
        period = (2.5, -2.5, *([0.0] * 510))
        peer.central = SimpleNamespace(tx_time=544, cp_tx=True, final=None)
        peer.down = SimpleNamespace(taken=0, read=lambda n: (0.0,) * (n-512) + period)

        self.assertEqual(peer.emit(wide_showtime_pcm=True)[:2], (32767, -32768))
        peer.central.final = "C-SHOWTIME"
        normal, wide = peer.emit(), peer.emit(wide_showtime_pcm=True)
        self.assertEqual(normal[:2], (32767, -32768))
        self.assertEqual(wide[:2], (40000, -40000))
        self.assertEqual(len(wide), 512)
        self.assertEqual(fft_bank(wide)[:2], (0, 0))  # DC cancels without clipping.
        self.assertTrue(all(-32768 <= x <= 32767 for x in fft_bank(wide)))


class DownstreamBurstReferenceTests(unittest.TestCase):
    def test_rs_budget_for_one_or_two_corrupt_interleaved_symbols(self):
        # 502T AU replay: 238 bearer bytes, 1 overhead, 16 parity,
        # one 255-byte codeword per data symbol, interleave depth 32.
        config = gdmt_data.framing(3, (0,), (238,), 1, 0, 16, 32)
        framer = gdmt_data.Framer(config)
        rng = Random(7)
        payload = [rng.randbytes(238) for _ in range(140)]
        line = [framer.push(interleaved=block) for block in payload]

        def receive(corrupt):
            receiver = gdmt_data.Deframer(config)
            differences = {}
            reports = 0
            for i, symbol in enumerate(line):
                if i in corrupt:
                    symbol = bytes(byte ^ 0xff for byte in symbol)
                for report in receiver.push(symbol):
                    reports += 1
                    bad = compare_payload(payload[report.frame], report.bearer).mismatches
                    if bad:
                        self.assertTrue(report.uncorrectable)
                        differences[report.frame] = bad
            self.assertGreater(reports, 68)
            return receiver.count("corrected"), differences

        self.assertEqual(receive(()), (0, {}))
        self.assertEqual(receive((68,)), (255, {}))
        _, burst = receive((68, 69))
        self.assertEqual(tuple(burst), tuple(range(39, 69)))
        self.assertEqual(burst[39][0], 231)
        # Ignore descrambler spillover wrapping into the next payload.
        self.assertEqual(min(i for i in burst[40] if i > 3), 223)
        self.assertEqual(min(i for i in burst[41] if i > 3), 215)


class DataDmaTraceTests(unittest.TestCase):
    def test_native_descriptor_lengths_match_negotiated_symbol_rates(self):
        tx, rx = armed_buffers(writes())
        self.assertEqual((tx, rx), (Buffer(0x8000e901, 35), Buffer(0x8000e951, 238)))
        self.assertEqual((tx.octets * 32, rx.octets * 32), (1120, 7616))

    def test_directions_can_arm_independently(self):
        setup = writes()
        self.assertEqual(armed_buffers(setup[:3], require_both=False),
                         (None, Buffer(0x8000e951, 238)))
        self.assertEqual(armed_buffers(setup[3:], require_both=False),
                         (Buffer(0x8000e901, 35), None))
        self.assertEqual(armed_buffers([], require_both=False), (None, None))
        with self.assertRaises(ValueError):
            armed_buffers(setup[:3])
        with self.assertRaises(ValueError):
            armed_buffers(setup[:1] + setup[2:3], require_both=False)

    def test_reject_missing_count_and_stale_pointer(self):
        for omitted in (0, 1, 2, 3, 4, 5):
            with self.subTest(omitted=omitted):
                events = writes()
                del events[omitted]
                with self.assertRaises(ValueError):
                    armed_buffers(events)

    def test_reject_wrong_count_or_duplicate_arm(self):
        events = writes()
        events[-2] = (0x3b4c, TX_ARM, 34)
        for bad in (events, writes() + writes()[-1:]):
            with self.assertRaises(ValueError):
                armed_buffers(bad)


    def test_compare_reports_payload_bursts_and_length_errors(self):
        expected = bytes(range(238))
        for first in (231, 223, 215):
            damaged = expected[:first] + bytes(238-first)
            self.assertEqual(compare_payload(expected, damaged).mismatches,
                             tuple(range(first, 238)))
        self.assertEqual(compare_payload(expected, expected[:-1]).mismatches, (237,))
        self.assertEqual(compare_payload(expected, expected+b"\0").mismatches, (238,))
        self.assertFalse(compare_payload(expected, expected).mismatches)
