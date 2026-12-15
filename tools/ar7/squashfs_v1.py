"""Read an AR7 router's little-endian SquashFS 1.0, without mounting it."""
from argparse import ArgumentParser
from hashlib import sha256
import lzma
from pathlib import Path
import struct

HEADER_SIZE = 51
METADATA_SIZE = 8192
MAX_FILE_SIZE = 16 << 20

def _bounded(data, offset, length):
    if offset < 0 or length < 0 or offset+length > len(data):
        raise ValueError('truncated SquashFS structure')
    return data[offset:offset+length]

def _uint(data, offset, length):
    return int.from_bytes(_bounded(data, offset, length), 'little')

def _lzma_block(data, length):
    props = _uint(data, 0, 1)
    dictionary = _uint(data, 1, 4)
    lc, lp, pb = props % 9, (props // 9) % 5, props // 45
    if lc + lp > 4 or pb > 4 or not 4096 <= dictionary <= 1 << 24:
        raise ValueError(f'invalid LZMA properties {data[:12].hex()} (output {length})')
    filters = [dict(id=lzma.FILTER_LZMA1, dict_size=dictionary, lc=lc, lp=lp, pb=pb)]
    dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=filters)
    result = dec.decompress(data[5:], max_length=length)
    # These vendor blocks are size-delimited; an EOS marker is not required.
    if len(result) != length:
        raise ValueError('short LZMA output')
    return result

class SquashV1:
    def __init__(self, data, offset):
        self.data = _bounded(data, offset, len(data)-offset)
        if (self.data[:4], self.data[28:32]) != (b'hsqs', b'\x01\x00\x00\x00'):
            raise ValueError('expected little-endian SquashFS 1.0')
        end, uid_start, gid_start, self.inodes, self.dirs = struct.unpack(
            '<5I', _bounded(self.data, 8, 20))
        self.block_size = _uint(self.data, 32, 2)
        self.flags = _uint(self.data, 36, 1)
        self.root = _uint(self.data, 43, 8)
        if (not HEADER_SIZE <= self.inodes < self.dirs < uid_start
                <= (gid_start or end) <= end <= len(self.data)
                or not 4096 <= self.block_size <= 32768
                or self.block_size & (self.block_size - 1)):
            raise ValueError('invalid SquashFS superblock')
        self.data = self.data[:end]
        self.inode_data, self.inode_offsets = self._metadata(self.inodes, self.dirs)
        self.dir_data, self.dir_offsets = self._metadata(self.dirs, uid_start)

    def _metadata(self, start, end):
        pos = start
        offsets = {}
        content = bytearray()
        while pos < end:
            offsets[pos-start] = len(content)
            value = _uint(self.data, pos, 2)
            pos += 3 if self.flags & 4 else 2
            size = value & 0x7fff
            if not size or pos + size > end or len(content) > MAX_FILE_SIZE:
                raise ValueError('invalid metadata block size')
            raw = _bounded(self.data, pos, size)
            if value & 0x8000:
                if len(raw) > METADATA_SIZE:
                    raise ValueError('oversize raw metadata')
                content.extend(raw)
            else:
                unpacked = _uint(raw, 0, 4)
                if not 0 < unpacked <= METADATA_SIZE:
                    raise ValueError('invalid metadata expansion size')
                content.extend(_lzma_block(raw[4:], unpacked))
            pos += size
        return bytes(content), offsets

    def _inode(self, key):
        start = self.inode_offsets.get(key >> 16)
        if start is None:
            raise ValueError('unmapped inode')
        pos = start + (key & 0xffff)
        kind = _uint(self.inode_data, pos, 1) & 15
        # Format can encode multiple UID sets via type increments of five.
        return ((kind-1)%5+1 if kind else 0), pos

    def _entries(self, key):
        kind, pos = self._inode(key)
        if kind != 1:
            raise ValueError('not a directory')
        info = _uint(self.inode_data, pos+3, 4)
        length = info & 0x7ffff
        if not length:
            return {}
        block = _uint(self.inode_data, pos+11, 3)
        if block not in self.dir_offsets:
            raise ValueError('unmapped directory')
        src = _bounded(self.dir_data, self.dir_offsets[block]+(info>>19), length)
        pos, out = 0, {}
        while pos < len(src):
            count = _uint(src, pos, 1)+1
            block = _uint(src, pos+1, 3)
            pos += 4
            for _ in range(count):
                entry = _uint(src, pos, 2)
                n = _uint(src, pos+2, 1)+1
                pos += 3
                name = _bounded(src, pos, n)
                if name in (b'.', b'..') or b'/' in name or b'\0' in name or name in out:
                    raise ValueError('invalid directory entry')
                out[name] = (block<<16)|(entry&0x1fff)
                pos += n
        return out

    def read_file(self, path):
        keys = path.strip('/').encode().split(b'/')
        if any(key in (b'', b'.', b'..') for key in keys):
            raise ValueError('invalid member path')
        key = self.root
        for part in keys:
            entries = self._entries(key)
            if part not in entries:
                raise ValueError(f'file not found: {path}')
            key = entries[part]
        kind, pos = self._inode(key)
        if kind != 2:
            raise ValueError('only regular files are supported')
        start = _uint(self.inode_data, pos+7, 4)
        size = _uint(self.inode_data, pos+11, 4)
        if size > MAX_FILE_SIZE:
            raise ValueError('oversize SquashFS file')
        count = (size+self.block_size-1)//self.block_size
        out = bytearray()
        for i in range(count):
            value = _uint(self.inode_data, pos+15+2*i, 2)
            stored = (value & 0x7fff) or 32768
            if start < HEADER_SIZE or start + stored > self.inodes:
                raise ValueError('file block points outside data area')
            raw = _bounded(self.data, start, stored)
            start += stored
            length = min(self.block_size, size-len(out))
            if value & 0x8000:
                expanded = raw
            else:
                if _uint(raw, 0, 4) != length:
                    raise ValueError('incorrect file expansion header')
                expanded = _lzma_block(raw[4:], length)
            if len(expanded) != length:
                raise ValueError('incorrect decompressed length')
            out.extend(expanded)
        return bytes(out)

def get_file(image, path='/lib/modules/ar0700xx.bin', offset=None):
    if offset is None:
        candidates = [
            i for i in range(0, len(image)-HEADER_SIZE+1, 4096)
            if image[i:i+4] == b'hsqs' and image[i+28:i+32] == b'\x01\0\0\0'
        ]
        if len(candidates) != 1:
            raise ValueError('expected one page-aligned SquashFS 1.0; supply offset')
        offset = candidates[0]
    return SquashV1(image, offset).read_file(path)

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('--member', default='/lib/modules/ar0700xx.bin')
    parser.add_argument('--offset', type=lambda s: int(s, 0))
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        data = get_file(args.image.read_bytes(), args.member, args.offset)
        if args.output:
            with args.output.open('xb') as fp:
                fp.write(data)
        print(f'{args.member}: {len(data)} bytes, SHA256 {sha256(data).hexdigest()}')
    except (ValueError, OSError, lzma.LZMAError) as exc:
        parser.error(str(exc))

if __name__ == '__main__':
    main()
