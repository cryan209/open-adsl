"""Serve the original Nokia Mrouter web UI on an isolated loopback relay."""
import argparse
from concurrent.futures import Future
from http.client import HTTPException, HTTPResponse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from itertools import cycle
from pathlib import Path
from queue import Empty, Queue
from struct import pack, unpack_from
from threading import Lock, Thread

from tools.nz_pppoa import checksum
from .wrapper import boot_wrapper

ROUTER_MAC = bytes.fromhex("020000000011")
PEER_MAC = bytes.fromhex("020000000002")
ROUTER_IP = bytes((192, 0, 2, 1))
PEER_IP = bytes((192, 0, 2, 2))
ARP = bytes.fromhex("0806000108000604")
MSS = 536
MAX_REQUEST = 64 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
MASK = 0xffffffff
FIN, SYN, RST, PSH, ACK = 1, 2, 4, 8, 16


def tcp_frame(src_mac, dst_mac, src_ip, dst_ip, src, dst, seq, ack, flags, body=b""):
    tcp = pack(">HHIIBBHHH", src, dst, seq, ack, 0x50, flags, 8192, 0, 0) + body
    check = checksum(src_ip + dst_ip + pack(">BBH", 0, 6, len(tcp)) + tcp)
    ip = pack(">BBHHHBBH", 0x45, 0, 20 + len(tcp), 0, 0, 64, 6, 0) + src_ip + dst_ip
    return (dst_mac + src_mac + b"\x08\x00" + ip[:10] + pack(">H", checksum(ip)) + ip[12:]
            + tcp[:16] + pack(">H", check) + tcp[18:])


def tcp_segment(frame, port):
    if len(frame) < 54 or frame[:14] != PEER_MAC + ROUTER_MAC + b"\x08\x00":
        return None
    ihl = (frame[14] & 15) * 4
    size, _, fragment = unpack_from(">HHH", frame, 16)
    if (frame[14] >> 4 != 4 or not 20 <= ihl <= size - 20 or len(frame) < 14 + size
            or fragment & 0x3fff or frame[23] != 6 or frame[26:34] != ROUTER_IP + PEER_IP
            or checksum(frame[14:14 + ihl])):
        return None
    tcp = frame[14 + ihl:14 + size]
    src, dst, seq, ack, offset, flags = unpack_from(">HHIIBB", tcp)
    header = (offset >> 4) * 4
    if (src, dst) != (80, port) or not 20 <= header <= len(tcp):
        return None
    if checksum(ROUTER_IP + PEER_IP + pack(">BBH", 0, 6, len(tcp)) + tcp):
        return None
    return seq, ack, flags, tcp[header:]


