"""Two firmware endpoints on the Python G.hs and VDSL2 sample paths."""
import argparse
from contextlib import contextmanager
import math
from pathlib import Path
import socket
import subprocess
import zlib

import dmt
import g9961
from ghs import FS, unframe
from ghs_pcm import BLOCK, Pair, Receiver, Transmitter
from ghs_startup import Startup
import ghs_vdsl2 as hs
import phy
import ptm_tc
import vdsl2_init as v
import vdsl2_olr as olr
import vdsl2_soc as soc
from .decode import decode
from .vdsl2 import Central


class Remote:
    def __init__(self, runner, package):
        ram = decode(package, "rt")
        # C:A transaction, no silent period, Annex B, 17a only, US0 off.
        ram.update({0x802158: 0, 0x407da0: 0, 0x407da6: 0x211,
                    0x407da8: 0x100, 0x407dc8: 1, 0x407b44: 0x3b, 0x407ba0: 0x40})
        self.image = ''.join(f'{a:x} {n:x}\n' for a, n in ram.items())
        self.command = [Path(runner).resolve(), "8d11", "43"]
        self.history = []

    def send(self, incoming=None):
        if incoming is not None:
            self.history.append(incoming)
        line = replay(self).splitlines()[-1]
        if not line.startswith("TRANSITION "):
            raise RuntimeError(line)
        body = bytes.fromhex(line.split()[-1])
        if line.startswith("TRANSITION 410545 "):
            return body  # GALF already contains the flags
        wire = b"~~~" + body + b"~~"
        unframe(wire)
        return wire


