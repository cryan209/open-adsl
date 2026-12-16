"""Check the Nokia M11x2 firmware's own output against G.994.1 and G.992.1 Annex A.

The checks read bytes the firmware produced (G.hs octets, the four G.dmt
replies drained from its transmit FIFO, its R-REVERB1 mapper upload and its
runtime transmit coefficients) and test them against rules transcribed here
from the 1999 texts. They do not use the bench's message codecs, CRC or PRU,
so a bench decoding error cannot hide a firmware deviation.

    python -m tools.nokia.conformance "$ROM"
"""
from __future__ import annotations

from argparse import ArgumentParser
from dataclasses import dataclass
from math import ceil, log10, sqrt
from pathlib import Path

CONFORMS, DEVIATES, UNVERIFIED = "conforms", "deviates", "unverified"


@dataclass(frozen=True)
class Finding:
    clause: str
    rule: str
    verdict: str
    detail: str = ""
    level: str = "shall"   # "should" marks a recommendation, not a requirement.


def _finding(clause, rule, ok, detail="", level="shall"):
    return Finding(clause, rule, CONFORMS if ok else DEVIATES, detail, level)


# --- Bit order and CRC (G.992.1 10.6.2, 10.6.3) -----------------------------

def bits(data):
    """Each byte least significant bit first, bytes in order (10.6.2)."""
    return [(byte >> i) & 1 for byte in data for i in range(8)]


def value(message_bits):
    """m0 is the first bit transmitted and the least significant (10-6)."""
    return sum(bit << i for i, bit in enumerate(message_bits))


G_POLY = (1 << 16) | (1 << 12) | (1 << 5) | 1   # (10-4)


def crc16(message_bits):
    """c(D) = a(D) D^16 mod g(D), a0 the highest power; returns c0..c15 (10-2, 10-5)."""
    remainder = 0
    for bit in message_bits:            # Long division, one coefficient at a time.
        remainder = remainder << 1 | bit
        if remainder >> 16:
            remainder ^= G_POLY
    for _ in range(16):                 # Multiply by D^16.
        remainder <<= 1
        if remainder >> 16:
            remainder ^= G_POLY
    return [(remainder >> (15 - i)) & 1 for i in range(16)]


def _crc_ok(message, check):
    return crc16(bits(message)) == bits(check)


def _reserved(message_value, ranges):
    """Return the reserved bit positions that are set (Note 2 of each table)."""
    return [i for low, high in ranges for i in range(low, high + 1) if message_value >> i & 1]


def _field(message_value, low, width):
    return message_value >> low & ((1 << width) - 1)


# --- G.994.1 messages ---------------------------------------------------------

MESSAGE_TYPES = {0x00: "MS", 0x01: "MR", 0x02: "CL", 0x03: "CLR", 0x10: "ACK(1)",
                 0x11: "ACK(2)", 0x20: "NAK-EF", 0x21: "NAK-NR", 0x22: "NAK-NS",
                 0x23: "NAK-CD", 0x34: "REQ-MS", 0x35: "REQ-MR", 0x37: "REQ-CLR"}  # Table 5
HAS_VENDOR_ID = {"CL", "CLR"}                              # Table 12
HAS_PARAMETERS = {"CL", "CLR", "MS"}                       # 9.3.4, Table 12
NS_BIT = 1 << 6                                            # Table 8, bit 7
SILENT_PERIOD, G9971 = 1 << 2, 1 << 3                      # Table 10, bits 3 and 4
ANNEX_A = 1 << 0                                           # Table 11, bit 1
SPECTRUM = (1 << 1) | (1 << 2)                             # Table 11-b, bits 2 and 3
# Reserved code points in the tables this audit transcribes (bit masks).
RESERVED = {
    ("I", "NPar(1)"): 0x3F,                 # Table 8, bits 1-6
    ("S", "NPar(1)"): 0x70,                 # Table 10, bits 5-7
    ("S", "SPar(1)"): 0x60,                 # Table 11, bits 6-7
    ("S", "A", "NPar(2)"): 0x04,            # Table 11-a, bit 3
    ("S", "A", "SPar(2)"): 0x38,            # Table 11-b, bits 4-6
}


