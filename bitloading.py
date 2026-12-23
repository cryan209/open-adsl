"""G.992.1 Annex A B&G payloads and a simple offline SNR-gap allocator."""
from dataclasses import dataclass
import heapq
from math import erfc, exp, floor, isfinite, lgamma, log, log1p, log10, log2, sqrt

# Indexed by transmitter of the message, not direction of the payload data.
TONES = {"c": 31, "r": 255}
UNITY = 512  # Unsigned Q3.9 amplitude gain relative to MEDLEY.
GAP_DB = 9.8          # Uncoded QAM gap at 1e-7 symbol error rate.
TRELLIS_GAIN_DB = 3.0  # Bench credit for Wei's code (about 5 dB measured).


def trellis_overhead(loaded):
    """Coded bits per DMT symbol: ceil(ncloaded / 2) + 4 (10.9.2.8)."""
    return (loaded + 1) // 2 + 4 if loaded else 0


def coding(trellis, rs_gain_db=0.0):
    """Gap and trellis keyword arguments for the functions below."""
    return {"trellis": trellis,
            "gap_db": GAP_DB - (TRELLIS_GAIN_DB if trellis else 0) - rs_gain_db}


def _q_inverse(p):
    lo, hi = 0.0, 40.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if 0.5 * erfc(mid / sqrt(2)) > p else (lo, mid)
    return lo


def _rs_output_errors(p, n, t):
    """Byte error rate after decoding RS(n, n - 2t) at input byte error rate p."""
    total = 0.0
    for i in range(t + 1, n + 1):
        total += i / n * exp(lgamma(n + 1) - lgamma(i + 1) - lgamma(n - i + 1)
                             + i * log(p) + (n - i) * log1p(-p))
    return total


def rs_gain_db(codeword, parity, target=1e-7, bytes_per_error=2):
    """Gross coding gain of a t = parity/2 Reed-Solomon code at `target`.

    Byte errors are taken as independent (the interleaver's job), and each
    QAM symbol error as corrupting `bytes_per_error` bytes. The gain is the
    QAM SNR ratio between an uncoded symbol error rate of `target` and the
    symbol error rate the decoder can take while still delivering `target`
    (both read from Pe = 4 Q(sqrt(3 SNR / (M - 1)))). The rate cost of the
    parity is already in the option's bits per symbol.
    """
    t = parity // 2
    if t <= 0 or codeword <= parity:
        return 0.0
    lo, hi = -20.0, -0.3
    for _ in range(80):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _rs_output_errors(10 ** mid, codeword, t) < target else (lo, mid)
    symbol_errors = 10 ** lo / bytes_per_error
    return 20 * log10(_q_inverse(target / 4) / _q_inverse(symbol_errors / 4))


@dataclass(frozen=True)
class Entry:
    bits: int = 0
    gain: int = 0

    def __post_init__(self):
        if not isinstance(self.bits, int) or not 0 <= self.bits <= 15:
            raise ValueError("bit count must fit four bits")
        if not isinstance(self.gain, int) or not 0 <= self.gain <= 4095:
            raise ValueError("gain must fit twelve bits")


def tone_count(sender, annex):
    if annex not in ("A", "B", "C"):
        raise ValueError("unknown G.992.1 annex")
    return 63 if annex == "B" and sender == "c" else TONES[sender]


def encode(sender, entries, *, annex="A"):
    """Pack ascending bins 1..N; first transmitted bits are b1's low bits."""
    rows = tuple(entries)
    if len(rows) != tone_count(sender, annex):
        raise ValueError(f"wrong number of entries for Annex {annex}")
    return b"".join((row.bits | row.gain << 4).to_bytes(2, "little") for row in rows)


def decode(sender, payload, *, annex="A"):
    if len(payload) != 2 * tone_count(sender, annex):
        raise ValueError(f"wrong Annex {annex} B&G payload length")
    words = (int.from_bytes(payload[i:i + 2], "little") for i in range(0, len(payload), 2))
    return tuple(Entry(word & 15, word >> 4) for word in words)


def tone_bits(snr, margin_db=6.0, gap_db=9.8, max_bits=15, min_bits=2):
    """Bits one tone carries at the given margin; never between 0 and min_bits."""
    if snr is None:
        return 0
    if not isfinite(snr):
        raise ValueError("non-finite SNR")
    exponent = (snr - gap_db - margin_db) / 10
    # Clipping here keeps the exponent safe even with bad lab inputs.
    bits = min(max_bits, floor(log2(1 + 10 ** min(6.0, exponent))))
    return bits if bits >= min_bits else 0


