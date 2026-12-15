"""Run the Nokia R04 ARM FFT constructor and initialization at its DSP bus boundary."""
from __future__ import annotations
from argparse import ArgumentParser
from dataclasses import dataclass
from struct import pack
from pathlib import Path

from .fft_words import profile_for
from .sachem import modem_images
from .zimg import unpack_zimg

R04_SLOT1_TABLES = (0x3f558, 0x3f5c8)
CTOR = (0x101f0, 0x11114)
INIT = (0x10278, 0x11160)
PORT = (6, 14)
POLL_SITE = 0x17174
BUSY = 0x8000
BASE = 0x10000000  # scratch aperture; reported addresses are relative to this
VALID_WRITES = {0, 2, 4, 6, 8, 10, 12, 14, 0x700, 0x706, 0x800, 0x802, 0x806}


@dataclass(frozen=True)
class Access:
    mode: str
    offset: int
    value: int


@dataclass(frozen=True)
class Result:
    accesses: tuple[Access, ...]
    completed: bool


def trace_init(image: bytes, bank: int, *, clear_after: int | None = None) -> Result:
    """Trace native transactions; completion is an explicit synthetic input."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_MEM_READ
    from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_SP

    if profile_for(image).tables != R04_SLOT1_TABLES or bank not in (0, 1):
        raise ValueError("select a bank of the inspected R04 slot 1 image")
    if clear_after is not None and not 1 <= clear_after <= 64:
        raise ValueError("busy poll count must be 1..64")

    vm = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    vm.mem_map(0, 0x100000)
    vm.mem_write(0, image)
    vm.mem_map(BASE, 0x1000)
    subsystem, obj, end = 0xe0000, 0xe1000, 0xf0000
    vm.mem_write(subsystem + 0x114, pack("<I", BASE))
    accesses = []
    polls = 0
    stopped_pending = False

    def run(pc, arg):
        for reg, val in ((UC_ARM_REG_R0, obj), (UC_ARM_REG_R1, arg),
                         (UC_ARM_REG_SP, 0xfff00), (UC_ARM_REG_LR, end | 1)):
            vm.reg_write(reg, val)
        vm.emu_start(pc | 1, end, count=50000)
        return vm.reg_read(UC_ARM_REG_PC) == end

    if not run(CTOR[bank], subsystem):
        raise ValueError("native transform constructor did not return")

    def access(_, kind, address, size, value, _data):
        nonlocal polls, stopped_pending
        pc = vm.reg_read(UC_ARM_REG_PC)
        offset = address - BASE
        if size != 2 or offset not in VALID_WRITES:
            raise ValueError(f"unexpected DSP bus access at {offset:#x}")
        if kind == UC_MEM_READ:
            value = int.from_bytes(vm.mem_read(address, size), "little")
            if offset == PORT[bank] and pc == POLL_SITE and value & BUSY:
                polls += 1
                if polls == clear_after:
                    value &= ~BUSY
                    vm.mem_write(address, pack("<H", value))
                elif clear_after is None and polls == 4:
                    stopped_pending = True
                    vm.emu_stop()
            accesses.append(Access("read", offset, value))
        else:
            if offset == PORT[bank] and value & BUSY:
                polls = 0
            accesses.append(Access("write", offset, value))

    vm.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, access, begin=BASE, end=BASE + 0xfff)
    completed = run(INIT[bank], 0)
    if not completed and not stopped_pending:
        raise ValueError("native initialization stopped outside the expected busy poll")
    return Result(tuple(accesses), completed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--bank", choices=("fft", "ifft"), required=True)
    parser.add_argument("--clear-after", type=int, help="opt-in synthetic count of busy polls before clear")
    args = parser.parse_args()
    payload = unpack_zimg(args.image.read_bytes()).payload
    result = trace_init(modem_images(payload)[0].data, args.bank == "ifft", clear_after=args.clear_after)
    for a in result.accesses:
        print(f"{a.mode:5} {a.offset:#06x}: {a.value:#06x}")
    print("Native init returned" if result.completed else "Stopped while row 0 was busy")


if __name__ == "__main__":
    main()
