"""Annex C PCM bench for G.992.1 Figures C.21 and C.22.

The clocks are nominal. Each path acquires sample delay from REVERB.
Repeated training intervals are represented by their durations and sampled
at their transitions. The bench samples one full sliding
window of MEDLEY by default. Control and payload traverse real DMT samples.
"""
import argparse
import math
import random
from functools import lru_cache
from itertools import chain, islice

import aal5
import annex_c as ac
import atm
import bitloading as bl
import dmt
import gdmt_data as data
import gdmt_init as init
import gdmt_messages as msg
import gdmt_training as training
import maintenance
import oam
import stm
from ghs_negotiation import ANNEX_OPTION, DEFAULT_CAPABILITIES, TRAINING, AnnexA
from ghs_pcm import simulate_negotiation


SEARCH_BLOCKS = 32


class Path:
    """One direction with independently configurable NEXT and FEXT noise."""

    def __init__(self, side, gain, noise, next_noise, dual, seed, delay=0):
        if not isinstance(delay, int) or not 0 <= delay < SEARCH_BLOCKS * dmt.N:
            raise ValueError(f"Annex C delay must be 0..{SEARCH_BLOCKS*dmt.N-1} samples")
        self.delay = delay
        self.boundary = 0
        self.side, self.gain, self.dual = side, gain, dual
        self.noise, self.next_noise = noise, next_noise
        self.rng = random.Random(seed)
        self.n_pcb = 0
        self.scale = training.PILOT_LEVEL / math.sqrt(2) if side == "C" else 1 / 64
        self.gains = {}

    def channel(self, samples, far):
        sigma = self.noise if far else self.next_noise
        if sigma:
            return tuple(self.gain * x + self.rng.gauss(0, sigma) for x in samples)
        return tuple(self.gain * x for x in samples)

    def wire(self, symbols):
        """Delayed PCM. Each (samples, FEXT) pair contributes a contiguous block."""
        yield self.channel((0.,) * self.delay, True)
        for samples, far in symbols:
            yield self.channel(samples, far)

    def receive(self, symbols, width=dmt.SYMBOL):
        """Reblock the delayed stream using only the receiver's timing estimate."""
        chunks = self.wire(symbols)
        buffer = list(next(chunks))
        start = self.boundary
        for block in chunks:
            buffer.extend(block)
            if len(buffer) < start + width:
                raise ValueError("REVERB timing falls after the available samples")
            yield tuple(buffer[start:start+width])
            del buffer[:start+width]
            start = 0

    def acquire_pilot(self):
        """Resolve A48 window phase before R-REVERB1 using received PCM only."""
        symbols = ((ac.pilot(i), ac.fext("C", i, False)) for i in range(ac.SYMBOLS + 2))
        samples = tuple(chain.from_iterable(self.wire(symbols)))
        # The pilot has constant power over a block. Locate its onset to
        # within half a symbol before resolving the window phase on A48.
        energy = [dmt.dot(samples[i:i+dmt.N], samples[i:i+dmt.N])
                  for i in range(0, (SEARCH_BLOCKS+1)*dmt.N, dmt.N)]
        threshold = max(energy) / 2
        first = next((i for i, value in enumerate(energy) if value > threshold), None)
        if first is None:
            raise ValueError("missing C-PILOT1")
        start = max(0, first*dmt.N - dmt.N//2)
        return ac.acquire_pilot(samples[start:])

    def train(self):
        """Estimate fractional-symbol timing over one cycle of repeated REVERB.

        The mean of all 345 blocks preserves the phase ramp even if some
        blocks straddle a silent NEXT window. Discard the leading transient.
        """
        ref = training.c_reverb_bins() if self.side == "C" else training.r_reverb_bins()
        active = dmt.synthesize(ref, self.scale)
        quiet = dmt.synthesize({64: 1+1j} if self.side == "C" else {}, self.scale)
        symbols = []
        for i in range(ac.SYMBOLS + SEARCH_BLOCKS):
            far = ac.fext(self.side, i, False)
            symbols.append((active if self.dual or far else quiet, far))
        samples = tuple(chain.from_iterable(self.wire(symbols)))
        start = SEARCH_BLOCKS * dmt.N
        stop = start + ac.SYMBOLS * dmt.N
        mean = [sum(samples[i:stop:dmt.N]) / ac.SYMBOLS for i in range(start, start+dmt.N)]
        z = dmt.spectrum(mean)
        bins = [k for k in ref if k != 64]
        eq = init.Equalizer(z, ref, bins)
        # Phase slope gives timing modulo N. Resolve whole symbols at
        # the quiet-to-REVERB transition, excluding the persistent pilot.
        template = dmt.synthesize({k: ref[k] for k in bins}, self.scale)
        first_active = next(i for i, (_, far) in enumerate(symbols) if self.dual or far)
        scores = [abs(dmt.dot(template, samples[i:i+dmt.N]))
                  for i in range(eq.boundary, eq.boundary+(SEARCH_BLOCKS+12)*dmt.N, dmt.N)]
        threshold = max(scores) * .5
        first = next((i for i, score in enumerate(scores) if score > threshold), None)
        if first is None or not first_active <= first < first_active + SEARCH_BLOCKS:
            raise ValueError("missing REVERB onset")
        self.boundary = eq.boundary + (first-first_active)*dmt.N
        observations = []
        for i, (_, far) in enumerate(symbols[:ac.SYMBOLS]):
            if far:
                start = self.boundary + i * dmt.N
                observations.append(dmt.spectrum(samples[start:start+dmt.N]))
        self.gains = {k: sum(z[k] for z in observations) / len(observations) / v
                      for k, v in ref.items()}

    def reversal_signs(self, window, reversed_at, prefix):
        """Stream received REVERB polarities. The sender may switch mid-stream."""
        ref = training.c_reverb_bins() if self.side == "C" else training.r_reverb_bins()
        quiet = {64: 1+1j} if self.side == "C" else {}
        inverted = {k: z if k == 64 else -z for k, z in ref.items()}
        def render(points):
            samples = dmt.synthesize(points, self.scale)
            return dmt.with_prefix(samples) if prefix else samples
        normal, inverse, idle = map(render, (ref, inverted, quiet))

        def send():
            for i in window:
                far = ac.fext(self.side, i, prefix)
                symbol = inverse if reversed_at(i) else normal
                yield symbol if self.dual or far else idle, far

        template = dmt.synthesize({k: self.gains[k]*z for k, z in ref.items() if k != 64}, 1.)
        energy = dmt.dot(template, template)
        if energy <= 0:
            raise msg.MessageError("missing REVERB")
        width = dmt.SYMBOL if prefix else dmt.N
        blocks = self.receive(send(), width)
        for i in window:
            block = next(blocks, None)
            if block is None:
                raise msg.MessageError(f"short {self.side} reversal capture")
            if not ac.fext(self.side, i, prefix):
                yield None
                continue
            correlation = dmt.dot(template, block[-dmt.N:]) / energy
            yield 1 if correlation >= .5 else -1 if correlation <= -.5 else 0

    def segue(self, name):
        """Validate the prefixed exchange reversals on their assigned slots."""
        interval = ac.interval(self.side, name)
        window = range(interval.start - 32, interval.stop)
        signs = self.reversal_signs(window, interval.__contains__, True)
        for i, sign in zip(window, signs):
            if sign is not None and sign != (-1 if i in interval else 1):
                raise msg.MessageError(f"invalid {self.side}-{name} reversal at {i}")

    def measure(self, advance=True, length=ac.SYMBOLS):
        @lru_cache(maxsize=512)
        def symbol(sequence):
            ref = ac.medley_reference(self.side, sequence)
            return dmt.with_prefix(dmt.synthesize(ref, self.scale))

        def received():
            period = 511 if self.side == "C" else 63
            for slot, index in islice(ac.medley_indices(self.side, self.dual, advance), length):
                if index is None:
                    points = {64: 1+1j} if self.side == "C" else {}
                    samples = dmt.with_prefix(dmt.synthesize(points, self.scale))
                else:
                    samples = symbol(index % period)
                yield samples, ac.fext(self.side, slot)

        self.gains, far, near = ac.analyze(self.side, self.receive(received()), self.dual)
        # C.6.2. Gains come exclusively from FEXT MEDLEY observations.
        power = sum(abs(g / self.scale)**2 for g in self.gains.values()) / len(self.gains)
        self.attenuation = -10 * math.log10(power)
        symbol.cache_clear()
        return far, near

    def exchange(self, name, bodies, corrupt=None):
        """Each body has a separate CRC. RATES1 has an additional 32-bit prefix."""
        binary = name == "RATES1"
        bits = msg.bytes_to_bits(msg.PREFIX) if binary else []
        for body in bodies:
            bits.extend(msg.with_crc(body))
        if corrupt is not None:
            bits[corrupt] ^= 1
        carriers = msg.C_MSG_CARRIERS if self.side == "C" else msg.R_MSG_CARRIERS
        ref = training.c_reverb_bins() if self.side == "C" else training.r_reverb_bins()

        @lru_cache(maxsize=256)
        def waveform(value):
            if binary:
                points = {k: -v if value and k != 64 else v for k, v in ref.items()}
            else:
                points = init.byte_bins(value, carriers)
                if self.side == "C":
                    points[64] = 1+1j
            return dmt.with_prefix(dmt.synthesize(points, self.scale))

        # Slots between message symbols carry pilot only (C) or silence (R).
        slots = [i for i in ac.interval(self.side, name) if ac.fext(self.side, i)]
        width = 1 if binary else 8
        if len(bits) != len(slots) * width:
            raise ValueError(f"{name} does not fill its FEXT window")
        received = []
        interval = ac.interval(self.side, name)
        gap = dmt.with_prefix(dmt.synthesize({64: 1+1j} if self.side == "C" else {}, self.scale))

        def send():
            stream = iter(range(0, len(bits), width))
            for index in interval:
                far = ac.fext(self.side, index)
                if far:
                    start = next(stream)
                    yield waveform(msg.value_of(bits[start:start+width])), True
                else:
                    yield gap, False

        for index, samples in zip(interval, self.receive(send())):
            if not ac.fext(self.side, index):
                continue
            z = dmt.spectrum(samples[dmt.CP:])
            if binary:
                dot = sum((z[k] * (self.gains[k] * v).conjugate()).real
                          for k, v in ref.items() if k != 64)
                received.append(int(dot < 0))
            else:
                for i in range(4):
                    point = sum(z[k+i] * self.gains[k+i].conjugate() for k in carriers)
                    received.extend([int(point.real < 0), int(point.imag < 0)])
        if binary:
            if msg.bits_to_bytes(received[:32]) != msg.PREFIX:
                raise msg.MessageError("RATES1 prefix")
            received = received[32:]
        output = []
        for body in bodies:
            n = len(body) + 16
            output.append(msg.check_crc(received[:n], self.side + "-" + name))
            received = received[n:]
        return output


class ReversalDetector:
    """Require a REVERB baseline and two inverted FEXT observations."""

    def __init__(self, side, earliest, latest):
        self.side = side
        self.earliest, self.latest = earliest, latest
        self.baseline = self.inverted = 0
        self.detected = None

    def push(self, index, sign):
        if sign == 1:
            if self.detected is not None:
                raise msg.MessageError(f"{self.side}-SEGUE1 ended early")
            self.baseline += 1
            self.inverted = 0
        elif sign == -1:
            if index < self.earliest or self.baseline < 2:
                raise msg.MessageError(f"unexpected {self.side}-SEGUE1 reversal")
            self.inverted += 1
            if self.inverted == 2 and self.detected is None:
                self.detected = index
        elif sign == 0:
            self.inverted = 0
        if index >= self.latest and self.detected is None:
            raise msg.MessageError(f"{self.side}-SEGUE1 acquisition timed out")


def enter_exchange(down, up, turnaround=0):
    """C.7.5.4 and C.7.8. Clock both paths up to the first prefixed block.

    Index zero is the next hyperframe boundary. A detection in slot i
    can change the remote transmitter only from slot i+1 onwards.
    """
    if type(turnaround) is not int or turnaround < 0:
        raise ValueError("turnaround must be a non-negative symbol count")
    window = range(-52, 0)
    remote = ReversalDetector("C", -20, -6)
    central = ReversalDetector("R", -14, -1)
    response = None
    c_signs = down.reversal_signs(window, lambda i: i >= -20, False)
    r_signs = up.reversal_signs(window, lambda i: response is not None and i >= response, False)
    for index, c_sign, r_sign in zip(window, c_signs, r_signs):
        remote.push(index, c_sign)
        central.push(index, r_sign)
        if response is None and remote.detected is not None:
            response = max(-14, index + 1 + turnaround)
            if response > -5:
                raise msg.MessageError("R-REVERB2 exceeded 3643 symbols")
    if central.detected is None or response is None:
        raise msg.MessageError("incomplete SEGUE1 capture")
    return -response


def setup(down, up, coded, advance, length, stm_mode=False, turnaround=0):
    """Size the two maps from separate SNRs."""
    mode = 0 if stm_mode else 3
    up.train()
    power = sum(abs(up.gains[k])**2 for k in training.CUTBACK_BINS)
    received = init.dbm(power, training.UP_PSD, training.UP_TONE_POWER)
    down.n_pcb = training.power_cutback(received)
    down.scale *= training.cutback_gain(down.n_pcb)
    down.train()
    response_length = enter_exchange(down, up, turnaround)
    offers = tuple(init.option(d, u, msg.Latency(rsi=4, depth=4), msg.Latency(rsi=2, depth=4))
                   for d, u in ((32, 4), (24, 3), (16, 2), (8, 1)))
    cr, cm = down.exchange("RATES1", [msg.bytes_to_bits(msg.encode_c_rates(offers)),
                                     msg.C_MSG1.encode(framing=mode, margin=6, max_bits=15,
                                                       psd=7-down.n_pcb, trellis=int(coded))])
    remote = msg.decode_c_rates(msg.bits_to_bytes(cr))
    central_caps = msg.C_MSG1.decode(cm, "C-MSG1")
    up.segue("SEGUE2")
    rr, rm = up.exchange("RATES1", [msg.bytes_to_bits(msg.encode_r_rates1(remote)),
                                   msg.R_MSG1.encode(framing=mode, max_bits=15, trellis=int(coded))])
    if msg.bits_to_bytes(rr) != msg.encode_r_rates1(offers):
        raise msg.MessageError("R-RATES1 does not echo the upstream offers")
    remote_caps = msg.R_MSG1.decode(rm, "R-MSG1")
    coded = bool(central_caps["trellis"] and remote_caps["trellis"])
    estimates = {path.side: path.measure(advance, length) for path in (down, up)}

    def limits(side):
        f, n = (bl.data_capacity(s, trellis=coded) for s in estimates[side])
        return ac.capacity(f, min(n, f)), min(n, f)

    def choose(options, side, direction):
        for number, option in enumerate(options, 1):
            config = option.framing(direction, mode)
            try:
                maps = ac.allocate(side, config, *estimates[side], coded=coded)
            except ValueError:
                continue
            return number, config, maps
        raise msg.MessageError(f"no feasible {direction} offer")

    bmax, fast = limits("C")
    first, config, initial = choose(remote, "C", "down")
    up.segue("SEGUE3")
    ra, selection = up.exchange("MSG-RA", [
        ac.R_MSG_RA.encode(bfast_max=min(4095, fast), bmax=min(4095, bmax),
                           margin=6, loaded=sum(bool(e.bits) for e in initial.far),
                           attenuation=msg.half_db(down.attenuation, 7),
                           k=config.interleaved.k, r=config.interleaved.parity),
        msg.bits_of(msg.select_pattern(first), 8)])
    caps = ac.R_MSG_RA.decode(ra, "R-MSG-RA")
    choice = msg.parse_pattern(msg.value_of(selection))
    if offers[choice-1].bits("down", mode) > caps["bmax"]:
        raise msg.MessageError("R-RATES-RA exceeds R-MSG-RA")
    down.segue("SEGUE2")
    rates, policy = down.exchange("RATES-RA", [
        msg.bytes_to_bits(msg.encode_c_rates(offers, extended=True)),
        msg.C_MSG_RA.encode(margin=6, max_margin=31)])
    msg.C_MSG_RA.decode(policy, "C-MSG-RA")
    final = msg.decode_c_rates(msg.bits_to_bytes(rates), extended=True)
    d, dc, dm = choose(final, "C", "down")
    u, uc, um = choose(offers, "R", "up")
    up.segue("SEGUE-RA")
    r2, selected = up.exchange("MSG2", [msg.R_MSG2.encode(bmax=min(4095, bmax), margin=6,
                                         attenuation=msg.half_db(down.attenuation, 7)),
                                       msg.bits_of(msg.select_pattern(d), 8)])
    report = msg.R_MSG2.decode(r2, "R-MSG2")
    selected_d = msg.parse_pattern(msg.value_of(selected))
    down.segue("SEGUE-RA")
    c2, selected = down.exchange("MSG2", [msg.C_MSG2.encode(bmax=min(511, limits("R")[0]), margin=6,
                                           attenuation=msg.half_db(up.attenuation, 6)),
                                         msg.bits_of(msg.select_pattern(selected_d, u), 8)])
    msg.C_MSG2.decode(c2, "C-MSG2")
    final_d, final_u = msg.parse_pattern(msg.value_of(selected), combined=True)
    if final_d != d:
        raise msg.MessageError("C-RATES2 changed the downstream choice")
    transmitted = {}
    for path, maps in ((down, um), (up, dm)):
        if path.side == "R":
            path.segue("SEGUE4")
        payload, = path.exchange("B&G", [msg.bytes_to_bits(maps.encode())])
        transmitted[maps.side] = ac.Bitmaps.decode(maps.side, msg.bits_to_bytes(payload))
    down.segue("SEGUE3")
    up.segue("SEGUE5")
    registers = init.remote_registers(final[selected_d-1], final[final_u-1],
                                     report["attenuation"] / 2, report["margin"])
    paths = ((down, offers[selected_d-1].framing("down", mode), transmitted["C"], dc, dm),
             (up, final[final_u-1].framing("up", mode), transmitted["R"], uc, um))
    return paths, registers, response_length


class Control(maintenance.Maintenance):
    """C.8 AOC requests, repeated acknowledgments and SPF#0 application."""

    def configure(self, tx, rx):
        self.tx, self.rx = tx, rx
        self.pending_rx = self.pending_tx = None
        self.outstanding = None

    def request_swap(self, request):
        if self.outstanding or self.pending_rx:
            raise ValueError("a bitmap swap is already pending")
        maps = self._updated(self.rx, request)
        self.outstanding = (request, maps, self.rx_superframe)
        self.aoc_tx.send(request)
        self.swaps.append(("receiver", "requested", self.rx_superframe, request))

    @staticmethod
    def _updated(modem, message):
        maps = modem.maps.swap(message)
        for old, new in ((modem.maps.far, maps.far), (modem.maps.near, maps.near)):
            if ac.widths(old, modem.coded) != ac.widths(new, modem.coded):
                raise ValueError("swap changes the trellis data rate")
            if any(e.bits and not 97 <= e.gain <= 681 for e in new):
                raise ValueError("gain outside the allowable range")
        return maps

    def _aoc(self, byte):
        message = self.aoc_rx.push(byte)
        if message is None:
            return
        now = self.rx_superframe
        if message[0] == oam.AOC_UTC:
            self.outstanding = None
            self.swaps.append(("receiver", "refused", now, None))
        elif len(message) == 3:
            if self.outstanding:
                when = ac.swap_activation(now, message[2])
                self.pending_rx = when, self.outstanding[1]
                self.outstanding = None
                self.swaps.append(("receiver", "acknowledged", now, when))
        elif self.pending_tx:
            # A lost acknowledgement can cause the same request to be repeated.
            when, _, request = self.pending_tx
            self.aoc_tx.send(oam.swap_ack(when-1) if request == message else bytes([oam.AOC_UTC]))
        else:
            try:
                maps = self._updated(self.tx, message)
            except ValueError:
                self.aoc_tx.send(bytes([oam.AOC_UTC]))
                return
            when = ac.swap_activation(now, (now + maintenance.SWAP_DELAY) % 256)
            self.pending_tx = when, maps, message
            self.aoc_tx.send(oam.swap_ack(when-1))
            self.swaps.append(("transmitter", "acknowledged", now, when))

    def boundary(self):
        """Both absolute counters are at SPF#0, even across an 8-bit wrap."""
        now = self.rx_superframe
        if self.pending_tx and self.pending_tx[0] == now:
            self.tx.maps = self.pending_tx[1]
            self.pending_tx = None
            self.swaps.append(("transmitter", "applied", now, None))
        if self.pending_rx and self.pending_rx[0] == now:
            self.rx.maps = self.pending_rx[1]
            self.rx_table = self.rx.maps.far
            self.pending_rx = None
            self.swaps.append(("receiver", "applied", now, None))

    def sync_symbol(self, score):
        super().sync_symbol(score)
        if self.outstanding:
            request, maps, sent = self.outstanding
            if self.rx_superframe - sent >= maintenance.SWAP_TIMEOUT:
                self.aoc_tx.send(request)
                self.outstanding = request, maps, self.rx_superframe


class Bearer:
    """One sampled direction. Maintenance traffic uses the opposite direction."""

    def __init__(self, path, tx_config, tx_maps, rx_config, rx_maps, packets, coded, controls, stm_mode=False):
        self.path = path
        self.tx = ac.Hyperframe(tx_maps, tx_config.fast.n, tx_config.interleaved.n, coded)
        self.rx = ac.Hyperframe(rx_maps, rx_config.fast.n, rx_config.interleaved.n, coded)
        self.local = controls[path.side]
        self.peer = controls["R" if path.side == "C" else "C"]
        self.peer.trained_attenuation = path.attenuation
        self.peer.start_receive(rx_config, rx_maps.far)
        self.framer = data.Framer(tx_config, overhead=self.local)
        self.deframer = data.Deframer(rx_config)
        self.buffer_delay = self.tx.converter.payload_delay(tx_config)
        self.payload = tx_config.interleaved.payload
        self.delivered = []
        self.mux = self.demux = None
        if stm_mode:
            asx = 4 if path.side == "C" else 0
            self.mux = stm.Mux(self.framer, {}, asx)
            self.demux = stm.Demux(rx_config, asx)
            return
        vci = 35 if path.side == "C" else 36
        self.source = atm.CellSource(lead_in=8)
        self.sink = self.peer.cells["interleaved", 0]
        self.receiver = aal5.Reassembler(vci)
        self.sink.on_cell = self.accept
        for packet in packets:
            for header, payload in aal5.segment(packet, vci):
                self.source.submit(header, payload)

    def accept(self, cell):
        packet = self.receiver.push(cell)
        if packet is not None:
            self.delivered.append(packet)

    def send(self):
        frames = []
        for _ in range(5):
            for _ in range(data.FRAMES):
                if self.mux:
                    fast, inter = self.mux.frame()
                    frames.append(self.framer.push(fast=fast, interleaved=inter))
                else:
                    frames.append(self.framer.push(interleaved=self.source.take(self.payload)))
            self.local.tx_superframe_done()
        return self.tx.transmit(frames, self.path.scale)

    def receive(self, wire):
        samples = self.path.receive((symbol, ac.fext(self.path.side, i))
                                    for i, symbol in enumerate(wire))
        decoded = iter(self.rx.receive(samples, self.path.gains, monitor=True))
        for i in range(ac.SYMBOLS):
            if i % 69 == 68:
                self.peer.sync_symbol(self.rx.scores.get(i))
                continue
            if i in self.rx.observations:
                self.peer.observe_symbol(*self.rx.observations[i])
            for report in self.deframer.push(next(decoded)):
                self.peer.receive_report(report)
                if self.demux and not report.erased:
                    self.demux.push(report)

    def report(self):
        stats = self.peer.report()
        return dict(packets=tuple(self.delivered), aal5_errors=0 if self.demux else self.receiver.errors,
                    eoc=stats.get("eoc", []),
                    stm=self.demux.report() if self.demux else {},
                    buffer_delay=self.buffer_delay,
                    sef=self.peer.defects["sef"], los=self.peer.defects["los"], test=stats["test"],
                    swaps=stats["swaps"], hec_errors=0 if self.demux else self.sink.hec_errors,
                    cells=0 if self.demux else self.sink.user_cells,
                    crc_errors=self.deframer.count("crc_errors"),
                    uncorrectable=self.deframer.count("uncorrectable"),
                    fext_bits=ac.widths(self.rx.maps.far, self.rx.coded),
                    next_bits=ac.widths(self.rx.maps.near, self.rx.coded))


def run(downstream, upstream, *, dual=True, coded=False, advance=True, hyperframes=1,
        noise=0.001, next_noise=0.005, medley=ac.SYMBOLS, delays=(127, 391), swaps=(), stm_mode=False,
        eoc_script=(), turnaround=0, ghs=None):
    """Run the Annex C bench. `ghs` supplies the (remote, central) modems of
    a G.hs session that already selected Annex C, in place of negotiating."""
    if not 1 <= medley <= 49152 or hyperframes < 1:
        raise ValueError("invalid MEDLEY or hyperframe count")
    if stm_mode and (downstream or upstream):
        raise ValueError("STM cannot carry ATM packets")
    base = TRAINING | AnnexA.STM if stm_mode else DEFAULT_CAPABILITIES
    caps = base if dual else base | ANNEX_OPTION
    if ghs is None:
        r, c = simulate_negotiation(annex="C", central_capabilities=caps, remote_capabilities=base, noise=noise)
    else:
        r, c = ghs
        if r.negotiation.annex != "C":
            raise ValueError(f"G.hs selected Annex {r.negotiation.annex}, not Annex C")
    dual = not bool(r.negotiation.selection & ANNEX_OPTION)
    down = Path("C", .7, noise, next_noise, dual, 1, delays[0])
    up = Path("R", -.6, noise, next_noise, dual, 2, delays[1])
    if down.acquire_pilot() != 0:
        raise ValueError("C-PILOT1 timing mismatch")
    paths, registers, response_length = setup(down, up, coded, advance, medley, stm_mode, turnaround)
    controls = {side: Control(side, stm=stm_mode, swap=False, coded=coded,
                              registers=registers if side == "R" else None,
                              eoc_script=eoc_script if side == "C" else (),
                              gap_db=bl.coding(coded)["gap_db"])
                for side in "CR"}
    directions = [Bearer(*args, packets, coded, controls, stm_mode)
                  for args, packets in zip(paths, (downstream, upstream))]
    for bearer, opposite in zip(directions, reversed(directions)):
        bearer.local.configure(bearer.tx, opposite.rx)
    for receiver, request in swaps:
        controls[receiver].request_swap(request)
    for _ in range(hyperframes):
        for state in controls.values():
            state.boundary()
        # Freeze both multiplexed streams before consuming either of them.
        wire = [link.send() for link in directions]
        for link, symbols in zip(directions, wire):
            link.receive(symbols)
    reports = tuple(link.report() for link in directions)
    reports[1]["training"] = dict(ac.remote_training(response_length))
    return reports


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--delays", nargs=2, type=int, metavar=("DOWN", "UP"), default=(127, 391),
                   help="independent path delays in samples at 2.208 MS/s")
    p.add_argument("--turnaround", type=int, default=0,
                   help="extra symbol intervals from C-SEGUE1 detection to remote response")
    p.add_argument("--fext-only", action="store_true")
    p.add_argument("--pause-prbs", action="store_true")
    p.add_argument("--stm", action="store_true")
    p.add_argument("--trellis", action="store_true")
    p.add_argument("--hyperframes", type=int, default=1)
    p.add_argument("--full-medley", action="store_true")
    p.add_argument("--eoc-read", type=int, choices=range(16), action="append", default=[])
    p.add_argument("--aal5-down", action="append")
    p.add_argument("--aal5-up", action="append")
    a = p.parse_args()

    def load(paths):
        if not paths:
            return (bytes(range(256)),)
        out = []
        for name in paths:
            with open(name, "rb") as fh:
                packet = fh.read(aal5.MAX_PACKET + 1)
            aal5.validate(packet)
            out.append(packet)
        return tuple(out)
    try:
        if a.stm and (a.aal5_down or a.aal5_up):
            p.error("--stm is incompatible with AAL5 input")
        packets = ((), ()) if a.stm else (load(a.aal5_down), load(a.aal5_up))
        results = run(*packets, dual=not a.fext_only, coded=a.trellis, stm_mode=a.stm,
                      advance=not a.pause_prbs, hyperframes=a.hyperframes, delays=a.delays,
                      turnaround=a.turnaround,
                      eoc_script=tuple(("read", r) for r in a.eoc_read),
                      medley=49152 if a.full_medley else ac.SYMBOLS)
    except (OSError, ValueError, RuntimeError) as exc:
        p.exit(1, f"{exc}\n")
    failed = False
    for direction, counts, expected in zip(("down", "up"), results, packets):
        actual = counts.pop("packets")
        ok = actual == expected and not counts["aal5_errors"] and not counts["sef"]
        ok &= not counts["los"] and not counts["crc_errors"] and not counts["uncorrectable"]
        if a.stm:
            ok &= bool(counts["stm"]) and all(n and not errors for n, errors in counts["stm"].values())
        print(direction, "STM" if a.stm else f"{len(actual)} AAL5 packets", "verified" if ok else "FAILED", counts)
        failed |= not ok
    completed = len(results[1]["eoc"])
    if completed < len(a.eoc_read):
        p.exit(1, f"Completed {completed} of {len(a.eoc_read)} EOC reads. Increase --hyperframes.\n")
    if failed:
        p.exit(1, "Delivery incomplete or corrupt. Allow enough hyperframes for the payload.\n")


if __name__ == "__main__":
    main()
