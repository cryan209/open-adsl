"""G.992.3 PMS-TC: latency paths, mux data frames and the overhead channel.

This is clause 7 of G.992.3 (04/2009), used by G.992.5 unchanged. Each
latency path #p builds mux data frames (MDFs) of Kp octets: a sync octet
(or, when Tp > 1, an extra octet from its first frame bearer) followed by
Bp,n octets from each frame bearer (7.7.1.1). Mp MDFs are scrambled
(7.7.1.3), get Rp Reed-Solomon octets (7.7.1.4) and are convolutionally
interleaved to depth Dp (7.7.1.5). Frame multiplexing takes Lp bits of
each path per DMT symbol, path 3 first, least significant bit first (7.7.2).

The sync octets of a path repeat the overhead structure of Table 7-14:
the CRC of the previous repetition (7.7.1.2), the bit-oriented indicators
on the lowest-delay path (Table 7-15), a reserved FF octet and MSGC
octets of the message channel on path MSGLP. Messages travel in MDLC
frames (Table 7-16): G.997.1 HDLC with a priority address and a
command/response control field, flags filling the gaps.

The scrambler, CRC-8, Reed-Solomon code and interleaver are the G.992.1
ones from gdmt_data and rs: G.992.3 keeps their polynomials and bit order.
The CRC octet carries crc_i in bit i, as G.992.1's sync byte does.

The overhead message protocol (priorities, timeouts, segmentation, 7.8.2.4)
and the first CRC's value (implementation specific; the bench sends 0) are
left to callers. The message overhead rate is ORp x MSGC / SEQp, the share
of sync octets that carry messages.
"""
from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction
import math

import clear_eoc
import gdmt_data
import rs

VALID_M = (1, 2, 4, 8, 16)
VALID_R = (0, 2, 4, 6, 8, 10, 12, 14, 16)
VALID_D = (1, 2, 4, 8, 16, 32, 64)
EXTRA_D0_DOWN = (96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448, 480, 511)
RESERVED = 0xFF
MSGMAX = 64000


@dataclass(frozen=True)
class Path:
    """Control parameters of one latency path (Table 7-6)."""
    b: tuple            # Bp,n: octets of frame bearer n per MDF.
    m: int              # MDFs per FEC data frame.
    t: int              # MDFs per sync octet.
    r: int              # RS redundancy octets per codeword.
    d: int              # Interleaving depth.
    l: int              # Bits per DMT symbol.

    @property
    def k(self):
        return sum(self.b) + 1

    @property
    def nfec(self):
        return self.m * self.k + self.r

    @property
    def s(self):
        """DMT symbols per FEC data frame (may be fractional)."""
        return Fraction(8 * self.nfec, self.l)

    def net_rate(self, n=None):
        """Net data rate in bit/s of the path, or of frame bearer n (Table 7-7)."""
        m, t, l, k, r = self.m, self.t, self.l, self.k, self.r
        if n is None:
            octets = t * k - 1
        else:
            first = next(i for i, v in enumerate(self.b) if v)
            octets = t * (self.b[n] + 1) - 1 if n == first else t * self.b[n]
        return Fraction(octets * m * l * 4000, t * (k * m + r))

    @property
    def overhead_rate(self):
        """ORp in bit/s: the sync octets."""
        return Fraction(self.m * self.l * 4000, self.t * (self.k * self.m + self.r))

    @property
    def delay_ms(self):
        """Sp x Dp / 4 ms, the nominal interleaving delay before Table 7-7's rounding."""
        return self.s * self.d / 4


