"""G.993.2 initialization: channel analysis and exchange, then SHOWTIME.

A VTU-O and a VTU-R run as independent state machines joined only by two
sampled lines (as adsl2_init does for ADSL2+). Each transmitter emits one
symbol at a time; each receiver reads the far samples that have arrived by
its own transmit time and acts on what it decodes. Neither reads the
other's state.

Covered from G.993.2 12.3.5 (Figure 12-10):

- O-P-MEDLEY and R-P-MEDLEY carry the SOC, two octets per symbol, on
  4-QAM over every subcarrier of the direction (the MEDLEY set here),
  rotated by the free-running quadrant scrambler (vdsl2_soc).
- The SOC runs in RQ mode: O-MSG 1, R-MSG 2, O-TPS, R-TPS-ACK, O-PMS,
  R-PMS, O-PMD and R-PMD (vdsl2_messages), each acknowledged by the reply,
  segmented over 1024 octets with O/R-ACK-SEG, repeated on request.
- Each receiver estimates SNR on the first MEDLEY symbols from the points
  it decoded, then chooses its direction's bits, gains, tone ordering,
  trellis use and single-latency framing (vdsl2_pmstc.choose), sent in
  R-PMS/R-PMD (downstream) and O-PMS/O-PMD (upstream).
- O-P-SYNCHRO 6 follows R-PMD and acknowledges it; the VTU-R answers with
  R-P-SYNCHRO 6 within 64 symbols of detecting it. The symbol after each
  SYNCHRO 6 is the first of SHOWTIME, which carries packets in the
  64/65-octet PTM-TC over the PMS-TC each receiver configured.

Bench stand-ins: the G.994.1 handshake, channel discovery and training
phases are replaced by an unprefixed REVERB and SEGUE (vdsl2_link's), from
which each receiver takes symbol timing and its frequency-domain
equalizer. The MEDLEY sets are the direction's whole band plan, there is no
showtime pilot tone, SHOWTIME sends no sync symbols, and the 10 s phase
time-outs are not enforced. The line model is vdsl2_link's (flat transmit
PSD at the profile's maximum aggregate power).
"""
from dataclasses import dataclass, field
import math

import adsl2plus_link as base
import bitloading
import dmt
import g9961
import gdmt_data
import phy
import ptm_tc
import trellis
import vdsl2_link as link
import vdsl2_messages as msg
import vdsl2_pmstc
import vdsl2_soc as soc

PROFILE = phy.g993_2("8b", "998ADE17")
TRAIN, SEGUE1 = 64, 10           # Bench training: REVERB symbols, then SEGUE.
SETTLE = base.SETTLE
SNR_SYMBOLS = 128                # MEDLEY symbols averaged for the SNR estimate.
HANDOVER = 4                     # Symbols from detecting O-P-SYNCHRO 6 to R-P-SYNCHRO 6 (<= 64).
SYNCHRO_LIMIT = 64
SOC_OCTETS = 2                   # Per MEDLEY symbol (Bex, set in training).
TX = {"O": "down", "R": "up"}
RX = {"O": "up", "R": "down"}


class InitError(RuntimeError):
    pass


class StreamLine(base.Line):
    """vdsl2_link's line with noise added as samples are sent."""

    def __init__(self, direction, loop, delay, noise_psd, seed, profile):
        super().__init__(direction, loop, delay, noise_psd, seed, profile,
                         psd=link.transmit_psd(direction, profile))
        self.samples = [self.rng.gauss(0.0, self.sigma) for _ in range(delay)]

    def send(self, bins, prefixed):
        start = len(self.samples)
        super().send(bins, prefixed)
        gauss, sigma = self.rng.gauss, self.sigma
        samples = self.samples
        for i in range(start, len(samples)):
            samples[i] += gauss(0.0, sigma)


@dataclass
class Config:
    """What one VTU brings: its targets and the traffic it sends."""
    margin_db: float = 6.0        # VTU-O: TARSNRMds in O-MSG 1. VTU-R: unused.
    up_margin_db: float = 6.0     # VTU-O's own upstream target.
    trellis: bool = True          # Whether this receiver asks for trellis coding.
    depth: int = 8                # Interleaver depth this receiver configures.
    packets: list = field(default_factory=list)


@dataclass(frozen=True)
class Choice:
    """A receiver's PMD and PMS-TC configuration for its direction."""
    table: tuple                  # bitloading.Entry per subcarrier from 1.
    order: tuple
    trellis: bool
    path: object                  # vdsl2_pmstc.Path, or None when not feasible.
    snrm: float

    @property
    def status(self):
        return msg.SUCCESS if self.path else msg.NOT_FEASIBLE


