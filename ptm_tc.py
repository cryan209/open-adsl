"""64/65-octet PTM-TC (G.992.3 Annex N, used by G.993.2 L.3).

Packets travel in 65-octet codewords: a sync octet and 64 octet fields
(Table N.1). A codeword is 0F16 followed by 64 data octets when every
field carries data of a frame already started; otherwise its sync octet
is F016 and the fields hold control characters (Table N.2): Ck ends a
frame with k more data octets (k + 1016 with even parity), S starts a
frame, Z is idle fill and Y marks idle while out of sync. A frame is
the packet followed by the 16-bit TC-CRC that G.993.2 L.3.8 requires.

The transmitter starts a frame as soon as one is queued and there is room
for S, and sends all-data codewords while 64 or more frame octets remain
(so a frame of exactly 64 remaining octets ends with C0 in the next
codeword). Preemption and short packets (N.3.1.2) are not supported:
packets must be 64 octets or longer, as Ethernet frames are.

Bench readings of IEEE 802.3 clause 61.3.3, which is not in specs/: the
TC-CRC is the ISO/IEC 13239 FCS-16 (x^16 + x^12 + x^5 + 1, preset FFFF,
complemented, low octet first), and the receiver locks after two
consecutive valid sync octets 65 octets apart and loses lock after two
consecutive invalid ones.

Octet values here are PTM-TC values. G.993.2 9.1 and G.992.3 N.3.4 send
the PTM-TC MSB first and take it as the PMS-TC LSB, so a PMS-TC bearer
octet is the bit reversal of the PTM-TC octet: `to_bearer` and
`from_bearer` apply that.
"""
from collections import deque
from dataclasses import dataclass

from ghs import fcs

ALL_DATA, END_OR_IDLE = 0x0F, 0xF0
Z, Y, S = 0x00, 0xD1, 0x50
FIELDS = 64
CODEWORD = FIELDS + 1
MIN_PACKET = 64
_REVERSE = bytes(int(f"{v:08b}"[::-1], 2) for v in range(256))


def c(k):
    """Ck: k + 1016 with the MSB set for even parity."""
    if not 0 <= k <= 63:
        raise ValueError("k must be 0..63")
    v = k + 0x10
    return v | (bin(v).count("1") & 1) << 7


_C = {c(k): k for k in range(64)}


def to_bearer(data):
    return bytes(_REVERSE[b] for b in data)


from_bearer = to_bearer


def tc_frame(packet, *, checksum=fcs):
    """The packet and its TC-CRC."""
    if len(packet) < MIN_PACKET:
        raise ValueError(f"packets must be at least {MIN_PACKET} octets (no short packets)")
    return bytes(packet) + checksum(packet).to_bytes(2, "little")


class Transmitter:
    """Packets in, a stream of 65-octet codewords out (pulled by count)."""

    def __init__(self, *, checksum=fcs):
        self.checksum = checksum
        self.queue = deque()
        self.current = b""       # Octets of the frame in progress still to send.
        self.started = False
        self.stream = bytearray()
        self.codewords = 0

    def send(self, packet):
        self.queue.append(tc_frame(packet, checksum=self.checksum))

    def codeword(self):
        self.codewords += 1
        if self.started and len(self.current) >= FIELDS:
            out = bytes([ALL_DATA]) + self.current[:FIELDS]
            self.current = self.current[FIELDS:]
            return out
        fields = bytearray()
        if self.started:
            fields.append(c(len(self.current)))
            fields += self.current
            self.current, self.started = b"", False
        while len(fields) < FIELDS:
            if self.queue and len(fields) <= FIELDS - 2:
                self.current, self.started = self.queue.popleft(), True
                room = FIELDS - len(fields) - 1
                fields.append(S)
                fields += self.current[:room]
                self.current = self.current[room:]
            else:
                fields.append(Z)
        return bytes([END_OR_IDLE]) + bytes(fields)

    def take(self, count):
        while len(self.stream) < count:
            self.stream += self.codeword()
        out = bytes(self.stream[:count])
        del self.stream[:count]
        return out


@dataclass
class Report:
    codewords: int = 0
    packets: int = 0
    crc_errors: int = 0
    coding_violations: int = 0
    sync_losses: int = 0


class Receiver:
    """Decode codewords and deliver packets to `on_packet`.

    Set `retain_packets=False` for streams that consume packets via the callback
    and do not need a second copy in `packets`.
    """

    LOCK, UNLOCK = 2, 2

    def __init__(self, on_packet=None, *, checksum=fcs, retain_packets=True):
        self.checksum = checksum
        self.on_packet = on_packet or (lambda packet: None)
        self.retain_packets = retain_packets
        self.report = Report()
        self.buffer = bytearray()
        self.synced = False
        self.misses = 0
        self.frame = None        # bytearray while inside a frame.
        self.packets = []

    def push(self, data):
        self.buffer += data
        while True:
            if not self.synced:
                if not self._hunt():
                    return
                continue
            if len(self.buffer) < CODEWORD:
                return
            word = bytes(self.buffer[:CODEWORD])
            del self.buffer[:CODEWORD]
            self._codeword(word)

    def _hunt(self):
        """Find LOCK sync octets in a row 65 apart; drop octets before them."""
        need = (self.LOCK - 1) * CODEWORD + 1
        while len(self.buffer) >= need:
            if all(self.buffer[i * CODEWORD] in (ALL_DATA, END_OR_IDLE) for i in range(self.LOCK)):
                self.synced, self.misses, self.frame = True, 0, None
                return True
            del self.buffer[0]
        return False

    def _violation(self):
        self.report.coding_violations += 1
        self.frame = None

    def _codeword(self, word):
        sync, fields = word[0], word[1:]
        if sync not in (ALL_DATA, END_OR_IDLE):
            self.misses += 1
            self._violation()
            if self.misses >= self.UNLOCK:
                self.synced = False
                self.report.sync_losses += 1
            return
        self.misses = 0
        self.report.codewords += 1
        if sync == ALL_DATA:
            if self.frame is None:
                self._violation()
            else:
                self.frame += fields
            return
        i = 0
        if self.frame is not None:
            k = _C.get(fields[0])
            if k is None:
                self._violation()
            else:
                self.frame += fields[1:1 + k]
                self._finish(bytes(self.frame))
                self.frame = None
                i = 1 + k
        while i < FIELDS:
            octet = fields[i]
            if octet == S:
                self.frame = bytearray(fields[i + 1:])
                return
            if octet != Z and not (octet == Y and i == 0):
                self._violation()
                return
            i += 1

    def _finish(self, frame):
        packet, crc = frame[:-2], frame[-2:]
        if len(frame) < 2 or self.checksum(packet).to_bytes(2, "little") != crc:
            self.report.crc_errors += 1
            return
        self.report.packets += 1
        if self.retain_packets:
            self.packets.append(packet)
        self.on_packet(packet)
