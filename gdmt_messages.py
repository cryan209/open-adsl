"""G.992.1 channel-analysis and exchange messages (§§10.6-10.9, Annex A).

Every message is handled as a list of bits in order of transmission. The
1-bit methods (C-RATES1 through C-CRC2, R-RATES1 through R-CRC2) send one
bit per REVERB (0) or SEGUE (1) symbol. All later messages send eight bits
per symbol on four subcarriers and four backup subcarriers (10.8.9, 10.9.8).
"""
import gdmt_data
from dataclasses import dataclass, field

PREFIX = bytes([0x55] * 4)   # 10.6.2: precedes C-RATES1 and R-RATES1.
CRC_POLY = 0x1021            # g(D) = D^16 + D^12 + D^5 + 1 (10-4).

# Annex A 8-bit carriers: A.3.8 (C-MSG2 family) and A.3.9 (R-MSG2 family).
C_MSG_CARRIERS = (43, 91)
R_MSG_CARRIERS = (10, 20)

# Table 10-7: transmit PSD during C-REVERB1, by power cut-back step nPCB.
PSD_CODES = {n: 7 - n for n in range(7)}

# Table 10-16: maximum interleave depth codes in R-MSG-RA bits 13-12.
MAX_DEPTH = {64: 0, 128: 1, 256: 2, 512: 3}

FAIL, NO_SELECTION = 0x00, 0x01


class MessageError(ValueError):
    """A received control message is corrupt or malformed (CRC or syntax)."""


def bits_of(value, width):
    """m0 first: the least significant bit is transmitted first."""
    if not 0 <= value < 1 << width:
        raise ValueError(f"{value} does not fit {width} bits")
    return [(value >> i) & 1 for i in range(width)]


def value_of(bits):
    return sum(bit << i for i, bit in enumerate(bits))


def bytes_to_bits(data):
    """Each byte least significant bit first (10.6.2)."""
    return [bit for byte in data for bit in bits_of(byte, 8)]


def bits_to_bytes(bits):
    if len(bits) % 8:
        raise ValueError("bit count is not a whole number of bytes")
    return bytes(value_of(bits[i:i + 8]) for i in range(0, len(bits), 8))


def crc16(bits):
    """10.6.3: c(D) = a(D) D^16 mod g(D), with a0 the first bit sent.

    Returns c0..c15 in order of transmission (c0 is the D^15 coefficient).
    """
    register = 0
    for bit in bits:
        feedback = (register >> 15) ^ bit
        register = (register << 1) & 0xFFFF
        if feedback:
            register ^= CRC_POLY
    return [(register >> (15 - i)) & 1 for i in range(16)]


def with_crc(bits):
    return list(bits) + crc16(bits)


def check_crc(bits, name):
    """Split off and verify the trailing 16 CRC bits of a received message."""
    body, crc = list(bits[:-16]), list(bits[-16:])
    if crc16(body) != crc:
        raise MessageError(f"{name} CRC error")
    return body


# --- Rates options (Tables 10-5, 10-8, 10-10, 10-11) -------------------------

DOWN_CHANNELS = ("AS0", "AS1", "AS2", "AS3", "LS0", "LS1", "LS2")
UP_CHANNELS = ("LS0", "LS1", "LS2")


@dataclass(frozen=True)
class Latency:
    """RS and interleaver parameters of one direction: {RSF, RSI, S, I}."""
    rsf: int = 0
    rsi: int = 0
    s: int = 1
    depth: int = 1

    def __post_init__(self):
        for name in ("rsf", "rsi", "s"):
            if not 0 <= getattr(self, name) <= 63:
                raise ValueError(f"{name} must fit six bits")
        if not 0 <= self.depth <= 1023:
            raise ValueError("interleave depth must fit ten bits")


