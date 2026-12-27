"""Register and indirect RAM model for the reset-booted 2230 SACHEM."""
from collections import deque
from struct import pack_into, unpack_from

BASE = 0x01400000
SIZE = 0x6000
# Halfword offsets observed during host command 3 and receiver acquisition.
REGISTERS = frozenset((
    # 0x32 is written by the R04 modem initialization and close handlers.
    0x20, 0x22, 0x32, 0x102, 0x104, 0x118, 0x11A, 0x120, 0x122, 0x128, 0x12A,
    0x130, 0x132, 0x138, 0x13A, 0x14A, 0x160, 0x162, 0x168, 0x16A,
    0x200, 0x204, 0x206, 0x20A, 0x20E, 0x214, 0x216, 0x218, 0x21A, 0x21C, 0x21E, 0x240, 0x242, 0x244, 0x246, 0x24A,
    0x24E, 0x256, 0x258, 0x25A, 0x25C, 0x260, 0x262, 0x264, 0x266, 0x26A, 0x26E, 0x300, 0x302, 0x400, 0x402, 0x60C, 0x612, 0x61A, 0x61C, 0x61E,
    0x700, 0x702, 0x706, 0x800, 0x802, 0x806, 0x902, 0x906, 0x908, 0x920, 0xB60, 0xB62, 0xB64, 0xB68,
    0xC00, 0xC04, 0xC06, 0xC0C, 0xC0E, 0xC10, 0xC12, 0xC42, 0xC44, 0xD00, 0xD02, 0xD04, 0xD06, 0xE00, 0xE02, 0xE04, 0xE0A, 0xE0C, 0xE0E, 0xF00,
    # Final SEGUE and showtime setup on the booted Annex A path.
    0x110, 0x112, 0x140, 0x142, 0x148, 0x500, 0x502, 0x508, 0x518, 0x51A, 0x51E, 0x520, 0x522,
    0x602, 0x608, 0x60E, 0x610, 0x618, 0x808, 0x80A, 0xA02, 0xA06, 0xA08, 0xA20, 0xC20, 0xF04,
))
RAM = ((0, 0x10), (0xB00, 0xB2C), (0x1000, 0x1040), (0x1400, 0x1600),
       (0x1C00, 0x2000), (0x2000, 0x2C00), (0x3800, 0x4200), (0x5400, 0x5500))


# Status register to summary bit. TX sequence uses bit 10.
GROUPS = {0x118: 4, 0x128: 16, 0x138: 64, 0x140: 128, 0x148: 256, 0x160: 2048, 0x168: 1024}


