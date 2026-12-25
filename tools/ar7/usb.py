"""The AR7's USB device port, as the DSL-502T's `avalanche_usb` driver uses it.

Worked out from the driver in the AU V1.00B05 image. Registers and on-chip
buffers hold one byte in each 32-bit word. Endpoint 0 carries control
transfers, endpoint 1 bulk data in both directions through rings in RAM, and
endpoint 2 notifications to the host.
"""

NAK, STALL = "NAK", "STALL"             # Handshakes; None is no answer at all.
ACK = "ACK"
VALID, TOGGLE, STALLED, NOTIFY = 0x80, 0x20, 0x08, 0x04     # Endpoint configuration bits.
EMPTY = 0x80                            # In a byte count: the buffer has nothing for the host, or no room.
RESETTING, SUSPENDED, RESUMED, SETUP = 0x80, 0x40, 0x20, 0x04
PACKET, RING = 64, 256


class Usb:
    """The controller at 0x03401000, with its ring registers at 0x08611200 as `rings`.

    A host calls `reset`, `suspend`, `resume`, `setup`, `out` and `in_`. Each of
    the last three is one transaction on the bus."""
    BASE, SIZE, RINGS, RINGS_SIZE = 0x03401000, 0x1000, 0x08611200, 0x100
    NOTICE_X, NOTICE_Y, OUT0, IN0, SETUP0 = 0x000, 0x100, 0xBC0, 0xBE0, 0xC00
    OUT1, IN1, IN2 = 0xC20, 0xD20, 0xD40
    COUNT_X, COUNT_Y = IN2 + 0x08, IN2 + 0x18
    IN0_SET, IN0_COUNT, OUT0_SET, OUT0_COUNT = 0xE00, 0xE04, 0xE08, 0xE0C
    VECTOR, OUT1_DMA, IN1_DMA = 0xE48, 0xE80, 0xEC0
    CONTROL, MASK, STATUS, ADDRESS = 0xFF0, 0xFF4, 0xFF8, 0xFFC
    # What the vector register reads for each cause.
    ON_IN2, ON_SETUP, ON_RESUME, ON_SUSPEND, ON_RESET, ON_IN0, ON_OUT0 = 0x24, 0x32, 0x38, 0x3A, 0x3C, 0x44, 0x46

    def __init__(self, ram, interrupt):
        self.ram, self.interrupt, self.rings = ram, interrupt, Rings()
        self.power_on()

    def power_on(self):
        """The state in which the chip's reset register leaves the controller."""
        self.words = {self.IN0_COUNT: EMPTY, self.OUT0_COUNT: EMPTY, self.COUNT_X: EMPTY, self.COUNT_Y: EMPTY}
        self.pending, self.resetting, self.second = [], False, False
        self.address, self.busy = 0, False  # What it answers to, and whether a request is unfinished.
        self.rings.words.clear()
        self.interrupt(False)

    # The driver's side.

    def get(self, offset):
        return self.words.get(offset, 0)

    def read(self, offset, size):
        if offset == self.VECTOR:
            # Earliest first. The order the chip gives simultaneous causes is not known.
            return self.pending[0] if self.pending else 0
        return self.get(offset & ~3) >> (offset & 3) * 8

    def write(self, offset, size, value):
        if offset == self.VECTOR:           # Finishes the cause it names.
            if value in self.pending:
                self.pending.remove(value)
            self.interrupt(False)           # A new edge for what is left.
            self.interrupt(bool(self.pending))
        elif offset == self.STATUS:         # Clears the bits it names, except a reset still on the bus.
            self.words[offset] = self.get(offset) & ~value | (RESETTING if self.resetting else 0)
        else:
            self.words[offset] = value & 0xFF
            if offset == self.ADDRESS and not self.busy:
                self.address = value & 0x7F

    def cause(self, vector):
        if vector not in self.pending:
            self.pending.append(vector)
        self.interrupt(True)

    def event(self, bit, vector):
        self.words[self.STATUS] = self.get(self.STATUS) | bit
        if self.get(self.MASK) & bit:
            self.cause(vector)

    def load(self, buffer, count):
        return bytes(self.get(buffer + 4 * i) & 0xFF for i in range(count))

    def store(self, buffer, data):
        for i, byte in enumerate(data):
            self.words[buffer + 4 * i] = byte

    # The host's side.

    @property
    def attached(self):
        """Whether the driver has connected the pull-up that shows a host there is a device."""
        return self.get(self.CONTROL) & 0xC0 == 0xC0

    def reset(self, on):
        """Start or end a reset on the bus."""
        self.resetting = on
        if on:
            self.busy = False
            self.second = False             # The driver also goes back to its first notification buffer.
            self.words[self.COUNT_X] = self.words[self.COUNT_Y] = EMPTY
            for offset in (self.IN0_SET, self.OUT0_SET, self.IN1, self.OUT1, self.IN2):
                self.words[offset] = self.get(offset) & ~TOGGLE     # The driver leaves this to the chip.
            self.event(RESETTING, self.ON_RESET)

    def suspend(self):
        self.event(SUSPENDED, self.ON_SUSPEND)

    def resume(self):
        self.event(RESUMED, self.ON_RESUME)

    def answers(self, address):
        return self.attached and not self.resetting and address == self.address

    def setup(self, address, data):
        """A SETUP transaction. A device may not refuse one."""
        if not self.answers(address) or not self.get(self.OUT0_SET) & VALID:
            return None
        self.busy = True
        self.store(self.SETUP0, data)
        for offset in (self.IN0_SET, self.OUT0_SET):    # Both directions go on with DATA1, and a stall ends.
            self.words[offset] = self.get(offset) & ~STALLED | TOGGLE
        for offset in (self.IN0_COUNT, self.OUT0_COUNT):
            self.words[offset] = EMPTY
        self.event(SETUP, self.ON_SETUP)
        return ACK

    def out(self, address, endpoint, toggle, data):
        """An OUT transaction with DATA0 or DATA1. Returns the handshake."""
        config = {0: self.OUT0_SET, 1: self.OUT1}.get(endpoint)
        if config is None or not self.answers(address) or not self.get(config) & VALID:
            return None
        if self.get(config) & STALLED:
            return STALL
        ring = None
        if endpoint:
            ring = self.rings.ring(self.ram, 0x20, 2) if self.get(self.OUT1_DMA) & VALID else None
            if not ring or ring.full:
                return NAK
        elif self.get(self.OUT0_COUNT) & EMPTY:
            return NAK
        if len(data) > (PACKET if endpoint else 8):
            return None
        if toggle != bool(self.get(config) & TOGGLE):
            return ACK                      # A repeat, because the host missed the last ACK.
        self.words[config] = self.get(config) ^ TOGGLE
        if ring:
            ring.put(data)
        else:
            self.store(self.OUT0, data)
            self.words[self.OUT0_COUNT] = EMPTY | len(data)
            if self.get(config) & NOTIFY:
                self.cause(self.ON_OUT0)
        return ACK

    def in_(self, address, endpoint, acknowledge=True):
        """An IN transaction: a handshake, or (toggle, data).

        Without the host's acknowledgement the device sends the same data again."""
        config = {0: self.IN0_SET, 1: self.IN1, 2: self.IN2}.get(endpoint)
        if config is None or not self.answers(address) or not self.get(config) & VALID:
            return None
        if self.get(config) & STALLED:
            return STALL
        toggle = bool(self.get(config) & TOGGLE)
        if endpoint == 1:
            ring = self.rings.ring(self.ram, 0x40, 1) if self.get(self.IN1_DMA) & VALID else None
            if not ring or ring.empty:
                return NAK
            data = ring.first()
            if acknowledge:
                ring.drop()
        else:
            count, buffer = (self.IN0_COUNT, self.IN0) if not endpoint else (
                (self.COUNT_Y, self.NOTICE_Y) if self.second else (self.COUNT_X, self.NOTICE_X))
            if self.get(count) & EMPTY:
                return NAK
            data = self.load(buffer, self.get(count))
            if acknowledge:
                self.words[count] = EMPTY
                if endpoint:
                    self.second = not self.second
                else:                       # The driver sets a new address before this, its last answer to the old one.
                    self.address, self.busy = self.get(self.ADDRESS) & 0x7F, False
                if self.get(config) & NOTIFY:
                    self.cause(self.ON_IN2 if endpoint else self.ON_IN0)
        if acknowledge:
            self.words[config] = self.get(config) ^ TOGGLE
        return toggle, data


