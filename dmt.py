"""Shared DMT signal processing for the bench.

The transforms work at any power-of-two size. Unless told otherwise they
use the default profile (phy.DEFAULT, G.992.1 Annex A): 512 points and a
32-sample prefix on the 2.208 MS/s downstream clock. Upstream uses the
same grid with ideal interpolation. Annexes A and C use a 64-point IDFT
and 4-sample prefix at 8x. Annex B uses a 128-point IDFT and 8-sample
prefix at 4x.
"""
import cmath
from functools import lru_cache
import math
import os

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


def float_fft(x):
    """The bench's own radix-2 floating-point FFT, any power-of-two length."""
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
    return [2 / len(samples) * z for z in fft(samples)]


def analyse(samples):
    """spectrum() with the exact float FFT whatever the backend: for
    instruments that measure a modem rather than belong to one."""
    return [2 / len(samples) * z for z in float_fft(samples)]


def synthesize(bins, scale, size=N):
    """Real IDFT of a {subcarrier: value} map with Hermitian symmetry (7-22)."""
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
