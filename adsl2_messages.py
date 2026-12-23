"""G.992.3/G.992.5 initialization messages and patterns (§§8.13.3-8.13.6).

Channel discovery (8.13.3) sends C/R-MSG-FMT and C/R-MSG-PCB three
symbols per bit, a 0 as COMB and a 1 as ICOMB, each message followed by
the same CRC. Field layouts are Tables 8-26, 8-27a/b, 8-31 and 8-32 as
G.992.5 widens them (FMT bits 9 and 10, an 11-bit C-PILOT). The bench
sends no virtual noise breakpoints (NBPds = 0).

Message bits are numbered m0 first: the PMD octets, then PMS-TC, then
TPS-TC (Ntps = 0 for ATM here), each octet least significant bit first.
C/R-MSG1 and C/R-MSG2 send one bit per symbol, a 0 as REVERB and a 1 as
SEGUE, MSG1 behind a 32-bit prefix. Each message ends in the 16-bit CRC
of C-MSG-FMT, g(D) = D^16 + D^12 + D^5 + 1 (gdmt_messages.crc16). PARAMS
messages are scrambled from an all-ones state and sent as 4-QAM pairs on
the subcarriers the far receiver chose in MSG2 (8.13.6.1.4).

Field layouts: C-MSG1 Tables 8-12 and 7-20, R-MSG1 Table 8-13, PARAMS
Tables 8-15/8-16 as G.992.5 widens them (11-bit tone ordering entries in
two octets, so 12 + 4 x NSC PMD octets) and Table 7-21 for the PMS-TC
block. LATN, SATN, ATTNDR and ACTATP are test parameters the bench does
not compute; it sends them as zero.
"""
from dataclasses import dataclass, field
from functools import lru_cache
import math

import bitloading
from gdmt_messages import MessageError, bits_to_bytes, bytes_to_bits, check_crc, with_crc
from gdmt_training import pseudo_random, qam4_bins
import pmstc

NSC = {"down": 512, "up": 32}                # G.992.5 Annex A (Tables A.1, A.2).
PREFIX = [1, 0] * 16                         # p0..p31 of {p31..p0} = 0101...0101.
D0_OPTIONAL = pmstc.EXTRA_D0_DOWN            # Table 7-21a, n = index.
SUCCESS, CONFIG_ERROR, NOT_FEASIBLE = 0, 1, 2


# --- Training patterns ----------------------------------------------------------

@lru_cache(maxsize=None)
def reverb_bits(direction):
    """C-REVERB (8.13.4.1.1) and R-REVERB (8.13.4.2.1) PRBS, one pair per subcarrier."""
    if direction == "down":
        return pseudo_random(2 * NSC["down"], (4, 9), 9)
    return pseudo_random(2 * NSC["up"], (5, 6), 6)


def reverb(direction, tones):
    return qam4_bins(reverb_bits(direction), tones)


def sync_bins(direction, table, *, pilot=None, inverted=False):
    """G.992.3 §§8.7, 8.8.1.2: gain-scaled SS-REVERB or SS-SEGUE."""
    gains = {k: row.gain/bitloading.UNITY for k, row in enumerate(table, 1) if row.gain}
    pattern = reverb(direction, gains)
    sign = -1 if inverted else 1
    return {k: gain*(1+1j if k == pilot else sign*pattern[k]) for k, gain in gains.items()}


@lru_cache(maxsize=None)
def _prbs9():
    """dn = 1 for n = 1..9, dn = dn-4 xor dn-9: period 511 (8.13.5.1.4)."""
    return pseudo_random(511, (4, 9), 9)


class _Prbs23:
    """dn = 1 for n = 1..23, dn = dn-18 xor dn-23 (8.13.5.2.4), grown on demand."""
    bits = [1] * 23

    @classmethod
    def take(cls, start, count):
        while len(cls.bits) < start + count:
            n = len(cls.bits)
            cls.bits.append(cls.bits[n - 18] ^ cls.bits[n - 23])
        return cls.bits[start:start + count]


