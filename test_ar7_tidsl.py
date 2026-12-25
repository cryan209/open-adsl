import os
from pathlib import Path
import struct
from types import SimpleNamespace
import unittest

from tools.ar7.activation import overlay_requests, run
from tools.ar7.line import CapabilityPeer, PostSilencePeer, UpstreamMonitor, canceller_load, fft_bank, pcm_block, phase_block, replay, tx_buffer, tx_copy_samples, tx_tone_bins, waveform
from tools.ar7.mailbox import Mailbox, activation_writes, inspect
from tools.ar7.overlay import (afe_config_readback, after_first_fetch, complete, continuous,
                               dispatch_targets, mailbox_replies,
                               quiet_frames, request, sample_probe, word, DMA_ARMED, MATCHING_POINTERS)
from tools.ar7.reset import CPU
from tools.ar7.tidsl import parse


def fixture(entries, contents=b"abcd"):
    table = b"".join(struct.pack("<4I", *entry) for entry in entries)
    return struct.pack("<6sHI", b"TIDSL\x01", len(entries), 12 + len(table) + len(contents) + 2) + table + contents + bytes(2)


AGREED = dict(rates=dict(down_kbps=7616, up_kbps=1120, down_option=1, up_option=1),
              c_rates_ra=(SimpleNamespace(down=SimpleNamespace(depth=32, s=1), up=SimpleNamespace(rsi=8, s=1)),))


class TidslTests(unittest.TestCase):
    def test_keeps_overlays_out_of_resident_memory(self):
        image = parse(fixture([(0, 2, 60, 0), (2, 2, 62, 7), (0x80001000, 3, 0xFFFFFFFF, 0)]))
        self.assertEqual(image.read_resident(0, 2), b"ab")
        self.assertEqual(image.read_resident(0x80001000, 3), bytes(3))
        self.assertEqual(image.payload(image.sections[1]), b"cd")
        with self.assertRaisesRegex(ValueError, "unmapped"):
            image.read_resident(2, 2)

    def test_classifies_non_resident_profile(self):
        image = parse(fixture([(0x16040000, 4, 28, 0)]))
        self.assertEqual(image.sections[0].kind, "profile")

    def test_rejects_truncated_and_out_of_range(self):
        good = fixture([(0, 4, 28, 0)])
        with self.assertRaisesRegex(ValueError, "length"):
            parse(good[:-1])
        for bad_offset in (12, 29):
            with self.subTest(offset=bad_offset), self.assertRaisesRegex(ValueError, "outside image"):
                parse(fixture([(0, 4, bad_offset, 0)]))