def allocate(sender, snr_db, *, margin_db=6.0, gap_db=9.8,
             max_bits=15, masked=(), pilots=None, min_bits=2, annex="A"):
    """Simple fixed-power lab policy, not a standard-mandated loading algorithm.

    snr_db is indexed by physical bin. None means unmeasured. Explicit pilot
    gains are Q3.9 codes. Active data tones retain MEDLEY amplitude.
    G.992.1 constellations carry no single-bit tones (7.9.1), so a tone
    below min_bits carries none. FEC and a total power budget are not
    modelled.
    """
    top = tone_count(sender, annex)
    masked = frozenset(masked)
    pilots = dict(pilots or {})
    if not isinstance(max_bits, int) or not 0 <= max_bits <= 15:
        raise ValueError("invalid negotiated bit ceiling")
    if not isfinite(margin_db) or margin_db < 0 or not isfinite(gap_db) or gap_db < 0:
        raise ValueError("invalid SNR margin or gap")
    if not all(isinstance(k, int) and 1 <= k <= top for k in masked.union(pilots)):
        raise ValueError("mask or pilot outside this table")
    if masked.intersection(pilots):
        raise ValueError("pilot cannot also be masked")
    result = []
    for bin_id in range(1, top + 1):
        if bin_id in pilots:
            result.append(Entry(0, pilots[bin_id]))
            continue
        snr = snr_db.get(bin_id)
        if bin_id in masked or snr is None:
            result.append(Entry())
            continue
        bits = tone_bits(snr, margin_db, gap_db, max_bits, min_bits)
        result.append(Entry(bits, UNITY if bits else 0))
    return tuple(result)


def loading(snr_db, trellis=False, **options):
    """(sum of b_i, loaded tones, data bits) the measured SNR supports."""
    bits = [tone_bits(snr, **options) for snr in snr_db.values()]
    total, loaded = sum(bits), sum(1 for b in bits if b)
    return total, loaded, total - (trellis_overhead(loaded) if trellis else 0)


def capacity(snr_db, trellis=False, **options):
    """Total coded bits per DMT symbol (sum of b_i) the measured SNR supports."""
    return loading(snr_db, trellis, **options)[0]


def data_capacity(snr_db, trellis=False, **options):
    """Data bits per DMT symbol: capacity less any trellis overhead."""
    return max(0, loading(snr_db, trellis, **options)[2])


def margin_for(snr_db, target_bits, *, step_db=0.5, ceiling_db=31.0, trellis=False,
               **options):
    """Largest margin, in step_db steps, that still supports target_bits of data."""
    margin = None
    m = 0.0
    while m <= ceiling_db and data_capacity(snr_db, trellis, margin_db=m,
                                            **options) >= target_bits:
        margin, m = m, m + step_db
    return margin


def fit(sender, snr_db, target_bits, *, margin_db=6.0, gap_db=GAP_DB, max_bits=15,
        masked=(), pilots=None, keep=(), trellis=False, annex="A"):
    """Bits and gains carrying exactly target_bits of data at margin_db or more.

    Start from the full allocation and remove bits from the tone with the
    least SNR to spare. With trellis coding the table also carries
    ceil(ncloaded / 2) + 4 coded bits (10.9.2.8). Tones in `keep` that end
    up unloaded hold unity gain so bits can be added later (10.8.13); all
    others are zeroed. Raises ValueError when the SNR cannot carry
    target_bits.
    """
    rows = list(allocate(sender, snr_db, margin_db=margin_db, gap_db=gap_db,
                         max_bits=max_bits, masked=masked, pilots=pilots, annex=annex))
    return trim(rows, snr_db, target_bits, gap_db, margin_db, trellis, pilots, keep)


def trim(rows, snr_db, target_bits, gap_db, margin_db, trellis, pilots, keep):
    """Reduce an initial allocation to the negotiated payload size."""
    pilots = dict(pilots or {})
    bits = {k: rows[k - 1].bits for k in range(1, len(rows) + 1) if k not in pilots}

    def surplus():
        loaded = sum(1 for b in bits.values() if b)
        return sum(bits.values()) - target_bits - (trellis_overhead(loaded) if trellis else 0)

    excess = surplus()
    if excess < 0:
        raise ValueError(f"SNR supports {sum(bits.values())} bits, not {target_bits}")

    def spare(k):
        b = bits[k]
        return snr_db[k] - gap_db - margin_db - 10 * log10(2 ** b - 1)

    while excess:
        # Remove one bit, except from a 2-bit tone, which drops to zero.
        candidates = [k for k, b in bits.items() if b > 2 or (b == 2 and excess >= 2)]
        if not candidates and trellis and sum(1 for b in bits.values() if b) % 2:
            # Dropping a tone from an odd count also saves an overhead bit.
            candidates = [k for k, b in bits.items() if b == 2]
        if not candidates:
            raise ValueError(f"cannot load exactly {target_bits} bits")
        k = min(candidates, key=spare)
        bits[k] -= 1 if bits[k] > 2 else 2
        excess = surplus()
        if excess < 0:
            raise ValueError(f"cannot load exactly {target_bits} bits")
    keep = frozenset(keep)
    for k, b in bits.items():
        rows[k - 1] = Entry(b, UNITY if b or k in keep else 0)
    return tuple(rows)


