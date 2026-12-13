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


# --- Channel discovery (12.3.3.2) ---------------------------------------------------

NO_CEILING = 0x1000             # MAXMASK fields: no PSD ceiling (12-28 #3, 12-35 #2).
TA_UNSET = 0x7FFF               # O-SIGNATURE #15: the VTU-R chooses the timing advance.


def _s16(value):
    return value & 0xFFFF


def _read_s16(r):
    v = r.u(2)
    return v - 0x10000 if v & 0x8000 else v


def _psd(w, points):
    """Table 12-23: (subcarrier, level in 0.1 dBm/Hz) breakpoints, coded
    with an offset of -140 dBm/Hz."""
    w.u(len(points))
    for tone, tenths in points:
        code = tenths + 1400
        if not 0 <= tone < 4096 or not 0 <= code < 4096:
            raise MessageError(f"PSD breakpoint ({tone}, {tenths / 10} dBm/Hz) out of range")
        w.u(code << 12 | tone, 3)


def _read_psd(r):
    out = []
    for _ in range(r.u()):
        v = r.u(3)
        out.append((v & 0xFFF, (v >> 12) - 1400))
    return tuple(out)


def psd_at(points, tone):
    """dBm/Hz at a subcarrier by linear interpolation between breakpoints
    (clamped beyond the first and last)."""
    if not points:
        raise ValueError("empty PSD descriptor")
    if tone <= points[0][0]:
        return points[0][1] / 10
    for (k0, p0), (k1, p1) in zip(points, points[1:]):
        if tone <= k1:
            return (p0 + (p1 - p0) * (tone - k0) / (k1 - k0)) / 10 if k1 != k0 else p1 / 10
    return points[-1][1] / 10


def _tones(w, tones):
    w.u(len(tones)).raw(_pairs12(tones))


def _read_tones(r):
    return tuple(_read_pairs12(r, r.u()))


def _u16s(w, values):
    w.u(len(values))
    for v in values:
        w.u(v, 2)


def _read_u16s(r):
    return tuple(r.u(2) for _ in range(r.u()))


def _ceiling(dbm_hz):
    """O-SIGNATURE #7 coding: LSB weight -0.1 dBm/Hz (None: no ceiling, 1000)."""
    return NO_CEILING if dbm_hz is None else round(-10 * dbm_hz)


def ceiling_dbm(code):
    return None if code == NO_CEILING else -code / 10