def medley(direction, index, tones, *, nsc=None):
    """MEDLEY symbol `index`: 2 x NSC PRBS bits, the first pair on subcarrier 0
    (G.992.5 widens C-MEDLEY from 512 bits). The optional 14th-order C-MEDLEY
    PRBS (FMT-C-MEDLEYPRBS) is not used."""
    width = 2 * (NSC[direction] if nsc is None else nsc)
    if direction == "down":
        seq, start = _prbs9(), width * index
        bits = [seq[(start + i) % 511] for i in range(width)]
    else:
        bits = _Prbs23.take(width * index, width)
    return qam4_bins(bits, tones)


# --- Channel discovery (8.13.3) -------------------------------------------------

# 8.13.3.1.2 as G.992.5 extends it past subcarrier 255; 8.13.3.2.2.
C_COMB_TONES = (11, 23, 35, 47, 59, 64, 71, 83, 95, 107, 119, 143, 179, 203, 227, 251) + tuple(
    range(251 + 24, NSC["down"], 24))
R_COMB_TONES = tuple(range(6, NSC["up"], 6))
COMB_TONES = {"down": C_COMB_TONES, "up": R_COMB_TONES}
SYMBOLS_PER_BIT = 3
HOOK_UNKNOWN, HOOK_ON, HOOK_OFF, HOOK_NOT_CAPABLE = range(4)   # Tables 8-30, 8-35.


def comb(direction, tones):
    """C-COMB / R-COMB: the REVERB points on the COMB subcarriers among `tones`."""
    return reverb(direction, [k for k in COMB_TONES[direction] if k in tones])


def _field(value, width, name):
    if not 0 <= value < 1 << width:
        raise ValueError(f"{name} does not fit in {width} bits")
    return [value >> i & 1 for i in range(width)]


def _value(bits):
    return sum(b << i for i, b in enumerate(bits))


def _blackout(tones, nsc):
    if 0 in tones or any(not 0 < k < nsc for k in tones):
        raise ValueError("BLACKOUT names subcarriers 1..NSC-1")
    return [int(k in tones) for k in range(nsc)]


@dataclass(frozen=True)
class CMsgFmt:
    """C-MSG-FMT, Table 8-26 (G.992.5)."""
    r_reverb1: bool = False      # Extended R-REVERB1 (592 symbols).
    c_reverb4: bool = False      # Extended C-REVERB4 (1024 symbols).
    r_quiet4: int = 0            # LEN_R-QUIET4 = 512 x this.
    blackout: bool = False       # C-MSG-PCB carries C-BLACKOUT.
    windowing: bool = False      # FMT_C-MSG1.
    medley_prbs: bool = False    # FMT-C-MEDLEYPRBS.

    def bits(self):
        return ([int(self.r_reverb1), 0, int(self.c_reverb4)] + _field(self.r_quiet4, 5, "FMT_R-QUIET4")
                + [int(self.blackout), int(self.windowing), int(self.medley_prbs)] + [0] * 5)

    @classmethod
    def parse(cls, m):
        return cls(bool(m[0]), bool(m[2]), _value(m[3:8]), bool(m[8]), bool(m[9]), bool(m[10]))


@dataclass(frozen=True)
class RMsgFmt:
    """R-MSG-FMT, Table 8-31 (G.992.5)."""
    r_reverb1: bool = False
    c_reverb4: bool = False
    c_tref1: int = 2             # LEN_C-TREF1 = 512 x this (1..15).
    blackout: bool = False       # R-MSG-PCB carries R-BLACKOUT.
    c_tref2: bool = True         # C-TREF (not C-QUIET) during R-ECT.
    c_pilot: bool = True         # Fixed {0,0} on the C-TREF pilot after C-TREF1.
    medley_prbs: bool = False

    def bits(self):
        if not 1 <= self.c_tref1 <= 15:
            raise ValueError("FMT-C-TREF1 is 1..15")
        return ([int(self.r_reverb1), 0, int(self.c_reverb4)] + _field(self.c_tref1, 4, "FMT-C-TREF1")
                + [int(self.blackout), int(self.c_tref2), int(self.c_pilot), int(self.medley_prbs)]
                + [0] * 5)

    @classmethod
    def parse(cls, m):
        return cls(bool(m[0]), bool(m[2]), _value(m[3:7]), bool(m[7]), bool(m[8]), bool(m[9]), bool(m[10]))


