"""Single-frame G.hs transactions C and A for the Annex A bench."""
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


TRAINING = AnnexA.R_ACK1 | AnnexA.R_ACK2
TRANSPORT = AnnexA.STM | AnnexA.ATM
DEFAULT_CAPABILITIES = TRAINING | AnnexA.ATM
MODE_NAME = "G.dmt Annex A"
VENDOR_ID = bytes(8)  # Bench placeholder for CL and CLR.
EMPTY_PARAMETERS = b"\x80\x80"


def encode(message, options=AnnexA(0)):
    """Encode the I and S fields for the bench profile (G.994.1 §9)."""
    header = bytes([message, 1])
    if message is Message.ACK:
        return header
    if message is Message.MS:
        standard = b"\x80"
    else:
        header += VENDOR_ID
        standard = b"\x84"  # Silent period in CL and CLR (Table 10).
    if options:
        # Annex A SPar(1), then a single terminating NPar(2) from Cor.1.
        standard += bytes([0x81, 0xc0 | options])
    else:
        standard += b"\x80"
    return header + EMPTY_PARAMETERS + standard


def decode(segment):
    """Read the supported single-mode profile after FCS verification."""
    if len(segment) < 2 or segment[1] != 1:
        raise ValueError("expected a revision 1 message")
    message = Message(segment[0])
    if message is Message.ACK and len(segment) == 2:
        return message, AnnexA(0)
    if message is Message.ACK:
        raise ValueError("ACK(1) contains only type and revision")

    if message is Message.MS:
        position, npar = 2, 0x80
    else:
        position, npar = 10, 0x84  # Skip the vendor ID.
    expected = EMPTY_PARAMETERS + bytes([npar])
    if segment[position:position + 3] != expected:
        raise ValueError("unsupported identification or standard parameters")
    mode = segment[position + 3:]
    if mode == b"\x80":
        return message, AnnexA(0)
    if len(mode) != 2 or mode[0] != 0x81 or mode[1] & 0xc0 != 0xc0:
        raise ValueError("expected a single Annex A parameter block")

    options = AnnexA(mode[1] & 0x3f)
    if int(options) & ~int(TRAINING | TRANSPORT | AnnexA.EOC_CLEAR):
        raise ValueError("unsupported Annex A options")
    training, transport = options & TRAINING, options & TRANSPORT
    if not training or not transport:
        raise ValueError("incomplete Annex A options")
    if message is Message.MS and (training == TRAINING or transport == TRANSPORT):
        raise ValueError("MS must select one training sequence and one transport")
    if message is Message.CL and training != TRAINING:
        raise ValueError("CL must advertise both Annex A training sequences")
    return message, options


def select(local, peer):
    common = local & peer
    if not (common & TRAINING and common & TRANSPORT):
        return AnnexA(0)
    training = AnnexA.R_ACK2 if common & AnnexA.R_ACK2 else AnnexA.R_ACK1
    transport = AnnexA.ATM if common & AnnexA.ATM else AnnexA.STM
    # Table 10-2: EOC-Clear in MS only if both CL and CLR set it.
    return training | transport | (common & AnnexA.EOC_CLEAR)


class Negotiation:
    def __init__(self, side, capabilities):
        self.side = side
        self.capabilities = capabilities
        self.peer_capabilities = AnnexA(0)
        self.selection = AnnexA(0)
        self.state = "idle"
        self.trace = []

    def _send(self, now, message, options=AnnexA(0)):
        self.trace.append((now, "queue", message.label))
        return encode(message, options)

    def start(self, now):
        if self.side == "r":
            self.state = "wait_cl"
            return (self._send(now, Message.CLR, self.capabilities),)
        self.state = "wait_clr"
        return ()

    def receive(self, now, segment):
        try:
            message, options = decode(segment)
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
        if message is Message.MS and options & self.capabilities & self.peer_capabilities != options:
            return ()
        self.trace.append((now, "rx", message.label))

        if message is Message.CLR:
            self.peer_capabilities = options
            self.state = "wait_cap_ack"
            return (self._send(now, Message.CL, self.capabilities),)
        if message is Message.CL:
            self.peer_capabilities = options
            self.selection = select(self.capabilities, options)
            self.state = "wait_selection_ack"
            return (self._send(now, Message.ACK), self._send(now, Message.MS, self.selection))
        if message is Message.MS:
            self.selection = options
            self.state = "wait_cleardown"
            return (self._send(now, Message.ACK),)

        self.state = "wait_ms" if self.state == "wait_cap_ack" else "send_cleardown"
        return ()
