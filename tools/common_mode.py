"""Drive both wires equally, then measure conversion and sampled G.dmt delivery."""
import argparse
import cmath
from dataclasses import dataclass
import math
from typing import Optional

import copper
import dmt
import metallic
import mixed_pair
from tools import early_qam, radsl_packets as packets

FS = 2208000
GRID = FS/512


@dataclass(frozen=True)
class Prediction:
    hz: float
    phasor: complex  # peak voltage at first sample AFTER the quiet recording

    def wave(self, n):
        omega = math.tau*self.hz/FS
        return [(self.phasor*cmath.exp(1j*omega*i)).real for i in range(n)]


def predict(samples):
    """Fit one stationary sinusoid. Refuse weak or non-predictive estimates."""
    n = 8192
    if len(samples) < n:
        raise ValueError('need 8192 quiet ADC samples')
    x = samples[-n:]
    train = 6144
    bins = dmt.float_fft(x[:train]+[0.]*(2*n-train))
    k = max(range(33*32, 256*32), key=lambda i: abs(bins[i]))
    omega = math.tau*k/(2*n)
    if not abs(bins[k]):
        return None
    # Residual phase between two halves gives a sub-bin frequency correction.
    half = train//2
    for _ in range(3):
        a, b = (sum(x[i]*cmath.exp(-1j*omega*i) for i in range(start, start+half))
                for start in (0, half))
        omega += cmath.phase(b*a.conjugate())/half
    if not math.tau*33/512 <= omega < math.pi:
        return None
    amp = 2*sum(x[i]*cmath.exp(-1j*omega*i) for i in range(train))/train
    residual = sum((x[i]-(amp*cmath.exp(1j*omega*i)).real)**2 for i in range(train, n))
    if residual >= .1*sum(v*v for v in x[train:]):
        return None
    return Prediction(omega*FS/math.tau, amp*cmath.exp(1j*omega*n))


class Radio(mixed_pair.Line):
    """A free-running sinusoidal common-mode source at one cable end."""
    def __init__(self, circuit, frequency, mv, end='R', *, noise=-140, seed=1):
        if not 0 < frequency < FS/2 or end not in ('C', 'R'):
            raise ValueError('expected a frequency below Nyquist and end C or R')
        copper._nonnegative(mv)
        super().__init__(circuit, FS, noise=noise, seed=seed)
        self.frequency, self.mv, self.end = frequency, mv, end

    def push(self, central, remote):
        omega = math.tau*self.frequency/self.fs
        peak = self.mv*math.sqrt(2)/1000
        wave = [peak*math.sin(i*omega) for i in range(self.at, self.at+len(central))]
        return super().push(central, remote, common_c=wave if self.end == 'C' else None,
                            common_r=wave if self.end == 'R' else None)


def avoid(samples, channel):
    """Quiet-receiver power screen with the same first difference as dmt_burst.

    No source frequency, level, location or joint parameters are inputs.
    Channel contains the normal control's per-tone voltage gain estimates.
    """
    windows = (len(samples)-1)//544
    if windows < 1:
        raise ValueError('expected at least one complete quiet window')
    powers = dict.fromkeys(channel, 0.)
    for i in range(windows):
        start = 1+544*i
        bins = dmt.float_fft([samples[j]-samples[j-1] for j in range(start, start+512)])
        for k in powers:
            powers[k] += 2*abs(bins[k]/512)**2/windows
    # -40 dBm/Hz into 100 ohm times one bin. Compensate differentiator gain.
    return tuple(k for k, gain in channel.items()
                 if powers[k] > .04*1e-5*GRID*abs(gain*2*math.sin(math.pi*k/512))**2)


@dataclass(frozen=True)
class Result:
    rms_mv: float
    excluded: tuple
    original: packets.Delivery
    adapted: Optional[packets.Delivery]
    prediction: Optional[Prediction]
    cancelled: Optional[packets.Delivery]


