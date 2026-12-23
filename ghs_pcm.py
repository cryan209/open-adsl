"""Two G.hs endpoints negotiating G.dmt over simulated PCM."""
import argparse
from collections import deque
from itertools import islice
import random

import clock_recovery
from ghs import CARRIER_SETS, FS, carriers, REVERSAL, SPS, BitLane, correlators, frame, project, table, unframe
from ghs_negotiation import ANNEX_OPTION, AnnexA, DEFAULT_CAPABILITIES, Negotiation
from ghs_startup import FLAG, GALF, Signal, Startup

BLOCK = 256              # One period of the 4.3125 kHz grid.
BPS = SPS // BLOCK      # Fourier observations per DBPSK symbol.
FLIP = REVERSAL // BLOCK
ZERO = (0.0,) * BLOCK
OCTETS = {Signal.C_GALF: GALF, Signal.C_FLAG: FLAG, Signal.R_FLAG: FLAG}


class NegotiationTimeout(RuntimeError):
    """The PCM exchange exhausted its time budget."""

    def __init__(self, reason, elapsed_samples):
        super().__init__(reason)
        self.elapsed_samples = elapsed_samples


def rotations(octet):
    word = octet * 257
    return {((word << i) | (word >> (16 - i))) & 0xffff for i in range(8)}


WORDS = {octet: rotations(octet) for octet in (GALF, FLAG)}


