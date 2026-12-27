"""Run the original Gx1x2230.R04 PowerPC wrapper through installation and application entry."""
from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

from .host_boot import Exceptions, HostStartup, reset, startup
from .zimg import unpack_zimg

RELOCATED = 0x300000
TIMER_WAIT = 0x3005c8


@dataclass(frozen=True)
class Handoff:
    payload: bytes
    entry: int
    stack: int
    reloads: tuple[int, ...]
    outputs: tuple[int, ...]
    host: HostStartup | None


def run_wrapper(raw: bytes, *, board_selector: int = 0x20) -> bytes:
    return boot_wrapper(raw, board_selector=board_selector).payload


def boot_wrapper(raw: bytes, *, board_selector: int = 0x20, boot: bytes | None = None,
                 board_config: int | None = None, monitor_input: bytes = b"",
                 startup_cfg: bytes | None = None, mac: bytes | None = None) -> Handoff:
    """Run both native decrementer handlers at the wrapper's wait loops."""
    from unicorn import Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE
    from unicorn.ppc_const import UC_PPC_REG_0, UC_PPC_REG_1, UC_PPC_REG_3, UC_PPC_REG_PC

    if mac is not None and (len(mac) != 6 or mac[0] & 1 or not any(mac)):
        raise ValueError("expected a six-byte unicast MAC")
    if (startup_cfg is not None or mac is not None) and boot is None:
        raise ValueError("flash provisioning requires the R01 boot image")
    if monitor_input and boot is None:
        raise ValueError("monitor input requires the R01 boot image")
    if board_config is not None and (boot is None or board_config not in range(4)):
        raise ValueError("board config requires a boot image and a value from 0 to 3")
    app = unpack_zimg(raw)
    # Profile is deliberately tied to the inspected wrapper, not just its name.
    if (app.version, app.load_base, app.entry, app.compressed_offset,
            sha256(raw[0x100:app.compressed_offset]).hexdigest()) != (
            "Gx1x2230.R04", 0x270000, 0x270104, 0x7db8, "5845b95a0291f091742994e688bbac1fc1cd06052e413c6fea861319ac701922"):
        raise ValueError("PowerPC startup probe only supports the inspected R04 wrapper")
    destination = unpack_from(">I", raw, 0x94)[0] + 0x1000
    if destination != 0x1100:
        raise ValueError("unexpected expansion address")

    vm = Uc(UC_ARCH_PPC, UC_MODE_32 | UC_MODE_BIG_ENDIAN)
    vm.mem_map(0, 0x800000)
    vm.mem_map(0x02200000, 0x4000)
    vm.mem_map(0x03000000, 0x1000)
    vm.mem_write(0x03000000, bytes([board_selector]))
    special = {638: 0x02200000}
    exceptions = Exceptions(vm)
    waits = (TIMER_WAIT, 0x300640)
    outputs = []
    reloads = []

    def step(_, pc, _size, _user):
        word = int.from_bytes(vm.mem_read(pc, 4), "big")
        op = word & 0xfc0007ff
        spr = ((word >> 16) & 31) | ((word >> 6) & 992)
        if op not in (0x7c0002a6, 0x7c0003a6) or spr not in (638, 80, 81, 560, 568, 22, 158, 149, 784, 792, 793, 794):
            return
        gpr = UC_PPC_REG_0 + ((word >> 21) & 31)
        if op == 0x7c0003a6:
            value = vm.reg_read(gpr)
            if spr == 638:
                # IMMR writes relocate the internal registers but do not
                # replace the read-only part/mask number in the low half.
                value = (value & 0xffff0000) | (special[spr] & 0xffff)
            special[spr] = value
        else:
            vm.reg_write(gpr, special.get(spr, 0))
        vm.reg_write(UC_PPC_REG_PC, pc + 4)

    def board_read(cpu, access, address, width, value, data):
        cpu.mem_write(address, bytes([board_selector]).ljust(width, b"\0"))

    def board_write(cpu, access, address, width, value, data):
        outputs.append(value)

    from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
    vm.hook_add(UC_HOOK_MEM_READ, board_read, begin=0x03000000, end=0x03000000)
    vm.hook_add(UC_HOOK_MEM_WRITE, board_write, begin=0x03000000, end=0x03000000)
    if boot is None:
        vm.mem_write(app.load_base, raw)
        vm.reg_write(UC_PPC_REG_1, 0x7ff000)
        vm.reg_write(UC_PPC_REG_3, app.load_base)
    else:
        peripherals = reset(vm, boot, exceptions, raw, app, board_config, step, monitor_input, startup_cfg, mac)
        outputs.clear()
    # Guest bzip code is unhooked; only the MPC8xx startup instructions are shimmed.
    vm.hook_add(UC_HOOK_CODE, step, begin=RELOCATED + 0x300, end=0x300784)
    vector_hook = vm.hook_add(UC_HOOK_CODE, step, begin=0x900, end=0x974)
    vm.hook_add(UC_HOOK_CODE, step, begin=RELOCATED + 0x6d14, end=RELOCATED + 0x6d14)
    vm.emu_start(app.entry, TIMER_WAIT, count=850_000_000)
    if vm.reg_read(UC_PPC_REG_PC) != TIMER_WAIT or vm.reg_read(UC_PPC_REG_3) != 0:
        raise ValueError(f"native expansion did not reach its wait: PC={vm.reg_read(UC_PPC_REG_PC):#x}")
    got = bytes(vm.mem_read(destination, len(app.payload)))
    if got != app.payload:
        raise ValueError("native expansion differs from the Python bzip2 decoder")
    entry = unpack_from(">I", raw, 0x98)[0]
    for i, wait in enumerate(waits):
        if vm.reg_read(UC_PPC_REG_PC) != wait or vm.mem_read(0x306e84, 4) != b"\0\0\0\1":
            raise ValueError(f"expected armed timer at {wait:#x}, PC={vm.reg_read(UC_PPC_REG_PC):#x}")
        # Expiration timing is modeled. The native vector clears the
        # latch, reloads DEC and executes rfi back to the interrupted load.
        exceptions.post(0x900, wait)
        vm.emu_start(exceptions.STUB, wait, count=100)
        if vm.reg_read(UC_PPC_REG_PC) != wait or vm.mem_read(0x306e84, 4) != bytes(4):
            raise ValueError("decrementer handler did not release wait")
        reloads.append(special[22])
        vm.emu_start(wait, waits[i+1] if not i else entry, count=20_000_000)
    if vm.reg_read(UC_PPC_REG_PC) != entry:
        raise ValueError(f"wrapper stopped at {vm.reg_read(UC_PPC_REG_PC):#x}")
    installed = bytes(vm.mem_read(destination - 0x1000, len(got)))
    if installed != got:
        raise ValueError("guest copy differs from staging buffer")
    stack = vm.reg_read(UC_PPC_REG_1)
    wrapper_outputs = tuple(outputs)
    host = None
    if boot is not None:
        vm.hook_add(UC_HOOK_CODE, step, begin=0x2000, end=0x2610)
        vm.hook_del(vector_hook)
        # R04 accepts IMMR low word 0x2100 with CPM revision 0x65 or
        # 0x2101 with 0x67. Model the latter for the ATM microcode loader.
        special[638] = 0x02202101
        vm.mem_write(0x02203cb0, b"\0\x67")
        vm.hook_add(UC_HOOK_CODE, step, begin=0x25544, end=0x25544)
        host = startup(vm, entry, boot, exceptions, installed, board_config, board_selector, peripherals)
    return Handoff(installed, entry, stack, tuple(reloads), wrapper_outputs, host)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--boot", type=Path, help="start at the Bxxxx110.R01 boot vector and load R04 from simulated flash")
    parser.add_argument("--monitor-roundtrip", action="store_true", help="enter Mboot and return via exit")
    parser.add_argument("--console", action="store_true", help="show the captured SMC1 output as escaped bytes")
    parser.add_argument("--board-config", type=int, choices=range(4))
    parser.add_argument("--board-selector", type=lambda value: int(value, 0), default=0x20)
    args = parser.parse_args()
    try:
        handoff = boot_wrapper(args.image.read_bytes(), board_config=args.board_config,
                               monitor_input=b"mo\rexit\r" if args.monitor_roundtrip else b"",
                               board_selector=args.board_selector, boot=args.boot.read_bytes() if args.boot else None)
        data = handoff.payload
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    if handoff.host:
        print("R01 boot sector relocated, image.exe byte-match at 0x270000, wrapper entry 0x270104")
    print(f"Guest bzip2 byte-match: {len(data)} bytes at 0x1100, SHA256 {sha256(data).hexdigest()}")
    print(f"Installed at 0x100, entry {handoff.entry:#x}, stack {handoff.stack:#x}, reloads {handoff.reloads}")
    if handoff.host:
        print(handoff.host)
        if args.console:
            print(bytes(handoff.host.console.output))
        if upload := handoff.host.upload:
            print(f"Slot {upload.slot}, batches {upload.batches}, settings {upload.settings}")


if __name__ == "__main__":
    main()
