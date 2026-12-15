"""Extract a D-Link Viking DSLC section from a local flash update, offline."""
import argparse
from hashlib import sha256
from pathlib import Path
from struct import unpack_from
import zlib

HEADER_SIZE = 44
PATCH_HEADER_SIZE = 528
MAX_SECTION = 4 << 20
DSLC_MARKER = bytes.fromhex('81c3e00880102000')  # SPARC retl; nop

def patch_sections(image):
    """Return {tag: (physical offset, physical byte length)}."""
    if len(image) < PATCH_HEADER_SIZE:
        raise ValueError('truncated TEPatch header')
    if image[512:516] != b'PCH1':
        raise ValueError('missing TEPatch PCH1 marker')
    sections={}
    logical=0
    pos=PATCH_HEADER_SIZE
    for table in range(0, 512, 16):
        tag,start,count,unit,reserved=unpack_from('>4sHHH6s',image,table)
        if tag == bytes(4):
            if any(image[table:512]):
                raise ValueError('invalid TEPatch table padding')
            break
        if any(reserved) or unit not in (512,528):
            raise ValueError('unsupported TEPatch section attributes')
        length=count*unit
        if not count or start != logical or pos+length > len(image) or tag in sections:
            raise ValueError('noncontiguous or invalid TEPatch sections')
        sections[tag]=(pos,length)
        logical+=count
        pos+=length
    if pos != len(image):
        raise ValueError('extra bytes after TEPatch sections')
    return sections

def inflate_at(image, offset, end):
    if offset+HEADER_SIZE>end:
        raise ValueError('truncated compressed section header')
    if any(image[offset+4:offset+36]):
        raise ValueError('unrecognized compressed section header')
    packed,unpacked=unpack_from('>II',image,offset+36)
    begin=offset+HEADER_SIZE
    if not 0<packed<=MAX_SECTION or not 0<unpacked<=MAX_SECTION or begin+packed>end:
        raise ValueError('invalid compressed section size')
    stream=zlib.decompressobj()
    try:
        payload=stream.decompress(image[begin:begin+packed],unpacked+1)
    except zlib.error as err:
        raise ValueError('compressed section failed zlib validation') from err
    if len(payload)!=unpacked or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise ValueError('compressed section lengths do not match zlib stream')
    return payload,packed

def is_dslc(payload):
    """Fingerprint observed DSLC layout, not a standalone DSP ISA assertion."""
    for words in (68, 69):
        marker = words * 4
        if payload[marker:marker + len(DSLC_MARKER)] != DSLC_MARKER:
            continue
        table = unpack_from(f'>{words}I', payload)
        if sum(bool(word) for word in table) <= 60:
            continue
        # The 504G Xtra layout adds one slot and has one observed odd
        # value at slot 34. Treat it as a fingerprint, not an instruction.
        if all(word == 0 or
               (0x207a0000 <= word < 0x20800000 and
                (not word & 1 or (words == 69 and i == 34 and word == 0x207b185d)))
               for i, word in enumerate(table)):
            return True
    return False

def extract(image):
    if image[:4] in (b'LOAD',b'FACT'):
        sections=patch_sections(image)
        if b'DSLC' not in sections:
            raise ValueError('TEPatch has no DSLC section')
        off,size=sections[b'DSLC']
        result,packed=inflate_at(image,off,off+size)
        if not is_dslc(result):
            raise ValueError('unknown DSLC layout')
        return off,packed,result

    # TEImage has no leading patch section table. Find its one known DSLC block
    # by page-aligned header, valid DEFLATE stream and post-inflate fingerprint.
    found=[]
    for off in range(0,len(image)-HEADER_SIZE+1,528):
        if image[off+4:off+36] != bytes(32):
            continue
        try:
            result,packed=inflate_at(image,off,len(image))
        except ValueError:
            continue
        if is_dslc(result):
            found.append((off,packed,result))
    if len(found)!=1:
        raise ValueError(f'expected one known DSLC block, found {len(found)}')
    return found[0]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image',type=Path,help='Local TEPatch.bin or TEImage.bin')
    parser.add_argument('--output',type=Path,help='Optional new file for extracted bytes')
    args=parser.parse_args()
    try:
        offset,packed,payload=extract(args.image.read_bytes())
        print(f'DSLC offset=0x{offset:x} packed={packed} bytes={len(payload)}')
        print(f'DSLC SHA256 {sha256(payload).hexdigest()}')
        if args.output:
            with args.output.open('xb') as output:
                output.write(payload)
    except (ValueError,OSError) as err:
        parser.error(str(err))

if __name__=='__main__':
    main()