@dataclass(frozen=True)
class CMsgPcb:
    """C-MSG-PCB, Tables 8-27a/8-27b, with NBPds = 0."""
    min_pcb_ds: int = 0          # dB, 0..40.
    min_pcb_us: int = 0
    hook: int = HOOK_UNKNOWN
    blackout: frozenset = frozenset()    # Upstream subcarriers the ATU-R shall not send.

    def bits(self, with_blackout):
        if self.blackout and not with_blackout:
            raise ValueError("C-BLACKOUT needs FMT_C-MSG-PCB")
        m = (_field(self.min_pcb_ds, 6, "C-MIN_PCB_DS") + _field(self.min_pcb_us, 6, "C-MIN_PCB_US")
             + _field(self.hook, 2, "HOOK_STATUS") + [0, 0])
        return m + (_blackout(self.blackout, NSC["up"]) if with_blackout else [])

    @classmethod
    def parse(cls, m, with_blackout):
        tones = frozenset(k for k, b in enumerate(m[16:], 0) if b) if with_blackout else frozenset()
        return cls(_value(m[0:6]), _value(m[6:12]), _value(m[12:14]), tones)


@dataclass(frozen=True)
class RMsgPcb:
    """R-MSG-PCB, Table 8-32 (G.992.5: an 11-bit C-PILOT in bits 26..16)."""
    c_pilot: int
    min_pcb_ds: int = 0
    min_pcb_us: int = 0
    hook: int = HOOK_UNKNOWN
    blackout: frozenset = frozenset()    # Downstream subcarriers the ATU-C shall not send.

    def bits(self, with_blackout, nsc=512):
        if self.blackout and not with_blackout:
            raise ValueError("R-BLACKOUT needs FMT-R-MSG-PCB")
        width = 8 if nsc == 256 else 11
        m = (_field(self.min_pcb_ds, 6, "R-MIN_PCB_DS") + _field(self.min_pcb_us, 6, "R-MIN_PCB_US")
             + _field(self.hook, 2, "HOOK_STATUS") + [0, 0] + _field(self.c_pilot, width, "C-PILOT")
             + [0] * (16-width))
        return m + (_blackout(self.blackout, nsc) if with_blackout else [])

    @classmethod
    def parse(cls, m, with_blackout):
        tones = frozenset(k for k, b in enumerate(m[32:]) if b) if with_blackout else frozenset()
        return cls(_value(m[16:27]), _value(m[0:6]), _value(m[6:12]), _value(m[12:14]), tones)


def discovery_bits(body):
    """Message and CRC, three symbols a bit (0: COMB, 1: ICOMB)."""
    return [b for b in with_crc(body) for _ in range(SYMBOLS_PER_BIT)]


def fmt_length():
    return SYMBOLS_PER_BIT * (16 + 16)


def c_pcb_length(with_blackout):
    """96 or 96 + 3 x NSCus symbols (8.13.3.1.11, NBPds = 0)."""
    return SYMBOLS_PER_BIT * (16 + 16 + (NSC["up"] if with_blackout else 0))


def r_pcb_length(with_blackout, nsc=512):
    """144 or 144 + 3 x NSCds symbols (8.13.3.2.11)."""
    return SYMBOLS_PER_BIT * (32 + 16 + (nsc if with_blackout else 0))


def parse_discovery(cls, scores, name, *args):
    """Message from per-symbol COMB (+) / ICOMB (-) scores, three to a bit."""
    bits = [int(sum(scores[i:i + SYMBOLS_PER_BIT]) < 0) for i in range(0, len(scores), SYMBOLS_PER_BIT)]
    return cls.parse(check_crc(bits, name), *args)


# --- MSG1 -----------------------------------------------------------------------

def _le(value, octets):
    return list(value.to_bytes(octets, "little"))


@dataclass(frozen=True)
class CMsg1:
    """C-MSG1: downstream margins and options the ATU-C sets for the ATU-R."""
    tarsnrm: int = 60            # 0.1 dB.
    minsnrm: int = 0
    maxsnrm: int = 511           # 511: excess margin need not be minimized.
    ra_mode: int = 2             # AT_INIT.
    pm_mode: int = 0
    bimax: int = 15
    extgi: int = 0
    ca_medley: int = 1           # Minimum R-MEDLEY length, x 512 symbols.
    ratio_bc: tuple = (100, 0, 0, 0)

    def octets(self):
        pmd = (_le(self.tarsnrm, 2) + _le(self.minsnrm, 2) + _le(self.maxsnrm, 2)
               + [self.ra_mode, self.pm_mode] + [0] * 8 + [self.bimax, self.extgi, self.ca_medley, 0])
        return bytes(pmd + list(self.ratio_bc))

    @classmethod
    def parse(cls, data):
        u16 = lambda i: data[i] | data[i + 1] << 8
        return cls(u16(0) & 0x1FF, u16(2) & 0x1FF, u16(4) & 0x1FF, data[6] & 3, data[7] & 3,
                   data[16] & 15, data[17], data[18] & 63, tuple(b & 127 for b in data[20:24]))


