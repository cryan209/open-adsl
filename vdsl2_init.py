"""G.993.2 initialization: channel discovery, training, channel analysis and exchange.

A VTU-O and a VTU-R run as independent state machines joined only by two
sampled lines (as adsl2_init does for ADSL2+). Each transmitter emits one
symbol at a time; each receiver reads the far samples that have arrived by
its own transmit time and acts on what it decodes. Neither reads the
other's state.

Channel discovery (12.3.3, Figure 12-6):

- O-P-QUIET 1 (512 symbols), then O-P-CHANNEL DISCOVERY 1: O-IDLE for 1500
  symbols, then O-SIGNATURE in AR mode. CHANNEL DISCOVERY symbols carry one
  SOC octet on 4-QAM over the SUPPORTEDCARRIERS set (Tables 12-37/12-38)
  under the reset-mode quadrant scrambler, so idle symbols repeat exactly.
- The VTU-R stays in R-P-QUIET 1. Its receiver measures the quiet line
  noise, finds the far signal's onset, and locks symbol timing on the
  repeated O-IDLE symbols: of several N-sample windows across one symbol
  period, the one inside a cyclic extension is a pure circular shift of
  the symbol, whose phase slope across subcarriers gives the boundary and
  whose per-subcarrier ratio to the known symbol gives the equalizer.
- After O-SIGNATURE the VTU-R estimates the electrical length kl0 (ELE-M0,
  7.2.1.3.2.1.1: the least loss/sqrt(f) above 1 MHz), applies the reference
  PSD UPBO of 7.2.1.3.2.2, aligns its symbols to the received ones less
  its timing advance and sends R-P-CHANNEL DISCOVERY 1: R-IDLE for 512
  symbols, then R-MSG 1 in AR mode.
- O-P-SYNCHRO 1 acknowledges R-MSG 1; R-P-SYNCHRO 1 follows within 64
  symbols. Both send PERIODIC 1 (2048 symbols, the IDFT output repeated,
  12.3.6.1), on which each receiver measures SNR, then SYNCHRO 2.
- O/R-P-CHANNEL DISCOVERY 2 run the SOC in RQ mode: O-UPDATE (48 to 64
  symbols after R-P-SYNCHRO 2) with the final electrical length, the
  usable upstream subcarriers and a timing advance correction; R-UPDATE
  with the usable downstream subcarriers; O-PRM and R-PRM with the MEDLEY
  reference PSDs and MEDLEY sets; O-ACK. R-P-SYNCHRO 3 and O-P-SYNCHRO 3
  close the phase, and the VTU-R applies the correction from then on.

Training (12.3.4, Figure 12-8), on the MEDLEY sets at the MEDLEY reference
PSDs:

- O-P-TRAINING 1 carries the scrambler's PRBS an octet a symbol while the
  VTU-R is quiet (R-P-QUIET 2, 256 symbols), then R-P-TRAINING 1 carries
  the fixed pattern of Table 12-45. Each receiver retrains its equalizer
  on these known symbols. Once the VTU-O has TMIN-R-P-Train of them it
  sends O-P-SYNCHRO 4; R-P-SYNCHRO 4 follows 56 symbols after detection.
- Counted stages follow from the O-PRM and R-PRM requests: O-P-PILOT 2 on
  the VTU-R's pilot tone against R-P-TEQ, O-P-ECT, O-P-TEQ against
  R-P-QUIET 3, O-P-PILOT 3 against R-P-ECT, then O/R-P-PERIODIC 2. The
  VTU-O measures upstream timing on R-P-PERIODIC 2 from the phase slope
  across subcarriers.
- O/R-P-TRAINING 2 carry the SOC in RQ mode, an octet a symbol: after 128
  symbols of R-IDLE, R-TA_UPDATE; O-TA_UPDATE with the measured
  correction; R-ACK. Both ends move to the new timing advance 5 symbols
  after R-ACK, and MEDLEY carries min(Bex-O, Bex-R) SOC octets a symbol.
  O-P-SYNCHRO 5 follows R-ACK by 64 symbols; R-P-SYNCHRO 5 answers.

Channel analysis and exchange (12.3.5, Figure 12-10) follows on the MEDLEY
sets: O-P-MEDLEY and R-P-MEDLEY carry the SOC in RQ mode, two octets per
symbol under the free-running quadrant scrambler; O-MSG 1, R-MSG 2, O-TPS,
R-TPS-ACK, O-PMS, R-PMS, O-PMD and R-PMD (vdsl2_messages) settle each
direction's bits, gains, tone ordering, trellis use and single-latency
framing (vdsl2_pmstc.choose); O-P-SYNCHRO 6 acknowledges R-PMD and
R-P-SYNCHRO 6 answers within 64 symbols. SHOWTIME carries packets in the
64/65-octet PTM-TC over the PMS-TC each receiver configured, in
superframes of 256 data symbols and a sync symbol (10.2, 10.5: all-ones
sync frame on the MEDLEY set, reset scrambler, no on-line
reconfiguration). Zero-bit MEDLEY subcarriers stay at unity gain and carry
the 23-bit PRBS of 10.3.3.1 as monitored subcarriers; the VTU-R names one
showtime pilot tone in R-PMD, its best downstream subcarrier, which the
VTU-O sends as 00 on every data symbol. Receivers check sync symbols,
monitored subcarriers and pilot phase.

Each phase aborts after 10 s (12.3.1), and a receiver aborts after 250 ms
of silence where far signal is due. Config.phase_timeout, mute_after and
timing_error inject faults.

Not modelled: the G.994.1 handshake (profile, band plan, IDFT sizes and
cyclic extension are given), the optional lineprobe stage, TEQ filters and
echo cancellers (the bench line applies the loop per symbol, so there is
no inter-symbol interference, and the directions travel on separate lines,
so there is no echo: TEQ stages run with 64 symbols and EC stages with
none; out-of-MEDLEY TEQ subcarriers are sent but the line carries only its
direction's band plan), tssi spectrum shaping, windowing, on-line
reconfiguration (Syncflag), loop timing on the pilot (the bench clocks do
not drift), and PSD masks beyond a flat bench mask
3.5 dB above the flat transmit PSD (vdsl2_link's, the profile's maximum
aggregate power spread evenly). Receivers turn received levels into dBm/Hz
with the line's digital scale, standing in for a calibrated front end.
"""
from array import array
from dataclasses import dataclass, field
import cmath
import math
from operator import add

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
import vdsl2_olr as olr
import vdsl2_pmstc
import vdsl2_soc as soc

PROFILE = phy.g993_2("8b", "998ADE17")
QUIET1 = 512                     # O-P-QUIET 1: 512 to 1024 symbols.
O_IDLE = 1500                    # O-IDLE before O-SIGNATURE: 1500 to 2000.
R_IDLE = 512                     # R-IDLE before R-MSG 1: at least 512.
PERIODIC = 2048                  # O/R-P-PERIODIC 1.
UPDATE_DELAY = 56                # O-UPDATE 48 to 64 symbols after SYNCHRO 2.
R_QUIET2 = 256                   # R-P-QUIET 2: at most 4096 symbols.
SYNCHRO4_DELAY = 56              # R-P-SYNCHRO 4 48 to 64 symbols after O-P-SYNCHRO 4.
R_IDLE2 = 128                    # R-IDLE before R-TA_UPDATE: at least 128 symbols.
TRAINING2_TAIL = 64              # O-P-TRAINING 2 after R-ACK: at least 64 symbols.
TA_ACTIVATE = 5                  # Symbols after R-ACK before the new timing advance.
TRAINING_EQ = 64                 # O-P-TRAINING 1 symbols the VTU-R averages.
HANDOVER = 4                     # Symbols from detecting a far SYNCHRO to ours (<= 64).
SYNCHRO_LIMIT = 64
ACQUIRE = 8                      # Symbol periods averaged per timing candidate.
SETTLE = 16                      # Far symbols let pass after the onset.
QUIET_BLOCKS = 8                 # Noise-only blocks before onset detection.
PERIODIC_SNR = 128               # PERIODIC 1 blocks averaged for SNR.
SNR_SYMBOLS = 128                # MEDLEY symbols averaged for the SNR estimate.
USABLE_DB = 20.0                 # Per-symbol SNR for a subcarrier to count in kl0.
NOISE_POOL = 1 << 20
SILENCE = 0.25                   # Seconds of unscheduled silence that abort (12.3.1).
TX = {"O": "down", "R": "up"}
PHASES = (("channel discovery", ("QUIET1", "CHANNEL-DISCOVERY", "SYNCHRO1", "PERIODIC1",
                                 "SYNCHRO2", "SYNCHRO3")),
          ("training", ("QUIET2", "TRAINING", "SYNCHRO4", "PILOT", "TEQ", "ECT", "QUIET3",
                        "PERIODIC2", "SYNCHRO5")),
          ("channel analysis and exchange", ("MEDLEY", "SYNCHRO6")))


def phase_of(state):
    """The initialization phase a transmit state belongs to, or None (SHOWTIME)."""
    for phase, marks in PHASES:
        if any(m in state for m in marks):
            return phase
    return None
RX = {"O": "up", "R": "down"}


class InitError(RuntimeError):
    pass


