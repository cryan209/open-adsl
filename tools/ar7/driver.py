"""Read the DSL status out of the DSP's memory, as the router's driver does.

The addresses follow dslhal_api_gatherStatistics and
dslhal_support_processModemStateBitField in the AU V1 tiatm.o. Everything is
read from what the firmware wrote; nothing is taken from the central end.
"""
from .mailbox import DSP_ACTIVE, DSP_ATM_NO_TC_SYNC, DSP_ATM_TC_SYNC, DSP_IDLE, inspect

STATES = ("ACTREQ", "QUIET1", "IDLE", "INIT", "RTDL", "SHOWTIME")
STATE_BITS, NEGOTIATED, SUPERFRAMES, ATUC_MESSAGE, EOC, ERRORS, ATM = 2, 3, 6, 7, 11, 13, 14
ERROR_NAMES = ("crc", "fec", "ocd", "ncd", "lcd", "hec")
PATHS = ("up_interleaved", "down_interleaved", "up_fast", "down_fast")


class Driver:
    """The driver's view of one modem, kept across redials."""

    def __init__(self):
        self.state = 0
        self.connected = False
        self.failures = 0

    def message(self, message):
        """Follow the DSP's mailbox messages."""
        if message[0] in (DSP_IDLE, DSP_ACTIVE, DSP_ATM_TC_SYNC, DSP_ATM_NO_TC_SYNC):
            self.connected = message[0] == DSP_ATM_TC_SYNC
        if message[0] == DSP_IDLE:
            self.state = 0
            self.failures += bool(message[2])

    def read(self, cpu):
        """Return the values behind avsar_modem_stats. Memory not yet written reads as 0."""
        interface = inspect(cpu.image).interface

        def byte(address):
            return cpu.guest_byte(address) or 0

        def word(address):
            return sum(byte(address + i) << 8 * i for i in range(4))

        def table(index):
            return word(interface + 4 * index)

        first, second = (word(table(STATE_BITS) + i) for i in (0, 4))
        for state, bits, more in ((0, 1, 0), (1, 2, 0), (2, 0x10, 1), (3, 0x200, 0x10), (5, 0, 0x20000000)):
            if first & bits or second & more:
                self.state = state

        out = dict(state="SHOWTIME" if self.connected else STATES[self.state], failures=self.failures)
        agreed = table(NEGOTIATED)
        chosen = byte(agreed + 0x12)
        up, down = ({1: 0, 2: 1, 4: 2, 8: 3}.get(n) for n in (chosen & 15, chosen >> 4))
        if self.connected and None not in (up, down):
            up, down = (agreed + 0x44 + 30 * option for option in (up, down))
            fast = byte(down) | (byte(down + 20) & 0x80) << 1
            interleaved = byte(down + 10) | (byte(down + 21) & 0x80) << 1
            out.update(up_rate=32 * (byte(up + 7) + byte(up + 17)), down_rate=32 * (fast + interleaved),
                       path=0 if byte(up + 7) and byte(down) else 1)
        out["mode"] = byte(agreed)
        out["up_margin"] = byte(agreed + 0x42) & 0x1F
        out["up_attenuation"] = (byte(agreed + 0x43) >> 2) / 2
        eoc, margin = table(EOC), byte(table(EOC) + 0x75)
        out["down_attenuation"] = byte(eoc + 0x74) / 2
        out["down_margin"] = (margin - 256 if margin & 0x80 else margin) / 2
        out["down_superframes"], out["up_superframes"] = (word(table(SUPERFRAMES) + i) for i in (0, 4))
        out["framing"], out["max_framing"] = (byte(table(ATUC_MESSAGE) + i) for i in (10, 11))
        if self.state >= 3:
            errors = table(ERRORS)
            for i, path in enumerate(PATHS):
                counts = word(errors + 4 * i)
                out[path] = {name: word(counts + 4 * j) for j, name in enumerate(ERROR_NAMES)}
            out["los"], out["sef"] = word(errors + 16), word(errors + 20)
            cells = table(ATM)
            up, down = word(cells), word(cells + 4)
            out["up_cells"] = dict(good=word(up), idle=word(up + 4))
            out["down_cells"] = {name: word(down + 4 * i)
                                 for i, name in enumerate(("good", "idle", "bad_hec", "overflow"))}
        return out