class Transmitter:
    def __init__(self, side, annex="A", *, phase_octet=None):
        self.c_tones = None
        self.finish_galf = False
        self.modulator = None
        self.phase_octet = phase_octet
        self.phase_bits = 0
        self.raw_phase = False
        self.phase_complete = False
        self.positive = tuple(table(side, annex))
        self.negative = tuple(-x for x in self.positive)
        self.signal = None
        self.elapsed = 0
        self.phase = 1
        self.octet = None
        self.pending = deque()
        self.pending_phases = deque()
        self.stop_when_empty = False
        self.silent = False

    def next_octet(self):
        if self.pending:
            return self.pending.popleft()
        if self.stop_when_empty:
            self.silent = True
            return None
        return OCTETS[self.signal]

    def emit(self, signal):
        if (self.finish_galf and self.signal is Signal.C_GALF and signal is Signal.C_FLAG
                and self.elapsed % (8 * BPS)):
            signal = Signal.C_GALF
        if signal is not self.signal:
            self.signal, self.elapsed = signal, 0
        n = self.elapsed
        self.elapsed += 1
        if signal is Signal.SILENCE or self.silent:
            return ZERO
        if signal is Signal.C_TONES and self.c_tones is not None:
            return self.c_tones()
        if signal in OCTETS and self.modulator is not None:
            return self.modulator(self.next_octet)
        if signal is Signal.R_REQUEST:
            if n and n % FLIP == 0:
                self.phase *= -1
        elif signal in OCTETS and n % BPS == 0:
            bit = (n // BPS) % 8
            if bit == 0 and self.pending_phases:
                # TX FIFO phases are relative to the polarity at frame start.
                if not self.raw_phase:
                    self.phase_invert = 255 if self.phase < 0 else 0
                self.raw_phase = True
                self.phase_bits = self.pending_phases.popleft() ^ self.phase_invert
            elif bit == 0:
                self.raw_phase = False
                self.octet = self.next_octet()
                if self.octet is None:
                    return ZERO
                if self.phase_octet is not None:
                    self.phase_bits = self.phase_octet(self.octet, self.phase < 0)
            if self.phase_octet is not None or self.raw_phase:
                self.phase = -1 if self.phase_bits & (1 << bit) else 1
            elif self.octet & (1 << bit):
                self.phase *= -1
        if self.raw_phase and not self.pending_phases and self.elapsed % (8 * BPS) == 0:
            self.phase_complete = True
        return self.positive if self.phase > 0 else self.negative


class Receiver:
    def __init__(self, peer_side, recover_clock=False, annex="A", *, decode_frame=unframe):
        self.side = peer_side
        self.annexes = annex
        self.listen = carriers(peer_side, annex)
        self.refs = correlators(peer_side, annex)
        self.heard = ""          # Carrier sets present since the signal started.
        self.detected = ""       # Every set heard in the session; kept through silence.
        self.locked_at = 0
        self.mask = range(len(self.listen))
        self.bins = self.listen
        self.n = -1
        self.zero_count = 0
        self.phase_ref = None
        self.last_flip = None
        self.known_since = 0
        self.flip_intervals = 0
        self.history = deque(maxlen=BPS)
        self.words = [0] * BPS
        self.valid = [0] * BPS
        self.found = None
        self.found_at = -1000
        self.demodulator = None
        self.frame_receiver = None
        self.octet_lane = BitLane(decode_frame)
        self.previous_octet = None
        self.frames = [BitLane(decode_frame) for _ in range(BPS)]
        self.segment = None
        self.last_segment = None
        self.last_segment_at = -BPS
        self.galf_at = -1000
        self.recover_clock = recover_clock
        self.clock_rate = 0.0
        self.clock_updates = 0
        self.clock_measurement = None

    @property
    def galf(self):
        return self.n - self.galf_at <= 3 * BPS

    @staticmethod
    def polarity(a, b):
        if a is None or b is None:
            return None
        dot = sum((x.conjugate() * y).real for x, y in zip(a, b))
        scale = sum(abs(x) * abs(y) for x, y in zip(a, b))
        if scale == 0 or abs(dot) < 0.7 * scale:
            return None
        return int(dot < 0)

    def receive(self, samples):
        if len(samples) != BLOCK:
            raise ValueError("expected one 256-sample block")
        self.n += 1
        n = self.n
        if self.frame_receiver is not None or self.demodulator is not None:
            # The DSP supplies aligned bytes, including flags and the FCS.
            # Bypass all bench phase decisions and parallel bit lanes.
            self.segment = self.wire = None
            if self.frame_receiver is not None:
                octet, self.segment = self.frame_receiver(samples)
            else:
                octet = self.demodulator(samples)
                if octet is not None:
                    for shift in range(8):
                        segment = self.octet_lane.bit((octet >> shift) & 1)
                        if segment is not None:
                            self.segment = segment
                            self.wire = self.octet_lane.wire
            if octet is None:
                return None
            if octet == self.previous_octet == GALF:
                self.galf_at = n
            self.previous_octet = octet
            return Signal.R_FLAG if octet == FLAG else None
        full = project(samples, 0, BLOCK, self.refs)
        if not self.heard or n - self.locked_at < BPS:
            # Settle on the sets heard over the first symbol after onset.
            present = "".join(a for a in self.annexes if a in self.heard + self.present(full))
            if present != self.heard:
                self.lock(present)
        vec = [full[i] for i in self.mask]
        good = bool(self.heard) and min(map(abs, vec)) >= 0.025
        current = vec if good else None
        if self.recover_clock:
            self.track_clock(current)
        bit = self.polarity(self.history[0], current) if len(self.history) == BPS else None
        self.history.append(current)
        phase = n % BPS
        self.segment = self.wire = None
        segment = self.frames[phase].bit(bit)
        if segment is not None and (segment != self.last_segment or n - self.last_segment_at >= BPS):
            self.wire = self.frames[phase].wire
            self.segment = self.last_segment = segment
            self.last_segment_at = n
        if bit is None:
            self.valid[phase] = 0
        else:
            self.words[phase] = ((self.words[phase] << 1) | bit) & 0xffff
            self.valid[phase] = min(self.valid[phase] + 1, 16)
            if self.valid[phase] == 16:
                word = self.words[phase]
                if word in WORDS[FLAG]:
                    self.found = Signal.R_FLAG if self.side == "r" else Signal.C_FLAG
                    self.found_at = n
                elif word in WORDS[GALF]:
                    if self.side == "c":
                        self.found, self.found_at = Signal.C_GALF, n
                    else:
                        self.galf_at = n

        if not good:
            self.zero_count += 1
            if self.zero_count >= BPS:
                self.phase_ref = self.last_flip = self.found = None
                self.flip_intervals = 0
                self.unlock()
                return Signal.SILENCE if max(map(abs, full)) < 0.025 else None
            return None
        self.zero_count = 0
        if self.phase_ref is None:
            self.known_since = n
            self.phase_ref = current
        else:
            flip = self.polarity(self.phase_ref, current)
            if flip:
                if self.last_flip is not None and abs(n - self.last_flip - FLIP) <= 3:
                    self.flip_intervals += 1
                else:
                    self.flip_intervals = 0
                self.last_flip = n
            if flip is not None:
                self.phase_ref = current
        if self.found is not None and n - self.found_at <= 3 * BPS:
            return self.found
        stable = n - (self.known_since if self.last_flip is None else self.last_flip)
        if self.side == "r":
            if self.flip_intervals >= 2 and stable <= FLIP + 3:
                return Signal.R_REQUEST
            if stable >= FLIP + 12:
                return Signal.R_TONE
        elif stable >= 4 * BPS:
            return Signal.C_TONES
        return None

    def present(self, full):
        """Annexes whose every carrier is above the detection level."""
        level = dict(zip(self.listen, map(abs, full)))
        return "".join(a for a in self.annexes
                       if all(level[k] >= 0.025 for k in CARRIER_SETS[a][self.side]))

    def lock(self, annexes):
        """Demodulate on the carriers of the sets heard at signal onset."""
        bins = carriers(self.side, annexes)
        if not self.heard:
            self.locked_at = self.n
        self.heard = annexes
        self.detected = "".join(a for a in self.annexes if a in self.detected + annexes)
        self.mask = [self.listen.index(k) for k in bins]
        self.bins = bins
        self.history.clear()

    def unlock(self):
        self.heard = ""
        self.mask = range(len(self.listen))
        self.bins = self.listen

    def track_clock(self, current):
        if current is None:
            # A short dropout under noise keeps the measurement; silence ends it.
            if self.clock_measurement is not None and not self.clock_measurement.skip():
                self.clock_measurement = None
            return
        bins = self.bins
        if self.clock_measurement is None or self.clock_measurement.bins != tuple(bins):
            self.clock_measurement = clock_recovery.ReverbClock(bins)
        measurement = self.clock_measurement
        # G.hs's sine correlator has the opposite sign to the DMT FFT.
        points = {k: z.conjugate() for k, z in zip(bins, current)}
        if not measurement.observe(points, bipolar=True):
            self.clock_measurement = None
        elif measurement.count == 128:
            # Average the first eight measurements, then track with gain 1/8:
            # one 128-block fit on the low A43 upstream carriers scatters by
            # about 1 ppm under noise.
            self.clock_updates += 1
            gain = 1 / min(self.clock_updates, 8)
            self.clock_rate = clock_recovery.bounded_rate(
                self.clock_rate + gain * measurement.correction())
            self.clock_measurement = None


class Pair:
    def __init__(self, delay_samples, gain, noise, seed):
        if delay_samples < BLOCK or delay_samples > FS // 5:
            raise ValueError("delay must be between 256 samples and 200 ms")
        self.buffer = deque([0.0] * delay_samples)
        self.gain = gain
        self.noise = noise
        self.rng = random.Random(seed)
        self.sampler = None
        self.taken = 0
        self.mute_samples = 0

    def read(self):
        start = self.taken
        self.taken += BLOCK
        samples = [self.buffer.popleft() for _ in range(BLOCK)]
        if self.mute_samples:
            return [self.receive_sample(x, start + i) for i, x in enumerate(samples)]
        return samples

    def receive_sample(self, value, at):
        sample = self.gain * value if at >= self.mute_samples else 0.0
        return sample + self.rng.gauss(0, self.noise) if self.noise else sample

    def read_clocked(self, rate):
        start, step, consumed = self.sampler.window(0.0, rate, BLOCK)
        history = len(self.clock_history)
        needed = consumed + 5
        if len(self.buffer) < needed:
            raise RuntimeError("G.hs receive clock overran the delay buffer")
        source = list(self.clock_history) + list(islice(self.buffer, needed))
        values = []
        for i in range(BLOCK):
            offset = start + i * step
            values.append(self.receive_sample(clock_recovery.interpolate(source, history + offset),
                                              self.taken + offset))
        for _ in range(consumed):
            self.clock_history.append(self.buffer.popleft())
        self.sampler.advance(start, step, consumed, BLOCK)
        self.taken += consumed
        return values

    def clock(self, sampler):
        self.sampler = sampler
        self.clock_history = deque([0.0] * 8, maxlen=8)

    def write(self, samples):
        if self.sampler is not None or self.mute_samples:
            self.buffer.extend(samples)
        elif self.noise:
            self.buffer.extend(self.gain * x + self.rng.gauss(0, self.noise) for x in samples)
        else:
            self.buffer.extend(self.gain * x for x in samples)


class Modem:
    def __init__(self, side, capabilities, recover_clock=False, annex="A", *, transaction=None):
        self.startup = Startup(side)
        self.negotiation = (Negotiation(side, capabilities, annex)
                            if transaction is None else transaction)
        # Send and listen on the carrier sets of every mode on offer (§6.1).
        offered = "".join(self.negotiation.modes)
        codec = getattr(self.negotiation, "codec", None)
        self.tx = Transmitter(side, offered, phase_octet=getattr(codec, "phase_octet", None))
        self._encode = codec.encode if codec is not None else frame
        self.rx = Receiver("c" if side == "r" else "r", recover_clock, offered,
                           decode_frame=codec.decode if codec is not None else unframe)
        self.clear_at = None
        self.done = False
        self.epoch_samples = 0
        self.pcm_observer = None
        self.request_detector = None
        self.tones_detector = None
        self.demodulator = None
        self.frame_receiver = None

    @property
    def mode(self):
        return f"G.dmt Annex {self.negotiation.annex}" if self.done and self.negotiation.selection else None

    def step(self, now, samples, negotiate):
        self.observe(now, samples, negotiate)
        return self.tx.emit(self.startup.tx)

    def observe(self, now, samples, negotiate):
        if self.pcm_observer is not None:
            self.pcm_observer(tuple(samples))
        if self.startup.state == "wait_r_flag":
            self.rx.frame_receiver = self.frame_receiver
            self.rx.demodulator = self.demodulator
        peer_signal = self.rx.receive(samples)
        if self.request_detector is not None:
            detected = self.request_detector(tuple(samples))
            if self.startup.state == "wait_request":
                peer_signal = Signal.R_REQUEST if detected else None
        state = self.startup.state
        if self.tones_detector is not None:
            if state == "wait_c_tones":
                if not self.tones_detector(tuple(samples)):
                    peer_signal = None
            elif state in ("remote_silence", "wait_galf") and hasattr(self.tones_detector, "galf"):
                detected = self.tones_detector.galf(tuple(samples))
                if state == "wait_galf":
                    peer_signal = Signal.C_GALF if detected else None
            elif state == "wait_c_flag" and hasattr(self.tones_detector, "flag"):
                peer_signal = Signal.C_FLAG if self.tones_detector.flag(tuple(samples)) else None
        self.startup.step(now, peer_signal)
        if negotiate and self.startup.ready:
            if hasattr(self.negotiation, "exchange_pcm"):
                if state == "wait_c_flag":  # Already consumed by the flag detector.
                    return
                phases = self.negotiation.exchange_pcm(now, samples, self.tx.phase_complete,
                                                       self.rx.segment)
                self.tx.phase_complete = False
                if phases:
                    self.tx.pending_phases.extend(phases)
                if self.negotiation.state == "draining":
                    self.tx.stop_when_empty = True
                if self.tx.silent and peer_signal is Signal.SILENCE and not self.done:
                    self.negotiation.trace.append((now, "local", "cleardown complete"))
                    self.done = True
                return
            self._negotiate(now, peer_signal)

    def _negotiate(self, now, peer_signal):
        transaction = self.negotiation
        transaction.heard = self.rx.heard
        if transaction.state == "idle":
            for segment in transaction.start(now):
                self.tx.pending.extend(self._encode(segment))
        if self.rx.segment is not None:
            for segment in transaction.receive(now, self.rx.segment):
                self.tx.pending.extend(self._encode(segment))

        if transaction.state == "send_cleardown" and self.clear_at is None:
            self.tx.pending.extend([GALF] * 4)
            self.tx.stop_when_empty = True
            self.clear_at = now
            transaction.trace.append((now, "queue", "R-GALF2"))
        elif transaction.state == "wait_cleardown":
            if self.clear_at is None and (self.rx.galf or peer_signal is Signal.SILENCE):
                self.clear_at = now + 64  # Continue flags after detecting GALFs.
                event = "R-GALF2" if self.rx.galf else "silence"
                transaction.trace.append((now, "rx", event))
            if self.clear_at is not None and now >= self.clear_at:
                self.tx.stop_when_empty = True

        peer_finished = self.startup.side == "c" or peer_signal is Signal.SILENCE
        if self.tx.silent and peer_finished and not self.done:
            transaction.trace.append((now, "local", "cleardown complete"))
            self.done = True


def _clocked_exchange(r, c, up, down, negotiate, limit):
    """Schedule independently paced receive blocks against transmit sample time."""
    endpoints = ((r, down, up), (c, up, down))
    rx_time, tx_time = [0, 0], [0, 0]
    while True:
        events = []
        for i, (modem, input_pair, _) in enumerate(endpoints):
            consumed = input_pair.sampler.window(0, modem.rx.clock_rate, BLOCK)[2]
            events.append((tx_time[i], 0, i, BLOCK))
            events.append((rx_time[i] + consumed + 5, 1, i, consumed))
        time, receive, i, count = min(events)
        if time >= limit:
            return
        modem, input_pair, output_pair = endpoints[i]
        if receive:
            modem.observe(time * 1000 // FS, input_pair.read_clocked(modem.rx.clock_rate), negotiate)
            rx_time[i] += count
            yield time
        else:
            output_pair.write(modem.tx.emit(modem.startup.tx))
            tx_time[i] += count


def _nominal_exchange(r, c, up, down, negotiate, limit):
    for block in range(limit // BLOCK):
        now = block * BLOCK * 1000 // FS
        r_samples, c_samples = down.read(), up.read()
        up.write(r.step(now, r_samples, negotiate))
        down.write(c.step(now, c_samples, negotiate))
        yield (block + 1) * BLOCK


def _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay, capabilities=None,
              *, clock_ppm=0.0, recover_clock=True, mute_samples=None, annex="A",
              remote_transaction=None, upstream_observer=None, central_request_detector=None,
              central_tones=None, central_modulator=None, central_encoder=None, central_transaction=None, central_demodulator=None, central_frame_receiver=None, remote_tones_detector=None):
    negotiate = capabilities is not None
    remote_caps, central_caps = capabilities or (DEFAULT_CAPABILITIES, DEFAULT_CAPABILITIES)
    track = bool(clock_ppm) and recover_clock
    r = Modem("r", remote_caps, track, annex, transaction=remote_transaction)
    c = Modem("c", central_caps, track, annex, transaction=central_transaction)
    c.pcm_observer = upstream_observer
    c.request_detector = central_request_detector
    r.tones_detector = remote_tones_detector
    c.tx.finish_galf = hasattr(remote_tones_detector, "flag")
    c.demodulator = central_demodulator
    c.frame_receiver = central_frame_receiver
    c.tx.c_tones = central_tones
    c.tx.modulator = central_modulator
    if central_encoder is not None:
        c._encode = central_encoder
    up = Pair(delay_samples, gain, noise, 17)
    down = Pair(delay_samples if reverse_delay is None else reverse_delay,
                gain if reverse_gain is None else reverse_gain, noise, 83)
    if mute_samples:
        up.mute_samples = mute_samples.get("up", 0)
        down.mute_samples = mute_samples.get("down", 0)
    if clock_ppm:
        up.clock(clock_recovery.Sampler(clock_ppm, reciprocal=True))
        down.clock(clock_recovery.Sampler(clock_ppm))
    exchange = _clocked_exchange if clock_ppm else _nominal_exchange
    limit = (5 if negotiate else 2) * FS
    for elapsed in exchange(r, c, up, down, negotiate, limit):
        if negotiate and r.done and c.done:
            if r.negotiation.selection != c.negotiation.selection:
                raise RuntimeError("endpoints disagree on the negotiated mode")
            if not r.mode:
                offered = "/".join(r.negotiation.modes)
                raise RuntimeError(f"no common G.dmt Annex {offered} mode")
            if r.negotiation.annex != c.negotiation.annex:
                raise RuntimeError("endpoints disagree on the negotiated annex")
            r.epoch_samples = c.epoch_samples = elapsed
            return r, c
        if not negotiate and r.startup.ready and c.startup.ready:
            return r.startup, c.startup
    if not (r.startup.ready and c.startup.ready):
        raise NegotiationTimeout(
            f"no transaction boundary (remote={r.startup.state}, central={c.startup.state})", limit)
    raise NegotiationTimeout(
        f"negotiation timed out (remote={r.negotiation.state}, central={c.negotiation.state})", limit)


def simulate(delay_samples=387, gain=1, noise=0, reverse_gain=None, reverse_delay=None,
             *, clock_ppm=0.0, recover_clock=True, annex="A"):
    """Run startup on the selected carrier set."""
    return _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay,
                     clock_ppm=clock_ppm, recover_clock=recover_clock, annex=annex)


def simulate_negotiation(delay_samples=387, gain=1, noise=0, reverse_gain=None, reverse_delay=None,
                         *, remote_capabilities=DEFAULT_CAPABILITIES,
                         central_capabilities=DEFAULT_CAPABILITIES, clock_ppm=0.0, recover_clock=True,
                         mute_samples=None, annex="A", remote_transaction=None,
                         upstream_observer=None, central_request_detector=None, central_tones=None,
                         central_modulator=None, central_encoder=None,
                         central_transaction=None, central_demodulator=None, central_frame_receiver=None, remote_tones_detector=None):
    """Run startup, mode negotiation and cleardown over PCM in both directions.

    Each capabilities argument is AnnexA options for `annex`, or an ordered
    {annex: options} of modes to offer. The remote selects the first of its
    modes that both ends offer and whose carrier set it heard. A supplied
    remote_transaction replaces that message layer and can provide a frame
    codec; startup, alignment and PCM remain in the bench. An optional
    upstream_observer receives each central RX block after line effects.
    central_request_detector receives the same blocks throughout the exchange.
    Its boolean result exclusively controls the initial C-TONES transition.
    remote_tones_detector gates remote recognition of C-TONES from received PCM.
    Its optional galf method receives subsequent blocks through C-GALF detection.
    With a flag method, the central transmitter finishes its GALF octet and
    the detector controls C-FLAG recognition from subsequent PCM blocks.
    A transaction with exchange_pcm supplies phase octets from received
    PCM and gets a completion event after its last transmitted grid period.
    central_tones optionally supplies each 256-sample C-TONES block.
    central_transaction replaces the central message layer.
    central_encoder converts each outgoing central segment into wire octets.
    central_modulator receives a next-octet callback and emits one grid period.
    central_frame_receiver returns (octet, segment) with None for missing events,
    bypassing both bench demodulation and frame decoding from wait_r_flag.
    central_demodulator replaces upstream DBPSK reception from wait_r_flag
    onward, returning an aligned octet or None for each grid period.
    """
    return _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay,
                     (remote_capabilities, central_capabilities),
                     clock_ppm=clock_ppm, recover_clock=recover_clock, mute_samples=mute_samples,
                     annex=annex, remote_transaction=remote_transaction,
                     upstream_observer=upstream_observer,
                     remote_tones_detector=remote_tones_detector,
                     central_request_detector=central_request_detector, central_tones=central_tones,
                     central_modulator=central_modulator, central_encoder=central_encoder,
                     central_transaction=central_transaction, central_demodulator=central_demodulator,
                     central_frame_receiver=central_frame_receiver)


