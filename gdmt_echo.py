"""G.dmt echo bench with oracle and MEDLEY-trained two-tap receiver models.

Synthetic payload symbols with known frame boundaries. Training estimates
one integer-delay reflection from aligned samples. No acquisition, error
correction, timing drift or real-world copper measurements.
"""
import argparse
from dataclasses import dataclass
import math
import random

from dmt import CP, N, WINDOW, rotation, spectrum, synthesize
from gdmt_data import demodulate, modulate

TONES = tuple(k for k in range(37, 241, 3) if k != 64)
BITS = 6


@dataclass(frozen=True)
class EchoResult:
    evm_percent: float
    wrong_points: int
    total_points: int


def inverse_fir(delay, gain, terms):
    """Truncated inverse of 1 + gain*z^-delay for one dominant echo.

    With exact channel parameters, the cascade leaves one residual echo
    at terms*delay, with magnitude abs(gain)**terms. The FIR is sparse;
    its span in samples is much longer than its number of coefficients.
    """
    if delay < 0 or not -1 < gain < 1 or terms < 1:
        raise ValueError("need nonnegative delay, abs(gain) < 1 and terms >= 1")
    if delay == 0 or gain == 0:
        return ((0, 1.0),)
    return tuple((i * delay, (-gain) ** i) for i in range(terms))


@dataclass(frozen=True)
class EchoFit:
    delay: int
    direct: float
    gain: float   # Echo amplitude relative to direct path.
    improvement: float  # Held-out reduction in squared error vs. direct only.

    def shortener(self, window, terms=12):
        # Lab policy: skip weak/unverified reflections, or inverses that
        # leave too much residual echo for this coefficient budget.
        if (self.delay <= window or self.improvement < 0.1
                or abs(self.gain) < 0.08 or abs(self.gain) ** terms > 0.08):
            return ((0, 1.0),)
        return inverse_fir(self.delay, self.gain, terms)


def fit_echo(reference, received, max_delay=96):
    """Fit one echo from aligned PCM. Search on first half, validate on rest."""
    n = len(reference)
    if len(received) != n or not 1 <= max_delay <= n // 4:
        raise ValueError("need equal training vectors and history for all lags")
    mid = n // 2
    x, y = reference[max_delay:mid], received[max_delay:mid]
    xx = sum(v * v for v in x)
    xy = sum(a * b for a, b in zip(x, y))
    if xx <= 1e-20:
        raise ValueError("no energy in training reference")
    direct_only = xy / xx
    best = None
    for d in range(1, max_delay + 1):
        z = reference[max_delay - d:mid - d]
        zz = sum(v * v for v in z)
        xz = sum(a * b for a, b in zip(x, z))
        yz = sum(a * b for a, b in zip(y, z))
        det = xx * zz - xz * xz
        if det <= 1e-10 * xx * zz:
            continue
        direct = (xy * zz - yz * xz) / det
        echo = (yz * xx - xy * xz) / det
        score = direct * xy + echo * yz  # Equivalent to minimizing fit SSE.
        if best is None or score > best[0]:
            best = (score, d, direct, echo)
    if best is None or abs(best[2]) < 1e-12:
        raise ValueError("cannot separate direct and delayed paths")
    _, d, direct, echo = best
    baseline = sum((received[i] - direct_only * reference[i]) ** 2
                   for i in range(mid, n))
    fitted = sum((received[i] - direct * reference[i] - echo * reference[i - d]) ** 2
                 for i in range(mid, n))
    improvement = 1 - fitted / baseline if baseline > 1e-20 else 0.0
    if improvement < 0.1:
        return EchoFit(0, direct_only, 0.0, improvement)
    return EchoFit(d, direct, echo / direct, improvement)


def medley_capture(delay, gain, *, noise=0.0, direct=1.0, seed=123, frames=12):
    """Fixture only: return clean MEDLEY reference and impaired capture."""
    from gdmt_init import c_medley

    if delay < 0 or frames < 1 or noise < 0:
        raise ValueError("invalid simulated channel")
    ref = tuple(x for i in range(frames) for x in c_medley(i, 2))
    rng = random.Random(seed)
    rx = tuple(direct * (x + (gain * ref[i - delay] if i >= delay else 0.0))
               + (rng.gauss(0, noise) if noise else 0.0)
               for i, x in enumerate(ref))
    return ref, rx


