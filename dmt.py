"""Shared DMT signal processing for the bench.

The transforms work at any power-of-two size. Unless told otherwise they
use the default profile (phy.DEFAULT, G.992.1 Annex A): 512 points and a
32-sample prefix on the 2.208 MS/s downstream clock. Upstream uses the
same grid with ideal interpolation. Annexes A and C use a 64-point IDFT
and 4-sample prefix at 8x. Annex B uses a 128-point IDFT and 8-sample
prefix at 4x.
"""
from array import array
import cmath
import ctypes
from functools import lru_cache
import math
import random
import os
import sys

import phy

N = phy.DEFAULT.size
CP = phy.DEFAULT.prefix
SYMBOL = phy.DEFAULT.symbol
WINDOW = phy.DEFAULT.window


@lru_cache(maxsize=None)
def _plan(size):
    """Bit-reversal order and per-stage twiddles for a radix-2 transform."""
    if size < 2 or size & (size - 1):
        raise ValueError(f"expected a power-of-two length, got {size}")
    bits = size.bit_length() - 1
    reverse = [int(f"{n:0{bits}b}"[::-1], 2) for n in range(size)]
    twiddles = [[cmath.exp(-2j * math.pi * j / s) for j in range(s // 2)]
                for s in (2 ** b for b in range(1, bits + 1))]
    return reverse, twiddles


# Set OPEN_ADSL_FFT=firmware to compute every transform with the 7390 modem
# firmware's fixed-point FFT under QEMU (firmware_fft.py).
_backend = None


def use_backend(transform):
    """Replace fft with transform (None restores the float FFT). Returns the
    previous backend. A backend serves only the default size; other sizes
    use the float FFT."""
    global _backend
    previous, _backend = _backend, transform
    return previous


def backend():
    return _backend


def fft(x):
    """Unnormalised forward DFT: X_k = sum x_n e^{-j2πkn/len(x)}."""
    if len(x) != N:
        return float_fft(x)
    if _backend is None and os.environ.get("OPEN_ADSL_FFT") == "firmware":
        import firmware_fft
        use_backend(firmware_fft.shared())
    if _backend is not None:
        return _backend(x)
    return float_fft(x)


# Native kernels (native/, Rust): the same transforms, bit for bit, built with
#     cargo build --release --manifest-path native/Cargo.toml
# Set OPEN_ADSL_NATIVE=0 to use the Python code, or to a library path.
NATIVE_VERSION = 16
_native = None
_fused = 0                       # Rounding of complex products that matches CPython's.


def _library_path():
    name = {"darwin": "libopen_adsl_dsp.dylib", "win32": "open_adsl_dsp.dll"}.get(
        sys.platform, "libopen_adsl_dsp.so")
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "native", "target", "release", name)


def native():
    """The native kernel library, or None (not built, or disabled)."""
    global _native
    if _native is None:
        setting = os.environ.get("OPEN_ADSL_NATIVE", "")
        path = setting if setting not in ("", "0", "1") else _library_path()
        _native = False
        if setting != "0" and os.path.exists(path):
            lib = ctypes.CDLL(path)
            if lib.oa_version() == NATIVE_VERSION:
                p, i, n = ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t
                lib.oa_fft.argtypes = [n, p, i, p, p, i, p]
                # tools/ar7/native.py: the C62x core.
                lib.oa_c62x_run.argtypes = [p, p, ctypes.c_uint64, p, p, n, p]
                lib.oa_c62x_run.restype = ctypes.c_uint64
                for f in (lib.oa_spectrum, lib.oa_synthesize):
                    f.argtypes = [n, p, ctypes.c_double, p, p, i, p]
                # vdsl2_init.py: the line and the G.993.2 SOC symbols.
                lib.oa_add.argtypes = [n, p, p, p]
                lib.oa_fir.argtypes = [n, p, n, p, p]   # fir(), below.
                lib.oa_medley_symbol.argtypes = [n, n, n, p, ctypes.c_uint32, n, p, n, n, p, p,
                                                 ctypes.c_double, p, p, i, p]
                lib.oa_equalize.argtypes = [n, p, n, p, p, p, p, i, p]
                lib.oa_equalize.restype = ctypes.c_double
                lib.oa_read_medley.argtypes = [n, p, p, p, p, n, n, n, i]
                lib.oa_read_medley.restype = ctypes.c_uint32
                # trellis.py, rs.py, gdmt_data.crc8 and the G.992 lines' noise.
                lib.oa_trellis_decode.argtypes = [p, n, p, p, p, p, p]
                lib.oa_trellis_decode.restype = n
                lib.oa_trellis_encode.argtypes = [p, n, p, p, p, p, n, p]
                f = ctypes.c_double
                lib.oa_trellis_transmit.argtypes = [p, n, p, p, p, p, n, p, n, n, f, p, p, i, n, f, p, p, p, p]
                lib.oa_trellis_transmit.restype = i
                lib.oa_qam_map.argtypes = [p, n, p, p, p, p]
                lib.oa_qam_map.restype = None
                lib.oa_qam_unmap.argtypes = [p, n, p, p, p, n, p]
                lib.oa_qam_unmap.restype = i
                lib.oa_qam_receive.argtypes = [p, n, p, p, p, i, n, p, p, p, p, i, n, p]
                lib.oa_qam_receive.restype = i
                lib.oa_qam_observe.argtypes = [p, n, p, p, p, i, n, p, p, p, n, p, p, p, n, p]
                lib.oa_qam_observe.restype = ctypes.c_double
                lib.oa_qam_transmit.argtypes = [p, n, n, ctypes.c_double, p, p, i, n,
                                               p, p, p, p, p, p, n, p, p, p]
                lib.oa_qam_transmit.restype = None
                lib.oa_rs_encode.argtypes = [n, p, n, p, p]
                lib.oa_rs_decode.argtypes = [n, p, n, p]
                lib.oa_rs_decode.restype = i
                lib.oa_crc8.argtypes = [n, p]
                lib.oa_crc8.restype = ctypes.c_uint32
                lib.oa_clocked_samples.argtypes = [n, n, n, ctypes.c_double, ctypes.c_double,
                                                   ctypes.c_double, p, p, p, n, n, p, p]
                lib.oa_gauss_add.argtypes = [n, p, ctypes.c_double, ctypes.c_double, p, p, p]
                lib.oa_scramble.argtypes = [n, p, p, ctypes.c_uint32, i]
                lib.oa_scramble.restype = ctypes.c_uint32
                lib.oa_vdsl_interleave.argtypes = [n, p, p, p, n, n, n]
                lib.oa_vdsl_interleave.restype = None
                lib.oa_vdsl_deinterleave.argtypes = [n, p, p, p, n, n, n, n]
                lib.oa_vdsl_deinterleave.restype = n
                lib.oa_gdmt_deinterleave.argtypes = [n, p, i, n, n, n, n, p, p, p, p, n, p, p]
                lib.oa_gdmt_deinterleave.restype = n
                lib.oa_gdmt_interleave.argtypes = [p, n, n, n, n, p, n, p, p]
                lib.oa_gdmt_interleave.restype = n
                lib.oa_aal5_crc32.argtypes = [n, p]
                lib.oa_aal5_crc32.restype = ctypes.c_uint32
                _native = _calibrate(lib)
    return _native or None


def _calibrate(lib):
    """Pick the complex-product rounding that reproduces python_fft exactly
    (CPython may or may not use fused multiply-adds); False if neither does."""
    global _fused
    x = [math.sin(1.7 * n * n + 0.3) for n in range(256)]
    expect = [(v.real, v.imag) for v in python_fft(x)]
    rev, tw = _native_plan(len(x))
    buf = array("d", x)
    for fused in (1, 0):
        out = array("d", bytes(16 * len(x)))
        lib.oa_fft(len(x), _addr(buf), 0, _addr(rev), _addr(tw), fused, _addr(out))
        if list(zip(out[0::2], out[1::2])) == expect:
            _fused = fused
            return lib
    return False


def native_fused():
    """The complex-product rounding flag the native kernels must be given."""
    return _fused


def native_plan(size):
    """The bit-reversal and twiddle buffers native kernels take for `size`."""
    return _native_plan(size)


def address(buf):
    """An array's buffer address, for native kernels."""
    return buf.buffer_info()[0]


def gauss_add(rng, samples, gain, sigma):
    """[gain * x + rng.gauss(0, sigma) for x in samples], natively when the
    library reproduces this Python's random.gauss (None otherwise)."""
    lib = native()
    if lib is None or type(rng) is not random.Random or not _gauss_matches(lib):
        return None
    version, state, pending = rng.getstate()
    words = array("I", state)
    nxt = array("d", (math.nan if pending is None else pending,))
    x = samples if isinstance(samples, array) else array("d", samples)
    out = array("d", bytes(8 * len(x)))
    lib.oa_gauss_add(len(x), _addr(x), gain, sigma, _addr(words), _addr(nxt), _addr(out))
    rng.setstate((version, tuple(words), None if math.isnan(nxt[0]) else nxt[0]))
    return out


def fir(before, samples, taps):
    """Filter `samples`; `before` holds the len(taps) - 1 samples ahead of them."""
    if len(before) != len(taps) - 1:
        raise ValueError("need one sample of history for every tap but the first")
    lib = native()
    if lib is None:
        return python_fir(before, samples, taps)
    x, h = array("d", before), array("d", taps)
    x.extend(samples)
    out = array("d", bytes(8 * len(samples)))
    lib.oa_fir(len(samples), _addr(x), len(h), _addr(h), _addr(out))
    return out


def python_fir(before, samples, taps):
    """fir in Python: the reference for the native kernel."""
    x, first = [*before, *samples], len(taps) - 1
    out = array("d", bytes(8 * len(samples)))
    for i in range(len(out)):
        total = 0.0
        for j, h in enumerate(taps):
            total += h * x[first + i - j]
        out[i] = total
    return out


_gauss_checked = {}


def _gauss_matches(lib):
    ok = _gauss_checked.get(id(lib))
    if ok is None:
        a, b = random.Random(7), random.Random(7)
        x = [0.0] * 20001                       # Enough draws to catch ulp drift.
        expect = [1.5 * v + a.gauss(0, 0.01) for v in x]
        version, state, _ = b.getstate()
        words, nxt = array("I", state), array("d", (math.nan,))
        out = array("d", bytes(8 * len(x)))
        xs = array("d", x)
        lib.oa_gauss_add(len(x), _addr(xs), 1.5, 0.01, _addr(words), _addr(nxt), _addr(out))
        ok = _gauss_checked[id(lib)] = list(out) == expect and tuple(words) == a.getstate()[1] \
            and (None if math.isnan(nxt[0]) else nxt[0]) == a.getstate()[2]
    return ok


def use_native(enabled):
    """Turn the native kernels on (if built) or off. Returns the previous state."""
    global _native
    previous = native() is not None
    _native = None if enabled else False
    return previous


@lru_cache(maxsize=None)
def _native_plan(size):
    """_plan() as flat buffers: bit-reversal indices and interleaved twiddles."""
    reverse, stages = _plan(size)
    tw = array("d")
    for twiddles in stages:
        for w in twiddles:
            tw.extend((w.real, w.imag))
    return array("I", reverse), tw


def _addr(buf):
    return buf.buffer_info()[0]


def _as_reals(x):
    if isinstance(x, array) and x.typecode == "d":
        return x
    try:
        return array("d", x)
    except TypeError:
        return None


def _complex_list(out):
    return list(map(complex, out[0::2], out[1::2]))


def float_fft(x):
    """The bench's own radix-2 floating-point FFT, any power-of-two length:
    native when built, else Python, with identical results."""
    lib = native()
    if lib is None:
        return python_fft(x)
    n = len(x)
    rev, tw = _native_plan(n)
    reals = _as_reals(x)
    if reals is None:
        buf = array("d")
        for v in x:
            v = complex(v)
            buf.extend((v.real, v.imag))
    else:
        buf = reals
    out = array("d", bytes(16 * n))
    lib.oa_fft(n, _addr(buf), reals is None, _addr(rev), _addr(tw), _fused, _addr(out))
    return _complex_list(out)


def python_fft(x):
    """float_fft in Python: the reference for the native kernel."""
    n = len(x)
    reverse, stages = _plan(n)
    a = [complex(x[r]) for r in reverse]
    size = 2
    for twiddles in stages:
        half = size // 2
        for start in range(0, n, size):
            for j in range(half):
                lo, hi = start + j, start + j + half
                v = a[hi] * twiddles[j]
                a[hi] = a[lo] - v
                a[lo] += v
        size *= 2
    return a


def spectrum(samples):
    """Subcarrier coefficients scaled so a tone A·cos(2πkn/N + θ) reads A·e^{jθ}."""
    n = len(samples)
    lib = native_float_fft(n)
    if lib is not None:
        reals = _as_reals(samples)
        if reals is not None:
            rev, tw = _native_plan(n)
            out = array("d", bytes(16 * n))
            lib.oa_spectrum(n, _addr(reals), 2 / n, _addr(rev), _addr(tw), _fused, _addr(out))
            return _complex_list(out)
    return [2 / n * z for z in fft(samples)]


class _Bins:
    """spectrum()'s coefficients, each converted to complex only when read."""

    def __init__(self, out):
        self._out = out

    def __len__(self):
        return len(self._out) // 2

    def __getitem__(self, k):
        if k < 0:
            k += len(self)
        return complex(self._out[2 * k], self._out[2 * k + 1])


def spectrum_at(samples):
    """spectrum() for callers that index a few subcarriers: the same values,
    without building the whole complex list."""
    n = len(samples)
    lib = native_float_fft(n)
    reals = _as_reals(samples) if lib is not None else None
    if reals is None:
        return spectrum(samples)
    rev, tw = _native_plan(n)
    out = array("d", bytes(16 * n))
    lib.oa_spectrum(n, _addr(reals), 2 / n, _addr(rev), _addr(tw), _fused, _addr(out))
    return _Bins(out)


def native_float_fft(size):
    """Native float DMT kernels, unless the selected FFT is firmware."""
    return native() if size != N or _uses_float_fft() else None


def _uses_float_fft():
    """Whether fft() at the default size is the float FFT (no firmware backend)."""
    return _backend is None and os.environ.get("OPEN_ADSL_FFT") != "firmware"


def analyse(samples):
    """spectrum() with the exact float FFT whatever the backend: for
    instruments that measure a modem rather than belong to one."""
    return [2 / len(samples) * z for z in float_fft(samples)]


def synthesize(bins, scale, size=N):
    """Real IDFT of a {subcarrier: value} map with Hermitian symmetry (7-22)."""
    lib = native_float_fft(size)
    if lib is not None:
        buf = array("d", bytes(16 * size))
        for k, value in bins.items():
            if not 0 < k < size // 2:
                raise ValueError(f"subcarrier outside 1..{size // 2 - 1}")
            value = complex(value).conjugate()
            buf[2 * k], buf[2 * k + 1] = value.real, value.imag
        rev, tw = _native_plan(size)
        out = array("d", bytes(8 * size))
        lib.oa_synthesize(size, _addr(buf), scale, _addr(rev), _addr(tw), _fused, _addr(out))
        return tuple(out)
    z = [0j] * size
    for k, value in bins.items():
        if not 0 < k < size // 2:
            raise ValueError(f"subcarrier outside 1..{size // 2 - 1}")
        z[k] = complex(value).conjugate()
    return tuple(scale * v.real for v in fft(z))


def with_prefix(symbol, profile=phy.DEFAULT):
    """7.12: prepend the last `profile.prefix` samples of the IDFT output."""
    size, prefix = profile.size, profile.prefix
    if len(symbol) != size:
        raise ValueError(f"expected {size} samples")
    return tuple(symbol[size - prefix:]) + tuple(symbol)


def rotation(k, offset, size=N):
    """Phase of subcarrier k for a window that starts `offset` samples late."""
    return cmath.exp(2j * math.pi * k * offset / size)


def dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))