class GhsError(ValueError):
    pass


def _block(octets, at, delimiter):
    """Octets up to and including the first with the delimiting bit set (9.2.3)."""
    start = at
    while True:
        if at >= len(octets):
            raise GhsError(f"parameter block from octet {start} has no delimiting bit")
        if octets[at] & delimiter:
            return list(octets[start:at + 1]), at + 1
        at += 1


def _flags(block, payload_bits):
    """Set code points as (octet index, bit) pairs, delimiting bits excluded."""
    return {(i, b) for i, octet in enumerate(block) for b in range(payload_bits) if octet >> b & 1}


def _field_tree(octets, at):
    """Parse one I or S field: NPar(1), SPar(1), then a Par(2) block per SPar(1) bit."""
    npar1, at = _block(octets, at, 0x80)
    spar1, at = _block(octets, at, 0x80)
    tree = {"NPar(1)": npar1, "SPar(1)": spar1, "Par(2)": {}}
    for index, bit in sorted(_flags(spar1, 7)):
        npar2, at = _block(octets, at, 0x40)
        par2 = {"NPar(2)": npar2, "SPar(2)": [], "NPar(3)": {}}
        if not npar2[-1] & 0x80:            # Bits 7 and 8 both set: NPar(2) alone.
            par2["SPar(2)"], at = _block(octets, at, 0x40)
            for spar2 in sorted(_flags(par2["SPar(2)"], 6)):
                par2["NPar(3)"][spar2], at = _block(octets, at, 0x40)
        tree["Par(2)"][(index, bit)] = par2
    return tree, at


@dataclass(frozen=True)
class GhsMessage:
    kind: str
    revision: int
    vendor_id: bytes | None
    identification: dict | None
    standard: dict | None
    non_standard: tuple | None    # (country, provider, info) per block


def parse_ghs(octets):
    """Parse a G.994.1 message without framing or FCS (clause 9)."""
    if len(octets) < 2:
        raise GhsError("message shorter than its type and revision fields")
    kind = MESSAGE_TYPES.get(octets[0])
    if kind is None:
        raise GhsError(f"reserved message type {octets[0]:#04x}")
    at, vendor = 2, None
    if kind in HAS_VENDOR_ID:
        vendor, at = bytes(octets[2:10]), 10
        if len(vendor) != 8:
            raise GhsError("short vendor ID field")
    identification = standard = ns = None
    if kind in HAS_PARAMETERS:
        identification, at = _field_tree(octets, at)
        standard, at = _field_tree(octets, at)
        if identification["NPar(1)"][0] & NS_BIT:
            if at >= len(octets):
                raise GhsError("non-standard field bit set without an NS field")
            count, at, blocks = octets[at], at + 1, []
            for _ in range(count):
                if at >= len(octets):
                    raise GhsError("NS field ends before its declared blocks")
                length = octets[at]
                block = bytes(octets[at + 1:at + 1 + length])
                if length < 6 or len(block) != length:
                    raise GhsError("NS block shorter than country and provider codes")
                blocks.append((block[:2], block[2:6], block[6:]))
                at += 1 + length
            ns = tuple(blocks)
    if at != len(octets):
        raise GhsError(f"{len(octets) - at} octets after the last field")
    return GhsMessage(kind, octets[1], vendor, identification, standard, ns)


def _code_points(message):
    """Every set code point of the I and S fields, keyed by its tree position."""
    points = set()
    for name, tree in (("I", message.identification), ("S", message.standard)):
        points |= {(name, "NPar(1)", p) for p in _flags(tree["NPar(1)"], 7)}
        points |= {(name, "SPar(1)", p) for p in _flags(tree["SPar(1)"], 7)}
        for key, par2 in tree["Par(2)"].items():
            points |= {(name, key, "NPar(2)", p) for p in _flags(par2["NPar(2)"], 6)}
            points |= {(name, key, "SPar(2)", p) for p in _flags(par2["SPar(2)"], 6)}
            for sub, npar3 in par2["NPar(3)"].items():
                points |= {(name, key, sub, "NPar(3)", tuple(npar3))}
    return points


