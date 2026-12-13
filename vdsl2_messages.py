"""G.993.2 channel analysis and exchange messages (12.3.5.2).

Field layouts, multi-octet values most significant octet first (12.2.3):

- O-MSG 1 (Table 12-49) and R-MSG 2 (Table 12-60): capabilities, with the
  TPS-TC capabilities of Tables 12-50/12-61, bearer channel descriptors
  of Table 12-51 and PMS-TC capabilities of Tables 12-52/12-62.
- O-TPS (Table 12-53): TPS-TC configuration (Table 12-54) and maximum
  delay variation (Table 12-55). R-TPS-ACK (Table 12-63).
- O-PMS (Table 12-56) and R-PMS (Table 12-64): framing for upstream and
  downstream, as latency path descriptors (Table 12-57), ROC descriptors
  (Table 12-58) and bands descriptors (Table 12-22).
- O-PMD (Table 12-59) and R-PMD (Table 12-65): trellis, the bits and
  gains of every MEDLEY subcarrier in ascending order as [bbbb gggg gggg
  gggg] (gi unsigned with 9 fraction bits, as bitloading.UNITY), the tone
  ordering table in 12-bit pairs, t2n-1 in bits 0-11 and t2n in bits 12-23
  of three octets, R-PMD's showtime pilot tones (a tone descriptor,
  Table 12-33) and the initialization status.

The ITU-T G.998.4 and G.993.5 fields (variable length, Table 12-26) are
kept as opaque bytes, a single 00 when not supported. Rates are carried
in bit/s here and coded in the units the tables give.
"""
from dataclasses import dataclass, field

import vdsl2_pmstc

O_ACK, O_SIGNATURE, O_UPDATE, O_MSG1, O_PRM, O_TA_UPDATE, O_TPS, O_PMS, O_PMD = range(9)
R_ACK, R_MSG1, R_UPDATE, R_MSG2, R_PRM, R_TA_UPDATE, R_TPS_ACK, R_PMS, R_PMD = range(0x80, 0x89)
SUCCESS, CONFIG_ERROR, NOT_FEASIBLE, NOT_SUPPORTED = 0x80, 0x81, 0x82, 0x00
STM, ATM, PTM = 8, 4, 2                       # Table 12-54 TPS-TC type codes.
TYPES = (STM, ATM, PTM)
DISABLED = 0xF                                # Bearer-to-latency-path mapping (12-56 #3).
UNITY = 512


class MessageError(ValueError):
    pass


# --- Field codecs ---------------------------------------------------------------

class _Writer:
    def __init__(self, code):
        self.out = bytearray([code])

    def u(self, value, octets=1):
        self.out += int(value).to_bytes(octets, "big")
        return self

    def raw(self, data):
        self.out += bytes(data)
        return self

    def var(self, data):
        """Table 12-26 variable length field."""
        return self.u(len(data)).raw(data)

    def bytes(self):
        return bytes(self.out)


class _Reader:
    def __init__(self, data, name):
        self.data, self.pos, self.name = bytes(data), 0, name

    def u(self, octets=1):
        if self.pos + octets > len(self.data):
            raise MessageError(f"{self.name}: truncated at octet {self.pos}")
        value = int.from_bytes(self.data[self.pos:self.pos + octets], "big")
        self.pos += octets
        return value

    def raw(self, count):
        return bytes(self.u() for _ in range(count))

    def var(self):
        return self.raw(self.u())


def _pairs12(values):
    """12-bit values two to three octets: first in bits 0-11, second in 12-23."""
    values = list(values)
    out = bytearray()
    for i in range(0, len(values), 2):
        a = values[i]
        b = values[i + 1] if i + 1 < len(values) else 0
        if not 0 <= a < 4096 or not 0 <= b < 4096:
            raise MessageError("subcarrier indices are 12-bit")
        out += (b << 12 | a).to_bytes(3, "big")
    return bytes(out)


