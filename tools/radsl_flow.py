"""Bench selective-repeat protocol carried inside RADSL AAL5 PDUs.

Each endpoint owns only its outgoing bytes and what it decoded. Cumulative
ACK plus a 16-slot receive map fits two maximum downstream bursts. All
headers in a duplex launch describe reception *before* that launch.
"""
import struct

HEADER = struct.Struct('!cIIIH')  # direction, total bytes, sequence, ACK base, bitmap
CHUNK = 1500-HEADER.size
IDLE = 0xffffffff
WINDOW = 16


class Endpoint:
    def __init__(self, direction, data):
        if direction not in (b'D', b'U') or len(data) > IDLE:
            raise ValueError('invalid direction or transfer size')
        self.direction, self.data = direction, data
        self.count = max(1, (len(data)+CHUNK-1)//CHUNK)
        self.base = self.next_tx = 0
        self.pending = {}  # sequence -> (last launch, attempts at this rate)
        self.total = None
        self.next_rx = 0
        self.buffer = {}
        self.received = bytearray()
        self.repeats = self.duplicates = 0

    @property
    def done(self):
        return self.base == self.count

    def exhausted(self, tick, limit):
        return any(tick-last >= 2 and tries >= limit for last, tries in self.pending.values())

    def retrained(self):
        # Keep received bytes and ACKs. Only the retransmission budget resets.
        self.pending = {seq: (-2, 0) for seq in self.pending}

    def launch(self, tick, slots):
        bitmap = sum(1 << (seq-self.next_rx) for seq in self.buffer)
        due = sorted(seq for seq, (last, _) in self.pending.items() if tick-last >= 2)
        frames = []
        for i in range(slots):
            if i < len(due):
                seq = due[i]
                self.repeats += 1
            elif self.next_tx < min(self.count, self.base+WINDOW):
                seq = self.next_tx
                self.next_tx += 1
            else:
                seq = IDLE
            chunk = b''
            if seq != IDLE:
                tries = self.pending.get(seq, (0, 0))[1]
                self.pending[seq] = tick, tries+1
                chunk = self.data[seq*CHUNK:(seq+1)*CHUNK]
            frames.append(HEADER.pack(self.direction, len(self.data), seq, self.next_rx, bitmap)+chunk)
        return frames

    def accept(self, pdu):
        """Process one CRC-checked PDU. Invalid reports cannot retire unsent bytes."""
        if len(pdu) < HEADER.size:
            return False
        tag, total, seq, base, bitmap = HEADER.unpack_from(pdu)
        if tag != (b'U' if self.direction == b'D' else b'D'):
            return False
        if self.total is not None and self.total != total:
            return False
        if base > self.next_tx or base+bitmap.bit_length() > self.next_tx or bitmap & 1:
            return False
        chunk = pdu[HEADER.size:]
        if seq == IDLE:
            if chunk:
                return False
        elif (seq >= max(1, (total+CHUNK-1)//CHUNK) or seq >= self.next_rx+WINDOW or
              len(chunk) != min(CHUNK, total-seq*CHUNK)):
            return False
        self.total = total
        for i in list(self.pending):
            if i < base or (i-base < WINDOW and bitmap & (1 << (i-base))):
                del self.pending[i]
        self.base = max(self.base, base)
        if seq != IDLE:
            if seq < self.next_rx or seq in self.buffer:
                self.duplicates += 1
            else:
                self.buffer[seq] = chunk
                while self.next_rx in self.buffer:
                    self.received.extend(self.buffer.pop(self.next_rx))
                    self.next_rx += 1
        return True
