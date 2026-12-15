"""Capture unmodified Nokia R-B&G and R-CRC5 before scheduler dispatch."""
from dataclasses import dataclass
from math import sqrt

from bitloading import decode
from gdmt_messages import bytes_to_bits, check_crc

from .training_medley import NativeMedley

R_BIGI_CTOR, R_BIGI_BUILD = 0x15EB0, 0x2DC80
SCHEDULER_SEND, BUILD_RETURN = 0x2DD7A, 0x2DD8A


@dataclass(frozen=True)
class ReplyCapture:
    wire: bytes
    table: tuple
    pilot_gain: int
    rms_gain: int
    data_tones_match: bool


def capture_reply(probe, reference, pilot):
    from unicorn import UC_HOOK_CODE

    n, itf = probe.n, probe.itf
    slots = tuple((itf + off, n._r32(itf + off)) for off in (0x68, 0x70))
    captured = False

    def stop_at_scheduler(cpu, _address, _size, _user):
        nonlocal captured
        captured = True
        cpu.reg_write(n.arm.UC_ARM_REG_PC, BUILD_RETURN | 1)

    hook = n.cpu.hook_add(UC_HOOK_CODE, stop_at_scheduler, begin=SCHEDULER_SEND, end=SCHEDULER_SEND)
    try:
        for address, _ in slots:
            n._w32(address, probe.channel)
        with probe._full_rate_annex_a():
            reply = n._call(R_BIGI_CTOR, 0, itf)
            n._call(R_BIGI_BUILD, reply)
        if not captured:
            raise RuntimeError("no native R-B&G scheduler dispatch")
        words = bytes(n.cpu.mem_read(reply + 0x14, 1024))
        if words[::2] != words[1::2]:
            raise RuntimeError("R-B&G firmware banks differ")
        wire = bytes(NativeMedley._pair_swap(b) for b in words[::2])
        check_crc(bytes_to_bits(wire), "native R-CRC5")
        table = decode("r", wire[:-2])
        gains = [e.gain for e in table if e.bits]
        return ReplyCapture(wire, table, table[pilot-1].gain,
                            round(sqrt(sum(g*g for g in gains) / len(gains))),
                            all(a == b for k, (a, b) in enumerate(zip(table, reference), 1) if k != pilot))
    finally:
        n.cpu.hook_del(hook)
        for address, original in slots:
            n._w32(address, original)
