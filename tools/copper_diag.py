"""One- and two-ended multitone diagnosis from incident and returning PCM only."""
import argparse
import cmath
from dataclasses import dataclass
import math
import random

import copper
import dmt
import g9961

FS = 2208000
N = 4096
DELAY = 64
TONES = tuple(range(8, 225, 3))  # 34.5 to 966 kHz on the ADSL grid


@dataclass(frozen=True)
class Capture:
    probe: list
    # C echo, C-to-R transmission, R echo, R-to-C transmission.
    received: tuple
    quiet: tuple


def probe_signal(seed=1):
    rng = random.Random(seed)
    bins = [0j]*N
    for k in TONES:
        z = cmath.rect(.2*N/math.sqrt(2*len(TONES)), rng.random()*math.tau)
        bins[8*k], bins[-8*k] = z, z.conjugate()
    return copper._real_ifft(bins)


def capture(push, seed=1):
    """Inject one period of lead-in, then record one period at each end."""
    probe = probe_signal(seed)
    quiet = [0.]*(2*N)
    silence = push(quiet, quiet)
    cc, cr = push(probe*2, quiet)
    rr, rc = reversed(push(quiet, probe*2))
    return Capture(probe, tuple(x[N:] for x in (cc, cr, rr, rc)), tuple(x[N:] for x in silence))


@dataclass(frozen=True)
class Reading:
    hz: float
    left: complex
    through: complex
    right: complex
    disagreement: float
    quiet_c: float
    quiet_r: float

    @property
    def loss_db(self):
        return -20*math.log10(max(1e-15, abs(self.through)))

    def snr_db(self, psd, *, upstream=False):
        """Stationary estimate at an assumed launch PSD; not probe SNR."""
        return psd-self.loss_db-(self.quiet_c if upstream else self.quiet_r)


def _density(bins, i):
    # Average a 17-bin neighbourhood (9.16 kHz) in power, not dB. Unscaled
    # real FFT, one-sided PSD into Z, excluding DC and Nyquist.
    power = sum(abs(z)**2 for z in bins[i-8:i+9])/17
    return 10*math.log10(max(1e-30, 2000*power/(FS*N*copper.Z)))


def measure(record):
    """Remove calibrated front-end latency, not the unknown cable delay."""
    if (len(record.received) != 4 or len(record.quiet) != 2 or
            any(len(x) != N for x in (record.probe,)+record.received+record.quiet)):
        raise ValueError('expected one complete probe and four receiver records')
    tx, *rx = [dmt.float_fft(x) for x in (record.probe,)+record.received]
    qc, qr = map(dmt.float_fft, record.quiet)
    out = []
    for k in TONES:
        i = 8*k
        if abs(tx[i]) < 1e-8:
            raise ValueError('missing probe tone')
        scale = cmath.exp(2j*math.pi*i*DELAY/N)/tx[i]
        a, b, c, d = [x[i]*scale for x in rx]
        out.append(Reading(k*4312.5, a, (b+d)/2, c, abs(b-d)/2,
                           _density(qc, i), _density(qr, i)))
    return out


@dataclass(frozen=True)
class Fit:
    gauge: int
    length: float
    kind: str
    value: float
    position: float
    error: float
    check: float

    @property
    def accepted(self):
        return self.check < .03 and self.error < .03


def _matched(readings, gauge):
    """Change both reference impedances from 100 ohms to the trial cable Z0."""
    rows = []
    for m in readings:
        gamma, z = g9961._line(gauge, 1, m.hz)
        p = (z-copper.Z)/(z+copper.Z)
        a, b, c = m.left, m.through, m.right
        den = (1-p*a)*(1-p*c)-(p*b)**2
        left = ((a-p)*(1-p*c)+p*b*b)/den
        right = ((c-p)*(1-p*a)+p*b*b)/den
        through = (1-p*p)*b/den
        rows.append((gamma, z, left, through, right))
    return rows


def _fault(kind, value, gamma, z):
    # Return reflection and transmission at a single discontinuity in a
    # uniform cable. Propagation to either boundary is applied separately.
    if kind == 'tap':
        y = cmath.tanh(gamma*value)
        return -y/(2+y), 2/(2+y)
    if kind == 'joint':
        return value/(2*z+value), 2*z/(2*z+value)
    if kind == 'shunt':
        return -z/(2*value+z), 2*value/(2*value+z)
    return 0j, 1.


