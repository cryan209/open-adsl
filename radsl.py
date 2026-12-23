"""T1.TR.59 single-carrier RADSL packet experiment: PMD and RS primitives.

Fixed profile, framer absent, 256-CAP without trellis. See docs/xdsl/radsl-packets.md
for local conventions, notably coefficient scaling, checksum and burst alignment.
"""
import math
import struct

import hdsl_cap
import rs

N, K, D = 68, 64, 4
STEP = math.sqrt(170)
A = complex(7, 7)/STEP
TAPS = 16


def _scale(word, inverse=False):
    # Evaluate C(alpha*x) at the ordinary G.dmt roots to check C at alpha^1..4.
    direction = -1 if inverse else 1
    return bytes(rs.mul(b, rs.EXP[(direction*(N-1-i)) % 255]) for i, b in enumerate(word))


def codeword(payload):
    """§5.3.1.2.1: first byte highest degree, first generator root alpha^1."""
    if len(payload) != K:
        raise ValueError('expected 64 message bytes')
    data = _scale(payload)
    return _scale(data + rs.encode(data, N-K), True)


def correct(word):
    if len(word) != N:
        raise ValueError('expected 68 coded bytes')
    data, errors = rs.decode(_scale(word), N-K)
    return _scale(data, True), errors


def _words(blocks):
    # §5.3.1.3.1. End parity at rows 68, 17, 34, 51 (one-based).
    # Start each column with its first whole word; inactive edge slots are fill.
    for block in range(blocks):
        for j in range(D):
            start = D*(block*N+j*(N//D))+j
            yield range(start, start+D*N, D)


def protect(data):
    if not data or len(data) % (K*D):
        raise ValueError('expected whole blocks of 256 bytes')
    words = list(_words(len(data)//(K*D)))
    wire = bytearray(words[-1][-1]+1)
    for index, byte in zip(sorted(i for w in words for i in w[:K]), data):
        wire[index] = byte
    for w in words:
        wire[w[0]:w.stop:D] = codeword(bytes(wire[i] for i in w[:K]))
    return bytes(wire)


def recover(wire, *, repair=True):
    """Remove parity and fill, optionally bypassing error correction for a control."""
    blocks, extra = divmod(len(wire)-(D-1)*(N//D)*D, N*D)
    if blocks < 1 or extra:
        raise ValueError('incomplete interleaved burst')
    payload = []
    corrected = failures = 0
    for w in _words(blocks):
        word = wire[w[0]:w.stop:D]
        try:
            data, count = correct(word) if repair else (word[:K], 0)
            corrected += count
        except rs.DecodeFailure:
            failures += 1
            data = word[:K]
        payload.extend(zip(w[:K], data))
    return bytes(b for _, b in sorted(payload)), corrected, failures


def scramble(data, *, upstream=False):
    """Locked register, Figure 10; bench seed 1, low bit first."""
    stream = hdsl_cap.locked(((b >> i) & 1 for b in data for i in range(8)),
                             'NTU' if upstream else 'LTU')
    return bytes(sum(next(stream) << i for i in range(8)) for _ in data)


def _axis(label):
    g = label & 7
    return 1+2*(g ^ (g >> 1) ^ (g >> 2))


# Figure 67, 256 points; mean energy normalized to one.
POINTS = tuple(complex((-1 if b & 64 else 1)*_axis(b),
                       (-1 if b & 128 else 1)*_axis(b >> 3))/STEP for b in range(256))


def decide(z):
    def gray(v):
        i = min(7, int(abs(v)*STEP/2))
        return i ^ (i >> 1)
    return gray(z.real) | gray(z.imag) << 3 | (z.real < 0) << 6 | (z.imag < 0) << 7


def wrap(z):
    """Square modulo region, nominal spacing two in each dimension."""
    def axis(x):
        return ((x*STEP+16) % 32-16)/STEP
    return complex(axis(z.real), axis(z.imag))


def precode(points, taps):
    """Figure 18. Feedback is from actual modulo-reduced transmitted symbols."""
    history = [0j]*len(taps)
    for point in points:
        x = wrap(point-sum(p*z for p, z in zip(taps, history)))
        history = [x]+history[:-1]
        yield x


# §5.4.2.1.5.4.5–18. Request/capability: uncoded 256 both ways,
# short/default RS, 4-row depth, 68-byte words, class 1 ATM, no framer.
EXTENSION = (128, 128, 128, 128, 0, 0, 0, 0, 0x129, 0x129, D, D,
             0, 0, 0, 0, 0, 0x800, 0x4444, 0)
PREAMBLE = (A, A, -A, -A)*32 + (-A, -A)
Q = 4096


def coefficient_frame(taps):
    """Figure 62 subset. Signed Q12, MSB first, zero-sum 16-bit words."""
    if len(taps) != TAPS:
        raise ValueError('expected 16 downstream feedback coefficients')
    fields = [round(t.real*Q) for t in taps]+[round(t.imag*Q) for t in taps]
    if any(not -32768 <= v <= 32767 for v in fields):
        raise ValueError('feedback coefficient out of range')
    words = [TAPS]+[v & 65535 for v in fields]+list(EXTENSION)
    words.insert(0, (1+2*len(words)) << 8)  # bytes after size, excluding checksum
    words.append(-sum(words) & 65535)
    return struct.pack(f'>{len(words)}H', *words)


def coefficients(raw):
    if len(raw) != 2*(3+2*TAPS+len(EXTENSION)):
        raise ValueError('coefficient length')
    words = struct.unpack(f'>{len(raw)//2}H', raw)
    if sum(words) & 65535:
        raise ValueError('coefficient checksum')
    if words[:2] != ((len(raw)-3) << 8, TAPS) or words[2+2*TAPS:-1] != EXTENSION:
        raise ValueError('unsupported coefficient profile')
    values = struct.unpack_from(f'>{2*TAPS}h', raw, 4)
    return tuple(complex(x, y)/Q for x, y in zip(values[:TAPS], values[TAPS:]))


def exchange_points(raw):
    return list(PREAMBLE)+[A if b & (128 >> i) else -A for b in raw for i in range(8)]


def exchange_bytes(points):
    signs = [(z.real+z.imag) > 0 for z in points]
    start = len(PREAMBLE)
    if signs[:start] != [z.real > 0 for z in PREAMBLE] or (len(signs)-start) % 8:
        raise ValueError('coefficient synchronization')
    return bytes(sum(signs[i+j] << (7-j) for j in range(8)) for i in range(start, len(signs), 8))
