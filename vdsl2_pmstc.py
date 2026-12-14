"""G.993.2 PMS-TC: one latency path with OH frame Type 1 (clause 9).

A latency path builds mux data frames (MDFs) of ceil(Gp/Tp) + Bp0 + Bp1
octets: Opi overhead octets first, then bearer channel #0 and #1 (9.5.1).
Over an OH subframe of Tp MDFs the Opi add up to Gp (9.5.2.1); MDFs with
one fewer overhead octet carry one more octet of bearer #0. Mp MDFs are
scrambled (9.2), get Rp Reed-Solomon octets (9.3) and go through the
convolutional interleaver with block I = NFECp/q and depth Dp (9.4).
The PMD takes Lp bits per data symbol, least significant first (9.5.3.2).

The overhead octets form OH frames of SEQp octets (Table 9-4, Type 1):
the CRC-8 of the previous OH frame period, a Syncbyte (AC16 at the start
of each OH superframe of Fp frames, else 3C16), the indicator octets
IB-1 to IB-3 (Table 9-5, active low, unused bits one), NTR (FF16 when
not carried) and the eoc message octets. eoc messages travel in the HDLC
frames of 8.2.3 with the G.997.1 FCS and transparency, flags filling the
gaps. The CRC covers every MDF octet of the period except the CRC octet,
before scrambling, LSB first; the first one is zero (9.5.2.3).

Table 9-8's derived parameters (NFEC, PERB, U, SEQ, OR, msg, NDR, PER),
the Opi rules, 1/S (9.5.5), INP without erasure (9.6) and delay (9.7)
are computed from the primary parameters. Rates are in bit/s here
rather than kbit/s.

Not modelled: the second latency path and ROC mode (OH frame Type 2),
ToD synchronization octets, dynamic interleaver depth change and OLR.
"""
from array import array
from collections import deque
from ctypes import create_string_buffer, string_at
from dataclasses import dataclass, field
from fractions import Fraction
import math

import clear_eoc
import dmt
import gdmt_data
import phy
import rs

VALID_M = (1, 2, 4, 8, 16)
VALID_R = (0, 2, 4, 6, 8, 10, 12, 14, 16)
SYNC_SUPER, SYNC = 0xAC, 0x3C
Q_OCTETS = 17000                 # Table 9-8, PERBp.
TDR0 = 7_880_000                 # bit/s.
MSG_MAX = 256_000
TYPE1_FIXED = 6                  # CRC, Syncbyte, IB-1..3, NTR.


def data_symbol_rate(profile):
    """fs: DMT symbols per second less one sync symbol in 257 (10.4.4)."""
    return Fraction(profile.sample_rate, profile.symbol) * Fraction(256, 257)


