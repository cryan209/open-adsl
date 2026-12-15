"""Render R-REVERB1 PCM from the native Nokia transmit mapper's bus upload."""
from __future__ import annotations

from dataclasses import dataclass
from struct import pack, unpack

from gdmt_training import R_BINS, synthesize

PR_TABLE_CONSTRUCTOR = 0x3BC40
BUILD_REVERB_MAP = 0x2C000
UPLOAD_REVERB_MAP = 0x12288
MAP_ADDRESS = 0x94FB4
PROGRAM_OFFSET = 0x3800
TX_BUS = 0x12000000
GETTER_BASE = 0x5E040


@dataclass(frozen=True)
class Reverb:
    schedule: tuple[int, ...]
    bins: dict[int, complex]
    samples: tuple[float, ...]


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
    getters = {8: first, 0xC: last, 0x34: 32, 0x38: 32, 0x3C: 32, 0x40: 31, 0x44: 31}
    for j, (offset, value) in enumerate(getters.items()):
        entry = GETTER_BASE + 2*j
        vm.hook_add(UC_HOOK_CODE, lambda _c, _a, _s, _u, v=value: native._return(v),
                    begin=entry, end=entry)
        w32(vtable + offset, entry | 1)

    native._call(PR_TABLE_CONSTRUCTOR)
    native._call(BUILD_REVERB_MAP, mapper, first, last)
    count, = unpack("<H", vm.mem_read(MAP_ADDRESS, 2))
    if count != 257 - first + 1:
        raise RuntimeError(f"unexpected REVERB map length {count}")
    uploaded = []

    def capture(_cpu, _kind, address, size, value, _user):
        if size != 2 or address != TX_BUS + PROGRAM_OFFSET + 2 * len(uploaded):
            raise RuntimeError("nonsequential upstream mapper upload")
        uploaded.append(value)

    vm.hook_add(UC_HOOK_MEM_WRITE, capture, begin=TX_BUS, end=TX_BUS + 0x3FFF)
    native._call(UPLOAD_REVERB_MAP, mapper, MAP_ADDRESS)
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
    return Reverb(tuple(uploaded), bins, synthesize(bins, 1 / 64))
