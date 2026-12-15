"""Native 2230 slot-1 G.hs framing, FCS and TX phase encoding."""
from struct import pack

# Matched against the named ITeX HsCrc classes by CRC calls, field accesses
# and the TX/RX streaming control flow. Scoped to NativeHandshake's image hash.
CRC_CTOR = 0x201AC
TX_SET_SEGMENT = 0x20200
TX_LENGTH = 0x20250
TX_NEXT_WORD = 0x20318
RX_CHECK = 0x20480
RX_NEXT_BYTE = 0x20530
TX_DPSK_WORD = 0x23BA4

CRC_BSS_PAGE = 0x7C000
# Frame alignment still belongs to the bench. Keep all native trailing flags,
# including the optional padding flag from the 16-bit transmit FIFO.
PREAMBLE = b"~~~"


class NativeFraming:
    def __init__(self, native):
        self.native = native
        self.cpu = native.cpu
        self.cpu.mem_map(CRC_BSS_PAGE, 0x2000)
        # The image enables the one-time initialization itself. Its constructor
        # fills the reflected CRC table in BSS; don't precompute it in Python.
        self.tx = native._alloc(0x40)
        native._call(CRC_CTOR, self.tx)
        self.tx_segment, self.tx_data = self._segment()
        self.rx_segment, self.rx_data = self._segment()
        self.rx = native._alloc(0x40)
        self.soc = native._alloc(0xE8)

    def _segment(self):
        n = self.native
        segment, data = n._alloc(16), n._alloc(0x100)
        n._w32(segment + 4, data)
        return segment, data

    def encode(self, payload):
        if not 2 <= len(payload) <= 64:
            raise ValueError("Nokia G.hs segment must have 2–64 octets")
        n = self.native
        self.cpu.mem_write(self.tx_data, bytes([len(payload)]) + payload)
        n._call(TX_SET_SEGMENT, self.tx, self.tx_segment)
        padded_length = n._call(TX_LENGTH, self.tx)
        if padded_length % 2 or not 4 <= padded_length <= 132:
            raise RuntimeError("unexpected Nokia transmit word count")
        words = [pack("<H", n._call(TX_NEXT_WORD, self.tx) & 0xFFFF)
                 for _ in range(padded_length // 2 + 1)]
        if words[-1] != b"~~":
            raise RuntimeError("Nokia did not emit its terminal flag word")
        return PREAMBLE + b"".join(words)

    def phase_octet(self, octet, starting_phase):
        """Return eight native differential phase bits, low bit first.

        The guest processes a 16-bit FIFO word. The high byte is zero here,
        so those eight unused symbols leave the phase unchanged.
        """
        # The converter complements the whole phase word on each input one.
        self.cpu.mem_write(self.soc + 0x2C, b"\xff\xff" if starting_phase else b"\0\0")
        return self.native._call(TX_DPSK_WORD, self.soc, octet) & 0xFF

    def decode(self, wire):
        if not wire.startswith(PREAMBLE) or not wire.endswith(b"~~"):
            raise ValueError("missing Nokia G.hs frame flags")
        body = wire[3:-2].rstrip(b"~")
        if not 4 <= len(body) <= 132 or b"~" in body:
            raise ValueError("not one complete Nokia G.hs frame")
        n = self.native
        # RX SoC initialization as observed at 0x24a32–0x24a4e: streaming
        # state 1, byte and tail counters zero, CRC sentinel 0xdead.
        self.cpu.mem_write(self.rx, bytes(0x40))
        n._w32(self.rx + 4, self.rx_segment)
        n._w32(self.rx + 8, 1)
        self.cpu.mem_write(self.rx + 0x14, b"\xad\xde")
        for octet in body:
            n._call(RX_NEXT_BYTE, self.rx, octet)
        # A closing flag ends the frame outside HsCrcRx. Do not treat a
        # dangling escape as a successful frame even if the partial CRC fits.
        if n._r32(self.rx + 8) != 1 or not n._call(RX_CHECK, self.rx):
            raise ValueError("Nokia rejected frame CRC or length")
        length = self.cpu.mem_read(self.rx_data, 1)[0]
        return bytes(self.cpu.mem_read(self.rx_data + 1, length))
