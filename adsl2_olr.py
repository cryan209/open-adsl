"""Receiver-initiated G.992.3/5 online reconfiguration, single-path subset.

Type 1 bitswaps and type 3 changes of L0 only. Keep the active tones,
gains, tone order, bearer octets and RS/interleaver geometry unchanged.
"""
from dataclasses import dataclass, replace
import math

import bitloading
import trellis


def encode(params, changes, plus):
    """Table 9-7: changed tone -> new bit count, not a signed increment."""
    width = 2 if plus else 1
    delta = sum(b-params.table[k-1].bits for k, b in changes.items())
    body = bytearray([1, 3 if delta else 1])
    if delta:
        path, = params.framing.paths
        body.extend((path.l+delta).to_bytes(2, 'big'))
        body.extend(path.b)
    body.extend(len(changes).to_bytes(width, 'big'))
    for k, b in sorted(changes.items()):
        body.extend(k.to_bytes(width, 'big'))
        body.extend((params.table[k-1].gain << 4 | b).to_bytes(2, 'big'))
    return bytes(body)


def parse(params, command, plus, direction, sra):
    """Independently validate an entire proposal before staging any changes."""
    if command[:2] not in (b'\x01\x01', b'\x01\x03'):
        raise ValueError('unsupported OLR request')
    path, = params.framing.paths
    if len(path.b) != 1:
        raise ValueError('one bearer required')
    length, start = path.l, 2
    if command[1] == 3:
        if not sra or command[4:5] != bytes(path.b):
            raise ValueError('SRA disabled or changed bearer')
        length, start = int.from_bytes(command[2:4], 'big'), 5
    width = 2 if plus else 1
    count = int.from_bytes(command[start:start+width], 'big')
    start += width
    if not 1 <= count <= 32 or len(command) != start+count*(width+2):
        raise ValueError('invalid OLR count')
    table = list(params.table)
    seen = set()
    for pos in range(start, len(command), width+2):
        k = int.from_bytes(command[pos:pos+width], 'big')
        gain, b = divmod(int.from_bytes(command[pos+width:pos+width+2], 'big'), 16)
        if not 1 <= k <= len(table) or k in seen:
            raise ValueError('invalid OLR index')
        seen.add(k)
        old = table[k-1]
        if old.bits < 2 or b < 2 or gain != old.gain or b == old.bits:
            raise ValueError('requires unchanged gains and active multibit tones')
        table[k-1] = bitloading.Entry(b, gain)
    bits = {k: e.bits for k, e in enumerate(table, 1)}
    capacity = trellis.data_bits(bits, params.order) if params.trellis else sum(bits.values())
    if length != capacity:
        raise ValueError('OLR capacity mismatch')
    framing = replace(params.framing, paths=(replace(path, l=length),))
    if length != path.l:
        framing.validate(direction, len(table)+1, at_init=False)
    return replace(params, table=tuple(table), framing=framing)


def select(params, snr, delta=0, *, threshold=3.5):
    """Exchange one bit, or adjust L by up to 32 bits on distinct tones."""
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if params.trellis else 0)
    bits = {k: e.bits for k, e in enumerate(params.table, 1) if e.bits >= 2 and k in snr}

    def margin(k, extra=0):
        return snr[k]-gap-10*math.log10((1 << (bits[k]+extra))-1)

    donors = sorted((k for k in bits if bits[k] > 2), key=margin)
    targets = sorted((k for k in bits if bits[k] < 15), key=lambda k: -margin(k, 1))
    if delta:
        pool = donors if delta < 0 else targets
        if abs(delta) > min(32, len(pool)):
            raise ValueError('not enough eligible tones for SRA')
        return {k: bits[k]+(1 if delta > 0 else -1) for k in pool[:abs(delta)]}
    if not donors or not targets:
        return {}
    a, b = donors[0], targets[0]
    if margin(a) >= threshold or margin(b, 1) < margin(a)+1.5:
        return {}
    return {a: bits[a]-1, b: bits[b]+1}


@dataclass(frozen=True)
class Policy:
    """Bench per-tone thresholds and accelerated dwell times, not MIB defaults."""
    low: float = 3.5
    high: float = 8.0
    down_ms: int = 34
    up_ms: int = 68

    def __post_init__(self):
        if not 0 <= self.low < self.high <= 31 or min(self.down_ms, self.up_ms) < 0:
            raise ValueError('invalid SRA margin or dwell time')


