"""G.991.1 (10/1998) §§5.3–5.4, 6.2: the 2304 kbit/s core over 2B1Q.

One frame per call, aligned integer symbols, no analogue front end or activation.
DS1 maps the 1544 kbit/s Annex A format. See hdsl_cap.py for Annex B symbols.
"""
from dataclasses import dataclass

LEVELS = (-3, -1, 3, 1)  # Table 2: sign bit first, then magnitude
SYNC = (3, 3, 3, -3, -3, 3, -3)
BAUD = {1: 1160000, 2: 584000, 3: 392000}
CORE = 12 * 144  # twelve 500 us core frames per nominal six milliseconds
CRC = (6, 7, 16, 17, 26, 27)  # indices in the 32 non-sync overhead bits
EOC = (2, 3, 4, 5, 11, 12, 13, 14, 15, 22, 23, 24, 25)


def bits(value, width):
    if not 0 <= value < 1 << width:
        raise ValueError('field out of range')
    return [(value >> i) & 1 for i in reversed(range(width))]


def number(seq):
    value = 0
    for bit in seq:
        value = 2*value + bit
    return value


def crc6(seq):
    """First transmitted bit is the highest coefficient; x^6 + x + 1."""
    state = 0
    for bit in seq:
        feedback = bit ^ (state >> 5)
        state = ((state << 1) & 63) ^ (3 if feedback else 0)
    return state


def split(core, pairs):
    if pairs not in BAUD or len(core) != CORE:
        raise ValueError('expected 1728 core bytes and one to three pairs')
    return tuple(core[i::pairs] for i in range(pairs))


def join(stripes):
    if len(stripes) not in BAUD or any(len(s)*len(stripes) != CORE for s in stripes):
        raise ValueError('incomplete HDSL core')
    return bytes(b for row in zip(*stripes) for b in row)


def identity(pairs, pair):
    """First eight Z bits as a byte. None indicates unassigned NTU."""
    if pairs not in BAUD or (pair is not None and not 1 <= pair <= pairs):
        raise ValueError('invalid pair number')
    if pair is None or pairs == 1:
        return 255
    return (1 << (8-pair)) | (255 >> pairs)


class PairOrder:
    """NTU §6.2.2: six consecutive valid IDs; retain assignments until reset."""
    def __init__(self, pairs):
        if pairs not in (2, 3):
            raise ValueError('pair identification requires two or three pairs')
        self.labels = [identity(pairs, i+1) for i in range(pairs)]
        self.previous = [None] * pairs
        self.runs = [0] * pairs
        self.assigned = [None] * pairs

    def observe(self, labels):
        if len(labels) != len(self.labels):
            raise ValueError('missing Z bits')
        for i, label in enumerate(labels):
            if self.assigned[i] is not None:
                continue
            # Only Z1..Zp identify the pair; don't require the reserved ones.
            value = label | (255 >> len(labels))
            self.runs[i] = self.runs[i]+1 if self.previous[i] == value else 1
            self.previous[i] = value
            if self.runs[i] >= 6 and value in self.labels and value not in self.assigned:
                self.assigned[i] = value
        if None not in self.assigned:
            return tuple(self.assigned.index(v) for v in self.labels)
        return None


@dataclass(frozen=True)
class Received:
    payload: bytes
    z: bytes
    eoc: int
    previous_ok: object  # None for the first frame
    stuffed: bool
    overhead: tuple


