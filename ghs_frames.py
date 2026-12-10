"""Recover FCS-checked G.hs frames from a continuous, nominal-rate PCM stream."""
from ghs import FS, frame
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
    class Endpoint:
        def __init__(self, side, segment):
            peer = "r" if side == "c" else "c"
            self.state = Startup(side)
            self.rx = Receiver(peer)
            self.tx = Transmitter(side)
            self.wire = frame(segment)
            self.sent = False
            self.received = []

        def step(self, ms, samples):
            signal = self.state.step(ms, self.rx.receive(samples))
            if self.rx.segment is not None:
                self.received.append(self.rx.segment)
            if self.state.ready and not self.sent:
                self.tx.pending.extend(self.wire)
                self.sent = True
            return self.tx.emit(signal)

    if min(len(remote_segment), len(central_segment)) < 2:
        raise ValueError("G.hs message segments need at least two octets")
    r, c = Endpoint("r", remote_segment), Endpoint("c", central_segment)
    up, down = Pair(delay, -0.33, noise, 19), Pair(delay + 111, 0.42, noise, 93)
    for index in range(2 * FS // BLOCK):
        now = index * BLOCK * 1000 // FS
        a, b = r.step(now, down.read()), c.step(now, up.read())
        up.write(a)
        down.write(b)
        if r.received and c.received:
            return r.received[0], c.received[0], now
    raise RuntimeError("both frame receivers did not acquire a valid message")


if __name__ == "__main__":
    remote, central, ms = exchange(b"\x03\x01\x7e\x7d", b"\x02\x01\x55\xaa",
                                   delay=8534, noise=0.075)
    print(f"remote RX {remote.hex()}, central RX {central.hex()}, elapsed {ms} ms")
