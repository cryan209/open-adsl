"""Run the original Gx1x2230.R04 PowerPC wrapper to its first timer wait."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from struct import unpack_from

from .zimg import unpack_zimg

RELOCATED = 0x300000
TIMER_WAIT = 0x3005c8


def run_wrapper(raw: bytes, *, board_selector: int = 0x20) -> bytes:
    """Verify native decompression; no timer IRQ or main application is run."""
    from unicorn import Uc, UC_ARCH_PPC, UC_MODE_32, UC_MODE_BIG_ENDIAN, UC_HOOK_CODE
    from unicorn.ppc_const import UC_PPC_REG_0, UC_PPC_REG_1, UC_PPC_REG_3, UC_PPC_REG_PC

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
    vm.mem_write(app.load_base, raw)
    vm.mem_map(0x02200000, 0x4000)
    vm.mem_map(0x03000000, 0x1000)
    vm.mem_write(0x03000000, bytes([board_selector]))
    vm.reg_write(UC_PPC_REG_1, 0x7ff000)
    vm.reg_write(UC_PPC_REG_3, app.load_base)
    special = {638: 0x02200000}
    reached = False

    def step(_, pc, _size, _user):
        nonlocal reached
        if pc == TIMER_WAIT:
            reached = True
            vm.emu_stop()
            return
        word = int.from_bytes(vm.mem_read(pc, 4), "big")
        op = word & 0xfc0007ff
        spr = ((word >> 16) & 31) | ((word >> 6) & 992)
        if op not in (0x7c0002a6, 0x7c0003a6) or spr not in (638, 80, 81, 560, 568, 22):
            return
        gpr = UC_PPC_REG_0 + ((word >> 21) & 31)
        if op == 0x7c0003a6:
            special[spr] = vm.reg_read(gpr)
        else:
            vm.reg_write(gpr, special.get(spr, 0))
        vm.reg_write(UC_PPC_REG_PC, pc + 4)

    # Guest bzip code is unhooked; only the MPC8xx startup instructions are shimmed.
    vm.hook_add(UC_HOOK_CODE, step, begin=RELOCATED + 0x300, end=TIMER_WAIT)
    vm.hook_add(UC_HOOK_CODE, step, begin=RELOCATED + 0x6d14, end=RELOCATED + 0x6d14)
    vm.emu_start(app.entry, 0x7fff00, count=850_000_000)
    if not reached or vm.reg_read(UC_PPC_REG_3) != 0:
        raise ValueError(f"native expansion did not reach its wait: PC={vm.reg_read(UC_PPC_REG_PC):#x}")
    got = bytes(vm.mem_read(destination, len(app.payload)))
    if got != app.payload:
        raise ValueError("native expansion differs from the Python bzip2 decoder")
    return got


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        data = run_wrapper(args.image.read_bytes())
    except (OSError, ValueError, ImportError) as exc:
        parser.error(str(exc))
    print(f"Guest bzip2 byte-match: {len(data)} bytes at 0x1100, SHA256 {sha256(data).hexdigest()}")
    print(f"Stopped at first timer wait, PPC PC={TIMER_WAIT:#x}; application not started")


if __name__ == "__main__":
    main()