def _reserved_ghs(message):
    found = []
    trees = {"I": message.identification, "S": message.standard}
    for key, mask in RESERVED.items():
        tree = trees[key[0]]
        if len(key) == 2:
            octet = tree[key[1]][0]
        else:
            par2 = tree["Par(2)"].get((0, 0))      # G.992.1 Annex A (Table 11 bit 1).
            if par2 is None or not par2[key[2]]:
                continue
            octet = par2[key[2]][0]
        if octet & mask:
            found.append(f"{'/'.join(key)} {octet & mask:#04x}")
    return found


def check_ghs(trace, sender="nokia"):
    """G.994.1 checks on one session: (sender, octets) in transmission order."""
    findings, parsed = [], []
    for who, octets in trace:
        try:
            parsed.append((who, parse_ghs(octets)))
        except GhsError as error:
            if who == sender:
                findings.append(_finding("G.994.1 9", f"parse {octets.hex()}", False, str(error)))
    ours = [m for who, m in parsed if who == sender]
    theirs = [m for who, m in parsed if who != sender]
    kinds = [m.kind for m in ours]
    findings.append(_finding("G.994.1 9.3.1-9.3.2, Tables 5-6", "Message types and revision 1",
                             all(m.revision == 1 for m in ours), " ".join(kinds)))
    for message in ours:
        if message.vendor_id is not None:
            country = message.vendor_id[:2]
            findings.append(_finding(
                "G.994.1 9.3.3, Table 7 Note 1", f"{message.kind} vendor ID country code",
                country[0] == 0xFF or country[1] == 0, f"vendor ID {message.vendor_id.hex()}"
                + (" (T.35 country 0x00, provider 0: no vendor identified)"
                   if not any(message.vendor_id) else "")))
        if message.kind not in HAS_PARAMETERS:
            continue
        reserved = _reserved_ghs(message)
        findings.append(_finding("G.994.1 Tables 8-11-b", f"{message.kind} reserved code points zero",
                                 not reserved, ", ".join(reserved)))
        npar1 = message.standard["NPar(1)"][0]
        findings.append(_finding("G.994.1 Table 10 Note 3", f"{message.kind} G.997.1 bit zero",
                                 not npar1 & G9971))
        if message.kind in ("CL", "CLR"):
            findings.append(_finding("G.994.1 Table 10 Note 2", f"{message.kind} silent period bit set",
                                     bool(npar1 & SILENT_PERIOD)))
        for country, provider, info in message.non_standard or ():
            findings.append(_finding("G.994.1 9.5, Figure 11 Note 1", f"{message.kind} NS block country code",
                                     country[0] == 0xFF or country[1] == 0,
                                     f"country {country.hex()}, provider {provider!r}, {len(info)} octets"))
    clr = next((m for m in ours if m.kind == "CLR"), None)
    cl = next((m for m in theirs if m.kind == "CL"), None)
    findings.append(_finding("G.994.1 10.1, Table 13", "Transactions C then A initiated by the HSTU-R",
                             kinds[:2] == ["CLR", "ACK(1)"] and kinds[2:] == ["MS"]
                             and [m.kind for m in theirs] == ["CL", "ACK(1)"],
                             f"R {kinds}, C {[m.kind for m in theirs]}"))
    for ms in (m for m in ours if m.kind == "MS"):
        selected = _flags(ms.standard["SPar(1)"], 7)
        if clr and cl:
            extra = _code_points(ms) - (_code_points(clr) & _code_points(cl))
            findings.append(_finding("G.994.1 9.6", "MS uses only code points in both CLR and CL",
                                     not extra, ", ".join(sorted(map(str, extra)))))
            if ms.non_standard and not (clr.non_standard and cl.non_standard):
                findings.append(_finding("G.994.1 9.6", "MS NS blocks present in both CLR and CL", False))
        spectrum = [k for k, p in ms.standard["Par(2)"].items() if _flags(p["SPar(2)"], 6) & {(0, 1), (0, 2)}]
        findings.append(_finding("G.994.1 9.4", "MS carries no spectrum information", not spectrum))
        if not selected:
            # 10.1.1: with no common mode, the NS field bit and every Table 10
            # and 11 code point are binary ZERO.
            npar1_i = ms.identification["NPar(1)"][0]
            findings.append(_finding(
                "G.994.1 10.1.1", "MS without a common mode clears the NS bit and Tables 10-11",
                not npar1_i & NS_BIT and not _flags(ms.standard["NPar(1)"], 7),
                f"I NPar(1) {npar1_i:#04x}, S NPar(1) {ms.standard['NPar(1)'][0]:#04x}"))
        else:
            findings.append(_finding("G.994.1 10.1.1", "MS selects one mode", len(selected) == 1,
                                     f"S SPar(1) {ms.standard['SPar(1)'][0]:#04x}"))
    return findings


