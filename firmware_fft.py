"""Run the bench's 512-point DMT transform on the 7390 firmware's FFT code.

The firmware's kf_work runs in QEMU (xtensa_probe.FFTGuest) on the 512-point
schedule stored at offset 0x14bf98, with every second pair of the firmware's
own coefficient table as twiddles. Floats are block scaled into 16 bits
and the bench's unnormalised scaling is restored on the way out.

    OPEN_ADSL_FFT=firmware python3 run_tests.py test_dmt   # whole tests on it
    python3 firmware_fft.py check                          # error vs float
    python3 firmware_fft.py run gdmt_init                  # a bench on it

Needs qemu-system-xtensaeb and the pinned image (docs/FIRMWARE.md).
"""
import argparse
import atexit
import contextlib
import json
import math
import random
import runpy
import struct
import os
import sys
import unittest

import dmt
import xtensa_probe as probe

PLAN = ((4, 128), (4, 32), (4, 8), (4, 2), (2, 1))
FULL_SCALE = 32767


def twiddles(data):
    """Forward 512-point twiddles: every second entry of the firmware table."""
    pairs = list(struct.iter_unpack(">hh", data[probe.TABLE:probe.TABLE+4096]))
    return [tuple(pair) for pair in pairs[::2]]


def schedule(data):
    """The 512-point radix schedule as stored in the image."""
    values = struct.unpack(">10h", data[probe.IFFT_TABLES[0]+4096:probe.IFFT_TABLES[0]+4116])
    return tuple(zip(values[::2], values[1::2]))


def quantize(x):
    """Block scale complex samples so the largest component is full scale."""
    peak = max((max(abs(v.real), abs(v.imag)) for v in x), default=0)
    if not math.isfinite(peak):
        raise ValueError("samples must be finite")
    if peak == 0:
        return [(0, 0)]*len(x), 0.
    scale = FULL_SCALE / peak
    return [(round(v.real*scale), round(v.imag*scale)) for v in x], scale


class FirmwareFFT:
    """A forward transform with dmt.fft's interface, computed by firmware code."""

    def __init__(self, data=None):
        if data is None:
            _, data = probe.fritz_component()
        if schedule(data) != PLAN:
            raise ValueError("unexpected 512-point schedule")
        probe.check_plan(dmt.N, PLAN)
        self.data, self.twiddles = data, twiddles(data)
        self.guest, self.calls = None, 0

    def start(self):
        # The plan stays in guest RAM. Each call writes only the samples.
        self.guest = probe.FFTGuest(self.data)
        self.guest.write(probe.STATE, struct.pack(">12i", dmt.N, 0, *sum(PLAN, ())))
        self.guest.write(probe.STATE+264, b"".join(struct.pack(">hh", *t) for t in self.twiddles))

    def close(self):
        if self.guest:
            self.guest.close()
            self.guest = None

    def fixed(self, samples):
        """16-bit firmware output, the forward DFT divided by 512."""
        if self.guest is None:
            self.start()
        try:
            self.guest.samples(probe.FIN, samples)
            self.guest.call(probe.KF_WORK, (probe.BASE+probe.STATE, probe.BASE+probe.FIN,
                                            probe.BASE+probe.FOUT, 1))
            out = self.guest.output(dmt.N)
        except BaseException:
            # A broken exchange leaves the debug channel out of step. Start afresh.
            self.close()
            raise
        self.calls += 1
        return out

    def __call__(self, x):
        if len(x) != dmt.N:
            raise ValueError(f"expected {dmt.N} samples")
        samples, scale = quantize([complex(v) for v in x])
        if not scale:
            return [0j]*dmt.N
        return [complex(*v) * dmt.N / scale for v in self.fixed(samples)]


def active():
    """Whether OPEN_ADSL_FFT selects the firmware transform."""
    return os.environ.get("OPEN_ADSL_FFT") == "firmware"


def needs_exact_transform(reason):
    """Skip a test under OPEN_ADSL_FFT=firmware. Use only for assertions an
    exact transform meets by construction (float-exact values, exact zeros,
    identical tables from separate noisy runs), and state which."""
    return unittest.skipIf(active(), f"assumes an exact transform: {reason}")


_shared = None


def shared():
    """One firmware transform per process, closed at exit."""
    global _shared
    if _shared is None:
        _shared = FirmwareFFT()
        atexit.register(_shared.close)
    return _shared


@contextlib.contextmanager
def installed(transform=None):
    """Route dmt.fft, and so synthesize and spectrum, through the firmware."""
    previous = dmt.use_backend(transform or shared())
    try:
        yield dmt.backend()
    finally:
        dmt.use_backend(previous)


def symbols(count, seed=1):
    """Bench-like symbols: loaded random 4-QAM to 32768-QAM, as transmitted."""
    rng = random.Random(seed)
    out = []
    for i in range(count):
        bits = 2 + i % 14
        side = 1 << (bits // 2)
        points = {k: complex(rng.randrange(side)*2 - side + 1, rng.randrange(side)*2 - side + 1)
                  for k in range(6, 256)}
        out.append(points)
    return out


def check(count=20):
    """Error of the firmware transform against the float one, both ways."""
    transform, float_fft = shared(), dmt.float_fft
    report = []
    for points in symbols(count):
        with installed(float_fft):
            reference = dmt.synthesize(points, 1.)
        with installed(transform):
            transmitted = dmt.synthesize(points, 1.)
        tx = 10*math.log10(sum(v*v for v in reference) /
                           sum((a-b)**2 for a, b in zip(reference, transmitted)))
        received = [2/dmt.N*z for z in transform(reference)]
        exact = [2/dmt.N*z for z in float_fft(reference)]
        rx = 10*math.log10(sum(abs(exact[k])**2 for k in points) /
                           sum(abs(received[k]-exact[k])**2 for k in points))
        report.append((tx, rx))
    return dict(symbols=count, calls=transform.calls,
                transmit_snr_db=[round(min(t for t, _ in report), 1),
                                 round(max(t for t, _ in report), 1)],
                receive_snr_db=[round(min(r for _, r in report), 1),
                                round(max(r for _, r in report), 1)])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="compare with the float transform")
    run = sub.add_parser("run", help="run a bench module with the firmware transform")
    run.add_argument("module")
    run.add_argument("args", nargs=argparse.REMAINDER)
    a = parser.parse_args(argv)
    try:
        if a.command == "check":
            print(json.dumps(check(), indent=2))
            return
        sys.argv = [a.module, *a.args]
        with installed() as transform:
            try:
                runpy.run_module(a.module, run_name="__main__", alter_sys=True)
            finally:
                print(f"firmware FFT calls: {transform.calls}", file=sys.stderr)
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"firmware FFT failed: {error}")


if __name__ == "__main__":
    main()
