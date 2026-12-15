"""G.dmt Annex A handoff with the Nokia firmware's native C-PILOT1 decision.

Only the first training gate is native here. The bench supplies sampled
SACHEM logger values, neutral AGC calibration and a checkpoint object graph.
After the firmware requests the next monitor window, the existing software
ATU-R runs the rest of G.dmt. This is not a full firmware boot or training run.
"""
from __future__ import annotations

from argparse import ArgumentParser
from collections import deque
from math import log10
from pathlib import Path
from struct import pack, unpack

from gdmt_training import N, PILOT_BIN, coefficient, reference
from .ghs import late_slot1, pcm_transaction

TRAINING_CONSTRUCTOR = 0x30C5C
START_DETECTION = 0x2074C
READ_LOGGER = 0x12C20
PILOT_DECISION = 0x20A08
PILOT_NOTIFICATION = 0x31154
LINE_POWER = 0x134F4
PILOT_INDEX_GETTER = 0x5E000  # bench vtable getter for the negotiated Annex A plan
CANCEL_TIMEOUT = 0x198A4
SUBSCRIBE_EVENT = 0x11914
INSTALL_TRANSPARENT_DEMAP = 0xD2F4
MONITOR_BUS = 0x10000000
ADC_SCALE = 32768
WINDOW = 32  # firmware requests 2**5 in its pilot logger
PILOT_COHERENCE = 0x20930   # float literal used by native dispatch
PILOT_MIN_POWER = 0x20934


def _float_word(value):
    return unpack("<I", pack("<f", value))[0]


