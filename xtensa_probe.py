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
STUB, STATE, FIN, FOUT, STACK = 0xa0000, 0x1a0000, 0x1a2000, 0x1a3000, 0x1f0000


def coefficients(data):
    pairs = list(struct.iter_unpack(">hh", data[TABLE:TABLE+4096]))
    if len(pairs) != 1024:
        raise ValueError("truncated coefficient table")
    for i, pair in enumerate(pairs):
        theta = math.tau*i/1024
        if pair != (int(32767*math.cos(theta)), int(-32767*math.sin(theta))):
            raise ValueError(f"unexpected coefficient {i}")
    # A unit impulse at sample 1 yields all forward transform roots.
    roots = dmt.fft([0, 1] + [0]*(dmt.N-2))
    error = max(abs(complex(*pair)/32767 - root) for pair, root in zip(pairs[::2], roots))
    if error > math.sqrt(2)/32767:
        raise ValueError("FFT disagreement exceeds component truncation bound")
    return dict(pairs=len(pairs), fft_bins=len(roots), peak_error=error)


class Guest:
    """Single-step through QEMU's private stdio debug channel."""
    def __init__(self, proc):
        self.proc = proc
        self.deadline = time.monotonic() + 15
        self.command("qSupported")

    def read(self):
        fd = self.proc.stdout.fileno()
        if not select.select([fd], [], [], max(0, self.deadline-time.monotonic()))[0]:
            raise TimeoutError("QEMU probe timed out")
        byte = os.read(fd, 1)
        if not byte:
            raise RuntimeError("QEMU closed the debug channel")
        return byte

    def command(self, request):
        body = request.encode("ascii")
        self.proc.stdin.write(b"$"+body+b"#%02x" % (sum(body) % 256))
        self.proc.stdin.flush()
        if self.read()+self.read() != b"+$":
            raise RuntimeError("QEMU packet rejected")
        reply = bytearray()
        while (byte := self.read()) != b"#":
            reply.extend(byte)
        if int(self.read()+self.read(), 16) != sum(reply) % 256:
            raise RuntimeError("QEMU checksum mismatch")
        self.proc.stdin.write(b"+")
        self.proc.stdin.flush()
        return reply.decode("ascii")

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


def ifft_model(x):
    """The firmware's 1024-point inverse FFT, bit for bit: KISS FFT's radix-4
    kf_work with 16-bit samples, truncating x/4 on every butterfly input and
    (ac-bd+2^14)>>15 complex multiplies. Output is the inverse DFT over 1024."""
    if len(x) != 1024:
        raise ValueError("expected 1024 complex samples")
    tw = [(int(32767*math.cos(math.tau*k/1024)), int(32767*math.sin(math.tau*k/1024)))
          for k in range(1024)]
    out = [None]*1024

    def quarter(v):
        return -(-v//4) if v < 0 else v//4

    def mul(a, b):
        return (wrap16(a[0]*b[0] - a[1]*b[1] + (1 << 14) >> 15),
                wrap16(a[0]*b[1] + a[1]*b[0] + (1 << 14) >> 15))

    def add(a, b, sign=1):
        return wrap16(a[0] + sign*b[0]), wrap16(a[1] + sign*b[1])

    def work(start, first, stride, factors):
        p, m = factors[0]
        for q in range(p):
            if m == 1:
                out[start+q] = x[first+q*stride]
            else:
                work(start+q*m, first+q*stride, stride*p, factors[1:])
        for k in range(m):
            a, b, c, d = ((quarter(out[i][0]), quarter(out[i][1]))
                          for i in range(start+k, start+k+4*m, m))
            s0, s1, s2 = mul(b, tw[k*stride]), mul(c, tw[2*k*stride]), mul(d, tw[3*k*stride])
            s5, a = add(a, s1, -1), add(a, s1)
            s3, s4 = add(s0, s2), add(s0, s2, -1)
            out[start+k], out[start+k+2*m] = add(a, s3), add(a, s3, -1)
            out[start+k+m] = wrap16(s5[0]-s4[1]), wrap16(s5[1]+s4[0])
            out[start+k+3*m] = wrap16(s5[0]+s4[1]), wrap16(s5[1]-s4[0])

    work(0, 0, 1, FACTORS)
    return out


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
    offset = (IFFT - STUB - 4) >> 2
    image[STUB:STUB+3] = bytes((0x58 | offset >> 16 & 3, offset >> 8 & 0xff, offset & 0xff))
    # Overflow8 of the stub's frame reads its caller's stack pointer here.
    struct.pack_into(">I", image, STACK-12, BASE+STACK-0x400)
    return image


def emulate_ifft(data, inputs):
    """Run the firmware IFFT on each 1024-sample input in one paused guest."""
    with tempfile.TemporaryDirectory() as folder:
        image, vectors = Path(folder)/"ifft.bin", Path(folder)/"vectors.bin"
        image.write_bytes(ifft_image(data))
        vectors.write_bytes(window_vectors())
        args = ["qemu-system-xtensaeb", "-cpu", "test_kc705_be", "-M", "sim",
                "-S", "-display", "none", "-nodefaults", "-nic", "none",
                "-monitor", "none", "-gdb", "stdio",
                "-device", f"loader,file={image},addr={BASE:#x},force-raw=on,cpu-num=0",
                # This CPU's reset VECBASE, where the probe's fault vectored.
                "-device", f"loader,file={vectors},addr=0x2000,force-raw=on,cpu-num=0"]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            try:
                guest = Guest(proc)
                done = BASE + STUB + 3
                if guest.command(f"Z0,{done:x},3") != "OK":
                    raise RuntimeError("breakpoint refused")
                outputs = []
                for x in inputs:
                    if len(x) != 1024:
                        raise ValueError("expected 1024 complex samples")
                    raw = b"".join(struct.pack(">hh", *pair) for pair in x)
                    if guest.command(f"M{BASE+FIN:x},{len(raw):x}:{raw.hex()}") != "OK":
                        raise RuntimeError("memory write failed")
                    # a10-a14 become the callee's state, input, output, size, spare.
                    for index, value in ((0, BASE+STUB), (38, 0), (39, 1), (42, 1 << 18),
                                         (2, BASE+STACK), (11, BASE+STATE), (12, BASE+FIN),
                                         (13, BASE+FOUT), (14, 1024), (15, 0)):
                        guest.put(index, value)
                    guest.deadline = time.monotonic() + 15
                    if not guest.command("c").startswith("T05") or guest.get(0) != done:
                        raise RuntimeError("IFFT did not return to the stub")
                    out = bytes.fromhex(guest.command(f"m{BASE+FOUT:x},1000"))
                    outputs.append(list(struct.iter_unpack(">hh", out)))
                state = struct.unpack(">12i", bytes.fromhex(guest.command(f"m{BASE+STATE:x},30")))
                return dict(nfft=state[0], inverse=state[1],
                            factors=list(zip(state[2:12:2], state[3:12:2])), outputs=outputs)
            finally:
                proc.kill()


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
        print(json.dumps(dict(sha256=hashlib.sha256(data).hexdigest(),
                              coefficients=coefficients(data), guest=emulate(data),
                              ifft=ifft), indent=2))
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"Probe failed: {error}")
