"""Single-frame G.hs transactions C and A for G.992.1 Annexes A, B and C."""
from enum import IntEnum, IntFlag


class Message(IntEnum):
    MS = 0x00
    CL = 0x02
    CLR = 0x03
    ACK = 0x10

    @property
    def label(self):
        return "ACK(1)" if self is Message.ACK else self.name


class AnnexA(IntFlag):
    R_ACK1 = 0x01
    R_ACK2 = 0x02
    STM = 0x08
    ATM = 0x10
    EOC_CLEAR = 0x20    # G.997.1 clear EOC OAM (G.994.1 Table 11-a, G.992.1 Table 10-1).


# G.994.1 Cor.1 Tables 11-3/11-5 reuse bit 3 for different purposes.
ANNEX_OPTION = AnnexA(4)  # B: upstream tones 1..32 permitted. C: FEXT-only.
SPAR = {"A": 0x81, "B": 0x82, "C": 0x84}
TRAINING = AnnexA.R_ACK1 | AnnexA.R_ACK2
TRANSPORT = AnnexA.STM | AnnexA.ATM
DEFAULT_CAPABILITIES = TRAINING | AnnexA.ATM
MODE_NAME = "G.dmt Annex A"
VENDOR_ID = bytes(8)  # Bench placeholder for CL and CLR.
EMPTY_PARAMETERS = b"\x80\x80"


MODES = "ABC"           # G.992.1 annexes in SPar(1) bit order (Table 11).


def _block(message, annex, options):
    # Annex C CLR always sets DBM. The ATU-C selects the mode in CL.
    if annex == "C" and message is Message.CLR:
        options |= ANNEX_OPTION
    return bytes([0xc0 | options])


def encode_modes(message, modes):
    """Encode I and S fields offering every {annex: options} in `modes`.

    One SPar(1) bit per mode, then one Par(2) block per mode in bit order
    (G.994.1 §9.2.2).
    """
    header = bytes([message, 1])
    if message is Message.ACK:
        return header
    if message is Message.MS:
        if len(modes) > 1:
            raise ValueError("MS selects at most one mode")
        standard = b"\x80"
    else:
        header += VENDOR_ID
        standard = b"\x84"  # Silent period in CL and CLR (Table 10).
    if modes:
        order = [a for a in MODES if a in modes]
        if len(order) != len(modes):
            raise ValueError("unknown G.992.1 annex")
        standard += bytes([0x80 | sum(SPAR[a] & 0x7f for a in order)])
        standard += b"".join(_block(message, a, modes[a]) for a in order)
    else:
        standard += b"\x80"
    return header + EMPTY_PARAMETERS + standard


def encode(message, options=AnnexA(0), *, annex="A"):
    """Encode the I and S fields for a single-mode profile (G.994.1 §9)."""
    return encode_modes(message, {annex: options} if options else {})


def _check(message, annex, block):
    if len(block) != 1 or block[0] & 0xc0 != 0xc0:
        raise ValueError(f"expected a single Annex {annex} parameter block")
    options = AnnexA(block[0] & 0x3f)
    if annex == "C" and message is Message.CLR and not options & ANNEX_OPTION:
        raise ValueError("Annex C CLR must set DBM")
    allowed = TRAINING | TRANSPORT | AnnexA.EOC_CLEAR
    if annex != "A":
        allowed |= ANNEX_OPTION
    if int(options) & ~int(allowed):
        raise ValueError(f"unsupported Annex {annex} options")
    training, transport = options & TRAINING, options & TRANSPORT
    if not training or not transport:
        raise ValueError(f"incomplete Annex {annex} options")
    if message is Message.MS and (training == TRAINING or transport == TRANSPORT):
        raise ValueError("MS must select one training sequence and one transport")
    if message is Message.CL and training != TRAINING:
        raise ValueError(f"CL must advertise both Annex {annex} training sequences")
    return options


