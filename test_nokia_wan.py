"""Static IP and PPPoA WAN tests through native R04 Ethernet and ATM drivers."""
from collections import deque
import hashlib
from importlib.util import find_spec
import os
from pathlib import Path
from struct import pack, unpack_from
import unittest

import aal5
from tools.nz_pppoa import checksum

ROM_DIR = os.environ.get("NOKIA_ROM_DIR")
VCI = 35
LLC = bytes.fromhex("aaaa030000000800")
ROUTER, LAN = bytes.fromhex("020000000011"), bytes.fromhex("020000000002")
GATEWAY, CLIENT, SERVER = bytes((192, 0, 2, 1)), bytes((192, 0, 2, 2)), bytes((198, 51, 100, 2))
IP = b"\x08\0"
ARP = bytes.fromhex("0806000108000604")


def config(vcc1, common=b""):
    return (b"system\r\neth\r\n ip address 192.0.2.1 255.255.255.0\r\nvcc1\r\n" + vcc1
            + b"vcc2\r\nvcc3\r\nvcc4\r\nvcc5\r\nvcc6\r\nvcc7\r\nvcc8\r\nvbridge\r\nmngtvcc\r\ncommon\r\n"
            + common)


CFG = config(b" pvc 0 35 ip-llc\r\n ip address 198.51.100.1 255.255.255.0\r\n")
PPP_CFG = config(b" pvc 0 100 ppp-vc\r\n ppp authentication pap\r\n ppp username nokia-lab\r\n"
                 b" ppp password lab-only\r\n ip address 0.0.0.0 0.0.0.0\r\n ip napt\r\n",
                 b" ip route 0.0.0.0 0.0.0.0 0.0.0.0 vcc1\r\n")


class Replied(Exception):
    """Stop the isolated bench as soon as the expected LAN replies arrive."""


def checked(data, offset):
    return data[:offset] + pack(">H", checksum(data)) + data[offset + 2:]


def ping(src, dst, kind, body):
    icmp = checked(bytes((kind, 0, 0, 0)) + body, 2)
    ip = pack(">BBHHHBBH", 0x45, 0, 20 + len(icmp), 0, 0, 64, 1, 0) + src + dst
    return checked(ip, 10) + icmp


@unittest.skipUnless(ROM_DIR and find_spec("unicorn") and find_spec("numpy"),
                     "requires archived fixtures, Unicorn and NumPy")