def measure(delay, gain, *, prefix=CP, window=WINDOW, frames=32, seed=49,
            fir=((0, 1.0),), noise=0.0, channel_estimate=None, direct=1.0,
            channel_taps=None, estimated_taps=None):
    """Measure payload using the oracle, or only the supplied fit for FEQ."""
    if not 0 <= delay < N or not -1 < gain < 1:
        raise ValueError("need 0 <= delay < FFT length and abs(gain) < 1")
    if not 0 <= window <= prefix < N or frames < 1:
        raise ValueError("need 0 <= window <= prefix < FFT length and frames > 0")
    if not fir or any(lag < 0 for lag, _ in fir) or noise < 0:
        raise ValueError("need a causal nonempty FIR and nonnegative noise")
    rng = random.Random(seed)
    warm_rng = random.Random(seed + 1)
    noise_rng = random.Random(seed + 2)
    warm_noise = random.Random(seed + 3)
    labels, sent, stream = [], [], []
    step = N + prefix
    physical = (channel_taps if channel_taps is not None
                else ((0, direct), (delay, direct * gain)))
    if not physical or any(lag < 0 for lag, _ in physical):
        raise ValueError("need a causal nonempty channel")
    history = max(lag for lag, _ in fir) + max(lag for lag, _ in physical)
    warm_count = max(1, (history + step - 1) // step)
    # Use independently modulated history, never cyclic wraparound across
    # blocks. Keep payload seeds identical with or without the FIR.
    for f in range(1 - warm_count, frames + 1):
        source = warm_rng if f < 0 else rng
        label = {k: source.randrange(1 << BITS) for k in TONES}
        points = {k: modulate(label[k], BITS) for k in TONES}
        useful = synthesize(points, 1.0)
        stream.extend(useful[N - prefix:])
        stream.extend(useful)
        if f >= 1:
            labels.append(label)
            sent.append(points)

    noise_origin = (warm_count - 1) * step
    rx = [sum(w * stream[i - lag] for lag, w in physical if i >= lag)
          + ((noise_rng if i >= noise_origin else warm_noise).gauss(0, noise)
             if noise else 0.0)
          for i in range(len(stream))]
    if estimated_taps is not None:
        model = estimated_taps
    elif channel_estimate is not None:
        h = channel_estimate
        model = ((0, h.direct), (h.delay, h.direct * h.gain))
    else:
        model = physical
    # The fitted steady-state response cannot by itself undo ISI.
    response = {k: rotation(k, window - prefix) *
                sum(w * rotation(k, -lag) for lag, w in model) *
                sum(w * rotation(k, -lag) for lag, w in fir) for k in TONES}
    if any(abs(z) < 1e-12 for z in response.values()):
        raise ValueError("channel and FIR cancel an active tone")
    error2 = signal2 = 0.0
    wrong = 0
    for f in range(frames):
        start = (f + warm_count) * step + window
        samples = [sum(w * rx[t - lag] for lag, w in fir)
                   for t in range(start, start + N)]
        bins = spectrum(samples)
        for k in TONES:
            point = bins[k] / response[k]
            error2 += abs(point - sent[f][k]) ** 2
            signal2 += abs(sent[f][k]) ** 2
            wrong += demodulate(point, BITS) != labels[f][k]
    return EchoResult(100 * math.sqrt(error2 / signal2), wrong, frames * len(TONES))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=32)
    parser.add_argument("--noise", type=float, default=0.0,
                        help="additive receiver noise RMS in digital sample units")
    parser.add_argument("--train", action="store_true",
                        help="fit a two-tap model from separate MEDLEY samples")
    parser.add_argument("--echo-delay", type=int, default=64, help="trained fixture echo lag")
    parser.add_argument("--echo-gain", type=float, default=0.7, help="trained fixture echo gain")
    args = parser.parse_args()
    if args.train:
        ref, received = medley_capture(args.echo_delay, args.echo_gain, noise=args.noise)
        fit = fit_echo(ref, received)
        fir = fit.shortener(CP)
        print(f"MEDLEY fit: delay={fit.delay} samples, relative gain={fit.gain:.4f}, "
              f"held-out error reduction={fit.improvement:.1%}")
        filtered_label = "With receive FIR" if len(fir) > 1 else "FIR bypassed"
        for label, taps in (("Estimated FEQ only", ((0, 1.0),)), (filtered_label, fir)):
            r = measure(args.echo_delay, args.echo_gain, window=CP, frames=args.frames,
                        noise=args.noise, fir=taps, channel_estimate=fit)
            print(f"{label}: {len(taps)} coefficients, EVM={r.evm_percent:.2f}%, "
                  f"wrong points={r.wrong_points}/{r.total_points}")
        return
    print(f"Isolated QAM bench, exact per-tone equalizer, noise RMS={args.noise:g}")
    for label, delay, gain, prefix, window in (
        ("Short echo, early FFT", 16, 0.7, CP, 8),
        ("Short echo, valid FFT", 16, 0.7, CP, WINDOW),
        ("Long echo, latest legal FFT", 64, 0.7, CP, CP),
        ("Long echo, extra guard (control)", 64, 0.7, 64, 64),
    ):
        r = measure(delay, gain, prefix=prefix, window=window, frames=args.frames, noise=args.noise)
        print(f"{label:33} echo={delay:2}, prefix={prefix:2}, FFT={window:2}  "
              f"EVM={r.evm_percent:6.2f}%  wrong points={r.wrong_points}/{r.total_points}")

    for count in (2, 5, 8, 12):
        r = measure(64, 0.7, window=CP, frames=args.frames, noise=args.noise,
                    fir=inverse_fir(64, 0.7, count))
        print(f"Long echo, {count:2}-term receive FIR     echo=64, prefix=32, FFT=32  "
              f"EVM={r.evm_percent:6.2f}%  wrong points={r.wrong_points}/{r.total_points}")


if __name__ == "__main__":
    main()
