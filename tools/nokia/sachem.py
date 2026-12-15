"""Extract and trace the embedded ARM modem images from Nokia M-series ZIMG."""
from __future__ import annotations
from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from

from .zimg import unpack_zimg

# Guest application is installed at +0x100 by the R04 loader.
HOST_BIAS = 0x100
FIRST_VECTOR = bytes.fromhex("11a000470f0000ea")
SECOND_VECTOR = bytes.fromhex("0da000470b0000ea")


@dataclass(frozen=True)
class ModemImage:
    slot: int
    file_offset: int
    host_address: int
    data: bytes


def modem_images(payload: bytes) -> tuple[ModemImage, ModemImage]:
    """Find the two contiguous images using the PPC descriptor and ARM vectors."""
    pairs = []
    first = payload.find(FIRST_VECTOR)
    while first != -1:
        if first >= 28 and first % 4 == 0:
            ptr, size, repeat, zero, ptr2, size2, repeat2 = unpack_from(">7I", payload, first - 28)
            second = ptr2 - HOST_BIAS
            if (ptr == repeat == first + HOST_BIAS and ptr2 == repeat2 and zero == 0
                    and size >= 32 and size2 >= 32 and second == first + size
                    and second + size2 <= len(payload) and payload.startswith(SECOND_VECTOR, second)):
                pairs.append((ModemImage(1, first, ptr, payload[first:second]),
                              ModemImage(2, second, ptr2, payload[second:second + size2])))
        first = payload.find(FIRST_VECTOR, first + 4)
    if len(pairs) != 1:
        raise ValueError("expected one valid SACHEM image pair")
    return pairs[0]


@dataclass(frozen=True)
class RegisterAccess:
    kind: str
    pc: int
    address: int
    width: int
    value: int | None
    keep_mask: int | None = None


# A trace may let these exact writes fall through to scratch storage; reads never
# get a returned value. No board behavior is inferred from a successful store.
STARTUP_WRITES = (
    (0x8000000c, 4, 0xffff),
    (0xa0000000, 4, 0x8015),
    (0x94000000, 4, 0x0c60),
    (0x84000108, 4, 0x1140),
    (0x84000100, 4, 0x48c0),
)


CONTROL = 0x80000018
SELECTOR = 0x0200001c
SERIAL_A = ((0x9000000c, 4, 0x80), (0x90000000, 4, 6), (0x90000004, 4, 0),
            (0x90000010, 4, 0), (0x9000000c, 4, 3), (0x90000008, 4, 15),
            (0x90000004, 4, 3))
SERIAL_B = ((0x90000014, 4, 1), (0x90000010, 4, 5), (0x9000000c, 4, 0),
            (0x90000008, 4, 0x70))


