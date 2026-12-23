"""Capture Nokia G.dmt training replies through the firmware transmit FIFO."""
from dataclasses import dataclass
from math import sqrt
from struct import pack, unpack

from bitloading import decode
from gdmt_messages import bytes_to_bits, check_crc

from .training_medley import NativeMedley

R_BIGI_CTOR, R_BIGI_BUILD = 0x15EB0, 0x2DC80


def _transmit(n, itf, reply, builder, count, expected_timer=None, dispatcher=None):
    """Run the builder with one word of FIFO space per simulated drain."""
    from unicorn import UC_HOOK_MEM_WRITE

    queue, control, data = (n._alloc(size) for size in (0x20, 4, 4))
    slots = [(itf + off, n._r32(itf + off)) for off in (0xEC, 0xC0, 0xF0)]
    words = []

    def fifo_word(cpu, _access, _address, size, value, _user):
        if size != 2 or len(words) >= count:
            raise RuntimeError(f"unexpected FIFO write from {builder:#x} after {len(words)} words")
        words.append(value)
        cpu.mem_write(control, pack("<H", 4))

    hook = n.cpu.hook_add(UC_HOOK_MEM_WRITE, fifo_word, begin=data, end=data + 1)
    try:
        event = dispatcher.sachem.rx.queue if dispatcher else n._alloc(0x28)
        n._w32(itf + 0xF0, event)
        n._w32(itf + 0xEC, queue)
        n._w32(queue + 8, control)
        n._w32(queue + 0x10, data)
        if dispatcher:
            dispatcher.exchange.send(builder, reply)
            fields = dispatcher.sachem.burst_fields()
        else:
            # Isolated builder checkpoints have no supervisor or DSTU.
            timer, registers = n._alloc(0xF4), n._alloc(8)
            n._w32(itf + 0xC0, timer)
            for i, off in enumerate((0xA4, 0xB0, 0xC8, 0x98)):
                n.cpu.mem_write(timer + off, pack("<IIHH", registers, i, 0, 0xFFFF))
            n.cpu.mem_write(timer + 0xE4, pack("<II", control + 2, 0))
            n._call(builder, reply)
            fields = unpack("<3H", n.cpu.mem_read(registers, 6))
        if builder == 0x2E1F4 and n.cpu.mem_read(event + 0x25, 3) != pack("<BH", 1, 11):
            raise RuntimeError("missing native adaptive event request")
        if expected_timer and fields != tuple(expected_timer):
            raise RuntimeError("unexpected native training timer programming")
        if len(words) != 1:
            raise RuntimeError(f"{builder:#x} did not fill the single-word FIFO")
        n._call(0x17E2C, queue)
        if len(words) != 1:
            raise RuntimeError("native training overwrote a full FIFO")
        # The PCM encoder needs the complete builder buffer up front.
        # Check each word against it *before* its first symbol goes out.
        wire = bytes(n.cpu.mem_read(reply + 0x14, 2 * count))

        def drain(wire=wire):
            for index in range(count):
                if len(words) != index + 1 or pack("<H", words[index]) != wire[2 * index:2 * index + 2]:
                    raise RuntimeError(f"{builder:#x} FIFO mismatch at word {index}")
                more = bool(n._r32(queue + 0x1C))
                if more != (index + 1 < count):
                    raise RuntimeError(f"{builder:#x} unexpected FIFO end at word {index}")
                yield words[index]
                n.cpu.mem_write(control, bytes(2))
                if more and not dispatcher:
                    n._call(0x17E2C, queue)
                elif more:
                    refill = n.cpu.hook_add(UC_HOOK_MEM_WRITE, fifo_word, begin=data, end=data + 1)
                    try:
                        n._call(0x17E2C, queue)
                    finally:
                        n.cpu.hook_del(refill)
            if n.cpu.mem_read(queue + 0x18, 2) != bytes(2):
                raise RuntimeError("native FIFO did not empty")

        if dispatcher:
            # The first word is already in the hardware latch.
            words_left = int.from_bytes(n.cpu.mem_read(queue + 0x18, 2), "little")
            fifo = drain()
            dispatcher.sachem.queue(builder, fifo, fields, words_left + 1)
        else:
            for _ in drain():
                pass
        return wire
    finally:
        n.cpu.hook_del(hook)
        for address, original in slots:
            n._w32(address, original)


@dataclass(frozen=True)
class ReplyCapture:
    wire: bytes
    table: tuple
    pilot_gain: int
    rms_gain: int
    data_tones_match: bool
    original_pilot_gain: int


def _rms_gain(rows):
    gains = [entry.gain for entry in rows if entry.bits]
    if not gains:
        raise RuntimeError("Nokia R-B&G contains no loaded tones")
    return round(sqrt(sum(g*g for g in gains) / len(gains)))


