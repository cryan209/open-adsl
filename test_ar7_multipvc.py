"""Concurrent PVCs through the DSL-502T's unmodified Linux and line DSP."""

from collections import deque
import hashlib
from pathlib import Path
import socket
import struct
import unittest

import aal5
from test_ar7_router import FIRMWARE, IMAGE, NATIVE
from tools.ar7 import modem, router, exchange, ethernet
from tools.ar7.tidsl import parse


@unittest.skipUnless(
    NATIVE and IMAGE.exists() and FIRMWARE,
    "needs the native library, AU V1 image and AR7_DLINK_DSP",
)
class FirmwareMultiPvcTests(unittest.TestCase):
    def test_simultaneous_pvcs(self):
        """Factory PPPoE/NAT on 8/35 and a guest-created static IP VC on 0/100."""
        board = router.Router(IMAGE.read_bytes())
        console = modem.Console(board)
        ppp_dest = socket.inet_aton("203.0.113.80")
        static_dest = socket.inet_aton("198.51.100.2")
        LLC = exchange.LLC_ETHERNET
        PEER_MAC = bytes.fromhex("020000000099")
        rounds, size = 24, 1200
        stage = 0
        seq = 1
        got = set()

        class Done(Exception):
            pass

        def payload(vci):
            prefix = struct.pack(">HH", vci, seq)
            return prefix + hashlib.shake_256(prefix).digest(size - len(prefix))

        def icmp(kind, ident, sequence, data):
            body = struct.pack(">BBHHH", kind, 0, 0, ident, sequence) + data
            return body[:2] + struct.pack(">H", ethernet.checksum(body)) + body[4:]

        class PPP(exchange.Exchange):
            def internet(self, packet):
                head = (packet[0] & 15) * 4
                length = struct.unpack_from(">H", packet, 2)[0]
                ip, body = packet[:head], packet[head:length]
                assert ip[12:20] == self.address + ppp_dest, ip.hex()
                assert (
                    ip[9] == 1 and ethernet.checksum(ip) == ethernet.checksum(body) == 0
                )
                assert body[0] == 8 and body[8:] == payload(35), body[:24].hex()
                super().internet(packet)
                print("ppp exact upstream", seq, flush=True)

        class Routed:
            def __init__(self):
                self.reassembler = aal5.Reassembler(100, 0)
                self.queue = deque()
                self.packets = 0

            def up(self, cell):
                packet = self.reassembler.push(cell)
                if packet is None:
                    return
                print("static packet", len(packet), packet[:40].hex(), flush=True)
                assert packet.startswith(LLC), packet[:40].hex()
                frame = packet[len(LLC) :]
                kind = frame[12:14]
                if kind == b"\x08\x06":
                    arp = frame[14:]
                    print("static ARP", arp.hex(), flush=True)
                    if arp[6:8] == b"\0\x01" and arp[24:28] == static_dest:
                        reply = (
                            arp[:6]
                            + b"\0\x02"
                            + PEER_MAC
                            + static_dest
                            + arp[8:14]
                            + arp[14:18]
                        )
                        packet = (
                            LLC + frame[6:12] + PEER_MAC + kind + reply.ljust(46, b"\0")
                        )
                        self.queue.extend(aal5.segment(packet, 100, 0))
                    return
                assert kind == b"\x08\0", kind.hex()
                ip = frame[14:34]
                body = frame[34 : 14 + int.from_bytes(ip[2:4], "big")]
                assert ip[12:20] == board.lan.address + static_dest, ip.hex()
                assert ethernet.checksum(ip) == ethernet.checksum(body) == 0
                assert body[0] == 8 and body[8:] == payload(100), body[:24].hex()
                self.packets += 1
                ident, sequence = struct.unpack_from(">HH", body, 4)
                answer = ethernet.ipv4(
                    static_dest,
                    board.lan.address,
                    1,
                    icmp(0, ident, sequence, body[8:]),
                )
                self.queue.extend(
                    aal5.segment(LLC + frame[6:12] + PEER_MAC + kind + answer, 100, 0)
                )
                print("static exact upstream", seq, flush=True)

        ppp = PPP(vpi=8, vci=35, on_event=lambda x: print("PPP", x, flush=True))
        static = Routed()

        class Mux:
            def __init__(self):
                self.peers = {(8, 35): ppp, (0, 100): static}
                self.cursor = 0
                self.overlap = 0
                self.counts = {k: [0, 0] for k in self.peers}

            def __iter__(self):
                return self

            def __next__(self):
                # Allow the initial static ARP exchange before holding the
                # faster peer's reply; then alternate the queued ATM cells.
                if (
                    stage == 3
                    and ppp.packets["up"] != static.packets
                    and not static.queue
                ):
                    raise StopIteration
                if all(p.queue for p in self.peers.values()):
                    self.overlap += 1
                for n in range(2):
                    i = (self.cursor + n) % 2
                    k = list(self.peers)[i]
                    p = self.peers[k]
                    if p.queue:
                        self.cursor = (i + 1) % 2
                        self.counts[k][1] += 1
                        return p.queue.popleft()
                raise StopIteration

            def up(self, cell):
                word = int.from_bytes(cell[:4], "big")
                k = (word >> 20 & 255, word >> 4 & 65535)
                if k in self.peers:
                    self.counts[k][0] += 1
                    self.peers[k].up(cell)

        mux = Mux()
        next_at = None
        start_cycles = 0

        def send():
            for dest, vci in ((ppp_dest, 35), (static_dest, 100)):
                board.lan.ip(1, icmp(8, vci, seq, payload(vci)), dest)

        def step():
            nonlocal stage, seq, next_at, start_cycles
            console()
            if stage == 0 and board.cycles > 180 * board.HZ:
                raise RuntimeError("PPP did not open after boot")
            if stage == 0 and ppp.connected:
                stage = 1
                start_cycles = board.cycles
                board.uart.feed(
                    b"\n\nifconfig -a; cat /proc/net/atm/pvc; br2684ctl -b -c 1 -e 0 -a 0.0.100; ifconfig nas1 198.51.100.1 netmask 255.255.255.0 up; ifconfig nas1; cat /proc/net/atm/pvc; route -n; echo PVCREADY\n"
                )
            if stage == 1 and b"\nPVCREADY" in board.sent:
                stage = 2
                print("configured circuits", board.sar.circuits, flush=True)
                assert {8 << 16 | 35, 100} <= board.sar.circuits.keys(), (
                    board.sar.circuits
                )
                board.uart.feed(
                    b"iptables -I FORWARD -i br0 -o nas1 -j ACCEPT; iptables -I FORWARD -i nas1 -o br0 -j ACCEPT; sleep 5; route -n; ifconfig ppp0; echo RUNREADY\n"
                )
            if stage == 2 and b"\nRUNREADY" in board.sent:
                stage = 3
                send()
            if stage == 3:
                assert driver.connected, (
                    "DSL disconnected during simultaneous PVC traffic"
                )
                while board.lan.pings:
                    body = board.lan.pings.pop(0)
                    ident, sequence = struct.unpack_from(">HH", body, 4)
                    print(
                        "LAN reply",
                        body[0],
                        ident,
                        sequence,
                        len(body),
                        body[:36].hex(),
                        flush=True,
                    )
                    assert body[0] == 0 and ethernet.checksum(body) == 0
                    assert (
                        ident in (35, 100)
                        and sequence == seq
                        and body[8:] == payload(ident)
                    )
                    assert ident not in got
                    got.add(ident)
                    if got == {35, 100}:
                        print("round exact", seq, flush=True)
                        if seq == rounds:
                            raise Done
                        got.clear()
                        seq += 1
                        next_at = board.cycles + board.HZ // 4
                if next_at is not None and board.cycles >= next_at:
                    next_at = None
                    send()
            if stage and board.cycles - start_cycles > 180 * board.HZ:
                raise RuntimeError(
                    f"timeout stage={stage} seq={seq} got={got}, counts={mux.counts}, SAR={board.sar.circuits}"
                )

        driver = modem.LiveDriver(
            board, parse(Path(FIRMWARE).read_bytes()), mux, idle=step
        )
        try:
            modem.connect(driver)
        except Done:
            assert driver.connected and board.restarts == 0
            assert ppp.packets == {"up": rounds, "down": rounds}
            assert static.packets == rounds
            assert not ppp.reassembler.errors and not static.reassembler.errors
            assert mux.overlap > 0 and board.sar.dropped == 0
            print(
                f"PASS {rounds * size * 4:,} payload bytes exact, cells {mux.counts}, overlap {mux.overlap}, drops {board.sar.dropped}",
                flush=True,
            )
        else:
            raise RuntimeError("line ended before completion")


if __name__ == "__main__":
    unittest.main()
