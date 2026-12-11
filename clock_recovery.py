"""Fractional SHOWTIME sampling and a receiver timing loop."""
import math
from functools import lru_cache

from dmt import CP, N, SYMBOL, rotation, synthesize

MAX_PPM = 100
_MAX_PERIOD_CORRECTION = MAX_PPM / (1e6 - MAX_PPM)
_UPSAMPLE = 4
_PHASES = 4096
_TAPS = tuple(range(-3, 5))


@lru_cache(maxsize=_PHASES)
def _interpolation_weights(phase):
    """Eight-point Lagrange interpolation on the oversampled transmit grid."""
    x = phase / _PHASES
    return tuple(math.prod((x - j) / (i - j) for j in _TAPS if j != i) for i in _TAPS)


class Waveform:
    """One prefixed symbol at the transmitter, before the receiver's sampler."""

    def __init__(self, samples, bins, scale, clip_level):
        self.samples = samples
        self.bins = bins
        self.scale = scale
        self.clip_level = clip_level
        self._grid = None

    def sample(self, offset):
        """Evaluate the waveform at a fractional offset from the prefix start."""
        position = ((offset - CP) * _UPSAMPLE) % (N * _UPSAMPLE)
        index = math.floor(position)
        phase = round((position - index) * _PHASES)
        if phase == _PHASES:
            index = (index + 1) % (N * _UPSAMPLE)
            phase = 0
        if self._grid is None:
            rows = [synthesize({k: z * rotation(k, i / _UPSAMPLE) for k, z in self.bins.items()},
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

    def window(self, phase, rate):
        start = self.fraction + phase
        step = self.period + rate
        return start, step, math.floor(start + SYMBOL * step)

    def advance(self, start, step, consumed):
        self.fraction = start + SYMBOL * step - consumed
        self.displacement += consumed - SYMBOL


class TimingLoop:
    """Steer sampling phase and period from phase errors in received tones."""

    def __init__(self):
        self.phase = self.rate = 0.0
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
        self.rate = max(-_MAX_PERIOD_CORRECTION,
                        min(_MAX_PERIOD_CORRECTION, self.rate - 0.025 * error / SYMBOL))
        return error

    def report(self):
        # A faster free-running receiver samples early and requires a
        # positive period correction to match the transmitter.
        return {"estimated_ppm": self.rate / (1 - self.rate) * 1e6,
                "peak_error_samples": self.peak_error}