@dataclass(frozen=True)
class RMsg1:
    bimax: int = 15
    extgi: int = 0
    ca_medley: int = 1           # Minimum C-MEDLEY length, x 512 symbols.

    def octets(self):
        return bytes([self.bimax, self.extgi, self.ca_medley, 0])

    @classmethod
    def parse(cls, data):
        return cls(data[0] & 15, data[1], data[2] & 63)


def msg1_bits(message):
    """Prefix, message and CRC: one bit per symbol (Tables 8-37, 8-38)."""
    return PREFIX + with_crc(bytes_to_bits(message.octets()))


def parse_msg1(cls, bits, name):
    if list(bits[:32]) != PREFIX:
        raise MessageError(f"{name} prefix not found")
    return cls.parse(bits_to_bytes(check_crc(bits[32:], name)))


def msg1_length(cls):
    return 32 + 8 * len(cls().octets()) + 16


def len_medley(c_msg1, r_msg1):
    return 512 * max(c_msg1.ca_medley, r_msg1.ca_medley, 1)


# --- MSG2 -----------------------------------------------------------------------

def msg2_bits(direction, tones, *, nsc=None):
    """C-MSG2 (upstream tones for R-PARAMS) or R-MSG2 (downstream tones for C-PARAMS)."""
    if len(tones) < 4:
        raise ValueError("PARAMS needs at least four subcarriers")
    return with_crc([int(k in tones) for k in range(NSC[direction] if nsc is None else nsc)])


def parse_msg2(bits, name):
    tones = tuple(k for k, b in enumerate(check_crc(bits, name)) if b)
    if len(tones) < 4:
        raise MessageError(f"{name} names fewer than four subcarriers")
    return tones


# --- PARAMS ---------------------------------------------------------------------

