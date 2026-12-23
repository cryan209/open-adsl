"""Run 14-POTS 3 50 0 G.hs DSP routines without booting the board."""
import argparse
import hashlib
import math
import re
import struct
from pathlib import Path

from .activation import bin_value
from .ti_stm import parse, disassemble

RX, DET, LINE = 0x8000b778, 0x8000bb28, 0x80010000
MOD, FIFO, PORT = 0x80012300, 0x80012400, 0x80012800
PARSER = 0x80014000
MASK = 0xffffffff


def signed(x, n=32):
    half = 1 << (n - 1)
    return (x + half) % (2 * half) - half


def decode(im):
    ranges = [(0xc360, 0xbc), (0xc8a8, 0xca0), (0x151e0, 0xb0),
              (0x156f0, 0xd94), (0x1ca00, 0xe0), (0x15290, 0x410), (0x1a708, 0x58), (0x294, 0x2c), (0x200, 0x30)]
    return decode_ranges(im, ranges)


def decode_ranges(im, ranges):
    code = {}
    for line in (line for start, size in ranges for line in disassemble(im, start, size)):
        pc, word = (int(x, 16) for x in line.split()[:2])
        asm = line[21:].replace('||', '').split(';')[0].strip().lower()
        cond, op, args = re.fullmatch(r'(?:\[(...)\] )?(\w+)(?:\.\w+)?\s*(.*)', asm).groups()
        # Capstone prints the local file for these cross-path shifts.
        if pc in (0x858c, 0xc964, 0xc9b0, 0x1b728, 0x10344, 0x1040c, 0xe5cc, 0x1c700, 0x1359c, 0x138e0, 0x13a2c):
            args = 'a' + args[1:]
        if pc in (0x95bc, 0x95dc, 0x9674, 0x1c884, 0x103e8, 0x132e4, 0x132f4, 0x13310, 0x13384, 0x13668, 0x13674, 0x13680):
            args = 'b' + args[1:]
        # Capstone loses the register pair on NEG (SUB 0, long, long).
        if pc == 0x17c10:
            args = 'a7:a6, a7:a6'
        code[pc] = word & 1, cond, op, args.split(', ') if args else []
    return code