def _fit(readings, gauge, floor):
    train = _matched(readings[::2], gauge)
    check = _matched(readings[1::2], gauge)

    def score(rows, length, kind, value, pos, through_only=False):
        # Relative through error, but do not give a noise-only bin huge weight.
        # Both echoes share an absolute voltage reference, even on plain lines.
        total = 0.
        for gamma, z, left, through, right in rows:
            r, t = _fault(kind, value, gamma, z)
            total += abs((t*cmath.exp(-gamma*length)-through)/max(floor, abs(through)))**2
            if not through_only:
                total += 16*(abs(r*cmath.exp(-2*gamma*pos)-left)**2 +
                             abs(r*cmath.exp(-2*gamma*(length-pos))-right)**2)
        return math.sqrt(total/len(rows))

    def through(length, kind='plain', value=0):
        return score(train, length, kind, value, 0, True)

    # After impedance conversion the transmission of a single fault is
    # independent of its position. Solve length and type before echo location.
    def alignment(length):
        # A deep tap null can make relative error favour an infinitely long
        # line. Bound the coarse mismatch symmetrically at both amplitudes.
        total = 0.
        for gamma, _, _, actual, _ in train:
            predicted = cmath.exp(-gamma*length)
            total += abs(predicted-actual)**2/(floor**2+abs(actual)**2+abs(predicted)**2)
        return total

    coarse = min(range(0, 6001, 5), key=alignment)
    candidates = []
    for kind, values in [('plain', [0]), ('tap', range(5, 301, 5)),
                         ('joint', (2, 5, 10, 20, 40, 80, 160, 320)),
                         ('shunt', (10, 20, 50, 100, 200, 500, 1000, 2000))]:
        _, length, value = min((through(l, kind, v), l, v) for v in values
                               for l in range(max(0, coarse-80), min(6000, coarse+80)+1, 5))
        def echo(x):
            return score(train, length, kind, value, x)
        pos = min(range(0, length+1, 5), key=echo) if value else 0
        # Refine all three coordinates together, including a fault near an end.
        dv = 5 if kind == 'tap' else value*.6
        for step in (2.5, 1.25, .625, .3125, .15625, .078125):
            _, length, value, pos = min(
                (score(train, l, kind, v, x), l, v, x)
                for l in (length-step, length, length+step) if 0 <= l <= 6000
                for v in ((value-dv, value, value+dv) if value else (0,)) if v > 0 or not value
                for x in ((pos-step, pos, pos+step) if value else (0,)) if 0 <= x <= l)
            dv /= 2
        err = score(train, length, kind, value, pos)
        candidates.append(Fit(gauge, length, kind, value, pos, err,
                              score(check, length, kind, value, pos)))
    return min(candidates, key=lambda f: f.error + (.003 if f.value else 0))


def diagnose(readings):
    if len(readings) != len(TONES):
        raise ValueError('incomplete sweep')
    train = readings[::2]
    noise = math.sqrt(sum(m.disagreement**2 for m in train)/len(train))
    if max(abs(m.through) for m in readings) < max(1e-6, 10*noise):
        raise ValueError('no reliable through path')
    return min((_fit(readings, g, max(.0002, 50*noise)) for g in (24, 26)), key=lambda f: f.error)


@dataclass(frozen=True)
class EndFit:
    gauge: int
    length: float
    kind: str
    error: float
    contrast: float

    @property
    def accepted(self):
        return self.error < .003 and self.contrast > 5


