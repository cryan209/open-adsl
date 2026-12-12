"""G.992.1 Annex C sliding windows, dual bitmaps and hyperframe rate conversion.

Side is the transmitter ("C" downstream, "R" upstream). Integers are read
low bit first. FEXT and NEXT refer to the noise at the far-end receiver.
"""
from dataclasses import dataclass
from functools import lru_cache
import math

import bitloading as bl
import dmt
import gdmt_data
import gdmt_messages as msg
import gdmt_training as training
import oam
import psd
import trellis

SYMBOLS = 345
FRAMES = 340
INVERSE = {"C": 275, "R": 68}
R_MSG_RA = msg.Fields(80, dict(msg.R_MSG_RA.layout, bfast_max=(56, 12, False)))


def fext(side, index, prefix=True):
    """C.4.3.2, C.5.1.2 and C.7.1. Units are pairs of downstream samples."""
    width = 272 if prefix else 256
    start = width * index % 2760
    end = start + width - 1
    if side == "C":
        return end < 1243 or start > 2704
    if side == "R":
        return start > 1315 and end < 2608
    raise ValueError("expected transmitter C or R")


def estimation_window(side, index):
    """Use only the unambiguous MEDLEY windows, C.7.6.2/C.7.8.3."""
    if fext(side, index):
        return "FEXT"
    start = 272 * index % 2760
    near = 1403 < start and start + 271 < 2613 if side == "C" else start + 271 < 1148
    if near:
        return "NEXT"
    return None


def pilot(index):
    """C-PILOT1/A with sliding-window phase encoded on A48."""
    sign = 1 if fext("C", index, False) else -1
    level = training.PILOT_LEVEL
    return dmt.synthesize({64: level, 48: complex(1, sign) * level / 2**0.5}, 1)


def recover_phase(symbols):
    """Recover the initial NSWF from a cycle of aligned received pilot blocks.

    Remove unknown constant channel phase using the common in-phase term.
    """
    points = [dmt.spectrum(s)[48] for s in symbols]
    if len(points) != SYMBOLS or not sum(points):
        raise ValueError("need one hyperframe of A48")
    reference = sum(points).conjugate()
    signs = [(z * reference).imag > 0 for z in points]
    pattern = [fext("C", i, False) for i in range(SYMBOLS)] * 2
    scores = [sum(a == b for a, b in zip(signs, pattern[i:i+SYMBOLS])) for i in range(SYMBOLS)]
    if max(scores) < 0.9 * SYMBOLS or scores.count(max(scores)) != 1:
        raise ValueError("ambiguous A48 phase")
    return scores.index(max(scores))


def acquire_pilot(samples):
    """Coarse symbol alignment from changes on A48, then decode the NSWF.

    Both pilot tones have a whole number of periods in 32 samples. Compare
    sums of 16 successive correlator outputs at every possible block offset.
    A window straddling a sign change has less coherent A48 energy.
    """
    if len(samples) < (SYMBOLS + 1) * dmt.N:
        raise ValueError("short C-PILOT1 capture")
    ref = [dmt.rotation(48, -i) for i in range(32)]
    sums = [0j]
    for start in range(0, (SYMBOLS + 1)*dmt.N, 32):
        sums.append(sums[-1] + sum(z*x for z, x in zip(ref, samples[start:start+32])))

    def score(offset):
        return sum(abs(sums[i+16]-sums[i])**2 for i in range(offset, offset+SYMBOLS*16, 16))

    # Offset 0 and 512 are the same periodic alignment but different
    # symbol numbers. Use the initial quiet-to-pilot transition to resolve it.
    start = max(range(17), key=score) * 32
    if start in (0, dmt.N):
        start = dmt.N if abs(sums[8]) < .5 * abs(sums[24]-sums[16]) else 0
    return recover_phase(samples[i:i+dmt.N] for i in range(start, start+SYMBOLS*dmt.N, dmt.N))


def capacity(f_bits, n_bits):
    """Integer Bmax at point B, C.7.9.1.1 and C.7.10.2.1."""
    if not 0 <= n_bits <= f_bits:
        raise ValueError("NEXT capacity cannot exceed FEXT")
    return (126 * f_bits + 214 * n_bits) // FRAMES


