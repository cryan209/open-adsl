"""ATM maintenance (OAM) cells of ITU-T I.610, the ones the AR7's ATM unit handles.

A flow is F5 (one virtual circuit, marked in the cell's PTI) or F4 (a whole
virtual path, on VCI 3 and 4), and covers one segment or runs end to end.
"""
import atm

LOOPBACK, AIS, RDI = 0x18, 0x10, 0x11       # OAM type and function type.
EVERYONE = b"\xff" * 16                     # A loopback location ID that every station answers.
FILL = b"\x6a"
PTI = {True: 5, False: 4}                   # Of an F5 cell, by "end to end".
VCI = {True: 4, False: 3}                   # Of an F4 cell.


def crc10(data):
    """CRC-10 of x^10 + x^9 + x^5 + x^4 + x + 1, most significant bit first."""
    crc = 0
    for byte in data:
        crc ^= byte << 2
        for _ in range(8):
            crc = (crc << 1 ^ (0x633 if crc & 0x200 else 0)) & 0x3FF
    return crc


def payload(kind, body=b""):
    """The 48 bytes of a cell, filled up and with their CRC."""
    data = bytes((kind,)) + body.ljust(45, FILL)
    crc = crc10(data)
    for _ in range(6):                      # Six reserved bits precede it.
        crc = (crc << 1 ^ (0x633 if crc & 0x200 else 0)) & 0x3FF
    return data + crc.to_bytes(2, "big")


def loopback(asking, tag, location, source):
    return payload(LOOPBACK, bytes((asking,)) + tag.to_bytes(4, "big") + location + source)


def valid(data):
    return crc10(data) == 0


def parts(data):
    """(asking, tag, location, source) of a loopback cell."""
    return bool(data[1] & 1), int.from_bytes(data[2:6], "big"), data[6:22], data[22:38]


def flow(word):
    """(F4, end to end) of a cell from its header's first 32 bits, or None for a user cell."""
    vci, pti = word >> 4 & 0xFFFF, word >> 1 & 7
    if vci in (3, 4):
        return True, vci == 4
    return (False, pti == 5) if pti in (4, 5) else None


def header(vpi, vci, path, whole):
    """The 5-byte header for a flow: `path` for F4, `whole` for end to end."""
    return atm.header(vpi, VCI[whole]) if path else atm.header(vpi, vci, pti=PTI[whole])
