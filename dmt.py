"""Shared 512-point DMT signal processing for the G.992.1 bench.

Both directions run on the 2.208 MS/s downstream clock. Upstream uses
the same grid with ideal interpolation. Annexes A and C use a 64-point
IDFT and 4-sample prefix at 8x. Annex B uses a 128-point IDFT and
8-sample prefix at 4x.
"""
import cmath
import math
import os

N = 512
CP = 32
SYMBOL = N + CP
WINDOW = CP // 2   # Receivers centre their DFT window in the cyclic prefix.

_BITS = N.bit_length() - 1
_REVERSE = [int(f"{n:0{_BITS}b}"[::-1], 2) for n in range(N)]
_TWIDDLES = [[cmath.exp(-2j * math.pi * j / size) for j in range(size // 2)]
             for size in (2 ** s for s in range(1, _BITS + 1))]


# Set OPEN_ADSL_FFT=firmware to compute every transform with the 7390 modem
# firmware's fixed-point FFT under QEMU (firmware_fft.py).
_backend = None


def use_backend(transform):
    """Replace fft with transform (None restores the float FFT). Returns the
    previous backend."""
    global _backend
    previous, _backend = _backend, transform
    return previous


def backend():
    return _backend


def fft(x):
    """Unnormalised forward DFT of N samples: X_k = sum x_n e^{-j2πkn/N}."""
    if _backend is None and os.environ.get("OPEN_ADSL_FFT") == "firmware":
        import firmware_fft
        use_backend(firmware_fft.shared())
    if _backend is not None:
        return _backend(x)
    return float_fft(x)


def float_fft(x):
    """The bench's own radix-2 floating-point FFT."""
    if len(x) != N:
        raise ValueError(f"expected {N} samples")
    a = [complex(x[r]) for r in _REVERSE]
    size = 2
    for twiddles in _TWIDDLES:
        half = size // 2
        for start in range(0, N, size):
            for j in range(half):
                lo, hi = start + j, start + j + half
                v = a[hi] * twiddles[j]
                a[hi] = a[lo] - v
                a[lo] += v
        size *= 2
    return a


def spectrum(samples):
    """Subcarrier coefficients scaled so a tone A·cos(2πkn/N + θ) reads A·e^{jθ}."""
    return [2 / N * z for z in fft(samples)]


def analyse(samples):
    """spectrum() with the exact float FFT whatever the backend: for
    instruments that measure a modem rather than belong to one."""
    return [2 / N * z for z in float_fft(samples)]


def synthesize(bins, scale):
    """Real IDFT of a {subcarrier: value} map with Hermitian symmetry (7-22)."""
    z = [0j] * N
    for k, value in bins.items():
        if not 0 < k < N // 2:
            raise ValueError("subcarrier outside 1..255")
        z[k] = complex(value).conjugate()
    return tuple(scale * v.real for v in fft(z))


def with_prefix(symbol):
    """7.12: prepend the last CP samples of the IDFT output."""
    if len(symbol) != N:
        raise ValueError(f"expected {N} samples")
    return tuple(symbol[N - CP:]) + tuple(symbol)


def rotation(k, offset):
    """Phase of subcarrier k for a window that starts `offset` samples late."""
    return cmath.exp(2j * math.pi * k * offset / N)


def dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))
