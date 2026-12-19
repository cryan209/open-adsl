"""Run the 14-POTS training buffer writer and initial gain controller."""
import math
import struct

from dmt import CP, N, WINDOW, rotation, spectrum, with_prefix
from gdmt_messages import C_MSG2, MessageError, bits_to_bytes, bytes_to_bits, encode_c_rates, parse_pattern
from gdmt_training import SILENCE, PILOT_LEVEL, cutback_gain, prd, qam4_bins, r_reverb_bins, synthesize
from .dsp_probe import DET, LINE, PORT, signed

# Addresses of the 32-byte records, including the two-byte state prefix.
STATES = {"C-REVERB1": 0x80018128, "C-REVERB2": 0x80018268,
          "C-REVERB3": 0x800182c8, "C-SEGUE1": 0x80018408,
          "CRATES1A": 0x80018428, "CRATES1B": 0x80018448,
          "C_MSGS1": 0x80018468, "C-MEDLEY": 0x80018488,
          "C-MSG2": 0x80018968, "C-RATES2": 0x80018988, "C-B&G": 0x800189a8,
          "REVERB5I": 0x80018ac8, "C-SEGUE3": 0x80018ae8, "RSEGUE5A": 0x80018b08,
          "RSEGUE5B": 0x80018b28, "SHOWTIME": 0x80018b48}


