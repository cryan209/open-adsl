"""Legacy ADSL interworking: G.994.1 Appendix III timing and M1122 R-MSG1.

This is not a T1.413 transceiver. The legacy request is supplied externally;
tone 8 is a selectable lab hypothesis, not a verified ANSI waveform.
"""
import argparse
import math

import dmt
import gdmt_messages as msg
import ghs

CYCLE = (('R-TONES-REQ', 2000), ('silence', 100), ('R-ACK-REQ', 2000), ('silence', 100))
LEGACY_C = ('C-ACT1', 'C-ACT2', 'C-ACT3', 'C-ACT4', 'C-TONE')
FS_MS = ghs.FS//1000


def remote(sample):
    """Return request name and sample index within its uninterrupted segment."""
    if sample < 0:
        raise ValueError('negative sample')
    i = sample % (4200*FS_MS)
    for name, ms in CYCLE:
        if i < ms*FS_MS:
            return name, i
        i -= ms*FS_MS


def waveform(start, count, legacy):
    """Emit arbitrary spans of the repeating remote schedule at 1.104 MS/s."""
    a43 = ghs.table('r')
    for pos in range(start, start+count):
        name, i = remote(pos)
        if name == 'R-TONES-REQ':
            yield a43[i % 256]*(-1 if i//ghs.REVERSAL % 2 else 1)
        elif name == 'R-ACK-REQ':
            yield legacy(i)
        else:
            yield 0.


def tone8(i):
    return math.cos(math.tau*8*(i % 256)/256)


def monitor(samples):
    """Aligned remote-request probe; don't classify arbitrary energy as ANSI."""
    if ghs.inspect_startup('r', samples)['present']:
        return 'R-TONES-REQ'
    for i in range(0, len(samples)-255, 256):
        bins = dmt.float_fft(samples[i:i+256])
        power = abs(bins[8])**2
        if power < 1 or power < .90*sum(abs(z)**2 for z in bins[:129]):
            return None
    return 'tone-8 candidate'


def handoff(side, signal):
    """Branch on a confirmed signal event, not the scheduler or a single tone."""
    if side not in ('r', 'c'):
        raise ValueError('expected r or c')
    if signal in (LEGACY_C if side == 'r' else ('R-ACK-REQ',)):
        return 'T1.413'
    if signal == ('C-TONES' if side == 'r' else 'R-TONES-REQ'):
        return 'G.994.1'
    return None


# Nokia M1122 builder at 0x2ddb4, not a universal T1.413 field dictionary.
# The ITU branch leaves m18..47 zero; the other branch writes m18..35.
def r_msg1(common, *, itu, field18=0, field23=0, vendor=0x22):
    if not 0 <= common < 1 << 18:
        raise ValueError('expected low eighteen bits')
    if itu:
        if field18 or field23 or vendor != 0x22:
            raise ValueError('no legacy fields in ITU layout')
        word = common | 1 << 15
    else:
        if not (0 <= field18 < 32 and 0 <= field23 < 32 and 0 <= vendor < 256):
            raise ValueError('invalid legacy field width')
        word = common | field18 << 18 | field23 << 23 | vendor << 28
    return word.to_bytes(6, 'little')


def parse(data, *, itu):
    if len(data) != 6:
        raise msg.MessageError('R-MSG1 must be six octets')
    word = int.from_bytes(data, 'little')
    if itu:
        if word >> 18:
            raise msg.MessageError('nonzero G.dmt m18..47')
        return msg.R_MSG1.decode(msg.bytes_to_bits(data), 'R-MSG1')
    if word >> 36:
        raise msg.MessageError('not the supported M1122 layout')
    return dict(common=word & 0x3ffff, field18=(word >> 18) & 31,
                field23=(word >> 23) & 31, vendor=word >> 28)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tone8', action='store_true', help='try a synthetic legacy request on bin 8')
    args = parser.parse_args()
    start = 0
    for name, ms in CYCLE:
        text = 'external waveform required'
        if name != 'R-ACK-REQ' or args.tone8:
            samples = list(waveform(start*FS_MS, 32*FS_MS, tone8))
            text = monitor(samples) or 'no request'
        print(f'{start:4}..{start+ms:4} ms {name}: {text}')
        start += ms
    for itu in (False, True):
        raw = r_msg1(0x2f60e, itu=itu)
        print('ITU' if itu else 'legacy', raw.hex(' '), parse(raw, itu=itu))
