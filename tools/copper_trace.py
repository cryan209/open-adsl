"""Band-limited pulse reflectometry at either end of a copper.Line."""
import csv
import math
from dataclasses import dataclass
from pathlib import Path

import copper
import dmt
import g9961
from tools import copper_diag as diag


@dataclass(frozen=True)
class Trace:
    raw: tuple
    corrected: tuple

    def rows(self):
        for i, (raw, corrected) in enumerate(zip(self.raw, self.corrected)):
            yield i*1e6/diag.FS, raw, corrected


def trace(push, gauge, *, remote=False, averages=8):
    """Launch a 1 V peak pulse and record only the same port's return.

    The gauge is a hypothesis for removing the local impedance step, not a
    fixture query. The distant port has zero incident wave (100 ohm load).
    """
    if averages < 1:
        raise ValueError('need at least one capture')
    n = diag.N
    weights = [0.]*n
    for k in range(1, n//2):
        hz = k*diag.FS/n
        edge = max(0., min(1., (hz-20000)/50000, (1000000-hz)/150000))
        weights[k] = weights[-k] = .5-.5*math.cos(math.pi*edge)
    scale = n/sum(weights)
    bins = [w*scale for w in weights]
    pulse = copper._real_ifft(bins)
    quiet = [0.]*n
    total = [0.]*n
    # The pulse is centred at index zero, with its leading half at the end
    # of the prior period. Flush any prior launch history before averaging.
    for i in range(averages+1):
        pair = push(quiet, pulse) if remote else push(pulse, quiet)
        if i:
            total = [x+y for x, y in zip(total, pair[int(remote)])]
    raw = [total[(k+diag.DELAY) % n]/averages for k in range(n)]
    received = dmt.float_fft(raw)
    corrected = [0j]*n
    for k in range(1, n//2):
        if weights[k] < .005:
            continue
        _, z = g9961._line(gauge, 1, k*diag.FS/n)
        p = (z-copper.Z)/(z+copper.Z)
        s = received[k]/bins[k]
        corrected[k] = bins[k]*(s-p)/(1-p*s)
        corrected[-k] = corrected[k].conjugate()
    return Trace(tuple(raw), tuple(copper._real_ifft(corrected)))


def save_csv(path, central, remote):
    with open(path, 'w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('us', 'C_raw_V', 'C_corrected_V', 'R_raw_V', 'R_corrected_V'))
        for (us, a, b), (_, c, d) in zip(central.rows(), remote.rows()):
            writer.writerow((us, a, b, c, d))


def save_svg(path, central, remote, span=30):
    """Plot the measured, launch-corrected voltages. No fit or truth overlays."""
    if not 1 <= span <= 100:
        raise ValueError('display range must be between 1 and 100 microseconds')
    out = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 390">',
           '<rect width="800" height="390" fill="#fafbfc"/>',
           '<g font-family="sans-serif" font-size="14" fill="#18334c">',
           '<text x="20" y="25" font-weight="bold">Pulse return after near-end impedance correction (mV)</text>']
    for t in range(7):
        x = 72+116*t
        out.extend([f'<path d="M{x},38 V338" stroke="#d3dde3"/>',
                    f'<text x="{x}" y="357" text-anchor="middle">{span*t/6:g}</text>'])
    for label, colour, y, recording in [('C', '#00746f', 110, central), ('R', '#a13d17', 264, remote)]:
        data = [(t, v*1000) for t, _, v in recording.rows() if t <= span]
        peak = max(.001, max(abs(v) for _, v in data))
        points = ' '.join(f'{72+696*t/span:.2f},{y-60*v/peak:.2f}' for t, v in data)
        out.extend([f'<text x="20" y="{y+5}" fill="{colour}" font-weight="bold">{label}</text>',
                    f'<text x="6" y="{y-55}">+{peak:.2f}</text>',
                    f'<text x="6" y="{y+65}">−{peak:.2f}</text>',
                    f'<path d="M72,{y} H768" stroke="#738494"/>',
                    f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="2"/>'])
    out.extend(['<text x="420" y="381" text-anchor="middle">Round-trip time (µs)</text>', '</g></svg>'])
    Path(path).write_text('\n'.join(out)+'\n', encoding='utf8')
