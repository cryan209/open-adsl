"""G.993.2 on-line reconfiguration: bit swapping (OLR Type 1).

Clause 11.2.3.3 carries the OLR commands and responses over the eoc as
high-priority messages (Table 11-2: command type 0000 0001):

    Request Type 1   01 04 Nf(2) {4-octet subcarrier field} x Nf  SC
    Defer Type 1     01 81 reason
    IACK             01 8B SC

where each subcarrier field is [0000 iiii iiii iiii gggg gggg gggg bbbb]
(Table 11-7) and the reason is 01 (busy) or 02 (invalid parameters,
Table 11-8). The responder acknowledges a request with a Syncflag, a sync
symbol whose sync frame is inverted (10.5.3); both VTUs then use the new
bits and gains from the tenth symbol of the next DMT superframe, symbol
count 9 (13.3).

Bit swapping changes only bi and gi: the data rate L of every latency
path stays the same (13.1). The bench sends single-segment requests
(Nf <= 128); segmented requests and IACK are decoded but not sent.
"""
import math

import bitloading
import trellis

OLR = 0x01                      # Table 11-2: the OLR command type.
REQUEST_TYPE1 = 0x04            # Table 11-6.
DEFER_TYPE1 = 0x81              # Table 11-7.
IACK = 0x8B
BUSY, INVALID = 0x01, 0x02      # Table 11-8 reason codes.
LAST_SEGMENT = 0xC0             # SC: last segment (11), serial number 0.
MAX_TONES = 128                 # Nf of one Request Type 1.
SWITCH_SYMBOL = 9               # 13.3: symbol count of the change in the next superframe.
TIMEOUT_S = 0.4                 # Table 11-1: high priority time-out.
GAIN_RANGE = (round(bitloading.UNITY * 10 ** (-14.5 / 20)),     # 13.2.1: gi from -14.5 dB
              round(bitloading.UNITY * 10 ** (2.5 / 20)))       # to +2.5 dB.


def request_type1(changes, sc=LAST_SEGMENT):
    """Request Type 1 for `changes`, (subcarrier, gain, bits) each."""
    changes = list(changes)
    if not 1 <= len(changes) <= MAX_TONES:
        raise ValueError(f"a Request Type 1 segment carries 1 to {MAX_TONES} subcarriers")
    out = bytearray([OLR, REQUEST_TYPE1]) + len(changes).to_bytes(2, "big")
    for k, g, b in changes:
        if not 0 <= k < 1 << 12 or not 0 <= g < 1 << 12 or not 0 <= b <= 15:
            raise ValueError(f"subcarrier field ({k}, {g}, {b}) does not fit")
        out += (k << 16 | g << 4 | b).to_bytes(4, "big")
    out.append(sc)
    return bytes(out)


def defer_type1(reason):
    return bytes([OLR, DEFER_TYPE1, reason])


def iack(sc):
    return bytes([OLR, IACK, sc])


def parse(message):
    """("request1", changes, sc), ("defer1", reason), ("iack", sc), or None
    for anything that is not a well-formed OLR message."""
    m = bytes(message)
    if len(m) < 3 or m[0] != OLR:
        return None
    if m[1] == REQUEST_TYPE1 and len(m) >= 5:
        nf = int.from_bytes(m[2:4], "big")
        if len(m) != 5 + 4 * nf:
            return None
        fields = [int.from_bytes(m[4 + 4 * i:8 + 4 * i], "big") for i in range(nf)]
        if any(f >> 28 for f in fields):
            return None
        return "request1", [(f >> 16, (f >> 4) & 0xFFF, f & 0xF) for f in fields], m[-1]
    if len(m) != 3:
        return None
    if m[1] == DEFER_TYPE1:
        return "defer1", m[2]
    if m[1] == IACK:
        return "iack", m[2]
    return None


def data_bits(table, order, coded):
    """L for a bits table: what a bit swap must keep."""
    bits = {k: e.bits for k, e in enumerate(table, 1)}
    if coded:
        return trellis.data_bits(bits, trellis.G993Order(order))
    return sum(bits.values())


