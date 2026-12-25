"""An optional way from the far end of the line to the real internet, through libslirp.

libslirp makes ordinary connections of this computer from the router's IP
packets, so it needs no special rights. Only addresses on the public internet
pass, in both directions: this computer, the networks it is attached to and
every private or reserved range are refused. Nothing listens for connections.
Names are looked up by this computer, and only public addresses are passed on.
"""
import ctypes
import ctypes.util
import ipaddress
import queue
import re
import select
import socket
import struct
import sys
import threading
import time

from .ethernet import checksum, ipv4

RESERVED = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
    "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24",
    "224.0.0.0/3")]
NAME = re.compile(r"(?=.{1,253}$)([a-z0-9_-]{1,63}\.)+[a-z0-9-]{1,63}", re.IGNORECASE)
PRIVATE_NAMES = (".local", ".arpa", ".localhost", ".internal")
LIBRARIES = ("/opt/homebrew/lib/libslirp.0.dylib", "/usr/local/lib/libslirp.0.dylib", "libslirp.so.0")
MTU = 1492                              # What PPP over Ethernet leaves.
LOOKUPS = 16                            # At a time.
NO_ERROR, SERVER_FAILURE, NO_SUCH_NAME = 0, 2, 3


class Ifaddrs(ctypes.Structure):
    pass


Ifaddrs._fields_ = [("next", ctypes.POINTER(Ifaddrs)), ("name", ctypes.c_char_p), ("flags", ctypes.c_uint),
                    ("address", ctypes.c_void_p), ("mask", ctypes.c_void_p)]


def attached():
    """The IPv4 networks of this computer's own interfaces."""
    def inet(at):
        head = ctypes.string_at(at, 2) if at else b"\0\0"
        family = head[1] if sys.platform == "darwin" else int.from_bytes(head, sys.byteorder)
        return family == socket.AF_INET and socket.inet_ntoa(ctypes.string_at(at + 4, 4))
    libc, first, found = ctypes.CDLL(None, use_errno=True), ctypes.POINTER(Ifaddrs)(), []
    if libc.getifaddrs(ctypes.byref(first)):
        raise OSError(ctypes.get_errno(), "getifaddrs")
    at = first
    while at:
        entry = at.contents
        if address := inet(entry.address):
            mask = socket.inet_ntoa(ctypes.string_at(entry.mask + 4, 4)) if entry.mask else "255.255.255.255"
            found.append(ipaddress.ip_network(f"{address}/{mask}", strict=False))
        at = entry.next
    libc.freeifaddrs(first)
    return found


SEND = ctypes.CFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
ERROR = ctypes.CFUNCTYPE(None, ctypes.c_char_p, ctypes.c_void_p)
CLOCK = ctypes.CFUNCTYPE(ctypes.c_int64, ctypes.c_void_p)
TIMER_NEW = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
TIMER_FREE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
TIMER_MOD = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int64, ctypes.c_void_p)
WATCH = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_void_p)
NOTIFY = ctypes.CFUNCTYPE(None, ctypes.c_void_p)
ADD_POLL = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
GET_EVENTS = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p)


class Callbacks(ctypes.Structure):
    _fields_ = [("send_packet", SEND), ("guest_error", ERROR), ("clock_get_ns", CLOCK), ("timer_new", TIMER_NEW),
                ("timer_free", TIMER_FREE), ("timer_mod", TIMER_MOD), ("register_poll_fd", WATCH),
                ("unregister_poll_fd", WATCH), ("notify", NOTIFY), ("init_completed", ctypes.c_void_p),
                ("timer_new_opaque", ctypes.c_void_p), ("register_poll_socket", ctypes.c_void_p),
                ("unregister_poll_socket", ctypes.c_void_p)]


