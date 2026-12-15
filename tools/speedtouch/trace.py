"""Offline SpeedTouch ENI unpacking and ARM stage-1 boot trace."""
import argparse
from collections import deque
from pathlib import Path
from struct import pack, unpack_from


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decode(blob):
    """Return ordered (destination, payload) writes and the entry address."""
    chunks, cursor = [], 0
    while cursor < len(blob) and blob[cursor] == 0x88:
        require(len(blob) >= cursor + 11, "truncated ENI record")
        dst, size = unpack_from("<IH", blob, cursor + 2)
        end = cursor + 8 + size
        require(
            0 < size < 499 and (size + 6) & 255 == blob[cursor + 1]
            and blob[end:end + 3] == b"\x40\x01\x12",
            f"invalid ENI record at {cursor:#x}",
        )
        chunks.append((dst, blob[cursor + 8:end]))
        cursor = end + 3
    if len(blob) - cursor > 9:
        tag, size, dst = unpack_from("<BBI", blob, cursor)
        size -= 4
        end = cursor + 6 + size
        require(
            tag == 8 and 0 < size and len(blob) - cursor == size + 18
            and blob[end:end + 3] == b"\x40\x01\x12",
            "invalid short ENI record",
        )
        chunks.append((dst, blob[cursor + 6:end]))
        cursor = end + 3
    require(
        len(blob) - cursor == 9 and blob[cursor:cursor + 2] == b"\x08\x04"
        and blob[cursor + 6:] == b"\x00\x01\x14" and bool(chunks),
        "invalid ENI entry record",
    )
    return chunks, unpack_from("<I", blob, cursor + 2)[0]


PROFILES = {
    "KQD6P1": ("KQD6P2", 0x22e, 0x9f624, 0x01500056,
               {0x01500000, 0x01400000, 0x8c000000, 0xa0000000,
                0x90000000, 0xa4000000, 0x04000000, 0x84000000, 0x80000000}),
    "ZZZLP1": ("ZZZLP2", 0x20e, 0x100ab7f8, 0x90000056,
               {0x90000000, 0x06000000, 0x04000000, 0xb0000000}),
}