def choose(snr_db, medley, profile, margin_db, coded, depth, direction):
    """Bench receiver policy: bits at the target margin, unity gains, zero-bit
    tones first in the ordering, then the loaded tones by index."""
    table = base.bit_table(snr_db, set(medley), profile.tones, margin_db=margin_db, coded=coded)
    loaded = [k for k in medley if table[k - 1].bits]
    order = tuple([k for k in medley if not table[k - 1].bits] + loaded)
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)
    margins = [snr_db[k] - gap - 10 * math.log10(2 ** table[k - 1].bits - 1) for k in loaded]
    snrm = min(margins) if margins else 0.0
    bits = {k: e.bits for k, e in enumerate(table, 1)}
    try:
        l = trellis.data_bits(bits, trellis.G993Order(order)) if coded else sum(bits.values())
        path = vdsl2_pmstc.choose(l, profile, direction=direction, d=depth)
    except ValueError:
        path = None
    return Choice(table, order, coded, path, snrm)


def table_from(pmd, medley, profile):
    """A bitloading table (from subcarrier 1) out of PMD bits and gains."""
    rows = [bitloading.Entry()] * (profile.tones - 1)
    for k, (b, g) in zip(medley, pmd.bits_gains):
        rows[k - 1] = bitloading.Entry(b, g)
    return tuple(rows)


