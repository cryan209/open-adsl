"""G.992.1 Annex F and G performance tests on G.996.1 loops and noise.

Each case is one row of Tables F.3-F.6 (with the rates of Table F.2) or of
Tables G.1 and G.2. `expected_snr` gives the per-tone SNR the case puts at
each receiver: the bench's nominal transmit PSD (-40 dBm/Hz downstream
less the A.3.1 power cutback, -38 dBm/Hz upstream), the loop's insertion
gain, and the composite noise PSD with any discrete tones spread through
the receiver's rectangular DFT window. `assess` checks those SNRs against
the case's rates with the bench's own bit loading, gap, trellis credit
and framing, at the case's margin. `run` trains the bench on the same
SNRs (see `gdmt_init.Profile.line_snr`) and checks what it reaches.
"""
from dataclasses import dataclass, field, replace
import math

import bitloading
import g9961
from gdmt_messages import Latency, RateOption
from gdmt_training import (C_LOW_FDM, C_LOW_OVERLAP, CUTBACK_BINS, DOWN_PSD, PILOT_BIN, R_BINS,
                           TONE_HZ, UP_PSD, power_cutback)

UP_TONES = tuple(R_BINS)
MAX_DELAY_MS = 12.0         # F.2.1, G.1: 4 + (S - 1)/4 + S·D/4 below 12 ms.
# Bench runs raise tones below this SNR to it. Two bits need at least
# 4.8 dB + gap + margin, about 8 dB at the smallest gap and margin here, so
# no loading changes; it keeps the referred noise (see `line`) from
# swamping the time-domain signal on tones the loop has already lost.
SNR_FLOOR_DB = 3.0


@dataclass(frozen=True)
class Case:
    name: str
    loop: g9961.Loop
    down_kbps: int
    up_kbps: int
    margin_db: float
    trellis: bool
    overlapped: bool
    noise_at_r: tuple = ()           # Sources at the ATU-R (downstream noise).
    noise_at_c: tuple = ()           # Sources at the ATU-C (upstream noise).
    awgn_dbm: float = g9961.AWGN_DBM
    framing: int = 3
    reduced_next: bool = False
    noise_level_db: float = 0.0

    def noise(self, side):
        sources = self.noise_at_r if side == "R" else self.noise_at_c
        return g9961.Noise(sources, self.loop, self.awgn_dbm, self.noise_level_db)


def _adsl(n, side):
    """'ADSL upstream NEXT and ADSL downstream FEXT' at the ATU-R, and the
    mirror at the ATU-C (Tables F.3-F.6)."""
    if side == "R":
        return (("adsl-up-next", n), ("adsl-down-fext", n))
    return (("adsl-down-next", n), ("adsl-up-fext", n))


def _f_cases(category):
    trellis = overlapped = category == 2
    # Table F.2, ATM and STM: (downstream AS0, upstream LS0) kbit/s.
    t_rates = (1696, 160)
    c_rates = (6144, 224) if category == 1 else (6144, 640)
    if category == 1:   # Tables F.3, F.4.
        rows = [("T#7", 6, (("dsl-next", 24),), ()),
                ("T#13", 6, (("dsl-next", 24),), ()),
                ("C#4", 6, (("dsl-next", 24),), (24,)),
                ("C#6", 6, (("hdsl-next", 20),), ()),
                ("C#7", 6, (("dsl-next", 10),), (10,)),
                ("Mid-C", 3, (("t1-next", 10),), ())]
    else:               # Tables F.5, F.6.
        rows = [("T#7", 6, (("dsl-next", 24),), ()),
                ("T#9", 6, (("dsl-next", 24),), ()),
                ("T#13", 6, (("dsl-next", 24),), ()),
                ("C#4", 6, (("hdsl-next", 10), ("dsl-next", 24)), (10,)),
                ("C#6", 6, (("hdsl-next", 10), ("dsl-next", 24)), (10,)),
                ("C#8", 6, (("hdsl-next", 10), ("dsl-next", 24)), (10,)),
                ("Mid-C", 6, (("dsl-next", 10), ("t1-next", 24)), ())]
    cases = []
    for loop, margin, common, adsl in rows:
        down, up = t_rates if loop.startswith("T") else c_rates
        extra_r = sum((_adsl(n, "R") for n in adsl), ())
        extra_c = sum((_adsl(n, "C") for n in adsl), ())
        cases.append(Case(f"F cat {'I' * category} {loop}", g9961.LOOPS[loop], down, up,
                          margin, trellis, overlapped, common + extra_r, common + extra_c,
                          framing=0))
    return cases


