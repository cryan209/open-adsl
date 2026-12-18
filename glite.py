"""G.992.2 (06/1999) split-spectrum G.lite: sampled fast-retrain messages and data.

Known symbol boundaries, separate directions, preinstalled profiles. This samples
FR1, MEDLEY-FR, FR2 and restarted SHOWTIME, not the whole §12 state machine.
"""
import argparse
from dataclasses import dataclass
import math
import random

import aal5
import atm
import bitloading
import dmt
import g9961
import gdmt_data as data
import gdmt_messages as msg
from gdmt_training import prd, pru, qam4_bins


SIZE = {'down': 256, 'up': 64}
TONES = {'down': tuple(range(33, 128)), 'up': tuple(range(7, 32))}
ORDER = {d: tuple(k for k in tones if k != 64) for d, tones in TONES.items()}
NOMINAL = {'down': -40, 'up': -38}
REVERSE = bytes(int(f'{i:08b}'[::-1], 2) for i in range(256))


def pattern(direction, index=0, *, stride=512):
    """Sync/REVERB at index 0, continuous MEDLEY otherwise. See §11.9.6."""
    if stride not in (256, 512):
        raise ValueError('downstream MEDLEY stride must be 256 or 512')
    down = direction == 'down'
    seq = prd() if down else pru()
    start = index * (stride if down else 64)
    bits = [seq[(start+i) % (len(seq)-1)] for i in range(SIZE[direction])]
    points = qam4_bins(bits, TONES[direction])
    if down:
        points[64] = 1+1j
    return points


def recovery(direction):
    """§12.2 unprefixed RECOV bins; unit phase is a bench choice."""
    return {k: 1+1j for k in {'down': (64, 68), 'up': (20,)}[direction]}


def politeness(loss):
    """Table 25 uses strict inequalities. Saturate nonpositive estimates at 12 dB."""
    return 2*sum(loss <= i for i in range(1, 7))


def fr1(direction, down_db, up_db=0, truncate=False):
    """C (down) reports politeness; R (up) reports relative DS and absolute US."""
    if direction not in SIZE or (direction == 'down' and up_db):
        raise ValueError('only R-MSG-FR1 carries upstream cutback')
    if any(not isinstance(v, int) or v not in range(0, 63, 2) for v in (down_db, up_db)):
        raise ValueError('cutbacks must be 0..62 dB in steps of 2')
    return down_db//2 | int(bool(truncate)) << 5 | (up_db//2) << 8


def fr2(index, unknown=False):
    if index not in range(16):
        raise ValueError('profile must be in 0..15')
    return index | int(bool(unknown)) << 4


def message_bins(direction, word):
    """16 LSB-first message symbols followed by 16 CRC symbols, pilot unchanged."""
    reverb = pattern(direction)
    segue = {k: v if k == 64 else -v for k, v in reverb.items()}
    return [segue if bit else reverb for bit in msg.with_crc(msg.bits_of(word, 16))]


def receive(direction, symbols, reference):
    if len(symbols) != 32:
        raise ValueError('expected 32 FR symbols')
    bits = [int(sum((row[k]*reference[k].conjugate()).real for k in ORDER[direction]) < 0)
            for row in symbols]
    return msg.value_of(msg.check_crc(bits, 'Fast Retrain'))


