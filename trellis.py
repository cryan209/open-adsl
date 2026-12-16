"""Wei's 16-state 4-dimensional trellis code of G.992.1 §7.8 (and §8.8).

Ordered tones are taken in pairs (x, y). Each pair is one 4-D symbol and
carries x + y - 1 data bits; a leading (0, y) pair, formed when an odd
number of tones is loaded, carries y - 1. The last two 4-D symbols of each
DMT symbol drive the encoder back to state 0 and carry two fewer bits, so
sum(b_i) = data bits + ceil(ncloaded / 2) + 4 (10.9.2.8).

The encoder (Figure 7-14) has state (S3, S2, S1, S0), with u0 = S0 and

    T0 = S1 ⊕ S3 ⊕ u1,   T1 = S2 ⊕ u2,   T2 = S0,   T3 = S1.

These equations reproduce the Figure 7-16 trellis diagram (see the tests).
The receiver is a Viterbi decoder over the same trellis.
"""
from array import array
import ctypes
import math

import dmt
from gdmt_data import constellation, modulate, tone_order, _constellations

ZERO_FORCED = 2      # Final 4-D symbols that return the encoder to state 0.


def overhead(loaded):
    """Trellis bits per DMT symbol for `loaded` tones (10.9.2.8)."""
    return (loaded + 1) // 2 + 4 if loaded else 0


def next_state(state, u1, u2):
    s0, s1, s2, s3 = (state >> 0) & 1, (state >> 1) & 1, (state >> 2) & 1, (state >> 3) & 1
    return (s1 ^ s3 ^ u1) | (s2 ^ u2) << 1 | s0 << 2 | s1 << 3


def cosets(u0, u1, u2, u3):
    """2-D coset indices (v1v0, w1w0) of Figure 7-13 / Table 7-11."""
    v = (u1 ^ u3) << 1 | u3
    w = (u0 ^ u1 ^ u2 ^ u3) << 1 | (u2 ^ u3)
    return v, w


# Per state: (u1, u2, next state, ((u3, v, w) for u3 = 0, 1)), and the
# zero-forcing inputs (u1, u2) = (S1 ⊕ S3, S2).
_BRANCHES = [[(u1, u2, next_state(s, u1, u2),
               tuple((u3,) + cosets(s & 1, u1, u2, u3) for u3 in (0, 1)))
              for u1 in (0, 1) for u2 in (0, 1)] for s in range(16)]
_FORCE = [(((s >> 1) ^ (s >> 3)) & 1, (s >> 2) & 1) for s in range(16)]


class G993Order(tuple):
    """A G.993.2 tone ordering table t (10.3.1), as opposed to G.992.3's.

    Without 1-bit tones t' = t and b' lists the zero-bit tones first, then
    the loaded tones in t order; pairs are formed from the first non-zero
    entry, with b'0 = 0 prepended when their count is odd (10.3.2.1).
    """


def pairs(bits, order=None):
    """4-D symbols as (x tone or None, y tone) in extraction order.

    With `order`, a G.992.3 tone ordering table (8.6.1, without 1-bit
    tones so t' = t): b'0 = 0 is prepended and consecutive entries pair up
    (8.6.2.1); pairs of two zero-bit tones carry nothing. A G993Order
    pairs by the G.993.2 rule instead.
    """
    if isinstance(order, G993Order):
        if any(bits.get(k) == 1 for k in order):
            raise ValueError("1-bit tones (G.993.2 t' reordering) are not modelled")
        order = [k for k in order if bits.get(k)]
    elif order is not None:
        return _ordered_pairs(bits, order)
    else:
        order = tone_order(bits)
    if len(order) < 2 * ZERO_FORCED:
        raise ValueError("trellis coding needs at least four loaded tones")
    head = [(None, order[0])] if len(order) % 2 else []
    rest = order[len(head):]
    return head + [(rest[i], rest[i + 1]) for i in range(0, len(rest), 2)]


