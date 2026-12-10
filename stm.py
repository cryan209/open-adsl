"""G.992.1 STM transport: synchronization control (§§7.1, 7.4.2, 8.4).

STM bearer channels arrive on their own bit clocks. The data frame rate
is exactly 4000 frames/s, so a channel of BF bytes per frame carries
BF x 32 kbit/s nominally. A channel running faster gains whole bytes
through the AEX and LEX bytes; one running slower loses its last byte in
a frame. The fast byte (Table 7-3) or sync byte (Table 7-4) of that frame
names the channel and the action. Each buffer can act on one ASx channel
and one LSx channel per frame. With BF(LS0) or BI(LS0) = 255, LS0 is the
16 kbit/s C-channel and travels only in added LEX bytes, every other
frame on average.

The bench sources are byte streams with known content at a chosen rate.
The sinks check every byte that comes out against that content.
"""
from dataclasses import dataclass, field

import gdmt_data
from gdmt_data import StmFrame

FRAME_RATE = 4000                      # Data frames per second.
AS_NONE, AS_ADD_AEX, AS_DELETE, AS_ADD_BOTH = 0b00, 0b01, 0b10, 0b11
LS_NONE = 0b11                         # sc3-sc2 designator: no synchronization action.


def sync_byte(asx=0, as_action=AS_NONE, lsx=LS_NONE, ls_add=False, sc0=0):
    """Table 7-3/7-4 synchronization control byte."""
    return asx << 6 | as_action << 4 | lsx << 2 | int(ls_add) << 1 | sc0


def parse_sync(byte):
    """(ASx, ASx action, LSx or None, "add"/"delete" or None, sc0)."""
    lsx = byte >> 2 & 3
    ls_action = None if lsx == LS_NONE else ("add" if byte >> 1 & 1 else "delete")
    return byte >> 6, byte >> 4 & 3, None if lsx == LS_NONE else lsx, ls_action, byte & 1


def pattern(channel, index):
    """Bench content of byte `index` of STM channel `channel`."""
    return (index * 31 + channel * 89 + (index >> 8) * 7) & 0xFF


class Source:
    """A bearer channel's input: `rate` bytes per data frame, its own clock."""

    def __init__(self, channel, rate):
        self.channel, self.rate = channel, rate
        self.credit = 0.0
        self.sent = 0
        self.fifo = bytearray()

    def tick(self):
        self.credit += self.rate
        whole = int(self.credit)
        self.credit -= whole
        self.fifo += bytes(pattern(self.channel, self.sent + i) for i in range(whole))
        self.sent += whole

    def take(self, n):
        out = bytes(self.fifo[:n])
        del self.fifo[:n]
        return out


@dataclass
class Sink:
    channel: int
    received: int = 0
    errors: int = 0

    def push(self, data):
        for byte in data:
            self.errors += byte != pattern(self.channel, self.received)
            self.received += 1


@dataclass
class Channel:
    """One bearer channel in one buffer: index within the direction's span."""
    index: int          # 0-3 AS0-AS3, then LSx (downstream); 0-2 LS0-LS2 upstream.
    nominal: int        # BF/BI bytes per frame (0 for the 16 kbit/s C-channel).
    asx: bool           # ASx (AEX capable) or LSx channel.
    designator: int     # ASx or LSx number for the control byte.


def channels(buffer, asx_count):
    out = []
    for i, count in enumerate(buffer.bearers):
        is_as = i < asx_count
        if count or (buffer.c16 and i == asx_count):
            out.append(Channel(i, count, is_as, i if is_as else i - asx_count))
    return out


