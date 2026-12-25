"""The DSL-502T's USB port: the controller alone, then the firmware's own driver with a host."""
from pathlib import Path
import socket
import struct
import threading
import unittest

import dmt
from tools.ar7 import router, usbhost
from tools.ar7.ethernet import Lan, checksum
from tools.ar7.usb import ACK, NAK, STALL, Usb

IMAGE = Path("specs/pdfs/dsl-cpe/local/ar7/dlink-au-v1.img")
NATIVE = bool(dmt.native()) and hasattr(dmt.native(), "oa_mips_run")
OUT_INDEX, OUT_DATA, IN_INDEX, IN_DATA = 0x1000, 0x10000, 0x2000, 0x20000


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.ram, self.edges = bytearray(0x40000), []
        self.usb = usb = Usb(self.ram, self.edges.append)
        for offset, value in {usb.IN0_SET: 0x84, usb.OUT0_SET: 0x84, usb.IN2: 0x94, usb.OUT1: 0x90, usb.IN1: 0x90,
                              usb.OUT1_DMA: 0x81, usb.IN1_DMA: 0x81, usb.MASK: 0xC4, usb.CONTROL: 0xC0}.items():
            usb.write(offset, 4, value)
        for offset, value in {0: 7, 0x20: 0x14000000 | OUT_INDEX, 0x24: 0x14000000 | OUT_DATA,
                              0x40: 0x14000000 | IN_INDEX, 0x44: 0x14000000 | IN_DATA}.items():
            usb.rings.write(offset, 4, value)
        self.edges.clear()

    def vector(self):
        """Take one interrupt cause as the driver does."""
        value = self.usb.read(Usb.VECTOR, 4)
        self.usb.write(Usb.VECTOR, 4, value)
        return value

    def test_reset_stays_until_the_bus_is_released(self):
        self.usb.reset(True)
        self.assertIsNone(self.usb.setup(0, bytes(8)))
        self.usb.write(Usb.STATUS, 4, 0x80)
        self.assertEqual(self.usb.read(Usb.STATUS, 4), 0x80)
        self.usb.reset(False)
        self.usb.write(Usb.STATUS, 4, 0x80)
        self.assertEqual(self.usb.read(Usb.STATUS, 4), 0)
        self.assertEqual(self.usb.setup(0, bytes(8)), ACK)
        self.edges.clear()
        self.assertEqual(self.vector(), Usb.ON_RESET)
        self.assertEqual(self.edges, [False, True])     # A new edge, for the request that waits.
        self.assertEqual(self.vector(), Usb.ON_SETUP)
        self.assertEqual(self.vector(), 0)

    def test_new_address_waits_for_the_status_stage(self):
        self.usb.setup(0, bytes((0, 5, 9, 0, 0, 0, 0, 0)))
        self.assertEqual(self.usb.load(Usb.SETUP0, 3), b"\0\5\x09")
        self.usb.write(Usb.ADDRESS, 4, 9)
        self.assertEqual(self.usb.in_(0, 0), NAK)
        self.assertIsNone(self.usb.in_(9, 0))
        self.usb.write(Usb.IN0_COUNT, 4, 0)
        self.assertEqual(self.usb.in_(0, 0), (True, b""))
        self.assertIsNone(self.usb.in_(0, 0))
        self.assertEqual(self.usb.in_(9, 0), NAK)

    def test_control_out_and_stall(self):
        self.usb.setup(0, bytes(8))
        self.assertEqual(self.usb.out(0, 0, True, b"abc"), NAK)
        self.usb.write(Usb.OUT0_COUNT, 4, 0)
        self.assertEqual(self.usb.out(0, 0, True, b"abc"), ACK)
        self.assertEqual(self.usb.read(Usb.OUT0_COUNT, 4) & 15, 3)
        self.assertEqual(self.usb.load(Usb.OUT0, 3), b"abc")
        self.usb.write(Usb.IN0_SET, 4, 0x8C)
        self.assertEqual(self.usb.in_(0, 0), STALL)
        self.usb.setup(0, bytes(8))
        self.assertEqual(self.usb.in_(0, 0), NAK)

    def test_bulk_out_ring_fills_and_ignores_a_repeat(self):
        self.assertEqual(self.usb.out(0, 1, False, b"\1" * 64), ACK)
        self.assertEqual(self.usb.out(0, 1, False, b"\2" * 64), ACK)    # The same toggle: not stored.
        toggle = True
        for count in range(2, 256):
            self.assertEqual(self.usb.out(0, 1, toggle, bytes((count,)) * 5), ACK)
            toggle = not toggle
        self.assertEqual(self.usb.out(0, 1, toggle, b"x"), NAK)
        self.assertEqual(tuple(self.ram[OUT_INDEX:OUT_INDEX + 2]), (0, 255))
        self.assertEqual((self.ram[OUT_INDEX + 4], self.ram[OUT_INDEX + 5]), (64, 5))
        self.assertEqual(self.ram[OUT_DATA:OUT_DATA + 69], b"\1" * 64 + b"\2" * 5)
        self.ram[OUT_INDEX] = 1                         # The driver took one.
        self.assertEqual(self.usb.out(0, 1, toggle, b"x"), ACK)
        self.assertEqual(self.ram[OUT_INDEX + 1], 0)

    def test_bulk_in_repeats_until_acknowledged(self):
        self.assertEqual(self.usb.in_(0, 1), NAK)
        self.ram[IN_DATA:IN_DATA + 3] = b"abc"
        self.ram[IN_INDEX + 4], self.ram[IN_INDEX + 1] = 3, 1
        self.assertEqual(self.usb.in_(0, 1, acknowledge=False), (False, b"abc"))
        self.assertEqual(self.usb.in_(0, 1), (False, b"abc"))
        self.assertEqual(self.usb.in_(0, 1), NAK)
        self.assertEqual(self.ram[IN_INDEX], 1)

    def test_notifications_alternate_between_buffers(self):
        for count, buffer, text in ((Usb.COUNT_X, Usb.NOTICE_X, b"one"), (Usb.COUNT_Y, Usb.NOTICE_Y, b"two")):
            self.usb.store(buffer, text)
            self.usb.write(count, 4, 3)
        self.assertEqual(self.usb.in_(0, 2), (False, b"one"))
        self.assertEqual(self.vector(), Usb.ON_IN2)
        self.assertEqual(self.usb.in_(0, 2), (True, b"two"))
        self.assertEqual(self.usb.in_(0, 2), NAK)

    def test_reset_starts_the_toggles_again(self):
        self.usb.out(0, 1, False, b"x")
        self.usb.reset(True)
        self.usb.reset(False)
        self.usb.out(0, 1, False, b"y")
        self.assertEqual(self.ram[OUT_INDEX + 1], 2)