# --- G.992.1 replies ------------------------------------------------------------

PREFIX = bytes([0x55] * 4)                      # 10.6.2
RATES_RA = {0x11: 1, 0x22: 2, 0x44: 3, 0x88: 4, 0x01: "none", 0x00: "fail"}   # Table 10-17
RATES2 = {0x11: 1, 0x22: 2, 0x44: 3, 0x88: 4, 0x00: "fail"}                   # Table 10-19
G_MIN, G_MAX = 0b000001100000, 0b001010101011   # 0.19 and 1.33 in 3.9 format (10.9.14)
UNITY = 512
N_PILOT = 64                                    # A.3.4


@dataclass(frozen=True)
class PeerMessages:
    """What the simulated ATU-C sent, as the firmware received it."""
    c_rates1: bytes      # 120 option bytes of C-RATES1 (10.6.2)
    c_msg1: int          # 48-bit C-MSG1 (Table 10-6)
    c_msg_ra: int        # 48-bit C-MSG-RA (Table 10-12)
    c_rates_ra: bytes    # 120 option bytes of C-RATES-RA (10.8.3)
    c_bg: tuple          # upstream (b, g) for carriers 1..31 (10.8.13)


def peer_messages(c_messages1, c_messages_ra, c_final):
    """Split the received payloads and verify each CRC, so a wrong split cannot pass.

    C-RATES1 (prefix, 120), C-CRC1, C-MSG1 (6), C-CRC2 (10.6.2-10.6.5);
    C-RATES-RA (120), C-CRC-RA1, C-MSG-RA (6), C-CRC-RA2 (10.8.3-10.8.6);
    C-MSG2 (4), C-CRC3, C-RATES2 (1), C-CRC4, C-B&G (62), C-CRC5 (10.8.9-10.8.14).
    """
    if len(c_messages1) != 134 or len(c_messages_ra) != 130 or len(c_final) != 73:
        raise ValueError("unexpected C-MESSAGES payload lengths")
    spans = ((c_messages1, 4, 124), (c_messages1, 126, 132), (c_messages_ra, 0, 120),
             (c_messages_ra, 122, 128), (c_final, 0, 4), (c_final, 6, 7), (c_final, 9, 71))
    for payload, start, stop in spans:
        if not _crc_ok(payload[start:stop], payload[stop:stop + 2]):
            raise ValueError(f"peer message at bytes {start}-{stop} fails its CRC")
    table = c_final[9:71]
    c_bg = tuple((w & 15, w >> 4) for w in (int.from_bytes(table[i:i + 2], "little")
                                            for i in range(0, 62, 2)))
    return PeerMessages(bytes(c_messages1[4:124]), value(bits(c_messages1[126:132])),
                        value(bits(c_messages_ra[122:128])), bytes(c_messages_ra[:120]), c_bg)