def reflect(probe, returned):
    """Fit a uniform terminated pair from one local echo only, no through data."""
    if len(probe) != N or len(returned) != N:
        raise ValueError('expected one period of launch and local echo')
    tx, rx = map(dmt.float_fft, (probe, returned))
    measured = []
    for k in TONES:
        if abs(tx[8*k]) < 1e-8:
            raise ValueError('missing probe tone')
        measured.append(rx[8*k]/tx[8*k]*cmath.exp(2j*math.pi*8*k*DELAY/N))
    fits = []
    for gauge in (24, 26):
        rows = []
        for k, echo in zip(TONES, measured):
            gamma, z = g9961._line(gauge, 1, k*4312.5)
            p = (z-copper.Z)/(z+copper.Z)
            rows.append((gamma, p, (echo-p)/(1-p*echo)))
        power = sum(abs(r)**2 for _, _, r in rows)/len(rows)
        for kind in ('open', 'short', 'matched'):
            def residual(length):
                total = 0.
                for gamma, p, actual in rows:
                    end = -p if kind == 'matched' else (1 if kind == 'open' else -1)
                    total += abs(actual-end*cmath.exp(-2*gamma*length))**2
                return math.sqrt(total/len(rows))

            coarse = min(range(0, 6001, 5), key=residual)
            length = min((coarse+i/10 for i in range(-30, 31) if 0 <= coarse+i/10 <= 6000),
                         key=residual)
            error = residual(length)
            fits.append(EndFit(gauge, length, kind, error, math.sqrt(power)/max(error, 1e-12)))
    return min(fits, key=lambda f: f.error)


def single(push, seed=1):
    probe = probe_signal(seed)
    echo, _ = push(probe*2, [0.]*(2*N))
    return reflect(probe, echo[N:])


def fixture(length, gauge, kind, pos, value):
    if kind == 'plain':
        return copper.Network([copper.Cable(length, gauge)])
    if kind == 'tap':
        fault = copper.Branch(copper.Network([copper.Cable(value, gauge)]))
    elif kind == 'joint':
        fault = copper.Series(value)
    elif kind == 'shunt':
        fault = copper.Load(value)
    else:
        raise ValueError('unknown fixture')
    return copper.Network([copper.Cable(pos, gauge), fault, copper.Cable(length-pos, gauge)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', type=float, nargs='?', default=1500)
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--fault', choices=('plain', 'tap', 'joint', 'shunt'), default='tap')
    mode.add_argument('--end', choices=('open', 'short', 'matched'), help='C-only test of a uniform pair')
    p.add_argument('--at', type=float, help='metres from C (default: one third of length)')
    p.add_argument('--value', type=float, default=75, help='metres of open spur or ohms')
    p.add_argument('--seed', type=int, default=1)
    p.add_argument('--noise', type=float, default=-140)
    args = p.parse_args()
    pos = args.metres/3 if args.at is None else args.at
    try:
        if args.end:
            load = {'open': copper.Load(), 'short': None, 'matched': copper.Load(100)}[args.end]
            pair = copper.Network([copper.Cable(args.metres, args.gauge)])
            line = copper.Line(copper.Terminated(pair, load), FS, taps=2048, delay=DELAY,
                               noise=args.noise, seed=args.seed)
            fit = single(line.push, args.seed)
            print(f'echo RMS error {fit.error:.6f}, echo/error {fit.contrast:.1f}x')
            if fit.accepted:
                print(f'{fit.gauge} AWG, {fit.kind} at {fit.length:.1f} m from C')
            else:
                print('Inconclusive: weak echo or poor uniform pair fit')
            return
        net = fixture(args.metres, args.gauge, args.fault, pos, args.value)
        line = copper.Line(net, FS, taps=2048, delay=DELAY, noise=args.noise, seed=args.seed)
        readings = measure(capture(line.push, args.seed))
        result = diagnose(readings)
    except ValueError as exc:
        p.error(str(exc))
    print('kHz     loss dB    C return dB    R return dB    quiet C/R dBm/Hz    SNR at -40 DS')
    for m in readings[::12]:
        losses = [-20*math.log10(max(1e-15, abs(x))) for x in (m.through, m.left, m.right)]
        print(f'{m.hz/1000:6.1f} {losses[0]:8.2f} {losses[1]:14.2f} {losses[2]:14.2f}'
              f'   {m.quiet_c:7.1f}/{m.quiet_r:6.1f} {m.snr_db(-40):13.1f} dB')
    print(f'fit RMS {result.error:.5f}, held-out RMS {result.check:.5f}')
    if not result.accepted:
        print('Inconclusive: no adequate single-fault model')
        return
    detail = '' if not result.value else (f' {result.value:.1f} '+('m' if result.kind == 'tap' else 'ohm')+
                                         f' at {result.position:.1f} m from C')
    print(f'{result.gauge} AWG, {result.length:.1f} m, {result.kind}{detail}')


if __name__ == '__main__':
    main()
