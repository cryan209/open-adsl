"""A small USB host with an RNDIS network driver, to try the DSL-502T's USB port."""
import struct

from .ethernet import checksum, ipv4
from .usb import ACK, NAK, STALL

PACKET, INITIALIZE, QUERY, SET, DONE = 1, 2, 4, 5, 0x80000000
MAC_ADDRESS, FRAME_SIZE, LINK, FILTER = 0x01010101, 0x00010106, 0x00010114, 0x0001010E


class UsbError(Exception):
    pass


class Stall(UsbError):
    pass


class UsbHost:
    """A host on `board`'s USB port. It runs the board while it waits, in steps of 0.1 ms."""

    def __init__(self, board, timeout=5):
        self.board, self.timeout = board, timeout
        self.address, self.toggles, self.size = 0, {}, 8

    def wait(self, ready, what):
        end = self.board.cycles + self.timeout * self.board.HZ
        while not (result := ready()):
            if self.board.cycles >= end:
                raise UsbError(f"no {what} within {self.timeout} s")
            self.board.run(self.board.HZ // 10000)
        return result

    def reset(self):
        """Reset the bus for 10 ms, as a hub does with a new device."""
        self.wait(lambda: self.board.usb.attached, "device")
        self.board.usb.reset(True)
        self.board.run(self.board.HZ // 100)
        self.board.usb.reset(False)
        self.address, self.toggles = 0, {}

    def answer(self, result, what):
        if result is None:
            raise UsbError(f"no answer to {what}")
        if result == STALL:
            raise Stall(f"stall on {what}")
        return result

    def out(self, endpoint, data):
        """Send one packet if the device has room for it."""
        toggle = self.toggles.get(endpoint, False)
        if self.answer(self.board.usb.out(self.address, endpoint, toggle, data), f"OUT {endpoint}") == NAK:
            return False
        self.toggles[endpoint] = not toggle
        return True

    def in_(self, endpoint):
        """One packet from the device, or None."""
        key = endpoint | 0x80
        result = self.answer(self.board.usb.in_(self.address, endpoint), f"IN {endpoint}")
        if result == NAK:
            return None
        if result[0] != self.toggles.get(key, False):
            raise UsbError(f"wrong data toggle on IN {endpoint}")
        self.toggles[key] = not result[0]
        return result[1]

    def control(self, kind, request, value=0, index=0, data=b"", length=0):
        """A control transfer: sends `data`, or returns up to `length` bytes."""
        what = f"request {kind:#x}/{request}"
        setup = struct.pack("<BBHHH", kind, request, value, index, length or len(data))
        self.answer(self.board.usb.setup(self.address, setup), what)
        self.toggles[0] = self.toggles[0x80] = True
        got = b""
        if length:
            while len(got) < length:
                part = self.wait(lambda: [p] if (p := self.in_(0)) is not None else None, what)[0]
                got += part
                if len(part) < self.size:
                    break
            self.toggles[0] = True
            self.wait(lambda: self.out(0, b""), what + " status")
        else:
            for at in range(0, len(data), self.size):
                self.wait(lambda: self.out(0, data[at:at + self.size]), what)
            self.toggles[0x80] = True
            if self.wait(lambda: [p] if (p := self.in_(0)) is not None else None, what + " status") != [b""]:
                raise UsbError(f"data in the status stage of {what}")
        return got

    def descriptor(self, kind, index=0, length=255, language=0):
        return self.control(0x80, 6, kind << 8 | index, language, length=length)

    def text(self, index):
        return self.descriptor(3, index, language=0x409)[2:].decode("utf-16-le") if index else ""

    def enumerate(self, address=5):
        """Reset the device, give it an address, read its descriptors and choose its first configuration."""
        self.reset()
        self.size = self.descriptor(1, length=8)[7]
        self.control(0, 5, address)
        self.address = address
        self.device = self.descriptor(1, length=18)
        total, = struct.unpack_from("<H", self.descriptor(2, length=9), 2)
        self.configuration = self.descriptor(2, length=total)
        self.control(0, 9, self.configuration[5])
        self.toggles = {k: v for k, v in self.toggles.items() if not k & 15}


class Rndis(UsbHost):
    """The network adapter. `receive(frame)` sends a frame to the router, as for its
    Ethernet port, and `poll()` hands what it sent to `on_frame`."""

    def __init__(self, board, on_frame=lambda frame: None):
        super().__init__(board)
        self.on_frame, self.identity, self.incoming, self.waiting = on_frame, 0, b"", []

    def ask(self, kind, body):
        """An RNDIS control message and its answer."""
        self.identity += 1
        self.control(0x21, 0, data=struct.pack("<3I", kind, 12 + len(body), self.identity) + body)
        self.wait(lambda: self.in_(2), "RNDIS notification")
        answer = self.control(0xA1, 1, length=1025)
        got, size, identity, status = struct.unpack_from("<4I", answer)
        if (got, size, identity) != (kind | DONE, len(answer), self.identity):
            raise UsbError(f"unexpected RNDIS answer {answer[:16].hex()}")
        if status:
            raise UsbError(f"RNDIS status {status:#x}")
        return answer

    def query(self, oid):
        answer = self.ask(QUERY, struct.pack("<4I", oid, 0, 20, 0))
        size, at = struct.unpack_from("<2I", answer, 16)
        return answer[8 + at:8 + at + size]

    def open(self):
        """Start the adapter as an operating system's driver does."""
        self.enumerate()
        self.largest, = struct.unpack_from("<I", self.ask(INITIALIZE, struct.pack("<3I", 1, 0, 0x4000)), 36)
        self.MAC = self.query(MAC_ADDRESS)
        self.ask(SET, struct.pack("<5I", FILTER, 4, 20, 0, 0x0D))      # Directed, all multicast and broadcast.

    def receive(self, frame):
        frame = frame.ljust(60, b"\0")
        message = struct.pack("<11I", PACKET, 44 + len(frame), 36, len(frame), *[0] * 7) + frame
        if not len(message) % 64:
            message += b"\0"                # A short packet ends the transfer: Linux adds a byte for that too.
        self.waiting += [message[at:at + 64] for at in range(0, len(message), 64)]

    def poll(self):
        while self.waiting and self.out(1, self.waiting[0]):
            self.waiting.pop(0)
        while (part := self.in_(1)) is not None:
            self.incoming += part
            if len(part) < 64:
                transfer, self.incoming = self.incoming, b""
                self.unpack(transfer)

    def unpack(self, transfer):
        while len(transfer) >= 44:
            kind, size, at, length = struct.unpack_from("<4I", transfer)
            if kind != PACKET or not 44 <= size <= len(transfer) or 8 + at + length > size:
                raise UsbError(f"bad RNDIS packet {transfer[:16].hex()}")
            self.on_frame(transfer[8 + at:8 + at + length])
            transfer = transfer[size:]


class Dhcp:
    """A DHCP client on `adapter`. Feed `frame` what arrives; `lease` becomes (address, router)."""

    def __init__(self, adapter):
        self.adapter, self.lease = adapter, None

    def send(self, kind, extra=b""):
        body = struct.pack("!4BIHH", 1, 1, 6, 0, 0x502, 0, 0x8000) + bytes(16) + self.adapter.MAC.ljust(16, b"\0")
        body += bytes(192) + b"\x63\x82\x53\x63" + bytes((53, 1, kind)) + extra + b"\x37\x02\x01\x03\xff"
        body = body.ljust(300, b"\0")
        packet = ipv4(bytes(4), b"\xff" * 4, 17, struct.pack("!4H", 68, 67, 8 + len(body), 0) + body)
        self.adapter.receive(b"\xff" * 6 + self.adapter.MAC + b"\x08\x00" + packet)

    def frame(self, frame):
        if frame[12:14] != b"\x08\x00" or frame[23] != 17 or frame[36:38] != b"\0\x44":
            return
        if checksum(frame[14:34]):
            raise UsbError("bad IP checksum")
        body, options, at = frame[42:], {}, 240
        while at < len(body) and body[at] != 255:
            if not body[at]:
                at += 1
                continue
            options[body[at]] = body[at + 2:at + 2 + body[at + 1]]
            at += 2 + body[at + 1]
        if options.get(53) == b"\x02":
            self.send(3, b"\x32\x04" + body[16:20] + b"\x36\x04" + options[54])
        elif options.get(53) == b"\x05":
            self.lease = body[16:20], options.get(3)
