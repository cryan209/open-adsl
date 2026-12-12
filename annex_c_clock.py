"""Annex C sampling clock and decision-directed timing loop."""
from collections import deque

import clock_recovery as clock
from gdmt_messages import MessageError


class LineClock:
    """Sample a DMT waveform at receiver time, preserving phase across blocks.

    Only the sampler knows the oscillator offset. The initial correction
    comes from G.hs. Subsequent corrections come from received tones.
    """

    def __init__(self, ppm, side, seed_rate):
        self.adc = clock.Sampler(ppm, reciprocal=side == "R")
        self.loop = clock.TimingLoop(rate=seed_rate)
        self.initial = clock.offset_ppm(seed_rate)
        self.dac_correction = None
        self.updates = 0
        self.samples = 0
        self._waveforms = {}
        self.correction = 0.
        self.history = deque(maxlen=1024)

    def tie_remote_dac(self, remote):
        """10.5.1. Latch the remote ADC period trim onto its DAC at lock.

        The upstream sampler sees the reciprocal of that corrected
        oscillator. Its initial residual estimate uses only G.hs readings.
        Further receiver adjustments are digital interpolation corrections.
        """
        if self.samples or self.dac_correction is not None:
            raise ValueError("DAC trim must precede R-REVERB1")
        self.dac_correction = remote.loop.rate
        self.adc.period = 1 / (remote.adc.period + self.dac_correction)
        estimated_period = 1 / (1 - self.loop.rate) + self.dac_correction
        self.loop.rate = clock.bounded_rate(1 - 1 / estimated_period)

    def hold(self):
        """Use the average applied correction over the last locked interval.

        An instantaneous decision error becomes a large drift when held for
        thousands of quiet symbols. Include phase nudges in the estimate.
        """
        if len(self.history) >= 64:
            start, first = self.history[0]
            end, last = self.history[-1]
            if end > start:
                self.loop.rate = clock.bounded_rate((last-first)/(end-start))
        self.history.clear()

    def sample(self, samples):
        n = len(samples)
        start, step, consumed = self.adc.window(self.loop.phase, self.loop.rate, n)
        self.correction += self.loop.phase + n*self.loop.rate
        self.loop.phase = 0.
        start_offset = start + self.adc.displacement
        self.adc.advance(start, step, consumed, n)
        self.samples += n
        if abs(start_offset) >= 1:
            raise MessageError("Annex C sample clock lost lock")
        # Reuse interpolation grids for repeated REVERB and message blocks.
        key = id(samples)
        if key not in self._waveforms:
            if not any(samples):
                return samples
            # One downstream PRD period, including the FEXT-only gap.
            if len(self._waveforms) >= 512:
                self._waveforms.pop(next(iter(self._waveforms)))
            self._waveforms[key] = clock.Waveform(samples, None, 1., None)
        waveform = self._waveforms[key]
        if abs(start_offset) + n*abs(step-1) < 1/32768:
            return samples
        return tuple(waveform.sample(start_offset + i*step) for i in range(n))

    def observe(self, spectrum, expected, gains):
        used = {k: v for k, v in expected.items() if v and gains.get(k)}
        if not used:
            return
        points = {k: spectrum[k] / gains[k] for k in used}
        self.loop.observe(points, used)
        self.history.append((self.samples, self.correction))
        self.updates += 1

    def report(self):
        report = self.loop.report()
        if self.dac_correction is not None:
            report["residual_ppm"] = report["estimated_ppm"]
            report["estimated_ppm"] -= 1e6 * self.dac_correction
        return dict(report, handshake_ppm=self.initial, updates=self.updates,
                    samples=self.samples, displacement_samples=self.adc.displacement+self.adc.fraction)