@dataclass(frozen=True)
class RateOption:
    """One of the four C-RATES1/C-RATES-RA options.

    bf and bi hold fast and interleaved bytes per DMT symbol for the ten
    channels AS0-AS3, LS0-LS2 (downstream) and LS0-LS2 (upstream).
    """
    bf: tuple = (0,) * 10
    bi: tuple = (0,) * 10
    down: Latency = field(default_factory=Latency)
    up: Latency = field(default_factory=Latency)

    def __post_init__(self):
        if len(self.bf) != 10 or len(self.bi) != 10:
            raise ValueError("BF and BI list ten channels")
        if not all(0 <= b <= 255 for b in self.bf + self.bi[1:]) or not 0 <= self.bi[0] <= 511:
            raise ValueError("channel byte count out of range")

    def framing(self, direction, mode=3):
        """Fast and interleaved buffer layout in framing structure `mode` (7.4)."""
        span, latency, asx = ((slice(0, 7), self.down, 4) if direction == "down"
                              else (slice(7, 10), self.up, 0))
        bf, bi = self.bf[span], self.bi[span]
        if not any(bi) and latency.s not in (0, 1):
            raise ValueError("S applies to the interleaved buffer only")
        if latency.s == 0 and any(bi) and (direction != "down" or any(bi[1:])):
            raise ValueError("S = 1/2 is for downstream AS0 only (7.6.4)")
        layout = gdmt_data.framing(mode, bf, bi, asx, latency.rsf, latency.rsi, latency.depth,
                                   latency.s if any(bi) else 1)
        if layout.fast.codeword > 255 or layout.interleaved.codeword > 255:
            raise ValueError("Reed-Solomon codeword longer than 255 bytes")
        return layout

    def bits(self, direction, mode=3):
        """Data bits per DMT symbol, before any trellis overhead (10.9.2.8).

        This is 8 x (KF + RF + KI + RI): bearer bytes, the fast and sync
        bytes, AEX and LEX where the framing structure has them, and the
        RSF and RSI parity bytes per symbol.
        """
        return 8 * self.framing(direction, mode).bytes

    def dual(self, direction):
        span = slice(0, 7) if direction == "down" else slice(7, 10)
        return any(self.bf[span]) and any(self.bi[span])

    def kbps(self, direction):
        """Bearer rate; BF/BI(LS0) = 255 is the 16 kbit/s C-channel (7.4.1.2)."""
        span, ls0 = (range(0, 7), 4) if direction == "down" else (range(7, 10), 7)
        total = 0
        for i in span:
            for count in (self.bf[i], self.bi[i]):
                total += 16 if i == ls0 and count == 255 else 32 * count
        return total


def _rrsi(latency, extended, b8=0):
    if not extended and (latency.depth > 255 or b8):
        raise ValueError("C-RATES1 syntax holds eight interleave-depth bits")
    return bytes([latency.rsf, latency.rsi | b8 << 7,
                  latency.s | (latency.depth >> 8) << 6, latency.depth & 0xFF, 0])


def encode_c_rates(options, *, extended=False):
    """C-RATES1 (no prefix) or C-RATES-RA option bytes: 4 x (BF, BI, RRSI)."""
    if len(options) != 4:
        raise ValueError("C-RATES carries four options")
    out = bytearray()
    for option in options:
        if not extended and option.bi[0] > 255:
            raise ValueError("BI(AS0) above 255 needs the C-RATES-RA syntax")
        out += bytes(option.bf) + bytes([option.bi[0] & 0xFF, *option.bi[1:]])
        out += _rrsi(option.down, extended, option.bi[0] >> 8)
        out += _rrsi(option.up, extended)
    return bytes(out)


def _latency(raw, extended):
    rsf, rsi, s, depth, fs = raw
    if fs:
        raise MessageError("FS(LS2) must be zero")
    if extended:
        return Latency(rsf & 63, rsi & 63, s & 63, (s >> 6) << 8 | depth), rsi >> 7
    if rsf > 63 or rsi > 63 or s > 63:
        raise MessageError("RRSI field out of range")
    return Latency(rsf, rsi, s, depth), 0


def decode_c_rates(data, *, extended=False):
    if len(data) != 120:
        raise MessageError("C-RATES carries 120 bytes")
    options = []
    for i in range(0, 120, 30):
        chunk = data[i:i + 30]
        down, b8 = _latency(chunk[20:25], extended)
        up, _ = _latency(chunk[25:30], extended)
        bi = (chunk[10] | b8 << 8,) + tuple(chunk[11:20])
        options.append(RateOption(tuple(chunk[:10]), bi, down, up))
    return tuple(options)


def encode_r_rates1(options):
    """R-RATES1: the upstream fields copied from C-RATES1 (Table 10-8)."""
    out = bytearray()
    for option in options:
        out += bytes(option.bf[7:]) + bytes(option.bi[7:]) + _rrsi(option.up, False)
    return bytes(out)


def decode_r_rates1(data):
    if len(data) != 44:
        raise MessageError("R-RATES1 carries 44 bytes")
    rows = []
    for i in range(0, 44, 11):
        chunk = data[i:i + 11]
        rows.append((tuple(chunk[:3]), tuple(chunk[3:6]), _latency(chunk[6:11], False)[0]))
    return tuple(rows)


