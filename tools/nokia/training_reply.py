"""Capture unmodified Nokia G.dmt training replies before scheduler dispatch."""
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


def capture_rate2(probe, option, required_bits, attenuation):
    """Compose native R-MSG2/R-RATES2 with the checkpoint's selected rate.

    The receive-channel slot normally holds the measured loop attenuation.
    This checkpoint supplies it from the simulated line rather than faking
    the missing hardware measurement path.
    """
    from struct import pack
    from unicorn import UC_HOOK_CODE
    from gdmt_messages import R_MSG2, parse_pattern, value_of

    n, itf, channel = probe.n, probe.itf, probe.channel
    channel_slot = itf + 0x70
    original = n._r32(channel_slot)
    saved = bytes(n.cpu.mem_read(channel + 0x48, 0x10))
    queued = False

    def stop_at_scheduler(cpu, _address, _size, _user):
        nonlocal queued
        queued = True
        cpu.reg_write(n.arm.UC_ARM_REG_PC, 0x2E0F3)

    hook = n.cpu.hook_add(UC_HOOK_CODE, stop_at_scheduler, begin=0x2E0E2, end=0x2E0E2)
    try:
        n._w32(channel_slot, channel)
        for off, value in ((0x48, option - 1 if option else 5), (0x54, required_bits), (0x56, attenuation)):
            n.cpu.mem_write(channel + off, pack("<H", value))
        with probe._full_rate_annex_a():
            reply = n._call(0x160BC, 0, itf)
            n._call(0x2E030, reply)
        if not queued:
            raise RuntimeError("no native R-MSG2/R-RATES2 scheduler dispatch")
        banks = bytes(n.cpu.mem_read(reply + 0x14, 18))
        if banks[::2] != banks[1::2]:
            raise RuntimeError("native R-MSG2/R-RATES2 banks differ")
        wire = bytes(NativeMedley._pair_swap(b) for b in banks[::2])
        bits = bytes_to_bits(wire)
        header = R_MSG2.decode(check_crc(bits[:48], "native R-CRC3"), "R-MSG2")
        selected = parse_pattern(value_of(check_crc(bits[48:], "native R-CRC4")))
        if selected != option or header["attenuation"] != attenuation:
            raise RuntimeError("native R-MSG2/R-RATES2 disagrees with the checkpoint selection")
        return wire, header
    finally:
        n.cpu.hook_del(hook)
        n._w32(channel_slot, original)
        n.cpu.mem_write(channel + 0x48, saved)


def capture_rate_ra(probe, option, attenuation):
    """Capture the 15 native carrier bytes before timer/queue dispatch.

    Bigi already populated the receive channel's budget, tone count and
    margin from the native measurement path. The bench provides loop
    attenuation. The earlier selector's no-match maps to the RA-specific
    NO_SELECTION (index four), not the final exchange's FAIL (index five).
    """
    from struct import pack
    from unicorn import UC_HOOK_CODE
    from gdmt_messages import R_MSG_RA, parse_pattern, value_of

    if option not in (None, 1, 2, 3, 4):
        raise ValueError("invalid native first rate option")
    n, itf, channel = probe.n, probe.itf, probe.channel
    slot = itf + 0x70
    original = n._r32(slot)
    saved = bytes(n.cpu.mem_read(channel + 0x48, 0x10))
    queued = False

    def stop_at_scheduler(cpu, _address, _size, _user):
        nonlocal queued
        queued = True
        cpu.reg_write(n.arm.UC_ARM_REG_PC, 0x2E317)

    hook = n.cpu.hook_add(UC_HOOK_CODE, stop_at_scheduler, begin=0x2E2EE, end=0x2E2EE)
    try:
        n._w32(slot, channel)
        n.cpu.mem_write(channel + 0x48, pack("<H", option - 1 if option else 4))
        n.cpu.mem_write(channel + 0x56, pack("<H", attenuation))
        with probe._full_rate_annex_a():
            reply = n._call(0x15F38, 0, itf)
            n._call(0x2E4B8, channel)  # original pre-builder coding-gain calculation
            n._call(0x2E1F4, reply)
        if not queued:
            raise RuntimeError("no native R-MSG-RA/R-RATES-RA scheduler dispatch")
        banks = bytes(n.cpu.mem_read(reply + 0x14, 30))
        if banks[::2] != banks[1::2]:
            raise RuntimeError("native R-MSG-RA/R-RATES-RA banks differ")
        wire = bytes(NativeMedley._pair_swap(b) for b in banks[::2])
        bits = bytes_to_bits(wire)
        header = R_MSG_RA.decode(check_crc(bits[:96], "native R-CRC-RA1"), "R-MSG-RA")
        selected = parse_pattern(value_of(check_crc(bits[96:], "native R-CRC-RA2")), allow_none=True)
        if selected != (option if option is not None else "none") or header["attenuation"] != attenuation:
            raise RuntimeError("native R-MSG-RA/R-RATES-RA disagrees with the checkpoint selection")
        return wire, header
    finally:
        n.cpu.hook_del(hook)
        n._w32(slot, original)
        n.cpu.mem_write(channel + 0x48, saved)


