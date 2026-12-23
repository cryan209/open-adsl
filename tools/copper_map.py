"""Infer two open taps or a gauge transition from two-ended copper probes."""
import argparse
import cmath
from dataclasses import dataclass
import math

import copper
import g9961
from tools import copper_diag as diag, copper_trace


@dataclass(frozen=True)
class Map:
    gauges: tuple
    sections: tuple
    taps: tuple
    error: float
    check: float

    @property
    def accepted(self):
        return max(self.error, self.check) < .03

    @property
    def length(self):
        return sum(self.sections)

    def description(self):
        if not self.accepted:
            return 'inconclusive: poor fit to extended models'
        if self.taps:
            a, b, _ = self.sections
            return (f'{self.gauges[0]} AWG, {self.length:.1f} m; open taps '
                    f'{self.taps[0]:.1f} m at {a:.1f} m and {self.taps[1]:.1f} m at {a+b:.1f} m')
        return ' then '.join(f'{length:.1f} m of {g} AWG' for length, g in zip(self.sections, self.gauges))


def _refine(score, start, steps):
    """Small downhill simplex search. No derivatives or topology information."""
    n = len(start)
    simplex = [start]+[tuple(v+(step if i == j else 0) for j, v in enumerate(start))
                       for i, step in enumerate(steps)]
    points = [(score(p), p) for p in simplex]
    for _ in range(300):
        points.sort()
        best = points[0][1]
        if max(math.dist(best, p) for _, p in points) < .005:
            break
        centre = [sum(p[j] for _, p in points[:-1])/n for j in range(n)]
        worst = points[-1][1]

        def trial(scale):
            p = tuple(x+scale*(x-y) for x, y in zip(centre, worst))
            return score(p), p

        reflected = trial(1)
        if reflected < points[0]:
            points[-1] = min(reflected, trial(2))
        elif reflected < points[-2]:
            points[-1] = reflected
        else:
            contraction = trial(.5 if reflected < points[-1] else -.5)
            if contraction < min(reflected, points[-1]):
                points[-1] = contraction
            else:
                smaller = [tuple((x+y)/2 for x, y in zip(best, p)) for _, p in points[1:]]
                points[1:] = [(score(p), p) for p in smaller]
    return min(points)


def _rows(readings, first, last):
    # Voltage-wave reference conversion for different cable impedances at
    # the two ends. The two through voltage ratios need not be identical.
    rows = []
    for m in readings:
        g, z = g9961._line(first, 1, m.hz)
        h, w = g9961._line(last, 1, m.hz)
        p, q = (z-100)/(z+100), (w-100)/(w+100)
        a, b, c = m.left, m.through, m.right
        den = (1-p*a)*(1-q*c)-p*q*b*b
        left = ((a-p)*(1-q*c)+q*b*b)/den
        right = ((c-q)*(1-p*a)+p*b*b)/den
        through = (1-p)*(1+q)*b/den
        rows.append((g, h, (w-z)/(w+z), left, through, right))
    return rows


def _distance(rows, right, double):
    # Initial estimate: closest discontinuity dominates the local echo.
    # The final objective below includes the more distant tap and all bounces.
    echoes = [(h if right else g, -r if right else r, b if right else a)
              for g, h, r, a, _, b in rows]
    guesses = []
    for length in (range(10, 301, 10) if double else (0,)):
        model = []
        for gamma, r, measured in echoes:
            if double:
                y = cmath.tanh(gamma*length)
                r = -y/(2+y)
            model.append((gamma, r, measured))

        def score(x):
            return sum(abs(r*cmath.exp(-2*g*x)-m)**2 for g, r, m in model)

        x = min(range(0, 6001, 25), key=score)
        x = min(range(max(0, x-25), x+26, 5), key=score)
        guesses.append((score(x), x, length))
    _, x, length = min(guesses)
    return x, length


def _predict(row, params):
    g, h, r = row[:3]
    x, y = params[:2]
    if len(params) == 2:
        return (r*cmath.exp(-2*g*x), (1+r)*cmath.exp(-g*x-h*y),
                -r*cmath.exp(-2*h*y))
    gap, u, v = params[2:]
    a = cmath.tanh(g*u)
    b = cmath.tanh(g*v)
    r1, r2 = -a/(2+a), -b/(2+b)
    t1, t2 = 1+r1, 1+r2
    e = cmath.exp(-g*gap)
    back = e*e
    den = 1-r1*r2*back
    return ((r1+t1*t1*r2*back/den)*cmath.exp(-2*g*x),
            t1*t2*cmath.exp(-g*(x+y))*e/den,
            (r2+t2*t2*r1*back/den)*cmath.exp(-2*g*y))