@dataclass(frozen=True)
class Path:
    """Primary framing parameters of Table 9-8 for one latency path."""
    b: tuple                     # (Bp0, Bp1) octets per MDF.
    r: int
    m: int
    t: int
    g: int
    f: int
    l: int                       # Bits per data symbol.
    d: int                       # Interleaver depth.
    q: int = 1                   # Interleaver blocks per codeword.

    @property
    def nfec(self):
        return self.m * (-(-self.g // self.t) + sum(self.b)) + self.r

    @property
    def k(self):
        return self.nfec - self.r

    @property
    def block(self):
        """Interleaver block size I."""
        return self.nfec // self.q

    def overhead(self, i):
        """Opi, the overhead octets in MDF #i (1-based) of the OH subframe."""
        low = self.g // self.t
        return -(-self.g // self.t) if i <= self.g - self.t * low else low

    @property
    def s(self):
        return Fraction(8 * self.nfec, self.l)

    def tdr(self, fs):
        return self.l * fs

    def perb(self, fs):
        tdr = self.tdr(fs)
        q = Fraction(Q_OCTETS) if tdr >= TDR0 else Q_OCTETS * tdr / TDR0
        unit = Fraction(self.t * self.nfec, self.m)
        return unit * math.floor(q / unit)

    def u(self, fs):
        return self.perb(fs) * self.m / (self.nfec * self.t)

    def seq(self, fs):
        return self.u(fs) * self.g

    def overhead_rate(self, fs):
        return Fraction(self.g * self.m, self.t) / self.s * 8 * fs

    def msg_rate(self, fs):
        seq = self.seq(fs)
        return self.overhead_rate(fs) * (seq - TYPE1_FIXED) / seq

    def net_rate(self, fs, n=None):
        """NDRp, or NDRpn for bearer n."""
        per = 8 * self.m * fs / self.s
        if n == 0:
            return (self.b[0] + Fraction(-(-self.g // self.t)) - Fraction(self.g, self.t)) * per
        if n == 1:
            return self.b[1] * per
        return (self.k - Fraction(self.g * self.m, self.t)) * per

    def per_ms(self, fs):
        return 1000 * 8 * self.perb(fs) / (self.l * fs)

    @property
    def codewords_per_symbol(self):
        """1/S for this path: ceiling(1/Sp) (9.5.5)."""
        return math.ceil(1 / self.s)

    @property
    def inp(self):
        """INP_no_erasurep in DMT symbols (9.6)."""
        return Fraction(8 * self.d * (self.r // (2 * self.q)), self.l)

    def delay_ms(self, fs):
        """Interleaver delay (9.7)."""
        return 1000 * self.s * (self.d - 1) / (self.q * fs) * (1 - Fraction(self.q, self.nfec))

    def rule2(self):
        ms = math.ceil(Fraction(self.m) / self.s)
        return (self.g // self.t * ms + ms // self.t * (self.g % self.t)
                + min(ms % self.t, self.g % self.t))

    def problems(self, profile, *, direction="down", msg_min=16_000):
        """Ways this path breaks clause 9 for a VDSL2 PhyProfile."""
        fs = data_symbol_rate(profile)
        vdsl2 = phy.G993_2_PROFILES[profile.name.split()[1]]
        out = []
        if self.m not in VALID_M:
            out.append(f"Mp = {self.m} is not 1, 2, 4, 8 or 16")
        if self.r not in VALID_R:
            out.append(f"Rp = {self.r} is not an even value up to 16")
        if self.t % self.m or not 1 <= self.t <= 64:
            out.append(f"Tp = {self.t} must be a multiple of Mp up to 64")
        if not 1 <= self.g <= 32:
            out.append(f"Gp = {self.g} outside 1..32")
        if -(-self.g // self.t) > 8:
            out.append("more than 8 overhead octets in an MDF")
        if not 1 <= self.f <= 255:
            out.append(f"Fp = {self.f} outside 1..255")
        if not all(0 <= b <= 254 for b in self.b):
            out.append("Bpn outside 0..254")
        if not 32 <= self.nfec <= 255:
            out.append(f"NFEC = {self.nfec} outside 32..255")
        if not 1 <= self.q <= 8 or self.nfec % self.q:
            out.append(f"NFEC = {self.nfec} is not q x I with q = {self.q} in 1..8")
        if math.gcd(self.d, self.block) != 1:
            out.append(f"D = {self.d} and I = {self.block} are not co-prime")
        if not 1 <= self.d <= vdsl2.d_max:
            out.append(f"D = {self.d} outside 1..{vdsl2.d_max}")
        if self.s > 64:
            out.append(f"Sp = {float(self.s):.2f} exceeds 64")
        if Fraction(self.m) / self.s > 64:
            out.append("Rule 1: Mp/Sp exceeds 64")
        if self.rule2() > 8:
            out.append("Rule 2: more than 8 overhead octets per symbol")
        limit = vdsl2.inverse_s[direction == "up"]
        if self.codewords_per_symbol > limit:
            out.append(f"1/S = {self.codewords_per_symbol} exceeds (1/S)max = {limit}")
        if self.u(fs) < 1:
            out.append("the OH frame holds no OH subframe")
        elif self.seq(fs) <= TYPE1_FIXED:
            out.append("the OH frame has no room for messages")
        elif not msg_min < self.msg_rate(fs) < MSG_MAX:
            out.append(f"msg = {float(self.msg_rate(fs)) / 1000:.1f} kbit/s outside "
                       f"{msg_min / 1000:g}..{MSG_MAX / 1000:g}")
        return out


def coprime_depth(d, block):
    while math.gcd(d, block) != 1:
        d += 1
    return d


def choose(l, profile, *, direction="down", r=16, d=8, f=8, msg_min=16_000, target=64_000):
    """Single-bearer framing for Lp bits: NFEC as large as allowed, then the
    Tp and Gp whose message rate comes nearest `target`."""
    best = None
    for nfec in range(255, 31, -1):
        for t in range(1, 65):
            for g in range(1, 33):
                b0 = nfec - r - -(-g // t)
                if b0 < 1 or b0 > 254:
                    continue
                trial = Path(b=(b0, 0), r=r, m=1, t=t, g=g, f=f, l=l,
                             d=coprime_depth(d, nfec))
                if trial.problems(profile, direction=direction, msg_min=msg_min):
                    continue
                fs = data_symbol_rate(profile)
                score = abs(trial.msg_rate(fs) - target)
                if best is None or score < best[0]:
                    best = (score, trial)
        if best:
            return best[1]
    raise ValueError(f"no valid single-bearer framing for Lp = {l}")


# --- Overhead -----------------------------------------------------------------

def indicators(*, los=False, rdi=False, lpr=False):
    """IB-1, IB-2, IB-3 of Table 9-5: active low, unused bits one."""
    return bytes([0xFF & ~(los << 7) & ~(rdi << 6) & ~(lpr << 5), 0xFF, 0xFF])


def read_indicators(octets):
    ib1 = octets[0]
    return {"los": not ib1 >> 7 & 1, "rdi": not ib1 >> 6 & 1, "lpr": not ib1 >> 5 & 1}


PRIORITY = {"high": 0, "normal": 1, "low": 2, "near high": 3}


def eoc_frame(message, *, priority="normal", response=False):
    """One HDLC-encapsulated eoc message (8.2.3, 8.2.4.1)."""
    if not 1 <= len(message) <= 1024:
        raise ValueError("eoc messages are 1 to 1024 octets")
    return clear_eoc.stuffed(bytes([PRIORITY[priority], int(bool(response)) << 1]) + bytes(message))


class EocReceiver(clear_eoc.Receiver):
    """eoc messages as (priority, response, message)."""
    NAMES = {v: k for k, v in PRIORITY.items()}

    def header_ok(self, address, control):
        return not address & 0xFC and not control & 0xFD

    def accept(self, body):
        self.frames.append((self.NAMES[body[0]], bool(body[1] & 2), body[2:]))


@dataclass
class Overhead:
    """What a transmitter's OH frames carry."""
    indicators: bytes = field(default_factory=indicators)
    ntr: int = 0xFF
    messages: deque = field(default_factory=deque)

    def send(self, message, **header):
        self.messages.extend(eoc_frame(message, **header))


def _role(index, seq):
    """The OH frame field of OH octet `index` (Table 9-4, Type 1)."""
    o = index % seq
    return ("crc", "sync", "ib1", "ib2", "ib3", "ntr")[o] if o < TYPE1_FIXED else "msg"


# --- Interleaver (9.4) ----------------------------------------------------------

class _DelayLine:
    def __init__(self, block, depth):
        if block < 1 or depth < 1 or math.gcd(block, depth) != 1:
            raise ValueError("interleaver block and depth must be positive and coprime")
        self.block, self.step = block, depth - 1
        # Keep the same ring and cursors when switching native mode midstream.
        self.ring = array("B", bytes(1 + (block - 1) * self.step))
        self.n_in = self.n_out = 0
        self._scratch = None

    def _buffer(self, size):
        if self._scratch is None or len(self._scratch) < size:
            self._scratch = create_string_buffer(size)
        return self._scratch

    def push(self, data):
        data = bytes(data)
        if not data or len(self.ring) == 1:
            self.n_in += len(data)
            self.n_out += len(data)
            return data
        lib = dmt.native()
        out = self._native(lib, data) if lib is not None else self._python(data)
        self.n_in += len(data)
        self.n_out += len(out)
        return out


class Interleaver(_DelayLine):
    """Byte j of each I-byte block is delayed (D - 1) x j bytes."""

    def _native(self, lib, data):
        out = self._buffer(len(data))
        lib.oa_vdsl_interleave(len(data), data, out, dmt.address(self.ring),
                               self.block, self.step, self.n_in)
        return string_at(out, len(data))

    def _python(self, data):
        ring, block, step = self.ring, self.block, self.step
        span = len(ring)
        out = bytearray(len(data))
        for offset, byte in enumerate(data):
            index = self.n_in + offset
            ring[(index + step * (index % block)) % span] = byte
            slot = index % span
            out[offset] = ring[slot]
            ring[slot] = 0
        return bytes(out)


class Deinterleaver(_DelayLine):
    """Releases input byte n once line byte n + (D - 1)(n mod I) has arrived."""

    def _native(self, lib, data):
        out = self._buffer(len(data) + len(self.ring) - 1)
        n = lib.oa_vdsl_deinterleave(len(data), data, out, dmt.address(self.ring),
                                    self.block, self.step, self.n_in, self.n_out)
        return string_at(out, n)

    def _python(self, data):
        ring, block, step = self.ring, self.block, self.step
        span = len(ring)
        start = self.n_out
        source = start + step * (start % block)
        out = bytearray()
        for index, byte in enumerate(data, self.n_in):
            ring[index % span] = byte
            while source <= index:
                out.append(ring[source % span])
                start += 1
                source = start + step * (start % block)
        return bytes(out)


# --- Transmitter ----------------------------------------------------------------

class _Bits:
    def __init__(self):
        self.value = self.count = 0

    def put(self, data):
        self.value |= int.from_bytes(data, "little") << self.count
        self.count += 8 * len(data)

    def take(self, n):
        out = self.value & ((1 << n) - 1)
        self.value >>= n
        self.count -= n
        return out


class Transmitter:
    """Bearer channels and overhead in, Lp bits per data symbol out."""

    def __init__(self, path, profile, bearers):
        self.path = path
        self.seq = int(path.seq(data_symbol_rate(profile)))
        self.bearers = bearers           # {n: callable(count) -> bytes}
        self.overhead = Overhead()
        self.scrambler = gdmt_data.Scrambler()
        self.interleaver = Interleaver(path.block, path.d)
        self.mdf = self.oh = 0
        self.crc_input = bytearray()
        self.bits = _Bits()

    def _bearer(self, n, count):
        if not count:
            return b""
        return bytes(self.bearers[n](count)) if n in self.bearers else bytes(count)

    def _oh_octet(self):
        role = _role(self.oh, self.seq)
        frame = self.oh // self.seq
        if role == "crc":
            octet = gdmt_data.crc8(self.crc_input) if frame else 0
            self.crc_input = bytearray()
        elif role == "sync":
            octet = SYNC_SUPER if frame % self.path.f == 0 else SYNC
        elif role.startswith("ib"):
            octet = self.overhead.indicators[int(role[2]) - 1]
        elif role == "ntr":
            octet = self.overhead.ntr
        else:
            octet = self.overhead.messages.popleft() if self.overhead.messages else clear_eoc.FLAG
        self.oh += 1
        if role != "crc":
            self.crc_input.append(octet)
        return octet

    def mux_data_frame(self):
        path = self.path
        o = path.overhead(self.mdf % path.t + 1)
        frame = bytearray(self._oh_octet() for _ in range(o))
        body = self._bearer(0, path.b[0] + -(-path.g // path.t) - o) + self._bearer(1, path.b[1])
        self.crc_input += body
        self.mdf += 1
        return bytes(frame) + body

    def codeword(self):
        data = self.scrambler(b"".join(self.mux_data_frame() for _ in range(self.path.m)))
        return self.interleaver.push(data + rs.encode(data, self.path.r))

    def symbol(self):
        while self.bits.count < self.path.l:
            self.bits.put(self.codeword())
        return self.bits.take(self.path.l)


# --- Receiver -------------------------------------------------------------------

@dataclass
class Report:
    codewords: int = 0
    corrected: int = 0
    uncorrectable: int = 0
    crc_checked: int = 0
    crc_errors: int = 0
    superframes: int = 0         # AC16 Syncbytes seen.
    sync_errors: int = 0         # Syncbytes neither AC16 nor 3C16, or AC16 out of place.


class Receiver:
    """Lp bits per data symbol in, bearer channels and overhead out."""

    def __init__(self, path, profile, sinks):
        self.path = path
        self.seq = int(path.seq(data_symbol_rate(profile)))
        self.sinks = sinks               # {n: callable(bytes)}
        self.report = Report()
        self.deinterleaver = Deinterleaver(path.block, path.d)
        self.descrambler = gdmt_data.Scrambler(descramble=True)
        self.bits = _Bits()
        self.pending = bytearray()
        self.mdf = self.oh = 0
        self.crc_input = bytearray()
        self.indicators = bytearray(b"\xff" * 3)
        self.ntr = 0xFF
        self.eoc = EocReceiver()

    @property
    def messages(self):
        return self.eoc.frames

    def symbol(self, value):
        self.bits.value |= value << self.bits.count
        self.bits.count += self.path.l
        whole = self.bits.count // 8
        if whole:
            self.pending += self.deinterleaver.push(self.bits.take(8 * whole).to_bytes(whole, "little"))
        n = self.path.nfec
        while len(self.pending) >= n:
            self._codeword(bytes(self.pending[:n]))
            del self.pending[:n]

    def _codeword(self, word):
        path = self.path
        self.report.codewords += 1
        try:
            message, fixed = rs.decode(word, path.r)
            self.report.corrected += fixed
        except rs.DecodeFailure:
            message = word
            self.report.uncorrectable += 1
        data = self.descrambler(message[:path.k])
        size = path.k // path.m
        for i in range(path.m):
            self._mux_data_frame(data[i * size:(i + 1) * size])

    def _oh_octet(self, octet):
        role = _role(self.oh, self.seq)
        frame = self.oh // self.seq
        if role == "crc":
            if frame:                    # The first CRC is ZERO by definition.
                self.report.crc_checked += 1
                self.report.crc_errors += octet != gdmt_data.crc8(self.crc_input)
            self.crc_input = bytearray()
        else:
            self.crc_input.append(octet)
        if role == "sync":
            expected = SYNC_SUPER if frame % self.path.f == 0 else SYNC
            self.report.superframes += octet == SYNC_SUPER
            self.report.sync_errors += octet != expected
        elif role.startswith("ib"):
            self.indicators[int(role[2]) - 1] = octet
        elif role == "ntr":
            self.ntr = octet
        elif role == "msg":
            self.eoc.push(bytes([octet]))
        self.oh += 1

    def _mux_data_frame(self, frame):
        path = self.path
        o = path.overhead(self.mdf % path.t + 1)
        for octet in frame[:o]:
            self._oh_octet(octet)
        body = frame[o:]
        self.crc_input += body
        b0 = path.b[0] + -(-path.g // path.t) - o
        if 0 in self.sinks and b0:
            self.sinks[0](body[:b0])
        if 1 in self.sinks and path.b[1]:
            self.sinks[1](body[b0:])
        self.mdf += 1
