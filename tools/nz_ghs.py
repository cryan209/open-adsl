"""Fixed-profile NZ ATM G.hs bench: transactions C then B over A43 PCM.

Only accepts the canonical fields generated here. Not a general G.994.1 parser.
"""
from dataclasses import dataclass

import ghs_pcm
from ghs_negotiation import Message, encode
from tools import loop_reach
from tools.nz_training import Capability

ACK = encode(Message.ACK)
MORE = b'\x11\x01'  # ACK(2), version 1
MR = b'\x01\x01'
MODES = ('gdmt', '2', 'L1', 'L2', '2+')


@dataclass(frozen=True)
class Offer:
    modes: tuple
    cap: Capability = None

    def __post_init__(self):
        if self.modes != tuple(m for m in MODES if m in self.modes):
            raise ValueError('expected modes in selector order')
        if ('2+' in self.modes) != (self.cap is not None):
            raise ValueError('ADSL2+ requires a path capability')


def rate(kbps, unit):
    return bytes(divmod(kbps // unit, 64))


def block(plus, masks, cap, select):
    """Single ATM bearer, policy ZERO, 6 kbit/s overhead, 8 ms, INP 2."""
    unit = 8 if plus else 4
    maximum = min(24000, cap.max_kbps) if plus else 16000
    # G.994.1 Tables 11.30 and 11.44: empty NPar(2), SPar(2), children.
    data = bytearray((0x40, 32 if masks else 0))
    data.extend((3, 0x4c) if select else (15, 12, 0x43))
    if masks:
        data.extend((masks, 0x41))  # non-overlapped downstream
    data.extend((0x45, 0x45))
    if not select:
        data.extend((8, 0x40, 8, 0x40))  # one ATM TPS-TC per direction
    for ceiling in (maximum, 1200):
        # K.15/K.16: min, max, reserve, delay, BER 1e-7 + INP code 3, CI.
        data.extend(rate(32, unit) + rate(ceiling, unit) + bytes((0, 0, 8, 14, 0, 0x41)))
    if not select:
        data.extend(cap.encode() if plus else rate(16000, unit) + bytes((15, 16, 0, 0x40)))
        data.extend(rate(1200, unit) + b'\x4e')  # upstream D0 through 64
    data[-1] |= 0x80
    return bytes(data)


def message(kind, offer):
    """CLR advertises both L masks or neither. CO restricts CL to its choice."""
    modes = offer.modes
    if kind not in (Message.CLR, Message.CL, Message.MS):
        raise ValueError('not a parameter message')
    masks = int('L1' in modes) + 2*int('L2' in modes)
    if kind == Message.CLR:
        if masks and (masks != 3 or '2' not in modes):
            raise ValueError('Annex L CLR requires Annex A and both upstream masks')
    elif len(modes) > 1:
        raise ValueError('one selected mode only')
    select = kind == Message.MS
    header = encode(kind)[:-1]  # reuse G.hs header, I field and standard NPar(1)
    selectors = bytearray(1)
    payload = bytearray()
    if 'gdmt' in modes:
        selectors[0] = 1
        payload.append(0xd2 if select else 0xd3)
    for plus, index, present in ((False, 2, masks or '2' in modes), (True, 3, '2+' in modes)):
        if present:
            selectors.extend(bytes(index-len(selectors)) + b'\x01')
            payload.extend(block(plus, 0 if plus else masks, offer.cap, select))
    selectors[-1] |= 0x80
    return header + selectors + payload


def parse(kind, data):
    """Decode the known profile, rejecting any inconsistent child or delimiter."""
    offset = len(encode(kind))-1
    end = data.find(b'\x81', offset, offset+4)
    if end < 0:
        modes = ()
    else:
        bits = data[offset:end+1]
        modes = ('gdmt',) if bits[0] & 1 else ()
        if len(bits) >= 3 and bits[2] & 1:
            pos = end+1+len(modes)
            if len(data) <= pos+5:
                raise ValueError('truncated ADSL2 block')
            if data[pos+1] & 32:
                mask = data[pos+(4 if kind == Message.MS else 5)]
                modes += ('2', 'L1', 'L2') if mask == 3 else (f'L{mask}',)
            else:
                modes += ('2',)
        if len(bits) == 4:
            modes += ('2+',)
    cap = None
    if '2+' in modes:
        if kind == Message.MS:
            raise ValueError('verify MS against CL, not as a capability list')
        cap = Capability.decode(data[-9:-3])  # followed by fixed upstream child
    offer = Offer(modes, cap)
    if data != message(kind, offer):
        raise ValueError('unsupported or malformed NZ capability list')
    return offer


class Transaction:
    modes = 'A'  # physical G.hs carrier set only

    def __init__(self, offer=None, choose=None):
        self.local, self.choose = offer, choose
        self.state = 'idle'
        self.trace = []
        self.frames = []
        self.selected = None
        self.prefix = self.tail = b''

    def start(self, now):
        if self.choose:
            self.state = 'clr'
            return ()
        self.state = 'cl'
        clr = message(Message.CLR, self.local)
        self.tail = clr[64:]
        return (clr[:64],)

    def receive(self, now, segment):
        self.frames.append((now, segment))
        if not 1 <= len(segment) <= 64:
            raise ValueError('invalid segment length')
        if self.state == 'clr':
            # Only CLR can exceed 64 in this profile. Both ADSL2 selectors
            # mean another segment, even if byte 64 itself ends a child.
            if not self.prefix and len(segment) == 64 and segment[15:17] == b'\x01\x81':
                self.prefix = segment
                return (MORE,)
            peer = parse(Message.CLR, self.prefix + segment)
            mode = self.choose(peer)
            if mode is not None and mode not in peer.modes:
                raise ValueError('unadvertised choice')
            self.selected = Offer((mode,) if mode else (), peer.cap if mode == '2+' else None)
            self.state = 'cap_ack'
            return (message(Message.CL, self.selected),)
        if self.state == 'cl':
            if self.tail:
                if segment != MORE:
                    raise ValueError('expected ACK(2)')
                tail, self.tail = self.tail, b''
                return (tail,)
            selected = parse(Message.CL, segment)
            if not set(selected.modes) <= set(self.local.modes) or (selected.cap and selected.cap != self.local.cap):
                raise ValueError('incompatible CL')
            self.selected = selected
            self.state = 'ms'
            return ACK, MR
        if self.state == 'cap_ack' and segment == ACK:
            self.state = 'mr'
            return ()
        if self.state == 'mr' and segment == MR:
            self.state = 'ack'
            return (message(Message.MS, self.selected),)
        if self.state == 'ms' and segment == message(Message.MS, self.selected):
            self.state = 'wait_cleardown'
            return (ACK,)
        if self.state == 'ack' and segment == ACK:
            self.state = 'send_cleardown'
            return ()
        raise ValueError(f'unexpected segment in {self.state}')


def exchange(loop, offer, choose, noise=-140, seed=1):
    remote, central = Transaction(offer), Transaction(choose=choose)
    r = ghs_pcm.Modem('r', None, transaction=remote)
    c = ghs_pcm.Modem('c', None, transaction=central)
    samples = loop_reach.exchange(loop, noise, seed, r, c, seconds=9)
    if not samples or remote.selected is None or remote.selected != central.selected:
        raise RuntimeError(f'G.hs incomplete: R={remote.state} C={central.state}')
    frames = sorted((ms, side, frame) for side, tx in [('C', central), ('R', remote)]
                    for ms, frame in tx.frames)
    return remote.selected, frames, samples
