"""Render R-REVERB1 PCM from the native Nokia transmit mapper's bus upload."""
from __future__ import annotations

from dataclasses import dataclass
from struct import pack, unpack

from gdmt_training import R_BINS, synthesize

PR_TABLE_CONSTRUCTOR = 0x3BC40
START_TX = 0x31038
MAP_ADDRESS = 0x94FB4
PROGRAM_OFFSET = 0x3800
TX_BUS = 0x12000000
GETTER_BASE = 0x5E040


@dataclass(frozen=True)
class Reverb:
    schedule: tuple[int, ...]
    bins: dict[int, complex]
    samples: tuple[float, ...]
    pru: bytes
    mapper: int
    channel: int
    uploads: list
    startup: tuple[int, ...]


def build_reverb(native):
    """Run the firmware's PRU initializer, Mapper and uploader at an Annex A checkpoint."""
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE

    vm, alloc, w32 = native.cpu, native._alloc, native._w32
    # Firmware scratch areas for the PR tables and the generated mapper table.
    for start in (0x7D000, 0x94000, 0x95000):
        if not any(first <= start and last >= start + 0xFFF for first, last, _ in vm.mem_regions()):
            vm.mem_map(start, 0x1000)
    vm.mem_map(TX_BUS, 0x4000)
    itf, channel, vtable, mapper, caps = (alloc(n) for n in (0x140, 0x10, 0x50, 0x10, 0x240))
    for offset, value in ((0x8, caps), (0x74, channel), (0x114, TX_BUS)):
        w32(itf + offset, value)
    w32(channel, vtable)
    w32(mapper + 4, itf)
    vm.mem_write(caps + 8 + 0x218, pack("<H", 1))  # full-rate mapper configuration

    first, last = R_BINS[0], R_BINS[-1]
    getters = {8: first, 0xC: last, 0x10: first, 0x14: last, 0x34: 32, 0x38: 32, 0x3C: 32, 0x40: 31, 0x44: 31}
    for j, (offset, value) in enumerate(getters.items()):
        entry = GETTER_BASE + 2*j
        vm.hook_add(UC_HOOK_CODE, lambda _c, _a, _s, _u, v=value: native._return(v),
                    begin=entry, end=entry)
        w32(vtable + offset, entry | 1)

    native._call(PR_TABLE_CONSTRUCTOR)
    # Logical sequencer RAM, selected through the guest port descriptor.
    port = alloc(0x94)
    w32(itf + 0xC8, port)
    w32(port + 4, itf)
    w32(port + 0x88, 0x3000)
    w32(itf + 0xDC, mapper)
    uploads = []

    def capture(_cpu, _kind, address, size, value, _user):
        if address == TX_BUS + PROGRAM_OFFSET:
            uploads.append([])
        if size != 2 or not uploads or address != TX_BUS + PROGRAM_OFFSET + 2 * len(uploads[-1]):
            raise RuntimeError("nonsequential upstream mapper upload")
        uploads[-1].append(value)

    vm.hook_add(UC_HOOK_MEM_WRITE, capture, begin=TX_BUS + PROGRAM_OFFSET, end=TX_BUS + 0x3FFF)
    # Execute the ROM's TX startup, including the sequencer upload via
    # 0x17cf4. Supply only the board revision and analog setup services.
    hooks = [vm.hook_add(UC_HOOK_CODE, lambda *_: native._return(0), begin=pc, end=pc)
             for pc in (0x10BF4, 0x2871C)]
    try:
        native._call(START_TX, mapper)
    finally:
        for hook in hooks:
            vm.hook_del(hook)
    count, = unpack("<H", vm.mem_read(MAP_ADDRESS, 2))
    if count != 257 - first + 1:
        raise RuntimeError(f"unexpected REVERB map length {count}")
    startup = unpack("<73H", vm.mem_read(TX_BUS + 0x3000, 146))

    # The PR constructor at 0x15540 stores PRU after the 514-byte PRD table.
    pru = bytes(vm.mem_read(0x7D180 + 514, 63))
    bins = decode_map(uploads[-1], count)
    return Reverb(tuple(uploads[-1]), bins, synthesize(bins, 1 / 64), pru,
                  mapper, channel, uploads, startup)


def decode_map(uploaded, count):
    if len(uploaded) != count or uploaded[-2:] != [0x8420, 0xFC00]:
        raise RuntimeError("unexpected end of upstream mapper upload")
    bins = {}
    for row in uploaded[:-2]:
        kind = row & 0xFC00
        carrier = row & 0xFF
        if kind == 0x5000:
            bins[carrier] = complex(1 - 2 * ((row >> 9) & 1), 1 - 2 * ((row >> 8) & 1))
        elif kind != 0x4000:
            raise RuntimeError(f"unmodeled REVERB mapper entry {row:#06x}")
    if tuple(bins) != R_BINS:
        raise RuntimeError("firmware selected a different upstream REVERB band")
    # The software IFFT and level model stand in for the ASIC. Constellation
    # signs come from the actual uploaded mapper words, not from bench PRU.
    return bins


def boot_reverb(dsp, active=R_BINS):
    """Render the booted mapper's signs on the bench Annex A upstream band."""
    bins = {}
    for address in range(PROGRAM_OFFSET, 0x3c00, 2):
        row = dsp.word(address)
        if row == 0xfc00:
            break
        k = row & 0xff
        if k in active:
            # Bit 11 also appears on the message banks. Its effect on
            # fixed training symbols is unknown. Use bits 9 and 8 for I/Q.
            if row & 0xf400 != 0x5000 or k in bins:
                raise RuntimeError(f"invalid booted REVERB mapper row {row:#x}")
            bins[k] = complex(1 - 2 * ((row >> 9) & 1), 1 - 2 * ((row >> 8) & 1))
    else:
        raise RuntimeError("unterminated booted REVERB mapper")
    if tuple(bins) != tuple(active):
        raise RuntimeError("incomplete booted REVERB band")
    return synthesize(bins, 1 / 64)
