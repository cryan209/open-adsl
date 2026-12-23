"""Native Nokia Bigi bit budgets and downstream bits-and-gains allocation."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from math import isfinite
from struct import iter_unpack, pack, unpack

CHANNEL_CTOR = 0x2E37C
CHANNEL_SIZE = 0x257C
CONFIGURE_DOWNSTREAM = 0x2AAC4
SNR_CONVERTER = 0x12F10
MAX_CAPACITY = 0x16A7C
ALLOCATE_BITS = 0x9F14
BIGI_OFFSET = 0x1CAC
INITIAL_LOAD_DONE = 0x9C72
REPORT_CAPACITY = 0x16B2E
CLOCK_READ, CLOCK_DELTA = 0x6FF4, 0x7000
BUFFER_NEW = 0x68AC
POWER_NOT_DECREASING = 0x9CCE
# For initial zero bit/gain corrections, 0x12f10 converts raw error to
# Q4 dB relative to a reference of 2048 * 2**24 (verified with a sweep).
ERROR_REFERENCE = 1 << 35


@dataclass(frozen=True)
class CapacityProbe:
    first_tone: int
    last_tone: int
    pilot: int
    snr_q4: tuple[int, ...]
    initial_bits: tuple[int, ...]
    budget_bits: tuple[int, ...]
    supported_bits: int | None
    exhausted: bool
    stagnant_reports: int


class BigiProbe:
    """Build the real receive channel and model its FEQ error-stat registers.

    The normalized error input is derived from MEDLEY SNR, not a capture of
    the SACHEM error engine. The bench still handles wire framing and the
    SACHEM data pump.
    """

    def __init__(self, messages, margin=None, *, capture_rbg=False, rms_pilot=False):
        from unicorn import UC_HOOK_CODE
        if not messages.checks or not messages.checks[-1].accepted:
            raise ValueError("need accepted native C-MESSAGES1 parameters")
        self.dispatcher = messages.dispatcher
        self.n = n = messages.native
        self.caps = messages.caps
        self.itf = itf = n._r32(messages.message + 4)
        self.channel = n._alloc(CHANNEL_SIZE)
        self.stats, self.converter = n._alloc(0x80), n._alloc(8)
        self.bus = n._alloc(0x4000)
        n._w32(self.stats + 0x64, self.bus)
        n._w32(self.converter + 4, itf)
        # Model two operating-mode inputs to the original getters: the Annex A
        # carrier plan (mode-word bit 0x200 clear; set, 0xc418 selects the
        # Annex B plan: RX from 63, pilot 96, TX 29-48) and full rate (255 tones).
        with self._full_rate_annex_a():
            hook = n.cpu.hook_add(UC_HOOK_CODE, self._allocate, begin=BUFFER_NEW, end=BUFFER_NEW)
            try:
                n._call(CHANNEL_CTOR, self.channel, itf)
                n._call(CONFIGURE_DOWNSTREAM, self.channel)
            finally:
                n.cpu.hook_del(hook)
        # Preserve the configured 14-bit local limit; transfer the peer's
        # negotiated max and margin, rather than the uninitialized scratch
        # fields of the message-only checkpoint.
        max_bits = min(n.cpu.mem_read(self.channel + 0x50, 1)[0],
                       messages.checks[-1].parameters.max_bits)
        n.cpu.mem_write(self.channel + 0x50, bytes([max_bits]))
        if margin is None:
            margin = messages.checks[-1].parameters.target_margin
        if not 0 <= margin <= 31:
            raise ValueError("invalid G.dmt target margin")
        n.cpu.mem_write(self.channel + 0x5A, bytes([margin]))
        self.capture_rbg = capture_rbg
        self.rms_pilot = rms_pilot
        self.reply = None
        self._used = False
        self.supported = None
        self.stopped = False

    @contextmanager
    def _full_rate_annex_a(self):
        n = self.n
        annex = n._r32(self.caps + 0x220)
        flags = bytes(n.cpu.mem_read(self.caps + 0x10, 8))
        n._w32(self.caps + 0x220, annex & ~0x200)
        n.cpu.mem_write(self.caps + 0x10, pack("<II", 1, 1))
        try:
            yield
        finally:
            n._w32(self.caps + 0x220, annex)
            n.cpu.mem_write(self.caps + 0x10, flags)

    def _allocate(self, cpu, _address, _size, _user):
        self.n._return(self.n._alloc(cpu.reg_read(self.n.arm.UC_ARM_REG_R0)))

    def _rows(self):
        n = self.n
        return tuple(row[1] for row in iter_unpack("<BBhhh",
            n.cpu.mem_read(n._r32(self.channel + 0x7C), self.count * 8)))

    def _observe(self, cpu, address, _size, _user):
        if address == INITIAL_LOAD_DONE:
            self.initial_bits = self._rows()
        elif address == REPORT_CAPACITY:
            self.supported = cpu.reg_read(self.n.arm.UC_ARM_REG_R1)
        elif address == POWER_NOT_DECREASING:
            self.stagnant += 1
        else:  # clock reads are used for profiling this routine
            self.n._return(0)

    def probe(self, snr):
        """Take one snapshot; a stalled allocator must not be treated as a link."""
        if self._used:
            raise RuntimeError("one probe per firmware state")
        self._used = True
        n, r = self.n, self.channel
        old = n._r32(self.itf + 0xE4)
        n._w32(self.itf + 0xE4, self.stats)
        try:
            with self._full_rate_annex_a():
                return self._measure_capacity(snr)
        finally:
            n._w32(self.itf + 0xE4, old)

    def _measure_capacity(self, snr):
        from unicorn import UC_HOOK_CODE
        n, r = self.n, self.channel
        hooks = []
        try:
            table = n._r32(r)
            lo, hi, pilot = (n._call(n._r32(table + offset), r) for offset in (0x10, 0x14, 0x34))
            if not 0 <= lo < pilot < hi <= 255:
                raise RuntimeError("unexpected firmware carrier plan")
            self.count = hi - lo + 1
            for k in range(lo, hi + 1):
                for offset, word in error_words(k, pilot, snr.get(k)):
                    n.cpu.mem_write(self.bus + offset, pack("<H", word))
            def q4_snapshot():
                return unpack(f"<{self.count}h", n.cpu.mem_read(n._r32(r + 0x78), self.count * 2))

            q4 = None
            if self.dispatcher:
                def at_capacity(*_):
                    nonlocal q4
                    q4 = q4_snapshot()

                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, at_capacity, begin=MAX_CAPACITY, end=MAX_CAPACITY))
            else:
                n._call(SNR_CONVERTER, self.converter, r, 11)
                q4 = q4_snapshot()
            self.initial_bits = ()
            self.supported = None
            self.stopped = False
            self.stagnant = 0
            for entry in (INITIAL_LOAD_DONE, REPORT_CAPACITY, CLOCK_READ, CLOCK_DELTA, POWER_NOT_DECREASING):
                hooks.append(n.cpu.hook_add(UC_HOOK_CODE, self._observe, begin=entry, end=entry))
            try:
                if self.dispatcher:
                    from .training_medley_irq import dispatch_measurement

                    self.measurement_events = dispatch_measurement(self)
                else:
                    n._call(MAX_CAPACITY, r, instruction_limit=100_000_000)
            except RuntimeError as exc:
                if str(exc) != f"call {MAX_CAPACITY:#x} did not return":
                    raise
                self.stopped = True
            if q4 is None:
                raise RuntimeError("native MEDLEY listener never entered the bit-budget routine")
            return CapacityProbe(lo, hi, pilot, q4, self.initial_bits, self._rows(),
                                 self.supported, self.stopped, self.stagnant)
        finally:
            for hook in hooks:
                n.cpu.hook_del(hook)

    def fit(self, data_bits, coded):
        """Request a valid wire allocation, adjusting for bench trellis framing."""
        from bitloading import trellis_overhead

        total = self.supported
        if total is None or self.stopped or not 0 < data_bits <= total:
            raise RuntimeError("final allocation needs a completed Bigi budget")
        n, r = self.n, self.channel
        tone_rows = n._r32(r + 0x7C)
        address = r + BIGI_OFFSET
        saved = bytes(n.cpu.mem_read(address, CHANNEL_SIZE - BIGI_OFFSET))
        baseline = bytes(n.cpu.mem_read(tone_rows, self.count * 8))
        initial = tuple(row[1] for row in iter_unpack("<BBhhh", baseline))
        target = data_bits + (trellis_overhead(sum(b != 0 for b in initial)) if coded else 0)
        try:
            return self._fit(data_bits, coded, tone_rows, address, saved, baseline, target)
        finally:
            n.cpu.mem_write(address, saved)
            n.cpu.mem_write(tone_rows, baseline)

    def _fit(self, data_bits, coded, tone_rows, address, saved, baseline, target):
        from bitloading import trellis_overhead

        n, r = self.n, self.channel
        # Capability 21 makes the original allocator add its own trellis
        # overhead. Its input is then the net framed data budget, not gross.
        trellis_capability = self.caps + 0x10 + 21 * 16
        native_trellis = bool(n._call(0xBDA8, trellis_capability))
        if native_trellis and not coded:
            raise RuntimeError("Nokia native trellis state disagrees with the peer")
        for _ in range(8):
            if target > self.supported:
                break
            n.cpu.mem_write(address, saved)
            n.cpu.mem_write(tone_rows, baseline)
            with self._full_rate_annex_a():
                request = data_bits if native_trellis else target
                status = n._call(ALLOCATE_BITS, address, request, 31, instruction_limit=100_000_000)
                first = n._call(n._r32(n._r32(r) + 0x10), r)
                pilot = n._call(n._r32(n._r32(r) + 0x34), r)
            rows = list(iter_unpack("<BBhhh", n.cpu.mem_read(tone_rows, self.count * 8)))
            gross = sum(row[1] for row in rows)
            if status != 1 or (not native_trellis and gross != target):
                break
            loaded = sum(row[1] != 0 for row in rows)
            needed = data_bits + (trellis_overhead(loaded) if coded else 0)
            if gross == needed:
                result = self._allocation(rows, first, pilot)
                if self.capture_rbg:
                    from .training_reply import capture_reply
                    self.reply = capture_reply(self, result, pilot)
                return result
            if native_trellis:
                break
            target = needed
        raise RuntimeError("native Bigi did not fit the selected downstream bit count")

    @staticmethod
    def _allocation(rows, first, pilot):
        from bitloading import Entry, UNITY
        from psd import gsync

        result = [Entry() for _ in range(255)]
        for tone, (_, bits, gain, _, _) in enumerate(rows, first):
            if bits:
                # The firmware gain field uses signed 1/16 dB.
                q9 = round(UNITY * 10 ** (gain / 320))
                result[tone - 1] = Entry(bits, q9)
        result[pilot - 1] = Entry(0, round(gsync(result) * UNITY))
        return tuple(result)

    @staticmethod
    def boot_fit(device, data_bits, coded):
        from bitloading import trellis_overhead
        from .training_reply import R_BIGI_BUILD, decode_reply

        boot = device.boot_medley
        if not boot.tone_rows or len(boot.tone_rows) != 218 * 8:
            raise RuntimeError("booted receiver has no matching downstream allocation")
        rows = list(iter_unpack("<BBhhh", boot.tone_rows))
        loaded = sum(bool(row[1]) for row in rows)
        gross = sum(row[1] for row in rows)
        if gross != data_bits + (trellis_overhead(loaded) if coded else 0):
            raise RuntimeError("booted allocation disagrees with negotiated bit budget")
        reference = BigiProbe._allocation(rows, 38, 64)
        boot.reply = decode_reply(boot.bits_gains, reference, 64, boot.original_gain)
        fields = device.burst_fields()
        device.queue(R_BIGI_BUILD, boot.reply_words(fields, R_BIGI_BUILD), fields, 512)
        return reference


class NativeCapacity:
    """Validate the native gross budget before the external framing step."""

    def __init__(self, messages, *, capture_rbg=False, rms_pilot=False):
        self.messages = messages
        self.capture_rbg = capture_rbg
        self.rms_pilot = rms_pilot
        self.results = {}
        self.probes = {}

    def __call__(self, snr, margin, coded):
        from bitloading import trellis_overhead
        if margin not in self.results:
            self.probes[margin] = BigiProbe(self.messages, margin, capture_rbg=self.capture_rbg,
                                            rms_pilot=self.rms_pilot)
            self.results[margin] = self.probes[margin].probe(snr)
        result = self.results[margin]
        bits = result.supported_bits
        loaded = sum(b != 0 for b in result.budget_bits)
        if result.exhausted or bits is None or bits != sum(result.budget_bits):
            raise RuntimeError("native Bigi did not return a consistent downstream bit budget")
        return bits, loaded, max(0, bits - (trellis_overhead(loaded) if coded else 0))

    def fit(self, data_bits, margin, coded):
        return self.probes[margin].fit(data_bits, coded)

    def wire_reply(self, margin):
        """Return the FIFO payload including its firmware-generated CRC."""
        reply = self.probes[margin].reply
        if reply is None or not reply.data_tones_match:
            raise RuntimeError("native R-B&G did not match the selected data allocation")
        return reply.wire, reply.table

def error_words(k, pilot, db):
    """Pack normalized FEQ error for one measured tone."""
    if k == pilot or db is None:
        error = 0
    elif not isfinite(db):
        raise ValueError(f"invalid SNR for carrier {k}")
    else:
        error = max(1, round(ERROR_REFERENCE * 10**(-max(0, min(db, 120)) / 10)))
    return ((0x2006 + 8*k, error >> 24), (0x2800 + 4*k, (error >> 8) & 0xffff),
            (0x2802 + 4*k, (error & 0xff) << 8))