class StreamLine(base.Line):
    """vdsl2_link's line, kept as a sample stream: per-subcarrier loop gain
    applied at synthesis, integer delay, white noise added as samples are
    sent (drawn at random offsets from a pool of Gaussian samples), and
    samples a receiver has passed discarded."""

    def __init__(self, direction, loop, delay, noise_psd, seed, profile):
        super().__init__(direction, loop, delay, noise_psd, seed, profile,
                         psd=link.transmit_psd(direction, profile))
        self.reference_psd = link.transmit_psd(direction, profile)
        gauss, sigma = self.rng.gauss, self.sigma
        self.pool = array("d", (gauss(0.0, sigma) for _ in range(NOISE_POOL)))
        self.samples = array("d")
        self.origin = 0
        self._cache = {}
        self._medley_key = None
        self.interferers = []         # (first sample, period, tiled waveform).
        self._append([0.0] * delay)

    @property
    def end(self):
        return self.origin + len(self.samples)

    def add_interferer(self, tone, amplitude):
        """Bench fault: a sinusoid at subcarrier position `tone` (a whole or
        half subcarrier), `amplitude` peak, from the next sample sent."""
        period = self.profile.size * (1 if float(tone).is_integer() else 2)
        w = 2 * math.pi * tone / self.profile.size
        wave = array("d", (amplitude * math.cos(w * j) for j in range(period)))
        self.interferers.append((self.end, period, wave * 3))

    def _interfere(self, clean):
        n, end = len(clean), self.end
        if not isinstance(clean, array):
            clean = array("d", clean)
        for first, period, tiled in self.interferers:
            j = (end - first) % period
            while n > 2 * period:
                tiled = tiled + tiled
            clean = array("d", map(add, clean, tiled[j:j + n]))
        return clean

    def _append(self, clean):
        if self.interferers:
            clean = self._interfere(clean)
        n = len(clean)
        o = self.rng.randrange(NOISE_POOL - n)
        lib = dmt.native()
        if lib is None:
            self.samples.extend(map(add, clean, self.pool[o:o + n]))
            return
        if not isinstance(clean, array):
            clean = array("d", clean)
        out = array("d", bytes(8 * n))
        lib.oa_add(n, dmt.address(clean), dmt.address(self.pool) + 8 * o, dmt.address(out))
        self.samples.extend(out)

    def _synth(self, bins):
        return array("d", dmt.synthesize({k: z * self.gain.get(k, 0.0) for k, z in bins.items()},
                                         self.scale, self.profile.size))

    def symbol(self, bins, key=None):
        """One symbol with cyclic prefix; `bins` may be a function giving them,
        called only when `key` is not cached."""
        x = self._cache.get(key) if key is not None else None
        if x is None:
            body = self._synth(bins() if callable(bins) else bins)
            x = body[-self.profile.prefix:] + body
            if key is not None:
                self._cache[key] = x
        self._append(x)

    def prefixed(self, samples):
        """Append a synthesized symbol through the usual line noise model."""
        if len(samples) != self.profile.symbol:
            raise ValueError("wrong number of samples in prefixed symbol")
        self._append(samples)

    def quiet(self, count):
        self._append([0.0] * count)

    def medley(self, octets, symbol, tones, amp):
        """O/R-P-MEDLEY symbol `symbol` of the phase: `octets` on `tones` at
        transmit amplitudes `amp` (vdsl2_soc.medley, free-running scrambler)."""
        p = self.profile
        half = p.size // 2
        lib = dmt.native()
        if lib is None:
            bins = soc.medley(octets, soc.rotations(symbol, tones, half))
            self.symbol({k: z * amp[k] for k, z in bins.items()})
            return
        if self._medley_key is None or self._medley_key[0] is not tones \
                or self._medley_key[1] is not amp:
            self._medley_key = (tones, amp, array("I", tones), array("d", (amp[k] for k in tones)),
                                array("d", (self.gain.get(k, 0.0) for k in tones)))
        _, _, karr, aarr, garr = self._medley_key
        rev, tw = dmt.native_plan(p.size)
        out = array("d", bytes(8 * p.symbol))
        start = symbol * (2 * half + 4) % soc.SCRAMBLER_PERIOD
        a = dmt.address
        lib.oa_medley_symbol(p.size, p.prefix, len(karr), a(karr),
                             int.from_bytes(bytes(octets), "little"), len(octets),
                             a(_PRBS), len(_PRBS), start, a(aarr), a(garr), self.scale,
                             a(rev), a(tw), dmt.native_fused(), a(out))
        self._append(out)

    def periodic(self, bins, index, key):
        """Symbol-length slice `index` of a periodic signal (12.3.6.1)."""
        tripled = self._cache.get(key)
        if tripled is None:
            tripled = self._cache[key] = self._synth(bins) * 3
        n, p = self.profile.size, self.profile.symbol
        start = index * p % n
        self._append(tripled[start:start + p])

    def forget(self):
        self._cache.clear()

    def window(self, start, length):
        i = start - self.origin
        if i < 0:
            raise InitError(f"samples before {self.origin} were discarded")
        return self.samples[i:i + length]

    def discard(self, upto):
        n = upto - self.origin
        if n > 0:
            del self.samples[:n]
            self.origin += n


@dataclass
class Config:
    """What one VTU brings: its targets and the traffic it sends."""
    margin_db: float = 6.0        # VTU-O: TARSNRMds. VTU-R: unused.
    up_margin_db: float = 6.0     # VTU-O's own upstream target.
    trellis: bool = True          # Whether this receiver asks for trellis coding.
    depth: int = 8                # Interleaver depth this receiver configures.
    upbo: tuple = None            # VTU-O: (a, b) per upstream band without US0; None: none.
    soc_bytes: int = 2            # Bex wanted both ways: SOC octets per MEDLEY symbol.
    teq: int = 64                 # Own TEQ training requested, symbols (multiple of 64).
    periodic: int = 256           # PERIODIC 2 requested, symbols (multiple of 64).
    train_min: int = 128          # VTU-R: TMIN-R-P-Train, symbols (multiple of 64).
    timing_error: int = 0         # VTU-R fault: samples its upstream lands late after SYNCHRO 3.
    phase_timeout: float = 10.0   # Seconds allowed per initialization phase (12.3.1).
    mute_after: int = None        # Fault: transmit nothing from this symbol on.
    bit_swap: bool = True         # Whether this receiver requests bit swaps (13.4).
    drop_olr: int = 0             # Fault: OLR requests this VTU never receives.
    defer_olr: bool = False       # Fault: answer every OLR request with Defer (busy).
    packets: list = field(default_factory=list)
    fused_showtime: bool = True  # Use the fused QAM paths for uncoded SHOWTIME.


@dataclass(frozen=True)
class Choice:
    """A receiver's PMD and PMS-TC configuration for its direction."""
    table: tuple                  # bitloading.Entry per subcarrier from 1.
    order: tuple
    trellis: bool
    path: object                  # vdsl2_pmstc.Path, or None when not feasible.
    snrm: float
    pilots: tuple = ()            # Showtime pilot tones (downstream only).
    margin: float = 6.0           # The target margin the bits were loaded at.

    @property
    def status(self):
        return msg.SUCCESS if self.path else msg.NOT_FEASIBLE


def choose(snr_db, medley, profile, margin_db, coded, depth, direction, pilots=()):
    """Bench receiver policy: bits at the target margin, unity gains, zero-bit
    tones first in the ordering, then the loaded tones by index. Zero-bit
    MEDLEY subcarriers keep unity gain (monitored subcarriers, 10.3.3.1), and
    so do the pilot tones, which carry no bits."""
    pilots = tuple(pilots)
    loadable = set(medley) - set(pilots)
    table = base.bit_table(snr_db, loadable, profile.tones, margin_db=margin_db, coded=coded)
    medley_set = set(medley)
    table = tuple(e if e.bits or k not in medley_set else bitloading.Entry(0, bitloading.UNITY)
                  for k, e in enumerate(table, 1))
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
    return Choice(table, order, coded, path, snrm, pilots, margin_db)


def table_from(pmd, medley, profile):
    """A bitloading table (from subcarrier 1) out of PMD bits and gains."""
    rows = [bitloading.Entry()] * (profile.tones - 1)
    for k, (b, g) in zip(medley, pmd.bits_gains):
        rows[k - 1] = bitloading.Entry(b, g)
    return tuple(rows)


# --- PSDs, UPBO and electrical length -----------------------------------------------

def flat_psd(tones, dbm_hz):
    """A PSD descriptor of one level across the subcarriers."""
    tenths = math.floor(10 * dbm_hz)
    return ((tones[0], tenths), (tones[-1], tenths))


def upbo_bands(tones, profile):
    """Upstream bands subject to UPBO: all but US0 (below 276 kHz)."""
    return [b for b in msg.bands_of(tones) if b[0] * profile.spacing > 276_000]


def upbo_mask(kl0, a, b, f_mhz):
    """UPBOMASK of 7.2.1.3.2.2 (reference PSD method), dBm/Hz."""
    root = math.sqrt(f_mhz)
    return -a - b * root + max(kl0, 1.8) * root + 3.5


def upstream_psd(tones, profile, flat, upbo, kl0, breakpoints=8):
    """The VTU-R's PSD descriptor: flat, below UPBOMASK - 3.5 dB in each
    UPBO band where (a, b) is given (at most 32 breakpoints)."""
    bands = msg.bands_of(tones)
    shaped = dict(zip(upbo_bands(tones, profile), upbo or ()))
    points = []
    for band in bands:
        first, last = band
        ab = shaped.get(band)
        if ab is None or ab == (40.0, 0.0):
            points += [(first, math.floor(10 * flat)), (last, math.floor(10 * flat))]
            continue
        a, b = ab
        for i in range(breakpoints):
            k = first + round(i * (last - first) / (breakpoints - 1))
            level = min(flat, upbo_mask(kl0, a, b, k * profile.spacing / 1e6) - 3.5)
            points.append((k, math.floor(10 * level)))
    return tuple(points)


def electrical_length(loss_db, profile):
    """ELE-M0 (7.2.1.3.2.1.1): min loss(f)/sqrt(f) above 1 MHz, f in MHz."""
    values = [loss / math.sqrt(k * profile.spacing / 1e6) for k, loss in loss_db.items()
              if k * profile.spacing >= 1e6]
    return min(values) if values else 0.0


def usable(snr_db, tones, margin_db, coded=False):
    """Subcarriers good enough for 2 bits at the margin."""
    gap = bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)
    need = gap + margin_db + 10 * math.log10(3)
    return [k for k in tones if snr_db.get(k, -99) >= need]