@dataclass(frozen=True)
class Config:
    """A PMS-TC configuration: one to four latency paths (index = label p)."""
    paths: tuple
    msglp: int = 0
    msgc: int = 0

    @property
    def lowest(self):
        """The path carrying the indicator bits: lowest delay, then lowest label."""
        active = [p for p, path in enumerate(self.paths) if path]
        return min(active, key=lambda p: (self.paths[p].delay_ms, p))

    def seq(self, p):
        """SEQp (Table 7-7, Table 7-14)."""
        return (self.msgc if p == self.msglp else 0) + (6 if p == self.lowest else 2)

    def structure(self, p):
        """Role of each sync octet in one repetition of path p's overhead."""
        roles = ["crc"]
        if p == self.lowest:
            roles += ["ind0", "ind1", "ind2", "ind3"]
        roles.append("reserved")
        if p == self.msglp:
            roles += ["msg"] * self.msgc
        return roles

    def period_ms(self, p):
        """PERp: one repetition of the overhead structure."""
        path = self.paths[p]
        return path.t * path.s * self.seq(p) / (4 * path.m)

    def msg_rate(self):
        """Message-based overhead rate in bit/s."""
        p = self.msglp
        return self.paths[p].overhead_rate * self.msgc / self.seq(p)

    @property
    def bits(self):
        """Bits per DMT symbol across the paths."""
        return sum(path.l for path in self.paths if path)

    def problems(self, direction, nsc, *, msg_min=4000, at_init=True, interleaver_24k=False):
        """Table 7-8 checks; opt in to G.992.5's 24000-byte capability only if supported."""
        out = []
        active = [p for p, path in enumerate(self.paths) if path]
        if not 1 <= len(active) <= 4 or len(self.paths) > 4:
            out.append("one to four latency paths")
        if self.msglp not in active:
            out.append("MSGLP must name an enabled path")
        bearers = max(len(path.b) for p, path in enumerate(self.paths) if path)
        if not 1 <= bearers <= 4:
            out.append("one to four frame bearers")
        for n in range(bearers):
            if sum(1 for p in active if n < len(self.paths[p].b) and self.paths[p].b[n]) > 1:
                out.append(f"frame bearer {n} in more than one path")
        for p in active:
            path, name = self.paths[p], f"path {p}"
            down0 = direction == "down" and p == 0
            if any(not 0 <= v <= 254 for v in path.b) or sum(path.b) > 254:
                out.append(f"{name}: Bp,n outside 0..254")
            if path.m not in VALID_M or (path.r == 0 and path.m != 1):
                out.append(f"{name}: invalid Mp")
            if not 1 <= path.t <= 64:
                out.append(f"{name}: Tp outside 1..64")
            if path.r not in VALID_R:
                out.append(f"{name}: invalid Rp")
            depths = VALID_D + (EXTRA_D0_DOWN if down0 else ())
            if path.d not in depths or (path.r == 0 and path.d != 1):
                out.append(f"{name}: invalid Dp")
            elif path.d not in VALID_D and math.gcd(path.nfec, path.d) != 1:
                out.append(f"{name}: optional Dp must be co-prime with NFEC")
            if p == 0:
                limit = 16002 if direction == "down" else 1778
                if interleaver_24k and down0 and nsc == 512:
                    limit = 24000
                if (path.nfec - 1) * (path.d - 1) > limit:
                    out.append(f"{name}: (NFEC - 1)(D - 1) above {limit}")
            if path.nfec > 255:
                out.append(f"{name}: codeword longer than 255 octets")
            if not 8 <= path.l <= 15 * (nsc - 1):
                out.append(f"{name}: Lp outside 8..15(NSC - 1)")
            s, m = path.s, path.m
            low = Fraction(m, 16) if down0 else Fraction(m, 2)
            if not low <= s <= 32 * m:
                out.append(f"{name}: Sp outside its range for Mp")
            if not (Fraction(1, 16) if down0 else Fraction(1, 2)) <= s <= 64:
                out.append(f"{name}: Sp outside the delay range")
            if not 100 <= path.overhead_rate <= 64000:
                out.append(f"{name}: overhead rate outside 0.1..64 kbit/s")
            low_per, high_per = (15, 20) if at_init else (Fraction(15, 8), 160)
            if not low_per <= self.period_ms(p) <= high_per:
                out.append(f"{name}: overhead period outside {low_per}..{high_per} ms")
        if self.msglp in active and not msg_min <= self.msg_rate() < MSGMAX:
            out.append("message overhead rate outside MSGmin..MSGmax")
        return out

    def validate(self, direction, nsc, **options):
        problems = self.problems(direction, nsc, **options)
        if problems:
            raise ValueError("; ".join(problems))
        return self


