"""The DSL-502T's USB port over a socket, with a PC that follows 86Box's side of the protocol."""
import os
from pathlib import Path
import socket
import struct
import threading
import time
import unittest

import dmt
from tools.ar7 import ethernet, exchange, router, usbhost, usbport

IMAGE = Path("specs/pdfs/dsl-cpe/local/ar7/dlink-au-v1.img")
FIRMWARE = os.environ.get("AR7_DLINK_DSP")
NATIVE = bool(dmt.native()) and hasattr(dmt.native(), "oa_mips_run")


class Pc:
    """The messages of 86Box's src/usb_dsl502t.c."""

    def __init__(self, port):
        self.link = socket.create_connection(("127.0.0.1", port), 60)
        self.data, self.packets, self.number = b"", {1: [], 2: []}, 0
        self.seen, self.room = [], usbport.WINDOW

    def send(self, kind, argument=0, data=b""):
        self.link.sendall(usbport.HEAD.pack(kind[0], argument, len(data)) + data)

    def message(self):
        while len(self.data) < 4 or len(self.data) < 4 + usbport.HEAD.unpack_from(self.data)[2]:
            part = self.link.recv(65536)
            assert part, "the modem's program closed the connection"
            self.data += part
        kind, argument, size = usbport.HEAD.unpack_from(self.data)
        body, self.data = self.data[4:4 + size], self.data[4 + size:]
        kind = bytes((kind,))
        if kind == b"I":
            self.packets[argument].append(body)
        elif kind == b"O":
            self.room += 1
        return kind, argument, body

    def until(self, *kinds):
        while (got := self.message())[0] not in kinds:
            self.seen.append(got)
        return got

    def reset(self):
        self.number = self.number + 1 & 0xFF
        self.send(b"R", self.number)
        while self.until(b"R")[1] != self.number:
            pass
        self.packets, self.room = {1: [], 2: []}, usbport.WINDOW

    def control(self, kind, request, value=0, index=0, data=b"", length=0):
        self.number = self.number + 1 & 0xFF
        self.send(b"C", self.number, struct.pack("<BBHHH", kind, request, value, index, length or len(data)) + data)
        answer, number, body = self.until(b"A", b"N")
        assert number == self.number
        if answer == b"N":
            raise usbhost.Stall
        return body

    def packet(self, endpoint):
        while not self.packets[endpoint]:
            self.message()
        self.send(b"I", endpoint)
        return self.packets[endpoint].pop(0)


class Adapter(usbhost.Rndis):
    """The RNDIS driver of the direct tests, on a `Pc`."""

    def __init__(self, pc):
        self.pc, self.identity, self.incoming, self.waiting = pc, 0, b"", []
        self.on_frame = lambda frame: None

    def control(self, *args, **named):
        return self.pc.control(*args, **named)

    def enumerate(self):
        self.pc.reset()
        self.pc.send(b"F", 1)

    def wait(self, ready, what):
        return self.pc.packet(2)

    def poll(self):
        while self.waiting and self.pc.room:
            self.pc.room -= 1
            self.pc.send(b"O", 1, self.waiting.pop(0))
        self.incoming += (part := self.pc.packet(1))
        if len(part) < 64:
            transfer, self.incoming = self.incoming, b""
            self.unpack(transfer)


def lease(pc):
    """An adapter on `pc`, opened, and what the router's DHCP server gives it."""
    adapter = Adapter(pc)
    adapter.open()
    client = usbhost.Dhcp(adapter)
    adapter.on_frame = client.frame
    pc.link.settimeout(2)
    for _ in range(60):                 # The router's bridge takes a while to open the port.
        client.send(1)
        try:
            while not client.lease:
                adapter.poll()
        except TimeoutError:
            continue
        pc.link.settimeout(60)
        return adapter, client.lease
    raise AssertionError("no address")


