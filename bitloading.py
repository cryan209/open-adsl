"""G.992.1 Annex A B&G payloads and a simple offline SNR-gap allocator."""
from dataclasses import dataclass
from math import floor, isfinite, log2

# Indexed by transmitter of the message, not direction of the payload data.
TONES = {"c": 31, "r": 255}
UNITY = 512  # Unsigned Q3.9 amplitude gain relative to MEDLEY.


@dataclass(frozen=True)
class Entry:
    bits: int = 0
    gain: int = 0

    def __post_init__(self):
        if not isinstance(self.bits, int) or not 0 <= self.bits <= 15:
            raise ValueError("bit count must fit four bits")
        if not isinstance(self.gain, int) or not 0 <= self.gain <= 4095:
            raise ValueError("gain must fit twelve bits")


def encode(sender, entries):
    """Pack ascending bins 1..N; first transmitted bits are b1's low bits."""
    rows = tuple(entries)
    if len(rows) != TONES[sender]:
        raise ValueError("wrong number of entries for Annex A")
    return b"".join((row.bits | row.gain << 4).to_bytes(2, "little") for row in rows)


def decode(sender, payload):
    if len(payload) != 2 * TONES[sender]:
        raise ValueError("wrong Annex A B&G payload length")
    words = (int.from_bytes(payload[i:i + 2], "little") for i in range(0, len(payload), 2))
    return tuple(Entry(word & 15, word >> 4) for word in words)


def allocate(sender, snr_db, *, margin_db=6.0, gap_db=9.8,
             max_bits=15, masked=(), pilots=None):
    """Simple fixed-power lab policy, not a standard-mandated loading algorithm.

    snr_db is indexed by physical bin. None means unmeasured. Explicit pilot
    gains are Q3.9 codes. Active data tones retain MEDLEY amplitude.
    FEC, rate-option negotiation, and a total power budget are not modelled.
    """
    top = TONES[sender]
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
        if not isfinite(snr):
            raise ValueError("non-finite SNR")
        exponent = (snr - gap_db - margin_db) / 10
        # Clipping here keeps the exponent safe even with bad lab inputs.
        bits = min(max_bits, floor(log2(1 + 10 ** min(6.0, exponent))))
        result.append(Entry(bits, UNITY if bits else 0))
    return tuple(result)


if __name__ == "__main__":
    snr = {40: 35, 41: 28, 42: 11, 43: 25}
    table = allocate("r", snr, masked={43}, pilots={64: UNITY})
    for k in (*snr, 64):
        row = table[k - 1]
        print(f"tone {k:3d}: {row.bits:2d} bits, amplitude gain {row.gain / UNITY:.3f}")
    print(f"R-B&G payload: {len(encode('r', table))} bytes")
