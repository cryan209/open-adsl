"""The network at the far end of the line: a PPP access concentrator and a small test internet.

It reassembles the router's ATM cells and answers PPP over Ethernet (bridged,
RFC 2684) or over ATM (RFC 2364), whichever the router uses. Behind it, every
address answers pings, DNS queries resolve to WEB, and WEB serves one page.
Nothing here reaches the real internet, unless `outside` is given
(internet.Internet): then only 203.0.113.x and names under .test stay here.
"""
import socket
import struct
from collections import deque

import aal5

from . import atm_oam
from .ethernet import checksum, ipv4, segment

LLC_ETHERNET, VC_ETHERNET = bytes.fromhex("aaaa030080c200070000"), bytes(2)
LLC_PPP = bytes.fromhex("fefe03cf")
LCP, PAP, CHAP, IPCP, IP = 0xC021, 0xC023, 0xC223, 0x8021, 0x0021
REQUEST, ACK, NAK, REJECT, TERMINATE, TERMINATED, _, PROTOCOL_REJECT, ECHO, REPLY = range(1, 11)
WEB = "203.0.113.80"
QUEUE = 1400                            # Cells that may wait for the line when more arrive from outside: 2 to 3 s.
PAGE = b"<html><title>It works</title><h1>Hello from the far end of the line</h1></html>\n"
PAGE = b"HTTP/1.0 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\n\r\n" % len(PAGE) + PAGE


def options(data):
    found = []
    while len(data) >= 2 and 2 <= data[1] <= len(data):
        found.append((data[0], data[2:data[1]]))
        data = data[data[1]:]
    return found


def packed(items):
    return b"".join(bytes((kind, len(value) + 2)) + value for kind, value in items)