class Rings:
    """The registers that place endpoint 1's rings: from the host at 0x20, to it at 0x40."""

    def __init__(self):
        self.words = {}

    def read(self, offset, size):
        return self.words.get(offset, 0)

    def write(self, offset, size, value):
        self.words[offset] = value

    def ring(self, ram, at, enable):
        if self.words.get(0, 0) & (enable | 4) != enable | 4:
            return None
        return Ring(ram, self.words.get(at, 0) & 0xFFFFFF, self.words.get(at + 4, 0) & 0xFFFFFF)


class Ring:
    """256 packets of up to 64 bytes. At `index`: the next to read, the next to write, two
    unused bytes, then the length of each."""

    def __init__(self, ram, index, buffers):
        self.ram, self.index, self.buffers = ram, index, buffers

    @property
    def empty(self):
        return self.ram[self.index] == self.ram[self.index + 1]

    @property
    def full(self):
        return (self.ram[self.index + 1] + 1) % RING == self.ram[self.index]

    def put(self, data):
        slot = self.ram[self.index + 1]
        at = self.buffers + slot * PACKET
        self.ram[at:at + len(data)] = data
        self.ram[self.index + 4 + slot] = len(data)
        self.ram[self.index + 1] = (slot + 1) % RING

    def first(self):
        slot = self.ram[self.index]
        at = self.buffers + slot * PACKET
        return bytes(self.ram[at:at + self.ram[self.index + 4 + slot]])

    def drop(self):
        self.ram[self.index] = (self.ram[self.index] + 1) % RING