def parse_modes(text):
    """Annex letters such as "CBA", in order of preference."""
    letters = text.upper()
    if not letters or set(letters) - set("ABC") or len(set(letters)) != len(letters):
        raise ValueError("modes must be distinct annex letters from A, B and C")
    return letters


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--annex", choices=("A", "B", "C"), default="A")
    p.add_argument("--remote-modes", metavar="ANNEXES",
                   help="offer several annexes from the remote, most preferred first (e.g. CBA)")
    p.add_argument("--central-modes", metavar="ANNEXES",
                   help="offer several annexes from the central (e.g. AB)")
    p.add_argument("--delay-samples", type=int, default=387)
    p.add_argument("--gain", type=float, default=1)
    p.add_argument("--noise", type=float, default=0)
    p.add_argument("--startup-only", action="store_true")
    p.add_argument("--clock-ppm", type=float, default=0.0,
                   help="ATU-R sample-clock offset relative to ATU-C (±100 ppm)")
    a = p.parse_args()
    try:
        if a.startup_only:
            endpoints = simulate(a.delay_samples, a.gain, a.noise, clock_ppm=a.clock_ppm, annex=a.annex)
            negotiation = ()
        else:
            modes = lambda text: (DEFAULT_CAPABILITIES if text is None else
                                  {annex: DEFAULT_CAPABILITIES for annex in parse_modes(text)})
            negotiation = simulate_negotiation(
                a.delay_samples, a.gain, a.noise, clock_ppm=a.clock_ppm, annex=a.annex,
                remote_capabilities=modes(a.remote_modes), central_capabilities=modes(a.central_modes))
            endpoints = [modem.startup for modem in negotiation]
        for end in endpoints:
            for ms, tx, state in end.trace:
                print(f"{end.side} {ms:4d} ms  {tx:12s}  {state}")
        events = [(ms, modem.startup.side, direction, event)
                  for modem in negotiation
                  for ms, direction, event in modem.negotiation.trace]
        events.sort(key=lambda event: event[0])
        for ms, side, direction, event in events:
            print(f"{side} {ms:4d} ms  {direction:5s}  {event}")
        for modem in negotiation:
            options = ", ".join(option.name.replace("_", "-") for option in AnnexA
                                if option & modem.negotiation.selection)
            if modem.negotiation.annex == "C":
                options += ", FEXT-only" if modem.negotiation.selection & ANNEX_OPTION else ", dual bitmap"
            print(f"{modem.startup.side} selected {modem.mode} ({options})")
            if a.clock_ppm:
                print(f"{modem.startup.side} clock offset: "
                      f"{clock_recovery.offset_ppm(modem.rx.clock_rate):+.2f} ppm")
    except (RuntimeError, ValueError) as exc:
        p.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
