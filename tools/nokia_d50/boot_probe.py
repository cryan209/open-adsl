"""Trace the DMT4 ADSP-2183 BDMA bootstrap; stop on the first unmodelled action."""

import argparse
from pathlib import Path

from .adi_flash import parse


REG_NAMES = {0x3fe1: "BIAD", 0x3fe2: "BEAD", 0x3fe3: "BDMA_CONTROL", 0x3fe4: "BWCOUNT"}


def probe(image, limit=96):
    """Model a BDMA-pin boot and completion at IDLE, not cycle timing."""
    flash = {sector.address + off: v for sector in image.sectors
             for off, v in enumerate(sector.data)}
    pm, dm, regs, log = {}, {}, {}, []
    gpr = [None] * 16
    dag = {1: [None] * 16, 2: [None] * 16}
    integer_mac, icntl, mf = False, 0, None
    pending, saved_pc, imask = None, None, 0
    calls = []
    bdma_irq = True  # completion of the automatic reset transfer

    def transfer(start, dest, count, width, words):
        stop = start + count * width
        if stop > 1 << 22 or dest + count > 0x4000:
            raise ValueError("BDMA transfer out of supported range")
        for addr in range(start, stop):
            if addr not in flash:
                raise ValueError(f"unmapped flash byte {addr:#x}")
        for k in range(count):
            pos = start + k * width
            words[dest + k] = int.from_bytes(bytes(flash[pos + j] for j in range(width)), "big")
        space = "PM" if words is pm else "DM"
        log.append(f"BDMA flash [{start:#x},{stop:#x}) -> {space} {dest:04x}..{dest + count - 1:04x} ({count} words)")

    transfer(0, 0, 32, 3, pm)
    pc = 0
    for _ in range(limit):
        a = pc
        if a not in pm:
            return log, f"unmapped PM:{a:04x}"
        op = pm[a]
        pc += 1
        try:
            if 0x400000 <= op <= 0x4fffff:
                gpr[op & 15] = (op >> 4) & 0xffff
            elif op & 0xfc0000 == 0x800000:  # DM immediate address -> group 0
                addr = (op >> 4) & 0x3fff
                if addr >= 0x3800 or addr not in dm or dm[addr] is None:
                    raise ValueError(f"unmodelled DM read {addr:04x}")
                gpr[op & 15] = dm[addr]
            elif op >> 20 == 9 and (op >> 18) & 3 in (0, 1, 2):
                reg = (op >> 4) & 0x3fff
                group = (op >> 18) & 3
                value = (gpr if group == 0 else dag[group])[op & 15]
                if value is None:
                    raise ValueError(f"uninitialised register group {group}:{op & 15}")
                if reg not in REG_NAMES:
                    if reg >= 0x3800:
                        raise ValueError(f"unmodelled DM write {reg:04x}={value:04x}")
                    dm[reg] = value & 0xffff
                    continue
                regs[reg] = value
                if reg == 0x3fe4:
                    if not all(r in regs for r in REG_NAMES) or not value or pending:
                        raise ValueError("incomplete or overlapping BDMA setup")
                    ctrl = regs[0x3fe3]
                    if ctrl & 0x00f6 or regs[0x3fe1] > 0x3fff or regs[0x3fe2] > 0x3fff:
                        raise ValueError(f"unsupported BDMA control/address {ctrl:04x}")
                    start = ((ctrl >> 8) << 14) | regs[0x3fe2]
                    is_dm = bool(ctrl & 1)
                    pending = (start, regs[0x3fe1], value, 2 if is_dm else 3, dm if is_dm else pm)
                    if ctrl & 8:  # context reset: execution held until transfer completes
                        transfer(*pending)
                        pending = None
                        regs[0x3fe4] = 0
                        bdma_irq, saved_pc, imask, pc = True, None, 0, 0
                        calls.clear()
                        log.append(f"PM:{a:04x} BDMA context reset -> PM:0000")
            elif op & 0xfc000f == 0x3c000c:  # IFC immediate
                value = (op >> 4) & 0x3fff
                if value != 8:
                    raise ValueError(f"unmodelled IFC value {value:04x}")
                bdma_irq = False
            elif op & 0xfc000f == 0x3c0003:  # IMASK immediate
                imask = (op >> 4) & 0x3fff
                if imask not in (0, 8) or (imask and bdma_irq):
                    raise ValueError(f"unmodelled IMASK/pending interrupt {imask:04x}")
            elif op & 0xfc000f == 0x3c0004:  # ICNTL immediate
                icntl = (op >> 4) & 0x3fff
                if icntl != 0x17:
                    raise ValueError(f"unmodelled ICNTL value {icntl:04x}")
                log.append(f"PM:{a:04x} ICNTL={icntl:04x}")
            elif op == 0x0c3000:
                integer_mac = True
                log.append(f"PM:{a:04x} integer multiply mode enabled")
            elif 0x340000 <= op <= 0x3bffff:  # DAG immediate loads
                group, reg = (op >> 18) & 3, op & 15
                value = (op >> 4) & 0x3fff
                if reg >= 12:
                    raise ValueError(f"unmodelled DAG register group {group}:{reg}")
                dag[group][reg] = value - 0x4000 if 4 <= reg < 8 and value & 0x2000 else value
            elif op == 0x24980f:
                mf = 0  # MF = AX0 * 0, no accumulation; mode does not affect zero
            elif op & 0xfff000 == 0x0d0000:
                sg, dg = (op >> 8) & 3, (op >> 10) & 3
                sr, dr = op & 15, (op >> 4) & 15
                banks = (gpr, dag[1], dag[2])
                if sg == 3 and sr == 15 and calls:
                    value = calls.pop()
                elif sg < 3 and (sg == 0 or sr < 12):
                    value = banks[sg][sr]
                else:
                    raise ValueError(f"unmodelled register source {sg}:{sr}")
                if dg >= 3 or (dg and dr >= 12):
                    raise ValueError(f"unmodelled register destination {dg}:{dr}")
                banks[dg][dr] = value if value is None else value & 0xffff if dg == 0 else value
            elif op & 0xfff00f == 0x780001:  # DM(I4,M5) = group 0 register
                i4, m5, l4 = (dag[2][r] for r in (0, 5, 8))
                if i4 is None or m5 is None or l4 != 0 or i4 >= 0x3800:
                    raise ValueError("unmodelled addressing for DM(I4,M5) store")
                dm[i4] = gpr[(op >> 4) & 15]  # allow an unknown saved register value
                dag[2][0] = (i4 + m5) & 0x3fff
            elif op == 0x7a3801:
                i4, m5, l4 = (dag[2][r] for r in (0, 5, 8))
                if i4 is None or m5 is None or l4 != 0 or i4 >= 0x3800:
                    raise ValueError("unmodelled addressing for AR=0 / DM(I4,M5)=AX0")
                dm[i4] = gpr[0]
                dag[2][0] = (i4 + m5) & 0x3fff
                gpr[10] = 0
            elif op == 0x028000:  # IDLE; model only the documented BDMA wake
                if not pending or imask != 8 or saved_pc is not None:
                    raise ValueError("IDLE without a modelled BDMA wake")
                transfer(*pending)
                pending = None
                regs[0x3fe4] = 0
                saved_pc, pc = pc, 0x1c
                log.append(f"PM:{a:04x} IDLE -> BDMA vector PM:001c")
            elif op == 0x0a001f:  # unconditional RTI
                if saved_pc is None:
                    raise ValueError("RTI with no modelled interrupt")
                pc, saved_pc = saved_pc, None
            elif op & 0xfc000f == 0x18000f:  # unconditional immediate JUMP
                pc = (op >> 4) & 0x3fff
                log.append(f"PM:{a:04x} JUMP -> PM:{pc:04x}")
            elif op & 0xfc000f == 0x1c000f:  # unconditional immediate CALL
                calls.append(pc)
                pc = (op >> 4) & 0x3fff
                log.append(f"PM:{a:04x} CALL -> PM:{pc:04x}")
            elif op == 0x0a000f:
                if not calls:
                    raise ValueError("RTS with no modelled call")
                pc = calls.pop()
            elif op != 0:
                raise ValueError(f"unsupported instruction {op:06x}")
        except ValueError as exc:
            return log, f"PM:{a:04x}: {exc}"
    return log, f"instruction limit; next PM:{pc:04x}"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("image", type=Path)
    cli.add_argument("--steps", type=int, default=96, choices=range(1, 513), metavar="1..512")
    args = cli.parse_args()
    log, stop = probe(parse(args.image.read_bytes()), args.steps)
    print(*log, f"STOP {stop}", sep="\n")


if __name__ == "__main__":
    main()
