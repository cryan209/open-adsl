"""G.992.1 SHOWTIME operations and maintenance (§§9.2-9.3, 11).

EOC: 13-bit messages carried in fast/merged byte pairs (Figure 7-6), the
ATU-R slave state machine of Figure 9-2, the ATU-R data registers of
Table 9-3, and an ATU-C master that keeps at most three messages
outstanding (Figure 9-1) and completes each step on three identical
consecutive responses (9.2.5).

AOC: byte stream with 0x00 stuffing; every message is sent five times
back to back with at least 20 stuffing bytes between groups, and the
receiver acts on three identical copies among five (11.1). Bit swap
request, extended request and acknowledge follow Tables 11-2 to 11-5.

Indicator bits: Table 7-2, active low, reported once per superframe.
"""
from collections import deque
from dataclasses import dataclass
import math

# --- EOC (9.2) ---------------------------------------------------------------

ATU_C, ATU_R = 0b11, 0b00
HOLD, RTN, SLFTST, UTC = 0x01, 0xF0, 0x02, 0x04
REQCOR, REQEND, NOTCOR, NOTEND = 0x07, 0x08, 0x0B, 0x0D
EOD, NEXT, REQTPU, DGASP = 0x0E, 0x10, 0x13, 0xE7
WRITE = (0x20, 0x23, 0x25, 0x26, 0x29, 0x2A, 0x2C, 0x2F,
         0x31, 0x32, 0x34, 0x37, 0x38, 0x3B, 0x3D, 0x3E)
READ = (0x40, 0x43, 0x45, 0x46, 0x49, 0x4A, 0x4C, 0x4F,
        0x51, 0x52, 0x54, 0x57, 0x58, 0x5B, 0x5D, 0x5E)
OPCODES = {"HOLD": HOLD, "RTN": RTN, "SLFTST": SLFTST, "UTC": UTC, "REQCOR": REQCOR,
           "REQEND": REQEND, "NOTCOR": NOTCOR, "NOTEND": NOTEND, "EOD": EOD,
           "NEXT": NEXT, "REQTPU": REQTPU, "DGASP": DGASP}
REGISTERS = 9           # Registers 0-8 are defined; 9-F are reserved (Table 9-3).
WRITABLE = (4, 5)


@dataclass(frozen=True)
class Eoc:
    """One EOC message (Table 9-1); bit n of the message is eoc_n."""
    address: int
    opcode: bool        # Field 2: opcode (True) or data (False).
    odd: bool           # Field 3: byte parity, odd = 1.
    protocol: bool      # Field 4: command/response (True) or autonomous.
    info: int           # Field 5: eoc13 (MSB) .. eoc6 (LSB).

    @property
    def bits(self):
        return (self.address | self.opcode << 2 | self.odd << 3 | self.protocol << 4
                | self.info << 5)

    def to_bytes(self):
        """(even frame, odd frame) bytes of Figure 7-6, bit 0 = 1 for EOC."""
        b = self.bits
        return (b & 0x3F) << 2 | 0b11, (b >> 6) << 1 | 1

    @classmethod
    def from_bytes(cls, even, odd):
        if not (even & 1 and odd & 1):
            return None                    # Synchronization control, not EOC.
        b = (even >> 2) & 0x3F | ((odd >> 1) & 0x7F) << 6
        return cls(b & 3, bool(b >> 2 & 1), bool(b >> 3 & 1), bool(b >> 4 & 1), b >> 5)


def command(code, odd=True):
    """ATU-C protocol message to the ATU-R."""
    return Eoc(ATU_R, True, odd, True, code)


def data(byte, odd):
    return Eoc(ATU_R, False, odd, True, byte)