@unittest.skipUnless(NATIVE and IMAGE.exists(), "needs the native library and the AU V1 firmware image")
class SocketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board, cls.stop = router.Router(IMAGE.read_bytes()), threading.Event()
        server = socket.create_server(("127.0.0.1", 0))
        cls.port = server.getsockname()[1]

        def run():
            with server:
                usbport.serve(cls.board, server, cls.stop.is_set, lambda text: None)
        cls.thread = threading.Thread(target=run)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.thread.join()

    def setUp(self):
        self.pc = Pc(self.port)
        self.addCleanup(self.pc.link.close)
        self.pc.until(b"P")
        self.first = {(kind, argument): data for kind, argument, data in self.pc.seen}

    def test_describes_the_modem(self):
        self.assertIn((b"V", usbport.VERSION), self.first)
        self.assertEqual(struct.unpack_from("<2H", self.first[b"D", 0], 8), (0x0451, 0x6060))
        configuration = self.first[b"C", 0]
        self.assertEqual(struct.unpack_from("<H", configuration, 2)[0], len(configuration))
        self.assertEqual(self.first[b"S", 2], b"TI RNDIS Network Adapter")

    def test_leases_an_address_and_again_after_a_reset(self):
        for _ in range(2):
            address, gateway = lease(self.pc)[1]
            self.assertEqual((address[0], gateway), (10, bytes((10, 1, 1, 1))))

    def test_passes_a_stall_on(self):
        self.pc.reset()
        self.pc.send(b"F", 1)
        with self.assertRaises(usbhost.Stall):
            self.pc.control(0x80, 6, 0x0F00, 0, length=5)
        self.assertEqual(len(self.pc.control(0x80, 6, 0x0100, 0, length=18)), 18)

    def test_unplugs_while_the_modem_restarts(self):
        lease(self.pc)
        self.board.uart.feed(b"\n")
        self.board.uart.feed(b"reboot\n")
        self.pc.until(b"U")
        self.pc.until(b"P")
        lease(self.pc)


@unittest.skipUnless(NATIVE and IMAGE.exists() and FIRMWARE, "needs AR7_DLINK_DSP too")
class LineTests(unittest.TestCase):
    def test_a_pc_reaches_the_far_end_of_the_line(self):
        """Plugged in before the line trains, and unplugged and plugged in again while it is up."""
        from tools.ar7 import modem
        from tools.ar7.tidsl import parse

        class Done(Exception):
            pass
        board, online, answers, failed = router.Router(IMAGE.read_bytes()), threading.Event(), [], []

        def ping(adapter, address, target):
            lan = ethernet.Lan(address=socket.inet_ntoa(address))
            lan.mac, lan.MAC, adapter.on_frame = adapter, adapter.MAC, lan.frame
            lan.ping(target=target)
            while not lan.pings:
                adapter.poll()
            answers.append(target)

        def computer():
            try:
                for target in ("10.1.1.1", exchange.WEB):
                    pc = Pc(port)
                    pc.until(b"P")
                    adapter, (address, _) = lease(pc)
                    self.assertNotEqual(address, board.lan.address)
                    ping(adapter, address, target)
                    if target != exchange.WEB:          # Hold on to the port until the line is up.
                        pc.link.settimeout(1)
                        while not online.is_set():
                            try:
                                adapter.poll()
                            except TimeoutError:
                                pass
                        pc.link.settimeout(60)
                        ping(adapter, address, exchange.WEB)
                    pc.link.close()
            except Exception as error:
                failed.append(error)

        def event(text):
            if text.startswith("PPP connected"):
                online.set()
        worker, end = threading.Thread(target=computer, daemon=True), time.monotonic() + 900

        def idle():
            usb()
            if not worker.is_alive() or time.monotonic() > end:
                raise Done
        with socket.create_server(("127.0.0.1", 0)) as server:
            port, usb = server.getsockname()[1], usbport.Socket(board, server, lambda text: None)
            driver = modem.LiveDriver(board, parse(Path(FIRMWARE).read_bytes()), exchange.Exchange(on_event=event),
                                      idle=idle)
            worker.start()
            with self.assertRaises(Done):
                modem.connect(driver)
            usb.close()
        self.assertFalse(failed)
        self.assertEqual(answers, ["10.1.1.1", exchange.WEB, exchange.WEB])
        self.assertTrue(driver.connected)


if __name__ == "__main__":
    unittest.main()