class ResetTests(unittest.TestCase):
    def test_overlay_window_does_not_invent_padding(self):
        words = struct.pack("<3I", 0x0080102A, 0x0080006A, 0xFFFFFFFF)
        cpu = CPU(parse(fixture([(0, len(words), 28, 0)], words)))
        cpu.overlay_window = (0, 8, words[4:8])
        self.assertEqual(cpu.program(0, 4), words[4:8])
        self.assertEqual(cpu.guest_byte(0), words[4])
        with self.assertRaisesRegex(ValueError, "unknown overlay backing"):
            cpu.program(4, 4)
        with self.assertRaisesRegex(ValueError, "unknown overlay backing"):
            cpu.guest_byte(4)
        self.assertEqual(cpu.program(8, 4), words[8:12])

    def test_nrp_save_is_independent_of_irp(self):
        data = struct.pack("<2I", 0x038C03A2, 0x019C03E2)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[1][3] = 0x11004
        cpu.irp = 0xF9B8
        cpu.step()
        self.assertEqual((cpu.nrp, cpu.irp), (0x11004, 0xF9B8))
        cpu.reg[1][3] = None
        cpu.step()
        self.assertEqual(cpu.reg[1][3], 0x11004)

    def test_register_indexed_load_reads_before_increment(self):
        data = struct.pack("<II", 0x073C7E66, 0x00006000)  # LDW .D1T2 *A15++[A3],B14; NOP 4
        cpu = CPU(parse(fixture([(0, 8, 44, 0), (0x80000100, 16, 0xFFFFFFFF, 0)], data)))
        cpu.reg[0][15] = 0x80000100
        cpu.reg[0][3] = 3
        cpu.ram_bytes[0x80000100] = 0x5A
        cpu.step()
        self.assertEqual(cpu.reg[0][15], 0x8000010C)
        self.assertIsNone(cpu.reg[1][14])
        cpu.step()
        self.assertEqual(cpu.reg[1][14], 0x5A)

    def test_training_energy_accumulator(self):
        data = struct.pack("<3I", *([0x0210D438] * 3))
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][4:6] = [0xffffffff, 1]
        cpu.reg[1][6] = 1
        cpu.step()
        self.assertEqual(cpu.reg[0][4:6], [0, 2])
        cpu.reg[1][6] = 0xffffffff
        cpu.step()
        self.assertEqual(cpu.reg[0][4:6], [0xffffffff, 1])
        cpu.reg[1][6] = None
        cpu.step()
        self.assertEqual(cpu.reg[0][4:6], [None, None])

    def test_training_unsigned_pairs_and_byte_decrement(self):
        words = (0x02106538, 0x00006920, 0x000039C0, 0x0108A578)
        data = struct.pack("<4I", *words)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][0:6] = [0, 0x80, 1, 0xffffffff, 2, 0xffffffff]
        cpu.step()
        self.assertEqual(cpu.reg[0][4:6], [1, 0])
        cpu.step()
        self.assertEqual(cpu.reg[0][:2], [0, 0x10])
        cpu.step()
        self.assertEqual(cpu.reg[0][0], 0xffffffff)
        cpu.reg[0][5] = 0xffffffff
        cpu.step()
        self.assertEqual(cpu.reg[0][2:4], [0, 1])

    def test_training_high_product_pair_shift_and_borrow(self):
        words = (0x020C6080, 0x04202C22, 0x023CD5FA)
        data = struct.pack("<3I", *words)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][3] = 0xfffe0001
        cpu.reg[1][8:10] = [0x80000000, 0x80]
        cpu.reg[1][6], cpu.reg[0][15] = 0, 1
        cpu.step()
        cpu.step()
        self.assertEqual(cpu.reg[0][4], 4)
        self.assertEqual(cpu.reg[1][8:10], [0, 1])
        cpu.step()
        self.assertEqual(cpu.reg[1][4:6], [0xffffffff, 0xff])

    def test_training_coefficient_packet_reads_committed_bank(self):
        data = struct.pack("<II", 0x02903665, 0)
        for addr in (0x02030100, 0x02031100):
            cpu = CPU(parse(fixture([(0x220, len(data), 28, 0)], data)), probe_308c=0)
            cpu.pc = 0x220
            cpu.reg[0][4] = addr
            with self.assertRaisesRegex(ValueError, "no guest-written"):
                cpu.step()
            cpu.mmio.extend([(0, addr, 1), (4, addr, 0xfeaa0000)])
            cpu.step()
            self.assertEqual(cpu.loads[-1][-1], 0xfeaa0000)

    def test_training_high_half_signedness(self):
        for op, expected in ((0x180, -65535), (0x280, -65535), (0x380, 65535**2),
                             (0x780, 65535 * 3)):
            data = struct.pack("<II", 0x0198c000 | op, 0)
            cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
            cpu.reg[0][6] = 0xffff0003
            cpu.step()
            cpu.step()
            self.assertEqual(cpu.reg[0][3], expected & 0xffffffff)

    def test_fft_arithmetic_keeps_40_bit_sign_and_preserves_unknown(self):
        words = (0x052D4478, 0x0529ED20, 0x03B0007A, 0x00040362)
        data = struct.pack("<4I", *words)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][10], cpu.reg[0][11] = 0x80000000, 0xFFFFFFFF
        cpu.step()
        self.assertEqual(cpu.reg[0][10:12], [0x7FFFFFFF, 0xFF])
        cpu.step()
        self.assertEqual(cpu.reg[0][10:12], [0xFFFEFFFF, 0xFF])
        cpu.reg[1][0], cpu.reg[1][7] = 5, 22
        cpu.step()
        self.assertIsNone(cpu.reg[1][7])
        with self.assertRaisesRegex(ValueError, "unknown register B1"):
            cpu.step()

    def test_mpysu_immediate_sign_and_delay(self):
        # MPYSU .M1 -2,A0,A1 sees the unsigned low half of A0.
        data = struct.pack("<II", 0x0083CF00, 0)
        cpu = CPU(parse(fixture([(0, 8, 28, 0)], data)))
        cpu.reg[0][0] = 0x8001FFFE
        cpu.step()
        self.assertIsNone(cpu.reg[0][1])
        cpu.step()
        self.assertEqual(cpu.reg[0][1], (-2 * 65534) & 0xffffffff)

    def test_mpylhu_uses_unsigned_opposite_halves_with_m_unit_delay(self):
        data = struct.pack("<II", 0x021CCB82, 0)  # MPYLHU .M2 B6,B7,B4
        cpu = CPU(parse(fixture([(0, 8, 28, 0)], data)))
        cpu.reg[1][6], cpu.reg[1][7] = 0x1234FFFF, 0xFFFF5678
        cpu.step()
        self.assertIsNone(cpu.reg[1][4])
        cpu.step()
        self.assertEqual(cpu.reg[1][4], 0xFFFE0001)

    def test_cl_profile_dma_descriptor_is_logged_without_transferring(self):
        data = struct.pack("<I", 0x01900274)  # STW .D1T1 A3,*+A4(0)
        cpu = CPU(parse(fixture([(0, 4, 28, 0)], data)), trace_mmio=True)
        cpu.reg[0][3], cpu.reg[0][4] = 0x160412E8, 0x02000580
        cpu.step()
        self.assertEqual(cpu.mmio, [(0, 0x02000580, 0x160412E8)])
        self.assertFalse(cpu.ram_bytes)

    def test_mpylh_and_sat_reached_by_acquisition(self):
        data = struct.pack("<III", 0x0414A880, 0, 0x02100818)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][5] = 0xfffd0007
        cpu.step()
        self.assertIsNone(cpu.reg[0][8])
        cpu.step()
        self.assertEqual(cpu.reg[0][8], (-3 * 7) & 0xffffffff)
        cpu.reg[0][4], cpu.reg[0][5] = 0xfffffffd, 0xff
        cpu.step()
        self.assertEqual(cpu.reg[0][4], 0xfffffffd)

    def test_smpy_saturation_updates_register_before_csr(self):
        data = struct.pack("<III", 0x00101D00, 0, 0)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][0], cpu.reg[1][4] = 0x18000, 0x28000
        cpu.step()
        self.assertEqual((cpu.reg[0][0], cpu.csr), (0x18000, 0))
        cpu.step()
        self.assertEqual((cpu.reg[0][0], cpu.csr), (0x7fffffff, 0))
        cpu.step()
        self.assertEqual(cpu.csr, 0x200)

    def test_sshl_cross_path_clips_and_sets_sat_after_one_slot(self):
        data = struct.pack("<II", 0x021098E2, 0)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][4], cpu.reg[1][4] = 0xc0000000, 2
        cpu.step()
        self.assertEqual((cpu.reg[1][4], cpu.csr), (0x80000000, 0))
        cpu.step()
        self.assertEqual(cpu.csr, 0x200)

    def test_phase_continuous_sample_blocks(self):
        wave = waveform("c-tones", 2208000, 12000)
        self.assertEqual((len(wave), wave[0]), (512, 12000))
        self.assertEqual(pcm_block(wave, 1, onset=2), (0,) * 544)
        first = pcm_block(wave, 2, onset=2)
        second = pcm_block(wave, 3, onset=2)
        self.assertEqual(first[512:], wave[:32])
        self.assertEqual(second[:16], wave[32:48])
        self.assertNotEqual(second[:16], wave[:16])

    def test_galf_phase_change_uses_sample_offset_across_banks(self):
        rate = 2208000
        samples = (100,) * 544
        self.assertEqual(phase_block(samples, 19, "galf", 20, rate), samples)
        self.assertEqual(phase_block(samples, 20, "galf", 20, rate), (-100,) * 544)
        # Both the first and second GALF bits leave phase negative.
        self.assertEqual(phase_block(samples, 27, "galf", 20, rate), (-100,) * 544)
        # At the eighth bit the phase flips back, inside a DMA bank.
        self.assertEqual(phase_block(samples, 72, "galf", 20, rate),
                         (-100,) * 384 + (100,) * 160)
        self.assertEqual(phase_block(samples, 20, "drop", 20, rate), (0,) * 544)

    def test_tx_tap_requires_the_original_store_in_the_output_window(self):
        trace = [(0x4ec, 0, "STH [8000cc34]=0000fffe"),
                 (0x4ec, 0, "STH [8000ce54]=00007fff"),
                 (0x4e8, 0, "STH [8000cc36]=00007fff"),
                 (0x4ec, 0, "STH [8000cd44]=00000000")]
        self.assertEqual(tx_copy_samples(trace), (-2, 0))

    def test_tx_buffer_sees_what_replaced_silence(self):
        """The firmware trains its echo canceller with impulses stored after the copy."""
        ram = {0x8000CC34 + i: 0 for i in range(4)}
        cpu = SimpleNamespace(trace=[(0x4ec, 0, "STH [8000cc34]=00000000"), (0x4ec, 0, "STH [8000cc36]=00000000")],
                              guest_byte=ram.__getitem__)
        self.assertEqual(tx_buffer(cpu), (0, 0))
        ram[0x8000CC34], ram[0x8000CC35] = 0xFF, 0x7F
        self.assertEqual(tx_buffer(cpu), (32767, 0))
        cpu.trace[1] = (0x4ec, 0, "STH [8000cc36]=00000005")
        self.assertEqual(tx_buffer(cpu), (0, 5))
        cpu.trace.clear()
        self.assertEqual(tx_buffer(cpu), ())

    def test_canceller_load(self):
        ram = dict(enumerate(b"\x01\x00\xfe\xff", 0x8000C654))
        cpu = SimpleNamespace(guest_byte=ram.__getitem__)
        writes = [(0, 0x02000540, 0x8000C654), (0, 0x02000544, 0x02030400), (0, 0x02000548, 0x80200004)]
        self.assertEqual(canceller_load(cpu, writes), (1, -2))
        self.assertIsNone(canceller_load(cpu, writes[:2]))
        writes[1] = (0, 0x02000544, 0x0001B000)
        self.assertIsNone(canceller_load(cpu, writes))

    def test_tx_carrier_rank_is_independent_of_polarity(self):
        from math import cos, tau
        bins = (9, 17, 25)
        samples = tuple(round(1000 * sum(cos(tau * k * i / 128) for k in bins))
                        for i in range(128))
        self.assertEqual(tx_tone_bins(samples), bins)
        self.assertEqual(tx_tone_bins(tuple(-v for v in samples)), bins)
        self.assertEqual(tx_tone_bins((0,) * 128), ())

    def test_subah_scales_linear_and_circular_offsets(self):
        for operation, src2, base, mode, expected in (
                (0x35, 0, 1600, 0, 1598),
                (0x37, 4, 0x80000100, 1 | (3 << 16), 0x8000010e)):
            instruction = (src2 << 18) | (3 << 13) | (operation << 7) | 0x40
            data = struct.pack("<I", instruction)
            cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
            cpu.reg[0][src2], cpu.reg[0][3], cpu.amr = base, 1, mode
            if operation == 0x37:
                cpu.reg[0][src2] += 4
            cpu.step()
            self.assertEqual(cpu.reg[0][0], expected)

    def test_upstream_monitor_classifies_silence_before_flags(self):
        from ghs import Signal
        from ghs_pcm import Transmitter
        monitor = UpstreamMonitor()
        tx = Transmitter("r")
        for frame in range(28 + 128 + 8):
            signal = Signal.SILENCE if frame < 28 else Signal.R_FLAG
            block = tuple(round(x * 4096) for x in tx.emit(signal)[::2])
            monitor.observe(frame + 1, block)
        self.assertEqual(monitor.events[0], (8, Signal.SILENCE.value))
        self.assertIn(Signal.R_FLAG.value, [signal for _, signal in monitor.events])
        monitor.observe(165, ())
        self.assertIsNone(monitor.latest)

    def test_post_silence_peer_only_responds_after_the_correct_signal(self):
        from ghs import Signal
        duplex = PostSilencePeer("duplex")
        for frame, signal in enumerate((Signal.R_TONE, Signal.SILENCE, Signal.R_TONE, Signal.R_FLAG)):
            duplex.observe(frame + 1, signal)
        self.assertEqual(duplex.events, [(4, "C-GALF1"), (5, "C-FLAG1")])
        half = PostSilencePeer("half-duplex")
        for frame, signal in enumerate((Signal.R_FLAG, Signal.SILENCE, Signal.R_TONE, Signal.R_FLAG)):
            half.observe(frame + 1, signal)
        self.assertEqual(half.events, [(5, "silence")])

    def test_subaw_immediate_uses_word_stride(self):
        data = struct.pack("<I", 0x018d1dc0)  # SUBAW .D1 A3,8,A3
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][3] = 0x80001000
        cpu.step()
        self.assertEqual(cpu.reg[0][3], 0x80000fe0)

    def test_fft_bank_keeps_downstream_carriers_in_their_signed_pairs(self):
        wave = waveform("c-tones", 2208000, 12000)
        positive = fft_bank(wave)
        negative = fft_bank(tuple(-x for x in wave))
        self.assertEqual(len(positive), 544)
        for carrier in (40, 56, 64):
            self.assertEqual(positive[2*carrier:2*carrier+2], (8000, 0))
            self.assertEqual(negative[2*carrier:2*carrier+2], (-8000, 0))
        self.assertEqual(fft_bank(waveform("offset", 2208000, 12000))[80:82], (0, 0))

    def test_delaying_c_flag_keeps_galf_modulation_until_the_switch(self):
        from ghs import Signal
        peer = PostSilencePeer("duplex", 8)
        peer.observe(0, Signal.SILENCE)
        peer.observe(1, Signal.R_TONE)
        peer.observe(3, Signal.R_FLAG)
        self.assertEqual(peer.events, [(2, "C-GALF1"), (12, "C-FLAG1")])
        self.assertEqual(peer.emit((100,) * 512, 5, 2208000), (-100,) * 512)
        self.assertEqual(peer.emit((100,) * 512, 11, 2208000), (100,) * 512)

    def test_native_showtime_arithmetic(self):
        for opcode, left, right, result in (
                (0x460, 0x12340000, 0x12340001, 0x0000ffff),
                (0xae0, (4 << 5) | 24, 0x0fe00000, 0xfe),
                (0xbe0, (4 << 5) | 24, 0x0fe00000, 0xfffffffe),
                (0xfe0, (4 << 5) | 11, 0xffffffff, 0xfffff00f),
                (0xee0, (4 << 5) | 11, 0, 0x00000ff0),
                (0xdd8, None, 0x12345678, 0xedcba987)):
            with self.subTest(opcode=opcode):
                src = 1 if left is not None else 31
                data = struct.pack("<I", (2 << 18) | (src << 13) | opcode)
                cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
                cpu.reg[0][1:3] = [left, right]
                cpu.step()
                self.assertEqual(cpu.reg[0][0], result)

    def test_showtime_superframe_100_register_readback(self):
        for addr, pc in ((0x02090140, 0x1b2e0), (0x02090340, 0x1b2f8)):
            with self.subTest(addr=addr):
                cpu = CPU(parse(fixture([(0, 4, 28, 0)])), probe_308c=0)
                cpu.pc = pc
                cpu.reg[1][4] = addr
                load = 0x029002e6  # LDW *B4,B5
                with self.assertRaisesRegex(ValueError, "no guest-written value"):
                    cpu.word(load)
                cpu.mmio.extend([(0xe090, addr, 0x0380c1c8), (pc - 4, addr, 0x0381c1c8)])
                cpu.word(load)
                self.assertEqual(cpu.probe_reads[-1], (pc, addr, 0x0381c1c8))
                with self.assertRaisesRegex(ValueError, "unmodeled read"):
                    cpu.word(load)

    def test_showtime_delay_and_dma(self):
        from types import SimpleNamespace
        from gdmt_init import Profile
        from tools.ar7.line import Showtime
        central = SimpleNamespace(profile=Profile(), final=None, stm=False, mode=3, **AGREED)
        bench = Showtime(central, 4)
        cpu = SimpleNamespace(irq_status={}, sparse_ram={}, ram_bytes={}, guest_byte=lambda addr: 0, mmio=[])
        self.assertEqual(bench.input(cpu, (1,)), (1,))
        central.final = "C-SHOWTIME"
        rx = [(0, 0x02090180, 0x8000e951), (0, 0x02090184, 0x800000ee)]
        tx = [(0, 0x02090080, 0x8000e901), (0, 0x02090084, 0x80000023)]
        for i in range(1, 80):
            self.assertEqual(bench.input(cpu, (i + 1,)), (i,))
            writes = [] if i in (1, 70) else rx
            if 11 <= i < 79:
                writes = writes + tx
            bench.service(cpu, writes, 115 if i <= 10 else 116)
        self.assertEqual((bench.rx_frames, bench.tx_frames), (77, 68))
        self.assertEqual(set(cpu.ram_bytes), set(range(0x8000e901, 0x8000e924)))
        with self.assertRaisesRegex(ValueError, "lost Showtime"):
            bench.service(cpu, [], 117)
        with self.assertRaisesRegex(ValueError, "descriptor"):
            bench.service(cpu, tx[1:], 116)
        bench.input(cpu, (81,))
        with self.assertRaisesRegex(ValueError, "cadence"):
            bench.service(cpu, [], 116)

    def test_showtime_blocks_follow_the_agreed_rates(self):
        from types import SimpleNamespace
        from gdmt_init import Latency, Profile
        from tools.ar7.line import Showtime
        central = SimpleNamespace(profile=Profile(), final="C-SHOWTIME", stm=False, mode=3,
                                  rates=dict(down_kbps=1568, up_kbps=320, down_option=2, up_option=2),
                                  c_rates_ra=(None, SimpleNamespace(down=Latency(rsi=4, s=2, depth=16),
                                                                    up=Latency(rsi=8, depth=8))))
        bench = Showtime(central, 4)
        bench.previous = (0,)
        cpu = SimpleNamespace(irq_status={}, sparse_ram={}, ram_bytes={}, guest_byte=lambda addr: 0, mmio=[])
        bench.input(cpu, (1,))
        self.assertEqual((bench.down_bytes, bench.up_bytes, bench.depth), (49, 10, 32))
        self.assertIn(0x8000eba9 + 10, cpu.sparse_ram)
        bench.symbols, bench.rx_frames = 2, 0
        bench.service(cpu, [(0, 0x02090180, 0x8000e951), (0, 0x02090184, 0x80000031)], 115)
        self.assertEqual(bench.rx_frames, 1)
        with self.assertRaisesRegex(ValueError, "descriptor"):
            bench.service(cpu, [(0, 0x02090180, 0x8000e951), (0, 0x02090184, 0x800000ee)], 115)

    def test_noise_leaves_the_requested_snr(self):
        from math import log10
        from dmt import python_fft
        from gdmt_init import c_medley
        from tools.ar7.line import Noise, TrainingPeer
        from ghs_negotiation import AnnexA
        peer = TrainingPeer(AnnexA.R_ACK1 | AnnexA.ATM)
        clean = tuple(round(16000 * x) for x in c_medley(0, 6)[-512:])  # A lossless loop cuts back 12 dB.
        signal = sum(abs(python_fft(clean)[k]) ** 2 for k in range(70, 250)) / 180
        noise = Noise(down_db=30, up_db=30)
        errors = [b - a for i in range(8) for a, b in zip(clean, noise.down(clean, i, clip=False))]
        power = sum(x * x for x in errors) / 8      # Per bin: N sigma^2.
        self.assertAlmostEqual(10 * log10(signal / power), 30, delta=0.4)
        self.assertEqual(noise.down(clean, 5), noise.down(clean, 5))
        self.assertNotEqual(noise.down(clean, 5), noise.down(clean, 6))
        self.assertNotEqual(noise.down(clean, 5), Noise(30, seed=2).down(clean, 5))
        self.assertEqual(max(noise.down((32767,) * 512, 0)), 32767)
        self.assertEqual(Noise().down(clean, 5), clean)
        self.assertEqual((Noise().sigma_up(), peer.up.noise), (0.0, 0))

    def test_showtime_numbered_downstream(self):
        from types import SimpleNamespace
        import atm
        from gdmt_init import Profile, traffic
        from tools.ar7.line import Showtime
        bench = Showtime(SimpleNamespace(profile=Profile()), 4)
        bench.down_bytes, bench.depth = 238, 32
        source, cells = atm.CellSource(lead_in=8), traffic(35, None)
        for i in range(1, 101):
            bench.rx_frames = i
            bench.receive(bytes(238) if i <= 32 else bench.take(source, cells, 238))
        self.assertGreater(bench.report()["cells"], 100)
        self.assertEqual(bench.report()["cell_state"], "SYNC")
        self.assertEqual((bench.damaged, bench.errors), (0, 0))
        block = bytearray(bench.take(source, cells, 238))
        block[20] ^= 1
        bench.receive(block)
        self.assertEqual(bench.errors, 1)

    def test_showtime_fft_headroom_and_initial_scrambler(self):
        from gdmt_data import Scrambler
        from ghs_negotiation import AnnexA
        from tools.ar7.line import TrainingPeer
        peer = TrainingPeer(AnnexA.R_ACK1 | AnnexA.ATM)
        peer.central.cp_tx = True
        peer.central.final = "C-SHOWTIME"
        peer.tx = iter([((0.0,) * 32 + (3.0,) + (0.0,) * 511, None)])
        self.assertEqual(fft_bank(peer.emit(wide_showtime_pcm=True))[:2], (375, 0))
        descrambler = Scrambler(descramble=True)
        descrambler.state = peer.central.profile.ar7_up_descrambler_state
        self.assertEqual(descrambler(bytes.fromhex("000042")), bytes(3))

    def test_host_empties_the_reply_ring_and_tracks_atm_sync(self):
        from types import SimpleNamespace
        from tools.ar7.mailbox import Host
        box = Mailbox(0x80010000, 0x80011000, 0x80012000, 0x80012020, 0x80012040)
        ram = {box.control + 8: 6, box.control + 12: 6}
        cpu = SimpleNamespace(ram_bytes=ram, guest_byte=ram.get)
        host = Host(box)

        def post(*message):
            slot = ram[box.control + 12]
            ram.update({box.response_ring + 4 * slot + i: b for i, b in enumerate(message)})
            ram[box.control + 12] = (slot + 1) & 7

        self.assertEqual(host.poll(cpu), [])
        post(0x13, 0, 0, 0)
        post(3, 0, 0, 0)
        post(0x12, 0, 0, 0)  # wraps to slot 0
        self.assertEqual([m[0] for m in host.poll(cpu)], [0x13, 3, 0x12])
        self.assertEqual((ram[box.control + 8], host.connected), (1, True))
        self.assertEqual(host.poll(cpu), [])
        for code, connected in ((0x0D, True), (0x13, False), (0x12, True), (3, False), (0x12, True), (0, False)):
            post(code, 0, 0, 0)
            host.poll(cpu)
            self.assertEqual(host.connected, connected, code)
        ram[box.control + 12] = None
        with self.assertRaisesRegex(ValueError, "indices"):
            host.poll(cpu)

    def test_showtime_tc_state_follows_delivered_cells(self):
        from types import SimpleNamespace
        import atm
        from gdmt_init import Profile, traffic
        from tools.ar7.atm_tc import STATE as TC_STATE
        from tools.ar7.line import Showtime
        central = SimpleNamespace(profile=Profile(), final="C-SHOWTIME", stm=False, mode=3, **AGREED)
        bench = Showtime(central, 4)
        bench.previous = (0,)
        source, cells = atm.CellSource(lead_in=8), traffic(35, None)
        ram = {}
        cpu = SimpleNamespace(irq_status={}, sparse_ram={}, ram_bytes=ram, guest_byte=ram.get, mmio=[])
        rx = [(0, 0x02090180, 0x8000e951), (0, 0x02090184, 0x800000ee)]
        states = []

        def symbol(data):
            bench.input(cpu, (0,))
            states.append(cpu.irq_status[TC_STATE])
            ram.update((0x8000e951 + i, b) for i, b in enumerate(data))
            bench.symbols, bench.rx_frames, bench.tx_frames = 2, 0, 0  # cadence is tested elsewhere
            bench.service(cpu, rx, 115)
        for _ in range(12):
            symbol(bench.take(source, cells, 238))
        self.assertEqual((states[0], states[-1]), (0, 2))
        self.assertEqual(states, sorted(states))
        for _ in range(12):
            symbol(b"\x01" * 238)
        self.assertNotEqual(states[-1], 2)

    def test_atm_counts_clear_when_selected(self):
        from types import SimpleNamespace
        import atm
        from gdmt_init import traffic
        from tools.ar7.atm_tc import DOWN_COUNT, UP_COUNT, AtmTc
        source, cells = atm.CellSource(lead_in=2), traffic(36, None)
        tc = AtmTc(source)
        cpu = SimpleNamespace(irq_status={}, mmio=[(0, 0x02090150, 1)])
        tc.attach(cpu)
        up, down = cpu.irq_status[UP_COUNT], cpu.irq_status[DOWN_COUNT]
        with self.assertRaisesRegex(ValueError, "before a select"):
            down(cpu)  # Earlier history belongs to training.
        for _ in range(3):
            source.submit(*next(cells))
        source.take(5 * atm.CELL)
        cpu.mmio.append((0, 0x02090050, 1))
        self.assertEqual((up(cpu), up(cpu)), (3, 3))
        cpu.mmio.append((0, 0x02090054, 1))
        self.assertEqual(up(cpu), 2)
        cpu.mmio.append((0, 0x02090050, 1))
        self.assertEqual(up(cpu), 0)

        far = atm.CellSource(lead_in=8)
        for _ in range(4):
            far.submit(*next(cells))
        line = bytearray(far.take(12 * atm.CELL))
        line[9 * atm.CELL] ^= 1
        tc.delineator.push(line)
        idle = tc.delineator.idle
        cpu.mmio += [(0, a, 1) for a in (0x02090150, 0x02090154)]
        self.assertEqual(down(cpu), idle)
        cpu.mmio.append((0, 0x02090160, 1))
        self.assertEqual(down(cpu), 1)
        cpu.mmio.append((0, 0x02090150, 1))
        self.assertEqual(down(cpu), 0)
        # The good count was cleared unread, as the start-up routine does.
        self.assertEqual(tc.collected["down_good"], 0)
        self.assertEqual(tc.totals()["down_good"], 3)
        self.assertEqual((tc.collected["up_good"], tc.collected["down_bad_hec"]), (3, 1))

    def test_modelled_register_is_read_by_the_guest(self):
        cpu = CPU(parse(fixture([(0, 4, 28, 0)])), irq_status={0x02090148: lambda cpu: len(cpu.mmio) + 41})
        cpu.active_irq = 4
        cpu.mmio.append((0, 0x02090150, 1))
        cpu.reg[1][4] = 0x02090148
        cpu.word(0x029002e6)  # LDW *B4,B5
        self.assertEqual(cpu.loads[-1][-1], 42)

    def test_checkpoint_rebuilds_the_training_peer(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from ghs_negotiation import AnnexA
        from tools.ar7.line import CapabilityPeer, Noise, TrainingPeer, load_checkpoint, save_checkpoint
        noise = Noise(up_db=20)
        peer = CapabilityPeer(8, noise)
        peer.negotiation.selection = AnnexA.R_ACK1 | AnnexA.ATM
        peer.training = live = TrainingPeer(peer.negotiation.selection, noise)
        for i in range(12):
            live.emit()
            live.observe((i,) * 128)
        cpu = SimpleNamespace(trace=[1], probe_reads=[2], fetched={0: 3}, pc=0xF9B8)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "run.ckpt"
            save_checkpoint(path, "key", 12, (cpu, peer, "rest"), (5,))
            self.assertIs(peer.training, live)
            self.assertEqual((cpu.trace, cpu.fetched), ([1], {0: 3}))
            with self.assertRaisesRegex(ValueError, "another image"):
                load_checkpoint(path, "other")
            frame, (saved, restored, rest), held = load_checkpoint(path, "key")
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["run.ckpt"])
        self.assertEqual((frame, rest, held, saved.pc, saved.trace), (12, "rest", (5,), 0xF9B8, []))
        self.assertEqual(restored.training.observed, live.observed)
        self.assertEqual(restored.training.written, live.written)
        for _ in range(3):
            self.assertEqual(restored.training.emit(), live.emit())
        self.assertEqual(restored.training.up.rng.getstate(), live.up.rng.getstate())

    def test_showtime_verification_requires_sync_and_clean_crcs(self):
        from types import SimpleNamespace
        from gdmt_init import Profile
        from tools.ar7.line import Showtime
        stats = dict(cells=80, cell_state="SYNC", hec_errors=0, damaged_cells=0,
                     crc_errors=0, crc_checked=2, uncorrectable=0, sequence_gaps=0,
                     error_history=[0, 0, 0])
        central = SimpleNamespace(profile=Profile(), showtime_exit=None, data=stats,
                                  maintenance=SimpleNamespace(_sync_hits=3))
        bench = Showtime(central, 3)
        bench.symbols = 217
        bench.receiver.user_cells = 500
        bench.receiver.state = "SYNC"
        self.assertEqual(bench.outcome(), "sustained Showtime")
        for key in ("crc_errors", "uncorrectable", "sequence_gaps", "damaged_cells", "hec_errors"):
            stats[key] = 1
            self.assertIn("failed", bench.outcome())
            stats[key] = 0
        # An upstream codeword of several symbols costs the first CRC, and no later one.
        bench.up_span = 4
        self.assertIn("failed", bench.outcome())
        for bad, words, history, verdict in ((1, 0, [0, 1, 1], "sustained Showtime"),
                                             (1, 1, [1, 2, 2], "sustained Showtime"),
                                             (1, 0, [0, 0, 1], "Showtime verification failed"),
                                             (2, 0, [0, 1, 2], "Showtime verification failed")):
            stats.update(crc_errors=bad, uncorrectable=words, error_history=history)
            self.assertEqual(bench.outcome(), verdict)
        bench.up_span = 1
        stats.update(crc_errors=0, uncorrectable=0, error_history=[0, 0, 0])
        central.maintenance._sync_hits = 2
        self.assertIn("failed", bench.outcome())
        central.showtime_exit = (1, "C-SILENT1", "loss")
        self.assertEqual(bench.outcome(), "incomplete Showtime")

    def test_l_unit_register_xor_in_native_crc(self):
        data = struct.pack("<I", 0x00100DF8)  # XOR .L1 A0,A4,A0
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][0], cpu.reg[0][4] = 0xffff, 3
        cpu.step()
        self.assertEqual(cpu.reg[0][0], 0xfffc)

    def test_capability_reply_is_queued_on_a_flag_boundary(self):
        from ghs import Signal, unframe
        from ghs_negotiation import Message, DEFAULT_CAPABILITIES, decode_modes, encode_modes
        peer = CapabilityPeer(0)
        peer.observe(0, Signal.SILENCE)
        peer.observe(1, Signal.R_TONE)
        peer.observe(2, Signal.R_FLAG)
        peer.receive_segment(3, b"invalid", "A")
        self.assertEqual(peer.wire, b"")
        clr = encode_modes(Message.CLR, {"A": DEFAULT_CAPABILITIES})
        peer.receive_segment(3, clr, "A")
        self.assertEqual(peer.wire[:1], b"~")
        self.assertEqual(decode_modes(unframe(bytes(peer.wire[1:])))[0], Message.CL)
        self.assertEqual(set(peer.phase_signs), {-1, 1})

    def test_capability_reply_accepts_native_clr_without_silent_period_bit(self):
        from ghs import Signal, unframe
        from ghs_negotiation import AnnexA, Message, decode_modes
        native = bytes.fromhex("0301b50054535443000080808089d1d1")
        self.assertEqual(decode_modes(native), (Message.CLR, {"A": AnnexA.R_ACK1 | AnnexA.ATM}))
        peer = CapabilityPeer(8)
        peer.observe(0, Signal.SILENCE)
        peer.observe(1, Signal.R_TONE)
        peer.observe(2, Signal.R_FLAG)
        peer.receive_segment(11, native, "A")
        self.assertEqual(decode_modes(unframe(bytes(peer.wire[1:])))[0], Message.CL)
        bad = bytearray(native)
        bad[12] = 0x81  # Voiceband procedure is outside this bench's profile.
        with self.assertRaises(ValueError):
            decode_modes(bad)

    def test_rate_crc_branch_interrupts_multicycle_nop(self):
        data = struct.pack("<I", 0x6000)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.branch = [(0x1a9c4, 3)]
        cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0x1a9c4, 3))

    def test_training_prefix_preserves_symbol_clock(self):
        from tools.ar7.line import TrainingPeer
        from ghs_negotiation import AnnexA
        peer = TrainingPeer(AnnexA.R_ACK1 | AnnexA.ATM)
        peer.central.cp_tx = True
        peer.tx = iter([((0.5,) * 32 + (0.25,) * 512, "prefixed")])
        self.assertEqual(peer.emit(), (4000,) * 512)
        self.assertEqual(peer.down.taken, 544)
        data = tuple(range(128))
        peer.observe(data[-8:] + data)
        self.assertEqual(peer.written, 544)
        samples = peer.up.read(544)
        self.assertEqual(samples[:32], samples[-32:])

    def test_502t_final_ack_and_training_handoff(self):
        from ghs import Signal, unframe
        from gdmt_training import C_QUIET, r_reverb
        peer = CapabilityPeer(8)
        peer.observe(0, Signal.SILENCE)
        peer.observe(1, Signal.R_TONE)
        peer.observe(403, Signal.R_FLAG)
        for frame, payload in ((2011, "0301b50054535443000080808089d1d1"),
                               (3803, "1001"), (5467, "000180808081d1")):
            peer.receive_segment(frame, bytes.fromhex(payload), "A")
        self.assertEqual(unframe(bytes(peer.wire[-9:])), bytes.fromhex("1001"))
        end = peer.changed + 64 * len(peer.wire)
        self.assertEqual(end, 6043)
        peer.observe(end - 1, Signal.SILENCE)
        peer.observe(end, None)
        self.assertIsNone(peer.clear_at)
        peer.observe(end + 1, None, galf=True)
        peer.observe(end + 127, Signal.SILENCE)
        self.assertIsNone(peer.training)
        peer.observe(end + 128, Signal.SILENCE)
        training = peer.training
        quiet = (0,) * 512
        for i in range(C_QUIET):
            self.assertEqual(peer.emit(quiet, end + 128 + i, 2208000), quiet)
            training.observe((0,) * 128)
        self.assertEqual(training.emit(), waveform("pilot", 2208000, 12000))
        self.assertIsNone(training.central.sync)
        upstream = tuple(round(x * 8192) for x in r_reverb()[::4])
        for _ in range(16):
            training.observe(upstream)
            training.emit()
        self.assertIsNotNone(training.central.sync)
        self.assertIn("C-QUIET3A", [label for _, label in training.central.trace])
        with self.assertRaisesRegex(ValueError, "missing native"):
            training.observe(())

    def test_upstream_clr_needs_a_complete_leading_flag_run(self):
        from ghs import Signal, frame
        from ghs_pcm import Transmitter
        clr = bytes.fromhex("0301b50054535443000080808089d1d1")
        tx = Transmitter("r")
        tx.pending.extend(b"~~" + frame(clr))
        complete, late = UpstreamMonitor(), UpstreamMonitor()
        # 64 grid periods per octet. Starting four flags late leaves only
        # one lead flag before the body, insufficient to start a frame.
        periods = (len(tx.pending) + 2) * 64
        for i in range(periods):
            block = tuple(round(x * 4096) for x in tx.emit(Signal.R_FLAG)[::2])
            complete.observe(i + 1, block)
            if i >= 4 * 64:
                late.observe(i + 1, block)
        self.assertEqual([payload for _, payload in complete.segments], [clr.hex()])
        self.assertEqual(late.segments, [])

    def test_monitor_does_not_relabel_transaction_zero_runs_as_startup_tone(self):
        from ghs import Signal
        from ghs_pcm import Transmitter
        monitor = UpstreamMonitor()
        tx = Transmitter("r")
        tx.pending.extend(b"~~" + bytes(4))
        for i in range(6 * 64):
            block = tuple(round(x * 4096) for x in tx.emit(Signal.R_FLAG)[::2])
            monitor.observe(i + 1, block)
        observed = [signal for _, signal in monitor.events]
        self.assertIn(Signal.R_FLAG.value, observed)
        self.assertNotIn(Signal.R_TONE.value, observed)

    def test_norm_counts_only_redundant_sign_bits(self):
        data = struct.pack("<I", 0x02200C7A)  # NORM .L2 B8,B4
        for value, expected in ((0, 31), (0xffffffff, 31), (0xfffffffe, 30),
                                (0x40000000, 0), (0x08000000, 3)):
            cpu = CPU(parse(fixture([(0, 4, 28, 0)], data)))
            cpu.reg[1][8] = value
            cpu.step()
            self.assertEqual(cpu.reg[1][4], expected)

    def test_training_ssub_cross_paths_and_unknown_pipeline_input(self):
        data = struct.pack("<III", 0x04A531F8, 0x008493F8, 0x00A42278)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[0][9], cpu.reg[1][9] = 0x80000000, 1
        cpu.step()
        self.assertEqual(cpu.reg[0][9], 0x80000000)
        cpu.reg[1][4], cpu.reg[0][1] = 8, 3
        cpu.step()
        self.assertEqual(cpu.reg[0][1], 5)
        cpu.reg[0][9] = None
        cpu.step()
        self.assertIsNone(cpu.reg[0][1])

    def test_sadd_signed_sum_and_delayed_sticky_saturation(self):
        data = struct.pack("<III", 0x0314F27A, 0, 0x008003A2)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[1][7], cpu.reg[0][5] = 0xfffffffd, 1
        cpu.step()
        self.assertEqual(cpu.reg[1][6], 0xfffffffe)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[1][7], cpu.reg[0][5], cpu.reg[1][0] = 0x7fffffff, 1, 0
        cpu.step()
        self.assertEqual((cpu.reg[1][6], cpu.csr), (0x7fffffff, 0))
        cpu.step()
        self.assertEqual(cpu.csr, 0x200)
        cpu.step()
        self.assertEqual(cpu.csr, 0)

    def test_restoring_divide_subc(self):
        op = 0x02109978  # SUBC .L1X A4,B4,A4
        data = struct.pack("<I", op)
        for value, expected in ((9, 5), (5, 10), (7, 1)):
            cpu = CPU(parse(fixture([(0, 4, 28, 0)], data)))
            cpu.reg[0][4], cpu.reg[1][4] = value, 7
            cpu.step()
            self.assertEqual(cpu.reg[0][4], expected)

    def test_circular_address_wrap_and_linear_peer(self):
        data = struct.pack("<I", 0x00000000)
        cpu = CPU(parse(fixture([(0, 4, 28, 0)], data)))
        cpu.amr = (4 << 16) | 1  # A4 uses BK0, a 32-byte ring.
        self.assertEqual(cpu.adjust_address(0, 4, 0x104, -8), 0x11C)
        self.assertEqual(cpu.adjust_address(0, 4, 0x11C, 8), 0x104)
        self.assertEqual(cpu.adjust_address(1, 4, 0x11C, 8), 0x124)

    def test_native_branch_waits_five_cycles_and_honors_delay_slots(self):
        words = (0x0080102A, 0x0080006A, 0x00040362, 0x018000AA, 0x00006000,
                 0, 0, 0, 0xFFFFFFFF)
        data = struct.pack("<9I", *words)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        for _ in range(3):
            cpu.step()
        self.assertEqual(cpu.pc, 12)
        self.assertEqual(cpu.reg[1][3], None)
        cpu.step()
        self.assertEqual(cpu.reg[1][3], 1)
        self.assertEqual(cpu.pc, 16)
        cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0x20, 8))
        with self.assertRaisesRegex(ValueError, "reserved predicate"):
            cpu.step()
        self.assertEqual(cpu.pc, 0x20)

    def test_parallel_lanes_use_old_registers_and_one_cycle(self):
        # MVK 2,B4 || ADD .S1X 0,B4,A0
        data = struct.pack("<2I", 0x0200012B, 0x001011A0)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        cpu.reg[1][4] = 17
        cpu.step()
        self.assertEqual((cpu.reg[0][0], cpu.reg[1][4]), (17, 2))
        self.assertEqual((cpu.pc, cpu.cycles), (8, 1))

    def test_unknown_parallel_lane_does_not_commit_other_lanes(self):
        data = struct.pack("<2I", 0x0200012B, 0xFFFFFFFF)
        cpu = CPU(parse(fixture([(0, len(data), 28, 0)], data)))
        with self.assertRaisesRegex(ValueError, "reserved predicate"):
            cpu.step()
        self.assertIsNone(cpu.reg[1][4])
        self.assertEqual((cpu.pc, cpu.cycles, cpu.trace), (0, 0, []))

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_dlink_native_crc_matches_ghs_fcs(self):
        from ghs import fcs
        cpu = CPU(parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes()))
        cell, entry, done = 0x80002000, 0x1ab00, 0x1ab60
        payload = bytes((3, 0, 0x7e, 0x7d, 255))
        cpu.ram_bytes.update({cell: 255, cell + 1: 255})
        for length, byte in enumerate(payload, 1):
            cpu.pc = entry
            cpu.reg[0][4], cpu.reg[0][6] = 0, cell
            cpu.reg[1][4], cpu.reg[1][3] = byte, done
            for _ in range(50):
                cpu.step()
                if cpu.pc == done:
                    break
            else:
                self.fail("native CRC helper failed to return")
            native = int.from_bytes(bytes(cpu.guest_byte(cell + i) for i in range(2)), "little")
            self.assertEqual(native ^ 0xffff, fcs(payload[:length]))

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_dlink_2004_guest_reset(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        self.assertEqual(len(image.sections), 81)
        cpu = CPU(image)
        for _ in range(38):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.cycles), (0xDF70, 53))
        words = {0x80003218: 0x1B044, 0x80003210: None, 0x80003214: None, 0x80003200: 0xF9B4}
        self.assertEqual(cpu.ram_bytes, {a + i: None if v is None else v >> 8 * i & 255
                                         for a, v in words.items() for i in range(4)})
        self.assertEqual(cpu.reg[0][1], 0)
        with self.assertRaisesRegex(ValueError, "unmodeled write 02000600=00000000"):
            cpu.step()
        self.assertEqual(cpu.mmio, [])

    def test_host_ring_commit_order_and_full_control(self):
        box = Mailbox(0x80010000, 0x80011000, 0x80012000, 0x80012020, 0x80012040)
        self.assertEqual(activation_writes(box, 7, 1),
                         ((0x8001201C, b"\0" * 4), (0x80011000, b"\0")))
        with self.assertRaisesRegex(ValueError, "ring full"):
            activation_writes(box, 7, 0)

    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_board_probe_reaches_foreground_and_host_request_is_not_consumed(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        box = inspect(image)
        self.assertEqual(box, Mailbox(0x800108CC, 0x800106A8, 0x80010628,
                                      0x80010648, 0x80010668))

        def run(**options):
            cpu = CPU(image, trace_mmio=True, **options)
            try:
                for _ in range(22000):
                    if options.get("probe_308c") is not None and cpu.pc == 0xF9B8:
                        return cpu, None
                    cpu.step()
            except ValueError as exc:
                return cpu, str(exc)
            self.fail("boot probe did not reach an unmodeled read or the foreground loop")

        no_seed, error = run()
        self.assertEqual((no_seed.pc, len(no_seed.mmio)), (0xE1B4, 19))
        self.assertEqual(no_seed.probe_reads, [])
        self.assertIn("unmodeled read 02000300", error)
        one_seed, error = run(probe_0300=0)
        self.assertEqual((one_seed.pc, len(one_seed.trace), len(one_seed.mmio)),
                         (0x199D0, 5992, 164))
        self.assertIn("unmodeled read 0203008c", error)
        for seed_a, seed_b in [(0, 0), (0xA5A5FFFF, 0x5A5A00FF)]:
            with self.subTest(seed_a=seed_a, seed_b=seed_b):
                startup, error = run(probe_0300=seed_a, probe_308c=seed_b)
                self.assertIsNone(error)
                self.assertEqual((startup.ier, startup.csr & 1, len(startup.mmio)), (0x72, 1, 349))
                self.assertIn((0xE1C8, 0x02000300, seed_a & ~14), startup.mmio)
                self.assertIn((0x199E8, 0x0203008C, (seed_b & ~3) | 2), startup.mmio)
                self.assertIn((0x132FC, 0x02040100, 0xFF89), startup.mmio)
                self.assertEqual(startup.guest_byte(box.control), 0)
                startup.queue_activation(box)
                for _ in range(2000):
                    startup.step()
                self.assertEqual(tuple(startup.guest_byte(box.control + i) for i in (0, 4, 8, 12)),
                                 (1, 0, 0, 0))


    @unittest.skipUnless(os.getenv("AR7_DLINK_DSP"), "original firmware not provided")
    def test_int4_board_snapshot_services_activation_and_requests_real_overlay(self):
        image = parse(Path(os.environ["AR7_DLINK_DSP"]).read_bytes())
        cpu, positions, replies, stop = run(image, quiet=True)
        self.assertEqual(positions, (1, 1, 0, 3))
        self.assertEqual(replies, (bytes(4), b"\x0c\x01\0\0", b"\x13\0\0\0"))
        self.assertEqual(cpu.guest_byte(0x80007ffc), 1)
        [(pc, source, destination, control, section)] = overlay_requests(cpu)
        self.assertEqual((pc, source, destination, control), (0x18948, 0x14FE8000, 0x1B000, 0x80205000))
        self.assertEqual((section.page, section.size), (1, 0x4820))
        from hashlib import sha256
        self.assertEqual(sha256(image.payload(section)).hexdigest(),
                         "181e3b9cf0416dba8e3a0bfef8707aac2aeb8cecef58fae40f254e2b7947ecc3")
        self.assertEqual((cpu.pc, cpu.irq_returns, stop),
                         (0xF9B8, 1, "returned from interrupt"))
        self.assertTrue(any(pc == 0x108E4 and "B7=unknown" in op for pc, _, op in cpu.trace))
        self.assertFalse(any(0x10840 <= pc < 0x10FF0 and op.startswith(("STW", "STH"))
                             and "unknown" in op for pc, _, op in cpu.trace))
        transfer = request(cpu)
        self.assertEqual((transfer.window, len(transfer.payload)), (0x5000, 0x4820))
        from copy import deepcopy
        from tools.ar7.overlay import deliver_overlay
        resumed = deepcopy(cpu)
        self.assertEqual(deliver_overlay(resumed), 1)
        self.assertEqual(resumed.program(transfer.dst, len(transfer.payload)), transfer.payload)
        with self.assertRaises(ValueError):
            deliver_overlay(resumed)
        control, held = complete(cpu, transfer, False)
        finished, delivered = complete(cpu, transfer, True)
        self.assertEqual(held, replies)
        self.assertEqual(delivered, (*replies, b"\x0d\x01\0\0"))
        self.assertEqual((word(cpu, DMA_ARMED), word(control, DMA_ARMED),
                          word(finished, DMA_ARMED)), (1, 1, 2))
        self.assertIsNone(cpu.overlay_window)
        self.assertEqual(finished.program(transfer.dst, 0x4820), image.payload(section))
        with self.assertRaisesRegex(ValueError, "unknown overlay backing"):
            finished.program(transfer.dst + 0x4820, 4)

        stalled, stalled_replies, reason = continuous(cpu, transfer)
        self.assertEqual((stalled.pc, stalled_replies, reason),
                         (0xFB80, replies, "unmodeled read 0201045c (4 bytes)"))
        ended, wire, reason = continuous(cpu, transfer, pointers=MATCHING_POINTERS)
        self.assertEqual((ended.pc, ended.irq_returns, reason),
                         (0xC04C, 2, "after native OVERLAY_END"))
        self.assertEqual(wire, delivered)
        self.assertEqual(dispatch_targets(ended, 1), (0x134A0, 0x19B50))
        self.assertEqual(dispatch_targets(ended, 2), (0x1C340, 0x1C4E0))
        cool, frames, fetched, reason = quiet_frames(ended, transfer, 3)
        self.assertEqual((frames, fetched, reason), (3, None, "frame count reached"))
        self.assertEqual((cool.pc, cool.irq_returns), (0xF9B8, 5))
        self.assertEqual(mailbox_replies(cool), delivered)

        # Isolate the 1000-frame transition without making unit tests run
        # the full frame replay. The CLI integration does not seed the counter.
        for i, byte in enumerate((999).to_bytes(4, "little")):
            cool.ram_bytes[0x80008004 + i] = byte
        first, frames, fetched, _ = quiet_frames(cool, transfer, 2, resume=True)
        self.assertEqual((frames, first.guest_byte(0x80007ffc)), (1, 2))
        self.assertEqual(fetched, (0x1C340, bytes.fromhex("f654bc01")))
        state, following, count, frontier = after_first_fetch(first, transfer)
        self.assertEqual((state, following.pc, count, frontier),
                         (3, 0xAF74, 0, "unmodeled read 02010478 (4 bytes)"))
        board, readback = afe_config_readback(cool)
        self.assertEqual(readback, {0x02010478: 1, 0x02010878: 1})
        latest, frames, fetched, _ = quiet_frames(board, transfer, 14, resume=True,
                                                   stop_on_overlay=False)
        self.assertEqual((frames, latest.guest_byte(0x80007ffc), fetched[0]), (14, 4, 0x1C340))
        self.assertEqual(mailbox_replies(latest), delivered)
        for value in (0, 700, -700):
            _, base, loaded = sample_probe(latest, value)
            self.assertEqual(len(loaded), 44)
            self.assertEqual({v for _, v in loaded}, {value})
            self.assertTrue(all(base <= addr < base + 544 for addr, _ in loaded))
        end, _, baseline = sample_probe(latest, None)
        _, _, other = sample_probe(latest, 700, other_channel=True)
        self.assertEqual(other, baseline)
        _, next_base, loaded = sample_probe(end, 700)
        self.assertEqual({v for _, v in loaded}, {700})
        self.assertEqual({next_base, base}, {0x8000CE54, 0x8000D294})
        quiet = replay(latest, waveform("quiet", 2208000, 12000), 3)
        wave = waveform("c-tones", 2208000, 12000)
        tones = replay(latest, wave, 3)
        live = []
        self.assertEqual(replay(latest, wave, 3, progress=lambda *x: live.append(x)), tones)
        self.assertEqual(live[0], ("heartbeat", 0, 4, 0, "0xf9b8"))
        self.assertEqual((quiet.frames, tones.frames), (3, 3))
        self.assertNotEqual(tones.native_contribution_sum, quiet.native_contribution_sum)
        self.assertEqual(quiet.matching_reads, tones.matching_reads)
        self.assertEqual((tones.replies, tones.candidate), ((), 0))
        stalled, wire, _ = continuous(cpu, transfer, pointers=MATCHING_POINTERS, deliver=False)
        self.assertEqual(wire, replies)
        self.assertEqual(word(stalled, DMA_ARMED), 1)

        missing, positions, replies, stop = run(image)
        self.assertEqual((missing.pc, positions, replies), (0xFC28, (1, 0, 0, 0), ()))
        self.assertIn("02010400", stop)
        control_cpu, positions, replies, _ = run(image, quiet=True, queued=False)
        self.assertEqual(positions, (0, 0, 0, 2))
        self.assertNotIn(b"\x0c\x01\0\0", replies)
        self.assertEqual(overlay_requests(control_cpu), [])
        for line in (5, 6):
            with self.subTest(line=line):
                other, positions, replies, _ = run(image, irq=line)
                self.assertEqual((other.pc, other.irq_returns, other.csr & 1), (0xF9B8, 1, 1))
                self.assertIsNone(other.irp)
                self.assertEqual((positions, replies), ((1, 0, 0, 0), ()))


if __name__ == "__main__":
    unittest.main()