class Mux:
    """Transmit side: sources into StmFrames, choosing sync actions.

    `rates` maps channel index to bytes per frame for each buffer's
    channels (missing: nominal). Each FIFO holds about one byte of cushion
    after every frame; a byte more triggers an add, a byte less a delete.
    """

    def __init__(self, framer, rates, asx_count, prime=2):
        self.framer = framer
        self.asx_count = asx_count
        self.sources = {}
        self.channels = {}
        for name in ("fast", "interleaved"):
            buffer = getattr(framer.config, name)
            self.channels[name] = channels(buffer, asx_count)
            for ch in self.channels[name]:
                rate = rates.get(ch.index, ch.nominal if ch.nominal else 0.5)
                source = Source(ch.index, rate)
                for _ in range(prime):
                    source.tick()
                self.sources[ch.index] = source
        self.actions = {"add": 0, "add2": 0, "delete": 0, "underflow": 0}

    def frame(self):
        """StmFrames for (fast, interleaved) of the framer's next frame."""
        out = {}
        for name in ("fast", "interleaved"):
            for ch in self.channels[name]:
                self.sources[ch.index].tick()
            out[name] = self._build(name)
        return out["fast"], out["interleaved"]

    def _build(self, name):
        chans = self.channels[name]
        buffer = getattr(self.framer.config, name)
        if not buffer.k:
            return StmFrame(b"")
        options = self.framer.sync_options(name)
        take = {ch.index: ch.nominal for ch in chans}
        as_pick = ls_pick = None
        aex, lex = gdmt_data.AEX_IDLE, None
        if options is not None:
            surplus = {ch.index: len(self.sources[ch.index].fifo) - ch.nominal - 1
                       for ch in chans}
            as_list = [ch for ch in chans if ch.asx and surplus[ch.index]]
            ls_list = [ch for ch in chans if not ch.asx and surplus[ch.index]]
            if as_list:
                ch = max(as_list, key=lambda c: abs(surplus[c.index]))
                extra = surplus[ch.index]
                if extra >= 2 and options["lex"]:
                    as_pick, take[ch.index] = (ch, AS_ADD_BOTH), ch.nominal + 2
                elif extra >= 1:
                    as_pick, take[ch.index] = (ch, AS_ADD_AEX), ch.nominal + 1
                elif extra < 0 and ch.nominal:
                    as_pick, take[ch.index] = (ch, AS_DELETE), ch.nominal - 1
            lex_free = options["lex"] and not (as_pick and as_pick[1] == AS_ADD_BOTH)
            if ls_list:
                ch = max(ls_list, key=lambda c: abs(surplus[c.index]))
                extra = surplus[ch.index]
                if extra >= 1 and lex_free or (not ch.nominal and extra >= 0 and lex_free):
                    ls_pick, take[ch.index] = (ch, True), ch.nominal + 1
                elif extra < 0 and ch.nominal:
                    ls_pick, take[ch.index] = (ch, False), ch.nominal - 1
        bearer = bytearray()
        for ch in chans:
            data = self.sources[ch.index].take(take[ch.index])
            if len(data) < take[ch.index]:
                self.actions["underflow"] += 1
                data += bytes(take[ch.index] - len(data))
            base, extra_bytes = data[:ch.nominal], data[ch.nominal:]
            if take[ch.index] < ch.nominal:
                base += b"\xff"            # The deleted byte's slot.
            elif as_pick and as_pick[0] is ch:
                aex = extra_bytes[0]
                if len(extra_bytes) > 1:
                    lex = extra_bytes[1]
            elif ls_pick and ls_pick[0] is ch:
                lex = extra_bytes[0]
            bearer += base
        if as_pick is None and ls_pick is None:
            sync = None
        else:
            sync = sync_byte(
                as_pick[0].designator if as_pick else 0,
                as_pick[1] if as_pick else AS_NONE,
                ls_pick[0].designator if ls_pick else LS_NONE,
                bool(ls_pick and ls_pick[1]))
            sc0 = 0
            if name == "interleaved" and lex is None:
                sc0 = 1                    # LEX keeps carrying AOC.
            sync |= sc0
            for pick in (as_pick, ls_pick):
                if pick:
                    action = pick[1]
                    key = ("add2" if action == AS_ADD_BOTH else "delete"
                           if action in (AS_DELETE, False) else "add")
                    self.actions[key] += 1
        return StmFrame(bytes(bearer), sync, aex, lex)


class Demux:
    """Receive side: FrameReports back to per-channel byte streams."""

    def __init__(self, config, asx_count):
        self.config = config
        self.asx_count = asx_count
        self.channels = {name: channels(getattr(config, name), asx_count)
                         for name in ("fast", "interleaved")}
        self.sinks = {ch.index: Sink(ch.index) for chans in self.channels.values()
                      for ch in chans}
        self.actions = {"add": 0, "add2": 0, "delete": 0}
        self.lex_data = {}          # (buffer, frame) -> True when LEX held data.

    def push(self, report):
        name = report.buffer
        chans = self.channels[name]
        if not chans:
            return
        position = report.frame % gdmt_data.FRAMES
        role, _ = gdmt_data.roles(self.config, name, position)
        control = None
        if self.config.mode == 0 and report.sync is not None:
            if role in ("eoc0", "eoc1") and not report.sync & 1:
                control = parse_sync(report.sync)
            elif role == "sync":
                control = parse_sync(report.sync)
        buffer = getattr(self.config, name)
        offset = 0
        data = {}
        for i, count in enumerate(buffer.bearers):
            if count:
                data[i] = bytearray(report.bearer[offset:offset + count])
                offset += count
        lex_is_data = False
        if control:
            asx, as_action, lsx, ls_action, sc0 = control
            for ch in chans:
                if ch.asx and ch.designator == asx and as_action != AS_NONE:
                    if as_action == AS_DELETE:
                        data[ch.index] = data[ch.index][:-1]
                        self.actions["delete"] += 1
                    else:
                        data[ch.index].append(report.aex)
                        if as_action == AS_ADD_BOTH:
                            data[ch.index].append(report.lex)
                            lex_is_data = True
                            self.actions["add2"] += 1
                        else:
                            self.actions["add"] += 1
                if not ch.asx and lsx is not None and ch.designator == lsx:
                    if ls_action == "delete":
                        data[ch.index] = data.get(ch.index, bytearray())[:-1]
                        self.actions["delete"] += 1
                    else:
                        data.setdefault(ch.index, bytearray()).append(report.lex)
                        lex_is_data = True
                        self.actions["add"] += 1
        for ch in chans:
            self.sinks[ch.index].push(data.get(ch.index, b""))
        return lex_is_data

    def report(self):
        return {i: (s.received, s.errors) for i, s in self.sinks.items()}
