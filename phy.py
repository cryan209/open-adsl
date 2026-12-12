"""Physical-layer profiles: the DMT numbers each recommendation and annex fixes.

A PhyProfile holds the waveform clock, transform size, cyclic prefix and
the subcarrier sets a transceiver uses. The G.992.1 profiles below are the
single source for the constants `dmt`, `gdmt_training` and `annex_b`
export, so a later recommendation adds a profile instead of new module
globals. G992_5_A is the first: ADSL2+ on 1024-point symbols, used by
adsl2plus_link.py.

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