@dataclass(frozen=True)
class Params:
    """One direction's transmitter configuration, chosen by its receiver."""
    table: tuple                 # bitloading.Entry for subcarriers 1..NSC-1.
    order: tuple                 # Tone ordering table t, NSC-1 subcarrier indices.
    trellis: bool
    framing: object              # pmstc.Config, or None on failure.
    snrm: int = 0                # 0.1 dB, signed.
    success: int = SUCCESS
    erasure: bool = False

    def pmd(self, nsc, *, plus=True):
        if len(self.table) != nsc - 1 or len(self.order) != nsc - 1:
            raise ValueError("bits, gains and ordering need NSC - 1 entries")
        out = [0] * 4                                       # LATN, SATN.
        out += _le(self.snrm & 0xFFFF, 2)                   # Sign bits extend to 16.
        out += [0] * 6                                      # ATTNDR, ACTATP.
        out += [int(self.trellis), 0]
        for e in self.table:
            out += _le(e.bits | e.gain << 4, 2)
        # G.992.3 Tables 8-15/16: one reserved octet and one per index.
        # G.992.5 widens both, even for the unchanged upstream grid.
        width = 2 if plus else 1
        out += [0] * width
        for k in self.order:
            out += _le(k, width)
        return bytes(out)

    def pms(self):
        out = [0] * 28
        if self.success != SUCCESS or self.framing is None:
            out[0] = (self.success & 7) << 4
            return bytes(out)
        config = self.framing
        out[0] = config.msglp & 3
        where = [0xF] * 4
        size = [0] * 4
        for p, path in enumerate(config.paths):
            if path:
                for n, b in enumerate(path.b):
                    if b:
                        where[n], size[n] = p, b
        out[1], out[2] = where[0] << 4 | where[1], where[2] << 4 | where[3]
        out[3] = config.msgc
        out[4:8] = size
        for p, path in enumerate(config.paths):
            if not path:
                continue
            base = 8 + 5 * p
            out[base] = int(self.erasure) << 7 | path.m
            out[base + 1] = path.t
            if path.d in pmstc.VALID_D:
                out[base + 2] = (path.r // 2) << 4 | int(math.log2(path.d))
            else:
                out[base + 2] = D0_OPTIONAL.index(path.d) << 4 | 8 | (path.r // 2 - 1)
            out[base + 3:base + 5] = _le(path.l, 2)
        return bytes(out)

    def bits(self, nsc, *, plus=True):
        return with_crc(bytes_to_bits(self.pmd(nsc, plus=plus) + self.pms()))

    @classmethod
    def parse(cls, data, nsc, *, plus=True):
        n = nsc - 1
        width = 2 if plus else 1
        end = 12 + (2 + width) * nsc
        if len(data) != end + 28:
            raise MessageError("PARAMS length")
        snrm = int.from_bytes(data[4:6], "little", signed=True)
        words = [data[14 + 2 * i] | data[15 + 2 * i] << 8 for i in range(n)]
        table = tuple(bitloading.Entry(w & 15, w >> 4) for w in words)
        start = 14 + 2 * n + width
        order = tuple(int.from_bytes(data[i:i+width], 'little') & 0x7FF for i in range(start, end, width))
        pms = data[end:]
        success = pms[0] >> 4 & 7
        if success:
            return cls(table, order, bool(data[12] & 1), None, snrm, success)
        where = [pms[1] >> 4, pms[1] & 15, pms[2] >> 4, pms[2] & 15]
        bearers = max((i + 1 for i, p in enumerate(where) if p != 0xF), default=0)
        enabled = sorted({p for p in where if p != 0xF} | {pms[0] & 3})
        paths = []
        erasure = False
        for p in range(max(enabled) + 1):
            if p not in enabled:
                paths.append(None)
                continue
            base = 8 + 5 * p
            m, t, rd = pms[base] & 127, pms[base + 1], pms[base + 2]
            erasure = erasure or bool(pms[base] >> 7)
            if rd & 8:
                r, d = 2 * ((rd & 7) + 1), D0_OPTIONAL[rd >> 4]
            else:
                r, d = 2 * (rd >> 4), 1 << (rd & 7)
            b = tuple(pms[4 + i] if where[i] == p else 0 for i in range(bearers))
            paths.append(pmstc.Path(b=b, m=m, t=t, r=r, d=d, l=pms[base + 3] | pms[base + 4] << 8))
        config = pmstc.Config(tuple(paths), msglp=pms[0] & 3, msgc=pms[3])
        return cls(table, order, bool(data[12] & 1), config, snrm, success, erasure)


def scramble_params(bits):
    """d'n = dn xor d'n-18 xor d'n-23 with d'n = 1 for n < 1."""
    history = [1] * 23
    out = []
    for d in bits:
        s = d ^ history[-18] ^ history[-23]
        out.append(s)
        history.append(s)
        del history[0]
    return out


def descramble_params(bits):
    history = [1] * 23
    out = []
    for s in bits:
        out.append(s ^ history[-18] ^ history[-23])
        history.append(s)
        del history[0]
    return out


def params_symbols(message_bits, tones):
    """Padded, scrambled PARAMS bits as 4-QAM symbols on `tones` ascending."""
    per = 2 * len(tones)
    count = -(-len(message_bits) // per)
    bits = scramble_params(list(message_bits) + [0] * (count * per - len(message_bits)))
    tones = sorted(tones)
    return [{k: complex(1 - 2 * bits[i * per + 2 * j], 1 - 2 * bits[i * per + 2 * j + 1])
             for j, k in enumerate(tones)} for i in range(count)]


def params_length(nsc, tones, *, plus=True):
    """LEN_x-PARAMS: (336 + 24 or 32 x NSC) bits over 2 bits per subcarrier."""
    return -(-(336 + (32 if plus else 24) * nsc) // (2 * len(tones)))


def parse_params(points, tones, nsc, name, *, plus=True):
    """Decide, descramble and check equalized PARAMS symbols."""
    tones = sorted(tones)
    bits = []
    for symbol in points:
        for k in tones:
            z = symbol[k]
            bits += [int(z.real < 0), int(z.imag < 0)]
    bits = descramble_params(bits)[:336 + (32 if plus else 24) * nsc]
    return Params.parse(bits_to_bytes(check_crc(bits, name)), nsc, plus=plus)
