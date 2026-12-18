"""G.992.5 Annex A and split-band G.992.3 initialization through SHOWTIME.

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

Before those, from 8.13.3 and 8.13.4:

- 8.13.3 channel discovery: C/R-QUIET1..4, C/R-COMB1..3, the ICOMB2 time
  markers and C/R-MSG-FMT and C/R-MSG-PCB, three COMB or ICOMB symbols a
  bit. The ATU-R picks the C-TREF pilot from what it measured on C-COMB2.
  Either receiver may ask for subcarriers to be blacked out from
  transceiver training on.
- 8.13.4 transceiver training: C-REVERB1..4, C-TREF1 (512-symbol
  multiples, until the ATU-C has its upstream estimate), C-ECT, C-TREF2 or
  C-QUIET5, C-SEGUE1; R-REVERB1..4, R-QUIET4, R-QUIET5 (512-symbol
  multiples, until the ATU-R has its downstream estimate), R-ECT,
  R-SEGUE1. With FMT-C-PILOT the C-TREF pilot then carries {0,0} in every
  later ATU-C state but ECT and QUIET.

Receivers find the far signal from quiet-line energy, then classify their
own symbol-spaced windows against the averaged far COMB: +1 COMB or
REVERB, -1 ICOMB, 0 quiet (or C-TREF, with the pilot left out). Each
takes its symbol boundary and frequency-domain equalizer from the far
REVERB (C-REVERB3, R-REVERB2) and the cyclic prefix from the far SEGUE1.

Bench stand-ins: there is no G.994.1 phase, so both ATUs leave it at time
zero. Neither sends a line probe, ECT is quiet, power cutbacks are 0 dB,
NBPds is 0 and there is no windowing. Variable states end a bench-chosen
number of symbols inside their allowed windows. SHOWTIME sends no sync
symbols. The line model is adsl2plus_link's.
"""
from dataclasses import dataclass, field
from typing import Callable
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
SETTLE = link.SETTLE
C_QUIET1 = 512                   # 512..2048 after both leave G.994.1 (bench: together at 0).
LEN_C_COMB2 = 1024               # 1024 or 3872.
FLOOR = 64                       # Quiet windows for the noise floor.
COMB_AVERAGE = 64                # Far COMB1 windows averaged for the reference.
PILOT_WINDOWS = 128              # C-COMB2 windows measured for C-TREF pilot selection.
ESTIMATE = 128                   # Far REVERB windows averaged for the equalizer.
R_REVERB4_EXTRA = 16             # 0..80 beyond LEN_C-REVERB4.
SEGUE1 = 10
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

    def __init__(self, direction, loop, delay, noise_psd, seed, psd=None, profile=PROFILE):
        levels = psd if isinstance(psd, dict) else None
        reference = max(levels.values()) if levels else psd
        super().__init__(direction, loop, delay, noise_psd, seed, profile=profile, psd=reference)
        if levels is not None:
            if levels.keys() != self.gain.keys():
                raise ValueError('launch PSD must cover exactly the transmit tones')
            # Leave receiver noise referenced to the peak; shape voltage before the channel.
            for k in self.gain:
                self.gain[k] *= 10 ** ((levels[k] - reference) / 20)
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
    blackout: frozenset = frozenset()   # Subcarriers the far transmitter shall leave silent.
    c_tref1: int = 2                    # ATU-R: FMT-C-TREF1, LEN_C-TREF1 = 512 x this.
    c_tref2: bool = True                # ATU-R: C-TREF (not C-QUIET5) during R-ECT.
    r_quiet4: int = 0                   # ATU-C: FMT_R-QUIET4, LEN_R-QUIET4 = 512 x this.
    long_reverb: bool = False           # Ask for the extended R-REVERB1 and C-REVERB4.
    tx_psd: object = None               # Flat dBm/Hz or {tone: dBm/Hz}.
    vci: int = link.VCI                 # VPI 0, same circuit for transmit and receive.
    choose_params: Callable = None      # Optional receiver policy(direction, SNR, table, coded) -> Params.
    one_bit: bool = False               # Uncoded G.992.3 Figure 8-15, not trellis pairing.


