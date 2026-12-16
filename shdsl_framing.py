"""G.991.2 (12/2003) single-pair Tc/Tr and synchronous PMS-TC bit streams.

Bits are in transmission order. The lab starts each activation and data burst
with zero scrambler history; real equipment would follow the startup sequence.
No G.hs, timing acquisition, EOC protocol or TPS-TC adaptation is implied.
"""
from dataclasses import dataclass

from gdmt_messages import bits_of, check_crc, value_of, with_crc

ACTIVATION_SYNC = [int(b) for b in '11111001101011']
ACTIVATION_BITS = 4227
# Data sync is negotiated (§6.4.1.19). These are lab choices, not defaults.
DATA_SYNC = {'C': [int(b) for b in '10110010110100'],
             'R': [int(b) for b in '01001101001011']}


class Scrambler:
    """Figures 7-1/2. Feed only the portions for which the register clocks."""
    def __init__(self, sender):
        self.delay = {'C': 5, 'R': 18}[sender]
        self.history = 0

    def apply(self, bits, *, receive=False):
        state = self.history
        out = []
        for bit in bits:
            v = bit ^ ((state >> (self.delay - 1)) & 1) ^ (state >> 22)
            state = ((state << 1) & 0x7fffff) | (bit if receive else v)
            out.append(v)
        self.history = state
        return out


@dataclass(frozen=True)
class Activation:
    """Table 7-2. Precoder taps are exact signed integers in units of 2^-17."""
    taps: tuple
    a: int
    b: int
    vendor: int = 0

    def bits(self):
        if not 128 <= len(self.taps) <= 180:
            raise ValueError('expected 128..180 precoder coefficients')
        body = []
        for tap in self.taps:
            if not -(1 << 21) <= tap < 1 << 21:
                raise ValueError('precoder coefficient outside signed 22-bit range')
            body.extend(bits_of(tap % (1 << 22), 22))
        body.extend([0] * (22 * (180 - len(self.taps))))
        body.extend(bits_of(self.a, 21) + bits_of(self.b, 21))
        body.extend(bits_of(self.vendor, 128) + [0] * 67)  # M-pair field and reserved.
        return ACTIVATION_SYNC + with_crc(body)

    def symbols(self, sender):
        bits = self.bits()
        wire = bits[:14] + Scrambler(sender).apply(bits[14:])
        return [(9 if b else -9) / 16 for b in wire]  # Table 6-4.

    @classmethod
    def receive(cls, samples, sender):
        """Hard-slice a single aligned Tc/Tr. Padding has no separate length field."""
        bits = [int(x >= 0) for x in samples]
        if len(bits) != ACTIVATION_BITS or bits[:14] != ACTIVATION_SYNC:
            raise ValueError('invalid Tc/Tr length or sync')
        plain = Scrambler(sender).apply(bits[14:], receive=True)
        body = check_crc(plain, 'Tc/Tr')
        if any(body[-67:]):
            raise ValueError('expected single-pair mode and zero reserved bits')
        taps = []
        for i in range(0, 3960, 22):
            raw = value_of(body[i:i + 22])
            taps.append(raw - (1 << 22) if raw >= 1 << 21 else raw)
        return cls(tuple(taps), value_of(body[3960:3981]), value_of(body[3981:4002]),
                   value_of(body[4002:4130]))


def crc6(bits):
    """§7.1.3: remainder of m(D) D^6 modulo D^6 + D + 1, high bit first."""
    reg = 0
    for bit in bits:
        feedback = (reg >> 5) ^ bit
        reg = ((reg << 1) & 63) ^ (3 if feedback else 0)
    return bits_of(reg, 6)[::-1]


@dataclass
class Received:
    payload: list
    eoc: list
    sync_ok: bool
    previous_crc_ok: bool = None


class Synchronous:
    """One TX or RX stream. Table 7-1 splits the CRC into three pairs."""
    def __init__(self, sender, kbps):
        if not isinstance(kbps, int) or kbps % 8 or not 192 <= kbps <= 5696:
            raise ValueError('expected payload kbit/s in 8 kbit/s steps')
        self.sync = DATA_SYNC[sender]
        self.scrambler = Scrambler(sender)
        self.k = kbps * 6 // 4
        self.size = 4 * self.k + 48
        self.previous = None
        # Zero-based offsets within the scrambled body (after sync).
        self.positions = tuple(i * self.k + offset for i, offset in enumerate((6, 16, 26), 1))

    def _check(self, body):
        protected = list(body)
        for pos in reversed(self.positions):
            del protected[pos:pos + 2]
        self.previous = crc6(protected)

    def send(self, payload, eoc=(1,) * 20):
        if len(payload) != self.k * 4 or len(eoc) != 20:
            raise ValueError('wrong synchronous payload or EOC length')
        b, e, k = list(payload), list(eoc), self.k
        if any(bit not in (0, 1) for bit in b + e):
            raise ValueError('expected binary data')
        c = self.previous or [0] * 6
        # All indicators normal; spare bits high, two fixed stuff bits.
        body = ([1, 1] + b[:k] + e[:4] + c[:2] + [1, 1] + e[4:6]
                + b[k:2*k] + e[6:10] + c[2:4] + [1] + e[10:12] + [1]
                + b[2*k:3*k] + e[12:16] + c[4:] + e[16:] + b[3*k:])
        self._check(body)
        return self.sync + self.scrambler.apply(body) + [1, 1]

    def receive(self, wire):
        if len(wire) != self.size:
            raise ValueError('wrong synchronous frame length')
        body = self.scrambler.apply(wire[14:-2], receive=True)
        sent = [b for pos in self.positions for b in body[pos:pos + 2]]
        valid = None if self.previous is None else sent == self.previous
        self._check(body)
        k = self.k
        payload = [bit for start in (2, k+12, 2*k+22, 3*k+32) for bit in body[start:start+k]]
        i, j, h = self.positions
        eoc = (body[i-4:i] + body[i+4:i+6] + body[j-4:j] + body[j+3:j+5]
               + body[h-4:h] + body[h+2:h+6])
        return Received(payload, eoc, list(wire[:14]) == self.sync, valid)
