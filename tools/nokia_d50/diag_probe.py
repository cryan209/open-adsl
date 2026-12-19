"""Execute the DMT8A4 TI diagnostics reset prefix offline, stopping on unknowns."""
from argparse import ArgumentParser
from dataclasses import dataclass
from pathlib import Path

from tools.ar7.reset import CPU
from tools.nokia_d50.ti_stm import TiImage, parse

PCR0 = 0x018C0024
PARAMETERS = 0x8001FFF8
RESULT_POINTER = PARAMETERS + 4
PARAMETER_COPY = 0x800074DC
CLOCK_FIELD = 0x800077A8
KNOWN_STOPS = {
    (0x2BA8, "uninitialized/unmapped memory 8001fff8+1"): "ARM bootstrap parameters missing",
    (0xAF78, "unmodeled read 018c0024 (4 bytes)"): "McBSP0 pin control register (PCR0) missing",
    (0x988C, "unmodeled write 01940000=000003c1"): "Timer0 control register (CTL0) missing",
}


def host_parameters(config_6f, config_70, board_flags_first, board_flags_second, port_config):
    """Rebuild the ARM OAM's write at 0x10b970 from explicit board/config inputs.

    The original code samples 0x0040007c twice; keep them separate rather
    than assuming they were simultaneous. The byte inputs are raw values.
    """
    if not all(0 <= b <= 255 for b in (config_6f, config_70, port_config)):
        raise ValueError("configuration values must be bytes")
    if not all(0 <= w <= 0xffffffff for w in (board_flags_first, board_flags_second)):
        raise ValueError("board register readings must be 32-bit values")
    return bytes((0x3f, ((config_6f & 15) << 4) | (config_70 & 15),
                  (board_flags_first & 0x10) | ((board_flags_second & 0x20) << 1),
                  ((port_config >> 4) & 7) or 8))


@dataclass(frozen=True)
class Loaded:
    image: TiImage

    def read_resident(self, address, size):
        for record in self.image.records:
            if record.dest <= address and address + size <= record.end:
                start = address - record.dest
                return record.data[start:start + size]
        raise ValueError(f"uninitialized/unmapped memory {address:08x}+{size:x}")


class ClockProbeCPU(CPU):
    """Optional CLKX fixture limited to the four native PCR0 instructions.

    The C620x manual defines PCR0 reset bits, XIOEN at bit 13 and the
    input pin reading through CLKXP at bit 1 when CLKXM is clear. No
    actual D50 clock rate or other McBSP behavior is implied.
    """

    def word(self, encoded):
        pc = self.pc
        if (pc, encoded) not in ((0xaf78, 0x04980266), (0xaf80, 0x04980274),
                                (0xaf90, 0x02980264), (0xaf98, 0x54980276)):
            return super().word(encoded)
        if self.read(0, 6) != PCR0:
            raise ValueError("clock probe expected PCR0 in A6")
        old = self.ram.get(PCR0, 0)
        if pc in (0xaf78, 0xaf90):
            if old not in (0, 0x2000):
                raise ValueError("unsupported PCR0 mode")
            # Only reflect the injected pin when TX is in GPIO input mode.
            pin = self.cycles % self.clock_period >= self.clock_period // 2
            value = old | (2 if old == 0x2000 and pin else 0)
            bank, register = (1, 9) if pc == 0xaf78 else (0, 5)
            self.loads.append((self.cycles + 5, bank, register, value))
            description = f"clock PCR0 read {value:#06x}"
        elif pc == 0xaf98 and self.read(1, 1):
            description = "predicate false"
        else:
            value = self.read(0, 9) if pc == 0xaf80 else self.read(1, 9)
            if value not in (0x2000, 0):
                raise ValueError("unsupported PCR0 write")
            self.ram[PCR0] = value
            description = f"clock PCR0 write {value:#06x}"
        self.trace.append((pc, encoded, description))
        self.advance(pc + 4, 1, None)


def run(raw, *, parameters=None, clock_period=None, max_packets=250_000):
    """Return stop reason, completed execute packets, and CPU/trace.

    Start at reset PC zero with only the STM records present. An optional
    target-specific four-byte input models the ARM's HPI write; it does not
    model ARM execution or board straps. An optional pin clock fixture
    models only PCR0 in the initial clock-measurement routine.
    """
    image = parse(raw)
    if image.header.label != "12-DIAG":
        raise ValueError("expected a DMT8A4 diagnostics image (12-DIAG)")
    if max_packets < 1:
        raise ValueError("packet budget must be positive")
    if clock_period is not None and clock_period < 2:
        raise ValueError("clock period must be at least two execute cycles")
    cpu = (CPU if clock_period is None else ClockProbeCPU)(Loaded(image))
    if clock_period is not None:
        cpu.clock_period = clock_period
    if parameters is not None:
        if len(parameters) != 4:
            raise ValueError("ARM OAM supplies exactly four parameter bytes")
        cpu.ram_bytes.update((PARAMETERS + i, value) for i, value in enumerate(parameters))
    for completed in range(max_packets):
        try:
            cpu.step()
        except ValueError as error:
            return str(error), completed, cpu
    return "packet budget exhausted", max_packets, cpu


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("image", type=Path)
    p.add_argument("--parameters", type=bytes.fromhex, help="explicit four-byte HPI fixture in memory order")
    p.add_argument("--clock-period", type=int, help="optional synthetic CLKX period in execute cycles")
    p.add_argument("--trace-tail", type=int, default=0, help="print final traced instructions")
    args = p.parse_args()
    try:
        reason, packets, cpu = run(args.image.read_bytes(), parameters=args.parameters,
                                   clock_period=args.clock_period)
    except ValueError as error:
        p.error(str(error))
    visited = {pc for pc, _, _ in cpu.trace}
    for pc, name in ((0, "reset"), (0xb560, "c_int00"), (0xb040, "_auto_init"), (0x25a0, "diagnostics main")):
        if pc in visited:
            print(f"Executed {name} at {pc:#06x}")
    if RESULT_POINTER in cpu.ram:
        print(f"DSP result pointer [{RESULT_POINTER:#010x}] = {cpu.ram[RESULT_POINTER]:#010x}")
    copied = tuple(cpu.ram_bytes.get(PARAMETER_COPY + i) for i in range(4))
    if None not in copied:
        print(f"DSP copied HPI parameters: {bytes(copied).hex(' ')}")
    print(f"Stopped at {cpu.pc:#06x} after {packets} execute packets and {cpu.cycles} cycles: {reason}")
    if boundary := KNOWN_STOPS.get((cpu.pc, reason)):
        print(boundary)
    if args.clock_period is not None:
        print(f"Synthetic CLKX period: {args.clock_period} cycles (not a hardware measurement)")
        if CLOCK_FIELD in cpu.ram:
            print(f"Reported DSP clock field [0x800077a8] = {cpu.ram[CLOCK_FIELD]}")
    if args.trace_tail > 0:
        for pc, word, op in cpu.trace[-args.trace_tail:]:
            print(f"{pc:08x} {word:08x} {op}")


if __name__ == "__main__":
    main()
