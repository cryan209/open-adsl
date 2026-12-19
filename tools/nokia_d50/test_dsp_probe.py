"""Opt-in tests with a local copy of the TI modem image."""
import math
import os
import unittest
from pathlib import Path

from .activation import bin_value, tone_power
from .dsp_probe import DET, RX, Probe, parse


class HardwareCRC(unittest.TestCase):
    def test_streaming(self):
        from gdmt_data import crc8
        from .framer import SuperframeCRC
        for k in (17, 239):
            engine = SuperframeCRC(k)
            for seed in (0, 37):
                data = bytearray()
                for i in range(68):
                    frame = bytes((seed+i+j) % 256 for j in range(k-(i == 0)))
                    data.extend(frame)
                    engine.update(frame)
                self.assertEqual(engine.finish(), crc8(data))
            self.assertEqual(engine.completed, 2)
            with self.assertRaises(RuntimeError):
                engine.update(bytes(k))
            with self.assertRaises(RuntimeError):
                engine.finish()


@unittest.skipUnless(os.getenv("D50_STM"), "set D50_STM to dmt8a4co.stm")
class FirmwareActivation(unittest.TestCase):
    def setUp(self):
        self.probe = Probe(parse(Path(os.environ["D50_STM"]).read_bytes()))

    def test_framer_setup(self):
        from gdmt_init import Profile
        from .training import Training
        dsp = Training(self.probe)
        offers = Profile().c_rates1
        for down, up, coded in ((3, 2, True), (1, 4, False)):
            dsp.configure_frames(offers, down, up, 3, coded)
            self.assertEqual(dsp.tx_frame, (offers[down-1].framing("down"), coded))
            self.assertEqual(dsp.rx_frame, (offers[up-1].framing("up"), coded))

    def test_crc_control(self):
        from .training import Training
        from .dsp_probe import PORT
        dsp = Training(self.probe)
        self.assertTrue(dsp.crc_control(True))
        self.assertEqual(self.probe.indicator_registers[0x400174], 4)
        self.assertEqual(self.probe.memory(PORT+1, 1), 0)
        self.assertFalse(dsp.crc_control(False))

    @unittest.skipUnless(os.getenv("D50_OAM"), "set D50_OAM to dmt8a4oa.stm")
    def test_arm_counters(self):
        from .oam_ghs import OamTransaction
        oam = OamTransaction(Path(os.environ["D50_OAM"]).read_bytes())
        oam.attach_dsp(self.probe)
        oam.start_counters()
        for flags in (0x80, 0, 0x20, 0x80, 0):
            oam.indicator(flags)
        self.assertEqual(oam.read_counters(), (0, 0, 2, 1, 0, 0, 0, 0))
        oam.indicator(0)
        self.assertEqual(oam.read_counters(), (0,)*8)

    @unittest.skipUnless(os.getenv("D50_OAM"), "set D50_OAM to dmt8a4oa.stm")
    def test_arm_far_end_indicators(self):
        from .oam_ghs import OamTransaction
        from oam import indicator_bytes
        oam = OamTransaction(Path(os.environ["D50_OAM"]).read_bytes())
        oam.attach_dsp(self.probe)
        oam.start_counters()
        for status in ({}, {"crc_i": True}, {}, {"crc_f": True}, {}):
            oam.indicator(0, indicator_bytes(status))
        self.assertEqual(oam.read_counters(), (1, 1, 0, 0, 0, 0, 0, 0))
        # An upstream CRC failure invalidates the preceding indicator word.
        oam.indicator(0, indicator_bytes({"crc_i": True}))
        oam.indicator(0x80)
        oam.indicator(0)
        self.assertEqual(oam.read_counters(), (0, 0, 1, 0, 0, 0, 0, 0))

    @unittest.skipUnless(os.getenv("D50_OAM"), "set D50_OAM to dmt8a4oa.stm")
    def test_arm_indicator_slots(self):
        from gdmt_data import Buffer, Deframer, Framer, Framing, Overhead
        from .oam_ghs import LINE, OamTransaction

        oam = OamTransaction(Path(os.environ["D50_OAM"]).read_bytes())
        oam.attach_dsp(self.probe)
        oam.start_counters()
        config = Framing(3, Buffer(overhead=False), Buffer((8,)))
        for position in (1, 34, 35):
            # Keep bit zero high in both other slots and tag all three bytes.
            markers = bytearray((0xfd, 0xff, 0xfb))
            markers[(1, 34, 35).index(position)] &= 0xfe
            overhead = Overhead()
            overhead.indicators = lambda: tuple(markers)
            tx, rx = Framer(config, overhead), Deframer(config)
            reports = [r for _ in range(68) for r in rx.push(tx.push(b"", bytes(8)))
                       if r.buffer == "interleaved"]
            received = bytes(reports[i].sync for i in (1, 34, 35))
            self.assertEqual(received, markers)
            oam.indicator(0, received)
            oam.indicator(0)
            self.assertEqual(oam.cpu.mem_read(LINE + 0x808, 3), markers)
            oam.indicator(0)
            self.assertEqual(oam.read_counters()[:2], (int(position == 34), 0))

    def test_framer_dma(self):
        from gdmt_init import Profile
        from .framer import FramerRegisters
        from .training import Training
        p = self.probe
        dsp = Training(p)
        dsp.configure_frames(Profile().c_rates1, 1, 2, 3, True)
        queue = p.memory(0x80000700)
        self.assertEqual(p.memory(queue, 2), 0)
        self.assertEqual(p.memory(queue+8), 0x40015c)
        source = p.memory(queue+12)
        # A change in DSP RAM only takes effect on the next transfer.
        p.memory(source+4*21, 4, 0)
        self.assertTrue(dsp.framer.tx[1])
        p.execute(training=(0x9330, False))
        regs = FramerRegisters(p)
        self.assertFalse(regs.tx[1])
        self.assertTrue(regs.rx[1])
        p.execute(training=(0x9330, False))
        p.memory(queue+4, 4, 65)
        with self.assertRaisesRegex(RuntimeError, "DMA"):
            FramerRegisters(p)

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

    def measured_upstream(self):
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
        return dsp, snr

    def test_native_snr_margin_and_fine_gains(self):
        import bitloading
        dsp, snr = self.measured_upstream()
        self.assertAlmostEqual(snr[7], 30, delta=0.03)
        self.assertIsNone(snr[30])
        self.assertEqual(dsp.allocate(snr, 6, 12, 7, True), (138, 23, 122))
        rows, margin = dsp.fit_upstream(120, 6, 12, 7, True)
        self.assertEqual(margin, 6)
        self.assertEqual(sum(row.bits for row in rows), 120+16)
        self.assertEqual(rows[29:], (bitloading.Entry(0),)*2)
        self.assertGreater(len({row.gain for row in rows if row.bits}), 1)
        self.assertEqual(bitloading.encode("c", rows), dsp.bg)

    def test_dsp_rate_scan_and_final_frames(self):
        from gdmt_messages import RateOption, bits_to_bytes, check_crc, select_pattern
        dsp, _ = self.measured_upstream()
        # The first offer is too large. The second requires 104 payload bits.
        offers = [RateOption(bf=(0,)*7+(k, 0, 0)) for k in (28, 12, 8, 4)]
        rows, margin = dsp.fit_upstream(None, 6, 12, 7, True, offers=offers)
        self.assertEqual(dsp.up_option, 2)
        self.assertEqual(sum(row.bits for row in rows), 104+16)
        msg, bits = dsp.final_messages(select_pattern(1))
        self.assertEqual((msg["margin"], msg["bmax"]), (margin, 138))
        self.assertEqual(len(bits), 73*8)
        check_crc(bits[:48], "C-MSG2")
        self.assertEqual(bits_to_bytes(check_crc(bits[48:72], "C-RATES2")), b"\x12")
        self.assertEqual(bits_to_bytes(check_crc(bits[72:], "C-B&G")), dsp.bg)

    def test_rbg_independent_pilot_and_backup_crc(self):
        import bitloading
        from dmt import synthesize, with_prefix
        from gdmt_init import Equalizer, byte_bins, r_byte
        from gdmt_messages import (MessageError, R_MSG_CARRIERS, bits_to_bytes,
                                   bytes_to_bits, with_crc)
        from .training import Training

        dsp = Training(self.probe, native_rbg=True)
        table = tuple(bitloading.Entry(0, 483) if k == 64 else
                      bitloading.Entry(8, 528) if k > 32 else bitloading.Entry(0)
                      for k in range(1, 256))
        frame = bits_to_bytes(with_crc(bytes_to_bits(bitloading.encode("r", table))))
        ref = byte_bins(0, R_MSG_CARRIERS)
        eq = Equalizer({k: v/64 for k, v in ref.items()}, ref, ref)
        symbols = [r_byte(v) for v in frame]
        self.assertEqual(dsp.receive_rbg(eq, symbols), table)
        self.assertEqual((dsp.rbg_pilot, dsp.rbg_sync), (483, 528))
        factors = dsp.mapper_factors(table)
        self.assertAlmostEqual(factors[33], 1, delta=0.001)
        self.assertNotIn(64, factors)
        self.probe.memory(0x80019800+2*33, 2, 0)
        self.assertEqual(dsp.mapper_factors(table)[33], 0)

        # Damage only the primary carrier bank, then both, leaving R-CRC5 intact.
        bins = byte_bins(frame[75], R_MSG_CARRIERS)
        bins[10] = -bins[10]
        symbols[75] = with_prefix(synthesize(bins, 1/64))
        self.assertEqual(dsp.receive_rbg(eq, symbols), table)
        symbols[75] = r_byte(frame[75] ^ 1)
        with self.assertRaisesRegex(MessageError, "R-CRC5 rejected"):
            dsp.receive_rbg(eq, symbols)
        self.assertEqual(dsp.rbg_status, 3)

    def transition_fixture(self, pilot=483):
        import bitloading
        from gdmt_init import Equalizer
        from gdmt_training import r_reverb_bins
        from .dsp_probe import PORT
        from .training import Training

        dsp = Training(self.probe, native_rbg=True)
        self.probe.memory(PORT+72, 4, 0x80018800)
        self.probe.memory(0x8001907e, 2, pilot << 4)
        dsp.prepare_transition([bitloading.Entry(8, 512) if 7 <= k <= 29 else bitloading.Entry(0)
                                for k in range(1, 32)])
        ref = r_reverb_bins()
        eq = Equalizer({k: v/64 for k, v in ref.items()}, ref, ref)
        return dsp, eq

    def test_showtime_transition(self):
        from gdmt_init import down_signal, up_signal
        dsp, eq = self.transition_fixture()
        self.assertEqual(list(dsp.final_segue(4)), [down_signal("segue", 4, low=24)]*10)
        dsp.begin_data()
        self.assertEqual(dsp.data_control, (4, 4813*483 >> 9))
        self.assertEqual(dsp.board[0xc3], 4540 << 4)
        self.assertEqual(dsp.pilot_amplitude, 4540 / 4813)
        self.assertNotIn(0x27, dsp.board)
        self.assertEqual(dsp.transition_rx("RSEGUE5A", eq, up_signal("reverb")), 0)
        self.assertEqual(dsp.transition_rx("RSEGUE5A", eq, up_signal("segue")), 1)
        for _ in range(9):
            self.assertEqual(dsp.transition_rx("RSEGUE5B", eq, up_signal("segue")), 0)
        self.assertFalse(dsp.online)
        dsp.transition_rx("SHOWTIME", eq, up_signal("reverb"))
        self.assertTrue(dsp.online)
        self.assertEqual(dsp.board[0x27], 1)

    def test_dsp_pilot_register(self):
        dsp, _ = self.transition_fixture(pilot=512)
        dsp.begin_data()
        self.assertEqual(dsp.pilot_amplitude, 1)
        dsp.board[0xc3] = 2400 << 4
        self.assertEqual(dsp.pilot_amplitude, 2400 / 4813)

    def test_short_segue_rejected(self):
        from gdmt_init import up_signal
        dsp, eq = self.transition_fixture()
        self.assertEqual(dsp.transition_rx("RSEGUE5A", eq, up_signal("segue")), 1)
        self.assertEqual(dsp.transition_rx("RSEGUE5B", eq, up_signal("segue")), 0)
        self.assertEqual(dsp.transition_rx("RSEGUE5B", eq, up_signal("reverb")), 3)
        self.assertFalse(dsp.online)

    def test_silence_is_not_segue(self):
        from dmt import SYMBOL
        dsp, eq = self.transition_fixture()
        self.assertEqual(dsp.transition_rx("RSEGUE5A", eq, [0.0]*SYMBOL), 3)
        self.assertFalse(dsp.online)

    def test_continuous_showtime(self):
        from gdmt_init import up_signal
        from gdmt_training import r_reverb_bins
        dsp, eq = self.transition_fixture()
        dsp.begin_data()
        for sf in range(2):
            for i in range(68):
                if sf or i:
                    dsp.clock_tx()
                points = dsp.data_rx(eq, up_signal("reverb"))
                self.assertEqual(points, {k: r_reverb_bins()[k] for k in dsp.tones})
            dsp.clock_tx(sync=True)
            dsp.data_rx(eq, up_signal("reverb"), sync=True)
            self.assertEqual(dsp.tx_symbols, (sf+1)*69)
            self.assertEqual(dsp.rx_symbols, dsp.tx_symbols)
            self.assertEqual(self.probe.memory(0x8001500c), sf+1)
            self.assertEqual(self.probe.memory(0x8001540c), sf+1)
        # Prove the decoder consumes the firmware output, including FEQ changes.
        self.probe.memory(0x8001a200+7*8, 4, 8192 << 16)
        points = dsp.data_rx(eq, up_signal("reverb"))
        self.assertEqual(points[7], r_reverb_bins()[7]/2)
        with self.assertRaisesRegex(RuntimeError, "TX sync phase"):
            dsp.clock_tx(sync=True)
