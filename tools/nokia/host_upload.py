"""Replay R04 PowerPC image selection and the first host upload batch."""
from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from

from .sachem import HOST_BIAS, modem_images
from .zimg import unpack_zimg

APP_HASH = "1dbf016894df75e750457c133651456bad133ebd315520ff7faee54f45b31174"
SELECT = {1: 0x129ce4 + HOST_BIAS, 2: 0x129fbc + HOST_BIAS}
STATUS = 0x05000002
WINDOW = 0x0500000e


@dataclass(frozen=True)
class FirstBatch:
    source: int
    stop: int
    data: bytes
    first_read: int


def trace_first_batch(raw: bytes, *, stage: int, strap: int, variant: int) -> FirstBatch:
    from unicorn import (Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN,
                         UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE)
    from unicorn.ppc_const import UC_PPC_REG_1, UC_PPC_REG_31

    payload = unpack_zimg(raw).payload
    if sha256(payload).hexdigest() != APP_HASH:
        raise ValueError("host trace supports only the inspected 2230 R04 PPC application")
    if stage not in SELECT or strap not in (0, 0x100) or variant not in (0, 1):
        raise ValueError("select stage 1/2 and explicit strap 0/0x100, variant 0/1")

    vm = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)
    vm.mem_map(0, 0x800000)
    vm.mem_write(HOST_BIAS, payload)
    vm.mem_map(0x03000000, 0x1000)
    vm.mem_write(0x03000000, pack(">H", strap))
    vm.mem_write(0x00403a84, bytes([variant]))
    vm.mem_map(0x05000000, 0x1000)
    frame = 0x7ff000
    vm.reg_write(UC_PPC_REG_1, frame)
    vm.reg_write(UC_PPC_REG_31, frame)
    writes = []
    reads = []

    def write(_, _access, address, width, value, _data):
        writes.append((address, width, value))

    def read(_, _access, address, width, _value, _data):
        reads.append((address, width))
        vm.emu_stop()

    vm.hook_add(UC_HOOK_MEM_WRITE, write, begin=0x05000000, end=0x05000fff)
    vm.hook_add(UC_HOOK_MEM_READ, read, begin=0x05000000, end=0x05000fff)
    # This is a local function checkpoint, not a simulation of prior acknowledgments.
    vm.emu_start(SELECT[stage], 0x7fff00, count=25000)
    if reads != [(STATUS, 1)] or len(writes) != 498 or any(
        (addr, width) != (WINDOW + i, 1) for i, (addr, width, _) in enumerate(writes)
    ):
        raise ValueError("unexpected host window or status sequence")
    locals_ = vm.mem_read(frame, 0x24)
    source = unpack_from(">I", locals_, 0xc if stage == 1 else 0x18)[0]
    stop = unpack_from(">I", locals_, 0x10 if stage == 1 else 0xc)[0]
    data = bytes(v for _, _, v in writes)
    if not HOST_BIAS <= source < stop <= HOST_BIAS + len(payload) or (
        data != payload[source - HOST_BIAS:source - HOST_BIAS + len(data)]
    ):
        raise ValueError("PPC writes did not match the chosen source")
    if stage == 2 and (source, stop - source) not in {
        (item.host_address, len(item.data)) for item in modem_images(payload)
    }:
        raise ValueError("PPC selected an unrecognised modem image")
    return FirstBatch(source, stop, data, STATUS)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--strap", type=lambda s: int(s, 0), required=True)
    parser.add_argument("--variant", type=int, required=True)
    args = parser.parse_args()
    raw = args.image.read_bytes()
    for stage in SELECT:
        run = trace_first_batch(raw, stage=stage, strap=args.strap, variant=args.variant)
        print(f"Stage {stage}: source [{run.source:#x}, {run.stop:#x}), "
              f"{len(run.data)} matching bytes to {WINDOW:#x}, stopped before status {run.first_read:#x}")


if __name__ == "__main__":
    main()
