"""Symbol-clocked SACHEM training peripherals for the 2230 Annex A path."""
from gdmt_training import SEGUE
from .training_timer import expire_rate1_timer
from .training_medley_irq import arm_logger, start_measurement


class TrainingSachem:
    """Consume one completed TX symbol per tick, independently of trace labels."""

    def __init__(self, pilot):
        self.pilot = pilot
        self.irq = None if pilot.boot_receiver else pilot.exchange.irq
        self.symbols = 0
        self.drains = []
        self.completions = []
        self.remaining = 0
        self.compare = None
        self.rx_run = self.tx_run = 0
        self.tx_complete = None
        self.logger_started = self.logger_stopped = None
        self.online = False
        self.boot_medley = None
        self.measurement_symbols = 0

    def transmit(self, remote):
        from .training_tx import Transmitter
        from .training_rx import Receiver
        self.rx = Receiver(self)
        self.tx = Transmitter(self, remote)
        self.schedule = self.tx.schedule
        yield from self.tx.run()

    def read(self, offset):
        if self.pilot.boot_receiver:
            return self.pilot.boot_receiver.modem.dsp.word(offset)
        return self.irq.rd(offset)

    def burst_fields(self):
        """TX DSTU low count, high count and schedule limit from 0xe894."""
        return tuple(self.read(offset) & 0xff for offset in (0x21a, 0x21c, 0x216))

    def queue(self, builder, fifo, fields, words):
        if self.remaining or self.compare is not None:
            raise RuntimeError("overlapping SACHEM training bursts")
        self.start = self.symbols
        self.label = {0x2DDB4: "R-RATES1 sent", 0x2E1F4: "R-RATES-RA sent",
                      0x2E030: "R-RATES2 sent", 0x2DC80: "R-B&G sent"}[builder]
        # First burst is serial. Later words carry two banks of one byte.
        self.fifo = fifo
        self.word = next(fifo)
        self.period = self.remaining = 16 if builder == 0x2DDB4 else 1
        # 0x1a318 splits the burst compare at bit 7. All four builders
        # include the initial reversal interval in this count.
        low, high, limit = fields
        self.compare = (high << 7) | low
        self.lead = self.compare - words * self.period
        if low >= 128 or not 0 < self.lead < 256 or self.compare >= limit * 128:
            raise RuntimeError("invalid Nokia burst timer programming")
        self.payload_start = self.start + self.lead

    @property
    def measurement_length(self):
        return self.boot_medley.medley_count if self.boot_medley else None

    @property
    def logging(self):
        if self.boot_medley:
            return self.boot_medley.medley_start is not None and self.boot_medley.medley_end is None
        if self.pilot.boot_receiver:
            return False
        return self.pilot.exchange.arm_symbol is not None and bool(self.irq.rd(0x600) & 8)

    def measurement_ready(self, snr, margin, coded):
        # Dispatch on logger completion. Later rate selection uses the
        # cached result rather than starting an interrupt from the TX loop.
        if not self.logging:
            raise RuntimeError("SACHEM measurement without an armed logger")
        if self.boot_medley:
            self.measurement_symbols = self.boot_medley.medley_count
            self.boot_medley.modem.medley_complete(snr)
            self.boot_medley.medley_end = self.boot_medley.modem.ticks
        else:
            self.pilot.bigi(snr, margin, coded)
        self.logger_stopped = self.symbols
        if self.logging:
            raise RuntimeError("SACHEM measurement interrupt did not stop the logger")

    def rx_score(self, score):
        """Count consecutive phase reversals only while the RX IRQ is armed."""
        if not self.read(0x162) & 4 or score >= -0.5:
            self.rx_run = 0
            return
        self.rx_run += 1
        if self.rx_run == SEGUE:
            self.pilot.supervisor.segue()

    @property
    def line_reset(self):
        link = self.boot_medley.modem.host_link if self.boot_medley else None
        return link is not None and not link.arm_running

    def tick(self, segue):
        if self.online:
            if self.boot_medley:
                self.boot_medley.advance_samples(544)
            return
        self.symbols += 1
        pilot = self.pilot
        pilot.elapsed += 1
        if self.boot_medley:
            if self.tx_complete is None:
                self.boot_medley.medley_tick()
            else:
                self.boot_medley.runtime_tick()
                if self.boot_medley.showtime_at is not None:
                    if pilot.native_indicators:
                        pilot.supervisor.statistics.start()
                        self.boot_medley.modem.drain_eoc()
                    pilot.dispatched.append("SHOWTIME")
                    self.online = True
                return
        if self.remaining:
            self._clock_fifo(segue)
            return
        if pilot.deadline is not None:
            if pilot.elapsed == pilot.deadline:
                if self.tx_complete is None:
                    arm_logger(pilot.exchange)
                    self.logger_started = self.symbols
                    pilot.exchange.arm_symbol = self.symbols - self.drained
                else:
                    pilot.supervisor.finish()
                    self.online = True
            return
        if not segue or not self.read(0x16A) & 4:
            self.tx_run = 0
            return
        self.tx_run += 1
        if self.tx_run == SEGUE:
            if self.boot_medley:
                self.boot_medley.segue_complete(0x168)
            else:
                pilot.supervisor.tx_done()
            self.tx_complete = self.symbols

    def _clock_fifo(self, segue):
        if self.symbols <= self.payload_start:
            if not segue:
                raise RuntimeError("missing SACHEM burst SEGUE")
            return
        self.remaining -= 1
        if not self.remaining:
            try:
                self.word = next(self.fifo)
            except StopIteration:
                self.fifo = None
            else:
                self.remaining = self.period
        elapsed = self.symbols - self.start
        if self.remaining:
            if elapsed >= self.compare:
                raise RuntimeError("Nokia timer expired with a busy FIFO")
            return
        if elapsed != self.compare:
            raise RuntimeError("Nokia FIFO drained before timer compare")
        self.drained = self.symbols
        self.drains.append((self.label, self.symbols - self.payload_start))
        self.completions.append(elapsed)
        if self.period == 16:
            self._compare()
        else:
            self.compare = None
            if not self.boot_medley:
                self.pilot.supervisor.transmitted(self.label)

    def _compare(self):
        if self.pilot.boot_receiver and self.pilot.boot_receiver.rate1:
            self.boot_medley = self.pilot.boot_receiver
            self.compare = None
            return
        exchange = self.pilot.exchange
        self.pilot.messages.rate1_expiry = expire_rate1_timer(exchange, exchange.itf, self.compare)
        self.compare = None
        start_measurement(exchange)
