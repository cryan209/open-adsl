"""G.993.2 special operations channel (12.2) and its MEDLEY signals (12.3.5.3).

The SOC carries initialization messages in HDLC-like frames (12.2.1):

    7E | message index | segmentation index | payload (<= 1024) | FCS (2) | 7E

with the G.997.1 FCS and octet transparency (clear_eoc.stuffed). Idle is
a run of 7E flags (12.2.4). ArSoc runs the autonomous repetition (AR)
mode of 12.2.2.1, which carries O-SIGNATURE and R-MSG 1 in channel
discovery: the message, index 01, sent over and over with four flags
between frames until the far end acknowledges it with a signal (O/R-P-
SYNCHRO 1). Soc runs the repeat request (RQ) mode of 12.2.2.2, used from
O/R-P-CHANNEL DISCOVERY 2 onwards:

- A frame is sent once. Intermediate segments are acknowledged by
  O/R-ACK-SEG (payload 0F); the last segment is acknowledged by a reply or
  phase-specific signal. Nothing new is sent until the outstanding frame is
  acknowledged. The message index starts at 01 and steps on each
  acknowledgement, skipping 00 (FF is followed by 01).
- The VTU expecting a message sends REPEAT_REQUEST (indices 00) when a
  frame fails its FCS or 2 s pass from the last byte it sent; the far end
  re-sends its unacknowledged frame unchanged. A third failure aborts.
- Messages over 1024 octets are split into at most 15 segments (12.2.6);
  the segmentation index carries the count in its high nibble and the
  segment number, from 1, in its low nibble (11 when unsegmented). Each
  segment but the last is acknowledged with O/R-ACK-SEG (payload 0F).

O/R-P-CHANNEL DISCOVERY carries one SOC octet per symbol (Tables 12-37
and 12-38) under the reset-mode scrambler, so idle symbols repeat exactly.
O/R-P-MEDLEY carries one or two SOC octets per DMT symbol in 4-QAM on the
MEDLEY subcarriers (Tables 12-66 to 12-69), each two-bit value (b1, b0)
encoded as in 10.3.3.2: X = 1 - 2·b1, Y = 1 - 2·b0. The octet sent first
is b7..b0. Every point is then rotated by the quadrant scrambler of
12.3.6.2: dn = dn-9 ⊕ dn-11 from all-ones registers, two bits per
subcarrier from DC upwards (2N bits for a 2N-point IDFT), (d2i, d2i+1) =
00, 01, 11, 10 rotating by 0, π/2, π, 3π/2. MEDLEY runs it free (four
bits skipped between symbols) from the start of the phase; O/R-P-SYNCHRO 6
resets it every symbol and sends 11 for 5 symbols, 00 for 5, 11 for 5.
"""
from collections import deque

import clear_eoc

FLAG = clear_eoc.FLAG
MAX_PAYLOAD = 1024
MAX_SEGMENTS = 15
REPEAT_REQUEST, ACK_SEG = 0x55, 0x0F
UNSEGMENTED = 0x11
REPEATS = 2                      # REPEAT_REQUESTs before the activation is aborted.
SYNCHRO = (3,) * 5 + (0,) * 5 + (3,) * 5
SCRAMBLER_PERIOD = 2047          # 2^11 - 1.

# Subcarrier index mod 10 -> SOC bit pair it carries (None: the fixed 00).
_PAIRS = {2: {1: 0, 2: 1, 3: 2, 4: 3, 6: 4, 7: 5, 8: 6, 9: 7},
          1: {1: 0, 3: 1, 5: 2, 7: 3}}


class SocError(RuntimeError):
    pass


def next_index(index):
    return index % 255 + 1