def check_rates1(wire, peer):
    """R-RATES1, R-CRC1, R-MSG1, R-CRC2 (10.7.4-10.7.7), 4+44+2+6+2 bytes."""
    if len(wire) != 58:
        return [_finding("G.992.1 10.7.4-10.7.7", "R-RATES1..R-CRC2 length", False, f"{len(wire)} bytes")]
    rates, msg1 = wire[4:48], value(bits(wire[50:56]))
    expected = b"".join(peer.c_rates1[30 * j + 7:30 * j + 10] + peer.c_rates1[30 * j + 17:30 * j + 20]
                        + peer.c_rates1[30 * j + 25:30 * j + 30] for j in range(4))
    reserved = _reserved(msg1, ((18, 47), (5, 8)))
    nupmax = _field(msg1, 0, 4)
    return [
        _finding("G.992.1 10.6.2, 10.7.4", "R-RATES1 prefix", wire[:4] == PREFIX, wire[:4].hex()),
        _finding("G.992.1 10.7.4", "R-RATES1 copies the C-RATES1 upstream fields", rates == expected),
        _finding("G.992.1 10.7.4", "R-RATES1 FS(LS2) fields zero",
                 all(rates[11 * j + 10] == 0 for j in range(4))),
        _finding("G.992.1 10.7.5", "R-CRC1", _crc_ok(rates, wire[48:50])),
        _finding("G.992.1 10.7.7", "R-CRC2", _crc_ok(wire[50:56], wire[56:58])),
        _finding("G.992.1 Table 10-9 Note 2", "R-MSG1 reserved bits zero", not reserved,
                 f"set: {reserved}" if reserved else ""),
        _finding("G.992.1 10.7.6.5, Table 10-9", "R-MSG1 bit 4 zero (NTR by the text, reserved by the table)",
                 not msg1 >> 4 & 1),
        _finding("G.992.1 10.7.6.3", "R-MSG1 m15 = 1", bool(msg1 >> 15 & 1)),
        _finding("G.992.1 8.8, 10.7.6.6", "Nupmax within 8-15", 8 <= nupmax <= 15, f"Nupmax {nupmax}"),
    ]


def check_rate_ra(wire, peer, r_trellis):
    """R-MSG-RA, R-CRC-RA1, R-RATES-RA, R-CRC-RA2 (10.9.2-10.9.5), 10+2+1+2 bytes."""
    if len(wire) != 15:
        return [_finding("G.992.1 10.9.2-10.9.5", "R-MSG-RA..R-CRC-RA2 length", False, f"{len(wire)} bytes")]
    m = value(bits(wire[:10]))
    r, k, loaded = _field(m, 49, 7), _field(m, 40, 9), _field(m, 32, 8)
    gain, margin, bmax = _field(m, 21, 4), _field(m, 16, 5), _field(m, 0, 12)
    reserved = _reserved(m, ((56, 79), (14, 15)))
    selection = RATES_RA.get(wire[12])
    trellis = r_trellis and bool(peer.c_msg1 >> 17 & 1)
    # 10.9.2.8: single latency, S <= 1 (S = 1 or 1/2).
    budgets = [8 * (k + r * s) + (ceil(loaded / 2) + 4 if trellis else 0) for s in (1, 2)]
    required = _field(peer.c_msg1, 44, 4)
    findings = [
        _finding("G.992.1 10.9.3", "R-CRC-RA1", _crc_ok(wire[:10], wire[10:12])),
        _finding("G.992.1 10.9.5", "R-CRC-RA2", _crc_ok(wire[12:13], wire[13:15])),
        _finding("G.992.1 Table 10-15 Note 2", "R-MSG-RA reserved bits zero", not reserved,
                 f"set: {reserved}" if reserved else ""),
        _finding("G.992.1 Table 10-17", "R-RATES-RA pattern defined", selection is not None,
                 f"{wire[12]:08b} = {selection}"),
        _finding("G.992.1 10.9.2.8", "Bmax = 8(K + R/S) [+ roundup(ncloaded/2) + 4 with trellis]",
                 bmax in budgets, f"Bmax {bmax}; K {k}, R {r}, ncloaded {loaded}, trellis {trellis} "
                 f"give {' or '.join(map(str, sorted(set(budgets))))}; coding gain {gain / 2} dB"),
    ]
    if selection == "none":
        findings.append(_finding(
            "G.992.1 10.9.2.6", "Margin 0, or 0-3 dB above the requested margin, with no option selected",
            margin == 0 or required <= margin <= required + 3, f"margin {margin} dB, requested {required} dB"))
    return findings