class Adapt:
    """Demand sustained evidence on the same tones, not just a bad average."""
    def __init__(self, policy, initial):
        self.policy = policy
        self.initial = initial
        self.reset()

    def reset(self):
        self.weak, self.strong = {}, {}

    def observe(self, params, snr, bitswap):
        p = self.policy
        gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if params.trellis else 0)
        margins = {k: snr[k]-gap-10*math.log10((1 << e.bits)-1)
                   for k, e in enumerate(params.table, 1) if e.bits >= 2 and k in snr}
        # One complete observation spans 68 data symbols = 17 ms.
        self.weak = {k: self.weak.get(k, 0)+17 for k, m in margins.items()
                     if m < p.low and params.table[k-1].bits > 2}
        self.strong = {k: self.strong.get(k, 0)+17 for k, m in margins.items()
                       if m > p.high and params.table[k-1].bits < self.initial.table[k-1].bits}
        bad = [k for k, ms in self.weak.items() if ms > p.down_ms]
        if len(bad) >= 4:
            # Never reduce more than half of the activation budget.
            room = params.framing.bits-(self.initial.framing.bits+1)//2
            tones = sorted(bad, key=margins.get)[:max(0, min(32, room))]
            return {k: params.table[k-1].bits-1 for k in tones}
        if len(self.weak) >= 4:
            return {}
        if bad and bitswap:
            swap = select(params, snr, threshold=p.low)
            if swap and any(k in bad and b < params.table[k-1].bits for k, b in swap.items()):
                return swap
        room = self.initial.framing.bits-params.framing.bits
        if room <= 0:
            return {}
        good = [k for k, ms in self.strong.items() if ms > p.up_ms]
        tones = sorted(good, key=margins.get, reverse=True)[:min(32, room)]
        return {k: params.table[k-1].bits+1 for k in tones}


class Control:
    """Local state only. Requests cross MDLC; acceptance crosses the sync tone set."""
    def __init__(self, direction, plus, sra):
        self.direction, self.plus, self.sra = direction, plus, sra
        self.tx = self.rx = self.framer = None
        self.pending = self.offer = self.tx_next = self.rx_next = None
        self.toggle = self.response_toggle = self.timeouts = self.rejected = 0
        self.deadline = None
        self.tx_changes, self.rx_changes = [], []
        self.snr = {}
        self.auto = None
        self.rate_changes = []

    def observe(self, valid, bitswap):
        if not valid or self.pending or self.rx_next or not self.framer:
            if self.auto:
                self.auto.reset()
            return
        if self.auto and self.sra:
            changes = self.auto.observe(self.rx, self.snr, bitswap)
            # A reduced L can violate overhead or interleaver limits on a
            # marginal link. Try smaller steps, never force an invalid frame.
            while changes:
                try:
                    self.request(changes)
                except ValueError:
                    if sum(b-self.rx.table[k-1].bits for k, b in changes.items()) == 0:
                        break
                    changes.popitem()
                else:
                    self.auto.reset()
                    break
        elif bitswap:
            changes = select(self.rx, self.snr)
            if changes:
                self.request(changes)

    def request(self, changes):
        if self.pending or self.rx_next or self.framer is None or self.rx is None:
            raise ValueError('OLR busy or not in SHOWTIME')
        if not 1 <= len(changes) <= 32 or any(not 1 <= k <= len(self.rx.table) or not 2 <= b <= 15
                                            for k, b in changes.items()):
            raise ValueError('invalid tone change')
        command = encode(self.rx, changes, self.plus)
        self.pending = parse(self.rx, command, self.plus, self.direction, self.sra)
        self.toggle ^= 1
        self.framer.overhead.send(command, toggle=self.toggle)
        self.deadline = None

    def messages(self, frames, now):
        # Queue drain approximates the last PMD.Bits.confirm; interleaver
        # latency separates those instants. 400 ms in data symbols (Table 7-17).
        if self.pending and self.deadline is None and not self.framer.overhead.messages:
            self.deadline = now+1600
        if self.pending and self.deadline is not None and now >= self.deadline:
            self.pending = None
            self.timeouts += 1
        for priority, response, _, body in frames:
            if priority != 1 or len(body) < 2 or body[0] != 1 or self.framer is None:
                continue
            if response:
                if (self.pending and len(body) == 3 and
                        body[1] == (0x81 if self.pending.framing == self.rx.framing else 0x83)):
                    self.pending = None
                    self.rejected += 1
                continue
            kind = body[1]
            if kind not in (1, 3):
                continue
            if self.offer or self.tx_next:
                reason = 1
            elif kind == 3 and not self.sra:
                reason = 3
            else:
                try:
                    self.offer = parse(self.tx, body, self.plus,
                                       'up' if self.direction == 'down' else 'down', self.sra)
                    continue
                except ValueError:
                    reason = 2
            self.response_toggle ^= 1
            self.framer.overhead.send(bytes([1, 128+kind, reason]), response=True, toggle=self.response_toggle)
        frames.clear()

    def flag_tx(self):
        if not self.offer:
            return False
        self.tx_next, self.offer = self.offer, None
        return True

    def flag_rx(self):
        self.rx_next, self.pending = self.pending, None

    def advance(self, transmitting, now, engine):
        """§8.16.2: second downstream or fifth upstream symbol after the flag."""
        params = self.tx_next if transmitting else self.rx_next
        down = (self.direction == 'down') != transmitting
        if not params or now % 68 != (1 if down else 4):
            return
        # §7.11.1.2: L only. Preserve partial octets, codewords, CRC and ATM state.
        engine.config = params.framing
        engine.paths[0].path = params.framing.paths[0]
        if transmitting:
            self.tx, self.tx_next = params, None
            self.tx_changes.append(now)
        else:
            if params.framing.bits != self.rx.framing.bits:
                self.rate_changes.append((now, float(params.framing.paths[0].net_rate())/1000))
            self.rx, self.rx_next = params, None
            self.rx_changes.append(now)
