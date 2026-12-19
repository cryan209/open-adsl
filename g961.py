"""G.961 (03/93) Appendices I and II: aligned basic-rate U-interface frames.

Input is a packed sequence of 18-bit B1/B2/D slots, first bit in the MSB.
Separate instances per transmitter and receiver. No call control or activation.
"""
from dataclasses import dataclass
from typing import Optional

from hdsl import LEVELS, bits, number

# Figure I.1, indexed by binary nibble. Left alphabet through 'limit',
# right alphabet thereafter. The trit sum is the alphabet increment.
MMS = ((1, '+0+', '0-0'), (4, '0-+', '0-+'), (4, '+-0', '+-0'), (3, '00+', '--0'),
       (4, '-+0', '-+0'), (1, '0++', '-00'), (2, '-++', '--+'), (4, '-0+', '-0+'),
       (3, '+00', '0--'), (3, '+-+', '---'), (2, '++-', '+--'), (4, '+0-', '+0-'),
       (1, '+++', '-+-'), (3, '0+0', '-0-'), (4, '0+-', '0+-'), (1, '++0', '00-'))


def trits(s):
    return tuple('-0+'.index(c)-1 for c in s)


INVERSE = {trits(s): n for n, (_, a, b) in enumerate(MMS) for s in (a, b)}
INVERSE[(0, 0, 0)] = 0
FW = {'LT': trits('+++---+--+-'), 'NT1': trits('-+--+---+++')}
QUAT = (3, 3, -3, -3, -3, 3, -3, 3, 3)
INVERTED = tuple(-q for q in QUAT)


def mms(nibble, state):
    if state not in range(1, 5) or nibble not in range(16):
        raise ValueError('invalid MMS43 nibble or alphabet')
    limit, a, b = MMS[nibble]
    word = trits(a if state <= limit else b)
    return word, state + sum(word)


def crc12(seq):
    """Figure II.4: shift data into cell 1, feedback from cell 12. No flush."""
    reg = 0
    for value in seq:
        reg = ((reg << 1 | value) & 0xfff) ^ (0x80f if reg & 0x800 else 0)
    return reg


def multiplex(b1, b2, d):
    """Pack equal-duration 64/64/16 kbit/s streams as 18-bit slots."""
    if len(b1) != len(b2) or len(b1) != 4*len(d):
        raise ValueError('expected four B1 and B2 bytes per D byte')
    stream = bytearray()
    for j, byte in enumerate(d):
        group = 0
        for i in range(4):
            slot = (b1[4*j+i] << 10) | (b2[4*j+i] << 2) | ((byte >> (6-2*i)) & 3)
            group = (group << 18) | slot
        stream.extend(group.to_bytes(9, 'big'))
    return bytes(stream)


def demultiplex(stream):
    if len(stream) % 9:
        raise ValueError('expected a whole number of four-slot groups')
    b1, b2, d = bytearray(), bytearray(), bytearray()
    for i in range(0, len(stream), 9):
        group = int.from_bytes(stream[i:i+9], 'big')
        byte = 0
        for shift in (54, 36, 18, 0):
            slot = group >> shift
            b1.append((slot >> 10) & 255)
            b2.append((slot >> 2) & 255)
            byte = (byte << 2) | (slot & 3)
        d.append(byte)
    return bytes(b1), bytes(b2), bytes(d)


class Line:
    def __init__(self, sender='LT'):
        if sender not in FW:
            raise ValueError('sender must be LT or NT1')
        self.sender = sender
        self.state = 1

    def transform(self, seq, receive=False):
        out = []
        shift = 4 if self.sender == 'LT' else 17
        for b in seq:
            value = b ^ ((self.state >> shift ^ self.state >> 22) & 1)
            self.state = ((self.state << 1) | (b if receive else value)) & 0x7fffff
            out.append(value)
        return out


@dataclass(frozen=True)
class TernaryFrame:
    data: bytes
    cl: int
    violations: int


