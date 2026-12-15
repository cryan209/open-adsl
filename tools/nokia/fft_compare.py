"""Compare SACHEM tables and replay SpeedTouch KQD6 program-RAM reads."""
from __future__ import annotations

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack

from tools.speedtouch.trace import decode

from .fft_words import profile_for, program_table, rows
from .sachem import modem_images
from .zimg import unpack_zimg

KQD6_HASH = "da53952a0c0554cbafb6ca7b20beb8ad4fcf8264618612451b21509c0b1105a4"
TABLES = (0xa4e7c, 0xa4eec)
LOADERS = (0x73724, 0x73c70)
DATA = ((0, 2, 4), (8, 10, 12))
CONTROL = (6, 14)
BASE = 0x10000000


def match_tables(reference: tuple[bytes, bytes], candidate: bytes) -> tuple[tuple[int, ...], ...]:
    """Return complete, byte-exact table matches, not prefix-only matches."""
    matches = []
    for table in reference:
        if program_table(table, 0) != table:
            raise ValueError("expected a complete reference table")
        offsets = []
        cursor = 0
        while (offset := candidate.find(table, cursor)) != -1:
            offsets.append(offset)
            cursor = offset + len(table)
        matches.append(tuple(offsets))
    return tuple(matches)


@dataclass(frozen=True)
class RoundTrip:
    write_commands: tuple[int, ...]
    read_commands: tuple[int, ...]
    values: tuple[tuple[int, int, int], ...]


def replay_kqd6(blob: bytes, bank: int, *, inject_read_xor: int = 0) -> RoundTrip:
    """Use native upload/read routines, with an explicit scratch DSP program RAM."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ
    from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                                   UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP)
    if sha256(blob).hexdigest() != KQD6_HASH or bank not in (0, 1):
        raise ValueError("unsupported ENI image or FFT direction")
    if not 0 <= inject_read_xor <= 0xffff:
        raise ValueError("read-side test mask must be one halfword")
    chunks, entry = decode(blob)
    if entry != 0x4000:
        raise ValueError("unexpected KQD6 stage-2 entry")
    vm = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    vm.mem_map(0, 0x100000)
    for address, data in chunks:
        vm.mem_write(address, data)
    vm.mem_map(BASE, 4096)
    vm.mem_write(0xe0120, pack("<I", BASE))
    writes, reads = [], []
    ram = {}

    def start(pc, r0, r1=0, r2=0, r3=0, index=0):
        end = 0xf0000
        vm.mem_write(0xfff00, pack("<I", index))
        for reg, value in ((UC_ARM_REG_SP, 0xfff00), (UC_ARM_REG_LR, end | 1),
                           (UC_ARM_REG_R0, r0), (UC_ARM_REG_R1, r1),
                           (UC_ARM_REG_R2, r2), (UC_ARM_REG_R3, r3)):
            vm.reg_write(reg, value)
        vm.emu_start(pc | 1, end, count=20000)
        if vm.reg_read(UC_ARM_REG_PC) != end:
            raise ValueError("native SpeedTouch helper did not return")

    def bus(_, access, address, width, _value, _data):
        offset = address - BASE
        if width != 2 or offset not in (*DATA[bank], CONTROL[bank]):
            raise ValueError("unexpected SpeedTouch register access")
        if access != UC_MEM_READ or offset != CONTROL[bank] or vm.reg_read(UC_ARM_REG_PC) != 0x6f1e8:
            return
        cmd = int.from_bytes(vm.mem_read(address, 2), "little")
        if not cmd & 0x8000:
            return
        index = cmd & 0x1ff
        if cmd & 0x4000:
            reads.append(cmd)
            words = ram[index]
            if index == 0:
                words = (words[0], words[1] ^ inject_read_xor, words[2])
            for off, word in zip(DATA[bank], words):
                vm.mem_write(BASE + off, pack("<H", word))
        else:
            writes.append(cmd)
            ram[index] = tuple(int.from_bytes(vm.mem_read(BASE + off, 2), "little") for off in DATA[bank])
        vm.mem_write(address, pack("<H", cmd & ~0x8000))

    start(0x6e690, 0xe1000, 0xe0000)
    vm.mem_write(0xe2018, pack("<I", 0xe1000))
    vm.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, bus, begin=BASE, end=BASE + 0xfff)
    start(LOADERS[bank], 0xe2000, TABLES[bank])
    table = bytes(vm.mem_read(TABLES[bank], (112, 48)[bank]))
    expected = rows(table)
    if ram != dict(enumerate(expected)):
        raise ValueError("program writes did not match the extracted program")
    recovered = []
    for index in range(len(expected)):
        start(0x6e8f8, 0xe1000, 0xe3000, (3, 2)[bank], bank, index)
        recovered.append(unpack("<3H", vm.mem_read(0xe3000, 6)))
    return RoundTrip(tuple(writes), tuple(reads), tuple(recovered))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("nokia", type=Path)
    parser.add_argument("candidate", nargs="+", type=Path)
    parser.add_argument("--replay-kqd6", action="store_true")
    args = parser.parse_args()
    image = modem_images(unpack_zimg(args.nokia.read_bytes()).payload)[0].data
    ref = tuple(program_table(image, off) for off in profile_for(image).tables)
    for path in args.candidate:
        data = path.read_bytes()
        hits = match_tables(ref, data)
        print(f"{path.name}: " + ", ".join(f"{name} " + (", ".join(map(hex, loc)) or "unmatched")
                                             for name, loc in zip(("FFT", "IFFT"), hits)))
        if args.replay_kqd6 and sha256(data).hexdigest() == KQD6_HASH:
            for bank in (0, 1):
                out = replay_kqd6(data, bank)
                if out.values != rows(ref[bank]):
                    raise ValueError("native readback did not match Nokia's program")
                print(f"  bank {bank}: {len(out.values)} native write/read transactions, "
                      f"first {out.write_commands[0]:04x}/{out.read_commands[0]:04x} (scratch RAM)")


if __name__ == "__main__":
    main()
