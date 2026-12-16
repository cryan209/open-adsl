"""2230 SHOWTIME equalizer and TX gain RAM at the software FFT boundary."""
from struct import pack, unpack

from gdmt_data import constellation
from .training_monitor import FEQ_CTOR


def qam_scale(entry):
    # The ROM's 0x3fc60 table normalizes coordinates after a binary
    # shift; the software mapper instead starts with odd integers.
    shift = (entry.bits - 1) // 2
    return constellation(entry.bits)[2] * (1 << shift) * entry.gain / 512


def coefficient(words):
    """Reverse the three halfwords written by 0xf610 (signed Q19 + exponent)."""
    low, imag, real = unpack("<Hhh", words)
    return complex((real << 4) | ((low >> 8) & 15),
                   (imag << 4) | (low >> 12)) * 2.0 ** ((low & 15) - 19)


class RuntimeFeq:
    def __init__(self, pilot, controller):
        self.pilot = pilot
        n = pilot.native
        # Construct the embedded FEQ on the pilot monitor's indirect bus.
        self.base = n._call(FEQ_CTOR, controller + 0x228, n._r32(pilot.training + 4))

    def seed(self, inverse):
        """Supply the measured REVERB inverse, not the final data coefficients."""
        n = self.pilot.native
        for k, z in inverse.items():
            args = unpack("<II", pack("<ff", z.imag, z.real))
            n._call(0xF414, self.base + 0x88 + k * 12, *args)
        self.start = len(self.pilot.feq_transfers)
        n._call(0xF868, self.base, 0)

    def apply(self, equalizer, table):
        # 0xfefc reads the active bank, rescales the loaded carriers and
        # uploads the other bank. Require all rows, including disabled tones.
        transfers = self.pilot.feq_transfers[self.start:]
        expected = [base + k for base in (0x8100, 0xC100, 0x8000) for k in range(256)]
        if [cmd for _, cmd, _ in transfers] != expected:
            raise RuntimeError("incomplete Nokia runtime FEQ bank transfer")
        self.values = tuple(coefficient(self.pilot.feq_rows[k]) for k in range(256))
        for k, entry in enumerate(table, 1):
            if not entry.bits:
                continue
            if not self.values[k]:
                raise RuntimeError(f"missing Nokia FEQ coefficient for tone {k}")
            # The software slicer already divides by QAM scale and wire gain.
            equalizer.inverse[k] = self.values[k] * qam_scale(entry)


class GainRam:
    def __init__(self, native, itf, controller):
        from unicorn import UC_HOOK_MEM_READ

        n = native
        # Logical aperture: three data words, command, bank and scale latch.
        self.port = n._alloc(12)
        self.values = []
        # Full-rate reference used by the guest at 0x109f0.
        self.reference, = unpack("<f", n.cpu.mem_read(0x10A18, 4))
        gain = controller + 0x6814
        self.shadow = gain + 0x88
        n._w32(gain + 4, itf)
        n._w32(gain + 0x60, self.port)
        n._w32(gain + 0x68, self.port + 6)
        # The upload at 0x10a4c targets the inactive half of the RAM.
        for offset, index, shift, mask in ((0x70, 3, 0, 0xFF), (0x7C, 3, 8, 0x100),
                                           (0x48C, 4, 0, 1)):
            n.cpu.mem_write(gain + offset, pack("<IIHH", self.port, index, shift, mask))
        scale = n._alloc(0x90)
        n._w32(itf + 0xD0, scale)
        n._w32(scale + 4, itf)
        n._w32(scale + 0x88, self.port + 10)
        n.cpu.hook_add(UC_HOOK_MEM_READ, self._poll, begin=self.port + 6, end=self.port + 7)

    def check(self, cpu):
        shadow = unpack("<256I", cpu.mem_read(self.shadow, 256 * 4))
        if tuple(self.values) != shadow:
            raise RuntimeError("Nokia TX gain RAM disagrees with the firmware coefficients")

    def corrections(self, table):
        """Replace software constellation scaling with the uploaded coefficients."""
        return {k: self.values[k] / (self.reference * qam_scale(entry))
                for k, entry in enumerate(table, 1) if entry.bits}

    def _poll(self, cpu, *_):
        # The guest waits at 0x1209e for bit 15 to clear. Complete one
        # transfer on that poll, reversing the packing at 0x108b8.
        low, even, odd, command = unpack("<4H", cpu.mem_read(self.port, 8))
        if not command & 0x8000:
            return
        if command != 0x8100 + len(self.values) // 2 or len(self.values) >= 256:
            raise RuntimeError(f"unexpected Nokia TX gain command {command:#x}")
        self.values.extend(((even << 2) | (low >> 14), (odd << 2) | ((low >> 10) & 3)))
        cpu.mem_write(self.port + 6, pack("<H", command & 0x7FFF))