def replay(endpoint, *options):
    result = subprocess.run(endpoint.command + endpoint.history + list(options),
                            input=endpoint.image, text=True, capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError(f"DSP exit {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout


@contextmanager
def clocked(peer, frames, *, mode="rtl"):
    """Keep one interpreter alive from the final replay through every IRQ."""
    flag = {"board": "--clock", "extension": "--clock-extension", "rtl": "--clock-rtl"}[mode]
    command = peer.command + peer.history + [flag, "--discovery=" + ",".join(frames) + ","]
    host, guest = socket.socketpair()
    with host, guest, subprocess.Popen(command, stdin=guest, stdout=guest) as process:
        guest.close()
        host.settimeout(15)
        try:
            host.sendall((peer.image + "\n!\n").encode())
            with host.makefile("r") as reader:
                def receive():
                    row = reader.readline()
                    if not row:
                        raise RuntimeError(f"DSP {peer.command[1]} exit {process.wait(timeout=2)}")
                    return row

                ready = f"READY {mode.upper()}\n"
                rows = []
                for row in iter(receive, ready):
                    if row.startswith("READY"):
                        raise RuntimeError(f"unexpected runner mode {row.strip()}")
                    rows.append(row)
                output = "".join(rows)
                state(output, peer)
                yield output, host, receive
                host.sendall(b"0\n")
                if process.wait(timeout=2):
                    raise RuntimeError(f"DSP exit {process.returncode}")
        finally:
            if process.poll() is None:
                process.kill()


def rtl_status(endpoint):
    """Register samples, RTL lock, MIB alarm, bad/good seconds and X:1555."""
    _, host, receive = endpoint
    host.sendall(b"STATUS\n")
    tag, *values = receive().split()
    if tag != "STATUS" or len(values) != 6:
        raise RuntimeError("missing PTM status")
    return tuple(map(int, values))


def ethernet_frame(size, side, sequence=0):
    """Distinct Ethernet II test frames including the MAC FCS."""
    if not 64 <= size <= 1518:
        raise ValueError("expected a 64 to 1518 byte Ethernet frame")
    mac = (bytes.fromhex("020000000001"), bytes.fromhex("020000000002"))
    header = mac[1-side] + mac[side] + b"\x88\xb5"
    body = header + sequence.to_bytes(8, "big") + bytes((i*37 + 53*side + size) % 256 for i in range(size-26))
    return body + zlib.crc32(body).to_bytes(4, "little")


class EthernetPort:
    """Ethernet and bearer queues for one endpoint. Bearer octets stay in line order."""

    def __init__(self):
        self.frame = b""
        self.tx = bytearray()
        self.rx = bytearray()
        self.delivered = []
        self.rejected = 0
        self.enabled = False

    def send(self, frame):
        if self.frame or not 64 <= len(frame) <= 1518:
            raise ValueError("expected one 64 to 1518 byte Ethernet frame")
        self.frame = bytes(frame)
        self.enabled = True

    def take(self, n):
        if len(self.tx) < n:
            raise RuntimeError("PTM transmit underrun")
        data = bytes(self.tx[:n])
        del self.tx[:n]
        return data

    def command(self):
        # The negotiated bearer consumes at most 239 octets per symbol.
        # Only complete 65-byte words cross the DSP DMA interface.
        demand = min(4, max(0, (260 - len(self.tx) + 64)//65)) if self.enabled else 0
        n = min(8, len(self.rx)//65)*65
        data = self.rx[:n]
        del self.rx[:n]
        command = f"{demand} {data.hex() or '-'} {self.frame.hex() if demand else ''}"
        if demand:
            self.frame = b""
        return command

    def result(self, bearer, frame, rejected):
        if bearer != "-":
            self.tx.extend(bytes.fromhex(bearer))
        if frame != "-":
            self.delivered.append(bytes.fromhex(frame))
        self.rejected = int(rejected)


class BoardEthernetPort(EthernetPort):
    """Host PTM peripheral serviced after both symbol interrupts complete."""

    def __init__(self):
        super().__init__()
        self.checksums = 0
        self.encoder = ptm_tc.Transmitter(checksum=self.checksum)
        self.decoder = ptm_tc.Receiver(self.delivered.append, checksum=self.checksum,
                                       retain_packets=False)

    def checksum(self, packet):
        self.host.sendall(f"FCS {packet.hex()}\n".encode())
        tag, value = self.receive().split()
        if tag != "FCS":
            raise RuntimeError("missing firmware FCS")
        self.checksums += 1
        return int(value, 16)

    def command(self):
        # The IRQ request carries only overhead traffic.
        return "0 -"

    def result(self, bearer, frame, rejected):
        if (bearer, frame, rejected) != ("-", "-", "0"):
            raise RuntimeError("unexpected DSP PTM activity in board mode")
        if self.frame:
            self.encoder.send(self.frame)
            self.frame = b""
        if self.enabled and len(self.tx) < 260:
            self.tx.extend(ptm_tc.to_bearer(self.encoder.take(260 - len(self.tx))))
        self.decoder.push(ptm_tc.from_bearer(self.rx))
        self.rx.clear()
        report = self.decoder.report
        self.rejected = report.crc_errors + report.coding_violations + report.sync_losses


class PacketPort:
    """Host packets and raw overhead octets on one live DSP."""

    def __init__(self, *, mode="rtl"):
        self.ethernet = BoardEthernetPort() if mode == "board" else EthernetPort()
        self.packet = b""
        self.incoming = bytearray()
        self.wire = b""
        self.delivered = []

    def send(self, packet):
        if self.packet or not 2 <= len(packet) <= 1518:
            raise ValueError("expected one packet of 2 to 1518 bytes")
        self.packet = bytes(packet)

    def push(self, octets):
        """Raw PMS-TC message slots, before HDLC decoding."""
        self.incoming.extend(octets)

    def command(self, elapsed):
        command = (f"{elapsed} {self.incoming.hex() or '-'} {self.packet.hex() or '-'} "
                   f"{self.ethernet.command()}\n")
        self.incoming.clear()
        self.packet = b""
        return command.encode()

    def result(self, wire, packet):
        self.wire = b"" if wire == "-" else bytes.fromhex(wire)
        if packet != "-":
            self.delivered.append(bytes.fromhex(packet))


def symbol_clock(pair, profile, ports=None):
    """Release both DSPs together and wait for all interrupt returns before advancing."""
    if profile.symbol_rate != 4000:
        raise ValueError("native clock requires 17a timing")
    period = round(1_000_000 / profile.symbol_rate)
    elapsed = 0
    previous = [0, 0]
    if ports is None:
        ports = PacketPort(), PacketPort()
    for port, (_, host, receive) in zip(ports, pair):
        if isinstance(port.ethernet, BoardEthernetPort):
            port.ethernet.host, port.ethernet.receive = host, receive
    while True:
        elapsed += period
        for i, (_, host, _) in enumerate(pair):
            host.sendall(ports[i].command(elapsed))
        results = []
        timers = []
        for i, (_, _, receive) in enumerate(pair):
            name, stamp, instructions, tx, rx, wire, packet, bearer, frame, errors = receive().split()
            results.append((bearer, frame, errors))
            ports[i].result(wire, packet)
            if name != "CLOCK" or int(stamp) != elapsed or int(instructions) <= previous[i]:
                raise RuntimeError(f"DSP {i} lost symbol timing at {elapsed} us")
            previous[i] = int(instructions)
            timers.append((int(tx), int(rx)))
        for port, result in zip(ports, results):
            port.ethernet.result(*result)
        yield elapsed, tuple(previous), tuple(timers)


def handshake(o, r):
    rs, cs = Startup("r"), Startup("c")
    rt, ct = Transmitter("r"), Transmitter("c")
    cr, rr = Receiver("r"), Receiver("c")
    up, down = Pair(8534, -0.33, 0.075, 19), Pair(8645, 0.42, 0.075, 93)
    stage = 0
    for index in range(6 * FS // BLOCK):
        ms = index * BLOCK * 1000 // FS
        a = rs.step(ms, rr.receive(down.read()))
        b = cs.step(ms, cr.receive(up.read()))
        if rs.ready and stage == 0:
            rt.pending.extend(r.send())
            stage = 1
        if cr.segment is not None:
            ct.pending.extend(o.receive(cr.wire))
        if rr.segment is not None:
            rt.pending.extend(r.send(rr.wire.hex()))
            if stage == 2:
                selection = r.send("next")
                ms_body = unframe(selection)
                if ms_body[0] != 0 or ms_body[4] & 4 or ms_body[13:15] != b'\x00A':
                    raise ValueError(f"unexpected native MS {ms_body.hex()}")
                rt.pending.extend(selection)
            stage += 1
        if stage == 4 and cr.galf:
            if (o.local, o.peer) != (0x100, 0x100):
                raise ValueError("17a profile mismatch")
            return ms
        up.write(rt.emit(a))
        down.write(ct.emit(b))
    raise TimeoutError(f"G.hs stalled at stage {stage}")


def write(endpoint, address, *words):
    endpoint.image += ''.join(f'{0x400000+address+i:x} {n:x}\n'
                              for i, n in enumerate(words))


def board(o, r, down, up):
    """Load band, power and measurement RAM used by the discovery jobs."""
    p = down.profile

    def descriptor(endpoint, address, pairs):
        write(endpoint, address, len(pairs), *(hi << 12 | lo for lo, hi in pairs))

    for addr, tones in [(0x1599, p.downstream), (0x15ba, p.upstream)]:
        descriptor(o, addr, hs.ranges(tones))
    for endpoint, address, tones, level in [
            (o, 0x15db, p.downstream, down.reference_psd + 3.5),
            (o, 0x160c, p.upstream, up.reference_psd + 3.5),
            (o, 0x163d, p.downstream, down.reference_psd),
            (r, 0x3046, p.upstream, up.reference_psd)]:
        descriptor(endpoint, address, [(k, db + 1400) for k, db in v.flat_psd(tones, level)])
    write(o, 0x166e, -math.floor(10 * down.reference_psd + 35),
          round(10 * v.link.vdsl2_profile(p).max_down), len(v.upbo_bands(p.upstream, p)), 0, 0)
    # Legacy no-mask sentinel emitted as a literal by Award OT.
    write(o, 0x16be, 0x1000)
    write(r, 0x3075, 0x1000)
    write(o, 0x3a05, p.prefix, 0)
    loss = {k: -20 * math.log10(g) for k, g in down.gain.items()}
    ele = round(10 * v.electrical_length(loss, p))
    pilot = max(down.gain, key=down.gain.get)
    write(r, 0x3044, ele, -math.floor(10 * up.reference_psd + 35))
    write(r, 0x3a30, 1, pilot)
    write(r, 0x3a04, p.prefix, 0)
    return ele, pilot


def transfer(line, wire, code, errors=None, *, index=1, tones=None):
    """Clock one SOC octet per symbol with known timing and equalization."""
    p = line.profile
    rot = soc.rotations(0, tones or line.gain, p.size // 2, reset=True)
    weight = {k: g*g for k, g in line.gain.items()}
    received = bytearray()
    for octet in wire:
        start = line.end
        line.symbol(soc.medley(bytes([octet]), rot), key=(octet, len(rot)))
        bins = dmt.spectrum(line.window(start + p.prefix, p.size))
        z = {k: bins[k] / (line.scale * g) for k, g in line.gain.items() if k in rot}
        decoded, points = soc.read_medley(z, rot, weight, 1)
        received.extend(decoded)
        if errors is not None:
            for k, point in points.items():
                errors[k] += abs(z[k] - point)**2
        line.discard(line.end)
    monitor = soc.ArSoc() if code in (1, 0x81) else soc.Soc()
    if isinstance(monitor, soc.Soc):
        # A fresh monitor joins mid-exchange; RQ receivers check the index.
        monitor.rx_index = index
    monitor.push(received)
    if received != wire or monitor.received != [(index, 0x11, code)]:
        raise ValueError(f"SOC mismatch {received.hex()} {monitor.received}")
    return bytes(received)


def field(output, label):
    row, = [line.split()[1:] for line in output.splitlines() if line.startswith(label + ' ')]
    return row


def measure(line, wire, code, margin):
    errors = dict.fromkeys(line.gain, 0.0)
    received = transfer(line, wire, code, errors)
    snr = {k: 10 * math.log10(2 * len(received) / max(e, 1e-30))
           for k, e in errors.items()}
    usable = v.usable(snr, line.gain, margin)
    if not usable:
        raise ValueError("no usable discovery tones")
    return received, min(usable), max(usable), snr


def discover(o, r, *, showtime=False, clock_symbols=4000, ptm_only=False, mode="rtl",
             guest_loading=False):
    p = phy.g993_2("17a", "998ADE17", us0=False)
    loop = g9961.Loop("500 m", [("section", 26, 500)])
    down = v.StreamLine("down", loop, 0, -140, 19, p)
    up = v.StreamLine("up", loop, 0, -140, 93, p)
    ele, pilot = board(o, r, down, up)
    signature = field(replay(o, "--discovery"), "SIGNATURE")
    wire, low_down, high_down, ds_snr = measure(down, bytes.fromhex(signature[1]), 1, 6)
    if showtime:
        high_down = min(high_down, low_down + 127)
    write(r, 0x3289, low_down)
    write(r, 0x3b23, high_down)
    remote = replay(r, "--discovery=" + wire.hex())
    reply, low_up, high_up, us_snr = measure(up, bytes.fromhex(field(remote, "RMSG1")[1]),
                                     0x81, v.Config().up_margin_db)
    if showtime:
        high_up = min(high_up, low_up + 127)
    write(o, 0x3b30 if o.command[1] == "850a" else 0x3b23, low_up, high_up)
    central = replay(o, "--discovery=" + reply.hex())
    if field(central, "SIGNATURE") != signature:
        raise ValueError("non-deterministic O-SIGNATURE")
    bands = []
    for tones in (p.downstream, p.upstream):
        pairs = hs.ranges(tones)
        bands.append(len(pairs))
        bands.extend(last << 12 | first for first, last in pairs)
    if [int(x, 16) for x in field(remote, "PARSED")] != bands + [p.prefix]:
        raise ValueError("remote decoded different bands or prefix")
    expected = [ele, -math.floor(10 * up.reference_psd + 35), 2, 1, pilot, p.prefix]
    if [int(x, 16) for x in field(central, "PARSED")] != expected:
        raise ValueError("central decoded different upstream parameters")
    # First RQ exchange, continuing on the same sample streams.
    request = transfer(down, bytes.fromhex(field(central, "OUPDATE")[1]), 2)
    rt = replay(r, f"--discovery={wire.hex()},{request.hex()}")
    if field(rt, "RMSG1") != field(remote, "RMSG1"):
        raise ValueError("non-deterministic R-MSG 1")
    if [int(x, 16) for x in field(rt, "UPDATED")] != [ele, 0x1000, high_up, low_up, 0]:
        raise ValueError(f"remote UPDATE mismatch {field(rt, 'UPDATED')}")
    response = transfer(up, bytes.fromhex(field(rt, "RUPDATE")[1]), 0x82)
    ot = replay(o, f"--discovery={reply.hex()},{response.hex()}")
    if field(ot, "OUPDATE") != field(central, "OUPDATE"):
        raise ValueError("non-deterministic O-UPDATE")
    if [int(x, 16) for x in field(ot, "UPDATED")] != [0x1000, high_down, low_down, 0]:
        raise ValueError(f"central UPDATE mismatch {field(ot, 'UPDATED')}")
    if showtime:
        return train(o, r, down, up, (wire, reply, request, response),
                     tuple(range(low_down, high_down+1)), tuple(range(low_up, high_up+1)),
                     pilot, ds_snr, us_snr, clock_symbols, ptm_only, mode, guest_loading)
    return wire, reply, request, response


def loading(endpoint, line, snr, tones, direction, pilots=()):
    """Emulate the channel estimator and loading accelerator's result RAM."""
    choice = v.choose(snr, tones, line.profile, 9, False, 1, direction, pilots)
    path = choice.path
    if path is None:
        raise ValueError("no usable PMS-TC framing")
    fields = (path.b[0], path.b[1], path.t, path.g, path.f, path.m,
              path.l, path.r, path.block, path.d)
    for offset, value in zip((30, 31, 22, 23, 58, 24, 47, 27, 32, 33), fields):
        write(endpoint, 0x3461 + offset, value)
    gains = [b << 12 | g for b, g in v.msg.tables(choice.table, tones)]
    order = [a | b << 12 for a, b in zip(choice.order[::2], choice.order[1::2])]
    write(endpoint, 0x183c if direction == "up" else 0x2000, *gains)
    write(endpoint, 0x283d if direction == "up" else 0x2900, *order)
    return choice, fields, gains + order


# Band-plan blocks by direction, the same on both Award endpoints:
# (start, tone count, totals) for upstream and downstream.
BAND_PLAN = {"up": (0x7f42, 0x7f4c, 0x7f50), "down": (0x7f52, 0x7f5a, 0x7f5e)}


def estimate(endpoint, snr, tones, direction="up"):
    """Emulate an Award channel estimator's result RAM for the guest allocator.

    The allocator (OT P:25fd, RT P:2595) reads one SNR word per receive tone
    from Y:100 and compares it with the bit thresholds at X:3ce6, which rise
    by 0x10000 per bit (3.01 dB) at high bit counts. So the word is taken to
    be log2 of the power ratio with 16 fractional bits. Also supply the
    receive band plan that sizes the allocator's loops.
    """
    start, count, totals = BAND_PLAN[direction]
    write(endpoint, start, tones[0], tones[-1])
    write(endpoint, count, len(tones))
    write(endpoint, totals, len(tones), 1)
    words = [min(0x7fffff, max(0, round(snr[k] / (10 * math.log10(2)) * 65536))) for k in tones]
    endpoint.image += ''.join(f'{0x800100+i:x} {w:x}\n' for i, w in enumerate(words))
    endpoint.estimate = dict(zip(tones, words))


def reported_snr(estimate, group, size=2):
    """The Award RT's SNR byte for one measurement group (G.993.2 11.4.1.1.3,
    -32 dB + byte/2) from the estimate it was given.

    The estimator's tail (P:7874) keeps each word's integer part and four
    fractional bits of log2 (word >> 12). P:0f82 averages the power over the
    group's size consecutive band indices, where a word past the band's last
    tone is 0 (0 dB), and marks a group whose first tone is outside the band
    invalid (0xff).
    """
    tones = range(group * size, group * size + size)
    if tones[0] not in estimate:
        return 0xFF
    power = sum(2 ** ((estimate[k] >> 12) / 16) if k in estimate else 1 for k in tones) / size
    return 64 + 2 * 10 * math.log10(power)


def guest_loading(output, line, tones):
    """The framing, bit table, gains and order an Award allocator chose (the
    OT's P:25fd upstream, the RT's P:2595 downstream).

    With the quadrant scrambler flag set the allocator runs its own framing
    search (P:23da, P:2285) and then spreads that L over the tones.
    """
    fields = tuple(int(x, 16) for x in field(output, "FRAMING"))
    b0, b1, t, g, f, m, length, rs, block, depth = fields
    nfec = m * (-(-g // t) + b0 + b1) + rs
    if not block or nfec % block:
        raise ValueError("guest framing has an inconsistent interleaver block")
    path = v.vdsl2_pmstc.Path((b0, b1), rs, m, t, g, f, length, depth, nfec // block)
    words = [int(x, 16) for x in field(output, "LOADED")]
    count, total, rows = words[0], words[1], words[2:]
    if len(rows) != len(tones) + (len(tones)+1)//2:
        raise ValueError("guest allocator table has the wrong size")
    gains, order_words = rows[:len(tones)], rows[len(tones):]
    pairs = tuple((w >> 12, w & 4095) for w in gains)
    # X:428b counts loaded tones. X:428c is the running total before the
    # allocator's final trim, so only the table itself is checked against L.
    if sum(1 for b, _ in pairs if b) != count:
        raise ValueError("guest allocator tone count disagrees with its table")
    if sum(b for b, _ in pairs) != length:
        raise ValueError(f"guest loaded {sum(b for b, _ in pairs)} bits for its L = {length}")
    table = v.table_from(v.msg.OPmd(bits_gains=pairs), tones, line.profile)
    order = tuple(k for w in order_words for k in (w & 4095, w >> 12))
    if sorted(order) != list(tones):
        raise ValueError("guest tone order is not a permutation of the receive tones")
    guest = v.Choice(table, order, False, path, 0.0, ())
    return guest, fields, gains + order_words


def synchronize(line, decisions, tones):
    """Send the DSP callback's quadrant symbols and recover hard decisions."""
    p = line.profile
    rot = soc.rotations(0, tones, p.size // 2, reset=True)
    weights = {k: line.gain[k]**2 for k in tones}
    recovered = ""
    for value in decisions:
        start = line.end
        line.symbol({k: soc.point(int(value)) * r for k, r in rot.items()})
        bins = dmt.spectrum(line.window(start + p.prefix, p.size))
        z = {k: bins[k] / (line.scale * line.gain[k]) for k in tones}
        score = soc.synchro_score(z, rot, weights)
        if abs(score) < 0.5:
            raise ValueError("ambiguous SYNCHRO decision")
        recovered += "3" if score > 0 else "0"
        line.discard(line.end)
    return recovered


def peek(endpoint, area, address, count=1):
    """Read guest X, Y or P RAM from a clocked runner without side effects."""
    _, host, receive = endpoint
    host.sendall(f"PEEK {area} {address:x} {count}\n".encode())
    tag, *words = receive().split()
    if tag != "PEEK" or len(words) != count:
        raise RuntimeError("runner did not answer PEEK")
    return [int(word, 16) for word in words]


def line_words(endpoint, address, count=1):
    """Read the line memory the guest reaches through Y:ffffcd/cc."""
    _, host, receive = endpoint
    host.sendall(f"LINE {address:x} {count}\n".encode())
    tag, *words = receive().split()
    if tag != "LINE" or len(words) != count:
        raise RuntimeError("runner did not answer LINE")
    return [int(word, 16) for word in words]


FFT_BASE = 0x100000          # Receive FFT output, two words per tone position.
FEQ_BANKS = 0x101700, 0x106a00  # FEQ coefficients, banked by Y:a bit 7.
POWER_BASE = 0x108230        # Received power meter accumulators.
# Receive level at the FFT output: RMS tone amplitude over the band, as a
# fraction of full scale. The OT's loss monitor accepts 400-symbol meter sums
# from 144 to 2^23 (tone amplitudes of roughly 0.0006 to 0.14 of full scale);
# 1/32 sits inside that range with headroom for the strongest tones.
RECEIVE_RMS = 2**-5


def set_line(endpoint, address, words):
    """Store words in the line memory the guest reads through Y:ffffcd/cc."""
    _, host, receive = endpoint
    host.sendall(("LINESET %x %s\n" % (address, " ".join("%x" % w for w in words))).encode())
    if receive().split() != ["LINESET"]:
        raise RuntimeError("runner did not answer LINESET")


def fraction(x):
    """A 24-bit signed fraction, saturated."""
    return round(max(-1.0, min(x, 1 - 2**-23)) * 2**23) & 0xffffff


def complex_words(values):
    return [w for z in values for w in (fraction(z.real), fraction(z.imag))]


def publish_feq(endpoint, line, tones):
    """The receiver's frequency-domain equalizer: one phase-correcting
    coefficient conj(H)/|H|/2 per tone position, in both FEQ banks. The
    hardware index is the identity tone map's (position)."""
    words = complex_words(
        (line.scale * line.gain[k]).conjugate() / abs(line.scale * line.gain[k]) / 2
        for k in tones)
    for bank in FEQ_BANKS:
        set_line(endpoint, bank, words)


def receive_scale(bins, tones):
    """The gain that brings one symbol's FFT output to RECEIVE_RMS."""
    rms = (sum(abs(bins[k])**2 for k in tones) / len(tones)) ** 0.5
    return RECEIVE_RMS / rms if rms else 0.0


def publish_fft(endpoint, bins, tones):
    """The receive FFT output of one symbol, at the receive level RECEIVE_RMS."""
    gain = receive_scale(bins, tones)
    set_line(endpoint, FFT_BASE, complex_words(bins[k] * gain for k in tones))


def meter_count(endpoint):
    """Where the loss monitor's thresholds routine (OT P:799c, RT P:7ec2)
    stores the power meter's tone count: the RT's words sit three below."""
    return 0x3b25 if callbacks(endpoint[0]) == STATE_HANDLERS["8d11"] else 0x3b28


def publish_power(endpoint, bins, tones, count):
    """The line engine's per-symbol received power meter, read by the OT's
    loss-of-signal monitor (P:3989). P:799c sizes it to count = X:3b28
    tones (the loaded tone count X:351c, as a power of two up to 16) and
    boot programs (count+3)//4 tones per accumulator (0x108238, the format
    of the RT's tone-group block at 0x108200); with no start position
    written, the tones are FFT positions 0 onwards. Each of the
    min(count, 4) accumulators holds the sum of re^2 + im^2 of its tones'
    FFT output (at RECEIVE_RMS) as 16-bit integers, high and low halves in
    two port words."""
    per = (count + 3) // 4
    gain = receive_scale(bins, tones) * 2**15
    words = []
    for group in range(min(count, 4)):
        power = 0
        for position in range(group * per, (group + 1) * per):
            z = bins[tones[position]] * gain
            power += round(z.real**2 + z.imag**2)
        power = min(power, 2**32 - 1)
        words += [(power >> 16) << 8, (power & 0xffff) << 8]
    set_line(endpoint, POWER_BASE, words)


def enable_olr(endpoint):
    _, host, receive = endpoint
    host.sendall(b"OLR\n")
    if receive().split() != ["OLR", "READY"]:
        raise RuntimeError("runner did not enable the OLR clock")


def publish_olr_plan(endpoint, changes):
    """Supply two candidate rows to an Award guest's planner hand-off (OT or
    RT), not an EOC message: the guest serializes and frames the request."""
    rows = sorted(changes)
    if len(rows) != 2:
        raise ValueError("the Award planner fixture requires two candidate rows")
    _, host, receive = endpoint
    words = " ".join(str(word) for row in rows for word in row)
    host.sendall(f"OLR PLAN {words}\n".encode())
    if receive().split() != ["OLR", "PLAN", "READY"]:
        raise RuntimeError("runner did not accept the OLR plan")


class FirmwareTxSwap:
    """One bit-only Type 1 request, with separate firmware TX and model RX state.

    With detect=False the bench does not correlate the received Sync symbols:
    syncflag is then the line engine's record of the flipped Sync it sent,
    used only for the transmitter's switch point, and the receive map must
    come from elsewhere (GuestRxBank, the receiving firmware's own switch).
    """

    def __init__(self, endpoint, request, profile, *, slot_driven=False, detect=True):
        message = olr.parse(request)
        if message is None or message[0] != "request1" or message[2] != olr.LAST_SEGMENT:
            raise ValueError("expected an unsegmented Type 1 request")
        _, self.changes, _ = message
        self.endpoint, self.profile = endpoint, profile
        enable_olr(endpoint)
        # G.993.2 initializes SHOWTIME Sync frames to the all-ones polarity.
        self.frame = 3
        self.polarity = 3  # Latest commanded Sync polarity (transmitter side).
        self.commands = []  # (index, polarity) of explicit Sync commands.
        # Slot-driven line engine: Sync goes out at the firmware's slot, and a
        # bank select written by the firmware takes effect on the line at the
        # G.993.2 switch point after the flagged Sync.
        self.slot_driven = slot_driven
        self.detect = detect
        self.bank_write = None
        self.bank = self.syncflag = self.tx_switch = self.rx_switch = None
        self._tx_words = self._tx_table = self._rx_table = None

    def tx(self, index, tones, initial):
        _, host, receive = self.endpoint
        host.sendall(b"PHYTX\n")
        tag, command, bank, *words = receive().split()
        if tag != "PHYTX" or len(words) != len(tones):
            raise RuntimeError("missing guest PHY command or table")
        if self.bank is None:
            self.bank = bank
        if bank == self.bank:
            table = initial  # The initial bank is represented by the negotiated PMD.
        else:
            if self.bank_write is None:
                self.bank_write = index
            pending = self.slot_driven and (self.syncflag is None or
                                            index <= self.syncflag + olr.SWITCH_SYMBOL)
            if not pending and self.tx_switch is None:
                self.tx_switch = index
            # The guest PHY table stores the bit count in the high nibble and
            # the physical tone number in the next twelve bits. The separate
            # gain coefficients are unchanged in this bit-only test.
            if words != self._tx_words:
                if "-" in words:
                    raise RuntimeError("guest switched before completing PHY table upload")
                values = [int(word, 16) for word in words]
                # The table lists the tones in tone order, which is the
                # plain tone sequence only for the bench's own loading.
                loaded = {(word >> 8) & 0xfff: word >> 20 for word in values}
                if len(loaded) != len(values) or sorted(loaded) != list(tones):
                    raise RuntimeError("unexpected tones in guest PHY table")
                gains = [(loaded[k], initial[k-1].gain) for k in tones]
                self._tx_table = v.table_from(v.msg.OPmd(bits_gains=gains), tones, self.profile)
                self._tx_words = words
            table = initial if pending else self._tx_table
        command = int(command, 16)
        frame = (command >> 4) & 0xff if (command & 0xf) in (0xe, 0xf) else None
        if frame not in (None, 0, 3):
            raise RuntimeError("unexpected guest Sync symbol command")
        if frame is not None:
            self.polarity = frame
            self.commands.append((index, frame))
        return table, frame

    def slot_frame(self, slot):
        """Slot-driven Sync: polarity of the latest command at the transmitter's slot."""
        return self.polarity if slot else None

    def observe_sync(self, line, index, table, tones, frame):
        if not self.detect:
            line.symbol(v.sync_points(table, tones, line.profile.size//2, frame))
            if frame != self.frame:
                if self.syncflag is not None:
                    raise RuntimeError("unexpected second Syncflag")
                self.syncflag = index
            self.frame = frame
            return
        p = line.profile
        expected = v.sync_points(table, tones, p.size//2)
        start = line.end
        line.symbol(v.sync_points(table, tones, p.size//2, frame))
        bins = dmt.spectrum(line.window(start+p.prefix, p.size))
        reference = {k: z*line.scale*line.gain[k] for k, z in expected.items()}
        score = sum((bins[k]*z.conjugate()).real for k, z in reference.items())
        norm = sum(abs(z)**2 for z in reference.values())
        if abs(score) < 0.5*norm:
            raise RuntimeError("ambiguous guest Sync symbol")
        received = 3 if score > 0 else 0
        if received != self.frame:
            if self.syncflag is not None:
                raise RuntimeError("unexpected second Syncflag")
            self.syncflag = index
        self.frame = received

    def rx(self, index, tones, initial):
        if not self.detect:
            raise RuntimeError("the bench detects no Syncflag in this mode")
        # The first data symbol after Sync has count zero.
        if self.syncflag is None or index <= self.syncflag + olr.SWITCH_SYMBOL:
            return initial
        if self.rx_switch is None:
            self.rx_switch = index
            if any(k not in tones or initial[k-1].gain != g for k, g, _ in self.changes):
                raise ValueError("only a bit-only change on loaded tones is supported")
            self._rx_table = olr.apply(initial, self.changes, tones, (), tones, False)
            if self._rx_table is None:
                raise ValueError("invalid Type 1 change")
        return self._rx_table


class GuestRxBank:
    """Receive map that follows the receiving firmware's own bank switch.

    The receiving guest detects the Syncflag with its own Sync detector and,
    when its switch countdown expires, toggles its receive bank selects
    (Y:a bits 6 and 7, Award OT P:3836). The line engine then demaps with
    the guest's receive bit table (OT X:183c, RT X:18bc: bit count in the
    top nibble, gain in the low twelve bits, in tone position order), read
    at the toggle. Both guests rewrite it a few ticks before they toggle.
    A bank select written during tick N + 1 applies from line symbol N, so
    payload() decodes each data symbol after the next tick.
    """

    BANKS = 0xc0

    def __init__(self, endpoint, profile):
        self.endpoint, self.profile = endpoint, profile
        # The RT's receive (downstream) table follows its 128 upstream entries.
        rt = callbacks(endpoint[0]) == STATE_HANDLERS["8d11"]
        self.address = 0x18bc if rt else 0x183c
        self.bank = self.table = None
        self.switches = []  # Line symbols from which a toggled bank applies.

    def guest_table(self, tones):
        words = peek(self.endpoint, "X", self.address, len(tones))
        pairs = tuple((w >> 12, w & 4095) for w in words)
        return v.table_from(v.msg.OPmd(bits_gains=pairs), tones, self.profile)

    def __call__(self, index, tones, initial):
        bank = peek(self.endpoint, "Y", 0xa)[0] & self.BANKS
        if self.bank is None:
            if self.guest_table(tones) != initial:
                raise RuntimeError("guest receive table differs from the negotiated PMD")
            self.bank, self.table = bank, initial
        elif bank != self.bank:
            if bank ^ self.bank != self.BANKS:
                raise RuntimeError("guest toggled only one receive bank select")
            self.bank, self.table = bank, self.guest_table(tones)
            self.switches.append(index)
        return self.table


def sync_slot(endpoint):
    """Whether the firmware marked this symbol as its Sync slot (X:a bit 1).

    The line engine is modelled as inserting Sync at the transmitter's own
    slot; the polarity comes from its latest Sync command.
    """
    return bool(peek(endpoint, "X", 0xa)[0] & 2)


def payload(line, output, tones, choice, source, destination, *, swap=None, slots=None,
            fft=None, rx=None):
    """Drive the sample model from the transmitting DSP's decoded peer RAM.

    With slots (the transmitting endpoint) Sync symbols follow its X:a slot
    flag; otherwise they fall after every 256 data symbols of the bench.
    With fft (the receiving endpoint) each Sync symbol's received FFT output
    is stored in its line memory for the firmware's Sync detector, and every
    symbol's received power meter for its loss monitor.
    With rx (a GuestRxBank) the receive map follows the receiving
    firmware's own bank switch, and each data symbol is decoded one tick
    after it is sent, once the guest has handled its boundary.
    """
    b0, b1, t, g, f, m, length, rs, block, depth = (int(x, 16) for x in field(output, "PATH"))
    nfec = m * (-(-g // t) + b0 + b1) + rs
    path = v.vdsl2_pmstc.Path((b0, b1), rs, m, t, g, f, length, depth, nfec // block)
    words = [int(x, 16) for x in field(output, "TABLE")]
    pairs = tuple((w >> 12, w & 4095) for w in words[:len(tones)])
    order = tuple(k for w in words[len(tones):] for k in (w & 4095, w >> 12))
    p = line.profile
    table = v.table_from(v.msg.OPmd(bits_gains=pairs), tones, p)
    if choice is not None and (path != choice.path or order != choice.order or table != choice.table):
        raise ValueError("peer RAM did not reproduce receiver loading")
    framer = v.vdsl2_pmstc.Transmitter(path, p, {0: source.ethernet.take})
    deframer = v.vdsl2_pmstc.Receiver(path, p, {0: destination.ethernet.rx.extend})
    # Bypass Python HDLC entirely. Only the opposite guest can accept a frame.
    deframer.eoc = destination
    prbs = v.ShowtimePrbs()
    pilots = set(choice.pilots) if choice is not None else set()
    tx_table = rx_table = table

    def transmitter(rows):
        return v.gdmt_data.QamWindowTransmitter(p, rows, line.gain, line.scale, order)

    def receiver(rows):
        return v.gdmt_data.QamWindowReceiver(p.size, rows,
                                            {k: line.scale * line.gain[k] for k in tones},
                                            order, divide=True)

    encode, decode = transmitter(table), receiver(table)
    meter = peek(fft, "X", meter_count(fft))[0] if fft is not None else 0
    index = 0
    pending = None  # (index, received window) of a data symbol not yet decoded.

    def deliver(value):
        deframer.symbol(value)
        if deframer.report.uncorrectable or deframer.report.crc_errors or deframer.report.sync_errors:
            raise ValueError(f"SHOWTIME packet failed {deframer.report}")

    while True:
        if pending is not None:
            rows = rx(pending[0], tones, table)
            if rows != rx_table:
                rx_table, decode = rows, receiver(rows)
            deliver(decode(pending[1]))
            pending = None
        framer.overhead.messages.extend(source.wire)
        index += 1
        if swap is None:
            if slots is not None:
                frame = 3 if sync_slot(slots) else None
            else:
                frame = 3 if index % (v.SUPERFRAME+1) == 0 else None
        else:
            new_tx, frame = swap.tx(index, tones, table)
            if slots is not None:
                frame = swap.slot_frame(sync_slot(slots))
            new_rx = swap.rx(index, tones, table) if rx is None else rx_table
            if new_tx != tx_table:
                tx_table, encode = new_tx, transmitter(new_tx)
            if new_rx != rx_table:
                rx_table, decode = new_rx, receiver(new_rx)
        if frame is not None:
            start = line.end
            if swap is None:
                line.symbol(v.sync_points(tx_table, tones, p.size//2, frame))
            else:
                swap.observe_sync(line, index, tx_table, tones, frame)
            if fft is not None:
                bins = dmt.spectrum_at(line.window(start + p.prefix, p.size))
                publish_fft(fft, bins, tones)
                if meter:
                    publish_power(fft, bins, tones, meter)
            line.discard(line.end)
        else:
            value = framer.symbol()
            filler = v.fill_points(prbs, tx_table, order, pilots)
            start = line.end
            line.prefixed(encode(value, filler))
            window = line.window(start + p.prefix, p.size)
            if meter:
                publish_power(fft, dmt.spectrum_at(window), tones, meter)
            line.discard(line.end)
            if rx is None:
                deliver(decode(window))
            else:
                pending = index, window
        yield


# SHOWTIME tick and symbol callbacks per image entry (OT 848a/850a, RT 8d11).
STATE_HANDLERS = {"848a": (0x5658, 0x73ce), "850a": (0x5838, 0x748b), "8d11": (0x5dc7, 0x78ef)}


def callbacks(output):
    """The SHOWTIME tick and symbol callbacks from a clocked runner's STATE."""
    return tuple(int(x, 16) for x in field(output, "STATE")[5:])


def state(output, peer):
    flags, status, mode, phase, timer, tick, symbol = (int(x, 16) for x in field(output, "STATE"))
    handlers = STATE_HANDLERS
    if (flags & 10 != 10 or status & 0x300 != 0x300 or mode & 0x44000 != 0x44000
            or phase != 6 or timer != 0xfd or (tick, symbol) != handlers[peer.command[1]]):
        raise ValueError(f"unexpected DSP state {field(output, 'STATE')}")
    return tick, symbol


def train(o, r, down, up, initial, ds, us, pilot, ds_snr, us_snr, clock_symbols, ptm_only, mode,
          guest=False):
    for peer in (o, r):
        # The external loading model supplies a single contiguous profiled
        # band in each direction. Supply both tone-index maps as well as B&G
        # RAM, so the guest can translate physical OLR tone identifiers.
        write(peer, 0x3279, us[0], us[-1])
        write(peer, 0x3283, len(us))
        write(peer, 0x3287, len(us), 1)
        write(peer, 0x3289, ds[0], ds[-1])
        write(peer, 0x3291, len(ds))
        write(peer, 0x3295, len(ds), 1)
        transmit = us if peer is r else ds
        band = 0x7f42 if peer is r else 0x7f5b if peer.command[1] == "850a" else 0x7f52
        write(peer, band, transmit[0], transmit[-1])
        count = band + (10 if peer is r else 8)
        write(peer, count, len(transmit))
        write(peer, band + (14 if peer is r else 12), len(transmit), 1)
        write(peer, 0x183b, 0x2000)
        write(peer, 0x283c, 0x2900)
    write(o, 0x3a0a, 5 << 7)
    level = 1400 + math.floor(up.reference_psd * 10)
    write(r, 0x308a, 2, level << 12 | us[0], level << 12 | us[-1])
    write(r, 0x30ab, 1, us[-1] << 12 | us[0])
    write(r, 0x31a8, 1, pilot)
    # guest_loading: True or "up" lets the Award OT allocate upstream,
    # "down" the RT downstream, "both" both. Each receiver then chooses its
    # framing and spreads its L over the tones itself from the estimate.
    guest = {False: (), True: ("up",), "up": ("up",), "down": ("down",),
             "both": ("up", "down")}[guest]
    loads = [None, None]
    if "down" in guest:
        estimate(r, ds_snr, ds, "down")
    else:
        loads[0] = loading(r, down, ds_snr, ds, "down", (pilot,))
    if "up" in guest:
        estimate(o, us_snr, us, "up")
    else:
        loads[1] = loading(o, up, us_snr, us, "up")
    signature, reply, request, response = initial
    history = [[reply.hex(), response.hex()], [signature.hex(), request.hex()]]
    peers = (o, r)
    lines = (down, up)

    def run(side):
        return replay(peers[side], "--discovery=" + ",".join(history[side]) + ",")

    def send(side, label, code, index):
        out = run(side)
        if "up" in guest and label == "OPMS":
            loads[1] = guest_loading(out, up, us)
        if "down" in guest and label == "RPMS":
            loads[0] = guest_loading(out, down, ds)
        wire = bytes.fromhex(field(out, label)[1])
        other = 1 - side
        received = transfer(lines[side], wire, code, index=index, tones=(ds, us)[side])
        history[other].append(received.hex())


    for side, label, code, index in [
            (0, "OPRM", 4, 2), (1, "RPRM", 0x84, 2), (0, "OACK", 0, 3),
            (1, "RTA", 0x85, 1), (0, "OTA", 5, 1), (1, "RACK", 0x80, 2),
            (0, "OMSG1", 3, 1), (1, "RMSG2", 0x83, 1),
            (0, "OTPS", 6, 2), (1, "RTPSACK", 0x86, 2),
            (0, "OPMS", 7, 3), (1, "RPMS", 0x87, 3),
            (0, "OPMD", 8, 4), (1, "RPMD", 0x88, 4)]:
        send(side, label, code, index)
    for i in range(2):
        output = run(i)
        choice, path, table = loads[i]
        actual = tuple(int(x, 16) for x in field(output, "PATH"))
        if actual != path:
            raise ValueError(f"framing RAM {i}: {actual} != {path}")
        if [int(x, 16) for x in field(output, "TABLE")] != table:
            raise ValueError("loading RAM mismatch")
        symbols, = field(output, "SYNC")
        history[1-i].append(synchronize(lines[i], symbols, (ds, us)[i]) + "0")
    codec = {"extension": "DSP extension", "board": "host framing with DSP CRC",
             "rtl": "simulated SystemVerilog peripheral"}[mode]
    print(f"PTM codec = {codec}", flush=True)
    with clocked(o, history[0], mode=mode) as ot, clocked(r, history[1], mode=mode) as rt:
        pair = ot, rt
        if mode == "rtl":
            for i, endpoint in enumerate(pair):
                tx, rx = (loads[j][0].path for j in (i, 1-i))
                # The two path packers emit B0+B1, R and T in the third word.
                def fec(path):
                    return sum(path.b) | path.r << 12 | path.t << 17
                registers = tuple(int(v, 16) for v in field(endpoint[0], "RTL"))
                if registers != (tx.l, rx.l, fec(tx), fec(rx)):
                    raise RuntimeError(f"DSP {i} programmed inconsistent RTL path {registers}")
        ports = PacketPort(mode=mode), PacketPort(mode=mode)
        clock = symbol_clock(pair, down.profile, ports)
        paths = [payload(lines[i], endpoint[0], (ds, us)[i], loads[i][0],
                         ports[i], ports[1-i])
                 for i, endpoint in enumerate(pair)]
        count = 0
        # Keep short clock probes useful with the negotiated overhead rate.
        budget = clock_symbols or 4000
        sizes = ((64, 257, 1518) if budget >= 1024 else (64, 257) if budget >= 256
                 else (64,) if budget >= 64 else (16,))
        overhead = [[], []]
        # One outstanding frame per transmitter. Keep only unacknowledged
        # bytes so an unlimited run has constant Ethernet queue space.
        pending = [None, None]
        sent_at = [0, 0]
        received = [0, 0]
        octets = [0, 0]
        frame_sizes = (64, 257, 1518)
        for port in ports:
            port.ethernet.enabled = True
        # Allow for the interleaver: (D-1)(I-1) octets of delay per path.
        latency = max(-(-(p.d - 1) * (p.block - 1) * 8 // p.l)
                      for p in (loads[0][0].path, loads[1][0].path))
        window = 32 + latency

        def advance():
            nonlocal count
            if clock_symbols and count >= clock_symbols:
                raise RuntimeError(f"packet timeout at symbol {count}")
            for i, port in enumerate(ports):
                dest = 1-i
                index = received[dest]
                if pending[dest] is not None:
                    if count - sent_at[dest] >= window:
                        raise RuntimeError(f"Ethernet timeout at endpoint {dest}, sequence {index}")
                    continue
                # Reserve bounded drain time at the end of a finite run.
                if (index >= len(frame_sizes) and clock_symbols
                        and clock_symbols-count < 16 + latency):
                    continue
                frame = ethernet_frame(frame_sizes[index % len(frame_sizes)], i, index)
                port.ethernet.send(frame)
                pending[dest] = frame
                sent_at[dest] = count
            timing = next(clock)
            for path in paths:
                next(path)
            count += 1
            for i, port in enumerate(ports):
                eth = port.ethernet
                if eth.rejected or (eth.delivered and eth.delivered != [pending[i]]):
                    raise RuntimeError(f"unexpected PTM delivery at endpoint {i}, symbol {count}")
                if eth.delivered:
                    octets[i] += len(eth.delivered.pop())
                    received[i] += 1
                    pending[i] = None
                if port.delivered != overhead[i][:len(port.delivered)]:
                    raise RuntimeError(f"unexpected overhead packet at endpoint {i}")
            if count == clock_symbols or count % 4000 == 0:
                elapsed, instructions, timers = timing
                print(f"{count} symbols, {elapsed} us, OT/RT instructions {instructions}, "
                      f"TX/RX timers {timers}, OT/RT Ethernet RX {received} frames, "
                      f"{octets} bytes", flush=True)

        if not ptm_only:
            for size in sizes:
                for i, port in enumerate(ports):
                    packet = bytes((31*k + i*11) % 256 for k in range(size))
                    port.send(packet)
                    overhead[1-i].append(packet)
                start = count
                while any(port.delivered != overhead[i] for i, port in enumerate(ports)):
                    if count-start > 2*size+128:
                        raise RuntimeError(f"native {size}-byte packet timeout at symbol {count}")
                    advance()
                print(f"Native HDLC {size} bytes each way verified at symbol {count}", flush=True)
        # One frame is outstanding per direction, so each waits out the delay.
        while count < 32 or (any(n < len(frame_sizes) for n in received)
                             and count < len(frame_sizes) * window):
            advance()
        for i, endpoint in enumerate(pair):
            if received[i] < len(frame_sizes):
                raise RuntimeError(f"incomplete Ethernet delivery at endpoint {i}")
            if mode == "rtl" and rtl_status(endpoint)[:2] != (count, 1):
                raise RuntimeError(f"missing DSP PTM samples or RTL sync at endpoint {i}")
            tick, symbol = state(endpoint[0], peers[i])
            print(f"{'OR'[i]}-SHOWTIME DSP callbacks {tick:04x}/{symbol:04x}, "
                  f"{loads[i][0].path.l} bits/symbol, {codec} PTM received 64/257/1518-byte Ethernet frames")
        while not clock_symbols or count < clock_symbols:
            advance()
        for i, endpoint in enumerate(pair):
            if pending[i] is not None or received[i] < clock_symbols//window:
                raise RuntimeError(f"incomplete continuous transport at endpoint {i}")
            if mode == "rtl" and rtl_status(endpoint)[:2] != (count, 1):
                raise RuntimeError(f"lost RTL sync at endpoint {i}")
    return history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path)
    parser.add_argument("award", type=Path)
    parser.add_argument("--central", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ptm-extension", dest="mode", action="store_const", const="extension",
                       help="install the experimental DSP codec")
    modes.add_argument("--ptm-host", dest="mode", action="store_const", const="board",
                       help="use host framing with DSP CRC instead of the default RTL peripheral")
    parser.set_defaults(mode="rtl")
    parser.add_argument("--ptm-only", action="store_true",
                        help="verify Ethernet over bearer 0 without sending HDLC test frames")
    parser.add_argument("--symbols", type=int, default=4000,
                        help="SHOWTIME symbols (minimum 32, 0 runs until interrupted)")
    args = parser.parse_args()
    if args.symbols and args.symbols < 32:
        parser.error("--symbols requires 0 or at least 32")
    o = Central(args.runner, (args.central or args.award).read_bytes())
    r = Remote(args.runner, args.award.read_bytes())
    print(f"Native 17a G.hs GALF at {handshake(o, r):.0f} ms")
    try:
        discover(o, r, showtime=True, clock_symbols=args.symbols, ptm_only=args.ptm_only,
                 mode=args.mode)
    except KeyboardInterrupt:
        print("Stopped the symbol clock.")


if __name__ == "__main__":
    main()
