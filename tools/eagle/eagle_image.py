"""Inspect Linux ueagle-atm Eagle I–III/ADI930 firmware containers offline."""
from hashlib import sha256
from pathlib import Path
from struct import pack, unpack_from

def program_payload(raw):
    if any(v != 0xff for v in raw[63::64]):
        raise ValueError('unexpected boot-page PM framing byte')
    return bytes(v for i, v in enumerate(raw) if i % 64 != 63)

def dsp_image(src):
    if not src or len(src)<1+4*src[0]:
        raise ValueError('short DSP offset table')
    slots=src[0]
    pages={}
    for index, off in enumerate(unpack_from(f'<{slots}I',src,1)):
        if not off:
            continue
        if not 1+4*slots<=off<len(src):
            raise ValueError(f'invalid page {index} offset')
        blocks=[]
        n=src[off]
        pos=off+1
        for _ in range(n):
            if pos+4>len(src):
                raise ValueError('short block header')
            addr, size=unpack_from('<HH',src,pos)
            pos+=4
            if pos+size>len(src):
                raise ValueError('short block payload')
            blocks.append((addr,src[pos:pos+size]))
            pos+=size
        pages[index]=blocks
    if not pages.get(0):
        raise ValueError('missing DSP boot page')
    return slots,pages

def boot_memory(blocks):
    pm,dm={},{}
    upload=bytearray()
    for i,(addr,raw) in enumerate(blocks):
        is_dm=bool(addr&0x4000)
        data=raw if is_dm else program_payload(raw)
        width=2 if is_dm else 3
        if len(data)%width:
            raise ValueError('partial DSP word')
        memory=dm if is_dm else pm
        base=addr&0x3fff
        for j in range(0,len(data),width):
            word_addr=base+j//width
            if word_addr>0x3fff or word_addr in memory:
                raise ValueError('overlapping or out-of-range boot word')
            memory[word_addr]=int.from_bytes(data[j:j+width],'big')
        upload+=pack('<6H',0xabcd,addr,len(raw),0x8000,0,i==len(blocks)-1)+raw
    if not blocks or blocks[-1][0]!=0 or len(blocks[-1][1])!=3:
        raise ValueError('missing final PM:0000 IDMA release write')
    return pm,dm,bytes(upload)

def usb_image(src):
    if len(src)<4:
        raise ValueError('short controller header')
    expected=unpack_from('<I',src)[0]
    crc=0
    for b in src[4:]:
        crc^=b<<24
        for _ in range(8):
            crc=((crc<<1)^(0x04c11db7 if crc&0x80000000 else 0))&0xffffffff
    if expected!=crc:
        raise ValueError('controller CRC mismatch')
    pos=4
    blocks=[]
    while pos<len(src):
        if pos+3>len(src):
            raise ValueError('short controller record header')
        n,a=unpack_from('<BH',src,pos)
        pos+=3
        if pos+n>len(src):
            raise ValueError('short controller payload')
        blocks.append((a,src[pos:pos+n]))
        pos+=n
    return crc,blocks

def inspect(path):
    src=Path(path).read_bytes()
    print(f'DSP SHA256 {sha256(src).hexdigest()}')
    slots,pages=dsp_image(src)
    print(f'DSP slots={slots} populated={len(pages)} blocks={sum(map(len,pages.values()))}')
    pm,dm,wire=boot_memory(pages[0])
    print(f'IDMA boot blocks={len(pages[0])} bytes={len(wire)} sha256={sha256(wire).hexdigest()}')
    print(f'boot memory PM={len(pm)} words DM={len(dm)} words')
    return pm,dm
