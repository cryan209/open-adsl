"""G.992.1 SHOWTIME data path for single-latency interleaved transport.

Transmitter (7.4-7.11): mux data frame with the merged sync byte (7.4.3.2),
superframe CRC-8 (7.4.1.5), scrambler (7.5), Reed-Solomon (7.6.1),
convolutional interleaver (7.6.3), tone ordering (7.7), constellation
encoder without trellis (7.8.4, 7.9) and gain scaling (7.10). The receiver
inverts each step. The upstream path (8.4-8.10) uses the same algorithms.
"""
from array import array
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import math

import dmt
import rs

FRAMES = 68                 # Data frames per superframe (7.4.1.1).
NO_SYNC_ACTION = 0b00001100  # Table 7-3/7-4: sc5,sc4 = 00, sc3,sc2 = 11, sc0 = 0.
AOC_IDLE = 0x00
INDICATORS_IDLE = 0xFF      # Indicator bits are active low (Table 7-2).
CRC8_POLY = 0x1D            # G(D) = D^8 + D^4 + D^3 + D^2 + 1 (7-13).


# --- Constellation encoder (7.8.4) ------------------------------------------

_TOP_BITS = {  # Table 7-12: v(b-1)..v(b-5) -> (Xc Xc-1, Yc Yc-1)
    0b00000: (0b00, 0b00), 0b00001: (0b00, 0b00), 0b00010: (0b00, 0b00), 0b00011: (0b00, 0b00),
    0b00100: (0b00, 0b11), 0b00101: (0b00, 0b11), 0b00110: (0b00, 0b11), 0b00111: (0b00, 0b11),
    0b01000: (0b11, 0b00), 0b01001: (0b11, 0b00), 0b01010: (0b11, 0b00), 0b01011: (0b11, 0b00),
    0b01100: (0b11, 0b11), 0b01101: (0b11, 0b11), 0b01110: (0b11, 0b11), 0b01111: (0b11, 0b11),
    0b10000: (0b01, 0b00), 0b10001: (0b01, 0b00), 0b10010: (0b10, 0b00), 0b10011: (0b10, 0b00),
    0b10100: (0b00, 0b01), 0b10101: (0b00, 0b10), 0b10110: (0b00, 0b01), 0b10111: (0b00, 0b10),
    0b11000: (0b11, 0b01), 0b11001: (0b11, 0b10), 0b11010: (0b11, 0b01), 0b11011: (0b11, 0b10),
    0b11100: (0b01, 0b11), 0b11101: (0b01, 0b11), 0b11110: (0b10, 0b11), 0b11111: (0b10, 0b11),
}
_B3 = {0: (1, 1), 1: (1, -1), 2: (-1, 1), 3: (-1, -1),   # Figure 7-19.
       4: (-3, 1), 5: (1, 3), 6: (-1, -3), 7: (3, -1)}


def _signed(bits):
    """Two's complement value of a bit list, most significant bit first."""
    value = 0
    for bit in bits:
        value = value << 1 | bit
    return value - (1 << len(bits)) if bits[0] else value


def point(label, b):
    """Odd-integer (X, Y) for a b-bit label {v(b-1)..v0}.

    b = 1 is VDSL2's (G.993.2 10.3.3.2.2.1): label v0 takes the 4-QAM point
    labelled v0v0, the labelling G.993.2 uses when trellis pairs two such
    subcarriers. G.992.3 Figure 8-15 uses the same two points without
    trellis. G.992.1 tables never load one bit.
    """
    if b == 1 and label in (0, 1):
        return point(label * 3, 2)
    if not 2 <= b <= 15 or not 0 <= label < 1 << b:
        raise ValueError("label outside a 1..15-bit constellation")
    v = [(label >> i) & 1 for i in range(b)]
    if b % 2 == 0:
        x = [v[i] for i in range(b - 1, 0, -2)] + [1]       # v(b-1), v(b-3), ..., v1, 1
        y = [v[i] for i in range(b - 2, -1, -2)] + [1]      # v(b-2), v(b-4), ..., v0, 1
        return _signed(x), _signed(y)
    if b == 3:
        return _B3[label]
    top = label >> (b - 5)
    xc, yc = _TOP_BITS[top]
    x = [xc >> 1, xc & 1] + [v[i] for i in range(b - 4, 0, -2)] + [1]
    y = [yc >> 1, yc & 1] + [v[i] for i in range(b - 5, -1, -2)] + [1]
    return _signed(x), _signed(y)


@lru_cache(maxsize=None)
def constellation(b):
    """Label -> point map, its inverse, and the RMS scale to unit 4-QAM power."""
    points = {label: point(label, b) for label in range(1 << b)}
    inverse = {p: label for label, p in points.items()}
    if len(inverse) != len(points):
        raise AssertionError(f"{b}-bit constellation labels collide")
    energy = sum(x * x + y * y for x, y in points.values()) / len(points)
    limit = max(max(abs(x), abs(y)) for x, y in points.values())
    return points, inverse, math.sqrt(2 / energy), limit


def modulate(label, b):
    """Constellation point scaled to the MEDLEY 4-QAM power (|X+jY|^2 = 2)."""
    points, _, scale, _ = constellation(b)
    x, y = points[label]
    return complex(x, y) * scale


def demodulate(z, b):
    """Nearest label for a received point in the same scaling."""
    _, inverse, scale, limit = constellation(b)
    u, w = z.real / scale, z.imag / scale

    def odd(v):
        return max(-limit, min(limit, 2 * math.floor(v / 2) + 1))
    x0, y0 = odd(u), odd(w)
    best = None
    for dx in (0, -2, 2, -4, 4):
        for dy in (0, -2, 2, -4, 4):
            p = (x0 + dx, y0 + dy)
            if p in inverse:
                d = (p[0] - u) ** 2 + (p[1] - w) ** 2
                if best is None or d < best[0]:
                    best = (d, inverse[p])
    if best is None:
        # Far outside a cross constellation (an impulse): decide the
        # nearest point of the whole set, as any slicer would.
        p = min(inverse, key=lambda q: (q[0] - u) ** 2 + (q[1] - w) ** 2)
        return inverse[p]
    return best[1]