def adjust_pilot(cpu, reply, pilot):
    base = reply + 0x14
    raw = bytes(cpu.mem_read(base, 510 * 2))
    if any(raw[1::2]):
        raise RuntimeError("unexpected Nokia R-B&G builder layout")
    rows = decode("r", raw[::2])
    entry = rows[pilot - 1]
    if entry.bits or not entry.gain:
        raise RuntimeError("expected a dedicated Nokia pilot")
    gain = _rms_gain(rows)
    cpu.mem_write(base + 4 * (pilot - 1), pack("<HH", (gain & 15) << 4, gain >> 4))
    return entry.gain


def capture_reply(probe, reference, pilot):
    from unicorn import UC_HOOK_CODE

    n, itf = probe.n, probe.itf
    original_gain = None

    def correct_pilot(cpu, *_):
        nonlocal original_gain
        # At 0x2dd50 the builder has packed one octet per halfword.
        # 0x2dd5e will call the guest CRC routine over these 510 octets.
        if original_gain is not None or cpu.reg_read(n.arm.UC_ARM_REG_R7) != reply:
            raise RuntimeError("unexpected Nokia R-B&G builder layout")
        original_gain = adjust_pilot(cpu, reply, pilot)

    slots = tuple((itf + off, n._r32(itf + off)) for off in (0x68, 0x70))
    try:
        for address, _ in slots:
            n._w32(address, probe.channel)
        with probe._full_rate_annex_a():
            reply = n._call(R_BIGI_CTOR, 0, itf)
            if probe.dispatcher:
                probe.dispatcher.supervisor.rx = probe.channel
                # Preserve the four C-RATES-RA framing rows decoded on the
                # message channel when switching to the measured channel.
                n.cpu.mem_write(probe.channel + 0x10, bytes(n.cpu.mem_read(slots[1][1] + 0x10, 32)))
            hook = None
            if probe.rms_pilot:
                hook = n.cpu.hook_add(UC_HOOK_CODE, correct_pilot, begin=0x2DD50, end=0x2DD50)
            try:
                words = _transmit(n, itf, reply, R_BIGI_BUILD, 512, dispatcher=probe.dispatcher)
            finally:
                if hook is not None:
                    n.cpu.hook_del(hook)
            if probe.rms_pilot and original_gain is None:
                raise RuntimeError("Nokia R-B&G builder missed the pilot correction")
        return decode_reply(words, reference, pilot, original_gain)
    finally:
        for address, original in slots:
            n._w32(address, original)


def decode_reply(words, reference, pilot, original_gain):
    if words[::2] != words[1::2]:
        raise RuntimeError("R-B&G firmware banks differ")
    wire = bytes(NativeMedley._pair_swap(b) for b in words[::2])
    check_crc(bytes_to_bits(wire), "native R-CRC5")
    table = decode("r", wire[:-2])
    return ReplyCapture(wire, table, table[pilot-1].gain, _rms_gain(table),
                        all(a == b for k, (a, b) in enumerate(zip(table, reference), 1) if k != pilot),
                        original_gain if original_gain is not None else table[pilot-1].gain)


def boot_rate(device, adaptive):
    """Decode and clock the offer already queued by the booted rate task."""
    from gdmt_messages import R_MSG_RA, R_MSG2, parse_pattern, value_of

    boot = device.boot_medley
    builder, count, header, split, label = (
        (0x2E1F4, 15, R_MSG_RA, 96, "R-MSG-RA") if adaptive else
        (0x2E030, 9, R_MSG2, 48, "R-MSG2"))
    banks = bytes(boot.modem.dsp.tx_fifo)
    if len(banks) != count * 2 or banks[::2] != banks[1::2]:
        raise RuntimeError(f"inconsistent booted {label} banks")
    wire = bytes(NativeMedley._pair_swap(b) for b in banks[::2])
    bits = bytes_to_bits(wire)
    report = header.decode(check_crc(bits[:split], label), label)
    option = parse_pattern(value_of(check_crc(bits[split:], label)), allow_none=adaptive)
    fields = device.burst_fields()
    device.queue(builder, boot.reply_words(fields, builder), fields, count)
    return (wire, report), option


def capture_rate2(probe, option, required_bits, attenuation):
    """Compose native R-MSG2/R-RATES2 with the checkpoint's selected rate.

    The receive-channel slot normally holds the measured loop attenuation.
    This checkpoint supplies it from the simulated line rather than faking
    the missing hardware measurement path.
    """
    from gdmt_messages import R_MSG2, parse_pattern, value_of

    n, itf, channel = probe.n, probe.itf, probe.channel
    channel_slot = itf + 0x70
    original = n._r32(channel_slot)
    saved = bytes(n.cpu.mem_read(channel + 0x48, 0x10))
    try:
        n._w32(channel_slot, channel)
        for off, value in ((0x48, option - 1 if option else 5), (0x54, required_bits), (0x56, attenuation)):
            n.cpu.mem_write(channel + off, pack("<H", value))
        with probe._full_rate_annex_a():
            reply = n._call(0x15FBC, 0, itf)
            banks = _transmit(n, itf, reply, 0x2E030, 9, dispatcher=probe.dispatcher)
        if banks[::2] != banks[1::2]:
            raise RuntimeError("native R-MSG2/R-RATES2 banks differ")
        wire = bytes(NativeMedley._pair_swap(b) for b in banks[::2])
        bits = bytes_to_bits(wire)
        header = R_MSG2.decode(check_crc(bits[:48], "native R-CRC3"), "R-MSG2")
        selected = parse_pattern(value_of(check_crc(bits[48:], "native R-CRC4")))
        if selected != option or header["attenuation"] != attenuation:
            raise RuntimeError("native R-MSG2/R-RATES2 disagrees with the checkpoint selection")
        if probe.dispatcher and selected:
            # Keep the negotiated option, budget and attenuation for RX startup.
            saved = None
        return wire, header
    finally:
        n._w32(channel_slot, original)
        if saved is not None:
            n.cpu.mem_write(channel + 0x48, saved)