class EocSlave:
    """ATU-R EOC receiver state machine (Figure 9-2) and data registers."""

    def __init__(self, registers):
        self.registers = {k: bytearray(v) for k, v in registers.items()}
        self.state = "idle"
        self.last, self.count = None, 0
        self.index = 0
        self.register = None
        self.latched = set()
        self.responses = deque()
        self.autonomous = bytearray()
        self.autonomous_tx = deque()   # Clear EOC bytes to the ATU-C (9.2.3.4).
        self.gasps = 0
        self.executed = []
        self.on_update = None          # Callback for REQTPU.
        self.on_crc_command = None     # Optional modem-specific CRC command handler.
        self.on_self_test = None       # Callback for SLFTST: returns register 3.

    def receive(self, m):
        if not m.protocol:
            if m.address == ATU_R and not m.opcode:
                self.autonomous.append(m.info)
            return
        if m.address != ATU_R:
            return
        self.count = self.count + 1 if m == self.last else 1
        self.last = m
        self.responses.append(self._respond(m, self.count))

    def next(self):
        """Message for the next upstream EOC slot, or None."""
        if self.gasps:
            self.gasps -= 1
            return Eoc(ATU_C, True, True, False, DGASP)
        if self.responses:
            return self.responses.popleft()
        if self.autonomous_tx:
            # Address 11 (ATU-C), data, parity 1, autonomous (9.2.3.4).
            return Eoc(ATU_C, False, True, False, self.autonomous_tx.popleft())
        return None

    def dying_gasp(self, count=6):
        self.gasps = count

    def _utc(self):
        return Eoc(ATU_R, True, True, True, UTC)

    def _respond(self, m, n):
        op = m.info if m.opcode else None
        state = self.state
        if state == "utc" and n == 1:
            state = self.state = "idle"
        if n == 3:
            stop = op in (RTN, HOLD)
            if state == "idle":
                if op in READ and READ.index(op) < REGISTERS:
                    self.state, self.register, self.index = "pre_read", READ.index(op), 1
                elif op in WRITE and WRITE.index(op) in WRITABLE:
                    self.state, self.register, self.index = "pre_write", WRITE.index(op), 1
                elif op in (HOLD, RTN, SLFTST, REQCOR, REQEND, NOTCOR, NOTEND, REQTPU, EOD):
                    self._execute(op)
                else:
                    self.state = "utc"
            elif state in ("pre_read", "read_odd", "read_even"):
                if stop:
                    self.state = "idle"
                    self._execute(op)
                elif op == NEXT and m.odd and state != "read_odd":
                    self.index += state == "read_even"
                    self.state = "read_odd"
                elif op == NEXT and not m.odd and state == "read_odd":
                    self.index += 1
                    self.state = "read_even"
                elif not (op in READ and state == "pre_read" or op == NEXT):
                    self.state = "utc"
            elif state in ("pre_write", "write_odd", "write_even"):
                if op == EOD:
                    self.state = "idle"
                elif op is None and m.odd and state != "write_odd":
                    self.index += state == "write_even"
                    self.state = "write_odd"
                elif op is None and not m.odd and state == "write_odd":
                    self.index += 1
                    self.state = "write_even"
                elif not (op in WRITE and state == "pre_write" or op is None):
                    self.state = "utc"
            elif state == "utc":
                pass

        state = self.state
        if state == "utc":
            return self._utc()
        if state in ("read_odd", "read_even"):
            parity = state == "read_odd"
            if op == NEXT and m.odd == parity and n >= 3:
                d = self.registers[self.register]
                if self.index <= len(d):
                    return data(d[self.index - 1], parity)
                return Eoc(ATU_R, True, True, True, EOD)
            return m
        if state in ("write_odd", "write_even"):
            parity = state == "write_odd"
            if op is None and m.odd == parity and n >= 3:
                d = self.registers[self.register]
                if self.index <= len(d):
                    d[self.index - 1] = m.info
                    return m
                return Eoc(ATU_R, True, True, True, EOD)
            return m
        return m                            # Echo (idle, pre-read, pre-write).

    def _execute(self, op):
        if self.on_crc_command and op in (REQCOR, REQEND, NOTCOR, NOTEND, RTN):
            self.on_crc_command(op)
        self.executed.append(op)
        if op == RTN:
            self.latched.clear()
        elif op == REQCOR:
            self.latched.add("REQCOR")
        elif op == REQEND:
            self.latched.discard("REQCOR")
        elif op == NOTCOR:
            self.latched.add("NOTCOR")
        elif op == NOTEND:
            self.latched.discard("NOTCOR")
        elif op == SLFTST:
            result = self.on_self_test() if self.on_self_test else b"\x00"
            self.registers[3] = bytearray(result)
        elif op == REQTPU and self.on_update:
            self.on_update(self.registers)