def run(path, count, allow=False, stage2=None, no_start=False):
    from unicorn import (
        Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_INTR,
        UC_HOOK_MEM_UNMAPPED, UC_MEM_READ_UNMAPPED, UC_MEM_WRITE_UNMAPPED,
        UC_PROT_READ, UC_PROT_WRITE,
    )
    from unicorn.arm_const import (
        UC_CPU_ARM_926, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_CPSR,
        UC_ARM_REG_LR, UC_ARM_REG_SPSR,
    )
    records, entry = decode(path.read_bytes())
    payload = sum(len(data) for _, data in records)
    print(f"{path.name}: {len(records)} records, {payload} payload bytes, entry {entry:#x}")
    require(path.stem in PROFILES and entry == 0, "unsupported stage-1 image")
    other_name, poll, wait, wait_reg, scratch = PROFILES[path.stem]
    m = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    m.ctl_set_cpu_model(UC_CPU_ARM_926)
    m.mem_map(0, 0x200000)
    m.mem_map(0x10000000, 0x200000)
    for addr, data in records:
        m.mem_write(addr, data)
    m.reg_write(UC_ARM_REG_CPSR, 0xd3)
    queue, handoff, other = [], None, []
    if stage2:
        require(allow, "--stage2 requires explicit --probe-board")
        require(stage2.stem == other_name, "mismatched stage-2 image")
        other, handoff = decode(stage2.read_bytes())
        queue = [pack("<B7xIH", 0x12, dst, len(data)) + data for dst, data in other]
        if not no_start:
            queue.append(pack("<B7xIH", 0x14, handoff, 0))
    hist = deque(maxlen=12)
    n = blockno = waits = 0
    jumped = False
    last_ack = None

    def code(u, addr, size, _):
        nonlocal n, blockno, last_ack, jumped, waits
        n += 1
        hist.append(hex(addr))
        if addr == poll + 0x64:
            last_ack = u.reg_read(UC_ARM_REG_R0)
        if addr == poll and blockno < len(queue):
            require(blockno == 0 or last_ack == 0x65, f"record {blockno} not acknowledged")
            u.mem_write(0x04000000, queue[blockno])
            u.mem_write(0x04000002, b"\x01")
            last_ack = None
            blockno += 1
        elif addr == poll and stage2 and no_start and blockno == len(queue):
            require(last_ack == 0x65, "last upload not acknowledged")
            print(f"NO_START: firmware acknowledged all {blockno} writes and remained in stage 1")
            u.emu_stop()
        if stage2 and addr == handoff and not jumped and not (u.reg_read(UC_ARM_REG_CPSR) & 0x20):
            require(blockno == len(other) + 1, "stage 2 entered before all writes completed")
            for dst, data in other:
                require(u.mem_read(dst, len(data)) == data, f"stage 2 differs at {dst:#x}")
            print(f"HANDOFF: {handoff:#x}, {len(other)} writes, "
                  f"{sum(len(data) for _, data in other)} byte-exact bytes, {n} instructions")
            jumped = True
        if jumped and addr == wait:
            waits += 1
            if waits == 32:
                value = int.from_bytes(u.mem_read(wait_reg, 2), "little")
                print(f"WAIT: Thumb PC {addr:#x}, register {wait_reg:#x} = {value:#06x}, "
                      "waiting for bit 15 to clear")
                u.emu_stop()

    def invalid(u, access, addr, size, value, _):
        pc = u.reg_read(UC_ARM_REG_PC)
        print(f"UNMAPPED: type {access}, address {addr:#x}, size {size}, value {value:#x}, PC {pc:#x}")
        page = addr & ~4095
        if allow and page in scratch and access in (UC_MEM_READ_UNMAPPED, UC_MEM_WRITE_UNMAPPED):
            u.mem_map(page, 4096, UC_PROT_READ | UC_PROT_WRITE)
            return True
        return False

    def interrupt(u, intno, _):
        resume = u.reg_read(UC_ARM_REG_PC)
        old = u.reg_read(UC_ARM_REG_CPSR)
        require(jumped and path.stem == "ZZZLP1" and intno == 2 and resume == 0x1000039c,
                f"unsupported exception {intno} at {resume:#x}")
        require(u.mem_read(8, 4) == b"\x18\xf0\x9f\xe5", "guest SVC vector missing")
        # Dispatch the guest's installed low-vector SVC; don't fake its return.
        u.reg_write(UC_ARM_REG_CPSR, (old & ~0x3f) | 0x93)
        u.reg_write(UC_ARM_REG_LR, resume)
        u.reg_write(UC_ARM_REG_SPSR, old)
        u.reg_write(UC_ARM_REG_PC, 8)
        print("SVC: dispatched through guest vector 0x8")

    m.hook_add(UC_HOOK_INTR, interrupt)
    m.hook_add(UC_HOOK_CODE, code)
    m.hook_add(UC_HOOK_MEM_UNMAPPED, invalid)
    try:
        m.emu_start(entry, 0xffffffff, count=count)
    except UcError as exc:
        print(f"STOP: {exc}")
    print(f"STOP: {n} instructions, PC {m.reg_read(UC_ARM_REG_PC):#x}; tail {' '.join(hist)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-board", action="store_true", help="enable scratch MMIO and mailbox model")
    parser.add_argument("--stage2", type=Path)
    parser.add_argument("--no-start", action="store_true", help="withhold the stage-2 jump command")
    parser.add_argument("--count", type=int, default=7_000_000)
    parser.add_argument("stage1", type=Path)
    args = parser.parse_args()
    if args.count < 1 or (args.stage2 and not args.probe_board) or (args.no_start and not args.stage2):
        parser.error("positive count and explicit --probe-board for --stage2 are required")
    run(args.stage1, args.count, args.probe_board, args.stage2, args.no_start)
