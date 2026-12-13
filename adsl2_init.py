"""G.992.5 Annex A initialization: channel analysis, exchange and SHOWTIME.

An ATU-C and an ATU-R run as independent state machines joined only by two
sampled lines. Each transmitter emits one symbol at a time; each receiver
reads the far samples that have arrived by its own transmit time, tracks
the far state sequence from time markers and messages, and tells its
transmitter what it has learnt. Neither side reads the other's state.

Covered from G.992.3 §8.13 (as G.992.5 amends it):

- 8.13.5 channel analysis: C/R-MSG1, C-REVERB5 / R-REVERB5 with their
  hand-over rules, C/R-SEGUE2, C/R-MEDLEY on the specified PRBS patterns
  (LEN_MEDLEY from CA-MEDLEY), C/R-EXCHMARKER (REVERB: PARAMS follow).
- 8.13.6 exchange: C/R-MSG2 choosing the far PARAMS subcarriers,
  C/R-REVERB6, C/R-SEGUE3, C/R-PARAMS with the receiver's bits, gains,
  tone ordering, trellis choice and PMS-TC framing, C/R-REVERB7 and
  C/R-SEGUE4 as the time marker for SHOWTIME.
- SHOWTIME carries AAL5 packets in ATM cells through the PMS-TC each
  receiver configured, mapped with the tone ordering it sent.

Bench stand-ins: the G.994.1, channel discovery and transceiver training
phases are replaced by an unprefixed REVERB (the 8.13.4 patterns) and
10 SEGUE1 symbols, from which each receiver takes symbol timing and its
frequency-domain equalizer (as adsl2plus_link does). Variable states end
a bench-chosen number of symbols inside their allowed windows. SHOWTIME
sends no sync symbols. The line model is adsl2plus_link's.
"""
from dataclasses import dataclass, field
import math
import random

import aal5
import adsl2_messages as msg
import adsl2plus_link as link
import atm
import bitloading
import dmt
import g9961
import gdmt_data
import pmstc
import trellis

PROFILE = link.PROFILE
N, SYMBOL = PROFILE.size, PROFILE.symbol
TRAIN, SEGUE1 = 64, 10           # Bench training: REVERB symbols, then SEGUE1.
SETTLE = link.SETTLE
SEGUE = 10                       # SEGUE2, SEGUE3, SEGUE4.
EXCHMARKER = 64
HANDOVER = 16                    # Bench symbols after a far transition (within 80 or 128).
REVERB7_TAIL = 128               # 128..2048 after the far x-REVERB7.
R_REVERB6_MIN = 80
PARAMS_SNR_DB = 18.0             # Bench: subcarriers this good carry PARAMS (4-QAM).
LEN_MSG1 = {"C": msg.msg1_length(msg.CMsg1), "R": msg.msg1_length(msg.RMsg1)}
TX = {"C": "down", "R": "up"}
RX = {"C": "up", "R": "down"}


class InitError(RuntimeError):
    pass


class StreamLine(link.Line):
    """adsl2plus_link.Line with noise added as samples are sent."""

    def __init__(self, direction, loop, delay, noise_psd, seed):
        super().__init__(direction, loop, delay, noise_psd, seed)
        self.samples = [self.rng.gauss(0.0, self.sigma) for _ in range(delay)]

    def send(self, bins, prefixed):
        start = len(self.samples)
        super().send(bins, prefixed)
        for i in range(start, len(self.samples)):
            self.samples[i] += self.rng.gauss(0.0, self.sigma)


@dataclass
class Config:
    """What one ATU brings: its targets and the traffic it sends."""
    margin_db: float = 6.0        # ATU-C: TARSNRMds sent in C-MSG1. ATU-R: unused.
    up_margin_db: float = 6.0     # ATU-C's own upstream target.
    trellis: bool = True          # Whether this receiver asks for trellis coding.
    depth: int = 8                # Interleaving depth this receiver configures.
    ca_medley: int = 1
    packets: list = field(default_factory=list)