def segments(message):
    """Payloads and segmentation indices: unsegmented when it fits."""
    message = bytes(message)
    if not message:
        raise ValueError("SOC messages carry at least a message code")
    count = -(-len(message) // MAX_PAYLOAD)
    if count > MAX_SEGMENTS:
        raise ValueError(f"{len(message)} octets need more than {MAX_SEGMENTS} segments")
    if count == 1:
        return [(message, UNSEGMENTED)]
    size = -(-len(message) // count)
    return [(message[i * size:(i + 1) * size], count << 4 | (i + 1)) for i in range(count)]


def frame(index, segmentation, payload):
    if not 1 <= len(payload) <= MAX_PAYLOAD:
        raise ValueError("SOC frames carry 1 to 1024 payload octets")
    return clear_eoc.stuffed(bytes([index, segmentation]) + bytes(payload))


def _valid_segment(seg, payload):
    return 1 <= len(payload) <= MAX_PAYLOAD and 1 <= (seg & 0x0F) <= seg >> 4


class _Deframer(clear_eoc.Receiver):
    def header_ok(self, address, control):
        return True

    def accept(self, body):
        self.frames.append(bytes(body))


class ArSoc:
    """One VTU's end of the SOC in AR mode (12.2.2.1): the message, index 01,
    repeated with four idle flags between frames until acknowledged by
    other means; received frames delivered once, FCS failures ignored."""

    GAP = 4

    def __init__(self, name="SOC"):
        self.name = name
        self.out = deque()
        self.repeat = None            # Stuffed frames of the message being repeated.
        self.repeats = 0              # Times the whole message has been sent.
        self.messages = deque()
        self.sent, self.received = [], []
        self._rx = _Deframer()
        self._parts = []
        self._next_seg = None
        self._delivered = False

    def send(self, message):
        parts = segments(message)
        self.repeat = [frame(1, seg, payload) + bytes([FLAG] * self.GAP) for payload, seg in parts]
        self.sent.extend((1, seg, payload[0]) for payload, seg in parts)

    def acknowledged(self):
        self.repeat = None

    @property
    def busy(self):
        return self.repeat is not None

    def take(self, count):
        while len(self.out) < count and self.repeat:
            for f in self.repeat:
                self.out.extend(f)
            self.repeats += 1
        return bytes(self.out.popleft() if self.out else FLAG for _ in range(count))

    def push(self, octets):
        self._rx.push(octets)
        frames, self._rx.frames = self._rx.frames, []
        for body in frames:
            if len(body) < 3 or self._delivered:
                continue
            index, seg, payload = body[0], body[1], body[2:]
            if index != 1 or not _valid_segment(seg, payload):
                continue
            total, number = seg >> 4, seg & 0x0F
            if number == 1 and payload in (bytes([ACK_SEG]), bytes([REPEAT_REQUEST])):
                continue
            if number == 1:
                self._parts.clear()    # Start of a repetition; never mix repetitions.
            elif seg != self._next_seg:
                self._parts.clear()
                self._next_seg = None
                continue
            self._parts.append(payload)
            if number == total:
                self.messages.append(b"".join(self._parts))
                self.received.append((index, seg, self._parts[0][0]))
                self._delivered = True
            else:
                self._next_seg = seg + 1


class Soc:
    """One VTU's end of the SOC in RQ mode: messages in, octets out, and
    octets in, messages out. `timeout` is 2 s in symbols (take() calls)."""

    def __init__(self, timeout=8000, name="SOC"):
        self.timeout, self.name = timeout, name
        self.index = 1
        self.out = deque()            # Octets queued for the line.
        self.queue = deque()          # Messages not yet started.
        self.segments = deque()       # Remaining segments of the message being sent.
        self.outstanding = None       # (index, segmentation, payload) awaiting acknowledgement.
        self.waited = 0               # Symbols since the last octet of `outstanding`.
        self.requests = 0             # Consecutive REPEAT_REQUESTs sent.
        self.parts = []
        self._next_seg = None
        self.rx_index = 1             # Next expected peer message index.
        self.messages = deque()       # Complete received messages.
        self.sent = []                # Log of frames sent: (index, segmentation, first octet).
        self.received = []            # Log of frames accepted.
        self._rx = _Deframer()
        self._fcs_errors = 0

    # Sending ---------------------------------------------------------------
    def send(self, message):
        self.queue.append(bytes(message))
        self._next()

    @property
    def busy(self):
        return bool(self.out or self.queue or self.segments or self.outstanding)

    def _next(self):
        if self.outstanding is not None:
            return
        if not self.segments and self.queue:
            self.segments.extend(segments(self.queue.popleft()))
        if self.segments:
            payload, seg = self.segments.popleft()
            self._emit(self.index, seg, payload, track=True)

    def _emit(self, index, seg, payload, track):
        self.out.extend(frame(index, seg, payload))
        self.sent.append((index, seg, payload[0]))
        if track:
            self.outstanding = (index, seg, payload)
            self.waited = 0

    def take(self, count):
        """`count` octets for one symbol: frames, else idle flags."""
        got = bytes(self.out.popleft() if self.out else FLAG for _ in range(count))
        if self.outstanding is not None and not self.out:
            self.waited += 1
            if self.waited > self.timeout:
                self._request("time-out")
        return got

    def acknowledged(self):
        """An acknowledgement outside the SOC (O/R-P-SYNCHRO 6)."""
        if self.outstanding is not None:
            self.outstanding = None
            self.index = next_index(self.index)
        self.requests = 0

    def _request(self, why):
        self.requests += 1
        if self.requests > REPEATS:
            raise SocError(f"{self.name}: aborted after {REPEATS} repeat requests ({why})")
        self.out.extend(frame(0, 0, bytes([REPEAT_REQUEST])))
        self.sent.append((0, 0, REPEAT_REQUEST))
        self.waited = 0

    # Receiving -------------------------------------------------------------
    def push(self, octets):
        self._rx.push(octets)
        if self._rx.counts["fcs"] != self._fcs_errors:
            self._fcs_errors = self._rx.counts["fcs"]
            self._request("FCS")
        frames, self._rx.frames = self._rx.frames, []
        for body in frames:
            if len(body) >= 3:
                self._frame(body[0], body[1], body[2:])

    def _frame(self, index, seg, payload):
        # A continuation is raw data, even if it consists of just 55 or 0F.
        continuation = index == self.rx_index and seg == self._next_seg
        if not continuation and payload == bytes([REPEAT_REQUEST]):
            # A REPEAT_REQUEST's header is ignored (12.2.2.2).
            if self.outstanding is not None:
                self._emit(*self.outstanding, track=True)
            return
        if index != self.rx_index or not _valid_segment(seg, payload):
            return
        ack_seg = not continuation and payload == bytes([ACK_SEG])
        needs_ack_seg = (self.outstanding is not None
                         and (self.outstanding[1] & 0x0F) < self.outstanding[1] >> 4)
        if ack_seg:
            if not needs_ack_seg or seg != UNSEGMENTED:
                return
        elif needs_ack_seg or (not continuation and (self.parts or (seg & 0x0F) != 1)):
            return
        self.rx_index = next_index(self.rx_index)
        self.received.append((index, seg, payload[0]))
        self.requests = 0
        if self.outstanding is not None:
            self.outstanding = None
            self.index = next_index(self.index)
        if ack_seg:
            self._next()
            return
        total, number = seg >> 4, seg & 0x0F
        self.parts.append(payload)
        if number < total:
            self._next_seg = seg + 1
            self._emit(self.index, UNSEGMENTED, bytes([ACK_SEG]), track=True)
            return
        self.messages.append(b"".join(self.parts))
        self.parts.clear()
        self._next_seg = None
        self._next()


# --- MEDLEY and SYNCHRO 6 signals ----------------------------------------------

def _scrambler_period():
    d = [1] * 11                  # d[n-1] .. d[n-11], most recent first.
    out = []
    for _ in range(SCRAMBLER_PERIOD):
        bit = d[8] ^ d[10]
        out.append(bit)
        d = [bit] + d[:-1]
    return out


_PRBS = _scrambler_period()
_TURN = {(0, 0): 1, (0, 1): 1j, (1, 1): -1, (1, 0): -1j}


def rotations(symbol, tones, half_size, *, reset=False):
    """Quadrant scrambler rotation per subcarrier for MEDLEY symbol `symbol`
    (counted from the start of the phase), or for any SYNCHRO 6 symbol."""
    start = 0 if reset else symbol * (2 * half_size + 4)
    p = SCRAMBLER_PERIOD
    return {k: _TURN[_PRBS[(start + 2 * k) % p], _PRBS[(start + 2 * k + 1) % p]] for k in tones}


def point(value):
    """10.3.3.2 4-QAM: (b1, b0) -> (1 - 2·b1) + j(1 - 2·b0)."""
    return complex(1 - 2 * (value >> 1), 1 - 2 * (value & 1))


def values(octets, tones):
    """Two-bit value per subcarrier for one MEDLEY symbol's SOC octets."""
    word = int.from_bytes(bytes(octets), "little")
    pairs = _PAIRS[len(octets)]
    return {k: (word >> 2 * pairs[k % 10]) & 3 if k % 10 in pairs else 0 for k in tones}


def medley(octets, rotation):
    """O/R-P-MEDLEY subcarrier values: SOC octets on 4-QAM, scrambled."""
    return {k: point(v) * rotation[k] for k, v in values(octets, rotation).items()}


def synchro(i, rotation):
    """Symbol i (0..14) of O/R-P-SYNCHRO 6; `rotation` in reset mode."""
    p = point(SYNCHRO[i])
    return {k: p * r for k, r in rotation.items()}


def read_medley(z, rotation, weight, count):
    """SOC octets from one equalized MEDLEY symbol: each bit pair combined
    over its subcarriers by received power. Returns the octets and the
    points they imply on every subcarrier (for the SNR estimate)."""
    pairs = _PAIRS[count]
    sums = [0j] * (4 * count)
    for k, value in z.items():
        slot = pairs.get(k % 10)
        if slot is not None:
            sums[slot] += weight[k] * value * rotation[k].conjugate()
    word = 0
    for slot, s in enumerate(sums):
        word |= ((s.real < 0) << 1 | (s.imag < 0)) << 2 * slot
    octets = word.to_bytes(count, "little")
    return octets, medley(octets, rotation)


def synchro_score(z, rotation, weight):
    """+1 for a SYNCHRO 6 symbol carrying 11, -1 for 00, near 0 for MEDLEY."""
    p = point(3)
    top = sum(weight[k] * (z[k] * (p * rotation[k]).conjugate()).real for k in z)
    return top / sum(2 * weight[k] for k in z)