class Sachem:
    def __init__(self):
        self.memory = bytearray(SIZE)
        self.rows = {}
        self.windows = 0
        self.sampled = set()
        self.logger_generation = 0
        self.power_reads = set()
        self.eoc_rx = deque()
        self.eoc_tx = deque()
        self.rx_fifo = deque()
        self.tx_fifo = bytearray()
        self.rx_cell_sync = 0

    def set_rx_cell_sync(self, *, fast, interleaved):
        # R04 checks these active-high status bits at 0x2bb0a/0x2bb40.
        self.rx_cell_sync = (int(fast) << 14) | (int(interleaved) << 13)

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
        if offset == 0xC00:
            return (value & ~0x6000) | self.rx_cell_sync
        if offset == 0x612:
            return value & ~32 if self.eoc_rx else value | 32
        if offset == 0x610:
            if not self.eoc_rx:
                raise RuntimeError("SACHEM EOC FIFO underflow")
            return self.eoc_rx.popleft()
        if offset == 0xD00:
            return value & ~2 if self.rx_fifo else value | 2
        if offset == 0xD02:
            if not self.rx_fifo:
                raise RuntimeError("SACHEM RX FIFO underflow")
            return self.rx_fifo.popleft()
        if offset in GROUPS:
            self._store(offset, 0)
            self._store(0x104, self.word(0x104) & ~GROUPS[offset])
        elif 0x1c00 <= offset < 0x2000:
            self.power_reads.add((offset - 0x1c00) // 4 + 3)
        elif 0x2000 <= offset < 0x2800:
            self.sampled.add((offset - 0x2000) // 8)
        return value

    def write(self, offset, value):
        self._check(offset)
        if offset == 0x508:
            self.eoc_tx.extend([self.word(0x500)] * value)
        if offset == 0xe00:
            self.logger_generation += 1
        if offset == 0xD04 and value & 1:
            self.tx_fifo.clear()
        elif offset == 0xD06:
            self.tx_fifo.extend(value.to_bytes(2, "little"))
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
        mask = self.word(0x12A) & 0xc0
        if mask in (0x40, 0x80):
            # Bit 6 uses the second logger field, as in NativePilotMonitor.
            shift = 7 if mask == 0x40 else 0
            return 1 << ((self.word(0xE00) >> shift) & 15)
        return 0

    def training_event(self, status, mask):
        group = GROUPS[status]
        if not self.word(0x102) & group or not self.word(status + 2) & mask:
            raise RuntimeError("masked training event")
        self._store(status, self.word(status) | mask)
        self._store(0x104, self.word(0x104) | group)

    def publish_power(self, powers):
        # 0x19ac8 reads the high half first, indexing tone k at row k-3.
        for k in range(3, 256):
            value = min(0xffffffff, round(powers[k]))
            pack_into("<HH", self.memory, 0x1c00 + 4 * (k - 3), value >> 16, value & 0xffff)
        self.power_reads.clear()
        self.training_event(0x128, 32)

    def finish_tx(self):
        if not self.word(0x102) & 64 or not self.word(0x13a) & 1:
            raise RuntimeError("SACHEM TX completion masked")
        if not self.tx_fifo or len(self.tx_fifo) != self.word(0x21a):
            raise RuntimeError("incomplete SACHEM TX burst")
        self.tx_fifo.clear()
        self._store(0x218, 0)
        self._store(0x138, 1)
        self._store(0x104, self.word(0x104) | 64)

    def queue_rx(self, words):
        """Post one demapper burst to the guest's RX queue interrupt."""
        words = tuple(words)
        # 0x180a2 can request a final burst of up to 26 words instead
        # of the regular 16, with three extra ticks in the compare.
        tail = (self.word(0x258) & 255) - 3
        if not (1 <= len(words) <= 16 or 16 < len(words) == tail <= 26):
            raise ValueError("unexpected RX FIFO burst length")
        if any(not 0 <= w <= 0xffff for w in words):
            raise ValueError("expected RX halfwords")
        if self.rx_fifo or self.word(0x118) or self.word(0xd00) & 1:
            raise RuntimeError("SACHEM RX FIFO busy or held in reset")
        if not self.word(0x102) & self.word(0x11a) & 4:
            raise RuntimeError("SACHEM RX interrupt masked")
        self.rx_fifo.extend(words)
        self._store(0x118, 4)
        self._store(0x104, self.word(0x104) | 4)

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
        self._store(0x128, self.word(0x12A) & 0xc0)
        self._store(0x104, self.word(0x104) | 16)


class StartupReceiver:
    """Clock a reset-booted ARM guest from the simulated line.

    The optional observer runs on the simulation thread after any advance
    that delivers one or more RTOS ticks, including during SHOWTIME.
    Set activate=False when attaching after the live host has already
    delivered its activation command to a freshly uploaded modem.
    """

    def __init__(self, modem, *, on_advance=None, activate=True):
        self.modem = modem
        self.on_advance = on_advance
        if activate:
            modem.activate()
        self.samples = []
        self.phase = 0
        self.previous = 0
        self.closed_at = None
        self.rx_at = None
        self.windows = []
        self.galf_at = self.flag_at = self.clr_at = None
        self.pilot_at = self.monitor_at = None
        self.pilot_callbacks = []
        self.timer_owner = None
        self.quiet_periods = 0
        self.reverb_at = self.power_at = None
        self.powers = [0.0] * 256
        self.power_periods = 0
        self.analysis_windows = []
        self.analysis_count = 0
        self.analysis_events = []
        self.rate1_batches = []
        self.rx_position = None
        self.rate1 = self.adaptive = self.rate2 = None
        self.adaptive_batches = []
        self.final_batches = []
        self.final_outcome = self.original_gain = self.reply = None
        self.statistics_samples = []
        self.eoc_commands = []
        self.state_address = self.tx_done_at = self.showtime_at = None
        self.tone_rows = self.bits_gains = None
        self.medley_start = self.medley_end = self.medley_count = None
        self.transmissions = []
        self.completions = []
        self.skip = 0
        self.aligned = []
        self.bursts = []
        self.bits = []
        self.reference = None
        from ghs import correlators
        self.refs = correlators("c")

    def _clock(self, block):
        if len(block) != 256:
            raise ValueError("expected one 256-sample G.hs grid period")
        self.advance_grid()

    def advance_grid(self):
        return self.advance_samples(512)

    def advance_samples(self, samples):
        from ghs import FS

        # One modeled RTOS tick per millisecond. Keep fractional samples.
        self.phase += samples * 500
        ticks, self.phase = divmod(self.phase, FS)
        self.modem.advance(ticks)
        if ticks and self.on_advance is not None:
            self.on_advance(self)
        return ticks

    def __call__(self, block):
        if self.rx_at is not None:
            self.galf(block)
            return True
        self._clock(block)
        m = self.modem
        count = m.dsp.window_size
        if count:
            # Double the 1.104 MHz grid by linear interpolation.
            for value in block:
                adc = max(-32768, min(32767, round(value * 32768)))
                self.samples.extend(((self.previous + adc) // 2, adc))
                self.previous = adc
            if len(self.samples) == count * 512:
                was_open = m.dsp.word(0x26a) & 1
                self.windows.append((m.ticks, m.dsp.word(0x12a), count))
                m.receive(self.samples)
                self.samples.clear()
                if was_open and not m.dsp.word(0x26a) & 1:
                    self.closed_at = m.ticks
        else:
            self.previous = max(-32768, min(32767, round(block[-1] * 32768)))
        if self.closed_at is not None and m.dsp.word(0x11a) & 4:
            self.rx_at = m.ticks
        return self.rx_at is not None

    def _phase_words(self, block, count):
        from ghs import project

        self._clock(block)
        dsp = self.modem.dsp
        if dsp.word(0xd00) & 1 or not dsp.word(0x11a) & 4:
            return
        if self.skip:
            self.skip -= 1
            return
        tones = project(block, 0, 256, self.refs)
        if self.reference is None:
            self.reference = tones
        score = sum((z * ref.conjugate()).real for z, ref in zip(tones, self.reference))
        self.bits.append(int(score < 0))
        if len(self.bits) == count * 16:
            words = tuple(sum(bit << j for j, bit in enumerate(self.bits[i:i+16]))
                          for i in range(0, len(self.bits), 16))
            self.bits.clear()
            return words

    def galf(self, block):
        """Deliver oversampled A43 carrier polarity until the guest changes RX mode."""
        if self.galf_at is not None:
            return True
        m = self.modem
        # 0x23d7c consumes nine halfwords and searches for two 0x7f patterns.
        words = self._phase_words(block, 9)
        if words:
            self.bursts.append((m.ticks, words))
            m.receive_words(words)
            if m.dsp.word(0x11a) & 7 == 7:
                self.galf_at = m.ticks
                # 0x240ee measures alignment from the start of this burst.
                self.skip = (m.dsp.word(0x25a) - len(words) * 16) % 64
        return self.galf_at is not None

    def flag(self, block):
        """Feed aligned phase samples to the guest's differential decoder."""
        if self.flag_at is not None:
            return True
        m = self.modem
        words = self._phase_words(block, 4)
        if words:
            self.aligned.append((m.ticks, words))
            m.receive_words(words)
            # After 0x24840 accepts 0x7e, the guest arms the TX interrupts.
            if m.dsp.word(0x122) & m.dsp.word(0x13a) & 1:
                self.flag_at = m.ticks
        return self.flag_at is not None

    def exchange(self, block, finished):
        """Clock the same guest through RX, FIFO drain and subsequent TX bursts."""
        m = self.modem
        if finished:
            self.completions.append(m.ticks)
            m.transmit_complete()
        words = self._phase_words(block, 4)
        if words:
            m.receive_words(words)
        length = m.dsp.word(0x21a)
        if (len(self.transmissions) == len(self.completions) and length
                and len(m.dsp.tx_fifo) == length):
            if not self.transmissions:
                self.clr_at = m.ticks
            phases = bytes(m.dsp.tx_fifo)
            self.transmissions.append((m.ticks, phases))
            return phases

    def pilot(self, block):
        """Clock one 512-sample training period, including the end of G.hs RX."""
        m = self.modem
        if self.monitor_at is not None:
            return True
        # One training period spans the same time as a 256-sample G.hs block.
        if not m.dsp.window_size:
            self.exchange(block[::2], False)
            return False
        self._clock(block[::2])
        count = m.dsp.window_size
        if not count:
            self.samples.clear()
            return False
        self.samples.extend(max(-32768, min(32767, round(x * 32768))) for x in block)
        if len(self.samples) == 512 * count:
            m.receive(self.samples)
            self.samples.clear()
            if self.pilot_at is None:
                if m.dsp.word(0x12a) & 0x40:
                    self.pilot_at = m.ticks
            else:
                self.monitor_at = m.ticks
                from unicorn import UC_HOOK_CODE
                from .training_timers import PILOT_CALLBACK
                m.cpu.hook_add(UC_HOOK_CODE, self._timer_callback,
                               begin=PILOT_CALLBACK, end=PILOT_CALLBACK)
        return self.pilot_at is not None

    def _timer_callback(self, cpu, address, size, data):
        self.timer_owner = cpu.reg_read(self.modem.arm.UC_ARM_REG_R0)
        # The tick counter is advanced after the interrupt returns.
        self.pilot_callbacks.append(self.modem.ticks + 1)

    def quiet_complete(self):
        return (self.timer_owner is not None and
                self.modem.cpu.mem_read(self.timer_owner + 0x20, 1)[0] == 0)

    def reverb(self, samples, accepted):
        """Post the modeled sequencer interrupt on coherent REVERB detection."""
        from dmt import spectrum

        self.advance_grid()
        if accepted:
            self.reverb_at = self.modem.ticks
            self.modem.start_reverb_measurement()
            self.accumulate_power(spectrum(samples))

    def accumulate_power(self, coefficients):
        if self.power_periods:
            self.advance_grid()
        for k in range(3, 256):
            self.powers[k] += abs(coefficients[k] * 32768) ** 2
        self.power_periods += 1
        # Bench interpretation of the low byte of the guest's 0x5008.
        count = 1 << (self.modem.dsp.word(0xe0e) & 15)
        if self.power_periods == count:
            self.modem.complete_reverb_measurement([x / count for x in self.powers])
            self.power_at = self.modem.ticks

    def analysis(self, block, period):
        """Time analysis windows relative to R-REVERB1 on the FDM bench."""
        m = self.modem
        generation = m.dsp.logger_generation
        self.advance_grid()
        self.rx_position = (period + 1) * 512
        # Allow 128 grid periods for peer detection and propagation. The
        # firmware selects echo versus channel and delays the latter by 20 ticks.
        if period in (1024 + 128, 4608 + 128, 6144 + 128):
            self.analysis_events.append((period, m.ticks))
            m.analysis_event()
        # Watch for actual logger programming, including the deferred write
        # of the same control word when switching to channel measurement.
        if m.dsp.logger_generation != generation:
            self.analysis_count = m.dsp.window_size
            self.samples.clear()
        if self.analysis_count:
            self.samples.extend(max(-32768, min(32767, round(x * 32768))) for x in block)
            if len(self.samples) == self.analysis_count * 512:
                self.analysis_windows.append((period, m.ticks, self.analysis_count))
                self.analysis_count = 0
                m.receive(self.samples)
                self.samples.clear()

    def message1(self, batch, position):
        """Deliver equalized C-MESSAGES1 votes through the booted RX FIFO."""
        if position <= self.rx_position:
            raise RuntimeError("non-monotonic training RX position")
        self.advance_samples(position - self.rx_position)
        self.rx_position = position
        self.modem.receive_words(batch)
        self.rate1_batches.append(len(batch))

    def rate1_words(self):
        dsp = self.modem.dsp
        self.rate1 = bytes(dsp.tx_fifo)
        if len(self.rate1) != 58:
            raise RuntimeError("booted guest did not queue a complete R-RATES1")
        for offset in range(0, len(self.rate1), 2):
            word = unpack_from("<H", self.rate1, offset)[0]
            yield word
            self.advance_samples(16 * 544)
        dsp.tx_fifo.clear()
        self.modem.rate1_complete()

    @property
    def state(self):
        if self.state_address is not None:
            return self.modem.cpu.mem_read(self.state_address, 1)[0]

    def segue_complete(self, status):
        if self.state != 6:
            raise RuntimeError(f"unexpected booted SEGUE state {self.state}")
        self.modem.segue_complete(status)
        if status == 0x168:
            self.tx_done_at = self.modem.ticks

    def enable_eoc(self):
        from unicorn import UC_HOOK_CODE

        def dispatch(cpu, *_):
            self.eoc_commands.append(cpu.reg_read(self.modem.arm.UC_ARM_REG_R1))

        self.modem.cpu.hook_add(UC_HOOK_CODE, dispatch, begin=0x31c58, end=0x31c58)

    def eoc_report(self):
        flags = []
        if self.modem.dsp.word(0x502) & 3 == 3:
            flags.append("REQCOR")
        if self.modem.cpu.mem_read(self.statistics_address + 0x70, 1)[0]:
            flags.append("NOTCOR")
        return dict(executed=list(self.eoc_commands), latched=sorted(flags))

    def statistics_irq(self, errors=None, *, rx_cells=(0, 0)):
        m = self.modem
        inhibit = self.statistics_address + 0x71
        if self.state != 9 or bool(m.cpu.mem_read(inhibit, 1)[0]) != (errors is None):
            raise RuntimeError("unexpected booted ARM statistics state")
        m.statistics_irq(0 if errors is None else errors, rx_cells=rx_cells)
        if m.cpu.mem_read(inhibit, 1)[0]:
            raise RuntimeError("booted statistics inhibit did not clear")
        if errors is not None:
            value = m.cpu.mem_read(self.statistics_address + 0x6c, 2)
            self.statistics_samples.append(int.from_bytes(value, "little"))

    def runtime_tick(self):
        self.advance_samples(544)
        if self.state == 9:
            self.showtime_at = self.modem.ticks
        elif self.modem.ticks - self.tx_done_at >= 50:
            raise RuntimeError(f"booted ARM missed showtime entry in state {self.state}")

    def medley_tick(self):
        self.advance_samples(544)
        if self.medley_start is None and self.modem.dsp.word(0x12a) & 128:
            self.medley_start = self.modem.ticks
            self.medley_count = self.modem.dsp.window_size

    def pointer(self, address):
        return unpack_from("<I", self.modem.cpu.mem_read(address, 4))[0]

    @property
    def tx_stage(self):
        return self.pointer(self.pointer(self.interface + 0x28) + 8)

    def rx_count(self, slot):
        queue = self.pointer(self.interface + 0xf0)
        if self.pointer(queue + 0x18) != self.pointer(self.interface + slot):
            raise RuntimeError("booted RX queue selected the wrong message receiver")
        remaining = unpack_from("<H", self.modem.cpu.mem_read(queue + 0x1c, 2))[0]
        if remaining >= 27:
            return 16
        if not remaining or remaining != (self.modem.dsp.word(0x258) & 255) - 3:
            raise RuntimeError("booted RX tail threshold disagrees with queue")
        return remaining

    def reply_words(self, fields, builder):
        from .training_reply import R_BIGI_BUILD
        lengths = {0x2E1F4: 30, 0x2E030: 18, R_BIGI_BUILD: 1024}
        dsp = self.modem.dsp
        timing = tuple(dsp.word(offset) for offset in (0x21a, 0x21c, 0x216))
        if timing != fields or len(dsp.tx_fifo) != lengths[builder]:
            raise RuntimeError(f"unexpected booted FIFO timing {timing}, expected {fields}")
        reply = bytes(dsp.tx_fifo)
        if builder == R_BIGI_BUILD:
            self.bits_gains = reply
        elif builder == 0x2E1F4:
            self.adaptive = reply
        else:
            self.rate2 = reply
        for offset in range(0, len(reply), 2):
            yield unpack_from("<H", reply, offset)[0]
        dsp.tx_fifo.clear()

        self.modem.sequence_complete()

    def adaptive_message(self, batch, symbols):
        self.modem.dsp._store(0x214, symbols & 0xffff)
        ra = self.pointer(self.interface + 0x54)
        self.modem.receive_words(batch)
        self.adaptive_batches.append(len(batch))
        if sum(self.adaptive_batches) == 130:
            self.adaptive_payload = bytes(self.modem.cpu.mem_read(ra + 0x14, 260))[::2]

    def final_message(self, batch, symbols, rms_pilot):
        from unicorn import UC_HOOK_CODE
        from .training_reply import adjust_pilot
        from .training_final import OUTCOMES, C_FINAL_DONE, ANNEX_A_SYMBOLS

        m = self.modem

        pointer = self.pointer

        def observe(cpu, address, size, data):
            if address == C_FINAL_DONE:
                self.final_receiver = cpu.reg_read(m.arm.UC_ARM_REG_R0)
                return
            if address in OUTCOMES:
                self.final_outcome = OUTCOMES[address]
                if self.final_outcome == "accepted":
                    self.tx_channel = pointer(pointer(self.final_receiver + 4) + 0x74)
                    self.final_payload = bytes(cpu.mem_read(self.final_receiver + 0x14, 2 * ANNEX_A_SYMBOLS))[::2]
                return

            reply = cpu.reg_read(m.arm.UC_ARM_REG_R7)
            interface = pointer(reply + 4)
            if interface != self.interface:
                raise RuntimeError("R-B&G builder changed modem interface")
            channel = pointer(interface + 0x70)
            self.tone_rows = bytes(cpu.mem_read(pointer(channel + 0x7c), 218 * 8))
            if rms_pilot:
                self.original_gain = adjust_pilot(cpu, reply, 64)

        m.dsp._store(0x214, symbols & 0xffff)
        hooks = []
        if sum(self.final_batches) + len(batch) == ANNEX_A_SYMBOLS:
            for pc in (C_FINAL_DONE, *OUTCOMES, 0x2dd50):
                hooks.append(m.cpu.hook_add(UC_HOOK_CODE, observe, begin=pc, end=pc))
        try:
            m.receive_words(batch)
        finally:
            for hook in hooks:
                m.cpu.hook_del(hook)
        self.final_batches.append(len(batch))
        if self.tone_rows is not None:
            self.bits_gains = bytes(m.dsp.tx_fifo)
