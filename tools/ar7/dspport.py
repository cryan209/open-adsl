"""The router's window onto its DSP: 16 MB at 0x01000000, moved by the word at 0x02000000."""

WINDOW, SELECT = 0x01000000, 0x02000000
REGIONS = 0x00000000, 0x80000000        # Program and data memory.
SIZE = 0x40000
RAISED, CLEAR = 0x020007A0, 0x020007A4  # The DSP's interrupt to the router, one bit a cause.


class DspPort:
    """Until `cpu` is set, the driver sees plain memory; then the running DSP's.

    `interrupt(on)` drives the DSP's line to the interrupt controller and
    `on_write(address, size, value)` sees each write to a running DSP."""

    def __init__(self, interrupt, on_write=lambda *_: None):
        self.interrupt, self.on_write, self.cpu = interrupt, on_write, None
        self.private = set()    # Words of data memory that a running DSP does not see.
        self.reset()

    def reset(self):
        self.cpu, self.raised, self.select = None, 0, 0
        self.memory = {base: bytearray(SIZE) for base in REGIONS}
        self.registers = {}

    def signal(self, causes):
        self.raised |= causes
        self.interrupt(bool(self.raised))

    def place(self, address):
        memory, at = self.memory.get(address & 0xFF000000), address & 0xFFFFFF
        return (None, at) if at >= SIZE else (memory, at)

    def shared(self, address):
        return self.cpu and address >> 24 == 0x80 and address & ~3 not in self.private

    def byte(self, address):
        """A byte of the running DSP; 0 where neither side has written, or its value is unknown."""
        try:
            return self.cpu.guest_byte(address) or 0
        except ValueError:
            return 0

    def read(self, offset, size):
        address = self.select | offset
        memory, at = self.place(address)
        if memory is None:
            return self.raised if address == RAISED else self.registers.get(address, 0)
        if self.shared(address):
            return int.from_bytes(bytes(self.byte(address + i) for i in range(size)), "little")
        return int.from_bytes(memory[at:at + size], "little")

    def write(self, offset, size, value):
        address = self.select | offset
        memory, at = self.place(address)
        if address == CLEAR:
            self.raised &= ~value
            self.interrupt(bool(self.raised))
        elif memory is None:
            self.registers[address] = value
        elif self.shared(address):
            data = (value & (1 << 8 * size) - 1).to_bytes(size, "little")
            self.cpu.ram_bytes.update((address + i, b) for i, b in enumerate(data))
            self.on_write(address, size, value)
        else:
            memory[at:at + size] = (value & (1 << 8 * size) - 1).to_bytes(size, "little")


class Select:
    """The registers at 0x02000000."""

    def __init__(self, port):
        self.port, self.values = port, {}

    def read(self, offset, size):
        return self.values.get(offset, 0)

    def write(self, offset, size, value):
        self.values[offset] = value
        if offset == 0:
            self.port.select = value & 0xFF000000
