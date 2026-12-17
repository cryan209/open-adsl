"""G.998.4 §8.4 return words and a hard-decision extended Golay decoder."""
from functools import lru_cache
from itertools import combinations


def status(history, lookback):
    """Pack a report for the last physical DTU attempt (True means good).

    History starts at absolute count zero; prepend the 33 virtual successes
    of §8.4.1. A retransmission occupies a new count, not a new SID.
    """
    if not history or not 1 <= lookback <= 31:
        raise ValueError('need an attempt and a look-back of 1..31')
    recent = [True] * 33 + list(history[-33:])
    newest, previous = recent[-1], recent[-2]
    if previous:
        before = reversed(recent[:-2])
    else:
        before = iter(recent[-2-lookback:-2])
    run = 0
    for good in before:
        if not good or run == 31:
            break
        run += 1
    return (((len(history) - 1) & 31) | (not newest) << 5 |
            (not previous) << 6 | run << 7)


def consistent(previous, current):
    """Bench plausibility check using only two consecutive decoded reports.

    Nack[0] ages into Nack[1]. When both run fields count backwards,
    the previous penultimate good DTU joins the new run. In the other
    cases the look-back origin changes, so don't extrapolate the run.
    """
    if previous is None:
        return True
    if (current & 31) != ((previous + 1) & 31):
        return False
    if ((previous & 32) << 1) != (current & 64):
        return False
    if (previous | current) & 64:
        return True
    return current >> 7 == min(31, (previous >> 7) + 1)


def encode(message):
    """Systematic (24,12) code, bit 0 first, check bits in §8.4.2 order."""
    if not 0 <= message < 4096:
        raise ValueError('expected 12 RRC information bits')
    reg = int(f'{message:012b}'[::-1], 2) << 11
    for i in range(22, 10, -1):
        if reg & (1 << i):
            reg ^= 0xAE3 << (i - 11)
    word = message
    for j, dst in enumerate((16, 15, 20, 13, 23, 19, 14, 21, 22, 18, 17)):
        word |= ((reg >> j) & 1) << dst
    return word | ((bin(word).count('1') % 2) << 12)


def syndrome(word):
    return (word ^ encode(word & 0xfff)) >> 12


@lru_cache(maxsize=1)
def _errors():
    table = {}
    for weight in range(4):
        for positions in combinations(range(24), weight):
            mask = sum(1 << i for i in positions)
            table[syndrome(mask)] = mask
    return table


def decode(word):
    """Correct up to three flips; return None for a distance-four tie.

    More than four flips can produce an undetectable error or miscorrection.
    """
    if not 0 <= word < 1 << 24:
        raise ValueError('expected a 24-bit return word')
    mask = _errors().get(syndrome(word))
    return None if mask is None else (word ^ mask) & 0xfff