# Tables G.1 and G.2: (insertion loss at 300 kHz, down, up, noise at ATU-C, at ATU-R).
G_ROWS = ((0, 6144, 640, None, None),
          (40, 4096, 320, "euro-k", "etsi-a"),
          (50, 2048, 128, "euro-k", "etsi-a"),
          (20, 6144, 640, "etsi-b", "etsi-b"),
          (30, 2048, 512, "etsi-b", "etsi-b"),
          (60, 576, 128, "etsi-a", "etsi-a"),
          (60, 1536, 512, "awgn", "awgn"))


def etsi1_for_loss(db):
    """ETSI loop #1 with X adjusted to `db` insertion loss at 300 kHz (6.1.2)."""
    if not db:
        return g9961.etsi1(0)
    lo, hi = 0.1, 8.0
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if g9961.etsi1(mid).loss_db(300e3) < db else (lo, mid)
    return g9961.etsi1(round((lo + hi) / 2, 4))


def _g_cases(table):
    overlapped = table == 2
    cases = []
    for loss, down, up, at_c, at_r in G_ROWS:
        loop = etsi1_for_loss(loss)
        awgn = None if at_c is None else g9961.AWGN_DBM
        srcs = lambda kind: () if kind in (None, "awgn") else ((kind, 0),)
        noise = "none" if at_c is None else f"{at_c}/{at_r}"
        cases.append(Case(f"G.{table} {loss} dB {down}/{up} {noise}", loop, down, up, 6.0,
                          False, overlapped, srcs(at_r), srcs(at_c), awgn,
                          reduced_next=not overlapped))
    return cases


def cases():
    return _f_cases(1) + _f_cases(2) + _g_cases(1) + _g_cases(2)


# --- Expected SNR -------------------------------------------------------------

def cutback(loop):
    """A.3.1 nPCB from the upstream power the ATU-C receives on tones 7-18."""
    mw = sum(10 ** ((UP_PSD + 20 * math.log10(abs(loop.gain(k * TONE_HZ)))) / 10) * TONE_HZ
             for k in CUTBACK_BINS)
    return power_cutback(10 * math.log10(mw))


def down_tones(overlapped):
    low = C_LOW_OVERLAP if overlapped else C_LOW_FDM
    return tuple(k for k in range(low, 256) if k != PILOT_BIN)


def noise_dbm_per_hz(noise, k):
    """Noise PSD on tone k, with discrete tones spread by the DFT window."""
    w = noise.psd(k * TONE_HZ)
    for f, power in noise.tones:
        w += power * g9961._sinc2(f / TONE_HZ - k) / TONE_HZ
    return g9961.w_to_dbm(w) if w > 0 else -math.inf


def expected_snr(case):
    """{"down": {k: dB}, "up": {k: dB}, "n_pcb": n} for the case."""
    n_pcb = cutback(case.loop)
    out = {"n_pcb": n_pcb}
    for direction, tones, psd, side in (
            ("down", down_tones(case.overlapped), DOWN_PSD - 2 * n_pcb, "R"),
            ("up", UP_TONES, UP_PSD, "C")):
        noise = case.noise(side)
        snr = {}
        for k in tones:
            n = noise_dbm_per_hz(noise, k)
            gain_db = 20 * math.log10(abs(case.loop.gain(k * TONE_HZ)))
            snr[k] = 99.0 if n == -math.inf else min(99.0, psd + gain_db - n)
        out[direction] = snr
    return out


# --- Rates --------------------------------------------------------------------

def transfer_ms(latency):
    s = 0.5 if latency.s == 0 else latency.s
    return 4 + (s - 1) / 4 + s * latency.depth / 4


def rs_gain(option, direction, framing):
    """bitloading.rs_gain_db for the option's interleaved RS code."""
    buffer = option.framing(direction, framing).interleaved
    return bitloading.rs_gain_db(buffer.codeword, buffer.parity)


def _latencies(data_bytes):
    """(S, RSI) choices, each at the deepest interleaving under 12 ms."""
    for s in (1, 2, 4, 8, 16):
        for rsi in (0, 2, 4, 6, 8, 12, 16):
            if data_bytes * s + rsi > 255:
                continue
            depths = [d for d in (1, 2, 4, 8, 16, 32, 64)
                      if transfer_ms(Latency(rsi=rsi, s=s, depth=d)) < MAX_DELAY_MS]
            if depths:
                yield Latency(rsi=rsi, s=s, depth=depths[-1])


