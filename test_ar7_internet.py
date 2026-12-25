"""The far end's optional way to the internet: what it refuses, and that the rest works.

No test here leaves this computer. Those of the data path let the gateway lead to this computer on purpose."""
import ipaddress
import socket
import struct
import threading
import time
import unittest

from tools.ar7 import exchange, internet
from tools.ar7.ethernet import checksum, ipv4, segment

try:
    internet.library()
    SLIRP = True
except OSError:
    SLIRP = False
ROUTER, HOST = socket.inet_aton("203.0.113.10"), socket.inet_aton("203.0.113.1")


class Loopback(internet.Internet):
    NO_LOOPBACK = False

    def public(self, address):
        return bytes(address) == HOST or super().public(address)


@unittest.skipUnless(SLIRP, "needs libslirp")
class InternetTests(unittest.TestCase):
    def start(self, kind=internet.Internet):
        self.outside, self.got = kind(), []
        self.outside.deliver = self.got.append
        self.addCleanup(self.outside.close)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.listener.close)
        self.port = self.listener.getsockname()[1]

    def until(self, ready, seconds=5):
        end = time.monotonic() + seconds
        while not ready() and time.monotonic() < end:
            self.outside()
            time.sleep(0.001)
        return ready()

    def tcp(self, target, port, sequence, theirs, flags, data=b""):
        self.outside.send(ipv4(ROUTER, socket.inet_aton(target), 6,
                               segment(ROUTER, socket.inet_aton(target), (4000, port), sequence, theirs, flags,
                                       data)))

    def test_only_the_public_internet_is_public(self):
        self.start()
        for address in ("127.0.0.1", "0.0.0.0", "10.0.2.2", "10.1.1.1", "172.16.0.1", "172.31.255.255", "192.168.1.1",
                        "169.254.1.1", "100.64.0.1", "203.0.113.80", "224.0.0.251", "255.255.255.255"):
            self.assertFalse(self.outside.public(socket.inet_aton(address)), address)
        for address in ("1.1.1.1", "8.8.8.8", "172.32.0.1", "192.167.1.1", "100.128.0.1", "223.255.255.1"):
            self.assertTrue(self.outside.public(socket.inet_aton(address)), address)

    def test_a_network_of_this_computer_is_refused_even_if_its_addresses_are_public(self):
        self.start()
        self.assertIn(ipaddress.ip_network("127.0.0.0/8"), internet.attached())
        normal, internet.attached = internet.attached, lambda: [ipaddress.ip_network("8.8.8.0/24")]
        self.addCleanup(setattr, internet, "attached", normal)
        self.assertFalse(self.outside.public(socket.inet_aton("8.8.8.8")))
        self.assertTrue(self.outside.public(socket.inet_aton("8.8.4.4")))

    def test_this_computer_gets_no_connection_and_the_router_an_answer(self):
        self.start()
        self.listener.settimeout(0.3)
        for target in ("127.0.0.1", "192.168.1.1", "203.0.113.1"):
            self.tcp(target, self.port, 1, 0, 2)
        self.until(lambda: False, 0.3)
        with self.assertRaises(socket.timeout):
            self.listener.accept()
        self.assertEqual([(p[9], p[20:22]) for p in self.got], [(1, b"\x03\x0d")] * 3)
        self.assertTrue(all(checksum(p[20:]) == 0 for p in self.got))

    def test_drops_options_and_false_senders(self):
        self.start(Loopback)
        good = ipv4(ROUTER, HOST, 17, struct.pack("!4H", 9, self.port, 9, 0) + b"x")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
            receiver.bind(("127.0.0.1", self.port))
            receiver.settimeout(0.3)
            for packet in (b"\x46" + good[1:20] + bytes(4) + good[20:], good[:12] + b"\x01\1\1\1" + good[16:],
                           good[:12], b""):
                self.outside.send(packet)
            self.until(lambda: False, 0.2)
            with self.assertRaises(socket.timeout):
                receiver.recv(10)
            self.outside.send(good)
            self.assertEqual(receiver.recv(10), b"x")

    def test_a_private_sender_cannot_answer(self):
        """A socket that the router opened is open to the home network too."""
        self.start(Loopback)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as far:
            far.bind(("127.0.0.1", 0))
            far.settimeout(2)
            self.outside.send(ipv4(ROUTER, HOST, 17,
                                   struct.pack("!4H", 9, far.getsockname()[1], 9, 0) + b"x"))
            _, sender = far.recvfrom(10)
            far.sendto(b"yes", ("127.0.0.1", sender[1]))
            self.assertTrue(self.until(lambda: self.got))
            self.assertEqual((self.got[0][12:16], self.got[0][28:]), (HOST, b"yes"))
            self.outside.public = lambda address: False
            far.sendto(b"no", ("127.0.0.1", sender[1]))
            self.assertTrue(self.until(lambda: self.outside.refused))
            self.assertEqual(len(self.got), 1)

    def test_carries_a_tcp_connection(self):
        self.start(Loopback)
        content = bytes(range(256)) * 40

        def serve():
            far, _ = self.listener.accept()
            with far:
                self.asked = far.recv(100)
                far.sendall(content)
        worker = threading.Thread(target=serve, daemon=True)
        worker.start()
        self.tcp("203.0.113.1", self.port, 1000, 0, 2)
        self.assertTrue(self.until(lambda: self.got))
        first = self.got.pop(0)
        self.assertEqual(first[33], 0x12)
        theirs = struct.unpack_from("!I", first, 24)[0] + 1
        self.tcp("203.0.113.1", self.port, 1001, theirs, 0x18, b"hello")
        received, done = b"", False
        while not done:
            self.assertTrue(self.until(lambda: self.got))
            packet = self.got.pop(0)
            self.assertLessEqual(len(packet), internet.MTU)
            sequence, data = struct.unpack_from("!I", packet, 24)[0], packet[20 + (packet[32] >> 2):]
            if sequence == theirs + len(received):
                received += data
                done = packet[33] & 1
            self.tcp("203.0.113.1", self.port, 1006, theirs + len(received) + bool(done), 0x10)
        worker.join()
        self.assertEqual((self.asked, received), (b"hello", content))

    def test_names(self):
        self.start()
        table = {"public.example.": ["8.8.8.8", "192.168.1.5"], "home.example.": ["192.168.1.1"]}

        def look(name, *_):
            if name not in table:
                raise socket.gaierror(socket.EAI_NONAME, "no")
            return [(2, 1, 6, "", (address, 0)) for address in table[name]]
        normal, socket.getaddrinfo = socket.getaddrinfo, look
        self.addCleanup(setattr, socket, "getaddrinfo", normal)
        for name, expected in (("public.example", (0, [bytes((8, 8, 8, 8))])), ("home.example", (3, [])),
                               ("none.example", (3, [])), ("printer.local", (3, [])), ("mac", (3, [])),
                               ("1.1.168.192.in-addr.arpa", (3, [])), ("a b.example", (3, []))):
            answers = []
            self.outside.resolve(name, lambda *answer: answers.append(answer))
            self.assertTrue(self.until(lambda: answers), name)
            self.assertEqual(answers, [expected], name)


