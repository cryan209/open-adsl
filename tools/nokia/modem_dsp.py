"""Register and indirect RAM model for the reset-booted 2230 SACHEM."""
from struct import pack_into, unpack_from

BASE = 0x01400000
SIZE = 0x5000
# Halfword offsets observed during host command 3 and receiver acquisition.
REGISTERS = frozenset((
    0x20, 0x22, 0x102, 0x104, 0x11A, 0x128, 0x12A, 0x14A,
    0x200, 0x204, 0x206, 0x20A, 0x20E, 0x218, 0x240, 0x244, 0x246, 0x24A,
    0x24E, 0x258, 0x25A, 0x260, 0x262, 0x266, 0x26A, 0x26E, 0x302, 0x400,
    0x700, 0x702, 0x706, 0x800, 0x802, 0x806, 0xB60, 0xB62, 0xB68,
    0xC04, 0xC42, 0xC44, 0xD00, 0xE00, 0xE04, 0xF00,
))
RAM = ((0, 0x10), (0xB00, 0xB2C), (0x1000, 0x1040), (0x1400, 0x1600),
       (0x2000, 0x2C00), (0x3800, 0x4200))


class Sachem:
    def __init__(self):
        self.memory = bytearray(SIZE)
        self.rows = {}
        self.windows = 0
        self.sampled = set()

    def word(self, offset):
        return unpack_from("<H", self.memory, offset)[0]

    def _store(self, offset, value):
        pack_into("<H", self.memory, offset, value)

    @staticmethod
    def _check(offset):
        if offset & 1 or (offset not in REGISTERS and not any(lo <= offset < hi for lo, hi in RAM)):
            raise RuntimeError(f"unsupported SACHEM register {offset:#x}")

    def read(self, offset):
        self._check(offset)
        value = self.word(offset)
        if offset == 0x128:
            # The guest dispatcher drains the group before it polls 0x104 again.
            self._store(0x128, 0)
            self._store(0x104, self.word(0x104) & ~16)
        elif 0x2000 <= offset < 0x2800:
            self.sampled.add((offset - 0x2000) // 8)
        return value

    def write(self, offset, value):
        self._check(offset)
        # Both command ports latch three halfwords. Complete synchronously;
        # the ARM polls bit 15, and bit 14 selects the read direction.
        if offset in (6, 14) and value & 0x8000:
            key = (offset, value & 0x3FFF)
            if value & 0x4000:
                if key not in self.rows:
                    raise RuntimeError(f"uninitialized SACHEM indirect row {key}")
                self.memory[offset-6:offset] = self.rows[key]
            else:
                self.rows[key] = bytes(self.memory[offset-6:offset])
                # Model the initial FEQ bank load on both sides of the
                # double buffer. Subsequent updates are bank-specific.
                if offset == 6 and key[1] < 256:
                    self.rows.setdefault((6, key[1] + 256), self.rows[key])
            value &= 0x7FFF
        elif offset == 0xB60:
            # Command completion only; analog front-end effects are unknown.
            value &= 0x7FFF
        self._store(offset, value)

    @property
    def window_size(self):
        if self.word(0x12A) & 0x80:
            return 1 << (self.word(0xE00) & 15)
        return 0

    def measure(self, samples):
        """One guest-armed window of signed ADC samples. No signal classifier."""
        from dmt import spectrum

        count = self.window_size
        if not count or self.word(0x128):
            raise RuntimeError("SACHEM logger is not ready for a window")
        if len(samples) != 512 * count:
            raise ValueError(f"expected {count} blocks of 512 ADC samples")
        sums = [0j] * 256
        powers = [0.0] * 256
        for start in range(0, len(samples), 512):
            for k, z in enumerate(spectrum(samples[start:start+512])[:256]):
                sums[k] += z
                powers[k] += abs(z)**2
        for k, z in enumerate(sums):
            x, y = (max(-0x800000, min(0x7FFFFF, round(v))) & 0xFFFFFF for v in (z.real, z.imag))
            power = min((1 << 40) - 1, round(powers[k] / count))
            pack_into("<4H", self.memory, 0x2000 + k * 8, (x >> 16) | ((y >> 16) << 8),
                      x & 0xFFFF, y & 0xFFFF, power >> 24)
            pack_into("<2H", self.memory, 0x2800 + k * 4, (power >> 8) & 0xFFFF, (power & 255) << 8)
        self.windows += 1
        self.sampled.clear()
        self._store(0x128, 0x80)
        self._store(0x104, self.word(0x104) | 16)
