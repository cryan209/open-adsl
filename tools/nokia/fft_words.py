"""Recover SACHEM FFT/IFFT program words and replay the native ARM packing."""
from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import iter_unpack, unpack_from

from .sachem import modem_images
from .zimg import unpack_zimg


@dataclass(frozen=True)
class Profile:
    tables: tuple[int, int]
    loaders: tuple[int, int]
    indirect: int


PROFILES = {
    "2e89cf5f8092306a3f7c7b0b4eeab77921f37351491cd4fa0014e2dbdbab8a6b":
        Profile((0x3ac40, 0x3acb0), (0x9748, 0xa588), 0xb374),
    "3c3bbdebef7335a79aa725ac1cda510711fc2ba42bfe83d21e187cf5f4469dbc":
        Profile((0x3f558, 0x3f5c8), (0x102a0, 0x11190), 0x12044),
    "a49e7612f27bbe8265480cd139215e4eaeaba58e98008fa71a87c7a3953396c1":
        Profile((0x28f94, 0x29004), (0x794c, 0x8710), 0x90e0),
}


def profile_for(image: bytes) -> Profile:
    try:
        return PROFILES[sha256(image).hexdigest()]
    except KeyError as exc:
        raise ValueError("unrecognised SACHEM ARM image") from exc


def program_table(image: bytes, offset: int) -> bytes:
    if not 0 <= offset <= len(image) - 8:
        raise ValueError("table header outside image")
    count, pad = unpack_from("<II", image, offset)
    end = offset + 8 + count * 4
    if count not in (10, 26) or pad or end > len(image):
        raise ValueError("invalid SACHEM FFT program table")
    return image[offset:end]


def pack_pair(a: int, x: int, b: int, y: int) -> tuple[int, int, int]:
    """Pack two 14+4-bit table records into the port's three halfwords."""
    if not (0 <= a <= 0x3fff and 0 <= b <= 0x3fff and 0 <= x <= 0xf and 0 <= y <= 0xf):
        raise ValueError("FFT record outside observed 14+4-bit format")
    return (
        (a >> 8) | ((a & 0x2000) >> 7),
        ((a & 0xff) << 8) | (x << 4) | ((b & 0x2000) >> 11) | (b >> 12),
        ((b & 0xfff) << 4) | y,
    )


def unpack_pair(h0: int, h1: int, h2: int) -> tuple[int, int, int, int]:
    if not (0 <= h0 < 128 and 0 <= h1 < 65536 and 0 <= h2 < 65536):
        raise ValueError("FFT program word outside observed width")
    if h1 & 8 or (h0 >> 6) != ((h0 >> 5) & 1) or ((h1 >> 2) & 1) != ((h1 >> 1) & 1):
        raise ValueError("reserved or replicated bits differ")
    return ((h0 & 63) << 8) | (h1 >> 8), (h1 >> 4) & 15, ((h1 & 3) << 12) | (h2 >> 4), h2 & 15


def rows(table: bytes) -> tuple[tuple[int, int, int], ...]:
    if program_table(table, 0) != table:
        raise ValueError("trailing data in FFT program table")
    result = []
    for a, x, pad_a, b, y, pad_b in iter_unpack("<HBBHBB", table[8:]):
        if pad_a or pad_b:
            raise ValueError("nonzero FFT record padding")
        result.append(pack_pair(a, x, b, y))
    return tuple(result)


def replay_arm(image: bytes, bank: int) -> tuple[tuple[int, int, int], ...]:
    """Run the original table-loader and packer, intercepting indirect-write calls."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_CODE
    from unicorn.arm_const import (UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                                   UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP)

    profile = profile_for(image)
    vm = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    vm.mem_map(0, 0x100000)
    vm.mem_write(0, image)
    end = 0xf0000
    obj = 0xe0000
    for reg, val in ((UC_ARM_REG_SP, 0xfff00), (UC_ARM_REG_LR, end | 1),
                     (UC_ARM_REG_R0, obj), (UC_ARM_REG_R1, profile.tables[bank])):
        vm.reg_write(reg, val)
    captured = []

    def capture(_, _pc, _size, _data):
        read = vm.reg_read
        index = unpack_from("<I", vm.mem_read(read(UC_ARM_REG_SP), 4))[0]
        if (read(UC_ARM_REG_R0), read(UC_ARM_REG_R2), read(UC_ARM_REG_R3), index) != (
            obj, (3, 2)[bank], bank, len(captured)
        ):
            raise ValueError("unexpected loader call arguments")
        captured.append(unpack_from("<3H", vm.mem_read(read(UC_ARM_REG_R1), 6)))
        vm.reg_write(UC_ARM_REG_PC, read(UC_ARM_REG_LR))

    vm.hook_add(UC_HOOK_CODE, capture, begin=profile.indirect, end=profile.indirect)
    vm.emu_start(profile.loaders[bank] | 1, end, count=20000)
    if vm.reg_read(UC_ARM_REG_PC) != end or tuple(captured) != rows(program_table(image, profile.tables[bank])):
        raise ValueError("ARM loader did not reproduce the recovered program words")
    return tuple(captured)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--itex-data", type=Path, help="optional .data extracted from itex1483-2.4.16.o")
    args = parser.parse_args()
    source = unpack_zimg(args.image.read_bytes())
    for slot in modem_images(source.payload):
        profile = profile_for(slot.data)
        for bank, name in enumerate(("FFT", "IFFT")):
            offset = profile.tables[bank]
            table = program_table(slot.data, offset)
            if args.itex_data:
                ref = (0xc60, 0xce0)[bank]
                if table != args.itex_data.read_bytes()[ref:ref + len(table)]:
                    raise ValueError("ITeX program bytes differ")
            words = replay_arm(slot.data, bank) if args.replay else rows(table)
            print(f"slot {slot.slot} {name} @{offset:#07x}: {len(words)} rows")
            for index, row in enumerate(words):
                print(f"  {index:02d}: " + " ".join(f"{w:04x}" for w in row))


if __name__ == "__main__":
    main()
