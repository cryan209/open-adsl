"""Native Nokia MEDLEY accumulator readout and downstream offer selection."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from struct import pack, unpack

from gdmt_messages import MessageError, bytes_to_bits

from .training import ADC_SCALE, PILOT_BIN
from gdmt_training import C_BINS

MEDLEY_READOUT = 0x2E6B8
MEDLEY_FINISH = 0x2EA40
SELECT_OFFER = 0x16560
C_MESSAGES_RA_CTOR = 0xBC10
C_MESSAGES_RA_DONE = 0x2A8E0
C_MESSAGES_RA_NEXT = 0x2B4B0
LOGGER_BUS = 0x13000000
TONES = 256


@dataclass(frozen=True)
class Selection:
    exchange: str
    capacity: int
    option: int | None
    required_bits: int


class NativeMedley:
    """Feed actual MEDLEY moments to the ASIC logger boundary.

    Firmware reads and computes coherent levels, residual noise and SNR. The
    current bench still converts per-tone SNR to aggregate data capacity.
    Only the firmware selects among its validated offered rates.
    """

    def __init__(self, messages, *, annex_a=False):
        from unicorn import UC_HOOK_CODE

        self.messages = messages
        self.annex_a = annex_a
        native = self.native = messages.native
        self.selections = []
        self.symbols = 0
        self.adaptive_payload = None
        self._ra_phase = False
        self._ra_ok = None
        self.itf = native._r32(messages.message + 4)
        self.monitor, self.reader, self.channel, self.channel_vtable, self.pilot_feq, self.required, self.latency = (
            native._alloc(n) for n in (0xA0, 0x10, 0x2000, 0x80, 0x1000, 4, 4)
        )
        native.cpu.mem_map(LOGGER_BUS, 0x4000)
        for address, value in (
            (self.monitor + 0x64, LOGGER_BUS),
            (self.reader + 4, self.itf),
            (self.channel, self.channel_vtable),
            (self.channel + 4, self.itf),
            (self.itf + 0xD8, self.pilot_feq),
            (self.itf + 0xE4, self.monitor),
            (self.itf + 0x9C, self.reader),
            (messages.rx + 4, self.itf),
            (messages.caps + 0x2EC, 8192),  # local Annex A downstream cap, kbps
        ):
            native._w32(address, value)
        if messages.dispatcher:
            # Runtime 0x14de4 loads the monitor count then sets bit 9.
            bank = messages.dispatcher.exchange.irq.bank
            for field, offset in ((0x5C, 0x728), (0x6C, 0x72A)):
                native.cpu.mem_write(self.monitor + field, pack("<II", bank, offset // 2))
        # Neutral pilot-only FEQ seed at the measurement checkpoint. It
        # adjusts the pilot bin only, which is excluded from data loading.
        native.cpu.mem_write(self.pilot_feq + 0x88 + PILOT_BIN * 12,
                             pack("<iiI", 0, round((2**19) / (2**0.5)), 0))
        for i, (offset, value) in enumerate(((0x20, C_BINS[0]), (0x24, C_BINS[-1]), (0x34, PILOT_BIN))):
            entry = 0x5E0A0 + 2*i
            native.cpu.hook_add(UC_HOOK_CODE, lambda _c, _a, _s, _u, v=value: native._return(v),
                                begin=entry, end=entry)
            native._w32(self.channel_vtable + offset, entry | 1)
        native.cpu.hook_add(UC_HOOK_CODE, self._capture_snr, begin=MEDLEY_FINISH, end=MEDLEY_FINISH)
        self.ra = native._call(C_MESSAGES_RA_CTOR, 0, self.itf)
        # This dispatch is observed, but not delivered to the absent task graph.
        native.cpu.hook_add(UC_HOOK_CODE, self._adaptive_accepted,
                            begin=C_MESSAGES_RA_NEXT, end=C_MESSAGES_RA_NEXT)

    def _capture_snr(self, cpu, _address, _size, _user):
        sp = cpu.reg_read(self.native.arm.UC_ARM_REG_SP)
        self._db = unpack(f"<{TONES}f", cpu.mem_read(sp + 0x70, TONES * 4))

    def measure(self, meter):
        """Adapt correlation accumulators, not precomputed SNR, from sampled PCM."""
        if meter.direction != "down" or meter.annex != "A" or not meter.count:
            raise ValueError("the Nokia checkpoint requires downstream Annex A MEDLEY")
        self.symbols = meter.count
        # The ASIC stores correlation sums as signed 24-bit values, and
        # accumulates squared magnitude in units eight times larger.
        first, second = [], []
        for k in range(TONES):
            z = meter.sum.get(k, 0j) * ADC_SCALE
            i, q = (min(0x7FFFFF, max(-0x800000, round(x))) & 0xFFFFFF
                    for x in (z.real, z.imag))
            power = min((1 << 40) - 1, round(meter.square.get(k, 0.0) * ADC_SCALE**2 / 8))
            first.extend(((i >> 16) | ((q >> 16) << 8), i & 0xFFFF, q & 0xFFFF, power >> 24))
            second.extend(((power >> 8) & 0xFFFF, (power & 0xFF) << 8))
        n = self.native
        n.cpu.mem_write(LOGGER_BUS + 0x2000, pack(f"<{len(first)}H", *first))
        n.cpu.mem_write(LOGGER_BUS + 0x2800, pack(f"<{len(second)}H", *second))
        self._db = None
        caps = self.messages.caps + 0x220
        config = n._r32(caps)
        if self.annex_a:
            n._w32(caps, config & ~0x200)
        try:
            n._call(MEDLEY_READOUT, self.channel, meter.count)
        finally:
            n._w32(caps, config)
        if self._db is None:
            raise RuntimeError("native SNR routine never returned its per-tone table")
        xy = unpack(f"<{2*TONES}f", n.cpu.mem_read(self.channel + 0x90, 8*TONES))
        noise = unpack(f"<{TONES}f", n.cpu.mem_read(self.channel + 0x898, 4*TONES))
        self.means = {k: complex(xy[2*k], xy[2*k+1]) / ADC_SCALE for k in meter.bins}
        self.residuals = {k: noise[k] / ADC_SCALE**2 for k in meter.bins}
        snr, power = {}, 0.0
        for k, mean in self.means.items():
            signal, residual, db = abs(mean)**2, self.residuals[k], self._db[k]
            if not all(map(isfinite, (signal, residual, db))):
                raise RuntimeError(f"non-finite Nokia MEDLEY result on tone {k}")
            snr[k] = db if signal > 0 and residual > 0 else None
            power += signal
        return snr, power

    def _adaptive_accepted(self, _cpu, _address, _size, _user):
        if self.messages.dispatcher:
            exchange = self.messages.dispatcher.exchange
            if exchange.sending:
                return
            if _cpu.reg_read(self.native.arm.UC_ARM_REG_R0) != exchange.owner:
                raise RuntimeError("unexpected rate-exchange owner")
            if self._ra_phase:
                self._ra_ok = True
            exchange.suspend(_address)
            return
        if not self._ra_phase:
            raise RuntimeError("unexpected RA dispatch outside native receive")
        self._ra_ok = True
        self.native._return()

    @staticmethod
    def _pair_swap(value):
        return ((value & 0x55) << 1) | ((value & 0xAA) >> 1)

    @classmethod
    def bank_words(cls, equalizer, symbols, carriers):
        words = []
        for symbol in symbols:
            a, b = (cls._pair_swap(equalizer.byte(symbol, (base,))) for base in carriers)
            words.append(a | b << 8)
        return words

    def receive_adaptive(self, equalizer, symbols, carriers):
        if len(symbols) != 130 or len(carriers) != 2:
            raise ValueError("expected a 130-symbol C-MESSAGES-RA with two carrier banks")
        return self.decode_adaptive(self.bank_words(equalizer, symbols, carriers))

    def decode_adaptive(self, words):
        if len(words) != 130:
            raise ValueError("expected 130 C-MESSAGES-RA modem words")
        self._ra_phase = True
        self._ra_ok = False
        n = self.native
        try:
            self.messages.complete(self.ra, C_MESSAGES_RA_DONE, self.ra + 0x14, words)
        finally:
            self._ra_phase = False
        if not self._ra_ok:
            raise MessageError("Nokia firmware rejected C-RATES-RA/C-MSG-RA CRC")
        data = n.cpu.mem_read(self.ra + 0x14, 260)
        self.adaptive_payload = bytes(data[::2])
        return bytes_to_bits(self.adaptive_payload)

    def choose(self, exchange, capacity):
        if exchange not in ("first", "adaptive") or not 0 <= capacity <= 0x7FFF:
            raise ValueError("invalid rate selection checkpoint")
        if not self.messages.checks or not self.messages.checks[-1].accepted:
            raise RuntimeError("Nokia has not accepted C-MESSAGES1")
        if exchange == "adaptive" and not self._ra_ok:
            raise RuntimeError("Nokia has not accepted C-MESSAGES-RA")
        result = self.native._call(SELECT_OFFER, self.messages.rx, capacity,
                                   self.required, self.latency)
        if result not in (0, 1, 2, 3, 5):
            raise RuntimeError(f"unexpected Nokia option {result}")
        option = None if result == 5 else result + 1
        required, = unpack("<H", self.native.cpu.mem_read(self.required, 2))
        self.selections.append(Selection(exchange, capacity, option, required))
        return option
