"""FDM Annex A training peripherals for a single reset-booted 2230 CPU."""
from struct import unpack

from gdmt_training import Detector, R_BINS, SEGUE

from .training_final import NativeFinalMessages
from .training_sachem import TrainingSachem
from .training_showtime import Supervisor
from .training_tx import immediate


class Acquisition:
    """Model the sequencer's C-REVERB indication from coherent PCM windows."""

    def __init__(self, receiver):
        self.receiver = receiver
        self.detector = Detector("c-reverb")
        self.periods = 0
        self.observe_reverb = receiver.accumulate_power
        self.observe_analysis = receiver.analysis

    def push(self, samples):
        self.periods += 1
        window = 1 << (self.receiver.modem.dsp.word(0xe00) & 15)
        accepted = self.detector.push(samples) and self.periods % window == 0
        self.receiver.reverb(samples, accepted)
        return accepted


class BootPilot:
    """Keep the startup CPU running through training and showtime."""

    def __init__(self, handshake, rms_pilot, indicators, period):
        self.handshake = handshake
        self.boot_receiver = receiver = handshake[0].negotiation.receiver
        self.acquisition = Acquisition(receiver)
        self.native_indicators = indicators
        self.statistics_period_ms = period
        self.rms_pilot = rms_pilot
        self.elapsed = self.samples_seen = 0
        self.deadline = self.detected_at = None
        self.dispatched = []
        self.rate1_replies = []
        self.rate_ra_replies = []
        self.rate2_replies = []
        self.final_messages = NativeFinalMessages(None)
        self.sachem = TrainingSachem(self)
        self.supervisor = Supervisor(None, boot_pilot=self)

    def push(self, samples):
        self.samples_seen += len(samples)
        receiver = self.boot_receiver
        if receiver.pilot(samples) and self.detected_at is None:
            self.detected_at = self.samples_seen
        return receiver.monitor_at is not None

    def advance_quiet(self):
        receiver = self.boot_receiver
        receiver.quiet_periods += 1
        if not receiver.advance_grid() or not receiver.quiet_complete():
            return False
        receiver.interface = receiver.pointer(receiver.timer_owner + 4)
        receiver.state_address = receiver.pointer(receiver.interface + 8) + 0x301
        receiver.statistics_address = receiver.pointer(receiver.interface + 0x80)
        receiver.controller = receiver.pointer(receiver.interface + 0x40)
        return True


class BootMapper:
    """Read the initial upstream DMT mapper once the guest releases quiet."""

    def __init__(self, modem):
        from .training_reverb import boot_reverb

        self.startup = unpack("<73H", modem.dsp.memory[0x3c00:0x3c92])
        self.samples = boot_reverb(modem.dsp)
        self.pru = bytes(modem.cpu.mem_read(0x7d180 + 514, 63))
        if set(self.pru) != {0, 1} or immediate(self.startup[61]) != SEGUE:
            raise RuntimeError("unsupported booted Annex A training program")
        self.bins = R_BINS
