"""Annex A upstream symbol sequencer for the 2230 training peripheral."""
from functools import lru_cache

from dmt import N, synthesize, with_prefix
from gdmt_messages import R_MSG_CARRIERS, half_db
from gdmt_training import DOWN_PSD, DOWN_TONE_POWER, SEGUE, SILENCE

from .training_reverb import decode_map

# Fixed Annex A counters in the peripheral model. R-ECT is quiet for FDM.
STARTUP = ((0, "R-REVERB1"), (4096, "R-QUIET3"), (6144, "R-ECT"),
           (6656, "R-REVERB2"), (7680, "R-SEGUE1"))


def immediate(word):
    """Inferred low-byte count in the 2230 training and runtime programs."""
    if word >> 8 != 0xC9 or not word & 255:
        raise RuntimeError(f"unexpected SACHEM sequencer count {word:#06x}")
    return word & 255


@lru_cache(maxsize=256)
def dual_bank(word):
    """One FIFO byte per carrier bank, quadrature bit first."""
    bins = {}
    for base in R_MSG_CARRIERS:
        for k in range(base, base + 4):
            bins[k] = complex(1 - (word & 2), 1 - 2 * (word & 1))
            word >>= 2
    return with_prefix(synthesize(bins, 1 / 64))


def medley(mapping):
    """Continue the firmware's 63-bit PRU across 64-bit DMT symbols."""
    bits = mapping.pru * 2
    for i in range(63):
        bins = {k: complex(1 - 2 * bits[i + 2 * k], 1 - 2 * bits[i + 2 * k + 1])
                for k in mapping.bins}
        yield with_prefix(synthesize(bins, 1 / 64))