def _model(readings, first, last, floor):
    rows = _rows(readings, first, last)
    train, check = rows[::2], rows[1::2]
    double = first == last
    x, u = _distance(train, False, double)
    y, v = _distance(train, True, double)

    def error(p, data=train):
        if min(p) < 0 or sum(p[:3]) > 6000 or (double and (min(p[2:]) < 2 or max(p[3:]) > 300)):
            return 1000.
        total = 0.
        for row in data:
            a, b, c = _predict(row, p)
            left, through, right = row[3:]
            total += 16*(abs(a-left)**2+abs(c-right)**2)
            total += (abs(b-through)/max(floor, abs(through)))**2
        return math.sqrt(total/len(data))

    if double:
        # The through phase constrains the distance between the two tees.
        gap = min(range(5, max(6, 6001-x-y), 5), key=lambda d: error((x, y, d, u, v)))
        start, steps = (x, y, gap, u, v), (5, 5, 5, 5, 5)
    else:
        start, steps = (x, y), (5, 5)
    score, p = _refine(error, start, steps)
    if double:
        return Map((first,)*3, (p[0], p[2], p[1]), p[3:], score, error(p, check))
    return Map((first, last), p, (), score, error(p, check))


def extended(readings):
    """Select by training data only. Keep the other 36 frequencies for validation."""
    if len(readings) != len(diag.TONES):
        raise ValueError('incomplete sweep')
    train = readings[::2]
    noise = math.sqrt(sum(m.disagreement**2 for m in train)/len(train))
    if max(abs(m.through) for m in train) < max(1e-6, 10*noise):
        raise ValueError('no reliable through path')
    return min((_model(readings, g, h, max(.0002, 50*noise))
                for g in (24, 26) for h in (24, 26)), key=lambda f: f.error)


def diagnose(readings):
    """Prefer the original models; never use check tones to choose a family."""
    simple = diag.diagnose(readings)
    if simple.error < .03:
        return simple
    return extended(readings)


def pair(length, gauge, taps):
    parts, previous = [], 0
    for position, spur in taps:
        parts.extend((copper.Cable(position-previous, gauge),
                      copper.Branch(copper.Network([copper.Cable(spur, gauge)]))))
        previous = position
    return copper.Network(parts+[copper.Cable(length-previous, gauge)])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    p.add_argument('--length', type=float, default=1300)
    group = p.add_mutually_exclusive_group()
    group.add_argument('--splice', type=float, help='change to the other gauge at this distance')
    group.add_argument('--taps', type=float, nargs=4, metavar=('AT1', 'LEN1', 'AT2', 'LEN2'))
    p.add_argument('--svg', help='save a pulse reflectogram from both ends')
    p.add_argument('--csv', help='save the raw and corrected pulse recordings')
    p.add_argument('--span', type=float, default=30, help='SVG round-trip time span in microseconds')
    p.add_argument('--noise', type=float, default=-140)
    p.add_argument('--seed', type=int, default=1)
    args = p.parse_args()
    try:
        if args.splice is not None:
            net = copper.Network([copper.Cable(args.splice, args.gauge),
                                  copper.Cable(args.length-args.splice, 24 if args.gauge == 26 else 26)])
        else:
            x, u, y, v = args.taps or (300, 75, 1000, 120)
            net = pair(args.length, args.gauge, [(x, u), (y, v)])
        line = copper.Line(net, diag.FS, taps=2048, noise=args.noise, seed=args.seed)
        readings = diag.measure(diag.capture(line.push, args.seed))
        result = diagnose(readings)
        gauges = result.gauges if isinstance(result, Map) else (result.gauge, result.gauge)
        if args.svg or args.csv:
            if not result.accepted:
                print('Trace correction uses unverified endpoint gauges:', gauges[0], gauges[-1])
            central = copper_trace.trace(line.push, gauges[0])
            remote = copper_trace.trace(line.push, gauges[-1], remote=True)
            if args.svg:
                copper_trace.save_svg(args.svg, central, remote, args.span)
            if args.csv:
                copper_trace.save_csv(args.csv, central, remote)
    except ValueError as exc:
        p.error(str(exc))
    print(f'Fit RMS {result.error:.5f}, held-out RMS {result.check:.5f}')
    if not result.accepted:
        print('Inconclusive: poor fit or failed validation')
    elif isinstance(result, Map):
        print(result.description())
    else:
        print('Simpler model sufficient:', result)


if __name__ == '__main__':
    main()
