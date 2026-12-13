"""Python VTU-R and native Metanoia VTU-O over a continuous G.hs PCM link."""
import argparse
from pathlib import Path
import subprocess

from ghs import FS, frame, unframe
from ghs_pcm import BLOCK, Pair, Receiver, Transmitter
from ghs_startup import Startup
from ghs_negotiation import Message, decode_modes
import ghs_vdsl2 as hs
import phy
from .decode import decode


def provision(memory, xenos):
    """Supply inferred board settings in X RAM. Leave profile masks untouched."""
    p = phy.g993_2("17a", "998ADE17", us0=False)
    delta = 9 if xenos else 0

    def write(address, value):
        memory[0x400000 + address + delta] = value

    write(0x7b44, 0x3b)  # Regional selector for Annex B
    write(0x7ba0, 0x40)  # Disable US0 for 17a
    write(0x7da5, 0x231)  # Advertise Annex B rather than A+B
    write(0x7dc7, 1)     # Only US0 mask A, no 17a support
    for base, tones in [(0x7da9, p.upstream), (0x7db1, p.downstream)]:
        bands = hs.ranges(tones)
        for i in range(4):
            start, end = bands[i] if i < len(bands) else (0, 0)
            write(base + 2*i, end)
            write(base + 2*i + 1, start)


class Central:
    def __init__(self, runner, package):
        memory = decode(package, "ot")
        xenos = package[0x2a:0x2d] == package[0x2d:0x30]
        provision(memory, xenos)
        self.image = ''.join(f'{a:x} {v:x}\n' for a, v in memory.items())
        self.command = [Path(runner).resolve(), "850a" if xenos else "848a", "0"]
        self.history = []

    def receive(self, wire):
        # Deterministic replay from initialization through all received frames.
        # The guest itself maintains state across the frames of each replay.
        self.history.append(wire.hex())
        result = subprocess.run(self.command + self.history, input=self.image,
                                text=True, capture_output=True, timeout=15, check=True)
        profile_line, = [s for s in result.stdout.splitlines() if s.startswith("PROFILES ")]
        self.local, self.peer = (int(x, 16) for x in profile_line.split()[1:])
        line = result.stdout.splitlines()[-1]
        if line == "IDLE state 0 transition 210062":
            return b""
        if not line.startswith("TRANSITION "):
            raise RuntimeError(result.stdout)
        body = bytes.fromhex(line.split()[-1])
        response = b"~~~" + body + b"~~"
        if not 2 <= len(unframe(response)) <= 64:
            raise ValueError("invalid DSP segment length")
        return response


def negotiate(central, noise=0.075):
    r, c = Startup("r"), Startup("c")
    rt, ct = Transmitter("r"), Transmitter("c")
    cr, rr = Receiver("r"), Receiver("c")
    up, down = Pair(8534, -0.33, noise, 19), Pair(8645, 0.42, noise, 93)
    sent = False
    parts = []
    selected = None
    for index in range(6 * FS // BLOCK):
        ms = index * BLOCK * 1000 // FS
        rs = r.step(ms, rr.receive(down.read()))
        cs = c.step(ms, cr.receive(up.read()))
        if r.ready and not sent:
            rt.pending.extend(frame(hs.request()))
            sent = True
        if cr.segment is not None:
            ct.pending.extend(central.receive(cr.wire))
        if rr.segment is not None:
            if selected is not None:
                if decode_modes(rr.segment) != (Message.ACK, {}):
                    raise RuntimeError("MS was not acknowledged")
                if (central.local, central.peer) != (0x100, 0x100):
                    raise RuntimeError(f"DSP profile mismatch {central.local:x}/{central.peer:x}")
                print(f"MS acknowledged at {ms} ms, {selected.name}, US0 off")
                return selected
            parts.append(rr.segment)
            if len(parts) == 1 and len(parts[0]) == 64:
                rt.pending.extend(frame(hs.ACK2))
            else:
                cl = b''.join(parts)
                selected = hs.agree(cl)
                print(f"CL segments {list(map(len, parts))}, {hs.decode(cl)}")
                rt.pending.extend(frame(hs.ACK1) + frame(hs.selection()))
        up.write(rt.emit(rs))
        down.write(ct.emit(cs))
    raise RuntimeError("G.hs transaction timed out")


def bench(profile):
    import vdsl2_init as v
    down, up = [bytes(range(64))], [bytes(range(64, 128))]
    result = v.initialize(profile=profile, central=v.Config(packets=down),
                          remote=v.Config(packets=up))
    if (not result.showtime or result.central.showtime_packets != up or
            result.remote.showtime_packets != down):
        raise RuntimeError("Python data link did not deliver both packets")
    print("Python VTU-O and VTU-R reached SHOWTIME and delivered both packets")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path)
    parser.add_argument("package", type=Path)
    parser.add_argument("--bench", action="store_true", help="continue with two Python VTUs")
    args = parser.parse_args()
    profile = negotiate(Central(args.runner, args.package.read_bytes()))
    if args.bench:
        bench(profile)
