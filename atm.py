"""ATM cell TC functions of G.992.1 §7.2.3 (I.432.1 procedures).

Cells go into AS0 (downstream) or LS0 (upstream) byte by byte, MSB first
(7.2.3.4), so with reduced-overhead framing the receiver can delineate
cells byte by byte (7.2.3.5).
"""
from collections import deque

CELL = 53
HEADER = 5
IDLE_HEADER = bytes([0x00, 0x00, 0x00, 0x01])
IDLE_PAYLOAD = 0x6A
ALPHA, DELTA = 7, 6     # I.432 suggestions; G.992.1 leaves the choice open.


def hec(header4):
    """CRC-8 with x^8 + x^2 + x + 1 over the first four octets, XOR 01010101."""
    crc = 0
    for byte in header4:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0x55


def header(vpi, vci, pti=0, clp=0, gfc=0):
    """UNI header with its HEC."""
    for name, value, width in (("VPI", vpi, 8), ("VCI", vci, 16), ("PTI", pti, 3),
                               ("CLP", clp, 1), ("GFC", gfc, 4)):
        if not isinstance(value, int) or not 0 <= value < 1 << width:
            raise ValueError(f"{name} must fit in {width} bits")
    word = gfc << 28 | vpi << 20 | vci << 4 | pti << 1 | clp
    four = word.to_bytes(4, "big")
    return four + bytes([hec(four)])


def is_idle(cell):
    return cell[:4] == IDLE_HEADER


class PayloadScrambler:
    """Self-synchronizing x^43 + 1 scrambler over payload bits, MSB first."""

    def __init__(self, descramble=False):
        self.state = 0             # Last 43 line bits, most recent in bit 0.
        self.descramble = descramble

    def __call__(self, payload):
        # Treat the MSB-first payload as a word. The 43 previous line bits
        # supply the first feedback bits, even for a short final fragment.
        width = 8 * len(payload)
        data = int.from_bytes(payload, "big")
        history = self.state << width
        if self.descramble:
            line = data
            result = data ^ (((history | line) >> 43) & ((1 << width) - 1))
        else:
            line = data ^ ((history >> 43) & ((1 << width) - 1))
            # y[i] = x[i] XOR y[i-43]. Each shift doubles the number
            # of terms included in the XOR at every bit position.
            shift = 43
            while shift < width:
                line ^= line >> shift
                shift *= 2
            result = line
        self.state = (history | line) & ((1 << 43) - 1)
        return result.to_bytes(len(payload), "big")


class CellSource:
    """Cell-rate decoupling: user cells when queued, otherwise idle cells."""

    def __init__(self, lead_in=0, *, bit_offset=0):
        if not isinstance(bit_offset, int) or not 0 <= bit_offset <= 7:
            raise ValueError("ATM bit offset must be in 0..7")
        self.bit_offset = bit_offset
        self.tail = 0
        self.queue = deque()
        self.scrambler = PayloadScrambler()
        self.pending = bytearray()
        self.sent = self.idle = 0
        self.lead_in = lead_in   # Idle cells sent first, so the far end can delineate.

    def submit(self, head, payload):
        if len(head) != HEADER or len(payload) != CELL - HEADER:
            raise ValueError("a cell is a 5-byte header and a 48-byte payload")
        self.queue.append(bytes(head) + bytes(payload))

    def take(self, count):
        """Next `count` line bytes, completing cells as needed."""
        while len(self.pending) < count:
            if self.queue and self.lead_in <= 0:
                cell = self.queue.popleft()
                self.sent += 1
            else:
                cell = IDLE_HEADER + bytes([hec(IDLE_HEADER)]) + bytes([IDLE_PAYLOAD] * 48)
                self.lead_in -= 1
                self.idle += 1
            line = cell[:HEADER] + self.scrambler(cell[HEADER:])
            if self.bit_offset:
                # Simulate an ATU-R that does not preserve T-R byte boundaries.
                # Carry the displaced low bits across both idle and user cells.
                bits = int.from_bytes(line, "big")
                shifted = (self.tail << (8 * CELL - self.bit_offset)) | (bits >> self.bit_offset)
                self.tail = bits & ((1 << self.bit_offset) - 1)
                line = shifted.to_bytes(CELL, "big")
            self.pending += line
        out, self.pending = bytes(self.pending[:count]), self.pending[count:]
        return out


class Delineator:
    """Figure 7-3. ATU-C in mode 0 must hunt bit by bit (§7.2.4)."""

    def __init__(self, *, bit_hunt=False):
        self.bit_hunt = bit_hunt
        self.offset = 0  # MSB-first bits already consumed in buffer[0].
        self.state = "HUNT"
        self.buffer = bytearray()
        self.count = 0
        self.descrambler = PayloadScrambler(descramble=True)
        self.cells = []
        self.on_cell = self.cells.append  # A streaming consumer can replace the default capture.
        self.user_cells = 0
        self.hec_errors = self.idle = 0
        self.delineated = 0         # Cells through HEC while in SYNC (G.997.1 CD-P).
        self.idle_bit_errors = 0    # Bit errors in idle cell payloads (IBE-P).

    def lose_alignment(self):
        """Discard a partial cell when line bytes are missing."""
        self.buffer.clear()
        self.offset = 0
        self.state, self.count = "HUNT", 0

    def _advance_hunt(self):
        if self.bit_hunt and self.offset < 7:
            self.offset += 1
        else:
            del self.buffer[0]
            self.offset = 0

    def _peek(self, size):
        if not self.offset:
            return bytes(self.buffer[:size])
        # A shifted cell shares its final input byte with the next cell.
        word = int.from_bytes(self.buffer[:size + 1], "big") >> (8 - self.offset)
        return (word & ((1 << (8 * size)) - 1)).to_bytes(size, "big")

    def push(self, data):
        self.buffer += data
        while True:
            extra = int(bool(self.offset))
            if self.state == "HUNT":
                if len(self.buffer) < HEADER + extra:
                    return
                head = self._peek(HEADER)
                if hec(head[:4]) != head[4]:
                    self._advance_hunt()
                    continue
                self.state, self.count = "PRESYNC", 0
            if len(self.buffer) < CELL + extra:
                return
            cell = self._peek(CELL)
            good = hec(cell[:4]) == cell[4]
            if self.state == "PRESYNC":
                if not good:
                    self.state = "HUNT"
                    self._advance_hunt()
                    continue
                self.descrambler(cell[HEADER:])
                self.count += 1
                if self.count >= DELTA:
                    self.state, self.count = "SYNC", 0
            elif self.state == "SYNC":
                payload = self.descrambler(cell[HEADER:])
                self.delineated += 1
                if good:
                    self.count = 0
                    if is_idle(cell):
                        self.idle += 1
                        self.idle_bit_errors += sum(bin(b ^ IDLE_PAYLOAD).count("1")
                                                    for b in payload)
                    else:
                        self.user_cells += 1
                        self.on_cell(cell[:HEADER] + payload)
                else:
                    self.hec_errors += 1
                    self.count += 1
                    if self.count >= ALPHA:
                        self.state = "HUNT"
            del self.buffer[:CELL]