def decode_modes(segment):
    """Read (message, {annex: options}) after FCS verification.

    Par(2) blocks for modes the bench does not implement (G.992.2 and
    reserved bits) are parsed by their delimiting bits and ignored (§9.2.3).
    """
    # The two-octet ACK(1) is unchanged in the observed revision 3
    # exchange (§9.3.2). Keep parameter-bearing messages revision 1 only.
    if segment == bytes([Message.ACK, 3]):
        return Message.ACK, {}
    if len(segment) < 2 or segment[1] != 1:
        raise ValueError("expected a revision 1 message")
    message = Message(segment[0])
    if message is Message.ACK and len(segment) == 2:
        return message, {}
    if message is Message.ACK:
        raise ValueError("ACK(1) contains only type and revision")

    if message is Message.MS:
        position, supported_npar = 2, (0x80,)
    else:
        position, supported_npar = 10, (0x80, 0x84)  # Silent-period option may be clear.
    # G.994.1 (1999) Table 8, §9.5. Bit 7 announces trailing
    # non-standard blocks. They are not standard mode advertisements.
    identification = segment[position:position + 3]
    nonstandard = identification[:2] == b"\xc0\x80"
    if (len(identification) != 3 or identification[2] not in supported_npar
            or not (nonstandard or identification[:2] == EMPTY_PARAMETERS)):
        raise ValueError("unsupported identification or standard parameters")
    rest = segment[position + 3:]
    # Each SPar(1) octet adds seven mode bits. Visit advertised
    # modes in wire order, including later standards such as G.993.2.
    end = next((i for i, b in enumerate(rest) if b & 0x80), None)
    if end is None:
        raise ValueError("unterminated SPar(1) block")
    spar, rest = rest[:end+1], rest[end+1:]
    modes = {}
    for bit in range(7 * len(spar)):
        if not spar[bit // 7] & (1 << (bit % 7)):
            continue
        end = next((i for i, octet in enumerate(rest) if octet & 0x80), None)
        if end is None:
            raise ValueError("truncated Par(2) block")
        block, rest = rest[:end + 1], rest[end + 1:]
        if bit < len(MODES):
            annex = MODES[bit]
            modes[annex] = _check(message, annex, block)
    if nonstandard:
        if not rest or not rest[0]:
            raise ValueError("missing non-standard information blocks")
        count, rest = rest[0], rest[1:]
        for _ in range(count):
            # Two country octets and four provider octets are mandatory.
            if not rest or rest[0] < 6 or len(rest) <= rest[0]:
                raise ValueError("invalid non-standard block length")
            rest = rest[1 + rest[0]:]
    if rest:
        raise ValueError("trailing octets after the last parameter block")
    if message is Message.MS and len(modes) > 1:
        raise ValueError("MS must select a single mode")
    return message, modes


def decode(segment, *, annex="A"):
    """Read the supported single-mode profile after FCS verification."""
    message, modes = decode_modes(segment)
    if not modes:
        return message, AnnexA(0)
    if set(modes) != {annex}:
        raise ValueError(f"expected a single Annex {annex} parameter block")
    return message, modes[annex]


def select(local, peer, *, annex="A"):
    common = local & peer
    if not (common & TRAINING and common & TRANSPORT):
        return AnnexA(0)
    training = AnnexA.R_ACK2 if common & AnnexA.R_ACK2 else AnnexA.R_ACK1
    transport = AnnexA.ATM if common & AnnexA.ATM else AnnexA.STM
    # Table 10-2: EOC-Clear in MS only if both CL and CLR set it.
    return training | transport | (common & AnnexA.EOC_CLEAR) | (common & ANNEX_OPTION if annex != "A" else 0)


def select_mode(local, peer, heard=None):
    """(annex, options) for the first workable mode in `local`'s order.

    Bench choice: skip a mode whose carrier set was not heard, since its
    band may not reach this end. (None, 0) when nothing is common.
    """
    for annex, options in local.items():
        if annex in peer and (heard is None or annex in heard):
            selection = select(options, peer[annex], annex=annex)
            if selection:
                return annex, selection
    return None, AnnexA(0)


class Negotiation:
    """One end's G.hs transaction. `capabilities` is AnnexA options for
    `annex`, or an ordered {annex: options} of modes to offer, most
    preferred first. After MS, `annex` and `selection` hold the mode."""

    def __init__(self, side, capabilities, annex="A"):
        modes = dict(capabilities) if isinstance(capabilities, dict) else {annex: capabilities}
        if not modes or any(a not in MODES for a in modes):
            raise ValueError("expected modes from G.992.1 Annexes A, B and C")
        if side == "r" and "C" in modes:
            modes["C"] |= ANNEX_OPTION
        self.side = side
        self.modes = modes
        self.peer_modes = {}
        self.annex = next(iter(modes))
        self.heard = None           # Peer carrier sets heard, set by the PCM modem.
        self.selection = AnnexA(0)
        self.state = "idle"
        self.trace = []

    @property
    def capabilities(self):
        return self.modes[self.annex]

    @property
    def peer_capabilities(self):
        return self.peer_modes.get(self.annex, AnnexA(0))

    def _send(self, now, message, modes=None):
        self.trace.append((now, "queue", message.label))
        return encode_modes(message, modes or {})

    def start(self, now):
        if self.side == "r":
            self.state = "wait_cl"
            return (self._send(now, Message.CLR, self.modes),)
        self.state = "wait_clr"
        return ()

    def _valid_selection(self, modes):
        if not modes:
            return True
        (annex, options), = modes.items()
        if annex not in self.modes or annex not in self.peer_modes:
            return False
        common = self.modes[annex] & self.peer_modes[annex]
        if options & common != options:
            return False
        return annex == "A" or options & ANNEX_OPTION == common & ANNEX_OPTION

    def receive(self, now, segment):
        try:
            message, modes = decode_modes(segment)
        except ValueError:
            return ()
        expected = {
            "wait_clr": Message.CLR,
            "wait_cl": Message.CL,
            "wait_cap_ack": Message.ACK,
            "wait_ms": Message.MS,
            "wait_selection_ack": Message.ACK,
        }
        if message is not expected.get(self.state):
            return ()
        if message is Message.MS and not self._valid_selection(modes):
            return ()
        self.trace.append((now, "rx", message.label))

        if message is Message.CLR:
            self.peer_modes = modes
            self.state = "wait_cap_ack"
            return (self._send(now, Message.CL, self.modes),)
        if message is Message.CL:
            self.peer_modes = modes
            annex, self.selection = select_mode(self.modes, modes, self.heard)
            if annex:
                self.annex = annex
            self.state = "wait_selection_ack"
            selected = {self.annex: self.selection} if self.selection else {}
            return (self._send(now, Message.ACK), self._send(now, Message.MS, selected))
        if message is Message.MS:
            if modes:
                (self.annex, self.selection), = modes.items()
            else:
                self.selection = AnnexA(0)
            self.state = "wait_cleardown"
            return (self._send(now, Message.ACK),)

        self.state = "wait_ms" if self.state == "wait_cap_ack" else "send_cleardown"
        return ()