@unittest.skipUnless(NATIVE and IMAGE.exists(), "needs the native library and the AU V1 firmware image")
class DriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = board = router.Router(IMAGE.read_bytes())
        cls.boot()
        cls.host = usbhost.Rndis(board)
        cls.host.open()

    @classmethod
    def boot(cls, start=0):
        end = cls.board.cycles + 60 * cls.board.HZ
        while b"port 1(usbrndis) entering forwarding state" not in cls.board.sent[start:]:
            assert cls.board.cycles < end, cls.board.sent[-300:]
            cls.board.run(cls.board.HZ // 100)

    def setUp(self):
        self.lan = Lan()                                # The same computer as on Ethernet, on USB instead.
        self.lan.mac, self.lan.MAC, self.host.on_frame = self.host, self.host.MAC, self.lan.frame

    def until(self, ready, seconds=5):
        end = self.board.cycles + seconds * self.board.HZ
        while not ready():
            self.assertLess(self.board.cycles, end)
            self.host.poll()
            self.lan.poll(self.board.cycles / self.board.HZ)
            self.board.run(self.board.HZ // 2000)

    def ping(self, size):
        data = bytes(i & 0xFF for i in range(size))
        body = struct.pack("!BBHHH", 8, 0, 0, 7, size) + data
        self.lan.pings.clear()
        self.lan.ip(1, body[:2] + struct.pack("!H", checksum(body)) + body[4:])
        self.until(lambda: self.lan.pings)
        self.assertEqual(self.lan.pings[0][8:], data)

    def test_describes_itself(self):
        self.assertEqual(struct.unpack_from("<2H", self.host.device, 8), (0x0451, 0x6060))
        self.assertEqual([self.host.text(i) for i in self.host.device[14:16]],
                         ["Texas Instruments", "TI RNDIS Network Adapter"])
        self.assertEqual(self.host.MAC.hex(), "00e0a66641e1")
        with self.assertRaisesRegex(usbhost.UsbError, "stall"):
            self.host.descriptor(15)
        self.assertEqual(self.host.descriptor(1, length=18), self.host.device)

    def test_gets_an_address_from_the_router(self):
        client = usbhost.Dhcp(self.host)
        self.host.on_frame = client.frame
        client.send(1)
        self.until(lambda: client.lease)
        self.assertEqual(client.lease[1], bytes((10, 1, 1, 1)))
        self.assertEqual(client.lease[0][0], 10)

    def test_carries_every_packet_length(self):
        """Including those that end on a USB packet boundary."""
        for size in (*range(64), *range(1408, 1473)):
            with self.subTest(size=size):
                self.ping(size)

    def test_serves_its_pages(self):
        got, port = [], self.lan.listen(0)

        def get():
            with socket.create_connection(("127.0.0.1", port), 30) as client:
                client.sendall(b"GET / HTTP/1.0\r\nAuthorization: Basic YWRtaW46YWRtaW4=\r\n\r\n")
                got.append(b"".join(iter(lambda: client.recv(4096), b"")))
        worker = threading.Thread(target=get)
        worker.start()
        self.until(lambda: not worker.is_alive(), 600)
        self.assertIn(b"login:command/username", got[0])

    def test_survives_lost_handshakes(self):
        """The host misses every third ACK, and every third packet it is sent."""
        usb, count = self.board.usb, [0, 0]
        receive, send = usb.in_, usb.out

        def in_(address, endpoint):
            count[0] += 1
            if endpoint == 1 and not count[0] % 3:
                receive(address, endpoint, acknowledge=False)
                return NAK
            return receive(address, endpoint)

        def out(address, endpoint, toggle, data):
            count[1] += 1
            result = send(address, endpoint, toggle, data)
            return NAK if endpoint == 1 and not count[1] % 3 else result
        usb.in_, usb.out = in_, out
        try:
            for size in (4, 500, 1400, 1472):
                self.ping(size)
        finally:
            del usb.in_, usb.out

    def test_unplugged_and_suspended(self):
        for _ in range(3):
            self.host.open()
            self.ping(1000)
        self.board.usb.suspend()
        self.board.run(self.board.HZ // 10)
        self.assertEqual(self.board.usb.get(Usb.STATUS), 0)     # The driver saw it.
        self.board.usb.resume()
        self.ping(100)

    def test_zz_comes_back_after_a_restart(self):
        self.board.uart.feed(b"\n")
        self.until(lambda: self.board.sent.endswith(b"# "))
        start = len(self.board.sent)
        self.board.uart.feed(b"reboot\n")
        self.until(lambda: self.board.restarts, 30)
        self.boot(start)
        self.host.open()
        self.lan.router_mac = None
        self.ping(200)


if __name__ == "__main__":
    unittest.main()