@dataclass(frozen=True)
class Profile:
    direction: str
    payload: int  # bearer bytes per frame
    r: int
    s: int
    depth: int
    table: tuple

    def __post_init__(self):
        down = self.direction == 'down'
        if self.payload not in (range(2, 49) if down else range(1, 17)):
            raise ValueError('outside the required G.lite rate set')
        if (self.s not in (1, 2, 4, 8, 16) or self.r not in (0, 4, 8, 16) or self.r % self.s
                or (self.payload+1)*self.s+self.r > 255
                or self.depth not in ((1, 2, 4, 8, 16) if down else (1, 2, 4, 8))):
            raise ValueError('unsupported RS or interleaver geometry')
        if len(self.table) != SIZE[self.direction]//2-1 or any(
                e.bits and (e.bits == 1 or k not in ORDER[self.direction] or e.gain != bitloading.UNITY)
                for k, e in enumerate(self.table, 1)):
            raise ValueError('expected split, unity-gain, no single-bit tones')
        if sum(e.bits for e in self.table) != 8*self.framing().bytes:
            raise ValueError('bit map does not fill data frame')

    def framing(self):
        # §7.3.1: merged overhead, interleaved only. gdmt_data takes R/S.
        return data.framing(3, (0,), (self.payload,), int(self.direction == 'down'),
                            0, self.r//self.s, self.depth, self.s)

    def fits(self, snr, margin=6):
        return all(not e.bits or e.bits <= bitloading.tone_bits(snr[k], margin)
                   for k, e in enumerate(self.table, 1))


def bank(direction):
    """Two illustrative preinstalled B&G/FEC tables, not prescribed handset states."""
    rows = ((48, 8, 16, 94), (24, 4, 8, 48)) if direction == 'down' else ((16, 4, 8, 25), (8, 4, 4, 16))
    profiles = []
    for payload, r, depth, count in rows:
        b, extra = divmod(8*(payload+1+r), count)
        widths = {k: b + (j < extra) for j, k in enumerate(ORDER[direction][:count])}
        table = tuple(bitloading.Entry(widths.get(k, 0), bitloading.UNITY if k in widths or k == 64 else 0)
                      for k in range(1, SIZE[direction]//2))
        profiles.append(Profile(direction, payload, r, 1, depth, table))
    return profiles


class Wire:
    """Real IDFT/DFT at each direction's native clock; known window, white noise."""
    def __init__(self, direction, loop, noise, seed):
        self.direction = direction
        self.size = SIZE[direction]
        self.gain = {k: abs(loop.gain(k*4312.5)) for k in TONES[direction]}
        self.sigma = math.sqrt(self.size/2 * 10**((noise-NOMINAL[direction])/10))
        self.rng = random.Random(seed)
        self.cut = 0

    def send(self, points, prefix=True):
        amplitude = 10**(-self.cut/20)
        samples = dmt.synthesize({k: v*self.gain[k] for k, v in points.items()}, amplitude, self.size)
        cp = self.size//16 if prefix else 0
        block = samples[-cp:] + samples if cp else samples
        noisy = [x + self.rng.gauss(0, self.sigma) for x in block]
        return dmt.spectrum(noisy[cp:])

    def exchange(self, word, prefix):
        # Last 16 repeated REVERB windows before the SEGUE, with known boundaries.
        ref = pattern(self.direction)
        windows = [self.send(ref, prefix) for _ in range(16)]
        avg = {k: sum(w[k] for w in windows)/16 for k in ref}
        rows = [self.send(row, prefix) for row in message_bins(self.direction, word)]
        return receive(self.direction, rows, avg)

    def measure(self, stride=512):
        # Estimate gain and variance from normalized 4-QAM observations.
        tones = TONES[self.direction]
        sums = dict.fromkeys(tones, 0j)
        power = dict.fromkeys(tones, 0.)
        for i in range(1024):
            points = pattern(self.direction, i, stride=stride)
            seen = self.send(points)
            for k in tones:
                z = seen[k]/points[k]
                sums[k] += z
                power[k] += abs(z)**2
        self.estimate = {k: sums[k]/1024 for k in tones}
        snr = {}
        for k, z in self.estimate.items():
            signal = abs(z)**2
            snr[k] = 10*math.log10(max(1e-30, signal)/max(1e-30, power[k]/1024-signal))
        return snr

    def transfer(self, profile, packet):
        """Restart at DF0, transmit whole superframes until the PDU is received."""
        config = profile.framing()
        tx, rx = data.Framer(config), data.Deframer(config)
        source, cells, sink = atm.CellSource(lead_in=10), atm.Delineator(), aal5.Reassembler(35)
        for header, payload in aal5.segment(packet, 35):
            source.submit(header, payload)
        got = []

        def on_cell(cell):
            pdu = sink.push(cell)
            if pdu is not None:
                got.append(pdu)

        cells.on_cell = on_cell
        order = ORDER[self.direction]
        for sf in range(64):
            for _ in range(68):
                raw = tx.push(interleaved=source.take(profile.payload).translate(REVERSE))
                points = data.map_bits(int.from_bytes(raw, 'little'), profile.table, order)
                if self.direction == 'down':
                    points[64] = 1+1j
                seen = self.send(points)
                z = {k: seen[k]/self.estimate[k] for k in points}
                word = data.unmap_bits(z, profile.table, order)
                for report in rx.push(word.to_bytes(config.bytes, 'little')):
                    cells.push(report.bearer.translate(REVERSE))
            self.send(pattern(self.direction))  # sync: no bearer or framing advance
            if got:
                return got == [packet], sf+1
        return False, 64


def trial(metres, *, relative=0, upstream=0, noise=-140, seed=1, stride=512, truncate=False):
    loop = g9961.Loop('PIC', [('section', 26, metres)])
    down, up = (Wire(d, loop, noise, seed+i) for i, d in enumerate(('down', 'up')))
    # §12.2.1 permits estimating upstream attenuation from R-RECOV.
    seen = [up.send(recovery('up'), False)[20] for _ in range(32)]
    down.send(recovery('down'), False)
    loss = -20*math.log10(abs(sum(seen)/32)/math.sqrt(2))
    down.cut = politeness(loss)
    remote = up.exchange(fr1('up', relative, upstream, truncate), False)
    central = down.exchange(fr1('down', down.cut), False)
    if (remote | central) & 32:
        return 'truncate', (down.cut, up.cut), {}
    down.cut = 2*((remote & 31)+(central & 31))
    up.cut = 2*((remote >> 8) & 31)
    cuts = down.cut, up.cut
    profiles = {w.direction: bank(w.direction) for w in (down, up)}
    choices = {}
    for wire, reverse in ((down, up), (up, down)):
        snr = wire.measure(stride)
        index = next((i for i, profile in enumerate(profiles[wire.direction]) if profile.fits(snr)), None)
        choices[wire.direction] = reverse.exchange(fr2(index or 0, index is None), True)
    if any(word & 16 for word in choices.values()):
        return 'unknown', cuts, choices
    results = {}
    for wire in (down, up):
        d = wire.direction
        index = choices[d] & 15
        profile = profiles[d][index]
        ok, frames = wire.transfer(profile, bytes(range(256))*5)
        results[d] = index, profile.payload*32, ok, frames
    return 'showtime', cuts, results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', nargs='*', type=int, default=[500, 3000, 4500])
    p.add_argument('--relative', type=int, choices=range(0, 63, 2), default=0)
    p.add_argument('--upstream', type=int, choices=range(0, 63, 2), default=0)
    p.add_argument('--noise', type=float, default=-140)
    p.add_argument('--stride', type=int, choices=(256, 512), default=512)
    p.add_argument('--truncate', action='store_true')
    a = p.parse_args()
    if min(a.metres) <= 0 or not math.isfinite(a.noise):
        p.error('positive distance and finite noise required')
    for m in a.metres:
        try:
            state, cuts, results = trial(m, relative=a.relative, upstream=a.upstream,
                                          noise=a.noise, stride=a.stride, truncate=a.truncate)
        except msg.MessageError as exc:
            print(f'{m} m: {exc}')
            continue
        print(f'{m} m: {state}, cutbacks DS/US {cuts} dB')
        if state == 'showtime':
            for d, (index, rate, ok, frames) in results.items():
                print(f'  {d}: profile {index}, {rate} kbit/s, AAL5 intact={ok}, {frames} superframe(s)')
        elif state == 'unknown':
            print('  FR2 words by data direction:', results)


if __name__ == '__main__':
    main()
