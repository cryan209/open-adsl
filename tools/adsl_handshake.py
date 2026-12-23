"""A43 negotiation on the same StreamLines that subsequently carry DMT."""
from dataclasses import replace
import math

import adsl2_init as init
from adsl2_messages import MessageError
import ghs
import ghs_pcm
from tools import nz_adsl, nz_ghs as hs, nz_training as training


class Port:
    """One G.hs endpoint, one local launch clock, one sampled far-end input."""
    def __init__(self, side, outgoing, incoming, transaction, config):
        self.outgoing, self.incoming = outgoing, incoming
        self.n = outgoing.profile.size
        self.factor = self.n//ghs_pcm.BLOCK
        self.modem = ghs_pcm.Modem(side, None, bool(incoming.wire) and config.clock_recovery,
                                   transaction=transaction)
        # A43 power per carrier relative to one MEDLEY 4-QAM tone (energy 2).
        dbm = -1.65 if side == 'r' else -3.65
        amp = math.sqrt(2*10**((dbm-outgoing.psd)/10)/ghs.GRID)
        self.signals = {self.modem.tx.positive: {k: amp for k in ghs.CARRIERS[side]},
                        self.modem.tx.negative: {k: -amp for k in ghs.CARRIERS[side]},
                        ghs_pcm.ZERO: {}}
        self.floor = None

    def launch(self):
        # The bench transmitter emits exactly one of the two A43 polarities
        # or silence. Synthesize it on the line grid, not a separate PCM pair.
        block = self.modem.tx.emit(self.modem.startup.tx)
        self.outgoing.send(self.signals[block], False)

    def pump(self):
        line = self.incoming
        line.trim()
        while True:
            samples = line.receive(line.rx_start, self.n, self.outgoing.launched,
                                   rate=self.modem.rx.clock_rate)
            if samples is None:
                break
            line.rx_start += self.n
            if self.modem.done:
                continue  # Keep the ADC running through the peer's final flags.
            # Integrate and decimate to G.hs's 1.104 MS/s. Measure the noise
            # floor in the initial delay block; don't amplify silence to flags.
            f = self.factor
            pcm = [sum(samples[i:i+f])/f for i in range(0, self.n, f)]
            rms = math.sqrt(sum(x*x for x in pcm)/len(pcm))
            if self.floor is None:
                self.floor = rms
            # On long loops the third A43 carrier can be weaker than
            # broadband noise but still strong after coherent projection.
            # Keep the quiet gain only until the block energy rises.
            scale = max(2*rms, 1e-20) if rms > 1.35*self.floor else max(24*self.floor, 1e-20)
            self.modem.observe(line.rx_start*1000//line.profile.sample_rate,
                               [x/scale for x in pcm], True)
        line.rx_rate = self.modem.rx.clock_rate


class NoMatch(init.InitError):
    """Both ends completed the exchange with an empty selection."""


class Handshake:
    """Fixed central preference, multi-mode remote. No implicit fallback."""
    def __init__(self, mode, offer=None):
        self.mode = mode
        self.offer = offer or hs.Offer(('2', 'L1', 'L2', '2+'), training.CASES['depth'])
        self.activations = 0
        self.selected = None
        self.frames = []

    def choose(self, peer):
        self.peer = peer
        return self.mode if self.mode in peer.modes else None

    def __call__(self, down, up, central, remote):
        self.peer = self.selected = None
        self.frames = []
        if min(up.delay, down.delay) < down.profile.size:
            raise ValueError('G.hs needs one quiet block for gain acquisition')
        if down.profile != training.PROFILES[self.mode]:
            raise ValueError('G.hs preference and line grid disagree')
        request = hs.Transaction(self.offer)
        reply = hs.Transaction(choose=self.choose)
        c = Port('c', down, up, reply, central)
        r = Port('r', up, down, request, remote)
        # A43 precedes the selected PSD mask (even Annex L uses all A43 tones).
        original = down.gain, up.gain
        for line, side in ((down, 'c'), (up, 'r')):
            gains = {}
            for k in ghs.CARRIERS[side]:
                physical = abs(line.loop.gain(k*ghs.GRID)) if line.loop else 1.
                # Remove DMT-specific PSD shaping, not additional post-startup loss.
                if line.initial_gain.get(k):
                    physical *= line.gain[k]/line.initial_gain[k]
                gains[k] = physical
            line.gain = gains
        try:
            while not (r.modem.done and c.modem.done):
                if down.launched >= 9*down.profile.sample_rate:
                    raise init.InitError(f'G.hs timeout: C={reply.state}, R={request.state}')
                now = up.wire.arrived(down.launched) if up.wire else down.launched
                (c if now <= up.launched else r).launch()
                c.pump()
                r.pump()
        finally:
            down.gain, up.gain = original
        if request.selected is None or request.selected != reply.selected:
            raise init.InitError('inconsistent G.hs selection')
        if not request.selected.modes:
            raise NoMatch('G.hs did not agree on a mode')
        self.activations += 1
        self.selected = request.selected
        self.frames = sorted((ms, side, payload) for side, tx in [('C', reply), ('R', request)]
                             for ms, payload in tx.frames)
        self.seconds = down.launched/down.profile.sample_rate
        self.launch = down.launched, up.launched
        self.rates = down.rx_rate, up.rx_rate
        for config, selection in ((central, reply.selected), (remote, request.selected)):
            mode, = selection.modes
            if mode != self.mode:
                raise init.InitError('unexpected G.hs selection')
            config.choose_params = training.receiver_policy(mode, selection.cap or training.ADSL2_CAP,
                                                            {}, adaptive_r=True)


class Automatic(Handshake):
    """First usable mode, not a capacity prediction. Retry on the same physical pair."""
    order = ('2+', '2', 'L2', 'L1')

    def __init__(self, offer=None):
        super().__init__(self.order[0], offer)
        self.attempts = []

    def connect(self, central, remote, down, up):
        # On a cold retrain first try the established mode, then lower preferences.
        candidates = self.order[self.order.index(self.mode):]
        for mode in candidates:
            if self.attempts and self.peer and mode not in self.peer.modes:
                continue
            self.mode = mode
            profile = training.PROFILES[mode]
            if self.attempts:
                for line in (down, up):
                    line.retune(profile, nz_adsl.spectrum(mode, line.direction))
            c = replace(central, tx_psd=nz_adsl.spectrum(mode, 'down'), packets=[])
            r = replace(remote, tx_psd=nz_adsl.spectrum(mode, 'up'), packets=[])
            try:
                result = init.activate(c, r, down, up, 1, 30000, self)
                if not result.showtime or result.central.report is None or result.remote.report is None:
                    raise init.InitError(f'{result.central.state}/{result.remote.state}')
            except (init.InitError, MessageError) as exc:
                # A43 acquisition errors are not a failed DMT profile. Only
                # a completed selection (or an explicit no-match) permits retry.
                if self.selected is None and not isinstance(exc, NoMatch):
                    raise
                self.attempts.append((mode, str(exc)))
                continue
            self.attempts.append((mode, 'SHOWTIME'))
            return result
        log = '; '.join(f'{mode}: {state}' for mode, state in self.attempts)
        raise init.InitError('no working ADSL2 mode: '+log)
