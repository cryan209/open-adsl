"""Execute the R04 slot 1 ARM diagnostic up to the on-chip ROM handoff."""
from dataclasses import dataclass
from struct import unpack_from

from .modem import MAILBOX
from .sachem import SELECTOR

ROM = 0x02000000
ROM_SIZE = 0x1ac


@dataclass(frozen=True)
class Diagnostic:
    mailbox: bytes
    handoff: int
    signature: int
    expected: int

    @property
    def status(self):
        return self.mailbox[1]


def diagnose(image, mailbox, *, selector=0x7c, rom=None):
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
    from unicorn import arm_const as arm

    if len(image) != 0x444 or len(mailbox) != 512 or selector not in (0x7a, 0x7c):
        raise ValueError("expected slot 1 diagnostic, 512-byte mailbox and known selector")
    if rom is None:
        blank = bytearray(ROM_SIZE)
        blank[SELECTOR - ROM] = selector
        rom = bytes(blank)
    if len(rom) < ROM_SIZE or rom[SELECTOR - ROM] != selector:
        raise ValueError("boot ROM prefix too short or inconsistent with selector")
    cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_926)
    cpu.mem_map(0, 0x200000)
    for base in (ROM, MAILBOX, 0x8c000000, 0xa0000000):
        cpu.mem_map(base, 4096)
    cpu.mem_write(0, image)
    cpu.mem_write(MAILBOX, mailbox)
    cpu.mem_write(ROM, rom[:ROM_SIZE])
    cpu.reg_write(arm.UC_ARM_REG_CPSR, 0xd3)
    cpu.emu_start(4, 0x184, count=10000)
    if cpu.reg_read(arm.UC_ARM_REG_PC) != 0x184:
        raise RuntimeError("diagnostic missed ROM signature comparison")
    signature = cpu.reg_read(arm.UC_ARM_REG_R0)
    expected = cpu.reg_read(arm.UC_ARM_REG_R7)
    entry = unpack_from("<I", image, 0x3e0)[0]
    cpu.emu_start(0x184, entry & ~1, count=40_000_000)
    if cpu.reg_read(arm.UC_ARM_REG_PC) != entry & ~1:
        raise RuntimeError(f"diagnostic stopped at {cpu.reg_read(arm.UC_ARM_REG_PC):#x}")
    return Diagnostic(bytes(cpu.mem_read(MAILBOX, 512)), entry, signature, expected)
