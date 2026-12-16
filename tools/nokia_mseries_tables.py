"""Match named ITeX static data to Nokia M-series modem payloads, offline."""

import argparse
import bz2
import csv
from hashlib import sha256
from pathlib import Path
from struct import Struct, unpack_from
import sys

ITEX = 'e0d7bdf00a935cadbde876c80098e62c36fbf7c6b93b9fc75dc3faf4922d4921'
# Size and digest of each known ARM payload, not the outer ZIMG.
SLOTS = {
    'early_1': (249176, '2e89cf5f8092306a3f7c7b0b4eeab77921f37351491cd4fa0014e2dbdbab8a6b'),
    'late_1': (269084, '3c3bbdebef7335a79aa725ac1cda510711fc2ba42bfe83d21e187cf5f4469dbc'),
    'slot_2': (176090, 'a49e7612f27bbe8265480cd139215e4eaeaba58e98008fa71a87c7a3953396c1'),
}


def application(data):
    if len(data) < 0x100 or data[8:12] != b'ZIMG':
        raise ValueError('expected an M-series ZIMG application')
    offset, size, length = unpack_from('>3I', data, 0x88)
    if offset + size != len(data) or not 0 < length <= 8 * 1024 * 1024:
        raise ValueError('invalid ZIMG bounds')
    decoder = bz2.BZ2Decompressor()
    app = decoder.decompress(data[offset:], max_length=length + 1)
    if len(app) != length or not decoder.eof or decoder.unused_data:
        raise ValueError('invalid ZIMG stream')
    return app


def modem_images(data):
    app = application(data)
    # Two big-endian (address, size, repeated address) triples, separated by zero.
    entry = Struct('>7I')
    for name in ('early_1', 'late_1'):
        first_size = SLOTS[name][0]
        pos = app.find(first_size.to_bytes(4, 'big'), 4)
        while 4 <= pos <= len(app) - entry.size + 4:
            a, _, aa, zero, b, size2, bb = entry.unpack_from(app, pos - 4)
            if a == aa and b == bb and not zero and size2 == SLOTS['slot_2'][0]:
                images = {}
                for key, addr in ((name, a), ('slot_2', b)):
                    size, digest = SLOTS[key]
                    start = addr - 0x100
                    part = app[start:start + size]
                    if sha256(part).hexdigest() != digest:
                        raise ValueError(f'unrecognized {key} payload')
                    images[key] = part
                return images
            pos = app.find(first_size.to_bytes(4, 'big'), pos + 1)
    raise ValueError('no known modem descriptor')


def objects(data):
    # Read only the known ELF32 little-endian relocatable object's static symbols.
    if sha256(data).hexdigest() != ITEX:
        raise ValueError('expected itex1483-2.4.16.o from the NZDSL archive')
    base, = unpack_from('<I', data, 32)
    count, = unpack_from('<H', data, 48)
    header = Struct('<10I')
    sections = [header.unpack_from(data, base + i * header.size) for i in range(count)]
    symbols = next(s for s in sections if s[1] == 2)  # SHT_SYMTAB
    names = sections[symbols[6]][4]
    table = data[symbols[4]:symbols[4] + symbols[5]]
    for name, value, size, info, _, index in Struct('<IIIBBH').iter_unpack(table):
        if info & 15 != 1 or size < 16 or index >= count or sections[index][1] != 1:
            continue
        start = sections[index][4] + value
        blob = data[start:start + size]
        if len(set(blob)) >= 4:
            yield data[names + name:data.index(0, names + name)].decode('ascii'), blob


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('itex', type=Path)
    parser.add_argument('applications', type=Path, nargs='+')
    args = parser.parse_args()
    images = {}
    try:
        for path in args.applications:
            images.update(modem_images(path.read_bytes()))
        if images.keys() != SLOTS.keys():
            parser.error('include at least one 2210–2220 and one 2230 application')
        records = sorted(objects(args.itex.read_bytes()))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    out = csv.writer(sys.stdout, lineterminator='\n')
    out.writerow(['itex_symbol', 'bytes', *SLOTS])
    for name, blob in records:
        positions = [images[key].find(blob) for key in SLOTS]
        if max(positions) >= 0:
            out.writerow([name, len(blob), *(hex(i) if i >= 0 else '' for i in positions)])


if __name__ == '__main__':
    main()
