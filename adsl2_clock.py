"""Free-running ADSL2 sample clocks and received-waveform timing estimates."""
from array import array
import ctypes
import math

import clock_recovery as cr
import dmt


class _Sources(ctypes.Structure):
    """Sources layout of native/src/adsl.rs, with one contiguous waveform."""
    _fields_ = [('count', ctypes.c_size_t)] + [
        (key, ctypes.c_void_p) for key in ('start', 'length', 'grid', 'clip')]


class Wire:
    """Physical sampler. Only the simulator has the oscillator ratio."""
    def __init__(self, ppm, upstream, delay=0):
        self.upstream = upstream
        self.period = cr.Sampler(ppm, reciprocal=upstream).period
        self.delay = delay
        self.reset()

    def reset(self):
        self.grid = array('d', [0.])*(3+4*self.delay)  # three interpolation history points
        self.cursor = self.offset = 0.
        self.previous = None
        self.epoch = self.origin = 0.
        self.scale = self.period

    def append(self, bins, scale, n, prefix):
        # Four times the line grid also resolves tones just below Nyquist.
        if self.previous != bins:
            self.previous = bins
            self.wave = array('d', dmt.synthesize(bins, scale, 4*n)) if bins else array('d', [0.])*(4*n)
        if prefix:
            self.grid.extend(self.wave[-4*prefix:])
        self.grid.extend(self.wave)

    def slip(self, at, count):
        pos = 3+4*at
        if count < 0:
            del self.grid[pos:pos-4*count]
        else:
            self.grid[pos:pos] = array('d', [0.])*(4*count)

    def trim(self, count):
        del self.grid[:4*count]

    def arrived(self, local_time):
        """Map local elapsed samples to the transmitting end's timebase."""
        return self.origin+(local_time-self.epoch)*self.scale

    def set_rate(self, ppm, local_time):
        period = cr.Sampler(ppm, reciprocal=self.upstream).period
        self.steer(period, local_time)
        self.period = period

    def steer(self, scale, local_time):
        self.origin = self.arrived(local_time)
        self.epoch = local_time
        self.scale = scale

    def window(self, at, phase, rate):
        # The remote ADC is steered relative to its own oscillator. The
        # central ADC samples the arriving, possibly steered, remote DAC.
        step = (self.scale if self.upstream else self.period)+rate
        return at+self.offset+(at-self.cursor)*(step-1)+phase, step

    def read(self, at, start, step, base, noise):
        # Noise is applied on the ADC grid. Keep phase across reads, including
        # any gap or overlap caused by a change in receiver window position.
        self.cursor = at+len(noise)
        self.offset = (start-at)+len(noise)*(step-1)
        x = start-base
        # The kernel expects 3 history + 4*N grid + 4 lookahead points.
        # Keep the final wire sample for lookahead; no periodic wrap is read.
        n = (len(self.grid)-7)//4
        if x < 0 or x+(len(noise)-1)*step >= n:
            raise ValueError('clocked read outside available waveform')
        lib = dmt.native()
        if lib is not None:
            zero, length, clip = ctypes.c_double(0.), ctypes.c_double(n), ctypes.c_double(math.nan)
            pointer = ctypes.c_void_p(dmt.address(self.grid))
            table = _Sources(1, *(ctypes.addressof(v) for v in (zero, length, pointer, clip)))
            raw = array('d', [0.])*len(noise)
            addr = dmt.address(raw)
            if lib.oa_clocked_samples(n, 0, len(noise), x, step, 0., ctypes.byref(table),
                                      dmt.address(cr.interpolation_table()), addr, 0, 0, addr, addr):
                raise ValueError('clocked interpolation failed')
            return [sample+v for sample, v in zip(raw, noise)]
        return [cr.interpolate(self.grid, 3+4*(x+i*step))+v for i, v in enumerate(noise)]


def acquire(blocks, tones):
    """Fit phase slopes of loud repeated tones, ignoring the noise-only tail."""
    power = {k: sum(abs(row[k])**2 for row in blocks) for k in tones}
    peak = max(power.values())
    usable = [k for k in tones if power[k] >= .01*peak]
    fit = cr.ReverbClock(usable)
    for row in blocks:
        fit.observe(row)
    return fit.correction()


class Loop:
    """Phase and sample-period corrections from equalized tones only."""
    def __init__(self, profile):
        self.profile = profile
        self.phase = self.rate = self.peak = 0.
        self.acquired = None

    def train(self, blocks, tones):
        correction = acquire(blocks, tones)
        self.rate = cr.bounded_rate(self.rate+correction)
        self.acquired = self.rate
        # Refer the averaged spectrum to the *end* of the measurement.
        return {k: sum(row[k]*dmt.rotation(k, (i+.5-len(blocks))*correction*self.profile.size,
                                           self.profile.size) for i, row in enumerate(blocks))/len(blocks)
                for k in tones}

    def observe(self, points, expected, weights, sign=1):
        # Small-error phase slope weighted by estimated received tone power.
        slope = power = reference = 0.
        for k, v in expected.items():
            cross = sign*points[k]*v.conjugate()
            w = k*weights[k]
            slope += w*cross.imag
            power += w*k*cross.real
            reference += w*k*abs(v)**2
        if power <= .5*reference:
            return
        error = slope/power*self.profile.size/math.tau
        if abs(error) > .5:
            return
        self.peak = max(self.peak, abs(error))
        self.phase = -.3*error
        self.rate = cr.bounded_rate(self.rate-.012*error/self.profile.symbol)

    @property
    def ppm(self):
        return cr.offset_ppm(self.rate)
