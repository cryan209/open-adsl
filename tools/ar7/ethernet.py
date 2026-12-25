"""The AR7's Ethernet port, and a computer plugged into it."""
import socket
import struct
import threading
from collections import deque

SOP, EOP, OWN, EOQ = 0x8000, 0x4000, 0x2000, 0x1000


class Mac:
    """The Ethernet controller at 0x08610000: descriptor queues in RAM.

    `transmit(frame)` receives what the router sends; `receive(frame)` delivers to it."""
    TX_HEAD, RX_HEAD, TX_DONE, RX_DONE = 0x600, 0x620, 0x640, 0x660

    def __init__(self, ram, interrupt, transmit):
        self.ram, self.interrupt, self.transmit = ram, interrupt, transmit
        self.registers, self.waiting = {}, deque(maxlen=256)
        self.done, self.pending = {}, 0     # Per queue register: the last finished descriptor.

    def words(self, address):
        return struct.unpack_from("<4I", self.ram, address & 0xFFFFFF)

    def update(self):
        self.interrupt(bool(self.pending & (self.registers.get(0x178, 0) | self.registers.get(0x198, 0) << 8)))

    def read(self, offset, size):
        if offset == 0x180:
            pending = self.pending & (self.registers.get(0x178, 0) | self.registers.get(0x198, 0) << 8)
            tx, rx = pending & 0xFF, pending >> 8
            return (bool(tx) << 16 | bool(rx) << 17 | ((rx & -rx).bit_length() - 1 if rx else 0) << 8
                    | ((tx & -tx).bit_length() - 1 if tx else 0))
        if self.TX_DONE <= offset < 0x680:
            return self.done.get(offset, 0)
        if 0x200 <= offset < 0x300:
            return 0
        return self.registers.get(offset, 0)

    def write(self, offset, size, value):
        if offset in (0x17C, 0x19C):        # Interrupt mask clear.
            self.registers[offset - 4] = self.registers.get(offset - 4, 0) & ~value
        elif offset in (0x178, 0x198):
            self.registers[offset] = self.registers.get(offset, 0) | value
        elif offset in (0x104, 0x108):
            enabled = self.registers.get(0x104, 0)
            self.registers[0x104] = enabled | value if offset == 0x104 else enabled & ~value
        elif offset == 0x184:               # End of interrupt: raise it again for what is left.
            self.interrupt(False)
        elif self.TX_DONE <= offset < 0x680:
            if value == self.done.get(offset):
                self.pending &= ~(1 << (offset - self.TX_DONE >> 2))
        else:
            self.registers[offset] = value
        if self.TX_HEAD <= offset < self.RX_HEAD and value:
            self.send(offset, value)
        elif self.RX_HEAD <= offset < self.TX_DONE and value:
            while self.waiting and self.deliver(self.waiting[0]):
                self.waiting.popleft()
        self.update()

    def finish(self, head, descriptor):
        queue = head - self.TX_HEAD
        self.done[self.TX_DONE + queue] = descriptor
        self.pending |= 1 << (queue >> 2)

    def send(self, head, at):
        frame, last = b"", 0
        first = at
        while at:
            following, data, buffer, flags = self.words(at)
            if flags >> 16 & SOP:
                first, frame = at, b""
            data = (data & 0xFFFFFF) + (buffer >> 16)
            frame += self.ram[data:data + (buffer & 0xFFFF)]
            if flags >> 16 & EOP:
                self.release(first, EOQ if not following else 0, at)
                self.transmit(bytes(frame))
            last, at = at, following
        self.registers[head] = 0
        self.finish(head, last)

    def release(self, first, extra, end):
        """Hand a packet's descriptors back to the driver."""
        struct.pack_into("<I", self.ram, (first & 0xFFFFFF) + 12, self.words(first)[3] & ~(OWN << 16))
        if extra:
            struct.pack_into("<I", self.ram, (end & 0xFFFFFF) + 12, self.words(end)[3] | extra << 16)

    def receive(self, frame):
        frame = frame.ljust(60, b"\0")
        if self.waiting or not self.deliver(frame):
            self.waiting.append(frame)
        self.update()

    def deliver(self, frame):
        head = self.RX_HEAD
        first = at = self.registers.get(head, 0)
        if not at or not self.registers.get(0x104, 0) & 1:
            return False
        left, used = frame, []
        while left:
            if not at:
                return False
            following, data, buffer, flags = self.words(at)
            part, left = left[:buffer & 0xFFFF], left[buffer & 0xFFFF:]
            used.append((at, data, part, following))
            at = following
        for index, (address, data, part, following) in enumerate(used):
            self.ram[data & 0xFFFFFF:(data & 0xFFFFFF) + len(part)] = part
            flags = (SOP if not index else 0) | (0 if left or index + 1 < len(used) else EOP)
            if index + 1 == len(used) and not following:
                flags |= EOQ
            struct.pack_into("<2I", self.ram, (address & 0xFFFFFF) + 8, len(part),
                             flags << 16 | (len(frame) if not index else 0))
        self.registers[head] = used[-1][3]
        self.finish(head, used[-1][0])
        return bool(first)


