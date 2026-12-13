"""Bounded FRITZ!Box 7390 BME experiment. Requires qemu-system-xtensaeb."""
import hashlib
import json
import math
import os
import select
import struct
import subprocess
import tempfile
import time
from pathlib import Path

import dmt
from firmware_reference import fritz_component
from xtensa_disasm import l32r_literals

BASE = 0x100000  # Synthetic guest RAM address, not a board memory map.
TABLE = 0x14af98
CALL = 0xdf241
BODY = (0xdf220, 0xdf223, 0xdf226, 0xdf229, 0xdf22b, 0xdf22e, 0xdf230, 0xdf233)
START = (0, 0x14, 0x16, *range(0x18, 0x1f, 3), *range(0x20, 0x56, 3), 0x60)

# Strings and tables run at component offset + DATA. Code is placed by offset.
DATA = 0x40010060
IFFT = 0x9a860        # Plan setup, then the transform. Called from 0x99fa1.
IFFT_CODE = ((IFFT, 0x9a8f6), (0x9b7a8, 0x9c3a8), (0xfb1a8, 0xfb208), (0xfb31c, 0xfb344))
IFFT_TABLES = (TABLE, 0x14bfc0)    # Twiddles, then the radix schedules.
FACTORS = ((4, 256), (4, 64), (4, 16), (4, 4), (4, 1))
KF_WORK = 0x9c37c     # kf_work(Fout, f, 1, in_stride, st->factors, st) wrapper.
RADICES = (2, 3, 4, 5)  # 0x9b7a8, 0x9baf8, 0x9b864 and 0x9bcb4. 0x9c14c is generic.
# Plans reaching every butterfly in each position: (name, factors).
PLANS = (("2x3x5", ((2, 15), (3, 5), (5, 1))), ("5x3x2", ((5, 6), (3, 2), (2, 1))),
         ("4x5x3", ((4, 15), (5, 3), (3, 1))), ("5^4", ((5, 125), (5, 25), (5, 5), (5, 1))),
         ("3^6", tuple((3, 3**k) for k in range(5, -1, -1))),
         ("2^10", tuple((2, 2**k) for k in range(9, -1, -1))))
STUBS = {IFFT: 0xa0000, KF_WORK: 0xa0008}
STATE, FIN, FOUT, STACK = 0x1a0000, 0x1a2000, 0x1a3000, 0x1f0000
MAX_POINTS = 1024     # FIN and FOUT each hold 4 KiB.


def coefficients(data):
    pairs = list(struct.iter_unpack(">hh", data[TABLE:TABLE+4096]))
    if len(pairs) != 1024:
        raise ValueError("truncated coefficient table")
    for i, pair in enumerate(pairs):
        theta = math.tau*i/1024
        if pair != (int(32767*math.cos(theta)), int(-32767*math.sin(theta))):
            raise ValueError(f"unexpected coefficient {i}")
    # A unit impulse at sample 1 yields all forward transform roots.
    roots = dmt.float_fft([0, 1] + [0]*(dmt.N-2))
    error = max(abs(complex(*pair)/32767 - root) for pair, root in zip(pairs[::2], roots))
    if error > math.sqrt(2)/32767:
        raise ValueError("FFT disagreement exceeds component truncation bound")
    return dict(pairs=len(pairs), fft_bins=len(roots), peak_error=error)


