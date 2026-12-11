"""Fractional sampling and receiver timing recovery for the PCM bench."""
import cmath
import math
from functools import lru_cache

from dmt import N, SYMBOL, rotation, spectrum, synthesize

MAX_PPM = 100
_MAX_PERIOD_CORRECTION = MAX_PPM / (1e6 - MAX_PPM)
_UPSAMPLE = 4
_PHASES = 4096
_TAPS = tuple(range(-3, 5))


def offset_ppm(rate):
    """Convert a receive-period correction to its relative frequency offset."""
    return rate / (1 - rate) * 1e6


def bounded_rate(rate):
    return max(-_MAX_PERIOD_CORRECTION, min(_MAX_PERIOD_CORRECTION, rate))


@lru_cache(maxsize=_PHASES)
def _interpolation_weights(phase):
    """Eight-point Lagrange interpolation on the oversampled transmit grid."""
    x = phase / _PHASES
    return tuple(math.prod((x - j) / (i - j) for j in _TAPS if j != i) for i in _TAPS)


class Waveform:
    """One DMT symbol at the transmitter, before the receiver's sampler."""

    def __init__(self, samples, bins, scale, clip_level):
        self.samples = samples
        self.bins = bins
        self.scale = scale
        self.clip_level = clip_level
        self._grid = None

    def sample(self, offset):
        """Evaluate the waveform at a fractional offset from the prefix start."""
        prefix = len(self.samples) - N
        position = ((offset - prefix) * _UPSAMPLE) % (N * _UPSAMPLE)
        index = math.floor(position)
        phase = round((position - index) * _PHASES)
        if phase == _PHASES:
            index = (index + 1) % (N * _UPSAMPLE)
            phase = 0
        if self._grid is None:
            bins = self.bins
            if bins is None:
                bins = {k: z for k, z in enumerate(spectrum(self.samples[-N:])[1:N // 2], 1)
                        if abs(z) > 1e-12}
            rows = [synthesize({k: z * rotation(k, i / _UPSAMPLE) for k, z in bins.items()},
                               self.scale) for i in range(_UPSAMPLE)]
            grid = [value for point in zip(*rows) for value in point]
            self._grid = grid[-3:] + grid + grid[:4]
        value = sum(x * w for x, w in zip(self._grid[index:index + 8],
                                          _interpolation_weights(phase)))
        if self.clip_level is not None:
            value = max(-self.clip_level, min(self.clip_level, value))
        return value


class Sampler:
    """Receiver clock running against the transmitter's nominal sample grid."""

    def __init__(self, ppm, *, reciprocal=False):
        if not math.isfinite(ppm) or abs(ppm) > MAX_PPM:
            raise ValueError(f"sample-clock offset must be within ±{MAX_PPM} ppm")
        ratio = 1 + ppm * 1e-6
        self.period = ratio if reciprocal else 1 / ratio
        self.fraction = 0.0
        self.displacement = 0

    def window(self, phase, rate, count=SYMBOL):
        start = self.fraction + phase
        step = self.period + rate
        return start, step, math.floor(start + count * step)

    def advance(self, start, step, consumed, count=SYMBOL):
        self.fraction = start + count * step - consumed
        self.displacement += consumed - count


class TimingLoop:
    """Steer sampling phase and period from phase errors in received tones."""

    def __init__(self, *, rate=0.0):
        self.phase, self.rate = 0.0, rate
        self.peak_error = 0.0

    def observe(self, points, expected):
        # For small offsets, the phase of a received/expected tone pair is
        # proportional to its bin number. Weight the fit by tone power.
        slope = power = reference_power = 0.0
        for k, z in expected.items():
            cross = points[k] * z.conjugate()
            slope += k * cross.imag
            power += k * k * cross.real
            reference_power += k * k * abs(z) ** 2
        if power <= 0.25 * reference_power:
            self.phase = 0.0
            return 0.0
        error = slope / power * N / math.tau
        if abs(error) > 0.75:
            self.phase = 0.0
            return 0.0
        self.peak_error = max(self.peak_error, abs(error))
        self.phase = -0.30 * error
        self.rate = bounded_rate(self.rate - 0.025 * error / SYMBOL)
        return error

    def report(self):
        # A faster free-running receiver samples early and requires a
        # positive period correction to match the transmitter.
        return {"estimated_ppm": offset_ppm(self.rate),
                "peak_error_samples": self.peak_error}


class ReverbClock:
    """Estimate free-running period from the phase slope of a repeated waveform."""

    def __init__(self, bins):
        self.bins = tuple(bins)
        self.previous = None
        self.count = 0
        self.phase = dict.fromkeys(self.bins, 0.0)
        self.sum_phase = dict.fromkeys(self.bins, 0.0)
        self.sum_step_phase = dict.fromkeys(self.bins, 0.0)

    def observe(self, coefficients, *, bipolar=False):
        current = {k: coefficients[k] for k in self.bins}
        if self.previous is not None:
            crosses = {k: current[k] * self.previous[k].conjugate() for k in self.bins}
            if bipolar:
                crosses = {k: z if z.real >= 0 else -z for k, z in crosses.items()}
            increments = {k: cmath.phase(z) for k, z in crosses.items()}
            if bipolar and any(abs(angle) > 0.2 for angle in increments.values()):
                return False
            for k, angle in increments.items():
                self.phase[k] += angle
                self.sum_phase[k] += self.phase[k]
                self.sum_step_phase[k] += self.count * self.phase[k]
        self.previous = current
        self.count += 1
        return True

    def correction(self):
        centered = (self.count - 1) / 2
        variance = self.count * (self.count * self.count - 1) / 12
        slope = sum(k * (self.sum_step_phase[k] - centered * self.sum_phase[k]) for k in self.bins)
        rate = -slope / (variance * math.tau * sum(k * k for k in self.bins))
        return bounded_rate(rate)


def interpolate(samples, at):
    """Interpolate a point with three samples of history and four of look-ahead."""
    index = math.floor(at)
    phase = round((at - index) * _PHASES)
    if phase == _PHASES:
        index += 1
        phase = 0
    return sum(x * w for x, w in zip(samples[index - 3:index + 5],
                                      _interpolation_weights(phase)))
