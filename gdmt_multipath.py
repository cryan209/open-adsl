"""Offline MEDLEY-trained receiver for a direct path and two reflections.

Timing is pre-aligned. The fixture and estimator use different interpolation
lengths; the fitted channel, not the fixture coefficients, drives decoding.
"""
import argparse
from dataclasses import dataclass
from functools import lru_cache
import math
import random

from dmt import CP
from gdmt_echo import measure
from gdmt_init import c_medley


def fractional_taps(delay, radius):
    """Causal, windowed-sinc approximation to a delayed sample sequence."""
    center = round(delay)
    if delay == center:
        return ((center, 1.0),)
    if center <= radius:
        raise ValueError("fractional reflection must leave room for its kernel")
    taps = []
    for n in range(center - radius, center + radius + 1):
        t = n - delay
        if abs(t) < radius + 0.5:
            weight = (0.5 + 0.5 * math.cos(math.pi * t / (radius + 0.5)))
            taps.append((n, weight * math.sin(math.pi * t) / (math.pi * t)))
    norm = sum(v for _, v in taps)
    return tuple((n, v / norm) for n, v in taps)


def channel_taps(paths, radius=20, direct=1.0):
    h = {0: direct}
    for delay, gain in paths:
        for i, t in fractional_taps(delay, radius):
            h[i] = h.get(i, 0.0) + gain * t
    return tuple(sorted(h.items()))


def inverse_channel(taps, span=520):
    """Causal truncated inverse of the estimated channel, normalized at lag 0."""
    if span < 1:
        raise ValueError("filter span must be positive")
    h = dict(taps)
    direct = h.pop(0)
    if abs(direct) < 1e-9:
        raise ValueError("no usable direct path")
    echoes = [(i, a / direct) for i, a in sorted(h.items()) if i < span]
    w = [1.0]
    for k in range(1, span):
        w.append(-sum(a * w[k - i] for i, a in echoes if i <= k))
    return tuple((i, a) for i, a in enumerate(w) if abs(a) >= 1e-4)


def _dot(x, y):
    return sum(a * b for a, b in zip(x, y))


def _solve(matrix, rhs):
    """Small pivoted linear solve (two or three real coefficients)."""
    a = [list(row) + [y] for row, y in zip(matrix, rhs)]
    n = len(a)
    for c in range(n):
        j = max(range(c, n), key=lambda i: abs(a[i][c]))
        a[c], a[j] = a[j], a[c]
        div = a[c][c]
        if abs(div) < 1e-10:
            return None
        a[c] = [x / div for x in a[c]]
        for i in range(n):
            if i != c:
                scale = a[i][c]
                a[i] = [x - scale * y for x, y in zip(a[i], a[c])]
    return tuple(row[-1] for row in a)


@dataclass(frozen=True)
class MultipathFit:
    direct: float
    paths: tuple
    heldout_improvement: float
    taps: tuple

    def shortener(self, span=520):
        # Reject weak evidence and near-cancelling cases; this is a lab
        # guard, not a decision rule for a production equalizer.
        if (self.heldout_improvement < 0.1 or abs(self.direct) < 0.1
                or sum(abs(g / self.direct) for _, g in self.paths) >= 0.85):
            return ((0, 1.0),)
        return inverse_channel(self.taps, span)