class EocMaster:
    """ATU-C side: runs a script of EOC procedures over the ATU-R slave.

    Script entries: ("command", name), ("read", register),
    ("write", register, bytes), ("pause", slots), ("send", bytes) for
    autonomous (clear EOC) data. Results are (entry, outcome) pairs.
    """

    def __init__(self, script=()):
        self.outstanding = 0
        self.target = self.last_sent = None
        self.results = []
        self.autonomous = bytearray()
        self.autonomous_tx = deque()
        self.window = deque(maxlen=6)     # Last six upstream EOC slots (12 bytes).
        self.gasps = 0
        self.lpr_indications = 0
        self.pausing = 0
        self._proc = self._run(list(script))
        self._advance(None)

    @property
    def finished(self):
        return self._proc is None

    @property
    def lpr(self):
        return self.lpr_indications > 0

    def next(self):
        """Message for the next downstream EOC slot, or None."""
        if self.pausing:
            self.pausing -= 1
            if not self.pausing:
                self._advance(("tick",))
        if self.autonomous_tx and self.outstanding == 0 and self.target is None:
            return Eoc(ATU_R, False, True, False, self.autonomous_tx.popleft())
        if self.target is None or self.outstanding >= 3:
            return None
        if self.outstanding and self.target != self.last_sent:
            return None      # A new message waits until none are outstanding.
        self.outstanding += 1
        self.last_sent = self.target
        return self.target

    def slot(self, m):
        """One received upstream EOC slot; m is None for sync control bytes."""
        gasp = m is not None and not m.protocol and m.opcode and m.info == DGASP
        self.window.append(gasp)
        if gasp:
            self.gasps += 1
            if sum(self.window) >= 4:
                self.lpr_indications += 1    # Far-end LPR (9.2.5.4).
        if m is None or gasp:
            return
        if not m.protocol:
            if not m.opcode:
                self.autonomous.append(m.info)
            return
        if m.address != ATU_R:
            return
        self.outstanding = max(0, self.outstanding - 1)
        self._advance(("rx", m))

    def _advance(self, event):
        if self._proc is None:
            return
        try:
            if event is None:
                next(self._proc)
            else:
                self._proc.send(event)
        except StopIteration:
            self._proc = None
            self.target = None

    def _run(self, script):
        for entry in script:
            kind = entry[0]
            if kind == "command":
                outcome = yield from self._command(OPCODES[entry[1]])
            elif kind == "read":
                outcome = yield from self._read(entry[1])
            elif kind == "write":
                outcome = yield from self._write(entry[1], entry[2])
            elif kind == "pause":
                self.target, self.pausing = None, entry[1]
                while (yield)[0] != "tick":
                    pass
                outcome = "done"
            elif kind == "send":
                self.autonomous_tx.extend(entry[1])
                outcome = "queued"
            else:
                raise ValueError(f"unknown EOC script entry {entry!r}")
            self.results.append((entry, outcome))

    def _exchange(self, message, accept):
        """Send `message` until three identical consecutive responses pass accept."""
        self.target = message
        last, count = None, 0
        while True:
            event = yield
            if event[0] != "rx":
                continue
            r = event[1]
            last, count = (last, count + 1) if r == last else (r, 1)
            if count >= 3 and accept(r):
                return r

    @staticmethod
    def _is(r, code):
        return r.opcode and r.info == code

    def _command(self, code):
        m = command(code)
        r = yield from self._exchange(m, lambda r: r == m or self._is(r, UTC))
        return "UTC" if self._is(r, UTC) else "done"

    def _read(self, register):
        m = command(READ[register])
        r = yield from self._exchange(m, lambda r: r == m or self._is(r, UTC))
        if self._is(r, UTC):
            yield from self._exchange(command(HOLD), lambda r: r == command(HOLD))
            return "UTC"
        out, odd = bytearray(), True
        while True:
            nxt = command(NEXT, odd)
            r = yield from self._exchange(nxt, lambda r, odd=odd: (
                not r.opcode and r.odd == odd) or self._is(r, EOD) or self._is(r, UTC))
            if r.opcode:
                break
            out.append(r.info)
            odd = not odd
        # HOLD, not RTN, ends the read so latched conditions stay (9.2.5.3.1).
        yield from self._exchange(command(HOLD), lambda r: r == command(HOLD))
        return bytes(out)

    def _write(self, register, payload):
        m = command(WRITE[register])
        r = yield from self._exchange(m, lambda r: r == m or self._is(r, UTC))
        if self._is(r, UTC):
            yield from self._exchange(command(HOLD), lambda r: r == command(HOLD))
            return "UTC"
        odd = True
        for byte in payload:
            d = data(byte, odd)
            r = yield from self._exchange(d, lambda r, d=d: r == d or self._is(r, EOD))
            if r.opcode:
                break
            odd = not odd
        yield from self._exchange(command(EOD), lambda r: r == command(EOD))
        return "done"


# --- Indicator bits (Table 7-2, 9.3) -------------------------------------------

INDICATORS = {"febe_i": 8, "fecc_i": 9, "febe_f": 10, "fecc_f": 11, "los": 12, "rdi": 13,
              "ncd_i": 14, "ncd_f": 15, "hec_i": 16, "hec_f": 17}