def _read_pairs12(r, count):
    out = []
    for _ in range((count + 1) // 2):
        v = r.u(3)
        out += [v & 0xFFF, v >> 12]
    return out[:count]


def _bands(w, bands):
    w.u(len(bands)).raw(_pairs12([x for band in bands for x in band]))


def _read_bands(r):
    flat = _read_pairs12(r, 2 * r.u())
    return tuple(zip(flat[0::2], flat[1::2]))


# --- Bearer channel descriptors and capabilities ----------------------------------

@dataclass(frozen=True)
class Bearer:
    """Table 12-51."""
    net_min: int = 8000             # bit/s, in units of 8 kbit/s.
    net_max: int = 8000
    net_reserve: int = None         # Not used in this version: equal to net_min.
    delay_max: int = 0              # ms; 0 no bound, 1 Dp = 1, 255 1 ms.
    inp: int = 0                    # Octet 8 (INP_min in bits 0-5, bits 6 and 7 flags).
    options: int = 0                # TPS-TC options.

    def write(self, w):
        reserve = self.net_min if self.net_reserve is None else self.net_reserve
        for rate in (self.net_min, self.net_max, reserve):
            w.u(rate // 8000, 2)
        w.u(self.delay_max).u(self.inp).u(self.options)

    @classmethod
    def read(cls, r):
        low, high, reserve = (8000 * r.u(2) for _ in range(3))
        return cls(low, high, None if reserve == low else reserve, r.u(), r.u(), r.u())


def _counts(byte):
    return {STM: byte >> 6 & 3, ATM: byte >> 4 & 3, PTM: byte >> 2 & 3}


def _count_byte(bearers):
    return sum(len(bearers.get(t, ())) << shift for t, shift in ((STM, 6), (ATM, 4), (PTM, 2)))


@dataclass(frozen=True)
class TpsCapabilities:
    """Tables 12-50 and 12-61: per direction, bearer descriptors by TPS-TC
    type, and the [s0a0p0 0 s1a1p1 0] bearer/type combinations."""
    down: dict = field(default_factory=lambda: {PTM: (Bearer(net_max=100_000_000),)})
    up: dict = field(default_factory=lambda: {PTM: (Bearer(net_max=50_000_000),)})
    combos_down: int = 0x20         # PTM on bearer channel 0.
    combos_up: int = 0x20

    def write(self, w):
        w.u(_count_byte(self.down)).u(_count_byte(self.up)).u(self.combos_down).u(self.combos_up)
        for side in (self.down, self.up):
            for t in TYPES:
                for b in side.get(t, ()):
                    b.write(w)

    @classmethod
    def read(cls, r):
        counts = [_counts(r.u()), _counts(r.u())]
        combos = r.u(), r.u()
        sides = [{t: tuple(Bearer.read(r) for _ in range(n)) for t, n in c.items() if n}
                 for c in counts]
        return cls(sides[0], sides[1], *combos)


@dataclass(frozen=True)
class PmsCapabilities:
    """Tables 12-52 and 12-62."""
    olr_down: int = 0               # [rrufdsii]
    olr_up: int = 0
    msg_down: int = 16_000          # bit/s, coded as kbit/s - 1.
    msg_up: int = 16_000
    max_down: tuple = (150_000_000, 0)   # Latency paths 0 and 1, bit/s in 8 kbit/s units.
    max_up: tuple = (100_000_000, 0)
    inverse_s_down: int = 64
    inverse_s_up: int = 64

    def write(self, w):
        w.u(self.olr_down).u(self.olr_up).u(self.msg_down // 1000 - 1).u(self.msg_up // 1000 - 1)
        for rate in (self.max_down[0], self.max_up[0], self.max_down[1], self.max_up[1]):
            w.u(rate // 8000, 2)
        w.u(self.inverse_s_down).u(self.inverse_s_up)

    @classmethod
    def read(cls, r):
        olr = r.u(), r.u()
        msg = 1000 * (r.u() + 1), 1000 * (r.u() + 1)
        d0, u0, d1, u1 = (8000 * r.u(2) for _ in range(4))
        return cls(*olr, *msg, (d0, d1), (u0, u1), r.u(), r.u())


# --- Messages --------------------------------------------------------------------

@dataclass(frozen=True)
class OMsg1:
    """Table 12-49. Margins in 0.1 dB."""
    tarsnrm: int = 60
    minsnrm: int = 0
    maxsnrm: int = 310
    ra_mode: int = 1
    ntr: int = 0
    tps: TpsCapabilities = field(default_factory=TpsCapabilities)
    pms: PmsCapabilities = field(default_factory=PmsCapabilities)
    ra_dsnrm: int = 0
    ra_dtime: int = 0
    ra_usnrm: int = 0
    ra_utime: int = 0
    flexible_oh: int = 0
    sos_steps_down: int = 0
    sos_steps_up: int = 0
    min_sos_br: tuple = (0, 0xFFFF)     # MIN-SOS-BR-ds0/ds1 in 8 kbit/s; FFFF unused bearer.
    sos_time: int = 0
    sos_ntones: int = 0
    sos_crc: int = 0
    max_sos: int = 0
    snrmoffset_roc: int = 0
    inpmin_roc: int = 0
    g998_4: bytes = b""
    g993_5: bytes = b""
    reinit_time: int = 10
    time_sync: int = 0
    code = O_MSG1

    def encode(self):
        w = _Writer(self.code).u(self.tarsnrm, 2).u(self.minsnrm, 2).u(self.maxsnrm, 2)
        w.u(self.ra_mode).u(self.ntr)
        self.tps.write(w)
        self.pms.write(w)
        for v in (self.ra_dsnrm, self.ra_dtime, self.ra_usnrm, self.ra_utime):
            w.u(v, 2)
        w.u(self.flexible_oh).u(self.sos_steps_down).u(self.sos_steps_up)
        w.u(self.min_sos_br[0], 2).u(self.min_sos_br[1], 2)
        w.u(self.sos_time).u(self.sos_ntones).u(self.sos_crc, 2).u(self.max_sos)
        w.u(self.snrmoffset_roc, 2).u(self.inpmin_roc)
        w.var(self.g998_4).var(self.g993_5).u(self.reinit_time).u(self.time_sync)
        return w.bytes()

    @classmethod
    def decode(cls, r):
        head = (r.u(2), r.u(2), r.u(2), r.u(), r.u())
        tps, pms = TpsCapabilities.read(r), PmsCapabilities.read(r)
        ra = tuple(r.u(2) for _ in range(4))
        sos = (r.u(), r.u(), r.u(), (r.u(2), r.u(2)), r.u(), r.u(), r.u(2), r.u())
        roc = (r.u(2), r.u())
        return cls(*head, tps, pms, *ra, *sos, *roc, r.var(), r.var(), r.u(), r.u())


@dataclass(frozen=True)
class RMsg2:
    """Table 12-60."""
    tps: TpsCapabilities = field(default_factory=TpsCapabilities)
    pms: PmsCapabilities = field(default_factory=PmsCapabilities)
    flexible_oh: int = 0
    sos_steps_down: int = 0
    sos_steps_up: int = 0
    g998_4: bytes = b""
    g993_5: bytes = b""
    time_sync: int = 0
    tsp: int = 10
    attndr_method: int = 0
    code = R_MSG2

    def encode(self):
        w = _Writer(self.code)
        self.tps.write(w)
        self.pms.write(w)
        w.u(self.flexible_oh).u(self.sos_steps_down).u(self.sos_steps_up)
        w.var(self.g998_4).var(self.g993_5).u(self.time_sync).u(self.tsp).u(self.attndr_method)
        return w.bytes()

    @classmethod
    def decode(cls, r):
        tps, pms = TpsCapabilities.read(r), PmsCapabilities.read(r)
        return cls(tps, pms, r.u(), r.u(), r.u(), r.var(), r.var(), r.u(), r.u(), r.u())


@dataclass(frozen=True)
class OTps:
    """Table 12-53 with Tables 12-54 and 12-55. Bearer tuples are indexed by
    bearer channel; None is an inactive bearer."""
    types_down: tuple = (PTM, 0)
    types_up: tuple = (PTM, 0)
    ratio: int = 100                # Downstream rate adaptation ratio, %.
    down: tuple = (Bearer(net_max=100_000_000, delay_max=8), None)
    up: tuple = (Bearer(net_max=50_000_000, delay_max=8), None)
    dv_max: tuple = (0xFF,)          # Per active downstream bearer, 0.1 ms; FF unbounded.
    roc_sos: int = 0
    g998_4: bytes = b""
    g993_5: bytes = b""
    time_sync: int = 0
    attndr_method: int = 0
    code = O_TPS

    def encode(self):
        w = _Writer(self.code)
        w.u(self.types_down[0] << 4 | self.types_down[1]).u(self.types_up[0] << 4 | self.types_up[1])
        w.u(self.ratio)
        for side, types in ((self.down, self.types_down), (self.up, self.types_up)):
            for bearer, t in zip(side, types):
                if t:
                    bearer.write(w)
        active = sum(1 for t in self.types_down if t)
        if len(self.dv_max) != active:
            raise MessageError("O-TPS: one DV_max per active downstream bearer")
        w.raw(self.dv_max).u(self.roc_sos)
        return w.var(self.g998_4).var(self.g993_5).u(self.time_sync).u(self.attndr_method).bytes()

    @classmethod
    def decode(cls, r):
        d, u = r.u(), r.u()
        types_down, types_up = (d >> 4, d & 15), (u >> 4, u & 15)
        ratio = r.u()
        down = tuple(Bearer.read(r) if t else None for t in types_down)
        up = tuple(Bearer.read(r) if t else None for t in types_up)
        dv = r.raw(sum(1 for t in types_down if t))
        return cls(types_down, types_up, ratio, down, up, tuple(dv), r.u(), r.var(), r.var(),
                   r.u(), r.u())


@dataclass(frozen=True)
class RTpsAck:
    """Table 12-63."""
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = R_TPS_ACK

    def encode(self):
        return _Writer(self.code).var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        return cls(r.var(), r.var())


def path_descriptor(path):
    """Table 12-57 for a vdsl2_pmstc.Path (or ten zero octets for None)."""
    if path is None:
        return bytes(10)
    w = _Writer(0).u(path.t).u(path.g).u(path.f).u(path.m).u(path.l, 2).u(path.r)
    return w.u(path.block).u(path.d, 2).bytes()[1:]


def read_path(r, b):
    t, g, f, m, l, rs, i, d = r.u(), r.u(), r.u(), r.u(), r.u(2), r.u(), r.u(), r.u(2)
    if not t:
        return None
    nfec = m * (-(-g // t) + sum(b)) + rs
    if not i or nfec % i:
        raise MessageError(f"latency path: I = {i} does not divide NFEC = {nfec}")
    return vdsl2_pmstc.Path(b=tuple(b), r=rs, m=m, t=t, g=g, f=f, l=l, d=d, q=nfec // i)


@dataclass(frozen=True)
class _Pms:
    """Fields common to O-PMS and R-PMS. `paths` holds the Path of latency
    paths 0 and 1; its b gives Bx0 and Bx1 when the bearer maps there."""
    paths: tuple = (None, None)
    msglp: int = 0
    mapping: int = 0x0F             # [cccc dddd]: bearer 0 in path 0, bearer 1 disabled.
    sos_bands: tuple = ()
    roc: bytes = bytes(10)
    g998_4: bytes = b""
    g993_5: bytes = b""

    def _bx(self):
        out = []
        for n, lp in enumerate((self.mapping >> 4, self.mapping & 15)):
            out.append(0 if lp == DISABLED else self.paths[lp].b[n])
        return out

    def _head(self, w):
        w.u(self.msglp).u(self.mapping)
        for bx in self._bx():
            w.u(bx)
        for path in self.paths:
            w.raw(path_descriptor(path))

    @staticmethod
    def _read_head(r):
        msglp, mapping, bx0, bx1 = r.u(), r.u(), r.u(), r.u()
        paths = []
        for p in range(2):
            b = tuple(bx if lp == p else 0 for bx, lp in ((bx0, mapping >> 4), (bx1, mapping & 15)))
            paths.append(read_path(r, b))
        return tuple(paths), msglp, mapping


@dataclass(frozen=True)
class OPms(_Pms):
    """Table 12-56: upstream framing and the delay octet limits."""
    max_delay_down: tuple = (0, 0)  # max_delay_octetDS,0/1.
    max_delay_up: tuple = (0, 0)
    attndr_max_delay: int = 0
    code = O_PMS

    def encode(self):
        w = _Writer(self.code)
        self._head(w)
        for v in self.max_delay_down + self.max_delay_up:
            w.u(v, 3)
        _bands(w, self.sos_bands)
        w.raw(self.roc).var(self.g998_4).var(self.g993_5).u(self.attndr_max_delay, 3)
        return w.bytes()

    @classmethod
    def decode(cls, r):
        paths, msglp, mapping = cls._read_head(r)
        delays = [r.u(3) for _ in range(4)]
        bands, roc = _read_bands(r), r.raw(10)
        return cls(paths, msglp, mapping, bands, roc, r.var(), r.var(),
                   tuple(delays[:2]), tuple(delays[2:]), r.u(3))


@dataclass(frozen=True)
class RPms(_Pms):
    """Table 12-64: downstream framing and erasure decoding."""
    erasure: int = 0
    code = R_PMS

    def encode(self):
        w = _Writer(self.code)
        self._head(w)
        w.u(self.erasure)
        _bands(w, self.sos_bands)
        return w.raw(self.roc).var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        paths, msglp, mapping = cls._read_head(r)
        erasure = r.u()
        bands, roc = _read_bands(r), r.raw(10)
        return cls(paths, msglp, mapping, bands, roc, r.var(), r.var(), erasure)


@dataclass(frozen=True)
class _Pmd:
    """Fields common to O-PMD and R-PMD. `bits_gains` lists (bi, gi) for
    the MEDLEY subcarriers in ascending order; `order` is the tone
    ordering table t1..tNSC."""
    trellis: bool = False
    bits_gains: tuple = ()
    order: tuple = ()
    status: int = SUCCESS
    g998_4: bytes = b""
    g993_5: bytes = b""

    def _tables(self, w):
        if len(self.order) != len(self.bits_gains):
            raise MessageError("tone ordering and bits and gains tables differ in length")
        w.u(int(self.trellis))
        for b, g in self.bits_gains:
            if not 0 <= b < 16 or not 0 <= g < 4096:
                raise MessageError(f"bits {b} or gain {g} out of range")
            w.u(b << 12 | g, 2)
        w.raw(_pairs12(self.order))

    @staticmethod
    def _read_tables(r, nsc):
        trellis = bool(r.u())
        bits_gains = []
        for _ in range(nsc):
            v = r.u(2)
            bits_gains.append((v >> 12, v & 0xFFF))
        return trellis, tuple(bits_gains), tuple(_read_pairs12(r, nsc))


@dataclass(frozen=True)
class OPmd(_Pmd):
    """Table 12-59: upstream bits, gains and tone ordering."""
    code = O_PMD

    def encode(self):
        w = _Writer(self.code)
        self._tables(w)
        return w.u(self.status).var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r, nsc):
        return cls(*cls._read_tables(r, nsc), r.u(), r.var(), r.var())


@dataclass(frozen=True)
class RPmd(_Pmd):
    """Table 12-65: downstream bits, gains, tone ordering and pilot tones."""
    pilots: tuple = ()
    code = R_PMD

    def encode(self):
        w = _Writer(self.code)
        self._tables(w)
        w.u(len(self.pilots)).raw(_pairs12(self.pilots))
        return w.u(self.status).var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r, nsc):
        tables = cls._read_tables(r, nsc)
        pilots = tuple(_read_pairs12(r, r.u()))
        return cls(*tables, r.u(), r.var(), r.var(), pilots)


MESSAGES = {m.code: m for m in (OMsg1, RMsg2, OTps, RTpsAck, OPms, RPms, OPmd, RPmd)}
NAMES = {O_MSG1: "O-MSG 1", R_MSG2: "R-MSG 2", O_TPS: "O-TPS", R_TPS_ACK: "R-TPS-ACK",
         O_PMS: "O-PMS", R_PMS: "R-PMS", O_PMD: "O-PMD", R_PMD: "R-PMD"}


def decode(data, nsc=None):
    """A message from its payload; O-PMD and R-PMD need NSC of their direction.
    Fields after the defined ones are ignored (12.2.3)."""
    if not data:
        raise MessageError("empty SOC message")
    kind = MESSAGES.get(data[0])
    if kind is None:
        raise MessageError(f"unknown message code {data[0]:02X}")
    r = _Reader(data[1:], NAMES[data[0]])
    if kind in (OPmd, RPmd):
        if nsc is None:
            raise MessageError(f"{NAMES[data[0]]} needs the MEDLEY set size")
        return kind.decode(r, nsc)
    return kind.decode(r)


def tables(entries, medley):
    """(bi, gi) pairs for the MEDLEY subcarriers from a bitloading table
    indexed from subcarrier 1."""
    return tuple((entries[k - 1].bits, entries[k - 1].gain) for k in medley)
