"""AAL5 CPCS segmentation and reassembly on one ATM virtual circuit.

The bench carries opaque packets without adding a network encapsulation.
See RFC 2684 section 4 for the Common Part format.
"""
import atm
import dmt

PAYLOAD = atm.CELL - atm.HEADER
MAX_PACKET = 65535
TRAILER = 8
MAX_PDU = ((MAX_PACKET + TRAILER + PAYLOAD - 1) // PAYLOAD) * PAYLOAD


def crc32(data):
    """MSB-first CRC-32 with initial and final complements."""
    lib = dmt.native()
    if lib is not None:
        packed = bytes(data)
        return lib.oa_aal5_crc32(len(packed), packed)
    crc = 0xffffffff
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) & 0xffffffff) ^ (0x04c11db7 if crc & 0x80000000 else 0)
    return crc ^ 0xffffffff


def validate(packet):
    if not isinstance(packet, bytes) or not 1 <= len(packet) <= MAX_PACKET:
        raise ValueError("AAL5 packet must be 1 to 65535 bytes (zero length signals abort)")


def segment(packet, vci, vpi=0):
    """Yield (UNI header, payload) pairs for CellSource.submit."""
    validate(packet)
    pad = -(len(packet) + TRAILER) % PAYLOAD
    body = packet + bytes(pad + 2) + len(packet).to_bytes(2, "big")
    pdu = body + crc32(body).to_bytes(4, "big")
    for i in range(0, len(pdu), PAYLOAD):
        end = i + PAYLOAD
        yield atm.header(vpi, vci, pti=int(end == len(pdu))), pdu[i:end]


class Reassembler:
    """Consume delineated, descrambled cells. Return a packet only at a valid end."""

    def __init__(self, vci, vpi=0):
        self.address = int.from_bytes(atm.header(vpi, vci)[:4], "big") >> 4
        self.pending = bytearray()
        self.discarding = False
        self.errors = 0

    def push(self, cell):
        if len(cell) != atm.CELL:
            raise ValueError("expected a complete ATM cell")
        word = int.from_bytes(cell[:4], "big")
        # Ignore GFC, CLP and congestion indication. PTI 4..7 are non-user cells.
        if (word >> 4) & 0xffffff != self.address or word & 8 or atm.is_idle(cell):
            return None
        if len(self.pending) == MAX_PDU:
            self.pending.clear()
            self.discarding = True
            self.errors += 1
        if not self.discarding:
            self.pending.extend(cell[atm.HEADER:])
        if not word & 2:
            return None
        if self.discarding:
            self.discarding = False
            return None
        pdu, self.pending = self.pending, bytearray()
        size = int.from_bytes(pdu[-6:-4], "big")
        pad = len(pdu) - size - TRAILER
        if (not size or pdu[-7] or not 0 <= pad < PAYLOAD
                or crc32(pdu[:-4]) != int.from_bytes(pdu[-4:], "big")):
            self.errors += 1
            return None
        return bytes(pdu[:size])
