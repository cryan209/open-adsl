"""Shared 512-point DMT signal processing for the G.992.1 bench.

Both directions run on the 2.208 MS/s downstream clock. Upstream signals use
only subcarriers 1-31 of the same grid, which equals the 64-point IDFT of
A.2.1 followed by ideal 8x interpolation. The 32-sample cyclic prefix (7.12)
is likewise 8x the upstream 4-sample prefix (A.2.3).
"""
import cmath
import math

N = 512
CP = 32
SYMBOL = N + CP
WINDOW = CP // 2   # Receivers centre their DFT window in the cyclic prefix.

_BITS = N.bit_length() - 1
_REVERSE = [int(f"{n:0{_BITS}b}"[::-1], 2) for n in range(N)]
_TWIDDLES = [[cmath.exp(-2j * math.pi * j / size) for j in range(size // 2)]
             for size in (2 ** s for s in range(1, _BITS + 1))]


def fft(x):
    """Unnormalised forward DFT of N samples: X_k = sum x_n e^{-j2πkn/N}."""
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