def trial(circuit, *, frequency=623000, mv=50, end='R', seed=1, noise=-140, predict_tone=False):
    def wire():
        return Radio(circuit, frequency, mv, end, seed=seed, noise=noise)

    original, adapted = wire(), wire()
    silence = [0.]*(original.taps+1+16*544)
    _, rx = original.push(silence, silence)
    adapted.push(silence, silence)
    rx = rx[original.taps:]
    channel = {k: circuit.gain(k*GRID) for k, b in early_qam.loading(circuit, noise, 6, 8).items() if b}
    excluded = avoid(rx, channel)
    packet = bytes(i % 251 for i in range(1500))
    stream = packets.cells(packet)
    before = packets.gdmt(circuit, stream, packet, noise, seed, line=original)
    if before is None:
        raise ValueError('fixed bearer unavailable without interference')
    after = packets.gdmt(circuit, stream, packet, noise, seed, line=adapted, exclude=excluded)
    estimate = predict(rx) if predict_tone else None
    cancelled = None
    if estimate is not None:
        # Replay a third identical launch. Subtract the extrapolated waveform
        # at the differential receiver; never query the generator's phase.
        control = wire()
        control.push(silence, silence)
        duration = original.at-control.at
        control.inject(control.at, 'R', (-v for v in estimate.wave(duration)))
        cancelled = packets.gdmt(circuit, stream, packet, noise, seed, line=control)
    return Result(1000*math.sqrt(sum(x*x for x in rx)/len(rx)), excluded, before, after,
                  estimate, cancelled)


def ranges(tones):
    blocks = []
    for k in sorted(tones):
        if not blocks or k != blocks[-1][1]+1:
            blocks.append([k, k])
        else:
            blocks[-1][1] = k
    return ', '.join(str(a) if a == b else f'{a}-{b}' for a, b in blocks)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('metres', nargs='?', type=float, default=3000)
    p.add_argument('--from-r', type=float, default=100, help='fault position measured from R, in metres')
    p.add_argument('--gauge', type=int, choices=(24, 26), default=26)
    p.add_argument('--hz', type=float, default=623000)
    p.add_argument('--mv', type=float, default=50, help='incident common voltage, mV RMS')
    p.add_argument('--end', choices=('C', 'R'), default='R')
    p.add_argument('--joint', type=float, default=10, help='total series resistance, ohms')
    p.add_argument('--earth', type=float, default=1000, help='tip to earth, ohms')
    p.add_argument('--seed', type=int, default=1)
    p.add_argument('--predict', action='store_true', help='also extrapolate a stable received tone')
    args = p.parse_args()
    try:
        left = copper.Cable(args.metres-args.from_r, args.gauge)
        right = copper.Cable(args.from_r, args.gauge)
        faults = {'healthy': metallic.Joint(), 'split': metallic.Joint(args.joint/2, args.joint/2),
                  'tip': metallic.Joint(args.joint), 'ring': metallic.Joint(0, args.joint),
                  'earth': metallic.Contact('tip', args.earth)}
        print(f'{args.hz:g} Hz, {args.mv:g} mV RMS common incident at {args.end}, {args.metres:g} m trunk')
        print('case     loss dB   converted mV   quiet mV    raw errors/PDU   avoided   new errors/PDU')
        for name, fault in faults.items():
            circuit = mixed_pair.Circuit(left, fault, right)
            r = trial(circuit, frequency=args.hz, mv=args.mv, end=args.end, seed=args.seed,
                      predict_tone=args.predict)
            conversion = circuit.conversion(args.hz)
            gain = conversion.s22 if args.end == 'R' else conversion.s21
            def status(delivery):
                if delivery is None:
                    return 'no rate'
                return f'{delivery.errors}/{"OK" if delivery.intact else "lost"}'
            print(f'{name:7} {circuit.loss_db(args.hz):8.3f} {args.mv*abs(gain):14.5f} {r.rms_mv:10.5f}'
                  f' {status(r.original):>17} {len(r.excluded):9} {status(r.adapted):>16}')
            if r.excluded:
                print('         avoid:', ranges(r.excluded))
            if args.predict:
                if r.prediction is None:
                    print('         no stable in-band tone')
                else:
                    print(f'         measured {r.prediction.hz:.3f} Hz; '
                          f'original allocation after subtraction: {status(r.cancelled)}')
    except ValueError as exc:
        p.error(str(exc))


if __name__ == '__main__':
    main()