def _ordered_pairs(bits, order):
    if sum(1 for b in bits.values() if b) < 2 * ZERO_FORCED:
        raise ValueError("trellis coding needs at least four loaded tones")
    seq = [None] + list(order)
    if len(seq) % 2:
        seq.append(None)
    out = []
    for a, c in zip(seq[0::2], seq[1::2]):
        x, y = bits.get(a, 0) if a else 0, bits.get(c, 0) if c else 0
        if not x and not y:
            continue
        if x == 1 or y < 2:
            raise ValueError(f"tone pair ({a}, {c}) is not allowed by G.992.3 Table 8-17")
        out.append((a if x else None, c))
    if any(xt is None for xt, _ in out[-ZERO_FORCED:]):
        raise ValueError("a (0, y) pair cannot be one of the last two 4-D symbols")
    return out


def data_bits(bits, order=None):
    """Data bits per DMT symbol carried by a coded bit table."""
    if order is not None:
        return sum(bits.get(x, 0) + bits[y] - 1 for x, y in pairs(bits, order)) - 2 * ZERO_FORCED
    loaded = sum(1 for b in bits.values() if b)
    return sum(bits.values()) - overhead(loaded)


def _split(u, x, y, zprime):
    """Labels v (x bits) and w (y bits) from u1.. (index 1 = u1)."""
    v = ((u[1] ^ u[3]) << 1 | u[3]) if x else 0
    for j in range(2, x):
        v |= u[j + 2] << j
    w = (u[0] ^ u[1] ^ u[2] ^ u[3]) << 1 | (u[2] ^ u[3])
    for j in range(2, y):
        w |= u[zprime - y + 1 + j] << j
    return v, w


def encode(frame, table):
    """Constellation points {tone: complex} for one DMT symbol's data frame."""
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    need = data_bits(bits)
    if need != 8 * len(frame):
        raise ValueError(f"frame has {8 * len(frame)} bits, table carries {need}")
    return encode_bits(int.from_bytes(frame, "little"), table)