def apply(table, changes, tones, pilots, order, coded):
    """The table after a Request Type 1, or None if the request is not a
    valid bit swap: a subcarrier outside the MEDLEY set or a pilot carrying
    bits, 1-bit loading (not modelled), a gain outside -14.5..+2.5 dB on a
    loaded subcarrier, a changed L, or too few loaded subcarriers to trellis
    code."""
    tones, pilots = set(tones), set(pilots)
    rows = list(table)
    for k, g, b in changes:
        if k not in tones or b == 1 or (b and (k in pilots or not
                                               GAIN_RANGE[0] <= g <= GAIN_RANGE[1])):
            return None
        rows[k - 1] = bitloading.Entry(b, g)
    new = tuple(rows)
    try:
        if data_bits(new, order, coded) != data_bits(table, order, coded):
            return None
    except ValueError:
        return None
    return new


def gap_db(coded):
    return bitloading.GAP_DB - (bitloading.TRELLIS_GAIN_DB if coded else 0.0)


def margin(snr, bits, coded):
    """SNR margin of a subcarrier loaded with `bits` (infinite for none)."""
    if not bits:
        return math.inf
    return snr - gap_db(coded) - 10 * math.log10(2 ** bits - 1)


def plan(table, order, snr_db, tones, target_db, coded, *, trigger_db=3.0, accept_db=1.5,
         budget=64):
    """A bit swap for measured SNRs, as (subcarrier, gain, bits) changes, or
    None when every loaded subcarrier is within `trigger_db` of the target
    margin or no swap fits.

    Subcarriers below the trigger, worst first, give up bits towards what
    they carry at the target margin, at most `budget` bits per request (one
    request carries at most 128 subcarriers; later requests take the rest).
    The bits move, one at a time, to the subcarriers with the most margin
    left after taking one more (2 for an unloaded one), never below
    `target_db - accept_db`, until L is what it was. No subcarrier below the
    trigger takes bits. When too few subcarriers can take bits, the budget
    halves until a swap fits."""
    tones = [k for k in tones if k in snr_db]
    floor = target_db - trigger_db
    bad = [k for k in tones if margin(snr_db[k], table[k - 1].bits, coded) < floor]
    if not bad:
        return None
    bad.sort(key=lambda k: (margin(snr_db[k], table[k - 1].bits, coded), k))
    while budget >= 1:
        changes = _swap(table, order, snr_db, tones, set(bad), bad, target_db - accept_db,
                        target_db, coded, budget)
        if changes:
            return changes
        budget //= 2
    return None


def _swap(table, order, snr_db, tones, avoid, worst, accept, target_db, coded, budget):
    old = {k: table[k - 1].bits for k in tones}
    rows = list(table)

    def set_bits(k, b):
        rows[k - 1] = bitloading.Entry(b, rows[k - 1].gain)

    freed = 0
    for k in worst:
        aim = min(old[k], bitloading.tone_bits(snr_db[k], target_db, gap_db(coded)))
        b = max(aim, old[k] - (budget - freed))
        if b == 1:
            b = 0 if aim == 0 and freed + old[k] <= budget else 2
        if b < old[k]:
            set_bits(k, b)
            freed += old[k] - b
        if freed >= budget:
            break
    if not freed:
        return None
    want = data_bits(table, order, coded)
    for _ in range(4 * len(tones)):
        short = want - data_bits(tuple(rows), order, coded)
        if short == 0:
            break
        if short > 0:
            best = None
            for k in tones:
                b = rows[k - 1].bits
                if k in avoid or b >= 15:
                    continue
                m = margin(snr_db[k], b + 1 if b else 2, coded)
                if m >= accept and (best is None or m > best[0]):
                    best = (m, k)
            if best is None:
                return None
            k = best[1]
            set_bits(k, rows[k - 1].bits + 1 if rows[k - 1].bits else 2)
        else:
            k = min((k for k in tones if rows[k - 1].bits >= 3 and k not in avoid),
                    key=lambda k: (margin(snr_db[k], rows[k - 1].bits, coded), k), default=None)
            if k is None:
                return None
            set_bits(k, rows[k - 1].bits - 1)
    else:
        return None
    changes = [(k, rows[k - 1].gain, rows[k - 1].bits) for k in sorted(tones)
               if rows[k - 1].bits != old[k]]
    if not changes or len(changes) > MAX_TONES:
        return None
    return changes