class NokiaWanTests(unittest.TestCase):
    def boot(self, cfg):
        from tools.nokia.sar import Sar
        from tools.nokia.wrapper import boot_wrapper

        router = (Path(ROM_DIR) / "Gx1x2230.R04").read_bytes()
        boot = (Path(ROM_DIR) / "1-Bxxxx110.R01").read_bytes()
        host = boot_wrapper(router, boot=boot, board_selector=0x21, board_config=1,
                            startup_cfg=cfg, mac=ROUTER).host
        link = host.modem.host_link
        link.sar = Sar(link.exceptions.vm)
        return host

    @staticmethod
    def line(host, peer, tick, superframes, *, outage=(), activate=True):
        from gdmt_init import Profile
        from tools.nokia.modem_dsp import StartupReceiver
        from tools.nokia.training import run

        receiver = StartupReceiver(host.modem, on_advance=tick, activate=activate)
        return run(host.upload.modem, remote_tones_detector=receiver,
                   profile=Profile(showtime_superframes=superframes, outage=outage),
                   native_dispatch=True, rms_pilot=True,
                   native_indicators=True, central_exchange=peer, remote_exchange=host.modem.host_link.sar)

    def test_pppoa_napt_after_native_retrain(self):
        from tools.ar7.exchange import Exchange, IPCP, LCP

        host = self.boot(PPP_CFG)
        peer = Exchange(vpi=0, vci=100, on_event=lambda _: None)
        session = {(p, side) for p in (LCP, IPCP) for side in ("ours", "theirs")}
        self.reload_after_outage(host, peer=peer, ready=lambda: session <= peer.open)
        # A new peer must negotiate independently before either client can send.
        self.pppoa_napt(host, rounds=2, activate=False)
        self.assertEqual(host.modem.host_link.resets, 1)

    def reload_after_outage(self, host, *, peer, ready):
        modem = host.modem
        link = modem.host_link
        original_cpu = modem.cpu
        reset_start, reload_start = link.resets, link.reloads
        command_start = len(link.commands)
        saw_wan = saw_loss = saw_ready = False

        def tick(receiver):
            nonlocal saw_wan, saw_loss, saw_ready
            synced = bool(modem.dsp.read(0xc00) & 0x2000)
            if link.sar.enabled and synced and not saw_wan:
                self.assertEqual(receiver.state, 9)
                saw_wan = True
            if saw_wan and not synced:
                saw_loss = True
            if not saw_loss and ready():
                saw_ready = True

        result, _ = self.line(host, peer, tick, 420, outage=(("down", 125, 240),))
        self.assertTrue(saw_wan and saw_loss)
        self.assertTrue(saw_ready, "initial PPP session never opened before outage")
        self.assertEqual(result.showtime_exit["R"][2], "native modem reset")
        self.complete_reload(host, original_cpu, reset_start, reload_start, command_start)

    def complete_reload(self, host, original_cpu, reset_start, reload_start, command_start):
        modem = host.modem
        link = modem.host_link
        self.assertIn(4, [command for _, command in link.commands[command_start:]])  # SET.CLOSE
        self.assertFalse(link.sar.enabled)
        self.assertEqual(link.resets, reset_start + 1)

        # No live DSL symbols during upload. Keep both board clocks running.
        boundary = len(link.commands)
        for _ in range(15000):
            modem.advance()
            if link.reloads > reload_start and modem.dsp.window_size:
                break
        else:
            self.fail(f"no logger after ARM reload: reloads={link.reloads}, tail={link.commands[-8:]}")
        self.assertIsNot(modem.cpu, original_cpu)
        self.assertEqual(link.reloads, reload_start + 1)
        commands = [command for _, command in link.commands[boundary:]]
        self.assertEqual(commands.count(0x12), sum(host.upload.batches))
        self.assertEqual(commands.count(0x14), 2)
        self.assertIn(3, commands)  # Native host activation of the fresh ARM.
        self.assertFalse(link.sar.enabled)

    def test_routed_ping_through_line(self):
        from tools.nokia.sar import READY, RX_BASE

        host = self.boot(CFG)
        modem = host.modem
        link = modem.host_link
        lan, sar = link.ethernet, link.sar
        check = self
        body = b"\x11\x22\x00\x01" + bytes(range(130))  # Spans multiple ATM cells.

        class Exchange:
            def __init__(self):
                self.queue = deque()
                self.reassembly = aal5.Reassembler(VCI)
                self.packets = 0

            def __next__(self):
                if not self.queue:
                    raise StopIteration
                return self.queue.popleft()

            def up(self, cell):
                packet = self.reassembly.push(cell)
                if packet is None:
                    return
                ip, icmp = packet[len(LLC):len(LLC) + 20], packet[len(LLC) + 20:]
                check.assertEqual(packet[:len(LLC)], LLC)
                check.assertEqual((ip[8:10], ip[12:], checksum(ip)), (b"\x3f\x01", CLIENT + SERVER, 0))
                check.assertEqual((icmp[:2], icmp[4:], checksum(icmp)), (b"\x08\0", body, 0))
                self.packets += 1
                self.queue.extend(aal5.segment(LLC + ping(SERVER, CLIENT, 0, body), VCI))

        exchange = Exchange()
        ready_at, arp_sent, injected = None, False, False

        def tick(_):
            nonlocal ready_at, arp_sent, injected
            if ready_at is None and sar.enabled:
                # The SAR starts before the WAN route is usable. Give the native
                # interface task time to process the modem's link-up notification.
                ready_at = modem.ticks + 64
            if not arp_sent and ready_at is not None and modem.ticks >= ready_at:
                arp_sent = True
                lan.send(b"\xff" * 6 + LAN + ARP + b"\x00\x01" + LAN + CLIENT + bytes(6) + GATEWAY)
            while lan.outgoing:
                frame = lan.outgoing.popleft()
                if frame.startswith(LAN + ROUTER + ARP + b"\x00\x02") and not injected:
                    injected = True
                    lan.send(ROUTER + LAN + IP + ping(CLIENT, SERVER, 8, body))
                elif frame.startswith(LAN + ROUTER + IP) and frame[26:34] == SERVER + CLIENT:
                    ip = frame[14:34]
                    icmp = frame[34:14 + int.from_bytes(ip[2:4], "big")]
                    check.assertEqual((ip[8:10], ip[12:], checksum(ip)), (b"\x3f\x01", SERVER + CLIENT, 0))
                    check.assertEqual((icmp[:2], icmp[4:], checksum(icmp)), (bytes(2), body, 0))
                    raise Replied

        try:
            self.line(host, exchange, tick, 192)
        except Replied:
            pass
        else:
            errors = sum(sink.errors for _, sink in sar.reassembly.values())
            self.fail(f"no WAN reply: injected={injected}, sent={sar.sent}, "
                      f"at exchange={exchange.packets}, received={sar.received}, "
                      f"dropped={sar.dropped}, reassembly errors={errors}")
        self.assertEqual((sar.sent, exchange.packets, sar.received, sar.dropped), (1, 1, 1, 0))
        self.assertEqual(exchange.reassembly.errors, 0)
        vm = link.exceptions.vm
        rx = int.from_bytes(vm.mem_read(RX_BASE, 4), "big")
        # R04 advanced both VCC1 consumer indices in its CPM interrupt handler
        # and returned the receive descriptor to the CPM by setting Empty.
        self.assertEqual(vm.mem_read(0x004d094e, 1), b"\x01")  # TX, 0x29f8c
        self.assertEqual(vm.mem_read(0x004d0be4, 1), b"\x01")  # RX, 0x2a6e8
        self.assertTrue(int.from_bytes(vm.mem_read(rx, 2), "big") & READY)

    def test_simultaneous_pppoa_and_routed_pvcs(self):
        """The original router runs independent VCCs on one trained DSL bearer."""
        from tools.ar7.ethernet import ipv4
        from tools.ar7.exchange import Exchange, IPCP, LCP

        cfg = PPP_CFG.replace(b"vcc2\r\n", b"vcc2\r\n pvc 0 35 ip-llc\r\n"
                              b" ip address 198.51.100.1 255.255.255.0\r\n")
        host = self.boot(cfg)
        modem = host.modem
        link = modem.host_link
        lan, sar = link.ethernet, link.sar
        check = self
        session = {(p, side) for p in (LCP, IPCP) for side in ("ours", "theirs")}
        internet = bytes((203, 0, 113, 80))
        rounds, size = 24, 1200
        seq, ready_at, sent_arp, next_round = 0, None, False, None
        replied, sent = set(), False

        def message(vci):
            prefix = pack(">HH", vci, seq)
            return prefix + hashlib.shake_256(prefix).digest(size - len(prefix))

        def udp(src, dst, sport, dport, payload):
            body = pack(">4H", sport, dport, len(payload) + 8, 0) + payload
            crc = checksum(src + dst + pack(">BBH", 0, 17, len(body)) + body)
            return body[:6] + pack(">H", crc or 0xffff) + payload

        class PppPeer(Exchange):
            def internet(self, packet):
                ip, datagram = packet[:20], packet[20:]
                check.assertLessEqual(session, self.open)
                check.assertEqual((ip[8:10], ip[12:], checksum(ip)),
                                  (b"\x3f\x11", self.address + internet, 0))
                sport = unpack_from(">H", datagram)[0]
                check.assertEqual(datagram, udp(self.address, internet, sport, 4040, message(100)))
                self.reply(internet, 17, udp(internet, self.address, 4040, sport, message(100)))

        class StaticPeer:
            def __init__(self):
                self.queue = deque()
                self.reassembler = aal5.Reassembler(35)
                self.packets = 0

            def up(self, cell):
                packet = self.reassembler.push(cell)
                if packet is None:
                    return
                ip, icmp = packet[len(LLC):len(LLC) + 20], packet[len(LLC) + 20:]
                check.assertEqual(packet[:len(LLC)], LLC)
                check.assertEqual((ip[8:10], ip[12:], checksum(ip)), (b"\x3f\x01", CLIENT + SERVER, 0))
                check.assertEqual((icmp[:2], icmp[4:], checksum(icmp)), (b"\x08\0", message(35), 0))
                self.packets += 1
                self.queue.extend(aal5.segment(LLC + ping(SERVER, CLIENT, 0, message(35)), 35))

        ppp = PppPeer(vpi=0, vci=100, on_event=lambda _: None)
        static = StaticPeer()

        class Mux:
            def __init__(self):
                self.peers = {(0, 100): ppp, (0, 35): static}
                self.turn = 0
                self.interleaved = 0
                self.cells = {key: [0, 0] for key in self.peers}

            def __iter__(self):
                return self

            def __next__(self):
                # Hold the first data reply until both independent peers
                # have answered. Then deliberately interleave AAL5 PDUs
                # at the cell level rather than sending complete packets.
                if sent and ppp.packets["up"] != static.packets:
                    raise StopIteration
                keys = tuple(self.peers)
                if all(p.queue for p in self.peers.values()):
                    self.interleaved += 1
                for n in range(len(keys)):
                    i = (self.turn + n) % len(keys)
                    key = keys[i]
                    queue = self.peers[key].queue
                    if queue:
                        self.turn = (i + 1) % len(keys)
                        self.cells[key][1] += 1
                        return queue.popleft()
                raise StopIteration

            def up(self, cell):
                word = int.from_bytes(cell[:4], "big")
                key = (word >> 20 & 255, word >> 4 & 65535)
                if key in self.peers:
                    self.cells[key][0] += 1
                    self.peers[key].up(cell)

        mux = Mux()

        def send_round():
            # Both packets enter the LAN before either response arrives.
            lan.send(ROUTER + LAN + IP + ipv4(CLIENT, internet, 17,
                     udp(CLIENT, internet, 31337, 4040, message(100))))
            lan.send(ROUTER + LAN + IP + ping(CLIENT, SERVER, 8, message(35)))

        def tick(_):
            nonlocal ready_at, sent_arp, sent, seq, next_round
            if ready_at is None and session <= ppp.open:
                ready_at = modem.ticks + 64
                check.assertEqual([sar._circuit(i) for i in range(2)], [(0, 100), (0, 35)])
                print(f"both PVCs open at tick={modem.ticks}", flush=True)
            if not sent_arp and ready_at is not None and modem.ticks >= ready_at:
                sent_arp = True
                lan.send(b"\xff" * 6 + LAN + ARP + b"\x00\x01" + LAN + CLIENT + bytes(6) + GATEWAY)
            if next_round is not None and modem.ticks >= next_round:
                next_round = None
                send_round()
            while lan.outgoing:
                frame = lan.outgoing.popleft()
                if frame.startswith(LAN + ROUTER + ARP + b"\x00\x02") and not sent:
                    sent = True
                    send_round()
                elif frame.startswith(LAN + ROUTER + IP) and frame[26:30] in (SERVER, internet):
                    ip, source = frame[14:34], frame[26:30]
                    body = frame[34:14 + int.from_bytes(ip[2:4], "big")]
                    check.assertEqual((ip[16:], checksum(ip)), (CLIENT, 0))
                    if source == SERVER:
                        vci = 35
                        check.assertEqual((ip[8:10], body[:2], body[4:], checksum(body)),
                                          (b"\x3f\x01", bytes(2), message(vci), 0))
                    else:
                        vci = 100
                        check.assertEqual(ip[8:10], b"\x3f\x11")
                        check.assertEqual(body, udp(internet, CLIENT, 4040, 31337, message(vci)))
                    check.assertNotIn(vci, replied)
                    replied.add(vci)
                    if replied == {35, 100}:
                        seq += 1
                        print(f"round {seq}/{rounds} exact on both PVCs", flush=True)
                        if seq == rounds:
                            raise Replied
                        replied.clear()
                        next_round = modem.ticks + 250

        try:
            self.line(host, mux, tick, 1024)
        except Replied:
            pass
        else:
            self.fail(f"dual PVC incomplete: {seq}/{rounds}, {replied=}, {sent=}, "
                      f"PPP={ppp.open}, cells={mux.cells}, SAR={sar.sent}/{sar.received}/"
                      f"{sar.dropped}, circuits={[sar._circuit(i) for i in range(8)]}")
        self.assertEqual(ppp.packets, {"up": rounds, "down": rounds})
        self.assertEqual(static.packets, rounds)
        self.assertEqual((ppp.reassembler.errors, static.reassembler.errors,
                          sar.dropped, sar.aal5_errors, link.resets, link.reloads),
                         (0, 0, 0, 0, 0, 0))
        self.assertGreater(mux.interleaved, 0)
        self.assertGreaterEqual(min(mux.cells[(0, 35)]), rounds * 25)
        self.assertGreaterEqual(min(mux.cells[(0, 100)]), rounds * 25)
        print(f"verified {rounds * size} payload bytes each direction on each PVC; "
              f"cells={mux.cells}, positions with both downlink queues nonempty={mux.interleaved}",
              flush=True)

    def test_pppoa_napt_through_line(self):
        self.pppoa_napt(self.boot(PPP_CFG), rounds=21)

    def test_pppoa_napt_bulk_through_line(self):
        # 24 x two distinct 1400-byte UDP datagrams gives 67,200 bytes
        # plus the downstream echo prefixes, crossing 16-entry rings repeatedly.
        self.pppoa_napt(self.boot(PPP_CFG), rounds=24, payload_size=1400)

    def test_pppoa_napt_bulk_across_two_retrains(self):
        """Keep both clients active until carrier loss, then renew at a new WAN IP."""
        host = self.boot(PPP_CFG)
        ppc = host.modem.host_link.exceptions.vm
        for epoch in range(3):
            outage = epoch < 2
            self.pppoa_napt(host, rounds=12 if outage else 24, activate=epoch == 0,
                            payload_size=1400, epoch=epoch, outage=outage)
            self.assertIs(host.modem.host_link.exceptions.vm, ppc)
            self.assertEqual(host.modem.host_link.resets, min(epoch + 1, 2))
            self.assertEqual(host.modem.host_link.reloads, min(epoch + 1, 2))

    def test_pppoa_napt_session_restart_without_carrier_loss(self):
        host = self.boot(PPP_CFG)
        self.pppoa_napt(host, rounds=4, payload_size=1400, ppp_restart=True)

    def pppoa_napt(self, host, *, rounds, activate=True, payload_size=None, epoch=0,
                   outage=False, ppp_restart=False):
        import socket
        from tools.ar7.ethernet import ipv4
        from tools.ar7.exchange import Exchange, IPCP, LCP, PAP, TERMINATE, TERMINATED

        modem = host.modem
        link = modem.host_link
        lan, sar = link.ethernet, link.sar
        original_cpu, original_ppc = modem.cpu, link.exceptions.vm
        reset_start, reload_start, command_start = link.resets, link.reloads, len(link.commands)
        check = self
        clients = {CLIENT: LAN, bytes((192, 0, 2, 3)): bytes.fromhex("020000000003")}
        local_port, server_port = 31337, 4040
        session = {(p, side) for p in (LCP, IPCP) for side in ("ours", "theirs")}
        interval = 250  # 21 rounds take more than five seconds of simulated time.
        translated_ports = {}
        translated, replied = {}, set()
        seq, next_round = 0, None
        completed, saw_sync, saw_loss = 0, False, False
        clean_at_loss = None
        old_ppp_completed, term_id, term_ack = 0, None, None
        ppp_reopened = False
        timeline = []

        def record(event):
            timeline.append((modem.ticks, event))
            if ppp_restart:
                print(f"PPP restart tick={modem.ticks} {event}", flush=True)

        def message(address):
            prefix = b"Nokia PPPoA NAPT test client " + address + pack(">HH", epoch, seq)
            if payload_size is None:
                return prefix
            # Incompressible, separate per-client/per-round content; checks
            # below compare every byte after the independent peer replies.
            return prefix + hashlib.shake_256(prefix).digest(payload_size - len(prefix))

        def udp_sum(src, dst, udp):
            return checksum(src + dst + pack(">BBH", 0, 17, len(udp)) + udp)

        def udp(src, dst, sport, dport, payload):
            data = pack(">4H", sport, dport, 8 + len(payload), 0) + payload
            return data[:6] + pack(">H", udp_sum(src, dst, data) or 0xffff) + payload

        class NatPeer(Exchange):
            def ppp(self, packet):
                nonlocal term_ack
                protocol = unpack_from(">H", packet)[0]
                if ppp_restart and protocol in (LCP, IPCP, PAP):
                    code, ident = unpack_from(">BB", packet, 2)
                    record(f"guest control protocol={protocol:04x} code={code} id={ident}")
                    if protocol == LCP and code == TERMINATED and ident == term_id:
                        check.assertIsNone(term_ack)
                        term_ack = modem.ticks
                        self.open.clear()
                        self.user = None
                        self.address = socket.inet_aton("203.0.113.77")
                        record("terminate acknowledged; peer assigns a different address on next IPCP")
                        return
                super().ppp(packet)

            def internet(self, packet):
                ip, datagram = packet[:20], packet[20:]
                check.assertLessEqual(session, self.open)
                check.assertEqual((ip[0], ip[8:10], ip[12:], checksum(ip)),
                                  (0x45, b"\x3f\x11", self.address + SERVER, 0))
                sport, dport, size, crc = unpack_from(">4H", datagram)
                payload = datagram[8:]
                addresses = {message(addr): addr for addr in clients}
                check.assertIn(payload, addresses)
                check.assertNotIn(payload, translated)
                check.assertNotIn(sport, translated.values())
                check.assertEqual(translated_ports.setdefault(addresses[payload], sport), sport)
                check.assertEqual((dport, size, udp_sum(self.address, SERVER, datagram)),
                                  (server_port, len(datagram), 0))
                check.assertNotEqual(crc, 0)
                translated[payload] = sport
                if len(translated) == len(clients):
                    # Reply in reverse order to prove the translated ports demultiplex correctly.
                    for data, port in reversed(translated.items()):
                        self.reply(SERVER, 17, udp(SERVER, self.address, server_port, port, b"echo: " + data))

        peer = NatPeer(vpi=0, vci=100, address=f"203.0.113.{10 + epoch}", on_event=lambda _: None)
        ready_at, sent_arp = None, False
        sent = set()

        def send(addr):
            data = udp(addr, SERVER, local_port, server_port, message(addr))
            lan.send(ROUTER + clients[addr] + IP + ipv4(addr, SERVER, 17, data))

        def tick(receiver):
            nonlocal ready_at, sent_arp, seq, next_round, completed, saw_sync, saw_loss, clean_at_loss
            nonlocal term_id, ppp_reopened, epoch, old_ppp_completed
            synced = sar.enabled and bool(modem.dsp.read(0xc00) & 0x2000)
            if synced:
                saw_sync = True
            elif saw_sync:
                if not saw_loss:
                    clean_at_loss = (peer.reassembler.errors, sar.dropped - dropped_start,
                                     sar.aal5_errors - aal5_start)
                    saw_loss = True
                if outage:
                    return  # A late packet may have been lost; never demand delivery through LOS.
            if ppp_restart and term_id is not None:
                check.assertFalse(saw_loss, "DSL carrier lost during PPP-only restart")
                check.assertIs(modem.cpu, original_cpu)
                check.assertEqual(link.resets, reset_start)
                if term_ack is not None and not ppp_reopened and session <= peer.open:
                    ppp_reopened = True
                    epoch += 1
                    seq = 0
                    translated.clear()
                    replied.clear()
                    translated_ports.clear()
                    sent.clear()
                    sent_arp = False
                    ready_at = modem.ticks + 50
                    record("fresh LCP/IPCP session up; resume LAN traffic")
            if ready_at is None and session <= peer.open:
                ready_at = modem.ticks + 50  # Let the firmware install the IPCP address and route.
            if not sent_arp and ready_at is not None and modem.ticks >= ready_at:
                sent_arp = True
                for addr, mac in clients.items():
                    lan.send(b"\xff" * 6 + mac + ARP + b"\x00\x01" + mac + addr + bytes(6) + GATEWAY)
            if next_round is not None and modem.ticks >= next_round:
                next_round = None
                seq += 1
                translated.clear()
                replied.clear()
                for addr in clients:
                    send(addr)
            while lan.outgoing:
                frame = lan.outgoing.popleft()
                addr = frame[38:42]
                if addr in clients and frame.startswith(clients[addr] + ROUTER + ARP + b"\x00\x02"):
                    if addr not in sent:
                        sent.add(addr)
                        send(addr)
                elif frame[12:14] == IP and frame[26:30] == SERVER:
                    ip, addr = frame[14:34], frame[30:34]
                    check.assertIn(addr, clients)
                    check.assertEqual(frame[:12], clients[addr] + ROUTER)
                    datagram = frame[34:14 + int.from_bytes(ip[2:4], "big")]
                    check.assertEqual((ip[8:10], checksum(ip)), (b"\x3f\x11", 0))
                    check.assertEqual(datagram, udp(SERVER, addr, server_port, local_port,
                                                   b"echo: " + message(addr)))
                    check.assertNotIn(addr, replied)
                    replied.add(addr)
                    if replied == clients.keys():
                        completed += 1
                        if ppp_restart and completed == rounds + 1:
                            record("both LAN clients received their first exact replies after renewal")
                        if ppp_restart and term_id is None and completed == rounds:
                            old_ppp_completed = completed
                            term_id = (peer.identity % 255) + 1
                            peer.identity = term_id
                            peer.control(LCP, TERMINATE, term_id)
                            record(f"peer LCP Terminate-Request id={term_id}")
                            next_round = None
                        elif completed == rounds * (2 if ppp_restart else 1) and not outage:
                            raise Replied
                        else:
                            next_round = modem.ticks + interval

        tx_start, rx_start, dropped_start = sar.sent, sar.received, sar.dropped
        aal5_start = sar.aal5_errors
        try:
            result, _ = self.line(host, peer, tick, 1024 if ppp_restart else (768 if payload_size else 512),
                                  activate=activate,
                                  outage=(("down", 420, 240),) if outage else ())
        except Replied:
            self.assertFalse(outage)
        else:
            if not outage:
                self.fail(f"incomplete NAPT round trip {completed}/{rounds * (2 if ppp_restart else 1)}: "
                          f"PPP={sorted(peer.open)}, sent={len(sent)}, translated={len(translated)}, "
                          f"replied={len(replied)}, SAR={sar.sent}/{sar.received}; timeline={timeline[-16:]}")
            self.assertTrue(saw_sync and saw_loss)
            self.assertEqual(result.showtime_exit["R"][2], "native modem reset")
            self.assertGreaterEqual(completed, rounds)
            self.assertEqual(clean_at_loss, (0, 0, 0))
        self.assertEqual(peer.user, ("nokia-lab", "lab-only"))
        self.assertEqual(peer.encapsulation, b"")  # RFC 2364 VC multiplexing, no LLC header.
        count = completed * len(clients)
        if outage:
            self.assertGreaterEqual(min(peer.packets.values()), count)
        else:
            self.assertEqual(completed, rounds * (2 if ppp_restart else 1))
            self.assertEqual(peer.packets, {"up": count, "down": count})
            self.assertEqual((peer.reassembler.errors, sar.dropped - dropped_start,
                              sar.aal5_errors - aal5_start), (0, 0, 0))
        self.assertGreaterEqual(min(sar.sent - tx_start, sar.received - rx_start), count)
        if ppp_restart:
            self.assertEqual(old_ppp_completed, rounds)
            self.assertIsNotNone(term_ack)
            self.assertTrue(ppp_reopened)
            self.assertEqual(peer.address, socket.inet_aton("203.0.113.77"))
            self.assertFalse(saw_loss)
            self.assertEqual((link.resets, link.reloads), (reset_start, reload_start))
            self.assertIs(modem.cpu, original_cpu)
            self.assertIs(link.exceptions.vm, original_ppc)
            self.assertNotIn(4, [command for _, command in link.commands[command_start:]])
        if payload_size:
            print(f"epoch={epoch} WAN={socket.inet_ntoa(peer.address)} completed={completed} "
                  f"verified_up={count * payload_size} verified_down={count * (payload_size + 6)} "
                  f"outage={outage}", flush=True)
        if outage:
            self.complete_reload(host, original_cpu, reset_start, reload_start, command_start)


if __name__ == "__main__":
    unittest.main()
