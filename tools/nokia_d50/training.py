"""Run the 14-POTS training buffer writer and initial gain controller."""
import math
import struct

from dmt import CP, N, WINDOW, rotation, spectrum, with_prefix
from gdmt_messages import bits_to_bytes
from gdmt_training import SILENCE, PILOT_LEVEL, cutback_gain, prd, qam4_bins, synthesize
from .dsp_probe import DET, LINE, PORT, signed

# Addresses of the 32-byte records, including the two-byte state prefix.
STATES = {"C-REVERB1": 0x80018128, "C-REVERB2": 0x80018268,
          "C-REVERB3": 0x800182c8, "C-SEGUE1": 0x80018408,
          "CRATES1A": 0x80018428, "CRATES1B": 0x80018448,
          "C_MSGS1": 0x80018468, "C-MEDLEY": 0x80018488}


class Training:
    def __init__(self, probe, mute_first=False):
        self.mute_first = mute_first
        self.p = probe
        for offset, n in [(0xa5b0, 16), (0xa58, 1024), (0xe58, 288), (0xb580, 12), (0x9298, 128)]:
            probe.mem[offset:offset+n] = probe.im.read(0x80000000+offset, n)
        # R04 advertises zero vendor bytes. No special Alcatel/A141 path.
        probe.memory(PORT+4, 4, 0x80015800)
        probe.memory(PORT+80, 4, 0x80016000)
        probe.memory(LINE+30, 2, 128)
        # Short loop, full downstream bandwidth, no carrier exclusions.
        probe.memory(LINE+12, 2, 223)
        probe.memory(PORT+0x2a1, 1, 255)
        probe.memory(PORT+0x2c8, 4, 0x80017800)
        probe.mem[0x17800:0x17820] = bytes([255])*32
        self.rx_entry = self.field("C-REVERB1", 24)
        self.count = 0
        self.gains = []
        self.buffers = []
        self.calls = {}
        self.cutback = None
        self.message_bits = []
        self.checksums = {}
        self.rx_medley = 0
        self.loading = ()
        self.bg = b""

    def field(self, stage, offset):
        return int.from_bytes(self.p.im.read(STATES[stage]+offset, 4), 'little')

    def transmit(self, stage, index, cutback):
        p = self.p
        # The line state at +28 selects normal or reversed PRD.
        p.memory(LINE+28, 2, self.field(stage, 20) >> 16)
        self.cutback = cutback
        self.calls[stage] = index+1
        addr = p.execute(training=(self.field(stage, 16), index == 0))
        if addr:
            if addr != 0x80012000 or p.tx_control[0] != 2:
                raise ValueError((addr, p.tx_control))
            words = struct.unpack_from('<256H', p.mem, 0x12000)
            active = [k for k in range(1, 256) if words[k]]
            gain = signed(p.tx_control[1])
            self.buffers.append((stage, index, min(active), max(active), len(active), gain))
            self.wave = self.render(words, gain, cutback)
        elif not index:
            raise RuntimeError(f'No device buffer for {stage}')
        return SILENCE if self.mute_first and stage == "C-REVERB1" else self.wave

    @staticmethod
    def render(words, gain, cutback):
        # Model mode 2 as PRD on nonzero entries with a fixed pilot.
        # Magnitudes of individual device codes are not calibrated.
        active = [k for k in range(1, 256) if words[k]]
        bins = qam4_bins(prd(), active)
        bins = {k: z * (gain/4813) for k, z in bins.items()}
        bins[64] = 1+1j
        return synthesize(bins, PILOT_LEVEL / math.sqrt(2) * cutback_gain(cutback))

    def messages1(self, rates, msg, cutback, faults=()):
        """Load only payload bytes. DSP outputs prefix, payload and CRC symbols."""
        p = self.p
        waves = {}
        for stage, data in (("CRATES1A", b""), ("CRATES1B", rates), ("C_MSGS1", msg)):
            length = self.field(stage, 20) >> 16
            count = self.field(stage, 12)
            if len(data) != length or count != (8*length + 16 if length else 32):
                raise ValueError(f"unexpected {stage} length")
            p.memory(PORT+68, 4, 0x80017000)
            p.mem[0x17000:0x17000+length] = data
            p.memory(LINE+28, 2, length)
            entry = self.field(stage, 16)
            for i in range(count):
                p.tx_control = None
                addr = p.execute(training=(entry, i == 0))
                if addr != 0x80012000 or not p.tx_control or p.tx_control[0] != 2:
                    raise RuntimeError(f"missing {stage} symbol {i}")
                self.calls[stage] = i+1
                words = struct.unpack_from('<256H', p.mem, 0x12000)
                gain = signed(p.tx_control[1])
                self.message_bits.append(int(gain < 0))
                if length and i == count-1:
                    self.checksums[stage] = bits_to_bytes(self.message_bits[-16:]).hex()
                # Corrupt only the first payload symbol after DSP CRC calculation.
                if i == 0 and ((stage == "CRATES1B" and "C-RATES1" in faults)
                               or (stage == "C_MSGS1" and "C-MSG1" in faults)):
                    gain = -gain
                key = words, gain
                if key not in waves:
                    waves[key] = with_prefix(self.render(words, gain, cutback))
                yield waves[key]

    def medley(self, count, cutback):
        """Run CMEDLEYA and model the mode-3 device's continuous PRD."""
        p = self.p
        stage = "C-MEDLEY"
        entry = self.field(stage, 16)
        p.memory(LINE+28, 2, self.field(stage, 20) >> 16)
        waves = {}
        period = prd()[:511] * 3
        for i in range(count):
            p.tx_control = None
            addr = p.execute(training=(entry, i == 0))
            self.calls[stage] = i+1
            if addr:
                if addr != 0x80012000 or not p.tx_control or p.tx_control[0] != 3:
                    raise RuntimeError(f"unexpected MEDLEY configuration {addr}, {p.tx_control}")
                words = struct.unpack_from('<256H', p.mem, 0x12000)
                active = [k for k in range(1, 256) if words[k]]
                gain = signed(p.tx_control[1])
                self.buffers.append((stage, i, min(active), max(active), len(active), gain))
                waves.clear()
            elif not i:
                raise RuntimeError("missing initial MEDLEY configuration")
            phase = i % 511
            if phase not in waves:
                bins = qam4_bins(period[phase:phase+512], active)
                bins = {k: z * (gain/4813) for k, z in bins.items()}
                bins[64] = 1+1j
                scale = PILOT_LEVEL / math.sqrt(2) * cutback_gain(cutback)
                waves[phase] = with_prefix(synthesize(bins, scale))
            yield waves[phase]

    def measure_medley(self, symbol):
        # CMEDLEYI consumes 32 complex FFT bins, dropping the low eight bits.
        p = self.p
        bins = spectrum(symbol[WINDOW:WINDOW+N])
        for k in range(32):
            z = bins[k] / rotation(k, WINDOW-CP) * 2**19
            pair = [max(-32768, min(32767, round(v))) << 8 for v in (z.real, z.imag)]
            struct.pack_into('<ii', p.mem, 0x11000+8*k, *pair)
        p.execute(training=(0x11360, self.rx_medley == 0))
        self.rx_medley += 1

    def upstream_result(self, mask=None):
        # Correlation with the conjugate PRU and 64-bit sum of squares.
        n = self.rx_medley
        snr, power = {}, 0.0
        for k in range(1, 32):
            offset = DET-0x80000000+8*k
            x, y = struct.unpack_from('<ii', self.p.mem, offset+256)
            energy, = struct.unpack_from('<Q', self.p.mem, offset+512)
            signal = (x*x+y*y)/(4*n*n)
            noise = max(energy/(2*n)-signal, 1e-30)
            power += signal/2**38
            snr[k] = 10*math.log10(signal/noise) if signal else None
        if n == 4096:
            # CMEDLEYJ consumes the energy array in place, eight tones per call.
            p = self.p
            p.memory(PORT+0x2a2, 1, 7)
            p.memory(PORT+0x2a3, 1, 31)
            # The M1122 mapper plan must constrain the DSP's retained SNR
            # array too. Keep this bitmap separate from downstream MEDLEY.
            bitmap = 0xffffffff if mask is None else sum(1 << k for k in set(mask))
            p.memory(0x80017820, 4, bitmap)
            p.memory(PORT+0x2cc, 4, 0x80017820)
            p.memory(PORT+48, 4, 0x80018400)
            for i in range(4):
                if p.execute(training=(0x101d4, i == 0)) != int(i == 3):
                    raise RuntimeError("unexpected CMEDLEYJ completion")
            for k in snr:
                q = signed(p.memory(DET+64+2*k, 2), 16)
                snr[k] = q*10*math.log10(2)/256 if q > 0 else None
        return snr, power

    def fit_upstream(self, target, margin_db, max_bits, gap_db, trellis):
        """Enter the D50 margin loop with the negotiated payload size."""
        import bitloading
        p = self.p
        rx, config = 0x80015000, 0x80018600
        p.memory(PORT+8, 4, config)
        p.memory(PORT+20, 4, 0x80018100)
        p.memory(PORT+68, 4, 0x80018300)
        p.memory(0x80015803, 1, int(trellis))
        p.memory(0x80015805, 1, max_bits)
        for offset in (10, 12):
            p.memory(config+offset, 1, round(margin_db))
        # Skip the rate-option scan (negative iterations). Supply its result.
        base = round(gap_db*256/(10*math.log10(2)))
        p.memory(rx, 4, base+round(margin_db*85)+83)
        p.memory(rx+4, 4, sum(bool(b) for b in self.loading))
        p.memory(rx+12, 4, target)
        p.memory(rx+16, 4, 0)
        p.memory(rx+24, 2, base)
        for stage, entry, limit in (("margin", 0x126a8, 105), ("fine gain", 0xece8, 111)):
            for i in range(limit):
                self.calls[stage] = i+1
                if p.execute(training=(entry, stage == "fine gain" and i == 0)) == 1:
                    break
            else:
                raise RuntimeError(f"D50 {stage} did not converge")
        self.bg = bytes(p.mem[0x18300:0x1833e])
        rows = bitloading.decode("c", self.bg)
        overhead = bitloading.trellis_overhead(sum(bool(r.bits) for r in rows)) if trellis else 0
        if sum(r.bits for r in rows) != target + overhead:
            raise RuntimeError("D50 C-B&G payload mismatch")
        return rows, signed(p.memory(config+13, 1), 8)

    def allocate(self, snr, margin_db, max_bits, gap_db, trellis):
        # Supply log2(SNR) and gap in Q8, as at the call from 0x11da4.
        import bitloading
        def q8(db):
            return max(-32768, min(32767, round(db*256/(10*math.log10(2)))))
        for k in range(32):
            value = snr.get(k)
            self.p.memory(0x80018000+2*k, 2, q8(value) if value is not None else 0)
        self.p.execute(training=(0x11580, True), allocation=(q8(gap_db+margin_db), max_bits))
        self.loading = tuple(self.p.mem[0x18105:0x18180:4])
        total = sum(self.loading)
        used = sum(bool(b) for b in self.loading)
        return total, used, total - (bitloading.trellis_overhead(used) if trellis else 0)

    def receive(self, samples):
        # 128-sample upstream ADC window, staged at the start of the ring.
        p = self.p
        gain = p.memory(LINE+5, 1) if self.count else 6
        scale = 8192 * 10**((gain-6)/20)
        pcm = [min(32767, max(-32768, round(x*scale))) for x in samples[::4]]
        struct.pack_into('<128h', p.mem, 0x16000, *pcm)
        p.execute(training=(self.rx_entry, self.count == 0))
        self.count += 1
        gain = p.memory(LINE+5, 1)
        if not self.gains or gain != self.gains[-1][1]:
            self.gains.append((self.count, gain))
