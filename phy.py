"""Physical-layer profiles: the DMT numbers each recommendation and annex fixes.

A PhyProfile holds the waveform clock, transform size, cyclic prefix and
the subcarrier sets a transceiver uses. The G.992.1 profiles below are the
single source for the constants `dmt`, `gdmt_training` and `annex_b`
export, so a later recommendation adds a profile instead of new module
globals. G992_5_A is the first: ADSL2+ on 1024-point symbols, used by
adsl2plus_link.py. g993_2() builds VDSL2 profiles (G.993.2 Table 6-1) on
a band plan, for vdsl2_link.py.

Tone sets marked "bench choice" are vendor discretionary in G.992.1; the
ones here are the bench's documented choices (specs/COVERAGE.md).
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class PhyProfile:
    name: str
    sample_rate: int        # Shared waveform clock, samples/s.
    size: int               # IDFT points: twice the subcarrier count.
    prefix: int             # Cyclic prefix samples per symbol.
    pilot: int              # Pilot subcarrier.
    upstream: tuple         # Usable upstream subcarriers.
    downstream: tuple       # Downstream subcarriers with FDM.
    overlap_low: int        # Lowest downstream subcarrier with echo cancelling.
    cutback: tuple = ()     # Subcarriers measured for G.992.1 power cut-back.

    def __post_init__(self):
        if self.size < 2 or self.size & (self.size - 1):
            raise ValueError("transform size must be a power of two")
        if not 0 <= self.prefix < self.size:
            raise ValueError("cyclic prefix must be shorter than the symbol")
        for k in (self.pilot, *self.upstream, *self.downstream, self.overlap_low, *self.cutback):
            if not 0 < k < self.tones:
                raise ValueError(f"subcarrier {k} outside 1..{self.tones - 1}")

    @property
    def tones(self):
        """Subcarrier count, including DC; the Nyquist tone is index `tones`."""
        return self.size // 2

    @property
    def spacing(self):
        """Subcarrier spacing in Hz."""
        return self.sample_rate / self.size

    @property
    def symbol(self):
        """Samples in one prefixed symbol."""
        return self.size + self.prefix

    @property
    def window(self):
        """Receivers centre their DFT window in the cyclic prefix."""
        return self.prefix // 2

    @property
    def symbol_rate(self):
        """Prefixed symbols per second, sync symbols included."""
        return self.sample_rate / self.symbol

    def downstream_from(self, low):
        """Downstream subcarriers from `low` up to the last below Nyquist."""
        return tuple(range(low, self.tones))


# G.992.1 Annex A, ADSL over POTS: 256 tones at 4.3125 kHz (7.11.1, A.1.1).
G992_1_A = PhyProfile(
    name="G.992.1 Annex A", sample_rate=2_208_000, size=512, prefix=32, pilot=64,
    upstream=tuple(range(7, 32)),       # Bench choice of usable upstream lower edge.
    downstream=tuple(range(33, 256)),   # Bench FDM choice: downstream above upstream.
    overlap_low=7,
    cutback=tuple(range(7, 19)))        # A.3.1 measures subcarriers 7-18.

# G.992.1 Annex B, ADSL over ISDN: pilot 96, upstream 33-63 (B.1, B.2).
G992_1_B = PhyProfile(
    name="G.992.1 Annex B", sample_rate=2_208_000, size=512, prefix=32, pilot=96,
    upstream=tuple(range(33, 64)),
    downstream=tuple(range(65, 256)),   # Bench FDM choice.
    overlap_low=33,
    cutback=tuple(range(36, 48)))       # B.3.3 permits 12 consecutive bins in 36..51.

# G.992.1 Annex C, alongside TCM-ISDN: Annex A tones; the hyperframe timing
# lives in annex_c.py.
G992_1_C = PhyProfile(
    name="G.992.1 Annex C", sample_rate=G992_1_A.sample_rate, size=G992_1_A.size,
    prefix=G992_1_A.prefix, pilot=G992_1_A.pilot, upstream=G992_1_A.upstream,
    downstream=G992_1_A.downstream, overlap_low=G992_1_A.overlap_low,
    cutback=G992_1_A.cutback)

# G.992.3 Annex A and Annex L Table L.11, split passbands only. NSCus
# stays 32 even when the mask stops below tone 31. Pilot 64 is nominal;
# initialization measures C-COMB2 and signals its own choice in R-MSG-PCB.
G992_3_A = PhyProfile('G.992.3 Annex A', 2_208_000, 512, 32, 64,
                      tuple(range(7, 32)), tuple(range(33, 256)), 7)
G992_3_L1 = PhyProfile('G.992.3 Annex L Mode 1', 2_208_000, 512, 32, 64,
                       tuple(range(7, 25)), tuple(range(33, 129)), 7)
G992_3_L2 = PhyProfile('G.992.3 Annex L Mode 2', 2_208_000, 512, 32, 64,
                       tuple(range(7, 15)), tuple(range(33, 129)), 7)

# G.992.5 Annex A, ADSL2+ over POTS: NSCds = 512 and NSCus = 32 (Tables A.1,
# A.2), a 2 x NSC = 1024-point IDFT at 1024 x 4.3125 kHz, and a cyclic prefix
# of NSC/8 = 64 samples (8.8.3). Upstream shares the clock with ideal
# interpolation, as in the G.992.1 profiles. The ATU-R picks the C-TREF pilot
# in R-MSG-PCB (Table 8-32, C-PILOT); 64 is the bench's choice. G.992.3 sets power cut-back from
# C-COMB rather than measured tones, so `cutback` is empty.
G992_5_A = PhyProfile(
    name="G.992.5 Annex A", sample_rate=4_416_000, size=1024, prefix=64, pilot=64,
    upstream=tuple(range(7, 32)),       # Bench choice, as G.992.1 Annex A.
    downstream=tuple(range(33, 512)),   # Bench FDM choice; the A.1.3 passband starts at 138 kHz.
    overlap_low=7)

DEFAULT = G992_1_A
G992_1 = {"A": G992_1_A, "B": G992_1_B, "C": G992_1_C}


def for_annex(annex):
    """The G.992.1 profile for annex A, B or C."""
    try:
        return G992_1[annex]
    except KeyError:
        raise ValueError(f"no G.992.1 profile for annex {annex!r}") from None


# --- G.993.2 VDSL2 ------------------------------------------------------------

@dataclass(frozen=True)
class Vdsl2Profile:
    """One column of G.993.2 (02/2019) Table 6-1."""
    name: str
    spacing: float          # Subcarrier spacing, Hz.
    max_down: float         # Maximum aggregate downstream transmit power, dBm.
    max_up: float           # Maximum aggregate upstream transmit power, dBm.
    us0: str                # Support of US0: "required", "regional" or "not supported".
    net_rate: int           # Minimum bidirectional net data rate capability (MBDC), bit/s.
    delay_octets: int       # Aggregate interleaver and de-interleaver delay.
    inverse_s: tuple        # (1/S)max downstream, upstream.
    tops: dict              # Band plan: (highest downstream, highest upstream subcarrier).

    @property
    def d_max(self):
        """Maximum interleaving depth: the aggregate delay over 32 (Note 4)."""
        return self.delay_octets // 32

    def nsc(self, plan):
        """N, a power of two, with N - 1 at or above both top indices (10.4.3)."""
        n = 32
        while n - 1 < max(self.tops[plan]):
            n *= 2
        return n


_4K, _8K = 4312.5, 8625.0


def _profile(name, spacing, down, us0, rate, delay, inverse_s, ade, e997):
    tops = {"998ADE17": ade, "997": e997}
    if spacing == _4K:
        tops["997E17"] = e997
    return Vdsl2Profile(name, spacing, down, 14.5, us0, rate, delay, inverse_s, tops)


# Annex B 998ADE and 997E profile limits. The band plan may end sooner.
G993_2_PROFILES = {p.name: p for p in (
    _profile("8a", _4K, 17.5, "required", 50_000_000, 65536, (24, 12), (1971, 1205), (1634, 2047)),
    _profile("8b", _4K, 20.5, "required", 50_000_000, 65536, (24, 12), (1971, 1205), (1634, 2047)),
    _profile("8c", _4K, 11.5, "required", 50_000_000, 65536, (24, 12), (1971, 1205), (1634, 1182)),
    _profile("8d", _4K, 14.5, "required", 50_000_000, 65536, (24, 12), (1971, 1205), (1634, 2047)),
    _profile("12a", _4K, 14.5, "required", 68_000_000, 65536, (24, 24), (1971, 2782), (1634, 2782)),
    _profile("12b", _4K, 14.5, "regional", 68_000_000, 65536, (24, 24), (1971, 2782), (1634, 2782)),
    _profile("17a", _4K, 14.5, "regional", 100_000_000, 98304, (48, 24), (4095, 2782), (3246, 4095)),
    _profile("30a", _8K, 14.5, "not supported", 200_000_000, 131072, (28, 28), (2885, 3478),
             (3130, 3478)),
)}

# Band plans as (direction, low Hz, high Hz), from G.993.2 Annex B Table B.1:
# 998ADE17, 997 and 997E17, with US0 at 25-138 kHz (POTS variants). A subcarrier
# belongs to the band whose (low, high] holds its frequency (bench rule; the
# Annex B limit PSD masks set the real edges). Annex A's plan 998 has the
# same edges up to 12 MHz.
BAND_PLANS = {
    "998ADE17": (("up", 25e3, 138e3), ("down", 138e3, 3.75e6), ("up", 3.75e6, 5.2e6),
                 ("down", 5.2e6, 8.5e6), ("up", 8.5e6, 12e6), ("down", 12e6, 17.664e6)),
    "997": (("up", 25e3, 138e3), ("down", 138e3, 3.0e6), ("up", 3.0e6, 5.1e6),
            ("down", 5.1e6, 7.05e6), ("up", 7.05e6, 12e6)),
}
BAND_PLANS["997E17"] = BAND_PLANS["997"] + (
    ("down", 12e6, 14e6), ("up", 14e6, 17.664e6))
CE_M = 5                    # Mandatory cyclic extension: m x N/32 samples (10.4.4).


def band_tones(plan, direction, spacing, top, us0=True):
    """Subcarriers 1..top of `direction` in `plan`."""
    out = []
    for d, low, high in BAND_PLANS[plan]:
        if d != direction or (not us0 and high <= 138e3):
            continue
        first = int(low // spacing) + 1
        last = min(int(high // spacing), top)
        out.extend(range(first, last + 1))
    return tuple(out)


def g993_2(profile="17a", plan="998ADE17", us0=None):
    """A PhyProfile for a VDSL2 profile on a band plan.

    The IDFT has 2N points at 2N x spacing samples/s, N the smallest power
    of two with N - 1 at or above the profile's top subcarriers on the plan
    (10.4.3; real transceivers exchange N per direction). The cyclic
    extension is m x N/32 samples with m = 5, so a 4.3125 kHz profile sends
    4000 symbols/s and 30a 8000 (10.4.4). The bench puts the whole extension
    in front as a prefix, without the cyclic suffix and windowing overlap
    (beta = 0). US0 is used unless the profile does not support it or
    `us0` is False. VDSL2 has no fixed pilot; `pilot` is the first
    downstream subcarrier and is not used by the VDSL2 bench.
    """
    p = G993_2_PROFILES[profile]
    if plan not in p.tops:
        raise ValueError(f"unsupported VDSL2 profile/plan: {profile}/{plan}")
    if us0 is None:
        us0 = p.us0 != "not supported"
    elif us0 and p.us0 == "not supported":
        raise ValueError(f"profile {profile} does not support US0")
    n = p.nsc(plan)
    top_down, top_up = p.tops[plan]
    down = band_tones(plan, "down", p.spacing, top_down)
    up = band_tones(plan, "up", p.spacing, top_up, us0)
    return PhyProfile(name=f"G.993.2 {profile} {plan}", sample_rate=round(2 * n * p.spacing),
                      size=2 * n, prefix=CE_M * n // 32, pilot=down[0], upstream=up,
                      downstream=down, overlap_low=min(up + down))
