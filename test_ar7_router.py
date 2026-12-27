"""The DSL-502T's router side: its processor, board devices, and the exchange it dials."""
import hashlib
from itertools import zip_longest
import os
from pathlib import Path
import random
import re
import socket
import struct
import threading
import unittest

import aal5
import dmt
from tools.ar7 import atm_oam, dspport, ethernet, exchange, router, sar

IMAGE = Path("specs/pdfs/dsl-cpe/local/ar7/dlink-au-v1.img")
FIRMWARE = os.environ.get("AR7_DLINK_DSP")
NATIVE = dmt.native() and hasattr(dmt.native(), "oa_mips_run")
CODE, DATA = 0x1000, 0x8000


def r_type(function, d=0, s=0, t=0, shift=0):
    return s << 21 | t << 16 | d << 11 | shift << 6 | function


def i_type(op, t, s, value):
    return op << 26 | s << 21 | t << 16 | value & 0xFFFF


@unittest.skipUnless(NATIVE, "needs the native library")
class MipsTests(unittest.TestCase):
    def machine(self, words, registers=()):
        from tools.ar7.mips import Mips
        self.accesses = []
        memory = bytearray(0x10000)
        struct.pack_into(f"<{len(words)}I", memory, CODE, *words)
        cpu = Mips(0x80000000 + CODE, lambda a, n: self.accesses.append((a, n)) or 0x1234,
                   lambda *a: self.accesses.append(a))
        cpu.map(0, memory)
        cpu.memory = memory
        for index, value in dict(registers).items():
            cpu.state.r[index] = value
        return cpu

    def test_branch_runs_its_delay_slot(self):
        cpu = self.machine([i_type(4, 0, 0, 2), i_type(9, 1, 0, 5), i_type(9, 1, 0, 9), i_type(9, 2, 1, 1)])
        cpu.run(3)
        self.assertEqual((cpu.state.r[1], cpu.state.r[2]), (5, 6))

    def test_unmapped_addresses_go_to_the_device(self):
        cpu = self.machine([i_type(43, 2, 1, 4), i_type(35, 3, 1, 8)], {1: 0xA8610000, 2: 77})
        cpu.run(2)
        self.assertEqual(self.accesses, [(0x08610004, 4, 77), (0x08610008, 4)])
        self.assertEqual(cpu.state.r[3], 0x1234)

    def test_system_call_and_return(self):
        cpu = self.machine([r_type(12), i_type(9, 2, 0, 3)])
        cpu.state.cp0[12] = 0
        eret = 0x42000018
        # At the general vector: skip the system call.
        struct.pack_into("<5I", cpu.memory, 0x180, 0x40087000, i_type(9, 8, 8, 4), 0x40887000, 0, eret)
        cpu.run(7)
        self.assertEqual(cpu.state.r[2], 3)
        self.assertEqual(cpu.state.exceptions[8], 1)

    def test_interrupt_line_needs_its_mask(self):
        cpu = self.machine([0] * 64)
        cpu.state.cp0[12] = 0x0401
        cpu.state.lines = 0x800
        cpu.run(3)
        self.assertEqual(cpu.state.exceptions[0], 0)
        cpu.state.lines = 0x400
        cpu.run(1)
        self.assertEqual(cpu.state.exceptions[0], 1)

    def test_random_programs_match_unicorn(self):
        try:
            import unicorn
            from unicorn import mips_const as names
        except ImportError:
            self.skipTest("needs Unicorn")
        rng = random.Random(502)
        two = (0x21, 0x23, 0x24, 0x25, 0x26, 0x27, 0x2A, 0x2B, 0x04, 0x06, 0x07, 0x0A, 0x0B)
        for trial in range(60):
            words = []
            for _ in range(200):
                d, s, t = (rng.randrange(1, 24) for _ in range(3))
                kind = rng.randrange(6)
                if kind == 0:
                    words.append(r_type(rng.choice(two), d, s, t))
                elif kind == 1:
                    words.append(r_type(rng.choice((0, 2, 3)), d, 0, t, rng.randrange(32)))
                elif kind == 2:
                    words.append(i_type(rng.choice((9, 10, 11, 12, 13, 14, 15)), t, s, rng.getrandbits(16)))
                    if words[-1] >> 26 == 15:
                        words[-1] &= ~(31 << 21)
                elif kind == 3:     # Multiply, divide by nonzero, and read the results.
                    words += [i_type(13, t, t, 1), r_type(rng.choice((0x18, 0x19, 0x1B)), 0, s, t),
                              r_type(0x10, d), r_type(0x12, s)]
                elif kind == 4:
                    words.append(0x70000000 | r_type(rng.choice((0x20, 0x21)), d, s, d))
                else:               # Loads and stores, with the unaligned pairs.
                    op, size = rng.choice(((32, 1), (36, 1), (33, 2), (37, 2), (35, 4), (34, 1), (38, 1),
                                           (40, 1), (41, 2), (43, 4), (42, 1), (46, 1)))
                    words.append(i_type(op, t, 28, rng.randrange(256 // size) * size))
            start = {i: rng.getrandbits(32) for i in range(1, 24)} | {28: 0x80000000 + DATA}
            data = rng.randbytes(256)
            cpu = self.machine(words, start)
            cpu.memory[DATA:DATA + 256] = data
            cpu.run(len(words))
            uc = unicorn.Uc(unicorn.UC_ARCH_MIPS, unicorn.UC_MODE_MIPS32 | unicorn.UC_MODE_LITTLE_ENDIAN)
            uc.mem_map(0, 0x10000)
            uc.mem_write(CODE, struct.pack(f"<{len(words)}I", *words))
            uc.mem_write(DATA, data)
            for index, value in start.items():
                uc.reg_write(names.UC_MIPS_REG_0 + index, value)
            uc.emu_start(0x80000000 + CODE, 0x80000000 + CODE + 4 * len(words))
            self.assertEqual([cpu.state.r[i] for i in range(29)],
                             [uc.reg_read(names.UC_MIPS_REG_0 + i) for i in range(29)], trial)
            self.assertEqual(cpu.memory[DATA:DATA + 256], uc.mem_read(DATA, 256))


class Cpu:
    """What the devices use of a processor."""
    def __init__(self):
        self.state, self.mapped = type("State", (), {"lines": 0})(), []

    def map(self, *_):
        self.mapped.append(True)

    def unmap(self, _):
        self.mapped.append(False)


class DeviceTests(unittest.TestCase):
    def test_interrupt_is_latched_until_cleared(self):
        cpu = Cpu()
        controller = router.Interrupts(cpu)
        controller.set(39, True)
        self.assertEqual(cpu.state.lines, 0)
        controller.write(0x24, 1 << 7)
        self.assertEqual(cpu.state.lines, 1 << 10)
        self.assertEqual(controller.read(0x40) & 63, 39)
        controller.write(0x14, 1 << 7)
        self.assertEqual(cpu.state.lines, 0)
        controller.set(39, True)            # Still high: no new edge.
        self.assertEqual(cpu.state.lines, 0)

    def test_flash_programs_and_erases(self):
        cpu, data = Cpu(), bytearray(b"\xff" * 0x20000)
        flash = router.Flash(cpu, data)
        flash.write(0, 0x98)
        self.assertEqual(bytes(flash.read(2 * i, 2) for i in range(0x10, 0x13)), b"QRY")
        flash.write(0, 0xFF)
        for value in (0x40, 0x1234, 0x40, 0xFF0F):      # Programming only clears bits.
            flash.write(0x10010, value)
        self.assertEqual(data[0x10010:0x10012], b"\x04\x12")
        self.assertTrue(flash.read(0x10010, 2) & 0x80)
        flash.write(0x10000, 0x20)
        flash.write(0x10000, 0xD0)
        flash.write(0, 0xFF)
        self.assertEqual(data, b"\xff" * 0x20000)
        self.assertTrue(cpu.mapped[-1])

    def test_serial_port_queues_input(self):
        cpu = Cpu()
        port = router.Uart(router.Interrupts(cpu), bytearray())
        port.feed(b"ab")
        self.assertTrue(port.read(5) & 1)
        self.assertEqual([port.read(0), port.read(0)], [97, 98])
        self.assertFalse(port.read(5) & 1)
        port.write(0, 65)
        self.assertEqual(port.sent, b"A")

    def test_cells_reach_the_right_queue(self):
        ram, raised = bytearray(0x4000), []
        unit = sar.Sar(ram, raised.append)
        unit.write(0x718, 4, 0xFFFFFFFF)
        unit.write(0x798, 4, 0xFFFFFFFF)
        unit.write(0x90, 4, sar.AAL5 << 24 | 3)
        unit.write(0x94, 4, (8 << 16 | 35) << 4)
        struct.pack_into("<6I", ram, 0x100, 0, 0x1000, 1600, sar.OWN, 0, 0)
        unit.write(0x8000 + 3 * 256 + 0x28, 4, 0x100)
        packet = bytes(range(100))
        for vci in (36, 35):                # Only the second one has a circuit.
            for header, payload in aal5.segment(packet, vci, 8):
                unit.receive(header + b"\0" * (5 - len(header)) + payload)
        mode, = struct.unpack_from("<I", ram, 0x10C)
        self.assertEqual(ram[0x1000:0x1064], packet)
        self.assertEqual(mode & 0xFFFF, 100)
        self.assertFalse(mode & (sar.OWN | sar.BAD_CRC | sar.BAD_LENGTH))
        self.assertTrue(raised[-1])

    def test_interleaved_pvcs(self):
        """Two guest ATM channels carry independent PDUs and descriptor rings."""
        ram = bytearray(0x10000)
        unit = sar.Sar(ram, lambda _: None)
        circuits = ((8, 35), (0, 100))
        for channel, (vpi, vci) in enumerate(circuits):
            unit.write(0x90, 4, sar.AAL5 << 24 | channel)
            unit.write(0x94, 4, vpi << 20 | vci << 4)
        for seq in range(24):
            packets = [hashlib.shake_256(struct.pack(">HHH", seq, *address)).digest(1200)
                       for address in circuits]
            for channel, ((vpi, vci), packet) in enumerate(zip(circuits, packets)):
                base = 0x8000 + channel * 256
                rx, tx = 0x100 + channel * 0x100, 0x500 + channel * 0x100
                rxbuf, txbuf = 0x1000 + channel * 0x2000, 0x2000 + channel * 0x2000
                struct.pack_into("<6I", ram, rx, 0, rxbuf, 1600, sar.OWN, 0, 0)
                unit.write(base + 0x28, 4, rx)
                ram[txbuf:txbuf + len(packet)] = packet
                struct.pack_into("<6I", ram, tx, 0, txbuf, len(packet),
                                 sar.OWN | sar.SOP | sar.EOP | len(packet),
                                 vpi << 20 | vci << 4, 0)
                unit.write(base, 4, tx)
            upstream = [aal5.Reassembler(vci, vpi) for vpi, vci in circuits]
            received = [[], []]
            while unit.cells:
                cell = b"".join(unit.cells.popleft())
                for n, sink in enumerate(upstream):
                    packet = sink.push(cell)
                    if packet is not None:
                        received[n].append(packet)
            self.assertEqual(received, [[packet] for packet in packets])
            self.assertEqual([sink.errors for sink in upstream], [0, 0])
            queues = [aal5.segment(packet, vci, vpi)
                      for (vpi, vci), packet in zip(circuits, packets)]
            for pair in zip_longest(*queues):
                for cell in pair:
                    if cell:
                        unit.receive(b"".join(cell))
            for channel, packet in enumerate(packets):
                rx, tx = 0x100 + channel * 0x100, 0x500 + channel * 0x100
                rxbuf = 0x1000 + channel * 0x2000
                mode, = struct.unpack_from("<I", ram, rx + 12)
                self.assertEqual(mode & 0xffff, len(packet))
                self.assertFalse(mode & (sar.OWN | sar.BAD_CRC | sar.BAD_LENGTH))
                self.assertEqual(ram[rxbuf:rxbuf + len(packet)], packet)
                self.assertFalse(struct.unpack_from("<I", ram, tx + 12)[0] & sar.OWN)
        self.assertEqual(unit.dropped, 0)

    def oam_unit(self):
        """An ATM unit set up as the driver does, with circuit 8/35 on channel 0 and room on channel 15."""
        ram, now = bytearray(0x4000), [0.0]
        unit = sar.Sar(ram, lambda on: None, lambda: now[0])
        unknown = 30 << 4
        for offset, value in (
                (0x10, 1 << 26), (0x718, 0xFFFFFFFF), (0x798, 0xFFFFFFFF), (0x85B4, 250_000_000),
                *((at, 0xFFFFFFFF) for at in range(0x83C0, 0x83E0, 4)), (0x34, 0x8000000F),
                (0x90, sar.TRANSPARENT << 24 | 15), (0x94, unknown), (0x8F68, unknown), (0x8F70, 0x100),
                (0x90, 0), (0x94, 8 << 20 | 35 << 4), (0x8068, 8 << 20 | 35 << 4), (0x8070, 0x100),
                (0x8090, 8 << 20), (0x80D0, 0x100)):
            unit.write(offset, 4, value)
        struct.pack_into("<6I", ram, 0x100, 0, 0x1000, 1600, sar.OWN, 0, 0)
        unit.write(0x8F28, 4, 0x100)
        return unit, ram, now

    def test_oam_crc(self):
        self.assertEqual(atm_oam.crc10(b"123456789"), 0x199)
        cell = atm_oam.payload(atm_oam.AIS)
        self.assertTrue(atm_oam.valid(cell))
        self.assertFalse(atm_oam.valid(cell[:20] + b"\0" + cell[21:]))

    def test_line_test_passes_or_times_out(self):
        for bit, flow in sar.FLOWS.items():
            unit, _, now = self.oam_unit()
            far = exchange.Exchange(on_event=None)
            unit.write(0x24, 4, 7)
            unit.write(0x20, 4, bit)
            cell, = unit.cells
            self.assertEqual(atm_oam.flow(int.from_bytes(cell[0][:4], "big")), flow)
            far.up(b"".join(cell))
            answer = b"".join(next(far))
            other = atm_oam.loopback(False, 6, far.STATION, b"\xff" * 16)      # An answer to some earlier test.
            unit.receive(answer[:5] + other)
            self.assertFalse(unit.vector())
            unit.receive(answer)
            self.assertEqual((unit.vector() >> 27, unit.vector() >> 12 & 31, unit.read(0x28, 4)), (1, 0x1A, 1))
            unit.write(0x0C, 4, 1 << 26)
            now[0] = 6
            unit.poll()
            self.assertFalse(unit.vector())
            unit.write(0x20, 4, bit)
            now[0] = 10.9
            unit.poll()
            self.assertFalse(unit.vector())
            now[0] = 11.1
            unit.poll()
            self.assertEqual((unit.vector() >> 27, unit.read(0x28, 4)), (1, 0))

    def test_unit_answers_the_far_end(self):
        unit, _, now = self.oam_unit()
        far = exchange.Exchange(on_event=None)
        far.test(99)
        unit.receive(b"".join(next(far)))
        far.up(b"".join(unit.cells.popleft()))
        far.test(100, (True, False))
        unit.receive(b"".join(next(far)))
        far.up(b"".join(unit.cells.popleft()))
        self.assertEqual((far.answers, unit.read(0x2C, 4), unit.read(0x30, 4)), ([99, 100], 1, 1))
        far.alarm()
        unit.receive(b"".join(next(far)))
        for step in range(50):                  # RDI at once and each second, until 2.5 s without an alarm.
            now[0] = step / 10
            unit.poll()
        while unit.cells:
            far.up(b"".join(unit.cells.popleft()))
        self.assertEqual((far.defects, unit.alarms), (3, {}))

    def test_cells_of_unknown_circuits_reach_their_channel(self):
        unit, ram, _ = self.oam_unit()
        cell = atm_oam.header(0, 40, False, True) + atm_oam.payload(atm_oam.LOOPBACK)
        unit.receive(cell)
        size, mode, header, kind = struct.unpack_from("<4I", ram, 0x108)
        self.assertEqual((size & 0xFFFF, mode & 0xFFFF, header, kind >> 16), (48, 48, 40 << 4 | 5 << 1, 3))
        self.assertEqual(ram[0x1000:0x1030], cell[5:])
        self.assertEqual(unit.vector(), 1 << 26)

    def test_far_end_answers_only_for_its_circuits(self):
        far = exchange.Exchange(on_event=None)
        ask = atm_oam.loopback(True, 1, atm_oam.EVERYONE, atm_oam.EVERYONE)
        for vpi, vci, path, count in ((8, 35, False, 1), (0, 40, False, 0), (8, 0, True, 1), (1, 0, True, 0)):
            far.up(atm_oam.header(vpi, vci, path, True) + ask)
            self.assertEqual(len(far.queue), count)
            far.queue.clear()

    def test_window_shows_the_running_dsp(self):
        class Dsp:
            ram_bytes = {0x80000010: 7}

            def guest_byte(self, address):
                if address not in self.ram_bytes:
                    raise ValueError("unmapped")
                return self.ram_bytes[address]
        lines, writes = [], []
        port = dspport.DspPort(lines.append, lambda *a: writes.append(a))
        dspport.Select(port).write(0, 4, 0x80000000)
        port.write(0x10, 4, 0x11223344)
        self.assertEqual((port.read(0x10, 4), writes), (0x11223344, []))
        port.cpu, port.private = Dsp(), {0x80000020}
        self.assertEqual(port.read(0x10, 4), 7)             # Nobody wrote the rest.
        port.write(0x14, 2, 0x5566)
        self.assertEqual((port.cpu.ram_bytes[0x80000015], writes), (0x55, [(0x80000014, 2, 0x5566)]))
        port.write(0x20, 4, 99)
        self.assertEqual(port.read(0x20, 4), 99)
        self.assertNotIn(0x80000020, port.cpu.ram_bytes)
        port.signal(3)
        dspport.Select(port).write(0, 4, 0x02000000)
        port.write(0x7A4, 4, 1)
        self.assertEqual((port.read(0x7A0, 4), lines[-1]), (2, True))
        port.write(0x7A4, 4, 2)
        self.assertFalse(lines[-1])


class ExchangeTests(unittest.TestCase):
    """Dial with PPP over ATM and PPP over Ethernet."""
    ME = b"\x02\0\0\0\0\1"

    def setUp(self):
        self.events = []
        self.far = exchange.Exchange(on_event=self.events.append)
        self.back = aal5.Reassembler(35, 8)

    def talk(self, packet):
        """Send one packet, and return the answers."""
        import atm
        for header, payload in aal5.segment(packet, 35, 8):
            self.far.up(header + bytes((atm.hec(header),)) + payload if len(header) == 4 else header + payload)
        answers = [self.back.push(h + bytes((atm.hec(h),)) + p if len(h) == 4 else h + p) for h, p in self.far.queue]
        self.far.queue.clear()
        return [a for a in answers if a]

    @staticmethod
    def control(protocol, code, identity, data):
        return struct.pack("!HBBH", protocol, code, identity, 4 + len(data)) + data

    def login(self, wrap, unwrap):
        lcp, pap, ipcp = exchange.LCP, exchange.PAP, exchange.IPCP
        asked, agreed = map(unwrap, self.talk(wrap(self.control(lcp, 1, 1, b"\x05\x06abcd"))))
        self.assertEqual((asked[2], agreed[2:]), (1, self.control(lcp, 2, 1, b"\x05\x06abcd")[2:]))
        self.talk(wrap(asked[:2] + b"\2" + asked[3:]))
        accepted, request = map(unwrap, self.talk(wrap(self.control(pap, 1, 2, b"\4user\4pass"))))
        self.assertEqual((accepted[2], self.far.user), (2, ("user", "pass")))
        self.talk(wrap(request[:2] + b"\2" + request[3:]))
        refused = unwrap(self.talk(wrap(self.control(ipcp, 1, 3, b"\3\6\0\0\0\0")))[-1])
        self.assertEqual(refused[2], exchange.NAK)
        address = refused[6:12]
        self.assertEqual(socket.inet_ntoa(address[2:]), "203.0.113.10")
        self.assertEqual(unwrap(self.talk(wrap(self.control(ipcp, 1, 4, address)))[-1])[2], 2)
        self.assertIn("connected", self.events[-1])
        body = struct.pack("!BBHHH", 8, 0, 0, 1, 1) + b"hello"
        body = body[:2] + struct.pack("!H", ethernet.checksum(body)) + body[4:]
        packet = ethernet.ipv4(address[2:], socket.inet_aton("198.51.100.7"), 1, body)
        reply = unwrap(self.talk(wrap(b"\0\x21" + packet))[0])[2:]
        self.assertEqual((reply[12:20], reply[20], reply[24:33]), (packet[16:20] + packet[12:16], 0, body[4:]))
        self.assertEqual(ethernet.checksum(reply[20:struct.unpack_from("!H", reply, 2)[0]]), 0)

    def test_over_atm(self):
        self.login(lambda p: p, lambda p: p)

    def test_over_ethernet(self):
        head = exchange.LLC_ETHERNET
        discovery = b"\xff" * 6 + self.ME + struct.pack("!HBBHH", 0x8863, 0x11, 9, 0, 8) + b"\1\1\0\0\1\3\0\0"
        offer, = self.talk(head + discovery)
        self.assertEqual((offer[10:16], offer[25]), (self.ME, 7))
        opened, = self.talk(head + offer[16:22] + self.ME + discovery[12:15] + b"\x19" + discovery[16:])
        session, = struct.unpack_from("!H", opened, 26)

        def wrap(p):
            return head + offer[16:22] + self.ME + struct.pack("!HBBHH", 0x8864, 0x11, 0, session, len(p)) + p

        def unwrap(p):
            return p[30:30 + struct.unpack_from("!H", p, 28)[0]]
        self.login(wrap, unwrap)


@unittest.skipUnless(NATIVE and IMAGE.exists(), "needs the native library and the AU V1 firmware image")
class FirmwareTests(unittest.TestCase):
    def test_boots_and_serves_its_pages(self):
        """The real kernel, its shell and its web server, and settings that survive a restart."""
        board = router.Router(IMAGE.read_bytes())
        self.run_until(board, lambda: b"brctl setfilter br0 1" in board.sent)
        self.assertEqual(board.restarts, 0)
        board.lan.ping()
        self.run_until(board, lambda: board.lan.pings)
        self.assertIn(b"401 Unauthorized", self.fetch(board, "/", "")[0])
        # More at once than the web server's queue holds: the router drops some packets.
        for page in self.fetch(board, "/", "Authorization: Basic YWRtaW46YWRtaW4=\r\n", 12):
            self.assertIn(b"login:command/username", page)
        board.uart.feed(b"\n")
        self.run_until(board, lambda: board.sent.endswith(b"# "))
        board.uart.feed(b"echo kept 1 > /proc/ticfg/env; reboot\n")
        self.run_until(board, lambda: board.restarts and b"brctl setfilter br0 1" in
                       board.sent[board.sent.rfind(b"Launching"):])
        self.assertIn(b"kept\x001\x00", bytes(board.storage[-router.BLOCK:]))

    @unittest.skipUnless(FIRMWARE, "needs AR7_DLINK_DSP")
    def test_driver_connects_and_carries_traffic(self):
        """The real ADSL driver starts the DSP, the line trains, pppd logs in, and a ping crosses the line.

        So do the line tests, in both directions."""
        from tools.ar7 import modem
        from tools.ar7.tidsl import parse

        class Done(Exception):
            pass
        events, steps = [], []

        def step():
            if not events or "PPP connected" not in events[-1]:
                return
            if not steps:
                board.lan.ping(target="198.51.100.7")
                board.uart.feed(b"\n\ncat /proc/avalanche/avsar_modem_stats\n")
                far.test(77)
                steps.append("asked")
            elif len(steps) == 1 and board.lan.pings and b"[OAM Stats]" in board.sent and far.answers:
                # F5 and F4, then an unopened circuit, which fails.
                for kind in ("e8p35c", "s8p35c", "e8p0c", "e0p40c"):
                    board.uart.feed(f"echo {kind}D3000T > /proc/sys/dev/dslmod; sleep 4; echo "
                                    f"{kind}=`cat /proc/avalanche/avsar_oam_ping`\n".encode())
                steps.append("tested")
            elif len(steps) == 2 and re.search(rb"\ne0p40c=\d", board.sent):
                raise Done
        board = router.Router(IMAGE.read_bytes())
        far = exchange.Exchange(on_event=events.append)
        driver = modem.LiveDriver(board, parse(Path(FIRMWARE).read_bytes()), far, idle=step)
        with self.assertRaises(Done):
            modem.connect(driver)
        self.assertTrue(driver.connected)
        self.assertEqual(events, ["PPPoE discovery", "PPPoE session opened", "PPP login as 'username'",
                                  "PPP connected, router address 203.0.113.10"])
        self.assertIn(b"US Connection Rate:\t1312\tDS Connection Rate:\t7616", board.sent)
        self.assertIn(b"DSL in Sync", board.sent)
        self.assertEqual(far.answers, [77])
        self.assertEqual(re.findall(rb"\n(\w+c)=(\d)", board.sent),
                         [(b"e8p35c", b"1"), (b"s8p35c", b"1"), (b"e8p0c", b"1"), (b"e0p40c", b"0")])

    def run_until(self, board, ready, seconds=60):
        end = board.cycles + seconds * board.HZ
        while not ready():
            self.assertLess(board.cycles, end, board.sent[-300:])
            board.run(100000)

    def fetch(self, board, path, headers, count=1):
        got, port = [], board.lan.listen(0)

        def get():
            with socket.create_connection(("127.0.0.1", port), 30) as client:
                client.sendall(f"GET {path} HTTP/1.0\r\n{headers}\r\n".encode())
                got.append(b"".join(iter(lambda: client.recv(4096), b"")))
        workers = [threading.Thread(target=get) for _ in range(count)]
        for worker in workers:
            worker.start()
        self.run_until(board, lambda: not any(w.is_alive() for w in workers), 600)
        self.assertEqual(len(got), count)
        return got


if __name__ == "__main__":
    unittest.main()