class Config(ctypes.Structure):
    """SlirpConfig up to version 4, which libslirp has had since 4.7."""
    _fields_ = [("version", ctypes.c_uint32), ("restricted", ctypes.c_int), ("in_enabled", ctypes.c_bool),
                ("vnetwork", ctypes.c_uint32), ("vnetmask", ctypes.c_uint32), ("vhost", ctypes.c_uint32),
                ("in6_enabled", ctypes.c_bool), ("vprefix_addr6", ctypes.c_uint32 * 4), ("vprefix_len", ctypes.c_uint8),
                ("vhost6", ctypes.c_uint32 * 4), ("vhostname", ctypes.c_char_p), ("tftp_server_name", ctypes.c_char_p),
                ("tftp_path", ctypes.c_char_p), ("bootfile", ctypes.c_char_p), ("vdhcp_start", ctypes.c_uint32),
                ("vnameserver", ctypes.c_uint32), ("vnameserver6", ctypes.c_uint32 * 4),
                ("vdnssearch", ctypes.c_void_p), ("vdomainname", ctypes.c_char_p), ("if_mtu", ctypes.c_size_t),
                ("if_mru", ctypes.c_size_t), ("disable_host_loopback", ctypes.c_bool), ("enable_emu", ctypes.c_bool),
                ("outbound_addr", ctypes.c_void_p), ("outbound_addr6", ctypes.c_void_p),
                ("disable_dns", ctypes.c_bool), ("disable_dhcp", ctypes.c_bool)]


def library():
    for name in (*LIBRARIES, ctypes.util.find_library("slirp")):
        try:
            slirp = name and ctypes.CDLL(name)
        except OSError:
            continue
        if slirp:
            slirp.slirp_new.restype = ctypes.c_void_p
            slirp.slirp_new.argtypes = ctypes.POINTER(Config), ctypes.POINTER(Callbacks), ctypes.c_void_p
            slirp.slirp_input.argtypes = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
            slirp.slirp_pollfds_fill.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ADD_POLL,
                                                 ctypes.c_void_p)
            slirp.slirp_pollfds_poll.argtypes = ctypes.c_void_p, ctypes.c_int, GET_EVENTS, ctypes.c_void_p
            slirp.slirp_cleanup.argtypes = ctypes.c_void_p,
            return slirp
    raise OSError("libslirp is not installed (on a Mac: brew install libslirp)")