class Training:
    def __init__(self, probe, mute_first=False, native_rbg=False, oam=None):
        self.oam = oam
        self.native_rbg = native_rbg
        self.rbg_status = None
        self.online = False
        self.tx_symbols = self.rx_symbols = 0
        self.data_control = None
        self.mute_first = mute_first
        self.p = probe
        for offset, n in [(0xa5b0, 16), (0xa58, 1024), (0xe58, 288), (0xb580, 12), (0x9298, 128), (0x939c, 936), (0xb658, 64), (0xb774, 4)]:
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
        self.final_frames = {}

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

    def fit_upstream(self, target, margin_db, max_bits, gap_db, trellis, *, offers=None, mode=3):
        """Run the option scan, or enter at iteration zero for a fixed-target test."""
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
        if offers is not None:
            p.memory(0x80015808, 1, mode)
            p.memory(config+11, 1, round(margin_db))
            p.memory(PORT+68, 4, 0x80017000)
            p.mem[0x17000:0x17078] = encode_c_rates(offers, extended=True)
        else:
            base = round(gap_db*256/(10*math.log10(2)))
            p.memory(rx, 4, base+round(margin_db*85)+83)
            p.memory(rx+4, 4, sum(bool(b) for b in self.loading))
            p.memory(rx+12, 4, target)
            p.memory(rx+16, 4, 0)
            p.memory(rx+24, 2, base)
        for stage, entry, limit in (("margin", 0x126a8, 105), ("fine gain", 0xece8, 111)):
            if stage == "fine gain":
                target = p.memory(rx+12)
                p.memory(PORT+68, 4, 0x80018300)
            for i in range(limit):
                self.calls[stage] = i+1
                first = i == 0 and (stage == "fine gain" or offers is not None)
                status = p.execute(training=(entry, first))
                if status == 3 and stage == "margin":
                    raise MessageError("D50 rejected all rate options")
                if status == 1:
                    break
            else:
                raise RuntimeError(f"D50 {stage} did not converge")
        if offers is not None:
            self.up_option = p.memory(config+16, 1)+1
            if target != offers[self.up_option-1].bits("up", mode):
                raise RuntimeError("D50 upstream framing size mismatch")
        self.bg = bytes(p.mem[0x18300:0x1833e])
        rows = bitloading.decode("c", self.bg)
        overhead = bitloading.trellis_overhead(sum(bool(r.bits) for r in rows)) if trellis else 0
        if sum(r.bits for r in rows) != target + overhead:
            raise RuntimeError("D50 C-B&G payload mismatch")
        return rows, signed(p.memory(config+13, 1), 8)

    def final_messages(self, remote_pattern, faults=()):
        """Pack the final reply and read both carrier banks from mode 1."""
        p = self.p
        p.memory(PORT+0x2bc, 4, 0x80018a00)
        p.memory(PORT+68, 4, 0x80018500)
        if p.execute(training=(0xea34, True)):
            raise RuntimeError("D50 C-MSG2 deferred")
        p.memory(PORT+68, 4, 0x80018504)
        p.memory(PORT+64, 4, 0x80018700)
        p.memory(PORT+72, 4, 0x80018800)
        p.memory(PORT+0x55, 1, remote_pattern)
        if p.execute(training=(0xe878, True)):
            raise RuntimeError("D50 rejected R-RATES2")
        result = []
        for stage, address in (("C-MSG2", 0x80018500), ("C-RATES2", 0x80018504),
                               ("C-B&G", 0x80018300)):
            p.memory(PORT+68, 4, address)
            p.memory(LINE+28, 2, self.field(stage, 20) >> 16)
            frame = bytearray()
            for i in range(self.field(stage, 12)):
                addr = p.execute(training=(self.field(stage, 16), i == 0))
                if addr != 0x80012000 or p.tx_control != (1, 4813):
                    raise RuntimeError(f"unexpected {stage} transmitter state")
                bank = p.mem[0x12056:0x1205e]
                if bank != p.mem[0x120b6:0x120be] or set(bank)-{0, 64}:
                    raise RuntimeError(f"invalid {stage} carrier banks")
                frame.append(sum((v >> 6) << j for j, v in enumerate(bank)))
            self.final_frames[stage] = frame.hex()
            if stage in faults:
                frame[0] ^= 1
            result.extend(bytes_to_bits(frame))
        msg = C_MSG2.decode(result[:32], "C-MSG2")
        down, up = parse_pattern(p.memory(0x80018504, 1), combined=True)
        if up != self.up_option or down != parse_pattern(remote_pattern):
            raise RuntimeError("D50 C-RATES2 option mismatch")
        return msg, result

    def receive_rbg(self, eq, symbols):
        """REVERB5C slices both FFT banks and checks their independent CRCs."""
        import bitloading
        from gdmt_messages import MessageError, R_MSG_CARRIERS
        p = self.p
        if len(symbols) != 512:
            raise ValueError("expected 510 R-B&G bytes and R-CRC5")
        for offset, ptr in ((68, 0x80019000), (16, 0x80019400),
                            (24, 0x80019800), (28, 0x80019a00)):
            p.memory(PORT+offset, 4, ptr)
        p.memory(LINE+28, 2, 510)
        carriers = [base+j for base in R_MSG_CARRIERS for j in range(4)]
        # The bench equalizer removes the channel. Use a real unity
        # reference for the DSP's complex dot and cross products.
        for k in carriers:
            struct.pack_into('<ii', p.mem, DET-0x80000000+256+8*k, 1024 << 16, 0)
        for i, symbol in enumerate(symbols):
            for k, z in eq.equalize(symbol, carriers).items():
                pair = [max(-32768, min(32767, round(v*256))) << 12 for v in (z.real, z.imag)]
                struct.pack_into('<ii', p.mem, 0x11000+8*k, *pair)
            self.rbg_status = p.execute(training=(0x1ab90, i == 0))
            self.calls["R-B&G"] = i+1
            if self.rbg_status:
                raise MessageError(f"D50 R-CRC5 rejected (status {self.rbg_status})")
        table = bitloading.decode("r", bytes(p.mem[0x19000:0x191fe]))
        # REVERB5D expands 32 entries per call and records gsync separately.
        for i in range(8):
            status = p.execute(training=(0xe4b8, i == 0))
            if status != int(i == 7):
                raise MessageError(f"unexpected D50 R-B&G table status {status}")
        self.rbg_sync = p.memory(0x80015812, 2)
        self.rbg_pilot = table[63].gain
        if tuple(p.mem[0x19405:0x19800:4]) != tuple(row.bits for row in table):
            raise MessageError("D50 mapper bits disagree with R-B&G")
        return table

    def prepare_transition(self, upstream):
        """Supply the negotiated tone list and equalized REVERB reference."""
        p = self.p
        for offset, ptr in ((0, 0x8001a800), (12, 0x8001a000), (20, 0x80018100),
                            (36, 0x8001a200), (40, 0x8001a400), (44, 0x8001a600),
                            (76, 0x8001aa00), (0x2b8, 0x8001ac00)):
            p.memory(PORT+offset, 4, ptr)
        # In the probe's split context the mode-4 writer reads the packed
        # pilot word at A10 + 0x11e. Preserve the received gain verbatim.
        p.memory(PORT+0x11e, 2, p.memory(0x80019000+2*63, 2))
        p.mem[0xb6e0:0xb720] = p.im.read(0x8000b6e0, 64)
        # Input windows are already channel-equalized. Seed the complex
        # coefficients of 0x1c420 with unity in the device's Q14 format.
        for k in range(32):
            struct.pack_into('<ii', p.mem, 0x1a200+8*k, 16384 << 16, 0)
        self.tones = [k for k, row in enumerate(upstream, 1) if row.bits]
        reference = r_reverb_bins()
        prev = 0
        for k in self.tones:
            z = reference[k]
            struct.pack_into('<hh', p.mem, 0x1a000+4*k, int(z.real*1024), int(z.imag*1024))
            p.memory(0x80018182+4*prev, 1, k)
            p.memory(0x80018181+4*k, 1, upstream[k-1].bits)
            prev = k
        p.memory(0x80018182+4*prev, 1, 0)

    def configure_frames(self, offers, down, up, mode, coded):
        """Run the line-zero framer setup on the two selected C-RATES-RA records."""
        from .framer import FramerRegisters
        p = self.p
        p.mem[0xb17c:0xb190] = p.im.read(0x8000b17c, 20)
        p.mem[0x12df8:0x12e70] = encode_c_rates(offers, extended=True)
        # Board descriptor, completion byte and line context pointers.
        for addr, value in ((0x8000981c, 0x8001b000), (0x8001b004, 0x8001b010),
                            (0x80009820, 0x8001b020), (PORT+0x2b4, 0x8001ae00),
                            (PORT+0x2b8, 0x8001ac00), (PORT+0x2bc, 0x80018a00)):
            p.memory(addr, 4, value)
        p.memory(0x8001b020, 1, 0)
        for offset, value in ((0x690, up-1), (0x6a8, down-1), (0x69b, int(coded)), (0x6a0, mode)):
            p.memory(PORT+offset, 1, value)
        p.execute(training=(0x139cc, False))
        if p.memory(0x8001b020, 1) != 2:
            raise RuntimeError("D50 framer setup incomplete")
        # Give the firmware an empty line-zero DMA queue.
        p.memory(0x80000700, 4, 0x8001b200)
        p.memory(0x8001b200, 2, 0)
        p.execute(training=(0x9330, False))
        self.framer = FramerRegisters(p)
        if self.oam:
            self.oam.start_counters()
        self.tx_frame, self.rx_frame = self.framer.tx, self.framer.rx
        for direction, index, layout in (("down", down, self.tx_frame), ("up", up, self.rx_frame)):
            if layout != (offers[index-1].framing(direction, mode), coded):
                raise RuntimeError(f"D50 {direction} framing mismatch {layout}")

    def final_segue(self, cutback):
        """Clock the shared REVERB5I/C-SEGUE3 timer with zero extra delay."""
        p = self.p
        p.memory(PORT+0x2b4, 4, 0x8001ae00)
        if p.execute(training=(self.field("REVERB5I", 24), True)) != 1:
            raise RuntimeError("D50 did not start C-SEGUE3")
        stage = "C-SEGUE3"
        count = self.field(stage, 12)
        for i in range(count):
            wave = self.transmit(stage, i, cutback)
            status = p.execute(training=(self.field(stage, 24), False))
            if status != int(i == count-1):
                raise RuntimeError("D50 C-SEGUE3 timer mismatch")
            yield with_prefix(wave)

    def drain_commands(self, expected):
        """Consume the line-zero board writes enqueued by the SHOWTIME handlers."""
        p = self.p
        queue = p.memory(0x80000704)
        count = p.memory(queue, 2)
        if count != len(expected):
            raise RuntimeError(f"D50 queued {count} writes, expected {expected}")
        commands = tuple((p.memory(queue+4+8*i, 2), p.memory(queue+8+8*i)) for i in range(count))
        if tuple(addr for addr, value in commands) != expected:
            raise RuntimeError(f"unexpected D50 board commands {commands}")
        self.board.update(commands)
        p.memory(queue, 2, 0)

    @property
    def pilot_amplitude(self):
        # Register C3 holds the firmware's fixed-point gain shifted left four.
        return (self.board[0xc3] >> 4) / 4813

    def begin_data(self):
        p = self.p
        p.mem[0xaa34:0xaa5c] = p.im.read(0x8000aa34, 40)
        p.memory(0x80000704, 4, 0x8001b100)
        p.memory(0x8001b100, 2, 0)
        self.board = {}
        p.memory(LINE+28, 2, self.field("RSEGUE5A", 20) >> 16)
        p.execute(training=(self.field("RSEGUE5A", 16), True))
        self.tx_symbols = 1
        self.drain_commands((0xc1, 0xc2, 0xc0, 0xc3, 0x92, 0x94))
        self.data_control = (p.memory(0x800086a1, 1), self.board[0xc3] >> 4)
        if not self.data_control or self.data_control[0] != 4 or not self.data_control[1]:
            raise RuntimeError(f"missing D50 data mode {self.data_control}")

    def receive_indicators(self, octets):
        if self.oam:
            self.oam.indicator(self.framer.rx_crc.status, octets)

    def crc_control(self, inject):
        """Run the original bCorruptCRC write and one-shot clear."""
        if inject:
            self.p.memory(PORT+1, 1, 4)
        control = self.p.execute(training=(0x8860, False))
        return bool(control & 4)

    def clock_tx(self, sync=False):
        """Mode 4 advances the 68+1 symbol counter and services bit swaps."""
        p = self.p
        if bool(p.memory(0x80015000, 2)) != sync:
            raise RuntimeError("D50 TX sync phase mismatch")
        if p.execute(training=(self.field("SHOWTIME", 16), False)):
            raise RuntimeError("unexpected D50 TX buffer change")
        self.tx_symbols += 1

    def mapper_factors(self, table):
        """Convert DSP mantissas and packed exponents to bench QAM units."""
        from gdmt_data import constellation
        p = self.p
        unity = p.memory(0x8000b658+4*2+2, 2)  # 4-QAM normalization
        factors = {}
        for k, row in enumerate(table, 1):
            if not row.bits:
                continue
            word = p.memory(0x80019a00+4*(k//8))
            exponent = word >> (4*(k%8)) & 15
            mantissa = p.memory(0x80019800+2*k, 2)
            amplitude = mantissa * 2**(exponent-7) * 2 / unity
            factors[k] = amplitude / (constellation(row.bits)[2] * row.gain/512)
        return factors

    def data_rx(self, eq, symbol, sync=False):
        """Clock the DSP and return its complex output to the constellation decoder."""
        p = self.p
        if self.online and bool(p.memory(0x80015400, 2)) != sync:
            raise RuntimeError("D50 RX sync phase mismatch")
        self.transition_rx("SHOWTIME", eq, symbol)
        self.rx_symbols += 1
        if not sync:
            return {k: complex(*struct.unpack_from('<hh', p.mem, 0x1aa00+4*k))/256
                    for k in self.tones}

    def transition_rx(self, stage, eq, symbol):
        """Clock one equalized FFT window through the state record's RX entry."""
        p = self.p
        scale = 4096 if stage == "SHOWTIME" and self.rx_symbols % 69 != 68 else 1024
        for k, z in eq.equalize(symbol, self.tones).items():
            pair = [max(-32768, min(32767, round(v*scale))) << 8 for v in (z.real, z.imag)]
            struct.pack_into('<ii', p.mem, 0x11000+8*k, *pair)
        count = self.calls.get(stage, 0)
        p.memory(LINE+28, 2, self.field(stage, 28) >> 16)
        self.calls[stage] = count+1
        before = p.memory(LINE+8, 2)
        status = p.execute(training=(self.field(stage, 24), count == 0))
        if stage == "SHOWTIME":
            if count == 0:
                self.drain_commands((0x2b, 0x27))
                if self.board[0x27] != 1:
                    raise RuntimeError("D50 receiver disabled")
            self.online = status == 0 and p.memory(LINE+8, 2) == (before+int(count == 0)) % 65536
            if not self.online:
                raise RuntimeError("D50 SHOWTIME entry failed")
        return status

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