def trace_arm(image: ModemImage, *, accept_startup_writes: bool = False,
              control_initial: int | None = None, selector: int | None = None,
              budget: int = 1_300_000) -> tuple[RegisterAccess, ...]:
    from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_MODE_LITTLE_ENDIAN,
                         UC_HOOK_INTR, UC_HOOK_MEM_INVALID, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                         UC_MEM_READ_UNMAPPED, UC_MEM_WRITE_UNMAPPED)
    from unicorn.arm_const import (UC_ARM_REG_PC, UC_ARM_REG_CPSR, UC_ARM_REG_R0,
                                   UC_ARM_REG_R1, UC_ARM_REG_LR, UC_ARM_REG_SPSR, UC_CPU_ARM_926)

    if control_initial is not None and (not accept_startup_writes or not 0 <= control_initial <= 0xffffffff):
        raise ValueError("a control seed requires the startup probe and a 32-bit value")
    if selector is not None and (control_initial is None or not 0 <= selector <= 0xff):
        raise ValueError("a selector seed requires a control seed and an 8-bit value")

    vm = Uc(UC_ARCH_ARM, UC_MODE_ARM | UC_MODE_LITTLE_ENDIAN)
    vm.ctl_set_cpu_model(UC_CPU_ARM_926)  # execution surrogate, not a chip ID
    vm.mem_map(0, 0x100000)
    vm.mem_write(0, image.data)
    vm.reg_write(UC_ARM_REG_CPSR, 0xd3)
    out = []
    fault = False
    accepted = 0
    svc_seen = False
    expected = list(STARTUP_WRITES)
    if control_initial is not None:
        cleared = control_initial & ~0x20
        expected.extend(((CONTROL, 4, cleared), (0x80000008, 4, 0x20)))
        if selector is not None:
            expected.extend(((0x8000000c, 4, 0x8000), (0x8000000c, 4, 0x4000)))
            expected.extend(((CONTROL, 4, cleared & ~0x8000), (CONTROL, 4, cleared & ~0xc000)))
            expected.extend(SERIAL_B if selector == 0x7a else SERIAL_A)
    if accept_startup_writes:
        for page in sorted({a & ~0xfff for a, _, _ in expected}):
            vm.mem_map(page, 0x1000)
    if control_initial is not None:
        vm.mem_write(CONTROL, pack("<I", control_initial))
    if selector is not None:
        vm.mem_map(SELECTOR & ~0xfff, 0x1000)
        vm.mem_write(SELECTOR, bytes((selector,)))

    def append(kind, address, width, value=None):
        out.append(RegisterAccess(kind, vm.reg_read(UC_ARM_REG_PC), address, width, value))

    def invalid(_, access, address, width, value, _data):
        nonlocal fault
        fault = True
        if access == UC_MEM_WRITE_UNMAPPED:
            append("unmapped write", address, width, value)
        elif access == UC_MEM_READ_UNMAPPED:
            append("unmapped read", address, width)
        else:
            append("unmapped fetch", address, width)
        return False

    def read(_, _access, address, width, _value, _data):
        pc = vm.reg_read(UC_ARM_REG_PC)
        if ((address, width) == (CONTROL, 4) and control_initial is not None
                or (address, width) == (SELECTOR, 1) and selector is not None):
            append("scratch read", address, width, int.from_bytes(vm.mem_read(address, width), "little"))
            return
        # Thumb LDR/ANDS/STR: the next two native instructions clear bits in the read value.
        keep = (vm.reg_read(UC_ARM_REG_R1) if address == 0x80000018
                and vm.mem_read(pc, 6) == bytes.fromhex("826911408161") else None)
        out.append(RegisterAccess("unmodelled read", pc, address, width, None, keep))
        vm.emu_stop()

    def write(_, _access, address, width, value, _data):
        nonlocal accepted
        candidate = (address, width, value)
        if accepted < len(expected) and candidate == expected[accepted]:
            append("startup write", *candidate)
            accepted += 1
        else:
            append("unexpected write", *candidate)
            vm.emu_stop()

    def exception(_, number, _data):
        nonlocal svc_seen
        pc = vm.reg_read(UC_ARM_REG_PC)
        cpsr = vm.reg_read(UC_ARM_REG_CPSR)
        # Unicorn reports Thumb SVC after advancing PC, but does not model
        # the exception entry itself. Dispatch the native vector, not a shimmed reply.
        if (number != 2 or not cpsr & 0x20 or pc < 2 or svc_seen
                or vm.mem_read(pc - 2, 2) != b"\x99\xdf"):
            out.append(RegisterAccess("unsupported exception", pc, 0, 0, number))
            vm.emu_stop()
            return
        frame = vm.reg_read(UC_ARM_REG_R0)
        if frame >= 0x100000 - 28:
            out.append(RegisterAccess("unsupported exception frame", pc, frame, 0, None))
            vm.emu_stop()
            return
        call = int.from_bytes(vm.mem_read(frame + 12, 4), "little")
        out.append(RegisterAccess("guest SVC", pc - 2, 8, 0, call))
        svc_seen = True
        vm.reg_write(UC_ARM_REG_CPSR, (cpsr & ~0x3f) | 0x93)
        vm.reg_write(UC_ARM_REG_SPSR, cpsr)
        vm.reg_write(UC_ARM_REG_LR, pc)
        vm.reg_write(UC_ARM_REG_PC, 8)

    vm.hook_add(UC_HOOK_MEM_INVALID, invalid)
    if selector is not None:
        vm.hook_add(UC_HOOK_INTR, exception)
        vm.hook_add(UC_HOOK_MEM_READ, read, begin=SELECTOR & ~0xfff, end=SELECTOR | 0xfff)
    if accept_startup_writes:
        vm.hook_add(UC_HOOK_MEM_READ, read, begin=0x80000000, end=0xffffffff)
        vm.hook_add(UC_HOOK_MEM_WRITE, write, begin=0x80000000, end=0xffffffff)
    try:
        # Word zero is a marker. The first actual branch is at +4.
        vm.emu_start(4, 0x100000, count=budget)
    except UcError:
        if not fault:
            raise
    if not fault and (not out or out[-1].kind in ("startup write", "scratch read", "guest SVC")):
        raise ValueError(f"no stop boundary before budget; ARM PC={vm.reg_read(UC_ARM_REG_PC):#x}")
    return tuple(out)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--out-dir", type=Path, help="save the extracted payloads locally")
    parser.add_argument("--trace", action="store_true", help="run the ARM startup probe (Unicorn 2.1)")
    parser.add_argument("--accept-startup-writes", action="store_true")
    parser.add_argument("--control-initial", type=lambda s: int(s, 0), help="explicit bench seed for 0x80000018")
    parser.add_argument("--selector", type=lambda s: int(s, 0), help="explicit bench seed for 0x0200001c")
    args = parser.parse_args()
    if (args.accept_startup_writes or args.control_initial is not None or args.selector is not None) and not args.trace:
        parser.error("probe options require --trace")
    try:
        app = unpack_zimg(args.image.read_bytes())
        for item in modem_images(app.payload):
            print(f"{app.version} slot {item.slot}: host {item.host_address:#x}, "
                  f"offset {item.file_offset:#x}, {len(item.data)} bytes, SHA256 {sha256(item.data).hexdigest()}")
            if args.out_dir:
                with (args.out_dir / f"{app.version}-sachem-{item.slot}.bin").open("xb") as file:
                    file.write(item.data)
            if args.trace:
                for access in trace_arm(item, accept_startup_writes=args.accept_startup_writes,
                                        control_initial=args.control_initial, selector=args.selector):
                    value = "" if access.value is None else f" = {access.value:#x}"
                    if access.keep_mask is not None:
                        value += f"; keep mask {access.keep_mask:#010x}"
                    print(f"  ARM PC {access.pc:#08x}: {access.kind} {access.width}B {access.address:#010x}{value}")
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
