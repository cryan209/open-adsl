"""Reed-Solomon code of G.992.1 §7.6.1 over GF(256).

GF(256) uses the primitive polynomial x^8 + x^4 + x^3 + x^2 + 1, a data byte
(d7..d0) is the element d7·α^7 + ... + d0, and the generator polynomial is
G(D) = Π_{i=0}^{R-1} (D + α^i). The first byte of a codeword is the highest
order coefficient, so a codeword is m0..m(K-1) followed by c0..c(R-1).
"""
import ctypes
from functools import lru_cache

import dmt

PRIMITIVE = 0x11D

EXP = [0] * 512
LOG = [0] * 256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= PRIMITIVE
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]


def mul(a, b):
    return EXP[LOG[a] + LOG[b]] if a and b else 0


def div(a, b):
    if not b:
        raise ZeroDivisionError("GF(256) division by zero")
    return EXP[LOG[a] - LOG[b] + 255] if a else 0


@lru_cache(maxsize=None)
def generator(r):
    """Coefficients of G(D), highest order first (leading 1)."""
    g = [1]
    for i in range(r):
        root = EXP[i]
        g = [a ^ mul(b, root) for a, b in zip(g + [0], [0] + g)]
    return tuple(g)


@lru_cache(maxsize=None)
def _generator_bytes(r):
    return bytes(generator(r))


def encode(message, r):
    """Return the R check bytes: C(D) = M(D)·D^R mod G(D) (7-16)."""
    if len(message) + r > 255:
        raise ValueError("codeword longer than 255 bytes")
    if r == 0:
        return b""
    lib = dmt.native()
    if lib is not None:
        out = ctypes.create_string_buffer(r)
        lib.oa_rs_encode(len(message), bytes(message), r, _generator_bytes(r), out)
        return out.raw
    g = generator(r)
    remainder = [0] * r
    for byte in message:
        feedback = byte ^ remainder[0]
        remainder = remainder[1:] + [0]
        if feedback:
            log_f = LOG[feedback]
            for j in range(r):
                if g[j + 1]:
                    remainder[j] ^= EXP[log_f + LOG[g[j + 1]]]
    return bytes(remainder)


class DecodeFailure(ValueError):
    """More errors than the code can correct were detected."""


_DECODE_FAILURES = (
    "too many errors",
    "error locations outside the codeword",
    "degenerate error locator",
    "correction did not clear the syndromes",
)


def decode(codeword, r):
    """Correct up to r//2 byte errors. Returns (message bytes, corrections)."""
    n = len(codeword)
    if r == 0:
        return bytes(codeword), 0
    if not 0 < r <= n <= 255:
        raise ValueError("expected 0 < check bytes <= codeword length <= 255")
    lib = dmt.native()
    if lib is not None:
        word = bytes(codeword)
        out = ctypes.create_string_buffer(n - r)
        errors = lib.oa_rs_decode(n, word, r, out)
        if errors < 0:
            raise DecodeFailure(_DECODE_FAILURES[-errors - 1])
        return (out.raw if errors else word[:n - r]), errors

    # Syndromes S_j = C(α^j), j = 0..R-1; position p from the end has degree p.
    word = list(codeword)
    syndromes = []
    for j in range(r):
        s = 0
        for byte in word:
            s = mul(s, EXP[j]) ^ byte
        syndromes.append(s)
    if not any(syndromes):
        return bytes(word[:n - r]), 0

    # Berlekamp-Massey: error locator Λ(x), lowest order first.
    locator, previous = [1], [1]
    length, shift, last = 0, 1, 1
    for k in range(r):
        delta = syndromes[k]
        for i in range(1, length + 1):
            if i < len(locator):
                delta ^= mul(locator[i], syndromes[k - i])
        if delta == 0:
            shift += 1
            continue
        scale = div(delta, last)
        update = [0] * shift + [mul(scale, c) for c in previous]
        new = [a ^ b for a, b in zip(locator + [0] * (len(update) - len(locator)),
                                     update + [0] * (len(locator) - len(update)))]
        if 2 * length <= k:
            previous, length, last, shift = locator, k + 1 - length, delta, 1
        else:
            shift += 1
        locator = new
    while locator and locator[-1] == 0:
        locator.pop()
    errors = len(locator) - 1
    if errors > r // 2 or errors != length:
        raise DecodeFailure("too many errors")

    # Chien search over the n positions; position p (degree) has X = α^p.
    positions = []
    for p in range(n):
        x_inv = EXP[(255 - p) % 255]
        value = 0
        for coefficient in reversed(locator):
            value = mul(value, x_inv) ^ coefficient
        if value == 0:
            positions.append(p)
    if len(positions) != errors:
        raise DecodeFailure("error locations outside the codeword")

    # Forney with first consecutive root α^0: e = X·Ω(X^-1)/Λ'(X^-1).
    omega = [0] * r
    for i, s in enumerate(syndromes):
        for j, l in enumerate(locator):
            if i + j < r:
                omega[i + j] ^= mul(s, l)
    for p in positions:
        x = EXP[p]
        x_inv = EXP[(255 - p) % 255]
        numerator = 0
        for coefficient in reversed(omega):
            numerator = mul(numerator, x_inv) ^ coefficient
        denominator = 0
        for i in range(1, len(locator), 2):    # Formal derivative: odd terms.
            denominator ^= mul(locator[i], EXP[(LOG[x_inv] * (i - 1)) % 255])
        if denominator == 0:
            raise DecodeFailure("degenerate error locator")
        word[n - 1 - p] ^= mul(x, div(numerator, denominator))
    for j in range(r):
        s = 0
        for byte in word:
            s = mul(s, EXP[j]) ^ byte
        if s:
            raise DecodeFailure("correction did not clear the syndromes")
    return bytes(word[:n - r]), errors
