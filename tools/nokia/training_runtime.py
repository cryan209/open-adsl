"""SACHEM runtime framing registers and the 2230 superframe counters."""
from dataclasses import replace

from .training_tx import immediate


class RuntimePath:
    def __init__(self, supervisor, side, framing, coded):
        read = supervisor.irq.rd
        rx = side == "rx"
        base = 0x700 if rx else 0x710
        # 0xcd78/0xed0c select the inactive bank according to bits 2/3.
        control = read(base + 12)
        fast = read(base + 8 + (0 if control & 4 else 2))
        bank = 0 if control & 8 else 1
        interleaved = read(base + 4 + 2 * bank)
        geometry = read(base) >> (8 * bank)
        s = geometry & 15
        depth = 1 << ((geometry >> 4) & 15)
        s = 0 if s == 15 else 1 << s
        if rx and read(0x60C) != (depth * s if s else depth // 2):
            raise RuntimeError("Nokia RX deinterleaver span disagrees with framing")
        # The firmware packs K and R per RS codeword. Retain bearer routing
        # from the peer, but use the uploaded parity and delay geometry.
        f, i = framing.fast, framing.interleaved
        if ((fast & 255) != f.k or (interleaved & 255) != (i.k * s if s else i.k // 2)
                or fast >> 8 != f.parity or interleaved >> 8 != i.parity
                or (s, depth) != (i.s, i.depth)):
            raise RuntimeError(f"Nokia {side} framing disagrees with negotiated rates")
        self.framing = replace(framing, fast=replace(f, parity=fast >> 8),
                               interleaved=replace(i, parity=interleaved >> 8, s=s, depth=depth))
        # 0xdb3c and 0x12514 enable the two trellis engines separately.
        self.coded = bool(read(0x402) & 0x8000) if rx else bool(read(0xF00) & 1)
        if self.coded != coded:
            raise RuntimeError(f"Nokia {side} trellis enable disagrees with negotiated coding")
        self.frames = immediate(supervisor.programs[side][17 if rx else 15])
        self.corrections = None
        self.signs = {}
        for word in supervisor.maps[side]:
            if 2 <= word >> 10 <= 15 or word >> 10 in (0x15, 0x3C):
                self.signs[word & 255] = complex(1 - 2 * ((word >> 9) & 1), 1 - 2 * ((word >> 8) & 1))

        if rx and (not read(0x728) & 0x200 or read(0x72A) != len(self.signs) * 64):
            raise RuntimeError("Nokia RX monitor disagrees with active carrier count")

    def sync_bins(self, table, gain):
        return {k: z * gain for k, z in self.signs.items() if table[k - 1].gain}