@dataclass(frozen=True)
class OSignature:
    """Table 12-21. PSDs as (subcarrier, 0.1 dBm/Hz) breakpoints; `upbo` as
    the coded (a', b') per upstream band without US0 (a = 40 + a'/100,
    b = b'/100; zeros: no UPBO)."""
    supported_down: tuple = ()
    supported_up: tuple = ()
    psdmask_down: tuple = ()
    psdmask_up: tuple = ()
    cdpsd_down: tuple = ()
    cdmaxmask_down: int = 0          # Coded, LSB -0.1 dBm/Hz.
    maxnomatp_down: int = 145        # 0.1 dBm, two's complement.
    upbo: tuple = ()
    max_rate: int = 0                # bit/s, in 8 kbit/s units.
    maxsnrm: int = 310
    tarsnrm: int = 60
    window: int = 0                  # beta_ds, samples.
    prefix: int = 0                  # Cyclic prefix, samples.
    timing_advance: int = TA_UNSET
    txrefvn_down: tuple = ()
    snrm_mode: int = 0
    txrefvn_up: tuple = ()
    upborefel: tuple = ()
    g998_4: bytes = b""
    g993_5_a: bytes = b""
    aele: tuple = (10, 0, 0)         # (UPBOELMT %, AELE-MODE, RXTHRSHDS offset n).
    annex_x: int = 0
    g993_5_b: bytes = b""
    code = O_SIGNATURE

    def encode(self):
        w = _Writer(self.code)
        _bands(w, self.supported_down)
        _bands(w, self.supported_up)
        for points in (self.psdmask_down, self.psdmask_up, self.cdpsd_down):
            _psd(w, points)
        w.u(self.cdmaxmask_down, 2).u(_s16(self.maxnomatp_down), 2)
        w.u(len(self.upbo)).raw(b"".join((b << 12 | a).to_bytes(3, "big") for a, b in self.upbo))
        w.u(self.max_rate // 8000, 2).u(self.maxsnrm, 2).u(self.tarsnrm, 2)
        w.u(self.window).u(self.prefix, 2).u(_s16(self.timing_advance), 2)
        _psd(w, self.txrefvn_down)
        w.u(self.snrm_mode)
        _psd(w, self.txrefvn_up)
        _u16s(w, self.upborefel)
        w.var(self.g998_4).var(self.g993_5_a)
        elmt, mode, n = self.aele
        w.u(mode << 6 | elmt).u(n & 0xFF).u(self.annex_x)
        return w.u(len(self.g993_5_b), 2).raw(self.g993_5_b).bytes()

    @classmethod
    def decode(cls, r):
        bands = _read_bands(r), _read_bands(r)
        psds = _read_psd(r), _read_psd(r), _read_psd(r)
        ceiling, atp = r.u(2), _read_s16(r)
        upbo = []
        for _ in range(r.u()):
            v = r.u(3)
            upbo.append((v & 0xFFF, v >> 12))
        rate, maxsnrm, tarsnrm = 8000 * r.u(2), r.u(2), r.u(2)
        window, prefix, ta = r.u(), r.u(2), r.u(2)
        ta = ta if ta == TA_UNSET else (ta - 0x10000 if ta & 0x8000 else ta)
        vn_down, mode, vn_up = _read_psd(r), r.u(), _read_psd(r)
        refel = _read_u16s(r)
        g998, g993a = r.var(), r.var()
        a1, n = r.u(), r.u()
        aele = (a1 & 0x0F, a1 >> 6, n - 256 if n & 0x80 else n)
        annex_x = r.u()
        return cls(*bands, *psds, ceiling, atp, tuple(upbo), rate, maxsnrm, tarsnrm, window, prefix,
                   ta, vn_down, mode, vn_up, refel, g998, g993a, aele, annex_x, r.raw(r.u(2)))


@dataclass(frozen=True)
class RMsg1:
    """Table 12-32."""
    ele: int = 0                     # Electrical length estimate, 0.1 dB.
    cdmaxmask_up: int = 0            # Coded as O-SIGNATURE #7.
    cdpsd_up: tuple = ()
    pilots: tuple = ()               # Initialization pilot tones (Table 12-33).
    timing_advance: int = 0
    pilot_settings: int = 0
    window: int = 0
    prefix: int = 0
    g998_4: bytes = b""
    g993_5: bytes = b""
    upboxeel: tuple = ()             # ELE per downstream band, 0.1 dB.
    code = R_MSG1

    def encode(self):
        w = _Writer(self.code).u(self.ele, 2).u(self.cdmaxmask_up, 2)
        _psd(w, self.cdpsd_up)
        _tones(w, self.pilots)
        w.u(_s16(self.timing_advance), 2).u(self.pilot_settings).u(self.window).u(self.prefix, 2)
        w.var(self.g998_4).var(self.g993_5)
        _u16s(w, self.upboxeel)
        return w.bytes()

    @classmethod
    def decode(cls, r):
        ele, ceiling, psd, pilots = r.u(2), r.u(2), _read_psd(r), _read_tones(r)
        ta, settings, window, prefix = _read_s16(r), r.u(), r.u(), r.u(2)
        return cls(ele, ceiling, psd, pilots, ta, settings, window, prefix, r.var(), r.var(),
                   _read_u16s(r))


@dataclass(frozen=True)
class OUpdate:
    """Table 12-28."""
    final_ele: int = 0
    maxmask_up: int = NO_CEILING
    highest_up: int = 0
    lowest_up: int = 0
    blackout_up: tuple = ()
    ta_correction: int = 0
    g998_4: bytes = b""
    g993_5: bytes = b""
    upboxfel: tuple = ()
    code = O_UPDATE

    def encode(self):
        w = _Writer(self.code).u(self.final_ele, 2).u(self.maxmask_up, 2)
        w.u(self.highest_up, 2).u(self.lowest_up, 2)
        _bands(w, self.blackout_up)
        w.u(_s16(self.ta_correction), 2).var(self.g998_4).var(self.g993_5)
        _u16s(w, self.upboxfel)
        return w.bytes()

    @classmethod
    def decode(cls, r):
        head = r.u(2), r.u(2), r.u(2) & 0xFFF, r.u(2) & 0xFFF
        return cls(*head, _read_bands(r), _read_s16(r), r.var(), r.var(), _read_u16s(r))


@dataclass(frozen=True)
class RUpdate:
    """Table 12-35."""
    maxmask_down: int = NO_CEILING
    highest_down: int = 0
    lowest_down: int = 0
    blackout_down: tuple = ()
    ce: int = 5                      # Suggested m of LCE = m N / 32.
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = R_UPDATE

    def encode(self):
        w = _Writer(self.code).u(self.maxmask_down, 2).u(self.highest_down, 2).u(self.lowest_down, 2)
        _bands(w, self.blackout_down)
        return w.u(self.ce).var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        head = r.u(2), r.u(2) & 0xFFF, r.u(2) & 0xFFF
        return cls(*head, _read_bands(r), r.u(), r.var(), r.var())


def _duration(w, symbols, limit):
    if symbols % 64 or not 0 <= symbols <= limit:
        raise MessageError(f"duration {symbols} is not a multiple of 64 up to {limit}")
    w.u(symbols // 64)


@dataclass(frozen=True)
class OPrm:
    """Table 12-30. Training durations in symbols (multiples of 64);
    `log_tssi` as (subcarrier, attenuation in 0.1 dB) breakpoints."""
    mrefpsd_down: tuple = ()
    medley_down: tuple = ()
    ce: int = 5
    prefix: int = 0
    window: int = 0
    idft: int = 4096                 # 2N, coded as log2.
    ec: int = 0
    teq_o: int = 0
    teq_r: int = 0
    periodic: int = 0
    log_tssi: tuple = ()
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = O_PRM

    def encode(self):
        w = _Writer(self.code)
        _psd(w, self.mrefpsd_down)
        _bands(w, self.medley_down)
        w.u(self.ce).u(self.prefix, 2).u(self.window).u(self.idft.bit_length() - 1)
        _duration(w, self.ec, 1024)
        _duration(w, self.teq_o, 16320)
        _duration(w, self.teq_r, 16320)
        _duration(w, self.periodic, 2048)
        _tones_tssi(w, self.log_tssi)
        return w.var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        psd, medley = _read_psd(r), _read_bands(r)
        ce, prefix, window, idft = r.u(), r.u(2), r.u(), 1 << r.u()
        durations = [64 * r.u() for _ in range(4)]
        return cls(psd, medley, ce, prefix, window, idft, *durations, _read_tssi(r),
                   r.var(), r.var())


@dataclass(frozen=True)
class RPrm:
    """Table 12-36."""
    mrefpsd_up: tuple = ()
    medley_up: tuple = ()
    prefix: int = 0
    window: int = 0
    idft: int = 4096
    ec: int = 0
    teq_r: int = 0
    teq_o: int = 0
    periodic: int = 0
    train_min: int = 0               # TMIN-R-P-Train.
    log_tssi: tuple = ()
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = R_PRM

    def encode(self):
        w = _Writer(self.code)
        _psd(w, self.mrefpsd_up)
        _bands(w, self.medley_up)
        w.u(self.prefix, 2).u(self.window).u(self.idft.bit_length() - 1)
        _duration(w, self.ec, 1024)
        _duration(w, self.teq_r, 16320)
        _duration(w, self.teq_o, 16320)
        _duration(w, self.periodic, 2048)
        _duration(w, self.train_min, 255 * 64)
        _tones_tssi(w, self.log_tssi)
        return w.var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        psd, medley = _read_psd(r), _read_bands(r)
        prefix, window, idft = r.u(2), r.u(), 1 << r.u()
        durations = [64 * r.u() for _ in range(5)]
        return cls(psd, medley, prefix, window, idft, *durations, _read_tssi(r), r.var(), r.var())


def _tones_tssi(w, points):
    """Table 12-31: subcarrier in bits 0-11, log_tssi in steps of -0.1 dB above."""
    w.u(len(points))
    for tone, tenths in points:
        w.u(tenths << 12 | tone, 3)


def _read_tssi(r):
    out = []
    for _ in range(r.u()):
        v = r.u(3)
        out.append((v & 0xFFF, v >> 12))
    return tuple(out)


@dataclass(frozen=True)
class OAck:
    """12.3.3.2.1.4: the message code alone."""
    code = O_ACK

    def encode(self):
        return bytes([self.code])

    @classmethod
    def decode(cls, r):
        return cls()


# --- Training (12.3.4.2) ---------------------------------------------------------------

@dataclass(frozen=True)
class RTaUpdate:
    """Table 12-42. Timing advances in samples; SOC octets per MEDLEY symbol."""
    current: int = 0
    correction: int = 0
    maximum: int = 0
    bex_down: int = 2
    bex_up: int = 2
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = R_TA_UPDATE

    def encode(self):
        _bex(self.bex_down, self.bex_up)
        w = _Writer(self.code).u(_s16(self.current), 2).u(_s16(self.correction), 2)
        w.u(_s16(self.maximum), 2).u(self.bex_down).u(self.bex_up)
        return w.var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        head = _read_s16(r), _read_s16(r), _read_s16(r), r.u(), r.u()
        _bex(*head[3:])
        return cls(*head, r.var(), r.var())


@dataclass(frozen=True)
class OTaUpdate:
    """Table 12-41."""
    correction: int = 0
    bex_down: int = 2
    bex_up: int = 2
    g998_4: bytes = b""
    g993_5: bytes = b""
    code = O_TA_UPDATE

    def encode(self):
        _bex(self.bex_down, self.bex_up)
        w = _Writer(self.code).u(_s16(self.correction), 2).u(self.bex_down).u(self.bex_up)
        return w.var(self.g998_4).var(self.g993_5).bytes()

    @classmethod
    def decode(cls, r):
        head = _read_s16(r), r.u(), r.u()
        _bex(*head[1:])
        return cls(*head, r.var(), r.var())


def _bex(*values):
    if any(v not in (1, 2) for v in values):
        raise MessageError(f"SOC octets per MEDLEY symbol must be 1 or 2, not {values}")


@dataclass(frozen=True)
class RAck:
    """12.3.4.2.2.2: the message code alone."""
    code = R_ACK

    def encode(self):
        return bytes([self.code])

    @classmethod
    def decode(cls, r):
        return cls()


MESSAGES = {m.code: m for m in (OSignature, RMsg1, OUpdate, RUpdate, OPrm, RPrm, OAck,
                                RTaUpdate, OTaUpdate, RAck, OMsg1, RMsg2, OTps, RTpsAck, OPms, RPms, OPmd, RPmd)}
NAMES = {O_SIGNATURE: "O-SIGNATURE", R_MSG1: "R-MSG 1", O_UPDATE: "O-UPDATE",
         R_UPDATE: "R-UPDATE", O_PRM: "O-PRM", R_PRM: "R-PRM", O_ACK: "O-ACK",
         R_TA_UPDATE: "R-TA_UPDATE", O_TA_UPDATE: "O-TA_UPDATE", R_ACK: "R-ACK",
         O_MSG1: "O-MSG 1", R_MSG2: "R-MSG 2", O_TPS: "O-TPS", R_TPS_ACK: "R-TPS-ACK",
         O_PMS: "O-PMS", R_PMS: "R-PMS", O_PMD: "O-PMD", R_PMD: "R-PMD"}


def bands_of(tones):
    """Contiguous runs of subcarriers as (first, last)."""
    runs = []
    for k in sorted(tones):
        if runs and runs[-1][1] == k - 1:
            runs[-1][1] = k
        else:
            runs.append([k, k])
    return tuple(tuple(r) for r in runs)


def tones_in(bands):
    return tuple(k for first, last in bands for k in range(first, last + 1))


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