class Line:
    """One direction on one pair. Use separate instances for TX and RX."""
    def __init__(self, pairs, sender='LTU'):
        if pairs not in BAUD or sender not in ('LTU', 'NTU'):
            raise ValueError('expected one to three pairs and LTU or NTU sender')
        self.pairs = pairs
        self.tap = 5 if sender == 'LTU' else 18
        self.state = (1 << 23)-1  # bench seed; scrambler runs across frame boundaries
        self.previous = None
        self.short = BAUD[pairs]*6//1000 - 1
        # Tables 3–5: four groups of 12 payload blocks, with 2/10/10/10 HOH bits.
        self.width = 36//pairs
        self.hoh = []
        self.blocks = []
        pos = 0
        for count in (2, 10, 10, 10):
            self.hoh.extend(range(pos, pos+count))
            pos += count
            for _ in range(12):
                self.blocks.append(pos)
                pos += 1 + 8*self.width
        self.skip = {self.hoh[i] for i in CRC}
        assert pos == 2*(self.short-len(SYNC))

    def _transform(self, data, receive):
        state = self.state
        for i, value in enumerate(data):
            out = value ^ ((state >> 22) & 1) ^ ((state >> (self.tap-1)) & 1)
            state = ((state << 1) | (value if receive else out)) & 0x7fffff
            data[i] = out
        self.state = state

    def _check(self, data):
        return crc6(b for i, b in enumerate(data) if i not in self.skip)

    def pack(self, payload, *, z=b'\xff'*6, eoc=0x1fff):
        """Common binary frame body, before line coding, excluding sync and stuff."""
        if len(payload) != self.width*48 or len(z) != 6:
            raise ValueError('wrong stripe or Z channel length')
        data = [1] * (2*(self.short-len(SYNC)))
        for fields, value in ((CRC, self.previous or 0), (EOC, eoc)):
            for i, bit in zip(fields, bits(value, len(fields))):
                data[self.hoh[i]] = bit
        data[self.hoh[29]] = 0  # indc/indr: ready
        for i, pos in enumerate(self.blocks):
            data[pos] = (z[i//8] >> (7-i%8)) & 1
            block = payload[i*self.width:(i+1)*self.width]
            data[pos+1:pos+1+8*self.width] = bits(int.from_bytes(block, 'big'), 8*self.width)
        self.previous = self._check(data)
        return data

    def encode(self, payload, *, z=b'\xff'*6, eoc=0x1fff, stuffed=False):
        data = self.pack(payload, z=z, eoc=eoc)
        self._transform(data, False)
        quats = tuple(LEVELS[2*a+b] for a, b in zip(data[::2], data[1::2]))
        return SYNC + quats + ((1, -1) if stuffed else ())

    def decode(self, symbols):
        if len(symbols) not in (self.short, self.short+2) or tuple(symbols[:7]) != SYNC:
            raise ValueError('wrong frame length or Barker word')
        if any(q not in LEVELS for q in symbols):
            raise ValueError('invalid 2B1Q symbol')
        data = [b for q in symbols[7:self.short] for b in divmod(LEVELS.index(q), 2)]
        self._transform(data, True)
        return self.unpack(data, stuffed=len(symbols) > self.short)

    def unpack(self, data, *, stuffed=False):
        if len(data) != 2*(self.short-len(SYNC)) or any(b not in (0, 1) for b in data):
            raise ValueError('invalid HDSL frame body')
        overhead = tuple(data[i] for i in self.hoh)
        check = number(overhead[i] for i in CRC)
        ok = None if self.previous is None else check == self.previous
        self.previous = self._check(data)
        z = number(data[i] for i in self.blocks).to_bytes(6, 'big')
        payload = b''.join(number(data[i+1:i+1+8*self.width]).to_bytes(self.width, 'big')
                           for i in self.blocks)
        return Received(payload, z, number(overhead[i] for i in EOC), ok, stuffed, overhead)


@dataclass(frozen=True)
class DS1Frame:
    payload: bytes       # forty-eight 24-byte DS1 frames without the F bits
    framing: bytes       # forty-eight F bits, first transmitted in the MSB
    previous_ok: tuple   # one delayed CRC result per physical pair


class DS1:
    """Annex A, Figure A.1. Fixed pair order, no Z-bit identification.

    Each of the two 392-kbaud lines uses the same 97-bit block geometry
    and idle HOH layout as a single stripe of the main three-pair system.
    The bit otherwise occupied by Z carries the same DS1 F bit on both.
    """
    def __init__(self, sender='LTU'):
        self.lines = (Line(3, sender), Line(3, sender))

    def encode(self, payload, framing, *, stuffed=False):
        if len(payload) != 48*24 or len(framing) != 6:
            raise ValueError('expected 48 DS1 frames: 1152 data bytes and 48 F bits')
        return tuple(line.encode(b''.join(payload[j:j+12] for j in range(offset, len(payload), 24)),
                                 z=framing, stuffed=stuffed)
                     for line, offset in zip(self.lines, (0, 12)))

    def decode(self, wires):
        if len(wires) != 2:
            raise ValueError('DS1 requires two lines')
        a, b = (line.decode(wire) for line, wire in zip(self.lines, wires))
        if a.z != b.z:
            raise ValueError('DS1 framing bits disagree')
        payload = b''.join(a.payload[j:j+12]+b.payload[j:j+12] for j in range(0, 576, 12))
        return DS1Frame(payload, a.z, (a.previous_ok, b.previous_ok))


if __name__ == '__main__':
    for count, baud in BAUD.items():
        tx, rx = [Line(count) for _ in range(2)]
        payload = split(bytes(range(144))*12, count)[0]
        for stuff in (False, True):
            q = tx.encode(payload, stuffed=stuff, z=bytes([identity(count, 1)]) + b'\xff'*5)
            frame = rx.decode(q)
            print(f'{count} pair(s), {baud//1000} kbaud, {len(q)} quats, '
                  f'{len(payload)} bytes, intact={frame.payload == payload}, prior CRC={frame.previous_ok}')
    application = bytes(range(24))*48
    wires = DS1().encode(application, b'\xaa'*6)
    print('DS1, two 392 kbaud pairs, 48 x 193 bits, intact=', DS1().decode(wires).payload == application)
