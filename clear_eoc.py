"""Clear EOC data link (G.992.1 §9.1, G.997.1 §§6.1, 6.3 and 6.4.1).

G.992.1 carries the clear EOC as autonomous EOC data messages (9.2.3.4),
one byte each, in either direction and between any other EOC messages.
G.997.1 §6.3 puts an HDLC-like data link on that byte stream:

    7E | FF | 03 | information (at most 510 bytes) | FCS (2) | 7E

- FCS: the ISO/IEC 13239 16-bit CRC, preset FFFF, complemented, LSB first;
  computed over address, control and information (6.3.4).
- Octet transparency: 7E and 7D in the frame become 7D, byte ^ 20 (6.3.3).
- Invalid frames are discarded: fewer than 4 octets between flags, an
  escape followed by a flag (abort), or an escape sequence other than
  7D 5E / 7D 5D (6.3.5).
- Inter-frame time fill is extra flags; inter-octet fill is not
  supported (6.3.7).

SNMP messages travel one per frame after the protocol ID 814C (6.4.1),
with at most 508 bytes of message.
"""
from ghs import fcs

FLAG, ESCAPE = 0x7E, 0x7D
ADDRESS, CONTROL = 0xFF, 0x03
MAX_INFORMATION = 510
SNMP_ID = b"\x81\x4c"
MAX_SNMP = 508


def frame(information):
    """One OAM frame with its opening and closing flags."""
    if len(information) > MAX_INFORMATION:
        raise ValueError("information field longer than 510 bytes")
    return stuffed(bytes([ADDRESS, CONTROL]) + bytes(information))


def stuffed(body):
    """Flags, FCS and octet transparency around address, control and data."""
    body = bytes(body) + fcs(body).to_bytes(2, "little")
    out = bytearray([FLAG])
    for b in body:
        if b in (FLAG, ESCAPE):
            out += bytes([ESCAPE, b ^ 0x20])
        else:
            out.append(b)
    out.append(FLAG)
    return bytes(out)


def snmp(message):
    """6.4.1: an SNMP message behind the 814C protocol ID."""
    if len(message) > MAX_SNMP:
        raise ValueError("SNMP message longer than 508 bytes")
    return SNMP_ID + bytes(message)


class Receiver:
    """Byte-by-byte frame delineation, transparency and FCS check."""

    def __init__(self):
        self.frames = []            # Information fields of valid frames.
        self.counts = {"valid": 0, "fcs": 0, "short": 0, "abort": 0, "escape": 0,
                       "header": 0}
        self._body = None           # None: hunting for an opening flag.
        self._escaped = False
        self._bad = None

    def push(self, data):
        for b in data:
            self._byte(b)
        return self

    def _byte(self, b):
        if b == FLAG:
            if self._body is not None:
                self._close()
            self._body, self._escaped, self._bad = bytearray(), False, None
            return
        if self._body is None:
            return                  # Outside a frame: wait for a flag.
        if self._escaped:
            self._escaped = False
            if b not in (0x5E, 0x5D):
                self._bad = self._bad or "escape"
            self._body.append(b ^ 0x20)
        elif b == ESCAPE:
            self._escaped = True
        else:
            self._body.append(b)

    def _close(self):
        body = self._body
        if not body and not self._escaped:
            return                  # Back-to-back flags: time fill.
        if self._escaped:
            reason = "abort"        # 7D 7E aborts the frame.
        elif self._bad:
            reason = self._bad
        elif len(body) < 4:
            reason = "short"
        elif fcs(body[:-2]) != int.from_bytes(body[-2:], "little"):
            reason = "fcs"
        elif not self.header_ok(body[0], body[1]):
            reason = "header"
        else:
            self.accept(bytes(body[:-2]))
            reason = "valid"
        self.counts[reason] += 1

    def header_ok(self, address, control):
        return address == ADDRESS and control == CONTROL

    def accept(self, body):
        """A valid frame's address, control and information octets."""
        self.frames.append(body[2:])


class Link:
    """One ATU's end of the clear EOC: frames to send as autonomous bytes and
    frames reassembled from received autonomous bytes."""

    def __init__(self, messages=()):
        self.tx = bytearray()
        for information in messages:
            self.send(information)
        self.receiver = Receiver()

    def send(self, information):
        # Each frame opens with its own flag; a run of flags between frames
        # is time fill (6.3.7), so frames may also share nothing.
        self.tx += frame(information)

    def take(self):
        """Next byte to send, or None when nothing is queued."""
        if not self.tx:
            return None
        b = self.tx[0]
        del self.tx[0]
        return b

    def received(self, data):
        self.receiver.push(data)

    @property
    def frames(self):
        return self.receiver.frames