class Guest:
    """Single-step through QEMU's private stdio debug channel."""
    TIMEOUT = 15    # Seconds per packet exchange, however long the guest idled.

    def __init__(self, proc):
        self.proc = proc
        self.buffer = bytearray()
        self.command("qSupported")

    def fill(self):
        fd = self.proc.stdout.fileno()
        if not select.select([fd], [], [], max(0, self.deadline-time.monotonic()))[0]:
            raise TimeoutError("QEMU probe timed out")
        chunk = os.read(fd, 65536)
        if not chunk:
            raise RuntimeError("QEMU closed the debug channel")
        self.buffer.extend(chunk)

    def read(self, size=1):
        while len(self.buffer) < size:
            self.fill()
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def read_until(self, mark):
        while (end := self.buffer.find(mark)) < 0:
            self.fill()
        data = bytes(self.buffer[:end])
        del self.buffer[:end+len(mark)]
        return data

    def send(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def request(self, request):
        self.deadline = time.monotonic() + self.TIMEOUT
        body = request.encode("ascii")
        self.send(b"$"+body+b"#%02x" % (sum(body) % 256))
        if self.read() != b"+":
            raise RuntimeError("QEMU packet rejected")

    def reply(self, start):
        if start != b"$":
            raise RuntimeError(f"invalid QEMU packet start: {start!r}")
        reply = self.read_until(b"#")
        checksum = self.read(2)
        if checksum.lower() != b"%02x" % (sum(reply) % 256):
            raise RuntimeError("QEMU checksum mismatch")
        self.send(b"+")
        return reply.decode("ascii")

    def command(self, request):
        self.request(request)
        return self.reply(self.read())

    def continue_for(self, seconds):
        """Resume until a guest stop or a host timeout. True if we sent Ctrl-C."""
        self.request("c")
        self.deadline = time.monotonic() + seconds
        interrupted = False
        try:
            start = self.read()
        except TimeoutError:
            self.send(b"\x03")
            interrupted = True
            self.deadline = time.monotonic() + self.TIMEOUT
            start = self.read()
        # A reply may start just before the run deadline. Give its body a
        # full packet timeout rather than interrupting a guest already stopped.
        self.deadline = time.monotonic() + self.TIMEOUT
        reply = self.reply(start)
        if len(reply) < 3 or reply[0] not in "ST" or any(
                c not in "0123456789abcdefABCDEF" for c in reply[1:3]):
            raise RuntimeError(f"unexpected QEMU stop reply: {reply!r}")
        return interrupted

    def read_memory(self, address, size):
        """Read exactly size bytes, limiting each reply to one QEMU packet."""
        out = bytearray()
        for offset in range(0, size, 0x800):
            count = min(size - offset, 0x800)
            addr = address + offset
            reply = self.command(f"m{addr:x},{count:x}")
            try:
                data = bytes.fromhex(reply)
            except ValueError as exc:
                raise RuntimeError(f"guest read at {addr:#x} failed: {reply!r}") from exc
            if len(data) != count or len(reply) != 2 * count:
                raise RuntimeError(f"guest read at {addr:#x} returned {len(data)} bytes, expected {count}")
            out.extend(data)
        return bytes(out)

    def get(self, index):
        return int(self.command(f"p{index:x}"), 16)

    def put(self, index, value):
        if self.command(f"P{index:x}={value:08x}") != "OK":
            raise RuntimeError("register write failed")

    def step(self, offset):
        pc = self.get(0)
        if pc != BASE+offset:
            raise RuntimeError(f"unexpected PC {pc:#x} at offset {offset:#x}")
        if not self.command("s").startswith("T05"):
            raise RuntimeError("unexpected QEMU stop")

    def distance(self, packed, size):
        # test_kc705_be GDB register numbers. Set up a real CALL8 and RETW.N.
        for index, value in ((0, BASE+CALL), (38, 0), (39, 1), (42, 1 << 18),
                             (2, 0x40000), (11, packed), (12, size)):
            self.put(index, value)
        for offset in (CALL, *BODY):
            self.step(offset)
        if self.get(0) != BASE+CALL+3 or self.get(38) != 0 or self.get(39) != 1:
            raise RuntimeError("failed to return to caller window")
        return self.get(11)


def wrap16(x):
    return (x+0x8000 & 0xffff) - 0x8000


def trunc_div(v, k):
    """C division, as the firmware's shifts and __divsi3 (0xfb1a8) round."""
    return -(-v//k) if v < 0 else v//k


def kiss_twiddles(n, inverse=True):
    """KISS FFT's fixed-point twiddles for an n-point plan."""
    sign = 1 if inverse else -1
    return [(math.floor(.5 + 32767*math.cos(math.tau*k/n)),
             math.floor(.5 + 32767*math.sin(sign*math.tau*k/n))) for k in range(n)]


def check_plan(n, factors):
    factors = [tuple(f) for f in factors]
    if not factors or factors[-1][1] != 1 or factors[0][0]*factors[0][1] != n or any(
            p not in RADICES or m != q*r for (p, m), (q, r) in zip(factors, factors[1:]+[(1, 1)])):
        raise ValueError("factors must multiply out to the size using radices 2 to 5")
    return factors


def kiss_model(x, factors, twiddles, inverse=True):
    """The firmware's kf_work, bit for bit, for radices 2, 3, 4 and 5.

    KISS FFT with 16-bit samples, except that every butterfly divides its
    inputs by the radix with C truncation, and radix 3 halves by truncation.
    Products add 2^14 and shift right by 15. Sums wrap to 16 bits."""
    n = len(x)
    factors = check_plan(n, factors)
    if len(twiddles) < n:
        raise ValueError("need one twiddle per output")
    tw, out = twiddles, [None]*n

    def mul(a, b):
        return (wrap16(a[0]*b[0] - a[1]*b[1] + (1 << 14) >> 15),
                wrap16(a[0]*b[1] + a[1]*b[0] + (1 << 14) >> 15))

    def scale(v, c):
        return wrap16(v*c + (1 << 14) >> 15)

    def add(a, b, sign=1):
        return wrap16(a[0] + sign*b[0]), wrap16(a[1] + sign*b[1])

    def inputs(start, k, m, p):
        return [(trunc_div(out[i][0], p), trunc_div(out[i][1], p))
                for i in range(start+k, start+k+p*m, m)]

    def bfly2(start, stride, m):
        for k in range(m):
            a, b = inputs(start, k, m, 2)
            t = mul(b, tw[k*stride])
            out[start+k], out[start+k+m] = add(a, t), add(a, t, -1)

    def bfly3(start, stride, m):
        epi = tw[stride*m][1]
        for k in range(m):
            a, b, c = inputs(start, k, m, 3)
            s1, s2 = mul(b, tw[k*stride]), mul(c, tw[2*k*stride])
            s3, s0 = add(s1, s2), add(s1, s2, -1)
            half = wrap16(a[0] - trunc_div(s3[0], 2)), wrap16(a[1] - trunc_div(s3[1], 2))
            s0 = scale(s0[0], epi), scale(s0[1], epi)
            out[start+k] = add(a, s3)
            out[start+k+m] = wrap16(half[0] - s0[1]), wrap16(half[1] + s0[0])
            out[start+k+2*m] = wrap16(half[0] + s0[1]), wrap16(half[1] - s0[0])

    def bfly4(start, stride, m):
        for k in range(m):
            a, b, c, d = inputs(start, k, m, 4)
            s0, s1, s2 = mul(b, tw[k*stride]), mul(c, tw[2*k*stride]), mul(d, tw[3*k*stride])
            s5, a = add(a, s1, -1), add(a, s1)
            s3, s4 = add(s0, s2), add(s0, s2, -1)
            out[start+k], out[start+k+2*m] = add(a, s3), add(a, s3, -1)
            if inverse:
                out[start+k+m] = wrap16(s5[0]-s4[1]), wrap16(s5[1]+s4[0])
                out[start+k+3*m] = wrap16(s5[0]+s4[1]), wrap16(s5[1]-s4[0])
            else:
                out[start+k+m] = wrap16(s5[0]+s4[1]), wrap16(s5[1]-s4[0])
                out[start+k+3*m] = wrap16(s5[0]-s4[1]), wrap16(s5[1]+s4[0])

    def bfly5(start, stride, m):
        ya, yb = tw[stride*m], tw[2*stride*m]
        for k in range(m):
            f = inputs(start, k, m, 5)
            s1, s2, s3, s4 = (mul(f[j], tw[j*k*stride]) for j in range(1, 5))
            s7, s10 = add(s1, s4), add(s1, s4, -1)
            s8, s9 = add(s2, s3), add(s2, s3, -1)
            out[start+k] = add(f[0], add(s7, s8))
            s5 = (wrap16(f[0][0] + scale(s7[0], ya[0]) + scale(s8[0], yb[0])),
                  wrap16(f[0][1] + scale(s7[1], ya[0]) + scale(s8[1], yb[0])))
            s6 = (wrap16(scale(s10[1], ya[1]) + scale(s9[1], yb[1])),
                  wrap16(-scale(s10[0], ya[1]) - scale(s9[0], yb[1])))
            out[start+k+m], out[start+k+4*m] = add(s5, s6, -1), add(s5, s6)
            s11 = (wrap16(f[0][0] + scale(s7[0], yb[0]) + scale(s8[0], ya[0])),
                   wrap16(f[0][1] + scale(s7[1], yb[0]) + scale(s8[1], ya[0])))
            s12 = (wrap16(-scale(s10[1], yb[1]) + scale(s9[1], ya[1])),
                   wrap16(scale(s10[0], yb[1]) - scale(s9[0], ya[1])))
            out[start+k+2*m], out[start+k+3*m] = add(s11, s12), add(s11, s12, -1)

    butterflies = {2: bfly2, 3: bfly3, 4: bfly4, 5: bfly5}

    def work(start, first, stride, factors):
        p, m = factors[0]
        for q in range(p):
            if m == 1:
                out[start+q] = tuple(x[first+q*stride])
            else:
                work(start+q*m, first+q*stride, stride*p, factors[1:])
        butterflies[p](start, stride, m)

    work(0, 0, 1, factors)
    return out


def ifft_model(x):
    """The firmware's 1024-point inverse FFT, bit for bit. Twiddles are the
    conjugated coefficient table. Output is the inverse DFT over 1024."""
    if len(x) != 1024:
        raise ValueError("expected 1024 complex samples")
    tw = [(int(32767*math.cos(math.tau*k/1024)), int(32767*math.sin(math.tau*k/1024)))
          for k in range(1024)]
    return kiss_model(x, FACTORS, tw)


def window_vectors():
    """Standard windowed-ABI spill handlers. The component has none of its own."""
    def edge(op2, t, s, offset):
        return bytes((t, s << 4 | (offset//4 + 16), 0x90 | op2))
    load = lambda t, s, offset: edge(0, t, s, offset)
    store = lambda t, s, offset: edge(4, t, s, offset)
    rfwo, rfwu = bytes.fromhex("004300"), bytes.fromhex("005300")
    handlers = {
        0x000: [store(i, 5, 4*i-16) for i in range(4)] + [rfwo],
        0x040: [load(i, 5, 4*i-16) for i in range(4)] + [rfwu],
        0x080: [store(0, 9, -16), load(0, 1, -12), store(1, 9, -12), store(2, 9, -8),
                store(3, 9, -4)] + [store(4+i, 0, 4*i-32) for i in range(4)] + [rfwo],
        0x0c0: [load(0, 9, -16), load(1, 9, -12), load(2, 9, -8), load(7, 1, -12),
                load(3, 9, -4)] + [load(4+i, 7, 4*i-32) for i in range(4)] + [rfwu],
        0x100: [store(0, 13, -16), load(0, 1, -12), store(1, 13, -12), store(2, 13, -8),
                store(3, 13, -4)] + [store(4+i, 0, 4*i-48) for i in range(8)] + [rfwo],
        0x140: [load(0, 13, -16), load(1, 13, -12), load(2, 13, -8), load(11, 1, -12),
                load(3, 13, -4)] + [load(4+i, 11, 4*i-48) for i in range(8)] + [rfwu]}
    table = bytearray(0x180)
    for offset, code in handlers.items():
        table[offset:offset+3*len(code)] = b"".join(code)
    return bytes(table)


def ifft_image(data):
    """Inspected code, its literals and the tables, placed by component offset."""
    image = bytearray(0x200000)
    for start, stop in (*IFFT_CODE, IFFT_TABLES):
        image[start:stop] = data[start:stop]
    for address in l32r_literals(data, IFFT_CODE):
        value, = struct.unpack_from(">I", data, address)
        if DATA <= value < DATA+len(data):
            value += BASE - DATA        # Move data pointers into guest RAM.
        struct.pack_into(">I", image, address, value)
    for target, stub in STUBS.items():
        offset = (target - stub - 4) >> 2
        image[stub:stub+3] = bytes((0x58 | offset >> 16 & 3, offset >> 8 & 0xff, offset & 0xff))
    # Overflow8 of the stub's frame reads its caller's stack pointer here.
    struct.pack_into(">I", image, STACK-12, BASE+STACK-0x400)
    return image


class FFTGuest:
    """One paused QEMU guest holding the inspected FFT code. Each call writes
    its inputs, enters through a synthetic CALL8 and stops on return."""

    def __init__(self, data):
        self.folder = tempfile.TemporaryDirectory()
        image, vectors = Path(self.folder.name)/"ifft.bin", Path(self.folder.name)/"vectors.bin"
        image.write_bytes(ifft_image(data))
        vectors.write_bytes(window_vectors())
        args = ["qemu-system-xtensaeb", "-cpu", "test_kc705_be", "-M", "sim",
                "-S", "-display", "none", "-nodefaults", "-nic", "none",
                "-monitor", "none", "-gdb", "stdio",
                "-device", f"loader,file={image},addr={BASE:#x},force-raw=on,cpu-num=0",
                # This CPU's reset VECBASE, where the probe's fault vectored.
                "-device", f"loader,file={vectors},addr=0x2000,force-raw=on,cpu-num=0"]
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.guest = Guest(self.proc)
            for stub in STUBS.values():
                if self.guest.command(f"Z0,{BASE+stub+3:x},3") != "OK":
                    raise RuntimeError("breakpoint refused")
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        for pipe in (self.proc.stdin, self.proc.stdout):
            pipe.close()
        self.folder.cleanup()

    def write(self, address, raw):
        if self.guest.command(f"M{BASE+address:x},{len(raw):x}:{raw.hex()}") != "OK":
            raise RuntimeError("memory write failed")

    def read(self, address, size):
        return self.guest.read_memory(BASE+address, size)

    def call(self, target, args):
        # a10 onwards become the callee's a2 onwards.
        stub = BASE + STUBS[target]
        for index, value in ((0, stub), (38, 0), (39, 1), (42, 1 << 18), (2, BASE+STACK),
                             *((11+i, v) for i, v in enumerate(args))):
            self.guest.put(index, value)
        if not self.guest.command("c").startswith("T05") or self.guest.get(0) != stub+3:
            raise RuntimeError("FFT did not return to the stub")

    def samples(self, address, x):
        if not 1 <= len(x) <= MAX_POINTS:
            raise ValueError(f"expected 1 to {MAX_POINTS} complex samples")
        self.write(address, b"".join(struct.pack(">hh", *pair) for pair in x))

    def output(self, n):
        return [tuple(v) for v in struct.iter_unpack(">hh", self.read(FOUT, 4*n))]

    def ifft(self, x):
        """The stock path: 0x9a860 builds its 1024-point plan, then transforms."""
        if len(x) != 1024:
            raise ValueError("expected 1024 complex samples")
        self.samples(FIN, x)
        self.call(IFFT, (BASE+STATE, BASE+FIN, BASE+FOUT, 1024, 0))
        return self.output(1024)

    def plan(self):
        state = struct.unpack(">12i", self.read(STATE, 48))
        return dict(nfft=state[0], inverse=state[1],
                    factors=list(zip(state[2:12:2], state[3:12:2])))

    def kiss(self, x, factors, twiddles, inverse=True):
        """kf_work on a plan written here: size, inverse flag, factors and twiddles."""
        factors = check_plan(len(x), factors)
        if len(twiddles) < len(x):
            raise ValueError("need one twiddle per output")
        self.samples(FIN, x)
        state = struct.pack(f">2i{2*len(factors)}i", len(x), int(inverse), *sum(factors, ()))
        self.write(STATE, state)
        self.write(STATE+264, b"".join(struct.pack(">hh", *t) for t in twiddles[:len(x)]))
        self.call(KF_WORK, (BASE+STATE, BASE+FIN, BASE+FOUT, 1))
        return self.output(len(x))


def emulate_ifft(data, inputs):
    """Run the firmware IFFT on each 1024-sample input in one paused guest."""
    with FFTGuest(data) as guest:
        outputs = [guest.ifft(x) for x in inputs]
        return dict(guest.plan(), outputs=outputs)


def emulate(data):
    # Only map the small, inspected code ranges needed by the experiment.
    with tempfile.TemporaryDirectory() as folder:
        image = Path(folder)/"probe.bin"
        with image.open("wb") as output:
            output.write(data[:0x63])
            output.seek(BODY[0])
            output.write(data[BODY[0]:CALL+3])
        args = ["qemu-system-xtensaeb", "-cpu", "test_kc705_be", "-M", "sim",
                "-S", "-display", "none", "-nodefaults", "-nic", "none",
                "-monitor", "none", "-gdb", "stdio", "-device",
                f"loader,file={image},addr={BASE:#x},force-raw=on,cpu-num=0"]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                guest = Guest(proc)
                for offset in START:
                    guest.step(offset)
                after = guest.get(0)
                results = []
                for hi, lo, size in [(5, 2, 64), (2, 5, 64), (0, 0, 32),
                                      (0, 255, 256), (16383, 0, 16384), (13, 9, 8)]:
                    packed = (hi << 15) | lo
                    actual = guest.distance(packed, size)
                    if actual != (hi-lo) % size:
                        raise RuntimeError("arithmetic mismatch")
                    results.append(dict(high=hi, low=lo, size=size, result=actual))
                return dict(start_steps=len(START), pc_after_0x60=hex(after), cases=results)
            finally:
                proc.kill()


if __name__ == "__main__":
    try:
        _, data = fritz_component()
        impulse = [(0, 0)]*1024
        impulse[1] = (16384, 0)
        noise = [((k*7919) % 65536 - 32768, (k*104729) % 65536 - 32768) for k in range(1024)]
        ifft = emulate_ifft(data, [impulse, noise])
        outputs = ifft.pop("outputs")
        ifft["bit_exact"] = all(y == ifft_model(x) for x, y in zip((impulse, noise), outputs))
        ifft["impulse_head"] = outputs[0][:4]
        radices = {}
        with FFTGuest(data) as guest:
            for name, factors in PLANS:
                n = factors[0][0]*factors[0][1]
                x = [((k*7919) % 65536 - 32768, (k*104729) % 65536 - 32768) for k in range(n)]
                radices[name] = all(guest.kiss(x, factors, kiss_twiddles(n, inverse), inverse)
                                    == kiss_model(x, factors, kiss_twiddles(n, inverse), inverse)
                                    for inverse in (True, False))
        ifft["kf_work_bit_exact"] = radices
        print(json.dumps(dict(sha256=hashlib.sha256(data).hexdigest(),
                              coefficients=coefficients(data), guest=emulate(data),
                              ifft=ifft), indent=2))
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"Probe failed: {error}")