def receiver_tables(snr_db, tones, nsc, margin_db, bimax, coded, pilot=None, *, one_bit=False):
    """Bench receiver policy: bits at the target margin, unity gains, zero-bit
    tones first in the ordering, then loaded tones by ascending index."""
    if one_bit and coded:
        raise ValueError('one-bit tones require uncoded initialization in this bench')
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)
    table = []
    for k in range(1, nsc):
        b = 0 if k == pilot or k not in tones else bitloading.tone_bits(
            snr_db[k], margin_db, gap, bimax, min_bits=1 if one_bit else 2)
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
        self.profile = line_out.profile
        self.n = self.profile.size
        self.nscds = self.profile.tones
        self.plus = self.nscds == 512
        self.tx_tones = link.tones_of(self.tx_dir, self.profile)
        self.rx_tones = tuple(k for k in link.tones_of(self.rx_dir, self.profile) if k not in config.blackout)
        self.pilot = None                 # The C-TREF pilot, once the ATU-R has chosen it.
        self.fixed_pilot = False          # Whether the ATU-C sends {0,0} on it.
        self.pos = 0                      # Next far sample this receiver windows.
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
        self.tx_time += self.profile.symbol if prefixed else self.n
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
    def _with_pilot(self, bins):
        """FMT-C-PILOT: the C-TREF pilot keeps {0,0} after C-TREF1 (8.13.4.1.2)."""
        if self.fixed_pilot and self.pilot in bins:
            bins[self.pilot] = complex(1, 1)
        return bins

    def _reverb(self):
        return self._with_pilot(msg.reverb(self.tx_dir, self.tx_tones))

    def _segue(self):
        return self._with_pilot({k: -z for k, z in msg.reverb(self.tx_dir, self.tx_tones).items()})

    def _quiet(self, state, count):
        for _ in range(count):
            yield {}, False, state

    def _comb(self, state, count, invert=False):
        bins = msg.comb(self.tx_dir, self.tx_tones)
        if invert:
            bins = {k: -z for k, z in bins.items()}
        for _ in range(count):
            yield bins, False, state

    def _comb_bits(self, state, bits):
        comb = msg.comb(self.tx_dir, self.tx_tones)
        icomb = {k: -z for k, z in comb.items()}
        for bit in bits:
            yield (icomb if bit else comb), False, state

    def _unprefixed(self, state, count, segue=False):
        for item in self._symbols(state, count, segue):
            yield item[0], False, state

    def _wait(self, state, bins, key, tail, minimum=0, maximum=None, multiple=1):
        """Unprefixed `bins` (a callable) for at least `minimum` symbols, until
        the receiver has learnt `key`, then `tail` more, rounded up to `multiple`."""
        sent = 0
        while sent < minimum or key not in self.far:
            yield bins(), False, state
            sent += 1
            if maximum is not None and sent > maximum:
                raise InitError(f"{self.side}: {state} timed out waiting for {key}")
        end = -(-(sent + tail) // multiple) * multiple
        if maximum is not None and end > maximum:
            raise InitError(f"{self.side}: {state} would exceed {maximum} symbols")
        for _ in range(end - sent):
            yield bins(), False, state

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

    def showtime(self, params):
        prefix = "C" if self.side == "C" else "R"
        if params.success != msg.SUCCESS or params.framing is None:
            while True:
                yield {}, True, f"{prefix}-SILENT"
        cells = atm.CellSource(lead_in=link.LEAD_IN)
        for packet in self.config.packets:
            for head, body in aal5.segment(packet, self.config.vci):
                cells.submit(head, body)
        framer = pmstc.Transmitter(params.framing, {0: cells.take})
        mapper = trellis.encode_bits if params.trellis else gdmt_data.map_bits
        pilot = self.pilot if self.side == "C" else None
        while True:
            points = mapper(framer.symbol(), params.table, params.order)
            if pilot is not None:
                points[pilot] = complex(1, 1)
            yield points, True, f"{prefix}-SHOWTIME"

    # Receiver helpers: channel discovery and training -------------------------
    def _window(self):
        """Spectrum of the next unprefixed far window on this receiver's grid."""
        samples = yield (self.pos, self.n)
        self.pos += self.n
        return dmt.spectrum(samples)

    def _onset(self, name, maximum):
        """Quiet-line noise floor, then the first windows of far COMB."""
        tones = [k for k in msg.COMB_TONES[self.rx_dir] if k in link.tones_of(self.rx_dir, self.profile)]
        energy = lambda c: sum(abs(c[k]) ** 2 for k in tones)
        floor = 0.0
        for _ in range(FLOOR):
            floor += energy((yield from self._window())) / FLOOR
        self.floor = floor
        # The narrow Annex L passband leaves only R-COMB bin 12. A single
        # noise peak there can otherwise trigger well before the transmitter.
        # Confirm on the window normally discarded after a possible straddle.
        confirm = len(tones) == 1
        previous = False
        for _ in range(maximum + int(confirm)):
            loud = energy((yield from self._window())) > 10 * floor
            if loud and (previous or not confirm):
                break
            previous = loud
        else:
            raise InitError(f"{self.side}: no far {name}")
        if not confirm:
            yield from self._window()
        total = {k: 0j for k in tones}
        for _ in range(COMB_AVERAGE):
            c = yield from self._window()
            for k in tones:
                total[k] += c[k] / COMB_AVERAGE
        self.comb_ref = total

    def _comb_window(self):
        return self._comb_score((yield from self._window()))

    def _comb_score(self, c):
        """+1 for far COMB or REVERB, -1 for ICOMB, near 0 for quiet."""
        ref = self.comb_ref
        top = sum((c[k] * ref[k].conjugate()).real for k in ref)
        return top / sum(abs(z) ** 2 for z in ref.values())

    def _await(self, value, name, maximum, score=None, run=2):
        """Windows until `run` in a row classify as `value`; returns the first."""
        score = score or self._comb_window
        found = []
        for _ in range(maximum):
            start = self.pos
            s = yield from score()
            if (value > 0 and s > 0.5) or (value < 0 and s < -0.5) or (value == 0 and abs(s) < 0.25):
                found.append(start)
                if len(found) == run:
                    return found[0]
            else:
                found = []
        raise InitError(f"{self.side}: no far {name}")

    def _messages(self, marker, lengths):
        """Read discovery messages after the 10-symbol ICOMB2 starting at `marker`.
        `lengths` yields each message's symbol count from the ones before."""
        self.pos = marker + 10 * self.n
        out = []
        for parse in lengths:
            count, cls, name, args = parse(out)
            part = []
            for _ in range(count):
                part.append(self._comb_score((yield from self._window())))
            out.append(msg.parse_discovery(cls, part, name, *args))
        return out

    def _far_reverb(self):
        bins = msg.reverb(self.rx_dir, self.rx_tones)
        if self.rx_dir == "down" and self.fixed_pilot:
            bins[self.pilot] = complex(1, 1)
        return bins

    def _estimate(self, start):
        """Boundary and equalizer from far REVERB windows from `start` on.
        Leaves this receiver on the far symbol grid."""
        reverb = self._far_reverb()
        blocks = []
        self.pos = start
        for _ in range(ESTIMATE):
            blocks.append((yield from self._window()))
        mean = {k: sum(b[k] for b in blocks) / len(blocks) for k in self.rx_tones}
        q = {k: mean[k] / reverb[k] for k in self.rx_tones}
        lag = sum(q[k + 1] * q[k].conjugate() for k in self.rx_tones if k + 1 in q)
        boundary = round(-math.atan2(lag.imag, lag.real) * self.n / (2 * math.pi)) % self.n
        gain = {k: q[k] * dmt.rotation(k, boundary, self.n) for k in self.rx_tones}
        # The pilot (in C-TREF) is left out so it cannot pass for REVERB.
        tones = [k for k in self.rx_tones if k != self.pilot]
        self.template = dmt.synthesize({k: gain[k] * reverb[k] for k in tones}, 1.0, self.n)
        self.template_energy = sum(v * v for v in self.template)
        self.inverse = {k: 1 / (g * dmt.rotation(k, self.profile.window - self.profile.prefix, self.n))
                        for k, g in gain.items()}
        self.weight = {k: abs(g) ** 2 for k, g in gain.items()}   # For maximum-ratio combining.
        self.reverb_rx = reverb
        self.pos = start + boundary

    def _aligned_score(self):
        """Unprefixed far window against the REVERB template: +1, -1 or 0."""
        block = yield (self.pos, self.n)
        self.pos += self.n
        return sum(a * b for a, b in zip(block, self.template)) / self.template_energy

    def _segue1(self, maximum):
        """The far SEGUE1, after which the far symbols carry the cyclic prefix."""
        start = yield from self._await(-1, "SEGUE1", maximum, self._aligned_score, run=1)
        self.pos = start + SEGUE1 * self.n

    def _symbol(self):
        """Equalized subcarriers of the next prefixed far symbol."""
        samples = yield (self.pos, self.profile.symbol)
        self.pos += self.profile.symbol
        w = self.profile.window
        c = dmt.spectrum(samples[w:w + self.n])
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
            sent = msg.medley(self.rx_dir, i, self.rx_tones, nsc=self.nscds if self.rx_dir == 'down' else 32)
            if self.rx_dir == "down" and self.fixed_pilot:
                sent[self.pilot] = complex(1, 1)
            for k, z in (yield from self._symbol()).items():
                errors[k] += abs(z - sent[k]) ** 2
            if i + 1 >= 64:
                self.snr = {k: 10 * math.log10(2 * (i + 1) / max(e, 1e-30)) for k, e in errors.items()}

    def params_tones(self):
        """Subcarriers good enough for 4-QAM PARAMS (named in our MSG2)."""
        pilot = self.pilot if self.rx_dir == "down" else None
        tones = tuple(k for k in self.rx_tones if k != pilot and self.snr.get(k, -99) >= PARAMS_SNR_DB)
        if len(tones) < 4:
            raise InitError(f'{self.side}: fewer than four usable PARAMS tones')
        return tones

    def _choose(self, margin_db, bimax):
        nsc = self.nscds if self.rx_dir == 'down' else msg.NSC['up']
        pilot = self.pilot if self.rx_dir == "down" else None
        coded = self.config.trellis
        table, order, snrm = receiver_tables(self.snr, set(self.rx_tones), nsc, margin_db, bimax,
                                             coded, pilot, one_bit=self.config.one_bit)
        if self.config.choose_params is not None:
            return self.config.choose_params(self.rx_dir, self.snr, table, coded)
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
        reassembler = aal5.Reassembler(self.config.vci)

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
        self.c_fmt = msg.CMsgFmt(r_reverb1=config.long_reverb, c_reverb4=config.long_reverb,
                                 r_quiet4=config.r_quiet4, blackout=bool(config.blackout))
        self.c_pcb = msg.CMsgPcb(hook=msg.HOOK_NOT_CAPABLE, blackout=frozenset(config.blackout))
        super().__init__(config, line_out, line_in)

    def discovery(self):
        quiet = lambda: {}
        yield from self._quiet("C-QUIET1", C_QUIET1)
        yield from self._comb("C-COMB1", 128)
        yield from self._quiet("C-QUIET2", 256)
        yield from self._comb("C-COMB2", LEN_C_COMB2)
        yield from self._wait("C-QUIET3", quiet, "r_quiet3", HANDOVER, 256, 906)
        yield from self._comb("C-COMB3", 64)
        yield from self._comb("C-ICOMB2", 10, invert=True)
        yield from self._comb_bits("C-MSG-FMT", msg.discovery_bits(self.c_fmt.bits()))
        yield from self._comb_bits("C-MSG-PCB", msg.discovery_bits(self.c_pcb.bits(self.c_fmt.blackout)))
        yield from self._wait("C-QUIET4", quiet, "r_reverb1", HANDOVER, 314, 474 + 3 * self.nscds)

    def training(self):
        r_fmt, r_pcb = self.far["r_fmt"][0], self.far["r_pcb"][0]
        self.tx_tones = tuple(k for k in self.tx_tones if k not in r_pcb.blackout)
        self.pilot = r_pcb.c_pilot
        if self.pilot not in self.tx_tones:
            raise InitError(f"C: C-PILOT {self.pilot} is not in the downstream MEDLEYset")
        long_r1 = self.c_fmt.r_reverb1 or r_fmt.r_reverb1
        long_c4 = self.c_fmt.c_reverb4 or r_fmt.c_reverb4
        yield from self._unprefixed("C-REVERB1", (592 if long_r1 else 272) + 512 * self.c_fmt.r_quiet4 - 80)
        tref = {self.pilot: complex(1, 1)}
        yield from self._wait("C-TREF1", lambda: tref, "up_estimate", 0, 512 * r_fmt.c_tref1, 15872, 512)
        self.fixed_pilot = r_fmt.c_pilot
        yield from self._unprefixed("C-REVERB2", 64)
        yield from self._quiet("C-ECT", 512)
        yield from self._wait("C-REVERB3", self._reverb, "r_reverb3", HANDOVER, 448, 15936)
        if r_fmt.c_tref2:
            for _ in range(576):
                yield tref, False, "C-TREF2"
        else:
            yield from self._quiet("C-QUIET5", 576)
        yield from self._unprefixed("C-REVERB4", 1024 if long_c4 else 256)
        yield from self._unprefixed("C-SEGUE1", SEGUE1, segue=True)

    def transmit(self):
        yield from self.discovery()
        yield from self.training()
        yield from self._bits("C-MSG1", msg.msg1_bits(self.c_msg1))
        yield from self._until("C-REVERB5", "r_medley", HANDOVER, 218 + LEN_MSG1["R"])
        yield from self._symbols("C-SEGUE2", SEGUE, segue=True)
        length = msg.len_medley(self.c_msg1, self.far["r_msg1"][0])
        for i in range(length):
            yield self._with_pilot(msg.medley("down", i, self.tx_tones, nsc=self.nscds)), True, "C-MEDLEY"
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
        for bins in msg.params_symbols(up.bits(msg.NSC["up"], plus=self.plus), tones):
            if self.pilot not in tones:
                bins[self.pilot] = complex(1, 1)             # Fixed {0,0} on C-TREF.
            yield bins, True, "C-PARAMS"
        yield from self._until("C-REVERB7", "r_reverb7", REVERB7_TAIL)
        yield from self._symbols("C-SEGUE4", SEGUE, segue=True)
        yield from self.showtime(self.far["r_params"][0])

    def receive(self):
        # Channel discovery: R-COMB1, R-QUIET2, R-COMB2, R-QUIET3, then the messages.
        yield from self._onset("R-COMB1", 4396 + 2048)
        yield from self._await(0, "R-QUIET2", 128)
        yield from self._await(1, "R-COMB2", 714 + 3872 + 64)
        yield from self._await(0, "R-QUIET3", 256 + 64)
        self.learnt("r_quiet3")
        yield from self._await(1, "R-COMB3", 410 + 3 * msg.NSC["up"] + 128)
        marker = yield from self._await(-1, "R-ICOMB2", 64 + 16)
        nscds = self.nscds
        r_fmt, r_pcb = yield from self._messages(marker, (
            lambda _: (msg.fmt_length(), msg.RMsgFmt, "R-MSG-FMT", ()),
            lambda m: (msg.r_pcb_length(m[0].blackout, nscds), msg.RMsgPcb, "R-MSG-PCB", (m[0].blackout,))))
        if not 0 < r_pcb.c_pilot < nscds:
            raise InitError(f"C: R-MSG-PCB names C-PILOT {r_pcb.c_pilot}")
        self.learnt("r_fmt", r_fmt)
        self.learnt("r_pcb", r_pcb)
        self.learnt("r_reverb1")                       # It follows R-MSG-PCB at once.
        # Transceiver training: the upstream estimate from R-REVERB2, in the
        # last 512 symbols of LEN_C-TREF1 (8.13.4.1.2). Receive and transmit
        # samples share this ATU's clock.
        long_r1 = self.c_fmt.r_reverb1 or r_fmt.r_reverb1
        r_reverb2 = self.pos + ((592 if long_r1 else 272) + 512 * self.c_fmt.r_quiet4) * self.n
        while self.state != "C-TREF1":
            yield from self._window()
        tref1 = self.states[-1][2]
        yield from self._estimate(max(r_reverb2 + SETTLE * self.n, tref1 + 512 * (r_fmt.c_tref1 - 1) * self.n))
        self.learnt("up_estimate")
        yield from self._await(0, "R-QUIET5", 15888 + 64, self._aligned_score)
        yield from self._await(1, "R-REVERB3", 16384 + 64, self._aligned_score)
        self.learnt("r_reverb3")
        long_c4 = self.c_fmt.c_reverb4 or r_fmt.c_reverb4
        yield from self._segue1(64 + 512 + (1024 if long_c4 else 256) + 80 + 64)
        yield from self._hunt("R-SEGUE2", 192 + LEN_MSG1["C"] + 64)
        r_msg1 = msg.parse_msg1(msg.RMsg1, (yield from self._read_bits(LEN_MSG1["R"])), "R-MSG1")
        self.learnt("r_msg1", r_msg1)
        self.learnt("r_medley")
        yield from self._medley(msg.len_medley(self.c_msg1, r_msg1))
        self.learnt("msg2_up", self.params_tones())
        self.learnt("up_params", self._choose(self.config.up_margin_db, r_msg1.bimax))
        for _ in range(EXCHMARKER):
            yield from self._symbol()
        r_msg2 = msg.parse_msg2((yield from self._read_bits(self.nscds + 16)), "R-MSG2")
        self.learnt("r_msg2", r_msg2)
        self.learnt("r_reverb6")
        yield from self._hunt("R-SEGUE3", 2000 + 1)
        tones = self.far["msg2_up"][0]
        count = msg.params_length(self.nscds, tones, plus=self.plus)
        points = []
        for _ in range(count):
            points.append((yield from self._symbol()))
        self.learnt("r_params", msg.parse_params(points, tones, self.nscds, "R-PARAMS", plus=self.plus))
        self.learnt("r_reverb7")
        yield from self._hunt("R-SEGUE4", 4096)
        yield from self._showtime_rx(self.far["up_params"][0])


class Remote(Endpoint):
    side = "R"

    def __init__(self, config, line_out, line_in):
        self.r_msg1 = msg.RMsg1(ca_medley=config.ca_medley)
        # Without C-TREF during R-ECT the ATU-R must ask for the long C-REVERB4 (8.13.4.2.7).
        self.r_fmt = msg.RMsgFmt(r_reverb1=config.long_reverb,
                                 c_reverb4=config.long_reverb or not config.c_tref2,
                                 c_tref1=config.c_tref1, blackout=bool(config.blackout),
                                 c_tref2=config.c_tref2, c_pilot=True)
        super().__init__(config, line_out, line_in)

    def discovery(self):
        quiet = lambda: {}
        yield from self._wait("R-QUIET1", quiet, "c_quiet2", HANDOVER, 640, 4396)
        yield from self._comb("R-COMB1", 128)
        yield from self._wait("R-QUIET2", quiet, "c_quiet3", HANDOVER, 64 + 1024, 714 + 3872)
        yield from self._comb("R-COMB2", 256)
        yield from self._wait("R-QUIET3", quiet, "c_quiet4", HANDOVER, 266, 410 + 3 * msg.NSC["up"])
        yield from self._comb("R-COMB3", 64)
        yield from self._comb("R-ICOMB2", 10, invert=True)
        r_pcb = msg.RMsgPcb(c_pilot=self.pilot, hook=msg.HOOK_NOT_CAPABLE,
                            blackout=frozenset(self.config.blackout))
        self.r_pcb = r_pcb
        yield from self._comb_bits("R-MSG-FMT", msg.discovery_bits(self.r_fmt.bits()))
        yield from self._comb_bits("R-MSG-PCB", msg.discovery_bits(r_pcb.bits(self.r_fmt.blackout, self.nscds)))

    def training(self):
        c_fmt, c_pcb = self.far["c_fmt"][0], self.far["c_pcb"][0]
        self.tx_tones = tuple(k for k in self.tx_tones if k not in c_pcb.blackout)
        long_r1 = c_fmt.r_reverb1 or self.r_fmt.r_reverb1
        long_c4 = c_fmt.c_reverb4 or self.r_fmt.c_reverb4
        yield from self._unprefixed("R-REVERB1", 592 if long_r1 else 272)
        yield from self._quiet("R-QUIET4", 512 * c_fmt.r_quiet4)
        yield from self._wait("R-REVERB2", self._reverb, "c_reverb2", HANDOVER, 432, 15888)
        yield from self._wait("R-QUIET5", lambda: {}, "down_estimate", 0, 1024, 16384, 512)
        yield from self._unprefixed("R-REVERB3", 64)
        yield from self._quiet("R-ECT", 512)
        yield from self._unprefixed("R-REVERB4", (1024 if long_c4 else 256) + R_REVERB4_EXTRA)
        yield from self._unprefixed("R-SEGUE1", SEGUE1, segue=True)

    def transmit(self):
        yield from self.discovery()
        yield from self.training()
        yield from self._until("R-REVERB5", "c_reverb5", HANDOVER, 192 + LEN_MSG1["C"])
        yield from self._symbols("R-SEGUE2", SEGUE, segue=True)
        yield from self._bits("R-MSG1", msg.msg1_bits(self.r_msg1))
        length = msg.len_medley(self.far["c_msg1"][0], self.r_msg1)
        for i in range(length):
            yield msg.medley("up", i, self.tx_tones), True, "R-MEDLEY"
        yield from self._symbols("R-EXCHMARKER", EXCHMARKER)
        tones = self.params_tones()
        yield from self._bits("R-MSG2", msg.msg2_bits("down", tones, nsc=self.nscds))
        self.msg2_down = tones
        sent = 0
        while sent < R_REVERB6_MIN or "c_msg2" not in self.far or "down_params" not in self.far:
            yield self._reverb(), True, "R-REVERB6"
            sent += 1
            if sent > 2000:
                raise InitError("R: R-REVERB6 timed out")
        yield from self._symbols("R-SEGUE3", SEGUE, segue=True)
        down = self.far["down_params"][0]
        for bins in msg.params_symbols(down.bits(self.nscds, plus=self.plus), self.far["c_msg2"][0]):
            yield bins, True, "R-PARAMS"
        yield from self._until("R-REVERB7", "c_reverb7", REVERB7_TAIL)
        yield from self._symbols("R-SEGUE4", SEGUE, segue=True)
        yield from self.showtime(self.far["c_params"][0])

    def _choose_pilot(self):
        """C-TREF pilot: the C-COMB tone in the downstream MEDLEYset with the
        best SNR over C-COMB2 (8.13.3.2.11). It is then left out of the
        classifier, since C-TREF sends it alone."""
        error = {k: 0.0 for k in self.comb_ref}
        for _ in range(PILOT_WINDOWS):
            c = yield from self._window()
            for k in error:
                error[k] += abs(c[k] - self.comb_ref[k]) ** 2
        snr = {k: abs(self.comb_ref[k]) ** 2 * PILOT_WINDOWS / max(e, 1e-30)
               for k, e in error.items() if k in self.rx_tones}
        self.pilot = max(snr, key=snr.get)
        del self.comb_ref[self.pilot]

    def receive(self):
        # Channel discovery: C-COMB1 and C-COMB2 (choosing the pilot), then the messages.
        yield from self._onset("C-COMB1", 4204 + 2048)
        yield from self._await(0, "C-QUIET2", 128)
        self.learnt("c_quiet2")
        yield from self._await(1, "C-COMB2", 256 + 64)
        yield from self._choose_pilot()
        yield from self._await(0, "C-QUIET3", 3872)
        self.learnt("c_quiet3")
        yield from self._await(1, "C-COMB3", 906 + 128)
        marker = yield from self._await(-1, "C-ICOMB2", 64 + 16)
        c_fmt, c_pcb = yield from self._messages(marker, (
            lambda _: (msg.fmt_length(), msg.CMsgFmt, "C-MSG-FMT", ()),
            lambda m: (msg.c_pcb_length(m[0].blackout), msg.CMsgPcb, "C-MSG-PCB", (m[0].blackout,))))
        self.learnt("c_fmt", c_fmt)
        self.learnt("c_pcb", c_pcb)
        self.learnt("c_quiet4")
        # Transceiver training: C-REVERB1, C-TREF1, then C-REVERB2 marks C-ECT.
        yield from self._await(1, "C-REVERB1", 474 + 3 * self.nscds + 64)
        yield from self._await(0, "C-TREF1", 592 + 512 * 31)
        start = yield from self._await(1, "C-REVERB2", 15872 + 64)
        self.learnt("c_reverb2")
        self.fixed_pilot = self.r_fmt.c_pilot
        yield from self._estimate(start + (64 + 512 + SETTLE) * self.n)        # C-REVERB3.
        self.learnt("down_estimate")
        long_c4 = c_fmt.c_reverb4 or self.r_fmt.c_reverb4
        yield from self._segue1(15936 + 576 + (1024 if long_c4 else 256) + 64)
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
        count = msg.params_length(msg.NSC["up"], tones, plus=self.plus)
        points = []
        for _ in range(count):
            points.append((yield from self._symbol()))
        self.learnt("c_params", msg.parse_params(points, tones, msg.NSC["up"], "C-PARAMS", plus=self.plus))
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
               central=None, remote=None, seed=1, showtime_symbols=400, limit=30000, profile=PROFILE):
    """Run both ATUs until each has decoded `showtime_symbols` of far SHOWTIME
    (or delivered all far packets), or `limit` symbols pass."""
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    central, remote = central or Config(), remote or Config()
    if (profile.tones not in (256, 512) or profile.spacing != 4312.5 or profile.prefix != profile.tones//8
            or not profile.upstream or max(profile.upstream) >= 32 or not profile.downstream
            or min(profile.downstream) < 32):
        raise ValueError('expected ADSL2 or ADSL2+ split-band POTS grid')
    down = StreamLine("down", loop, delay, noise_psd, seed, central.tx_psd, profile)
    up = StreamLine("up", loop, delay if reverse_delay is None else reverse_delay, noise_psd,
                    seed + 1, remote.tx_psd, profile)
    c = Central(central, down, up)
    r = Remote(remote, up, down)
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