def _option(case, down, up):
    rows = [0] * 10
    rows[0], rows[7] = case.down_kbps // 32, case.up_kbps // 32
    return RateOption(bi=tuple(rows), down=down, up=up)


def _direction_margin(case, snr, option, direction):
    try:
        need = option.bits(direction, case.framing)
        gain = rs_gain(option, direction, case.framing)
    except ValueError:
        return None
    code = bitloading.coding(case.trellis, gain)
    margin = bitloading.margin_for(snr[direction], need, **code)
    return (-1.0 if margin is None else margin, -need)


def rate_option(case, snr=None):
    """Interleaved single-latency option for the case's rates: per direction,
    the RS code (S, R) giving the most margin, at the deepest interleaving
    with a payload transfer delay under 12 ms."""
    snr = snr or expected_snr(case)
    ref_down, ref_up = Latency(rsi=16, depth=1), Latency(rsi=4, s=4, depth=1)
    best = {}
    for direction in ("down", "up"):
        data = (case.down_kbps if direction == "down" else case.up_kbps) // 32
        scored = []
        for latency in _latencies(data):
            option = (_option(case, latency, ref_up) if direction == "down"
                      else _option(case, ref_down, latency))
            score = _direction_margin(case, snr, option, direction)
            if score is not None:
                scored.append((score, latency))
        if not scored:
            raise ValueError(f"no option frames {case.name}")
        best[direction] = max(scored, key=lambda x: x[0])[1]
    return _option(case, best["down"], best["up"])


@dataclass
class Assessment:
    case: Case
    option: RateOption
    n_pcb: int
    need: dict = field(default_factory=dict)       # Data bits per symbol the option needs.
    have: dict = field(default_factory=dict)       # Data bits the SNR carries at the margin.
    margin: dict = field(default_factory=dict)     # Largest margin carrying the option.
    rs_gain: dict = field(default_factory=dict)    # RS coding gain credited (dB).
    # Largest margin with the fine gains G.992.1 allows (bitloading.fine_gain_loading):
    # the most a transmitter can do with this code and power budget.
    fine_margin: dict = field(default_factory=dict)

    @property
    def ok(self):
        return all(self.have[d] >= self.need[d] for d in ("down", "up"))


# Aggregate transmit power limits as tones at the nominal (cut back) PSD:
# 20.4 dBm is -3.65 dBm on 255 tones (A.1.2.3), 12.5 dBm is -1.65 dBm on 26 (A.2.4.3).
AGGREGATE_TONES = {"down": 255, "up": 26}


def assess(case, snr=None, fine=True):
    snr = snr or expected_snr(case)
    option = rate_option(case, snr)
    a = Assessment(case, option, snr["n_pcb"])
    for direction in ("down", "up"):
        gain = rs_gain(option, direction, case.framing)
        code = bitloading.coding(case.trellis, gain)
        need = option.bits(direction, case.framing)
        a.rs_gain[direction] = gain
        a.need[direction] = need
        a.have[direction] = bitloading.data_capacity(snr[direction], margin_db=case.margin_db,
                                                     **code)
        a.margin[direction] = bitloading.margin_for(snr[direction], need, **code)
        if not fine:
            continue
        a.fine_margin[direction] = bitloading.fine_gain_margin(
            snr[direction], need, budget=AGGREGATE_TONES[direction], **code)
    return a


