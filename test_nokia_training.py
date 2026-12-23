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

    def test_router_ethernet(self):
        from struct import pack
        from tools.nokia.wrapper import boot_wrapper
        from tools.nz_pppoa import checksum

        router = bytes.fromhex("020000000011")
        peer = bytes.fromhex("020000000002")
        dst, src = bytes((192, 0, 2, 1)), bytes((192, 0, 2, 2))
        cfg = (b"system\r\neth\r\n ip address 192.0.2.1 255.255.255.0\r\n"
               b"vcc1\r\nvcc2\r\nvcc3\r\nvcc4\r\nvcc5\r\nvcc6\r\nvcc7\r\nvcc8\r\nvbridge\r\nmngtvcc\r\ncommon\r\n")
        raw = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        boot = (Path(ROM_DIR) / "1-Bxxxx110.R01").read_bytes()
        host = boot_wrapper(raw, boot=boot, board_selector=0x21, board_config=1,
                            startup_cfg=cfg, mac=router).host
        self.assertIn(b"Nokia Mrouter", host.console.output)
        modem = host.modem
        modem.activate()
        modem.advance(100)
        link = modem.host_link
        lan = link.ethernet
        arp = bytes.fromhex("0806000108000604")
        lan.send(b"\xff" * 6 + peer + arp + b"\x00\x01" + peer + src + bytes(6) + dst)
        modem.advance(50)
        self.assertIn((peer + router + arp + b"\x00\x02" + router + dst + peer + src).ljust(60, b"\0"),
                      lan.outgoing)
        # Exercise both 16-entry rings across wrap, including short/odd payloads.
        replies = []
        for seq in range(20):
            data = pack(">HH", 0x1122, seq) + bytes(range(17 + seq))
            icmp = b"\x08\0\0\0" + data
            ip = pack(">BBHHHBBH", 0x45, 0, len(icmp) + 20, seq, 0, 64, 1, 0) + src + dst
            ip = ip[:10] + pack(">H", checksum(ip)) + ip[12:]
            lan.send(router + peer + b"\x08\0" + ip + icmp[:2] + pack(">H", checksum(icmp)) + data)
            modem.advance(20)
            replies.append(data)
        modem.advance(100)
        actual = []
        for frame in lan.outgoing:
            if frame[:14] != peer + router + b"\x08\0":
                continue
            ip = frame[14:34]
            self.assertEqual((ip[9], ip[12:], checksum(ip)), (1, dst + src, 0))
            icmp = frame[34:14 + int.from_bytes(ip[2:4], "big")]
            self.assertEqual((icmp[:2], checksum(icmp)), (bytes(2), 0))
            actual.append(icmp[4:])
        self.assertEqual(actual, replies)
        self.assertEqual((lan.received, lan.events), (21, 0))
        vm = link.exceptions.vm
        self.assertEqual(int.from_bytes(vm.mem_read(0x406ed8, 4), "big"), 21)
        self.assertEqual(int.from_bytes(vm.mem_read(0x406f00, 4), "big"), lan.sent)

    def test_uploaded_receiver_startup(self):
        from gdmt_init import Profile
        from tools.nokia.wrapper import boot_wrapper
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import StartupReceiver
        from tools.nokia.training import run

        raw = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        boot = (Path(ROM_DIR) / "1-Bxxxx110.R01").read_bytes()
        handoff = boot_wrapper(raw, board_selector=0x21, boot=boot, board_config=0, monitor_input=b"mo\rexit\r")
        self.assertEqual((handoff.entry, handoff.stack), (0x2000, 0x7ffff0))
        self.assertEqual(handoff.reloads, (125000, 125000))
        host = handoff.host
        self.assertEqual((host.pc, host.boot_version, host.flash_ids), (0x12b350, 2, (0x89, 0xaa) * 2))
        self.assertFalse(host.console.input)
        self.assertIn(b"Nokia Mboot", host.console.output)
        self.assertIn(b"mon-a>exit\r\n", host.console.output)
        self.assertIn(b"entry-in-self-extr       0x00270104\r\n", host.console.output)
        self.assertIn(b"Nokia Mbridge", host.console.output)
        self.assertIn(b"login-id: ", host.console.output)
        host.console.runtime_input.extend(b"X")
        self.assertGreater(host.ticks, 0)
        self.assertGreater(host.syscalls, 62)
        self.assertEqual(host.commands[:4], (0x8001, 0x91, 0x691, 0x41))
        self.assertEqual(host.commands[4:], (0x8001, 0x8001, 0x851, 0x41, 0x641, 0x341, 0x91))
        upload = host.upload
        self.assertEqual((upload.slot, upload.batches, upload.settings), (1, (3, 541), (2, 2)))
        self.assertEqual(upload.diagnostic.status, 0x82)
        self.assertEqual(upload.modem, self.image)
        quiet = StartupReceiver(Modem(upload.modem, mailbox=upload.mailbox))
        for _ in range(1200):
            self.assertFalse(quiet((0.0,) * 256))
        self.assertGreater(quiet.modem.dsp.windows, 3)

        from tools.nokia.modem import MAILBOX
        self.assertEqual(host.modem.cpu.mem_read(MAILBOX, 1), b"\x03")
        self.assertEqual(host.modem.cpu.mem_read(MAILBOX + 0x4a, 3), b"\x01\x00\x00")
        receiver = StartupReceiver(host.modem)
        writes = []
        store_word = receiver.modem.dsp.write

        def record_row(offset, value):
            if receiver.power_at and offset in (6, 14) and value & 0xc000 == 0x8000:
                writes.append((receiver.modem.ticks, offset, value & 0x3fff))
            store_word(offset, value)

        receiver.modem.dsp.write = record_row
        from tools.nokia.modem_dsp import Sachem
        startup = Sachem()
        advance = receiver.advance_grid

        def capture_startup():
            if receiver.quiet_periods == 1:
                startup.memory[:] = receiver.modem.dsp.memory
            return advance()

        receiver.advance_grid = capture_startup
        from unicorn import UC_HOOK_CODE
        decoded = []

        def observe_octet(cpu, address, size, data):
            decoded.append(cpu.reg_read(receiver.modem.arm.UC_ARM_REG_R1))

        receiver.modem.cpu.hook_add(UC_HOOK_CODE, observe_octet, begin=0x24840, end=0x24840)
        down = bytes(range(256))
        up = down[::-1]
        from unittest.mock import patch
        profile = Profile(aal5_down=(down,), aal5_up=(up,), showtime_superframes=64,
                          eoc_script=(("read", 0),))
        with patch("tools.nokia.ghs.NativeHandshake", side_effect=AssertionError("second ARM CPU")):
            result, pilot = run(upload.modem, remote_tones_detector=receiver, profile=profile,
                                native_dispatch=True, rms_pilot=True, native_indicators=True)
        self.assertTrue(result.showtime, result.trace[-20:])
        self.assertEqual(result.downstream["aal5_packets"], (down,))
        self.assertEqual(result.upstream["aal5_packets"], (up,))
        self.assertEqual(result.oam["C"]["eoc"], [(("read", 0), b"\x0f\x00ALCB\x00\x00")])
        self.assertEqual(receiver.windows, [(117, 128, 32), (154, 128, 32),
                                            (167, 128, 16), (470, 64, 16)])
        self.assertEqual((receiver.pilot_at, receiver.monitor_at), (3005, 3009))
        self.assertEqual(receiver.pilot_callbacks, [3159, 3459, 3759])
        self.assertTrue(receiver.quiet_complete())
        self.assertEqual(receiver.quiet_periods, 3234)
        self.assertEqual(receiver.modem.dsp.windows, 9)
        self.assertEqual(receiver.modem.dsp.sampled, set(range(38, 256)))
        self.assertEqual(receiver.analysis_windows, [(855, 3957, 16), (1407, 4085, 256),
                                                     (5076, 4936, 256)])
        self.assertEqual([period for period, _ in receiver.analysis_events], [1152, 4736, 6272])
        self.assertEqual(sorted(row for t, port, row in writes if t == 4936 and port == 6),
                         list(range(256, 512)))
        self.assertEqual(sorted(row for t, port, row in writes if t == 5222 and port == 14),
                         list(range(2048, 2176)))
        self.assertEqual((receiver.reverb_at, receiver.power_at), (3885, 3944))
        self.assertEqual(receiver.power_periods, 256)
        dsp = receiver.modem.dsp
        self.assertEqual((receiver.tx_done_at, receiver.showtime_at), (10250, 10300))
        self.assertEqual(receiver.state, 9)
        self.assertEqual(host.console.rx_irqs, 1)
        self.assertIn(b"login-id: X", host.console.output)
        link = receiver.modem.host_link
        self.assertTrue(any(command == 0x31 and tick > receiver.showtime_at
                            for tick, command in link.commands))
        self.assertIn(0x13, link.replies)
        self.assertIn(0x12, link.replies)
        self.assertGreater(receiver.modem.ticks, receiver.showtime_at + 1000)
        self.assertEqual(receiver.modem.output_events, [(10499, 0x8000), (10999, 0)])
        self.assertEqual(receiver.statistics_samples, [0])
        self.assertEqual(receiver.statistics_samples, pilot.supervisor.statistics.samples)
        receiver.statistics_irq(7)
        self.assertEqual(receiver.statistics_samples[-1], 7)
        self.assertEqual(dsp.word(0x541a), 0)
        self.assertEqual((dsp.word(0x20e), dsp.word(0x24e)), (68, 68))
        self.assertEqual((dsp.word(0x102), dsp.word(0x12a)), (0xdf2, 0xc0))
        for side, base in (("rx", 0x1400), ("tx", 0x3800)):
            words = pilot.supervisor.maps[side]
            self.assertEqual(words, tuple(dsp.word(base + 2*i) for i in range(len(words))))
        from struct import unpack_from
        for side, address, count in (("rx", 0x3f0e8, 45), ("tx", 0x3f50c, 37)):
            self.assertEqual(pilot.supervisor.programs[side],
                             unpack_from(f"<{count}H", upload.modem, address + 2))
        self.assertEqual((receiver.medley_start, receiver.medley_end), (6202, 6706))
        self.assertEqual((receiver.medley_count, pilot.sachem.measurement_symbols), (2048, 2048))
        self.assertEqual(len(receiver.adaptive), 30)
        self.assertEqual(pilot.rate_ra_replies[0][1]["bmax"], 2908)
        self.assertEqual(pilot.rate_ra_replies[0][1]["attenuation"], 13)
        self.assertEqual(receiver.rate1_batches, [16] * 67)
        self.assertEqual(receiver.rate1, pilot.rate1_replies[0][0])
        self.assertEqual(receiver.adaptive_batches, [16] * 7 + [18])
        self.assertEqual(receiver.final_batches, [16] * 3 + [25])
        self.assertEqual(pilot.rate2_replies[0][1]["bmax"], 3018)
        from tools.nokia.training_medley import NativeMedley
        for banks, wire in ((receiver.rate2, pilot.rate2_replies[0][0]),
                            (receiver.bits_gains, receiver.reply.wire)):
            self.assertEqual(banks[::2], banks[1::2])
            self.assertEqual(bytes(map(NativeMedley._pair_swap, banks[::2])), wire)
        self.assertEqual(tuple(dsp.word(i) for i in (0x21a, 0x21c, 0x216)), (10, 4, 36))
        self.assertEqual(len(dsp.power_reads), 241)
        for k in (40, 64, 255):
            self.assertIn(k, dsp.power_reads)
            address = 0x1c00 + (k - 3) * 4
            power = (dsp.word(address) << 16) | dsp.word(address + 2)
            self.assertEqual(power, round(receiver.powers[k] / 256))
            self.assertGreater(power, 0)
        self.assertEqual((receiver.closed_at, receiver.rx_at), (167, 550))
        # Startup timestamps use the beginning of a block, the RTOS its end.
        self.assertGreaterEqual(pilot.handshake[0].startup.trace[1][0], receiver.rx_at + 49)
        guest = receiver.modem
        from tools.nokia.training_reverb import boot_reverb
        self.assertEqual(boot_reverb(startup), pilot.reverb.samples)
        # The booted table starts at tone 5. Flip the I sign on tone 7.
        row = startup.word(0x3804)
        startup.write(0x3804, row ^ 0x200)
        self.assertNotEqual(boot_reverb(startup), pilot.reverb.samples)
        startup.write(0x3804, row)
        self.assertEqual(len(receiver.bursts), 6)
        self.assertTrue(all(words == (0,) * 9 for _, words in receiver.bursts[:3]))
        self.assertEqual(receiver.bursts[3], (693, (0,) * 6 + (0xfffc, 0xffff, 0xffff)))
        self.assertTrue(all(any(words) for _, words in receiver.bursts[4:]))
        self.assertEqual(receiver.galf_at, 799)
        self.assertEqual(decoded, [0x81, 0x81, 0x7e])
        self.assertEqual(receiver.flag_at, 845)
        self.assertEqual(receiver.clr_at, 1360)
        self.assertEqual([(tick, len(frame)) for tick, frame in receiver.transmissions],
                         [(1360, 40), (2270, 10), (2431, 16), (2775, 8)])
        self.assertEqual(receiver.completions, [1956, 2431, 2668, 2906])
        self.assertFalse(guest.dsp.tx_fifo)
        remote, central = pilot.handshake
        self.assertEqual(remote.negotiation.octets[0], ("nokia", bytes.fromhex(
            "03 01 0f 00 41 4c 43 42 00 00 c0 80 84 89 d2 da "
            "01 0e 0f 00 41 4c 43 42 81 89 01 17 c0 01 07 c0")))
        self.assertEqual([entry for entry in central.negotiation.trace if entry[1] == "rx"],
                         [(1955, "rx", "CLR"), (2430, "rx", "ACK(1)"),
                          (2652, "rx", "MS"), (2875, "rx", "R-GALF2")])
        self.assertEqual([msg for side, msg in remote.negotiation.octets if side == "nokia"][1:],
                         [bytes.fromhex("10 01"), bytes.fromhex("00 01 80 80 80 81 d2")])
        self.assertEqual(pilot.handshake[0].startup.trace[-1], (845, "R-FLAG1", "ready"))
        self.assertEqual((guest.dsp.word(0x122), guest.dsp.word(0x13a)), (1, 1))
        self.assertIn((799, "R-FLAG1", "wait_c_flag"), pilot.handshake[0].startup.trace)
        self.assertEqual(guest.dsp.word(0x11a), 4)
        self.assertEqual(guest.dsp.read(0xd00) & 2, 2)
        with self.assertRaisesRegex(RuntimeError, "underflow"):
            guest.dsp.read(0xd02)

    def test_booted_rejects_corrupt_final_allocation(self):
        from gdmt_init import Profile
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import StartupReceiver
        from tools.nokia.training import run

        receiver = StartupReceiver(Modem(self.image))
        result, pilot = run(self.image, remote_tones_detector=receiver, native_dispatch=True,
                            profile=Profile(faults=frozenset({"C-B&G"})))
        self.assertFalse(result.showtime)
        self.assertEqual(receiver.final_outcome, "invalid")
        self.assertIn("rejected final training", result.remote_reason)
        self.assertIsNone(receiver.bits_gains)
        self.assertFalse(pilot.sachem.online)

    def test_booted_echo_with_original_pilot(self):
        from gdmt_init import Profile
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import StartupReceiver
        from tools.nokia.training import run

        receiver = StartupReceiver(Modem(self.image))
        packets = (bytes(range(256)),)
        profile = Profile(showtime_superframes=6, r_echo_canceller=True, hybrid_echo=((4, 0.02),),
                          aal5_up=packets, aal5_down=packets)
        result, pilot = run(self.image, remote_tones_detector=receiver, native_dispatch=True,
                            allow_nokia_pilot=True, profile=profile)
        self.assertTrue(result.showtime, result.trace[-20:])
        self.assertEqual(receiver.state, 9)
        self.assertEqual(receiver.reply.pilot_gain, receiver.reply.original_pilot_gain)
        self.assertEqual(result.downstream["aal5_packets"], packets)
        self.assertEqual(result.upstream["aal5_packets"], packets)
        self.assertEqual(pilot.sachem.tx.stages, [1, 2, 3])

    def test_booted_eoc_crc_commands(self):
        from gdmt_init import Profile
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import StartupReceiver
        from tools.nokia.training import run

        receiver = StartupReceiver(Modem(self.image))
        script = (("command", "REQCOR"), ("pause", 60), ("command", "REQEND"),
                  ("command", "NOTCOR"), ("pause", 60), ("command", "RTN"))
        result, pilot = run(self.image, remote_tones_detector=receiver, native_dispatch=True,
                            rms_pilot=True, native_indicators=True, statistics_period_ms=17,
                            profile=Profile(showtime_superframes=24, eoc_script=script))
        self.assertTrue(result.showtime, result.trace[-20:])
        self.assertEqual(result.oam["C"]["eoc"], [(op, "done") for op in script])
        # Three replies are required. Two more requests are already in flight
        # when the third echo arrives. The guest dispatches copies 3, 4 and 5.
        self.assertEqual(result.oam["R"]["executed"], [7]*3 + [8]*3 + [11]*3 + [240]*3)
        self.assertEqual(result.oam["R"]["latched"], [])
        self.assertGreater(result.upstream["crc_errors"], 0)
        self.assertGreater(result.downstream["crc_errors"], 0)
        self.assertFalse(pilot.supervisor.indicators.corrupt_crc)
        self.assertFalse(receiver.modem.dsp.eoc_rx)
        self.assertFalse(receiver.modem.dsp.eoc_tx)

    def test_continuous_tones_do_not_trigger_galf(self):
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import StartupReceiver

        guest = Modem(self.image)
        receiver = StartupReceiver(guest)
        block = tuple(sum(.1 * cos(tau * k * j / 256) for k in (40, 56, 64))
                      for j in range(256))
        for _ in range(3000):
            if receiver(block):
                break
        self.assertIsNotNone(receiver.rx_at)
        with self.assertRaisesRegex(RuntimeError, "held in reset"):
            guest.receive_words([0])
        for _ in range(1500):
            self.assertFalse(receiver.galf(block))
        self.assertGreater(len(receiver.bursts), 6)
        self.assertEqual(guest.dsp.word(0x11a), 4)

    def test_reset_interrupt_and_line_setup(self):
        from unittest.mock import patch
        from tools.nokia.modem import Modem
        from tools.nokia.modem_dsp import Sachem

        # Start before the reset vector, including host command 3 and the
        # guest RTOS. Record writes at the device, before command completion.
        original = Sachem.write
        writes = []

        def record(device, offset, value):
            if 0x100 <= offset < 0x170 or offset in (0x20e, 0x24e) or 0xc00 <= offset < 0xc46:
                writes.append((offset, value))
            original(device, offset, value)

        for selector in (0x7a, 0x7c):
            with self.subTest(selector=selector), patch.object(Sachem, "write", record):
                writes.clear()
                modem = Modem(self.image, selector=selector)
                modem.activate()
                modem.wait_logger()
                self.assertEqual(writes, [
                    (0x11a, 0), (0x14a, 0), (0x11a, 0), (0x11a, 0),
                    (0xc42, 0), (0xc04, 0xffff), (0x102, 0xc7c),
                    (0x24e, 127), (0x20e, 127), (0xc44, 0x7bc), (0x12a, 0x80),
                ])

    def test_arm_timer_and_sachem_clocks(self):
        from struct import pack, unpack
        from unittest.mock import patch
        from tools.nokia.modem import Modem, TIMER
        from tools.nokia.modem_dsp import BASE, SIZE

        run, write = Modem._run, Modem._write
        self.assertEqual(unpack("<I", self.image[0x414bc:0x414c0]), (4416,))

        def boot(reload):
            timer, dsp = [], []

            def start(modem, pc):
                # Change only the in-memory RTOS configuration before reset.
                if pc == 4 and reload != 4416:
                    modem.cpu.mem_write(0x414bc, pack("<I", reload))
                return run(modem, pc)

            def record(modem, cpu, kind, address, size, value, data):
                if TIMER <= address < TIMER + 16:
                    timer.append((modem.pc, address - TIMER, value))
                if BASE <= address < BASE + SIZE:
                    dsp.append((address - BASE, value))
                write(modem, cpu, kind, address, size, value, data)

            with patch.object(Modem, "_run", start), patch.object(Modem, "_write", record):
                modem = Modem(self.image)
                modem.activate()
                modem.wait_logger()
                self.assertEqual(timer, [(0x216a, 8, reload), (0x2178, 0, 0x48c0)])
                self.assertEqual(unpack("<I", modem.cpu.mem_read(0x3d6bc, 4))[0], modem.ticks)
                return modem.ticks, dsp

        ticks, writes = boot(4416)
        self.assertGreater(ticks, 0)
        self.assertEqual([(a, v) for a, v in writes if 0x260 <= a <= 0x27a],
                         [(0x26a, 1), (0x26e, 0x184), (0x26e, 0x194), (0x26e, 0x1b4)] * 2)
        # At equal numbers of injected expirations, compare every SACHEM write.
        self.assertEqual(boot(2208), (ticks, writes))

    def test_dpll_sources(self):
        from struct import pack, unpack
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from types import SimpleNamespace

        n = NativeHandshake(self.image)
        pilot = SimpleNamespace(native=n, queue=n._alloc(4))
        irq = Interrupt(pilot)
        itf = n._alloc(0x200)
        caps = n._alloc(0x224)
        n._w32(itf + 8, caps)
        # Stub the board callback at 0xe020 and complete the codec command.
        board = n._alloc(0x48)
        n._w32(itf + 0x10c, board)
        n._w32(board, board)
        n._w32(board + 0x44, 0x5e001)
        n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=0x5e000, end=0x5e000)
        codec = irq.bank + 0xb60
        n.cpu.hook_add(UC_HOOK_MEM_READ, lambda *_: irq.wr(0xb60, 0xdb), begin=codec, end=codec)
        with irq.installed(itf):
            pll = n._call(0xdef4, 0, itf)
            self.assertEqual(n._r32(pll + 0x34), 0x26e // 2)
            for overlay, gains in ((0, (0x1e8, 0x60bf)), (1, (0x14f, 0x416e))):
                n.cpu.mem_write(caps + 0x220, pack("<H", overlay << 9))
                irq.wr(0x26e, 0xffff)
                n._call(0xdfe4, pll)
                self.assertEqual(unpack("<HH", n.cpu.mem_read(pll + 0x68, 4)), gains)
                self.assertEqual(irq.rd(0x26e), 0x1b4)
                n._call(0xe0d4, pll)
                self.assertEqual((irq.rd(0x260), irq.rd(0x262)), gains)
                self.assertEqual(irq.rd(0x26a) & 1, 0)
                self.assertEqual(irq.rd(0x26e), 0x1b4)

            # Exercise both polarities with each unrelated bit set alone.
            for bit in range(16):
                for setter, mask in ((0xe09c, 16), (0xe0b8, 32)):
                    irq.wr(0x26e, 1 << bit)
                    n._call(setter, pll, 0)
                    self.assertEqual(irq.rd(0x26e), (1 << bit) | mask)
                    n._call(setter, pll, 1)
                    self.assertEqual(irq.rd(0x26e), (1 << bit) & ~mask)

    def test_sachem_line_divider(self):
        from itertools import product
        from struct import pack
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        itf = n._r32(pilot.training + 4)
        irq = Interrupt(pilot)
        rate = n._alloc(0x50)
        with irq.installed(itf):
            line = n._call(0x18244, 0, itf)
            self.assertEqual(n._r32(line + 0x14), 0xc0c // 2)
            # RxTcLayer::setCellFunctions. The capability getter at
            # 0xc3f4 reads version mode from itf[8] + 8 + 0x20c.
            caps = n._alloc(0x218)
            n._w32(itf + 8, caps)
            for version, a, b, c, d in product((0, 1), repeat=5):
                n._w32(caps + 0x214, version)
                n._call(0x18338, line, a, b, c, stack=(d,))
                expected = 2 | a | (b << 8) | (c << 5) | (d << 2) | ((1 - version) << 12)
                self.assertEqual(irq.rd(0xc00), expected)
            n._call(0x18314, line)
            n._call(0x1839c, line, rate)
            self.assertEqual(irq.rd(0xc04), 0xffff)
            # Synthetic rate entries exercise both maxima and the two
            # thresholds independently. The double at 0x18414 is word-swapped.
            for fast, interleaved, span in ([(0, k, 1) for k in range(1, 256)] +
                                            [(53, 1, 1), (54, 1, 1), (54, 53, 2),
                                             (54, 54, 2), (54, 119, 2), (0, 238, 8)]):
                n.cpu.mem_write(rate + 0x10, pack("<BxHxB", fast, interleaved, span))
                n._call(0x1839c, line, rate)
                self.assertEqual(irq.rd(0xc04), int(57634.32 / max(fast, interleaved)) - 1)
                flags = int(fast <= 53) | (int(interleaved * span <= 106) << 1)
                self.assertEqual(irq.rd(0xc06), flags)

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
            timers = []

            def periodic(cpu, *_):
                timers.append((cpu.reg_read(n.arm.UC_ARM_REG_R2), cpu.reg_read(n.arm.UC_ARM_REG_R3)))
                n._return()

            n.cpu.hook_add(UC_HOOK_CODE, periodic, begin=0x197f8, end=0x197f8)
            for pc in (0x1975c, 0x198a4, 0x7154, 0x1afc4):
                n.cpu.hook_add(UC_HOOK_CODE, lambda *_: n._return(), begin=pc, end=pc)
            with irq.installed(itf):
                for p, addr in ((eoc+0x107c, 0x612), (eoc+0x1074, 0x610), (eoc+0x106c, 0x140),
                                (eoc+0x1084, 0x618), (aoc+0x120, 0x60e), (aoc+0x128, 0x60a),
                                (logger+0xc88, 0x600), (sender+0x408c, 0x502)):
                    n._call(0x17100, p, itf, addr)
                for i, addr in enumerate((0x500, 0x508, 0x518, 0x51a)):
                    n._call(0x17100, sender + 0x406c + 8*i, itf, addr)
                n._call(0x2b7d4, alarm)
                self.assertEqual(timers, [(0x2b8f5, 500)])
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

    def test_arm_eoc_crc_suppression(self):
        from struct import pack, unpack
        from types import SimpleNamespace
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_runtime import RuntimeStatistics
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        irq = Interrupt(pilot)
        itf = n._r32(pilot.training + 4)
        port = n._alloc(0x6cdc)
        n._w32(itf + 0x40, port)
        for offset in (0x70, 0x74, 0x84):
            obj = n._alloc(0x100)
            n._w32(itf + offset, obj)
            n._w32(obj + 4, itf)
            n._w32(obj + 8, 2)
        rx = n._r32(itf + 0x70)
        report = n._alloc(48)
        with irq.installed(itf):
            tx = port + 0x2578
            n._call(0x17100, tx + 0x40f8, itf, 0x502)
            n._call(0x17100, tx + 0x4108, itf, 0x51e)
            n._call(0x10648, tx, 0, 1)
        stats = RuntimeStatistics(SimpleNamespace(n=n, itf=itf, irq=irq))
        with irq.installed(itf):
            n._call(0x5e24)
            n._call(0x159c8, stats.stats)
        stats.start()

        def sample(fast, interleaved, expected):
            irq.wr(0x5418, fast)
            stats.sample(interleaved)
            self.assertEqual(unpack("<H", n.cpu.mem_read(stats.stats + 0x66, 2))[0], fast)
            self.assertEqual(stats.samples[-1], interleaved)
            self.assertEqual((n._r32(0x3f630), n._r32(0x3f65c)), (fast, interleaved))
            n._call(0x15e6c, stats.stats, report)
            self.assertEqual(unpack("<HH", n.cpu.mem_read(report + 4, 4)), expected)
            self.assertEqual((n._r32(0x3f668), n._r32(0x3f670)), (len(stats.samples),) * 2)

        n.cpu.mem_write(port + 0x6cd4, pack("<H", 0x1a03))
        stats.crc_command(7)  # Generate corrupt TX CRCs without suppressing RX.
        self.assertEqual(irq.rd(0x502) & 3, 3)
        sample(5, 7, (5, 7))
        stats.crc_command(0x0b)
        stats.crc_command(8)
        self.assertEqual(irq.rd(0x502) & 3, 0)
        for _ in range(17):
            sample(58, 59, (5, 7))
        stats.crc_command(0x0d)
        sample(1, 2, (6, 9))

        # Before 0x1a03, the selected RX row bypasses the ignore flag.
        n.cpu.mem_write(port + 0x6cd4, pack("<H", 0x1a01))
        stats.crc_command(0x0b)
        n.cpu.mem_write(rx + 0x15, bytes([15]))
        sample(5, 7, (6, 16))
        n.cpu.mem_write(rx + 0x15, bytes([16]))
        sample(5, 7, (6, 16))
        stats.crc_command(7)
        stats.crc_command(0xf0)
        self.assertEqual(irq.rd(0x502) & 3, 0)
        n.cpu.mem_write(rx + 0x15, bytes([15]))
        sample(5, 7, (11, 23))

        # The gate is sampled when the callback runs. It does not split
        # an in-progress hardware count when an EOC command arrives.
        n.cpu.mem_write(port + 0x6cd4, pack("<H", 0x1a03))
        irq.wr(0x5418, 0)
        for sync in range(1, 119):
            stats.pending_errors += 1
            if sync == 58:
                stats.crc_command(0x0b)
            if sync == 117:
                stats.crc_command(0x0d)
            stats.superframe()
        self.assertEqual(stats.sample_syncs, [59, 118])
        self.assertEqual(stats.samples[-2:], [59, 59])
        n._call(0x15e6c, stats.stats, report)
        self.assertEqual(unpack("<HH", n.cpu.mem_read(report + 4, 4)), (11, 23 + 59))

    def test_arm_statistics_interval_accounting(self):
        from struct import unpack
        from tools.nokia.ghs import NativeHandshake
        from tools.nokia.training_irq import Interrupt
        from tools.nokia.training_timers import TimedPilot

        n = NativeHandshake(self.image)
        pilot = TimedPilot(n)
        irq = Interrupt(pilot)
        itf = n._r32(pilot.training + 4)
        n._w32(itf + 0x40, n._alloc(0x7000))
        for offset in (0x70, 0x74, 0x84):
            obj = n._alloc(0x100)
            n._w32(itf + offset, obj)
            n._w32(obj + 4, itf)
            n._w32(obj + 8, 2)
        report = n._alloc(0x30)

        def counts():
            return unpack("<4I", n.cpu.mem_read(0x3f668, 16))

        with irq.installed(itf):
            stats = n._call(0x15928, 0, itf)
            n._w32(itf + 0x80, stats)
            n._call(0x5e24)
            n._call(0x159c8, stats)

            def sample(a, b, errors):
                irq.wr(0xc0c, a << 15)
                irq.wr(0xc10, b << 15)
                irq.wr(0x541a, errors)
                n._call(0x15a68, stats)

            sample(0, 0, 99)  # inhibited
            sample(1, 1, 0)   # neither path has started
            self.assertEqual(counts(), (0, 0, 0, 0))
            sample(0, 0, 0)
            for i in range(1, 22):
                sample(1, 0, 28)
                self.assertEqual(counts(), (1, i, 1 + i, 0))
            sample(0, 1, 1)
            self.assertEqual(counts(), (2, 21, 22, 1))
            n._call(0x15e6c, stats, report)
            self.assertEqual(n.cpu.mem_read(report, 0x30), n.cpu.mem_read(stats + 8, 0x30))
            self.assertEqual(unpack("<24H", n.cpu.mem_read(report, 0x30)),
                             (0,) * 3 + (21 * 28 + 1,) + (0,) * 14 + (255,) * 6)
            # Same BER field order as ITeX. Only the clear-bit path
            # adds its word to the separate ARM running total.
            irq.wr(0xc0e, 123)
            irq.wr(0xc12, 456)
            for a, b, totals in ((1, 0, (0, 456)), (0, 1, (123, 456)),
                                 (1, 1, (123, 456)), (0, 0, (246, 912))):
                sample(a, b, 0)
                n._call(0x15e6c, stats, report)
                self.assertEqual(unpack("<HH", n.cpu.mem_read(report + 20, 4)), (456, 123))
                self.assertEqual((n._r32(0x3f614), n._r32(0x3f640)), totals)
            n._call(0x5e24)
            self.assertEqual(counts(), (0, 0, 0, 0))

    def test_runtime_crc_irq_and_indicator(self):
        from types import SimpleNamespace
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        from gdmt_data import crc8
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
        # Watch both DSTU symbol/sync counter pairs through construction,
        # subscription, startup inhibit and consecutive statistics IRQs.
        timing_reads = []
        timing_hooks = [
            n.cpu.hook_add(UC_HOOK_MEM_READ,
                           lambda cpu, op, addr, *args: timing_reads.append(addr - irq.bank),
                           begin=irq.bank + offset, end=irq.bank + offset + 3)
            for offset in (0x212, 0x252)
        ]
        stats = RuntimeStatistics(SimpleNamespace(n=n, itf=itf, irq=irq))
        reads, setup = [], []
        read_hook = n.cpu.hook_add(UC_HOOK_MEM_READ, lambda *args: reads.append(irq.rd(0x541a)),
                                   begin=irq.bank + 0x541a, end=irq.bank + 0x541b)
        setup_hook = n.cpu.hook_add(UC_HOOK_MEM_WRITE, lambda cpu, op, a, s, v, *_: setup.append((a-irq.bank, v)),
                                    begin=irq.bank, end=irq.bank + 0x54ff)
        with irq.installed(itf):
            n._call(0x159c8, stats.stats)
        n.cpu.hook_del(setup_hook)
        self.assertEqual(setup, [(0x14a, 0x10)])
        # The ARM dispatcher indexes 12-byte entries by group and bit.
        slot = irq.irq + 8 + 12 * (8 * 16 + 4)
        self.assertEqual((n._r32(slot), n._r32(slot + 4), n.cpu.mem_read(slot + 8, 1)[0]),
                         (stats.stats, 0x15a69, 8))
        irq.wr(0x541a, 9)
        stats.start()
        self.assertEqual(reads, [])
        writes = []
        hook = n.cpu.hook_add(UC_HOOK_MEM_WRITE, lambda cpu, op, addr, *args: writes.append(addr - irq.bank),
                              begin=irq.bank, end=irq.bank + 0x54ff)
        try:
            for bad in faults:
                stats.sample(bad)
                self.assertEqual(reads, stats.samples)
                self.assertEqual(irq.rd(0x14a), 0x10)
        finally:
            n.cpu.hook_del(hook)
            for timing_hook in timing_hooks:
                n.cpu.hook_del(timing_hook)
        self.assertEqual(timing_reads, [])
        self.assertEqual(writes, [])
        self.assertEqual(stats.samples, [0, 1, 0])
        self.assertEqual(bytes(n.cpu.mem_read(stats.stats + 14, 2)), b"\x01\x00")
        self.assertEqual(irq.events.count("statistics"), 3)
        # Five CRC failures in one interval. No comparison is needed
        # for the clock to advance, as during a signal outage.
        runtime.statistics = stats
        for i in range(58):
            if i < 5:
                runtime.update(payload)
                runtime.check(crc8(payload) ^ 1)
            stats.superframe()
        self.assertEqual(stats.pending_errors, 5)
        self.assertEqual(len(stats.samples), 3)
        stats.superframe()
        self.assertEqual(stats.elapsed_ms, 3)
        self.assertEqual(stats.pending_errors, 0)
        n.cpu.hook_del(read_hook)
        self.assertEqual(reads, [0, 1, 0, 5])
        self.assertEqual(stats.samples[-1], 5)
        self.assertEqual(bytes(n.cpu.mem_read(stats.stats + 14, 2)), b"\x06\x00")
        for _ in range(1000 - 59):
            stats.superframe()
        self.assertEqual(stats.samples[3:], [5] + [0] * 16)
        self.assertEqual(stats.sample_syncs[:6], [59, 118, 177, 236, 295, 353])
        self.assertEqual(stats.sample_syncs[-1], 1000)
        self.assertEqual(stats.elapsed_ms, 0)
        with irq.installed(itf):
            n._call(0x15e80, stats.stats)
        self.assertFalse(irq.rd(0x14a) & 0x10)

        # Give the real callback one CRC anomaly per sync. Over 17 s,
        # only the time-based model alternates 58- and 59-CRC batches.
        for period, batches in ((1000, [59] * 5 + [58] + [59] * 5 + [58] + [59] * 4 + [58]),
                                (986, [58] * 17), (1003, [59] * 16), (1020, [60] * 16)):
            with self.subTest(period=period):
                stats = RuntimeStatistics(SimpleNamespace(n=n, itf=itf, irq=irq), period)
                with irq.installed(itf):
                    n._call(0x159c8, stats.stats)
                stats.start()
                for _ in range(1000):
                    stats.pending_errors += 1
                    stats.superframe()
                self.assertEqual(stats.samples, batches)
                self.assertEqual(stats.sample_syncs[-1], sum(batches))
                self.assertEqual(stats.pending_errors, 1000 - sum(batches))
                with irq.installed(itf):
                    n._call(0x15e80, stats.stats)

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

    @unittest.skipUnless(os.environ.get("DSL_CPE_FIXTURES"), "requires archived drivers")
    def test_dstu_showtime_schedules(self):
        from struct import unpack_from
        import zlib

        def schedule(blob, offset, length, order="<"):
            self.assertEqual(unpack_from(order + "H", blob, offset)[0], length)
            return unpack_from(f"{order}{length}H", blob, offset + 2)

        def c9(words):
            return [(i, w & 255) for i, w in enumerate(words) if w >> 8 == 0xc9]

        tx = schedule(self.image, 0x3f50c, 37)
        rx = schedule(self.image, 0x3f0e8, 45)
        self.assertEqual(c9(tx), [(7, 0), (15, 68)])
        self.assertEqual(c9(rx), [(11, 0), (17, 68), (38, 68)])
        root = Path(os.environ["DSL_CPE_FIXTURES"]) / "legacy"
        for name, start, receive in (
            ("itex/itex1483-2.4.16.o", 0xaaa00, 0xaaa4c),
            ("itex/itex1577-2.4.16.o", 0xaac80, 0xaaccc),
            ("ni200/ITeXWANA.sys", 0x5e838, 0x5e888),
        ):
            with self.subTest(driver=name):
                blob = (root / "nokia" / name).read_bytes()
                self.assertEqual(schedule(blob, start, 37), tx)
                self.assertEqual(rx[6], 0xe121)
                self.assertEqual(schedule(blob, receive, 45), rx[:6] + (0xe101,) + rx[7:])

        khds = (root / "alcatel-ethernet/unpacked/KHDSAA3.281").read_bytes()
        blob = zlib.decompress(khds[0x12d:])
        self.assertEqual(schedule(blob, 0x1d40ea, 37, ">"), tx)
        self.assertEqual(c9(schedule(blob, 0x1d413a, 67, ">")), [(23, 0), (29, 68), (60, 68)])

    def test_showtime_eoc_crc_commands(self):
        from unittest.mock import patch
        from gdmt_init import Profile
        from tools.nokia.training import run
        from tools.nokia.training_runtime import RuntimeStatistics

        script = (("command", "REQCOR"), ("pause", 60), ("command", "REQEND"),
                  ("command", "NOTCOR"), ("pause", 60), ("command", "RTN"))
        profile = Profile(showtime_superframes=24, eoc_script=script)
        commands = []
        dispatch = RuntimeStatistics.crc_command

        def record(stats, opcode):
            dispatch(stats, opcode)
            flags = stats.n.cpu.mem_read(stats.stats + 0x70, 1)[0]
            commands.append((opcode, stats.irq.rd(0x502) & 3, flags))

        with patch.object(RuntimeStatistics, "crc_command", record):
            result, pilot = run(self.image, native_dispatch=True, rms_pilot=True,
                                native_indicators=True, profile=profile, statistics_period_ms=17)
        self.assertTrue(result.showtime, result.trace[-20:])
        self.assertEqual(commands, [(7, 3, 0), (8, 0, 0), (11, 0, 1), (240, 0, 0)])
        self.assertEqual([entry for entry, _ in result.oam["C"]["eoc"]], list(script))
        self.assertGreater(result.upstream["crc_errors"], 0)
        self.assertGreater(result.downstream["crc_errors"], 0)
        self.assertEqual(sum(pilot.supervisor.statistics.samples), result.downstream["crc_errors"])
        self.assertFalse(pilot.supervisor.indicators.corrupt_crc)

    def test_showtime_statistics_irq(self):
        from unittest.mock import patch
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        from gdmt_init import Profile
        from tools.nokia.training import run
        from tools.nokia.training_irq import Interrupt

        # Catch transient guest writes, including indirect register accesses.
        # Unicorn's host-side mem_write calls supplying samples bypass these hooks.
        init = Interrupt.__init__
        writes = []
        dstu = []

        def trace_init(irq, pilot):
            init(irq, pilot)

            def record(cpu, op, address, size, value, data):
                offset = address - irq.bank
                if offset < 0x260:
                    if offset in (0x206, 0x20a, 0x20e, 0x218, 0x246, 0x24a, 0x24e):
                        dstu.append((offset, value))
                else:
                    writes.append((offset, size, value))

            # Catch software reads of the DPLL control as well as writes.
            irq.n.cpu.hook_add(UC_HOOK_MEM_READ, record,
                               begin=irq.bank + 0x26e, end=irq.bank + 0x26f)
            for first, last in ((0x200, 0x27b), (0xc00, 0xc1f), (0x5400, 0x54ff)):
                irq.n.cpu.hook_add(UC_HOOK_MEM_WRITE, record,
                                   begin=irq.bank + first, end=irq.bank + last)

        for fault, frames, period in (("", 8, 17), ("down", 8, 1000),
                                      ("down", 64, 500), ("down", 64, 1000)):
            with self.subTest(fault=fault, frames=frames, period=period):
                profile = Profile(showtime_superframes=frames, crc_fault=fault)
                writes.clear()
                dstu.clear()
                with patch.object(Interrupt, "__init__", trace_init):
                    result, pilot = run(self.image, native_dispatch=True, rms_pilot=True,
                                        native_indicators=True, profile=profile, statistics_period_ms=period)
                # From the final RX force reload through TX enterShowtime.
                self.assertEqual(dstu[dstu.index((0x246, 0x8100)):], [
                    (0x246, 0x8100), (0x206, 0x8000),
                    (0x24a, 0), (0x246, 0), (0x24e, 68), (0x20e, 127),
                    (0x20a, 0), (0x206, 0), (0x24e, 68), (0x20e, 68),
                    (0x218, 6)])
                self.assertEqual(writes, [(0xc04, 2, 0xffff), (0xc00, 2, 0x1123),
                                          (0xc04, 2, 241), (0xc06, 2, 1)])
                self.assertTrue(result.showtime, result.trace[-20:])
                supervisor = pilot.supervisor
                samples = supervisor.statistics.samples
                self.assertEqual(pilot.dispatched[pilot.dispatched.index("SHOWTIME"):],
                                 ["SHOWTIME", "statistics start"] + ["statistics"] * len(samples))
                errors = int(bool(fault))
                intervals, remainder = divmod(frames * 17, period)
                self.assertEqual(samples, ([errors] + [0] * (intervals - 1)) if intervals else [])
                self.assertEqual(supervisor.statistics.pending_errors, 0 if intervals else errors)
                self.assertEqual(supervisor.statistics.elapsed_ms, remainder)
                self.assertEqual(supervisor.irq.events.count("statistics"), len(samples))
                self.assertEqual(supervisor.indicators.sent.count(True), errors)
                irq = supervisor.irq
                self.assertEqual(irq.rd(0x541a), 0)
                self.assertEqual((irq.rd(0xc00), irq.rd(0xc04), irq.rd(0xc06), irq.rd(0xc20)),
                                 (0x1123, 241, 1, 0xe7))
                self.assertEqual(irq.rd(0x102), 0xdf2)
                self.assertTrue(irq.rd(0x14a) & 0x10)
                # Reapply the reset mask while the local subscription stays armed.
                with irq.installed(supervisor.itf):
                    supervisor.n._call(0x11be0, irq.irq, 0xc7c)
                    with self.assertRaisesRegex(RuntimeError, "masked Nokia statistics"):
                        irq.post(0x148, 4, "statistics")
                    self.assertEqual(irq.rd(0x104), 0)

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