class Internet:
    """Call it often, from the one thread that also calls `send`.

    `deliver(packet)` takes each IP packet for the router."""
    MAC, PERIOD = b"\x02\0\0\0\x02\0", 0.003
    NO_LOOPBACK = True                  # Only the tests make the gateway's address lead to this computer.

    def __init__(self, address="203.0.113.10", gateway="203.0.113.1"):
        self.address, self.gateway = socket.inet_aton(address), socket.inet_aton(gateway)
        self.deliver, self.refused = lambda packet: None, 0
        self.networks, self.checked, self.polled = [], None, 0.0
        self.answers, self.room = queue.SimpleQueue(), threading.BoundedSemaphore(LOOKUPS)
        self.slirp, self.polls, self.events = library(), [], {}

        def number(data):
            return int.from_bytes(data, sys.byteorder)
        nameserver = self.gateway[:3] + b"\xfd"         # Unused, but it must differ from the gateway.
        config = Config(version=4, in_enabled=True, vnetwork=number(self.gateway[:3] + b"\0"),
                        vnetmask=number(b"\xff\xff\xff\0"), vhost=number(self.gateway),
                        vdhcp_start=number(self.address), vnameserver=number(nameserver), if_mtu=MTU, if_mru=MTU,
                        disable_host_loopback=self.NO_LOOPBACK, disable_dns=True, disable_dhcp=True)
        self.callbacks = Callbacks(
            SEND(self.sent), ERROR(lambda text, _: None), CLOCK(lambda _: time.monotonic_ns()),
            TIMER_NEW(lambda *_: None), TIMER_FREE(lambda *_: None), TIMER_MOD(lambda *_: None),
            WATCH(lambda *_: None), WATCH(lambda *_: None), NOTIFY(lambda _: None))
        self.add, self.get = ADD_POLL(self.add_poll), GET_EVENTS(lambda index, _: self.events.get(index, 0))
        self.state = self.slirp.slirp_new(ctypes.byref(config), ctypes.byref(self.callbacks), None)
        if not self.state:
            raise OSError("libslirp did not start")

    def close(self):
        if self.state:
            self.slirp.slirp_cleanup(self.state)
            self.state = None

    def public(self, address):
        """Whether these four bytes are an address on the internet, and not this computer's or its networks'."""
        now = time.monotonic()
        if self.checked is None or now - self.checked > 2:
            self.networks, self.checked = attached(), now
        address = ipaddress.IPv4Address(address)
        return not any(address in network for network in (*RESERVED, *self.networks))

    # From the router.
    def send(self, packet):
        if len(packet) < 20 or packet[0] != 0x45:       # No options: they could route a packet elsewhere.
            return
        size, = struct.unpack_from("!H", packet, 2)
        if not 20 <= size <= len(packet) or packet[12:16] != self.address:
            return
        packet = packet[:size]
        if self.public(packet[16:20]):
            self.slirp.slirp_input(self.state, frame := self.MAC[:5] + b"\1" + self.MAC + b"\x08\0" + packet,
                                   len(frame))
            return
        self.refused += 1
        if packet[9] in (6, 17) or packet[9] == 1 and packet[20:21] == b"\x08":
            answer = b"\x03\x0d\0\0\0\0\0\0" + packet[:28]      # Administratively prohibited.
            answer = answer[:2] + struct.pack("!H", checksum(answer)) + answer[4:]
            self.deliver(ipv4(self.gateway, self.address, 1, answer))

    # To the router.
    def sent(self, data, size, _):
        frame = ctypes.string_at(data, size)
        kind, packet = frame[12:14], frame[14:]
        if kind == b"\x08\x06" and packet[6:8] == b"\0\1" and packet[24:28] == self.address:
            answer = (frame[6:12] + self.MAC + b"\x08\x06" + packet[:6] + b"\0\2" + self.MAC + self.address
                      + packet[8:18])
            self.answers.put(lambda: self.slirp.slirp_input(self.state, answer, len(answer)))
        elif kind == b"\x08\0" and packet[16:20] == self.address:
            if self.public(packet[12:16]) or packet[12:16] == self.gateway and packet[9] == 1:  # libslirp's own errors.
                self.deliver(packet[:struct.unpack_from("!H", packet, 2)[0]])
            else:
                self.refused += 1
        return size

    def add_poll(self, fd, events, _):
        self.polls.append((fd, events))
        return len(self.polls) - 1

    def __call__(self):
        now = time.monotonic()
        if now - self.polled < self.PERIOD:
            return
        self.polled = now
        while not self.answers.empty():
            self.answers.get()()
        self.polls.clear()
        self.events.clear()
        self.slirp.slirp_pollfds_fill(self.state, ctypes.byref(ctypes.c_uint32(0)), self.add, None)
        poll, wanted = select.poll(), {}
        flags = tuple(zip((1, 2, 4, 8, 16), (select.POLLIN, select.POLLOUT, select.POLLPRI, select.POLLERR,
                                             select.POLLHUP)))
        for index, (fd, events) in enumerate(self.polls):
            wanted.setdefault(fd, []).append(index)
            poll.register(fd, sum(theirs for ours, theirs in flags if events & ours))
        for fd, got in poll.poll(0) if wanted else ():
            for index in wanted[fd]:
                self.events[index] = sum(ours for ours, theirs in flags if got & theirs)
        self.slirp.slirp_pollfds_poll(self.state, 0, self.get, None)

    # Names.
    def resolve(self, name, answer):
        """Look `name` up and later call answer(code, addresses) from `__call__`."""
        if not NAME.fullmatch(name) or name.lower().endswith(PRIVATE_NAMES):
            return answer(NO_SUCH_NAME, [])
        if not self.room.acquire(blocking=False):
            return                      # The router asks again.

        def look():
            try:
                found = socket.getaddrinfo(name + ".", None, socket.AF_INET, socket.SOCK_STREAM)
                code, addresses = NO_ERROR, list(dict.fromkeys(socket.inet_aton(entry[4][0]) for entry in found))
            except socket.gaierror as error:
                known = error.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", None))
                code, addresses = NO_SUCH_NAME if known else SERVER_FAILURE, []
            except (OSError, UnicodeError):
                code, addresses = SERVER_FAILURE, []
            finally:
                self.room.release()

            def finish():
                public = [address for address in addresses if self.public(address)][:8]
                answer(code if public or code else NO_SUCH_NAME, public)
            self.answers.put(finish)
        threading.Thread(target=look, daemon=True).start()