class Endpoint:
    side = ""

    def __init__(self, config, profile, line_out, line_in):
        self.config, self.profile = config, profile
        self.line_out, self.line_in = line_out, line_in
        self.tx_dir, self.rx_dir = TX[self.side], RX[self.side]
        self.tx_tones = base.tones_of(self.tx_dir, profile)       # MEDLEY sets.
        self.rx_tones = base.tones_of(self.rx_dir, profile)
        self.half = profile.size // 2
        timeout = round(2 * profile.symbol_rate)
        self.soc = soc.Soc(timeout, f"VTU-{self.side}")
        self.tx_time = 0
        self.tx_count = 0
        self.states = []              # (state, own symbol index, transmit sample).
        self.far = {}                 # What the receiver has learnt, with symbol times.
        self.snr = {}
        self.choice = None            # Our receive direction's configuration.
        self.sent = {}                # Messages we sent, by code.
        self.got = {}                 # Messages we received, by code.
        self.showtime_packets = []
        self.report = self.ptm = None
        self.synchro = False          # Ready to send our SYNCHRO 6.
        self.script_done = False
        self._script = self.script()
        self._tx = self.transmit()
        self._rx = self.receive()
        self._want = next(self._rx)

    # Engine interface ------------------------------------------------------
    def step(self):
        bins, prefixed, state = next(self._tx)
        if not self.states or self.states[-1][0] != state:
            self.states.append((state, self.tx_count, self.tx_time))
        self.line_out.send(bins, prefixed)
        p = self.profile
        self.tx_time += p.symbol if prefixed else p.size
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

    # Protocol ------------------------------------------------------------------
    def react(self):
        if self.script_done:
            return
        try:
            next(self._script)
        except StopIteration:
            self.script_done = True
        except soc.SocError as e:
            raise InitError(str(e)) from e

    def send(self, message):
        self.sent[message.code] = message
        self.soc.send(message.encode())

    def await_message(self, code):
        while not self.soc.messages:
            yield
        data = self.soc.messages.popleft()
        nsc = len(self.tx_tones) if code in (msg.O_PMD, msg.R_PMD) else None
        try:
            message = msg.decode(data, nsc)
        except msg.MessageError as e:
            raise InitError(f"VTU-{self.side}: {e}") from e
        if message.code != code:
            raise InitError(f"VTU-{self.side}: expected {msg.NAMES[code]}, "
                            f"got {msg.NAMES.get(message.code, hex(message.code))}")
        self.got[code] = message
        self.learnt(msg.NAMES[code], message)
        return message

    def await_choice(self):
        while not self.snr:
            yield
        self.choice = self.make_choice()
        return self.choice

    def pms(self, cls, choice, **extra):
        if choice.path is None:
            return cls(paths=(None, None), mapping=0xFF, **extra)
        return cls(paths=(choice.path, None), **extra)

    def pmd(self, cls, choice, **extra):
        if choice.path is None:
            zero = len(self.rx_tones)
            return cls(False, ((0, 0),) * zero, (0,) * zero, choice.status, **extra)
        return cls(choice.trellis, msg.tables(choice.table, self.rx_tones), choice.order,
                   choice.status, **extra)

    # Transmitter -----------------------------------------------------------------
    def training(self):
        reverb = link.reverb_bins(self.tx_dir, self.profile)
        segue = {k: -z for k, z in reverb.items()}
        for _ in range(TRAIN):
            yield reverb, False, "TRAIN"
        for _ in range(SEGUE1):
            yield segue, False, "SEGUE"

    def medley(self, state):
        i = 0
        while not self.synchro:
            self.react()
            rotation = soc.rotations(i, self.tx_tones, self.half)
            yield soc.medley(self.soc.take(SOC_OCTETS), rotation), True, state
            i += 1

    def synchro6(self, state):
        rotation = soc.rotations(0, self.tx_tones, self.half, reset=True)
        for i in range(len(soc.SYNCHRO)):
            yield soc.synchro(i, rotation), True, state

    def showtime(self, framing, pmd, state):
        if pmd is None or pmd.status != msg.SUCCESS or framing is None:
            while True:
                yield {}, True, f"{self.side}-SILENT"
        table = table_from(pmd, self.tx_tones, self.profile)
        order = trellis.G993Order(pmd.order)
        ptm_tx = ptm_tc.Transmitter()
        for packet in self.config.packets:
            ptm_tx.send(packet)
        framer = vdsl2_pmstc.Transmitter(framing, self.profile,
                                         {0: lambda n: ptm_tc.to_bearer(ptm_tx.take(n))})
        mapper = trellis.encode_bits if pmd.trellis else gdmt_data.map_bits
        while True:
            yield mapper(framer.symbol(), table, order), True, state

    # Receiver ---------------------------------------------------------------------
    def _acquire(self):
        """Bench acquisition: timing and equalizer from REVERB, then SEGUE."""
        p = self.profile
        n = p.size
        reverb = link.reverb_bins(self.rx_dir, p)
        start = SETTLE * n
        blocks = []
        for i in range(TRAIN - 2 * SETTLE):
            blocks.append(dmt.spectrum((yield (start + i * n, n))))
        mean = [sum(b[k] for b in blocks) / len(blocks) for k in range(n // 2)]
        q = {k: mean[k] / reverb[k] for k in self.rx_tones}
        lag = sum(q[k + 1] * q[k].conjugate() for k in self.rx_tones if k + 1 in q)
        boundary = round(-math.atan2(lag.imag, lag.real) * n / (2 * math.pi)) % n
        gain = {k: q[k] * dmt.rotation(k, boundary, n) for k in self.rx_tones}
        template = dmt.synthesize({k: gain[k] * reverb[k] for k in self.rx_tones}, 1.0, n)
        energy = sum(v * v for v in template)
        pos = start + boundary
        for _ in range(4 * TRAIN):
            block = yield (pos, n)
            if sum(a * b for a, b in zip(block, template)) / energy < -0.5:
                break
            pos += n
        else:
            raise InitError(f"VTU-{self.side}: no far SEGUE")
        self.inverse = {k: 1 / (g * dmt.rotation(k, p.window - p.prefix, n))
                        for k, g in gain.items()}
        self.weight = {k: abs(g) ** 2 for k, g in gain.items()}
        self.pos = pos + SEGUE1 * n          # First prefixed far symbol.

    def _symbol(self):
        p = self.profile
        samples = yield (self.pos, p.symbol)
        self.pos += p.symbol
        c = dmt.spectrum(samples[p.window:p.window + p.size])
        inverse = self.inverse
        return {k: c[k] * inverse[k] for k in self.rx_tones}

    def expecting_synchro(self):
        raise NotImplementedError

    def far_medley(self):
        """Decode far MEDLEY into the SOC until the far SYNCHRO 6 starts."""
        reset = soc.rotations(0, self.rx_tones, self.half, reset=True)
        errors = {k: 0.0 for k in self.rx_tones}
        j = 0
        while True:
            z = yield from self._symbol()
            if self.expecting_synchro() and soc.synchro_score(z, reset, self.weight) > 0.5:
                break
            rotation = soc.rotations(j, self.rx_tones, self.half)
            octets, sent = soc.read_medley(z, rotation, self.weight, SOC_OCTETS)
            if j < SNR_SYMBOLS:
                for k, v in z.items():
                    errors[k] += abs(v - sent[k]) ** 2
                if j + 1 == SNR_SYMBOLS:
                    self.snr = {k: 10 * math.log10(2 * SNR_SYMBOLS / max(e, 1e-30))
                                for k, e in errors.items()}
            self.soc.push(octets)
            self.react()
            j += 1
        # The first SYNCHRO 6 symbol is in; check the other fourteen.
        bad = 0
        for i in range(1, len(soc.SYNCHRO)):
            score = soc.synchro_score((yield from self._symbol()), reset, self.weight)
            bad += (score > 0) != (soc.SYNCHRO[i] == 3)
        if bad > 2:
            raise InitError(f"VTU-{self.side}: far SYNCHRO 6 pattern broken in {bad} symbols")
        self.learnt("synchro")

    def make_choice(self):
        raise NotImplementedError

    def showtime_rx(self):
        choice = self.choice
        if choice is None or choice.path is None:
            return
        ptm_rx = ptm_tc.Receiver(self.showtime_packets.append)
        deframer = vdsl2_pmstc.Receiver(choice.path, self.profile,
                                        {0: lambda data: ptm_rx.push(ptm_tc.from_bearer(data))})
        self.report, self.ptm = deframer.report, ptm_rx.report
        order = trellis.G993Order(choice.order)
        decode = trellis.decode_bits if choice.trellis else gdmt_data.unmap_bits
        while True:
            z = yield from self._symbol()
            deframer.symbol(decode(z, choice.table, order))


class Central(Endpoint):
    """The VTU-O: sends downstream, configures upstream."""
    side = "O"

    def script(self):
        c = self.config
        self.send(msg.OMsg1(tarsnrm=round(10 * c.margin_db)))
        yield from self.await_message(msg.R_MSG2)
        self.send(msg.OTps())
        yield from self.await_message(msg.R_TPS_ACK)
        choice = yield from self.await_choice()
        self.send(self.pms(msg.OPms, choice))
        yield from self.await_message(msg.R_PMS)
        self.send(self.pmd(msg.OPmd, choice))
        yield from self.await_message(msg.R_PMD)
        self.synchro = True               # O-P-SYNCHRO 6 acknowledges R-PMD.

    def make_choice(self):
        c = self.config
        return choose(self.snr, self.rx_tones, self.profile, c.up_margin_db, c.trellis, c.depth,
                      "up")

    def expecting_synchro(self):
        return self.synchro

    def transmit(self):
        yield from self.training()
        yield from self.medley("O-P-MEDLEY")
        yield from self.synchro6("O-P-SYNCHRO6")
        r_pms, r_pmd = self.got.get(msg.R_PMS), self.got.get(msg.R_PMD)
        yield from self.showtime(r_pms.paths[0] if r_pms else None, r_pmd, "O-SHOWTIME")

    def receive(self):
        yield from self._acquire()
        yield from self.far_medley()
        yield from self.showtime_rx()


class Remote(Endpoint):
    """The VTU-R: sends upstream, configures downstream."""
    side = "R"

    def script(self):
        o_msg1 = yield from self.await_message(msg.O_MSG1)
        self.target_db = o_msg1.tarsnrm / 10
        self.send(msg.RMsg2())
        yield from self.await_message(msg.O_TPS)
        self.send(msg.RTpsAck())
        yield from self.await_message(msg.O_PMS)
        choice = yield from self.await_choice()
        self.send(self.pms(msg.RPms, choice))
        yield from self.await_message(msg.O_PMD)
        self.send(self.pmd(msg.RPmd, choice))

    def make_choice(self):
        c = self.config
        return choose(self.snr, self.rx_tones, self.profile, self.target_db, c.trellis, c.depth,
                      "down")

    def expecting_synchro(self):
        return self.script_done and not self.soc.out

    def transmit(self):
        yield from self.training()
        state = "R-P-MEDLEY"
        i = 0
        while "synchro" not in self.far or self.tx_count < self.far["synchro"][1] + HANDOVER:
            self.react()
            rotation = soc.rotations(i, self.tx_tones, self.half)
            yield soc.medley(self.soc.take(SOC_OCTETS), rotation), True, state
            i += 1
        self.soc.acknowledged()               # O-P-SYNCHRO 6 acknowledged R-PMD.
        yield from self.synchro6("R-P-SYNCHRO6")
        o_pms, o_pmd = self.got.get(msg.O_PMS), self.got.get(msg.O_PMD)
        yield from self.showtime(o_pms.paths[0] if o_pms else None, o_pmd, "R-SHOWTIME")

    def receive(self):
        yield from self._acquire()
        yield from self.far_medley()
        yield from self.showtime_rx()


@dataclass
class Result:
    central: Central
    remote: Remote
    symbols: int

    @property
    def showtime(self):
        return all(e.state and e.state.endswith("SHOWTIME") for e in (self.central, self.remote))


def initialize(*, profile=PROFILE, metres=500, gauge=26, noise_psd=-140.0, delay=3000,
               reverse_delay=None, central=None, remote=None, seed=1, showtime_symbols=200,
               limit=20000):
    """Run both VTUs until each has decoded `showtime_symbols` codewords of
    far SHOWTIME (or delivered all far packets), or `limit` symbols pass."""
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    down = StreamLine("down", loop, delay, noise_psd, seed, profile)
    up = StreamLine("up", loop, delay if reverse_delay is None else reverse_delay, noise_psd,
                    seed + 1, profile)
    o = Central(central or Config(), profile, down, up)
    r = Remote(remote or Config(), profile, up, down)
    symbols = 0
    while symbols < limit and not (_finished(o, r, showtime_symbols)
                                   and _finished(r, o, showtime_symbols)):
        e = min((o, r), key=lambda x: x.tx_time)
        e.step()
        o.pump()
        r.pump()
        symbols += 1
    return Result(o, r, symbols)


def _finished(rx, tx, showtime_symbols):
    if tx.state is None:
        return False
    if tx.state.endswith("SILENT"):
        return True
    if not tx.state.endswith("SHOWTIME") or rx.report is None:
        return False
    if tx.config.packets:
        return len(rx.showtime_packets) >= len(tx.config.packets)
    return rx.report.codewords >= showtime_symbols


def frame_name(index, segmentation, first):
    """A SOC frame for logs: message (or segment), then index/segmentation."""
    if segmentation & 0x0F > 1:
        name = "segment"
    else:
        name = {soc.ACK_SEG: "ACK-SEG", soc.REPEAT_REQUEST: "REPEAT_REQUEST"}.get(
            first, msg.NAMES.get(first, f"{first:02X}"))
    return f"{name}[{index:02X}/{segmentation:02X}]"


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", choices=sorted(phy.G993_2_PROFILES), default="8b")
    ap.add_argument("--plan", choices=sorted(phy.BAND_PLANS), default="998ADE17")
    ap.add_argument("--metres", type=float, default=500)
    ap.add_argument("--noise", type=float, default=-140.0, help="white noise PSD, dBm/Hz")
    ap.add_argument("--margin", type=float, default=6.0, help="TARSNRM both ways, dB")
    ap.add_argument("--no-trellis", action="store_true")
    ap.add_argument("--packets", type=int, default=4, help="Ethernet-sized packets each way")
    a = ap.parse_args()
    profile = phy.g993_2(a.profile, a.plan)
    central = Config(margin_db=a.margin, up_margin_db=a.margin, trellis=not a.no_trellis,
                     packets=link.bench_packets(a.packets, seed=1))
    remote = Config(trellis=not a.no_trellis, packets=link.bench_packets(a.packets, seed=2))
    result = initialize(profile=profile, metres=a.metres, noise_psd=a.noise, central=central,
                        remote=remote)
    fs = vdsl2_pmstc.data_symbol_rate(profile)
    for e, other in ((result.central, result.remote), (result.remote, result.central)):
        print(f"VTU-{e.side}: " + " -> ".join(f"{s}@{i}" for s, i, _ in e.states))
        print("  SOC sent: " + " ".join(frame_name(*f) for f in e.soc.sent))
        ch = e.choice
        if ch and ch.path:
            bits = sum(x.bits for x in ch.table)
            print(f"  configures {e.rx_dir}: {bits} bits/symbol, trellis {ch.trellis}, "
                  f"SNRM {ch.snrm:.1f} dB, {ch.path}, net {float(ch.path.net_rate(fs)) / 1e6:.2f} Mbit/s")
        if e.report:
            good = sum(x == y for x, y in zip(e.showtime_packets, other.config.packets))
            print(f"  receives: {e.report.codewords} codewords, {e.report.corrected} corrected, "
                  f"{e.report.crc_errors} CRC errors, {good}/{len(other.config.packets)} packets")
    print(f"{result.symbols} symbols simulated; SHOWTIME: {result.showtime}")


if __name__ == "__main__":
    main()