class Outside:
    def __init__(self):
        self.sent, self.asked = [], []

    def send(self, packet):
        self.sent.append(packet)

    def resolve(self, name, answer):
        self.asked.append((name, answer))


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.outside = Outside()
        self.far = exchange.Exchange(on_event=lambda text: None, outside=self.outside)
        self.replies = []
        self.far.frame = lambda protocol, packet: self.replies.append(packet)

    def query(self, name, kind=1):
        question = b"".join(bytes((len(p),)) + p.encode() for p in name.split(".")) + struct.pack("!B2H", 0, kind, 1)
        body = b"id\1\0\0\1\0\0\0\0\0\0" + question
        self.far.internet(ipv4(ROUTER, self.far.gateway, 17, struct.pack("!4H", 9, 53, 8 + len(body), 0) + body))

    def test_the_test_network_stays_here_and_the_rest_leaves(self):
        ping = b"\x08\0\0\0\0\1\0\1"
        self.far.internet(ipv4(ROUTER, socket.inet_aton(exchange.WEB), 1, ping))
        self.assertEqual((len(self.replies), self.outside.sent), (1, []))
        self.far.internet(ipv4(ROUTER, bytes((8, 8, 8, 8)), 1, ping))
        self.assertEqual((len(self.replies), len(self.outside.sent)), (1, 1))

    def test_names(self):
        self.query("example.test")
        self.assertTrue(self.replies.pop().endswith(socket.inet_aton(exchange.WEB)))
        self.query("www.example.com", 28)               # No IPv6 addresses.
        self.assertEqual(self.replies.pop()[34:36], b"\0\0")
        self.query("www.example.com")
        (name, answer), = self.outside.asked
        self.assertEqual((name, self.replies), ("www.example.com", []))
        answer(0, [bytes((1, 2, 3, 4)), bytes((1, 2, 3, 5))])
        self.assertEqual(self.replies[0][34:36], b"\0\2")
        self.assertTrue(self.replies.pop().endswith(bytes((1, 2, 3, 5))))
        answer(3, [])
        self.assertEqual(self.replies.pop()[31] & 15, 3)

    def test_a_full_line_drops_packets_from_outside(self):
        self.outside.deliver(b"early")
        self.far.open = {(exchange.IPCP, "ours"), (exchange.IPCP, "theirs")}
        self.outside.deliver(b"kept")
        self.far.queue.extend([None] * exchange.QUEUE)
        self.outside.deliver(b"late")
        self.assertEqual(self.replies, [b"kept"])

    def test_off_unless_asked_for(self):
        self.assertIsNone(exchange.Exchange().outside)


if __name__ == "__main__":
    unittest.main()