def encode_bits(stream, table, order=None):
    """Integer input for rate converters whose outputs need not be octet aligned."""
    lib = dmt.native()
    if lib is None:
        return python_encode_bits(stream, table, order)
    groups, x, y, gain, _, capacity = _plan(table, order)
    if stream < 0 or stream.bit_length() > capacity:
        raise ValueError("symbol exceeds coded bitmap capacity")
    data = stream.to_bytes(capacity // 8 + 1, "little")
    out = array("d", bytes(32 * len(groups)))
    if lib.oa_trellis_encode(_constellations(), len(groups), dmt.address(x), dmt.address(y),
                             dmt.address(gain), data, len(data), dmt.address(out)):
        raise AssertionError("trellis did not return to state 0")
    points = {}
    for n, (xt, yt) in enumerate(groups):
        if xt is not None:
            points[xt] = complex(out[4 * n], out[4 * n + 1])
        points[yt] = complex(out[4 * n + 2], out[4 * n + 3])
    return points


def python_encode_bits(stream, table, order=None):
    """encode_bits in Python (the reference for the native kernel)."""
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    groups = pairs(bits, order)
    if stream < 0 or stream.bit_length() > data_bits(bits, order):
        raise ValueError("symbol exceeds coded bitmap capacity")
    state = 0
    out = {}
    for n, (xt, yt) in enumerate(groups):
        x, y = (bits[xt] if xt else 0), bits[yt]
        final = n >= len(groups) - ZERO_FORCED
        if xt is None:                       # u = (tz, ..., t2, 0, t1, 0)
            zprime = y + 1
            take = y - 1
            t = stream & ((1 << take) - 1)
            stream >>= take
            u = [0] * (zprime + 1)
            u[2] = t & 1
            for i in range(2, take + 1):
                u[i + 2] = (t >> (i - 1)) & 1
        else:
            zprime = x + y - 1
            take = zprime - 2 if final else zprime
            t = stream & ((1 << take) - 1)
            stream >>= take
            u = [0] * (zprime + 1)
            first = 3 if final else 1
            for i in range(first, zprime + 1):
                u[i] = (t >> (i - first)) & 1
            if final:
                u[1] = ((state >> 1) ^ (state >> 3)) & 1
                u[2] = (state >> 2) & 1
        u[0] = state & 1
        v, w = _split(u, x, y, zprime)
        if xt is not None:
            out[xt] = modulate(v, x) * table[xt - 1].gain / 512
        out[yt] = modulate(w, y) * table[yt - 1].gain / 512
        state = next_state(state, u[1], u[2])
    if state:
        raise AssertionError("trellis did not return to state 0")
    return out


def _snap(value, residue, limit):
    """Nearest odd integer ≡ residue (mod 4) within ±limit."""
    low = -limit + (residue - -limit) % 4
    high = limit - (limit - residue) % 4
    return max(low, min(high, 4 * round((value - residue) / 4) + residue))


def _nearest(z, b):
    """For each 2-D coset c: (squared distance, label) of the nearest point."""
    points, inverse, scale, limit = constellation(b)
    px, py = z.real / scale, z.imag / scale
    result = []
    for c in range(4):
        rx, ry = 3 if c & 2 else 1, 3 if c & 1 else 1     # X mod 4, Y mod 4.
        x0, y0 = _snap(px, rx, limit), _snap(py, ry, limit)
        if (x0, y0) in inverse:
            result.append(((x0 - px) ** 2 + (y0 - py) ** 2, inverse[(x0, y0)]))
            continue
        best = None
        for reach in (1, 2, 4, 8):
            for dx in range(-reach, reach + 1):
                for dy in range(-reach, reach + 1):
                    p = (x0 + 4 * dx, y0 + 4 * dy)
                    if p in inverse:
                        d = (p[0] - px) ** 2 + (p[1] - py) ** 2
                        if best is None or d < best[0]:
                            best = (d, inverse[p])
            if best:
                break
        if best is None:
            # Beyond a corner of a large cross constellation (15 bits: the
            # missing corners are wider than the search reaches): the
            # nearest point of the whole coset, lowest label on a tie.
            for (x, y), label in sorted(inverse.items(), key=lambda item: item[1]):
                if x % 4 == rx and y % 4 == ry:
                    d = (x - px) ** 2 + (y - py) ** 2
                    if best is None or d < best[0]:
                        best = (d, label)
        result.append(best)
    return result


# --- Native kernels (native/src/adsl.rs) ---------------------------------------

_plans = {}


def _plan(table, order):
    """4-D symbols of a coded table as the kernels take them: tones, bits,
    gains and decoder divisors. Kept for tables that cannot change (tuples)."""
    key = (id(table), id(order))
    hit = _plans.get(key)
    if hit is not None and hit[0] is table and hit[1] is order:
        return hit[2]
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    groups = pairs(bits, order)
    gains = [(table[xt - 1].gain if xt else 0, table[yt - 1].gain) for xt, yt in groups]
    plan = (groups,
            array("B", (bits[xt] if xt else 0 for xt, _ in groups)),
            array("B", (bits[yt] for _, yt in groups)),
            array("d", (float(g) for pair in gains for g in pair)),
            array("d", (g / 512 for pair in gains for g in pair)),
            data_bits(bits, order))
    if isinstance(table, tuple) and (order is None or isinstance(order, tuple)):
        if len(_plans) > 256:
            _plans.clear()
        _plans[key] = (table, order, plan)
    return plan


class WaveformTransmitter:
    """Native coded symbol with the default G.dmt grid, prefix and PSD stats."""

    def __init__(self, table, scale, pilot):
        self.table = table
        self.scale = scale
        self.lib = dmt.native_float_fft(dmt.N)
        if self.lib is None:
            raise RuntimeError("native DMT transform is not available")
        groups, self.x, self.y, self.gain, _, self.capacity = _plan(table, None)
        self.tones = array("I", (k or 0 for pair in groups for k in pair))
        if any(k >= dmt.N // 2 for k in self.tones) or (pilot is not None and
                not 0 < pilot < min(dmt.N // 2, len(table) + 1)):
            raise ValueError("coded tone outside the DMT grid")
        self.pilot = pilot or 0
        self.pilot_gain = table[pilot - 1].gain / 512 if pilot else 0.0
        self.loaded = tuple(dict.fromkeys(k for k in (*self.tones, self.pilot) if k))
        self.rev, self.tw = dmt.native_plan(dmt.N)
        self.constellations = _constellations()
        self.scratch = array("d", [0.0]) * (2 * dmt.N)
        self.power = array("d", [0.0]) * (dmt.N // 2)
        self.stats = array("d", [0.0, 0.0])
        a = dmt.address
        self.plan = (self.constellations, len(groups), a(self.x), a(self.y), a(self.gain))
        self.output_plan = (a(self.tones), dmt.N, dmt.CP, self.scale, a(self.rev), a(self.tw),
                            dmt.native_fused(), self.pilot, self.pilot_gain,
                            a(self.scratch), a(self.power))

    def __call__(self, frame):
        if 8 * len(frame) != self.capacity:
            raise ValueError(f"frame has {8 * len(frame)} bits, table carries {self.capacity}")
        out = array("d", [0.0]) * dmt.SYMBOL
        if self.lib.oa_trellis_transmit(*self.plan, frame, len(frame), *self.output_plan,
                                       dmt.address(out), dmt.address(self.stats)):
            raise AssertionError("trellis did not return to state 0")
        return out


def decode(points, table):
    """Viterbi decoding of equalized points back to the data frame bytes."""
    size = data_bits({i: e.bits for i, e in enumerate(table, 1)})
    if size % 8:
        raise ValueError("coded bitmap does not carry whole bytes")
    return decode_bits(points, table).to_bytes(size // 8, "little")


def decode_bits(points, table, order=None):
    lib = dmt.native()
    if lib is not None:
        groups, x, y, _, div, _ = _plan(table, order)
        z = array("d")
        for xt, yt in groups:
            v = points[xt] if xt else 0j
            w = points[yt]
            z.extend((v.real, v.imag, w.real, w.imag))
        out = bytearray(4 * len(groups) + 1)
        buf = (ctypes.c_char * len(out)).from_buffer(out)
        lib.oa_trellis_decode(_constellations(), len(groups), dmt.address(x), dmt.address(y),
                              dmt.address(z), dmt.address(div), buf)
        return int.from_bytes(out, "little")
    return python_decode_bits(points, table, order)


def python_decode_bits(points, table, order=None):
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    groups = pairs(bits, order)
    metrics = [0.0] + [math.inf] * 15
    history = []
    for n, (xt, yt) in enumerate(groups):
        x, y = (bits[xt] if xt else 0), bits[yt]
        dv = _nearest(points[xt] / (table[xt - 1].gain / 512), x) if xt else None
        dw = _nearest(points[yt] / (table[yt - 1].gain / 512), y)
        final = n >= len(groups) - ZERO_FORCED
        new = [math.inf] * 16
        back = [None] * 16
        for s in range(16):
            here = metrics[s]
            if here == math.inf:
                continue
            for u1, u2, t, choices in _BRANCHES[s]:
                if final and (u1, u2) != _FORCE[s]:
                    continue
                if xt is None:
                    if u1:
                        continue
                    u3, v, w = choices[0]
                    best = (dw[w][0], u3, 0, dw[w][1])
                else:
                    (a3, av, aw), (b3, bv, bw) = choices
                    ma, mb = dv[av][0] + dw[aw][0], dv[bv][0] + dw[bw][0]
                    best = ((ma, a3, dv[av][1], dw[aw][1]) if ma <= mb
                            else (mb, b3, dv[bv][1], dw[bw][1]))
                total = here + best[0]
                if total < new[t]:
                    new[t] = total
                    back[t] = (s, u1, u2) + best[1:]
        metrics = new
        history.append(back)

    state = 0
    decisions = []
    for back in reversed(history):
        s, u1, u2, u3, v, w = back[state]
        decisions.append((u1, u2, u3, v, w))
        state = s
    decisions.reverse()

    stream, shift = 0, 0
    for n, ((xt, yt), (u1, u2, u3, v, w)) in enumerate(zip(groups, decisions)):
        x, y = (bits[xt] if xt else 0), bits[yt]
        final = n >= len(groups) - ZERO_FORCED
        zprime = y + 1 if xt is None else x + y - 1
        u = [0] * (zprime + 1)
        u[1], u[2], u[3] = u1, u2, u3
        for j in range(2, x):
            u[j + 2] = (v >> j) & 1
        for j in range(2, y):
            u[zprime - y + 1 + j] = (w >> j) & 1
        if xt is None:
            t = [u[2]] + [u[i + 2] for i in range(2, y)]
        elif final:
            t = u[3:]
        else:
            t = u[1:]
        for bit in t:
            stream |= bit << shift
            shift += 1
    return stream