class Transmitter:
    def __init__(self, device, remote):
        self.device = device
        self.remote = remote
        self.pilot = device.pilot
        if self.pilot.boot_receiver:
            self.schedule = STARTUP + ((STARTUP[-1][0] + SEGUE, None),)
        else:
            self.exchange = self.pilot.exchange
            self.map = self.pilot.reverb
            self.schedule = STARTUP + ((STARTUP[-1][0] + immediate(self.map.startup[61]), None),)
            self.program(self.map.samples)
        self.stages = []

    def program(self, samples):
        self.reverb = with_prefix(samples)
        self.segue = tuple(-x for x in self.reverb)

    def emit(self, samples, label=None):
        yield samples, label
        self.device.tick(samples is self.segue)

    def repeat(self, samples, count, label=None):
        for i in range(count):
            yield from self.emit(samples, label if not i else None)

    def wait(self, ready, label, awaited, guard):
        r = self.remote
        count = 0
        while not ready():
            if r.final or r.fail:
                if r.fail:
                    r.reset(r.fail)
                return False
            if count >= 4000:
                r.reset(f"{label} timed out before {awaited}")
                return False
            yield from self.emit(self.reverb, label if not count else None)
            count += 1
        if guard is None:
            guard = self.device.rx.adaptive_delay
        yield from self.repeat(self.reverb, guard, label if not count else None)
        return True

    def burst(self, prefix, labels, faults):
        dev = self.device
        index = 0
        if not dev.remaining:
            raise RuntimeError("no firmware FIFO word for SACHEM burst")
        if dev.lead != self.segue_count:
            raise RuntimeError("Nokia timer disagrees with TX program SEGUE count")
        yield from self.repeat(self.segue, dev.lead, prefix)
        while dev.remaining:
            if dev.period == 16 and index >= self.serial_bits:
                raise RuntimeError("SACHEM serial burst overrun")
            word = dev.word
            fault = faults.get(index) in self.remote.profile.faults
            if dev.period == 16:
                bit = (word >> (16 - dev.remaining)) & 1
                samples = self.segue if bit ^ fault else self.reverb
            else:
                samples = dual_bank(word ^ (0x0202 if fault else 0))
            yield from self.emit(samples, labels.get(index))
            index += 1
        if dev.period == 16 and index != self.serial_bits:
            raise RuntimeError("SACHEM serial burst underrun")

    def training(self):
        r = self.remote
        first = True
        while r.start is None or r.tx_time // N < r.start:
            yield SILENCE, "R-QUIET2" if first else None
            first = False
        if self.pilot.boot_receiver:
            from .training_boot import BootMapper
            self.map = self.pilot.reverb = BootMapper(self.pilot.boot_receiver.modem)
            self.program(self.map.samples)
        startup_samples = self.map.samples
        for (start, name), (end, _) in zip(self.schedule, self.schedule[1:]):
            samples = startup_samples
            if name == "R-QUIET3" or (name == "R-ECT" and not r.canceller):
                samples = SILENCE
            elif name == "R-SEGUE1":
                samples = tuple(-x for x in samples)
            for i in range(end - start):
                yield samples, name if not i else None
        r.cp_tx = True

    def pending(self):
        if self.pilot.boot_receiver:
            return bool(self.pilot.boot_receiver.modem.dsp.tx_fifo)
        return self.exchange.pending is not None

    def run(self):
        r, dev = self.remote, self.device
        yield from self.training()

        if not (yield from self.wait(self.pending, "R-REVERB3", "C-CRC2", 20)):
            return
        # Program uploaded by 0x31650 into the emulated sequencer port.
        base = 0x3c00 if self.pilot.boot_receiver else 0x1000
        self.exchange_program = tuple(dev.read(base + 2 * i) for i in range(93))
        self.segue_count = immediate(self.exchange_program[12])
        self.serial_bits = 8 * immediate(self.exchange_program[40])
        if self.pilot.boot_receiver:
            from .training_reply import decode_rate1
            boot = self.pilot.boot_receiver
            dev.queue(0x2DDB4, boot.rate1_words(), dev.burst_fields(), 29)
            self.pilot.rate1_replies.append(decode_rate1(boot.rate1, boot.first_payload))
        else:
            r.rate1_reply()
        r.local_msg1 = self.pilot.rate1_replies[-1][1]
        yield from self.burst("R-SEGUE2", {0: "R-RATES1", 384: "R-CRC1", 400: "R-MSG1", 448: "R-CRC2"},
                              {32: "R-RATES1", 400: "R-MSG1"})

        period = tuple(medley(self.map))
        for i in range(16384):
            yield from self.emit(period[i % len(period)], "R-MEDLEY" if not i else None)
        boot = dev.boot_medley
        if boot:
            from .training_reverb import boot_reverb
            self.program(boot_reverb(boot.modem.dsp, active=self.pilot.final_messages.plan))
        elif len(self.map.uploads) != 2 or not self.pending():
            raise RuntimeError("missing MEDLEY mapper upload or measurement callback")
        else:
            bins = decode_map(self.map.uploads[-1], len(self.map.schedule))
            self.program(synthesize(bins, 1 / 64))
        # The sequencer IRQ advances the guest state. Only a completed
        # R-B&G retires the subscription without changing the state.
        steps = {1: self.adaptive, 2: self.second, 3: self.bits_gains}
        while dev.read(0x16A) & 1:
            stage = boot.tx_stage if boot else self.pilot.supervisor.tx_state
            if stage not in steps or stage in self.stages:
                raise RuntimeError(f"unexpected Nokia TX stage {stage}")
            self.stages.append(stage)
            yield from steps[stage]()
            if r.final:
                return
        if self.stages != [1, 2, 3]:
            raise RuntimeError("Nokia TX sequencer stopped before R-B&G")
        if not (yield from self.wait(lambda: dev.read(0x16A) & 4, "R-REVERB6", "C-SEGUE3", 0)):
            return
        yield from self.repeat(self.segue, self.segue_count, "R-SEGUE5")

    def adaptive(self):
        r = self.remote
        yield from self.repeat(self.reverb, 128, "R-REVERB4")
        if self.device.boot_medley:
            from .training_reply import boot_rate
            reply, _ = boot_rate(self.device, True)
            self.pilot.rate_ra_replies.append(reply)
            r.rates.update(down_attenuation=reply[1]["attenuation"] / 2)
        else:
            margin = r.c_msg1["margin"]
            _, _, data = r.loading(margin)
            option = r.rate_selector("first", 8 * (max(0, data) // 8))
            attenuation = (20.3 - 2 * r.c_msg1["n_pcb"]
                           - r.rx_dbm(r.power_down, DOWN_PSD, DOWN_TONE_POWER))
            r.rates.update(down_attenuation=attenuation)
            r.rate_ra_reply(margin, option, half_db(attenuation, 7))
        yield from self.burst("R-SEGUE3", {0: "R-MSG-RA", 10: "R-CRC-RA1", 12: "R-RATES-RA", 13: "R-CRC-RA2"},
                              {0: "R-MSG-RA", 12: "R-RATES-RA"})

    def second(self):
        r = self.remote
        boot = self.device.boot_medley
        ready = (lambda: r.c_ra is not None) if boot else self.pending
        if not (yield from self.wait(ready, "R-REVERB-RA", "C-CRC-RA2", None)):
            return
        if boot:
            from .training_reply import boot_rate
            reply, option = boot_rate(self.device, False)
            self.pilot.rate2_replies.append(reply)
            report = reply[1]
        else:
            margin = r.c_msg_ra["margin"]
            _, _, data = r.loading(margin)
            option = r.rate_selector("adaptive", data)
            _, report = r.rate2_reply(margin, option, half_db(r.rates["down_attenuation"], 7))
        r.rates.update(down_bmax=report["bmax"], down_margin=report["margin"])
        yield from self.burst("R-SEGUE-RA", {0: "R-MSG2", 4: "R-CRC3", 6: "R-RATES2", 7: "R-CRC4"},
                              {0: "R-MSG2", 6: "R-RATES2"})
        if not option:
            r.reset("no downstream option in C-RATES-RA can be implemented")
            return
        r.down_option = option

    def bits_gains(self):
        r = self.remote
        option = r.down_option
        margin = r.c_msg_ra["margin"]
        boot = self.device.boot_medley
        ready = (lambda: boot.bits_gains) if boot else self.pending
        if not (yield from self.wait(ready, "R-REVERB5", "C-CRC5", 64)):
            return
        r.rates.update(framing=r.mode, trellis=r.coded)
        bits = r.c_rates_ra[option - 1].bits("down", r.mode)
        if not boot:
            self.pilot.supervisor.feq.seed(r.eq.inverse)
        if boot:
            from .training_bigi import BigiProbe
            BigiProbe.boot_fit(self.device, bits, r.coded)
            if not boot.reply.data_tones_match:
                raise RuntimeError("booted R-B&G differs from the ARM allocation")
            r.down_table = boot.reply.table
        else:
            r.down_table = r.down_allocate(bits, margin, r.coded)
            _, r.down_table = r.down_reply(margin)
        yield from self.burst("R-SEGUE4", {0: "R-B&G", 510: "R-CRC5"}, {0: "R-B&G"})
