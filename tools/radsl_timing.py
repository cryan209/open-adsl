"""Free-running remote sample clock and buffered CAP startup and data recovery."""
import math

import copper
from tools import radsl_alert as alert, radsl_stream as stream
from tools.radsl_duplex import quantize


def preamble_rate(adc, sps):
    """Measure slip over 42 complete repetitions inside the S0 preamble."""
    period = len(alert.PN)*sps
    start, span = 4*period, 42*period
    if len(adc) < alert.CYCLES*period:
        raise stream.ClockLoss('short S0 preamble')
    ref = adc[start:start+10*period]
    return stream.displacement(ref, adc, start+span, math.ceil(span*.0001)+1)/span


class Tracker:
    """Recover rate from bracketing probes, phase from the first burst.

    The receiver sees local ADC samples only. Integer slips are confined to
    the gap between launches, leaving a fractional correction inside each.
    """
    def __init__(self):
        self.reference = None
        self.rate = self.phase = 0.

    def align(self, adc, carrier, *, training=False):
        sps = len(adc)//carrier.count
        filtered = stream.preselect(adc, carrier)
        # Short S5 and coefficient records use the longer S0 clock ruler.
        rate = self.rate if training else stream.estimate(filtered, sps)
        begin, end = 32*sps, 96*sps
        # Compare the probes at a common sample rate. Otherwise the change
        # in slope since acquisition biases the apparent phase at the probe
        # centre (over 0.2 sample for a 105 ppm step at 32 samples/symbol).
        head = stream.resample(filtered[:end+32], 1+rate, periodic=False)
        if self.reference is None:
            # Retain the training arrival phase; the FFE learns this origin.
            self.reference = head[begin:end]
        else:
            self.phase = stream.displacement(self.reference, head, begin, 12)*(1+rate)
        self.rate = rate
        return stream.resample(filtered, 1+self.rate, offset=self.phase, periodic=False)


class Clocks:
    def __init__(self, ppm, *, track=True):
        self.set_rate(ppm)
        self.drift = self.origin = 0.
        self.track = track
        self.down, self.up = Tracker(), Tracker()
        self.elapsed = self.slips = 0

    def set_rate(self, ppm):
        """Change the oscillator at a burst boundary, preserving accumulated phase."""
        if not -100 <= ppm <= 100:
            raise ValueError('remote clock must be within 100 ppm')
        self.ppm = ppm
        self.ratio = 1+ppm/1e6

    def capture(self, line, ds, us):
        """Line runs at C's clock. R's DAC and ADC share a second oscillator."""
        phase = self.drift-self.slips
        launch = stream.resample(us, self.ratio, offset=phase, periodic=False)
        quiet = [0.]*line.delay
        c, r = line.push(ds+quiet, launch+quiet)
        self.elapsed += len(c)
        self.drift += len(c)*(self.ratio-1)
        remote = stream.resample(r[line.delay:], 1/self.ratio, offset=-phase/self.ratio,
                                 periodic=False)
        return c[line.delay:], remote

    def finish(self, duration):
        # The remote adjusts its next launch and receive cursor from its
        # downstream estimate. No access to the physical rate in this loop.
        if self.track:
            self.slips += round(self.origin+self.down.phase+self.down.rate*duration)


class Startup:
    """Half-duplex ADC adapter. Reacquisition never resets oscillator phase."""
    def __init__(self, line, clocks, bits):
        self.line, self.clocks, self.bits = line, clocks, bits
        self.fs = line.fs
        clocks.down, clocks.up = Tracker(), Tracker()
        self.begin = clocks.elapsed
        self.cursor = 0.

    def _read(self, launch, psd, upstream):
        scale = math.sqrt(copper.Z*10**((psd-30)/10))
        signal = [x*scale for x in launch]
        quiet = [0.]*len(signal)
        c, r = self.clocks.capture(self.line, quiet if upstream else signal,
                                   signal if upstream else quiet)
        adc, _ = quantize(c if upstream else r, self.bits, 5)
        return [x/scale for x in adc]

    def burst(self, launch, fs, psd, *, upstream):
        """Measure each S0 direction before its symbols and trailer are read."""
        if fs != self.fs:
            raise ValueError('startup clock mismatch')
        adc = self._read(launch, psd, upstream)
        tracker = self.clocks.up if upstream else self.clocks.down
        rate = preamble_rate(adc, fs//alert.RATES['up' if upstream else 'down'])
        tracker.rate = rate
        if not upstream:
            # The remote has also been running during its own poll. Move
            # whole samples into the guard before the first S5 launch.
            advance = rate*(self.clocks.elapsed-self.begin)
            self.clocks.slips += round(advance)
            # Training absorbs the residual phase into the equalizer. The
            # cursor controller still needs it to centre subsequent guards.
            self.clocks.origin = advance-round(advance)
        return stream.resample(adc, 1+rate, periodic=False)

    def train(self, launch, psd, upstream, carrier):
        adc = self._read(launch, psd, upstream)
        tracker = self.clocks.up if upstream else self.clocks.down
        aligned = tracker.align(adc, carrier, training=True)
        # During R's own transmission it cannot observe a fresh downstream
        # probe. Advance the previously acquired estimate instead.
        if not upstream:
            self.cursor = self.clocks.origin+tracker.phase
        self.cursor += self.clocks.down.rate*(len(adc)+self.line.delay)
        slip = round(self.cursor)
        self.clocks.slips += slip
        self.cursor -= slip
        return aligned