def capture_rate1(messages, *, timer_irq=False):
    """Run the original builder and drain its transmit FIFO one word at a time."""
    from struct import pack
    from unicorn import UC_HOOK_MEM_WRITE
    from gdmt_messages import PREFIX, R_MSG1, decode_c_rates, encode_r_rates1

    if not messages.checks or not messages.checks[-1].accepted:
        raise RuntimeError("native R-RATES1 requires accepted C-MESSAGES1")
    n = messages.native
    itf = n._r32(messages.message + 4)
    # Keep the original isolated checkpoint for comparisons; the shared
    # path reuses the container which the C-MSG1 parser already updated.
    cap_slot, fifo_slot, timer_slot = itf + 8, itf + 0xEC, itf + 0xC0
    caps = messages.caps if messages.shared_capabilities else n._alloc(0x500)
    queue, control, data, timer, timer_regs = (
        n._alloc(size) for size in (0x20, 4, 4, 0xF4, 8))
    saved_slots = tuple((slot, n._r32(slot)) for slot in (cap_slot, fifo_slot, timer_slot))
    words = []

    def fifo_word(cpu, _access, _address, size, value, _user):
        if size != 2 or len(words) >= 29:
            raise RuntimeError("unexpected native R-RATES1 FIFO write")
        words.append(value)
        cpu.mem_write(control, pack("<H", 4))  # hardware full bit until we drain

    hook = n.cpu.hook_add(UC_HOOK_MEM_WRITE, fifo_word, begin=data, end=data + 1)
    try:
        if not messages.shared_capabilities:
            n.cpu.mem_write(caps, bytes(n.cpu.mem_read(saved_slots[0][1], 0x500)))
        for a, value in ((cap_slot, caps), (fifo_slot, queue), (timer_slot, timer),
                         (queue + 8, control), (queue + 0x10, data)):
            n._w32(a, value)
        # Model the three register descriptors used by the timer-arm routine.
        # These are logical fields, not claimed hardware register addresses.
        for i, off in enumerate((0xA4, 0xB0, 0xC8)):
            n.cpu.mem_write(timer + off, pack("<IIHH", timer_regs, i, 0, 0xFFFF))
        if not messages.shared_capabilities:
            mode = n._r32(caps + 0x220)
            n._call(0xC1C8, caps + 8, itf)
            n._w32(caps + 0x220, mode)
        reply = n._call(0x15F38, 0, itf)
        n._call(0x2DDB4, reply)
        if bytes(n.cpu.mem_read(timer_regs, 6)) != pack("<3H", 90, 3, 160):
            raise RuntimeError("unexpected native R-RATES1 timer programming")
        if len(words) != 1:
            raise RuntimeError("native R-RATES1 did not fill the single-word FIFO")
        n._call(0x17E2C, queue)
        if len(words) != 1:
            raise RuntimeError("native R-RATES1 overwrote a full FIFO")
        for count in range(2, 30):
            n.cpu.mem_write(control, b"\0\0")
            n._call(0x17E2C, queue)
            if len(words) != count:
                raise RuntimeError("native R-RATES1 did not refill the FIFO after a drain")
        n.cpu.mem_write(control, b"\0\0")
        n._call(0x17E2C, queue)
        wire = pack("<29H", *words)
        if n._r32(queue + 0x1C) or wire != bytes(n.cpu.mem_read(reply + 0x14, 58)):
            raise RuntimeError("native R-RATES1 FIFO did not exhaust the original message")
        if wire[:4] != PREFIX:
            raise RuntimeError("invalid native R-RATES1 prefix")
        bits = bytes_to_bits(wire)
        check_crc(bits[32:400], "native R-CRC1")
        header = R_MSG1.decode(check_crc(bits[400:], "native R-CRC2"), "R-MSG1")
        if wire[4:48] != encode_r_rates1(decode_c_rates(messages.checks[-1].payload[4:124])):
            raise RuntimeError("native R-RATES1 does not echo the accepted upstream offers")
        if timer_irq:
            from .training_timer import expire_rate1_timer

            messages.rate1_expiry = expire_rate1_timer(n, itf, timer, timer_regs, len(wire) * 8)
        return wire, header
    finally:
        n.cpu.hook_del(hook)
        for address, original in saved_slots:
            n._w32(address, original)