def capture_rate_ra(probe, option, attenuation):
    """Capture the 15 native carrier bytes from the transmit queue.

    Bigi already populated the receive channel's budget, tone count and
    margin from the native measurement path. The bench provides loop
    attenuation. The earlier selector's no-match maps to the RA-specific
    NO_SELECTION (index four), not the final exchange's FAIL (index five).
    """
    from gdmt_messages import R_MSG_RA, parse_pattern, value_of

    if option not in (None, 1, 2, 3, 4):
        raise ValueError("invalid native first rate option")
    n, itf, channel = probe.n, probe.itf, probe.channel
    slot = itf + 0x70
    original = n._r32(slot)
    saved = bytes(n.cpu.mem_read(channel + 0x48, 0x10))
    try:
        if probe.dispatcher and not probe.adaptive_pending:
            raise RuntimeError("R-RATES-RA requires a native MEDLEY request")
        n._w32(slot, channel)
        n.cpu.mem_write(channel + 0x48, pack("<H", option - 1 if option else 4))
        n.cpu.mem_write(channel + 0x56, pack("<H", attenuation))
        with probe._full_rate_annex_a():
            reply = n._call(0x160BC, 0, itf)
            if not probe.dispatcher:
                n._call(0x2E4B8, channel)  # standalone pre-builder coding gain
            banks = _transmit(n, itf, reply, 0x2E1F4, 15, dispatcher=probe.dispatcher)
        if banks[::2] != banks[1::2]:
            raise RuntimeError("native R-MSG-RA/R-RATES-RA banks differ")
        wire = bytes(NativeMedley._pair_swap(b) for b in banks[::2])
        bits = bytes_to_bits(wire)
        header = R_MSG_RA.decode(check_crc(bits[:96], "native R-CRC-RA1"), "R-MSG-RA")
        selected = parse_pattern(value_of(check_crc(bits[96:], "native R-CRC-RA2")), allow_none=True)
        if selected != (option if option is not None else "none") or header["attenuation"] != attenuation:
            raise RuntimeError("native R-MSG-RA/R-RATES-RA disagrees with the checkpoint selection")
        if probe.dispatcher:
            probe.adaptive_pending = False
        return wire, header
    finally:
        n._w32(slot, original)
        n.cpu.mem_write(channel + 0x48, saved)


def capture_rate1(messages):
    """Run the original builder and drain its transmit FIFO one word at a time."""
    from .training_messages import select_itu_gdmt

    if not messages.checks or not messages.checks[-1].accepted:
        raise RuntimeError("native R-RATES1 requires accepted C-MESSAGES1")
    n = messages.native
    itf = n._r32(messages.message + 4)
    # Keep the original isolated checkpoint for comparisons; the shared
    # path reuses the container which the C-MSG1 parser already updated.
    cap_slot = itf + 8
    original = n._r32(cap_slot)
    caps = messages.caps if messages.shared_capabilities else n._alloc(0x500)
    try:
        if not messages.shared_capabilities:
            n.cpu.mem_write(caps, bytes(n.cpu.mem_read(original, 0x500)))
            n._w32(cap_slot, caps)
            n._call(0xC1C8, caps + 8, itf)
            select_itu_gdmt(n, caps)
        reply = n._call(0x15F38, 0, itf)
        wire = _transmit(n, itf, reply, 0x2DDB4, 29, (90, 3, 160), messages.dispatcher)
        return decode_rate1(wire, messages.checks[-1].payload)
    finally:
        n._w32(cap_slot, original)


def decode_rate1(wire, payload):
    from gdmt_messages import PREFIX, R_MSG1, decode_c_rates, encode_r_rates1

    if wire[:4] != PREFIX:
        raise RuntimeError("invalid native R-RATES1 prefix")
    bits = bytes_to_bits(wire)
    check_crc(bits[32:400], "native R-CRC1")
    header = R_MSG1.decode(check_crc(bits[400:], "native R-CRC2"), "R-MSG1")
    if wire[4:48] != encode_r_rates1(decode_c_rates(payload[4:124])):
        raise RuntimeError("native R-RATES1 does not echo the accepted upstream offers")
    return wire, header