class NativePilot:
    """Adapt the SACHEM monitor result, never its decision, from received PCM."""

    def __init__(self, native):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE

        self.native = native
        self.windows = deque(maxlen=WINDOW)
        self.refs = reference(PILOT_BIN)
        self.detected_at = None
        self.samples_seen = 0
        self.monitor_writes = []
        self.requests = []
        self.logger_reads = []
        self.carrier = None
        vm = native.cpu
        alloc, w32 = native._alloc, native._w32
        self.detector, itf, self.monitor, channel, vtable, self.output = (
            alloc(n) for n in (0x90, 0x140, 0xB0, 0x10, 0x40, 4)
        )
        vm.mem_map(MONITOR_BUS, 0x4000)
        for address, value in (
            (self.detector + 4, itf),
            (itf + 0x68, channel),
            (channel, vtable),
            (vtable + 0x34, PILOT_INDEX_GETTER | 1),
            (itf + 0xE4, self.monitor),
            (self.monitor + 0x54, MONITOR_BUS),
            (self.monitor + 0x64, MONITOR_BUS),
        ):
            w32(address, value)
        self.training = native._call(TRAINING_CONSTRUCTOR, 0, itf)
        for address in (LINE_POWER, PILOT_INDEX_GETTER, CANCEL_TIMEOUT,
                        SUBSCRIBE_EVENT, INSTALL_TRANSPARENT_DEMAP):
            vm.hook_add(UC_HOOK_CODE, self._service, begin=address, end=address)
        vm.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=MONITOR_BUS, end=MONITOR_BUS + 0xFFF)
        vm.hook_add(UC_HOOK_MEM_READ, self._read, begin=MONITOR_BUS+0x2000,
                    end=MONITOR_BUS+0x2FFF)
        native._call(START_DETECTION, self.detector, 1, self.training + 8)
        if native._r32(self.detector + 0x70) != 5:
            raise RuntimeError("unexpected firmware pilot window")
        self.arm_writes = tuple(self.monitor_writes)
        self.monitor_writes.clear()
        self.requests.clear()
        self.coherence, self.min_power = unpack("<II", vm.mem_read(PILOT_COHERENCE, 8))

    def _service(self, cpu, address, _size, _user):
        native, arm = self.native, self.native.arm
        if address == PILOT_INDEX_GETTER:
            native._return(PILOT_BIN)
        elif address == LINE_POWER:
            # No physical AGC curve: normalized PCM power in dBFS at unity.
            word = cpu.reg_read(arm.UC_ARM_REG_R1)
            power = unpack("<f", pack("<I", word))[0] / ADC_SCALE**2
            native._return(_float_word(10 * log10(power) if power > 0 else -1000))
        else:
            names = {CANCEL_TIMEOUT: "cancel pilot timeout",
                     SUBSCRIBE_EVENT: "subscribe training monitor",
                     INSTALL_TRANSPARENT_DEMAP: "install transparent demapper"}
            args = tuple(cpu.reg_read(r) for r in (arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2))
            self.requests.append((names[address], args))
            native._return()

    def _write(self, _cpu, _kind, address, size, value, _user):
        if size != 2 or address != MONITOR_BUS:
            raise RuntimeError(f"unexpected training monitor write at {address:#x}")
        self.monitor_writes.append(value)

    def _read(self, _cpu, _kind, address, size, _value, _user):
        if size != 2:
            raise RuntimeError("expected a 16-bit logger read")
        self.logger_reads.append(address - MONITOR_BUS)

    def _load_logger(self, coherent, power):
        """Publish signed 24-bit sums, 40-bit power and zero status at the DSP aperture."""
        i, q = (min(0x7FFFFF, max(-0x800000, round(x))) & 0xFFFFFF
                for x in (coherent.real, coherent.imag))
        power = min((1 << 40) - 1, round(power))
        write = self.native.cpu.mem_write
        write(MONITOR_BUS + 0x2000 + 8 * PILOT_BIN, pack(
            "<4H", (i >> 16) | ((q >> 16) << 8), i & 0xFFFF, q & 0xFFFF, power >> 24,
        ))
        write(MONITOR_BUS + 0x2800 + 4 * PILOT_BIN, pack(
            "<2H", (power >> 8) & 0xFFFF, (power & 0xFF) << 8,
        ))
        self.logger_reads.clear()
        self.native._call(READ_LOGGER, self.detector + 8, self.monitor, PILOT_BIN)

    def push(self, samples):
        if len(samples) != N:
            raise ValueError(f"expected one {N}-sample DMT block")
        self.samples_seen += N
        self.windows.append(coefficient(samples, self.refs) * ADC_SCALE)
        if len(self.windows) < WINDOW:
            return False
        coherent = sum(self.windows)
        power = sum(abs(z)**2 for z in self.windows) / WINDOW
        self._load_logger(coherent, power)
        detected = self.native._call(
            PILOT_DECISION, self.detector, self.output, self.coherence, self.min_power,
        )
        if not detected:
            return False
        self.carrier = self.native._r32(self.output)
        self.native._call(PILOT_NOTIFICATION, self.training, detected, self.carrier, WINDOW)
        if not self.monitor_writes:
            raise RuntimeError("firmware detected pilot but never armed the training monitor")
        self.detected_at = self.samples_seen
        return True


def run(image, *, gain=-0.7, reverse_gain=0.8, noise=0.002, delay=387, reverse_delay=511,
        **options):
    """Run a complete bench link, replacing G.hs and the first pilot decision."""
    import gdmt_init

    handshake = pcm_transaction(image, gain=gain, reverse_gain=reverse_gain,
                                noise=noise, delay_samples=delay, reverse_delay=reverse_delay)
    detector = NativePilot(handshake[0].negotiation.native)
    result = gdmt_init.run(delay_samples=delay, reverse_delay=reverse_delay,
                           gain=gain, reverse_gain=reverse_gain, noise=noise, ghs=handshake,
                           remote_pilot_factory=lambda: detector, max_restarts=0, **options)
    return result, detector


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path, help="Gx1x2230 ZIMG (R02-R04)")
    args = parser.parse_args()
    result, pilot = run(late_slot1(args.rom.read_bytes()))
    print(f"Nokia native C-PILOT1: bin {pilot.carrier} after {pilot.detected_at} samples")
    print(f"Native monitor writes: {[hex(word) for word in pilot.monitor_writes]}")
    print(f"Hybrid bench (software after pilot): {result.central} / {result.remote}; {result.rates}")


if __name__ == "__main__":
    main()