def choose(l, direction, nsc, *, r=16, d=8, msg_min=6000):
    """Highest-rate valid single-path, single-bearer configuration for Lp = l.

    A bench policy, not a standard algorithm: Mp, Kp, Tp and MSGC are
    searched for the largest net rate at the given Rp and Dp.
    """
    best = None
    for m in (VALID_M if r else (1,)):
        k = min(255, (255 - r) // m)
        while k >= 2:
            path = Path(b=(k - 1,), m=m, t=1, r=r, d=d, l=l)
            down0 = direction == "down"
            low = Fraction(m, 16) if down0 else Fraction(m, 2)
            if path.s <= min(32 * m, 64) and path.s >= max(low, Fraction(1, 16) if down0 else Fraction(1, 2)):
                break
            k -= 1
        else:
            continue
        for t in range(64, 0, -1):
            path = Path(b=(k - 1,), m=m, t=t, r=r, d=d, l=l)
            for msgc in range(1, 256):
                config = Config((path,), 0, msgc)
                per = config.period_ms(0)
                if per > 20:
                    break
                if config.problems(direction, nsc, msg_min=msg_min):
                    continue
                if best is None or path.net_rate() > best.paths[0].net_rate():
                    best = config
                break
    if best is None:
        raise ValueError(f"no valid configuration for Lp = {l}")
    return best


def indicators(*, los=False, rdi=False, lpr=False, ntr=None, tib=0xFF):
    """The four bit-oriented overhead octets of Table 7-15 (active low)."""
    pmd = 0xFF & ~(los << 7) & ~(rdi << 6) & ~(lpr << 5)
    return bytes([0xFF if ntr is None else ntr & 0xFF, pmd, 0xFF, tib])


def read_indicators(octets):
    ntr, pmd, _, tib = octets
    return {"ntr": ntr, "los": not pmd >> 7 & 1, "rdi": not pmd >> 6 & 1,
            "lpr": not pmd >> 5 & 1, "tib": tib}


# --- MDLC overhead messages (7.8.2.3, 7.8.2.4.1) -------------------------------

def mdlc(message, *, priority=1, response=False, toggle=0):
    """One MDLC frame: priority 1-3 in the address, command/response control."""
    if not 1 <= priority <= 3:
        raise ValueError("priority must be 1, 2 or 3")
    if not 1 <= len(message) <= 1024:
        raise ValueError("message must be 1 to 1024 octets")
    control = int(bool(response)) << 1 | (toggle & 1)
    return clear_eoc.stuffed(bytes([priority - 1, control]) + bytes(message))


class MdlcReceiver(clear_eoc.Receiver):
    """MDLC frames as (priority, response, toggle, message)."""

    def header_ok(self, address, control):
        return address in (0, 1, 2) and not control & 0xFC

    def accept(self, body):
        address, control = body[0], body[1]
        self.frames.append((address + 1, bool(control & 2), control & 1, body[2:]))


# --- Transmitter ----------------------------------------------------------------

class _Bits:
    """An LSB-first bit queue of octets."""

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


class PathTransmitter:
    def __init__(self, config, p, bearers, overhead):
        self.path = config.paths[p]
        self.roles = config.structure(p)
        self.bearers = bearers            # {n: callable(count) -> bytes}
        self.overhead = overhead
        self.first = next((n for n, v in enumerate(self.path.b) if v), None)
        self.scrambler = gdmt_data.Scrambler()
        self.interleaver = gdmt_data.Interleaver(self.path.nfec, self.path.d)
        self.mdf = 0                      # Mux data frame selector counter.
        self.sync = 0                     # Overhead structure frame counter.
        self.crc_input = bytearray()
        self.crc = 0                      # First CRC: implementation specific.
        self.bits = _Bits()

    def _bearer(self, n, count):
        return bytes(self.bearers[n](count)) if n in self.bearers else bytes(count)

    def _sync_octet(self):
        """The next overhead octet and its role. The CRC octet covers the
        Tp x SEQp x Kp - 1 octets since the previous one (7.7.1.2)."""
        role = self.roles[self.sync % len(self.roles)]
        if role == "crc":
            if self.sync:
                self.crc = gdmt_data.crc8(self.crc_input)
            self.crc_input = bytearray()
            octet = self.crc
        elif role.startswith("ind"):
            octet = self.overhead.indicators[int(role[3])]
        elif role == "reserved":
            octet = RESERVED
        else:
            octet = self.overhead.message_octet()
        self.sync += 1
        return octet, role

    def mux_data_frame(self):
        path = self.path
        if self.mdf % path.t == 0:
            octet, role = self._sync_octet()
            frame = bytearray([octet])
            if role != "crc":
                self.crc_input += frame
        else:
            frame = bytearray(self._bearer(self.first, 1) if self.first is not None else b"\0")
            self.crc_input += frame
        body = b"".join(self._bearer(n, count) for n, count in enumerate(path.b) if count)
        frame += body
        self.crc_input += body
        self.mdf += 1
        return bytes(frame)

    def fec_frame(self):
        path = self.path
        data = self.scrambler(b"".join(self.mux_data_frame() for _ in range(path.m)))
        return self.interleaver.push(data + rs.encode(data, path.r))

    def take(self):
        while self.bits.count < self.path.l:
            self.bits.put(self.fec_frame())
        return self.bits.take(self.path.l)


@dataclass
class Overhead:
    """The control inputs a transmitter's overhead channel carries."""
    indicators: bytes = field(default_factory=indicators)
    messages: deque = field(default_factory=deque)

    def send(self, message, **header):
        self.messages.extend(mdlc(message, **header))

    def message_octet(self):
        return self.messages.popleft() if self.messages else clear_eoc.FLAG


class Transmitter:
    """Transmit PMS-TC: frame bearers and overhead in, PMD bits out."""

    def __init__(self, config, bearers):
        self.config = config
        self.overhead = Overhead()
        self.paths = {p: PathTransmitter(config, p, bearers, self.overhead)
                      for p, path in enumerate(config.paths) if path}

    def symbol(self):
        """One PMD.Bits.confirm: path 3's bits first, each least significant first."""
        value = shift = 0
        for p in sorted(self.paths, reverse=True):
            value |= self.paths[p].take() << shift
            shift += self.paths[p].path.l
        return value


# --- Receiver -------------------------------------------------------------------

@dataclass
class PathReport:
    codewords: int = 0
    corrected: int = 0          # Octets the RS decoder corrected.
    uncorrectable: int = 0
    crc_checked: int = 0
    crc_errors: int = 0


class PathReceiver:
    def __init__(self, config, p, sinks, report):
        self.path = config.paths[p]
        self.roles = config.structure(p)
        self.sinks = sinks
        self.report = report
        self.first = next((n for n, v in enumerate(self.path.b) if v), None)
        self.deinterleaver = gdmt_data.Deinterleaver(self.path.nfec, self.path.d)
        self.descrambler = gdmt_data.Scrambler(descramble=True)
        self.bits = _Bits()
        self.mdf = self.sync = 0
        self.crc_input = bytearray()
        self.indicators = bytearray(4)
        self.messages = MdlcReceiver()
        self.lowest = "ind0" in self.roles

    def push(self, bits):
        self.bits.value |= bits << self.bits.count
        self.bits.count += self.path.l
        whole = self.bits.count // 8
        if whole:
            data = self.bits.take(8 * whole).to_bytes(whole, "little")
            for word in self.deinterleaver.push(data):
                self._codeword(word)

    def _codeword(self, word):
        path = self.path
        self.report.codewords += 1
        try:
            message, fixed = rs.decode(word, path.r)
            self.report.corrected += fixed
        except rs.DecodeFailure:
            message = word[:path.m * path.k]
            self.report.uncorrectable += 1
        data = self.descrambler(message[:path.m * path.k])
        for i in range(path.m):
            self._mux_data_frame(data[i * path.k:(i + 1) * path.k])

    def _sync_octet(self, octet):
        role = self.roles[self.sync % len(self.roles)]
        if role == "crc":
            if self.sync:               # The first CRC is implementation specific.
                self.report.crc_checked += 1
                self.report.crc_errors += octet != gdmt_data.crc8(self.crc_input)
            self.crc_input = bytearray()
        elif role.startswith("ind"):
            self.indicators[int(role[3])] = octet
        elif role == "msg":
            self.messages.push(bytes([octet]))
        self.sync += 1
        return role

    def _mux_data_frame(self, frame):
        path = self.path
        if self.mdf % path.t == 0:
            if self._sync_octet(frame[0]) != "crc":
                self.crc_input.append(frame[0])
        else:
            self.crc_input.append(frame[0])
            if self.first is not None and self.first in self.sinks:
                self.sinks[self.first](frame[:1])
        self.crc_input += frame[1:]
        offset = 1
        for n, count in enumerate(path.b):
            if count:
                if n in self.sinks:
                    self.sinks[n](frame[offset:offset + count])
                offset += count
        self.mdf += 1


class Receiver:
    """Receive PMS-TC: PMD bits in, frame bearers and overhead out."""

    def __init__(self, config, sinks):
        self.config = config
        self.reports = {p: PathReport() for p, path in enumerate(config.paths) if path}
        self.paths = {p: PathReceiver(config, p, sinks, self.reports[p]) for p in self.reports}

    def symbol(self, value):
        shift = 0
        for p in sorted(self.paths, reverse=True):
            l = self.paths[p].path.l
            self.paths[p].push((value >> shift) & ((1 << l) - 1))
            shift += l

    @property
    def indicators(self):
        return read_indicators(self.paths[self.config.lowest].indicators)

    @property
    def messages(self):
        return self.paths[self.config.msglp].messages.frames