class Mdio:
    """The management bus at 0x08611e00 with a 100 Mbit/s full-duplex transceiver at every address."""
    PHY = {0: 0x3100, 1: 0x786D, 2: 0x0022, 3: 0x1610, 4: 0x01E1, 5: 0x45E1, 6: 1}

    def __init__(self):
        self.control, self.access = 0, 0

    def read(self, offset, size):
        return {0x00: 0x00070101, 0x04: self.control, 0x08: 0xFFFFFFFF, 0x0C: 0xFFFFFFFF,
                0x80: self.access}.get(offset, 0)

    def write(self, offset, size, value):
        if offset == 0x04:
            self.control = value
        elif offset == 0x80 and value & 0x80000000:
            result = 0 if value & 0x40000000 else self.PHY.get(value >> 21 & 31, 0)
            self.access = value & 0x7FFF0000 | 0x20000000 | result


def checksum(data):
    data += b"\0" * (len(data) & 1)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def ipv4(source, target, protocol, payload, identity=0):
    header = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), identity, 0x4000, 64, protocol, 0, source, target)
    return header[:10] + struct.pack("!H", checksum(header)) + header[12:] + payload


def segment(source, target, ports, sequence, acknowledge, flags, data=b"", options=b""):
    """A TCP segment with its checksum."""
    head = struct.pack("!HHIIBBHHH", *ports, sequence & 0xFFFFFFFF, acknowledge & 0xFFFFFFFF,
                       (20 + len(options)) << 2, flags, 0xFFFF, 0, 0) + options
    pseudo = source + target + struct.pack("!BBH", 0, 6, len(head) + len(data))
    return head[:16] + struct.pack("!H", checksum(pseudo + head + data)) + head[18:] + data


class Connection:
    """One TCP connection from the computer to a web server, relayed to `client`."""

    def __init__(self, lan, port, client, server):
        self.lan, self.port, self.client, self.server = lan, port, client, server
        self.sent, self.received, self.acknowledged = 1000, 0, 1000
        self.window, self.open, self.closing, self.queue = 0, False, False, b""
        self.connect()

    def connect(self):
        self.sent = 1000
        self.output(2, options=b"\x02\x04\x05\xb4")

    def output(self, flags, data=b"", options=b""):
        self.lan.ip(6, segment(self.lan.address, self.server, (self.port, 80), self.sent, self.received,
                               flags, data, options), self.server)
        self.sent += len(data) + bool(flags & 3)

    def push(self):
        """Send what the window allows. `queue` starts at the first unacknowledged byte."""
        while self.open and (at := self.sent - self.acknowledged) < min(len(self.queue), self.window, 5840):
            self.output(0x18, self.queue[at:at + 1400])

    def again(self):
        """Repeat what the router has not acknowledged. It drops packets when its accept queue is full."""
        if not self.open:
            self.connect()
        elif self.sent != self.acknowledged:
            self.sent = self.acknowledged
            self.push()

    def input(self, sequence, acknowledge, flags, window, data):
        """Handle a segment. Returns True once the connection is finished."""
        if flags & 4:               # The router's firewall limits new connections: `poll` tries again.
            return self.open
        self.window = window
        if flags & 2:
            if not self.open:
                self.received, self.acknowledged, self.open = sequence + 1, self.sent, True
            self.output(0x10)
            self.push()
            return False
        news = acknowledge - self.acknowledged
        if flags & 0x10 and 0 < news <= len(self.queue):
            self.queue, self.acknowledged = self.queue[news:], acknowledge
            self.sent = max(self.sent, acknowledge)
        if data or flags & 1:
            if sequence == self.received & 0xFFFFFFFF:
                self.received += len(data) + (flags & 1)
                try:
                    self.client.sendall(data)
                except OSError:
                    self.output(0x14)
                    return True
                if flags & 1:
                    self.output(0x11)
                    return True
            self.output(0x10)
        self.push()
        return False