class WebPeer:
    """One HTTP/1.0 exchange at a time over the guest SCC2 Ethernet rings.

    This is a fixed two-node TCP peer, not a general network stack. It sends
    one request segment at a time and ACKs in-order guest data. Nothing is
    routed to the host apart from the HTTP response to the loopback caller.
    """

    def __init__(self, modem):
        self.modem = modem
        self.lan = modem.host_link.ethernet
        self.ports = cycle(range(49152, 65536))

    def _receive(self, port):
        while self.lan.outgoing:
            frame = self.lan.outgoing.popleft()
            if (frame[6:22] == ROUTER_MAC + ARP + b"\x00\x01"
                    and frame[22:32] == ROUTER_MAC + ROUTER_IP and frame[38:42] == PEER_IP):
                self.lan.send(ROUTER_MAC + PEER_MAC + ARP + b"\x00\x02"
                              + PEER_MAC + PEER_IP + ROUTER_MAC + ROUTER_IP)
            segment = tcp_segment(frame, port)
            if segment is not None:
                yield segment

    def exchange(self, request):
        steps = self._exchange(request)
        while True:
            try:
                next(steps)
            except StopIteration as done:
                return done.value
            self.modem.advance()

    def _exchange(self, request):
        """Yield for a guest tick before reading the port again."""
        if not 0 < len(request) <= MAX_REQUEST:
            raise ValueError("request exceeds the bench relay limit")
        port = next(self.ports)
        seq, received = 1000, 0
        response = bytearray()

        def send(flags, data=b""):
            self.lan.send(tcp_frame(PEER_MAC, ROUTER_MAC, PEER_IP, ROUTER_IP,
                                    port, 80, seq, received, flags, data))

        for tick in range(180):
            if tick % 60 == 0:
                send(SYN)
            yield
            for remote, ack, flags, _ in self._receive(port):
                if ack != seq + 1 or not flags & ACK:
                    continue
                if flags & RST:
                    raise ConnectionRefusedError("Nokia HTTP port is closed")
                if flags & SYN:
                    received = (remote + 1) & MASK
                    break
            else:
                continue
            break
        else:
            raise TimeoutError("no SYN-ACK from Nokia HTTP port")

        seq += 1
        send(ACK)
        pos = 0
        closing = False
        try:
            # Allow time for the guest to drain a response and close. Missing
            # request ACKs are retried with the same sequence, not a new POST.
            retry = 0
            for tick in range(4000):
                chunk = request[pos:pos + MSS]
                if chunk and not closing and tick >= retry:
                    send(ACK | PSH, chunk)
                    retry = tick + 120
                yield
                for remote, ack, flags, body in self._receive(port):
                    if flags & RST:
                        raise ConnectionResetError("Nokia reset the HTTP connection")
                    if closing and flags & ACK and ack == seq + 1:
                        return bytes(response)
                    if chunk and flags & ACK and ack == seq + len(chunk):
                        pos += len(chunk)
                        seq = ack
                        chunk = b""
                        retry = tick + 1
                    if not (body or flags & FIN):
                        continue
                    overlap = (received - remote) & MASK
                    if overlap <= len(body) and not closing:
                        response.extend(body[overlap:])
                        if len(response) > MAX_RESPONSE:
                            raise ValueError("response exceeds the bench relay limit")
                        received = (remote + len(body) + bool(flags & FIN)) & MASK
                        closing = bool(flags & FIN)
                        if closing:
                            send(ACK | FIN)
                            deadline = tick + 40
                            continue
                    send(ACK | FIN if closing else ACK)
                if closing:
                    if tick >= deadline:
                        return bytes(response)
                    if tick == deadline - 20:
                        send(ACK | FIN)
            raise TimeoutError("Nokia HTTP connection did not close")
        finally:
            if not closing:
                send(RST | ACK)


class LineStopped(Exception):
    pass


class LivePeer(WebPeer):
    """Run TCP steps on the line bench's thread and clock, not the HTTP worker."""

    def __init__(self, modem):
        super().__init__(modem)
        self.jobs = Queue()
        self.lock = Lock()
        self.active = None
        self.closed = False

    def exchange(self, request):
        reply = Future()
        with self.lock:
            if self.closed:
                raise ConnectionError("the simulated line has stopped")
            self.jobs.put((self._exchange(request), reply))
        return reply.result()

    def step(self, *, wait=True):
        if self.closed:
            raise LineStopped
        if self.active is None:
            # Pause a healthy line between requests, but keep recovery moving
            # even when the browser is idle.
            try:
                self.active = self.jobs.get(block=wait)
            except Empty:
                return
            if self.active is None:
                raise LineStopped
        steps, reply = self.active
        try:
            next(steps)
        except StopIteration as done:
            self.active = None
            reply.set_result(done.value)
        except (OSError, ValueError) as exc:
            self.active = None
            reply.set_exception(exc)

    def close(self):
        # May be called from the HTTP test/owner thread while the line is
        # blocked waiting for work. The line thread cleans up any active job.
        with self.lock:
            if not self.closed:
                self.closed = True
                self.jobs.put(None)

    def finish(self):
        self.close()
        if self.active is not None:
            self.active[1].set_exception(ConnectionError("the simulated line has stopped"))
            self.active = None
        while True:
            try:
                job = self.jobs.get_nowait()
            except Empty:
                return
            if job is not None:
                job[1].set_exception(ConnectionError("the simulated line has stopped"))


