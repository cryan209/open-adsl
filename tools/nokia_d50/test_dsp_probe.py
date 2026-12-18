"""Opt-in tests with a local copy of the TI modem image."""
import math
import os
import unittest
from pathlib import Path

from .activation import bin_value, tone_power
from .dsp_probe import DET, RX, Probe, parse


@unittest.skipUnless(os.getenv("D50_STM"), "set D50_STM to dmt8a4co.stm")
class FirmwareActivation(unittest.TestCase):
    def setUp(self):
        self.probe = Probe(parse(Path(os.environ["D50_STM"]).read_bytes()))

    def test_powers(self):
        tones = [8, 6, 10, 17, 15, 19, 17]
        p = self.probe
        self.assertEqual([p.memory(RX+4*i) for i in range(7, 14)], tones)
        block = [sum(k*.002*math.cos(math.tau*k*n/256 + .4) for k in set(tones))
                 for n in range(256)]
        p(block)
        for i, k in enumerate(tones):
            v = bin_value([round(x*8192) for x in block[::4]], k)
            self.assertEqual(p.memory(DET+56+8*i), tone_power(int(v.real), int(v.imag)), k)

    def test_controls(self):
        for amplitude in (0, .15):
            p = Probe(self.probe.im)
            block = [amplitude*math.sin(math.tau*17*n/256) for n in range(256)]
            self.assertFalse(any(p(block) for _ in range(500)), p.events)

    def test_request(self):
        from ghs import Signal
        from ghs_pcm import Transmitter
        tx = Transmitter('r')
        p = self.probe
        hits = [i for i in range(1, 301) if p(tx.emit(Signal.R_REQUEST)) == 2]
        self.assertEqual(hits, [277])
        self.assertEqual(p.memory(RX, 2), 6)

    def test_transmit(self):
        from ghs import table
        p = self.probe
        first = p.c_tones()
        self.assertEqual(p.carriers, (40, 56, 64))
        self.assertEqual(p.tx_control, (1, 0x1a96))
        self.assertEqual(p.tx_words.count(0xc0c0), 253)
        for actual, expected in zip(first, table("c")):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(first, p.c_tones())
        # Change the stored phase word and check that the next block follows it.
        p.memory(0x80012200, 2, -0x1a96)
        self.assertEqual(tuple(-x for x in first), p.c_tones())

    def test_negotiation(self):
        from ghs_pcm import simulate_negotiation
        p = self.probe
        remote, central = simulate_negotiation(
            gain=-0.7, noise=0.002, reverse_gain=0.8, reverse_delay=511,
            central_request_detector=lambda block: p(block) == 2 and not p.done,
            central_tones=p.c_tones, central_modulator=p.modulate, central_encoder=p.frame,
            central_frame_receiver=p.receive)
        self.assertIn(b"\x81\x81", p.rx_octets)
        self.assertEqual(len(p.frames), 2)
        from ghs import frame
        for segment, body in p.frames:
            wire = frame(segment)
            self.assertEqual(body, wire[3:-2])
            self.assertIn(wire, bytes(p.mod_octets))
        self.assertEqual(p.mod_octets[:4], [0x81] * 4)
        self.assertIn(0x7e, p.mod_octets)
        self.assertTrue(p.done)
        self.assertGreater(p.tx_blocks, 0)
        self.assertEqual(remote.mode, "G.dmt Annex A")
        self.assertEqual(remote.mode, central.mode)

    def test_dbpsk(self):
        p = self.probe
        data = [0x81, 0x7e, 0x01, 0x80, 0xff, 0x00, 0x81]
        take = iter(data).__next__
        phase = 1
        for _ in range(8):
            self.assertEqual(p.modulate(take)[0], phase)
        for octet in data:
            for bit in range(8):
                if octet & (1 << bit):
                    phase *= -1
                for _ in range(8):
                    self.assertEqual(p.modulate(take)[0], phase)
        self.assertEqual(p.mod_octets, data)

    def test_galf_needs_reversals(self):
        from ghs_pcm import Receiver, Signal
        rx, frozen = Receiver("c"), Receiver("c")
        p = self.probe
        steady = p.c_tones()
        for _ in range(100):
            rx.receive(steady)
            frozen.receive(steady)
        heard = set()
        for _ in range(256):
            block = p.modulate(lambda: 0x81)
            heard.add(rx.receive(block))
            self.assertNotEqual(frozen.receive(steady), Signal.C_GALF)
        self.assertIn(Signal.C_GALF, heard)

    def test_frame_builder(self):
        from ghs import frame, unframe
        p = self.probe
        self.assertEqual(p.frame(b"123456789"), b"~~~123456789\x6e\x90~~")
        for segment in (b"~}", b"x~y}z", bytes(range(255)), b"~"*255,
                        *(bytes([i]) for i in range(256))):
            wire = p.frame(segment)
            self.assertEqual(wire, frame(segment))
            self.assertEqual(unframe(wire), segment)

    def test_demodulate(self):
        from ghs_pcm import Pair, Signal, Transmitter
        from ghs import frame
        p = self.probe
        tx = Transmitter("r")
        line = Pair(387, -0.7, 0.002, 17)
        wire = frame(b"\x10\x01") + frame(bytes.fromhex("000180808081d2"))
        for i in range(4600):
            samples = line.read()
            if i == 2400:
                tx.pending.extend(wire)
            line.write(tx.emit(Signal.R_TONE if i < 130 else Signal.R_FLAG))
            if i >= 4:
                p.demodulate(samples)
            if i == 129:
                self.assertFalse(p.rx_octets)
        self.assertIn(wire, p.rx_octets)
        self.assertEqual(p.rx_octets[:30], b"~"*30)

    def test_parser_crc_and_escapes(self):
        from ghs import frame
        from ghs_pcm import Signal, Transmitter
        tx = Transmitter("r")
        bad = bytearray(frame(b"\x10\x01"))
        bad[-4] ^= 1
        good = b"\x03\x01\x7d\x7e"
        received = []
        for n in range(2200):
            if n == 600:
                tx.pending.extend(bad + frame(good))
            _, segment = self.probe.receive(tx.emit(Signal.R_TONE if n < 130 else Signal.R_FLAG))
            if segment is not None:
                received.append(segment)
        self.assertEqual(received, [b"\xf0", good])
        self.assertEqual([notice[1:] for notice in self.probe.notices],
                         [(14, 0, 0), (15, 1, 0xe960), (15, 4, 0xf0b8)])

    def test_training_buffers(self):
        from gdmt_training import c_reverb, c_segue
        from .training import Training
        dsp = Training(self.probe)
        for stage, reference in (("C-REVERB1", c_reverb), ("C-REVERB2", c_reverb),
                                 ("C-REVERB3", c_reverb), ("C-SEGUE1", c_segue)):
            wave = dsp.transmit(stage, 0, 4)
            self.assertEqual(wave, reference(4, low=24))
            self.assertIs(dsp.transmit(stage, 1, 4), wave)
        self.assertEqual([row[-1] for row in dsp.buffers], [4813, 4813, 4813, -4813])

    def test_training_energy(self):
        from .training import Training
        p = self.probe
        dsp = Training(p)
        for _ in range(17):
            dsp.receive([600/8192]*512)
        self.assertEqual(p.memory(0x80015410), 512*600**2)
        self.assertEqual(p.memory(0x8001540c, 2), 34)

    def test_training_messages1(self):
        from gdmt_init import down_signal
        from gdmt_messages import bytes_to_bits, prefixed, with_crc
        from .training import Training
        dsp = Training(self.probe)
        rates, msg = bytes(range(120)), bytes.fromhex("123456789abc")
        expected = prefixed(rates) + with_crc(bytes_to_bits(msg))
        symbols = list(dsp.messages1(rates, msg, 4))
        self.assertEqual(dsp.calls, {"CRATES1A": 32, "CRATES1B": 976, "C_MSGS1": 64})
        self.assertEqual(dsp.checksums, {"CRATES1B": "0189", "C_MSGS1": "7bf0"})
        self.assertEqual(dsp.message_bits, expected)
        self.assertEqual(len(symbols), len(expected))
        for i, bit in enumerate(expected):
            self.assertEqual(symbols[i], down_signal("segue" if bit else "reverb", 4, low=24), i)

    def test_training_medley(self):
        from gdmt_init import c_medley
        from .training import Training
        dsp = Training(self.probe)
        self.assertEqual(dsp.field("C-MEDLEY", 16), 0xfb9c)
        for i, symbol in enumerate(dsp.medley(512, 4)):
            self.assertEqual(symbol, c_medley(i, 4, low=32), i)
        self.assertEqual(dsp.calls["C-MEDLEY"], 512)
        self.assertEqual(dsp.buffers, [("C-MEDLEY", 0, 32, 255, 223, 4813)])

    def test_medley_carrier_exclusion(self):
        from dmt import fft
        from .training import Training
        dsp = Training(self.probe)
        self.probe.memory(0x80017800+10, 1, 0xfe)
        bins = fft(next(dsp.medley(1, 4))[-512:])
        self.assertAlmostEqual(abs(bins[80]), 0)
        self.assertGreater(abs(bins[81]), 0.01)

    def test_upstream_medley_and_loading(self):
        from dmt import synthesize, with_prefix
        from gdmt_init import medley_bins
        from .training import Training
        dsp = Training(self.probe)
        # Cross the 63-symbol PRU wrap. Alternate amplitude for known SNR.
        for i in range(64):
            bins = medley_bins("up", i)
            del bins[12]
            bins[15] *= 1 + (-1)**i / 32
            bins[22] *= 1j
            dsp.measure_medley(with_prefix(synthesize(bins, 1/64)))
        snr, power = dsp.upstream_result()
        self.assertIsNone(snr[12])
        self.assertAlmostEqual(snr[15], 20*math.log10(32))
        self.assertGreater(snr[22], 80)
        self.assertAlmostEqual(power, 24/64**2)
        total, used, data = dsp.allocate(snr, 6, 12, 7, True)
        self.assertEqual(dsp.loading[11], 0)
        self.assertEqual(dsp.loading[14], 6)
        self.assertEqual(dsp.loading[21], 12)
        self.assertEqual((total, used, data), (282, 24, 266))

    def test_native_snr_margin_and_fine_gains(self):
        import bitloading
        from .training import Training
        dsp = Training(self.probe)
        dsp.rx_medley = 4096
        # Known complex mean, noise power and a slight slope across tones.
        for k in range(7, 32):
            x, y = 4000+k, -2000
            self.probe.memory(DET+256+8*k, 4, 8192*x)
            self.probe.memory(DET+260+8*k, 4, 8192*y)
            energy = 8192*(x*x+y*y+20000)
            self.probe.memory(DET+512+8*k, 4, energy)
            self.probe.memory(DET+516+8*k, 4, energy >> 32)
        snr, _ = dsp.upstream_result(range(7, 30))
        self.assertAlmostEqual(snr[7], 30, delta=0.03)
        self.assertIsNone(snr[30])
        self.assertEqual(dsp.allocate(snr, 6, 12, 7, True), (138, 23, 122))
        rows, margin = dsp.fit_upstream(120, 6, 12, 7, True)
        self.assertEqual(margin, 6)
        self.assertEqual(sum(row.bits for row in rows), 120+16)
        self.assertEqual(rows[29:], (bitloading.Entry(0),)*2)
        self.assertGreater(len({row.gain for row in rows if row.bits}), 1)
        self.assertEqual(bitloading.encode("c", rows), dsp.bg)
