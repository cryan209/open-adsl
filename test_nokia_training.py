from importlib.util import find_spec
from math import cos, pi, tau
import os
from pathlib import Path
from random import Random
import unittest

from gdmt_training import N, PILOT_BIN, c_pilot

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")


@unittest.skipUnless(ROM_DIR and find_spec("unicorn"), "requires archived fixtures and Unicorn")
class NokiaTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.nokia.ghs import late_slot1

        cls.image = late_slot1((Path(ROM_DIR) / "Gx1x2230.R04").read_bytes())

    def pilot(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import NativePilot

        return NativePilot(NativeHandshake(self.image))

    def test_sachem_overhead_programs(self):
        from gdmt_data import Buffer, Framing, roles
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        itf = n._r32(pilot.training + 4)
        irq = Interrupt(pilot)
        base = n._alloc(0x4200)
        # The two dispatchers select the same routine for modes 0 and 1.
        directions = (
            (0x1200, 0x612, 0x61a, 1, (0xd0f0, 0xd090, 0xd014)),
            (0x40f8, 0x502, 0x51e, 5, (0x1072c, 0x106c8, 0x10648)),
        )
        with irq.installed(itf):
            for desc, ctrl, table, shift, entries in directions:
                for i, addr in enumerate((ctrl, ctrl + 2, table)):
                    n._call(0x17100, base + desc + 8*i, itf, addr)
                for mode, fast, inter in ((3, 0, 1), (3, 1, 0), (2, 1, 1), (1, 1, 1), (0, 1, 1)):
                    with self.subTest(table=table, mode=mode, fast=fast):
                        for offset in (0, 2, 4):
                            irq.wr(table + offset, 0xdead)
                        irq.wr(ctrl, 0xffff)
                        n._call(entries[max(0, mode-1)], base, fast, inter, 0)
                        self.assertEqual(irq.rd(ctrl), 0xffff if mode < 2 else 0xffff ^ (15 << shift))
                        if mode < 2:
                            self.assertEqual(irq.rd(ctrl + 2), 0xffa)
                        config = Framing(mode, Buffer(overhead=mode != 3 or bool(fast)),
                                         Buffer(overhead=mode != 3 or bool(inter), lex=mode < 2))
                        for index, name in enumerate(("interleaved", "fast")):
                            word = irq.rd(table + 2*index)
                            other = (irq.rd(table + 4) >> (3*index)) & 7
                            # Compare the proposed grouping with the independent
                            # framer. The three IB fields are indistinguishable.
                            for frame in range(68):
                                role = roles(config, name, frame)[0]
                                expected = {None: 7, "crc": 0, "ib0": 1, "ib1": 1, "ib2": 1,
                                            "aoc": 2, "eoc0": 3, "eoc1": 3, "sync": 7}[role]
                                slot = {0: 0, 1: 1, 34: 2, 35: 3}.get(frame, 4 if frame % 4 >= 2 else 5)
                                self.assertEqual(other if slot == 5 else (word >> (3*slot)) & 7,
                                                 expected, (name, frame, role))

    def test_sachem_alarm_and_overhead_irqs(self):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UC_HOOK_MEM_READ
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_timers import TimedPilot, MODEM_TASK

        def trace(crc):
            n = NativeHandshake(self.image)
            pilot = TimedPilot(n)
            itf = n._r32(pilot.training + 4)
            irq = Interrupt(pilot)

            def child(offset, size=0x100):
                p = n._alloc(size)
                n._w32(p + 4, itf)
                n._w32(itf + offset, p)
                return p

            alarm = n._alloc(0x100)
            n._w32(alarm + 4, itf)
            child(0x40, 0x7000)
            child(0x7c)
            child(0x70)
            n._w32(child(0x74) + 8, 2)
            eoc = child(0xf8, 0x1100)
            aoc = child(0x100, 0x140)
            aoc_tx = child(0x104)
            logger = child(0xd8, 0xd00)
            n._w32(child(0x78) + 12, itf)
            sender = child(0xf4, 0x4100)
            # Isolate timers, startup registration and the AOC consumer.
            for pc in (0x197f8, 0x1975c, 0x198a4, 0x7154, 0x1afc4):
                n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=pc, end=pc)
            with irq.installed(itf):
                for p, addr in ((eoc+0x107c, 0x612), (eoc+0x1074, 0x610), (eoc+0x106c, 0x140),
                                (eoc+0x1084, 0x618), (aoc+0x120, 0x60e), (aoc+0x128, 0x60a),
                                (logger+0xc88, 0x600), (sender+0x408c, 0x502)):
                    n._call(0x17100, p, itf, addr)
                for i, addr in enumerate((0x500, 0x508, 0x518, 0x51a)):
                    n._call(0x17100, sender + 0x406c + 8*i, itf, addr)
                n._call(0x2b7d4, alarm)
                # Sweep one bit at a time through the periodic alarm monitor.
                found = {}
                for addr in (0x602, 0x612, 0xc00):
                    for bit in range(16):
                        irq.wr(addr, 1 << bit)
                        n.log.clear()
                        n._call(0x2b8f4, alarm)
                        if n.log:
                            found[addr, bit] = n.log[0].split()
                        irq.wr(addr, 0)
                        n._call(0x2b8f4, alarm)
                self.assertEqual(found, {(0x602, 8): ["FELOF", "ON"], (0x612, 6): ["FELOS", "ON"]})
                irq.wr(0x612, 0x20)  # EOC FIFO empty
                n._call(0x1cb40, eoc)
                n._call(0x1b154, aoc)
                n.cpu.mem_write(n._r32(itf+8) + 0x301, b"\x09")
                n._call(0x1b6e4, aoc_tx)
                n._call(0x1d5f4, sender)
                n.cpu.mem_write(aoc_tx + 0x24, b"\x56\x34")
                n.cpu.mem_write(aoc_tx + 0x44, b"\x02")
                n.cpu.mem_write(sender + 0x4054, b"\x01")
                n.cpu.mem_write(sender + 0x10, b"\x34\x12")
                n.cpu.mem_write(sender + 0x35, b"\x05")
                irq.wr(0x541a, crc)
                writes, callbacks, reads = [], [], []
                for pc in (0x10528, 0x10530, 0x10538, 0x104f4, 0x2be98,
                           0x1cc48, 0x1ceb4, 0x1d78c, 0x1b8a8, 0x1b248, 0x1b510, 0x1b44c):
                    n.cpu.hook_add(UC_HOOK_CODE, lambda cpu, addr, *_: callbacks.append(addr),
                                   begin=pc, end=pc)
                n.cpu.hook_add(UC_HOOK_MEM_WRITE, lambda cpu, op, a, s, v, *_: writes.append((a-irq.bank, v)),
                               begin=irq.bank, end=irq.bank+0x54ff)
                n.cpu.hook_add(UC_HOOK_MEM_READ, lambda cpu, op, a, *_: reads.append(a-irq.bank),
                               begin=irq.bank, end=irq.bank+0x54ff)
                for status, bits in ((0x148, (1, 2, 3, 0)), (0x140, (0, 1, 3, 2)), (0x110, (0, 2, 1, 3))):
                    for bit in bits:
                        if (status, bit) == (0x110, 2):
                            irq.wr(0x60a, 0x5a)
                            irq.wr(0x60e, 1)
                            n.cpu.hook_add(UC_HOOK_MEM_READ, lambda *_: irq.wr(0x60e, 0),
                                           begin=irq.bank+0x60a, end=irq.bank+0x60b)
                        irq.post(status, bit, "overhead")
                        if pilot.message is not None:
                            n._call(MODEM_TASK, pilot.task)
                self.assertEqual(callbacks, [0x10528, 0x10530, 0x10538, 0x104f4, 0x2be98,
                                             0x1cc48, 0x1ceb4, 0x1d78c, 0x1b8a8, 0x1b248, 0x1b510, 0x1b44c])
                self.assertEqual(n.cpu.mem_read(aoc+0x20, 1), b"\x5a")
                self.assertNotIn(0x541a, reads)
                self.assertEqual([(a, v) for a, v in writes if 0x500 <= a < 0x600],
                                 [(0x502, 4), (0x500, 0x1234), (0x508, 5), (0x50a, 0x3456), (0x516, 0x1200)])
                self.assertIn("DGasp occurred", n.log)
                return reads, writes

        self.assertEqual(trace(0), trace(1))

    def test_sachem_tx_queue_registers(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        itf = n._r32(pilot.training + 4)
        irq = Interrupt(pilot)
        tx = n._alloc(0x4100)
        n._w32(tx + 4, itf)
        with irq.installed(itf):
            for i, addr in enumerate((0x500, 0x508, 0x518, 0x51a, 0x502)):
                n._call(0x17100, tx + 0x406c + 8*i, itf, addr)
            n._call(0x1d5f4, tx)
            self.assertEqual((irq.rd(0x518), irq.rd(0x51a)), (0xc0c, 0xe7bf))
            # Seed the first queue and run the registered callback directly.
            n.cpu.mem_write(tx + 0x4054, b"\x01")
            n.cpu.mem_write(tx + 0x10, b"\x34\x12")
            n.cpu.mem_write(tx + 0x35, b"\x05")
            n._call(0x1d78c, tx)
            self.assertEqual((irq.rd(0x500), irq.rd(0x508)), (0x1234, 5))
            self.assertEqual((irq.rd(0x518), irq.rd(0x51a)), (0xc0c, 0xe7bf))

    def test_runtime_crc_irq_and_indicator(self):
        from types import SimpleNamespace
        from unicorn import UC_HOOK_MEM_WRITE
        from gdmt_data import FrameReport, crc8
        from maintenance import Maintenance
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_runtime import RuntimeIndicators, RuntimeStatistics
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        itf = n._r32(pilot.training + 4)
        irq = Interrupt(pilot)
        port = n._alloc(0x7000)
        n._w32(itf + 0x40, port)
        for offset in (0x70, 0x74, 0x84):
            obj = n._alloc(0x100)
            n._w32(itf + offset, obj)
            n._w32(obj + 4, itf)
            n._w32(obj + 8, 2)
        with irq.installed(itf):
            # Original mode-3 program for a single interleaved path.
            rx = port + 0x10dc
            n._call(0x17100, rx + 0x1200, itf, 0x612)
            n._call(0x17100, rx + 0x1210, itf, 0x61a)
            n._call(0xd014, rx, 0, 1)
            tx = port + 0x2578
            n._call(0x17100, tx + 0x40f8, itf, 0x502)
            n._call(0x17100, tx + 0x4108, itf, 0x51e)
            n._call(0x10648, tx, 0, 1)
        runtime = RuntimeIndicators(irq)
        m = Maintenance("R")
        m.runtime_indicators = runtime
        faults = (False, True, False)
        payload = b"interleaved mux"
        for bad in faults:
            runtime.update(payload)
            self.assertEqual(runtime.check(crc8(payload) ^ int(bad)), bad)
            # Both alternative sources contradict the comparator.
            n._w32(0x3f65c, int(not bad))
            m.reported["crc_i"] = not bad
            self.assertEqual(m.indicators()[1], 0xfe if bad else 0xff)
        self.assertEqual(runtime.sent, list(faults))
        irq.wr(0x51e, 0x3248 | (7 << 6))
        runtime.update(payload)
        self.assertTrue(runtime.check(crc8(payload) ^ 1))
        self.assertEqual(m.indicators()[1], 0xff)
        irq.wr(0x51e, 0x3248)
        self.assertEqual(m.indicators()[1], 0xff)
        self.assertNotIn("statistics", irq.events)

        # Exercise the independent statistics observer after transmission.
        stats = RuntimeStatistics(SimpleNamespace(n=n, itf=itf, irq=irq))
        writes = []
        hook = n.cpu.hook_add(UC_HOOK_MEM_WRITE, lambda cpu, op, addr, *args: writes.append(addr - irq.bank),
                              begin=irq.bank, end=irq.bank + 0x54ff)
        try:
            for i, bad in enumerate(faults, 1):
                stats.receive(FrameReport("interleaved", 68*i, b"", 0, 0, crc_error=bad))
        finally:
            n.cpu.hook_del(hook)
        self.assertEqual(writes, [])
        self.assertEqual(stats.samples, [0, 1, 0])
        self.assertEqual(bytes(n.cpu.mem_read(stats.stats + 14, 2)), b"\x01\x00")
        self.assertEqual(irq.events.count("statistics"), 3)

    def test_logger_reads_signed_xy_power_and_status_from_sachem_aperture(self):
        from struct import pack, unpack

        pilot = self.pilot()
        power = 0x1A23456
        pilot._load_logger(complex(-0x34567, 0x12345), power)
        decoded = unpack("<fffH", pilot.native.cpu.mem_read(pilot.detector + 8, 14))
        expected_power, = unpack("<f", pack("<f", power))
        self.assertEqual(decoded, (-0x34567, 0x12345, expected_power, 0))
        self.assertEqual(pilot.arm_writes, (0x1AB5,))
        self.assertEqual(pilot.logger_reads,
                         [0x2200, 0x2202, 0x2200, 0x2204, 0x2206, 0x2900, 0x2902, 0x2902])

    def test_silent_wrong_bin_and_noncoherent_windows_do_not_advance(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(171)
        for tone in ((0.,) * N, c_pilot(pilot=PILOT_BIN - 1),
                     c_pilot(pilot=PILOT_BIN + 1), c_pilot()):
            for i in range(2 * WINDOW):
                polarity = -1 if i & 1 else 1
                samples = [polarity * x + noise.gauss(0, 0.002) for x in tone]
                self.assertFalse(pilot.push(samples))
        self.assertEqual(pilot.monitor_writes, [])
        self.assertEqual(pilot.requests, [])

    def test_correct_pilot_advances_original_firmware(self):
        from tools.nokia.training import WINDOW

        pilot = self.pilot()
        noise = Random(172)
        for i in range(WINDOW):
            samples = [0.1 * cos(tau * PILOT_BIN * n / N + pi / 7) +
                       noise.gauss(0, 0.002) for n in range(N)]
            self.assertEqual(pilot.push(samples), i == WINDOW - 1)
        self.assertEqual(pilot.carrier, PILOT_BIN)
        self.assertEqual(pilot.detected_at, WINDOW * N)
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertIn(("subscribe training monitor", (0x128, 6)), pilot.requests)
        self.assertIn("C_PILOT detected", pilot.native.log)

    def test_guest_pilot_timer_rearms_until_receiver_counter_reaches_three(self):
        from struct import pack
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import WINDOW
        from tools.nokia.training_timers import TimedPilot, RECEIVER_SERVICES

        for completed in (0, 2):
            pilot = TimedPilot(NativeHandshake(self.image))
            samples = c_pilot()
            for _ in range(WINDOW + 16):
                ready = pilot.push(samples)
            self.assertTrue(ready)
            self.assertEqual(pilot.deadline, 150)
            # Resume a second checkpoint one receiver update from completion.
            counter = pilot.training + 0xC
            pilot.native.cpu.mem_write(counter, pack("<H", completed))
            for step in range(completed, 3):
                delay = 150 if step == completed else 300
                for _ in range(delay - 1):
                    self.assertFalse(pilot.advance_quiet())
                self.assertEqual(len(pilot.expiries), step - completed)
                self.assertEqual(pilot.advance_quiet(), step == 2)
                self.assertEqual(pilot.native.cpu.mem_read(counter, 2), pack("<H", step + 1))
                self.assertEqual(pilot.next_services[-2:], list(RECEIVER_SERVICES))
            self.assertIsNone(pilot.deadline)
            with self.assertRaises(RuntimeError):
                pilot.advance_quiet()

    def test_native_follow_up_scales_pilot_and_arms_timer(self):
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import WINDOW
        from tools.nokia.training_monitor import FEQ_ROW, NativePilotMonitor

        results = []
        for level in (0.20, 0.10):
            pilot = NativePilotMonitor(NativeHandshake(self.image))
            block = tuple(x * level / 0.25 for x in c_pilot())
            wrong = c_pilot(pilot=PILOT_BIN - 1)
            for _ in range(WINDOW):
                self.assertFalse(pilot.push(wrong))
            self.assertIsNone(pilot.timer_request)
            self.assertEqual(pilot.feq_transfers, [])
            for _ in range(WINDOW + 32):
                if pilot.push(block):
                    break
            else:
                self.fail("native monitor never completed")
            self.assertEqual(pilot.window_size, 16)
            self.assertEqual(pilot.timer_request, (0x31335, 150))
            self.assertEqual(pilot.feq_transfers,
                             [("read", 0xC000 | FEQ_ROW, pilot.initial_words),
                              ("write", 0x8000 | FEQ_ROW, bytes(pilot.feq_words))])
            self.assertNotEqual(pilot.feq_words, pilot.initial_words)
            results.append(pilot)
        self.assertAlmostEqual(results[1].feq_gain / results[0].feq_gain, 2.0, places=3)
        self.assertNotEqual(results[0].feq_words, results[1].feq_words)

    def test_native_reverb_tone_map_matches_reference(self):
        from gdmt_training import r_reverb, r_reverb_bins
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_reverb import build_reverb

        reverb = build_reverb(NativeHandshake(self.image))
        self.assertEqual(len(reverb.schedule), 251)
        self.assertEqual(len(reverb.bins), 25)
        self.assertEqual(reverb.bins, r_reverb_bins("A"))
        self.assertEqual(reverb.samples, r_reverb("A"))
        from gdmt_init import r_medley
        from tools.nokia.training_tx import medley
        self.assertEqual(tuple(medley(reverb)), tuple(r_medley(i) for i in range(63)))

    def test_c_messages1_native_crc_and_backup_votes(self):
        from gdmt_init import Profile
        from gdmt_messages import C_MSG1, bits_to_bytes, encode_c_rates, prefixed, with_crc
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_messages import NativeMessages1

        decoder = NativeMessages1(NativeHandshake(self.image))
        p = Profile()
        bits = prefixed(encode_c_rates(p.c_rates1)) + with_crc(C_MSG1.encode(
            margin=p.down_margin, framing=p.c_framing, trellis=1, psd=6, max_bits=12,
        ))
        words = [0x3D90 ^ (0xFFFF * b) for b in bits]
        result = decoder.decode(words)
        self.assertTrue(result.accepted)
        self.assertFalse(result.backup)
        self.assertEqual(result.payload, bits_to_bytes(bits))
        self.assertEqual(result.parameters.offers, encode_c_rates(p.c_rates1))
        self.assertEqual((result.parameters.max_bits, result.parameters.psd_dbm_hz,
                          result.parameters.target_margin, result.parameters.framing),
                         (12, -42, p.down_margin, p.c_framing))
        # First block and second block have independent native CRC gates.
        for i in (38, 1012):
            repaired_by_backup = words.copy()
            repaired_by_backup[i] ^= 0xFF
            check = decoder.decode(repaired_by_backup)
            self.assertTrue(check.accepted)
            self.assertTrue(check.backup)
            self.assertEqual(check.payload, result.payload)
            repaired_by_backup[i] ^= 0xFF00
            self.assertFalse(decoder.decode(repaired_by_backup).accepted)

    def test_hybrid_bench_reaches_showtime_and_exchanges_data(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(range(255, -1, -1))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(pilot.monitor_writes, [0x1A35])
        self.assertTrue(any("detected C-REVERB1" in event for _, event in result.trace))
        self.assertTrue(any("detected R-REVERB1" in event for _, event in result.trace))
        self.assertEqual(pilot.timer_request, (0x31335, 150))
        self.assertEqual([check.accepted for check in pilot.messages.checks], [True])
        self.assertEqual(pilot.messages.checks[0].payload[:4], b"\x55" * 4)
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_corrupted_peer_rates_prevent_showtime_through_native_gate(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, monitor=True, native_reverb=True, native_messages=True,
                            profile=Profile(faults=frozenset({"C-RATES1"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES1/C-MSG1 CRC")
        self.assertEqual([(c.accepted, c.parameters) for c in pilot.messages.checks],
                         [(False, None)])

    def test_native_medley_logger_calculates_mean_and_residual_power(self):
        from gdmt_init import MedleyMeter
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training import ADC_SCALE
        from tools.nokia.training_medley import NativeMedley
        from tools.nokia.training_messages import NativeMessages1

        window = MedleyMeter("down", (63, 65), annex="A")
        window.count = 128
        # Two tones with equal amplitude and 4x different residual power.
        for tone, variance in ((63, 1000), (65, 4000)):
            window.sum[tone] = 100 * window.count / ADC_SCALE
            window.square[tone] = (100**2 + variance) * window.count / ADC_SCALE**2
        medley = NativeMedley(NativeMessages1(NativeHandshake(self.image)))
        snr, power = medley.measure(window)
        self.assertEqual(medley.means, {63: complex(100/ADC_SCALE), 65: complex(100/ADC_SCALE)})
        self.assertEqual(power, 2 * (100/ADC_SCALE)**2)
        self.assertAlmostEqual(snr[63], 9.965, places=2)
        self.assertAlmostEqual(snr[65], 3.971, places=2)

    def test_nokia_chooses_lower_rate_on_attenuated_downstream_and_still_links(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,))
        observations = []
        for gain, variance in ((0.8, 0), (0.16, 0), (0.8, 1e-5), (0.8, 1e-4)):
            line_noise = {"down": {k: variance for k in range(33, 256) if k != PILOT_BIN}}
            result, pilot = run(self.image, monitor=True, native_reverb=True, native_medley=True,
                                reverse_gain=gain, line_noise=line_noise, profile=profile)
            if variance == 1e-4:
                self.assertFalse(result.showtime)
                self.assertEqual([s.option for s in pilot.medley.selections], [None, None])
                continue
            self.assertTrue(result.link_up, result.trace[-20:])
            self.assertEqual(result.downstream["aal5_packets"], (down,))
            self.assertEqual(result.upstream["aal5_packets"], (up,))
            self.assertEqual(len(pilot.medley.adaptive_payload), 130)
            self.assertEqual(pilot.medley.symbols, 512)
            first, adaptive = pilot.medley.selections
            self.assertEqual(first.option, adaptive.option)
            self.assertEqual(result.rates["down_option"], adaptive.option)
            observations.append((result.rates["down_kbps"], result.rates["up_kbps"],
                                 adaptive.option, adaptive.capacity))
        self.assertEqual([o[:3] for o in observations], [(6144, 256, 1), (4096, 256, 2), (2048, 256, 3)])
        self.assertGreater(observations[0][3], observations[1][3])

    def test_native_rejection_of_corrupt_adaptive_rate_message_blocks_showtime(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, native_medley=True,
                            profile=Profile(faults=frozenset({"C-RATES-RA"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES-RA/C-MSG-RA CRC")
        self.assertIsNone(pilot.medley.adaptive_payload)
        self.assertEqual([s.exchange for s in pilot.medley.selections], ["first"])

    def test_bigi_native_tone_costs_and_capacity_follow_the_line(self):
        from gdmt_init import Profile
        from gdmt_messages import C_MSG1, encode_c_rates, prefixed, with_crc
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_bigi import BigiProbe
        from tools.nokia.training_messages import NativeMessages1

        parser = NativeMessages1(NativeHandshake(self.image))
        offer = prefixed(encode_c_rates(Profile().c_rates1))
        msg = with_crc(C_MSG1.encode(margin=6, framing=3, trellis=1, psd=7, max_bits=15))
        self.assertTrue(parser.decode([0x3D90 ^ (bit * 0xFFFF) for bit in offer + msg]).accepted)
        budgets = []
        for level in (5, 20, 34, 50):
            snr = {k: level + (k % 29 - 14) / 5 for k in range(54, 256)}
            result = BigiProbe(parser).probe(snr)
            self.assertFalse(result.exhausted)
            self.assertEqual((result.first_tone, result.last_tone, result.pilot), (38, 255, 64))
            self.assertEqual(result.snr_q4[26], 0)
            self.assertEqual(result.budget_bits[26], 0)
            self.assertAlmostEqual(result.snr_q4[27] / 16, snr[65], delta=0.07)
            self.assertTrue(all(b == 0 or 2 <= b <= 14 for b in result.budget_bits))
            self.assertEqual(sum(result.budget_bits), result.supported_bits)
            budgets.append(result.supported_bits)
        self.assertEqual(budgets, [0, 458, 1398, 2492])

    def test_native_bigi_budget_drives_simulated_showtime(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_bigi=True,
                            profile=Profile(aal5_down=(down,), aal5_up=(up,)))
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (7616, 544))
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))
        capacity = pilot.bigi.results[6]
        self.assertEqual(capacity.supported_bits, 2774)
        self.assertEqual(result.rates["down_bmax"], capacity.supported_bits)
        self.assertEqual(pilot.medley.selections[-1].capacity, 2661)

    def test_native_bigi_bits_and_gains_used_by_both_peers(self):
        from bitloading import UNITY
        from gdmt_init import Profile, table_data_bits
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,))
        result, pilot = run(self.image, monitor=True, native_reverb=True, native_bits_gains=True,
                            reverse_gain=0.16, profile=profile)
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (4096, 256))
        co_table, cpe_table = result.down_table
        self.assertEqual(co_table, cpe_table)
        self.assertEqual(table_data_bits(cpe_table, result.rates["trellis"]),
                         pilot.medley.selections[-1].required_bits)
        loaded = [e.gain for e in cpe_table if e.bits]
        self.assertTrue(any(gain != UNITY for gain in loaded))
        self.assertEqual(cpe_table[PILOT_BIN - 1].gain, round((sum(g*g for g in loaded) / len(loaded))**0.5))
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_final_firmware_checks_each_crc_and_uses_backup_bank(self):
        from bitloading import Entry, encode
        from gdmt_messages import (C_MSG2, MessageError, bits_of, bits_to_bytes,
                                   bytes_to_bits, select_pattern, with_crc)
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_final import NativeFinalMessages
        from tools.nokia.training_medley import NativeMedley
        from tools.nokia.training_messages import NativeMessages1

        parser = NativeFinalMessages(NativeMessages1(NativeHandshake(self.image)))
        table = tuple(Entry(2, g) for g in (0,)*6 + (256, 512, 1024) + (512,)*22)
        table = tuple(e if e.gain else Entry() for e in table)
        header = C_MSG2.encode(attenuation=5, margin=6, bmax=130)
        bits = (with_crc(header) + with_crc(bits_of(select_pattern(1, 1), 8))
                + with_crc(bytes_to_bits(encode("c", table))))
        payload = bits_to_bytes(bits)
        pair = NativeMedley._pair_swap
        full = [pair(b) * 0x101 for b in payload]
        msg, tone_table = parser.decode(full, 1)
        self.assertEqual(msg, dict(option=(1, 1), attenuation=5, margin=6, bmax=130))
        self.assertEqual(tone_table, table)
        self.assertEqual(parser.checks[-1].native_tones, (7, 29))
        for index, block in ((0, "C-MSG2"), (6, "C-RATES2"), (15, "C-B&G")):
            corrupt = full.copy()
            corrupt[index] ^= 1
            self.assertEqual(parser.decode(corrupt, 1), (msg, table))
            self.assertEqual(parser.checks[-1].backup_blocks, (block,))
            corrupt[index] ^= 0x100
            with self.assertRaisesRegex(MessageError, "CRC error"):
                parser.decode(corrupt, 1)
        with self.assertRaisesRegex(MessageError, "Nokia rejected"):
            parser.decode(full, 2)

    def test_native_final_receive_blocks_bad_waveforms_and_exchanges_exact_packets(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        for failure in (None, "C-MSG2", "C-RATES2", "C-B&G"):
            profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,),
                              faults=frozenset({failure}) if failure else frozenset())
            result, pilot = run(self.image, monitor=True, native_reverb=True, native_final=True,
                                profile=profile)
            seen = pilot.final_messages.checks[-1]
            if failure:
                self.assertFalse(result.showtime)
                self.assertEqual(seen.outcome, ("CRC error for C_BIGI" if failure == "C-B&G"
                                                else "CRC error for C_MESSAGES2"))
                self.assertIsNone(seen.payload)
            else:
                self.assertTrue(result.link_up, result.trace[-20:])
                self.assertEqual(seen.outcome, "accepted")
                self.assertEqual(seen.native_tones, (7, 29))
                self.assertEqual(result.downstream["aal5_packets"], (down,))
                self.assertEqual(result.upstream["aal5_packets"], (up,))
                self.assertEqual(result.up_table[0], result.up_table[1])
                reply = pilot.bigi.probes[6].reply
                self.assertIsNotNone(reply)
                self.assertEqual(len(reply.wire), 512)
                self.assertTrue(reply.data_tones_match)
                self.assertEqual(reply.pilot_gain, 483)
                self.assertGreater(reply.rms_gain, reply.pilot_gain)

    def test_unmodified_firmware_reply_over_pcm(self):
        from bitloading import encode
        from gdmt_init import Profile
        from tools.nokia.training import run

        down, up = bytes(range(256)), bytes(reversed(range(256)))
        for allow, fault in ((False, None), (True, "R-B&G"), (True, "R-RATES2"),
                             (True, "R-RATES1"), (True, "R-MSG1"),
                             (True, "R-MSG-RA"), (True, "R-RATES-RA"), (True, None)):
            profile = Profile(fixed_rates=True, aal5_down=(down,), aal5_up=(up,),
                              faults=frozenset({fault}) if fault else frozenset())
            result, pilot = run(self.image, monitor=True, native_reverb=True,
                                native_rbg=True, allow_nokia_pilot=allow, native_rate2=True,
                                native_rate_ra=True, native_rate1=True, profile=profile)
            first_wire, first_header = pilot.rate1_replies[0]
            self.assertEqual(len(first_wire), 58)
            self.assertEqual(first_wire[:4], b"UUUU")
            self.assertEqual((first_header["framing"], first_header["max_bits"]), (3, 14))
            self.assertEqual((first_header["half_s"], first_header["ntr"]), (1, 0))
            if fault in ("R-RATES1", "R-MSG1"):
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC1" if fault == "R-RATES1" else "R-CRC2", result.central_reason)
                self.assertEqual(pilot.rate2_replies, [])
                continue
            ra_wire, ra_header = pilot.rate_ra_replies[0]
            self.assertEqual(len(ra_wire), 15)
            self.assertEqual(ra_header["bmax"], 2774)
            self.assertEqual(ra_header["loaded"], 217)
            self.assertEqual(ra_header["coding_gain"], 6)
            if fault in ("R-MSG-RA", "R-RATES-RA"):
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC-RA1" if fault == "R-MSG-RA" else "R-CRC-RA2",
                              result.central_reason)
                self.assertEqual(pilot.rate2_replies, [])
                continue
            wire, header = pilot.rate2_replies[0]
            self.assertEqual(len(wire), 9)
            self.assertEqual(header["bmax"], 2774)
            if fault == "R-RATES2":
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC4", result.central_reason)
                continue
            reply = pilot.bigi.probes[6].reply
            self.assertEqual((reply.pilot_gain, reply.rms_gain), (483, 529))
            if not allow:
                self.assertFalse(result.showtime)
                self.assertEqual(result.central_reason, "R-B&G pilot entry must be b=0, g=gsync")
            elif fault:
                self.assertFalse(result.showtime)
                self.assertIn("R-CRC5", result.central_reason)
            else:
                self.assertTrue(result.link_up, result.trace[-20:])
                self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]), (6144, 256))
                self.assertEqual(result.down_table, (reply.table, reply.table))
                self.assertEqual(encode("r", result.down_table[0]), reply.wire[:-2])
                self.assertEqual(result.downstream["aal5_packets"], (down,))
                self.assertEqual(result.upstream["aal5_packets"], (up,))

    def test_d50_strict_pilot_and_crc(self):
        from gdmt_init import Profile
        from tools.nokia.training import run
        from tools.nokia_d50.m1122 import Monitor

        down, up = bytes(range(256)), bytes(reversed(range(256)))

        def exchange(correct, faults=()):
            profile = Profile(aal5_down=(down,), aal5_up=(up,), faults=frozenset(faults))
            result, pilot = run(self.image, native_dispatch=True, rms_pilot=correct,
                                central_request_detector=Monitor().detect_request, profile=profile)
            return result, pilot.bigi.probes[6].reply

        raw, original = exchange(False)
        self.assertFalse(raw.showtime)
        self.assertEqual(raw.central_reason, "R-B&G pilot entry must be b=0, g=gsync")
        link, reply = exchange(True)
        self.assertTrue(link.link_up, link.trace[-20:])
        self.assertEqual((reply.original_pilot_gain, reply.pilot_gain, reply.rms_gain), (483, 528, 528))
        offset = (PILOT_BIN - 1) * 2
        self.assertEqual(reply.wire[:offset], original.wire[:offset])
        self.assertEqual(reply.wire[offset+2:-2], original.wire[offset+2:-2])
        self.assertNotEqual(reply.wire[-2:], original.wire[-2:])
        self.assertEqual(link.down_table, (reply.table, reply.table))
        self.assertEqual(link.downstream["aal5_packets"], (down,))
        self.assertEqual(link.upstream["aal5_packets"], (up,))
        corrupt, _ = exchange(True, ("R-B&G",))
        self.assertFalse(corrupt.showtime)
        self.assertIn("R-CRC5", corrupt.central_reason)

    def test_dispatched_reverb_requires_broadband_tones(self):
        from gdmt_training import c_reverb
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_acquisition import ReverbAcquisition
        from tools.nokia.training_timers import TimedPilot

        pilot = TimedPilot(NativeHandshake(self.image))
        detector = ReverbAcquisition(pilot)
        for block in (c_pilot(), (0.0,) * N, c_reverb()):
            for _ in range(31):
                self.assertFalse(detector.push(block))
            accepted = detector.push(block)
        self.assertTrue(accepted)
        self.assertEqual(detector.decisions, [0, 0, 11])
        self.assertEqual(pilot.monitor_writes, [0x1AB5] * 3)
        self.assertIn("C_REVERB_FR1 detected", pilot.native.log)

    def test_dispatch_wire_fault_reaches_peer(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, native_dispatch=True, allow_nokia_pilot=True,
                            profile=Profile(faults=frozenset({"R-RATES1"})))
        self.assertFalse(result.showtime)
        self.assertIn("R-CRC1", result.central_reason)
        from gdmt_messages import bytes_to_bits, check_crc
        # The guest buffer is intact. Only the outgoing symbol was flipped.
        check_crc(bytes_to_bits(pilot.rate1_replies[0][0])[32:400], "guest R-CRC1")
        self.assertFalse(pilot.rate2_replies)
        self.assertNotIn("SHOWTIME", pilot.dispatched)

    def test_dispatch_stops_after_bad_adaptive_crc(self):
        from gdmt_init import Profile
        from tools.nokia.training import run

        result, pilot = run(self.image, native_dispatch=True, allow_nokia_pilot=True,
                            profile=Profile(faults=frozenset({"C-RATES-RA"})))
        self.assertFalse(result.showtime)
        self.assertEqual(result.remote_reason, "Nokia firmware rejected C-RATES-RA/C-MSG-RA CRC")
        self.assertEqual(pilot.dispatched[-1], "C-MESSAGES-RA")
        self.assertEqual(pilot.exchange.states, [0])
        self.assertFalse(pilot.rate2_replies)
        self.assertEqual(pilot.supervisor.state, 6)
        self.assertIsNone(pilot.exchange.pending)
        self.assertNotIn("SHOWTIME", pilot.dispatched)

    def test_incompatible_runtime_program_blocks_showtime(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_irq import Interrupt

        read = Interrupt.rd

        def corrupt_count(irq, offset):
            word = read(irq, offset)
            if offset == 0x4200 + 15 * 2:
                self.assertEqual(word, 0xC944)
                return 0xC943
            return word

        with patch.object(Interrupt, "rd", corrupt_count):
            with self.assertRaisesRegex(RuntimeError, "incompatible Nokia tx superframe count"):
                run(self.image, native_dispatch=True, allow_nokia_pilot=True)

    def test_medley_requires_guest_logger_enable(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_medley_irq import start_measurement

        def disable_logger(exchange):
            n = exchange.pilot.native
            # Disable capability 30 with the guest's capability setter.
            n._call(0xBDE4, n._r32(exchange.itf + 8) + 0x10 + 30 * 16, 0)
            start_measurement(exchange)

        with patch("tools.nokia.training_sachem.start_measurement", disable_logger):
            with self.assertRaisesRegex(RuntimeError, "MEDLEY logger setup incomplete"):
                run(self.image, native_dispatch=True, allow_nokia_pilot=True)

    def test_bad_runtime_mapper_tone_blocks_showtime(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_irq import Interrupt

        read = Interrupt.rd

        def corrupt_carrier(irq, offset):
            word = read(irq, offset)
            # First data row follows the odd-carrier trellis filler.
            if offset == 0x3802:
                self.assertEqual(word & 255, 7)
                return word ^ 1
            return word

        with patch.object(Interrupt, "rd", corrupt_carrier):
            with self.assertRaisesRegex(RuntimeError, "tx map disagrees with negotiated B&G"):
                run(self.image, native_dispatch=True, allow_nokia_pilot=True)

    def test_runtime_gain_ram_affects_upstream_pcm_only(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_gain import GainRam

        check = GainRam.check

        def attenuate_after_upload(ram, cpu):
            check(ram, cpu)
            ram.values[:] = [v // 2 for v in ram.values]

        with patch.object(GainRam, "check", attenuate_after_upload):
            result, _ = run(self.image, native_dispatch=True, allow_nokia_pilot=True)
        self.assertTrue(result.link_up)
        self.assertGreater(result.upstream["uncorrectable"], 0)
        self.assertEqual(result.downstream["uncorrectable"], 0)

    def test_bad_rx_interleaver_span_blocks_showtime(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_irq import Interrupt

        read = Interrupt.rd

        def corrupt_depth(irq, offset):
            word = read(irq, offset)
            if offset == 0x60C:
                self.assertEqual(word, 32)
                return 16
            return word

        with patch.object(Interrupt, "rd", corrupt_depth):
            with self.assertRaisesRegex(RuntimeError, "RX deinterleaver span"):
                run(self.image, native_dispatch=True, allow_nokia_pilot=True)

    def test_missing_transmit_completion_blocks_showtime(self):
        from unittest.mock import patch
        from tools.nokia.training import run
        from tools.nokia.training_irq import Interrupt

        signal = Interrupt.signal
        def drop_tx(irq, status, bit, name, **kwargs):
            if (status, bit) != (0x168, 2):
                return signal(irq, status, bit, name, **kwargs)
            self.assertEqual(irq.pilot.supervisor.state, 6)
            self.assertTrue(irq.rd(status + 2) & (1 << bit))

        with patch.object(Interrupt, "signal", drop_tx):
            with self.assertRaisesRegex(RuntimeError, "missing Nokia showtime timer"):
                run(self.image, native_dispatch=True, allow_nokia_pilot=True)

    def test_cleaner_line_negotiates_more_than_544_kbps_upstream(self):
        self._clean_link(False)

    def test_dispatched_clean_link(self):
        from unittest.mock import patch
        import gdmt_init

        def unexpected(*args, **kwargs):
            raise AssertionError("bench transmitter used during native dispatch")

        with patch.object(gdmt_init.Remote, "_transmit", unexpected), patch.multiple(
                gdmt_init, R_SCHEDULE=(), up_signal=unexpected, r_medley=unexpected,
                r_byte=unexpected, r_reverb=unexpected, r_segue=unexpected):
            self._clean_link(True)

    def _clean_link(self, dispatch):
        from random import Random

        from gdmt_init import Profile
        from tools.nokia.training import run

        rng = Random(913)
        down, up = (bytes(rng.randrange(256) for _ in range(8192)) for _ in range(2))
        profile = Profile(showtime_superframes=48, aal5_down=(down,), aal5_up=(up,))
        from unittest.mock import patch
        from tools.nokia import training_reply

        with patch.object(training_reply, "_transmit", wraps=training_reply._transmit) as transmit:
            result, pilot = run(self.image, native_dispatch=dispatch, native_timers=True,
                                native_reverb=True, native_rate1=True, native_rate_ra=True,
                                native_rate2=True, native_rbg=True,
                                allow_nokia_pilot=True, shared_capabilities=True, noise=0.0002, profile=profile)
        self.assertEqual(pilot.expiries, [(t, 0x31335) for t in (150, 450, 750)])
        times = {name: sample for sample, name in result.trace}
        self.assertEqual(times["pilot timer complete"] - times["detected C-PILOT1"], 751 * N)
        self.assertEqual(times["R-REVERB1"], times["pilot timer complete"])
        self.assertEqual([(call.args[3], call.args[4]) for call in transmit.call_args_list],
                         [(0x2DDB4, 29), (0x2E1F4, 15), (0x2E030, 9), (0x2DC80, 512)])
        self.assertTrue(result.link_up, result.trace[-20:])
        self.assertEqual((result.rates["down_kbps"], result.rates["up_kbps"]),
                         (7616, 928 if dispatch else 1024))
        self.assertEqual(pilot.rate1_replies[0][1]["max_bits"], 14)
        self.assertTrue(pilot.messages.shared_capabilities)
        probe = pilot.bigi.probes[6]
        self.assertEqual(probe.caps, pilot.messages.caps)
        if dispatch:
            self.assertEqual(pilot.acquisition.decisions[-1], 11)
            self.assertEqual(pilot.dispatched[-13:], [
                "C-MESSAGES1", "R-RATES1 compare", "R-RATES1 sent",
                "MEDLEY arm", "MEDLEY complete", "R-RATES-RA sent",
                "C-MESSAGES-RA", "R-RATES2 sent", "C-MESSAGES2", "R-B&G sent",
                "RX completion", "TX completion", "SHOWTIME"])
            self.assertEqual(pilot.supervisor.tx_states, [1, 2, 3, 3])
            self.assertEqual(pilot.supervisor.path, [0, 1, 2, 0xFFFFFFFF])
            self.assertEqual(pilot.supervisor.state, 9)
            self.assertEqual(pilot.supervisor.prepared, ["rx", "tx"])
            self.assertEqual(pilot.final_messages.checks[-1].native_tones, (7, 29))
            gains = pilot.supervisor.gains.values
            self.assertEqual(len(gains), 256)
            self.assertEqual([k for k, gain in enumerate(gains) if gain], list(range(7, 30)))
            # With unity wire gain, the native coefficient also depends on
            # the constellation size (13 bits on 11/29, 14 on the rest).
            self.assertEqual(gains[7:30], [27208 if k in (11, 29) else 18935 for k in range(7, 30)])
            self.assertEqual([k for k, entry in enumerate(result.up_table[0], 1) if entry.bits],
                             list(range(7, 30)))
            for side, tables in (("rx", result.down_table), ("tx", result.up_table)):
                words = pilot.supervisor.maps[side]
                self.assertEqual(words[-1], 0xFC00)
                self.assertEqual([(w >> 10, w & 255) for w in words if 2 <= w >> 10 <= 15],
                                 sorted((e.bits, k) for k, e in enumerate(tables[0], 1) if e.bits))
            from struct import unpack_from
            for direction, source, length in (("rx", 0x3F0E8, 45), ("tx", 0x3F50C, 37)):
                self.assertEqual(pilot.supervisor.programs[direction],
                                 unpack_from(f"<{length}H", self.image, source + 2))
            self.assertEqual(pilot.supervisor.registers(), (68, 68))
            self.assertIn("*** start RUNTIME ***", pilot.native.log)
            from dmt import SYMBOL
            device = pilot.sachem
            import psd
            from tools.nokia.training_gain import coefficient, qam_scale
            feq = pilot.supervisor.feq
            self.assertEqual(len(pilot.feq_transfers) - feq.start, 3 * 256)
            self.assertEqual(len(feq.values), 256)
            for k, entry in enumerate(result.down_table[1], 1):
                if entry.bits:
                    inverse = device.tx.remote.eq.inverse[k]
                    self.assertEqual(inverse, feq.values[k] * qam_scale(entry))
                    seed = coefficient(pilot.feq_rows[k + 256])
                    self.assertLess(abs(inverse / seed - 1), 0.003)
            for side, path, table, parity, depth in (
                    ("C", device.downstream, result.down_table[1], 16, 32),
                    ("R", device.upstream, result.up_table[1], 8, 8)):
                self.assertEqual(path.frames, 68)
                buffer = path.framing.interleaved
                self.assertEqual((buffer.parity, buffer.depth), (parity, depth))
                self.assertEqual(path.sync_bins(table, 1), psd.sync_bins(side, table, 1))
            self.assertNotEqual(device.upstream.corrections[7], 1.0)
            self.assertEqual(len(pilot.reverb.uploads), 2)
            self.assertEqual(device.tx.stages, [1, 2, 3])
            self.assertEqual(device.tx.serial_bits, 464)
            self.assertEqual(device.tx.exchange_program[12], 0xC90A)
            self.assertEqual(times["R-REVERB4"] - times["R-MEDLEY"], 16384 * SYMBOL)
            self.assertEqual(times["R-MEDLEY"] - times["R-RATES1"], 464 * SYMBOL)
            self.assertEqual(device.drains, [
                ("R-RATES1 sent", 464), ("R-RATES-RA sent", 15),
                ("R-RATES2 sent", 9), ("R-B&G sent", 512)])
            self.assertEqual((device.rx_run, device.tx_run), (10, 10))
            self.assertEqual(device.symbols - device.tx_complete, 50)
            self.assertEqual(times["firmware approved showtime"] - times["R-SEGUE5"], 60 * SYMBOL)
            self.assertTrue(device.online)
            self.assertEqual(pilot.exchange.arm_symbol, 280)
            self.assertEqual(device.completions, [474, 25, 19, 522])
            self.assertIsNone(pilot.exchange.pending)
            self.assertEqual(pilot.exchange.resumed, [
                (0x2B4B0, 0x2DDB4), (0x2B2FA, 0x2E1F4),
                (0x2B4B0, 0x2E030), (0x2B4B0, 0x2DC80)])
            self.assertEqual(pilot.exchange.states, [0, 1, 2])
            self.assertEqual(pilot.messages.rate1_expiry.symbol, 474)
            self.assertEqual(probe.armed_control, 0xA07B)
            self.assertEqual(probe.measurement_events, 1)
            self.assertFalse(device.logging)
            self.assertEqual(device.logger_stopped - device.logger_started, 511)
            self.assertEqual(pilot.medley.symbols, 512)
            self.assertEqual(probe.supported, 3010)
        else:
            self.assertEqual(probe.supported, 3012)
        self.assertEqual(probe.reply.table[63].bits, 0)
        for direction, expected in ((result.downstream, down), (result.upstream, up)):
            self.assertEqual(direction["aal5_packets"], (expected,))
            self.assertEqual((direction["crc_errors"], direction["uncorrectable"]), (0, 0))