def fit_paths(reference, received, *, min_delay=23, max_delay=124):
    """Fit two fractional reflections, then score on the unused half."""
    radius = 12
    start = max_delay + radius + 2
    n = len(reference)
    mid = n // 2
    if len(received) != n or min_delay <= radius or not min_delay + 8 <= max_delay < mid - 100:
        raise ValueError("need aligned training and a valid delay range")
    idx = range(start, mid, 2)
    x0 = tuple(reference[i] for i in idx)
    y = tuple(received[i] for i in idx)
    xy, xx = _dot(x0, y), _dot(x0, x0)
    if xx < 1e-10:
        raise ValueError("no training energy")

    @lru_cache(maxsize=144)
    def column(delay):
        taps = fractional_taps(delay, radius)
        if len(taps) == 1:
            return tuple(reference[i - taps[0][0]] for i in idx)
        return tuple(sum(w * reference[i - d] for d, w in taps) for i in idx)

    @lru_cache(maxsize=4096)
    def gram(d, e):
        return _dot(x0 if d == 0 else column(d), x0 if e == 0 else column(e))

    @lru_cache(maxsize=384)
    def rhs(d):
        return xy if d == 0 else _dot(column(d), y)

    def evaluate(delays):
        lags = (0,) + delays
        target = [rhs(d) for d in lags]
        fit = _solve([[gram(d, e) for e in lags] for d in lags], target)
        return (_dot(fit, target), fit) if fit else (-math.inf, None)

    # Coarse search then joint refinement. Refit both gains on every trial
    # so the first reflection cannot permanently absorb the second.
    coarse = range(min_delay, max_delay + 1)
    first = max(coarse, key=lambda d: evaluate((d,))[0])
    second = max((d for d in coarse if abs(d - first) >= 4),
                 key=lambda d: evaluate((first, d))[0])
    delays = [first, second]
    for stride, half in ((0.25, 4), (0.05, 4), (0.01, 3)):
        for i in range(2):
            other = delays[1 - i]
            candidates = [round(delays[i] + j * stride, 2) for j in range(-half, half + 1)]
            delays[i] = max((d for d in candidates
                             if min_delay <= d <= max_delay and abs(d - other) >= 4),
                            key=lambda d: evaluate((d, other))[0])
    delays = tuple(sorted(delays))
    _, (direct, *gains) = evaluate(delays)
    paths = tuple(zip(delays, gains))
    taps = channel_taps(paths, radius=radius, direct=direct)
    baseline = fitted = 0.0
    direct_only = xy / xx
    for i in range(mid, n):
        baseline += (received[i] - direct_only * reference[i]) ** 2
        fitted += (received[i] - sum(w * reference[i - d] for d, w in taps)) ** 2
    improvement = 1 - fitted / max(baseline, 1e-20)
    if improvement < 0.1:
        return MultipathFit(direct_only, (), improvement, ((0, direct_only),))
    return MultipathFit(direct, paths, improvement, taps)


def capture(taps, noise, seed=123, frames=12):
    """Synthetic capture through the fixture's physical (not fitted) taps."""
    ref = tuple(x for i in range(frames) for x in c_medley(i, 2))
    rng = random.Random(seed)
    rx = tuple(sum(w * ref[i - d] for d, w in taps if i >= d)
               + rng.gauss(0, noise) for i in range(len(ref)))
    return ref, rx


CASES = (((48.37, 0.42), (93.68, -0.27)),
         ((64.61, -0.52), (107.23, 0.22)))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--noise", type=float, default=0.2)
    p.add_argument("--frames", type=int, default=128)
    p.add_argument("--span", type=int, default=520, help="receive filter span in samples")
    args = p.parse_args()
    for n, paths in enumerate(CASES, 1):
        h = channel_taps(paths)
        fit = fit_paths(*capture(h, args.noise))
        print(f"Case {n}: expected {paths}, fitted {fit.paths!r}; "
              f"held-out error reduction {fit.heldout_improvement:.1%}")
        for label, fir in (("FEQ only", ((0, 1.0),)), ("Fitted receive FIR", fit.shortener(args.span))):
            r = measure(0, 0, frames=args.frames, window=CP, noise=args.noise,
                        channel_taps=h, estimated_taps=fit.taps, fir=fir)
            print(f"  {label:18} EVM {r.evm_percent:5.2f}%  wrong points "
                  f"{r.wrong_points}/{r.total_points}  coefficients {len(fir)}")


if __name__ == "__main__":
    main()
