"""G.994.1 VDSL2-only C:A subset for the 17a, 998ADE17 bench."""
from dataclasses import dataclass
from itertools import groupby

from ghs_negotiation import Message, decode_modes
import phy

# Table 11.0.4 (2021): octet five, bit six, with the level-one terminator.
VDSL2 = bytes.fromhex("00000000a0")
PROFILES = ("8a", "8b", "8c", "8d", "12a", "12b", "17a", "30a", "35b")
ACK1 = bytes([0x10, 1])
ACK2 = bytes([0x11, 1])


def request():
    """CLR: 17a, upstream IDFT 8192, mandatory CE only, Annex B US0
    mask A available except for 12b/17a. No vendor extensions.
    """
    return (bytes([Message.CLR, 1]) + bytes(8) + bytes.fromhex("808084") +
            VDSL2 + bytes.fromhex("401142 0041 4d 01c0"))


def selection():
    """MS: 17a, mandatory CE, Annex B with US0 disabled."""
    return bytes.fromhex("0001808080") + VDSL2 + bytes.fromhex("400142 0041 00c0")


def ranges(tones):
    """Contiguous inclusive band endpoints."""
    bands = []
    for _, rows in groupby(enumerate(tones), lambda p: p[1] - p[0]):
        group = [tone for _, tone in rows]
        bands.append((group[0], group[-1]))
    return tuple(bands)


def _bands(field):
    # Each six-octet group carries the end index followed by the start.
    if len(field) not in (6, 12, 18, 24):
        raise ValueError("missing or incomplete VDSL2 band table")
    indices = [(a << 12) | (b << 6) | c
               for a, b, c in zip(field[::3], field[1::3], field[2::3])]
    bands = tuple(zip(indices[1::2], indices[::2]))
    previous = -1
    for start, end in bands:
        if not previous < start <= end <= 8191:
            raise ValueError("invalid VDSL2 band limits")
        previous = end
    return bands


@dataclass(frozen=True)
class Capabilities:
    profiles: tuple
    idft: int
    upstream: tuple
    downstream: tuple
    us0_b: tuple


def decode(segment):
    """Read one complete VDSL2 offer/selection, including any vendor tail."""
    message, _ = decode_modes(segment)  # validate outer delimiters and NS lengths
    pos = 5 if message == Message.MS else 13
    if segment[pos:pos+5] != VDSL2:
        raise ValueError("expected only G.993.2")
    pos += 5

    def field(last=False):
        nonlocal pos
        values = []
        while pos < len(segment):
            b = segment[pos]
            pos += 1
            values.append(b & 63)
            if b & 128 and not b & 64:
                raise ValueError("premature Par(2) delimiter")
            if b & 64:
                if bool(b & 128) != last:
                    raise ValueError("incorrect final NPar(3) delimiter")
                return tuple(values)
        raise ValueError("unterminated VDSL2 parameter")

    if any(field()):
        raise ValueError("unsupported VDSL2 NPar(2) options")
    flags = field()
    keys = [6*i+j for i, b in enumerate(flags) for j in range(6) if b & (1 << j)]
    fields = {key: field(key == keys[-1]) for key in keys}
    if message == Message.CL and set(fields) != {0, 1, 2, 4, 7}:
        raise ValueError("unsupported CL parameter set for the 998ADE17 bench")
    if not fields.get(0) or len(fields[0]) > 2:
        raise ValueError("missing or extended profile block")
    bits = sum(value << (6*i) for i, value in enumerate(fields[0]))
    profiles = tuple(p for i, p in enumerate(PROFILES) if bits & (1 << i))
    if not profiles or bits >> len(PROFILES) or (message == Message.MS and len(profiles) != 1):
        raise ValueError("invalid profile selection")
    size = fields.get(4, ())
    if size and (len(size) != 1 or not 6 <= size[0] <= 13):
        raise ValueError("unsupported initial IDFT size")
    return Capabilities(profiles, 1 << size[0] if size else 0,
                        _bands(fields[1]) if 1 in fields else (),
                        _bands(fields[2]) if 2 in fields else (), fields.get(7, ()))


def agree(cl):
    """Fail closed unless all advertised fields match this bench profile."""
    if cl[0:1] != bytes([Message.CL]):
        raise ValueError("expected CL")
    offer = decode(cl)
    p = phy.g993_2("17a", "998ADE17", us0=False)
    if ("17a" not in offer.profiles or offer.idft != p.size or
            offer.upstream != ranges(p.upstream) or offer.downstream != ranges(p.downstream)
            or offer.us0_b not in ((1,), (1, 0))):
        raise ValueError("incompatible VDSL2 offer")
    return p