# Near-end condition behind each indicator.
SOURCES = {"febe_i": "crc_i", "fecc_i": "fec_i", "febe_f": "crc_f", "fecc_f": "fec_f",
           "los": "los", "rdi": "sef", "ncd_i": "ncd_i", "ncd_f": "ncd_f",
           "hec_i": "hec_i", "hec_f": "hec_f"}


def indicator_bytes(status):
    """(ib7-0, ib15-8, ib23-16) for near-end conditions (True = present)."""
    word = (1 << 24) - 1
    for name, bit in INDICATORS.items():
        if status.get(SOURCES[name]):
            word &= ~(1 << bit)
    return word & 0xFF, (word >> 8) & 0xFF, (word >> 16) & 0xFF


def indicators_from(bytes3):
    """Far-end indicators that are active (coded 0)."""
    word = bytes3[0] | bytes3[1] << 8 | bytes3[2] << 16
    return {name for name, bit in INDICATORS.items() if not word >> bit & 1}


# --- AOC (11.1) ----------------------------------------------------------------

AOC_STUFF = 0x00
AOC_UTC = 0xF0
SWAP, EXTENDED = 0xFF, 0xFC
ACK = 0xFF
REPEATS, GAP = 5, 20


class AocTransmitter:
    def __init__(self):
        self.queue = deque()
        self.stream = deque()
        self.stuffed = GAP

    def send(self, message):
        self.queue.append(bytes(message))

    def next(self):
        if not self.stream and self.queue and self.stuffed >= GAP:
            self.stream.extend(self.queue.popleft() * REPEATS)
        if self.stream:
            self.stuffed = 0
            return self.stream.popleft()
        self.stuffed += 1
        return AOC_STUFF


def aoc_length(header, second):
    """Message length from its header (Table 11-1), or None if unknown."""
    if header == AOC_UTC:
        return 1
    if header == EXTENDED:
        return 13
    if header == SWAP:
        return None if second is None else (3 if second == ACK else 9)
    return 0


class AocReceiver:
    """Acts on a message once three identical copies arrive among five."""

    def __init__(self):
        self.current = bytearray()
        self.recent = deque(maxlen=REPEATS)
        self.accepted = []

    def push(self, byte):
        if not self.current:
            if byte == AOC_STUFF:
                self.recent.clear()
                return None
        self.current.append(byte)
        need = aoc_length(self.current[0], self.current[1] if len(self.current) > 1 else None)
        if need == 0:                       # Unknown header: take no action.
            self.current.clear()
            return None
        if need is None or len(self.current) < need:
            return None
        message = bytes(self.current)
        self.current.clear()
        self.recent.append(message)
        if self.recent.count(message) == 3:
            self.accepted.append(message)
            return message
        return None


INCREASE, DECREASE = 0x01, 0x02
POWER = {0x03: 1, 0x04: 2, 0x05: 3, 0x06: -1, 0x07: -2}


def swap_request(fields):
    """Bit swap request (4 fields) or extended request (6 fields)."""
    if len(fields) > 6:
        raise ValueError("a bit swap carries at most six fields")
    count = 6 if len(fields) > 4 or any(
        fields.count(f) > 1 for f in fields if f[0] in (INCREASE, DECREASE)) else 4
    fields = list(fields) + [(0, 0)] * (count - len(fields))
    return bytes([EXTENDED if count == 6 else SWAP]) + bytes(b for f in fields for b in f)


def swap_fields(message):
    return [(message[i], message[i + 1]) for i in range(1, len(message), 2)]


def swap_ack(counter):
    return bytes([SWAP, ACK, counter & 0xFF])


def apply_swap(table, fields, entry):
    """New table after the request fields; `entry` builds a B&G entry."""
    rows = list(table)
    for command_, tone in fields:
        if command_ == 0 or not 1 <= tone <= len(rows):
            continue
        row = rows[tone - 1]
        bits, gain = row.bits, row.gain
        if command_ == INCREASE:
            bits += 1
        elif command_ == DECREASE:
            bits -= 1
        elif command_ in POWER:
            gain = round(gain * 10 ** (POWER[command_] / 20))     # (11-1)
        rows[tone - 1] = entry(max(0, bits), gain)
    return tuple(rows)


def tone_margins(mse, table, gap_db):
    """Per-tone SNR margin from mean squared decision error (equalized units)."""
    out = {}
    for k, e in mse.items():
        b = table[k - 1].bits
        if not b or not e:
            continue
        signal = 2 * (table[k - 1].gain / 512) ** 2
        out[k] = 10 * math.log10(signal / e) - gap_db - 10 * math.log10(2 ** b - 1)
    return out
