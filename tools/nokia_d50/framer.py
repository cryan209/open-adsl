"""Line-zero D50 framer peripheral, mode 3 with one interleaved RS word."""

from gdmt_data import Buffer, Framing, FRAMES


def _step(value):
    # Reflected form of x^8 + x^4 + x^3 + x^2 + 1, LSB first.
    for _ in range(8):
        value = (value >> 1) ^ (0xb8 if value & 1 else 0)
    return value


_TABLE = tuple(map(_step, range(256)))


class SuperframeCRC:
    """Clock mux bytes before scrambling or after descrambling, excluding CRC slots."""

    def __init__(self, k):
        self.k = k
        self.status = 0
        self.frames = self.completed = self.value = 0

    def update(self, data):
        if len(data) != self.k - (self.frames == 0) or self.frames >= FRAMES:
            raise RuntimeError("D50 CRC slot or frame length mismatch")
        value = self.value
        for byte in data:
            value = _TABLE[value ^ byte]
        self.value = value
        self.frames += 1

    def check(self, received):
        mismatch = self.finish() != received
        # Latch until the indicator bank for this superframe is delivered.
        self.status = 0x80 if mismatch else 0
        return mismatch

    def finish(self):
        if self.frames != FRAMES:
            raise RuntimeError("incomplete D50 CRC superframe")
        self.status = 0
        result = self.value
        self.completed += 1
        self.frames = self.value = 0
        return result


class FramerRegisters:
    BASE = 0x40015c
    WORDS = 66

    def __init__(self, probe):
        # 0x9330 appends a five-word descriptor after the queue header.
        queue = probe.memory(0x80000700)
        if probe.memory(queue, 2) != 1:
            raise RuntimeError("expected one D50 framer transfer")
        count, base, source, _, control = (probe.memory(queue+4+i*4) for i in range(5))
        if (count, base, control) != (self.WORDS, self.BASE, 0x03000051):
            raise RuntimeError(f"unexpected D50 DMA {count} {base:#x} {control:#x}")
        self.words = tuple(probe.memory(source+i*4) for i in range(count))
        probe.memory(queue, 2, 0)
        self.tx = self._layout(0, 2, 7, 14, 15, 17, 19, 20, 21)
        self.rx = self._layout(23, 25, 3, 32, 34, 35, 37, 38, 39)
        self.tx_crc = SuperframeCRC(self.tx[0].interleaved.k)
        self.rx_crc = SuperframeCRC(self.rx[0].interleaved.k)

    def _layout(self, mode, bearer, channels, parity, span, depth, k, n, trellis):
        w = self.words
        if w[mode] != 3 or w[span] != 1 or w[trellis] not in (0, 1):
            raise RuntimeError("unsupported D50 framing registers")
        buf = Buffer((w[bearer],) + (0,)*(channels-1), w[parity], w[depth])
        if (buf.k, buf.n) != (w[k], w[n]) or not 0 < buf.n <= 255:
            raise RuntimeError("inconsistent D50 mux and codeword sizes")
        return Framing(w[mode], Buffer(overhead=False), buf), bool(w[trellis])