class Probe:
    def __init__(self, im, centre=17):
        self.im = im
        self.code = decode(im)
        self.indicator_registers = {}
        self.mem = bytearray(0x20000)
        self.mem[0x7ac:0x7d0] = im.read(0x800007ac, 36)
        self.mem[0x10027] = self.centre = centre
        self.mem[0x10003] = 1
        self.blocks = 0
        self.events = []
        self.done = False
        self.tx_blocks = 0
        self.mod_blocks = 0
        self.rx_blocks = 0
        self.rx_octets = bytearray()
        self.notices = []
        self.memory(PORT + 60, 4, MOD)
        self.memory(0x80000000, 4, PORT)
        self.mod_octets = []
        self.frames = []
        self.memory(PORT + 72, 4, PORT + 128)
        self.tx_control = None
        self.execute(setup=True)

    def memory(self, addr, size=4, value=None):
        if addr in (0x4000a8, 0x4000b0) and size == 4 and value is None:
            return self.indicator_registers[addr]
        if addr in (0x400094, 0x400174) and size == 4 and value is not None:
            self.indicator_registers[addr] = value
            return
        off = addr - 0x80000000
        if not 0 <= off <= len(self.mem)-size or off % size:
            raise ValueError(hex(addr))
        if value is None:
            return int.from_bytes(self.mem[off:off+size], 'little')
        self.mem[off:off+size] = (value & MASK).to_bytes(4, 'little')[:size]

    def measure(self, samples, *, centre_only=False):
        if len(samples) != 256:
            raise ValueError("expected one grid period")
        pcm = [min(32767, max(-32768, round(x*8192))) for x in samples[::4]]
        k = self.centre
        bins = (k,) if centre_only else {6, 8, 10, 17, k, k-2, k+2}
        for i in bins:
            v = bin_value(pcm, i)
            struct.pack_into('<ii', self.mem, 0x11000+8*i, int(v.real), int(v.imag))

    def __call__(self, samples):
        if len(samples) != 256:
            raise ValueError('expected 256 samples at 1104000 Hz')
        if self.done:
            return 0
        self.measure(samples)
        self.blocks += 1
        # Synthetic monotonic tick for the shared confirmation routine.
        self.memory(0x80000038, 4, self.blocks)
        return self.execute()

    def c_tones(self):
        """Execute the C_TONES state handler and render the board's carrier map."""
        return self.render(self.execute(transmit=True))

    def frame(self, segment):
        """Run the firmware frame builder in a separate staging queue."""
        if not 1 <= len(segment) <= 255:
            raise ValueError('expected 1 to 255 G.hs segment bytes')
        self.mem[0x13000:0x13000+len(segment)] = segment
        self.execute(frame_length=len(segment))
        size = self.memory(0x80013200 + 12, 2)
        if not len(segment)+2 <= size <= 2*(len(segment)+2):
            raise ValueError(f'invalid D50 queue length {size}')
        body = bytes(self.mem[0x13450:0x13450+size])
        self.frames.append((bytes(segment), body))
        # 0x15290 queues only the escaped body. The bench schedules idle flags.
        return b'~~~' + body + b'~~'

    def modulate(self, next_octet):
        """Run one grid period. Supply framed bytes at firmware octet boundaries."""
        if self.memory(MOD + 2, 2) == 8 and self.memory(MOD, 2) == 0:
            octet = next_octet()
            if octet is None:
                return (0.0,) * 256
            self.mod_octets.append(octet)
            # Leave the initial GALF and subsequent idle fill to the DSP.
            if octet != self.memory(MOD + 10, 2):
                self.memory(FIFO + 80, 1, octet)
                self.memory(MOD + 12, 2, 1)
                self.memory(MOD + 14, 2, 0)
        address = self.execute(transmit=True, modulate=True)
        self.mod_blocks += 1
        return self.render(address)

    def render(self, address):
        if address != 0x80012000:
            raise ValueError(hex(address))
        words = struct.unpack_from('<256H', self.mem, address-0x80000000)
        self.tx_blocks += 1
        if self.tx_blocks == 1 or words != self.tx_words or self.tx_control != self.last_control:
            self.tx_words = words
            self.last_control = self.tx_control
            self.carriers = tuple(i for i, w in enumerate(words) if w == 0xc000)
            if set(words) - {0xc000, 0xc0c0} or self.tx_control[0] != 1:
                raise ValueError((set(words), self.tx_control))
            # Model the board at bench level. The sign follows the phase word
            # also negated by the G.hs modulator at 0x1565c.
            level = signed(self.tx_control[1], 16) / (3 * 0x1a96)
            self.wave = tuple(level * sum(math.cos(math.tau*k*n/256) for k in self.carriers)
                              for n in range(256))
        return self.wave

    def demodulate(self, samples):
        """Feed one upstream FFT bin to 14-POTS and return its octet or None."""
        self.measure(samples, centre_only=True)
        result = self.execute(demod=True)
        self.rx_blocks += 1
        if result != MASK:
            self.rx_octets.append(result)
            return result

    def receive(self, samples):
        """Run C_DPSK, including the demodulator and DSP event ring producer."""
        self.measure(samples, centre_only=True)
        self.execute(parser=True)
        self.rx_blocks += 1
        segment = None
        cursor = self.memory(PORT + 0x2da, 1)
        while cursor != self.memory(PORT + 0x2db, 1):
            slot = PORT + 0x35c + 8*cursor
            event = self.memory(slot, 1)
            length = self.memory(slot + 1, 1)
            self.notices.append((self.rx_blocks, event, length, self.memory(PARSER + 0xcc, 2)))
            if event == 15:
                source = self.memory(PORT + 0x2a8)
                if not 1 <= length <= 80:
                    raise ValueError('invalid DSP frame length')
                segment = bytes(self.memory(source+i, 1) for i in range(length))
            cursor = (cursor + 1) % 16
            self.memory(PORT + 0x2da, 1, cursor)
        return self.last_octet, segment

    def execute(self, setup=False, transmit=False, modulate=False, frame_length=None, demod=False, parser=False, training=None, allocation=None):
        old = self.memory(RX, 2)
        r = {f'{side}{i}': 0 for side in 'ab' for i in range(16)}
        r.update(a4=int(self.blocks == 1), b4=RX, a6=DET, b6=LINE,
                 csr=0, b8=0x80011000, b14=0x800004d8, b3=MASK, b15=0x8001fff0)
        pc = 0xcb8c
        if setup:
            pc = 0xc8a8
            r.update(a4=1, b4=DET, a6=RX, b6=0x80011000, a8=self.centre)
        if transmit:
            pc = int.from_bytes(self.im.read(0x80017db8, 4), 'little')
            r.update(a4=int(self.tx_blocks == 0), b4=0x80012200, b8=0x80012000)
        if modulate:
            pc = 0x15588
            r.update(a4=int(self.mod_blocks == 0), b4=MOD, a6=FIFO, a8=PORT)
        if frame_length is not None:
            pc = 0x15290
            r.update(a4=frame_length, b4=0x80013000, a6=0x80013400, b6=0x80013200)
        if demod:
            pc = 0x156f0
            r.update(a4=int(self.rx_blocks == 0), b4=0x80014000, a6=self.centre, b6=0x80011000)
        if parser:
            pc = 0x15bc4
            r.update(a4=int(self.rx_blocks == 0), b4=PARSER, a8=PORT, a10=PORT)
            self.last_octet = None
        if training:
            pc, first = training
            if pc not in self.code:
                self.code.update(decode_ranges(self.im, [
                    (0x17b14, 0x208), (0x181c0, 0xd0), (0x18360, 0xbbc),
                    (0x30c, 0x184), (0x490, 0x50), (0x230, 0x1c),
                    (0x18290, 0x38), (0x1bb20, 0x26c), (0x1c420, 0x274), (0x1bd8c, 0x178),
                    (0x1a9cc, 0x3cc), (0x1c700, 0xc0), (0xe4b8, 0x3a8), (0x1cc60, 0xc0),
                    (0x101d4, 0x46c), (0x123c4, 0x67c), (0xece8, 0x840), (0x1ba34, 0x7c), (0x1b5fc, 0xa4),
                    (0x8860, 0x50), (0x84d4, 0x160), (0x9330, 0x7c), (0x95a4, 0x21c), (0x9a08, 0x49c),
                    (0x12a40, 0x12e0), (0x11500, 0x704), (0xe060, 0x164), (0xe434, 0x84),
                    (0xe878, 0x408), (0x1a5e0, 0x128), (0x1a760, 0x134), (0x1bab0, 0x64), (0x1b748, 0xe8),
                    (0x11360, 0x190), (0x1c860, 0x1a0),
                    (0xfb00, 0x6d4), (0x1a894, 0x138),
                    (0x1774c, 0x3c8), (0x1bf04, 0x11c), (0xbd78, 0x5e8),
                    (0x504, 0x3c), (0x834, 0x6c), (0x1b6e8, 0x60)]))
            r.update(a4=int(first), b4=0x80015400 if pc == 0xbd78 else 0x80015000, a8=PORT, a10=PORT, b8=0x80012000)
            if pc in (0x11360, 0x1ab90, 0x181c0, 0x18710):
                r.update(b8=0x80011000)
            if pc in (0xe0a8, 0x181c0, 0x18710):
                r.update(b4=0x80015400)
            if pc == 0x8860:
                # Late-frame TX indicator service, line zero.
                r.update(a0=0x5d, a2=PORT, a5=53, a6=0x25, a11=0x400000, b10=0)
            if pc == 0x84d4:
                # Line zero, data frame (sync takes the 0x872c path).
                r.update(a0=0x400000, a5=PORT, b5=0x800086a0, b6=0, b0=0, b10=0)
            if pc == 0x11580:
                gap, cap = allocation
                r.update(a4=0x80018000, b4=MASK, a6=gap, b6=0x80018100,
                         a10=0x80018200, b8=0x80018204, b10=7, a12=31, b12=cap)
                self.memory(r['b15']+4, 1, 0)
        pending = {}
        cycle = 0

        def read(s):
            if ':' in s:
                h, l = s.split(':')
                return (r[h] & 255) << 32 | r[l]
            return r[s] if s in r else int(s, 0)

        # Packet operands see the old registers. Results retire after 1 cycle,
        # multiplies after 2, loads after 5 and branch targets after 6.
        def put(dst, v, delay=1):
            if ':' in dst:
                h, dst = dst.split(':')
                put(h, v >> 32, delay)
            pending.setdefault(cycle+delay, {})[dst] = v & MASK

        limit = 8000 if pc in (0xece8, 0x126a8, 0xe4b8) else 2000
        while cycle < limit + 64*(frame_length or 0):
            if pc == 0x8c44 and training and training[0] == 0x8860:
                return self.indicator_registers[0x400174]
            if pc == 0x8634 and training and training[0] == 0x84d4:
                return self.memory(0x800086c0, 2)
            if pc == MASK:
                if transmit or demod or parser or training:
                    return r['a4']
                if setup or frame_length is not None:
                    return
                new = self.memory(RX, 2)
                if old != new or r['a4']:
                    self.events.append((self.blocks, old, new, r['a4']))
                self.done = new == 7 and r['a4'] == 2
                return r['a4']
            if pc == 0x15e28 and r['a4'] != MASK:
                self.last_octet = r['a4']
                self.rx_octets.append(self.last_octet)
            if training and pc in (0x7bb4, 0x7f94, 0x7d9c, 0x98ec, 0x97c0, 0x18a0, 0x8078, 0x9470):
                pc = r['b3']
                continue
            if pc == 0x17b14 and training and training[0] == 0x1ab90:
                r["a4"] = 0
                pc = r["b3"]
                continue
            # Model word fill, ignore analogue gain writes and capture log labels.
            if pc in (0x280, 0x80e4, 0x8e80, 0x7aa0) or (pc == 0x9ba8 and r["a4"] != 4):
                if pc == 0x9ba8:
                    self.tx_control = r['a4'], r['b4']
                if pc == 0x280:
                    base, count = r['a4'], r['b4']
                    assert (base, count) in ((DET, 14), (DET+256, 64), (DET+512, 64), (0x80019a00, 32))
                    for i in range(count):
                        self.memory(base+4*i, 4, 0)
                if pc == 0x8e80:
                    self.events.append((self.blocks, self.im.read(r['a4'], 8)))
                pc = r['b3']
                continue
            # A parallel load reads the pre-store value (timing loop 0x15a60).
            stores = []
            more = True
            ticks = 1
            while more:
                more, pred, op, args = self.code[pc]
                pc += 4
                if pred and bool(r[pred[1:]]) == (pred[0] == '!'):
                    continue
                if op == 'nop':
                    ticks = max(ticks, int(args[0], 0)) if args else ticks
                    continue
                if op == 'b':
                    put('pc', read(args[0]), 6)
                    continue
                dst = args[-1]
                if op[:2] in ('ld', 'st'):
                    load = op.startswith('ld')
                    addr = args[0] if load else dst
                    pre, base, post, idx = re.fullmatch(r'\*([+-]*)(\w+)([+-]*)\[(\w+)\]', addr).groups()
                    size = dict(w=4, h=2, hu=2, bu=1, b=1)[op[2:]]
                    delta = read(idx)*size*(-1 if '-' in pre+post else 1)
                    a = r[base] + (0 if post else delta)
                    if post or pre in ('++', '--'):
                        put(base, r[base] + delta)
                    if load:
                        x = self.memory(a, size)
                        put(dst, signed(x, 16) if op == 'ldh' else x, 5)
                    else:
                        stores.append((a, size, read(args[0])))
                    continue
                x = read(args[0])
                y = read(args[1]) if len(args) > 2 else 0
                if op == 'zero':
                    v = 0
                elif op in ('mv', 'mvk', 'mvc'):
                    v = x
                elif op == 'set':
                    v = x | ((1 << (read(args[2])+1)) - (1 << y))
                elif op == 'not':
                    v = ~x
                elif op == 'or':
                    v = x | y
                elif op == 'neg':
                    v = -x
                elif op == 'mvklh':
                    v = x << 16 | (r[dst] & 65535)
                elif op == 'addk':
                    v = x + r[dst]
                elif op in ('add', 'addu'):
                    if op == 'add' and ':' in dst:
                        x = signed(x)
                        if ':' not in args[1]:
                            y = signed(y)
                    v = x+y
                elif op == 'abs':
                    v = min(abs(signed(x)), 0x7fffffff)
                elif op == 'lmbd':
                    v = 32 - (y if x & 1 else y ^ MASK).bit_length()
                elif op == 'norm':
                    v = 31 - (x if signed(x) >= 0 else x ^ MASK).bit_length()
                elif op == 'addah':
                    v = x + 2*y
                elif op == 'subc':
                    v = 2*(x-y)+1 if x >= y else 2*x
                elif op == 'subaw':
                    v = x - 4*y
                elif op == 'subah':
                    v = x - 2*y
                elif op == 'subab':
                    v = x - y
                elif op == 'addaw':
                    v = x+4*y
                elif op in ('sub', 'subu'):
                    v = x-y
                elif op == 'and':
                    v = x & y
                elif op == 'xor':
                    v = x ^ y
                elif op == 'shl':
                    v = x << y
                elif op == 'shru':
                    v = x >> y
                elif op == 'cmpeq':
                    v = (x & MASK) == (y & MASK)
                elif op == 'cmpgt':
                    v = signed(x) > signed(y, 40 if ':' in args[1] else 32)
                elif op == 'cmplt':
                    v = signed(x) < signed(y, 40 if ':' in args[1] else 32)
                elif op == 'cmpgtu':
                    v = x > y
                elif op == 'cmpltu':
                    v = x < y
                elif op in ('ext', 'extu'):
                    z = (x << y) & MASK
                    v = (signed(z) if op == 'ext' else z) >> read(args[2])
                elif op == 'shr':
                    v = signed(x, 40 if ":" in args[0] else 32) >> y
                elif op == 'sshl':
                    v = max(-2**31, min(2**31-1, signed(x) << y))
                elif op == 'ssub':
                    v = max(-2**31, min(2**31-1, signed(x)-signed(y)))
                elif op == 'sadd':
                    v = max(-2**31, min(2**31-1, signed(x)+signed(y)))
                elif op == 'mpyhslu':
                    v = signed(x >> 16, 16)*(y & 65535)
                elif op == 'mpylhu':
                    v = (x & 65535)*(y >> 16)
                elif op == 'mpyhlu':
                    v = (x >> 16)*(y & 65535)
                elif op in ('smpy', 'smpyhl', 'smpylh'):
                    a = signed(x >> (16 if op == 'smpyhl' else 0), 16)
                    b = signed(y >> (16 if op == 'smpylh' else 0), 16)
                    v = min(0x7fffffff, 2*a*b)
                elif op == 'smpyh':
                    v = min(0x7fffffff, 2*signed(x >> 16, 16)*signed(y >> 16, 16))
                elif op == 'sub2':
                    v = ((x-y) & 65535) | ((x & 0xffff0000) - (y & 0xffff0000))
                elif op == 'mpyh':
                    v = signed(x >> 16, 16)*signed(y >> 16, 16)
                elif op == 'mpyus':
                    v = (x & 65535)*signed(y, 16)
                elif op == 'mpysu':
                    v = signed(x, 16)*(y & 65535)
                elif op == 'mpyu':
                    v = (x & 65535)*(y & 65535)
                elif op in ('mpy', 'mpyhl', 'mpylh'):
                    v = signed(x >> (16 if op == 'mpyhl' else 0), 16)*signed(y >> (16 if op == 'mpylh' else 0), 16)
                else:
                    raise ValueError(op)
                put(dst, v, 2 if op.startswith(('mpy', 'smpy')) else 1)
            for store in stores:
                self.memory(*store)
            for _ in range(ticks):
                cycle += 1
                updates = pending.pop(cycle, {})
                pc = updates.pop('pc', pc)
                r.update(updates)
        raise RuntimeError(hex(pc))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stm', type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--pcm', type=Path, help='little-endian float32 upstream, 1104000 Hz')
    source.add_argument('--rom', type=Path, help='M1122 Gx1x2230.R04')
    parser.add_argument('--mute-tones', action='store_true', help='silence only D50 C-TONES')
    parser.add_argument('--oam', type=Path, help='10-OAM dmt8a4oa.stm for native central negotiation')
    parser.add_argument('--profile', type=int, choices=(0, 4), default=4,
                        help='OAM line configuration bits at +0x88 (4 for G.dmt, 0 for mixed)')
    parser.add_argument('--training', action='store_true', help='continue through hybrid G.dmt training')
    parser.add_argument('--bulk', action='store_true', help='send numbered AAL5 packets at the R04 loopback rates')
    parser.add_argument('--superframes', type=int, default=3, help='SHOWTIME superframes per direction')
    parser.add_argument('--native-rbg', action='store_true',
                        help='use D50 R-CRC5 and mapper with independent sync gain')
    parser.add_argument('--rms-pilot', action='store_true', help='correct M1122 pilot before CRC generation')
    parser.add_argument('--mute-reverb1', action='store_true', help='mute only C-REVERB1 on the wire')
    clock = parser.add_mutually_exclusive_group()
    clock.add_argument('--statistics-period-ms', type=int, choices=(17, 500, 1000), default=1000,
                       help='assumed M1122 statistics interval in ms (default 1000)')
    clock.add_argument('--statistics-superframes', type=int, metavar='N',
                       help='post M1122 statistics every N received superframes')
    parser.add_argument('--crc-fault', choices=('up', 'down', 'both'), default='',
                        help='invert the first populated SHOWTIME CRC in the selected direction')
    parser.add_argument('--corrupt', choices=('C-RATES1', 'C-MSG1'),
                        help='invert one outgoing payload symbol without updating the CRC')
    args = parser.parse_args()
    if args.statistics_superframes is not None:
        from performance import SUPERFRAME_MS
        if args.statistics_superframes < 1:
            parser.error('--statistics-superframes must be positive')
        args.statistics_period_ms = args.statistics_superframes * SUPERFRAME_MS
    if args.crc_fault and (not args.native_rbg or args.superframes < 2):
        parser.error('--crc-fault needs --native-rbg and at least two superframes')
    if args.bulk and not args.training:
        parser.error('--bulk requires --training')
    if args.superframes < 1:
        parser.error('--superframes must be positive')
    if args.corrupt and not args.training:
        parser.error('--corrupt requires --training')
    if args.mute_reverb1 and not args.training:
        parser.error('--mute-reverb1 requires --training')
    if args.training and not args.oam:
        parser.error('--training requires --oam')
    if args.native_rbg and not args.training:
        parser.error('--native-rbg requires --training')
    if args.rms_pilot and not args.training:
        parser.error('--rms-pilot requires --training')
    transaction = None
    if args.oam:
        if not args.rom:
            parser.error('--oam requires --rom')
        from .oam_ghs import OamTransaction
        transaction = OamTransaction(args.oam.read_bytes(), args.profile)
    data = args.stm.read_bytes()
    if hashlib.sha256(data).hexdigest() != 'aa77bd4b9f21b435707afc254194bfdd80a88f08a1ddf87ca575d741ad72fe3d':
        parser.error('expected 14-POTS 3 50 0 dmt8a4co.stm')
    probe = Probe(parse(data))

    if transaction:
        transaction.attach_dsp(probe)

    def detect(block):
        return probe(block) == 2 and probe.memory(RX, 2) == 6

    def transmit():
        samples = probe.c_tones()
        return (0.0,) * len(samples) if args.mute_tones else samples

    try:
        if args.rom:
            from tools.nokia.ghs import late_slot1, pcm_transaction
            from ghs_pcm import NegotiationTimeout
            try:
                remote, central = pcm_transaction(
                    late_slot1(args.rom.read_bytes()), gain=-0.7, noise=0.002,
                    reverse_gain=0.8, reverse_delay=511,
                    central_request_detector=detect, central_tones=transmit, central_modulator=probe.modulate,
                    central_encoder=probe.frame, central_transaction=transaction,
                    central_frame_receiver=probe.receive)
            except NegotiationTimeout as exc:
                raise SystemExit(str(exc)) from None
            print(remote.startup.trace)
            print(remote.mode, central.startup.trace, remote.negotiation.trace)
            if args.training:
                from tools.nokia.training import run
                from .training import Training
                from gdmt_init import Profile
                down, up = bytes(range(256)), bytes(reversed(range(256)))
                if args.bulk:
                    # Six cells per packet. Leave room for cell acquisition and pipeline delay.
                    n = max(1, args.superframes-2)
                    down = tuple(i.to_bytes(4, "big")+down[4:] for i in range(48*n))
                    up = tuple(i.to_bytes(4, "big")+up[4:] for i in range(3*n))
                else:
                    down, up = (down,), (up,)
                profile = Profile(crc_fault=args.crc_fault, showtime_superframes=args.superframes, aal5_down=down, aal5_up=up,
                                  faults=frozenset([args.corrupt] if args.corrupt else []))
                dsp = Training(probe, mute_first=args.mute_reverb1, native_rbg=args.native_rbg, oam=transaction)
                try:
                    result, pilot = run(late_slot1(args.rom.read_bytes()), native_dispatch=True,
                                        handshake=(remote, central), central_training_dsp=dsp, profile=profile,
                                        rms_pilot=args.rms_pilot, native_indicators=args.native_rbg,
                                        statistics_period_ms=args.statistics_period_ms)
                    print("Native MEDLEY", pilot.medley.symbols, pilot.medley.selections)
                    print("Acquired", pilot.acquisition.confirmed, "cutback", dsp.cutback)
                    if hasattr(pilot, "bigi") and 6 in pilot.bigi.probes:
                        reply = pilot.bigi.probes[6].reply
                        print("R-B&G original, wire, RMS", reply.original_pilot_gain, reply.pilot_gain, reply.rms_gain)
                    if result.showtime:
                        if result.downstream["aal5_packets"] != down or result.upstream["aal5_packets"] != up:
                            raise RuntimeError("AAL5 payload mismatch")
                        if args.native_rbg:
                            indicators = pilot.supervisor.indicators
                            print("M1122 SACHEM RX/TX", indicators.routes(indicators.RX),
                                  indicators.routes(indicators.TX), "FEBE", indicators.sent)
                            if (indicators.checked, indicators.errors) != (result.downstream["crc_checked"],
                                                                          result.downstream["crc_errors"]):
                                raise RuntimeError("M1122 CRC comparator mismatch")
                            stats = pilot.supervisor.statistics
                            print("M1122 statistics period (ms)", stats.period_ms,
                                  "first 17 sample syncs", stats.sample_syncs[:17])
                            print("M1122 ARM CRC-I intervals/errors", len(stats.samples), sum(stats.samples),
                                  "pending errors", stats.pending_errors)
                            if sum(stats.samples) + stats.pending_errors != indicators.errors:
                                raise RuntimeError("M1122 ARM statistics mismatch")
                            counters = transaction.read_counters()
                            print("D50 received IB", [word.hex() for word in transaction.indicator_words])
                            print("D50 ARM events", [msg.hex() for msg in transaction.alarm_messages])
                            print("D50 ARM febe-i/f crc-i/f ffec-i/f fec-i/f", counters)
                            # ARM validates the preceding word on the next bank.
                            # Allow the initial fault time to return over the line.
                            if args.superframes >= 5 and counters[:2] != (result.downstream["crc_errors"], 0):
                                raise RuntimeError("D50 ARM far-end count disagrees with downstream CRCs")
                            if counters[2:4] != (result.upstream["crc_errors"], 0):
                                raise RuntimeError("D50 ARM and receiver CRC counts disagree")
                            if args.crc_fault:
                                for direction, stats in (("up", result.upstream), ("down", result.downstream)):
                                    if stats["crc_errors"] != int(args.crc_fault in (direction, "both")):
                                        raise RuntimeError(f"unexpected {direction} CRC count")
                        print("Verified AAL5 bytes down/up", len(down)*256, len(up)*256)
                        for name, stats in (("down", result.downstream), ("up", result.upstream)):
                            print(name, {key: stats[key] for key in ("frames", "cells", "crc_checked", "crc_errors", "corrected",
                                  "uncorrectable", "hec_errors", "aal5_errors")})
                    print("Training", result.central, result.remote, result.rates,
                          result.central_reason, result.remote_reason, result.trace[-6:])
                finally:
                    if dsp.rbg_status is not None:
                        print("D50 R-CRC5 status", dsp.rbg_status, "pilot", getattr(dsp, "rbg_pilot", None),
                              "sync", getattr(dsp, "rbg_sync", None))
                    print("D50 TX/RX symbols", dsp.tx_symbols, dsp.rx_symbols)
                    print("D50 board writes", getattr(dsp, "board", None))
                    if hasattr(dsp, "framer"):
                        print("D50 framing", dsp.framer.words)
                        print("D50 CRC periods TX/RX", dsp.framer.tx_crc.completed, dsp.framer.rx_crc.completed)
                    print("D50 data mode", dsp.data_control, "online", dsp.online)
                    print("D50 final", dsp.final_frames)
                    print("D50 C-B&G", dsp.bg.hex())
                    print("D50 R-MEDLEY", dsp.rx_medley, "symbols")
                    print("D50 message bits", len(dsp.message_bits), "CRC bytes", dsp.checksums)
                    print("D50 training", dsp.calls, dsp.buffers, dsp.count, dsp.gains)
        else:
            for block in struct.iter_unpack('<256f', args.pcm.read_bytes()):
                detect(block)
    finally:
        print('DSP queue', probe.notices)
        print('RX', probe.rx_blocks, 'blocks', len(probe.rx_octets), 'octets', probe.rx_octets[:130].hex())
        if transaction:
            print('OAM', transaction.trace, transaction.selection)
        for segment, body in probe.frames:
            print('GhsXFram', segment.hex(), '->', body.hex())
        if probe.tx_blocks:
            print('C-TONES', probe.tx_blocks - probe.mod_blocks, probe.carriers, 'DBPSK', probe.mod_blocks, 'octets', len(probe.mod_octets))
        print(probe.blocks, probe.events[:30])