DEMO_OUTAGE = (("down", 125, 240),)


def run_live(host, peer, ready, *, superframes=2048, outage=()):
    """Serve native HTTP across modem resets without restarting the PPC."""
    from gdmt_init import Profile
    from .modem_dsp import StartupReceiver
    from .training import run

    modem = host.modem
    link = modem.host_link
    serving = False
    activate = True

    def service(receiver):
        nonlocal serving, settled
        if peer.closed:
            raise LineStopped
        settled = (receiver.showtime_at is not None and modem.ticks - receiver.showtime_at >= 1400)
        if not serving and settled:
            # Wait for the first native statistics interval before listening.
            ready()
            serving = True
        if serving:
            peer.step(wait=settled and link.arm_running and not outage)

    try:
        while True:
            settled = False
            reloads = link.reloads
            receiver = StartupReceiver(modem, on_advance=service, activate=activate)
            result, _ = run(host.upload.modem, remote_tones_detector=receiver,
                            profile=Profile(showtime_superframes=superframes, outage=outage),
                            native_dispatch=True, rms_pilot=True, native_indicators=True)
            remote_exit = (result.showtime_exit or {}).get("R")
            if not remote_exit or remote_exit[2] != "native modem reset":
                if not result.link_up or not settled:
                    reason = result.remote_reason or result.central_reason or result.showtime_exit
                    raise RuntimeError(f"G.dmt bench did not reach usable SHOWTIME: {reason}")
                return result

            # No old line symbols may reach the ARM while the PPC holds reset
            # or uploads. Continue servicing LAN requests on the board clock.
            for _ in range(15000):
                modem.advance()
                if serving:
                    peer.step(wait=False)
                elif peer.closed:
                    raise LineStopped
                if link.reloads > reloads and modem.dsp.window_size:
                    break
            else:
                raise RuntimeError("native modem did not restart its G.hs receiver after reset")
            # The PPC has activated the new ARM. Do not send activation twice,
            # and only apply the scripted outage to the first line epoch.
            activate, outage = False, ()
    except LineStopped:
        return None
    finally:
        peer.finish()


def boot_router(rom, boot):
    # Provision just the LAN on volatile flash. The guest still handles
    # authentication; this fresh volume has no password configured.
    cfg = (b"system\r\neth\r\n ip address 192.0.2.1 255.255.255.0\r\n"
           b"vcc1\r\nvcc2\r\nvcc3\r\nvcc4\r\nvcc5\r\nvcc6\r\nvcc7\r\nvcc8\r\nvbridge\r\nmngtvcc\r\ncommon\r\n")
    return boot_wrapper(rom, boot=boot, board_selector=0x21, board_config=1,
                        startup_cfg=cfg, mac=ROUTER_MAC).host


def boot_peer(rom, boot):
    host = boot_router(rom, boot)
    host.modem.activate()
    # The guest HTTP task asks to sleep for 5000 ms before reading its
    # built-in configuration. The listener appears around tick 1340.
    host.modem.advance(1440)
    return WebPeer(host.modem)


class ResponseSocket:
    """Adapt the buffered, finite guest response to HTTPResponse's reader."""

    def __init__(self, wire):
        self.wire = wire

    def makefile(self, mode):
        return BytesIO(self.wire)


