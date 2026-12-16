"""Small, deterministic echo experiments; not part of modem initialization.

Run python3 -m tools.echo_lab from the repository root. All scores compare
against a known clean reference in simulation, never supplied to the filter.
"""
import math
import random

import dmt


# Two short impulse responses, both inside the prefix. Delay zero is first.
INITIAL = (0, .30, -.15, 0, .06)
CHANGED = (0, .25, -.11, 0, .06, 0, -.04)


def power(x):
    return sum(abs(v) ** 2 for v in x) / len(x)


def rejection(before, after):
    return 10 * math.log10(power(before) / power(after)) if any(after) else math.inf


def block(rng, tones=range(7, 256)):
    """Real DMT with unit RMS over the FFT interval, plus a cyclic prefix."""
    bins = {k: complex(rng.choice((-1, 1)), rng.choice((-1, 1))) for k in tones}
    return dmt.with_prefix(dmt.synthesize(bins, 1 / math.sqrt(len(bins))))


def filtered(x, taps):
    return [sum(h * x[i - j] for j, h in enumerate(taps))
            for i in range(dmt.CP, len(x))]


class Adaptive:
    """Sample-by-sample least mean squares, normalized LMS, or recursive LS."""
    def __init__(self, method, length=8):
        self.method = method
        self.weights = [0.] * length
        self.p = [[float(i == j) for j in range(length)] for i in range(length)]

    def estimate(self, x, y):
        w = self.weights
        prediction = sum(a*b for a, b in zip(w, x))
        error = y - prediction
        if self.method == 'RLS':
            forgetting = .99
            px = [sum(a*b for a, b in zip(row, x)) for row in self.p]
            denom = forgetting + sum(a*b for a, b in zip(px, x))
            gain = [v / denom for v in px]
            for i, row in enumerate(self.p):
                for j in range(len(w)):
                    row[j] = (row[j] - gain[i] * px[j]) / forgetting
        else:
            step = .01 if self.method == 'LMS' else .1 / (.001 + sum(v*v for v in x))
            gain = [step * v for v in x]
        for i, v in enumerate(gain):
            w[i] += error * v
        return prediction  # Score the prediction made before seeing this error.


def tracking():
    rng = random.Random(31)
    filters = {name: Adaptive(name) for name in ('LMS', 'NLMS', 'RLS')}
    scores = {name: [] for name in (*filters, 'fixed FFT', 'tracking FFT')}
    for n in range(6):
        x = block(rng)
        echo = filtered(x, INITIAL if n < 3 else CHANGED)
        wanted = block(rng, range(7, 32))[dmt.CP:]
        # Quiet far end on the first block; then independent upstream data.
        y = [e + (.01 if n else 0) * v for e, v in zip(echo, wanted)]
        for name, f in filters.items():
            predicted = [f.estimate(x[i:i-len(f.weights):-1], sample)
                         for i, sample in enumerate(y, dmt.CP)]
            scores[name].append(rejection(echo, [e-p for e, p in zip(echo, predicted)]))
        tx = dmt.spectrum(x[dmt.CP:])
        if not n:
            rx = dmt.spectrum(y)
            fixed = {k: rx[k] / tx[k] for k in range(7, 256)}
            tracking_fft = fixed.copy()
        else:
            for label, model in [('fixed FFT', fixed), ('tracking FFT', tracking_fft)]:
                estimate = dmt.synthesize({k: h * tx[k] for k, h in model.items()}, 1.)
                scores[label].append(rejection(echo, [e-p for e, p in zip(echo, estimate)]))
            rx = dmt.spectrum(y)
            for k, h in tracking_fft.items():
                tracking_fft[k] = h + .5 * (rx[k] / tx[k] - h)
    return {name: (values[-4], values[-3], values[-1]) for name, values in scores.items()}


def adc(bits, analogue_db):
    """Output SNR after perfect digital subtraction with a fixed peak budget."""
    rng = random.Random(9)
    local = block(rng)[dmt.CP:]
    wanted = [1e-4 * x for x in block(rng, range(7, 32))[dmt.CP:]]
    mixed = [w + x * 10 ** (-analogue_db / 20) for x, w in zip(local, wanted)]
    # Ideal gain control puts the peak at 90% of bipolar full scale. The
    # quantization error survives subtraction of the exact analogue echo.
    gain = .9 * (2 ** (bits - 1) - 1) / max(map(abs, mixed))
    errors = [round(x * gain) / gain - x for x in mixed]
    return rejection(wanted, errors)


def coordination():
    """One shared tone. Estimate complex couplings using separate pilot slots."""
    rng = random.Random(43)
    def point():
        return complex(rng.choice((-1, 1)), rng.choice((-1, 1)))

    def observe(local, neighbour, wanted):
        noise = complex(rng.gauss(0, .0001), rng.gauss(0, .0001))
        return (.2+.1j)*local + (.006-.004j)*neighbour + wanted + noise

    pilot = 1+1j
    own = sum(observe(pilot, 0, 0) / pilot for _ in range(32)) / 32
    other = sum(observe(0, pilot, 0) / pilot for _ in range(32)) / 32
    desired, single, joint = [], [], []
    for _ in range(1024):
        x, z, w = point(), point(), .001 * point()
        rx = observe(x, z, w) - own*x
        desired.append(w)
        single.append(rx - w)
        joint.append(rx - other*z - w)
    return rejection(desired, single), rejection(desired, joint)


if __name__ == '__main__':
    print('Echo rejection (dB): before change, first changed block, third changed block')
    for method, scores in tracking().items():
        print(method, *(round(v, 1) for v in scores))
    print('ADC output SNR (dB): 0, 20, 40 dB analogue suppression')
    for bits in (12, 14, 16):
        print(bits, *(round(adc(bits, d), 1) for d in (0, 20, 40)))
    print('One-tone output SINR (dB): local only, coordinated:',
          *(round(v, 1) for v in coordination()))