def report(assessments):
    lines = [f"{'case':40s} {'nPCB':>4s} {'down need/have':>15s} {'up need/have':>13s}"
             f" {'margin dn/up':>13s} {'fine gains':>11s} {'RS dB':>9s}  result"]
    for a in assessments:
        m = "/".join("-" if a.margin[d] is None else f"{a.margin[d]:g}" for d in ("down", "up"))
        fm = "/".join("-" if a.fine_margin.get(d) is None else f"{a.fine_margin[d]:.1f}"
                      for d in ("down", "up"))
        lines.append(f"{a.case.name:40s} {a.n_pcb:4d} {a.need['down']:7d}/{a.have['down']:<7d}"
                     f" {a.need['up']:6d}/{a.have['up']:<6d} {m:>13s} {fm:>11s} "
                     f"{a.rs_gain['down']:4.1f}/{a.rs_gain['up']:<4.1f}  "
                     f"{'pass' if a.ok else 'FAIL'}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(report([assess(c) for c in cases()]))


# --- Bench runs ---------------------------------------------------------------

def _tone_magnitude(direction):
    """|DFT coefficient| of one MEDLEY data tone at the nominal PSD (no cutback)."""
    from dmt import CP, spectrum
    from gdmt_init import c_medley, r_medley
    if direction == "down":
        return abs(spectrum(c_medley(0, 0, C_LOW_OVERLAP)[CP:])[40])
    return abs(spectrum(r_medley(0)[CP:])[10])


def line(case, snr=None):
    """Flat gains and per-tone noise variances that put `expected_snr` on
    every tone of the bench (see gdmt_init.Link.set_line_noise).

    The flat gain keeps the loop's received power where the bench measures
    it: tones 7-18 upstream for the A.3.1 cutback, the used band downstream.
    """
    snr = snr or expected_snr(case)
    out = {}
    for direction, band, psd, side in (("up", CUTBACK_BINS, UP_PSD, "C"),
                                       ("down", down_tones(case.overlapped), DOWN_PSD, "R")):
        g = math.sqrt(sum(abs(case.loop.gain(k * TONE_HZ)) ** 2 for k in band) / len(band))
        noise = case.noise(side)
        variances = {}
        if case.awgn_dbm is not None or noise.sources:
            ref = (g * _tone_magnitude(direction)) ** 2
            for k in range(1, 256):
                h2 = abs(case.loop.gain(k * TONE_HZ)) ** 2
                n_db = noise_dbm_per_hz(noise, k)
                variances[k] = min(ref * 10 ** ((n_db - psd) / 10) / h2,
                                   ref * 10 ** (-SNR_FLOOR_DB / 10))
        out[direction] = (g, variances)
    return out


def profile(case, option, superframes=3):
    from gdmt_init import Profile
    margin = int(math.ceil(case.margin_db))
    return Profile(c_rates1=(option,) * 4, fixed_rates=True, down_margin=margin, up_margin=margin,
                   c_trellis=case.trellis, r_trellis=case.trellis,
                   c_framing=case.framing, r_framing=case.framing, r_dual=(False, False),
                   c_echo_canceller=case.overlapped, r_echo_canceller=case.overlapped,
                   c_reduced_next=case.reduced_next, showtime_superframes=superframes,
                   rs_coding_gain_db=(rs_gain(option, "down", case.framing),
                                      rs_gain(option, "up", case.framing)))


@dataclass
class Run:
    case: Case
    result: object
    option: RateOption

    @property
    def problems(self):
        r, out = self.result, []
        if not r.showtime:
            return [f"no SHOWTIME: {r.central_reason or r.remote_reason}"]
        for direction, kbps in (("down", self.case.down_kbps), ("up", self.case.up_kbps)):
            if r.rates[f"{direction}_kbps"] != kbps:
                out.append(f"{direction} {r.rates[f'{direction}_kbps']} kbit/s, not {kbps}")
            if r.rates[f"{direction}_margin"] < self.case.margin_db:
                out.append(f"{direction} margin {r.rates[f'{direction}_margin']} dB")
        for name, counts in (("down", r.downstream), ("up", r.upstream)):
            if counts["crc_errors"]:
                out.append(f"{name} CRC errors {counts['crc_errors']}")
        for direction, buffers in (r.transfer_delay or {}).items():
            for buffer, delay in buffers.items():
                if not delay["ok"] or delay["max_ms"] >= MAX_DELAY_MS:
                    out.append(f"{direction} {buffer} transfer delay {delay['max_ms']:.2f} ms")
        return out


def run(case, superframes=3):
    """Train the bench on the case's line and check rates, margin and CRCs."""
    from gdmt_init import initialize
    snr = expected_snr(case)
    option = rate_option(case, snr)
    ln = line(case, snr)
    result = initialize(gain=ln["up"][0], reverse_gain=ln["down"][0],
                        profile=profile(case, option, superframes),
                        line_noise={d: v for d, (_, v) in ln.items() if v},
                        rx_agc={d: 1 / g for d, (g, _) in ln.items()})
    return Run(case, result, option)


# --- Impulse noise (F.2.2, G.996.1 5.1.3) ----------------------------------------

IMPULSES_PER_LEVEL = 15       # 5.1.3.2: each level is applied 15 times.
IMPULSE_SPACING = 6           # Superframes between impulses (> interleaver delay).


def volts_per_unit(direction):
    """Volts at the U interface for one bench unit at the transmitter."""
    psd = DOWN_PSD if direction == "down" else UP_PSD
    v_rms = math.sqrt(1e-3 * 10 ** (psd / 10) * TONE_HZ * 100)
    return v_rms / (_tone_magnitude(direction) / math.sqrt(2))


IMPULSE_LOOPS = {"F cat I": ("T#7", "T#13", "C#4", "C#6", "C#7", "Mid-C"),       # Table F.7.
                 "F cat II": ("T#7", "T#9", "T#13", "C#4", "C#6", "C#8", "Mid-C")}  # Table F.8.
IMPULSE_NOISE_DB = -4.0       # F.2.2: interference 4 dB below the reference level.


def impulse_cases():
    """Annex F impulse tests (Tables F.7, F.8): the F.2.1 case with its
    crosstalk composite 4 dB down. Annex G defines none."""
    out = []
    for case in cases():
        group, _, loop = case.name.rpartition(" ")
        if loop in IMPULSE_LOOPS.get(group, ()):
            out.append(replace(case, noise_level_db=IMPULSE_NOISE_DB))
    return out


def impulse_option(case, deep=True):
    """The option the crosstalk test (F.2.1, full interference) selects,
    within its 12 ms delay limit; with `deep`, at interleave depth 64.
    F.2.2 fixes the rates and crosstalk but no delay limit, so a modem may
    spread an impulse over more codewords."""
    option = rate_option(replace(case, noise_level_db=0.0))
    if not deep:
        return option
    return replace(option, **{d: replace(getattr(option, d), depth=64) for d in ("down", "up")})


def impulse_bins(case, number, peak_mv, snr=None):
    """Impulse at the ATU-R input, referred tone by tone as `line` refers the
    noise: its DFT over a block starting with it, times g / H(f)."""
    from dmt import N, spectrum
    from gdmt_training import FS
    snr = snr or expected_snr(case)
    g = line(case, snr)["down"][0]
    wave = [v * 1e-3 / volts_per_unit("down") for v in g9961.impulse(number, FS, peak_mv)]
    coefficients = spectrum((wave + [0.0] * N)[:N])
    return {k: coefficients[k] * g / case.loop.gain(k * TONE_HZ)
            for k, s in snr["down"].items() if s >= SNR_FLOOR_DB}


def impulse_trial(case, number, peak_mv, count=IMPULSES_PER_LEVEL, seed=1, deep=True):
    """Fraction of `count` impulses that cause a CRC error or an
    uncorrectable codeword downstream, and the background error count."""
    import random
    from dmt import SYMBOL
    from gdmt_data import FRAMES
    from gdmt_init import initialize
    snr = expected_snr(case)
    option = impulse_option(case, deep)
    ln = line(case, snr)
    bins = tuple(impulse_bins(case, number, peak_mv, snr).items())
    rng = random.Random(seed)
    at = [IMPULSE_SPACING * (i + 1) for i in range(count)]
    schedule = tuple(("down", n, rng.randrange(FRAMES * SYMBOL), bins) for n in at)
    superframes = at[-1] + IMPULSE_SPACING + 1
    p = profile(case, option, superframes)
    p = type(p)(**{**p.__dict__, "impulses": schedule})
    result = initialize(gain=ln["up"][0], reverse_gain=ln["down"][0], profile=p,
                        line_noise={d: v for d, (_, v) in ln.items() if v},
                        rx_agc={d: 1 / gain for d, (gain, _) in ln.items()})
    if not result.showtime:
        raise RuntimeError(f"{case.name}: no SHOWTIME ({result.central_reason or result.remote_reason})")
    # An impulse errors when user data does: a CRC error in a buffer that
    # carries bearer bytes, or an uncorrectable codeword. The fast byte alone
    # (no payload in the fast buffer) is overhead the BER test does not see.
    # Deinterleaving delays an error by up to S*D/4 ms, under 5 superframes.
    history = result.downstream["payload_error_history"]
    hit = sum(history[min(n + IMPULSE_SPACING - 1, len(history) - 1)] - history[n - 1] > 0 for n in at)
    background = history[at[0] - 1]
    return hit / count, background


def threshold_mv(case, number, low=1.0, high=400.0, steps=6, **options):
    """ue: the impulse amplitude (table peak, mV) at which half the impulses
    cause an error, by bisection on a log scale. Returns `high` itself
    (a lower bound on ue) when even that does not reach half."""
    if impulse_trial(case, number, high, **options)[0] < 0.5:
        return high
    for _ in range(steps):
        mid = math.sqrt(low * high)
        if impulse_trial(case, number, mid, **options)[0] >= 0.5:
            high = mid
        else:
            low = mid
    return math.sqrt(low * high)


def impulse_test(case, **options):
    """(ue1, ue2, E): E must stay below 0.14 % (G.996.1 5.1.3.2)."""
    ue1 = threshold_mv(case, 1, **options)
    ue2 = threshold_mv(case, 2, **options)
    return ue1, ue2, g9961.errored_second_probability(ue1, ue2)
