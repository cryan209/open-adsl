"""Software stand-in for the ATM cell hardware behind the 502T's data DMA.

It sees only the bytes the DSP delivers downstream and accepts upstream.
Register use is inferred from the AU firmware: the routine at 0x3ed8 writes
every select below without reading, to start from zero, and 0x3c40 and
0x3c9c add each reading to totals. So a select write captures one count and
clears it, and the shared data register returns the captured value.
"""
import atm

from .mailbox import inspect

STATE = 0x02090144  # Downstream delineation: 0 hunt, 1 presync, 2 sync.
UP_COUNT, DOWN_COUNT = 0x02090048, 0x02090148
UP = {0x02090050: "up_good", 0x02090054: "up_idle"}
DOWN = {0x02090150: "down_good", 0x02090154: "down_idle",
        0x02090160: "down_bad_hec", 0x02090164: "down_overflow",
        0x02090168: "down_0168"}  # Meaning unknown; always zero here.
SELECTS = {**UP, **DOWN}
ATM_STATS_OFFSET = 0x38


class AtmTc:
    def __init__(self, source):
        self.source = source  # The upstream cells offered to the DSP.
        self.delineator = atm.Delineator()
        self.delineator.on_cell = lambda cell: None
        self.cleared = dict.fromkeys(SELECTS.values(), 0)  # Hardware total at the last select.
        self.collected = dict.fromkeys(SELECTS.values(), 0)  # Sum of values the DSP read.
        self.captured = {UP_COUNT: None, DOWN_COUNT: None}
        self.unread = set()
        self.seen = 0

    def attach(self, cpu):
        self.seen = len(cpu.mmio)
        cpu.irq_status[UP_COUNT] = lambda cpu: self.read(cpu, UP_COUNT)
        cpu.irq_status[DOWN_COUNT] = lambda cpu: self.read(cpu, DOWN_COUNT)
        self.present(cpu)

    def present(self, cpu):
        cpu.irq_status[STATE] = ("HUNT", "PRESYNC", "SYNC").index(self.delineator.state)

    def totals(self):
        d = self.delineator
        return {"up_good": self.source.sent, "up_idle": self.source.idle,
                "down_good": d.user_cells, "down_idle": d.idle,
                "down_bad_hec": d.hec_errors, "down_overflow": 0, "down_0168": 0}

    def settle(self, history):
        """Apply select writes in order. Call before counting further cells."""
        totals = self.totals()
        for _, addr, _ in history[self.seen:]:
            name = SELECTS.get(addr)
            if name:
                data = UP_COUNT if addr in UP else DOWN_COUNT
                self.captured[data] = name, totals[name] - self.cleared[name]
                self.cleared[name] = totals[name]
                self.unread.add(data)
        self.seen = len(history)

    def read(self, cpu, data):
        # Inside a packet, only writes committed by earlier packets count.
        self.settle(getattr(cpu, "mmio_history", cpu.mmio))
        if self.captured[data] is None:
            raise ValueError(f"ATM count {data:08x} read before a select")
        name, value = self.captured[data]
        if data in self.unread:
            self.unread.remove(data)
            self.collected[name] += value
        return value


def firmware_counts(cpu):
    """Read the totals where the router's driver finds them."""
    def word(addr):
        data = [cpu.guest_byte(addr + i) for i in range(4)]
        return None if None in data else int.from_bytes(bytes(data), "little")
    stats = word(inspect(cpu.image).interface + ATM_STATS_OFFSET)
    up, down = word(stats), word(stats + 4)
    return {"up_good": word(up), "up_idle": word(up + 4),
            "down_good": word(down), "down_idle": word(down + 4),
            "down_bad_hec": word(down + 8), "down_overflow": word(down + 12)}
