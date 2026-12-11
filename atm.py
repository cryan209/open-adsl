"""ATM cell TC functions of G.992.1 §7.2.3 (I.432.1 procedures).

Cells go into AS0 (downstream) or LS0 (upstream) byte by byte, MSB first
(7.2.3.4), so with reduced-overhead framing the receiver can delineate
cells byte by byte (7.2.3.5).
"""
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
        out = bytearray()
        state = self.state
        for byte in payload:
            result = 0
            for i in range(7, -1, -1):
                bit = (byte >> i) & 1
                value = bit ^ ((state >> 42) & 1)
                result |= value << i
                line = bit if self.descramble else value
                state = ((state << 1) | line) & ((1 << 43) - 1)
            out.append(result)
        self.state = state
        return bytes(out)


class CellSource:
    """Cell-rate decoupling: user cells when queued, otherwise idle cells."""

    def __init__(self, lead_in=0):
        self.queue = []
        self.scrambler = PayloadScrambler()
        self.pending = bytearray()
        self.sent = 0
        self.lead_in = lead_in   # Idle cells sent first, so the far end can delineate.

    def submit(self, head, payload):
        if len(head) != HEADER or len(payload) != CELL - HEADER:
            raise ValueError("a cell is a 5-byte header and a 48-byte payload")
        self.queue.append(bytes(head) + bytes(payload))

    def take(self, count):
        """Next `count` line bytes, completing cells as needed."""
        while len(self.pending) < count:
            if self.queue and self.lead_in <= 0:
                cell = self.queue.pop(0)
                self.sent += 1
            else:
                cell = IDLE_HEADER + bytes([hec(IDLE_HEADER)]) + bytes([IDLE_PAYLOAD] * 48)
                self.lead_in -= 1
            self.pending += cell[:HEADER] + self.scrambler(cell[HEADER:])
        out, self.pending = bytes(self.pending[:count]), self.pending[count:]
        return out


class Delineator:
    """HUNT / PRESYNC / SYNC state machine of Figure 7-3, byte by byte."""

    def __init__(self):
        self.state = "HUNT"
        self.buffer = bytearray()
        self.count = 0
        self.descrambler = PayloadScrambler(descramble=True)
        self.cells = []
        self.hec_errors = self.idle = 0
        self.delineated = 0         # Cells through HEC while in SYNC (G.997.1 CD-P).
        self.idle_bit_errors = 0    # Bit errors in idle cell payloads (IBE-P).

    def lose_alignment(self):
        """Discard a partial cell when line bytes are missing."""
        self.buffer.clear()
        self.state, self.count = "HUNT", 0

    def push(self, data):
        self.buffer += data
        while True:
            if self.state == "HUNT":
                if len(self.buffer) < HEADER:
                    return
                if hec(self.buffer[:4]) == self.buffer[4]:
                    self.state, self.count = "PRESYNC", 0
                else:
                    del self.buffer[0]
                    continue
            if len(self.buffer) < CELL:
                return
            cell = bytes(self.buffer[:CELL])
            good = hec(cell[:4]) == cell[4]
            payload = self.descrambler(cell[HEADER:])
            if self.state == "PRESYNC":
                if not good:
                    self.state = "HUNT"
                    del self.buffer[0]
                    continue
                self.count += 1
                if self.count >= DELTA:
                    self.state, self.count = "SYNC", 0
            elif self.state == "SYNC":
                self.delineated += 1
                if good:
                    self.count = 0
                    if is_idle(cell):
                        self.idle += 1
                        self.idle_bit_errors += sum(bin(b ^ IDLE_PAYLOAD).count("1")
                                                    for b in payload)
                    else:
                        self.cells.append(cell[:HEADER] + payload)
                else:
                    self.hec_errors += 1
                    self.count += 1
                    if self.count >= ALPHA:
                        self.state = "HUNT"
            del self.buffer[:CELL]
