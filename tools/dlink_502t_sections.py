"""Print the DSL-502T TIDSL section inventory as CSV, without executing firmware."""

import argparse
import csv
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from struct import Struct
import sys

HEADER = Struct('<6sHI')
ENTRY = Struct('<4I')
ZERO_FILL = 0xffffffff


def descriptors(data):
    if len(data) < HEADER.size:
        raise ValueError('truncated header')
    magic, count, length = HEADER.unpack_from(data)
    start = HEADER.size + count * ENTRY.size
    if magic != b'TIDSL\x01' or length != len(data) or not count or start > length:
        raise ValueError('invalid TIDSL v1 header or length')
    for index, (address, size, offset, page) in enumerate(
            ENTRY.iter_unpack(data[HEADER.size:start])):
        if offset != ZERO_FILL and (offset < start or offset + size > length):
            raise ValueError(f'section {index} outside image payload')
        yield address, size, offset, page


def sections(data):
    for index, (address, size, offset, page) in enumerate(descriptors(data)):
        kind = 'resident' if address >> 24 in (0, 0x80) else 'profile'
        if page:
            kind = 'overlay'
        digest = 'zero-fill' if offset == ZERO_FILL else sha256(data[offset:offset + size]).hexdigest()
        yield index, kind, page, f'0x{address:08x}', size, f'0x{offset:08x}', digest


def profiles(data):
    """Decode the common tail of the three observed CO profile layouts."""
    strides = {8800: 440, 10396: 452, 12300: 492}
    for address, size, offset, page in descriptors(data):
        if page or address not in (0x16040000, 0x147f2e00):
            continue
        if size not in strides or offset == ZERO_FILL:
            raise ValueError('unknown CO profile layout')
        stride = strides[size]
        for index in range(size // stride):
            start = offset + index * stride
            record = data[start:start + stride]
            vendor = int.from_bytes(record[-4:], 'little')
            if vendor != (1 << index) >> 1:
                raise ValueError(f'unexpected CO profile ID at index {index}')
            bins = Struct('<7h').unpack_from(record, stride - 28)
            yield index, hex(start), stride, f'0x{vendor:08x}', *bins
        return
    raise ValueError('no known CO profile section')


def interface(data):
    """Follow TI's shared-interface pointers using only file-backed resident bytes."""
    rows = list(descriptors(data))

    def read(addr, size):
        for base, length, offset, page in rows:
            if page or base >> 24 not in (0, 0x80) or offset == ZERO_FILL:
                continue
            if base <= addr and addr + size <= base + length:
                start = offset + addr - base
                return data[start:start + size]
        raise ValueError(f'no resident data at {addr:#x} for {size} bytes')

    def word(addr):
        return int.from_bytes(read(addr, 4), 'little')

    def version(addr):
        return '.'.join(f'{n:02d}' for n in read(addr, 4))

    # DEV_HOST_dspOamSharedInterface, dev_host_interface.h (Sangam HAL).
    root = word(0x80000000)
    dsp = word(root + 4)
    desired = read(word(root + 0x10), 4)
    control = word(root + 0x28)
    timestamp = datetime.fromtimestamp(word(dsp), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    info = (hex(root), version(dsp + 4), timestamp, version(word(root)),
            read(dsp + 8, 1)[0], desired.hex(), hex(control))
    for source, size, _, page in sorted(rows, key=lambda row: row[3]):
        if not page:
            continue
        # Three status words, then an array of pointers including slot zero.
        record = word(control + 12 + 4 * page)
        host, words, dest = Struct('<III').unpack(read(record, 12))
        if host != source or words * 4 < size:
            raise ValueError(f'page {page} inconsistent with TIDSL descriptor')
        yield (*info, page, hex(record), hex(host), size, words, hex(dest), hex(dest + 4 * words))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interface', action='store_true', help='report DSP versions and overlay transfer windows')
    mode.add_argument('--profiles', action='store_true', help='report CO profile IDs and training bins')
    parser.add_argument('images', nargs='+', type=Path, help='extracted TIDSL files in display order')
    args = parser.parse_args()
    out = csv.writer(sys.stdout, lineterminator='\n')
    if args.profiles:
        report = profiles
        out.writerow(['image', 'index', 'file_offset', 'record_bytes', 'profile_vendor_id',
                      'full_reverb_first', 'full_reverb_last', 'reverb_first', 'reverb_last',
                      'medley_first', 'medley_last', 'medley_optional_last'])
    elif args.interface:
        report = interface
        out.writerow(['image', 'root', 'dsp_version', 'timestamp_utc', 'interface_version',
                      'net_service', 'desired_raw', 'control', 'page', 'record', 'host',
                      'file_bytes', 'transfer_words', 'dsp_start', 'dsp_end_exclusive'])
    else:
        report = sections
        out.writerow(['image', 'index', 'kind', 'page', 'address', 'bytes', 'file_offset', 'section_sha256'])
    for path in args.images:
        try:
            for row in report(path.read_bytes()):
                out.writerow([path.stem, *row])
        except (OSError, ValueError) as exc:
            parser.error(f'{path}: {exc}')


if __name__ == '__main__':
    main()
