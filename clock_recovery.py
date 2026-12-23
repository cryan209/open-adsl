"""Fractional sampling and receiver timing recovery for the PCM bench."""
from array import array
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


@lru_cache(maxsize=None)
def interpolation_table():
    """_interpolation_weights for every phase, flat, for the native sampler."""
    return array("d", (w for phase in range(_PHASES) for w in _interpolation_weights(phase)))


class Waveform:
    """One DMT symbol at the transmitter, before the receiver's sampler."""

    def __init__(self, samples, bins, scale, clip_level):
        self.samples = samples
        self.bins = bins
        self.scale = scale
        self.clip_level = clip_level
        self._grid = None
        self._grid_array = None

    def grid(self):
        """The oversampled transmit grid, padded for the interpolator."""
        if self._grid is None:
            bins = self.bins
            if bins is None:
                bins = {k: z for k, z in enumerate(spectrum(self.samples[-N:])[1:N // 2], 1)
                        if abs(z) > 1e-12}
            rows = [synthesize({k: z * rotation(k, i / _UPSAMPLE) for k, z in bins.items()},
                               self.scale) for i in range(_UPSAMPLE)]
            grid = [value for point in zip(*rows) for value in point]
            self._grid = grid[-3:] + grid + grid[:4]
        return self._grid

    def grid_array(self):
        """grid() as an array, for the native sampler."""
        if self._grid_array is None:
            self._grid_array = array("d", self.grid())
        return self._grid_array

    def sample(self, offset):
        """Evaluate the waveform at a fractional offset from the prefix start."""
        prefix = len(self.samples) - N
        position = ((offset - prefix) * _UPSAMPLE) % (N * _UPSAMPLE)
        index = math.floor(position)
        phase = round((position - index) * _PHASES)
        if phase == _PHASES:
            index = (index + 1) % (N * _UPSAMPLE)
            phase = 0
        self.grid()
        # Match the Rust wave() tap order. Python 3.12+ sum() compensates
        # floating-point error, which changes some fractional samples by an ulp.
        value = 0.0
        for x, w in zip(self._grid[index:index + 8], _interpolation_weights(phase)):
            value += x * w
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
    """Estimate free-running period from the phase slope of a repeated waveform.

    With ``bipolar`` the waveform may invert between observations. Each
    block's phase step is folded to the nearer polarity. Until MIN_FIT blocks
    are accepted, a step that deviates by more than EARLY_GATE on any
    carrier is skipped. After that, each block is compared with the phase
    line fitted so far and skipped beyond GATE. These catch polarity
    transitions inside a block and noise. A block passed to ``skip`` is
    also skipped. The next block is compared with the last accepted one.
    The measurement ends after more than MAX_GAP blocks without one.
    ``count`` counts accepted blocks, and the regression uses each block's
    actual index. The gates are bench choices.
    """

    MAX_GAP = 8
    MIN_FIT = 16
    EARLY_GATE = 0.5
    GATE = 0.2

    def __init__(self, bins):
        self.bins = tuple(bins)
        self.previous = None
        self.count = 0
        self.index = 0
        self.last = 0
        self.sum_index = 0
        self.sum_square = 0
        self.phase = dict.fromkeys(self.bins, 0.0)
        self.sum_phase = dict.fromkeys(self.bins, 0.0)
        self.sum_step_phase = dict.fromkeys(self.bins, 0.0)

    def observe(self, coefficients, *, bipolar=False):
        """Return False once more than MAX_GAP blocks in a row are skipped."""
        current = {k: coefficients[k] for k in self.bins}
        index = self.index
        self.index += 1
        if self.previous is not None:
            crosses = {k: current[k] * self.previous[k].conjugate() for k in self.bins}
            if bipolar:
                # Gate and fold about the fitted phase line once there is one,
                # so a noisy reference block does not bias later comparisons.
                expected = self._expected(index)
                residuals = {k: z * cmath.exp(-1j * expected[k]) for k, z in crosses.items()}
                residuals = {k: z if z.real >= 0 else -z for k, z in residuals.items()}
                gate = self.GATE if self.count >= self.MIN_FIT else self.EARLY_GATE
                if any(abs(cmath.phase(z)) > gate for z in residuals.values()):
                    return self.index - self.last <= self.MAX_GAP
                increments = {k: cmath.phase(z) + expected[k] for k, z in residuals.items()}
            else:
                increments = {k: cmath.phase(z) for k, z in crosses.items()}
            for k, angle in increments.items():
                self.phase[k] += angle
                self.sum_phase[k] += self.phase[k]
                self.sum_step_phase[k] += index * self.phase[k]
        self.previous = current
        self.last = index
        self.count += 1
        self.sum_index += index
        self.sum_square += index * index
        return True

    def _expected(self, index):
        """Predicted phase change on each carrier from the last accepted block."""
        if self.count < self.MIN_FIT:
            return dict.fromkeys(self.bins, 0.0)
        drift = -math.tau * self.correction()
        centered = self.sum_index / self.count
        return {k: self.sum_phase[k] / self.count + k * drift * (index - centered) - self.phase[k]
                for k in self.bins}

    def skip(self):
        """Pass over an unusable block. False once the gap exceeds MAX_GAP."""
        self.index += 1
        return self.index - self.last <= self.MAX_GAP

    def correction(self):
        centered = self.sum_index / self.count
        variance = self.sum_square - centered * self.sum_index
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
    # Add in the Rust wave() tap order, as Waveform.sample does, rather than
    # with sum(), which compensates rounding from Python 3.12.
    value = 0.0
    for x, w in zip(samples[index - 3:index + 5], _interpolation_weights(phase)):
        value += x * w
    return value
