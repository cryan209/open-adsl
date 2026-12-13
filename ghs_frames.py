"""Recover FCS-checked G.hs frames from a continuous, nominal-rate PCM stream."""
from ghs import FS, frame, unframe
from ghs_pcm import BLOCK, Pair, Receiver, Transmitter
from ghs_startup import Startup


class FrameReceiver:
    def __init__(self, sender):
        self.receiver = Receiver(sender)

    def block(self, samples):
        self.receiver.receive(samples)
        return self.receiver.segment

    def decode(self, samples):
        """Consume a contiguous buffer of complete blocks; reuse for streaming."""
        if len(samples) % BLOCK:
            raise ValueError("PCM buffer must end on a 256-sample boundary")
        for i in range(0, len(samples), BLOCK):
            row = self.block(samples[i:i + BLOCK])
            if row is not None:
                yield row


def exchange(remote_segment, central_segment, delay=387, noise=0.0):
    """Startup plus one opaque CRC-protected frame each way, without phase reset.

    This lab driver sends opaque test segments, not capabilities or mode selections.
    """
    if min(len(remote_segment), len(central_segment)) < 2:
        raise ValueError("G.hs message segments need at least two octets")
    return exchange_wire(frame(remote_segment), frame(central_segment), delay, noise)


def exchange_wire(remote_wire, central_wire, delay=387, noise=0.0, *, followup=None, wire_callbacks=False):
    """Send complete wire frames without replacing escapes or checksums.

    A callable central_wire receives the first FCS-checked remote segment
    and returns the response wire bytes. A fixed frame starts at startup.
    Optional followup maps the received central segment to a final remote
    wire frame. Its checked segment is returned just before elapsed ms.
    With wire_callbacks, callback inputs retain the received escapes and
    FCS, with idle flags normalized to three leading and two trailing.
    """
    class Endpoint:
        def __init__(self, side, wire):
            peer = "r" if side == "c" else "c"
            self.state = Startup(side)
            self.rx = Receiver(peer)
            self.tx = Transmitter(side)
            self.wire = wire
            self.sent = False
            self.received = []
            self.first_input = None

        def step(self, ms, samples):
            signal = self.state.step(ms, self.rx.receive(samples))
            if self.rx.segment is not None:
                if not self.received:
                    self.first_input = self.rx.wire if wire_callbacks else self.rx.segment
                self.received.append(self.rx.segment)
            if self.state.ready and not self.sent:
                if callable(self.wire):
                    if not self.received:
                        return self.tx.emit(signal)
                    self.wire = self.wire(self.first_input)
                self.tx.pending.extend(self.wire)
                self.sent = True
            return self.tx.emit(signal)

    r, c = Endpoint("r", remote_wire), Endpoint("c", central_wire)
    up, down = Pair(delay, -0.33, noise, 19), Pair(delay + 111, 0.42, noise, 93)
    final = None
    for index in range((4 if followup else 3) * FS // BLOCK):
        now = index * BLOCK * 1000 // FS
        a, b = r.step(now, down.read()), c.step(now, up.read())
        up.write(a)
        down.write(b)
        if r.received and c.received:
            if followup and final is None:
                wire = followup(r.first_input)
                final = unframe(wire)
                r.tx.pending.extend(wire)
            if followup and len(c.received) > 1:
                if c.received[1] != final:
                    raise RuntimeError("unexpected followup frame")
                return r.received[0], c.received[0], c.received[1], now
            if not followup:
                return r.received[0], c.received[0], now
    raise RuntimeError("both frame receivers did not acquire a valid message")


if __name__ == "__main__":
    remote, central, ms = exchange(b"\x03\x01\x7e\x7d", b"\x02\x01\x55\xaa",
                                   delay=8534, noise=0.075)
    print(f"remote RX {remote.hex()}, central RX {central.hex()}, elapsed {ms} ms")