def receiver_tables(snr_db, tones, nsc, margin_db, bimax, coded, pilot=None):
    """Bench receiver policy: bits at the target margin, unity gains, zero-bit
    tones first in the ordering, then loaded tones by ascending index."""
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)
    table = []
    for k in range(1, nsc):
        b = 0 if k == pilot or k not in tones else bitloading.tone_bits(snr_db[k], margin_db, gap, bimax)
        table.append(bitloading.Entry(b, bitloading.UNITY if b else 0))
    loaded = [k for k in range(1, nsc) if table[k - 1].bits]
    order = tuple([k for k in range(1, nsc) if not table[k - 1].bits] + loaded)
    margins = [snr_db[k] - gap - 10 * math.log10(2 ** table[k - 1].bits - 1) for k in loaded]
    snrm = int(math.floor(10 * min(margins))) if margins else 0
    return tuple(table), order, snrm


class Endpoint:
    side = ""

    def __init__(self, config, line_out, line_in):
        self.config = config
        self.line_out, self.line_in = line_out, line_in
        self.tx_dir, self.rx_dir = TX[self.side], RX[self.side]
        self.tx_tones = link.tones_of(self.tx_dir)
        self.rx_tones = link.tones_of(self.rx_dir)
        self.tx_time = 0
        self.tx_count = 0
        self.states = []              # (state, own symbol index, transmit sample).
        self.far = {}                 # What the receiver has learnt, with symbol times.
        self.snr = {}
        self.showtime_packets = []
        self.report = None
        self.cells = 0
        self._tx = self.transmit()
        self._rx = self.receive()
        self._want = next(self._rx)

    # Engine interface ------------------------------------------------------
    def step(self):
        bins, prefixed, state = next(self._tx)
        if not self.states or self.states[-1][0] != state:
            self.states.append((state, self.tx_count, self.tx_time))
        self.line_out.send(bins, prefixed)
        self.tx_time += SYMBOL if prefixed else N
        self.tx_count += 1

    def pump(self):
        arrived = min(len(self.line_in.samples), self.tx_time)
        while self._want is not None:
            start, length = self._want
            if start + length > arrived:
                return
            try:
                self._want = self._rx.send(self.line_in.samples[start:start + length])
            except StopIteration:
                self._want = None

    @property
    def state(self):
        return self.states[-1][0] if self.states else None

    def learnt(self, key, value=True):
        self.far[key] = (value, self.tx_count)

    # Transmitter helpers ----------------------------------------------------
    def _reverb(self):
        return msg.reverb(self.tx_dir, self.tx_tones)

    def _segue(self):
        return {k: -z for k, z in self._reverb().items()}

    def _symbols(self, state, count, segue=False):
        bins = self._segue() if segue else self._reverb()
        for _ in range(count):
            yield bins, True, state

    def _bits(self, state, bits):
        reverb, segue = self._reverb(), self._segue()
        for bit in bits:
            yield (segue if bit else reverb), True, state

    def _until(self, state, key, tail, maximum=None):
        """REVERB until the receiver has learnt `key`, then `tail` more."""
        sent = 0
        while key not in self.far:
            yield self._reverb(), True, state
            sent += 1
            if maximum is not None and sent > maximum:
                raise InitError(f"{self.side}: {state} timed out waiting for {key}")
        for _ in range(tail):
            yield self._reverb(), True, state

    def training(self):
        reverb, segue = self._reverb(), self._segue()
        for _ in range(TRAIN):
            yield reverb, False, "TRAIN"
        for _ in range(SEGUE1):
            yield segue, False, "SEGUE1"

    def showtime(self, params):
        prefix = "C" if self.side == "C" else "R"
        if params.success != msg.SUCCESS or params.framing is None:
            while True:
                yield {}, True, f"{prefix}-SILENT"
        cells = atm.CellSource(lead_in=link.LEAD_IN)
        for packet in self.config.packets:
            for head, body in aal5.segment(packet, link.VCI):
                cells.submit(head, body)
        framer = pmstc.Transmitter(params.framing, {0: cells.take})
        mapper = trellis.encode_bits if params.trellis else gdmt_data.map_bits
        pilot = PROFILE.pilot if self.side == "C" else None
        while True:
            points = mapper(framer.symbol(), params.table, params.order)
            if pilot is not None:
                points[pilot] = complex(1, 1)
            yield points, True, f"{prefix}-SHOWTIME"

    # Receiver helpers ---------------------------------------------------------
    def _acquire(self):
        """Bench acquisition: timing and equalizer from REVERB, then SEGUE1."""
        reverb = msg.reverb(self.rx_dir, self.rx_tones)
        start = SETTLE * N
        blocks = []
        for i in range(TRAIN - 2 * SETTLE):
            blocks.append(dmt.spectrum((yield (start + i * N, N))))
        mean = [sum(b[k] for b in blocks) / len(blocks) for k in range(N // 2)]
        q = {k: mean[k] / reverb[k] for k in self.rx_tones}
        lag = sum(q[k + 1] * q[k].conjugate() for k in self.rx_tones if k + 1 in q)
        boundary = round(-math.atan2(lag.imag, lag.real) * N / (2 * math.pi)) % N
        gain = {k: q[k] * dmt.rotation(k, boundary, N) for k in self.rx_tones}
        template = dmt.synthesize({k: gain[k] * reverb[k] for k in self.rx_tones}, 1.0, N)
        energy = sum(v * v for v in template)
        pos = start + boundary
        for _ in range(4 * TRAIN):
            block = yield (pos, N)
            if sum(a * b for a, b in zip(block, template)) / energy < -0.5:
                break
            pos += N
        else:
            raise InitError(f"{self.side}: no far SEGUE1")
        self.inverse = {k: 1 / (g * dmt.rotation(k, PROFILE.window - PROFILE.prefix, N))
                        for k, g in gain.items()}
        self.weight = {k: abs(g) ** 2 for k, g in gain.items()}   # For maximum-ratio combining.
        self.reverb_rx = reverb
        self.pos = pos + SEGUE1 * N          # First prefixed far symbol.

    def _symbol(self):
        """Equalized subcarriers of the next prefixed far symbol."""
        samples = yield (self.pos, SYMBOL)
        self.pos += SYMBOL
        w = PROFILE.window
        c = dmt.spectrum(samples[w:w + N])
        return {k: c[k] * self.inverse[k] for k in self.rx_tones}

    def _score(self, z):
        """+1 for REVERB, -1 for SEGUE: tones combined by received power, so
        tones lost in the noise do not swamp the decision."""
        ref, w = self.reverb_rx, self.weight
        top = sum(w[k] * (z[k] * ref[k].conjugate()).real for k in ref)
        return top / sum(w[k] * abs(ref[k]) ** 2 for k in ref)

    def _read_bits(self, count):
        bits = []
        for _ in range(count):
            bits.append(int(self._score((yield from self._symbol())) < 0))
        return bits

    def _hunt(self, name, maximum):
        """Skip far REVERB until a SEGUE, then the rest of the SEGUE."""
        for _ in range(maximum):
            if self._score((yield from self._symbol())) < 0:
                for _ in range(SEGUE - 1):
                    yield from self._symbol()
                return
        raise InitError(f"{self.side}: no far {name}")

    def _medley(self, length):
        errors = {k: 0.0 for k in self.rx_tones}
        for i in range(length):
            sent = msg.medley(self.rx_dir, i, self.rx_tones)
            for k, z in (yield from self._symbol()).items():
                errors[k] += abs(z - sent[k]) ** 2
            if i + 1 >= 64:
                self.snr = {k: 10 * math.log10(2 * (i + 1) / max(e, 1e-30)) for k, e in errors.items()}

    def params_tones(self):
        """Subcarriers good enough for 4-QAM PARAMS (named in our MSG2)."""
        pilot = PROFILE.pilot if self.rx_dir == "down" else None
        return tuple(k for k in self.rx_tones if k != pilot and self.snr.get(k, -99) >= PARAMS_SNR_DB)

    def _choose(self, margin_db, bimax):
        nsc = msg.NSC[self.rx_dir]
        pilot = PROFILE.pilot if self.rx_dir == "down" else None
        coded = self.config.trellis
        table, order, snrm = receiver_tables(self.snr, set(self.rx_tones), nsc, margin_db, bimax,
                                             coded, pilot)
        bits = {i: e.bits for i, e in enumerate(table, 1)}
        try:
            l = trellis.data_bits(bits, order) if coded else sum(bits.values())
            framing = pmstc.choose(l, self.rx_dir, nsc, d=self.config.depth)
            return msg.Params(table, order, coded, framing, snrm)
        except ValueError:
            return msg.Params(table, order, coded, None, snrm, msg.NOT_FEASIBLE)

    def _showtime_rx(self, params):
        if params.success != msg.SUCCESS:
            return
        delineator = atm.Delineator()
        reassembler = aal5.Reassembler(link.VCI)

        def on_cell(cell):
            packet = reassembler.push(cell)
            if packet is not None:
                self.showtime_packets.append(packet)
        delineator.on_cell = on_cell
        deframer = pmstc.Receiver(params.framing, {0: delineator.push})
        self.report = deframer.reports[0]
        self._delineator = delineator
        decode = trellis.decode_bits if params.trellis else gdmt_data.unmap_bits
        while True:
            z = yield from self._symbol()
            deframer.symbol(decode(z, params.table, params.order))
            self.cells = delineator.user_cells


class Central(Endpoint):
    side = "C"

    def __init__(self, config, line_out, line_in):
        self.c_msg1 = msg.CMsg1(tarsnrm=round(10 * config.margin_db), ca_medley=config.ca_medley)
        super().__init__(config, line_out, line_in)

    def transmit(self):
        yield from self.training()
        yield from self._bits("C-MSG1", msg.msg1_bits(self.c_msg1))
        yield from self._until("C-REVERB5", "r_medley", HANDOVER, 218 + LEN_MSG1["R"])
        yield from self._symbols("C-SEGUE2", SEGUE, segue=True)
        length = msg.len_medley(self.c_msg1, self.far["r_msg1"][0])
        for i in range(length):
            yield msg.medley("down", i, self.tx_tones), True, "C-MEDLEY"
        yield from self._symbols("C-EXCHMARKER", EXCHMARKER)
        if "up_params" not in self.far:
            raise InitError("C: upstream MEDLEY not measured before C-MSG2")
        yield from self._bits("C-MSG2", msg.msg2_bits("up", self.far["msg2_up"][0]))
        nscus = msg.NSC["up"]
        sent = 0
        for item in self._until("C-REVERB6", "r_reverb6", 80, 2246 - nscus):
            sent += 1
            yield item
        for _ in range(max(0, 246 - nscus - sent)):
            yield self._reverb(), True, "C-REVERB6"
        yield from self._symbols("C-SEGUE3", SEGUE, segue=True)
        tones = self.far["r_msg2"][0]
        up = self.far["up_params"][0]
        for bins in msg.params_symbols(up.bits(msg.NSC["up"]), tones):
            if PROFILE.pilot not in tones:
                bins[PROFILE.pilot] = complex(1, 1)          # Fixed {0,0} on C-TREF.
            yield bins, True, "C-PARAMS"
        yield from self._until("C-REVERB7", "r_reverb7", REVERB7_TAIL)
        yield from self._symbols("C-SEGUE4", SEGUE, segue=True)
        yield from self.showtime(self.far["r_params"][0])

    def receive(self):
        yield from self._acquire()
        yield from self._hunt("R-SEGUE2", 192 + LEN_MSG1["C"] + 64)
        r_msg1 = msg.parse_msg1(msg.RMsg1, (yield from self._read_bits(LEN_MSG1["R"])), "R-MSG1")
        self.learnt("r_msg1", r_msg1)
        self.learnt("r_medley")
        yield from self._medley(msg.len_medley(self.c_msg1, r_msg1))
        self.learnt("msg2_up", self.params_tones())
        self.learnt("up_params", self._choose(self.config.up_margin_db, r_msg1.bimax))
        for _ in range(EXCHMARKER):
            yield from self._symbol()
        r_msg2 = msg.parse_msg2((yield from self._read_bits(msg.NSC["down"] + 16)), "R-MSG2")
        self.learnt("r_msg2", r_msg2)
        self.learnt("r_reverb6")
        yield from self._hunt("R-SEGUE3", 2000 + 1)
        tones = self.far["msg2_up"][0]
        count = msg.params_length(msg.NSC["down"], tones)
        points = []
        for _ in range(count):
            points.append((yield from self._symbol()))
        self.learnt("r_params", msg.parse_params(points, tones, msg.NSC["down"], "R-PARAMS"))
        self.learnt("r_reverb7")
        yield from self._hunt("R-SEGUE4", 4096)
        yield from self._showtime_rx(self.far["up_params"][0])


class Remote(Endpoint):
    side = "R"

    def __init__(self, config, line_out, line_in):
        self.r_msg1 = msg.RMsg1(ca_medley=config.ca_medley)
        super().__init__(config, line_out, line_in)

    def transmit(self):
        yield from self.training()
        yield from self._until("R-REVERB5", "c_reverb5", HANDOVER, 192 + LEN_MSG1["C"])
        yield from self._symbols("R-SEGUE2", SEGUE, segue=True)
        yield from self._bits("R-MSG1", msg.msg1_bits(self.r_msg1))
        length = msg.len_medley(self.far["c_msg1"][0], self.r_msg1)
        for i in range(length):
            yield msg.medley("up", i, self.tx_tones), True, "R-MEDLEY"
        yield from self._symbols("R-EXCHMARKER", EXCHMARKER)
        tones = self.params_tones()
        yield from self._bits("R-MSG2", msg.msg2_bits("down", tones))
        self.msg2_down = tones
        sent = 0
        while sent < R_REVERB6_MIN or "c_msg2" not in self.far or "down_params" not in self.far:
            yield self._reverb(), True, "R-REVERB6"
            sent += 1
            if sent > 2000:
                raise InitError("R: R-REVERB6 timed out")
        yield from self._symbols("R-SEGUE3", SEGUE, segue=True)
        down = self.far["down_params"][0]
        for bins in msg.params_symbols(down.bits(msg.NSC["down"]), self.far["c_msg2"][0]):
            yield bins, True, "R-PARAMS"
        yield from self._until("R-REVERB7", "c_reverb7", REVERB7_TAIL)
        yield from self._symbols("R-SEGUE4", SEGUE, segue=True)
        yield from self.showtime(self.far["c_params"][0])

    def receive(self):
        yield from self._acquire()
        c_msg1 = msg.parse_msg1(msg.CMsg1, (yield from self._read_bits(LEN_MSG1["C"])), "C-MSG1")
        self.learnt("c_msg1", c_msg1)
        self.learnt("c_reverb5")
        yield from self._hunt("C-SEGUE2", 218 + LEN_MSG1["R"] + 64)
        yield from self._medley(msg.len_medley(c_msg1, self.r_msg1))
        self.learnt("down_params", self._choose(c_msg1.tarsnrm / 10, c_msg1.bimax))
        for _ in range(EXCHMARKER):
            yield from self._symbol()
        c_msg2 = msg.parse_msg2((yield from self._read_bits(msg.NSC["up"] + 16)), "C-MSG2")
        self.learnt("c_msg2", c_msg2)
        yield from self._hunt("C-SEGUE3", 2246)
        if not hasattr(self, "msg2_down"):
            raise InitError("R: C-PARAMS arrived before R-MSG2 was sent")
        tones = self.msg2_down
        count = msg.params_length(msg.NSC["up"], tones)
        points = []
        for _ in range(count):
            points.append((yield from self._symbol()))
        self.learnt("c_params", msg.parse_params(points, tones, msg.NSC["up"], "C-PARAMS"))
        self.learnt("c_reverb7")
        yield from self._hunt("C-SEGUE4", 4096)
        yield from self._showtime_rx(self.far["down_params"][0])


@dataclass
class Result:
    central: Central
    remote: Remote
    symbols: int

    @property
    def showtime(self):
        return all(e.state and e.state.endswith("SHOWTIME") for e in (self.central, self.remote))


def initialize(*, metres=1500, gauge=26, noise_psd=-125.0, delay=1500, reverse_delay=None,
               central=None, remote=None, seed=1, showtime_symbols=400, limit=8000):
    """Run both ATUs until each has decoded `showtime_symbols` of far SHOWTIME
    (or delivered all far packets), or `limit` symbols pass."""
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    down = StreamLine("down", loop, delay, noise_psd, seed)
    up = StreamLine("up", loop, delay if reverse_delay is None else reverse_delay, noise_psd, seed + 1)
    c = Central(central or Config(), down, up)
    r = Remote(remote or Config(), up, down)
    symbols = 0
    while symbols < limit and not (_finished(c, r, showtime_symbols) and _finished(r, c, showtime_symbols)):
        e = min((c, r), key=lambda x: x.tx_time)
        e.step()
        c.pump()
        r.pump()
        symbols += 1
    return Result(c, r, symbols)


def _finished(rx, tx, showtime_symbols):
    """Whether `rx` is done with what `tx` sends in SHOWTIME (or SILENT)."""
    if tx.state is None:
        return False
    if tx.state.endswith("SILENT"):
        return True
    if not tx.state.endswith("SHOWTIME") or rx.report is None:
        return False
    if tx.config.packets:
        return len(rx.showtime_packets) >= len(tx.config.packets)
    return rx.report.codewords >= showtime_symbols


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--metres", type=float, default=1500)
    ap.add_argument("--noise", type=float, default=-125.0, help="white noise PSD, dBm/Hz")
    ap.add_argument("--margin", type=float, default=6.0, help="TARSNRM both ways, dB")
    ap.add_argument("--no-trellis", action="store_true")
    ap.add_argument("--packets", type=int, default=2, help="1500-byte AAL5 packets each way")
    a = ap.parse_args()
    central = Config(margin_db=a.margin, up_margin_db=a.margin, trellis=not a.no_trellis, depth=8,
                     packets=link.bench_packets(a.packets, seed=1))
    remote = Config(trellis=not a.no_trellis, depth=16, packets=link.bench_packets(a.packets, seed=2))
    result = initialize(metres=a.metres, noise_psd=a.noise, central=central, remote=remote)
    for e, other in ((result.central, result.remote), (result.remote, result.central)):
        print(f"ATU-{e.side}: " + " -> ".join(f"{s}@{i}" for s, i, _ in e.states))
        p = e.far.get("c_params" if e.side == "R" else "r_params", (None,))[0]
        if p and p.framing:
            path = p.framing.paths[0]
            print(f"  sends {TX[e.side]}: {sum(x.bits for x in p.table)} bits/symbol, trellis {p.trellis}, "
                  f"SNRM {p.snrm / 10:.1f} dB, {path}, net {float(path.net_rate()) / 1e6:.3f} Mbit/s")
        if e.report:
            good = sum(x == y for x, y in zip(e.showtime_packets, other.config.packets))
            print(f"  receives: {e.report}, {good}/{len(other.config.packets)} packets")
    print(f"{result.symbols} symbols simulated; SHOWTIME: {result.showtime}")


if __name__ == "__main__":
    main()