def check_rate2(wire, peer):
    """R-MSG2, R-CRC3, R-RATES2, R-CRC4 (10.9.8-10.9.11), 4+2+1+2 bytes."""
    if len(wire) != 9:
        return [_finding("G.992.1 10.9.8-10.9.11", "R-MSG2..R-CRC4 length", False, f"{len(wire)} bytes")]
    m = value(bits(wire[:4]))
    reserved = _reserved(m, ((21, 24), (12, 15)))
    selection = RATES2.get(wire[6])
    margin, required = _field(m, 16, 5), _field(peer.c_msg_ra, 44, 4)
    option = selection if isinstance(selection, int) else None
    # An offered option lists downstream payload bytes: BF or BI, AS0..LS2 (10.6.2).
    offered = option and any(peer.c_rates_ra[30 * (option - 1) + i] for i in (*range(7), *range(10, 17)))
    return [
        _finding("G.992.1 10.9.9", "R-CRC3", _crc_ok(wire[:4], wire[4:6])),
        _finding("G.992.1 10.9.11", "R-CRC4", _crc_ok(wire[6:7], wire[7:9])),
        _finding("G.992.1 Table 10-18 Note 2", "R-MSG2 reserved bits zero", not reserved,
                 f"set: {reserved}" if reserved else ""),
        _finding("G.992.1 Table 10-19", "R-RATES2 pattern defined", selection is not None,
                 f"{wire[6]:08b} = {selection}"),
        _finding("G.992.1 10.9.10", "R-RATES2 selects an option C-RATES-RA offered", bool(offered),
                 f"option {selection}"),
        _finding("G.992.1 10.9.8.2", "Selected option's margin meets C-MSG-RA", margin >= required,
                 f"margin {margin} dB, requested {required} dB"),
    ]


def gsync_code(table):
    """A.1.2.3.4: gsync^2 is the mean gi^2 over carriers with bi > 0, as a 3.9 code."""
    loaded = [g / UNITY for b, g in table if b]
    return UNITY * sqrt(sum(g * g for g in loaded) / len(loaded))


def check_bits_gains(wire, peer, bmax=None):
    """R-B&G and R-CRC5 (10.9.14, 10.9.15) with 7.8-7.10 and A.1.2.3.4."""
    if len(wire) != 512:
        return [_finding("G.992.1 10.9.14", "R-B&G length", False, f"{len(wire)} bytes")]
    table = [(w & 15, w >> 4) for w in (int.from_bytes(wire[i:i + 2], "little") for i in range(0, 510, 2))]
    ndownmax = _field(peer.c_msg1, 0, 4)
    bad_bits = [i for i, (b, _) in enumerate(table, 1) if b == 1 or b > ndownmax]
    bad_gain = [i for i, (b, g) in enumerate(table, 1) if (b or g) and not G_MIN <= g <= G_MAX]
    loaded = [(i, g) for i, (b, g) in enumerate(table, 1) if b]
    pilot_b, pilot_g = table[N_PILOT - 1]
    gsync = gsync_code(table)
    delta = 20 * log10(pilot_g / gsync) if pilot_g else float("-inf")
    spread = [i for i, g in loaded if abs(20 * log10(g / gsync)) > 2.5]
    total = sum(b for b, _ in table)
    findings = [
        _finding("G.992.1 10.9.15", "R-CRC5", _crc_ok(wire[:510], wire[510:])),
        _finding("G.992.1 7.8, 7.9, 10.9.14", "bi is 0 or 2..Ndownmax",
                 not bad_bits, f"Ndownmax {ndownmax}" + (f"; carriers {bad_bits}" if bad_bits else "")),
        _finding("G.992.1 7.10, 10.9.14", "gi is 0 or in 0.19-1.33", not bad_gain,
                 f"carriers {bad_gain}" if bad_gain else f"{len(loaded)} loaded carriers"),
        _finding("G.992.1 7.11.1.2, 10.9.14", "Pilot b64 = 0", pilot_b == 0, f"b64 {pilot_b}"),
        _finding("G.992.1 10.9.14, A.1.2.3.4", "Pilot g64 = gsync (RMS of loaded gi)",
                 pilot_g == round(gsync), f"g64 {pilot_g}, gsync {gsync:.2f} ({delta:+.3f} dB)"),
        _finding("G.992.1 A.1.2.3.4", "Loaded gi within 2.5 dB of gsync", not spread,
                 f"carriers {spread}" if spread else "", level="should"),
    ]
    if bmax is not None:
        findings.append(_finding("G.992.1 10.9.8.3", "Sum of bi within R-MSG2 Bmax", total <= bmax,
                                 f"{total} of {bmax} bits"))
    return findings


