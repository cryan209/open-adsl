"""Boot the M1122 2230 slot-1 ARM firmware and clock its own RTOS and UART."""
from argparse import ArgumentParser
from collections import deque
from hashlib import sha256
from pathlib import Path
from struct import pack

from .ghs import LATE_SLOT1, late_slot1
from .modem_dsp import BASE, SIZE, Sachem
from .sachem import CONTROL, SELECTOR

IDLE = 0x347A8  # Back edge of the lowest-priority task, after its SVC returns.
MAILBOX = 0x04000000
HOST_IRQ = 1
DSP_IRQ = 0x40
INTC = 0x80000000
TIMER = 0x84000100
UART = 0x90000000
TIMER_IRQ = 0x20
UART_IRQ = 0x8000


class Modem:
    """One persistent CPU. The only injected events are hardware interrupts.

    Stop on a return to the idle task rather than spinning or bypassing a
    guest wait. Time is in timer expirations, not host or wall-clock time.
    """

    def __init__(self, image, *, selector=0x7C, mailbox=None):
        if selector not in (0x7A, 0x7C):
            raise ValueError("unknown serial controller selector")
        self.host_link = None
        self.selector = selector
        self.output_events = []
        self.ticks = self.svcs = self.serial_irqs = 0
        self.rx = deque()
        self.tx = bytearray()
        self.boot(image, mailbox)

    def boot(self, image, mailbox):
        """Reset the ARM and SACHEM after the ROM starts the uploaded image."""
        from unicorn import (Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_INTR, UC_HOOK_INSN_INVALID,
                             UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UC_PROT_READ, UC_PROT_WRITE)
        from unicorn import arm_const as arm

        if sha256(image).hexdigest() != LATE_SLOT1:
            raise ValueError("expected the 2230 slot 1 SACHEM image")
        self.arm = arm
        self.rx.clear()
        self.dsp = Sachem()
        self.enabled = self.pending = 0
        self.cpu = cpu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_926)
        cpu.mem_map(0, 0x100000)
        cpu.mem_write(0, image)
        cpu.reg_write(arm.UC_ARM_REG_CPSR, 0xD3)
        cpu.mem_map(BASE, SIZE, UC_PROT_READ | UC_PROT_WRITE)
        for base in (0x101000, SELECTOR, MAILBOX, INTC, TIMER, UART,
                     0x94000000, 0xA0000000):
            cpu.mem_map(base & ~0xFFF, 0x1000, UC_PROT_READ | UC_PROT_WRITE)
        if mailbox is not None:
            if len(mailbox) != 512:
                raise ValueError("expected a 512-byte host mailbox")
            cpu.mem_write(MAILBOX, mailbox)
        cpu.mem_write(SELECTOR, bytes([self.selector]))
        cpu.hook_add(UC_HOOK_INTR, self._svc)
        cpu.hook_add(UC_HOOK_INSN_INVALID, self._alignment)
        cpu.hook_add(UC_HOOK_MEM_READ, self._read, begin=0x100000, end=0xFFFFFFFF)
        cpu.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=0x100000, end=0xFFFFFFFF)
        # Word zero identifies the image. +4 is its ARM reset branch.
        self._run(4)

    @property
    def pc(self):
        return self.cpu.reg_read(self.arm.UC_ARM_REG_PC)

    def _run(self, start):
        from unicorn import UcError

        try:
            # The 256-tone channel calculation includes software floating point
            # and a complete FEQ bank upload in one DSP interrupt.
            heavy = (self.dsp.window_size >= 256 or self.dsp.word(0x168) & 1
                     or self.dsp.word(0x118) & 4 and len(self.dsp.rx_fifo) > 16)
            budget = 100_000_000 if self.pending == DSP_IRQ and heavy else 5_000_000
            self.cpu.emu_start(start, IDLE, count=budget)
        except UcError as exc:
            raise RuntimeError(f"ARM stopped at {self.pc:#x}: {exc}") from exc
        if self.pc != IDLE:
            raise RuntimeError(f"guest did not reach idle within budget: PC={self.pc:#x}")

    def _enter(self, mode, lr):
        # Bank SP/LR by changing mode first; the guest vector saves the
        # remaining registers and restores CPSR from SPSR on exception exit.
        c, a = self.cpu, self.arm
        saved = c.reg_read(a.UC_ARM_REG_CPSR)
        c.reg_write(a.UC_ARM_REG_CPSR, (saved & ~0x3F) | 0x80 | mode)
        c.reg_write(a.UC_ARM_REG_SPSR, saved)
        c.reg_write(a.UC_ARM_REG_LR, lr)

    def _alignment(self, cpu, _):
        # Thumb BX PC at 0x3aaea switches to ARM. Some Unicorn builds
        # leave bit 1 set and fault halfway into the first ARM instruction.
        # Align the fetch; execute that instruction, not a replacement.
        if self.pc != 0x3AAEE or cpu.reg_read(self.arm.UC_ARM_REG_CPSR) & 0x20:
            return False
        cpu.reg_write(self.arm.UC_ARM_REG_PC, self.pc & ~3)
        return True

    def _svc(self, cpu, number, _):
        pc = self.pc
        if (number != 2 or not cpu.reg_read(self.arm.UC_ARM_REG_CPSR) & 0x20
                or cpu.mem_read(pc - 2, 2) != b"\x99\xdf"):
            raise RuntimeError(f"unsupported ARM exception {number} at {pc:#x}")
        self.svcs += 1
        self._enter(0x13, pc)
        cpu.reg_write(self.arm.UC_ARM_REG_PC, 8)

    def _interrupt(self, source):
        if self.pc != IDLE or self.cpu.reg_read(self.arm.UC_ARM_REG_CPSR) & 0x80:
            raise RuntimeError("ARM is not waiting with IRQs enabled")
        if not self.enabled & source:
            raise RuntimeError(f"masked SACHEM IRQ {source:#x}")
        self.pending = source
        self._enter(0x12, self.pc + 4)
        self._run(0x18)
        if self.pending:
            raise RuntimeError(f"unacknowledged SACHEM IRQ {source:#x}")

    def _read(self, cpu, _kind, address, width, _value, _):
        # The firmware's 0x578c uses unaligned word loads followed by UXTB.
        if MAILBOX <= address < MAILBOX + 0x202 and width in (1, 4):
            return
        if (address == SELECTOR and width in (1, 2)) or (address == CONTROL and width == 4):
            return
        if BASE <= address < BASE + SIZE and width == 2:
            cpu.mem_write(address, pack("<H", self.dsp.read(address - BASE)))
            return
        if width != 4:
            raise RuntimeError(f"unsupported {width}-byte read at {address:#x}, PC={self.pc:#x}")
        if address == INTC:
            value = self.pending & self.enabled
        elif address == INTC + 8:
            value = self.enabled
        elif address == TIMER + 4:
            value = 0  # Expiration, acknowledged by the handler at 0x258.
        elif address == UART and self.rx:
            value = self.rx.popleft()
        elif self.selector == 0x7C and address == UART + 0x14:
            value = 0x60 | bool(self.rx)  # transmitter empty, no line errors
        elif self.selector == 0x7C and address == UART + 0x20:
            value = 0 if self.rx else 8
        elif self.selector == 0x7A and address == UART + 0x18:
            value = 0x80 if self.rx else 0x90
        elif self.selector == 0x7A and address == UART + 4:
            value = 0
        else:
            raise RuntimeError(f"unsupported device read at {address:#x}, PC={self.pc:#x}")
        cpu.mem_write(address, pack("<I", value))

    def _write(self, cpu, _kind, address, width, value, _):
        if (MAILBOX <= address < MAILBOX + 0x202 and width == 1
                or 0x101000 <= address < 0x101200 and width == 2
                or address in (0x101FF8, 0x101FFC) and width == 4):
            return
        if BASE <= address < BASE + SIZE and width == 2:
            self.dsp.write(address - BASE, value)
            return
        if width != 4:
            raise RuntimeError(f"unsupported {width}-byte write at {address:#x}, PC={self.pc:#x}")
        if address == INTC + 8:
            self.enabled |= value
        elif address == INTC + 12:
            self.enabled &= ~value
            self.pending &= ~value
        elif address == UART:
            # With DLAB set, offset zero holds the baud divisor, not TX data.
            if self.selector == 0x7A or not cpu.mem_read(UART + 12, 1)[0] & 0x80:
                self.tx.append(value & 255)
        elif address == 0x94000010 and value in (0, 0x8000):
            # Latched output toggled by 0x67d0 and 0x67e0. Pin function unknown.
            self.output_events.append((self.ticks, value))
        elif address not in (CONTROL, TIMER, TIMER + 8, 0x94000000, 0x94000014, 0xA0000000,
                              UART + 4, UART + 8, UART + 12, UART + 16, UART + 20):
            raise RuntimeError(f"unsupported device write at {address:#x}, PC={self.pc:#x}")

    def advance(self, ticks=1):
        if ticks < 0:
            raise ValueError("negative tick count")
        for _ in range(ticks):
            if self.host_link is None or self.host_link.arm_running:
                self._interrupt(TIMER_IRQ)
            self.ticks += 1
            if self.host_link is not None:
                self.host_link.step(self)

    def activate(self):
        """Issue host mailbox command 3 via the guest's IRQ handler at 0x54d8."""
        command = self.cpu.mem_read(MAILBOX, 1)[0]
        if command == 0:
            # Standalone probes have no running host.
            self.cpu.mem_write(MAILBOX, b"\x03")
        elif command != 3:
            raise RuntimeError(f"unexpected pending host command {command:#x}")
        self._interrupt(HOST_IRQ)

    def wait_logger(self, limit=1000):
        for _ in range(limit):
            if self.dsp.window_size:
                break
            self.advance()
        if not self.dsp.window_size:
            raise RuntimeError(f"logger not armed after {limit} timer interrupts")
        return self.dsp.window_size

    def receive(self, samples):
        self.dsp.measure(samples)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x128):
            raise RuntimeError("guest did not consume the SACHEM completion")

    def receive_eoc(self, even, odd):
        self.dsp.eoc_rx.append(even | odd << 8)
        if self.dsp.word(0x142) & 2:
            self.drain_eoc()

    def drain_eoc(self):
        if self.dsp.eoc_rx:
            self.dsp.training_event(0x140, 2)
            self._interrupt(DSP_IRQ)
            if self.dsp.eoc_rx:
                raise RuntimeError("guest did not drain EOC FIFO")

    def transmit_eoc(self):
        if not self.dsp.eoc_tx:
            return None
        word = self.dsp.eoc_tx.popleft()
        if not self.dsp.eoc_tx:
            self.dsp.training_event(0x140, 4)
            self._interrupt(DSP_IRQ)
        return word & 255, word >> 8

    def statistics_irq(self, errors, *, rx_cells=(0, 0)):
        self.dsp.training_event(0x148, 16)
        # The PM handler checks for received cells to detect extended LCD.
        samples = ((0x540c, rx_cells[0]), (0x5408, rx_cells[1]), (0x541a, errors))
        for reg, value in samples:
            self.dsp._store(reg, value)
        try:
            self._interrupt(DSP_IRQ)
        finally:
            for reg, _ in samples:
                self.dsp._store(reg, 0)
        if self.dsp.word(0x148):
            raise RuntimeError("guest did not consume statistics interrupt")

    def segue_complete(self, status):
        self.dsp.training_event(status, 4)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(status) or self.dsp.word(status + 2) & 4:
            raise RuntimeError(f"guest did not retire SEGUE interrupt at {status:#x}")

    def sequence_complete(self):
        self.dsp.training_event(0x168, 1)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x168):
            raise RuntimeError("guest did not consume TX sequence completion")

    def rate1_complete(self):
        self.dsp.training_event(0x128, 128)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x12a) & 128 or self.dsp.word(0x206) != 0x8000:
            raise RuntimeError("guest failed to reload the R-RATES1 counter")
        self.sequence_complete()

    def medley_complete(self, snr):
        from .training_bigi import error_words

        for k in range(256):
            for offset, value in error_words(k, 64, snr.get(k)):
                self.dsp._store(offset, value)
        self.dsp.sampled.clear()
        self.dsp.training_event(0x128, 128)
        self._interrupt(DSP_IRQ)

    def analysis_event(self):
        self.dsp.training_event(0x138, 1)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x138):
            raise RuntimeError("guest did not consume analysis event")

    def start_reverb_measurement(self):
        self.dsp.training_event(0x138, 1)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x138) or self.dsp.word(0xe0e) != 0x5008:
            raise RuntimeError("guest did not start REVERB power measurement")

    def complete_reverb_measurement(self, powers):
        self.dsp.publish_power(powers)
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x128) or not self.dsp.power_reads:
            raise RuntimeError("guest did not consume REVERB power measurement")

    def transmit_complete(self):
        """Signal completion after the last phase sample has left the line."""
        self.dsp.finish_tx()
        self._interrupt(DSP_IRQ)
        if self.dsp.word(0x138):
            raise RuntimeError("guest did not consume TX completion")

    def receive_words(self, words):
        """Deliver demapped RX halfwords through the original guest interrupt."""
        self.dsp.queue_rx(words)
        self._interrupt(DSP_IRQ)
        if self.dsp.rx_fifo or self.dsp.word(0x118):
            raise RuntimeError("guest did not drain the RX FIFO")

    def serial(self, data):
        """Deliver UART bytes; return only bytes written by the guest during this call."""
        start = len(self.tx)
        for offset in range(0, len(data), 16):
            self.rx.extend(data[offset:offset + 16])
            self._interrupt(UART_IRQ)
            self.serial_irqs += 1
            if self.rx:
                raise RuntimeError("UART interrupt returned with pending bytes")
        return bytes(self.tx[start:])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("rom", type=Path)
    parser.add_argument("--selector", type=lambda s: int(s, 0), default=0x7C)
    parser.add_argument("--ticks", type=int, default=20)
    parser.add_argument("--serial", type=bytes.fromhex, help="host bytes in hex, delivered after boot")
    parser.add_argument("--host-upload", action="store_true",
                        help="run the R04 PPC uploader with slot 1 inputs before ARM reset")
    args = parser.parse_args()
    try:
        raw = args.rom.read_bytes()
        if args.host_upload:
            from .host_upload import trace_upload
            upload = trace_upload(raw, strap=0x100, variant=0, selector=args.selector)
            if upload.diagnostic.status != 0x80:
                print("ARM diagnostic 0x82 with placeholder ROM, modeling acknowledgment as 0x80")
            modem = Modem(upload.modem, selector=args.selector, mailbox=upload.mailbox)
        else:
            modem = Modem(late_slot1(raw), selector=args.selector)
        modem.advance(args.ticks)
        if args.serial:
            modem.serial(args.serial)
        print(f"ARM idle PC={modem.pc:#x}; SVCs={modem.svcs}; timer IRQs={modem.ticks}; "
              f"UART IRQs={modem.serial_irqs}")
        print(f"UART TX: {modem.tx.hex(' ')}")
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