def prefixed(option_bytes):
    """C-RATES1 / R-RATES1 bit stream: prefix, options, then CRC over options."""
    body = bytes_to_bits(option_bytes)
    return bytes_to_bits(PREFIX) + body + crc16(body)


# --- Option selection patterns (Tables 10-14, 10-17, 10-19) ------------------

def select_pattern(down=None, up=None):
    """R-RATES-RA / R-RATES2 (down only) or C-RATES2 (down, up) byte."""
    if down is None:
        return FAIL
    if not 1 <= down <= 4 or (up is not None and not 1 <= up <= 4):
        raise ValueError("option numbers run 1-4")
    return 1 << (down + 3) | 1 << ((up if up is not None else down) - 1)


def parse_pattern(value, *, combined=False, allow_none=False):
    """Return (down, up) option numbers, ('none',) or None for all-fail."""
    if value == FAIL:
        return None
    if allow_none and value == NO_SELECTION:
        return "none"
    high, low = value >> 4, value & 15
    if high not in (1, 2, 4, 8) or low not in (1, 2, 4, 8):
        raise MessageError(f"reserved option pattern {value:08b}")
    down, up = high.bit_length(), low.bit_length()
    if not combined and up != down:
        raise MessageError(f"reserved option pattern {value:08b}")
    return (down, up) if combined else down


# --- 48-bit and 32-bit control messages (Tables 10-6, 10-9, 10-12, 10-13, 10-15, 10-18)

class Fields:
    """Pack named fields into an m0-first message of a fixed width."""

    def __init__(self, width, layout, fixed=None):
        self.width, self.layout, self.fixed = width, layout, fixed or {}

    def encode(self, **values):
        message = 0
        for bit, one in self.fixed.items():
            message |= one << bit
        for name, (low, size, signed) in self.layout.items():
            value = values.pop(name, 0)
            if signed:
                if not -(1 << size - 1) <= value < 1 << size - 1:
                    raise ValueError(f"{name}={value} does not fit {size} signed bits")
                value &= (1 << size) - 1
            elif not 0 <= value < 1 << size:
                raise ValueError(f"{name}={value} does not fit {size} bits")
            message |= value << low
        if values:
            raise TypeError(f"unknown fields {sorted(values)}")
        return bits_of(message, self.width)

    def decode(self, bits, name):
        if len(bits) != self.width:
            raise MessageError(f"{name} carries {self.width} bits")
        message = value_of(bits)
        for bit, one in self.fixed.items():
            if (message >> bit) & 1 != one:
                raise MessageError(f"{name} bit {bit} must be {one}")
        out = {}
        for field_name, (low, size, signed) in self.layout.items():
            value = (message >> low) & ((1 << size) - 1)
            if signed and value >> (size - 1):
                value -= 1 << size
            out[field_name] = value
        return out


C_MSG1 = Fields(48, {
    "margin": (44, 4, False), "trellis": (17, 1, False), "echo_cancel": (16, 1, False),
    "ntr": (11, 1, False), "framing": (9, 2, False), "psd": (6, 3, False),
    "max_bits": (0, 4, False)}, fixed={15: 1})
R_MSG1 = Fields(48, {
    "trellis": (17, 1, False), "echo_cancel": (16, 1, False), "half_s": (14, 1, False),
    "dual_down": (13, 1, False), "dual_up": (12, 1, False), "ntr": (11, 1, False),
    "framing": (9, 2, False), "max_bits": (0, 4, False)}, fixed={15: 1})
C_MSG_RA = Fields(48, {
    "margin": (44, 4, False), "min_margin": (38, 6, True), "max_margin": (32, 6, True)})
C_MSG2 = Fields(32, {
    "attenuation": (26, 6, False), "margin": (16, 5, False), "bmax": (0, 9, False)})
R_MSG2 = Fields(32, {
    "attenuation": (25, 7, False), "margin": (16, 5, False), "bmax": (0, 12, False)})
R_MSG_RA = Fields(80, {
    "r": (49, 7, False), "k": (40, 9, False), "loaded": (32, 8, False),
    "attenuation": (25, 7, False), "coding_gain": (21, 4, False), "margin": (16, 5, False),
    "max_depth": (12, 2, False), "bmax": (0, 12, False)})


def half_db(value, width):
    """Attenuation as twice its value in dB, saturated to the field width."""
    return max(0, min((1 << width) - 1, round(2 * value)))