class Relay(BaseHTTPRequestHandler):
    def forward(self):
        port = self.server.server_port
        authority = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
        origin = f"http://{authority}"
        if (self.headers.get_all("Host") != [authority]
                or self.headers.get("Origin", origin) != origin
                or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
            self.send_error(403, "Use the printed loopback URL directly")
            return
        if not self.path.startswith("/") or self.path.startswith("//") or not self.path.isascii():
            self.send_error(400, "Expected an origin-form URL")
            return
        sizes = self.headers.get_all("Content-Length", ["0"])
        if (self.headers.get("Transfer-Encoding") is not None or len(sizes) != 1
                or len(sizes[0]) > 6 or not sizes[0].isascii() or not sizes[0].isdigit()):
            self.send_error(400, "Expected a single fixed request length")
            return
        size = int(sizes[0])
        if size > MAX_REQUEST // 2:
            self.send_error(413)
            return
        headers = [f"{self.command} {self.path} HTTP/1.0", f"Host: {authority}"]
        for name in ("Authorization", "Cookie", "Content-Type", "Referer", "User-Agent"):
            for value in self.headers.get_all(name, []):
                if "\r" in value or "\n" in value:
                    self.send_error(400, "Folded request headers are not supported")
                    return
                headers.append(f"{name}: {value}")
        if self.command == "POST" or size:
            headers.append(f"Content-Length: {size}")
        body = self.rfile.read(size)
        request = "\r\n".join(headers).encode("latin1") + b"\r\n\r\n" + body
        if len(body) != size or len(request) > MAX_REQUEST:
            self.send_error(400, "Incomplete or oversized request")
            return
        try:
            with self.server.guest_lock:
                wire = self.server.peer.exchange(request)
            with HTTPResponse(ResponseSocket(wire), method=self.command) as reply:
                reply.begin()
                data = reply.read()
                status = reply.status
                # Preserve guest cookies, challenges and navigation; frame
                # the body anew on the browser-side connection.
                allowed = {"server", "content-type", "content-encoding", "location", "set-cookie", "www-authenticate"}
                response = [(k, v) for k, v in reply.getheaders() if k.lower() in allowed]
                length = reply.getheader("Content-Length") if self.command == "HEAD" else str(len(data))
        except (OSError, HTTPException, ValueError) as exc:
            self.send_error(502, str(exc))
            return
        self.send_response_only(status)
        for key, value in response:
            if key.lower() == "location":
                for base in ("http://192.0.2.1/", "http://192.0.2.1:80/"):
                    if value.startswith(base):
                        value = f"{origin}/{value[len(base):]}"
                        break
            self.send_header(key, value)
        if length is not None:
            self.send_header("Content-Length", length)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_GET = do_HEAD = do_POST = forward

    def log_request(self, code="-", size="-"):
        # Do not log URLs with query strings or credentials from forms.
        pass

    def setup(self):
        self.request.settimeout(15)
        super().setup()


class WebServer(ThreadingHTTPServer):
    def __init__(self, port, peer=None):
        super().__init__(("127.0.0.1", port), Relay)
        self.peer = peer
        self.guest_lock = Lock()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path, help="Gx1x2230.R04")
    parser.add_argument("boot", type=Path, help="1-Bxxxx110.R01")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--train", action="store_true", help="serve the UI on an active G.dmt bench")
    parser.add_argument("--demo-retrain", action="store_true", help="interrupt the first trained line once")
    args = parser.parse_args()
    if args.demo_retrain and not args.train:
        parser.error("--demo-retrain requires --train")
    rom, boot = args.rom.read_bytes(), args.boot.read_bytes()
    with WebServer(args.port) as server:
        print("Booting the original R01 loader and R04 firmware…", flush=True)

        def announce():
            print(f"Open http://127.0.0.1:{server.server_port}/ (lab login: admin, blank password)", flush=True)

        worker = None
        try:
            if args.train:
                print("Training the simulated G.dmt line before serving HTTP…", flush=True)
                host = boot_router(rom, boot)
                server.peer = LivePeer(host.modem)

                def listen():
                    nonlocal worker
                    worker = Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    announce()
                    if args.demo_retrain:
                        print("One-time line outage scheduled; watch Statistics → DSL for recovery.", flush=True)

                outage = DEMO_OUTAGE if args.demo_retrain else ()
                if run_live(host, server.peer, listen, outage=outage) is not None:
                    print("Simulated SHOWTIME run exhausted its superframe budget.", flush=True)
            else:
                server.peer = boot_peer(rom, boot)
                announce()
                server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if worker is not None:
                server.shutdown()
                worker.join()


if __name__ == "__main__":
    main()
