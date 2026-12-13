"""Two firmware endpoints on the Python G.hs and VDSL2 sample paths."""
import argparse
import math
from pathlib import Path
import subprocess

import dmt
import g9961
from ghs import FS, unframe
from ghs_pcm import BLOCK, Pair, Receiver, Transmitter
from ghs_startup import Startup
import ghs_vdsl2 as hs
import phy
import vdsl2_init as v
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


def discover(o, r, *, showtime=False):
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
                     pilot, ds_snr, us_snr)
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


def payload(line, output, tones, choice, packet):
    """Drive the sample model from the transmitting DSP's decoded peer RAM."""
    b0, b1, t, g, f, m, length, rs, block, depth = (int(x, 16) for x in field(output, "PATH"))
    nfec = m * (-(-g // t) + b0 + b1) + rs
    path = v.vdsl2_pmstc.Path((b0, b1), rs, m, t, g, f, length, depth, nfec // block)
    words = [int(x, 16) for x in field(output, "TABLE")]
    pairs = tuple((w >> 12, w & 4095) for w in words[:len(tones)])
    order = tuple(k for w in words[len(tones):] for k in (w & 4095, w >> 12))
    p = line.profile
    table = v.table_from(v.msg.OPmd(bits_gains=pairs), tones, p)
    if path != choice.path or order != choice.order or table != choice.table:
        raise ValueError("peer RAM did not reproduce receiver loading")
    packets = []
    tx = v.ptm_tc.Transmitter()
    tx.send(packet)
    rx = v.ptm_tc.Receiver(packets.append)
    framer = v.vdsl2_pmstc.Transmitter(path, p, {0: lambda n: v.ptm_tc.to_bearer(tx.take(n))})
    deframer = v.vdsl2_pmstc.Receiver(choice.path, p, {0: lambda b: rx.push(v.ptm_tc.from_bearer(b))})
    prbs = v.ShowtimePrbs()
    for _ in range(32):
        points = v.gdmt_data.map_bits(framer.symbol(), table, order)
        points.update(v.fill_points(prbs, table, order, set(choice.pilots)))
        start = line.end
        line.symbol(points)
        bins = dmt.spectrum(line.window(start + p.prefix, p.size))
        z = {k: bins[k] / (line.scale * line.gain[k]) for k in tones}
        line.discard(line.end)
        deframer.symbol(v.gdmt_data.unmap_bits(z, choice.table, choice.order))
    if packets != [packet] or deframer.report.uncorrectable:
        raise ValueError(f"SHOWTIME packet failed {deframer.report}")
    return length


def state(output, peer):
    flags, status, mode, phase, timer, tick, symbol = (int(x, 16) for x in field(output, "STATE"))
    handlers = {"848a": (0x5658, 0x73ce), "850a": (0x5838, 0x748b), "8d11": (0x5dc7, 0x78ef)}
    if (flags & 10 != 10 or status & 0x300 != 0x300 or mode & 0x44000 != 0x44000
            or phase != 6 or timer != 0xfd or (tick, symbol) != handlers[peer.command[1]]):
        raise ValueError(f"unexpected DSP state {field(output, 'STATE')}")
    return tick, symbol


def train(o, r, down, up, initial, ds, us, pilot, ds_snr, us_snr):
    for peer in (o, r):
        write(peer, 0x3287, len(us))
        write(peer, 0x3295, len(ds))
        write(peer, 0x183b, 0x2000)
        write(peer, 0x283c, 0x2900)
    write(o, 0x3a0a, 5 << 7)
    level = 1400 + math.floor(up.reference_psd * 10)
    write(r, 0x308a, 2, level << 12 | us[0], level << 12 | us[-1])
    write(r, 0x30ab, 1, us[-1] << 12 | us[0])
    write(r, 0x31a8, 1, pilot)
    loads = (loading(r, down, ds_snr, ds, "down", (pilot,)),
             loading(o, up, us_snr, us, "up"))
    signature, reply, request, response = initial
    history = [[reply.hex(), response.hex()], [signature.hex(), request.hex()]]
    peers = (o, r)
    lines = (down, up)

    def run(side):
        return replay(peers[side], "--discovery=" + ",".join(history[side]) + ",")

    def send(side, label, code, index):
        out = run(side)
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
    outputs = [run(i) for i in range(2)]
    for i, output in enumerate(outputs):
        choice, path, table = loads[i]
        actual = tuple(int(x, 16) for x in field(output, "PATH"))
        if actual != path:
            raise ValueError(f"framing RAM {i}: {actual} != {path}")
        if [int(x, 16) for x in field(output, "TABLE")] != table:
            raise ValueError("loading RAM mismatch")
        symbols, = field(output, "SYNC")
        history[1-i].append(synchronize(lines[i], symbols, (ds, us)[i]) + "0")
    final = [run(i) for i in range(2)]
    handlers = [state(out, peer) for out, peer in zip(final, peers)]
    for i, output in enumerate(final):
        length = payload(lines[i], output, (ds, us)[i], loads[i][0], bytes(range(i*64, (i+1)*64)))
        tick, symbol = handlers[i]
        print(f"{'OR'[i]}-SHOWTIME DSP callbacks {tick:04x}/{symbol:04x}, "
              f"{length} bits/symbol, 64-byte model packet verified")
    return history


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path)
    parser.add_argument("award", type=Path)
    parser.add_argument("--central", type=Path)
    args = parser.parse_args()
    o = Central(args.runner, (args.central or args.award).read_bytes())
    r = Remote(args.runner, args.award.read_bytes())
    print(f"Native 17a G.hs GALF at {handshake(o, r):.0f} ms")
    discover(o, r, showtime=True)


if __name__ == "__main__":
    main()
