"""Two G.hs endpoints negotiating G.dmt Annex A over simulated PCM."""
import argparse
from collections import deque
import random

from ghs import FS, REVERSAL, SPS, BitLane, correlators, frame, project, table
from ghs_negotiation import AnnexA, DEFAULT_CAPABILITIES, MODE_NAME, Negotiation
from ghs_startup import FLAG, GALF, Signal, Startup

BLOCK = 256              # One period of the 4.3125 kHz grid.
BPS = SPS // BLOCK      # Fourier observations per DBPSK symbol.
FLIP = REVERSAL // BLOCK
ZERO = (0.0,) * BLOCK
OCTETS = {Signal.C_GALF: GALF, Signal.C_FLAG: FLAG, Signal.R_FLAG: FLAG}


def rotations(octet):
    word = octet * 257
    return {((word << i) | (word >> (16 - i))) & 0xffff for i in range(8)}


WORDS = {octet: rotations(octet) for octet in (GALF, FLAG)}


class Transmitter:
    def __init__(self, side):
        self.positive = tuple(table(side))
        self.negative = tuple(-x for x in self.positive)
        self.signal = None
        self.elapsed = 0
        self.phase = 1
        self.octet = None
        self.pending = deque()
        self.stop_when_empty = False
        self.silent = False

    def emit(self, signal):
        if signal is not self.signal:
            self.signal, self.elapsed = signal, 0
        n = self.elapsed
        self.elapsed += 1
        if signal is Signal.SILENCE or self.silent:
            return ZERO
        if signal is Signal.R_REQUEST:
            if n and n % FLIP == 0:
                self.phase *= -1
        elif signal in OCTETS and n % BPS == 0:
            bit = (n // BPS) % 8
            if bit == 0:
                if self.pending:
                    self.octet = self.pending.popleft()
                elif self.stop_when_empty:
                    self.silent = True
                    return ZERO
                else:
                    self.octet = OCTETS[signal]
            if self.octet & (1 << bit):
                self.phase *= -1
        return self.positive if self.phase > 0 else self.negative


class Receiver:
    def __init__(self, peer_side):
        self.side = peer_side
        self.refs = correlators(peer_side)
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
        self.frames = [BitLane() for _ in range(BPS)]
        self.segment = None
        self.last_segment = None
        self.last_segment_at = -BPS
        self.galf_at = -1000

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
        vec = project(samples, 0, BLOCK, self.refs)
        good = min(map(abs, vec)) >= 0.025
        current = vec if good else None
        bit = self.polarity(self.history[0], current) if len(self.history) == BPS else None
        self.history.append(current)
        phase = n % BPS
        self.segment = None
        segment = self.frames[phase].bit(bit)
        if segment is not None and (segment != self.last_segment or n - self.last_segment_at >= BPS):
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
                return Signal.SILENCE if max(map(abs, vec)) < 0.025 else None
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


class Pair:
    def __init__(self, delay_samples, gain, noise, seed):
        if delay_samples < BLOCK or delay_samples > FS // 5:
            raise ValueError("delay must be between 256 samples and 200 ms")
        self.buffer = deque([0.0] * delay_samples)
        self.gain = gain
        self.noise = noise
        self.rng = random.Random(seed)

    def read(self):
        return [self.buffer.popleft() for _ in range(BLOCK)]

    def write(self, samples):
        if self.noise:
            self.buffer.extend(self.gain * x + self.rng.gauss(0, self.noise) for x in samples)
        else:
            self.buffer.extend(self.gain * x for x in samples)


class Modem:
    def __init__(self, side, capabilities):
        self.startup = Startup(side)
        self.tx = Transmitter(side)
        self.rx = Receiver("c" if side == "r" else "r")
        self.negotiation = Negotiation(side, capabilities)
        self.clear_at = None
        self.done = False

    @property
    def mode(self):
        return MODE_NAME if self.done and self.negotiation.selection else None

    def step(self, now, samples, negotiate):
        peer_signal = self.rx.receive(samples)
        signal = self.startup.step(now, peer_signal)
        if negotiate and self.startup.ready:
            self._negotiate(now, peer_signal)
        return self.tx.emit(signal)

    def _negotiate(self, now, peer_signal):
        transaction = self.negotiation
        if transaction.state == "idle":
            for segment in transaction.start(now):
                self.tx.pending.extend(frame(segment))
        if self.rx.segment is not None:
            for segment in transaction.receive(now, self.rx.segment):
                self.tx.pending.extend(frame(segment))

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


def _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay, capabilities=None):
    negotiate = capabilities is not None
    remote_caps, central_caps = capabilities or (DEFAULT_CAPABILITIES, DEFAULT_CAPABILITIES)
    r, c = Modem("r", remote_caps), Modem("c", central_caps)
    up = Pair(delay_samples, gain, noise, 17)
    down = Pair(delay_samples if reverse_delay is None else reverse_delay,
                gain if reverse_gain is None else reverse_gain, noise, 83)
    for block in range((5 if negotiate else 2) * FS // BLOCK):
        now = block * BLOCK * 1000 // FS
        r_samples, c_samples = down.read(), up.read()
        up.write(r.step(now, r_samples, negotiate))
        down.write(c.step(now, c_samples, negotiate))
        if negotiate and r.done and c.done:
            if r.negotiation.selection != c.negotiation.selection:
                raise RuntimeError("endpoints disagree on the negotiated mode")
            if not r.mode:
                raise RuntimeError("no common G.dmt Annex A mode")
            return r, c
        if not negotiate and r.startup.ready and c.startup.ready:
            return r.startup, c.startup
    if not (r.startup.ready and c.startup.ready):
        raise RuntimeError(f"no transaction boundary (remote={r.startup.state}, central={c.startup.state})")
    raise RuntimeError(f"negotiation timed out (remote={r.negotiation.state}, central={c.negotiation.state})")


def simulate(delay_samples=387, gain=1, noise=0, reverse_gain=None, reverse_delay=None):
    """Run the original startup-only PCM bench."""
    return _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay)


def simulate_negotiation(delay_samples=387, gain=1, noise=0, reverse_gain=None, reverse_delay=None,
                         *, remote_capabilities=DEFAULT_CAPABILITIES,
                         central_capabilities=DEFAULT_CAPABILITIES):
    """Run startup, Annex A negotiation and cleardown over PCM in both directions."""
    return _simulate(delay_samples, gain, noise, reverse_gain, reverse_delay,
                     (remote_capabilities, central_capabilities))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--delay-samples", type=int, default=387)
    p.add_argument("--gain", type=float, default=1)
    p.add_argument("--noise", type=float, default=0)
    p.add_argument("--startup-only", action="store_true")
    a = p.parse_args()
    try:
        if a.startup_only:
            endpoints = simulate(a.delay_samples, a.gain, a.noise)
            negotiation = ()
        else:
            negotiation = simulate_negotiation(a.delay_samples, a.gain, a.noise)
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
            print(f"{modem.startup.side} selected {modem.mode} ({options})")
    except (RuntimeError, ValueError) as exc:
        p.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