class Exchange:
    """`down` is an iterator of cells for the line and `up` takes the cells that arrive."""
    MAC, SESSION = b"\x02\0\0\0\x01\0", 0x0102
    STATION = b"\x01far end of line"          # Its ID in loopback cells.

    def __init__(self, vpi=8, vci=35, address="203.0.113.10", gateway="203.0.113.1", on_event=print, outside=None):
        self.vpi, self.vci, self.on_event = vpi, vci, on_event
        self.address, self.gateway = socket.inet_aton(address), socket.inet_aton(gateway)
        self.queue, self.reassembler = deque(), aal5.Reassembler(vci, vpi)
        self.encapsulation, self.router, self.magic = None, None, b"exch"
        self.identity, self.open, self.user = 0, set(), None
        self.packets = {"up": 0, "down": 0}
        self.streams, self.outside = {}, outside
        self.circuits = {(vpi, vci)}    # Those that exist here. Only the first carries packets.
        self.answers, self.defects = [], 0      # Tags of our loopbacks that the modem answered; its RDI cells.
        if outside:
            outside.deliver = self.arrive

    def __iter__(self):
        return self

    def __next__(self):
        if not self.queue:
            raise StopIteration         # Only for now: the caller asks again each frame.
        return self.queue.popleft()

    def up(self, cell):
        word = int.from_bytes(cell[:4], "big")
        flow = atm_oam.flow(word)
        if flow:
            return self.maintain(word >> 20 & 0xFF, word >> 4 & 0xFFFF, flow, cell[5:])
        packet = self.reassembler.push(cell)
        if packet is None:
            return
        for prefix in (LLC_ETHERNET, LLC_PPP, VC_ETHERNET):
            if packet.startswith(prefix):
                self.encapsulation = prefix
                break
        else:
            prefix = self.encapsulation = b""
        packet = packet[len(prefix):]
        if prefix in (LLC_ETHERNET, VC_ETHERNET):
            self.ethernet(packet)
        else:
            self.ppp(packet[2:] if packet.startswith(b"\xff\x03") else packet)

    # Maintenance cells: answer the modem's line test, and test the modem.
    def maintain(self, vpi, vci, flow, data):
        known = {circuit[0] for circuit in self.circuits} if flow[0] else self.circuits
        if (vpi if flow[0] else (vpi, vci)) not in known or not atm_oam.valid(data):
            return
        if data[0] == atm_oam.RDI:
            self.defects += 1
        elif data[0] == atm_oam.LOOPBACK:
            asking, tag, location, source = atm_oam.parts(data)
            if not asking and source == self.STATION:
                self.answers.append(tag)
            elif asking and location in (self.STATION, atm_oam.EVERYONE, bytes(16)):
                self.maintenance(flow, atm_oam.loopback(False, tag, self.STATION, source), vpi, vci)

    def maintenance(self, flow, data, vpi=None, vci=None):
        vpi, vci = (self.vpi if vpi is None else vpi), (self.vci if vci is None else vci)
        self.queue.appendleft((atm_oam.header(vpi, vci, *flow), data))

    def test(self, tag, flow=(False, True)):
        """Send the modem a loopback. Its answer adds `tag` to `answers`."""
        self.maintenance(flow, atm_oam.loopback(True, tag, atm_oam.EVERYONE, self.STATION))

    def alarm(self, flow=(False, True)):
        """Report a fault further up the network (AIS), as a switch does every second while it lasts."""
        self.maintenance(flow, atm_oam.payload(atm_oam.AIS))

    def send(self, packet):
        self.queue.extend(aal5.segment(self.encapsulation + packet, self.vci, self.vpi))

    # PPP over Ethernet.
    def ethernet(self, frame):
        kind, = struct.unpack_from("!H", frame, 12)
        if kind not in (0x8863, 0x8864) or len(frame) < 20:
            return
        self.router = frame[6:12]
        code, session, size = struct.unpack_from("!BHH", frame, 15)
        body = frame[20:20 + size]
        if kind == 0x8864:
            if session == self.SESSION:
                self.ppp(body)
        elif code in (0x09, 0x19):              # PADI and PADR: answer PADO and PADS.
            tags = []
            while len(body) >= 4:
                tag, size = struct.unpack_from("!2H", body)
                tags.append((tag, body[4:4 + size]))
                body = body[4 + size:]
            answer = [(t, v) for t, v in tags if t in (0x0101, 0x0103)] + [(0x0102, b"exchange")]
            data = b"".join(struct.pack("!2H", t, len(v)) + v for t, v in answer)
            self.on_event("PPPoE " + ("discovery" if code == 0x09 else "session opened"))
            self.discovery(0x07 if code == 0x09 else 0x65, 0 if code == 0x09 else self.SESSION, data)
            self.open.clear()
        elif code == 0xA7:
            self.on_event("PPPoE session closed")
            self.open.clear()

    def discovery(self, code, session, data):
        self.send((self.router + self.MAC + struct.pack("!HBBHH", 0x8863, 0x11, code, session, len(data))
                   + data).ljust(60, b"\0"))

    # PPP.
    def frame(self, protocol, data):
        packet = struct.pack("!H", protocol) + data
        if self.encapsulation in (LLC_ETHERNET, VC_ETHERNET):
            packet = (self.router + self.MAC + struct.pack("!HBBHH", 0x8864, 0x11, 0, self.SESSION, len(packet))
                      + packet).ljust(60, b"\0")
        self.send(packet)

    def control(self, protocol, code, identity, data=b""):
        self.frame(protocol, struct.pack("!BBH", code, identity, 4 + len(data)) + data)

    def request(self, protocol, items):
        self.identity = self.identity % 255 + 1
        self.control(protocol, REQUEST, self.identity, packed(items))

    def ppp(self, packet):
        protocol, = struct.unpack_from("!H", packet)
        data = packet[2:]
        if protocol == IP:
            self.packets["up"] += 1
            return self.internet(data)
        if protocol not in (LCP, PAP, IPCP):
            self.identity = self.identity % 255 + 1
            return self.control(LCP, PROTOCOL_REJECT, self.identity, packet)
        code, identity, size = struct.unpack_from("!BBH", data)
        body = data[4:size]
        if protocol == PAP:
            name = body[1:1 + body[0]]
            self.user = name.decode("latin1"), body[2 + body[0]:].decode("latin1")
            self.on_event(f"PPP login as {self.user[0]!r}")
            self.control(PAP, ACK, identity, b"\0")
            self.request(IPCP, [(3, self.gateway)])
        elif code == REQUEST:
            self.negotiate(protocol, identity, options(body))
        elif code == ACK:
            self.opened(protocol, "ours")
        elif code == ECHO and protocol == LCP:
            self.control(LCP, REPLY, identity, self.magic + body[4:])
        elif code == TERMINATE:
            self.control(protocol, TERMINATED, identity)
            if protocol == LCP:
                self.on_event("PPP closed")
                self.open.clear()

    def negotiate(self, protocol, identity, asked):
        if protocol == LCP:
            if (LCP, "theirs") not in self.open:
                self.request(LCP, [(1, struct.pack("!H", 1492)), (3, struct.pack("!H", PAP)), (5, self.magic)])
            refused = [(k, v) for k, v in asked if k not in (1, 2, 5, 7, 8)]
            wrong = []
        else:
            wanted = {3: self.address, 129: self.gateway, 131: self.gateway}
            refused = [(k, v) for k, v in asked if k not in wanted]
            wrong = [(k, wanted[k]) for k, v in asked if k in wanted and v != wanted[k]]
        if refused:
            self.control(protocol, REJECT, identity, packed(refused))
        elif wrong:
            self.control(protocol, NAK, identity, packed(wrong))
        else:
            self.control(protocol, ACK, identity, packed(asked))
            self.opened(protocol, "theirs")

    @property
    def connected(self):
        return {(IPCP, "ours"), (IPCP, "theirs")} <= self.open

    def opened(self, protocol, side):
        self.open.add((protocol, side))
        if protocol == IPCP and self.connected:
            self.on_event(f"PPP connected, router address {socket.inet_ntoa(self.address)}")

    # The test internet.
    def reply(self, source, protocol, payload):
        self.packets["down"] += 1
        self.frame(IP, ipv4(source, self.address, protocol, payload))

    def arrive(self, packet):
        """A packet from the real internet. The line is slow: drop what it cannot take soon, as a real one does."""
        if self.connected and len(self.queue) < QUEUE:
            self.packets["down"] += 1
            self.frame(IP, packet)

    def internet(self, packet):
        if self.outside and packet[16:19] != self.gateway[:3]:
            return self.outside.send(packet)
        head, total = (packet[0] & 15) * 4, struct.unpack_from("!H", packet, 2)[0]
        protocol, target, body = packet[9], packet[16:20], packet[head:total]
        if protocol == 1 and body[0] == 8:
            answer = b"\0\0\0\0" + body[4:]
            self.reply(target, 1, answer[:2] + struct.pack("!H", checksum(answer)) + answer[4:])
        elif protocol == 17 and struct.unpack_from("!H", body, 2)[0] == 53:
            self.resolve(target, body)
        elif protocol == 6:
            self.tcp(target, body)

    def resolve(self, server, body):
        port, _, _, _ = struct.unpack_from("!4H", body)
        query = body[8:]
        end = 12
        while end < len(query) and query[end]:
            end += query[end] + 1
        question = query[12:end + 5]
        wanted = struct.unpack_from("!H", question, len(question) - 4)[0] == 1

        def answer(code, addresses):
            data = (query[:2] + struct.pack("!5H", 0x8180 | code, 1, len(addresses), 0, 0) + question
                    + b"".join(b"\xc0\x0c" + struct.pack("!2HIH", 1, 1, 60, 4) + a for a in addresses))
            self.reply(server, 17, struct.pack("!4H", 53, port, 8 + len(data), 0) + data)
        labels, at = [], 0
        while at < len(question) - 5:
            labels.append(question[at + 1:at + 1 + question[at]].decode("latin1"))
            at += question[at] + 1
        if self.outside and wanted and labels[-1:] != ["test"]:
            self.outside.resolve(".".join(labels), answer)
        else:
            answer(0, [socket.inet_aton(WEB)] if wanted else [])

    def tcp(self, server, body):
        port, service, sequence, _, size, flags = struct.unpack_from("!HHIIBB", body)
        data, key = body[size >> 2:], (server, service, port)

        def send(ours, flags, data=b""):
            self.reply(server, 6, segment(server, self.address, (service, port), ours, theirs, flags, data))
        theirs = sequence + len(data) + bool(flags & 3)
        if flags & 4:
            self.streams.pop(key, None)
        elif service != 80:
            send(0, 0x14)
        elif flags & 2:
            self.streams[key] = b""
            send(5000, 0x12)
        elif data and key in self.streams:
            self.streams[key] += data
            if b"\r\n\r\n" in self.streams[key] or b"\n\n" in self.streams[key]:
                self.streams[key] = b""
                send(5001, 0x19, PAGE)
        elif flags & 1:
            send(5002 + len(PAGE), 0x10)
            self.streams.pop(key, None)