def pru():
    """(A-5), (A-6): d1..d64 with d64 = d1."""
    d = [1] * 6
    for n in range(7, 65):
        d.append(d[n - 6] ^ d[n - 7])        # d_n = d_(n-5) xor d_(n-6), 1-based.
    return d


def qam4(pair):
    """Table 7-13: (d_2i+1, d_2i+2) -> signs of (X, Y)."""
    return complex(1 - 2 * pair[0], 1 - 2 * pair[1])


def check_reverb(firmware_pru, bins):
    """R-REVERB1 data and band (10.5.2, A.3.5, A.2.4.3.1)."""
    d = pru()
    mismatched = [i for i, point in bins.items() if point != qam4(d[2 * i:2 * i + 2])]
    tones = sorted(bins)
    return [
        _finding("G.992.1 A.2.2, A.3.5", "Firmware PRU equals (A-5)/(A-6)",
                 list(firmware_pru) == d[:63], f"{len(firmware_pru)} bits"),
        _finding("G.992.1 A.3.5, Table 7-13", "R-REVERB1 4-QAM points follow the PRU",
                 not mismatched, f"tones {mismatched}" if mismatched else f"{len(bins)} tones"),
        _finding("G.992.1 A.3.5", "No gain scaling in R-REVERB1",
                 all(abs(p.real) == abs(p.imag) == 1 for p in bins.values())),
        _finding("G.992.1 A.2.4.3.1", "R-REVERB1 sends every carrier from its first to 31",
                 tones == list(range(tones[0], 32)), f"carriers {tones[0]}-{tones[-1]}; the bench "
                 "supplies the first carrier"),
    ]


def check_upstream_runtime(peer, coefficients):
    """C-B&G carriers against what the firmware programs for SHOWTIME (10.8.13, A.2.4.3.3)."""
    loaded = {i for i, (b, _) in enumerate(peer.c_bg, 1) if b}
    programmed = {i for i, c in enumerate(coefficients) if c}
    return [_finding("G.992.1 10.8.13", "Every C-B&G carrier with bits gets a transmit coefficient",
                     loaded <= programmed, f"loaded {min(loaded)}-{max(loaded)}, "
                     f"programmed {min(programmed)}-{max(programmed)}")]


WIDE_RULE = "C-B&G bits on every trained carrier are transmitted"


def map_rows(words):
    """(carrier, bits) QAM rows of a runtime mapper upload, as 0x12298 writes them."""
    return [(w & 255, w >> 10) for w in words if 2 <= w >> 10 <= 15]


def check_wide_upstream(trained, negotiated, programmed=(), rejected=None):
    """10.8.13 when the peer may load every carrier R-REVERB1 trained.

    `negotiated` is the accepted C-B&G as (carrier, bits), `programmed` the
    rows the firmware's runtime TX mapper wrote, and `rejected` the reason
    if the firmware refused C-B&G instead.
    """
    clause = "G.992.1 10.8.13, A.2.4.3.1"
    if rejected is not None:
        return [_finding(clause, WIDE_RULE, False, f"firmware rejected C-B&G: {rejected}")]
    loaded = {k: b for k, b in negotiated if b}
    sent = {k: b for k, b in programmed if b}
    missing = sorted(k for k, b in loaded.items() if sent.get(k) != b)
    if missing:
        carried = sum(b for k, b in loaded.items() if sent.get(k) == b)
        return [_finding(clause, WIDE_RULE, False,
                         f"C-B&G loads {', '.join(f'{k} ({loaded[k]} bits)' for k in missing)}; "
                         f"the firmware accepted it but maps only {min(sent)}-{max(sent)}: "
                         f"{carried} of {sum(loaded.values())} bits per symbol")]
    if max(loaded) < max(trained):
        return [Finding(clause, WIDE_RULE, UNVERIFIED,
                        f"the peer loaded only {min(loaded)}-{max(loaded)} of {min(trained)}-{max(trained)}")]
    return [_finding(clause, WIDE_RULE, True, f"carriers {min(loaded)}-{max(loaded)} mapped as negotiated")]