FINE_GAIN_DB = (-14.5, 2.5)   # 7.10, 8.10: gi is 0 or about 0.19 to 1.33.
LOADED_POWER_DB = 0.7         # A.1.2.3, A.2.4.3 a): loaded tones' aggregate over nominal.


def fine_gain_loading(snr_db, *, margin_db=6.0, gap_db=GAP_DB, max_bits=15, min_bits=2,
                      budget=None):
    """{tone: (bits, gain dB)} using the fine gains a B&G table may carry.

    `allocate` holds every tone at the MEDLEY level and rounds its bits
    down. A transmitter may instead move power between tones (Annex A:
    "finely adjust ... in order to equalize expected error rates"), within
    gi of -14.5 to +2.5 dB per loaded tone, loaded tones' aggregate at most
    0.7 dB over nominal, and the band's aggregate at most `budget` tones at
    nominal (default: every tone in snr_db, which upstream is the 12.5 dBm
    of A.2.4.3). Bits go one at a time to the tone that needs the least
    added power for its next bit (Levin-Campello), so each tone lands as
    near a bit threshold as the budget allows. A tone needing less than
    -14.5 dB still transmits at -14.5 dB.
    """
    lo, hi = (10 ** (g / 10) for g in FINE_GAIN_DB)
    budget = len(snr_db) if budget is None else budget
    scale = {k: 10 ** ((gap_db + margin_db - s) / 10) for k, s in snr_db.items()
             if s is not None and isfinite(s)}
    bits = dict.fromkeys(scale, 0)

    def power(k, b):
        return 0.0 if b == 0 else max(lo, (2 ** b - 1) * scale[k])

    def push(k):
        b = bits[k]
        nb = min_bits if b == 0 else b + 1
        if nb <= max_bits and (2 ** nb - 1) * scale[k] <= hi:
            cost = power(k, nb) - power(k, b)
            heapq.heappush(heap, (cost / (nb - b), k, nb, cost))

    heap = []
    for k in bits:
        push(k)
    used = loaded = 0
    while heap:
        # A tone's next bit never costs less than its last, so a step that
        # does not fit retires the tone.
        _, k, nb, cost = heapq.heappop(heap)
        n = loaded + (bits[k] == 0)
        if used + cost > min(budget, n * 10 ** (LOADED_POWER_DB / 10)) + 1e-12:
            continue
        loaded, used, bits[k] = n, used + cost, nb
        push(k)
    return {k: (b, 10 * log10(power(k, b)) if b else None) for k, b in bits.items()}


def fine_gain_capacity(snr_db, trellis=False, **options):
    """Data bits per symbol `fine_gain_loading` carries, less trellis overhead."""
    table = fine_gain_loading(snr_db, **options)
    total = sum(b for b, _ in table.values())
    loaded = sum(1 for b, _ in table.values() if b)
    return max(0, total - (trellis_overhead(loaded) if trellis else 0))


def fine_gain_margin(snr_db, target_bits, *, step_db=0.1, ceiling_db=31.0, trellis=False,
                     **options):
    """Largest margin, to step_db, at which fine gains carry target_bits
    (capacity never rises with margin, so bisect)."""
    def fits(m):
        return fine_gain_capacity(snr_db, trellis, margin_db=m, **options) >= target_bits
    if not fits(0.0):
        return None
    lo, hi = 0, int(round(ceiling_db / step_db))
    if fits(hi * step_db):
        return round(hi * step_db, 6)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        lo, hi = (mid, hi) if fits(mid * step_db) else (lo, mid)
    return round(lo * step_db, 6)


if __name__ == "__main__":
    snr = {40: 35, 41: 28, 42: 11, 43: 25}
    table = allocate("r", snr, masked={43}, pilots={64: UNITY})
    for k in (*snr, 64):
        row = table[k - 1]
        print(f"tone {k:3d}: {row.bits:2d} bits, amplitude gain {row.gain / UNITY:.3f}")
    print(f"R-B&G payload: {len(encode('r', table))} bytes")