class MMS43(Line):
    """One 1 ms frame. Start in S1 and carry the alphabet across frames."""
    def __init__(self, sender='LT'):
        super().__init__(sender)
        self.alphabet = 1

    def encode(self, data, cl=0):
        if len(data) != 18 or cl not in (-1, 0, 1):
            raise ValueError('expected 144 bits and one CL trit')
        stream = self.transform(bits(int.from_bytes(data, 'big'), 144))
        result = []
        for i in range(0, 144, 4):
            word, self.alphabet = mms(number(stream[i:i+4]), self.alphabet)
            result.extend(word)
        result.insert(84, cl)
        return tuple(result) + FW[self.sender]

    def decode(self, symbols):
        s = tuple(symbols)
        if len(s) != 120 or s[-11:] != FW[self.sender] or any(t not in (-1, 0, 1) for t in s):
            raise ValueError('invalid MMS43 frame')
        stream = s[:84]+s[85:109]
        data, violations = [], 0
        for i in range(0, 108, 3):
            word = stream[i:i+3]
            value = INVERSE[word]
            expected, self.alphabet = mms(value, self.alphabet)
            violations += word != expected
            data.extend(bits(value, 4))
        return TernaryFrame(number(self.transform(data, True)).to_bytes(18, 'big'), s[84], violations)


def align(symbols, sender='LT'):
    """I.5 acquisition only: require four frame words 120 symbols apart."""
    fw = FW[sender]
    for start in range(len(symbols)-479):
        if all(tuple(symbols[i+109:i+120]) == fw for i in range(start, start+480, 120)):
            return start
    return None


@dataclass(frozen=True)
class Multiframe:
    data: bytes
    maintenance: tuple
    previous_ok: Optional[bool]


class TwoB1Q(Line):
    """Eight frames (12 ms). M1 is the high bit of each six-bit M field."""
    def __init__(self, sender='LT'):
        super().__init__(sender)
        self.previous = None

    def encode(self, data, maintenance=(63,)*8):
        if len(data) != 216 or len(maintenance) != 8 or any(x not in range(64) for x in maintenance):
            raise ValueError('expected 1728 data bits and eight six-bit M fields')
        stream = bits(int.from_bytes(data, 'big'), 1728)
        covered, quats = [], []
        for i, m in enumerate(maintenance):
            if i >= 2:
                m = (m & 60) | (((self.previous or 0) >> (14-2*i)) & 3)
            block = stream[i*216:(i+1)*216] + bits(m, 6)
            covered.extend(block[:216]+[block[219]])
            scrambled = self.transform(block)
            quats.extend(QUAT if i else INVERTED)
            quats.extend(LEVELS[2*a+b] for a, b in zip(scrambled[::2], scrambled[1::2]))
        self.previous = crc12(covered)
        return tuple(quats)

    def decode(self, quats):
        if len(quats) != 960 or any(q not in LEVELS for q in quats) or any(
                tuple(quats[i:i+9]) != (QUAT if i else INVERTED) for i in range(0, 960, 120)):
            raise ValueError('invalid 2B1Q multiframe')
        covered, data, fields = [], [], []
        for i in range(0, 960, 120):
            block = self.transform((b for q in quats[i+9:i+120] for b in divmod(LEVELS.index(q), 2)), True)
            data.extend(block[:216])
            covered.extend(block[:216]+[block[219]])
            fields.append(number(block[216:]))
        reported = number(b for m in fields[2:] for b in bits(m & 3, 2))
        ok = self.previous == reported if self.previous is not None else None
        self.previous = crc12(covered)
        return Multiframe(number(data).to_bytes(216, 'big'), tuple(fields), ok)


if __name__ == '__main__':
    payload = bytes(range(216))
    for side in FW:
        tx, rx = MMS43(side), MMS43(side)
        wire = sum((tx.encode(payload[i:i+18]) for i in range(0, 216, 18)), ())
        recovered = b''.join(rx.decode(wire[i:i+120]).data for i in range(0, 1440, 120))
        print(f'{side} MMS43: {len(wire)} trits, offset={align((0,)*17+wire, side)}, intact={recovered == payload}')
        tx, rx = TwoB1Q(side), TwoB1Q(side)
        wire = tx.encode(payload)
        got = rx.decode(wire)
        check = rx.decode(tx.encode(payload)).previous_ok
        print(f'{side} 2B1Q: {len(wire)} quats, intact={got.data == payload}, delayed CRC={check}')