@dataclass(frozen=True)
class Slot:
    fast: int             # Real fast bits
    fast_width: int       # Includes dummy bits
    interleaved: int      # Real interleaved bits
    width: int            # Total, including all dummy bits


def required_fext(fast, interleaved, nxt):
    """Minimum bitmap width for the requested point-B bit counts."""
    if min(fast, interleaved, nxt) < 0 or nxt > fast + interleaved:
        raise ValueError("invalid reference or NEXT rate")
    if fast <= nxt:
        return (340 * (fast + interleaved) - 214 * nxt + 125) // 126
    f4 = (10 * fast - 6 * nxt + 3) // 4
    f3 = (10 * fast - 7 * nxt + 2) // 3
    if not interleaved:
        return f3
    return max(f3, (340 * interleaved + 96 * f4 + 30 * f3 + 125) // 126)


@lru_cache(maxsize=128)
def layout(side, fast, interleaved, far, near):
    """Bit slots in 34 subframes, excluding sync. C.4.4.2/C.5.2.2 + Cor.2."""
    if far != required_fext(fast, interleaved, near):
        raise ValueError("FEXT capacity violates rate or dummy-bit bounds")
    flags = [fext(side, i) for i in range(SYMBOLS) if i % 69 != 68]
    remaining = interleaved * FRAMES
    slots = []
    for pos in range(0, FRAMES, 10):
        group = flags[pos:pos + 10]
        count = sum(group)
        nf = min(fast, near)
        ff = (10 * fast - (10 - count) * nf + count - 1) // count
        left = 10 * fast
        for is_far in group:
            width = far if is_far else near
            fast_width = ff if is_far else nf
            take = min(left, fast_width)
            other = min(remaining, width - fast_width) if interleaved else 0
            slots.append(Slot(take, fast_width, other, width))
            remaining -= other
            left -= take
        if left:
            raise ValueError("fast subframe underflow")
    dummy = sum(s.width - s.fast_width - s.interleaved for s in slots)
    if remaining or (interleaved and dummy >= 126):
        raise ValueError("interleaved hyperframe outside dummy-bit limits")
    return tuple(slots)


class Converter:
    """Convert between 340 constant-size point-B frames and variable DMT words."""

    def __init__(self, side, fast_bytes, interleaved_bytes, far, near):
        if fast_bytes + interleaved_bytes <= 0:
            raise ValueError("empty rate converter")
        self.fast, self.interleaved = fast_bytes, interleaved_bytes
        self.slots = layout(side, 8 * fast_bytes, 8 * interleaved_bytes, far, near)

    def delay(self):
        """Worst added buffering from the bit schedule, C.4.1.2 and C.4.2.2.

        In units of 1/69 of a frame, the line consumes a symbol every 68
        ticks and the bearer delivers a frame every 69. The range of their
        relative offsets gives the sum of TX lookahead and RX buffering.
        Excludes propagation, symbol serialization and FEC/interleaving.
        """
        result = {}
        for name, size, limit in (("fast", self.fast, 1.7), ("interleaved", self.interleaved, 13.)):
            if not size:
                continue
            used = 0
            offsets = []
            for index, slot in enumerate(self.slots):
                width = getattr(slot, name)
                if not width:
                    continue
                line = (index + index // 68) * 68
                first, last = used // (8*size), (used + width - 1) // (8*size)
                offsets.extend((line - 69*first, line - 69*last))
                used += width
            ms = (max(offsets) - min(offsets)) / (69*4)
            result[name] = dict(ms=ms, limit_ms=limit, ok=ms < limit)
        return result

    def payload_delay(self, config):
        # Mode 0 sends overhead on the unused latency path as well.
        return {name: result for name, result in self.delay().items()
                if getattr(config, name).payload}

    def pack(self, frames):
        """Pull the next fixed-size frame only when one of the FIFOs needs it."""
        frames = iter(frames)
        a = b = na = nb = 0
        for slot in self.slots:
            while na < slot.fast or nb < slot.interleaved:
                frame = next(frames, None)
                if frame is None or len(frame) != self.fast + self.interleaved:
                    raise ValueError("expected 340 complete point-B frames")
                a |= int.from_bytes(frame[:self.fast], "little") << na
                b |= int.from_bytes(frame[self.fast:], "little") << nb
                na += 8 * self.fast
                nb += 8 * self.interleaved
            yield (a & ((1 << slot.fast) - 1)) | ((b & ((1 << slot.interleaved) - 1)) << slot.fast_width)
            a >>= slot.fast
            b >>= slot.interleaved
            na -= slot.fast
            nb -= slot.interleaved
        if na or nb or next(frames, None) is not None:
            raise ValueError("extra point-B data")

    def frames(self, words):
        """Yield a frame as soon as both real-data portions are available."""
        words = iter(words)
        a = b = na = nb = count = 0
        fw, iw = self.fast * 8, self.interleaved * 8
        for slot in self.slots:
            word = next(words, None)
            if word is None or word < 0 or word.bit_length() > slot.width:
                raise ValueError("missing or oversized DMT word")
            a |= (word & ((1 << slot.fast) - 1)) << na
            b |= ((word >> slot.fast_width) & ((1 << slot.interleaved) - 1)) << nb
            na += slot.fast
            nb += slot.interleaved
            while na >= fw and nb >= iw:
                yield ((a & ((1 << fw) - 1)).to_bytes(self.fast, "little") +
                       (b & ((1 << iw) - 1)).to_bytes(self.interleaved, "little"))
                a >>= fw
                b >>= iw
                na -= fw
                nb -= iw
                count += 1
        if next(words, None) is not None or count != FRAMES or na or nb:
            raise ValueError("expected one complete hyperframe")

    def unpack(self, words):
        return tuple(self.frames(words))


def sender(side):
    """The receiving modem originates the B&G message."""
    return {"C": "r", "R": "c"}[side]


@dataclass(frozen=True)
class Bitmaps:
    side: str
    far: tuple
    near: tuple

    def __post_init__(self):
        size = bl.TONES[sender(self.side)]
        for table in (self.far, self.near):
            if len(table) != size or any(e.bits == 1 or (e.bits and not e.gain) for e in table):
                raise ValueError("invalid Annex C bitmap")
        if self.side == "C":
            pilot = self.far[63]
            if pilot.bits or not pilot.gain or self.near[63] != (pilot if self.dual else bl.Entry()):
                raise ValueError("invalid Annex C pilot")
        if not self.dual and any(e.gain for e in self.near):
            raise ValueError("disabled bitmap must be zero")

    @property
    def dual(self):
        return any(e.bits for e in self.near)

    def encode(self):
        return b"".join(bl.encode(sender(self.side), table) for table in (self.far, self.near))

    @classmethod
    def decode(cls, side, payload):
        origin = sender(side)
        mid = bl.TONES[origin] * 2
        return cls(side, bl.decode(origin, payload[:mid]), bl.decode(origin, payload[mid:]))

    def swap(self, message):
        """C.8.1.1–2. Bit changes must balance separately in each bitmap."""
        if (len(message), message[:1]) not in ((9, bytes([oam.SWAP])), (13, bytes([oam.EXTENDED]))):
            raise ValueError("invalid swap request")
        updates = [[], []]
        for code, tone in oam.swap_fields(message):
            bitmap, command = code >> 7, code & 127
            if not command:
                continue
            if (command > 7 or not 1 <= tone <= len(self.far) or
                    (tone == 64 and self.side == "C") or (bitmap and not self.dual)):
                raise ValueError("invalid swap field")
            updates[bitmap].append((command, tone))
        tables = []
        for table, changes in zip((self.far, self.near), updates):
            if sum((code == 1) - (code == 2) for code, _ in changes):
                raise ValueError("cannot swap bits between bitmaps")
            updated = oam.apply_swap(table, changes, bl.Entry)
            if sum(e.bits for e in table) != sum(e.bits for e in updated):
                raise ValueError("swap changed bitmap capacity")
            tables.append(updated)
        return Bitmaps(self.side, *tables)


def swap_activation(current, ack):
    """First SPF#0 after an 8-bit acknowledged counter, using absolute time."""
    target = current + ((ack - current) % 256)
    return target - target % 5 + 5


def widths(table, coded):
    bits = {i: e.bits for i, e in enumerate(table, 1)}
    return trellis.data_bits(bits) if coded else sum(bits.values())


class Hyperframe:
    """One end of an aligned Annex C data path, from point B to sampled symbols."""

    def __init__(self, maps, fast_bytes, interleaved_bytes, coded=False):
        self.maps, self.coded = maps, coded
        far, near = (widths(t, coded) for t in (maps.far, maps.near))
        self.converter = Converter(maps.side, fast_bytes, interleaved_bytes, far, near)
        self.gsync = (maps.far[63].gain / bl.UNITY if maps.side == "C"
                      else max(psd.gsync(maps.far), psd.gsync(maps.near)))
        self.sef = False
        self.good = self.bad = 0

    def sync(self, index):
        """C.4.7/C.5.5. The downstream pilot never reverses."""
        table = self.maps.far if fext(self.maps.side, index) else self.maps.near
        bins = psd.sync_bins(self.maps.side, table, self.gsync)
        if index % SYMBOLS == INVERSE[self.maps.side]:
            bins = {k: z if k == 64 else -z for k, z in bins.items()}
        if self.maps.side == "C":
            bins[64] = (1+1j) * self.gsync
        return bins

    def transmit(self, frames, scale=1/64):
        words = self.converter.pack(frames)
        for i in range(SYMBOLS):
            if i % 69 == 68:
                points = self.sync(i)
            else:
                table = self.maps.far if fext(self.maps.side, i) else self.maps.near
                word = next(words)
                points = (trellis.encode_bits(word, table) if self.coded and any(e.bits for e in table)
                          else gdmt_data.map_bits(word, table))
                if self.maps.side == "C":
                    points[64] = (1+1j) * self.gsync
            yield dmt.with_prefix(dmt.synthesize(points, scale))
        next(words, None)  # Validate the end of the point-B input.

    def receive(self, symbols, gains, *, monitor=False, timing=None):
        """Remove the CP, equalize and unpack. Check only FEXT syncs for SEF."""
        words = []
        self.observations = {}
        self.scores = {}
        count = 0
        for i, symbol in enumerate(symbols):
            if i >= SYMBOLS or len(symbol) != dmt.SYMBOL:
                raise ValueError("expected 345 prefixed symbols")
            count += 1
            far = fext(self.maps.side, i)
            spectrum = dmt.spectrum(symbol[dmt.CP:])
            if i % 69 == 68:
                if far:
                    ref = self.sync(i)
                    if timing:
                        timing.observe(spectrum, ref, gains)
                    energy = sum(abs(z)**2 for k, z in ref.items() if k != 64)
                    corr = sum((spectrum[k] / gains[k] * z.conjugate()).real
                               for k, z in ref.items() if k != 64)
                    self.scores[i] = corr / energy if energy else 0.
                    ok = self.scores[i] >= 0.5
                    self.good, self.bad = (self.good + 1, 0) if ok else (0, self.bad + 1)
                    if self.good >= 2 or self.bad >= 2:
                        self.sef = not ok
                continue
            table = self.maps.far if far else self.maps.near
            points = {k: spectrum[k] / gains[k] for k, e in enumerate(table, 1) if e.bits}
            words.append(trellis.decode_bits(points, table) if self.coded and points
                         else gdmt_data.unmap_bits(points, table))
            if (monitor or timing) and far:
                decided = (trellis.encode_bits(words[-1], table) if self.coded
                           else gdmt_data.map_bits(words[-1], table))
                pilot = 64 if self.maps.side == "C" else None
                if pilot:
                    points[pilot] = spectrum[pilot] / gains[pilot]
                if timing:
                    timing.observe(spectrum, decided, gains)
                if monitor:
                    self.observations[i] = points, decided, pilot
        if count != SYMBOLS:
            raise ValueError("short hyperframe")
        return self.converter.unpack(words)


# Figures C.21 and C.22. One permitted schedule on aligned clocks.
# The first part starts at R-REVERB1 after acquisition of C-PILOT1.
TRAINING = {
    "C": (("PILOT1", 1725), ("REVERB1", 1536), ("PILOT2", 9216), ("ECT", 1536),
          ("REVERB2", 4608), ("PILOT3", 1536), ("REVERB3", 3628), ("SEGUE1", 20)),
    "R": (("REVERB1", 12477), ("QUIET3", 6144), ("ECT", 1536),
          ("REVERB2", 3643), ("SEGUE1", 5)),
}


def central_training(ack1):
    """Aligned portion of Figure C.21 starting at remote REVERB1."""
    if not ack1:
        return TRAINING["C"]
    quiet = {"PILOT1": "QUIET3A", "PILOT3": "QUIET5"}
    return tuple((quiet.get(label, label), length) for label, length in TRAINING["C"])


def remote_training(response_length):
    """Figure C.21. R-REVERB2 and R-SEGUE1 share a fixed 3648 slots."""
    if type(response_length) is not int or not 5 <= response_length <= 14:
        raise ValueError("R-SEGUE1 must occupy 5 to 14 symbols")
    return TRAINING["R"][:-2] + (("REVERB2", 3648-response_length), ("SEGUE1", response_length))


# Each entry names a received transition, its responding REVERB timer
# (peer offset, extra cycles, local subtraction, minimum and maximum cycles)
# and the next local states released by that transition. Figures C.21–C.22.
_RESPONSES = (
    ("C", "RATES1", "REVERB3", (208, 7, 13, 9, 16),
     (("SEGUE2", 13), ("RATES1", 1254), ("MEDLEY", 49152),
      ("REVERB4", 296), ("SEGUE3", 13), ("MSG-RA", 40))),
    ("R", "MSG-RA", "REVERB4", (287, 6, 304, 7, 20),
     (("SEGUE2", 18), ("RATES-RA", 347))),
    ("C", "RATES-RA", "REVERB-RA", (330, 7, 53, 3, 16),
     (("SEGUE-RA", 13), ("MSG2", 27))),
    ("R", "MSG2", "REVERB-RA", (300, 7, 20, 2, 16),
     (("SEGUE-RA", 18), ("MSG2", 22), ("B&G", 336))),
    ("C", "B&G", "REVERB5", (319, 6, 40, 3, 16),
     (("SEGUE4", 13), ("B&G", 2757))),
    ("R", "B&G", "REVERB5", (330, 4, 31, 10, 20), (("SEGUE3", 18),)),
    ("C", "SEGUE3", "REVERB6", (332, 10, 10, 2, 16), (("SEGUE5", 13),)),
)


class Exchange:
    """Two local symbol timelines advanced by decoded peer events."""

    def __init__(self, central=0, remote=0):
        if any(type(t) is not int or t < 0 for t in (central, remote)):
            raise ValueError("invalid exchange processing time")
        self.processing = {"C": central, "R": remote}
        self.segments = {"C": (("RATES1", 2884), ("MEDLEY", 49152)), "R": ()}
        self.events = []

    @property
    def pending(self):
        if len(self.events) < len(_RESPONSES):
            return _RESPONSES[len(self.events)][:2]
        return None

    def receive(self, sender, signal, delay_samples=0):
        """Release a reply after the CRC/reversal and local processing."""
        if self.pending != (sender, signal):
            raise msg.MessageError(f"unexpected {sender}-{signal}, waiting for {self.pending}")
        if type(delay_samples) is not int or delay_samples < 0:
            raise ValueError("invalid receive delay")
        side = "R" if sender == "C" else "C"
        _, _, name, limits, following = _RESPONSES[len(self.events)]
        offset, extra, subtract, low, high = limits
        local = sum(length for _, length in self.segments[side])
        peer_end = interval(sender, signal, self.segments).stop
        arrived = peer_end + (delay_samples + dmt.SYMBOL - 1) // dmt.SYMBOL
        first = peer_end + offset
        minimum = max(arrived + self.processing[side], local + low*SYMBOLS - subtract)
        cycles = max(0, (minimum - first + SYMBOLS - 1) // SYMBOLS)
        response = first + cycles*SYMBOLS
        duration = response - local
        if cycles > extra or duration > high*SYMBOLS - subtract:
            raise msg.MessageError(f"{side}-{name} exceeded its response window")
        if (duration + subtract) % SYMBOLS:
            raise msg.MessageError(f"misaligned {side}-{name}")
        self.segments[side] += ((name, duration),) + following
        self.events.append((sender+"-"+signal, arrived, side+"-"+following[0][0], response))


def exchange_schedule(central=0, remote=0):
    """Reference schedule with instantaneous receipt and no line faults."""
    exchange = Exchange(central, remote)
    while exchange.pending:
        exchange.receive(*exchange.pending)
    return exchange.segments


def interval(side, name, schedule=None):
    if schedule is None:
        schedule = EXCHANGE
    start = 0
    for label, length in schedule[side]:
        if name == label:
            return range(start, start + length)
        start += length
    raise ValueError("unknown exchange segment")


EXCHANGE = exchange_schedule()


def medley_indices(side, dual, advance=True, schedule=EXCHANGE):
    """(NSWF, PRD/PRU symbol number or None). Cor.2 permits two FEXT policies."""
    counter = 0
    for index in interval(side, "MEDLEY", schedule):
        active = dual or fext(side, index)
        yield index % SYMBOLS, counter if active else None
        if active or advance:
            counter += 1


def medley_reference(side, index):
    from gdmt_init import medley_bins
    if side == "C":
        return medley_bins("down", index % 511)
    return medley_bins("up", index % 63)


def analyze(side, symbols, dual, schedule=EXCHANGE, timing=None, training_gains=None):
    """Estimate gain and SNR separately. Try both PRBS conventions on FEXT-only lines."""
    tones = training.C_BINS if side == "C" else training.R_BINS
    candidates = [medley_indices(side, dual, schedule=schedule)]
    if not dual:
        candidates.append(medley_indices(side, dual, False, schedule))
    sums = [dict.fromkeys(tones, 0j) for _ in candidates]
    near = dict.fromkeys(tones, 0j)
    energy = {key: dict.fromkeys(tones, 0.) for key in ("FEXT", "NEXT")}
    count = {"FEXT": 0, "NEXT": 0}
    for symbol in symbols:
        indices = [next(g) for g in candidates]
        slot, index = indices[0]
        window = estimation_window(side, slot)
        if window is None or index is None:
            continue
        count[window] += 1
        points = dmt.spectrum(symbol[dmt.CP:])
        if timing and window == "FEXT":
            # FEXT-only PRBS phase is ambiguous until the receiver compares
            # both hypotheses. Use the one most correlated on this symbol.
            refs = [medley_reference(side, sequence) for _, sequence in indices]
            def correlation(ref):
                return sum((points[k] * (training_gains[k]*ref[k]).conjugate()).real for k in tones)
            timing.observe(points, max(refs, key=correlation), training_gains)
        for k in tones:
            energy[window][k] += abs(points[k])**2 / 2
        for total, (_, sequence) in zip(sums if window == "FEXT" else [near], indices):
            ref = medley_reference(side, sequence)
            for k in tones:
                total[k] += points[k] / ref[k]
    if count["FEXT"] < 2 or (dual and count["NEXT"] < 2):
        raise ValueError("insufficient MEDLEY observations")
    far = max(sums, key=lambda total: sum(abs(z)**2 for z in total.values()))
    gains = {k: v / count["FEXT"] for k, v in far.items()}

    def snr(total, window):
        values = {}
        n = count[window]
        for k in tones:
            if k == 64:
                continue
            signal = abs(total[k] / n)**2
            noise = max(1e-30, energy[window][k] / n - signal)
            if signal:
                values[k] = 10 * math.log10(signal / noise)
        return values

    return gains, snr(far, "FEXT"), snr(near, "NEXT") if dual else {}


def allocate(side, config, far_snr, near_snr, coded=False, margin=6):
    """Fit a pair of B&G tables to the actual FEC output at point B."""
    fast, inter = 8 * config.fast.n, 8 * config.interleaved.n
    options = dict(margin_db=margin, trellis=coded)
    nmax = bl.data_capacity(near_snr, **options)
    fmax = bl.data_capacity(far_snr, **options)
    # Keep a distinct NEXT rate when feasible to exercise variable bitmaps.
    near = min(nmax, fast + inter, max(fast, (fast + inter) * 3 // 4)) if near_snr else 0
    for n in range(near, min(nmax, fast + inter) + 1):
        f = required_fext(fast, inter, n)
        if f > fmax or n == 1:
            continue
        try:
            converter = Converter(side, config.fast.n, config.interleaved.n, f, n)
            if not all(result["ok"] for result in converter.payload_delay(config).values()):
                continue
            def fit(snr, width):
                pilots = {64: bl.UNITY} if side == "C" and width else {}
                return bl.fit(sender(side), snr, width, pilots=pilots, **options)
            return Bitmaps(side, fit(far_snr, f), fit(near_snr, n))
        except ValueError:
            continue
    raise ValueError("no Annex C bitmap pair fits the selected framing")