# Shared tables for the Rust uncoded and trellis kernels.
class _Constellations(ctypes.Structure):
    _fields_ = [(name, ctypes.c_void_p) for name in
                ("points", "points_at", "scale", "limit", "grid", "grid_at")]


@lru_cache(maxsize=1)
def _native_tables():
    points, points_at, grid, grid_at = array("h"), array("I"), array("i"), array("I")
    scale, limit = array("d", [1.0] * 16), array("i", [0] * 16)
    for b in range(16):
        points_at.append(len(points) // 2)
        grid_at.append(len(grid))
        if b < 1:
            continue
        labels, inverse, scale[b], limit[b] = constellation(b)
        for label in range(1 << b):
            points.extend(labels[label])
        w = 2 * limit[b] + 1
        cells = array("i", [-1]) * (w * w)
        for (x, y), label in inverse.items():
            cells[(y + limit[b]) * w + x + limit[b]] = label
        grid.extend(cells)
    keep = (points, points_at, scale, limit, grid, grid_at)
    return _Constellations(*map(dmt.address, keep)), keep


def _constellations():
    return ctypes.byref(_native_tables()[0])


# --- Tone ordering (7.7) ----------------------------------------------------

def tone_order(bits):
    """Tones in extraction order: by bit count, then by tone index (7.7).

    `bits` maps tone -> b. Tones carrying no bits are left out.
    """
    return [k for b in range(16) for k in sorted(t for t, n in bits.items() if n == b) if b]


def map_frame(frame, table):
    """Split a constellation-encoder input frame across the ordered tones.

    `table` is the B&G table (tuple of Entry, tone i at index i-1). Bits are
    taken least significant first; the first bit extracted is v0 (7.9.1).
    Returns {tone: complex point including g_i}.
    """
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    total = sum(bits.values())
    if total != 8 * len(frame):
        raise ValueError(f"frame has {8 * len(frame)} bits, table carries {total}")
    return map_bits(int.from_bytes(frame, "little"), table)


def loaded_order(bits, order=None):
    """Loaded tones in mapping order: G.992.1 §7.7, or a G.992.3 tone
    ordering table (8.6.1) whose zero-bit entries are skipped."""
    if order is None:
        return tone_order(bits)
    return [k for k in order if bits.get(k)]


_uncoded_plans = {}


def _uncoded_plan(table, order):
    # Immutable tables and orderings are reused for every symbol. Keep the
    # original objects alive so an id cannot alias a different configuration.
    key = id(table), id(order)
    cacheable = isinstance(table, tuple) and (order is None or isinstance(order, tuple))
    if cacheable and key in _uncoded_plans:
        return _uncoded_plans[key][2]
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    tones = loaded_order(bits, order)
    widths = [bits[k] for k in tones]
    gains = array("d", (table[k - 1].gain for k in tones))
    packed = array("B", widths) if all(1 <= b <= 15 for b in widths) else None
    plan = tones, packed, gains, sum(bits.values()), (sum(widths) + 7) // 8, 0 not in gains
    if cacheable:
        if len(_uncoded_plans) >= 128:
            _uncoded_plans.clear()
        _uncoded_plans[key] = table, order, plan
    return plan


def map_bits(stream, table, order=None):
    """Map an integer in extraction order, including non-octet Annex C bitmaps."""
    lib = dmt.native()
    if (lib is not None and isinstance(table, (tuple, list))
            and (order is None or isinstance(order, (tuple, list)))):
        tones, widths, gains, capacity, size, _ = _uncoded_plan(table, order)
        if stream < 0 or stream.bit_length() > capacity:
            raise ValueError("symbol exceeds bitmap capacity")
        if not tones:
            return {}
        if widths is not None:
            data = stream.to_bytes(max(size, (stream.bit_length() + 7) // 8), "little")
            out = array("d", [0.0]) * (2 * len(tones))
            a = dmt.address
            lib.oa_qam_map(_constellations(), len(tones), a(widths), a(gains), data, a(out))
            return {k: complex(out[2*i], out[2*i + 1]) for i, k in enumerate(tones)}
    return _python_map_bits(stream, table, order)


def _python_map_bits(stream, table, order):
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    if stream < 0 or stream.bit_length() > sum(bits.values()):
        raise ValueError("symbol exceeds bitmap capacity")
    out = {}
    for k in loaded_order(bits, order):
        b = bits[k]
        label = stream & ((1 << b) - 1)
        stream >>= b
        out[k] = modulate(label, b) * table[k - 1].gain / 512
    return out


def unmap_frame(points, table):
    """Inverse of map_frame for equalized received points."""
    total = sum(e.bits for e in table)
    if total % 8:
        raise ValueError("bitmap does not carry whole bytes")
    return unmap_bits(points, table).to_bytes(total // 8, "little")


def unmap_bits(points, table, order=None):
    """Recover an integer with the first transmitted bit at bit zero."""
    lib = dmt.native()
    if (lib is not None and isinstance(table, (tuple, list))
            and (order is None or isinstance(order, (tuple, list)))):
        tones, widths, gains, _, size, nonzero = _uncoded_plan(table, order)
        if not tones:
            return 0
        if widths is not None and nonzero:
            z = array("d")
            for k in tones:
                v = points[k]
                z.extend((v.real, v.imag))
            out = ctypes.create_string_buffer(size)
            a = dmt.address
            if lib.oa_qam_unmap(_constellations(), len(tones), a(widths), a(gains), a(z), size, out):
                return int.from_bytes(out.raw, "little")
    return _python_unmap_bits(points, table, order)


def _python_unmap_bits(points, table, order):
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    stream, shift = 0, 0
    for k in loaded_order(bits, order):
        b = bits[k]
        gain = table[k - 1].gain / 512
        stream |= demodulate(points[k] / gain, b) << shift
        shift += b
    return stream


class QamWindowTransmitter:
    """Synthesize an uncoded symbol with cyclic prefix and optional extra tones.

    `line_gain` is a real gain per subcarrier. Optional `amplitude` scales
    the transmitter PSD before that gain. `fixed` and per-symbol `extra`
    points are specified before both gains and can replace mapped tones.
    """

    def __init__(self, profile, table, line_gain, scale, order=None, *, fixed=None, amplitude=None):
        self.size, self.prefix = profile.size, profile.prefix
        if self.size < 2 or self.size & (self.size - 1) or not 0 <= self.prefix <= self.size:
            raise ValueError("invalid FFT size or cyclic prefix")
        self.table, self.order = tuple(table), None if order is None else tuple(order)
        self.line_gain, self.scale = dict(line_gain), scale
        self.amplitude = None if amplitude is None else dict(amplitude)
        self.fixed = dict(fixed or {})
        tones, self.widths, self.gains, self.capacity, self.nbytes, _ = _uncoded_plan(self.table, self.order)
        self.indices = self._indices(tones)
        self.channel = array("d", (self.line_gain.get(k, 0.0) for k in tones))
        self.amp = None if self.amplitude is None else array("d", (self.amplitude[k] for k in tones))
        self.fixed_bins = self._extra_bins(self.fixed)

    def _indices(self, tones):
        indices = array("I")
        for k in tones:
            if not 0 < k < self.size // 2:
                raise ValueError(f"subcarrier outside 1..{self.size // 2 - 1}")
            indices.append(k)
        return indices

    def _line_point(self, k, z):
        if self.amplitude is not None:
            z *= self.amplitude[k]
        return z * self.line_gain.get(k, 0.0)

    def _extra_bins(self, extra):
        indices = self._indices(extra)
        points = array("d")
        for k, z in extra.items():
            v = self._line_point(k, z)
            points.extend((v.real, v.imag))
        return indices, points

    def __call__(self, stream, extra=None):
        if stream < 0 or stream.bit_length() > self.capacity:
            raise ValueError("symbol exceeds bitmap capacity")
        additional = self.fixed if not extra else {**self.fixed, **extra}
        lib = dmt.native_float_fft(self.size)
        if lib is not None and self.widths is not None:
            a = dmt.address
            extra_indices, points = self.fixed_bins if not extra else self._extra_bins(additional)
            rev, tw = dmt.native_plan(self.size)
            data = stream.to_bytes(max(self.nbytes, (stream.bit_length() + 7) // 8), "little")
            out = array("d", bytes(8 * (self.size + self.prefix)))
            lib.oa_qam_transmit(_constellations(), self.size, self.prefix, self.scale, a(rev),
                               a(tw), dmt.native_fused(), len(self.indices), a(self.indices),
                               a(self.widths), a(self.gains), None if self.amp is None else a(self.amp),
                               a(self.channel), data,
                               len(extra_indices), a(extra_indices), a(points), a(out))
            return out
        bins = _python_map_bits(stream, self.table, self.order)
        bins.update(additional)
        waveform = dmt.synthesize({k: self._line_point(k, z) for k, z in bins.items()},
                                  self.scale, self.size)
        return array("d", waveform[self.size - self.prefix:] + waveform)


class QamWindowReceiver:
    """An uncoded receive path for a fixed FFT size, bitmap and equalizer.

    Call with one prefix-free sample window. `equalizer` maps loaded tones
    to complex multipliers, or to real divisors with `divide=True`.
    """

    def __init__(self, size, table, equalizer, order=None, *, divide=False):
        if size < 2 or size & (size - 1):
            raise ValueError("FFT size must be a power of two of at least 2")
        self.size, self.table, self.order = size, tuple(table), None if order is None else tuple(order)
        self.divide = divide
        self.tones, self.widths, self.gains, _, self.nbytes, self.nonzero = _uncoded_plan(self.table, self.order)
        if any(not 0 <= k < size for k in self.tones):
            raise ValueError("loaded tone outside FFT window")
        self.equalizer = {k: float(equalizer[k]) if divide else complex(equalizer[k]) for k in self.tones}
        self.indices = array("I", self.tones)
        self.coeffs = (array("d", (self.equalizer[k] for k in self.tones)) if divide else
                       array("d", (v for k in self.tones for v in (self.equalizer[k].real, self.equalizer[k].imag))))
        self.native_ok = self.widths is not None and self.nonzero and (not divide or 0 not in self.coeffs)

    def __call__(self, samples):
        if len(samples) != self.size:
            raise ValueError("wrong number of samples in QAM window")
        if not self.tones:
            return 0
        lib = dmt.native_float_fft(self.size)
        if lib is not None and self.native_ok:
            reals = samples if isinstance(samples, array) and samples.typecode == "d" else array("d", samples)
            rev, tw = dmt.native_plan(self.size)
            a = dmt.address
            out = ctypes.create_string_buffer(self.nbytes)
            if lib.oa_qam_receive(_constellations(), self.size, a(reals), a(rev), a(tw),
                                  dmt.native_fused(), len(self.tones), a(self.indices), a(self.widths),
                                  a(self.gains), a(self.coeffs), self.divide, self.nbytes, out):
                return int.from_bytes(out.raw, "little")
        bins = dmt.spectrum(samples)
        points = ({k: bins[k] / eq for k, eq in self.equalizer.items()} if self.divide else
                  {k: bins[k] * eq for k, eq in self.equalizer.items()})
        return _python_unmap_bits(points, self.table, self.order)


class QamMonitoredReceiver(QamWindowReceiver):
    """Decode and return the same FFT's equalized data, pilot and filler bins."""

    def __init__(self, size, table, equalizer, monitor, order=None):
        super().__init__(size, table, equalizer, order)
        self.monitor = tuple(monitor)
        if any(not 0 <= k < size for k in self.monitor):
            raise ValueError("monitored tone outside FFT window")
        slots = {k: i for i, k in enumerate(self.monitor)}
        self.slots = array("I", (slots[k] for k in self.tones))
        self.monitor_indices = array("I", self.monitor)
        self.monitor_eq = {k: equalizer[k] for k in self.monitor}
        self.monitor_coeffs = array("d", (v for k in self.monitor
                                          for v in (equalizer[k].real, equalizer[k].imag)))

    def __call__(self, samples):
        if len(samples) != self.size:
            raise ValueError("wrong number of samples in QAM window")
        lib = dmt.native_float_fft(self.size)
        if lib is not None and self.native_ok and self.monitor:
            reals = samples if isinstance(samples, array) and samples.typecode == "d" else array("d", samples)
            rev, tw = dmt.native_plan(self.size)
            z = array("d", bytes(16 * len(self.monitor)))
            out = ctypes.create_string_buffer(self.nbytes)
            a = dmt.address
            power = lib.oa_qam_observe(_constellations(), self.size, a(reals), a(rev), a(tw),
                                      dmt.native_fused(), len(self.monitor), a(self.monitor_indices),
                                      a(self.monitor_coeffs), a(z), len(self.tones), a(self.slots),
                                      a(self.widths), a(self.gains), self.nbytes, out)
            if not math.isnan(power):
                points = dict(zip(self.monitor, map(complex, z[0::2], z[1::2])))
                return int.from_bytes(out.raw, "little"), points, power
        bins = dmt.spectrum(samples)
        points = {k: bins[k] * eq for k, eq in self.monitor_eq.items()}
        power = sum(abs(points[k]) ** 2 for k in self.monitor) / len(self.monitor) if self.monitor else 0.0
        return _python_unmap_bits(points, self.table, self.order), points, power


# --- Scrambler (7.5) and superframe CRC (7.4.1.5) ----------------------------

class Scrambler:
    """d'n = dn ⊕ d'n-18 ⊕ d'n-23 on the LSB-first bit stream of a buffer."""

    def __init__(self, descramble=False):
        self.state = 0          # Last 23 scrambled bits, most recent in bit 0.
        self.descramble = descramble

    def __call__(self, data):
        lib = dmt.native()
        if lib is not None and data:
            data = bytes(data)
            out = ctypes.create_string_buffer(len(data))
            self.state = lib.oa_scramble(len(data), data, out, self.state, self.descramble)
            return out.raw
        # Both taps reach back further than a byte, so a whole byte's
        # feedback comes from the state before it: bit i of the byte uses
        # state bits 17 - i and 22 - i.
        out = bytearray()
        state = self.state
        descramble = self.descramble
        for byte in data:
            feedback = _REVERSE[(state >> 10) & 0xFF] ^ _REVERSE[(state >> 15) & 0xFF]
            result = byte ^ feedback
            line = byte if descramble else result           # The scrambled byte.
            state = ((state << 8) | _REVERSE[line]) & 0x7FFFFF
            out.append(result)
        self.state = state
        return bytes(out)


_REVERSE = bytes(int(f"{v:08b}"[::-1], 2) for v in range(256))


def crc8(data):
    """crc(D) = M(D)·D^8 mod G(D), bytes clocked in LSB first.

    Returns the sync-byte value: crc7 in the MSB down to crc0 in the LSB,
    where c0 is the D^7 coefficient (Figure 7-6).
    """
    lib = dmt.native()
    if lib is not None:
        return _REVERSE[lib.oa_crc8(len(data), bytes(data))]
    register = 0
    for byte in data:
        for i in range(8):
            feedback = ((register >> 7) ^ (byte >> i)) & 1
            register = (register << 1) & 0xFF
            if feedback:
                register ^= CRC8_POLY
    # register bit 7 holds c0 ... bit 0 holds c7; the byte wants c_i in bit i.
    return int(f"{register:08b}"[::-1], 2)


# --- Convolutional interleaver (7.6.3) ----------------------------------------

def interleaver_width(lengths):
    """Odd interleaver codeword width and leading dummy bytes per codeword.

    One length: an even codeword gets one dummy byte (7.6.3). Two lengths
    (S = 1/2): Table 7-9, which brings both codewords to the same odd width.
    """
    width = max(lengths) | 1
    return width, tuple(width - n for n in lengths)


def _interleave_geometry(lengths, depth):
    if depth < 1:
        raise ValueError("interleave depth must be positive")
    if not depth & (depth - 1):
        return interleaver_width(lengths)
    if len(lengths) != 1 or math.gcd(lengths[0], depth) != 1:
        raise ValueError("interleave depth must be a power of 2 or co-prime with the codeword")
    return lengths[0], (0,)


def _native_interleave(width, depth, lengths):
    # Bound native buffers, retain Python for unusual synthetic geometries.
    return dmt.native() if width <= 255 and depth <= 1024 and min(lengths) > 0 else None


class Interleaver:
    """Byte i of each codeword is delayed by (D-1)·i bytes (7.6.3).

    `n` is the codeword length, or a sequence of lengths that repeats (the
    two codewords of an S = 1/2 frame). Codewords are padded at the front
    with dummy bytes to one odd width; dummy slots are not transmitted.
    A depth that is not a power of 2 (the optional G.992.3 D0 values) must
    be co-prime with a single codeword length and takes no dummy byte
    (G.992.3 7.7.1.5).
    """

    def __init__(self, n, depth):
        self.lengths = (n,) if isinstance(n, int) else tuple(n)
        self.depth = depth
        self.width, self.pads = _interleave_geometry(self.lengths, depth)
        self.inverse_depth = pow(depth, -1, self.width)
        self.slots = {}
        self.codeword = 0
        self.next_slot = 0
        self._native = _native_interleave(self.width, self.depth, self.lengths)
        if self._native is not None:
            self._pads = bytes(self.pads)
            self._ring = (ctypes.c_uint8 * ((self.depth + 1) * self.width))()
            self._out = ctypes.create_string_buffer(self.width)

    def dummy(self, t):
        i = t * self.inverse_depth % self.width
        j = (t - self.depth * i) // self.width
        return i < self.pads[j % len(self.pads)]

    def push(self, codeword):
        """Interleave one codeword; return the bytes now due on the line."""
        pad = self.pads[self.codeword % len(self.pads)]
        if len(codeword) != self.width - pad:
            raise ValueError("wrong codeword length")
        if self._native is not None:
            count = self._native.oa_gdmt_interleave(
                bytes(codeword), self.width, self.depth, self.inverse_depth,
                len(self.pads), self._pads, self.codeword, self._ring, self._out)
            self.codeword += 1
            self.next_slot = self.codeword * self.width
            return self._out[:count]
        base = self.codeword * self.width
        for i, byte in enumerate(codeword, pad):
            self.slots[base + self.depth * i] = byte
        self.codeword += 1
        out = bytearray()
        for t in range(self.next_slot, self.codeword * self.width):
            byte = self.slots.pop(t, 0)
            if not self.dummy(t):
                out.append(byte)
        self.next_slot = self.codeword * self.width
        return bytes(out)


class Deinterleaver:
    def __init__(self, n, depth):
        self.lengths = (n,) if isinstance(n, int) else tuple(n)
        self.depth = depth
        self.width, self.pads = _interleave_geometry(self.lengths, depth)
        self.inverse_depth = pow(depth, -1, self.width)
        self.pending = {}
        self.erased = set()
        self.next_slot = 0
        self.next_codeword = 0
        self._native = _native_interleave(self.width, self.depth, self.lengths)
        if self._native is not None:
            self._pads = bytes(self.pads)
            self._ring = (ctypes.c_uint8 * ((self.depth + 1) * self.width))()
            self._flags = (ctypes.c_uint8 * (self.depth + 1))()
            self._positions = (ctypes.c_size_t * 2)()

    def _push_native(self, data, erased):
        n = len(data)
        # Each width*len(pads) line slots contains at least min(lengths)
        # data bytes per row. Include one partial period at the boundary.
        cap = n // min(self.lengths) + len(self.pads) + 2
        out = ctypes.create_string_buffer(cap * self.width)
        flags = (ctypes.c_uint8 * cap)()
        first = self.next_codeword
        count = self._native.oa_gdmt_deinterleave(
            n, data, erased, self.width, self.depth, self.inverse_depth,
            len(self.pads), self._pads, self._ring, self._flags, self._positions,
            cap, out, flags)
        self.next_slot, self.next_codeword = self._positions
        return [(out[j * self.width + self.pads[(first + j) % len(self.pads)]:
                     (j + 1) * self.width], bool(flags[j])) for j in range(count)]

    def push(self, data):
        """Accept line bytes; return the codewords that are now complete."""
        return [word for word, _ in self.push_with_erasures(data)]

    def push_with_erasures(self, data, erased=False):
        """Return completed codewords with a flag for missing line bytes."""
        if self._native is not None:
            return self._push_native(bytes(data), erased)
        data = iter(data)
        while True:
            t = self.next_slot
            i = t * self.inverse_depth % self.width
            j = (t - self.depth * i) // self.width
            if i < self.pads[j % len(self.pads)]:
                self.next_slot += 1            # Dummy slot: nothing on the line.
                continue
            byte = next(data, None)
            if byte is None:
                break
            if j >= self.next_codeword:
                self.pending.setdefault(j, [0] * self.width)[i] = byte
                if erased:
                    self.erased.add(j)
            self.next_slot += 1
        done = []
        while True:
            # Codeword j is complete once its last byte's slot has arrived.
            last = self.next_codeword * self.width + self.depth * (self.width - 1)
            if self.next_slot <= last:
                break
            pad = self.pads[self.next_codeword % len(self.pads)]
            word = self.pending.pop(self.next_codeword, [0] * self.width)
            done.append((bytes(word[pad:]), self.next_codeword in self.erased))
            self.erased.discard(self.next_codeword)
            self.next_codeword += 1
        return done


# --- Framing (7.4.1, 7.4.3) -------------------------------------------------

SYNC_AOC = 0b00001101       # Table 7-4: no sync action, sc0 = 1 (LEX carries AOC).
LEX_IDLE = AEX_IDLE = 0x00


def overhead_role(frame):
    """Table 7-6 role of the merged fast or sync byte in data frame 0..67."""
    if frame == 0:
        return "crc"
    if frame in (1, 34, 35):
        return "ib"
    if frame % 4 in (2, 3):
        return "eoc"
    return "aoc"


@dataclass(frozen=True)
class Buffer:
    """One data buffer of one direction (Figures 7-8 and 7-9)."""
    bearers: tuple = ()     # Bytes per frame of each bearer channel it carries.
    parity: int = 0         # RF or RI: parity bytes per RS codeword.
    depth: int = 1          # Interleave depth (1 for the fast buffer).
    aex: bool = False
    lex: bool = False
    overhead: bool = True   # Fast byte or sync byte present.
    s: int = 1              # Mux data frames per RS codeword; 0 codes S = 1/2.
    c16: bool = False       # 16 kbit/s C-channel: LS0 rides in the LEX byte (7.4.1.2.1).

    def __post_init__(self):
        if self.s not in (0, 1, 2, 4, 8, 16):
            raise ValueError("S must be 1/2, 1, 2, 4, 8 or 16 (Table 7-7, 7.6.4)")
        if self.s and self.parity % self.s:
            raise ValueError("RI must be a multiple of S (Table 7-7, note 2)")
        if self.s == 0 and self.n >= 511:
            raise ValueError("S = 1/2 needs NI = NI1 + NI2 < 511 (7.6.4)")

    @property
    def payload(self):
        return sum(self.bearers)

    @property
    def k(self):
        return self.overhead + self.payload + self.aex + self.lex

    @property
    def n(self):
        """FEC output bytes per DMT symbol: NF, or NI = (S x KI + RI)/S (7-7)."""
        if self.s == 0:
            return self.k + 2 * self.parity
        return self.k + self.parity // self.s

    @property
    def codewords(self):
        """RS codeword lengths in turn: S x K + R, or for S = 1/2 the two
        halves of each mux frame, the first one byte longer if K is odd."""
        if self.s == 0:
            return ((self.k + 1) // 2 + self.parity, self.k // 2 + self.parity)
        return (self.s * self.k + self.parity,)

    @property
    def codeword(self):
        """Longest RS codeword."""
        return max(self.codewords)


@dataclass(frozen=True)
class Framing:
    """Framing structure 0-3 with its fast and interleaved buffers."""
    mode: int
    fast: Buffer
    interleaved: Buffer

    @property
    def bytes(self):
        """Constellation encoder input bytes per DMT symbol (NF + NI)."""
        return self.fast.n + self.interleaved.n


def framing(mode, bf, bi, asx, rsf, rsi, depth, s=1):
    """See _framing; BF(LS0) or BI(LS0) = 255 selects the 16 kbit/s C-channel."""
    c16 = {"fast": bf[asx] == 255 if len(bf) > asx else False,
           "interleaved": bi[asx] == 255 if len(bi) > asx else False}
    if any(c16.values()) and mode not in (0, 1):
        raise ValueError("the 16 kbit/s C-channel needs full overhead framing (LEX byte)")
    bf, bi = list(bf), list(bi)
    for counts, name in ((bf, "fast"), (bi, "interleaved")):
        if c16[name]:
            counts[asx] = 0
    out = _framing(mode, bf, bi, asx, rsf, rsi, depth, s, c16)
    return out


def _framing(mode, bf, bi, asx, rsf, rsi, depth, s, c16):
    """Buffer layout for per-channel byte counts bf and bi (7.4.1.2, 7.4.3).

    The first `asx` channels are ASx channels, which bring the AEX byte in
    full overhead framing (modes 0 and 1). Mode 2 drops AEX and LEX but
    keeps separate fast and sync bytes; mode 3 merges them and allows only
    one buffer. Framing structures 0 and 1 have the same frame layout and
    differ only in how STM byte boundaries are carried (7.1.5, 7.2.4).
    rsf and rsi are parity bytes per symbol, as C-RATES carries them, so
    the interleaved codeword has RI = S x rsi parity bytes over S frames.
    s = 0 is S = 1/2: two codewords per frame with rsi/2 parity bytes each.
    """
    if mode not in (0, 1, 2, 3):
        raise ValueError("framing structure must be 0-3")
    fast_used = any(bf) or c16["fast"]
    interleaved_used = any(bi) or c16["interleaved"]
    if not (fast_used or interleaved_used):
        raise ValueError("no bearer channel carries data")
    if mode == 3 and fast_used and interleaved_used:
        raise ValueError("merged fast and sync bytes need single latency (7.4.3.2)")
    full = mode in (0, 1)

    def buffer(counts, used, parity, d, s, c16):
        if not used:
            return Buffer(overhead=mode != 3)
        if s == 0 and parity % 2:
            raise ValueError("S = 1/2 needs an even RSI (RSI = 2 x RI)")
        return Buffer(tuple(counts), parity * s if s else parity // 2, d,
                      aex=full and any(counts[:asx]), lex=full, s=s, c16=c16)

    return Framing(mode, buffer(bf, fast_used, rsf, 1, 1, c16["fast"]),
                   buffer(bi, interleaved_used, rsi, depth, s, c16["interleaved"]))


def roles(config, name, position):
    """(fast or sync byte role, LEX role) of one buffer in data frame `position`.

    Byte roles: "crc", "ib0"-"ib2" (ib7-0, ib15-8, ib23-16), "eoc0"/"eoc1"
    (the even and odd halves of an EOC message or sync control pair),
    "aoc", or "sync" (the Table 7-4 code that hands AOC to the LEX byte).
    LEX roles: "aoc", "idle" or None (no LEX byte). Tables 7-5 and 7-6.
    """
    buffer = getattr(config, name)
    lex = ("aoc" if name == "interleaved" else "idle") if buffer.lex else None
    if not buffer.overhead:
        return None, lex
    if position == 0:
        return "crc", lex
    if position in (1, 34, 35):
        if config.mode == 3 or name == "fast":
            return f"ib{(1, 34, 35).index(position)}", lex
    if config.mode == 3:
        role = overhead_role(position)
        return ("eoc0" if position % 2 == 0 else "eoc1") if role == "eoc" else "aoc", lex
    if name == "fast":
        return ("eoc0" if position % 2 == 0 else "eoc1"), lex
    return ("sync" if buffer.lex else "aoc"), lex


@dataclass
class StmFrame:
    """One buffer's mux frame content under synchronization control (7.4.2).

    `bearer` holds the nominal BF/BI bytes of every channel in order (a
    deleted byte's slot is filler). `sync` is the Table 7-3/7-4 control
    byte, or None for no action; `aex` and `lex` carry added bytes.
    """
    bearer: bytes
    sync: int = None
    aex: int = AEX_IDLE
    lex: int = None


class Overhead:
    """Overhead content source for a Framer; this default is all idle."""
    corrupt_crc = False

    def aoc_idle(self):
        """True between AOC messages, when the LEX byte may carry data (7.4.2.2)."""
        return True

    def indicators(self):
        return INDICATORS_IDLE, INDICATORS_IDLE, INDICATORS_IDLE

    def eoc(self):
        """(even, odd) bytes of the next EOC message, or None."""
        return None

    def aoc(self):
        return AOC_IDLE


class _SuperframeCRC:
    """Default whole-superframe implementation for the mux and demux."""

    def __init__(self):
        self.data = bytearray()

    def update(self, data):
        self.data.extend(data)

    def check(self, received):
        return self.finish() != received

    def finish(self):
        value = crc8(self.data)
        self.data.clear()
        return value


@lru_cache(maxsize=None)
def _spread(n, depth):
    """(byte, codewords back) of each line byte of one `n`-byte codeword period."""
    width, (pad,) = _interleave_geometry((n,), depth)
    inverse = pow(depth, -1, width)
    slots = ((i, (depth * i - t) // width) for t in range(width) for i in [t * inverse % width])
    return tuple((i - pad, back) for i, back in slots if i >= pad)


@lru_cache(maxsize=None)
def start_fill(buffer):
    """Line bytes that a transmitter sends before its first codeword.

    None if each byte of an S-frame codeword exists by the time that the
    interleaver sends it. Codewords then start with the superframe, S x D
    symbols ahead of the receiver's output (7.4.1.2.2). At a small depth,
    parity would be due before the last mux frame is in, and the codeword
    stream starts S - 1 symbols late instead: a bench delay, which a
    transmitter that reads its data ahead does not have.
    """
    if buffer.s < 2 or not buffer.k:
        return 0
    for at, (i, back) in enumerate(_spread(buffer.codeword, buffer.depth)):
        if not back and at // buffer.n < min(i // buffer.k, buffer.s - 1):
            return (buffer.s - 1) * buffer.n
    return 0


class _Transmit:
    """Mux frames to FEC output frames of one buffer.

    With S > 1 an RS codeword closes only after S mux frames, but its bytes
    leave as the interleaver reaches them; see start_fill for when they cannot.
    """

    def __init__(self, buffer, interleave, crc=None):
        self.buffer = buffer
        self.scrambler = Scrambler()
        self.interleaver = Interleaver(buffer.codewords, buffer.depth) if interleave else None
        self.crc = crc if crc is not None else _SuperframeCRC()
        self.started = False
        self.last_crc = 0
        self.message = bytearray()
        self.output = bytearray(start_fill(buffer))
        self.spread = self.words = None
        if buffer.s > 1 and buffer.k and not self.output:
            self.spread = _spread(buffer.codeword, buffer.depth)
            self.words = [bytes(buffer.codeword)] * buffer.depth    # Newest last.

    def push(self, position, sync, lex, payload, corrupt, aex=AEX_IDLE):
        b = self.buffer
        if not b.k:
            return b""
        if position == 0 and self.started:
            self.last_crc = self.crc.finish()
        self.started = True
        crc = self.last_crc ^ (0xFF if corrupt else 0)
        head = bytes([crc if position == 0 else sync]) if b.overhead else b""
        tail = bytes([aex] * b.aex) + (bytes([lex]) if b.lex else b"")
        mux = head + bytes(payload) + tail
        self.crc.update(mux[len(head):] if position == 0 else mux)
        self.message += self.scrambler(mux)
        if self.spread:
            return self._spread_frame()
        if len(self.message) == max(1, b.s) * b.k:
            first = b.codewords[0] - b.parity
            parts = ([self.message[:first], self.message[first:]] if b.s == 0
                     else [self.message])
            for part in parts:
                codeword = bytes(part) + rs.encode(part, b.parity)
                self.output += (self.interleaver.push(codeword) if self.interleaver
                                else codeword)
            self.message = bytearray()
        out = bytes(self.output[:b.n])
        del self.output[:b.n]
        return out

    def _spread_frame(self):
        """This frame's share of the interleaved line bytes, codeword still open or not."""
        b = self.buffer
        start = (len(self.message) // b.k - 1) * b.n
        done = len(self.message) == b.s * b.k
        if done:
            self.message += rs.encode(self.message, b.parity)
        words = self.words + [self.message]
        out = bytes(words[-1 - back][i] for i, back in self.spread[start:start + b.n])
        if done:
            self.words = words[1:]
            self.message = bytearray()
        return out


class Framer:
    """Transmit side from bearer bytes to constellation-encoder input frames.

    Each buffer's payload is the bearer bytes in order (ATM, or STM without
    synchronization control), or a StmFrame carrying a sync control action.
    """

    def __init__(self, config, overhead=None, *, interleaved_crc=None):
        self.config = config
        self.overhead = overhead or Overhead()
        self.buffers = {"fast": _Transmit(config.fast, False),
                        "interleaved": _Transmit(config.interleaved, True, interleaved_crc)}
        self.frame = 0
        self._ib = None
        self._eoc_odd = NO_SYNC_ACTION
        self._sync_pair = False

    def sync_options(self, name):
        """What synchronization control the next frame allows in buffer `name`.

        None when no action is possible, else a dict: "lex" says whether the
        LEX byte is free for data (add LEX, or add AEX and LEX).
        """
        c = self.config
        buffer = getattr(c, name)
        position = self.frame % FRAMES
        role, _ = roles(c, name, position)
        if c.mode != 0 or not buffer.k or not buffer.lex:
            return None
        if name == "fast":
            if role == "eoc0" or role == "eoc1" and self._sync_pair:
                return {"lex": True}
            return None
        if role == "sync":
            return {"lex": self.overhead.aoc_idle()}
        return None

    def push(self, fast=b"", interleaved=b"", *, corrupt_crc=False):
        """Build data frame `self.frame`."""
        c = self.config
        frames = {}
        for name, payload in (("fast", fast), ("interleaved", interleaved)):
            frame = payload if isinstance(payload, StmFrame) else StmFrame(bytes(payload))
            if len(frame.bearer) != getattr(c, name).payload:
                raise ValueError("wrong bearer byte count")
            frames[name] = frame
        position = self.frame % FRAMES
        line = b""
        for name in ("fast", "interleaved"):
            frame = frames[name]
            role, lex_role = roles(c, name, position)
            sync = self._byte(role, frame.sync)
            if role == "sync" and not sync & 1:
                lex = frame.lex if frame.lex is not None else LEX_IDLE   # sc0 = 0: LEX is data.
            elif lex_role == "aoc":
                lex = self.overhead.aoc()
            else:
                lex = frame.lex if frame.lex is not None else LEX_IDLE
            line += self.buffers[name].push(position, sync, lex, frame.bearer,
                                            corrupt_crc or self.overhead.corrupt_crc, frame.aex)
        self.frame += 1
        return line

    def _byte(self, role, sync=None):
        if role in (None, "crc", "idle"):
            return LEX_IDLE
        if role.startswith("ib"):
            if role == "ib0" or self._ib is None:
                self._ib = self.overhead.indicators()
            return self._ib[int(role[2])]
        if role == "eoc0":
            if sync is not None:
                self._sync_pair = True
                return sync & 0xFE
            pair = self.overhead.eoc()
            self._sync_pair = pair is None
            pair = pair or (NO_SYNC_ACTION, NO_SYNC_ACTION)
            self._eoc_odd = pair[1]
            return pair[0]
        if role == "eoc1":
            if self._sync_pair:
                return (NO_SYNC_ACTION if sync is None else sync) & 0xFE
            if sync is not None:
                raise ValueError("no synchronization control in an EOC frame pair")
            return self._eoc_odd
        if role == "sync":
            return SYNC_AOC if sync is None else sync
        if sync is not None:
            raise ValueError(f"no synchronization control where the byte is {role}")
        return self.overhead.aoc()


@dataclass
class FrameReport:
    buffer: str
    frame: int
    bearer: bytes
    sync: int
    corrected: int
    lex: int = None
    crc_error: bool = None       # Set on frame 0: CRC of the previous superframe.
    uncorrectable: bool = False
    aex: int = None
    corrected_codewords: int = 0
    erased: bool = False


class _Receive:
    def __init__(self, name, buffer, interleave, crc=None):
        self.name, self.buffer = name, buffer
        self.deinterleaver = (Deinterleaver(buffer.codewords, buffer.depth)
                              if interleave else None)
        self.halves = []                           # S = 1/2: first codeword of a pair.
        self.descrambler = Scrambler(descramble=True)
        self.frame = 0
        self.crc = crc if crc is not None else _SuperframeCRC()
        self.crc_erased = False
        self.corrected = self.uncorrectable = 0
        self.crc_checked = self.crc_errors = 0
        self.fill = start_fill(buffer)
        self.stream = bytearray()
        self.stream_erasures = bytearray()

    def push(self, line, erased=False):
        b = self.buffer
        if not b.k:
            return []
        if self.fill:
            drop = min(self.fill, len(line))
            line, self.fill = line[drop:], self.fill - drop
        if self.deinterleaver:
            words = self.deinterleaver.push_with_erasures(line, erased)
        else:
            self.stream += line
            self.stream_erasures += bytes([erased]) * len(line)
            words = []
            while len(self.stream) >= b.codeword:
                words.append((bytes(self.stream[:b.codeword]),
                              any(self.stream_erasures[:b.codeword])))
                del self.stream[:b.codeword]
                del self.stream_erasures[:b.codeword]
        reports = []
        for codeword, missing in words:
            failed = missing
            if not missing:
                try:
                    message, fixed = rs.decode(codeword, b.parity)
                    self.corrected += fixed
                except rs.DecodeFailure:
                    failed = True
            if failed:
                message, fixed = codeword[:len(codeword) - b.parity], 0
                self.uncorrectable += 1
            if b.s == 0:
                self.halves.append((message, fixed, failed, missing))
                if len(self.halves) < 2:
                    continue
                (m1, f1, x1, e1), (m2, f2, x2, e2) = self.halves
                self.halves = []
                reports.append(self._frame(m1 + m2, f1 + f2, x1 or x2,
                                           int(f1 > 0) + int(f2 > 0), e1 or e2))
                continue
            for part in range(b.s):
                corrections = fixed if part == b.s - 1 else 0
                reports.append(self._frame(message[part * b.k:(part + 1) * b.k],
                                           corrections, failed, int(corrections > 0), missing))
        return reports

    def _frame(self, message, fixed, failed, corrected_codewords, erased):
        b = self.buffer
        mux = self.descrambler(message)
        position = self.frame % FRAMES
        head = 1 if b.overhead else 0
        crc_error = None
        if position == 0 and self.frame and head:
            if self.crc_erased or erased:
                self.crc.finish()
            else:
                self.crc_checked += 1
                crc_error = self.crc.check(mux[0])
                self.crc_errors += crc_error
            self.crc_erased = False
        self.crc_erased |= erased
        self.crc.update(mux[head:] if position == 0 else mux)
        report = FrameReport(self.name, self.frame, mux[head:head + b.payload],
                             mux[0] if head else None, fixed,
                             mux[-1] if b.lex else None, crc_error, failed,
                             mux[head + b.payload] if b.aex else None, corrected_codewords, erased)
        self.frame += 1
        return report


class Deframer:
    """Receive side: line frames back to bearer bytes, with RS and CRC counts."""

    def __init__(self, config, *, interleaved_crc=None, descrambler_state=0):
        if not isinstance(descrambler_state, int) or not 0 <= descrambler_state < (1 << 23):
            raise ValueError("initial descrambler state must fit in 23 bits")
        self.config = config
        self.buffers = {"fast": _Receive("fast", config.fast, False),
                        "interleaved": _Receive("interleaved", config.interleaved, True, interleaved_crc)}
        for buffer in self.buffers.values():
            buffer.descrambler.state = descrambler_state

    def push(self, line, *, erased=False):
        if len(line) != self.config.bytes:
            raise ValueError("wrong line frame length")
        fast = self.config.fast.n
        return (self.buffers["fast"].push(line[:fast], erased)
                + self.buffers["interleaved"].push(line[fast:], erased))

    def erase(self):
        """Advance by one lost line symbol, propagating erasures through the interleaver."""
        return self.push(bytes(self.config.bytes), erased=True)

    def count(self, key):
        return sum(getattr(b, key) for b in self.buffers.values())