class Lan:
    """A computer at `address` on the router's Ethernet port.

    `listen(port)` opens a local port whose connections reach the router's web
    server, or the one at another address through the router. `poll()` moves what
    has arrived; call it between CPU runs.

    `address` is on the router's network, 10.0.0.0/8, but outside the
    10.1.1.2 to 10.1.1.254 that its DHCP server gives to others."""
    MAC = b"\x02\0\0\0\0\x10"

    def __init__(self, router="10.1.1.1", address="10.1.2.1"):
        self.router, self.address = socket.inet_aton(router), socket.inet_aton(address)
        self.router_mac, self.mac, self.connections = None, None, {}
        self.events, self.port, self.held = deque(), 20000, []
        self.pings, self.retry = [], 0

    def ethernet(self, kind, payload, target=None):
        self.mac.receive((target or self.router_mac) + self.MAC + struct.pack("!H", kind) + payload)

    @staticmethod
    def close(client):
        try:
            client.shutdown(socket.SHUT_RDWR)       # Also wakes `relay`.
        except OSError:
            pass
        client.close()

    def reset(self):
        """The router restarted: drop what it no longer knows about."""
        for connection in self.connections.values():
            self.close(connection.client)
        self.connections.clear()
        self.held.clear()
        self.router_mac = None

    def ip(self, protocol, payload, target=None):
        packet = ipv4(self.address, target or self.router, protocol, payload)
        if self.router_mac:
            self.ethernet(0x800, packet)
        else:
            self.held.append(packet)
            self.ask()

    def ask(self):
        self.ethernet(0x806, struct.pack("!HHBBH6s4s6s4s", 1, 0x800, 6, 4, 1, self.MAC, self.address, bytes(6),
                                         self.router), b"\xff" * 6)

    def ping(self, sequence=1, target=None):
        body = struct.pack("!BBHHH", 8, 0, 0, 7, sequence) + b"ping"
        self.ip(1, body[:2] + struct.pack("!H", checksum(body)) + body[4:], target and socket.inet_aton(target))

    def frame(self, frame):
        """A frame from the router."""
        kind, = struct.unpack_from("!H", frame, 12)
        if kind == 0x806:
            operation, sender, address, _, target = struct.unpack_from("!H6s4s6s4s", frame, 20)
            if operation == 1 and target == self.address:
                self.ethernet(0x806, struct.pack("!HHBBH6s4s6s4s", 1, 0x800, 6, 4, 2, self.MAC, self.address,
                                                 sender, address), sender)
            if address == self.router:
                self.router_mac = sender
                held, self.held = self.held, []
                for packet in held:
                    self.ethernet(0x800, packet)
        elif kind == 0x800 and frame[30:34] == self.address:
            head = (frame[14] & 15) * 4
            total, = struct.unpack_from("!H", frame, 16)
            body = frame[14 + head:14 + total]
            if frame[23] == 1:
                self.pings.append(body)
            elif frame[23] == 6:
                self.tcp(body)

    def tcp(self, body):
        _, port, sequence, acknowledge, size, flags, window = struct.unpack_from("!HHIIBBH", body)
        connection = self.connections.get(port)
        if connection and connection.input(sequence, acknowledge, flags, window, body[size >> 2:]):
            del self.connections[port]
            self.close(connection.client)

    def listen(self, port, address=None):
        server = socket.create_server(("127.0.0.1", port))
        target = socket.inet_aton(address) if address else self.router
        threading.Thread(target=self.accept, args=(server, target), daemon=True).start()
        return server.getsockname()[1]

    def accept(self, server, target):
        while True:
            client, _ = server.accept()
            self.events.append((client, True, target))
            threading.Thread(target=self.relay, args=(client,), daemon=True).start()

    def relay(self, client):
        try:
            while data := client.recv(4096):
                self.events.append((client, False, data))
        except OSError:
            pass
        self.events.append((client, False, None))

    def poll(self, now=0):
        """`now` is the router's time in seconds."""
        if (self.held or self.connections) and now > self.retry:
            self.retry = now + 1        # The router ignores the first tries while it boots.
            if self.held:
                self.ask()
            for connection in self.connections.values():
                if self.router_mac:
                    connection.again()
        while self.events:
            client, new, data = self.events.popleft()
            if new:
                self.port = 20000 + (self.port - 19999) % 40000
                self.connections[self.port] = Connection(self, self.port, client, data)
                continue
            for port, connection in list(self.connections.items()):
                if connection.client is not client:
                    continue
                if data is not None:
                    connection.queue += data
                    connection.push()
                elif not connection.open:       # The client gave up.
                    del self.connections[port]