class Endpoint:
    side = ""

    def __init__(self, config, profile, line_out, line_in):
        self.config, self.profile = config, profile
        self.line_out, self.line_in = line_out, line_in
        self.tx_dir, self.rx_dir = TX[self.side], RX[self.side]
        self.supported_tx = base.tones_of(self.tx_dir, profile)
        self.supported_rx = base.tones_of(self.rx_dir, profile)
        self.tx_tones = self.rx_tones = None      # MEDLEY sets, set in channel discovery.
        self.half = profile.size // 2
        self.timeout = round(2 * profile.symbol_rate)
        self.socs = {}
        self.tx_time = 0
        self.tx_count = 0
        self.states = []              # (state, own symbol index, transmit sample).
        self.far = {}                 # What the receiver has learnt, with symbol times.
        self.flags = {}               # What the transmitter has done, with symbol times.
        self.tx_psd = flat_psd(self.supported_tx, line_out.reference_psd)
        self.cd_snr = {}              # SNR on far PERIODIC 1.
        self.snr = {}                 # SNR on far MEDLEY.
        self.choice = None
        self.sent = {}
        self.got = {}
        self.showtime_packets = []
        self.report = self.ptm = None
        self.script_done = False
        self.ta_gap = 0               # Samples the VTU-R delays its symbols after SYNCHRO 3.
        self.phase = self.phase_start = None
        self.phase_limit = round(config.phase_timeout * profile.symbol_rate)
        self.watch_silence = False    # Whether far silence now would be unscheduled.
        self.silent = 0
        self.monitor = None
        self.framer = self.tx_table = self.rx_table = None
        self.tx_olr = None            # A validated swap for our transmitter, not yet flagged.
        self.olr_out = None           # Our request in flight: message, table, sent, tries.
        self.rx_count = 0             # Showtime symbols received.
        self.olr = {"requests": 0, "resent": 0, "deferred": 0, "abandoned": 0, "dropped": 0,
                    "defers_sent": 0, "syncflags": 0, "tx_swaps": 0, "rx_swaps": 0,
                    "unexpected_syncflags": 0, "hold": 0, "changes": [], "snr": None,
                    "switched_at": None, "errors_at_switch": None, "packets_at_switch": None}
        self._last_z = self._eq_cache = self._w_cache = None
        self._script = self.script()
        self._tx = self.transmit()
        self._rx = self.receive()
        self._want = next(self._rx)

    # Engine interface ------------------------------------------------------
    def step(self):
        item = next(self._tx)
        kind, state = item[0], item[1]
        if not self.states or self.states[-1][0] != state:
            self.states.append((state, self.tx_count, self.tx_time))
        p = self.profile
        phase = phase_of(state)
        if phase != self.phase:
            self.phase, self.phase_start = phase, self.tx_count
        elif phase and self.tx_count - self.phase_start >= self.phase_limit:
            raise InitError(f"VTU-{self.side}: {phase} phase timed out after "
                            f"{self.config.phase_timeout:g} s")
        mute = self.config.mute_after
        if mute is not None and self.tx_count >= mute and kind != "quiet":
            item, kind = ("quiet", state, p.symbol, 1), "quiet"
        if kind == "symbol":
            self.line_out.symbol(item[2], item[3])
            samples, symbols = p.symbol, 1
        elif kind == "waveform":
            self.line_out.prefixed(item[2])
            samples, symbols = p.symbol, 1
        elif kind == "medley":
            self.line_out.medley(*item[2])
            samples, symbols = p.symbol, 1
        elif kind == "periodic":
            self.line_out.periodic(item[2], item[3], item[4])
            samples, symbols = p.symbol, 1
        else:
            self.line_out.quiet(item[2])
            samples, symbols = item[2], item[3]
        self.tx_time += samples
        self.tx_count += symbols

    def pump(self):
        arrived = min(self.line_in.end, self.tx_time)
        while self._want is not None:
            start, length = self._want
            if start + length > arrived:
                return
            window = self.line_in.window(start, length)
            self.line_in.discard(start)
            try:
                self._want = self._rx.send(window)
            except StopIteration:
                self._want = None

    @property
    def state(self):
        return self.states[-1][0] if self.states else None

    def learnt(self, key, value=True):
        self.far[key] = (value, self.tx_count)

    def did(self, key):
        self.flags[key] = self.tx_count

    # Protocol ----------------------------------------------------------------------
    def soc(self, phase):
        """The SOC of a phase, made by whichever half gets there first."""
        if phase not in self.socs:
            self.socs[phase] = (soc.ArSoc(f"VTU-{self.side}") if phase == "cd1"
                                else soc.Soc(self.timeout, f"VTU-{self.side}"))
        return self.socs[phase]

    def react(self):
        if self.script_done:
            return
        try:
            next(self._script)
        except StopIteration:
            self.script_done = True
        except soc.SocError as e:
            raise InitError(str(e)) from e

    def send(self, message, phase):
        self.sent[message.code] = message
        self.soc(phase).send(message.encode())

    def await_message(self, code, phase):
        channel = self.soc(phase)
        while not channel.messages:
            yield
        data = channel.messages.popleft()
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

    def wait(self, condition):
        while not condition():
            yield

    def await_choice(self):
        yield from self.wait(lambda: self.snr)
        self.choice = self.make_choice()
        return self.choice

    def channel_analysis_script(self):
        raise NotImplementedError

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

    # Transmitter --------------------------------------------------------------------
    def amplitude(self, tones):
        """Per-subcarrier amplitude for our PSD descriptor, relative to the line's
        reference PSD."""
        ref = self.line_out.reference_psd
        return {k: 10 ** ((msg.psd_at(self.tx_psd, k) - ref) / 20) for k in tones}

    def quiet(self, state):
        return ("quiet", state, self.profile.symbol, 1)

    def discovery_symbol(self, phase, state):
        """One O/R-P-CHANNEL DISCOVERY symbol carrying the next SOC octet."""
        octet = self.soc(phase).take(1)
        amp, reset = self._amp, self._reset_tx
        bins = lambda: {k: z * amp[k] for k, z in soc.medley(octet, reset).items()}
        return ("symbol", state, bins, ("cd", octet[0]))

    def synchro(self, state, tones, amp, reset, tag):
        for i in range(len(soc.SYNCHRO)):
            bins = {k: z * amp[k] for k, z in soc.synchro(i, reset).items()}
            yield ("symbol", state, bins, (tag, soc.SYNCHRO[i]))

    def periodic(self, state, tones, amp, count, tag):
        """A periodic signal (12.3.6.1) of 11 on every subcarrier, reset scrambler."""
        reset = soc.rotations(0, tones, self.half, reset=True)
        bins = {k: soc.point(3) * r * amp[k] for k, r in reset.items()}
        for i in range(count):
            yield ("periodic", state, bins, i, tag)

    def periodic1(self, state):
        yield from self.periodic(state, self.supported_tx, self._amp, PERIODIC, "periodic1")

    def discovery_synchro(self, state):
        yield from self.synchro(state, self.supported_tx, self._amp, self._reset_tx, "cd-synchro")

    def start_discovery_tx(self):
        self._reset_tx = soc.rotations(0, self.supported_tx, self.half, reset=True)
        self._amp = self.amplitude(self.supported_tx)

    # Training (12.3.4.3) ---------------------------------------------------------------
    def start_training_tx(self):
        """From the training phase on: MEDLEY set at the MEDLEY reference PSD."""
        self._reset_tx = soc.rotations(0, self.tx_tones, self.half, reset=True)
        self._amp = self.amplitude(self.tx_tones)

    def training_symbol(self, octet, state, tag):
        """One octet on the MEDLEY set in the Table 12-43 to 12-46 mapping."""
        amp, reset = self._amp, self._reset_tx
        bins = lambda: {k: z * amp[k] for k, z in soc.medley(octet, reset).items()}
        return ("symbol", state, bins, (tag, octet[0]))

    def training2_symbol(self, state):
        return self.training_symbol(self.soc("tr").take(1), state, "training2")

    def training_synchro(self, state):
        """SYNCHRO 4 and 5: MEDLEY set, reset scrambler."""
        yield from self.synchro(state, self.tx_tones, self._amp, self._reset_tx, "tr-synchro")

    def teq_tones(self, first_band):
        """MEDLEY set plus out-of-MEDLEY subcarriers 1 to t_stop + 32, t_stop the
        highest subcarrier of `first_band` (12.3.4.3.1.4, 12.3.4.3.2.4)."""
        stop = max(first_band)
        return tuple(sorted(set(self.tx_tones) | set(range(1, stop + 33))))

    def durations(self):
        """T_VTU-O_TEQ, T_VTU-R_TEQ, T_VTU-O_EC, T_VTU-R_EC and T_Periodic (12.3.4.1)."""
        o, r = (self.sent if self.side == "O" else self.got)[msg.O_PRM], \
               (self.sent if self.side == "R" else self.got)[msg.R_PRM]
        return (max(o.teq_o, r.teq_o), max(o.teq_r, r.teq_r), o.ec, r.ec,
                max(o.periodic, r.periodic))

    def bex(self):
        """SOC octets per symbol for (O-P-MEDLEY, R-P-MEDLEY): the lesser wishes."""
        o, r = (self.sent if self.side == "O" else self.got)[msg.O_TA_UPDATE], \
               (self.sent if self.side == "R" else self.got)[msg.R_TA_UPDATE]
        return min(o.bex_down, r.bex_down), min(o.bex_up, r.bex_up)

    def medley(self, state, until):
        """O/R-P-MEDLEY on our MEDLEY set until `until()` holds."""
        self.line_out.forget()
        amp = self.amplitude(self.tx_tones)
        count = self.bex()[0 if self.side == "O" else 1]
        i = 0
        while not until():
            self.react()
            yield ("medley", state, (self.soc("ca").take(count), i, self.tx_tones, amp), None)
            i += 1

    def synchro6(self, state):
        rotation = soc.rotations(0, self.tx_tones, self.half, reset=True)
        yield from self.synchro(state, self.tx_tones, self.amplitude(self.tx_tones), rotation,
                                "synchro6")

    def showtime(self, framing, pmd, state):
        if pmd is None or pmd.status != msg.SUCCESS or framing is None:
            while True:
                yield self.quiet(f"{self.side}-SILENT")
        table = self.tx_table = table_from(pmd, self.tx_tones, self.profile)
        order = trellis.G993Order(pmd.order)
        self.tx_order, self.tx_coded = order, pmd.trellis
        amp = self.amplitude(self.tx_tones)
        ptm_tx = ptm_tc.Transmitter()
        for packet in self.config.packets:
            ptm_tx.send(packet)
        framer = self.framer = vdsl2_pmstc.Transmitter(
            framing, self.profile, {0: lambda n: ptm_tc.to_bearer(ptm_tx.take(n))})
        mapper = trellis.encode_bits if pmd.trellis else gdmt_data.map_bits

        def transmitter(table):
            if not pmd.trellis and self.config.fused_showtime:
                return gdmt_data.QamWindowTransmitter(self.profile, table, self.line_out.gain,
                                                      self.line_out.scale, order, amplitude=amp)

        encode = transmitter(table)
        pilots = self.tx_pilots = set(getattr(pmd, "pilots", ()))  # R-PMD: the VTU-R's pilots.
        prbs = ShowtimePrbs()
        frame, generation, armed = 3, 0, None      # Sync frame: all ones until a Syncflag.

        def sync_symbol():
            return {k: z * amp[k] for k, z in sync_points(table, self.tx_tones, self.half,
                                                          frame).items() if k not in pilots}
        while True:
            for i in range(SUPERFRAME):
                if armed is not None and i == olr.SWITCH_SYMBOL:
                    table = self.tx_table = armed       # 13.3: from symbol count 9.
                    encode = transmitter(table)
                    armed, generation = None, generation + 1
                    self.olr["tx_swaps"] += 1
                value = framer.symbol()
                filler = fill_points(prbs, table, order, pilots)
                if encode is None:
                    points = mapper(value, table, order)
                    points.update(filler)
                    yield ("symbol", state, {k: z * amp[k] for k, z in points.items()}, None)
                else:
                    yield ("waveform", state, encode(value, filler))
                self.after_data_symbol()
            if self.tx_olr is not None:                 # Acknowledge: the Syncflag (10.5.3).
                armed, self.tx_olr = self.tx_olr, None
                frame ^= 3
                self.olr["syncflags"] += 1
            yield ("symbol", state, lambda: sync_symbol(), ("sync", frame, generation))

    def after_data_symbol(self):
        """Start the OLR time-out once the request's last octet is on the line."""
        out = self.olr_out
        if out is not None and out["sent"] is None and not self.framer.overhead.messages:
            out["sent"] = self.rx_count

    # Receiver ------------------------------------------------------------------------
    def onset(self):
        """Quiet line noise per subcarrier, then the first block of far signal."""
        n = self.profile.size
        pos, noise = 0, 0.0
        for _ in range(QUIET_BLOCKS):
            block = yield (pos, n)
            c = dmt.spectrum(block)
            noise += sum(abs(c[k]) ** 2 for k in range(1, n // 2)) / (n // 2 - 1)
            pos += n
        self.noise_bin = noise / QUIET_BLOCKS
        floor = None
        while True:
            block = yield (pos, n)
            energy = sum(x * x for x in block)
            if floor is None:
                floor = energy
            elif energy > 4 * floor:
                self.onset_at = pos
                return
            pos += n

    def acquire(self):
        """Symbol boundary and equalizer from the repeated far idle symbols."""
        p = self.profile
        n, period, cp = p.size, p.symbol, p.prefix
        ref = soc.medley(b"\x7e", soc.rotations(0, self.supported_rx, self.half, reset=True))
        step = max(1, cp // 2)
        offsets = list(range(0, period, step))
        t0 = self.onset_at + SETTLE * period
        sums = [[0j] * (n // 2) for _ in offsets]
        for i in range(ACQUIRE):
            for j, c in enumerate(offsets):
                spectrum = dmt.spectrum((yield (t0 + i * period + c, n)))
                acc = sums[j]
                for k in range(n // 2):
                    acc[k] += spectrum[k]
        tones = self.supported_rx
        best = None
        for j, c in enumerate(offsets):
            q = {k: sums[j][k] / (ACQUIRE * ref[k]) for k in tones}
            lag = sum(q[k + 1] * q[k].conjugate() for k in tones if k + 1 in q)
            power = sum(abs(v) ** 2 for v in q.values())
            score = abs(lag) / power
            if best is None or score > best[0]:
                best = (score, c, q, lag)
        _, c, q, lag = best
        self.watch_silence = True
        boundary = round(-math.atan2(lag.imag, lag.real) * n / (2 * math.pi)) % n
        d = (cp - boundary) % n            # Window start within the cyclic extension.
        if d > cp:
            d -= n
        start = t0 + c - d                 # A far symbol boundary.
        self.gain = {k: q[k] * dmt.rotation(k, boundary, n) for k in tones}
        self.set_equalizer(self.gain)
        self.boundary = start % period
        after = t0 + (ACQUIRE + 1) * period
        self.pos = start + -(-(after - start) // period) * period

    def set_equalizer(self, gain):
        p = self.profile
        self.inverse = {k: 1 / (g * dmt.rotation(k, p.window - p.prefix, p.size))
                        for k, g in gain.items()}
        self.weight = {k: abs(g) ** 2 for k, g in gain.items()}

    def _symbol(self, tones=None):
        p = self.profile
        samples = yield (self.pos, p.symbol)
        self.pos += p.symbol
        tones = tones or self.rx_tones
        lib = dmt.native()
        if lib is None:
            c = dmt.spectrum(samples[p.window:p.window + p.size])
            inverse = self.inverse
            z = {k: c[k] * inverse[k] for k in tones}
            power = sum(abs(v) ** 2 for v in z.values()) / len(z) if self.watch_silence else 0
        else:
            karr, inv = self._equalizer_arrays(tones)
            rev, tw = dmt.native_plan(p.size)
            window = samples[p.window:p.window + p.size]
            out = array("d", bytes(16 * len(karr)))
            a = dmt.address
            power = lib.oa_equalize(p.size, a(window), len(karr), a(karr), a(inv), a(rev), a(tw),
                                    dmt.native_fused(), a(out))
            z = dict(zip(tones, map(complex, out[0::2], out[1::2])))
            self._last_z = (z, out, karr)
        if self.watch_silence:
            self.check_silence(power)
        return z

    def _equalizer_arrays(self, tones):
        """Subcarriers and interleaved equalizer for the native kernels, kept
        while the equalizer and the subcarrier set stay the same objects."""
        cached = self._eq_cache
        if cached is None or cached[0] is not self.inverse or cached[1] is not tones:
            inv = array("d")
            for k in tones:
                v = self.inverse[k]
                inv.extend((v.real, v.imag))
            cached = self._eq_cache = (self.inverse, tones, array("I", tones), inv)
        return cached[2], cached[3]

    def read_octets(self, z, tones, start, count, rotation=None):
        """vdsl2_soc.read_medley's octets for equalized symbol `z` on `tones`,
        scrambler from bit `start` (0: reset mode)."""
        lib = dmt.native()
        last = self._last_z
        if lib is None or last is None or last[0] is not z:
            if rotation is None:
                p = soc.SCRAMBLER_PERIOD
                rotation = {k: soc._TURN[soc._PRBS[(start + 2 * k) % p],
                                         soc._PRBS[(start + 2 * k + 1) % p]] for k in tones}
            return soc.read_medley(z, rotation, self.weight, count)[0]
        _, zbuf, karr = last
        cached = self._w_cache
        if cached is None or cached[0] is not self.weight or cached[1] is not tones:
            cached = self._w_cache = (self.weight, tones,
                                      array("d", (self.weight[k] for k in tones)))
        a = dmt.address
        word = lib.oa_read_medley(len(karr), a(zbuf), a(karr), a(cached[2]), a(_PRBS), len(_PRBS),
                                  start, count, dmt.native_fused())
        return word.to_bytes(count, "little")

    def check_silence(self, power):
        """Abort on SILENCE seconds of far symbols with no signal (12.3.1)."""
        self.silent = self.silent + 1 if power < 0.05 else 0
        if self.silent >= SILENCE * self.profile.symbol_rate:
            raise InitError(f"VTU-{self.side}: {SILENCE * 1000:g} ms of unscheduled silence")

    def far_synchro(self, first, tones, reset, name):
        """Check SYNCHRO symbols 2-15 after `first` was detected."""
        bad = 0
        for i in range(1, len(soc.SYNCHRO)):
            score = soc.synchro_score((yield from self._symbol(tones)), reset, self.weight)
            bad += (score > 0) != (soc.SYNCHRO[i] == 3)
        if bad > 2:
            raise InitError(f"VTU-{self.side}: far {name} pattern broken in {bad} symbols")

    def far_discovery(self, phase, name):
        """Decode far CHANNEL DISCOVERY symbols into the SOC until a SYNCHRO."""
        tones = self.supported_rx
        reset = soc.rotations(0, tones, self.half, reset=True)
        channel = self.soc(phase)
        while True:
            z = yield from self._symbol(tones)
            if soc.synchro_score(z, reset, self.weight) > 0.5:
                self.learnt(name)
                yield from self.far_synchro(z, tones, reset, name)
                return
            channel.push(self.read_octets(z, tones, 0, 1, reset))
            self.react()

    def far_periodic(self):
        """SNR on far PERIODIC 1, then its SYNCHRO 2."""
        p = self.profile
        n, tones = p.size, self.supported_rx
        start = self.pos
        reset = soc.rotations(0, tones, self.half, reset=True)
        expect = {k: self.gain[k] * soc.point(3) * reset[k] for k in tones}
        sums = {k: 0j for k in tones}
        squares = {k: 0.0 for k in tones}
        first = 8
        for j in range(first, first + PERIODIC_SNR):
            c = dmt.spectrum((yield (start + j * n, n)))
            for k in tones:
                e = c[k] - expect[k]
                sums[k] += c[k]
                squares[k] += abs(e) ** 2
        self.cd_level = {k: abs(sums[k]) / PERIODIC_SNR for k in tones}
        self.cd_snr = {k: 10 * math.log10(2 * self.weight[k] * PERIODIC_SNR / max(squares[k], 1e-300))
                       for k in tones}
        self.pos = start + PERIODIC * p.symbol
        z = yield from self._symbol(tones)
        if soc.synchro_score(z, reset, self.weight) < 0.5:
            raise InitError(f"VTU-{self.side}: no far SYNCHRO 2 after PERIODIC 1")
        self.learnt("synchro2")
        yield from self.far_synchro(z, tones, reset, "synchro2")

    def expecting_synchro6(self):
        raise NotImplementedError

    def far_medley(self):
        """Decode far MEDLEY into the SOC until the far SYNCHRO 6 starts."""
        tones = self.rx_tones
        reset = soc.rotations(0, tones, self.half, reset=True)
        errors = {k: 0.0 for k in tones}
        channel = self.soc("ca")
        count = self.bex()[1 if self.side == "O" else 0]
        j = 0
        while True:
            z = yield from self._symbol()
            if self.expecting_synchro6() and soc.synchro_score(z, reset, self.weight) > 0.5:
                break
            start = j * (2 * self.half + 4) % soc.SCRAMBLER_PERIOD
            rotation = soc.rotations(j, tones, self.half) if j < SNR_SYMBOLS else None
            octets = self.read_octets(z, tones, start, count, rotation)
            if j < SNR_SYMBOLS:
                sent = soc.medley(octets, rotation)
                for k, v in z.items():
                    errors[k] += abs(v - sent[k]) ** 2
                if j + 1 == SNR_SYMBOLS:
                    self.snr = {k: 10 * math.log10(2 * SNR_SYMBOLS / max(e, 1e-30))
                                for k, e in errors.items()}
            channel.push(octets)
            self.react()
            j += 1
        yield from self.far_synchro(z, tones, reset, "synchro6")
        self.learnt("synchro")

    def make_choice(self):
        raise NotImplementedError

    # Training receivers -------------------------------------------------------------
    def _raw(self):
        """The DFT of the next far symbol's window, unequalized."""
        p = self.profile
        samples = yield (self.pos, p.symbol)
        self.pos += p.symbol
        return dmt.spectrum(samples[p.window:p.window + p.size])

    def train_equalizer(self, known, count):
        """Equalizer from `count` far symbols of known content: known(j) gives
        symbol j's unit 4-QAM points on our MEDLEY set."""
        sums = {k: 0j for k in self.rx_tones}
        for j in range(count):
            c = yield from self._raw()
            for k, x in known(j).items():
                sums[k] += c[k] / x
        gain = {k: v / count for k, v in sums.items()}
        self.inverse = {k: 1 / g for k, g in gain.items()}
        self.weight = {k: abs(g) ** 2 for k, g in gain.items()}

    def far_training_onset(self):
        """The first far symbol with signal on our MEDLEY set (after a quiet)."""
        self.watch_silence = False            # R-P-QUIET 2 is scheduled.
        while True:
            start = self.pos
            z = yield from self._symbol()
            power = sum(abs(v) ** 2 for v in z.values()) / len(z)
            if power > 0.5:
                self.pos = start
                self.watch_silence = True
                return

    def await_synchro(self, name, expecting=lambda: True):
        """Scan far symbols on our MEDLEY set for a SYNCHRO 4 or 5 and check it."""
        reset = soc.rotations(0, self.rx_tones, self.half, reset=True)
        while True:
            z = yield from self._symbol()
            if expecting() and soc.synchro_score(z, reset, self.weight) > 0.5:
                self.learnt(name)
                yield from self.far_synchro(z, self.rx_tones, reset, name)
                return

    def far_timing(self, count):
        """Timing error of a far periodic signal starting at self.pos, in samples
        (positive: late), by the phase slope across subcarriers of N-sample
        windows anywhere within it (12.3.6.1: each is a circular shift)."""
        p = self.profile
        n, tones = p.size, self.rx_tones
        start = self.pos
        reset = soc.rotations(0, tones, self.half, reset=True)
        blocks = max(1, min(64, (count * p.symbol) // n - 4))
        sums = {k: 0j for k in tones}
        for j in range(2, 2 + blocks):
            c = dmt.spectrum((yield (start + j * n, n)))
            for k in tones:
                sums[k] += c[k]
        q = {k: sums[k] / (soc.point(3) * reset[k]) for k in tones}
        lag = sum(q[k + 1] * q[k].conjugate() for k in tones if k + 1 in q)
        boundary = round(-math.atan2(lag.imag, lag.real) * n / (2 * math.pi)) % n
        # The periodic block starts `boundary` samples after window start + 2n,
        # so its start lies `boundary` (mod N) after `start`.
        self.pos = start + count * p.symbol
        return (boundary + n // 2) % n - n // 2

    def far_training2(self, until, on_frame=None):
        """Decode far O/R-P-TRAINING 2 into the SOC until a SYNCHRO 5."""
        reset = soc.rotations(0, self.rx_tones, self.half, reset=True)
        channel = self.soc("tr")
        while True:
            z = yield from self._symbol()
            if until() and soc.synchro_score(z, reset, self.weight) > 0.5:
                self.learnt("synchro5")
                yield from self.far_synchro(z, self.rx_tones, reset, "synchro5")
                return
            octet = self.read_octets(z, self.rx_tones, 0, 1, reset)
            seen = len(channel.received)
            channel.push(octet)
            if on_frame:
                for frame in channel.received[seen:]:
                    on_frame(frame)
            self.react()
            self.after_symbol()

    def after_symbol(self):
        pass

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
        mapper = trellis.encode_bits if choice.trellis else gdmt_data.map_bits
        table, pilots = choice.table, set(choice.pilots)
        self.rx_table = table

        def receiver(table):
            if not choice.trellis and self.config.fused_showtime:
                return gdmt_data.QamMonitoredReceiver(self.profile.size, table, self.inverse,
                                                       self.rx_tones, order)

        observe = receiver(table)
        prbs = ShowtimePrbs()
        stats = self.monitor = {"sync": 0, "sync_errors": 0, "monitored": 0,
                                "monitor_errors": 0, "pilot_phase": 0.0}
        frame, armed, seen = 3, None, 0
        noise, count = {}, 0
        timeout = round(olr.TIMEOUT_S * vdsl2_pmstc.data_symbol_rate(self.profile))

        def sync_reference():
            tones = [k for k in self.rx_tones if table[k - 1].gain and k not in pilots]
            return tones, soc.rotations(0, tones, self.half, reset=True), \
                {k: self.weight[k] for k in tones}
        sync_tones, reset, weight = sync_reference()
        while True:
            for i in range(SUPERFRAME):
                if armed is not None and i == olr.SWITCH_SYMBOL:
                    table = self.rx_table = armed
                    observe = receiver(table)
                    armed = None
                    sync_tones, reset, weight = sync_reference()
                    noise, count = {}, 0
                    self.olr["rx_swaps"] += 1
                    self.olr["switched_at"] = self.rx_count
                    self.olr["errors_at_switch"] = (self.report.crc_errors,
                                                    self.report.uncorrectable)
                    self.olr["packets_at_switch"] = len(self.showtime_packets)
                if observe is None:
                    z = yield from self._symbol()
                    value = decode(z, table, order)
                else:
                    p = self.profile
                    samples = yield (self.pos, p.symbol)
                    self.pos += p.symbol
                    value, z, power = observe(samples[p.window:p.window + p.size])
                    if self.watch_silence:
                        self.check_silence(power)
                deframer.symbol(value)
                sent = mapper(value, table, order)
                for k, e in fill_points(prbs, table, order, pilots).items():
                    if k in pilots:
                        phase = abs(cmath.phase(z[k] / e))
                        stats["pilot_phase"] = max(stats["pilot_phase"], phase)
                    else:
                        stats["monitored"] += 1
                        stats["monitor_errors"] += ((z[k].real * e.real < 0)
                                                    or (z[k].imag * e.imag < 0))
                        sent[k] = e
                for k, e in sent.items():
                    d = z[k] - e
                    noise[k] = noise.get(k, 0.0) + d.real * d.real + d.imag * d.imag
                count += 1
                self.rx_count += 1
                seen = self.read_eoc(deframer, seen)
                self.check_olr_timeout(timeout)
            z = yield from self._symbol()
            self.rx_count += 1
            unit = {k: z[k] * 512 / table[k - 1].gain for k in sync_tones}
            score = soc.synchro_score(unit, reset, weight) * (1 if frame == 3 else -1)
            stats["sync"] += 1
            if score < -0.5:                            # A Syncflag (10.5.3).
                frame ^= 3
                out, self.olr_out = self.olr_out, None
                if out is None:
                    self.olr["unexpected_syncflags"] += 1
                else:
                    armed = out["table"]
            else:
                stats["sync_errors"] += score < 0.5
            if count and armed is None:
                self.consider_swap(table, noise, count)
            noise, count = {}, 0

    def snr_from(self, table, noise, count):
        """Per-subcarrier SNR (dB) over a superframe's decisions: signal 2 (gi/512)^2."""
        out = {}
        for k, n in noise.items():
            g = table[k - 1].gain / 512
            out[k] = 10 * math.log10(2 * g * g * count / max(n, 1e-30))
        return out

    def consider_swap(self, table, noise, count):
        """13.4: request a bit swap when a loaded subcarrier's margin has
        dropped well below the target and no other OLR is in flight."""
        if not self.config.bit_swap or self.olr_out is not None or self.framer is None:
            return
        if self.olr["hold"] > 0:
            self.olr["hold"] -= 1
            return
        choice = self.choice
        snr = self.snr_from(table, noise, count)
        self.olr["snr"] = snr
        tones = [k for k in self.rx_tones if k not in set(choice.pilots)]
        changes = olr.plan(table, choice.order, snr, tones, choice.margin, choice.trellis)
        if changes is None:
            return
        new = olr.apply(table, changes, self.rx_tones, choice.pilots, choice.order,
                        choice.trellis)
        message = olr.request_type1(changes)
        self.olr_out = {"message": message, "table": new, "sent": None, "tries": 1}
        self.olr["requests"] += 1
        self.olr["changes"].append(changes)
        self.framer.overhead.send(message, priority="high")

    def check_olr_timeout(self, timeout):
        """Table 11-1: re-send an unanswered request after 400 ms."""
        out = self.olr_out
        if out is None or out["sent"] is None or self.rx_count - out["sent"] < timeout:
            return
        if out["tries"] >= OLR_TRIES:
            self.olr_out = None
            self.olr["abandoned"] += 1
            return
        out["tries"] += 1
        out["sent"] = None
        self.olr["resent"] += 1
        self.framer.overhead.send(out["message"], priority="high")

    def read_eoc(self, deframer, seen):
        """OLR commands for our transmitter and responses to our requests."""
        frames = deframer.messages
        for priority, response, message in frames[seen:]:
            parsed = olr.parse(message)
            if parsed is None:
                continue
            if parsed[0] == "request1" and not response:
                self.answer_olr(parsed[1])
            elif parsed[0] == "defer1" and response and self.olr_out is not None:
                self.olr_out = None
                self.olr["deferred"] += 1
                self.olr["hold"] = OLR_HOLD
        return len(frames)

    def answer_olr(self, changes):
        """11.2.3.3: defer with a reason, or acknowledge with a Syncflag."""
        if self.olr["dropped"] < self.config.drop_olr:   # Fault: the request is lost.
            self.olr["dropped"] += 1
            return
        if self.framer is None:
            return
        if self.config.defer_olr or self.tx_olr is not None:
            reason = olr.BUSY
        else:
            new = olr.apply(self.tx_table, changes, self.tx_tones, self.tx_pilots,
                            self.tx_order, self.tx_coded)
            if new is not None:
                self.tx_olr = new
                return
            reason = olr.INVALID
        self.olr["defers_sent"] += 1
        self.framer.overhead.send(olr.defer_type1(reason), priority="high", response=True)

SUPERFRAME = 256                 # Data symbols before each sync symbol (10.2).
OLR_TRIES = 5                    # Bench: sends of one OLR request before abandoning it.
OLR_HOLD = 4                     # Bench: superframes without requests after a Defer.


class ShowtimePrbs:
    """10.3.3.1: dn = dn-18 xor dn-23 from d1..d23 = 1, reset at the start of
    SHOWTIME; two bits (v0 first) for each monitored subcarrier and pilot tone
    of a data symbol, in tone order."""

    def __init__(self):
        self.reg = [1] * 23           # d(n-1) first.
        self.pending = 23             # d1..d23 come out before the recursion.

    def bit(self):
        if self.pending:
            self.pending -= 1
            return 1
        d = self.reg[17] ^ self.reg[22]
        self.reg.insert(0, d)
        self.reg.pop()
        return d

    def take(self, count):
        return [self.bit() for _ in range(count)]


def filler_tones(table, order):
    """Subcarriers that carry PRBS bits instead of data: zero bits, nonzero
    gain (monitored subcarriers and pilot tones), in tone order."""
    return [k for k in order if not table[k - 1].bits and table[k - 1].gain]


def fill_points(prbs, table, order, pilots):
    """4-QAM points for the filler subcarriers of one data symbol; pilot tones
    overwritten with 00."""
    out = {}
    for k in filler_tones(table, order):
        v0, v1 = prbs.take(2)
        out[k] = gdmt_data.modulate(0 if k in pilots else v1 << 1 | v0, 2) * table[k - 1].gain / 512
    return out


def sync_points(table, tones, half, frame=3):
    """A sync symbol (10.5.1): the sync frame's bit pair on every MEDLEY
    subcarrier under the reset scrambler, scaled by gi; no pilot tones."""
    reset = soc.rotations(0, tones, half, reset=True)
    return {k: soc.point(frame) * reset[k] * table[k - 1].gain / 512 for k in tones
            if table[k - 1].gain}


_PRBS = array("B", soc._PRBS)    # The quadrant scrambler's bits, for native kernels.
R_TRAINING1 = bytes([0xBD])      # Table 12-45: 01, 11, 11, 10 on 10n+1, 3, 5, 7.


def training1_octet(j):
    """O-P-TRAINING 1 symbol j's octet: eight bits of the scrambler's PRBS
    (12.3.6.2) from all ones, never reset or skipped, the first bit as b0."""
    period = soc.SCRAMBLER_PERIOD
    return bytes([sum(soc._PRBS[(8 * j + i) % period] << i for i in range(8))])


def ta_correction(boundary, period):
    """Timing advance correction (O-UPDATE #7) that lands upstream symbol
    boundaries on the VTU-O's own (at multiples of the symbol period)."""
    return (boundary + period // 2) % period - period // 2


# G.993.2 Table 12-21 field 13 is transmit overlap beta. This bench
# uses a rectangular transmit window. p.window is the receive DFT offset.
TX_WINDOW = 0


class Central(Endpoint):
    """The VTU-O: sends downstream, configures upstream."""
    side = "O"

    def signature(self):
        c, p = self.config, self.profile
        flat = msg.psd_at(self.tx_psd, self.supported_tx[0])
        up_flat = self.line_in.reference_psd
        mask = lambda tones, level: flat_psd(tones, level + 3.5)
        bands = upbo_bands(self.supported_rx, p)
        upbo = c.upbo or ((40.0, 0.0),) * len(bands)
        if len(upbo) != len(bands):
            raise InitError(f"UPBO needs (a, b) for {len(bands)} upstream bands")
        return msg.OSignature(
            supported_down=msg.bands_of(self.supported_tx), supported_up=msg.bands_of(self.supported_rx),
            psdmask_down=mask(self.supported_tx, flat), psdmask_up=mask(self.supported_rx, up_flat),
            cdpsd_down=self.tx_psd, cdmaxmask_down=msg._ceiling(math.floor(10 * flat + 35) / 10),
            maxnomatp_down=round(10 * link.vdsl2_profile(p).max_down),
            upbo=tuple((round((a - 40) * 100), round(b * 100)) for a, b in upbo),
            max_rate=100_000_000, tarsnrm=round(10 * c.margin_db),
            window=TX_WINDOW, prefix=p.prefix)

    def script(self):
        # Channel discovery 1: O-SIGNATURE after O-IDLE, until R-MSG 1.
        yield from self.wait(lambda: "idle" in self.flags)
        self.send(self.signature(), "cd1")
        yield from self.await_message(msg.R_MSG1, "cd1")
        self.soc("cd1").acknowledged()
        # Channel discovery 2.
        yield from self.wait(lambda: "synchro2" in self.far and "synchro2" in self.flags)
        mark = max(self.far["synchro2"][1], self.flags["synchro2"])
        yield from self.wait(lambda: self.tx_count >= mark + UPDATE_DELAY)
        p = self.profile
        r_msg1 = self.got[msg.R_MSG1]
        up = usable(self.cd_snr, self.supported_rx, self.config.up_margin_db) or self.supported_rx
        self.correction = ta_correction(self.boundary, p.symbol)
        self.send(msg.OUpdate(final_ele=r_msg1.ele, highest_up=max(up), lowest_up=min(up),
                              ta_correction=self.correction), "cd2")
        r_update = yield from self.await_message(msg.R_UPDATE, "cd2")
        medley = [k for k in self.supported_tx if r_update.lowest_down <= k <= r_update.highest_down]
        self.tx_tones = tuple(medley)
        c = self.config
        self.send(msg.OPrm(mrefpsd_down=self.tx_psd, medley_down=msg.bands_of(medley),
                           prefix=p.prefix, window=TX_WINDOW, idft=p.size, teq_o=c.teq,
                           periodic=c.periodic), "cd2")
        r_prm = yield from self.await_message(msg.R_PRM, "cd2")
        self.rx_tones = msg.tones_in(r_prm.medley_up)
        self.send(msg.OAck(), "cd2")
        yield from self.training_script()
        yield from self.channel_analysis_script()

    def training_script(self):
        """R-TA_UPDATE, O-TA_UPDATE with the measured correction, R-ACK."""
        r_ta = yield from self.await_message(msg.R_TA_UPDATE, "tr")
        yield from self.wait(lambda: self.residual is not None)
        correction = min(self.residual, r_ta.maximum - r_ta.current)
        self.ta_final = correction
        c = self.config
        self.send(msg.OTaUpdate(correction=correction, bex_down=c.soc_bytes, bex_up=c.soc_bytes),
                  "tr")
        yield from self.await_message(msg.R_ACK, "tr")

    def channel_analysis_script(self):
        c = self.config
        self.send(msg.OMsg1(tarsnrm=round(10 * c.margin_db)), "ca")
        yield from self.await_message(msg.R_MSG2, "ca")
        self.send(msg.OTps(), "ca")
        yield from self.await_message(msg.R_TPS_ACK, "ca")
        choice = yield from self.await_choice()
        self.send(self.pms(msg.OPms, choice), "ca")
        yield from self.await_message(msg.R_PMS, "ca")
        self.send(self.pmd(msg.OPmd, choice), "ca")
        yield from self.await_message(msg.R_PMD, "ca")
        self.did("pmd done")              # O-P-SYNCHRO 6 acknowledges R-PMD.

    residual = None                       # Upstream timing error on R-P-PERIODIC 2.
    _activate = None

    def on_training2_frame(self, frame):
        if frame[2] == msg.R_ACK:
            self.learnt("r_ack")
            self._activate = TA_ACTIVATE + 1

    def after_symbol(self):
        """The new timing advance takes effect 5 symbols after R-ACK (12.3.4.1)."""
        if self._activate is None:
            return
        self._activate -= 1
        if self._activate:
            return
        self._activate = None
        p, corr = self.profile, self.ta_final
        self.pos += corr + (-corr) % p.symbol
        self.inverse = {k: v / dmt.rotation(k, corr, p.size) for k, v in self.inverse.items()}

    def make_choice(self):
        c = self.config
        return choose(self.snr, self.rx_tones, self.profile, c.up_margin_db, c.trellis, c.depth,
                      "up")

    def expecting_synchro6(self):
        return "synchro6" in self.flags

    def transmit(self):
        self.start_discovery_tx()
        for _ in range(QUIET1):
            yield self.quiet("O-P-QUIET1")
        for _ in range(O_IDLE):
            yield self.discovery_symbol("cd1", "O-P-CHANNEL-DISCOVERY1")
        self.did("idle")
        while not self.got.get(msg.R_MSG1):
            self.react()
            yield self.discovery_symbol("cd1", "O-P-CHANNEL-DISCOVERY1")
        yield from self.discovery_synchro("O-P-SYNCHRO1")
        yield from self.periodic1("O-P-PERIODIC1")
        yield from self.discovery_synchro("O-P-SYNCHRO2")
        self.did("synchro2")
        while "synchro3" not in self.far or self.tx_count < self.far["synchro3"][1] + HANDOVER:
            self.react()
            yield self.discovery_symbol("cd2", "O-P-CHANNEL-DISCOVERY2")
        yield from self.discovery_synchro("O-P-SYNCHRO3")
        # Training (12.3.4).
        self.start_training_tx()
        j = 0
        while "tmin" not in self.far:
            yield self.training_symbol(training1_octet(j), "O-P-TRAINING1", "o-training1")
            j += 1
        yield from self.training_synchro("O-P-SYNCHRO4")
        o_teq, r_teq, o_ec, r_ec, tp = self.durations()
        settings = self.got[msg.R_MSG1].pilot_settings
        pilots = self.got[msg.R_MSG1].pilots
        amp = self.amplitude(pilots)
        pilot2 = {k: soc.point(0) * amp[k] for k in pilots} if settings & 0x40 else {}
        pilot3 = {k: soc.point(0) * amp[k] for k in pilots} if settings & 0x20 else {}
        for _ in range(o_teq):
            yield ("symbol", "O-P-PILOT2", pilot2, ("pilot2",))
        for _ in range(o_ec):          # Vendor discretionary: the pilot tones alone.
            yield ("symbol", "O-P-ECT", pilot2, ("pilot2",))
        ds1 = [k for k in self.tx_tones if k <= msg.bands_of(self.supported_tx)[0][1]]
        teq = self.teq_tones(ds1 or self.tx_tones[:1])
        yield from self.periodic("O-P-TEQ", teq, self.amplitude(teq), r_teq, "o-teq")
        for _ in range(r_ec):
            yield ("symbol", "O-P-PILOT3", pilot3, ("pilot3",))
        yield from self.periodic("O-P-PERIODIC2", self.tx_tones, self._amp, tp, "o-periodic2")
        self.did("training2")
        while "r_ack" not in self.far or self.tx_count < self.far["r_ack"][1] + TRAINING2_TAIL:
            self.react()
            yield self.training2_symbol("O-P-TRAINING2")
        self.did("synchro5")              # R-P-SYNCHRO 5 may start during ours.
        yield from self.training_synchro("O-P-SYNCHRO5")
        yield from self.medley("O-P-MEDLEY", lambda: "pmd done" in self.flags)
        self.did("synchro6")
        yield from self.synchro6("O-P-SYNCHRO6")
        r_pms, r_pmd = self.got.get(msg.R_PMS), self.got.get(msg.R_PMD)
        yield from self.showtime(r_pms.paths[0] if r_pms else None, r_pmd, "O-SHOWTIME")

    def receive(self):
        yield from self.onset()
        yield from self.acquire()
        yield from self.far_discovery("cd1", "synchro1")
        yield from self.far_periodic()
        yield from self.far_discovery("cd2", "synchro3")
        p = self.profile
        # The VTU-R delays its symbols by the correction after R-P-SYNCHRO 3.
        self.pos += (-self.correction) % p.symbol
        # R-P-QUIET 2, then R-P-TRAINING 1: the equalizer at MREFPSDus.
        yield from self.far_training_onset()
        known = soc.medley(R_TRAINING1, soc.rotations(0, self.rx_tones, self.half, reset=True))
        yield from self.train_equalizer(lambda j: known,
                                        max(self.got[msg.R_PRM].train_min, TRAINING_EQ))
        self.learnt("tmin")
        yield from self.await_synchro("synchro4")
        o_teq, r_teq, o_ec, r_ec, tp = self.durations()
        self.pos += (o_teq + r_teq + o_ec + r_ec) * p.symbol      # R-P-TEQ, QUIET 3, ECT.
        if tp * p.symbol >= 8 * p.size:
            self.residual = yield from self.far_timing(tp)
        else:
            self.residual, self.pos = 0, self.pos + tp * p.symbol
        yield from self.far_training2(lambda: "synchro5" in self.flags, self.on_training2_frame)
        yield from self.far_medley()
        yield from self.showtime_rx()


class Remote(Endpoint):
    """The VTU-R: sends upstream, configures downstream."""
    side = "R"

    def script(self):
        o_sig = yield from self.await_message(msg.O_SIGNATURE, "cd1")
        p = self.profile
        # Received dBm/Hz from the line's digital scale (a calibrated front end).
        ref, scale = self.line_in.reference_psd, self.line_in.scale
        loss = {k: msg.psd_at(o_sig.cdpsd_down, k) - ref - 20 * math.log10(abs(g) / scale)
                for k, g in self.gain.items()
                if abs(g) ** 2 >= self.noise_bin * 10 ** (USABLE_DB / 10)}
        self.ele = electrical_length(loss, p)
        upbo = [(40 + a / 100, b / 100) for a, b in o_sig.upbo]
        self.upbo = upbo
        self.tx_psd = upstream_psd(self.supported_tx, p, self.line_out.reference_psd, upbo, self.ele)
        self.timing_advance = 0 if o_sig.timing_advance == msg.TA_UNSET else o_sig.timing_advance
        pilot = max(self.supported_rx, key=lambda k: abs(self.gain[k]))
        yield from self.wait(lambda: "idle" in self.flags)
        top = max(level for _, level in self.tx_psd)
        self.send(msg.RMsg1(ele=round(10 * self.ele), cdmaxmask_up=msg._ceiling((top + 35) / 10),
                            cdpsd_up=self.tx_psd, pilots=(pilot,), pilot_settings=0x60,
                            timing_advance=self.timing_advance, window=TX_WINDOW, prefix=p.prefix),
                  "cd1")
        yield from self.wait(lambda: "synchro1" in self.far)
        self.soc("cd1").acknowledged()
        # Channel discovery 2.
        o_update = yield from self.await_message(msg.O_UPDATE, "cd2")
        target = o_sig.tarsnrm / 10
        self.target_db = target
        down = usable(self.cd_snr, self.supported_rx, target) or self.supported_rx
        self.send(msg.RUpdate(highest_down=max(down), lowest_down=min(down)), "cd2")
        o_prm = yield from self.await_message(msg.O_PRM, "cd2")
        self.rx_tones = msg.tones_in(o_prm.medley_down)
        medley = [k for k in self.supported_tx
                  if o_update.lowest_up <= k <= o_update.highest_up]
        self.tx_tones = tuple(medley)
        self.final_psd = upstream_psd(self.supported_tx, p, self.line_out.reference_psd, upbo,
                                      o_update.final_ele / 10)
        c = self.config
        self.send(msg.RPrm(mrefpsd_up=self.final_psd, medley_up=msg.bands_of(medley),
                           prefix=p.prefix, window=TX_WINDOW, idft=p.size, teq_r=c.teq,
                           periodic=c.periodic, train_min=c.train_min), "cd2")
        yield from self.await_message(msg.O_ACK, "cd2")
        self.ta_gap = (-o_update.ta_correction) % p.symbol
        self.ta_now = self.timing_advance + o_update.ta_correction
        yield from self.training_script()
        yield from self.channel_analysis_script()

    def training_script(self):
        yield from self.wait(lambda: "training2" in self.flags
                             and self.tx_count >= self.flags["training2"] + R_IDLE2)
        c, p = self.config, self.profile
        self.send(msg.RTaUpdate(current=self.ta_now, correction=0, maximum=p.symbol - 1,
                                bex_down=c.soc_bytes, bex_up=c.soc_bytes), "tr")
        o_ta = yield from self.await_message(msg.O_TA_UPDATE, "tr")
        self.send(msg.RAck(), "tr")
        self.ta_pending = (-o_ta.correction) % p.symbol
        self.ta_now += o_ta.correction

    def channel_analysis_script(self):
        yield from self.await_message(msg.O_MSG1, "ca")
        self.send(msg.RMsg2(), "ca")
        yield from self.await_message(msg.O_TPS, "ca")
        self.send(msg.RTpsAck(), "ca")
        yield from self.await_message(msg.O_PMS, "ca")
        choice = yield from self.await_choice()
        self.send(self.pms(msg.RPms, choice), "ca")
        yield from self.await_message(msg.O_PMD, "ca")
        self.send(self.pmd(msg.RPmd, choice, pilots=choice.pilots), "ca")

    def make_choice(self):
        c = self.config
        # One showtime pilot tone: the downstream MEDLEY subcarrier with the best SNR.
        pilot = max(self.rx_tones, key=lambda k: self.snr[k])
        return choose(self.snr, self.rx_tones, self.profile, self.target_db, c.trellis, c.depth,
                      "down", pilots=(pilot,))

    def expecting_synchro6(self):
        return self.script_done and not self.soc("ca").out

    def transmit(self):
        p = self.profile
        while msg.O_SIGNATURE not in self.got or not hasattr(self, "timing_advance"):
            self.react()
            yield self.quiet("R-P-QUIET1")
        # Align our symbols to the received ones, advanced by the timing advance.
        aligned = (self.boundary - self.timing_advance - self.tx_time) % p.symbol
        if aligned:
            yield ("quiet", "R-P-QUIET1", aligned, 0)
        self.start_discovery_tx()
        for _ in range(R_IDLE):
            yield self.discovery_symbol("cd1", "R-P-CHANNEL-DISCOVERY1")
        self.did("idle")
        while "synchro1" not in self.far or self.tx_count < self.far["synchro1"][1] + HANDOVER:
            self.react()
            yield self.discovery_symbol("cd1", "R-P-CHANNEL-DISCOVERY1")
        yield from self.discovery_synchro("R-P-SYNCHRO1")
        yield from self.periodic1("R-P-PERIODIC1")
        yield from self.discovery_synchro("R-P-SYNCHRO2")
        self.did("synchro2")
        while msg.O_ACK not in self.got:
            self.react()
            yield self.discovery_symbol("cd2", "R-P-CHANNEL-DISCOVERY2")
        yield from self.discovery_synchro("R-P-SYNCHRO3")
        gap = (self.ta_gap + self.config.timing_error) % p.symbol
        if gap:
            yield ("quiet", "R-P-SYNCHRO3", gap, 0)
        # Training (12.3.4).
        self.tx_psd = self.final_psd
        self.start_training_tx()
        for _ in range(R_QUIET2):
            yield self.quiet("R-P-QUIET2")
        while "synchro4" not in self.far or self.tx_count < self.far["synchro4"][1] + SYNCHRO4_DELAY:
            yield self.training_symbol(R_TRAINING1, "R-P-TRAINING1", "r-training1")
        yield from self.training_synchro("R-P-SYNCHRO4")
        o_teq, r_teq, o_ec, r_ec, tp = self.durations()
        teq = self.teq_tones(range(msg.bands_of(self.supported_tx)[0][1] + 1))
        yield from self.periodic("R-P-TEQ", teq, self.amplitude(teq), o_teq, "r-teq")
        for _ in range(r_teq + o_ec):
            yield self.quiet("R-P-QUIET3")
        for _ in range(r_ec):          # Vendor discretionary: silence (no echo to cancel).
            yield self.quiet("R-P-ECT")
        yield from self.periodic("R-P-PERIODIC2", self.tx_tones, self._amp, tp, "r-periodic2")
        self.did("training2")
        rack_at = None
        channel = self.soc("tr")
        while "synchro5" not in self.far or self.tx_count < self.far["synchro5"][1] + HANDOVER:
            self.react()
            if rack_at is not None and self.tx_count == rack_at + 1 + TA_ACTIVATE \
                    and self.ta_pending:
                yield ("quiet", "R-P-TRAINING2", self.ta_pending, 0)
            item = self.training2_symbol("R-P-TRAINING2")
            if rack_at is None and msg.R_ACK in self.sent and not channel.out:
                rack_at = self.tx_count                    # R-ACK's last octet.
                self.did("r_ack")
            yield item
        yield from self.training_synchro("R-P-SYNCHRO5")
        yield from self.medley("R-P-MEDLEY", lambda: "synchro" in self.far and
                               self.tx_count >= self.far["synchro"][1] + HANDOVER)
        self.soc("ca").acknowledged()          # O-P-SYNCHRO 6 acknowledged R-PMD.
        yield from self.synchro6("R-P-SYNCHRO6")
        o_pms, o_pmd = self.got.get(msg.O_PMS), self.got.get(msg.O_PMD)
        yield from self.showtime(o_pms.paths[0] if o_pms else None, o_pmd, "R-SHOWTIME")

    def receive(self):
        yield from self.onset()
        yield from self.acquire()
        yield from self.far_discovery("cd1", "synchro1")
        yield from self.far_periodic()
        yield from self.far_discovery("cd2", "synchro3")
        # O-P-TRAINING 1: the equalizer at MREFPSDds, from the known PRBS octets.
        reset = soc.rotations(0, self.rx_tones, self.half, reset=True)
        yield from self.train_equalizer(lambda j: soc.medley(training1_octet(j), reset),
                                        TRAINING_EQ)
        yield from self.await_synchro("synchro4")
        self.pos += sum(self.durations()) * self.profile.symbol    # Through O-P-PERIODIC 2.
        yield from self.far_training2(lambda: True)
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
               superframes=0, limit=40000, interferer=None):
    """Run both VTUs until each has decoded `showtime_symbols` codewords of
    far SHOWTIME (or delivered all far packets) and `superframes` sync
    symbols, or `limit` symbols pass.

    `interferer` = (direction, superframes, tone, dB): a sinusoid at
    subcarrier position `tone` that appears once the receiver in
    `direction` has seen `superframes` sync symbols, `dB` above the line
    noise in one subcarrier."""
    loop = g9961.Loop(f"{gauge} AWG {metres} m", [("section", gauge, metres)]) if metres else None
    down = StreamLine("down", loop, delay, noise_psd, seed, profile)
    up = StreamLine("up", loop, delay if reverse_delay is None else reverse_delay, noise_psd,
                    seed + 1, profile)
    o = Central(central or Config(), profile, down, up)
    r = Remote(remote or Config(), profile, up, down)
    symbols = 0
    pending = interferer
    while symbols < limit and not (_finished(o, r, showtime_symbols, superframes)
                                   and _finished(r, o, showtime_symbols, superframes)):
        if pending is not None:
            direction, after, tone, db = pending
            line, rx = (down, r) if direction == "down" else (up, o)
            if rx.monitor is not None and rx.monitor["sync"] >= after:
                n = profile.size
                line.add_interferer(tone, math.sqrt(10 ** (db / 10) * 4 * line.sigma ** 2 / n))
                pending = None
        e = min((o, r), key=lambda x: x.tx_time)
        e.step()
        o.pump()
        r.pump()
        symbols += 1
    return Result(o, r, symbols)


def _finished(rx, tx, showtime_symbols, superframes=0):
    if tx.state is None:
        return False
    if tx.state.endswith("SILENT"):
        return True
    if not tx.state.endswith("SHOWTIME") or rx.report is None:
        return False
    if rx.monitor["sync"] < superframes:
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
    ap.add_argument("--unfused-showtime", action="store_true",
                    help="use the separate uncoded SHOWTIME stages for comparison")
    ap.add_argument("--upbo", type=float, nargs=2, metavar=("A", "B"),
                    help="UPBO reference PSD -a - b sqrt(f) for every upstream band but US0")
    ap.add_argument("--packets", type=int, default=4, help="Ethernet-sized packets each way")
    ap.add_argument("--interferer", type=float, nargs=2, metavar=("TONE", "DB"),
                    help="downstream sinusoid at subcarrier TONE (whole or half), DB above "
                         "the noise, from the second showtime superframe; bit swap moves bits off it")
    ap.add_argument("--superframes", type=int, default=0, help="showtime superframes to run")
    a = ap.parse_args()
    profile = phy.g993_2(a.profile, a.plan)
    upbo = None
    if a.upbo:
        upbo = (tuple(a.upbo),) * len(upbo_bands(base.tones_of("up", profile), profile))
    central = Config(margin_db=a.margin, up_margin_db=a.margin, trellis=not a.no_trellis,
                     upbo=upbo, packets=link.bench_packets(a.packets, seed=1),
                     fused_showtime=not a.unfused_showtime)
    remote = Config(trellis=not a.no_trellis, packets=link.bench_packets(a.packets, seed=2),
                    fused_showtime=not a.unfused_showtime)
    interferer = ("down", 1, a.interferer[0], a.interferer[1]) if a.interferer else None
    superframes = a.superframes or (8 if interferer else 0)
    result = initialize(profile=profile, metres=a.metres, noise_psd=a.noise, central=central,
                        remote=remote, superframes=superframes, limit=40000 + 600 * superframes,
                        interferer=interferer)
    fs = vdsl2_pmstc.data_symbol_rate(profile)
    o, r = result.central, result.remote
    print(f"VTU-R: electrical length {r.ele:.1f} dB, timing advance {r.timing_advance} "
          f"then {r.got[msg.O_UPDATE].ta_correction:+d} (discovery) and "
          f"{r.got[msg.O_TA_UPDATE].correction if msg.O_TA_UPDATE in r.got else 0:+d} "
          f"(training) samples; SOC octets per MEDLEY symbol {o.bex()}")
    for e, other in ((o, r), (r, o)):
        print(f"VTU-{e.side}: " + " -> ".join(f"{s}@{i}" for s, i, _ in e.states))
        for phase, channel in e.socs.items():
            print(f"  SOC {phase} sent: " + " ".join(frame_name(*f) for f in channel.sent[:12])
                  + (" ..." if len(channel.sent) > 12 else ""))
        print(f"  MEDLEY {e.tx_dir}: {msg.bands_of(e.tx_tones)}")
        ch = e.choice
        if ch and ch.path:
            bits = sum(x.bits for x in ch.table)
            print(f"  configures {e.rx_dir}: {bits} bits/symbol, trellis {ch.trellis}, "
                  f"SNRM {ch.snrm:.1f} dB, {ch.path}, net {float(ch.path.net_rate(fs)) / 1e6:.2f} Mbit/s")
        if e.report:
            good = sum(x == y for x, y in zip(e.showtime_packets, other.config.packets))
            print(f"  receives: {e.report.codewords} codewords, {e.report.corrected} corrected, "
                  f"{e.report.crc_errors} CRC errors, {good}/{len(other.config.packets)} packets")
        if e.olr["requests"]:
            moved = sorted({k for changes in e.olr["changes"] for k, _, _ in changes})
            print(f"  bit swaps: {e.olr['requests']} requested, {e.olr['resent']} resent, "
                  f"{e.olr['deferred']} deferred, {e.olr['rx_swaps']} done; "
                  f"{len(moved)} subcarriers changed")
    print(f"{result.symbols} symbols simulated; SHOWTIME: {result.showtime}")


if __name__ == "__main__":
    main()