# --- Run ---------------------------------------------------------------------

def audit_pilot(pilot):
    """All G.dmt checks from one native-dispatch run's detector object."""
    peer = peer_messages(pilot.messages.checks[-1].payload, pilot.medley.adaptive_payload,
                         pilot.final_messages.checks[-1].payload)
    rate1 = pilot.rate1_replies[0][0]
    r_trellis = bool(value(bits(rate1[50:56])) >> 17 & 1)
    rate2 = pilot.rate2_replies[0][0]
    reply = next(p.reply for p in pilot.bigi.probes.values() if p.reply)
    findings = check_rates1(rate1, peer)
    findings += check_rate_ra(pilot.rate_ra_replies[0][0], peer, r_trellis)
    findings += check_rate2(rate2, peer)
    findings += check_bits_gains(reply.wire, peer, _field(value(bits(rate2[:4])), 0, 12))
    findings += check_reverb(pilot.reverb.pru, pilot.reverb.bins)
    findings += check_upstream_runtime(peer, pilot.supervisor.gains.values)
    return findings


def probe_wide_upstream(image, trained, **line):
    """Rerun dispatch with the peer free to load every carrier the firmware trained."""
    from gdmt_messages import MessageError

    from .training import run
    from .training_showtime import MapMismatch

    try:
        result, pilot = run(image, native_dispatch=True, allow_nokia_pilot=True,
                            mask_upstream=False, **line)
    except MapMismatch as mismatch:
        if mismatch.direction != "tx":
            raise
        return check_wide_upstream(trained, mismatch.negotiated, mismatch.programmed)
    except MessageError as error:
        return check_wide_upstream(trained, (), rejected=str(error))
    if not result.showtime:
        return check_wide_upstream(trained, (), rejected=result.remote_reason or result.central_reason)
    negotiated = [(k, e.bits) for k, e in enumerate(result.up_table[0], 1)]
    return check_wide_upstream(trained, negotiated, map_rows(pilot.supervisor.maps["tx"]))


def audit(image, **line):
    """Run G.hs variants and one native-dispatch training, then check everything."""
    import ghs_negotiation as g

    from .ghs import Configuration, transaction
    from .training import run

    findings = []
    result, pilot = run(image, native_dispatch=True, allow_nokia_pilot=True, **line)
    findings += check_ghs(pilot.handshake[0].negotiation.octets)
    nsif, _, _ = transaction(image, config=Configuration(tx_nsif=True))
    findings += [f for f in check_ghs(nsif) if "NS" in f.rule]
    a = g.AnnexA
    empty, _, _ = transaction(image, a.R_ACK1 | a.R_ACK2 | a.STM)
    findings += [f for f in check_ghs(empty) if f.clause == "G.994.1 10.1.1"]
    findings += audit_pilot(pilot)
    findings += probe_wide_upstream(image, pilot.reverb.bins, **line)
    return findings, result


def main():
    from .ghs import late_slot1

    parser = ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("rom", type=Path, help="Gx1x2230 ZIMG (R02-R04)")
    args = parser.parse_args()
    findings, result = audit(late_slot1(args.rom.read_bytes()), noise=0.0002)
    print(f"Link: {result.rates.get('down_kbps')}/{result.rates.get('up_kbps')} kbps")
    for f in findings:
        mark = f.verdict.upper() + (" (should)" if f.level == "should" else "")
        print(f"{mark:18} {f.clause:34} {f.rule}" + (f" - {f.detail}" if f.detail else ""))


if __name__ == "__main__":
    main()
